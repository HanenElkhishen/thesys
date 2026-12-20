"""Generic extraction engines, one per data shape (not one per site).

Every engine returns RawRecord items with provenance. Source data is never
altered here: text is preserved as published, and anything unreadable is
routed to OCR or flagged for review instead of being guessed.
"""
import csv
import io
import json
import re
import time
import zipfile
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit
import xml.etree.ElementTree as ET

import requests
from bs4 import BeautifulSoup

DOCUMENT_EXTENSIONS = (".pdf", ".xlsx", ".xls", ".csv", ".docx", ".doc", ".zip")
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")


class FetchError(Exception):
    pass


class RateLimited(FetchError):
    pass


@dataclass
class FetchResult:
    content: bytes
    url: str
    content_type: str = ""
    headers: dict = field(default_factory=dict)
    tls_warning: bool = False

    @property
    def text(self):
        return self.content.decode("utf-8", errors="replace")


@dataclass
class RawRecord:
    title: str = ""
    url: str = ""
    published_at: str = ""
    text: str = ""
    fields: dict = field(default_factory=dict)
    documents: list = field(default_factory=list)
    raw: dict = field(default_factory=dict)
    needs_ocr: bool = False
    ocr_pages: list = field(default_factory=list)  # list[(bytes, mime)]

    def to_jsonable(self):
        return {
            "title": self.title, "url": self.url, "published_at": self.published_at,
            "text": self.text, "fields": self.fields, "documents": self.documents,
            "raw": self.raw, "needs_ocr": self.needs_ocr,
        }


class Fetcher:
    """Polite fetcher: long timeouts for slow sites, bounded retries,
    per-host pacing, hard stop on 429.

    TLS certificate warnings are only proceeded past for hosts explicitly
    flagged as verified official domains in the source config
    (``tls_warning_verified``); verification is never disabled globally
    and login/CAPTCHA/subscription walls are never bypassed.
    """

    DEFAULT_USER_AGENT = "TheSystem/1.0 (+internal data pipeline)"
    DEFAULT_MAX_BYTES = 25 * 1024 * 1024

    def __init__(self, session=None, *, timeout=(10, 90), retries=2,
                 min_interval=1.0, sleep=time.sleep, clock=time.monotonic,
                 max_bytes=DEFAULT_MAX_BYTES, user_agent=DEFAULT_USER_AGENT):
        self.session = session or requests.Session()
        self.timeout = timeout
        self.retries = retries
        self.min_interval = min_interval
        self.sleep = sleep
        self.clock = clock
        self.max_bytes = max_bytes
        self.user_agent = user_agent
        self._last_request = {}

    def _pace(self, host):
        last = self._last_request.get(host)
        if last is not None:
            wait = self.min_interval - (self.clock() - last)
            if wait > 0:
                self.sleep(wait)
        self._last_request[host] = self.clock()

    def fetch(self, url, *, tls_warning_verified=False, method="GET", json_body=None, headers=None):
        host = (urlsplit(url).hostname or "").lower()
        last_error = None
        for attempt in range(self.retries + 1):
            self._pace(host)
            try:
                response = self._request(method, url, json_body, headers)
            except requests.exceptions.SSLError as error:
                if tls_warning_verified and urlsplit(url).scheme == "https":
                    # Verified official domain with a certificate-only
                    # warning: read-only retry for this host only.
                    self._pace(host)
                    response = self._request(method, url, json_body, headers, verify=False)
                    return self._result(response, tls_warning=True)
                raise FetchError(f"TLS error for {host}: {error}") from None
            except requests.RequestException as error:
                last_error = error
                if attempt < self.retries:
                    self.sleep(2 * (attempt + 1))
                    continue
                raise FetchError(f"Could not fetch {url}: {error}") from None
            if response.status_code == 429:
                self._close(response)
                raise RateLimited(f"Source {host} asked to slow down (HTTP 429).")
            if response.status_code in {408, 500, 502, 503, 504} and attempt < self.retries:
                self._close(response)
                self.sleep(2 * (attempt + 1))
                continue
            if not response.ok:
                status = response.status_code
                self._close(response)
                raise FetchError(f"HTTP {status} for {url}")
            return self._result(response)
        raise FetchError(f"Could not fetch {url}: {last_error}")

    def _request(self, method, url, json_body, headers, verify=True):
        merged = {"User-Agent": self.user_agent, **(headers or {})}
        if hasattr(self.session, "request"):
            try:
                return self.session.request(method, url, timeout=self.timeout,
                                            json=json_body, headers=merged,
                                            verify=verify, stream=True)
            except TypeError:  # minimal test doubles without stream/headers
                return self.session.request(method, url, timeout=self.timeout,
                                            json=json_body, headers=merged, verify=verify)
        try:
            return self.session.get(url, timeout=self.timeout, verify=verify,
                                    headers=merged, stream=True)
        except TypeError:
            return self.session.get(url, timeout=self.timeout, verify=verify)

    @staticmethod
    def _close(response):
        close = getattr(response, "close", None)
        if callable(close):
            close()

    def _read_capped(self, response, url):
        declared = response.headers.get("Content-Length") if hasattr(response, "headers") else None
        if declared is not None:
            try:
                if int(declared) > self.max_bytes:
                    raise FetchError(
                        f"Response from {url} exceeds size cap "
                        f"({declared} > {self.max_bytes} bytes).")
            except (TypeError, ValueError):
                pass
        if hasattr(response, "iter_content"):
            chunks, total = [], 0
            for chunk in response.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                total += len(chunk)
                if total > self.max_bytes:
                    raise FetchError(
                        f"Response from {url} exceeds size cap ({self.max_bytes} bytes).")
                chunks.append(chunk)
            return b"".join(chunks)
        content = response.content or b""
        if len(content) > self.max_bytes:
            raise FetchError(
                f"Response from {url} exceeds size cap ({self.max_bytes} bytes).")
        return content

    def _result(self, response, tls_warning=False):
        try:
            content = self._read_capped(response, response.url)
        finally:
            self._close(response)
        return FetchResult(
            content=content,
            url=response.url,
            content_type=(response.headers.get("Content-Type", "").partition(";")[0].lower()),
            headers=dict(response.headers),
            tls_warning=tls_warning,
        )


def _clean_text(node):
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


def _document_links(soup, base_url):
    docs, images = [], []
    for anchor in soup.select("a[href]"):
        href = urljoin(base_url, anchor["href"])
        path = urlsplit(href).path.lower()
        if path.endswith(DOCUMENT_EXTENSIONS):
            docs.append(href)
        elif path.endswith(IMAGE_EXTENSIONS):
            images.append(href)
    for image in soup.select("img[src]"):
        src = urljoin(base_url, image["src"])
        if urlsplit(src).path.lower().endswith(IMAGE_EXTENSIONS):
            images.append(src)
    return list(dict.fromkeys(docs)), list(dict.fromkeys(images))


_NAV_RE = re.compile(r"(nav|menu|footer|header|sidebar|social|pagination|breadcrumb|cookie|toolbar|topbar)", re.I)
_EXCLUDE_HREF_RE = re.compile(r"(login|logout|register|sign[-_ ]?in|sign[-_ ]?up|cart|checkout|search|wp-admin|feed|rss|#)", re.I)
_GENERIC_TITLES = {"home", "about", "about us", "contact", "contact us", "read more", "more",
                   "click here", "details", "view", "next", "previous", "prev", "الرئيسية",
                   "اتصل بنا", "من نحن", "المزيد", "التفاصيل", "التالي", "السابق"}
_OPP_KEYWORDS = ("tender", "procurement", "notice", "announcement", "opportunit", "grant",
                 "event", "program", "competition", "call for", "rfp", "rfq", "bid",
                 "مناقص", "ممارس", "إعلان", "اعلان", "عطاء", "فرص", "منح", "مسابق",
                 "فعالي", "برنامج", "دعوة", "توريد", "مزايد")
_DATE_RE = re.compile(r"(20\d{2}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]20\d{2})")
_DEADLINE_LABEL_RE = re.compile(
    r"(deadline|closing date|submission date|آخر موعد|الموعد النهائي|تاريخ الإغلاق|موعد التقديم)"
    r"[^0-9]{0,30}(20\d{2}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]20\d{2})", re.I)

_MONTHS = {name: index for index, name in enumerate(
    ("january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"), start=1)}
_MONTHS.update({name[:3]: number for name, number in list(_MONTHS.items())})
_MONTHS.update({"يناير": 1, "فبراير": 2, "مارس": 3, "أبريل": 4, "ابريل": 4,
                "مايو": 5, "يونيو": 6, "يوليو": 7, "أغسطس": 8, "اغسطس": 8,
                "سبتمبر": 9, "أكتوبر": 10, "اكتوبر": 10, "نوفمبر": 11,
                "ديسمبر": 12})
_MONTH_ALT = "|".join(sorted(_MONTHS, key=len, reverse=True))
_DATE_TEXT_RE = (
    r"(?:\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:" + _MONTH_ALT + r")\.?\s*,?\s*20\d{2}"
    r"|(?:" + _MONTH_ALT + r")\.?\s+\d{1,2}(?:st|nd|rd|th)?\s*,?\s*20\d{2}"
    r"|20\d{2}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.]20\d{2})")
_DEADLINE_TEXT_RE = re.compile(
    r"(?:application deadline|deadline to apply|submission deadline|"
    r"registration deadline|applications?\s+(?:close|closes|closing)|"
    r"registration\s+(?:close|closes|closing)|apply\s+(?:by|before)|close[sd]?|closing|"
    r"closing date|deadline|آخر موعد(?:\s+للتقديم)?|الموعد النهائي|"
    r"تاريخ الإغلاق|ينتهي التقديم|موعد التقديم)"
    r"[^0-9A-Za-z\u0600-\u06FF]{0,20}(" + _DATE_TEXT_RE + r")", re.I)
# Yearless labelled dates ("Applications Close Dec. 31st") are only used
# when the source config carries an evidence-backed ``deadline_year``;
# the year is never guessed from the current date.
_DEADLINE_YEARLESS_RE = re.compile(
    r"(?:application deadline|deadline to apply|submission deadline|"
    r"registration deadline|applications?\s+(?:close|closes|closing)|"
    r"registration\s+(?:close|closes|closing)|apply\s+(?:by|before)|close[sd]?|closing|"
    r"closing date|deadline|آخر موعد(?:\s+للتقديم)?|الموعد النهائي|"
    r"تاريخ الإغلاق|ينتهي التقديم|موعد التقديم)"
    r"[^0-9A-Za-z\u0600-\u06FF]{0,20}"
    r"(\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:" + _MONTH_ALT + r")\.?"
    r"|(?:" + _MONTH_ALT + r")\.?\s+\d{1,2}(?:st|nd|rd|th)?)(?!\s*,?\s*20\d{2})",
    re.I)


def _parse_date_text(value, default_year=None):
    """Parse a published date phrase to ISO, or '' when unparseable."""
    text = " ".join(str(value or "").split()).strip(" .,")
    match = re.fullmatch(r"(20\d{2})[-/](\d{1,2})[-/](\d{1,2})", text)
    if match:
        year, month, day = (int(part) for part in match.groups())
    else:
        match = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](20\d{2})", text)
        if match:
            day, month, year = (int(part) for part in match.groups())
        else:
            match = re.fullmatch(
                r"(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?([^\s,.]+)\.?"
                r"(?:\s*,?\s*(20\d{2}))?", text, re.I)
            if match and match.group(2).lower() in _MONTHS:
                day = int(match.group(1))
                month = _MONTHS[match.group(2).lower()]
                year = int(match.group(3)) if match.group(3) else default_year
            else:
                match = re.fullmatch(
                    r"([^\s,.]+)\.?\s+(\d{1,2})(?:st|nd|rd|th)?"
                    r"(?:\s*,?\s*(20\d{2}))?", text, re.I)
                if not match or match.group(1).lower() not in _MONTHS:
                    return ""
                month = _MONTHS[match.group(1).lower()]
                day = int(match.group(2))
                year = int(match.group(3)) if match.group(3) else default_year
    if not year:
        return ""
    try:
        from datetime import date
        return date(int(year), int(month), int(day)).isoformat()
    except (TypeError, ValueError):
        return ""


def extract_deadline_from_text(text, config=None):
    """First explicitly labelled deadline in published text, as ISO.

    Only dates attached to a deadline/closing label count; event dates,
    publication dates and other bare dates are never substituted. A
    per-source ``deadline_regex`` (group 1 = date phrase) may narrow the
    match for a known page shape, and ``deadline_year`` may supply the
    year for a yearless labelled date when that year is evidence-backed
    in the registry config. Returns '' when no labelled date is proven.
    """
    config = config or {}
    text = " ".join(str(text or "").split())
    if not text:
        return ""
    pattern = config.get("deadline_regex")
    if pattern:
        match = re.search(pattern, text, re.I)
        if match:
            return _parse_date_text(match.group(1),
                                    default_year=config.get("deadline_year"))
        return ""
    # Earliest labelled deadline wins: a yearless deadline in the main
    # announcement must not be overridden by a full date in later
    # related-posts/sidebar text on the same page.
    candidates = []
    match = _DEADLINE_TEXT_RE.search(text)
    if match:
        candidates.append((match.start(), match.group(1), None))
    if config.get("deadline_year"):
        match = _DEADLINE_YEARLESS_RE.search(text)
        if match:
            candidates.append((match.start(), match.group(1),
                               config["deadline_year"]))
    if not candidates:
        return ""
    _, phrase, default_year = min(candidates)
    return _parse_date_text(phrase, default_year=default_year)


def _in_chrome(node):
    """True if node sits inside nav/header/footer/aside/form or chrome-classed ancestor."""
    for parent in node.parents:
        if getattr(parent, "name", None) in {"nav", "header", "footer", "aside", "form"}:
            return True
        ident = " ".join(parent.get("class", []) + [parent.get("id", "")]) if hasattr(parent, "get") else ""
        if ident and _NAV_RE.search(ident):
            return True
    return False


def _link_allowed(url, title, config):
    if not url or url.startswith(("javascript:", "mailto:", "tel:")):
        return False
    include = config.get("link_include")
    if include and not re.search(include, url, re.I):
        return False
    exclude = config.get("link_exclude")
    if exclude and re.search(exclude, url, re.I):
        return False
    if title.strip().lower() in _GENERIC_TITLES:
        return False
    return True


def _score_link(url, title, context_text):
    score = 0
    haystack = (url + " " + title).lower()
    if any(k in haystack for k in _OPP_KEYWORDS):
        score += 3
    if len(title) >= 20:
        score += 2
    elif len(title) >= 12:
        score += 1
    if len(title.split()) >= 3:
        score += 1
    if _DATE_RE.search(context_text or ""):
        score += 2
    if re.search(r"/(20\d{2}|\d{3,})(/|$|[-_])", urlsplit(url).path):
        score += 1
    return score


def _extract_dates(item, config):
    published = deadline = ""
    for key, attr in (("date_selector", "published"), ("deadline_selector", "deadline")):
        selector = config.get(key)
        if selector:
            node = item.select_one(selector)
            if node is not None:
                value = node.get("datetime") or _clean_text(node)
                if attr == "published":
                    published = value
                else:
                    deadline = value
    if not published:
        node = item.select_one("time[datetime], .date, .published, .post-date")
        if node is not None:
            published = node.get("datetime") or _clean_text(node)
    text = _clean_text(item)
    if not deadline:
        deadline = extract_deadline_from_text(text, config)
    return published, deadline


def _field_selectors(node, config):
    """Per-source field extraction: config field_selectors {field: css}
    and field_patterns {field: regex-with-one-group} over node text.
    Only values actually present on the page; never inferred."""
    fields = {}
    for field, selector in (config.get("field_selectors") or {}).items():
        # "time[datetime]@datetime" reads an attribute instead of text.
        css, _, attr = selector.partition("@")
        # ".@data-deadline" reads an attribute of the item node itself
        # (naturefunding rows carry data-deadline/data-where).
        found = node if css in ("", ".") else node.select_one(css)
        value = (str(found.get(attr) or "").strip() if found and attr
                 else _clean_text(found) if found else "")
        if value:
            fields[field] = value
    text = _clean_text(node)
    for field, pattern in (config.get("field_patterns") or {}).items():
        if field in fields:
            continue
        match = re.search(pattern, text)
        if match and match.groups() and match.group(1).strip():
            fields[field] = " ".join(match.group(1).split())[:200]
    return fields


def parse_html_listing(html, base_url, config=None):
    """Listing page -> records with precision filtering.

    Config (per source, in sources.json): item_selector, link_selector,
    title_selector, date_selector, deadline_selector, link_include /
    link_exclude (regex on URL), min_title_length, max_items,
    min_link_score (generic fallback threshold, default 4).
    Without item_selector, links are scored (opportunity keywords, title
    length, nearby date) and nav/header/footer/social/pagination chrome
    is excluded, so generic extraction no longer returns site navigation.
    """
    config = config or {}
    soup = BeautifulSoup(html, "html.parser")
    records, seen = [], set()
    min_title = int(config.get("min_title_length", 8))
    max_items = int(config.get("max_items", 500))

    def add(title, url, text, fields=None, published="", deadline=""):
        title = " ".join((title or "").split())
        key = (url.rstrip("/"), title.lower())
        if not title or len(title) < min_title or key in seen:
            return
        if url and url.rstrip("/") == base_url.rstrip("/"):
            return
        if not _link_allowed(url, title, config):
            return
        if config.get("title_include") and not re.search(config["title_include"], title, re.I):
            return
        if config.get("title_exclude") and re.search(config["title_exclude"], title, re.I):
            return
        seen.add(key)
        merged = dict(fields or {})
        if deadline:
            merged.setdefault("Deadline", deadline)
        records.append(RawRecord(
            title=title, url=url, published_at=published, text=text,
            fields=merged, raw={"listing_html_text": text}))

    # 1) Tables with real data rows (skip 1-column layout tables).
    # An explicit item_selector is authoritative: table rows would
    # otherwise win dedup and lose the configured field_selectors
    # (naturefunding org/deadline/where live on the row element).
    table_selector = config.get("table_selector") or "table"
    for table in soup.select(table_selector) if not config.get("item_selector") else []:
        if not config.get("table_selector") and _in_chrome(table):
            continue
        headers = [_clean_text(th) for th in table.select("tr th")]
        rows = table.select(":scope > tbody > tr, :scope > tr") or table.select("tr")
        for row in rows:
            cells = row.find_all("td", recursive=False) or row.find_all("td")
            if len(cells) < 2:
                continue
            values = [_clean_text(c) for c in cells]
            anchor = row.find("a", href=True)
            fields = {}
            if headers and len(headers) == len(values):
                fields = {h: v for h, v in zip(headers, values) if h}
            title = _clean_text(anchor) if anchor else max(values, key=len, default="")
            url = urljoin(base_url, anchor["href"]) if anchor else ""
            deadline = ""
            for header, value in fields.items():
                if re.search(r"deadline|closing|إغلاق|نهائي", header, re.I):
                    deadline = value
            add(title, url, " | ".join(v for v in values if v), fields, deadline=deadline)
    if records and not config.get("item_selector"):
        return records[:max_items]

    # 2) Explicit item selector: trust it, still apply link filters.
    if config.get("item_selector"):
        for item in soup.select(config["item_selector"]):
            anchor = item if item.name == "a" and item.get("href") else \
                item.select_one(config.get("link_selector") or "a[href]")
            if anchor is None or not anchor.get("href"):
                continue
            url = urljoin(base_url, anchor["href"])
            title_node = item.select_one(config["title_selector"]) if config.get("title_selector") else None
            title = _clean_text(title_node) or _clean_text(anchor) or _clean_text(item.select_one("h1,h2,h3,h4"))
            if title.strip().lower() in _GENERIC_TITLES or len(title) < min_title:
                heading = _clean_text(item.select_one("h1,h2,h3,h4"))
                title = heading or _clean_text(item).split(" Grant :")[0][:160]
            published, deadline = _extract_dates(item, config)
            fields = _field_selectors(item, config)
            add(title, url, _clean_text(item), fields=fields,
                published=published, deadline=deadline)
        return records[:max_items]

    # 3) Generic scored-link fallback.
    min_score = int(config.get("min_link_score", 4))
    for anchor in soup.select("a[href]"):
        if _in_chrome(anchor):
            continue
        href = anchor["href"].strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        url = urljoin(base_url, href)
        if _EXCLUDE_HREF_RE.search(urlsplit(url).path + "?" + urlsplit(url).query):
            continue
        if urlsplit(url).netloc and urlsplit(base_url).netloc and \
                urlsplit(url).netloc != urlsplit(base_url).netloc:
            # Cross-domain links are usually social/partners; keep only
            # document links or explicitly included ones.
            if not urlsplit(url).path.lower().endswith(DOCUMENT_EXTENSIONS) \
                    and not config.get("link_include"):
                continue
        title = _clean_text(anchor) or anchor.get("title", "")
        container = anchor.find_parent(["article", "li", "div", "tr"]) or anchor
        context = _clean_text(container)[:400]
        if _score_link(url, title, context) < min_score:
            continue
        published, deadline = _extract_dates(container, config)
        add(title, url, context, published=published, deadline=deadline)
    return records[:max_items]


def parse_html_detail(html, url, config=None):
    config = config or {}
    soup = BeautifulSoup(html, "html.parser")
    # detail_root_selector scopes detail text so related-post cards inside
    # <main> cannot contaminate deadline/fields (MENA Startup Digest).
    root = (soup.select_one(config["detail_root_selector"])
            if config.get("detail_root_selector") else None) \
        or soup.select_one("main, article, .entry-content, .content") or soup.body or soup
    # Related/similar cards contaminate deadline + classification
    # (FreeTender "More from this buyer" carries award-notice text).
    for heading in root.find_all(["h2", "h3", "h4"]):
        if re.search(r"more from|similar|related|ذات صلة|منشورات مشابهة",
                     _clean_text(heading), re.I):
            container = heading.find_parent(["section", "div", "aside"]) or heading
            container.decompose()
    # A single-call page may carry a marketing H1; the registry may name
    # the published opportunity title explicitly (evidence in config).
    title = (str(config.get("record_title") or "").strip()
             or _clean_text(soup.select_one("h1")) or _clean_text(soup.title))
    meta_date = soup.find("meta", attrs={"property": "article:published_time"})
    published = meta_date.get("content", "") if meta_date else ""
    if not published:
        time_node = soup.select_one("time[datetime]")
        published = time_node.get("datetime", "") if time_node else ""
    documents, images = _document_links(root, url)
    fields = {}
    for row in root.select("table tr"):
        cells = row.find_all(["th", "td"])
        if len(cells) == 2:
            key, value = _clean_text(cells[0]), _clean_text(cells[1])
            if key and value:
                fields[key] = value
    text = _clean_text(root)
    if not any(key.strip().lower() in {"deadline", "application deadline"}
               for key in fields):
        deadline = extract_deadline_from_text(text, config)
        if deadline:
            fields["Deadline"] = deadline
    # Evidence-backed adapter config for single-call pages whose layout
    # does not label the organizer; never inferred from the domain.
    if config.get("organization"):
        fields.setdefault("organization", str(config["organization"]))
    for key, value in (config.get("record_fields") or {}).items():
        if value not in (None, ""):
            fields.setdefault(key, value)
    for key, value in _field_selectors(root, config).items():
        fields.setdefault(key, value)
    # Funder/official call link published on the detail page
    # (naturefunding: "Go to the funder's call page").
    for anchor in soup.select("a[href]"):
        label = _clean_text(anchor).lower()
        href = urljoin(url, anchor["href"])
        if ("funder" in label and "call page" in label) or label == "call page":
            if href.startswith("http") and urlsplit(href).netloc != urlsplit(url).netloc:
                fields.setdefault("funder_url", href)
                break
    # EgyptInnovate embeds event data in page JS (event_info/author);
    # the rendered detail text is empty without a browser.
    raw_html = html if isinstance(html, str) else ""
    match = re.search(r'event_info:\$R\[\d+\]=\{website_link:"([^"]*)"'
                      r'.*?start_at:"(\d{4}-\d{2}-\d{2})[^"]*"'
                      r'(?:,end_at:"(\d{4}-\d{2}-\d{2})[^"]*")?'
                      r'(?:,event_format:"([^"]*)")?', raw_html, re.S)
    if match:
        if match.group(1):
            fields.setdefault("application_url", match.group(1))
        fields.setdefault("start_date", match.group(2))
        if match.group(3):
            fields.setdefault("end_date", match.group(3))
        if match.group(4):
            fields.setdefault("event_format", match.group(4))
        address = re.search(r'address:"([^"]*)"', raw_html[match.start():match.start() + 4000])
        if address and address.group(1).strip():
            fields.setdefault("location", address.group(1).strip())
        author = re.search(r'author:\$R\[\d+\]=\{id:"[^"]*",name:"([^"]+)"', raw_html)
        if author:
            fields.setdefault("organization", author.group(1))
        body = re.search(r'body:"((?:[^"\\]|\\.)*)"', raw_html)
        if body and len(_clean_text(root)) < 40:
            body_text = _strip_html(body.group(1).replace("\\x3C", "<")
                                    .replace('\\"', '"'))
            if body_text:
                fields.setdefault("_body_text", body_text)
    # EgyptInnovate Challenge Center detail: first challenge_info block
    # is the record itself (later ones are related challenges).
    challenge = re.search(r'challenge_info:\$R\[\d+\]=\{.*?deadline:'
                          r'"(\d{4}-\d{2}-\d{2})[^"]*"', raw_html, re.S)
    if challenge:
        fields.setdefault("Deadline", challenge.group(1))
        author = re.search(r'author:\$R\[\d+\]=\{id:"[^"]*",name:"([^"]+)"',
                           raw_html)
        if author:
            fields.setdefault("organization", author.group(1))
        body = re.search(r'body:"((?:[^"\\]|\\.)*)"', raw_html)
        if body and len(_clean_text(root)) < 40:
            body_text = _strip_html(body.group(1).replace("\\x3C", "<")
                                    .replace('\\"', '"'))
            if body_text:
                fields.setdefault("_body_text", body_text)
    detail_text = fields.pop("_body_text", "") or _clean_text(root)
    return RawRecord(
        title=title, url=url, published_at=published, text=detail_text,
        fields=fields, documents=documents,
        raw={"images": images, "detail": True},
        needs_ocr=bool(images) and len(detail_text) < 40,
        ocr_pages=[],
    )


def _strip_html(value):
    if not isinstance(value, str):
        return value
    return _clean_text(BeautifulSoup(value, "html.parser"))


def parse_wordpress_posts(payload, base_url=""):
    """WordPress REST /wp-json/wp/v2/posts payload -> records."""
    records = []
    for post in payload if isinstance(payload, list) else []:
        if not isinstance(post, dict):
            continue
        title = _strip_html((post.get("title") or {}).get("rendered", ""))
        content = (post.get("content") or {}).get("rendered", "")
        excerpt = (post.get("excerpt") or {}).get("rendered", "")
        documents, images = [], []
        if content:
            documents, images = _document_links(BeautifulSoup(content, "html.parser"), post.get("link", base_url))
        # Featured media (notice image often lives only there, e.g. Hot
        # Information: 0/20 posts carry uploads images in content).
        embedded = ((post.get("_embedded") or {}).get("wp:featuredmedia") or [])
        for media in embedded:
            if isinstance(media, dict) and media.get("source_url"):
                images.append(media["source_url"])
        images = list(dict.fromkeys(images))
        text = _strip_html(content) or _strip_html(excerpt)
        # External official/apply link published in the post body; the
        # aggregator link itself is never the organization's link.
        fields = {}
        if content:
            own_host = urlsplit(post.get("link", "") or base_url).netloc
            for anchor in BeautifulSoup(content, "html.parser").select("a[href]"):
                href = anchor["href"].strip()
                label = _clean_text(anchor).lower()
                if not href.startswith("http") or urlsplit(href).netloc == own_host:
                    continue
                if urlsplit(href).path.lower().endswith(DOCUMENT_EXTENSIONS):
                    continue
                if any(k in label for k in ("apply", "official", "more info",
                                            "click here", "visit", "website",
                                            "register", "application")):
                    fields["application_url"] = href
                    break
        records.append(RawRecord(
            title=title, url=post.get("link", ""), published_at=post.get("date", ""),
            text=text, fields=fields,
            documents=documents,
            raw={"wp_id": post.get("id"), "images": images, "slug": post.get("slug"),
                 "categories": post.get("categories"),
                 "featured_media": post.get("featured_media")},
            needs_ocr=bool(images) and len(text) < 200,
        ))
    return records


def _dig(data, path):
    current = data
    for part in (path or "").split("."):
        if not part:
            continue
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list) and part.isdigit():
            current = current[int(part)]
        else:
            return None
    return current


def parse_json_api(payload, config=None):
    """Generic JSON API: config items_path + field_map {record_attr: json.path}."""
    config = config or {}
    items = _dig(payload, config.get("items_path", "")) if config.get("items_path") else payload
    if isinstance(items, dict):
        items = items.get("items") or items.get("results") or items.get("data") or [items]
    field_map = config.get("field_map") or {}
    records = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        values = {}
        for attr, path in field_map.items():
            value = _dig(item, path)
            if value is not None:
                values[attr] = _strip_html(value) if isinstance(value, str) else value
        title = values.pop("title", "") or _strip_html(item.get("title") or item.get("name") or "")
        url = values.pop("url", "") or item.get("url") or item.get("link") or ""
        if not url and config.get("url_template"):
            try:
                url = config["url_template"].format(**item)
            except (KeyError, IndexError):
                url = ""
        published = values.pop("published_at", "") or item.get("date") or item.get("published_at") or ""
        text = values.pop("text", "") or _strip_html(item.get("description") or item.get("summary") or "")
        records.append(RawRecord(
            title=str(title), url=str(url), published_at=str(published), text=str(text),
            fields={k: v for k, v in values.items()},
            raw={"json_item": item},
        ))
    return records


def parse_rss(xml_text, base_url=""):
    root = ET.fromstring(xml_text)
    records = []
    for item in root.iter("item"):
        def text_of(tag):
            node = item.find(tag)
            return (node.text or "").strip() if node is not None and node.text else ""
        records.append(RawRecord(
            title=text_of("title"), url=text_of("link"),
            published_at=text_of("pubDate"), text=_strip_html(text_of("description")),
            raw={"guid": text_of("guid")},
        ))
    atom = "{http://www.w3.org/2005/Atom}"
    for entry in root.iter(f"{atom}entry"):
        def atext(tag):
            node = entry.find(f"{atom}{tag}")
            return (node.text or "").strip() if node is not None and node.text else ""
        link_node = entry.find(f"{atom}link")
        records.append(RawRecord(
            title=atext("title"),
            url=link_node.get("href", "") if link_node is not None else "",
            published_at=atext("published") or atext("updated"),
            text=_strip_html(atext("summary") or atext("content")),
            raw={"guid": atext("id")},
        ))
    return records


def parse_pdf(content, url=""):
    """Text PDFs are read directly; scanned pages are rendered for OCR."""
    import pymupdf
    document = pymupdf.open(stream=content, filetype="pdf")
    pages_text, ocr_pages = [], []
    for page in document:
        text = page.get_text().strip()
        if text:
            pages_text.append(text)
        else:
            pixmap = page.get_pixmap(dpi=200)
            ocr_pages.append((pixmap.tobytes("png"), "image/png"))
    title = ""
    if pages_text:
        title = pages_text[0].splitlines()[0][:200]
    return RawRecord(
        title=title, url=url, text="\n\n".join(pages_text),
        raw={"pdf_pages": len(document), "scanned_pages": len(ocr_pages)},
        needs_ocr=bool(ocr_pages), ocr_pages=ocr_pages,
    )


def parse_spreadsheet(content, url=""):
    records = []
    if urlsplit(url).path.lower().endswith(".csv") or content[:200].count(b",") > 2 and b"PK" != content[:2]:
        text = content.decode("utf-8-sig", errors="replace")
        for row in csv.DictReader(io.StringIO(text)):
            clean = {k.strip(): (v or "").strip() for k, v in row.items() if k}
            title = next(iter(clean.values()), "")
            records.append(RawRecord(title=title, url=url, text=" | ".join(clean.values()),
                                     fields=clean, raw={"row": clean}))
        return records
    from openpyxl import load_workbook
    workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    for sheet in workbook.worksheets:
        rows = list(sheet.iter_rows(values_only=True))
        if not rows:
            continue
        headers = [str(h).strip() if h is not None else "" for h in rows[0]]
        for values in rows[1:]:
            clean = {h: ("" if v is None else str(v).strip()) for h, v in zip(headers, values) if h}
            if not any(clean.values()):
                continue
            records.append(RawRecord(
                title=next(iter(clean.values()), ""), url=url,
                text=" | ".join(clean.values()), fields=clean,
                raw={"sheet": sheet.title, "row": clean},
            ))
    return records


def parse_docx(content, url=""):
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        root = ET.fromstring(archive.read("word/document.xml"))
    paragraphs, fields = [], {}
    for para in root.iter(f"{{{ns['w']}}}p"):
        text = "".join(t.text or "" for t in para.iter(f"{{{ns['w']}}}t")).strip()
        if text:
            paragraphs.append(text)
    for table in root.iter(f"{{{ns['w']}}}tbl"):
        for row in table.iter(f"{{{ns['w']}}}tr"):
            cells = ["".join(t.text or "" for t in cell.iter(f"{{{ns['w']}}}t")).strip()
                     for cell in row.iter(f"{{{ns['w']}}}tc")]
            if len(cells) == 2 and cells[0] and cells[1]:
                fields[cells[0]] = cells[1]
    return RawRecord(
        title=paragraphs[0][:200] if paragraphs else "", url=url,
        text="\n".join(paragraphs), fields=fields, raw={"docx": True},
    )


def ocr_image(image, mime_type, *, provider, api_key, session=None, recognizer=None):
    """Route an image to the existing OCR providers. The key is used for
    this request only and is never stored or logged."""
    if recognizer is not None:
        return recognizer(image, mime_type)
    from ocr import recognize
    return recognize(session or requests.Session(), provider, api_key, image, mime_type)


def extract_document(content, url, content_type="", config=None, *, ocr=None):
    """Dispatch a downloaded document by shape. ``ocr`` is an optional
    callable (image_bytes, mime) -> text for scanned material."""
    path = urlsplit(url).path.lower()
    if path.endswith(".pdf") or "pdf" in content_type:
        record = parse_pdf(content, url)
        if record.needs_ocr and ocr is not None:
            texts = [ocr(image, mime) for image, mime in record.ocr_pages]
            record.text = "\n\n".join(t for t in texts if t)
            record.needs_ocr = not bool(record.text)
            record.raw["ocr"] = True
        return [record]
    if path.endswith((".xlsx", ".xls", ".csv")) or "spreadsheet" in content_type or "csv" in content_type:
        return parse_spreadsheet(content, url)
    if path.endswith(".docx") or "wordprocessingml" in content_type:
        return [parse_docx(content, url)]
    if path.endswith(IMAGE_EXTENSIONS) or content_type.startswith("image/"):
        mime = content_type or "image/jpeg"
        text = ocr(content, mime) if ocr is not None else ""
        return [RawRecord(title="", url=url, text=text or "", needs_ocr=not bool(text),
                          ocr_pages=[(content, mime)], raw={"image": True})]
    return [parse_html_detail(content.decode("utf-8", errors="replace"), url, config)]


def parse_inertia_tenders(html, base_url):
    """eProcure Portal (Inertia.js): tender rows live in data-page props,
    not rendered HTML, so generic listing extraction found 0 records."""
    soup = BeautifulSoup(html, "html.parser")
    node = soup.find(attrs={"data-page": True})
    if node is None:
        return []
    try:
        data = json.loads(node["data-page"])
    except (ValueError, TypeError):
        return []
    items = (((data.get("props") or {}).get("tenders") or {}).get("data")) or []
    records = []
    for item in items:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        org = (item.get("organization") or {}).get("name", "")
        country = (item.get("country") or {}).get("name", "")
        categories = [c.get("name", "") for c in item.get("categories") or []]
        close = ((item.get("close_at") or {}).get("local_iso") or "")[:10]
        slug = item.get("slug") or ""
        url = urljoin(base_url, f"/en/tenders/{slug}") if slug else base_url
        text = _strip_html(item.get("description") or "")
        fields = {"organization": org, "country": country,
                  "sector": categories[0] if categories else "",
                  "Deadline": close}
        records.append(RawRecord(
            title=item["name"], url=url,
            published_at=((item.get("advertisement_at") or {}).get("local_iso") or "")[:10],
            text=text or item["name"],
            fields={k: v for k, v in fields.items() if v},
            raw={"inertia_id": item.get("id"), "categories": categories}))
    return records


ADAPTERS = (
    "html_listing", "html_detail", "wordpress_api", "json_api", "rss",
    "pdf", "spreadsheet", "docx", "image_ocr", "hot_information",
)


def discover(source, fetcher, *, ocr=None, detail_limit=50):
    """Fetch a source's listing and return RawRecords.

    With config ``follow_detail`` the listing links are opened and parsed
    as detail pages/documents, so listing-only titles gain full text.
    """
    config = source.config or {}
    adapter = source.adapter
    if adapter in {"hot_information", "wordpress_api"} and config.get("wordpress_categories"):
        # Build the WP REST endpoint from config instead of fetching the
        # site homepage (registry URL) verbatim.
        from urllib.parse import urlencode
        endpoint = config.get("discovery_endpoint") or (
            source.url.rstrip("/") + "/wp-json/wp/v2/posts")
        params = {"categories": ",".join(str(c) for c in config["wordpress_categories"]),
                  "per_page": int(config.get("per_page", 100)),
                  "_embed": "wp:featuredmedia"}
        for key in ("after", "before", "search"):
            if config.get(key):
                params[key] = config[key]
        result = fetcher.fetch(endpoint + "?" + urlencode(params),
                               tls_warning_verified=source.tls_warning_verified)
        records = parse_wordpress_posts(json.loads(result.text), source.url)
        if adapter == "hot_information":
            for record in records:
                # Deadline/details exist only inside the notice image.
                record.needs_ocr = True
                record.raw["hot_information"] = True
        return records
    if adapter == "json_api" and (config.get("method") or config.get("headers")):
        result = fetcher.fetch(config.get("endpoint") or source.url,
                               tls_warning_verified=source.tls_warning_verified,
                               method=config.get("method", "GET"),
                               json_body=config.get("json_body"),
                               headers=config.get("headers"))
        return parse_json_api(json.loads(result.text), config)
    result = fetcher.fetch(source.url, tls_warning_verified=source.tls_warning_verified,
                           headers=config.get("headers"))
    if adapter == "wordpress_api":
        records = parse_wordpress_posts(json.loads(result.text), source.url)
    elif adapter == "json_api":
        records = parse_json_api(json.loads(result.text), config)
    elif adapter == "rss":
        records = parse_rss(result.text, source.url)
    elif adapter in {"pdf", "spreadsheet", "docx", "image_ocr"}:
        records = extract_document(result.content, result.url, result.content_type, config, ocr=ocr)
    elif adapter == "html_detail":
        records = [parse_html_detail(result.text, result.url, config)]
    elif config.get("inertia_tenders"):
        records = parse_inertia_tenders(result.text, result.url)
    else:  # html_listing
        records = parse_html_listing(result.text, result.url, config)
        pagination = config.get("pagination") or {}
        template = pagination.get("url_template")
        if template:
            seen_urls = {r.url for r in records}
            for page in range(int(pagination.get("start_page", 2)),
                              int(pagination.get("max_pages", 3)) + 1):
                page_url = template.replace("{page}", str(page))
                try:
                    page_result = fetcher.fetch(
                        page_url, tls_warning_verified=source.tls_warning_verified)
                except FetchError:
                    break
                page_records = parse_html_listing(page_result.text, page_result.url, config)
                fresh = [r for r in page_records if r.url not in seen_urls]
                if not fresh:
                    break
                seen_urls.update(r.url for r in fresh)
                records.extend(fresh)

    if config.get("follow_detail") or config.get("detail_fetch"):
        detail_limit = int(config.get("detail_limit", detail_limit))
        enriched = []
        for record in records[:detail_limit]:
            if not record.url:
                enriched.append(record)
                continue
            try:
                detail = fetcher.fetch(record.url, tls_warning_verified=source.tls_warning_verified)
                parsed = extract_document(detail.content, detail.url, detail.content_type, config, ocr=ocr)
            except FetchError:
                enriched.append(record)
                continue
            if parsed:
                merged = parsed[0]
                # Listing title is the published opportunity title; detail
                # H1 may carry site suffixes. Listing fields (org/sector/
                # deadline chips) win, detail fills the gaps, and the
                # longer text is kept for enrichment evidence.
                merged.title = record.title or merged.title
                merged.published_at = merged.published_at or record.published_at
                merged.fields = {**merged.fields,
                                 **{k: v for k, v in record.fields.items() if v}}
                if len(record.text or "") > len(merged.text or ""):
                    merged.text = record.text
                merged.raw = {**record.raw, **merged.raw, "listing_url": source.url}
                enriched.append(merged)
            else:
                enriched.append(record)
        records = enriched + records[detail_limit:]
    return records
