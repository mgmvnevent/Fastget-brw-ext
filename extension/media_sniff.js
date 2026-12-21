(() => {
  const SNIFF_VERSION = 5;
  if (window.__ytdlpBridgeMediaSniffVersion === SNIFF_VERSION) return;
  if (typeof window.__ytdlpBridgeMediaSniffCleanup === "function") {
    try {
      window.__ytdlpBridgeMediaSniffCleanup();
    } catch (_) {}
  }

  const MSG_TYPE = "__ytdlp_bridge_media_sniff__";
  const PLAYLIST_MSG_TYPE = "__ytdlp_bridge_playlist_sniff__";
  const READY_MSG_TYPE = "__ytdlp_bridge_media_sniff_ready__";
  const PLAYLIST_REQ_TYPE = "__ytdlp_bridge_playlist_scan__";
  const STREAM_RE = /\.(?:m3u8|mpd)(?:[?#]|$)/i;
  const DIRECT_MEDIA_RE = /\.(?:m3u8|mpd|mp4|m4v|mov|webm|mkv|flv|mp3|m4a|aac|flac|ogg|opus|wav)(?:[?#]|$)/i;
  const MEDIA_URL_RE =
    /(?:https?:\/\/|\/\/)[^\s"'`<>\\)\]}]+?\.(?:m3u8|mpd|mp4|m4v|mov|webm|mkv|flv|mp3|m4a|aac|flac|ogg|opus|wav)(?:\?[^\s"'`<>\\)\]}]*)?(?=$|[\s"'`<>\\)\]},;#])/gi;
  const SEGMENT_RE =
    /(?:googlevideo\.com\/videoplayback|\.(?:ts|m4s|cmfv|cmfa)(?:[?#]|$)|(?:^|\/)(?:seg(?:ment)?|chunk|frag(?:ment)?|part|init)[-_a-z0-9]*\.(?:mp4|m4s|m4a|m4v|aac|webm)(?:[?#]|$)|[?&](?:seg(?:ment)?|chunk|frag(?:ment)?|bytestart|byteend)=)/i;
  const WATCHED_ATTR_SET = new Set([
    "src",
    "data-src",
    "data-url",
    "data-file",
    "data-vid",
    "data-video",
    "data-audio",
    "data-stream",
    "data-mp3",
    "data-mp4",
    "data-m3u8",
    "data-hls",
    "data-content",
  ]);
  const AUDIO_RE = /\.(?:mp3|m4a|aac|flac|ogg|opus|wav)(?:[?#]|$)/i;
  const JSON_MEDIA_KEYS = new Set([
    "url",
    "src",
    "file",
    "files",
    "stream",
    "streamurl",
    "stream_url",
    "media",
    "mediaurl",
    "media_url",
    "audio",
    "audiourl",
    "audio_url",
    "video",
    "videourl",
    "video_url",
    "hls",
    "hlsurl",
    "hls_url",
    "dash",
    "dashurl",
    "dash_url",
    "mp3",
    "mp4",
    "m3u8",
    "source",
    "sources",
    "contenturl",
    "playurl",
    "play_url",
    "downloadurl",
    "download_url",
    "link",
    "href",
  ]);
  const JSON_TITLE_KEYS = ["title", "name", "songName", "trackName", "chapterName", "episodeName", "label", "caption"];
  const MAX_SEEN = 250;
  const MAX_TEXT_SCAN = 524_288;

  const bufferedItems = new Map();
  const bufferedPlaylistItems = new Map();
  let lastRouteKey = stripHash(location.href);
  let routeStartPerfTime = 0;

  function stripHash(raw) {
    const s = String(raw || "");
    const idx = s.indexOf("#");
    if (idx < 0) return s;
    const frag = s.slice(idx);
    return frag.startsWith("#/") || frag.startsWith("#!") ? s : s.slice(0, idx);
  }

  function checkRouteChange() {
    const nextKey = stripHash(location.href);
    if (nextKey !== lastRouteKey) {
      lastRouteKey = nextKey;
      routeStartPerfTime = typeof performance !== "undefined" && typeof performance.now === "function" ? performance.now() : 0;
      bufferedItems.clear();
      bufferedPlaylistItems.clear();
    }
  }

  function postChunk(msgType, items) {
    if (!items || !items.length) return;
    // Always post strictly to own `window` with "*" so sandboxed iframes (opaque 'null' origin) never throw origin mismatch errors.
    for (let i = 0; i < items.length; i += 60) {
      const slice = items.slice(i, i + 60);
      try {
        window.postMessage({ type: msgType, items: slice }, "*");
      } catch (_) {}
    }
  }

  function normalizeUrl(raw, baseHref = null, allowExtensionlessSameOrigin = false) {
    if (typeof raw !== "string") return "";
    let s = raw
      .trim()
      .replace(/\\\//g, "/")
      .replace(/\\u002f/gi, "/")
      .replace(/\\u0026/gi, "&")
      .replace(/&amp;/g, "&");
    if (!s || s.length > 2048 || /^(?:blob|data|javascript|mailto|tel):/i.test(s)) return "";
    if (s.startsWith("//")) s = `${(location.protocol === "http:" || location.protocol === "https:") ? location.protocol : "https:"}${s}`;
    try {
      const u = new URL(s, baseHref || location.href);
      if (u.protocol !== "http:" && u.protocol !== "https:") return "";
      const href = u.href;
      if (SEGMENT_RE.test(href)) return "";
      if (!DIRECT_MEDIA_RE.test(href)) {
        if (!allowExtensionlessSameOrigin) return "";
        if (u.origin !== location.origin) return "";
      }
      return href;
    } catch (_) {
      return "";
    }
  }

  function buildNormalizedItems(candidates, baseHref = null) {
    const out = [];
    const localSeen = new Set();
    for (const c of candidates || []) {
      const isObj = c && typeof c === "object";
      const rawUrl = isObj ? c.url : c;
      const source = isObj && c.source ? String(c.source) : "sniff";
      const url = normalizeUrl(rawUrl, baseHref, source === "tag");
      if (!url || localSeen.has(url)) continue;
      localSeen.add(url);
      const title = isObj && c.title ? String(c.title).trim().slice(0, 160) : "";
      const isStream = STREAM_RE.test(url);
      const isAudio = Boolean(isObj && c.is_audio) || AUDIO_RE.test(url);
      const extMatch = url.split("?")[0].split("#")[0].match(/\.([a-z0-9]{2,5})$/i);
      const ext = extMatch ? extMatch[1].toUpperCase() : isStream ? "M3U8" : isAudio ? "AUDIO" : "VIDEO";
      out.push({ url, title, ext, is_stream: isStream, is_audio: isAudio, source });
      if (out.length >= 150) break;
    }
    return out;
  }

  function storeInMap(map, item) {
    const prev = map.get(item.url);
    if (prev) {
      if (!prev.title && item.title) {
        prev.title = item.title;
        return prev;
      }
      return null;
    }
    if (map.size >= MAX_SEEN) {
      const firstKey = map.keys().next().value;
      if (firstKey) map.delete(firstKey);
    }
    map.set(item.url, item);
    return item;
  }

  function emitItems(candidates, baseHref = null, playlistOnly = false) {
    checkRouteChange();
    const normalized = buildNormalizedItems(candidates, baseHref);
    if (!normalized.length) return;
    if (playlistOnly) {
      for (const item of normalized) storeInMap(bufferedPlaylistItems, item);
      return;
    }
    const toPost = [];
    for (const item of normalized) {
      const stored = storeInMap(bufferedItems, item);
      if (stored) toPost.push(stored);
    }
    if (toPost.length) postChunk(MSG_TYPE, toPost);
  }

  function extractTitleNearMatch(text, idx) {
    const slice = text.slice(Math.max(0, idx - 320), Math.min(text.length, idx + 320));
    const m = slice.match(/"(?:title|name|songName|trackName|chapterName|episodeName|label|caption)"\s*:\s*"([^"\\]{2,120})"/i);
    return m ? m[1].trim() : "";
  }

  function pickObjectTitle(obj) {
    if (!obj || typeof obj !== "object") return "";
    for (const k of JSON_TITLE_KEYS) {
      if (typeof obj[k] === "string" && obj[k].trim().length >= 2) {
        return obj[k].trim().slice(0, 160);
      }
    }
    return "";
  }

  function collectJsonMedia(root) {
    const found = [];
    const stack = [{ node: root, inheritedTitle: "" }];
    let visited = 0;
    while (stack.length && visited < 4000 && found.length < 150) {
      const { node, inheritedTitle } = stack.pop();
      visited++;
      if (!node || typeof node !== "object") continue;
      if (Array.isArray(node)) {
        for (let i = node.length - 1; i >= 0; i--) {
          const item = node[i];
          if (typeof item === "string" && DIRECT_MEDIA_RE.test(item)) {
            found.push({ url: item, title: inheritedTitle, source: "sniff" });
          } else if (item && typeof item === "object") {
            stack.push({ node: item, inheritedTitle });
          }
        }
        continue;
      }
      const localTitle = pickObjectTitle(node) || inheritedTitle;
      for (const [k, v] of Object.entries(node)) {
        if (typeof v === "string") {
          if (v.length >= 4 && v.length <= 2048) {
            const lk = k.toLowerCase();
            if (DIRECT_MEDIA_RE.test(v) || (JSON_MEDIA_KEYS.has(lk) && DIRECT_MEDIA_RE.test(v.replace(/\\\//g, "/")))) {
              found.push({
                url: v,
                title: localTitle,
                is_audio: lk.includes("audio") || lk === "mp3",
                source: "sniff",
              });
            }
          }
        } else if (v && typeof v === "object") {
          stack.push({ node: v, inheritedTitle: localTitle });
        }
      }
    }
    return found;
  }

  function dispatchExtractedApiMedia(rawFound, baseHref) {
    const normalized = buildNormalizedItems(rawFound, baseHref);
    if (!normalized.length) return;
    // Strip suspicious duplicated titles that got stamped onto 3+ unrelated URLs in flat JSON payloads
    const titleCounts = new Map();
    for (const it of normalized) {
      if (it.title) titleCounts.set(it.title, (titleCounts.get(it.title) || 0) + 1);
    }
    for (const it of normalized) {
      if (it.title && (titleCounts.get(it.title) || 0) >= 3) it.title = "";
    }
    // Single/dual track API response (e.g., player resolving current track) -> live Detected media.
    // Multi-track feed/catalog response (3+ distinct URLs) -> buffered silently until user clicks Playlist!
    const isCatalogFeed = normalized.length >= 3;
    emitItems(normalized, baseHref, isCatalogFeed);
  }

  function scanTextForMedia(text, baseHref = null) {
    if (typeof text !== "string" || text.length < 8) return;
    const clipped = text.length > MAX_TEXT_SCAN ? text.slice(0, MAX_TEXT_SCAN) : text;
    const trimmed = clipped.trimStart();
    if (
      trimmed.startsWith("#EXTM3U") ||
      trimmed.startsWith("<MPD") ||
      /^<!doctype\s+html|^<html\b/i.test(trimmed)
    ) {
      return;
    }
    const combined = [];
    if ((trimmed.startsWith("{") || trimmed.startsWith("[")) && clipped.length <= MAX_TEXT_SCAN) {
      try {
        const parsed = JSON.parse(clipped);
        combined.push(...collectJsonMedia(parsed));
      } catch (_) {}
    }

    const normalized = clipped
      .replace(/\\\//g, "/")
      .replace(/\\u002f/gi, "/")
      .replace(/\\u0026/gi, "&")
      .replace(/&amp;/g, "&");
    MEDIA_URL_RE.lastIndex = 0;
    let match;
    while ((match = MEDIA_URL_RE.exec(normalized)) !== null) {
      combined.push({ url: match[0], title: extractTitleNearMatch(normalized, match.index), source: "sniff" });
      if (combined.length >= 160) break;
    }
    if (combined.length) dispatchExtractedApiMedia(combined, baseHref);
  }

  async function readResponseTextBounded(res, maxBytes = MAX_TEXT_SCAN) {
    try {
      const len = parseInt(res.headers?.get?.("content-length") || "0", 10) || 0;
      if (len > maxBytes * 4) return "";
      if (res.body && typeof res.body.getReader === "function") {
        const reader = res.body.getReader();
        const decoder = new TextDecoder("utf-8", { fatal: false });
        let total = 0;
        let out = "";
        const abortTimer = setTimeout(() => {
          try {
            reader.cancel().catch(() => {});
          } catch (_) {}
        }, 4000);
        try {
          while (total < maxBytes) {
            const { done, value } = await reader.read();
            if (done) break;
            if (!value || !value.byteLength) continue;
            const remaining = maxBytes - total;
            const chunk = value.byteLength > remaining ? value.subarray(0, remaining) : value;
            out += decoder.decode(chunk, { stream: true });
            total += chunk.byteLength;
            if (total >= maxBytes) break;
          }
          out += decoder.decode();
        } finally {
          clearTimeout(abortTimer);
          try {
            reader.cancel().catch(() => {});
          } catch (_) {}
        }
        return out;
      }
      if (len > maxBytes) return "";
      const txt = await res.text();
      return txt.length > maxBytes ? txt.slice(0, maxBytes) : txt;
    } catch (_) {
      return "";
    }
  }

  const origStore = (window.__ytdlpBridgeOrigFns = window.__ytdlpBridgeOrigFns || {});
  if (!origStore.fetch && typeof window.fetch === "function") origStore.fetch = window.fetch;
  if (!origStore.xhrOpen && XMLHttpRequest?.prototype?.open) origStore.xhrOpen = XMLHttpRequest.prototype.open;
  if (!origStore.xhrSend && XMLHttpRequest?.prototype?.send) origStore.xhrSend = XMLHttpRequest.prototype.send;
  if (!origStore.mediaSrcDesc && typeof HTMLMediaElement !== "undefined") {
    origStore.mediaSrcDesc = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, "src");
  }
  if (!origStore.sourceSrcDesc && typeof HTMLSourceElement !== "undefined") {
    origStore.sourceSrcDesc = Object.getOwnPropertyDescriptor(HTMLSourceElement.prototype, "src");
  }
  if (!origStore.setAttribute && Element?.prototype?.setAttribute) {
    origStore.setAttribute = Element.prototype.setAttribute;
  }
  if (!origStore.Audio && typeof window.Audio === "function") {
    origStore.Audio = window.Audio;
  }

  if (typeof origStore.fetch === "function") {
    const origFetch = origStore.fetch;
    window.fetch = function wrappedFetch(input, init) {
      let reqUrl = "";
      try {
        reqUrl = typeof input === "string" ? input : input instanceof URL ? input.href : input?.url || "";
        if (reqUrl) emitItems([reqUrl]);
      } catch (_) {}
      const p = origFetch.apply(this, arguments);
      try {
        Promise.resolve(p)
          .then((res) => {
            if (!res || !res.ok || typeof res.clone !== "function") return;
            const ct = String(res.headers?.get?.("content-type") || "").toLowerCase();
            const finalUrl = res.url || reqUrl || location.href;
            if (res.url) emitItems([res.url]);
            if (/(json|xml|text\/plain)/i.test(ct) && !/(mpegurl|dash\+xml|event-stream|ndjson|html)/i.test(ct)) {
              readResponseTextBounded(res.clone(), MAX_TEXT_SCAN)
                .then((txt) => {
                  if (txt) scanTextForMedia(txt, finalUrl);
                })
                .catch(() => {});
            }
          })
          .catch(() => {});
      } catch (_) {}
      return p;
    };
  }

  if (origStore.xhrOpen && origStore.xhrSend) {
    const origOpen = origStore.xhrOpen;
    const origSend = origStore.xhrSend;
    XMLHttpRequest.prototype.open = function wrappedOpen(method, url) {
      try {
        this.__ytdlpUrl = typeof url === "string" ? url : url instanceof URL ? url.href : "";
        if (this.__ytdlpUrl) emitItems([this.__ytdlpUrl]);
      } catch (_) {}
      return origOpen.apply(this, arguments);
    };
    XMLHttpRequest.prototype.send = function wrappedSend() {
      try {
        if (!this.__ytdlpBoundLoad) {
          this.__ytdlpBoundLoad = true;
          this.addEventListener("load", () => {
            try {
              if (this.status < 200 || this.status >= 300) return;
              const base = this.responseURL || this.__ytdlpUrl || location.href;
              if (this.responseURL) emitItems([this.responseURL]);
              const rt = this.responseType || "";
              if (rt === "" || rt === "text") {
                const ct = String(this.getResponseHeader?.("content-type") || "").toLowerCase();
                if (!/(json|xml|text\/plain)/i.test(ct) || /(mpegurl|dash\+xml|event-stream|ndjson|html)/i.test(ct)) return;
                const cl = parseInt(this.getResponseHeader?.("content-length") || "0", 10) || 0;
                if (cl > MAX_TEXT_SCAN * 2) return;
                if (typeof this.responseText === "string") scanTextForMedia(this.responseText, base);
              } else if (rt === "json" && this.response) {
                dispatchExtractedApiMedia(collectJsonMedia(this.response), base);
              }
            } catch (_) {}
          });
        }
      } catch (_) {}
      return origSend.apply(this, arguments);
    };
  }

  try {
    const mediaSrcDesc = origStore.mediaSrcDesc;
    if (mediaSrcDesc && typeof mediaSrcDesc.set === "function") {
      Object.defineProperty(HTMLMediaElement.prototype, "src", {
        configurable: true,
        enumerable: mediaSrcDesc.enumerable,
        get: mediaSrcDesc.get,
        set(val) {
          if (typeof val === "string") {
            const isAud = this instanceof HTMLAudioElement || String(this.tagName || "").toUpperCase() === "AUDIO";
            emitItems([{ url: val, is_audio: isAud, source: "tag" }]);
          }
          return mediaSrcDesc.set.call(this, val);
        },
      });
    }
    const sourceSrcDesc = origStore.sourceSrcDesc;
    if (sourceSrcDesc && typeof sourceSrcDesc.set === "function") {
      Object.defineProperty(HTMLSourceElement.prototype, "src", {
        configurable: true,
        enumerable: sourceSrcDesc.enumerable,
        get: sourceSrcDesc.get,
        set(val) {
          if (typeof val === "string") {
            const isAud = String(this.parentElement?.tagName || "").toUpperCase() === "AUDIO";
            emitItems([{ url: val, is_audio: isAud, source: "tag" }]);
          }
          return sourceSrcDesc.set.call(this, val);
        },
      });
    }
    const origSetAttr = origStore.setAttribute;
    if (origSetAttr) {
      Element.prototype.setAttribute = function wrappedSetAttribute(name, val) {
        try {
          if (typeof name === "string" && name.length >= 3 && name.length <= 12 && typeof val === "string") {
            const lowerName = name.toLowerCase();
            if (WATCHED_ATTR_SET.has(lowerName)) {
              const tag = String(this.tagName || "").toUpperCase();
              const isMediaTag = tag === "AUDIO" || tag === "VIDEO" || tag === "SOURCE";
              const isAud = tag === "AUDIO" || lowerName.includes("audio") || lowerName.includes("mp3");
              if (isMediaTag) {
                emitItems([{ url: val, is_audio: isAud, source: "tag" }]);
              } else {
                emitItems([{ url: val, is_audio: isAud, source: "sniff" }], null, true);
              }
            }
          }
        } catch (_) {}
        return origSetAttr.apply(this, arguments);
      };
    }
    const OrigAudio = origStore.Audio;
    if (typeof OrigAudio === "function") {
      const WrappedAudio = new Proxy(OrigAudio, {
        construct(target, args, newTarget) {
          try {
            if (typeof args?.[0] === "string" && args[0]) {
              emitItems([{ url: args[0], is_audio: true, source: "tag" }]);
            }
          } catch (_) {}
          return Reflect.construct(target, args, newTarget);
        },
        apply(target, thisArg, args) {
          try {
            if (typeof args?.[0] === "string" && args[0]) {
              emitItems([{ url: args[0], is_audio: true, source: "tag" }]);
            }
          } catch (_) {}
          return Reflect.apply(target, thisArg, args);
        },
      });
      window.Audio = WrappedAudio;
    }
  } catch (_) {}

  function sweepPerformanceResources() {
    try {
      const entries = performance.getEntriesByType?.("resource") || [];
      const recent = routeStartPerfTime > 0 ? entries.filter((e) => Number(e.startTime || 0) >= routeStartPerfTime) : entries;
      if (recent.length) emitItems(recent.map((e) => e.name));
    } catch (_) {}
  }

  function replayBuffered() {
    checkRouteChange();
    sweepPerformanceResources();
    if (bufferedItems.size > 0) {
      postChunk(MSG_TYPE, Array.from(bufferedItems.values()));
    }
  }

  function replayPlaylistBuffer() {
    checkRouteChange();
    const combined = [...bufferedItems.values(), ...bufferedPlaylistItems.values()];
    if (combined.length > 0) {
      postChunk(PLAYLIST_MSG_TYPE, combined);
    }
  }

  const onControlMsg = (ev) => {
    if (ev.source !== window) return;
    const d = ev.data;
    if (!d || typeof d !== "object") return;
    if (d.type === READY_MSG_TYPE) {
      replayBuffered();
    } else if (d.type === PLAYLIST_REQ_TYPE) {
      replayPlaylistBuffer();
    }
  };
  window.addEventListener("message", onControlMsg);

  const onDomLoaded = () => sweepPerformanceResources();
  const onWinLoad = () => setTimeout(sweepPerformanceResources, 400);
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", onDomLoaded, { once: true });
  } else {
    sweepPerformanceResources();
  }
  window.addEventListener("load", onWinLoad, { once: true });

  window.__ytdlpBridgeMediaSniffVersion = SNIFF_VERSION;
  window.__ytdlpBridgeMediaSniffCleanup = () => {
    window.removeEventListener("message", onControlMsg);
    document.removeEventListener("DOMContentLoaded", onDomLoaded);
    window.removeEventListener("load", onWinLoad);
  };
})();
