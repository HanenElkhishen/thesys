"use strict";
/* Simple one-screen scan: preset aggregator / website / single / upload.
   API key is sent once with the job request and never stored. */
const $ = (id) => document.getElementById(id);
const categoryEl = $("category"), modeEl = $("mode"), presetEl = $("preset");

function refreshPresets() {
  const list = (window.SIMPLE.presets || {})[categoryEl.value] || [];
  presetEl.innerHTML = "";
  list.forEach((p) => {
    const opt = document.createElement("option");
    opt.value = p.url; opt.textContent = p.name_ar; presetEl.appendChild(opt);
  });
  $("preset-hint").textContent = list.length
    ? "مصادر مجمّعة مثبتة بالفحص الحي لهذا القسم."
    : "لسه مفيش مصدر مجمّع مثبت لهذا القسم — استخدم رابط موقع أو رفع ملفات.";
  if (!list.length && modeEl.value === "preset") modeEl.value = "website";
  refreshMode();
}
function refreshMode() {
  const mode = modeEl.value;
  $("preset-row").hidden = mode !== "preset";
  $("url-row").hidden = !(mode === "website" || mode === "single");
  $("files-row").hidden = mode !== "upload";
}
categoryEl.addEventListener("change", refreshPresets);
modeEl.addEventListener("change", refreshMode);
$("toggle-key").addEventListener("click", () => {
  const key = $("api-key");
  key.type = key.type === "password" ? "text" : "password";
  $("toggle-key").textContent = key.type === "password" ? "إظهار" : "إخفاء";
});
refreshPresets();

const STATUS_AR = { success: "جاهز", auto_held: "محجوز تلقائيًا",
                    duplicate: "مكرر", failed: "فشل" };
let pollTimer = null;

function setCounts(c) {
  $("c-total").textContent = c.total; $("c-ready").textContent = c.success;
  $("c-held").textContent = c.auto_held; $("c-dup").textContent = c.duplicates;
  $("c-failed").textContent = c.failed;
}
function renderJob(job) {
  setCounts(job.counts || { total: 0, success: 0, auto_held: 0, duplicates: 0, failed: 0 });
  $("progress-wrap").hidden = false;
  $("progress-bar").style.width = (job.progress || 0) + "%";
  $("progress-msg").textContent = job.message || "";
  const items = job.items || [];
  $("empty").hidden = items.length > 0;
  $("items").innerHTML = items.slice(0, 100).map((it) => {
    const why = (it.reasons || []).join("؛ ");
    return `<li><span class="st ${it.status}">${STATUS_AR[it.status] || it.status}</span>` +
      `${escapeHtml(it.title || it.url || "")}` +
      (it.organization ? ` — ${escapeHtml(it.organization)}` : "") +
      (it.deadline ? ` · آخر موعد ${escapeHtml(it.deadline)}` : "") +
      (why ? `<span class="why">${escapeHtml(why)}</span>` : "") + "</li>";
  }).join("");
  const done = ["done", "blocked", "error"].includes(job.status);
  if (done) {
    $("start").disabled = false;
    const ex = $("download-excel"), rv = $("download-review");
    ex.href = `/api/workflow/jobs/${job.job_id}/export.xlsx`;
    rv.href = `/api/workflow/jobs/${job.job_id}/review.xlsx`;
    ex.classList.remove("is-disabled"); rv.classList.remove("is-disabled");
    ex.removeAttribute("aria-disabled"); rv.removeAttribute("aria-disabled");
  }
  return done;
}
function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (ch) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
}
async function poll(jobId) {
  try {
    const res = await fetch(`/api/workflow/jobs/${jobId}`);
    const job = await res.json();
    if (!res.ok) throw new Error(job.error || "تعذر جلب حالة الفحص.");
    if (!renderJob(job)) pollTimer = setTimeout(() => poll(jobId), 1500);
  } catch (err) {
    $("form-error").hidden = false;
    $("form-error").textContent = err.message;
    $("start").disabled = false;
  }
}

$("scan-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("form-error").hidden = true;
  const category = categoryEl.value;
  const uiMode = modeEl.value;
  const mode = uiMode === "preset" ? "website" : uiMode;
  const url = uiMode === "preset" ? presetEl.value : $("url").value.trim();
  if ((mode === "website" || mode === "single") && !url) {
    $("form-error").hidden = false;
    $("form-error").textContent = "اختار مصدرًا مجمّعًا أو أدخل الرابط أولًا.";
    return;
  }
  const provider = $("provider").value, model = $("model").value.trim(),
        apiKey = $("api-key").value;
  $("start").disabled = true;
  $("progress-wrap").hidden = false;
  $("progress-bar").style.width = "5%";
  $("progress-msg").textContent = "بدأ الفحص…";
  try {
    let res;
    if (mode === "upload") {
      const files = $("files").files;
      if (!files.length) throw new Error("اختار ملفًا واحدًا على الأقل للرفع.");
      const form = new FormData();
      form.append("mode", "upload");
      [...files].forEach((f) => form.append("files", f));
      if (provider) form.append("provider", provider);
      if (model) form.append("model", model);
      if (apiKey) form.append("api_key", apiKey);
      res = await fetch(`/api/workflow/${category}/jobs`, { method: "POST", body: form });
    } else {
      res = await fetch(`/api/workflow/${category}/jobs`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode, url, provider, model, api_key: apiKey }),
      });
    }
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "تعذر بدء الفحص.");
    clearTimeout(pollTimer);
    poll(data.job_id);
  } catch (err) {
    $("form-error").hidden = false;
    $("form-error").textContent = err.message;
    $("start").disabled = false;
  }
});
