"""Evidence-based quality pipeline for The System (additive layer).

This module sits *beside* the locked v1.7.0 schemas (``schemas.py``), the
pre-export gates (``quality.py``) and the no-manual-review decision policy
(``decision.py``); it changes none of them.  It adds:

- a source-authority model and registry entries that distinguish sources
  that were actually *tested* from sources that are merely *registered*;
- crawl-coverage accounting (discovered / processed / failed / skipped /
  pagination) where a crawl is only "complete" with nothing pending;
- an evidence store (raw evidence, per-field provenance, opportunity ->
  source references, field history) over any DB-API connection using
  ``?`` placeholders (sqlite-compatible);
- value normalization that always keeps the original next to the
  normalized form (unknown stays unknown -- never guessed);
- per-field validation states: Missing / Unreadable / Conflicting /
  Unverified / Valid, with mandatory failures listed explicitly;
- cross-source verification that picks, per field, the most authoritative
  evidence (authority > verification > recency > completeness) -- never a
  majority vote -- and records every conflict and superseded value;
- exact / fuzzy duplicate detection and entity resolution where uncertain
  pairs are auto-held (never assigned as manual-review work) and every
  source reference is kept;
- an explainable 0-100 quality score and a gate
  (Accepted / NeedsReview=auto-held / Rejected) where mandatory validation
  can never be overridden by a high score, and anything unqualified is
  ``exportable=False``;
- honest metrics (field precision/recall, classification accuracy,
  duplicate accuracy, crawl coverage) and golden-dataset evaluation.

No record is ever sent to a human as required work: ``NeedsReview`` here
means auto-held and excluded from export, re-evaluated automatically when
the source or the data improves (same policy as ``decision.py``).
"""
import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field as dc_field
from datetime import date, datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from decision import CATEGORY_EXCLUDE, CATEGORY_INCLUDE
from quality import (AMOUNT_FIELDS, APPLICATION_METHODS, CURRENCIES, DATE_FIELDS,
                     DEADLINE_TYPES, ORGANIZATION_TYPES, REQUIRED,
                     parse_date_strict)
from schemas import CATEGORIES, category_schema

# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------

_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_PLACEHOLDERS = {"", "unknown", "n/a", "na", "none", "null", "-", "--", "غير معروف",
                 "لا يوجد", "tbd", "?"}
_MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11,
    "december": 12, "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
    "يناير": 1, "فبراير": 2, "مارس": 3, "أبريل": 4, "ابريل": 4, "مايو": 5,
    "يونيو": 6, "يوليو": 7, "أغسطس": 8, "اغسطس": 8, "سبتمبر": 9,
    "أكتوبر": 10, "اكتوبر": 10, "نوفمبر": 11, "ديسمبر": 12,
}
_CURRENCY_ALIASES = {
    "egp": "EGP", "ج.م": "EGP", "جنيه": "EGP", "جنيه مصري": "EGP", "le": "EGP",
    "usd": "USD", "$": "USD", "دولار": "USD", "eur": "EUR", "€": "EUR",
    "يورو": "EUR", "gbp": "GBP", "£": "GBP", "chf": "CHF", "sar": "SAR",
    "aed": "AED", "kwd": "KWD",
}
VERIFICATION_RANK = {"verified": 3, "needs-review": 2, None: 1, "unverified": 1,
                     "blocked": 0}
FIELD_STATES = ("Missing", "Unreadable", "Conflicting", "Unverified", "Valid")


def _get(obj, key, default=None):
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _config(source):
    cfg = _get(source, "config") or {}
    return cfg if isinstance(cfg, dict) else {}


def _is_empty(value):
    return value is None or (isinstance(value, str)
                             and value.strip().lower() in _PLACEHOLDERS)


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


def _parse_any_date(value):
    """Parse ISO / DD/MM/YYYY / '16 ديسمبر 2026' / 'December 16, 2026'."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if value is None:
        return None
    text = str(value).strip().translate(_ARABIC_DIGITS)
    if not text:
        return None
    parsed = parse_date_strict(text)
    if parsed:
        return parsed
    iso = re.match(r"^(\d{4})-(\d{2})-(\d{2})[T ]", text)
    if iso:
        try:
            return date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
        except ValueError:
            return None
    lowered = text.lower().replace(",", " ")
    for name, month in _MONTHS.items():
        if name in lowered:
            nums = re.findall(r"\d+", lowered.replace(name, " "))
            if len(nums) >= 2:
                day_no, year = int(nums[0]), int(nums[1])
                if day_no > 31 and year <= 31:  # "2026 December 16"
                    day_no, year = year, day_no
                try:
                    return date(year, month, day_no)
                except ValueError:
                    return None
    return None


# --------------------------------------------------------------------------
# source authority + registry
# --------------------------------------------------------------------------

# Authority is about *who published it* and *whether we verified the
# extraction*, per category context: an official publisher is the primary
# source for its own tenders/grants/events/programs/competitions, while an
# aggregator only republishes.  Blocked sources carry no authority.
_AUTHORITY = {
    "official": {"verified": 5, "needs-review": 4, None: 3, "blocked": 1},
    "aggregator": {"verified": 3, "needs-review": 2, None: 1, "blocked": 1},
}


def authority_level(source):
    """Return 1..5 (official+verified=5 ... aggregator+unverified=1)."""
    if source is None:
        return 1
    explicit = _get(source, "authority_level", None)
    if explicit is None:
        explicit = _get(source, "authority", None)
    if isinstance(explicit, (int, float)) and not isinstance(explicit, bool):
        return max(1, min(5, int(explicit)))
    publisher = str(_get(source, "publisher_type", "") or "").strip().lower()
    verification = _config(source).get("verification_status") \
        or _get(source, "verification_status", None)
    if verification == "unverified":
        verification = None
    table = _AUTHORITY.get(publisher)
    if table is None:  # unknown publisher type: never above a verified aggregator
        return {"verified": 3, "needs-review": 2, "blocked": 1}.get(verification, 1)
    return table.get(verification, table[None])


def source_registry_entry(source, health=None):
    """Registry view of one source: tested vs merely registered.

    ``health`` (optional dict) may carry last_verified / checked_at,
    success_rate, or successes+attempts from a live run.  Nothing is
    invented: unknown values stay ``None``.
    """
    cfg = _config(source)
    health = health or {}
    verification = cfg.get("verification_status") \
        or _get(source, "verification_status", None)
    tested = bool(
        verification
        or cfg.get("verified_samples") is not None
        or cfg.get("verified_records_found") is not None
        or health.get("last_verified") or health.get("checked_at")
        or health.get("attempts")
    )
    success_rate = health.get("success_rate")
    if success_rate is None and health.get("attempts"):
        success_rate = round(health.get("successes", 0) / health["attempts"], 4)
    adapter = _get(source, "adapter", None)
    method = adapter or "unknown"
    if cfg.get("ocr_detail"):
        method = f"{method}+ocr_detail"
    return {
        "id": _get(source, "id"),
        "name": _get(source, "name"),
        "category": _get(source, "category"),
        "publisher": _get(source, "name"),
        "publisher_type": _get(source, "publisher_type"),
        "authority_level": authority_level(source),
        "extraction_method": method,
        "adapter": adapter,
        "access": _get(source, "access"),
        "priority": _get(source, "priority"),
        "enabled": bool(_get(source, "enabled", False)),
        "url": _get(source, "url"),
        "verification_status": verification or "unverified",
        "tested": tested,
        "registration_state": "tested" if tested else "registered_only",
        "last_verified": (health.get("last_verified") or health.get("checked_at")
                          or cfg.get("last_verified") or cfg.get("verified_at")
                          or cfg.get("checked_at")),
        "success_rate": success_rate,
        "verified_samples": cfg.get("verified_samples"),
        "verified_records_found": cfg.get("verified_records_found"),
    }


def registry_stats(sources):
    """Per-category tested vs registered-only counts for a source list."""
    stats = {}
    for source in sources:
        entry = source_registry_entry(source)
        bucket = stats.setdefault(entry["category"], {
            "total": 0, "enabled": 0, "tested": 0, "registered_only": 0,
            "by_verification": Counter(), "by_authority": Counter(),
            "by_adapter": Counter(), "by_publisher_type": Counter()})
        bucket["total"] += 1
        bucket["enabled"] += int(entry["enabled"])
        bucket["tested"] += int(entry["tested"])
        bucket["registered_only"] += int(not entry["tested"])
        bucket["by_verification"][entry["verification_status"]] += 1
        bucket["by_authority"][entry["authority_level"]] += 1
        bucket["by_adapter"][entry["adapter"]] += 1
        bucket["by_publisher_type"][entry["publisher_type"]] += 1
    for bucket in stats.values():
        for key in ("by_verification", "by_authority", "by_adapter",
                    "by_publisher_type"):
            bucket[key] = dict(sorted(bucket[key].items(), key=lambda kv: str(kv[0])))
    return stats


# --------------------------------------------------------------------------
# crawl coverage
# --------------------------------------------------------------------------

@dataclass
class CrawlCoverage:
    """Coverage accounting for one crawl of one source (or an aggregate).

    ``complete`` is only true when nothing is left unprocessed, nothing
    failed, and every discovered pagination page was processed.  A crawl
    that discovered nothing is never claimed complete.
    """
    discovered: int = 0
    processed: int = 0
    failed: int = 0
    skipped: int = 0
    pagination_pages_discovered: int = 0
    pagination_pages_processed: int = 0
    source_id: str = None
    category: str = None

    @property
    def pending(self):
        return max(self.discovered - self.processed - self.failed
                   - self.skipped, 0)

    @property
    def pagination_pending(self):
        return max(self.pagination_pages_discovered
                   - self.pagination_pages_processed, 0)

    @property
    def coverage_ratio(self):
        return round(self.processed / self.discovered, 4) if self.discovered else 0.0

    @property
    def accounted_ratio(self):
        if not self.discovered:
            return 0.0
        return round((self.processed + self.failed + self.skipped)
                     / self.discovered, 4)

    @property
    def is_complete(self):
        return (self.discovered > 0 and self.pending == 0 and self.failed == 0
                and self.pagination_pending == 0)

    # alias matching the spec wording
    @property
    def complete(self):
        return self.is_complete

    def to_dict(self):
        return {
            "source_id": self.source_id, "category": self.category,
            "discovered": self.discovered, "processed": self.processed,
            "failed": self.failed, "skipped": self.skipped,
            "pending": self.pending,
            "pagination_pages_discovered": self.pagination_pages_discovered,
            "pagination_pages_processed": self.pagination_pages_processed,
            "pagination_pending": self.pagination_pending,
            "coverage_ratio": self.coverage_ratio,
            "accounted_ratio": self.accounted_ratio,
            "complete": self.is_complete,
        }

    @classmethod
    def from_dict(cls, data):
        data = data or {}
        return cls(
            discovered=int(data.get("discovered", 0)),
            processed=int(data.get("processed", 0)),
            failed=int(data.get("failed", 0)),
            skipped=int(data.get("skipped", 0)),
            pagination_pages_discovered=int(
                data.get("pagination_pages_discovered",
                         data.get("pagination_pages", 0))),
            pagination_pages_processed=int(
                data.get("pagination_pages_processed", 0)),
            source_id=data.get("source_id"), category=data.get("category"))


def coverage_dict(**kwargs):
    return CrawlCoverage(**kwargs).to_dict()


# --------------------------------------------------------------------------
# normalization (original always preserved)
# --------------------------------------------------------------------------

def _is_date_field(field):
    name = str(field).lower()
    return field in DATE_FIELDS or "date" in name or "deadline" in name


def _is_amount_field(field):
    name = str(field).lower()
    return any(word in name for word in ("amount", "price", "fund size", "bond"))


def _is_url_field(field):
    name = str(field).lower()
    return any(word in name for word in ("url", "link"))


def normalize_value(field, value):
    """Return ``(original, normalized)``; never invents a value.

    Dates -> ISO, currencies -> ISO code, amounts -> canonical number
    string (Arabic digits converted), titles/organizations -> collapsed
    whitespace with Arabic digits converted, URLs -> scheme/host lowered
    and tracking parameters dropped.  Empty/placeholder -> ``""``.
    Unparseable values are returned whitespace-collapsed but otherwise
    untouched so validation can mark them Unreadable.
    """
    original = value
    if _is_empty(value):
        return original, ""
    if _is_date_field(field):
        parsed = _parse_any_date(value)
        return original, parsed.isoformat() if parsed else str(value).strip()
    name = str(field).lower()
    if "currency" in name:
        text = str(value).strip().lower()
        return original, _CURRENCY_ALIASES.get(text, str(value).strip().upper())
    if _is_amount_field(field):
        text = str(value).translate(_ARABIC_DIGITS).replace(",", "") \
            .replace("٬", "").strip()
        text = re.sub(r"(?i)\b(egp|usd|eur|جنيه|ج\.م)\b", "", text).strip()
        try:
            number = float(text)
        except ValueError:
            return original, str(value).strip()
        return original, str(int(number)) if number == int(number) else str(number)
    if _is_url_field(field):
        text = str(value).strip()
        parts = urlsplit(text)
        if parts.scheme in ("http", "https") and parts.hostname:
            query = [(k, v) for k, v in parse_qsl(parts.query)
                     if not k.lower().startswith(("utm_", "fbclid", "gclid"))]
            text = urlunsplit((parts.scheme.lower(), parts.netloc.lower(),
                               parts.path.rstrip("/") or "/", urlencode(query),
                               ""))
        return original, text
    text = unicodedata.normalize("NFC", str(value)).translate(_ARABIC_DIGITS)
    return original, re.sub(r"\s+", " ", text).strip()


def _match_key(text):
    """Strong key for identity matching only (never stored as the value)."""
    text = unicodedata.normalize("NFKC", str(text or "")).translate(_ARABIC_DIGITS)
    text = re.sub(r"[ً-ٰٟ]", "", text)          # Arabic diacritics
    text = text.translate(str.maketrans("إأآةىؤئ", "اااهيوي"))
    text = re.sub(r"[^\w\s]", " ", text.lower())
    return re.sub(r"\s+", " ", text).strip()


def _numbers_in(text):
    return set(re.findall(r"\d+", str(text or "").translate(_ARABIC_DIGITS)))


# --------------------------------------------------------------------------
# evidence store (DB-API, ? placeholders, sqlite-compatible)
# --------------------------------------------------------------------------

def ensure_evidence_tables(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS raw_evidence ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, category TEXT, source_id TEXT, "
        "url TEXT, content_hash TEXT, content_text TEXT, collected_at TEXT, "
        "metadata_json TEXT)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS field_provenance ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, opportunity_id TEXT, "
        "category TEXT, field TEXT, original_value TEXT, "
        "normalized_value TEXT, source_url TEXT, document TEXT, "
        "supporting_text TEXT, extraction_method TEXT, confidence REAL, "
        "state TEXT, collected_at TEXT)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS opportunity_source_refs ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, opportunity_id TEXT, "
        "category TEXT, source_id TEXT, source_url TEXT, "
        "authority_level INTEGER, collected_at TEXT)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS field_history ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, opportunity_id TEXT, "
        "category TEXT, field TEXT, old_value TEXT, new_value TEXT, "
        "source_url TEXT, reason TEXT, changed_at TEXT)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_raw_evidence_hash "
                 "ON raw_evidence (category, source_id, url, content_hash)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_provenance_opp "
                 "ON field_provenance (opportunity_id, field)")
    _commit(conn)


def _commit(conn):
    try:
        conn.commit()
    except Exception:
        pass


def _as_text(value):
    if value is None:
        return None
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def record_raw_evidence(conn, category, source_id, url, content_text,
                        collected_at=None, metadata=None):
    """Store raw collected text; identical re-collection is idempotent."""
    ensure_evidence_tables(conn)
    text = content_text or ""
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    row = conn.execute(
        "SELECT id FROM raw_evidence WHERE category=? AND source_id=? "
        "AND url=? AND content_hash=?",
        (category, source_id, url, digest)).fetchone()
    if row:
        return row[0]
    cursor = conn.execute(
        "INSERT INTO raw_evidence (category, source_id, url, content_hash, "
        "content_text, collected_at, metadata_json) VALUES (?,?,?,?,?,?,?)",
        (category, source_id, url, digest, text,
         collected_at or _now_iso(),
         json.dumps(metadata or {}, ensure_ascii=False)))
    _commit(conn)
    return cursor.lastrowid


def find_supporting_snippet(source_text, *values, width=90):
    """Locate a value inside source text and return a context snippet."""
    if not source_text:
        return None
    haystack = str(source_text)
    lowered = haystack.lower().translate(_ARABIC_DIGITS)
    for value in values:
        if _is_empty(value):
            continue
        needle = str(value).strip().lower().translate(_ARABIC_DIGITS)
        index = lowered.find(needle)
        if index >= 0:
            start = max(0, index - width)
            end = min(len(haystack), index + len(needle) + width)
            return re.sub(r"\s+", " ", haystack[start:end]).strip()
    return None


def record_field_provenance(conn, opportunity_id, category, field,
                            original_value, normalized_value=None,
                            source_url=None, document=None,
                            supporting_text=None, source_text=None,
                            extraction_method=None, confidence=None,
                            state=None, collected_at=None):
    """Record where one field value came from, with its supporting text."""
    ensure_evidence_tables(conn)
    if normalized_value is None:
        _, normalized_value = normalize_value(field, original_value)
    if supporting_text is None and source_text:
        supporting_text = find_supporting_snippet(
            source_text, original_value, normalized_value)
    if state is None:
        state = "Valid" if supporting_text else "Unverified"
    if confidence is None:
        confidence = 1.0 if supporting_text else 0.0
    cursor = conn.execute(
        "INSERT INTO field_provenance (opportunity_id, category, field, "
        "original_value, normalized_value, source_url, document, "
        "supporting_text, extraction_method, confidence, state, "
        "collected_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (str(opportunity_id), category, field, _as_text(original_value),
         _as_text(normalized_value), source_url, document, supporting_text,
         extraction_method, confidence, state, collected_at or _now_iso()))
    _commit(conn)
    return cursor.lastrowid


def record_opportunity_source_ref(conn, opportunity_id, category, source_id,
                                  source_url, authority=None, collected_at=None):
    ensure_evidence_tables(conn)
    cursor = conn.execute(
        "INSERT INTO opportunity_source_refs (opportunity_id, category, "
        "source_id, source_url, authority_level, collected_at) "
        "VALUES (?,?,?,?,?,?)",
        (str(opportunity_id), category, source_id, source_url, authority,
         collected_at or _now_iso()))
    _commit(conn)
    return cursor.lastrowid


def record_field_history(conn, opportunity_id, category, field, old_value,
                         new_value, source_url=None, reason=None,
                         changed_at=None):
    ensure_evidence_tables(conn)
    cursor = conn.execute(
        "INSERT INTO field_history (opportunity_id, category, field, "
        "old_value, new_value, source_url, reason, changed_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (str(opportunity_id), category, field, _as_text(old_value),
         _as_text(new_value), source_url, reason, changed_at or _now_iso()))
    _commit(conn)
    return cursor.lastrowid


def _rows_as_dicts(cursor):
    columns = [d[0] for d in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def get_provenance(conn, opportunity_id):
    ensure_evidence_tables(conn)
    return _rows_as_dicts(conn.execute(
        "SELECT * FROM field_provenance WHERE opportunity_id=? ORDER BY id",
        (str(opportunity_id),)))


def get_source_refs(conn, opportunity_id):
    ensure_evidence_tables(conn)
    return _rows_as_dicts(conn.execute(
        "SELECT * FROM opportunity_source_refs WHERE opportunity_id=? ORDER BY id",
        (str(opportunity_id),)))


def get_field_history(conn, opportunity_id):
    ensure_evidence_tables(conn)
    return _rows_as_dicts(conn.execute(
        "SELECT * FROM field_history WHERE opportunity_id=? ORDER BY id",
        (str(opportunity_id),)))


# --------------------------------------------------------------------------
# per-field validation
# --------------------------------------------------------------------------

def _provenance_by_field(provenance):
    by_field = {}
    if not provenance:
        return by_field
    if isinstance(provenance, dict):
        items = [{"field": k, **(v if isinstance(v, dict) else {"state": v})}
                 for k, v in provenance.items()]
    else:
        items = list(provenance)
    for item in items:
        if isinstance(item, dict) and item.get("field"):
            by_field.setdefault(item["field"], []).append(item)
    return by_field


def _conflict_fields(conflicts):
    fields = set()
    for item in conflicts or []:
        if isinstance(item, str):
            fields.add(item)
        elif isinstance(item, dict) and item.get("field"):
            fields.add(item["field"])
    return fields


def _field_issue(category, field, value):
    """Return an 'unreadable' reason for a present value, or None."""
    text = str(value).strip()
    if "�" in text or re.fullmatch(r"[?؟.\-_*#\s]+", text):
        return "unreadable_characters"
    if _is_date_field(field) and _parse_any_date(value) is None:
        return "unparseable_date"
    if _is_amount_field(field):
        _, normalized = normalize_value(field, value)
        try:
            if float(normalized) < 0:
                return "negative_amount"
        except (TypeError, ValueError):
            return "non_numeric_amount"
    if _is_url_field(field):
        parts = urlsplit(text)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return "invalid_url"
    if field == "Deadline Type" and text not in DEADLINE_TYPES[category]:
        return "invalid_deadline_type"
    if field == "Organization Type" and text not in ORGANIZATION_TYPES:
        return "invalid_organization_type"
    if field == "Application Method" and text not in APPLICATION_METHODS:
        return "invalid_application_method"
    if "currency" in field.lower():
        _, normalized = normalize_value(field, value)
        if normalized not in CURRENCIES:
            return "unsupported_currency"
    return None


def validate_fields(category, row, provenance=None, conflicts=None):
    """Per-field states + mandatory failures for one schema row.

    A present value with no supporting provenance is ``Unverified`` --
    evidence discipline: presence alone is not proof.  Mandatory fields
    must be ``Valid``; anything else is a mandatory failure.
    """
    schema = category_schema(category)
    row = row or {}
    prov = _provenance_by_field(provenance)
    conflicted = _conflict_fields(conflicts)
    mandatory = set(REQUIRED[category])
    fields = {}
    for column in schema["columns"]:
        value = row.get(column, "")
        issues = []
        if _is_empty(value):
            state = "Missing"
            issues.append("missing")
        elif column in conflicted:
            state = "Conflicting"
            issues.append("conflicting_evidence")
        else:
            issue = _field_issue(category, column, value)
            if issue:
                state = "Unreadable"
                issues.append(issue)
            else:
                entries = prov.get(column) or []
                supported = any(
                    (e.get("supporting_text") or e.get("state") == "Valid")
                    and float(e.get("confidence", 1.0) or 0) >= 0.5
                    for e in entries)
                state = "Valid" if supported else "Unverified"
                if not supported:
                    issues.append("no_supporting_provenance")
        fields[column] = {"state": state, "mandatory": column in mandatory,
                          "issues": issues, "value": value}
    # cross-field date sanity
    start = _parse_any_date(row.get("Start Date") or row.get("Start Date (required)"))
    end = _parse_any_date(row.get("End Date"))
    if start and end and end < start and "End Date" in fields:
        fields["End Date"]["state"] = "Unreadable"
        fields["End Date"]["issues"].append("end_before_start")
    if row.get("Deadline Type") == "Fixed Date":
        deadline_col = schema["deadline"]
        if _is_empty(row.get(deadline_col)) and deadline_col in fields:
            fields[deadline_col]["issues"].append("fixed_date_without_deadline")
    mandatory_failures = [
        {"field": column, "state": fields[column]["state"],
         "issues": fields[column]["issues"]}
        for column in REQUIRED[category] if fields[column]["state"] != "Valid"]
    counts = Counter(info["state"] for info in fields.values())
    return {
        "category": category,
        "fields": fields,
        "mandatory_failures": mandatory_failures,
        "unknown_fields": sorted(set(row) - set(schema["columns"])),
        "state_counts": {state: counts.get(state, 0) for state in FIELD_STATES},
        "valid": not mandatory_failures,
    }


# --------------------------------------------------------------------------
# cross-source verification (authority wins, never majority)
# --------------------------------------------------------------------------

def _candidate_parts(candidate):
    row = candidate.get("row") or {}
    category = candidate.get("category")
    source = candidate.get("source") or {}
    url = candidate.get("url") or source.get("url") if isinstance(source, dict) \
        else candidate.get("url")
    return row, category, source, url


def _title_org(category, row):
    schema = category_schema(category)
    return row.get(schema["title"], ""), row.get(schema["organization"], "")


def _reference(candidate, row):
    ref = candidate.get("reference") or row.get("Reference") or ""
    if not ref:
        custom = row.get("Custom Fields") or ""
        match = re.search(r"(?i)reference[:=]\s*([^\s;,]+)", str(custom))
        ref = match.group(1) if match else ""
    return str(ref).strip()


def _rank(candidate):
    row, _, source, url = _candidate_parts(candidate)
    verification = _config(source).get("verification_status") \
        or _get(source, "verification_status", None)
    collected = str(candidate.get("collected_at") or "")
    completeness = sum(1 for v in row.values() if not _is_empty(v))
    return (authority_level(source),
            VERIFICATION_RANK.get(verification, 1),
            collected, completeness, str(url or ""))


def cross_source_verify(candidates):
    """Merge candidates for the same opportunity field-by-field.

    Grouping: same category + (reference+organization, or normalized
    title+organization, or same official URL).  Per field the value from
    the most authoritative evidence wins (authority > verification >
    recency > completeness); a majority of weaker sources never overrides
    a stronger one.  Every disagreement is returned as a conflict and
    every superseded value as a history entry; all source refs are kept.
    """
    candidates = list(candidates or [])
    parent = list(range(len(candidates)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def keys(candidate):
        row, category, _, url = _candidate_parts(candidate)
        title, org = _title_org(category, row)
        ref = _reference(candidate, row)
        found = set()
        if ref and org:
            found.add((category, "ref", _match_key(ref), _match_key(org)))
        if title and org:
            found.add((category, "title", _match_key(title), _match_key(org)))
        schema = category_schema(category)
        official = row.get(schema["official_link"]) or url
        if official:
            _, normalized = normalize_value(schema["official_link"], official)
            # URL alone never groups: distinct items share listing pages.
            found.add((category, "url", normalized, _match_key(title)))
        return found

    seen = {}
    for index, candidate in enumerate(candidates):
        for key in keys(candidate):
            if key in seen:
                a, b = find(index), find(seen[key])
                if a != b:
                    parent[b] = a
            else:
                seen[key] = index
    groups = defaultdict(list)
    for index in range(len(candidates)):
        groups[find(index)].append(index)

    opportunities, all_conflicts, all_history = [], [], []
    for indexes in groups.values():
        members = [candidates[i] for i in indexes]
        category = members[0].get("category")
        schema = category_schema(category)
        ranked = sorted(members, key=_rank, reverse=True)
        merged, conflicts, history, field_evidence = {}, [], [], {}
        for column in schema["columns"]:
            offers = []
            for candidate in ranked:
                row, _, source, url = _candidate_parts(candidate)
                value = row.get(column, "")
                if _is_empty(value):
                    continue
                _, normalized = normalize_value(column, value)
                offers.append({
                    "value": value, "normalized": normalized,
                    "source_id": _get(source, "id"),
                    "source_url": url or row.get(schema["official_link"]),
                    "authority_level": authority_level(source),
                    "verification_status": _config(source).get(
                        "verification_status") or "unverified",
                    "collected_at": candidate.get("collected_at"),
                })
            if not offers:
                merged[column] = ""
                continue
            chosen = offers[0]
            merged[column] = chosen["value"]
            field_evidence[column] = chosen
            distinct = {o["normalized"] for o in offers}
            if len(distinct) > 1:
                alternatives = [o for o in offers[1:]
                                if o["normalized"] != chosen["normalized"]]
                conflict = {
                    "field": column, "chosen": chosen["value"],
                    "chosen_source_url": chosen["source_url"],
                    "chosen_authority_level": chosen["authority_level"],
                    "alternatives": alternatives,
                    "reason": "most_authoritative_evidence_wins_not_majority",
                }
                conflicts.append(conflict)
                for alt in alternatives:
                    history.append({
                        "field": column, "old_value": alt["value"],
                        "new_value": chosen["value"],
                        "source_url": alt["source_url"],
                        "reason": "superseded_by_more_authoritative_source",
                        "changed_at": chosen["collected_at"],
                    })
        source_refs = [{
            "source_id": _get(_candidate_parts(c)[2], "id"),
            "source_url": _candidate_parts(c)[3]
            or _candidate_parts(c)[0].get(schema["official_link"]),
            "authority_level": authority_level(_candidate_parts(c)[2]),
            "collected_at": c.get("collected_at"),
        } for c in members]
        title, org = _title_org(category, merged)
        opportunity = {
            "category": category,
            "key": f"{_match_key(title)}|{_match_key(org)}",
            "row": merged, "conflicts": conflicts, "history": history,
            "field_evidence": field_evidence, "source_refs": source_refs,
            "candidate_count": len(members),
        }
        opportunities.append(opportunity)
        all_conflicts.extend(conflicts)
        all_history.extend(history)
    return {"opportunities": opportunities, "conflicts": all_conflicts,
            "history": all_history}


# --------------------------------------------------------------------------
# duplicate detection / entity resolution
# --------------------------------------------------------------------------

def _record_parts(record):
    if isinstance(record, dict) and "row" in record:
        row = record.get("row") or {}
        category = record.get("category")
        url = record.get("url")
        source = record.get("source") or {}
        reference = record.get("reference") or _reference(record, row)
    else:
        row = record or {}
        category = record.get("category") if isinstance(record, dict) else None
        url = record.get("url") if isinstance(record, dict) else None
        source = {}
        reference = ""
        # plain golden-style record {category,title,organization,date,url}
        if category in CATEGORIES and "title" in row:
            schema = category_schema(category)
            row = {schema["title"]: row.get("title", ""),
                   schema["organization"]: row.get("organization", ""),
                   schema["official_link"]: row.get("url", ""),
                   schema["deadline"]: row.get("date", "")}
            url = url or record.get("url")
            reference = record.get("reference", "")
    return category, row, url, source, reference


def _identity(category, row, url, reference):
    schema = category_schema(category)
    title, org = _title_org(category, row)
    official = row.get(schema["official_link"]) or url or ""
    _, official = normalize_value(schema["official_link"], official)
    deadline = _parse_any_date(row.get(schema["deadline"]))
    return {
        "title": title, "org": org, "url": official,
        "deadline": deadline.isoformat() if deadline else "",
        "reference": str(reference or "").strip(),
        "title_key": _match_key(title), "org_key": _match_key(org),
    }


def exact_match(a, b):
    cat_a, row_a, url_a, _, ref_a = _record_parts(a)
    cat_b, row_b, url_b, _, ref_b = _record_parts(b)
    if not cat_a or cat_a != cat_b:
        return False
    ia, ib = _identity(cat_a, row_a, url_a, ref_a), _identity(cat_b, row_b, url_b, ref_b)
    if ia["reference"] and ia["reference"] == ib["reference"] \
            and ia["org_key"] and ia["org_key"] == ib["org_key"]:
        return True
    if ia["url"] and ia["url"] == ib["url"] and ia["title_key"] == ib["title_key"]:
        return True
    return bool(ia["title_key"] and ia["title_key"] == ib["title_key"]
                and ia["org_key"] and ia["org_key"] == ib["org_key"]
                and ia["deadline"] and ia["deadline"] == ib["deadline"])


def fuzzy_match(a, b):
    """Return {match, uncertain, score, reasons}.

    Differing numbers in the title (e.g. tender 1 vs tender 2) or
    differing deadlines mean *not* a duplicate, however similar the rest.
    """
    cat_a, row_a, url_a, _, ref_a = _record_parts(a)
    cat_b, row_b, url_b, _, ref_b = _record_parts(b)
    if not cat_a or cat_a != cat_b:
        return {"match": False, "uncertain": False, "score": 0.0,
                "reasons": ["different_category"]}
    ia, ib = _identity(cat_a, row_a, url_a, ref_a), _identity(cat_b, row_b, url_b, ref_b)
    reasons = []
    if exact_match(a, b):
        return {"match": True, "uncertain": False, "score": 1.0,
                "reasons": ["exact_match"]}
    nums_a, nums_b = _numbers_in(ia["title"]), _numbers_in(ib["title"])
    if nums_a and nums_b and nums_a != nums_b:
        return {"match": False, "uncertain": False, "score": 0.0,
                "reasons": ["title_numbers_differ"]}
    if ia["deadline"] and ib["deadline"] and ia["deadline"] != ib["deadline"]:
        return {"match": False, "uncertain": False, "score": 0.0,
                "reasons": ["deadlines_differ"]}
    title_ratio = SequenceMatcher(None, ia["title_key"], ib["title_key"]).ratio()
    tokens_a, tokens_b = set(ia["title_key"].split()), set(ib["title_key"].split())
    jaccard = (len(tokens_a & tokens_b) / len(tokens_a | tokens_b)
               if tokens_a and tokens_b else 0.0)
    org_ratio = SequenceMatcher(None, ia["org_key"], ib["org_key"]).ratio() \
        if ia["org_key"] and ib["org_key"] else 0.0
    score = round(0.55 * title_ratio + 0.30 * jaccard + 0.15 * org_ratio, 4)
    if ia["url"] and ia["url"] == ib["url"]:
        # Same URL boosts only with a genuinely similar title: distinct
        # opportunities routinely share one listing page URL.
        if title_ratio >= 0.85 and jaccard >= 0.6:
            score = max(score, 0.9)
            reasons.append("same_url")
        else:
            score = min(score, 0.7)
            reasons.append("same_url_different_titles")
    if org_ratio < 0.5 and ia["org_key"] and ib["org_key"]:
        reasons.append("organizations_differ")
        score = min(score, 0.7)
    if ia["title_key"] and ia["title_key"] == ib["title_key"] and not (
            ia["org_key"] and ib["org_key"] and org_ratio < 0.5):
        # Identical title (numbers included), compatible organization,
        # deadlines already checked: a duplicate even if one side has
        # no recorded organization.
        score = max(score, 0.95)
        reasons.append("identical_title")
    match = score >= 0.88
    uncertain = not match and score >= 0.72
    reasons.append(f"title_similarity={title_ratio:.2f}")
    return {"match": match, "uncertain": uncertain, "score": score,
            "reasons": reasons}


def entity_resolution(records):
    """Cluster duplicates; uncertain pairs are auto-held, refs all kept."""
    records = list(records or [])
    parent = list(range(len(records)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    uncertain_pairs = []
    for i in range(len(records)):
        for j in range(i + 1, len(records)):
            result = fuzzy_match(records[i], records[j])
            if result["match"]:
                a, b = find(i), find(j)
                if a != b:
                    parent[b] = a
            elif result["uncertain"]:
                uncertain_pairs.append({
                    "a_index": i, "b_index": j, "score": result["score"],
                    "reasons": result["reasons"], "state": "auto-held",
                    "manual_review_required": False})
    groups = defaultdict(list)
    for i in range(len(records)):
        groups[find(i)].append(i)
    clusters = []
    for indexes in groups.values():
        refs = []
        for i in indexes:
            category, row, url, source, _ = _record_parts(records[i])
            schema = category_schema(category) if category in CATEGORIES else None
            refs.append({
                "index": i,
                "source_id": _get(source, "id") or _get(records[i], "source_id"),
                "source_url": url or (row.get(schema["official_link"])
                                      if schema else None),
            })
        representative = max(
            indexes,
            key=lambda i: sum(1 for v in _record_parts(records[i])[1].values()
                              if not _is_empty(v)))
        clusters.append({"record_indexes": indexes,
                         "representative_index": representative,
                         "source_refs": refs,
                         "is_duplicate_cluster": len(indexes) > 1})
    return {"clusters": clusters, "uncertain_pairs": uncertain_pairs,
            "record_count": len(records),
            "cluster_count": len(clusters),
            "duplicate_cluster_count": sum(c["is_duplicate_cluster"]
                                           for c in clusters)}


# --------------------------------------------------------------------------
# quality score + gate
# --------------------------------------------------------------------------

def quality_score(category, row, source=None, provenance=None, conflicts=None):
    """Explainable 0-100 score; components always sum to the score."""
    schema = category_schema(category)
    validation = validate_fields(category, row, provenance, conflicts)
    fields = validation["fields"]
    mandatory = REQUIRED[category]
    optional = [c for c in schema["columns"] if c not in mandatory]
    mandatory_valid = sum(fields[c]["state"] == "Valid" for c in mandatory)
    optional_present = sum(fields[c]["state"] != "Missing" for c in optional)
    present = [c for c in schema["columns"] if fields[c]["state"] != "Missing"]
    proven = sum(fields[c]["state"] == "Valid" for c in present)
    authority = authority_level(source) if source is not None else 0
    conflict_count = len(_conflict_fields(conflicts))
    components = {
        "mandatory_fields": round(30 * mandatory_valid / len(mandatory), 2),
        "optional_completeness": round(
            15 * optional_present / len(optional), 2) if optional else 15.0,
        "provenance_coverage": round(20 * proven / len(present), 2)
        if present else 0.0,
        "source_authority": round(15 * authority / 5, 2),
        "validation": round(10 * sum(
            fields[c]["state"] in ("Valid", "Unverified") for c in present)
            / len(present), 2) if present else 0.0,
        "conflict_free": max(0.0, 10.0 - 5.0 * conflict_count),
    }
    score = round(sum(components.values()), 2)
    explanations = {
        "mandatory_fields": f"{mandatory_valid}/{len(mandatory)} mandatory Valid",
        "optional_completeness": f"{optional_present}/{len(optional)} optional present",
        "provenance_coverage": f"{proven}/{len(present)} present fields proven",
        "source_authority": f"authority_level={authority}/5",
        "validation": "share of present fields readable and well-typed",
        "conflict_free": f"{conflict_count} conflicting field(s)",
    }
    return {"score": score, "components": components,
            "explanations": explanations, "validation": validation}


_AUCTION_MARKERS = ("مزاد", "مزايدة", "auction")
_CLASSIFIER_EXTRA = {
    "tenders": ("توريد", "إحلال", "احلال", "صيانة", "أعمال", "اعمال", "تنفيذ",
                "supply", "maintenance", "procurement"),
    "grants": ("call for", "funding", "دعوة", "منح"),
    "events": ("summit", "festival", "expo", "قمة", "معرض", "ملتقى"),
    "programs": ("accelerator", "incubator", "cohort", "حاضنة", "مسرعة",
                 "برنامج", "fellowship"),
    "competitions": ("challenge", "competition", "prize", "مسابقة", "جائزة",
                     "تحدي"),
}


def classify_text(text, organization=""):
    """Keyword category classifier -> (category, scores).

    Title evidence counts double: an organizer name like "Techne Summit"
    must not turn its competitions into events.
    """
    lowered = str(text or "").lower()
    org_lowered = str(organization or "").lower()
    scores = {}
    for category in CATEGORIES:
        terms = CATEGORY_INCLUDE.get(category, ()) + _CLASSIFIER_EXTRA[category]
        scores[category] = (
            2 * sum(1 for term in terms if term.lower() in lowered)
            + sum(1 for term in terms if term.lower() in org_lowered))
    best = max(scores, key=lambda c: scores[c])
    return (best if scores[best] else None), scores


def gate(category, row, source=None, provenance=None, conflicts=None,
         today=None, score_threshold=70):
    """Accepted / NeedsReview (auto-held) / Rejected.

    Mandatory validation can never be overridden by the score.  Rejected:
    auction, other-category, expired, conflicting mandatory field.
    Anything not Accepted is ``exportable=False`` and auto-held; no
    manual review is ever required.
    """
    schema = category_schema(category)
    scored = quality_score(category, row, source, provenance, conflicts)
    validation = scored["validation"]
    reasons, rejected = [], []
    text = " ".join(str(v) for v in (row or {}).values() if v).lower()
    if any(marker in text for marker in _AUCTION_MARKERS):
        rejected.append("auction_not_opportunity")
    title, org = _title_org(category, row or {})
    predicted, scores = classify_text(title, org)
    if predicted and predicted != category and scores[predicted] >= 2 \
            and scores.get(category, 0) == 0:
        rejected.append(f"other_category:{predicted}")
    exclusions = [t for t in CATEGORY_EXCLUDE.get(category, ())
                  if t.lower() in text and t.lower() not in _AUCTION_MARKERS]
    if exclusions and category == "tenders":
        rejected.append(f"exclusion_marker:{exclusions[0]}")
    deadline = _parse_any_date((row or {}).get(schema["deadline"]))
    today = today or date.today()
    if deadline and deadline < today \
            and (row or {}).get("Deadline Type") != "Rolling":
        rejected.append(f"expired_deadline:{deadline.isoformat()}")
    conflicted = _conflict_fields(conflicts)
    mandatory_conflicts = conflicted & set(REQUIRED[category])
    if mandatory_conflicts:
        rejected.append("conflicting_mandatory_field:"
                        + ",".join(sorted(mandatory_conflicts)))
    if _config(source).get("verification_status") == "blocked":
        reasons.append("source_blocked")
    for failure in validation["mandatory_failures"]:
        if failure["field"] not in mandatory_conflicts:
            reasons.append(f"mandatory_{failure['state'].lower()}:"
                           f"{failure['field']}")
    if conflicted - mandatory_conflicts:
        reasons.append("conflicting_fields:"
                       + ",".join(sorted(conflicted - mandatory_conflicts)))
    if scored["score"] < score_threshold:
        reasons.append(f"score_below_threshold:{scored['score']}<{score_threshold}")
    if rejected:
        decision = "Rejected"
    elif reasons:
        decision = "NeedsReview"
    else:
        decision = "Accepted"
    return {
        "decision": decision,
        "exportable": decision == "Accepted",
        "auto_held": decision != "Accepted",
        "manual_review_required": False,
        "score": scored["score"], "components": scored["components"],
        "explanations": scored["explanations"],
        "reasons": rejected + reasons,
        "mandatory_failures": validation["mandatory_failures"],
        "validation": validation,
    }


# --------------------------------------------------------------------------
# metrics + golden evaluation
# --------------------------------------------------------------------------

def _aligned(golden, predicted):
    golden, predicted = list(golden or []), list(predicted or [])
    if len(golden) == len(predicted):
        return list(zip(golden, predicted))
    by_url = {p.get("url"): p for p in predicted if isinstance(p, dict)}
    return [(g, by_url.get(g.get("url"), {})) for g in golden]


def field_precision_recall(golden, predicted, fields=None):
    """Micro + per-field precision/recall over aligned records.

    A predicted non-empty value equal (after normalization) to golden is
    TP; predicted non-empty but wrong/extra is FP; golden non-empty but
    predicted empty/wrong is FN.  Provenance/review metadata is excluded.
    """
    pairs = _aligned(golden, predicted)
    if fields is None:
        skip = {"provenance", "reviewed", "category", "source_id"}
        fields = sorted({k for g, _ in pairs for k in g} - skip)
    per_field = {}
    tp = fp = fn = 0
    for field in fields:
        f_tp = f_fp = f_fn = 0
        for gold, pred in pairs:
            gold_value, pred_value = gold.get(field), (pred or {}).get(field)
            _, gold_norm = normalize_value(field, gold_value)
            _, pred_norm = normalize_value(field, pred_value)
            if pred_norm and pred_norm == gold_norm:
                f_tp += 1
            else:
                if pred_norm:
                    f_fp += 1
                if gold_norm:
                    f_fn += 1
        per_field[field] = _prf(f_tp, f_fp, f_fn)
        tp, fp, fn = tp + f_tp, fp + f_fp, fn + f_fn
    return {"overall": _prf(tp, fp, fn), "per_field": per_field,
            "fields": fields, "records": len(pairs)}


def _prf(tp, fp, fn):
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"tp": tp, "fp": fp, "fn": fn, "precision": round(precision, 4),
            "recall": round(recall, 4), "f1": round(f1, 4)}


def classification_accuracy(golden, predicted):
    pairs = _aligned(golden, predicted) if predicted and isinstance(
        predicted[0], dict) else list(zip(golden or [], predicted or []))
    confusion = Counter()
    correct = 0
    for gold, pred in pairs:
        gold_cat = gold.get("category") if isinstance(gold, dict) else gold
        pred_cat = pred.get("category") if isinstance(pred, dict) else pred
        confusion[f"{gold_cat}->{pred_cat}"] += 1
        correct += int(gold_cat == pred_cat)
    total = len(pairs)
    return {"accuracy": round(correct / total, 4) if total else 0.0,
            "correct": correct, "total": total,
            "confusion": dict(sorted(confusion.items()))}


def duplicate_accuracy(pairs):
    """pairs: [{a, b, is_duplicate}] or (a, b, label) tuples."""
    tp = fp = tn = fn = uncertain = 0
    for item in pairs or []:
        if isinstance(item, dict):
            a, b, label = item["a"], item["b"], bool(item["is_duplicate"])
        else:
            a, b, label = item[0], item[1], bool(item[2])
        result = fuzzy_match(a, b)
        uncertain += int(result["uncertain"])
        predicted = result["match"]
        if predicted and label:
            tp += 1
        elif predicted and not label:
            fp += 1
        elif not predicted and label:
            fn += 1
        else:
            tn += 1
    total = tp + fp + tn + fn
    return {"accuracy": round((tp + tn) / total, 4) if total else 0.0,
            "tp": tp, "fp": fp, "tn": tn, "fn": fn,
            "uncertain_auto_held": uncertain, "total": total}


def crawl_coverage_metric(coverages):
    items = [c if isinstance(c, CrawlCoverage) else CrawlCoverage.from_dict(c)
             for c in coverages or []]
    aggregate = CrawlCoverage(
        discovered=sum(c.discovered for c in items),
        processed=sum(c.processed for c in items),
        failed=sum(c.failed for c in items),
        skipped=sum(c.skipped for c in items),
        pagination_pages_discovered=sum(
            c.pagination_pages_discovered for c in items),
        pagination_pages_processed=sum(
            c.pagination_pages_processed for c in items))
    return {"aggregate": aggregate.to_dict(),
            "coverage_ratio": aggregate.coverage_ratio,
            "complete_sources": sum(c.is_complete for c in items),
            "sources": len(items)}


GOLDEN_PATH = Path(__file__).resolve().parent / "golden_dataset.json"


def load_golden(path=None):
    data = json.loads(Path(path or GOLDEN_PATH).read_text(encoding="utf-8"))
    return data["items"] if isinstance(data, dict) else data


def evaluate_golden(path=None):
    """Run classifier + dedup + normalization round-trip on the golden set.

    Honest scope: field precision/recall here measures normalization
    round-trip of evidence-reviewed values, NOT live extraction accuracy;
    classification is title+organization keywords only (source category
    is never used as a feature).
    """
    items = load_golden(path)
    predicted_categories = [classify_text(item.get("title") or "",
                                          item.get("organization") or "")[0]
                            for item in items]
    classification = classification_accuracy(items, predicted_categories)
    normalized = [{**item,
                   **{f: normalize_value(f, item.get(f))[1]
                      for f in ("title", "organization", "date", "url")}}
                  for item in items]
    fields = field_precision_recall(items, normalized,
                                    fields=["title", "organization",
                                            "date", "url"])
    resolution = entity_resolution(items)
    clustered = set()
    for cluster in resolution["clusters"]:
        indexes = cluster["record_indexes"]
        for i in indexes:
            for j in indexes:
                if i < j:
                    clustered.add((i, j))
    pairs = []
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            expected = bool(
                items[i]["category"] == items[j]["category"]
                and _match_key(items[i].get("title"))
                == _match_key(items[j].get("title"))
                and _match_key(items[i].get("organization"))
                == _match_key(items[j].get("organization"))
                and items[i].get("organization"))
            pairs.append({"a": items[i], "b": items[j],
                          "is_duplicate": expected})
    # Golden has no natural duplicate pairs, so add one derived
    # mirror-URL variant per item as an expected duplicate; without
    # this, duplicate recall would be unmeasured (tp=0).
    for item in items:
        variant = {**item, "url": (item.get("url") or "") + "?mirror=1"}
        pairs.append({"a": item, "b": variant, "is_duplicate": True})
    duplicates = duplicate_accuracy(pairs)
    gate_counts = Counter()
    for item in items:
        schema = category_schema(item["category"])
        row = {schema["title"]: item.get("title") or "",
               schema["organization"]: item.get("organization") or "",
               schema["official_link"]: item.get("url") or "",
               schema["deadline"]: item.get("date") or ""}
        provenance = [{"field": schema["title"],
                       "supporting_text": item.get("title"),
                       "confidence": 1.0, "state": "Valid"}]
        gate_counts[gate(item["category"], row, provenance=provenance,
                         today=date(2026, 12, 17))["decision"]] += 1
    return {
        "count": len(items),
        "by_category": dict(sorted(Counter(
            i["category"] for i in items).items())),
        "classification": classification,
        "field_normalization": fields,
        "duplicates": duplicates,
        "entity_resolution": {
            "clusters": resolution["cluster_count"],
            "duplicate_clusters": resolution["duplicate_cluster_count"],
            "uncertain_pairs_auto_held": len(resolution["uncertain_pairs"])},
        "gate_distribution_minimal_rows": dict(sorted(gate_counts.items())),
    }
