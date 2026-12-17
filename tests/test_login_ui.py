"""Login UI tests: templates/login.html + templates/admin_users.html
rendering and the infra session/RBAC guard helpers, exercised through a
minimal Flask app wired the way the coordinator will wire app.py
(POST /login form, session user_id, /api/admin/users contract)."""
import sqlite3
from pathlib import Path

import pytest
from flask import Flask, jsonify, redirect, render_template, request, session

import infra

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture()
def conn(tmp_path):
    connection = sqlite3.connect(tmp_path / "login.db", timeout=30)
    connection.row_factory = sqlite3.Row
    infra.ensure_infra_schema(connection)
    yield connection
    connection.close()


@pytest.fixture()
def app(conn):
    flask_app = Flask(__name__, template_folder=str(REPO / "templates"))
    flask_app.secret_key = "test-secret"
    infra.configure_session(flask_app, env={})

    def conn_getter():
        return conn

    @flask_app.get("/login")
    def login_page():
        return render_template(
            "login.html", error=request.args.get("error", ""),
            bootstrap_needed=infra.needs_bootstrap(conn),
            next=request.args.get("next", ""))

    @flask_app.post("/login")
    def login_submit():
        user = infra.authenticate(
            conn, request.form.get("username", ""),
            request.form.get("password", ""),
            ip_address=request.remote_addr or "")
        if user is None:
            return render_template(
                "login.html",
                error="اسم المستخدم أو كلمة المرور غير صحيحة.",
                bootstrap_needed=infra.needs_bootstrap(conn),
                username=request.form.get("username", "")), 401
        infra.login_user_session(user)
        return redirect(request.form.get("next") or "/")

    @flask_app.post("/logout")
    def logout():
        infra.logout_user_session()
        return redirect("/login")

    @flask_app.get("/admin/users")
    @infra.role_required("admin", conn_getter=conn_getter)
    def admin_users_page():
        user = infra.get_user(conn, session.get("user_id"))
        return render_template("admin_users.html", current_user=user,
                               users=infra.list_users(conn))

    @flask_app.get("/protected")
    @infra.login_required
    def protected():
        return "protected-ok"

    @flask_app.get("/api/thing")
    @infra.login_required(api=True)
    def api_thing():
        return jsonify({"ok": True})

    @flask_app.get("/api/admin-thing")
    @infra.permission_required("users:manage", conn_getter=conn_getter)
    def api_admin_thing():
        return jsonify({"ok": True})

    return flask_app


@pytest.fixture()
def client(app):
    return app.test_client()


# ---------------------------------------------------------------- templates
def test_login_template_contract():
    html = (REPO / "templates" / "login.html").read_text(encoding="utf-8")
    assert 'dir="rtl"' in html and 'lang="ar"' in html
    assert "Cairo" in html
    assert 'method="post" action="/login"' in html
    assert 'name="username"' in html and 'name="password"' in html
    assert "/api/auth/bootstrap" in html  # first-admin bootstrap hint/form


def test_admin_users_template_contract():
    html = (REPO / "templates" / "admin_users.html").read_text(
        encoding="utf-8")
    assert 'dir="rtl"' in html and "Cairo" in html
    assert "/api/admin/users" in html
    assert "/activate" in html and "/roles" in html
    assert 'action="/logout"' in html  # logout button snippet
    assert "تسجيل الخروج" in html


def test_login_page_bootstrap_hint_and_error(client, conn):
    page = client.get("/login")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert "تسجيل الدخول" in body
    assert "إنشاء حساب المدير الأول" in body  # no users yet

    infra.bootstrap_admin(conn, "boss", "correct horse battery")
    body = client.get("/login").get_data(as_text=True)
    assert "إنشاء حساب المدير الأول" not in body

    failed = client.post("/login", data={"username": "boss",
                                         "password": "wrong password"})
    assert failed.status_code == 401
    assert "غير صحيحة" in failed.get_data(as_text=True)


# ------------------------------------------------------------------- guards
def test_login_flow_and_guards(client, conn):
    admin = infra.bootstrap_admin(conn, "boss", "correct horse battery")
    viewer = infra.create_user(conn, "view1", "viewer-password")

    # Unauthenticated: page redirects to /login, API gets 401 JSON.
    page = client.get("/protected")
    assert page.status_code == 302 and "/login" in page.headers["Location"]
    api = client.get("/api/thing")
    assert api.status_code == 401 and api.get_json()["error"]

    # Viewer logs in: protected ok, admin page/permission denied.
    response = client.post("/login", data={"username": "view1",
                                           "password": "viewer-password"})
    assert response.status_code == 302
    assert client.get("/protected").get_data(as_text=True) == "protected-ok"
    assert client.get("/admin/users").status_code == 403
    assert client.get("/api/admin-thing").status_code == 403

    # Deactivation applies immediately to DB-checked guards.
    infra.set_user_active(conn, viewer["id"], False,
                          actor_user_id=admin["id"])
    denied = client.get("/admin/users")
    assert denied.status_code in (302, 401, 403)
    client.post("/logout")

    # Admin logs in: admin users page renders with the user list.
    client.post("/login", data={"username": "boss",
                                "password": "correct horse battery"})
    page = client.get("/admin/users")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert "إدارة المستخدمين" in body and "boss" in body
    assert client.get("/api/admin-thing").status_code == 200

    # Logout clears the session.
    client.post("/logout")
    assert client.get("/protected").status_code == 302


def test_session_config_security():
    flask_app = Flask(__name__)
    config = infra.configure_session(flask_app, env={})
    assert config["SESSION_COOKIE_HTTPONLY"] is True
    assert config["SESSION_COOKIE_SAMESITE"] == "Lax"
    assert config["SESSION_COOKIE_SECURE"] is False  # local http dev

    production = infra.configure_session(
        Flask(__name__), env={"THE_SYSTEM_ENV": "production"})
    assert production["SESSION_COOKIE_SECURE"] is True

    explicit_off = infra.configure_session(
        Flask(__name__), env={"THE_SYSTEM_ENV": "production",
                              "THE_SYSTEM_COOKIE_SECURE": "0"})
    assert explicit_off["SESSION_COOKIE_SECURE"] is False

    samesite_none = infra.configure_session(
        Flask(__name__), env={"THE_SYSTEM_COOKIE_SAMESITE": "None"})
    assert samesite_none["SESSION_COOKIE_SECURE"] is True


def test_bootstrap_status_helpers(conn):
    assert infra.needs_bootstrap(conn)
    assert infra.bootstrap_status(conn) == {
        "needs_bootstrap": True, "users_exist": False, "user_count": 0}
    infra.bootstrap_admin(conn, "boss", "correct horse battery")
    assert not infra.needs_bootstrap(conn)
    assert infra.bootstrap_status(conn)["user_count"] == 1
