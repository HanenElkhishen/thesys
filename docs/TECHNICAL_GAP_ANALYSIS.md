# The System — Technical Gap Analysis

Date: 2026-12-17. Method: code inspection + actually running the system —
full test suite, Flask endpoint smoke, fixture end-to-end for all five
sections, and limited live Website-URL scans of real sources. Documented
features were NOT assumed to work.

## ملخص عربي

النظام الحالي قوي في جوهره (اسكيمات مقفولة، بوابات جودة، قرار تلقائي بلا
مراجعة يدوية، منع تكرار، سجل مصادر موثّق)، لكنه **ليس جاهزًا للإنتاج
متعدد المستخدمين** بعد: الواجهة الموحدة ناقصها ملف JavaScript فلا تعمل
تفاعليًا، الزحف العام لا يستخدم Adapters المصادر الموثّقة فيضيع عائدها
(مثال حي: 47 مناقصة من مياه البحيرة كلها محجوزة لنقص الجهة/الموعد/القطاع،
ومنح وفعاليات موثّقة رجعت Blocked)، وقاعدة البيانات SQLite محلية بلا
مستخدمين ولا صلاحيات ولا مفاتيح مشفرة ولا نسخ احتياطي ولا تخزين ملفات.
البرامج والمسابقات ليس لهما مصدر موثّق واحد حتى الآن. خطة الإصلاح
بالأولوية P0 ثم P1 ثم P2 أسفل الجدول، وتنفّذ بعد هذا التحليل.

## Evidence gathered (actually run)

- Test suite: **105 passed** (100 prior + 5 new workflow tests), 9 subtests.
- Endpoint smoke (Flask test client): `/`, `/dashboard`, `/sections/tenders`,
  `/sections/grants`, `/api/workflow/dashboard`, `/api/workflow/jobs`,
  `/api/sources` → 200; `/static/workflow.js` → **404**; invalid job → 400
  with plain Arabic error.
- Fixture E2E (upload CSV with exact schema columns → extraction → decision
  → dedup → Excel): tenders 1 success/27 cols exact; grants 1/33; events
  **0 success, 1 auto-held** (`confidence 0.755 < 0.8`), Excel headers exact
  32; programs 1/34; competitions 1/38.
- Live Website-URL scans (limited, real sources):
  - Tenders — Beheira Water (verified): 47 discovered, **0 success,
    47 auto-held** (missing Organization/Deadline/Sectors), 73s.
  - Grants — CEPF (verified): **blocked HTTP 403**, 0 records.
  - Events — EgyptInnovate (verified): **blocked, connection failure**.
  - Programs — Flat6Labs Egypt: done, **0 records** (no dated open call;
    consistent with live-browser check). No verified program source exists.
  - Competitions — D-Prize (needs-review): **blocked, connection failure**.
    No verified competition source exists.
- Current DB inspected before any new DB: SQLite `opportunities.db`,
  tables sources=312, opportunities=7, export_batches=12, raw_records=0,
  export_items=0, organization_aliases=0, manual_alerts=0, FTS5 index.
  No users/roles/audit/object/queue tables. No Docker/Postgres in repo.

## Capability classification

| Area | Implemented | Tested | Production Ready | Evidence |
|---|---|---|---|---|
| Architecture | Partial | Partial | No | Shared core exists; two UIs, in-process pools |
| Website Crawling | Partial | Fixture only | No | Live: 47 held / 403 / conn-fail / 0 |
| Source Coverage | Yes (registry) | 98 live-verified | Partial | P1=47; programs/competitions P1=0 |
| Job Persistence | Partial | Fixture | No | workflow tables; orphaned running jobs |
| Database | SQLite only | Yes | No | 312 sources/7 opps; no Postgres/users |
| AI/API Management | Partial | No key to test | No | providers.py untested, no encryption |
| Data Quality | Yes | Yes | Partial | Gates work; events completeness bug |
| Deduplication | Yes | Yes | Partial | Fingerprint+title/org; concurrency untested |
| Error Handling | Partial | Partial | No | Plain errors; slow crawl, no resume |
| UI/UX | Shell only | Smoke 200 | No | workflow.js missing → non-interactive |
| Multi-user/RBAC/Auth | No | No | No | Only optional shared API token |
| Object Storage | No | No | No | Upload blobs in SQLite items only |
| Backups/Restore | No | No | No | No scripts/procedure |
| Job Queue/Workers | In-process | No | No | ThreadPool, lost on restart |

## Findings (problem / location / impact / fix / priority)

### Architecture
1. Two parallel UIs (Hot Information index + workflow shell) with separate
   JS; workflow links point to `/workflow/<cat>` but routes are
   `/sections/<cat>` — `templates/workflow.html:38,70`, `app.py:564`.
   Impact: broken navigation. Fix: one shell, correct links. **P0**
2. Background work is in-process ThreadPools — `app.py:762`,
   `app.py:607`. Impact: jobs die on restart, no multi-worker scale.
   Fix: durable DB queue + worker claim/lease/heartbeat. **P0**
3. `app.py` is 850+ lines mixing UI/API/business logic. Impact: change
   risk. Fix: blueprints/services incrementally. **P2**

### Website Crawling
4. Generic crawler ignores verified registry adapters (WP REST/JSON API/
   selectors): only config dict is reused — `crawl.py:78,94`,
   `workflow.py:201-209`. Impact: verified grants/events sources return
   403/connection errors instead of clean records. Fix: when domain+category
   matches a registry source, delegate to `extractors.discover()`. **P0**
5. Detail enrichment does not extract organization/deadline/sector from
   Arabic detail pages — live Beheira 47/47 auto-held. `crawl.py` detail
   merge, `pipeline.structure_record`. Fix: official-source org fallback,
   deadline regex (AR/EN), sector keyword classification with evidence. **P0**
6. Crawl is slow (73s for one site; sequential detail+attachments).
   Fix: bounded concurrency, lower detail cap, progress. **P1**
7. JS-rendered sites unsupported (Flat6Labs 0 records, honestly reported).
   Fix: optional headless-browser adapter later; keep honest blocked. **P2**

### Source Coverage
8. Programs & competitions have **zero verified sources** (P1=0/0);
   competitions registry has only 5 entries, 2 enabled. Impact: sections
   cannot be claimed ready. Fix: new source discovery + verification;
   fixture E2E meanwhile, honest labeling. **P1**
9. 46 needs-review + 7 blocked sources; OCR unverified (no API key).
   Impact: auto-held volume. Fix: OCR live test with key via UI. **P1**

### Job Persistence
10. Workflow jobs/items persist (`workflow.py:31`) but `running` jobs are
    orphaned forever after restart; no lease/heartbeat/resume. Fix: queue
    claim + stale-job recovery + idempotent items. **P0**
11. Upload retry blobs stored in SQLite (`workflow.py` retry_blob).
    Impact: DB bloat, no object storage. Fix: object storage + metadata. **P1**

### Database / Multi-user Infrastructure
12. SQLite single-file central DB — `store.py:97,112`, `app.py:537`.
    Impact: not multi-user production; write contention. Fix: PostgreSQL
    central, SQLite dev/test fallback with warning, migration preserving
    sources/opportunities/exports/raw/aliases/alerts + FTS rebuild. **P0**
13. No users/roles/RBAC/audit (created_by/updated_by) anywhere.
    Fix: users, roles, permissions, audit_log tables + login sessions +
    password hashing (admin/operator/viewer). **P0**
14. Opportunities vs scan jobs separation exists in workflow tables but
    no created_by, no unique title+org constraint in DB (app-level only).
    Fix: unique fingerprint (exists) + title_org_key unique per category
    where org present, transactions. **P0**
15. No object storage for images/PDF/documents. Fix: S3-compatible
    interface + local adapter + metadata table + access-controlled
    download; MinIO in compose. **P1**
16. API keys: session-only in UI design, but no encrypted-at-rest store
    for per-user/company keys. Fix: Fernet envelope encryption, master
    key from env, RBAC-gated, never logged/exported. **P0**
17. No backups/restore. Fix: pg_dump/SQLite backup scripts + restore
    procedure + tested restore to scratch with counts/checksums. **P1**
18. No docker-compose/Dockerfile/migrations. Fix: compose
    (app+worker+Postgres+MinIO), SQL migrations. **P1**

### AI/API Management
19. `providers.py` (fallback/cache/error taxonomy) has **no tests**
    (tests/test_providers.py missing) and strict model whitelist may
    reject valid user models — `providers.py:66,120,301`. Fix: tests,
    allow custom model strings. **P1**
20. OCR/AI structured extraction per category is tender-shaped
    (`ocr.py` opportunities schema); other categories rely on text.
    Fix: category-parameterized AI structuring. **P1**

### Data Quality
21. Events completeness bug: key-fields use `Description` but events
    schema has `Description(required)` — fixture event held at 0.755.
    `quality.py` quality_gate key_fields. Fix: per-category key fields. **P0**
22. Required-field bar auto-holds most real tender listings (deadline/
    sector/category rarely on listing). Correct per policy, but yield
    depends on detail/AI enrichment (finding 5). **P1**

### Deduplication
23. Fingerprint + title/org gate tested single-threaded; parallel
    duplicate inserts untested. Fix: DB unique constraints + concurrency
    test. **P0** (with 14)

### Error Handling
24. Blocked sites reported honestly (403/login/CAPTCHA) — good; but
    connection failures retry slowly and crawl has no per-item timeout
    budget. Fix: caps + plain messages (partially done). **P1**
25. Provider errors (quota/auth/rate-limit) untested live (no key).
    Fix: taxonomy tests + live test when key provided. **P1**

### UI/UX
26. `static/workflow.js` missing → workflow page is a non-interactive
    shell; dashboard stats are placeholders; no sessionStorage key
    handling, polling, results, downloads. `templates/workflow.html:18`.
    Fix: implement JS against the API contract. **P0**
27. No login UI / user management. Fix with RBAC (13). **P0**

## Fix order
P0: workflow.js + links; registry-adapter delegation; detail enrichment
(org/deadline/sector); events completeness; Postgres schema+migration+
SQLite fallback warning; users/RBAC/auth/audit; encrypted keys; durable
queue+worker+resume; unique constraints+concurrency tests.
P1: object storage; backups/restore tested; compose+migrations; provider
tests/custom models; crawl speed; programs/competitions source work.
P2: app.py split; headless-browser adapter.

## Honest readiness statement
Not production-ready as a multi-user system today. Core pipeline, schemas,
quality/decision and dedup are implemented and tested; crawling yield,
UI interactivity, and all multi-user infrastructure require the P0 fixes
above, then per-section E2E re-verification with real sources.


## Addendum — fixes implemented after this analysis (2026-12-17)

- UI: `static/workflow.js` implemented, section links fixed to
  `/sections/<cat>`; dashboard/sidebar/tabs/progress/results/downloads wired.
- Crawling: verified registry adapters delegated via `discover()`;
  verified html_listing sources keep their records; evidence-based
  enrichment (official org, stated deadline, sector keywords).
  Live retest: FinTech Egypt events discovered **177** records (was 0),
  all auto-held for missing Start Date/Location — discovery fixed,
  detail enrichment still insufficient, crawl slow (108s at detail cap 60;
  workflow now caps items=100/detail=25). Opportunity Desk WP API was
  unreachable from this network (honest blocked).
- Quality: events completeness key-field bug fixed; fixture E2E now
  **5/5 sections success with exact schema headers 27/33/32/34/38**.
- Multi-user infra: `infra.py` (users/RBAC admin-operator-viewer, password
  hashing, audit, Fernet-encrypted API keys, object storage local+S3
  interface, durable queue claim/lease/heartbeat/stale recovery, unique
  fingerprint + title/org constraints), auth routes + RBAC guards in
  `app.py`, Postgres DDL `migrations/postgres/001_init.sql`, SQLite→Postgres
  migration, backup/restore scripts, docker-compose (optional),
  `.env.example`, `scripts/db_check.py` (Arabic errors, --init idempotent).
- **Real PostgreSQL verified** on an ephemeral Postgres 16.2 here:
  db_check + --init twice (19 tables), migration of current SQLite with
  `ok: true, data_loss: []` (sources 312, opportunities 7,
  export_batches 12 preserved). Target on the user's device:
  `DATABASE_URL` in `.env`, default localhost:5432 db `thesys`
  (README Arabic section). No password requested or committed.
- Providers: fallback/cache/error taxonomy tested; custom models allowed.
- Full suite after fixes: see final report. Still NOT production-ready:
  programs/competitions have no verified source, OCR untested without a
  key, event/tender detail enrichment yield low, app pipeline store is
  still SQLite at runtime (Postgres schema/migration/queue/auth ready;
  runtime Store port to Postgres is the remaining P0), no login UI yet.
