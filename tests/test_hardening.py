"""Regression tests for user-reported hardening issues (2026-12-17)."""
import io
import json
import threading
import time
import zipfile
from pathlib import Path

import pytest

import app as app_module
from extractors import FetchError, Fetcher
from registry import Source
from schemas import empty_row
from store import Store


@pytest.fixture()
def client(tmp_path):
    app_module.app.config["OPPORTUNITIES_DB"] = str(tmp_path / "test.db")
    app_module.app.config["SOURCE_REGISTRY"] = str(tmp_path / "missing.json")
    app_module._store = None
    yield app_module.app.test_client()
    app_module._store = None
    app_module.app.config.pop("OPPORTUNITIES_DB", None)
    app_module.app.config.pop("SOURCE_REGISTRY", None)
    app_module.app.config.pop("THE_SYSTEM_API_TOKEN", None)


def _seed_events(store, count=3):
    source = Source(id="SRC-T", name="Test", category="events",
                    url="https://example.org/events", adapter="rss")
    for i in range(count):
        row = empty_row("events")
        row.update({"Event Name(required)": f"Summit {i}",
                    "Event Link": f"https://example.org/{i}",
                    "Start Date (required)": "2027-04-01",
                    "Event Location (required)": "Cairo", "Sector": "Technology"})
        store.upsert_opportunity("events", row, source=source)


# 1. pagination validation -------------------------------------------------
def test_pagination_non_numeric_is_400_not_500(client):
    assert client.get("/api/sections/events/opportunities?limit=abc").status_code == 400
    assert client.get("/api/sections/events/opportunities?offset=xyz").status_code == 400


def test_pagination_negative_limit_cannot_bypass_cap(client):
    _seed_events(app_module.opportunities_store(), 3)
    resp = client.get("/api/sections/events/opportunities?limit=-1&offset=-5")
    assert resp.status_code == 200
    assert len(resp.get_json()["results"]) == 1  # clamped to 1, not unlimited
    resp = client.get("/api/sections/events/opportunities?limit=99999")
    assert len(resp.get_json()["results"]) == 3


# 2. source.zip completeness + registry error surfacing --------------------
def test_source_zip_contains_sources_json_and_modules(client):
    resp = client.get("/source.zip")
    assert resp.status_code == 200
    assert "the-system.zip" in resp.headers["Content-Disposition"]
    names = zipfile.ZipFile(io.BytesIO(resp.data)).namelist()
    for expected in ("the-system/sources.json", "the-system/schemas.py",
                     "the-system/extractors.py", "the-system/registry.py",
                     "the-system/store.py", "the-system/quality.py",
                     "the-system/pipeline.py", "the-system/templates/sections.html"):
        assert expected in names, expected


def test_missing_registry_is_explicit_error_not_silent_empty(client):
    payload = client.get("/api/sources").get_json()
    assert payload["registry_error"]
    assert "not found" in payload["registry_error"]
    assert client.post("/api/sources/sync").status_code == 503


# 3. store thread safety ----------------------------------------------------
def test_store_concurrent_threads(tmp_path):
    store = Store(str(tmp_path / "concurrent.db"))
    source = Source(id="SRC-T", name="Test", category="events",
                    url="https://example.org/events", adapter="rss")
    errors = []

    def worker(n):
        try:
            for i in range(10):
                row = empty_row("events")
                row.update({"Event Name(required)": f"Event {n}-{i}",
                            "Event Link": f"https://example.org/{n}/{i}",
                            "Start Date (required)": "2027-04-01",
                            "Event Location (required)": "Cairo"})
                store.upsert_opportunity("events", row, source=source)
                store.search("", category="events", limit=5)
        except Exception as error:  # pragma: no cover - failure path
            errors.append(error)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(store.search("", category="events", limit=200)) == 60


# 4+5. async scan jobs, 409 guard, GET sources read-only --------------------
def test_source_scan_is_async_with_409_guard(client, tmp_path, monkeypatch):
    registry = tmp_path / "sources.json"
    registry.write_text(json.dumps({"sources": [
        {"id": "SRC-1", "name": "A", "category": "grants",
         "url": "https://example.org/grants", "adapter": "rss", "priority": 1},
    ]}), encoding="utf-8")
    app_module.app.config["SOURCE_REGISTRY"] = str(registry)
    app_module._store = None

    started = threading.Event()
    release = threading.Event()

    def fake_run(source, store, provider=None, api_key=None):
        started.set()
        release.wait(timeout=10)
        return {"inserted": 7}

    monkeypatch.setattr(app_module, "run_source", fake_run)
    resp = client.post("/api/sources/grants/SRC-1/scan", json={})
    assert resp.status_code == 202
    job_id = resp.get_json()["job_id"]
    assert started.wait(timeout=5)
    # duplicate while in flight -> 409, and GET /api/sources does not write
    assert client.post("/api/sources/grants/SRC-1/scan", json={}).status_code == 409
    before = app_module.opportunities_store().list_sources()
    client.get("/api/sources")
    after = app_module.opportunities_store().list_sources()
    assert before == after
    release.set()
    for _ in range(50):
        job = client.get(f"/api/source-scan-jobs/{job_id}").get_json()
        if job["status"] == "done":
            break
        time.sleep(0.1)
    assert job["status"] == "done"
    assert job["stats"] == {"inserted": 7}
    assert client.get("/api/source-scan-jobs/nope").status_code == 404


# 6. fetcher size cap + user agent ------------------------------------------
class _StreamResponse:
    status_code = 200
    ok = True
    url = "https://example.org/big"

    def __init__(self, chunks, headers=None):
        self._chunks = chunks
        self.headers = headers or {"Content-Type": "text/html"}
        self.closed = False

    def iter_content(self, chunk_size=65536):
        yield from self._chunks

    def close(self):
        self.closed = True


def test_fetcher_caps_response_size_and_sends_user_agent():
    seen = {}

    class Session:
        def request(self, method, url, timeout=None, json=None, headers=None,
                    verify=True, stream=False):
            seen.update(headers=headers, stream=stream)
            return _StreamResponse([b"x" * 600, b"y" * 600])

    fetcher = Fetcher(session=Session(), min_interval=0, sleep=lambda s: None,
                      max_bytes=1000)
    with pytest.raises(FetchError, match="size cap"):
        fetcher.fetch("https://example.org/big")
    assert seen["stream"] is True
    assert seen["headers"]["User-Agent"].startswith("TheSystem/1.0")


def test_fetcher_content_length_precheck():
    class Session:
        def request(self, method, url, timeout=None, json=None, headers=None,
                    verify=True, stream=False):
            return _StreamResponse([b"small"], headers={
                "Content-Type": "text/html", "Content-Length": "99999999"})

    fetcher = Fetcher(session=Session(), min_interval=0, sleep=lambda s: None,
                      max_bytes=1000)
    with pytest.raises(FetchError, match="size cap"):
        fetcher.fetch("https://example.org/big")


# 7. optional bearer token ---------------------------------------------------
def test_api_token_guards_mutating_and_export_endpoints(client):
    app_module.app.config["THE_SYSTEM_API_TOKEN"] = "secret-token"
    assert client.post("/api/sources/sync").status_code == 401
    assert client.get("/api/sections/events/export.json").status_code == 401
    assert client.post("/api/review/1", json={"status": "ready"}).status_code == 401
    headers = {"Authorization": "Bearer secret-token"}
    assert client.get("/api/sections/events/export.json", headers=headers).status_code == 200
    assert client.post("/api/review/1", json={"status": "ready"},
                       headers=headers).status_code == 200
    # read-only endpoints stay open
    assert client.get("/api/sources").status_code == 200
