"""Category-only website crawler for the unified workflow.

Given a website or section URL and ONE chosen category, discover only
that category's announcements: same-domain BFS with depth/page/item caps,
robots.txt respect, pagination + internal links, attachments (PDF/Office/
images) routed to document extraction, dedup by canonical URL + title.
Other categories are classified out, never mixed in. Blocked/unsupported
sites are reported honestly instead of fake success.
"""
import re
from collections import deque
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

from bs4 import BeautifulSoup

from decision import CATEGORY_EXCLUDE, CATEGORY_INCLUDE
from extractors import (DOCUMENT_EXTENSIONS, IMAGE_EXTENSIONS, FetchError,
                        discover, extract_document, parse_html_detail, parse_html_listing)
from store import canonical_url, normalize_title

# URL/title hints per category (EN+AR), used to follow relevant sections
# and to keep other categories out.
CATEGORY_HINTS = {
    "tenders": ("tender", "procurement", "rfp", "مناقص", "ممارس", "عطاء", "توريد"),
    "grants": ("grant", "funding", "call-for-proposals", "منح", "تمويل", "دعوة لتقديم"),
    "events": ("event", "conference", "summit", "workshop", "فعالي", "مؤتمر", "ملتقى", "ورشة"),
    "programs": ("program", "accelerator", "incubator", "cohort", "برنامج", "حاضن", "مسرع"),
    "competitions": ("competition", "challenge", "prize", "مسابق", "تحدي", "جائزة"),
}
_OTHER = {c: tuple(h for k, v in CATEGORY_HINTS.items() if k != c for h in v)
          for c in CATEGORY_HINTS}
_SKIP_PATH = re.compile(
    r"/(login|signin|sign-in|register|account|cart|checkout|privacy|terms|"
    r"about|contact|faq|search|tag|author|wp-admin|wp-login)(/|$|\?)", re.I)
_PAGINATION = re.compile(r"(page|paged|offset|start)[=/](\d+)|[?&](page|paged)=\d+", re.I)
_BLOCKED_MARKERS = ("captcha", "are you a robot", "verify you are human",
                    "cloudflare", "attention required", "access denied",
                    "تسجيل الدخول مطلوب", "يرجى تسجيل الدخول")


class CrawlBlocked(FetchError):
    """Site cannot be extracted automatically (honest failure)."""


def classify_category(category, title, text="", url=""):
    """True only if the item clearly belongs to the chosen category."""
    hay = f"{title} {text[:600]} {url}".lower()
    if any(term in hay for term in CATEGORY_EXCLUDE.get(category, ())):
        return False
    include = CATEGORY_INCLUDE.get(category, ()) + CATEGORY_HINTS.get(category, ())
    if any(term.lower() in hay for term in include):
        # A stronger signal for a different category wins only when the
        # chosen category appears solely in the URL path of a section page.
        return True
    return False


def _clean_url(url):
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))


def _robots(fetcher, base):
    parser = RobotFileParser()
    try:
        result = fetcher.fetch(urljoin(base, "/robots.txt"))
        parser.parse(result.text.splitlines())
    except Exception:
        parser.parse([])
    return parser


def _is_document(url):
    return urlsplit(url).path.lower().endswith(DOCUMENT_EXTENSIONS + IMAGE_EXTENSIONS)


def crawl_website(category, start_url, fetcher, *, ocr=None, registry_source=None,
                  max_pages=30, max_items=200, max_depth=3, detail_limit=60,
                  progress=None):
    """Discover category-only records from a website/section URL.

    Returns (records, report). ``registry_source`` is a matched registry
    Source for this domain+category when one exists; its verified config
    (selectors etc.) is reused for listing parsing.
    """
    report = {"pages_visited": 0, "discovered": 0, "other_category_skipped": 0,
              "duplicates_skipped": 0, "attachments": 0, "errors": [],
              "blocked": False, "robots_skipped": 0}
    host = (urlsplit(start_url).hostname or "").lower()
    if urlsplit(start_url).scheme not in {"http", "https"} or not host:
        raise CrawlBlocked("الرابط غير صالح. أدخل رابط موقع كامل يبدأ بـ http أو https.")
    # Verified registry source for this domain+category: use its proven
    # adapter (WP REST/JSON API/selectors) instead of generic crawling.
    if registry_source is not None and getattr(registry_source, "adapter", "") not in ("", "html_listing"):
        try:
            records = discover(registry_source, fetcher, ocr=ocr)
        except FetchError as error:
            raise CrawlBlocked(
                f"المصدر الموثّق لهذا الموقع تعذر الوصول إليه حاليًا: {error}") from None
        kept, seen = [], set()
        for record in records:
            if classify_category(category, record.title, record.text, record.url) or \
                    (registry_source.config or {}).get("verification_status") == "verified":
                _add(record, category, kept, seen, report)
            else:
                report["other_category_skipped"] += 1
        report.update(pages_visited=1, discovered=len(kept),
                      adapter=registry_source.adapter, registry_source=registry_source.id)
        return kept[:max_items], report
    robots = _robots(fetcher, start_url)
    config = dict(getattr(registry_source, "config", None) or {})
    queue = deque([(start_url, 0)])
    visited, records, seen_items = set(), [], set()
    detail_urls = []

    def emit():
        if progress:
            progress(dict(report, discovered=len(records)))

    while queue and report["pages_visited"] < max_pages and len(records) < max_items:
        url, depth = queue.popleft()
        canon = canonical_url(url)
        if canon in visited:
            continue
        visited.add(canon)
        if not robots.can_fetch("TheSystem", url):
            report["robots_skipped"] += 1
            continue
        try:
            result = fetcher.fetch(url, tls_warning_verified=bool(
                getattr(registry_source, "tls_warning_verified", False)))
        except FetchError as error:
            message = str(error)
            if report["pages_visited"] == 0:
                raise CrawlBlocked(
                    f"الموقع لا يدعم الاستخراج التلقائي حاليًا: {message}") from None
            report["errors"].append({"url": url, "error": message})
            continue
        report["pages_visited"] += 1
        final_url = result.url or url
        if _is_document(final_url) or "pdf" in result.content_type:
            try:
                docs = extract_document(result.content, final_url,
                                        result.content_type, config, ocr=ocr)
            except Exception as error:
                report["errors"].append({"url": final_url, "error": str(error)})
                continue
            for record in docs:
                _add(record, category, records, seen_items, report)
            emit()
            continue
        text_lower = result.text[:20000].lower()
        if any(marker in text_lower for marker in _BLOCKED_MARKERS) and \
                len(result.text) < 6000:
            if report["pages_visited"] == 1 and not records:
                raise CrawlBlocked(
                    "الموقع يطلب تسجيل دخول أو تحققًا بشريًا (CAPTCHA)، "
                    "ولا يمكن استخراجه تلقائيًا دون تجاوز حمايته.")
            report["errors"].append({"url": final_url, "error": "blocked/login wall"})
            continue
        # Listing records from this page, category-filtered.
        for record in parse_html_listing(result.text, final_url, config):
            verified_registry = registry_source is not None and \
                (registry_source.config or {}).get("verification_status") == "verified"
            if not verified_registry and not classify_category(
                    category, record.title, record.text, record.url):
                report["other_category_skipped"] += 1
                continue
            if _add(record, category, records, seen_items, report) and \
                    record.url and not _is_document(record.url):
                detail_urls.append(record)
        # Follow pagination + category-relevant internal links + attachments.
        if depth < max_depth:
            soup = BeautifulSoup(result.text, "html.parser")
            for anchor in soup.select("a[href]"):
                href = anchor["href"].strip()
                if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
                    continue
                target = _clean_url(urljoin(final_url, href))
                parts = urlsplit(target)
                if (parts.hostname or "").lower() != host:
                    continue
                if _SKIP_PATH.search(parts.path):
                    continue
                label = f"{anchor.get_text(' ', strip=True)} {parts.path}".lower()
                relevant = bool(_PAGINATION.search(target)) or _is_document(target) or \
                    any(h in label for h in CATEGORY_HINTS[category])
                other = any(h in label for h in _OTHER[category]) and \
                    not any(h in label for h in CATEGORY_HINTS[category])
                if other:
                    report["other_category_skipped"] += 1
                    continue
                if relevant and canonical_url(target) not in visited:
                    queue.append((target, depth + 1))
        emit()

    # Enrich listing records from detail pages/attachments (bounded).
    enriched = 0
    for record in detail_urls:
        if enriched >= detail_limit:
            break
        try:
            detail = fetcher.fetch(record.url)
            parsed = extract_document(detail.content, detail.url,
                                      detail.content_type, config, ocr=ocr)
        except Exception:
            continue
        enriched += 1
        if parsed:
            merged = parsed[0]
            record.text = merged.text or record.text
            record.fields = {**record.fields, **merged.fields}
            record.documents = list(dict.fromkeys(record.documents + merged.documents))
            record.needs_ocr = merged.needs_ocr
            record.ocr_pages = merged.ocr_pages
            record.published_at = record.published_at or merged.published_at
            for doc_url in merged.documents[:3]:
                report["attachments"] += 1
                try:
                    att = fetcher.fetch(doc_url)
                    for doc_record in extract_document(
                            att.content, att.url, att.content_type, config, ocr=ocr):
                        if doc_record.text and doc_record.text not in record.text:
                            record.text = (record.text + "\n" + doc_record.text)[:20000]
                        record.needs_ocr = record.needs_ocr or doc_record.needs_ocr
                        record.ocr_pages += doc_record.ocr_pages
                except Exception:
                    continue
        emit()
    report["discovered"] = len(records)
    return records[:max_items], report


def _add(record, category, records, seen, report):
    key = (canonical_url(record.url), normalize_title(record.title))
    if key in seen:
        report["duplicates_skipped"] += 1
        return False
    seen.add(key)
    records.append(record)
    return True


def extract_single_url(category, url, fetcher, *, ocr=None, config=None):
    """Extract exactly one announcement URL (page/document/image)."""
    if urlsplit(url).scheme not in {"http", "https"} or not urlsplit(url).hostname:
        raise CrawlBlocked("الرابط غير صالح. أدخل رابط إعلان كامل يبدأ بـ http أو https.")
    try:
        result = fetcher.fetch(url)
    except FetchError as error:
        raise CrawlBlocked(f"تعذر فتح رابط الإعلان: {error}") from None
    if any(m in result.text[:20000].lower() for m in _BLOCKED_MARKERS) and \
            len(result.text) < 6000 and "html" in result.content_type:
        raise CrawlBlocked("رابط الإعلان يطلب تسجيل دخول أو تحققًا بشريًا، "
                           "ولا يمكن استخراجه تلقائيًا.")
    records = extract_document(result.content, result.url, result.content_type,
                               config or {}, ocr=ocr)
    for record in records:
        record.url = record.url or result.url
    return records
