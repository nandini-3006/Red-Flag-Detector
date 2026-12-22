"""IN SIMPLE WORDS:
Finds links, website names, phone numbers, UPI IDs, e-mails and risky app names in text, and flags
dangerous-looking links (short links, fake bank look-alikes, strange domains). It never opens a link.
FLOW: text -> find links/numbers/UPI/apps -> normalise -> risk notes for suspicious links
WHAT'S INSIDE (technical, in easy words):
- extract_indicators(text) -> list[ExtractedIndicator]: finds URLs, bare domains, emails / UPI IDs,
  Indian mobile, toll-free and international numbers, APK file names and remote-access apps (AnyDesk ...).
- normalize_url(raw) -> (url, host) | None, registrable_domain(host) -> 'example.co.in', refang('hxxp') -> 'http'.
- is_official_domain(host) -> bool: gov.in / known bank domains.
- domain_risk_notes(host, url) -> list[str]: shortener, risky TLD, look-alike brand words, raw IP ...
- indicator_key(kind, value) -> str, indicator_in_text(candidate, text): used for exact matching.

Extract and normalize suspicious indicators: URLs, domains, Indian phone numbers, UPI IDs, emails,
remote-access / APK app names. Includes deterministic domain risk notes (shorteners, punycode,
lookalikes of Indian banks and services, risky TLDs).

Pure Python, no network calls: we never visit a suspicious link.
"""

from __future__ import annotations

import ipaddress
import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlencode, urlsplit

from app.schemas.intelligence import IndicatorKind

_F = re.IGNORECASE

_TLDS = (
    "com|in|net|org|co|info|xyz|top|online|site|link|live|club|shop|app|me|io|ly|cc|tk|ml|ga|cf|gq|buzz|icu|vip|win|"
    "bid|loan|work|click|support|today|store|tech|cloud|biz|us|uk|gov|nic|bank|sbi|rest|cyou|sbs|cfd|monster|quest|"
    "help|services|pro|in\\.net|ai|gd|to|ws|su|ru|cn"
)
URL_RE = re.compile(r"\b(?:https?://|hxxps?://|www\.)[^\s<>\"'(){}\[\]]+", _F)
BARE_DOMAIN_RE = re.compile(
    r"(?<![@\w.-])((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:" + _TLDS + r"|xn--[a-z0-9-]{2,59}))(?:/[^\s<>\"']*)?(?![\w@-])",
    _F,
)
EMAIL_OR_UPI_RE = re.compile(r"(?<![\w.+-])([a-z0-9][a-z0-9._+-]{0,63})@([a-z][a-z0-9-]{1,63}(?:\.[a-z0-9-]{1,63})*)(?![\w-])", _F)
IN_MOBILE_RE = re.compile(r"(?<![\d+])(?:\+?91[\s-]?|0)?([6-9]\d{2}[\s-]?\d{3}[\s-]?\d{4}|[6-9]\d{4}[\s-]?\d{5})(?!\d)")
TOLL_FREE_RE = re.compile(r"(?<!\d)(1800[\s-]?\d{3}[\s-]?\d{3,4})(?!\d)")
INTL_PHONE_RE = re.compile(r"(?<![\w+])\+(?!91)(\d{1,3})[\s-]?(\d[\d\s-]{6,13}\d)(?!\d)")
APK_RE = re.compile(r"\b[\w.-]{1,80}\.apk\b", _F)
REMOTE_APPS = {
    "anydesk": "AnyDesk",
    "any desk": "AnyDesk",
    "teamviewer": "TeamViewer",
    "team viewer": "TeamViewer",
    "quicksupport": "TeamViewer QuickSupport",
    "quick support": "TeamViewer QuickSupport",
    "rustdesk": "RustDesk",
    "airdroid": "AirDroid",
    "ultraviewer": "UltraViewer",
    "alpemix": "Alpemix",
}
_REMOTE_APP_RE = re.compile(r"\b(" + "|".join(re.escape(k) for k in REMOTE_APPS) + r")\b", _F)

_TRAILING = ".,;:!?)]}'\"*>"
_SHORTENERS = {
    "bit.ly", "tinyurl.com", "t.ly", "goo.gl", "is.gd", "cutt.ly", "rb.gy", "shorturl.at", "tiny.cc", "ow.ly",
    "rebrand.ly", "s.id", "bitly.ws", "v.gd", "shorte.st", "t.co", "lnkd.in", "surl.li", "u.to", "clck.ru", "qr.ae",
}
_RISKY_TLDS = {
    "xyz", "top", "online", "site", "link", "live", "club", "shop", "icu", "buzz", "vip", "win", "bid", "loan", "work",
    "click", "support", "tk", "ml", "ga", "cf", "gq", "cc", "rest", "cyou", "sbs", "cfd", "monster", "quest", "help",
}
_RISKY_WORDS = (
    "kyc", "update", "verify", "verification", "secure", "login", "signin", "reward", "refund", "bonus", "claim", "gift",
    "free", "offer", "unblock", "blocked", "pan-update", "aadhaar", "recharge", "electricity", "billpay", "bill-pay",
    "customs", "parcel", "redeem", "cashback", "lottery", "prize", "account-suspend",
)
# Brand -> registrable domains that are genuinely theirs. Used only to flag lookalikes.
_OFFICIAL_BRAND_DOMAINS: dict[str, set[str]] = {
    "sbi": {"sbi.co.in", "onlinesbi.sbi", "sbi.bank.in", "sbicard.com", "bank.sbi"},
    "hdfc": {"hdfcbank.com", "hdfc.com", "hdfcbank.bank.in"},
    "icici": {"icicibank.com", "icicibank.bank.in"},
    "axis": {"axisbank.com", "axisbank.bank.in"},
    "kotak": {"kotak.com", "kotak.bank.in"},
    "pnb": {"pnbindia.in", "pnb.bank.in"},
    "paytm": {"paytm.com", "paytmbank.com"},
    "phonepe": {"phonepe.com"},
    "npci": {"npci.org.in"},
    "rbi": {"rbi.org.in"},
    "uidai": {"uidai.gov.in"},
    "aadhaar": {"uidai.gov.in"},
    "incometax": {"incometax.gov.in"},
    "epfo": {"epfindia.gov.in"},
    "irctc": {"irctc.co.in"},
    "amazon": {"amazon.in", "amazon.com"},
    "flipkart": {"flipkart.com"},
    "jio": {"jio.com"},
    "airtel": {"airtel.in", "airtel.com"},
    "indiapost": {"indiapost.gov.in"},
    "fedex": {"fedex.com"},
    "dhl": {"dhl.com"},
    "bluedart": {"bluedart.com"},
    "fastag": {"npci.org.in", "ihmcl.co.in"},
    "whatsapp": {"whatsapp.com"},
}
_OFFICIAL_SUFFIXES = (".gov.in", ".nic.in", ".bank.in")
_OFFICIAL_EXTRA = {"cybercrime.gov.in", "sancharsaathi.gov.in", "google.com", "youtube.com"}
_SECOND_LEVEL = {"co", "gov", "org", "net", "ac", "nic", "edu", "res", "gen", "firm", "ind", "bank", "com"}


@dataclass
class ExtractedIndicator:
    kind: IndicatorKind
    value: str
    normalized: str
    risk_notes: list[str] = field(default_factory=list)
    is_official: bool = False


def refang(text: str) -> str:
    """Undo common defanging so 'hxxps://evil[.]com' is analysed as a URL."""
    text = re.sub(r"\[\s*\.\s*\]|\(\s*\.\s*\)|\{\s*\.\s*\}", ".", text)
    text = re.sub(r"\bhxxp(s?)://", r"http\1://", text, flags=_F)
    return text.replace("[:]", ":")


def registrable_domain(host: str) -> str:
    labels = host.lower().strip(".").split(".")
    if len(labels) >= 3 and labels[-2] in _SECOND_LEVEL and len(labels[-1]) == 2:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def _strip_trailing(url: str) -> str:
    while url and url[-1] in _TRAILING:
        url = url[:-1]
    return url


def normalize_url(raw: str) -> tuple[str, str] | None:
    """Return (normalized_url, host). Normalized form: host[:port]/path?sorted-non-tracking-query, lower-cased host,
    no scheme, no 'www.', no trailing slash. None if unparseable."""
    raw = _strip_trailing(refang(raw.strip()))
    if not raw:
        return None
    candidate = raw if re.match(r"^[a-z][a-z0-9+.-]*://", raw, _F) else "http://" + raw
    try:
        parts = urlsplit(candidate)
        host = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
    except ValueError:
        return None
    if not host or "." not in host and not _is_ip(host):
        return None
    try:
        host = host.encode("idna").decode("ascii") if any(ord(c) > 127 for c in host) else host
    except UnicodeError:
        pass
    if host.startswith("www."):
        host = host[4:]
    query = urlencode(
        sorted((k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not k.lower().startswith(("utm_", "fbclid", "gclid")))
    )
    path = parts.path.rstrip("/")
    netloc = host if port in (None, 80, 443) else f"{host}:{port}"
    return f"{netloc}{path}{'?' + query if query else ''}"[:300], host


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def is_official_domain(host: str) -> bool:
    host = host.lower()
    reg = registrable_domain(host)
    if host.endswith(_OFFICIAL_SUFFIXES) or reg in _OFFICIAL_EXTRA:
        return True
    return any(reg in domains for domains in _OFFICIAL_BRAND_DOMAINS.values())


def domain_risk_notes(host: str, url: str = "", *, had_scheme_http: bool = False) -> list[str]:
    notes: list[str] = []
    host = host.lower()
    reg = registrable_domain(host)
    tld = host.rsplit(".", 1)[-1]
    if _is_ip(host):
        notes.append("link points to a raw IP address")
    if reg in _SHORTENERS or host in _SHORTENERS:
        notes.append("link shortener hides the real destination")
    if "xn--" in host:
        notes.append("internationalized (punycode) domain that can imitate a familiar name")
    if tld in _RISKY_TLDS:
        notes.append(f"uses the .{tld} domain ending, common in scam campaigns")
    if not is_official_domain(host):
        compact = host.replace("-", "").replace(".", "")
        for brand, domains in _OFFICIAL_BRAND_DOMAINS.items():
            if brand in compact and reg not in domains:
                notes.append(f"mentions '{brand}' but is not its official domain")
                break
        lowered = (host + url).lower()
        words = [w for w in _RISKY_WORDS if w in lowered]
        if words:
            notes.append("contains bait words: " + ", ".join(words[:3]))
        if host.count("-") >= 3 or len(host) > 40 or host.count(".") >= 4:
            notes.append("unusually long or complex domain name")
        if had_scheme_http:
            notes.append("not using HTTPS")
    return notes


def _norm_phone_in(digits: str) -> str:
    d = re.sub(r"\D", "", digits)
    return "+91" + d[-10:]


def extract_indicators(text: str) -> list[ExtractedIndicator]:
    """Find indicators in free text. Values are kept as evidence; callers decide what to store."""
    text = unicodedata.normalize("NFKC", text)
    work = refang(text)
    found: dict[tuple[IndicatorKind, str], ExtractedIndicator] = {}

    def add(ind: ExtractedIndicator) -> None:
        key = (ind.kind, ind.normalized)
        if key not in found:
            found[key] = ind

    url_spans: list[tuple[int, int]] = []
    for match in URL_RE.finditer(work):
        raw = _strip_trailing(match.group(0))
        url_spans.append((match.start(), match.start() + len(raw)))
        norm = normalize_url(raw)
        if not norm:
            continue
        normalized, host = norm
        http = raw.lower().startswith(("http://", "hxxp://"))
        add(ExtractedIndicator(IndicatorKind.URL, raw[:300], normalized, domain_risk_notes(host, normalized, had_scheme_http=http), is_official_domain(host)))
        add(ExtractedIndicator(IndicatorKind.DOMAIN, host, host, domain_risk_notes(host), is_official_domain(host)))

    email_spans: list[tuple[int, int]] = []
    for match in EMAIL_OR_UPI_RE.finditer(work):
        email_spans.append(match.span())
        user, domain = match.group(1), match.group(2).lower()
        if "." in domain:
            add(ExtractedIndicator(IndicatorKind.EMAIL, match.group(0)[:300], match.group(0).lower()[:300]))
        else:
            add(ExtractedIndicator(IndicatorKind.UPI_ID, match.group(0)[:300], f"{user.lower()}@{domain}"[:300]))

    def inside(spans: list[tuple[int, int]], pos: int) -> bool:
        return any(s <= pos < e for s, e in spans)

    for match in BARE_DOMAIN_RE.finditer(work):
        if inside(url_spans, match.start()) or inside(email_spans, match.start()):
            continue
        raw = _strip_trailing(match.group(0))
        norm = normalize_url(raw)
        if not norm:
            continue
        normalized, host = norm
        add(ExtractedIndicator(IndicatorKind.URL, raw[:300], normalized, domain_risk_notes(host, normalized), is_official_domain(host)))
        add(ExtractedIndicator(IndicatorKind.DOMAIN, host, host, domain_risk_notes(host), is_official_domain(host)))

    for match in IN_MOBILE_RE.finditer(work):
        if inside(url_spans, match.start()):
            continue
        add(ExtractedIndicator(IndicatorKind.PHONE, match.group(0).strip(), _norm_phone_in(match.group(1))))
    for match in TOLL_FREE_RE.finditer(work):
        add(ExtractedIndicator(IndicatorKind.PHONE, match.group(0), re.sub(r"\D", "", match.group(1)), ["toll-free number: verify it on the official website"]))
    for match in INTL_PHONE_RE.finditer(work):
        normalized = "+" + match.group(1) + re.sub(r"\D", "", match.group(2))
        add(ExtractedIndicator(IndicatorKind.PHONE, match.group(0), normalized, ["international number"]))

    for match in _REMOTE_APP_RE.finditer(work):
        name = REMOTE_APPS[match.group(1).lower()]
        add(ExtractedIndicator(IndicatorKind.APP, name, name.lower(), ["remote-access app: gives a stranger control of your phone"]))
    for match in APK_RE.finditer(work):
        add(ExtractedIndicator(IndicatorKind.APP, match.group(0), match.group(0).lower(), ["Android app file sent outside the Play Store"]))

    return list(found.values())


def indicator_key(kind: IndicatorKind | str, normalized: str) -> str:
    return f"{kind.value if isinstance(kind, IndicatorKind) else kind}:{normalized}"


def indicator_in_text(candidate: str, text: str) -> list[ExtractedIndicator]:
    """Used to verify model-extracted indicators: returns the indicators of `candidate` only if each one is
    also found in `text`. Prevents a model from inventing evidence."""
    present = {(i.kind, i.normalized) for i in extract_indicators(text)}
    return [i for i in extract_indicators(candidate) if (i.kind, i.normalized) in present]
