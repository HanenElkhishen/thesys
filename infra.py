"""Multi-user infrastructure for The System (gap findings 12-18, 23).

Production backend is PostgreSQL (the user's local PostgreSQL via
``DATABASE_URL``; schema in ``migrations/postgres/001_init.sql``, mirrored
by ``store._POSTGRES_DDL``). SQLite is the explicit dev/test fallback.
Callers pass one connection: ``Store(...).connection`` (a
``store.PostgresConnection`` translation wrapper on PostgreSQL, a sqlite3
connection on SQLite), a raw psycopg connection (adapted automatically),
or a sqlite3 connection. The same functions run on both backends. This
module provides:

- users / roles / permissions RBAC (admin / operator / viewer) with
  werkzeug password hashing and an audit log (+ created_by/updated_by
  stamp helpers);
- a Fernet-encrypted API-key store (master key from the
  ``THE_SYSTEM_MASTER_KEY`` env var; never stored or returned in plaintext
  except to the caller that explicitly asks for the decrypted key);
- object storage: ``LocalObjectStorage`` (filesystem, sha256 keys,
  metadata in the ``objects`` table) and ``S3ObjectStorage`` (boto3,
  lazily imported, S3/MinIO compatible, presigned URLs);
- a durable job queue (enqueue / claim with lease+heartbeat / complete /
  fail with backoff / stale-lease recovery, idempotency-key unique);
- SQLite backup/restore with sha256 checksum + manifest verification,
  and pg_dump/pg_restore wrappers for PostgreSQL;
- DB-level duplicate prevention for opportunities: unique fingerprint and
  a partial unique index on (category, title_org_key).

Nothing here imports app.py; store.py is imported lazily only to adapt a
raw psycopg connection / open the worker's database. The parent integrates
by calling ``ensure_infra_schema(conn)`` once at startup and wiring
routes/workers to these functions, plus the session helpers
(``configure_session``, ``login_required``, ``role_required``,
``permission_required``, ``needs_bootstrap``) for the login UI.
"""
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

MASTER_KEY_ENV = "THE_SYSTEM_MASTER_KEY"


class InfraError(Exception):
    """Infrastructure misconfiguration or integrity failure."""


class MasterKeyMissingError(InfraError):
    """THE_SYSTEM_MASTER_KEY is absent/invalid; keys cannot be stored."""


def _now():
    return datetime.now(timezone.utc)


def _iso(dt=None):
    return (dt or _now()).astimezone(timezone.utc).isoformat()


def _row_dict(row):
    return dict(row) if row is not None else None


def _loads(value, default):
    """JSON column value -> object, on either backend (SQLite TEXT,
    PostgreSQL JSONB already decoded, or the wrapper's JSON text)."""
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        return default


def _is_unique_violation(error):
    return isinstance(error, sqlite3.IntegrityError) \
        or getattr(error, "sqlstate", None) == "23505" \
        or type(error).__name__ in ("UniqueViolation", "IntegrityError")


def adapt_connection(conn):
    """Return a connection speaking the codebase's sqlite-flavoured SQL:
    the Store wrapper and sqlite3 connections pass through; a raw psycopg
    connection is wrapped in store.PostgresConnection."""
    if conn is None or getattr(conn, "dialect", None) == "postgresql":
        return conn
    module = type(conn).__module__.split(".")[0]
    if module == "psycopg":
        from store import PostgresConnection
        return PostgresConnection.wrap(conn)
    return conn


def is_postgres_connection(conn):
    return getattr(conn, "dialect", None) == "postgresql" \
        or type(conn).__module__.split(".")[0] == "psycopg"


# --------------------------------------------------------------------------
# Schema (SQLite mirror of migrations/postgres/001_init.sql)
# --------------------------------------------------------------------------
_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE, email TEXT UNIQUE,
    password_hash TEXT NOT NULL, display_name TEXT NOT NULL DEFAULT '',
    company_id TEXT NOT NULL DEFAULT '', is_active INTEGER NOT NULL DEFAULT 1,
    last_login_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    created_by INTEGER REFERENCES users(id), updated_by INTEGER REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS roles (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    created_by INTEGER REFERENCES users(id), updated_by INTEGER REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS permissions (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS user_roles (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role_id INTEGER NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL, created_by INTEGER REFERENCES users(id),
    PRIMARY KEY (user_id, role_id)
);
CREATE TABLE IF NOT EXISTS role_permissions (
    role_id INTEGER NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
    permission_id INTEGER NOT NULL REFERENCES permissions(id) ON DELETE CASCADE,
    PRIMARY KEY (role_id, permission_id)
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY, actor_user_id INTEGER REFERENCES users(id),
    actor_username TEXT NOT NULL DEFAULT '', action TEXT NOT NULL,
    entity_type TEXT NOT NULL DEFAULT '', entity_id TEXT NOT NULL DEFAULT '',
    details_json TEXT NOT NULL DEFAULT '{}', ip_address TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_log_actor_idx ON audit_log(actor_user_id, created_at);
CREATE INDEX IF NOT EXISTS audit_log_entity_idx ON audit_log(entity_type, entity_id);
CREATE TABLE IF NOT EXISTS api_keys (
    id INTEGER PRIMARY KEY,
    owner_type TEXT NOT NULL CHECK (owner_type IN ('user','company')),
    owner_id TEXT NOT NULL, provider TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT 'default', ciphertext TEXT NOT NULL,
    key_hint TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    created_by INTEGER REFERENCES users(id), updated_by INTEGER REFERENCES users(id),
    UNIQUE (owner_type, owner_id, provider, label)
);
CREATE TABLE IF NOT EXISTS objects (
    id INTEGER PRIMARY KEY, object_key TEXT NOT NULL UNIQUE,
    sha256 TEXT NOT NULL, size_bytes INTEGER NOT NULL,
    content_type TEXT NOT NULL DEFAULT 'application/octet-stream',
    original_name TEXT NOT NULL DEFAULT '',
    storage_backend TEXT NOT NULL DEFAULT 'local',
    metadata_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL,
    created_by INTEGER REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS objects_sha256_idx ON objects(sha256);
CREATE TABLE IF NOT EXISTS job_queue (
    id TEXT PRIMARY KEY, queue_name TEXT NOT NULL DEFAULT 'default',
    job_type TEXT NOT NULL, payload_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued','running','succeeded','failed','dead')),
    priority INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    idempotency_key TEXT NOT NULL UNIQUE, available_at TEXT NOT NULL,
    lease_owner TEXT, lease_expires_at TEXT, heartbeat_at TEXT,
    last_error TEXT NOT NULL DEFAULT '', result_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, completed_at TEXT,
    created_by INTEGER REFERENCES users(id), updated_by INTEGER REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS job_queue_claim_idx
    ON job_queue(queue_name, status, available_at, priority);
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY, opportunity_id INTEGER,
    decision TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT '',
    reasons_json TEXT NOT NULL DEFAULT '[]', confidence REAL,
    rule_version TEXT NOT NULL DEFAULT '', decided_by TEXT NOT NULL DEFAULT 'system',
    created_at TEXT NOT NULL,
    created_by INTEGER REFERENCES users(id), updated_by INTEGER REFERENCES users(id)
);
"""

ROLES = ("admin", "operator", "viewer")
PERMISSIONS = (
    "users:manage", "roles:manage", "audit:read",
    "api_keys:manage", "api_keys:use",
    "sources:read", "sources:manage", "scans:run",
    "opportunities:read", "opportunities:write",
    "exports:read", "exports:create",
    "objects:read", "objects:write", "queue:manage",
    "usage:read", "usage:read_all", "usage:manage",
)
ROLE_PERMISSIONS = {
    "admin": PERMISSIONS,
    "operator": (
        "api_keys:use", "sources:read", "scans:run",
        "opportunities:read", "opportunities:write",
        "exports:read", "exports:create", "objects:read", "objects:write", "usage:read",
    ),
    "viewer": ("sources:read", "opportunities:read", "exports:read", "objects:read", "usage:read"),
}


def ensure_infra_schema(conn):
    """Create infra tables + seed RBAC + opportunity unique constraints.

    Works on PostgreSQL (Store wrapper / raw psycopg) and SQLite: the
    sqlite-typed DDL below is translated by the wrapper, and on a database
    already initialised by ``Store(DATABASE_URL)`` every statement is a
    no-op. Idempotent. Raises InfraError if existing opportunities already
    contain duplicate fingerprints or (category, title+organization)
    pairs, since the unique indexes cannot be built until deduplicated.
    Returns the (possibly adapted) connection to use from then on.
    """
    conn = adapt_connection(conn)
    if not is_postgres_connection(conn):
        conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(_SQLITE_DDL)
    seed_rbac(conn)
    ensure_opportunity_constraints(conn)
    conn.commit()
    return conn


def seed_rbac(conn):
    now = _iso()
    for role in ROLES:
        conn.execute(
            "INSERT OR IGNORE INTO roles (name, description, created_at, updated_at)"
            " VALUES (?,?,?,?)", (role, f"{role} role", now, now))
    for perm in PERMISSIONS:
        conn.execute(
            "INSERT OR IGNORE INTO permissions (name, description, created_at)"
            " VALUES (?,?,?)", (perm, perm, now))
    for role, perms in ROLE_PERMISSIONS.items():
        for perm in perms:
            conn.execute(
                """INSERT OR IGNORE INTO role_permissions (role_id, permission_id)
                   SELECT r.id, p.id FROM roles r, permissions p
                   WHERE r.name=? AND p.name=?""", (role, perm))
    conn.commit()


# --------------------------------------------------------------------------
# Audit + created_by/updated_by stamps
# --------------------------------------------------------------------------
def audit(conn, action, *, actor_user_id=None, actor_username="",
          entity_type="", entity_id="", details=None, ip_address=""):
    cursor = conn.execute(
        """INSERT INTO audit_log (actor_user_id, actor_username, action,
             entity_type, entity_id, details_json, ip_address, created_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (actor_user_id, actor_username or "", action, entity_type,
         str(entity_id), json.dumps(details or {}, ensure_ascii=False),
         ip_address or "", _iso()))
    conn.commit()
    return cursor.lastrowid


def list_audit(conn, *, entity_type=None, entity_id=None, limit=100):
    clauses, params = [], []
    if entity_type:
        clauses.append("entity_type=?"); params.append(entity_type)
    if entity_id is not None:
        clauses.append("entity_id=?"); params.append(str(entity_id))
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        f"SELECT * FROM audit_log{where} ORDER BY id DESC LIMIT ?",
        (*params, max(1, min(int(limit), 1000))))
    out = []
    for row in rows:
        item = dict(row)
        item["details"] = _loads(item.pop("details_json", None), {})
        out.append(item)
    return out


def stamp_created(row, actor_user_id=None):
    """Return a copy of ``row`` with created_*/updated_* stamps set."""
    now = _iso()
    return {**row, "created_at": now, "updated_at": now,
            "created_by": actor_user_id, "updated_by": actor_user_id}


def stamp_updated(row, actor_user_id=None):
    return {**row, "updated_at": _iso(), "updated_by": actor_user_id}


# --------------------------------------------------------------------------
# Passwords + users / RBAC
# --------------------------------------------------------------------------
def hash_password(password):
    from werkzeug.security import generate_password_hash
    if not password or len(password) < 8:
        raise ValueError("password must be at least 8 characters")
    return generate_password_hash(password)


def verify_password(password_hash, password):
    from werkzeug.security import check_password_hash
    if not password_hash or not password:
        return False
    return check_password_hash(password_hash, password)


def _public_user(row):
    if row is None:
        return None
    user = dict(row)
    user.pop("password_hash", None)
    user["is_active"] = bool(user.get("is_active", 1))
    for key, value in list(user.items()):
        if isinstance(value, datetime):
            user[key] = value.astimezone(timezone.utc).isoformat() \
                if value.tzinfo else value.isoformat()
    return user


def create_user(conn, username, password, *, email=None, display_name="",
                company_id="", roles=("viewer",), created_by=None):
    username = (username or "").strip()
    if not username:
        raise ValueError("username is required")
    unknown = set(roles) - set(ROLES)
    if unknown:
        raise ValueError(f"unknown role(s): {sorted(unknown)}")
    now = _iso()
    try:
        cursor = conn.execute(
            """INSERT INTO users (username, email, password_hash, display_name,
                 company_id, is_active, created_at, updated_at, created_by, updated_by)
               VALUES (?,?,?,?,?,1,?,?,?,?)""",
            (username, email or None, hash_password(password), display_name,
             company_id, now, now, created_by, created_by))
    except Exception as exc:
        if not _is_unique_violation(exc):
            raise
        conn.rollback()
        raise ValueError(f"username or email already exists: {username}") from exc
    user_id = cursor.lastrowid
    for role in roles:
        _assign_role(conn, user_id, role, created_by=created_by, commit=False)
    conn.commit()
    audit(conn, "user.create", actor_user_id=created_by, entity_type="user",
          entity_id=user_id, details={"username": username, "roles": list(roles)})
    return get_user(conn, user_id)


def bootstrap_admin(conn, username, password, **kwargs):
    """Create the first admin; refuses once any user exists."""
    if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
        raise InfraError("users already exist; bootstrap admin refused")
    return create_user(conn, username, password, roles=("admin",), **kwargs)


def get_user(conn, user_id):
    user = _public_user(conn.execute(
        "SELECT * FROM users WHERE id=?", (user_id,)).fetchone())
    if user:
        user["roles"] = user_roles(conn, user_id)
        user["permissions"] = sorted(user_permissions(conn, user_id))
    return user


def get_user_by_username(conn, username):
    row = conn.execute("SELECT id FROM users WHERE username=?",
                       ((username or "").strip(),)).fetchone()
    return get_user(conn, row[0]) if row else None


def list_users(conn):
    return [get_user(conn, r[0]) for r in conn.execute(
        "SELECT id FROM users ORDER BY username")]


def set_user_active(conn, user_id, active, *, actor_user_id=None):
    conn.execute("UPDATE users SET is_active=?, updated_at=?, updated_by=? WHERE id=?",
                 (int(bool(active)), _iso(), actor_user_id, user_id))
    conn.commit()
    audit(conn, "user.activate" if active else "user.deactivate",
          actor_user_id=actor_user_id, entity_type="user", entity_id=user_id)


def change_password(conn, user_id, new_password, *, actor_user_id=None):
    conn.execute(
        "UPDATE users SET password_hash=?, updated_at=?, updated_by=? WHERE id=?",
        (hash_password(new_password), _iso(), actor_user_id, user_id))
    conn.commit()
    audit(conn, "user.change_password", actor_user_id=actor_user_id,
          entity_type="user", entity_id=user_id)


def authenticate(conn, username, password, *, ip_address=""):
    """Return the public user dict on success, else None (audited)."""
    row = conn.execute("SELECT * FROM users WHERE username=?",
                       ((username or "").strip(),)).fetchone()
    ok = bool(row and row["is_active"]
              and verify_password(row["password_hash"], password))
    audit(conn, "auth.login" if ok else "auth.login_failed",
          actor_user_id=row["id"] if row else None,
          actor_username=(username or "").strip(), entity_type="user",
          entity_id=row["id"] if row else "", ip_address=ip_address)
    if not ok:
        return None
    conn.execute("UPDATE users SET last_login_at=? WHERE id=?", (_iso(), row["id"]))
    conn.commit()
    return get_user(conn, row["id"])


def _assign_role(conn, user_id, role, *, created_by=None, commit=True):
    if role not in ROLES:
        raise ValueError(f"unknown role: {role}")
    conn.execute(
        """INSERT OR IGNORE INTO user_roles (user_id, role_id, created_at, created_by)
           SELECT ?, id, ?, ? FROM roles WHERE name=?""",
        (user_id, _iso(), created_by, role))
    if commit:
        conn.commit()


def assign_role(conn, user_id, role, *, actor_user_id=None):
    _assign_role(conn, user_id, role, created_by=actor_user_id)
    audit(conn, "user.assign_role", actor_user_id=actor_user_id,
          entity_type="user", entity_id=user_id, details={"role": role})


def revoke_role(conn, user_id, role, *, actor_user_id=None):
    conn.execute(
        """DELETE FROM user_roles WHERE user_id=? AND role_id IN
           (SELECT id FROM roles WHERE name=?)""", (user_id, role))
    conn.commit()
    audit(conn, "user.revoke_role", actor_user_id=actor_user_id,
          entity_type="user", entity_id=user_id, details={"role": role})


def user_roles(conn, user_id):
    return [r[0] for r in conn.execute(
        """SELECT r.name FROM roles r JOIN user_roles ur ON ur.role_id=r.id
           WHERE ur.user_id=? ORDER BY r.name""", (user_id,))]


def user_permissions(conn, user_id):
    return {r[0] for r in conn.execute(
        """SELECT p.name FROM permissions p
           JOIN role_permissions rp ON rp.permission_id=p.id
           JOIN user_roles ur ON ur.role_id=rp.role_id
           WHERE ur.user_id=?""", (user_id,))}


def has_permission(conn, user_id, permission):
    if user_id is None:
        return False
    row = conn.execute("SELECT is_active FROM users WHERE id=?",
                       (user_id,)).fetchone()
    if not row or not row[0]:
        return False
    return permission in user_permissions(conn, user_id)


def require_permission(conn, user_id, permission):
    if not has_permission(conn, user_id, permission):
        raise PermissionError(f"user {user_id} lacks permission {permission}")
    return True


def user_count(conn):
    conn = adapt_connection(conn)
    return conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]


def needs_bootstrap(conn):
    """True while no user exists: the login page shows the first-admin
    bootstrap hint and ``bootstrap_admin`` is still allowed."""
    return user_count(conn) == 0


def bootstrap_status(conn):
    count = user_count(conn)
    return {"needs_bootstrap": count == 0, "users_exist": count > 0,
            "user_count": count}


# --------------------------------------------------------------------------
# Flask session security + login/RBAC guards (login UI integration)
# --------------------------------------------------------------------------
def session_cookie_secure(env=None):
    """Secure-cookie decision: explicit THE_SYSTEM_COOKIE_SECURE wins;
    otherwise on in production (THE_SYSTEM_ENV=production), off for local
    http://127.0.0.1 development."""
    env = os.environ if env is None else env
    explicit = str(env.get("THE_SYSTEM_COOKIE_SECURE", "")).strip().lower()
    if explicit in ("1", "true", "yes"):
        return True
    if explicit in ("0", "false", "no"):
        return False
    return str(env.get("THE_SYSTEM_ENV", "")).strip().lower() == "production"


def configure_session(app, env=None):
    """Apply hardened session-cookie settings to a Flask app.

    HttpOnly always; SameSite=Lax by default (THE_SYSTEM_COOKIE_SAMESITE
    overrides; 'None' forces Secure); Secure per session_cookie_secure();
    lifetime from THE_SYSTEM_SESSION_HOURS (default 12h). Returns the
    applied config dict. The secret key itself stays the caller's job
    (THE_SYSTEM_SECRET_KEY)."""
    env = os.environ if env is None else env
    samesite = str(env.get("THE_SYSTEM_COOKIE_SAMESITE", "Lax")).strip() \
        or "Lax"
    secure = session_cookie_secure(env) or samesite.lower() == "none"
    try:
        hours = float(env.get("THE_SYSTEM_SESSION_HOURS", "12"))
    except (TypeError, ValueError):
        hours = 12.0
    config = {
        "SESSION_COOKIE_HTTPONLY": True,
        "SESSION_COOKIE_SAMESITE": samesite,
        "SESSION_COOKIE_SECURE": secure,
        "PERMANENT_SESSION_LIFETIME": timedelta(hours=max(hours, 0.25)),
        "SESSION_REFRESH_EACH_REQUEST": True,
    }
    app.config.update(config)
    return config


def login_user_session(user, *, permanent=True):
    """Store the authenticated user in the Flask session (id + cached
    username/roles for cheap guards; DB remains the authority)."""
    from flask import session
    session.clear()
    session["user_id"] = user["id"]
    session["username"] = user.get("username", "")
    session["roles"] = list(user.get("roles") or [])
    session.permanent = permanent
    return user


def logout_user_session():
    from flask import session
    session.clear()


def current_user_id():
    from flask import session
    return session.get("user_id")


def _guard_denied(login_url, api, status, message):
    from flask import jsonify, redirect, request
    wants_api = api or request.path.startswith("/api/")
    if wants_api:
        return jsonify({"error": message}), status
    if status == 401:
        separator = "&" if "?" in login_url else "?"
        return redirect(f"{login_url}{separator}next={request.path}")
    return message, status


def login_required(view=None, *, login_url="/login", api=False):
    """Require a logged-in session user. Page requests redirect to the
    login page (with ?next=), API requests get 401 JSON."""
    import functools

    def decorator(func):
        @functools.wraps(func)
        def wrapped(*args, **kwargs):
            if current_user_id() is None:
                return _guard_denied(login_url, api, 401,
                                     "سجّل الدخول أولًا.")
            return func(*args, **kwargs)
        return wrapped
    return decorator(view) if view is not None else decorator


def role_required(*roles, conn_getter=None, login_url="/login", api=False):
    """Require one of ``roles``. With ``conn_getter`` (callable returning a
    connection) roles are checked live in the DB (deactivation/revocation
    apply immediately); without it the roles cached in the session at
    login are used."""
    import functools

    def decorator(func):
        @functools.wraps(func)
        def wrapped(*args, **kwargs):
            user_id = current_user_id()
            if user_id is None:
                return _guard_denied(login_url, api, 401,
                                     "سجّل الدخول أولًا.")
            if conn_getter is not None:
                conn = adapt_connection(conn_getter())
                user = get_user(conn, user_id)
                if user is None or not user.get("is_active"):
                    logout_user_session()
                    return _guard_denied(login_url, api, 401,
                                         "سجّل الدخول أولًا.")
                held = set(user.get("roles") or [])
            else:
                from flask import session
                held = set(session.get("roles") or [])
            if roles and not held.intersection(roles):
                return _guard_denied(
                    login_url, api, 403,
                    "صلاحياتك لا تسمح بهذا الإجراء.")
            return func(*args, **kwargs)
        return wrapped
    return decorator


def permission_required(permission, *, conn_getter, login_url="/login",
                        api=False):
    """Require a DB-checked permission (see has_permission)."""
    import functools

    def decorator(func):
        @functools.wraps(func)
        def wrapped(*args, **kwargs):
            user_id = current_user_id()
            if user_id is None:
                return _guard_denied(login_url, api, 401,
                                     "سجّل الدخول أولًا.")
            conn = adapt_connection(conn_getter())
            if not has_permission(conn, user_id, permission):
                return _guard_denied(
                    login_url, api, 403,
                    "صلاحياتك لا تسمح بهذا الإجراء.")
            return func(*args, **kwargs)
        return wrapped
    return decorator


# --------------------------------------------------------------------------
# Encrypted API-key store (Fernet; master key only from env / explicit arg)
# --------------------------------------------------------------------------
def generate_master_key():
    """Return a new Fernet master key; store it in THE_SYSTEM_MASTER_KEY."""
    from cryptography.fernet import Fernet
    return Fernet.generate_key().decode("ascii")


def _fernet(master_key=None):
    from cryptography.fernet import Fernet
    key = master_key or os.getenv(MASTER_KEY_ENV, "")
    if not key:
        raise MasterKeyMissingError(
            f"{MASTER_KEY_ENV} is not set: API keys cannot be stored or read. "
            "Generate one with infra.generate_master_key() and set it in the "
            "environment (never commit it).")
    try:
        return Fernet(key.encode("ascii") if isinstance(key, str) else key)
    except (ValueError, TypeError) as exc:
        raise MasterKeyMissingError(
            f"{MASTER_KEY_ENV} is not a valid Fernet key") from exc


class ApiKeyStore:
    """Per-user / per-company API keys, encrypted at rest, never plaintext.

    ``owner_type`` is 'user' (owner_id = users.id) or 'company'
    (owner_id = company identifier string). Listing returns metadata only.
    """

    def __init__(self, conn, master_key=None):
        self.conn = conn
        self._cipher = _fernet(master_key)

    def _validate_owner(self, owner_type, owner_id):
        if owner_type not in ("user", "company"):
            raise ValueError("owner_type must be 'user' or 'company'")
        if owner_id is None or str(owner_id) == "":
            raise ValueError("owner_id is required")
        if owner_type == "user" and not self.conn.execute(
                "SELECT 1 FROM users WHERE id=?", (int(owner_id),)).fetchone():
            raise ValueError(f"unknown user id: {owner_id}")
        return str(owner_id)

    def set_key(self, owner_type, owner_id, provider, api_key, *,
                label="default", actor_user_id=None):
        owner_id = self._validate_owner(owner_type, owner_id)
        if not provider or not api_key:
            raise ValueError("provider and api_key are required")
        ciphertext = self._cipher.encrypt(api_key.encode("utf-8")).decode("ascii")
        hint = "••••" + api_key[-4:] if len(api_key) >= 4 else "••••"
        now = _iso()
        self.conn.execute(
            """INSERT INTO api_keys (owner_type, owner_id, provider, label,
                 ciphertext, key_hint, created_at, updated_at, created_by, updated_by)
               VALUES (?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(owner_type, owner_id, provider, label) DO UPDATE SET
                 ciphertext=excluded.ciphertext, key_hint=excluded.key_hint,
                 updated_at=excluded.updated_at, updated_by=excluded.updated_by""",
            (owner_type, owner_id, provider, label, ciphertext, hint,
             now, now, actor_user_id, actor_user_id))
        self.conn.commit()
        audit(self.conn, "api_key.set", actor_user_id=actor_user_id,
              entity_type="api_key", entity_id=f"{owner_type}:{owner_id}:{provider}:{label}")
        return {"owner_type": owner_type, "owner_id": owner_id,
                "provider": provider, "label": label, "key_hint": hint}

    def get_key(self, owner_type, owner_id, provider, *, label="default"):
        """Decrypt and return the key, or None if not stored."""
        from cryptography.fernet import InvalidToken
        row = self.conn.execute(
            """SELECT ciphertext FROM api_keys WHERE owner_type=? AND owner_id=?
               AND provider=? AND label=?""",
            (owner_type, str(owner_id), provider, label)).fetchone()
        if not row:
            return None
        try:
            return self._cipher.decrypt(row[0].encode("ascii")).decode("utf-8")
        except InvalidToken as exc:
            raise InfraError(
                "stored API key cannot be decrypted (wrong master key?)") from exc

    def delete_key(self, owner_type, owner_id, provider, *,
                   label="default", actor_user_id=None):
        cursor = self.conn.execute(
            """DELETE FROM api_keys WHERE owner_type=? AND owner_id=?
               AND provider=? AND label=?""",
            (owner_type, str(owner_id), provider, label))
        self.conn.commit()
        if cursor.rowcount:
            audit(self.conn, "api_key.delete", actor_user_id=actor_user_id,
                  entity_type="api_key",
                  entity_id=f"{owner_type}:{owner_id}:{provider}:{label}")
        return bool(cursor.rowcount)

    def list_keys(self, owner_type=None, owner_id=None):
        """Metadata only: never ciphertext, never plaintext."""
        clauses, params = [], []
        if owner_type:
            clauses.append("owner_type=?"); params.append(owner_type)
        if owner_id is not None:
            clauses.append("owner_id=?"); params.append(str(owner_id))
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return [dict(r) for r in self.conn.execute(
            f"""SELECT id, owner_type, owner_id, provider, label, key_hint,
                  created_at, updated_at, created_by, updated_by
                FROM api_keys{where} ORDER BY owner_type, owner_id, provider""",
            params)]


def store_api_key(conn, owner_type, owner_id, provider, api_key, **kwargs):
    return ApiKeyStore(conn).set_key(owner_type, owner_id, provider, api_key, **kwargs)


def get_api_key(conn, owner_type, owner_id, provider, **kwargs):
    return ApiKeyStore(conn).get_key(owner_type, owner_id, provider, **kwargs)


# --------------------------------------------------------------------------
# Object storage (local filesystem / S3-compatible), sha256 keys
# --------------------------------------------------------------------------
def _object_key(data, original_name=""):
    digest = hashlib.sha256(data).hexdigest()
    suffix = Path(original_name or "").suffix.lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,10}", suffix or ""):
        suffix = ""
    return f"{digest[:2]}/{digest}{suffix}", digest


def _record_object(conn, key, digest, size, content_type, original_name,
                   backend, metadata, created_by):
    if conn is None:
        return
    conn.execute(
        """INSERT INTO objects (object_key, sha256, size_bytes, content_type,
             original_name, storage_backend, metadata_json, created_at, created_by)
           VALUES (?,?,?,?,?,?,?,?,?)
           ON CONFLICT(object_key) DO UPDATE SET
             content_type=excluded.content_type,
             original_name=excluded.original_name,
             metadata_json=excluded.metadata_json""",
        (key, digest, size, content_type, original_name, backend,
         json.dumps(metadata or {}, ensure_ascii=False), _iso(), created_by))
    conn.commit()


def object_metadata(conn, object_key):
    row = conn.execute("SELECT * FROM objects WHERE object_key=?",
                       (object_key,)).fetchone()
    if not row:
        return None
    item = dict(row)
    item["metadata"] = _loads(item.pop("metadata_json", None), {})
    return item


class LocalObjectStorage:
    """Filesystem object storage; identical bytes dedupe to one object."""

    backend = "local"

    def __init__(self, root, conn=None):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.conn = conn

    def _path(self, object_key):
        path = (self.root / object_key).resolve()
        if self.root.resolve() not in path.parents and path != self.root.resolve():
            raise ValueError(f"invalid object key: {object_key}")
        return path

    def put(self, data, *, original_name="", content_type="application/octet-stream",
            metadata=None, created_by=None):
        if isinstance(data, str):
            data = data.encode("utf-8")
        key, digest = _object_key(data, original_name)
        path = self._path(key)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + f".tmp-{uuid.uuid4().hex}")
            tmp.write_bytes(data)
            os.replace(tmp, path)  # atomic publish
        _record_object(self.conn, key, digest, len(data), content_type,
                       original_name, self.backend, metadata, created_by)
        return {"object_key": key, "sha256": digest, "size_bytes": len(data),
                "content_type": content_type, "storage_backend": self.backend}

    def get(self, object_key):
        path = self._path(object_key)
        if not path.is_file():
            raise KeyError(f"object not found: {object_key}")
        return path.read_bytes()

    def exists(self, object_key):
        return self._path(object_key).is_file()

    def delete(self, object_key):
        path = self._path(object_key)
        existed = path.is_file()
        if existed:
            path.unlink()
        if self.conn is not None:
            self.conn.execute("DELETE FROM objects WHERE object_key=?", (object_key,))
            self.conn.commit()
        return existed

    def presigned_url(self, object_key, expires_seconds=3600):
        raise NotImplementedError(
            "local storage has no presigned URLs; serve via an "
            "access-controlled download route using get()")


class S3ObjectStorage:
    """S3/MinIO storage via boto3 (lazy import; client injectable for tests).

    Config from args or env: S3_BUCKET, S3_ENDPOINT_URL (MinIO),
    S3_REGION/AWS_REGION, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY.
    """

    backend = "s3"

    def __init__(self, bucket=None, *, endpoint_url=None, region=None,
                 access_key=None, secret_key=None, conn=None, client=None):
        self.bucket = bucket or os.getenv("S3_BUCKET", "")
        if not self.bucket:
            raise InfraError("S3 bucket is required (arg or S3_BUCKET env)")
        self.conn = conn
        if client is not None:
            self._client = client
        else:
            try:
                import boto3
            except ImportError as exc:
                raise InfraError(
                    "boto3 is not installed; add boto3 to requirements to use "
                    "S3ObjectStorage (LocalObjectStorage needs no extra deps)"
                ) from exc
            self._client = boto3.client(
                "s3",
                endpoint_url=endpoint_url or os.getenv("S3_ENDPOINT_URL") or None,
                region_name=region or os.getenv("S3_REGION")
                or os.getenv("AWS_REGION") or "us-east-1",
                aws_access_key_id=access_key or os.getenv("AWS_ACCESS_KEY_ID"),
                aws_secret_access_key=secret_key
                or os.getenv("AWS_SECRET_ACCESS_KEY"))

    def ensure_bucket(self):
        try:
            self._client.head_bucket(Bucket=self.bucket)
        except Exception:
            self._client.create_bucket(Bucket=self.bucket)

    def put(self, data, *, original_name="", content_type="application/octet-stream",
            metadata=None, created_by=None):
        if isinstance(data, str):
            data = data.encode("utf-8")
        key, digest = _object_key(data, original_name)
        if not self.exists(key):
            self._client.put_object(Bucket=self.bucket, Key=key, Body=data,
                                    ContentType=content_type)
        _record_object(self.conn, key, digest, len(data), content_type,
                       original_name, self.backend, metadata, created_by)
        return {"object_key": key, "sha256": digest, "size_bytes": len(data),
                "content_type": content_type, "storage_backend": self.backend}

    def get(self, object_key):
        response = self._client.get_object(Bucket=self.bucket, Key=object_key)
        return response["Body"].read()

    def exists(self, object_key):
        try:
            self._client.head_object(Bucket=self.bucket, Key=object_key)
            return True
        except Exception:
            return False

    def delete(self, object_key):
        self._client.delete_object(Bucket=self.bucket, Key=object_key)
        if self.conn is not None:
            self.conn.execute("DELETE FROM objects WHERE object_key=?", (object_key,))
            self.conn.commit()
        return True

    def presigned_url(self, object_key, expires_seconds=3600):
        return self._client.generate_presigned_url(
            "get_object", Params={"Bucket": self.bucket, "Key": object_key},
            ExpiresIn=int(expires_seconds))


def object_storage_from_env(conn=None):
    """S3 when S3_BUCKET is set, else local under OBJECT_STORAGE_DIR."""
    if os.getenv("S3_BUCKET"):
        return S3ObjectStorage(conn=conn)
    return LocalObjectStorage(os.getenv("OBJECT_STORAGE_DIR", "data/objects"),
                              conn=conn)


# --------------------------------------------------------------------------
# Durable job queue: lease + heartbeat + stale recovery + idempotency
# --------------------------------------------------------------------------
def _job_dict(row):
    if row is None:
        return None
    job = dict(row)
    job["payload"] = _loads(job.pop("payload_json", None), {})
    job["result"] = _loads(job.pop("result_json", None), {})
    return job


def enqueue(conn, job_type, payload=None, *, queue_name="default",
            idempotency_key=None, priority=0, max_attempts=3,
            delay_seconds=0, created_by=None):
    """Enqueue; same idempotency_key returns the existing job unchanged.

    Returns (job, created)."""
    now = _now()
    job_id = uuid.uuid4().hex
    cursor = conn.execute(
        """INSERT OR IGNORE INTO job_queue (id, queue_name, job_type, payload_json,
             status, priority, attempts, max_attempts, idempotency_key,
             available_at, created_at, updated_at, created_by, updated_by)
           VALUES (?,?,?,?,'queued',?,0,?,?,?,?,?,?,?)""",
        (job_id, queue_name, job_type,
         json.dumps(payload or {}, ensure_ascii=False), int(priority),
         int(max_attempts), idempotency_key or job_id,
         _iso(now + timedelta(seconds=delay_seconds)), _iso(now), _iso(now),
         created_by, created_by))
    conn.commit()
    row = conn.execute("SELECT * FROM job_queue WHERE idempotency_key=?",
                       (idempotency_key or job_id,)).fetchone()
    return _job_dict(row), bool(cursor.rowcount)


def get_job(conn, job_id):
    return _job_dict(conn.execute(
        "SELECT * FROM job_queue WHERE id=?", (job_id,)).fetchone())


def list_jobs(conn, *, queue_name=None, status=None, limit=100):
    clauses, params = [], []
    if queue_name:
        clauses.append("queue_name=?"); params.append(queue_name)
    if status:
        clauses.append("status=?"); params.append(status)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    return [_job_dict(r) for r in conn.execute(
        f"SELECT * FROM job_queue{where} ORDER BY created_at DESC LIMIT ?",
        (*params, max(1, min(int(limit), 1000))))]


def recover_stale(conn, *, now=None):
    """Requeue (or dead-letter) running jobs whose lease has expired."""
    now_iso = _iso(now)
    rows = conn.execute(
        """SELECT id, attempts, max_attempts FROM job_queue
           WHERE status='running' AND lease_expires_at IS NOT NULL
             AND lease_expires_at < ?""", (now_iso,)).fetchall()
    for job_id, attempts, max_attempts in rows:
        status = "dead" if attempts >= max_attempts else "queued"
        conn.execute(
            """UPDATE job_queue SET status=?, lease_owner=NULL,
                 lease_expires_at=NULL, available_at=?, updated_at=?,
                 last_error=CASE WHEN last_error='' THEN 'lease expired (worker lost)'
                                 ELSE last_error END
               WHERE id=? AND status='running'""",
            (status, now_iso, now_iso, job_id))
    conn.commit()
    return len(rows)


def claim(conn, worker_id, *, queue_name="default", lease_seconds=60,
          job_types=None, recover_first=True):
    """Atomically claim the next available job; None if queue is empty.

    The conditional UPDATE (status='queued') is the lock: concurrent
    claimers on separate connections cannot both win the same job."""
    if job_types is not None and len(job_types) == 0:
        return None
    if recover_first:
        recover_stale(conn)
    type_clause, params = "", [queue_name, _iso()]
    if job_types:
        type_clause = f" AND job_type IN ({','.join('?' * len(job_types))})"
        params += list(job_types)
    for _ in range(10):
        row = conn.execute(
            f"""SELECT id FROM job_queue WHERE queue_name=? AND status='queued'
                  AND available_at<=?{type_clause}
                ORDER BY priority DESC, created_at ASC LIMIT 1""",
            params).fetchone()
        if not row:
            return None
        now = _now()
        cursor = conn.execute(
            """UPDATE job_queue SET status='running', lease_owner=?,
                 lease_expires_at=?, heartbeat_at=?, attempts=attempts+1,
                 updated_at=?
               WHERE id=? AND status='queued'""",
            (worker_id, _iso(now + timedelta(seconds=lease_seconds)),
             _iso(now), _iso(now), row[0]))
        conn.commit()
        if cursor.rowcount == 1:
            return get_job(conn, row[0])
        # Lost the race for this job; try the next candidate.
    return None


def heartbeat(conn, job_id, worker_id, *, lease_seconds=60):
    now = _now()
    cursor = conn.execute(
        """UPDATE job_queue SET heartbeat_at=?, lease_expires_at=?, updated_at=?
           WHERE id=? AND status='running' AND lease_owner=?""",
        (_iso(now), _iso(now + timedelta(seconds=lease_seconds)), _iso(now),
         job_id, worker_id))
    conn.commit()
    return bool(cursor.rowcount)


def complete(conn, job_id, worker_id, result=None):
    now = _iso()
    cursor = conn.execute(
        """UPDATE job_queue SET status='succeeded', result_json=?,
             lease_owner=NULL, lease_expires_at=NULL, completed_at=?,
             updated_at=? WHERE id=? AND status='running' AND lease_owner=?""",
        (json.dumps(result or {}, ensure_ascii=False), now, now,
         job_id, worker_id))
    conn.commit()
    return bool(cursor.rowcount)


def fail(conn, job_id, worker_id, error, *, retry_delay_seconds=None):
    """Fail a claimed job: requeue with backoff, or dead-letter at max."""
    job = get_job(conn, job_id)
    if not job or job["status"] != "running" or job["lease_owner"] != worker_id:
        return False
    now = _now()
    if job["attempts"] >= job["max_attempts"]:
        status, available = "dead", _iso(now)
    else:
        status = "queued"
        delay = (retry_delay_seconds if retry_delay_seconds is not None
                 else min(300, 5 * (2 ** max(0, job["attempts"] - 1))))
        available = _iso(now + timedelta(seconds=delay))
    cursor = conn.execute(
        """UPDATE job_queue SET status=?, last_error=?, available_at=?,
             lease_owner=NULL, lease_expires_at=NULL, updated_at=?
           WHERE id=? AND status='running' AND lease_owner=?""",
        (status, str(error)[:2000], available, _iso(now), job_id, worker_id))
    conn.commit()
    return bool(cursor.rowcount)


def run_worker(db_path=None, handlers=None, *, queue_name="default",
               once=False, poll_seconds=2.0, lease_seconds=120,
               worker_id=None):
    """Worker loop: claim -> handler(payload, job) -> complete/fail.

    ``db_path`` may be a PostgreSQL URL (production), a SQLite path
    (dev/test), a Store, an open connection, or None for ``DATABASE_URL``
    (falling back to ``opportunities.db``). A worker that dies mid-job is
    resumed by lease expiry: the next claim recovers the stale lease and
    requeues (or dead-letters) the job — restart-safe on both backends.
    Only job_types present in ``handlers`` are claimed, so an unconfigured
    worker never consumes (or dead-letters) jobs it cannot run; it still
    recovers stale leases. Parent registers real handlers at integration.
    Returns number of jobs processed (useful with once=True in tests)."""
    import time
    handlers = handlers or {}
    worker_id = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
    own_connection = True
    if db_path is not None and hasattr(db_path, "execute"):
        conn, own_connection = adapt_connection(db_path), False
    elif db_path is not None and hasattr(db_path, "connection"):
        conn, own_connection = db_path.connection, False
    else:
        from store import connect_database
        target = db_path or os.getenv("DATABASE_URL") or "opportunities.db"
        conn = connect_database(str(target))
    conn = ensure_infra_schema(conn)
    processed = 0
    try:
        while True:
            job = claim(conn, worker_id, queue_name=queue_name,
                        lease_seconds=lease_seconds,
                        job_types=list(handlers) or [])
            if job is None:
                recover_stale(conn)
                if once:
                    return processed
                time.sleep(poll_seconds)
                continue
            try:
                result = handlers[job["job_type"]](job["payload"], job)
                complete(conn, job["id"], worker_id, result)
            except Exception as exc:  # handler failure -> retry/dead-letter
                fail(conn, job["id"], worker_id, f"{type(exc).__name__}: {exc}")
            processed += 1
            if once:
                return processed
    finally:
        if own_connection:
            conn.close()


# --------------------------------------------------------------------------
# Opportunity duplicate prevention at the DB level (findings 14, 23)
# --------------------------------------------------------------------------
_ARABIC_MARKS = re.compile(r"[\u064b-\u0652\u0640]")


def normalize_key_part(text):
    text = unicodedata.normalize("NFKC", text or "")
    text = _ARABIC_MARKS.sub("", text)
    text = text.translate(str.maketrans({
        "إ": "ا", "أ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي",
        "٠": "0", "١": "1", "٢": "2", "٣": "3", "٤": "4",
        "٥": "5", "٦": "6", "٧": "7", "٨": "8", "٩": "9"}))
    return " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split())


def title_org_key(title, organization):
    """Main-site duplicate key (title+organization), or None if either is
    empty (the partial unique index then does not apply)."""
    title_n, org_n = normalize_key_part(title), normalize_key_part(organization)
    if not title_n or not org_n:
        return None
    return f"{title_n}|{org_n}"


def ensure_opportunity_constraints(conn):
    """Unique fingerprint + partial unique (category, title_org_key).

    Creates a minimal opportunities table on a fresh DB; on the existing
    store DB it adds title_org_key/created_by/updated_by, backfills the
    key, then builds the indexes. Existing duplicates raise InfraError
    (deduplicate first) instead of silently keeping a broken constraint."""
    conn = adapt_connection(conn)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS opportunities (
            id INTEGER PRIMARY KEY, category TEXT, fingerprint TEXT,
            canonical_url TEXT, reference TEXT, organization TEXT,
            deadline TEXT, title TEXT, sector TEXT, organization_type TEXT,
            country TEXT, city TEXT, source_id TEXT, publisher_type TEXT,
            row_json TEXT, raw_id INTEGER, amendment_of INTEGER,
            status TEXT DEFAULT 'ready', created_at TEXT, updated_at TEXT,
            title_org_key TEXT, created_by INTEGER, updated_by INTEGER
        )""")
    existing = {r[1] for r in conn.execute("PRAGMA table_info(opportunities)")}
    for column, decl in {"title_org_key": "TEXT", "created_by": "INTEGER",
                         "updated_by": "INTEGER", "amendment_of": "INTEGER"}.items():
        if column not in existing:
            conn.execute(f"ALTER TABLE opportunities ADD COLUMN {column} {decl}")
    for opp_id, title, org in conn.execute(
            "SELECT id, title, organization FROM opportunities"
            " WHERE title_org_key IS NULL").fetchall():
        key = title_org_key(title, org)
        if key:
            conn.execute("UPDATE opportunities SET title_org_key=? WHERE id=?",
                         (key, opp_id))
    try:
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS opportunities_fingerprint_uidx"
                     " ON opportunities(fingerprint) WHERE fingerprint IS NOT NULL"
                     " AND fingerprint<>''")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS opportunities_title_org_uidx"
                     " ON opportunities(category, title_org_key)"
                     " WHERE title_org_key IS NOT NULL AND title_org_key<>''"
                     " AND amendment_of IS NULL")
    except Exception as exc:
        if not _is_unique_violation(exc):
            raise
        conn.rollback()
        raise InfraError(
            "existing opportunities contain duplicate fingerprint or "
            "(category, title+organization) rows; deduplicate before "
            f"building unique indexes: {exc}") from exc
    conn.commit()


def insert_opportunity_unique(conn, *, category, title, organization, fingerprint,
                              canonical_url="", deadline="", status="ready",
                              source_id="", publisher_type="", row=None,
                              created_by=None):
    """Insert unless fingerprint or (category,title+org) already exists.

    Race-safe: the unique indexes decide, ON CONFLICT DO NOTHING absorbs
    the loser. Returns (opportunity_id, inserted)."""
    conn = adapt_connection(conn)
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table'"
                        " AND name='opportunities'").fetchone():
        ensure_opportunity_constraints(conn)
    columns = {r[1] for r in conn.execute("PRAGMA table_info(opportunities)")}
    values = {"category": category, "fingerprint": fingerprint,
              "canonical_url": canonical_url, "organization": organization,
              "deadline": deadline, "title": title, "source_id": source_id,
              "publisher_type": publisher_type, "status": status,
              "title_org_key": title_org_key(title, organization),
              "row_json": json.dumps(row or {}, ensure_ascii=False),
              "created_at": _iso(), "updated_at": _iso(),
              "created_by": created_by, "updated_by": created_by}
    values = {k: v for k, v in values.items() if k in columns}
    names = ", ".join(values)
    cursor = conn.execute(
        f"INSERT INTO opportunities ({names}) VALUES ({','.join('?' * len(values))})"
        " ON CONFLICT DO NOTHING", tuple(values.values()))
    conn.commit()
    if cursor.rowcount == 1:
        return cursor.lastrowid, True
    key = title_org_key(title, organization)
    existing = conn.execute(
        "SELECT id FROM opportunities WHERE fingerprint=?", (fingerprint,)).fetchone()
    if existing is None and key:
        existing = conn.execute(
            "SELECT id FROM opportunities WHERE category=? AND title_org_key=?"
            " AND amendment_of IS NULL", (category, key)).fetchone()
    return (existing[0] if existing else None), False


# --------------------------------------------------------------------------
# Backup / restore with checksum verification (finding 17)
# --------------------------------------------------------------------------
def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sqlite_counts(conn):
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
        " AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '%_fts%' ORDER BY name")]
    return {t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            for t in tables}


def backup_sqlite(db_path, dest_path=None, *, overwrite=False):
    """Consistent online backup (sqlite backup API) + sha256 manifest."""
    db_path = Path(db_path)
    if not db_path.is_file():
        raise InfraError(f"database not found: {db_path}")
    if dest_path is None:
        stamp = _now().strftime("%Y%m%dT%H%M%SZ")
        dest_path = db_path.with_name(f"{db_path.stem}-backup-{stamp}.db")
    dest_path = Path(dest_path)
    if dest_path.exists() and not overwrite:
        raise InfraError(f"backup destination exists: {dest_path} (overwrite=True to replace)")
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    source = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30)
    try:
        counts = _sqlite_counts(source)
        dest = sqlite3.connect(str(dest_path))
        try:
            source.backup(dest)
        finally:
            dest.close()
    finally:
        source.close()
    manifest = {"kind": "sqlite", "source": str(db_path),
                "backup": str(dest_path), "created_at": _iso(),
                "sha256": _sha256_file(dest_path),
                "size_bytes": dest_path.stat().st_size, "counts": counts}
    Path(str(dest_path) + ".manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def verify_backup(backup_path):
    """Checksum (vs manifest, when present) + integrity_check + counts."""
    backup_path = Path(backup_path)
    if not backup_path.is_file():
        raise InfraError(f"backup not found: {backup_path}")
    manifest_path = Path(str(backup_path) + ".manifest.json")
    manifest = (json.loads(manifest_path.read_text(encoding="utf-8"))
                if manifest_path.is_file() else None)
    checksum = _sha256_file(backup_path)
    if manifest and manifest.get("sha256") != checksum:
        raise InfraError(
            f"backup checksum mismatch: manifest {manifest.get('sha256')} "
            f"!= actual {checksum} (file corrupted or tampered)")
    conn = sqlite3.connect(f"file:{backup_path}?mode=ro", uri=True)
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        counts = _sqlite_counts(conn)
    finally:
        conn.close()
    if integrity != "ok":
        raise InfraError(f"backup integrity_check failed: {integrity}")
    if manifest and manifest.get("counts") not in (None, counts):
        raise InfraError(f"backup row counts differ from manifest: {counts}")
    return {"backup": str(backup_path), "sha256": checksum,
            "size_bytes": backup_path.stat().st_size, "counts": counts,
            "manifest": manifest}


def restore_sqlite(backup_path, dest_path, *, overwrite=False):
    """Verify checksum/integrity, then restore; verify counts afterwards."""
    report = verify_backup(backup_path)
    dest_path = Path(dest_path)
    if dest_path.exists() and not overwrite:
        raise InfraError(f"restore destination exists: {dest_path} (overwrite=True to replace)")
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest_path.with_suffix(dest_path.suffix + f".restore-{uuid.uuid4().hex}")
    source = sqlite3.connect(f"file:{backup_path}?mode=ro", uri=True)
    try:
        dest = sqlite3.connect(str(tmp))
        try:
            source.backup(dest)
        finally:
            dest.close()
    finally:
        source.close()
    os.replace(tmp, dest_path)
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(dest_path) + suffix)
        if sidecar.exists():
            sidecar.unlink()
    conn = sqlite3.connect(f"file:{dest_path}?mode=ro", uri=True)
    try:
        restored_counts = _sqlite_counts(conn)
    finally:
        conn.close()
    if restored_counts != report["counts"]:
        raise InfraError(
            f"restored counts {restored_counts} != backup counts {report['counts']}")
    return {**report, "restored_to": str(dest_path), "counts": restored_counts}


def backup_postgres(database_url, dest_path, *, overwrite=False,
                    timeout=600):
    """pg_dump (custom format) + sha256 manifest. Needs pg_dump on PATH."""
    dest_path = Path(dest_path)
    if dest_path.exists() and not overwrite:
        raise InfraError(f"backup destination exists: {dest_path}")
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    if not shutil.which("pg_dump"):
        raise InfraError("pg_dump not found on PATH; install postgresql-client")
    try:
        subprocess.run(["pg_dump", "--format=custom", "--file",
                        str(dest_path), database_url],
                       check=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise InfraError(f"pg_dump timed out after {timeout}s") from exc
    manifest = {"kind": "postgres", "backup": str(dest_path),
                "created_at": _iso(), "sha256": _sha256_file(dest_path),
                "size_bytes": dest_path.stat().st_size}
    Path(str(dest_path) + ".manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def restore_postgres(backup_path, database_url, *, clean=False,
                     timeout=600):
    """Verify checksum vs manifest, then pg_restore.

    With clean=True existing objects are dropped first (--if-exists, so a
    partially-restored database can be restored again). Stop the app /
    close its connections first: open connections block the DROP locks
    and the restore will time out instead of hanging forever."""
    backup_path = Path(backup_path)
    manifest_path = Path(str(backup_path) + ".manifest.json")
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("sha256") != _sha256_file(backup_path):
            raise InfraError("backup checksum mismatch (corrupted or tampered)")
    if not shutil.which("pg_restore"):
        raise InfraError("pg_restore not found on PATH; install postgresql-client")
    command = ["pg_restore", "--dbname", database_url, "--no-owner"]
    if clean:
        command += ["--clean", "--if-exists"]
    command.append(str(backup_path))
    try:
        subprocess.run(command, check=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise InfraError(
            f"pg_restore timed out after {timeout}s; close application "
            "connections to the database and retry") from exc
    return {"backup": str(backup_path), "sha256": _sha256_file(backup_path),
            "restored": True}


def _looks_like_postgres_url(value):
    return isinstance(value, str) and value.strip().lower().startswith(
        ("postgres://", "postgresql://"))


def backup_database(source, dest_path=None, *, overwrite=False):
    """Backup dispatch: PostgreSQL URL -> pg_dump, SQLite path -> online
    backup. Both write a sha256 manifest beside the backup."""
    if _looks_like_postgres_url(str(source)):
        if dest_path is None:
            stamp = _now().strftime("%Y%m%dT%H%M%SZ")
            dest_path = Path(f"thesys-backup-{stamp}.dump")
        return backup_postgres(str(source), dest_path, overwrite=overwrite)
    return backup_sqlite(source, dest_path, overwrite=overwrite)


def restore_database(backup_path, target, *, overwrite=False, clean=False):
    """Restore dispatch mirroring backup_database (checksum verified)."""
    if _looks_like_postgres_url(str(target)):
        return restore_postgres(backup_path, str(target), clean=clean)
    return restore_sqlite(backup_path, target, overwrite=overwrite)
