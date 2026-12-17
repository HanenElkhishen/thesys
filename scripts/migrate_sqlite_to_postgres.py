#!/usr/bin/env python3
"""Migrate the SQLite store to PostgreSQL without data loss (finding 12).

Copies every runtime table: users/roles/permissions/user_roles/
role_permissions/audit_log, sources, raw_records, opportunities,
workflow_jobs, workflow_items, reviews, export_batches, export_items,
organization_aliases, manual_alerts, api_keys, objects, job_queue,
ocr_cache, AI usage/pricing/budgets/cache, and evidence/provenance.
Any other SQLite table (coordinator modules) is copied generically when
a same-named PostgreSQL table exists, and reported as data loss when it
does not — never silently dropped. Roles/permissions are matched by
*name* (seeded by the DDL) so differing surrogate ids cannot mis-assign
privileges; user_roles/role_permissions are translated through the name
maps. Primary keys/ids are preserved.

Every insert is ``ON CONFLICT DO NOTHING`` (idempotent re-runs), and each
source row is verified present in the target afterwards: a row that
conflicted and is absent (e.g. duplicate title+organization under the new
unique index) is reported in ``data_loss`` and the CLI exits 2. The
report carries per-table source/inserted/already_present/missing counts
plus the target row count after migration.

Usage:
    DATABASE_URL=postgresql://... python scripts/migrate_sqlite_to_postgres.py \
        --sqlite opportunities.db --init
Requires psycopg (in requirements.txt).
"""
import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

DDL_PATH = REPO_ROOT / "migrations" / "postgres" / "001_init.sql"
MIGRATIONS_DIR = REPO_ROOT / "migrations" / "postgres"

# (sqlite table, postgres table, primary-key columns in postgres)
# Parents before children so FK existence checks see migrated rows.
# roles/permissions are handled specially (matched by name, see migrate()).
TABLES = [
    ("users", "users", ("id",)),
    ("user_roles", "user_roles", ("user_id", "role_id")),
    ("role_permissions", "role_permissions", ("role_id", "permission_id")),
    ("sources", "sources", ("category", "source_id")),
    ("raw_records", "raw_records", ("id",)),
    ("opportunities", "opportunities", ("id",)),
    ("workflow_jobs", "workflow_jobs", ("job_id",)),
    ("workflow_items", "workflow_items", ("id",)),
    ("reviews", "reviews", ("id",)),
    ("export_batches", "export_batches", ("batch_id",)),
    ("export_items", "export_items", ("batch_id", "opportunity_id")),
    ("organization_aliases", "organization_aliases", ("normalized_alias",)),
    ("manual_alerts", "manual_alerts", ("id",)),
    ("api_keys", "api_keys", ("id",)),
    ("objects", "objects", ("id",)),
    ("job_queue", "job_queue", ("id",)),
    ("audit_log", "audit_log", ("id",)),
    ("ocr_cache", "ocr_cache", ("digest", "provider", "model")),
    ("ai_usage_log", "ai_usage_log", ("id",)),
    ("ai_pricing", "ai_pricing", ("provider", "model")),
    ("ai_budgets", "ai_budgets", ("id",)),
    ("ai_budget_audit", "ai_budget_audit", ("id",)),
    ("ai_content_cache", "ai_content_cache", ("fingerprint", "purpose")),
    ("raw_evidence", "raw_evidence", ("id",)),
    ("field_provenance", "field_provenance", ("id",)),
    ("opportunity_source_refs", "opportunity_source_refs", ("id",)),
    ("field_history", "field_history", ("id",)),
]
# SQLite-internal / derived tables that are never migrated.
SKIP_TABLES = {"sqlite_sequence"}
BOOLEAN_COLUMNS = {"enabled", "override", "resolved", "is_active", "volume_anomaly"}
JSON_COLUMNS = {"row_json", "raw_json", "decision_json", "changes_json",
                "report_json", "reasons_json", "payload_json", "result_json",
                "details_json", "metadata_json"}
TIMESTAMP_COLUMNS = {"created_at", "updated_at", "fetched_at", "exported_at",
                     "extracted_at", "last_scan_at", "last_success_at",
                     "last_login_at", "available_at", "lease_expires_at",
                     "heartbeat_at", "completed_at"}
# Nullable FK columns: nulled (and counted) when the referenced row is
# absent. Keyed by (table, column): a same-named TEXT column elsewhere
# (evidence/ai_usage opportunity_id) is not an FK and must not be nulled.
# created_by/updated_by are user FKs on every table that has them.
NULLABLE_FKS = {
    ("audit_log", "actor_user_id"): "users",
    ("opportunities", "raw_id"): "raw_records",
    ("workflow_items", "opportunity_id"): "opportunities",
    ("manual_alerts", "opportunity_id"): "opportunities",
    ("reviews", "opportunity_id"): "opportunities",
    ("export_items", "opportunity_id"): "opportunities",
}
# Required FK columns: row is reported missing when the parent is absent.
REQUIRED_FKS = {
    ("workflow_items", "job_id"): ("workflow_jobs", "job_id"),
    ("export_items", "batch_id"): ("export_batches", "batch_id"),
    ("user_roles", "user_id"): ("users", "id"),
    ("user_roles", "role_id"): ("roles", "id"),
    ("role_permissions", "role_id"): ("roles", "id"),
    ("role_permissions", "permission_id"): ("permissions", "id"),
}
# Columns deferred to a post-insert UPDATE (self references).
DEFERRED = {("users", "created_by"), ("users", "updated_by"),
            ("opportunities", "amendment_of")}


def _convert(column, value):
    if value is None:
        return None
    if column in BOOLEAN_COLUMNS:
        return bool(value)
    if column in JSON_COLUMNS:
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False)
        try:
            json.loads(value)
            return value
        except (ValueError, TypeError):
            return json.dumps({"_unparsed": str(value)}, ensure_ascii=False)
    if column in TIMESTAMP_COLUMNS and value == "":
        return None
    return value


def _target_columns(pg, table):
    """{column: has_default} for the target table."""
    rows = pg.execute(
        "SELECT column_name, column_default FROM information_schema.columns"
        " WHERE table_schema='public' AND table_name=%s", (table,)).fetchall()
    return {r[0]: r[1] is not None for r in rows}


def _existing_ids(pg, table, column="id"):
    try:
        return {r[0] for r in pg.execute(f'SELECT "{column}" FROM "{table}"')}
    except Exception:
        try:
            pg.rollback()
        except Exception:
            pass
        return set()


def migrate(sqlite_path, pg, *, apply_ddl=False):
    """Copy SQLite -> PostgreSQL via an open psycopg connection.

    ``pg`` may be a psycopg connection or a store.PostgresConnection
    wrapper. Returns a report dict; ``ok`` is False when any source row
    is missing from the target afterwards (see ``data_loss``)."""
    from infra import title_org_key

    conn = getattr(pg, "raw_connection", None) or pg
    if apply_ddl:
        for ddl_file in sorted(MIGRATIONS_DIR.glob("*.sql")):
            conn.execute(ddl_file.read_text(encoding="utf-8"))
            conn.commit()
    source = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    source.row_factory = sqlite3.Row
    source_tables = {r[0] for r in source.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    report = {"sqlite": str(sqlite_path), "tables": {}, "ok": True,
              "data_loss": [], "unmapped_tables": []}
    deferred_updates = []  # (table, pk_cols, pk_values, column, value)

    # Roles/permissions first, matched by name: seeded rows keep their
    # target ids, custom rows are inserted; id maps translate the joins.
    id_maps = {}
    for table in ("roles", "permissions"):
        id_maps[table] = {}
        if table not in source_tables:
            report["tables"][table] = {"skipped": "absent in sqlite"}
            continue
        rows = [dict(r) for r in source.execute(f'SELECT * FROM "{table}"')]
        stats = {"source": len(rows), "inserted": 0, "already_present": 0,
                 "missing": 0, "fk_nulled": 0}
        for row in rows:
            inserted = conn.execute(
                f'INSERT INTO "{table}" (name, description)'
                " VALUES (%s, %s) ON CONFLICT (name) DO NOTHING"
                " RETURNING id",
                (row.get("name"), row.get("description") or "")).fetchone()
            target_id = inserted[0] if inserted else conn.execute(
                f'SELECT id FROM "{table}" WHERE name=%s',
                (row.get("name"),)).fetchone()[0]
            id_maps[table][row.get("id")] = target_id
            stats["inserted" if inserted else "already_present"] += 1
        stats["verified_present"] = stats["inserted"] + stats["already_present"]
        stats["target_count"] = conn.execute(
            f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
        report["tables"][table] = stats
        conn.commit()
    role_id_map = id_maps["roles"]
    permission_id_map = id_maps["permissions"]

    fk_cache = {}
    def fk_exists(table, value, column="id"):
        key = (table, column)
        if key not in fk_cache:
            fk_cache[key] = _existing_ids(conn, table, column)
        return value in fk_cache[key]

    for src_table, dst_table, pk_cols in TABLES:
        if src_table not in source_tables:
            report["tables"][dst_table] = {"skipped": "absent in sqlite"}
            continue
        rows = [dict(r) for r in source.execute(f'SELECT * FROM "{src_table}"')]
        target_cols = _target_columns(conn, dst_table)
        stats = {"source": len(rows), "inserted": 0, "already_present": 0,
                 "missing": 0, "fk_nulled": 0}
        for row in rows:
            if src_table in ("user_roles", "role_permissions"):
                translated = dict(row)
                unmapped = False
                for column, mapping in (("role_id", role_id_map),
                                        ("permission_id", permission_id_map)):
                    if column in translated:
                        if translated[column] not in mapping:
                            unmapped = True
                        else:
                            translated[column] = mapping[translated[column]]
                if unmapped:
                    stats["missing"] += 1
                    report["data_loss"].append(
                        {"table": dst_table, "row": row,
                         "reason": "role/permission name not found in target"})
                    continue
                row = translated
            if dst_table == "opportunities" and not row.get("title_org_key"):
                row["title_org_key"] = title_org_key(
                    row.get("title"), row.get("organization"))
            required_missing = [
                col for (tbl, col), (ref_table, ref_col) in REQUIRED_FKS.items()
                if tbl == dst_table and row.get(col) is not None
                and not fk_exists(ref_table, row[col], ref_col)]
            if required_missing:
                stats["missing"] += 1
                report["data_loss"].append(
                    {"table": dst_table, "row": row,
                     "reason": f"required parent absent for {required_missing}"})
                continue
            values = {}
            for column, value in row.items():
                if column not in target_cols or (dst_table, column) in DEFERRED:
                    if (dst_table, column) in DEFERRED and value is not None:
                        deferred_updates.append(
                            (dst_table, pk_cols,
                             tuple(row.get(c) for c in pk_cols), column, value))
                    continue
                fk_table = NULLABLE_FKS.get((dst_table, column)) or (
                    "users" if column in ("created_by", "updated_by")
                    else None)
                if (fk_table and value is not None
                        and not fk_exists(fk_table, value)):
                    # export_items.opportunity_id is part of the PK: cannot null.
                    if column in pk_cols:
                        values = None
                        break
                    stats["fk_nulled"] += 1
                    value = None
                converted = _convert(column, value)
                # SQLite NULL -> let the Postgres DEFAULT apply instead of
                # violating NOT NULL (primary keys are never omitted).
                if converted is None and target_cols.get(column) \
                        and column not in pk_cols:
                    continue
                values[column] = converted
            if values is None:
                stats["missing"] += 1
                report["data_loss"].append(
                    {"table": dst_table, "row": row,
                     "reason": "referenced opportunity absent in target"})
                continue
            columns = sorted(values)
            sql = (f'INSERT INTO "{dst_table}" ({", ".join(columns)})'
                   f' VALUES ({", ".join(["%s"] * len(columns))})'
                   f' ON CONFLICT DO NOTHING RETURNING {", ".join(pk_cols)}')
            inserted = conn.execute(sql, [values[c] for c in columns]).fetchone()
            if inserted:
                stats["inserted"] += 1
                for pk_col in pk_cols:
                    if (dst_table, pk_col) in fk_cache:
                        fk_cache[(dst_table, pk_col)].add(row.get(pk_col))
            else:
                where = " AND ".join(f'"{c}" IS NOT DISTINCT FROM %s'
                                      for c in pk_cols)
                present = conn.execute(
                    f'SELECT 1 FROM "{dst_table}" WHERE {where}',
                    [row.get(c) for c in pk_cols]).fetchone()
                if present:
                    stats["already_present"] += 1
                else:
                    stats["missing"] += 1
                    report["data_loss"].append(
                        {"table": dst_table,
                         "pk": {c: row.get(c) for c in pk_cols},
                         "reason": "conflict with a different existing row "
                                   "(unique constraint); row not migrated"})
        stats["verified_present"] = stats["inserted"] + stats["already_present"]
        try:
            stats["target_count"] = conn.execute(
                f'SELECT COUNT(*) FROM "{dst_table}"').fetchone()[0]
        except Exception:
            conn.rollback()
            stats["target_count"] = None
        report["tables"][dst_table] = stats
        if stats["missing"]:
            report["ok"] = False
        conn.commit()

    # Backward-compatible report aliases (pre-Phase-2 names).
    for current, legacy in (("workflow_jobs", "scan_jobs"),
                            ("workflow_items", "job_items")):
        if current in report["tables"]:
            report["tables"].setdefault(legacy, report["tables"][current])

    # Any other SQLite table (coordinator modules): copy generically when
    # a same-named PostgreSQL table exists; otherwise report data loss.
    known = {src for src, _, _ in TABLES} | {"roles", "permissions"}
    for src_table in sorted(source_tables - known - SKIP_TABLES):
        if src_table.endswith("_fts") or "_fts_" in src_table:
            continue  # derived FTS index, rebuilt by search fallback
        rows = [dict(r) for r in source.execute(f'SELECT * FROM "{src_table}"')]
        target_cols = _target_columns(conn, src_table)
        if not target_cols:
            report["unmapped_tables"].append(src_table)
            report["tables"][src_table] = {
                "source": len(rows), "inserted": 0, "already_present": 0,
                "missing": len(rows), "fk_nulled": 0,
                "verified_present": 0, "target_count": None}
            if rows:
                report["ok"] = False
                report["data_loss"].append(
                    {"table": src_table, "rows": len(rows),
                     "reason": "no same-named PostgreSQL table; create it "
                               "(migration or coordinator ensure) and re-run"})
            continue
        stats = {"source": len(rows), "inserted": 0, "already_present": 0,
                 "missing": 0, "fk_nulled": 0}
        for row in rows:
            values = {c: _convert(c, v) for c, v in row.items()
                      if c in target_cols}
            columns = sorted(values)
            inserted = conn.execute(
                f'INSERT INTO "{src_table}" ({", ".join(columns)})'
                f' VALUES ({", ".join(["%s"] * len(columns))})'
                " ON CONFLICT DO NOTHING RETURNING *",
                [values[c] for c in columns]).fetchone()
            if inserted:
                stats["inserted"] += 1
                continue
            where = " AND ".join(f'"{c}" IS NOT DISTINCT FROM %s'
                                  for c in columns)
            present = conn.execute(
                f'SELECT 1 FROM "{src_table}" WHERE {where}',
                [values[c] for c in columns]).fetchone()
            if present:
                stats["already_present"] += 1
            else:
                stats["missing"] += 1
                report["data_loss"].append(
                    {"table": src_table, "row": row,
                     "reason": "conflict with a different existing row "
                               "(unique constraint); row not migrated"})
        stats["verified_present"] = stats["inserted"] + stats["already_present"]
        stats["target_count"] = conn.execute(
            f'SELECT COUNT(*) FROM "{src_table}"').fetchone()[0]
        report["tables"][src_table] = stats
        if stats["missing"]:
            report["ok"] = False
        conn.commit()

    # Deferred self-references (users.created_by, opportunities.amendment_of).
    for table, pk_cols, pk_values, column, value in deferred_updates:
        where = " AND ".join(f'"{c}" IS NOT DISTINCT FROM %s' for c in pk_cols)
        conn.execute(
            f'UPDATE "{table}" SET "{column}"=%s WHERE {where}'
            f' AND EXISTS (SELECT 1 FROM "{table}" t WHERE t.id=%s)',
            [value, *pk_values, value])
    conn.commit()

    # Reset identity sequences past migrated ids.
    for _, dst_table, pk_cols in TABLES:
        # job_queue.id is TEXT (uuid); only identity columns have sequences.
        if pk_cols == ("id",) and dst_table != "job_queue":
            conn.execute(
                "SELECT setval(pg_get_serial_sequence(%s,'id'),"
                " COALESCE((SELECT MAX(id) FROM " + dst_table + "),1),"
                " EXISTS (SELECT 1 FROM " + dst_table + "))"
                " WHERE pg_get_serial_sequence(%s,'id') IS NOT NULL",
                (dst_table, dst_table))
    conn.commit()
    source.close()
    return report


def _load_env():
    env_file = REPO_ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip())


def main(argv=None):
    _load_env()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sqlite", default=os.getenv("OPPORTUNITIES_DB",
                                                       "opportunities.db"))
    parser.add_argument("--database-url", default=os.getenv("DATABASE_URL", ""))
    parser.add_argument("--init", action="store_true",
                        help="apply migrations/postgres/*.sql first")
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("DATABASE_URL (or --database-url) is required")
    try:
        import psycopg
    except ImportError:
        print("psycopg is not installed; add psycopg[binary] to requirements",
              file=sys.stderr)
        return 2
    with psycopg.connect(args.database_url) as conn:
        report = migrate(args.sqlite, conn, apply_ddl=args.init)
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    if not report["ok"]:
        print("DATA LOSS: some rows were not migrated (see data_loss above)",
              file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
