import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as app_module
from store import Store
import usage as usage_mod

def client(tmp_path):
    app_module.app.config.update(TESTING=True, OPPORTUNITIES_DB=str(tmp_path/"t.db"), DATABASE_URL=None)
    app_module._store = Store(str(tmp_path/"t.db"))
    app_module.sync_registry(app_module._store)
    return app_module.app.test_client()

def test_login_usage_quality_flow(tmp_path):
    c = client(tmp_path)
    assert c.get("/login").status_code == 200
    r = c.post("/api/auth/bootstrap", json={"username":"admin","password":"secret-pass-1"})
    assert r.status_code == 201
    assert c.get("/usage").status_code == 200
    assert c.get("/api/usage/overview").status_code == 200
    assert c.get("/api/usage/breakdown?dim=provider").status_code == 200
    assert c.get("/api/usage/export.xlsx").status_code == 200
    assert c.get("/api/quality/registry").status_code == 200
    rep = c.get("/api/quality/report").get_json()
    assert rep["golden"]["count"] >= 40
    # employee scoping: create viewer, usage only own
    r = c.post("/api/admin/users", json={"username":"emp","password":"secret-pass-2","roles":["viewer"]})
    assert r.status_code == 201
    usage_mod.record_usage(app_module._store.connection, provider="gemini", model="m",
                           purpose="ocr", user={"id":999,"username":"other"},
                           input_tokens=10, output_tokens=5, status="success")
    c.post("/logout")
    assert c.get("/usage").status_code in (301,302)
    r = c.post("/login", data={"username":"emp","password":"secret-pass-2"})
    assert r.status_code in (301,302)
    ov = c.get("/api/usage/overview").get_json()
    assert ov.get("total_api_calls", ov.get("api_calls", 0)) == 0
    assert c.get("/admin/users").status_code == 403

def test_workflow_provenance_and_gate(tmp_path):
    c = client(tmp_path)
    csv = "title,organization,deadline,url\nمناقصة توريد طلمبات,شركة المياه,2027-01-15,https://example.com/t1\n"
    r = c.post("/api/workflow/tenders/jobs", data={"mode":"upload","files":(__import__("io").BytesIO(csv.encode()),"t.csv")},
               content_type="multipart/form-data")
    assert r.status_code == 202
    job_id = r.get_json()["job_id"]
    import time
    for _ in range(50):
        job = c.get(f"/api/workflow/jobs/{job_id}").get_json()
        if job["status"] in ("done","error","blocked"): break
        time.sleep(0.1)
    assert job["counts"]["total"] >= 1
    items = job["items"]
    opp = next((i["opportunity_id"] for i in items if i.get("opportunity_id")), None)
    if opp:
        prov = c.get(f"/api/opportunities/{opp}/provenance").get_json()
        assert prov["provenance"] and prov["source_refs"]
