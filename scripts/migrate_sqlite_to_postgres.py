#!/usr/bin/env python3
"""Migrate the SQLite store to PostgreSQL without data loss (finding 12).

Copies sources, opportunities, raw_records, export_batches, export_items,
organization_aliases, manual_alerts, workflow_jobs->scan_jobs,
workflow_items->job_items, and (when present) the infra tables
users/user_roles/reviews/api_keys/objects/job_queue/audit_log.
Roles/permissions are seeded by the DDL; user_roles are translated by
role *name* so differing surrogate ids cannot mis-assign privileges.

Every insert is ``ON CONFLICT DO NOTHING`` (idempotent re-runs), and each
source row is verified present in the target afterwards: a row that
conflicted and is absent (e.g. duplicate title+organization under the new
unique index) is reported as data loss and the CLI exits 2 — never
silently dropped.

Usage:
    DATABASE_URL=postgresql://... python scripts/migrate_sqlite_to_postgres.py \
        --sqlite opportunities.db --init
Requires psycopg (parent adds ``psycopg[binary]`` to requirements.txt).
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

# (sqlite table, postgres table, primary-key columns in postgres)
TABLES = [
    ("users", "users", ("id",)),
    ("user_roles", "user_roles", ("user_id", "role_id")),
    ("sources", "sources", ("category", "source_id")),
    ("raw_records", "raw_records", ("id",)),
    ("opportunities", "opportunities", ("id",)),
    ("workflow_jobs", "scan_jobs", ("job_id",)),
    ("workflow_items", "job_items", ("id",)),
    ("reviews", "reviews", ("id",)),
    ("export_batches", "export_batches", ("batch_id",)),
    ("export_items", "export_items", ("batch_id", "opportunity_id")),
    ("organization_aliases", "organization_aliases", ("normalized_alias",)),
    ("manual_alerts", "manual_alerts", ("id",)),
    ("api_keys", "api_keys", ("id",)),
    ("objects", "objects", ("id",)),
    ("job_queue", "job_queue", ("id",)),
    ("audit_log", "audit_log", ("id",)),
]
BOOLEAN_COLUMNS = {"enabled", "override", "resolved", "is_active", "volume_anomaly"}
JSON_COLUMNS = {"row_json", "raw_json", "decision_json", "changes_json",
                "report_json", "reasons_json", "payload_json", "result_json",
                "details_json", "metadata_json"}
TIMESTAMP_COLUMNS = {"created_at", "updated_at", "fetched_at", "exported_at",
                     "extracted_at", "last_scan_at", "last_success_at",
                     "last_login_at", "available_at", "lease_expires_at",
                     "heartbeat_at", "completed_at"}
# Nullable FK columns: nulled (and counted) when the referenced row is absent.
NULLABLE_FKS = {
    "created_by": "users", "updated_by": "users", "actor_user_id": "users",
    "raw_id": "raw_records", "opportunity_id": "opportunities",
}
# Required FK columns: row is reported missing when the parent is absent.
REQUIRED_FKS = {
    ("job_items", "job_id"): ("scan_jobs", "job_id"),
    ("export_items", "batch_id"): ("export_batches", "batch_id"),
    ("user_roles", "user_id"): ("users", "id"),
    ("user_roles", "role_id"): ("roles", "id"),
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
        pg.connection.rollback()
        return set()


def migrate(sqlite_path, pg, *, apply_ddl=False):
    """Copy SQLite -> PostgreSQL via an open psycopg connection/cursor.

    ``pg`` may be a psycopg connection. Returns a report dict; ``ok`` is
    False when any source row is missing from the target afterwards."""
    from infra import title_org_key

    conn = pg.connection if hasattr(pg, "connection") else pg
    if apply_ddl:
        conn.execute(DDL_PATH.read_text(encoding="utf-8"))
        conn.commit()
    source = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    source.row_factory = sqlite3.Row
    source_tables = {r[0] for r in source.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    report = {"sqlite": str(sqlite_path), "tables": {}, "ok": True,
              "data_loss": []}
    deferred_updates = []  # (table, pk_cols, pk_values, column, value)

    # Role id translation by name (DDL seeds roles/permissions).
    role_id_map = {}
    if "roles" in source_tables:
        target_roles = {name: rid for rid, name in
                        conn.execute("SELECT id, name FROM roles")}
        for rid, name in source.execute("SELECT id, name FROM roles"):
            if name in target_roles:
                role_id_map[rid] = target_roles[name]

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
            if src_table == "user_roles":
                if row.get("role_id") not in role_id_map:
                    stats["missing"] += 1
                    report["data_loss"].append(
                        {"table": dst_table, "row": row,
                         "reason": "role name not found in target"})
                    continue
                row = {**row, "role_id": role_id_map[row["role_id"]]}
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
                if (column in NULLABLE_FKS and value is not None
                        and not fk_exists(NULLABLE_FKS[column], value)):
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
                if "id" in pk_cols and (dst_table, "id") in fk_cache:
                    fk_cache[(dst_table, "id")].add(row.get("id"))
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
        report["tables"][dst_table] = stats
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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sqlite", default=os.getenv("OPPORTUNITIES_DB",
                                                       "opportunities.db"))
    parser.add_argument("--database-url", default=os.getenv("DATABASE_URL", ""))
    parser.add_argument("--init", action="store_true",
                        help="apply migrations/postgres/001_init.sql first")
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
