"""IN SIMPLE WORDS:
Collects from the I4C website: the advisories list (titles, dates, summaries, PDF links) and the list of
PIB cyber-crime press releases. Normal runs take the newest items; history mode takes the whole list.
FLOW: I4C page -> find each advisory / press release -> title, date, summary, link -> pipeline
WHAT'S INSIDE (technical, in easy words):
- class I4CAdvisoryCollector: I4C (cybercrime.gov.in) advisories. lenient_relevance=True.
- class PIBCyberCrimeReleaseCollector: PIB cyber-crime press releases.
  For both: .collect() -> newest items (capped); .collect_history() -> one uncapped pass of the
  full list page, then history_complete=True.

I4C (Indian Cyber Crime Coordination Centre, MHA) collectors.

Verified (December 2026):
- https://i4c.mha.gov.in/advisories.aspx      server-rendered list: <a href="...pdf"><h3>Title</h3></a>,
  <p class="title">Month DD YYYY</p>, <p>summary</p>. Advisory bodies are PDFs; we store the title and the
  published summary and link the PDF (PDF text is not extracted: no PDF dependency).
- https://i4c.mha.gov.in/press-release.aspx   lists PIB press releases tagged "Cyber Crimes" (English and Hindi)
  with headline bullets, date and a link to pib.gov.in. This is how PIB cyber-crime releases are collected:
  pib.gov.in itself returns HTTP 403 to automated clients, and we do not work around that.

cybercrime.gov.in (the National Cyber Crime Reporting Portal) is a JavaScript application with no
server-rendered content and is therefore not collected; its public advisories are published via I4C.

Both I4C pages render their complete list on one page (no pagination; December 2026: 44 advisories from
2022 and 51 releases from 2015). Incremental runs keep the newest INTEL_MAX_ITEMS_PER_SOURCE entries; the
one-off history run takes every entry on the page.
"""

from __future__ import annotations

import re
from urllib.parse import quote, urljoin

from app.intelligence.collectors.base import CollectedItem, CollectionResult, Collector, SourceDefinition
from app.intelligence.collectors.parsing import IST, collapse_html, parse_date, strip_tags
from app.schemas.intelligence import SourceType, VerificationStatus

_BASE = "https://i4c.mha.gov.in/"
_ADVISORY_RE = re.compile(
    r'<a href="(?P<href>[^"]+\.pdf)"[^>]*>\s*<h3>(?P<title>.*?)</h3>\s*</a>.*?<p class="title">(?P<date>.*?)</p>\s*<p[^>]*>(?P<summary>.*?)</p>',
    re.IGNORECASE,
)
_ARTICLE_RE = re.compile(r"<article>(.*?)</article>", re.IGNORECASE)
_H4_RE = re.compile(r'<h4>\s*<a href="(?P<href>[^"]+)"[^>]*>(?P<title>.*?)</a>\s*</h4>', re.IGNORECASE)
_SUMMARY_RE = re.compile(r'<div class="entry-summary">(.*?)</div>', re.IGNORECASE)
_P_RE = re.compile(r"<p>(.*?)</p>", re.IGNORECASE)
_BYLINE_DATE_RE = re.compile(r"\|\s*(\d{1,2} [A-Za-z]+,? \d{4})\s*\|")
_TOPICS_RE = re.compile(r"Topics:\s*(.*?)</p>", re.IGNORECASE)


class I4CAdvisoryCollector(Collector):
    definition = SourceDefinition(
        key="i4c_advisories",
        name="I4C Advisories",
        organization="Indian Cyber Crime Coordination Centre (I4C), Ministry of Home Affairs",
        source_type=SourceType.LAW_ENFORCEMENT,
        verification_status=VerificationStatus.OFFICIAL,
        reliability=0.95,
        homepage_url=_BASE,
        feed_url=_BASE + "advisories.aspx",
        lenient_relevance=True,
        supports_history=True,
    )

    def collect(self, *, etag: str | None, last_modified: str | None) -> CollectionResult:
        page = self.fetcher.fetch(self.definition.feed_url, etag=etag, last_modified=last_modified)
        if page.not_modified:
            return CollectionResult(not_modified=True, etag=etag, last_modified=last_modified, http_status=304)
        return self._result(page, self.settings.intel_max_items_per_source)

    def collect_history(self, *, cursor: str | None, max_pages: int) -> CollectionResult:
        result = self._result(self.fetcher.fetch(self.definition.feed_url), None)
        result.etag = result.last_modified = None  # do not overwrite the incremental checkpoint
        result.history_complete = True
        return result

    def _result(self, page, limit: int | None) -> CollectionResult:
        markup = collapse_html(page.text())
        items: list[CollectedItem] = []
        seen: set[str] = set()
        for match in _ADVISORY_RE.finditer(markup):
            href = match.group("href").strip()
            if href in seen:
                continue
            seen.add(href)
            title = strip_tags(match.group("title"))
            summary = strip_tags(match.group("summary")).rstrip(".").strip()
            if not title:
                continue
            items.append(
                CollectedItem(
                    external_id=href[:300],
                    title=title[:500],
                    url=urljoin(_BASE, quote(href, safe="/:._-()")),
                    published_at=parse_date(strip_tags(match.group("date")), IST),
                    summary=summary,
                    content=f"{title}\n{summary}",
                    metadata={"document_type": "pdf", "pdf_text_extracted": False},
                )
            )
            if limit is not None and len(items) >= limit:
                break
        warnings = [] if items else ["no advisories parsed: page layout may have changed"]
        return CollectionResult(items=items, etag=page.etag, last_modified=page.last_modified, http_status=page.status, warnings=warnings)


class PIBCyberCrimeReleaseCollector(Collector):
    definition = SourceDefinition(
        key="pib_cybercrime_releases",
        name="PIB Cyber Crime Press Releases (listed by I4C)",
        organization="Press Information Bureau, Government of India",
        source_type=SourceType.GOVERNMENT_PRESS,
        verification_status=VerificationStatus.OFFICIAL,
        reliability=0.9,
        homepage_url="https://pib.gov.in/",
        feed_url=_BASE + "press-release.aspx",
        lenient_relevance=True,
        supports_history=True,
    )

    def collect(self, *, etag: str | None, last_modified: str | None) -> CollectionResult:
        page = self.fetcher.fetch(self.definition.feed_url, etag=etag, last_modified=last_modified)
        if page.not_modified:
            return CollectionResult(not_modified=True, etag=etag, last_modified=last_modified, http_status=304)
        return self._result(page, self.settings.intel_max_items_per_source)

    def collect_history(self, *, cursor: str | None, max_pages: int) -> CollectionResult:
        result = self._result(self.fetcher.fetch(self.definition.feed_url), None)
        result.etag = result.last_modified = None
        result.history_complete = True
        return result

    def _result(self, page, limit: int | None) -> CollectionResult:
        markup = collapse_html(page.text())
        items: list[CollectedItem] = []
        seen: set[str] = set()
        for block in _ARTICLE_RE.findall(markup):
            head = _H4_RE.search(block)
            if not head:
                continue
            href = head.group("href").strip()
            prid = re.search(r"PRID=(\d+)", href, re.IGNORECASE)
            external_id = f"prid:{prid.group(1)}" if prid else href[:300]
            if external_id in seen:
                continue
            seen.add(external_id)
            title = strip_tags(head.group("title"))
            summary_block = _SUMMARY_RE.search(block)
            bullets = [strip_tags(p) for p in _P_RE.findall(summary_block.group(1))] if summary_block else []
            bullets = [b for b in bullets if b and not b.lower().startswith("read more")]
            date_match = _BYLINE_DATE_RE.search(strip_tags(block).replace(" | ", " | "))
            topics = _TOPICS_RE.search(block)
            summary = " ".join(bullets)
            items.append(
                CollectedItem(
                    external_id=external_id,
                    title=title[:500],
                    url=href,
                    published_at=parse_date(date_match.group(1), IST) if date_match else None,
                    summary=summary[:1500],
                    content="\n".join([title, *bullets]),
                    metadata={"topics": strip_tags(topics.group(1)) if topics else "", "listed_by": "i4c.mha.gov.in"},
                )
            )
            if limit is not None and len(items) >= limit:
                break
        warnings = [] if items else ["no press releases parsed: page layout may have changed"]
        return CollectionResult(items=items, etag=page.etag, last_modified=page.last_modified, http_status=page.status, warnings=warnings)
