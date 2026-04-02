import re
from difflib import SequenceMatcher
from typing import Optional

from lib.models import Provider, Stream, MatchResult

# Score threshold below which a fuzzy match triggers a yellow warning
WARN_THRESHOLD = 0.85


def normalize(name: str, patterns: list[str]) -> str:
    """
    Apply each regex pattern as a strip substitution (replace with empty string).
    Patterns are applied left to right. Returns the cleaned, stripped name.
    """
    for pattern in patterns:
        name = re.sub(pattern, "", name, flags=re.IGNORECASE)
    return name.strip()


def _fuzzy_score(a: str, b: str) -> float:
    """Return SequenceMatcher ratio for two strings (both already lowercased)."""
    return SequenceMatcher(None, a, b).ratio()


def match_channel(
    channel_name: str,
    all_streams: list[Stream],          # all streams with .normalized_name pre-populated
    providers: list[Provider],          # sorted by priority ascending (priority 1 first)
    overrides: dict[str, list[str]],    # {canonical_name: [pattern_per_provider, ...]}
    normalizer_patterns: list[str],
    threshold: float,
    verbose: bool = False,
    console=None,                       # rich.Console, used only when verbose=True
) -> tuple[list[Stream], list[MatchResult]]:
    """
    Find the best stream match for `channel_name` from each provider.

    Returns:
        ordered_streams: list[Stream] in provider priority order (skipping providers
                         with no match). These become the channel's stream list.
        match_log:       list[MatchResult], one per provider, for the summary table.
    """
    override_list: list[str] = overrides.get(channel_name, [])
    normalized_channel = normalize(channel_name, normalizer_patterns).lower()

    # Build a lookup: provider_name → list of streams from that provider
    provider_streams: dict[str, list[Stream]] = {}
    for stream in all_streams:
        provider_streams.setdefault(stream.provider_name, []).append(stream)

    ordered_streams: list[Stream] = []
    match_log: list[MatchResult] = []

    for i, provider in enumerate(sorted(providers, key=lambda p: p.priority)):
        streams_for_provider = provider_streams.get(provider.name, [])
        result = _match_for_provider(
            channel_name=channel_name,
            normalized_channel=normalized_channel,
            provider=provider,
            streams=streams_for_provider,
            override_pattern=override_list[i] if i < len(override_list) else None,
            threshold=threshold,
            verbose=verbose,
            console=console,
        )
        match_log.append(result)
        if result.stream is not None:
            ordered_streams.append(result.stream)

    return ordered_streams, match_log


def _match_for_provider(
    channel_name: str,
    normalized_channel: str,
    provider: Provider,
    streams: list[Stream],
    override_pattern: Optional[str],
    threshold: float,
    verbose: bool,
    console,
) -> MatchResult:
    """
    Find the best match for a single provider.

    Priority:
    1. Override exact match (case-insensitive) against raw stream name
    2. Fuzzy match against normalized stream name
    3. No match
    """
    if not streams:
        return MatchResult(
            channel_name=channel_name,
            provider_name=provider.name,
            stream=None,
            score=0.0,
            match_type="none",
        )

    # --- Step 1: Override check ---
    if override_pattern:
        override_lower = override_pattern.lower()
        for stream in streams:
            if stream.name.lower() == override_lower:
                if verbose and console:
                    console.print(
                        f"  [dim][{provider.name}][/dim] override match: "
                        f"[green]{stream.name}[/green] (pattern: {override_pattern!r})"
                    )
                return MatchResult(
                    channel_name=channel_name,
                    provider_name=provider.name,
                    stream=stream,
                    score=1.0,
                    match_type="override",
                )
        # Override pattern specified but no stream matched — fall through to fuzzy
        if verbose and console:
            console.print(
                f"  [dim][{provider.name}][/dim] override pattern {override_pattern!r} "
                f"[yellow]not found[/yellow], falling back to fuzzy"
            )

    # --- Step 2: Fuzzy match ---
    best_stream: Optional[Stream] = None
    best_score: float = 0.0

    for stream in streams:
        norm = stream.normalized_name.lower() if stream.normalized_name else stream.name.lower()
        score = _fuzzy_score(normalized_channel, norm)

        if verbose and console and score >= threshold * 0.7:
            # Only print candidates that are at least somewhat close
            console.print(
                f"  [dim][{provider.name}][/dim] {score:.3f}  {stream.name!r}"
            )

        if score > best_score:
            best_score = score
            best_stream = stream

    if best_stream is not None and best_score >= threshold:
        is_warning = best_score < WARN_THRESHOLD
        return MatchResult(
            channel_name=channel_name,
            provider_name=provider.name,
            stream=best_stream,
            score=best_score,
            match_type="fuzzy",
            is_warning=is_warning,
        )

    # --- Step 3: No match ---
    return MatchResult(
        channel_name=channel_name,
        provider_name=provider.name,
        stream=None,
        score=best_score,
        match_type="none",
    )
