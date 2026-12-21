(() => {
  if (typeof window !== "undefined" && window.YtdlpUI) {
    return;
  }

  const STORAGE_THEME_KEY = "ui.theme";
  const STORAGE_LOCALE_KEY = "ui.locale";
  const SPEED_PREFS_KEY = "speed.prefs";
  const DEFAULT_SPEED_PREFS = {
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
  const VALID_THEMES = new Set(["light", "dark"]);
  const VALID_LOCALES = new Set(["en", "vi"]);

  function detectSystemTheme() {
    try {
      return typeof window !== "undefined" && window.matchMedia?.("(prefers-color-scheme: dark)")?.matches
        ? "dark"
        : "light";
    } catch (_) {
      return "light";
    }
  }

  let currentTheme = detectSystemTheme();
  let currentLocale = "en";
  let currentSpeedPrefs = { ...DEFAULT_SPEED_PREFS };
  let storageSawTheme = false;
  let storageSawLocale = false;
  let themeChangedDuringLoad = false;
  let localeChangedDuringLoad = false;
  let speedChangedDuringLoad = false;
  let pendingThemeEchoes = [];
  let pendingLocaleEchoes = [];
  let initialized = false;
  let finalized = false;
  const listeners = new Set();
  const speedListeners = new Set();

  const ICONS = {
    sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/>',
    moon: '<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/>',
    globe: '<circle cx="12" cy="12" r="9"/><path d="M3.6 9h16.8M3.6 15h16.8M12 3a13.5 13.5 0 0 1 0 18M12 3a13.5 13.5 0 0 0 0 18"/>',
    download: '<path d="M12 3v12m0 0-4-4m4 4 4-4"/><path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/>',
    scissors: '<circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="M20 4 8.12 15.88M14.47 14.48 20 20M8.12 8.12 12 12"/>',
    list: '<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>',
    sliders: '<path d="M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M2 14h4M10 8h4M18 16h4"/>',
    folder: '<path d="M3 6a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/>',
    folderOpen: '<path d="m6 14 1.5-2.9A2 2 0 0 1 9.24 10H20a2 2 0 0 1 1.94 2.5l-1.54 6a2 2 0 0 1-1.95 1.5H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h3.9a2 2 0 0 1 1.69.9l.81 1.2a2 2 0 0 0 1.67.9H18a2 2 0 0 1 2 2v2"/>',
    external: '<path d="M15 3h6v6M10 14 21 3M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
    bolt: '<path d="M13 2 4 14h7l-1 8 9-12h-7Z"/>',
    pause: '<rect x="6" y="4" width="4" height="16" rx="1"/><rect x="14" y="4" width="4" height="16" rx="1"/>',
    play: '<polygon points="6 4 20 12 6 20 6 4"/>',
    x: '<path d="M18 6 6 18M6 6l12 12"/>',
    trash: '<path d="M3 6h18M8 6V4h8v2M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/>',
    refresh: '<path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16"/><path d="M16 16h5v5"/>',
    check: '<path d="M20 6 9 17l-5-5"/>',
    alert: '<circle cx="12" cy="12" r="9"/><path d="M12 8v5M12 16h.01"/>',
    eyeOff: '<path d="M17.94 17.94A10.94 10.94 0 0 1 12 20c-7 0-11-8-11-8a18.5 18.5 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19M1 1l22 22"/>',
    merge: '<circle cx="18" cy="18" r="3"/><circle cx="6" cy="6" r="3"/><path d="M6 21V9a9 9 0 0 0 9 9"/>',
    search: '<circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/>',
    settings: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9c.26.6.82.99 1.48 1H21a2 2 0 0 1 0 4h-.09c-.66.01-1.22.4-1.51 1Z"/>',
    chevronDown: '<path d="m6 9 6 6 6-6"/>',
    chevronRight: '<path d="m9 18 6-6-6-6"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 16v-4M12 8h.01"/>',
    keyboard: '<rect x="2" y="6" width="20" height="12" rx="2"/><path d="M6 10h.01M10 10h.01M14 10h.01M18 10h.01M8 14h8"/>',
    camera: '<path d="M23 19a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4l2-3h6l2 3h4a2 2 0 0 1 2 2z"/><circle cx="12" cy="13" r="4"/>',
    pip: '<rect x="2" y="4" width="20" height="16" rx="2"/><rect x="12" y="12" width="8" height="6" rx="1"/>',
    repeat: '<path d="m17 2 4 4-4 4"/><path d="M3 11v-1a4 4 0 0 1 4-4h14"/><path d="m7 22-4-4 4-4"/><path d="M21 13v1a4 4 0 0 1-4 4H3"/>',
    rotateCw: '<path d="M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/>',
    flipH: '<path d="M12 3v18"/><path d="m8 7-5 5 5 5V7z"/><path d="m16 7 5 5-5 5V7z"/>',
    stepBack: '<path d="M6 5v14"/><path d="m18 5-8 7 8 7V5z"/>',
    stepForward: '<path d="M18 5v14"/><path d="m6 5 8 7-8 7V5z"/>',
    copy: '<rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>',
    image: '<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="m21 15-5-5L5 21"/>',
    volume: '<polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    sidebar: '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M9 3v18"/>',
    stop: '<rect x="6" y="6" width="12" height="12" rx="1.5"/>',
    subtitles: '<rect x="2" y="4" width="20" height="16" rx="2"/><path d="M6 12h4M12 12h6M6 16h6M14 16h4"/>',
  };

  function icon(name, size = 14) {
    const body = ICONS[name] || ICONS.info;
    return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${body}</svg>`;
  }

  const DICT = {
    en: {
      "app.name": "YT-DLP Bridge",
      "manager.title": "Download Manager",
      "nav.current": "Current Page",
      "nav.jobs": "Downloads",
      "nav.settings": "Settings",
      "health.checking": "Checking host...",
      "health.ready": "Ready",
      "health.limited": "Limited",
      "health.offline": "Offline",
      "health.readySub": "yt-dlp {ver} ready",
      "health.limitedSub": "Missing optional tools",
      "health.offlineSub": "Native Host offline",
      "health.notInstalled": "Not installed",
      "health.notFound": "Not found",
      "health.installed": "Ready",
      "action.themeDark": "Switch to dark theme",
      "action.themeLight": "Switch to light theme",
      "action.langTitle": "Switch language (Current: English)",
      "action.langTarget": "VI",
      "action.openManager": "Open Manager",
      "action.close": "Close",
      "action.download": "Download",
      "action.downloadPage": "Download Page",
      "action.formats": "Formats",
      "action.clip": "Clip",
      "action.expand": "Expand",
      "action.collapse": "Collapse",
      "action.playlist": "Playlist",
      "action.batchPlaylist": "Batch / Playlist",
      "action.browse": "Browse...",
      "action.open": "Open",
      "action.openFile": "Play",
      "action.openFileTitle": "Open downloaded media file",
      "action.copyFile": "Copy File",
      "action.copyFileTitle": "Copy media file to clipboard (Paste into Finder, Explorer, After Effects, Premiere, Telegram...)",
      "action.openFolder": "Open Folder",
      "action.refresh": "Refresh",
      "action.copyUrls": "Copy URLs",
      "action.useActiveTab": "Active Tab",
      "action.fromCurrent": "≥ Current",
      "action.downloadSelectedCount": "Download ({count}/{total})",
      "action.save": "Save Settings",
      "action.reset": "Reload",
      "action.pause": "Pause",
      "action.resume": "Resume",
      "action.retry": "Retry",
      "action.cancel": "Cancel",
      "action.remove": "Remove",
      "action.pauseAll": "Pause All",
      "action.resumeAll": "Resume All",
      "action.retryFailed": "Retry Failed",
      "action.clearHistory": "Clear History",
      "action.sendIdm": "Send to IDM",
      "action.hideSite": "Hide on site",
      "action.unhideSite": "Show floating button",
      "action.selectAll": "All",
      "action.clearAll": "None",
      "action.downloadSelected": "Download Selected",
      "action.splitChapters": "Split Chapters",
      "action.exportJson": "Export JSON",
      "action.importJson": "Import JSON",
      "action.updateYtdlp": "Update yt-dlp",
      "action.settings": "Settings",
      "action.viewAll": "View all",
      "action.clear": "Clear",
      "action.reloadPage": "Reload page",
      "action.saveThumb": "Cover PNG",
      "action.saveThumbTitle": "Download highest-resolution thumbnail as PNG",
      "preset.best_mp4": "Best MP4",
      "preset.1080p": "1080p MP4",
      "preset.720p": "720p MP4",
      "preset.audio_mp3": "Audio MP3",
      "preset.audio_m4a": "Audio M4A",
      "preset.audio_wav": "Audio WAV (48kHz AE)",
      "preset.clip_gif": "Animated GIF (Clip)",
      "idm.audio": "Audio M4A -> IDM",
      "idm.progressive": "Video w/ Audio -> IDM",
      "idm.direct": "Direct URL -> IDM",
      "idm.modeLabel": "IDM mode",
      "label.saveTo": "Save to:",
      "label.recentFolders": "Recent folders",
      "label.defaultDownloads": "Downloads (default)",
      "label.downloadDir": "Download folder",
      "label.noPage": "No active webpage",
      "label.pageHiddenNote": "Floating widget is hidden on this site",
      "label.activeList": "Active / Paused ({count})",
      "label.clipRange": "Clip range",
      "label.clipFrom": "Start (01:20)",
      "label.clipTo": "End (03:45)",
      "label.clipToEnd": "end",
      "label.splitChapters": "Split by Chapters",
      "label.detectedMedia": "Detected media ({count})",
      "label.noDetectedMedia": "No stream detected yet — play media briefly or use page download below.",
      "label.pageExtract": "Download page via yt-dlp",
      "label.urlPlaceholder": "Paste YouTube or any video/music URL (https://...)",
      "label.searchPlaceholder": "Search filename or URL...",
      "label.manyUrls": "Batch URLs",
      "label.scanPlaylist": "Scan Playlist",
      "label.scanPlaylistFromTop": "Scan Playlist from URL above",
      "label.batchPlaceholder": "Paste multiple links (one HTTP/HTTPS URL per line)...",
      "label.addBatch": "Add all to queue",
      "label.autoMerge": "Auto-merge in order into 1 file",
      "label.deleteSources": "Delete source files after merge",
      "label.numberPlaylist": "Number files (01 - ...)",
      "label.mergeNamePlaceholder": "Merged output filename...",
      "label.videoFormats": "Video formats",
      "label.audioFormats": "Audio formats",
      "label.chapters": "Chapters ({count})",
      "label.hasAudio": "Audio",
      "label.videoOnly": "Video only",
      "label.audioBadge": "Audio",
      "label.noFormats": "No suitable formats found.",
      "label.noJobs": "No downloads yet.",
      "label.noFilteredJobs": "No tasks match this filter.",
      "label.probingFormats": "Analyzing formats...",
      "label.probingPlaylist": "Scanning playlist...",
      "label.noPlaylistItems": "No items found in this playlist.",
      "label.filterPlaylist": "Filter tracks or #index...",
      "filter.all": "All",
      "filter.active": "Active",
      "filter.paused": "Paused",
      "filter.completed": "Done",
      "filter.stopped": "Failed / Canceled",
      "set.groupDownloads": "Downloads & Naming",
      "set.groupPerformance": "Performance & Speed",
      "set.groupWidgets": "Widgets & Automation",
      "set.groupTools": "Folder Categories & Tools",
      "set.maxConcurrent": "Max parallel downloads (1-5)",
      "set.rateLimit": "Speed limit",
      "set.rateUnlimited": "Unlimited",
      "set.rateCustom": "Custom...",
      "set.ratePlaceholder": "Blank = unlimited (e.g. 2M)",
      "set.ariaConns": "aria2c connections",
      "set.connsUnit": "{n} streams",
      "set.defaultPreset": "Default quality",
      "set.filenameTemplate": "Filename pattern",
      "set.tplTitleId": "Title + [ID].ext",
      "set.tplTitleOnly": "Title only.ext",
      "set.tplUploaderTitle": "Channel - Title.ext",
      "set.conflictPolicy": "File conflict",
      "set.conflictRename": "Auto-rename (1)",
      "set.conflictOverwrite": "Overwrite",
      "set.conflictSkip": "Skip existing",
      "set.sponsorblock": "SponsorBlock",
      "set.sbOff": "Off",
      "set.sbSponsor": "Skip sponsors",
      "set.sbAll": "Skip Intro/Outro/Sponsor",
      "set.categoryDirs": "Separate Video / Music folders",
      "set.categoryDirsDesc": "Put video in Video folder and MP3/M4A in Music folder",
      "set.videoDir": "Video folder",
      "set.audioDir": "Music folder",
      "set.useAria2": "Multi-thread aria2c acceleration",
      "set.useAria2Desc": "Fast multi-connection downloads with auto yt-dlp fallback",
      "set.embedThumb": "Embed cover art & metadata",
      "set.embedThumbDesc": "Attach thumbnail and artist/channel info",
      "set.browserCookies": "Use Chrome cookies (private/age-restricted)",
      "set.browserCookiesDesc": "Temporarily sends cookies only for the current URL",
      "set.showYtBtn": "Show floating widget on YouTube",
      "set.showYtBtnDesc": "Shows download pill on the YouTube player",
      "set.showMediaBtn": "Show floating media detector on other sites",
      "set.showMediaBtnDesc": "Appears bottom-right when audio/video plays",
      "set.quietYt": "Fade YouTube pill when idle",
      "set.quietYtDesc": "Keeps video view unobstructed until hovered",
      "set.embedSubs": "Embed subtitles (VI / EN)",
      "set.embedSubsDesc": "Downloads and embeds available subtitles into video",
      "set.saveSubsFile": "Save .srt subtitle file",
      "set.saveSubsFileDesc": "Exports separate .srt file next to downloaded media",
      "set.forceCfr": "Lock Constant Frame Rate (CFR)",
      "set.forceCfrDesc": "Fixes VFR audio/video sync drift from TikTok/Facebook in After Effects",
      "set.notify": "Desktop notifications",
      "set.notifyDesc": "Show system notifications when downloads finish or fail",
      "toast.invalidUrl": "Please enter or open a valid HTTP/HTTPS URL.",
      "toast.starting": "Starting download...",
      "toast.started": "Added to queue! Track progress in Downloads.",
      "toast.startErr": "Could not start download.",
      "toast.idmLoading": "Resolving direct link & checking size for IDM...",
      "toast.idmSent": "Sent to IDM: {file}",
      "toast.idmWarn": "Sent to IDM ({file}): {warning}",
      "toast.idmErr": "Failed to send to IDM.",
      "toast.browseOpening": "Opening folder picker...",
      "toast.dirSaved": "Saved folder: {dir}",
      "toast.dirUnchanged": "Kept current download folder.",
      "toast.browseErr": "Could not open folder picker.",
      "toast.settingsSaved": "Settings saved!",
      "toast.settingsErr": "Could not save settings.",
      "toast.hostOffline": "Native Host disconnected ({err}). Run {installer}.",
      "toast.playlistAdded": "Added {added} items to queue!",
      "toast.playlistAddedSkipped": "Added {added} items ({skipped} skipped).",
      "toast.playlistMergeAdded": "Added {added} items & auto-merge queued!",
      "toast.noPlaylistSelected": "Select at least one playlist item.",
      "toast.urlsCopied": "Copied {count} URLs to clipboard!",
      "toast.openFileErr": "Could not open media file.",
      "toast.fileCopied": "Copied file to clipboard: {file}",
      "toast.copyFileErr": "Could not copy file to clipboard.",
      "toast.activeTabLoaded": "Loaded active tab URL.",
      "toast.noBatchUrls": "No valid HTTP/HTTPS URLs found.",
      "toast.updatingYtdlp": "Checking yt-dlp updates...",
      "toast.updatedYtdlp": "yt-dlp updated!",
      "toast.updateFailed": "yt-dlp update failed.",
      "toast.exported": "Exported settings JSON.",
      "toast.imported": "Settings imported!",
      "toast.importBad": "Invalid settings JSON file.",
      "toast.pageChanged": "Page navigated, please reload panel.",
      "toast.siteHidden": "Hidden widget on {host}. Re-enable in popup.",
      "toast.needReload": "Extension reloaded. Please refresh this page.",
      "toast.thumbLoading": "Saving high-res cover PNG...",
      "toast.thumbSaved": "Saved cover: {file}",
      "toast.thumbErr": "Could not download thumbnail for this page.",
      "widget.pillReady": "Download",
      "widget.pillMedia": "Media ({count})",
      "widget.pillPaused": "Paused {pct}%",
      "widget.pillDone": "Saved",
      "status.queued": "Waiting in queue...",
      "status.starting": "Initializing download...",
      "status.extracting": "Analyzing link & fetching streams...",
      "status.decoding": "Solving YouTube stream challenge...",
      "status.connecting": "Connecting to media stream...",
      "status.downloading": "Downloading {pct}%",
      "status.aria2_downloading": "aria2c ({conns}x) {pct}%",
      "status.clipping": "Clipping {pct}% ({cur}/{tot})",
      "status.clipping_open": "Clipping ({cur})",
      "status.merging": "Merging video & audio (ffmpeg)...",
      "status.converting": "Converting audio format (ffmpeg)...",
      "status.postprocessing": "Embedding subtitles / metadata...",
      "status.embed_thumb": "Embedding cover art...",
      "status.fixup": "Finalizing container...",
      "status.already_exists": "File already exists.",
      "status.done": "Download complete!",
      "status.paused": "Paused ({pct}%)",
      "status.paused_restart": "Paused on browser restart — click Resume",
      "status.cancelled": "Canceled.",
      "status.failed": "Failed: {err}",
      "status.failed_no_output": "Error: Output file not found after download.",
      "status.merge_skip_exists": "Skipped: destination file already exists — source files kept.",
      "status.failed_merge_save": "Error: Could not save merged file.",
      "status.failed_merge_rc": "Merge error (code {rc}) — source files kept.",
      "status.fallback_native": "aria2c failed, retrying standard yt-dlp...",
      "status.fallback_media": "Site unsupported by extractor — using captured stream...",
      "status.waiting_batch": "Waiting {done}/{total} items before merge...",
      "status.waiting_batch_error": "{failed}/{total} failed/missing — retry or Resume to merge {done} ready.",
      "status.merge_preparing": "Preparing to merge {count} files...",
      "status.merge_norm_audio": "Normalizing audio {idx}/{total}...",
      "status.merge_norm_video": "Normalizing video {idx}/{total}...",
      "status.merge_done": "Merged {count} files!",
      "status.merge_done_deleted": "Merged {count} files & deleted {deleted} stock files!",
      "status.merged_source_deleted": "Merged & source removed",
      "status.speeding": "Applying {speed}x speed ({pct}%)",
      "status.speeding_open": "Applying {speed}x speed...",
      "status.compat_h264": "Converting to QuickTime H.264 ({pct}%)",
      "status.compat_h264_open": "Converting to QuickTime H.264...",
      "status.converting_gif": "Rendering high-quality GIF ({pct}%)",
      "status.converting_gif_open": "Rendering high-quality GIF...",
      "speed.title": "Video Speed & Hotkeys",
      "speed.enable": "Enable playback speed control",
      "speed.enableDesc": "Control HTML5 video/audio speed beyond 2x on all sites",
      "speed.showBadge": "Show speed badge",
      "speed.badgeDesc": "Compact corner overlay over videos",
      "speed.hotkeys": "Keyboard shortcuts",
      "speed.hotkeysDesc": "Quick adjust while watching (ignores text inputs)",
      "speed.preferred": "Preferred speed",
      "speed.step": "Speed step",
      "speed.remember": "Remember per site",
      "speed.rememberDesc": "Save & auto-apply speed for each domain",
      "speed.rememberShort": "Per-site speed",
      "speed.hold": "Hold {key} for {rate}x",
      "speed.holdDesc": "Hold key to fast-forward temporarily, release to restore",
      "speed.holdShort": "Hold {key} ({rate}x)",
      "speed.holdRate": "Hold-to-Speed rate",
      "speed.applyDownload": "Download at {speed}x speed",
      "speed.applyDownloadShort": "Download at {speed}x",
      "speed.hotkeyLegend": "S/D ±step · R 1x · G Fav · Hold {key} {rate}x · Z/X ±10s · V Badge",
      "speed.hotkeyLegendNoHold": "S/D ±step · R 1x · G Fav · Z/X ±10s · V Badge",
      "speed.reset": "Reset",
      "speed.current": "Playback speed",
      "speed.downloadSpeed": "Download speed",
      "speed.normal": "1.0x (Original)",
      "speed.hideSite": "Hide site",
      "speed.siteDisable": "Disable speed here",
      "speed.siteEnable": "Enable speed here",
      "speed.siteToggle": "Speed on this site",
      "speed.widgetToggle": "Floating widget on site",
      "speed.manager": "Manager",
      "speed.themeLight": "Light",
      "speed.themeDark": "Dark",
      "badge.reset": "Reset",
      "badge.slower": "Decrease playback speed",
      "badge.faster": "Increase playback speed",
      "badge.resetTitle": "Reset playback speed",
      "clip.setA": "Set A (now)",
      "clip.setB": "Set B (now)",
      "clip.loop": "Loop A–B",
      "clip.loopActive": "Looping",
      "clip.stepBack": "-1f",
      "clip.stepForward": "+1f",
      "clip.stepBackTitle": "Previous frame",
      "clip.stepForwardTitle": "Next frame",
      "clip.noPlayer": "No active video player on this page.",
      "clip.badRange": "Set end time B after start time A.",
      "tools.title": "Video Tools",
      "tools.shot": "Shot",
      "tools.shotTitle": "Capture clean video frame",
      "tools.pip": "PiP",
      "tools.pipTitle": "Toggle Picture-in-Picture",
      "tools.rotate": "Rotate",
      "tools.rotateTitle": "Rotate video 90°",
      "tools.flip": "Flip",
      "tools.flipTitle": "Mirror video horizontally",
      "tools.reset": "Reset",
      "tools.resetTitle": "Reset rotation & mirror",
      "toast.shotCopied": "Screenshot copied to clipboard!",
      "toast.shotSaved": "Saved frame screenshot (PNG)!",
      "toast.shotDrm": "Cannot capture frame: video is DRM/CORS protected.",
      "toast.noVideoFrame": "No active video frame ready to capture.",
      "toast.pipBlocked": "Picture-in-Picture unavailable on this video.",
      "audio.boost": "Audio Boost",
      "audio.voiceEq": "Voice EQ",
      "audio.voiceEqTitle": "Clarify speech (strip low rumble, reduce muddiness & boost vocal presence)",
      "audio.reset": "Reset audio boost (100%)",
      "toast.boostCors": "Cannot boost audio: cross-origin stream restricts Web Audio (CORS).",
      "clip.addSegment": "+ Clip",
      "clip.addSegmentTitle": "Add current A–B range to Multi-Clip Highlight list",
      "clip.removeSegment": "Remove clip",
      "clip.mergeClips": "Merge clips into 1 highlight",
      "clip.countChip": "{count} clips",
      "toast.clipNeedEnd": "Enter both start and end times before adding a clip segment.",
      "toast.clipMax": "Maximum 25 clip segments per highlight.",
      "status.merging_clips": "Merging {count} highlight clips...",
      "status.clipping_multi": "Clipping segment {cur}/{tot} ({pct}%)",
      "action.sidePanel": "Open Side Panel",
      "action.popout": "Open Full Window",
      "action.stopSaveLive": "Stop & Save",
      "action.stopSaveLiveTitle": "Stop live recording gracefully and save MP4",
      "action.downloadAnyway": "Download Anyway",
      "action.addRule": "+ Add Rule",
      "action.removeRule": "Remove rule",
      "toast.dupCompleted": "Already downloaded previously ({file}).",
      "toast.dupActive": "Already in download queue or running.",
      "toast.liveStopping": "Stopping live recording and saving MP4...",
      "toast.ruleInvalid": "Enter both domain (e.g. tiktok.com) and folder name.",
      "toast.ruleLimit": "Maximum 30 folder rules allowed.",
      "set.groupProductivity": "Automation, Routing & Audio Polish",
      "set.duplicateGuard": "Warn before duplicate downloads",
      "set.duplicateGuardDesc": "Detect already-downloaded or active URLs with Open File / Download Anyway options",
      "set.smartRouting": "Smart Auto-Folders by Site",
      "set.smartRoutingDesc": "Route downloads into YouTube, TikTok, Shorts... or custom domain folders",
      "set.folderRules": "Custom domain folder rules",
      "set.folderRulesHint": "Examples: cousera.org -> Courses, github.com -> Code",
      "set.ruleDomainPh": "Domain (e.g. tiktok.com)",
      "set.ruleSubdirPh": "Subfolder name",
      "set.loudnorm": "Normalize audio loudness (-14 LUFS)",
      "set.loudnormDesc": "Balance quiet/loud videos & podcasts to broadcast YouTube/AE loudness",
      "set.trimSilence": "Trim start/end silence",
      "set.trimSilenceDesc": "Safely trim leading & trailing dead air without breaking A/V sync",
      "status.recording_live": "Recording live stream...",
      "status.recording_live_time": "Live {cur} ({size})",
      "status.stopping_live": "Finalizing live recording...",
      "status.audio_loudnorm": "Normalizing audio (-14 LUFS, {pct}%)...",
      "status.audio_loudnorm_open": "Normalizing audio (-14 LUFS)...",
      "status.audio_trim_silence": "Trimming silence ({pct}%)...",
      "status.audio_trim_silence_open": "Trimming silence...",
      "status.audio_postprocess": "Post-processing audio ({pct}%)...",
      "status.audio_postprocess_open": "Post-processing audio...",
      "status.ai_subtitles_extract": "Extracting 16kHz audio for AI...",
      "status.ai_subtitles_loading": "Loading Whisper AI ({model})...",
      "status.ai_subtitles": "Generating AI subtitles ({pct}%)",
      "status.ai_subtitles_open": "Generating AI subtitles...",
      "action.aiSubs": "AI .srt",
      "action.aiSubsTitle": "Generate offline .srt subtitles via local Whisper",
      "action.copyCmd": "Copy Command",
      "health.whisper": "AI Whisper",
      "health.whisperReady": "Ready ({backend})",
      "health.whisperMissing": "Not installed",
      "set.autoAiSubs": "Auto-generate AI subtitles (.srt)",
      "set.autoAiSubsDesc": "Run local Whisper after download (auto-synced to download speed)",
      "set.whisperModel": "AI Subtitle Model",
      "set.whisperModelTiny": "tiny (~75 MB · Fastest)",
      "set.whisperModelBase": "base (~140 MB · Fast)",
      "set.whisperModelSmall": "small (~460 MB · Balanced)",
      "set.whisperModelMedium": "medium (~1.5 GB · Accurate)",
      "set.whisperModelLarge": "large-v3-turbo (Best quality)",
      "set.whisperLang": "AI Subtitle Language",
      "set.whisperLangAuto": "Auto-detect",
      "set.whisperLangVi": "Vietnamese (vi)",
      "set.whisperLangEn": "English (en)",
      "set.whisperLangJa": "Japanese (ja)",
      "set.whisperLangKo": "Korean (ko)",
      "set.whisperLangZh": "Chinese (zh)",
      "toast.aiSubsStarted": "Started offline AI subtitle generation!",
      "toast.aiSubsMissing": "Local Whisper AI is not installed. Run: {cmd}",
      "toast.cmdCopied": "Install command copied to clipboard!",
      "toast.aiSubsErr": "Could not start AI subtitle generation.",
    },
    vi: {
      "app.name": "YT-DLP Bridge",
      "manager.title": "Trình quản lý tải xuống",
      "nav.current": "Trang hiện tại",
      "nav.jobs": "Đang tải",
      "nav.settings": "Cài đặt",
      "health.checking": "Đang kiểm tra...",
      "health.ready": "Sẵn sàng",
      "health.limited": "Hạn chế",
      "health.offline": "Mất kết nối",
      "health.readySub": "yt-dlp {ver} sẵn sàng",
      "health.limitedSub": "Thiếu công cụ phụ trợ",
      "health.offlineSub": "Native Host chưa chạy",
      "health.notInstalled": "Chưa cài",
      "health.notFound": "Không tìm thấy",
      "health.installed": "Sẵn sàng",
      "action.themeDark": "Chuyển sang giao diện Tối",
      "action.themeLight": "Chuyển sang giao diện Sáng",
      "action.langTitle": "Đổi ngôn ngữ (Hiện tại: Tiếng Việt)",
      "action.langTarget": "EN",
      "action.openManager": "Mở trình quản lý",
      "action.close": "Đóng",
      "action.download": "Tải xuống",
      "action.downloadPage": "Tải từ trang",
      "action.formats": "Định dạng",
      "action.clip": "Cắt đoạn",
      "action.expand": "Mở rộng",
      "action.collapse": "Thu gọn",
      "action.playlist": "Playlist",
      "action.batchPlaylist": "Nhiều link / Playlist",
      "action.browse": "Chọn...",
      "action.open": "Mở",
      "action.openFile": "Mở tệp",
      "action.openFileTitle": "Mở trực tiếp tệp đã tải",
      "action.copyFile": "Chép tệp",
      "action.copyFileTitle": "Chép tệp media vào clipboard (Dán thẳng vào Finder, Explorer, After Effects, Premiere, Telegram...)",
      "action.openFolder": "Mở thư mục",
      "action.refresh": "Làm mới",
      "action.copyUrls": "Chép URL",
      "action.useActiveTab": "Tab đang mở",
      "action.fromCurrent": "≥ Từ tập này",
      "action.downloadSelectedCount": "Tải ({count}/{total})",
      "action.save": "Lưu cài đặt",
      "action.reset": "Tải lại",
      "action.pause": "Dừng",
      "action.resume": "Tiếp tục",
      "action.retry": "Thử lại",
      "action.cancel": "Hủy",
      "action.remove": "Xóa",
      "action.pauseAll": "Dừng tất cả",
      "action.resumeAll": "Tiếp tục hết",
      "action.retryFailed": "Thử lại lỗi",
      "action.clearHistory": "Xóa lịch sử",
      "action.sendIdm": "Gửi sang IDM",
      "action.hideSite": "Ẩn trang này",
      "action.unhideSite": "Hiện lại nút nổi",
      "action.selectAll": "Chọn hết",
      "action.clearAll": "Bỏ chọn",
      "action.downloadSelected": "Tải đã chọn",
      "action.splitChapters": "Tách Chapters",
      "action.exportJson": "Xuất JSON",
      "action.importJson": "Nhập JSON",
      "action.updateYtdlp": "Cập nhật yt-dlp",
      "action.settings": "Cài đặt",
      "action.viewAll": "Xem tất cả",
      "action.clear": "Xóa",
      "action.reloadPage": "Tải lại trang",
      "action.saveThumb": "Ảnh bìa PNG",
      "action.saveThumbTitle": "Tải ảnh bìa độ phân giải cao nhất (.PNG)",
      "preset.best_mp4": "Best MP4",
      "preset.1080p": "1080p MP4",
      "preset.720p": "720p MP4",
      "preset.audio_mp3": "Audio MP3",
      "preset.audio_m4a": "Audio M4A",
      "preset.audio_wav": "Audio WAV (48kHz dựng phim)",
      "preset.clip_gif": "Ảnh động GIF (Clip)",
      "idm.audio": "Audio M4A -> IDM",
      "idm.progressive": "Video có tiếng -> IDM",
      "idm.direct": "Link trực tiếp -> IDM",
      "idm.modeLabel": "Chế độ IDM",
      "label.saveTo": "Lưu tại:",
      "label.recentFolders": "Thư mục gần đây",
      "label.defaultDownloads": "Downloads (mặc định)",
      "label.downloadDir": "Thư mục lưu file",
      "label.noPage": "Chưa có trang web",
      "label.pageHiddenNote": "Nút nổi đang ẩn trên trang này",
      "label.activeList": "Đang tải / Tạm dừng ({count})",
      "label.clipRange": "Cắt đoạn thời gian",
      "label.clipFrom": "Từ (01:20)",
      "label.clipTo": "Đến (03:45)",
      "label.clipToEnd": "hết",
      "label.splitChapters": "Tách theo Chapters",
      "label.detectedMedia": "Luồng media bắt được ({count})",
      "label.noDetectedMedia": "Chưa thấy luồng trực tiếp — bấm Play rồi mở lại hoặc dùng yt-dlp bên dưới.",
      "label.pageExtract": "Tải trang hiện tại bằng yt-dlp",
      "label.urlPlaceholder": "Dán liên kết YouTube hoặc trang video/nhạc (https://...)",
      "label.searchPlaceholder": "Tìm tên file hoặc URL...",
      "label.manyUrls": "Nhiều link (Batch)",
      "label.scanPlaylist": "Quét Playlist",
      "label.scanPlaylistFromTop": "Quét Playlist từ ô URL trên",
      "label.batchPlaceholder": "Dán nhiều link (mỗi dòng 1 URL HTTP/HTTPS)...",
      "label.addBatch": "Thêm tất cả vào hàng đợi",
      "label.autoMerge": "Tự động ghép nối theo thứ tự thành 1 file",
      "label.deleteSources": "Xóa các file lẻ sau khi ghép xong",
      "label.numberPlaylist": "Đánh số thứ tự (01 - ...)",
      "label.mergeNamePlaceholder": "Tên file sau khi nối...",
      "label.videoFormats": "Định dạng Video",
      "label.audioFormats": "Định dạng Nhạc",
      "label.chapters": "Chapters ({count})",
      "label.hasAudio": "Có tiếng",
      "label.videoOnly": "Chỉ hình",
      "label.audioBadge": "Nhạc",
      "label.noFormats": "Không tìm thấy định dạng phù hợp.",
      "label.noJobs": "Chưa có tác vụ tải xuống nào.",
      "label.noFilteredJobs": "Không có tác vụ nào trong mục này.",
      "label.probingFormats": "Đang phân tích luồng...",
      "label.probingPlaylist": "Đang quét danh sách phát...",
      "label.noPlaylistItems": "Không tìm thấy mục nào trong Playlist này.",
      "label.filterPlaylist": "Lọc tên bài/tập hoặc #số...",
      "filter.all": "Tất cả",
      "filter.active": "Đang tải",
      "filter.paused": "Tạm dừng",
      "filter.completed": "Hoàn tất",
      "filter.stopped": "Lỗi / Hủy",
      "set.groupDownloads": "Tải xuống & Đặt tên file",
      "set.groupPerformance": "Hiệu năng & Tốc độ",
      "set.groupWidgets": "Widget nổi & Tự động hóa",
      "set.groupTools": "Phân loại thư mục & Công cụ",
      "set.maxConcurrent": "Tải song song tối đa (1-5)",
      "set.rateLimit": "Giới hạn tốc độ",
      "set.rateUnlimited": "Không giới hạn",
      "set.rateCustom": "Tự nhập...",
      "set.ratePlaceholder": "Trống = Không giới hạn (VD: 2M)",
      "set.ariaConns": "Số luồng aria2c",
      "set.connsUnit": "{n} luồng",
      "set.defaultPreset": "Chất lượng mặc định",
      "set.filenameTemplate": "Định dạng đặt tên file",
      "set.tplTitleId": "Tiêu đề + [ID].ext",
      "set.tplTitleOnly": "Chỉ Tiêu đề.ext",
      "set.tplUploaderTitle": "Kênh - Tiêu đề.ext",
      "set.conflictPolicy": "Khi trùng tên file",
      "set.conflictRename": "Tự đổi tên (1)",
      "set.conflictOverwrite": "Ghi đè",
      "set.conflictSkip": "Bỏ qua",
      "set.sponsorblock": "SponsorBlock",
      "set.sbOff": "Tắt",
      "set.sbSponsor": "Bỏ quảng cáo",
      "set.sbAll": "Bỏ cả Intro/Outro/Sponsor",
      "set.categoryDirs": "Tự phân loại thư mục Video / Nhạc",
      "set.categoryDirsDesc": "Video vào thư mục Video, MP3/M4A vào thư mục Nhạc",
      "set.videoDir": "Thư mục Video",
      "set.audioDir": "Thư mục Nhạc",
      "set.useAria2": "Tăng tốc aria2c đa luồng",
      "set.useAria2Desc": "Tải đa kết nối, tự quay về yt-dlp nếu máy chủ chặn",
      "set.embedThumb": "Nhúng ảnh bìa & metadata",
      "set.embedThumbDesc": "Gắn thumbnail và tên kênh vào file",
      "set.browserCookies": "Dùng Cookie Chrome (video riêng tư)",
      "set.browserCookiesDesc": "Chỉ gửi tạm cookie đúng trang đang tải",
      "set.showYtBtn": "Hiện nút nổi trên YouTube",
      "set.showYtBtnDesc": "Hiển thị nút tải gọn trên trình phát YouTube",
      "set.showMediaBtn": "Hiện nút bắt media ở trang khác",
      "set.showMediaBtnDesc": "Hiện ở góc dưới phải khi phát video/nhạc",
      "set.quietYt": "Làm mờ nút YouTube khi không rê chuột",
      "set.quietYtDesc": "Giúp đỡ che khung hình khi xem video",
      "set.embedSubs": "Nhúng phụ đề (VI / EN)",
      "set.embedSubsDesc": "Tự tải và nhúng phụ đề có sẵn vào video",
      "set.saveSubsFile": "Tải kèm tệp phụ đề (.srt)",
      "set.saveSubsFileDesc": "Lưu file .srt rời cạnh video (tự khớp tốc độ)",
      "set.forceCfr": "Khóa khung hình cố định (CFR cho AE/Premiere)",
      "set.forceCfrDesc": "Chống lệch tiếng/hình video VFR (TikTok/Facebook) khi dựng trên After Effects",
      "set.notify": "Thông báo hoàn tất / lỗi",
      "set.notifyDesc": "Hiện thông báo hệ thống khi tải xong hoặc gặp lỗi",
      "toast.invalidUrl": "Vui lòng mở hoặc nhập liên kết HTTP/HTTPS hợp lệ.",
      "toast.starting": "Đang khởi tạo tải xuống...",
      "toast.started": "Đã thêm vào hàng đợi! Xem tiến độ ở tab Đang tải.",
      "toast.startErr": "Không thể bắt đầu tải.",
      "toast.idmLoading": "Đang lấy link & kiểm tra dung lượng cho IDM...",
      "toast.idmSent": "Đã gửi sang IDM: {file}",
      "toast.idmWarn": "Đã gửi sang IDM ({file}): {warning}",
      "toast.idmErr": "Không gửi được sang IDM.",
      "toast.browseOpening": "Đang mở hộp thoại chọn thư mục...",
      "toast.dirSaved": "Đã lưu thư mục: {dir}",
      "toast.dirUnchanged": "Giữ nguyên thư mục hiện tại.",
      "toast.browseErr": "Không mở được hộp thoại chọn thư mục.",
      "toast.settingsSaved": "Đã lưu cài đặt!",
      "toast.settingsErr": "Không lưu được cài đặt.",
      "toast.hostOffline": "Chưa kết nối Native Host ({err}). Hãy chạy {installer}.",
      "toast.playlistAdded": "Đã thêm {added} mục vào hàng đợi!",
      "toast.playlistAddedSkipped": "Đã thêm {added} mục ({skipped} mục bị bỏ qua).",
      "toast.playlistMergeAdded": "Đã thêm {added} mục & tạo tác vụ ghép nối theo thứ tự!",
      "toast.noPlaylistSelected": "Chưa chọn mục nào trong Playlist.",
      "toast.urlsCopied": "Đã chép {count} liên kết vào bộ nhớ tạm!",
      "toast.openFileErr": "Không thể mở tệp đã tải.",
      "toast.fileCopied": "Đã chép tệp vào clipboard: {file}",
      "toast.copyFileErr": "Không thể chép tệp vào clipboard.",
      "toast.activeTabLoaded": "Đã lấy liên kết từ tab đang mở.",
      "toast.noBatchUrls": "Chưa có URL HTTP/HTTPS hợp lệ.",
      "toast.updatingYtdlp": "Đang kiểm tra cập nhật yt-dlp...",
      "toast.updatedYtdlp": "Đã cập nhật yt-dlp!",
      "toast.updateFailed": "Cập nhật yt-dlp thất bại.",
      "toast.exported": "Đã xuất tệp cấu hình JSON.",
      "toast.imported": "Đã nhập cấu hình thành công!",
      "toast.importBad": "Tệp JSON cấu hình không hợp lệ.",
      "toast.pageChanged": "Trang vừa chuyển hướng, vui lòng mở lại bảng.",
      "toast.siteHidden": "Đã ẩn nút nổi trên {host}. Có thể bật lại trong Popup.",
      "toast.needReload": "Extension vừa nạp lại. Vui lòng F5 trang này.",
      "toast.thumbLoading": "Đang tải ảnh bìa PNG độ phân giải cao...",
      "toast.thumbSaved": "Đã lưu ảnh bìa: {file}",
      "toast.thumbErr": "Không thể tải ảnh bìa cho trang này.",
      "widget.pillReady": "Tải xuống",
      "widget.pillMedia": "Media ({count})",
      "widget.pillPaused": "Dừng {pct}%",
      "widget.pillDone": "Đã tải",
      "status.queued": "Đang chờ trong hàng đợi...",
      "status.starting": "Đang khởi tạo tải xuống...",
      "status.extracting": "Đang phân tích liên kết & lấy luồng...",
      "status.decoding": "Đang giải mã luồng YouTube...",
      "status.connecting": "Đang kết nối luồng media...",
      "status.downloading": "Đang tải {pct}%",
      "status.aria2_downloading": "aria2c ({conns} luồng) {pct}%",
      "status.clipping": "Đang cắt đoạn {pct}% ({cur}/{tot})",
      "status.clipping_open": "Đang cắt đoạn ({cur})",
      "status.merging": "Đang ghép hình & tiếng (ffmpeg)...",
      "status.converting": "Đang chuyển đổi âm thanh (ffmpeg)...",
      "status.postprocessing": "Đang xử lý phụ đề / metadata...",
      "status.embed_thumb": "Đang nhúng ảnh bìa vào tệp...",
      "status.fixup": "Đang hoàn thiện cấu trúc tệp...",
      "status.already_exists": "Tệp đã tồn tại sẵn.",
      "status.done": "Tải hoàn tất!",
      "status.paused": "Đã tạm dừng ({pct}%)",
      "status.paused_restart": "Tạm dừng do đóng trình duyệt — bấm Tiếp tục",
      "status.cancelled": "Đã hủy tải.",
      "status.failed": "Lỗi: {err}",
      "status.failed_no_output": "Lỗi: Không tìm thấy tệp đầu ra sau khi tải.",
      "status.merge_skip_exists": "Bỏ qua do trùng tên tệp đích — giữ nguyên file lẻ.",
      "status.failed_merge_save": "Lỗi: Không lưu được tệp sau khi ghép nối.",
      "status.failed_merge_rc": "Lỗi ghép nối (mã {rc}) — giữ nguyên file lẻ.",
      "status.fallback_native": "aria2c lỗi, đang thử lại bằng yt-dlp chuẩn...",
      "status.fallback_media": "Trang không hỗ trợ trực tiếp — đang tự tải luồng bắt được...",
      "status.waiting_batch": "Đang chờ tải xong {done}/{total} mục để ghép nối...",
      "status.waiting_batch_error": "Có {failed}/{total} mục lỗi — thử lại hoặc bấm Tiếp tục để ghép {done} mục xong.",
      "status.merge_preparing": "Đang chuẩn bị ghép nối {count} tệp...",
      "status.merge_norm_audio": "Đang chuẩn hoá âm thanh {idx}/{total}...",
      "status.merge_norm_video": "Đang chuẩn hoá video {idx}/{total}...",
      "status.merge_done": "Đã ghép nối xong {count} tệp!",
      "status.merge_done_deleted": "Đã ghép xong {count} tệp & xoá {deleted} file lẻ!",
      "status.merged_source_deleted": "Đã ghép nối & xoá file lẻ",
      "status.speeding": "Đang đổi tốc độ {speed}x ({pct}%)",
      "status.speeding_open": "Đang đổi tốc độ {speed}x...",
      "status.compat_h264": "Đang chuyển mã H.264 tương thích QuickTime ({pct}%)",
      "status.compat_h264_open": "Đang chuyển mã H.264 tương thích QuickTime...",
      "status.converting_gif": "Đang kết xuất ảnh động GIF ({pct}%)",
      "status.converting_gif_open": "Đang kết xuất ảnh động GIF...",
      "speed.title": "Tốc độ video & Phím tắt",
      "speed.enable": "Bật chỉnh tốc độ phát",
      "speed.enableDesc": "Tăng giảm tốc độ video/audio vượt 2x trên mọi trang",
      "speed.showBadge": "Hiện nhãn tốc độ",
      "speed.badgeDesc": "Hiển thị nhãn nhỏ góc trên video",
      "speed.hotkeys": "Phím tắt nhanh",
      "speed.hotkeysDesc": "Điều chỉnh nhanh khi xem (tự tắt khi đang gõ chữ)",
      "speed.preferred": "Tốc độ ưa thích (G)",
      "speed.step": "Bước nhảy tốc độ",
      "speed.remember": "Nhớ theo trang web",
      "speed.rememberDesc": "Tự nhớ và áp dụng tốc độ riêng cho từng tên miền",
      "speed.rememberShort": "Nhớ từng trang",
      "speed.hold": "Giữ phím {key} tua {rate}x",
      "speed.holdDesc": "Giữ phím để tăng tốc tạm, thả ra tự về tốc độ cũ",
      "speed.holdShort": "Giữ {key} ({rate}x)",
      "speed.holdRate": "Tốc độ khi giữ phím",
      "speed.applyDownload": "Tải về ở tốc độ {speed}x",
      "speed.applyDownloadShort": "Tải ở {speed}x",
      "speed.hotkeyLegend": "S/D ±bước · R 1x · G Ưa thích · Giữ {key} {rate}x · Z/X ±10s · V Nhãn",
      "speed.hotkeyLegendNoHold": "S/D ±bước · R 1x · G Ưa thích · Z/X ±10s · V Nhãn",
      "speed.reset": "Đặt lại",
      "speed.current": "Tốc độ đang phát",
      "speed.downloadSpeed": "Tốc độ tệp tải",
      "speed.normal": "1.0x (Gốc)",
      "speed.hideSite": "Ẩn trang này",
      "speed.siteDisable": "Tắt tốc độ trang này",
      "speed.siteEnable": "Bật tốc độ trang này",
      "speed.siteToggle": "Tốc độ trên trang này",
      "speed.widgetToggle": "Nút nổi trên trang này",
      "speed.manager": "Mở rộng",
      "speed.themeLight": "Sáng",
      "speed.themeDark": "Tối",
      "badge.reset": "Đặt lại",
      "badge.slower": "Giảm tốc độ phát",
      "badge.faster": "Tăng tốc độ phát",
      "badge.resetTitle": "Đặt lại tốc độ 1x",
      "clip.setA": "Đặt A (hiện tại)",
      "clip.setB": "Đặt B (hiện tại)",
      "clip.loop": "Lặp A–B",
      "clip.loopActive": "Đang lặp",
      "clip.stepBack": "-1f",
      "clip.stepForward": "+1f",
      "clip.stepBackTitle": "Lùi 1 khung hình",
      "clip.stepForwardTitle": "Tiến 1 khung hình",
      "clip.noPlayer": "Không tìm thấy trình phát video.",
      "clip.badRange": "Điểm B phải lớn hơn điểm A.",
      "tools.title": "Công cụ Video",
      "tools.shot": "Chụp",
      "tools.shotTitle": "Chụp khung hình gốc",
      "tools.pip": "PiP",
      "tools.pipTitle": "Bật/tắt Picture-in-Picture",
      "tools.rotate": "Xoay",
      "tools.rotateTitle": "Xoay video 90°",
      "tools.flip": "Lật",
      "tools.flipTitle": "Lật gương ngang",
      "tools.reset": "Đặt lại",
      "tools.resetTitle": "Khôi phục góc quay",
      "toast.shotCopied": "Đã chép ảnh khung hình vào clipboard!",
      "toast.shotSaved": "Đã lưu ảnh khung hình (PNG)!",
      "toast.shotDrm": "Không thể chụp: video bị bảo vệ bản quyền (DRM/CORS).",
      "toast.noVideoFrame": "Chưa có khung hình video sẵn sàng để chụp.",
      "toast.pipBlocked": "Video này không hỗ trợ Picture-in-Picture.",
      "audio.boost": "Kích âm lượng",
      "audio.voiceEq": "Lọc giọng nói",
      "audio.voiceEqTitle": "Làm rõ tiếng nói (lọc ù trầm, giảm đục âm và tăng độ sáng giọng đọc)",
      "audio.reset": "Đặt lại âm lượng gốc (100%)",
      "toast.boostCors": "Không thể kích âm: luồng media khác tên miền chặn Web Audio (CORS).",
      "clip.addSegment": "+ Đoạn",
      "clip.addSegmentTitle": "Thêm khoảng A–B hiện tại vào danh sách cắt nhiều đoạn",
      "clip.removeSegment": "Xóa đoạn cắt",
      "clip.mergeClips": "Ghép các đoạn thành 1 file highlight",
      "clip.countChip": "{count} đoạn",
      "toast.clipNeedEnd": "Hãy nhập đủ thời điểm bắt đầu và kết thúc trước khi thêm đoạn cắt.",
      "toast.clipMax": "Tối đa 25 đoạn cắt cho mỗi lượt tải.",
      "status.merging_clips": "Đang ghép {count} đoạn highlight...",
      "status.clipping_multi": "Đang cắt đoạn {cur}/{tot} ({pct}%)",
      "action.sidePanel": "Mở Side Panel",
      "action.popout": "Mở cửa sổ lớn",
      "action.stopSaveLive": "Dừng & Lưu",
      "action.stopSaveLiveTitle": "Dừng ghi Live an toàn và lưu thành file MP4",
      "action.downloadAnyway": "Vẫn tải",
      "action.addRule": "+ Thêm quy tắc",
      "action.removeRule": "Xóa quy tắc",
      "toast.dupCompleted": "Đã tải trước đó ({file}).",
      "toast.dupActive": "Tác vụ này đang trong hàng đợi hoặc đang tải.",
      "toast.liveStopping": "Đang dừng ghi Live và chốt file MP4...",
      "toast.ruleInvalid": "Hãy nhập đủ tên miền (vd: tiktok.com) và tên thư mục.",
      "toast.ruleLimit": "Tối đa 30 quy tắc thư mục.",
      "set.groupProductivity": "Tự động hóa, Định tuyến & Xử lý Âm thanh",
      "set.duplicateGuard": "Cảnh báo trước khi tải trùng lặp",
      "set.duplicateGuardDesc": "Phát hiện link đã tải xong hoặc đang chạy kèm nút Mở file / Vẫn tải",
      "set.smartRouting": "Tự chia thư mục thông minh theo trang",
      "set.smartRoutingDesc": "Tự lưu vào thư mục YouTube, TikTok, Shorts... hoặc quy tắc tên miền",
      "set.folderRules": "Quy tắc thư mục theo tên miền",
      "set.folderRulesHint": "Ví dụ: vtvgo.vn -> VTV, khoa-hoc.vn -> HocTap",
      "set.ruleDomainPh": "Tên miền (vd: tiktok.com)",
      "set.ruleSubdirPh": "Tên thư mục con",
      "set.loudnorm": "Chuẩn hóa âm lượng (-14 LUFS)",
      "set.loudnormDesc": "Cân bằng âm lượng video/podcast theo chuẩn phát YouTube/AE",
      "set.trimSilence": "Cắt khoảng lặng đầu/cuối",
      "set.trimSilenceDesc": "Tự động cắt bỏ khoảng lặng thừa đầu/cuối vẫn giữ chuẩn đồng bộ hình tiếng",
      "status.recording_live": "Đang ghi hình trực tiếp (Live)...",
      "status.recording_live_time": "Đang ghi Live {cur} ({size})",
      "status.stopping_live": "Đang chốt và lưu video Live...",
      "status.audio_loudnorm": "Đang chuẩn hóa âm lượng (-14 LUFS, {pct}%)...",
      "status.audio_loudnorm_open": "Đang chuẩn hóa âm lượng (-14 LUFS)...",
      "status.audio_trim_silence": "Đang cắt khoảng lặng ({pct}%)...",
      "status.audio_trim_silence_open": "Đang cắt khoảng lặng...",
      "status.audio_postprocess": "Đang xử lý âm thanh ({pct}%)...",
      "status.audio_postprocess_open": "Đang xử lý âm thanh...",
      "status.ai_subtitles_extract": "Đang tách âm thanh 16kHz cho AI...",
      "status.ai_subtitles_loading": "Đang tải mô hình Whisper ({model})...",
      "status.ai_subtitles": "Đang tạo phụ đề AI ({pct}%)",
      "status.ai_subtitles_open": "Đang tạo phụ đề AI...",
      "action.aiSubs": "Phụ đề AI",
      "action.aiSubsTitle": "Tạo phụ đề .srt ngoại tuyến bằng AI Whisper",
      "action.copyCmd": "Chép lệnh cài",
      "health.whisper": "AI Whisper",
      "health.whisperReady": "Sẵn sàng ({backend})",
      "health.whisperMissing": "Chưa cài đặt",
      "set.autoAiSubs": "Tự động tạo phụ đề AI (.srt)",
      "set.autoAiSubsDesc": "Tự chạy Whisper cục bộ sau khi tải (tự khớp tốc độ tua)",
      "set.whisperModel": "Mô hình AI phụ đề",
      "set.whisperModelTiny": "tiny (~75 MB · Nhanh nhất)",
      "set.whisperModelBase": "base (~140 MB · Nhanh)",
      "set.whisperModelSmall": "small (~460 MB · Cân bằng)",
      "set.whisperModelMedium": "medium (~1.5 GB · Chuẩn cao)",
      "set.whisperModelLarge": "large-v3-turbo (Chất lượng cao nhất)",
      "set.whisperLang": "Ngôn ngữ AI phụ đề",
      "set.whisperLangAuto": "Tự động nhận diện",
      "set.whisperLangVi": "Tiếng Việt (vi)",
      "set.whisperLangEn": "Tiếng Anh (en)",
      "set.whisperLangJa": "Tiếng Nhật (ja)",
      "set.whisperLangKo": "Tiếng Hàn (ko)",
      "set.whisperLangZh": "Tiếng Trung (zh)",
      "toast.aiSubsStarted": "Đã bắt đầu tạo phụ đề AI ngoại tuyến!",
      "toast.aiSubsMissing": "Chưa cài AI Whisper cục bộ. Chạy lệnh: {cmd}",
      "toast.cmdCopied": "Đã chép lệnh cài đặt vào clipboard!",
      "toast.aiSubsErr": "Không thể bắt đầu tạo phụ đề AI.",
    },
  };

  function getTheme() {
    return currentTheme;
  }

  function getLocale() {
    return currentLocale;
  }

  function formatString(template, vars) {
    if (!vars) return template;
    return String(template).replace(/\{(\w+)\}/g, (_, k) => (vars[k] !== undefined && vars[k] !== null ? String(vars[k]) : ""));
  }

  function t(key, vars) {
    const pack = DICT[currentLocale] || DICT.en;
    const raw = pack[key] !== undefined ? pack[key] : DICT.en[key] !== undefined ? DICT.en[key] : key;
    return formatString(raw, vars);
  }

  const QUEUED_CODES = new Set(["queued", "waiting_batch", "merge_preparing"]);
  const COMPLETED_CODES = new Set([
    "done",
    "already_exists",
    "merge_done",
    "merge_done_deleted",
    "merged_source_deleted",
  ]);
  const PAUSED_CODES = new Set(["paused", "paused_restart", "waiting_batch_error"]);
  const FAILED_CODES = new Set([
    "failed",
    "failed_no_output",
    "merge_skip_exists",
    "failed_merge_save",
    "failed_merge_rc",
  ]);

  const HOST_MSG_VI_TO_EN = new Map([
    ["Trang này chưa có danh sách phát trực tiếp — hãy bấm Play hoặc cuộn trang để extension bắt đủ các tập/bài nhạc rồi mở lại Playlist.", "No direct playlist detected on this page yet — press Play or scroll so the extension captures tracks/episodes, then reopen Playlist."],
    ["Trang này không hỗ trợ quét định dạng trực tiếp từ URL trang — hãy phát video/nhạc rồi bấm lại Formats hoặc tải ở mục Media phát hiện được.", "This page does not support probing formats directly from its page URL — play the video/audio then reopen Formats, or download from Detected media."],
    ["URL không hợp lệ.", "Invalid URL."],
    ["Chỉ hỗ trợ liên kết HTTP/HTTPS hợp lệ.", "Only valid HTTP/HTTPS URLs are supported."],
    ["Giới hạn tốc độ không hợp lệ (ví dụ: 500K, 2M, hoặc để trống).", "Invalid speed limit (e.g. 500K, 2M, or leave blank)."],
    ["Ngôn ngữ Whisper không hợp lệ.", "Invalid Whisper language."],
    ["Ngôn ngữ Whisper không hợp lệ (hỗ trợ auto, vi, en, ja, ko, zh hoặc mã ISO 2-3 ký tự).", "Invalid Whisper language (supports auto, vi, en, ja, ko, zh, or a 2–3 letter ISO code)."],
    ["Thời gian kết thúc phải lớn hơn thời gian bắt đầu.", "End time must be after start time."],
    ["Tối đa 25 đoạn cắt cho mỗi lượt tải.", "Maximum 25 clip segments per download."],
    ["Định dạng thời gian đoạn cắt không hợp lệ.", "Invalid clip time format."],
    ["Định dạng đoạn cắt không hợp lệ.", "Invalid clip segment format."],
    ["Các đoạn cắt trước đoạn cuối phải có thời điểm kết thúc cụ thể.", "All segments before the last one must include an explicit end time."],
    ["Chưa tìm thấy yt-dlp trên máy.", "yt-dlp not found on this machine."],
    ["Chưa tìm thấy yt-dlp.", "yt-dlp not found."],
    ["Không thể phân tích liên kết.", "Could not inspect this URL."],
    ["Probe thất bại", "Probe failed."],
    ["Không thể nhúng phụ đề vào video.", "Could not embed subtitles into the video."],
    ["Không thể nhúng phụ đề AI vào video.", "Could not embed AI subtitles into the video."],
    ["Chưa cài đặt công cụ nhận diện giọng nói (Whisper).", "Local speech-to-text engine (Whisper) is not installed."],
    ["Cần ffmpeg để tách âm thanh cho phụ đề AI.", "ffmpeg is required to extract audio for AI subtitles."],
    ["Chưa tìm thấy ffmpeg để tách âm thanh cho AI.", "ffmpeg not found to extract audio for AI subtitles."],
    ["Chưa tìm thấy ffmpeg — cần ffmpeg để tách âm thanh tạo phụ đề AI.", "ffmpeg not found — ffmpeg is required to extract audio for AI subtitles."],
    ["Không tìm thấy tệp media nguồn.", "Source media file not found."],
    ["Tệp media này không có luồng âm thanh để tạo phụ đề AI.", "This media file has no audio stream for AI subtitles."],
    ["Không tìm thấy trình chạy faster-whisper.", "faster-whisper runner not found."],
    ["Không tìm thấy trình chạy mlx-whisper.", "mlx-whisper runner not found."],
    ["Không tìm thấy trình chạy openai-whisper.", "openai-whisper runner not found."],
    ["Không tìm thấy mô hình ggml cho whisper.cpp.", "ggml model file for whisper.cpp not found."],
    ["Whisper hoàn tất nhưng không tạo ra tệp .srt.", "Whisper finished without producing an .srt file."],
    ["Đường dẫn tệp media không hợp lệ hoặc không còn tồn tại.", "Media file path is invalid or no longer exists."],
    ["Đường dẫn tệp media đã thay đổi hoặc không hợp lệ.", "Media file path changed or is invalid."],
    ["Không thể tạo phụ đề AI.", "Could not generate AI subtitles."],
    ["Không thể xử lý tệp đầu ra.", "Could not finalize the output file."],
    ["Không tìm thấy tệp đầu ra sau khi tải.", "Output file not found after download."],
    ["Thiếu công cụ ffmpeg để tạo ảnh động GIF.", "ffmpeg is required to render an animated GIF."],
    ["Không tìm thấy tệp video nguồn để tạo GIF.", "Source video file not found for GIF conversion."],
    ["Không tìm thấy tệp media để xử lý âm thanh.", "Media file not found for audio post-processing."],
    ["Thiếu công cụ ffmpeg để ghép các đoạn highlight.", "ffmpeg is required to merge highlight clips."],
    ["Không tìm thấy đủ đoạn cắt để ghép highlight.", "Not enough clip segments found to merge highlight."],
    ["Tệp highlight sau khi ghép bị rỗng.", "Merged highlight file is empty."],
    ["Thiếu công cụ ffmpeg để ghép nối tệp.", "ffmpeg is required to merge files."],
    ["Không có tệp hợp lệ nào để ghép nối.", "No valid files available to merge."],
    ["Không lưu được tệp sau khi ghép nối.", "Could not save the merged output file."],
    ["Không có tệp nào tải thành công để ghép nối.", "No downloaded files succeeded for merging."],
    ["Danh sách liên kết trống.", "URL list is empty."],
    ["Thiếu job_id.", "Missing job_id."],
    ["Không tìm thấy tác vụ.", "Task not found."],
    ["Tác vụ đang chạy ở tiến trình host khác.", "Task is running in another host process."],
    ["Chưa có tệp nào tải hoàn tất để ghép nối.", "No completed files are ready to merge yet."],
    ["Chỉ có thể dừng & lưu khi tác vụ đang ghi trực tiếp.", "Stop & Save is only available while a live recording is active."],
    ["Liên kết trả về trang HTML thay vì tệp media (có thể cần đăng nhập hoặc link đã hết hạn).", "URL returned an HTML page instead of a media file (login may be required or the link expired)."],
    ["YouTube chưa mở khóa link trực tiếp cho IDM (HTTP 403). Hãy thử lại hoặc dùng nút Tải nhanh (yt-dlp + aria2c).", "YouTube blocked direct IDM access (HTTP 403). Retry or use the Download button (yt-dlp + aria2c)."],
    ["Không tìm thấy IDMan.exe trong thư mục cài đặt Internet Download Manager.", "IDMan.exe not found in the Internet Download Manager folder."],
    ["Luồng bắt được trên trang là HLS/DASH (.m3u8/.mpd), IDM không tải trực tiếp được. Hãy dùng nút Tải (yt-dlp).", "Captured stream is HLS/DASH (.m3u8/.mpd), which IDM cannot download directly. Use the Download button (yt-dlp)."],
    ["Không tìm thấy luồng video có tiếng trên trang để gửi IDM (chỉ phát hiện luồng âm thanh — hãy chọn Audio hoặc nút Tải).", "No progressive video+audio stream found for IDM (audio-only stream detected — choose Audio or Download)."],
    ["Không tìm thấy luồng âm thanh trực tiếp trên trang để gửi IDM.", "No direct audio stream found on this page to send to IDM."],
    ["Không lấy được link trực tiếp cho IDM.", "Could not resolve a direct link for IDM."],
    ["Resolve link IDM thất bại", "Failed to resolve direct link for IDM."],
    ["Định dạng này là luồng phân mảnh (HLS/m3u8), IDM không tải trực tiếp được. Hãy dùng nút Tải (yt-dlp + aria2c).", "This format is a segmented stream (HLS/m3u8) that IDM cannot download directly. Use Download (yt-dlp + aria2c)."],
    ["Luồng này chỉ có hình (không có tiếng). Để tự ghép hình+tiếng 1080p/4K, hãy dùng nút Tải yt-dlp + aria2c.", "This stream is video-only (no audio). To merge 1080p/4K video + audio, use Download (yt-dlp + aria2c)."],
    ["Không tìm thấy tệp đã tải trên ổ đĩa.", "Downloaded file not found on disk."],
    ["Tệp tải xuống chưa hoàn tất để mở.", "Download is not completed yet."],
    ["Tệp tải xuống chưa hoàn tất để chép vào clipboard.", "Download must complete before copying to clipboard."],
    ["Mã tác vụ (job_id) không hợp lệ.", "Invalid job_id."],
    ["Không tìm thấy tệp đã tải để mở.", "Downloaded file not found to open."],
    ["Không tìm thấy tệp đã tải để chép vào clipboard.", "Downloaded file not found to copy to clipboard."],
    ["Đường dẫn tệp không hợp lệ hoặc tệp đã bị di chuyển.", "File path is invalid or the file was moved."],
    ["Đường dẫn tệp không hợp lệ hoặc tệp không tồn tại.", "File path is invalid or the file does not exist."],
    ["Không tìm thấy công cụ osascript trên macOS.", "osascript not found on macOS."],
    ["Không tìm thấy PowerShell để chép tệp vào clipboard Windows.", "PowerShell not found to copy file to Windows clipboard."],
    ["Thiếu công cụ clipboard Linux: hãy cài 'wl-clipboard' (Wayland) hoặc 'xclip' (X11).", "Linux clipboard tool missing: install 'wl-clipboard' (Wayland) or 'xclip' (X11)."],
    ["Không mở được hộp thoại chọn thư mục.", "Could not open folder picker dialog."],
    ["Hộp thoại chọn thư mục đang mở, vui lòng kiểm tra cửa sổ.", "Folder picker dialog is already open — check your desktop windows."],
    ["Không thể trích xuất ảnh thu nhỏ (thumbnail) từ liên kết này.", "Could not extract a thumbnail from this URL."],
    ["Tác vụ chưa hoàn tất để tạo phụ đề AI.", "Download must complete before generating AI subtitles."],
    ["Không tìm thấy tệp media của tác vụ.", "Media file for this task was not found."],
    ["Thiếu đường dẫn tệp media để tạo phụ đề AI.", "Missing media file path for AI subtitles."],
    ["Mô hình Whisper không hợp lệ.", "Invalid Whisper model."],
    ["Hoàn tất kiểm tra cập nhật.", "Update check complete."],
    ["Dữ liệu cài đặt không hợp lệ.", "Invalid settings payload."],
    ["Chính sách trùng tên không hợp lệ.", "Invalid file conflict policy."],
    ["Preset mặc định không hợp lệ.", "Invalid default preset."],
    ["Định dạng tên tệp không hợp lệ.", "Invalid filename template."],
    ["Chế độ SponsorBlock không hợp lệ.", "Invalid SponsorBlock mode."],
    ["ffmpeg (ghép nối)", "ffmpeg (merge)"],
  ]);

  const HOST_MSG_PATTERNS_VI_TO_EN = [
    [/^Thời gian bắt đầu không hợp lệ: '([^']*)' \(dùng SS, MM:SS hoặc HH:MM:SS\)\.$/, "Invalid start time: '$1' (use SS, MM:SS, or HH:MM:SS)."],
    [/^Thời gian kết thúc không hợp lệ: '([^']*)' \(dùng SS, MM:SS hoặc HH:MM:SS\)\.$/, "Invalid end time: '$1' (use SS, MM:SS, or HH:MM:SS)."],
    [/^Đoạn cắt không hợp lệ: '([^']*)'\.$/, "Invalid clip segment: '$1'."],
    [/^Không thể căn chỉnh thời gian phụ đề: (.+)$/, "Could not align subtitle timestamps: $1"],
    [/^Không thể căn chỉnh cắt khoảng lặng phụ đề: (.+)$/, "Could not shift subtitles after silence trim: $1"],
    [/^Backend Whisper không được hỗ trợ: (.+)$/, "Unsupported Whisper backend: $1"],
    [/^Ghép các đoạn highlight thất bại \(mã ([^)]+)\)\.$/, "Merging highlight clips failed (code $1)."],
    [/^Ghép nối ffmpeg thất bại \(mã ([^)]+)\)\. Các file lẻ được giữ nguyên\.$/, "ffmpeg merge failed (code $1). Individual files were kept."],
    [/^Thiếu (\d+) tệp nguồn trong danh sách — tạm dừng ghép nối để giữ nguyên các file đã tải\.$/, "Missing $1 source file(s) — paused merge to keep downloaded files intact."],
    [/^Tệp đích '([^']*)' đã tồn tại \(chính sách Bỏ qua\) — giữ nguyên các file lẻ\.$/, "Target file '$1' already exists (Skip policy) — individual files were kept."],
    [/^Liên kết trả về HTTP (\d+): (.+)$/, "URL returned HTTP $1: $2"],
    [/^Không kiểm tra được liên kết trước khi gửi IDM: (.+)$/, "Could not verify URL before sending to IDM: $1"],
    [/^IDM nhận luồng gộp sẵn (\d+)p có tiếng \(giới hạn YouTube cho 1 link đơn\)\. Muốn 1080p\/4K có tiếng hãy dùng yt-dlp \+ aria2c\.$/, "IDM received a combined $1p progressive stream (YouTube single-link limit). Use yt-dlp + aria2c for 1080p/4K with audio."],
    [/^Không thể chép tệp vào clipboard (macOS|Windows|Linux): (.+)$/, "Could not copy file to $1 clipboard: $2"],
    [/^Thư mục tải xuống không thể ghi: (.+)$/, "Download directory is not writable: $1"],
    [/^Không hỗ trợ tạo phụ đề AI cho định dạng tệp \(([^)]+)\)\.$/, "AI subtitles are not supported for this file type ($1)."],
    [/^yt-dlp -U thất bại \(mã lỗi ([^)]+)\)\.$/, "yt-dlp -U failed (exit code $1)."],
    [/^Không thể ghi cấu hình xuống đĩa: (.+)$/, "Could not write settings to disk: $1"],
    [/^aria2c \((\d+) luồng\)$/, "aria2c ($1 conns)"],
    [/^🔗 Ghép nối: (.+) \((\d+) mục\)$/, "🔗 Merge: $1 ($2 items)"],
  ];

  function translateHostMessage(raw) {
    if (raw === null || raw === undefined) return "";
    const text = String(raw);
    if (!text || currentLocale === "vi") return text;
    const trimmed = text.trim();
    const exact = HOST_MSG_VI_TO_EN.get(trimmed);
    if (exact) return exact;
    for (const [re, repl] of HOST_MSG_PATTERNS_VI_TO_EN) {
      if (re.test(trimmed)) return trimmed.replace(re, repl);
    }
    return text;
  }

  function formatJobStatus(job) {
    if (!job || typeof job !== "object") return "";
    const code = job.status_code;
    const args = job.status_args || {};
    const localizedArgs = args.err ? { ...args, err: translateHostMessage(args.err) } : args;
    const pct = Number(job.progress || 0).toFixed(1);
    const st = job.status;
    // Never render an incompatible status_code for any top-level status
    if (st === "paused" && (!code || !PAUSED_CODES.has(code))) {
      return t("status.paused", { pct });
    }
    if (st === "cancelled" && code !== "cancelled") {
      return t("status.cancelled");
    }
    if (st === "failed" && (!code || !FAILED_CODES.has(code))) {
      return t("status.failed", { err: translateHostMessage(job.error || "") });
    }
    if (st === "completed" && (!code || !COMPLETED_CODES.has(code))) {
      return t("status.done");
    }
    if (st === "queued" && (!code || !QUEUED_CODES.has(code))) {
      return t("status.queued");
    }
    if (
      st === "running" &&
      code &&
      (PAUSED_CODES.has(code) ||
        FAILED_CODES.has(code) ||
        COMPLETED_CODES.has(code) ||
        code === "cancelled" ||
        code === "queued" ||
        code === "waiting_batch")
    ) {
      return t("status.downloading", { pct });
    }
    if (code === "converting_gif") {
      return t("status.converting_gif", { pct: args.pct ?? pct });
    }
    if (code === "converting_gif_open") {
      return t("status.converting_gif_open");
    }
    if (code === "recording_live") {
      return t("status.recording_live");
    }
    if (code === "recording_live_time") {
      if (!args.cur && !args.size) return t("status.recording_live");
      return t("status.recording_live_time", {
        ...args,
        cur: args.cur ?? "00:00",
        size: args.size ?? "--",
        pct: args.pct ?? pct,
      });
    }
    if (code === "stopping_live") {
      return t("status.stopping_live");
    }
    if (
      code === "audio_loudnorm" ||
      code === "audio_trim_silence" ||
      code === "audio_postprocess"
    ) {
      return t(`status.${code}`, { ...args, pct: args.pct ?? pct });
    }
    if (
      code === "audio_loudnorm_open" ||
      code === "audio_trim_silence_open" ||
      code === "audio_postprocess_open"
    ) {
      return t(`status.${code}`);
    }
    if (code === "ai_subtitles_extract") {
      return t("status.ai_subtitles_extract");
    }
    if (code === "ai_subtitles_loading") {
      return t("status.ai_subtitles_loading", { ...args, model: args.model ?? "small" });
    }
    if (code === "ai_subtitles") {
      return t("status.ai_subtitles", { ...args, pct: args.pct ?? pct });
    }
    if (code === "ai_subtitles_open") {
      return t("status.ai_subtitles_open");
    }
    if (code && (DICT[currentLocale]?.[`status.${code}`] || DICT.en[`status.${code}`])) {
      return t(`status.${code}`, { ...localizedArgs, pct: args.pct ?? pct });
    }
    const stage = job.stage;
    if (stage === "extracting") return t("status.extracting");
    if (stage === "recording_live") return t("status.recording_live");
    if (stage === "stopping_live") return t("status.stopping_live");
    if (stage === "audio_loudnorm") return t("status.audio_loudnorm_open");
    if (stage === "audio_trim_silence") return t("status.audio_trim_silence_open");
    if (stage === "audio_postprocess") return t("status.audio_postprocess_open");
    if (stage === "ai_subtitles_extract") return t("status.ai_subtitles_extract");
    if (stage === "ai_subtitles_loading") return t("status.ai_subtitles_loading", { model: args.model ?? "small" });
    if (stage === "ai_subtitles") return t("status.ai_subtitles_open");
    if (stage === "clipping") return t("status.clipping_open", { cur: `${pct}%` });
    if (stage === "merging_clips") return t("status.merging_clips", { count: args.count ?? "?" });
    if (stage === "merging") return t("status.merging");
    if (stage === "converting") return t("status.converting");
    if (stage === "converting_gif") return t("status.converting_gif_open");
    if (stage === "postprocessing") return t("status.postprocessing");
    if (stage === "waiting_batch") return t("status.waiting_batch", { done: 0, total: "?" });
    if (stage === "done" || st === "completed") return t("status.done");
    if (st === "paused") return t("status.paused", { pct });
    if (st === "cancelled") return t("status.cancelled");
    if (st === "failed") return t("status.failed", { err: translateHostMessage(job.error || "") });
    if (st === "queued") return t("status.queued");
    if (st === "running") return t("status.downloading", { pct });
    return String(job.status_text || st || "");
  }

  function applyDocumentPrefs(doc) {
    const d = doc || (typeof document !== "undefined" ? document : null);
    if (!d || !d.documentElement) return;
    d.documentElement.dataset.theme = currentTheme;
    d.documentElement.style.colorScheme = currentTheme;
    d.documentElement.lang = currentLocale;
  }

  function renderThemeIcon(theme) {
    // Show moon in light mode (click for dark) and sun in dark mode (click for light)
    return (theme || currentTheme) === "dark" ? icon("sun", 14) : icon("moon", 14);
  }

  function getShadowThemeCss() {
    return `
      .wb-root,
      .wb-root[data-theme="light"] {
        color-scheme: light;
        --bg-canvas: #F3F6FB;
        --bg-surface: #FFFFFF;
        --bg-subtle: #EBF0F7;
        --bg-hover: #E2E8F0;
        --text-primary: #142238;
        --text-secondary: #475569;
        --text-muted: #526277;
        --border-divider: #CBD5E1;
        --border-control: #7588A3;
        --accent: #234DCF;
        --accent-hover: #1B3FA8;
        --on-accent: #FFFFFF;
        --accent-soft: rgba(35,77,207,0.10);
        --idm: #0E7490;
        --idm-soft: rgba(14,116,144,0.11);
        --idm-text: #0E7490;
        --success: #14643D;
        --success-soft: rgba(20,100,61,0.12);
        --warning: #854D0E;
        --warning-soft: rgba(133,77,14,0.12);
        --danger: #A42633;
        --danger-soft: rgba(164,38,51,0.12);
        --focus-ring: #1D4ED8;
        --shadow-popover: 0 12px 30px rgba(15,23,42,0.16);
      }
      .wb-root[data-theme="dark"] {
        color-scheme: dark;
        --bg-canvas: #101827;
        --bg-surface: #19243A;
        --bg-subtle: #141E30;
        --bg-hover: #24334F;
        --text-primary: #F1F5F9;
        --text-secondary: #BBC9DD;
        --text-muted: #8FA3BF;
        --border-divider: #2A3852;
        --border-control: #5C7296;
        --accent: #A9C1FF;
        --accent-hover: #C2D4FF;
        --on-accent: #102049;
        --accent-soft: rgba(169,193,255,0.14);
        --idm: #38BDF8;
        --idm-soft: rgba(56,189,248,0.14);
        --idm-text: #7DD3FC;
        --success: #85E1AA;
        --success-soft: rgba(133,225,170,0.14);
        --warning: #FACC74;
        --warning-soft: rgba(250,204,116,0.14);
        --danger: #FDA4AF;
        --danger-soft: rgba(253,164,175,0.14);
        --focus-ring: #A9C1FF;
        --shadow-popover: 0 14px 36px rgba(0,0,0,0.52);
      }
      .tabular { font-variant-numeric: tabular-nums; }
    `;
  }

  function notify() {
    if (isExtensionDocument()) applyDocumentPrefs();
    for (const fn of listeners) {
      try {
        fn({ theme: currentTheme, locale: currentLocale });
      } catch (_) {}
    }
  }

  function isExtensionDocument() {
    try {
      return typeof location !== "undefined" && location.protocol === "chrome-extension:";
    } catch (_) {
      return false;
    }
  }

  function subscribe(fn) {
    if (typeof fn === "function") listeners.add(fn);
    return () => listeners.delete(fn);
  }

  function getStorageArea() {
    try {
      if (typeof chrome !== "undefined" && chrome.storage?.sync) return chrome.storage.sync;
      if (typeof chrome !== "undefined" && chrome.storage?.local) return chrome.storage.local;
    } catch (_) {}
    return null;
  }

  function savePrefs(patch) {
    const area = getStorageArea();
    if (!area) return Promise.resolve();
    return new Promise((resolve) => {
      try {
        area.set(patch, () => {
          if (chrome.runtime?.lastError && chrome.storage?.local && area !== chrome.storage.local) {
            chrome.storage.local.set(patch, () => resolve());
          } else {
            resolve();
          }
        });
      } catch (_) {
        resolve();
      }
    });
  }

  function consumeEcho(queue, val) {
    const idx = queue.findIndex((e) => e.val === val);
    if (idx === -1) return false;
    queue.splice(0, idx + 1);
    return true;
  }

  function setTheme(next) {
    const val = VALID_THEMES.has(next) ? next : detectSystemTheme();
    const prevVal = currentTheme;
    themeChangedDuringLoad = true;
    const entry = !finalized || val !== prevVal ? { val } : null;
    if (entry) pendingThemeEchoes.push(entry);
    currentTheme = val;
    notify();
    return savePrefs({ [STORAGE_THEME_KEY]: val }).finally(() => {
      if (entry && typeof setTimeout === "function") {
        setTimeout(() => {
          const i = pendingThemeEchoes.indexOf(entry);
          if (i !== -1) pendingThemeEchoes.splice(i, 1);
        }, 3000);
      }
    });
  }

  function setLocale(next) {
    const val = VALID_LOCALES.has(next) ? next : "en";
    const prevVal = currentLocale;
    localeChangedDuringLoad = true;
    const entry = !finalized || val !== prevVal ? { val } : null;
    if (entry) pendingLocaleEchoes.push(entry);
    currentLocale = val;
    notify();
    return savePrefs({ [STORAGE_LOCALE_KEY]: val }).finally(() => {
      if (entry && typeof setTimeout === "function") {
        setTimeout(() => {
          const i = pendingLocaleEchoes.indexOf(entry);
          if (i !== -1) pendingLocaleEchoes.splice(i, 1);
        }, 3000);
      }
    });
  }

  function getSpeedPrefs() {
    return { ...currentSpeedPrefs };
  }

  function normalizeSpeedPrefsObj(raw) {
    const next = { ...DEFAULT_SPEED_PREFS, ...(raw && typeof raw === "object" ? raw : {}) };
    next.enabled = next.enabled !== false;
    next.showBadge = Boolean(next.showBadge);
    next.hotkeysEnabled = next.hotkeysEnabled !== false;
    next.remember = Boolean(next.remember);
    const step = Number(next.step);
    next.step = Number.isFinite(step) && step > 0 ? Math.round(Math.min(2, step) * 100) / 100 : 0.1;
    const pref = Number(next.preferred);
    next.preferred = Number.isFinite(pref) ? Math.round(Math.min(16, Math.max(0.25, pref)) * 100) / 100 : 1.5;
    const last = Number(next.lastSpeed);
    next.lastSpeed = Number.isFinite(last) ? Math.round(Math.min(16, Math.max(0.25, last)) * 100) / 100 : 1.0;
    const rawDomains = raw && raw.domainSpeeds && typeof raw.domainSpeeds === "object" && !Array.isArray(raw.domainSpeeds)
      ? raw.domainSpeeds
      : {};
    const domainEntries = Object.entries(rawDomains)
      .filter(([host, spd]) => typeof host === "string" && host.trim() && Number.isFinite(Number(spd)))
      .slice(-80)
      .map(([host, spd]) => [host.trim().toLowerCase(), Math.round(Math.min(16, Math.max(0.25, Number(spd))) * 100) / 100]);
    next.domainSpeeds = Object.fromEntries(domainEntries);
    next.holdSpeedEnabled = next.holdSpeedEnabled !== false;
    const hk = typeof next.holdKey === "string" ? next.holdKey.trim().toLowerCase() : "h";
    next.holdKey = /^[a-z0-9]$/.test(hk) ? hk : "h";
    const hr = Number(next.holdRate);
    next.holdRate = Number.isFinite(hr) ? Math.round(Math.min(8, Math.max(1.25, hr)) * 100) / 100 : 2.0;
    next.excludedHosts = Array.isArray(next.excludedHosts) ? next.excludedHosts : [];
    return next;
  }

  function notifySpeedPrefs() {
    const snap = getSpeedPrefs();
    for (const fn of speedListeners) {
      try {
        fn(snap);
      } catch (_) {}
    }
  }

  function subscribeSpeedPrefs(fn) {
    if (typeof fn === "function") speedListeners.add(fn);
    return () => speedListeners.delete(fn);
  }

  function clampDownloadSpeed(raw) {
    if (raw === null || raw === undefined || raw === "") return null;
    const val = Number(raw);
    if (!Number.isFinite(val)) return null;
    const clamped = Math.round(Math.min(4.0, Math.max(0.25, val)) * 100) / 100;
    return Math.abs(clamped - 1.0) < 0.005 ? null : clamped;
  }

  function formatSpeedLabel(raw) {
    const val = Number(raw);
    if (!Number.isFinite(val)) return "1";
    return val.toFixed(2).replace(/\.?0+$/, "");
  }

  let speedSaveQueue = Promise.resolve();

  function formatHotkeyLegend(rawPrefs) {
    const sp = normalizeSpeedPrefsObj(rawPrefs || currentSpeedPrefs);
    if (!sp.holdSpeedEnabled) return t("speed.hotkeyLegendNoHold");
    return t("speed.hotkeyLegend", {
      key: String(sp.holdKey || "h").toUpperCase(),
      rate: formatSpeedLabel(sp.holdRate || 2.0),
    });
  }

  function getInstallerHint() {
    const plat = (typeof navigator !== "undefined" && (navigator.userAgentData?.platform || navigator.platform || "")) || "";
    return /win/i.test(plat) ? "install_host.ps1" : "./install_host.sh";
  }

  function supportsIdmDefault() {
    const plat = (typeof navigator !== "undefined" && (navigator.userAgentData?.platform || navigator.platform || navigator.userAgent || "")) || "";
    return /win/i.test(plat);
  }

  function stripNonRouteHash(raw) {
    if (typeof raw !== "string") return "";
    const idx = raw.indexOf("#");
    if (idx < 0) return raw;
    const frag = raw.slice(idx);
    return frag.startsWith("#/") || frag.startsWith("#!") ? raw : raw.slice(0, idx);
  }

  function urlFingerprint(raw) {
    if (typeof raw !== "string") return "";
    const cleaned = stripNonRouteHash(raw.trim());
    if (!cleaned) return "";
    try {
      const bytes = new TextEncoder().encode(cleaned);
      let h = 0xcbf29ce484222325n;
      const prime = 0x100000001b3n;
      const mask = 0xffffffffffffffffn;
      for (let i = 0; i < bytes.length; i++) {
        h ^= BigInt(bytes[i]);
        h = (h * prime) & mask;
      }
      return h.toString(16).padStart(16, "0");
    } catch (_) {
      return "";
    }
  }

  function saveSpeedPrefs(patch) {
    speedChangedDuringLoad = true;
    const run = async () => {
      const area = getStorageArea();
      let base = currentSpeedPrefs;
      if (area) {
        try {
          const stored = await new Promise((resolve) => {
            area.get([SPEED_PREFS_KEY], (res) => resolve(res || {}));
          });
          if (stored?.[SPEED_PREFS_KEY]) base = normalizeSpeedPrefsObj(stored[SPEED_PREFS_KEY]);
        } catch (_) {}
      }
      currentSpeedPrefs = normalizeSpeedPrefsObj({ ...base, ...patch });
      notifySpeedPrefs();
      return savePrefs({ [SPEED_PREFS_KEY]: currentSpeedPrefs });
    };
    const nextOp = speedSaveQueue.then(run, run);
    speedSaveQueue = nextOp.catch(() => {});
    return nextOp;
  }

  function toggleTheme() {
    return setTheme(currentTheme === "dark" ? "light" : "dark");
  }

  function toggleLocale() {
    return setLocale(currentLocale === "en" ? "vi" : "en");
  }

  try {
    if (typeof chrome !== "undefined" && chrome.storage?.onChanged) {
      chrome.storage.onChanged.addListener((changes) => {
        let dirty = false;
        if (changes[STORAGE_THEME_KEY] && VALID_THEMES.has(changes[STORAGE_THEME_KEY].newValue)) {
          const nv = changes[STORAGE_THEME_KEY].newValue;
          const hadPending = pendingThemeEchoes.length > 0;
          const matched = consumeEcho(pendingThemeEchoes, nv);
          if (hadPending && (matched ? pendingThemeEchoes.length > 0 : nv !== currentTheme)) {
            // Delayed echo from an earlier local toggle — keep newer local state
          } else {
            themeChangedDuringLoad = true;
            if (currentTheme !== nv) {
              currentTheme = nv;
              dirty = true;
            }
          }
        }
        if (changes[STORAGE_LOCALE_KEY] && VALID_LOCALES.has(changes[STORAGE_LOCALE_KEY].newValue)) {
          const nv = changes[STORAGE_LOCALE_KEY].newValue;
          const hadPending = pendingLocaleEchoes.length > 0;
          const matched = consumeEcho(pendingLocaleEchoes, nv);
          if (hadPending && (matched ? pendingLocaleEchoes.length > 0 : nv !== currentLocale)) {
            // Delayed echo from an earlier local toggle — keep newer local state
          } else {
            localeChangedDuringLoad = true;
            if (currentLocale !== nv) {
              currentLocale = nv;
              dirty = true;
            }
          }
        }
        if (dirty) notify();
        if (changes[SPEED_PREFS_KEY]) {
          speedChangedDuringLoad = true;
          currentSpeedPrefs = normalizeSpeedPrefsObj(changes[SPEED_PREFS_KEY].newValue);
          notifySpeedPrefs();
        }
      });
    }
  } catch (_) {}

  const readyPromise = new Promise((resolve) => {
    const finalize = () => {
      if (isExtensionDocument() && typeof document !== "undefined") {
        applyDocumentPrefs(document);
        document.documentElement.dataset.uiReady = "1";
      }
      if (!finalized) {
        finalized = true;
        initialized = true;
        resolve({ theme: currentTheme, locale: currentLocale });
      }
    };

    const failSafe = typeof setTimeout === "function" ? setTimeout(finalize, 180) : null;
    const area = getStorageArea();
    if (!area) {
      if (failSafe) clearTimeout(failSafe);
      finalize();
      return;
    }
    try {
      area.get([STORAGE_THEME_KEY, STORAGE_LOCALE_KEY, SPEED_PREFS_KEY], (res) => {
        if (failSafe) clearTimeout(failSafe);
        const wasAlreadyFinalized = finalized;
        const prevTheme = currentTheme;
        const prevLocale = currentLocale;
        const prevSpeedJson = JSON.stringify(currentSpeedPrefs);
        if (!chrome.runtime?.lastError && res) {
          if (!themeChangedDuringLoad && VALID_THEMES.has(res[STORAGE_THEME_KEY])) {
            currentTheme = res[STORAGE_THEME_KEY];
            storageSawTheme = true;
          }
          if (!localeChangedDuringLoad && VALID_LOCALES.has(res[STORAGE_LOCALE_KEY])) {
            currentLocale = res[STORAGE_LOCALE_KEY];
            storageSawLocale = true;
          }
          if (!speedChangedDuringLoad && res[SPEED_PREFS_KEY]) {
            currentSpeedPrefs = normalizeSpeedPrefsObj(res[SPEED_PREFS_KEY]);
          }
        }
        if (!storageSawTheme && !themeChangedDuringLoad) currentTheme = detectSystemTheme();
        if (!storageSawLocale && !localeChangedDuringLoad) currentLocale = "en";
        finalize();
        if (wasAlreadyFinalized && (currentTheme !== prevTheme || currentLocale !== prevLocale)) {
          notify();
        }
        if (wasAlreadyFinalized && JSON.stringify(currentSpeedPrefs) !== prevSpeedJson) {
          notifySpeedPrefs();
        }
      });
    } catch (_) {
      if (failSafe) clearTimeout(failSafe);
      finalize();
    }
  });

  function ready() {
    return readyPromise;
  }

  const api = {
    DICT,
    DEFAULT_SPEED_PREFS,
    ready,
    getTheme,
    getLocale,
    setTheme,
    setLocale,
    toggleTheme,
    toggleLocale,
    subscribe,
    getSpeedPrefs,
    saveSpeedPrefs,
    subscribeSpeedPrefs,
    clampDownloadSpeed,
    formatSpeedLabel,
    formatHotkeyLegend,
    getInstallerHint,
    supportsIdmDefault,
    stripNonRouteHash,
    urlFingerprint,
    t,
    translateHostMessage,
    formatJobStatus,
    applyDocumentPrefs,
    renderThemeIcon,
    getShadowThemeCss,
    icon,
    isInitialized: () => initialized,
  };

  if (typeof window !== "undefined") {
    window.YtdlpUI = api;
  } else if (typeof globalThis !== "undefined") {
    globalThis.YtdlpUI = api;
  }
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})();
