"""IN SIMPLE WORDS:
Collects CERT-In advisories. It downloads CERT-In's yearly advisory list page by page, reads each
advisory code, title and date, opens the full advisory page for fraud-related ones, and passes them
on. In history mode it walks back through older pages and years.
FLOW: year list page -> advisory codes, titles, dates -> fraud-related? fetch full page -> items -> pipeline
WHAT'S INSIDE (technical, in easy words):
- class CertInAdvisoryCollector: CERT-In advisories (official).
  .collect() -> latest advisories of the current year (fetches up to MAX_DETAIL_FETCHES detail pages).
  .collect_history(cursor 'YEAR:OFFSET', max_pages) -> older pages (&next=15, 30 ...) back to
    INTEL_HISTORY_EARLIEST_YEAR; returns next_cursor so the next run continues.

CERT-In advisories collector.

Verified (December 2026): CERT-In publishes no RSS feed. The yearly advisory list is server-rendered HTML at
  https://www.cert-in.org.in/s2cMainServlet?pageid=PUBADVLIST02&year=<YYYY>
with entries linking to .../s2cMainServlet?pageid=PUBVLNOTES02&VLCODE=CIAD-YYYY-NNNN, a date "(Month DD, YYYY)"
and a one-line title, 15 entries per page; older pages of a year are at the same URL plus "&next=15", "&next=30"
(the "Next >>" link). Years go back to 2003. No ETag/Last-Modified is sent, so deduplication relies on the
advisory code. Most advisories are technical vulnerability notes; only fraud-relevant ones get their detail page
fetched. History mode walks year by year, page by page, resuming from a "YEAR:OFFSET" cursor.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from app.intelligence.collectors.base import CollectedItem, CollectionResult, Collector, SourceDefinition
from app.intelligence.collectors.parsing import IST, collapse_html, html_to_text, parse_date, strip_tags
from app.intelligence.taxonomy import is_fraud_relevant
from app.schemas.intelligence import SourceType, VerificationStatus

_BASE = "https://www.cert-in.org.in"
_ENTRY_RE = re.compile(
    r'VLCODE=(CIAD-\d{4}-\d{3,5})"(?P<head>.*?)\((?P<date>[A-Za-z]+ \d{1,2}, \d{4})\)(?P<tail>.*?)(?=VLCODE=CIAD-|</table>\s*</div>|$)',
    re.IGNORECASE,
)
MAX_DETAIL_FETCHES = 5


class CertInAdvisoryCollector(Collector):
    definition = SourceDefinition(
        key="certin_advisories",
        name="CERT-In Advisories",
        organization="Indian Computer Emergency Response Team (CERT-In)",
        source_type=SourceType.GOVERNMENT_CERT,
        verification_status=VerificationStatus.OFFICIAL,
        reliability=0.95,
        homepage_url=_BASE + "/",
        feed_url=_BASE + "/s2cMainServlet?pageid=PUBADVLIST02&year={year}",
        supports_history=True,
    )

    PAGE_SIZE = 15

    def _years(self) -> list[int]:
        now = datetime.now(timezone.utc)
        return [now.year, now.year - 1] if now.month == 1 else [now.year]

    def _page(self, year: int, offset: int, detail_budget: list[int], warnings: list[str]) -> tuple[list[CollectedItem], int | None]:
        """Parse one list page. Returns its items and the number of advisory entries on it."""
        url = self.definition.feed_url.format(year=year) + (f"&next={offset}" if offset else "")
        page = self.fetcher.fetch(url)
        markup = collapse_html(page.text())
        items: list[CollectedItem] = []
        seen: set[str] = set()
        for match in _ENTRY_RE.finditer(markup):
            code = match.group(1).upper()
            if code in seen:
                continue
            seen.add(code)
            tail = re.sub(r"<[^>]*$", "", match.group("tail"))  # drop the unterminated tag before the next entry
            title_text = strip_tags(tail)[:300]
            title = f"CERT-In Advisory {code}: {title_text}" if title_text else f"CERT-In Advisory {code}"
            detail_url = f"{_BASE}/s2cMainServlet?pageid=PUBVLNOTES02&VLCODE={code}"
            content = title
            if detail_budget[0] > 0 and is_fraud_relevant(title.lower()):
                detail_budget[0] -= 1
                try:
                    detail = self.fetcher.fetch(detail_url)
                    content = html_to_text(detail.text())
                    start = content.find(code)
                    content = content[start:] if start >= 0 else content
                except Exception as exc:  # noqa: BLE001 - keep the listing entry
                    warnings.append(f"detail_fetch_failed:{code}:{type(exc).__name__}")
            items.append(
                CollectedItem(
                    external_id=code,
                    title=title,
                    url=detail_url,
                    published_at=parse_date(match.group("date"), IST),
                    summary=title_text,
                    content=content,
                    metadata={"list_year": year, "list_offset": offset},
                )
            )
        return items, len(seen)

    def collect(self, *, etag: str | None, last_modified: str | None) -> CollectionResult:
        """Incremental: the newest page of the current year (and of last year in January)."""
        items: list[CollectedItem] = []
        warnings: list[str] = []
        budget = [MAX_DETAIL_FETCHES]
        for year in self._years():
            page_items, _ = self._page(year, 0, budget, warnings)
            items.extend(page_items)
        items = items[: self.settings.intel_max_items_per_source]
        if not items:
            warnings.append("no advisories parsed: page layout may have changed")
        return CollectionResult(items=items, http_status=200, warnings=warnings)

    def collect_history(self, *, cursor: str | None, max_pages: int) -> CollectionResult:
        """Older advisories: walk "YEAR:OFFSET" pages backwards until INTEL_HISTORY_EARLIEST_YEAR."""
        now_year = datetime.now(timezone.utc).year
        year, offset = now_year, 0
        if cursor:
            y, _, o = cursor.partition(":")
            year, offset = int(y), int(o or 0)
        earliest = self.settings.intel_history_earliest_year
        items: list[CollectedItem] = []
        warnings: list[str] = []
        budget = [MAX_DETAIL_FETCHES]
        pages = 0
        while pages < max_pages and year >= earliest:
            page_items, entries = self._page(year, offset, budget, warnings)
            pages += 1
            items.extend(page_items)
            if entries >= self.PAGE_SIZE:
                offset += self.PAGE_SIZE  # a full page: the year may continue on the next page
            else:
                year, offset = year - 1, 0  # last page of this year
        complete = year < earliest
        return CollectionResult(
            items=items, http_status=200, warnings=warnings,
            next_cursor=None if complete else f"{year}:{offset}", history_complete=complete,
        )
