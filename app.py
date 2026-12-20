import functools
import hmac
import io
import json
import logging
import os
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event, Thread
from zipfile import ZIP_DEFLATED, ZipFile

import requests
from flask import Flask, Response, jsonify, redirect, render_template, request, send_file, session
from waitress import serve
from werkzeug.exceptions import RequestEntityTooLarge

from applicant_eligibility import APPLICANT_CATEGORY_COLUMN
from notice_upload import UPLOAD_LIMIT, read_notice_upload
from ocr import DEFAULT_PROVIDER, GEMINI_STRUCTURED_MODEL, PROVIDERS, STRUCTURED_PROVIDERS, ScanError
from scan_jobs import ScanJobs
from scanner import (
    CATEGORY_URL, MAX_PAGES, MAX_START_PAGE, SOURCE_TIMEZONE, archive_notices, posts_published_on, retry_scan, scan, source_url,
)
from tender_excel import build_tender_workbook
from tender_import import AGGREGATOR_COLUMN, DOCUMENTS_COLUMN, IMPORT_COLUMNS, REQUIRED_TITLE, normalize_import_row
from tender_scope import is_amendment_row, is_in_scope_row
from tender_sectors import SECTOR_COLUMN
from pipeline import export_batch, export_excel, export_json, ingest_rows, run_source
from registry import Source
from registry import load_registry
from schemas import CATEGORIES
from store import Store
import aggregators as aggregators_mod
import workflow as workflow_engine
import infra
import quality_pipeline as qp
import usage as usage_mod

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 8192
app.secret_key = os.getenv("THE_SYSTEM_SECRET_KEY", "dev-only-change-me")
infra.configure_session(app)
REPORT_LIMIT = 16 * 1024 * 1024
MAX_FALLBACKS = 3
SCAN_HEARTBEAT_SECONDS = 10
scan_jobs = ScanJobs()
PROJECT_ROOT = Path(__file__).resolve().parent


def project_files():
    """Runtime files for /source.zip, discovered so new modules/data files
    (e.g. sources.json) can never be silently left out of the download."""
    files = []
    for pattern in ("*.py", "*.json", "templates/*", "static/*"):
        for path in sorted(PROJECT_ROOT.glob(pattern)):
            if path.is_file() and not path.name.startswith("test_"):
                files.append(path.relative_to(PROJECT_ROOT).as_posix())
    for extra in ("requirements.txt", "README.md", "Run-Scanner.bat", ".gitignore"):
        if (PROJECT_ROOT / extra).exists() and extra not in files:
            files.append(extra)
    return tuple(files)


PROJECT_FILES = project_files()


def api_token():
    return app.config.get("THE_SYSTEM_API_TOKEN") or os.getenv("THE_SYSTEM_API_TOKEN", "")


def require_api_token(view):
    """Bearer-token guard for mutating/export endpoints.

    Inactive while THE_SYSTEM_API_TOKEN is unset (local 127.0.0.1 use);
    once set, every guarded endpoint needs Authorization: Bearer <token>
    (or X-API-Token). Set it before binding to a non-loopback HOST.
    """
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        token = api_token()
        if token:
            supplied = request.headers.get("X-API-Token", "")
            auth = request.headers.get("Authorization", "")
            if auth.lower().startswith("bearer "):
                supplied = auth[7:].strip()
            if not hmac.compare_digest(supplied, token):
                return {"error": "غير مصرح. مطلوب رمز API صالح."}, 401
        return view(*args, **kwargs)
    return wrapped


@app.get("/")
def home():
    """Simple one-screen face (approved 2026-12-20): section + aggregator
    preset / website / single / upload + one Start button. Advanced pages
    stay reachable via small links."""
    categories = {key: {"label_ar": item["label_ar"], "label_en": item["label_en"],
                        "columns": list(item["columns"])}
                  for key, item in CATEGORIES.items()}
    return render_template("simple.html", categories=categories,
                           presets=aggregators_mod.all_presets())


@app.get("/api/aggregators")
def aggregators_api():
    return jsonify({"presets": aggregators_mod.all_presets(),
                    "held_candidates": aggregators_mod.HELD_CANDIDATES})


@app.get("/hot")
def hot_scanner():
    return render_template(
        "index.html", category_url=CATEGORY_URL, max_pages=MAX_PAGES, max_start_page=MAX_START_PAGE,
        providers=PROVIDERS, default_provider=DEFAULT_PROVIDER, structured_model=GEMINI_STRUCTURED_MODEL,
        structured_providers=STRUCTURED_PROVIDERS, max_fallbacks=MAX_FALLBACKS,
        today=datetime.now(SOURCE_TIMEZONE).date().isoformat(), upload_limit=UPLOAD_LIMIT,
    )


@app.get("/source.zip")
def download_source():
    archive = io.BytesIO()
    with ZipFile(archive, "w", ZIP_DEFLATED) as bundle:
        for filename in project_files():
            bundle.write(PROJECT_ROOT / filename, f"the-system/{filename}")
    archive.seek(0)
    return send_file(archive, mimetype="application/zip", as_attachment=True, download_name="the-system.zip")


def json_download(data, filename):
    return Response(json.dumps(data, ensure_ascii=False, indent=2) + "\n", headers={
        "Content-Type": "application/json; charset=utf-8",
        "Content-Disposition": f'attachment; filename="{filename}"',
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    })


@app.get("/opportunity-import-template.json")
def download_import_template():
    return json_download([dict.fromkeys(IMPORT_COLUMNS, "")], "opportunity-import-tender-v1.7.0-template.json")


def read_export_payload():
    request.max_content_length = REPORT_LIMIT
    request.max_form_memory_size = REPORT_LIMIT
    try:
        return json.loads(request.form.get("report", ""))
    except (ValueError, RecursionError):
        raise ValueError("النتائج مش بصيغة JSON صالحة.") from None


def import_rows(records, *, amendments_only=False):
    """Split Hot Information rows; one bad row never fails the export.

    Returns (rows, held) where held=[(row, reasons)] auto-held rows.
    Amendments are returned separately by the amendments endpoint.
    """
    if not isinstance(records, list):
        raise ValueError("تنزيل Excel متاح لنتائج الاستخراج المنظّم.")
    rows, held = [], []
    for record in records:
        if not isinstance(record, dict):
            held.append(({}, ["invalid_record:not_an_object"]))
            continue
        row = normalize_import_row(record)
        if not is_in_scope_row(row):
            continue
        if amendments_only:
            if is_amendment_row(row):
                links = [*row[DOCUMENTS_COLUMN].splitlines(), row[AGGREGATOR_COLUMN], row["Tender URL"]]
                row[DOCUMENTS_COLUMN] = "\n".join(dict.fromkeys(link for link in links if link))
                rows.append(row)
            continue
        if is_amendment_row(row):
            held.append((row, ["amendment:use_amendments_workbook"]))
            continue
        rows.append(row)
    return rows, held


def hot_information_source():
    return Source.from_dict({
        "id": "SRC-HOT", "name": "Hot Information", "category": "tenders",
        "url": "https://hotinformation.news", "adapter": "hot_information",
        "publisher_type": "Aggregator", "priority": 1,
        "config": {"verification_status": "needs-review", "ocr_detail": True},
    })


_hot_export_cache = {}


def gated_hot_export(records):
    """Route Hot Information through store+decision+dedup+ledger (same
    path as multi-source). Returns (accepted_rows, held)."""
    import hashlib as _hashlib
    cache_key = _hashlib.sha256(json.dumps(records, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()
    if cache_key in _hot_export_cache:
        # Same scan downloaded as JSON and Excel is one ledger batch,
        # not a duplicate export.
        return _hot_export_cache[cache_key]
    rows, held = import_rows(records)
    store = opportunities_store()
    _, ingest_held = ingest_rows(store, "tenders", rows, hot_information_source(),
                                 ocr_verified=True)
    batch = export_batch(store, "tenders", fmt="json")
    held = held + ingest_held + [({}, q["issues"]) for q in batch["quarantined"]
                                 if q["issues"] and not any(q["issues"] == h[1] for h in ingest_held)]
    result = (batch["rows"], held, batch)
    if len(_hot_export_cache) > 50:
        _hot_export_cache.clear()
    _hot_export_cache[cache_key] = result
    return result


@app.post("/results.json")
@require_api_token
def download_results():
    try:
        report = read_export_payload()
        if isinstance(report, list):
            report, _held, _batch = gated_hot_export(report)
    except ValueError as error:
        return {"error": str(error)}, 400
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%S")
    if isinstance(report, list):
        return json_download(report, f"opportunity-import-tender-{timestamp}.json")
    if not isinstance(report, dict) or not isinstance(report.get("results"), list):
        return {"error": "ملف النتائج ناقص."}, 400
    return json_download(report, f"hot-information-tenders-{timestamp}.json")


@app.post("/results.xlsx")
@require_api_token
def download_excel():
    return excel_download()


@app.post("/results-amendments.xlsx")
@require_api_token
def download_amendments():
    return excel_download(amendments_only=True)


def excel_download(*, amendments_only=False):
    try:
        payload = read_export_payload()
        if amendments_only:
            rows, _held = import_rows(payload, amendments_only=True)
            if not rows:
                return {"error": "مفيش تأجيلات أو استدراكات في نتائج الفحص."}, 422
            held = []
        else:
            rows, held, _batch = gated_hot_export(payload)
    except ValueError as error:
        return {"error": str(error)}, 400
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%S")
    prefix = "tender-amendments" if amendments_only else "opportunity-import-tender"
    response = send_file(
        build_tender_workbook(rows, amendments_only=amendments_only, held=held),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=f"{prefix}-{timestamp}.xlsx",
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Auto-Held-Count"] = str(len(held))
    return response


def stream_scan(events):
    pending = Queue(maxsize=1)
    cancelled = Event()
    end = object()

    def enqueue(item):
        while not cancelled.is_set():
            try:
                pending.put(item, timeout=1)
                return True
            except Full:
                continue
        return False

    def produce():
        try:
            for event in events:
                if not enqueue(json.dumps(event, ensure_ascii=False) + "\n"):
                    return
        except Exception as error:
            app.logger.error("Scan failed (%s)", type(error).__name__)
            enqueue(json.dumps({"type": "fatal", "message": "حصل خطأ أثناء الفحص."}, ensure_ascii=False) + "\n")
        finally:
            try:
                events.close()
            finally:
                enqueue(end)

    Thread(target=produce, daemon=True).start()
    try:
        while True:
            try:
                item = pending.get(timeout=SCAN_HEARTBEAT_SECONDS)
            except Empty:
                yield "\n"
                continue
            if item is end:
                break
            yield item
    finally:
        cancelled.set()


def parse_publication_date(value):
    try:
        if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError
        day = date.fromisoformat(value)
    except ValueError:
        raise ValueError("اختار تاريخ نشر صالح من التقويم.") from None
    if day > datetime.now(SOURCE_TIMEZONE).date():
        raise ValueError("اختار تاريخ النهارده أو يوم قبله.")
    return day


def scan_credentials(data, mode):
    fallbacks = data.get("fallbacks", [])
    if not isinstance(fallbacks, list) or len(fallbacks) > MAX_FALLBACKS:
        raise ValueError(f"تقدر تضيف لحد {MAX_FALLBACKS} بدائل.")

    credentials = []
    used_keys = set()
    for index, entry in enumerate([data, *fallbacks]):
        if not isinstance(entry, dict):
            raise ValueError("بيانات المزوّد البديل مش صالحة.")
        provider = entry.get("provider", "google_cloud_vision" if index == 0 else None)
        if not isinstance(provider, str) or provider not in PROVIDERS:
            raise ValueError("اختار مزوّد API من القائمة.")
        if mode == "structured" and provider not in STRUCTURED_PROVIDERS:
            raise ValueError("استخدم Gemini أو OpenRouter للاستخراج المنظّم.")
        key = entry.get("api_key")
        if not isinstance(key, str) or not re.fullmatch(r"[!-~]{1,512}", key.strip()):
            raise ValueError(f"اكتب مفتاح API صالح لـ {PROVIDERS[provider].label}.")
        key = key.strip()
        if key in used_keys:
            raise ValueError("كل مفتاح API يتضاف مرة واحدة.")
        credentials.append((provider, key))
        used_keys.add(key)
    return credentials


def scan_events(data, *, cancelled=None, upload=None):
    if not isinstance(data, dict):
        raise ValueError("بيانات الطلب مش صالحة.")
    mode = data.get("mode", "raw")
    if mode not in ("raw", "structured"):
        raise ValueError("اختار وضع الفحص من القائمة.")
    credentials = scan_credentials(data, mode)
    provider, key = credentials[0]
    if upload is not None or "direct_url" in data:
        if any(field in data for field in ("publication_date", "notice_url", "start_page", "page_count")):
            raise ValueError("اختار طريقة فحص واحدة.")
        if upload is not None:
            if "direct_url" in data:
                raise ValueError("اختار رفع ملف أو رابط إعلان.")
            return scan(key, 1, 1, provider, mode, credentials[1:], upload=upload, cancelled=cancelled)
        selected = data["direct_url"]
        if (not isinstance(selected, str) or len(selected) > 2048
                or not selected.startswith(("https://", "http://"))
                or not (direct_url := source_url(CATEGORY_URL, selected))):
            raise ValueError("حط رابط صفحة إعلان من Hot Information.")
        return scan(key, 1, 1, provider, mode, credentials[1:], direct_url=direct_url, cancelled=cancelled)

    publication_date = data.get("publication_date")
    notice_url = None
    if "notice_url" in data:
        selected = data["notice_url"]
        if publication_date is None:
            raise ValueError("اختار تاريخ النشر قبل فحص إعلان واحد.")
        if (not isinstance(selected, str) or len(selected) > 2048
                or not selected.startswith("https://")
                or not (notice_url := source_url(CATEGORY_URL, selected))):
            raise ValueError("اختار إعلان صالح من قائمة إعلانات التاريخ.")
    if publication_date is not None:
        day = parse_publication_date(publication_date)
        return scan(key, 1, 1, provider, mode, credentials[1:], publication_date=day,
                    notice_url=notice_url, cancelled=cancelled)

    start_page = data.get("start_page")
    page_count = data.get("page_count")
    if type(start_page) is not int or not 1 <= start_page <= MAX_START_PAGE:
        raise ValueError(f"رقم البداية لازم يكون من 1 لحد {MAX_START_PAGE}.")
    if type(page_count) is not int or not 1 <= page_count <= MAX_PAGES:
        raise ValueError(f"عدد الصفحات لازم يكون من 1 لحد {MAX_PAGES}.")

    return scan(key, start_page, page_count, provider, mode, credentials[1:], cancelled=cancelled)


def read_scan_request(*, cancelled=None):
    if request.mimetype != "multipart/form-data":
        return scan_events(request.get_json(silent=True), cancelled=cancelled), None

    request.max_content_length = UPLOAD_LIMIT + 32 * 1024
    file = request.files.get("notice_file")
    if not file:
        raise ValueError("اختار ملف الإعلان الأول.")
    try:
        data = json.loads(request.form.get("settings", ""))
    except (ValueError, RecursionError):
        raise ValueError("بيانات طلب الفحص مش صالحة.") from None
    upload = read_notice_upload(file)
    return scan_events(data, cancelled=cancelled, upload=upload), upload


@app.errorhandler(RequestEntityTooLarge)
def request_too_large(_error):
    return {"error": "حجم الطلب أكبر من الحد المسموح."}, 413


@app.post("/api/scan")
@require_api_token
def start_scan():
    try:
        events, _ = read_scan_request()
    except ValueError as error:
        return {"error": str(error)}, 400
    return Response(stream_scan(events), content_type="application/x-ndjson; charset=utf-8", headers={
        "Cache-Control": "no-store, no-transform",
        "X-Accel-Buffering": "no",
        "X-Content-Type-Options": "nosniff",
    })


def scan_job_response(payload, status=200):
    response = jsonify(payload)
    response.status_code = status
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/notices")
def list_notices():
    try:
        day = parse_publication_date(request.args.get("publication_date"))
    except ValueError as error:
        return scan_job_response({"error": str(error)}, 400)
    try:
        with requests.Session() as source:
            source.headers["User-Agent"] = "HotInformationOCR/1.0"
            posts, _ = posts_published_on(source, day)
    except ScanError as error:
        return scan_job_response({"error": str(error)}, 502)
    return scan_job_response({"publication_date": day.isoformat(), "notices": archive_notices(posts)})


@app.route("/api/scan-jobs/<job_id>", methods=("GET", "POST", "DELETE"))
def scan_job(job_id):
    if request.method != "GET" and api_token():
        supplied = request.headers.get("X-API-Token", "")
        auth = request.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            supplied = auth[7:].strip()
        if not hmac.compare_digest(supplied, api_token()):
            return scan_job_response({"error": "غير مصرح. مطلوب رمز API صالح."}, 401)
    if not re.fullmatch(r"[0-9a-f]{32}", job_id):
        return scan_job_response({"error": "معرّف الفحص مش صالح."}, 404)
    if request.method == "POST":
        cancelled = Event()
        try:
            events, upload = read_scan_request(cancelled=cancelled)
        except ValueError as error:
            return scan_job_response({"error": str(error)}, 400)
        if not scan_jobs.start(job_id, events, cancelled=cancelled, upload=upload):
            return scan_job_response({"error": "خدمة الفحص مشغولة حاليًا. جرّب بعد شوية."}, 503)
        return scan_job_response({"accepted": True}, 202)

    if request.method == "DELETE":
        if scan_jobs.stop(job_id):
            return scan_job_response({"accepted": True})
        return scan_job_response({"error": "الفحص المطلوب مش متاح للإيقاف."}, 404)

    after = request.args.get("after", "0")
    if not re.fullmatch(r"[0-9]{1,8}", after):
        return scan_job_response({"error": "مؤشر متابعة الفحص مش صالح."}, 400)
    snapshot = scan_jobs.snapshot(job_id, int(after))
    if snapshot is None:
        return scan_job_response({"error": "الفحص السابق مش متاح. ابدأ فحص جديد."}, 404)
    return scan_job_response(snapshot)


@app.post("/api/scan-jobs/<job_id>/retry")
@require_api_token
def retry_job(job_id):
    if not re.fullmatch(r"[0-9a-f]{32}", job_id):
        return scan_job_response({"error": "معرّف الفحص مش صالح."}, 404)
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return scan_job_response({"error": "بيانات المحاولة مش صالحة."}, 400)
    token, after = data.get("retry_token"), data.get("after")
    if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token) or type(after) is not int or after < 0:
        return scan_job_response({"error": "بيانات المحاولة مش صالحة."}, 400)

    def create_events(mode, targets, upload, cancelled):
        return retry_scan(scan_credentials(data, mode), mode, targets, upload, cancelled)

    try:
        status = scan_jobs.retry(job_id, token, after, create_events)
    except ValueError as error:
        return scan_job_response({"error": str(error)}, 400)
    if status == 202:
        return scan_job_response({"accepted": True}, status)
    message = {
        404: "انتهت صلاحية جلسة الفحص السابقة.",
        409: "مفيش أخطاء جاهزة لإعادة الفحص. لو الفحص لسه شغّال استني لحد ما يخلص.",
        503: "خدمة الفحص مشغولة حاليًا. جرّب بعد شوية.",
    }[status]
    return scan_job_response({"error": message}, status)



# --- Multi-source sections (tenders / grants / events / programs / competitions) ---
_store = None


def registry_state():
    """(sources, error). A missing/broken registry is an explicit error
    state surfaced by the API, never a silent empty list."""
    path = app.config.get("SOURCE_REGISTRY") or os.getenv("SOURCE_REGISTRY", "sources.json")
    if not Path(path).exists():
        error = f"source registry not found: {path}"
        app.logger.error("Registry error: %s", error)
        return [], error
    try:
        return load_registry(path), None
    except Exception as error:  # invalid JSON / failed validation
        message = f"source registry invalid: {error}"
        app.logger.error("Registry error: %s", message)
        return [], message


def registry_sources():
    return registry_state()[0]


def sync_registry(store):
    sources, error = registry_state()
    for source in sources:
        store.upsert_source(source)
    return len(sources), error


def opportunities_store():
    global _store
    if _store is None:
        # PostgreSQL runtime via DATABASE_URL (her local Postgres);
        # SQLite only when explicitly configured for dev/test.
        db_target = (app.config.get("DATABASE_URL") or os.getenv("DATABASE_URL")
                     or app.config.get("OPPORTUNITIES_DB") or os.getenv("OPPORTUNITIES_DB"))
        _store = Store(db_target) if db_target else Store()
        sync_registry(_store)  # startup sync; GET endpoints stay read-only
    return _store


def parse_pagination(args):
    """limit clamped to 1..200, offset >= 0; non-numeric -> ValueError.
    (SQLite LIMIT -1 means unlimited, so negatives must never pass.)"""
    try:
        limit = int(args.get("limit", 50))
        offset = int(args.get("offset", 0))
    except (TypeError, ValueError):
        raise ValueError("limit وoffset لازم يكونوا أرقام صحيحة.") from None
    return max(1, min(limit, 200)), max(0, offset)


def _category_or_404(category):
    return category if category in CATEGORIES else None


@app.get("/dashboard")
def dashboard_page():
    guard = _page_guard("opportunities:read")
    if guard: return guard
    return render_template("workflow.html", category="tenders",
                           schema=CATEGORIES["tenders"], categories=CATEGORIES)


@app.get("/sections/<category>")
def section_page(category):
    guard = _page_guard("opportunities:read")
    if guard: return guard
    if not _category_or_404(category):
        return {"error": "قسم غير معروف."}, 404
    return render_template("workflow.html", category=category,
                           schema=CATEGORIES[category], categories=CATEGORIES)


@app.get("/sections/<category>/search")
def section_search_page(category):
    if not _category_or_404(category):
        return {"error": "قسم غير معروف."}, 404
    return render_template("sections.html", category=category,
                           schema=CATEGORIES[category], categories=CATEGORIES)


@app.get("/api/sections/<category>/opportunities")
def section_opportunities(category):
    if not _category_or_404(category):
        return {"error": "قسم غير معروف."}, 404
    args = request.args
    try:
        limit, offset = parse_pagination(args)
    except ValueError as error:
        return {"error": str(error)}, 400
    results = opportunities_store().search(
        args.get("q", ""), category=category, sector=args.get("sector"),
        organization_type=args.get("organization_type"), country=args.get("country"),
        city=args.get("city"), deadline_from=args.get("deadline_from"),
        deadline_to=args.get("deadline_to"), limit=limit, offset=offset,
    )
    return jsonify({"category": category, "columns": CATEGORIES[category]["columns"],
                    "results": results})


@app.get("/api/sources")
def sources_health():
    # Read-only: registry sync happens at startup or via POST /api/sources/sync.
    store = opportunities_store()
    _, registry_error = registry_state()
    return jsonify({"sources": store.list_sources(request.args.get("category")),
                    "counts": store.counts(), "registry_error": registry_error})


@app.post("/api/sources/sync")
@require_api_token
def sources_sync():
    count, registry_error = sync_registry(opportunities_store())
    if registry_error:
        return {"error": registry_error, "synced": 0}, 503
    return jsonify({"synced": count, "registry_error": None})


_source_scan_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="source-scan")
_source_scan_jobs = {}
_source_scan_inflight = set()
_source_scan_lock = threading.Lock()


def _run_source_job(job_id, source, provider, api_key):
    # api_key lives only in this closure; never stored in the job record.
    try:
        stats = run_source(source, opportunities_store(), provider=provider, api_key=api_key)
        update = {"status": "done", "stats": stats, "error": None}
    except Exception as error:
        app.logger.error("Source scan failed (%s)", type(error).__name__)
        update = {"status": "error", "stats": None, "error": str(error)}
    with _source_scan_lock:
        _source_scan_jobs[job_id].update(update)
        _source_scan_inflight.discard((source.category, source.id))


@app.post("/api/sources/<category>/<source_id>/scan")
@require_api_token
def scan_source(category, source_id):
    """Queue a source scan in the background: 202 + job_id, poll the job.
    A second scan of the same source while one is in flight gets 409."""
    if not _category_or_404(category):
        return {"error": "قسم غير معروف."}, 404
    sources, registry_error = registry_state()
    if registry_error:
        return {"error": registry_error}, 503
    source = next((s for s in sources
                   if s.category == category and s.id == source_id), None)
    if source is None:
        return {"error": "المصدر مش موجود في سجل المصادر."}, 404
    data = request.get_json(silent=True) or {}
    provider = data.get("provider")
    api_key = data.get("api_key")  # request-scoped only; never stored or logged
    if provider and provider not in PROVIDERS:
        return {"error": "مزوّد OCR غير معروف."}, 400
    with _source_scan_lock:
        if (category, source_id) in _source_scan_inflight:
            return {"error": "فحص المصدر ده شغال بالفعل."}, 409
        job_id = uuid.uuid4().hex
        _source_scan_inflight.add((category, source_id))
        _source_scan_jobs[job_id] = {
            "job_id": job_id, "category": category, "source_id": source_id,
            "status": "queued", "stats": None, "error": None}
    _source_scan_pool.submit(_run_source_job, job_id, source, provider, api_key)
    return jsonify({"job_id": job_id, "status": "queued",
                    "poll": f"/api/source-scan-jobs/{job_id}"}), 202


@app.get("/api/source-scan-jobs/<job_id>")
def source_scan_job(job_id):
    with _source_scan_lock:
        job = _source_scan_jobs.get(job_id)
        snapshot = dict(job) if job else None
    if snapshot is None:
        return {"error": "مهمة الفحص مش موجودة."}, 404
    return jsonify(snapshot)


@app.get("/api/review")
def review_queue():
    """Audit-only view of auto-held records. No manual review is required;
    export proceeds with zero human decisions."""
    return jsonify({"audit_only": True, "manual_review_required": False,
                    "results": opportunities_store().review_queue(request.args.get("category"))})


@app.post("/api/review/<int:opp_id>")
@require_api_token
def review_decision(opp_id):
    data = request.get_json(silent=True) or {}
    try:
        opportunities_store().set_status(opp_id, data.get("status", ""))
    except ValueError as error:
        return {"error": str(error)}, 400
    return jsonify({"ok": True})


@app.get("/api/sections/<category>/export.json")
@require_api_token
def section_export_json(category):
    if not _category_or_404(category):
        return {"error": "قسم غير معروف."}, 404
    return Response(export_json(opportunities_store(), category), headers={
        "Content-Type": "application/json; charset=utf-8",
        "Content-Disposition": f'attachment; filename="opportunities-{category}.json"',
        "Cache-Control": "no-store",
    })


@app.get("/api/sections/<category>/export.xlsx")
@require_api_token
def section_export_excel(category):
    if not _category_or_404(category):
        return {"error": "قسم غير معروف."}, 404
    return send_file(io.BytesIO(export_excel(opportunities_store(), category)),
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                     as_attachment=True, download_name=f"opportunities-{category}.xlsx")


@app.post("/api/sections/<category>/export-batch")
@require_api_token
def section_export_batch(category):
    """Incremental append-only export batch (Excel by default)."""
    if not _category_or_404(category):
        return {"error": "قسم غير معروف."}, 404
    data = request.get_json(silent=True) or {}
    fmt = data.get("format", "xlsx")
    if fmt not in {"xlsx", "json"}:
        return {"error": "صيغة تصدير غير معروفة."}, 400
    batch = export_batch(opportunities_store(), category, fmt=fmt,
                         override=bool(data.get("override", False)))
    response = send_file(
        io.BytesIO(batch["content"]),
        mimetype=("application/json" if fmt == "json" else
                  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
        as_attachment=True,
        download_name=f"opportunities-{category}-{batch['batch_id']}.{fmt}")
    response.headers["X-Export-Batch"] = batch["batch_id"]
    response.headers["X-Export-Count"] = str(batch["record_count"])
    response.headers["X-Export-Checksum"] = batch["checksum"]
    if batch["warning"]:
        response.headers["X-Export-Warning"] = "override-reexport"
    return response


@app.get("/api/export-ledger")
def export_ledger():
    return jsonify({"batches": opportunities_store().export_ledger(request.args.get("category"))})


@app.get("/api/manual-alerts")
def manual_alerts():
    return jsonify({"alerts": opportunities_store().manual_alerts()})


@app.post("/api/manual-alerts/<int:alert_id>/resolve")
@require_api_token
def resolve_manual_alert(alert_id):
    opportunities_store().resolve_alert(alert_id)
    return jsonify({"ok": True})


# -- multi-user auth / RBAC ------------------------------------------------
def _infra_conn():
    conn = opportunities_store().connection
    infra.ensure_infra_schema(conn)
    infra.seed_rbac(conn)
    return conn


def _current_user():
    user_id = session.get("user_id")
    if not user_id:
        return None
    conn = _infra_conn()
    user = infra.get_user(conn, user_id)
    if user:
        user = dict(user)
        user["roles"] = infra.user_roles(conn, user_id)
        user["permissions"] = sorted(infra.user_permissions(conn, user_id))
    return user


def _page_guard(permission=None):
    """Redirect to /login when users exist and nobody is signed in."""
    conn = _infra_conn()
    if not infra.needs_bootstrap(conn) and _current_user() is None:
        return redirect("/login?next=" + request.path)
    if permission and not infra.needs_bootstrap(conn):
        user = _current_user()
        if user and not infra.has_permission(conn, user["id"], permission):
            return {"error": "صلاحياتك لا تسمح بهذه الصفحة."}, 403
    return None


def require_permission(permission):
    """RBAC guard. Active once at least one user exists (or
    THE_SYSTEM_REQUIRE_AUTH=1); before bootstrap, local single-user mode
    stays usable with a clear warning in /api/auth/me."""
    def decorator(view):
        @functools.wraps(view)
        def wrapped(*args, **kwargs):
            conn = _infra_conn()
            users_exist = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0
            if users_exist or os.getenv("THE_SYSTEM_REQUIRE_AUTH") == "1":
                user = _current_user()
                if user is None:
                    return {"error": "سجّل الدخول أولًا."}, 401
                if not infra.has_permission(conn, user["id"], permission):
                    return {"error": "صلاحياتك لا تسمح بهذا الإجراء."}, 403
            return view(*args, **kwargs)
        return wrapped
    return decorator


@app.post("/api/auth/bootstrap")
def auth_bootstrap():
    """Create the first admin (only while no users exist)."""
    request.max_content_length = 64 * 1024
    data = request.get_json(silent=True) or {}
    conn = _infra_conn()
    if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
        return {"error": "تم إنشاء المستخدمين بالفعل."}, 409
    try:
        user = infra.bootstrap_admin(conn, data.get("username", ""),
                                     data.get("password", ""))
    except Exception as error:
        return {"error": str(error)}, 400
    session["user_id"] = user["id"]
    return jsonify({"user": user}), 201


@app.post("/api/auth/login")
def auth_login():
    request.max_content_length = 64 * 1024
    data = request.get_json(silent=True) or {}
    user = infra.authenticate(_infra_conn(), data.get("username", ""),
                              data.get("password", ""),
                              ip_address=request.remote_addr or "")
    if user is None:
        return {"error": "اسم المستخدم أو كلمة المرور غير صحيحة."}, 401
    session["user_id"] = user["id"]
    return jsonify({"user": user})


@app.post("/api/auth/logout")
def auth_logout():
    session.pop("user_id", None)
    return jsonify({"ok": True})


@app.get("/api/auth/me")
def auth_me():
    conn = _infra_conn()
    users_exist = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0
    user = _current_user()
    return jsonify({"user": user, "auth_required": users_exist,
                    "warning": None if users_exist else
                    "وضع مستخدم واحد محلي: أنشئ حساب مدير لتفعيل الصلاحيات."})


@app.get("/api/audit")
@require_permission("audit:read")
def audit_log():
    return jsonify({"entries": infra.list_audit(_infra_conn(), limit=100)})


# -- unified per-section workflow (website | single | upload) -------------
_workflow_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="workflow")


def _provider_payload(data, prefix=""):
    provider = data.get(f"{prefix}provider") or ""
    api_key = data.get(f"{prefix}api_key") or ""
    if not provider and not api_key:
        return None
    if provider not in PROVIDERS:
        raise ValueError("مزوّد الذكاء الاصطناعي غير معروف.")
    return {"provider": provider, "model": data.get(f"{prefix}model") or "",
            "api_key": api_key}


@app.get("/api/workflow/dashboard")
def workflow_dashboard():
    sources, registry_error = registry_state()
    data = workflow_engine.dashboard(opportunities_store(), sources)
    data["registry_error"] = registry_error
    return jsonify(data)


@app.get("/api/workflow/jobs")
def workflow_jobs():
    return jsonify({"jobs": workflow_engine.list_jobs(
        opportunities_store(), request.args.get("category"))})


@app.post("/api/workflow/<category>/jobs")
@require_api_token
@require_permission("scans:run")
def workflow_create_job(category):
    if not _category_or_404(category):
        return {"error": "قسم غير معروف."}, 404
    store = opportunities_store()
    sources, _ = registry_state()
    if request.mimetype == "multipart/form-data":
        request.max_content_length = 64 * 1024 * 1024
        data = request.form
        mode = data.get("mode", "upload")
        files = [(f.filename, f.read(), f.mimetype or "")
                 for f in request.files.getlist("files") if f.filename]
        if mode == "upload" and not files:
            return {"error": "اختار ملفًا واحدًا على الأقل للرفع."}, 400
        url = data.get("url", "")
    else:
        request.max_content_length = 1024 * 1024
        data = request.get_json(silent=True) or {}
        mode, url, files = data.get("mode", ""), data.get("url", ""), None
    if mode not in workflow_engine.MODES:
        return {"error": "اختار طريقة إدخال: موقع، رابط إعلان، أو رفع ملفات."}, 400
    if mode in {"website", "single"} and not url:
        return {"error": "أدخل الرابط أولًا."}, 400
    try:
        primary = _provider_payload(data)
        fallback = _provider_payload(data, "fallback_")
    except ValueError as error:
        return {"error": str(error)}, 400
    job_id = workflow_engine.create_job(
        store, category, mode, url or ", ".join(f[0] for f in files or []),
        provider=(primary or {}).get("provider", ""),
        model=(primary or {}).get("model", ""), user=_current_user())
    # Keys live only in this closure; never persisted or logged.
    _workflow_pool.submit(workflow_engine.run_job, store, job_id, url=url,
                          files=files, primary=primary, fallback=fallback,
                          registry_sources=sources, user=_current_user())
    return jsonify({"job_id": job_id, "status": "queued",
                    "poll": f"/api/workflow/jobs/{job_id}"}), 202


@app.get("/api/workflow/jobs/<job_id>")
def workflow_job(job_id):
    job = workflow_engine.job_snapshot(opportunities_store(), job_id)
    if job is None:
        return {"error": "مهمة الفحص مش موجودة."}, 404
    return jsonify(job)


@app.post("/api/workflow/jobs/<job_id>/retry-failed")
@require_api_token
@require_permission("scans:run")
def workflow_retry(job_id):
    store = opportunities_store()
    if workflow_engine.job_snapshot(store, job_id, with_items=False) is None:
        return {"error": "مهمة الفحص مش موجودة."}, 404
    request.max_content_length = 1024 * 1024
    data = request.get_json(silent=True) or {}
    try:
        primary = _provider_payload(data)
        fallback = _provider_payload(data, "fallback_")
    except ValueError as error:
        return {"error": str(error)}, 400
    _workflow_pool.submit(workflow_engine.retry_failed, store, job_id,
                          primary=primary, fallback=fallback)
    return jsonify({"job_id": job_id, "status": "running"}), 202


@app.get("/api/workflow/jobs/<job_id>/export.xlsx")
@require_api_token
@require_permission("exports:create")
def workflow_export(job_id):
    store = opportunities_store()
    job = workflow_engine.job_snapshot(store, job_id, with_items=False)
    if job is None:
        return {"error": "مهمة الفحص مش موجودة."}, 404
    content, count = workflow_engine.job_excel(store, job_id)
    response = send_file(
        io.BytesIO(content),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=f"opportunities-{job['category']}-{job_id}.xlsx")
    response.headers["X-Export-Count"] = str(count)
    return response


@app.get("/api/workflow/jobs/<job_id>/review.xlsx")
@require_api_token
@require_permission("exports:create")
def workflow_review(job_id):
    store = opportunities_store()
    if workflow_engine.job_snapshot(store, job_id, with_items=False) is None:
        return {"error": "مهمة الفحص مش موجودة."}, 404
    return send_file(
        io.BytesIO(workflow_engine.review_report_excel(store, job_id)),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True, download_name=f"review-{job_id}.xlsx")



# -- login UI / admin users / usage dashboard / quality -------------------
@app.get("/login")
def login_page():
    conn = _infra_conn()
    return render_template("login.html", error=request.args.get("error", ""),
                           bootstrap_needed=infra.needs_bootstrap(conn),
                           next=request.args.get("next", "/dashboard"))


@app.post("/login")
def login_submit():
    data = request.form
    user = infra.authenticate(_infra_conn(), data.get("username", ""),
                              data.get("password", ""),
                              ip_address=request.remote_addr or "")
    if user is None:
        return render_template("login.html", error="اسم المستخدم أو كلمة المرور غير صحيحة.",
                               bootstrap_needed=False, next="/dashboard"), 401
    conn = _infra_conn()
    user = dict(user); user["roles"] = infra.user_roles(conn, user["id"])
    infra.login_user_session(user)
    nxt = data.get("next") or "/dashboard"
    return redirect(nxt if nxt.startswith("/") else "/dashboard")


@app.post("/logout")
def logout_submit():
    infra.logout_user_session()
    return redirect("/login")


@app.get("/admin/users")
def admin_users_page():
    guard = _page_guard("users:manage")
    if guard: return guard
    return render_template("admin_users.html")


@app.get("/api/admin/users")
@require_permission("users:manage")
def admin_users_list():
    conn = _infra_conn()
    users = []
    for user in infra.list_users(conn):
        user = dict(user); user["roles"] = infra.user_roles(conn, user["id"])
        users.append(user)
    return jsonify({"users": users})


@app.post("/api/admin/users")
@require_permission("users:manage")
def admin_users_create():
    data = request.get_json(silent=True) or {}
    conn = _infra_conn()
    try:
        user = infra.create_user(conn, data.get("username", ""), data.get("password", ""),
                                 email=data.get("email"), display_name=data.get("display_name", ""))
        for role in data.get("roles") or ["viewer"]:
            infra.assign_role(conn, user["id"], role, actor_user_id=(_current_user() or {}).get("id"))
    except Exception as error:
        return {"error": str(error)}, 400
    user = dict(user); user["roles"] = infra.user_roles(conn, user["id"])
    return jsonify({"user": user}), 201


@app.post("/api/admin/users/<int:user_id>/activate")
@require_permission("users:manage")
def admin_users_activate(user_id):
    data = request.get_json(silent=True) or {}
    infra.set_user_active(_infra_conn(), user_id, bool(data.get("active", True)),
                          actor_user_id=(_current_user() or {}).get("id"))
    return jsonify({"ok": True})


@app.post("/api/admin/users/<int:user_id>/roles")
@require_permission("roles:manage")
def admin_users_role(user_id):
    data = request.get_json(silent=True) or {}
    infra.assign_role(_infra_conn(), user_id, data.get("role", "viewer"),
                      actor_user_id=(_current_user() or {}).get("id"))
    return jsonify({"ok": True})


@app.delete("/api/admin/users/<int:user_id>/roles")
@require_permission("roles:manage")
def admin_users_role_revoke(user_id):
    data = request.get_json(silent=True) or {}
    infra.revoke_role(_infra_conn(), user_id, data.get("role", ""),
                      actor_user_id=(_current_user() or {}).get("id"))
    return jsonify({"ok": True})


def _usage_scope():
    user = _current_user()
    admin = bool(user and ("admin" in user.get("roles", [])
                           or "usage:read_all" in user.get("permissions", [])))
    return user, admin


@app.get("/usage")
def usage_page():
    guard = _page_guard("usage:read")
    if guard: return guard
    return render_template("usage.html")


@app.get("/api/usage/overview")
@require_permission("usage:read")
def usage_overview():
    user, admin = _usage_scope()
    return jsonify(usage_mod.overview(opportunities_store().connection, user=user, admin=admin))


@app.get("/api/usage/breakdown")
@require_permission("usage:read")
def usage_breakdown():
    user, admin = _usage_scope()
    try:
        return jsonify({"rows": usage_mod.breakdown(
            opportunities_store().connection, request.args.get("dim", "provider"),
            user=user, admin=admin)})
    except Exception as error:
        return {"error": str(error)}, 400


@app.get("/api/usage/timeseries")
@require_permission("usage:read")
def usage_timeseries():
    user, admin = _usage_scope()
    return jsonify({"rows": usage_mod.timeseries(
        opportunities_store().connection, request.args.get("period", "daily"),
        user=user, admin=admin)})


@app.get("/api/usage/jobs/<job_id>")
@require_permission("usage:read")
def usage_job(job_id):
    user, admin = _usage_scope()
    return jsonify(usage_mod.job_usage(opportunities_store().connection, job_id,
                                       user=user, admin=admin))


@app.route("/api/usage/budgets", methods=["GET", "POST"])
@require_permission("usage:read")
def usage_budgets():
    conn = opportunities_store().connection
    user, admin = _usage_scope()
    if request.method == "POST":
        if not admin and "usage:manage" not in (user or {}).get("permissions", []):
            # Before bootstrap (no users) local mode may set budgets.
            if not infra.needs_bootstrap(_infra_conn()):
                return {"error": "إدارة الميزانيات للمدير فقط."}, 403
        data = request.get_json(silent=True) or {}
        try:
            usage_mod.set_budget(conn, data.get("scope_type", "system"),
                                 data.get("scope_id", ""), period=data.get("period", "monthly"),
                                 limit_cost=data.get("limit_cost"),
                                 limit_tokens=data.get("limit_tokens"),
                                 action=data.get("action", "pause"),
                                 updated_by=(user or {}).get("username", ""))
        except Exception as error:
            return {"error": str(error)}, 400
    return jsonify({"budgets": usage_mod.budget_status(conn, user=user)})


@app.get("/api/usage/export.xlsx")
@require_permission("usage:read")
def usage_export():
    user, admin = _usage_scope()
    content = usage_mod.export_usage_excel(opportunities_store().connection,
                                           user=user, admin=admin)
    return send_file(io.BytesIO(content),
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                     as_attachment=True, download_name="ai-usage-report.xlsx")


@app.get("/api/quality/registry")
@require_permission("sources:read")
def quality_registry():
    sources, error = registry_state()
    health = {f"{r['category']}/{r['source_id']}": r
              for r in opportunities_store().list_sources()}
    entries = [qp.source_registry_entry(s, health.get(f"{s.category}/{s.id}"))
               for s in sources]
    return jsonify({"sources": entries, "stats": qp.registry_stats(sources),
                    "registry_error": error})


@app.get("/api/opportunities/<int:opp_id>/provenance")
@require_permission("opportunities:read")
def opportunity_provenance(opp_id):
    conn = opportunities_store().connection
    return jsonify({"opportunity_id": opp_id,
                    "provenance": qp.get_provenance(conn, opp_id),
                    "source_refs": qp.get_source_refs(conn, opp_id),
                    "field_history": qp.get_field_history(conn, opp_id)})


@app.get("/api/quality/report")
@require_permission("sources:read")
def quality_report_api():
    sources, _ = registry_state()
    return jsonify({"registry": qp.registry_stats(sources),
                    "golden": qp.evaluate_golden()})



if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    host = os.getenv("HOST", "127.0.0.1")
    if host not in {"127.0.0.1", "localhost", "::1"} and not api_token():
        app.logger.warning(
            "SECURITY: HOST=%s exposes scan/export/review endpoints to the "
            "network with NO authentication. Set THE_SYSTEM_API_TOKEN before "
            "binding to a non-loopback address.", host)
    serve(app, host=host, port=int(os.getenv("PORT", "3000")), threads=6)
