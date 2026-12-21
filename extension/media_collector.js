(() => {
  const COLLECTOR_VERSION = 4;
  if (window.__ytdlpBridgeCollectorVersion === COLLECTOR_VERSION) {
    try {
      window.postMessage({ type: "__ytdlp_bridge_media_sniff_ready__" }, "*");
    } catch (_) {}
    return;
  }
  if (typeof window.__ytdlpBridgeCollectorCleanup === "function") {
    try {
      window.__ytdlpBridgeCollectorCleanup();
    } catch (_) {}
  }

  const SNIFF_MSG_TYPE = "__ytdlp_bridge_media_sniff__";
  const PLAYLIST_MSG_TYPE = "__ytdlp_bridge_playlist_sniff__";
  const READY_MSG_TYPE = "__ytdlp_bridge_media_sniff_ready__";
  const PLAYLIST_REQ_TYPE = "__ytdlp_bridge_playlist_scan__";
  const STREAM_EXT_RE = /\.(?:m3u8|mpd)(?:[?#]|$)/i;
  const AUDIO_EXT_RE = /\.(?:mp3|m4a|aac|ogg|opus|flac|wav)(?:[?#]|$)/i;
  const MEDIA_EXT_RE = /\.(?:m3u8|mpd|mp4|m4v|mov|webm|mkv|flv|mp3|m4a|aac|flac|ogg|opus|wav)(?:[?#]|$)/i;
  const MEDIA_SCRIPT_URL_RE =
    /(?:https?:\/\/|\/\/)[^\s"'`<>\\)\]}]+?\.(?:m3u8|mpd|mp4|m4v|mov|webm|mkv|flv|mp3|m4a|aac|flac|ogg|opus|wav)(?:\?[^\s"'`<>\\)\]}]*)?(?=$|[\s"'`<>\\)\]},;#])/gi;
  const SEGMENT_URL_RE =
    /(?:googlevideo\.com\/videoplayback|\.(?:ts|m4s|cmfv|cmfa)(?:[?#]|$)|(?:^|\/)(?:seg(?:ment)?|chunk|frag(?:ment)?|part|init)[-_a-z0-9]*\.(?:mp4|m4s|m4a|m4v|aac|webm)(?:[?#]|$)|[?&](?:seg(?:ment)?|chunk|frag(?:ment)?|bytestart|byteend)=)/i;
  const MAX_COLLECTED = 200;

  const collectedByUrl = new Map();
  const collectedPlaylistByUrl = new Map();
  const ackedSigs = new Map();
  let flushTimer = null;
  let flushing = false;
  let flushPending = false;
  let lastRouteKey = stripHash(location.href);

  function stripHash(raw) {
    const s = String(raw || "");
    const idx = s.indexOf("#");
    if (idx < 0) return s;
    const frag = s.slice(idx);
    return frag.startsWith("#/") || frag.startsWith("#!") ? s : s.slice(0, idx);
  }

  function requestSnifferReplay() {
    try {
      window.postMessage({ type: READY_MSG_TYPE }, "*");
    } catch (_) {}
  }

  function requestPlaylistBuffer() {
    try {
      window.postMessage({ type: PLAYLIST_REQ_TYPE }, "*");
    } catch (_) {}
  }

  function checkRouteChange() {
    const next = stripHash(location.href);
    if (next !== lastRouteKey) {
      lastRouteKey = next;
      collectedByUrl.clear();
      collectedPlaylistByUrl.clear();
      ackedSigs.clear();
    }
  }

  function normalizeCandidateUrl(rawVal) {
    if (typeof rawVal !== "string") return "";
    let s = rawVal
      .trim()
      .replace(/\\\//g, "/")
      .replace(/\\u002f/gi, "/")
      .replace(/\\u0026/gi, "&")
      .replace(/&amp;/g, "&");
    if (!s || s.length > 2048 || /^(?:blob|data|javascript|mailto|tel):/i.test(s)) return "";
    if (!/^https?:\/\//i.test(s)) {
      if (s.startsWith("//")) {
        s = `${(location.protocol === "http:" || location.protocol === "https:") ? location.protocol : "https:"}${s}`;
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

  function toItem(rawUrl, title = "", forceAudio = false, source = "sniff") {
    const url = normalizeCandidateUrl(rawUrl);
    if (!url) return null;
    const isStream = STREAM_EXT_RE.test(url);
    const isMedia = MEDIA_EXT_RE.test(url);
    if (!isStream && !isMedia) {
      if (source !== "tag") return null;
      try {
        if (new URL(url).origin !== location.origin) return null;
      } catch (_) {
        return null;
      }
    }
    const cleanPath = url.split("?")[0].split("#")[0];
    const extMatch = cleanPath.match(/\.([a-z0-9]{2,5})$/i);
    const isAudio = Boolean(forceAudio) || AUDIO_EXT_RE.test(url);
    const ext = extMatch ? extMatch[1].toUpperCase() : isStream ? "M3U8" : isAudio ? "AUDIO" : "VIDEO";
    return {
      url,
      title: String(title || "").trim().slice(0, 160),
      ext,
      is_stream: isStream,
      is_audio: isAudio,
      source,
      frame_url: location.href,
    };
  }

  function upsertIntoMap(targetMap, rawItems) {
    let changed = false;
    for (const raw of rawItems || []) {
      const item =
        raw && typeof raw === "object"
          ? toItem(raw.url, raw.title || "", Boolean(raw.is_audio), raw.source || "sniff")
          : toItem(raw, "", false, "sniff");
      if (!item) continue;
      const prev = targetMap.get(item.url);
      if (prev) {
        if (!prev.title && item.title) {
          prev.title = item.title;
          changed = true;
        }
        continue;
      }
      if (targetMap.size >= MAX_COLLECTED) {
        const firstKey = targetMap.keys().next().value;
        if (firstKey) {
          targetMap.delete(firstKey);
          if (targetMap === collectedByUrl) ackedSigs.delete(firstKey);
        }
      }
      targetMap.set(item.url, item);
      changed = true;
    }
    return changed;
  }

  function upsertCollected(rawItems) {
    checkRouteChange();
    const changed = upsertIntoMap(collectedByUrl, rawItems);
    if (changed) scheduleFlush();
    return changed;
  }

  function sendRuntime(msg) {
    return new Promise((resolve) => {
      try {
        chrome.runtime.sendMessage(msg, (resp) => {
          if (chrome.runtime.lastError) {
            resolve({ ok: false, error: chrome.runtime.lastError.message });
            return;
          }
          resolve(resp || { ok: false });
        });
      } catch (err) {
        resolve({ ok: false, error: err?.message || String(err) });
      }
    });
  }

  async function flushToBackground(forceAll = false) {
    checkRouteChange();
    if (flushing) {
      flushPending = true;
      return;
    }
    const pending = [];
    for (const item of collectedByUrl.values()) {
      const sig = `${item.url}|${item.title || ""}|${item.source || ""}`;
      if (forceAll || ackedSigs.get(item.url) !== sig) {
        pending.push({ item, sig });
      }
    }
    if (!pending.length) return;
    flushing = true;
    const hasMore = pending.length > 120;
    let batchOk = false;
    try {
      const batch = pending.slice(0, 120);
      const resp = await sendRuntime({
        action: "register_dom_media",
        items: batch.map((b) => b.item),
        frame_url: location.href,
      });
      if (resp?.ok) {
        batchOk = true;
        for (const b of batch) {
          ackedSigs.set(b.item.url, b.sig);
        }
      }
    } finally {
      flushing = false;
      if (flushPending || (hasMore && batchOk)) {
        flushPending = false;
        scheduleFlush();
      }
    }
  }

  function scheduleFlush() {
    if (flushTimer) return;
    flushTimer = setTimeout(() => {
      flushTimer = null;
      flushToBackground(false);
    }, 120);
  }

  function scanFramePlayers() {
    checkRouteChange();
    if (window === window.top) return;
    const found = [];
    const lazyAttrs = ["src", "data-src", "data-url", "data-file", "data-stream", "data-mp4", "data-mp3", "data-m3u8", "data-hls"];
    document.querySelectorAll("video, audio").forEach((el) => {
      const isAud = el.tagName === "AUDIO";
      const title = el.getAttribute("title") || el.getAttribute("aria-label") || document.title || "";
      if (el.currentSrc) found.push({ url: el.currentSrc, title, is_audio: isAud, source: "tag" });
      if (el.src) found.push({ url: el.src, title, is_audio: isAud, source: "tag" });
      for (const attr of lazyAttrs) {
        const v = el.getAttribute(attr);
        if (v) found.push({ url: v, title, is_audio: isAud, source: "tag" });
      }
      el.querySelectorAll("source").forEach((s) => {
        for (const attr of lazyAttrs) {
          const v = s.getAttribute(attr);
          if (v) found.push({ url: v, title, is_audio: isAud, source: "tag" });
        }
      });
    });
    if (found.length) upsertCollected(found);
  }

  function scanFramePlaylistCatalog() {
    checkRouteChange();
    const found = [];
    const lazyAttrs = ["data-vid", "data-video", "data-audio", "data-stream", "data-mp3", "data-mp4", "data-m3u8", "data-hls", "data-file", "data-src", "data-url"];
    document
      .querySelectorAll("[data-vid], [data-video], [data-audio], [data-stream], [data-mp3], [data-mp4], [data-m3u8], [data-hls], [data-file], [data-src], [data-url]")
      .forEach((el) => {
        for (const attr of lazyAttrs) {
          const v = el.getAttribute(attr);
          if (!v) continue;
          found.push({ url: v, is_audio: attr === "data-audio" || attr === "data-mp3", source: "dom" });
        }
      });
    const scripts = document.querySelectorAll("script:not([src])");
    for (let i = 0; i < Math.min(scripts.length, 60); i++) {
      const txt = scripts[i].textContent || "";
      if (txt.length < 12 || txt.length > 524_288) continue;
      const norm = txt.replace(/\\\//g, "/").replace(/\\u002f/gi, "/").replace(/\\u0026/gi, "&").replace(/&amp;/g, "&");
      MEDIA_SCRIPT_URL_RE.lastIndex = 0;
      let m;
      while ((m = MEDIA_SCRIPT_URL_RE.exec(norm)) !== null) {
        found.push({ url: m[0], source: "script" });
        if (found.length >= 120) break;
      }
      if (found.length >= 120) break;
    }
    if (found.length) upsertIntoMap(collectedPlaylistByUrl, found);
  }

  const onWindowMsg = (ev) => {
    if (ev.source !== window) return;
    const d = ev.data;
    if (!d || !Array.isArray(d.items) || !d.items.length) return;
    if (d.type === SNIFF_MSG_TYPE) {
      upsertCollected(d.items.slice(0, 120));
    } else if (d.type === PLAYLIST_MSG_TYPE) {
      checkRouteChange();
      upsertIntoMap(collectedPlaylistByUrl, d.items.slice(0, 150));
    }
  };
  window.addEventListener("message", onWindowMsg);

  const onRuntimeMsg = (msg, _sender, sendResponse) => {
    if (!msg || typeof msg !== "object") return false;
    if (msg.type === "resync_frame_media") {
      if (window === window.top && typeof window.__ytdlpUniversalBridgeCleanup === "function") {
        return false;
      }
      requestSnifferReplay();
      scanFramePlayers();
      flushToBackground(true).then(() => sendResponse({ ok: true, count: collectedByUrl.size }));
      return true;
    }
    if (msg.type === "scan_frame_playlist") {
      if (window === window.top) return false;
      requestPlaylistBuffer();
      scanFramePlaylistCatalog();
      setTimeout(async () => {
        const items = Array.from(collectedPlaylistByUrl.values()).slice(0, 150);
        if (items.length) {
          await sendRuntime({ action: "register_playlist_candidates", items, frame_url: location.href });
        }
        sendResponse({ ok: true, items });
      }, 60);
      return true;
    }
    return false;
  };
  chrome.runtime.onMessage.addListener(onRuntimeMsg);

  const onDomLoaded = () => {
    requestSnifferReplay();
    scanFramePlayers();
  };
  const onWinLoad = () => {
    requestSnifferReplay();
    setTimeout(scanFramePlayers, 350);
  };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", onDomLoaded, { once: true });
  } else {
    scanFramePlayers();
  }
  window.addEventListener("load", onWinLoad, { once: true });

  requestSnifferReplay();
  const lateReplayTimer = setTimeout(requestSnifferReplay, 160);

  window.__ytdlpBridgeCollectorVersion = COLLECTOR_VERSION;
  window.__ytdlpBridgeCollectorCleanup = () => {
    clearTimeout(lateReplayTimer);
    if (flushTimer) clearTimeout(flushTimer);
    window.removeEventListener("message", onWindowMsg);
    document.removeEventListener("DOMContentLoaded", onDomLoaded);
    window.removeEventListener("load", onWinLoad);
    try {
      chrome.runtime.onMessage.removeListener(onRuntimeMsg);
    } catch (_) {}
  };
})();
