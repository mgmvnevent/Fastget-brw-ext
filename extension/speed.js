(() => {
  window.__ytdlpSpeedCleanup?.();
  if (!/^(?:https?|about|blob):$/i.test(location.protocol)) return;

  const audioGraphs = (window.__ytdlpAudioGraphs ??= new WeakMap());
  const PREFS_KEY = "speed.prefs";
  const DEFAULT_PREFS = {
    enabled: true,
    showBadge: false,
    hotkeysEnabled: true,
    step: 0.1,
    preferred: 1.5,
    remember: false,
    lastSpeed: 1.0,
    domainSpeeds: {},
    holdSpeedEnabled: true,
    holdKey: "h",
    holdRate: 2.0,
    excludedHosts: [],
  };
  const MEDIA_SELECTOR = "video, audio";
  const MEDIA_EVENTS = ["play", "loadedmetadata", "pause", "ended", "emptied"];
  const FRAME_STEP_SEC = 1 / 30;
  const MAX_DOMAIN_SPEEDS = 80;
  const IS_YOUTUBE_HOST = /(^|\.)youtube\.com$/i.test(currentHostKey());
  const extension = globalThis.chrome;
  const ui = window.YtdlpUI;
  const listeners = new AbortController();
  const roots = new Map();
  const media = new Map();
  const badgeHosts = new WeakSet();
  const pendingNodes = new Set();
  const speedSubscribers = new Set();
  let prefs = { ...DEFAULT_PREFS };
  let pendingPrefs = {};
  let prefsRevision = 0;
  let refreshTimer;
  let storageTimer;
  let playOrder = 0;
  let stopped = false;
  let lastReport;
  let holdState = null;
  let abLoop = null;
  let currentBoostPct = 100;
  let currentVoiceEq = false;
  let pendingDomainUpdates = new Map();

  const resizeObserver = new ResizeObserver(queueRefresh);
  const visibilityObserver = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      const record = media.get(entry.target);
      if (record) record.visible = entry.isIntersecting;
    }
    queueRefresh();
  });

  function currentHostKey() {
    const direct = (location.hostname || "").trim().toLowerCase();
    if (direct) return direct;
    try {
      const origin = getPageOrigin();
      if (origin && origin !== "null") {
        return (new URL(origin).hostname || "").trim().toLowerCase();
      }
    } catch (_) {}
    return "";
  }

  function normalizeHoldKey(raw) {
    const k = typeof raw === "string" ? raw.trim().toLowerCase() : "";
    return /^[a-z0-9]$/.test(k) ? k : "h";
  }

  function normalizeHoldRate(raw) {
    const val = Number(raw);
    return Number.isFinite(val) ? Math.round(Math.min(8, Math.max(1.25, val)) * 100) / 100 : 2.0;
  }

  function normalizeDomainSpeeds(raw) {
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) return {};
    const out = {};
    for (const [host, spd] of Object.entries(raw).slice(-MAX_DOMAIN_SPEEDS)) {
      const cleanHost = typeof host === "string" ? host.trim().toLowerCase() : "";
      const safeSpd = normalizeSpeed(spd);
      if (cleanHost && safeSpd !== null) out[cleanHost] = safeSpd;
    }
    return out;
  }

  function touchDomainSpeed(map, host, speed) {
    const next = normalizeDomainSpeeds(map);
    if (!host) return next;
    delete next[host];
    if (speed !== null && Math.abs(speed - 1) >= 0.005) {
      next[host] = speed;
    }
    const entries = Object.entries(next);
    if (entries.length > MAX_DOMAIN_SPEEDS) {
      return Object.fromEntries(entries.slice(-MAX_DOMAIN_SPEEDS));
    }
    return next;
  }

  function getRememberedSpeedForHost() {
    if (!prefs.remember) return null;
    const host = currentHostKey();
    if (host && prefs.domainSpeeds && Object.prototype.hasOwnProperty.call(prefs.domainSpeeds, host)) {
      return normalizeSpeed(prefs.domainSpeeds[host]);
    }
    return null;
  }

  function persistSpeedForHost(speed) {
    if (!prefs.remember || holdState?.active) return;
    const host = currentHostKey();
    const val = Math.abs(speed - 1) >= 0.005 ? speed : null;
    if (host) pendingDomainUpdates.set(host, val);
    const nextDomains = touchDomainSpeed(prefs.domainSpeeds, host, speed);
    prefs.domainSpeeds = nextDomains;
    const patch = {};
    if (prefs.lastSpeed !== speed) patch.lastSpeed = speed;
    savePrefs(patch);
  }

  function activeVideo() {
    const primary = activeMedia();
    if (primary && primary.localName === "video") return primary;
    let best = null;
    let bestRank = -1;
    let bestOrder = -1;
    for (const [element, record] of media) {
      if (!element.isConnected || element.localName !== "video") continue;
      const rank = isPlaying(element) ? 3 : record.playOrder ? 2 : record.visible ? 1 : 0;
      if (rank > bestRank || (rank === bestRank && record.playOrder > bestOrder)) {
        best = element;
        bestRank = rank;
        bestOrder = record.playOrder;
      }
    }
    return best;
  }

  function getPosition() {
    const element = activeVideo() || activeMedia();
    return {
      ok: Boolean(element),
      time: element && Number.isFinite(element.currentTime) ? element.currentTime : null,
      duration: element && Number.isFinite(element.duration) ? element.duration : null,
      paused: element ? Boolean(element.paused) : true,
      host: currentHostKey(),
    };
  }

  function getSharedAudioContext() {
    const Ctor = window.AudioContext || window.webkitAudioContext;
    if (!Ctor) return null;
    if (!window.__ytdlpSharedAudioCtx || window.__ytdlpSharedAudioCtx.state === "closed") {
      window.__ytdlpSharedAudioCtx = new Ctor();
    }
    return window.__ytdlpSharedAudioCtx;
  }

  function getPageOrigin() {
    if (typeof window.origin === "string" && window.origin && window.origin !== "null") {
      return window.origin;
    }
    if (typeof location.origin === "string" && location.origin) return location.origin;
    try {
      return new URL(location.href).origin;
    } catch (_) {
      return "null";
    }
  }

  function clampBoostPct(raw) {
    return Math.round(Math.min(400, Math.max(100, Number(raw) || 100)));
  }

  function readElementAttrOrPropSrc(node) {
    if (!node) return "";
    if (
      typeof node.hasAttribute === "function" &&
      node.hasAttribute("src") &&
      !String(node.getAttribute("src") || "").trim()
    ) {
      return "";
    }
    return String(node.src || node.getAttribute?.("src") || "").trim();
  }

  function resolveMediaSrcCandidates(el) {
    if (typeof el?.currentSrc === "string" && el.currentSrc.trim()) {
      return [el.currentSrc.trim()];
    }
    const direct = readElementAttrOrPropSrc(el);
    if (direct) return [direct];
    const sources = [];
    if (typeof el?.querySelectorAll === "function") {
      for (const s of el.querySelectorAll("source") || []) {
        const candidate = readElementAttrOrPropSrc(s);
        if (candidate) sources.push(candidate);
      }
    }
    return sources;
  }

  function canSafelyAttachWebAudio(el) {
    if (!el) return { ok: false, reason: "no_video" };
    const candidates = resolveMediaSrcCandidates(el);
    if (!candidates.length) return { ok: false, reason: "no_video" };
    const pageOrigin = getPageOrigin();
    const baseHref =
      (typeof el?.baseURI === "string" && el.baseURI.trim()) ||
      (typeof document.baseURI === "string" && document.baseURI.trim()) ||
      location.href;
    for (const candidate of candidates) {
      if (/^data:/i.test(candidate)) continue;
      if (/^blob:/i.test(candidate)) {
        if (pageOrigin === "null") return { ok: false, reason: "boost_cors" };
        try {
          if (new URL(candidate).origin !== pageOrigin) {
            return { ok: false, reason: "boost_cors" };
          }
        } catch (_) {
          return { ok: false, reason: "boost_cors" };
        }
        continue;
      }
      try {
        const u = new URL(candidate, baseHref);
        const sameOrigin = pageOrigin !== "null" && u.origin === pageOrigin;
        const hasCors = el.crossOrigin === "anonymous" || el.crossOrigin === "use-credentials";
        if (!sameOrigin && !hasCors) {
          return { ok: false, reason: "boost_cors" };
        }
      } catch (_) {
        return { ok: false, reason: "boost_cors" };
      }
    }
    return { ok: true };
  }

  function rewireAudioGraph(graph, gainPct, voiceEq) {
    if (!graph) return;
    const safeGainPct = clampBoostPct(gainPct);
    const safeVoiceEq = Boolean(voiceEq);
    graph.gainNode.gain.value = safeGainPct / 100;
    graph.gainPct = safeGainPct;
    graph.voiceEq = safeVoiceEq;
    const nextMode = safeVoiceEq ? "eq" : safeGainPct > 100 ? "boost" : "bypass";
    if (graph.mode !== nextMode) {
      for (const node of [
        graph.source,
        graph.highpass,
        graph.lowMud,
        graph.presence,
        graph.gainNode,
        graph.compressor,
      ]) {
        try {
          node.disconnect();
        } catch (_) {}
      }
      if (nextMode === "bypass") {
        graph.source.connect(graph.ctx.destination);
      } else if (nextMode === "boost") {
        graph.source.connect(graph.gainNode);
        graph.gainNode.connect(graph.compressor);
        graph.compressor.connect(graph.ctx.destination);
      } else {
        graph.source.connect(graph.highpass);
        graph.highpass.connect(graph.lowMud);
        graph.lowMud.connect(graph.presence);
        graph.presence.connect(graph.gainNode);
        graph.gainNode.connect(graph.compressor);
        graph.compressor.connect(graph.ctx.destination);
      }
      graph.mode = nextMode;
    }
    if (graph.ctx.state === "suspended") {
      try {
        graph.ctx.resume()?.catch?.(() => {});
      } catch (_) {}
    }
  }

  function applyAudioBoostToElement(el, gainPct, voiceEq) {
    const safeGainPct = clampBoostPct(gainPct);
    const safeVoiceEq = Boolean(voiceEq);
    if (!el) {
      return { ok: false, reason: "no_video", gainPct: 100, voiceEq: false, corsBlocked: false };
    }
    if (safeGainPct === 100 && !safeVoiceEq) {
      if (audioGraphs.has(el)) rewireAudioGraph(audioGraphs.get(el), 100, false);
      return { ok: true, gainPct: 100, voiceEq: false };
    }
    const check = canSafelyAttachWebAudio(el);
    if (!check.ok) {
      if (audioGraphs.has(el)) rewireAudioGraph(audioGraphs.get(el), 100, false);
      return {
        ok: false,
        reason: check.reason,
        gainPct: 100,
        voiceEq: false,
        corsBlocked: check.reason === "boost_cors",
      };
    }
    if (el.isConnected) trackMedia(el);
    let graph = audioGraphs.get(el);
    if (!graph) {
      const ctx = getSharedAudioContext();
      if (!ctx) {
        return { ok: false, reason: "boost_cors", gainPct: 100, voiceEq: false, corsBlocked: false };
      }
      try {
        const source = ctx.createMediaElementSource(el);
        const highpass = ctx.createBiquadFilter();
        highpass.type = "highpass";
        highpass.frequency.value = 95;
        highpass.Q.value = 0.707;

        const lowMud = ctx.createBiquadFilter();
        lowMud.type = "peaking";
        lowMud.frequency.value = 180;
        lowMud.Q.value = 1.0;
        lowMud.gain.value = -3.5;

        const presence = ctx.createBiquadFilter();
        presence.type = "peaking";
        presence.frequency.value = 2800;
        presence.Q.value = 1.05;
        presence.gain.value = 5.5;

        const gainNode = ctx.createGain();
        gainNode.gain.value = safeGainPct / 100;

        const compressor = ctx.createDynamicsCompressor();
        compressor.threshold.value = -3;
        compressor.knee.value = 6;
        compressor.ratio.value = 12;
        compressor.attack.value = 0.003;
        compressor.release.value = 0.15;

        const resumeOnPlay = () => {
          if (ctx.state === "suspended") {
            try {
              ctx.resume()?.catch?.(() => {});
            } catch (_) {}
          }
        };
        el.addEventListener("play", resumeOnPlay);

        graph = {
          ctx,
          source,
          highpass,
          lowMud,
          presence,
          gainNode,
          compressor,
          mode: null,
          gainPct: 100,
          voiceEq: false,
          resumeOnPlay,
        };
        audioGraphs.set(el, graph);
      } catch (_) {
        return { ok: false, reason: "boost_cors", gainPct: 100, voiceEq: false, corsBlocked: true };
      }
    }
    rewireAudioGraph(graph, safeGainPct, safeVoiceEq);
    return { ok: true, gainPct: safeGainPct, voiceEq: safeVoiceEq };
  }

  function pickTargetMedia() {
    let selected = null;
    let bestRank = -1;
    let bestOrder = -1;
    let bestIsVideo = -1;
    for (const [element, record] of media) {
      if (!element.isConnected) continue;
      const rank = isPlaying(element) ? 3 : record.playOrder ? 2 : record.visible ? 1 : 0;
      const isVid = element.localName === "video" ? 1 : 0;
      if (
        rank > bestRank ||
        (rank === bestRank && record.playOrder > bestOrder) ||
        (rank === bestRank && record.playOrder === bestOrder && isVid > bestIsVideo)
      ) {
        selected = element;
        bestRank = rank;
        bestOrder = record.playOrder;
        bestIsVideo = isVid;
      }
    }
    return selected;
  }

  function getAudioBoostState(element) {
    scan(document, true);
    const el = element || pickTargetMedia();
    const corsCheck = el ? canSafelyAttachWebAudio(el) : { ok: false, reason: "no_video" };
    return {
      ok: Boolean(el),
      reason: el ? undefined : "no_video",
      gainPct: corsCheck.ok ? currentBoostPct : 100,
      voiceEq: corsCheck.ok ? currentVoiceEq : false,
      corsBlocked: corsCheck.reason === "boost_cors",
    };
  }

  function setAudioBoost(gainPct, voiceEq, element) {
    scan(document, true);
    const nextGainPct = gainPct === undefined ? currentBoostPct : clampBoostPct(gainPct);
    const nextVoiceEq = voiceEq === undefined ? currentVoiceEq : Boolean(voiceEq);
    const primary = element || pickTargetMedia();
    if (!primary) {
      return {
        ok: false,
        reason: "no_video",
        gainPct: currentBoostPct,
        voiceEq: currentVoiceEq,
        corsBlocked: false,
      };
    }
    const res = applyAudioBoostToElement(primary, nextGainPct, nextVoiceEq);
    if (!res.ok) {
      return {
        ok: false,
        reason: res.reason || "boost_cors",
        gainPct: currentBoostPct,
        voiceEq: currentVoiceEq,
        corsBlocked: res.reason === "boost_cors",
      };
    }
    currentBoostPct = nextGainPct;
    currentVoiceEq = nextVoiceEq;
    for (const [el, rec] of media) {
      if (el === primary || !el.isConnected) continue;
      if (currentBoostPct === 100 && !currentVoiceEq) {
        if (audioGraphs.has(el)) applyAudioBoostToElement(el, 100, false);
      } else if (audioGraphs.has(el) || ((isPlaying(el) || rec.playOrder > 0) && canSafelyAttachWebAudio(el).ok)) {
        applyAudioBoostToElement(el, currentBoostPct, currentVoiceEq);
      }
    }
    reportState();
    return { ok: true, gainPct: currentBoostPct, voiceEq: currentVoiceEq };
  }

  function resetAudioBoost() {
    scan(document, true);
    currentBoostPct = 100;
    currentVoiceEq = false;
    for (const element of media.keys()) {
      if (audioGraphs.has(element)) {
        rewireAudioGraph(audioGraphs.get(element), 100, false);
      }
    }
    reportState();
    return { ok: true, gainPct: 100, voiceEq: false };
  }

  function applyElementTransformStyle(element, record) {
    if (!element || !record) return;
    const rot = ((record.rotate || 0) % 360 + 360) % 360;
    const flipX = Boolean(record.flipX);
    if (rot === 0 && !flipX) {
      if (record.hasCustomTransform) {
        element.style.transform = record.origTransform || "";
        element.style.transformOrigin = record.origTransformOrigin || "";
        record.hasCustomTransform = false;
      }
      return;
    }
    if (!record.hasCustomTransform) {
      record.origTransform = element.style.transform || "";
      record.origTransformOrigin = element.style.transformOrigin || "";
      record.hasCustomTransform = true;
    }
    const parts = [];
    const origT = (record.origTransform || "").trim();
    if (origT && !/^(none|initial|inherit|unset|revert)$/i.test(origT)) {
      parts.push(origT);
    }
    if (flipX) parts.push("scaleX(-1)");
    if (rot !== 0) parts.push(`rotate(${rot}deg)`);
    if (rot === 90 || rot === 270) {
      const cw = element.clientWidth;
      const ch = element.clientHeight;
      if (cw > 0 && ch > 0) {
        const fitScale = Math.min(cw / ch, ch / cw);
        if (fitScale < 0.999) parts.push(`scale(${fitScale.toFixed(4)})`);
      }
    }
    element.style.transformOrigin = "center center";
    element.style.transform = parts.join(" ");
  }

  function getTransform() {
    const element = activeVideo();
    const record = element ? media.get(element) : null;
    if (!element) {
      return { ok: false, rotate: 0, flipX: false, reason: "no_video" };
    }
    return {
      ok: true,
      rotate: record?.rotate || 0,
      flipX: Boolean(record?.flipX),
    };
  }

  function setTransform({ rotate, flipX } = {}, element = activeVideo()) {
    if (!element) return { ok: false, rotate: 0, flipX: false, reason: "no_video" };
    trackMedia(element);
    const record = media.get(element);
    if (typeof rotate === "number" && Number.isFinite(rotate)) {
      record.rotate = ((Math.round(rotate / 90) * 90) % 360 + 360) % 360;
    }
    if (typeof flipX === "boolean") {
      record.flipX = flipX;
    }
    applyElementTransformStyle(element, record);
    return { ok: true, rotate: record.rotate || 0, flipX: Boolean(record.flipX) };
  }

  function rotateTransform(deltaDeg = 90, element = activeVideo()) {
    if (!element) return { ok: false, rotate: 0, flipX: false, reason: "no_video" };
    trackMedia(element);
    const current = media.get(element)?.rotate || 0;
    return setTransform({ rotate: current + deltaDeg }, element);
  }

  function toggleFlipX(element = activeVideo()) {
    if (!element) return { ok: false, rotate: 0, flipX: false, reason: "no_video" };
    trackMedia(element);
    const current = Boolean(media.get(element)?.flipX);
    return setTransform({ flipX: !current }, element);
  }

  function resetTransform(element = activeVideo()) {
    if (!element) {
      return { ok: false, rotate: 0, flipX: false, reason: "no_video" };
    }
    const record = media.get(element);
    if (record) {
      record.rotate = 0;
      record.flipX = false;
      applyElementTransformStyle(element, record);
    }
    return { ok: true, rotate: 0, flipX: false };
  }

  function onAbTimeUpdate(event) {
    if (!abLoop || event.currentTarget !== abLoop.element) return;
    const el = abLoop.element;
    if (!el.isConnected) {
      clearAbLoop();
      return;
    }
    const now = performance.now();
    if (el.currentTime >= abLoop.end - 0.02 || el.currentTime < abLoop.start - 0.5) {
      if (now - abLoop.lastJumpAt < 80) return;
      abLoop.lastJumpAt = now;
      try {
        el.currentTime = abLoop.start;
      } catch (_) {}
    }
  }

  function onAbEnded(event) {
    if (!abLoop || event.currentTarget !== abLoop.element) return;
    const el = abLoop.element;
    if (!el.isConnected) {
      clearAbLoop();
      return;
    }
    abLoop.lastJumpAt = performance.now();
    try {
      el.currentTime = abLoop.start;
      el.play?.()?.catch?.(() => {});
    } catch (_) {}
  }

  function clearAbLoop() {
    const hadLoop = Boolean(abLoop);
    if (abLoop) {
      try {
        abLoop.element?.removeEventListener("timeupdate", onAbTimeUpdate);
        abLoop.element?.removeEventListener("ended", onAbEnded);
      } catch (_) {}
      abLoop = null;
    }
    const ok = Boolean(hadLoop || activeVideo() || activeMedia());
    return ok ? { ok: true, active: false } : { ok: false, active: false, reason: "no_video" };
  }

  function getAbLoop() {
    if (!abLoop || !abLoop.element?.isConnected) {
      if (abLoop) clearAbLoop();
      return { active: false, start: null, end: null };
    }
    return { active: true, start: abLoop.start, end: abLoop.end };
  }

  function validateAbEndpoint(element, start, end) {
    if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || end <= start + 0.05) {
      return false;
    }
    const dur = element?.duration;
    if (Number.isFinite(dur) && dur > 0 && (start >= dur - 0.05 || end > dur + 0.05)) {
      return false;
    }
    return true;
  }

  function setAbLoop(startSec, endSec, element = activeVideo() || activeMedia()) {
    const start = Number(startSec);
    let end = Number(endSec);
    if (!element) return { ok: false, active: false, reason: "no_video" };
    const dur = element?.duration;
    if (Number.isFinite(dur) && dur > 0 && end > dur && end <= dur + 1.2) {
      end = dur;
    }
    if (!validateAbEndpoint(element, start, end)) {
      return { ok: false, active: false, reason: "bad_range" };
    }
    clearAbLoop();
    abLoop = { element, start, end, lastJumpAt: 0 };
    element.addEventListener("timeupdate", onAbTimeUpdate);
    element.addEventListener("ended", onAbEnded);
    try {
      if (element.currentTime < start || element.currentTime >= end) {
        element.currentTime = start;
      }
    } catch (_) {}
    return { ok: true, active: true, start, end };
  }

  function observeVideoFrameStep(element) {
    if (!element || element.localName !== "video" || typeof element.requestVideoFrameCallback !== "function") return;
    const record = media.get(element);
    if (!record || record.rvfcActive) return;
    record.rvfcActive = true;
    const stepCb = (_now, meta) => {
      if (stopped || !element.isConnected || !media.has(element)) return;
      const mt = meta?.mediaTime;
      const pf = meta?.presentedFrames;
      if (typeof mt === "number" && Number.isFinite(mt)) {
        if (typeof record.lastMediaTime === "number" && mt > record.lastMediaTime) {
          const dt = mt - record.lastMediaTime;
          if (typeof pf === "number" && typeof record.lastPresentedFrames === "number") {
            const df = pf - record.lastPresentedFrames;
            if (df === 1 && dt >= 1 / 125 && dt <= 1 / 10) {
              record.frameStepSec = dt;
            }
          } else if (dt >= 1 / 125 && dt <= 1 / 10) {
            record.frameStepSamples = record.frameStepSamples || [];
            record.frameStepSamples.push(dt);
            if (record.frameStepSamples.length > 6) record.frameStepSamples.shift();
            record.frameStepSec = Math.min(...record.frameStepSamples);
          }
        }
        record.lastMediaTime = mt;
        if (typeof pf === "number") record.lastPresentedFrames = pf;
      }
      if (!element.paused && !element.ended) {
        try {
          element.requestVideoFrameCallback(stepCb);
        } catch (_) {
          record.rvfcActive = false;
        }
      } else {
        record.rvfcActive = false;
      }
    };
    try {
      element.requestVideoFrameCallback(stepCb);
    } catch (_) {
      record.rvfcActive = false;
    }
  }

  function stepFrame(delta = 1, element = activeVideo() || activeMedia()) {
    if (!element || element.localName !== "video") {
      return { ok: false, reason: "no_video" };
    }
    const stepSec = media.get(element)?.frameStepSec || FRAME_STEP_SEC;
    try {
      if (!element.paused) element.pause();
      const maxDur = Number.isFinite(element.duration) && element.duration > 0 ? element.duration : Infinity;
      const next = Math.max(0, Math.min(maxDur, (element.currentTime || 0) + (delta < 0 ? -stepSec : stepSec)));
      element.currentTime = next;
      return { ok: true, time: next };
    } catch (_) {
      return { ok: false, reason: "seek_failed" };
    }
  }

  async function captureScreenshot(element = activeVideo()) {
    if (!element || element.localName !== "video") {
      return { ok: false, reason: "no_video" };
    }
    const w = element.videoWidth || 0;
    const h = element.videoHeight || 0;
    if (element.readyState < 2 || w <= 0 || h <= 0) {
      return { ok: false, reason: "no_video_frame" };
    }
    const canvas = document.createElement("canvas");
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext("2d");
    if (!ctx) return { ok: false, reason: "canvas_failed" };
    let blob = null;
    try {
      ctx.drawImage(element, 0, 0, w, h);
      blob = await new Promise((resolve, reject) => {
        try {
          canvas.toBlob((b) => resolve(b), "image/png");
        } catch (err) {
          reject(err);
        }
      });
    } catch (_) {
      return { ok: false, reason: "drm_or_cors" };
    }
    if (!blob) return { ok: false, reason: "drm_or_cors" };
    try {
      if (typeof ClipboardItem === "function" && navigator?.clipboard?.write) {
        await navigator.clipboard.write([new ClipboardItem({ "image/png": blob })]);
        return { ok: true, mode: "clipboard", width: w, height: h };
      }
    } catch (_) {}
    try {
      const secs = Math.max(0, Math.floor(element.currentTime || 0));
      const mm = String(Math.floor(secs / 60)).padStart(2, "0");
      const ss = String(secs % 60).padStart(2, "0");
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `frame-${mm}m${ss}s.png`;
      a.style.display = "none";
      (document.body || document.documentElement)?.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1500);
      return { ok: true, mode: "download", width: w, height: h };
    } catch (_) {
      return { ok: false, reason: "drm_or_cors" };
    }
  }

  async function togglePiP(element = activeVideo()) {
    if (!element || element.localName !== "video") {
      return { ok: false, reason: "no_video" };
    }
    if (document.pictureInPictureEnabled === false || typeof element.requestPictureInPicture !== "function") {
      return { ok: false, reason: "pip_unsupported" };
    }
    let forcedEnable = false;
    try {
      if (document.pictureInPictureElement) {
        await document.exitPictureInPicture();
        return { ok: true, active: false };
      }
      if (element.disablePictureInPicture) {
        element.disablePictureInPicture = false;
        forcedEnable = true;
      }
      await element.requestPictureInPicture();
      if (forcedEnable) {
        element.addEventListener("leavepictureinpicture", () => {
          try { element.disablePictureInPicture = true; } catch (_) {}
        }, { once: true });
      }
      return { ok: true, active: true };
    } catch (err) {
      if (forcedEnable) {
        try { element.disablePictureInPicture = true; } catch (_) {}
      }
      return { ok: false, reason: "pip_failed", detail: err?.message || "" };
    }
  }

  function releaseHoldSpeed() {
    if (!holdState) return;
    const st = holdState;
    holdState = null;
    clearTimeout(st.timer);
    if (st.active) {
      const el = st.element?.isConnected ? st.element : activeMedia();
      if (el) applySpeed([el], st.prevSpeed);
      reportState();
    }
  }

  function startHoldSpeed(key, element) {
    if (holdState || !element) return;
    const prevSpeed = readSpeed(element);
    const state = { key, element, prevSpeed, active: false, timer: undefined };
    holdState = state;
    state.timer = setTimeout(() => {
      if (holdState !== state || stopped || !isEnabled()) return;
      state.timer = undefined;
      state.active = true;
      const targetEl = state.element?.isConnected ? state.element : activeMedia();
      if (targetEl) {
        state.element = targetEl;
        applySpeed([targetEl], normalizeHoldRate(prefs.holdRate));
        reportState();
      }
    }, 160);
  }

  function isEnabled() {
    const hostname = currentHostKey();
    return prefs.enabled && !prefs.excludedHosts.some((entry) => {
      if (typeof entry !== "string") return false;
      const host = entry.trim().toLowerCase().replace(/^\*?\./, "");
      return host && (hostname === host || hostname.endsWith(`.${host}`));
    });
  }

  function normalizeSpeed(raw) {
    if (typeof raw !== "number" && (typeof raw !== "string" || !raw.trim())) return null;
    const value = Number(raw);
    return Number.isFinite(value) ? Math.round(Math.min(16, Math.max(0.25, value)) * 100) / 100 : null;
  }

  function readSpeed(element) {
    return element ? Math.round(element.playbackRate * 100) / 100 : 1;
  }

  function isPlaying(element) {
    return !element.paused && !element.ended;
  }

  function isHotkeyEligible(element, record) {
    if (!element || !element.isConnected) return false;
    if (isPlaying(element) || record?.playOrder > 0 || element.currentTime > 0) {
      if (element.localName === "video" && element.muted && !element.controls && element.loop) {
        const rect = element.getBoundingClientRect();
        if (rect.width < 200 || rect.height < 110) return false;
      }
      return true;
    }
    if (element.localName === "video") {
      if (!record?.visible || (element.muted && !element.controls && element.loop)) return false;
      const rect = element.getBoundingClientRect();
      return rect.width >= 160 && rect.height >= 90;
    }
    if (element.localName === "audio") {
      if (!element.controls) return false;
      const rect = element.getBoundingClientRect();
      return rect.width >= 40 && rect.height >= 16;
    }
    return false;
  }

  function hotkeyMedia() {
    let selected = null;
    let bestRank = -1;
    let bestOrder = -1;
    for (const [element, record] of media) {
      if (!isHotkeyEligible(element, record)) continue;
      const rank = isPlaying(element) ? 3 : record.playOrder ? 2 : record.visible ? 1 : 0;
      if (rank > bestRank || (rank === bestRank && record.playOrder > bestOrder)) {
        selected = element;
        bestRank = rank;
        bestOrder = record.playOrder;
      }
    }
    return selected;
  }

  function activeMedia() {
    let selected = null;
    let bestRank = -1;
    let bestOrder = -1;
    for (const [element, record] of media) {
      if (!element.isConnected) continue;
      const rank = isPlaying(element) ? 3 : record.playOrder ? 2 : record.visible ? 1 : 0;
      if (rank > bestRank || (rank === bestRank && record.playOrder > bestOrder)) {
        selected = element;
        bestRank = rank;
        bestOrder = record.playOrder;
      }
    }
    return selected;
  }

  function getState() {
    const element = activeMedia();
    return {
      speed: readSpeed(element),
      hasMedia: Boolean(element),
      audioBoost: { gainPct: currentBoostPct, voiceEq: currentVoiceEq },
    };
  }

  function subscribe(fn) {
    if (typeof fn === "function") speedSubscribers.add(fn);
    return () => speedSubscribers.delete(fn);
  }

  function reportState() {
    if (stopped) return;
    const element = activeMedia();
    const state = {
      speed: readSpeed(element),
      hasMedia: Boolean(element),
      audioBoost: { gainPct: currentBoostPct, voiceEq: currentVoiceEq },
    };
    if (state.speed === 1 && media.get(element)?.retryTimer !== undefined) return;
    if (
      lastReport?.speed === state.speed &&
      lastReport.hasMedia === state.hasMedia &&
      lastReport.audioBoost?.gainPct === state.audioBoost.gainPct &&
      lastReport.audioBoost?.voiceEq === state.audioBoost.voiceEq
    ) {
      return;
    }
    lastReport = state;
    for (const fn of speedSubscribers) {
      try {
        fn({ ...state, audioBoost: { ...state.audioBoost } });
      } catch (_) {}
    }
    try {
      extension?.runtime?.sendMessage({ action: "report_tab_speed", ...state }).catch(() => {});
    } catch (_) {
      // The extension can be reloaded while the frame is still open.
    }
  }

  function clearFight(record) {
    clearTimeout(record.retryTimer);
    record.retryTimer = undefined;
    record.fight = null;
  }

  function writeSpeed(element, speed) {
    try {
      if ("preservesPitch" in element) element.preservesPitch = true;
      if (element.playbackRate !== speed) element.playbackRate = speed;
    } catch (_) {
      // Some players restrict the rates supported by their playback engine.
    }
  }

  function applySpeed(elements, speed) {
    for (const element of elements) {
      const record = media.get(element);
      if (!record || !element.isConnected) continue;
      clearFight(record);
      record.fight = speed === 1 ? null : { speed, attempts: 0, deadline: performance.now() + 2000 };
      writeSpeed(element, speed);
    }
    queueRefresh();
  }

  function onRateChange(event) {
    const element = event.currentTarget;
    const record = media.get(element);
    const fight = record.fight;
    if (isEnabled() && element.playbackRate === 1 && fight && fight.attempts < 5) {
      if (record.retryTimer !== undefined) return;
      const delay = 50 * (2 ** fight.attempts);
      if (performance.now() + delay <= fight.deadline) {
        record.retryTimer = setTimeout(() => {
          record.retryTimer = undefined;
          if (isEnabled() && element.isConnected && element.playbackRate === 1 &&
              fight.attempts < 5 && performance.now() <= fight.deadline) {
            fight.attempts += 1;
            writeSpeed(element, fight.speed);
          }
          queueRefresh();
        }, delay);
        return;
      }
    }
    queueRefresh();
  }

  function trackMedia(element) {
    if (media.has(element)) return;
    const rec = {
      playOrder: isPlaying(element) ? ++playOrder : 0,
      visible: false,
      badge: null,
      fight: null,
      rotate: 0,
      flipX: false,
      hasCustomTransform: false,
      origTransform: "",
      origTransformOrigin: "",
    };
    media.set(element, rec);
    element.addEventListener("ratechange", onRateChange);
    if (element.localName === "video") {
      resizeObserver.observe(element);
      visibilityObserver.observe(element);
      if (isPlaying(element)) observeVideoFrameStep(element);
    }
    const remembered = getRememberedSpeedForHost();
    if (isEnabled() && prefs.remember && remembered !== null && remembered !== 1) {
      applySpeed([element], remembered);
    }
    if (isPlaying(element) && (currentBoostPct > 100 || currentVoiceEq) && canSafelyAttachWebAudio(element).ok) {
      applyAudioBoostToElement(element, currentBoostPct, currentVoiceEq);
    }
  }

  function untrackMedia(element, record) {
    clearFight(record);
    if (abLoop?.element === element) clearAbLoop();
    if (audioGraphs.has(element)) {
      rewireAudioGraph(audioGraphs.get(element), 100, false);
    }
    if (record.hasCustomTransform) {
      record.rotate = 0;
      record.flipX = false;
      applyElementTransformStyle(element, record);
    }
    element.removeEventListener("ratechange", onRateChange);
    resizeObserver.unobserve(element);
    visibilityObserver.unobserve(element);
    removeBadge(record);
    media.delete(element);
  }

  function onMediaEvent(event) {
    const element = event.composedPath()[0];
    if (!(element instanceof HTMLMediaElement)) return;
    trackMedia(element);
    if (event.type === "play") {
      media.get(element).playOrder = ++playOrder;
      observeVideoFrameStep(element);
    }
    if (event.type === "play" || event.type === "loadedmetadata") {
      if (!canSafelyAttachWebAudio(element).ok) {
        if (audioGraphs.has(element)) {
          rewireAudioGraph(audioGraphs.get(element), 100, false);
        }
      } else if (currentBoostPct > 100 || currentVoiceEq) {
        applyAudioBoostToElement(element, currentBoostPct, currentVoiceEq);
      }
    }
    if (event.type === "emptied" && abLoop?.element === element) clearAbLoop();
    if (event.type === "loadedmetadata" && abLoop?.element === element) {
      const dur = element.duration;
      if (Number.isFinite(dur) && dur > 0 && abLoop.start >= dur - 0.05) clearAbLoop();
    }
    queueRefresh();
  }

  function onRootScroll() {
    if (prefs.showBadge && media.size > 0) queueRefresh();
  }

  function observeRoot(root) {
    if (roots.has(root)) return;
    const observer = new MutationObserver((mutations) => {
      for (const mutation of mutations) {
        if (mutation.type === "attributes") {
          if (media.has(mutation.target)) queueRefresh();
          continue;
        }
        if (mutation.target.shadowRoot && !roots.has(mutation.target.shadowRoot)) {
          pendingNodes.add(mutation.target);
        }
        for (const node of mutation.addedNodes) {
          if (node.nodeType === Node.ELEMENT_NODE && !badgeHosts.has(node)) pendingNodes.add(node);
        }
        if (pendingNodes.size || [...mutation.removedNodes].some((node) =>
          node.nodeType === Node.ELEMENT_NODE && !badgeHosts.has(node)
        )) {
          queueRefresh();
        }
      }
    });
    observer.observe(root, { childList: true, subtree: true, attributes: true, attributeFilter: ["controls"] });
    roots.set(root, observer);
    for (const type of MEDIA_EVENTS) root.addEventListener(type, onMediaEvent, true);
    root.addEventListener("scroll", onRootScroll, true);
  }

  function unobserveRoot(root, observer) {
    observer.disconnect();
    for (const type of MEDIA_EVENTS) root.removeEventListener(type, onMediaEvent, true);
    root.removeEventListener("scroll", onRootScroll, true);
    roots.delete(root);
  }

  function scan(node, revisitRoots = false) {
    if (!node.isConnected || badgeHosts.has(node)) return;
    if (node instanceof Document || node instanceof ShadowRoot) observeRoot(node);
    const visit = (element) => {
      if (element instanceof HTMLMediaElement) trackMedia(element);
      if (element.shadowRoot && (revisitRoots || !roots.has(element.shadowRoot))) {
        scan(element.shadowRoot, revisitRoots);
      }
    };
    if (node.nodeType === Node.ELEMENT_NODE) visit(node);
    for (const element of node.querySelectorAll("*")) visit(element);
  }

  function discoverEventRoots(event) {
    for (const node of event.composedPath()) {
      if (node instanceof ShadowRoot && !roots.has(node)) {
        pendingNodes.add(node);
        queueRefresh();
      }
    }
  }

  function fullscreenElement() {
    let element = document.fullscreenElement;
    while (element?.shadowRoot?.fullscreenElement) element = element.shadowRoot.fullscreenElement;
    return element;
  }

  function containsMedia(container, element) {
    for (let node = element; node; node = node.assignedSlot || node.parentNode || node.host) {
      if (node === container) return true;
    }
    return false;
  }

  function createBadge(element) {
    const host = document.createElement("div");
    badgeHosts.add(host);
    const shadow = host.attachShadow({ mode: "closed" });
    const style = document.createElement("style");
    style.textContent = `
      ${ui?.getShadowThemeCss?.() || ""}
      :host { all: initial; z-index: 2147483647; display: block; width: max-content; }
      .pill {
        display: flex; align-items: center; border-radius: 99px; padding: 2px 5px;
        background: var(--bg-surface, #19243a); color: var(--text-primary, #f1f5f9);
        box-shadow: 0 1px 5px #0005; font: 600 12px/1.4 system-ui, sans-serif;
        opacity: .48; transition: opacity .15s ease; white-space: nowrap;
      }
      .pill:hover, .pill:focus-within { opacity: 1; }
      .rate { padding: 2px 4px; font-variant-numeric: tabular-nums; }
      .controls { display: flex; max-width: 0; overflow: hidden; }
      .pill:hover .controls, .pill:focus-within .controls { max-width: max-content; }
      button {
        border: 0; border-radius: 99px; padding: 2px 5px; min-width: 21px;
        background: transparent; color: inherit; font: inherit; cursor: pointer;
      }
      button:hover { background: var(--bg-hover, #24334f); }
      button:focus-visible { outline: 2px solid var(--focus-ring, #a9c1ff); outline-offset: -2px; }
    `;
    const pill = document.createElement("div");
    pill.className = "wb-root pill";
    for (const evt of ["pointerdown", "mousedown", "dblclick", "click"]) {
      pill.addEventListener(evt, (e) => e.stopPropagation());
    }
    const rate = document.createElement("span");
    rate.className = "rate";
    const btnRefs = {};
    const controls = (buttons) => {
      const group = document.createElement("span");
      group.className = "controls";
      for (const [id, label, title, action] of buttons) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = label;
        button.setAttribute("aria-label", title);
        button.title = title;
        button.addEventListener("click", (event) => {
          event.stopPropagation();
          action();
        });
        btnRefs[id] = button;
        group.append(button);
      }
      return group;
    };
    pill.append(
      controls([["slower", "−", ui?.t?.("badge.slower") || "Decrease playback speed", () => adjustSpeed(-getStep(), element)]]),
      rate,
      controls([
        ["faster", "+", ui?.t?.("badge.faster") || "Increase playback speed", () => adjustSpeed(getStep(), element)],
        ["reset", ui?.t?.("badge.reset") || "Reset", ui?.t?.("badge.resetTitle") || "Reset playback speed", () => resetSpeed(element)],
      ]),
    );
    shadow.append(style, pill);
    return { host, pill, rate, btnRefs, locale: ui?.getLocale?.() || "en" };
  }

  function removeBadge(record) {
    record.badge?.host.remove();
    record.badge = null;
  }

  function updateBadge(element, record, allowBadge, fullscreen) {
    if (element.localName !== "video") return;
    if (!allowBadge || !record.visible ||
        (fullscreen && (fullscreen === element || !containsMedia(fullscreen, element)))) {
      removeBadge(record);
      return;
    }
    const rect = element.getBoundingClientRect();
    const tiny = rect.width < 140 || rect.height < 80;
    if (!rect.width || !rect.height || (tiny && !element.controls && !isPlaying(element))) {
      removeBadge(record);
      return;
    }

    const badge = record.badge ??= createBadge(element);
    const parent = element.parentElement;
    const insideParent = parent && element.offsetParent === parent &&
      getComputedStyle(parent).position !== "static" && (!fullscreen || containsMedia(fullscreen, parent));
    const mount = insideParent ? parent : (fullscreen || document.documentElement);
    badge.host.style.position = insideParent ? "absolute" : "fixed";
    badge.host.style.left = `${(insideParent ? element.offsetLeft : Math.max(0, rect.left)) + 8}px`;
    badge.host.style.top = `${(insideParent ? element.offsetTop : Math.max(0, rect.top)) + 8}px`;
    badge.pill.dataset.theme = ui?.getTheme?.() || "dark";
    const curLoc = ui?.getLocale?.() || "en";
    if (badge.locale !== curLoc && badge.btnRefs) {
      badge.locale = curLoc;
      const slowerTitle = ui?.t?.("badge.slower") || "Decrease playback speed";
      const fasterTitle = ui?.t?.("badge.faster") || "Increase playback speed";
      const resetTxt = ui?.t?.("badge.reset") || "Reset";
      const resetTitle = ui?.t?.("badge.resetTitle") || "Reset playback speed";
      if (badge.btnRefs.slower) {
        badge.btnRefs.slower.title = slowerTitle;
        badge.btnRefs.slower.setAttribute("aria-label", slowerTitle);
      }
      if (badge.btnRefs.faster) {
        badge.btnRefs.faster.title = fasterTitle;
        badge.btnRefs.faster.setAttribute("aria-label", fasterTitle);
      }
      if (badge.btnRefs.reset) {
        badge.btnRefs.reset.textContent = resetTxt;
        badge.btnRefs.reset.title = resetTitle;
        badge.btnRefs.reset.setAttribute("aria-label", resetTitle);
      }
    }
    const label = `${readSpeed(element)}x`;
    if (badge.rate.textContent !== label) badge.rate.textContent = label;
    if (badge.host.parentNode !== mount) mount.append(badge.host);
  }

  function queueRefresh() {
    if (!stopped && refreshTimer === undefined) refreshTimer = setTimeout(refresh, 40);
  }

  function refresh() {
    refreshTimer = undefined;
    for (const node of pendingNodes) scan(node);
    pendingNodes.clear();
    for (const [root, observer] of roots) {
      if (root instanceof ShadowRoot && !root.host.isConnected) unobserveRoot(root, observer);
    }
    const allowBadge = isEnabled() && prefs.showBadge;
    const fullscreen = fullscreenElement();
    for (const [element, record] of media) {
      if (element.isConnected) {
        if (record.hasCustomTransform) applyElementTransformStyle(element, record);
        updateBadge(element, record, allowBadge, fullscreen);
      } else {
        untrackMedia(element, record);
      }
    }
    reportState();
  }

  function applyPrefs(raw) {
    const wasEnabled = isEnabled();
    const previous = prefs;
    const merged = { ...DEFAULT_PREFS, ...raw, ...pendingPrefs };
    merged.excludedHosts = Array.isArray(merged.excludedHosts) ? merged.excludedHosts : [];
    merged.domainSpeeds = normalizeDomainSpeeds(merged.domainSpeeds);
    for (const [h, spd] of pendingDomainUpdates) {
      merged.domainSpeeds = touchDomainSpeed(merged.domainSpeeds, h, spd);
    }
    merged.holdSpeedEnabled = merged.holdSpeedEnabled !== false;
    merged.holdKey = normalizeHoldKey(merged.holdKey);
    merged.holdRate = normalizeHoldRate(merged.holdRate);
    prefs = merged;
    if (!isEnabled()) {
      releaseHoldSpeed();
      for (const record of media.values()) clearFight(record);
    } else {
      const host = currentHostKey();
      const prevHostSpeed = normalizeSpeed(previous.domainSpeeds?.[host]);
      const nextHostSpeed = normalizeSpeed(prefs.domainSpeeds?.[host]);
      if (prefs.remember && (!previous.remember || !wasEnabled || prevHostSpeed !== nextHostSpeed)) {
        if (nextHostSpeed !== null && nextHostSpeed !== 1) {
          applySpeed(media.keys(), nextHostSpeed);
        } else if (nextHostSpeed === null && prevHostSpeed && prevHostSpeed !== 1) {
          applySpeed(media.keys(), 1);
        }
      }
    }
    queueRefresh();
  }

  let saveRetryTimer;
  let storageWriteChain = Promise.resolve();

  function savePrefs(patch) {
    Object.assign(prefs, patch);
    Object.assign(pendingPrefs, patch);
    clearTimeout(storageTimer);
    storageTimer = setTimeout(() => {
      storageWriteChain = storageWriteChain.then(async () => {
        try {
          if (stopped || (!Object.keys(pendingPrefs).length && !pendingDomainUpdates.size)) return;
          const flushedPrefs = { ...pendingPrefs };
          const flushedDomains = new Map(pendingDomainUpdates);
          const bgPatch = { ...flushedPrefs };
          if (flushedDomains.size > 0) {
            delete bgPatch.domainSpeeds;
          }
          let savedViaBg = false;
          if (typeof extension?.runtime?.sendMessage === "function") {
            try {
              const bgRes = await extension.runtime.sendMessage({
                action: "merge_speed_prefs",
                patch: bgPatch,
                domainUpdates: Array.from(flushedDomains.entries()),
              });
              if (bgRes?.ok) savedViaBg = true;
            } catch (_) {}
          }
          if (!savedViaBg) {
            const stored = await extension?.storage?.sync?.get(PREFS_KEY);
            const base = stored?.[PREFS_KEY] || {};
            const next = { ...DEFAULT_PREFS, ...base, ...flushedPrefs };
            if (flushedDomains.size || flushedPrefs.domainSpeeds || base.domainSpeeds) {
              let mergedDomains = normalizeDomainSpeeds(base.domainSpeeds);
              for (const [h, spd] of flushedDomains) {
                mergedDomains = touchDomainSpeed(mergedDomains, h, spd);
              }
              next.domainSpeeds = mergedDomains;
            }
            await extension?.storage?.sync?.set({ [PREFS_KEY]: next });
          }
          for (const k of Object.keys(flushedPrefs)) {
            if (pendingPrefs[k] === flushedPrefs[k]) delete pendingPrefs[k];
          }
          for (const [h, spd] of flushedDomains) {
            if (pendingDomainUpdates.get(h) === spd) pendingDomainUpdates.delete(h);
          }
        } catch (_) {
          clearTimeout(saveRetryTimer);
          if (!stopped) saveRetryTimer = setTimeout(() => savePrefs({}), 600);
        }
      });
    }, 120);
  }

  function setSpeed(raw, element = activeMedia()) {
    const speed = normalizeSpeed(raw);
    if (stopped || !isEnabled() || !element || speed === null) return getState();
    applySpeed([element], speed);
    persistSpeedForHost(speed);
    reportState();
    return getState();
  }

  function getStep() {
    const step = Number(prefs.step);
    return Number.isFinite(step) && step > 0 ? step : DEFAULT_PREFS.step;
  }

  function adjustSpeed(delta, element = activeMedia()) {
    return setSpeed(readSpeed(element) + Number(delta), element);
  }

  function resetSpeed(element = activeMedia()) {
    return setSpeed(1, element);
  }

  function togglePreferred(element = activeMedia()) {
    const preferred = normalizeSpeed(prefs.preferred) ?? DEFAULT_PREFS.preferred;
    return setSpeed(readSpeed(element) === preferred ? 1 : preferred, element);
  }

  function toggleBadge() {
    if (stopped || !isEnabled()) return prefs.showBadge;
    savePrefs({ showBadge: !prefs.showBadge });
    queueRefresh();
    return prefs.showBadge;
  }

  function getShadowRootAny(element) {
    if (!element) return null;
    if (element.shadowRoot) return element.shadowRoot;
    try {
      if (typeof extension?.dom?.openOrClosedShadowRoot === "function") {
        return extension.dom.openOrClosedShadowRoot(element);
      }
    } catch (_) {}
    return null;
  }

  function isEditableElement(el) {
    if (!el) return false;
    if (el.isContentEditable) return true;
    if (el.matches?.("input, textarea, select")) return true;
    const role = el.getAttribute?.("role")?.toLowerCase?.();
    return role === "textbox" || role === "searchbox" || role === "combobox";
  }

  function onKeyDown(event) {
    if (!event.isTrusted || !isEnabled() || !prefs.hotkeysEnabled || event.ctrlKey || event.altKey ||
        event.metaKey || event.defaultPrevented || event.isComposing) return;
    let focused = document.activeElement;
    for (let depth = 0; focused && depth < 16; depth++) {
      const sr = getShadowRootAny(focused);
      if (!sr?.activeElement || sr.activeElement === focused) break;
      focused = sr.activeElement;
    }
    if (isEditableElement(focused) || event.composedPath().some(isEditableElement)) return;

    const key = event.key.toLowerCase();
    const element = hotkeyMedia();
    if (prefs.holdSpeedEnabled && !event.shiftKey && key === normalizeHoldKey(prefs.holdKey)) {
      if (holdState) {
        if (holdState.key === key) {
          event.preventDefault();
          event.stopPropagation();
        }
        return;
      }
      if (!event.repeat && element) {
        event.preventDefault();
        event.stopPropagation();
        startHoldSpeed(key, element);
      }
      return;
    }

    if ((event.key === "," || event.key === ".") && !event.shiftKey && !IS_YOUTUBE_HOST) {
      const vid = activeVideo();
      if (vid && vid.paused && !vid.ended && isHotkeyEligible(vid, media.get(vid))) {
        event.preventDefault();
        event.stopPropagation();
        stepFrame(event.key === "," ? -1 : 1, vid);
      }
      return;
    }

    if (event.shiftKey || key.length !== 1 || !"sdrgzxv".includes(key) || !element) return;
    event.preventDefault();
    event.stopPropagation();
    if (key === "s") adjustSpeed(-getStep(), element);
    else if (key === "d") adjustSpeed(getStep(), element);
    else if (key === "r") resetSpeed(element);
    else if (key === "g") togglePreferred(element);
    else if (key === "v") {
      if (!event.repeat && element.localName === "video") toggleBadge();
    } else {
      const end = Number.isFinite(element.duration) ? element.duration : Infinity;
      element.currentTime = Math.min(end, Math.max(0, element.currentTime + (key === "z" ? -10 : 10)));
    }
  }

  function onKeyUp(event) {
    if (!holdState) return;
    if (event.key?.toLowerCase() === holdState.key) {
      event.preventDefault();
      event.stopPropagation();
      releaseHoldSpeed();
    }
  }

  function onVisibilityChange() {
    if (document.hidden) releaseHoldSpeed();
  }

  function onStorageChanged(changes, area) {
    if (area !== "sync" || !changes[PREFS_KEY]) return;
    prefsRevision += 1;
    applyPrefs(changes[PREFS_KEY].newValue);
  }

  function handleMediaToolAction(msg, respond) {
    const sub = msg?.subAction;
    if (!sub) {
      respond({ ok: false, reason: "missing_sub_action" });
      return false;
    }
    scan(document, true);
    if (sub === "get_position") {
      respond(getPosition());
      return false;
    }
    if (sub === "step_frame") {
      respond(stepFrame(msg.delta));
      return false;
    }
    if (sub === "set_ab_loop") {
      respond(setAbLoop(msg.start, msg.end));
      return false;
    }
    if (sub === "clear_ab_loop") {
      respond(clearAbLoop());
      return false;
    }
    if (sub === "get_ab_loop") {
      const loop = getAbLoop();
      const hasTarget = Boolean(loop.active || activeVideo() || activeMedia());
      respond(hasTarget ? { ok: true, ...loop } : { ok: false, reason: "no_video", ...loop });
      return false;
    }
    if (sub === "rotate_90") {
      respond(rotateTransform(90));
      return false;
    }
    if (sub === "toggle_flip") {
      respond(toggleFlipX());
      return false;
    }
    if (sub === "reset_transform") {
      respond(resetTransform());
      return false;
    }
    if (sub === "get_transform") {
      respond(getTransform());
      return false;
    }
    if (sub === "get_audio_boost") {
      respond(getAudioBoostState());
      return false;
    }
    if (sub === "set_audio_boost") {
      const rawGain = msg.gainPct !== undefined ? msg.gainPct : msg.gain_pct;
      const rawEq = msg.voiceEq !== undefined ? msg.voiceEq : msg.voice_eq;
      respond(setAudioBoost(rawGain, rawEq));
      return false;
    }
    if (sub === "reset_audio_boost") {
      respond(resetAudioBoost());
      return false;
    }
    if (sub === "screenshot") {
      captureScreenshot().then(respond).catch(() => respond({ ok: false, reason: "drm_or_cors" }));
      return true;
    }
    if (sub === "toggle_pip") {
      togglePiP().then(respond).catch(() => respond({ ok: false, reason: "pip_failed" }));
      return true;
    }
    respond({ ok: false, reason: "unknown_sub_action" });
    return false;
  }

  function onMessage(message, _sender, respond) {
    if (message?.type === "get_frame_speed") {
      scan(document, true);
      respond({ ok: true, ...getState() });
      queueRefresh();
    } else if (message?.type === "apply_page_speed") {
      const speed = normalizeSpeed(message.speed);
      if (!isEnabled() || speed === null) {
        respond({ ok: false, ...getState() });
        return;
      }
      scan(document, true);
      releaseHoldSpeed();
      applySpeed(media.keys(), speed);
      if (window.top === window) persistSpeedForHost(speed);
      reportState();
      respond({ ok: true, ...getState() });
    } else if (message?.type === "media_tool_action") {
      return handleMediaToolAction(message, respond);
    }
  }

  const signal = listeners.signal;
  document.addEventListener("keydown", onKeyDown, { capture: true, signal });
  document.addEventListener("keyup", onKeyUp, { capture: true, signal });
  document.addEventListener("visibilitychange", onVisibilityChange, { signal });
  window.addEventListener("blur", releaseHoldSpeed, { signal });
  document.addEventListener("pointerdown", discoverEventRoots, { capture: true, signal });
  document.addEventListener("focusin", discoverEventRoots, { capture: true, signal });
  document.addEventListener("fullscreenchange", queueRefresh, { capture: true, signal });
  window.addEventListener("resize", queueRefresh, { signal });
  window.addEventListener("pagehide", () => {
    releaseHoldSpeed();
    clearAbLoop();
    try {
      extension?.runtime?.sendMessage({ action: "report_tab_speed_unloaded" }).catch(() => {});
    } catch (_) {}
  }, { signal });
  const unsubscribeTheme = ui?.subscribe?.(queueRefresh);
  extension?.runtime?.onMessage.addListener(onMessage);
  extension?.storage?.onChanged.addListener(onStorageChanged);
  window.__ytdlpSpeed = {
    getState,
    setSpeed,
    adjustSpeed,
    resetSpeed,
    togglePreferred,
    toggleBadge,
    subscribe,
    getPosition,
    stepFrame,
    setAbLoop,
    clearAbLoop,
    getAbLoop,
    captureScreenshot,
    setTransform,
    rotateTransform,
    toggleFlipX,
    resetTransform,
    getTransform,
    getAudioBoostState,
    setAudioBoost,
    resetAudioBoost,
    togglePiP,
  };
  window.__ytdlpSpeedCleanup = () => {
    stopped = true;
    currentBoostPct = 100;
    currentVoiceEq = false;
    releaseHoldSpeed();
    clearAbLoop();
    listeners.abort();
    speedSubscribers.clear();
    unsubscribeTheme?.();
    try {
      extension?.runtime?.onMessage.removeListener(onMessage);
      extension?.storage?.onChanged.removeListener(onStorageChanged);
    } catch (_) {
      // Extension context may already be invalidated.
    }
    clearTimeout(refreshTimer);
    clearTimeout(storageTimer);
    clearTimeout(saveRetryTimer);
    resizeObserver.disconnect();
    visibilityObserver.disconnect();
    for (const [root, observer] of roots) unobserveRoot(root, observer);
    for (const [element, record] of media) untrackMedia(element, record);
    for (const el of document.querySelectorAll(MEDIA_SELECTOR)) {
      if (audioGraphs.has(el)) rewireAudioGraph(audioGraphs.get(el), 100, false);
    }
    pendingNodes.clear();
    delete window.__ytdlpSpeed;
    delete window.__ytdlpSpeedCleanup;
  };

  observeRoot(document);
  (async () => {
    const revision = prefsRevision;
    try {
      const stored = await extension?.storage?.sync?.get(PREFS_KEY);
      if (!stopped && revision === prefsRevision) applyPrefs(stored?.[PREFS_KEY]);
    } catch (_) {
      // Defaults also work before sync preferences are available.
    }
    if (!stopped) {
      scan(document);
      queueRefresh();
    }
  })();
})();
