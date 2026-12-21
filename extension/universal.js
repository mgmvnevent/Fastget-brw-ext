(() => {
  if (typeof window.__ytdlpUniversalBridgeCleanup === "function") {
    try {
      window.__ytdlpUniversalBridgeCleanup();
    } catch (_) {}
  }

  const HOST_ID = "ytdlp-universal-bridge-host";
  document.getElementById(HOST_ID)?.remove();

  const UI = window.YtdlpUI;
  const fallbackT = (key) => key;
  const t = (key, vars) => (UI ? UI.t(key, vars) : fallbackT(key));
  const icon = (name, size = 14) => (UI ? UI.icon(name, size) : "");

  const KNOWN_MEDIA_PAGE_RE =
    /(?:tiktok\.com|facebook\.com|fb\.watch|instagram\.com|soundcloud\.com|nhaccuatui\.com|zingmp3\.vn|audioma\.vn|kenh14\.vn|vimeo\.com|dailymotion\.com|twitch\.tv|bilibili\.com|x\.com|twitter\.com|reddit\.com|mixcloud\.com|bandcamp\.com)/i;
  const STREAM_EXT_RE = /\.(?:m3u8|mpd)(?:[?#]|$)/i;
  const AUDIO_EXT_RE = /\.(?:mp3|m4a|aac|ogg|opus|flac|wav)(?:[?#]|$)/i;
  const MEDIA_CANDIDATE_EXT_RE = /\.(?:m3u8|mpd|mp4|m4v|mov|webm|mkv|flv|mp3|m4a|aac|flac|ogg|opus|wav)(?:[?#]|$)/i;
  const MEDIA_SCRIPT_URL_RE =
    /(?:https?:\/\/|\/\/)[^\s"'`<>\\)\]}]+?\.(?:m3u8|mpd|mp4|m4v|mov|webm|mkv|flv|mp3|m4a|aac|flac|ogg|opus|wav)(?:\?[^\s"'`<>\\)\]}]*)?(?=$|[\s"'`<>\\)\]},;#])/gi;
  const SEGMENT_URL_RE =
    /(?:googlevideo\.com\/videoplayback|\.(?:ts|m4s|cmfv|cmfa)(?:[?#]|$)|(?:^|\/)(?:seg|segment|chunk|fragment|part|init)[-_]?\d+\.(?:mp4|m4a|aac|webm)(?:[?#]|$)|[?&](?:seg|chunk|frag|part|bytestart|byteend)=)/i;
  const VOLATILE_QUERY_PARAMS = new Set([
    "t",
    "token",
    "cdn_token",
    "sig",
    "signature",
    "sign",
    "hash",
    "md5",
    "verify",
    "policy",
    "key-pair-id",
    "expires",
    "expire",
    "exp",
    "auth",
    "hdnea",
    "st",
    "e",
    "_",
    "cb",
    "rnd",
    "ts",
    "timestamp",
    "range",
    "bytes",
    "x-amz-signature",
    "x-amz-date",
    "x-amz-expires",
    "x-amz-credential",
    "x-amz-signedheaders",
    "x-amz-security-token",
    "x-amz-algorithm",
    "x-goog-signature",
    "x-goog-date",
    "x-goog-expires",
    "x-goog-credential",
    "x-goog-algorithm",
  ]);
  const SNIFF_MSG_TYPE = "__ytdlp_bridge_media_sniff__";
  const PLAYLIST_MSG_TYPE = "__ytdlp_bridge_playlist_sniff__";
  const READY_MSG_TYPE = "__ytdlp_bridge_media_sniff_ready__";
  const PLAYLIST_REQ_TYPE = "__ytdlp_bridge_playlist_scan__";

  let uiReady = false;
  let disposed = false;
  let showMediaButton = true;
  let quietButton = true;
  let menuOpen = false;
  let statusCollapsed = false;
  let queueExpanded = false;
  let mediaListCollapsed = false;
  let settingsOpen = false;
  let transformState = { rotate: 0, flipX: false };
  let customPos = null;
  let wrapEl = null;
  let onWinResize = null;
  let selectedPreset = "best_mp4";
  let defaultPreset = "best_mp4";
  let presetDirty = false;
  let plPresetDirty = false;
  let pageSpeed = 1.0;
  let applyDownloadSpeed = true;
  let idmBusy = false;
  let thumbBusy = false;
  let browseBusy = false;
  let batchBusy = false;
  const copyingJobIds = new Set();
  const stoppingLiveIds = new Set();
  const aiSubJobIds = new Set();
  let whisperModel = "small";
  let whisperLang = "auto";
  let embedSubs = false;
  let downloadDir = "";
  let recentDirs = [];
  let supportsIdm = UI?.supportsIdmDefault ? UI.supportsIdmDefault() : false;
  let clipExpanded = false;
  let clipStartVal = "";
  let clipEndVal = "";
  let clipSegments = [];
  let clipMerge = true;
  let abLoopState = { active: false, start: null, end: null };
  let audioBoostState = { gainPct: 100, voiceEq: false, corsBlocked: false };
  let audioBoostTimer = null;
  let lastAudioBoostSentAt = 0;
  let audioBoostReqSeq = 0;
  let audioSliderDragging = false;
  let hiddenHosts = new Set();
  let currentUrl = location.href;
  let detectedMedia = [];
  let sniffedMedia = [];
  let sniffedPlaylistMedia = [];
  let domMedia = [];
  let cachedScriptMedia = [];
  let lastScriptScanSig = "";
  let lastReportedDomSig = "";
  let mediaRevision = 0;
  let lastMergedSig = "";
  const titleByMediaUrl = new Map();
  const clearedMediaUrls = new Set();
  const trackedPageJobIds = new Set();
  let hasSignificantPlayer = false;

  function applyDefaultPresetSetting(raw) {
    if (typeof raw !== "string" || !raw) return false;
    let changed = false;
    if (defaultPreset !== raw) {
      defaultPreset = raw;
      changed = true;
    }
    if (!presetDirty && selectedPreset !== raw) {
      selectedPreset = raw;
      changed = true;
    }
    const cleanPl = raw === "clip_gif" ? "best_mp4" : raw;
    if (!plPresetDirty && plState.preset !== cleanPl) {
      plState.preset = cleanPl;
      changed = true;
    }
    return changed;
  }
  let probeCache = { url: null, open: false, data: null, loading: false, error: null, useKey: false, mediaRev: 0 };
  let plState = {
    open: false,
    url: null,
    data: null,
    loading: false,
    error: null,
    useKey: false,
    mediaRev: 0,
    preset: "best_mp4",
    merge: false,
    deleteSrc: true,
    numberPlaylist: true,
    mergeTitle: "",
    filterQuery: "",
    lastClickedIdx: null,
    unchecked: new Set(),
  };
  let probeSeq = 0;
  let plSeq = 0;
  let mediaFetchSeq = 0;
  let activeJobs = [];
  const rawUrlsByJobId = new Map();
  const ALLOWED_WHISPER_MODELS = new Set(["tiny", "base", "small", "medium", "large-v3-turbo"]);
  const ALLOWED_WHISPER_LANGS = new Set(["auto", "vi", "en", "ja", "ko", "zh"]);

  function sanitizeWhisperModel(val) {
    const s = typeof val === "string" ? val.trim() : "";
    return ALLOWED_WHISPER_MODELS.has(s) ? s : "small";
  }

  function sanitizeWhisperLang(val) {
    const s = typeof val === "string" ? val.trim().toLowerCase() : "";
    if (!s || s === "auto") return "auto";
    return ALLOWED_WHISPER_LANGS.has(s) || /^[a-z]{2,3}$/.test(s) ? s : "auto";
  }

  function applyWhisperSettings(s) {
    if (!s || typeof s !== "object") return;
    if (s.whisper_model !== undefined) whisperModel = sanitizeWhisperModel(s.whisper_model);
    if (s.whisper_lang !== undefined) whisperLang = sanitizeWhisperLang(s.whisper_lang);
    if (typeof s.embed_subs === "boolean") embedSubs = s.embed_subs;
  }

  function isEligibleAiSubJob(j) {
    return Boolean(
      j &&
        j.status === "completed" &&
        j.final_file &&
        j.preset !== "clip_gif" &&
        j.preset !== "ai_subtitles" &&
        !/\.srt$/i.test(String(j.filename || j.final_file || ""))
    );
  }

  async function copyTextToClipboard(text) {
    const str = String(text || "");
    if (!str) return false;
    try {
      if (navigator?.clipboard?.writeText) {
        await navigator.clipboard.writeText(str);
        return true;
      }
    } catch (_) {}
    const prevFocus = shadow?.activeElement || document.activeElement;
    let ta = null;
    try {
      ta = document.createElement("textarea");
      ta.value = str;
      ta.setAttribute("readonly", "");
      ta.style.cssText =
        "position:fixed;left:-9999px;top:-9999px;opacity:0;user-select:text;-webkit-user-select:text;";
      (document.body || document.documentElement).appendChild(ta);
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

  let toastState = null;
  let toastTimer = null;
  let pendingDuplicateRetryPayload = null;
  let pendingWhisperInstallCmd = "";
  let dupActionSeq = 0;
  let domScanTimer = null;
  let lastMenuSig = "";

  let rootHost = null;
  let shadow = null;
  let wbRoot = null;
  let pillBtn = null;
  let menuEl = null;
  let unsubUI = null;
  let unsubSpeedPrefs = null;
  let unsubSpeedEngine = null;
  let pendingMenuFocus = null;
  let displayedDownloadSpeed = undefined;

  function formatSpd(raw) {
    if (UI?.formatSpeedLabel) return UI.formatSpeedLabel(raw);
    const v = Number(raw);
    return Number.isFinite(v) ? v.toFixed(2).replace(/\.?0+$/, "") : "1";
  }

  function computeDownloadSpeed(speedVal) {
    if (!applyDownloadSpeed) return undefined;
    if (UI?.clampDownloadSpeed) {
      const clamped = UI.clampDownloadSpeed(speedVal);
      return clamped === null ? undefined : clamped;
    }
    const val = Number(speedVal);
    if (!Number.isFinite(val)) return undefined;
    const c = Math.round(Math.min(4.0, Math.max(0.25, val)) * 100) / 100;
    return Math.abs(c - 1.0) < 0.005 ? undefined : c;
  }

  function getDownloadSpeed() {
    if (!applyDownloadSpeed) return undefined;
    if (menuOpen && menuEl?.querySelector?.('[data-act="preset-go"]')) {
      return displayedDownloadSpeed;
    }
    return computeDownloadSpeed(pageSpeed);
  }

  function syncLiveSpeedDom() {
    if (!menuEl) return;
    const activeDlSpd = computeDownloadSpeed(pageSpeed);
    displayedDownloadSpeed = activeDlSpd;
    const dlSpan = menuEl.querySelector('[data-act="preset-go"] span');
    if (dlSpan) {
      dlSpan.textContent = activeDlSpd
        ? `${t("action.download")} · ${formatSpd(activeDlSpd)}x`
        : t("action.download");
    }
    const spdValEls = menuEl.querySelectorAll
      ? menuEl.querySelectorAll(".spd-val:not([data-audio-pct-lbl])")
      : [menuEl.querySelector(".spd-val:not([data-audio-pct-lbl])")];
    for (const spdValEl of spdValEls) {
      if (spdValEl) spdValEl.textContent = `${formatSpd(pageSpeed)}x`;
    }
    updatePillLabel();
    const resetBtn = menuEl.querySelector('[data-act="spd-reset"]');
    if (resetBtn) resetBtn.disabled = Math.abs(pageSpeed - 1.0) < 0.01;
    const favBtn = menuEl.querySelector('[data-act="spd-fav"]');
    if (favBtn) {
      const pref = Number(UI?.getSpeedPrefs?.()?.preferred || 1.5);
      favBtn.setAttribute("aria-pressed", Math.abs(pageSpeed - pref) < 0.01 ? "true" : "false");
    }
    const slot = menuEl.querySelector(".speed-dl-slot");
    if (slot) {
      const rawClampedSpd = UI?.clampDownloadSpeed?.(pageSpeed);
      const showSpeedBar = rawClampedSpd !== null && Math.abs(pageSpeed - 1.0) >= 0.01;
      const existingRow = slot.querySelector(".speed-dl-row");
      if (!showSpeedBar) {
        if (existingRow) slot.innerHTML = "";
      } else {
        const lblText = t("speed.applyDownload", { speed: formatSpd(rawClampedSpd) });
        if (existingRow) {
          const chk = existingRow.querySelector("input[data-apply-speed]");
          const lblSpan = existingRow.querySelector("span");
          if (chk) chk.checked = Boolean(applyDownloadSpeed);
          if (lblSpan) lblSpan.textContent = lblText;
        } else {
          slot.innerHTML = `
            <label class="speed-dl-row">
              <input type="checkbox" data-apply-speed ${applyDownloadSpeed ? "checked" : ""} />
              <span>${escapeHtml(lblText)}</span>
            </label>
          `;
        }
      }
    }
  }

  function applyPageSpeedChange(nextSpeed) {
    const val = Number(nextSpeed);
    if (!Number.isFinite(val)) return;
    const clamped = Math.round(Math.min(16, Math.max(0.25, val)) * 100) / 100;
    const api = window.__ytdlpSpeed;
    if (api && api.getState?.()?.hasMedia) {
      const st = api.setSpeed(clamped);
      if (st && Number.isFinite(Number(st.speed))) {
        pageSpeed = Number(st.speed);
        updatePillLabel();
        if (menuOpen) renderMenuBody();
      }
    }
    sendRuntime({ action: "set_my_tab_speed", speed: clamped }).then((r) => {
      if (r?.ok && Number.isFinite(Number(r.speed))) {
        pageSpeed = Number(r.speed);
        updatePillLabel();
        if (menuOpen) renderMenuBody();
      }
    });
  }

  const MAX_CLIP_TIME_SEC = 360000;

  function parseClipTimeToken(raw) {
    const str = String(raw ?? "").trim();
    if (!str) return null;
    if (/^\d+(?:\.\d+)?$/.test(str)) {
      const n = Number(str);
      return Number.isFinite(n) && n >= 0 && n < MAX_CLIP_TIME_SEC
        ? { seconds: n, canonical: str }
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

  function parseTimeInputSec(raw) {
    return parseClipTimeToken(raw)?.seconds ?? null;
  }

  function formatClipSec(sec) {
    const n = Math.max(0, Number(sec || 0));
    const hasFrac = Math.abs(n - Math.round(n)) >= 0.04;
    const rounded = hasFrac ? Math.round(n * 10) / 10 : Math.round(n);
    const totalWhole = Math.floor(rounded);
    const tenths = hasFrac ? Math.round((rounded - totalWhole) * 10) : 0;
    const h = Math.floor(totalWhole / 3600);
    const m = Math.floor((totalWhole % 3600) / 60);
    const s = totalWhole % 60;
    const pad = (v) => String(v).padStart(2, "0");
    const secStr = tenths > 0 ? `${pad(s)}.${tenths}` : pad(s);
    return h > 0 ? `${h}:${pad(m)}:${secStr}` : `${pad(m)}:${secStr}`;
  }

  function isHostExcluded(spdPrefs) {
    const host = (location.hostname || "").trim().toLowerCase();
    if (!host) return false;
    return (spdPrefs?.excludedHosts || []).some((entry) => {
      const clean = String(entry || "").trim().toLowerCase().replace(/^\*?\./, "");
      return clean && (host === clean || host.endsWith(`.${clean}`));
    });
  }

  const VIDEO_ONLY_TOOLS = new Set(["screenshot", "toggle_pip", "rotate_90", "toggle_flip", "reset_transform", "get_transform", "step_frame"]);

  async function runMediaTool(subAction, payload = {}) {
    const api = window.__ytdlpSpeed;
    const localHas = Boolean(api?.getState?.()?.hasMedia);
    const hasLocalVideo = !VIDEO_ONLY_TOOLS.has(subAction) || Boolean(document.querySelector("video")?.isConnected);
    if (localHas && hasLocalVideo && api) {
      try {
        let localRes = null;
        if (subAction === "get_position") localRes = api.getPosition();
        else if (subAction === "step_frame") localRes = api.stepFrame(payload.delta);
        else if (subAction === "set_ab_loop") localRes = api.setAbLoop(payload.start, payload.end);
        else if (subAction === "clear_ab_loop") localRes = api.clearAbLoop();
        else if (subAction === "get_ab_loop") localRes = { ok: true, ...api.getAbLoop() };
        else if (subAction === "rotate_90") localRes = api.rotateTransform(90);
        else if (subAction === "toggle_flip") localRes = api.toggleFlipX();
        else if (subAction === "reset_transform") localRes = api.resetTransform();
        else if (subAction === "get_transform") localRes = api.getTransform();
        else if (subAction === "screenshot") localRes = await api.captureScreenshot();
        else if (subAction === "toggle_pip") localRes = await api.togglePiP();
        if (localRes && (localRes.ok || localRes.reason !== "no_video")) return localRes;
      } catch (_) {}
    }
    return sendRuntime({ action: "run_my_media_action", sub_action: subAction, ...payload });
  }

  function notifyToolFailure(reason) {
    if (reason === "drm_or_cors") showToast("toast.shotDrm", {}, true, false, false);
    else if (reason === "boost_cors") showToast("toast.boostCors", {}, true, false, false);
    else if (reason === "no_video_frame") showToast("toast.noVideoFrame", {}, true, false, false);
    else if (reason === "pip_unsupported" || reason === "pip_failed") showToast("toast.pipBlocked", {}, true, false, false);
    else if (reason === "bad_range") showToast("clip.badRange", {}, true, false, false);
    else showToast("clip.noPlayer", {}, true, false, false);
  }

  function syncLiveAudioDom() {
    if (!menuEl) return;
    const lbl = menuEl.querySelector("[data-audio-pct-lbl]");
    if (lbl) lbl.textContent = `${audioBoostState.gainPct}%`;
    const rst = menuEl.querySelector('[data-act="audio-boost-reset"]');
    if (rst) rst.disabled = audioBoostState.gainPct === 100 && !audioBoostState.voiceEq;
    const eqBtn = menuEl.querySelector('[data-act="toggle-voice-eq"]');
    if (eqBtn) eqBtn.setAttribute("aria-pressed", audioBoostState.voiceEq ? "true" : "false");
    const rng = menuEl.querySelector("input[data-audio-boost]");
    if (rng && !audioSliderDragging && String(rng.value) !== String(audioBoostState.gainPct)) {
      rng.value = String(audioBoostState.gainPct);
    }
  }

  function sendAudioBoost(gainPct, voiceEq, forceRenderOnOk = false) {
    const reqId = ++audioBoostReqSeq;
    lastAudioBoostSentAt = Date.now();
    runMediaTool("set_audio_boost", { gainPct, voiceEq }).then((r) => {
      if (!r?.ok) {
        if (reqId !== audioBoostReqSeq && r?.reason !== "boost_cors") return;
        if (audioBoostTimer) {
          clearTimeout(audioBoostTimer);
          audioBoostTimer = null;
        }
        audioSliderDragging = false;
        if (r?.reason === "boost_cors") {
          audioBoostState = { gainPct: 100, voiceEq: false, corsBlocked: true };
          showToast("toast.boostCors", {}, true, false, false);
          if (menuOpen) renderMenuBody(true);
        } else {
          audioBoostState = { gainPct: 100, voiceEq: false, corsBlocked: false };
          notifyToolFailure(r?.reason);
          if (menuOpen) renderMenuBody(true);
        }
        return;
      }
      if (reqId !== audioBoostReqSeq) return;
      const nextGain = Number.isFinite(Number(r.gainPct))
        ? Math.min(400, Math.max(100, Math.round(Number(r.gainPct))))
        : gainPct;
      const nextEq = typeof r.voiceEq === "boolean" ? r.voiceEq : voiceEq;
      audioBoostState = {
        gainPct: nextGain,
        voiceEq: nextEq,
        corsBlocked: Boolean(r.corsBlocked),
      };
      if (menuOpen) {
        if (forceRenderOnOk) renderMenuBody(true);
        else if (!audioSliderDragging) syncLiveAudioDom();
      }
    });
  }

  function resolveEffectiveClipPayload() {
    const segs = clipSegments.slice(0, 25).map((c) => ({
      start: canonicalizeClipTime(c.start) ?? c.start,
      end: canonicalizeClipTime(c.end) ?? c.end,
    }));
    const sTrim = clipStartVal.trim();
    const eTrim = clipEndVal.trim();
    if (sTrim || eTrim) {
      let sTok = null;
      let eTok = null;
      if (sTrim) {
        sTok = parseClipTimeToken(sTrim);
        if (!sTok) return { ok: false, errorKey: "clip.badRange" };
      }
      if (eTrim) {
        eTok = parseClipTimeToken(eTrim);
        if (!eTok) return { ok: false, errorKey: "clip.badRange" };
        const sSec = sTok ? sTok.seconds : 0;
        if (!(eTok.seconds > sSec + 0.05)) return { ok: false, errorKey: "clip.badRange" };
      }
      const sCanon = sTok ? sTok.canonical : (segs.length > 0 ? "0:00" : "");
      const eCanon = eTok ? eTok.canonical : "";
      const last = segs[segs.length - 1];
      const isDup = Boolean(last && last.start === sCanon && last.end === eCanon);
      if (!isDup) {
        if (segs.length >= 25) return { ok: false, errorKey: "toast.clipMax" };
        segs.push({ start: sCanon, end: eCanon });
      }
    }
    return { ok: true, segments: segs };
  }

  function renderClipSummaryHtml() {
    const sTrim = clipStartVal.trim();
    const eTrim = clipEndVal.trim();
    if (clipSegments.length > 0) {
      const sTok = sTrim ? parseClipTimeToken(sTrim) : { seconds: 0, canonical: "0:00" };
      const eTok = eTrim ? parseClipTimeToken(eTrim) : null;
      const last = clipSegments[clipSegments.length - 1];
      const sCand = sTok?.canonical || "";
      const eCand = eTok?.canonical || "";
      const isDup = Boolean(last && sTok && last.start === sCand && last.end === eCand);
      const hasValidUnsavedFinite = Boolean(
        eTok && sTok && eTok.seconds > sTok.seconds + 0.05 && !isDup && clipSegments.length < 25
      );
      const hasValidUnsavedOpen = Boolean(
        !eTrim && sTrim && sTok && (!last || last.start !== sCand || last.end !== "") && clipSegments.length < 25
      );
      const effectiveCount = clipSegments.length + (hasValidUnsavedFinite || hasValidUnsavedOpen ? 1 : 0);
      if (effectiveCount >= 2) {
        return `<span class="chip tabular">${escapeHtml(t("clip.countChip", { count: effectiveCount }))}</span>`;
      }
      return `<span class="chip tabular">${escapeHtml(clipSegments[0].start || "0:00")}–${escapeHtml(clipSegments[0].end || "…")}</span>`;
    }
    if (sTrim || eTrim) {
      const sDisp = (sTrim && parseClipTimeToken(sTrim)?.canonical) || sTrim || "0:00";
      const eDisp = (eTrim && parseClipTimeToken(eTrim)?.canonical) || eTrim || "…";
      return `<span class="chip tabular">${escapeHtml(sDisp)}–${escapeHtml(eDisp)}</span>`;
    }
    return "";
  }

  function shouldShowClipMerge() {
    return clipSegments.length >= 2 || (clipSegments.length === 1 && Boolean(clipStartVal.trim() || clipEndVal.trim()));
  }

  function renderClipMergeRowHtml() {
    if (!shouldShowClipMerge()) return "";
    const isGif = selectedPreset === "clip_gif";
    return `<label class="pl-chk-lbl clip-merge-row"><input type="checkbox" data-clip-merge ${isGif || clipMerge ? "checked" : ""}${isGif ? " disabled" : ""} /><span>${escapeHtml(t("clip.mergeClips"))}</span></label>`;
  }

  function syncLiveClipDom() {
    if (!menuEl) return;
    const clipBtn = menuEl.querySelector('button[data-act="toggle-clip"]');
    if (clipBtn) {
      const existingChip = clipBtn.querySelector(".chip");
      const nextHtml = renderClipSummaryHtml();
      if (!nextHtml) {
        existingChip?.remove();
      } else if (existingChip) {
        const tmp = document.createElement("span");
        tmp.innerHTML = nextHtml;
        const newChip = tmp.firstElementChild;
        if (newChip && existingChip.textContent !== newChip.textContent) {
          existingChip.textContent = newChip.textContent;
        }
      } else {
        clipBtn.insertAdjacentHTML("beforeend", nextHtml);
      }
    }
    const mergeSlot = menuEl.querySelector(".clip-merge-slot");
    if (mergeSlot) {
      const wantMerge = shouldShowClipMerge();
      const existingRow = mergeSlot.querySelector(".clip-merge-row");
      if (!wantMerge && existingRow) {
        mergeSlot.innerHTML = "";
      } else if (wantMerge && !existingRow) {
        mergeSlot.innerHTML = renderClipMergeRowHtml();
      } else if (wantMerge && existingRow) {
        const chk = existingRow.querySelector("input[data-clip-merge]");
        if (chk) {
          const isGif = selectedPreset === "clip_gif";
          chk.checked = isGif || clipMerge;
          chk.disabled = isGif;
        }
      }
    }
  }

  function bindSpeedEngine() {
    if (unsubSpeedEngine) return;
    const api = window.__ytdlpSpeed;
    if (typeof api?.subscribe === "function") {
      unsubSpeedEngine = api.subscribe((st) => {
        const s = Number(st?.speed);
        if (Number.isFinite(s) && Math.abs(s - pageSpeed) >= 0.005) {
          pageSpeed = s;
          updatePillLabel();
          if (menuOpen) renderMenuBody();
        }
      });
    }
    const initSp = api?.getState?.();
    if (initSp && Number.isFinite(Number(initSp.speed))) {
      pageSpeed = Number(initSp.speed);
      updatePillLabel();
    }
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function isInvalidatedError(errMsg) {
    return /context invalidated/i.test(String(errMsg || ""));
  }

  function sendRuntime(msg) {
    return new Promise((resolve) => {
      try {
        chrome.runtime.sendMessage(msg, (resp) => {
          if (chrome.runtime.lastError) {
            resolve({ ok: false, error: chrome.runtime.lastError.message });
            return;
          }
          resolve(resp || { ok: false, error: "No response." });
        });
      } catch (err) {
        resolve({ ok: false, error: err.message });
      }
    });
  }

  function getPageTitle() {
    return (document.title || "").trim() || location.hostname || "Media Page";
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

  function formatSize(bytes) {
    const b = Number(bytes || 0);
    if (!b || b <= 0) return "";
    if (b >= 1024 * 1024 * 1024) return `${(b / (1024 * 1024 * 1024)).toFixed(2)} GB`;
    if (b >= 1024 * 1024) return `${(b / (1024 * 1024)).toFixed(1)} MB`;
    if (b >= 1024) return `${Math.round(b / 1024)} KB`;
    return `${b} B`;
  }

  function stripUrlHash(raw) {
    if (UI?.stripNonRouteHash) return UI.stripNonRouteHash(raw);
    if (typeof raw !== "string") return "";
    const idx = raw.indexOf("#");
    if (idx < 0) return raw;
    const frag = raw.slice(idx + 1);
    if (frag.startsWith("/") || frag.startsWith("!/")) return raw;
    return raw.slice(0, idx);
  }

  function samePageUrl(a, b) {
    if (!a || !b) return false;
    return stripUrlHash(a) === stripUrlHash(b);
  }

  function canonicalMediaKey(rawUrl) {
    try {
      const u = new URL(rawUrl);
      if (!MEDIA_CANDIDATE_EXT_RE.test(u.pathname)) return "";
      const kept = [];
      for (const [k, v] of u.searchParams.entries()) {
        if (!VOLATILE_QUERY_PARAMS.has(k.toLowerCase())) {
          kept.push([k, v]);
        }
      }
      kept.sort((a, b) => a[0].localeCompare(b[0]) || a[1].localeCompare(b[1]));
      const q = kept.map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`).join("&");
      return `${u.origin}${u.pathname}${q ? `?${q}` : ""}`;
    } catch (_) {
      return "";
    }
  }

  function getActiveTrackTitle() {
    const selectors = [
      ".am-track-list li.active .am-track-label",
      ".am-track-list li.playing .am-track-label",
      "#amTrackTitle",
      "[aria-current='true'] .title",
      "[aria-current='true'] .name",
      ".playlist-item.active .title",
      ".track-item.active .title",
    ];
    for (const sel of selectors) {
      const el = document.querySelector(sel);
      const txt = (el?.textContent || "").replace(/\s+/g, " ").trim();
      if (txt && txt.length >= 2 && txt.length <= 140) return txt;
    }
    return "";
  }

  function getShortMediaName(rawUrl, fallbackExt) {
    try {
      const u = new URL(rawUrl);
      const segs = u.pathname.split("/").filter(Boolean);
      const last = decodeURIComponent(segs[segs.length - 1] || "");
      if (last && last.length >= 3) {
        if (last.length > 34) {
          return `${last.slice(0, 16)}…${last.slice(-15)}`;
        }
        return last;
      }
      return `${u.hostname} (${fallbackExt || "MEDIA"})`;
    } catch (_) {
      return fallbackExt || "Media stream";
    }
  }

  function normalizeCandidateUrl(rawVal) {
    if (typeof rawVal !== "string") return "";
    let s = rawVal.trim().replace(/\\\//g, "/").replace(/\\u002f/gi, "/").replace(/\\u0026/gi, "&").replace(/&amp;/g, "&");
    if (!s || s.length > 2048 || /^(?:blob|data|javascript|mailto|tel):/i.test(s)) return "";
    if (!/^https?:\/\//i.test(s)) {
      if (s.startsWith("//")) {
        s = `${location.protocol}${s}`;
      } else if (/^[a-z0-9.-]+\.[a-z]{2,}\//i.test(s)) {
        s = `https://${s}`;
      }
    }
    try {
      const u = new URL(s, location.href);
      if (u.protocol !== "http:" && u.protocol !== "https:") return "";
      const href = u.href;
      if (SEGMENT_URL_RE.test(href)) return "";
      return href;
    } catch (_) {
      return "";
    }
  }

  function extractMediaItemMeta(rawUrl, fallbackTitle = "", forceAudio = false, source = "dom") {
    const cleanUrl = normalizeCandidateUrl(rawUrl);
    if (!cleanUrl || clearedMediaUrls.has(cleanUrl)) return null;
    const isStream = STREAM_EXT_RE.test(cleanUrl);
    const isMediaExt = MEDIA_CANDIDATE_EXT_RE.test(cleanUrl);
    if (!isStream && !isMediaExt && source !== "tag") return null;
    const cleanPath = cleanUrl.split("?")[0].split("#")[0];
    const extMatch = cleanPath.match(/\.([a-z0-9]{2,5})$/i);
    const ext = extMatch ? extMatch[1].toUpperCase() : isStream ? "M3U8" : forceAudio ? "AUDIO" : "VIDEO";
    return {
      url: cleanUrl,
      title: String(fallbackTitle || "").trim().slice(0, 160),
      ext,
      size: null,
      is_stream: isStream,
      is_audio: Boolean(forceAudio) || AUDIO_EXT_RE.test(cleanUrl),
      from_dom: true,
      source,
    };
  }

  function getMergedMediaList() {
    const byUrl = new Map();
    const byCanon = new Map();
    const order = [];
    const pushOrMerge = (item) => {
      if (!item?.url || clearedMediaUrls.has(item.url)) return;
      const canon = item.canon_key || canonicalMediaKey(item.url);
      const prev = byUrl.get(item.url) || (canon ? byCanon.get(canon) : null);
      if (prev) {
        if (!prev.title && item.title) prev.title = item.title;
        if (!prev.size && item.size) prev.size = item.size;
        if (!prev.referer && item.referer) prev.referer = item.referer;
        if (prev.from_dom && !item.from_dom) prev.from_dom = false;
        if (item.verified_network) prev.verified_network = true;
        if (item.first_seen && (!prev.first_seen || item.first_seen < prev.first_seen)) {
          prev.first_seen = item.first_seen;
        }
        const mergedAliases = new Set(Array.isArray(prev.aliases) ? prev.aliases : [prev.url]);
        mergedAliases.add(item.url);
        if (Array.isArray(item.aliases)) {
          for (const al of item.aliases) if (al) mergedAliases.add(al);
        }
        prev.aliases = Array.from(mergedAliases);
        return;
      }
      const copy = {
        ...item,
        aliases: Array.isArray(item.aliases) && item.aliases.length ? Array.from(new Set([item.url, ...item.aliases])) : [item.url],
      };
      if (!copy.title && titleByMediaUrl.has(copy.url)) {
        copy.title = titleByMediaUrl.get(copy.url);
      }
      byUrl.set(copy.url, copy);
      if (canon) byCanon.set(canon, copy);
      order.push(copy);
    };
    for (const item of detectedMedia || []) pushOrMerge(item);
    for (const item of sniffedMedia || []) pushOrMerge(item);
    for (const item of domMedia || []) {
      let isSameOrigin = false;
      try {
        isSameOrigin = new URL(item.url).origin === location.origin;
      } catch (_) {}
      const isDirectCdnMedia = MEDIA_CANDIDATE_EXT_RE.test(item.url);
      if (!isSameOrigin && !isDirectCdnMedia && !byUrl.has(item.url)) continue;
      pushOrMerge(item);
    }
    return order.slice(0, 150);
  }

  function notifyMediaListChanged() {
    const list = getMergedMediaList();
    const sig = list.map((m) => `${m.url}|${m.size || ""}|${m.title || ""}`).join("\n");
    if (sig === lastMergedSig) return false;
    lastMergedSig = sig;
    mediaRevision++;
    if (list.length > 0) {
      if (plState.error) {
        plState.error = null;
        if (plState.open && !plState.loading && samePageUrl(plState.url || location.href, location.href)) {
          triggerProbePlaylist(true);
        }
      }
      if (probeCache.error) {
        probeCache.error = null;
        if (probeCache.open && !probeCache.loading && samePageUrl(probeCache.url || location.href, location.href)) {
          triggerProbe(true);
        }
      }
    }
    return true;
  }

  function extractTitleForElement(el) {
    if (!el) return "";
    const direct =
      el.getAttribute?.("data-title") ||
      el.getAttribute?.("title") ||
      el.getAttribute?.("aria-label") ||
      "";
    if (direct.trim()) return direct.trim();
    const card = el.closest?.("li, article, .item, .card, .video-item, .track-item, [data-vid]");
    if (card) {
      const h = card.querySelector?.("h1, h2, h3, h4, .title, .name, .am-track-label, a[title]");
      const txt = h?.getAttribute?.("title") || h?.textContent || "";
      if (txt.trim()) return txt.trim().replace(/\s+/g, " ");
    }
    return "";
  }

  function scanScriptMedia() {
    const scripts = document.querySelectorAll("script");
    const sigParts = [String(scripts.length)];
    for (let i = 0; i < Math.min(scripts.length, 120); i++) {
      const sc = scripts[i];
      if (sc.src) continue;
      const txt = sc.textContent || "";
      if (!txt) continue;
      sigParts.push(`${txt.length}:${txt.slice(0, 16)}:${txt.slice(-16)}`);
    }
    const sig = sigParts.join("|");
    if (sig === lastScriptScanSig) return cachedScriptMedia;
    lastScriptScanSig = sig;

    const found = [];
    const seen = new Set();
    const ldTitles = [];

    for (let i = 0; i < Math.min(scripts.length, 120); i++) {
      const sc = scripts[i];
      if (sc.src) continue;
      const txt = sc.textContent || "";
      if (txt.length < 16 || txt.length > 1_048_576) continue;
      const scType = (sc.type || "").toLowerCase();

      if (scType.includes("ld+json") || scType.includes("application/json")) {
        try {
          const parsed = JSON.parse(txt);
          const stack = Array.isArray(parsed) ? [...parsed] : [parsed];
          let visited = 0;
          while (stack.length && visited < 4000) {
            const node = stack.pop();
            visited++;
            if (!node || typeof node !== "object") continue;
            const mediaCand =
              node.contentUrl ||
              node.embedUrl ||
              node.streamUrl ||
              node.audioUrl ||
              node.videoUrl ||
              (typeof node.src === "string" ? node.src : "") ||
              (typeof node.file === "string" ? node.file : "");
            if (typeof mediaCand === "string" && mediaCand) {
              const item = extractMediaItemMeta(
                mediaCand,
                node.name || node.title || node.headline || "",
                node["@type"] === "AudioObject",
                "script"
              );
              if (item && !seen.has(item.url)) {
                seen.add(item.url);
                found.push(item);
              }
            } else if (node["@type"] === "MusicRecording" && node.name) {
              ldTitles.push(String(node.name).trim());
            }
            for (const val of Object.values(node)) {
              if (Array.isArray(val)) {
                for (let j = val.length - 1; j >= 0; j--) stack.push(val[j]);
              } else if (val && typeof val === "object") {
                stack.push(val);
              }
            }
          }
        } catch (_) {}
        if (scType.includes("ld+json")) continue;
      }

      const normalizedTxt = txt
        .replace(/\\\//g, "/")
        .replace(/\\u002f/gi, "/")
        .replace(/\\u0026/gi, "&")
        .replace(/&amp;/g, "&");
      MEDIA_SCRIPT_URL_RE.lastIndex = 0;
      let m;
      while ((m = MEDIA_SCRIPT_URL_RE.exec(normalizedTxt)) !== null) {
        const slice = normalizedTxt.slice(Math.max(0, m.index - 280), Math.min(normalizedTxt.length, m.index + 280));
        const tm = slice.match(/"(?:title|name|songName|trackName|chapterName|episodeName|label|caption)"\s*:\s*"([^"\\]{2,120})"/i);
        const item = extractMediaItemMeta(m[0], tm ? tm[1] : "", false, "script");
        if (item && !seen.has(item.url)) {
          seen.add(item.url);
          found.push(item);
        }
        if (found.length >= 120) break;
      }
      if (found.length >= 120) break;
    }

    // Clear bogus duplicated titles (e.g. flat __NUXT_DATA__ where one nearby title gets stamped onto 3+ unrelated URLs)
    const titleCounts = new Map();
    for (const item of found) {
      if (item.title) titleCounts.set(item.title, (titleCounts.get(item.title) || 0) + 1);
    }
    for (const item of found) {
      if (item.title && (titleCounts.get(item.title) || 0) >= 3) {
        item.title = "";
      }
    }

    if (ldTitles.length && found.length) {
      const untitled = found.filter((x) => !x.title);
      for (let i = 0; i < Math.min(untitled.length, ldTitles.length); i++) {
        if (ldTitles[i]) untitled[i].title = ldTitles[i];
      }
    }

    cachedScriptMedia = found;
    return cachedScriptMedia;
  }

  function requestSnifferReplay() {
    try {
      window.postMessage({ type: READY_MSG_TYPE }, "*");
    } catch (_) {}
  }

  async function reportDomMediaToBackground(items, force = false) {
    const sourceItems = items == null ? [...sniffedMedia, ...domMedia] : items;
    const toSync = (sourceItems || [])
      .filter((it) => {
        if (!it || !it.url || clearedMediaUrls.has(it.url)) return false;
        if (MEDIA_CANDIDATE_EXT_RE.test(it.url)) return true;
        if (it.source === "tag") {
          try {
            return new URL(it.url).origin === location.origin;
          } catch (_) {}
        }
        return false;
      })
      .slice(0, 150);
    if (!toSync.length) return { ok: true, accepted: 0 };
    const sig = toSync.map((it) => `${it.url}|${it.title || ""}|${it.source || ""}`).join("\n");
    if (!force && sig === lastReportedDomSig) return { ok: true, cached: true };
    const res = await sendRuntime({ action: "register_dom_media", items: toSync });
    if (res?.ok) {
      lastReportedDomSig = sig;
    }
    return res;
  }

  function scanDomMedia() {
    const found = [];
    const seen = new Set();
    let significant = false;

    const addCandidate = (rawUrl, isAudioTag, fallbackTitle = "", source = "dom") => {
      const item = extractMediaItemMeta(rawUrl, fallbackTitle, isAudioTag, source);
      if (!item || seen.has(item.url)) return;
      seen.add(item.url);
      found.push(item);
    };

    const lazyAttrs = [
      "src",
      "data-src",
      "data-url",
      "data-file",
      "data-stream",
      "data-mp4",
      "data-mp3",
      "data-m3u8",
      "data-hls",
      "data-vid",
      "data-video",
      "data-audio",
      "data-content",
    ];

    document.querySelectorAll("video").forEach((v) => {
      const firstLazy = lazyAttrs.map((a) => v.getAttribute(a)).find(Boolean) || "";
      const src = v.currentSrc || v.src || firstLazy || v.querySelector("source")?.getAttribute("src") || "";
      const hasMedia = Boolean(src) || v.readyState >= 1;
      const rect = v.getBoundingClientRect();
      const bigBox = rect.width >= 260 && rect.height >= 150;
      const playable = v.readyState >= 1 || v.currentTime > 0 || (Number.isFinite(v.duration) && v.duration > 3);
      const isTinyMutedDecor = v.muted && !v.controls && !bigBox && (!Number.isFinite(v.duration) || v.duration <= 10);
      if (hasMedia && !isTinyMutedDecor && ((bigBox && (playable || v.controls || !v.muted)) || (!v.muted && playable) || Boolean(firstLazy))) {
        significant = true;
      }
      const elTitle = extractTitleForElement(v);
      addCandidate(v.currentSrc || v.src, false, elTitle, "tag");
      for (const attr of lazyAttrs) addCandidate(v.getAttribute(attr), false, elTitle, "tag");
      v.querySelectorAll("source").forEach((s) => {
        for (const attr of lazyAttrs) addCandidate(s.getAttribute(attr), false, elTitle, "tag");
      });
    });

    document.querySelectorAll("audio").forEach((a) => {
      const firstLazy = lazyAttrs.map((k) => a.getAttribute(k)).find(Boolean) || "";
      const src = a.currentSrc || a.src || firstLazy || a.querySelector("source")?.getAttribute("src") || "";
      const rect = a.getBoundingClientRect();
      if (src || a.readyState >= 1 || a.controls || rect.width >= 80) {
        significant = true;
      }
      const elTitle = extractTitleForElement(a);
      addCandidate(a.currentSrc || a.src, true, elTitle, "tag");
      for (const attr of lazyAttrs) addCandidate(a.getAttribute(attr), true, elTitle, "tag");
      a.querySelectorAll("source").forEach((s) => {
        for (const attr of lazyAttrs) addCandidate(s.getAttribute(attr), true, elTitle, "tag");
      });
    });

    document
      .querySelectorAll('meta[property^="og:video"], meta[property^="og:audio"], meta[name="twitter:player:stream"], link[type*="mpegurl" i]')
      .forEach((m) => {
        const val = m.getAttribute("content") || m.getAttribute("href") || "";
        const isAud = (m.getAttribute("property") || "").includes("audio");
        addCandidate(val, isAud, "", "meta");
      });

    if (
      found.length > 0 ||
      sniffedMedia.length > 0 ||
      document.querySelector(".am-track-list, [data-vid], [data-htmlcode], video, audio")
    ) {
      significant = true;
    }

    domMedia = found;
    hasSignificantPlayer = significant;
    notifyMediaListChanged();
    reportDomMediaToBackground([...sniffedMedia, ...found]);
  }

  async function scanPagePlaylistCandidates() {
    try {
      window.postMessage({ type: PLAYLIST_REQ_TYPE }, "*");
    } catch (_) {}
    await new Promise((r) => setTimeout(r, 45));

    const found = [];
    const seen = new Set();
    const seenCanon = new Set();
    const addCandidate = (rawUrl, isAudioTag, fallbackTitle = "", source = "dom") => {
      const item = extractMediaItemMeta(rawUrl, fallbackTitle, isAudioTag, source);
      if (!item || seen.has(item.url)) return;
      const ck = canonicalMediaKey(item.url);
      if (ck && seenCanon.has(ck)) return;
      seen.add(item.url);
      if (ck) seenCanon.add(ck);
      found.push(item);
    };

    for (const item of sniffedPlaylistMedia || []) {
      addCandidate(item.url, Boolean(item.is_audio), item.title || "", item.source || "sniff");
    }

    const attrNodes = document.querySelectorAll(
      "[data-vid], [data-video], [data-audio], [data-stream], [data-mp3], [data-mp4], [data-m3u8], [data-hls], [data-file], [data-content], [data-htmlcode], [data-src], [data-url]"
    );
    const maxNodes = Math.min(attrNodes.length, 320);
    for (let i = 0; i < maxNodes; i++) {
      const el = attrNodes[i];
      if (el.closest(`#${HOST_ID}`)) continue;
      const elTitle = extractTitleForElement(el);
      for (const attr of ["data-vid", "data-video", "data-audio", "data-stream", "data-mp3", "data-mp4", "data-m3u8", "data-hls", "data-file", "data-content", "data-src", "data-url"]) {
        const raw = el.getAttribute(attr);
        if (!raw) continue;
        addCandidate(raw, attr === "data-audio" || attr === "data-mp3", elTitle, "dom");
      }
      const htmlCode = el.getAttribute("data-htmlcode") || "";
      if (htmlCode) {
        try {
          const u = new URL(htmlCode, location.href);
          const vidParam = u.searchParams.get("vid") || u.searchParams.get("url") || u.searchParams.get("file");
          if (vidParam) addCandidate(vidParam, false, elTitle, "dom");
        } catch (_) {}
      }
    }

    const linkNodes = document.querySelectorAll("a[href]");
    const maxLinks = Math.min(linkNodes.length, 500);
    for (let i = 0; i < maxLinks; i++) {
      const el = linkNodes[i];
      if (el.closest(`#${HOST_ID}`)) continue;
      const href = el.getAttribute("href") || "";
      if (!href || !MEDIA_CANDIDATE_EXT_RE.test(href)) continue;
      addCandidate(href, AUDIO_EXT_RE.test(href), extractTitleForElement(el), "dom");
    }

    for (const sItem of scanScriptMedia()) {
      addCandidate(sItem.url, Boolean(sItem.is_audio), sItem.title || "", "script");
    }

    if (found.length) {
      await sendRuntime({ action: "register_playlist_candidates", items: found.slice(0, 200) });
    }
    return found.slice(0, 200);
  }

  function shouldShowWidget() {
    if (!showMediaButton) return false;
    if (hiddenHosts.has(location.hostname)) return false;
    if (document.fullscreenElement) return false;
    if (detectedMedia.length > 0 || getMergedMediaList().length > 0 || hasSignificantPlayer || Boolean(getMatchingJob())) return true;
    return KNOWN_MEDIA_PAGE_RE.test(location.href);
  }

  function clamp01(v) {
    const n = Number(v);
    if (!Number.isFinite(n)) return 0;
    return Math.min(1, Math.max(0, n));
  }

  function enforceHostLayout() {
    if (!rootHost) return;
    rootHost.style.setProperty("position", "fixed", "important");
    rootHost.style.setProperty("z-index", "2147483640", "important");
    rootHost.style.setProperty("opacity", "1", "important");
    rootHost.style.setProperty("pointer-events", "auto", "important");
    rootHost.style.setProperty("transform", "none", "important");
    const vw = window.innerWidth || document.documentElement?.clientWidth || 0;
    const vh = window.innerHeight || document.documentElement?.clientHeight || 0;
    if (!customPos || vw < 80 || vh < 80) {
      rootHost.style.setProperty("bottom", "22px", "important");
      rootHost.style.setProperty("right", "18px", "important");
      rootHost.style.setProperty("top", "auto", "important");
      rootHost.style.setProperty("left", "auto", "important");
      wrapEl?.classList.remove("align-left", "open-down");
      return;
    }
    const pw = pillBtn?.offsetWidth || rootHost.offsetWidth || 100;
    const ph = pillBtn?.offsetHeight || rootHost.offsetHeight || 30;
    const maxX = Math.max(0, vw - pw - 8);
    const maxY = Math.max(0, vh - ph - 8);
    const left = Math.round(4 + clamp01(customPos.rx) * maxX);
    const top = Math.round(4 + clamp01(customPos.ry) * maxY);
    rootHost.style.setProperty("left", `${left}px`, "important");
    rootHost.style.setProperty("top", `${top}px`, "important");
    rootHost.style.setProperty("right", "auto", "important");
    rootHost.style.setProperty("bottom", "auto", "important");
    if (wrapEl) {
      wrapEl.classList.toggle("align-left", left + pw / 2 < vw / 2);
      wrapEl.classList.toggle("open-down", top + ph / 2 < vh * 0.45);
    }
  }

  function isWidgetClickable(el) {
    if (document.visibilityState !== "visible" || !rootHost || !el) return false;
    const rect = el.getBoundingClientRect();
    return rect.width >= 16 && rect.height >= 16 && rect.bottom > 0 && rect.right > 0;
  }

  function syncRootTheme() {
    if (!wbRoot || !UI) return;
    wbRoot.setAttribute("data-theme", UI.getTheme());
    wbRoot.setAttribute("lang", UI.getLocale());
  }

  function isRedactedUrl(raw) {
    return typeof raw === "string" && (raw.includes("***") || /%2A%2A%2A/i.test(raw));
  }

  function recordRawJobUrls(job) {
    if (!job?.id) return;
    const prev = rawUrlsByJobId.get(job.id) || {};
    const next = { ...prev };
    const fb = job.fallback_url || job.params?.fallback_url;
    const rf = job.referer || job.params?.referer;
    if (job.url && !isRedactedUrl(job.url)) next.url = job.url;
    if (fb && !isRedactedUrl(fb)) next.fallback_url = fb;
    if (rf && !isRedactedUrl(rf)) next.referer = rf;
    if (next.url || next.fallback_url || next.referer) {
      rawUrlsByJobId.set(job.id, next);
      if (rawUrlsByJobId.size > 300) {
        const firstKey = rawUrlsByJobId.keys().next().value;
        if (firstKey) rawUrlsByJobId.delete(firstKey);
      }
    }
  }

  function syncLocalJobs(list) {
    const nextList = Array.isArray(list) ? list : [];
    for (const j of nextList) recordRawJobUrls(j);
    activeJobs = nextList;
  }

  function sameSiteBaseHost(hostA, hostB) {
    if (!hostA || !hostB) return false;
    const a = hostA.toLowerCase();
    const b = hostB.toLowerCase();
    if (a === b) return true;
    const pa = a.split(".");
    const pb = b.split(".");
    if (pa.length < 2 || pb.length < 2) return false;
    return pa.slice(-2).join(".") === pb.slice(-2).join(".");
  }

  function isRedactedUrlMatch(candidate, stored, allowCdnSibling = false) {
    if (!candidate || !stored) return false;
    if (candidate === stored) return true;
    try {
      const c = new URL(candidate);
      const s = new URL(stored);
      if (c.protocol !== s.protocol || c.pathname !== s.pathname) return false;
      const sameOrigin = c.origin === s.origin;
      const cdnSibling =
        allowCdnSibling &&
        !sameOrigin &&
        s.pathname.length > 8 &&
        /\.[a-z0-9]{2,5}$/i.test(s.pathname) &&
        sameSiteBaseHost(c.hostname, s.hostname);
      if (!sameOrigin && !cdnSibling) return false;
      if (cdnSibling && isRedactedUrl(stored)) return true;
      const cKeys = Array.from(new Set(c.searchParams.keys()));
      const sKeys = Array.from(new Set(s.searchParams.keys()));
      if (cKeys.length !== sKeys.length) return false;
      for (const k of sKeys) {
        if (!c.searchParams.has(k)) return false;
        const sVals = s.searchParams.getAll(k);
        const cVals = c.searchParams.getAll(k);
        if (sVals.length !== cVals.length) return false;
        for (let i = 0; i < sVals.length; i++) {
          if (sVals[i] !== "***" && sVals[i] !== cVals[i]) return false;
        }
      }
      return true;
    } catch (_) {
      return false;
    }
  }

  function jobLifecycleRank(j) {
    if (!j) return 0;
    if (j.status === "running" || j.status === "queued") return 4;
    if (j.status === "paused") return 3;
    if (j.status === "completed") return 2;
    return 1;
  }

  function scoreJobMatch(j, pageUrl, mediaUrlSet, mediaFpSet, pageFp) {
    if (!j) return 0;
    if (trackedPageJobIds.has(j.id)) return 4;
    if (pageFp && j.page_fp === pageFp) return 4;
    const raw = rawUrlsByJobId.get(j.id) || {};
    const fb = j.fallback_url || j.params?.fallback_url;
    const rf = j.referer || j.params?.referer;
    const pg = j.page_url || j.params?.page_url;
    if (pg && !isRedactedUrl(pg) && samePageUrl(pg, pageUrl)) return 4;
    const exactCandidates = [raw.url, raw.fallback_url, j.url, fb].filter(Boolean);
    if (exactCandidates.some((u) => samePageUrl(u, pageUrl) || mediaUrlSet.has(u))) {
      return 4;
    }
    if ((j.url_fp && mediaFpSet.has(j.url_fp)) || (j.fb_fp && mediaFpSet.has(j.fb_fp))) {
      return 4;
    }
    if (j.page_fp && pageFp && j.page_fp !== pageFp) {
      return 0;
    }
    if (raw.url && isRedactedUrl(j.url) && !samePageUrl(raw.url, pageUrl) && !mediaUrlSet.has(raw.url)) {
      const refRaw = raw.referer || (!isRedactedUrl(rf) ? rf : "");
      if (!refRaw || !samePageUrl(refRaw, pageUrl)) return 0;
    }
    const mediaUrls = Array.from(mediaUrlSet);
    const storedUrls = [j.url, fb].filter(Boolean);
    if (storedUrls.some((su) => mediaUrls.some((mu) => isRedactedUrlMatch(mu, su, false)))) {
      return 3;
    }
    const refCandidates = [raw.referer, rf].filter(Boolean);
    if (refCandidates.some((ru) => samePageUrl(ru, pageUrl))) {
      return 3;
    }
    if (storedUrls.some((su) => mediaUrls.some((mu) => isRedactedUrlMatch(mu, su, true)))) {
      return 2;
    }
    if (
      storedUrls.some((su) => isRedactedUrlMatch(pageUrl, su, false)) ||
      refCandidates.some((ru) => isRedactedUrlMatch(pageUrl, ru, false)) ||
      (pg && isRedactedUrlMatch(pageUrl, pg, false))
    ) {
      return 1;
    }
    return 0;
  }

  function getMatchingJob() {
    const pageUrl = location.href;
    const pageFp = UI?.urlFingerprint ? UI.urlFingerprint(pageUrl) : "";
    const mediaUrlSet = new Set();
    const mediaFpSet = new Set();
    for (const m of getMergedMediaList()) {
      for (const u of [m.url, ...(Array.isArray(m.aliases) ? m.aliases : [])]) {
        if (!u) continue;
        mediaUrlSet.add(u);
        if (UI?.urlFingerprint) {
          const fp = UI.urlFingerprint(u);
          if (fp) mediaFpSet.add(fp);
        }
      }
    }
    const scored = [];
    for (const j of activeJobs) {
      const score = scoreJobMatch(j, pageUrl, mediaUrlSet, mediaFpSet, pageFp);
      if (score > 0) scored.push({ job: j, score });
    }
    if (!scored.length) return null;
    scored.sort(
      (a, b) =>
        (b.score - a.score) ||
        ((b.job.preset === "playlist_merge" ? 1 : 0) - (a.job.preset === "playlist_merge" ? 1 : 0)) ||
        (jobLifecycleRank(b.job) - jobLifecycleRank(a.job)) ||
        (Number(b.job.created_at || 0) - Number(a.job.created_at || 0))
    );
    return scored[0].job;
  }

  function findJobForMediaItem(m) {
    if (!m?.url || !activeJobs.length) return null;
    const urls = [m.url, ...(Array.isArray(m.aliases) ? m.aliases : [])].filter(Boolean);
    const urlSet = new Set(urls);
    const fpSet = new Set();
    if (UI?.urlFingerprint) {
      for (const u of urls) {
        const fp = UI.urlFingerprint(u);
        if (fp) fpSet.add(fp);
      }
    }
    const matches = [];
    for (const j of activeJobs) {
      if (!j || j.preset === "playlist_merge") continue;
      const raw = rawUrlsByJobId.get(j.id) || {};
      const fb = j.fallback_url || j.params?.fallback_url;
      const exactHit = [raw.url, raw.fallback_url, j.url, fb].some((u) => u && urlSet.has(u));
      const fpHit = (j.url_fp && fpSet.has(j.url_fp)) || (j.fb_fp && fpSet.has(j.fb_fp));
      const redactedHit = !exactHit && !fpHit && [j.url, fb].filter(Boolean).some((su) => urls.some((mu) => isRedactedUrlMatch(mu, su, false)));
      if (exactHit || fpHit || redactedHit) {
        matches.push(j);
      }
    }
    if (!matches.length) return null;
    matches.sort((a, b) => (jobLifecycleRank(b) - jobLifecycleRank(a)) || (Number(b.created_at || 0) - Number(a.created_at || 0)));
    return matches[0];
  }

  function showToast(keyOrText, varsOrWarn = {}, isWarning = false, isError = false, needsReload = false, dupAction = null, extraOpts = null) {
    let payload;
    if (typeof varsOrWarn === "boolean") {
      payload = {
        key: null,
        vars: null,
        rawText: keyOrText,
        isWarning: varsOrWarn,
        isError: isWarning,
        needsReload: Boolean(isError),
        dupAction: null,
        whisperCmdAction: false,
      };
    } else {
      const isKey = Boolean(keyOrText && (keyOrText.startsWith("toast.") || keyOrText.startsWith("label.") || keyOrText.startsWith("clip.")));
      payload = {
        key: isKey ? keyOrText : null,
        vars: isKey ? varsOrWarn : null,
        rawText: isKey ? "" : keyOrText,
        isWarning,
        isError,
        needsReload,
        dupAction: dupAction
          ? {
              jobId: String(dupAction.jobId || ""),
              canOpenFile: Boolean(dupAction.canOpenFile),
              seq: ++dupActionSeq,
            }
          : null,
        whisperCmdAction: Boolean(extraOpts?.whisperCmdAction),
      };
    }
    if (!payload.dupAction) {
      pendingDuplicateRetryPayload = null;
    }
    if (!payload.whisperCmdAction) {
      pendingWhisperInstallCmd = "";
    }
    toastState = payload;
    if (toastTimer) clearTimeout(toastTimer);
    if (!toastState.needsReload) {
      const customTtl = Number(extraOpts?.ttlMs);
      const ttl = Number.isFinite(customTtl) && customTtl > 0
        ? customTtl
        : toastState.dupAction
        ? 14000
        : toastState.whisperCmdAction
        ? 12000
        : 7500;
      toastTimer = setTimeout(() => {
        toastState = null;
        pendingDuplicateRetryPayload = null;
        pendingWhisperInstallCmd = "";
        if (menuOpen) renderMenuBody();
      }, ttl);
    }
    if (menuOpen) renderMenuBody();
  }

  function upsertLocalJob(job) {
    if (!job?.id) return;
    recordRawJobUrls(job);
    const prev = activeJobs.find((j) => j.id === job.id);
    if (prev && Number(job.rev || 0) > 0 && Number(prev.rev || 0) > Number(job.rev || 0)) {
      return;
    }
    const merged = [job, ...activeJobs.filter((j) => j.id !== job.id)];
    const actList = merged.filter((j) => j.status === "running" || j.status === "queued" || j.status === "paused");
    const termList = merged.filter((j) => j.status !== "running" && j.status !== "queued" && j.status !== "paused");
    activeJobs = [...actList, ...termList.slice(0, 120)];
  }

  function updatePillLabel() {
    if (!pillBtn) return;
    const job = getMatchingJob();
    const labelEl = pillBtn.querySelector(".pill-label");
    const dotEl = pillBtn.querySelector(".pill-dot");
    const spdEl = pillBtn.querySelector(".pill-spd");
    if (!labelEl || !dotEl) return;

    pillBtn.classList.toggle("quiet", Boolean(quietButton && !menuOpen));
    pillBtn.setAttribute("aria-expanded", menuOpen ? "true" : "false");

    const mediaCount = getMergedMediaList().length;
    if (job && (job.status === "running" || job.status === "queued")) {
      const pct = Math.round(job.progress || 0);
      labelEl.textContent = `${pct}%`;
      dotEl.className = "pill-dot running";
    } else if (job && job.status === "paused") {
      const pct = Math.round(job.progress || 0);
      labelEl.textContent = t("widget.pillPaused", { pct });
      dotEl.className = "pill-dot paused";
    } else if (job && job.status === "completed") {
      labelEl.textContent = t("widget.pillDone");
      dotEl.className = "pill-dot done";
    } else if (mediaCount > 0) {
      labelEl.textContent = t("widget.pillMedia", { count: mediaCount });
      dotEl.className = "pill-dot ready";
    } else {
      labelEl.textContent = t("widget.pillReady");
      dotEl.className = "pill-dot";
    }

    if (spdEl) {
      const spdEnabled = UI?.getSpeedPrefs?.()?.enabled !== false;
      spdEl.hidden = !spdEnabled;
      spdEl.textContent = `${formatSpd(pageSpeed)}x`;
    }
  }

  function handleStartDownloadResult(res, reqPayload) {
    if (res?.ok && res.duplicate) {
      pendingDuplicateRetryPayload = { ...reqPayload, force_duplicate: true };
      const reason = res.duplicate_reason === "active" ? "active" : "completed";
      const existingId = res.existing_job?.id ? String(res.existing_job.id) : "";
      const canOpenFile = reason === "completed" && Boolean(existingId);
      const dupFile =
        res.existing_job?.filename ||
        (res.existing_job?.final_file
          ? String(res.existing_job.final_file).split(/[\\/]/).filter(Boolean).pop() || ""
          : "") ||
        "";
      showToast(
        reason === "active" ? "toast.dupActive" : "toast.dupCompleted",
        reason === "active" ? {} : { file: dupFile },
        true,
        false,
        false,
        { jobId: existingId, canOpenFile }
      );
      return;
    }
    if (res?.ok && res.job) {
      trackedPageJobIds.add(res.job.id);
      upsertLocalJob(res.job);
      updatePillLabel();
      showToast("toast.started", {}, false, false, false);
      if (menuOpen) renderMenuBody(true);
    } else {
      const needReload = isInvalidatedError(res?.error);
      if (needReload) {
        showToast("toast.needReload", {}, false, true, true);
      } else if (res?.error) {
        showToast(res.error, false, true, false);
      } else {
        showToast("toast.startErr", {}, false, true, false);
      }
    }
  }

  async function triggerDownload(targetUrl, preset, formatId = null, mergeAudio = true, extra = {}) {
    if (!/^https?:\/\//i.test(targetUrl || "")) return;
    if (extra.expectedPageUrl && !samePageUrl(extra.expectedPageUrl, location.href)) {
      showToast("toast.pageChanged", {}, true, false, false);
      return;
    }
    const title = extra.title || getPageTitle();
    let secStart = "";
    let secEnd = "";
    let clipExtra = {};
    if (!extra.split_chapters) {
      if (extra.section_start || extra.section_end) {
        secStart = extra.section_start || "";
        secEnd = extra.section_end || "";
      } else if (extra.allowClip !== false && extra.section_start === undefined && extra.section_end === undefined) {
        const resolved = resolveEffectiveClipPayload();
        if (!resolved.ok) {
          showToast(resolved.errorKey, {}, true, false, false);
          return;
        }
        const segs = resolved.segments;
        if (segs.length > 1) {
          clipExtra = { sections: segs, merge_clips: preset === "clip_gif" ? true : Boolean(clipMerge) };
        } else if (segs.length === 1) {
          secStart = segs[0].start;
          secEnd = segs[0].end;
        }
      }
    }
    showToast("toast.starting", {}, false, false, false);
    const reqPayload = {
      action: "start_download",
      url: targetUrl,
      page_url: location.href,
      title,
      preset,
      format_id: formatId,
      merge_audio: mergeAudio,
      section_start: secStart,
      section_end: secEnd,
      ...clipExtra,
      split_chapters: Boolean(extra.split_chapters),
      use_title_filename: Boolean(extra.useTitleFilename),
      referer: extra.referer || undefined,
      playback_speed: getDownloadSpeed(),
    };
    const res = await sendRuntime(reqPayload);
    handleStartDownloadResult(res, reqPayload);
  }

  async function triggerSendToIdm(targetUrl, mode, formatId = null, expectedPageUrl = null, referer = null) {
    if (!/^https?:\/\//i.test(targetUrl || "") || idmBusy) return;
    if (expectedPageUrl && !samePageUrl(expectedPageUrl, location.href)) {
      showToast("toast.pageChanged", {}, true, false, false);
      return;
    }
    idmBusy = true;
    if (menuOpen) renderMenuBody();
    showToast("toast.idmLoading", {}, false, false, false);
    try {
      const res = await sendRuntime({
        action: "send_to_idm",
        url: targetUrl,
        title: getPageTitle(),
        mode,
        format_id: formatId,
        referer: referer || undefined,
      });
      if (res.ok && res.data) {
        const d = res.data;
        const sizeStr = d.size_text ? ` (${d.size_text})` : "";
        const fileLabel = `${d.filename}${sizeStr}`;
        if (d.warning) {
          showToast("toast.idmWarn", { file: fileLabel, warning: d.warning }, true, false, false);
        } else {
          showToast("toast.idmSent", { file: fileLabel }, false, false, false);
        }
      } else {
        const needReload = isInvalidatedError(res.error);
        if (needReload) {
          showToast("toast.needReload", {}, false, true, true);
        } else if (res.error) {
          showToast(res.error, false, true, false);
        } else {
          showToast("toast.idmErr", {}, false, true, false);
        }
      }
    } finally {
      idmBusy = false;
      if (menuOpen) renderMenuBody();
    }
  }

  async function triggerSaveThumbnail() {
    const pageUrl = location.href;
    if (!/^https?:\/\//i.test(pageUrl) || thumbBusy) return;
    thumbBusy = true;
    if (menuOpen) renderMenuBody();
    showToast("toast.thumbLoading", {}, false, false, false);
    try {
      const res = await sendRuntime({
        action: "save_thumbnail",
        url: pageUrl,
        title: getPageTitle(),
        referer: pageUrl,
      });
      if (res?.ok) {
        showToast("toast.thumbSaved", { file: res.filename || "PNG" }, false, false, false);
      } else {
        const needReload = isInvalidatedError(res?.error);
        if (needReload) {
          showToast("toast.needReload", {}, false, true, true);
        } else if (res?.error) {
          showToast(res.error, false, true, false);
        } else {
          showToast("toast.thumbErr", {}, false, true, false);
        }
      }
    } finally {
      thumbBusy = false;
      if (menuOpen) renderMenuBody();
    }
  }

  async function triggerProbe(forceRefresh = false) {
    const pageUrl = location.href;
    if (!/^https?:\/\//i.test(pageUrl)) return;
    const reqId = ++probeSeq;
    const reqRev = mediaRevision;
    plState.open = false;
    probeCache = { url: pageUrl, open: true, data: null, loading: true, error: null, useKey: false, mediaRev: reqRev };
    renderMenuBody(true);

    await reportDomMediaToBackground([...sniffedMedia, ...domMedia], true);
    if (reqId !== probeSeq || !samePageUrl(pageUrl, location.href)) return;

    const fallbackUrls = getMergedMediaList().slice(0, 25).map((m) => ({
      url: m.url,
      referer: m.referer || pageUrl,
      ext: m.ext || "",
      size: m.size || null,
      is_stream: Boolean(m.is_stream),
      is_audio: Boolean(m.is_audio),
      title: m.title || "",
    }));
    const res = await sendRuntime({ action: "probe_formats", url: pageUrl, fallback_urls: fallbackUrls, referer: pageUrl });
    if (reqId !== probeSeq || !samePageUrl(pageUrl, location.href)) return;
    if (res.ok && res.data) {
      probeCache = {
        url: pageUrl,
        open: probeCache.open,
        data: res.data,
        loading: false,
        error: null,
        useKey: false,
        mediaRev: mediaRevision,
      };
    } else {
      probeCache = {
        url: pageUrl,
        open: probeCache.open,
        data: null,
        loading: false,
        error: res.error || "label.noFormats",
        useKey: !res.error,
        mediaRev: mediaRevision,
      };
    }
    if (menuOpen) renderMenuBody(true);
  }

  function buildLocalPlaylistEntries(extraScanned = []) {
    const base = getMergedMediaList();
    const byUrl = new Map();
    const byCanon = new Map();
    const combined = [];
    const push = (m) => {
      if (!m?.url) return;
      const ck = m.canon_key || canonicalMediaKey(m.url);
      const prev = byUrl.get(m.url) || (ck ? byCanon.get(ck) : null);
      if (prev) {
        if (!prev.title && m.title) prev.title = m.title;
        return;
      }
      const copy = { ...m };
      byUrl.set(copy.url, copy);
      if (ck) byCanon.set(ck, copy);
      combined.push(copy);
    };
    const hasDomOrder = extraScanned.length > 0 || base.some((m) => m.from_dom);
    const orderedBase = hasDomOrder
      ? base
      : base.slice().sort((a, b) => Number(a.first_seen || a.timestamp || 0) - Number(b.first_seen || b.timestamp || 0));
    for (const m of orderedBase) push(m);
    for (const m of extraScanned || []) push(m);
    return combined.slice(0, 200).map((m, idx) => ({
      id: String(idx + 1),
      title: m.title || getShortMediaName(m.url, m.ext),
      url: m.url,
      referer: m.referer || location.href,
      ext: m.ext || "MEDIA",
      is_audio: Boolean(m.is_audio),
      use_title_filename: true,
    }));
  }

  async function triggerProbePlaylist(forceRefresh = false) {
    const pageUrl = location.href;
    if (!/^https?:\/\//i.test(pageUrl)) return;
    if (!forceRefresh && plState.open && samePageUrl(plState.url || "", pageUrl) && (plState.data || plState.error)) {
      if (plState.error || (plState.data?.source === "detected" && plState.mediaRev !== mediaRevision)) {
        forceRefresh = true;
      } else {
        plState.open = false;
        renderMenuBody(true);
        return;
      }
    }
    probeCache.open = false;
    plState.open = true;
    if (!forceRefresh && samePageUrl(plState.url || "", pageUrl) && plState.data?.entries?.length && plState.data.source === "ytdlp") {
      renderMenuBody(true);
      return;
    }
    const reqId = ++plSeq;
    plState.url = pageUrl;
    plState.data = null;
    plState.error = null;
    plState.useKey = false;
    plState.loading = true;
    plState.mediaRev = mediaRevision;
    plState.filterQuery = "";
    plState.lastClickedIdx = null;
    plState.unchecked = new Set();
    plPresetDirty = false;
    renderMenuBody(true);

    await reportDomMediaToBackground([...sniffedMedia, ...domMedia], true);
    const scannedPlaylist = await scanPagePlaylistCandidates();
    if (reqId !== plSeq || !samePageUrl(pageUrl, location.href)) return;

    const localEntries = buildLocalPlaylistEntries(scannedPlaylist);
    const res = await sendRuntime({
      action: "probe_playlist",
      url: pageUrl,
      fallback_items: localEntries,
      referer: pageUrl,
    });
    if (reqId !== plSeq || !samePageUrl(pageUrl, location.href)) return;
    plState.loading = false;
    plState.mediaRev = mediaRevision;
    if (res.ok && res.data && Array.isArray(res.data.entries) && res.data.entries.length > 0) {
      const entries = res.data.entries;
      const allAudio = entries.every((it) => Boolean(it.is_audio));
      const cleanDef = defaultPreset === "clip_gif" ? "best_mp4" : defaultPreset;
      plState.data = res.data;
      plState.preset = allAudio && !cleanDef.startsWith("audio") ? "audio_mp3" : cleanDef;
      plState.mergeTitle = (res.data.title && res.data.title !== "Playlist" ? res.data.title : getPageTitle() || "Playlist").trim();
    } else if (res.ok && res.data) {
      plState.error = "label.noPlaylistItems";
      plState.useKey = true;
    } else {
      plState.error = res.error || "label.noPlaylistItems";
      plState.useKey = !res.error;
    }
    if (menuOpen) renderMenuBody(true);
  }

  async function triggerBrowseFolder() {
    if (browseBusy) return;
    browseBusy = true;
    showToast("toast.browseOpening", {}, false, false, false);
    if (menuOpen) renderMenuBody();
    try {
      const res = await sendRuntime({ action: "browse_folder", initial_dir: downloadDir });
      if (res.ok && res.selected && res.download_dir) {
        downloadDir = res.download_dir;
        if (Array.isArray(res.settings?.recent_dirs)) recentDirs = res.settings.recent_dirs;
        showToast("toast.dirSaved", { dir: downloadDir }, false, false, false);
      } else if (res.ok) {
        showToast("toast.dirUnchanged", {}, false, false, false);
      } else if (res.error) {
        showToast(res.error, false, true, false);
      } else {
        showToast("toast.browseErr", {}, false, true, false);
      }
    } finally {
      browseBusy = false;
      if (menuOpen) renderMenuBody();
    }
  }

  async function triggerCopyFile(btn) {
    const jobId = String(btn?.dataset?.id || "");
    if (!jobId || copyingJobIds.has(jobId)) return;
    copyingJobIds.add(jobId);
    if (menuOpen) renderMenuBody();
    let r;
    try {
      r = await sendRuntime({ action: "copy_file_clipboard", job_id: jobId });
    } finally {
      copyingJobIds.delete(jobId);
      if (menuOpen) renderMenuBody();
    }
    if (r?.ok) {
      const matched = activeJobs.find((j) => j && String(j.id) === jobId);
      const fallbackPath = r.data?.path || matched?.filename || matched?.final_file || "";
      const file =
        r.filename ||
        r.data?.filename ||
        (fallbackPath ? String(fallbackPath).split(/[\\/]/).filter(Boolean).pop() || "" : "") ||
        "file";
      showToast("toast.fileCopied", { file }, false, false, false);
    } else if (isInvalidatedError(r?.error)) {
      showToast("toast.needReload", {}, false, true, true);
    } else if (r?.error) {
      showToast(r.error, false, true, false);
    } else {
      showToast("toast.copyFileErr", {}, false, true, false);
    }
  }

  async function triggerGenerateAiSubtitles(btn) {
    const jobId = String(btn?.dataset?.id || "");
    if (!jobId || aiSubJobIds.has(jobId)) return;
    aiSubJobIds.add(jobId);
    if (menuOpen) renderMenuBody();
    try {
      const r = await sendRuntime({
        action: "generate_ai_subtitles",
        job_id: jobId,
        model: whisperModel,
        lang: whisperLang,
        embed: embedSubs,
      });
      if (r?.missing_whisper) {
        pendingWhisperInstallCmd =
          String(r.whisper_install_cmd || "pip install faster-whisper").trim() || "pip install faster-whisper";
        showToast(
          "toast.aiSubsMissing",
          { cmd: pendingWhisperInstallCmd },
          true,
          false,
          false,
          null,
          { whisperCmdAction: Boolean(pendingWhisperInstallCmd), ttlMs: 12000 }
        );
      } else if (r?.duplicate) {
        showToast("toast.dupActive", {}, true, false, false);
      } else if (r?.ok && r.job) {
        trackedPageJobIds.add(r.job.id);
        upsertLocalJob(r.job);
        updatePillLabel();
        showToast("toast.aiSubsStarted", {}, false, false, false);
        if (menuOpen) renderMenuBody();
      } else if (isInvalidatedError(r?.error)) {
        showToast("toast.needReload", {}, false, true, true);
      } else if (r?.error) {
        showToast(r.error, false, true, false);
      } else {
        showToast("toast.aiSubsErr", {}, false, true, false);
      }
    } finally {
      aiSubJobIds.delete(jobId);
      if (menuOpen) renderMenuBody();
    }
  }

  async function hideCurrentSite() {
    const host = location.hostname;
    if (!host) return;
    hiddenHosts.add(host);
    try {
      const got = await chrome.storage.local.get(["hiddenMediaHosts"]);
      const cur = Array.isArray(got?.hiddenMediaHosts) ? got.hiddenMediaHosts : [];
      if (!cur.includes(host)) {
        await chrome.storage.local.set({ hiddenMediaHosts: [...cur, host] });
      }
    } catch (_) {}
    menuOpen = false;
    audioSliderDragging = false;
    pendingMenuFocus = null;
    menuEl?.classList.remove("open");
    ensureWidget();
  }

  function renderJobActions(j, isRun, isPaused, isDone, isErr) {
    const idAttr = escapeHtml(j.id);
    const isLive = Boolean(j?.is_live);
    const btns = [];
    if (isRun) {
      if (isLive) {
        const stoppingAttr = stoppingLiveIds.has(String(j.id)) ? " disabled" : "";
        btns.push(
          `<button type="button" class="mini-btn btn-warn" data-act="stop-live" data-id="${idAttr}" title="${escapeHtml(t("action.stopSaveLiveTitle"))}"${stoppingAttr}>${icon("stop", 11)}<span>${escapeHtml(t("action.stopSaveLive"))}</span></button>`
        );
      } else {
        btns.push(`<button type="button" class="mini-btn" data-act="pause" data-id="${idAttr}">${icon("pause", 12)}<span>${escapeHtml(t("action.pause"))}</span></button>`);
      }
    } else if (isPaused) {
      btns.push(`<button type="button" class="mini-btn btn-primary" data-act="resume" data-id="${idAttr}">${icon("play", 12)}<span>${escapeHtml(t("action.resume"))}</span></button>`);
    } else if (isErr) {
      btns.push(`<button type="button" class="mini-btn btn-primary" data-act="retry" data-id="${idAttr}">${icon("refresh", 12)}<span>${escapeHtml(t("action.retry"))}</span></button>`);
    }
    if (isDone) {
      btns.push(`<button type="button" class="mini-btn" data-act="open-file" data-id="${idAttr}" title="${escapeHtml(t("action.openFileTitle"))}">${icon("play", 11)}<span>${escapeHtml(t("action.openFile"))}</span></button>`);
      if (j.final_file || j.filename) {
        btns.push(`<button type="button" class="mini-btn" data-act="copy-file" data-id="${idAttr}" title="${escapeHtml(t("action.copyFileTitle"))}"${copyingJobIds.has(String(j.id)) ? " disabled" : ""}>${icon("copy", 12)}<span>${escapeHtml(t("action.copyFile"))}</span></button>`);
      }
      if (isEligibleAiSubJob(j)) {
        btns.push(`<button type="button" class="mini-btn" data-act="ai-sub" data-id="${idAttr}" title="${escapeHtml(t("action.aiSubsTitle"))}"${aiSubJobIds.has(String(j.id)) ? " disabled" : ""}>${icon("subtitles", 11)}<span>${escapeHtml(t("action.aiSubs"))}</span></button>`);
      }
      btns.push(`<button type="button" class="mini-btn btn-primary" data-act="open-folder" data-id="${idAttr}">${icon("folderOpen", 12)}<span>${escapeHtml(t("action.openFolder"))}</span></button>`);
    } else if (isRun || isPaused) {
      btns.push(`<button type="button" class="mini-btn btn-danger" data-act="cancel" data-id="${idAttr}">${icon("x", 12)}<span>${escapeHtml(t("action.cancel"))}</span></button>`);
    }
    return btns.join("");
  }

  function captureMenuFocus() {
    const active = shadow?.activeElement;
    if (!active || !menuEl || !menuEl.contains(active)) {
      if (active && active !== menuEl) pendingMenuFocus = null;
      return null;
    }
    if (active === menuEl) return null;
    if (active.dataset?.act) {
      return {
        kind: "act",
        act: active.dataset.act,
        mode: active.dataset.mode || "",
        fmt: active.dataset.fmt || "",
        id: active.dataset.id || "",
        url: active.dataset.url || "",
        start: active.dataset.start || "",
        end: active.dataset.end || "",
        segIdx: active.dataset.segIdx || "",
        spdScope: active.dataset.spdScope || "",
      };
    }
    if (active.hasAttribute("data-uni-preset")) return { kind: "attr", attr: "data-uni-preset" };
    if (active.hasAttribute("data-recent-dir")) return { kind: "attr", attr: "data-recent-dir" };
    if (active.hasAttribute("data-pl-preset")) return { kind: "attr", attr: "data-pl-preset" };
    if (active.hasAttribute("data-pl-merge")) return { kind: "attr", attr: "data-pl-merge" };
    if (active.hasAttribute("data-pl-del")) return { kind: "attr", attr: "data-pl-del" };
    if (active.hasAttribute("data-pl-num")) return { kind: "attr", attr: "data-pl-num" };
    if (active.hasAttribute("data-pl-title")) return { kind: "attr", attr: "data-pl-title" };
    if (active.hasAttribute("data-pl-filter")) {
      return {
        kind: "plFilter",
        selStart: typeof active.selectionStart === "number" ? active.selectionStart : null,
        selEnd: typeof active.selectionEnd === "number" ? active.selectionEnd : null,
      };
    }
    if (active.hasAttribute("data-apply-speed")) return { kind: "attr", attr: "data-apply-speed" };
    if (active.hasAttribute("data-spd-pref")) return { kind: "attr", attr: "data-spd-pref" };
    if (active.hasAttribute("data-audio-boost")) return { kind: "attr", attr: "data-audio-boost" };
    if (active.hasAttribute("data-clip-merge")) return { kind: "attr", attr: "data-clip-merge" };
    if (active.dataset?.spdChk) return { kind: "spdChk", key: active.dataset.spdChk };
    if (active.dataset?.clip) return { kind: "clip", clip: active.dataset.clip };
    if (active.dataset?.plIdx !== undefined) return { kind: "plIdx", idx: active.dataset.plIdx };
    return null;
  }

  function findMenuFocusTarget(snap) {
    if (!snap || !menuEl) return null;
    if (snap.kind === "act") {
      for (const el of menuEl.querySelectorAll("button[data-act]")) {
        if (
          el.dataset.act === snap.act &&
          (el.dataset.mode || "") === snap.mode &&
          (el.dataset.fmt || "") === snap.fmt &&
          (el.dataset.id || "") === snap.id &&
          (el.dataset.url || "") === snap.url &&
          (el.dataset.start || "") === snap.start &&
          (el.dataset.end || "") === snap.end &&
          (el.dataset.segIdx || "") === (snap.segIdx || "") &&
          (el.dataset.spdScope || "") === (snap.spdScope || "")
        ) {
          return el;
        }
      }
      if (snap.act === "clip-del-seg") {
        const remaining = menuEl.querySelectorAll('button[data-act="clip-del-seg"]');
        if (remaining.length) return remaining[remaining.length - 1];
        return menuEl.querySelector('button[data-act="clip-add-seg"]');
      }
    } else if (snap.kind === "plFilter") {
      return menuEl.querySelector("input[data-pl-filter]");
    } else if (snap.kind === "attr") {
      return menuEl.querySelector(`[${snap.attr}]`);
    } else if (snap.kind === "spdChk") {
      for (const el of menuEl.querySelectorAll("input[data-spd-chk]")) {
        if (el.dataset.spdChk === snap.key) return el;
      }
    } else if (snap.kind === "clip") {
      for (const el of menuEl.querySelectorAll("input[data-clip]")) {
        if (el.dataset.clip === snap.clip) return el;
      }
    } else if (snap.kind === "plIdx") {
      for (const el of menuEl.querySelectorAll("input[data-pl-idx]")) {
        if (el.dataset.plIdx === snap.idx) return el;
      }
    }
    return null;
  }

  function restoreMenuFocus(snap) {
    const chosen = snap || pendingMenuFocus;
    if (!chosen || !menuEl) return;
    if (snap) pendingMenuFocus = snap;
    const target = findMenuFocusTarget(chosen);
    if (target && !target.disabled && typeof target.focus === "function") {
      target.focus({ preventScroll: true });
      if (
        typeof chosen.selStart === "number" &&
        typeof chosen.selEnd === "number" &&
        typeof target.setSelectionRange === "function"
      ) {
        try {
          target.setSelectionRange(chosen.selStart, chosen.selEnd);
        } catch (_) {}
      }
      pendingMenuFocus = null;
    } else if (target && target.disabled) {
      pendingMenuFocus = chosen;
      if (typeof menuEl.focus === "function") {
        menuEl.tabIndex = -1;
        menuEl.focus({ preventScroll: true });
      }
    }
  }

  function captureMenuScroll() {
    if (!menuEl) return null;
    return {
      menu: menuEl.scrollTop || 0,
      media: menuEl.querySelector(".media-list")?.scrollTop || 0,
      pl: menuEl.querySelector(".pl-scroll")?.scrollTop || 0,
      sub: menuEl.querySelector(".subpanel")?.scrollTop || 0,
    };
  }

  function restoreMenuScroll(snap) {
    if (!snap || !menuEl) return;
    if (snap.menu) menuEl.scrollTop = snap.menu;
    const media = menuEl.querySelector(".media-list");
    if (media && snap.media) media.scrollTop = snap.media;
    const pl = menuEl.querySelector(".pl-scroll");
    if (pl && snap.pl) pl.scrollTop = snap.pl;
    const sub = menuEl.querySelector(".subpanel");
    if (sub && snap.sub) sub.scrollTop = snap.sub;
  }

  function buildJobMetricsHtml(job, pct) {
    return [
      `<span class="tabular">${pct}%</span>`,
      job.speed ? `<span class="tabular">${escapeHtml(job.speed)}</span>` : "",
      job.eta ? `<span class="tabular">ETA ${escapeHtml(job.eta)}</span>` : "",
    ]
      .filter(Boolean)
      .join(" · ");
  }

  function patchLiveJobDom(job, otherActive) {
    if (!menuEl) return;
    if (job) {
      const card = menuEl.querySelector(".job-card");
      if (card) {
        const pct = Math.max(0, Math.min(100, Number(job.progress || 0))).toFixed(1);
        const statusStr = UI ? UI.formatJobStatus(job) : (job.status_text || job.status);
        const stEl = card.querySelector(".job-status");
        if (stEl && stEl.textContent !== statusStr) {
          stEl.textContent = statusStr;
          stEl.title = statusStr;
        }
        const metEl = card.querySelector(".job-metrics");
        if (metEl) metEl.innerHTML = buildJobMetricsHtml(job, pct);
        const fillEl = card.querySelector(".progress-fill");
        if (fillEl) fillEl.style.width = `${pct}%`;
      }
    }
    if (queueExpanded && otherActive?.length) {
      otherActive.slice(0, 6).forEach((q) => {
        const qRow = menuEl.querySelector(`.queue-item[data-qid="${CSS.escape(String(q.id))}"]`);
        if (!qRow) return;
        const qPct = Math.round(q.progress || 0);
        const qStatus = UI ? UI.formatJobStatus(q) : (q.status_text || q.status);
        const sub = qRow.querySelector(".queue-sub");
        if (sub) sub.innerHTML = `${escapeHtml(qStatus)} · <span class="tabular">${qPct}%</span>`;
      });
    }
    const mediaBadges = menuEl.querySelectorAll("[data-media-job-pct]");
    if (mediaBadges.length) {
      const pctById = new Map();
      for (const j of activeJobs) {
        if (j?.id != null) pctById.set(String(j.id), Math.round(j.progress || 0));
      }
      mediaBadges.forEach((badge) => {
        const jid = badge.getAttribute("data-media-job-pct");
        if (!jid || !pctById.has(jid)) return;
        const nextText = `${pctById.get(jid)}%`;
        if (badge.textContent !== nextText) badge.textContent = nextText;
      });
    }
  }

  function renderMenuBody(force = false) {
    if (!menuEl) return;
    syncRootTheme();
    const pageUrl = location.href;
    const title = getPageTitle();
    const job = getMatchingJob();
    const otherActive = activeJobs.filter(
      (j) => (!job || j.id !== job.id) && (j.status === "running" || j.status === "queued" || j.status === "paused")
    );
    if (
      !force &&
      (audioSliderDragging || shadow?.activeElement?.matches?.("input:not([type='checkbox']):not([type='range']), select"))
    ) {
      syncLiveSpeedDom();
      patchLiveJobDom(job, otherActive);
      return;
    }
    const focusSnap = captureMenuFocus();
    const mediaList = getMergedMediaList();
    const theme = UI ? UI.getTheme() : "dark";
    const locale = UI ? UI.getLocale() : "en";
    const spdPrefs = UI?.getSpeedPrefs?.() || { enabled: true, showBadge: false, hotkeysEnabled: true, step: 0.1, preferred: 1.5 };
    const nextSig = JSON.stringify({
      theme,
      locale,
      selectedPreset,
      settingsOpen,
      queueExpanded,
      statusCollapsed,
      mediaListCollapsed,
      pageSpeed,
      applyDownloadSpeed,
      clipExpanded,
      clipStartVal,
      clipEndVal,
      clipSegments: clipSegments.map((c) => `${c.start}-${c.end}`).join(","),
      clipMerge,
      abLoopState,
      transformState,
      audioBoost: `${audioBoostState.gainPct}:${audioBoostState.voiceEq}:${audioBoostState.corsBlocked}`,
      spdPrefs,
      pageUrl,
      downloadDir,
      recentDirs,
      supportsIdm,
      idmBusy,
      thumbBusy,
      browseBusy,
      batchBusy,
      copyingJobs: Array.from(copyingJobIds),
      stoppingLiveJobs: Array.from(stoppingLiveIds).sort(),
      aiSubJobs: Array.from(aiSubJobIds).sort(),
      hasPendingDup: Boolean(pendingDuplicateRetryPayload),
      pendingWhisperInstallCmd,
      toastState,
      job: job ? [job.id, job.status, job.status_code, job.preset, Boolean(job.final_file || job.filename), Boolean(job.final_file), Boolean(job.is_live), stoppingLiveIds.has(String(job.id)), aiSubJobIds.has(String(job.id))] : null,
      otherActive: otherActive.slice(0, 6).map((q) => [q.id, q.status, q.status_code, Boolean(q.is_live), stoppingLiveIds.has(String(q.id))]),
      media: mediaList.map((m) => {
        const mj = findJobForMediaItem(m);
        return [m.url, m.size, m.title, mj ? `${mj.id}:${mj.status}:${Boolean(mj.final_file || mj.filename) ? 1 : 0}` : ""];
      }),
      probe: [probeCache.open, probeCache.url, probeCache.loading, probeCache.error, probeCache.data ? 1 : 0],
      pl: [
        plState.open,
        plState.url,
        plState.loading,
        plState.error,
        plState.merge,
        plState.deleteSrc,
        plState.numberPlaylist,
        plState.mergeTitle,
        plState.filterQuery,
        plState.preset,
        Array.from(plState.unchecked).sort((a, b) => a - b),
        plState.data?.entries?.length || 0,
      ],
    });
    if (!force && nextSig === lastMenuSig) {
      patchLiveJobDom(job, otherActive);
      return;
    }
    lastMenuSig = nextSig;
    const scrollSnap = captureMenuScroll();

    const themeTitle = theme === "dark" ? t("action.themeLight") : t("action.themeDark");

    let toastHtml = "";
    if (toastState) {
      const cls = toastState.isError ? "toast err" : toastState.isWarning ? "toast warn" : "toast ok";
      const msgText = toastState.key
        ? t(toastState.key, toastState.vars || {})
        : UI?.translateHostMessage
        ? UI.translateHostMessage(toastState.rawText)
        : toastState.rawText;
      const toastBtns = [];
      if (toastState.needsReload) {
        toastBtns.push(
          `<button type="button" class="mini-btn btn-primary" data-act="reload-page">${icon("refresh", 12)}<span>${escapeHtml(t("action.reloadPage"))}</span></button>`
        );
      }
      if (toastState.dupAction) {
        if (toastState.dupAction.canOpenFile && toastState.dupAction.jobId) {
          toastBtns.push(
            `<button type="button" class="mini-btn" data-act="open-file" data-id="${escapeHtml(toastState.dupAction.jobId)}">${icon("play", 11)}<span>${escapeHtml(t("action.openFile"))}</span></button>`
          );
        }
        if (pendingDuplicateRetryPayload) {
          toastBtns.push(
            `<button type="button" class="mini-btn btn-primary" data-act="dup-force-dl">${icon("download", 11)}<span>${escapeHtml(t("action.downloadAnyway"))}</span></button>`
          );
        }
      }
      if (toastState.whisperCmdAction && pendingWhisperInstallCmd) {
        toastBtns.push(
          `<button type="button" class="mini-btn btn-primary" data-act="copy-whisper-cmd">${icon("copy", 11)}<span>${escapeHtml(t("action.copyCmd"))}</span></button>`
        );
      }
      const toastActionsHtml = toastBtns.length ? `<div class="toast-actions">${toastBtns.join("")}</div>` : "";
      toastHtml = `<div class="${cls}">${escapeHtml(msgText)}${toastActionsHtml}</div>`;
    }

    let jobHtml = "";
    if (job) {
      const pct = Math.max(0, Math.min(100, Number(job.progress || 0))).toFixed(1);
      const isRun = job.status === "running" || job.status === "queued";
      const isPaused = job.status === "paused";
      const isDone = job.status === "completed";
      const isErr = job.status === "failed" || job.status === "cancelled";
      const statusStr = UI ? UI.formatJobStatus(job) : (job.status_text || job.status);
      const metrics = buildJobMetricsHtml(job, pct);

      const collapseLabel = statusCollapsed ? t("action.expand") : t("action.collapse");
      const hiddenQueueChip =
        statusCollapsed && otherActive.length
          ? `<span class="chip tabular" title="${escapeHtml(t("label.activeList", { count: otherActive.length }))}">+${otherActive.length}</span>`
          : "";
      jobHtml = `
        <div class="job-card ${isDone ? "done" : isPaused ? "paused" : isErr ? "err" : ""}${statusCollapsed ? " collapsed" : ""}">
          <div class="job-top">
            <span class="job-status" title="${escapeHtml(statusStr)}">${escapeHtml(statusStr)}</span>
            <span class="job-metrics">${metrics}</span>
            ${hiddenQueueChip}
            <button type="button" class="collapse-btn" data-act="toggle-status" aria-expanded="${statusCollapsed ? "false" : "true"}" title="${escapeHtml(collapseLabel)}" aria-label="${escapeHtml(collapseLabel)}">${icon("chevronDown", 13)}</button>
          </div>
          <div class="progress-track"><div class="progress-fill" style="width:${pct}%"></div></div>
          ${statusCollapsed ? "" : `<div class="job-btns">${renderJobActions(job, isRun, isPaused, isDone, isErr)}</div>`}
        </div>
      `;
    }

    let queueHtml = "";
    if (otherActive.length > 0 && !(job && statusCollapsed)) {
      const itemsHtml = queueExpanded
        ? `<div class="queue-list">${otherActive
            .slice(0, 6)
            .map((q) => {
              const qPct = Math.round(q.progress || 0);
              const qTitle = q.title || q.url;
              const qStatus = UI ? UI.formatJobStatus(q) : (q.status_text || q.status);
              return `
                <div class="queue-item" data-qid="${escapeHtml(q.id)}">
                  <div class="queue-info">
                    <div class="queue-title" title="${escapeHtml(qTitle)}">${escapeHtml(qTitle)}</div>
                    <div class="queue-sub">${escapeHtml(qStatus)} · <span class="tabular">${qPct}%</span></div>
                  </div>
                  <div class="queue-btns">
                    ${
                      q.status === "paused"
                        ? `<button type="button" class="mini-icon-btn" data-act="resume" data-id="${escapeHtml(q.id)}" title="${escapeHtml(t("action.resume"))}" aria-label="${escapeHtml(t("action.resume"))}">${icon("play", 12)}</button>`
                        : q.is_live
                        ? `<button type="button" class="mini-icon-btn warn" data-act="stop-live" data-id="${escapeHtml(q.id)}" title="${escapeHtml(t("action.stopSaveLiveTitle"))}" aria-label="${escapeHtml(t("action.stopSaveLiveTitle"))}"${stoppingLiveIds.has(String(q.id)) ? " disabled" : ""}>${icon("stop", 12)}</button>`
                        : `<button type="button" class="mini-icon-btn" data-act="pause" data-id="${escapeHtml(q.id)}" title="${escapeHtml(t("action.pause"))}" aria-label="${escapeHtml(t("action.pause"))}">${icon("pause", 12)}</button>`
                    }
                    <button type="button" class="mini-icon-btn danger" data-act="cancel" data-id="${escapeHtml(q.id)}" title="${escapeHtml(t("action.cancel"))}" aria-label="${escapeHtml(t("action.cancel"))}">${icon("x", 12)}</button>
                  </div>
                </div>
              `;
            })
            .join("")}</div>`
        : "";
      queueHtml = `
        <div class="queue-wrap">
          <button type="button" class="queue-toggle" data-act="toggle-queue" aria-expanded="${queueExpanded ? "true" : "false"}">
            <span>${escapeHtml(t("label.activeList", { count: otherActive.length }))}</span>
            ${icon("chevronDown", 13)}
          </button>
          ${itemsHtml}
        </div>
      `;
    }

    const rawNameCounts = new Map();
    for (const m of mediaList) {
      const base = m.title || getShortMediaName(m.url, m.ext);
      rawNameCounts.set(base, (rawNameCounts.get(base) || 0) + 1);
    }
    const seenNameIndex = new Map();
    const mediaRows = mediaList
      .map((m) => {
        const baseName = m.title || getShortMediaName(m.url, m.ext);
        let shortName = baseName;
        if ((rawNameCounts.get(baseName) || 0) > 1) {
          const dupIdx = (seenNameIndex.get(baseName) || 0) + 1;
          seenNameIndex.set(baseName, dupIdx);
          let hostTag = "";
          try {
            hostTag = new URL(m.url).hostname.replace(/^www\./i, "");
          } catch (_) {}
          shortName = hostTag ? `${baseName} · ${hostTag} #${dupIdx}` : `${baseName} #${dupIdx}`;
        }
        const sizeStr = formatSize(m.size);
        const idmDisabled = idmBusy || m.is_stream ? "disabled" : "";
        const badgeCls = m.is_stream ? "warn" : m.is_audio ? "audio" : "ok";
        const rowJob = findJobForMediaItem(m);
        const rowCopyBtn =
          rowJob && (rowJob.final_file || rowJob.filename)
            ? `<button type="button" class="mini-icon-btn" data-act="copy-file" data-id="${escapeHtml(rowJob.id)}" data-url="${escapeHtml(m.url)}" title="${escapeHtml(t("action.copyFileTitle"))}" aria-label="${escapeHtml(t("action.copyFileTitle"))}"${copyingJobIds.has(String(rowJob.id)) ? " disabled" : ""}>${icon("copy", 11)}</button>`
            : "";
        const rowDoneBtns =
          rowJob && rowJob.status === "completed"
            ? `<button type="button" class="mini-icon-btn" data-act="open-file" data-id="${escapeHtml(rowJob.id)}" title="${escapeHtml(t("action.openFileTitle"))}" aria-label="${escapeHtml(t("action.openFileTitle"))}">${icon("play", 11)}</button>${rowCopyBtn}<button type="button" class="mini-icon-btn" data-act="open-folder" data-id="${escapeHtml(rowJob.id)}" title="${escapeHtml(t("action.openFolder"))}" aria-label="${escapeHtml(t("action.openFolder"))}">${icon("folderOpen", 11)}</button>`
            : rowJob && (rowJob.status === "running" || rowJob.status === "queued")
            ? `<span class="badge audio tabular" data-media-job-pct="${escapeHtml(rowJob.id)}">${Math.round(rowJob.progress || 0)}%</span>`
            : "";
        return `
          <div class="media-row">
            <div class="media-info">
              <span class="badge ${badgeCls}">${escapeHtml(m.ext || "MEDIA")}</span>
              <span class="media-name" title="${escapeHtml(`${shortName}\n${m.url}`)}">${escapeHtml(shortName)}</span>
              ${sizeStr ? `<span class="media-size tabular">${escapeHtml(sizeStr)}</span>` : ""}
            </div>
            <div class="fmt-btns">
              ${rowDoneBtns}
              <button type="button" class="mini-btn btn-primary" data-act="dl-media" data-url="${escapeHtml(m.url)}" data-title="${escapeHtml(m.title || "")}" data-referer="${escapeHtml(m.referer || "")}" data-page="${escapeHtml(pageUrl)}">${escapeHtml(t("action.download"))}</button>
              <button type="button" class="mini-btn" data-act="dl-media-mp3" data-url="${escapeHtml(m.url)}" data-title="${escapeHtml(m.title || "")}" data-referer="${escapeHtml(m.referer || "")}" data-page="${escapeHtml(pageUrl)}">MP3</button>
              ${supportsIdm ? `<button type="button" class="mini-btn btn-idm" data-act="idm-media" data-url="${escapeHtml(m.url)}" data-referer="${escapeHtml(m.referer || "")}" data-page="${escapeHtml(pageUrl)}" ${idmDisabled}>IDM</button>` : ""}
            </div>
          </div>
        `;
      })
      .join("");

    let probeHtml = "";
    if (probeCache.open && samePageUrl(probeCache.url || "", pageUrl)) {
      if (probeCache.loading) {
        probeHtml = `<div class="panel-state">${escapeHtml(t("label.probingFormats"))}</div>`;
      } else if (probeCache.error) {
        const errText = probeCache.useKey
          ? t(probeCache.error)
          : UI?.translateHostMessage
          ? UI.translateHostMessage(probeCache.error)
          : probeCache.error;
        probeHtml = `<div class="toast warn" style="margin-top:8px">${escapeHtml(errText)}</div>`;
      } else if (probeCache.data) {
      const resolvedUrl = probeCache.data.resolved_url || pageUrl;
      const resolvedReferer = probeCache.data.resolved_referer || pageUrl;
      const vRows = (probeCache.data.video_formats || [])
        .map((f) => {
          const sizeTxt = f.size_text ? ` · ${escapeHtml(f.size_text)}` : "";
          const badge =
            f.has_audio === true
              ? `<span class="badge ok">${escapeHtml(t("label.hasAudio"))}</span>`
              : f.has_audio === false
              ? `<span class="badge warn">${escapeHtml(t("label.videoOnly"))}</span>`
              : `<span class="badge ok">${escapeHtml(String(f.ext || "MEDIA").toUpperCase())}</span>`;
          const idmDisabled = idmBusy || f.idm_compatible === false ? "disabled" : "";
          const targetUrl = f.target_url || resolvedUrl;
          const targetRef = f.referer || resolvedReferer;
          const isDirect = f.is_direct_detected ? "1" : "0";
          return `
            <div class="fmt-row">
              <div class="fmt-info">
                <span class="fmt-lbl" title="${escapeHtml(f.label)}">${escapeHtml(f.label)} <small class="tabular">${escapeHtml(String(f.ext || "").toUpperCase())}${sizeTxt}</small></span>
                ${badge}
              </div>
              <div class="fmt-btns">
                <button type="button" class="mini-btn btn-primary" data-act="dl-fmt" data-fmt="${escapeHtml(f.format_id)}" data-url="${escapeHtml(targetUrl)}" data-referer="${escapeHtml(targetRef)}" data-direct="${isDirect}" data-audio="${f.is_audio ? "1" : "0"}" data-title="${escapeHtml(isDirect === "1" && !/^Stream #\d+$/i.test(String(f.label || "")) ? f.label : title)}" data-page="${escapeHtml(pageUrl)}">${escapeHtml(t("action.download"))}</button>
                ${supportsIdm ? `<button type="button" class="mini-btn btn-idm" data-act="idm-fmt" data-fmt="${escapeHtml(f.format_id)}" data-url="${escapeHtml(targetUrl)}" data-referer="${escapeHtml(targetRef)}" data-direct="${isDirect}" data-page="${escapeHtml(pageUrl)}" ${idmDisabled}>IDM</button>` : ""}
              </div>
            </div>
          `;
        })
        .join("");

      const aRows = (probeCache.data.audio_formats || [])
        .map((f) => {
          const sizeTxt = f.size_text ? ` · ${escapeHtml(f.size_text)}` : "";
          const idmDisabled = idmBusy || f.idm_compatible === false ? "disabled" : "";
          const targetUrl = f.target_url || resolvedUrl;
          const targetRef = f.referer || resolvedReferer;
          const isDirect = f.is_direct_detected ? "1" : "0";
          return `
            <div class="fmt-row">
              <div class="fmt-info">
                <span class="fmt-lbl" title="${escapeHtml(f.label)}">${escapeHtml(f.label)} <small class="tabular">${isDirect === "1" ? escapeHtml(String(f.ext || "").toUpperCase()) : ""}${sizeTxt}</small></span>
                <span class="badge audio">${escapeHtml(t("label.audioBadge"))}</span>
              </div>
              <div class="fmt-btns">
                <button type="button" class="mini-btn btn-primary" data-act="dl-fmt-raw" data-fmt="${escapeHtml(f.format_id)}" data-url="${escapeHtml(targetUrl)}" data-referer="${escapeHtml(targetRef)}" data-direct="${isDirect}" data-audio="1" data-title="${escapeHtml(isDirect === "1" && !/^Stream #\d+$/i.test(String(f.label || "")) ? f.label : title)}" data-page="${escapeHtml(pageUrl)}">${escapeHtml(t("action.download"))}</button>
                ${supportsIdm ? `<button type="button" class="mini-btn btn-idm" data-act="idm-fmt" data-fmt="${escapeHtml(f.format_id)}" data-url="${escapeHtml(targetUrl)}" data-referer="${escapeHtml(targetRef)}" data-direct="${isDirect}" data-page="${escapeHtml(pageUrl)}" ${idmDisabled}>IDM</button>` : ""}
              </div>
            </div>
          `;
        })
        .join("");

      const chapters = probeCache.data.chapters || [];
      const chRows = chapters.length
        ? `<div class="subpanel-head"><span>${escapeHtml(t("label.chapters", { count: chapters.length }))}</span></div>` +
          chapters
            .map((ch) => {
              const st = formatTimeSec(ch.start_time);
              const et = formatTimeSec(ch.end_time);
              const stRaw = formatExactSec(ch.start_time);
              const etRaw = formatExactSec(ch.end_time);
              return `
                <div class="fmt-row">
                  <div class="fmt-info">
                    <span class="fmt-lbl"><span class="tabular">${escapeHtml(ch.index)}.</span> ${escapeHtml(ch.title)} <small class="tabular">${st}–${et}</small></span>
                  </div>
                  <div class="fmt-btns">
                    <button type="button" class="mini-btn btn-primary" data-act="dl-chap" data-url="${escapeHtml(resolvedUrl)}" data-referer="${escapeHtml(resolvedReferer)}" data-page="${escapeHtml(pageUrl)}" data-start="${stRaw}" data-end="${etRaw}" data-title="${escapeHtml(`${title} - ${ch.title}`)}">${escapeHtml(t("action.download"))}</button>
                  </div>
                </div>
              `;
            })
            .join("")
        : "";

      const fmtHead = `<div class="subpanel-head"><span>${escapeHtml(t("action.formats"))}</span><button type="button" class="mini-btn" data-act="refresh-probe" title="${escapeHtml(t("action.refresh"))}" aria-label="${escapeHtml(t("action.refresh"))}">${icon("refresh", 11)}</button></div>`;
      probeHtml = `
        <div class="subpanel">
          ${fmtHead}
          ${vRows || aRows || chRows ? `${vRows}${aRows}${chRows}` : `<div class="panel-state">${escapeHtml(t("label.noFormats"))}</div>`}
        </div>
      `;
      }
    }

    const plPresetDefs = [
      ["best_mp4", t("preset.best_mp4")],
      ["1080p", t("preset.1080p")],
      ["720p", t("preset.720p")],
      ["audio_mp3", t("preset.audio_mp3")],
      ["audio_m4a", t("preset.audio_m4a")],
      ["audio_wav", t("preset.audio_wav")],
    ];
    let playlistHtml = "";
    if (plState.open && samePageUrl(plState.url || "", pageUrl)) {
      if (plState.loading) {
        playlistHtml = `<div class="panel-state">${escapeHtml(t("label.probingPlaylist"))}</div>`;
      } else if (plState.error) {
        const plErrText = plState.useKey
          ? t(plState.error)
          : UI?.translateHostMessage
          ? UI.translateHostMessage(plState.error)
          : plState.error;
        playlistHtml = `<div class="toast warn" style="margin-top:8px">${escapeHtml(plErrText)}</div>`;
      } else if (plState.data?.entries?.length) {
        const entries = plState.data.entries;
        const fq = (plState.filterQuery || "").trim().toLowerCase();
        const selectedCount = entries.reduce((acc, _, idx) => acc + (plState.unchecked.has(idx) ? 0 : 1), 0);
        const pOpts = plPresetDefs
          .map(([v, l]) => `<option value="${v}"${v === plState.preset ? " selected" : ""}>${escapeHtml(l)}</option>`)
          .join("");
        const plRows = entries
          .map((it, idx) => {
            if (fq) {
              const hay = `#${idx + 1} ${it.title || ""}`.toLowerCase();
              if (!hay.includes(fq)) return "";
            }
            const chk = plState.unchecked.has(idx) ? "" : "checked";
            const badgeExt = it.ext ? `<span class="badge ${it.is_audio ? "audio" : "ok"}">${escapeHtml(it.ext)}</span>` : "";
            return `
              <label class="pl-item">
                <input type="checkbox" class="pl-chk" data-pl-idx="${idx}" data-pl-url="${escapeHtml(it.url)}" ${chk} />
                <span class="pl-idx tabular">#${idx + 1}</span>
                ${badgeExt}
                <span class="pl-name" title="${escapeHtml(`${it.title}\n${it.url}`)}">${escapeHtml(it.title)}</span>
              </label>
            `;
          })
          .join("");
        const plDlDis = batchBusy || selectedCount === 0 ? "disabled" : "";
        const dlSelText = t("action.downloadSelectedCount", { count: selectedCount, total: entries.length });
        const filterHtml =
          entries.length >= 6
            ? `<input type="search" class="inp pl-filter-inp" data-pl-filter placeholder="${escapeHtml(t("label.filterPlaylist"))}" value="${escapeHtml(plState.filterQuery || "")}" />`
            : "";
        playlistHtml = `
          <div class="subpanel">
            <div class="subpanel-head">
              <span class="tabular">${escapeHtml(t("action.playlist"))} (${entries.length})</span>
              <div class="inline-actions">
                <button type="button" class="mini-btn" data-act="refresh-pl" title="${escapeHtml(t("action.refresh"))}" aria-label="${escapeHtml(t("action.refresh"))}">${icon("refresh", 11)}</button>
                <button type="button" class="mini-btn" data-act="pl-all">${escapeHtml(t("action.selectAll"))}</button>
                <button type="button" class="mini-btn" data-act="pl-none">${escapeHtml(t("action.clearAll"))}</button>
                <button type="button" class="mini-btn btn-primary" data-act="pl-dl" ${plDlDis}>${icon("download", 12)}<span class="tabular">${escapeHtml(dlSelText)}</span></button>
              </div>
            </div>
            <div class="pl-merge-card">
              <div class="pl-merge-top">
                <label class="pl-chk-lbl">
                  <input type="checkbox" data-pl-merge ${plState.merge ? "checked" : ""} />
                  ${icon("merge", 13)}
                  <span>${escapeHtml(t("label.autoMerge"))}</span>
                </label>
                <select class="preset-sel compact" data-pl-preset>${pOpts}</select>
              </div>
              ${
                plState.merge
                  ? `
                    <label class="pl-chk-lbl">
                      <input type="checkbox" data-pl-del ${plState.deleteSrc ? "checked" : ""} />
                      ${icon("trash", 12)}
                      <span>${escapeHtml(t("label.deleteSources"))}</span>
                    </label>
                    <input type="text" class="inp" data-pl-title placeholder="${escapeHtml(t("label.mergeNamePlaceholder"))}" value="${escapeHtml(plState.mergeTitle)}" />
                  `
                  : `
                    <label class="pl-chk-lbl">
                      <input type="checkbox" data-pl-num ${plState.numberPlaylist ? "checked" : ""} />
                      <span>${escapeHtml(t("label.numberPlaylist"))}</span>
                    </label>
                  `
              }
            </div>
            ${filterHtml}
            <div class="pl-scroll">${plRows || `<div class="panel-state">${escapeHtml(t("label.noPlaylistItems"))}</div>`}</div>
          </div>
        `;
      } else if (plState.data) {
        playlistHtml = `<div class="panel-state">${escapeHtml(t("label.noPlaylistItems"))}</div>`;
      }
    }

    const dirLabel = downloadDir || t("label.defaultDownloads");
    const browseBusyAttr = browseBusy ? "disabled" : "";
    const idmPageTitle = selectedPreset.startsWith("audio") ? t("idm.audio") : t("idm.progressive");
    const idmPageDisabled = idmBusy || selectedPreset === "clip_gif" ? "disabled" : "";
    const presetOpts = [
      ["best_mp4", t("preset.best_mp4")],
      ["1080p", t("preset.1080p")],
      ["720p", t("preset.720p")],
      ["audio_mp3", t("preset.audio_mp3")],
      ["audio_m4a", t("preset.audio_m4a")],
      ["audio_wav", t("preset.audio_wav")],
      ["clip_gif", t("preset.clip_gif")],
    ]
      .map(([v, l]) => `<option value="${v}"${v === selectedPreset ? " selected" : ""}>${escapeHtml(l)}</option>`)
      .join("");

    const prefChoices = [1.25, 1.5, 1.75, 2.0, 2.5, 3.0];
    const prefOpts = prefChoices
      .map((v) => `<option value="${v}"${Math.abs(Number(spdPrefs.preferred || 1.5) - v) < 0.01 ? " selected" : ""}>${formatSpd(v)}x</option>`)
      .join("");
    const curSpdLabel = formatSpd(pageSpeed);
    const activeDlSpd = computeDownloadSpeed(pageSpeed);
    const rawClampedSpd = UI?.clampDownloadSpeed?.(pageSpeed);
    const showSpeedBar = rawClampedSpd !== null && Math.abs(pageSpeed - 1.0) >= 0.01;
    const speedBarHtml = showSpeedBar
      ? `
        <label class="speed-dl-row">
          <input type="checkbox" data-apply-speed ${applyDownloadSpeed ? "checked" : ""} />
          <span>${escapeHtml(t("speed.applyDownload", { speed: formatSpd(rawClampedSpd) }))}</span>
        </label>
      `
      : "";
    const dlBtnLabel = activeDlSpd
      ? `${t("action.download")} · ${formatSpd(activeDlSpd)}x`
      : t("action.download");

    const siteExcluded = isHostExcluded(spdPrefs);
    const hasTransform = Boolean(transformState.rotate || transformState.flipX);
    const holdKeyLabel = String(spdPrefs.holdKey || "h").toUpperCase();
    const holdRateLabel = formatSpd(spdPrefs.holdRate || 2.0);
    const settingsHtml = settingsOpen
      ? `
        <div class="settings-drawer">
          <div class="drawer-actions-row">
            <button type="button" class="mini-btn" data-act="toggle-theme" title="${escapeHtml(themeTitle)}">
              ${UI ? UI.renderThemeIcon(theme) : icon("moon", 13)}
              <span>${escapeHtml(t(theme === "dark" ? "speed.themeLight" : "speed.themeDark"))}</span>
            </button>
            <button type="button" class="mini-btn" data-act="toggle-lang" title="${escapeHtml(t("action.langTitle"))}">
              ${icon("globe", 13)}
              <span>${escapeHtml(t("action.langTarget"))}</span>
            </button>
            <button type="button" class="mini-btn" data-act="hide-site" title="${escapeHtml(t("action.hideSite"))}">
              ${icon("eyeOff", 13)}
              <span>${escapeHtml(t("speed.hideSite"))}</span>
            </button>
            <button type="button" class="mini-btn" data-act="open-manager" title="${escapeHtml(t("action.openManager"))}">
              ${icon("external", 13)}
              <span>${escapeHtml(t("speed.manager"))}</span>
            </button>
          </div>
          <div class="drawer-tools" aria-label="${escapeHtml(t("tools.title"))}">
            <button type="button" class="mini-btn tool-chip" data-act="tool-shot" title="${escapeHtml(t("tools.shotTitle"))}">${icon("camera", 12)}<span>${escapeHtml(t("tools.shot"))}</span></button>
            <button type="button" class="mini-btn tool-chip" data-act="tool-thumb" title="${escapeHtml(t("action.saveThumbTitle"))}" ${thumbBusy ? "disabled" : ""}>${icon("image", 12)}<span>${escapeHtml(t("action.saveThumb"))}</span></button>
            <button type="button" class="mini-btn tool-chip" data-act="tool-pip" title="${escapeHtml(t("tools.pipTitle"))}">${icon("pip", 12)}<span>${escapeHtml(t("tools.pip"))}</span></button>
            <button type="button" class="mini-btn tool-chip" data-act="tool-rotate" aria-pressed="${transformState.rotate ? "true" : "false"}" title="${escapeHtml(t("tools.rotateTitle"))}">${icon("rotateCw", 12)}<span>${escapeHtml(t("tools.rotate"))}</span></button>
            <button type="button" class="mini-btn tool-chip" data-act="tool-flip" aria-pressed="${transformState.flipX ? "true" : "false"}" title="${escapeHtml(t("tools.flipTitle"))}">${icon("flipH", 12)}<span>${escapeHtml(t("tools.flip"))}</span></button>
            ${hasTransform ? `<button type="button" class="mini-btn icon-only" data-act="tool-reset-transform" title="${escapeHtml(t("tools.resetTitle"))}" aria-label="${escapeHtml(t("tools.resetTitle"))}">↺</button>` : ""}
          </div>
          <div class="drawer-audio">
            <div class="drawer-audio-head">
              <span class="drawer-lbl">${icon("volume", 13)}<span>${escapeHtml(t("audio.boost"))}</span></span>
              <div class="drawer-audio-ctrls">
                <span class="spd-val tabular" data-audio-pct-lbl>${audioBoostState.gainPct}%</span>
                <button type="button" class="mini-btn tool-chip" data-act="toggle-voice-eq" aria-pressed="${audioBoostState.voiceEq ? "true" : "false"}" title="${escapeHtml(t("audio.voiceEqTitle"))}">${escapeHtml(t("audio.voiceEq"))}</button>
                <button type="button" class="spd-step-btn" data-act="audio-boost-reset" title="${escapeHtml(t("audio.reset"))}" ${audioBoostState.gainPct === 100 && !audioBoostState.voiceEq ? "disabled" : ""}>↺</button>
              </div>
            </div>
            <input type="range" class="boost-range" data-audio-boost min="100" max="400" step="25" value="${audioBoostState.gainPct}" aria-label="${escapeHtml(t("audio.boost"))}" />
          </div>
          <div class="drawer-speed">
            <div class="drawer-spd-head">
              <span class="drawer-lbl">${icon("keyboard", 13)}<span>${escapeHtml(t("speed.title"))}</span></span>
              <div class="spd-stepper">
                <button type="button" class="spd-step-btn" data-act="spd-down" data-spd-scope="drawer" aria-label="${escapeHtml(t("badge.slower"))}">−</button>
                <span class="spd-val tabular">${escapeHtml(curSpdLabel)}x</span>
                <button type="button" class="spd-step-btn" data-act="spd-up" data-spd-scope="drawer" aria-label="${escapeHtml(t("badge.faster"))}">+</button>
                <button type="button" class="spd-step-btn" data-act="spd-reset" title="${escapeHtml(t("speed.reset"))}" ${Math.abs(pageSpeed - 1.0) < 0.01 ? "disabled" : ""}>↺</button>
                <button type="button" class="spd-step-btn fav" data-act="spd-fav" aria-pressed="${Math.abs(pageSpeed - Number(spdPrefs.preferred || 1.5)) < 0.01 ? "true" : "false"}" title="${escapeHtml(t("speed.preferred"))}">G</button>
              </div>
            </div>
            <div class="drawer-spd-toggles">
              <label class="pl-chk-lbl"><input type="checkbox" data-spd-chk="enabled" ${spdPrefs.enabled !== false ? "checked" : ""} /><span>${escapeHtml(t("speed.enable"))}</span></label>
              <label class="pl-chk-lbl"><input type="checkbox" data-spd-chk="showBadge" ${Boolean(spdPrefs.showBadge) ? "checked" : ""} /><span>${escapeHtml(t("speed.showBadge"))}</span></label>
              <label class="pl-chk-lbl"><input type="checkbox" data-spd-chk="hotkeysEnabled" ${spdPrefs.hotkeysEnabled !== false ? "checked" : ""} /><span>${escapeHtml(t("speed.hotkeys"))}</span></label>
              <label class="pl-chk-lbl"><input type="checkbox" data-spd-chk="remember" ${spdPrefs.remember ? "checked" : ""} /><span>${escapeHtml(t("speed.rememberShort"))}</span></label>
            </div>
            <div class="drawer-spd-footer">
              <label class="pl-chk-lbl"><input type="checkbox" data-spd-chk="holdSpeedEnabled" ${spdPrefs.holdSpeedEnabled !== false ? "checked" : ""} /><span>${escapeHtml(t("speed.holdShort", { key: holdKeyLabel, rate: holdRateLabel }))}</span></label>
              <div class="spd-foot-actions">
                <select class="preset-sel compact" data-spd-pref aria-label="${escapeHtml(t("speed.preferred"))}">${prefOpts}</select>
                <button type="button" class="mini-btn" data-act="toggle-site-speed" aria-pressed="${siteExcluded ? "true" : "false"}">${escapeHtml(t(siteExcluded ? "speed.siteEnable" : "speed.siteDisable"))}</button>
              </div>
            </div>
            <div class="hotkey-hint tabular">${escapeHtml(UI?.formatHotkeyLegend?.(spdPrefs) || t("speed.hotkeyLegend"))}</div>
          </div>
        </div>
      `
      : "";

    const recentDirOpts =
      Array.isArray(recentDirs) && recentDirs.length > 1
        ? `<select class="preset-sel compact" data-recent-dir aria-label="${escapeHtml(t("label.recentFolders"))}" title="${escapeHtml(t("label.recentFolders"))}" style="max-width:120px">${recentDirs
            .map((d) => {
              const name = String(d).split(/[\\/]/).filter(Boolean).pop() || d;
              const sel = d === downloadDir ? " selected" : "";
              return `<option value="${escapeHtml(d)}" title="${escapeHtml(d)}"${sel}>${escapeHtml(name)}</option>`;
            })
            .join("")}</select>`
        : "";
    const clipSummary = renderClipSummaryHtml();
    const clipSegsSectionHtml =
      clipSegments.length > 0
        ? `
          <div class="clip-seg-list">
            ${clipSegments
              .map(
                (seg, idx) =>
                  `<span class="clip-seg-chip tabular"><span class="clip-seg-idx">#${idx + 1}</span> <span>${escapeHtml(seg.start)}–${escapeHtml(seg.end)}</span><button type="button" class="clip-seg-del" data-act="clip-del-seg" data-seg-idx="${idx}" title="${escapeHtml(t("clip.removeSegment"))}" aria-label="${escapeHtml(t("clip.removeSegment"))}">×</button></span>`
              )
              .join("")}
          </div>
          <div class="clip-merge-slot" style="display:contents">${renderClipMergeRowHtml()}</div>
        `
        : "";
    const clipHtml = clipExpanded
      ? `
        <div class="clip-card">
          <div class="clip-row">
            <button type="button" class="mini-btn clip-mark" data-act="clip-set-a" title="${escapeHtml(t("clip.setA"))}">A</button>
            <input type="text" class="inp tabular" data-clip="start" placeholder="${escapeHtml(t("label.clipFrom"))}" aria-label="${escapeHtml(t("label.clipFrom"))}" value="${escapeHtml(clipStartVal)}" />
            <span class="clip-sep">–</span>
            <input type="text" class="inp tabular" data-clip="end" placeholder="${escapeHtml(t("label.clipTo"))}" aria-label="${escapeHtml(t("label.clipTo"))}" value="${escapeHtml(clipEndVal)}" />
            <button type="button" class="mini-btn clip-mark" data-act="clip-set-b" title="${escapeHtml(t("clip.setB"))}">B</button>
            <button type="button" class="mini-btn clip-add" data-act="clip-add-seg" title="${escapeHtml(t("clip.addSegmentTitle"))}">${escapeHtml(t("clip.addSegment"))}</button>
          </div>
          <div class="clip-subrow">
            <div class="clip-frames">
              <button type="button" class="mini-btn" data-act="frame-back" title="${escapeHtml(t("clip.stepBackTitle"))}">${icon("stepBack", 11)}<span>${escapeHtml(t("clip.stepBack"))}</span></button>
              <button type="button" class="mini-btn" data-act="frame-fwd" title="${escapeHtml(t("clip.stepForwardTitle"))}"><span>${escapeHtml(t("clip.stepForward"))}</span>${icon("stepForward", 11)}</button>
            </div>
            <button type="button" class="mini-btn ab-btn" data-act="toggle-ab-loop" aria-pressed="${abLoopState.active ? "true" : "false"}">${icon("repeat", 12)}<span>${escapeHtml(t(abLoopState.active ? "clip.loopActive" : "clip.loop"))}</span></button>
          </div>
          ${clipSegsSectionHtml}
        </div>
      `
      : "";

    menuEl.innerHTML = `
      <div class="menu-head">
        <div class="menu-title" title="${escapeHtml(title)}">${escapeHtml(title)}</div>
        <div class="head-actions">
          <button type="button" class="icon-btn" data-act="toggle-settings" aria-expanded="${settingsOpen ? "true" : "false"}" title="${escapeHtml(t("action.settings"))}" aria-label="${escapeHtml(t("action.settings"))}">${icon("settings", 14)}</button>
          <button type="button" class="icon-btn" data-act="close" title="${escapeHtml(t("action.close"))}" aria-label="${escapeHtml(t("action.close"))}">${icon("x", 14)}</button>
        </div>
      </div>
      ${settingsHtml}
      ${toastHtml}
      ${jobHtml}
      ${queueHtml}
      <div class="dir-bar">
        <div class="dir-info" title="${escapeHtml(dirLabel)}">
          ${icon("folder", 14)}
          ${recentDirOpts || `<span class="dir-path">${escapeHtml(dirLabel)}</span>`}
        </div>
        <div class="dir-btns">
          <button type="button" class="mini-btn" data-act="browse-folder" ${browseBusyAttr}>${escapeHtml(t("action.browse"))}</button>
          <button type="button" class="mini-btn" data-act="open-current-dir">${escapeHtml(t("action.open"))}</button>
        </div>
      </div>
      <div class="section-row">
        <span class="section-lbl tabular">${escapeHtml(t("label.detectedMedia", { count: mediaList.length }))}</span>
        <div class="section-right">
          ${mediaList.length ? `<button type="button" class="link-btn" data-act="clear-detected">${escapeHtml(t("action.clear"))}</button>` : ""}
          <button type="button" class="collapse-btn" data-act="toggle-media-list" aria-expanded="${mediaListCollapsed ? "false" : "true"}" title="${escapeHtml(t(mediaListCollapsed ? "action.expand" : "action.collapse"))}" aria-label="${escapeHtml(t(mediaListCollapsed ? "action.expand" : "action.collapse"))}">${icon("chevronDown", 13)}</button>
        </div>
      </div>
      ${
        mediaListCollapsed
          ? ""
          : `<div class="media-list">${mediaRows || `<div class="panel-state">${escapeHtml(t("label.noDetectedMedia"))}</div>`}</div>`
      }
      <div class="section-row" style="margin-top:9px">
        <span class="section-lbl">${escapeHtml(t("label.pageExtract"))}</span>
      </div>
      <div class="primary-row">
        <select class="preset-sel" data-uni-preset aria-label="${escapeHtml(t("label.pageExtract"))}">${presetOpts}</select>
        <button type="button" class="btn-primary" data-act="preset-go">
          ${icon("download", 14)}
          <span class="tabular">${escapeHtml(dlBtnLabel)}</span>
        </button>
        ${supportsIdm ? `<button type="button" class="btn-idm" data-act="idm-page" title="${escapeHtml(idmPageTitle)}" aria-label="${escapeHtml(idmPageTitle)}" ${idmPageDisabled}>${icon("bolt", 13)}<span>IDM</span></button>` : ""}
      </div>
      <div class="speed-dl-slot" style="display:contents">${speedBarHtml}</div>
      <div class="subtools-row">
        <button type="button" class="tool-btn" data-act="probe" aria-pressed="${probeCache.open && samePageUrl(probeCache.url || "", pageUrl) ? "true" : "false"}">
          ${icon("sliders", 13)}
          <span>${escapeHtml(t("action.formats"))}</span>
        </button>
        <button type="button" class="tool-btn" data-act="toggle-clip" aria-pressed="${clipExpanded ? "true" : "false"}">
          ${icon("scissors", 13)}
          <span>${escapeHtml(t("action.clip"))}</span>
          ${clipSummary}
        </button>
        <button type="button" class="tool-btn" data-act="toggle-playlist" aria-pressed="${plState.open && samePageUrl(plState.url || "", pageUrl) ? "true" : "false"}">
          ${icon("list", 13)}
          <span>${escapeHtml(plState.data?.entries?.length && samePageUrl(plState.url || "", pageUrl) ? `${t("action.playlist")} (${plState.data.entries.length})` : t("action.playlist"))}</span>
        </button>
        <div class="spd-inline" role="group" aria-label="${escapeHtml(t("speed.title"))}" title="${escapeHtml(t("speed.title"))}">
          <button type="button" class="spd-step-btn" data-act="spd-down" data-spd-scope="inline" aria-label="${escapeHtml(t("badge.slower"))}">−</button>
          <span class="spd-val tabular">${escapeHtml(curSpdLabel)}x</span>
          <button type="button" class="spd-step-btn" data-act="spd-up" data-spd-scope="inline" aria-label="${escapeHtml(t("badge.faster"))}">+</button>
        </div>
      </div>
      ${clipHtml}
      ${probeHtml}
      ${playlistHtml}
    `;
    displayedDownloadSpeed = activeDlSpd;
    restoreMenuScroll(scrollSnap);
    restoreMenuFocus(focusSnap);
  }

  const WIDGET_CSS = `
    :host {
      position: fixed;
      bottom: 22px;
      right: 18px;
      z-index: 2147483640;
      user-select: none;
    }
    .wb-root, .wb-root * { box-sizing: border-box; }
    .wb-root {
      font-family: "Plus Jakarta Sans", "Inter", "Segoe UI", system-ui, -apple-system, sans-serif;
      font-size: 12.5px;
      line-height: 1.4;
      color: var(--text-primary);
    }
    .wb-root svg { display: block; flex-shrink: 0; }
    .wb-root button, .wb-root select, .wb-root input { font-family: inherit; }
    .wb-root button:focus-visible, .wb-root select:focus-visible, .wb-root input:focus-visible {
      outline: 2px solid var(--focus-ring);
      outline-offset: 1px;
    }
    .wrap { position: relative; display: inline-flex; flex-direction: column; align-items: flex-end; }
    .pill {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      height: 30px;
      padding: 0 10px;
      border-radius: 999px;
      border: 1px solid rgba(255, 255, 255, 0.24);
      background: rgba(15, 23, 42, 0.62);
      backdrop-filter: blur(6px);
      color: #f8fafc;
      text-shadow: 0 1px 2px rgba(0, 0, 0, 0.45);
      font-weight: 600;
      font-size: 12px;
      cursor: pointer;
      touch-action: none;
      box-shadow: 0 2px 10px rgba(0, 0, 0, 0.18);
      transition: transform 0.12s ease, background 0.14s ease, border-color 0.14s ease, opacity 0.18s ease;
    }
    .pill.quiet { opacity: 0.78; }
    .pill:hover, .pill.quiet:hover, .pill[aria-expanded="true"] {
      opacity: 1;
      text-shadow: none;
      background: var(--bg-surface);
      border-color: var(--accent);
      box-shadow: var(--shadow-popover);
      color: var(--text-primary);
      transform: translateY(-1px);
    }
    .pill.dragging {
      cursor: grabbing;
      opacity: 1;
      text-shadow: none;
      background: var(--bg-surface);
      border-color: var(--accent);
      box-shadow: 0 4px 16px rgba(37, 99, 235, 0.35);
      color: var(--text-primary);
      transform: scale(1.03);
    }
    .pill:hover .pill-label, .pill[aria-expanded="true"] .pill-label, .pill.dragging .pill-label {
      color: var(--text-primary);
      text-shadow: none;
    }
    .pill-dot { width: 8px; height: 8px; border-radius: 50%; background: var(--accent); flex-shrink: 0; }
    .pill-dot.ready { background: var(--idm); }
    .pill-dot.running { background: var(--idm); box-shadow: 0 0 6px var(--idm); }
    .pill-dot.paused { background: var(--warning); box-shadow: 0 0 6px var(--warning); }
    .pill-dot.done { background: var(--success); }
    .pill-spd {
      padding-left: 6px;
      margin-left: 1px;
      border-left: 1px solid rgba(255, 255, 255, 0.28);
      font-size: 11px;
      font-weight: 700;
      letter-spacing: -0.01em;
      white-space: nowrap;
    }
    .pill-spd[hidden] { display: none; }
    .pill:hover .pill-spd, .pill[aria-expanded="true"] .pill-spd, .pill.dragging .pill-spd {
      animation: none;
      color: var(--accent);
      border-left-color: var(--border-divider);
      text-shadow: none;
    }

    .menu {
      display: none;
      position: absolute;
      bottom: calc(100% + 8px);
      right: 0;
      margin-bottom: 0;
      width: min(368px, calc(100vw - 16px));
      max-height: min(490px, calc(100vh - 32px));
      overflow-y: auto;
      background: var(--bg-surface);
      border: 1px solid var(--border-control);
      border-radius: 12px;
      padding: 12px;
      box-shadow: var(--shadow-popover);
      color: var(--text-primary);
    }
    .menu.open { display: block; }
    .wrap.align-left .menu { right: auto; left: 0; }
    .wrap.open-down .menu { bottom: auto; top: calc(100% + 8px); }
    .menu-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      margin-bottom: 10px;
      padding-bottom: 8px;
      border-bottom: 1px solid var(--border-divider);
    }
    .menu-title {
      font-weight: 600;
      font-size: 12.5px;
      color: var(--text-primary);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
      min-width: 0;
    }
    .head-actions { display: flex; align-items: center; gap: 4px; flex-shrink: 0; }
    .icon-btn, .lang-btn, .mini-icon-btn {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      height: 26px;
      border-radius: 7px;
      border: 1px solid var(--border-control);
      background: var(--bg-subtle);
      color: var(--text-secondary);
      cursor: pointer;
      transition: background 0.12s, color 0.12s, border-color 0.12s;
    }
    .icon-btn { width: 26px; padding: 0; }
    .mini-icon-btn { width: 24px; height: 24px; padding: 0; border-radius: 6px; }
    .icon-btn.wide { width: 32px; height: 32px; border-radius: 8px; }
    .lang-btn { padding: 0 7px; font-size: 11px; font-weight: 600; letter-spacing: 0.02em; }
    .icon-btn:hover, .lang-btn:hover, .mini-icon-btn:hover, .icon-btn[aria-expanded="true"], .icon-btn[aria-pressed="true"] { background: var(--bg-hover); color: var(--text-primary); }
    .icon-btn[aria-expanded="true"], .icon-btn[aria-pressed="true"] { border-color: var(--accent); background: var(--accent-soft); color: var(--accent); }
    .mini-icon-btn.warn { background: var(--warning-soft); border-color: var(--warning); color: var(--warning); }
    .mini-icon-btn.warn:hover:not(:disabled) { background: var(--warning-soft); filter: brightness(0.95); }
    .wb-root[data-theme="dark"] .mini-icon-btn.warn:hover:not(:disabled) { filter: brightness(1.1); }
    .mini-icon-btn.danger:hover { background: var(--danger-soft); border-color: var(--danger); color: var(--danger); }
    .settings-drawer {
      background: var(--bg-subtle);
      border: 1px solid var(--border-control);
      border-radius: 9px;
      padding: 8px 9px;
      margin-bottom: 9px;
      display: flex;
      flex-direction: column;
      gap: 8px;
    }
    .drawer-actions-row { display: flex; flex-wrap: wrap; gap: 5px; }
    .drawer-actions-row .mini-btn { flex: 1 1 auto; }
    .drawer-speed {
      border-top: 1px solid var(--border-divider);
      padding-top: 7px;
      display: flex;
      flex-direction: column;
      gap: 6px;
    }
    .drawer-spd-head { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
    .drawer-lbl {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      font-size: 11px;
      font-weight: 600;
      color: var(--text-secondary);
    }
    .spd-stepper { display: inline-flex; align-items: center; gap: 3px; }
    .spd-step-btn {
      min-width: 22px;
      height: 22px;
      padding: 0 5px;
      border-radius: 6px;
      border: 1px solid var(--border-control);
      background: var(--bg-surface);
      color: var(--text-primary);
      font-size: 11px;
      font-weight: 600;
      cursor: pointer;
    }
    .spd-step-btn:hover:not(:disabled) { background: var(--bg-hover); }
    .spd-step-btn.fav[aria-pressed="true"] {
      background: var(--accent-soft);
      border-color: var(--accent);
      color: var(--accent);
    }
    .spd-val { min-width: 36px; text-align: center; font-size: 11.5px; font-weight: 600; color: var(--text-primary); }
    .drawer-tools {
      border-top: 1px solid var(--border-divider);
      padding-top: 7px;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 4px;
    }
    .drawer-tools .tool-chip { flex: 1 1 auto; min-width: 0; height: 25px; padding: 0 6px; font-size: 11px; }
    .drawer-tools .tool-chip[aria-pressed="true"] {
      background: var(--accent-soft);
      border-color: var(--accent);
      color: var(--accent);
    }
    .drawer-tools .icon-only { flex: 0 0 25px; height: 25px; padding: 0; }
    .drawer-audio {
      border-top: 1px solid var(--border-divider);
      padding-top: 7px;
      display: flex;
      flex-direction: column;
      gap: 6px;
      font-family: "Plus Jakarta Sans", system-ui, -apple-system, sans-serif;
    }
    .drawer-audio-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 6px;
    }
    .drawer-audio-ctrls {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      flex-shrink: 0;
    }
    .drawer-audio .spd-val {
      min-width: 38px;
      font-variant-numeric: tabular-nums;
    }
    .drawer-audio .tool-chip {
      height: 22px;
      padding: 0 7px;
      font-size: 11px;
    }
    .drawer-audio .tool-chip[aria-pressed="true"] {
      background: var(--accent-soft);
      border-color: var(--accent);
      color: var(--accent);
    }
    .boost-range {
      width: 100%;
      height: 18px;
      margin: 0;
      accent-color: var(--accent);
      cursor: pointer;
    }
    .drawer-spd-toggles {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      align-items: center;
      gap: 5px 8px;
    }
    .drawer-spd-toggles .pl-chk-lbl { min-width: 0; font-size: 11px; }
    .drawer-spd-toggles .pl-chk-lbl span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .drawer-spd-footer {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 6px;
    }
    .drawer-spd-footer .pl-chk-lbl { min-width: 0; font-size: 11px; }
    .spd-foot-actions { display: inline-flex; align-items: center; gap: 4px; flex-shrink: 0; }
    .drawer-spd-footer .mini-btn[aria-pressed="true"] {
      background: var(--accent-soft);
      border-color: var(--accent);
      color: var(--accent);
    }
    .pl-chk-lbl { display: inline-flex; align-items: center; gap: 5px; font-size: 11.5px; color: var(--text-primary); cursor: pointer; }
    .preset-sel.compact { flex: 0 0 auto; height: 26px; font-size: 11px; padding: 0 6px; }
    .hotkey-hint {
      font-size: 10.5px;
      color: var(--text-muted);
      background: var(--bg-canvas);
      border: 1px solid var(--border-divider);
      border-radius: 6px;
      padding: 4px 7px;
    }
    .speed-dl-row {
      display: flex;
      align-items: center;
      gap: 6px;
      margin: 0 0 7px;
      padding: 5px 8px;
      border-radius: 7px;
      background: var(--accent-soft);
      border: 1px solid var(--border-control);
      color: var(--text-primary);
      font-size: 11.5px;
      font-weight: 500;
      cursor: pointer;
    }

    .toast {
      padding: 8px 10px;
      border-radius: 8px;
      font-size: 11.5px;
      margin-bottom: 8px;
      line-height: 1.35;
      border: 1px solid transparent;
      overflow-wrap: anywhere;
      word-break: break-word;
    }
    .toast-actions { margin-top: 6px; display: flex; justify-content: flex-end; gap: 5px; flex-wrap: wrap; }
    .toast-actions .mini-btn { max-width: 100%; }
    .toast.ok { background: var(--success-soft); border-color: var(--success); color: var(--text-primary); }
    .toast.warn { background: var(--warning-soft); border-color: var(--warning); color: var(--text-primary); }
    .toast.err { background: var(--danger-soft); border-color: var(--danger); color: var(--text-primary); }

    .job-card {
      background: var(--bg-subtle);
      border: 1px solid var(--border-control);
      border-radius: 9px;
      padding: 8px 9px;
      margin-bottom: 8px;
    }
    .job-card.done { border-color: var(--success); }
    .job-card.paused { border-color: var(--warning); }
    .job-card.err { border-color: var(--danger); }
    .job-top {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      font-size: 11.5px;
      margin-bottom: 5px;
    }
    .job-status {
      color: var(--text-primary);
      font-weight: 500;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
      min-width: 0;
    }
    .job-metrics { color: var(--text-secondary); font-size: 11px; flex-shrink: 0; }
    .progress-track { height: 5px; border-radius: 999px; background: var(--border-divider); overflow: hidden; }
    .progress-fill {
      height: 100%;
      width: 0%;
      border-radius: 999px;
      background: var(--accent);
      transition: width 0.2s ease;
    }
    .job-card.done .progress-fill { background: var(--success); }
    .job-card.paused .progress-fill { background: var(--warning); }
    .job-card.err .progress-fill { background: var(--danger); }
    .job-btns { display: flex; justify-content: flex-end; flex-wrap: wrap; gap: 5px; margin-top: 7px; }
    .job-top .job-status { flex: 1 1 auto; }
    .job-card.collapsed { padding: 6px 8px; }
    .job-card.collapsed .job-top { margin-bottom: 4px; }
    .job-card.collapsed .progress-track { height: 3px; }
    .collapse-btn {
      flex-shrink: 0;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      width: 22px;
      height: 22px;
      padding: 0;
      border-radius: 6px;
      border: 1px solid var(--border-control);
      background: var(--bg-surface);
      color: var(--text-secondary);
      cursor: pointer;
    }
    .collapse-btn:hover { background: var(--bg-hover); color: var(--text-primary); }
    .collapse-btn svg { transition: transform 0.15s ease; }
    .collapse-btn[aria-expanded="false"] svg { transform: rotate(90deg); }
    .queue-wrap { margin-bottom: 8px; }
    .queue-toggle {
      width: 100%;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 6px;
      padding: 5px 8px;
      border-radius: 7px;
      border: 1px solid var(--border-divider);
      background: var(--bg-subtle);
      color: var(--text-secondary);
      font-size: 11.5px;
      font-weight: 500;
      cursor: pointer;
    }
    .queue-toggle svg { transition: transform 0.15s ease; flex-shrink: 0; }
    .queue-toggle[aria-expanded="false"] svg { transform: rotate(90deg); }
    .queue-toggle:hover { background: var(--bg-hover); color: var(--text-primary); }
    .queue-list { margin-top: 5px; display: flex; flex-direction: column; gap: 5px; }
    .queue-item {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 6px;
      padding: 6px 8px;
      border-radius: 7px;
      background: var(--bg-subtle);
      border: 1px solid var(--border-divider);
    }
    .queue-info { min-width: 0; flex: 1; }
    .queue-title { font-size: 11.5px; font-weight: 500; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .queue-sub { font-size: 10.5px; color: var(--text-muted); }
    .queue-btns { display: flex; gap: 4px; flex-shrink: 0; }
    .chip {
      padding: 1px 5px;
      border-radius: 999px;
      background: var(--accent-soft);
      color: var(--accent);
      font-size: 10px;
      font-weight: 600;
      max-width: 68px;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .section-right { display: inline-flex; align-items: center; gap: 6px; }
    .subtools-row { display: flex; gap: 4px; flex-wrap: nowrap; align-items: center; }
    .tool-btn {
      display: inline-flex;
      align-items: center;
      flex: 0 1 auto;
      min-width: 0;
      gap: 4px;
      height: 27px;
      padding: 0 8px;
      border-radius: 7px;
      border: 1px solid var(--border-control);
      background: var(--bg-subtle);
      color: var(--text-secondary);
      font-size: 11.5px;
      font-weight: 500;
      white-space: nowrap;
      cursor: pointer;
      transition: background 0.12s, color 0.12s, border-color 0.12s;
    }
    .tool-btn span:not(.chip) { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .tool-btn:hover { background: var(--bg-hover); color: var(--text-primary); }
    .tool-btn[aria-pressed="true"] {
      background: var(--accent-soft);
      border-color: var(--accent);
      color: var(--accent);
    }
    .clip-card {
      background: var(--bg-subtle);
      border: 1px solid var(--border-control);
      border-radius: 8px;
      padding: 6px 7px;
      margin-top: 7px;
      display: flex;
      flex-direction: column;
      gap: 5px;
    }
    .clip-row { display: flex; align-items: center; gap: 4px; }
    .clip-mark { padding: 0 7px; font-weight: 600; flex-shrink: 0; height: 26px; }
    .clip-add {
      padding: 0 7px;
      height: 26px;
      font-weight: 600;
      flex-shrink: 0;
      color: var(--accent);
      border-color: var(--accent);
      background: var(--accent-soft);
    }
    .clip-add:hover:not(:disabled) { background: var(--bg-hover); }
    .clip-seg-list {
      display: flex;
      flex-wrap: wrap;
      gap: 4px;
      padding-top: 2px;
    }
    .clip-seg-chip {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      height: 22px;
      padding: 0 4px 0 7px;
      border-radius: 999px;
      border: 1px solid var(--border-control);
      background: var(--bg-surface);
      color: var(--text-primary);
      font-size: 10.5px;
      font-weight: 500;
      font-variant-numeric: tabular-nums;
    }
    .clip-seg-idx { color: var(--accent); font-weight: 700; }
    .clip-seg-del {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      width: 16px;
      height: 16px;
      padding: 0;
      border-radius: 50%;
      border: none;
      background: transparent;
      color: var(--text-muted);
      font-size: 12px;
      line-height: 1;
      cursor: pointer;
    }
    .clip-seg-del:hover { background: var(--danger-soft); color: var(--danger); }
    .clip-merge-row { font-size: 11px; padding-top: 1px; }
    .clip-subrow { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
    .clip-frames { display: inline-flex; align-items: center; gap: 4px; }
    .ab-btn[aria-pressed="true"] {
      background: var(--accent-soft);
      border-color: var(--accent);
      color: var(--accent);
    }
    .clip-sep { color: var(--text-muted); font-size: 12px; }
    .pl-filter-inp { height: 26px; }
    .spd-inline {
      box-sizing: border-box;
      margin-left: auto;
      flex: 0 0 auto;
      width: 78px;
      display: inline-flex;
      align-items: center;
      justify-content: space-between;
      gap: 0;
      height: 27px;
      padding: 0 2px;
      border-radius: 7px;
      border: 1px solid var(--border-control);
      background: var(--bg-subtle);
    }
    .spd-inline .spd-step-btn { flex: 0 0 18px; width: 18px; min-width: 18px; height: 21px; padding: 0; border: none; background: transparent; }
    .spd-inline .spd-step-btn:hover { background: var(--bg-hover); }
    .spd-inline .spd-val { flex: 1 1 0; width: auto; min-width: 0; text-align: center; font-size: 11px; white-space: nowrap; }

    .dir-bar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 6px;
      padding: 6px 8px;
      border-radius: 8px;
      background: var(--bg-subtle);
      border: 1px solid var(--border-divider);
      margin-bottom: 9px;
    }
    .dir-info { display: flex; align-items: center; gap: 6px; min-width: 0; color: var(--text-secondary); }
    .dir-path {
      font-size: 11.5px;
      color: var(--text-primary);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
      max-width: 190px;
    }
    .dir-btns { display: flex; gap: 4px; flex-shrink: 0; }

    .section-row {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      margin-bottom: 5px;
    }
    .section-lbl { font-size: 11px; font-weight: 600; color: var(--text-secondary); }
    .link-btn {
      background: transparent;
      border: none;
      color: var(--accent);
      font-size: 11px;
      font-weight: 500;
      cursor: pointer;
      padding: 2px 4px;
    }
    .link-btn:hover { text-decoration: underline; }

    .media-list { display: flex; flex-direction: column; gap: 5px; max-height: 185px; overflow-y: auto; }
    .media-row, .fmt-row {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 6px;
      padding: 6px 8px;
      border-radius: 8px;
      background: var(--bg-subtle);
      border: 1px solid var(--border-divider);
    }
    .media-info, .fmt-info { display: flex; align-items: center; gap: 6px; min-width: 0; flex: 1; }
    .media-name, .fmt-lbl {
      font-size: 11.5px;
      font-weight: 500;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
      min-width: 0;
    }
    .fmt-lbl small { color: var(--text-muted); font-size: 10.5px; }
    .media-size { color: var(--text-muted); font-size: 10.5px; flex-shrink: 0; }
    .fmt-btns { display: flex; gap: 4px; flex-shrink: 0; }

    .badge {
      padding: 1px 5px;
      border-radius: 5px;
      font-size: 10px;
      font-weight: 600;
      flex-shrink: 0;
    }
    .badge.ok { background: var(--success-soft); color: var(--success); }
    .badge.warn { background: var(--warning-soft); color: var(--warning); }
    .badge.audio { background: var(--accent-soft); color: var(--accent); }

    .page-row, .primary-row { display: flex; align-items: center; gap: 6px; }
    .primary-row { align-items: stretch; margin-bottom: 8px; }
    .preset-sel {
      flex: 1;
      min-width: 0;
      height: 32px;
      padding: 0 8px;
      border-radius: 8px;
      border: 1px solid var(--border-control);
      background: var(--bg-subtle);
      color: var(--text-primary);
      font-size: 12px;
      font-weight: 500;
      cursor: pointer;
    }
    .btn-primary {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 5px;
      height: 32px;
      padding: 0 11px;
      border-radius: 8px;
      border: 1px solid var(--accent);
      background: var(--accent);
      color: var(--on-accent);
      font-size: 12px;
      font-weight: 600;
      cursor: pointer;
      white-space: nowrap;
    }
    .btn-primary:hover { background: var(--accent-hover); }
    .btn-idm {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 4px;
      height: 32px;
      padding: 0 10px;
      border-radius: 8px;
      border: 1px solid var(--idm);
      background: var(--idm-soft);
      color: var(--idm-text);
      font-size: 11.5px;
      font-weight: 600;
      cursor: pointer;
      white-space: nowrap;
    }
    .btn-idm:hover:not(:disabled) { filter: brightness(1.06); }

    .mini-btn {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 4px;
      height: 24px;
      padding: 0 8px;
      border-radius: 6px;
      border: 1px solid var(--border-control);
      background: var(--bg-surface);
      color: var(--text-primary);
      font-size: 11px;
      font-weight: 500;
      cursor: pointer;
      white-space: nowrap;
    }
    .mini-btn:hover:not(:disabled) { background: var(--bg-hover); }
    .mini-btn.btn-primary {
      height: 24px;
      padding: 0 8px;
      background: var(--accent);
      border-color: var(--accent);
      color: var(--on-accent);
    }
    .mini-btn.btn-idm {
      height: 24px;
      padding: 0 8px;
      background: var(--idm-soft);
      border-color: var(--idm);
      color: var(--idm-text);
    }
    .mini-btn.btn-warn {
      background: var(--warning-soft);
      border-color: var(--warning);
      color: var(--warning);
    }
    .mini-btn.btn-warn:hover:not(:disabled) {
      background: var(--warning-soft);
      filter: brightness(0.95);
    }
    .wb-root[data-theme="dark"] .mini-btn.btn-warn:hover:not(:disabled) {
      filter: brightness(1.1);
    }
    .mini-btn.btn-danger {
      background: var(--danger-soft);
      border-color: var(--danger);
      color: var(--danger);
    }
    button:disabled { opacity: 0.45; cursor: not-allowed; }

    .subpanel {
      margin-top: 9px;
      padding-top: 8px;
      border-top: 1px solid var(--border-divider);
      display: flex;
      flex-direction: column;
      gap: 5px;
      max-height: 200px;
      overflow-y: auto;
    }
    .subpanel-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 6px;
      font-size: 11px;
      font-weight: 600;
      color: var(--text-secondary);
      margin-top: 2px;
    }
    .inline-actions { display: flex; gap: 4px; align-items: center; flex-wrap: nowrap; }
    .inp {
      flex: 1;
      min-width: 0;
      height: 28px;
      padding: 0 7px;
      border-radius: 6px;
      border: 1px solid var(--border-control);
      background: var(--bg-surface);
      color: var(--text-primary);
      font-size: 11.5px;
    }
    .pl-merge-card {
      padding: 7px 8px;
      border-radius: 8px;
      background: var(--bg-subtle);
      border: 1px solid var(--border-divider);
      display: flex;
      flex-direction: column;
      gap: 6px;
    }
    .pl-merge-top { display: flex; justify-content: space-between; align-items: center; gap: 6px; }
    .pl-scroll { max-height: 155px; overflow-y: auto; display: flex; flex-direction: column; gap: 3px; }
    .pl-item {
      display: flex;
      align-items: center;
      gap: 6px;
      padding: 4px 6px;
      border-radius: 6px;
      background: var(--bg-subtle);
      font-size: 11px;
      cursor: pointer;
    }
    .pl-item:hover { background: var(--bg-hover); }
    .pl-idx { color: var(--text-muted); flex-shrink: 0; }
    .pl-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
    .panel-state { padding: 8px; text-align: center; font-size: 11.5px; color: var(--text-muted); }

    @media (prefers-reduced-motion: reduce) {
      .pill, .pill-label, .pill-spd, .pill-dot, .progress-fill, .icon-btn, .lang-btn, .tool-btn, .btn-primary, .btn-idm {
        animation: none !important;
        transition: none !important;
      }
    }
  `;

  function ensureWidget() {
    if (!uiReady) return;
    if (!shouldShowWidget()) {
      if (rootHost) rootHost.style.setProperty("display", "none", "important");
      return;
    }
    const targetParent = document.body || document.documentElement;
    if (!targetParent) return;

    if (!rootHost) {
      rootHost = document.createElement("div");
      rootHost.id = HOST_ID;
      shadow = rootHost.attachShadow({ mode: "open" });

      const style = document.createElement("style");
      style.textContent = (UI ? UI.getShadowThemeCss() : "") + "\n" + WIDGET_CSS;
      shadow.appendChild(style);

      wbRoot = document.createElement("div");
      wbRoot.className = "wb-root";
      syncRootTheme();

      const wrap = document.createElement("div");
      wrap.className = "wrap";
      wrapEl = wrap;

      menuEl = document.createElement("div");
      menuEl.className = "menu";
      menuEl.setAttribute("role", "dialog");

      pillBtn = document.createElement("button");
      pillBtn.type = "button";
      pillBtn.className = "pill";
      pillBtn.setAttribute("aria-haspopup", "dialog");
      pillBtn.setAttribute("aria-expanded", "false");
      pillBtn.innerHTML = `<span class="pill-dot"></span><span class="pill-label tabular"></span><span class="pill-spd tabular"></span>`;

      wrap.appendChild(pillBtn);
      wrap.appendChild(menuEl);
      wbRoot.appendChild(wrap);
      shadow.appendChild(wbRoot);

      const stopBubble = (e) => e.stopPropagation();
      for (const evt of ["mousedown", "pointerdown", "dblclick", "keyup", "keypress"]) {
        wrap.addEventListener(evt, stopBubble);
      }
      wrap.addEventListener("keydown", (e) => {
        e.stopPropagation();
        if (e.key === "Escape" && menuOpen) {
          e.preventDefault();
          menuOpen = false;
          audioSliderDragging = false;
          pendingMenuFocus = null;
          menuEl.classList.remove("open");
          updatePillLabel();
          pillBtn?.focus();
        }
      });

      let suppressNextClick = false;
      let dragState = null;

      pillBtn.addEventListener("pointerdown", (e) => {
        if (!e.isTrusted || e.button !== 0) return;
        e.stopPropagation();
        const pRect = pillBtn.getBoundingClientRect();
        const vw = window.innerWidth || document.documentElement?.clientWidth || 1280;
        const vh = window.innerHeight || document.documentElement?.clientHeight || 720;
        const state = {
          pointerId: e.pointerId,
          startX: e.clientX,
          startY: e.clientY,
          offX: e.clientX - pRect.left,
          offY: e.clientY - pRect.top,
          vw,
          vh,
          pw: pRect.width || 100,
          ph: pRect.height || 30,
          active: false,
          moved: false,
          timer: null,
        };
        state.timer = setTimeout(() => {
          if (!dragState || dragState.active) return;
          dragState.active = true;
          pillBtn.classList.add("dragging");
          try { pillBtn.setPointerCapture?.(dragState.pointerId); } catch (_) {}
        }, 200);
        dragState = state;
      });

      pillBtn.addEventListener("pointermove", (e) => {
        if (!dragState || e.pointerId !== dragState.pointerId) return;
        const dx = e.clientX - dragState.startX;
        const dy = e.clientY - dragState.startY;
        if (!dragState.active) {
          if (Math.hypot(dx, dy) >= 8) {
            clearTimeout(dragState.timer);
            dragState.active = true;
            pillBtn.classList.add("dragging");
            try { pillBtn.setPointerCapture?.(dragState.pointerId); } catch (_) {}
          } else {
            return;
          }
        }
        e.preventDefault();
        dragState.moved = true;
        const maxX = Math.max(0, dragState.vw - dragState.pw - 8);
        const maxY = Math.max(0, dragState.vh - dragState.ph - 8);
        const clampedLeft = Math.min(4 + maxX, Math.max(4, e.clientX - dragState.offX));
        const clampedTop = Math.min(4 + maxY, Math.max(4, e.clientY - dragState.offY));
        customPos = {
          rx: maxX > 0 ? (clampedLeft - 4) / maxX : 1,
          ry: maxY > 0 ? (clampedTop - 4) / maxY : 1,
        };
        enforceHostLayout();
      });

      const endDrag = (e) => {
        if (!dragState || e.pointerId !== dragState.pointerId) return;
        clearTimeout(dragState.timer);
        const wasActive = dragState.active || dragState.moved;
        const didMove = dragState.moved;
        dragState = null;
        pillBtn.classList.remove("dragging");
        try {
          if (pillBtn.hasPointerCapture?.(e.pointerId)) pillBtn.releasePointerCapture(e.pointerId);
        } catch (_) {}
        if (wasActive) {
          suppressNextClick = true;
          setTimeout(() => { suppressNextClick = false; }, 80);
          if (didMove && customPos) {
            try { chrome.storage.local.set({ uniPillPos: customPos }); } catch (_) {}
          }
        }
      };
      pillBtn.addEventListener("pointerup", endDrag);
      pillBtn.addEventListener("pointercancel", endDrag);

      pillBtn.addEventListener("click", (e) => {
        if (!e.isTrusted || !isWidgetClickable(pillBtn)) return;
        e.stopPropagation();
        if (suppressNextClick) {
          suppressNextClick = false;
          return;
        }
        menuOpen = !menuOpen;
        if (!menuOpen) {
          audioSliderDragging = false;
          pendingMenuFocus = null;
        }
        menuEl.classList.toggle("open", menuOpen);
        updatePillLabel();
        if (menuOpen) {
          bindSpeedEngine();
          const curSp = window.__ytdlpSpeed?.getState?.();
          if (curSp && Number.isFinite(Number(curSp.speed))) {
            pageSpeed = Number(curSp.speed);
            updatePillLabel();
          }
          renderMenuBody(true);
          sendRuntime({ action: "get_my_tab_speed" }).then((sp) => {
            if (sp?.ok && Number.isFinite(Number(sp.speed))) {
              pageSpeed = Number(sp.speed);
              updatePillLabel();
              if (menuOpen) renderMenuBody();
            }
          });
          runMediaTool("get_transform").then((tr) => {
            if (tr && tr.ok) {
              transformState = { rotate: tr.rotate || 0, flipX: Boolean(tr.flipX) };
              if (menuOpen) renderMenuBody();
            }
          });
          runMediaTool("get_ab_loop").then((lp) => {
            if (lp && lp.ok) {
              abLoopState = { active: Boolean(lp.active), start: lp.start ?? null, end: lp.end ?? null };
              if (menuOpen) renderMenuBody();
            }
          });
          const boostReqId = ++audioBoostReqSeq;
          runMediaTool("get_audio_boost").then((ab) => {
            if (boostReqId !== audioBoostReqSeq || audioSliderDragging || !menuOpen) return;
            if (ab && (ab.ok || typeof ab.gainPct === "number" || ab.corsBlocked)) {
              const g = Number(ab.gainPct);
              audioBoostState = {
                gainPct: Number.isFinite(g) ? Math.min(400, Math.max(100, Math.round(g))) : 100,
                voiceEq: Boolean(ab.voiceEq),
                corsBlocked: Boolean(ab.corsBlocked),
              };
              if (menuOpen) renderMenuBody();
            }
          });
          sendRuntime({ action: "get_state" }).then((st) => {
            if (!st) return;
            let changed = false;
            if (typeof st.tools?.supports_idm === "boolean" && st.tools.supports_idm !== supportsIdm) {
              supportsIdm = st.tools.supports_idm;
              changed = true;
            }
            if (st.settings?.download_dir && st.settings.download_dir !== downloadDir) {
              downloadDir = st.settings.download_dir;
              changed = true;
            }
            if (Array.isArray(st.settings?.recent_dirs)) {
              recentDirs = st.settings.recent_dirs;
              changed = true;
            }
            if (applyDefaultPresetSetting(st.settings?.default_preset)) {
              changed = true;
            }
            if (st.settings) {
              applyWhisperSettings(st.settings);
            }
            if (Array.isArray(st.jobs)) {
              syncLocalJobs(st.jobs);
              updatePillLabel();
              changed = true;
            }
            if (menuOpen && changed) renderMenuBody();
          });
        }
      });

      menuEl.addEventListener("pointerdown", (e) => {
        if (e.target?.closest?.("input[data-audio-boost]")) {
          audioSliderDragging = true;
        }
      });
      const clearAudioSliderDrag = () => {
        audioSliderDragging = false;
      };
      menuEl.addEventListener("pointerup", clearAudioSliderDrag);
      menuEl.addEventListener("pointercancel", clearAudioSliderDrag);
      menuEl.addEventListener("lostpointercapture", clearAudioSliderDrag, true);
      window.addEventListener("pointerup", clearAudioSliderDrag);
      window.addEventListener("pointercancel", clearAudioSliderDrag);
      window.addEventListener("blur", clearAudioSliderDrag);
      rootHost.__clearAudioSliderDrag = clearAudioSliderDrag;

      menuEl.addEventListener("input", (e) => {
        const tg = e.target;
        if (!tg) return;
        if (tg.dataset?.clip === "start") {
          clipStartVal = tg.value;
          syncLiveClipDom();
        } else if (tg.dataset?.clip === "end") {
          clipEndVal = tg.value;
          syncLiveClipDom();
        } else if (tg.hasAttribute?.("data-audio-boost")) {
          const val = Math.min(400, Math.max(100, Math.round(Number(tg.value) || 100)));
          audioBoostState = { ...audioBoostState, gainPct: val, corsBlocked: false };
          const lbl = menuEl.querySelector("[data-audio-pct-lbl]");
          if (lbl) lbl.textContent = `${val}%`;
          const rst = menuEl.querySelector('[data-act="audio-boost-reset"]');
          if (rst) rst.disabled = val === 100 && !audioBoostState.voiceEq;
          const elapsed = Date.now() - lastAudioBoostSentAt;
          if (!audioBoostTimer && elapsed >= 60) {
            sendAudioBoost(val, audioBoostState.voiceEq, false);
          } else if (!audioBoostTimer) {
            audioBoostTimer = setTimeout(() => {
              audioBoostTimer = null;
              sendAudioBoost(audioBoostState.gainPct, audioBoostState.voiceEq, false);
            }, Math.max(16, 60 - elapsed));
          }
        } else if (tg.hasAttribute("data-pl-title")) {
          plState.mergeTitle = tg.value;
        } else if (tg.hasAttribute("data-pl-filter")) {
          plState.filterQuery = tg.value;
          const pos = tg.selectionStart ?? tg.value.length;
          renderMenuBody(true);
          const nextInp = menuEl.querySelector("input[data-pl-filter]");
          if (nextInp) {
            nextInp.focus();
            try { nextInp.setSelectionRange(pos, pos); } catch (_) {}
          }
        }
      });

      menuEl.addEventListener("change", (e) => {
        const tg = e.target;
        if (!tg) return;
        if (tg.hasAttribute("data-uni-preset")) {
          presetDirty = true;
          selectedPreset = tg.value || "best_mp4";
          renderMenuBody(true);
        } else if (tg.hasAttribute("data-recent-dir")) {
          if (tg.value) {
            sendRuntime({ action: "update_settings", settings: { download_dir: tg.value } }).then((res) => {
              if (res?.ok && res.settings) {
                downloadDir = res.settings.download_dir || tg.value;
                recentDirs = res.settings.recent_dirs || recentDirs;
                showToast("toast.dirSaved", { dir: downloadDir });
                renderMenuBody(true);
              }
            });
          }
        } else if (tg.hasAttribute("data-apply-speed")) {
          applyDownloadSpeed = tg.checked;
          renderMenuBody();
        } else if (tg.hasAttribute("data-clip-merge")) {
          if (selectedPreset !== "clip_gif") clipMerge = tg.checked;
          renderMenuBody();
        } else if (tg.hasAttribute("data-audio-boost")) {
          audioSliderDragging = false;
          const val = Math.min(400, Math.max(100, Math.round(Number(tg.value) || 100)));
          audioBoostState = { ...audioBoostState, gainPct: val, corsBlocked: false };
          const lbl = menuEl.querySelector("[data-audio-pct-lbl]");
          if (lbl) lbl.textContent = `${val}%`;
          const rst = menuEl.querySelector('[data-act="audio-boost-reset"]');
          if (rst) rst.disabled = val === 100 && !audioBoostState.voiceEq;
          if (audioBoostTimer) {
            clearTimeout(audioBoostTimer);
            audioBoostTimer = null;
          }
          sendAudioBoost(val, audioBoostState.voiceEq, false);
        } else if (tg.hasAttribute("data-spd-chk")) {
          UI?.saveSpeedPrefs?.({ [tg.dataset.spdChk]: tg.checked });
        } else if (tg.hasAttribute("data-spd-pref")) {
          const v = Number(tg.value);
          if (Number.isFinite(v)) UI?.saveSpeedPrefs?.({ preferred: v });
        } else if (tg.classList.contains("pl-chk")) {
          const idx = Number(tg.dataset.plIdx);
          if (tg.checked) plState.unchecked.delete(idx);
          else plState.unchecked.add(idx);
          renderMenuBody(true);
        } else if (tg.hasAttribute("data-pl-merge")) {
          plState.merge = tg.checked;
          renderMenuBody(true);
        } else if (tg.hasAttribute("data-pl-preset")) {
          plPresetDirty = true;
          plState.preset = tg.value || "best_mp4";
        } else if (tg.hasAttribute("data-pl-del")) {
          plState.deleteSrc = tg.checked;
        } else if (tg.hasAttribute("data-pl-num")) {
          plState.numberPlaylist = tg.checked;
        }
      });

      menuEl.addEventListener("click", (e) => {
        if (!e.isTrusted || !isWidgetClickable(menuEl)) return;
        e.stopPropagation();
        const plChk = e.target.closest("input.pl-chk[data-pl-idx]");
        if (plChk) {
          const curIdx = Number(plChk.dataset.plIdx);
          if (e.shiftKey && plState.lastClickedIdx !== null && Number.isFinite(curIdx)) {
            const lo = Math.min(plState.lastClickedIdx, curIdx);
            const hi = Math.max(plState.lastClickedIdx, curIdx);
            for (let i = lo; i <= hi; i++) {
              if (plChk.checked) plState.unchecked.delete(i);
              else plState.unchecked.add(i);
            }
            plState.lastClickedIdx = curIdx;
            renderMenuBody(true);
          } else {
            plState.lastClickedIdx = curIdx;
          }
          return;
        }
        const btn = e.target.closest("button[data-act]");
        if (!btn) return;
        const act = btn.dataset.act;
        if (act === "close") {
          menuOpen = false;
          audioSliderDragging = false;
          pendingMenuFocus = null;
          menuEl.classList.remove("open");
          updatePillLabel();
          pillBtn?.focus();
        } else if (act === "toggle-settings") {
          settingsOpen = !settingsOpen;
          renderMenuBody(true);
        } else if (act === "spd-down") {
          const step = Number(UI?.getSpeedPrefs?.()?.step || 0.1);
          applyPageSpeedChange(pageSpeed - step);
        } else if (act === "spd-up") {
          const step = Number(UI?.getSpeedPrefs?.()?.step || 0.1);
          applyPageSpeedChange(pageSpeed + step);
        } else if (act === "spd-reset") {
          applyPageSpeedChange(1.0);
        } else if (act === "spd-fav") {
          const pref = Number(UI?.getSpeedPrefs?.()?.preferred || 1.5);
          applyPageSpeedChange(Math.abs(pageSpeed - pref) < 0.01 ? 1.0 : pref);
        } else if (act === "toggle-theme") {
          UI?.toggleTheme();
        } else if (act === "toggle-lang") {
          UI?.toggleLocale();
        } else if (act === "hide-site") {
          hideCurrentSite();
        } else if (act === "toggle-voice-eq") {
          const nextEq = !audioBoostState.voiceEq;
          audioBoostState = { ...audioBoostState, voiceEq: nextEq, corsBlocked: false };
          renderMenuBody(true);
          sendAudioBoost(audioBoostState.gainPct, nextEq, true);
        } else if (act === "audio-boost-reset") {
          if (audioBoostTimer) {
            clearTimeout(audioBoostTimer);
            audioBoostTimer = null;
          }
          audioSliderDragging = false;
          const reqId = ++audioBoostReqSeq;
          audioBoostState = { gainPct: 100, voiceEq: false, corsBlocked: false };
          renderMenuBody(true);
          runMediaTool("reset_audio_boost").then((r) => {
            if (reqId !== audioBoostReqSeq) return;
            if (r && r.ok) {
              audioBoostState = {
                gainPct: Number.isFinite(Number(r.gainPct)) ? Number(r.gainPct) : 100,
                voiceEq: Boolean(r.voiceEq),
                corsBlocked: false,
              };
              if (menuOpen) renderMenuBody(true);
            }
          });
        } else if (act === "tool-shot") {
          runMediaTool("screenshot").then((r) => {
            if (r?.ok) showToast(r.mode === "clipboard" ? "toast.shotCopied" : "toast.shotSaved", {}, false, false, false);
            else notifyToolFailure(r?.reason);
          });
        } else if (act === "tool-thumb") {
          triggerSaveThumbnail();
        } else if (act === "tool-pip") {
          runMediaTool("toggle_pip").then((r) => {
            if (!r?.ok) notifyToolFailure(r?.reason || "pip_failed");
          });
        } else if (act === "tool-rotate") {
          runMediaTool("rotate_90").then((r) => {
            if (r?.ok) {
              transformState = { rotate: r.rotate || 0, flipX: Boolean(r.flipX) };
              renderMenuBody(true);
            } else {
              notifyToolFailure(r?.reason);
            }
          });
        } else if (act === "tool-flip") {
          runMediaTool("toggle_flip").then((r) => {
            if (r?.ok) {
              transformState = { rotate: r.rotate || 0, flipX: Boolean(r.flipX) };
              renderMenuBody(true);
            } else {
              notifyToolFailure(r?.reason);
            }
          });
        } else if (act === "tool-reset-transform") {
          runMediaTool("reset_transform").then((r) => {
            if (r?.ok) {
              transformState = { rotate: 0, flipX: false };
              renderMenuBody(true);
            }
          });
        } else if (act === "toggle-site-speed") {
          const host = (location.hostname || "").trim().toLowerCase();
          if (!host) return;
          const curPrefs = UI?.getSpeedPrefs?.() || {};
          const list = Array.isArray(curPrefs.excludedHosts) ? [...curPrefs.excludedHosts] : [];
          const matches = (entry) => {
            const clean = String(entry || "").trim().toLowerCase().replace(/^\*?\./, "");
            return clean && (host === clean || host.endsWith(`.${clean}`));
          };
          const next = list.some(matches) ? list.filter((e) => !matches(e)) : [...list, host];
          UI?.saveSpeedPrefs?.({ excludedHosts: next });
          renderMenuBody(true);
        } else if (act === "open-manager") {
          sendRuntime({ action: "open_manager" });
        } else if (act === "browse-folder") {
          triggerBrowseFolder();
        } else if (act === "open-current-dir") {
          sendRuntime({ action: "open_folder", path: downloadDir || undefined });
        } else if (act === "clear-detected") {
          for (const item of getMergedMediaList()) {
            if (item?.url) clearedMediaUrls.add(item.url);
          }
          detectedMedia = [];
          sniffedMedia = [];
          sniffedPlaylistMedia = [];
          domMedia = [];
          cachedScriptMedia = [];
          lastReportedDomSig = "";
          lastMergedSig = "";
          mediaRevision++;
          sendRuntime({ action: "clear_my_detected_media" }).then(() => {
            updatePillLabel();
            renderMenuBody(true);
          });
        } else if (act === "dl-media") {
          triggerDownload(btn.dataset.url, "direct_media", null, false, {
            expectedPageUrl: btn.dataset.page,
            title: btn.dataset.title || undefined,
            referer: btn.dataset.referer || undefined,
            useTitleFilename: true,
          });
        } else if (act === "dl-media-mp3") {
          triggerDownload(btn.dataset.url, "audio_mp3", null, false, {
            expectedPageUrl: btn.dataset.page,
            title: btn.dataset.title || undefined,
            referer: btn.dataset.referer || undefined,
            useTitleFilename: true,
          });
        } else if (act === "idm-media") {
          triggerSendToIdm(btn.dataset.url, "direct", null, btn.dataset.page, btn.dataset.referer || null);
        } else if (act === "preset-go") {
          const sel = menuEl.querySelector("[data-uni-preset]");
          selectedPreset = sel?.value || selectedPreset || "best_mp4";
          triggerDownload(location.href, selectedPreset);
        } else if (act === "toggle-status") {
          statusCollapsed = !statusCollapsed;
          renderMenuBody(true);
        } else if (act === "toggle-queue") {
          queueExpanded = !queueExpanded;
          renderMenuBody(true);
        } else if (act === "toggle-clip") {
          clipExpanded = !clipExpanded;
          renderMenuBody(true);
        } else if (act === "clip-set-a" || act === "clip-set-b") {
          runMediaTool("get_position").then((pos) => {
            if (!pos?.ok || !Number.isFinite(Number(pos.time))) {
              notifyToolFailure("no_video");
              return;
            }
            const formatted = formatClipSec(pos.time);
            if (act === "clip-set-a") clipStartVal = formatted;
            else clipEndVal = formatted;
            if (abLoopState.active) {
              const s = parseTimeInputSec(clipStartVal) ?? 0;
              const eSec = parseTimeInputSec(clipEndVal);
              if (eSec !== null && eSec > s + 0.05) {
                runMediaTool("set_ab_loop", { start: s, end: eSec }).then((lp) => {
                  abLoopState = lp?.ok ? { active: true, start: s, end: eSec } : { active: false, start: null, end: null };
                  renderMenuBody(true);
                });
                return;
              }
            }
            renderMenuBody(true);
          });
        } else if (act === "frame-back" || act === "frame-fwd") {
          runMediaTool("step_frame", { delta: act === "frame-back" ? -1 : 1 }).then((r) => {
            if (!r?.ok) notifyToolFailure(r?.reason);
          });
        } else if (act === "toggle-ab-loop") {
          if (abLoopState.active) {
            runMediaTool("clear_ab_loop").then(() => {
              abLoopState = { active: false, start: null, end: null };
              renderMenuBody(true);
            });
          } else {
            const fallbackSeg = !clipStartVal.trim() && !clipEndVal.trim() && clipSegments.length
              ? clipSegments[clipSegments.length - 1]
              : null;
            const rawS = fallbackSeg ? fallbackSeg.start : clipStartVal;
            const rawE = fallbackSeg ? fallbackSeg.end : clipEndVal;
            const s = rawS.trim() ? parseTimeInputSec(rawS) : 0;
            const eSec = parseTimeInputSec(rawE);
            if (s === null || eSec === null || eSec <= s + 0.05) {
              notifyToolFailure("bad_range");
              return;
            }
            runMediaTool("set_ab_loop", { start: s, end: eSec }).then((lp) => {
              if (lp?.ok) {
                abLoopState = { active: true, start: s, end: eSec };
                renderMenuBody(true);
              } else {
                notifyToolFailure(lp?.reason || "bad_range");
              }
            });
          }
        } else if (act === "clip-add-seg") {
          const sRaw = clipStartVal.trim() || "0:00";
          const eRaw = clipEndVal.trim();
          if (!eRaw) {
            showToast("toast.clipNeedEnd", {}, true, false, false);
            return;
          }
          const sTok = parseClipTimeToken(sRaw);
          const eTok = parseClipTimeToken(eRaw);
          if (!sTok || !eTok || eTok.seconds <= sTok.seconds + 0.05) {
            notifyToolFailure("bad_range");
            return;
          }
          if (clipSegments.length >= 25) {
            showToast("toast.clipMax", {}, true, false, false);
            return;
          }
          clipSegments.push({ start: sTok.canonical, end: eTok.canonical });
          clipStartVal = "";
          clipEndVal = "";
          renderMenuBody(true);
        } else if (act === "clip-del-seg") {
          const idx = Number(btn.dataset.segIdx);
          if (Number.isInteger(idx) && idx >= 0 && idx < clipSegments.length) {
            clipSegments.splice(idx, 1);
            renderMenuBody(true);
          }
        } else if (act === "toggle-media-list") {
          mediaListCollapsed = !mediaListCollapsed;
          renderMenuBody(true);
        } else if (act === "refresh-probe") {
          triggerProbe(true);
        } else if (act === "probe") {
          if (probeCache.open && samePageUrl(probeCache.url || "", location.href)) {
            probeCache.open = false;
            renderMenuBody(true);
          } else if (
            samePageUrl(probeCache.url || "", location.href) &&
            probeCache.data &&
            !probeCache.loading &&
            (!probeCache.data.fallback_used || probeCache.mediaRev === mediaRevision)
          ) {
            plState.open = false;
            probeCache.open = true;
            renderMenuBody(true);
          } else {
            triggerProbe(true);
          }
        } else if (act === "refresh-pl") {
          triggerProbePlaylist(true);
        } else if (act === "toggle-playlist") {
          triggerProbePlaylist();
        } else if (act === "pl-all") {
          const fq = (plState.filterQuery || "").trim().toLowerCase();
          if (fq) {
            (plState.data?.entries || []).forEach((it, idx) => {
              if (`#${idx + 1} ${it.title || ""}`.toLowerCase().includes(fq)) plState.unchecked.delete(idx);
            });
          } else {
            plState.unchecked.clear();
          }
          renderMenuBody(true);
        } else if (act === "pl-none") {
          const fq = (plState.filterQuery || "").trim().toLowerCase();
          (plState.data?.entries || []).forEach((it, idx) => {
            if (!fq || `#${idx + 1} ${it.title || ""}`.toLowerCase().includes(fq)) plState.unchecked.add(idx);
          });
          renderMenuBody(true);
        } else if (act === "pl-dl") {
          if (batchBusy) return;
          const prevJobIds = new Set(activeJobs.map((j) => j.id));
          const items = (plState.data?.entries || [])
            .filter((_, idx) => !plState.unchecked.has(idx))
            .map((it) => ({
              url: it.url,
              title: it.title,
              referer: it.referer || location.href,
              use_title_filename: Boolean(it.use_title_filename ?? true),
            }));
          if (!items.length) {
            showToast("toast.noPlaylistSelected", {}, true, false, false);
            return;
          }
          batchBusy = true;
          renderMenuBody(true);
          sendRuntime({
            action: "start_batch",
            items,
            preset: plState.preset,
            merge_playlist: plState.merge,
            number_playlist: plState.merge ? false : plState.numberPlaylist,
            delete_sources_after_merge: plState.deleteSrc,
            merge_title: plState.mergeTitle,
            playlist_url: plState.url || location.href,
            page_url: location.href,
            playback_speed: getDownloadSpeed(),
          })
            .then((res) => {
              if (res.ok) {
                if (res.merge_job_id) trackedPageJobIds.add(res.merge_job_id);
                if (Array.isArray(res.jobs)) {
                  for (const j of res.jobs) {
                    if (j?.id && !prevJobIds.has(j.id)) trackedPageJobIds.add(j.id);
                  }
                  syncLocalJobs(res.jobs);
                }
                updatePillLabel();
                if (res.skipped > 0) {
                  showToast("toast.playlistAddedSkipped", { added: res.added, skipped: res.skipped }, true, false, false);
                } else if (plState.merge && res.merge_job_id) {
                  showToast("toast.playlistMergeAdded", { added: res.added });
                } else {
                  showToast("toast.playlistAdded", { added: res.added });
                }
              } else if (res.error) {
                showToast(res.error, false, true, false);
              } else {
                showToast("toast.startErr", {}, false, true, false);
              }
            })
            .finally(() => {
              batchBusy = false;
              renderMenuBody(true);
            });
        } else if (act === "idm-page") {
          if (selectedPreset === "clip_gif") return;
          const idmMode = selectedPreset.startsWith("audio") ? "audio" : "auto";
          triggerSendToIdm(location.href, idmMode, null, location.href);
        } else if (act === "dl-fmt") {
          const targetUrl = btn.dataset.url || probeCache.data?.resolved_url || btn.dataset.page || location.href;
          const targetRef = btn.dataset.referer || probeCache.data?.resolved_referer || undefined;
          if (btn.dataset.direct === "1") {
            const p = btn.dataset.audio === "1" ? "audio_mp3" : "direct_media";
            triggerDownload(targetUrl, p, null, false, {
              expectedPageUrl: btn.dataset.page,
              title: btn.dataset.title || undefined,
              referer: targetRef,
              useTitleFilename: true,
            });
          } else {
            triggerDownload(targetUrl, "custom", btn.dataset.fmt, true, {
              expectedPageUrl: btn.dataset.page,
              referer: targetRef,
            });
          }
        } else if (act === "dl-fmt-raw") {
          const targetUrl = btn.dataset.url || probeCache.data?.resolved_url || btn.dataset.page || location.href;
          const targetRef = btn.dataset.referer || probeCache.data?.resolved_referer || undefined;
          if (btn.dataset.direct === "1") {
            triggerDownload(targetUrl, "audio_mp3", null, false, {
              expectedPageUrl: btn.dataset.page,
              title: btn.dataset.title || undefined,
              referer: targetRef,
              useTitleFilename: true,
            });
          } else {
            triggerDownload(targetUrl, "custom", btn.dataset.fmt, false, {
              expectedPageUrl: btn.dataset.page,
              referer: targetRef,
            });
          }
        } else if (act === "idm-fmt") {
          const targetUrl = btn.dataset.url || probeCache.data?.resolved_url || btn.dataset.page || location.href;
          const targetRef = btn.dataset.referer || probeCache.data?.resolved_referer || null;
          if (btn.dataset.direct === "1") {
            triggerSendToIdm(targetUrl, "direct", null, btn.dataset.page, targetRef);
          } else {
            triggerSendToIdm(targetUrl, "format_id", btn.dataset.fmt, btn.dataset.page, targetRef);
          }
        } else if (act === "dl-chap") {
          const targetUrl = btn.dataset.url || probeCache.data?.resolved_url || btn.dataset.page || location.href;
          const targetRef = btn.dataset.referer || probeCache.data?.resolved_referer || undefined;
          triggerDownload(targetUrl, "best_mp4", null, true, {
            expectedPageUrl: btn.dataset.page,
            title: btn.dataset.title,
            referer: targetRef,
            section_start: btn.dataset.start,
            section_end: btn.dataset.end,
            allowClip: false,
          });
        } else if (act === "pause") {
          sendRuntime({ action: "pause_download", job_id: btn.dataset.id });
        } else if (act === "stop-live") {
          const jobId = String(btn.dataset.id || "");
          if (!jobId || stoppingLiveIds.has(jobId)) return;
          stoppingLiveIds.add(jobId);
          if (menuOpen) renderMenuBody();
          sendRuntime({ action: "stop_live_download", job_id: jobId })
            .then((r) => {
              if (r?.ok) {
                showToast("toast.liveStopping", {}, false, false, false);
              } else if (isInvalidatedError(r?.error)) {
                showToast("toast.needReload", {}, false, true, true);
              } else if (r?.error) {
                showToast(r.error, false, true, false);
              } else {
                showToast("toast.startErr", {}, false, true, false);
              }
            })
            .finally(() => {
              stoppingLiveIds.delete(jobId);
              if (menuOpen) renderMenuBody();
            });
        } else if (act === "resume") {
          sendRuntime({ action: "resume_download", job_id: btn.dataset.id });
        } else if (act === "retry") {
          sendRuntime({ action: "retry_download", job_id: btn.dataset.id });
        } else if (act === "cancel") {
          sendRuntime({ action: "cancel_download", job_id: btn.dataset.id });
        } else if (act === "open-file") {
          sendRuntime({ action: "open_file", job_id: btn.dataset.id }).then((r) => {
            if (!r?.ok) {
              if (r?.error) showToast(r.error, false, true, false);
              else showToast("toast.openFileErr", {}, false, true, false);
            }
          });
        } else if (act === "copy-file") {
          triggerCopyFile(btn);
        } else if (act === "ai-sub") {
          triggerGenerateAiSubtitles(btn);
        } else if (act === "open-folder") {
          sendRuntime({ action: "open_folder", job_id: btn.dataset.id });
        } else if (act === "dup-force-dl") {
          const retryPayload = pendingDuplicateRetryPayload;
          pendingDuplicateRetryPayload = null;
          toastState = null;
          if (toastTimer) {
            clearTimeout(toastTimer);
            toastTimer = null;
          }
          if (!retryPayload) {
            if (menuOpen) renderMenuBody();
            return;
          }
          showToast("toast.starting", {}, false, false, false);
          sendRuntime(retryPayload).then((res) => {
            handleStartDownloadResult(res, retryPayload);
          });
        } else if (act === "copy-whisper-cmd") {
          const cmd = pendingWhisperInstallCmd;
          if (!cmd) return;
          copyTextToClipboard(cmd).then((copied) => {
            if (copied) showToast("toast.cmdCopied", {}, false, false, false);
            else showToast("toast.copyFileErr", {}, false, true, false);
          });
        } else if (act === "reload-page") {
          location.reload();
        }
      });

      const onDocClick = (e) => {
        if (menuOpen && rootHost && e.target !== rootHost) {
          menuOpen = false;
          audioSliderDragging = false;
          pendingMenuFocus = null;
          menuEl?.classList.remove("open");
          updatePillLabel();
        }
      };
      const onDocKey = (e) => {
        if (e.key === "Escape" && menuOpen) {
          menuOpen = false;
          audioSliderDragging = false;
          pendingMenuFocus = null;
          menuEl?.classList.remove("open");
          updatePillLabel();
          pillBtn?.focus();
        }
      };
      document.addEventListener("click", onDocClick);
      document.addEventListener("keydown", onDocKey);
      rootHost.__onDocClick = onDocClick;
      rootHost.__onDocKey = onDocKey;
    }

    syncRootTheme();
    if (!rootHost.isConnected) {
      targetParent.appendChild(rootHost);
    }
    enforceHostLayout();
    rootHost.style.setProperty("display", "block", "important");
    updatePillLabel();
    if (menuOpen) renderMenuBody();
  }

  function refreshDomAndWidget() {
    scanDomMedia();
    ensureWidget();
  }

  function onNavigate() {
    if (!samePageUrl(location.href, currentUrl)) {
      currentUrl = location.href;
      menuOpen = false;
      settingsOpen = false;
      clipExpanded = false;
      clipStartVal = "";
      clipEndVal = "";
      clipSegments = [];
      clipMerge = true;
      abLoopState = { active: false, start: null, end: null };
      transformState = { rotate: 0, flipX: false };
      audioBoostState = { gainPct: 100, voiceEq: false, corsBlocked: false };
      audioSliderDragging = false;
      audioBoostReqSeq++;
      if (audioBoostTimer) {
        clearTimeout(audioBoostTimer);
        audioBoostTimer = null;
      }
      window.__ytdlpSpeed?.resetTransform?.();
      window.__ytdlpSpeed?.clearAbLoop?.();
      window.__ytdlpSpeed?.resetAudioBoost?.();
      pendingMenuFocus = null;
      applyDownloadSpeed = true;
      pageSpeed = window.__ytdlpSpeed?.getState?.()?.speed ?? 1.0;
      probeSeq++;
      plSeq++;
      const fetchUrl = currentUrl;
      const fetchSeq = ++mediaFetchSeq;
      probeCache = { url: null, open: false, data: null, loading: false, error: null, useKey: false, mediaRev: 0 };
      plState = {
        ...plState,
        open: false,
        url: null,
        data: null,
        loading: false,
        error: null,
        useKey: false,
        mediaRev: 0,
        filterQuery: "",
        lastClickedIdx: null,
        unchecked: new Set(),
      };
      toastState = null;
      pendingDuplicateRetryPayload = null;
      pendingWhisperInstallCmd = "";
      detectedMedia = [];
      sniffedMedia = [];
      sniffedPlaylistMedia = [];
      domMedia = [];
      cachedScriptMedia = [];
      lastScriptScanSig = "";
      lastReportedDomSig = "";
      lastMergedSig = "";
      titleByMediaUrl.clear();
      clearedMediaUrls.clear();
      trackedPageJobIds.clear();
      hasSignificantPlayer = false;
      lastMenuSig = "";
      if (menuEl) menuEl.classList.remove("open");
      sendRuntime({ action: "get_my_detected_media" }).then((r) => {
        if (fetchSeq !== mediaFetchSeq || !samePageUrl(location.href, fetchUrl)) return;
        if (Array.isArray(r?.items)) {
          detectedMedia = r.items.filter((it) => !it.pageUrl || samePageUrl(it.pageUrl, fetchUrl));
        }
        refreshDomAndWidget();
      });
    } else if (location.href !== currentUrl) {
      currentUrl = location.href;
      ensureWidget();
    } else if (!document.hidden && rootHost && !rootHost.isConnected) {
      ensureWidget();
    }
  }

  const storageInit = new Promise((resolve) => {
    chrome.storage.local.get(["settings", "jobs", "hiddenMediaHosts", "uniPillPos", "hostTools"], (res) => {
      if (res?.settings) {
        if (typeof res.settings.show_media_button === "boolean") showMediaButton = res.settings.show_media_button;
        if (typeof res.settings.quiet_yt_button === "boolean") quietButton = res.settings.quiet_yt_button;
        if (res.settings.download_dir) downloadDir = res.settings.download_dir;
        if (Array.isArray(res.settings.recent_dirs)) recentDirs = res.settings.recent_dirs;
        applyDefaultPresetSetting(res.settings.default_preset);
        applyWhisperSettings(res.settings);
      }
      if (typeof res?.hostTools?.supports_idm === "boolean") {
        supportsIdm = res.hostTools.supports_idm;
      }
      if (Array.isArray(res?.jobs)) syncLocalJobs(res.jobs);
      if (Array.isArray(res?.hiddenMediaHosts)) hiddenHosts = new Set(res.hiddenMediaHosts);
      if (res?.uniPillPos && typeof res.uniPillPos === "object") {
        customPos = { rx: clamp01(res.uniPillPos.rx), ry: clamp01(res.uniPillPos.ry) };
      }
      resolve();
    });
  });

  Promise.all([UI ? UI.ready() : Promise.resolve(), storageInit]).then(() => {
    if (disposed) return;
    uiReady = true;
    const fetchUrl = location.href;
    const fetchSeq = ++mediaFetchSeq;
    sendRuntime({ action: "get_my_detected_media" }).then((r) => {
      if (disposed || fetchSeq !== mediaFetchSeq || !samePageUrl(location.href, fetchUrl)) return;
      if (Array.isArray(r?.items)) {
        detectedMedia = r.items.filter((it) => !it.pageUrl || samePageUrl(it.pageUrl, fetchUrl));
      }
      refreshDomAndWidget();
    });
    if (UI) {
      unsubUI = UI.subscribe(() => {
        syncRootTheme();
        updatePillLabel();
        if (menuOpen) renderMenuBody(true);
      });
      unsubSpeedPrefs = UI.subscribeSpeedPrefs?.(() => {
        updatePillLabel();
        if (menuOpen) renderMenuBody();
      });
    }
    bindSpeedEngine();
    sendRuntime({ action: "get_my_tab_speed" }).then((sp) => {
      if (disposed) return;
      if (sp?.ok && Number.isFinite(Number(sp.speed))) {
        pageSpeed = Number(sp.speed);
        updatePillLabel();
        if (menuOpen) renderMenuBody();
      }
    });
  });

  const onStorageChanged = (changes, area) => {
    if (area !== "local") return;
    let dirty = false;
    if (changes.hiddenMediaHosts) {
      hiddenHosts = new Set(Array.isArray(changes.hiddenMediaHosts.newValue) ? changes.hiddenMediaHosts.newValue : []);
      dirty = true;
    }
    if (changes.settings?.newValue) {
      const s = changes.settings.newValue;
      if (typeof s.show_media_button === "boolean") showMediaButton = s.show_media_button;
      if (typeof s.quiet_yt_button === "boolean") quietButton = s.quiet_yt_button;
      if (s.download_dir) downloadDir = s.download_dir;
      if (Array.isArray(s.recent_dirs)) recentDirs = s.recent_dirs;
      applyDefaultPresetSetting(s.default_preset);
      applyWhisperSettings(s);
      dirty = true;
    }
    if (changes.hostTools?.newValue && typeof changes.hostTools.newValue.supports_idm === "boolean") {
      supportsIdm = changes.hostTools.newValue.supports_idm;
      dirty = true;
    }
    if (changes.jobs?.newValue && Array.isArray(changes.jobs.newValue)) {
      syncLocalJobs(changes.jobs.newValue);
      updatePillLabel();
      if (menuOpen) renderMenuBody();
    }
    if (dirty) refreshDomAndWidget();
  };
  chrome.storage.onChanged.addListener(onStorageChanged);

  const onRuntimeMsg = (msg, _sender, sendResponse) => {
    if (!msg || typeof msg !== "object") return false;
    if (msg.type === "resync_frame_media") {
      (async () => {
        requestSnifferReplay();
        scanDomMedia();
        await new Promise((r) => setTimeout(r, 35));
        await reportDomMediaToBackground([...sniffedMedia, ...domMedia], true);
        sendResponse({ ok: true, count: sniffedMedia.length + domMedia.length });
      })();
      return true;
    }
    if (msg.type === "scan_page_playlist") {
      (async () => {
        scanDomMedia();
        await reportDomMediaToBackground([...sniffedMedia, ...domMedia], true);
        const items = await scanPagePlaylistCandidates();
        sendResponse({ ok: true, count: items.length });
      })();
      return true;
    }
    if (msg.type === "tab_speed_updated" && Number.isFinite(Number(msg.speed))) {
      pageSpeed = Number(msg.speed);
      updatePillLabel();
      if (menuOpen) renderMenuBody();
    } else if (msg.type === "detected_media_updated" && Array.isArray(msg.items)) {
      const prevUrls = new Set(detectedMedia.map((x) => x.url));
      const filtered = msg.items.filter((it) => !it.pageUrl || samePageUrl(it.pageUrl, location.href));
      const activeTrack = getActiveTrackTitle();
      if (activeTrack) {
        const newlyAdded = filtered.filter((it) => it.url && !it.title && !prevUrls.has(it.url) && it.verified_network);
        if (newlyAdded.length === 1 && !titleByMediaUrl.has(newlyAdded[0].url)) {
          titleByMediaUrl.set(newlyAdded[0].url, activeTrack);
        }
      }
      detectedMedia = filtered;
      notifyMediaListChanged();
      ensureWidget();
    } else if (msg.type === "jobs_updated" && Array.isArray(msg.jobs)) {
      syncLocalJobs(msg.jobs);
      updatePillLabel();
      if (menuOpen) renderMenuBody();
    } else if (msg.type === "settings_updated" && msg.settings) {
      if (typeof msg.settings.show_media_button === "boolean") showMediaButton = msg.settings.show_media_button;
      if (typeof msg.settings.quiet_yt_button === "boolean") quietButton = msg.settings.quiet_yt_button;
      if (msg.settings.download_dir) downloadDir = msg.settings.download_dir;
      if (Array.isArray(msg.settings.recent_dirs)) recentDirs = msg.settings.recent_dirs;
      applyDefaultPresetSetting(msg.settings.default_preset);
      applyWhisperSettings(msg.settings);
      refreshDomAndWidget();
    }
    return false;
  };
  chrome.runtime.onMessage.addListener(onRuntimeMsg);

  const onWindowMsg = (ev) => {
    if (ev.source !== window) return;
    const d = ev?.data;
    if (!d || !Array.isArray(d.items) || !d.items.length) return;
    if (d.type === PLAYLIST_MSG_TYPE) {
      for (const raw of d.items.slice(0, 150)) {
        const item = extractMediaItemMeta(raw?.url, raw?.title || "", Boolean(raw?.is_audio), raw?.source || "sniff");
        if (!item) continue;
        if (!sniffedPlaylistMedia.some((s) => s.url === item.url)) {
          sniffedPlaylistMedia.push(item);
        }
      }
      if (sniffedPlaylistMedia.length > 200) sniffedPlaylistMedia = sniffedPlaylistMedia.slice(-200);
      return;
    }
    if (d.type !== SNIFF_MSG_TYPE) return;
    let added = false;
    const newlyAccepted = [];
    for (const raw of d.items.slice(0, 120)) {
      const item = extractMediaItemMeta(raw?.url, raw?.title || "", Boolean(raw?.is_audio), raw?.source || "sniff");
      if (!item) continue;
      if (!sniffedMedia.some((s) => s.url === item.url)) {
        sniffedMedia.push(item);
        newlyAccepted.push(item);
        added = true;
      }
    }
    if (sniffedMedia.length > 150) sniffedMedia = sniffedMedia.slice(-150);
    if (added) {
      hasSignificantPlayer = true;
      notifyMediaListChanged();
      reportDomMediaToBackground(newlyAccepted);
      ensureWidget();
    }
  };
  window.addEventListener("message", onWindowMsg);
  requestSnifferReplay();

  const onMediaEvent = () => {
    if (domScanTimer) clearTimeout(domScanTimer);
    domScanTimer = setTimeout(() => {
      domScanTimer = null;
      refreshDomAndWidget();
    }, 180);
  };
  document.addEventListener("play", onMediaEvent, true);
  document.addEventListener("loadedmetadata", onMediaEvent, true);
  document.addEventListener("fullscreenchange", ensureWidget);
  onWinResize = () => enforceHostLayout();
  window.addEventListener("resize", onWinResize);
  window.addEventListener("popstate", onNavigate);
  window.addEventListener("hashchange", onNavigate);

  const obs = new MutationObserver(() => {
    if (!uiReady || domScanTimer) return;
    domScanTimer = setTimeout(() => {
      domScanTimer = null;
      refreshDomAndWidget();
    }, 650);
  });
  obs.observe(document.documentElement, {
    childList: true,
    subtree: true,
    attributes: true,
    attributeFilter: ["src", "data-src", "data-url", "data-vid", "data-file", "data-stream", "data-mp3", "data-mp4", "data-m3u8", "href"],
  });
  const navTimer = setInterval(onNavigate, 1300);

  window.__ytdlpUniversalBridgeCleanup = () => {
    disposed = true;
    obs.disconnect();
    clearInterval(navTimer);
    if (domScanTimer) clearTimeout(domScanTimer);
    if (toastTimer) clearTimeout(toastTimer);
    if (audioBoostTimer) clearTimeout(audioBoostTimer);
    if (unsubUI) unsubUI();
    if (unsubSpeedPrefs) unsubSpeedPrefs();
    if (unsubSpeedEngine) unsubSpeedEngine();
    if (onWinResize) window.removeEventListener("resize", onWinResize);
    if (rootHost?.__clearAudioSliderDrag) {
      window.removeEventListener("pointerup", rootHost.__clearAudioSliderDrag);
      window.removeEventListener("pointercancel", rootHost.__clearAudioSliderDrag);
      window.removeEventListener("blur", rootHost.__clearAudioSliderDrag);
    }
    window.removeEventListener("message", onWindowMsg);
    document.removeEventListener("play", onMediaEvent, true);
    document.removeEventListener("loadedmetadata", onMediaEvent, true);
    document.removeEventListener("fullscreenchange", ensureWidget);
    window.removeEventListener("popstate", onNavigate);
    window.removeEventListener("hashchange", onNavigate);
    if (rootHost?.__onDocClick) document.removeEventListener("click", rootHost.__onDocClick);
    if (rootHost?.__onDocKey) document.removeEventListener("keydown", rootHost.__onDocKey);
    try {
      chrome.storage.onChanged.removeListener(onStorageChanged);
      chrome.runtime.onMessage.removeListener(onRuntimeMsg);
    } catch (_) {}
    rootHost?.remove();
  };
})();
