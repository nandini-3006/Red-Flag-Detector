"""IN SIMPLE WORDS:
Turns downloaded pages into usable text: reads RSS/Atom feeds, removes HTML tags and scripts, and reads
dates in Indian and international formats.
FLOW: raw feed / HTML -> safe parse -> clean text, titles, links, dates
WHAT'S INSIDE (technical, in easy words):
- parse_feed(data) -> list[FeedEntry]: reads RSS and Atom feeds (title, link, guid, date, summary, content).
- html_to_text(markup) -> str: readable text from HTML (skips scripts / styles / navigation).
- collapse_html / strip_tags: small HTML cleaners.
- parse_date(value, naive_tz) -> datetime | None: understands many date formats; IST when no zone given.
- ParseError: raised for broken feeds.

Parsing helpers for collected content: RSS 2.0 / Atom feeds, HTML-to-text, dates.

Untrusted input: feeds with DTD entity declarations are refused (entity-expansion attacks), parsing is
bounded, and every collector treats a parse failure as a source error rather than crashing the run.
"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser

IST = timezone(timedelta(hours=5, minutes=30))

_ATOM = "{http://www.w3.org/2005/Atom}"
_DC = "{http://purl.org/dc/elements/1.1/}"
_CONTENT = "{http://purl.org/rss/1.0/modules/content/}"


class ParseError(Exception):
    pass


@dataclass
class FeedEntry:
    title: str
    link: str | None
    guid: str | None
    published: datetime | None
    summary_html: str
    content_html: str


def _text(el: ET.Element | None) -> str:
    return (el.text or "").strip() if el is not None else ""


def parse_feed(data: bytes, *, naive_tz: timezone = timezone.utc) -> list[FeedEntry]:
    if re.search(rb"<!ENTITY", data[:10000], re.IGNORECASE):
        raise ParseError("feed declares XML entities; refused")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ParseError(f"invalid XML: {exc}") from None
    entries: list[FeedEntry] = []
    if root.tag == f"{_ATOM}feed":
        for item in root.findall(f"{_ATOM}entry"):
            link_el = next((l for l in item.findall(f"{_ATOM}link") if l.get("rel", "alternate") == "alternate"), None)
            entries.append(
                FeedEntry(
                    title=_text(item.find(f"{_ATOM}title")),
                    link=link_el.get("href") if link_el is not None else None,
                    guid=_text(item.find(f"{_ATOM}id")) or None,
                    published=parse_date(_text(item.find(f"{_ATOM}published")) or _text(item.find(f"{_ATOM}updated")), naive_tz),
                    summary_html=_text(item.find(f"{_ATOM}summary")),
                    content_html=_text(item.find(f"{_ATOM}content")),
                )
            )
        return entries
    channel = root.find("channel")
    if channel is None:
        raise ParseError("not an RSS or Atom feed")
    for item in channel.findall("item"):
        entries.append(
            FeedEntry(
                title=_text(item.find("title")),
                link=_text(item.find("link")) or None,
                guid=_text(item.find("guid")) or None,
                published=parse_date(_text(item.find("pubDate")) or _text(item.find(f"{_DC}date")), naive_tz),
                summary_html=_text(item.find("description")),
                content_html=_text(item.find(f"{_CONTENT}encoded")),
            )
        )
    return entries


class _TextExtractor(HTMLParser):
    _SKIP = {"script", "style", "noscript", "template", "svg", "head"}
    _BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section", "article", "ul", "ol"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):  # type: ignore[override]
        if tag in self._SKIP:
            self._skip_depth += 1
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):  # type: ignore[override]
        if tag in self._SKIP and self._skip_depth:
            self._skip_depth -= 1
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):  # type: ignore[override]
        if not self._skip_depth:
            self.parts.append(data)


def html_to_text(markup: str, *, max_chars: int = 20000) -> str:
    if not markup:
        return ""
    parser = _TextExtractor()
    try:
        parser.feed(markup[: max_chars * 20])
        parser.close()
        raw = "".join(parser.parts)
    except Exception:  # noqa: BLE001 - malformed HTML: fall back to tag stripping
        raw = html.unescape(re.sub(r"<[^>]+>", " ", markup))
    raw = raw.replace("\xa0", " ")
    lines = [" ".join(line.split()) for line in raw.splitlines()]
    text = "\n".join(line for line in lines if line)
    return text[:max_chars]


def collapse_html(markup: str) -> str:
    """Whitespace-collapsed HTML for structural regex parsing of listing pages."""
    return re.sub(r"\s+", " ", markup)


def strip_tags(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).replace("\xa0", " ").split())


_DATE_FORMATS = (
    "%B %d, %Y",
    "%B %d %Y",
    "%b %d, %Y",
    "%b %d %Y",
    "%d %B, %Y",
    "%d %B %Y",
    "%d %b, %Y",
    "%d %b %Y",
    "%d.%m.%Y",
    "%d-%m-%Y",
    "%d/%m/%Y",
    "%Y-%m-%d",
)


def parse_date(value: str | None, naive_tz: timezone = timezone.utc) -> datetime | None:
    """Parse RFC 822, ISO 8601 and common Indian government date formats. Naive times use `naive_tz`.
    Returns UTC, or None when the date cannot be read (never guessed)."""
    if not value:
        return None
    value = " ".join(value.replace("\xa0", " ").split())
    dt: datetime | None = None
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        dt = None
    if dt is None:
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            dt = None
    if dt is None:
        for fmt in _DATE_FORMATS:
            try:
                # Date-only values: anchor at noon so the calendar date survives conversion to UTC.
                dt = datetime.strptime(value, fmt).replace(hour=12)
                break
            except ValueError:
                continue
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=naive_tz)
    return dt.astimezone(timezone.utc)
