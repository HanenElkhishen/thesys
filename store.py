"""SQLite store: provenance, deduplication, search, review queue.

Raw records are kept exactly as extracted (with hash + source) beside the
structured schema row, so no source data is altered or lost. Opportunities
are deduplicated by fingerprint; an official-source copy replaces an
aggregator copy of the same opportunity, and amendments are stored linked
to their original instead of as duplicates.
"""
import hashlib
import json
import re
import sqlite3
import threading
import uuid
import unicodedata
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from schemas import category_schema, validate_row

_TRACKING_PARAMS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "fbclid", "gclid"}
_ARABIC_MARKS = re.compile(r"[\u064b-\u0652\u0640]")
# Amendment detection requires tender/practice context; a single generic
# word ("Home extension works") is never an amendment.
_AMENDMENT_MARKERS = (
    "تأجيل", "استدراك", "تصويب", "تعديل موعد", "مد موعد", "إعادة طرح", "اعادة طرح",
    "postponement", "corrigendum", "amendment", "addendum", "reissue", "re-issue",
    "deadline extension", "extension of deadline", "tender extension",
)
_TENDER_CONTEXT = ("مناقصة", "مناقصه", "ممارسة", "ممارسه", "tender", "practice",
                   "فتح المظاريف", "bid opening", "submission deadline")


def canonical_url(url):
    if not url:
        return ""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return url.strip()
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return url.strip()
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query) if k.lower() not in _TRACKING_PARAMS])
    return urlunsplit((parts.scheme.lower(), parts.hostname.lower(),
                       parts.path.rstrip("/") or "/", query, ""))


def normalize_title(title):
    text = unicodedata.normalize("NFKC", title or "")
    text = _ARABIC_MARKS.sub("", text)
    text = text.translate(str.maketrans({
        "إ": "ا", "أ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي",
        "٠": "0", "١": "1", "٢": "2", "٣": "3", "٤": "4",
        "٥": "5", "٦": "6", "٧": "7", "٨": "8", "٩": "9",
    }))
    text = re.sub(r"[^\w\s]", " ", text.lower())
    return " ".join(text.split())


def is_amendment(title, text=""):
    haystack = f"{title} {text}".lower()
    if not any(marker in haystack for marker in _AMENDMENT_MARKERS):
        return False
    return any(context in haystack for context in _TENDER_CONTEXT)


def fingerprint(category, row, *, reference=""):
    """Identity = URL + normalized title + organization + deadline/date
    (+ reference when present). URL alone never identifies a record:
    different opportunities on one page/file (Excel/CSV rows sharing a
    file URL) must not collide. Reference alone never identifies either:
    tender no.1/2026 vs no.1/2027 differ by deadline year, and an empty
    organization does not merge distinct references."""
    schema = category_schema(category)
    org = normalize_title(row.get(schema["organization"], "") or row.get("Organization (Arabic)", ""))
    title = normalize_title(row.get(schema["title"], "") or row.get("Title (Arabic)", ""))
    deadline = str(row.get(schema["deadline"], "") or "")
    url = canonical_url(row.get(schema["official_link"], ""))
    basis = "|".join((category, url, title, org, deadline,
                      normalize_title(reference) if reference else ""))
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()


def _now():
    return datetime.now(timezone.utc).isoformat()


class Store:
    """Thread-safe store: one SQLite connection per thread.

    File databases use WAL + busy_timeout so concurrent waitress threads
    can read while one writes. ``:memory:`` uses a uniquely named shared
    in-memory database so every thread sees the same data through its own
    connection. No connection is ever shared across threads.
    """

    def __init__(self, path="opportunities.db"):
        self._path = str(path)
        self._local = threading.local()
        self._memory_uri = None
        self._anchor = None
        if self._path == ":memory:":
            self._memory_uri = f"file:the-system-{uuid.uuid4().hex}?mode=memory&cache=shared"
            # Anchor keeps the shared in-memory DB alive for the Store's life.
            self._anchor = self._connect()
        self._migrate()

    def _connect(self):
        if self._memory_uri:
            conn = sqlite3.connect(self._memory_uri, uri=True, timeout=30)
        else:
            conn = sqlite3.connect(self._path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        if not self._memory_uri:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    @property
    def connection(self):
        conn = getattr(self._local, "connection", None)
        if conn is None:
            conn = self._connect()
            self._local.connection = conn
        return conn

    def close(self):
        conn = getattr(self._local, "connection", None)
        if conn is not None:
            conn.close()
            self._local.connection = None

    def _migrate(self):
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS sources (
                category TEXT, source_id TEXT, name TEXT, url TEXT, adapter TEXT,
                access TEXT, publisher_type TEXT, priority INTEGER, enabled INTEGER,
                last_scan_at TEXT, last_status TEXT, last_error TEXT, last_count INTEGER,
                PRIMARY KEY (category, source_id)
            );
            CREATE TABLE IF NOT EXISTS raw_records (
                id INTEGER PRIMARY KEY, category TEXT, source_id TEXT, url TEXT,
                content_hash TEXT, raw_json TEXT, fetched_at TEXT,
                UNIQUE (category, source_id, content_hash)
            );
            CREATE TABLE IF NOT EXISTS opportunities (
                id INTEGER PRIMARY KEY, category TEXT, fingerprint TEXT UNIQUE,
                canonical_url TEXT, reference TEXT, organization TEXT, deadline TEXT,
                title TEXT, sector TEXT, organization_type TEXT, country TEXT, city TEXT,
                source_id TEXT, publisher_type TEXT, row_json TEXT, raw_id INTEGER,
                amendment_of INTEGER, status TEXT DEFAULT 'ready',
                created_at TEXT, updated_at TEXT
            );
            CREATE VIRTUAL TABLE IF NOT EXISTS opportunities_fts USING fts5(
                title, description, organization, category
            );
        """)
        # Append-only export / lifecycle / provenance columns (idempotent).
        existing = {r[1] for r in self.connection.execute("PRAGMA table_info(opportunities)")}
        for column, decl in {
            "exported_at": "TEXT", "export_batch_id": "TEXT",
            "lifecycle": "TEXT DEFAULT 'new'", "source_url": "TEXT",
            "extracted_at": "TEXT", "adapter": "TEXT", "model_version": "TEXT",
            "raw_hash": "TEXT", "quality_issues": "TEXT DEFAULT ''",
            "decision_json": "TEXT DEFAULT '{}'",
        }.items():
            if column not in existing:
                self.connection.execute(f"ALTER TABLE opportunities ADD COLUMN {column} {decl}")
        source_cols = {r[1] for r in self.connection.execute("PRAGMA table_info(sources)")}
        for column, decl in {
            "success_count": "INTEGER DEFAULT 0", "failure_count": "INTEGER DEFAULT 0",
            "last_success_at": "TEXT", "previous_volume": "INTEGER",
            "volume_anomaly": "INTEGER DEFAULT 0",
        }.items():
            if column not in source_cols:
                self.connection.execute(f"ALTER TABLE sources ADD COLUMN {column} {decl}")
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS export_batches (
                batch_id TEXT PRIMARY KEY, category TEXT, format TEXT, created_at TEXT,
                record_count INTEGER, checksum TEXT, override INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS export_items (
                batch_id TEXT, opportunity_id INTEGER, PRIMARY KEY (batch_id, opportunity_id)
            );
            CREATE TABLE IF NOT EXISTS organization_aliases (
                normalized_alias TEXT PRIMARY KEY, canonical_name TEXT
            );
            CREATE TABLE IF NOT EXISTS manual_alerts (
                id INTEGER PRIMARY KEY, opportunity_id INTEGER, category TEXT,
                changes_json TEXT, evidence TEXT, created_at TEXT, resolved INTEGER DEFAULT 0
            );
        """)
        self.connection.commit()

    # -- sources / health -------------------------------------------------
    def upsert_source(self, source, *, status=None, error="", count=None):
        previous = self.connection.execute(
            "SELECT last_count FROM sources WHERE category=? AND source_id=?",
            (source.category, source.id)).fetchone()
        anomaly = 0
        if status == "ok" and count is not None and previous and previous["last_count"]:
            # Volume collapsed vs last successful scan: flag, don't hide it.
            anomaly = int(count < previous["last_count"] * 0.5)
        self.connection.execute(
            """INSERT INTO sources (category, source_id, name, url, adapter, access,
                 publisher_type, priority, enabled, last_scan_at, last_status, last_error, last_count)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(category, source_id) DO UPDATE SET
                 name=excluded.name, url=excluded.url, adapter=excluded.adapter,
                 access=excluded.access, publisher_type=excluded.publisher_type,
                 priority=excluded.priority, enabled=excluded.enabled,
                 last_scan_at=COALESCE(excluded.last_scan_at, sources.last_scan_at),
                 last_status=COALESCE(excluded.last_status, sources.last_status),
                 last_error=excluded.last_error,
                 last_count=COALESCE(excluded.last_count, sources.last_count)""",
            (source.category, source.id, source.name, source.url, source.adapter,
             source.access, source.publisher_type, source.priority, int(source.enabled),
             _now() if status else None, status, error, count),
        )
        if status == "ok":
            self.connection.execute(
                """UPDATE sources SET success_count=COALESCE(success_count,0)+1,
                     last_success_at=?, previous_volume=?, volume_anomaly=?
                   WHERE category=? AND source_id=?""",
                (_now(), previous["last_count"] if previous else None, anomaly,
                 source.category, source.id))
        elif status == "error":
            self.connection.execute(
                "UPDATE sources SET failure_count=COALESCE(failure_count,0)+1"
                " WHERE category=? AND source_id=?", (source.category, source.id))
        self.connection.commit()

    def list_sources(self, category=None):
        query = "SELECT * FROM sources"
        params = []
        if category:
            query += " WHERE category=?"
            params.append(category)
        query += " ORDER BY category, priority, name"
        return [dict(row) for row in self.connection.execute(query, params)]

    # -- raw provenance ---------------------------------------------------
    def add_raw(self, category, source_id, record):
        payload = json.dumps(record.to_jsonable(), ensure_ascii=False, sort_keys=True)
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        cursor = self.connection.execute(
            "INSERT OR IGNORE INTO raw_records (category, source_id, url, content_hash, raw_json, fetched_at)"
            " VALUES (?,?,?,?,?,?)",
            (category, source_id, record.url, digest, payload, _now()),
        )
        self.connection.commit()
        if cursor.lastrowid:
            return cursor.lastrowid
        row = self.connection.execute(
            "SELECT id FROM raw_records WHERE category=? AND source_id=? AND content_hash=?",
            (category, source_id, digest)).fetchone()
        return row["id"] if row else None

    # -- opportunities / dedup -------------------------------------------
    def upsert_opportunity(self, category, row, *, source, raw_id=None, reference="",
                           amendment=False, status="ready", provenance=None):
        """Insert or deduplicate. Returns (id, action) where action is
        'inserted', 'duplicate', 'replaced_aggregator' or 'amendment'."""
        row = validate_row(category, row)
        schema = category_schema(category)
        print_ = fingerprint(category, row, reference=reference)
        if amendment:
            original = self.connection.execute(
                "SELECT * FROM opportunities WHERE fingerprint=?", (print_,)).fetchone()
            if original is None:
                # Amendment title/deadline differ from the original, so the
                # strict fingerprint cannot match: fall back to same
                # canonical URL + organization, else strong title overlap.
                schema_ = category_schema(category)
                url_ = canonical_url(row.get(schema_["official_link"], ""))
                org_ = normalize_title(row.get(schema_["organization"], "") or row.get("Organization (Arabic)", ""))
                title_tokens = set(normalize_title(row.get(schema_["title"], "") or row.get("Title (Arabic)", "")).split())
                best, best_score = None, 0.0
                for cand in self.connection.execute(
                        "SELECT * FROM opportunities WHERE category=? AND amendment_of IS NULL", (category,)):
                    if org_ and normalize_title(cand["organization"]) != org_:
                        continue
                    if url_ and cand["canonical_url"] == url_:
                        best, best_score = cand, 1.0
                        break
                    cand_tokens = set(normalize_title(cand["title"]).split())
                    if title_tokens and cand_tokens:
                        score = len(title_tokens & cand_tokens) / max(len(title_tokens), len(cand_tokens))
                        if score > best_score:
                            best, best_score = cand, score
                if best is not None and best_score >= 0.5:
                    original = best
            if original is not None and original["exported_at"]:
                # Append-only main site: never export this as a new record.
                # Emit a manual-update alert with old -> new field changes.
                old_row = json.loads(original["row_json"])
                changes = {c: [old_row.get(c, ""), row.get(c, "")]
                           for c in schema["columns"]
                           if str(old_row.get(c, "")) != str(row.get(c, "")) and row.get(c, "") != ""}
                lifecycle = ("deadline-extended" if schema["deadline"] in changes else "amended")
                self.connection.execute(
                    "INSERT INTO manual_alerts (opportunity_id, category, changes_json, evidence, created_at)"
                    " VALUES (?,?,?,?,?)",
                    (original["id"], category, json.dumps(changes, ensure_ascii=False),
                     row.get(schema["official_link"], ""), _now()))
                self.connection.execute(
                    "UPDATE opportunities SET lifecycle=? WHERE id=?", (lifecycle, original["id"]))
                self.connection.commit()
                return original["id"], "manual_alert"
            if original is not None:
                # Not exported yet: fold the amendment into the pending record.
                old_row = json.loads(original["row_json"])
                merged = {**old_row, **{c: v for c, v in row.items() if v != ""}}
                self._update(original["id"], category, merged, source, raw_id, reference, status)
                self.connection.execute(
                    "UPDATE opportunities SET lifecycle='amended' WHERE id=?", (original["id"],))
                self.connection.commit()
                return original["id"], "amendment"
            amended_print = hashlib.sha256(
                f"{print_}|amendment|{normalize_title(row.get(schema['title'], ''))}|{row.get(schema['deadline'], '')}"
                .encode("utf-8")).hexdigest()
            existing = self.connection.execute(
                "SELECT id FROM opportunities WHERE fingerprint=?", (amended_print,)).fetchone()
            if existing:
                return existing["id"], "duplicate"
            opp_id = self._insert(category, row, amended_print, source, raw_id, reference,
                                  amendment_of=None, status=status)
            return opp_id, "amendment"

        existing = self.connection.execute(
            "SELECT * FROM opportunities WHERE fingerprint=?", (print_,)).fetchone()
        if existing:
            if existing["publisher_type"] == "Aggregator" and source.publisher_type == "Official":
                merged = dict(row)
                aggregator_col = "Aggregator Link (invisible)"
                if aggregator_col in merged and not merged[aggregator_col]:
                    old_row = json.loads(existing["row_json"])
                    merged[aggregator_col] = old_row.get(aggregator_col) or existing["canonical_url"]
                self._update(existing["id"], category, merged, source, raw_id, reference, status)
                return existing["id"], "replaced_aggregator"
            return existing["id"], "duplicate"
        opp_id = self._insert(category, row, print_, source, raw_id, reference, status=status)
        if provenance:
            self.connection.execute(
                """UPDATE opportunities SET source_url=?, extracted_at=?, adapter=?,
                     model_version=?, raw_hash=? WHERE id=?""",
                (provenance.get("source_url", ""), provenance.get("extracted_at", _now()),
                 provenance.get("adapter", ""), provenance.get("model_version", ""),
                 provenance.get("raw_hash", ""), opp_id))
            self.connection.commit()
        return opp_id, "inserted"

    def _insert(self, category, row, print_, source, raw_id, reference, amendment_of=None, status="ready"):
        values = self._columns(category, row, source, reference)
        cursor = self.connection.execute(
            """INSERT INTO opportunities (category, fingerprint, canonical_url, reference,
                 organization, deadline, title, sector, organization_type, country, city,
                 source_id, publisher_type, row_json, raw_id, amendment_of, status,
                 created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (category, print_, *values, json.dumps(row, ensure_ascii=False), raw_id,
             amendment_of, status, _now(), _now()),
        )
        self._index_fts(cursor.lastrowid, category, row)
        self.connection.commit()
        return cursor.lastrowid

    def _update(self, opp_id, category, row, source, raw_id, reference, status):
        values = self._columns(category, row, source, reference)
        self.connection.execute(
            """UPDATE opportunities SET canonical_url=?, reference=?, organization=?,
                 deadline=?, title=?, sector=?, organization_type=?, country=?, city=?,
                 source_id=?, publisher_type=?, row_json=?, raw_id=?, status=?, updated_at=?
               WHERE id=?""",
            (*values, json.dumps(row, ensure_ascii=False), raw_id, status, _now(), opp_id),
        )
        self.connection.execute("DELETE FROM opportunities_fts WHERE rowid=?", (opp_id,))
        self._index_fts(opp_id, category, row)
        self.connection.commit()

    def _columns(self, category, row, source, reference):
        schema = category_schema(category)
        return (
            canonical_url(row.get(schema["official_link"], "")),
            reference or "",
            row.get(schema["organization"], "") or row.get("Organization (Arabic)", ""),
            str(row.get(schema["deadline"], "") or ""),
            row.get(schema["title"], "") or row.get("Title (Arabic)", ""),
            row.get(schema["sector"], "") if schema["sector"] else "",
            row.get("Organization Type", ""),
            row.get(schema["country"], "") if schema["country"] else "",
            row.get(schema["city"], "") if schema["city"] else "",
            source.id, source.publisher_type,
        )

    def _index_fts(self, opp_id, category, row):
        schema = category_schema(category)
        description = " ".join(str(row.get(c, "")) for c in
                               ("Description", "Description (Arabic)", "Custom Fields") if c in row)
        self.connection.execute(
            "INSERT INTO opportunities_fts (rowid, title, description, organization, category)"
            " VALUES (?,?,?,?,?)",
            (opp_id, f"{row.get(schema['title'], '')} {row.get('Title (Arabic)', '')}",
             description, row.get(schema["organization"], ""), category),
        )

    # -- search / review / export ----------------------------------------
    def search(self, query="", *, category=None, sector=None, organization_type=None,
               country=None, city=None, deadline_from=None, deadline_to=None,
               status=None, limit=50, offset=0):
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        if status:
            clauses, params = ["o.status=?"], [status]
        else:
            clauses, params = ["o.status IN ('auto_approved','ready')"], []
        if category:
            clauses.append("o.category=?"); params.append(category)
        for column, value in (("sector", sector), ("organization_type", organization_type),
                              ("country", country), ("city", city)):
            if value:
                clauses.append(f"o.{column} LIKE ?"); params.append(f"%{value}%")
        if deadline_from:
            clauses.append("o.deadline>=?"); params.append(deadline_from)
        if deadline_to:
            clauses.append("o.deadline<=? AND o.deadline<>''"); params.append(deadline_to)
        tokens = [t for t in re.split(r"\W+", query or "", flags=re.UNICODE) if t]
        if tokens:
            match = " OR ".join(f'"{t}"' for t in tokens)
            sql = ("SELECT o.* FROM opportunities o JOIN opportunities_fts f ON f.rowid=o.id "
                   f"WHERE f.opportunities_fts MATCH ? AND {' AND '.join(clauses)} "
                   "ORDER BY o.deadline='' , o.deadline, o.id DESC LIMIT ? OFFSET ?")
            rows = self.connection.execute(sql, [match, *params, limit, offset]).fetchall()
        else:
            sql = (f"SELECT o.* FROM opportunities o WHERE {' AND '.join(clauses)} "
                   "ORDER BY o.deadline='' , o.deadline, o.id DESC LIMIT ? OFFSET ?")
            rows = self.connection.execute(sql, [*params, limit, offset]).fetchall()
        return [self._present(row) for row in rows]

    @staticmethod
    def _present(row):
        data = dict(row)
        data["row"] = json.loads(data.pop("row_json"))
        return data

    def review_queue(self, category=None):
        """Audit-only view of auto-held records; never a required task."""
        rows = self.search(category=category, status="auto_held", limit=200)
        rows += self.search(category=category, status="review", limit=200)
        return rows

    def set_decision(self, opp_id, decision):
        self.connection.execute(
            "UPDATE opportunities SET status=?, decision_json=?, quality_issues=?, updated_at=? WHERE id=?",
            (decision["status"], json.dumps(decision, ensure_ascii=False),
             "; ".join(decision.get("reasons", [])), _now(), opp_id))
        self.connection.commit()

    def set_status(self, opp_id, status):
        if status not in {"ready", "review", "rejected", "auto_approved", "auto_held"}:
            raise ValueError("unknown status")
        self.connection.execute("UPDATE opportunities SET status=?, updated_at=? WHERE id=?",
                                (status, _now(), opp_id))
        self.connection.commit()

    def export_rows(self, category):
        rows = self.connection.execute(
            "SELECT row_json FROM opportunities WHERE category=?"
            " AND status IN ('auto_approved','ready') AND COALESCE(lifecycle,'new')<>'expired'"
            " AND amendment_of IS NULL ORDER BY deadline='' , deadline, id", (category,))
        return [validate_row(category, json.loads(r["row_json"])) for r in rows]

    # -- append-only incremental export -----------------------------------
    def export_candidates(self, category, *, override=False):
        clause = "" if override else " AND exported_at IS NULL"
        rows = self.connection.execute(
            f"""SELECT * FROM opportunities WHERE category=?
                AND status IN ('auto_approved','ready','auto_held')
                AND amendment_of IS NULL{clause} ORDER BY deadline='' , deadline, id""",
            (category,))
        return [self._present(r) for r in rows]

    def record_export_batch(self, batch_id, category, fmt, record_ids, checksum, *, override=False):
        self.connection.execute(
            "INSERT INTO export_batches VALUES (?,?,?,?,?,?,?)",
            (batch_id, category, fmt, _now(), len(record_ids), checksum, int(override)))
        for opp_id in record_ids:
            self.connection.execute("INSERT OR IGNORE INTO export_items VALUES (?,?)",
                                    (batch_id, opp_id))
            self.connection.execute(
                "UPDATE opportunities SET exported_at=?, export_batch_id=? WHERE id=?",
                (_now(), batch_id, opp_id))
        self.connection.commit()

    def export_ledger(self, category=None):
        query = "SELECT * FROM export_batches"
        params = []
        if category:
            query += " WHERE category=?"
            params.append(category)
        query += " ORDER BY created_at DESC"
        batches = []
        for row in self.connection.execute(query, params):
            batch = dict(row)
            batch["record_ids"] = [r[0] for r in self.connection.execute(
                "SELECT opportunity_id FROM export_items WHERE batch_id=? ORDER BY opportunity_id",
                (batch["batch_id"],))]
            batches.append(batch)
        return batches

    def manual_alerts(self, *, unresolved_only=True):
        query = "SELECT * FROM manual_alerts"
        if unresolved_only:
            query += " WHERE resolved=0"
        query += " ORDER BY created_at DESC"
        alerts = []
        for row in self.connection.execute(query):
            alert = dict(row)
            alert["changes"] = json.loads(alert.pop("changes_json"))
            alerts.append(alert)
        return alerts

    def resolve_alert(self, alert_id):
        self.connection.execute("UPDATE manual_alerts SET resolved=1 WHERE id=?", (alert_id,))
        self.connection.commit()

    def quarantine(self, opp_id, issues):
        """Auto-hold (never assign manual review) with machine reasons."""
        decision = {"status": "auto_held", "reasons": list(issues),
                    "rule_version": "auto-decision-v1", "decided_by": "system",
                    "decided_at": _now()}
        self.set_decision(opp_id, decision)

    def set_lifecycle(self, opp_id, lifecycle):
        if lifecycle not in {"new", "amended", "deadline-extended", "cancelled", "expired"}:
            raise ValueError(f"unknown lifecycle: {lifecycle}")
        self.connection.execute("UPDATE opportunities SET lifecycle=? WHERE id=?",
                                (lifecycle, opp_id))
        self.connection.commit()

    def expire_past_deadlines(self, today=None):
        today = today or _now()[:10]
        cursor = self.connection.execute(
            """UPDATE opportunities SET lifecycle='expired'
               WHERE deadline<>'' AND deadline<? AND lifecycle IN ('new','amended','deadline-extended')""",
            (today,))
        self.connection.commit()
        return cursor.rowcount

    def source_health(self):
        health = []
        for row in self.list_sources():
            total = (row.get("success_count") or 0) + (row.get("failure_count") or 0)
            row["success_rate"] = (row["success_count"] / total) if total else None
            health.append(row)
        return health


    # -- organization master (Arabic/English aliases -> one exported name) --
    def register_organization(self, canonical_name, aliases=()):
        for alias in (canonical_name, *aliases):
            if alias:
                self.connection.execute(
                    "INSERT OR REPLACE INTO organization_aliases VALUES (?,?)",
                    (normalize_title(alias), canonical_name))
        self.connection.commit()

    def canonical_organization(self, name):
        if not name:
            return name
        row = self.connection.execute(
            "SELECT canonical_name FROM organization_aliases WHERE normalized_alias=?",
            (normalize_title(name),)).fetchone()
        return row["canonical_name"] if row else name

    def exported_title_org_keys(self, category):
        rows = self.connection.execute(
            "SELECT id, title, organization, deadline, reference FROM opportunities"
            " WHERE category=? AND exported_at IS NOT NULL", (category,))
        return [dict(r) for r in rows]


    def counts(self):
        rows = self.connection.execute(
            "SELECT category, status, COUNT(*) n FROM opportunities GROUP BY category, status")
        return [dict(r) for r in rows]
