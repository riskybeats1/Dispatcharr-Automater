from typing import Optional

from rich.console import Console
from rich.progress import Progress, SpinnerColumn, BarColumn, TextColumn, TaskProgressColumn
from rich.table import Table
from rich import box

from lib.api import DispatcharrClient, DispatcharrAPIError
from lib.matcher import match_channel, normalize
from lib.models import Provider, Stream, MatchResult


# Groups managed by this tool — identified by name prefix or exact match
MANAGED_PREFIXES = ("Sports:",)
MANAGED_EXACT = {"Broadcast Sports"}


class AbortBuildError(Exception):
    """Raised when a critical failure (e.g. group delete) requires aborting the run."""
    pass


def _is_managed(group_name: str) -> bool:
    return (
        any(group_name.startswith(p) for p in MANAGED_PREFIXES)
        or group_name in MANAGED_EXACT
    )


class GuideBuilder:
    """
    Orchestrates the full guide rebuild:
      1. Fetch existing groups and all streams from Dispatcharr
      2. Pre-normalize stream names
      3. Wipe all managed groups (channels first, then groups)
      4. Recreate groups and channels from config
      5. Print rich summary table
    """

    def __init__(
        self,
        client: DispatcharrClient,
        config: dict,
        overrides: dict,
        console: Console,
        dry_run: bool = False,
        verbose: bool = False,
        only_group: Optional[str] = None,
    ):
        self.client = client
        self.config = config
        self.overrides = overrides.get("overrides", {})
        self.console = console
        self.dry_run = dry_run
        self.verbose = verbose
        self.only_group = only_group

        # Built during _fetch_existing
        self.existing_groups: list[dict] = []
        self.all_streams: list[Stream] = []

        # Built during _build
        self.all_match_logs: list[list[MatchResult]] = []  # one list per channel
        self.created_channels: list[dict] = []
        self.skipped_channels: list[str] = []   # channel names with zero matches
        self.failed_channels: list[dict] = []   # {"name": ..., "group": ..., "error": ...}

        # Derived from config
        self.providers: list[Provider] = [
            Provider(name=p["name"], priority=p["priority"])
            for p in config.get("providers", [])
        ]
        self.normalizer_patterns: list[str] = config.get("normalizers", [])
        self.match_threshold: float = float(config.get("match_threshold", 0.75))
        self.provider_field: str = config.get("stream_provider_field", "provider")

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def run(self) -> None:
        self._fetch_existing()
        self._normalize_streams()
        self._cross_check_providers()
        self._wipe_managed()
        self._build()
        self._print_summary()

    # ------------------------------------------------------------------
    # Step 1: Fetch existing data
    # ------------------------------------------------------------------

    def _fetch_existing(self) -> None:
        self.console.print("[bold]Fetching existing Dispatcharr data...[/bold]")

        with self.console.status("Loading groups..."):
            self.existing_groups = self.client.list_groups()
        self.console.print(f"  Found [cyan]{len(self.existing_groups)}[/cyan] existing groups.")

        with self.console.status("Loading streams (all pages)..."):
            self.all_streams = self.client.list_streams(provider_field=self.provider_field)
        self.console.print(f"  Found [cyan]{len(self.all_streams)}[/cyan] streams.")

    # ------------------------------------------------------------------
    # Step 2: Pre-normalize stream names
    # ------------------------------------------------------------------

    def _normalize_streams(self) -> None:
        for stream in self.all_streams:
            stream.normalized_name = normalize(stream.name, self.normalizer_patterns)

    # ------------------------------------------------------------------
    # Step 2b: Cross-check provider names
    # ------------------------------------------------------------------

    def _cross_check_providers(self) -> None:
        stream_providers = {s.provider_name for s in self.all_streams}

        if "__unknown__" in stream_providers:
            self.console.print(
                "[yellow]WARNING: Some streams have no identifiable provider field. "
                f"Check 'stream_provider_field' in config.yaml (current: '{self.provider_field}'). "
                f"Swagger: {self.config.get('dispatcharr', {}).get('url', '')}/api/schema/swagger-ui/[/yellow]"
            )

        for provider in self.providers:
            count = sum(1 for s in self.all_streams if s.provider_name == provider.name)
            if count == 0:
                self.console.print(
                    f"[yellow]WARNING: Provider '{provider.name}' matches zero streams. "
                    f"Check that the name exactly matches the M3U account name in Dispatcharr.[/yellow]"
                )
            else:
                self.console.print(
                    f"  Provider [cyan]{provider.name!r}[/cyan]: {count} streams"
                )

    # ------------------------------------------------------------------
    # Step 3: Wipe managed groups
    # ------------------------------------------------------------------

    def _wipe_managed(self) -> None:
        if self.dry_run:
            managed = [g for g in self.existing_groups if _is_managed(g.get("name", ""))]
            if self.only_group:
                managed = [g for g in managed if g.get("name") == self.only_group]
            self.console.print(
                f"\n[dim][DRY RUN] Would wipe {len(managed)} managed group(s).[/dim]"
            )
            return

        # Fetch all channels once to avoid pagination-during-delete issues
        self.console.print("\n[bold]Wiping managed groups...[/bold]")
        with self.console.status("Loading all channels..."):
            all_channels = self.client.list_channels()

        # Build group_id → channels lookup
        channels_by_group: dict[int, list[dict]] = {}
        for ch in all_channels:
            gid = ch.get("channel_group") or ch.get("channel_group_id")
            if gid is not None:
                channels_by_group.setdefault(int(gid), []).append(ch)

        managed_groups = [g for g in self.existing_groups if _is_managed(g.get("name", ""))]
        if self.only_group:
            managed_groups = [g for g in managed_groups if g.get("name") == self.only_group]

        total_channels_deleted = 0
        total_groups_deleted = 0

        for group in managed_groups:
            gid = group["id"]
            gname = group.get("name", str(gid))
            channels = channels_by_group.get(gid, [])

            # Delete channels first
            for ch in channels:
                try:
                    self.client.delete_channel(ch["id"])
                    total_channels_deleted += 1
                except DispatcharrAPIError as exc:
                    # Channel delete failure is non-fatal — log and continue
                    self.console.print(
                        f"  [yellow]WARNING: Failed to delete channel {ch.get('name')!r} "
                        f"(id={ch['id']}): {exc.message}[/yellow]"
                    )

            # Delete the group — failure is fatal, abort the run
            try:
                self.client.delete_group(gid)
                total_groups_deleted += 1
            except DispatcharrAPIError as exc:
                raise AbortBuildError(
                    f"Failed to delete group '{gname}' (id={gid}): {exc}"
                ) from exc

        self.console.print(
            f"  Deleted [red]{total_channels_deleted}[/red] channels "
            f"and [red]{total_groups_deleted}[/red] groups."
        )

    # ------------------------------------------------------------------
    # Step 4: Recreate groups and channels
    # ------------------------------------------------------------------

    def _build(self) -> None:
        self.console.print("\n[bold]Building guide...[/bold]")

        cfg_groups = self.config.get("groups", [])
        base_number = int(self.config.get("channel_number_start", 200))
        block_size = int(self.config.get("channel_number_block_size", 100))

        for group_index, group_cfg in enumerate(cfg_groups):
            group_name = group_cfg["name"]

            # Apply --group filter (uses full config index for stable channel numbers)
            if self.only_group and group_name != self.only_group:
                continue

            channel_names = group_cfg.get("channels", [])
            if not channel_names:
                self.console.print(
                    f"[yellow]WARNING: Group '{group_name}' has no channels configured.[/yellow]"
                )

            self.console.print(f"\n[bold cyan]Group:[/bold cyan] {group_name}")

            # Create the group
            try:
                created_group = self.client.create_group(group_name)
                group_id = created_group.get("id", 0)
            except DispatcharrAPIError as exc:
                self.console.print(
                    f"  [red]ERROR: Failed to create group '{group_name}': {exc}[/red]"
                )
                # Group creation failure = skip all channels in this group
                for ch_name in channel_names:
                    self.failed_channels.append({
                        "name": ch_name,
                        "group": group_name,
                        "error": f"Group creation failed: {exc}",
                    })
                continue

            group_base = base_number + group_index * block_size

            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                BarColumn(),
                TaskProgressColumn(),
                console=self.console,
                transient=True,
            ) as progress:
                task = progress.add_task(
                    f"Matching channels...", total=len(channel_names)
                )

                for ch_offset, channel_name in enumerate(channel_names):
                    progress.update(task, description=f"  {channel_name}", advance=0)

                    channel_number = str(group_base + ch_offset)

                    if self.verbose:
                        self.console.print(
                            f"\n[dim]--- Matching '{channel_name}' ---[/dim]"
                        )

                    # Run matching
                    matched_streams, match_log = match_channel(
                        channel_name=channel_name,
                        all_streams=self.all_streams,
                        providers=self.providers,
                        overrides=self.overrides,
                        normalizer_patterns=self.normalizer_patterns,
                        threshold=self.match_threshold,
                        verbose=self.verbose,
                        console=self.console,
                    )
                    self.all_match_logs.append(match_log)

                    if not matched_streams:
                        self.skipped_channels.append(f"{channel_name} ({group_name})")
                        progress.advance(task)
                        continue

                    # Build channel payload
                    streams_payload = [
                        {"stream_id": s.id, "order": order + 1}
                        for order, s in enumerate(matched_streams)
                    ]
                    payload = {
                        "name": channel_name,
                        "channel_number": channel_number,
                        "channel_group_id": group_id,
                        "streams": streams_payload,
                    }

                    try:
                        created_ch = self.client.create_channel(payload)
                        self.created_channels.append({
                            "name": channel_name,
                            "group": group_name,
                            "number": channel_number,
                            "streams": len(matched_streams),
                            "match_log": match_log,
                        })
                    except DispatcharrAPIError as exc:
                        self.failed_channels.append({
                            "name": channel_name,
                            "group": group_name,
                            "error": str(exc),
                            "match_log": match_log,
                        })

                    progress.advance(task)

    # ------------------------------------------------------------------
    # Step 5: Summary table
    # ------------------------------------------------------------------

    def _print_summary(self) -> None:
        self.console.print("\n")

        # Build the table
        table = Table(
            title="Guide Build Summary",
            box=box.ROUNDED,
            show_header=True,
            header_style="bold",
        )

        table.add_column("Channel", style="bold", min_width=20)
        table.add_column("#", justify="right", min_width=5)
        table.add_column("Group", min_width=15)

        # One column per provider
        sorted_providers = sorted(self.providers, key=lambda p: p.priority)
        for provider in sorted_providers:
            table.add_column(provider.name, min_width=28)

        table.add_column("Status", justify="center", min_width=8)

        def _format_match(result: MatchResult) -> str:
            if result.match_type == "none":
                return "[red]–[/red]"
            stream_name = result.stream.name[:28] if result.stream else ""
            score_str = f"[dim]({result.score:.2f})[/dim]"
            if result.match_type == "override":
                return f"[green]{stream_name}[/green] [dim](override)[/dim]"
            elif result.is_warning:
                return f"[yellow]{stream_name}[/yellow] {score_str}"
            else:
                return f"[blue]{stream_name}[/blue] {score_str}"

        # Add rows for created channels
        for ch in self.created_channels:
            match_log: list[MatchResult] = ch.get("match_log", [])
            log_by_provider = {r.provider_name: r for r in match_log}
            row = [
                ch["name"],
                ch["number"],
                ch["group"],
            ]
            for provider in sorted_providers:
                result = log_by_provider.get(provider.name)
                row.append(_format_match(result) if result else "[dim]–[/dim]")
            row.append("[green]OK[/green]")
            table.add_row(*row)

        # Add rows for failed channels
        for ch in self.failed_channels:
            match_log: list[MatchResult] = ch.get("match_log", [])
            log_by_provider = {r.provider_name: r for r in match_log}
            row = [
                ch["name"],
                "–",
                ch["group"],
            ]
            for provider in sorted_providers:
                result = log_by_provider.get(provider.name)
                row.append(_format_match(result) if result else "[dim]–[/dim]")
            row.append("[red]FAILED[/red]")
            table.add_row(*row)

        # Add rows for skipped channels (no match logs available easily — simplified)
        for skipped in self.skipped_channels:
            # skipped is "channel (group)"
            name_part = skipped.rsplit(" (", 1)[0]
            group_part = skipped.rsplit(" (", 1)[1].rstrip(")") if " (" in skipped else ""
            row = [name_part, "–", group_part]
            for _ in sorted_providers:
                row.append("[dim]–[/dim]")
            row.append("[dim]SKIPPED[/dim]")
            table.add_row(*row)

        self.console.print(table)

        # Totals line
        low_confidence = sum(
            1 for logs in self.all_match_logs
            for r in logs
            if r.is_warning
        )

        mode_tag = "[yellow bold][DRY RUN][/yellow bold] " if self.dry_run else ""
        self.console.print(
            f"\n{mode_tag}"
            f"[green]{len(self.created_channels)}[/green] created  |  "
            f"[dim]{len(self.skipped_channels)}[/dim] skipped (no match)  |  "
            f"[red]{len(self.failed_channels)}[/red] failed  |  "
            f"[yellow]{low_confidence}[/yellow] low-confidence matches "
            f"[dim](consider adding overrides)[/dim]"
        )
