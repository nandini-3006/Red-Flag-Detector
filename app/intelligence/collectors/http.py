"""IN SIMPLE WORDS:
Downloads web pages politely: says honestly who it is, obeys each site's robots.txt rules and speed
limits, asks 'has this changed?' so unchanged pages are not downloaded again, and retries on errors.
FLOW: URL -> robots.txt allowed? -> wait if needed -> download (If-Modified) -> page text or 'not changed'
WHAT'S INSIDE (technical, in easy words):
- class HttpFetcher(settings): .fetch(url, etag, last_modified) -> FetchResult
  Checks robots.txt (_RobotsCache), waits for the crawl delay, sends an honest User-Agent, uses
  If-None-Match / If-Modified-Since, retries 429/5xx, stops at MAX_BYTES.
- FetchResult: url, status, body, etag, last_modified, not_modified; .text() -> decoded text.
- FetchError(kind, status): raised for blocked by robots, HTTP errors, too large, timeouts.

Polite HTTP fetching for the collectors (standard library only).

- Identifies itself honestly (INTEL_USER_AGENT); never impersonates a browser.
- Respects robots.txt (RFC 9309: 4xx = no rules, 5xx/unreachable = do not crawl now) and Crawl-delay.
- Conditional requests: If-None-Match (ETag) / If-Modified-Since (Last-Modified) -> 304 = nothing new.
- Timeouts, bounded retries with exponential backoff (honours Retry-After), response size cap.
- Only http(s) URLs.
"""

from __future__ import annotations

import gzip
import logging
import socket
import threading
import time
import urllib.error
import urllib.request
import urllib.robotparser
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

from app.config import Settings

logger = logging.getLogger(__name__)

MAX_BYTES = 5_000_000
_RETRY_STATUS = {429, 500, 502, 503, 504}


class FetchError(Exception):
    def __init__(self, kind: str, status: int | None = None) -> None:
        super().__init__(kind)
        self.kind = kind
        self.status = status


@dataclass
class FetchResult:
    url: str
    status: int
    body: bytes
    content_type: str
    etag: str | None
    last_modified: str | None
    not_modified: bool = False

    def text(self) -> str:
        charset = "utf-8"
        if "charset=" in self.content_type.lower():
            charset = self.content_type.lower().split("charset=")[-1].split(";")[0].strip() or "utf-8"
        try:
            return self.body.decode(charset, errors="replace")
        except LookupError:
            return self.body.decode("utf-8", errors="replace")


class _RobotsCache:
    def __init__(self, fetch_raw: Callable[[str], tuple[int, bytes]]) -> None:
        self._fetch_raw = fetch_raw
        self._cache: dict[str, tuple[float, urllib.robotparser.RobotFileParser | None, bool]] = {}
        self._lock = threading.Lock()

    def check(self, url: str, agent: str) -> tuple[bool, float | None]:
        """(allowed, crawl_delay_seconds)."""
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        with self._lock:
            cached = self._cache.get(origin)
        if cached is None or time.monotonic() - cached[0] > 6 * 3600:
            parser: urllib.robotparser.RobotFileParser | None = None
            unreachable = False
            try:
                status, body = self._fetch_raw(origin + "/robots.txt")
                if 200 <= status < 300:
                    parser = urllib.robotparser.RobotFileParser()
                    parser.parse(body.decode("utf-8", errors="replace").splitlines())
                elif status >= 500:
                    unreachable = True
            except Exception:  # noqa: BLE001
                unreachable = True
            cached = (time.monotonic(), parser, unreachable)
            with self._lock:
                self._cache[origin] = cached
        _, parser, unreachable = cached
        if unreachable:
            return False, None
        if parser is None:
            return True, None
        delay = parser.crawl_delay(agent)
        return parser.can_fetch(agent, url), float(delay) if delay else None


class HttpFetcher:
    def __init__(self, settings: Settings, *, sleep: Callable[[float], None] = time.sleep) -> None:
        self.settings = settings
        self.user_agent = settings.intel_user_agent
        self.agent_token = self.user_agent.split("/")[0]
        self._sleep = sleep
        self._last_request: dict[str, float] = {}
        self._robots = _RobotsCache(self._raw_get)

    def _raw_get(self, url: str) -> tuple[int, bytes]:
        req = urllib.request.Request(url, headers={"User-Agent": self.user_agent})
        try:
            with urllib.request.urlopen(req, timeout=self.settings.intel_http_timeout_seconds) as resp:  # noqa: S310 - http(s) only
                return resp.status, resp.read(200_000)
        except urllib.error.HTTPError as exc:
            return exc.code, b""

    def _respect_delay(self, host: str, delay: float | None) -> None:
        wait_for = min(delay or 1.0, 60.0)
        last = self._last_request.get(host)
        if last is not None:
            remaining = wait_for - (time.monotonic() - last)
            if remaining > 0:
                self._sleep(remaining)
        self._last_request[host] = time.monotonic()

    def fetch(self, url: str, *, etag: str | None = None, last_modified: str | None = None) -> FetchResult:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            raise FetchError("unsupported_scheme")
        allowed, delay = self._robots.check(url, self.agent_token)
        if not allowed:
            raise FetchError("robots_disallowed")

        headers = {
            "User-Agent": self.user_agent,
            "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, text/html;q=0.9, */*;q=0.5",
            "Accept-Encoding": "gzip",
        }
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified

        attempts = 1 + self.settings.intel_http_max_retries
        last_error = FetchError("network_error")
        for attempt in range(1, attempts + 1):
            self._respect_delay(parts.netloc, delay)
            req = urllib.request.Request(url, headers=headers)
            retry_after: float | None = None
            try:
                with urllib.request.urlopen(req, timeout=self.settings.intel_http_timeout_seconds) as resp:  # noqa: S310
                    raw = resp.read(MAX_BYTES + 1)
                    if len(raw) > MAX_BYTES:
                        raise FetchError("response_too_large", resp.status)
                    if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
                        raw = gzip.decompress(raw)
                    return FetchResult(
                        url=resp.geturl(),
                        status=resp.status,
                        body=raw,
                        content_type=resp.headers.get("Content-Type", ""),
                        etag=resp.headers.get("ETag"),
                        last_modified=resp.headers.get("Last-Modified"),
                    )
            except urllib.error.HTTPError as exc:
                if exc.code == 304:
                    return FetchResult(url, 304, b"", "", etag, last_modified, not_modified=True)
                last_error = FetchError(f"http_{exc.code}", exc.code)
                if exc.code not in _RETRY_STATUS:
                    raise last_error from None
                header = exc.headers.get("Retry-After") if exc.headers else None
                if header and header.strip().isdigit():
                    retry_after = float(header.strip())
            except FetchError:
                raise
            except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError, OSError) as exc:
                last_error = FetchError("timeout" if "timed out" in str(exc).lower() else "network_error")
            except Exception as exc:  # noqa: BLE001 - e.g. corrupt gzip
                raise FetchError(f"bad_response:{type(exc).__name__}") from None
            if attempt < attempts:
                backoff = min(30.0, 2.0 * (2 ** (attempt - 1)))
                if retry_after is not None:
                    backoff = min(120.0, max(backoff, retry_after))
                logger.info("fetch_retry host=%s attempt=%d kind=%s wait_s=%.0f", parts.netloc, attempt, last_error.kind, backoff)
                self._sleep(backoff)
        raise last_error
