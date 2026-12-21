const VIEW_PARAM = new URLSearchParams(location.search).get("view");
const IS_SIDEPANEL =
  VIEW_PARAM === "sidepanel" || (VIEW_PARAM !== "window" && window.innerWidth <= 620);
if (IS_SIDEPANEL) {
  document.documentElement.dataset.view = "sidepanel";
}

const UI = window.YtdlpUI;
const t = (key, vars) => UI.t(key, vars);

let hostState = {
  connected: false,
  tools: null,
  settings: {},
  jobs: [],
  error: null,
};

let activeFilter = "all";
let searchQuery = "";
let idmBusy = false;
let thumbBusy = false;
let batchBusy = false;
const copyingJobIds = new Set();
const stoppingLiveIds = new Set();
const aiSubJobIds = new Set();
const VALID_WHISPER_MODELS = new Set(["tiny", "base", "small", "medium", "large-v3-turbo"]);
const VALID_WHISPER_LANG_RE = /^(?:auto|[a-z]{2,3})$/;
function normalizeWhisperLang(val) {
  const l = String(val || "auto").trim().toLowerCase();
  return VALID_WHISPER_LANG_RE.test(l) ? l : "auto";
}
let pendingDuplicateRetry = null;
let activeSpecialToast = null;
let draftFolderRules = [];
const MAX_FOLDER_RULES = 30;
let settingsDirty = false;
let probeSeq = 0;
let plSeq = 0;
let lastScannedPlaylistUrl = "";
let lastMgrProbe = null;
let lastMgrPlaylist = null;
let lastMgrPlClickIdx = null;
let lastMgrJobsStructSig = "";
let mgrToastTimer = null;
let presetDirty = false;
let mgrClipSegments = [];
const MAX_CLIP_SEGMENTS = 25;
const RATE_PRESETS = new Set(["", "500K", "1M", "2M", "5M", "10M"]);

function stripUrlHash(raw) {
  if (UI?.stripNonRouteHash) return UI.stripNonRouteHash(raw);
  if (typeof raw !== "string") return "";
  const idx = raw.indexOf("#");
  if (idx < 0) return raw;
  const frag = raw.slice(idx + 1);
  if (frag.startsWith("/") || frag.startsWith("!/")) return raw;
  return raw.slice(0, idx);
}

function supportsIdmManager() {
  if (hostState.tools && typeof hostState.tools.supports_idm === "boolean") {
    return hostState.tools.supports_idm;
  }
  return UI?.supportsIdmDefault ? UI.supportsIdmDefault() : false;
}

function upsertJobInState(job) {
  if (!job?.id) return;
  const prev = (hostState.jobs || []).find((j) => j.id === job.id);
  if (prev && Number(job.rev || 0) > 0 && Number(prev.rev || 0) > Number(job.rev || 0)) {
    return;
  }
  hostState.jobs = [job, ...(hostState.jobs || []).filter((j) => j.id !== job.id)];
}

async function findMatchingOpenTab(rawUrl) {
  const cleanTarget = stripUrlHash(rawUrl || "");
  if (!cleanTarget || !chrome.tabs?.query) return null;
  return new Promise((resolve) => {
    try {
      chrome.tabs.query({}, (tabs) => {
        if (chrome.runtime?.lastError || !Array.isArray(tabs)) {
          resolve(null);
          return;
        }
        const hit =
          tabs.find((tb) => tb?.active && tb?.url && stripUrlHash(tb.url) === cleanTarget) ||
          tabs.find((tb) => tb?.url && stripUrlHash(tb.url) === cleanTarget);
        if (!hit) {
          resolve(null);
          return;
        }
        resolve({
          tabId: hit.id,
          url: hit.url,
          title: (hit.title || "").replace(/\s*-\s*YouTube\s*$/i, "").trim(),
        });
      });
    } catch (_) {
      resolve(null);
    }
  });
}

function formatExactSec(sec) {
  const n = Math.max(0, Number(sec || 0));
  return String(Math.round(n * 100) / 100);
}

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

async function copyTextToClipboard(text) {
  const str = String(text || "");
  if (!str) return false;
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(str);
      return true;
    }
  } catch (_) {}
  const prevFocus = document.activeElement;
  let ta = null;
  try {
    ta = document.createElement("textarea");
    ta.value = str;
    ta.setAttribute("readonly", "");
    ta.style.cssText =
      "position:fixed;left:-9999px;top:-9999px;opacity:0;user-select:text;-webkit-user-select:text;";
    document.body.appendChild(ta);
    try {
      ta.focus({ preventScroll: true });
    } catch (_) {}
    ta.select();
    try {
      ta.setSelectionRange(0, str.length);
    } catch (_) {}
    const ok = document.execCommand("copy");
    return Boolean(ok);
  } catch (_) {
    return false;
  } finally {
    if (ta) ta.remove();
    try {
      if (prevFocus && typeof prevFocus.focus === "function") {
        prevFocus.focus({ preventScroll: true });
      }
    } catch (_) {}
  }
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

async function queryBestActiveHttpTab() {
  if (!chrome.tabs?.query) return null;
  const queryTabs = (opts) =>
    new Promise((resolve) => {
      try {
        chrome.tabs.query(opts, (tabs) => {
          if (chrome.runtime?.lastError || !Array.isArray(tabs)) {
            resolve([]);
            return;
          }
          resolve(tabs);
        });
      } catch (_) {
        resolve([]);
      }
    });

  const primaryOpts = IS_SIDEPANEL
    ? { active: true, currentWindow: true }
    : { active: true, lastFocusedWindow: true };
  const primaryTabs = await queryTabs(primaryOpts);
  const directHit = primaryTabs.find((tb) => /^https?:\/\//i.test(tb?.url || ""));
  if (directHit) return directHit;

  const allTabs = await queryTabs({});
  const candidates = allTabs
    .filter((tb) => /^https?:\/\//i.test(tb?.url || ""))
    .sort((a, b) => {
      const diff = Number(b.lastAccessed || 0) - Number(a.lastAccessed || 0);
      if (diff !== 0) return diff;
      return (b.active ? 1 : 0) - (a.active ? 1 : 0);
    });
  return candidates[0] || null;
}

function showToast(text, kind = "ok") {
  const el = document.getElementById("mgrToast");
  if (!el) return;
  pendingDuplicateRetry = null;
  activeSpecialToast = null;
  el.textContent = UI?.translateHostMessage ? UI.translateHostMessage(text) : text;
  el.className = `toast ${kind}`;
  el.hidden = false;
  if (mgrToastTimer) {
    clearTimeout(mgrToastTimer);
    mgrToastTimer = null;
  }
  if (kind !== "err") {
    mgrToastTimer = setTimeout(() => {
      el.hidden = true;
      mgrToastTimer = null;
    }, 6500);
  }
}

function showDuplicateToast(res, dlPayload, preserveTimer = false) {
  const el = document.getElementById("mgrToast");
  if (!el) return;
  pendingDuplicateRetry = { ...dlPayload, force_duplicate: true };
  activeSpecialToast = { kind: "duplicate", res, dlPayload };
  if (!preserveTimer && mgrToastTimer) {
    clearTimeout(mgrToastTimer);
    mgrToastTimer = null;
  }
  const existingId = res.existing_job?.id ? String(res.existing_job.id) : "";
  const canOpenExisting = res.duplicate_reason === "completed" && Boolean(existingId);
  const dupLabel = res.existing_job?.filename || res.existing_job?.title || dlPayload?.title || dlPayload?.url || "";
  const msgKey = res.duplicate_reason === "completed" ? "toast.dupCompleted" : "toast.dupActive";
  const msgText = t(msgKey, { file: dupLabel, title: dupLabel, name: dupLabel });

  el.className = "toast warn toast-with-actions";
  el.innerHTML =
    `<span class="toast-msg">${escapeHtml(msgText)}</span>` +
    `<span class="toast-actions">` +
    (canOpenExisting
      ? `<button type="button" class="btn small" id="btnMgrDupOpen">${escapeHtml(t("action.openFile"))}</button>`
      : "") +
    `<button type="button" class="btn small primary" id="btnMgrDupForce">${escapeHtml(t("action.downloadAnyway"))}</button>` +
    `</span>`;
  el.hidden = false;

  document.getElementById("btnMgrDupOpen")?.addEventListener("click", async () => {
    const openRes = await sendMsg({ action: "open_file", job_id: existingId });
    if (!openRes?.ok) {
      showToast(openRes?.error || t("toast.openFileErr"), "err");
    }
  });

  document.getElementById("btnMgrDupForce")?.addEventListener("click", async (ev) => {
    const retryPayload = pendingDuplicateRetry;
    if (!retryPayload) return;
    const forceBtn = ev.currentTarget;
    if (forceBtn) forceBtn.disabled = true;
    pendingDuplicateRetry = null;
    showToast(t("toast.starting"), "ok");
    const forceRes = await sendMsg(retryPayload);
    if (forceRes.ok && (forceRes.job || Array.isArray(forceRes.jobs))) {
      if (Array.isArray(forceRes.jobs)) {
        for (const j of forceRes.jobs) upsertJobInState(j);
      }
      if (forceRes.job) upsertJobInState(forceRes.job);
      renderJobs();
      showToast(t("toast.started"), "ok");
    } else {
      showToast(forceRes.error || t("toast.startErr"), "err");
    }
  });

  if (!preserveTimer) {
    mgrToastTimer = setTimeout(() => {
      el.hidden = true;
      pendingDuplicateRetry = null;
      activeSpecialToast = null;
      mgrToastTimer = null;
    }, 15000);
  }
}

function showMissingWhisperToast(installCmd, preserveTimer = false) {
  const el = document.getElementById("mgrToast");
  if (!el) return;
  pendingDuplicateRetry = null;
  if (!preserveTimer && mgrToastTimer) {
    clearTimeout(mgrToastTimer);
    mgrToastTimer = null;
  }
  const cmd =
    String(installCmd || hostState.tools?.whisper_install_cmd || "pip install faster-whisper").trim() ||
    "pip install faster-whisper";
  activeSpecialToast = { kind: "missing_whisper", installCmd: cmd };
  const msgText = t("toast.aiSubsMissing", { cmd });
  el.className = "toast warn toast-with-actions";
  el.innerHTML =
    `<span class="toast-msg">${escapeHtml(msgText)}</span>` +
    `<span class="toast-actions">` +
    `<button type="button" class="btn small primary" id="btnMgrDupCopyCmd">${UI.icon("copy", 12)}<span>${escapeHtml(t("action.copyCmd"))}</span></button>` +
    `</span>`;
  el.hidden = false;

  document.getElementById("btnMgrDupCopyCmd")?.addEventListener("click", async () => {
    const copied = await copyTextToClipboard(cmd);
    if (copied) {
      showToast(t("toast.cmdCopied"), "ok");
    } else {
      showToast(t("toast.copyFileErr"), "err");
    }
  });

  if (!preserveTimer) {
    mgrToastTimer = setTimeout(() => {
      el.hidden = true;
      activeSpecialToast = null;
      mgrToastTimer = null;
    }, 15000);
  }
}

async function dispatchManagerDownload(dlPayload) {
  showToast(t("toast.starting"), "ok");
  const res = await sendMsg(dlPayload);
  if (res.ok && res.duplicate) {
    showDuplicateToast(res, dlPayload);
  } else if (res.ok && (res.job || Array.isArray(res.jobs))) {
    if (Array.isArray(res.jobs)) {
      for (const j of res.jobs) upsertJobInState(j);
    }
    if (res.job) upsertJobInState(res.job);
    renderJobs();
    showToast(t("toast.started"), "ok");
  } else {
    showToast(res.error || t("toast.startErr"), "err");
  }
}

function renderStaticIcons() {
  const popoutBtn = document.getElementById("mgrBtnPopout");
  if (popoutBtn) {
    popoutBtn.innerHTML = UI.icon("external", 15);
    popoutBtn.hidden = !IS_SIDEPANEL;
  }
  const themeBtn = document.getElementById("mgrBtnTheme");
  if (themeBtn) {
    const isDark = UI.getTheme() === "dark";
    themeBtn.innerHTML = UI.renderThemeIcon(UI.getTheme());
    themeBtn.setAttribute("aria-pressed", isDark ? "true" : "false");
    themeBtn.title = t(isDark ? "action.themeLight" : "action.themeDark");
  }
  const langBtn = document.getElementById("mgrBtnLang");
  if (langBtn) {
    langBtn.textContent = t("action.langTarget");
    langBtn.title = t("action.langTitle");
  }
  document.getElementById("iconMgrSettings").innerHTML = UI.icon("settings", 13);
  document.getElementById("iconMgrDl").innerHTML = UI.icon("download", 14);
  document.getElementById("iconMgrProbe").innerHTML = UI.icon("sliders", 13);
  const thumbIco = document.getElementById("iconMgrThumb");
  if (thumbIco) thumbIco.innerHTML = UI.icon("image", 13);
  document.getElementById("iconMgrIdm").innerHTML = UI.icon("bolt", 13);
  document.getElementById("iconMgrClip").innerHTML = UI.icon("scissors", 13);
  document.getElementById("iconMgrBatch").innerHTML = UI.icon("list", 13);
  document.getElementById("iconMgrFolder").innerHTML = UI.icon("folder", 14);
  document.getElementById("iconMgrSearch").innerHTML = UI.icon("search", 13);
}

function applyTranslations() {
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
  const connsSel = document.getElementById("cfgAriaConns");
  if (connsSel) {
    for (const opt of connsSel.options) {
      opt.textContent = t("set.connsUnit", { n: opt.value });
    }
  }
  document.title = `${t("manager.title")} — ${t("app.name")}`;
  renderMgrClipSegments();
  renderFolderRules();
  syncMgrClipControls();
  renderStaticIcons();
}

function getManagerDownloadSpeed() {
  const spd = UI.clampDownloadSpeed(document.getElementById("mgrSpeedSelect")?.value);
  return spd === null ? undefined : spd;
}

function renderSpeedSettingsForm() {
  const sp = UI.getSpeedPrefs();
  document.getElementById("cfgSpeedEnabled").checked = sp.enabled !== false;
  document.getElementById("cfgSpeedBadge").checked = Boolean(sp.showBadge);
  document.getElementById("cfgSpeedHotkeys").checked = sp.hotkeysEnabled !== false;
  document.getElementById("cfgSpeedRemember").checked = Boolean(sp.remember);
  document.getElementById("cfgSpeedHold").checked = sp.holdSpeedEnabled !== false;
  const lblHold = document.getElementById("lblMgrHoldSpeed");
  if (lblHold) {
    lblHold.textContent = t("speed.hold", {
      key: String(sp.holdKey || "h").toUpperCase(),
      rate: UI.formatSpeedLabel(sp.holdRate || 2),
    });
  }
  const legendEl = document.getElementById("mgrHotkeyLegend");
  if (legendEl && UI.formatHotkeyLegend) {
    legendEl.textContent = UI.formatHotkeyLegend(sp);
  }
  document.getElementById("cfgSpeedStep").value = String(sp.step || 0.1);
  document.getElementById("cfgSpeedPreferred").value = String(sp.preferred || 1.5);
  document.getElementById("cfgSpeedHoldRate").value = String(sp.holdRate || 2);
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

function getEffectiveMgrClipSections() {
  const list = mgrClipSegments.map((seg) => ({ start: seg.start, end: seg.end }));
  const curStart = document.getElementById("mgrClipStart")?.value.trim() || "";
  const curEnd = document.getElementById("mgrClipEnd")?.value.trim() || "";
  if (curStart || curEnd) {
    list.push({ start: curStart || (mgrClipSegments.length > 0 ? "0:00" : ""), end: curEnd });
  }
  return list;
}

function renderMgrClipSegments() {
  const box = document.getElementById("mgrClipSegments");
  if (!box) return;
  if (!mgrClipSegments.length) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  box.hidden = false;
  const removeLabel = escapeHtml(t("clip.removeSegment"));
  box.innerHTML = mgrClipSegments
    .map(
      (seg, idx) =>
        `<span class="clip-seg-chip tabular">` +
        `<span>#${idx + 1} ${escapeHtml(seg.start)}–${escapeHtml(seg.end)}</span>` +
        `<button type="button" class="clip-seg-del" data-seg-idx="${idx}" title="${removeLabel}" aria-label="${removeLabel}">×</button>` +
        `</span>`
    )
    .join("");
}

function syncMgrClipControls() {
  const isGif = document.getElementById("mgrPresetSelect")?.value === "clip_gif";
  const splitChk = document.getElementById("mgrSplitChapters");
  if (splitChk) {
    if (isGif && splitChk.checked) splitChk.checked = false;
    splitChk.disabled = isGif;
  }
  const splitOn = Boolean(splitChk?.checked);
  const addBtn = document.getElementById("mgrBtnAddClip");
  if (addBtn) {
    addBtn.disabled = splitOn;
  }
  const effectiveCount = getEffectiveMgrClipSections().length;
  const mergeWrap = document.getElementById("mgrClipMergeWrap");
  if (mergeWrap) {
    mergeWrap.hidden = effectiveCount < 2;
  }
  const mergeClipsChk = document.getElementById("mgrMergeClips");
  if (mergeClipsChk) {
    if (isGif && (mgrClipSegments.length >= 2 || effectiveCount >= 2)) {
      mergeClipsChk.checked = true;
      mergeClipsChk.disabled = true;
    } else {
      mergeClipsChk.disabled = splitOn;
    }
  }
  updateClipChip();
}

function buildMgrClipPayload(preset, splitChapters) {
  if (splitChapters) {
    return { section_start: "", section_end: "" };
  }
  const curStart = document.getElementById("mgrClipStart")?.value.trim() || "";
  const curEnd = document.getElementById("mgrClipEnd")?.value.trim() || "";
  const effectiveSections = mgrClipSegments.map((seg) => ({
    start: canonicalizeClipTime(seg.start) ?? seg.start,
    end: canonicalizeClipTime(seg.end) ?? seg.end,
  }));
  if (curStart || curEnd) {
    if (effectiveSections.length >= MAX_CLIP_SEGMENTS) {
      showToast(t("toast.clipMax"), "warn");
      return null;
    }
    let sTok = null;
    let eTok = null;
    if (curStart) {
      sTok = parseClipTimeToken(curStart);
      if (!sTok) {
        showToast(t("clip.badRange"), "warn");
        return null;
      }
    }
    if (curEnd) {
      eTok = parseClipTimeToken(curEnd);
      if (!eTok) {
        showToast(t("clip.badRange"), "warn");
        return null;
      }
      const sSec = sTok ? sTok.seconds : 0;
      if (!(eTok.seconds > sSec + 0.05)) {
        showToast(t("clip.badRange"), "warn");
        return null;
      }
    }
    const sCanon = sTok ? sTok.canonical : (effectiveSections.length > 0 ? "0:00" : "");
    const eCanon = eTok ? eTok.canonical : "";
    effectiveSections.push({ start: sCanon, end: eCanon });
  }
  if (effectiveSections.length > 1) {
    const mergeChk = document.getElementById("mgrMergeClips");
    return {
      section_start: "",
      section_end: "",
      sections: effectiveSections.slice(0, MAX_CLIP_SEGMENTS),
      merge_clips: preset === "clip_gif" ? true : Boolean(mergeChk ? mergeChk.checked : true),
    };
  }
  if (effectiveSections.length === 1) {
    return {
      section_start: effectiveSections[0].start,
      section_end: effectiveSections[0].end,
    };
  }
  return { section_start: "", section_end: "" };
}

function updateClipChip() {
  const sc = Boolean(document.getElementById("mgrSplitChapters")?.checked);
  const spd = getManagerDownloadSpeed();
  const chip = document.getElementById("mgrClipChip");
  if (!chip) return;
  const effectiveSections = getEffectiveMgrClipSections();
  const effectiveCount = effectiveSections.length;
  const parts = [];
  if (sc) {
    parts.push("Ch");
  } else if (effectiveCount >= 2) {
    parts.push(t("clip.countChip", { count: effectiveCount }));
  } else if (effectiveCount === 1) {
    const only = effectiveSections[0];
    const sDisp = (only.start && parseClipTimeToken(only.start)?.canonical) || only.start || "0:00";
    const eDisp = (only.end && parseClipTimeToken(only.end)?.canonical) || only.end || t("label.clipToEnd");
    parts.push(`${sDisp}–${eDisp}`);
  }
  if (spd) parts.push(`${UI.formatSpeedLabel(spd)}x`);
  if (parts.length) {
    chip.textContent = parts.join(" · ");
    chip.hidden = false;
  } else {
    chip.textContent = "";
    chip.hidden = true;
  }
}

function renderTopbar() {
  const sum = document.getElementById("mgrHostSummary");
  const pill = document.getElementById("mgrBtnHealth");
  const lbl = document.getElementById("mgrHealthLabel");
  const pop = document.getElementById("mgrHealthPopover");
  const toolInfo = hostState.tools;

  const supportsIdm = supportsIdmManager();
  const idmTopBtn = document.getElementById("mgrBtnSendIdm");
  if (idmTopBtn) idmTopBtn.hidden = !supportsIdm;

  pill.classList.remove("ready", "limited", "offline");
  if (!hostState.connected || !toolInfo) {
    pill.classList.add("offline");
    lbl.textContent = t("health.offline");
    sum.textContent = hostState.error || t("health.offlineSub");
    pop.innerHTML = `<div class="health-pop-row"><span>${escapeHtml(hostState.error || t("health.offlineSub"))}</span></div>`;
  } else {
    const allReady = Boolean(toolInfo.yt_dlp && toolInfo.ffmpeg && toolInfo.aria2c && (!supportsIdm || toolInfo.idm));
    pill.classList.add(allReady ? "ready" : "limited");
    lbl.textContent = t(allReady ? "health.ready" : "health.limited");
    sum.textContent = allReady
      ? t("health.readySub", { ver: toolInfo.yt_dlp_version || "OK" })
      : t("health.limitedSub");

    const rows = [
      ["yt-dlp", Boolean(toolInfo.yt_dlp), toolInfo.yt_dlp_version || t("health.notInstalled")],
      ["aria2c", Boolean(toolInfo.aria2c), toolInfo.aria2c_version || t("health.notInstalled")],
      ["ffmpeg", Boolean(toolInfo.ffmpeg), toolInfo.ffmpeg ? t("health.installed") : t("health.notFound")],
      ...(toolInfo.hw_encoder ? [["GPU H.264", true, toolInfo.hw_encoder]] : []),
      ...(toolInfo.deno ? [["deno", true, toolInfo.deno_version || t("health.installed")]] : []),
      ...(supportsIdm ? [["IDM", Boolean(toolInfo.idm), toolInfo.idm_path ? t("health.installed") : t("health.notFound")]] : []),
    ];
    const whisperReady = Boolean(toolInfo.whisper || toolInfo.whisper_backend);
    const whisperCmd = String(toolInfo.whisper_install_cmd || "pip install faster-whisper").trim();
    const whisperRowHtml = whisperReady
      ? `
          <div class="health-pop-row">
            <b>${escapeHtml(t("health.whisper"))}</b>
            <span class="health-tag ok">${escapeHtml(t("health.whisperReady", { backend: toolInfo.whisper_backend || "Whisper" }))}</span>
          </div>
        `
      : `
          <div class="health-pop-row health-pop-stack">
            <div class="health-pop-line">
              <b>${escapeHtml(t("health.whisper"))}</b>
              <span class="health-pop-right">
                <span class="health-tag miss">${escapeHtml(t("health.whisperMissing"))}</span>
                <button type="button" class="btn small health-pop-copy" id="btnMgrCopyWhisperCmd" title="${escapeHtml(whisperCmd)}" data-cmd="${escapeHtml(whisperCmd)}">${UI.icon("copy", 11)}<span>${escapeHtml(t("action.copyCmd"))}</span></button>
              </span>
            </div>
            ${whisperCmd ? `<code class="health-cmd-preview" title="${escapeHtml(whisperCmd)}">${escapeHtml(whisperCmd)}</code>` : ""}
          </div>
        `;
    pop.innerHTML =
      rows
        .map(
          ([name, ok, detail]) => `
            <div class="health-pop-row">
              <b>${escapeHtml(name)}</b>
              <span class="health-tag ${ok ? "ok" : "miss"}">${escapeHtml(detail)}</span>
            </div>
          `
        )
        .join("") + whisperRowHtml;
  }

  const dlDir = hostState.settings?.download_dir || t("label.defaultDownloads");
  const dirEl = document.getElementById("mgrDownloadDir");
  dirEl.textContent = dlDir;
  dirEl.title = dlDir;
}

function syncRateInputs(rateVal) {
  const presetEl = document.getElementById("cfgRatePreset");
  const customEl = document.getElementById("cfgRateCustom");
  const val = String(rateVal || "").trim().toUpperCase();
  if (RATE_PRESETS.has(val)) {
    presetEl.value = val;
    customEl.value = "";
    customEl.hidden = true;
  } else {
    presetEl.value = "custom";
    customEl.value = val;
    customEl.hidden = false;
  }
}

function formatTimeSec(sec) {
  const n = Math.max(0, Math.floor(Number(sec || 0)));
  const h = Math.floor(n / 3600);
  const m = Math.floor((n % 3600) / 60);
  const s = n % 60;
  const pad = (v) => String(v).padStart(2, "0");
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}

function syncCategoryInputs() {
  const on = Boolean(document.getElementById("cfgCategoryDirs")?.checked);
  const grid = document.getElementById("mgrCategoryGrid");
  if (grid) {
    grid.classList.toggle("category-disabled", !on);
    grid.querySelectorAll("input, button").forEach((el) => {
      el.disabled = !on;
    });
  }
}

function normalizeFolderRuleDomain(raw) {
  let d = String(raw || "").trim().toLowerCase();
  if (!d) return "";
  if (/^https?:\/\//i.test(d)) {
    try {
      d = new URL(d).hostname.toLowerCase();
    } catch (_) {
      return "";
    }
  } else {
    d = d.split(/[/?#]/)[0];
  }
  d = d.replace(/^\*\./, "").replace(/^\.+|\.+$/g, "").replace(/^www\./, "");
  if (!d || d.length > 120 || !/^[a-z0-9.-]+$/.test(d) || !d.includes(".")) return "";
  if (d.startsWith("-") || d.endsWith("-") || d.includes("..")) return "";
  return d;
}

function normalizeFolderRuleSubdir(raw) {
  let s = String(raw || "").trim();
  if (!s) return "";
  s = s.replace(/\\/g, "/").replace(/^\/+|\/+$/g, "");
  if (!s || s.length > 80) return "";
  const parts = s.split("/").map((p) => p.trim()).filter(Boolean);
  if (!parts.length) return "";
  for (const p of parts) {
    if (p === "." || p === ".." || /[<>:"|?*\x00-\x1f]/.test(p)) return "";
  }
  return parts.join("/");
}

function normalizeFolderRules(raw) {
  if (!Array.isArray(raw)) return [];
  const out = [];
  const seen = new Set();
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const domain = normalizeFolderRuleDomain(item.domain);
    const subdir = normalizeFolderRuleSubdir(item.subdir);
    if (!domain || !subdir || seen.has(domain)) continue;
    seen.add(domain);
    out.push({ domain, subdir });
    if (out.length >= MAX_FOLDER_RULES) break;
  }
  return out;
}

function syncFolderRulesVisibility() {
  const on = Boolean(document.getElementById("cfgSmartRouting")?.checked);
  const box = document.getElementById("mgrFolderRulesBox");
  if (!box) return;
  box.hidden = !on;
  box.classList.toggle("rules-disabled", !on);
  box.querySelectorAll("input, button").forEach((el) => {
    el.disabled = !on;
  });
}

function renderFolderRules() {
  const list = document.getElementById("mgrFolderRulesList");
  if (!list) return;
  if (!draftFolderRules.length) {
    list.hidden = true;
    list.innerHTML = "";
    return;
  }
  list.hidden = false;
  const removeLabel = escapeHtml(t("action.removeRule"));
  list.innerHTML = draftFolderRules
    .map(
      (rule, idx) =>
        `<span class="rule-chip">` +
        `<span class="rule-chip-txt" title="${escapeHtml(`${rule.domain} -> ${rule.subdir}`)}">${escapeHtml(rule.domain)} → ${escapeHtml(rule.subdir)}</span>` +
        `<button type="button" class="rule-chip-del" data-rule-idx="${idx}" title="${removeLabel}" aria-label="${removeLabel}">×</button>` +
        `</span>`
    )
    .join("");
}

function collectManagerSettings() {
  const rateSel = document.getElementById("cfgRatePreset").value;
  const rateVal = rateSel === "custom" ? document.getElementById("cfgRateCustom").value.trim() : rateSel;
  const cleanDir = (id) => {
    const raw = document.getElementById(id).value.replace(/[\r\n]+/g, "");
    return raw.trim() ? raw : "";
  };
  return {
    download_dir: cleanDir("cfgDownloadDir"),
    video_dir: cleanDir("cfgVideoDir"),
    audio_dir: cleanDir("cfgAudioDir"),
    use_category_dirs: document.getElementById("cfgCategoryDirs").checked,
    conflict_policy: document.getElementById("cfgConflictPolicy").value,
    sponsorblock_mode: document.getElementById("cfgSponsorBlock").value,
    max_concurrent: Number(document.getElementById("cfgMaxConcurrent").value || 2),
    rate_limit: rateVal,
    aria2c_connections: Number(document.getElementById("cfgAriaConns").value || 16),
    default_preset: document.getElementById("cfgDefaultPreset").value,
    filename_template: document.getElementById("cfgTemplate").value,
    use_aria2c: document.getElementById("cfgUseAria2").checked,
    embed_thumbnail: document.getElementById("cfgEmbedThumb").checked,
    use_browser_cookies: document.getElementById("cfgBrowserCookies").checked,
    show_yt_button: document.getElementById("cfgShowYtBtn").checked,
    show_media_button: document.getElementById("cfgShowMediaBtn").checked,
    quiet_yt_button: document.getElementById("cfgQuietYtBtn").checked,
    embed_subs: document.getElementById("cfgEmbedSubs").checked,
    save_subs_file: document.getElementById("cfgSaveSubsFile").checked,
    auto_ai_subs: Boolean(document.getElementById("cfgAutoAiSubs")?.checked),
    whisper_model: (() => {
      const m = String(document.getElementById("cfgWhisperModel")?.value || "small").trim();
      return VALID_WHISPER_MODELS.has(m) ? m : "small";
    })(),
    whisper_lang: normalizeWhisperLang(document.getElementById("cfgWhisperLang")?.value),
    force_cfr: document.getElementById("cfgForceCfr").checked,
    notify_on_complete: document.getElementById("cfgNotify").checked,
    duplicate_guard: document.getElementById("cfgDuplicateGuard").checked,
    smart_folder_routing: document.getElementById("cfgSmartRouting").checked,
    folder_rules: normalizeFolderRules(draftFolderRules),
    loudnorm_lufs: document.getElementById("cfgLoudnorm").checked,
    trim_silence: document.getElementById("cfgTrimSilence").checked,
  };
}

function sanitizeImportedSettings(raw) {
  const src = raw && typeof raw === "object" ? { ...raw } : {};
  if (src.duplicate_guard !== undefined) src.duplicate_guard = Boolean(src.duplicate_guard);
  if (src.smart_folder_routing !== undefined) src.smart_folder_routing = Boolean(src.smart_folder_routing);
  if (src.folder_rules !== undefined) src.folder_rules = normalizeFolderRules(src.folder_rules);
  if (src.loudnorm_lufs !== undefined) src.loudnorm_lufs = Boolean(src.loudnorm_lufs);
  if (src.trim_silence !== undefined) src.trim_silence = Boolean(src.trim_silence);
  if (src.auto_ai_subs !== undefined) src.auto_ai_subs = Boolean(src.auto_ai_subs);
  if (src.whisper_model !== undefined) {
    const m = String(src.whisper_model || "").trim();
    src.whisper_model = VALID_WHISPER_MODELS.has(m) ? m : "small";
  }
  if (src.whisper_lang !== undefined) {
    src.whisper_lang = normalizeWhisperLang(src.whisper_lang);
  }
  return src;
}

function renderSettingsMeta() {
  const s = hostState.settings || {};
  const recent = Array.isArray(s.recent_dirs) ? s.recent_dirs : [];
  const box = document.getElementById("mgrRecentDirs");
  if (!box) return;
  box.innerHTML = recent
    .map((d) => {
      const cls = d === s.download_dir ? "dir-chip active" : "dir-chip";
      return `<button type="button" class="${cls}" data-recent-dir="${escapeHtml(d)}" title="${escapeHtml(d)}">${escapeHtml(d)}</button>`;
    })
    .join("");
}

function syncMgrMergeForPreset() {
  const isGif = document.getElementById("mgrPresetSelect")?.value === "clip_gif";
  for (const [chkId, delWrapId, titleId, numWrapId] of [
    ["mgrBatchMerge", "mgrBatchDeleteWrap", "mgrBatchMergeTitle", null],
    ["mgrPlMerge", "mgrPlDeleteWrap", "mgrPlMergeTitle", "mgrPlNumberWrap"],
  ]) {
    const chk = document.getElementById(chkId);
    if (!chk) continue;
    if (isGif && chk.checked) {
      chk.checked = false;
      const delWrap = document.getElementById(delWrapId);
      const titleInp = document.getElementById(titleId);
      if (delWrap) delWrap.hidden = true;
      if (titleInp) titleInp.hidden = true;
      if (numWrapId) {
        const numWrap = document.getElementById(numWrapId);
        if (numWrap) numWrap.hidden = false;
      }
    }
    chk.disabled = isGif;
  }
  const idmBtn = document.getElementById("mgrBtnSendIdm");
  if (idmBtn) idmBtn.disabled = idmBusy || isGif;
  syncMgrClipControls();
}

function renderSettingsForm() {
  const s = hostState.settings || {};
  document.getElementById("cfgMaxConcurrent").value = s.max_concurrent ?? 2;
  syncRateInputs(s.rate_limit || "");
  document.getElementById("cfgAriaConns").value = String(s.aria2c_connections ?? 16);
  document.getElementById("cfgDefaultPreset").value = s.default_preset || "best_mp4";
  if (!presetDirty) {
    document.getElementById("mgrPresetSelect").value = s.default_preset || "best_mp4";
  }
  document.getElementById("cfgTemplate").value = s.filename_template || "title_id";
  document.getElementById("cfgConflictPolicy").value = s.conflict_policy || "rename";
  document.getElementById("cfgSponsorBlock").value = s.sponsorblock_mode || "off";
  document.getElementById("cfgDownloadDir").value = s.download_dir || "";
  document.getElementById("cfgVideoDir").value = s.video_dir || "";
  document.getElementById("cfgAudioDir").value = s.audio_dir || "";
  document.getElementById("cfgUseAria2").checked = s.use_aria2c !== false;
  document.getElementById("cfgCategoryDirs").checked = Boolean(s.use_category_dirs);
  document.getElementById("cfgEmbedThumb").checked = s.embed_thumbnail !== false;
  document.getElementById("cfgBrowserCookies").checked = Boolean(s.use_browser_cookies);
  document.getElementById("cfgShowYtBtn").checked = s.show_yt_button !== false;
  document.getElementById("cfgShowMediaBtn").checked = s.show_media_button !== false;
  document.getElementById("cfgQuietYtBtn").checked = s.quiet_yt_button !== false;
  document.getElementById("cfgEmbedSubs").checked = Boolean(s.embed_subs);
  document.getElementById("cfgSaveSubsFile").checked = Boolean(s.save_subs_file);
  const autoAiSubsEl = document.getElementById("cfgAutoAiSubs");
  if (autoAiSubsEl) autoAiSubsEl.checked = Boolean(s.auto_ai_subs);
  const whisperModelEl = document.getElementById("cfgWhisperModel");
  if (whisperModelEl) {
    const m = String(s.whisper_model || "small").trim();
    whisperModelEl.value = VALID_WHISPER_MODELS.has(m) ? m : "small";
  }
  const whisperLangEl = document.getElementById("cfgWhisperLang");
  if (whisperLangEl) {
    const l = normalizeWhisperLang(s.whisper_lang);
    const hasLang = Array.from(whisperLangEl.options).some((opt) => opt.value === l);
    whisperLangEl.value = hasLang ? l : "auto";
  }
  document.getElementById("cfgForceCfr").checked = Boolean(s.force_cfr);
  document.getElementById("cfgNotify").checked = s.notify_on_complete !== false;
  document.getElementById("cfgDuplicateGuard").checked = s.duplicate_guard !== false;
  document.getElementById("cfgSmartRouting").checked = Boolean(s.smart_folder_routing);
  document.getElementById("cfgLoudnorm").checked = Boolean(s.loudnorm_lufs);
  document.getElementById("cfgTrimSilence").checked = Boolean(s.trim_silence);
  draftFolderRules = normalizeFolderRules(s.folder_rules);
  syncMgrMergeForPreset();
  syncCategoryInputs();
  syncFolderRulesVisibility();
  renderFolderRules();
  renderSettingsMeta();
}

function matchesFilter(job, filter) {
  if (filter === "active") return job.status === "running" || job.status === "queued";
  if (filter === "paused") return job.status === "paused";
  if (filter === "completed") return job.status === "completed";
  if (filter === "stopped") return job.status === "failed" || job.status === "cancelled";
  return true;
}

function isAiSubEligible(j) {
  return Boolean(
    j &&
    j.status === "completed" &&
    j.final_file &&
    j.preset !== "clip_gif" &&
    j.preset !== "ai_subtitles" &&
    !/\.srt$/i.test(String(j.filename || j.final_file || ""))
  );
}

function renderJobs() {
  const jobs = hostState.jobs || [];
  for (const sid of stoppingLiveIds) {
    const job = jobs.find((item) => String(item.id) === sid);
    if (!job || job.status !== "running") {
      stoppingLiveIds.delete(sid);
    }
  }
  const counts = {
    all: jobs.length,
    active: jobs.filter((j) => matchesFilter(j, "active")).length,
    paused: jobs.filter((j) => matchesFilter(j, "paused")).length,
    completed: jobs.filter((j) => matchesFilter(j, "completed")).length,
    stopped: jobs.filter((j) => matchesFilter(j, "stopped")).length,
  };
  for (const [k, v] of Object.entries(counts)) {
    const el = document.querySelector(`.cnt[data-cnt="${k}"]`);
    if (el) el.textContent = String(v);
  }

  const q = searchQuery.trim().toLowerCase();
  const filtered = jobs.filter((j) => {
    if (!matchesFilter(j, activeFilter)) return false;
    if (!q) return true;
    const hay = `${j.filename || ""} ${j.title || ""} ${j.url || ""}`.toLowerCase();
    return hay.includes(q);
  });

  const list = document.getElementById("mgrJobsList");
  if (!filtered.length) {
    lastMgrJobsStructSig = "";
    const emptyKey = jobs.length === 0 && activeFilter === "all" && !q ? "label.noJobs" : "label.noFilteredJobs";
    list.innerHTML = `<div class="empty">${escapeHtml(t(emptyKey))}</div>`;
    return;
  }

  const structSig = `${UI.getLocale()}|${filtered.map((j) => `${j.id}:${j.status}:${Boolean(j?.is_live)}:${stoppingLiveIds.has(String(j.id))}:${Boolean(j.final_file || j.filename)}:${isAiSubEligible(j)}:${aiSubJobIds.has(j.id) || aiSubJobIds.has(String(j.id))}`).join("|")}`;
  if (structSig === lastMgrJobsStructSig && list.querySelectorAll(".job-card[data-job-id]").length === filtered.length) {
    for (const j of filtered) {
      const card = list.querySelector(`.job-card[data-job-id="${CSS.escape(String(j.id))}"]`);
      if (!card) continue;
      const pct = Math.max(0, Math.min(100, Number(j.progress || 0))).toFixed(1);
      const dispName = j.filename || j.title || "";
      const nameEl = card.querySelector(".job-name");
      if (nameEl && nameEl.textContent !== dispName) {
        nameEl.textContent = dispName;
        nameEl.title = dispName;
      }
      const urlEl = card.querySelector(".job-url");
      if (urlEl && urlEl.textContent !== (j.url || "")) urlEl.textContent = j.url || "";
      const stEl = card.querySelector("[data-job-status]");
      if (stEl) stEl.textContent = UI.formatJobStatus(j);
      const engLbl = UI?.translateHostMessage ? UI.translateHostMessage(j.engine || "") : j.engine;
      const meta = [j.preset, engLbl, j.speed, j.eta ? `ETA ${j.eta}` : "", j.total_size].filter(Boolean).join(" · ");
      const statsEl = card.querySelector("[data-job-stats]");
      if (statsEl) statsEl.textContent = meta ? `${meta} · ${pct}%` : `${pct}%`;
      const fillEl = card.querySelector(".bar > div");
      if (fillEl) fillEl.style.width = `${pct}%`;
    }
    return;
  }
  lastMgrJobsStructSig = structSig;

  list.innerHTML = filtered
    .map((j) => {
      const pct = Math.max(0, Math.min(100, Number(j.progress || 0))).toFixed(1);
      const st = j.status || "queued";
      const isLive = Boolean(j?.is_live);
      const isActive = st === "running" || st === "queued";
      const isPaused = st === "paused";
      const isDone = st === "completed";
      const isStopped = st === "failed" || st === "cancelled";

      const btns = [];
      if (isActive) {
        if (st === "running" && isLive) {
          btns.push(
            `<button class="btn small warn" data-act="stop-live" data-id="${escapeHtml(j.id)}" title="${escapeHtml(t("action.stopSaveLiveTitle"))}"${stoppingLiveIds.has(String(j.id)) ? " disabled" : ""}>${escapeHtml(t("action.stopSaveLive"))}</button>`
          );
        }
        btns.push(`<button class="btn small warn" data-act="pause" data-id="${escapeHtml(j.id)}">${escapeHtml(t("action.pause"))}</button>`);
        btns.push(`<button class="btn small danger-outline" data-act="cancel" data-id="${escapeHtml(j.id)}">${escapeHtml(t("action.cancel"))}</button>`);
      } else if (isPaused) {
        btns.push(`<button class="btn small success" data-act="resume" data-id="${escapeHtml(j.id)}">${escapeHtml(t("action.resume"))}</button>`);
        btns.push(`<button class="btn small danger-outline" data-act="cancel" data-id="${escapeHtml(j.id)}">${escapeHtml(t("action.cancel"))}</button>`);
        btns.push(`<button class="btn small ghost" data-act="remove" data-id="${escapeHtml(j.id)}">${escapeHtml(t("action.remove"))}</button>`);
      } else if (isDone) {
        btns.push(`<button class="btn small primary" data-act="open-file" data-id="${escapeHtml(j.id)}" title="${escapeHtml(t("action.openFileTitle"))}">${escapeHtml(t("action.openFile"))}</button>`);
        if (j.final_file || j.filename) {
          const copyDis = copyingJobIds.has(String(j.id)) ? " disabled" : "";
          btns.push(`<button class="btn small" data-act="copy-file" data-id="${escapeHtml(j.id)}" title="${escapeHtml(t("action.copyFileTitle"))}"${copyDis}>${escapeHtml(t("action.copyFile"))}</button>`);
        }
        if (isAiSubEligible(j)) {
          const aiDis = aiSubJobIds.has(j.id) || aiSubJobIds.has(String(j.id)) ? " disabled" : "";
          btns.push(`<button type="button" class="btn small" data-action="ai_sub" data-id="${escapeHtml(j.id)}" title="${escapeHtml(t("action.aiSubsTitle"))}"${aiDis}>${UI.icon("subtitles", 13)}<span>${escapeHtml(t("action.aiSubs"))}</span></button>`);
        }
        btns.push(`<button class="btn small" data-act="open" data-id="${escapeHtml(j.id)}">${escapeHtml(t("action.openFolder"))}</button>`);
        btns.push(`<button class="btn small ghost" data-act="remove" data-id="${escapeHtml(j.id)}">${escapeHtml(t("action.remove"))}</button>`);
      } else if (isStopped) {
        btns.push(`<button class="btn small success" data-act="retry" data-id="${escapeHtml(j.id)}">${escapeHtml(t("action.retry"))}</button>`);
        btns.push(`<button class="btn small ghost" data-act="remove" data-id="${escapeHtml(j.id)}">${escapeHtml(t("action.remove"))}</button>`);
      }

      const engLbl = UI?.translateHostMessage ? UI.translateHostMessage(j.engine || "") : j.engine;
      const meta = [j.preset, engLbl, j.speed, j.eta ? `ETA ${j.eta}` : "", j.total_size]
        .filter(Boolean)
        .join(" · ");

      return `
        <div class="job-card ${escapeHtml(st)}" data-job-id="${escapeHtml(j.id)}">
          <div class="job-top">
            <div>
              <div class="job-name" title="${escapeHtml(j.filename || j.title)}">${escapeHtml(j.filename || j.title)}</div>
              <div class="job-url">${escapeHtml(j.url)}</div>
            </div>
            <div class="job-actions">${btns.join("")}</div>
          </div>
          <div class="job-stats">
            <span data-job-status>${escapeHtml(UI.formatJobStatus(j))}</span>
            <span class="tabular" data-job-stats>${escapeHtml(meta ? `${meta} · ${pct}%` : `${pct}%`)}</span>
          </div>
          <div class="bar"><div style="width:${pct}%"></div></div>
        </div>
      `;
    })
    .join("");
}

function renderProbeBox(probedUrl, d) {
  const box = document.getElementById("mgrProbeBox");
  if (!box || !d) return;
  const supportsIdm = supportsIdmManager();
  const resolvedUrl = d.resolved_url || probedUrl;
  const resolvedReferer = d.resolved_referer || probedUrl;
  const baseTitle = d.title || probedUrl;
  const vRows = (d.video_formats || []).map((f) => {
    const extStr = String(f.ext || "MEDIA").toUpperCase();
    const badge =
      f.has_audio === true
        ? `<span class="badge ok">${escapeHtml(t("label.hasAudio"))}</span>`
        : f.has_audio === false
        ? `<span class="badge warn">${escapeHtml(t("label.videoOnly"))}</span>`
        : `<span class="badge ok">${escapeHtml(extStr)}</span>`;
    const sz = f.size_text ? ` · ${escapeHtml(f.size_text)}` : "";
    const idmDis = idmBusy || f.idm_compatible === false ? "disabled" : "";
    const targetUrl = f.target_url || resolvedUrl;
    const targetRef = f.referer || resolvedReferer;
    const isDirect = f.is_direct_detected ? "1" : "0";
    const rowTitle = isDirect === "1" && f.label && !/^Stream #\d+$/i.test(String(f.label)) ? f.label : baseTitle;
    return `
      <div class="fmt-row">
        <div class="fmt-lbl" title="${escapeHtml(f.label)}">${escapeHtml(f.label)} <small class="tabular">${escapeHtml(extStr)}${sz}</small>${badge}</div>
        <div style="display:flex;gap:4px;flex-shrink:0">
          <button class="btn small primary" data-p="dl" data-url="${escapeHtml(targetUrl)}" data-referer="${escapeHtml(targetRef)}" data-direct="${isDirect}" data-audio="${f.is_audio ? "1" : "0"}" data-fmt="${escapeHtml(f.format_id)}" data-title="${escapeHtml(rowTitle)}">${escapeHtml(t("action.download"))}</button>
          ${supportsIdm ? `<button class="btn small idm" data-p="idm" data-url="${escapeHtml(targetUrl)}" data-referer="${escapeHtml(targetRef)}" data-direct="${isDirect}" data-fmt="${escapeHtml(f.format_id)}" data-title="${escapeHtml(rowTitle)}" ${idmDis}>IDM</button>` : ""}
        </div>
      </div>
    `;
  });
  const aRows = (d.audio_formats || []).map((f) => {
    const extStr = String(f.ext || "").toUpperCase();
    const sz = f.size_text ? ` · ${escapeHtml(f.size_text)}` : "";
    const idmDis = idmBusy || f.idm_compatible === false ? "disabled" : "";
    const targetUrl = f.target_url || resolvedUrl;
    const targetRef = f.referer || resolvedReferer;
    const isDirect = f.is_direct_detected ? "1" : "0";
    const rowTitle = isDirect === "1" && f.label && !/^Stream #\d+$/i.test(String(f.label)) ? f.label : baseTitle;
    return `
      <div class="fmt-row">
        <div class="fmt-lbl" title="${escapeHtml(f.label)}">${escapeHtml(f.label)} <small class="tabular">${isDirect === "1" ? escapeHtml(extStr) : ""}${sz}</small><span class="badge audio">${escapeHtml(t("label.audioBadge"))}</span></div>
        <div style="display:flex;gap:4px;flex-shrink:0">
          <button class="btn small primary" data-p="dl-raw" data-url="${escapeHtml(targetUrl)}" data-referer="${escapeHtml(targetRef)}" data-direct="${isDirect}" data-audio="1" data-fmt="${escapeHtml(f.format_id)}" data-title="${escapeHtml(rowTitle)}">${escapeHtml(t("action.download"))}</button>
          ${supportsIdm ? `<button class="btn small idm" data-p="idm" data-url="${escapeHtml(targetUrl)}" data-referer="${escapeHtml(targetRef)}" data-direct="${isDirect}" data-fmt="${escapeHtml(f.format_id)}" data-title="${escapeHtml(rowTitle)}" ${idmDis}>IDM</button>` : ""}
        </div>
      </div>
    `;
  });
  const chRows = (d.chapters || []).length
    ? [
        `<div class="probe-section-head"><span>${escapeHtml(t("label.chapters", { count: d.chapters.length }))}</span><button class="btn small" data-p="split-chap" data-url="${escapeHtml(resolvedUrl)}" data-referer="${escapeHtml(resolvedReferer)}" data-title="${escapeHtml(baseTitle)}">${escapeHtml(t("action.splitChapters"))}</button></div>`,
        ...d.chapters.map((ch) => {
          const st = formatTimeSec(ch.start_time);
          const et = formatTimeSec(ch.end_time);
          const stRaw = formatExactSec(ch.start_time);
          const etRaw = formatExactSec(ch.end_time);
          return `
            <div class="fmt-row">
              <div class="fmt-lbl tabular">${escapeHtml(ch.index)}. ${escapeHtml(ch.title)} <small>${st}–${et}</small></div>
              <button class="btn small primary" data-p="dl-chap" data-url="${escapeHtml(resolvedUrl)}" data-referer="${escapeHtml(resolvedReferer)}" data-start="${stRaw}" data-end="${etRaw}" data-range-label="${st}–${et}" data-title="${escapeHtml(`${baseTitle} - ${ch.title}`)}">${escapeHtml(t("action.download"))}</button>
            </div>
          `;
        }),
      ]
    : [];
  box.innerHTML = [...vRows, ...aRows, ...chRows].join("") || `<div class="empty">${escapeHtml(t("label.noFormats"))}</div>`;
}

function updateMgrPlaylistCount() {
  const allChks = Array.from(document.querySelectorAll("#mgrPlaylistList .pl-chk"));
  const checkedCount = allChks.filter((c) => c.checked).length;
  const dlBtn = document.getElementById("mgrBtnPlDownload");
  if (dlBtn && !dlBtn.hidden) {
    dlBtn.textContent = t("action.downloadSelectedCount", { count: checkedCount, total: allChks.length });
    dlBtn.disabled = batchBusy || checkedCount === 0;
  }
}

function renderMgrPlaylistEntries(data, uncheckedIdx = null) {
  const listEl = document.getElementById("mgrPlaylistList");
  if (!listEl || !data?.entries?.length) return;
  lastMgrPlClickIdx = null;
  const entries = data.entries.slice(0, 200);
  const fq = (document.getElementById("mgrPlFilter")?.value || "").trim().toLowerCase();
  listEl.innerHTML = entries
    .map((it, idx) => {
      const checkedAttr = uncheckedIdx && uncheckedIdx.has(idx) ? "" : "checked";
      const hiddenAttr = fq && !`#${idx + 1} ${it.title || ""}`.toLowerCase().includes(fq) ? "hidden" : "";
      return `
      <label class="pl-row" ${hiddenAttr}>
        <input type="checkbox" class="pl-chk" ${checkedAttr} data-idx="${idx}" data-url="${escapeHtml(it.url)}" data-title="${escapeHtml(it.title)}" />
        <span class="tabular">#${idx + 1}</span>
        <span class="pl-title" title="${escapeHtml(`${it.title}\n${it.url}`)}">${escapeHtml(it.title)}</span>
        <span class="pl-dur tabular">${it.duration ? escapeHtml(formatTimeSec(it.duration)) : ""}</span>
      </label>
    `;
    })
    .join("");
  const filterInp = document.getElementById("mgrPlFilter");
  if (filterInp) filterInp.hidden = entries.length < 6;
  document.getElementById("mgrPlMergeBox").hidden = false;
  document.getElementById("mgrBtnPlCopy").hidden = false;
  document.getElementById("mgrBtnPlSelectAll").hidden = false;
  document.getElementById("mgrBtnPlClearAll").hidden = false;
  document.getElementById("mgrBtnPlDownload").hidden = false;
  updateMgrPlaylistCount();
}

async function init() {
  await UI.ready();
  applyTranslations();

  const autoTabPromise = IS_SIDEPANEL ? queryBestActiveHttpTab() : Promise.resolve(null);
  const st = await sendMsg({ action: "get_state" });
  hostState = {
    connected: Boolean(st.ok && st.connected),
    tools: st.tools || null,
    settings: st.settings || {},
    jobs: st.jobs || [],
    error: st.error || st.lastError || null,
  };
  renderTopbar();
  renderSettingsForm();
  renderSpeedSettingsForm();
  renderJobs();
  if (IS_SIDEPANEL) {
    const pick = await autoTabPromise;
    const urlInp = document.getElementById("mgrUrlInput");
    if (pick?.url && urlInp && !urlInp.value.trim()) {
      urlInp.value = pick.url;
    }
  }
  if (!hostState.connected) {
    showToast(t("toast.hostOffline", { err: hostState.error || "host", installer: UI.getInstallerHint?.() || "install_host.ps1" }), "err");
  }
}

UI.subscribe(() => {
  applyTranslations();
  renderTopbar();
  renderSpeedSettingsForm();
  renderJobs();
  if (lastMgrProbe) renderProbeBox(lastMgrProbe.url, lastMgrProbe.data);
  if (lastMgrPlaylist) updateMgrPlaylistCount();
  const toastEl = document.getElementById("mgrToast");
  if (toastEl && !toastEl.hidden && activeSpecialToast) {
    if (activeSpecialToast.kind === "missing_whisper") {
      showMissingWhisperToast(activeSpecialToast.installCmd, true);
    } else if (activeSpecialToast.kind === "duplicate") {
      showDuplicateToast(activeSpecialToast.res, activeSpecialToast.dlPayload, true);
    }
  }
});

UI.subscribeSpeedPrefs?.(() => {
  renderSpeedSettingsForm();
});

document.getElementById("mgrBtnPopout")?.addEventListener("click", () => {
  sendMsg({ action: "open_manager" });
});

document.getElementById("mgrBtnTheme").addEventListener("click", () => {
  UI.toggleTheme();
});

document.getElementById("mgrBtnLang").addEventListener("click", () => {
  UI.toggleLocale();
});

document.getElementById("mgrBtnHealth").addEventListener("click", (e) => {
  e.stopPropagation();
  const pop = document.getElementById("mgrHealthPopover");
  const open = pop.hidden;
  pop.hidden = !open;
  e.currentTarget.setAttribute("aria-expanded", open ? "true" : "false");
});

document.getElementById("mgrHealthPopover")?.addEventListener("click", async (e) => {
  const copyBtn = e.target.closest("#btnMgrCopyWhisperCmd");
  if (!copyBtn) return;
  const cmd = copyBtn.dataset.cmd || hostState.tools?.whisper_install_cmd || "pip install faster-whisper";
  const copied = await copyTextToClipboard(cmd);
  if (copied) {
    showToast(t("toast.cmdCopied"), "ok");
  } else {
    showToast(t("toast.copyFileErr"), "err");
  }
});

document.addEventListener("click", (e) => {
  const pop = document.getElementById("mgrHealthPopover");
  const btn = document.getElementById("mgrBtnHealth");
  if (pop && !pop.hidden && !pop.contains(e.target) && e.target !== btn && !btn.contains(e.target)) {
    pop.hidden = true;
    btn.setAttribute("aria-expanded", "false");
  }
});

document.getElementById("mgrBtnToggleCustom").addEventListener("click", (e) => {
  const drawer = document.getElementById("mgrCustomDrawer");
  const open = drawer.hidden;
  drawer.hidden = !open;
  e.currentTarget.setAttribute("aria-expanded", open ? "true" : "false");
});

document.getElementById("mgrBtnToggleClip").addEventListener("click", (e) => {
  const bar = document.getElementById("mgrClipBar");
  const open = bar.hidden;
  bar.hidden = !open;
  e.currentTarget.setAttribute("aria-expanded", open ? "true" : "false");
});

document.getElementById("mgrClipStart").addEventListener("input", syncMgrClipControls);
document.getElementById("mgrClipEnd").addEventListener("input", syncMgrClipControls);
document.getElementById("mgrSplitChapters").addEventListener("change", syncMgrClipControls);
document.getElementById("mgrSpeedSelect")?.addEventListener("change", updateClipChip);

document.getElementById("mgrClipStart").addEventListener("keydown", (e) => {
  if (e.key !== "Enter") return;
  e.preventDefault();
  const endInp = document.getElementById("mgrClipEnd");
  if (endInp && !endInp.value.trim()) {
    endInp.focus();
    return;
  }
  const addBtn = document.getElementById("mgrBtnAddClip");
  if (addBtn && !addBtn.disabled) addBtn.click();
});

document.getElementById("mgrClipEnd").addEventListener("keydown", (e) => {
  if (e.key !== "Enter") return;
  e.preventDefault();
  const addBtn = document.getElementById("mgrBtnAddClip");
  if (addBtn && !addBtn.disabled) addBtn.click();
});

document.getElementById("mgrBtnAddClip")?.addEventListener("click", () => {
  const splitChk = document.getElementById("mgrSplitChapters");
  if (splitChk?.checked) {
    splitChk.checked = false;
  }
  if (mgrClipSegments.length >= MAX_CLIP_SEGMENTS) {
    showToast(t("toast.clipMax"), "warn");
    return;
  }
  const startInp = document.getElementById("mgrClipStart");
  const endInp = document.getElementById("mgrClipEnd");
  const rawStart = startInp?.value.trim() || "";
  const rawEnd = endInp?.value.trim() || "";
  if (!rawEnd) {
    showToast(t("toast.clipNeedEnd"), "warn");
    endInp?.focus();
    return;
  }
  const startTok = parseClipTimeToken(rawStart || "0:00");
  const endTok = parseClipTimeToken(rawEnd);
  if (!startTok || !endTok || !(endTok.seconds > startTok.seconds + 0.05)) {
    showToast(t("clip.badRange"), "warn");
    return;
  }
  mgrClipSegments.push({ start: startTok.canonical, end: endTok.canonical });
  if (startInp) startInp.value = "";
  if (endInp) endInp.value = "";
  renderMgrClipSegments();
  syncMgrClipControls();
  startInp?.focus();
});

document.getElementById("mgrClipSegments")?.addEventListener("click", (e) => {
  const delBtn = e.target.closest("button.clip-seg-del");
  if (!delBtn) return;
  const idx = Number(delBtn.dataset.segIdx);
  if (Number.isInteger(idx) && idx >= 0 && idx < mgrClipSegments.length) {
    mgrClipSegments.splice(idx, 1);
    renderMgrClipSegments();
    syncMgrClipControls();
  }
});

document.getElementById("mgrBtnClearClip")?.addEventListener("click", () => {
  mgrClipSegments = [];
  const startInp = document.getElementById("mgrClipStart");
  const endInp = document.getElementById("mgrClipEnd");
  if (startInp) startInp.value = "";
  if (endInp) endInp.value = "";
  renderMgrClipSegments();
  syncMgrClipControls();
});

for (const [id, key] of [
  ["cfgSpeedEnabled", "enabled"],
  ["cfgSpeedBadge", "showBadge"],
  ["cfgSpeedHotkeys", "hotkeysEnabled"],
  ["cfgSpeedRemember", "remember"],
  ["cfgSpeedHold", "holdSpeedEnabled"],
]) {
  document.getElementById(id)?.addEventListener("change", (e) => {
    UI.saveSpeedPrefs({ [key]: e.target.checked });
  });
}

document.getElementById("cfgSpeedStep")?.addEventListener("change", (e) => {
  const v = Number(e.target.value);
  if (Number.isFinite(v)) UI.saveSpeedPrefs({ step: v });
});

document.getElementById("cfgSpeedPreferred")?.addEventListener("change", (e) => {
  const v = Number(e.target.value);
  if (Number.isFinite(v)) UI.saveSpeedPrefs({ preferred: v });
});

document.getElementById("cfgSpeedHoldRate")?.addEventListener("change", (e) => {
  const v = Number(e.target.value);
  if (Number.isFinite(v)) UI.saveSpeedPrefs({ holdRate: v });
});
document.getElementById("mgrPresetSelect").addEventListener("change", () => {
  presetDirty = true;
  syncMgrMergeForPreset();
});

document.getElementById("cfgRatePreset").addEventListener("change", (e) => {
  document.getElementById("cfgRateCustom").hidden = e.target.value !== "custom";
});

async function browseTarget(targetKey, triggerBtn) {
  if (triggerBtn) triggerBtn.disabled = true;
  const res = await sendMsg({
    action: "browse_folder",
    target: targetKey,
    initial_dir: hostState.settings?.[targetKey] || hostState.settings?.download_dir || "",
    notify: false,
  });
  if (triggerBtn) triggerBtn.disabled = false;
  if (res.ok && res.selected && res.settings) {
    hostState.settings = res.settings;
    renderTopbar();
    if (settingsDirty) {
      const inpId =
        targetKey === "video_dir"
          ? "cfgVideoDir"
          : targetKey === "audio_dir"
          ? "cfgAudioDir"
          : "cfgDownloadDir";
      const inp = document.getElementById(inpId);
      if (inp && res.settings[targetKey] !== undefined) inp.value = res.settings[targetKey] || "";
      renderSettingsMeta();
    } else {
      renderSettingsForm();
    }
    showToast(t("toast.dirSaved", { dir: res.download_dir }), "ok");
  } else if (!res.ok) {
    showToast(res.error || t("toast.browseErr"), "err");
  }
}

document.getElementById("mgrBtnBrowse").addEventListener("click", (e) => browseTarget("download_dir", e.currentTarget));
document.getElementById("cfgBtnBrowse").addEventListener("click", (e) => browseTarget("download_dir", e.currentTarget));
document.getElementById("cfgBtnBrowseVideo").addEventListener("click", (e) => browseTarget("video_dir", e.currentTarget));
document.getElementById("cfgBtnBrowseAudio").addEventListener("click", (e) => browseTarget("audio_dir", e.currentTarget));

document.getElementById("cfgCategoryDirs")?.addEventListener("change", syncCategoryInputs);
document.getElementById("cfgSmartRouting")?.addEventListener("change", syncFolderRulesVisibility);

function addDraftFolderRule() {
  const domainInp = document.getElementById("inpRuleDomain");
  const subdirInp = document.getElementById("inpRuleSubdir");
  const domain = normalizeFolderRuleDomain(domainInp?.value || "");
  const subdir = normalizeFolderRuleSubdir(subdirInp?.value || "");
  if (!domain || !subdir) {
    showToast(t("toast.ruleInvalid"), "warn");
    return;
  }
  const existingIdx = draftFolderRules.findIndex((r) => r.domain === domain);
  if (existingIdx < 0 && draftFolderRules.length >= MAX_FOLDER_RULES) {
    showToast(t("toast.ruleLimit"), "warn");
    return;
  }
  if (existingIdx >= 0) {
    draftFolderRules[existingIdx] = { domain, subdir };
  } else {
    draftFolderRules.push({ domain, subdir });
  }
  if (domainInp) domainInp.value = "";
  if (subdirInp) subdirInp.value = "";
  settingsDirty = true;
  renderFolderRules();
  domainInp?.focus();
}

document.getElementById("btnAddFolderRule")?.addEventListener("click", addDraftFolderRule);

document.getElementById("inpRuleDomain")?.addEventListener("keydown", (e) => {
  if (e.key !== "Enter") return;
  e.preventDefault();
  const subdirInp = document.getElementById("inpRuleSubdir");
  if (subdirInp && !subdirInp.value.trim()) {
    subdirInp.focus();
    return;
  }
  addDraftFolderRule();
});

document.getElementById("inpRuleSubdir")?.addEventListener("keydown", (e) => {
  if (e.key !== "Enter") return;
  e.preventDefault();
  addDraftFolderRule();
});

document.getElementById("mgrFolderRulesList")?.addEventListener("click", (e) => {
  const delBtn = e.target.closest("button.rule-chip-del[data-rule-idx]");
  if (!delBtn || delBtn.disabled) return;
  const idx = Number(delBtn.dataset.ruleIdx);
  if (Number.isInteger(idx) && idx >= 0 && idx < draftFolderRules.length) {
    draftFolderRules.splice(idx, 1);
    settingsDirty = true;
    renderFolderRules();
  }
});

document.getElementById("mgrCustomDrawer")?.addEventListener("input", () => {
  settingsDirty = true;
});
document.getElementById("mgrCustomDrawer")?.addEventListener("change", (e) => {
  const id = e.target?.id || "";
  if (id && !id.startsWith("cfgSpeed") && id !== "mgrImportFile") {
    settingsDirty = true;
  }
});

document.getElementById("mgrBtnOpenDir").addEventListener("click", async () => {
  const res = await sendMsg({ action: "open_folder" });
  if (!res.ok && res.error) showToast(res.error, "err");
});

document.getElementById("mgrRecentDirs").addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-recent-dir]");
  if (!btn) return;
  const res = await sendMsg({
    action: "update_settings",
    settings: { download_dir: btn.dataset.recentDir },
  });
  if (res.ok && res.settings) {
    hostState.settings = res.settings;
    renderTopbar();
    if (settingsDirty) {
      const inp = document.getElementById("cfgDownloadDir");
      if (inp) inp.value = res.settings.download_dir || "";
      renderSettingsMeta();
    } else {
      renderSettingsForm();
    }
    showToast(t("toast.dirSaved", { dir: res.settings.download_dir }), "ok");
  }
});

document.getElementById("mgrBtnSaveSettings").addEventListener("click", async () => {
  const settings = collectManagerSettings();
  const res = await sendMsg({ action: "update_settings", settings });
  if (res.ok && res.settings) {
    settingsDirty = false;
    hostState.settings = res.settings;
    renderTopbar();
    renderSettingsForm();
    showToast(t("toast.settingsSaved"), "ok");
  } else {
    showToast(res.error || t("toast.settingsErr"), "err");
  }
});

document.getElementById("mgrBtnExportCfg").addEventListener("click", async () => {
  let hiddenMediaHosts = [];
  try {
    const st = await chrome.storage.local.get(["hiddenMediaHosts"]);
    if (Array.isArray(st?.hiddenMediaHosts)) hiddenMediaHosts = st.hiddenMediaHosts;
  } catch (_) {}
  const exportPayload = {
    version: 2,
    settings: { ...(hostState.settings || {}), ...collectManagerSettings() },
    ui: {
      theme: UI.getTheme(),
      locale: UI.getLocale(),
    },
    speedPrefs: UI.getSpeedPrefs(),
    hiddenMediaHosts,
  };
  const blob = new Blob([JSON.stringify(exportPayload, null, 2)], { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "ytdlp-bridge-settings-v2.json";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
  showToast(t("toast.exported"), "ok");
});

document.getElementById("mgrBtnImportCfg").addEventListener("click", () => {
  document.getElementById("mgrImportFile").click();
});

document.getElementById("mgrImportFile").addEventListener("change", async (e) => {
  const file = e.target.files?.[0];
  e.target.value = "";
  if (!file) return;
  try {
    const parsed = JSON.parse(await file.text());
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      showToast(t("toast.importBad"), "err");
      return;
    }
    const isV2 = parsed.version === 2 && parsed.settings && typeof parsed.settings === "object";
    const hostSettingsPayload = sanitizeImportedSettings(isV2 ? parsed.settings : parsed);
    const res = await sendMsg({ action: "import_settings", settings: hostSettingsPayload });
    if (res.ok && res.settings) {
      if (isV2) {
        if (parsed.ui?.theme === "light" || parsed.ui?.theme === "dark") await UI.setTheme(parsed.ui.theme);
        if (parsed.ui?.locale === "en" || parsed.ui?.locale === "vi") await UI.setLocale(parsed.ui.locale);
        if (parsed.speedPrefs && typeof parsed.speedPrefs === "object") await UI.saveSpeedPrefs(parsed.speedPrefs);
        if (Array.isArray(parsed.hiddenMediaHosts)) {
          try { await chrome.storage.local.set({ hiddenMediaHosts: parsed.hiddenMediaHosts.slice(0, 500) }); } catch (_) {}
        }
      }
      settingsDirty = false;
      hostState.settings = res.settings;
      renderTopbar();
      renderSettingsForm();
      renderSpeedSettingsForm();
      showToast(t("toast.imported"), "ok");
    } else {
      showToast(res.error || t("toast.importBad"), "err");
    }
  } catch (err) {
    showToast(`${t("toast.importBad")}: ${err.message}`, "err");
  }
});

document.getElementById("mgrBtnUpdateYtdlp").addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true;
  btn.textContent = t("toast.updatingYtdlp");
  const res = await sendMsg({ action: "update_ytdlp" });
  btn.disabled = false;
  btn.textContent = t("action.updateYtdlp");
  if (res.ok) {
    if (res.tools) hostState.tools = res.tools;
    renderTopbar();
    showToast(res.data?.message || t("toast.updatedYtdlp"), "ok");
  } else {
    showToast(res.error || t("toast.updateFailed"), "err");
  }
});

document.getElementById("mgrBtnUseActiveTab")?.addEventListener("click", async () => {
  const pick = await queryBestActiveHttpTab();
  if (!pick) {
    showToast(t("toast.invalidUrl"), "warn");
    return;
  }
  const inp = document.getElementById("mgrUrlInput");
  if (inp) {
    inp.value = pick.url;
    inp.focus();
  }
  showToast(t("toast.activeTabLoaded"), "ok");
});

document.getElementById("mgrUrlInput").addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    document.getElementById("mgrBtnDownload")?.click();
  }
});

document.getElementById("mgrUrlInput").addEventListener("paste", (e) => {
  const txt = e.clipboardData?.getData("text") || "";
  const urlLines = txt
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter((l) => /^https?:\/\//i.test(l));
  if (urlLines.length >= 2) {
    e.preventDefault();
    const box = document.getElementById("mgrBatchBox");
    if (box && box.hidden) {
      box.hidden = false;
      document.getElementById("mgrBtnToggleBatch")?.setAttribute("aria-expanded", "true");
    }
    document.getElementById("btnTabBatchUrls")?.click();
    const ta = document.getElementById("mgrBatchTextarea");
    if (ta) {
      ta.value = ta.value.trim() ? `${ta.value.trim()}\n${urlLines.join("\n")}` : urlLines.join("\n");
      ta.focus();
    }
  }
});

document.getElementById("mgrBtnDownload").addEventListener("click", async () => {
  const url = document.getElementById("mgrUrlInput").value.trim();
  const preset = document.getElementById("mgrPresetSelect").value;
  const split_chapters = preset !== "clip_gif" && document.getElementById("mgrSplitChapters").checked;
  if (!/^https?:\/\//i.test(url)) {
    showToast(t("toast.invalidUrl"), "err");
    return;
  }
  const clipPayload = buildMgrClipPayload(preset, split_chapters);
  if (!clipPayload) return;
  const openTab = await findMatchingOpenTab(url);
  await dispatchManagerDownload({
    action: "start_download",
    url,
    page_url: openTab?.url || url,
    tab_id: openTab?.tabId ?? undefined,
    title: openTab?.title || "",
    preset,
    ...clipPayload,
    split_chapters,
    playback_speed: getManagerDownloadSpeed(),
  });
});

document.getElementById("mgrBtnToggleBatch").addEventListener("click", (e) => {
  const box = document.getElementById("mgrBatchBox");
  const open = box.hidden;
  box.hidden = !open;
  e.currentTarget.setAttribute("aria-expanded", open ? "true" : "false");
});

document.getElementById("btnTabBatchUrls").addEventListener("click", () => {
  document.getElementById("panelBatchUrls").hidden = false;
  document.getElementById("panelPlaylist").hidden = true;
  document.getElementById("btnTabBatchUrls").className = "btn small primary";
  document.getElementById("btnTabPlaylist").className = "btn small ghost";
});

document.getElementById("btnTabPlaylist").addEventListener("click", () => {
  document.getElementById("panelBatchUrls").hidden = true;
  document.getElementById("panelPlaylist").hidden = false;
  document.getElementById("btnTabBatchUrls").className = "btn small ghost";
  document.getElementById("btnTabPlaylist").className = "btn small primary";
});

document.getElementById("mgrBatchMerge").addEventListener("change", (e) => {
  const on = e.target.checked;
  document.getElementById("mgrBatchDeleteWrap").hidden = !on;
  document.getElementById("mgrBatchMergeTitle").hidden = !on;
});

document.getElementById("mgrPlMerge").addEventListener("change", (e) => {
  const on = e.target.checked;
  document.getElementById("mgrPlDeleteWrap").hidden = !on;
  document.getElementById("mgrPlMergeTitle").hidden = !on;
  document.getElementById("mgrPlNumberWrap").hidden = on;
});

document.getElementById("mgrBtnStartBatch").addEventListener("click", async (e) => {
  if (batchBusy) return;
  const raw = document.getElementById("mgrBatchTextarea").value || "";
  const lines = raw.split(/\r?\n/).map((l) => l.trim()).filter((l) => /^https?:\/\//i.test(l));
  if (!lines.length) {
    showToast(t("toast.noBatchUrls"), "err");
    return;
  }
  const btn = e.currentTarget;
  const preset = document.getElementById("mgrPresetSelect").value;
  const mergePlaylist = preset !== "clip_gif" && document.getElementById("mgrBatchMerge").checked;
  const deleteSources = document.getElementById("mgrBatchDeleteSrc").checked;
  const mergeTitle = document.getElementById("mgrBatchMergeTitle").value.trim();
  batchBusy = true;
  btn.disabled = true;
  try {
    const res = await sendMsg({
      action: "start_batch",
      items: lines,
      preset,
      merge_playlist: mergePlaylist,
      number_playlist: false,
      delete_sources_after_merge: deleteSources,
      merge_title: mergeTitle,
      playback_speed: getManagerDownloadSpeed(),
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
    btn.disabled = false;
  }
});

document.getElementById("mgrBtnScanPlaylist").addEventListener("click", async (e) => {
  const url = document.getElementById("mgrUrlInput").value.trim();
  if (!/^https?:\/\//i.test(url)) {
    showToast(t("toast.invalidUrl"), "err");
    return;
  }
  const reqId = ++plSeq;
  const btn = e.currentTarget;
  const listEl = document.getElementById("mgrPlaylistList");
  const filterInp = document.getElementById("mgrPlFilter");
  if (filterInp) {
    filterInp.value = "";
    filterInp.hidden = true;
  }
  btn.disabled = true;
  listEl.innerHTML = `<div class="empty">${escapeHtml(t("label.probingPlaylist"))}</div>`;
  const openTab = await findMatchingOpenTab(url);
  const res = await sendMsg({
    action: "probe_playlist",
    url,
    tab_id: openTab?.tabId ?? undefined,
    referer: openTab?.url || url,
  });
  if (reqId !== plSeq) return;
  btn.disabled = false;
  if (!res.ok || !res.data || !res.data.entries?.length) {
    lastMgrPlaylist = null;
    const errTxt = res.error ? (UI?.translateHostMessage ? UI.translateHostMessage(res.error) : res.error) : t("label.noPlaylistItems");
    listEl.innerHTML = `<div class="toast err">${escapeHtml(errTxt)}</div>`;
    return;
  }
  lastScannedPlaylistUrl = url;
  lastMgrPlaylist = { url, data: res.data, tabId: openTab?.tabId ?? null };
  document.getElementById("mgrPlMergeTitle").value = (res.data.title && res.data.title !== "Playlist" ? res.data.title : openTab?.title || "Playlist_Merged").trim();
  const mgrSel = document.getElementById("mgrPresetSelect");
  if (!presetDirty && mgrSel) {
    if (res.data.entries.every((it) => Boolean(it.is_audio))) {
      if (!mgrSel.value.startsWith("audio")) mgrSel.value = "audio_mp3";
    } else if (mgrSel.value === "clip_gif") {
      mgrSel.value = "best_mp4";
    }
    syncMgrMergeForPreset();
  }
  renderMgrPlaylistEntries(res.data);
});

document.getElementById("mgrPlFilter")?.addEventListener("input", (e) => {
  const fq = e.target.value.trim().toLowerCase();
  document.querySelectorAll("#mgrPlaylistList .pl-row").forEach((row) => {
    const chk = row.querySelector(".pl-chk");
    const idx = Number(chk?.dataset.idx || 0);
    const title = chk?.dataset.title || "";
    row.hidden = Boolean(fq && !`#${idx + 1} ${title}`.toLowerCase().includes(fq));
  });
});

document.getElementById("mgrPlaylistList").addEventListener("click", (e) => {
  const plChk = e.target.closest("input.pl-chk");
  if (!plChk) return;
  const curIdx = Number(plChk.dataset.idx);
  if (e.shiftKey && lastMgrPlClickIdx !== null && Number.isFinite(curIdx)) {
    const lo = Math.min(lastMgrPlClickIdx, curIdx);
    const hi = Math.max(lastMgrPlClickIdx, curIdx);
    document.querySelectorAll("#mgrPlaylistList .pl-chk").forEach((c) => {
      const idx = Number(c.dataset.idx);
      if (idx >= lo && idx <= hi) c.checked = plChk.checked;
    });
  }
  lastMgrPlClickIdx = curIdx;
  updateMgrPlaylistCount();
});

document.getElementById("mgrBtnPlCopy")?.addEventListener("click", async () => {
  const urls = Array.from(document.querySelectorAll("#mgrPlaylistList .pl-chk:checked"))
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
});

document.getElementById("mgrBtnPlSelectAll").addEventListener("click", () => {
  document.querySelectorAll("#mgrPlaylistList .pl-row:not([hidden]) .pl-chk").forEach((c) => { c.checked = true; });
  updateMgrPlaylistCount();
});
document.getElementById("mgrBtnPlClearAll").addEventListener("click", () => {
  document.querySelectorAll("#mgrPlaylistList .pl-row:not([hidden]) .pl-chk").forEach((c) => { c.checked = false; });
  updateMgrPlaylistCount();
});

document.getElementById("mgrBtnPlDownload").addEventListener("click", async () => {
  if (batchBusy) return;
  const rawEntries = lastMgrPlaylist?.data?.entries || [];
  const plOriginUrl = lastScannedPlaylistUrl || document.getElementById("mgrUrlInput").value.trim();
  const items = Array.from(document.querySelectorAll("#mgrPlaylistList .pl-chk:checked")).map((c) => {
    const idx = Number(c.dataset.idx);
    const rawEntry = rawEntries[idx] || {};
    return {
      url: c.dataset.url,
      title: c.dataset.title,
      referer: rawEntry.referer || plOriginUrl || undefined,
      use_title_filename: Boolean(rawEntry.use_title_filename),
    };
  });
  if (!items.length) {
    showToast(t("toast.noPlaylistSelected"), "warn");
    return;
  }
  const preset = document.getElementById("mgrPresetSelect").value;
  const mergePlaylist = preset !== "clip_gif" && document.getElementById("mgrPlMerge").checked;
  const numberPlaylist = document.getElementById("mgrPlNumber")?.checked !== false;
  const deleteSources = document.getElementById("mgrPlDeleteSrc").checked;
  const mergeTitle = document.getElementById("mgrPlMergeTitle").value.trim();
  batchBusy = true;
  updateMgrPlaylistCount();
  try {
    const res = await sendMsg({
      action: "start_batch",
      items,
      preset,
      merge_playlist: mergePlaylist,
      number_playlist: mergePlaylist ? false : numberPlaylist,
      delete_sources_after_merge: deleteSources,
      merge_title: mergeTitle,
      playlist_url: plOriginUrl,
      page_url: plOriginUrl,
      tab_id: lastMgrPlaylist?.tabId ?? undefined,
      playback_speed: getManagerDownloadSpeed(),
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
    updateMgrPlaylistCount();
  }
});

document.getElementById("mgrBtnSendIdm").addEventListener("click", async (e) => {
  if (idmBusy) return;
  const url = document.getElementById("mgrUrlInput").value.trim();
  if (!/^https?:\/\//i.test(url)) {
    showToast(t("toast.invalidUrl"), "err");
    return;
  }
  const preset = document.getElementById("mgrPresetSelect").value;
  if (preset === "clip_gif") return;
  const mode = preset.startsWith("audio") ? "audio" : "progressive";
  idmBusy = true;
  e.currentTarget.disabled = true;
  showToast(t("toast.idmLoading"), "ok");
  try {
    const openTab = await findMatchingOpenTab(url);
    const res = await sendMsg({
      action: "send_to_idm",
      url,
      title: openTab?.title || url,
      mode,
      tab_id: openTab?.tabId ?? undefined,
      page_url: openTab?.url || url,
    });
    if (res.ok && res.data) {
      const sz = res.data.size_text ? ` (${res.data.size_text})` : "";
      showToast(
        res.data.warning
          ? t("toast.idmWarn", { file: `${res.data.filename}${sz}`, warning: UI?.translateHostMessage ? UI.translateHostMessage(res.data.warning) : res.data.warning })
          : t("toast.idmSent", { file: `${res.data.filename}${sz}` }),
        res.data.warning ? "warn" : "ok"
      );
    } else {
      showToast(res.error || t("toast.idmErr"), "err");
    }
  } finally {
    idmBusy = false;
    document.getElementById("mgrBtnSendIdm").disabled = document.getElementById("mgrPresetSelect")?.value === "clip_gif";
  }
});

document.getElementById("mgrBtnSaveThumb")?.addEventListener("click", async (e) => {
  if (thumbBusy) return;
  const url = document.getElementById("mgrUrlInput").value.trim();
  if (!/^https?:\/\//i.test(url)) {
    showToast(t("toast.invalidUrl"), "err");
    return;
  }
  const btn = e.currentTarget;
  thumbBusy = true;
  btn.disabled = true;
  showToast(t("toast.thumbLoading"), "ok");
  try {
    const openTab = await findMatchingOpenTab(url);
    const res = await sendMsg({
      action: "save_thumbnail",
      url,
      title: openTab?.title || "",
      tab_id: openTab?.tabId ?? undefined,
      page_url: openTab?.url || url,
      referer: openTab?.url || url,
    });
    if (res.ok) {
      showToast(t("toast.thumbSaved", { file: res.filename || "PNG" }), "ok");
    } else {
      showToast(res.error || t("toast.thumbErr"), "err");
    }
  } finally {
    thumbBusy = false;
    document.getElementById("mgrBtnSaveThumb").disabled = false;
  }
});

document.getElementById("mgrBtnProbe").addEventListener("click", async () => {
  const url = document.getElementById("mgrUrlInput").value.trim();
  if (!/^https?:\/\//i.test(url)) {
    showToast(t("toast.invalidUrl"), "err");
    return;
  }
  const reqSeq = ++probeSeq;
  const probedUrl = url;
  lastMgrProbe = null;
  const box = document.getElementById("mgrProbeBox");
  box.hidden = false;
  box.innerHTML = `<div class="empty">${escapeHtml(t("label.probingFormats"))}</div>`;
  const openTab = await findMatchingOpenTab(probedUrl);
  const res = await sendMsg({
    action: "probe_formats",
    url: probedUrl,
    tab_id: openTab?.tabId ?? undefined,
    referer: openTab?.url || probedUrl,
  });
  if (reqSeq !== probeSeq) return;
  if (!res.ok || !res.data) {
    const errTxt = res.error ? (UI?.translateHostMessage ? UI.translateHostMessage(res.error) : res.error) : t("label.noFormats");
    box.innerHTML = `<div class="toast err">${escapeHtml(errTxt)}</div>`;
    return;
  }
  lastMgrProbe = { url: probedUrl, data: res.data, tabId: openTab?.tabId ?? null };
  renderProbeBox(probedUrl, res.data);
});

document.getElementById("mgrProbeBox").addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-p]");
  if (!btn) return;
  const inputUrl = document.getElementById("mgrUrlInput").value.trim();
  const url = btn.dataset.url || lastMgrProbe?.data?.resolved_url || inputUrl;
  const referer = btn.dataset.referer || lastMgrProbe?.data?.resolved_referer || undefined;
  const title = btn.dataset.title || url;
  const fmt = btn.dataset.fmt;
  const act = btn.dataset.p;
  if (act === "dl" || act === "dl-raw") {
    const isDirect = btn.dataset.direct === "1";
    const directPreset = act === "dl-raw" || btn.dataset.audio === "1" ? "audio_mp3" : "direct_media";
    const effectivePreset = isDirect ? directPreset : "custom";
    const topPreset = document.getElementById("mgrPresetSelect")?.value || "";
    const splitChapters = !isDirect && topPreset !== "clip_gif" && Boolean(document.getElementById("mgrSplitChapters")?.checked);
    const clipPayload = buildMgrClipPayload(topPreset, splitChapters);
    if (!clipPayload) return;
    await dispatchManagerDownload({
      action: "start_download",
      url,
      page_url: lastMgrProbe?.url || inputUrl || url,
      tab_id: lastMgrProbe?.tabId ?? undefined,
      referer,
      title,
      preset: effectivePreset,
      format_id: isDirect ? null : fmt,
      merge_audio: isDirect ? false : act === "dl",
      use_title_filename: isDirect,
      ...clipPayload,
      split_chapters: splitChapters,
      playback_speed: getManagerDownloadSpeed(),
    });
  } else if (act === "dl-chap") {
    const preset = document.getElementById("mgrPresetSelect").value;
    await dispatchManagerDownload({
      action: "start_download",
      url,
      page_url: lastMgrProbe?.url || inputUrl || url,
      tab_id: lastMgrProbe?.tabId ?? undefined,
      referer,
      title,
      preset,
      section_start: btn.dataset.start,
      section_end: btn.dataset.end,
      playback_speed: getManagerDownloadSpeed(),
    });
  } else if (act === "split-chap") {
    const rawPreset = document.getElementById("mgrPresetSelect").value;
    const preset = rawPreset === "clip_gif" ? "best_mp4" : rawPreset;
    await dispatchManagerDownload({
      action: "start_download",
      url,
      page_url: lastMgrProbe?.url || inputUrl || url,
      tab_id: lastMgrProbe?.tabId ?? undefined,
      referer,
      title,
      preset,
      split_chapters: true,
      playback_speed: getManagerDownloadSpeed(),
    });
  } else if (act === "idm") {
    if (idmBusy) return;
    idmBusy = true;
    btn.disabled = true;
    showToast(t("toast.idmLoading"), "ok");
    try {
      const isDirect = btn.dataset.direct === "1";
      const res = await sendMsg({
        action: "send_to_idm",
        url,
        title,
        mode: isDirect ? "direct" : "format_id",
        format_id: isDirect ? null : fmt,
        referer: referer || undefined,
        tab_id: lastMgrProbe?.tabId ?? undefined,
      });
      if (res.ok && res.data) {
        const sz = res.data.size_text ? ` (${res.data.size_text})` : "";
        showToast(
          res.data.warning
            ? t("toast.idmWarn", { file: `${res.data.filename}${sz}`, warning: UI?.translateHostMessage ? UI.translateHostMessage(res.data.warning) : res.data.warning })
            : t("toast.idmSent", { file: `${res.data.filename}${sz}` }),
          res.data.warning ? "warn" : "ok"
        );
      } else {
        showToast(res.error || t("toast.idmErr"), "err");
      }
    } finally {
      idmBusy = false;
      if (lastMgrProbe) renderProbeBox(lastMgrProbe.url, lastMgrProbe.data);
    }
  }
});

document.getElementById("mgrFilters").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-filter]");
  if (!btn) return;
  activeFilter = btn.dataset.filter;
  document.querySelectorAll(".filter-btn").forEach((b) => b.classList.toggle("active", b === btn));
  renderJobs();
});

document.getElementById("mgrSearch").addEventListener("input", (e) => {
  searchQuery = e.target.value || "";
  renderJobs();
});

document.getElementById("mgrJobsList").addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-act], button[data-action]");
  if (!btn || btn.disabled) return;
  const act = btn.dataset.act || btn.dataset.action;
  const id = btn.dataset.id;
  if (act === "stop-live") {
    const key = String(id || "");
    if (!key || stoppingLiveIds.has(key)) return;
    stoppingLiveIds.add(key);
    btn.disabled = true;
    document.querySelectorAll('#mgrJobsList button[data-act="stop-live"]').forEach((el) => {
      if (el.dataset.id === key) el.disabled = true;
    });
    showToast(t("toast.liveStopping"), "ok");
    try {
      const res = await sendMsg({ action: "stop_live_download", job_id: id });
      if (!res?.ok) {
        stoppingLiveIds.delete(key);
        btn.disabled = false;
        document.querySelectorAll('#mgrJobsList button[data-act="stop-live"]').forEach((el) => {
          if (el.dataset.id === key) el.disabled = false;
        });
        showToast(res?.error || t("toast.startErr"), "err");
        return;
      }
      if (Array.isArray(res.jobs)) {
        hostState.jobs = res.jobs;
      } else if (res.job?.id) {
        upsertJobInState(res.job);
      }
      renderJobs();
    } catch (err) {
      stoppingLiveIds.delete(key);
      renderJobs();
      showToast(err?.message || t("toast.startErr"), "err");
    }
    return;
  }
  if (act === "copy-file") {
    const key = String(id || "");
    if (!key || copyingJobIds.has(key)) return;
    const job = (hostState.jobs || []).find((j) => String(j.id) === key);
    copyingJobIds.add(key);
    btn.disabled = true;
    document.querySelectorAll('#mgrJobsList button[data-act="copy-file"]').forEach((el) => {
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
      btn.disabled = false;
      document.querySelectorAll('#mgrJobsList button[data-act="copy-file"]').forEach((el) => {
        if (el.dataset.id === key) el.disabled = false;
      });
    }
    return;
  }
  if (act === "ai_sub") {
    const key = String(id || "");
    if (!key || aiSubJobIds.has(key)) return;
    const job = (hostState.jobs || []).find((j) => String(j.id) === key);
    if (!job) return;
    aiSubJobIds.add(key);
    btn.disabled = true;
    document.querySelectorAll('#mgrJobsList button[data-action="ai_sub"]').forEach((el) => {
      if (el.dataset.id === key) el.disabled = true;
    });
    const rawModel = String(hostState.settings?.whisper_model || "small").trim();
    const modelVal = VALID_WHISPER_MODELS.has(rawModel) ? rawModel : "small";
    const langVal = normalizeWhisperLang(hostState.settings?.whisper_lang);
    try {
      const res = await sendMsg({
        action: "generate_ai_subtitles",
        job_id: job.id,
        model: modelVal,
        lang: langVal,
        embed: Boolean(hostState.settings?.embed_subs),
      });
      if (res?.missing_whisper) {
        showMissingWhisperToast(res.whisper_install_cmd || hostState.tools?.whisper_install_cmd || "");
      } else if (res?.duplicate) {
        showToast(t("toast.dupActive"), "warn");
      } else if (res?.ok && res?.job) {
        aiSubJobIds.delete(key);
        upsertJobInState(res.job);
        renderJobs();
        showToast(t("toast.aiSubsStarted"), "ok");
      } else {
        showToast(res?.error || t("toast.aiSubsErr"), "err");
      }
    } catch (err) {
      showToast(err?.message || t("toast.aiSubsErr"), "err");
    } finally {
      aiSubJobIds.delete(key);
      document.querySelectorAll('#mgrJobsList button[data-action="ai_sub"]').forEach((el) => {
        if (el.dataset.id === key) el.disabled = false;
      });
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
    upsertJobInState(res.job);
    renderJobs();
  }
});

document.getElementById("mgrBtnPauseAll").addEventListener("click", async () => {
  const res = await sendMsg({ action: "pause_all" });
  if (res.ok) {
    hostState.jobs = res.jobs || [];
    renderJobs();
  } else if (res.error) {
    showToast(res.error, "err");
  }
});

document.getElementById("mgrBtnResumeAll").addEventListener("click", async () => {
  const res = await sendMsg({ action: "resume_all" });
  if (res.ok) {
    hostState.jobs = res.jobs || [];
    renderJobs();
  } else if (res.error) {
    showToast(res.error, "err");
  }
});

document.getElementById("mgrBtnRetryFailed").addEventListener("click", async () => {
  const res = await sendMsg({ action: "retry_failed" });
  if (res.ok) {
    hostState.jobs = res.jobs || [];
    renderJobs();
  } else if (res.error) {
    showToast(res.error, "err");
  }
});

document.getElementById("mgrBtnClearHistory").addEventListener("click", async () => {
  const res = await sendMsg({ action: "clear_history" });
  if (res.ok) {
    hostState.jobs = res.jobs || [];
    renderJobs();
  } else if (res.error) {
    showToast(res.error, "err");
  }
});

chrome.runtime.onMessage.addListener((msg) => {
  if (msg?.type === "jobs_updated" && Array.isArray(msg.jobs)) {
    hostState.connected = true;
    hostState.jobs = msg.jobs;
    renderJobs();
  } else if (msg?.type === "settings_updated" && msg.settings) {
    hostState.settings = msg.settings;
    renderTopbar();
    if (settingsDirty) renderSettingsMeta();
    else renderSettingsForm();
  } else if (msg?.type === "host_disconnected") {
    hostState.connected = false;
    hostState.error = msg.error || null;
    renderTopbar();
  }
});

init();
