# The System — Professional Upgrade Plan

Audit date: 2026-12-17. No rewrite; reuse working core.

## Existing (reuse, do not duplicate)
- Flask app (`app.py`): Hot Information scan jobs + retry, section pages,
  section opportunities/search, source registry scan jobs (202/409),
  review audit API, gated section export json/xlsx/batch, export ledger,
  manual alerts, API-token guard, pagination validation.
- Locked schemas (`schemas.py`): tenders 27, grants 33, events 32,
  programs 34, competitions 38 columns; exact order enforced by tests.
- Extractors (`extractors.py`): polite fetcher (size cap, UA, 429 stop,
  TLS-flag), HTML listing/detail with scored links, WordPress REST, JSON API,
  RSS, PDF text, spreadsheet, DOCX, image OCR routing, `discover()`.
- Pipeline (`pipeline.py`): structure per category, dedup/title+org gate,
  incremental export + ledger, formula-injection escaping, ingest_rows.
- Store (`store.py`): SQLite thread-local + WAL, sources/raw/opportunities/
  export batches+items/org aliases/manual alerts, fingerprint, FTS search.
- Quality + decision (`quality.py`, `decision.py`): strict dates, required
  fields, auto-approve/auto-hold (NO manual review required), provenance.
- OCR/AI (`ocr.py`, `scanner.py`): Gemini/OpenRouter/Vision providers,
  structured extraction, retries, Hot Information scanner (must not break).
- Registry (`sources.json`, `registry.py`): 312 sources, verified tiers,
  per-source adapter/config/auto_policy. Another agent owns tier edits.
- UI: Cairo light RTL; `templates/index.html` (Hot Information),
  `templates/sections.html` (search-only section page), `static/app.js/css`.
- Tests: 100 passing (per parent handoff) under `tests/`, CI workflow.

## Gaps vs requested workflow
1. No unified per-section scan workflow: section page is search/export only;
   no Website URL / Single URL / Upload input modes per section.
2. No generic website crawler: `discover()` works from a registry source
   config; arbitrary site/section URL discovery with category-only
   classification, pagination caps, same-domain/robots, discovered count,
   and honest unsupported/blocked reporting is missing.
3. No persistent scan Jobs table for the new workflow (results/counts/
   per-item status surviving refresh); existing scan jobs are Hot
   Information-specific / in-memory source jobs.
4. UI: no dashboard+sidebar shell, no API key/provider/model panel with
   show/hide + session-only key, no real progress bar for section scans,
   no results summary (total/success/auto-held/failed/duplicates) with
   detail view, review report download, retry-failed.
5. AI management: provider/model choice exists in Hot Information flow;
   needs unified provider+model+fallback selection, plain-language
   quota/auth/rate-limit errors, content-hash cache to avoid re-OCR.
6. One-Excel-per-scan export tied to a job (qualified only) + Review
   report for auto-held; existing export is store-wide incremental batch.

## Plan (priority order)
1. UX shell: dashboard + sidebar, five independent section scan pages,
   API key/provider/model panel (session-only, masked, show/hide),
   input-mode tabs (Website URL | Single URL | Upload), progress bar,
   results summary/table/detail, Download Excel + Review Report.
2. Backend workflow core (shared, category-parameterized):
   `crawl.py` discovery (same-domain BFS, depth/page/item caps, robots,
   category classifier include/exclude, pagination, attachments/PDF/image
   routing, dedup by canonical URL+fingerprint, registry adapter match by
   domain, honest blocked/unsupported), single-URL extraction by content
   type, multi-file upload with per-file status. All feed existing
   `ingest_rows` -> quality/decision -> store (no bypass).
3. Jobs persistence: `scan_jobs` + `scan_items` tables in Store
   (status, counts, progress, per-item outcome/reasons, retry-failed),
   job polling API; partial results preserved.
4. AI providers: unified selection + fallback chain, error taxonomy in
   plain Arabic, content-hash OCR/AI cache table, keys never persisted/
   logged/exported.
5. Export: per-job Excel (exact locked schema, qualified only) + Review
   report (auto-held with reasons); keep incremental ledger export.
6. Tests per workflow (crawl classification/caps/dedup, single URL,
   upload, job persistence/retry, provider fallback/cache, schema-exact
   export, UI smoke) + live verification on a verified source.

## Constraints
- Schemas locked; categories never mixed; uncertain -> auto-held Review,
  never a required manual task for the user.
- Do not break Hot Information scanner; preserve README title/intro and
  source tables; do not edit sources.json tiers (parallel agent).
- No mock data as real; unsupported sites reported honestly.
