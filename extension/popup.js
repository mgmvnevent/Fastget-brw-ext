const UI = window.YtdlpUI;
const t = (key, vars) => UI.t(key, vars);

let currentTabId = null;
let currentWindowId = null;
let currentTabUrl = "";
let currentTabTitle = "";
let idmBusy = false;
let thumbBusy = false;
let batchBusy = false;
const copyingJobIds = new Set();
const stoppingLiveIds = new Set();
const aiSubJobIds = new Set();
const VALID_WHISPER_MODELS = new Set(["tiny", "base", "small", "medium", "large-v3-turbo"]);
const VALID_WHISPER_LANGS = new Set(["auto", "vi", "en", "ja", "ko", "zh"]);
let pendingDuplicateRetry = null;
let activeSpecialToast = null;
let presetDirty = false;
let settingsDirty = false;
let lastProbeData = null;
let lastPlaylistData = null;
let lastPlClickIdx = null;
let probeSeq = 0;
let lastJobsSig = "";
let lastJobsStructSig = "";
let lastInlineStructSig = "";
let popupToastTimer = null;
let tabSpeed = 1.0;
let speedManualOverride = undefined;
let speedOptOut = false;
let popupClipSegments = [];
let popupClipMergePref = true;
let audioBoostGain = 100;
let audioBoostVoiceEq = false;
let audioBoostThrottleTimer = null;
let audioBoostLastSentAt = 0;
let audioBoostReqSeq = 0;

function stripUrlHash(raw) {
  if (UI?.stripNonRouteHash) return UI.stripNonRouteHash(raw);
  if (typeof raw !== "string") return "";
  const idx = raw.indexOf("#");
  if (idx < 0) return raw;
  const frag = raw.slice(idx + 1);
  if (frag.startsWith("/") || frag.startsWith("!/")) return raw;
  return raw.slice(0, idx);
}

function supportsIdmPopup() {
  if (hostState.tools && typeof hostState.tools.supports_idm === "boolean") {
    return hostState.tools.supports_idm;
  }
  return UI?.supportsIdmDefault ? UI.supportsIdmDefault() : false;
}

function samePageUrl(a, b) {
  if (!a || !b) return false;
  return stripUrlHash(a) === stripUrlHash(b);
}

let hostState = {
  connected: false,
  tools: null,
  settings: {},
  jobs: [],
  error: null,
};

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function sendMsg(payload) {
  return new Promise((resolve) => {
    chrome.runtime.sendMessage(payload, (resp) => {
      if (chrome.runtime.lastError) {
        resolve({ ok: false, error: chrome.runtime.lastError.message });
        return;
      }
      resolve(resp || { ok: false, error: "No response." });
    });
  });
}

function clearPopupToast() {
  const el = document.getElementById("popupToast");
  if (popupToastTimer) {
    clearTimeout(popupToastTimer);
    popupToastTimer = null;
  }
  pendingDuplicateRetry = null;
  activeSpecialToast = null;
  if (el) {
    el.hidden = true;
    el.replaceChildren();
  }
}

function showToast(text, kind = "ok", durationMs = 6500) {
  const el = document.getElementById("popupToast");
  if (!el) return;
  pendingDuplicateRetry = null;
  activeSpecialToast = null;
  el.textContent = UI?.translateHostMessage ? UI.translateHostMessage(text) : text;
  el.className = `toast ${kind}`;
  el.hidden = false;
  if (popupToastTimer) {
    clearTimeout(popupToastTimer);
    popupToastTimer = null;
  }
  if (kind !== "err") {
    popupToastTimer = setTimeout(() => {
      el.hidden = true;
      popupToastTimer = null;
    }, durationMs);
  }
}

function showDuplicateToast(res, dlPayload, preserveTimer = false) {
  const el = document.getElementById("popupToast");
  if (!el) return;
  if (!preserveTimer && popupToastTimer) {
    clearTimeout(popupToastTimer);
    popupToastTimer = null;
  }
  pendingDuplicateRetry = { ...dlPayload, force_duplicate: true };
  activeSpecialToast = { kind: "duplicate", res, dlPayload };

  const reason = res?.duplicate_reason;
  const existing = res?.existing_job || null;
  const msgText =
    reason === "active"
      ? t("toast.dupActive")
      : t("toast.dupCompleted", { file: existing?.filename || existing?.title || "" });

  const body = document.createElement("div");
  body.className = "toast-body";

  const msgEl = document.createElement("div");
  msgEl.className = "toast-msg";
  msgEl.textContent = msgText;
  body.appendChild(msgEl);

  const actionsEl = document.createElement("div");
  actionsEl.className = "toast-actions";

  if (reason === "completed" && existing?.id) {
    const openBtn = document.createElement("button");
    openBtn.type = "button";
    openBtn.className = "mini";
    openBtn.id = "btnPopupDupOpen";
    openBtn.textContent = t("action.openFile");
    const existingJobId = existing.id;
    openBtn.addEventListener("click", async () => {
      openBtn.disabled = true;
      try {
        const openRes = await sendMsg({ action: "open_file", job_id: existingJobId });
        if (!openRes?.ok) {
          showToast(openRes?.error || t("toast.openFileErr"), "err");
        }
      } finally {
        openBtn.disabled = false;
      }
    });
    actionsEl.appendChild(openBtn);
  }

  const forceBtn = document.createElement("button");
  forceBtn.type = "button";
  forceBtn.className = "mini dl";
  forceBtn.id = "btnPopupDupForce";
  forceBtn.textContent = t("action.downloadAnyway");
  forceBtn.addEventListener("click", async () => {
    const retryPayload = pendingDuplicateRetry;
    clearPopupToast();
    if (!retryPayload) return;
    const retryRes = await sendMsg(retryPayload);
    applyStartedDownloadResult(retryRes, retryPayload);
  });
  actionsEl.appendChild(forceBtn);

  body.appendChild(actionsEl);
  el.replaceChildren(body);
  el.className = "toast warn";
  el.hidden = false;

  if (!preserveTimer) {
    popupToastTimer = setTimeout(() => {
      clearPopupToast();
    }, 9000);
  }
}

function getWhisperStatus(toolInfo) {
  if (!toolInfo || typeof toolInfo !== "object") {
    return { ready: false, backend: "Whisper", installCmd: "" };
  }
  const backend =
    typeof toolInfo.whisper_backend === "string" && toolInfo.whisper_backend.trim()
      ? toolInfo.whisper_backend.trim()
      : typeof toolInfo.whisper === "string" && toolInfo.whisper.trim()
      ? toolInfo.whisper.trim()
      : "";
  const ready = Boolean(toolInfo.whisper || backend);
  const installCmd =
    typeof toolInfo.whisper_install_cmd === "string" ? toolInfo.whisper_install_cmd.trim() : "";
  return { ready, backend: backend || "Whisper", installCmd };
}

async function copyWhisperInstallCmd(cmd) {
  const clean = String(cmd || "").trim();
  if (!clean) return;
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(clean);
      showToast(t("toast.cmdCopied"), "ok");
      return;
    }
  } catch (_) {}
  const prevFocus = document.activeElement;
  let ta = null;
  try {
    ta = document.createElement("textarea");
    ta.value = clean;
    ta.setAttribute("readonly", "");
    ta.style.cssText =
      "position:fixed;left:-9999px;top:-9999px;opacity:0;user-select:text;-webkit-user-select:text;";
    document.body.appendChild(ta);
    try {
      ta.focus({ preventScroll: true });
    } catch (_) {}
    ta.select();
    try {
      ta.setSelectionRange(0, clean.length);
    } catch (_) {}
    const ok = document.execCommand("copy");
    if (ok) {
      showToast(t("toast.cmdCopied"), "ok");
    } else {
      showToast(t("toast.copyFileErr"), "err");
    }
  } catch (__) {
    showToast(t("toast.copyFileErr"), "err");
  } finally {
    if (ta) ta.remove();
    try {
      if (prevFocus && typeof prevFocus.focus === "function") {
        prevFocus.focus({ preventScroll: true });
      }
    } catch (_) {}
  }
}

function showMissingWhisperToast(installCmd, preserveTimer = false) {
  const el = document.getElementById("popupToast");
  if (!el) return;
  if (!preserveTimer && popupToastTimer) {
    clearTimeout(popupToastTimer);
    popupToastTimer = null;
  }
  pendingDuplicateRetry = null;

  const cmd =
    String(installCmd || hostState.tools?.whisper_install_cmd || "pip install faster-whisper").trim() ||
    "pip install faster-whisper";
  activeSpecialToast = { kind: "missing_whisper", installCmd: cmd };
  const body = document.createElement("div");
  body.className = "toast-body";

  const msgEl = document.createElement("div");
  msgEl.className = "toast-msg";
  msgEl.textContent = t("toast.aiSubsMissing", { cmd });
  body.appendChild(msgEl);

  if (cmd) {
    const actionsEl = document.createElement("div");
    actionsEl.className = "toast-actions";

    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "mini";
    copyBtn.id = "btnPopupToastCopyCmd";
    copyBtn.textContent = t("action.copyCmd");
    copyBtn.addEventListener("click", () => {
      copyWhisperInstallCmd(cmd);
    });
    actionsEl.appendChild(copyBtn);
    body.appendChild(actionsEl);
  }

  el.replaceChildren(body);
  el.className = "toast warn";
  el.hidden = false;

  if (!preserveTimer) {
    popupToastTimer = setTimeout(() => {
      clearPopupToast();
    }, 10000);
  }
}

function applyStartedDownloadResult(res, dlPayload) {
  if (res.ok && res.duplicate) {
    showDuplicateToast(res, dlPayload);
    return;
  }
  if (res.ok && res.job) {
    const prev = (hostState.jobs || []).find((j) => j.id === res.job.id);
    if (!prev || Number(res.job.rev || 0) >= Number(prev.rev || 0)) {
      hostState.jobs = [res.job, ...(hostState.jobs || []).filter((j) => j.id !== res.job.id)];
      renderJobs();
    }
    showToast(t("toast.started"), "ok");
    return;
  }
  if (res.ok && Array.isArray(res.jobs)) {
    hostState.jobs = res.jobs;
    renderJobs();
    showToast(t("toast.started"), "ok");
    return;
  }
  showToast(res.error || t("toast.startErr"), "err");
}

function renderStaticIcons() {
  const themeBtn = document.getElementById("btnThemeToggle");
  if (themeBtn) {
    const isDark = UI.getTheme() === "dark";
    themeBtn.innerHTML = UI.renderThemeIcon(UI.getTheme());
    themeBtn.setAttribute("aria-pressed", isDark ? "true" : "false");
    themeBtn.title = t(isDark ? "action.themeLight" : "action.themeDark");
  }
  const langBtn = document.getElementById("btnLangToggle");
  if (langBtn) {
    langBtn.textContent = t("action.langTarget");
    langBtn.title = t("action.langTitle");
  }
  const sidePanelBtn = document.getElementById("btnOpenSidePanel");
  if (sidePanelBtn) {
    sidePanelBtn.innerHTML = UI.icon("sidebar", 16);
    sidePanelBtn.title = t("action.sidePanel");
    sidePanelBtn.setAttribute("aria-label", t("action.sidePanel"));
  }
  const mgrBtn = document.getElementById("btnExpandManager");
  if (mgrBtn) {
    mgrBtn.innerHTML = UI.icon("external", 14);
    mgrBtn.title = t("action.openManager");
  }
  document.getElementById("iconFolderCur").innerHTML = UI.icon("folder", 13);
  document.getElementById("iconDlMain").innerHTML = UI.icon("download", 14);
  document.getElementById("iconProbe").innerHTML = UI.icon("sliders", 13);
  document.getElementById("iconClip").innerHTML = UI.icon("scissors", 13);
  document.getElementById("iconPl").innerHTML = UI.icon("list", 13);
  const thumbIco = document.getElementById("iconThumbPopup");
  if (thumbIco) thumbIco.innerHTML = UI.icon("image", 13);
  const volIco = document.getElementById("iconPopupVolume");
  if (volIco) volIco.innerHTML = UI.icon("volume", 13);
  document.getElementById("iconIdmBtn").innerHTML = UI.icon("bolt", 13);
}

function applyTranslations() {
  document.title = t("app.name");
  document.querySelectorAll("[data-i18n]").forEach((el) => {
    el.textContent = t(el.dataset.i18n);
  });
  document.querySelectorAll("[data-i18n-ph]").forEach((el) => {
    el.placeholder = t(el.dataset.i18nPh);
  });
  document.querySelectorAll("[data-i18n-title]").forEach((el) => {
    el.title = t(el.dataset.i18nTitle);
  });
  document.querySelectorAll("[data-i18n-aria]").forEach((el) => {
    el.setAttribute("aria-label", t(el.dataset.i18nAria));
  });
  const connsSel = document.getElementById("selectAriaConns");
  if (connsSel) {
    for (const opt of connsSel.options) {
      opt.textContent = t("set.connsUnit", { n: opt.value });
    }
  }
  renderPopupClipSegments();
  updateClipChip();
  renderStaticIcons();
}

const MAX_CLIP_TIME_SEC = 360000;

function parseClipTimeToken(raw) {
  const str = String(raw ?? "").trim();
  if (!str) return null;
  if (/^\d+(?:\.\d+)?$/.test(str)) {
    const sec = Number(str);
    return Number.isFinite(sec) && sec >= 0 && sec < MAX_CLIP_TIME_SEC
      ? { seconds: sec, canonical: str }
      : null;
  }
  const parts = str.split(":");
  if (parts.length !== 2 && parts.length !== 3) return null;
  for (const p of parts) {
    if (!p || p !== p.trim()) return null;
  }
  let hrs = 0;
  let mins = 0;
  let secToken = "";
  if (parts.length === 2) {
    if (!/^\d{1,4}$/.test(parts[0]) || !/^\d{1,2}(?:\.\d+)?$/.test(parts[1])) return null;
    mins = Number(parts[0]);
    secToken = parts[1];
  } else {
    if (!/^\d{1,2}$/.test(parts[0]) || !/^\d{1,2}$/.test(parts[1]) || !/^\d{1,2}(?:\.\d+)?$/.test(parts[2])) {
      return null;
    }
    hrs = Number(parts[0]);
    mins = Number(parts[1]);
    secToken = parts[2];
    if (mins >= 60) return null;
  }
  const [secIntStr, secFracStr] = secToken.split(".");
  const secsInt = Number(secIntStr);
  const secs = Number(secToken);
  if (!Number.isFinite(hrs) || !Number.isFinite(mins) || !Number.isFinite(secs)) return null;
  if (secsInt >= 60 || secs >= 60) return null;
  const total = hrs * 3600 + mins * 60 + secs;
  if (!Number.isFinite(total) || total < 0 || total >= MAX_CLIP_TIME_SEC) return null;
  const totalHrs = hrs + Math.floor(mins / 60);
  const normMins = mins % 60;
  const pad2 = (v) => String(v).padStart(2, "0");
  const secCanon = `${pad2(secsInt)}${secFracStr !== undefined ? `.${secFracStr}` : ""}`;
  const canonical = totalHrs > 0
    ? `${totalHrs}:${pad2(normMins)}:${secCanon}`
    : `${normMins}:${secCanon}`;
  return { seconds: total, canonical };
}

function canonicalizeClipTime(raw) {
  const str = String(raw ?? "").trim();
  if (!str) return "";
  return parseClipTimeToken(str)?.canonical ?? null;
}

function parseClipTimeSec(raw) {
  return parseClipTimeToken(raw)?.seconds ?? null;
}

function validateClipPair(rawStart, rawEnd) {
  const endStr = String(rawEnd ?? "").trim();
  if (!endStr) {
    return { ok: false, error: t("toast.clipNeedEnd") };
  }
  const startStr = String(rawStart ?? "").trim() || "0:00";
  const startTok = parseClipTimeToken(startStr);
  const endTok = parseClipTimeToken(endStr);
  if (!startTok || !endTok || !(endTok.seconds > startTok.seconds + 0.05)) {
    return {
      ok: false,
      error: t("clip.badRange"),
    };
  }
  return { ok: true, segment: { start: startTok.canonical, end: endTok.canonical } };
}

function renderPopupClipSegments() {
  const box = document.getElementById("popupClipSegments");
  if (!box) return;
  if (!popupClipSegments.length) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  box.hidden = false;
  const rmTitle = escapeHtml(t("clip.removeSegment"));
  box.innerHTML = popupClipSegments
    .map(
      (seg, idx) => `
        <span class="clip-seg-chip tabular">
          <span class="clip-seg-idx">#${idx + 1}</span>
          <span>${escapeHtml(seg.start)}–${escapeHtml(seg.end)}</span>
          <button type="button" class="clip-seg-rm" data-clip-rm="${idx}" title="${rmTitle}" aria-label="${rmTitle}">×</button>
        </span>
      `
    )
    .join("");
}

function addPopupClipSegment() {
  if (popupClipSegments.length >= 25) {
    showToast(t("toast.clipMax"), "warn");
    return;
  }
  const startEl = document.getElementById("popupClipStart");
  const endEl = document.getElementById("popupClipEnd");
  const check = validateClipPair(startEl?.value || "", endEl?.value || "");
  if (!check.ok) {
    showToast(check.error, "warn");
    return;
  }
  popupClipSegments.push(check.segment);
  if (startEl) startEl.value = "";
  if (endEl) endEl.value = "";
  renderPopupClipSegments();
  updateClipChip();
  startEl?.focus();
}

function updateClipChip() {
  const s = document.getElementById("popupClipStart")?.value.trim() || "";
  const e = document.getElementById("popupClipEnd")?.value.trim() || "";
  const chip = document.getElementById("clipRangeChip");
  const mergeRow = document.getElementById("popupClipMergeRow");
  const effectiveCount = popupClipSegments.length + (s || e ? 1 : 0);
  if (mergeRow) {
    mergeRow.hidden = effectiveCount < 2;
  }
  const chkMerge = document.getElementById("chkPopupMergeClips");
  if (chkMerge) {
    if (document.getElementById("popupPresetSelect")?.value === "clip_gif") {
      chkMerge.checked = true;
      chkMerge.disabled = true;
    } else {
      chkMerge.checked = popupClipMergePref;
      chkMerge.disabled = false;
    }
  }
  if (!chip) return;
  if (effectiveCount >= 2) {
    chip.textContent = t("clip.countChip", { count: effectiveCount });
    chip.hidden = false;
  } else if (popupClipSegments.length === 1) {
    const seg = popupClipSegments[0];
    chip.textContent = `${seg.start || "0:00"}–${seg.end || t("label.clipToEnd")}`;
    chip.hidden = false;
  } else if (s || e) {
    const sDisp = (s && parseClipTimeToken(s)?.canonical) || s || "0:00";
    const eDisp = (e && parseClipTimeToken(e)?.canonical) || e || t("label.clipToEnd");
    chip.textContent = `${sDisp}–${eDisp}`;
    chip.hidden = false;
  } else {
    chip.textContent = "";
    chip.hidden = true;
  }
}

function clampAudioBoostGain(raw) {
  const num = Number(raw);
  if (!Number.isFinite(num)) return 100;
  return Math.min(400, Math.max(100, Math.round(num)));
}

function renderAudioBoostUI(gainPct = audioBoostGain, voiceEq = audioBoostVoiceEq) {
  audioBoostGain = clampAudioBoostGain(gainPct);
  audioBoostVoiceEq = Boolean(voiceEq);
  const valid = /^https?:\/\//i.test(currentTabUrl);
  const isModified = audioBoostGain !== 100 || audioBoostVoiceEq;
  const rangeEl = document.getElementById("popupAudioBoostRange");
  if (rangeEl) {
    rangeEl.value = String(audioBoostGain);
    rangeEl.disabled = !valid;
  }
  const valEl = document.getElementById("popupAudioBoostVal");
  if (valEl) {
    valEl.textContent = `${audioBoostGain}%`;
  }
  const eqBtn = document.getElementById("btnPopupVoiceEq");
  if (eqBtn) {
    eqBtn.setAttribute("aria-pressed", audioBoostVoiceEq ? "true" : "false");
    eqBtn.disabled = !valid;
  }
  const resetBtn = document.getElementById("btnPopupAudioReset");
  if (resetBtn) {
    resetBtn.disabled = !valid || !isModified;
  }
  const barEl = document.getElementById("popupAudioBoostBar");
  if (barEl) {
    barEl.classList.toggle("boost-active", valid && isModified);
  }
}

async function refreshTabAudioBoost() {
  if (!/^https?:\/\//i.test(currentTabUrl) || currentTabId === null) return;
  const seq = ++audioBoostReqSeq;
  const res = await sendMsg({
    action: "run_tab_media_action",
    tab_id: currentTabId,
    sub_action: "get_audio_boost",
  });
  if (seq !== audioBoostReqSeq) return;
  if (res?.ok && !res.corsBlocked) {
    renderAudioBoostUI(
      res.gainPct !== undefined ? res.gainPct : 100,
      Boolean(res.voiceEq)
    );
  } else {
    renderAudioBoostUI(100, false);
  }
}

async function applyTabAudioBoost(subAction, nextGain, nextEq) {
  if (!/^https?:\/\//i.test(currentTabUrl) || currentTabId === null) return;
  const seq = ++audioBoostReqSeq;
  const res = await sendMsg({
    action: "run_tab_media_action",
    tab_id: currentTabId,
    sub_action: subAction,
    gainPct: nextGain,
    voiceEq: nextEq,
  });
  if (seq !== audioBoostReqSeq) return;
  if (!res?.ok) {
    if (audioBoostThrottleTimer) {
      clearTimeout(audioBoostThrottleTimer);
      audioBoostThrottleTimer = null;
    }
    renderAudioBoostUI(100, false);
    const warnText =
      res?.reason === "boost_cors"
        ? t("toast.boostCors")
        : t("clip.noPlayer");
    showToast(warnText, "warn");
    return;
  }
  if (res.corsBlocked && subAction === "set_audio_boost" && (nextGain !== 100 || nextEq)) {
    if (audioBoostThrottleTimer) {
      clearTimeout(audioBoostThrottleTimer);
      audioBoostThrottleTimer = null;
    }
    renderAudioBoostUI(100, false);
    showToast(t("toast.boostCors"), "warn");
    return;
  }
  renderAudioBoostUI(
    res.gainPct !== undefined ? res.gainPct : nextGain,
    res.voiceEq !== undefined ? Boolean(res.voiceEq) : nextEq
  );
}

function renderHeader() {
  const summary = document.getElementById("hostSummary");
  const pill = document.getElementById("btnHealthToggle");
  const label = document.getElementById("healthLabel");
  const pop = document.getElementById("healthPopover");
  const toolInfo = hostState.tools;

  const supportsIdm = supportsIdmPopup();
  const idmRow = document.getElementById("popupIdmRow");
  if (idmRow) idmRow.hidden = !supportsIdm;

  pill.classList.remove("ready", "limited", "offline");
  if (!hostState.connected || !toolInfo) {
    pill.classList.add("offline");
    label.textContent = t("health.offline");
    summary.textContent = t("health.offlineSub");
    pop.innerHTML = `<div class="health-pop-row"><span>${escapeHtml(hostState.error || t("health.offlineSub"))}</span></div>`;
    return;
  }

  const allReady = Boolean(toolInfo.yt_dlp && toolInfo.ffmpeg && toolInfo.aria2c && (!supportsIdm || toolInfo.idm));
  pill.classList.add(allReady ? "ready" : "limited");
  label.textContent = t(allReady ? "health.ready" : "health.limited");
  summary.textContent = allReady
    ? t("health.readySub", { ver: toolInfo.yt_dlp_version || "OK" })
    : t("health.limitedSub");

  const whisper = getWhisperStatus(toolInfo);
  const rows = [
    ["yt-dlp", Boolean(toolInfo.yt_dlp), toolInfo.yt_dlp_version || t("health.notInstalled")],
    ["aria2c", Boolean(toolInfo.aria2c), toolInfo.aria2c_version || t("health.notInstalled")],
    ["ffmpeg", Boolean(toolInfo.ffmpeg), toolInfo.ffmpeg ? t("health.installed") : t("health.notFound")],
    [
      t("health.whisper"),
      whisper.ready,
      whisper.ready
        ? t("health.whisperReady", { backend: whisper.backend })
        : t("health.whisperMissing"),
    ],
    ...(toolInfo.hw_encoder ? [["GPU H.264", true, toolInfo.hw_encoder]] : []),
    ...(toolInfo.deno ? [["deno", true, toolInfo.deno_version || t("health.installed")]] : []),
    ...(supportsIdm ? [["IDM", Boolean(toolInfo.idm), toolInfo.idm_path ? t("health.installed") : t("health.notFound")]] : []),
  ];
  pop.innerHTML = rows
    .map(
      ([name, ok, detail]) => `
        <div class="health-pop-row">
          <b>${escapeHtml(name)}</b>
          <span class="health-tag ${ok ? "ok" : "miss"}">${escapeHtml(detail)}</span>
        </div>
      `
    )
    .join("");
}

function renderInlineActiveJobs() {
  const box = document.getElementById("inlineActiveJobs");
  if (!box) return;
  const jobs = (hostState.jobs || []).filter(
    (j) => j.status === "running" || j.status === "queued" || j.status === "paused"
  );
  if (!jobs.length) {
    box.hidden = true;
    box.innerHTML = "";
    lastInlineStructSig = "";
    return;
  }
  box.hidden = false;
  const visible = jobs.slice(0, 2);
  const structSig = `${UI.getLocale()}|${jobs.length}|${visible
    .map((j) => `${j.id}:${j.status}:${Boolean(j?.is_live)}:${stoppingLiveIds.has(String(j.id))}`)
    .join("|")}`;
  if (structSig === lastInlineStructSig && box.querySelectorAll(".inline-job-row[data-job-id]").length === visible.length) {
    for (const j of visible) {
      const row = box.querySelector(`.inline-job-row[data-job-id="${CSS.escape(String(j.id))}"]`);
      if (!row) continue;
      const pct = Math.max(0, Math.min(100, Number(j.progress || 0))).toFixed(1);
      const isPaused = j.status === "paused";
      const meta = [isPaused ? t("filter.paused") : `${pct}%`, j.speed].filter(Boolean).join(" · ");
      const titleEl = row.querySelector(".inline-job-title");
      const dispTitle = j.filename || j.title || "";
      if (titleEl && titleEl.textContent !== dispTitle) {
        titleEl.textContent = dispTitle;
        titleEl.title = dispTitle;
      }
      const metaEl = row.querySelector("[data-inline-meta]");
      if (metaEl) metaEl.textContent = meta;
      const fillEl = row.querySelector(".bar > div");
      if (fillEl) fillEl.style.width = `${pct}%`;
      const stEl = row.querySelector("[data-inline-status]");
      if (stEl) stEl.textContent = UI.formatJobStatus(j);
    }
    return;
  }
  lastInlineStructSig = structSig;
  const rows = visible.map((j) => {
    const pct = Math.max(0, Math.min(100, Number(j.progress || 0))).toFixed(1);
    const isPaused = j.status === "paused";
    const isRunning = j.status === "running";
    const isLive = Boolean(j?.is_live);
    const meta = [isPaused ? t("filter.paused") : `${pct}%`, j.speed].filter(Boolean).join(" · ");
    const liveStopBtn =
      isRunning && isLive
        ? `<button type="button" class="btn small warn" data-job-act="stop-live" data-id="${escapeHtml(j.id)}" title="${escapeHtml(t("action.stopSaveLiveTitle"))}"${stoppingLiveIds.has(String(j.id)) ? " disabled" : ""}>${escapeHtml(t("action.stopSaveLive"))}</button>`
        : "";
    return `
      <div class="inline-job-row" data-job-id="${escapeHtml(j.id)}">
        <div class="inline-job-top">
          <span class="inline-job-title" title="${escapeHtml(j.filename || j.title)}">${escapeHtml(j.filename || j.title)}</span>
          <span class="tabular" data-inline-meta style="font-size:10.5px;color:var(--text-muted);flex-shrink:0">${escapeHtml(meta)}</span>
        </div>
        <div class="bar"><div style="width:${pct}%"></div></div>
        <div class="job-footer" style="margin-top:5px">
          <span data-inline-status>${escapeHtml(UI.formatJobStatus(j))}</span>
          <div class="job-btns">
            ${liveStopBtn}
            ${isPaused
              ? `<button class="mini dl" data-job-act="resume" data-id="${escapeHtml(j.id)}">${escapeHtml(t("action.resume"))}</button>`
              : `<button class="mini" data-job-act="pause" data-id="${escapeHtml(j.id)}">${escapeHtml(t("action.pause"))}</button>`}
            <button class="mini danger" data-job-act="cancel" data-id="${escapeHtml(j.id)}">${escapeHtml(t("action.cancel"))}</button>
          </div>
        </div>
      </div>
    `;
  });
  box.innerHTML = `
    <div class="inline-jobs-head">
      <span>${escapeHtml(t("label.activeList", { count: jobs.length }))}</span>
      <button class="link-btn" id="btnViewAllJobs" type="button">${escapeHtml(t("action.viewAll"))}</button>
    </div>
    ${rows.join("")}
  `;
}

function renderJobs() {
  const list = document.getElementById("jobsList");
  const badge = document.getElementById("jobsBadge");
  const jobs = hostState.jobs || [];
  for (const sid of Array.from(stoppingLiveIds)) {
    const match = jobs.find((j) => String(j.id) === sid);
    if (!match || match.status !== "running") {
      stoppingLiveIds.delete(sid);
    }
  }
  const nextSig = JSON.stringify({
    locale: UI.getLocale(),
    stopping: Array.from(stoppingLiveIds).sort(),
    aiSub: Array.from(aiSubJobIds).sort(),
    jobs: jobs.map((j) => [j.id, j.rev, j.status, Boolean(j?.is_live), j.progress, j.speed, j.eta, j.total_size, j.filename, j.final_file, j.preset, j.status_code, j.status_args, j.status_text]),
  });
  if (nextSig === lastJobsSig) return;
  lastJobsSig = nextSig;

  renderInlineActiveJobs();
  const activeCount = jobs.filter(
    (j) => j.status === "running" || j.status === "queued" || j.status === "paused"
  ).length;

  if (activeCount > 0) {
    badge.textContent = String(activeCount);
    badge.hidden = false;
  } else {
    badge.hidden = true;
  }

  if (!jobs.length) {
    lastJobsStructSig = "";
    list.innerHTML = `<div class="empty">${escapeHtml(t("label.noJobs"))}</div>`;
    return;
  }

  const structSig = `${UI.getLocale()}|${jobs.map((j) => `${j.id}:${j.status}:${Boolean(j?.is_live)}:${stoppingLiveIds.has(String(j.id))}:${aiSubJobIds.has(String(j.id))}:${j.preset || ""}:${Boolean(j.final_file)}:${Boolean(j.final_file || j.filename)}`).join("|")}`;
  if (structSig === lastJobsStructSig && list.querySelectorAll(".job-card[data-job-id]").length === jobs.length) {
    for (const j of jobs) {
      const card = list.querySelector(`.job-card[data-job-id="${CSS.escape(String(j.id))}"]`);
      if (!card) continue;
      const pct = Math.max(0, Math.min(100, Number(j.progress || 0))).toFixed(1);
      const engLbl = UI?.translateHostMessage ? UI.translateHostMessage(j.engine || "") : j.engine;
      const meta = [engLbl, j.speed, j.eta ? `ETA ${j.eta}` : "", j.total_size].filter(Boolean).join(" · ");
      const dispTitle = j.filename || j.title || "";
      const titleEl = card.querySelector(".job-title");
      if (titleEl && titleEl.textContent !== dispTitle) {
        titleEl.textContent = dispTitle;
        titleEl.title = dispTitle;
      }
      const stEl = card.querySelector("[data-job-status]");
      if (stEl) stEl.textContent = UI.formatJobStatus(j);
      const metaEl = card.querySelector("[data-job-meta]");
      if (metaEl) metaEl.textContent = meta;
      const fillEl = card.querySelector(".bar > div");
      if (fillEl) fillEl.style.width = `${pct}%`;
      const pctEl = card.querySelector("[data-job-pct]");
      if (pctEl) pctEl.textContent = `${pct}%`;
    }
    return;
  }
  lastJobsStructSig = structSig;

  const listScroll = list ? list.scrollTop : 0;
  const pageScroll = document.scrollingElement ? document.scrollingElement.scrollTop : 0;

  list.innerHTML = jobs
    .map((j) => {
      const pct = Math.max(0, Math.min(100, Number(j.progress || 0))).toFixed(1);
      const isRun = j.status === "running" || j.status === "queued";
      const isRunning = j.status === "running";
      const isLive = Boolean(j?.is_live);
      const isPaused = j.status === "paused";
      const isDone = j.status === "completed";
      const isErr = j.status === "failed" || j.status === "cancelled";
      const engLbl = UI?.translateHostMessage ? UI.translateHostMessage(j.engine || "") : j.engine;
      const meta = [engLbl, j.speed, j.eta ? `ETA ${j.eta}` : "", j.total_size].filter(Boolean).join(" · ");

      const btns = [];
      if (isRun) {
        if (isRunning && isLive) {
          btns.push(
            `<button type="button" class="btn small warn" data-job-act="stop-live" data-id="${escapeHtml(j.id)}" title="${escapeHtml(t("action.stopSaveLiveTitle"))}"${stoppingLiveIds.has(String(j.id)) ? " disabled" : ""}>${escapeHtml(t("action.stopSaveLive"))}</button>`
          );
        }
        btns.push(`<button class="btn small" data-job-act="pause" data-id="${escapeHtml(j.id)}">${escapeHtml(t("action.pause"))}</button>`);
        btns.push(`<button class="btn small danger-outline" data-job-act="cancel" data-id="${escapeHtml(j.id)}">${escapeHtml(t("action.cancel"))}</button>`);
      } else if (isPaused) {
        btns.push(`<button class="btn small primary" data-job-act="resume" data-id="${escapeHtml(j.id)}">${escapeHtml(t("action.resume"))}</button>`);
        btns.push(`<button class="btn small danger-outline" data-job-act="cancel" data-id="${escapeHtml(j.id)}">${escapeHtml(t("action.cancel"))}</button>`);
        btns.push(`<button class="btn small ghost" data-job-act="remove" data-id="${escapeHtml(j.id)}">${escapeHtml(t("action.remove"))}</button>`);
      } else if (isDone) {
        btns.push(`<button class="btn small primary" data-job-act="open-file" data-id="${escapeHtml(j.id)}" title="${escapeHtml(t("action.openFileTitle"))}">${escapeHtml(t("action.openFile"))}</button>`);
        if (j.final_file || j.filename) {
          const copyDis = copyingJobIds.has(String(j.id)) ? " disabled" : "";
          btns.push(`<button class="btn small" data-job-act="copy-file" data-id="${escapeHtml(j.id)}" title="${escapeHtml(t("action.copyFileTitle"))}"${copyDis}>${escapeHtml(t("action.copyFile"))}</button>`);
        }
        if (
          j.status === "completed" &&
          j.final_file &&
          j.preset !== "clip_gif" &&
          j.preset !== "ai_subtitles" &&
          !/\.srt$/i.test(String(j.filename || j.final_file || ""))
        ) {
          const aiDis = aiSubJobIds.has(String(j.id)) || aiSubJobIds.has(j.id) ? " disabled" : "";
          btns.push(
            `<button type="button" class="btn small" data-action="ai_sub" data-id="${escapeHtml(j.id)}" title="${escapeHtml(t("action.aiSubsTitle"))}"${aiDis}><span class="btn-ico">${UI.icon("subtitles", 12)}</span><span>${escapeHtml(t("action.aiSubs"))}</span></button>`
          );
        }
        btns.push(`<button class="btn small" data-job-act="open" data-id="${escapeHtml(j.id)}">${escapeHtml(t("action.openFolder"))}</button>`);
        btns.push(`<button class="btn small ghost" data-job-act="remove" data-id="${escapeHtml(j.id)}">${escapeHtml(t("action.remove"))}</button>`);
      } else if (isErr) {
        btns.push(`<button class="btn small primary" data-job-act="retry" data-id="${escapeHtml(j.id)}">${escapeHtml(t("action.retry"))}</button>`);
        btns.push(`<button class="btn small ghost" data-job-act="remove" data-id="${escapeHtml(j.id)}">${escapeHtml(t("action.remove"))}</button>`);
      }

      return `
        <div class="job-card ${isDone ? "done" : isPaused ? "paused" : isErr ? "err" : ""}" data-job-id="${escapeHtml(j.id)}">
          <div class="job-title" title="${escapeHtml(j.filename || j.title)}">${escapeHtml(j.filename || j.title)}</div>
          <div class="job-meta-row">
            <span data-job-status>${escapeHtml(UI.formatJobStatus(j))}</span>
            <span class="tabular" data-job-meta>${escapeHtml(meta)}</span>
          </div>
          <div class="bar"><div style="width:${pct}%"></div></div>
          <div class="job-footer">
            <span class="tabular" data-job-pct>${pct}%</span>
            <div class="job-btns">${btns.join("")}</div>
          </div>
        </div>
      `;
    })
    .join("");
  if (list && listScroll) list.scrollTop = listScroll;
  if (document.scrollingElement && pageScroll) document.scrollingElement.scrollTop = pageScroll;
}

function renderSettingsMeta() {
  const s = hostState.settings || {};
  const dlDir = s.download_dir || "";
  const recent = Array.isArray(s.recent_dirs) ? s.recent_dirs : [];

  const curDirEl = document.getElementById("currentDownloadDir");
  if (curDirEl) {
    curDirEl.textContent = dlDir || t("label.defaultDownloads");
    curDirEl.title = dlDir || "";
  }

  const sel = document.getElementById("selectRecentDir");
  if (sel) {
    if (recent.length > 1) {
      sel.hidden = false;
      sel.innerHTML = recent
        .map((d) => {
          const name = d.split(/[\\/]/).filter(Boolean).pop() || d;
          const selected = d === dlDir ? "selected" : "";
          return `<option value="${escapeHtml(d)}" title="${escapeHtml(d)}" ${selected}>${escapeHtml(name)}</option>`;
        })
        .join("");
    } else {
      sel.hidden = true;
      sel.innerHTML = "";
    }
  }

  const chipsBox = document.getElementById("recentDirsBox");
  if (chipsBox) {
    chipsBox.innerHTML = recent
      .map((d) => {
        const cls = d === dlDir ? "dir-chip active" : "dir-chip";
        return `<button type="button" class="${cls}" data-recent-dir="${escapeHtml(d)}" title="${escapeHtml(d)}">${escapeHtml(d)}</button>`;
      })
      .join("");
  }

  const toolInfo = hostState.tools;
  const vbox = document.getElementById("versionBox");
  const supportsIdm = supportsIdmPopup();
  if (vbox) {
    if (toolInfo) {
      const makeVersionRow = (label, valueText, extraEl = null) => {
        const row = document.createElement("div");
        if (extraEl) row.className = "version-row";
        const info = document.createElement("span");
        const b = document.createElement("b");
        b.textContent = `${label}:`;
        info.appendChild(b);
        info.appendChild(document.createTextNode(` ${valueText}`));
        row.appendChild(info);
        if (extraEl) row.appendChild(extraEl);
        return row;
      };

      const frag = document.createDocumentFragment();
      frag.appendChild(makeVersionRow("yt-dlp", toolInfo.yt_dlp_version || t("health.notInstalled")));
      frag.appendChild(makeVersionRow("aria2c", toolInfo.aria2c_version || t("health.notInstalled")));
      frag.appendChild(makeVersionRow("ffmpeg", toolInfo.ffmpeg ? t("health.installed") : t("health.notFound")));
      if (toolInfo.hw_encoder) {
        frag.appendChild(makeVersionRow("GPU H.264", toolInfo.hw_encoder));
      }
      if (toolInfo.deno) {
        frag.appendChild(makeVersionRow("deno", toolInfo.deno_version || t("health.installed")));
      }
      const whisper = getWhisperStatus(toolInfo);
      let whisperBtn = null;
      if (!whisper.ready && whisper.installCmd) {
        whisperBtn = document.createElement("button");
        whisperBtn.type = "button";
        whisperBtn.className = "mini whisper-copy-btn";
        whisperBtn.id = "btnPopupVerCopyCmd";
        whisperBtn.title = whisper.installCmd;
        whisperBtn.textContent = t("action.copyCmd");
        whisperBtn.addEventListener("click", () => {
          copyWhisperInstallCmd(whisper.installCmd);
        });
      }
      frag.appendChild(
        makeVersionRow(
          t("health.whisper"),
          whisper.ready
            ? t("health.whisperReady", { backend: whisper.backend })
            : t("health.whisperMissing"),
          whisperBtn
        )
      );
      if (supportsIdm) {
        frag.appendChild(makeVersionRow("IDMan.exe", toolInfo.idm_path || t("health.notFound")));
      }
      vbox.replaceChildren(frag);
    } else {
      vbox.textContent = hostState.error || t("health.offlineSub");
    }
  }
}

function renderSettings() {
  const s = hostState.settings || {};
  const dlDir = s.download_dir || "";

  if (!presetDirty) {
    const pSel = document.getElementById("popupPresetSelect");
    if (pSel && s.default_preset) {
      pSel.value = s.default_preset;
      updateClipChip();
    }
  }

  document.getElementById("inputDownloadDir").value = dlDir;
  document.getElementById("inputVideoDir").value = s.video_dir || "";
  document.getElementById("inputAudioDir").value = s.audio_dir || "";
  document.getElementById("chkCategoryDirs").checked = Boolean(s.use_category_dirs);
  document.getElementById("categoryDirsBox").hidden = !s.use_category_dirs;
  document.getElementById("selectConflictPolicy").value = s.conflict_policy || "rename";
  document.getElementById("selectSponsorBlock").value = s.sponsorblock_mode || "off";
  document.getElementById("inputMaxConcurrent").value = s.max_concurrent ?? 2;
  document.getElementById("inputRateLimit").value = s.rate_limit || "";
  document.getElementById("selectAriaConns").value = String(s.aria2c_connections ?? 16);
  document.getElementById("selectDefaultPreset").value = s.default_preset || "best_mp4";
  document.getElementById("selectFilenameTemplate").value = s.filename_template || "title_id";
  document.getElementById("chkAria2").checked = s.use_aria2c !== false;
  document.getElementById("chkEmbedThumb").checked = s.embed_thumbnail !== false;
  document.getElementById("chkBrowserCookies").checked = Boolean(s.use_browser_cookies);
  document.getElementById("chkYtBtn").checked = s.show_yt_button !== false;
  document.getElementById("chkMediaBtn").checked = s.show_media_button !== false;
  document.getElementById("chkQuietYt").checked = s.quiet_yt_button !== false;
  document.getElementById("chkSubs").checked = Boolean(s.embed_subs);
  document.getElementById("chkSaveSubsFile").checked = Boolean(s.save_subs_file);
  const chkAutoAiSubs = document.getElementById("chkAutoAiSubs");
  if (chkAutoAiSubs) chkAutoAiSubs.checked = Boolean(s.auto_ai_subs);
  const selWhisperModel = document.getElementById("selectWhisperModel");
  if (selWhisperModel) {
    selWhisperModel.value = VALID_WHISPER_MODELS.has(s.whisper_model) ? s.whisper_model : "small";
  }
  const selWhisperLang = document.getElementById("selectWhisperLang");
  if (selWhisperLang) {
    selWhisperLang.value = VALID_WHISPER_LANGS.has(s.whisper_lang) ? s.whisper_lang : "auto";
  }
  document.getElementById("chkForceCfr").checked = Boolean(s.force_cfr);
  document.getElementById("chkNotify").checked = s.notify_on_complete !== false;
  document.getElementById("chkDuplicateGuard").checked = s.duplicate_guard !== false;
  document.getElementById("chkSmartRouting").checked = Boolean(s.smart_folder_routing);
  document.getElementById("chkLoudnorm").checked = Boolean(s.loudnorm_lufs);
  document.getElementById("chkTrimSilence").checked = Boolean(s.trim_silence);

  renderSettingsMeta();
}

async function selectDownloadDirQuick(dirPath) {
  const res = await sendMsg({ action: "update_settings", settings: { download_dir: dirPath } });
  if (res.ok && res.settings) {
    hostState.settings = res.settings;
    if (settingsDirty) {
      const inp = document.getElementById("inputDownloadDir");
      if (inp) inp.value = res.settings.download_dir || "";
      renderSettingsMeta();
    } else {
      renderSettings();
    }
    showToast(t("toast.dirSaved", { dir: res.settings.download_dir }), "ok");
  } else {
    showToast(res.error || t("toast.settingsErr"), "err");
  }
}

async function handleBrowseFolder(triggerBtn, targetKey = "download_dir") {
  if (triggerBtn) triggerBtn.disabled = true;
  showToast(t("toast.browseOpening"), "ok");
  try {
    const res = await sendMsg({
      action: "browse_folder",
      target: targetKey,
      initial_dir: hostState.settings?.[targetKey] || hostState.settings?.download_dir || "",
      notify: true,
    });
    if (res.ok) {
      if (res.settings) {
        hostState.settings = res.settings;
        if (settingsDirty) {
          const inpId =
            targetKey === "video_dir"
              ? "inputVideoDir"
              : targetKey === "audio_dir"
              ? "inputAudioDir"
              : "inputDownloadDir";
          const inp = document.getElementById(inpId);
          if (inp && res.settings[targetKey] !== undefined) inp.value = res.settings[targetKey] || "";
          renderSettingsMeta();
        } else {
          renderSettings();
        }
      }
      showToast(
        res.selected ? t("toast.dirSaved", { dir: res.download_dir }) : t("toast.dirUnchanged"),
        "ok"
      );
    } else {
      showToast(res.error || t("toast.browseErr"), "err");
    }
  } finally {
    if (triggerBtn) triggerBtn.disabled = false;
  }
}

function switchTab(name) {
  document.querySelectorAll(".tab").forEach((b) => {
    const active = b.dataset.tab === name;
    b.classList.toggle("active", active);
    b.setAttribute("aria-selected", active ? "true" : "false");
  });
  document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${name}`));
}

function formatTimeSec(sec) {
  const n = Math.max(0, Math.floor(Number(sec || 0)));
  const h = Math.floor(n / 3600);
  const m = Math.floor((n % 3600) / 60);
  const s = n % 60;
  const pad = (v) => String(v).padStart(2, "0");
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}

function formatExactSec(sec) {
  const n = Math.max(0, Number(sec || 0));
  return String(Math.round(n * 100) / 100);
}

function getPopupDownloadSpeed() {
  if (speedOptOut) return undefined;
  const chk = document.getElementById("chkPopupApplySpeed");
  if (chk && !chk.checked) return undefined;
  const val = speedManualOverride !== undefined ? speedManualOverride : UI.clampDownloadSpeed(tabSpeed);
  const clamped = UI.clampDownloadSpeed(val);
  return clamped === null ? undefined : clamped;
}

function renderPopupSpeedBar() {
  const bar = document.getElementById("popupSpeedBar");
  const chk = document.getElementById("chkPopupApplySpeed");
  const lbl = document.getElementById("lblPopupApplySpeed");
  const sel = document.getElementById("popupDownloadSpeed");
  const clipOpen = !document.getElementById("clipPopupBox")?.hidden;
  const clampedTab = UI.clampDownloadSpeed(tabSpeed);
  const effective = speedManualOverride !== undefined ? speedManualOverride : clampedTab;
  const showBar = clampedTab !== null || speedManualOverride !== undefined || clipOpen;
  if (bar) bar.hidden = !showBar;
  if (lbl) {
    lbl.textContent = effective
      ? t("speed.applyDownloadShort", { speed: UI.formatSpeedLabel(effective) })
      : t("speed.downloadSpeed");
  }
  if (sel) {
    const strVal = effective ? String(effective) : "1";
    const matchOpt = Array.from(sel.options).find((o) => Math.abs(Number(o.value) - Number(strVal)) < 0.01);
    if (matchOpt) {
      sel.value = matchOpt.value;
    } else if (effective) {
      const customOpt = sel.querySelector("option[data-custom-spd]") || document.createElement("option");
      customOpt.dataset.customSpd = "1";
      customOpt.value = String(effective);
      customOpt.textContent = `${UI.formatSpeedLabel(effective)}x`;
      sel.appendChild(customOpt);
      sel.value = customOpt.value;
    }
  }
  if (chk) {
    if (effective === null) chk.checked = false;
    else chk.checked = !speedOptOut;
  }
}

function getCurrentTabHost() {
  if (!/^https?:\/\//i.test(currentTabUrl)) return "";
  try {
    return new URL(currentTabUrl).hostname.trim().toLowerCase();
  } catch (_) {
    return "";
  }
}

function hostMatchesList(host, list) {
  if (!host || !Array.isArray(list)) return false;
  return list.some((entry) => {
    const clean = String(entry || "").trim().toLowerCase().replace(/^\*?\./, "");
    return clean && (host === clean || host.endsWith(`.${clean}`));
  });
}

function renderSpeedPrefsForm() {
  const sp = UI.getSpeedPrefs();
  document.getElementById("chkSpeedEnabled").checked = sp.enabled !== false;
  document.getElementById("chkSpeedBadge").checked = Boolean(sp.showBadge);
  document.getElementById("chkSpeedHotkeys").checked = sp.hotkeysEnabled !== false;
  document.getElementById("chkSpeedRemember").checked = Boolean(sp.remember);
  document.getElementById("chkHoldSpeed").checked = sp.holdSpeedEnabled !== false;
  const lblHold = document.getElementById("lblHoldSpeedTitle");
  if (lblHold) {
    lblHold.textContent = t("speed.hold", {
      key: String(sp.holdKey || "h").toUpperCase(),
      rate: UI.formatSpeedLabel(sp.holdRate || 2),
    });
  }
  const legendEl = document.getElementById("popupHotkeyLegend");
  if (legendEl && UI.formatHotkeyLegend) {
    legendEl.textContent = UI.formatHotkeyLegend(sp);
  }
  document.getElementById("selectSpeedStep").value = String(sp.step || 0.1);
  document.getElementById("selectSpeedPreferred").value = String(sp.preferred || 1.5);
  document.getElementById("selectHoldRate").value = String(sp.holdRate || 2);

  const siteRow = document.getElementById("siteControlRow");
  const tabHost = getCurrentTabHost();
  if (siteRow) {
    siteRow.hidden = !tabHost;
    if (tabHost) {
      const hostEl = document.getElementById("siteControlHost");
      if (hostEl) hostEl.textContent = tabHost;
      const chkSiteSpeed = document.getElementById("chkSiteSpeed");
      if (chkSiteSpeed) chkSiteSpeed.checked = !hostMatchesList(tabHost, sp.excludedHosts);
      chrome.storage.local.get(["hiddenMediaHosts"], (res) => {
        const chkWidget = document.getElementById("chkSiteWidget");
        if (chkWidget) chkWidget.checked = !hostMatchesList(tabHost, res?.hiddenMediaHosts || []);
      });
    }
  }
}

async function handleDownload(preset, formatId = null, mergeAudio = true, extra = {}) {
  if (!/^https?:\/\//i.test(currentTabUrl)) {
    showToast(t("toast.invalidUrl"), "err");
    return;
  }
  const clipStart = document.getElementById("popupClipStart")?.value.trim() || "";
  const clipEnd = document.getElementById("popupClipEnd")?.value.trim() || "";
  let sectionStart = extra.split_chapters ? "" : (extra.section_start ?? "");
  let sectionEnd = extra.split_chapters ? "" : (extra.section_end ?? "");
  let multiSections = undefined;
  let mergeClips = undefined;

  if (!extra.split_chapters && extra.section_start == null && extra.section_end == null) {
    if (popupClipSegments.length > 0) {
      const effectiveSections = popupClipSegments.map((c) => ({
        start: canonicalizeClipTime(c.start) ?? c.start,
        end: canonicalizeClipTime(c.end) ?? c.end,
      }));
      if (clipStart || clipEnd) {
        if (effectiveSections.length >= 25) {
          showToast(t("toast.clipMax"), "warn");
          return;
        }
        if (clipEnd) {
          const check = validateClipPair(clipStart, clipEnd);
          if (!check.ok) {
            showToast(check.error, "warn");
            return;
          }
          effectiveSections.push(check.segment);
        } else {
          const startTok = parseClipTimeToken(clipStart);
          if (!startTok) {
            showToast(t("clip.badRange"), "warn");
            return;
          }
          effectiveSections.push({ start: startTok.canonical, end: "" });
        }
      }
      if (effectiveSections.length > 1) {
        multiSections = effectiveSections;
        mergeClips = preset === "clip_gif" ? true : Boolean(document.getElementById("chkPopupMergeClips")?.checked);
        sectionStart = "";
        sectionEnd = "";
      } else if (effectiveSections.length === 1) {
        sectionStart = effectiveSections[0].start;
        sectionEnd = effectiveSections[0].end;
      }
    } else if (clipStart || clipEnd) {
      if (clipEnd) {
        const sTok = clipStart ? parseClipTimeToken(clipStart) : { seconds: 0, canonical: "" };
        const eTok = parseClipTimeToken(clipEnd);
        if (!sTok || !eTok || !(eTok.seconds > sTok.seconds + 0.05)) {
          showToast(t("clip.badRange"), "warn");
          return;
        }
        sectionStart = sTok.canonical;
        sectionEnd = eTok.canonical;
      } else {
        const sTok = parseClipTimeToken(clipStart);
        if (!sTok) {
          showToast(t("clip.badRange"), "warn");
          return;
        }
        sectionStart = sTok.canonical;
        sectionEnd = "";
      }
    }
  }

  showToast(t("toast.starting"), "ok");
  const dlPayload = {
    action: "start_download",
    url: extra.url || currentTabUrl,
    title: extra.title || currentTabTitle,
    preset,
    format_id: formatId,
    merge_audio: mergeAudio,
    section_start: sectionStart,
    section_end: sectionEnd,
    split_chapters: Boolean(extra.split_chapters),
    playback_speed: getPopupDownloadSpeed(),
    use_title_filename: Boolean(extra.use_title_filename),
    tab_id: currentTabId,
    page_url: currentTabUrl,
    referer: extra.referer || undefined,
  };
  if (multiSections && multiSections.length > 1) {
    dlPayload.sections = multiSections;
    dlPayload.merge_clips = mergeClips;
  }
  const res = await sendMsg(dlPayload);
  applyStartedDownloadResult(res, dlPayload);
}

function setIdmButtonsDisabled(disabled) {
  document.querySelectorAll("#btnPopupSendIdm, [data-p-act='idm']").forEach((el) => {
    if (el.dataset.idmCompat === "false") {
      el.disabled = true;
    } else {
      el.disabled = disabled;
    }
  });
}

async function handleIdm(mode, formatId = null, targetUrlOverride = null, refererOverride = null) {
  if (idmBusy) return;
  const targetUrl = targetUrlOverride || currentTabUrl;
  if (!/^https?:\/\//i.test(targetUrl)) {
    showToast(t("toast.invalidUrl"), "err");
    return;
  }
  idmBusy = true;
  setIdmButtonsDisabled(true);
  showToast(t("toast.idmLoading"), "ok");
  try {
    const res = await sendMsg({
      action: "send_to_idm",
      url: targetUrl,
      title: currentTabTitle,
      mode,
      format_id: formatId,
      tab_id: currentTabId,
      page_url: currentTabUrl,
      referer: refererOverride || (targetUrl !== currentTabUrl ? currentTabUrl : undefined),
    });
    if (res.ok && res.data) {
      const d = res.data;
      const sizeStr = d.size_text ? ` (${d.size_text})` : "";
      if (d.warning) {
        showToast(t("toast.idmWarn", { file: `${d.filename}${sizeStr}`, warning: UI?.translateHostMessage ? UI.translateHostMessage(d.warning) : d.warning }), "warn");
      } else {
        showToast(t("toast.idmSent", { file: `${d.filename}${sizeStr}` }), "ok");
      }
    } else {
      showToast(res.error || t("toast.idmErr"), "err");
    }
  } finally {
    idmBusy = false;
    setIdmButtonsDisabled(false);
  }
}

async function handleSaveThumbPopup() {
  if (thumbBusy) return;
  if (!/^https?:\/\//i.test(currentTabUrl)) {
    showToast(t("toast.invalidUrl"), "err");
    return;
  }
  const btn = document.getElementById("btnSaveThumbPopup");
  thumbBusy = true;
  if (btn) btn.disabled = true;
  showToast(t("toast.thumbLoading"), "ok");
  try {
    const res = await sendMsg({
      action: "save_thumbnail",
      url: currentTabUrl,
      title: currentTabTitle,
      tab_id: currentTabId,
      page_url: currentTabUrl,
      referer: currentTabUrl,
    });
    if (res.ok) {
      showToast(t("toast.thumbSaved", { file: res.filename || "PNG" }), "ok");
    } else {
      showToast(res.error || t("toast.thumbErr"), "err");
    }
  } finally {
    thumbBusy = false;
    if (btn) btn.disabled = !/^https?:\/\//i.test(currentTabUrl);
  }
}

function renderProbeData(d) {
  const box = document.getElementById("probeResults");
  if (!box || !d) return;
  const supportsIdm = supportsIdmPopup();
  const resolvedUrl = d.resolved_url || currentTabUrl;
  const resolvedReferer = d.resolved_referer || currentTabUrl;
  const vHtml = (d.video_formats || [])
    .map((f) => {
      const badge =
        f.has_audio === true
          ? `<span class="badge ok">${escapeHtml(t("label.hasAudio"))}</span>`
          : f.has_audio === false
          ? `<span class="badge warn">${escapeHtml(t("label.videoOnly"))}</span>`
          : `<span class="badge ok">${escapeHtml(String(f.ext || "MEDIA").toUpperCase())}</span>`;
      const sz = f.size_text ? ` · ${escapeHtml(f.size_text)}` : "";
      const idmAllowed = f.idm_compatible !== false;
      const idmDisabled = idmBusy || !idmAllowed ? "disabled" : "";
      const targetUrl = f.target_url || resolvedUrl;
      const targetRef = f.referer || resolvedReferer;
      const isDirect = f.is_direct_detected ? "1" : "0";
      return `
        <div class="fmt-row">
          <div class="fmt-info">
            <span class="fmt-lbl" title="${escapeHtml(f.label)}">${escapeHtml(f.label)} <small>${escapeHtml(String(f.ext || "").toUpperCase())}${sz}</small></span>
            ${badge}
          </div>
          <div class="fmt-actions">
            <button class="mini dl" data-p-act="dl" data-fmt="${escapeHtml(f.format_id)}" data-url="${escapeHtml(targetUrl)}" data-referer="${escapeHtml(targetRef)}" data-direct="${isDirect}" data-audio="${f.is_audio ? "1" : "0"}" data-title="${escapeHtml(f.label || "")}">${escapeHtml(t("action.download"))}</button>
            ${supportsIdm ? `<button class="mini idm" data-p-act="idm" data-fmt="${escapeHtml(f.format_id)}" data-url="${escapeHtml(targetUrl)}" data-referer="${escapeHtml(targetRef)}" data-direct="${isDirect}" data-idm-compat="${idmAllowed}" ${idmDisabled}>IDM</button>` : ""}
          </div>
        </div>
      `;
    })
    .join("");

  const aHtml = (d.audio_formats || [])
    .map((f) => {
      const sz = f.size_text ? ` · ${escapeHtml(f.size_text)}` : "";
      const idmAllowed = f.idm_compatible !== false;
      const idmDisabled = idmBusy || !idmAllowed ? "disabled" : "";
      const targetUrl = f.target_url || resolvedUrl;
      const targetRef = f.referer || resolvedReferer;
      const isDirect = f.is_direct_detected ? "1" : "0";
      return `
        <div class="fmt-row">
          <div class="fmt-info">
            <span class="fmt-lbl" title="${escapeHtml(f.label)}">${escapeHtml(f.label)} <small>${isDirect === "1" ? escapeHtml(String(f.ext || "").toUpperCase()) : ""}${sz}</small></span>
            <span class="badge audio">${escapeHtml(t("label.audioBadge"))}</span>
          </div>
          <div class="fmt-actions">
            <button class="mini dl" data-p-act="dl-raw" data-fmt="${escapeHtml(f.format_id)}" data-url="${escapeHtml(targetUrl)}" data-referer="${escapeHtml(targetRef)}" data-direct="${isDirect}" data-audio="1" data-title="${escapeHtml(f.label || "")}">${escapeHtml(t("action.download"))}</button>
            ${supportsIdm ? `<button class="mini idm" data-p-act="idm" data-fmt="${escapeHtml(f.format_id)}" data-url="${escapeHtml(targetUrl)}" data-referer="${escapeHtml(targetRef)}" data-direct="${isDirect}" data-idm-compat="${idmAllowed}" ${idmDisabled}>IDM</button>` : ""}
          </div>
        </div>
      `;
    })
    .join("");

  const cHtml = (d.chapters || []).length
    ? `<div class="probe-subhead"><span>${escapeHtml(t("label.chapters", { count: d.chapters.length }))}</span><button class="btn small" data-p-act="split-chap">${escapeHtml(t("action.splitChapters"))}</button></div>` +
      d.chapters
        .map((ch) => {
          const st = formatTimeSec(ch.start_time);
          const et = formatTimeSec(ch.end_time);
          const stRaw = formatExactSec(ch.start_time);
          const etRaw = formatExactSec(ch.end_time);
          return `
            <div class="fmt-row">
              <div class="fmt-info">
                <span class="fmt-lbl tabular">${escapeHtml(ch.index)}. ${escapeHtml(ch.title)} <small>${st}–${et}</small></span>
              </div>
              <div class="fmt-actions">
                <button class="mini dl" data-p-act="dl-chap" data-start="${stRaw}" data-end="${etRaw}" data-title="${escapeHtml(`${d.title} - ${ch.title}`)}">${escapeHtml(t("action.download"))}</button>
              </div>
            </div>
          `;
        })
        .join("")
    : "";

  box.innerHTML = vHtml + aHtml + cHtml || `<div class="empty">${escapeHtml(t("label.noFormats"))}</div>`;
}

async function handleProbe() {
  if (!/^https?:\/\//i.test(currentTabUrl)) {
    showToast(t("toast.invalidUrl"), "err");
    return;
  }
  const reqId = ++probeSeq;
  lastPlaylistData = null;
  lastProbeData = null;
  const box = document.getElementById("probeResults");
  box.hidden = false;
  box.innerHTML = `<div class="empty">${escapeHtml(t("label.probingFormats"))}</div>`;

  const res = await sendMsg({ action: "probe_formats", url: currentTabUrl, tab_id: currentTabId, referer: currentTabUrl });
  if (reqId !== probeSeq) return;
  if (!res.ok || !res.data) {
    const errTxt = res.error ? (UI?.translateHostMessage ? UI.translateHostMessage(res.error) : res.error) : t("label.noFormats");
    box.innerHTML = `<div class="toast err">${escapeHtml(errTxt)}</div>`;
    return;
  }
  lastPlaylistData = null;
  lastProbeData = res.data;
  renderProbeData(lastProbeData);
}

function updatePopupPlaylistCount() {
  const allChks = Array.from(document.querySelectorAll("#probeResults .pl-mini-chk"));
  const checkedCount = allChks.filter((c) => c.checked).length;
  const dlBtn = document.querySelector('#probeResults button[data-p-act="pl-dl"]');
  if (dlBtn) {
    dlBtn.textContent = t("action.downloadSelectedCount", { count: checkedCount, total: allChks.length });
    dlBtn.disabled = batchBusy || checkedCount === 0;
  }
}

function renderPlaylistData(data, stateSnap = null) {
  const box = document.getElementById("probeResults");
  if (!box || !data?.entries?.length) return;
  lastPlClickIdx = null;
  const totalCount = data.entries.length;
  const sliced = data.entries.slice(0, 200);
  const allAudio = sliced.length > 0 && sliced.every((it) => Boolean(it.is_audio));
  const basePreset =
    document.getElementById("popupPresetSelect")?.value ||
    hostState.settings?.default_preset ||
    "best_mp4";
  const cleanBase = basePreset === "clip_gif" ? "best_mp4" : basePreset;
  const defPreset =
    stateSnap?.preset ||
    (allAudio && !cleanBase.startsWith("audio") ? "audio_mp3" : cleanBase);
  const uncheckedSet = stateSnap?.uncheckedIdx || null;
  const filterVal = stateSnap?.filterQuery || "";
  const fq = filterVal.trim().toLowerCase();
  const rows = sliced
    .map((it, idx) => {
      const checkedAttr = uncheckedSet && uncheckedSet.has(idx) ? "" : "checked";
      const hiddenAttr = fq && !`#${idx + 1} ${it.title || ""}`.toLowerCase().includes(fq) ? "hidden" : "";
      return `
      <label class="pl-mini-row" ${hiddenAttr}>
        <input type="checkbox" class="pl-mini-chk" ${checkedAttr} data-idx="${idx}" data-url="${escapeHtml(it.url)}" data-title="${escapeHtml(it.title)}" />
        <span class="tabular">#${idx + 1}</span>
        <span class="pl-mini-title" title="${escapeHtml(`${it.title}\n${it.url}`)}">${escapeHtml(it.title)}</span>
      </label>
    `;
    })
    .join("");
  const selectedCount = sliced.reduce((acc, _, idx) => acc + (uncheckedSet && uncheckedSet.has(idx) ? 0 : 1), 0);
  const plTitle = stateSnap?.mergeTitle !== undefined ? stateSnap.mergeTitle : (data.title || currentTabTitle || "Playlist").trim();
  const mergeChecked = Boolean(stateSnap?.merge);
  const deleteChecked = stateSnap?.deleteSrc !== undefined ? Boolean(stateSnap.deleteSrc) : true;
  const numberChecked = stateSnap?.numberPlaylist !== undefined ? Boolean(stateSnap.numberPlaylist) : true;
  const presetOpts = [
    ["best_mp4", t("preset.best_mp4")],
    ["1080p", t("preset.1080p")],
    ["720p", t("preset.720p")],
    ["audio_mp3", t("preset.audio_mp3")],
    ["audio_m4a", t("preset.audio_m4a")],
    ["audio_wav", t("preset.audio_wav")],
  ]
    .map(([v, l]) => `<option value="${v}"${v === defPreset ? " selected" : ""}>${escapeHtml(l)}</option>`)
    .join("");
  const filterHtml =
    sliced.length >= 6
      ? `<input type="search" id="popupPlFilter" class="pl-filter-input" placeholder="${escapeHtml(t("label.filterPlaylist"))}" value="${escapeHtml(filterVal)}" />`
      : "";

  box.innerHTML = `
    <div class="probe-subhead">
      <span class="tabular">${escapeHtml(t("action.playlist"))} (${sliced.length}${totalCount > sliced.length ? `/${totalCount}` : ""})</span>
      <div style="display:flex;gap:4px;align-items:center;flex-wrap:wrap">
        <button type="button" class="mini" data-p-act="pl-copy" title="${escapeHtml(t("action.copyUrls"))}">${escapeHtml(t("action.copyUrls"))}</button>
        <button type="button" class="mini" data-p-act="pl-all">${escapeHtml(t("action.selectAll"))}</button>
        <button type="button" class="mini" data-p-act="pl-none">${escapeHtml(t("action.clearAll"))}</button>
        <button type="button" class="btn small primary tabular" data-p-act="pl-dl" ${batchBusy || selectedCount === 0 ? "disabled" : ""}>${escapeHtml(t("action.downloadSelectedCount", { count: selectedCount, total: sliced.length }))}</button>
      </div>
    </div>
    <div class="pl-merge-box">
      <div class="pl-merge-top">
        <label class="pl-merge-chk"><input type="checkbox" id="popupPlMerge" ${mergeChecked ? "checked" : ""} /> <span>${escapeHtml(t("label.autoMerge"))}</span></label>
        <select id="popupPlPreset" class="pl-preset-sel">${presetOpts}</select>
      </div>
      <div id="popupPlNumberRow" class="pl-merge-sub" ${mergeChecked ? "hidden" : ""}>
        <label class="pl-merge-chk"><input type="checkbox" id="popupPlNumber" ${numberChecked ? "checked" : ""} /> <span>${escapeHtml(t("label.numberPlaylist"))}</span></label>
      </div>
      <div id="popupPlMergeOpts" class="pl-merge-sub" ${mergeChecked ? "" : "hidden"}>
        <label class="pl-merge-chk"><input type="checkbox" id="popupPlDeleteSrc" ${deleteChecked ? "checked" : ""} /> <span>${escapeHtml(t("label.deleteSources"))}</span></label>
        <input type="text" id="popupPlMergeTitle" class="pl-merge-title" placeholder="${escapeHtml(t("label.mergeNamePlaceholder"))}" value="${escapeHtml(plTitle)}" />
      </div>
    </div>
    ${filterHtml}
    <div class="pl-mini-list">${rows}</div>
  `;
  const plListEl = box.querySelector(".pl-mini-list");
  if (plListEl && stateSnap?.scrollTop) plListEl.scrollTop = stateSnap.scrollTop;
}

async function renderDetectedMedia() {
  if (currentTabId === null) return;
  const box = document.getElementById("detectedMediaBox");
  const res = await sendMsg({ action: "get_detected_media", tab_id: currentTabId });
  const items = (res.items || []).filter((it) => !it.pageUrl || samePageUrl(it.pageUrl, currentTabUrl));
  if (!items.length) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  const supportsIdm = supportsIdmPopup();
  box.hidden = false;
  const rowsHtml = items
    .slice(0, 50)
    .map((m) => {
      const fname = m.title || m.url.split("?")[0].split("/").pop() || m.ext;
      const sz = m.size ? ` · ${(m.size / (1024 * 1024)).toFixed(1)} MB` : "";
      const idmDis = idmBusy || m.is_stream ? "disabled" : "";
      return `
        <div class="fmt-row">
          <div class="fmt-info">
            <span class="fmt-lbl" title="${escapeHtml(`${fname}\n${m.url}`)}">${escapeHtml(fname)} <small class="tabular">${escapeHtml(m.ext)}${sz}</small></span>
          </div>
          <div class="fmt-actions">
            <button class="mini dl" data-m-act="dl" data-url="${escapeHtml(m.url)}" data-title="${escapeHtml(m.title || "")}" data-audio="${m.is_audio ? "1" : "0"}" data-referer="${escapeHtml(m.referer || "")}" data-page="${escapeHtml(m.pageUrl || currentTabUrl)}">${escapeHtml(t("action.download"))}</button>
            <button class="mini" data-m-act="dl-mp3" data-url="${escapeHtml(m.url)}" data-title="${escapeHtml(m.title || "")}" data-referer="${escapeHtml(m.referer || "")}" data-page="${escapeHtml(m.pageUrl || currentTabUrl)}">MP3</button>
            ${supportsIdm ? `<button class="mini idm" data-m-act="idm" data-url="${escapeHtml(m.url)}" data-referer="${escapeHtml(m.referer || "")}" data-page="${escapeHtml(m.pageUrl || currentTabUrl)}" data-idm-compat="${!m.is_stream}" ${idmDis}>IDM</button>` : ""}
          </div>
        </div>
      `;
    })
    .join("");
  box.innerHTML =
    `<div class="probe-subhead"><span>${escapeHtml(t("label.detectedMedia", { count: items.length }))}</span><button class="link-btn" id="btnClearDetected" type="button">${escapeHtml(t("action.clear"))}</button></div>` +
    `<div class="detected-scroll">${rowsHtml}</div>`;
}

function syncActiveTabControls() {
  const valid = /^https?:\/\//i.test(currentTabUrl);
  document.querySelectorAll("#btnPopupDownload, #btnPopupSendIdm, #btnProbe, #btnToggleClipPopup, #btnPopupAddClip").forEach((el) => {
    el.disabled = !valid;
  });
  const thumbBtn = document.getElementById("btnSaveThumbPopup");
  if (thumbBtn) thumbBtn.disabled = !valid || thumbBusy;
  const scanBtn = document.getElementById("btnScanPlaylistPopup");
  if (scanBtn) scanBtn.hidden = !valid;
  if (!valid) {
    audioBoostGain = 100;
    audioBoostVoiceEq = false;
  }
  renderAudioBoostUI();
  const bar = document.getElementById("unhideSiteBar");
  if (valid) {
    try {
      const host = new URL(currentTabUrl).hostname.trim().toLowerCase();
      chrome.storage.local.get(["hiddenMediaHosts"], (st) => {
        const list = Array.isArray(st?.hiddenMediaHosts) ? st.hiddenMediaHosts : [];
        if (bar) bar.hidden = !hostMatchesList(host, list);
      });
    } catch (_) {
      if (bar) bar.hidden = true;
    }
  } else if (bar) {
    bar.hidden = true;
  }
  renderSpeedPrefsForm();
}

async function init() {
  chrome.windows?.getCurrent?.((w) => {
    if (typeof w?.id === "number") currentWindowId = w.id;
  });
  await UI.ready();
  applyTranslations();

  chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
    const tab = tabs?.[0];
    currentTabId = tab?.id ?? null;
    if (typeof tab?.windowId === "number") currentWindowId = tab.windowId;
    currentTabUrl = tab?.url || "";
    currentTabTitle = (tab?.title || "").replace(/\s*-\s*YouTube\s*$/i, "").trim() || currentTabUrl;
    document.getElementById("pageTitle").textContent = currentTabTitle || t("label.noPage");
    document.getElementById("pageUrl").textContent = currentTabUrl || "—";

    syncActiveTabControls();
    const valid = /^https?:\/\//i.test(currentTabUrl);
    if (valid && currentTabId !== null) {
      renderDetectedMedia();
      refreshTabAudioBoost();
      sendMsg({ action: "get_tab_speed", tab_id: currentTabId }).then((sp) => {
        if (sp?.ok && Number.isFinite(Number(sp.speed))) {
          tabSpeed = Number(sp.speed);
          if (!speedOptOut && speedManualOverride === undefined && UI.clampDownloadSpeed(tabSpeed) !== null) {
            document.getElementById("chkPopupApplySpeed").checked = true;
          }
          renderPopupSpeedBar();
        }
      });
    }
  });

  const state = await sendMsg({ action: "get_state" });
  hostState = {
    connected: Boolean(state.ok && state.connected),
    tools: state.tools || null,
    settings: state.settings || {},
    jobs: state.jobs || [],
    error: state.error || state.lastError || null,
  };
  renderHeader();
  renderJobs();
  renderSettings();
  renderSpeedPrefsForm();
  renderPopupSpeedBar();

  if (!hostState.connected) {
    showToast(t("toast.hostOffline", { err: hostState.error || "host", installer: UI.getInstallerHint?.() || "install_host.ps1" }), "err");
  }
}

UI.subscribe(() => {
  applyTranslations();
  renderHeader();
  renderSettingsMeta();
  renderSpeedPrefsForm();
  renderJobs();
  renderDetectedMedia();
  renderPopupSpeedBar();
  if (lastProbeData) {
    renderProbeData(lastProbeData);
  } else if (lastPlaylistData) {
    const plSnapshot = {
      uncheckedIdx: new Set(
        Array.from(document.querySelectorAll("#probeResults .pl-mini-chk:not(:checked)")).map((c) => Number(c.dataset.idx))
      ),
      preset: document.getElementById("popupPlPreset")?.value,
      merge: document.getElementById("popupPlMerge")?.checked,
      numberPlaylist: document.getElementById("popupPlNumber")?.checked,
      deleteSrc: document.getElementById("popupPlDeleteSrc")?.checked,
      mergeTitle: document.getElementById("popupPlMergeTitle")?.value,
      filterQuery: document.getElementById("popupPlFilter")?.value || "",
      scrollTop: document.querySelector("#probeResults .pl-mini-list")?.scrollTop || 0,
    };
    renderPlaylistData(lastPlaylistData, plSnapshot);
  }
  if (!currentTabUrl) document.getElementById("pageTitle").textContent = t("label.noPage");
  const toastEl = document.getElementById("popupToast");
  if (toastEl && !toastEl.hidden && activeSpecialToast) {
    if (activeSpecialToast.kind === "missing_whisper") {
      showMissingWhisperToast(activeSpecialToast.installCmd, true);
    } else if (activeSpecialToast.kind === "duplicate") {
      showDuplicateToast(activeSpecialToast.res, activeSpecialToast.dlPayload, true);
    }
  }
});

document.getElementById("btnThemeToggle").addEventListener("click", () => {
  UI.toggleTheme();
});

document.getElementById("btnLangToggle").addEventListener("click", () => {
  UI.toggleLocale();
});

document.getElementById("btnHealthToggle").addEventListener("click", (e) => {
  e.stopPropagation();
  const pop = document.getElementById("healthPopover");
  const open = pop.hidden;
  pop.hidden = !open;
  e.currentTarget.setAttribute("aria-expanded", open ? "true" : "false");
});

document.addEventListener("click", (e) => {
  const pop = document.getElementById("healthPopover");
  const btn = document.getElementById("btnHealthToggle");
  if (pop && !pop.hidden && !pop.contains(e.target) && e.target !== btn && !btn.contains(e.target)) {
    pop.hidden = true;
    btn.setAttribute("aria-expanded", "false");
  }
});

document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

document.getElementById("popupPresetSelect").addEventListener("change", () => {
  presetDirty = true;
  updateClipChip();
});

document.getElementById("chkPopupMergeClips")?.addEventListener("change", (e) => {
  if (document.getElementById("popupPresetSelect")?.value !== "clip_gif") {
    popupClipMergePref = Boolean(e.target.checked);
  }
});

document.getElementById("btnPopupDownload").addEventListener("click", () => {
  const preset = document.getElementById("popupPresetSelect").value || "best_mp4";
  handleDownload(preset);
});

document.getElementById("btnPopupSendIdm").addEventListener("click", () => {
  const mode = document.getElementById("popupIdmMode").value || "audio";
  handleIdm(mode);
});

document.getElementById("popupClipStart").addEventListener("input", updateClipChip);
document.getElementById("popupClipEnd").addEventListener("input", updateClipChip);
document.getElementById("btnPopupAddClip")?.addEventListener("click", addPopupClipSegment);
document.getElementById("popupClipStart")?.addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    const endEl = document.getElementById("popupClipEnd");
    if (endEl && !endEl.value.trim()) {
      endEl.focus();
    } else {
      addPopupClipSegment();
    }
  }
});
document.getElementById("popupClipEnd")?.addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    addPopupClipSegment();
  }
});
document.getElementById("popupClipSegments")?.addEventListener("click", (e) => {
  const rmBtn = e.target.closest("button[data-clip-rm]");
  if (!rmBtn) return;
  const idx = Number(rmBtn.dataset.clipRm);
  if (Number.isInteger(idx) && idx >= 0 && idx < popupClipSegments.length) {
    popupClipSegments.splice(idx, 1);
    renderPopupClipSegments();
    updateClipChip();
  }
});

document.getElementById("popupAudioBoostRange")?.addEventListener("input", (e) => {
  const nextGain = clampAudioBoostGain(e.target.value);
  renderAudioBoostUI(nextGain, audioBoostVoiceEq);
  const now = Date.now();
  const elapsed = now - audioBoostLastSentAt;
  if (audioBoostThrottleTimer) {
    clearTimeout(audioBoostThrottleTimer);
    audioBoostThrottleTimer = null;
  }
  if (elapsed >= 60) {
    audioBoostLastSentAt = now;
    applyTabAudioBoost("set_audio_boost", audioBoostGain, audioBoostVoiceEq);
  } else {
    audioBoostThrottleTimer = setTimeout(() => {
      audioBoostThrottleTimer = null;
      audioBoostLastSentAt = Date.now();
      applyTabAudioBoost("set_audio_boost", audioBoostGain, audioBoostVoiceEq);
    }, 60 - elapsed);
  }
});

document.getElementById("btnPopupVoiceEq")?.addEventListener("click", () => {
  if (audioBoostThrottleTimer) {
    clearTimeout(audioBoostThrottleTimer);
    audioBoostThrottleTimer = null;
  }
  const nextEq = !audioBoostVoiceEq;
  renderAudioBoostUI(audioBoostGain, nextEq);
  audioBoostLastSentAt = Date.now();
  applyTabAudioBoost("set_audio_boost", audioBoostGain, nextEq);
});

document.getElementById("btnPopupAudioReset")?.addEventListener("click", () => {
  if (audioBoostThrottleTimer) {
    clearTimeout(audioBoostThrottleTimer);
    audioBoostThrottleTimer = null;
  }
  renderAudioBoostUI(100, false);
  audioBoostLastSentAt = Date.now();
  applyTabAudioBoost("reset_audio_boost", 100, false);
});

document.getElementById("btnProbe").addEventListener("click", handleProbe);
document.getElementById("btnSaveThumbPopup")?.addEventListener("click", handleSaveThumbPopup);

document.getElementById("probeResults").addEventListener("input", (e) => {
  if (e.target && e.target.id === "popupPlFilter") {
    const fq = e.target.value.trim().toLowerCase();
    document.querySelectorAll("#probeResults .pl-mini-row").forEach((row) => {
      const chk = row.querySelector(".pl-mini-chk");
      const idx = Number(chk?.dataset.idx || 0);
      const title = chk?.dataset.title || "";
      row.hidden = Boolean(fq && !`#${idx + 1} ${title}`.toLowerCase().includes(fq));
    });
  }
});

document.getElementById("probeResults").addEventListener("click", async (e) => {
  const plChk = e.target.closest("input.pl-mini-chk");
  if (plChk) {
    const curIdx = Number(plChk.dataset.idx);
    if (e.shiftKey && lastPlClickIdx !== null && Number.isFinite(curIdx)) {
      const lo = Math.min(lastPlClickIdx, curIdx);
      const hi = Math.max(lastPlClickIdx, curIdx);
      document.querySelectorAll("#probeResults .pl-mini-chk").forEach((c) => {
        const idx = Number(c.dataset.idx);
        if (idx >= lo && idx <= hi) c.checked = plChk.checked;
      });
    }
    lastPlClickIdx = curIdx;
    updatePopupPlaylistCount();
    return;
  }
  const btn = e.target.closest("button[data-p-act]");
  if (!btn) return;
  const act = btn.dataset.pAct;
  const fmt = btn.dataset.fmt;
  if (act === "dl" || act === "dl-raw") {
    const targetUrl = btn.dataset.url || lastProbeData?.resolved_url || currentTabUrl;
    const targetRef = btn.dataset.referer || lastProbeData?.resolved_referer || undefined;
    if (btn.dataset.direct === "1") {
      const p = act === "dl-raw" || btn.dataset.audio === "1" ? "audio_mp3" : "direct_media";
      const rawLbl = btn.dataset.title || "";
      const cleanTitle = rawLbl && !/^Stream #\d+$/i.test(rawLbl) ? rawLbl : currentTabTitle;
      handleDownload(p, null, false, {
        url: targetUrl,
        referer: targetRef,
        title: cleanTitle,
        use_title_filename: true,
      });
    } else {
      handleDownload("custom", fmt, act === "dl", {
        url: targetUrl,
        referer: targetRef || (targetUrl !== currentTabUrl ? currentTabUrl : undefined),
      });
    }
  } else if (act === "idm") {
    const targetUrl = btn.dataset.url || lastProbeData?.resolved_url || currentTabUrl;
    const targetRef = btn.dataset.referer || lastProbeData?.resolved_referer || null;
    if (btn.dataset.direct === "1") {
      handleIdm("direct", null, targetUrl, targetRef);
    } else {
      handleIdm("format_id", fmt, targetUrl, targetRef);
    }
  } else if (act === "dl-chap") {
    const defPreset = document.getElementById("popupPresetSelect")?.value || hostState.settings?.default_preset || "best_mp4";
    handleDownload(defPreset, null, true, {
      url: lastProbeData?.resolved_url || currentTabUrl,
      referer: lastProbeData?.resolved_referer || undefined,
      title: btn.dataset.title,
      section_start: btn.dataset.start,
      section_end: btn.dataset.end,
    });
  } else if (act === "split-chap") {
    const rawDefPreset = document.getElementById("popupPresetSelect")?.value || hostState.settings?.default_preset || "best_mp4";
    const defPreset = rawDefPreset === "clip_gif" ? "best_mp4" : rawDefPreset;
    handleDownload(defPreset, null, true, {
      url: lastProbeData?.resolved_url || currentTabUrl,
      referer: lastProbeData?.resolved_referer || undefined,
      split_chapters: true,
    });
  } else if (act === "pl-copy") {
    const urls = Array.from(document.querySelectorAll("#probeResults .pl-mini-chk:checked"))
      .map((c) => c.dataset.url)
      .filter(Boolean);
    if (!urls.length) {
      showToast(t("toast.noPlaylistSelected"), "warn");
      return;
    }
    try {
      await navigator.clipboard.writeText(urls.join("\n"));
      showToast(t("toast.urlsCopied", { count: urls.length }), "ok");
    } catch (_) {}
  } else if (act === "pl-all") {
    document.querySelectorAll("#probeResults .pl-mini-row:not([hidden]) .pl-mini-chk").forEach((c) => { c.checked = true; });
    updatePopupPlaylistCount();
  } else if (act === "pl-none") {
    document.querySelectorAll("#probeResults .pl-mini-row:not([hidden]) .pl-mini-chk").forEach((c) => { c.checked = false; });
    updatePopupPlaylistCount();
  } else if (act === "pl-dl") {
    if (batchBusy) return;
    const items = Array.from(document.querySelectorAll("#probeResults .pl-mini-chk:checked")).map((c) => {
      const idx = Number(c.dataset.idx);
      const rawEntry = (lastPlaylistData?.entries || [])[idx] || {};
      return {
        url: c.dataset.url,
        title: c.dataset.title,
        referer: rawEntry.referer || currentTabUrl,
        use_title_filename: Boolean(rawEntry.use_title_filename),
      };
    });
    if (!items.length) {
      showToast(t("toast.noPlaylistSelected"), "warn");
      return;
    }
    const presetSel = document.getElementById("popupPlPreset");
    const rawPlPreset = presetSel?.value || hostState.settings?.default_preset || "best_mp4";
    const defPreset = rawPlPreset === "clip_gif" ? "best_mp4" : rawPlPreset;
    const mergePlaylist = Boolean(document.getElementById("popupPlMerge")?.checked);
    const numberPlaylist = document.getElementById("popupPlNumber")?.checked !== false;
    const deleteSources = document.getElementById("popupPlDeleteSrc")?.checked !== false;
    const mergeTitle = document.getElementById("popupPlMergeTitle")?.value.trim() || "";
    batchBusy = true;
    btn.disabled = true;
    try {
      const res = await sendMsg({
        action: "start_batch",
        items,
        preset: defPreset,
        merge_playlist: mergePlaylist,
        number_playlist: mergePlaylist ? false : numberPlaylist,
        delete_sources_after_merge: deleteSources,
        merge_title: mergeTitle,
        playlist_url: currentTabUrl,
        page_url: currentTabUrl,
        tab_id: currentTabId,
        playback_speed: getPopupDownloadSpeed(),
      });
      if (res.ok) {
        hostState.jobs = res.jobs || hostState.jobs;
        renderJobs();
        if (res.skipped > 0) {
          showToast(t("toast.playlistAddedSkipped", { added: res.added, skipped: res.skipped }), "warn");
        } else {
          showToast(
            mergePlaylist && res.merge_job_id
              ? t("toast.playlistMergeAdded", { added: res.added })
              : t("toast.playlistAdded", { added: res.added }),
            "ok"
          );
        }
      } else {
        showToast(res.error || t("toast.startErr"), "err");
      }
    } finally {
      batchBusy = false;
      updatePopupPlaylistCount();
    }
  }
});

document.getElementById("probeResults").addEventListener("change", (e) => {
  if (e.target && e.target.id === "popupPlMerge") {
    const sub = document.getElementById("popupPlMergeOpts");
    if (sub) sub.hidden = !e.target.checked;
    const numRow = document.getElementById("popupPlNumberRow");
    if (numRow) numRow.hidden = Boolean(e.target.checked);
  }
});

document.getElementById("detectedMediaBox").addEventListener("click", async (e) => {
  if (e.target.closest("#btnClearDetected")) {
    await sendMsg({ action: "clear_detected_media", tab_id: currentTabId });
    renderDetectedMedia();
    return;
  }
  const btn = e.target.closest("button[data-m-act]");
  if (!btn) return;
  if (btn.dataset.page && !samePageUrl(btn.dataset.page, currentTabUrl)) {
    showToast(t("toast.pageChanged"), "warn");
    return;
  }
  const url = btn.dataset.url;
  const referer = btn.dataset.referer || currentTabUrl;
  const itemTitle = (btn.dataset.title || "").trim() || currentTabTitle || url;
  const act = btn.dataset.mAct;
  if (act === "dl" || act === "dl-mp3") {
    const preset = act === "dl-mp3" ? "audio_mp3" : "direct_media";
    handleDownload(preset, null, false, {
      url,
      title: itemTitle,
      use_title_filename: true,
      referer,
      section_start: "",
      section_end: "",
    });
  } else if (act === "idm") {
    handleIdm("direct", null, url, referer);
  }
});

document.getElementById("btnToggleClipPopup").addEventListener("click", (e) => {
  const box = document.getElementById("clipPopupBox");
  const open = box.hidden;
  box.hidden = !open;
  e.currentTarget.setAttribute("aria-expanded", open ? "true" : "false");
  renderPopupSpeedBar();
});

document.getElementById("chkPopupApplySpeed")?.addEventListener("change", (e) => {
  speedOptOut = !e.target.checked;
  renderPopupSpeedBar();
});

document.getElementById("popupDownloadSpeed")?.addEventListener("change", (e) => {
  const spd = UI.clampDownloadSpeed(e.target.value);
  speedManualOverride = spd;
  speedOptOut = spd === null;
  const chk = document.getElementById("chkPopupApplySpeed");
  if (chk) chk.checked = spd !== null;
  if (currentTabId !== null) {
    sendMsg({ action: "set_tab_speed", tab_id: currentTabId, speed: spd || 1.0 });
  }
  renderPopupSpeedBar();
});

UI.subscribeSpeedPrefs?.(() => {
  renderSpeedPrefsForm();
});

for (const [id, key] of [
  ["chkSpeedEnabled", "enabled"],
  ["chkSpeedBadge", "showBadge"],
  ["chkSpeedHotkeys", "hotkeysEnabled"],
  ["chkSpeedRemember", "remember"],
  ["chkHoldSpeed", "holdSpeedEnabled"],
]) {
  document.getElementById(id)?.addEventListener("change", (e) => {
    UI.saveSpeedPrefs({ [key]: e.target.checked });
  });
}

document.getElementById("selectSpeedStep")?.addEventListener("change", (e) => {
  const v = Number(e.target.value);
  if (Number.isFinite(v)) UI.saveSpeedPrefs({ step: v });
});

document.getElementById("selectSpeedPreferred")?.addEventListener("change", (e) => {
  const v = Number(e.target.value);
  if (Number.isFinite(v)) UI.saveSpeedPrefs({ preferred: v });
});

document.getElementById("selectHoldRate")?.addEventListener("change", (e) => {
  const v = Number(e.target.value);
  if (Number.isFinite(v)) UI.saveSpeedPrefs({ holdRate: v });
});

document.getElementById("chkSiteSpeed")?.addEventListener("change", (e) => {
  const tabHost = getCurrentTabHost();
  if (!tabHost) return;
  const sp = UI.getSpeedPrefs();
  const list = Array.isArray(sp.excludedHosts) ? [...sp.excludedHosts] : [];
  const next = e.target.checked
    ? list.filter((entry) => !hostMatchesList(tabHost, [entry]))
    : (hostMatchesList(tabHost, list) ? list : [...list, tabHost]);
  UI.saveSpeedPrefs({ excludedHosts: next });
});

document.getElementById("chkSiteWidget")?.addEventListener("change", (e) => {
  const tabHost = getCurrentTabHost();
  if (!tabHost) return;
  chrome.storage.local.get(["hiddenMediaHosts"], (res) => {
    const list = Array.isArray(res?.hiddenMediaHosts) ? [...res.hiddenMediaHosts] : [];
    const next = e.target.checked
      ? list.filter((entry) => !hostMatchesList(tabHost, [entry]))
      : (hostMatchesList(tabHost, list) ? list : [...list, tabHost]);
    chrome.storage.local.set({ hiddenMediaHosts: next });
  });
});

document.getElementById("btnScanPlaylistPopup").addEventListener("click", async () => {
  const reqId = ++probeSeq;
  lastProbeData = null;
  lastPlaylistData = null;
  const box = document.getElementById("probeResults");
  box.hidden = false;
  box.innerHTML = `<div class="empty">${escapeHtml(t("label.probingPlaylist"))}</div>`;
  const res = await sendMsg({ action: "probe_playlist", url: currentTabUrl, tab_id: currentTabId, referer: currentTabUrl });
  if (reqId !== probeSeq) return;
  if (!res.ok || !res.data || !res.data.entries?.length) {
    const errTxt = res.error ? (UI?.translateHostMessage ? UI.translateHostMessage(res.error) : res.error) : t("label.noPlaylistItems");
    box.innerHTML = `<div class="toast err">${escapeHtml(errTxt)}</div>`;
    return;
  }
  lastProbeData = null;
  lastPlaylistData = res.data;
  renderPlaylistData(lastPlaylistData);
});

async function handleJobAction(act, id, btn = null) {
  if (act === "stop-live") {
    const key = String(id || "");
    if (!key || stoppingLiveIds.has(key)) return;
    stoppingLiveIds.add(key);
    renderJobs();
    try {
      const res = await sendMsg({ action: "stop_live_download", job_id: id });
      if (res?.ok) {
        if (Array.isArray(res.jobs)) {
          hostState.jobs = res.jobs;
        } else if (res.job?.id) {
          hostState.jobs = (hostState.jobs || []).map((j) => (j.id === res.job.id ? res.job : j));
        }
        showToast(t("toast.liveStopping"), "ok");
      } else {
        stoppingLiveIds.delete(key);
        showToast(res?.error || t("toast.startErr"), "err");
      }
    } catch (err) {
      stoppingLiveIds.delete(key);
      showToast(err?.message || t("toast.startErr"), "err");
    } finally {
      renderJobs();
    }
    return;
  }
  if (act === "copy-file") {
    const key = String(id || "");
    if (!key || copyingJobIds.has(key)) return;
    const job = (hostState.jobs || []).find((j) => String(j.id) === key);
    copyingJobIds.add(key);
    if (btn) btn.disabled = true;
    document.querySelectorAll('button[data-job-act="copy-file"]').forEach((el) => {
      if (el.dataset.id === key) el.disabled = true;
    });
    try {
      const res = await sendMsg({
        action: "copy_file_clipboard",
        job_id: id,
        path: job?.final_file || undefined,
      });
      if (res?.ok) {
        showToast(
          t("toast.fileCopied", {
            file: res.filename || res.data?.filename || job?.filename || "file",
          }),
          "ok"
        );
      } else {
        showToast(res?.error || t("toast.copyFileErr"), "err");
      }
    } finally {
      copyingJobIds.delete(key);
      if (btn) btn.disabled = false;
      document.querySelectorAll('button[data-job-act="copy-file"]').forEach((el) => {
        if (el.dataset.id === key) el.disabled = false;
      });
    }
    return;
  }
  if (act === "ai_sub") {
    const key = String(id || "");
    if (!key || aiSubJobIds.has(key)) return;
    const job = (hostState.jobs || []).find((j) => String(j.id) === key);
    aiSubJobIds.add(key);
    if (btn) btn.disabled = true;
    renderJobs();
    const rawModel = String(hostState.settings?.whisper_model || "small").trim();
    const modelVal = VALID_WHISPER_MODELS.has(rawModel) ? rawModel : "small";
    const langRaw = String(hostState.settings?.whisper_lang || "auto").trim().toLowerCase();
    const langVal = VALID_WHISPER_LANGS.has(langRaw) || /^[a-z]{2,3}$/.test(langRaw) ? langRaw : "auto";
    try {
      const res = await sendMsg({
        action: "generate_ai_subtitles",
        job_id: job ? job.id : id,
        model: modelVal,
        lang: langVal,
        embed: Boolean(hostState.settings?.embed_subs),
      });
      if (res?.missing_whisper) {
        showMissingWhisperToast(res.whisper_install_cmd);
      } else if (res?.duplicate) {
        showToast(t("toast.dupActive"), "warn");
      } else if (res?.ok && res?.job) {
        if (Array.isArray(res.jobs)) {
          hostState.jobs = res.jobs;
        } else {
          const prev = (hostState.jobs || []).find((j) => j.id === res.job.id);
          if (!prev || Number(res.job.rev || 0) >= Number(prev.rev || 0)) {
            hostState.jobs = [res.job, ...(hostState.jobs || []).filter((j) => j.id !== res.job.id)];
          }
        }
        renderJobs();
        showToast(t("toast.aiSubsStarted"), "ok");
      } else {
        showToast(res?.error || t("toast.aiSubsErr"), "err");
      }
    } catch (err) {
      showToast(err?.message || t("toast.aiSubsErr"), "err");
    } finally {
      aiSubJobIds.delete(key);
      renderJobs();
    }
    return;
  }
  let res = null;
  if (act === "pause") res = await sendMsg({ action: "pause_download", job_id: id });
  else if (act === "resume") res = await sendMsg({ action: "resume_download", job_id: id });
  else if (act === "retry") res = await sendMsg({ action: "retry_download", job_id: id });
  else if (act === "cancel") res = await sendMsg({ action: "cancel_download", job_id: id });
  else if (act === "open-file") res = await sendMsg({ action: "open_file", job_id: id });
  else if (act === "open") res = await sendMsg({ action: "open_folder", job_id: id });
  else if (act === "remove") res = await sendMsg({ action: "remove_job", job_id: id });
  if (!res) return;
  if (!res.ok) {
    showToast(res.error || (act === "open-file" ? t("toast.openFileErr") : t("toast.startErr")), "err");
    return;
  }
  if (Array.isArray(res.jobs)) {
    hostState.jobs = res.jobs;
    renderJobs();
  } else if (res.job?.id) {
    hostState.jobs = (hostState.jobs || []).map((j) => (j.id === res.job.id ? res.job : j));
    renderJobs();
  }
}

document.getElementById("jobsList").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-job-act], button[data-action]");
  if (!btn || btn.disabled) return;
  handleJobAction(btn.dataset.jobAct || btn.dataset.action, btn.dataset.id, btn);
});

document.getElementById("inlineActiveJobs").addEventListener("click", (e) => {
  if (e.target.closest("#btnViewAllJobs")) {
    switchTab("jobs");
    return;
  }
  const btn = e.target.closest("button[data-job-act]");
  if (!btn || btn.disabled) return;
  handleJobAction(btn.dataset.jobAct, btn.dataset.id, btn);
});

document.getElementById("btnOpenSidePanel")?.addEventListener("click", () => {
  if (chrome.sidePanel?.open && typeof currentWindowId === "number") {
    chrome.sidePanel
      .open({ windowId: currentWindowId })
      .then(() => window.close())
      .catch(() => sendMsg({ action: "open_manager" }));
  } else {
    sendMsg({ action: "open_manager" });
  }
});

document.getElementById("btnExpandManager").addEventListener("click", () => {
  sendMsg({ action: "open_manager" });
});

document.getElementById("btnExpandFromJobs").addEventListener("click", () => {
  sendMsg({ action: "open_manager" });
});

document.getElementById("btnPauseAll").addEventListener("click", async () => {
  const res = await sendMsg({ action: "pause_all" });
  if (res.ok) {
    hostState.jobs = res.jobs || [];
    renderJobs();
  } else if (res.error) {
    showToast(res.error, "err");
  }
});

document.getElementById("btnResumeAll").addEventListener("click", async () => {
  const res = await sendMsg({ action: "resume_all" });
  if (res.ok) {
    hostState.jobs = res.jobs || [];
    renderJobs();
  } else if (res.error) {
    showToast(res.error, "err");
  }
});

document.getElementById("btnOpenDownloadDir").addEventListener("click", async () => {
  const res = await sendMsg({ action: "open_folder" });
  if (!res.ok && res.error) showToast(res.error, "err");
});

document.getElementById("btnClearHistory").addEventListener("click", async () => {
  const res = await sendMsg({ action: "clear_history" });
  if (res.ok) {
    hostState.jobs = res.jobs || [];
    renderJobs();
  } else if (res.error) {
    showToast(res.error, "err");
  }
});

document.getElementById("chkCategoryDirs").addEventListener("change", (e) => {
  document.getElementById("categoryDirsBox").hidden = !e.target.checked;
});

document.getElementById("btnBrowseVideo").addEventListener("click", (e) => {
  handleBrowseFolder(e.currentTarget, "video_dir");
});

document.getElementById("btnBrowseAudio").addEventListener("click", (e) => {
  handleBrowseFolder(e.currentTarget, "audio_dir");
});

document.getElementById("tab-settings")?.addEventListener("input", () => {
  settingsDirty = true;
});
document.getElementById("tab-settings")?.addEventListener("change", (e) => {
  const id = e.target?.id || "";
  if (
    id &&
    !id.startsWith("chkSpeed") &&
    !id.startsWith("selectSpeed") &&
    id !== "chkHoldSpeed" &&
    id !== "selectHoldRate" &&
    id !== "chkSiteSpeed" &&
    id !== "chkSiteWidget"
  ) {
    settingsDirty = true;
  }
});

function collectSettings() {
  const cleanDir = (id) => {
    const raw = (document.getElementById(id)?.value || "").replace(/[\r\n]+/g, "");
    return raw.trim() ? raw : "";
  };
  const chkDup = document.getElementById("chkDuplicateGuard");
  return {
    download_dir: cleanDir("inputDownloadDir"),
    video_dir: cleanDir("inputVideoDir"),
    audio_dir: cleanDir("inputAudioDir"),
    use_category_dirs: Boolean(document.getElementById("chkCategoryDirs")?.checked),
    conflict_policy: document.getElementById("selectConflictPolicy")?.value || "rename",
    sponsorblock_mode: document.getElementById("selectSponsorBlock")?.value || "off",
    max_concurrent: Number(document.getElementById("inputMaxConcurrent")?.value || 2),
    rate_limit: (document.getElementById("inputRateLimit")?.value || "").trim(),
    aria2c_connections: Number(document.getElementById("selectAriaConns")?.value || 16),
    default_preset: document.getElementById("selectDefaultPreset")?.value || "best_mp4",
    filename_template: document.getElementById("selectFilenameTemplate")?.value || "title_id",
    use_aria2c: Boolean(document.getElementById("chkAria2")?.checked),
    embed_thumbnail: Boolean(document.getElementById("chkEmbedThumb")?.checked),
    use_browser_cookies: Boolean(document.getElementById("chkBrowserCookies")?.checked),
    show_yt_button: Boolean(document.getElementById("chkYtBtn")?.checked),
    show_media_button: Boolean(document.getElementById("chkMediaBtn")?.checked),
    quiet_yt_button: Boolean(document.getElementById("chkQuietYt")?.checked),
    embed_subs: Boolean(document.getElementById("chkSubs")?.checked),
    save_subs_file: Boolean(document.getElementById("chkSaveSubsFile")?.checked),
    auto_ai_subs: Boolean(document.getElementById("chkAutoAiSubs")?.checked),
    whisper_model: VALID_WHISPER_MODELS.has(document.getElementById("selectWhisperModel")?.value)
      ? document.getElementById("selectWhisperModel").value
      : "small",
    whisper_lang: VALID_WHISPER_LANGS.has(document.getElementById("selectWhisperLang")?.value)
      ? document.getElementById("selectWhisperLang").value
      : "auto",
    force_cfr: Boolean(document.getElementById("chkForceCfr")?.checked),
    notify_on_complete: Boolean(document.getElementById("chkNotify")?.checked),
    duplicate_guard: chkDup ? Boolean(chkDup.checked) : true,
    smart_folder_routing: Boolean(document.getElementById("chkSmartRouting")?.checked),
    loudnorm_lufs: Boolean(document.getElementById("chkLoudnorm")?.checked),
    trim_silence: Boolean(document.getElementById("chkTrimSilence")?.checked),
  };
}

document.getElementById("btnSaveSettings").addEventListener("click", async () => {
  const settings = collectSettings();
  const res = await sendMsg({ action: "update_settings", settings });
  if (res.ok) {
    settingsDirty = false;
    hostState.settings = res.settings || settings;
    renderSettings();
    switchTab("current");
    showToast(t("toast.settingsSaved"), "ok");
  } else {
    showToast(res.error || t("toast.settingsErr"), "err");
  }
});

document.getElementById("btnUpdateYtdlp").addEventListener("click", async () => {
  const btn = document.getElementById("btnUpdateYtdlp");
  btn.disabled = true;
  btn.textContent = t("toast.updatingYtdlp");
  const res = await sendMsg({ action: "update_ytdlp" });
  btn.disabled = false;
  btn.textContent = t("action.updateYtdlp");
  if (res.ok) {
    if (res.tools) hostState.tools = res.tools;
    renderHeader();
    renderSettingsMeta();
    showToast(res.data?.message || t("toast.updatedYtdlp"), "ok");
    switchTab("current");
  } else {
    showToast(res.error || t("toast.updateFailed"), "err");
  }
});

document.getElementById("btnBrowseCurrent").addEventListener("click", (e) => {
  handleBrowseFolder(e.currentTarget);
});

document.getElementById("btnBrowseSettings").addEventListener("click", (e) => {
  handleBrowseFolder(e.currentTarget);
});

document.getElementById("selectRecentDir").addEventListener("change", (e) => {
  if (e.target.value) selectDownloadDirQuick(e.target.value);
});

document.getElementById("recentDirsBox").addEventListener("click", (e) => {
  const chip = e.target.closest("button[data-recent-dir]");
  if (!chip) return;
  selectDownloadDirQuick(chip.dataset.recentDir);
});

document.getElementById("btnUnhideSite")?.addEventListener("click", async () => {
  try {
    const host = new URL(currentTabUrl).hostname.trim().toLowerCase();
    const st = await chrome.storage.local.get(["hiddenMediaHosts"]);
    const next = (Array.isArray(st?.hiddenMediaHosts) ? st.hiddenMediaHosts : []).filter(
      (entry) => !hostMatchesList(host, [entry])
    );
    await chrome.storage.local.set({ hiddenMediaHosts: next });
    const bar = document.getElementById("unhideSiteBar");
    if (bar) bar.hidden = true;
    const chkWidget = document.getElementById("chkSiteWidget");
    if (chkWidget) chkWidget.checked = true;
    showToast(`${t("action.unhideSite")} (${host})`, "ok");
  } catch (_) {}
});

chrome.storage?.onChanged?.addListener((changes, area) => {
  if (area === "local" && changes.hiddenMediaHosts) {
    syncActiveTabControls();
  }
});

chrome.runtime.onMessage.addListener((msg) => {
  if (msg?.type === "jobs_updated" && Array.isArray(msg.jobs)) {
    hostState.connected = true;
    hostState.jobs = msg.jobs;
    renderJobs();
  } else if (msg?.type === "settings_updated" && msg.settings) {
    hostState.settings = msg.settings;
    if (settingsDirty) renderSettingsMeta();
    else renderSettings();
  } else if (msg?.type === "host_disconnected") {
    hostState.connected = false;
    hostState.error = msg.error || null;
    renderHeader();
  } else if (msg?.type === "detected_media_updated" && msg.tabId === currentTabId) {
    renderDetectedMedia();
  } else if (msg?.type === "tab_speed_updated" && msg.tabId === currentTabId && Number.isFinite(Number(msg.speed))) {
    tabSpeed = Number(msg.speed);
    if (!speedOptOut && speedManualOverride === undefined && UI.clampDownloadSpeed(tabSpeed) !== null) {
      document.getElementById("chkPopupApplySpeed").checked = true;
    }
    renderPopupSpeedBar();
  }
});

chrome.tabs?.onUpdated?.addListener((tabId, changeInfo, tab) => {
  if (tabId !== currentTabId) return;
  if (changeInfo.url && !samePageUrl(changeInfo.url, currentTabUrl)) {
    currentTabUrl = changeInfo.url;
    currentTabTitle = (tab?.title || "").replace(/\s*-\s*YouTube\s*$/i, "").trim() || currentTabUrl;
    document.getElementById("pageTitle").textContent = currentTabTitle || t("label.noPage");
    document.getElementById("pageUrl").textContent = currentTabUrl || "—";
    lastProbeData = null;
    lastPlaylistData = null;
    probeSeq++;
    const box = document.getElementById("probeResults");
    if (box) {
      box.hidden = true;
      box.innerHTML = "";
    }
    if (audioBoostThrottleTimer) {
      clearTimeout(audioBoostThrottleTimer);
      audioBoostThrottleTimer = null;
    }
    audioBoostGain = 100;
    audioBoostVoiceEq = false;
    popupClipSegments = [];
    const clipStartEl = document.getElementById("popupClipStart");
    const clipEndEl = document.getElementById("popupClipEnd");
    if (clipStartEl) clipStartEl.value = "";
    if (clipEndEl) clipEndEl.value = "";
    renderPopupClipSegments();
    updateClipChip();
    syncActiveTabControls();
    if (/^https?:\/\//i.test(currentTabUrl)) {
      renderDetectedMedia();
      refreshTabAudioBoost();
    } else {
      const dBox = document.getElementById("detectedMediaBox");
      if (dBox) {
        dBox.hidden = true;
        dBox.innerHTML = "";
      }
    }
  } else if (changeInfo.title && tab?.title) {
    currentTabTitle = tab.title.replace(/\s*-\s*YouTube\s*$/i, "").trim() || currentTabUrl;
    document.getElementById("pageTitle").textContent = currentTabTitle || t("label.noPage");
  }
});

init();
