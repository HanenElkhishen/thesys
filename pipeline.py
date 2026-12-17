"""Pipeline: discover -> extract -> structure per category schema -> dedup
-> store -> export. Raw source data is preserved in the store; structured
rows contain only published values, with unknowns left blank.
"""
import hashlib
import io
import json
import re
import uuid
from difflib import SequenceMatcher

from extractors import FetchError, Fetcher, discover, ocr_image
from schemas import category_schema, empty_row, validate_row
from quality import quality_gate
from store import is_amendment, normalize_title

_ARABIC = re.compile(r"[\u0600-\u06FF]")
_REFERENCE_KEYS = ("reference", "ref", "tender no", "tender number", "رقم المناقصة", "رقم العملية", "المرجع")
# Generic published-field aliases mapped onto schema columns when present.
_FIELD_ALIASES = {
    "organization": ("Organization", "Organization (required)", "Organizer"),
    "organization_ar": ("Organization (Arabic)",),
    "deadline": ("Deadline", "Application Deadline", "Registration Deadline"),
    "sector": ("Sector", "Sector (required)", "Sectors"),
    "country": ("Country", "Country/Countries", "Eligible Country/ Countries (required)"),
    "city": ("City (if exists)",),
    "contacts": ("Official Contacts",),
    "application_url": ("Application URL", "Application URL (if exists)",
                        "Application/Registration Link (might be same as Official Link)",
                        "Application/Registration Link (might be same as Program Official Link)",
                        "Registration Link (can be the event link itself)"),
}


def _is_arabic(text):
    letters = [c for c in text or "" if c.isalpha()]
    return bool(letters) and sum(bool(_ARABIC.match(c)) for c in letters) / len(letters) > 0.3


def _set(row, candidates, value):
    for column in candidates:
        if column in row and value and not row[column]:
            row[column] = value
            return


def structure_record(category, record, source):
    """Map one raw record onto exactly its category schema."""
    schema = category_schema(category)
    row = empty_row(category)
    fields = record.fields or {}

    # Direct schema fields published by the source pass through untouched.
    for column in schema["columns"]:
        if column in fields and fields[column] not in (None, ""):
            row[column] = fields[column]

    title = record.title or ""
    if _is_arabic(title):
        row["Title (Arabic)"] = row["Title (Arabic)"] or title
        row[schema["title"]] = row[schema["title"]] or title
    else:
        row[schema["title"]] = row[schema["title"]] or title

    text = record.text or ""
    if text:
        if _is_arabic(text):
            _set(row, ("Description (Arabic)",), text)
        _set(row, ("Description", "Description(required)"), text)

    _set(row, (schema["official_link"],), record.url)
    if source.publisher_type == "Aggregator":
        _set(row, ("Aggregator Link (invisible)",), record.url)
    if record.documents:
        _set(row, ("Official Documents", "Official documents (if exists)",
                   "Official Documents (if exists)"), "\n".join(record.documents))

    lowered = {str(k).strip().lower(): v for k, v in fields.items()}
    for alias, candidates in _FIELD_ALIASES.items():
        for key in (alias, alias.replace("_", " ")):
            if lowered.get(key):
                _set(row, candidates, lowered[key])
    if fields.get("organization"):
        _set(row, (schema["organization"],), fields["organization"])
    if fields.get("deadline"):
        _set(row, (schema["deadline"],), fields["deadline"])
    if row.get(schema["deadline"]):
        _set(row, ("Deadline Type",), "Fixed Date")

    # Preserve every other published field verbatim in Custom Fields.
    known = set(schema["columns"]) | {k for keys in
             [("organization", "organization_ar", "deadline", "sector", "country", "city", "contacts", "application_url")]
             for k in keys}
    extras = [f"{k}: {v}" for k, v in fields.items()
              if k not in known and v not in (None, "")]
    if record.published_at:
        extras.append(f"Published: {record.published_at}")
    if extras:
        existing = row.get("Custom Fields", "")
        row["Custom Fields"] = " | ".join([existing, *extras]) if existing else " | ".join(extras)
    return validate_row(category, row)


def record_reference(record):
    for key, value in (record.fields or {}).items():
        if str(key).strip().lower() in _REFERENCE_KEYS and value:
            return str(value).strip()
    return str((record.raw or {}).get("reference", "") or "")


def run_source(source, store, *, fetcher=None, provider=None, api_key=None, recognizer=None):
    """Run one source end to end. API key is request-scoped only."""
    fetcher = fetcher or Fetcher()
    store.upsert_source(source)
    ocr = None
    if recognizer is not None:
        ocr = lambda image, mime: ocr_image(image, mime, provider=provider, api_key=api_key, recognizer=recognizer)
    elif provider and api_key:
        ocr = lambda image, mime: ocr_image(image, mime, provider=provider, api_key=api_key)
    stats = {"source": source.id, "category": source.category, "discovered": 0,
             "inserted": 0, "duplicate": 0, "replaced_aggregator": 0,
             "amendment": 0, "review": 0}
    try:
        records = discover(source, fetcher, ocr=ocr)
    except FetchError as error:
        store.upsert_source(source, status="error", error=str(error), count=0)
        stats["error"] = str(error)
        return stats
    stats["discovered"] = len(records)
    for record in records:
        raw_id = store.add_raw(source.category, source.id, record)
        row = structure_record(source.category, record, source)
        schema = category_schema(source.category)
        status = "ready"
        if not row[schema["title"]] or record.needs_ocr:
            status = "review"
            stats["review"] += 1
        # Canonical exported organization name; original stays in raw record.
        org_column = schema["organization"]
        if row.get(org_column):
            row[org_column] = store.canonical_organization(row[org_column])
        _, action = store.upsert_opportunity(
            source.category, row, source=source, raw_id=raw_id,
            reference=record_reference(record),
            amendment=is_amendment(record.title, record.text[:200]),
            status=status,
            provenance={"source_url": record.url or source.url, "adapter": source.adapter,
                        "model_version": provider or "", "raw_hash": str(raw_id or "")},
        )
        stats[action] = stats.get(action, 0) + 1
    store.upsert_source(source, status="ok", error="", count=stats["discovered"])
    return stats


def run_registry(sources, store, *, fetcher=None, provider=None, api_key=None, recognizer=None):
    return [run_source(s, store, fetcher=fetcher, provider=provider, api_key=api_key,
                       recognizer=recognizer)
            for s in sources if s.enabled]


def export_json(store, category):
    return json.dumps(store.export_rows(category), ensure_ascii=False, indent=2) + "\n"


def export_excel(store, category):
    """Excel export with exactly the locked schema columns, in order."""
    return _excel_bytes(category, store.export_rows(category))



def _title_org_key(category, row):
    schema = category_schema(category)
    return (normalize_title(row.get(schema["title"], "") or row.get("Title (Arabic)", "")),
            normalize_title(row.get(schema["organization"], "") or row.get("Organization (Arabic)", "")))


def duplicate_gate(store, category, candidates, *, override=False):
    """Main-site duplicate key is title + organization.

    Returns (accepted, blocked) where blocked is [(candidate, reason)].
    Exact title+org already exported (same deadline/reference) is blocked;
    identical title+org with a different cycle/deadline/reference is a
    recurring-opportunity false-rejection risk flagged for a reviewer;
    near-duplicates within the same organization are flagged to review.
    Original titles are never altered to force acceptance.
    """
    schema = category_schema(category)
    exported = [] if override else store.exported_title_org_keys(category)
    exported_by_key = {}
    for item in exported:
        key = (normalize_title(item["title"]), normalize_title(item["organization"]))
        exported_by_key.setdefault(key, []).append(item)
    accepted, blocked, seen_in_batch = [], [], {}
    for candidate in candidates:
        row = candidate["row"]
        key = _title_org_key(category, row)
        deadline = str(row.get(schema["deadline"], "") or "")
        reference = candidate.get("reference", "")
        reason = None
        for prior in exported_by_key.get(key, []):
            if (prior["deadline"] or "") == deadline and (prior["reference"] or "") == reference:
                reason = "exact title+organization already exported (main site would reject as duplicate)"
                break
            reason = ("recurring opportunity: identical title+organization already exported "
                      "with a different cycle/deadline/reference; reviewer must decide on "
                      "distinguishing title detail from source data (false-rejection risk)")
        if reason is None and key in seen_in_batch:
            prior = seen_in_batch[key]
            if prior[0] == deadline and prior[1] == reference:
                reason = "exact title+organization duplicated within export batch"
            else:
                reason = ("recurring opportunity within batch: identical title+organization, "
                          "different cycle/deadline/reference; reviewer decision required")
        if reason is None:
            for prior in exported + [c for c in accepted]:
                if "row" in prior:
                    prior_title = prior["row"].get(schema["title"], "")
                    prior_org = prior["row"].get(schema["organization"], "")
                else:
                    prior_title = prior.get("title", "")
                    prior_org = prior.get("organization", "")
                if normalize_title(prior_org) != key[1] or not key[0]:
                    continue
                similarity = SequenceMatcher(None, key[0], normalize_title(prior_title)).ratio()
                if 0.88 <= similarity < 1.0:
                    reason = f"near-duplicate title within same organization (similarity {similarity:.0%})"
                    break
        if reason:
            blocked.append((candidate, reason))
        else:
            accepted.append(candidate)
            seen_in_batch[key] = (deadline, reference)
    return accepted, blocked


def export_batch(store, category, *, fmt="xlsx", override=False, url_checker=None):
    """Incremental append-only export: only approved, quality-gate-passed,
    never-exported records. Re-export requires explicit override and is
    flagged in the ledger. Returns dict with file bytes + batch metadata."""
    candidates = store.export_candidates(category, override=override)
    passed, quarantined = [], []
    for candidate in candidates:
        ok, issues, _ = quality_gate(category, candidate["row"], url_checker=url_checker)
        if ok:
            passed.append(candidate)
        else:
            store.quarantine(candidate["id"], issues)
            quarantined.append({"id": candidate["id"], "issues": issues})
    accepted, blocked = duplicate_gate(store, category, passed, override=override)
    for candidate, reason in blocked:
        store.quarantine(candidate["id"], [reason])
        quarantined.append({"id": candidate["id"], "issues": [reason]})

    rows = [c["row"] for c in accepted]
    if fmt == "json":
        content = (json.dumps(rows, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    else:
        content = _excel_bytes(category, rows)
    batch_id = f"{category}-{uuid.uuid4().hex[:12]}"
    checksum = hashlib.sha256(content).hexdigest()
    record_ids = [c["id"] for c in accepted]
    store.record_export_batch(batch_id, category, fmt, record_ids, checksum, override=override)
    return {
        "batch_id": batch_id, "category": category, "format": fmt,
        "record_ids": record_ids, "record_count": len(record_ids),
        "checksum": checksum, "content": content, "quarantined": quarantined,
        "override": override,
        "warning": ("OVERRIDE: batch may contain already-exported records; "
                    "main-site append-only import will reject duplicates."
                    if override else ""),
    }


def _excel_bytes(category, rows):
    from openpyxl import Workbook
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Alignment, Font, PatternFill
    schema = category_schema(category)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Opportunities"
    sheet.freeze_panes = "A2"
    sheet.append(schema["columns"])
    for header in sheet[1]:
        header.font = Font(bold=True, color="FFFFFF")
        header.fill = PatternFill(fill_type="solid", fgColor="164237")
        header.alignment = Alignment(wrap_text=True, vertical="center")
        sheet.column_dimensions[header.column_letter].width = max(18, min(40, len(header.value) + 3))
    sheet.row_dimensions[1].height = 32
    for record in rows:
        sheet.append([ILLEGAL_CHARACTERS_RE.sub("", v) if isinstance(v, str) else v
                      for v in (record[c] for c in schema["columns"])])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
