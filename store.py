"""Runtime store: PostgreSQL in production, SQLite explicit dev/test fallback.

Raw records are kept exactly as extracted (with hash + source) beside the
structured schema row, so no source data is altered or lost. Opportunities
are deduplicated by fingerprint; an official-source copy replaces an
aggregator copy of the same opportunity, and amendments are stored linked
to their original instead of as duplicates.

Backend selection (``Store(path_or_url)``):

- ``postgres://`` / ``postgresql://`` URL -> PostgreSQL via psycopg. This is
  the production backend (the user's local PostgreSQL, ``DATABASE_URL``).
- ``Store()`` / ``Store(None)`` -> ``DATABASE_URL`` env var when set, else
  the ``opportunities.db`` SQLite file with an explicit warning log.
- Any other path (including ``:memory:``) -> SQLite, for dev/tests only.
  With ``THE_SYSTEM_ENV=production`` SQLite raises unless
  ``THE_SYSTEM_ALLOW_SQLITE=1`` is set explicitly.

The PostgreSQL connection wrapper (:class:`PostgresConnection`) accepts the
same sqlite-flavoured SQL the rest of the codebase already writes (``?``
placeholders, ``INSERT OR IGNORE`` / ``INSERT OR REPLACE``, ``PRAGMA``,
FTS5 statements, ``INTEGER PRIMARY KEY AUTOINCREMENT`` DDL from coordinator
modules such as usage/evidence) and translates it, so store/infra/workflow/
providers/usage/quality code runs unchanged on both backends. Rows are
dict-like and indexable like ``sqlite3.Row``; JSONB/timestamptz/boolean
values are normalised back to the JSON-text / ISO-text / int shapes the
SQLite code expects, and int parameters aimed at boolean columns (and vice
versa) are converted using the live ``information_schema`` column types.
"""
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import uuid
import unicodedata
from datetime import date, datetime, timezone
from decimal import Decimal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from schemas import category_schema, validate_row

logger = logging.getLogger(__name__)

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


def title_org_key(title, organization):
    """Main-site duplicate key (normalized title+organization), or None
    when either side is empty. Kept identical to infra.title_org_key."""
    title_n, org_n = normalize_title(title), normalize_title(organization)
    if not title_n or not org_n:
        return None
    return f"{title_n}|{org_n}"


# --------------------------------------------------------------------------
# PostgreSQL backend: sqlite-flavoured SQL -> PostgreSQL translation layer
# --------------------------------------------------------------------------
_POSTGRES_SCHEMES = ("postgres://", "postgresql://")
_BOOLEAN_COLUMNS = {"enabled", "override", "resolved", "is_active",
                    "volume_anomaly"}
_JSON_COLUMNS = {"row_json", "raw_json", "decision_json", "changes_json",
                 "report_json", "reasons_json", "payload_json", "result_json",
                 "details_json", "metadata_json"}
_TIMESTAMP_COLUMNS = {"created_at", "updated_at", "fetched_at", "exported_at",
                      "extracted_at", "last_scan_at", "last_success_at",
                      "last_login_at", "available_at", "lease_expires_at",
                      "heartbeat_at", "completed_at"}
# Conflict targets for INSERT OR REPLACE translation. Unknown tables fall
# back to their live unique indexes (see PostgresConnection._unique_targets).
_REPLACE_TARGETS = {
    "organization_aliases": ("normalized_alias",),
    "ocr_cache": ("digest", "provider", "model"),
    "sources": ("category", "source_id"),
    "export_batches": ("batch_id",),
    "export_items": ("batch_id", "opportunity_id"),
    "workflow_jobs": ("job_id",),
    "user_roles": ("user_id", "role_id"),
    "role_permissions": ("role_id", "permission_id"),
    "ai_pricing": ("provider", "model"),
    "ai_content_cache": ("fingerprint", "purpose"),
    "ai_budgets": ("scope_type", "scope_id", "period"),
}


def is_postgres_url(value):
    return isinstance(value, str) and value.strip().lower().startswith(
        _POSTGRES_SCHEMES)


def redact_database_url(url):
    """URL safe to log/print: password replaced, everything else kept."""
    if not url:
        return ""
    try:
        parts = urlsplit(str(url))
    except ValueError:
        return "<unparseable database url>"
    if parts.password:
        host = parts.hostname or ""
        if parts.port:
            host = f"{host}:{parts.port}"
        userinfo = f"{parts.username or ''}:***@" if parts.username else "***@"
        return urlunsplit((parts.scheme, userinfo + host, parts.path,
                           parts.query, ""))
    return str(url)


def _normalize_value(value):
    """PostgreSQL value -> the shape SQLite code already handles."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat() \
            if value.tzinfo else value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, memoryview):
        return value.tobytes()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


class PostgresRow(dict):
    """Dict-like + indexable row, mirroring ``sqlite3.Row`` access patterns
    (``row["col"]``, ``row[0]``, ``dict(row)``, tuple unpacking)."""

    def __init__(self, columns, values):
        self._columns = list(columns)
        self._values = [_normalize_value(v) for v in values]
        super().__init__(zip(self._columns, self._values))

    def __getitem__(self, key):
        if isinstance(key, (int, slice)):
            return self._values[key]
        return super().__getitem__(key)

    def __iter__(self):
        return iter(self._values)

    def keys(self):
        return list(self._columns)


class PostgresCursor:
    """DB-API-ish cursor over a psycopg cursor (fetch*/rowcount/lastrowid)."""

    def __init__(self, cursor=None, *, pending=(), lastrowid=None,
                 rowcount=None, description=None):
        self._cursor = cursor
        self._pending = list(pending)
        self.lastrowid = lastrowid
        self._rowcount = rowcount
        self._description = description

    @property
    def description(self):
        if self._description is not None:
            return self._description
        return self._cursor.description if self._cursor is not None else None

    @property
    def rowcount(self):
        if self._rowcount is not None:
            return self._rowcount
        return self._cursor.rowcount if self._cursor is not None else 0

    def _columns(self):
        desc = self.description
        return [d.name if hasattr(d, "name") else d[0] for d in desc] \
            if desc else []

    def _wrap(self, row):
        if row is None:
            return None
        if isinstance(row, PostgresRow):
            return row
        return PostgresRow(self._columns(), row)

    def fetchone(self):
        if self._pending:
            return self._wrap(self._pending.pop(0))
        if self._cursor is None or self._cursor.description is None:
            return None
        return self._wrap(self._cursor.fetchone())

    def fetchmany(self, size=1):
        rows = []
        while len(rows) < size:
            row = self.fetchone()
            if row is None:
                break
            rows.append(row)
        return rows

    def fetchall(self):
        rows = [self._wrap(r) for r in self._pending]
        self._pending = []
        if self._cursor is not None and self._cursor.description is not None:
            rows += [self._wrap(r) for r in self._cursor.fetchall()]
        return rows

    def __iter__(self):
        while True:
            row = self.fetchone()
            if row is None:
                return
            yield row

    def close(self):
        if self._cursor is not None:
            self._cursor.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def _split_sql(script):
    """Split a SQL script on top-level semicolons (quotes/comments aware)."""
    statements, buf = [], []
    i, n = 0, len(script)
    state = None  # ', ", --, /*, $tag$
    while i < n:
        ch = script[i]
        nxt = script[i + 1] if i + 1 < n else ""
        if state is None:
            if ch in ("'", '"'):
                state = ch
            elif ch == "-" and nxt == "-":
                state = "--"
            elif ch == "/" and nxt == "*":
                state = "/*"
            elif ch == "$":
                match = re.match(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$", script[i:])
                if match:
                    state = match.group(0)
                    buf.append(state)
                    i += len(state)
                    continue
            elif ch == ";":
                statement = "".join(buf).strip()
                if statement:
                    statements.append(statement)
                buf = []
                i += 1
                continue
        elif state in ("'", '"'):
            if ch == state:
                if nxt == state:  # escaped quote
                    buf.append(ch + nxt)
                    i += 2
                    continue
                state = None
        elif state == "--":
            if ch == "\n":
                state = None
        elif state == "/*":
            if ch == "*" and nxt == "/":
                buf.append(ch + nxt)
                i += 2
                state = None
                continue
        elif state.startswith("$"):
            if script.startswith(state, i):
                buf.append(state)
                i += len(state)
                state = None
                continue
        buf.append(ch)
        i += 1
    statement = "".join(buf).strip()
    if statement:
        statements.append(statement)
    return statements


def _split_top_level(text):
    """Split on commas that are not inside parentheses/quotes."""
    parts, buf, depth, quote = [], [], 0, None
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            buf.append(ch)
            if ch == quote:
                if i + 1 < len(text) and text[i + 1] == quote:
                    buf.append(text[i + 1])
                    i += 1
                else:
                    quote = None
        elif ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth -= 1
            buf.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
        i += 1
    if buf:
        parts.append("".join(buf).strip())
    return parts


class PostgresConnection:
    """psycopg connection accepting the codebase's sqlite-flavoured SQL.

    Translations: ``?`` -> ``%s``; ``INSERT OR IGNORE`` -> ``ON CONFLICT DO
    NOTHING``; ``INSERT OR REPLACE`` -> ``ON CONFLICT (target) DO UPDATE``;
    ``PRAGMA`` (incl. ``table_info``) and FTS5 statements become no-ops /
    ``information_schema`` lookups; ``sqlite_master`` table checks become
    ``information_schema.tables``; ``LIKE`` -> ``ILIKE``; SQLite DDL types
    (``INTEGER PRIMARY KEY AUTOINCREMENT``, ``BLOB``, ``REAL``) become
    identity/BYTEA/DOUBLE PRECISION so coordinator ``ensure_*_tables``
    functions (usage, evidence, ocr_cache, workflow) work unchanged;
    inserts into tables with an ``id`` column get ``RETURNING id`` so
    ``cursor.lastrowid`` works. Parameter values are converted using the
    live column types (int<->boolean, ''->NULL for timestamps, dict/list
    <-> JSON text), which keeps both the proper PostgreSQL schema from
    ``migrations/postgres/001_init.sql`` and any sqlite-typed table a
    coordinator module created first working through the same code.
    """

    dialect = "postgresql"
    backend = "postgresql"

    def __init__(self, url):
        try:
            import psycopg
        except ImportError as exc:
            raise RuntimeError(
                "psycopg is not installed; run: pip install -r "
                "requirements.txt (needed for PostgreSQL DATABASE_URL)"
            ) from exc
        self._url = url
        self._conn = psycopg.connect(url)
        self._column_types = None   # {(table, column): data_type}
        self._table_columns = None  # {table: [column, ...]} ordinal order
        self._unique_targets = None  # {table: [(col, ...), ...]}

    @property
    def raw_connection(self):
        """The underlying psycopg connection (migrations/backup tooling)."""
        return self._conn

    @classmethod
    def wrap(cls, raw_connection, url=None):
        """Wrap an already-open psycopg connection in the translation
        layer (shares the connection; closing the wrapper closes it)."""
        instance = cls.__new__(cls)
        instance._url = url
        instance._conn = raw_connection
        instance._column_types = None
        instance._table_columns = None
        instance._unique_targets = None
        return instance

    # -- schema introspection (cached; invalidated after DDL) -------------
    def _refresh_schema(self):
        try:
            rows = self._conn.execute(
                "SELECT table_name, column_name, data_type"
                " FROM information_schema.columns"
                " WHERE table_schema = current_schema()"
                " ORDER BY table_name, ordinal_position").fetchall()
            unique_rows = self._conn.execute(
                "SELECT t.relname, array_agg(a.attname ORDER BY k.ord)"
                " FROM pg_index i"
                " JOIN pg_class t ON t.oid = i.indrelid"
                " JOIN pg_namespace n ON n.oid = t.relnamespace"
                " JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord)"
                "   ON TRUE"
                " JOIN pg_attribute a ON a.attrelid = t.oid"
                "   AND a.attnum = k.attnum"
                " WHERE i.indisunique AND i.indpred IS NULL"
                "   AND n.nspname = current_schema()"
                " GROUP BY t.relname, i.indexrelid").fetchall()
        except Exception:
            self._conn.rollback()
            rows, unique_rows = [], []
        self._column_types = {}
        self._table_columns = {}
        for table, column, data_type in rows:
            self._column_types[(table, column)] = data_type
            self._table_columns.setdefault(table, []).append(column)
        self._unique_targets = {}
        for table, columns in unique_rows:
            self._unique_targets.setdefault(table, []).append(tuple(columns))

    def _schema(self):
        if self._column_types is None:
            self._refresh_schema()
        return self._column_types

    def _column_type(self, table, column):
        if not column:
            return None
        column = column.lower()
        types = self._schema()
        if table and (table.lower(), column) in types:
            return types[(table.lower(), column)]
        found = {t for (tb, c), t in types.items() if c == column}
        if len(found) == 1:
            return found.pop()
        if column in _BOOLEAN_COLUMNS:
            return "boolean"
        if column in _JSON_COLUMNS:
            return "jsonb"
        if column in _TIMESTAMP_COLUMNS:
            return "timestamp with time zone"
        return None

    def _convert_param(self, table, column, value):
        data_type = self._column_type(table, column)
        if value is None or data_type is None:
            if isinstance(value, bool):
                return value
            return value
        if data_type == "boolean":
            if isinstance(value, bool):
                return value
            if isinstance(value, (int, float)):
                return bool(value)
            if isinstance(value, str) and value.lower() in (
                    "0", "1", "true", "false", "t", "f", "yes", "no"):
                return value.lower() in ("1", "true", "t", "yes")
            return value
        if data_type in ("integer", "bigint", "smallint"):
            return int(value) if isinstance(value, bool) else value
        if data_type in ("jsonb", "json"):
            if isinstance(value, (dict, list)):
                return json.dumps(value, ensure_ascii=False)
            if value == "":
                return "{}"
            return value
        if data_type.startswith("timestamp") or data_type == "date":
            if value == "":
                return None
            if isinstance(value, datetime):
                return value
            return value
        if data_type in ("text", "character varying", "character"):
            if isinstance(value, (dict, list)):
                return json.dumps(value, ensure_ascii=False)
            if isinstance(value, (datetime, date)):
                return value.isoformat()
            if isinstance(value, bool):
                return int(value)
            if isinstance(value, (bytes, bytearray)):
                return bytes(value).decode("utf-8", "replace")
            return value
        if data_type == "bytea" and isinstance(value, str):
            return value.encode("utf-8")
        if data_type in ("double precision", "real", "numeric") \
                and isinstance(value, bool):
            return int(value)
        return value

    # -- SQL translation ---------------------------------------------------
    def _param_columns(self, sql, table, insert_columns):
        """Best-effort column name for each ``?`` placeholder, in order."""
        count = sql.count("?")
        columns = [None] * count
        if count == 0:
            return columns
        values_match = re.search(r"\bVALUES\s*\(", sql, re.I)
        if insert_columns and values_match:
            start = values_match.end() - 1
            depth, end = 0, None
            for i in range(start, len(sql)):
                if sql[i] == "(":
                    depth += 1
                elif sql[i] == ")":
                    depth -= 1
                    if depth == 0:
                        end = i
                        break
            if end is not None:
                tokens = _split_top_level(sql[start + 1:end])
                ordinal = sql[:start].count("?")
                for index, token in enumerate(tokens):
                    for _ in range(token.count("?")):
                        if ordinal < count and index < len(insert_columns):
                            columns[ordinal] = insert_columns[index]
                        ordinal += 1
                # Placeholders after the VALUES tuple fall through to scan.
                remaining = [i for i in range(count) if columns[i] is None
                             and i >= ordinal]
                if not remaining:
                    return columns
        # Generic scan: column named immediately before the placeholder
        # (``col=?``, ``col LIKE ?``, ``col IN (?`` ...).
        positions = [m.start() for m in re.finditer(r"\?", sql)]
        for index, pos in enumerate(positions):
            if columns[index] is not None:
                continue
            prefix = sql[:pos]
            match = re.search(
                r"([A-Za-z_][A-Za-z0-9_]*)\s*"
                r"(?:=|<>|!=|<=|>=|<|>|ILIKE|LIKE|IN\s*\()\s*$",
                prefix, re.I)
            if match:
                columns[index] = match.group(1)
        return columns

    def _translate(self, sql, params):
        """Return (sql, params, noop_rows) — noop_rows not None = no-op."""
        text = sql.strip().rstrip(";").strip()
        lowered = text.lower()
        params = tuple(params or ())

        if lowered.startswith("pragma"):
            info = re.match(r"pragma\s+table_info\(\s*['\"]?(\w+)['\"]?\s*\)",
                            lowered)
            if info:
                return (
                    "SELECT ordinal_position - 1, column_name, data_type,"
                    " 0, column_default, 0 FROM information_schema.columns"
                    " WHERE table_schema = current_schema()"
                    " AND table_name = ? ORDER BY ordinal_position",
                    (info.group(1),), None)
            if "integrity_check" in lowered:
                return None, (), [("ok",)]
            if "journal_mode" in lowered:
                return None, (), [("wal",)]
            return None, (), []
        if "create virtual table" in lowered and "fts" in lowered:
            return None, (), []
        if re.search(r"\bopportunities_fts\b", lowered) and \
                not lowered.startswith("select"):
            return None, (), []  # FTS index maintenance: PG search uses LIKE
        if lowered.startswith("select") and "opportunities_fts" in lowered:
            return None, (), []  # generic FTS query: no rows rather than crash

        # sqlite_master table-existence check -> information_schema.
        text = re.sub(
            r"FROM\s+sqlite_master\s+WHERE\s+type\s*=\s*'table'\s+AND\s+name\s*=\s*(\?|'[^']*')",
            r"FROM information_schema.tables"
            r" WHERE table_schema = current_schema() AND table_name = \1",
            text, flags=re.I)

        # SQLite DDL types -> PostgreSQL (coordinator ensure_* functions).
        if re.match(r"(?is)create\s+(unique\s+)?(table|index)\b", text) \
                or re.match(r"(?is)alter\s+table\b", text):
            text = re.sub(r"\bINTEGER\s+PRIMARY\s+KEY(\s+AUTOINCREMENT)?\b",
                          "BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY",
                          text, flags=re.I)
            text = re.sub(r"\bAUTOINCREMENT\b", "", text, flags=re.I)
            text = re.sub(r"\bBLOB\b", "BYTEA", text, flags=re.I)
            text = re.sub(r"\bREAL\b", "DOUBLE PRECISION", text, flags=re.I)
            text = re.sub(r"\bDATETIME\b", "TIMESTAMPTZ", text, flags=re.I)
            text = re.sub(r"\bJSON\b(?!B)", "JSONB", text, flags=re.I)
            text = re.sub(r"(\bBOOLEAN\b[^,)]*?\bDEFAULT\s+)0\b",
                          r"\g<1>FALSE", text, flags=re.I)
            text = re.sub(r"(\bBOOLEAN\b[^,)]*?\bDEFAULT\s+)1\b",
                          r"\g<1>TRUE", text, flags=re.I)
            text = re.sub(r"(\b(?:INTEGER|BIGINT|SMALLINT)\b[^,)]*?\bDEFAULT\s+)TRUE\b",
                          r"\g<1>1", text, flags=re.I)
            text = re.sub(r"(\b(?:INTEGER|BIGINT|SMALLINT)\b[^,)]*?\bDEFAULT\s+)FALSE\b",
                          r"\g<1>0", text, flags=re.I)

        insert = re.match(
            r"(?is)INSERT\s+(OR\s+(IGNORE|REPLACE)\s+)?INTO\s+"
            r"\"?(\w+)\"?\s*(\(([^)]*)\))?\s*(.*)$", text)
        table = None
        insert_columns = None
        if insert:
            mode = (insert.group(2) or "").upper()
            table = insert.group(3).lower()
            if insert.group(5):
                insert_columns = [c.strip().strip('"').lower()
                                  for c in insert.group(5).split(",")]
            else:
                self._schema()
                insert_columns = list(
                    (self._table_columns or {}).get(table) or []) or None
            rest = insert.group(6)
            columns_sql = f" ({insert.group(5)})" if insert.group(5) else ""
            text = f"INSERT INTO {table}{columns_sql} {rest}"
            if mode == "IGNORE" and "on conflict" not in text.lower():
                text += " ON CONFLICT DO NOTHING"
            elif mode == "REPLACE" and "on conflict" not in text.lower():
                target = _REPLACE_TARGETS.get(table)
                if target is None:
                    self._schema()
                    candidates = [
                        cols for cols in
                        (self._unique_targets or {}).get(table, [])
                        if insert_columns
                        and set(cols) <= set(insert_columns)]
                    candidates.sort(key=lambda cols: (cols == ("id",),
                                                      len(cols)))
                    target = candidates[0] if candidates else ("id",)
                updates = [c for c in (insert_columns or [])
                           if c not in target]
                if updates:
                    text += (f" ON CONFLICT ({', '.join(target)}) DO UPDATE SET "
                             + ", ".join(f"{c}=EXCLUDED.{c}" for c in updates))
                else:
                    text += " ON CONFLICT DO NOTHING"
        else:
            update = re.match(r"(?is)UPDATE\s+\"?(\w+)\"?", text)
            delete = re.match(r"(?is)DELETE\s+FROM\s+\"?(\w+)\"?", text)
            from_match = re.search(r"(?is)\bFROM\s+\"?(\w+)\"?", text)
            table = ((update or delete).group(1).lower()
                     if (update or delete)
                     else from_match.group(1).lower() if from_match else None)

        # Boolean literal comparisons: resolved=0 -> resolved=FALSE, etc.
        # (Only when the live column really is boolean; integer columns
        # created by sqlite-typed DDL keep 0/1.)
        def _bool_literal(match):
            column, op, literal = match.group(1), match.group(2), match.group(3)
            if self._column_type(table, column) != "boolean":
                return match.group(0)
            return f"{column}{op}{'TRUE' if literal == '1' else 'FALSE'}"
        text = re.sub(r"\b(\w+)\s*(=|<>|!=)\s*([01])\b(?!\s*[-+*/])",
                      _bool_literal, text)

        # Boolean / timestamp literals inside an INSERT VALUES tuple.
        if insert and insert_columns:
            values_match = re.search(r"\bVALUES\s*\(", text, re.I)
            if values_match:
                start = values_match.end() - 1
                depth, end = 0, None
                for i in range(start, len(text)):
                    if text[i] == "(":
                        depth += 1
                    elif text[i] == ")":
                        depth -= 1
                        if depth == 0:
                            end = i
                            break
                if end is not None:
                    tokens = _split_top_level(text[start + 1:end])
                    changed = False
                    for index, token in enumerate(tokens):
                        if index >= len(insert_columns):
                            break
                        data_type = self._column_type(
                            table, insert_columns[index])
                        if data_type == "boolean" and token in ("0", "1"):
                            tokens[index] = "TRUE" if token == "1" else "FALSE"
                            changed = True
                        elif data_type and data_type.startswith("timestamp") \
                                and token in ("''", '""'):
                            tokens[index] = "NULL"
                            changed = True
                    if changed:
                        text = (text[:start + 1] + ", ".join(tokens)
                                + text[end:])

        text = re.sub(r"(?<!I)\bLIKE\b", "ILIKE", text, flags=re.I)

        # Parameter conversion by target column type.
        if params:
            columns = self._param_columns(text, table, insert_columns)
            params = tuple(
                self._convert_param(
                    table, columns[i] if i < len(columns) else None, value)
                for i, value in enumerate(params))

        # lastrowid support: RETURNING id for inserts into id tables.
        if insert and "returning" not in text.lower():
            self._schema()
            if "id" in ((self._table_columns or {}).get(table) or []):
                text += " RETURNING id"
        return text, params, None

    # -- DB-API surface ------------------------------------------------------
    def execute(self, sql, params=()):
        translated, params, noop_rows = self._translate(sql, params)
        if noop_rows is not None:
            description = [("value",)] if noop_rows else None
            return PostgresCursor(pending=noop_rows, rowcount=0,
                                  description=description)
        pg_sql = translated.replace("%", "%%").replace("?", "%s")
        cursor = self._conn.cursor()
        try:
            if params:
                cursor.execute(pg_sql, params)
            else:
                cursor.execute(translated)
        except Exception:
            cursor.close()
            raise
        pending, lastrowid = [], None
        if re.match(r"(?is)\s*insert\b", translated) \
                and cursor.description is not None:
            row = cursor.fetchone()
            if row is not None:
                pending = [row]
                lastrowid = row[0]
        if re.match(r"(?is)\s*(create|alter|drop)\b", translated):
            self._column_types = None
            self._table_columns = None
            self._unique_targets = None
        return PostgresCursor(cursor, pending=pending, lastrowid=lastrowid)

    def executemany(self, sql, seq_of_params):
        rows = list(seq_of_params)
        if not rows:
            return PostgresCursor(rowcount=0)
        translated, _, noop_rows = self._translate(sql, rows[0])
        if noop_rows is not None:
            return PostgresCursor(rowcount=0)
        converted = [self._translate(sql, row)[1] for row in rows]
        pg_sql = translated.replace("%", "%%").replace("?", "%s")
        cursor = self._conn.cursor()
        try:
            cursor.executemany(pg_sql, converted)
        except Exception:
            cursor.close()
            raise
        return PostgresCursor(cursor)

    def executescript(self, script):
        for statement in _split_sql(script):
            self.execute(statement).close()
        return PostgresCursor(rowcount=0)

    def cursor(self):
        return _PostgresCursorAdapter(self)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, *exc):
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        return False


class _PostgresCursorAdapter:
    """cursor() facade delegating to the connection's translation layer."""

    def __init__(self, connection):
        self._connection = connection
        self._cursor = PostgresCursor(rowcount=0)

    def execute(self, sql, params=()):
        self._cursor = self._connection.execute(sql, params)
        return self

    def executemany(self, sql, seq_of_params):
        self._cursor = self._connection.executemany(sql, seq_of_params)
        return self

    def executescript(self, script):
        self._cursor = self._connection.executescript(script)
        return self

    @property
    def description(self):
        return self._cursor.description

    @property
    def rowcount(self):
        return self._cursor.rowcount

    @property
    def lastrowid(self):
        return self._cursor.lastrowid

    def fetchone(self):
        return self._cursor.fetchone()

    def fetchmany(self, size=1):
        return self._cursor.fetchmany(size)

    def fetchall(self):
        return self._cursor.fetchall()

    def __iter__(self):
        return iter(self._cursor)

    def close(self):
        self._cursor.close()


def connect_database(path_or_url):
    """Open a runtime connection: PostgresConnection for a PostgreSQL URL,
    else a sqlite3 connection with Row factory (dev/test fallback)."""
    if is_postgres_url(str(path_or_url)):
        return PostgresConnection(str(path_or_url).strip())
    path = str(path_or_url)
    if path == ":memory:":
        conn = sqlite3.connect(":memory:", timeout=30)
    else:
        conn = sqlite3.connect(path, timeout=30)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


# PostgreSQL runtime schema. Mirrors migrations/postgres/001_init.sql (keep
# the two in sync; a test asserts the same table set). Embedded so the Store
# can initialise a fresh local PostgreSQL even when the migrations folder is
# not shipped beside the code. Idempotent: CREATE ... IF NOT EXISTS and
# ON CONFLICT DO NOTHING seeds only.
_POSTGRES_DDL = """
CREATE TABLE IF NOT EXISTS users (
    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    username TEXT NOT NULL UNIQUE, email TEXT UNIQUE,
    password_hash TEXT NOT NULL, display_name TEXT NOT NULL DEFAULT '',
    company_id TEXT NOT NULL DEFAULT '',
    is_active BOOLEAN NOT NULL DEFAULT TRUE, last_login_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_by BIGINT REFERENCES users(id) ON DELETE SET NULL,
    updated_by BIGINT REFERENCES users(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS roles (
    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    name TEXT NOT NULL UNIQUE, description TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_by BIGINT REFERENCES users(id) ON DELETE SET NULL,
    updated_by BIGINT REFERENCES users(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS permissions (
    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    name TEXT NOT NULL UNIQUE, description TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS user_roles (
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role_id BIGINT NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_by BIGINT REFERENCES users(id) ON DELETE SET NULL,
    PRIMARY KEY (user_id, role_id)
);
CREATE TABLE IF NOT EXISTS role_permissions (
    role_id BIGINT NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
    permission_id BIGINT NOT NULL REFERENCES permissions(id) ON DELETE CASCADE,
    PRIMARY KEY (role_id, permission_id)
);
CREATE TABLE IF NOT EXISTS audit_log (
    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    actor_user_id BIGINT REFERENCES users(id) ON DELETE SET NULL,
    actor_username TEXT NOT NULL DEFAULT '', action TEXT NOT NULL,
    entity_type TEXT NOT NULL DEFAULT '', entity_id TEXT NOT NULL DEFAULT '',
    details_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    ip_address TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS audit_log_actor_idx ON audit_log(actor_user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS audit_log_entity_idx ON audit_log(entity_type, entity_id);
INSERT INTO roles (name, description) VALUES
    ('admin', 'admin role'), ('operator', 'operator role'),
    ('viewer', 'viewer role')
ON CONFLICT (name) DO NOTHING;
INSERT INTO permissions (name, description) VALUES
    ('users:manage','users:manage'), ('roles:manage','roles:manage'),
    ('audit:read','audit:read'), ('api_keys:manage','api_keys:manage'),
    ('api_keys:use','api_keys:use'), ('sources:read','sources:read'),
    ('sources:manage','sources:manage'), ('scans:run','scans:run'),
    ('opportunities:read','opportunities:read'),
    ('opportunities:write','opportunities:write'),
    ('exports:read','exports:read'), ('exports:create','exports:create'),
    ('objects:read','objects:read'), ('objects:write','objects:write'),
    ('queue:manage','queue:manage')
ON CONFLICT (name) DO NOTHING;
INSERT INTO role_permissions (role_id, permission_id)
SELECT r.id, p.id FROM roles r, permissions p WHERE r.name = 'admin'
ON CONFLICT DO NOTHING;
INSERT INTO role_permissions (role_id, permission_id)
SELECT r.id, p.id FROM roles r, permissions p
WHERE r.name = 'operator' AND p.name IN (
    'api_keys:use','sources:read','scans:run','opportunities:read',
    'opportunities:write','exports:read','exports:create',
    'objects:read','objects:write')
ON CONFLICT DO NOTHING;
INSERT INTO role_permissions (role_id, permission_id)
SELECT r.id, p.id FROM roles r, permissions p
WHERE r.name = 'viewer' AND p.name IN (
    'sources:read','opportunities:read','exports:read','objects:read')
ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS sources (
    category TEXT NOT NULL, source_id TEXT NOT NULL,
    name TEXT DEFAULT '', url TEXT DEFAULT '', adapter TEXT DEFAULT '',
    access TEXT DEFAULT '', publisher_type TEXT DEFAULT '',
    priority INTEGER, enabled BOOLEAN DEFAULT TRUE,
    last_scan_at TIMESTAMPTZ, last_status TEXT, last_error TEXT DEFAULT '',
    last_count INTEGER, success_count INTEGER DEFAULT 0,
    failure_count INTEGER DEFAULT 0, last_success_at TIMESTAMPTZ,
    previous_volume INTEGER, volume_anomaly BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMPTZ DEFAULT now(), updated_at TIMESTAMPTZ DEFAULT now(),
    created_by BIGINT REFERENCES users(id) ON DELETE SET NULL,
    updated_by BIGINT REFERENCES users(id) ON DELETE SET NULL,
    PRIMARY KEY (category, source_id)
);
CREATE INDEX IF NOT EXISTS sources_enabled_idx ON sources(category, enabled, priority);
CREATE TABLE IF NOT EXISTS raw_records (
    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    category TEXT DEFAULT '', source_id TEXT DEFAULT '', url TEXT DEFAULT '',
    content_hash TEXT DEFAULT '', raw_json JSONB DEFAULT '{}'::jsonb,
    fetched_at TIMESTAMPTZ, created_at TIMESTAMPTZ DEFAULT now(),
    created_by BIGINT REFERENCES users(id) ON DELETE SET NULL,
    UNIQUE (category, source_id, content_hash)
);
CREATE INDEX IF NOT EXISTS raw_records_source_idx ON raw_records(category, source_id);
CREATE TABLE IF NOT EXISTS opportunities (
    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    category TEXT DEFAULT '', fingerprint TEXT, title_org_key TEXT,
    canonical_url TEXT DEFAULT '', reference TEXT DEFAULT '',
    organization TEXT DEFAULT '', deadline TEXT DEFAULT '',
    title TEXT DEFAULT '', sector TEXT DEFAULT '',
    organization_type TEXT DEFAULT '', country TEXT DEFAULT '',
    city TEXT DEFAULT '', source_id TEXT DEFAULT '',
    publisher_type TEXT DEFAULT '', row_json JSONB DEFAULT '{}'::jsonb,
    raw_id BIGINT REFERENCES raw_records(id) ON DELETE SET NULL,
    amendment_of BIGINT REFERENCES opportunities(id) ON DELETE SET NULL,
    status TEXT DEFAULT 'ready', exported_at TIMESTAMPTZ,
    export_batch_id TEXT, lifecycle TEXT DEFAULT 'new',
    source_url TEXT DEFAULT '', extracted_at TIMESTAMPTZ,
    adapter TEXT DEFAULT '', model_version TEXT DEFAULT '',
    raw_hash TEXT DEFAULT '', quality_issues TEXT DEFAULT '',
    decision_json JSONB DEFAULT '{}'::jsonb,
    search_vector TSVECTOR GENERATED ALWAYS AS (
        to_tsvector('simple',
            coalesce(title,'') || ' ' || coalesce(organization,'') || ' ' ||
            coalesce(category,'') || ' ' || coalesce(sector,''))) STORED,
    created_at TIMESTAMPTZ DEFAULT now(), updated_at TIMESTAMPTZ DEFAULT now(),
    created_by BIGINT REFERENCES users(id) ON DELETE SET NULL,
    updated_by BIGINT REFERENCES users(id) ON DELETE SET NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS opportunities_fingerprint_uidx
    ON opportunities(fingerprint)
    WHERE fingerprint IS NOT NULL AND fingerprint <> '';
CREATE UNIQUE INDEX IF NOT EXISTS opportunities_title_org_uidx
    ON opportunities(category, title_org_key)
    WHERE title_org_key IS NOT NULL AND title_org_key <> ''
      AND amendment_of IS NULL;
CREATE INDEX IF NOT EXISTS opportunities_category_status_idx
    ON opportunities(category, status, deadline);
CREATE INDEX IF NOT EXISTS opportunities_export_idx
    ON opportunities(category, exported_at) WHERE exported_at IS NULL;
CREATE INDEX IF NOT EXISTS opportunities_search_idx
    ON opportunities USING GIN (search_vector);
CREATE INDEX IF NOT EXISTS opportunities_source_idx
    ON opportunities(category, source_id);
CREATE TABLE IF NOT EXISTS workflow_jobs (
    job_id TEXT PRIMARY KEY, category TEXT DEFAULT '', mode TEXT DEFAULT '',
    input_ref TEXT DEFAULT '', status TEXT DEFAULT '',
    progress INTEGER DEFAULT 0, discovered INTEGER DEFAULT 0,
    message TEXT DEFAULT '', error TEXT DEFAULT '',
    provider TEXT DEFAULT '', model TEXT DEFAULT '',
    created_by TEXT DEFAULT '', report_json JSONB DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ, updated_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS workflow_jobs_status_idx
    ON workflow_jobs(status, created_at DESC);
CREATE TABLE IF NOT EXISTS workflow_items (
    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    job_id TEXT REFERENCES workflow_jobs(job_id) ON DELETE CASCADE,
    title TEXT DEFAULT '', organization TEXT DEFAULT '',
    deadline TEXT DEFAULT '', url TEXT DEFAULT '', status TEXT DEFAULT '',
    reasons_json JSONB DEFAULT '[]'::jsonb,
    row_json JSONB DEFAULT '{}'::jsonb,
    opportunity_id BIGINT REFERENCES opportunities(id) ON DELETE SET NULL,
    retry_kind TEXT DEFAULT '', retry_ref TEXT DEFAULT '',
    retry_blob BYTEA, object_key TEXT, created_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS workflow_items_job ON workflow_items(job_id);
CREATE INDEX IF NOT EXISTS workflow_items_job_status_idx
    ON workflow_items(job_id, status);
CREATE TABLE IF NOT EXISTS reviews (
    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    opportunity_id BIGINT REFERENCES opportunities(id) ON DELETE CASCADE,
    decision TEXT DEFAULT '', status TEXT DEFAULT '',
    reasons_json JSONB DEFAULT '[]'::jsonb, confidence DOUBLE PRECISION,
    rule_version TEXT DEFAULT '', decided_by TEXT DEFAULT 'system',
    created_at TIMESTAMPTZ DEFAULT now(),
    updated_at TIMESTAMPTZ DEFAULT now(),
    created_by BIGINT REFERENCES users(id) ON DELETE SET NULL,
    updated_by BIGINT REFERENCES users(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS reviews_opportunity_idx
    ON reviews(opportunity_id, created_at DESC);
CREATE TABLE IF NOT EXISTS export_batches (
    batch_id TEXT PRIMARY KEY, category TEXT DEFAULT '',
    format TEXT DEFAULT '', created_at TIMESTAMPTZ DEFAULT now(),
    record_count INTEGER DEFAULT 0, checksum TEXT DEFAULT '',
    override BOOLEAN DEFAULT FALSE,
    created_by BIGINT REFERENCES users(id) ON DELETE SET NULL,
    updated_by BIGINT REFERENCES users(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS export_items (
    batch_id TEXT NOT NULL REFERENCES export_batches(batch_id) ON DELETE CASCADE,
    opportunity_id BIGINT NOT NULL REFERENCES opportunities(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ DEFAULT now(),
    created_by BIGINT REFERENCES users(id) ON DELETE SET NULL,
    PRIMARY KEY (batch_id, opportunity_id)
);
CREATE TABLE IF NOT EXISTS organization_aliases (
    normalized_alias TEXT PRIMARY KEY, canonical_name TEXT,
    created_at TIMESTAMPTZ DEFAULT now(),
    created_by BIGINT REFERENCES users(id) ON DELETE SET NULL,
    updated_by BIGINT REFERENCES users(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS manual_alerts (
    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    opportunity_id BIGINT REFERENCES opportunities(id) ON DELETE CASCADE,
    category TEXT DEFAULT '', changes_json JSONB DEFAULT '{}'::jsonb,
    evidence TEXT DEFAULT '', created_at TIMESTAMPTZ DEFAULT now(),
    resolved BOOLEAN DEFAULT FALSE,
    created_by BIGINT REFERENCES users(id) ON DELETE SET NULL,
    updated_by BIGINT REFERENCES users(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS manual_alerts_open_idx
    ON manual_alerts(resolved, created_at DESC);
CREATE TABLE IF NOT EXISTS api_keys (
    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    owner_type TEXT NOT NULL CHECK (owner_type IN ('user','company')),
    owner_id TEXT NOT NULL, provider TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT 'default', ciphertext TEXT NOT NULL,
    key_hint TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_by BIGINT REFERENCES users(id) ON DELETE SET NULL,
    updated_by BIGINT REFERENCES users(id) ON DELETE SET NULL,
    UNIQUE (owner_type, owner_id, provider, label)
);
CREATE TABLE IF NOT EXISTS objects (
    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    object_key TEXT NOT NULL UNIQUE, sha256 TEXT NOT NULL,
    size_bytes BIGINT NOT NULL,
    content_type TEXT NOT NULL DEFAULT 'application/octet-stream',
    original_name TEXT NOT NULL DEFAULT '',
    storage_backend TEXT NOT NULL DEFAULT 'local',
    metadata_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_by BIGINT REFERENCES users(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS objects_sha256_idx ON objects(sha256);
CREATE TABLE IF NOT EXISTS job_queue (
    id TEXT PRIMARY KEY, queue_name TEXT NOT NULL DEFAULT 'default',
    job_type TEXT NOT NULL, payload_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued','running','succeeded','failed','dead')),
    priority INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    idempotency_key TEXT NOT NULL UNIQUE,
    available_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    lease_owner TEXT, lease_expires_at TIMESTAMPTZ, heartbeat_at TIMESTAMPTZ,
    last_error TEXT NOT NULL DEFAULT '',
    result_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at TIMESTAMPTZ,
    created_by BIGINT REFERENCES users(id) ON DELETE SET NULL,
    updated_by BIGINT REFERENCES users(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS job_queue_claim_idx
    ON job_queue(queue_name, status, available_at, priority DESC);
CREATE INDEX IF NOT EXISTS job_queue_lease_idx
    ON job_queue(status, lease_expires_at) WHERE status = 'running';
CREATE TABLE IF NOT EXISTS ocr_cache (
    digest TEXT NOT NULL, provider TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '', result_text TEXT NOT NULL,
    created_at TIMESTAMPTZ, PRIMARY KEY (digest, provider, model)
);
CREATE TABLE IF NOT EXISTS ai_usage_log (
    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    request_id TEXT NOT NULL, user_id BIGINT, username TEXT DEFAULT '',
    job_id TEXT DEFAULT '', source_url TEXT DEFAULT '',
    opportunity_id TEXT DEFAULT '', provider TEXT DEFAULT '',
    model TEXT DEFAULT '', purpose TEXT DEFAULT '',
    input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0,
    estimated_cost DOUBLE PRECISION, actual_cost DOUBLE PRECISION,
    cost_type TEXT DEFAULT 'unknown', status TEXT DEFAULT 'success',
    retry_count INTEGER DEFAULT 0, cached INTEGER DEFAULT 0,
    category TEXT DEFAULT '', source_id TEXT DEFAULT '',
    stage TEXT DEFAULT '', token_source TEXT DEFAULT 'reported',
    error_kind TEXT DEFAULT '', created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ai_usage_created ON ai_usage_log(created_at);
CREATE INDEX IF NOT EXISTS idx_ai_usage_user ON ai_usage_log(user_id);
CREATE INDEX IF NOT EXISTS idx_ai_usage_job ON ai_usage_log(job_id);
CREATE INDEX IF NOT EXISTS idx_ai_usage_cat ON ai_usage_log(category);
CREATE TABLE IF NOT EXISTS ai_pricing (
    provider TEXT NOT NULL, model TEXT NOT NULL,
    input_per_1k DOUBLE PRECISION NOT NULL,
    output_per_1k DOUBLE PRECISION NOT NULL,
    currency TEXT DEFAULT 'USD', updated TEXT DEFAULT '',
    updated_by TEXT DEFAULT '', PRIMARY KEY (provider, model)
);
CREATE TABLE IF NOT EXISTS ai_budgets (
    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    scope_type TEXT NOT NULL, scope_id TEXT DEFAULT '',
    period TEXT DEFAULT 'monthly', limit_cost DOUBLE PRECISION,
    limit_tokens INTEGER, action TEXT DEFAULT 'alert',
    updated_by TEXT DEFAULT '', updated_at TEXT NOT NULL,
    UNIQUE (scope_type, scope_id, period)
);
CREATE TABLE IF NOT EXISTS ai_budget_audit (
    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    scope_type TEXT, scope_id TEXT, period TEXT,
    old_value TEXT DEFAULT '', new_value TEXT DEFAULT '',
    actor TEXT DEFAULT '', created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_content_cache (
    fingerprint TEXT NOT NULL, purpose TEXT NOT NULL,
    provider TEXT DEFAULT '', model TEXT DEFAULT '',
    result_json TEXT NOT NULL, quality_state TEXT DEFAULT 'success',
    input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0,
    category TEXT DEFAULT '', created_at TEXT NOT NULL,
    PRIMARY KEY (fingerprint, purpose)
);
CREATE TABLE IF NOT EXISTS raw_evidence (
    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    category TEXT, source_id TEXT, url TEXT, content_hash TEXT,
    content_text TEXT, collected_at TEXT, metadata_json TEXT
);
CREATE TABLE IF NOT EXISTS field_provenance (
    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    opportunity_id TEXT, category TEXT, field TEXT, original_value TEXT,
    normalized_value TEXT, source_url TEXT, document TEXT,
    supporting_text TEXT, extraction_method TEXT,
    confidence DOUBLE PRECISION, state TEXT, collected_at TEXT
);
CREATE TABLE IF NOT EXISTS opportunity_source_refs (
    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    opportunity_id TEXT, category TEXT, source_id TEXT, source_url TEXT,
    authority_level INTEGER, collected_at TEXT
);
CREATE TABLE IF NOT EXISTS field_history (
    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    opportunity_id TEXT, category TEXT, field TEXT, old_value TEXT,
    new_value TEXT, source_url TEXT, reason TEXT, changed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_raw_evidence_hash
    ON raw_evidence (category, source_id, url, content_hash);
CREATE INDEX IF NOT EXISTS idx_provenance_opp
    ON field_provenance (opportunity_id, field);
"""

# Tables the runtime expects; used by scripts/db_check.py reporting.
RUNTIME_TABLES = (
    "users", "roles", "permissions", "user_roles", "role_permissions",
    "audit_log", "sources", "raw_records", "opportunities",
    "workflow_jobs", "workflow_items", "reviews", "export_batches",
    "export_items", "organization_aliases", "manual_alerts", "api_keys",
    "objects", "job_queue", "ocr_cache", "ai_usage_log", "ai_pricing",
    "ai_budgets", "ai_budget_audit", "ai_content_cache", "raw_evidence",
    "field_provenance", "opportunity_source_refs", "field_history",
)


class Store:
    """Thread-safe store: one connection per thread, either backend.

    PostgreSQL (URL argument, or ``DATABASE_URL`` when no argument) is the
    production backend. SQLite file databases use WAL + busy_timeout so
    concurrent waitress threads can read while one writes; ``:memory:``
    uses a uniquely named shared in-memory database so every thread sees
    the same data through its own connection. SQLite is an explicit
    dev/test fallback: it logs a warning, and under
    ``THE_SYSTEM_ENV=production`` it raises unless
    ``THE_SYSTEM_ALLOW_SQLITE=1``. No connection is shared across threads.
    """

    def __init__(self, path=None):
        if path is None:
            path = os.getenv("DATABASE_URL") or "opportunities.db"
        self._path = str(path).strip()
        self.is_postgres = is_postgres_url(self._path)
        self.backend = "postgresql" if self.is_postgres else "sqlite"
        self.dialect = self.backend
        self.database_url = self._path if self.is_postgres else None
        self._local = threading.local()
        self._memory_uri = None
        self._anchor = None
        if not self.is_postgres:
            production = os.getenv("THE_SYSTEM_ENV", "").strip().lower() \
                == "production"
            allow_sqlite = os.getenv("THE_SYSTEM_ALLOW_SQLITE", "") == "1"
            if production and not allow_sqlite:
                raise RuntimeError(
                    "THE_SYSTEM_ENV=production requires PostgreSQL: set "
                    "DATABASE_URL to the local PostgreSQL database, or set "
                    "THE_SYSTEM_ALLOW_SQLITE=1 to explicitly allow the "
                    "SQLite dev/test fallback")
            if self._path != ":memory:":
                logger.warning(
                    "Store using SQLite fallback at %s (DATABASE_URL %s); "
                    "SQLite is dev/test only — production must run on "
                    "PostgreSQL via DATABASE_URL",
                    self._path,
                    "set but an explicit SQLite path was given"
                    if os.getenv("DATABASE_URL") else "is not set")
            if self._path == ":memory:":
                self._memory_uri = \
                    f"file:the-system-{uuid.uuid4().hex}?mode=memory&cache=shared"
                # Anchor keeps the shared in-memory DB alive for the
                # Store's life.
                self._anchor = self._connect()
        self._migrate()

    def _connect(self):
        if self.is_postgres:
            return PostgresConnection(self._path)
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
        if self._anchor is not None:
            self._anchor.close()
            self._anchor = None

    def _migrate(self):
        if self.is_postgres:
            self.connection.executescript(_POSTGRES_DDL)
            self._ensure_opportunity_columns()
            self.connection.commit()
            return
        self._migrate_sqlite()

    def _ensure_opportunity_columns(self):
        """Columns added after the first schema, on either backend
        (idempotent; PRAGMA table_info is translated on PostgreSQL)."""
        existing = {r[1] for r in self.connection.execute(
            "PRAGMA table_info(opportunities)")}
        declarations = {
            "exported_at": "TEXT", "export_batch_id": "TEXT",
            "lifecycle": "TEXT DEFAULT 'new'", "source_url": "TEXT",
            "extracted_at": "TEXT", "adapter": "TEXT",
            "model_version": "TEXT", "raw_hash": "TEXT",
            "quality_issues": "TEXT DEFAULT ''",
            "decision_json": "TEXT DEFAULT '{}'",
            "title_org_key": "TEXT", "created_by": "INTEGER",
            "updated_by": "INTEGER", "amendment_of": "INTEGER",
        }
        if self.is_postgres:
            declarations.update({
                "exported_at": "TIMESTAMPTZ", "extracted_at": "TIMESTAMPTZ",
                "decision_json": "JSONB DEFAULT '{}'::jsonb",
                "created_by": "BIGINT", "updated_by": "BIGINT",
                "amendment_of": "BIGINT",
            })
        for column, decl in declarations.items():
            if column not in existing:
                self.connection.execute(
                    f"ALTER TABLE opportunities ADD COLUMN {column} {decl}")
        # Backfill the main-site duplicate key for pre-existing rows.
        for opp_id, title, org in self.connection.execute(
                "SELECT id, title, organization FROM opportunities"
                " WHERE title_org_key IS NULL").fetchall():
            key = title_org_key(title, org)
            if key:
                self.connection.execute(
                    "UPDATE opportunities SET title_org_key=? WHERE id=?",
                    (key, opp_id))
        for statement in (
                "CREATE UNIQUE INDEX IF NOT EXISTS"
                " opportunities_fingerprint_uidx ON opportunities(fingerprint)"
                " WHERE fingerprint IS NOT NULL AND fingerprint<>''",
                "CREATE UNIQUE INDEX IF NOT EXISTS"
                " opportunities_title_org_uidx"
                " ON opportunities(category, title_org_key)"
                " WHERE title_org_key IS NOT NULL AND title_org_key<>''"
                " AND amendment_of IS NULL"):
            try:
                self.connection.execute(statement)
            except Exception as error:
                # Pre-existing duplicates: surface loudly, keep the store
                # usable; deduplication is required before the DB-level
                # constraint can exist (infra.ensure_infra_schema raises).
                self.connection.rollback()
                logger.warning(
                    "could not create unique index (%s); existing "
                    "opportunities contain duplicates — deduplicate to "
                    "enable DB-level duplicate prevention", error)

    def _migrate_sqlite(self):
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
        # Append-only export / lifecycle / provenance columns (idempotent),
        # plus title_org_key + unique fingerprint/title-org indexes.
        self._ensure_opportunity_columns()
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
            CREATE TABLE IF NOT EXISTS ocr_cache (
                digest TEXT NOT NULL, provider TEXT NOT NULL,
                model TEXT NOT NULL DEFAULT '', result_text TEXT NOT NULL,
                created_at TEXT NOT NULL, PRIMARY KEY (digest, provider, model)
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
        if cursor.rowcount == 1 and cursor.lastrowid:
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
            opp_id, inserted = self._insert(
                category, row, amended_print, source, raw_id, reference,
                amendment_of=None, status=status)
            return opp_id, "amendment" if inserted else "duplicate"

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
        # Main-site duplicate key: same normalized title+organization in
        # this category is a duplicate even with a different URL/deadline.
        key = title_org_key(
            row.get(schema["title"], "") or row.get("Title (Arabic)", ""),
            row.get(schema["organization"], "")
            or row.get("Organization (Arabic)", ""))
        if key:
            same_title_org = self.connection.execute(
                "SELECT id FROM opportunities WHERE category=?"
                " AND title_org_key=? AND amendment_of IS NULL",
                (category, key)).fetchone()
            if same_title_org:
                return same_title_org["id"], "duplicate"
        opp_id, inserted = self._insert(
            category, row, print_, source, raw_id, reference, status=status)
        if not inserted:
            return opp_id, "duplicate"
        if provenance:
            self.connection.execute(
                """UPDATE opportunities SET source_url=?, extracted_at=?, adapter=?,
                     model_version=?, raw_hash=? WHERE id=?""",
                (provenance.get("source_url", ""), provenance.get("extracted_at", _now()),
                 provenance.get("adapter", ""), provenance.get("model_version", ""),
                 provenance.get("raw_hash", ""), opp_id))
            self.connection.commit()
        return opp_id, "inserted"

    @staticmethod
    def _is_unique_violation(error):
        if isinstance(error, sqlite3.IntegrityError):
            return True
        # psycopg UniqueViolation carries sqlstate 23505.
        return getattr(error, "sqlstate", None) == "23505" \
            or type(error).__name__ == "UniqueViolation"

    def _find_duplicate(self, category, print_, key):
        row = self.connection.execute(
            "SELECT id FROM opportunities WHERE fingerprint=?",
            (print_,)).fetchone()
        if row is None and key:
            row = self.connection.execute(
                "SELECT id FROM opportunities WHERE category=?"
                " AND title_org_key=? AND amendment_of IS NULL",
                (category, key)).fetchone()
        return row["id"] if row else None

    def _insert(self, category, row, print_, source, raw_id, reference, amendment_of=None, status="ready"):
        """Insert; returns (id, inserted). A unique fingerprint or
        (category, title+organization) conflict — including a concurrent
        inserter winning the race — returns the existing id with
        inserted=False instead of raising."""
        values = self._columns(category, row, source, reference)
        key = title_org_key(values[4], values[2])  # title, organization
        try:
            cursor = self.connection.execute(
                """INSERT INTO opportunities (category, fingerprint, title_org_key,
                     canonical_url, reference, organization, deadline, title, sector,
                     organization_type, country, city, source_id, publisher_type,
                     row_json, raw_id, amendment_of, status, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (category, print_, key, *values,
                 json.dumps(row, ensure_ascii=False), raw_id,
                 amendment_of, status, _now(), _now()),
            )
        except Exception as error:
            if not self._is_unique_violation(error):
                raise
            self.connection.rollback()
            existing_id = self._find_duplicate(category, print_, key)
            if existing_id is None:
                raise
            return existing_id, False
        opp_id = cursor.lastrowid
        self._index_fts(opp_id, category, row)
        self.connection.commit()
        return opp_id, True

    def _update(self, opp_id, category, row, source, raw_id, reference, status):
        values = self._columns(category, row, source, reference)
        key = title_org_key(values[4], values[2])
        self.connection.execute(
            """UPDATE opportunities SET canonical_url=?, reference=?, organization=?,
                 deadline=?, title=?, sector=?, organization_type=?, country=?, city=?,
                 source_id=?, publisher_type=?, row_json=?, raw_id=?, status=?,
                 title_org_key=?, updated_at=?
               WHERE id=?""",
            (*values, json.dumps(row, ensure_ascii=False), raw_id, status, key,
             _now(), opp_id),
        )
        if not self.is_postgres:
            self.connection.execute(
                "DELETE FROM opportunities_fts WHERE rowid=?", (opp_id,))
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
        if self.is_postgres:
            return  # search_vector is generated; search falls back to ILIKE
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
        if tokens and self.is_postgres:
            # No FTS5 on PostgreSQL: token OR-match over the searchable
            # text columns + the JSON row (ILIKE via the wrapper).
            token_clauses, token_params = [], []
            for token in tokens:
                token_clauses.append(
                    "(o.title LIKE ? OR o.organization LIKE ?"
                    " OR o.sector LIKE ? OR o.category LIKE ?"
                    " OR CAST(o.row_json AS TEXT) LIKE ?)")
                token_params += [f"%{token}%"] * 5
            sql = (f"SELECT o.* FROM opportunities o"
                   f" WHERE {' AND '.join(clauses)}"
                   f" AND ({' OR '.join(token_clauses)})"
                   " ORDER BY o.deadline='' , o.deadline, o.id DESC"
                   " LIMIT ? OFFSET ?")
            rows = self.connection.execute(
                sql, [*params, *token_params, limit, offset]).fetchall()
        elif tokens:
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
        raw = data.pop("row_json", None)
        data["row"] = raw if isinstance(raw, dict) else json.loads(raw or "{}")
        # search_vector (PostgreSQL generated tsvector) is not JSON-safe
        # API data; never leak it to callers.
        data.pop("search_vector", None)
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
