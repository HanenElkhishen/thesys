/* Opportunity Intelligence System — unified workflow UI.
 *
 * Contract (backend in app.py / workflow.py):
 *   POST /api/workflow/<category>/jobs        JSON {mode,url,provider,model,
 *        api_key,fallback_provider,fallback_model,fallback_api_key}
 *        or multipart (files + same fields) -> 202 {job_id}
 *   GET  /api/workflow/jobs/<id>              {status,progress,discovered,
 *        message,error,counts:{total,success,auto_held,failed,duplicates},
 *        items:[{title,organization,deadline,url,status,reasons,row}]}
 *   POST /api/workflow/jobs/<id>/retry-failed JSON provider fields -> 202
 *   GET  /api/workflow/jobs/<id>/export.xlsx | review.xlsx
 *   GET  /api/workflow/jobs?category=<cat>    {jobs:[...]}
 *   GET  /api/workflow/dashboard              {categories:{cat:{sources,
 *        enabled_sources,columns}},jobs:[...]}
 *
 * API keys live in sessionStorage ONLY (cleared when the tab closes),
 * never in persistent storage, URLs, or logs. Auto-held records are a
 * system decision excluded from export — never a manual task for the user.
 */
(function () {
  "use strict";

  var config = window.WORKFLOW || {};
  var category = config.category || document.body.dataset.category || "tenders";
  var columns = Array.isArray(config.columns) ? config.columns : [];

  function $(id) { return document.getElementById(id); }
  function text(el, value) { if (el) el.textContent = value == null ? "" : String(value); }

  var els = {
    form: $("workflow-form"),
    formError: $("form-error"),
    startBtn: $("start-btn"),
    provider: $("provider"),
    model: $("model"),
    apiKey: $("api-key"),
    fallbackProvider: $("fallback-provider"),
    fallbackModel: $("fallback-model"),
    fallbackApiKey: $("fallback-api-key"),
    modelSuggestions: $("model-suggestions"),
    fallbackModelSuggestions: $("fallback-model-suggestions"),
    websiteUrl: $("website-url"),
    singleUrl: $("single-url"),
    files: $("files"),
    fileList: $("file-list"),
    dashboardRefresh: $("dashboard-refresh"),
    progressCard: $("progress-card"),
    jobStatus: $("job-status"),
    progressBar: $("progress-bar"),
    progressFill: $("progress-fill"),
    progressPct: $("progress-pct"),
    discoveredCount: $("discovered-count"),
    jobMessage: $("job-message"),
    jobError: $("job-error"),
    resultsCard: $("results-card"),
    countTotal: $("count-total"),
    countSuccess: $("count-success"),
    countHeld: $("count-held"),
    countFailed: $("count-failed"),
    countDuplicates: $("count-duplicates"),
    downloadExcel: $("download-excel"),
    downloadReview: $("download-review"),
    retryFailed: $("retry-failed"),
    resultsBody: $("results-body"),
    resultsEmpty: $("results-empty"),
    jobList: $("job-list"),
    recentEmpty: $("recent-empty"),
    recentRefresh: $("recent-refresh"),
    dialog: $("item-dialog"),
    dialogTitle: $("dialog-title"),
    dialogMeta: $("dialog-meta"),
    dialogReasonsWrap: $("dialog-reasons-wrap"),
    dialogReasons: $("dialog-reasons"),
    dialogRow: $("dialog-row"),
    dialogClose: $("dialog-close")
  };

  var numberFormat = new Intl.NumberFormat("ar-EG");
  function num(value) {
    var n = Number(value);
    return numberFormat.format(isFinite(n) ? n : 0);
  }

  var JOB_STATUS = {
    queued: "في الانتظار",
    running: "جارٍ الاستخراج…",
    done: "اكتملت",
    blocked: "الموقع منع الوصول",
    error: "حدث خطأ"
  };
  var TERMINAL = { done: true, blocked: true, error: true };

  var ITEM_STATUS = {
    success: { label: "استُخرجت بنجاح", badge: "badge-success" },
    auto_held: { label: "محتجزة تلقائيًا", badge: "badge-held" },
    failed: { label: "فشلت", badge: "badge-failed" },
    duplicate: { label: "مكررة", badge: "badge-duplicate" }
  };

  var MODE_LABEL = {
    website: "رابط موقع",
    single: "رابط واحد",
    upload: "رفع ملفات"
  };

  /* Models the backend providers can actually invoke (providers.py);
     Google Cloud Vision has no selectable model. Free text stays allowed
     so a newly released model name is never blocked by this list. */
  var MODEL_SUGGESTIONS = {
    gemini: ["gemini-3.5-flash-lite", "gemini-3.6-flash"],
    openrouter: ["nvidia/nemotron-3.5-super-vl:free"],
    google_cloud_vision: []
  };

  var state = {
    mode: "website",
    jobId: null,
    jobStatus: null,
    counts: { total: 0, success: 0, auto_held: 0, failed: 0, duplicates: 0 },
    items: [],
    pollTimer: null,
    pollSeq: 0,
    pollFailures: 0,
    pollGaveUp: false,
    busy: false
  };

  /* ---------------- session-only settings (incl. API keys) ------------- */
  var SESSION_PREFIX = "workflow:";
  function sessionGet(key) {
    try { return window.sessionStorage.getItem(SESSION_PREFIX + key); }
    catch (e) { return null; }
  }
  function sessionSet(key, value) {
    try {
      if (value) window.sessionStorage.setItem(SESSION_PREFIX + key, value);
      else window.sessionStorage.removeItem(SESSION_PREFIX + key);
    } catch (e) { /* storage unavailable: keys simply are not remembered */ }
  }

  var SESSION_FIELDS = [
    ["provider", els.provider],
    ["model", els.model],
    ["api_key", els.apiKey],
    ["fallback_provider", els.fallbackProvider],
    ["fallback_model", els.fallbackModel],
    ["fallback_api_key", els.fallbackApiKey]
  ];

  function restoreSessionFields() {
    SESSION_FIELDS.forEach(function (pair) {
      var saved = sessionGet(pair[0]);
      if (saved != null && pair[1]) pair[1].value = saved;
    });
  }

  function bindSessionFields() {
    SESSION_FIELDS.forEach(function (pair) {
      if (!pair[1]) return;
      var save = function () { sessionSet(pair[0], pair[1].value.trim()); };
      pair[1].addEventListener("input", save);
      pair[1].addEventListener("change", save);
    });
  }

  /* ---------------- provider / model / key controls -------------------- */
  function fillSuggestions(datalist, provider) {
    if (!datalist) return;
    datalist.textContent = "";
    (MODEL_SUGGESTIONS[provider] || []).forEach(function (model) {
      var option = document.createElement("option");
      option.value = model;
      datalist.appendChild(option);
    });
  }

  function syncProviderControls() {
    fillSuggestions(els.modelSuggestions, els.provider.value);
    fillSuggestions(els.fallbackModelSuggestions, els.fallbackProvider.value);
    var vision = els.provider.value === "google_cloud_vision";
    els.model.disabled = vision;
    els.model.placeholder = vision
      ? "لا يوجد موديل قابل للاختيار لهذا المزوّد"
      : "اتركه فارغًا للموديل الافتراضي";
    var fallbackVision = els.fallbackProvider.value === "google_cloud_vision";
    var noFallback = !els.fallbackProvider.value;
    els.fallbackModel.disabled = noFallback || fallbackVision;
    els.fallbackApiKey.disabled = noFallback;
    els.fallbackModel.placeholder = fallbackVision
      ? "لا يوجد موديل قابل للاختيار لهذا المزوّد"
      : "اتركه فارغًا للافتراضي";
  }

  function bindKeyToggles() {
    document.querySelectorAll("[data-toggle-key]").forEach(function (button) {
      button.addEventListener("click", function () {
        var input = $(button.getAttribute("data-toggle-key"));
        if (!input) return;
        var show = input.type === "password";
        input.type = show ? "text" : "password";
        button.textContent = show ? "إخفاء" : "إظهار";
        button.setAttribute("aria-pressed", show ? "true" : "false");
        input.focus();
      });
    });
  }

  /* ---------------- input-mode tabs ------------------------------------ */
  var tabs = Array.prototype.slice.call(document.querySelectorAll(".tab[data-mode]"));

  function selectMode(mode, focusTab) {
    state.mode = mode;
    tabs.forEach(function (tab) {
      var active = tab.getAttribute("data-mode") === mode;
      tab.classList.toggle("is-active", active);
      tab.setAttribute("aria-selected", active ? "true" : "false");
      tab.tabIndex = active ? 0 : -1;
      var panel = $(tab.getAttribute("aria-controls"));
      if (panel) panel.hidden = !active;
      if (active && focusTab) tab.focus();
    });
    hideFormError();
  }

  function bindTabs() {
    tabs.forEach(function (tab, index) {
      tab.addEventListener("click", function () {
        selectMode(tab.getAttribute("data-mode"), false);
      });
      tab.addEventListener("keydown", function (event) {
        var next = null;
        /* RTL: the next tab visually sits to the left. */
        if (event.key === "ArrowLeft") next = (index + 1) % tabs.length;
        else if (event.key === "ArrowRight") next = (index - 1 + tabs.length) % tabs.length;
        else if (event.key === "Home") next = 0;
        else if (event.key === "End") next = tabs.length - 1;
        if (next != null) {
          event.preventDefault();
          selectMode(tabs[next].getAttribute("data-mode"), true);
        }
      });
    });
  }

  function formatSize(bytes) {
    if (!isFinite(bytes)) return "";
    if (bytes < 1024) return num(bytes) + " بايت";
    if (bytes < 1024 * 1024) return num(Math.round(bytes / 102.4) / 10) + " كيلوبايت";
    return num(Math.round(bytes / 104857.6) / 10) + " ميجابايت";
  }

  function renderFileList() {
    els.fileList.textContent = "";
    Array.prototype.forEach.call(els.files.files || [], function (file) {
      var li = document.createElement("li");
      li.textContent = file.name + " (" + formatSize(file.size) + ")";
      els.fileList.appendChild(li);
    });
  }

  /* ---------------- plain-Arabic errors -------------------------------- */
  var ARABIC_RE = /[\u0600-\u06FF]/;

  function plainError(message, fallback) {
    if (message && ARABIC_RE.test(String(message))) return String(message);
    return fallback;
  }

  function httpErrorMessage(status, serverMessage) {
    var fromServer = plainError(serverMessage, null);
    if (fromServer) return fromServer;
    if (status === 400) return "البيانات المدخلة غير صحيحة. راجع الرابط أو الملفات وحاول مرة أخرى.";
    if (status === 401 || status === 403) return "غير مصرّح بتنفيذ هذا الإجراء. تأكد من صلاحيات الوصول وحاول مرة أخرى.";
    if (status === 404) return "المطلوب غير موجود. حدّث الصفحة وحاول مرة أخرى.";
    if (status === 413) return "حجم الملفات أكبر من الحد المسموح. قلّل عدد الملفات أو حجمها وحاول مرة أخرى.";
    if (status === 429) return "طلبات كثيرة في وقت قصير. انتظر قليلًا ثم حاول مرة أخرى.";
    if (status >= 500) return "حدث خطأ في الخادم. حاول مرة أخرى بعد قليل.";
    return "تعذّر إتمام الطلب. حاول مرة أخرى.";
  }

  function fetchJson(url, options) {
    return fetch(url, options).then(function (response) {
      return response.text().then(function (body) {
        var data = null;
        try { data = body ? JSON.parse(body) : null; } catch (e) { data = null; }
        if (!response.ok) {
          throw new Error(httpErrorMessage(response.status, data && data.error));
        }
        if (data == null) throw new Error("وصل رد غير مفهوم من الخادم. حاول مرة أخرى.");
        return data;
      });
    }, function () {
      throw new Error("تعذّر الاتصال بالخادم. تأكد من الإنترنت وأن النظام يعمل، ثم حاول مرة أخرى.");
    });
  }

  function showFormError(message) {
    text(els.formError, message);
    els.formError.hidden = false;
  }
  function hideFormError() {
    els.formError.hidden = true;
    text(els.formError, "");
  }
  function showJobError(message) {
    text(els.jobError, message);
    els.jobError.hidden = !message;
  }

  /* ---------------- dashboard ------------------------------------------ */
  function renderDashboard(data) {
    var categories = (data && data.categories) || {};
    document.querySelectorAll("[data-dash-category]").forEach(function (card) {
      var stats = categories[card.getAttribute("data-dash-category")] || {};
      var values = {
        sources: stats.sources,
        enabled: stats.enabled_sources,
        columns: stats.columns,
        opportunities: stats.opportunities
      };
      card.querySelectorAll("[data-stat]").forEach(function (dd) {
        var value = values[dd.getAttribute("data-stat")];
        text(dd, value == null ? "—" : num(value));
      });
    });
  }

  var dashboardError = null;
  function showDashboardError(message) {
    if (!dashboardError) {
      dashboardError = document.createElement("p");
      dashboardError.className = "alert alert-error";
      dashboardError.setAttribute("role", "alert");
      var card = document.getElementById("dashboard");
      var grid = card && card.querySelector(".dash-grid");
      if (card && grid) card.insertBefore(dashboardError, grid);
    }
    text(dashboardError, message);
    dashboardError.hidden = !message;
  }

  function loadDashboard() {
    els.dashboardRefresh.disabled = true;
    return fetchJson("/api/workflow/dashboard")
      .then(function (data) {
        renderDashboard(data);
        showDashboardError(data && data.registry_error
          ? plainError(data.registry_error,
              "تعذّر قراءة سجل المصادر، فأعداد المصادر قد لا تكون مكتملة.")
          : "");
      })
      .catch(function (error) {
        /* Stats stay as "—"; surface the reason without blocking the page. */
        showDashboardError(error.message);
      })
      .then(function () { els.dashboardRefresh.disabled = false; });
  }

  /* ---------------- recent jobs ---------------------------------------- */
  function badge(status) {
    var info = ITEM_STATUS[status] || { label: status || "—", badge: "" };
    var span = document.createElement("span");
    span.className = "badge " + info.badge;
    span.textContent = info.label;
    return span;
  }

  function jobBadge(status) {
    var span = document.createElement("span");
    var cls = status === "done" ? "badge-success"
      : status === "blocked" || status === "error" ? "badge-failed"
      : status === "running" || status === "queued" ? "badge-duplicate" : "";
    span.className = "badge " + cls;
    span.textContent = JOB_STATUS[status] || status || "—";
    return span;
  }

  function formatWhen(iso) {
    var date = new Date(iso);
    if (isNaN(date.getTime())) return "";
    return new Intl.DateTimeFormat("ar-EG", {
      dateStyle: "medium", timeStyle: "short"
    }).format(date);
  }

  function countsSummary(counts) {
    counts = counts || {};
    return "الإجمالي " + num(counts.total) +
      " · ناجحة " + num(counts.success) +
      " · محتجزة تلقائيًا " + num(counts.auto_held) +
      " · فاشلة " + num(counts.failed) +
      " · مكررة " + num(counts.duplicates);
  }

  function renderRecentJobs(jobs) {
    els.jobList.textContent = "";
    els.recentEmpty.hidden = jobs.length > 0;
    jobs.forEach(function (job) {
      var li = document.createElement("li");
      var button = document.createElement("button");
      button.type = "button";
      button.className = "job-item" + (job.job_id === state.jobId ? " is-current" : "");

      var when = document.createElement("span");
      when.className = "job-when";
      when.textContent = formatWhen(job.created_at) || "مهمة سابقة";

      var meta = document.createElement("span");
      meta.className = "job-meta";
      var ref = job.input_ref ? " — " + job.input_ref : "";
      meta.textContent = (MODE_LABEL[job.mode] || job.mode || "") + ref +
        " · " + countsSummary(job.counts);
      meta.title = job.input_ref || "";

      button.appendChild(when);
      button.appendChild(meta);
      button.appendChild(jobBadge(job.status));
      button.addEventListener("click", function () { openJob(job.job_id); });
      li.appendChild(button);
      els.jobList.appendChild(li);
    });
  }

  function loadRecentJobs() {
    els.recentRefresh.disabled = true;
    return fetchJson("/api/workflow/jobs?category=" + encodeURIComponent(category))
      .then(function (data) { renderRecentJobs(data.jobs || []); })
      .catch(function (error) {
        els.jobList.textContent = "";
        els.recentEmpty.hidden = false;
        text(els.recentEmpty, error.message);
      })
      .then(function () { els.recentRefresh.disabled = false; });
  }

  /* ---------------- results rendering ---------------------------------- */
  function setDownload(link, href, enabled) {
    if (enabled) {
      link.href = href;
      link.classList.remove("is-disabled");
      link.removeAttribute("aria-disabled");
      link.removeAttribute("tabindex");
    } else {
      link.removeAttribute("href");
      link.classList.add("is-disabled");
      link.setAttribute("aria-disabled", "true");
      link.tabIndex = -1;
    }
  }

  function updateActions() {
    var terminal = !!TERMINAL[state.jobStatus];
    var hasJob = !!state.jobId;
    var nonSuccess = state.counts.auto_held + state.counts.failed + state.counts.duplicates;
    /* Excel (qualified rows only, exact schema) once the job settles —
       even with zero qualified rows it is the valid header-only template. */
    setDownload(els.downloadExcel,
      hasJob ? "/api/workflow/jobs/" + encodeURIComponent(state.jobId) + "/export.xlsx" : "#",
      hasJob && terminal);
    /* Audit report of auto-held/failed/duplicate — اطلاع وتدقيق فقط،
       وليس مهمة مراجعة مطلوبة من المستخدم. */
    setDownload(els.downloadReview,
      hasJob ? "/api/workflow/jobs/" + encodeURIComponent(state.jobId) + "/review.xlsx" : "#",
      hasJob && terminal && nonSuccess > 0);
    els.retryFailed.disabled = !(hasJob && terminal && state.counts.failed > 0) || state.busy;
    var running = hasJob && !terminal && !state.pollGaveUp;
    els.startBtn.disabled = running || state.busy;
    text(els.startBtn, running ? "جارٍ الاستخراج…" : "بدء الاستخراج");
  }

  function isHttpUrl(value) {
    try {
      var url = new URL(value);
      return url.protocol === "http:" || url.protocol === "https:";
    } catch (e) { return false; }
  }

  function renderItems(items) {
    state.items = items || [];
    els.resultsBody.textContent = "";
    var running = state.jobStatus && !TERMINAL[state.jobStatus];
    els.resultsEmpty.hidden = state.items.length > 0;
    if (!state.items.length) {
      text(els.resultsEmpty, running
        ? "جارٍ الاستخراج… ستظهر النتائج هنا فور اكتشافها."
        : "لا توجد نتائج في هذه المهمة.");
    }
    state.items.forEach(function (item, index) {
      var tr = document.createElement("tr");

      var title = document.createElement("td");
      title.className = "title-cell";
      title.textContent = item.title || "بدون عنوان";
      tr.appendChild(title);

      var org = document.createElement("td");
      org.textContent = item.organization || "—";
      tr.appendChild(org);

      var deadline = document.createElement("td");
      deadline.textContent = item.deadline || "—";
      tr.appendChild(deadline);

      var status = document.createElement("td");
      status.appendChild(badge(item.status));
      tr.appendChild(status);

      var source = document.createElement("td");
      if (item.url && isHttpUrl(item.url)) {
        var link = document.createElement("a");
        link.href = item.url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = item.url;
        link.dir = "ltr";
        source.appendChild(link);
      } else {
        source.textContent = item.url || "—";
      }
      tr.appendChild(source);

      var detail = document.createElement("td");
      var button = document.createElement("button");
      button.type = "button";
      button.className = "btn btn-ghost btn-sm";
      button.textContent = "التفاصيل";
      button.addEventListener("click", function () { openItemDialog(index); });
      detail.appendChild(button);
      tr.appendChild(detail);

      els.resultsBody.appendChild(tr);
    });
  }

  function renderJob(job) {
    state.jobId = job.job_id || state.jobId;
    state.jobStatus = job.status || null;
    state.counts = Object.assign(
      { total: 0, success: 0, auto_held: 0, failed: 0, duplicates: 0 },
      job.counts || {});

    els.progressCard.hidden = false;
    els.resultsCard.hidden = false;

    text(els.jobStatus, JOB_STATUS[job.status] || job.status || "—");
    els.jobStatus.classList.toggle("is-done", job.status === "done");
    els.jobStatus.classList.toggle("is-failed",
      job.status === "blocked" || job.status === "error");

    var progress = Math.max(0, Math.min(100, Number(job.progress) || 0));
    if (TERMINAL[job.status]) progress = 100;
    els.progressFill.style.width = progress + "%";
    els.progressBar.setAttribute("aria-valuenow", String(Math.round(progress)));
    text(els.progressPct, num(Math.round(progress)) + "٪");
    text(els.discoveredCount, num(job.discovered != null ? job.discovered : state.counts.total));
    text(els.jobMessage, plainError(job.message,
      TERMINAL[job.status] ? "انتهت المهمة." : "جارٍ العمل على المهمة…"));

    if (job.status === "blocked") {
      showJobError(plainError(job.error,
        "الموقع منع الوصول الآلي (حماية أو تسجيل دخول أو حد للطلبات). جرّب رابط صفحة الإعلانات مباشرة أو ارفع الملفات بدلًا من ذلك."));
    } else if (job.status === "error") {
      showJobError(plainError(job.error,
        "حدث خطأ أثناء الاستخراج. النتائج الجزئية محفوظة، ويمكنك إعادة محاولة العناصر الفاشلة فقط."));
    } else {
      showJobError("");
    }

    text(els.countTotal, num(state.counts.total));
    text(els.countSuccess, num(state.counts.success));
    text(els.countHeld, num(state.counts.auto_held));
    text(els.countFailed, num(state.counts.failed));
    text(els.countDuplicates, num(state.counts.duplicates));

    renderItems(job.items || []);
    updateActions();
  }

  /* ---------------- item detail dialog --------------------------------- */
  function reasonLabel(reason) {
    var raw = String(reason || "");
    var exact = {
      "duplicate:already_in_store": "مكررة: موجودة بالفعل في النظام، فلم تُضف مرة أخرى.",
      "ocr_unverified": "النص مستخرج من صورة (OCR) ولم يتم التحقق منه بمزوّد ذكاء اصطناعي.",
      "ocr_dependent_deadline_missing": "الموعد النهائي غير واضح في مصدر يعتمد على قراءة الصور.",
      "source_blocked": "المصدر محظور أو غير متاح للاستخراج الآلي.",
      "source_needs_review": "المصدر غير موثّق بالكامل بعد، فاحتجز النظام السجل احتياطيًا.",
      "source_needs_review_deadline_missing": "الموعد النهائي غير مذكور في مصدر غير موثّق بالكامل.",
      "source_auto_held_by_policy": "سياسة المصدر تقضي باحتجاز سجلاته تلقائيًا.",
      "category_keyword_missing": "لا توجد دلالة واضحة على أن السجل ينتمي لهذا القسم.",
      "egypt_eligibility_unconfirmed": "لم يتأكد النظام من صلة السجل بمصر أو أهلية المتقدمين منها."
    };
    if (exact[raw]) return exact[raw];
    var match;
    if ((match = raw.match(/^quality_gate:missing required field:\s*(.+)$/)))
      return "حقل مطلوب ناقص: " + match[1];
    if (raw.indexOf("quality_gate:") === 0)
      return "لم يجتز فحص الجودة: " + raw.slice("quality_gate:".length);
    if ((match = raw.match(/^incomplete_fields:completeness=([\d.]+)/)))
      return "اكتمال البيانات منخفض (" + num(Math.round(parseFloat(match[1]) * 100)) + "٪).";
    if ((match = raw.match(/^confidence_below_threshold:([\d.]+)/)))
      return "ثقة النظام في السجل أقل من الحد المطلوب للتصدير (" +
        num(Math.round(parseFloat(match[1]) * 100)) + "٪).";
    if (raw.indexOf("duplicate_risk:") === 0)
      return "يوجد خطر تكرار مع سجل موجود بالفعل (نفس العنوان والجهة تقريبًا).";
    if (raw.indexOf("category_exclusion_marker:") === 0)
      return "يحتوي السجل على مؤشر يخرجه من هذا القسم: " +
        raw.slice("category_exclusion_marker:".length);
    if (raw.indexOf("invalid_date:") === 0)
      return "تاريخ غير صالح أو غير قابل للقراءة بدقة: " + raw.slice("invalid_date:".length);
    if (ARABIC_RE.test(raw)) return raw;
    /* Failed-item reasons carry raw exception text; keep it for audit but
       lead with a plain-Arabic explanation. */
    return "تعذّرت معالجة هذا العنصر. التفاصيل الفنية: " + raw;
  }

  function openItemDialog(index) {
    var item = state.items[index];
    if (!item) return;
    text(els.dialogTitle, item.title || "تفاصيل الفرصة");

    var metaParts = [];
    var info = ITEM_STATUS[item.status];
    if (info) metaParts.push("الحالة: " + info.label);
    if (item.organization) metaParts.push("الجهة: " + item.organization);
    if (item.deadline) metaParts.push("الموعد النهائي: " + item.deadline);
    if (item.url) metaParts.push("المصدر: " + item.url);
    text(els.dialogMeta, metaParts.join(" · "));

    var reasons = Array.isArray(item.reasons) ? item.reasons : [];
    els.dialogReasons.textContent = "";
    els.dialogReasonsWrap.hidden = reasons.length === 0;
    reasons.forEach(function (reason) {
      var li = document.createElement("li");
      li.textContent = reasonLabel(reason);
      els.dialogReasons.appendChild(li);
    });
    if (item.status === "auto_held") {
      var note = document.createElement("li");
      note.textContent = "قرار احتجاز تلقائي من النظام واستُبعد من التصدير — " +
        "لا يلزمك أي إجراء أو مراجعة يدوية.";
      els.dialogReasons.appendChild(note);
      els.dialogReasonsWrap.hidden = false;
    }

    var row = item.row && typeof item.row === "object" ? item.row : {};
    var keys = columns.slice();
    Object.keys(row).forEach(function (key) {
      if (keys.indexOf(key) === -1) keys.push(key);
    });
    els.dialogRow.textContent = "";
    if (!keys.length) {
      var emptyTr = document.createElement("tr");
      var emptyTd = document.createElement("td");
      emptyTd.textContent = "لا توجد بيانات مستخرجة لهذا العنصر.";
      emptyTr.appendChild(emptyTd);
      els.dialogRow.appendChild(emptyTr);
    }
    keys.forEach(function (key) {
      var tr = document.createElement("tr");
      var th = document.createElement("th");
      th.scope = "row";
      th.textContent = key;
      var td = document.createElement("td");
      var value = row[key];
      if (value == null || value === "") td.textContent = "—";
      else if (Array.isArray(value)) td.textContent = value.join("، ") || "—";
      else if (typeof value === "object") td.textContent = JSON.stringify(value);
      else td.textContent = String(value);
      tr.appendChild(th);
      tr.appendChild(td);
      els.dialogRow.appendChild(tr);
    });

    if (typeof els.dialog.showModal === "function") els.dialog.showModal();
    else els.dialog.setAttribute("open", "");
  }

  function bindDialog() {
    els.dialogClose.addEventListener("click", function () { els.dialog.close(); });
    els.dialog.addEventListener("click", function (event) {
      if (event.target === els.dialog) els.dialog.close();
    });
  }

  /* ---------------- polling -------------------------------------------- */
  function stopPolling() {
    state.pollSeq += 1;
    if (state.pollTimer) window.clearTimeout(state.pollTimer);
    state.pollTimer = null;
  }

  function pollJob(jobId) {
    stopPolling();
    state.pollGaveUp = false;
    var seq = state.pollSeq;
    state.pollFailures = 0;

    function tick() {
      if (seq !== state.pollSeq) return;
      fetchJson("/api/workflow/jobs/" + encodeURIComponent(jobId))
        .then(function (job) {
          if (seq !== state.pollSeq) return;
          state.pollFailures = 0;
          renderJob(job);
          if (TERMINAL[job.status]) {
            stopPolling();
            loadRecentJobs();
            loadDashboard();
          } else {
            state.pollTimer = window.setTimeout(tick, 1500);
          }
        })
        .catch(function (error) {
          if (seq !== state.pollSeq) return;
          state.pollFailures += 1;
          if (state.pollFailures >= 8) {
            showJobError(error.message +
              " توقّف التحديث التلقائي؛ حدّث الصفحة أو اختر المهمة من قائمة المهام الأخيرة لمتابعتها.");
            state.pollGaveUp = true;
            updateActions();
            return;
          }
          showJobError("تعذّر تحديث حالة المهمة مؤقتًا، وستتم إعادة المحاولة تلقائيًا…");
          state.pollTimer = window.setTimeout(tick, 3000);
        });
    }
    tick();
  }

  function openJob(jobId) {
    if (!jobId) return;
    stopPolling();
    state.jobId = jobId;
    sessionSet("job:" + category, jobId);
    els.progressCard.hidden = false;
    els.resultsCard.hidden = false;
    text(els.jobMessage, "جارٍ تحميل المهمة…");
    showJobError("");
    els.progressCard.scrollIntoView({ behavior: "smooth", block: "start" });
    pollJob(jobId);
    loadRecentJobs();
  }

  /* ---------------- start / retry -------------------------------------- */
  function providerFields() {
    return {
      provider: els.provider.value,
      model: els.model.disabled ? "" : els.model.value.trim(),
      api_key: els.apiKey.value.trim(),
      fallback_provider: els.fallbackProvider.value,
      fallback_model: els.fallbackModel.disabled ? "" : els.fallbackModel.value.trim(),
      fallback_api_key: els.fallbackProvider.value ? els.fallbackApiKey.value.trim() : ""
    };
  }

  function validateProviderFields(fields) {
    if (fields.fallback_provider && !fields.fallback_api_key) {
      return { message: "اخترت مزوّدًا احتياطيًا دون مفتاح API. أدخل المفتاح الاحتياطي أو ألغِ المزوّد الاحتياطي.",
               focus: els.fallbackApiKey };
    }
    return null;
  }

  function validateInput() {
    if (state.mode === "upload") {
      if (!els.files.files || !els.files.files.length) {
        return { message: "اختر ملفًا واحدًا على الأقل للرفع.", focus: els.files };
      }
      return null;
    }
    var input = state.mode === "single" ? els.singleUrl : els.websiteUrl;
    var value = input.value.trim();
    if (!value) {
      return { message: state.mode === "single"
                 ? "أدخل رابط الفرصة أولًا."
                 : "أدخل رابط صفحة المصدر أولًا.",
               focus: input };
    }
    if (!isHttpUrl(value)) {
      return { message: "الرابط غير صحيح. أدخل رابطًا كاملًا يبدأ بـ https:// أو http://",
               focus: input };
    }
    return null;
  }

  function startJob(event) {
    event.preventDefault();
    if (state.busy) return;
    hideFormError();

    var fields = providerFields();
    var problem = validateProviderFields(fields) || validateInput();
    if (problem) {
      showFormError(problem.message);
      if (problem.focus) problem.focus.focus();
      return;
    }

    var url = state.mode === "single" ? els.singleUrl.value.trim()
      : state.mode === "website" ? els.websiteUrl.value.trim() : "";

    var options;
    if (state.mode === "upload") {
      var formData = new FormData();
      formData.append("mode", "upload");
      Object.keys(fields).forEach(function (key) { formData.append(key, fields[key]); });
      Array.prototype.forEach.call(els.files.files, function (file) {
        formData.append("files", file, file.name);
      });
      options = { method: "POST", body: formData };
    } else {
      options = {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(Object.assign({ mode: state.mode, url: url }, fields))
      };
    }

    state.busy = true;
    updateActions();
    text(els.startBtn, "جارٍ بدء المهمة…");

    fetchJson("/api/workflow/" + encodeURIComponent(category) + "/jobs", options)
      .then(function (data) {
        if (!data.job_id) throw new Error("لم يرجع الخادم رقم المهمة. حاول مرة أخرى.");
        state.busy = false;
        state.jobId = data.job_id;
        state.jobStatus = data.status || "queued";
        state.counts = { total: 0, success: 0, auto_held: 0, failed: 0, duplicates: 0 };
        sessionSet("job:" + category, data.job_id);
        renderJob({
          job_id: data.job_id, status: state.jobStatus, progress: 0,
          discovered: 0, message: "تم استلام المهمة وستبدأ المعالجة الآن…",
          counts: state.counts, items: []
        });
        els.progressCard.scrollIntoView({ behavior: "smooth", block: "start" });
        pollJob(data.job_id);
        loadRecentJobs();
      })
      .catch(function (error) {
        state.busy = false;
        updateActions();
        showFormError(error.message);
      });
  }

  function setRetryLabel(label) {
    var node = els.retryFailed.firstChild;
    if (node && node.nodeType === 3) node.textContent = label;
    else text(els.retryFailed, label);
  }

  function retryFailed() {
    if (!state.jobId || state.busy) return;
    hideFormError();
    var fields = providerFields();
    var problem = validateProviderFields(fields);
    if (problem) {
      showFormError(problem.message);
      if (problem.focus) problem.focus.focus();
      return;
    }
    state.busy = true;
    updateActions();
    setRetryLabel("جارٍ إعادة المحاولة…");

    fetchJson("/api/workflow/jobs/" + encodeURIComponent(state.jobId) + "/retry-failed", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(fields)
    })
      .then(function () {
        state.busy = false;
        setRetryLabel("إعادة محاولة الفاشلة ");
        state.jobStatus = "running";
        showJobError("");
        text(els.jobMessage, "إعادة محاولة العناصر الفاشلة فقط…");
        updateActions();
        pollJob(state.jobId);
      })
      .catch(function (error) {
        state.busy = false;
        setRetryLabel("إعادة محاولة الفاشلة ");
        updateActions();
        showJobError(error.message);
      });
  }

  /* ---------------- init ------------------------------------------------ */
  function init() {
    restoreSessionFields();
    bindSessionFields();
    bindKeyToggles();
    bindTabs();
    bindDialog();
    selectMode("website", false);
    syncProviderControls();
    els.provider.addEventListener("change", syncProviderControls);
    els.fallbackProvider.addEventListener("change", syncProviderControls);
    els.files.addEventListener("change", renderFileList);
    els.form.addEventListener("submit", startJob);
    els.retryFailed.addEventListener("click", retryFailed);
    [els.downloadExcel, els.downloadReview].forEach(function (link) {
      link.addEventListener("click", function (event) {
        if (link.classList.contains("is-disabled")) event.preventDefault();
      });
    });
    els.dashboardRefresh.addEventListener("click", loadDashboard);
    els.recentRefresh.addEventListener("click", loadRecentJobs);

    updateActions();
    loadDashboard();
    loadRecentJobs();

    /* Resume the job this tab was watching (session-only, like the keys). */
    var savedJob = sessionGet("job:" + category);
    if (savedJob) {
      state.jobId = savedJob;
      els.progressCard.hidden = false;
      els.resultsCard.hidden = false;
      pollJob(savedJob);
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
