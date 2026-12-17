"""AI usage accounting, content cache, budgets and cost control.

Self-contained module (sqlite ``?`` placeholders only). The coordinator
passes the store connection and the current user dict
``{id, username, roles, permissions}``; this module never sees API keys
and never stores raw prompts/images -- only hashes, counts and costs.

Design rules enforced here:

* Rule-based first: dedup / Excel parsing / validation / clear
  classification never reach AI (:func:`should_use_ai`,
  :func:`smart_filter`).
* Economical model by default; escalation only for complex content or
  after a failed attempt (:func:`choose_model`).
* Content-fingerprint cache: unchanged content is never re-sent to a
  provider. Only successful/verified results are cached -- never
  failed or uncertain ones.
* Budgets (system / user / category / monthly) checked *before* a
  call, with 50/75/90/100% alerts, pause-or-alert action, audited
  changes and an explicit approval override.
* Every attempt is logged (success, failure, cache hit). Cache hits
  are recorded but do not count as API calls. Costs are labelled
  ``estimated`` / ``actual`` / ``unknown`` -- never silently guessed.
* Employee scoping: aggregates filter by ``user_id`` unless the caller
  is an admin (role ``admin`` or permission ``usage:read_all``).
"""
import hashlib
import inspect
import io
import json
import re
import time
import uuid
from datetime import date, datetime, timezone

__all__ = [
    "PRICING", "MODEL_TIERS", "BudgetExceeded", "UsageError",
    "ensure_usage_tables", "set_pricing", "get_pricing", "estimate_cost",
    "record_usage", "content_fingerprint", "cache_get", "cache_put",
    "should_use_ai", "smart_filter", "choose_model",
    "set_budget", "budget_status", "check_budget",
    "AIGateway", "overview", "breakdown", "timeseries", "top_expensive",
    "cache_savings", "failed_analysis", "job_usage", "suggestions",
    "export_usage_excel", "run_acceptance_demo", "is_admin",
]

# ---------------------------------------------------------------- pricing
# USD per 1K tokens. Defaults are starting points ONLY -- update them via
# set_pricing() (persisted in ai_pricing) whenever provider prices change.
# A missing entry means cost_type="unknown", never a guessed number.
PRICING = {
    "gemini": {
        "gemini-3.5-flash-lite": {
            "input_per_1k": 0.0001, "output_per_1k": 0.0004,
            "currency": "USD", "updated": "2026-12-17",
        },
        "gemini-3.6-flash": {
            "input_per_1k": 0.0003, "output_per_1k": 0.0025,
            "currency": "USD", "updated": "2026-12-17",
        },
    },
    "openrouter": {
        "nvidia/nemotron-3.5-super-vl:free": {
            "input_per_1k": 0.0, "output_per_1k": 0.0,
            "currency": "USD", "updated": "2026-12-17",
        },
    },
    "google_cloud_vision": {
        "": {  # billed per image, not per token -> token cost unknown/0
            "input_per_1k": 0.0, "output_per_1k": 0.0,
            "currency": "USD", "updated": "2026-12-17",
        },
    },
}

# Economical first; escalate only when complexity/attempt demands it.
MODEL_TIERS = {
    "gemini": ["gemini-3.5-flash-lite", "gemini-3.6-flash"],
    "openrouter": ["nvidia/nemotron-3.5-super-vl:free"],
    "google_cloud_vision": [""],
}

CATEGORIES = ("tenders", "grants", "events", "programs", "competitions")
BUDGET_SCOPES = ("system", "user", "category", "monthly")
ALERT_THRESHOLDS = (50, 75, 90, 100)
_CACHEABLE_STATES = {"success", "verified", "ok"}


class UsageError(Exception):
    """User-safe usage/budget error (no keys, no raw provider payloads)."""


class BudgetExceeded(UsageError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status or {}


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _rows(conn, sql, params=()):
    cur = conn.execute(sql, tuple(params))
    cols = [d[0] for d in cur.description] if cur.description else []
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def _one(conn, sql, params=()):
    rows = _rows(conn, sql, params)
    return rows[0] if rows else None


def is_admin(user):
    if not user:
        return False
    roles = user.get("roles") or []
    perms = user.get("permissions") or []
    return "admin" in roles or "usage:read_all" in perms


# ------------------------------------------------------------------ schema
def ensure_usage_tables(conn):
    """Create usage/pricing/budget/cache/audit tables (idempotent)."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS ai_usage_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            request_id TEXT NOT NULL,
            user_id INTEGER, username TEXT DEFAULT '',
            job_id TEXT DEFAULT '', source_url TEXT DEFAULT '',
            opportunity_id TEXT DEFAULT '',
            provider TEXT DEFAULT '', model TEXT DEFAULT '',
            purpose TEXT DEFAULT '',
            input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0,
            estimated_cost REAL, actual_cost REAL,
            cost_type TEXT DEFAULT 'unknown',
            status TEXT DEFAULT 'success', retry_count INTEGER DEFAULT 0,
            cached INTEGER DEFAULT 0,
            category TEXT DEFAULT '', source_id TEXT DEFAULT '',
            stage TEXT DEFAULT '', token_source TEXT DEFAULT 'reported',
            error_kind TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_ai_usage_created ON ai_usage_log(created_at);
        CREATE INDEX IF NOT EXISTS idx_ai_usage_user ON ai_usage_log(user_id);
        CREATE INDEX IF NOT EXISTS idx_ai_usage_job ON ai_usage_log(job_id);
        CREATE INDEX IF NOT EXISTS idx_ai_usage_cat ON ai_usage_log(category);
        CREATE TABLE IF NOT EXISTS ai_pricing (
            provider TEXT NOT NULL, model TEXT NOT NULL,
            input_per_1k REAL NOT NULL, output_per_1k REAL NOT NULL,
            currency TEXT DEFAULT 'USD', updated TEXT DEFAULT '',
            updated_by TEXT DEFAULT '',
            PRIMARY KEY (provider, model)
        );
        CREATE TABLE IF NOT EXISTS ai_budgets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scope_type TEXT NOT NULL, scope_id TEXT DEFAULT '',
            period TEXT DEFAULT 'monthly',
            limit_cost REAL, limit_tokens INTEGER,
            action TEXT DEFAULT 'alert',
            updated_by TEXT DEFAULT '', updated_at TEXT NOT NULL,
            UNIQUE (scope_type, scope_id, period)
        );
        CREATE TABLE IF NOT EXISTS ai_budget_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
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
        """
    )
    conn.commit()


def set_pricing(conn, provider, model, input_per_1k, output_per_1k,
                currency="USD", updated_by=""):
    """Persist a pricing override; also updates the in-memory config."""
    if input_per_1k is None or output_per_1k is None \
            or float(input_per_1k) < 0 or float(output_per_1k) < 0:
        raise UsageError("أسعار التوكنز لازم تكون أرقام موجبة أو صفر.")
    ensure_usage_tables(conn)
    entry = {
        "input_per_1k": float(input_per_1k),
        "output_per_1k": float(output_per_1k),
        "currency": currency or "USD", "updated": _now()[:10],
    }
    conn.execute(
        "INSERT OR REPLACE INTO ai_pricing"
        " (provider, model, input_per_1k, output_per_1k, currency, updated, updated_by)"
        " VALUES (?,?,?,?,?,?,?)",
        (provider, model or "", entry["input_per_1k"], entry["output_per_1k"],
         entry["currency"], entry["updated"], str(updated_by or "")))
    conn.commit()
    PRICING.setdefault(provider, {})[model or ""] = entry
    return dict(entry, provider=provider, model=model or "")


def get_pricing(conn, provider, model):
    """Persisted pricing wins over the PRICING defaults; None if unknown."""
    if conn is not None:
        ensure_usage_tables(conn)
        row = _one(conn, "SELECT * FROM ai_pricing WHERE provider=? AND model=?",
                   (provider, model or ""))
        if row:
            return {k: row[k] for k in
                    ("input_per_1k", "output_per_1k", "currency", "updated")}
    entry = (PRICING.get(provider) or {}).get(model or "")
    return dict(entry) if entry else None


def estimate_cost(provider, model, input_tokens, output_tokens, conn=None):
    """Return ``(cost, cost_type)``; ``(None, 'unknown')`` if unpriced."""
    pricing = get_pricing(conn, provider, model)
    if pricing is None or input_tokens is None or output_tokens is None:
        return None, "unknown"
    cost = (max(int(input_tokens), 0) / 1000.0) * pricing["input_per_1k"] \
        + (max(int(output_tokens), 0) / 1000.0) * pricing["output_per_1k"]
    return round(cost, 8), "estimated"


# ------------------------------------------------------------------ logging
def record_usage(conn, *, provider="", model="", purpose="", user=None,
                 user_id=None, username="", job_id="", source_url="",
                 opportunity_id="", input_tokens=0, output_tokens=0,
                 estimated_cost=None, actual_cost=None, cost_type=None,
                 status="success", retry_count=0, cached=False, category="",
                 source_id="", stage="", request_id=None,
                 token_source="reported", error_kind="", created_at=None):
    """Insert one usage row; returns the request_id."""
    ensure_usage_tables(conn)
    if user:
        user_id = user.get("id", user_id)
        username = username or user.get("username", "") or ""
    input_tokens = max(int(input_tokens or 0), 0)
    output_tokens = max(int(output_tokens or 0), 0)
    if estimated_cost is None and not cached:
        estimated_cost, est_type = estimate_cost(
            provider, model, input_tokens, output_tokens, conn=conn)
    else:
        est_type = "estimated" if estimated_cost is not None else "unknown"
    if cost_type is None:
        cost_type = "actual" if actual_cost is not None else est_type
    request_id = request_id or uuid.uuid4().hex
    conn.execute(
        "INSERT INTO ai_usage_log (request_id, user_id, username, job_id,"
        " source_url, opportunity_id, provider, model, purpose,"
        " input_tokens, output_tokens, estimated_cost, actual_cost,"
        " cost_type, status, retry_count, cached, category, source_id,"
        " stage, token_source, error_kind, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (request_id, user_id, username, str(job_id or ""), source_url or "",
         str(opportunity_id or ""), provider or "", model or "", purpose or "",
         input_tokens, output_tokens, estimated_cost, actual_cost, cost_type,
         status, int(retry_count or 0), 1 if cached else 0, category or "",
         str(source_id or ""), stage or "", token_source, error_kind or "",
         created_at or _now()))
    conn.commit()
    return request_id


# -------------------------------------------------------------------- cache
def content_fingerprint(content, purpose, category=""):
    """sha256 over raw bytes/text + purpose + category."""
    if content is None:
        raw = b""
    elif isinstance(content, bytes):
        raw = content
    elif isinstance(content, str):
        raw = content.encode("utf-8")
    else:
        raw = json.dumps(content, ensure_ascii=False, sort_keys=True,
                         default=str).encode("utf-8")
    h = hashlib.sha256()
    h.update(raw)
    h.update(b"\x00" + (purpose or "").encode("utf-8"))
    h.update(b"\x00" + (category or "").encode("utf-8"))
    return h.hexdigest()


def cache_get(conn, fingerprint, purpose):
    """Return cached entry dict (with parsed ``result``) or None."""
    ensure_usage_tables(conn)
    row = _one(conn, "SELECT * FROM ai_content_cache"
                     " WHERE fingerprint=? AND purpose=?",
               (fingerprint, purpose or ""))
    if not row or row.get("quality_state") not in _CACHEABLE_STATES:
        return None
    try:
        row["result"] = json.loads(row["result_json"])
    except (ValueError, TypeError):
        return None
    return row


def cache_put(conn, fingerprint, purpose, result, *, provider="", model="",
              quality_state="success", category="",
              input_tokens=0, output_tokens=0):
    """Cache a result. Failed/uncertain results are NEVER cached."""
    if (quality_state or "").lower() not in _CACHEABLE_STATES:
        return False
    ensure_usage_tables(conn)
    conn.execute(
        "INSERT OR REPLACE INTO ai_content_cache (fingerprint, purpose,"
        " provider, model, result_json, quality_state, input_tokens,"
        " output_tokens, category, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (fingerprint, purpose or "", provider or "", model or "",
         json.dumps(result, ensure_ascii=False, default=str),
         quality_state.lower(), int(input_tokens or 0),
         int(output_tokens or 0), category or "", _now()))
    conn.commit()
    return True


# ------------------------------------------------------- rule-based routing
_RULE_TASKS = {
    "dedup": "إزالة التكرار بتتعمل بالهاش والقواعد، مش محتاجة AI.",
    "deduplication": "إزالة التكرار بتتعمل بالهاش والقواعد، مش محتاجة AI.",
    "hash": "المقارنة بالهاش قاعدة حتمية، مش محتاجة AI.",
    "excel_parse": "قراءة الإكسل/CSV منظمة أصلًا، مش محتاجة AI.",
    "csv_parse": "قراءة الإكسل/CSV منظمة أصلًا، مش محتاجة AI.",
    "validation": "التحقق من الحقول قواعد ثابتة، مش محتاج AI.",
    "date_parse": "تحليل التواريخ قاعدة ثابتة، مش محتاج AI.",
    "url_normalize": "توحيد الروابط قاعدة ثابتة، مش محتاج AI.",
    "deadline_check": "فحص المواعيد مقارنة تواريخ، مش محتاج AI.",
    "export": "التصدير عملية حتمية، مش محتاج AI.",
}


def should_use_ai(task, content_meta=None):
    """Decide rule-based vs AI. Returns {use_ai, reason, reason_ar}."""
    meta = content_meta or {}
    task = (task or "").strip().lower()
    if meta.get("is_duplicate") or meta.get("unchanged"):
        return {"use_ai": False, "reason": "duplicate_or_unchanged",
                "reason_ar": "المحتوى متكرر أو متغيرش، هنستخدم النتيجة المحفوظة."}
    if task in _RULE_TASKS:
        return {"use_ai": False, "reason": "rule_based_task",
                "reason_ar": _RULE_TASKS[task]}
    if meta.get("has_structured_data") or meta.get("source_format") in (
            "excel", "csv", "api", "rss", "json"):
        return {"use_ai": False, "reason": "structured_source",
                "reason_ar": "البيانات منظمة أصلًا (إكسل/API/RSS)، تتقرأ مباشرة."}
    if task in ("classification", "classify", "categorize"):
        conf = meta.get("classification_confidence")
        if conf is not None and float(conf) >= 0.9:
            return {"use_ai": False, "reason": "clear_classification",
                    "reason_ar": "التصنيف واضح بثقة عالية بالقواعد."}
        if meta.get("clear_category"):
            return {"use_ai": False, "reason": "clear_classification",
                    "reason_ar": "التصنيف واضح من العنوان/المصدر."}
    if meta.get("text_extractable") and task in ("ocr", "extract_text"):
        return {"use_ai": False, "reason": "text_layer_available",
                "reason_ar": "فيه طبقة نص جاهزة، مش محتاجين OCR بالـAI."}
    return {"use_ai": True, "reason": "needs_ai",
            "reason_ar": "المهمة محتاجة فهم محتوى غير منظم."}


_CATEGORY_HINTS = {
    "tenders": ("مناقصة", "ممارسة", "tender", "procurement", "توريد"),
    "grants": ("منحة", "تمويل", "grant", "funding", "دعم مالي"),
    "events": ("مؤتمر", "ورشة", "ندوة", "conference", "workshop", "event"),
    "programs": ("برنامج", "حاضنة", "مسرعة", "incubator", "accelerator", "program"),
    "competitions": ("مسابقة", "جائزة", "competition", "prize", "award"),
}
_CLOSED_HINTS = ("منتهي", "مغلق", "انتهى التقديم", "closed", "expired", "cancelled", "ملغي")


def smart_filter(category, title, text="", deadline=None, today=None):
    """Skip other-category / old / ineligible items BEFORE any AI call.

    Returns {keep, skip_ai, reason, reason_ar, detected_category}.
    Conservative: only skips on strong evidence.
    """
    haystack = f"{title or ''} {text or ''}".lower()
    if deadline:
        try:
            dl = deadline if isinstance(deadline, date) else \
                datetime.fromisoformat(str(deadline)[:10]).date()
            ref = today or date.today()
            if isinstance(ref, datetime):
                ref = ref.date()
            if dl < ref:
                return {"keep": False, "skip_ai": True, "reason": "deadline_passed",
                        "reason_ar": "الموعد النهائي عدى، مش هنصرف AI عليه.",
                        "detected_category": category}
        except (ValueError, TypeError):
            pass
    if any(h in haystack for h in _CLOSED_HINTS):
        return {"keep": False, "skip_ai": True, "reason": "closed_or_cancelled",
                "reason_ar": "المحتوى باين إنه مغلق أو ملغي.",
                "detected_category": category}
    scores = {cat: sum(haystack.count(h) for h in hints)
              for cat, hints in _CATEGORY_HINTS.items()}
    detected = max(scores, key=scores.get) if scores else category
    if category in _CATEGORY_HINTS and detected != category \
            and scores.get(detected, 0) >= 2 and scores.get(category, 0) == 0:
        return {"keep": False, "skip_ai": True, "reason": "other_category",
                "reason_ar": f"المحتوى يخص قسم تاني ({detected}) مش {category}.",
                "detected_category": detected}
    return {"keep": True, "skip_ai": False, "reason": "eligible",
            "reason_ar": "المحتوى مناسب ومحتاج معالجة.",
            "detected_category": detected}


def choose_model(provider, complexity="simple", attempt=0):
    """Economical default; escalate only for complex content or retries."""
    tiers = MODEL_TIERS.get(provider) or [""]
    if len(tiers) == 1:
        return tiers[0]
    if (complexity or "").lower() in ("complex", "hard", "high") or int(attempt or 0) >= 1:
        return tiers[-1]
    return tiers[0]


# ------------------------------------------------------------------ budgets
def set_budget(conn, scope_type, scope_id="", *, period="monthly",
               limit_cost=None, limit_tokens=None, action="alert",
               updated_by="", actor=None):
    """Create/update a budget; every change is written to the audit log."""
    if scope_type not in BUDGET_SCOPES:
        raise UsageError(f"نطاق ميزانية غير معروف: {scope_type}")
    if action not in ("pause", "alert"):
        raise UsageError("إجراء الميزانية لازم يكون pause أو alert.")
    ensure_usage_tables(conn)
    scope_id = str(scope_id or "")
    old = _one(conn, "SELECT * FROM ai_budgets WHERE scope_type=?"
                     " AND scope_id=? AND period=?",
               (scope_type, scope_id, period))
    actor_name = updated_by or (actor or {}).get("username", "") or ""
    conn.execute(
        "INSERT OR REPLACE INTO ai_budgets (scope_type, scope_id, period,"
        " limit_cost, limit_tokens, action, updated_by, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (scope_type, scope_id, period, limit_cost, limit_tokens, action,
         actor_name, _now()))
    conn.execute(
        "INSERT INTO ai_budget_audit (scope_type, scope_id, period,"
        " old_value, new_value, actor, created_at) VALUES (?,?,?,?,?,?,?)",
        (scope_type, scope_id, period,
         json.dumps(old, ensure_ascii=False, default=str) if old else "",
         json.dumps({"limit_cost": limit_cost, "limit_tokens": limit_tokens,
                     "action": action}, ensure_ascii=False),
         actor_name, _now()))
    conn.commit()
    return _one(conn, "SELECT * FROM ai_budgets WHERE scope_type=?"
                      " AND scope_id=? AND period=?",
                (scope_type, scope_id, period))


def _period_start(period, now=None):
    ref = now or datetime.now(timezone.utc)
    if period == "daily":
        return ref.strftime("%Y-%m-%d")
    if period == "yearly":
        return ref.strftime("%Y-01-01")
    return ref.strftime("%Y-%m-01")  # monthly (default)


def _scope_usage(conn, budget, now=None):
    where = ["cached=0", "created_at>=?"]
    params = [_period_start(budget.get("period") or "monthly", now)]
    if budget["scope_type"] == "user":
        where.append("CAST(user_id AS TEXT)=?")
        params.append(str(budget.get("scope_id") or ""))
    elif budget["scope_type"] == "category":
        where.append("category=?")
        params.append(budget.get("scope_id") or "")
    row = _one(conn,
               "SELECT COALESCE(SUM(COALESCE(actual_cost, estimated_cost, 0)),0)"
               " AS cost, COALESCE(SUM(input_tokens+output_tokens),0) AS tokens,"
               " COUNT(*) AS calls FROM ai_usage_log WHERE " + " AND ".join(where),
               params) or {}
    return float(row.get("cost") or 0), int(row.get("tokens") or 0), int(row.get("calls") or 0)


def budget_status(conn, user=None, category=None, now=None):
    """All relevant budgets with usage, % and alert level (50/75/90/100)."""
    ensure_usage_tables(conn)
    out = []
    for b in _rows(conn, "SELECT * FROM ai_budgets ORDER BY scope_type, scope_id"):
        if b["scope_type"] == "user" and user is not None \
                and str(b.get("scope_id")) != str(user.get("id")):
            continue
        if b["scope_type"] == "category" and category \
                and b.get("scope_id") != category:
            continue
        used_cost, used_tokens, calls = _scope_usage(conn, b, now)
        pcts = []
        if b.get("limit_cost"):
            pcts.append(used_cost / float(b["limit_cost"]) * 100)
        if b.get("limit_tokens"):
            pcts.append(used_tokens / float(b["limit_tokens"]) * 100)
        pct = round(max(pcts), 1) if pcts else 0.0
        alert = max([t for t in ALERT_THRESHOLDS if pct >= t], default=0)
        out.append(dict(
            b, used_cost=round(used_cost, 6), used_tokens=used_tokens,
            calls=calls, percent=pct, alert_level=alert,
            exceeded=pct >= 100,
            remaining_cost=(round(float(b["limit_cost"]) - used_cost, 6)
                            if b.get("limit_cost") is not None else None),
        ))
    return out


def check_budget(conn, user=None, category=None, approved=False, now=None):
    """Raise BudgetExceeded when a pause-budget is exhausted.

    ``approved=True`` is the explicit human approval override.
    Alert-only budgets never block; they surface via budget_status().
    """
    statuses = budget_status(conn, user=user, category=category, now=now)
    if approved:
        return statuses
    for s in statuses:
        if s["exceeded"] and s.get("action") == "pause":
            raise BudgetExceeded(
                "الميزانية خلصت (%s/%s) والاستخدام متوقف لحد ما تتزود"
                " الميزانية أو تحصل موافقة صريحة."
                % (s["scope_type"], s.get("scope_id") or "الكل"),
                status=s)
    return statuses


# ------------------------------------------------------------------ gateway
_TRANSIENT_HINTS = ("timeout", "timed out", "connection", "temporar",
                    "rate limit", "rate_limit", "429", "500", "502", "503",
                    "504", "overloaded", "unavailable")
_NO_RETRY_HINTS = ("auth", "unauthorized", "401", "403", "quota",
                   "insufficient", "billing", "invalid api key", "permission")


def _classify_error(exc):
    kind = getattr(exc, "kind", "") or ""
    if kind in ("auth", "quota", "unsupported"):
        return kind, False
    if kind in ("rate_limit", "connection"):
        return kind, True
    if getattr(exc, "retryable", None) is not None:
        return kind or "unknown", bool(exc.retryable)
    msg = str(exc).lower()
    if any(h in msg for h in _NO_RETRY_HINTS):
        return ("quota" if "quota" in msg or "insufficient" in msg else "auth"), False
    if any(h in msg for h in _TRANSIENT_HINTS):
        return "transient", True
    return "unknown", False


def _estimate_tokens(content, result):
    def size(v):
        if v is None:
            return 0
        if isinstance(v, bytes):
            return len(v)
        return len(v if isinstance(v, str)
                   else json.dumps(v, ensure_ascii=False, default=str))
    return max(size(content) // 4, 1), max(size(result) // 4, 1)


def _normalize_result(raw):
    """Accept plain value, (value, meta) or {result/text, usage...} dict."""
    meta = {}
    result = raw
    if isinstance(raw, tuple) and len(raw) == 2 and isinstance(raw[1], dict):
        result, meta = raw
    elif isinstance(raw, dict) and ("result" in raw or "usage" in raw
                                    or "input_tokens" in raw):
        meta = dict(raw)
        result = raw.get("result", raw.get("text"))
        usage = raw.get("usage") or {}
        for k in ("input_tokens", "output_tokens", "actual_cost",
                  "quality_state", "uncertain"):
            if k in usage and k not in meta:
                meta[k] = usage[k]
    return result, meta


class AIGateway:
    """Cache-first, budget-checked, retry-aware wrapper for AI calls."""

    def __init__(self, conn, *, max_attempts=3, backoff_base=0.5,
                 sleep_fn=time.sleep):
        self.conn = conn
        self.max_attempts = max(1, min(int(max_attempts), 3))
        self.backoff_base = backoff_base
        self.sleep_fn = sleep_fn
        ensure_usage_tables(conn)

    def call(self, fn, *, provider, model=None, purpose="ocr", user=None,
             job=None, job_id=None, category="", source_url="",
             opportunity_id="", source_id="", stage="", content=None,
             fingerprint=None, complexity="simple", quality_state="success",
             approved=False, use_cache=True):
        """Run ``fn`` (zero-arg, or one-arg receiving a context dict).

        Returns the provider result. Cache hits and every attempt are
        logged; failures raise the original exception after retries.
        """
        model = model or choose_model(provider, complexity)
        job_id = job_id if job_id is not None else (
            job.get("id") if isinstance(job, dict) else job)
        fp = fingerprint or (content_fingerprint(content, purpose, category)
                             if content is not None else None)
        common = dict(provider=provider, model=model, purpose=purpose,
                      user=user, job_id=job_id or "", source_url=source_url,
                      opportunity_id=opportunity_id, category=category,
                      source_id=source_id, stage=stage or purpose)

        if use_cache and fp:
            hit = cache_get(self.conn, fp, purpose)
            if hit is not None:
                avoided, _ = estimate_cost(
                    provider, model, hit.get("input_tokens") or 0,
                    hit.get("output_tokens") or 0, conn=self.conn)
                record_usage(self.conn, **common, status="cached", cached=True,
                             input_tokens=0, output_tokens=0,
                             estimated_cost=avoided,
                             cost_type="estimated" if avoided is not None
                             else "unknown")
                return hit["result"]

        check_budget(self.conn, user=user, category=category or None,
                     approved=approved)

        last_exc = None
        for attempt in range(self.max_attempts):
            ctx = {"provider": provider, "model": model, "purpose": purpose,
                   "attempt": attempt, "category": category}
            try:
                try:
                    params = list(inspect.signature(fn).parameters)
                    # Only ctx/context/model-named params receive the
                    # context; other callables (e.g. batch closures with
                    # a defaulted chunk) are invoked zero-arg.
                    takes_arg = bool(params) and params[0] in (
                        "ctx", "context", "model")
                except (TypeError, ValueError):
                    takes_arg = False
                raw = fn(ctx) if takes_arg else fn()
            except Exception as exc:  # noqa: BLE001 - logged + re-raised
                last_exc = exc
                kind, retryable = _classify_error(exc)
                record_usage(self.conn, **common, status="failed",
                             retry_count=attempt, error_kind=kind)
                if not retryable or attempt >= self.max_attempts - 1:
                    raise
                self.sleep_fn(self.backoff_base * (2 ** attempt))
                continue

            result, meta = _normalize_result(raw)
            in_tok, out_tok = meta.get("input_tokens"), meta.get("output_tokens")
            token_source = "reported"
            if in_tok is None or out_tok is None:
                est_in, est_out = _estimate_tokens(content, result)
                in_tok = est_in if in_tok is None else in_tok
                out_tok = est_out if out_tok is None else out_tok
                token_source = "estimated"
            state = (meta.get("quality_state") or quality_state or "success").lower()
            if meta.get("uncertain"):
                state = "uncertain"
            actual = meta.get("actual_cost")
            record_usage(
                self.conn, **common,
                status="success" if state in _CACHEABLE_STATES else state,
                input_tokens=in_tok, output_tokens=out_tok,
                actual_cost=actual, retry_count=attempt,
                token_source=token_source,
                cost_type="actual" if actual is not None else None)
            if use_cache and fp:
                cache_put(self.conn, fp, purpose, result, provider=provider,
                          model=model, quality_state=state, category=category,
                          input_tokens=in_tok, output_tokens=out_tok)
            return result
        raise last_exc  # pragma: no cover

    def call_batch(self, items, fn, *, chunk_size=10, max_items=200,
                   max_chars=200_000, **call_kwargs):
        """Chunk items and call ``fn(chunk)`` per chunk, with hard caps.

        Each chunk goes through :meth:`call`, so caching/budgets/logging
        apply per chunk. Exceeding a cap raises instead of silently
        truncating (no silent data loss).
        """
        items = list(items)
        if len(items) > max_items:
            raise UsageError(
                f"الدفعة أكبر من الحد المسموح ({len(items)} > {max_items}).")
        total_chars = sum(len(str(i)) for i in items)
        if total_chars > max_chars:
            raise UsageError("الدفعة أكبر من حد الحروف المسموح.")
        results = []
        for start in range(0, len(items), max(1, chunk_size)):
            chunk = items[start:start + max(1, chunk_size)]
            results.append(self.call(
                lambda chunk=chunk: fn(chunk),
                content=json.dumps(chunk, ensure_ascii=False, default=str),
                **call_kwargs))
        return results


# --------------------------------------------------------------- aggregates
def _scope_where(user, admin, since=None, until=None):
    where, params = [], []
    if user is not None and not (admin or is_admin(user)):
        where.append("user_id=?")
        params.append(user.get("id"))
    if since:
        where.append("created_at>=?")
        params.append(str(since))
    if until:
        where.append("created_at<=?")
        params.append(str(until))
    return (" WHERE " + " AND ".join(where)) if where else "", params


def overview(conn, user=None, admin=False, since=None, until=None):
    """Dashboard totals. Cache hits never count as API calls."""
    ensure_usage_tables(conn)
    where, params = _scope_where(user, admin, since, until)
    r = _one(conn, f"""
        SELECT COUNT(*) AS total_requests,
          SUM(CASE WHEN cached=0 THEN 1 ELSE 0 END) AS api_calls,
          SUM(cached) AS cached_hits,
          SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed,
          SUM(CASE WHEN status IN ('success','verified','ok') THEN 1 ELSE 0 END) AS succeeded,
          COALESCE(SUM(CASE WHEN cached=0 THEN input_tokens ELSE 0 END),0) AS input_tokens,
          COALESCE(SUM(CASE WHEN cached=0 THEN output_tokens ELSE 0 END),0) AS output_tokens,
          COALESCE(SUM(CASE WHEN cached=0 THEN COALESCE(actual_cost,0) ELSE 0 END),0) AS actual_cost,
          COALESCE(SUM(CASE WHEN cached=0 THEN COALESCE(estimated_cost,0) ELSE 0 END),0) AS estimated_cost,
          COALESCE(SUM(CASE WHEN cached=0 THEN COALESCE(actual_cost,estimated_cost,0) ELSE 0 END),0) AS total_cost,
          COALESCE(SUM(CASE WHEN cached=1 THEN COALESCE(estimated_cost,0) ELSE 0 END),0) AS cache_savings,
          SUM(CASE WHEN cost_type='unknown' AND cached=0 THEN 1 ELSE 0 END) AS unknown_cost_calls
        FROM ai_usage_log{where}""", params) or {}
    total = int(r.get("total_requests") or 0)
    cached = int(r.get("cached_hits") or 0)
    api_calls = int(r.get("api_calls") or 0)
    in_tok, out_tok = int(r.get("input_tokens") or 0), int(r.get("output_tokens") or 0)
    return {
        "total_requests": total, "api_calls": api_calls,
        "cached_hits": cached,
        "cache_hit_rate": round(cached / total * 100, 1) if total else 0.0,
        "failed": int(r.get("failed") or 0),
        "succeeded": int(r.get("succeeded") or 0),
        "input_tokens": in_tok, "output_tokens": out_tok,
        "total_tokens": in_tok + out_tok,
        "estimated_cost": round(float(r.get("estimated_cost") or 0), 6),
        "actual_cost": round(float(r.get("actual_cost") or 0), 6),
        "total_cost": round(float(r.get("total_cost") or 0), 6),
        "cache_savings": round(float(r.get("cache_savings") or 0), 6),
        "unknown_cost_calls": int(r.get("unknown_cost_calls") or 0),
        "avg_cost_per_call": round(float(r.get("total_cost") or 0) / api_calls, 6)
        if api_calls else 0.0,
        "currency": "USD",
        "budgets": budget_status(conn, user=None if (admin or is_admin(user)) else user),
        "suggestions": suggestions(conn, user=user, admin=admin),
    }


_DIMENSIONS = {
    "provider": "provider", "model": "model", "purpose": "purpose",
    "category": "category", "stage": "stage", "source_id": "source_id",
    "source_url": "source_url", "status": "status",
    "user": "username", "username": "username", "job": "job_id",
    "job_id": "job_id",
}


def breakdown(conn, dimension, user=None, admin=False, since=None,
              until=None, limit=50):
    """Grouped usage by provider/model/purpose/category/stage/source/user."""
    ensure_usage_tables(conn)
    col = _DIMENSIONS.get(dimension)
    if not col:
        raise UsageError(f"بُعد تجميع غير معروف: {dimension}")
    where, params = _scope_where(user, admin, since, until)
    rows = _rows(conn, f"""
        SELECT COALESCE(NULLIF({col},''),'(غير محدد)') AS key,
          COUNT(*) AS total_requests,
          SUM(CASE WHEN cached=0 THEN 1 ELSE 0 END) AS api_calls,
          SUM(cached) AS cached_hits,
          SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed,
          COALESCE(SUM(CASE WHEN cached=0 THEN input_tokens+output_tokens ELSE 0 END),0) AS total_tokens,
          COALESCE(SUM(CASE WHEN cached=0 THEN COALESCE(actual_cost,estimated_cost,0) ELSE 0 END),0) AS total_cost
        FROM ai_usage_log{where}
        GROUP BY key ORDER BY total_cost DESC, total_tokens DESC LIMIT ?""",
        params + [int(limit)])
    for row in rows:
        row["total_cost"] = round(float(row["total_cost"] or 0), 6)
    return rows


def timeseries(conn, period="daily", user=None, admin=False, since=None,
               until=None, limit=90):
    """Daily / weekly / monthly usage series, oldest first."""
    ensure_usage_tables(conn)
    expr = {"daily": "substr(created_at,1,10)",
            "weekly": "strftime('%Y-W%W', created_at)",
            "monthly": "substr(created_at,1,7)"}.get(period)
    if not expr:
        raise UsageError(f"فترة غير معروفة: {period}")
    where, params = _scope_where(user, admin, since, until)
    rows = _rows(conn, f"""
        SELECT {expr} AS bucket, COUNT(*) AS total_requests,
          SUM(CASE WHEN cached=0 THEN 1 ELSE 0 END) AS api_calls,
          SUM(cached) AS cached_hits,
          SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed,
          COALESCE(SUM(CASE WHEN cached=0 THEN input_tokens+output_tokens ELSE 0 END),0) AS total_tokens,
          COALESCE(SUM(CASE WHEN cached=0 THEN COALESCE(actual_cost,estimated_cost,0) ELSE 0 END),0) AS total_cost
        FROM ai_usage_log{where} GROUP BY bucket
        ORDER BY bucket DESC LIMIT ?""", params + [int(limit)])
    rows.reverse()
    for row in rows:
        row["total_cost"] = round(float(row["total_cost"] or 0), 6)
    return rows


def top_expensive(conn, dimension="source_url", limit=10, user=None,
                  admin=False):
    return breakdown(conn, dimension, user=user, admin=admin, limit=limit)


def cache_savings(conn, user=None, admin=False):
    ensure_usage_tables(conn)
    where, params = _scope_where(user, admin)
    r = _one(conn, f"""
        SELECT COUNT(*) AS total_requests, COALESCE(SUM(cached),0) AS cached_hits,
          COALESCE(SUM(CASE WHEN cached=1 THEN COALESCE(estimated_cost,0) ELSE 0 END),0)
            AS saved_cost
        FROM ai_usage_log{where}""", params) or {}
    total = int(r.get("total_requests") or 0)
    hits = int(r.get("cached_hits") or 0)
    return {"cached_hits": hits, "total_requests": total,
            "cache_hit_rate": round(hits / total * 100, 1) if total else 0.0,
            "saved_cost": round(float(r.get("saved_cost") or 0), 6),
            "currency": "USD"}


def failed_analysis(conn, user=None, admin=False, limit=20):
    """Failure counts by error kind / provider / stage (no raw payloads)."""
    ensure_usage_tables(conn)
    where, params = _scope_where(user, admin)
    sep = " AND " if where else " WHERE "
    by_kind = _rows(conn, f"""
        SELECT COALESCE(NULLIF(error_kind,''),'unknown') AS key, COUNT(*) AS failed,
          COALESCE(SUM(retry_count),0) AS retries
        FROM ai_usage_log{where}{sep}status='failed'
        GROUP BY key ORDER BY failed DESC LIMIT ?""", params + [int(limit)])
    return {"by_error_kind": by_kind,
            "by_provider": [r for r in breakdown(conn, "provider", user, admin)
                            if r["failed"]],
            "by_stage": [r for r in breakdown(conn, "stage", user, admin)
                         if r["failed"]]}


def job_usage(conn, job_id, user=None, admin=False):
    """Per-job drill-down: summary + rows (metadata only, no content)."""
    ensure_usage_tables(conn)
    where, params = _scope_where(user, admin)
    sep = " AND " if where else " WHERE "
    rows = _rows(conn, f"""
        SELECT request_id, username, provider, model, purpose, stage, category,
          source_url, input_tokens, output_tokens, estimated_cost, actual_cost,
          cost_type, status, retry_count, cached, token_source, error_kind,
          created_at
        FROM ai_usage_log{where}{sep}job_id=? ORDER BY created_at, id""",
        params + [str(job_id)])
    api = [r for r in rows if not r["cached"]]
    return {
        "job_id": str(job_id), "total_requests": len(rows),
        "api_calls": len(api),
        "cached_hits": len(rows) - len(api),
        "failed": sum(1 for r in rows if r["status"] == "failed"),
        "input_tokens": sum(r["input_tokens"] or 0 for r in api),
        "output_tokens": sum(r["output_tokens"] or 0 for r in api),
        "total_tokens": sum((r["input_tokens"] or 0) + (r["output_tokens"] or 0)
                            for r in api),
        "total_cost": round(sum(
            (r["actual_cost"] if r["actual_cost"] is not None
             else r["estimated_cost"] or 0) for r in api), 6),
        "currency": "USD", "rows": rows,
    }


def suggestions(conn, user=None, admin=False):
    """Plain-Arabic cost-saving suggestions derived from real aggregates."""
    ensure_usage_tables(conn)
    where, params = _scope_where(user, admin)
    r = _one(conn, f"""
        SELECT COUNT(*) AS total, COALESCE(SUM(cached),0) AS cached,
          SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed,
          SUM(CASE WHEN cost_type='unknown' AND cached=0 THEN 1 ELSE 0 END) AS unknown_cost
        FROM ai_usage_log{where}""", params) or {}
    out = []
    total = int(r.get("total") or 0)
    if total and int(r.get("cached") or 0) / total < 0.2:
        out.append("نسبة الكاش قليلة: اتأكد إن المحتوى المتغيرش بيتبعت بنفس البصمة عشان منعيدش الدفع.")
    if int(r.get("failed") or 0):
        out.append("فيه طلبات فاشلة مدفوعة المحاولات: راجع أسباب الفشل (مفتاح/حصة/اتصال) قبل إعادة المسح.")
    if int(r.get("unknown_cost") or 0):
        out.append("فيه موديلات من غير سعر مسجل فتكلفتها Unknown: حدّث الأسعار من إعدادات التسعير.")
    stages = breakdown(conn, "stage", user=user, admin=admin, limit=1)
    if stages and stages[0]["total_cost"] > 0:
        out.append(f"أغلى مرحلة هي «{stages[0]['key']}»: جرّب الموديل الاقتصادي أو الفلترة قبل الـAI فيها.")
    if not out:
        out.append("الاستخدام شكله متوازن: كاش شغال ومفيش فشل أو تكاليف مجهولة ملحوظة.")
    return out


# ------------------------------------------------------------------- export
def _formula_escape(value):
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def export_usage_excel(conn, user=None, admin=False, since=None, until=None):
    """Usage log as .xlsx bytes; formula-injection escaped."""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    ensure_usage_tables(conn)
    where, params = _scope_where(user, admin, since, until)
    rows = _rows(conn, f"""
        SELECT created_at, username, job_id, category, stage, purpose,
          provider, model, source_url, input_tokens, output_tokens,
          estimated_cost, actual_cost, cost_type, status, retry_count,
          cached, token_source, error_kind
        FROM ai_usage_log{where} ORDER BY created_at, id""", params)
    headers = ["التاريخ", "المستخدم", "المهمة", "القسم", "المرحلة", "الغرض",
               "المزوّد", "الموديل", "المصدر", "توكنز إدخال", "توكنز إخراج",
               "تكلفة تقديرية", "تكلفة فعلية", "نوع التكلفة", "الحالة",
               "المحاولات", "من الكاش", "مصدر التوكنز", "نوع الخطأ"]
    wb = Workbook()
    ws = wb.active
    ws.title = "AI Usage"
    ws.sheet_properties.pageSetUpPr = None
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(name="Cairo", bold=True)
    keys = ["created_at", "username", "job_id", "category", "stage", "purpose",
            "provider", "model", "source_url", "input_tokens", "output_tokens",
            "estimated_cost", "actual_cost", "cost_type", "status",
            "retry_count", "cached", "token_source", "error_kind"]
    for row in rows:
        ws.append([_formula_escape(row.get(k)) for k in keys])
    ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# --------------------------------------------------------------- acceptance
def run_acceptance_demo(conn, items=5):
    """Repeated unchanged scan proof: run 2 must make ZERO new API calls.

    Uses a counting mock provider; returns comparable numbers for both
    runs (calls + tokens). Content carries a unique suffix so re-running
    the demo itself is not served from a previous demo's cache.
    """
    ensure_usage_tables(conn)
    suffix = uuid.uuid4().hex[:8]
    contents = [f"إعلان فرصة تجريبي رقم {i} ({suffix}) " + "نص " * 40
                for i in range(items)]
    calls = {"n": 0}

    def mock_provider():
        calls["n"] += 1
        return {"result": {"ok": True}, "input_tokens": 100,
                "output_tokens": 25}

    gateway = AIGateway(conn, sleep_fn=lambda _s: None)
    user = {"id": 0, "username": "acceptance-demo", "roles": ["admin"]}

    def run(job_id):
        before = calls["n"]
        for content in contents:
            gateway.call(mock_provider, provider="gemini", purpose="ocr",
                         user=user, job_id=job_id, category="tenders",
                         stage="ocr", content=content)
        usage = job_usage(conn, job_id, user=user, admin=True)
        return calls["n"] - before, usage

    run1_calls, run1 = run(f"acceptance-{suffix}-1")
    run2_calls, run2 = run(f"acceptance-{suffix}-2")
    return {
        "items": items,
        "run1_api_calls": run1_calls, "run2_new_api_calls": run2_calls,
        "run1_tokens": run1["total_tokens"], "run2_tokens": run2["total_tokens"],
        "tokens_saved": run1["total_tokens"] - run2["total_tokens"],
        "run1_cost": run1["total_cost"], "run2_cost": run2["total_cost"],
        "run2_cached_hits": run2["cached_hits"],
        "passed": run1_calls > 0 and run2_calls == 0
        and run2["total_tokens"] == 0,
    }
