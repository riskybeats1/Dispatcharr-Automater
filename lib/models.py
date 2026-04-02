from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Provider:
    name: str
    priority: int  # lower = higher priority (1 = first tried)


@dataclass
class Stream:
    id: int
    name: str            # raw name from Dispatcharr
    provider_name: str   # matches Provider.name
    normalized_name: str = ""  # populated by builder._normalize_streams()


@dataclass
class Channel:
    name: str
    channel_number: str
    group_name: str
    streams: list = field(default_factory=list)  # list[Stream], ordered by provider priority
    dispatcharr_id: Optional[int] = None


@dataclass
class Group:
    name: str
    channels: list = field(default_factory=list)  # list[str] — canonical channel names
    dispatcharr_id: Optional[int] = None


@dataclass
class MatchResult:
    channel_name: str
    provider_name: str
    stream: Optional[object]  # Optional[Stream]
    score: float
    match_type: str   # "override", "fuzzy", "none"
    is_warning: bool = False  # True when score >= threshold but < 0.85
