#!/usr/bin/env python3
"""
dispatcharr-guide-builder — Programmatically build a structured TV guide in Dispatcharr.

Usage:
    python main.py [OPTIONS]

Options:
    --config PATH       Path to config.yaml        (default: ./config.yaml)
    --overrides PATH    Path to overrides.yaml      (default: ./overrides.yaml)
    --dry-run           Run matching; make no API changes
    --verbose           Print every stream match candidate and score
    --group NAME        Only rebuild one specific group (by exact name)
    --help
"""
import argparse
import sys

import yaml
from rich.console import Console
from rich.panel import Panel

from lib.api import DispatcharrClient, DispatcharrAPIError
from lib.builder import GuideBuilder, AbortBuildError


def load_yaml(path: str, required: bool = True) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return yaml.safe_load(fh) or {}
    except FileNotFoundError:
        if required:
            print(f"ERROR: Config file not found: {path}", file=sys.stderr)
            sys.exit(1)
        return {}
    except yaml.YAMLError as exc:
        print(f"ERROR: Failed to parse YAML file '{path}': {exc}", file=sys.stderr)
        sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="dispatcharr-guide-builder",
        description="Programmatically build a structured TV guide in Dispatcharr.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python main.py --dry-run               # Preview without making changes\n"
            "  python main.py --dry-run --verbose     # Preview with full match scores\n"
            "  python main.py --group 'Sports: NFL'   # Rebuild one group only\n"
            "  python main.py                         # Full live rebuild\n"
        ),
    )
    parser.add_argument(
        "--config", default="config.yaml", metavar="PATH",
        help="Path to config.yaml (default: ./config.yaml)",
    )
    parser.add_argument(
        "--overrides", default="overrides.yaml", metavar="PATH",
        help="Path to overrides.yaml (default: ./overrides.yaml)",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Run matching and show proposed changes, but make no API calls",
    )
    parser.add_argument(
        "--verbose", action="store_true",
        help="Print every stream match candidate and its fuzzy score",
    )
    parser.add_argument(
        "--group", metavar="NAME",
        help="Only rebuild one specific group (exact name match)",
    )
    args = parser.parse_args()

    console = Console()

    # ------------------------------------------------------------------
    # Load configuration
    # ------------------------------------------------------------------
    config = load_yaml(args.config, required=True)
    overrides = load_yaml(args.overrides, required=False)

    dispatcharr_cfg = config.get("dispatcharr", {})
    base_url = dispatcharr_cfg.get("url", "").rstrip("/")
    username = dispatcharr_cfg.get("username", "")
    password = dispatcharr_cfg.get("password", "")

    if not base_url:
        console.print("[red]ERROR: 'dispatcharr.url' is not set in config.yaml[/red]")
        sys.exit(1)
    if not username or not password:
        console.print("[red]ERROR: 'dispatcharr.username' and 'dispatcharr.password' must be set in config.yaml[/red]")
        sys.exit(1)

    swagger_url = f"{base_url}/api/schema/swagger-ui/"

    # ------------------------------------------------------------------
    # Startup banner
    # ------------------------------------------------------------------
    banner_lines = [
        f"[bold]Dispatcharr Guide Builder[/bold]",
        f"URL: [link={base_url}]{base_url}[/link]",
        f"Swagger: [link={swagger_url}]{swagger_url}[/link]",
    ]
    if args.dry_run:
        banner_lines.append("[bold yellow]DRY RUN — no API changes will be made[/bold yellow]")
    if args.group:
        banner_lines.append(f"[cyan]Rebuilding group only:[/cyan] {args.group!r}")

    console.print(Panel("\n".join(banner_lines), expand=False))

    # ------------------------------------------------------------------
    # Authenticate
    # ------------------------------------------------------------------
    client = DispatcharrClient(
        url=base_url,
        username=username,
        password=password,
        dry_run=args.dry_run,
    )

    try:
        if not args.dry_run:
            console.print("Authenticating with Dispatcharr...")
            client.authenticate()
            console.print("[green]Authenticated successfully.[/green]")
        else:
            # In dry-run mode we still authenticate to be able to fetch real stream data,
            # but we print a softer message
            console.print("Authenticating (needed to fetch real stream data)...")
            client.authenticate()
            console.print("[green]Authenticated.[/green]")
    except DispatcharrAPIError as exc:
        console.print(
            f"\n[red bold]ERROR: Cannot connect to Dispatcharr.[/red bold]\n"
            f"  Endpoint : {exc.endpoint}\n"
            f"  Status   : {exc.status_code}\n"
            f"  Message  : {exc.message}\n\n"
            f"Check that Dispatcharr is running at [bold]{base_url}[/bold] "
            f"and that your credentials are correct.\n"
            f"Swagger UI: {swagger_url}"
        )
        sys.exit(1)
    except Exception as exc:
        console.print(
            f"\n[red bold]ERROR: Unexpected error during authentication:[/red bold] {exc}\n"
            f"Dispatcharr URL: {base_url}"
        )
        sys.exit(1)

    # ------------------------------------------------------------------
    # Run the guide builder
    # ------------------------------------------------------------------
    builder = GuideBuilder(
        client=client,
        config=config,
        overrides=overrides,
        console=console,
        dry_run=args.dry_run,
        verbose=args.verbose,
        only_group=args.group,
    )

    try:
        builder.run()
    except AbortBuildError as exc:
        console.print(f"\n[red bold]ABORTED:[/red bold] {exc}")
        console.print(
            "[red]The run was aborted due to a critical failure. "
            "Some groups may have been partially deleted. "
            "Re-run to rebuild from scratch.[/red]"
        )
        sys.exit(2)
    except DispatcharrAPIError as exc:
        console.print(
            f"\n[red bold]API ERROR:[/red bold] HTTP {exc.status_code} on {exc.endpoint}\n"
            f"  {exc.message}"
        )
        sys.exit(2)
    except KeyboardInterrupt:
        console.print("\n[yellow]Interrupted by user.[/yellow]")
        sys.exit(130)

    # ------------------------------------------------------------------
    # Exit code: 1 if any channels failed to create
    # ------------------------------------------------------------------
    if builder.failed_channels:
        sys.exit(1)


if __name__ == "__main__":
    main()
