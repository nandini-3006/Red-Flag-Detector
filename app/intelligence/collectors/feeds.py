"""IN SIMPLE WORDS:
Collects RSS feeds: RBI press releases and three cyber-security news sites. It downloads the feed,
takes each item's title, link, date and text, and passes them to the pipeline.
FLOW: RSS URL -> download (only if changed) -> parse items -> title, link, date, text -> pipeline
WHAT'S INSIDE (technical, in easy words):
- class RssCollector: generic RSS collector. .collect() -> CollectionResult (uses etag / not-modified),
  .item_id(link, guid, title) -> stable id.
- class RBIPressReleaseCollector: RBI press-release feed (official).
- _news(...) -> builds news collectors: The Hacker News, BleepingComputer, Krebs on Security.

RSS-based collectors: RBI press releases and reputable cybersecurity news.

Verified endpoints (checked before implementation, December 2026):
- https://www.rbi.org.in/pressreleases_rss.xml        RSS 2.0, sends ETag + Last-Modified, pubDate in IST without offset
- https://feeds.feedburner.com/TheHackersNews          RSS 2.0, Last-Modified
- https://www.bleepingcomputer.com/feed/               RSS 2.0, Last-Modified
- https://krebsonsecurity.com/feed/                    RSS 2.0 (robots.txt Crawl-delay: 35, respected)
"""

from __future__ import annotations

import re
from datetime import timezone

from app.intelligence.collectors.base import CollectedItem, CollectionResult, Collector, SourceDefinition
from app.intelligence.collectors.parsing import IST, html_to_text, parse_feed
from app.schemas.intelligence import SourceType, VerificationStatus


class RssCollector(Collector):
    """Generic RSS/Atom collector with conditional GET. Subclasses set `definition` and may refine items."""

    naive_tz = timezone.utc

    def item_id(self, link: str | None, guid: str | None, title: str) -> str:
        return (guid or link or title)[:300]

    def collect(self, *, etag: str | None, last_modified: str | None) -> CollectionResult:
        result = self.fetcher.fetch(self.definition.feed_url, etag=etag, last_modified=last_modified)
        if result.not_modified:
            return CollectionResult(not_modified=True, etag=etag, last_modified=last_modified, http_status=304)
        entries = parse_feed(result.body, naive_tz=self.naive_tz)
        items: list[CollectedItem] = []
        for entry in entries[: self.settings.intel_max_items_per_source]:
            title = " ".join(entry.title.split())
            if not title:
                continue
            body_text = html_to_text(entry.content_html or entry.summary_html)
            summary_text = html_to_text(entry.summary_html)[:1500] or body_text[:1500]
            items.append(
                CollectedItem(
                    external_id=self.item_id(entry.link, entry.guid, title),
                    title=title[:500],
                    url=entry.link,
                    published_at=entry.published,
                    summary=summary_text,
                    content=body_text,
                )
            )
        warnings = [] if items or not entries else ["no usable items"]
        if not entries:
            warnings.append("feed contained no entries")
        return CollectionResult(
            items=items, etag=result.etag, last_modified=result.last_modified, http_status=result.status, warnings=warnings
        )


class RBIPressReleaseCollector(RssCollector):
    """RBI press releases, including its public cautions against frauds and unauthorised entities."""

    definition = SourceDefinition(
        key="rbi_press_releases",
        name="RBI Press Releases",
        organization="Reserve Bank of India",
        source_type=SourceType.REGULATOR,
        verification_status=VerificationStatus.OFFICIAL,
        reliability=0.95,
        homepage_url="https://www.rbi.org.in/",
        feed_url="https://www.rbi.org.in/pressreleases_rss.xml",
    )
    naive_tz = IST  # pubDate has no offset; RBI publishes in IST

    def item_id(self, link: str | None, guid: str | None, title: str) -> str:
        match = re.search(r"prid=(\d+)", link or "", re.IGNORECASE)
        return f"prid:{match.group(1)}" if match else super().item_id(link, guid, title)


def _news(key: str, name: str, organization: str, url: str, homepage: str) -> type[RssCollector]:
    definition = SourceDefinition(
        key=key,
        name=name,
        organization=organization,
        source_type=SourceType.REPUTABLE_NEWS,
        verification_status=VerificationStatus.REPUTABLE_NEWS,
        reliability=0.7,
        homepage_url=homepage,
        feed_url=url,
        require_india_relevance=True,
    )
    return type(f"{key.title().replace('_', '')}Collector", (RssCollector,), {"definition": definition})


TheHackerNewsCollector = _news(
    "news_thehackernews", "The Hacker News", "The Hacker News", "https://feeds.feedburner.com/TheHackersNews", "https://thehackernews.com/"
)
BleepingComputerCollector = _news(
    "news_bleepingcomputer", "BleepingComputer", "BleepingComputer", "https://www.bleepingcomputer.com/feed/", "https://www.bleepingcomputer.com/"
)
KrebsOnSecurityCollector = _news(
    "news_krebsonsecurity", "Krebs on Security", "Brian Krebs", "https://krebsonsecurity.com/feed/", "https://krebsonsecurity.com/"
)
