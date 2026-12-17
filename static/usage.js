"use strict";
/* AI usage dashboard — vanilla JS, no dependencies.
   Talks only to /api/usage/* ; renders counts/costs, never keys/content. */

const $ = (sel, root) => (root || document).querySelector(sel);
const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}
const fmtNum = (v) => Number(v || 0).toLocaleString("en-US");
const fmtCost = (v) => "$" + Number(v || 0).toFixed(4);

async function getJSON(url) {
  const res = await fetch(url, { headers: { Accept: "application/json" } });
  if (!res.ok) throw new Error("HTTP " + res.status);
  return res.json();
}
const unwrap = (data, key) =>
  (data && !Array.isArray(data) && data[key] !== undefined) ? data[key] : data;

function showError(message) {
  const el = $("#pageError");
  el.textContent = message || "";
  el.hidden = !message;
}

/* ------------------------------------------------------------ overview */
function renderOverview(o) {
  const set = (k, text) => {
    const el = document.querySelector(`[data-k="${k}"]`);
    if (el) el.textContent = text;
  };
  set("api_calls", fmtNum(o.api_calls));
  set("cached_hits", fmtNum(o.cached_hits));
  set("cache_hit_rate", "نسبة الكاش " + Number(o.cache_hit_rate || 0) + "%");
  set("total_tokens", fmtNum(o.total_tokens));
  set("token_split",
    "إدخال " + fmtNum(o.input_tokens) + " / إخراج " + fmtNum(o.output_tokens));
  set("total_cost", fmtCost(o.total_cost));
  set("cost_split",
    "تقديري " + fmtCost(o.estimated_cost) + " / فعلي " + fmtCost(o.actual_cost));
  set("cache_savings", fmtCost(o.cache_savings));
  set("failed", fmtNum(o.failed));
  set("unknown_cost", o.unknown_cost_calls
    ? "تكلفة غير معروفة: " + fmtNum(o.unknown_cost_calls) + " طلب" : "");
  renderSuggestions(o.suggestions || []);
}

function renderSuggestions(list) {
  const ul = $("#suggestions");
  ul.innerHTML = list.length
    ? list.map((s) => `<li>${esc(s)}</li>`).join("")
    : '<li class="empty">مفيش اقتراحات دلوقتي.</li>';
}

/* ------------------------------------------------------------- budgets */
const SCOPE_AR = { system: "النظام كله", monthly: "شهري عام",
                   user: "مستخدم", category: "قسم" };

function renderBudgets(budgets) {
  const box = $("#budgetList");
  if (!budgets || !budgets.length) {
    box.innerHTML = '<p class="empty">مفيش ميزانيات متسجلة لسه. ضيف واحدة من تحت.</p>';
    return;
  }
  box.innerHTML = budgets.map((b) => {
    const pct = Math.min(Number(b.percent || 0), 100);
    const cls = b.exceeded ? "danger" : (b.alert_level >= 75 ? "warn" : "");
    const label = (SCOPE_AR[b.scope_type] || b.scope_type) +
      (b.scope_id ? " — " + b.scope_id : "");
    const limits = [
      b.limit_cost != null ? "حد التكلفة " + fmtCost(b.limit_cost) : "",
      b.limit_tokens != null ? "حد التوكنز " + fmtNum(b.limit_tokens) : "",
    ].filter(Boolean).join(" / ");
    const alert = b.alert_level
      ? `<div class="alert ${cls}">تنبيه: وصلت لـ${b.alert_level}% من الميزانية` +
        (b.exceeded
          ? (b.action === "pause" ? " — الاستخدام متوقف لحد موافقة أو زيادة الحد."
                                  : " — الميزانية خلصت.")
          : "") + "</div>"
      : "";
    return `<div>
      <strong>${esc(label)}</strong>
      <span class="ltr">(${esc(b.period || "monthly")})</span>
      <div>المستخدم: ${fmtCost(b.used_cost)} / ${fmtNum(b.used_tokens)} توكن
        ${limits ? "— " + esc(limits) : ""} — ${Number(b.percent || 0)}%</div>
      <div class="progress"><div class="${cls}" style="width:${pct}%"></div></div>
      ${alert}</div>`;
  }).join("");
}

async function loadBudgets() {
  const data = await getJSON("/api/usage/budgets");
  renderBudgets(unwrap(data, "budgets") || []);
}

async function submitBudget(event) {
  event.preventDefault();
  const msg = $("#budgetMsg");
  const payload = {
    scope_type: $("#bScope").value,
    scope_id: $("#bScopeId").value.trim(),
    period: "monthly",
    limit_cost: $("#bLimitCost").value ? Number($("#bLimitCost").value) : null,
    limit_tokens: $("#bLimitTokens").value ? Number($("#bLimitTokens").value) : null,
    action: $("#bAction").value,
  };
  try {
    const res = await fetch("/api/usage/budgets", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!res.ok) throw new Error("HTTP " + res.status);
    msg.textContent = "اتحفظت الميزانية.";
    msg.className = "";
    await loadBudgets();
  } catch (err) {
    msg.textContent = "معرفناش نحفظ الميزانية. اتأكد من الصلاحيات والقيم وحاول تاني.";
    msg.className = "error";
  }
}

/* ---------------------------------------------------------- timeseries */
function renderTimeseries(rows) {
  const box = $("#timeseriesChart");
  if (!rows || !rows.length) {
    box.innerHTML = '<p class="empty">مفيش بيانات استخدام لسه.</p>';
    return;
  }
  const max = Math.max(...rows.map((r) => Number(r.total_tokens || 0)), 1);
  box.innerHTML = rows.map((r) => {
    const pct = Math.max((Number(r.total_tokens || 0) / max) * 100, 1);
    return `<div class="bar-row">
      <span class="ltr">${esc(r.bucket)}</span>
      <div class="bar-track"><div class="bar-fill" style="width:${pct}%"></div></div>
      <span class="bar-val">${fmtNum(r.total_tokens)} tok · ${fmtCost(r.total_cost)}</span>
    </div>`;
  }).join("");
}

async function loadTimeseries() {
  const period = $("#periodSel").value;
  const data = await getJSON("/api/usage/timeseries?period=" + encodeURIComponent(period));
  renderTimeseries(unwrap(data, "timeseries") || unwrap(data, "rows") || []);
}

/* ----------------------------------------------------------- breakdown */
function renderBreakdown(box, rows) {
  if (!rows || !rows.length) {
    box.innerHTML = '<p class="empty">مفيش بيانات.</p>';
    return;
  }
  const body = rows.map((r) => `<tr>
      <td class="ltr">${esc(r.key)}</td>
      <td class="num">${fmtNum(r.api_calls)}</td>
      <td class="num">${fmtNum(r.cached_hits)}</td>
      <td class="num">${fmtNum(r.failed)}</td>
      <td class="num">${fmtNum(r.total_tokens)}</td>
      <td class="num">${fmtCost(r.total_cost)}</td></tr>`).join("");
  box.innerHTML = `<table><thead><tr>
      <th>الاسم</th><th class="num">طلبات</th><th class="num">كاش</th>
      <th class="num">فشل</th><th class="num">توكنز</th><th class="num">تكلفة</th>
    </tr></thead><tbody>${body}</tbody></table>`;
}

async function loadBreakdowns() {
  await Promise.all($$("#breakdowns [data-dim]").map(async (box) => {
    try {
      const data = await getJSON(
        "/api/usage/breakdown?dim=" + encodeURIComponent(box.dataset.dim));
      renderBreakdown(box, unwrap(data, "breakdown") || unwrap(data, "rows") || []);
    } catch (err) {
      box.innerHTML = '<p class="error">معرفناش نجيب البيانات.</p>';
    }
  }));
}

/* ----------------------------------------------------------------- job */
async function loadJob(event) {
  event.preventDefault();
  const id = $("#jobId").value.trim();
  const box = $("#jobResult");
  if (!id) return;
  box.innerHTML = '<p class="empty">جارٍ التحميل…</p>';
  try {
    const data = await getJSON("/api/usage/jobs/" + encodeURIComponent(id));
    const job = unwrap(data, "job") || data;
    const rows = (job.rows || []).map((r) => `<tr>
        <td class="ltr">${esc(r.created_at)}</td>
        <td>${esc(r.stage || r.purpose)}</td>
        <td class="ltr">${esc(r.provider)} / ${esc(r.model)}</td>
        <td>${esc(r.status)}${r.cached ? " (كاش)" : ""}</td>
        <td class="num">${fmtNum((r.input_tokens || 0) + (r.output_tokens || 0))}</td>
        <td class="num">${fmtCost(r.actual_cost ?? r.estimated_cost ?? 0)}</td>
        <td>${esc(r.cost_type || "")}</td></tr>`).join("");
    box.innerHTML = `
      <p>طلبات API: <strong class="ltr">${fmtNum(job.api_calls)}</strong> —
         من الكاش: <strong class="ltr">${fmtNum(job.cached_hits)}</strong> —
         فشل: <strong class="ltr">${fmtNum(job.failed)}</strong> —
         توكنز: <strong class="ltr">${fmtNum(job.total_tokens)}</strong> —
         تكلفة: <strong class="ltr">${fmtCost(job.total_cost)}</strong></p>
      ${rows ? `<table><thead><tr><th>الوقت</th><th>المرحلة</th><th>المزوّد/الموديل</th>
        <th>الحالة</th><th class="num">توكنز</th><th class="num">تكلفة</th>
        <th>نوع التكلفة</th></tr></thead><tbody>${rows}</tbody></table>`
        : '<p class="empty">مفيش طلبات متسجلة للمهمة دي.</p>'}`;
  } catch (err) {
    box.innerHTML = '<p class="error">معرفناش نجيب تفاصيل المهمة.</p>';
  }
}

/* ---------------------------------------------------------------- init */
async function loadAll() {
  showError("");
  try {
    const data = await getJSON("/api/usage/overview");
    const overview = unwrap(data, "overview") || data;
    renderOverview(overview);
    if (overview.budgets) renderBudgets(overview.budgets);
    else await loadBudgets();
  } catch (err) {
    showError("معرفناش نجيب بيانات الاستخدام. حدّث الصفحة أو اتأكد من تسجيل الدخول.");
  }
  try { await loadTimeseries(); } catch (err) { /* chart stays empty */ }
  await loadBreakdowns();
}

document.addEventListener("DOMContentLoaded", () => {
  $("#refreshBtn").addEventListener("click", loadAll);
  $("#periodSel").addEventListener("change", loadTimeseries);
  $("#budgetForm").addEventListener("submit", submitBudget);
  $("#jobForm").addEventListener("submit", loadJob);
  loadAll();
});
