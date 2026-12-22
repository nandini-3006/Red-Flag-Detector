"""IN SIMPLE WORDS:
The list of all sources that are collected, plus the sources that are NOT collected and why (NPCI,
PIB Fact Check, cybercrime.gov.in).
FLOW: settings -> which sources are switched on -> list of collectors for the worker
WHAT'S INSIDE (technical, in easy words):
- COLLECTOR_CLASSES: list of all collector classes; DEFINITIONS: source key -> SourceDefinition.
- build_collectors(settings, fetcher) -> list[Collector]: only the sources enabled in settings.
- UNAVAILABLE_SOURCES: sources we cannot collect (and why).

Which sources are collected, and which requested sources are not (with the verified reason)."""

from __future__ import annotations

from app.config import Settings
from app.intelligence.collectors.base import Collector
from app.intelligence.collectors.certin import CertInAdvisoryCollector
from app.intelligence.collectors.feeds import (
    BleepingComputerCollector,
    KrebsOnSecurityCollector,
    RBIPressReleaseCollector,
    TheHackerNewsCollector,
)
from app.intelligence.collectors.http import HttpFetcher
from app.intelligence.collectors.i4c import I4CAdvisoryCollector, PIBCyberCrimeReleaseCollector

COLLECTOR_CLASSES: list[type[Collector]] = [
    RBIPressReleaseCollector,
    CertInAdvisoryCollector,
    I4CAdvisoryCollector,
    PIBCyberCrimeReleaseCollector,
    TheHackerNewsCollector,
    BleepingComputerCollector,
    KrebsOnSecurityCollector,
]

# Requested sources that are deliberately NOT collected, as verified in December 2026.
UNAVAILABLE_SOURCES: dict[str, str] = {
    "npci": "npci.org.in robots.txt disallows all crawlers except search engines (User-agent: * / Disallow: /); "
    "the site is also a JavaScript application with no server-rendered content.",
    "pib_fact_check": "factcheck.pib.gov.in is a submission form with no public list or feed of fact-checks "
    "(published on X/Telegram only); pib.gov.in RSS returns HTTP 403 to automated clients.",
    "cybercrime_gov_in": "cybercrime.gov.in is a JavaScript application with no server-rendered content or feed; "
    "I4C publishes its public advisories on i4c.mha.gov.in, which is collected. Complaint data is not public.",
}


def build_collectors(settings: Settings, fetcher: HttpFetcher | None = None) -> list[Collector]:
    fetcher = fetcher or HttpFetcher(settings)
    wanted = settings.enabled_intel_sources
    return [cls(fetcher, settings) for cls in COLLECTOR_CLASSES if not wanted or cls.definition.key in wanted]


# Source definitions by key (reprocessing needs each source's relevance settings without fetching).
DEFINITIONS = {cls.definition.key: cls.definition for cls in COLLECTOR_CLASSES}
