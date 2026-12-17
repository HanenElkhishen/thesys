"""Tests for usage.py: pricing, cache, routing, budgets, gateway,
aggregates, employee scoping, Excel export and the acceptance demo."""
import io
import sqlite3
from datetime import date

import pytest
from openpyxl import load_workbook

import usage
from usage import AIGateway, BudgetExceeded


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    usage.ensure_usage_tables(c)
    yield c
    c.close()


ADMIN = {"id": 1, "username": "boss", "roles": ["admin"], "permissions": []}
EMP = {"id": 2, "username": "emp", "roles": ["operator"], "permissions": []}
EMP2 = {"id": 3, "username": "emp2", "roles": ["operator"], "permissions": []}


def ok_result():
    return {"result": {"text": "نتيجة"}, "input_tokens": 1000,
            "output_tokens": 500}


# ------------------------------------------------------------------ pricing
def test_pricing_defaults_and_unknown(conn):
    cost, kind = usage.estimate_cost("gemini", "gemini-3.5-flash-lite",
                                     1000, 1000, conn=conn)
    assert kind == "estimated" and cost == pytest.approx(0.0005)
    cost, kind = usage.estimate_cost("nope", "nope", 100, 100, conn=conn)
    assert cost is None and kind == "unknown"


def test_set_pricing_persisted_and_used(conn):
    usage.set_pricing(conn, "gemini", "custom-model", 0.002, 0.004,
                      updated_by="boss")
    cost, kind = usage.estimate_cost("gemini", "custom-model", 1000, 1000,
                                     conn=conn)
    assert kind == "estimated" and cost == pytest.approx(0.006)
    row = conn.execute("SELECT updated_by FROM ai_pricing"
                       " WHERE model='custom-model'").fetchone()
    assert row[0] == "boss"
    with pytest.raises(usage.UsageError):
        usage.set_pricing(conn, "gemini", "x", -1, 0)


# -------------------------------------------------------------------- cache
def test_fingerprint_stable_and_scoped():
    a = usage.content_fingerprint(b"img", "ocr", "tenders")
    assert a == usage.content_fingerprint(b"img", "ocr", "tenders")
    assert a != usage.content_fingerprint(b"img", "ocr", "grants")
    assert a != usage.content_fingerprint(b"img2", "ocr", "tenders")
    assert usage.content_fingerprint("نص", "ocr") == \
        usage.content_fingerprint("نص".encode(), "ocr")


def test_cache_only_success_or_verified(conn):
    fp = usage.content_fingerprint("x", "ocr")
    assert usage.cache_put(conn, fp, "ocr", {"a": 1},
                           quality_state="failed") is False
    assert usage.cache_put(conn, fp, "ocr", {"a": 1},
                           quality_state="uncertain") is False
    assert usage.cache_get(conn, fp, "ocr") is None
    assert usage.cache_put(conn, fp, "ocr", {"a": 1},
                           quality_state="verified", input_tokens=10)
    hit = usage.cache_get(conn, fp, "ocr")
    assert hit["result"] == {"a": 1} and hit["input_tokens"] == 10


# ------------------------------------------------------------------ routing
def test_should_use_ai_rule_based_first():
    for task in ("dedup", "excel_parse", "validation", "date_parse"):
        assert usage.should_use_ai(task)["use_ai"] is False
    assert usage.should_use_ai(
        "classification", {"classification_confidence": 0.95})["use_ai"] is False
    assert usage.should_use_ai(
        "classification", {"classification_confidence": 0.4})["use_ai"] is True
    assert usage.should_use_ai("ocr", {"has_structured_data": True})["use_ai"] is False
    assert usage.should_use_ai("ocr", {"unchanged": True})["use_ai"] is False
    assert usage.should_use_ai("ocr")["use_ai"] is True


def test_smart_filter_skips_before_ai():
    old = usage.smart_filter("tenders", "مناقصة توريد", deadline="2020-01-01",
                             today=date(2026, 12, 17))
    assert old["keep"] is False and old["reason"] == "deadline_passed"
    other = usage.smart_filter("tenders", "مسابقة جائزة كبرى",
                               "مسابقة عالمية بجائزة قيمة")
    assert other["keep"] is False and other["detected_category"] == "competitions"
    closed = usage.smart_filter("grants", "منحة مغلق التقديم")
    assert closed["keep"] is False
    good = usage.smart_filter("tenders", "مناقصة توريد أجهزة",
                              deadline="2027-01-01", today=date(2026, 12, 17))
    assert good["keep"] is True and good["skip_ai"] is False


def test_choose_model_economical_then_escalate():
    assert usage.choose_model("gemini") == "gemini-3.5-flash-lite"
    assert usage.choose_model("gemini", complexity="complex") == "gemini-3.6-flash"
    assert usage.choose_model("gemini", attempt=1) == "gemini-3.6-flash"
    assert usage.choose_model("openrouter", complexity="complex") == \
        "nvidia/nemotron-3.5-super-vl:free"


# ------------------------------------------------------------------ gateway
def test_gateway_cache_hit_not_api_call(conn):
    calls = {"n": 0}

    def fn():
        calls["n"] += 1
        return ok_result()

    gw = AIGateway(conn, sleep_fn=lambda s: None)
    kw = dict(provider="gemini", purpose="ocr", user=EMP, job_id="j1",
              category="tenders", content=b"same-image")
    assert gw.call(fn, **kw) == {"text": "نتيجة"}
    assert gw.call(fn, **kw) == {"text": "نتيجة"}
    assert calls["n"] == 1
    ov = usage.overview(conn, user=EMP)
    assert ov["api_calls"] == 1 and ov["cached_hits"] == 1
    assert ov["total_tokens"] == 1500 and ov["cache_savings"] > 0


def test_gateway_uncertain_result_not_cached(conn):
    calls = {"n": 0}

    def fn():
        calls["n"] += 1
        return {"result": "?", "input_tokens": 10, "output_tokens": 5,
                "uncertain": True}

    gw = AIGateway(conn, sleep_fn=lambda s: None)
    kw = dict(provider="gemini", purpose="ocr", user=EMP, content="abc")
    gw.call(fn, **kw)
    gw.call(fn, **kw)
    assert calls["n"] == 2


def test_gateway_retries_transient_only_with_backoff(conn):
    sleeps, attempts = [], {"n": 0}

    def flaky():
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise RuntimeError("503 temporarily unavailable")
        return ok_result()

    gw = AIGateway(conn, sleep_fn=sleeps.append, backoff_base=0.5)
    assert gw.call(flaky, provider="gemini", purpose="ocr", user=EMP,
                   content="x") == {"text": "نتيجة"}
    assert attempts["n"] == 3 and sleeps == [0.5, 1.0]
    ov = usage.overview(conn, user=EMP)
    assert ov["failed"] == 2 and ov["succeeded"] == 1


@pytest.mark.parametrize("msg", ["401 unauthorized: invalid api key",
                                 "quota exceeded, insufficient balance"])
def test_gateway_no_retry_auth_or_quota(conn, msg):
    attempts = {"n": 0}

    def fn():
        attempts["n"] += 1
        raise RuntimeError(msg)

    gw = AIGateway(conn, sleep_fn=lambda s: None)
    with pytest.raises(RuntimeError):
        gw.call(fn, provider="gemini", purpose="ocr", user=EMP, content="y")
    assert attempts["n"] == 1
    assert usage.overview(conn, user=EMP)["failed"] == 1


def test_gateway_token_estimate_flagged_and_actual_cost(conn):
    gw = AIGateway(conn, sleep_fn=lambda s: None)
    gw.call(lambda: "نص طويل " * 50, provider="gemini", purpose="ocr",
            user=EMP, content="محتوى " * 100)
    row = conn.execute("SELECT token_source, cost_type FROM ai_usage_log"
                       ).fetchone()
    assert row == ("estimated", "estimated")

    gw.call(lambda: {"result": 1, "input_tokens": 10, "output_tokens": 5,
                     "actual_cost": 0.01},
            provider="gemini", purpose="ocr", user=EMP, content="z")
    row = conn.execute("SELECT actual_cost, cost_type FROM ai_usage_log"
                       " ORDER BY id DESC LIMIT 1").fetchone()
    assert row == (0.01, "actual")


def test_gateway_batch_chunking_and_caps(conn):
    seen = []
    gw = AIGateway(conn, sleep_fn=lambda s: None)
    out = gw.call_batch(list(range(25)),
                        lambda chunk: seen.append(len(chunk)) or
                        {"result": len(chunk), "input_tokens": 10,
                         "output_tokens": 2},
                        chunk_size=10, provider="gemini", purpose="classify",
                        user=EMP, category="events")
    assert seen == [10, 10, 5] and out == [10, 10, 5]
    with pytest.raises(usage.UsageError):
        gw.call_batch(list(range(201)), lambda c: c, provider="gemini",
                      purpose="classify", user=EMP)


# ------------------------------------------------------------------ budgets
def test_budget_alerts_pause_and_override(conn):
    usage.set_budget(conn, "user", str(EMP["id"]), limit_cost=0.001,
                     action="pause", updated_by="boss")
    gw = AIGateway(conn, sleep_fn=lambda s: None)
    gw.call(ok_result, provider="gemini", purpose="ocr", user=EMP,
            content="first")  # cost 0.0003 -> 30%
    status = usage.budget_status(conn, user=EMP)[0]
    assert status["alert_level"] == 0 and not status["exceeded"]

    usage.record_usage(conn, provider="gemini", model="gemini-3.6-flash",
                       purpose="ocr", user=EMP, input_tokens=10000,
                       output_tokens=10000)  # pushes way past 100%
    status = usage.budget_status(conn, user=EMP)[0]
    assert status["alert_level"] == 100 and status["exceeded"]
    with pytest.raises(BudgetExceeded):
        usage.check_budget(conn, user=EMP)
    assert usage.check_budget(conn, user=EMP, approved=True)  # override
    with pytest.raises(BudgetExceeded):  # gateway blocks before calling
        gw.call(ok_result, provider="gemini", purpose="ocr", user=EMP,
                content="second-uncached")
    # audited
    audit = conn.execute("SELECT actor FROM ai_budget_audit").fetchall()
    assert audit and audit[0][0] == "boss"
    # other employee unaffected
    assert usage.check_budget(conn, user=EMP2) == []


def test_budget_alert_thresholds_and_alert_action_never_blocks(conn):
    usage.set_budget(conn, "system", "", limit_tokens=1000, action="alert")
    usage.record_usage(conn, provider="gemini", model="gemini-3.5-flash-lite",
                       purpose="ocr", user=EMP, input_tokens=800,
                       output_tokens=0)
    status = usage.budget_status(conn)[0]
    assert status["percent"] == 80.0 and status["alert_level"] == 75
    assert usage.check_budget(conn, user=EMP)  # alert-only: no raise


# --------------------------------------------------------------- aggregates
def seed(conn):
    usage.record_usage(conn, provider="gemini", model="gemini-3.5-flash-lite",
                       purpose="ocr", stage="ocr", category="tenders",
                       user=EMP, job_id="job-1", source_url="https://a.example",
                       input_tokens=1000, output_tokens=500)
    usage.record_usage(conn, provider="openrouter",
                       model="nvidia/nemotron-3.5-super-vl:free",
                       purpose="classify", stage="classify", category="grants",
                       user=EMP2, job_id="job-2", source_url="https://b.example",
                       input_tokens=2000, output_tokens=100,
                       status="failed", error_kind="quota")
    usage.record_usage(conn, provider="gemini", model="gemini-3.5-flash-lite",
                       purpose="ocr", stage="ocr", category="tenders",
                       user=EMP, job_id="job-1", cached=True,
                       estimated_cost=0.0003, cost_type="estimated")


def test_overview_breakdown_timeseries(conn):
    seed(conn)
    ov = usage.overview(conn, user=ADMIN, admin=True)
    assert ov["api_calls"] == 2 and ov["cached_hits"] == 1
    assert ov["failed"] == 1 and ov["total_tokens"] == 3600
    by_provider = {r["key"]: r for r in usage.breakdown(conn, "provider",
                                                       user=ADMIN, admin=True)}
    assert by_provider["gemini"]["cached_hits"] == 1
    assert usage.breakdown(conn, "category", user=ADMIN, admin=True)
    assert usage.top_expensive(conn, "source_url", user=ADMIN, admin=True)
    for period in ("daily", "weekly", "monthly"):
        series = usage.timeseries(conn, period, user=ADMIN, admin=True)
        assert series and series[0]["api_calls"] == 2
    assert usage.cache_savings(conn, user=ADMIN, admin=True)["saved_cost"] > 0
    failed = usage.failed_analysis(conn, user=ADMIN, admin=True)
    assert failed["by_error_kind"][0]["key"] == "quota"
    assert usage.suggestions(conn, user=ADMIN, admin=True)
    with pytest.raises(usage.UsageError):
        usage.breakdown(conn, "password; DROP TABLE", user=ADMIN, admin=True)


def test_employee_scoping(conn):
    seed(conn)
    mine = usage.overview(conn, user=EMP)          # not admin -> own rows
    assert mine["api_calls"] == 1 and mine["total_tokens"] == 1500
    assert usage.overview(conn, user=ADMIN)["api_calls"] == 2  # role inferred
    job = usage.job_usage(conn, "job-2", user=EMP)  # someone else's job
    assert job["total_requests"] == 0
    job = usage.job_usage(conn, "job-1", user=EMP)
    assert job["api_calls"] == 1 and job["cached_hits"] == 1
    assert job["total_tokens"] == 1500 and len(job["rows"]) == 2


def test_export_excel_formula_escaped(conn):
    usage.record_usage(conn, provider="gemini", model="m", purpose="ocr",
                       user=EMP, source_url="=HYPERLINK(\"evil\")",
                       username="+cmd", input_tokens=1, output_tokens=1)
    data = usage.export_usage_excel(conn, user=ADMIN, admin=True)
    assert data[:2] == b"PK"
    ws = load_workbook(io.BytesIO(data)).active
    values = [c.value for row in ws.iter_rows() for c in row]
    assert "'=HYPERLINK(\"evil\")" in values and "'+cmd" in values
    # employee export contains only own rows (header + 1)
    ws2 = load_workbook(io.BytesIO(
        usage.export_usage_excel(conn, user=EMP2))).active
    assert ws2.max_row == 1


# --------------------------------------------------------------- acceptance
def test_acceptance_repeated_unchanged_scan_zero_new_calls(conn):
    result = usage.run_acceptance_demo(conn, items=5)
    assert result["run1_api_calls"] == 5
    assert result["run2_new_api_calls"] == 0
    assert result["run1_tokens"] == 5 * 125
    assert result["run2_tokens"] == 0
    assert result["tokens_saved"] == result["run1_tokens"]
    assert result["run2_cached_hits"] == 5
    assert result["passed"] is True
    # demo is re-runnable on the same DB (unique content suffix)
    assert usage.run_acceptance_demo(conn, items=3)["passed"] is True
