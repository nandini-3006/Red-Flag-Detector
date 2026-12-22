"""IN SIMPLE WORDS:
The common template every collector follows: what a source is (name, URL, how trusted it is) and what
a collected item looks like (title, link, date, text).
FLOW: each collector -> fills this template -> pipeline can treat all sources the same way
WHAT'S INSIDE (technical, in easy words):
- SourceDefinition: fixed facts about a source (key, name, organization, type, reliability, URLs,
  require_india_relevance, lenient_relevance, supports_history).
- CollectedItem: one fetched item (external_id, title, url, published_at, summary, content).
- CollectionResult: items + not_modified + etag + warnings + next_cursor + history_complete.
- class Collector (abstract): .collect() -> CollectionResult (newest items),
  .collect_history(cursor, max_pages) -> CollectionResult (older items; default: none).

Collector contract shared by all source-specific collectors."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime

from app.config import Settings
from app.intelligence.collectors.http import HttpFetcher
from app.schemas.intelligence import SourceType, VerificationStatus


@dataclass(frozen=True)
class SourceDefinition:
    key: str
    name: str
    organization: str
    source_type: SourceType
    verification_status: VerificationStatus
    reliability: float  # 0..1, used by the Risk Analyzer to weight evidence
    homepage_url: str
    feed_url: str
    require_india_relevance: bool = False  # global news: keep only India / consumer-payment fraud items
    # Official cyber-crime sources: the keyword stage also accepts cyber-safety terms; Gemini decides.
    lenient_relevance: bool = False
    # The source can list older reports (pages / years); see Collector.collect_history.
    supports_history: bool = False


@dataclass
class CollectedItem:
    """One report as published by the source. `content` is original text (HTML stripped), not a rewrite."""

    external_id: str
    title: str
    url: str | None
    published_at: datetime | None
    summary: str = ""
    content: str = ""
    metadata: dict = field(default_factory=dict)


@dataclass
class CollectionResult:
    items: list[CollectedItem] = field(default_factory=list)
    not_modified: bool = False
    etag: str | None = None
    last_modified: str | None = None
    http_status: int | None = None
    warnings: list[str] = field(default_factory=list)
    # History runs only: where the next run continues, and whether the source has no older pages.
    next_cursor: str | None = None
    history_complete: bool = False


class Collector(ABC):
    definition: SourceDefinition

    def __init__(self, fetcher: HttpFetcher, settings: Settings) -> None:
        self.fetcher = fetcher
        self.settings = settings

    @property
    def key(self) -> str:
        return self.definition.key

    @abstractmethod
    def collect(self, *, etag: str | None, last_modified: str | None) -> CollectionResult:
        """Fetch the source and return newly published items (deduplication happens in the pipeline).
        Raises FetchError / ParseError on failure."""

    def collect_history(self, *, cursor: str | None, max_pages: int) -> CollectionResult:
        """Fetch up to `max_pages` pages of OLDER reports, starting at `cursor` (None = from the start).
        Only for sources with `definition.supports_history`; returns the cursor to resume from."""
        raise NotImplementedError(f"{self.key} has no historical listing")

