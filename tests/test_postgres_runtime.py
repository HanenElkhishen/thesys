"""Phase 2 runtime tests: PostgreSQL backend (ephemeral pgserver),
SQLite dev/test fallback guards, concurrent duplicate prevention,
restart/lease resume, sqlite->Postgres migration, backup/restore.

PostgreSQL tests skip with an explicit reason when pgserver/psycopg are
unavailable or the ephemeral server cannot start; they never fake a pass.
"""
import importlib.util
import logging
import os
import shutil
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest

import infra
from registry import Source
from schemas import empty_row
from store import RUNTIME_TABLES, Store, connect_database

REPO = Path(__file__).resolve().parent.parent


# --------------------------------------------------------------------------
# Ephemeral PostgreSQL (one server per module, one database per test)
# --------------------------------------------------------------------------
@pytest.fixture(scope="module")
def pg_server():
    pgserver = pytest.importorskip(
        "pgserver", reason="pgserver not installed; PostgreSQL runtime untested")
    pytest.importorskip(
        "psycopg", reason="psycopg not installed; PostgreSQL runtime untested")
    # pgdata under the repo, not /tmp: the VM's /tmp tmpfs is small (512M)
    # and initdb fails there once parallel work fills it. Cleaned up after.
    import shutil
    import tempfile
    base = Path(tempfile.mkdtemp(prefix=".pgtest-", dir=REPO))
    try:
        server = pgserver.get_server(base / "pgdata")
    except Exception as exc:
        shutil.rmtree(base, ignore_errors=True)
        pytest.skip(f"pgserver installed but server failed to start: {exc}")
    yield server
    server.cleanup()
    import time
    for _ in range(10):
        shutil.rmtree(base, ignore_errors=True)
        if not base.exists():
            break
        time.sleep(0.5)


@pytest.fixture()
def pg_url(pg_server):
    import psycopg
    base = pg_server.get_uri()
    db_name = f"test_{uuid.uuid4().hex[:16]}"
    with psycopg.connect(base, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{db_name}"')
    parts = urlsplit(base)
    url = urlunsplit((parts.scheme, parts.netloc, f"/{db_name}",
                      parts.query, ""))
    yield url
    with psycopg.connect(base, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')


def make_source(category="tenders"):
    return Source(id="SRC-PG", name="PG Source", category=category,
                  url="https://example.org", adapter="html_listing")


def make_row(title="Tender Pumps", org="Example Authority",
             url="https://example.org/1", deadline="2027-02-01"):
    row = empty_row("tenders")
    row.update({"Tender Title(required)": title, "Organization": org,
                "Description": "Supply of water pumps",
                "Deadline": deadline, "Deadline Type": "Fixed Date",
                "Tender URL": url, "Sectors": "Technology",
                "Eligible Applicant Category": "Company"})
    return row


# --------------------------------------------------------------------------
# SQLite fallback guards (no PostgreSQL needed)
# --------------------------------------------------------------------------
def test_sqlite_fallback_warns_and_production_guard(tmp_path, monkeypatch,
                                                    caplog):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("THE_SYSTEM_ENV", raising=False)
    with caplog.at_level(logging.WARNING, logger="store"):
        store = Store(str(tmp_path / "dev.db"))
    assert store.backend == "sqlite" and not store.is_postgres
    assert "SQLite fallback" in caplog.text
    assert "DATABASE_URL" in caplog.text

    monkeypatch.setenv("THE_SYSTEM_ENV", "production")
    monkeypatch.delenv("THE_SYSTEM_ALLOW_SQLITE", raising=False)
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        Store(str(tmp_path / "prod.db"))
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        Store(":memory:")
    monkeypatch.setenv("THE_SYSTEM_ALLOW_SQLITE", "1")
    assert Store(":memory:").backend == "sqlite"


def test_store_none_uses_database_url_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", str(tmp_path / "from-env.db"))
    store = Store()
    assert store.backend == "sqlite"
    assert (tmp_path / "from-env.db").exists()


# --------------------------------------------------------------------------
# PostgreSQL runtime
# --------------------------------------------------------------------------
def test_postgres_all_runtime_tables_and_ddl_sync(pg_url):
    store = Store(pg_url)
    assert store.backend == "postgresql" and store.is_postgres
    existing = {r[0] for r in store.connection.execute(
        "SELECT table_name FROM information_schema.tables"
        " WHERE table_schema='public'")}
    assert set(RUNTIME_TABLES) <= existing
    # Embedded DDL and migrations/postgres/001_init.sql define the same set.
    import re
    ddl = (REPO / "migrations" / "postgres" / "001_init.sql").read_text(
        encoding="utf-8")
    ddl_tables = set(re.findall(
        r"CREATE TABLE IF NOT EXISTS (\w+)", ddl))
    assert ddl_tables == set(RUNTIME_TABLES)
    # RBAC seeded by Store init alone (login bootstrap can proceed).
    roles = {r[0] for r in store.connection.execute("SELECT name FROM roles")}
    assert roles == {"admin", "operator", "viewer"}
    assert infra.needs_bootstrap(store.connection)


def test_postgres_store_none_uses_database_url(pg_url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", pg_url)
    store = Store()
    assert store.is_postgres
    assert store.counts() == []


def test_postgres_store_roundtrip(pg_url):
    store = Store(pg_url)
    source = make_source()
    store.upsert_source(source, status="ok", count=5)
    sources = store.list_sources("tenders")
    assert sources[0]["enabled"] == 1 and sources[0]["last_count"] == 5
    assert sources[0]["success_count"] == 1

    from extractors import RawRecord
    record = RawRecord(title="Tender Pumps", url="https://example.org/1")
    raw_id = store.add_raw("tenders", source.id, record)
    assert store.add_raw("tenders", source.id, record) == raw_id

    opp_id, action = store.upsert_opportunity(
        "tenders", make_row(), source=source, raw_id=raw_id,
        status="auto_approved",
        provenance={"source_url": "https://example.org/1",
                    "adapter": "html_listing"})
    assert action == "inserted"
    again_id, action = store.upsert_opportunity(
        "tenders", make_row(), source=source)
    assert (again_id, action) == (opp_id, "duplicate")
    # Same title+organization, different URL/deadline: main-site duplicate.
    other_id, action = store.upsert_opportunity(
        "tenders", make_row(url="https://example.org/2",
                            deadline="2028-01-01"), source=source)
    assert (other_id, action) == (opp_id, "duplicate")

    found = store.search("pumps", category="tenders")
    assert [r["id"] for r in found] == [opp_id]
    assert found[0]["row"]["Tender Title(required)"] == "Tender Pumps"
    assert "search_vector" not in found[0]
    assert store.search("nonexistenttoken") == []

    candidates = store.export_candidates("tenders")
    assert [c["id"] for c in candidates] == [opp_id]
    store.record_export_batch("batch-1", "tenders", "xlsx", [opp_id],
                              "checksum", override=False)
    assert store.export_candidates("tenders") == []
    ledger = store.export_ledger("tenders")
    assert ledger[0]["record_ids"] == [opp_id]
    assert ledger[0]["override"] == 0

    store.register_organization("Example Authority", aliases=["Ex Authority"])
    store.register_organization("Example Authority v2",
                                aliases=["Ex Authority"])
    assert store.canonical_organization("Ex Authority") == \
        "Example Authority v2"

    store.connection.execute(
        "INSERT INTO manual_alerts (opportunity_id, category, changes_json,"
        " evidence, created_at) VALUES (?,?,?,?,?)",
        (opp_id, "tenders", '{"Deadline": ["2027-02-01", "2027-03-01"]}',
         "https://example.org/1", datetime.now(timezone.utc).isoformat()))
    store.connection.commit()
    alerts = store.manual_alerts()
    assert alerts[0]["changes"]["Deadline"][1] == "2027-03-01"
    assert alerts[0]["resolved"] == 0
    store.resolve_alert(alerts[0]["id"])
    assert store.manual_alerts() == []

    assert store.expire_past_deadlines(today="2027-03-01") == 1
    assert store.counts() == [
        {"category": "tenders", "status": "auto_approved", "n": 1}]


def test_postgres_infra_login_rbac_queue_objects(pg_url, monkeypatch, tmp_path):
    store = Store(pg_url)
    conn = infra.ensure_infra_schema(store.connection)
    admin = infra.bootstrap_admin(conn, "boss", "correct horse battery")
    assert admin["roles"] == ["admin"] and admin["is_active"] is True
    assert not infra.needs_bootstrap(conn)
    assert infra.authenticate(conn, "boss", "correct horse battery")["id"] \
        == admin["id"]
    assert infra.authenticate(conn, "boss", "wrong password") is None
    viewer = infra.create_user(conn, "view1", "viewer-password")
    assert infra.has_permission(conn, viewer["id"], "opportunities:read")
    assert not infra.has_permission(conn, viewer["id"], "users:manage")
    infra.assign_role(conn, viewer["id"], "operator",
                      actor_user_id=admin["id"])
    assert infra.has_permission(conn, viewer["id"], "scans:run")
    infra.set_user_active(conn, viewer["id"], False,
                          actor_user_id=admin["id"])
    assert infra.authenticate(conn, "view1", "viewer-password") is None
    with pytest.raises(ValueError):
        infra.create_user(conn, "boss", "duplicate-password")

    monkeypatch.setenv(infra.MASTER_KEY_ENV, infra.generate_master_key())
    keys = infra.ApiKeyStore(conn)
    keys.set_key("user", admin["id"], "gemini", "sk-test-1234567890")
    assert keys.get_key("user", admin["id"], "gemini") == "sk-test-1234567890"

    storage = infra.LocalObjectStorage(tmp_path / "objects", conn=conn)
    put = storage.put(b"notice-bytes", original_name="scan.png")
    assert infra.object_metadata(conn, put["object_key"])["size_bytes"] == 12

    job, created = infra.enqueue(conn, "scan", {"s": 1},
                                 idempotency_key="scan:1")
    dupe, created_again = infra.enqueue(conn, "scan", {"s": 1},
                                        idempotency_key="scan:1")
    assert created and not created_again and dupe["id"] == job["id"]
    claimed = infra.claim(conn, "worker-a", lease_seconds=60)
    assert claimed["payload"] == {"s": 1}
    assert infra.claim(conn, "worker-b") is None
    assert infra.complete(conn, job["id"], "worker-a", {"records": 2})
    assert infra.get_job(conn, job["id"])["result"] == {"records": 2}

    opp_id, inserted = infra.insert_opportunity_unique(
        conn, category="tenders", title="مناقصة توريد",
        organization="شركة المياه", fingerprint="fp-pg-1")
    assert inserted
    dupe_id, inserted = infra.insert_opportunity_unique(
        conn, category="tenders", title="مناقصه توريد",
        organization="شركه المياه", fingerprint="fp-pg-2")
    assert not inserted and dupe_id == opp_id


def test_postgres_workflow_providers_usage_evidence(pg_url):
    import providers
    import quality_pipeline
    import usage
    import workflow

    store = Store(pg_url)
    job_id = workflow.create_job(store, "tenders", "single",
                                 "https://example.org/1")
    store.connection.execute(
        "INSERT INTO workflow_items (job_id, title, organization, deadline,"
        " url, status, reasons_json, row_json, retry_kind, retry_ref,"
        " retry_blob, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (job_id, "T", "Org", "2027-01-01", "https://example.org/1",
         "failed", '["boom"]', "{}", "file", "x.pdf", b"\x00\x01bytes",
         datetime.now(timezone.utc).isoformat()))
    store.connection.commit()
    snapshot = workflow.job_snapshot(store, job_id)
    assert snapshot["counts"]["failed"] == 1
    assert snapshot["items"][0]["reasons"] == ["boom"]
    blob = store.connection.execute(
        "SELECT retry_blob FROM workflow_items WHERE job_id=?",
        (job_id,)).fetchone()[0]
    assert blob == b"\x00\x01bytes"

    conn = store.connection
    providers.cache_put(conn, "digest1", "gemini", "model1", "نص مستخرج")
    providers.cache_put(conn, "digest1", "gemini", "model1", "نص محدّث")
    assert providers.cache_get(conn, "digest1", "gemini", "model1") == \
        "نص محدّث"

    # Coordinator modules create their own tables through the wrapper.
    usage.ensure_usage_tables(conn)
    usage.set_pricing(conn, "gemini", "custom-model", 0.002, 0.004)
    usage.set_pricing(conn, "gemini", "custom-model", 0.003, 0.005)
    assert usage.get_pricing(conn, "gemini", "custom-model")[
        "input_per_1k"] == pytest.approx(0.003)
    usage.cache_put(conn, "fp1", "ocr", {"a": 1}, quality_state="verified")
    assert usage.cache_get(conn, "fp1", "ocr")["result"] == {"a": 1}
    usage.set_budget(conn, "system", "", limit_cost=10.0)
    usage.set_budget(conn, "system", "", limit_cost=20.0)

    evidence_id = quality_pipeline.record_raw_evidence(
        conn, "tenders", "SRC-PG", "https://example.org/1", "hello evidence")
    assert evidence_id
    assert quality_pipeline.record_raw_evidence(
        conn, "tenders", "SRC-PG", "https://example.org/1",
        "hello evidence") == evidence_id
    provenance_id = quality_pipeline.record_field_provenance(
        conn, "42", "tenders", "Deadline", "2027-02-01")
    assert provenance_id
    assert quality_pipeline.get_provenance(conn, "42")[0]["field"] == "Deadline"


def test_postgres_wrapper_translation_units(pg_url):
    store = Store(pg_url)
    conn = store.connection
    columns = {r[1] for r in conn.execute("PRAGMA table_info(opportunities)")}
    assert {"fingerprint", "title_org_key", "row_json"} <= columns
    conn.execute("PRAGMA foreign_keys=ON")  # no-op, must not raise
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS generic_thing (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT,
            payload BLOB, score REAL, active BOOLEAN DEFAULT 1,
            UNIQUE (name));
    """)
    conn.commit()
    cursor = conn.execute(
        "INSERT INTO generic_thing (name, payload, score) VALUES (?,?,?)",
        ("a", b"bytes", 1.5))
    conn.commit()
    assert cursor.lastrowid
    row = conn.execute("SELECT * FROM generic_thing WHERE name=?",
                       ("a",)).fetchone()
    assert row["payload"] == b"bytes" and row[1] == "a"
    assert dict(row)["score"] == 1.5 and row["active"] == 1
    conn.execute(
        "INSERT OR REPLACE INTO generic_thing (name, payload, score)"
        " VALUES (?,?,?)", ("a", b"new", 2.5))
    conn.commit()
    assert conn.execute(
        "SELECT COUNT(*) FROM generic_thing").fetchone()[0] == 1
    assert conn.execute(
        "SELECT score FROM generic_thing WHERE active=1").fetchone()[0] == 2.5


def test_postgres_concurrent_duplicate_prevention(pg_url):
    store = Store(pg_url)
    source = make_source()
    results, errors = [], []

    def upsert_same():
        try:
            results.append(store.upsert_opportunity(
                "tenders", make_row(), source=source))
        except Exception as exc:  # pragma: no cover - failure detail
            errors.append(exc)

    threads = [threading.Thread(target=upsert_same) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    assert sum(1 for _, action in results if action == "inserted") == 1
    assert len({opp_id for opp_id, _ in results}) == 1
    assert store.connection.execute(
        "SELECT COUNT(*) FROM opportunities").fetchone()[0] == 1

    # Separate connections racing infra.insert_opportunity_unique.
    results.clear()

    def insert_unique():
        try:
            conn = connect_database(pg_url)
            results.append(infra.insert_opportunity_unique(
                conn, category="grants", title="Grant One",
                organization="Org One", fingerprint="fp-race"))
            conn.close()
        except Exception as exc:  # pragma: no cover - failure detail
            errors.append(exc)

    threads = [threading.Thread(target=insert_unique) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    assert sum(1 for _, inserted in results if inserted) == 1
    assert len({opp_id for opp_id, _ in results}) == 1


def test_postgres_restart_resume_queue_and_workflow(pg_url):
    import workflow
    store = Store(pg_url)
    conn = infra.ensure_infra_schema(store.connection)
    job, _ = infra.enqueue(conn, "echo", {"n": 7}, idempotency_key="echo:7")
    claimed = infra.claim(conn, "dead-worker", lease_seconds=30)
    assert claimed["id"] == job["id"]
    # Simulate the worker dying: lease expires, process restarts.
    past = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
    conn.execute("UPDATE job_queue SET lease_expires_at=? WHERE id=?",
                 (past, job["id"]))
    conn.commit()
    processed = infra.run_worker(
        pg_url, {"echo": lambda payload, job: {"echoed": payload["n"]}},
        once=True)
    assert processed == 1
    done = infra.get_job(Store(pg_url).connection, job["id"])
    assert done["status"] == "succeeded" and done["result"] == {"echoed": 7}
    assert done["attempts"] == 2

    job_id = workflow.create_job(store, "tenders", "single",
                                 "https://example.org/1")
    old = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    store.connection.execute(
        "UPDATE workflow_jobs SET status='running', updated_at=?"
        " WHERE job_id=?", (old, job_id))
    store.connection.commit()
    restarted = Store(pg_url)
    assert workflow.recover_stale_jobs(restarted) == 1
    assert workflow.job_snapshot(restarted, job_id)["status"] == "error"


# --------------------------------------------------------------------------
# Migration + backup/restore
# --------------------------------------------------------------------------
def _load_migration_module():
    spec = importlib.util.spec_from_file_location(
        "migrate_sqlite_to_postgres",
        REPO / "scripts" / "migrate_sqlite_to_postgres.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migrate_sqlite_to_postgres_preserves_ids_and_counts(pg_url, tmp_path):
    import usage
    import workflow
    sqlite_path = tmp_path / "store.db"
    store = Store(str(sqlite_path))
    source = make_source()
    store.upsert_source(source, status="ok", count=1)
    opp_id, _ = store.upsert_opportunity(
        "tenders", make_row(), source=source, status="auto_approved")
    store.record_export_batch("b1", "tenders", "xlsx", [opp_id], "abc")
    conn = infra.ensure_infra_schema(store.connection)
    admin = infra.bootstrap_admin(conn, "pgadmin", "pg-admin-password")
    infra.enqueue(conn, "scan", {}, idempotency_key="m:1")
    job_id = workflow.create_job(store, "tenders", "single",
                                 "https://example.org/1")
    import providers
    providers.cache_put(conn, "d1", "gemini", "m1", "cached text")
    usage.ensure_usage_tables(conn)
    usage.set_pricing(conn, "gemini", "custom", 0.002, 0.004)
    store.close()

    import psycopg
    migration = _load_migration_module()
    with psycopg.connect(pg_url) as pg:
        report = migration.migrate(sqlite_path, pg, apply_ddl=True)
        assert report["ok"], report["data_loss"]
        for table in ("users", "sources", "opportunities", "workflow_jobs",
                      "export_batches", "export_items", "job_queue",
                      "ocr_cache", "ai_pricing"):
            assert report["tables"][table]["inserted"] == 1, table
            assert report["tables"][table]["verified_present"] == 1, table
        assert pg.execute(
            "SELECT id FROM opportunities").fetchone()[0] == opp_id
        assert pg.execute(
            "SELECT id FROM users WHERE username='pgadmin'"
        ).fetchone()[0] == admin["id"]
        assert pg.execute(
            "SELECT job_id FROM workflow_jobs").fetchone()[0] == job_id
        assert pg.execute(
            "SELECT title_org_key FROM opportunities WHERE id=%s",
            (opp_id,)).fetchone()[0] == "tender pumps|example authority"
        # Idempotent re-run: nothing inserted, nothing lost.
        again = migration.migrate(sqlite_path, pg)
        assert again["ok"], again["data_loss"]
        assert again["tables"]["opportunities"]["inserted"] == 0
        assert again["tables"]["opportunities"]["already_present"] == 1
        assert again["tables"]["opportunities"]["target_count"] == 1


def test_migrate_reports_data_loss_for_title_org_duplicates(pg_url, tmp_path):
    sqlite_path = tmp_path / "dup.db"
    conn = sqlite3.connect(sqlite_path)
    conn.executescript("""
        CREATE TABLE opportunities (
            id INTEGER PRIMARY KEY, category TEXT, fingerprint TEXT,
            title TEXT, organization TEXT, deadline TEXT, status TEXT,
            row_json TEXT, created_at TEXT, updated_at TEXT);
        INSERT INTO opportunities VALUES
            (1,'tenders','fp1','Tender One','Org One','2027-01-01','ready',
             '{}','2026-12-17T00:00:00+00:00','2026-12-17T00:00:00+00:00'),
            (2,'tenders','fp2','Tender One','Org One','2028-01-01','ready',
             '{}','2026-12-17T00:00:00+00:00','2026-12-17T00:00:00+00:00');
    """)
    conn.commit()
    conn.close()
    import psycopg
    migration = _load_migration_module()
    with psycopg.connect(pg_url) as pg:
        report = migration.migrate(sqlite_path, pg, apply_ddl=True)
    assert not report["ok"]
    assert report["tables"]["opportunities"]["missing"] == 1
    assert any(item["table"] == "opportunities"
               for item in report["data_loss"])


def test_backup_restore_sqlite_and_postgres(pg_url, pg_server, tmp_path,
                                            monkeypatch):
    # SQLite backup/restore (existing infra functions).
    db_path = tmp_path / "test.db"
    store = Store(str(db_path))
    conn = infra.ensure_infra_schema(store.connection)
    infra.create_user(conn, "backupuser", "backup-password")
    store.close()
    backup = tmp_path / "backups" / "snap.db"
    manifest = infra.backup_database(str(db_path), backup)
    assert manifest["counts"]["users"] == 1
    restored = tmp_path / "restored.db"
    report = infra.restore_database(backup, str(restored))
    assert report["counts"] == manifest["counts"]
    assert report["sha256"] == manifest["sha256"]

    # PostgreSQL backup/restore via pg_dump/pg_restore when available
    # (pgserver bundles the client tools; add them to PATH for the test).
    import pgserver as pgserver_module
    bin_dir = Path(pgserver_module.__file__).parent / "pginstall" / "bin"
    if (bin_dir / "pg_dump").exists():
        monkeypatch.setenv(
            "PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    if not shutil.which("pg_dump") or not shutil.which("pg_restore"):
        pytest.skip("pg_dump/pg_restore not available; "
                    "PostgreSQL backup/restore untested")
    pg_store = Store(pg_url)
    infra.bootstrap_admin(pg_store.connection, "boss",
                          "correct horse battery")
    pg_store.close()  # open connections block pg_restore --clean locks
    dump = tmp_path / "thesys.dump"
    manifest = infra.backup_database(pg_url, dump)
    assert manifest["kind"] == "postgres" and dump.exists()
    # Restore into the same database with --clean and verify the user.
    infra.restore_database(dump, pg_url, clean=True)
    check = Store(pg_url)
    assert infra.user_count(check.connection) == 1
    assert infra.get_user_by_username(check.connection, "boss") is not None
