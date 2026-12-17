"""Infra tests: RBAC, encrypted keys, object storage, durable queue,
backup/restore, concurrent duplicate prevention, Postgres DDL+migration
(gap findings 12-18, 23)."""
import importlib.util
import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import infra

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture()
def conn(tmp_path):
    connection = sqlite3.connect(tmp_path / "test.db", timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    infra.ensure_infra_schema(connection)
    yield connection
    connection.close()


@pytest.fixture()
def master_key(monkeypatch):
    key = infra.generate_master_key()
    monkeypatch.setenv(infra.MASTER_KEY_ENV, key)
    return key


# --------------------------------------------------------------------- RBAC
def test_password_hashing_and_authenticate(conn):
    admin = infra.bootstrap_admin(conn, "boss", "correct horse battery")
    assert "password_hash" not in admin
    stored = conn.execute("SELECT password_hash FROM users WHERE id=?",
                          (admin["id"],)).fetchone()[0]
    assert "correct horse" not in stored
    assert infra.verify_password(stored, "correct horse battery")
    assert not infra.verify_password(stored, "wrong password")
    assert infra.authenticate(conn, "boss", "correct horse battery")["id"] == admin["id"]
    assert infra.authenticate(conn, "boss", "nope-nope-nope") is None
    with pytest.raises(ValueError):
        infra.create_user(conn, "shorty", "short")
    with pytest.raises(infra.InfraError):
        infra.bootstrap_admin(conn, "second", "another password")


def test_rbac_matrix_and_role_changes(conn):
    admin = infra.create_user(conn, "admin1", "admin-password", roles=("admin",))
    operator = infra.create_user(conn, "op1", "operator-password",
                                 roles=("operator",), created_by=admin["id"])
    viewer = infra.create_user(conn, "view1", "viewer-password")  # default viewer
    assert infra.has_permission(conn, admin["id"], "users:manage")
    assert infra.has_permission(conn, operator["id"], "scans:run")
    assert infra.has_permission(conn, operator["id"], "exports:create")
    assert not infra.has_permission(conn, operator["id"], "users:manage")
    assert infra.has_permission(conn, viewer["id"], "opportunities:read")
    assert not infra.has_permission(conn, viewer["id"], "scans:run")
    assert not infra.has_permission(conn, None, "opportunities:read")
    with pytest.raises(PermissionError):
        infra.require_permission(conn, viewer["id"], "api_keys:manage")
    infra.assign_role(conn, viewer["id"], "operator", actor_user_id=admin["id"])
    assert infra.has_permission(conn, viewer["id"], "scans:run")
    infra.revoke_role(conn, viewer["id"], "operator", actor_user_id=admin["id"])
    assert not infra.has_permission(conn, viewer["id"], "scans:run")
    infra.set_user_active(conn, operator["id"], False, actor_user_id=admin["id"])
    assert not infra.has_permission(conn, operator["id"], "scans:run")
    assert infra.authenticate(conn, "op1", "operator-password") is None
    with pytest.raises(ValueError):
        infra.create_user(conn, "admin1", "duplicate-password")
    # Seeding is idempotent.
    infra.ensure_infra_schema(conn)
    assert conn.execute("SELECT COUNT(*) FROM roles").fetchone()[0] == 3


def test_audit_and_stamps(conn):
    admin = infra.create_user(conn, "auditor", "audit-password", roles=("admin",))
    infra.audit(conn, "export.create", actor_user_id=admin["id"],
                entity_type="export_batch", entity_id="b1",
                details={"records": 3})
    entries = infra.list_audit(conn, entity_type="export_batch", entity_id="b1")
    assert entries[0]["action"] == "export.create"
    assert entries[0]["details"] == {"records": 3}
    row = infra.stamp_created({"title": "x"}, admin["id"])
    assert row["created_by"] == row["updated_by"] == admin["id"]
    assert infra.stamp_updated(row, 99)["updated_by"] == 99


# ------------------------------------------------------------- encrypted keys
def test_api_key_store_encrypted_roundtrip(conn, master_key):
    user = infra.create_user(conn, "keyuser", "key-password-1")
    store = infra.ApiKeyStore(conn)
    secret = "sk-live-1234567890abcdef"
    meta = store.set_key("user", user["id"], "gemini", secret,
                         actor_user_id=user["id"])
    assert meta["key_hint"].endswith("cdef") and secret not in str(meta)
    raw = conn.execute("SELECT * FROM api_keys").fetchone()
    assert secret not in " ".join(str(v) for v in tuple(raw))
    assert store.get_key("user", user["id"], "gemini") == secret
    # Scope isolation: company scope and other providers do not see it.
    assert store.get_key("company", "acme", "gemini") is None
    assert store.get_key("user", user["id"], "openai") is None
    store.set_key("company", "acme", "gemini", "company-secret-key")
    assert store.get_key("company", "acme", "gemini") == "company-secret-key"
    listing = store.list_keys()
    assert listing and all("ciphertext" not in item for item in listing)
    assert secret not in json.dumps(listing)
    # Rotation replaces, delete removes.
    store.set_key("user", user["id"], "gemini", "sk-rotated-9999")
    assert store.get_key("user", user["id"], "gemini") == "sk-rotated-9999"
    assert store.delete_key("user", user["id"], "gemini")
    assert store.get_key("user", user["id"], "gemini") is None


def test_api_key_store_requires_master_key(conn, monkeypatch):
    monkeypatch.delenv(infra.MASTER_KEY_ENV, raising=False)
    with pytest.raises(infra.MasterKeyMissingError, match="THE_SYSTEM_MASTER_KEY"):
        infra.ApiKeyStore(conn)
    monkeypatch.setenv(infra.MASTER_KEY_ENV, "not-a-fernet-key")
    with pytest.raises(infra.MasterKeyMissingError):
        infra.ApiKeyStore(conn)


# -------------------------------------------------------------- object storage
def test_local_object_storage(conn, tmp_path):
    storage = infra.LocalObjectStorage(tmp_path / "objects", conn=conn)
    first = storage.put(b"notice-image-bytes", original_name="scan.PNG",
                        content_type="image/png")
    again = storage.put(b"notice-image-bytes", original_name="scan.PNG")
    assert first["object_key"] == again["object_key"]  # sha256 dedupe
    assert first["sha256"] in first["object_key"]
    assert storage.get(first["object_key"]) == b"notice-image-bytes"
    assert storage.exists(first["object_key"])
    meta = infra.object_metadata(conn, first["object_key"])
    assert meta["size_bytes"] == len(b"notice-image-bytes")
    assert meta["storage_backend"] == "local"
    with pytest.raises(ValueError):
        storage.get("../../etc/passwd")
    with pytest.raises(KeyError):
        storage.get("ab/" + "0" * 64)
    assert storage.delete(first["object_key"])
    assert not storage.exists(first["object_key"])


class _FakeS3:
    def __init__(self):
        self.objects = {}

    def head_bucket(self, Bucket):
        return {}

    def put_object(self, Bucket, Key, Body, ContentType):
        self.objects[(Bucket, Key)] = Body

    def get_object(self, Bucket, Key):
        import io
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}

    def head_object(self, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise RuntimeError("404")
        return {}

    def delete_object(self, Bucket, Key):
        self.objects.pop((Bucket, Key), None)

    def generate_presigned_url(self, op, Params, ExpiresIn):
        return f"https://minio.example/{Params['Bucket']}/{Params['Key']}?e={ExpiresIn}"


def test_s3_object_storage_with_fake_client(conn):
    storage = infra.S3ObjectStorage("bucket1", conn=conn, client=_FakeS3())
    put = storage.put(b"pdf-bytes", original_name="tender.pdf",
                      content_type="application/pdf")
    assert storage.get(put["object_key"]) == b"pdf-bytes"
    assert storage.exists(put["object_key"])
    url = storage.presigned_url(put["object_key"], expires_seconds=60)
    assert url.startswith("https://minio.example/bucket1/") and "e=60" in url
    assert infra.object_metadata(conn, put["object_key"])["storage_backend"] == "s3"


# ---------------------------------------------------------------------- queue
def test_queue_idempotent_enqueue_claim_complete(conn):
    job, created = infra.enqueue(conn, "scan", {"source": "s1"},
                                 idempotency_key="scan:s1:2026-12-17")
    dupe, created_again = infra.enqueue(conn, "scan", {"source": "s1"},
                                        idempotency_key="scan:s1:2026-12-17")
    assert created and not created_again and dupe["id"] == job["id"]
    claimed = infra.claim(conn, "worker-a", lease_seconds=60)
    assert claimed["id"] == job["id"] and claimed["attempts"] == 1
    assert claimed["payload"] == {"source": "s1"}
    assert infra.claim(conn, "worker-b") is None  # lease held
    assert infra.heartbeat(conn, job["id"], "worker-a", lease_seconds=120)
    assert not infra.heartbeat(conn, job["id"], "worker-b")
    assert not infra.complete(conn, job["id"], "worker-b")
    assert infra.complete(conn, job["id"], "worker-a", {"records": 5})
    done = infra.get_job(conn, job["id"])
    assert done["status"] == "succeeded" and done["result"] == {"records": 5}


def test_queue_priority_fail_retry_and_dead_letter(conn):
    low, _ = infra.enqueue(conn, "scan", {}, priority=0)
    high, _ = infra.enqueue(conn, "scan", {}, priority=10, max_attempts=2)
    claimed = infra.claim(conn, "w1")
    assert claimed["id"] == high["id"]  # priority first
    assert infra.fail(conn, high["id"], "w1", "boom", retry_delay_seconds=0)
    assert infra.get_job(conn, high["id"])["status"] == "queued"
    claimed = infra.claim(conn, "w1")
    assert claimed["id"] == high["id"] and claimed["attempts"] == 2
    assert infra.fail(conn, high["id"], "w1", "boom again")
    dead = infra.get_job(conn, high["id"])
    assert dead["status"] == "dead" and "boom again" in dead["last_error"]
    assert infra.claim(conn, "w1")["id"] == low["id"]


def test_queue_stale_lease_recovery(conn):
    job, _ = infra.enqueue(conn, "scan", {}, max_attempts=3)
    claimed = infra.claim(conn, "dead-worker", lease_seconds=30)
    past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    conn.execute("UPDATE job_queue SET lease_expires_at=? WHERE id=?",
                 (past, job["id"]))
    conn.commit()
    assert infra.recover_stale(conn) == 1
    recovered = infra.get_job(conn, job["id"])
    assert recovered["status"] == "queued" and recovered["lease_owner"] is None
    reclaimed = infra.claim(conn, "worker-b")
    assert reclaimed["id"] == claimed["id"] and reclaimed["attempts"] == 2


def test_run_worker_once(tmp_path):
    db = tmp_path / "worker.db"
    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    infra.ensure_infra_schema(connection)
    infra.enqueue(connection, "echo", {"n": 1}, idempotency_key="echo:1")
    infra.enqueue(connection, "unknown-type", {}, idempotency_key="u:1")
    connection.close()
    processed = infra.run_worker(
        db, {"echo": lambda payload, job: {"echoed": payload["n"]}}, once=True)
    assert processed == 1
    check = sqlite3.connect(db)
    check.row_factory = sqlite3.Row
    statuses = {r["job_type"]: r["status"] for r in check.execute(
        "SELECT job_type, status FROM job_queue")}
    assert statuses == {"echo": "succeeded", "unknown-type": "queued"}


# --------------------------------------------------------------- backup/restore
def test_backup_restore_counts_checksum_and_tamper(conn, tmp_path):
    infra.create_user(conn, "backupuser", "backup-password")
    infra.enqueue(conn, "scan", {}, idempotency_key="b:1")
    db_path = tmp_path / "test.db"
    backup = tmp_path / "backups" / "snap.db"
    manifest = infra.backup_sqlite(db_path, backup)
    assert manifest["counts"]["users"] == 1
    assert manifest["counts"]["job_queue"] == 1
    assert Path(str(backup) + ".manifest.json").is_file()
    with pytest.raises(infra.InfraError):
        infra.backup_sqlite(db_path, backup)  # no silent overwrite
    restored = tmp_path / "scratch" / "restored.db"
    report = infra.restore_sqlite(backup, restored)
    assert report["counts"] == manifest["counts"]
    assert report["sha256"] == manifest["sha256"]
    check = sqlite3.connect(restored)
    assert check.execute("SELECT username FROM users").fetchone()[0] == "backupuser"
    with pytest.raises(infra.InfraError):
        infra.restore_sqlite(backup, restored)  # destination exists
    # Tampering is detected by checksum before any restore happens.
    data = bytearray(backup.read_bytes())
    data[len(data) // 2] ^= 0xFF
    backup.write_bytes(bytes(data))
    with pytest.raises(infra.InfraError, match="checksum"):
        infra.restore_sqlite(backup, tmp_path / "scratch" / "other.db")


# ---------------------------------------------- concurrent duplicate prevention
def test_concurrent_duplicate_opportunity_insert_prevention(tmp_path):
    db = tmp_path / "race.db"
    setup = sqlite3.connect(db, timeout=30)
    setup.row_factory = sqlite3.Row
    setup.execute("PRAGMA journal_mode=WAL")
    infra.ensure_infra_schema(setup)
    setup.close()

    results, errors = [], []

    def insert_same():
        try:
            connection = sqlite3.connect(db, timeout=30)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA busy_timeout=30000")
            results.append(infra.insert_opportunity_unique(
                connection, category="tenders", title="مناقصة توريد أجهزة",
                organization="شركة المياه", fingerprint="fp-same"))
            connection.close()
        except Exception as exc:  # pragma: no cover - failure detail
            errors.append(exc)

    threads = [threading.Thread(target=insert_same) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    assert sum(1 for _, inserted in results if inserted) == 1
    assert len({opp_id for opp_id, _ in results}) == 1

    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    # Same title+organization, different fingerprint: still a duplicate.
    _, inserted = infra.insert_opportunity_unique(
        connection, category="tenders", title="مناقصه توريد اجهزه",
        organization="شركه المياه", fingerprint="fp-different")
    assert not inserted
    # Same title+org in another category is a different opportunity.
    _, inserted = infra.insert_opportunity_unique(
        connection, category="grants", title="مناقصة توريد أجهزة",
        organization="شركة المياه", fingerprint="fp-grant")
    assert inserted
    assert connection.execute(
        "SELECT COUNT(*) FROM opportunities").fetchone()[0] == 2


# ------------------------------------------------------------------- postgres
def _load_migration_module():
    spec = importlib.util.spec_from_file_location(
        "migrate_sqlite_to_postgres",
        REPO / "scripts" / "migrate_sqlite_to_postgres.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _seed_sqlite_store(path):
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    infra.ensure_infra_schema(connection)
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS sources (
            category TEXT, source_id TEXT, name TEXT, url TEXT, adapter TEXT,
            access TEXT, publisher_type TEXT, priority INTEGER, enabled INTEGER,
            last_scan_at TEXT, last_status TEXT, last_error TEXT, last_count INTEGER,
            success_count INTEGER DEFAULT 0, failure_count INTEGER DEFAULT 0,
            last_success_at TEXT, previous_volume INTEGER,
            volume_anomaly INTEGER DEFAULT 0, PRIMARY KEY (category, source_id));
        CREATE TABLE IF NOT EXISTS raw_records (
            id INTEGER PRIMARY KEY, category TEXT, source_id TEXT, url TEXT,
            content_hash TEXT, raw_json TEXT, fetched_at TEXT,
            UNIQUE (category, source_id, content_hash));
        CREATE TABLE IF NOT EXISTS export_batches (
            batch_id TEXT PRIMARY KEY, category TEXT, format TEXT, created_at TEXT,
            record_count INTEGER, checksum TEXT, override INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS export_items (
            batch_id TEXT, opportunity_id INTEGER,
            PRIMARY KEY (batch_id, opportunity_id));
        CREATE TABLE IF NOT EXISTS organization_aliases (
            normalized_alias TEXT PRIMARY KEY, canonical_name TEXT);
        CREATE TABLE IF NOT EXISTS manual_alerts (
            id INTEGER PRIMARY KEY, opportunity_id INTEGER, category TEXT,
            changes_json TEXT, evidence TEXT, created_at TEXT,
            resolved INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS workflow_jobs (
            job_id TEXT PRIMARY KEY, category TEXT, mode TEXT, input_ref TEXT,
            status TEXT, progress INTEGER DEFAULT 0, discovered INTEGER DEFAULT 0,
            message TEXT DEFAULT '', error TEXT DEFAULT '',
            provider TEXT DEFAULT '', model TEXT DEFAULT '',
            report_json TEXT DEFAULT '{}', created_at TEXT, updated_at TEXT);
        CREATE TABLE IF NOT EXISTS workflow_items (
            id INTEGER PRIMARY KEY, job_id TEXT, title TEXT, organization TEXT,
            deadline TEXT, url TEXT, status TEXT, reasons_json TEXT DEFAULT '[]',
            row_json TEXT DEFAULT '{}', opportunity_id INTEGER,
            retry_kind TEXT DEFAULT '', retry_ref TEXT DEFAULT '',
            retry_blob BLOB, created_at TEXT);
    """)
    admin = infra.create_user(connection, "pgadmin", "pg-admin-password",
                              roles=("admin",))
    connection.execute(
        "INSERT INTO sources VALUES ('tenders','s1','Source 1','https://x.example',"
        "'html','public','Official',1,1,NULL,'ok','',3,2,0,NULL,NULL,0)")
    connection.execute(
        "INSERT INTO raw_records VALUES (1,'tenders','s1','https://x.example/1',"
        "'hash1','{\"a\": 1}','2026-12-17T00:00:00+00:00')")
    connection.execute(
        "INSERT INTO opportunities (id, category, fingerprint, title, organization,"
        " deadline, status, row_json, raw_id, created_at, updated_at, created_by)"
        " VALUES (1,'tenders','fp1','Tender One','Org One','2027-01-01','ready',"
        "'{\"Title\": \"Tender One\"}',1,'2026-12-17T00:00:00+00:00',"
        "'2026-12-17T00:00:00+00:00',?)", (admin["id"],))
    connection.execute(
        "INSERT INTO export_batches VALUES ('b1','tenders','xlsx',"
        "'2026-12-17T00:00:00+00:00',1,'abc',0)")
    connection.execute("INSERT INTO export_items VALUES ('b1',1)")
    connection.execute(
        "INSERT INTO organization_aliases VALUES ('org one','Org One')")
    connection.execute(
        "INSERT INTO manual_alerts VALUES (1,1,'tenders','{}','ev',"
        "'2026-12-17T00:00:00+00:00',0)")
    connection.execute(
        "INSERT INTO workflow_jobs (job_id, category, mode, input_ref, status,"
        " progress, discovered, report_json, created_at, updated_at) VALUES"
        " ('job1','tenders','url','https://x.example','done',100,1,'{}',"
        "'2026-12-17T00:00:00+00:00','2026-12-17T00:00:00+00:00')")
    connection.execute(
        "INSERT INTO workflow_items (id, job_id, title, status, opportunity_id)"
        " VALUES (1,'job1','Tender One','success',1)")
    connection.commit()
    connection.close()


def test_postgres_ddl_and_migration(tmp_path):
    pgserver = pytest.importorskip(
        "pgserver", reason="pgserver not installed; Postgres DDL/migration untested")
    psycopg = pytest.importorskip(
        "psycopg", reason="psycopg not installed; Postgres DDL/migration untested")
    try:
        server = pgserver.get_server(tmp_path / "pgdata")
    except Exception as exc:  # installed but cannot run here (perms/libs)
        pytest.skip(f"pgserver installed but server failed to start: {exc}")
    try:
        sqlite_path = tmp_path / "store.db"
        _seed_sqlite_store(sqlite_path)
        migration = _load_migration_module()
        with psycopg.connect(server.get_uri()) as pg:
            report = migration.migrate(sqlite_path, pg, apply_ddl=True)
            assert report["ok"], report["data_loss"]
            for table in ("sources", "opportunities", "raw_records",
                          "export_batches", "export_items",
                          "organization_aliases", "manual_alerts",
                          "scan_jobs", "job_items", "users"):
                assert report["tables"][table]["inserted"] == 1, table
            # DDL is idempotent and RBAC is seeded.
            pg.execute((REPO / "migrations" / "postgres" / "001_init.sql")
                       .read_text(encoding="utf-8"))
            pg.commit()
            roles = {r[0] for r in pg.execute("SELECT name FROM roles")}
            assert roles == {"admin", "operator", "viewer"}
            assert pg.execute(
                "SELECT title_org_key FROM opportunities WHERE id=1"
            ).fetchone()[0] == infra.title_org_key("Tender One", "Org One")
            # Unique fingerprint + partial unique title_org_key enforced.
            with pytest.raises(psycopg.errors.UniqueViolation):
                pg.execute(
                    "INSERT INTO opportunities (category, fingerprint, title,"
                    " organization) VALUES ('tenders','fp1','Other','Else')")
            pg.rollback()
            with pytest.raises(psycopg.errors.UniqueViolation):
                pg.execute(
                    "INSERT INTO opportunities (category, fingerprint, title,"
                    " organization, title_org_key) VALUES ('tenders','fp2',"
                    "'Tender One','Org One',%s)",
                    (infra.title_org_key("Tender One", "Org One"),))
            pg.rollback()
            # NULL title_org_key rows are exempt from the partial index.
            pg.execute(
                "INSERT INTO opportunities (category, fingerprint)"
                " VALUES ('tenders','fp-null-1'), ('tenders','fp-null-2')")
            pg.commit()
            # Re-running the migration inserts nothing and loses nothing.
            again = migration.migrate(sqlite_path, pg)
            assert again["ok"], again["data_loss"]
            assert again["tables"]["opportunities"]["inserted"] == 0
            assert again["tables"]["opportunities"]["already_present"] == 1
            assert pg.execute(
                "SELECT COUNT(*) FROM opportunities WHERE fingerprint='fp1'"
            ).fetchone()[0] == 1
    finally:
        server.cleanup()
