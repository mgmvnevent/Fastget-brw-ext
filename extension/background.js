const HOST_NAME = "com.antigravity.ytdlp";
const DIRECT_FILE_RE = /\.(zip|rar|7z|exe|msi|iso|img|tar|gz|mp4|m4v|mkv|webm|mp3|m4a|flac|ogg|opus|wav|pdf|apk)(?:[?#]|$)/i;
const MEDIA_EXT_RE = /\.(m3u8|mpd|mp4|m4v|webm|mkv|mov|flv|mp3|m4a|aac|flac|ogg|opus|wav)(?:[?#]|$)/i;
const STREAM_EXT_RE = /\.(m3u8|mpd)(?:[?#]|$)/i;
const SEGMENT_URL_RE = /\.(ts|m4s|cmfv|cmfa)(?:[?#]|$)/i;
const SEGMENT_MIME_RE = /^(?:video|audio)\/(?:mp2t|iso\.segment)$/i;
const STREAM_MIME_RE = /(application\/vnd\.apple\.mpegurl|application\/x-mpegurl|application\/dash\+xml)/i;
const MEDIA_MIME_RE = /^(video|audio)\//i;
const CONTENT_DISP_MEDIA_RE =
  /filename\*?=(?:UTF-8'')?["']?[^"';\r\n]+\.(m3u8|mpd|mp4|m4v|webm|mkv|mov|flv|mp3|m4a|aac|flac|ogg|opus|wav)["']?/i;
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

let nativePort = null;
let reqSeq = 0;
let managerWindowId = null;
let iconWasActive = false;
let iconSynced = false;
let needsFullJobSync = true;
const pendingRequests = new Map();
const detectedMediaByTab = new Map();
const playlistCandidatesByTab = new Map();
const probedPlaylistUrlsByTab = new Map();
const mediaPersistQueues = new Map();
const hydrationPromisesByTab = new Map();
const tabMediaEpochByTab = new Map();
const redirectSourceByReqId = new Map();
const tabSpeedsByTab = new Map();
const tabUrlById = new Map();
const fallbackUrlsByJobId = new Map();
const deletedJobRevs = new Map();

function rememberFallbackUrl(jobId, fbUrl) {
  if (typeof jobId !== "string" || !jobId || typeof fbUrl !== "string" || !/^https?:\/\//i.test(fbUrl)) return;
  if (fallbackUrlsByJobId.has(jobId)) {
    fallbackUrlsByJobId.delete(jobId);
  }
  fallbackUrlsByJobId.set(jobId, [fbUrl]);
  if (fallbackUrlsByJobId.size > 200) {
    const oldest = fallbackUrlsByJobId.keys().next().value;
    if (oldest) fallbackUrlsByJobId.delete(oldest);
  }
}

function recordDeletedJobTombstone(jobId, rev = 0) {
  if (typeof jobId !== "string" || !jobId) return;
  const prev = deletedJobRevs.get(jobId) || 0;
  const nextRev = Math.max(prev, Number(rev) || 0, 1);
  if (deletedJobRevs.has(jobId)) {
    deletedJobRevs.delete(jobId);
  }
  deletedJobRevs.set(jobId, nextRev);
  if (deletedJobRevs.size > 300) {
    const oldest = deletedJobRevs.keys().next().value;
    if (oldest) deletedJobRevs.delete(oldest);
  }
}

function bumpTabMediaEpoch(tid) {
  const next = (tabMediaEpochByTab.get(tid) || 0) + 1;
  tabMediaEpochByTab.set(tid, next);
  hydrationPromisesByTab.delete(tid);
  return next;
}

function stripUrlHash(raw) {
  if (typeof raw !== "string") return "";
  const idx = raw.indexOf("#");
  if (idx < 0) return raw;
  const frag = raw.slice(idx);
  return frag.startsWith("#/") || frag.startsWith("#!") ? raw : raw.slice(0, idx);
}

function samePageUrl(a, b) {
  if (!a || !b) return false;
  return stripUrlHash(a) === stripUrlHash(b);
}

function isPrivateIpv4Octets(a, b) {
  if (a === 0 || a === 10 || a === 127 || a >= 224) return true;
  if (a === 169 && b === 254) return true;
  if (a === 192 && b === 168) return true;
  if (a === 172 && b >= 16 && b <= 31) return true;
  if (a === 100 && b >= 64 && b <= 127) return true;
  if (a === 198 && (b === 18 || b === 19)) return true;
  return false;
}

function isPrivateOrLoopbackHost(rawHost) {
  let host = String(rawHost || "").trim().toLowerCase().replace(/^\[|\]$/g, "").replace(/\.+$/, "");
  if (!host) return true;
  if (
    host === "localhost" ||
    host.endsWith(".localhost") ||
    host.endsWith(".local") ||
    host.endsWith(".internal") ||
    host.endsWith(".home.arpa") ||
    host.endsWith(".lan")
  ) {
    return true;
  }
  if (!host.includes(".") && !host.includes(":")) return true;
  if (
    host === "::1" ||
    host === "::" ||
    /^fe[89ab][0-9a-f]:/.test(host) ||
    /^f[cd][0-9a-f]{2}:/.test(host) ||
    host.startsWith("ff") ||
    host.startsWith("100:") ||
    host.startsWith("64:ff9b:")
  ) {
    return true;
  }
  const v6to4 = host.match(/^2002:([0-9a-f]{1,4}):([0-9a-f]{1,4}):/);
  if (v6to4) {
    const hi = parseInt(v6to4[1], 16);
    if (isPrivateIpv4Octets((hi >> 8) & 0xff, hi & 0xff)) return true;
  }
  const embeddedV4 = host.match(/^::(?:ffff:(?:0:)?)?(?:([0-9a-f]{1,4}):([0-9a-f]{1,4})|(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}))$/);
  if (embeddedV4) {
    if (embeddedV4[3]) {
      host = embeddedV4[3];
    } else {
      const hi = parseInt(embeddedV4[1], 16);
      const lo = parseInt(embeddedV4[2], 16);
      host = `${(hi >> 8) & 0xff}.${hi & 0xff}.${(lo >> 8) & 0xff}.${lo & 0xff}`;
    }
  }
  const m = host.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/);
  if (m) {
    return isPrivateIpv4Octets(Number(m[1]), Number(m[2]));
  }
  return false;
}

function isSafeTargetForPage(targetUrl, pageUrl) {
  if (typeof targetUrl !== "string" || !/^https?:\/\//i.test(targetUrl)) return false;
  try {
    const target = new URL(targetUrl);
    if (target.protocol !== "http:" && target.protocol !== "https:") return false;
    if (!isPrivateOrLoopbackHost(target.hostname)) return true;
    if (!pageUrl || !/^https?:\/\//i.test(pageUrl)) return false;
    const page = new URL(pageUrl);
    return isPrivateOrLoopbackHost(page.hostname);
  } catch (_) {
    return false;
  }
}

function canonicalMediaKey(rawUrl) {
  try {
    const u = new URL(rawUrl);
    if (!MEDIA_EXT_RE.test(u.pathname)) return "";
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

function mergeStoredTabMediaIfNeeded(tid, effectiveUrl = "") {
  if (typeof tid !== "number" || tid < 0) return Promise.resolve();
  const existing = hydrationPromisesByTab.get(tid);
  if (existing) return existing;
  const startEpoch = tabMediaEpochByTab.get(tid) || 0;
  const run = (async () => {
    let addedOlderMedia = false;
    try {
      const stored = await chrome.storage?.session?.get?.("dm_" + tid);
      if ((tabMediaEpochByTab.get(tid) || 0) !== startEpoch) return;
      const rec = stored?.["dm_" + tid];
      if (rec && typeof rec === "object") {
        const storedPage = typeof rec.pageUrl === "string" ? rec.pageUrl : "";
        const refUrl = tabUrlById.get(tid) || effectiveUrl || "";
        const stalePage = Boolean(refUrl && storedPage && !samePageUrl(refUrl, storedPage));
        if (!stalePage) {
          if (!refUrl && storedPage) tabUrlById.set(tid, storedPage);
          const live = detectedMediaByTab.get(tid) || [];
          const storedItems = Array.isArray(rec.items) ? rec.items : [];
          if (storedItems.length) {
            const prevLen = live.length;
            const merged = [];
            const seen = new Set();
            const seenCanon = new Set();
            for (const item of [...live, ...storedItems]) {
              if (!item?.url || seen.has(item.url)) continue;
              const ck = item.canon_key || canonicalMediaKey(item.url);
              if (ck && seenCanon.has(ck)) continue;
              seen.add(item.url);
              if (ck) seenCanon.add(ck);
              merged.push(item);
              if (merged.length >= 200) break;
            }
            detectedMediaByTab.set(tid, merged);
            if (prevLen > 0 && merged.length > prevLen) addedOlderMedia = true;
          }
          if (Array.isArray(rec.probed) && rec.probed.length) {
            const set = probedPlaylistUrlsByTab.get(tid) || new Set();
            for (const u of rec.probed) {
              if (typeof u === "string" && /^https?:\/\//i.test(u)) set.add(u);
            }
            probedPlaylistUrlsByTab.set(tid, set);
          }
          if (Array.isArray(rec.playlistCandidates) && rec.playlistCandidates.length) {
            const curPl = playlistCandidatesByTab.get(tid) || [];
            const seenPl = new Set(curPl.map((x) => x.url));
            const nextPl = [...curPl];
            for (const item of rec.playlistCandidates) {
              if (!item?.url || seenPl.has(item.url)) continue;
              seenPl.add(item.url);
              nextPl.push(item);
              if (nextPl.length >= 200) break;
            }
            playlistCandidatesByTab.set(tid, nextPl);
          }
        }
      }
    } catch (_) {}
    if (addedOlderMedia && (tabMediaEpochByTab.get(tid) || 0) === startEpoch) {
      const mergedList = detectedMediaByTab.get(tid) || [];
      chrome.tabs.sendMessage(tid, { type: "detected_media_updated", items: mergedList }).catch(() => {});
      chrome.runtime.sendMessage({ type: "detected_media_updated", tabId: tid, items: mergedList }).catch(() => {});
    }
  })();
  hydrationPromisesByTab.set(tid, run);
  return run;
}

function persistTabMedia(tid) {
  if (typeof tid !== "number" || tid < 0) return Promise.resolve();
  const prev = mediaPersistQueues.get(tid) || Promise.resolve();
  const next = prev.then(async () => {
    try {
      const storageSession = chrome.storage?.session;
      if (!storageSession) return;
      if (!hydrationPromisesByTab.has(tid)) {
        await mergeStoredTabMediaIfNeeded(tid, tabUrlById.get(tid) || "");
      }
      const items = (detectedMediaByTab.get(tid) || []).slice(0, 200);
      const playlistCandidates = (playlistCandidatesByTab.get(tid) || []).slice(0, 200);
      const probed = Array.from(probedPlaylistUrlsByTab.get(tid) || []).slice(0, 200);
      const pageUrl = tabUrlById.get(tid) || "";
      if (!items.length && !playlistCandidates.length && !probed.length && !pageUrl) {
        await storageSession.remove("dm_" + tid);
      } else {
        await storageSession.set({ ["dm_" + tid]: { pageUrl, items, playlistCandidates, probed } });
      }
    } catch (_) {}
  });
  mediaPersistQueues.set(tid, next);
  return next;
}

function clearPersistedTabMedia(tid, removeTabEntries = false) {
  if (typeof tid !== "number" || tid < 0) return Promise.resolve();
  bumpTabMediaEpoch(tid);
  if (!removeTabEntries) {
    hydrationPromisesByTab.set(tid, Promise.resolve());
  }
  const prev = mediaPersistQueues.get(tid) || Promise.resolve();
  const next = prev
    .then(async () => {
      try {
        await chrome.storage?.session?.remove?.("dm_" + tid);
      } catch (_) {}
    })
    .finally(() => {
      if (removeTabEntries && mediaPersistQueues.get(tid) === next) {
        mediaPersistQueues.delete(tid);
        tabMediaEpochByTab.delete(tid);
      }
    });
  mediaPersistQueues.set(tid, next);
  return next;
}

async function hydrateTabMedia(tid, knownTabUrl = "") {
  if (typeof tid !== "number" || tid < 0) return [];
  let effectiveUrl = knownTabUrl || tabUrlById.get(tid) || "";
  if (!effectiveUrl && chrome.tabs?.get) {
    try {
      const tab = await chrome.tabs.get(tid);
      if (tab?.url) effectiveUrl = tab.url;
    } catch (_) {}
  }
  if (effectiveUrl) tabUrlById.set(tid, effectiveUrl);
  const pendingWrite = mediaPersistQueues.get(tid);
  if (pendingWrite) {
    try {
      await pendingWrite;
    } catch (_) {}
  }
  await mergeStoredTabMediaIfNeeded(tid, effectiveUrl);
  return detectedMediaByTab.get(tid) || [];
}

function sanitizePlaybackSpeed(raw) {
  if (raw === null || raw === undefined || raw === "") return undefined;
  const val = Number(raw);
  if (!Number.isFinite(val)) return undefined;
  const clamped = Math.round(Math.min(4.0, Math.max(0.25, val)) * 100) / 100;
  return Math.abs(clamped - 1.0) < 0.005 ? undefined : clamped;
}

function getTabSpeedState(tabId) {
  const frames = typeof tabId === "number" ? tabSpeedsByTab.get(tabId) : null;
  if (!frames || !frames.size) return { speed: 1.0, hasMedia: false };
  let chosen = null;
  for (const entry of frames.values()) {
    if (!chosen) {
      chosen = entry;
      continue;
    }
    if (entry.hasMedia && !chosen.hasMedia) {
      chosen = entry;
    } else if (entry.hasMedia === chosen.hasMedia && entry.ts >= chosen.ts) {
      chosen = entry;
    }
  }
  return chosen ? { speed: chosen.speed, hasMedia: Boolean(chosen.hasMedia) } : { speed: 1.0, hasMedia: false };
}

async function probeAndPruneTabSpeed(tabId) {
  if (typeof tabId !== "number") return { speed: 1.0, hasMedia: false };
  let frames = tabSpeedsByTab.get(tabId);
  const candidateIds = await getHydratedTabFrameIds(tabId);
  await Promise.all(
    candidateIds.map(async (fid) => {
      try {
        const resp = await chrome.tabs.sendMessage(tabId, { type: "get_frame_speed" }, { frameId: fid });
        if (resp?.ok) {
          if (!frames) {
            frames = new Map();
            tabSpeedsByTab.set(tabId, frames);
          }
          const safeSpd = Number.isFinite(Number(resp.speed))
            ? Math.round(Math.min(16, Math.max(0.25, Number(resp.speed))) * 100) / 100
            : 1.0;
          const prev = frames.get(fid);
          if (!prev || prev.speed !== safeSpd || prev.hasMedia !== Boolean(resp.hasMedia)) {
            frames.set(fid, { speed: safeSpd, hasMedia: Boolean(resp.hasMedia), ts: Date.now() });
          }
        }
      } catch (_) {
        frames?.delete(fid);
      }
    })
  );
  return getTabSpeedState(tabId);
}

const YT_URL_RE = /^https:\/\/(www\.|m\.|music\.)?youtube\.com\/|^https:\/\/youtu\.be\//i;
const YT_HOST_MATCH_RE = /^https?:\/\/([^/]+\.)?youtube\.com\//i;
const FMP4_SEG_URL_RE =
  /(?:^|\/)(?:seg(?:ment)?|chunk|frag(?:ment)?|part|init)[-_a-z0-9]*\.(?:mp4|m4s|m4a|m4v|aac|webm)(?:[?#]|$)|[?&](?:seg(?:ment)?|chunk|frag(?:ment)?|bytestart|byteend)=/i;
const HLS_VARIANT_M3U8_RE = /(?:^|\/)(?:chunklist|variant|media|rendition|audio|video|\d{3,4}p)[-_0-9a-z]*\.m3u8(?:[?#]|$)|\/(?:\d{3,4}p?|audio|video)\/index\.m3u8(?:[?#]|$)/i;
const HLS_MASTER_M3U8_RE = /(?:^|\/)(?:master|playlist|manifest|index)[-_0-9a-z]*\.m3u8(?:[?#]|$)/i;
const AUDIO_EXT_RE = /\.(mp3|m4a|aac|flac|ogg|opus|wav)(?:[?#]|$)/i;
const SUBFRAME_ALLOWED_ACTIONS = new Set([
  "register_dom_media",
  "register_playlist_candidates",
  "report_tab_speed",
  "report_tab_speed_unloaded",
  "merge_speed_prefs",
]);
const CONTENT_ALLOWED_ACTIONS = new Set([
  "get_state",
  "get_my_detected_media",
  "register_dom_media",
  "register_playlist_candidates",
  "clear_my_detected_media",
  "probe_formats",
  "probe_playlist",
  "start_download",
  "start_batch",
  "send_to_idm",
  "save_thumbnail",
  "pause_download",
  "resume_download",
  "retry_download",
  "cancel_download",
  "stop_live_download",
  "generate_ai_subtitles",
  "open_folder",
  "open_file",
  "copy_file_clipboard",
  "browse_folder",
  "open_manager",
  "report_tab_speed",
  "report_tab_speed_unloaded",
  "merge_speed_prefs",
  "get_my_tab_speed",
  "set_my_tab_speed",
  "run_my_media_action",
]);

function matchesDetectedEntry(entry, targetUrl) {
  if (!entry || !targetUrl) return false;
  if (entry.url === targetUrl) return true;
  return Array.isArray(entry.aliases) && entry.aliases.includes(targetUrl);
}

function isAllowedContentTargetUrl(targetUrl, senderTab) {
  if (typeof targetUrl !== "string" || !/^https?:\/\//i.test(targetUrl)) return false;
  const tabUrl = senderTab?.url || tabUrlById.get(senderTab?.id) || "";
  if (YT_URL_RE.test(tabUrl)) {
    return YT_URL_RE.test(targetUrl);
  }
  if (!tabUrl || !/^https?:\/\//i.test(tabUrl)) return false;
  if (!isSafeTargetForPage(targetUrl, tabUrl)) return false;
  if (samePageUrl(targetUrl, tabUrl)) return true;
  const tabId = senderTab?.id;
  if (typeof tabId === "number") {
    const detected = detectedMediaByTab.get(tabId) || [];
    if (detected.some((m) => matchesDetectedEntry(m, targetUrl))) return true;
    const plCands = playlistCandidatesByTab.get(tabId) || [];
    if (plCands.some((m) => matchesDetectedEntry(m, targetUrl))) return true;
    const probed = probedPlaylistUrlsByTab.get(tabId);
    if (probed && probed.has(targetUrl)) return true;
  }
  try {
    return new URL(targetUrl).origin === new URL(tabUrl).origin;
  } catch (_) {
    return false;
  }
}

function pickBestDetectedMedia(
  tabId,
  { preferAudio = false, directOnly = false, audioOnly = false, videoOnly = false, pageUrl = null } = {}
) {
  if (typeof tabId !== "number") return null;
  let items = detectedMediaByTab.get(tabId) || [];
  if (pageUrl) items = items.filter((m) => !m.pageUrl || samePageUrl(m.pageUrl, pageUrl));
  if (directOnly) items = items.filter((m) => !m.is_stream);
  if (audioOnly) items = items.filter((m) => Boolean(m.is_audio));
  if (videoOnly) items = items.filter((m) => !m.is_audio);
  if (!items.length) return null;
  const score = (m) => {
    let s = Number(m.size || 0);
    if (m.verified_network) s += 1e13;
    if (preferAudio && m.is_audio) s += 1e12;
    else if (!preferAudio && !m.is_audio) s += 1e12;
    if (!m.is_stream) s += 1e9;
    return s;
  };
  return items.slice().sort((a, b) => score(b) - score(a))[0] || null;
}

const DEFAULT_HOST_SETTINGS = {
  download_dir: "",
  recent_dirs: [],
  use_category_dirs: false,
  video_dir: "",
  audio_dir: "",
  conflict_policy: "rename",
  use_aria2c: true,
  aria2c_connections: 16,
  max_concurrent: 2,
  rate_limit: "",
  default_preset: "best_mp4",
  filename_template: "title_id",
  show_yt_button: true,
  show_media_button: true,
  quiet_yt_button: true,
  embed_subs: false,
  save_subs_file: false,
  embed_thumbnail: true,
  sponsorblock_mode: "off",
  use_browser_cookies: false,
  force_cfr: false,
  notify_on_complete: true,
  duplicate_guard: true,
  smart_folder_routing: false,
  folder_rules: [],
  loudnorm_lufs: false,
  trim_silence: false,
  auto_ai_subs: false,
  whisper_model: "small",
  whisper_lang: "auto",
};

let stateCache = {
  connected: false,
  tools: null,
  settings: { ...DEFAULT_HOST_SETTINGS },
  jobs: [],
  lastError: null,
};

const stateHydrationPromise = (async () => {
  try {
    const loc = await chrome.storage.local.get(["settings", "jobs", "ui.locale", "hostTools"]);
    if (!stateCache.connected && loc?.settings && typeof loc.settings === "object") {
      stateCache.settings = { ...stateCache.settings, ...loc.settings };
    }
    if (loc?.hostTools && typeof loc.hostTools === "object" && !stateCache.tools) {
      stateCache.tools = loc.hostTools;
    }
    if (Array.isArray(loc?.jobs) && loc.jobs.length && !stateCache.jobs.length) {
      stateCache.jobs = loc.jobs;
    }
    let nextLoc = loc?.["ui.locale"];
    try {
      const sRes = await chrome.storage.sync?.get?.(["ui.locale"]);
      if (sRes?.["ui.locale"] === "vi" || sRes?.["ui.locale"] === "en") {
        nextLoc = sRes["ui.locale"];
      }
    } catch (_) {}
    if ((nextLoc === "vi" || nextLoc === "en") && nextLoc !== bgLocale) {
      bgLocale = nextLoc;
      setupContextMenus();
    }
  } catch (_) {}
})();

function disconnectAllPending(reason) {
  for (const [id, entry] of pendingRequests.entries()) {
    clearTimeout(entry.timer);
    entry.reject(new Error(reason || tBg("errHostLost")));
    pendingRequests.delete(id);
  }
}

function updateToolbarIcon(activeJobs) {
  try {
    if (!activeJobs.length) {
      if (iconWasActive || !iconSynced) {
        iconWasActive = false;
        iconSynced = true;
        chrome.action.setIcon({
          path: {
            16: "icons/icon16.png",
            48: "icons/icon48.png",
            128: "icons/icon128.png",
          },
        }).catch(() => {});
      }
      return;
    }
    if (typeof OffscreenCanvas === "undefined") return;
    iconWasActive = true;
    iconSynced = true;
    const avg =
      activeJobs.reduce((acc, j) => acc + Math.max(0, Math.min(100, Number(j.progress || 0))), 0) /
      activeJobs.length;
    const canvas = new OffscreenCanvas(32, 32);
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    ctx.fillStyle = "#0f172a";
    ctx.beginPath();
    ctx.roundRect(1, 1, 30, 30, 7);
    ctx.fill();

    // Progress bar along bottom + arrow
    ctx.fillStyle = "#3b82f6";
    ctx.fillRect(13, 6, 6, 9);
    ctx.beginPath();
    ctx.moveTo(9, 14);
    ctx.lineTo(23, 14);
    ctx.lineTo(16, 22);
    ctx.closePath();
    ctx.fill();

    ctx.fillStyle = "#1e293b";
    ctx.fillRect(4, 24, 24, 4);
    ctx.fillStyle = "#38bdf8";
    ctx.fillRect(4, 24, Math.max(2, Math.round((24 * avg) / 100)), 4);

    const imageData = ctx.getImageData(0, 0, 32, 32);
    chrome.action.setIcon({ imageData: { 32: imageData } }).catch(() => {});
  } catch (_) {}
}

function updateBadge() {
  const activeJobs = (stateCache.jobs || []).filter(
    (j) => j.status === "running" || j.status === "queued"
  );
  const activeCount = activeJobs.length;
  chrome.action.setBadgeText({ text: activeCount > 0 ? String(activeCount) : "" });
  if (activeCount > 0) {
    chrome.action.setBadgeBackgroundColor({ color: "#2563eb" });
  }
  updateToolbarIcon(activeJobs);
}

const MULTI_PART_PUBLIC_SUFFIXES = new Set([
  "co.uk",
  "org.uk",
  "ac.uk",
  "gov.uk",
  "com.vn",
  "net.vn",
  "org.vn",
  "edu.vn",
  "gov.vn",
  "com.au",
  "net.au",
  "org.au",
  "co.jp",
  "or.jp",
  "ne.jp",
  "co.kr",
  "com.br",
  "com.cn",
  "com.tw",
  "com.hk",
  "com.sg",
  "co.nz",
  "co.in",
  "co.id",
  "co.th",
  "com.my",
  "com.ph",
  "com.mx",
  "com.tr",
  "com.ua",
  "github.io",
  "pages.dev",
  "vercel.app",
  "netlify.app",
  "web.app",
  "firebaseapp.com",
  "appspot.com",
  "cloudfront.net",
  "amazonaws.com",
]);

function getRegistrableSiteKey(hostname) {
  const clean = String(hostname || "").trim().toLowerCase().replace(/^\[|\]$/g, "").replace(/\.+$/, "");
  if (!clean) return "";
  if (clean.includes(":") || /^\d{1,3}(?:\.\d{1,3}){3}$/.test(clean)) return "";
  const parts = clean.split(".").filter(Boolean);
  if (parts.length < 2) return "";
  const last2 = parts.slice(-2).join(".");
  if (MULTI_PART_PUBLIC_SUFFIXES.has(last2)) {
    return parts.length >= 3 ? parts.slice(-3).join(".") : "";
  }
  return last2;
}

function isSameSiteOrOrigin(urlA, urlB) {
  if (!urlA || !urlB) return false;
  try {
    const a = new URL(urlA).hostname.toLowerCase().replace(/\.+$/, "");
    const b = new URL(urlB).hostname.toLowerCase().replace(/\.+$/, "");
    if (!a || !b) return false;
    if (a === b) return true;
    const keyA = getRegistrableSiteKey(a);
    const keyB = getRegistrableSiteKey(b);
    return Boolean(keyA && keyB && keyA === keyB);
  } catch (_) {
    return false;
  }
}

function isCookieExportAllowedForTab(targetUrl, tabId, pageUrl) {
  if (!targetUrl || !/^https?:\/\//i.test(targetUrl)) return false;
  if (!pageUrl || isSameSiteOrOrigin(targetUrl, pageUrl) || YT_URL_RE.test(targetUrl)) return true;
  if (typeof tabId !== "number") return true;
  const detected = detectedMediaByTab.get(tabId) || [];
  if (detected.some((m) => m.verified_network && matchesDetectedEntry(m, targetUrl))) return true;
  const probed = probedPlaylistUrlsByTab.get(tabId);
  if (probed && probed.has(targetUrl)) return true;
  return false;
}

async function exportCookiesForUrl(urlOrUrls, opts = {}) {
  await stateHydrationPromise;
  if (!stateCache.settings?.use_browser_cookies) return null;
  if (!chrome.cookies?.getAll) return null;
  const { storeId, topLevelUrl, tabId, fromContentScript } = opts || {};
  const rawList = Array.isArray(urlOrUrls) ? urlOrUrls : [urlOrUrls];
  const urls = Array.from(
    new Set(
      rawList.filter(
        (u) =>
          typeof u === "string" &&
          /^https?:\/\//i.test(u) &&
          (!fromContentScript || isCookieExportAllowedForTab(u, tabId, topLevelUrl))
      )
    )
  );
  if (!urls.length) return null;
  let partitionKey = null;
  if (topLevelUrl && /^https?:\/\//i.test(topLevelUrl)) {
    try {
      const topU = new URL(topLevelUrl);
      partitionKey = { topLevelSite: `${topU.protocol}//${topU.hostname}` };
    } catch (_) {}
  }
  try {
    const seen = new Set();
    const lines = ["# Netscape HTTP Cookie File"];
    const fallbackSessionExpiry = Math.floor(Date.now() / 1000) + 86400;
    for (const targetUrl of urls) {
      const baseQuery = storeId ? { url: targetUrl, storeId } : { url: targetUrl };
      let cookies = await chrome.cookies.getAll(baseQuery);
      if (partitionKey) {
        try {
          const partCookies = await chrome.cookies.getAll({ ...baseQuery, partitionKey });
          if (Array.isArray(partCookies) && partCookies.length) {
            cookies = [...(cookies || []), ...partCookies];
          }
        } catch (_) {}
      }
      for (const c of cookies || []) {
        const domain = c.domain || "";
        const includeSub = domain.startsWith(".") ? "TRUE" : "FALSE";
        const path = c.path || "/";
        const secure = c.secure ? "TRUE" : "FALSE";
        const expiry = c.expirationDate ? Math.floor(c.expirationDate) : fallbackSessionExpiry;
        const name = String(c.name || "").replace(/[\r\n\t]/g, "");
        const value = String(c.value || "").replace(/[\r\n\t]/g, "");
        if (!name) continue;
        const key = `${domain}\t${path}\t${name}`;
        if (seen.has(key)) continue;
        seen.add(key);
        lines.push(`${domain}\t${includeSub}\t${path}\t${secure}\t${expiry}\t${name}\t${value}`);
      }
    }
    return lines.length > 1 ? lines.join("\n") + "\n" : null;
  } catch (_) {
    return null;
  }
}

function isMoreSpecificReferer(candidate, existing) {
  if (!candidate) return false;
  if (!existing) return true;
  try {
    const c = new URL(candidate);
    const e = new URL(existing);
    if (c.origin === e.origin && (e.pathname === "/" || e.pathname === "") && c.pathname.length > 1) {
      return true;
    }
  } catch (_) {}
  return false;
}

function hasSiblingMasterHls(list, variantUrl) {
  if (!HLS_VARIANT_M3U8_RE.test(variantUrl) || HLS_MASTER_M3U8_RE.test(variantUrl)) return false;
  try {
    const v = new URL(variantUrl);
    const vParts = v.pathname.split("/").filter(Boolean);
    const parentPrefix = "/" + vParts.slice(0, Math.max(0, vParts.length - 2)).join("/");
    return list.some((entry) => {
      if (!entry?.is_stream || !entry.url || !/\.m3u8(?:[?#]|$)/i.test(entry.url)) return false;
      if (HLS_VARIANT_M3U8_RE.test(entry.url) && !HLS_MASTER_M3U8_RE.test(entry.url)) return false;
      try {
        const m = new URL(entry.url);
        return m.origin === v.origin && (parentPrefix === "/" || m.pathname.startsWith(parentPrefix));
      } catch (_) {
        return false;
      }
    });
  } catch (_) {
    return false;
  }
}

function recordDetectedMedia(tabId, item) {
  if (tabId < 0 || !item?.url) return false;
  if (!hydrationPromisesByTab.has(tabId)) {
    mergeStoredTabMediaIfNeeded(tabId, item.pageUrl || tabUrlById.get(tabId) || "");
  }
  const list = detectedMediaByTab.get(tabId) || [];
  if (item.is_stream && hasSiblingMasterHls(list, item.url)) return false;
  const itemCanon = canonicalMediaKey(item.url);
  const redirFrom = typeof item.redirect_from === "string" ? item.redirect_from : "";
  const existingIdx = list.findIndex((x) => {
    if (matchesDetectedEntry(x, item.url)) return true;
    if (redirFrom && matchesDetectedEntry(x, redirFrom)) return true;
    if (itemCanon && x.canon_key && x.canon_key === itemCanon) return true;
    return false;
  });

  let next = list;
  let changed = false;
  const now = Number(item.timestamp) || Date.now();
  if (existingIdx >= 0) {
    const cur = list[existingIdx];
    const incomingNetwork = Boolean(item.verified_network);
    const curNetwork = Boolean(cur.verified_network);
    const shouldSwapUrl =
      item.url !== cur.url &&
      (incomingNetwork || (!curNetwork && now >= (cur.timestamp || 0)));
    const nextUrl = shouldSwapUrl ? item.url : cur.url;
    const aliasSet = new Set(Array.isArray(cur.aliases) ? cur.aliases : []);
    if (cur.url !== nextUrl) aliasSet.add(cur.url);
    if (item.url !== nextUrl) aliasSet.add(item.url);
    if (redirFrom && redirFrom !== nextUrl) aliasSet.add(redirFrom);
    aliasSet.delete(nextUrl);
    const nextAliases = Array.from(aliasSet).slice(-5);

    const nextSize = item.size && (!cur.size || item.size > cur.size) ? item.size : cur.size;
    const nextTitle = !cur.title && item.title ? item.title : cur.title;
    const nextFromDom = cur.from_dom && !item.from_dom ? false : Boolean(cur.from_dom);
    const nextVerified = Boolean(curNetwork || incomingNetwork);
    const nextPageUrl = cur.pageUrl || item.pageUrl || "";
    const nextReferer =
      incomingNetwork && item.referer && (!cur.referer || isMoreSpecificReferer(item.referer, cur.referer))
        ? item.referer
        : isMoreSpecificReferer(item.referer, cur.referer)
        ? item.referer
        : cur.referer || item.referer || "";
    const nextMime = cur.mime || item.mime || "";
    const nextExt = (cur.ext && cur.ext !== "MEDIA" && cur.ext !== "VIDEO" && cur.ext !== "AUDIO")
      ? cur.ext
      : item.ext || cur.ext || "MEDIA";
    const nextIsStream = Boolean(cur.is_stream || item.is_stream);
    const nextIsAudio = incomingNetwork ? Boolean(item.is_audio) : Boolean(cur.is_audio || item.is_audio);
    const nextFirstSeen = Math.min(Number(cur.first_seen || cur.timestamp || now), now);

    const sameAliases =
      nextAliases.length === (cur.aliases?.length || 0) &&
      nextAliases.every((a, i) => a === cur.aliases?.[i]);
    if (
      nextUrl !== cur.url ||
      !sameAliases ||
      nextSize !== cur.size ||
      nextTitle !== cur.title ||
      nextFromDom !== cur.from_dom ||
      nextVerified !== curNetwork ||
      nextPageUrl !== (cur.pageUrl || "") ||
      nextReferer !== (cur.referer || "") ||
      nextMime !== (cur.mime || "") ||
      nextExt !== cur.ext ||
      nextIsStream !== Boolean(cur.is_stream) ||
      nextIsAudio !== Boolean(cur.is_audio)
    ) {
      next = list.slice();
      next[existingIdx] = {
        ...cur,
        url: nextUrl,
        aliases: nextAliases,
        canon_key: cur.canon_key || itemCanon,
        pageUrl: nextPageUrl,
        referer: nextReferer,
        size: nextSize ?? null,
        title: nextTitle || "",
        from_dom: nextFromDom,
        verified_network: nextVerified,
        mime: nextMime,
        ext: nextExt,
        is_stream: nextIsStream,
        is_audio: nextIsAudio,
        first_seen: nextFirstSeen,
        timestamp: Math.max(Number(cur.timestamp || 0), now),
      };
      changed = true;
    } else {
      return false;
    }
  } else {
    const newEntry = {
      ...item,
      canon_key: itemCanon,
      aliases: redirFrom && redirFrom !== item.url ? [redirFrom] : [],
      verified_network: Boolean(item.verified_network),
      first_seen: now,
      timestamp: now,
    };
    delete newEntry.redirect_from;
    if (newEntry.from_dom) {
      next = [...list, newEntry].slice(0, 200);
    } else {
      next = [newEntry, ...list].slice(0, 200);
    }
    changed = true;
  }
  if (!changed) return false;
  detectedMediaByTab.set(tabId, next);
  persistTabMedia(tabId);
  chrome.tabs.sendMessage(tabId, { type: "detected_media_updated", items: next }).catch(() => {});
  chrome.runtime.sendMessage({ type: "detected_media_updated", tabId, items: next }).catch(() => {});
  return true;
}

if (chrome.webRequest?.onBeforeRedirect) {
  chrome.webRequest.onBeforeRedirect.addListener(
    (details) => {
      if (details.tabId < 0 || !details.requestId || !details.url) return;
      if (!redirectSourceByReqId.has(details.requestId)) {
        redirectSourceByReqId.set(details.requestId, details.url);
        if (redirectSourceByReqId.size > 400) {
          const firstKey = redirectSourceByReqId.keys().next().value;
          if (firstKey) redirectSourceByReqId.delete(firstKey);
        }
      }
    },
    { urls: ["<all_urls>"] }
  );
}

if (chrome.webRequest?.onErrorOccurred) {
  chrome.webRequest.onErrorOccurred.addListener(
    (details) => {
      if (details?.requestId) redirectSourceByReqId.delete(details.requestId);
    },
    { urls: ["<all_urls>"] }
  );
}

if (chrome.webRequest?.onHeadersReceived) {
  chrome.webRequest.onHeadersReceived.addListener(
    (details) => {
      if (details.statusCode >= 300 && details.statusCode < 400) return;
      const redirFrom = details.requestId ? redirectSourceByReqId.get(details.requestId) || "" : "";
      if (details.requestId) redirectSourceByReqId.delete(details.requestId);
      if (details.tabId < 0 || !details.url || !/^https?:\/\//i.test(details.url)) return;
      if (details.statusCode < 200 || details.statusCode >= 300) return;
      if (["stylesheet", "image", "font", "script"].includes(details.type)) return;
      const lowerUrl = details.url.toLowerCase();
      if (lowerUrl.includes("googlevideo.com/videoplayback")) return;
      if (SEGMENT_URL_RE.test(lowerUrl) || FMP4_SEG_URL_RE.test(lowerUrl)) return;

      let contentType = "";
      let contentLen = 0;
      let rangeTotal = 0;
      let contentDisposition = "";
      for (const h of details.responseHeaders || []) {
        const name = (h.name || "").toLowerCase();
        if (name === "content-type") contentType = (h.value || "").split(";")[0].trim().toLowerCase();
        else if (name === "content-length") contentLen = parseInt(h.value || "0", 10) || 0;
        else if (name === "content-disposition") contentDisposition = String(h.value || "");
        else if (name === "content-range") {
          const slashIdx = String(h.value || "").lastIndexOf("/");
          if (slashIdx >= 0) {
            const tot = parseInt(String(h.value).slice(slashIdx + 1).trim(), 10);
            if (tot > 0) rangeTotal = tot;
          }
        }
      }

      if (
        contentType === "text/html" ||
        contentType === "application/xhtml+xml" ||
        SEGMENT_MIME_RE.test(contentType)
      ) {
        return;
      }
      const dispMatch = contentDisposition ? contentDisposition.match(CONTENT_DISP_MEDIA_RE) : null;
      const isStream = STREAM_MIME_RE.test(contentType) || STREAM_EXT_RE.test(lowerUrl);
      const isMedia =
        MEDIA_MIME_RE.test(contentType) ||
        MEDIA_EXT_RE.test(lowerUrl) ||
        Boolean(dispMatch && (!contentType || contentType === "application/octet-stream"));
      if (!isStream && !isMedia) return;
      const effectiveSize = rangeTotal || (details.statusCode === 206 ? 0 : contentLen);
      if (!isStream && effectiveSize > 0 && effectiveSize < 51200) return;

      let ext = "";
      const cleanPath = lowerUrl.split("?")[0].split("#")[0];
      const extMatch = cleanPath.match(/\.([a-z0-9]{2,5})$/i);
      if (extMatch) ext = extMatch[1].toUpperCase();
      else if (dispMatch?.[1]) ext = dispMatch[1].toUpperCase();
      else if (contentType.includes("mpegurl")) ext = "M3U8";
      else if (contentType.includes("dash")) ext = "MPD";
      else if (contentType.includes("/")) ext = contentType.split("/")[1].toUpperCase().slice(0, 6);

      const isAudio =
        contentType.startsWith("audio/") ||
        AUDIO_EXT_RE.test(lowerUrl) ||
        Boolean(dispMatch?.[1] && /^(mp3|m4a|aac|flac|ogg|opus|wav)$/i.test(dispMatch[1]));
      const pageUrl = tabUrlById.get(details.tabId) || "";
      const safeInitiator = typeof details.initiator === "string" && /^https?:\/\//i.test(details.initiator) ? details.initiator : "";
      let resolvedReferer = pageUrl || safeInitiator || "";
      if (safeInitiator && pageUrl) {
        try {
          if (safeInitiator !== new URL(pageUrl).origin) {
            resolvedReferer = safeInitiator;
          }
        } catch (_) {}
      }
      const mediaItem = {
        url: details.url,
        redirect_from: redirFrom,
        pageUrl,
        referer: resolvedReferer,
        mime: contentType,
        ext: ext || "MEDIA",
        size: effectiveSize > 0 ? effectiveSize : null,
        is_stream: isStream,
        is_audio: isAudio,
        title: "",
        from_dom: false,
        verified_network: true,
        timestamp: Date.now(),
      };
      recordDetectedMedia(details.tabId, mediaItem);
      if (!pageUrl && chrome.tabs?.get) {
        const capturedTabId = details.tabId;
        const capturedEpoch = tabMediaEpochByTab.get(capturedTabId) || 0;
        const capturedInit = safeInitiator;
        const capturedItem = { ...mediaItem };
        chrome.tabs.get(capturedTabId).then((tab) => {
          if ((tabMediaEpochByTab.get(capturedTabId) || 0) !== capturedEpoch) return;
          if (!tab?.url || !/^https?:\/\//i.test(tab.url)) return;
          tabUrlById.set(capturedTabId, tab.url);
          let nextRef = tab.url;
          if (capturedInit) {
            try {
              if (capturedInit !== new URL(tab.url).origin) nextRef = capturedInit;
            } catch (_) {}
          }
          recordDetectedMedia(capturedTabId, {
            ...capturedItem,
            pageUrl: tab.url,
            referer: nextRef,
          });
        }).catch(() => {});
      }
    },
    { urls: ["<all_urls>"] },
    ["responseHeaders"]
  );
}

const activeLoopFrameByTab = new Map();
const activeTransformFrameByTab = new Map();
const activeAudioBoostFrameByTab = new Map();

chrome.tabs.onRemoved.addListener((tabId) => {
  detectedMediaByTab.delete(tabId);
  playlistCandidatesByTab.delete(tabId);
  probedPlaylistUrlsByTab.delete(tabId);
  clearPersistedTabMedia(tabId, true);
  tabSpeedsByTab.delete(tabId);
  tabUrlById.delete(tabId);
  activeLoopFrameByTab.delete(tabId);
  activeTransformFrameByTab.delete(tabId);
  activeAudioBoostFrameByTab.delete(tabId);
  clearTabFrames(tabId, true);
});

chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
  let clearedMedia = false;
  if (changeInfo.url) {
    const prevUrl = tabUrlById.get(tabId) || "";
    const hashOnlyChange = Boolean(prevUrl && samePageUrl(prevUrl, changeInfo.url));
    tabUrlById.set(tabId, changeInfo.url);
    if (!hashOnlyChange) {
      detectedMediaByTab.delete(tabId);
      playlistCandidatesByTab.delete(tabId);
      probedPlaylistUrlsByTab.delete(tabId);
      clearPersistedTabMedia(tabId);
      clearedMedia = true;
    }
  }
  if (changeInfo.status === "loading") {
    if (!clearedMedia) {
      detectedMediaByTab.delete(tabId);
      playlistCandidatesByTab.delete(tabId);
      probedPlaylistUrlsByTab.delete(tabId);
      clearPersistedTabMedia(tabId);
      clearedMedia = true;
    }
    tabSpeedsByTab.delete(tabId);
    activeLoopFrameByTab.delete(tabId);
    activeTransformFrameByTab.delete(tabId);
    activeAudioBoostFrameByTab.delete(tabId);
    clearTabFrames(tabId);
    if (!changeInfo.url && tab?.url) tabUrlById.set(tabId, tab.url);
  } else if (!changeInfo.url && tab?.url) {
    tabUrlById.set(tabId, tab.url);
  }
  if (clearedMedia) {
    chrome.tabs.sendMessage(tabId, { type: "detected_media_updated", items: [] }).catch(() => {});
    chrome.runtime.sendMessage({ type: "detected_media_updated", tabId, items: [] }).catch(() => {});
  }
});

const framePersistQueues = new Map();
let speedPrefsWriteQueue = Promise.resolve();
let bgLocale = "en";
const BG_STRINGS = {
  en: {
    doneTitle: "Download Complete",
    doneBody: "Saved to download folder.",
    failTitle: "Download Failed",
    failBody: "Could not download media.",
    ctxBest: "Quick Download (yt-dlp + aria2c - Best MP4)",
    ctxMp3: "Download Audio (MP3)",
    ctxIdm: "Send Audio/Video to IDM",
    idmSentTitle: "Sent to IDM",
    ctxErrTitle: "Link Processing Error",
    dirSavedTitle: "Download Folder Saved",
    errHostLost: "Lost connection to Native Host.",
    errHostFail: "Native Host returned an error.",
    errHostDisconnected: "Native Host disconnected.",
    errHostTimeout: "Timed out waiting for Native Host response.",
    errActionForbidden: "Action not permitted from web page.",
    errInvalidPageUrl: "Invalid page URL for Playlist widget.",
    errInvalidTargetUrl: "Invalid target URL for current page widget.",
    errBatchUnauthorized: "No verified links to download ({count} unverified). Refresh Playlist and try again.",
    errBatchEmpty: "Link list is empty.",
    errInvalidTab: "Invalid tab.",
    errUnknownAction: "Unsupported action: {action}",
    hotkeyStartedTitle: "Quick Download Started",
    hotkeyDuplicateTitle: "Duplicate Download Detected",
    hotkeyDuplicateBody: "This link is already active or downloaded. Open Manager to force download.",
    hotkeyErrorTitle: "Quick Download Failed",
    hotkeyNoActiveTab: "No valid HTTP/HTTPS page in active tab.",
  },
  vi: {
    doneTitle: "Tải hoàn tất",
    doneBody: "Đã lưu vào thư mục tải.",
    failTitle: "Tải thất bại",
    failBody: "Không thể tải tệp phương tiện.",
    ctxBest: "Tải nhanh (yt-dlp + aria2c - Best MP4)",
    ctxMp3: "Tải âm thanh (MP3)",
    ctxIdm: "Gửi Audio/Video sang IDM",
    idmSentTitle: "Đã gửi sang IDM",
    ctxErrTitle: "Lỗi xử lý liên kết",
    dirSavedTitle: "Đã lưu thư mục tải",
    errHostLost: "Mất kết nối tới Native Host.",
    errHostFail: "Host trả về lỗi.",
    errHostDisconnected: "Native Host đã ngắt kết nối.",
    errHostTimeout: "Quá thời gian chờ phản hồi từ Native Host.",
    errActionForbidden: "Action không được phép từ trang web.",
    errInvalidPageUrl: "Liên kết trang không hợp lệ cho Playlist widget.",
    errInvalidTargetUrl: "Liên kết không hợp lệ cho widget trang hiện tại.",
    errBatchUnauthorized: "Không có liên kết hợp lệ để tải ({count} mục chưa được xác thực). Hãy làm mới Playlist rồi thử lại.",
    errBatchEmpty: "Danh sách liên kết trống.",
    errInvalidTab: "Tab không hợp lệ.",
    errUnknownAction: "Action không hỗ trợ: {action}",
    hotkeyStartedTitle: "Đã bắt đầu tải nhanh",
    hotkeyDuplicateTitle: "Phát hiện tải trùng lặp",
    hotkeyDuplicateBody: "Liên kết này đang tải hoặc đã tải trước đó. Mở Trình quản lý để tải lại.",
    hotkeyErrorTitle: "Tải nhanh thất bại",
    hotkeyNoActiveTab: "Không có trang HTTP/HTTPS hợp lệ ở tab đang mở.",
  },
};
function tBg(key, vars = null) {
  let raw = (BG_STRINGS[bgLocale] || BG_STRINGS.en)[key] || BG_STRINGS.en[key] || key;
  if (vars && typeof vars === "object") {
    raw = String(raw).replace(/\{(\w+)\}/g, (_, k) => (vars[k] !== undefined && vars[k] !== null ? String(vars[k]) : ""));
  }
  return raw;
}
try {
  const applyLocale = (loc) => {
    if ((loc === "vi" || loc === "en") && loc !== bgLocale) {
      bgLocale = loc;
      setupContextMenus();
    }
  };
  chrome.storage.sync?.get?.(["ui.locale"], (sRes) => {
    void chrome.runtime?.lastError;
    const syncLoc = sRes?.["ui.locale"];
    if (syncLoc === "vi" || syncLoc === "en") {
      applyLocale(syncLoc);
      return;
    }
    chrome.storage.local.get(["ui.locale"], (lRes) => {
      void chrome.runtime?.lastError;
      applyLocale(lRes?.["ui.locale"]);
    });
  });
  chrome.storage.onChanged.addListener((changes, area) => {
    if ((area === "sync" || area === "local") && changes["ui.locale"]) {
      applyLocale(changes["ui.locale"].newValue);
    }
    if (area === "local" && changes.settings?.newValue && typeof changes.settings.newValue === "object") {
      stateCache.settings = { ...stateCache.settings, ...changes.settings.newValue };
    }
  });
} catch (_) {}

function clearTabFrames(tid, removeQueue = false) {
  const prev = framePersistQueues.get(tid) || Promise.resolve();
  const next = prev
    .then(async () => {
      try {
        await chrome.storage?.session?.remove?.("tf_" + tid);
      } catch (_) {}
    })
    .finally(() => {
      if (removeQueue && framePersistQueues.get(tid) === next) {
        framePersistQueues.delete(tid);
      }
    });
  framePersistQueues.set(tid, next);
  return next;
}

function persistTabFrames(tid, frames, removeFid = null) {
  const prev = framePersistQueues.get(tid) || Promise.resolve();
  const next = prev.then(async () => {
    try {
      const storageSession = chrome.storage?.session;
      if (!storageSession) return;
      let existing = [];
      try {
        const stored = await storageSession.get("tf_" + tid);
        if (Array.isArray(stored?.["tf_" + tid])) {
          existing = stored["tf_" + tid].filter((x) => typeof x === "number" && x !== removeFid);
        }
      } catch (_) {}
      const live = Array.from(frames?.keys?.() || []).filter((x) => typeof x === "number" && x !== removeFid);
      const merged = Array.from(new Set([...live, ...existing])).slice(0, 32);
      await storageSession.set({ ["tf_" + tid]: merged });
    } catch (_) {}
  });
  framePersistQueues.set(tid, next);
  return next;
}

async function discoverLiveTabFrameIds(tid) {
  const hydrated = await getHydratedTabFrameIds(tid);
  if (typeof tid !== "number" || !chrome.scripting?.executeScript) return hydrated;
  try {
    const probes = await chrome.scripting.executeScript({
      target: { tabId: tid, allFrames: true },
      func: () => 1,
    });
    const fids = (probes || []).map((r) => r?.frameId).filter((x) => typeof x === "number");
    return Array.from(new Set([...fids, ...hydrated]));
  } catch (_) {
    return hydrated;
  }
}

async function getHydratedTabFrameIds(tid, subAction = "") {
  const frames = tabSpeedsByTab.get(tid);
  const liveIds = frames && frames.size
    ? Array.from(frames.entries())
        .sort((a, b) => (Number(Boolean(b[1]?.hasMedia)) - Number(Boolean(a[1]?.hasMedia))) || ((b[1]?.ts || 0) - (a[1]?.ts || 0)))
        .map(([fid]) => fid)
    : [];
  let savedIds = [];
  try {
    const stored = await chrome.storage?.session?.get?.("tf_" + tid);
    if (Array.isArray(stored?.["tf_" + tid])) {
      savedIds = stored["tf_" + tid].filter((x) => typeof x === "number");
    }
  } catch (_) {}
  const owner =
    subAction === "set_ab_loop" || subAction === "get_ab_loop" || subAction === "clear_ab_loop"
      ? activeLoopFrameByTab.get(tid)
      : subAction === "rotate_90" ||
          subAction === "toggle_flip" ||
          subAction === "get_transform" ||
          subAction === "reset_transform"
        ? activeTransformFrameByTab.get(tid)
        : subAction === "get_audio_boost" ||
            subAction === "set_audio_boost" ||
            subAction === "reset_audio_boost"
          ? activeAudioBoostFrameByTab.get(tid)
          : undefined;
  const activeFrames = [
    activeAudioBoostFrameByTab.get(tid),
    activeLoopFrameByTab.get(tid),
    activeTransformFrameByTab.get(tid),
  ].filter((x) => typeof x === "number");
  return Array.from(new Set([...(typeof owner === "number" ? [owner] : []), ...liveIds, ...activeFrames, ...savedIds, 0]));
}

async function runMediaToolOnTab(tabId, subAction, msg) {
  if (typeof tabId !== "number" || !subAction) {
    return { ok: false, reason: "invalid_request" };
  }
  const prevLoopFid = activeLoopFrameByTab.get(tabId);
  const prevTransformFid = activeTransformFrameByTab.get(tabId);
  const prevBoostFid = activeAudioBoostFrameByTab.get(tabId);
  const frames = tabSpeedsByTab.get(tabId);
  const candidateIds = await getHydratedTabFrameIds(tabId, subAction);
  const payload = {
    type: "media_tool_action",
    subAction,
    delta: msg.delta,
    start: msg.start,
    end: msg.end,
    gainPct: msg.gainPct ?? msg.gain_pct,
    voiceEq: msg.voiceEq ?? msg.voice_eq,
  };
  const priorityReasons = new Set([
    "drm_or_cors",
    "boost_cors",
    "pip_unsupported",
    "pip_failed",
    "no_video_frame",
    "bad_range",
  ]);
  let result = null;
  let fallbackFail = null;
  for (const fid of candidateIds) {
    try {
      const res = await chrome.tabs.sendMessage(tabId, payload, { frameId: fid });
      if (res?.ok) {
        if (subAction === "set_ab_loop") {
          activeLoopFrameByTab.set(tabId, fid);
          if (typeof prevLoopFid === "number" && prevLoopFid !== fid) {
            chrome.tabs
              .sendMessage(tabId, { type: "media_tool_action", subAction: "clear_ab_loop" }, { frameId: prevLoopFid })
              .catch(() => {});
          }
        } else if (subAction === "clear_ab_loop") {
          activeLoopFrameByTab.delete(tabId);
          if (!result) result = res;
          continue;
        } else if (subAction === "rotate_90" || subAction === "toggle_flip") {
          activeTransformFrameByTab.set(tabId, fid);
        } else if (subAction === "reset_transform") {
          activeTransformFrameByTab.delete(tabId);
          if (typeof prevTransformFid === "number" && prevTransformFid !== fid) {
            chrome.tabs
              .sendMessage(tabId, { type: "media_tool_action", subAction: "reset_transform" }, { frameId: prevTransformFid })
              .catch(() => {});
          }
        } else if (subAction === "set_audio_boost") {
          if (Number(res.gainPct) > 100 || Boolean(res.voiceEq)) {
            activeAudioBoostFrameByTab.set(tabId, fid);
          } else {
            activeAudioBoostFrameByTab.delete(tabId);
          }
          if (typeof prevBoostFid === "number" && prevBoostFid !== fid) {
            chrome.tabs
              .sendMessage(tabId, { type: "media_tool_action", subAction: "reset_audio_boost" }, { frameId: prevBoostFid })
              .catch(() => {});
          }
        } else if (subAction === "reset_audio_boost") {
          activeAudioBoostFrameByTab.delete(tabId);
          if (!result) result = res;
          continue;
        } else if (subAction === "get_audio_boost") {
          if (Number(res.gainPct) > 100 || Boolean(res.voiceEq)) {
            activeAudioBoostFrameByTab.set(tabId, fid);
          }
        }
        result = res;
        break;
      }
      if (res && (!fallbackFail || (priorityReasons.has(res.reason) && !priorityReasons.has(fallbackFail.reason)))) {
        fallbackFail = res;
      }
    } catch (_) {
      frames?.delete(fid);
      if (activeLoopFrameByTab.get(tabId) === fid) {
        activeLoopFrameByTab.delete(tabId);
      }
      if (activeAudioBoostFrameByTab.get(tabId) === fid) {
        activeAudioBoostFrameByTab.delete(tabId);
      }
    }
  }
  if (subAction === "clear_ab_loop") {
    activeLoopFrameByTab.delete(tabId);
  }
  if (!result && (subAction === "reset_audio_boost" || subAction === "set_audio_boost")) {
    activeAudioBoostFrameByTab.delete(tabId);
  }
  return result || fallbackFail || { ok: false, reason: "no_video" };
}

function pruneJobsForCache(list) {
  const active = [];
  const terminal = [];
  for (const j of list || []) {
    if (!j || !j.id) continue;
    if (j.status === "running" || j.status === "queued" || j.status === "paused") {
      active.push(j);
    } else {
      terminal.push(j);
    }
  }
  return [...active, ...terminal.slice(0, 120)];
}

function upsertJob(job) {
  if (!job || !job.id) return false;
  if (deletedJobRevs.has(job.id)) return false;
  const prev = (stateCache.jobs || []).find((j) => j.id === job.id);
  const nextRev = Number(job.rev || 0);
  const prevRev = Number(prev?.rev || 0);
  if (prev && nextRev > 0 && prevRev > 0 && nextRev < prevRev) {
    return false;
  }
  const next = [job, ...(stateCache.jobs || []).filter((j) => j.id !== job.id)];
  stateCache.jobs = pruneJobsForCache(next);
  chrome.storage.local.set({ jobs: stateCache.jobs });
  updateBadge();

  if (prev && prev.status !== job.status) {
    const allowNotify = stateCache.settings?.notify_on_complete !== false;
    if (allowNotify && job.status === "completed") {
      chrome.notifications.create(`done_${job.id}`, {
        type: "basic",
        iconUrl: "icons/icon128.png",
        title: tBg("doneTitle"),
        message: job.filename || job.title || tBg("doneBody"),
      });
    } else if (allowNotify && job.status === "failed") {
      chrome.notifications.create(`err_${job.id}`, {
        type: "basic",
        iconUrl: "icons/icon128.png",
        title: tBg("failTitle"),
        message: (job.error || job.status_text || tBg("failBody")).slice(0, 140),
      });
    }
  }
  return true;
}

function syncJobsList(jobs, changedJob = null, forceReplace = false) {
  const incoming = (Array.isArray(jobs) ? jobs : []).filter((j) => j && j.id && !deletedJobRevs.has(j.id));
  if (forceReplace) {
    stateCache.jobs = incoming;
  } else {
    const prevById = new Map((stateCache.jobs || []).map((j) => [j.id, j]));
    stateCache.jobs = incoming.map((j) => {
      const prev = prevById.get(j.id);
      if (prev && Number(j.rev || 0) > 0 && Number(prev.rev || 0) > Number(j.rev || 0)) {
        return prev;
      }
      return j;
    });
  }
  chrome.storage.local.set({ jobs: stateCache.jobs });
  updateBadge();
  const payload = { type: "jobs_updated", job: changedJob, jobs: stateCache.jobs };
  chrome.runtime.sendMessage(payload).catch(() => {});
  broadcastToTabs(payload);
}

async function openManagerWindow() {
  if (managerWindowId !== null) {
    try {
      const win = await chrome.windows.update(managerWindowId, { focused: true });
      if (win) return win;
    } catch (_) {
      managerWindowId = null;
    }
  }
  const win = await chrome.windows.create({
    url: chrome.runtime.getURL("manager.html?view=window"),
    type: "popup",
    width: 960,
    height: 680,
  });
  managerWindowId = win?.id ?? null;
  return win;
}

function syncSidePanelOptions() {
  try {
    Promise.resolve(
      chrome.sidePanel?.setOptions?.({
        path: "manager.html?view=sidepanel",
        enabled: true,
      })
    ).catch(() => {});
  } catch (_) {}
}

chrome.windows.onRemoved.addListener((winId) => {
  if (winId === managerWindowId) {
    managerWindowId = null;
  }
});

function broadcastToTabs(payload) {
  chrome.tabs.query({ url: ["http://*/*", "https://*/*"] }, (tabs) => {
    if (chrome.runtime.lastError) return;
    for (const tab of tabs || []) {
      if (tab.id && !tab.discarded) {
        chrome.tabs.sendMessage(tab.id, payload).catch(() => {});
      }
    }
  });
}

function ensurePort() {
  if (nativePort) return nativePort;
  const port = chrome.runtime.connectNative(HOST_NAME);
  nativePort = port;
  stateCache.connected = true;
  stateCache.lastError = null;

  port.onMessage.addListener((msg) => {
    if (!msg || typeof msg !== "object") return;
    if (msg.type === "job_update" && msg.job) {
      if (upsertJob(msg.job)) {
        const payload = { type: "jobs_updated", job: msg.job, jobs: stateCache.jobs };
        chrome.runtime.sendMessage(payload).catch(() => {});
        broadcastToTabs(payload);
      }
      return;
    }

    if (msg.type === "settings_updated" && msg.settings) {
      stateCache.settings = { ...DEFAULT_HOST_SETTINGS, ...msg.settings };
      chrome.storage.local.set({ settings: stateCache.settings });
      const payload = { type: "settings_updated", settings: stateCache.settings };
      chrome.runtime.sendMessage(payload).catch(() => {});
      broadcastToTabs(payload);
      return;
    }

    if (msg.requestId && pendingRequests.has(msg.requestId)) {
      const entry = pendingRequests.get(msg.requestId);
      clearTimeout(entry.timer);
      pendingRequests.delete(msg.requestId);
      if (msg.ok) {
        entry.resolve(msg);
      } else {
        entry.reject(new Error(msg.error || tBg("errHostFail")));
      }
    }
  });

  port.onDisconnect.addListener(() => {
    const err = chrome.runtime.lastError?.message || tBg("errHostDisconnected");
    nativePort = null;
    needsFullJobSync = true;
    stateCache.connected = false;
    stateCache.lastError = err;
    disconnectAllPending(err);
    chrome.action.setBadgeText({ text: "" });
    updateToolbarIcon([]);
    const payload = { type: "host_disconnected", error: err };
    chrome.runtime.sendMessage(payload).catch(() => {});
    broadcastToTabs(payload);
  });

  return port;
}

function callHost(action, params = {}, timeoutMs = 30000) {
  return new Promise((resolve, reject) => {
    let port;
    try {
      port = ensurePort();
    } catch (err) {
      stateCache.connected = false;
      stateCache.lastError = err.message;
      reject(err);
      return;
    }

    const requestId = `req_${++reqSeq}_${Date.now()}`;
    const timer = setTimeout(() => {
      pendingRequests.delete(requestId);
      reject(new Error(tBg("errHostTimeout")));
    }, timeoutMs);

    pendingRequests.set(requestId, { resolve, reject, timer });
    try {
      port.postMessage({ action, requestId, ...params });
    } catch (err) {
      clearTimeout(timer);
      pendingRequests.delete(requestId);
      nativePort = null;
      try {
        port.disconnect();
      } catch (_) {}
      disconnectAllPending(err?.message || tBg("errHostLost"));
      reject(err);
    }
  });
}

function supportsIdmBg() {
  if (stateCache.tools && typeof stateCache.tools.supports_idm === "boolean") {
    return stateCache.tools.supports_idm;
  }
  const ua = typeof navigator !== "undefined" ? `${navigator.platform || ""} ${navigator.userAgent || ""}` : "";
  return /win/i.test(ua) && !/darwin|mac/i.test(ua);
}

async function refreshHostInfo() {
  try {
    const prevIdm = supportsIdmBg();
    const res = await callHost("get_info", {}, 12000);
    stateCache.connected = true;
    stateCache.lastError = null;
    if (res.tools) {
      stateCache.tools = res.tools;
      chrome.storage.local.set({ hostTools: res.tools });
      if (supportsIdmBg() !== prevIdm) {
        setupContextMenus();
      }
    }
    if (res.settings) {
      stateCache.settings = { ...DEFAULT_HOST_SETTINGS, ...res.settings };
      chrome.storage.local.set({ settings: stateCache.settings });
      broadcastToTabs({ type: "settings_updated", settings: stateCache.settings });
    }
    if (Array.isArray(res.jobs)) {
      syncJobsList(res.jobs, null, needsFullJobSync);
      needsFullJobSync = false;
    }
    return { ok: true, ...stateCache };
  } catch (err) {
    stateCache.connected = false;
    stateCache.lastError = err.message;
    return { ok: false, error: err.message, ...stateCache };
  }
}

let contextMenuQueue = Promise.resolve();

function createContextMenuItem(props) {
  return new Promise((resolve) => {
    chrome.contextMenus.create(props, () => {
      void chrome.runtime?.lastError;
      resolve();
    });
  });
}

function setupContextMenus() {
  contextMenuQueue = contextMenuQueue
    .then(
      () =>
        new Promise((resolve) => {
          chrome.contextMenus.removeAll(async () => {
            void chrome.runtime?.lastError;
            await createContextMenuItem({
              id: "dl_best_mp4",
              title: tBg("ctxBest"),
              contexts: ["page", "link", "video"],
            });
            await createContextMenuItem({
              id: "dl_audio_mp3",
              title: tBg("ctxMp3"),
              contexts: ["page", "link", "video"],
            });
            if (supportsIdmBg()) {
              await createContextMenuItem({
                id: "send_idm_av",
                title: tBg("ctxIdm"),
                contexts: ["page", "link", "video"],
              });
            }
            resolve();
          });
        })
    )
    .catch(() => {});
  return contextMenuQueue;
}

function reinjectContentTabs() {
  chrome.tabs.query({ url: ["http://*/*", "https://*/*"] }, (tabs) => {
    if (chrome.runtime.lastError) return;
    for (const tab of tabs || []) {
      if (!tab.id || !tab.url || tab.discarded) continue;
      tabUrlById.set(tab.id, tab.url);
      const isYt = YT_HOST_MATCH_RE.test(tab.url);
      if (!isYt) {
        chrome.scripting
          .executeScript({ target: { tabId: tab.id, allFrames: true }, files: ["media_sniff.js"], world: "MAIN" })
          .catch(() => {});
        chrome.scripting
          .executeScript({ target: { tabId: tab.id, allFrames: true }, files: ["media_collector.js"] })
          .catch(() => {});
      }
      const targetFile = isYt ? "content.js" : "universal.js";
      chrome.scripting
        .executeScript({ target: { tabId: tab.id }, files: ["ui_prefs.js", targetFile] })
        .catch(() => {});
      chrome.scripting
        .executeScript({ target: { tabId: tab.id, allFrames: true }, files: ["ui_prefs.js", "speed.js"] })
        .catch(() => {});
    }
  });
}

async function migrateIntegratedSpeedBadge() {
  try {
    const loc = await chrome.storage.local.get(["speedBadgeMigratedV2"]);
    if (loc?.speedBadgeMigratedV2) return;
    const syncData = await chrome.storage.sync.get(["speed.prefs"]);
    const cur = syncData?.["speed.prefs"];
    await chrome.storage.sync.set({
      "speed.prefs": { ...(cur && typeof cur === "object" ? cur : {}), showBadge: false },
    });
    await chrome.storage.local.set({ speedBadgeMigratedV2: true });
  } catch (_) {}
}

chrome.runtime.onInstalled.addListener(() => {
  migrateIntegratedSpeedBadge();
  syncSidePanelOptions();
  setupContextMenus();
  refreshHostInfo();
  reinjectContentTabs();
});

chrome.runtime.onStartup.addListener(() => {
  migrateIntegratedSpeedBadge();
  syncSidePanelOptions();
  setupContextMenus();
  refreshHostInfo();
  reinjectContentTabs();
});

function applyHostJobUpdates(res) {
  let updated = false;
  if (Array.isArray(res?.jobs)) {
    for (const j of res.jobs) {
      if (upsertJob(j)) updated = true;
    }
  }
  if (res?.job && upsertJob(res.job)) {
    updated = true;
  }
  if (updated) {
    const payload = { type: "jobs_updated", job: res.job || res.jobs?.[0] || null, jobs: stateCache.jobs };
    chrome.runtime.sendMessage(payload).catch(() => {});
    broadcastToTabs(payload);
  }
  return updated;
}

function showBgNotification(prefix, title, message) {
  try {
    chrome.notifications?.create?.(
      `${prefix}_${Date.now()}`,
      {
        type: "basic",
        iconUrl: "icons/icon128.png",
        title: String(title || "").slice(0, 80),
        message: String(message || "").slice(0, 180),
      },
      () => {
        void chrome.runtime?.lastError;
      }
    );
  } catch (_) {}
}

async function runQuickHotkeyDownload(forcedPreset = null, initialTab = null) {
  await stateHydrationPromise;
  let tab = initialTab && typeof initialTab === "object" ? initialTab : null;
  if (!tab?.url && chrome.tabs?.query) {
    try {
      const tabs = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
      if (Array.isArray(tabs) && tabs[0]) {
        tab = tabs[0];
      }
    } catch (_) {}
  }

  const targetUrl = typeof tab?.url === "string" ? tab.url.trim() : "";
  if (!targetUrl || !/^https?:\/\//i.test(targetUrl)) {
    showBgNotification("hotkey_notab", tBg("hotkeyErrorTitle"), tBg("hotkeyNoActiveTab"));
    return;
  }

  const tabId = typeof tab?.id === "number" ? tab.id : undefined;
  if (typeof tabId === "number") {
    await hydrateTabMedia(tabId, targetUrl);
  }

  const rawTitle = typeof tab?.title === "string" ? tab.title : "";
  const title = rawTitle.replace(/\s*-\s*YouTube\s*$/i, "").trim();
  const preset = forcedPreset || stateCache.settings?.default_preset || "best_mp4";
  const preferAudio = preset === "audio_mp3" || preset === "audio_m4a" || preset === "audio_wav";
  const detectedList = typeof tabId === "number" ? detectedMediaByTab.get(tabId) || [] : [];
  const matchedDetected = detectedList.find((m) => matchesDetectedEntry(m, targetUrl)) || null;
  const fb =
    !matchedDetected && typeof tabId === "number" && !YT_URL_RE.test(targetUrl)
      ? pickBestDetectedMedia(tabId, { preferAudio, pageUrl: targetUrl })
      : null;
  const samePageMediaCount = detectedList.filter((m) => !m.pageUrl || samePageUrl(m.pageUrl, targetUrl)).length;
  const referer = matchedDetected?.referer || targetUrl;

  try {
    const cookies_txt = await exportCookiesForUrl([targetUrl, fb?.url, referer], {
      storeId: tab?.cookieStoreId,
      topLevelUrl: targetUrl,
      tabId,
    });
    const res = await callHost(
      "start_download",
      {
        url: targetUrl,
        page_url: targetUrl,
        title,
        preset,
        referer,
        use_title_filename: Boolean(matchedDetected),
        disambiguate_title: Boolean(matchedDetected && samePageMediaCount > 1),
        fallback_url: fb?.url,
        fallback_referer: fb?.referer,
        fallback_is_audio: Boolean(fb?.is_audio),
        force_duplicate: false,
        cookies_txt,
      },
      15000
    );
    if (res?.duplicate) {
      const dupLabel = res.existing_job?.filename || res.existing_job?.title || title || targetUrl;
      const bodyText = tBg("hotkeyDuplicateBody");
      showBgNotification("hotkey_dup", tBg("hotkeyDuplicateTitle"), dupLabel ? `${dupLabel}\n${bodyText}` : bodyText);
      return;
    }
    if (res?.job?.id && fb?.url) {
      rememberFallbackUrl(res.job.id, fb.url);
    }
    applyHostJobUpdates(res);
    const startedLabel = res?.job?.title || title || targetUrl;
    showBgNotification("hotkey_ok", tBg("hotkeyStartedTitle"), `${startedLabel} (${preset})`);
  } catch (err) {
    showBgNotification("hotkey_err", tBg("hotkeyErrorTitle"), err?.message || String(err || tBg("errHostFail")));
  }
}

chrome.commands?.onCommand?.addListener((command, tab) => {
  if (command === "toggle-side-panel") {
    if (chrome.sidePanel?.open && typeof tab?.windowId === "number") {
      try {
        Promise.resolve(chrome.sidePanel.open({ windowId: tab.windowId })).catch(() => {
          openManagerWindow().catch(() => {});
        });
      } catch (_) {
        openManagerWindow().catch(() => {});
      }
    } else {
      openManagerWindow().catch(() => {});
    }
    return;
  }
  if (command === "quick-download-video") {
    runQuickHotkeyDownload(null, tab);
  } else if (command === "quick-download-audio") {
    runQuickHotkeyDownload("audio_mp3", tab);
  }
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  const targetUrl = info.linkUrl || info.srcUrl || info.pageUrl || tab?.url;
  if (!targetUrl || !/^https?:\/\//i.test(targetUrl)) return;
  const title = tab?.title || "";
  const referer = info.pageUrl || tab?.url || "";

  try {
    const cookies_txt = await exportCookiesForUrl([targetUrl, referer], {
      storeId: tab?.cookieStoreId,
      topLevelUrl: tab?.url || referer,
    });
    if (info.menuItemId === "dl_best_mp4") {
      const res = await callHost("start_download", { url: targetUrl, title, preset: "best_mp4", referer, page_url: tab?.url || referer, cookies_txt }, 15000);
      if (res?.duplicate) {
        const dupLabel = res.existing_job?.filename || res.existing_job?.title || title || targetUrl;
        const bodyText = tBg("hotkeyDuplicateBody");
        showBgNotification("ctx_dup", tBg("hotkeyDuplicateTitle"), dupLabel ? `${dupLabel}\n${bodyText}` : bodyText);
      } else {
        applyHostJobUpdates(res);
      }
    } else if (info.menuItemId === "dl_audio_mp3") {
      const res = await callHost("start_download", { url: targetUrl, title, preset: "audio_mp3", referer, page_url: tab?.url || referer, cookies_txt }, 15000);
      if (res?.duplicate) {
        const dupLabel = res.existing_job?.filename || res.existing_job?.title || title || targetUrl;
        const bodyText = tBg("hotkeyDuplicateBody");
        showBgNotification("ctx_dup", tBg("hotkeyDuplicateTitle"), dupLabel ? `${dupLabel}\n${bodyText}` : bodyText);
      } else {
        applyHostJobUpdates(res);
      }
    } else if (info.menuItemId === "send_idm_av") {
      const isDirect = Boolean(info.linkUrl && DIRECT_FILE_RE.test(info.linkUrl));
      const res = await callHost(
        "send_to_idm",
        { url: targetUrl, title, mode: isDirect ? "direct" : "progressive", referer, cookies_txt },
        75000
      );
      const sizePart = res.size_text ? ` (${res.size_text})` : "";
      chrome.notifications.create(`idm_${Date.now()}`, {
        type: "basic",
        iconUrl: "icons/icon128.png",
        title: tBg("idmSentTitle"),
        message: res.warning
          ? `${res.filename}${sizePart}\n${res.warning}`
          : `${res.filename || targetUrl}${sizePart}`,
      });
    }
  } catch (err) {
    chrome.notifications.create(`ctx_err_${Date.now()}`, {
      type: "basic",
      iconUrl: "icons/icon128.png",
      title: tBg("ctxErrTitle"),
      message: err.message.slice(0, 140),
    });
  }
});

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || typeof msg !== "object") return false;
  if (sender.id !== chrome.runtime.id) return false;

  const extOrigin = `chrome-extension://${chrome.runtime.id}`;
  const isExtensionPage =
    !sender.tab ||
    sender.origin === extOrigin ||
    String(sender.url || "").startsWith(`${extOrigin}/`);
  const fromContentScript = !isExtensionPage;
  const senderFrameId = typeof sender.frameId === "number" ? sender.frameId : 0;
  if (fromContentScript) {
    if (!CONTENT_ALLOWED_ACTIONS.has(msg.action)) {
      sendResponse({ ok: false, error: tBg("errActionForbidden") });
      return false;
    }
    if (senderFrameId !== 0 && !SUBFRAME_ALLOWED_ACTIONS.has(msg.action)) {
      sendResponse({ ok: false, error: tBg("errActionForbidden") });
      return false;
    }
    if (msg.action === "start_batch" && (!sender.tab?.url || !/^https?:\/\//i.test(sender.tab.url))) {
      sendResponse({ ok: false, error: tBg("errInvalidPageUrl") });
      return false;
    }
  }

  function mergeFallbackEntries(primaryList, secondaryList, maxCount, preferChronological = false) {
    const byUrl = new Map();
    const order = [];
    const upsert = (raw, isNetworkList) => {
      const obj = typeof raw === "string" ? { url: raw } : raw && typeof raw === "object" ? { ...raw } : null;
      if (!obj?.url) return;
      const prev = byUrl.get(obj.url);
      if (prev) {
        if (!prev.title && obj.title) prev.title = obj.title;
        if (!prev.size && obj.size) prev.size = obj.size;
        if (!prev.mime && obj.mime) prev.mime = obj.mime;
        if (isNetworkList && obj.referer) prev.referer = obj.referer;
        else if (!prev.referer && obj.referer) prev.referer = obj.referer;
        if (obj.verified_network) prev.verified_network = true;
        if (!obj.from_dom) prev.from_dom = false;
        if (obj.is_stream) prev.is_stream = true;
        if (isNetworkList) prev.is_audio = Boolean(obj.is_audio);
        if (obj.first_seen && (!prev.first_seen || obj.first_seen < prev.first_seen)) {
          prev.first_seen = obj.first_seen;
        }
        return;
      }
      byUrl.set(obj.url, obj);
      order.push(obj);
    };
    for (const e of primaryList || []) upsert(e, true);
    for (const e of secondaryList || []) upsert(e, false);
    if (preferChronological && order.length > 1) {
      const hasDomOrder = order.some((x) => x.from_dom);
      if (!hasDomOrder) {
        order.sort((a, b) => Number(a.first_seen || a.timestamp || 0) - Number(b.first_seen || b.timestamp || 0));
      }
    }
    return order.slice(0, maxCount);
  }

  (async () => {
    try {
      const hydrateTabId = fromContentScript ? sender.tab?.id : msg.tab_id;
      const hydrateUrl = fromContentScript ? sender.tab?.url || "" : msg.referer || msg.url || "";
      if (
        typeof hydrateTabId === "number" &&
        [
          "probe_formats",
          "probe_playlist",
          "start_download",
          "start_batch",
          "send_to_idm",
          "save_thumbnail",
          "register_dom_media",
          "register_playlist_candidates",
          "get_my_detected_media",
          "get_detected_media",
        ].includes(msg.action)
      ) {
        await hydrateTabMedia(hydrateTabId, hydrateUrl);
      }

      if (
        fromContentScript &&
        ["probe_formats", "probe_playlist", "start_download", "send_to_idm"].includes(msg.action)
      ) {
        if (!isAllowedContentTargetUrl(msg.url, sender.tab)) {
          sendResponse({ ok: false, error: tBg("errInvalidTargetUrl") });
          return;
        }
      }

      const resolveCookieOpts = async (tabId, topLevelUrl) => {
        let storeId = fromContentScript ? sender.tab?.cookieStoreId : undefined;
        if (!storeId && typeof tabId === "number" && chrome.tabs?.get) {
          try {
            const tInfo = await chrome.tabs.get(tabId);
            storeId = tInfo?.cookieStoreId;
          } catch (_) {}
        }
        return { storeId, topLevelUrl, tabId, fromContentScript };
      };

      switch (msg.action) {
        case "get_state": {
          const info = await refreshHostInfo();
          sendResponse(info);
          break;
        }
        case "probe_formats": {
          const sourceTabId = fromContentScript ? sender.tab?.id : msg.tab_id;
          const pageReferer = (fromContentScript ? sender.tab?.url : msg.referer) || msg.url;
          if (typeof sourceTabId === "number" && !(detectedMediaByTab.get(sourceTabId) || []).length && !YT_URL_RE.test(msg.url)) {
            const fids = await discoverLiveTabFrameIds(sourceTabId);
            await Promise.race([
              Promise.allSettled(
                fids.map((fid) =>
                  chrome.tabs.sendMessage(sourceTabId, { type: "resync_frame_media" }, { frameId: fid }).catch(() => {})
                )
              ),
              new Promise((r) => setTimeout(r, 400)),
            ]);
          }
          const detectedList = typeof sourceTabId === "number" ? detectedMediaByTab.get(sourceTabId) || [] : [];
          const tabCandidates = !YT_URL_RE.test(msg.url)
            ? detectedList.filter((m) => !m.pageUrl || samePageUrl(m.pageUrl, msg.url) || samePageUrl(m.pageUrl, pageReferer))
            : [];
          const explicitFallbacks = Array.isArray(msg.fallback_urls)
            ? msg.fallback_urls.filter((f) => {
                const u = typeof f === "string" ? f : f?.url;
                return typeof u === "string" && /^https?:\/\//i.test(u) && (!fromContentScript || isAllowedContentTargetUrl(u, sender.tab));
              })
            : [];
          const mergedFallbacks = mergeFallbackEntries(tabCandidates, explicitFallbacks, 25, false);
          const fbUrlList = mergedFallbacks.slice(0, 15).map((e) => e.url).filter(Boolean);
          const ckOpts = await resolveCookieOpts(sourceTabId, pageReferer);
          const cookies_txt = await exportCookiesForUrl([msg.url, pageReferer, ...fbUrlList], ckOpts);
          const res = await callHost(
            "probe_formats",
            { url: msg.url, cookies_txt, fallback_urls: mergedFallbacks, referer: pageReferer },
            50000
          );
          sendResponse({ ok: true, data: res });
          break;
        }
        case "probe_playlist": {
          const sourceTabId = fromContentScript ? sender.tab?.id : msg.tab_id;
          const pageReferer = (fromContentScript ? sender.tab?.url : msg.referer) || msg.url;
          if (typeof sourceTabId === "number" && !YT_URL_RE.test(msg.url)) {
            const fids = await discoverLiveTabFrameIds(sourceTabId);
            const childFids = fids.filter((fid) => fid !== 0);
            const tasks = childFids.map((fid) =>
              chrome.tabs.sendMessage(sourceTabId, { type: "scan_frame_playlist" }, { frameId: fid }).catch(() => {})
            );
            if (!fromContentScript) {
              tasks.push(
                chrome.tabs.sendMessage(sourceTabId, { type: "scan_page_playlist" }, { frameId: 0 }).catch(() => {})
              );
            }
            if (tasks.length) {
              await Promise.race([Promise.allSettled(tasks), new Promise((r) => setTimeout(r, 500))]);
            }
          }
          const detectedList = typeof sourceTabId === "number" ? detectedMediaByTab.get(sourceTabId) || [] : [];
          const scannedPlList = typeof sourceTabId === "number" ? playlistCandidatesByTab.get(sourceTabId) || [] : [];
          const tabCandidates = !YT_URL_RE.test(msg.url)
            ? [...detectedList, ...scannedPlList].filter(
                (m) => !m.pageUrl || samePageUrl(m.pageUrl, msg.url) || samePageUrl(m.pageUrl, pageReferer)
              )
            : [];
          const explicitFallbacks = Array.isArray(msg.fallback_items)
            ? msg.fallback_items.filter((f) => {
                const u = typeof f === "string" ? f : f?.url;
                return typeof u === "string" && /^https?:\/\//i.test(u) && (!fromContentScript || isAllowedContentTargetUrl(u, sender.tab));
              })
            : [];
          const mergedItems = mergeFallbackEntries(tabCandidates, explicitFallbacks, 200, true);
          const cookieTargets = [msg.url, pageReferer, ...mergedItems.slice(0, 15).map((e) => e.url)];
          const ckOpts = await resolveCookieOpts(sourceTabId, pageReferer);
          const cookies_txt = await exportCookiesForUrl(cookieTargets, ckOpts);
          const res = await callHost(
            "probe_playlist",
            { url: msg.url, cookies_txt, fallback_items: mergedItems, referer: pageReferer },
            50000
          );
          if (typeof sourceTabId === "number" && Array.isArray(res?.entries) && res.entries.length) {
            const set = probedPlaylistUrlsByTab.get(sourceTabId) || new Set();
            for (const entry of res.entries.slice(0, 200)) {
              if (entry?.url && isSafeTargetForPage(entry.url, pageReferer)) {
                set.add(entry.url);
              }
            }
            probedPlaylistUrlsByTab.set(sourceTabId, set);
            persistTabMedia(sourceTabId);
          }
          sendResponse({ ok: true, data: res });
          break;
        }
        case "start_download": {
          const sourceTabId = fromContentScript ? sender.tab?.id : msg.tab_id;
          const detectedList = typeof sourceTabId === "number" ? detectedMediaByTab.get(sourceTabId) || [] : [];
          const matchedDetected = detectedList.find((m) => matchesDetectedEntry(m, msg.url)) || null;
          const tabPageUrl = (fromContentScript ? sender.tab?.url : msg.page_url) || "";
          const explicitRef = typeof msg.referer === "string" && /^https?:\/\//i.test(msg.referer) ? msg.referer : "";
          const safeReferer = fromContentScript
            ? matchedDetected?.referer ||
              (explicitRef && isSafeTargetForPage(explicitRef, tabPageUrl) ? explicitRef : "") ||
              tabPageUrl
            : (explicitRef && (!matchedDetected?.referer || !samePageUrl(explicitRef, tabPageUrl)) ? explicitRef : "") ||
              matchedDetected?.referer ||
              explicitRef ||
              undefined;
          const preferAudio =
            msg.preset === "audio_mp3" || msg.preset === "audio_m4a" || msg.preset === "audio_wav";
          const fb =
            !matchedDetected && typeof sourceTabId === "number" && !YT_URL_RE.test(msg.url)
              ? pickBestDetectedMedia(sourceTabId, { preferAudio, pageUrl: msg.url })
              : null;
          const pageForCount = matchedDetected?.pageUrl || tabPageUrl || msg.url;
          const samePageMediaCount = detectedList.filter((m) => !m.pageUrl || samePageUrl(m.pageUrl, pageForCount)).length;
          const ckOpts = await resolveCookieOpts(sourceTabId, tabPageUrl || safeReferer);
          const cookies_txt = await exportCookiesForUrl([msg.url, fb?.url, safeReferer], ckOpts);
          const cleanSections = Array.isArray(msg.sections)
            ? msg.sections
                .slice(0, 25)
                .map((s) => ({
                  start: typeof s?.start === "string" ? s.start.trim().slice(0, 24) : "",
                  end: typeof s?.end === "string" ? s.end.trim().slice(0, 24) : "",
                }))
                .filter((s) => s.start || s.end)
            : undefined;
          const res = await callHost(
            "start_download",
            {
              url: msg.url,
              page_url: tabPageUrl || safeReferer || undefined,
              title: msg.title,
              preset: msg.preset,
              format_id: msg.format_id,
              merge_audio: msg.merge_audio,
              section_start: msg.section_start,
              section_end: msg.section_end,
              sections: cleanSections && cleanSections.length ? cleanSections : undefined,
              merge_clips: msg.merge_clips !== undefined ? Boolean(msg.merge_clips) : true,
              split_chapters: msg.split_chapters,
              download_dir: fromContentScript ? undefined : msg.download_dir,
              playback_speed: sanitizePlaybackSpeed(msg.playback_speed),
              referer: safeReferer,
              use_title_filename: Boolean(msg.use_title_filename || matchedDetected),
              disambiguate_title: Boolean(matchedDetected && samePageMediaCount > 1),
              fallback_url: fb?.url,
              fallback_referer: fb?.referer,
              fallback_is_audio: Boolean(fb?.is_audio),
              force_duplicate: Boolean(msg.force_duplicate),
              live_from_start: msg.live_from_start !== undefined ? Boolean(msg.live_from_start) : undefined,
              cookies_txt,
            },
            15000
          );
          if (res?.duplicate) {
            sendResponse({
              ok: true,
              duplicate: true,
              duplicate_reason: res.duplicate_reason || "completed",
              existing_job: res.existing_job || null,
            });
            break;
          }
          if (res?.job?.id && fb?.url) {
            rememberFallbackUrl(res.job.id, fb.url);
          }
          applyHostJobUpdates(res);
          sendResponse({ ok: true, job: res.job, ...(Array.isArray(res.jobs) ? { jobs: res.jobs } : {}) });
          break;
        }
        case "start_batch": {
          const sourceTabId = fromContentScript ? sender.tab?.id : msg.tab_id;
          const detectedList = typeof sourceTabId === "number" ? detectedMediaByTab.get(sourceTabId) || [] : [];
          const pageReferer = (fromContentScript ? sender.tab?.url : msg.referer || msg.playlist_url) || undefined;
          const ckOpts = await resolveCookieOpts(sourceTabId, pageReferer);
          const rawItems = Array.isArray(msg.items) ? msg.items : [];
          const originCookieCache = new Map();
          const enrichedItems = [];
          let skippedUnauthorized = 0;
          for (const entry of rawItems) {
            const itemUrl = typeof entry === "string" ? entry : entry?.url || "";
            const itemTitle = typeof entry === "string" ? "" : entry?.title || "";
            if (fromContentScript && !isAllowedContentTargetUrl(itemUrl, sender.tab)) {
              skippedUnauthorized++;
              continue;
            }
            const matchedDetected = detectedList.find((m) => matchesDetectedEntry(m, itemUrl)) || null;
            const entryRef =
              typeof entry === "object" && entry?.referer && /^https?:\/\//i.test(entry.referer)
                ? entry.referer
                : null;
            const itemReferer =
              matchedDetected?.referer ||
              (entryRef && (!fromContentScript || isSafeTargetForPage(entryRef, pageReferer)) ? entryRef : null) ||
              pageReferer;
            const useTitleFn = Boolean(
              (typeof entry === "object" && entry?.use_title_filename) || (!YT_URL_RE.test(itemUrl) && itemTitle)
            );
            let itemCookies = null;
            if (/^https?:\/\//i.test(itemUrl)) {
              let cacheKey = itemUrl;
              try {
                const uOrigin = new URL(itemUrl).origin;
                const rOrigin = itemReferer && /^https?:\/\//i.test(itemReferer) ? new URL(itemReferer).origin : "";
                cacheKey = `${uOrigin}|${rOrigin}`;
              } catch (_) {}
              if (!originCookieCache.has(cacheKey)) {
                originCookieCache.set(cacheKey, await exportCookiesForUrl([itemUrl, itemReferer], ckOpts));
              }
              itemCookies = originCookieCache.get(cacheKey);
            }
            enrichedItems.push({
              url: itemUrl,
              title: itemTitle,
              referer: itemReferer,
              use_title_filename: useTitleFn,
              cookies_txt: itemCookies,
            });
          }
          if (!enrichedItems.length) {
            sendResponse({
              ok: false,
              error:
                skippedUnauthorized > 0
                  ? tBg("errBatchUnauthorized", { count: skippedUnauthorized })
                  : tBg("errBatchEmpty"),
            });
            break;
          }
          const res = await callHost(
            "start_batch",
            {
              items: enrichedItems,
              preset: msg.preset,
              download_dir: fromContentScript ? undefined : msg.download_dir,
              playback_speed: sanitizePlaybackSpeed(msg.playback_speed),
              merge_playlist: Boolean(msg.merge_playlist),
              number_playlist: msg.number_playlist !== undefined ? Boolean(msg.number_playlist) : !Boolean(msg.merge_playlist),
              delete_sources_after_merge: msg.delete_sources_after_merge !== false,
              merge_title: typeof msg.merge_title === "string" ? msg.merge_title : "",
              referer: pageReferer,
              page_url: pageReferer,
              playlist_url:
                typeof msg.playlist_url === "string" && /^https?:\/\//i.test(msg.playlist_url)
                  ? msg.playlist_url
                  : undefined,
            },
            20000
          );
          syncJobsList(res.jobs || []);
          const payload = { type: "jobs_updated", jobs: stateCache.jobs };
          chrome.runtime.sendMessage(payload).catch(() => {});
          broadcastToTabs(payload);
          sendResponse({
            ok: true,
            added: res.added,
            skipped: Number(res.skipped || 0) + skippedUnauthorized,
            skipped_unauthorized: skippedUnauthorized,
            merge_job_id: res.merge_job_id || null,
            jobs: stateCache.jobs,
          });
          break;
        }
        case "register_dom_media": {
          const tid = sender.tab?.id;
          const pageUrl = sender.tab?.url || tabUrlById.get(tid) || "";
          const frameUrl =
            typeof sender.url === "string" && /^https?:\/\//i.test(sender.url)
              ? sender.url
              : pageUrl;
          if (!fromContentScript || typeof tid !== "number" || !/^https?:\/\//i.test(pageUrl)) {
            sendResponse({ ok: false, accepted: 0, rejected: 0, items: [] });
            break;
          }
          tabUrlById.set(tid, pageUrl);
          const rawItems = Array.isArray(msg.items) ? msg.items : [];
          let accepted = 0;
          let rejected = 0;
          for (const raw of rawItems.slice(0, 150)) {
            const u = typeof raw?.url === "string" ? raw.url.trim() : "";
            if (!isSafeTargetForPage(u, pageUrl)) {
              rejected++;
              continue;
            }
            const lu = u.toLowerCase();
            if (YT_URL_RE.test(u) || lu.includes("googlevideo.com/videoplayback")) {
              rejected++;
              continue;
            }
            if (SEGMENT_URL_RE.test(lu) || FMP4_SEG_URL_RE.test(lu)) {
              rejected++;
              continue;
            }
            const isStream = STREAM_MIME_RE.test(raw.mime || "") || STREAM_EXT_RE.test(lu);
            const isMedia = MEDIA_EXT_RE.test(lu);
            let sameOriginTag = false;
            if (!isStream && !isMedia && raw.source === "tag") {
              try {
                sameOriginTag = new URL(u).origin === new URL(frameUrl).origin;
              } catch (_) {}
            }
            if (!isStream && !isMedia && !sameOriginTag) {
              rejected++;
              continue;
            }
            const cleanPath = lu.split("?")[0].split("#")[0];
            const extMatch = cleanPath.match(/\.([a-z0-9]{2,5})$/i);
            const isAudio = Boolean(raw.is_audio) || AUDIO_EXT_RE.test(lu);
            const ext = raw.ext || (extMatch ? extMatch[1].toUpperCase() : isStream ? "M3U8" : isAudio ? "AUDIO" : "VIDEO");
            accepted++;
            recordDetectedMedia(tid, {
              url: u,
              pageUrl,
              referer: frameUrl,
              mime: typeof raw.mime === "string" ? raw.mime : "",
              ext: String(ext).toUpperCase().slice(0, 6),
              size: null,
              is_stream: isStream,
              is_audio: isAudio,
              title: typeof raw.title === "string" ? raw.title.trim().slice(0, 160) : "",
              from_dom: true,
              verified_network: false,
              timestamp: Date.now(),
            });
          }
          sendResponse({ ok: true, accepted, rejected, items: detectedMediaByTab.get(tid) || [] });
          break;
        }
        case "register_playlist_candidates": {
          const tid = sender.tab?.id;
          const pageUrl = sender.tab?.url || tabUrlById.get(tid) || "";
          const frameUrl =
            typeof sender.url === "string" && /^https?:\/\//i.test(sender.url)
              ? sender.url
              : pageUrl;
          if (!fromContentScript || typeof tid !== "number" || !/^https?:\/\//i.test(pageUrl)) {
            sendResponse({ ok: false, accepted: 0, rejected: 0 });
            break;
          }
          tabUrlById.set(tid, pageUrl);
          const rawItems = Array.isArray(msg.items) ? msg.items : [];
          const existing = playlistCandidatesByTab.get(tid) || [];
          const byUrl = new Map(existing.map((x) => [x.url, x]));
          const byCanon = new Map();
          for (const x of existing) {
            if (x.canon_key) byCanon.set(x.canon_key, x);
          }
          let accepted = 0;
          let rejected = 0;
          const next = [...existing];
          for (const raw of rawItems.slice(0, 200)) {
            const u = typeof raw?.url === "string" ? raw.url.trim() : "";
            if (!isSafeTargetForPage(u, pageUrl)) {
              rejected++;
              continue;
            }
            const lu = u.toLowerCase();
            if (YT_URL_RE.test(u) || lu.includes("googlevideo.com/videoplayback")) {
              rejected++;
              continue;
            }
            if (SEGMENT_URL_RE.test(lu) || FMP4_SEG_URL_RE.test(lu)) {
              rejected++;
              continue;
            }
            const isStream = STREAM_MIME_RE.test(raw.mime || "") || STREAM_EXT_RE.test(lu);
            const isMedia = MEDIA_EXT_RE.test(lu);
            if (!isStream && !isMedia) {
              rejected++;
              continue;
            }
            const ck = canonicalMediaKey(u);
            const prev = byUrl.get(u) || (ck ? byCanon.get(ck) : null);
            const title = typeof raw.title === "string" ? raw.title.trim().slice(0, 160) : "";
            if (prev) {
              if (!prev.title && title) prev.title = title;
              accepted++;
              continue;
            }
            const cleanPath = lu.split("?")[0].split("#")[0];
            const extMatch = cleanPath.match(/\.([a-z0-9]{2,5})$/i);
            const isAudio = Boolean(raw.is_audio) || AUDIO_EXT_RE.test(lu);
            const ext = raw.ext || (extMatch ? extMatch[1].toUpperCase() : isStream ? "M3U8" : isAudio ? "AUDIO" : "VIDEO");
            const entry = {
              url: u,
              canon_key: ck,
              aliases: [],
              pageUrl,
              referer: frameUrl,
              mime: typeof raw.mime === "string" ? raw.mime : "",
              ext: String(ext).toUpperCase().slice(0, 6),
              size: null,
              is_stream: isStream,
              is_audio: isAudio,
              title,
              from_dom: true,
              verified_network: false,
              first_seen: Date.now(),
              timestamp: Date.now(),
            };
            byUrl.set(u, entry);
            if (ck) byCanon.set(ck, entry);
            next.push(entry);
            accepted++;
            if (next.length >= 200) break;
          }
          playlistCandidatesByTab.set(tid, next);
          persistTabMedia(tid);
          sendResponse({ ok: true, accepted, rejected, count: next.length });
          break;
        }
        case "get_my_detected_media": {
          const tid = sender.tab?.id;
          const items = typeof tid === "number" ? detectedMediaByTab.get(tid) || [] : [];
          sendResponse({ ok: true, items });
          break;
        }
        case "clear_my_detected_media": {
          const tid = sender.tab?.id;
          if (typeof tid === "number") {
            detectedMediaByTab.delete(tid);
            playlistCandidatesByTab.delete(tid);
            probedPlaylistUrlsByTab.delete(tid);
            clearPersistedTabMedia(tid);
            chrome.tabs.sendMessage(tid, { type: "detected_media_updated", items: [] }).catch(() => {});
            chrome.runtime.sendMessage({ type: "detected_media_updated", tabId: tid, items: [] }).catch(() => {});
          }
          sendResponse({ ok: true, items: [] });
          break;
        }
        case "get_detected_media": {
          const items = detectedMediaByTab.get(msg.tab_id) || [];
          sendResponse({ ok: true, items });
          break;
        }
        case "clear_detected_media": {
          if (typeof msg.tab_id === "number") {
            detectedMediaByTab.delete(msg.tab_id);
            playlistCandidatesByTab.delete(msg.tab_id);
            probedPlaylistUrlsByTab.delete(msg.tab_id);
            clearPersistedTabMedia(msg.tab_id);
            chrome.tabs.sendMessage(msg.tab_id, { type: "detected_media_updated", items: [] }).catch(() => {});
            chrome.runtime.sendMessage({ type: "detected_media_updated", tabId: msg.tab_id, items: [] }).catch(() => {});
          }
          sendResponse({ ok: true, items: [] });
          break;
        }
        case "report_tab_speed": {
          const tid = sender.tab?.id;
          const fid = typeof sender.frameId === "number" ? sender.frameId : 0;
          if (typeof tid === "number") {
            let frames = tabSpeedsByTab.get(tid);
            if (!frames) {
              frames = new Map();
              tabSpeedsByTab.set(tid, frames);
            }
            const rawSpd = Number(msg.speed);
            const safeSpd = Number.isFinite(rawSpd)
              ? Math.round(Math.min(16, Math.max(0.25, rawSpd)) * 100) / 100
              : 1.0;
            frames.set(fid, { speed: safeSpd, hasMedia: Boolean(msg.hasMedia), ts: Date.now() });
            persistTabFrames(tid, frames);
            if (fid > 0 && msg.hasMedia && Math.abs(safeSpd - 1.0) < 0.01) {
              const tabUrl = sender.tab?.url || tabUrlById.get(tid) || "";
              try {
                const topHost = tabUrl ? new URL(tabUrl).hostname.trim().toLowerCase() : "";
                if (topHost) {
                  chrome.storage.sync.get(["speed.prefs"], (spRes) => {
                    void chrome.runtime?.lastError;
                    const sp = spRes?.["speed.prefs"];
                    const spd = sp?.remember ? Number(sp?.domainSpeeds?.[topHost]) : NaN;
                    if (Number.isFinite(spd) && Math.abs(spd - 1.0) >= 0.01) {
                      chrome.tabs.sendMessage(tid, { type: "apply_page_speed", speed: spd }, { frameId: fid }).catch(() => {});
                    }
                  });
                }
              } catch (_) {}
            }
            const best = getTabSpeedState(tid);
            chrome.tabs.sendMessage(tid, { type: "tab_speed_updated", ...best }, { frameId: 0 }).catch(() => {});
            chrome.runtime.sendMessage({ type: "tab_speed_updated", tabId: tid, ...best }).catch(() => {});
          }
          sendResponse({ ok: true });
          break;
        }
        case "report_tab_speed_unloaded": {
          const tid = sender.tab?.id;
          const fid = typeof sender.frameId === "number" ? sender.frameId : 0;
          if (typeof tid === "number") {
            const frames = tabSpeedsByTab.get(tid);
            if (frames) {
              frames.delete(fid);
              const best = getTabSpeedState(tid);
              chrome.tabs.sendMessage(tid, { type: "tab_speed_updated", ...best }, { frameId: 0 }).catch(() => {});
              chrome.runtime.sendMessage({ type: "tab_speed_updated", tabId: tid, ...best }).catch(() => {});
            }
            if (activeLoopFrameByTab.get(tid) === fid) activeLoopFrameByTab.delete(tid);
            if (activeTransformFrameByTab.get(tid) === fid) activeTransformFrameByTab.delete(tid);
            if (activeAudioBoostFrameByTab.get(tid) === fid) activeAudioBoostFrameByTab.delete(tid);
            persistTabFrames(tid, frames, fid);
          }
          sendResponse({ ok: true });
          break;
        }
        case "merge_speed_prefs": {
          const run = speedPrefsWriteQueue.then(async () => {
            const stored = await chrome.storage.sync.get("speed.prefs");
            const base = stored?.["speed.prefs"] && typeof stored["speed.prefs"] === "object"
              ? { ...stored["speed.prefs"] }
              : {};
            const patch = msg.patch && typeof msg.patch === "object" ? msg.patch : {};
            const next = { ...base, ...patch };
            const domainUpdates = Array.isArray(msg.domainUpdates) ? msg.domainUpdates : [];
            if (domainUpdates.length || patch.domainSpeeds || base.domainSpeeds) {
              const merged = {};
              const src = patch.domainSpeeds && typeof patch.domainSpeeds === "object"
                ? patch.domainSpeeds
                : (base.domainSpeeds && typeof base.domainSpeeds === "object" ? base.domainSpeeds : {});
              for (const [k, v] of Object.entries(src)) {
                const hk = String(k || "").trim().toLowerCase();
                const sv = Number(v);
                if (hk && Number.isFinite(sv) && Math.abs(sv - 1) >= 0.005) merged[hk] = sv;
              }
              for (const pair of domainUpdates) {
                if (!Array.isArray(pair) || pair.length < 2) continue;
                const hk = String(pair[0] || "").trim().toLowerCase();
                const sv = pair[1] === null ? null : Number(pair[1]);
                if (!hk) continue;
                delete merged[hk];
                if (sv !== null && Number.isFinite(sv) && Math.abs(sv - 1) >= 0.005) merged[hk] = sv;
              }
              const entries = Object.entries(merged);
              next.domainSpeeds = Object.fromEntries(entries.length > 100 ? entries.slice(-100) : entries);
            }
            await chrome.storage.sync.set({ "speed.prefs": next });
            return next;
          });
          speedPrefsWriteQueue = run.catch(() => {});
          try {
            const saved = await run;
            sendResponse({ ok: true, prefs: saved });
          } catch (err) {
            sendResponse({ ok: false, error: err?.message || String(err) });
          }
          break;
        }
        case "get_my_tab_speed": {
          const tid = sender.tab?.id;
          const st = await probeAndPruneTabSpeed(tid);
          sendResponse({ ok: true, ...st });
          break;
        }
        case "get_tab_speed": {
          const st = await probeAndPruneTabSpeed(msg.tab_id);
          sendResponse({ ok: true, ...st });
          break;
        }
        case "set_my_tab_speed":
        case "set_tab_speed": {
          const tid = msg.action === "set_my_tab_speed" ? sender.tab?.id : msg.tab_id;
          const rawSpd = Number(msg.speed);
          const safeSpd = Number.isFinite(rawSpd)
            ? Math.round(Math.min(16, Math.max(0.25, rawSpd)) * 100) / 100
            : 1.0;
          if (typeof tid === "number") {
            let frames = tabSpeedsByTab.get(tid);
            const candidateIds = await getHydratedTabFrameIds(tid);
            let anyAccepted = false;
            await Promise.all(
              candidateIds.map(async (fid) => {
                try {
                  const resp = await chrome.tabs.sendMessage(tid, { type: "apply_page_speed", speed: safeSpd }, { frameId: fid });
                  if (resp?.ok) {
                    anyAccepted = true;
                    if (!frames) {
                      frames = new Map();
                      tabSpeedsByTab.set(tid, frames);
                    }
                    const acceptedSpd = Number.isFinite(Number(resp.speed))
                      ? Math.round(Math.min(16, Math.max(0.25, Number(resp.speed))) * 100) / 100
                      : safeSpd;
                    frames.set(fid, { speed: acceptedSpd, hasMedia: Boolean(resp.hasMedia), ts: Date.now() });
                  }
                } catch (_) {
                  frames?.delete(fid);
                }
              })
            );
            const cur = getTabSpeedState(tid);
            if (anyAccepted) {
              chrome.tabs.sendMessage(tid, { type: "tab_speed_updated", ...cur }, { frameId: 0 }).catch(() => {});
              chrome.runtime.sendMessage({ type: "tab_speed_updated", tabId: tid, ...cur }).catch(() => {});
            }
            sendResponse({ ok: anyAccepted, ...cur });
          } else {
            sendResponse({ ok: false, error: tBg("errInvalidTab") });
          }
          break;
        }
        case "run_my_media_action":
        case "run_tab_media_action": {
          const tid = msg.action === "run_my_media_action" ? sender.tab?.id : msg.tab_id;
          const subAction = typeof msg.sub_action === "string" ? msg.sub_action : "";
          const out = await runMediaToolOnTab(tid, subAction, msg);
          sendResponse(out);
          break;
        }
        case "open_manager": {
          await openManagerWindow();
          sendResponse({ ok: true });
          break;
        }
        case "pause_download": {
          const res = await callHost("pause_download", { job_id: msg.job_id }, 10000);
          sendResponse({ ok: true, data: res });
          break;
        }
        case "resume_download":
        case "retry_download": {
          await stateHydrationPromise;
          const targetJob = (stateCache.jobs || []).find((j) => j.id === msg.job_id);
          const extraFb = fallbackUrlsByJobId.get(msg.job_id) || [];
          const hasUnredactedUrl = targetJob?.url && !String(targetJob.url).includes("***") && !/%2A%2A%2A/i.test(String(targetJob.url));
          const cookies_txt = hasUnredactedUrl
            ? await exportCookiesForUrl([targetJob.url, ...extraFb])
            : null;
          const res = await callHost(
            msg.action,
            { job_id: msg.job_id, cookies_txt, clear_missing_cookies: Boolean(hasUnredactedUrl) },
            10000
          );
          if (res.job && upsertJob(res.job)) {
            const payload = { type: "jobs_updated", job: res.job, jobs: stateCache.jobs };
            chrome.runtime.sendMessage(payload).catch(() => {});
            broadcastToTabs(payload);
          }
          sendResponse({ ok: true, data: res });
          break;
        }
        case "cancel_download": {
          const res = await callHost("cancel_download", { job_id: msg.job_id }, 10000);
          sendResponse({ ok: true, data: res });
          break;
        }
        case "stop_live_download": {
          const res = await callHost("stop_live_download", { job_id: msg.job_id }, 15000);
          applyHostJobUpdates(res);
          sendResponse({ ok: true, job: res.job, ...(Array.isArray(res.jobs) ? { jobs: res.jobs } : {}) });
          break;
        }
        case "generate_ai_subtitles": {
          const cleanJobId = typeof msg.job_id === "string" ? msg.job_id.trim() : "";
          if (fromContentScript && !cleanJobId) {
            sendResponse({ ok: false, error: tBg("errActionForbidden") });
            break;
          }
          const rawModel = typeof msg.model === "string" ? msg.model.trim() : "";
          const validModels = new Set(["tiny", "base", "small", "medium", "large-v3-turbo"]);
          const rawLang = typeof msg.lang === "string" ? msg.lang.trim().toLowerCase() : "";
          const safeModel = rawModel && validModels.has(rawModel) ? rawModel : undefined;
          const safeLang = rawLang && /^(auto|[a-z]{2,3})$/.test(rawLang) ? rawLang : undefined;
          const res = await callHost(
            "generate_ai_subtitles",
            {
              job_id: cleanJobId,
              ...(fromContentScript ? {} : { path: typeof msg.path === "string" ? msg.path.trim() : "" }),
              ...(safeLang ? { lang: safeLang } : {}),
              ...(safeModel ? { model: safeModel } : {}),
              ...(msg.embed !== undefined ? { embed: Boolean(msg.embed) } : {}),
            },
            15000
          );
          if (res?.missing_whisper) {
            sendResponse({
              ok: true,
              missing_whisper: true,
              whisper_install_cmd: res.whisper_install_cmd || "",
            });
            break;
          }
          if (res?.duplicate) {
            sendResponse({
              ok: true,
              duplicate: true,
              duplicate_reason: res.duplicate_reason || "active",
              existing_job: res.existing_job || null,
            });
            break;
          }
          applyHostJobUpdates(res);
          sendResponse({ ok: true, job: res.job, ...(Array.isArray(res.jobs) ? { jobs: res.jobs } : {}) });
          break;
        }
        case "remove_job": {
          const prevJob = (stateCache.jobs || []).find((j) => j.id === msg.job_id);
          const res = await callHost("remove_job", { job_id: msg.job_id }, 10000);
          if (msg.job_id) {
            const curJob = (stateCache.jobs || []).find((j) => j.id === msg.job_id);
            recordDeletedJobTombstone(msg.job_id, Math.max(Number(prevJob?.rev || 0), Number(curJob?.rev || 0), 1));
            fallbackUrlsByJobId.delete(msg.job_id);
          }
          syncJobsList(res.jobs || [], null, true);
          sendResponse({ ok: true, jobs: stateCache.jobs });
          break;
        }
        case "pause_all": {
          const res = await callHost("pause_all", {}, 15000);
          syncJobsList(res.jobs || []);
          sendResponse({ ok: true, jobs: stateCache.jobs });
          break;
        }
        case "resume_all": {
          await stateHydrationPromise;
          const cookies_by_job = {};
          for (const j of (stateCache.jobs || []).filter((it) => it.status === "paused")) {
            const extraFb = fallbackUrlsByJobId.get(j.id) || [];
            if (j.url && !String(j.url).includes("***") && !/%2A%2A%2A/i.test(String(j.url))) {
              cookies_by_job[j.id] = await exportCookiesForUrl([j.url, ...extraFb]);
            }
          }
          const res = await callHost("resume_all", { cookies_by_job }, 15000);
          syncJobsList(res.jobs || []);
          sendResponse({ ok: true, jobs: stateCache.jobs });
          break;
        }
        case "retry_failed": {
          await stateHydrationPromise;
          const cookies_by_job = {};
          for (const j of (stateCache.jobs || []).filter((it) => it.status === "failed")) {
            const extraFb = fallbackUrlsByJobId.get(j.id) || [];
            if (j.url && !String(j.url).includes("***") && !/%2A%2A%2A/i.test(String(j.url))) {
              cookies_by_job[j.id] = await exportCookiesForUrl([j.url, ...extraFb]);
            }
          }
          const res = await callHost("retry_failed", { cookies_by_job }, 15000);
          syncJobsList(res.jobs || []);
          sendResponse({ ok: true, jobs: stateCache.jobs });
          break;
        }
        case "send_to_idm": {
          const sourceTabId = fromContentScript ? sender.tab?.id : msg.tab_id;
          const detectedList = typeof sourceTabId === "number" ? detectedMediaByTab.get(sourceTabId) || [] : [];
          const matchedDetected = detectedList.find((m) => matchesDetectedEntry(m, msg.url)) || null;
          const tabPageUrl = (fromContentScript ? sender.tab?.url : msg.page_url) || "";
          const explicitRef = typeof msg.referer === "string" && /^https?:\/\//i.test(msg.referer) ? msg.referer : "";
          const safeReferer = fromContentScript
            ? matchedDetected?.referer ||
              (explicitRef && isSafeTargetForPage(explicitRef, tabPageUrl) ? explicitRef : "") ||
              tabPageUrl
            : (explicitRef && (!matchedDetected?.referer || !samePageUrl(explicitRef, tabPageUrl)) ? explicitRef : "") ||
              matchedDetected?.referer ||
              explicitRef ||
              undefined;
          const mode = msg.mode || "audio";
          let fb = null;
          if (mode !== "direct" && typeof sourceTabId === "number" && !YT_URL_RE.test(msg.url)) {
            if (mode === "audio") {
              fb = pickBestDetectedMedia(sourceTabId, { preferAudio: true, directOnly: true, audioOnly: true, pageUrl: msg.url });
            } else if (mode === "progressive") {
              fb = pickBestDetectedMedia(sourceTabId, { preferAudio: false, directOnly: true, videoOnly: true, pageUrl: msg.url });
            } else {
              fb = pickBestDetectedMedia(sourceTabId, { preferAudio: false, directOnly: true, pageUrl: msg.url });
            }
          }
          const ckOpts = await resolveCookieOpts(sourceTabId, tabPageUrl || safeReferer);
          const cookies_txt = await exportCookiesForUrl([msg.url, fb?.url, safeReferer], ckOpts);
          const res = await callHost(
            "send_to_idm",
            {
              url: msg.url,
              title: msg.title,
              mode,
              format_id: msg.format_id,
              referer: safeReferer,
              fallback_url: fb?.url,
              fallback_referer: fb?.referer,
              fallback_is_audio: Boolean(fb?.is_audio),
              cookies_txt,
            },
            75000
          );
          sendResponse({ ok: true, data: res });
          break;
        }
        case "save_thumbnail": {
          const tabId = fromContentScript ? sender?.tab?.id : (sender?.tab?.id ?? msg.tab_id);
          const topPageUrl = (fromContentScript ? sender?.tab?.url : (sender?.tab?.url || msg.page_url)) || "";
          const targetUrl = msg.url || topPageUrl;
          if (!targetUrl || !/^https?:\/\//i.test(targetUrl)) {
            sendResponse({ ok: false, error: tBg("errInvalidTargetUrl") });
            break;
          }
          if (fromContentScript && (!isSafeTargetForPage(targetUrl, topPageUrl) || !isAllowedContentTargetUrl(targetUrl, sender.tab))) {
            sendResponse({ ok: false, error: tBg("errInvalidTargetUrl") });
            break;
          }
          const explicitRef = typeof msg.referer === "string" && /^https?:\/\//i.test(msg.referer) ? msg.referer : "";
          const safeReferer = fromContentScript
            ? (explicitRef && isSafeTargetForPage(explicitRef, topPageUrl) ? explicitRef : "") || topPageUrl || undefined
            : explicitRef || topPageUrl || undefined;
          const ckOpts = await resolveCookieOpts(tabId, topPageUrl || safeReferer);
          const cookiesTxt = await exportCookiesForUrl([targetUrl, safeReferer], ckOpts);
          const res = await callHost(
            "save_thumbnail",
            {
              url: targetUrl,
              title: msg.title || "",
              referer: safeReferer,
              cookies_txt: cookiesTxt,
            },
            45000
          );
          sendResponse({ ok: true, file: res.file, filename: res.filename });
          break;
        }
        case "open_folder": {
          await stateHydrationPromise;
          const knownJob = msg.job_id ? (stateCache.jobs || []).find((j) => j.id === msg.job_id) : null;
          const safePath = fromContentScript
            ? knownJob?.final_file || knownJob?.download_dir || undefined
            : msg.path || knownJob?.final_file || knownJob?.download_dir || undefined;
          const res = await callHost("open_folder", { job_id: msg.job_id, path: safePath }, 10000);
          sendResponse({ ok: true, data: res });
          break;
        }
        case "open_file": {
          await stateHydrationPromise;
          const knownJob =
            typeof msg.job_id === "string" && msg.job_id
              ? (stateCache.jobs || []).find((j) => j.id === msg.job_id)
              : null;
          const completedFile = knownJob?.status === "completed" ? knownJob?.final_file || undefined : undefined;
          const safePath = fromContentScript
            ? completedFile
            : msg.path || completedFile || undefined;
          const res = await callHost("open_file", { job_id: msg.job_id, path: safePath }, 10000);
          sendResponse({ ok: true, data: res });
          break;
        }
        case "copy_file_clipboard": {
          await stateHydrationPromise;
          const knownJob =
            typeof msg.job_id === "string" && msg.job_id
              ? (stateCache.jobs || []).find((j) => j.id === msg.job_id)
              : null;
          const completedFile = knownJob?.status === "completed" ? knownJob?.final_file || undefined : undefined;
          const safePath = fromContentScript
            ? completedFile
            : msg.path || completedFile || undefined;
          const res = await callHost("copy_file_clipboard", { job_id: msg.job_id, path: safePath }, 10000);
          sendResponse({ ok: true, data: res, filename: res?.filename || "" });
          break;
        }
        case "browse_folder": {
          const res = await callHost(
            "browse_folder",
            { initial_dir: msg.initial_dir, target: msg.target || "download_dir" },
            185000
          );
          if (res.selected && res.settings) {
            stateCache.settings = { ...DEFAULT_HOST_SETTINGS, ...res.settings };
            chrome.storage.local.set({ settings: stateCache.settings });
            const payload = { type: "settings_updated", settings: stateCache.settings };
            chrome.runtime.sendMessage(payload).catch(() => {});
            broadcastToTabs(payload);
            if (msg.notify) {
              chrome.notifications.create(`dir_${Date.now()}`, {
                type: "basic",
                iconUrl: "icons/icon128.png",
                title: tBg("dirSavedTitle"),
                message: res.download_dir || stateCache.settings.download_dir,
              });
            }
          }
          sendResponse({
            ok: true,
            selected: Boolean(res.selected),
            target: res.target,
            download_dir: res.download_dir,
            settings: res.settings ? stateCache.settings : res.settings,
          });
          break;
        }
        case "update_settings":
        case "import_settings": {
          const res = await callHost(msg.action, { settings: msg.settings }, 10000);
          if (res.settings) {
            stateCache.settings = { ...DEFAULT_HOST_SETTINGS, ...res.settings };
            chrome.storage.local.set({ settings: stateCache.settings });
            const payload = { type: "settings_updated", settings: stateCache.settings };
            chrome.runtime.sendMessage(payload).catch(() => {});
            broadcastToTabs(payload);
          }
          sendResponse({ ok: true, settings: res.settings ? stateCache.settings : res.settings });
          break;
        }
        case "update_ytdlp": {
          const res = await callHost("update_ytdlp", {}, 95000);
          await refreshHostInfo();
          sendResponse({ ok: true, data: res, tools: stateCache.tools });
          break;
        }
        case "clear_history": {
          const beforeJobs = (stateCache.jobs || []).slice();
          const res = await callHost("clear_history", {}, 10000);
          const remainingIds = new Set((res.jobs || []).map((j) => j && j.id).filter(Boolean));
          for (const prev of beforeJobs) {
            if (prev?.id && !remainingIds.has(prev.id)) {
              recordDeletedJobTombstone(prev.id, prev.rev || 0);
            }
          }
          for (const cur of stateCache.jobs || []) {
            if (cur?.id && !remainingIds.has(cur.id)) {
              recordDeletedJobTombstone(cur.id, cur.rev || 0);
            }
          }
          for (const jid of Array.from(fallbackUrlsByJobId.keys())) {
            if (!remainingIds.has(jid)) fallbackUrlsByJobId.delete(jid);
          }
          syncJobsList(res.jobs || [], null, true);
          sendResponse({ ok: true, jobs: stateCache.jobs });
          break;
        }
        default:
          sendResponse({ ok: false, error: tBg("errUnknownAction", { action: msg.action }) });
      }
    } catch (err) {
      sendResponse({ ok: false, error: err.message || String(err) });
    }
  })();

  return true;
});
