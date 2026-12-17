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

    def __init__(self, session=None, *, timeout=(10, 90), retries=2,
                 min_interval=1.0, sleep=time.sleep, clock=time.monotonic):
        self.session = session or requests.Session()
        self.timeout = timeout
        self.retries = retries
        self.min_interval = min_interval
        self.sleep = sleep
        self.clock = clock
        self._last_request = {}

    def _pace(self, host):
        last = self._last_request.get(host)
        if last is not None:
            wait = self.min_interval - (self.clock() - last)
            if wait > 0:
                self.sleep(wait)
        self._last_request[host] = self.clock()

    def fetch(self, url, *, tls_warning_verified=False):
        host = (urlsplit(url).hostname or "").lower()
        last_error = None
        for attempt in range(self.retries + 1):
            self._pace(host)
            try:
                response = self.session.get(url, timeout=self.timeout)
            except requests.exceptions.SSLError as error:
                if tls_warning_verified and urlsplit(url).scheme == "https":
                    # Verified official domain with a certificate-only
                    # warning: read-only retry for this host only.
                    self._pace(host)
                    response = self.session.get(url, timeout=self.timeout, verify=False)
                    return self._result(response, tls_warning=True)
                raise FetchError(f"TLS error for {host}: {error}") from None
            except requests.RequestException as error:
                last_error = error
                if attempt < self.retries:
                    self.sleep(2 * (attempt + 1))
                    continue
                raise FetchError(f"Could not fetch {url}: {error}") from None
            if response.status_code == 429:
                raise RateLimited(f"Source {host} asked to slow down (HTTP 429).")
            if response.status_code in {408, 500, 502, 503, 504} and attempt < self.retries:
                self.sleep(2 * (attempt + 1))
                continue
            if not response.ok:
                raise FetchError(f"HTTP {response.status_code} for {url}")
            return self._result(response)
        raise FetchError(f"Could not fetch {url}: {last_error}")

    @staticmethod
    def _result(response, tls_warning=False):
        return FetchResult(
            content=response.content,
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


def parse_html_listing(html, base_url, config=None):
    """Listing page -> records. Handles HTML tables (header-mapped rows)
    and link lists/cards. Config may set item_selector/link_selector."""
    config = config or {}
    soup = BeautifulSoup(html, "html.parser")
    records = []

    for table in soup.select("table"):
        headers = [_clean_text(th) for th in table.select("tr th")]
        for row in table.select("tr"):
            cells = row.find_all("td")
            if not cells:
                continue
            values = [_clean_text(c) for c in cells]
            anchor = row.find("a", href=True)
            fields = {}
            if headers and len(headers) == len(values):
                fields = {h: v for h, v in zip(headers, values) if h}
            title = _clean_text(anchor) if anchor else (values[0] if values else "")
            if not title and not any(values):
                continue
            records.append(RawRecord(
                title=title,
                url=urljoin(base_url, anchor["href"]) if anchor else "",
                text=" | ".join(v for v in values if v),
                fields=fields,
                raw={"table_row": values, "headers": headers},
            ))
    if records:
        return records

    selector = config.get("item_selector") or "article, li, .card, .item, .post, tr"
    seen = set()
    for item in soup.select(selector):
        anchor = item.select_one(config.get("link_selector") or "a[href]")
        if not anchor:
            continue
        url = urljoin(base_url, anchor["href"])
        title = _clean_text(anchor) or _clean_text(item.select_one("h1,h2,h3,h4"))
        if not title or url in seen or url.rstrip("/") == base_url.rstrip("/"):
            continue
        seen.add(url)
        date_node = item.select_one("time[datetime], .date, .published")
        published = ""
        if date_node is not None:
            published = date_node.get("datetime") or _clean_text(date_node)
        records.append(RawRecord(
            title=title, url=url, published_at=published,
            text=_clean_text(item), raw={"listing_html_text": _clean_text(item)},
        ))
    return records


def parse_html_detail(html, url, config=None):
    soup = BeautifulSoup(html, "html.parser")
    root = soup.select_one("main, article, .entry-content, .content") or soup.body or soup
    title = _clean_text(soup.select_one("h1")) or _clean_text(soup.title)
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
    return RawRecord(
        title=title, url=url, published_at=published, text=_clean_text(root),
        fields=fields, documents=documents,
        raw={"images": images, "detail": True},
        needs_ocr=bool(images) and len(_clean_text(root)) < 40,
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
        records.append(RawRecord(
            title=title, url=post.get("link", ""), published_at=post.get("date", ""),
            text=_strip_html(content) or _strip_html(excerpt),
            documents=documents,
            raw={"wp_id": post.get("id"), "images": images, "slug": post.get("slug")},
            needs_ocr=bool(images) and not _strip_html(content),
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


ADAPTERS = (
    "html_listing", "html_detail", "wordpress_api", "json_api", "rss",
    "pdf", "spreadsheet", "docx", "image_ocr",
)


def discover(source, fetcher, *, ocr=None, detail_limit=50):
    """Fetch a source's listing and return RawRecords.

    With config ``follow_detail`` the listing links are opened and parsed
    as detail pages/documents, so listing-only titles gain full text.
    """
    config = source.config or {}
    result = fetcher.fetch(source.url, tls_warning_verified=source.tls_warning_verified)
    adapter = source.adapter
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
    else:  # html_listing
        records = parse_html_listing(result.text, result.url, config)

    if config.get("follow_detail"):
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
                merged.title = merged.title or record.title
                merged.published_at = merged.published_at or record.published_at
                merged.fields = {**record.fields, **merged.fields}
                merged.raw = {**record.raw, **merged.raw, "listing_url": source.url}
                enriched.append(merged)
            else:
                enriched.append(record)
        records = enriched + records[detail_limit:]
    return records
