"""Unified per-section workflow: persistent jobs + items, automatic
decisions, per-job Excel (exact locked schema, qualified only) and
Review report (auto-held with reasons; never a manual task).

Modes: website URL (category-only crawl), single URL, upload files.
All records feed the same structure -> quality/decision -> store path;
no export bypass. API keys are request-scoped closures only.
"""
import hashlib
import re
import io
import json
import uuid
from datetime import datetime, timezone
from urllib.parse import urlsplit

from crawl import CrawlBlocked, crawl_website, extract_single_url
from decision import decide
from extractors import Fetcher, RawRecord, extract_document
from pipeline import _excel_bytes, escape_formula, record_reference, structure_record
from registry import Source
from schemas import CATEGORIES, category_schema
from store import is_amendment
import quality_pipeline as qp
import usage as usage_mod

MODES = ("website", "single", "upload")


def _now():
    return datetime.now(timezone.utc).isoformat()


def ensure_tables(store):
    store.connection.executescript("""
        CREATE TABLE IF NOT EXISTS workflow_jobs (
            job_id TEXT PRIMARY KEY, category TEXT, mode TEXT, input_ref TEXT,
            status TEXT, progress INTEGER DEFAULT 0, discovered INTEGER DEFAULT 0,
            message TEXT DEFAULT '', error TEXT DEFAULT '',
            provider TEXT DEFAULT '', model TEXT DEFAULT '', created_by TEXT DEFAULT '',
            report_json TEXT DEFAULT '{}', created_at TEXT, updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS workflow_items (
            id INTEGER PRIMARY KEY, job_id TEXT, title TEXT, organization TEXT,
            deadline TEXT, url TEXT, status TEXT, reasons_json TEXT DEFAULT '[]',
            row_json TEXT DEFAULT '{}', opportunity_id INTEGER,
            retry_kind TEXT DEFAULT '', retry_ref TEXT DEFAULT '',
            retry_blob BLOB, created_at TEXT
        );
        CREATE INDEX IF NOT EXISTS workflow_items_job ON workflow_items(job_id);
    """)
    store.connection.commit()


def create_job(store, category, mode, input_ref, provider="", model="", user=None):
    ensure_tables(store)
    job_id = uuid.uuid4().hex[:16]
    store.connection.execute(
        "INSERT INTO workflow_jobs (job_id,category,mode,input_ref,status,provider,model,"
        "created_by,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (job_id, category, mode, input_ref, "queued", provider, model,
         str((user or {}).get("id") or (user or {}).get("username") or ""), _now(), _now()))
    store.connection.commit()
    return job_id


def _update_job(store, job_id, **fields):
    fields["updated_at"] = _now()
    assignments = ", ".join(f"{k}=?" for k in fields)
    store.connection.execute(
        f"UPDATE workflow_jobs SET {assignments} WHERE job_id=?",
        (*fields.values(), job_id))
    store.connection.commit()


def job_snapshot(store, job_id, *, with_items=True):
    ensure_tables(store)
    row = store.connection.execute(
        "SELECT * FROM workflow_jobs WHERE job_id=?", (job_id,)).fetchone()
    if row is None:
        return None
    job = dict(row)
    job["report"] = json.loads(job.pop("report_json") or "{}")
    counts = {"total": 0, "success": 0, "auto_held": 0, "failed": 0, "duplicates": 0}
    items = []
    for item in store.connection.execute(
            "SELECT * FROM workflow_items WHERE job_id=? ORDER BY id", (job_id,)):
        item = dict(item)
        item.pop("retry_blob", None)
        item["reasons"] = json.loads(item.pop("reasons_json") or "[]")
        item["row"] = json.loads(item.pop("row_json") or "{}")
        counts["total"] += 1
        counts[{"success": "success", "auto_held": "auto_held",
                "failed": "failed", "duplicate": "duplicates"}.get(
                    item["status"], "failed")] += 1
        items.append(item)
    job["counts"] = counts
    if with_items:
        job["items"] = items
    return job


def recover_stale_jobs(store, max_age_minutes=30):
    """Jobs left 'running' by a server restart become retryable errors,
    never orphaned forever. Partial items are preserved."""
    ensure_tables(store)
    from datetime import timedelta
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=max_age_minutes)).isoformat()
    cursor = store.connection.execute(
        "UPDATE workflow_jobs SET status='error', progress=100, "
        "message='توقفت المهمة بسبب إعادة تشغيل الخادم. النتائج الجزئية محفوظة ويمكن إعادة المحاولة.', "
        "error='interrupted_by_restart' WHERE status IN ('running','queued') AND updated_at<?",
        (cutoff,))
    store.connection.commit()
    return cursor.rowcount


def list_jobs(store, category=None, limit=20):
    ensure_tables(store)
    recover_stale_jobs(store)
    query = "SELECT job_id FROM workflow_jobs"
    params = []
    if category:
        query += " WHERE category=?"
        params.append(category)
    query += " ORDER BY created_at DESC LIMIT ?"
    params.append(max(1, min(int(limit), 100)))
    return [job_snapshot(store, r[0], with_items=False)
            for r in store.connection.execute(query, params)]


def _ocr_callable(store, primary, fallback, *, user=None, job_id=None, category=''):
    if not primary or not primary.get("api_key"):
        return None
    try:
        from providers import recognize_with_fallback
    except ImportError:
        from extractors import ocr_image
        return lambda image, mime: ocr_image(
            image, mime, provider=primary["provider"], api_key=primary["api_key"])

    gateway = usage_mod.AIGateway(store.connection)
    def ocr(image, mime):
        # Rule-based first / smart filter is applied by callers; AI only
        # for image understanding, cached by content fingerprint, budget
        # checked, usage logged per request (no key/content in log).
        def _call():
            text, meta = recognize_with_fallback(
                image, mime, primary=primary, fallback=fallback,
                conn=store.connection)
            return text, {"provider": meta.get("provider"), "model": meta.get("model"),
                          "cached": meta.get("cached")}
        result = gateway.call(
            _call, provider=primary.get("provider",""), model=primary.get("model",""),
            purpose="ocr", user=user, job_id=job_id, category=category,
            content=image, stage="ocr")
        return result
    return ocr


def _source_for(category, url, registry_sources):
    host = (urlsplit(url).hostname or "").lower()
    for source in registry_sources or []:
        if source.category == category and \
                (urlsplit(source.url).hostname or "").lower() == host:
            return source
    return Source(id=f"adhoc-{host or 'upload'}", name=host or "Uploaded files",
                  category=category, url=url or "https://example.invalid/",
                  adapter="html_listing", config={"verification_status": "needs-review"})


_DEADLINE_RE = re.compile(
    r"(?:deadline|closing date|آخر موعد|الموعد النهائي|تاريخ الإغلاق|فتح المظاريف|جلسة فتح)"
    r"[^0-9٠-٩]{0,30}(\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{4})", re.I)
_SECTOR_KEYWORDS = (
    ("مياه|طلمبات|صرف|water|pump", "Energy, Environment & Sustainability"),
    ("مستشفى|طبي|أدوية|health|medical", "Healthcare & Life Sciences"),
    ("مدرسة|تعليم|جامعة|education|school", "Education, Research & Training"),
    ("طريق|كوبري|إنشاء|مبنى|construction|road", "Real Estate, Construction & Infrastructure"),
    ("كمبيوتر|برمجيات|شبكات|software|computer", "Technology & Innovation"),
    ("سيارات|نقل|مركبات|transport|vehicle", "Transport, Logistics & Maritime"),
    ("كهرباء|طاقة|محولات|electric|energy", "Energy, Environment & Sustainability"),
    ("أغذية|زراعة|food|agriculture", "Agriculture, Food & Rural Development"),
)


def _enrich(category, record, row, source):
    """Evidence-based enrichment only: official source name as organization
    when the announcement is on its own site, deadline stated in text,
    sector from explicit deliverable keywords. Nothing invented."""
    schema = category_schema(category)
    text = f"{record.title} {record.text or ''}"
    if not row.get(schema["organization"]) and source.publisher_type == "Official" \
            and not source.id.startswith("adhoc"):
        row[schema["organization"]] = source.name.split("—")[0].strip()
    if not row.get(schema["deadline"]):
        match = _DEADLINE_RE.search(text)
        if match:
            row[schema["deadline"]] = match.group(1)
            row["Deadline Type"] = "Fixed Date"
    sector_col = schema.get("sector")
    if sector_col and sector_col in row and not row.get(sector_col):
        for pattern, sector in _SECTOR_KEYWORDS:
            if re.search(pattern, text, re.I):
                row[sector_col] = sector
                break
    if category == "tenders" and not row.get("Eligible Applicant Category"):
        if re.search(r"شركات|مقاولين|companies|contractors", text, re.I):
            row["Eligible Applicant Category"] = "Company"
    return row


def _process_records(store, job_id, category, records, source, *, ocr_used=False, user=None):
    """Structure -> decide -> store each record; per-item outcomes saved."""
    schema = category_schema(category)
    store.upsert_source(source)
    for record in records:
        try:
            raw_id = store.add_raw(category, source.id, record)
            qp.record_raw_evidence(store.connection, category, source.id,
                record.url or source.url, record.text or record.title,
                metadata={"adapter": source.adapter, "job_id": job_id})
            row = _enrich(category, record, structure_record(category, record, source), source)
            org_col = schema["organization"]
            if row.get(org_col):
                row[org_col] = store.canonical_organization(row[org_col])
            decision = decide(category, row, source=source,
                              needs_ocr=record.needs_ocr,
                              ocr_verified=ocr_used and not record.needs_ocr)
            # Field provenance first (supporting snippet from source text),
            # then explainable quality gate; mandatory failures cannot be
            # overridden by score. NeedsReview = auto-held, never a task.
            provenance = []
            for field, value in row.items():
                if value in (None, ""):
                    continue
                snippet = qp.find_supporting_snippet(
                    f"{record.title} {record.text or ''}", value)
                provenance.append({"field": field, "value": value,
                    "supporting_text": snippet,
                    "state": "Valid" if snippet else "Unverified"})
            qgate = qp.gate(category, row, source=source, provenance=provenance)
            decision["quality"] = qgate
            if qgate["decision"] != "Accepted" and decision["status"] == "auto_approved":
                decision["status"] = "auto_held"
                decision["reasons"] = decision["reasons"] + [
                    f"quality_gate:{qgate['decision']}:score={qgate['score']}"] + qgate.get("reasons", [])
            opp_id, action = store.upsert_opportunity(
                category, row, source=source, raw_id=raw_id,
                reference=record_reference(record),
                amendment=is_amendment(record.title, (record.text or "")[:200]),
                status=decision["status"],
                provenance={"source_url": record.url or source.url,
                            "adapter": source.adapter})
            for prov in provenance:
                qp.record_field_provenance(
                    store.connection, opp_id, category, prov["field"], prov["value"],
                    source_url=record.url or source.url,
                    supporting_text=prov["supporting_text"],
                    extraction_method=source.adapter, state=prov["state"])
            qp.record_opportunity_source_ref(
                store.connection, opp_id, category, source.id,
                record.url or source.url, authority=qp.authority_level(source))
            if action == "duplicate":
                status, reasons = "duplicate", ["duplicate:already_in_store"]
            else:
                store.set_decision(opp_id, decision)
                status = "success" if decision["status"] == "auto_approved" else "auto_held"
                reasons = decision["reasons"]
            _add_item(store, job_id, record, row, schema, status, reasons, opp_id)
        except Exception as error:  # partial success preserved
            _add_item(store, job_id, record, {}, schema, "failed",
                      [f"{type(error).__name__}: {error}"], None,
                      retry_kind="url", retry_ref=record.url)


def _add_item(store, job_id, record, row, schema, status, reasons, opp_id,
              retry_kind="", retry_ref="", retry_blob=None):
    store.connection.execute(
        "INSERT INTO workflow_items (job_id,title,organization,deadline,url,status,"
        "reasons_json,row_json,opportunity_id,retry_kind,retry_ref,retry_blob,created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (job_id, row.get(schema["title"], "") or record.title,
         row.get(schema["organization"], ""), row.get(schema["deadline"], ""),
         record.url, status, json.dumps(reasons, ensure_ascii=False),
         json.dumps(row, ensure_ascii=False), opp_id, retry_kind, retry_ref,
         retry_blob, _now()))
    store.connection.commit()


def run_job(store, job_id, *, url="", files=None, primary=None, fallback=None,
            registry_sources=None, fetcher=None, user=None):
    """Execute a workflow job end to end. Keys live only in arguments."""
    ensure_tables(store)
    job = job_snapshot(store, job_id, with_items=False)
    category, mode = job["category"], job["mode"]
    fetcher = fetcher or Fetcher()
    ocr = _ocr_callable(store, primary, fallback, user=user, job_id=job_id, category=category)
    _update_job(store, job_id, status="running", progress=5,
                message="بدأ الفحص…")
    try:
        if mode == "website":
            source = _source_for(category, url, registry_sources)

            def progress(report):
                _update_job(store, job_id, discovered=report["discovered"],
                            progress=min(80, 10 + report["pages_visited"] * 2),
                            message=f"اكتُشف {report['discovered']} إعلانًا حتى الآن…")
            records, report = crawl_website(
                category, url, fetcher, ocr=ocr,
                registry_source=source if not source.id.startswith("adhoc") else None,
                max_items=100, detail_limit=25, progress=progress)
            coverage = qp.CrawlCoverage(
                discovered=report.get("discovered", len(records)),
                processed=len(records), failed=len(report.get("errors", [])),
                skipped=report.get("other_category_skipped", 0) + report.get("robots_skipped", 0),
                pagination_pages_discovered=report.get("pages_visited", 0),
                pagination_pages_processed=report.get("pages_visited", 0))
            report["coverage"] = coverage.to_dict() if hasattr(coverage, "to_dict") else qp.coverage_dict(
                discovered=coverage.discovered, processed=coverage.processed,
                failed=coverage.failed, skipped=coverage.skipped)
            _update_job(store, job_id, discovered=len(records), progress=85,
                        report_json=json.dumps(report, ensure_ascii=False),
                        message="معالجة الإعلانات المكتشفة…")
            if not records:
                _update_job(store, job_id, status="done", progress=100,
                            message="لم يُعثر على إعلانات مطابقة لهذا القسم في الموقع. "
                                    "تأكد من الرابط أو جرّب رابط قسم الإعلانات مباشرة.")
                return job_snapshot(store, job_id)
            _process_records(store, job_id, category, records, source,
                             ocr_used=bool(ocr), user=user)
        elif mode == "single":
            source = _source_for(category, url, registry_sources)
            records = extract_single_url(category, url, fetcher, ocr=ocr)
            _update_job(store, job_id, discovered=len(records), progress=70)
            _process_records(store, job_id, category, records, source,
                             ocr_used=bool(ocr), user=user)
        elif mode == "upload":
            source = _source_for(category, "", registry_sources)
            total = max(1, len(files or []))
            for index, (filename, content, content_type) in enumerate(files or []):
                _update_job(store, job_id,
                            progress=int(10 + 80 * index / total),
                            message=f"معالجة الملف {filename}…")
                try:
                    records = extract_document(content, filename, content_type,
                                               {}, ocr=ocr)
                    for record in records:
                        record.url = record.url or filename
                        record.raw["uploaded_file"] = filename
                    _process_records(store, job_id, category, records, source,
                                     ocr_used=bool(ocr))
                except Exception as error:
                    record = RawRecord(title=filename, url=filename)
                    _add_item(store, job_id, record, {}, category_schema(category),
                              "failed", [f"{type(error).__name__}: {error}"], None,
                              retry_kind="file", retry_ref=filename,
                              retry_blob=content)
        else:
            raise ValueError(f"وضع إدخال غير معروف: {mode}")
    except CrawlBlocked as error:
        _update_job(store, job_id, status="blocked", progress=100,
                    error=str(error), message=str(error))
        return job_snapshot(store, job_id)
    except Exception as error:
        _update_job(store, job_id, status="error", progress=100,
                    error=f"{type(error).__name__}: {error}",
                    message="حدث خطأ أثناء الفحص. النتائج الجزئية محفوظة ويمكن "
                            "إعادة محاولة العناصر الفاشلة فقط.")
        return job_snapshot(store, job_id)
    snap = job_snapshot(store, job_id)
    _update_job(store, job_id, status="done", progress=100,
                discovered=snap["counts"]["total"],
                message="اكتمل الفحص. النتائج الجاهزة للتصدير في ملف Excel واحد، "
                        "وغير المؤكد محجوز تلقائيًا في تقرير المراجعة.")
    return job_snapshot(store, job_id)


def retry_failed(store, job_id, *, primary=None, fallback=None, fetcher=None):
    """Reprocess only failed items; successes are never reprocessed."""
    ensure_tables(store)
    job = job_snapshot(store, job_id, with_items=False)
    category = job["category"]
    fetcher = fetcher or Fetcher()
    ocr = _ocr_callable(store, primary, fallback)
    failed = [dict(r) for r in store.connection.execute(
        "SELECT * FROM workflow_items WHERE job_id=? AND status='failed'", (job_id,))]
    if not failed:
        return job_snapshot(store, job_id)
    _update_job(store, job_id, status="running", progress=50,
                message="إعادة محاولة العناصر الفاشلة فقط…")
    for item in failed:
        store.connection.execute("DELETE FROM workflow_items WHERE id=?", (item["id"],))
        store.connection.commit()
        try:
            if item["retry_kind"] == "file" and item["retry_blob"]:
                records = extract_document(item["retry_blob"], item["retry_ref"],
                                           "", {}, ocr=ocr)
                source = _source_for(category, "", None)
            elif item["retry_ref"].startswith("http"):
                records = extract_single_url(category, item["retry_ref"],
                                             fetcher, ocr=ocr)
                source = _source_for(category, item["retry_ref"], None)
            else:
                raise ValueError("لا توجد بيانات كافية لإعادة المحاولة.")
            _process_records(store, job_id, category, records, source,
                             ocr_used=bool(ocr), user=user)
        except Exception as error:
            record = RawRecord(title=item["title"], url=item["url"])
            _add_item(store, job_id, record, {}, category_schema(category),
                      "failed", [f"{type(error).__name__}: {error}"], None,
                      retry_kind=item["retry_kind"], retry_ref=item["retry_ref"],
                      retry_blob=item["retry_blob"])
    _update_job(store, job_id, status="done", progress=100,
                message="اكتملت إعادة المحاولة.")
    return job_snapshot(store, job_id)


def job_excel(store, job_id):
    """One Excel per scan: qualified (auto-approved) rows only, exact schema."""
    job = job_snapshot(store, job_id)
    rows = [item["row"] for item in job["items"] if item["status"] == "success"]
    return _excel_bytes(job["category"], rows), len(rows)


def review_report_excel(store, job_id):
    """Auto-held/failed/duplicate items with reasons (audit, not a task)."""
    from openpyxl import Workbook
    job = job_snapshot(store, job_id)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Review"
    sheet.append(["Title", "Organization", "Deadline", "Source URL", "Status",
                  "Reasons (auto-held by system; no manual action required)"])
    for item in job["items"]:
        if item["status"] == "success":
            continue
        sheet.append([escape_formula(item["title"]), escape_formula(item["organization"]),
                      item["deadline"], item["url"], item["status"],
                      escape_formula("; ".join(item["reasons"]))])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def dashboard(store, registry_sources):
    ensure_tables(store)
    categories = {}
    for category in CATEGORIES:
        sources = [s for s in registry_sources or [] if s.category == category]
        categories[category] = {
            "label_ar": CATEGORIES[category]["label_ar"],
            "label_en": CATEGORIES[category]["label_en"],
            "columns": len(CATEGORIES[category]["columns"]),
            "sources": len(sources),
            "enabled_sources": sum(1 for s in sources if s.enabled),
        }
    return {"categories": categories, "jobs": list_jobs(store, limit=10)}
