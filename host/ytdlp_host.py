#!/usr/bin/env python3
"""
Native Messaging Host for Chrome/Edge YT-DLP + aria2c + IDM Bridge.
Communicates over binary stdin/stdout with 4-byte little-endian length prefix.
"""

from __future__ import annotations

import codecs
import glob
import hashlib
import json
import math
import os
import pathlib
import platform
import re
import shlex
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, List, Optional, Tuple

if sys.platform == "win32":
    import ctypes
    import msvcrt
    fcntl = None
else:
    import fcntl  # type: ignore

HOST_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HOST_DIR, "config.json")
JOBS_STATE_PATH = os.path.join(HOST_DIR, "jobs_state.json")
JOBS_TOMBSTONES_PATH = os.path.join(HOST_DIR, "jobs_deletions.json")
JOB_LOCKS_DIR = os.path.join(HOST_DIR, "job_locks")
LOG_PATH = os.path.join(HOST_DIR, "host.log")
MAX_LOG_BYTES = 1_000_000
MAX_JOBS_HISTORY = 120
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _compute_default_output_mode() -> Optional[int]:
    if os.name == "nt":
        return None
    cur_umask = os.umask(0o022)
    os.umask(cur_umask)
    return 0o666 & ~cur_umask


DEFAULT_OUTPUT_FILE_MODE = _compute_default_output_mode()


def _apply_default_output_mode(path: str) -> None:
    if DEFAULT_OUTPUT_FILE_MODE is None:
        return
    try:
        os.chmod(path, DEFAULT_OUTPUT_FILE_MODE)
    except OSError:
        pass

TEMP_PART_SUFFIXES = (".part", ".aria2", ".ytdl", ".part.aria2", ".temp", ".tmp", ".ytdlp_orig")
SIDECAR_MEDIA_SKIP_EXTS = (
    ".part", ".aria2", ".ytdl", ".temp", ".ytdlp_orig",
    ".jpg", ".jpeg", ".png", ".webp",
    ".vtt", ".srt", ".ass",
    ".json", ".description", ".xml", ".txt", ".nfo", ".lrc", ".url",
)
AUDIO_SPEED_CODECS = {
    ".mp3": ("libmp3lame", "-q:a", "2"),
    ".m4a": ("aac", "-b:a", "192k"),
    ".aac": ("aac", "-b:a", "192k"),
    ".ogg": ("libvorbis", "-q:a", "5"),
    ".opus": ("libopus", "-b:a", "160k"),
    ".flac": ("flac",),
    ".wav": ("pcm_s16le", "-ar", "48000"),
}
SENSITIVE_QUERY_KEEP = {"v", "list", "t", "index"}

DEFAULT_DOWNLOAD_DIR = os.path.join(os.path.expanduser("~"), "Downloads")
DEFAULT_VIDEO_DIR = os.path.join(DEFAULT_DOWNLOAD_DIR, "Videos")
DEFAULT_AUDIO_DIR = os.path.join(DEFAULT_DOWNLOAD_DIR, "Music")
MAX_RECENT_DIRS = 6
AUDIO_PRESETS = ("audio_mp3", "audio_m4a", "audio_wav")
VALID_PRESETS = {
    "best_mp4",
    "1080p",
    "720p",
    "audio_mp3",
    "audio_m4a",
    "audio_wav",
    "clip_gif",
    "direct_media",
    "playlist_merge",
    "ai_subtitles",
}
VALID_TEMPLATES = {
    "title_id": "%(title).120B [%(id)s].%(ext)s",
    "title_only": "%(title).120B.%(ext)s",
    "uploader_title": "%(uploader).40B - %(title).100B.%(ext)s",
}
VALID_CONFLICT_POLICIES = {"rename", "overwrite", "skip"}
VALID_SPONSORBLOCK = {"off", "sponsor", "all"}
VALID_WHISPER_MODELS = {"tiny", "base", "small", "medium", "large-v3-turbo"}
VALID_WHISPER_LANGS = {"auto", "vi", "en", "ja", "ko", "zh"}
_WHISPER_LANG_ISO_RE = re.compile(r"^[a-z]{2,3}$")
_MLX_WHISPER_REPOS = {
    "tiny": "mlx-community/whisper-tiny-mlx",
    "base": "mlx-community/whisper-base-mlx",
    "small": "mlx-community/whisper-small-mlx",
    "medium": "mlx-community/whisper-medium-mlx",
    "large-v3-turbo": "mlx-community/whisper-large-v3-turbo",
}
_AI_SUB_REJECT_EXTS = {
    ".srt", ".vtt", ".ass", ".lrc", ".sub",
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg", ".ico",
    ".json", ".txt", ".nfo", ".xml", ".description", ".url",
    ".part", ".aria2", ".ytdl", ".temp", ".tmp",
}
RATE_LIMIT_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([KMGkmg])?\s*$")
TIME_TOKEN_RE = re.compile(r"^(?:(\d{1,2}):)?(\d{1,2}):(\d{2}(?:\.\d+)?)$|^(\d+(?:\.\d+)?)$")

DEFAULT_SETTINGS: Dict[str, Any] = {
    "download_dir": DEFAULT_DOWNLOAD_DIR,
    "recent_dirs": [DEFAULT_DOWNLOAD_DIR],
    "use_category_dirs": False,
    "video_dir": DEFAULT_VIDEO_DIR,
    "audio_dir": DEFAULT_AUDIO_DIR,
    "conflict_policy": "rename",
    "use_aria2c": True,
    "aria2c_connections": 16,
    "max_concurrent": 2,
    "rate_limit": "",
    "default_preset": "best_mp4",
    "filename_template": "title_id",
    "show_yt_button": True,
    "show_media_button": True,
    "quiet_yt_button": True,
    "embed_subs": False,
    "save_subs_file": False,
    "embed_thumbnail": True,
    "sponsorblock_mode": "off",
    "use_browser_cookies": False,
    "notify_on_complete": True,
    "force_cfr": False,
    "duplicate_guard": True,
    "smart_folder_routing": False,
    "folder_rules": [],
    "loudnorm_lufs": False,
    "trim_silence": False,
    "auto_ai_subs": False,
    "whisper_model": "small",
    "whisper_lang": "auto",
}

SEND_LOCK = threading.Lock()
STATE_LOCK = threading.Lock()
PERSIST_LOCK = threading.Lock()
LOG_LOCK = threading.Lock()
BROWSE_LOCK = threading.Lock()

JOBS: Dict[str, Dict[str, Any]] = {}
JOB_QUEUE: List[str] = []
RUNNING_JOB_IDS: set[str] = set()
WORKER_TOKENS: Dict[str, str] = {}
ACTIVE_PROCS: Dict[str, subprocess.Popen] = {}
CANCELLED_JOBS: set[str] = set()
PAUSED_JOBS: set[str] = set()
REMOVED_JOBS: set[str] = set()
LIVE_STOPPING_JOBS: set[str] = set()
LIVE_SIGNALED_PROCS: Dict[str, subprocess.Popen] = {}
LOCALLY_DELETED_IDS: set[str] = set()
PENDING_DELETE_IDS: set[str] = set()
LOCALLY_DELETED_REVS: Dict[str, int] = {}
LIVE_JOB_LOCKS: Dict[str, Any] = {}
_HOST_INSTANCE_LOCK: Any = None
EPHEMERAL_COOKIES: Dict[str, str] = {}
ACTIVE_COOKIE_FILES: set[str] = set()
SETTINGS: Dict[str, Any] = dict(DEFAULT_SETTINGS)
_JS_RUNTIME_SUPPORT_CACHE: Dict[str, bool] = {}
_FFMPEG_FPS_MODE_CACHE: Dict[str, bool] = {}
_FFMPEG_HW_ENCODERS_CACHE: Dict[str, List[str]] = {}
_WHISPER_DISCOVERY_LOCK = threading.Lock()
_WHISPER_BACKEND_CACHE: Dict[str, Any] = {"ts": 0.0, "data": None}
_WHISPER_CACHE_TTL = 30.0

WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

YTDLP_PROGRESS_RE = re.compile(
    r"\[download\]\s+(\d+(?:\.\d+)?)%\s+of\s+~?\s*(\S+)(?:\s+at\s+(\S+))?(?:\s+ETA\s+(\S+))?"
)
ARIA2_PROGRESS_RE = re.compile(
    r"\[#[\da-fA-F]+\s+([^/\s]+)/([^\s(]+)\((\d+)%\)\s+CN:(\d+)\s+DL:(\S+?)(?:\s+ETA:([^\s\]]+))?\]"
)
ALREADY_DOWNLOADED_RE = re.compile(r"^\[download\]\s+(.+?)\s+has already been downloaded$")
MERGER_RE = re.compile(r'^\[Merger\]\s+Merging formats into "(.+?)"$')
EXTRACT_DEST_RE = re.compile(r"^\[ExtractAudio\]\s+Destination:\s+(.+)$")
DOWNLOAD_DEST_RE = re.compile(r"^\[download\]\s+Destination:\s+(.+)$")
FFMPEG_PROGRESS_RE = re.compile(
    r"size=\s*(\S+)\s+time=(-?\d+:\d+:\d+(?:\.\d+)?)\s+bitrate=\s*(\S+)(?:.*?speed=\s*(\S+))?"
)
FINAL_FILE_MARKER = "ANTIGRAVITY_FINAL_FILE:"
IS_LIVE_MARKER = "ANTIGRAVITY_IS_LIVE:"
SILENCE_START_RE = re.compile(r"silence_start:\s*(-?\d+(?:\.\d+)?)")
SILENCE_END_RE = re.compile(r"silence_end:\s*(-?\d+(?:\.\d+)?)")
_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_DRIVE_LETTER_RE = re.compile(r"^[A-Za-z]:")


def log(msg: str) -> None:
    """Append timestamped diagnostic line to host.log with basic size cap."""
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n"
    with LOG_LOCK:
        try:
            if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > MAX_LOG_BYTES:
                with open(LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
                    tail = f.read()[-MAX_LOG_BYTES // 4 :]
                with open(LOG_PATH, "w", encoding="utf-8") as f:
                    f.write("--- log truncated ---\n" + tail)
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(line)
        except OSError:
            pass


def validate_url(url: Any) -> str:
    """Ensure URL is a valid http/https URL."""
    if not isinstance(url, str):
        raise ValueError("URL không hợp lệ.")
    cleaned = url.strip()
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError("Chỉ hỗ trợ liên kết HTTP/HTTPS hợp lệ.")
    return cleaned


def _optional_valid_url(url: Any) -> Optional[str]:
    try:
        return validate_url(url)
    except ValueError:
        return None


def _is_youtube_host(hostname: Optional[str]) -> bool:
    host = (hostname or "").strip().lower().rstrip(".")
    return host in ("youtube.com", "youtu.be", "youtube-nocookie.com") or host.endswith(
        (".youtube.com", ".youtu.be", ".youtube-nocookie.com")
    )


def _redact_url(url: str) -> str:
    """Strip userinfo, fragments, and sensitive query params from URLs while keeping safe YouTube identifiers."""
    try:
        parsed = urllib.parse.urlparse(url)
        netloc = parsed.netloc.rsplit("@", 1)[-1] if "@" in parsed.netloc else parsed.netloc
        keep_keys = SENSITIVE_QUERY_KEEP if _is_youtube_host(parsed.hostname) else set()
        safe_q = ""
        if parsed.query:
            pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
            redacted_pairs = [
                (k, v if k in keep_keys else "***")
                for k, v in pairs
            ]
            safe_q = urllib.parse.urlencode(redacted_pairs)
        return urllib.parse.urlunparse((parsed.scheme, netloc, parsed.path, parsed.params, safe_q, ""))
    except Exception:
        return url


def _redact_text_urls(text: str) -> str:
    return re.sub(r"https?://[^\s'\"<>]+", lambda m: _redact_url(m.group(0)), str(text or ""), flags=re.IGNORECASE)


def _redact_job_stored_urls(job: Dict[str, Any], default_url: str = "") -> None:
    """Redact signed URLs and referers stored inside a job dict before persisting or broadcasting."""
    if job.get("url") or default_url:
        job["url"] = _redact_url(job.get("url") or default_url)
    job["title"] = _redact_text_urls(job.get("title") or "")
    params = job.get("params")
    if isinstance(params, dict):
        for key in ("url", "fallback_url", "referer", "fallback_referer"):
            if params.get(key):
                params[key] = _redact_url(params[key])


def _redact_cmd_for_log(cmd: List[str]) -> str:
    masked: List[str] = []
    hide_next = False
    for tok in cmd:
        if hide_next:
            masked.append("<redacted>")
            hide_next = False
            continue
        if tok == "--cookies":
            masked.append(tok)
            hide_next = True
            continue
        if tok.lower().startswith(("http://", "https://")):
            masked.append(_redact_url(tok))
        else:
            masked.append(tok)
    return " ".join(masked)


def _to_bool(val: Any, default: bool = False) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        s = val.strip().lower()
        if s in ("1", "true", "yes", "on"):
            return True
        if s in ("0", "false", "no", "off", ""):
            return False
    if val is None:
        return default
    return bool(val)


def _strip_non_route_hash(raw_url: str) -> str:
    idx = raw_url.find("#")
    if idx < 0:
        return raw_url
    frag = raw_url[idx:]
    if frag.startswith(("#/", "#!")):
        return raw_url
    return raw_url[:idx]


def _url_fingerprint(raw_url: Any) -> str:
    """Deterministic 64-bit FNV-1a hex fingerprint (matches JS UI.urlFingerprint)."""
    if not isinstance(raw_url, str):
        return ""
    cleaned = _strip_non_route_hash(raw_url.strip())
    if not cleaned:
        return ""
    h = 0xCBF29CE484222325
    for b in cleaned.encode("utf-8"):
        h ^= b
        h = (h * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return f"{h:016x}"


def _extract_canonical_media_target(url: str) -> str:
    """Extract canonical yt:<id> for YouTube watch/shorts/live/youtu.be URLs, else FNV-1a URL fingerprint."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urllib.parse.urlparse(raw)
        host = (parsed.hostname or "").strip().lower().rstrip(".")
        if _is_youtube_host(host):
            qs = urllib.parse.parse_qs(parsed.query)
            v_vals = qs.get("v")
            if v_vals:
                vid = v_vals[0].strip()
                if _YT_ID_RE.match(vid):
                    return f"yt:{vid}"
            segs = [s for s in (parsed.path or "").split("/") if s]
            if host == "youtu.be" or host.endswith(".youtu.be"):
                if segs and _YT_ID_RE.match(segs[0]):
                    return f"yt:{segs[0]}"
            elif len(segs) >= 2 and segs[0].lower() in ("shorts", "live", "embed", "v"):
                if _YT_ID_RE.match(segs[1]):
                    return f"yt:{segs[1]}"
    except Exception:
        pass
    return _url_fingerprint(raw)


def _compute_job_dedup_key(
    url: str,
    preset: str,
    format_id: Optional[str],
    sections: Optional[List[str]],
    split_chapters: bool,
    playback_speed: Optional[float],
) -> str:
    """Compute canonical deduplication key matching identical download targets and transforms."""
    target_key = _extract_canonical_media_target(url)
    sec_list = [str(s).strip() for s in (sections or []) if isinstance(s, str) and s.strip()]
    spd_val = 1.0
    if playback_speed is not None and playback_speed != "":
        try:
            norm_spd = _normalize_playback_speed(playback_speed)
            spd_val = norm_spd if norm_spd is not None else 1.0
        except ValueError:
            spd_val = 1.0
    return f"{target_key}|{preset or 'best_mp4'}|{format_id or ''}|{','.join(sec_list)}|{int(bool(split_chapters))}|{spd_val}"


def _sanitize_folder_subdir_parts(raw_sub: Any) -> List[str]:
    """Validate and sanitize a relative folder-routing subdir into up to 3 safe path components."""
    if not isinstance(raw_sub, str):
        return []
    sub = raw_sub.strip()
    if not sub or any(ord(c) < 32 or ord(c) == 127 for c in sub):
        return []
    if sub.startswith(("/", "\\")) or _DRIVE_LETTER_RE.match(sub):
        return []
    clean_parts: List[str] = []
    for raw_p in re.split(r"[\\/]+", sub):
        seg = raw_p.strip()
        if not seg:
            continue
        if seg in (".", ".."):
            return []
        clean_seg = sanitize_filename(seg, max_len=48)
        if not clean_seg or clean_seg in (".", ".."):
            return []
        clean_parts.append(clean_seg)
    return clean_parts[:3]


def _sanitize_folder_rules(raw: Any) -> List[Dict[str, str]]:
    """Sanitize up to 30 domain->relative-subdir routing rules, rejecting traversal and duplicates."""
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, str]] = []
    seen_domains: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        raw_dom = item.get("domain")
        if not isinstance(raw_dom, str):
            continue
        dom = raw_dom.strip().lower().lstrip("*.").rstrip(".")
        if not dom:
            continue
        if any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c in "/\\:@?#" for c in dom):
            continue
        if len(dom) > 120:
            dom = dom[:120].rstrip(".")
        if not dom or dom in seen_domains:
            continue
        parts = _sanitize_folder_subdir_parts(item.get("subdir"))
        if not parts:
            continue
        seen_domains.add(dom)
        out.append({"domain": dom, "subdir": "/".join(parts)})
        if len(out) >= 30:
            break
    return out


def _job_public_view(job: Dict[str, Any]) -> Dict[str, Any]:
    """Return compact job dict for IPC transport, stripping large internal params/temp lists."""
    view = {
        k: v
        for k, v in job.items()
        if k not in (
            "params",
            "temp_files",
            "speed_stage_sources",
            "gif_stage_source",
            "staged_clip_files",
            "merged_clip_stage_source",
            "ai_subs_stage_done",
            "audio_trim_shift_sec",
            "audio_trim_shifts",
        )
    }
    raw_url = job.get("url") or ""
    if raw_url and not view.get("url_fp") and "***" not in raw_url and "%2A%2A%2A" not in raw_url.upper():
        view["url_fp"] = _url_fingerprint(raw_url)
    if view.get("url"):
        view["url"] = _redact_url(view["url"])
    if view.get("title"):
        view["title"] = _redact_text_urls(view["title"])
    params = job.get("params")
    if isinstance(params, dict):
        raw_page = params.get("page_url") or params.get("referer") or ""
        if raw_page and not view.get("page_fp") and "***" not in raw_page and "%2A%2A%2A" not in raw_page.upper():
            view["page_fp"] = _url_fingerprint(raw_page)
        if params.get("page_url"):
            view["page_url"] = _redact_url(params["page_url"])
        if params.get("referer"):
            view["referer"] = _redact_url(params["referer"])
        if params.get("fallback_url"):
            raw_fb = params["fallback_url"]
            if raw_fb and not view.get("fb_fp") and "***" not in raw_fb and "%2A%2A%2A" not in raw_fb.upper():
                view["fb_fp"] = _url_fingerprint(raw_fb)
            view["fallback_url"] = _redact_url(raw_fb)
    return view


def _bump_rev(job: Dict[str, Any]) -> None:
    job["rev"] = int(job.get("rev") or 0) + 1


def _set_job_status(job: Dict[str, Any], text: str, code: str, **args: Any) -> None:
    """Keep legacy status_text while attaching structured localization code/args."""
    job["status_text"] = text
    job["status_code"] = code
    job["status_args"] = args


def _is_within_dir(target_path: str, root_dir: str) -> bool:
    try:
        real_target = os.path.realpath(target_path)
        real_root = os.path.realpath(root_dir)
        return os.path.commonpath([real_target, real_root]) == real_root
    except (ValueError, OSError):
        return False


def sanitize_filename(name: Any, max_len: int = 120, strip_non_bmp: bool = False) -> str:
    """Sanitize a string into a safe Windows filename (without extension)."""
    text = str(name or "video")
    if strip_non_bmp:
        text = "".join(c for c in text if ord(c) <= 0xFFFF)
    text = "".join(" " if ord(c) < 32 else c for c in text)
    text = re.sub(r'[<>:"/\\|?*]', "_", text)
    text = re.sub(r"\s+", " ", text).strip().rstrip(". ")
    if not text:
        text = "video"
    if len(text) > max_len:
        text = text[:max_len].rstrip(". ")
    if text.upper() in WINDOWS_RESERVED_NAMES:
        text = f"_{text}"
    return text


def safe_download_dir(path_str: Optional[str]) -> str:
    """Resolve download directory safely and ensure it exists."""
    raw = (path_str or "").rstrip("\r\n")
    candidate = raw if raw.strip() else DEFAULT_DOWNLOAD_DIR
    candidate = os.path.abspath(os.path.expandvars(os.path.expanduser(candidate)))
    try:
        os.makedirs(candidate, exist_ok=True)
        return candidate
    except OSError:
        os.makedirs(DEFAULT_DOWNLOAD_DIR, exist_ok=True)
        return DEFAULT_DOWNLOAD_DIR


def _sanitize_rate_limit(val: Any, strict: bool = False) -> str:
    text = str(val or "").strip()
    if not text:
        return ""
    m = RATE_LIMIT_RE.match(text)
    if not m:
        if strict:
            raise ValueError("Giới hạn tốc độ không hợp lệ (ví dụ: 500K, 2M, hoặc để trống).")
        return ""
    return f"{m.group(1)}{(m.group(2) or '').upper()}"


def _sanitize_whisper_lang(val: Any, strict: bool = False) -> str:
    """Validate and normalize Whisper language code ('auto', preset code, or 2-3 char ISO)."""
    if val is None:
        return "auto"
    if not isinstance(val, str):
        if strict:
            raise ValueError("Ngôn ngữ Whisper không hợp lệ.")
        return "auto"
    s = val.strip().lower()
    if not s or s == "auto":
        return "auto"
    if s in VALID_WHISPER_LANGS or _WHISPER_LANG_ISO_RE.match(s):
        return s
    if strict:
        raise ValueError("Ngôn ngữ Whisper không hợp lệ (hỗ trợ auto, vi, en, ja, ko, zh hoặc mã ISO 2-3 ký tự).")
    return "auto"


def _clamp_int(val: Any, low: int, high: int, default: int) -> int:
    try:
        n = int(val)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, n))


def _sanitize_filename_prefix(raw: Optional[str]) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z _-]", "", str(raw or ""))[:16]
    return cleaned


def _resolve_output_template(download_dir: str, template_key: Optional[str], filename_prefix: str = "") -> str:
    tpl = VALID_TEMPLATES.get(template_key or "title_id", VALID_TEMPLATES["title_id"])
    safe_prefix = _sanitize_filename_prefix(filename_prefix)
    return os.path.join(download_dir, f"{safe_prefix}{tpl}")


_SMART_SITE_BUCKETS: Tuple[Tuple[str, str], ...] = (
    ("tiktok.com", "TikTok"),
    ("facebook.com", "Facebook"),
    ("fb.watch", "Facebook"),
    ("instagram.com", "Instagram"),
    ("x.com", "X-Twitter"),
    ("twitter.com", "X-Twitter"),
    ("twitch.tv", "Twitch"),
    ("bilibili.com", "Bilibili"),
    ("vimeo.com", "Vimeo"),
    ("soundcloud.com", "SoundCloud"),
)


def _classify_smart_subdir(source_url: Optional[str], is_audio: bool = False) -> str:
    """Classify source URL into a safe relative subfolder (custom domain rules first, then built-in site buckets)."""
    if not source_url or not isinstance(source_url, str):
        return ""
    try:
        parsed = urllib.parse.urlparse(source_url.strip())
        host = (parsed.hostname or "").strip().lower().rstrip(".")
        path_lower = (parsed.path or "").lower()
    except Exception:
        return ""
    if not host:
        return ""

    # 1. User-defined domain -> relative subfolder rules (exact/longest domain suffix match wins)
    best_score: Optional[Tuple[int, int]] = None
    best_parts: Optional[List[str]] = None
    for rule in list(SETTINGS.get("folder_rules") or []):
        if not isinstance(rule, dict):
            continue
        dom = str(rule.get("domain") or "").strip().lower().lstrip("*.").rstrip(".")
        if not dom or not (host == dom or host.endswith(f".{dom}")):
            continue
        parts = _sanitize_folder_subdir_parts(rule.get("subdir"))
        if not parts:
            continue
        score = (1 if host == dom else 0, len(dom))
        if best_score is None or score > best_score:
            best_score = score
            best_parts = parts
    if best_parts:
        return os.path.join(*best_parts)

    # 2. Built-in smart site buckets
    if _is_youtube_host(host):
        return "YouTube Shorts" if "/shorts/" in path_lower else "YouTube"
    for suffix, folder in _SMART_SITE_BUCKETS:
        if host == suffix or host.endswith(f".{suffix}"):
            return folder
    parts = [p for p in host.split(".") if p and p != "www"]
    label = parts[-2] if len(parts) >= 2 else (parts[0] if parts else "")
    if not label:
        return ""
    return sanitize_filename(label.capitalize(), max_len=32)


def _resolve_target_dir(is_audio: bool, explicit_dir: Optional[str] = None, source_url: Optional[str] = None) -> str:
    if explicit_dir and str(explicit_dir).strip():
        return safe_download_dir(explicit_dir)
    if SETTINGS.get("use_category_dirs"):
        cat_key = "audio_dir" if is_audio else "video_dir"
        base_dir = safe_download_dir(SETTINGS.get(cat_key) or SETTINGS.get("download_dir"))
    else:
        base_dir = safe_download_dir(SETTINGS.get("download_dir"))
    if SETTINGS.get("smart_folder_routing") and source_url:
        sub = _classify_smart_subdir(source_url, is_audio)
        if sub:
            cand = os.path.abspath(os.path.join(base_dir, sub))
            if _is_within_dir(cand, base_dir) and os.path.realpath(cand) != os.path.realpath(base_dir):
                return safe_download_dir(cand)
    return base_dir


def _publish_file(src_path: str, dest_path: str) -> None:
    try:
        os.replace(src_path, dest_path)
        return
    except OSError:
        pass
    dir_name = os.path.dirname(os.path.abspath(dest_path)) or "."
    fd, tmp_path = tempfile.mkstemp(prefix=".ytdlp_pub_", suffix=".tmp", dir=dir_name)
    os.close(fd)
    try:
        shutil.copy2(src_path, tmp_path)
        os.replace(tmp_path, dest_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise
    try:
        if os.path.exists(src_path):
            os.remove(src_path)
    except OSError:
        pass


def _move_with_unique_name(src_path: str, dest_dir: str) -> str:
    os.makedirs(dest_dir, exist_ok=True)
    base = os.path.basename(src_path)
    stem, ext = os.path.splitext(base)
    idx = 0
    while True:
        cand_name = base if idx == 0 else f"{stem} ({idx}){ext}"
        cand_path = os.path.join(dest_dir, cand_name)
        try:
            fd = os.open(cand_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            os.close(fd)
        except FileExistsError:
            idx += 1
            continue
        try:
            _publish_file(src_path, cand_path)
            return cand_path
        except Exception:
            try:
                if os.path.isfile(cand_path) and os.path.getsize(cand_path) == 0:
                    os.remove(cand_path)
            except OSError:
                pass
            raise


def _atomic_publish_exclusive(src_path: str, dest_path: str) -> bool:
    """Publish src_path to dest_path atomically only if dest_path does not exist. Returns False when skipped."""
    try:
        os.link(src_path, dest_path)
        try:
            if os.path.exists(src_path):
                os.remove(src_path)
        except OSError:
            pass
        return True
    except FileExistsError:
        return False
    except OSError:
        pass
    dest_dir = os.path.dirname(os.path.abspath(dest_path)) or "."
    fd, tmp_path = tempfile.mkstemp(prefix=".ytdlp_pub_", suffix=".tmp", dir=dest_dir)
    os.close(fd)
    try:
        shutil.copy2(src_path, tmp_path)
        try:
            os.link(tmp_path, dest_path)
            linked = True
        except FileExistsError:
            return False
        except OSError:
            linked = False
        if linked:
            try:
                if os.path.exists(src_path):
                    os.remove(src_path)
            except OSError:
                pass
            return True
        pub_lock = f"{dest_path}.ytdlp_publock"
        lf = _acquire_file_lock(pub_lock, timeout=10.0)
        try:
            if os.path.exists(dest_path):
                return False
            os.replace(tmp_path, dest_path)
        finally:
            _release_file_lock(lf)
        try:
            if os.path.exists(src_path):
                os.remove(src_path)
        except OSError:
            pass
        return True
    finally:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass


def _move_with_policy_detail(src_path: str, dest_dir: str, policy: str = "rename") -> tuple[str, bool]:
    os.makedirs(dest_dir, exist_ok=True)
    if policy == "overwrite":
        dest_path = os.path.join(dest_dir, os.path.basename(src_path))
        if os.path.realpath(src_path) == os.path.realpath(dest_path):
            return dest_path, False
        _publish_file(src_path, dest_path)
        return dest_path, True
    if policy == "skip":
        dest_path = os.path.join(dest_dir, os.path.basename(src_path))
        if os.path.realpath(src_path) == os.path.realpath(dest_path):
            return dest_path, False
        published = _atomic_publish_exclusive(src_path, dest_path)
        return dest_path, published
    return _move_with_unique_name(src_path, dest_dir), True


def _move_with_policy(src_path: str, dest_dir: str, policy: str = "rename") -> str:
    path, _ = _move_with_policy_detail(src_path, dest_dir, policy)
    return path


def _parse_time_seconds(token: str) -> Optional[float]:
    m = TIME_TOKEN_RE.match(token.strip())
    if not m:
        return None
    if m.group(4) is not None:
        return float(m.group(4))
    hrs = int(m.group(1) or 0)
    mins = int(m.group(2) or 0)
    secs = float(m.group(3) or 0)
    return hrs * 3600.0 + mins * 60.0 + secs


def _normalize_playback_speed(raw: Any) -> Optional[float]:
    if raw is None or raw == "":
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Playback speed must be a number between 0.25 and 4.0.") from None
    if not 0.25 <= val <= 4.0:
        raise ValueError("Playback speed must be a number between 0.25 and 4.0.")
    if abs(val - 1.0) < 0.005:
        return None
    return round(val, 2)


def _format_speed_label(speed: float) -> str:
    return f"{speed:.2f}".rstrip("0").rstrip(".")


def _build_atempo_filter(speed: float) -> str:
    speed = float(speed)
    if not math.isfinite(speed) or speed <= 0:
        raise ValueError("Audio tempo must be positive and finite.")
    factors = []
    while speed < 0.5:
        factors.append(0.5)
        speed /= 0.5
    while speed > 2.0:
        factors.append(2.0)
        speed /= 2.0
    factors.append(speed)
    return ",".join(f"atempo={factor}" for factor in factors)


def _validate_time_range(start_str: Optional[str], end_str: Optional[str]) -> Optional[str]:
    s = str(start_str or "").strip()
    e = str(end_str or "").strip()
    if not s and not e:
        return None
    s_tok = s or "0"
    e_tok = e or "inf"
    s_sec = _parse_time_seconds(s_tok)
    if s_sec is None:
        raise ValueError(f"Thời gian bắt đầu không hợp lệ: '{s_tok}' (dùng SS, MM:SS hoặc HH:MM:SS).")
    if e_tok.lower() != "inf":
        e_sec = _parse_time_seconds(e_tok)
        if e_sec is None:
            raise ValueError(f"Thời gian kết thúc không hợp lệ: '{e_tok}' (dùng SS, MM:SS hoặc HH:MM:SS).")
        if e_sec <= s_sec:
            raise ValueError("Thời gian kết thúc phải lớn hơn thời gian bắt đầu.")
    else:
        e_tok = "inf"
    return f"*{s_tok}-{e_tok}"


def _parse_section_duration(section: Optional[str]) -> Optional[float]:
    """Return finite duration in seconds for a validated '*start-end' section string, else None."""
    if not section or not isinstance(section, str):
        return None
    parts = section.lstrip("*").split("-", 1)
    if len(parts) != 2:
        return None
    s_tok, e_tok = parts[0].strip(), parts[1].strip()
    if e_tok.lower() == "inf":
        return None
    s_sec = _parse_time_seconds(s_tok)
    e_sec = _parse_time_seconds(e_tok)
    if s_sec is None or e_sec is None or e_sec <= s_sec:
        return None
    return round(e_sec - s_sec, 3)


def _validate_sections_list(
    raw_sections: Any,
    fallback_start: Any = None,
    fallback_end: Any = None,
) -> List[str]:
    """Validate multi-clip sections (max 25 segments) or fall back to single section_start/section_end."""
    if isinstance(raw_sections, list) and len(raw_sections) > 0:
        if len(raw_sections) > 25:
            raise ValueError("Tối đa 25 đoạn cắt cho mỗi lượt tải.")
        out: List[str] = []
        for item in raw_sections:
            if item is None:
                continue
            if isinstance(item, dict):
                raw_s = item.get("start")
                raw_e = item.get("end")
                if isinstance(raw_s, bool) or isinstance(raw_e, bool):
                    raise ValueError("Định dạng thời gian đoạn cắt không hợp lệ.")
                s_arg = "" if raw_s is None else str(raw_s)
                e_arg = "" if raw_e is None else str(raw_e)
                validated = _validate_time_range(s_arg, e_arg)
            elif isinstance(item, str):
                cleaned = item.strip()
                if not cleaned:
                    validated = None
                else:
                    body = cleaned[1:].strip() if cleaned.startswith("*") else cleaned
                    if "-" not in body:
                        raise ValueError(f"Đoạn cắt không hợp lệ: '{cleaned}'.")
                    s_part, e_part = body.split("-", 1)
                    if not s_part.strip() and not e_part.strip():
                        raise ValueError(f"Đoạn cắt không hợp lệ: '{cleaned}'.")
                    validated = _validate_time_range(s_part, e_part)
            else:
                raise ValueError("Định dạng đoạn cắt không hợp lệ.")
            if validated:
                out.append(validated)
        if len(out) > 1:
            for sec in out[:-1]:
                if sec.endswith("-inf"):
                    raise ValueError("Các đoạn cắt trước đoạn cuối phải có thời điểm kết thúc cụ thể.")
        if out:
            return out
    if fallback_start is not None or fallback_end is not None:
        if isinstance(fallback_start, bool) or isinstance(fallback_end, bool):
            raise ValueError("Định dạng thời gian đoạn cắt không hợp lệ.")
        fb_s = "" if fallback_start is None else str(fallback_start)
        fb_e = "" if fallback_end is None else str(fallback_end)
        if fb_s.strip() or fb_e.strip():
            single = _validate_time_range(fb_s, fb_e)
            return [single] if single else []
    return []


def _compute_sections_duration(sections: Optional[List[str]]) -> Optional[float]:
    """Return summed finite duration in seconds across all sections, or None if empty or any is open-ended."""
    if not sections:
        return None
    total = 0.0
    for sec in sections:
        dur = _parse_section_duration(sec)
        if dur is None or dur <= 0:
            return None
        total += dur
    return round(total, 3)


def _format_mmss(sec: float) -> str:
    n = max(0, int(round(sec)))
    h, rem = divmod(n, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _write_ephemeral_cookies(cookies_txt: Optional[str]) -> Optional[str]:
    if not isinstance(cookies_txt, str) or not cookies_txt.strip():
        return None
    fd, path = tempfile.mkstemp(prefix="ytdlp_ck_", suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(cookies_txt)
        with STATE_LOCK:
            ACTIVE_COOKIE_FILES.add(path)
        return path
    except Exception:
        try:
            os.remove(path)
        except OSError:
            pass
        return None


def _remove_ephemeral_cookie_file(path: Optional[str]) -> None:
    if path:
        with STATE_LOCK:
            ACTIVE_COOKIE_FILES.discard(path)
        if os.path.isfile(path):
            try:
                os.remove(path)
            except OSError:
                pass


def _cleanup_stale_cookie_files(max_age_sec: float = 1800.0) -> None:
    """Remove abandoned ephemeral cookie files older than max_age_sec without disrupting active sibling hosts."""
    now = time.time()
    pattern = os.path.join(tempfile.gettempdir(), "ytdlp_ck_*.txt")
    for p in glob.glob(pattern):
        try:
            if os.path.isfile(p) and (now - os.path.getmtime(p)) >= max_age_sec:
                os.remove(p)
        except OSError:
            pass


def _atomic_write_json(path: str, payload: Any) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=parent, prefix=".tmp_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        for attempt in range(4):
            try:
                os.replace(tmp_path, path)
                return
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _prune_jobs_list(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    protected_ids: set[str] = set()
    for item in items:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        params = item.get("params") or {}
        if (
            isinstance(params, dict)
            and params.get("is_merge_job")
            and item.get("status") not in ("completed", "cancelled")
        ):
            for cid in params.get("child_job_ids") or []:
                if cid:
                    protected_ids.add(str(cid))

    active: List[Dict[str, Any]] = []
    terminal: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        if item.get("status") in ("queued", "running", "paused") or item["id"] in protected_ids:
            active.append(item)
        else:
            terminal.append(item)
    active.sort(key=lambda j: j.get("created_at", 0), reverse=True)
    terminal.sort(key=lambda j: j.get("created_at", 0), reverse=True)
    combined = active + terminal[:MAX_JOBS_HISTORY]
    combined.sort(key=lambda j: j.get("created_at", 0), reverse=True)
    return combined


def _dedup_recent_dirs(dirs: List[str]) -> List[str]:
    seen: set[Any] = set()
    out: List[str] = []
    for d in dirs:
        if not isinstance(d, str) or not d.strip():
            continue
        norm = os.path.abspath(os.path.expandvars(os.path.expanduser(d.rstrip("\r\n"))))
        inode_key: Any = None
        if os.path.exists(norm):
            try:
                st = os.stat(norm)
                if st.st_ino:
                    inode_key = ("ino", st.st_dev, st.st_ino)
            except OSError:
                pass
        key = inode_key or ("path", os.path.normcase(norm))
        if key not in seen:
            seen.add(key)
            out.append(norm)
        if len(out) >= MAX_RECENT_DIRS:
            break
    return out


def _record_download_dir(path_str: Optional[str]) -> str:
    resolved = safe_download_dir(path_str)
    with STATE_LOCK:
        SETTINGS["download_dir"] = resolved
        existing = SETTINGS.get("recent_dirs") or []
        SETTINGS["recent_dirs"] = _dedup_recent_dirs([resolved, *existing])
    save_settings()
    return resolved


def load_state() -> None:
    """Load persisted settings and job history."""
    global SETTINGS, JOBS
    with STATE_LOCK:
        if os.path.exists(CONFIG_PATH):
            try:
                with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    dl_dir = safe_download_dir(data.get("download_dir"))
                    vid_dir = safe_download_dir(data.get("video_dir") or DEFAULT_VIDEO_DIR)
                    aud_dir = safe_download_dir(data.get("audio_dir") or DEFAULT_AUDIO_DIR)
                    raw_recent = data.get("recent_dirs") if isinstance(data.get("recent_dirs"), list) else []
                    preset = data.get("default_preset") if data.get("default_preset") in VALID_PRESETS else "best_mp4"
                    tpl = data.get("filename_template") if data.get("filename_template") in VALID_TEMPLATES else "title_id"
                    policy = data.get("conflict_policy") if data.get("conflict_policy") in VALID_CONFLICT_POLICIES else "rename"
                    sb_mode = data.get("sponsorblock_mode") if data.get("sponsorblock_mode") in VALID_SPONSORBLOCK else "off"
                    SETTINGS.update({
                        "download_dir": dl_dir,
                        "recent_dirs": _dedup_recent_dirs([dl_dir, *raw_recent]),
                        "use_category_dirs": bool(data.get("use_category_dirs", False)),
                        "video_dir": vid_dir,
                        "audio_dir": aud_dir,
                        "conflict_policy": policy,
                        "use_aria2c": bool(data.get("use_aria2c", True)),
                        "aria2c_connections": _clamp_int(data.get("aria2c_connections"), 1, 16, 16),
                        "max_concurrent": _clamp_int(data.get("max_concurrent"), 1, 5, 2),
                        "rate_limit": _sanitize_rate_limit(data.get("rate_limit"), strict=False),
                        "default_preset": preset,
                        "filename_template": tpl,
                        "show_yt_button": _to_bool(data.get("show_yt_button", True), True),
                        "show_media_button": _to_bool(data.get("show_media_button", True), True),
                        "quiet_yt_button": _to_bool(data.get("quiet_yt_button", True), True),
                        "embed_subs": bool(data.get("embed_subs", False)),
                        "save_subs_file": bool(data.get("save_subs_file", False)),
                        "embed_thumbnail": bool(data.get("embed_thumbnail", True)),
                        "sponsorblock_mode": sb_mode,
                        "use_browser_cookies": bool(data.get("use_browser_cookies", False)),
                        "notify_on_complete": bool(data.get("notify_on_complete", True)),
                        "force_cfr": _to_bool(data.get("force_cfr", False), False),
                        "duplicate_guard": _to_bool(data.get("duplicate_guard", True), True),
                        "smart_folder_routing": _to_bool(data.get("smart_folder_routing", False), False),
                        "folder_rules": _sanitize_folder_rules(data.get("folder_rules")),
                        "loudnorm_lufs": _to_bool(data.get("loudnorm_lufs", False), False),
                        "trim_silence": _to_bool(data.get("trim_silence", False), False),
                        "auto_ai_subs": _to_bool(data.get("auto_ai_subs", False), False),
                        "whisper_model": (
                            data.get("whisper_model")
                            if data.get("whisper_model") in VALID_WHISPER_MODELS
                            else "small"
                        ),
                        "whisper_lang": _sanitize_whisper_lang(data.get("whisper_lang"), strict=False),
                    })
            except Exception as exc:
                log(f"load config failed: {exc}")
        SETTINGS["download_dir"] = safe_download_dir(SETTINGS.get("download_dir"))
        SETTINGS["recent_dirs"] = _dedup_recent_dirs(
            [SETTINGS["download_dir"], *(SETTINGS.get("recent_dirs") or [])]
        )

        if os.path.exists(JOBS_STATE_PATH):
            try:
                with open(JOBS_STATE_PATH, "r", encoding="utf-8") as f:
                    items = json.load(f)
                if isinstance(items, list):
                    valid_items: List[Dict[str, Any]] = []
                    for item in items:
                        if isinstance(item, dict) and item.get("id"):
                            # Only pause interrupted jobs that are NOT actively locked or queued by another live host
                            owner_pid = item.get("host_pid")
                            alive_elsewhere = (
                                _is_job_locked_by_another_host(item["id"])
                                or (item.get("status") == "queued" and _is_host_pid_alive(owner_pid))
                            )
                            if item.get("status") in ("queued", "running") and not alive_elsewhere:
                                item["status"] = "paused"
                                item["stage"] = "paused"
                                item["speed"] = ""
                                item["eta"] = ""
                                _set_job_status(item, "Tạm dừng do đóng trình duyệt — bấm Tiếp tục", "paused_restart")
                            item.setdefault("rev", 1)
                            valid_items.append(item)
                    for item in _prune_jobs_list(valid_items):
                        JOBS[item["id"]] = item
            except Exception as exc:
                log(f"load jobs failed: {exc}")


def save_settings(raise_on_error: bool = False) -> None:
    with PERSIST_LOCK:
        with STATE_LOCK:
            snap = json.loads(json.dumps(SETTINGS))
        try:
            _atomic_write_json(CONFIG_PATH, snap)
        except OSError as exc:
            log(f"save config failed: {exc}")
            if raise_on_error:
                raise


def _acquire_file_lock(lock_path: str, timeout: float = 1.0):
    os.makedirs(os.path.dirname(os.path.abspath(lock_path)), exist_ok=True)
    f = open(lock_path, "a+b")
    deadline = time.monotonic() + max(0.1, float(timeout))
    last_exc: Optional[OSError] = None
    while True:
        try:
            if sys.platform == "win32":
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            elif fcntl is not None:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return f
        except OSError as exc:
            last_exc = exc
            if time.monotonic() >= deadline:
                try:
                    f.close()
                except OSError:
                    pass
                raise last_exc
            time.sleep(0.04)


def _release_file_lock(f) -> None:
    if not f:
        return
    try:
        if sys.platform == "win32":
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        elif fcntl is not None:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    try:
        f.close()
    except OSError:
        pass


def _job_lock_path(job_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(job_id or "job"))
    return os.path.join(JOB_LOCKS_DIR, f"{safe}.lock")


def _try_acquire_live_job_lock(job_id: str) -> bool:
    lock_path = _job_lock_path(job_id)
    os.makedirs(JOB_LOCKS_DIR, exist_ok=True)
    f = open(lock_path, "a+b")
    try:
        if sys.platform == "win32":
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        elif fcntl is not None:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        with STATE_LOCK:
            LIVE_JOB_LOCKS[job_id] = f
        return True
    except OSError:
        try:
            f.close()
        except OSError:
            pass
        return False


def _release_live_job_lock(job_id: str) -> None:
    with STATE_LOCK:
        f = LIVE_JOB_LOCKS.pop(job_id, None)
    if f:
        _release_file_lock(f)


def _cleanup_stale_job_locks(max_age_sec: float = 86400.0) -> None:
    if not os.path.isdir(JOB_LOCKS_DIR):
        return
    now = time.time()
    for name in os.listdir(JOB_LOCKS_DIR):
        if not name.endswith(".lock"):
            continue
        fp = os.path.join(JOB_LOCKS_DIR, name)
        try:
            if not os.path.isfile(fp) or (now - os.path.getmtime(fp)) < max_age_sec:
                continue
            if not _is_lock_file_held(fp):
                os.remove(fp)
        except OSError:
            pass


def _host_lock_path(pid: Any) -> str:
    safe = re.sub(r"[^0-9]", "", str(pid or ""))
    return os.path.join(JOB_LOCKS_DIR, f"host_{safe or '0'}.lock")


def _ensure_host_instance_lock() -> None:
    global _HOST_INSTANCE_LOCK
    if _HOST_INSTANCE_LOCK is not None:
        return
    try:
        os.makedirs(JOB_LOCKS_DIR, exist_ok=True)
        f = open(_host_lock_path(os.getpid()), "a+b")
        if sys.platform == "win32":
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        elif fcntl is not None:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        _HOST_INSTANCE_LOCK = f
    except OSError:
        try:
            f.close()
        except Exception:
            pass


def _is_host_pid_alive(pid: Any) -> bool:
    if not isinstance(pid, int) or pid <= 0 or pid == os.getpid():
        return False
    return _is_lock_file_held(_host_lock_path(pid))


def _is_lock_file_held(lock_path: str) -> bool:
    if not os.path.exists(lock_path):
        return False
    try:
        f = open(lock_path, "a+b")
    except OSError:
        return True
    try:
        if sys.platform == "win32":
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        elif fcntl is not None:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        try:
            f.close()
        except OSError:
            pass


def _is_job_locked_by_another_host(job_id: str) -> bool:
    if not job_id or job_id in LIVE_JOB_LOCKS or job_id in RUNNING_JOB_IDS:
        return False
    return _is_lock_file_held(_job_lock_path(job_id))


def _sync_job_from_disk_locked(job_id: str) -> None:
    """Refresh an inactive queued job from JOBS_STATE_PATH / JOBS_TOMBSTONES_PATH under lock."""
    lock_file = f"{JOBS_STATE_PATH}.lock"
    with PERSIST_LOCK:
        try:
            lf = _acquire_file_lock(lock_file)
        except OSError:
            return
        try:
            tombstones = _load_tombstones_locked()
            disk_item: Optional[Dict[str, Any]] = None
            if os.path.exists(JOBS_STATE_PATH):
                try:
                    with open(JOBS_STATE_PATH, "r", encoding="utf-8") as f:
                        loaded = json.load(f)
                    if isinstance(loaded, list):
                        for x in loaded:
                            if isinstance(x, dict) and x.get("id") == job_id:
                                disk_item = x
                                break
                except Exception:
                    pass
            with STATE_LOCK:
                cur = JOBS.get(job_id)
                if not cur:
                    return
                cur_rev = int(cur.get("rev") or 0)
                t_rev = tombstones.get(job_id)
                if t_rev is not None and int(t_rev) >= cur_rev:
                    JOBS.pop(job_id, None)
                    REMOVED_JOBS.add(job_id)
                    return
                if disk_item is not None:
                    d_rev = int(disk_item.get("rev") or 0)
                    if t_rev is not None and d_rev <= int(t_rev):
                        return
                    if d_rev > cur_rev:
                        cur.clear()
                        cur.update(disk_item)
        finally:
            _release_file_lock(lf)


def _load_tombstones_locked() -> Dict[str, int]:
    if not os.path.exists(JOBS_TOMBSTONES_PATH):
        return {}
    try:
        with open(JOBS_TOMBSTONES_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            return {str(k): int(v) for k, v in raw.items() if isinstance(v, (int, float))}
    except Exception:
        pass
    return {}


def save_jobs(raise_on_error: bool = False) -> None:
    lock_file = f"{JOBS_STATE_PATH}.lock"
    with PERSIST_LOCK:
        try:
            lf = _acquire_file_lock(lock_file)
        except OSError as exc:
            log(f"save_jobs lock failed: {exc}")
            if raise_on_error:
                raise
            return
        try:
            disk_items: List[Dict[str, Any]] = []
            if os.path.exists(JOBS_STATE_PATH):
                try:
                    with open(JOBS_STATE_PATH, "r", encoding="utf-8") as f:
                        loaded = json.load(f)
                    if isinstance(loaded, list):
                        disk_items = [x for x in loaded if isinstance(x, dict) and x.get("id")]
                except Exception:
                    disk_items = []
            tombstones = _load_tombstones_locked()
            disk_rev_map = {x["id"]: int(x.get("rev") or 0) for x in disk_items}
            with STATE_LOCK:
                for did, drev in LOCALLY_DELETED_REVS.items():
                    if drev > tombstones.get(did, -1):
                        tombstones[did] = drev
                for did in list(PENDING_DELETE_IDS):
                    cur_max = max(int(tombstones.get(did, 0)), int(LOCALLY_DELETED_REVS.get(did, 0)), disk_rev_map.get(did, 0))
                    if cur_max > 0:
                        tombstones[did] = cur_max
                        LOCALLY_DELETED_REVS[did] = cur_max
                for did in LOCALLY_DELETED_IDS:
                    if did not in tombstones:
                        tombstones[did] = 999999
                if len(tombstones) > 500:
                    keys = list(tombstones.keys())[-500:]
                    tombstones = {k: tombstones[k] for k in keys}

                for did, drev in tombstones.items():
                    live = JOBS.get(did)
                    if live and did not in RUNNING_JOB_IDS and int(live.get("rev") or 0) <= int(drev):
                        JOBS.pop(did, None)

                live_candidates: Dict[str, Dict[str, Any]] = dict(JOBS)
                for d_item in disk_items:
                    did = d_item["id"]
                    d_rev = int(d_item.get("rev") or 0)
                    if did in tombstones and d_rev <= int(tombstones[did]):
                        continue
                    cur = live_candidates.get(did)
                    if cur is None:
                        live_candidates[did] = d_item
                    elif d_rev > int(cur.get("rev") or 0) and did not in RUNNING_JOB_IDS:
                        cur.clear()
                        cur.update(d_item)

                ordered = _prune_jobs_list(list(live_candidates.values()))
                keep_ids = {item["id"] for item in ordered}
                for stale_id in [k for k in list(JOBS.keys()) if k not in keep_ids]:
                    JOBS.pop(stale_id, None)
                for item in ordered:
                    if item["id"] not in JOBS:
                        JOBS[item["id"]] = item
                payload = json.loads(json.dumps(ordered))
                tomb_payload = dict(tombstones)
                flushed_pending = set(PENDING_DELETE_IDS)
            try:
                _atomic_write_json(JOBS_TOMBSTONES_PATH, tomb_payload)
                _atomic_write_json(JOBS_STATE_PATH, payload)
                with STATE_LOCK:
                    PENDING_DELETE_IDS.difference_update(flushed_pending)
                    LOCALLY_DELETED_IDS.difference_update(flushed_pending)
            except OSError as exc:
                log(f"save jobs failed: {exc}")
                if raise_on_error:
                    raise
        finally:
            _release_file_lock(lf)


def list_jobs_snapshot(max_bytes: int = 900_000) -> List[Dict[str, Any]]:
    with STATE_LOCK:
        ordered = sorted(
            (_job_public_view(j) for j in JOBS.values()),
            key=lambda j: j.get("created_at", 0),
            reverse=True,
        )
    while len(ordered) > 1:
        encoded = json.dumps(ordered, ensure_ascii=False).encode("utf-8")
        if len(encoded) <= max_bytes:
            break
        # Drop oldest terminal item first, or oldest overall if all active
        drop_idx = None
        for idx in range(len(ordered) - 1, -1, -1):
            if ordered[idx].get("status") not in ("queued", "running", "paused"):
                drop_idx = idx
                break
        ordered.pop(drop_idx if drop_idx is not None else -1)
    return ordered


def _find_in_winget(exe_name: str) -> Optional[str]:
    local_app = os.environ.get("LOCALAPPDATA", "")
    if not local_app:
        return None
    links_path = os.path.join(local_app, "Microsoft", "WinGet", "Links", exe_name)
    if os.path.isfile(links_path):
        return links_path
    pkgs_dir = os.path.join(local_app, "Microsoft", "WinGet", "Packages")
    if os.path.isdir(pkgs_dir):
        matches = glob.glob(os.path.join(pkgs_dir, "**", exe_name), recursive=True)
        for m in matches:
            if os.path.isfile(m):
                return m
    return None


def _get_posix_extra_bin_dirs() -> Tuple[str, ...]:
    dirs: List[str] = [
        "/opt/homebrew/bin",
        "/usr/local/bin",
        os.path.expanduser("~/.deno/bin"),
        os.path.expanduser("~/.bun/bin"),
        os.path.expanduser("~/.local/bin"),
    ]
    for py_bin in sorted(glob.glob(os.path.expanduser("~/Library/Python/3.*/bin")), reverse=True):
        if os.path.isdir(py_bin):
            dirs.append(py_bin)
    dirs.extend([
        "/Library/Frameworks/Python.framework/Versions/Current/bin",
        "/usr/bin",
        "/snap/bin",
        "/opt/local/bin",
    ])
    return tuple(dirs)


_POSIX_EXTRA_BIN_DIRS = _get_posix_extra_bin_dirs()


def _find_exe(candidates: List[str], winget_name: Optional[str] = None) -> Optional[str]:
    for c in candidates:
        if not c:
            continue
        if os.path.isabs(c) and os.path.isfile(c):
            return c
        found = shutil.which(c)
        if found:
            return found
        if sys.platform != "win32" and not os.path.sep in c:
            for d in _POSIX_EXTRA_BIN_DIRS:
                cand = os.path.join(d, c)
                if os.path.isfile(cand) and os.access(cand, os.X_OK):
                    return cand
    if winget_name and sys.platform == "win32":
        wg = _find_in_winget(winget_name)
        if wg:
            return wg
    return None


def discover_tools() -> Dict[str, Optional[str]]:
    """Locate yt-dlp, aria2c, ffmpeg, ffprobe, deno, node, and (Windows) IDMan.exe."""
    if sys.platform != "win32":
        return {
            "yt_dlp": _find_exe(["yt-dlp"]),
            "aria2c": _find_exe(["aria2c"]),
            "ffmpeg": _find_exe(["ffmpeg"]),
            "ffprobe": _find_exe(["ffprobe"]),
            "deno": _find_exe(["deno"]),
            "node": _find_exe(["node", "nodejs"]),
            "idm": None,
            "platform": sys.platform,
            "supports_idm": False,
        }

    prog_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    prog = os.environ.get("ProgramFiles", r"C:\Program Files")
    user_home = os.path.expanduser("~")

    yt_dlp = _find_exe(["yt-dlp.exe", "yt-dlp"], "yt-dlp.exe")
    aria2c = _find_exe(["aria2c.exe", "aria2c"], "aria2c.exe")
    ffmpeg = _find_exe(["ffmpeg.exe", "ffmpeg"], "ffmpeg.exe")
    ffprobe = _find_exe(["ffprobe.exe", "ffprobe"], "ffprobe.exe")
    deno = _find_exe(
        [
            "deno.exe",
            "deno",
            os.path.join(user_home, ".deno", "bin", "deno.exe"),
        ],
        "deno.exe",
    )
    node = _find_exe(
        [
            "node.exe",
            "node",
            r"C:\nvm4w\nodejs\node.exe",
            os.path.join(prog, "nodejs", "node.exe"),
        ],
        "node.exe",
    )
    idm = _find_exe(
        [
            os.path.join(prog_x86, "Internet Download Manager", "IDMan.exe"),
            os.path.join(prog, "Internet Download Manager", "IDMan.exe"),
        ]
    )
    return {
        "yt_dlp": yt_dlp,
        "aria2c": aria2c,
        "ffmpeg": ffmpeg,
        "ffprobe": ffprobe,
        "deno": deno,
        "node": node,
        "idm": idm,
        "platform": sys.platform,
        "supports_idm": True,
    }


def build_subprocess_env(tools: Dict[str, Optional[str]]) -> Dict[str, str]:
    """Build environment with discovered tool directories prepended to PATH."""
    env = os.environ.copy()
    extra_dirs: List[str] = []
    for key in ("yt_dlp", "aria2c", "ffmpeg", "ffprobe", "deno", "node"):
        path = tools.get(key)
        if path:
            d = os.path.dirname(path)
            if d and d not in extra_dirs:
                extra_dirs.append(d)
    if sys.platform != "win32":
        for d in _POSIX_EXTRA_BIN_DIRS:
            if d not in extra_dirs and os.path.isdir(d):
                extra_dirs.append(d)
    if extra_dirs:
        env["PATH"] = os.pathsep.join(extra_dirs) + os.pathsep + env.get("PATH", "")
    if sys.platform == "darwin" and not env.get("SSL_CERT_FILE") and os.path.isfile("/etc/ssl/cert.pem"):
        env["SSL_CERT_FILE"] = "/etc/ssl/cert.pem"
    env["PYTHONUTF8"] = "1"
    return env


def _get_hw_h264_encoder_candidates(
    ffmpeg_exe: Optional[str],
    env: Optional[Dict[str, str]] = None,
) -> List[str]:
    """Probe ffmpeg once per binary path for platform-appropriate hardware H.264 encoders."""
    if not ffmpeg_exe:
        return []
    cached = _FFMPEG_HW_ENCODERS_CACHE.get(ffmpeg_exe)
    if cached is not None:
        return list(cached)

    if sys.platform == "darwin":
        priority = ["h264_videotoolbox"]
    elif sys.platform == "win32":
        priority = ["h264_nvenc", "h264_qsv", "h264_amf"]
    elif sys.platform.startswith("linux"):
        priority = ["h264_nvenc"]
        if os.path.exists("/dev/dri/renderD128"):
            priority.append("h264_vaapi")
    else:
        priority = []

    if not priority:
        _FFMPEG_HW_ENCODERS_CACHE[ffmpeg_exe] = []
        return []

    try:
        res = subprocess.run(
            [ffmpeg_exe, "-hide_banner", "-encoders"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            env=env,
            creationflags=CREATE_NO_WINDOW,
        )
        if res.returncode != 0:
            return []
        out = res.stdout or ""
        found = [enc for enc in priority if re.search(rf"\b{re.escape(enc)}\b", out)]
        _FFMPEG_HW_ENCODERS_CACHE[ffmpeg_exe] = found
        return list(found)
    except Exception:
        return []


def _hw_h264_codec_args(encoder: str) -> List[str]:
    """Return H.264 video codec flags for a hardware encoder or libx264 software fallback."""
    if encoder == "h264_videotoolbox":
        return [
            "-c:v:0", "h264_videotoolbox", "-q:v:0", "62",
            "-pix_fmt:v:0", "yuv420p", "-profile:v:0", "high", "-tag:v:0", "avc1",
        ]
    if encoder == "h264_nvenc":
        return [
            "-c:v:0", "h264_nvenc", "-preset", "p4", "-cq", "21",
            "-pix_fmt:v:0", "yuv420p", "-profile:v:0", "high", "-tag:v:0", "avc1",
        ]
    if encoder == "h264_qsv":
        return [
            "-c:v:0", "h264_qsv", "-global_quality", "21",
            "-pix_fmt:v:0", "yuv420p", "-profile:v:0", "high", "-tag:v:0", "avc1",
        ]
    if encoder == "h264_amf":
        return [
            "-c:v:0", "h264_amf", "-rc", "cqp", "-qp_i", "21", "-qp_p", "21",
            "-pix_fmt:v:0", "yuv420p", "-profile:v:0", "high", "-tag:v:0", "avc1",
        ]
    if encoder == "h264_vaapi":
        return [
            "-c:v:0", "h264_vaapi", "-qp", "21",
            "-profile:v:0", "high", "-tag:v:0", "avc1",
        ]
    return [
        "-c:v:0", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt:v:0", "yuv420p", "-profile:v:0", "high", "-tag:v:0", "avc1",
    ]


def _vaapi_input_args(encoder: str) -> List[str]:
    return ["-vaapi_device", "/dev/dri/renderD128"] if encoder == "h264_vaapi" else []


_PYTHON_EXE_NAME_RE = re.compile(r"^python(?:\d+(?:\.\d+)*)?(?:\.exe)?$", re.IGNORECASE)


def _iter_whisper_pythons() -> List[str]:
    """Return deduplicated candidate Python interpreters across venvs/uv/system installs."""
    raw_cands: List[str] = []
    if sys.executable:
        raw_cands.append(sys.executable)
    if sys.platform != "win32":
        for tool_name in ("mlx-whisper", "faster-whisper", "openai-whisper"):
            raw_cands.extend(
                sorted(
                    glob.glob(os.path.expanduser(f"~/.local/share/uv/tools/{tool_name}/bin/python*")),
                    reverse=True,
                )
            )
        raw_cands.extend(
            sorted(glob.glob(os.path.expanduser("~/Library/Python/3.*/bin/python3")), reverse=True)
        )
        raw_cands.extend(sorted(glob.glob("/opt/homebrew/bin/python3*"), reverse=True))
        raw_cands.extend(sorted(glob.glob("/usr/local/bin/python3*"), reverse=True))
        raw_cands.append(os.path.expanduser("~/.pyenv/shims/python3"))
    else:
        user_prof = os.environ.get("USERPROFILE") or os.path.expanduser("~")
        local_app = os.environ.get("LOCALAPPDATA") or ""
        for tool_name in ("faster-whisper", "openai-whisper"):
            raw_cands.append(
                os.path.join(user_prof, "AppData", "Roaming", "uv", "tools", tool_name, "Scripts", "python.exe")
            )
        if local_app:
            raw_cands.extend(
                sorted(glob.glob(os.path.join(local_app, "uv", "tools", "*", "Scripts", "python.exe")), reverse=True)
            )
            raw_cands.extend(
                sorted(glob.glob(os.path.join(local_app, "Programs", "Python", "Python3*", "python.exe")), reverse=True)
            )

    out: List[str] = []
    seen: set[str] = set()
    for cand in raw_cands:
        if not cand or not isinstance(cand, str):
            continue
        base = os.path.basename(cand)
        if not _PYTHON_EXE_NAME_RE.match(base):
            continue
        abs_cand = os.path.abspath(cand)
        key = os.path.normcase(abs_cand)
        if key in seen:
            continue
        if not os.path.isfile(abs_cand):
            continue
        if sys.platform != "win32" and not os.access(abs_cand, os.X_OK):
            continue
        seen.add(key)
        out.append(abs_cand)
    return out


def _probe_python_module(py_exe: str, mod_name: str) -> bool:
    """Return True if mod_name is importable inside py_exe without executing module code."""
    if not py_exe or not mod_name:
        return False
    try:
        res = subprocess.run(
            [
                py_exe,
                "-c",
                "import importlib.util,sys;sys.exit(0 if importlib.util.find_spec(sys.argv[1]) else 1)",
                mod_name,
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=4,
            creationflags=CREATE_NO_WINDOW,
        )
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _read_script_shebang_python(script_path: str) -> Optional[str]:
    """Extract the Python interpreter from a CLI wrapper script's #! line, if present."""
    if not script_path or not os.path.isfile(script_path):
        return None
    try:
        with open(script_path, "rb") as f:
            head = f.read(512)
    except OSError:
        return None
    if not head.startswith(b"#!"):
        return None
    first_line = head.splitlines()[0][2:].decode("utf-8", errors="replace").strip()
    if not first_line:
        return None
    try:
        parts = shlex.split(first_line)
    except ValueError:
        parts = first_line.split()
    if not parts:
        return None
    cand = parts[0]
    if os.path.basename(cand) == "env":
        idx = 1
        while idx < len(parts) and parts[idx].startswith("-"):
            idx += 1
        if idx >= len(parts):
            return None
        cand = _find_exe([parts[idx]]) or ""
    if not cand or not os.path.isfile(cand):
        return None
    if sys.platform != "win32" and not os.access(cand, os.X_OK):
        return None
    return cand


def _find_whisper_cpp_model(preferred_model: Optional[str] = None) -> Optional[str]:
    """Locate a non-empty ggml-*.bin model file for whisper.cpp."""
    env_model = os.environ.get("WHISPER_CPP_MODEL", "").strip()
    if env_model:
        expanded = os.path.abspath(os.path.expandvars(os.path.expanduser(env_model)))
        try:
            if os.path.isfile(expanded) and os.path.getsize(expanded) > 0:
                return expanded
        except OSError:
            pass

    search_dirs = [
        os.path.expanduser("~/.cache/whisper"),
        "/opt/homebrew/share/whisper-cpp",
        os.path.expanduser("~/.local/share/whisper-cpp"),
    ]
    candidates: List[str] = []
    for d in search_dirs:
        if not os.path.isdir(d):
            continue
        for fp in sorted(glob.glob(os.path.join(d, "ggml-*.bin"))):
            try:
                if os.path.isfile(fp) and os.path.getsize(fp) > 0:
                    candidates.append(fp)
            except OSError:
                continue
    if not candidates:
        return None
    if preferred_model:
        pref_prefix = f"ggml-{preferred_model.lower()}"
        for fp in candidates:
            if os.path.basename(fp).lower().startswith(pref_prefix):
                return fp
    return candidates[0]


def _whisper_install_command() -> str:
    has_uv = bool(_find_exe(["uv", "uv.exe"] if sys.platform == "win32" else ["uv"]))
    if sys.platform == "darwin" and (platform.machine() or "").lower() == "arm64":
        return "uv tool install --python 3.12 mlx-whisper" if has_uv else "pip3 install --user mlx-whisper"
    if sys.platform == "win32":
        return "uv tool install --python 3.12 faster-whisper" if has_uv else "pip install --user faster-whisper"
    return "uv tool install --python 3.12 faster-whisper" if has_uv else "pip3 install --user faster-whisper"


def clear_whisper_backend_cache() -> None:
    with _WHISPER_DISCOVERY_LOCK:
        _WHISPER_BACKEND_CACHE["ts"] = 0.0
        _WHISPER_BACKEND_CACHE["data"] = None


def discover_whisper_backend(force_refresh: bool = False) -> Dict[str, Any]:
    """Discover local Whisper transcription backend (cached 30s)."""
    with _WHISPER_DISCOVERY_LOCK:
        now = time.monotonic()
        cached = _WHISPER_BACKEND_CACHE.get("data")
        if not force_refresh and isinstance(cached, dict) and (now - float(_WHISPER_BACKEND_CACHE.get("ts") or 0.0)) < _WHISPER_CACHE_TTL:
            return dict(cached)

        install_cmd = _whisper_install_command()
        pythons = _iter_whisper_pythons()
        probe_cache: Dict[Tuple[str, str], bool] = {}

        def _has_mod(py_exe: str, mod_name: str) -> bool:
            key = (py_exe, mod_name)
            if key not in probe_cache:
                probe_cache[key] = _probe_python_module(py_exe, mod_name)
            return probe_cache[key]

        result: Dict[str, Any] = {
            "available": False,
            "backend": None,
            "python_exe": None,
            "cli_exe": None,
            "model_path": None,
            "install_cmd": install_cmd,
        }

        # 1. Apple Silicon macOS -> mlx_whisper
        if sys.platform == "darwin" and (platform.machine() or "").lower() == "arm64":
            mlx_cli = _find_exe(["mlx_whisper"])
            if mlx_cli:
                sb_py = _read_script_shebang_python(mlx_cli)
                if sb_py and _has_mod(sb_py, "mlx_whisper"):
                    result.update({"available": True, "backend": "mlx_whisper", "python_exe": sb_py, "cli_exe": mlx_cli})
                else:
                    try:
                        hres = subprocess.run(
                            [mlx_cli, "--help"],
                            stdin=subprocess.DEVNULL,
                            capture_output=True,
                            timeout=4,
                            creationflags=CREATE_NO_WINDOW,
                        )
                        if hres.returncode == 0:
                            result.update({"available": True, "backend": "mlx_whisper", "cli_exe": mlx_cli})
                    except (OSError, subprocess.SubprocessError):
                        pass
            if not result["available"]:
                for py_exe in pythons:
                    if _has_mod(py_exe, "mlx_whisper"):
                        result.update({"available": True, "backend": "mlx_whisper", "python_exe": py_exe})
                        break

        # 2. faster_whisper (Python module or faster-whisper-xxl CLI)
        if not result["available"]:
            for py_exe in pythons:
                if _has_mod(py_exe, "faster_whisper"):
                    result.update({"available": True, "backend": "faster_whisper", "python_exe": py_exe})
                    break
            if not result["available"]:
                fw_xxl = _find_exe(["faster-whisper-xxl", "faster-whisper-xxl.exe"] if sys.platform == "win32" else ["faster-whisper-xxl"])
                if fw_xxl:
                    result.update({"available": True, "backend": "faster_whisper", "cli_exe": fw_xxl})

        # 3. openai_whisper (whisper Python module or CLI confirming --output_format)
        if not result["available"]:
            w_cli = _find_exe(["whisper", "whisper.exe"] if sys.platform == "win32" else ["whisper"])
            if w_cli:
                sb_py = _read_script_shebang_python(w_cli)
                if sb_py and _has_mod(sb_py, "whisper"):
                    result.update({"available": True, "backend": "openai_whisper", "python_exe": sb_py, "cli_exe": w_cli})
                else:
                    try:
                        hres = subprocess.run(
                            [w_cli, "--help"],
                            stdin=subprocess.DEVNULL,
                            capture_output=True,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=4,
                            creationflags=CREATE_NO_WINDOW,
                        )
                        help_txt = (hres.stdout or "") + "\n" + (hres.stderr or "")
                        if "--output_format" in help_txt:
                            result.update({"available": True, "backend": "openai_whisper", "cli_exe": w_cli})
                    except (OSError, subprocess.SubprocessError):
                        pass
            if not result["available"]:
                for py_exe in pythons:
                    if _has_mod(py_exe, "whisper"):
                        result.update({"available": True, "backend": "openai_whisper", "python_exe": py_exe})
                        break

        # 4. whisper.cpp (whisper-cli / whisper-cpp + valid ggml-*.bin model)
        if not result["available"]:
            wcpp_cli = _find_exe(
                ["whisper-cli", "whisper-cpp", "whisper-cli.exe", "whisper-cpp.exe"]
                if sys.platform == "win32"
                else ["whisper-cli", "whisper-cpp"]
            )
            wcpp_model = _find_whisper_cpp_model() if wcpp_cli else None
            if wcpp_cli and wcpp_model:
                result.update({"available": True, "backend": "whisper_cpp", "cli_exe": wcpp_cli, "model_path": wcpp_model})

        _WHISPER_BACKEND_CACHE["ts"] = time.monotonic()
        _WHISPER_BACKEND_CACHE["data"] = dict(result)
        return dict(result)


def get_tool_status() -> Dict[str, Any]:
    tools = discover_tools()
    env = build_subprocess_env(tools)
    yt_ver = None
    aria_ver = None
    hw_cands = _get_hw_h264_encoder_candidates(tools["ffmpeg"], env=env) if tools.get("ffmpeg") else []
    whisper_info = discover_whisper_backend()
    if tools["yt_dlp"]:
        try:
            res = subprocess.run(
                [tools["yt_dlp"], "--version"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=5,
                env=env,
                creationflags=CREATE_NO_WINDOW,
            )
            if res.returncode == 0:
                yt_ver = res.stdout.strip()
        except Exception:
            pass
    if tools["aria2c"]:
        try:
            res = subprocess.run(
                [tools["aria2c"], "--version"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=5,
                env=env,
                creationflags=CREATE_NO_WINDOW,
            )
            if res.returncode == 0 and res.stdout:
                aria_ver = res.stdout.splitlines()[0].strip()
        except Exception:
            pass
    return {
        "yt_dlp": bool(tools["yt_dlp"]),
        "yt_dlp_version": yt_ver,
        "yt_dlp_path": tools["yt_dlp"],
        "aria2c": bool(tools["aria2c"]),
        "aria2c_version": aria_ver,
        "ffmpeg": bool(tools.get("ffmpeg")),
        "ffprobe": bool(tools.get("ffprobe")),
        "hw_encoder": (hw_cands[0] if hw_cands else None),
        "deno": bool(tools.get("deno")),
        "node": bool(tools.get("node")),
        "idm": bool(tools.get("idm")),
        "idm_path": tools["idm"],
        "platform": tools.get("platform") or sys.platform,
        "supports_idm": bool(tools.get("supports_idm", sys.platform == "win32")),
        "whisper": bool(whisper_info.get("available")),
        "whisper_backend": whisper_info.get("backend"),
        "whisper_install_cmd": whisper_info.get("install_cmd"),
    }


def send_msg(payload: Dict[str, Any]) -> None:
    """Send a Native Messaging JSON frame to stdout."""
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    header = struct.pack("<I", len(encoded))
    with SEND_LOCK:
        sys.stdout.buffer.write(header)
        sys.stdout.buffer.write(encoded)
        sys.stdout.buffer.flush()


def read_msg() -> Optional[Dict[str, Any]]:
    """Read one Native Messaging JSON frame from stdin. Returns None on EOF."""
    raw_len = sys.stdin.buffer.read(4)
    if not raw_len or len(raw_len) < 4:
        return None
    msg_len = struct.unpack("<I", raw_len)[0]
    if msg_len == 0 or msg_len > 16 * 1024 * 1024:
        raise ValueError(f"Invalid message length: {msg_len}")
    chunks: List[bytes] = []
    remaining = msg_len
    while remaining > 0:
        chunk = sys.stdin.buffer.read(remaining)
        if not chunk:
            return None
        chunks.append(chunk)
        remaining -= len(chunk)
    return json.loads(b"".join(chunks).decode("utf-8"))


def _supports_js_runtimes(ytdlp_path: str, env: Optional[Dict[str, str]] = None) -> bool:
    cached = _JS_RUNTIME_SUPPORT_CACHE.get(ytdlp_path)
    if cached is not None:
        return cached
    try:
        res = subprocess.run(
            [ytdlp_path, "--help"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            env=env,
            creationflags=CREATE_NO_WINDOW,
        )
        if res.returncode == 0 and res.stdout:
            supported = "--js-runtimes" in res.stdout
            _JS_RUNTIME_SUPPORT_CACHE[ytdlp_path] = supported
            return supported
    except Exception:
        pass
    return False


def _base_ytdlp_cmd(tools: Dict[str, Optional[str]]) -> List[str]:
    if not tools.get("yt_dlp"):
        raise RuntimeError("Chưa tìm thấy yt-dlp trên máy.")
    cmd = [tools["yt_dlp"]]
    runtimes: List[str] = []
    if tools.get("deno"):
        runtimes.append(f"deno:{tools['deno']}")
    if tools.get("node"):
        runtimes.append(f"node:{tools['node']}")
    if runtimes and _supports_js_runtimes(tools["yt_dlp"], env=build_subprocess_env(tools)):
        cmd.extend(["--js-runtimes", ",".join(runtimes)])
    if tools.get("ffmpeg"):
        cmd.extend(["--ffmpeg-location", os.path.dirname(tools["ffmpeg"])])
    return cmd


def _format_size(num_bytes: Optional[float]) -> Optional[str]:
    if not num_bytes or num_bytes <= 0:
        return None
    units = ["B", "KB", "MB", "GB"]
    val = float(num_bytes)
    idx = 0
    while val >= 1024.0 and idx < len(units) - 1:
        val /= 1024.0
        idx += 1
    return f"{val:.1f} {units[idx]}"


def _run_ytdlp_probe_json(
    tools: Dict[str, Optional[str]],
    env: Dict[str, str],
    url: str,
    cookie_file: Optional[str],
    *,
    referer: Optional[str] = None,
    flat_playlist: bool = False,
    timeout: int = 45,
) -> Dict[str, Any]:
    """Run `yt-dlp --dump-single-json` and return parsed JSON payload."""
    cmd = _base_ytdlp_cmd(tools)
    if cookie_file:
        cmd.extend(["--cookies", cookie_file])
    if referer:
        cmd.extend(["--referer", referer])
    if flat_playlist:
        cmd.extend(["--flat-playlist", "--dump-single-json", "--no-warnings", "--playlist-end", "200", url])
    else:
        cmd.extend(["--dump-single-json", "--no-playlist", "--no-warnings", url])
    res = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
        creationflags=CREATE_NO_WINDOW,
    )
    if res.returncode != 0:
        err = (res.stderr or res.stdout or "Không thể phân tích liên kết.").strip()
        raise RuntimeError(err.splitlines()[-1] if err else "Probe thất bại")
    return json.loads(res.stdout)


def _extract_probe_formats_data(
    info: Dict[str, Any],
    source_url: str,
    *,
    resolved_url: Optional[str] = None,
    resolved_referer: Optional[str] = None,
    fallback_used: bool = False,
) -> Dict[str, Any]:
    raw_formats = info.get("formats") or []
    target_url = resolved_url or info.get("webpage_url") or source_url

    # Deduplicate video formats by (height, high_fps_flag) keeping best mp4/tbr candidate
    video_best: Dict[tuple, Dict[str, Any]] = {}
    audio_candidates: List[Dict[str, Any]] = []

    for f in raw_formats:
        if not isinstance(f, dict) or not f.get("format_id"):
            continue
        proto = (f.get("protocol") or "").lower()
        if proto in ("mhtml",) or (f.get("ext") == "mhtml"):
            continue
        vcodec = f.get("vcodec") or "none"
        acodec = f.get("acodec") or "none"
        ext = f.get("ext") or ""
        size = f.get("filesize") or f.get("filesize_approx")
        is_https = 1 if proto in ("http", "https") else 0

        if vcodec != "none":
            height = f.get("height") or 0
            if height <= 0:
                continue
            fps = f.get("fps") or 30
            high_fps = 1 if fps >= 48 else 0
            has_audio = acodec != "none"
            key = (height, high_fps)

            # Score preference: direct https > m3u8, progressive/mp4/avc1 favored, higher tbr
            ext_score = 2 if ext == "mp4" else (1 if ext == "webm" else 0)
            codec_score = 1 if "avc" in vcodec else 0
            score = (
                is_https,
                1 if has_audio else 0,
                ext_score,
                codec_score,
                float(f.get("tbr") or 0),
            )
            existing = video_best.get(key)
            if existing is None or score > existing["_score"]:
                fps_tag = f"{int(round(fps))}" if high_fps else ""
                label = f"{height}p{fps_tag}"
                video_best[key] = {
                    "_score": score,
                    "format_id": str(f["format_id"]),
                    "label": label,
                    "ext": ext,
                    "protocol": proto,
                    "idm_compatible": bool(is_https),
                    "height": height,
                    "fps": fps,
                    "filesize_approx": size,
                    "size_text": _format_size(size),
                    "has_audio": has_audio,
                    "vcodec": vcodec,
                    "acodec": acodec,
                    "target_url": target_url,
                }
        elif acodec != "none":
            abr = float(f.get("abr") or f.get("tbr") or 0)
            lang = (f.get("language") or "").strip()
            note = (f.get("format_note") or "").strip()
            lang_tag = f" [{lang}]" if lang else ""
            audio_candidates.append({
                "format_id": str(f["format_id"]),
                "label": f"{ext.upper()} {int(round(abr))}kbps{lang_tag}" if abr else f"{ext.upper()}{lang_tag}",
                "ext": ext,
                "language": lang,
                "format_note": note,
                "protocol": proto,
                "idm_compatible": bool(is_https),
                "abr": abr,
                "filesize_approx": size,
                "size_text": _format_size(size),
                "acodec": acodec,
                "target_url": target_url,
            })

    video_formats = sorted(
        video_best.values(),
        key=lambda x: (x["height"], x.get("fps") or 0),
        reverse=True,
    )
    for item in video_formats:
        item.pop("_score", None)

    audio_seen: set[tuple] = set()
    audio_formats: List[Dict[str, Any]] = []
    for a in sorted(
        audio_candidates,
        key=lambda x: (1 if x["idm_compatible"] else 0, 1 if x["ext"] == "m4a" else 0, x["abr"]),
        reverse=True,
    ):
        akey = (a["ext"], a.get("language") or "", int(round(a["abr"] / 16.0)))
        if akey in audio_seen:
            continue
        audio_seen.add(akey)
        audio_formats.append(a)
        if len(audio_formats) >= 8:
            break

    chapters: List[Dict[str, Any]] = []
    for idx, ch in enumerate((info.get("chapters") or [])[:100], start=1):
        if not isinstance(ch, dict):
            continue
        st = ch.get("start_time")
        et = ch.get("end_time")
        if st is None or et is None:
            continue
        chapters.append({
            "index": idx,
            "title": (ch.get("title") or f"Chapter {idx}").strip(),
            "start_time": float(st),
            "end_time": float(et),
        })

    return {
        "title": info.get("title") or "Video",
        "uploader": info.get("uploader") or info.get("channel") or "",
        "duration": info.get("duration"),
        "thumbnail": info.get("thumbnail"),
        "webpage_url": info.get("webpage_url") or source_url,
        "resolved_url": target_url,
        "resolved_referer": resolved_referer or source_url,
        "fallback_used": fallback_used,
        "extractor": info.get("extractor_key") or "",
        "has_playlist_param": "list=" in source_url,
        "video_formats": video_formats,
        "audio_formats": audio_formats,
        "chapters": chapters,
    }


def _normalize_fallback_candidates(raw_items: Optional[List[Any]], default_referer: Optional[str]) -> List[Dict[str, Any]]:
    candidates: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for raw in raw_items or []:
        if isinstance(raw, str):
            raw_url = raw
            raw_meta: Dict[str, Any] = {}
        elif isinstance(raw, dict):
            raw_url = raw.get("url") or ""
            raw_meta = raw
        else:
            continue
        clean_url = _optional_valid_url(raw_url)
        if not clean_url or clean_url in seen:
            continue
        seen.add(clean_url)
        clean_path = clean_url.split("?", 1)[0].split("#", 1)[0].lower()
        ext = str(raw_meta.get("ext") or "").strip().lower()
        if not ext and "." in os.path.basename(clean_path):
            ext = os.path.splitext(clean_path)[1].lstrip(".")
        is_stream = bool(raw_meta.get("is_stream")) or clean_path.endswith((".m3u8", ".mpd"))
        is_audio = bool(raw_meta.get("is_audio")) or clean_path.endswith((".mp3", ".m4a", ".aac", ".ogg", ".opus", ".flac", ".wav"))
        size_raw = raw_meta.get("size")
        try:
            size_val = int(size_raw) if size_raw else None
        except (TypeError, ValueError):
            size_val = None
        candidates.append({
            "url": clean_url,
            "referer": _optional_valid_url(raw_meta.get("referer")) or default_referer,
            "ext": ext or ("m3u8" if is_stream else ("mp3" if is_audio else "mp4")),
            "is_stream": is_stream,
            "is_audio": is_audio,
            "size": size_val,
            "title": str(raw_meta.get("title") or "").strip(),
        })
    candidates.sort(key=lambda c: (1 if c["is_stream"] else 0, 0 if c["is_audio"] else 1, c["size"] or 0), reverse=True)
    return candidates


def _build_direct_detected_formats(
    candidates: List[Dict[str, Any]],
    page_url: str,
    default_referer: Optional[str],
) -> Dict[str, Any]:
    video_formats: List[Dict[str, Any]] = []
    audio_formats: List[Dict[str, Any]] = []
    for idx, c in enumerate(candidates[:15], start=1):
        ext = c["ext"]
        label_name = c["title"]
        if not label_name:
            try:
                seg = urllib.parse.unquote(os.path.basename(urllib.parse.urlparse(c["url"]).path))
                if len(seg) > 38:
                    label_name = f"{seg[:18]}…{seg[-16:]}"
                elif len(seg) >= 3:
                    label_name = seg
                else:
                    label_name = f"Stream #{idx}"
            except Exception:
                label_name = f"Stream #{idx}"
        proto = "mpd" if ext == "mpd" else ("m3u8" if c["is_stream"] else "https")
        entry = {
            "format_id": f"detected_{idx}",
            "label": label_name,
            "ext": ext,
            "protocol": proto,
            "idm_compatible": not c["is_stream"],
            "filesize_approx": c["size"],
            "size_text": _format_size(c["size"]),
            "has_audio": True if c["is_audio"] else None,
            "target_url": c["url"],
            "referer": c["referer"] or default_referer or page_url,
            "is_direct_detected": True,
            "is_audio": c["is_audio"],
        }
        if c["is_audio"]:
            audio_formats.append(entry)
        else:
            video_formats.append(entry)
    return {
        "title": candidates[0]["title"] or "Media",
        "uploader": "",
        "duration": None,
        "thumbnail": None,
        "webpage_url": page_url,
        "resolved_url": candidates[0]["url"],
        "resolved_referer": candidates[0]["referer"] or default_referer or page_url,
        "fallback_used": True,
        "extractor": "DetectedMedia",
        "has_playlist_param": "list=" in page_url,
        "video_formats": video_formats,
        "audio_formats": audio_formats,
        "chapters": [],
    }


def handle_probe_formats(
    url: str,
    cookies_txt: Optional[str] = None,
    fallback_urls: Optional[List[Any]] = None,
    referer: Optional[str] = None,
) -> Dict[str, Any]:
    url = validate_url(url)
    clean_referer = _optional_valid_url(referer)
    tools = discover_tools()
    env = build_subprocess_env(tools)
    cookie_file = _write_ephemeral_cookies(cookies_txt)
    candidates = _normalize_fallback_candidates(fallback_urls, clean_referer or url)
    deadline = time.monotonic() + 38.0
    primary_err: Optional[Exception] = None
    try:
        try:
            primary_timeout = 18 if candidates else 35
            info = _run_ytdlp_probe_json(
                tools,
                env,
                url,
                cookie_file,
                referer=clean_referer,
                flat_playlist=False,
                timeout=primary_timeout,
            )
            parsed = _extract_probe_formats_data(
                info,
                url,
                resolved_url=info.get("webpage_url") or url,
                resolved_referer=clean_referer or url,
                fallback_used=False,
            )
            if parsed["video_formats"] or parsed["audio_formats"]:
                return parsed
        except Exception as exc:
            primary_err = exc

        if candidates:
            for cand in [c for c in candidates if c["is_stream"]][:3]:
                remaining = deadline - time.monotonic()
                if remaining < 3.0:
                    break
                try:
                    fb_info = _run_ytdlp_probe_json(
                        tools,
                        env,
                        cand["url"],
                        cookie_file,
                        referer=cand["referer"] or clean_referer or url,
                        flat_playlist=False,
                        timeout=max(3, min(12, int(remaining))),
                    )
                    fb_parsed = _extract_probe_formats_data(
                        fb_info,
                        url,
                        resolved_url=cand["url"],
                        resolved_referer=cand["referer"] or clean_referer or url,
                        fallback_used=True,
                    )
                    if fb_parsed["video_formats"] or fb_parsed["audio_formats"]:
                        return fb_parsed
                except Exception:
                    continue
            return _build_direct_detected_formats(candidates, url, clean_referer)

        if primary_err is not None:
            msg = str(primary_err)
            if "Unsupported URL" in msg:
                raise RuntimeError(
                    "Trang này không hỗ trợ quét định dạng trực tiếp từ URL trang — hãy phát video/nhạc rồi bấm lại Formats hoặc tải ở mục Media phát hiện được."
                ) from primary_err
            raise primary_err
        return _extract_probe_formats_data({}, url, resolved_url=url, resolved_referer=clean_referer or url)
    finally:
        _remove_ephemeral_cookie_file(cookie_file)


def handle_probe_playlist(
    url: str,
    cookies_txt: Optional[str] = None,
    fallback_items: Optional[List[Any]] = None,
    referer: Optional[str] = None,
) -> Dict[str, Any]:
    url = validate_url(url)
    clean_referer = _optional_valid_url(referer)
    tools = discover_tools()
    env = build_subprocess_env(tools)
    cookie_file = _write_ephemeral_cookies(cookies_txt)
    entries: List[Dict[str, Any]] = []
    info: Dict[str, Any] = {}
    primary_err: Optional[Exception] = None
    has_fallbacks = bool(fallback_items)
    try:
        try:
            info = _run_ytdlp_probe_json(
                tools,
                env,
                url,
                cookie_file,
                referer=clean_referer,
                flat_playlist=True,
                timeout=22 if has_fallbacks else 38,
            )
            base_page_url = _optional_valid_url(info.get("webpage_url")) or url
            is_yt_playlist = _is_youtube_host(urllib.parse.urlparse(url).hostname) or (
                "youtube" in str(info.get("extractor_key") or info.get("extractor") or "").lower()
            )
            for e in (info.get("entries") or [])[:200]:
                if not isinstance(e, dict):
                    continue
                e_url = str(e.get("webpage_url") or e.get("url") or "").strip()
                vid_id = str(e.get("id") or "").strip()
                is_yt_entry = is_yt_playlist or (
                    "youtube" in str(e.get("ie_key") or e.get("extractor") or "").lower()
                )
                if e_url and not e_url.startswith(("http://", "https://")):
                    if is_yt_entry and vid_id and "/" not in e_url:
                        e_url = f"https://www.youtube.com/watch?v={vid_id}"
                    elif e_url.startswith("//"):
                        scheme = urllib.parse.urlparse(base_page_url).scheme or "https"
                        e_url = f"{scheme}:{e_url}"
                    elif e_url.startswith(("/", "./", "../")) or ("/" in e_url and " " not in e_url):
                        e_url = urllib.parse.urljoin(base_page_url, e_url)
                    elif is_yt_entry and vid_id:
                        e_url = f"https://www.youtube.com/watch?v={vid_id}"
                elif not e_url and is_yt_entry and vid_id:
                    e_url = f"https://www.youtube.com/watch?v={vid_id}"
                clean_e_url = _optional_valid_url(e_url)
                if not clean_e_url:
                    continue
                entries.append({
                    "id": vid_id,
                    "title": (e.get("title") or vid_id or clean_e_url).strip(),
                    "url": clean_e_url,
                    "duration": e.get("duration"),
                    "uploader": e.get("uploader") or e.get("channel") or "",
                })
        except Exception as exc:
            primary_err = exc
    finally:
        _remove_ephemeral_cookie_file(cookie_file)

    if entries:
        return {
            "is_playlist": True,
            "source": "ytdlp",
            "title": info.get("title") or "Playlist",
            "count": len(entries),
            "entries": entries,
        }

    fb_entries: List[Dict[str, Any]] = []
    seen_fb: set[str] = set()
    for idx, raw in enumerate(fallback_items or [], start=1):
        if isinstance(raw, str):
            raw_url, raw_title, raw_ref, raw_ext, raw_audio = raw, "", clean_referer or url, "", False
        elif isinstance(raw, dict):
            raw_url = raw.get("url") or ""
            raw_title = str(raw.get("title") or "").strip()
            raw_ref = _optional_valid_url(raw.get("referer")) or clean_referer or url
            raw_ext = str(raw.get("ext") or "").strip().upper()
            raw_audio = bool(raw.get("is_audio"))
        else:
            continue
        clean_u = _optional_valid_url(raw_url)
        if not clean_u or clean_u in seen_fb:
            continue
        seen_fb.add(clean_u)
        if not raw_title:
            try:
                seg = urllib.parse.unquote(os.path.basename(urllib.parse.urlparse(clean_u).path))
                raw_title = seg if len(seg) >= 3 else f"Item #{idx}"
            except Exception:
                raw_title = f"Item #{idx}"
        fb_entries.append({
            "id": str(idx),
            "title": raw_title,
            "url": clean_u,
            "referer": raw_ref,
            "ext": raw_ext,
            "is_audio": raw_audio,
            "use_title_filename": True,
        })
        if len(fb_entries) >= 200:
            break

    if fb_entries:
        return {
            "is_playlist": True,
            "source": "detected",
            "title": "Playlist",
            "count": len(fb_entries),
            "entries": fb_entries,
        }

    if primary_err is not None:
        log(f"probe_playlist empty fallback url={_redact_url(url)} (raw_fallback_count={len(fallback_items or [])})")
        msg = str(primary_err)
        if "Unsupported URL" in msg:
            raise RuntimeError(
                "Trang này chưa có danh sách phát trực tiếp — hãy bấm Play hoặc cuộn trang để extension bắt đủ các tập/bài nhạc rồi mở lại Playlist."
            ) from primary_err
        raise primary_err

    return {
        "is_playlist": False,
        "source": "ytdlp",
        "title": info.get("title") or "Playlist",
        "count": 0,
        "entries": [],
    }


def parse_progress_line(line: str, job: Dict[str, Any], base_dir: Optional[str] = None) -> bool:
    """Parse yt-dlp or aria2c stdout line and update job dict. Returns True if meaningful update."""
    text = line.strip()
    if not text:
        return False

    def _abs_path(raw_path: str) -> str:
        if base_dir and raw_path and not os.path.isabs(raw_path):
            return os.path.abspath(os.path.join(base_dir, raw_path))
        return raw_path

    if text.startswith(FINAL_FILE_MARKER):
        path = _abs_path(text[len(FINAL_FILE_MARKER):].strip())
        if path:
            job["final_file"] = path
            job["filename"] = os.path.basename(path)
            staged_clips = job.setdefault("staged_clip_files", [])
            if path not in staged_clips:
                staged_clips.append(path)
            return True

    if text.startswith(IS_LIVE_MARKER):
        live_flag = text[len(IS_LIVE_MARKER):].strip().lower()
        if live_flag == "true":
            job["is_live"] = True
            if job.get("id") not in LIVE_STOPPING_JOBS:
                job["stage"] = "recording_live"
                _set_job_status(job, "🔴 Đang ghi hình trực tiếp (Live)...", "recording_live")
            return True
        if live_flag == "false" and not job.get("is_live"):
            job["is_live"] = False
        return False

    if "Checking m3u8 live status" in text:
        job["is_live"] = True
        if job.get("id") not in LIVE_STOPPING_JOBS:
            job["stage"] = "recording_live"
            _set_job_status(job, "🔴 Đang ghi hình trực tiếp (Live)...", "recording_live")
        return True

    m = YTDLP_PROGRESS_RE.search(text)
    if m:
        job["stage"] = "downloading"
        job["progress"] = min(99.9, float(m.group(1)))
        job["total_size"] = m.group(2)
        job["speed"] = m.group(3) or job.get("speed") or ""
        job["eta"] = m.group(4) or ""
        _set_job_status(job, f"Đang tải {job['progress']:.1f}%", "downloading", pct=f"{job['progress']:.1f}")
        return True

    m = ARIA2_PROGRESS_RE.search(text)
    if m:
        dl_rate = m.group(5)
        if dl_rate and not dl_rate.endswith("/s"):
            dl_rate = f"{dl_rate}/s"
        job["stage"] = "downloading"
        job["progress"] = min(99.9, float(m.group(3)))
        job["total_size"] = m.group(2)
        job["connections"] = int(m.group(4))
        job["speed"] = dl_rate
        job["eta"] = m.group(6) or ""
        _set_job_status(
            job,
            f"aria2c ({m.group(4)} luồng) {job['progress']:.1f}%",
            "aria2_downloading",
            conns=m.group(4),
            pct=f"{job['progress']:.1f}",
        )
        return True

    m = MERGER_RE.search(text)
    if m:
        dest = _abs_path(m.group(1).strip())
        job["stage"] = "merging"
        job["progress"] = 99.0
        job["final_file"] = dest
        job["filename"] = os.path.basename(dest)
        job["speed"] = ""
        job["eta"] = ""
        _set_job_status(job, "Đang ghép hình & tiếng (ffmpeg)...", "merging")
        return True

    m = EXTRACT_DEST_RE.search(text)
    if m:
        dest = _abs_path(m.group(1).strip())
        job["stage"] = "converting"
        job["progress"] = 99.0
        job["final_file"] = dest
        job["filename"] = os.path.basename(dest)
        _set_job_status(job, "Đang chuyển đổi âm thanh...", "converting")
        return True

    if "[EmbedSubtitle]" in text or "[Metadata]" in text:
        job["stage"] = "postprocessing"
        job["progress"] = 99.5
        _set_job_status(job, "Đang xử lý phụ đề / metadata...", "postprocessing")
        return True

    m = ALREADY_DOWNLOADED_RE.search(text)
    if m:
        dest = _abs_path(m.group(1).strip())
        if os.path.isabs(dest):
            job["final_file"] = dest
            job["filename"] = os.path.basename(dest)
            staged_clips = job.setdefault("staged_clip_files", [])
            if dest not in staged_clips:
                staged_clips.append(dest)
        raw_j_secs = (job.get("params") or {}).get("sections") or []
        if isinstance(raw_j_secs, list) and len(raw_j_secs) > 1:
            done_clips = len(job.get("staged_clip_files") or [])
            if done_clips < len(raw_j_secs):
                job["stage"] = "clipping"
                job["progress"] = round(min(99.0, (done_clips / len(raw_j_secs)) * 100.0), 1)
                _set_job_status(
                    job,
                    f"Đang cắt đoạn {done_clips}/{len(raw_j_secs)} ({job['progress']:.1f}%)",
                    "clipping_multi",
                    cur=done_clips,
                    tot=len(raw_j_secs),
                    pct=f"{job['progress']:.1f}",
                )
                return True
        job["saw_already_exists"] = True
        job["progress"] = 100.0
        _set_job_status(job, "Tệp đã tồn tại sẵn.", "already_exists")
        return True

    m = FFMPEG_PROGRESS_RE.search(text)
    if m:
        size_str = m.group(1)
        time_str = m.group(2)
        speed_str = (m.group(4) or "").strip()
        if time_str.startswith("-"):
            cur_sec = 0.0
        else:
            cur_sec = max(0.0, _parse_time_seconds(time_str) or 0.0)
        done_clips = len(job.get("staged_clip_files") or [])
        if done_clips > 0:
            j_params = job.get("params") or {}
            raw_j_secs = j_params.get("sections") or []
            is_gif_preset = (job.get("preset") or j_params.get("preset")) == "clip_gif"
            if isinstance(raw_j_secs, list) and len(raw_j_secs) > 1:
                for prev_s in raw_j_secs[:done_clips]:
                    eff_prev = _resolve_gif_section(prev_s) if is_gif_preset else prev_s
                    pd = _parse_section_duration(eff_prev)
                    if pd and pd > 0:
                        cur_sec += pd
        sec_dur = job.get("section_duration")
        clean_speed = speed_str if (speed_str and speed_str.upper() != "N/A") else ""
        eta_str = ""
        if sec_dur and sec_dur > 0:
            pct = min(99.0, max(1.0, (cur_sec / float(sec_dur)) * 100.0))
            sp_m = re.match(r"^(\d+(?:\.\d+)?)x$", clean_speed, re.IGNORECASE)
            if sp_m:
                sp_x = float(sp_m.group(1))
                if sp_x > 0:
                    eta_str = _format_mmss(max(0.0, (float(sec_dur) - cur_sec) / sp_x))
            cur_lbl = _format_mmss(cur_sec)
            tot_lbl = _format_mmss(float(sec_dur))
            spd_part = f" · {clean_speed}" if clean_speed else ""
            job["progress"] = round(pct, 1)
            _set_job_status(
                job,
                f"Đang cắt đoạn {pct:.1f}% ({cur_lbl}/{tot_lbl}{spd_part})",
                "clipping",
                pct=f"{pct:.1f}",
                cur=cur_lbl,
                tot=tot_lbl,
            )
            job["stage"] = "clipping"
        elif job.get("is_live"):
            job["progress"] = max(float(job.get("progress") or 0), 5.0)
            spd_part = f" · {clean_speed}" if clean_speed else ""
            cur_lbl = _format_mmss(cur_sec)
            if job.get("id") in LIVE_STOPPING_JOBS or job.get("stage") == "stopping_live":
                job["stage"] = "stopping_live"
                _set_job_status(job, "⏹ Đang dừng & hoàn thiện video Live...", "stopping_live")
            else:
                job["stage"] = "recording_live"
                _set_job_status(
                    job,
                    f"🔴 Đang ghi Live {cur_lbl} ({size_str}{spd_part})",
                    "recording_live_time",
                    cur=cur_lbl,
                    size=size_str,
                )
        else:
            job["progress"] = max(float(job.get("progress") or 0), 5.0)
            spd_part = f" · {clean_speed}" if clean_speed else ""
            cur_lbl = _format_mmss(cur_sec)
            _set_job_status(job, f"Đang cắt đoạn ({cur_lbl}{spd_part})", "clipping_open", cur=cur_lbl)
            job["stage"] = "clipping"
        job["total_size"] = size_str
        job["speed"] = clean_speed
        job["eta"] = eta_str
        return True

    if DOWNLOAD_DEST_RE.search(text):
        m = DOWNLOAD_DEST_RE.search(text)
        dest = m.group(1).strip()
        temp_files = job.setdefault("temp_files", [])
        if dest not in temp_files:
            temp_files.append(dest)
        if not job.get("final_file"):
            job["final_file"] = dest
            job["filename"] = os.path.basename(dest)
        if job.get("stage") in ("starting", "extracting", "fallback"):
            if job.get("section_duration"):
                job["stage"] = "clipping"
                _set_job_status(job, "Đang chuẩn bị cắt đoạn media (ffmpeg)...", "connecting")
            else:
                job["stage"] = "downloading"
                _set_job_status(job, "Đang tải luồng media...", "connecting")
        _bump_rev(job)
        return True

    if "[ThumbnailsConvertor]" in text or "[EmbedThumbnail]" in text:
        job["stage"] = "postprocessing"
        job["progress"] = max(float(job.get("progress") or 0), 99.6)
        _set_job_status(job, "Đang nhúng ảnh bìa vào tệp...", "embed_thumb")
        return True

    if "[Fixup" in text:
        job["stage"] = "postprocessing"
        job["progress"] = max(float(job.get("progress") or 0), 99.3)
        _set_job_status(job, "Đang hoàn thiện cấu trúc tệp...", "fixup")
        return True

    if job.get("stage") in ("starting", "extracting", "fallback"):
        if "[jsc:" in text or "Solving JS challenges" in text:
            job["stage"] = "extracting"
            _set_job_status(job, "Đang giải mã luồng YouTube...", "decoding")
            return True
        if re.search(r"Downloading \d+ time ranges:", text) or ("[info]" in text and "Downloading " in text and "format(s):" in text):
            _set_job_status(
                job,
                "Đang kết nối luồng & chuẩn bị cắt đoạn..."
                if job.get("section_duration")
                else "Đang kết nối luồng media & bắt đầu tải...",
                "connecting",
            )
            return True
        if "[youtube]" in text or "Extracting URL:" in text or "Downloading webpage" in text:
            job["stage"] = "extracting"
            _set_job_status(job, "Đang phân tích liên kết & lấy luồng...", "extracting")
            return True

    return False


def _bump_rev_if(changed: bool, job: Dict[str, Any]) -> bool:
    if changed:
        _bump_rev(job)
    return changed


def _resolve_gif_section(section: Optional[str]) -> str:
    """Ensure clip_gif always downloads a bounded clip (*0-20 default, 30s cap on *-inf, 45s cap on long spans)."""
    if not section or not isinstance(section, str) or not section.strip():
        return "*0-20"
    cleaned = section.strip()
    parts = cleaned.lstrip("*").split("-", 1)
    if len(parts) == 2:
        s_tok = parts[0].strip()
        e_raw = parts[1].strip()
        s_sec = _parse_time_seconds(s_tok)
        if s_sec is not None:
            if e_raw.lower() == "inf":
                if ":" not in s_tok and float(int(s_sec)) == s_sec:
                    return f"*{s_tok}-{int(s_sec) + 30}"
                e_tok = f"{round(s_sec + 30.0, 3):.3f}".rstrip("0").rstrip(".")
                return f"*{s_tok}-{e_tok}"
            e_sec = _parse_time_seconds(e_raw)
            if e_sec is not None and (e_sec - s_sec) > 45.0:
                if ":" not in s_tok and float(int(s_sec)) == s_sec:
                    return f"*{s_tok}-{int(s_sec) + 45}"
                e_tok = f"{round(s_sec + 45.0, 3):.3f}".rstrip("0").rstrip(".")
                return f"*{s_tok}-{e_tok}"
    return cleaned


def _build_download_args(
    tools: Dict[str, Optional[str]],
    url: str,
    preset: str,
    format_id: Optional[str],
    merge_audio: bool,
    download_dir: str,
    use_aria2c: bool,
    embed_subs: bool,
    rate_limit: str = "",
    aria2c_connections: int = 16,
    filename_template: str = "title_id",
    section: Optional[str] = None,
    split_chapters: bool = False,
    embed_thumbnail: bool = False,
    sponsorblock_mode: str = "off",
    conflict_policy: str = "rename",
    cookies_file: Optional[str] = None,
    referer: Optional[str] = None,
    custom_title: Optional[str] = None,
    disambiguate_title: bool = False,
    filename_prefix: str = "",
    save_subs_file: bool = False,
    sections: Optional[List[str]] = None,
    live_from_start: bool = False,
) -> List[str]:
    cmd = _base_ytdlp_cmd(tools)
    safe_prefix = _sanitize_filename_prefix(filename_prefix)
    if custom_title and custom_title.strip() and not custom_title.strip().startswith(("http://", "https://")):
        safe_stem = sanitize_filename(custom_title.strip(), strip_non_bmp=True).replace("%", "%%")
        if disambiguate_title or conflict_policy in ("skip", "overwrite"):
            parsed_u = urllib.parse.urlparse(url)
            volatile_q = {"t", "token", "sig", "signature", "expires", "expire", "auth", "key", "hdnea", "st", "e"}
            stable_pairs = [
                (k, v)
                for k, v in urllib.parse.parse_qsl(parsed_u.query, keep_blank_values=True)
                if k.lower() not in volatile_q
            ]
            stable_q = urllib.parse.urlencode(sorted(stable_pairs))
            tag_src = f"{parsed_u.netloc}{parsed_u.path}?{stable_q}".encode("utf-8", errors="ignore")
            url_tag = hashlib.sha1(tag_src).hexdigest()[:6]
            out_tpl = f"{safe_prefix}{safe_stem} [{url_tag}].%(ext)s"
        else:
            out_tpl = f"{safe_prefix}{safe_stem}.%(ext)s"
    else:
        out_tpl = _resolve_output_template("", filename_template, filename_prefix=safe_prefix)
    is_audio_only = preset in AUDIO_PRESETS
    is_direct_media = preset == "direct_media"
    is_clip_gif = preset == "clip_gif"
    raw_secs = (
        [s.strip() for s in sections if isinstance(s, str) and s.strip()]
        if sections
        else ([section.strip()] if isinstance(section, str) and section.strip() else [])
    )
    if is_clip_gif:
        if len(raw_secs) <= 1:
            eff_sections = [_resolve_gif_section(raw_secs[0] if raw_secs else None)]
        else:
            eff_sections = [_resolve_gif_section(s) for s in raw_secs]
    else:
        eff_sections = raw_secs
    has_section = bool(eff_sections)
    is_multi_section = len(eff_sections) > 1
    if is_multi_section:
        if out_tpl.endswith(".%(ext)s"):
            out_tpl = f"{out_tpl[:-8]} [clip %(autonumber)02d].%(ext)s"
        else:
            out_tpl = f"{out_tpl} [clip %(autonumber)02d]"
    safe_rate = _sanitize_rate_limit(rate_limit, strict=False)
    conns = _clamp_int(aria2c_connections, 1, 16, 16)

    if cookies_file:
        cmd.extend(["--cookies", cookies_file])
    if referer:
        cmd.extend(["--referer", referer])

    if format_id:
        if merge_audio and not is_audio_only and not is_clip_gif:
            cmd.extend([
                "-f", f"{format_id}+ba[ext=m4a]/{format_id}+ba/{format_id}",
                "--merge-output-format", "mp4",
            ])
        else:
            cmd.extend(["-f", str(format_id)])
    elif preset == "1080p":
        fmt_1080 = (
            "bv*[height<=1080][protocol^=m3u8]+ba[protocol^=m3u8]/bv*[height<=1080][ext=mp4]+ba[ext=m4a]/bv*[height<=1080]+ba/b[height<=1080]"
            if has_section
            else "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/bv*[height<=1080]+ba/b[height<=1080]"
        )
        cmd.extend([
            "-S", "lang,res,vcodec:h264,fps,acodec:aac,ext:mp4:m4a",
            "-f", fmt_1080,
            "--merge-output-format", "mp4",
        ])
    elif preset == "720p":
        fmt_720 = (
            "bv*[height<=720][protocol^=m3u8]+ba[protocol^=m3u8]/bv*[height<=720][ext=mp4]+ba[ext=m4a]/bv*[height<=720]+ba/b[height<=720]"
            if has_section
            else "bv*[height<=720][ext=mp4]+ba[ext=m4a]/bv*[height<=720]+ba/b[height<=720]"
        )
        cmd.extend([
            "-S", "lang,res,vcodec:h264,fps,acodec:aac,ext:mp4:m4a",
            "-f", fmt_720,
            "--merge-output-format", "mp4",
        ])
    elif preset == "audio_mp3":
        fmt_mp3 = "ba[protocol^=m3u8]/ba/b" if has_section else "ba/b"
        cmd.extend(["-f", fmt_mp3, "-x", "--audio-format", "mp3", "--audio-quality", "0"])
    elif preset == "audio_m4a":
        fmt_m4a = "ba[protocol^=m3u8]/ba[ext=m4a]/ba/b" if has_section else "ba[ext=m4a]/ba/b"
        cmd.extend(["-f", fmt_m4a, "-x", "--audio-format", "m4a"])
    elif preset == "audio_wav":
        fmt_wav = "ba[protocol^=m3u8]/ba/b" if has_section else "ba/b"
        cmd.extend(["-f", fmt_wav, "-x", "--audio-format", "wav", "--postprocessor-args", "ExtractAudio:-ar 48000"])
    elif is_clip_gif:
        fmt_gif = "bv*[height<=720][protocol^=m3u8]/bv*[height<=720][ext=mp4]/bv*[height<=720]/b[height<=720]/bv*/b"
        cmd.extend(["-f", fmt_gif])
    elif is_direct_media:
        cmd.extend(["-f", "b/bv*+ba/ba/bv*"])
    else:
        # best_mp4 default
        fmt_best = (
            "bv*[protocol^=m3u8]+ba[protocol^=m3u8]/bv*[ext=mp4]+ba[ext=m4a]/bv*+ba/b"
            if has_section
            else "bv*[ext=mp4]+ba[ext=m4a]/bv*+ba/b"
        )
        cmd.extend([
            "-S", "lang,res,vcodec:h264,fps,acodec:aac,ext:mp4:m4a",
            "-f", fmt_best,
            "--merge-output-format", "mp4",
        ])

    if (embed_subs or save_subs_file) and not is_audio_only and not is_direct_media and not is_clip_gif and not is_multi_section:
        cmd.extend(["--write-subs", "--write-auto-subs", "--sub-langs", "vi.*,en.*"])
        if save_subs_file:
            cmd.extend(["--convert-subs", "srt"])
        if embed_subs and (split_chapters or not save_subs_file):
            cmd.append("--embed-subs")

    if (
        embed_thumbnail
        and not is_direct_media
        and not is_clip_gif
        and preset != "audio_wav"
        and (is_audio_only or (not split_chapters and not is_multi_section))
    ):
        cmd.extend(["--add-metadata", "--embed-thumbnail", "--convert-thumbnails", "jpg"])

    if sponsorblock_mode == "sponsor":
        cmd.extend(["--sponsorblock-remove", "sponsor,selfpromo"])
    elif sponsorblock_mode == "all":
        cmd.extend(["--sponsorblock-remove", "sponsor,selfpromo,intro,outro,interaction"])

    for sec in eff_sections:
        cmd.extend(["--download-sections", sec])

    if split_chapters and not is_clip_gif:
        chap_tpl = "%(title).60B - %(section_number)02d %(section_title).60B.%(ext)s"
        cmd.extend(["--split-chapters", "-o", f"chapter:{chap_tpl}"])

    if conflict_policy == "overwrite":
        cmd.append("--force-overwrites")
    elif conflict_policy == "skip":
        cmd.append("--no-overwrites")

    if safe_rate:
        cmd.extend(["--limit-rate", safe_rate])

    # Do not pass aria2c when --download-sections is active (yt-dlp uses ffmpeg downloader natively for clipping)
    if use_aria2c and tools.get("aria2c") and not has_section:
        aria_args = (
            f"aria2c:-x {conns} -s {conns} -k 1M --continue=true --auto-file-renaming=false "
            "--max-tries=8 --retry-wait=2 --file-allocation=none "
            "--summary-interval=1 --console-log-level=notice"
        )
        if safe_rate:
            aria_args += f" --max-download-limit={safe_rate}"
        cmd.extend([
            "--downloader", "http,https:aria2c",
            "--downloader-args", aria_args,
            "--concurrent-fragments", "8",
        ])
    else:
        cmd.extend(["--concurrent-fragments", "8"])

    if live_from_start:
        cmd.append("--live-from-start")

    cmd.extend([
        "--downloader-args", "ffmpeg:-stats",
        "--no-simulate",
        "--continue",
        "--no-playlist",
        "--newline",
        "--progress",
        "--windows-filenames",
        "--no-warnings",
        "--print", f"before_dl:{IS_LIVE_MARKER}%(is_live)s",
        "--print", f"after_move:{FINAL_FILE_MARKER}%(filepath)s",
        "-o", out_tpl,
        url,
    ])
    return cmd


def _emit_job(job: Dict[str, Any]) -> None:
    try:
        send_msg({"type": "job_update", "job": _job_public_view(job)})
    except Exception:
        pass


def _iter_process_lines(proc: subprocess.Popen):
    """Yield lines split on \\n or \\r from unbuffered binary stdout stream."""
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    fd = proc.stdout.fileno()
    buf = ""
    while True:
        raw = os.read(fd, 4096)
        if not raw:
            buf += decoder.decode(b"", final=True)
            if buf:
                yield buf
            break
        buf += decoder.decode(raw, final=False)
        while True:
            idx_n = buf.find("\n")
            idx_r = buf.find("\r")
            if idx_n == -1 and idx_r == -1:
                break
            if idx_n == -1:
                idx = idx_r
            elif idx_r == -1:
                idx = idx_n
            else:
                idx = min(idx_n, idx_r)
            line = buf[:idx]
            buf = buf[idx + 1 :]
            if line:
                yield line


def _popen_kwargs(extra: Optional[Dict[str, Any]] = None, allow_ctrl_c: bool = False) -> Dict[str, Any]:
    kw: Dict[str, Any] = dict(extra or {})
    if sys.platform == "win32":
        if allow_ctrl_c:
            kw["creationflags"] = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
            startupinfo_cls = getattr(subprocess, "STARTUPINFO", None)
            if startupinfo_cls is not None:
                si = startupinfo_cls()
                si.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 0x00000001)
                si.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
                kw["startupinfo"] = si
        else:
            kw["creationflags"] = CREATE_NO_WINDOW
    else:
        kw["start_new_session"] = True
    return kw


_YTDLP_OUTTMPL_TYPES = (
    "default",
    "chapter",
    "thumbnail",
    "subtitle",
    "description",
    "infojson",
    "annotation",
    "link",
    "pl_thumbnail",
    "pl_description",
    "pl_infojson",
    "pl_video",
)


def _extract_relative_output_cwd(cmd: List[str], job: Dict[str, Any]) -> Optional[str]:
    """Return job work directory as cwd when yt-dlp uses a relative -o template.

    Keeping -o relative and passing cwd prevents yt-dlp's --windows-filenames from
    sanitizing directory separators/colons (e.g. macOS Finder 'audio/video' stored as
    'audio:video' on APFS, which yt-dlp otherwise rewrites to 'audio#video') or
    interpreting '%' in download_dir as template syntax.
    """
    out_val: Optional[str] = None
    for i in range(len(cmd) - 1):
        if cmd[i] == "-o":
            cand = str(cmd[i + 1] or "")
            if ":" in cand:
                prefix, rest = cand.split(":", 1)
                if prefix in _YTDLP_OUTTMPL_TYPES:
                    cand = rest
            if cand:
                out_val = cand
    if out_val and not os.path.isabs(out_val):
        cand_cwd = job.get("stage_dir") or job.get("download_dir")
        if isinstance(cand_cwd, str) and cand_cwd and os.path.isdir(cand_cwd):
            return cand_cwd
    return None


def _run_ytdlp_attempt(job_id: str, job: Dict[str, Any], cmd: List[str], env: Dict[str, str]) -> tuple[int, str]:
    proc_cwd = _extract_relative_output_cwd(cmd, job)
    popen_kw = _popen_kwargs(allow_ctrl_c=True)
    if proc_cwd:
        popen_kw["cwd"] = proc_cwd
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
        env=env,
        **popen_kw,
    )
    with STATE_LOCK:
        ACTIVE_PROCS[job_id] = proc
        early_stop = job_id in CANCELLED_JOBS or job_id in PAUSED_JOBS or job_id in REMOVED_JOBS
        early_live_stop = False
        if not early_stop and job_id in LIVE_STOPPING_JOBS and LIVE_SIGNALED_PROCS.get(job_id) is not proc:
            LIVE_SIGNALED_PROCS[job_id] = proc
            early_live_stop = True
    if early_stop:
        _kill_proc_tree(proc)
    elif early_live_stop:
        _graceful_stop_live_proc(proc)

    last_emit = 0.0
    tail_lines: List[str] = []
    stopped = early_stop
    try:
        for line in _iter_process_lines(proc):
            tail_lines.append(line.strip())
            if len(tail_lines) > 15:
                tail_lines.pop(0)
            with STATE_LOCK:
                prev_stage = job.get("stage")
                changed = parse_progress_line(line, job, base_dir=proc_cwd)
                if changed:
                    _bump_rev(job)
                stopped = job_id in CANCELLED_JOBS or job_id in PAUSED_JOBS or job_id in REMOVED_JOBS
                snap = dict(job) if changed else None
            if stopped:
                _kill_proc_tree(proc)
                break
            now = time.monotonic()
            if changed and snap and (
                snap.get("stage") != prev_stage
                or now - last_emit >= 0.25
                or snap.get("stage") in ("extracting", "merging", "converting", "postprocessing", "stopping_live")
            ):
                last_emit = now
                _emit_job(snap)
        if stopped:
            _kill_proc_tree(proc)
        rc = proc.wait()
    finally:
        try:
            if proc.stdout:
                proc.stdout.close()
        except Exception:
            pass
        with STATE_LOCK:
            if ACTIVE_PROCS.get(job_id) is proc:
                ACTIVE_PROCS.pop(job_id, None)
            if LIVE_SIGNALED_PROCS.get(job_id) is proc:
                LIVE_SIGNALED_PROCS.pop(job_id, None)
    return rc, "\n".join(tail_lines)


def _graceful_stop_live_proc(proc: subprocess.Popen) -> None:
    """Send graceful SIGINT / Ctrl+C to a live yt-dlp recording process, with a 12s watchdog kill."""
    if proc.poll() is not None:
        return

    def _watchdog() -> None:
        if proc.poll() is None:
            _kill_proc_tree(proc)

    timer = threading.Timer(12.0, _watchdog)
    timer.daemon = True
    timer.start()

    if sys.platform == "win32":
        try:
            subprocess.run(
                [
                    sys.executable, "-c",
                    "import ctypes,sys; k=ctypes.windll.kernel32; k.FreeConsole(); "
                    "ok=k.AttachConsole(int(sys.argv[1])); "
                    "k.SetConsoleCtrlHandler(None,1) if ok else None; "
                    "k.GenerateConsoleCtrlEvent(0,0) if ok else sys.exit(1)",
                    str(proc.pid),
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=5,
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception as exc:
            log(f"win32 live SIGINT helper failed for pid {proc.pid}: {exc}")
        return

    try:
        try:
            pgid = os.getpgid(proc.pid)
        except Exception:
            pgid = proc.pid
        if pgid != os.getpgrp():
            os.killpg(pgid, signal.SIGINT)
        else:
            proc.send_signal(signal.SIGINT)
    except ProcessLookupError:
        return
    except Exception:
        try:
            proc.send_signal(signal.SIGINT)
        except Exception:
            pass


def _kill_proc_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        try:
            res = subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=5,
                creationflags=CREATE_NO_WINDOW,
            )
            if res.returncode != 0 and proc.poll() is None:
                proc.kill()
        except Exception as exc:
            log(f"taskkill failed for pid {proc.pid}: {exc}")
            try:
                proc.kill()
            except Exception:
                pass
        return
    try:
        try:
            pgid = os.getpgid(proc.pid)
        except Exception:
            pgid = proc.pid
        os.killpg(pgid, signal.SIGTERM)
        deadline = time.monotonic() + 1.2
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                try:
                    os.killpg(pgid, 0)
                except ProcessLookupError:
                    return
                except Exception:
                    return
            time.sleep(0.05)
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _cleanup_partial_files(job: Dict[str, Any]) -> None:
    if job.get("status") == "completed":
        return
    jid = job.get("id")
    if jid and _is_job_locked_by_another_host(str(jid)):
        return
    job.pop("speed_stage_sources", None)
    job.pop("gif_stage_source", None)
    job.pop("staged_clip_files", None)
    job.pop("merged_clip_stage_source", None)
    job.pop("ai_subs_stage_done", None)
    job.pop("audio_trim_shift_sec", None)
    job.pop("audio_trim_shifts", None)
    dl_dir = os.path.abspath(job.get("download_dir") or DEFAULT_DOWNLOAD_DIR)
    real_dl = os.path.realpath(dl_dir)
    stage_dir = job.get("stage_dir")
    if stage_dir:
        real_stage = os.path.realpath(stage_dir)
        if _is_within_dir(real_stage, real_dl) and real_stage != real_dl:
            shutil.rmtree(real_stage, ignore_errors=True)
            return
    for tf in list(job.get("temp_files") or []):
        for suffix in TEMP_PART_SUFFIXES:
            cand = os.path.abspath(f"{tf}{suffix}")
            try:
                if not _is_within_dir(cand, real_dl):
                    continue
                if os.path.isfile(cand):
                    os.remove(cand)
            except OSError:
                pass


def _collect_staged_files(work_dir: str, exclude_path: Optional[str] = None) -> List[str]:
    real_work = os.path.realpath(work_dir)
    real_excl = os.path.realpath(exclude_path) if exclude_path else None
    found: List[str] = []
    for root, _, files in os.walk(real_work):
        for fname in files:
            fpath = os.path.join(root, fname)
            real_f = os.path.realpath(fpath)
            if real_excl and real_f == real_excl:
                continue
            if not _is_within_dir(real_f, real_work):
                continue
            lower = fname.lower()
            if lower.endswith(TEMP_PART_SUFFIXES) or lower.startswith(".ytdlp_"):
                continue
            if os.path.isfile(real_f):
                found.append(real_f)
    return found


SRT_CUE_RE = re.compile(
    r"^(\d{1,3}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{1,3}):(\d{2}):(\d{2})[,.](\d{3})(.*)$"
)


def _format_srt_timestamp(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000.0)))
    hrs, rem = divmod(ms_total, 3600000)
    mins, rem = divmod(rem, 60000)
    secs, ms = divmod(rem, 1000)
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"


def _scale_srt_timestamps(srt_path: str, speed: float) -> bool:
    """Scale SRT cue start/end timestamps atomically by 1/speed."""
    if not speed or abs(speed - 1.0) < 0.005 or not os.path.isfile(srt_path):
        return False
    try:
        with open(srt_path, "r", encoding="utf-8-sig", errors="replace") as f:
            lines = f.read().splitlines(keepends=True)
    except OSError:
        return False

    out_lines: List[str] = []
    changed = False
    for line in lines:
        stripped = line.rstrip("\r\n")
        eol = line[len(stripped):]
        m = SRT_CUE_RE.match(stripped)
        if m:
            t1 = round((int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) + int(m.group(4)) / 1000.0) / speed, 3)
            t2 = round((int(m.group(5)) * 3600 + int(m.group(6)) * 60 + int(m.group(7)) + int(m.group(8)) / 1000.0) / speed, 3)
            t2 = max(t1 + 0.04, t2)
            out_lines.append(f"{_format_srt_timestamp(t1)} --> {_format_srt_timestamp(t2)}{m.group(9)}{eol}")
            changed = True
        else:
            out_lines.append(line)

    if not changed:
        return True
    dir_name = os.path.dirname(os.path.abspath(srt_path)) or "."
    fd, tmp_fp = tempfile.mkstemp(prefix=".ytdlp_srt_", suffix=".tmp", dir=dir_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as wf:
            wf.writelines(out_lines)
        _apply_default_output_mode(tmp_fp)
        os.replace(tmp_fp, srt_path)
        return True
    except OSError:
        try:
            os.remove(tmp_fp)
        except OSError:
            pass
        return False


def _rename_sidecar_for_speed(sub_path: str, speed: float, moved_media_path: Optional[str] = None) -> str:
    label = f" [{_format_speed_label(speed)}x]"
    dir_name = os.path.dirname(sub_path)
    base = os.path.basename(sub_path)
    if moved_media_path:
        moved_stem = os.path.splitext(os.path.basename(moved_media_path))[0]
        raw_stem = moved_stem[:-len(label)] if moved_stem.endswith(label) else re.sub(r" \[\d+(?:\.\d+)?x\](?: \(\d+\))?$", "", moved_stem)
        if raw_stem and base.startswith(raw_stem + "."):
            new_fp = os.path.join(dir_name, moved_stem + base[len(raw_stem):])
            if new_fp != sub_path and not os.path.exists(new_fp):
                os.replace(sub_path, new_fp)
                return new_fp
    stem, ext = os.path.splitext(base)
    root_stem, lang_ext = os.path.splitext(stem)
    if lang_ext and len(lang_ext) <= 12 and not root_stem.endswith(label):
        new_name = f"{root_stem}{label}{lang_ext}{ext}"
    elif not stem.endswith(label):
        new_name = f"{stem}{label}{ext}"
    else:
        return sub_path
    new_fp = os.path.join(dir_name, new_name)
    if new_fp != sub_path and not os.path.exists(new_fp):
        os.replace(sub_path, new_fp)
        return new_fp
    return sub_path


_FFMPEG_MUXER_BY_EXT: Dict[str, str] = {
    ".mp4": "mp4",
    ".m4v": "mp4",
    ".mov": "mov",
    ".mkv": "matroska",
    ".webm": "webm",
    ".ts": "mpegts",
    ".mka": "matroska",
    ".m4a": "ipod",
    ".aac": "adts",
    ".wav": "wav",
    ".gif": "gif",
}


def _shift_srt_timestamps(srt_path: str, delta_sec: float) -> bool:
    """Shift all SRT cue timestamps atomically by delta_sec (e.g. negative trim_start after silence trim)."""
    if not delta_sec or abs(delta_sec) < 0.005 or not os.path.isfile(srt_path):
        return True
    try:
        with open(srt_path, "r", encoding="utf-8-sig", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return False

    cues: List[Tuple[str, List[str]]] = []
    idx = 0
    n = len(lines)
    while idx < n:
        stripped = lines[idx].strip()
        if not stripped:
            idx += 1
            continue
        m = SRT_CUE_RE.match(stripped)
        if not m and idx + 1 < n and stripped.isdigit():
            m_next = SRT_CUE_RE.match(lines[idx + 1].strip())
            if m_next:
                idx += 1
                m = m_next
        if m:
            t1 = (int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) + int(m.group(4)) / 1000.0) + delta_sec
            t2 = (int(m.group(5)) * 3600 + int(m.group(6)) * 60 + int(m.group(7)) + int(m.group(8)) / 1000.0) + delta_sec
            idx += 1
            payload_lines: List[str] = []
            while idx < n and lines[idx].strip():
                payload_lines.append(lines[idx])
                idx += 1
            if t2 > 0.02 and payload_lines:
                t1 = max(0.0, round(t1, 3))
                t2 = max(t1 + 0.04, round(t2, 3))
                cues.append((f"{_format_srt_timestamp(t1)} --> {_format_srt_timestamp(t2)}{m.group(9)}", payload_lines))
        else:
            idx += 1

    dir_name = os.path.dirname(os.path.abspath(srt_path)) or "."
    fd, tmp_fp = tempfile.mkstemp(prefix=".ytdlp_srt_", suffix=".tmp", dir=dir_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as wf:
            for c_idx, (timing_line, body_lines) in enumerate(cues, start=1):
                wf.write(f"{c_idx}\n{timing_line}\n")
                for bl in body_lines:
                    wf.write(f"{bl}\n")
                wf.write("\n")
        _apply_default_output_mode(tmp_fp)
        os.replace(tmp_fp, srt_path)
        return True
    except OSError:
        try:
            os.remove(tmp_fp)
        except OSError:
            pass
        return False


def _embed_srt_into_staged_video(
    ffmpeg_exe: Optional[str],
    video_path: str,
    srt_paths: List[str],
    *,
    job_id: Optional[str] = None,
    token: Optional[str] = None,
    env: Optional[Dict[str, str]] = None,
    stop_out: Optional[List[str]] = None,
) -> bool:
    if not ffmpeg_exe or not os.path.isfile(video_path) or not srt_paths:
        return False
    valid_srts = [p for p in srt_paths if isinstance(p, str) and os.path.isfile(p) and os.path.getsize(p) > 0]
    if not valid_srts:
        return False
    ext = os.path.splitext(video_path)[1].lower()
    if ext not in (".mp4", ".m4v", ".mov", ".mkv", ".webm"):
        return False
    sub_codec = "mov_text" if ext in (".mp4", ".m4v", ".mov") else ("webvtt" if ext == ".webm" else "srt")
    muxer = _FFMPEG_MUXER_BY_EXT.get(ext)
    if not muxer:
        return False
    fd, tmp_out = tempfile.mkstemp(prefix=".ytdlp_embsub_", suffix=ext, dir=os.path.dirname(video_path) or ".")
    os.close(fd)
    cmd: List[str] = [ffmpeg_exe, "-y", "-nostdin", "-v", "error", "-i", video_path]
    for sp in valid_srts:
        cmd.extend(["-i", sp])
    # Optional 0:v?, 0:a?, and 0:s? preserve existing video/audio/subtitle tracks even for audio-only .mp4/.webm.
    cmd.extend(["-map", "0:v?", "-map", "0:a?", "-map", "0:s?"])
    for idx in range(len(valid_srts)):
        cmd.extend(["-map", f"{idx + 1}:0"])
    cmd.extend(["-c", "copy", "-c:s", sub_codec, "-map_metadata", "0", "-f", muxer, tmp_out])
    proc = None
    stopped: Optional[str] = None
    try:
        if job_id and token:
            with STATE_LOCK:
                stopped = _job_stop_reason(job_id, token)
            if stopped:
                if stop_out is not None:
                    stop_out.append(stopped)
                return False
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=env,
                **_popen_kwargs(),
            )
            stopped = _register_proc(job_id, token, proc)
            deadline = time.monotonic() + 600.0
            timed_out = False
            while not stopped and proc.poll() is None:
                with STATE_LOCK:
                    stopped = _job_stop_reason(job_id, token)
                if stopped:
                    break
                if time.monotonic() >= deadline:
                    timed_out = True
                    break
                time.sleep(0.08)
            if stopped or timed_out:
                _kill_proc_tree(proc)
            rc = proc.wait()
            if timed_out:
                return False
            with STATE_LOCK:
                stopped = _job_stop_reason(job_id, token) or stopped
            if stopped:
                if stop_out is not None:
                    stop_out.append(stopped)
                return False
        else:
            res = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=180,
                env=env,
                creationflags=CREATE_NO_WINDOW,
            )
            rc = res.returncode
        if rc == 0 and os.path.isfile(tmp_out) and os.path.getsize(tmp_out) > 0:
            _apply_default_output_mode(tmp_out)
            os.replace(tmp_out, video_path)
            return True
    except Exception:
        if job_id and token:
            with STATE_LOCK:
                stopped = _job_stop_reason(job_id, token)
            if stopped and stop_out is not None:
                stop_out.append(stopped)
    finally:
        if proc is not None:
            if proc.poll() is None:
                _kill_proc_tree(proc)
                try:
                    proc.wait(timeout=3)
                except Exception:
                    pass
            with STATE_LOCK:
                if ACTIVE_PROCS.get(job_id) is proc:
                    ACTIVE_PROCS.pop(job_id, None)
        try:
            if os.path.exists(tmp_out):
                os.remove(tmp_out)
        except OSError:
            pass
    return False


def _finalize_staged_outputs(
    work_dir: str,
    target_dir: str,
    policy: str,
    split_chapters: bool,
    final_cand: Optional[str],
    cookie_file: Optional[str],
    save_subs_file: bool = False,
    playback_speed: Optional[float] = None,
    embed_subs: bool = False,
    ffmpeg_exe: Optional[str] = None,
    out_meta: Optional[Dict[str, Any]] = None,
    trim_shift_sec: float = 0.0,
    trim_shifts_by_stem: Optional[Dict[str, float]] = None,
    job_id: Optional[str] = None,
    token: Optional[str] = None,
    env: Optional[Dict[str, str]] = None,
) -> Optional[str]:
    """Move completed staged output(s) into target_dir safely with containment verification."""
    real_target = os.path.realpath(target_dir)
    real_work = os.path.realpath(work_dir)
    if not _is_within_dir(real_work, real_target) or real_work == real_target:
        return None
    moved_primary: Optional[str] = None
    created_primary = False
    all_files = _collect_staged_files(real_work, exclude_path=cookie_file)
    media_files = [f for f in all_files if not f.lower().endswith(SIDECAR_MEDIA_SKIP_EXTS)]
    raw_subs = [f for f in all_files if f.lower().endswith((".srt", ".vtt"))] if save_subs_file else []

    if split_chapters:
        primary_sources = sorted(media_files)
    elif final_cand and _is_within_dir(final_cand, real_work) and os.path.isfile(final_cand) and not final_cand.lower().endswith(SIDECAR_MEDIA_SKIP_EXTS):
        primary_sources = [os.path.realpath(final_cand)]
    elif media_files:
        primary_sources = [max(media_files, key=lambda p: os.path.getsize(p))]
    else:
        primary_sources = []

    if not primary_sources:
        return None

    has_speed = bool(playback_speed and abs(float(playback_speed) - 1.0) >= 0.005)
    norm_trim_shifts: Dict[str, float] = {}
    if isinstance(trim_shifts_by_stem, dict):
        for k, v in trim_shifts_by_stem.items():
            if not isinstance(k, str):
                continue
            try:
                fv = float(v)
            except (TypeError, ValueError):
                continue
            if fv > 0.0:
                kl = k.lower()
                norm_trim_shifts[kl] = fv
                kl_base = re.sub(r" \[\d+(?:\.\d+)?x\]$", "", kl)
                if kl_base and kl_base not in norm_trim_shifts:
                    norm_trim_shifts[kl_base] = fv

    def _resolve_srt_trim_shift(srt_fp: str) -> float:
        sub_stem = os.path.splitext(os.path.basename(srt_fp))[0].lower()
        cands = [sub_stem]
        sub_no_spd = re.sub(r" \[\d+(?:\.\d+)?x\]$", "", sub_stem)
        if sub_no_spd != sub_stem:
            cands.append(sub_no_spd)
        root_stem, lang_ext = os.path.splitext(sub_stem)
        if lang_ext and len(lang_ext) <= 12 and root_stem:
            cands.append(root_stem)
            root_no_spd = re.sub(r" \[\d+(?:\.\d+)?x\]$", "", root_stem)
            if root_no_spd != root_stem:
                cands.append(root_no_spd)
        for cand in cands:
            if cand in norm_trim_shifts:
                return norm_trim_shifts[cand]
        if split_chapters and isinstance(trim_shifts_by_stem, dict):
            return 0.0
        return float(trim_shift_sec or 0.0)

    prepared_srts: List[str] = []
    if raw_subs:
        staged_srt_stems = {os.path.splitext(os.path.basename(f))[0].lower() for f in raw_subs if f.lower().endswith(".srt")}
        for sub_fp in sorted(raw_subs):
            if not os.path.isfile(sub_fp):
                continue
            is_srt = sub_fp.lower().endswith(".srt")
            if not is_srt:
                if has_speed or os.path.splitext(os.path.basename(sub_fp))[0].lower() in staged_srt_stems:
                    continue
                continue
            if os.path.getsize(sub_fp) <= 0:
                continue
            file_trim_shift = _resolve_srt_trim_shift(sub_fp)
            file_has_trim_shift = bool(file_trim_shift and abs(file_trim_shift) >= 0.005)
            if has_speed or file_has_trim_shift:
                orig_bak = f"{sub_fp}.ytdlp_orig"
                if os.path.isfile(orig_bak):
                    shutil.copy2(orig_bak, sub_fp)
                else:
                    shutil.copy2(sub_fp, orig_bak)
                if has_speed and not _scale_srt_timestamps(sub_fp, float(playback_speed)):
                    raise RuntimeError(f"Không thể căn chỉnh thời gian phụ đề: {os.path.basename(sub_fp)}")
                if file_has_trim_shift and not _shift_srt_timestamps(sub_fp, -abs(file_trim_shift)):
                    raise RuntimeError(f"Không thể căn chỉnh cắt khoảng lặng phụ đề: {os.path.basename(sub_fp)}")
            if os.path.getsize(sub_fp) <= 0:
                continue
            prepared_srts.append(sub_fp)
        primary_ext = os.path.splitext(primary_sources[0])[1].lower()
        if (
            embed_subs
            and prepared_srts
            and not split_chapters
            and len(primary_sources) == 1
            and primary_ext in (".mp4", ".m4v", ".mov", ".mkv", ".webm")
        ):
            emb_stops: List[str] = []
            if not _embed_srt_into_staged_video(
                ffmpeg_exe,
                primary_sources[0],
                prepared_srts,
                job_id=job_id,
                token=token,
                env=env,
                stop_out=emb_stops,
            ):
                if emb_stops:
                    if out_meta is not None:
                        out_meta["stop_reason"] = emb_stops[0]
                    return None
                raise RuntimeError("Không thể nhúng phụ đề vào video.")

    if split_chapters:
        moved_list: List[tuple[str, bool]] = []
        for fpath in primary_sources:
            moved, created = _move_with_policy_detail(fpath, target_dir, policy)
            moved_list.append((moved, created))
        if moved_list:
            moved_primary, created_primary = moved_list[0]
    else:
        moved_primary, created_primary = _move_with_policy_detail(primary_sources[0], target_dir, policy)

    if moved_primary and prepared_srts:
        for sub_fp in prepared_srts:
            if not os.path.isfile(sub_fp):
                continue
            if has_speed:
                sub_fp = _rename_sidecar_for_speed(
                    sub_fp,
                    float(playback_speed),
                    moved_media_path=None if split_chapters else moved_primary,
                )
            elif not split_chapters:
                moved_stem = os.path.splitext(os.path.basename(moved_primary))[0]
                raw_stem = re.sub(r" \(\d+\)$", "", moved_stem)
                sub_base = os.path.basename(sub_fp)
                if raw_stem and moved_stem != raw_stem and sub_base.startswith(raw_stem + "."):
                    aligned_fp = os.path.join(os.path.dirname(sub_fp), moved_stem + sub_base[len(raw_stem):])
                    if aligned_fp != sub_fp and not os.path.exists(aligned_fp):
                        os.replace(sub_fp, aligned_fp)
                        sub_fp = aligned_fp
            _move_with_policy_detail(sub_fp, target_dir, policy)

    if out_meta is not None:
        out_meta["created_output"] = bool(created_primary)
    if moved_primary:
        shutil.rmtree(real_work, ignore_errors=True)
    return moved_primary


_WHISPER_CUE_LINE_RE = re.compile(
    r"\[(?:\d{1,3}:)?\d{2}:\d{2}[.,]\d{3}\s*-->\s*(?:(\d{1,3}):)?(\d{2}):(\d{2})[.,](\d{3})\]"
)

_FASTER_WHISPER_RUNNER_SCRIPT = (
    "import sys\n"
    "from faster_whisper import WhisperModel\n"
    "wav_path, out_srt, model_name, lang = sys.argv[1:5]\n"
    "def fmt_ts(sec):\n"
    "    ms = max(0, int(round(float(sec) * 1000.0)))\n"
    "    h, rem = divmod(ms, 3600000)\n"
    "    m, rem = divmod(rem, 60000)\n"
    "    s, ms = divmod(rem, 1000)\n"
    "    return f'{h:02d}:{m:02d}:{s:02d},{ms:03d}'\n"
    "print('ANTIGRAVITY_WHISPER_STAGE:loading', flush=True)\n"
    "model = WhisperModel(model_name, device='auto', compute_type='default')\n"
    "print('ANTIGRAVITY_WHISPER_STAGE:transcribing', flush=True)\n"
    "kw = {'vad_filter': True}\n"
    "if lang and lang != 'auto':\n"
    "    kw['language'] = lang\n"
    "segments, _info = model.transcribe(wav_path, **kw)\n"
    "lines = []\n"
    "idx = 1\n"
    "for seg in segments:\n"
    "    txt = (getattr(seg, 'text', '') or '').strip()\n"
    "    if txt:\n"
    "        lines.append(f'{idx}\\n{fmt_ts(seg.start)} --> {fmt_ts(seg.end)}\\n{txt}\\n')\n"
    "        idx += 1\n"
    "    print(f'ANTIGRAVITY_WHISPER_POS:{float(seg.end):.3f}', flush=True)\n"
    "with open(out_srt, 'w', encoding='utf-8', newline='\\n') as f:\n"
    "    f.write('\\n'.join(lines))\n"
)

_MLX_WHISPER_RUNNER_SCRIPT = (
    "import sys\n"
    "import mlx_whisper\n"
    "wav_path, out_srt, repo, lang = sys.argv[1:5]\n"
    "def fmt_ts(sec):\n"
    "    ms = max(0, int(round(float(sec) * 1000.0)))\n"
    "    h, rem = divmod(ms, 3600000)\n"
    "    m, rem = divmod(rem, 60000)\n"
    "    s, ms = divmod(rem, 1000)\n"
    "    return f'{h:02d}:{m:02d}:{s:02d},{ms:03d}'\n"
    "print('ANTIGRAVITY_WHISPER_STAGE:loading', flush=True)\n"
    "kw = {'path_or_hf_repo': repo, 'verbose': True}\n"
    "if lang and lang != 'auto':\n"
    "    kw['language'] = lang\n"
    "res = mlx_whisper.transcribe(wav_path, **kw)\n"
    "lines = []\n"
    "idx = 1\n"
    "for seg in (res or {}).get('segments') or []:\n"
    "    txt = (seg.get('text') or '').strip()\n"
    "    if txt:\n"
    "        lines.append(f\"{idx}\\n{fmt_ts(seg.get('start', 0.0))} --> {fmt_ts(seg.get('end', 0.0))}\\n{txt}\\n\")\n"
    "        idx += 1\n"
    "with open(out_srt, 'w', encoding='utf-8', newline='\\n') as f:\n"
    "    f.write('\\n'.join(lines))\n"
)


def _transcribe_media_to_srt(
    job: Dict[str, Any],
    job_id: str,
    my_token: str,
    ffmpeg_exe: Optional[str],
    src_media_path: str,
    out_srt_path: str,
    model_name: str = "small",
    lang: str = "auto",
    backend_info: Optional[Dict[str, Any]] = None,
    env: Optional[Dict[str, str]] = None,
    stage_dir: Optional[str] = None,
) -> Tuple[str, str]:
    """Extract 16kHz mono PCM WAV and run local Whisper backend to atomically produce UTF-8 .srt."""
    w_info = backend_info or discover_whisper_backend()
    if not w_info.get("available"):
        return "error", "Chưa cài đặt công cụ nhận diện giọng nói (Whisper)."
    if not ffmpeg_exe:
        return "error", "Cần ffmpeg để tách âm thanh cho phụ đề AI."
    if not src_media_path or not os.path.isfile(src_media_path):
        return "error", "Không tìm thấy tệp media nguồn."

    eff_model = model_name if model_name in VALID_WHISPER_MODELS else "small"
    eff_lang = _sanitize_whisper_lang(lang, strict=False)
    out_dir = os.path.dirname(os.path.abspath(out_srt_path)) or "."
    os.makedirs(out_dir, exist_ok=True)

    tmp_wav_path: Optional[str] = None
    tmp_out_dir: Optional[str] = None
    staged_srt_tmp: Optional[str] = None
    extract_proc: Optional[subprocess.Popen] = None
    whisper_proc: Optional[subprocess.Popen] = None

    try:
        with STATE_LOCK:
            stopped = _job_stop_reason(job_id, my_token)
            if not stopped:
                job["stage"] = "ai_subtitles"
                job["speed"] = ""
                job["eta"] = ""
                _set_job_status(job, "Đang tách âm thanh 16kHz cho AI...", "ai_subtitles_extract")
                _bump_rev(job)
                snap = dict(job)
            else:
                snap = None
        if stopped:
            return stopped, f"AI subtitle {stopped}."
        if snap:
            _emit_job(snap)

        probe_info = _probe_media_streams(src_media_path, ffmpeg_exe)
        if probe_info.get("streams_probed") and not probe_info.get("has_audio"):
            return "error", "Tệp media này không có luồng âm thanh để tạo phụ đề AI."
        total_dur: Optional[float] = probe_info.get("duration")

        work_temp_root = stage_dir if (stage_dir and _is_within_dir(stage_dir, out_dir)) else out_dir
        os.makedirs(work_temp_root, exist_ok=True)
        fd_wav, tmp_wav_path = tempfile.mkstemp(prefix=".ytdlp_w_", suffix=".wav", dir=work_temp_root)
        os.close(fd_wav)

        extract_cmd = [
            ffmpeg_exe, "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
            "-i", src_media_path, "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
            tmp_wav_path,
        ]
        extract_proc = subprocess.Popen(
            extract_cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
            env=env,
            **_popen_kwargs(),
        )
        stopped = _register_proc(job_id, my_token, extract_proc)
        extract_errs: List[str] = []
        if not stopped:
            for line in _iter_process_lines(extract_proc):
                s = line.strip()
                if s:
                    extract_errs.append(s)
                    if len(extract_errs) > 10:
                        extract_errs.pop(0)
                with STATE_LOCK:
                    stopped = _job_stop_reason(job_id, my_token)
                if stopped:
                    break
        if stopped:
            _kill_proc_tree(extract_proc)
        rc_ex = extract_proc.wait()
        with STATE_LOCK:
            stopped = _job_stop_reason(job_id, my_token) or stopped
        if stopped:
            return stopped, f"AI subtitle {stopped}."
        if rc_ex != 0 or not os.path.isfile(tmp_wav_path) or os.path.getsize(tmp_wav_path) <= 44:
            err_detail = extract_errs[-1] if extract_errs else f"ffmpeg extract wav exited with code {rc_ex}"
            return "error", _redact_text_urls(err_detail)

        if not total_dur or total_dur <= 0:
            wav_probe = _probe_media_streams(tmp_wav_path, ffmpeg_exe)
            total_dur = wav_probe.get("duration")
            if not total_dur or total_dur <= 0:
                wav_dur = (os.path.getsize(tmp_wav_path) - 44) / 32000.0
                if wav_dur > 0.1:
                    total_dur = wav_dur

        tmp_out_dir = tempfile.mkdtemp(prefix=".ytdlp_wsrt_", dir=work_temp_root)
        tmp_srt_path = os.path.join(tmp_out_dir, "output.srt")
        backend = w_info.get("backend")
        py_exe = w_info.get("python_exe")
        cli_exe = w_info.get("cli_exe")

        if backend == "faster_whisper":
            if py_exe:
                w_cmd = [py_exe, "-u", "-c", _FASTER_WHISPER_RUNNER_SCRIPT, tmp_wav_path, tmp_srt_path, eff_model, eff_lang]
            elif cli_exe:
                w_cmd = [cli_exe, tmp_wav_path, "--model", eff_model, "--output_format", "srt", "--output_dir", tmp_out_dir]
                if eff_lang != "auto":
                    w_cmd.extend(["--language", eff_lang])
            else:
                return "error", "Không tìm thấy trình chạy faster-whisper."
        elif backend == "mlx_whisper":
            mlx_repo = _MLX_WHISPER_REPOS.get(eff_model, _MLX_WHISPER_REPOS["small"])
            if py_exe:
                w_cmd = [py_exe, "-u", "-c", _MLX_WHISPER_RUNNER_SCRIPT, tmp_wav_path, tmp_srt_path, mlx_repo, eff_lang]
            elif cli_exe:
                w_cmd = [
                    cli_exe, tmp_wav_path, "--model", mlx_repo,
                    "--output-format", "srt", "--output-dir", tmp_out_dir, "--verbose", "True",
                ]
                if eff_lang != "auto":
                    w_cmd.extend(["--language", eff_lang])
            else:
                return "error", "Không tìm thấy trình chạy mlx-whisper."
        elif backend == "openai_whisper":
            oai_model = "turbo" if eff_model == "large-v3-turbo" else eff_model
            if cli_exe:
                w_cmd = [
                    cli_exe, tmp_wav_path, "--model", oai_model,
                    "--output_format", "srt", "--output_dir", tmp_out_dir, "--verbose", "True",
                ]
            elif py_exe:
                w_cmd = [
                    py_exe, "-u", "-m", "whisper", tmp_wav_path, "--model", oai_model,
                    "--output_format", "srt", "--output_dir", tmp_out_dir, "--verbose", "True",
                ]
            else:
                return "error", "Không tìm thấy trình chạy openai-whisper."
            if eff_lang != "auto":
                w_cmd.extend(["--language", eff_lang])
        elif backend == "whisper_cpp":
            eff_cpp_model = _find_whisper_cpp_model(preferred_model=eff_model) or w_info.get("model_path")
            if not cli_exe or not eff_cpp_model:
                return "error", "Không tìm thấy mô hình ggml cho whisper.cpp."
            out_prefix = os.path.join(tmp_out_dir, "whisper_out")
            w_cmd = [cli_exe, "-m", eff_cpp_model, "-f", tmp_wav_path, "-of", out_prefix, "-osrt", "-l", eff_lang]
        else:
            return "error", f"Backend Whisper không được hỗ trợ: {backend}"

        with STATE_LOCK:
            stopped = _job_stop_reason(job_id, my_token)
            if not stopped:
                job["stage"] = "ai_subtitles"
                _set_job_status(job, f"Đang tải mô hình Whisper ({eff_model})...", "ai_subtitles_loading", model=eff_model)
                _bump_rev(job)
                snap = dict(job)
            else:
                snap = None
        if stopped:
            return stopped, f"AI subtitle {stopped}."
        if snap:
            _emit_job(snap)

        w_env = dict(env or os.environ)
        w_env["HF_HUB_DISABLE_TELEMETRY"] = "1"
        w_env["PYTHONUTF8"] = "1"
        w_env["PYTHONUNBUFFERED"] = "1"

        whisper_proc = subprocess.Popen(
            w_cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
            env=w_env,
            **_popen_kwargs(),
        )
        stopped = _register_proc(job_id, my_token, whisper_proc)
        last_emit = time.monotonic()
        tail_lines: List[str] = []
        if not stopped:
            for raw_line in _iter_process_lines(whisper_proc):
                stripped = raw_line.strip()
                if stripped:
                    tail_lines.append(stripped)
                    if len(tail_lines) > 15:
                        tail_lines.pop(0)
                pos_sec: Optional[float] = None
                stage_sig: Optional[str] = None
                if stripped.startswith("ANTIGRAVITY_WHISPER_STAGE:"):
                    stage_sig = stripped.split(":", 1)[1].strip().lower()
                elif stripped.startswith("ANTIGRAVITY_WHISPER_POS:"):
                    try:
                        pos_sec = max(0.0, float(stripped.split(":", 1)[1].strip()))
                    except ValueError:
                        pos_sec = None
                else:
                    mc = _WHISPER_CUE_LINE_RE.search(stripped)
                    if mc:
                        pos_sec = (
                            int(mc.group(1) or 0) * 3600
                            + int(mc.group(2)) * 60
                            + int(mc.group(3))
                            + int(mc.group(4)) / 1000.0
                        )

                emit_now: Optional[Dict[str, Any]] = None
                with STATE_LOCK:
                    stopped = _job_stop_reason(job_id, my_token)
                    if not stopped:
                        prev_code = job.get("status_code")
                        changed = False
                        if stage_sig == "loading":
                            _set_job_status(job, f"Đang tải mô hình Whisper ({eff_model})...", "ai_subtitles_loading", model=eff_model)
                            changed = True
                        elif stage_sig == "transcribing":
                            if total_dur and total_dur > 0:
                                _set_job_status(job, "Đang tạo phụ đề AI (0.0%)...", "ai_subtitles", pct="0.0")
                            else:
                                _set_job_status(job, "Đang tạo phụ đề AI...", "ai_subtitles_open")
                            changed = True
                        elif pos_sec is not None:
                            if total_dur and total_dur > 0:
                                pct = max(0.0, min(99.5, (pos_sec / total_dur) * 100.0))
                                pct_str = f"{pct:.1f}"
                                job["progress"] = round(pct, 1)
                                _set_job_status(job, f"Đang tạo phụ đề AI ({pct_str}%)...", "ai_subtitles", pct=pct_str)
                            else:
                                _set_job_status(job, "Đang tạo phụ đề AI...", "ai_subtitles_open")
                            changed = True
                        if changed:
                            _bump_rev(job)
                            now_t = time.monotonic()
                            if job.get("status_code") != prev_code or (now_t - last_emit) >= 0.25:
                                last_emit = now_t
                                emit_now = dict(job)
                if stopped:
                    break
                if emit_now is not None:
                    _emit_job(emit_now)

        if stopped:
            _kill_proc_tree(whisper_proc)
        rc_w = whisper_proc.wait()
        with STATE_LOCK:
            stopped = _job_stop_reason(job_id, my_token) or stopped
        if stopped:
            return stopped, f"AI subtitle {stopped}."
        if rc_w != 0:
            err_msg = next((l for l in reversed(tail_lines) if "Error" in l or "ERROR" in l), "") or (
                tail_lines[-1] if tail_lines else f"Whisper exited with code {rc_w}"
            )
            return "error", _redact_text_urls(err_msg)

        produced_srt: Optional[str] = tmp_srt_path if os.path.isfile(tmp_srt_path) else None
        if not produced_srt and tmp_out_dir and os.path.isdir(tmp_out_dir):
            srt_cands = sorted(
                os.path.join(tmp_out_dir, fn)
                for fn in os.listdir(tmp_out_dir)
                if fn.lower().endswith(".srt") and os.path.isfile(os.path.join(tmp_out_dir, fn))
            )
            if srt_cands:
                produced_srt = srt_cands[0]
        if not produced_srt or not os.path.isfile(produced_srt):
            return "error", "Whisper hoàn tất nhưng không tạo ra tệp .srt."

        with open(produced_srt, "r", encoding="utf-8-sig", errors="replace") as rf:
            srt_text = rf.read()

        fd_srt, staged_srt_tmp = tempfile.mkstemp(prefix=".ytdlp_srt_", suffix=".tmp", dir=work_temp_root)
        with os.fdopen(fd_srt, "w", encoding="utf-8", newline="\n") as wf:
            wf.write(srt_text)
        _apply_default_output_mode(staged_srt_tmp)
        try:
            os.replace(staged_srt_tmp, out_srt_path)
        except OSError:
            shutil.copy2(staged_srt_tmp, out_srt_path)
            _apply_default_output_mode(out_srt_path)
            os.remove(staged_srt_tmp)
        staged_srt_tmp = None
        return "ok", out_srt_path
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        with STATE_LOCK:
            stopped = _job_stop_reason(job_id, my_token)
        if stopped:
            return stopped, f"AI subtitle {stopped}."
        return "error", _redact_text_urls(str(exc))
    finally:
        for p in (extract_proc, whisper_proc):
            if p is not None:
                if p.poll() is None:
                    _kill_proc_tree(p)
                    try:
                        p.wait(timeout=3)
                    except Exception:
                        pass
                try:
                    if p.stdout:
                        p.stdout.close()
                except Exception:
                    pass
                with STATE_LOCK:
                    if ACTIVE_PROCS.get(job_id) is p:
                        ACTIVE_PROCS.pop(job_id, None)
        for fp in (tmp_wav_path, staged_srt_tmp):
            if fp and os.path.exists(fp):
                try:
                    os.remove(fp)
                except OSError:
                    pass
        if tmp_out_dir and os.path.isdir(tmp_out_dir):
            shutil.rmtree(tmp_out_dir, ignore_errors=True)


def _whisper_worker(job_id: str, worker_token: Optional[str] = None) -> None:
    """Execute a queued on-demand AI subtitle generation job."""
    my_token = worker_token or uuid.uuid4().hex
    final_status: Optional[str] = None
    was_removed = False
    stage_dir = ""
    try:
        if not _try_acquire_live_job_lock(job_id):
            with STATE_LOCK:
                RUNNING_JOB_IDS.discard(job_id)
                if WORKER_TOKENS.get(job_id) == my_token:
                    WORKER_TOKENS.pop(job_id, None)
            return
        _sync_job_from_disk_locked(job_id)
        with STATE_LOCK:
            if worker_token is None:
                RUNNING_JOB_IDS.add(job_id)
                WORKER_TOKENS[job_id] = my_token
            job = JOBS.get(job_id)
            if not job or job_id in REMOVED_JOBS:
                was_removed = True
                return
            if job_id in CANCELLED_JOBS or job.get("status") == "cancelled":
                stage_dir = str(job.get("stage_dir") or (job.get("params") or {}).get("stage_dir") or "")
                if job.get("status") != "cancelled":
                    job["status"] = "cancelled"
                    job["stage"] = "cancelled"
                    job["progress"] = 0.0
                    job["speed"] = ""
                    job["eta"] = ""
                    job["final_file"] = None
                    _set_job_status(job, "Đã hủy tải.", "cancelled")
                    _bump_rev(job)
                final_status = "cancelled"
                snap = dict(job)
            elif job_id in PAUSED_JOBS or job.get("status") == "paused":
                if job.get("status") != "paused":
                    job["status"] = "paused"
                    job["stage"] = "paused"
                    job["speed"] = ""
                    job["eta"] = ""
                    pct_val = f"{float(job.get('progress') or 0):.1f}"
                    _set_job_status(job, f"Đã tạm dừng ({pct_val}%)", "paused", pct=pct_val)
                    _bump_rev(job)
                final_status = "paused"
                snap = dict(job)
            elif job.get("status") != "queued":
                return
            else:
                params = dict(job.get("params") or {})
                abs_media = str(params.get("source_media") or "")
                stage_dir = str(job.get("stage_dir") or params.get("stage_dir") or "")
                lang = _sanitize_whisper_lang(params.get("lang", "auto"), strict=False)
                raw_model = str(params.get("model") or "small").strip()
                model_name = raw_model if raw_model in VALID_WHISPER_MODELS else "small"
                embed = bool(params.get("embed", False))
                job["status"] = "running"
                job["stage"] = "ai_subtitles"
                job["engine"] = "whisper"
                job["error"] = None
                job["speed"] = ""
                job["eta"] = ""
                _set_job_status(job, "Đang tách âm thanh 16kHz cho AI...", "ai_subtitles_extract")
                _bump_rev(job)
                snap = dict(job)
                start_snap = dict(job)
                final_status = None

        if final_status in ("paused", "cancelled"):
            save_jobs()
            _emit_job(snap)
            return

        _emit_job(start_snap)

        tools = discover_tools()
        env = build_subprocess_env(tools)
        ffmpeg_exe = tools.get("ffmpeg")
        w_info = discover_whisper_backend()

        real_media = os.path.realpath(abs_media) if abs_media else ""
        if not abs_media or not real_media or not _is_path_allowed(abs_media) or not _is_path_allowed(real_media) or not os.path.isfile(real_media):
            res_status, res_msg = "error", "Đường dẫn tệp media không hợp lệ hoặc không còn tồn tại."
        elif not ffmpeg_exe:
            res_status, res_msg = "error", "Chưa tìm thấy ffmpeg để tách âm thanh cho AI."
        elif not w_info.get("available"):
            res_status, res_msg = "error", "Chưa cài đặt công cụ nhận diện giọng nói (Whisper)."
        else:
            media_stem, media_ext = os.path.splitext(real_media)
            out_srt_path = f"{media_stem}.{lang}.srt" if lang != "auto" else f"{media_stem}.srt"
            res_status, res_msg = _transcribe_media_to_srt(
                job=job,
                job_id=job_id,
                my_token=my_token,
                ffmpeg_exe=ffmpeg_exe,
                src_media_path=real_media,
                out_srt_path=out_srt_path,
                model_name=model_name,
                lang=lang,
                backend_info=w_info,
                env=env,
                stage_dir=stage_dir or None,
            )
            if (
                res_status == "ok"
                and embed
                and media_ext.lower() in (".mp4", ".m4v", ".mov", ".mkv", ".webm")
                and os.path.isfile(out_srt_path)
                and os.path.getsize(out_srt_path) > 0
            ):
                with STATE_LOCK:
                    stop_pre_emb = _job_stop_reason(job_id, my_token)
                if stop_pre_emb:
                    res_status, res_msg = stop_pre_emb, f"AI subtitle {stop_pre_emb}."
                elif not _is_path_allowed(real_media) or os.path.realpath(abs_media) != real_media:
                    res_status, res_msg = "error", "Đường dẫn tệp media đã thay đổi hoặc không hợp lệ."
                else:
                    emb_stops: List[str] = []
                    if not _embed_srt_into_staged_video(
                        ffmpeg_exe,
                        real_media,
                        [out_srt_path],
                        job_id=job_id,
                        token=my_token,
                        env=env,
                        stop_out=emb_stops,
                    ):
                        if emb_stops:
                            res_status, res_msg = emb_stops[0], f"AI subtitle {emb_stops[0]}."
                        else:
                            res_status, res_msg = "error", "Không thể nhúng phụ đề AI vào video."

        emit_snap: Optional[Dict[str, Any]] = None
        with STATE_LOCK:
            job = JOBS.get(job_id)
            stop_reason = _job_stop_reason(job_id, my_token) or (
                res_status if res_status in ("paused", "cancelled", "removed") else None
            )
            if not job or stop_reason == "removed":
                was_removed = True
            elif stop_reason == "paused":
                pct_val = f"{float(job.get('progress') or 0):.1f}"
                job["status"] = "paused"
                job["stage"] = "paused"
                job["speed"] = ""
                job["eta"] = ""
                _set_job_status(job, f"Đã tạm dừng ({pct_val}%)", "paused", pct=pct_val)
                final_status = "paused"
            elif stop_reason == "cancelled":
                job["status"] = "cancelled"
                job["stage"] = "cancelled"
                job["progress"] = 0.0
                job["speed"] = ""
                job["eta"] = ""
                job["final_file"] = None
                _set_job_status(job, "Đã hủy tải.", "cancelled")
                final_status = "cancelled"
            elif res_status == "ok" and os.path.isfile(res_msg):
                job["final_file"] = res_msg
                job["filename"] = os.path.basename(res_msg)
                job["file_size"] = os.path.getsize(res_msg)
                job["created_output"] = True
                job["status"] = "completed"
                job["stage"] = "done"
                job["progress"] = 100.0
                job["speed"] = ""
                job["eta"] = ""
                job["finished_at"] = time.time()
                _set_job_status(job, "Hoàn tất phụ đề AI (.srt)!", "done")
                final_status = "completed"
            else:
                safe_err = _redact_text_urls(res_msg or "Không thể tạo phụ đề AI.")
                job["status"] = "failed"
                job["stage"] = "error"
                job["speed"] = ""
                job["eta"] = ""
                job["final_file"] = None
                job["error"] = safe_err
                _set_job_status(job, f"Lỗi: {safe_err[:120]}", "failed", err=safe_err[:120])
                job["finished_at"] = time.time()
                final_status = "failed"
            if not was_removed and job:
                _bump_rev(job)
                emit_snap = dict(job)

        if stage_dir and os.path.isdir(stage_dir) and final_status in ("completed", "cancelled", "failed", None) and not was_removed:
            shutil.rmtree(stage_dir, ignore_errors=True)
            with STATE_LOCK:
                jref = JOBS.get(job_id)
                if jref is not None:
                    jref["stage_dir"] = None
        if was_removed:
            if stage_dir and os.path.isdir(stage_dir):
                shutil.rmtree(stage_dir, ignore_errors=True)
            return
        save_jobs()
        if emit_snap is not None:
            _emit_job(emit_snap)
    except Exception as exc:
        log(f"whisper job {job_id} exception: {exc}")
        err_snap: Optional[Dict[str, Any]] = None
        with STATE_LOCK:
            job = JOBS.get(job_id)
            if job and job_id not in REMOVED_JOBS:
                job["status"] = "failed"
                job["stage"] = "error"
                job["speed"] = ""
                job["eta"] = ""
                job["final_file"] = None
                job["error"] = _redact_text_urls(str(exc))
                safe_exc = job["error"][:120]
                _set_job_status(job, f"Lỗi: {safe_exc}", "failed", err=safe_exc)
                job["finished_at"] = time.time()
                _bump_rev(job)
                final_status = "failed"
                err_snap = dict(job)
        save_jobs()
        if err_snap is not None:
            _emit_job(err_snap)
    finally:
        if stage_dir and os.path.isdir(stage_dir) and final_status != "paused":
            shutil.rmtree(stage_dir, ignore_errors=True)
            with STATE_LOCK:
                jref = JOBS.get(job_id)
                if jref is not None and jref.get("stage_dir") == stage_dir:
                    jref["stage_dir"] = None
        _release_live_job_lock(job_id)
        with STATE_LOCK:
            owns_slot = WORKER_TOKENS.get(job_id) in (None, my_token)
            if owns_slot:
                CANCELLED_JOBS.discard(job_id)
                PAUSED_JOBS.discard(job_id)
                REMOVED_JOBS.discard(job_id)
                LIVE_STOPPING_JOBS.discard(job_id)
                LIVE_SIGNALED_PROCS.pop(job_id, None)
                ACTIVE_PROCS.pop(job_id, None)
                RUNNING_JOB_IDS.discard(job_id)
                WORKER_TOKENS.pop(job_id, None)
        _schedule_queue()


def _schedule_queue() -> None:
    to_start: List[tuple[str, str, bool]] = []
    with STATE_LOCK:
        limit = _clamp_int(SETTINGS.get("max_concurrent"), 1, 5, 2)
        deferred: List[str] = []
        while len(RUNNING_JOB_IDS) < limit and JOB_QUEUE:
            next_id = JOB_QUEUE.pop(0)
            job = JOBS.get(next_id)
            if not job or job.get("status") != "queued":
                continue
            if (job.get("params") or {}).get("is_merge_job"):
                continue
            if next_id in RUNNING_JOB_IDS:
                deferred.append(next_id)
                continue
            token = uuid.uuid4().hex
            RUNNING_JOB_IDS.add(next_id)
            WORKER_TOKENS[next_id] = token
            is_ai_sub = (job.get("preset") or (job.get("params") or {}).get("preset")) == "ai_subtitles"
            to_start.append((next_id, token, is_ai_sub))
        if deferred:
            JOB_QUEUE[:0] = deferred
    for jid, token, is_ai_sub in to_start:
        worker_fn = _whisper_worker if is_ai_sub else _download_worker
        t = threading.Thread(target=worker_fn, args=(jid, token), daemon=True)
        t.start()


def _download_worker(job_id: str, worker_token: Optional[str] = None) -> None:
    job: Optional[Dict[str, Any]] = None
    cookie_file: Optional[str] = None
    my_token = worker_token or uuid.uuid4().hex
    final_status: Optional[str] = None
    was_removed = False
    batch_group_id: Optional[str] = None
    target_dir = ""
    work_dir = ""
    try:
        tools = discover_tools()
        env = build_subprocess_env(tools)
        snap = None
        start_snap = None
        if not _try_acquire_live_job_lock(job_id):
            with STATE_LOCK:
                RUNNING_JOB_IDS.discard(job_id)
                if WORKER_TOKENS.get(job_id) == my_token:
                    WORKER_TOKENS.pop(job_id, None)
            return
        _sync_job_from_disk_locked(job_id)
        with STATE_LOCK:
            if worker_token is None:
                RUNNING_JOB_IDS.add(job_id)
                WORKER_TOKENS[job_id] = my_token
            job = JOBS.get(job_id)
            if not job or job_id in REMOVED_JOBS:
                was_removed = True
                return
            if job_id in CANCELLED_JOBS or job.get("status") == "cancelled":
                if job.get("status") != "cancelled":
                    job["status"] = "cancelled"
                    job["stage"] = "cancelled"
                    job["progress"] = 0.0
                    job["speed"] = ""
                    job["eta"] = ""
                    job["final_file"] = None
                    _set_job_status(job, "Đã hủy tải.", "cancelled")
                    _cleanup_partial_files(job)
                    job["temp_files"] = []
                    job["stage_dir"] = None
                    _bump_rev(job)
                final_status = "cancelled"
                snap = dict(job)
            elif job_id in PAUSED_JOBS or job.get("status") == "paused":
                if job.get("status") != "paused":
                    job["status"] = "paused"
                    job["stage"] = "paused"
                    job["speed"] = ""
                    job["eta"] = ""
                    pct_val = f"{float(job.get('progress') or 0):.1f}"
                    _set_job_status(job, f"Đã tạm dừng ({pct_val}%)", "paused", pct=pct_val)
                    _bump_rev(job)
                final_status = "paused"
                snap = dict(job)
            elif job.get("status") != "queued":
                final_status = job.get("status")
                return
            else:
                params = dict(job.get("params") or {})
                url = params.get("url") or job["url"]
                preset = params.get("preset") or job.get("preset") or "best_mp4"
                format_id = params.get("format_id")
                merge_audio = bool(params.get("merge_audio", True))
                is_audio = preset in AUDIO_PRESETS or (format_id is not None and not merge_audio)
                force_cfr = _to_bool(params.get("force_cfr", SETTINGS.get("force_cfr", False)))
                loudnorm_lufs = _to_bool(params.get("loudnorm_lufs", SETTINGS.get("loudnorm_lufs", False)), False)
                trim_silence = _to_bool(params.get("trim_silence", SETTINGS.get("trim_silence", False)), False)
                auto_ai_subs = _to_bool(params.get("auto_ai_subs", SETTINGS.get("auto_ai_subs", False)), False)
                raw_w_model = str(params.get("whisper_model") or SETTINGS.get("whisper_model") or "small").strip()
                whisper_model = raw_w_model if raw_w_model in VALID_WHISPER_MODELS else "small"
                whisper_lang = _sanitize_whisper_lang(params.get("whisper_lang", SETTINGS.get("whisper_lang", "auto")), strict=False)
                live_from_start = _to_bool(params.get("live_from_start", False), False)

                use_aria2c = bool(params.get("use_aria2c", SETTINGS.get("use_aria2c", True))) and bool(tools.get("aria2c"))
                embed_subs = bool(params.get("embed_subs", SETTINGS.get("embed_subs", False)))
                save_subs_file = bool(params.get("save_subs_file", SETTINGS.get("save_subs_file", False)))
                embed_thumb = bool(params.get("embed_thumbnail", SETTINGS.get("embed_thumbnail", True)))
                sb_mode = params.get("sponsorblock_mode") or SETTINGS.get("sponsorblock_mode") or "off"
                policy = params.get("conflict_policy") or SETTINGS.get("conflict_policy") or "rename"
                split_chapters = bool(params.get("split_chapters", False)) and preset != "clip_gif"
                raw_param_sections = params.get("sections")
                if split_chapters:
                    sections: List[str] = []
                    section = None
                elif isinstance(raw_param_sections, list) and raw_param_sections:
                    sections = [s.strip() for s in raw_param_sections if isinstance(s, str) and s.strip()]
                    section = sections[0] if len(sections) == 1 else None
                else:
                    legacy_sec = params.get("section")
                    sections = [legacy_sec.strip()] if isinstance(legacy_sec, str) and legacy_sec.strip() else []
                    section = sections[0] if sections else None
                merge_clips = _to_bool(params.get("merge_clips", True), True)
                eff_merge_clips = merge_clips or (preset == "clip_gif")
                is_multi_clip = len(sections) > 1
                multi_output = split_chapters or (is_multi_clip and not eff_merge_clips)
                playback_speed = params.get("playback_speed")
                filename_prefix = str(params.get("filename_prefix") or "")
                speed_sources = job.get("speed_stage_sources") if (playback_speed and preset != "clip_gif") else None
                batch_group_id = params.get("batch_group_id")
                if preset == "clip_gif":
                    if len(sections) <= 1:
                        eff_sections = [_resolve_gif_section(sections[0] if sections else None)]
                    else:
                        eff_sections = [_resolve_gif_section(s) for s in sections]
                else:
                    eff_sections = list(sections)
                has_section = bool(eff_sections)
                job["section_duration"] = _compute_sections_duration(eff_sections)
                target_dir = safe_download_dir(
                    params.get("target_dir")
                    or job.get("download_dir")
                    or _resolve_target_dir(
                        is_audio=is_audio,
                        explicit_dir=params.get("download_dir"),
                        source_url=params.get("page_url") or url,
                    )
                )
                rate_limit = params.get("rate_limit")
                if rate_limit is None:
                    rate_limit = SETTINGS.get("rate_limit", "")
                aria2c_conns = _clamp_int(params.get("aria2c_connections", SETTINGS.get("aria2c_connections")), 1, 16, 16)
                tpl_key = params.get("filename_template") or SETTINGS.get("filename_template") or "title_id"
                referer = _optional_valid_url(params.get("referer"))
                fallback_url = _optional_valid_url(params.get("fallback_url"))
                fallback_referer = _optional_valid_url(params.get("fallback_referer"))
                fallback_is_audio = bool(params.get("fallback_is_audio", False))
                disambiguate_title = bool(params.get("disambiguate_title", False))
                custom_title = params.get("custom_title")
                fallback_title = custom_title or (
                    job.get("title")
                    if isinstance(job.get("title"), str) and not job["title"].startswith(("http://", "https://"))
                    else None
                )
                if playback_speed and fallback_title and not custom_title:
                    fallback_title = fallback_title.removesuffix(f" [{_format_speed_label(playback_speed)}x]")
                if is_multi_clip and fallback_title and not custom_title:
                    fallback_title = fallback_title.removesuffix(f" ({len(sections)} clips)")

                work_dir = target_dir
                if (
                    policy in ("rename", "overwrite")
                    or split_chapters
                    or is_multi_clip
                    or playback_speed
                    or save_subs_file
                    or preset == "clip_gif"
                    or loudnorm_lufs
                    or trim_silence
                    or (auto_ai_subs and preset != "clip_gif")
                ):
                    default_stage = os.path.join(target_dir, f".ytdlp_stage_{job_id}")
                    existing_stage = job.get("stage_dir")
                    if (
                        isinstance(existing_stage, str)
                        and existing_stage
                        and _is_within_dir(existing_stage, target_dir)
                        and os.path.realpath(existing_stage) != os.path.realpath(target_dir)
                    ):
                        work_dir = existing_stage
                    else:
                        work_dir = default_stage
                    os.makedirs(work_dir, exist_ok=True)
                    job["stage_dir"] = work_dir
                else:
                    job["stage_dir"] = None

                raw_gif_src = job.get("gif_stage_source") if preset == "clip_gif" else None
                gif_source = (
                    os.path.realpath(raw_gif_src)
                    if (
                        isinstance(raw_gif_src, str)
                        and raw_gif_src
                        and work_dir != target_dir
                        and _is_within_dir(raw_gif_src, work_dir)
                        and os.path.isfile(raw_gif_src)
                        and os.path.getsize(raw_gif_src) > 0
                    )
                    else None
                )
                raw_merged_src = job.get("merged_clip_stage_source") if (is_multi_clip and eff_merge_clips) else None
                merged_clip_source = (
                    os.path.realpath(raw_merged_src)
                    if (
                        isinstance(raw_merged_src, str)
                        and raw_merged_src
                        and work_dir != target_dir
                        and _is_within_dir(raw_merged_src, work_dir)
                        and os.path.isfile(raw_merged_src)
                        and os.path.getsize(raw_merged_src) > 0
                    )
                    else None
                )
                raw_saved_clips = job.get("staged_clip_files") if (is_multi_clip and work_dir != target_dir) else None
                resumable_staged_clips = (
                    [os.path.realpath(p) for p in raw_saved_clips]
                    if (
                        not (speed_sources or gif_source or merged_clip_source)
                        and isinstance(raw_saved_clips, list)
                        and len(raw_saved_clips) == len(eff_sections)
                        and all(
                            isinstance(p, str)
                            and p
                            and _is_within_dir(p, work_dir)
                            and os.path.isfile(p)
                            and os.path.getsize(p) > 0
                            for p in raw_saved_clips
                        )
                    )
                    else None
                )

                preexisting_target_files: set[str] = set()
                if work_dir == target_dir and os.path.isdir(target_dir):
                    try:
                        for fn in os.listdir(target_dir):
                            fp = os.path.join(target_dir, fn)
                            if os.path.isfile(fp):
                                preexisting_target_files.add(os.path.normcase(os.path.realpath(fp)))
                    except OSError:
                        pass

                cookies_txt = EPHEMERAL_COOKIES.get(job_id)
                if not speed_sources and not gif_source and not merged_clip_source and not resumable_staged_clips:
                    cookie_file = _write_ephemeral_cookies(cookies_txt)

                job.pop("saw_already_exists", None)
                job["download_dir"] = target_dir
                job["status"] = "running"
                job["stage"] = "starting"
                job["engine"] = (
                    "ffmpeg (clip)"
                    if (has_section or preset == "clip_gif")
                    else (f"aria2c ({aria2c_conns} luồng)" if use_aria2c else "yt-dlp")
                )
                _set_job_status(job, "Đang khởi tạo tải xuống...", "starting")
                job["error"] = None
                _bump_rev(job)
                start_snap = dict(job)

        if snap is not None:
            if final_status in ("paused", "cancelled"):
                save_jobs()
            _emit_job(snap)
            return

        _emit_job(start_snap)

        if speed_sources or gif_source or merged_clip_source or resumable_staged_clips:
            rc, tail = 0, ""
        else:
            with STATE_LOCK:
                job["staged_clip_files"] = []
            cmd = _build_download_args(
                tools=tools,
                url=url,
                preset=preset,
                format_id=format_id,
                merge_audio=merge_audio,
                download_dir=work_dir,
                use_aria2c=use_aria2c,
                embed_subs=embed_subs,
                rate_limit=str(rate_limit or ""),
                aria2c_connections=aria2c_conns,
                filename_template=tpl_key,
                section=section,
                split_chapters=split_chapters,
                embed_thumbnail=embed_thumb,
                sponsorblock_mode=sb_mode,
                conflict_policy=policy,
                cookies_file=cookie_file,
                referer=referer,
                custom_title=custom_title,
                disambiguate_title=disambiguate_title,
                filename_prefix=filename_prefix,
                save_subs_file=save_subs_file,
                sections=sections,
                live_from_start=live_from_start,
            )
            log(f"job {job_id} start: {_redact_cmd_for_log(cmd)}")
            rc, tail = _run_ytdlp_attempt(job_id, job, cmd, env)

        with STATE_LOCK:
            cancelled = job_id in CANCELLED_JOBS
            paused = job_id in PAUSED_JOBS
            removed = job_id in REMOVED_JOBS
            live_stopping = job_id in LIVE_STOPPING_JOBS

        # Automatic fallback to native yt-dlp if aria2c failed (not paused/cancelled/removed/live_stopping)
        if rc != 0 and not cancelled and not paused and not removed and not live_stopping and use_aria2c and not has_section and preset != "clip_gif":
            log(f"job {job_id} aria2c attempt failed (rc={rc}), falling back to native yt-dlp")
            with STATE_LOCK:
                job["staged_clip_files"] = []
                job["stage"] = "fallback"
                job["engine"] = "yt-dlp (fallback)"
                _set_job_status(job, "aria2c gặp lỗi, đang thử lại bằng chế độ chuẩn yt-dlp...", "fallback_native")
                job["speed"] = ""
                job["eta"] = ""
                _bump_rev(job)
                fb_snap = dict(job)
            _emit_job(fb_snap)

            fallback_cmd = _build_download_args(
                tools=tools,
                url=url,
                preset=preset,
                format_id=format_id,
                merge_audio=merge_audio,
                download_dir=work_dir,
                use_aria2c=False,
                embed_subs=embed_subs,
                rate_limit=str(rate_limit or ""),
                aria2c_connections=aria2c_conns,
                filename_template=tpl_key,
                section=section,
                split_chapters=split_chapters,
                embed_thumbnail=embed_thumb,
                sponsorblock_mode=sb_mode,
                conflict_policy=policy,
                cookies_file=cookie_file,
                referer=referer,
                custom_title=custom_title,
                disambiguate_title=disambiguate_title,
                filename_prefix=filename_prefix,
                save_subs_file=save_subs_file,
                sections=sections,
                live_from_start=live_from_start,
            )
            rc, tail = _run_ytdlp_attempt(job_id, job, fallback_cmd, env)
            with STATE_LOCK:
                cancelled = job_id in CANCELLED_JOBS
                paused = job_id in PAUSED_JOBS
                removed = job_id in REMOVED_JOBS
                live_stopping = job_id in LIVE_STOPPING_JOBS

        # Automatic fallback to captured sniffer stream if yt-dlp returned Unsupported URL / No video formats
        if (
            rc != 0
            and not cancelled
            and not paused
            and not removed
            and not live_stopping
            and fallback_url
            and fallback_url != url
            and ("Unsupported URL" in tail or "No video formats found" in tail)
        ):
            fb_preset = preset if (preset in AUDIO_PRESETS or preset == "clip_gif") else "direct_media"
            fb_ref = fallback_referer or referer
            log(f"job {job_id} unsupported page URL, falling back to detected media {_redact_url(fallback_url)}")
            with STATE_LOCK:
                job["staged_clip_files"] = []
                job["stage"] = "fallback"
                job["engine"] = "direct media (fallback)"
                _set_job_status(job, "Trang không hỗ trợ trực tiếp — đang tự tải luồng media bắt được...", "fallback_media")
                job["speed"] = ""
                job["eta"] = ""
                _bump_rev(job)
                m_snap = dict(job)
            _emit_job(m_snap)

            media_cmd = _build_download_args(
                tools=tools,
                url=fallback_url,
                preset=fb_preset,
                format_id=None,
                merge_audio=not fallback_is_audio and fb_preset != "direct_media",
                download_dir=work_dir,
                use_aria2c=use_aria2c,
                embed_subs=False,
                rate_limit=str(rate_limit or ""),
                aria2c_connections=aria2c_conns,
                filename_template=tpl_key,
                section=section,
                split_chapters=False,
                embed_thumbnail=embed_thumb,
                sponsorblock_mode="off",
                conflict_policy=policy,
                cookies_file=cookie_file,
                referer=fb_ref,
                custom_title=fallback_title,
                disambiguate_title=disambiguate_title,
                filename_prefix=filename_prefix,
                sections=sections,
                live_from_start=live_from_start,
            )
            rc, tail = _run_ytdlp_attempt(job_id, job, media_cmd, env)
            with STATE_LOCK:
                cancelled = job_id in CANCELLED_JOBS
                paused = job_id in PAUSED_JOBS
                removed = job_id in REMOVED_JOBS
                live_stopping = job_id in LIVE_STOPPING_JOBS
            if rc != 0 and not cancelled and not paused and not removed and not live_stopping and use_aria2c and not has_section and fb_preset != "clip_gif":
                with STATE_LOCK:
                    job["staged_clip_files"] = []
                media_cmd_native = _build_download_args(
                    tools=tools,
                    url=fallback_url,
                    preset=fb_preset,
                    format_id=None,
                    merge_audio=not fallback_is_audio and fb_preset != "direct_media",
                    download_dir=work_dir,
                    use_aria2c=False,
                    embed_subs=False,
                    rate_limit=str(rate_limit or ""),
                    aria2c_connections=aria2c_conns,
                    filename_template=tpl_key,
                    section=section,
                    split_chapters=False,
                    embed_thumbnail=embed_thumb,
                    sponsorblock_mode="off",
                    conflict_policy=policy,
                    cookies_file=cookie_file,
                    referer=fb_ref,
                    custom_title=fallback_title,
                    disambiguate_title=disambiguate_title,
                    filename_prefix=filename_prefix,
                    sections=sections,
                    live_from_start=live_from_start,
                )
                rc, tail = _run_ytdlp_attempt(job_id, job, media_cmd_native, env)

        with STATE_LOCK:
            live_stopping = job_id in LIVE_STOPPING_JOBS
            cancelled = job_id in CANCELLED_JOBS
            paused = job_id in PAUSED_JOBS
            removed = job_id in REMOVED_JOBS
        if live_stopping and not cancelled and not paused and not removed:
            fin_now = job.get("final_file")
            has_final_media = (
                isinstance(fin_now, str)
                and bool(fin_now)
                and not fin_now.lower().endswith(".part")
                and _is_within_dir(fin_now, work_dir)
                and os.path.isfile(fin_now)
                and os.path.getsize(fin_now) > 0
            )
            if rc != 0 or not has_final_media:
                rc_salv, salvaged_path = _salvage_live_recording(
                    job=job,
                    job_id=job_id,
                    my_token=my_token,
                    ffmpeg_exe=tools.get("ffmpeg"),
                    ffprobe_exe=tools.get("ffprobe"),
                    work_dir=work_dir,
                    target_dir=target_dir,
                    is_audio=is_audio,
                    cookie_file=cookie_file,
                    preexisting_target_files=preexisting_target_files,
                    env=env,
                )
                if rc_salv == 0 and salvaged_path:
                    rc = 0

        concat_result: Optional[str] = None
        concat_output = ""
        with STATE_LOCK:
            can_post_multiclip = (
                is_multi_clip
                and rc == 0
                and not _job_stop_reason(job_id, my_token)
                and not speed_sources
                and not gif_source
            )
        if can_post_multiclip:
            if eff_merge_clips and merged_clip_source and os.path.isfile(merged_clip_source):
                concat_result, concat_output = "ok", merged_clip_source
                with STATE_LOCK:
                    job["final_file"] = merged_clip_source
                    job["filename"] = os.path.basename(merged_clip_source)
            else:
                staged_all = _collect_staged_files(work_dir, exclude_path=cookie_file)
                staged_media = [p for p in staged_all if not p.lower().endswith(SIDECAR_MEDIA_SKIP_EXTS)]
                with STATE_LOCK:
                    recorded_clips = list(job.get("staged_clip_files") or [])
                clip_files: List[str] = []
                seen_real: set[str] = set()
                for raw_p in recorded_clips:
                    if not isinstance(raw_p, str) or not raw_p:
                        continue
                    if (
                        _is_within_dir(raw_p, work_dir)
                        and os.path.isfile(raw_p)
                        and not raw_p.lower().endswith(SIDECAR_MEDIA_SKIP_EXTS)
                    ):
                        rp = os.path.realpath(raw_p)
                        if rp not in seen_real:
                            seen_real.add(rp)
                            clip_files.append(rp)
                if not clip_files or len(clip_files) < len(staged_media):
                    clip_files = sorted(staged_media)

                if eff_merge_clips and len(clip_files) >= 2:
                    first_stem = os.path.splitext(os.path.basename(clip_files[0]))[0]
                    clean_stem = re.sub(r"\s*\[clip \d+\]$", "", first_stem, flags=re.IGNORECASE).strip() or "Highlight"
                    if not clean_stem.endswith(" [Highlight]"):
                        clean_stem = f"{clean_stem} [Highlight]"
                    merged_out_base = os.path.join(work_dir, clean_stem)
                    with STATE_LOCK:
                        jref = JOBS.get(job_id) if job_id in JOBS else job
                        if jref is not None:
                            jref["staged_clip_files"] = list(clip_files)
                            _bump_rev(jref)
                        if job is not None and job is not jref:
                            job["staged_clip_files"] = list(clip_files)
                    save_jobs()
                    concat_result, concat_output = _concat_staged_clips(
                        job=job,
                        job_id=job_id,
                        my_token=my_token,
                        ffmpeg_exe=tools.get("ffmpeg"),
                        ffprobe_exe=tools.get("ffprobe"),
                        work_dir=work_dir,
                        clip_files=clip_files,
                        merged_out_base=merged_out_base,
                        is_audio=is_audio,
                        env=env,
                    )
                    if concat_result == "error":
                        rc, tail = 1, concat_output
                elif eff_merge_clips and len(clip_files) == 1:
                    only_clip = clip_files[0]
                    first_stem, first_ext = os.path.splitext(os.path.basename(only_clip))
                    clean_stem = re.sub(r"\s*\[clip \d+\]$", "", first_stem, flags=re.IGNORECASE).strip()
                    if clean_stem and clean_stem != first_stem:
                        renamed_only = os.path.join(work_dir, f"{clean_stem}{first_ext}")
                        if not os.path.exists(renamed_only):
                            try:
                                os.replace(only_clip, renamed_only)
                                only_clip = renamed_only
                            except OSError:
                                pass
                    with STATE_LOCK:
                        job["final_file"] = only_clip
                        job["filename"] = os.path.basename(only_clip)
                elif not eff_merge_clips:
                    renamed_clips: List[str] = []
                    for cp in clip_files:
                        c_dir = os.path.dirname(cp)
                        c_stem, c_ext = os.path.splitext(os.path.basename(cp))
                        m_clip = re.match(r"^(.*?)\s*\[clip (\d+)\]$", c_stem, flags=re.IGNORECASE)
                        if m_clip and m_clip.group(1).strip():
                            nice_name = f"{m_clip.group(1).strip()} - Clip {m_clip.group(2)}{c_ext}"
                            nice_path = os.path.join(c_dir, nice_name)
                            if nice_path != cp and not os.path.exists(nice_path):
                                try:
                                    os.replace(cp, nice_path)
                                    cp = nice_path
                                except OSError:
                                    pass
                        renamed_clips.append(cp)
                    if renamed_clips:
                        with STATE_LOCK:
                            job["final_file"] = renamed_clips[0]
                            job["filename"] = os.path.basename(renamed_clips[0])
                            job["staged_clip_files"] = renamed_clips

        gif_result = None
        gif_output = ""
        ai_sub_result = None
        generated_ai_srt = False
        speed_result = None
        speed_output = ""
        ap_result = None
        ap_error = ""
        compat_result = None
        compat_error = ""
        with STATE_LOCK:
            not_stopped = (
                rc == 0
                and concat_result not in ("paused", "cancelled", "removed", "error")
                and not _job_stop_reason(job_id, my_token)
            )
            can_gif = (preset == "clip_gif") and not_stopped
            can_speed = bool(playback_speed) and preset != "clip_gif" and not_stopped
            can_audio_post = (loudnorm_lufs or trim_silence) and preset != "clip_gif" and not_stopped
            job_is_live = bool(job.get("is_live"))
        if can_gif:
            if gif_source and os.path.isfile(gif_source):
                gif_src = gif_source
            else:
                staged = _collect_staged_files(work_dir, exclude_path=cookie_file)
                media = [path for path in staged if not path.lower().endswith(SIDECAR_MEDIA_SKIP_EXTS)]
                final_cand = job.get("final_file")
                if (
                    final_cand
                    and _is_within_dir(final_cand, work_dir)
                    and os.path.isfile(final_cand)
                    and not final_cand.lower().endswith(SIDECAR_MEDIA_SKIP_EXTS)
                ):
                    gif_src = os.path.realpath(final_cand)
                elif media:
                    gif_src = max(media, key=os.path.getsize)
                else:
                    gif_src = ""
            if gif_src and gif_src.lower().endswith(".gif"):
                gif_result, gif_output = "ok", gif_src
            else:
                if gif_src:
                    with STATE_LOCK:
                        jref = JOBS.get(job_id)
                        if jref is not None:
                            jref["gif_stage_source"] = gif_src
                            _bump_rev(jref)
                    save_jobs()
                gif_result, gif_output = _convert_staged_to_gif(
                    job,
                    job_id,
                    my_token,
                    tools.get("ffmpeg"),
                    tools.get("ffprobe"),
                    gif_src,
                    playback_speed=playback_speed,
                    env=env,
                )
            if gif_result == "error":
                rc, tail = 1, gif_output
        else:
            if auto_ai_subs and not_stopped and not job_is_live and preset != "clip_gif" and work_dir != target_dir:
                ai_done_set = set(job.get("ai_subs_stage_done") or [])
                if speed_sources:
                    staged_srts = [
                        f for f in _collect_staged_files(work_dir, exclude_path=cookie_file)
                        if f.lower().endswith(".srt") and os.path.getsize(f) > 0
                    ]
                    for sp in speed_sources:
                        if not isinstance(sp, str) or not _is_within_dir(sp, work_dir):
                            continue
                        sp_stem_lower = os.path.splitext(os.path.basename(sp))[0].lower()
                        sp_expected = (
                            f"{os.path.splitext(sp)[0]}.{whisper_lang}.srt"
                            if whisper_lang != "auto"
                            else f"{os.path.splitext(sp)[0]}.srt"
                        )
                        has_matching_srt = (
                            (os.path.isfile(sp_expected) and os.path.getsize(sp_expected) > 0)
                            or any(
                                os.path.basename(sf).lower() == f"{sp_stem_lower}.srt"
                                or os.path.basename(sf).lower().startswith(sp_stem_lower + ".")
                                or os.path.basename(sf).lower().startswith(sp_stem_lower + " [")
                                for sf in staged_srts
                            )
                        )
                        if sp in ai_done_set or has_matching_srt:
                            generated_ai_srt = True
                w_info = discover_whisper_backend()
                ffmpeg_exe = tools.get("ffmpeg")
                if not w_info.get("available"):
                    log(f"job {job_id} auto_ai_subs skipped: Whisper backend not installed")
                elif not ffmpeg_exe:
                    log(f"job {job_id} auto_ai_subs skipped: ffmpeg not found")
                else:
                    if speed_sources:
                        ai_sub_sources = [p for p in speed_sources if _is_within_dir(p, work_dir) and os.path.isfile(p)]
                    else:
                        staged = _collect_staged_files(work_dir, exclude_path=cookie_file)
                        media = [path for path in staged if not path.lower().endswith(SIDECAR_MEDIA_SKIP_EXTS)]
                        final_cand = job.get("final_file")
                        if multi_output:
                            ai_sub_sources = sorted(media)
                        elif final_cand and _is_within_dir(final_cand, work_dir) and os.path.isfile(final_cand) and not final_cand.lower().endswith(SIDECAR_MEDIA_SKIP_EXTS):
                            ai_sub_sources = [os.path.realpath(final_cand)]
                        else:
                            ai_sub_sources = [max(media, key=os.path.getsize)] if media else []
                    for src_media in ai_sub_sources:
                        with STATE_LOCK:
                            if _job_stop_reason(job_id, my_token):
                                ai_sub_result = _job_stop_reason(job_id, my_token)
                                break
                        media_stem = os.path.splitext(src_media)[0]
                        out_srt = f"{media_stem}.{whisper_lang}.srt" if whisper_lang != "auto" else f"{media_stem}.srt"
                        if src_media in ai_done_set or (os.path.isfile(out_srt) and os.path.getsize(out_srt) > 0):
                            if os.path.isfile(out_srt) and os.path.getsize(out_srt) > 0:
                                generated_ai_srt = True
                            continue
                        sub_st, sub_msg = _transcribe_media_to_srt(
                            job=job,
                            job_id=job_id,
                            my_token=my_token,
                            ffmpeg_exe=ffmpeg_exe,
                            src_media_path=src_media,
                            out_srt_path=out_srt,
                            model_name=whisper_model,
                            lang=whisper_lang,
                            backend_info=w_info,
                            env=env,
                        )
                        if sub_st in ("paused", "cancelled", "removed"):
                            ai_sub_result = sub_st
                            break
                        if sub_st == "ok":
                            ai_done_set.add(src_media)
                            with STATE_LOCK:
                                jref = JOBS.get(job_id) or job
                                if jref is not None:
                                    jref["ai_subs_stage_done"] = sorted(ai_done_set)
                            if os.path.isfile(out_srt) and os.path.getsize(out_srt) > 0:
                                generated_ai_srt = True
                        else:
                            log(f"job {job_id} auto_ai_subs error on {os.path.basename(src_media)}: {sub_msg}")

            if can_speed and ai_sub_result not in ("paused", "cancelled", "removed"):
                if not speed_sources:
                    staged = _collect_staged_files(work_dir, exclude_path=cookie_file)
                    media = [path for path in staged if not path.lower().endswith(SIDECAR_MEDIA_SKIP_EXTS)]
                    final_cand = job.get("final_file")
                    if multi_output:
                        speed_sources = sorted(media)
                    elif final_cand and _is_within_dir(final_cand, work_dir) and os.path.isfile(final_cand):
                        speed_sources = [os.path.realpath(final_cand)]
                    else:
                        speed_sources = [max(media, key=os.path.getsize)] if media else []
                speed_result, speed_output = _speed_staged_media(
                    job,
                    job_id,
                    my_token,
                    tools.get("ffmpeg"),
                    work_dir,
                    speed_sources,
                    playback_speed,
                    force_cfr=force_cfr,
                )
                if speed_result == "error":
                    rc, tail = 1, speed_output

            if can_audio_post and rc == 0 and ai_sub_result not in ("paused", "cancelled", "removed") and speed_result not in ("paused", "cancelled", "removed", "error"):
                with STATE_LOCK:
                    ap_not_stopped = not _job_stop_reason(job_id, my_token)
                    final_cand = job.get("final_file")
                    saw_existing = bool(job.get("saw_already_exists") or job.get("status_code") == "already_exists")
                if ap_not_stopped and (work_dir != target_dir or not saw_existing):
                    ap_sources: List[str] = []
                    if can_speed and speed_result == "ok" and speed_sources:
                        for s_raw in speed_sources:
                            sp_out = _speed_output_path(s_raw, playback_speed)
                            if _is_within_dir(sp_out, work_dir) and os.path.isfile(sp_out):
                                ap_sources.append(os.path.realpath(sp_out))
                    elif work_dir != target_dir:
                        staged = _collect_staged_files(work_dir, exclude_path=cookie_file)
                        media = [path for path in staged if not path.lower().endswith(SIDECAR_MEDIA_SKIP_EXTS)]
                        if multi_output:
                            ap_sources = sorted(media)
                        elif final_cand and _is_within_dir(final_cand, work_dir) and os.path.isfile(final_cand) and not final_cand.lower().endswith(SIDECAR_MEDIA_SKIP_EXTS):
                            ap_sources = [os.path.realpath(final_cand)]
                        elif media:
                            ap_sources = [max(media, key=os.path.getsize)]
                    if ap_sources:
                        ap_result, ap_error = _apply_audio_postprocess_batch(
                            job,
                            job_id,
                            my_token,
                            tools.get("ffmpeg"),
                            work_dir,
                            ap_sources,
                            loudnorm_lufs=loudnorm_lufs,
                            trim_silence=trim_silence,
                            env=env,
                        )
                        if ap_result == "error":
                            rc, tail = 1, ap_error

            if (
                not can_speed
                and (sys.platform in ("darwin", "win32") or force_cfr or job_is_live)
                and rc == 0
                and concat_result not in ("paused", "cancelled", "removed", "error")
                and ai_sub_result not in ("paused", "cancelled", "removed")
                and ap_result not in ("paused", "cancelled", "removed", "error")
                and not is_audio
                and preset != "clip_gif"
            ):
                with STATE_LOCK:
                    can_compat = not _job_stop_reason(job_id, my_token)
                    final_cand = job.get("final_file")
                    saw_existing = bool(job.get("saw_already_exists") or job.get("status_code") == "already_exists")
                if can_compat:
                    compat_sources: List[str] = []
                    if work_dir != target_dir:
                        staged = _collect_staged_files(work_dir, exclude_path=cookie_file)
                        media = [path for path in staged if not path.lower().endswith(SIDECAR_MEDIA_SKIP_EXTS)]
                        if multi_output:
                            compat_sources = sorted(media)
                        elif final_cand and _is_within_dir(final_cand, work_dir) and os.path.isfile(final_cand) and not final_cand.lower().endswith(SIDECAR_MEDIA_SKIP_EXTS):
                            compat_sources = [os.path.realpath(final_cand)]
                        elif media:
                            compat_sources = [max(media, key=os.path.getsize)]
                    elif (
                        not saw_existing
                        and isinstance(final_cand, str)
                        and final_cand
                        and _is_within_dir(final_cand, target_dir)
                        and os.path.isfile(final_cand)
                        and os.path.normcase(os.path.realpath(final_cand)) not in preexisting_target_files
                    ):
                        compat_sources = [os.path.realpath(final_cand)]
                    compat_sources = [
                        p for p in compat_sources if os.path.splitext(p)[1].lower() in QUICKTIME_COMPAT_MP4_EXTS
                    ]
                    if compat_sources and tools.get("ffmpeg"):
                        compat_result, compat_error = _ensure_quicktime_mp4_compat_batch(
                            job,
                            job_id,
                            my_token,
                            tools.get("ffmpeg"),
                            work_dir,
                            compat_sources,
                            env=env,
                            force_cfr=force_cfr,
                        )
                        if compat_result == "error":
                            rc, tail = 1, compat_error

        staged_moved_path: Optional[str] = None
        staged_meta_out: Dict[str, Any] = {}
        finalize_error: Optional[str] = None
        with STATE_LOCK:
            job = JOBS.get(job_id)
            pre_stop = (
                _job_stop_reason(job_id, my_token)
                or (concat_result if concat_result in ("paused", "cancelled", "removed", "error") else None)
                or (gif_result if gif_result in ("paused", "cancelled", "removed", "error") else None)
                or (ai_sub_result if ai_sub_result in ("paused", "cancelled", "removed") else None)
                or (speed_result if speed_result in ("paused", "cancelled", "removed", "error") else None)
                or (ap_result if ap_result in ("paused", "cancelled", "removed", "error") else None)
                or (compat_result if compat_result in ("paused", "cancelled", "removed", "error") else None)
            )
            can_finalize = (
                bool(job)
                and not pre_stop
                and rc == 0
                and work_dir != target_dir
            )
            if job:
                if gif_result == "ok":
                    fin_cand_snap = gif_output
                elif speed_result == "ok":
                    fin_cand_snap = speed_output
                else:
                    fin_cand_snap = job.get("final_file")
                trim_shift_val = float(job.get("audio_trim_shift_sec") or 0.0)
                raw_trim_shifts = job.get("audio_trim_shifts")
                trim_shifts_snap = dict(raw_trim_shifts) if isinstance(raw_trim_shifts, dict) else None
            else:
                fin_cand_snap = None
                trim_shift_val = 0.0
                trim_shifts_snap = None
        if can_finalize:
            try:
                staged_moved_path = _finalize_staged_outputs(
                    work_dir=work_dir,
                    target_dir=target_dir,
                    policy=policy,
                    split_chapters=multi_output,
                    final_cand=fin_cand_snap,
                    cookie_file=cookie_file,
                    save_subs_file=bool(save_subs_file or generated_ai_srt),
                    playback_speed=playback_speed,
                    embed_subs=embed_subs,
                    ffmpeg_exe=tools.get("ffmpeg"),
                    out_meta=staged_meta_out,
                    trim_shift_sec=trim_shift_val,
                    trim_shifts_by_stem=trim_shifts_snap,
                    job_id=job_id,
                    token=my_token,
                    env=env,
                )
            except Exception as fin_exc:
                finalize_error = _redact_text_urls(str(fin_exc)) or "Không thể xử lý tệp đầu ra."

        emit_snap: Optional[Dict[str, Any]] = None
        cleanup_job_snap: Optional[Dict[str, Any]] = None
        with STATE_LOCK:
            job = JOBS.get(job_id)
            stop_reason = (
                _job_stop_reason(job_id, my_token)
                or staged_meta_out.get("stop_reason")
                or (concat_result if concat_result in ("paused", "cancelled", "removed") else None)
                or (gif_result if gif_result in ("paused", "cancelled", "removed") else None)
                or (ai_sub_result if ai_sub_result in ("paused", "cancelled", "removed") else None)
                or (speed_result if speed_result in ("paused", "cancelled", "removed") else None)
                or (ap_result if ap_result in ("paused", "cancelled", "removed") else None)
                or (compat_result if compat_result in ("paused", "cancelled", "removed") else None)
            )
            removed = (not job) or (stop_reason == "removed")
            paused = stop_reason == "paused"
            cancelled = stop_reason == "cancelled"
            if removed:
                was_removed = True
                cleanup_job_snap = dict(job) if job else None
            elif paused:
                pct_val = f"{float(job.get('progress') or 0):.1f}"
                job["status"] = "paused"
                job["stage"] = "paused"
                job["speed"] = ""
                job["eta"] = ""
                _set_job_status(job, f"Đã tạm dừng ({pct_val}%)", "paused", pct=pct_val)
                final_status = "paused"
            elif cancelled:
                job["status"] = "cancelled"
                job["stage"] = "cancelled"
                job["progress"] = 0.0
                job["speed"] = ""
                job["eta"] = ""
                job["final_file"] = None
                for _k in ("speed_stage_sources", "gif_stage_source", "staged_clip_files", "merged_clip_stage_source", "ai_subs_stage_done", "audio_trim_shift_sec", "audio_trim_shifts"):
                    job.pop(_k, None)
                _set_job_status(job, "Đã hủy tải.", "cancelled")
                cleanup_job_snap = dict(job)
                job["temp_files"] = []
                job["stage_dir"] = None
                final_status = "cancelled"
            elif finalize_error:
                job["status"] = "failed"
                job["stage"] = "error"
                job["speed"] = ""
                job["eta"] = ""
                job["final_file"] = None
                job["error"] = finalize_error
                _set_job_status(job, f"Lỗi: {finalize_error[:120]}", "failed", err=finalize_error[:120])
                job["finished_at"] = time.time()
                final_status = "failed"
            elif rc == 0:
                move_ok = True
                if gif_result == "ok":
                    job["final_file"] = gif_output
                elif speed_result == "ok":
                    job["final_file"] = speed_output
                if work_dir != target_dir:
                    if staged_moved_path:
                        job["final_file"] = staged_moved_path
                        job["filename"] = os.path.basename(staged_moved_path)
                        job["stage_dir"] = None
                        created_output = bool(staged_meta_out.get("created_output", True))
                    else:
                        move_ok = False
                        created_output = False
                else:
                    final_fp = job.get("final_file")
                    norm_final = os.path.normcase(os.path.realpath(final_fp)) if isinstance(final_fp, str) and final_fp else ""
                    existed_before = bool(norm_final and norm_final in preexisting_target_files)
                    created_output = not bool(
                        job.get("saw_already_exists")
                        or job.get("status_code") == "already_exists"
                        or (policy == "skip" and existed_before)
                    )
                if move_ok:
                    job["created_output"] = created_output
                    job.pop("speed_stage_sources", None)
                    job.pop("gif_stage_source", None)
                    job.pop("staged_clip_files", None)
                    job.pop("merged_clip_stage_source", None)
                    job.pop("ai_subs_stage_done", None)
                    job.pop("audio_trim_shift_sec", None)
                    job.pop("audio_trim_shifts", None)
                    job["status"] = "completed"
                    job["stage"] = "done"
                    job["progress"] = 100.0
                    job["speed"] = ""
                    job["eta"] = ""
                    _set_job_status(job, "Tải hoàn tất!", "done")
                    if job.get("final_file") and os.path.isfile(job["final_file"]):
                        job["file_size"] = os.path.getsize(job["final_file"])
                    _redact_job_stored_urls(job, url)
                    job["finished_at"] = time.time()
                    final_status = "completed"
                else:
                    job["status"] = "failed"
                    job["stage"] = "error"
                    job["speed"] = ""
                    job["eta"] = ""
                    job["final_file"] = None
                    job["error"] = "Không tìm thấy tệp đầu ra sau khi tải."
                    _set_job_status(job, "Lỗi: Không tìm thấy tệp đầu ra sau khi tải.", "failed_no_output")
                    job["finished_at"] = time.time()
                    final_status = "failed"
            else:
                job["status"] = "failed"
                job["stage"] = "error"
                job["speed"] = ""
                job["eta"] = ""
                job["final_file"] = None
                err_line = next((l for l in reversed(tail.splitlines()) if "ERROR:" in l), "") or (
                    tail.splitlines()[-1] if tail else f"yt-dlp exited with code {rc}"
                )
                safe_err = _redact_text_urls(err_line)
                job["error"] = safe_err
                _set_job_status(job, f"Lỗi: {safe_err[:120]}", "failed", err=safe_err[:120])
                job["finished_at"] = time.time()
                final_status = "failed"
            if not was_removed and job:
                _bump_rev(job)
                emit_snap = dict(job)

        if cleanup_job_snap is not None:
            _cleanup_partial_files(cleanup_job_snap)
        if was_removed:
            return
        if final_status == "failed" and work_dir and work_dir != target_dir and os.path.isdir(work_dir):
            try:
                if not os.listdir(work_dir):
                    os.rmdir(work_dir)
                    with STATE_LOCK:
                        jref = JOBS.get(job_id)
                        if jref and jref.get("stage_dir") == work_dir:
                            jref["stage_dir"] = None
            except OSError:
                pass
        save_jobs()
        if emit_snap is not None:
            _emit_job(emit_snap)
    except Exception as exc:
        log(f"job {job_id} exception: {exc}")
        err_snap: Optional[Dict[str, Any]] = None
        with STATE_LOCK:
            job = JOBS.get(job_id)
            if job and job_id not in REMOVED_JOBS:
                job["status"] = "failed"
                job["stage"] = "error"
                job["speed"] = ""
                job["eta"] = ""
                job["final_file"] = None
                job["error"] = _redact_text_urls(str(exc))
                safe_exc = job["error"][:120]
                _set_job_status(job, f"Lỗi: {safe_exc}", "failed", err=safe_exc)
                job["finished_at"] = time.time()
                _bump_rev(job)
                final_status = "failed"
                err_snap = dict(job)
        save_jobs()
        if err_snap is not None:
            _emit_job(err_snap)
    finally:
        _remove_ephemeral_cookie_file(cookie_file)
        if final_status == "failed" and work_dir and work_dir != target_dir and os.path.isdir(work_dir):
            try:
                if not os.listdir(work_dir):
                    os.rmdir(work_dir)
                    with STATE_LOCK:
                        jref = JOBS.get(job_id)
                        if jref and jref.get("stage_dir") == work_dir:
                            jref["stage_dir"] = None
            except OSError:
                pass
        _release_live_job_lock(job_id)
        with STATE_LOCK:
            owns_slot = WORKER_TOKENS.get(job_id) in (None, my_token)
            if owns_slot:
                if was_removed or final_status in ("completed", "cancelled") or job_id not in JOBS:
                    EPHEMERAL_COOKIES.pop(job_id, None)
                CANCELLED_JOBS.discard(job_id)
                PAUSED_JOBS.discard(job_id)
                REMOVED_JOBS.discard(job_id)
                LIVE_STOPPING_JOBS.discard(job_id)
                LIVE_SIGNALED_PROCS.pop(job_id, None)
                ACTIVE_PROCS.pop(job_id, None)
                RUNNING_JOB_IDS.discard(job_id)
                WORKER_TOKENS.pop(job_id, None)
        if batch_group_id:
            _check_merge_group(batch_group_id)
        _schedule_queue()


def _parse_download_spec(params: Dict[str, Any]) -> Dict[str, Any]:
    """Validate and resolve download URL, preset, sections, speed, and canonical dedup key."""
    url = validate_url(params.get("url"))
    playback_speed = _normalize_playback_speed(params.get("playback_speed"))
    preset = params.get("preset") or SETTINGS.get("default_preset") or "best_mp4"
    format_id = params.get("format_id")
    merge_audio = bool(params.get("merge_audio", True))
    is_audio = preset in AUDIO_PRESETS or (format_id is not None and not merge_audio)
    split_chapters = bool(params.get("split_chapters", False)) and preset != "clip_gif"
    sections = _validate_sections_list(
        params.get("sections"),
        params.get("section_start"),
        params.get("section_end"),
    )
    if split_chapters:
        sections = []
    dedup_key = _compute_job_dedup_key(url, preset, format_id, sections, split_chapters, playback_speed)
    return {
        "url": url,
        "playback_speed": playback_speed,
        "preset": preset,
        "format_id": format_id,
        "merge_audio": merge_audio,
        "is_audio": is_audio,
        "split_chapters": split_chapters,
        "sections": sections,
        "dedup_key": dedup_key,
    }


def _job_dedup_key(job: Dict[str, Any]) -> str:
    existing_key = job.get("dedup_key")
    if isinstance(existing_key, str) and existing_key:
        return existing_key
    ex_params = job.get("params") or {}
    ex_url = ex_params.get("url") or job.get("url") or ""
    if not ex_url:
        return ""
    ex_preset = ex_params.get("preset") or job.get("preset") or "best_mp4"
    ex_fmt = ex_params.get("format_id") if "format_id" in ex_params else job.get("format_id")
    ex_split = bool(ex_params.get("split_chapters", False)) and ex_preset != "clip_gif"
    if ex_split:
        ex_secs: List[str] = []
    else:
        raw_secs = ex_params.get("sections")
        if not raw_secs and isinstance(ex_params.get("section"), str) and ex_params["section"].strip():
            raw_secs = [ex_params["section"]]
        try:
            ex_secs = _validate_sections_list(
                raw_secs,
                ex_params.get("section_start"),
                ex_params.get("section_end"),
            )
        except ValueError:
            ex_secs = [str(s).strip() for s in raw_secs if isinstance(s, str) and s.strip()] if isinstance(raw_secs, list) else []
    ex_spd = ex_params.get("playback_speed")
    return _compute_job_dedup_key(ex_url, ex_preset, ex_fmt, ex_secs, ex_split, ex_spd)


def _find_duplicate_job_locked(dedup_key: str) -> Optional[Tuple[str, Dict[str, Any]]]:
    """Return ('active'|'completed', existing_job) for matching dedup_key under STATE_LOCK, or None."""
    if not dedup_key:
        return None
    ordered = sorted(JOBS.values(), key=lambda j: j.get("created_at", 0), reverse=True)
    completed_match: Optional[Dict[str, Any]] = None
    for existing in ordered:
        if (existing.get("params") or {}).get("is_merge_job") or existing.get("preset") in ("playlist_merge", "ai_subtitles"):
            continue
        if _job_dedup_key(existing) != dedup_key:
            continue
        st = existing.get("status")
        if st in ("running", "queued", "paused"):
            return "active", existing
        if completed_match is None and st == "completed":
            fin = existing.get("final_file")
            if isinstance(fin, str) and fin and os.path.isfile(fin) and os.path.getsize(fin) > 0:
                completed_match = existing
    if completed_match is not None:
        return "completed", completed_match
    return None


def _create_queued_job(params: Dict[str, Any], _parsed_spec: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    spec = _parsed_spec if _parsed_spec is not None else _parse_download_spec(params)
    url = spec["url"]
    playback_speed = spec["playback_speed"]
    job_id = uuid.uuid4().hex[:10]
    preset = spec["preset"]
    format_id = spec["format_id"]
    merge_audio = spec["merge_audio"]
    is_audio = spec["is_audio"]
    split_chapters = spec["split_chapters"]
    sections = spec["sections"]
    dedup_key = spec["dedup_key"]
    section = sections[0] if len(sections) == 1 else None
    merge_clips = _to_bool(params.get("merge_clips", True), True)
    explicit_dir = params.get("download_dir")
    safe_referer = _optional_valid_url(params.get("referer"))
    safe_page_url = _optional_valid_url(params.get("page_url")) or safe_referer
    download_dir = _resolve_target_dir(is_audio=is_audio, explicit_dir=explicit_dir, source_url=safe_page_url or url)
    policy = params.get("conflict_policy")
    if policy not in VALID_CONFLICT_POLICIES:
        policy = SETTINGS.get("conflict_policy") or "rename"
    sb_mode = params.get("sponsorblock_mode")
    if sb_mode not in VALID_SPONSORBLOCK:
        sb_mode = SETTINGS.get("sponsorblock_mode") or "off"
    tpl_key = params.get("filename_template")
    if tpl_key not in VALID_TEMPLATES:
        tpl_key = SETTINGS.get("filename_template") or "title_id"
    rate_limit = params.get("rate_limit")
    fallback_url = _optional_valid_url(params.get("fallback_url"))
    fallback_referer = _optional_valid_url(params.get("fallback_referer"))
    fallback_is_audio = bool(params.get("fallback_is_audio", False))
    use_title_filename = bool(params.get("use_title_filename", False))
    disambiguate_title = bool(params.get("disambiguate_title", False))
    loudnorm_lufs = _to_bool(params.get("loudnorm_lufs", SETTINGS.get("loudnorm_lufs", False)), False)
    trim_silence = _to_bool(params.get("trim_silence", SETTINGS.get("trim_silence", False)), False)
    auto_ai_subs = _to_bool(params.get("auto_ai_subs", SETTINGS.get("auto_ai_subs", False)), False)
    raw_w_model = str(params.get("whisper_model") or SETTINGS.get("whisper_model") or "small").strip()
    whisper_model = raw_w_model if raw_w_model in VALID_WHISPER_MODELS else "small"
    whisper_lang = _sanitize_whisper_lang(params.get("whisper_lang", SETTINGS.get("whisper_lang", "auto")), strict=False)
    live_from_start = _to_bool(params.get("live_from_start", False), False)

    raw_title = (params.get("title") or "").strip()
    custom_title = raw_title[:180] if (use_title_filename and raw_title and not raw_title.startswith(("http://", "https://"))) else None
    if not raw_title or raw_title == url:
        title = _redact_url(url)[:200]
    else:
        title = raw_title[:240]
    if len(sections) > 1:
        title = f"{title} ({len(sections)} clips)"
    elif len(sections) == 1:
        title = f"{title} ({sections[0].lstrip('*')})"
    elif split_chapters:
        title = f"{title} [Chapters]"
    if playback_speed is not None:
        title = f"{title} [{_format_speed_label(playback_speed)}x]"

    stored_params = {
        "url": url,
        "page_url": safe_page_url,
        "preset": preset,
        "format_id": format_id,
        "merge_audio": merge_audio,
        "download_dir": explicit_dir or None,
        "target_dir": download_dir,
        "use_aria2c": params.get("use_aria2c", SETTINGS.get("use_aria2c", True)),
        "embed_subs": params.get("embed_subs", SETTINGS.get("embed_subs", False)),
        "save_subs_file": bool(params.get("save_subs_file", SETTINGS.get("save_subs_file", False))),
        "embed_thumbnail": params.get("embed_thumbnail", SETTINGS.get("embed_thumbnail", True)),
        "force_cfr": _to_bool(params.get("force_cfr", SETTINGS.get("force_cfr", False))),
        "loudnorm_lufs": loudnorm_lufs,
        "trim_silence": trim_silence,
        "auto_ai_subs": auto_ai_subs,
        "whisper_model": whisper_model,
        "whisper_lang": whisper_lang,
        "live_from_start": live_from_start,
        "sponsorblock_mode": sb_mode,
        "conflict_policy": policy,
        "rate_limit": rate_limit,
        "aria2c_connections": _clamp_int(params.get("aria2c_connections", SETTINGS.get("aria2c_connections")), 1, 16, 16),
        "filename_template": tpl_key,
        "filename_prefix": _sanitize_filename_prefix(params.get("filename_prefix") or ""),
        "section": section,
        "sections": sections,
        "merge_clips": merge_clips,
        "split_chapters": split_chapters,
        "referer": safe_referer,
        "fallback_url": fallback_url,
        "fallback_referer": fallback_referer,
        "fallback_is_audio": fallback_is_audio,
        "custom_title": custom_title,
        "disambiguate_title": disambiguate_title,
        "batch_group_id": params.get("batch_group_id"),
        "batch_index": params.get("batch_index"),
    }
    if playback_speed is not None:
        stored_params["playback_speed"] = playback_speed
    _ensure_host_instance_lock()
    job = {
        "id": job_id,
        "rev": 1,
        "host_pid": os.getpid(),
        "url": url,
        "url_fp": _url_fingerprint(url),
        "page_fp": _url_fingerprint(safe_page_url) if safe_page_url else "",
        "fb_fp": _url_fingerprint(fallback_url) if fallback_url else "",
        "dedup_key": dedup_key,
        "is_live": False,
        "title": title,
        "preset": preset,
        "format_id": format_id,
        "params": stored_params,
        "temp_files": [],
        "stage_dir": None,
        "section_duration": _compute_sections_duration(sections),
        "status": "queued",
        "stage": "queued",
        "progress": 0.0,
        "speed": "",
        "eta": "",
        "total_size": "",
        "status_text": "Đang chờ trong hàng đợi...",
        "status_code": "queued",
        "status_args": {},
        "download_dir": download_dir,
        "final_file": None,
        "filename": None,
        "error": None,
        "created_at": time.time(),
    }
    cookies_txt = params.get("cookies_txt")
    with STATE_LOCK:
        if isinstance(cookies_txt, str) and cookies_txt.strip():
            EPHEMERAL_COOKIES[job_id] = cookies_txt
        JOBS[job_id] = job
        JOB_QUEUE.append(job_id)
    return job


def handle_start_download(params: Dict[str, Any]) -> Dict[str, Any]:
    spec = _parse_download_spec(params)
    force_dup = _to_bool(params.get("force_duplicate"), False)
    with STATE_LOCK:
        dup_guard = _to_bool(SETTINGS.get("duplicate_guard", True), True)
        if dup_guard and not force_dup:
            dup_hit = _find_duplicate_job_locked(spec["dedup_key"])
            if dup_hit is not None:
                reason, existing = dup_hit
                return {
                    "duplicate": True,
                    "duplicate_reason": reason,
                    "existing_job": _job_public_view(existing),
                }
    job = _create_queued_job(params, _parsed_spec=spec)
    jid = job["id"]
    with STATE_LOCK:
        snap = _job_public_view(JOBS[jid])
    try:
        save_jobs(raise_on_error=True)
    except Exception:
        with STATE_LOCK:
            JOBS.pop(jid, None)
            if jid in JOB_QUEUE:
                JOB_QUEUE.remove(jid)
            EPHEMERAL_COOKIES.pop(jid, None)
        raise
    _emit_job(snap)
    _schedule_queue()
    return {"job": snap}


def _read_ffprobe(ffprobe_path: Optional[str], file_path: str, env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    if not ffprobe_path or not os.path.isfile(file_path):
        return {}
    try:
        res = subprocess.run(
            [ffprobe_path, "-v", "error", "-show_streams", "-show_format", "-of", "json", file_path],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            env=env,
            creationflags=CREATE_NO_WINDOW,
        )
        return json.loads(res.stdout or "{}") if res.returncode == 0 else {}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def _probe_concat_streams(ffprobe_path: Optional[str], file_path: str) -> Dict[str, Any]:
    """Return compact audio/video stream signatures for concat decisions."""
    try:
        streams = _read_ffprobe(ffprobe_path, file_path).get("streams") or []
        v_info = None
        v_qt_ok = False
        a_info = None
        for st in streams:
            stype = st.get("codec_type")
            # Skip attached cover-art picture streams when inspecting real video/audio
            if stype == "video" and not (st.get("disposition") or {}).get("attached_pic") and v_info is None:
                vcodec = st.get("codec_name") or ""
                v_info = (
                    vcodec,
                    int(st.get("width") or 0),
                    int(st.get("height") or 0),
                )
                v_qt_ok = _is_quicktime_compat_video_stream(
                    vcodec,
                    st.get("codec_tag_string") or "",
                    st.get("pix_fmt") or "",
                )
            elif stype == "audio" and a_info is None:
                a_info = (
                    st.get("codec_name") or "",
                    str(st.get("sample_rate") or ""),
                    int(st.get("channels") or 0),
                )
        return {"video": v_info, "audio": a_info, "video_qt_ok": v_qt_ok}
    except Exception:
        return {"video": None, "audio": None, "video_qt_ok": False}


def _find_ffprobe_for_ffmpeg(ffmpeg_exe: str) -> Optional[str]:
    probe_name = "ffprobe.exe" if sys.platform == "win32" else "ffprobe"
    sibling = os.path.join(os.path.dirname(os.path.abspath(ffmpeg_exe)), probe_name)
    if os.path.isfile(sibling):
        return sibling
    return _find_exe([probe_name])


def _probe_media_streams(file_path: str, ffmpeg_exe: str) -> Dict[str, Any]:
    ffprobe_exe = _find_ffprobe_for_ffmpeg(ffmpeg_exe)
    data = _read_ffprobe(ffprobe_exe, file_path)
    streams = data.get("streams") or []
    videos = [st for st in streams if st.get("codec_type") == "video"]
    attached = [(st.get("disposition") or {}).get("attached_pic", 0) for st in videos]
    real_videos = [st for st, pic in zip(videos, attached) if not pic]
    v0 = real_videos[0] if real_videos else {}
    r_fps = _parse_ffprobe_fps(v0.get("r_frame_rate"), max_fps=1_000_000.0) if v0 else None
    avg_fps = _parse_ffprobe_fps(v0.get("avg_frame_rate")) if v0 else None
    duration = None
    try:
        seconds = float((data.get("format") or {}).get("duration"))
        if math.isfinite(seconds) and seconds > 0:
            duration = seconds
    except (TypeError, ValueError):
        pass
    audios = [st for st in streams if st.get("codec_type") == "audio"]
    audio_sample_rate = None
    if audios:
        try:
            sr_val = int(audios[0].get("sample_rate") or 0)
            if sr_val > 0:
                audio_sample_rate = sr_val
        except (TypeError, ValueError):
            pass
    return {
        "duration": duration,
        "streams_probed": bool(streams),
        "has_audio": bool(audios),
        "audio_sample_rate": audio_sample_rate,
        "has_video": any(not pic for pic in attached),
        "has_attached_pic": any(attached),
        "attached_pic_indices": [
            st.get("index") for st, pic in zip(videos, attached) if pic and isinstance(st.get("index"), int)
        ],
        "has_subtitles": any(st.get("codec_type") == "subtitle" for st in streams),
        "avg_fps": avg_fps,
        "r_fps": r_fps,
    }


def _speed_output_path(src_path: str, speed: float) -> str:
    stem, ext = os.path.splitext(src_path)
    ext = ext.lower()
    if ext not in AUDIO_SPEED_CODECS and ext not in (".mp4", ".mkv", ".mov"):
        ext = ".mp4"
    return f"{stem} [{_format_speed_label(speed)}x]{ext}"


def _job_stop_reason(job_id: str, token: str) -> Optional[str]:
    """Check worker ownership and stop flags with STATE_LOCK held."""
    if job_id in REMOVED_JOBS or WORKER_TOKENS.get(job_id) not in (None, token):
        return "removed"
    if job_id in CANCELLED_JOBS:
        return "cancelled"
    if job_id in PAUSED_JOBS:
        return "paused"
    return None


def _register_proc(job_id: str, token: str, proc: subprocess.Popen) -> Optional[str]:
    with STATE_LOCK:
        stopped = _job_stop_reason(job_id, token)
        if not stopped:
            ACTIVE_PROCS[job_id] = proc
        return stopped


def _run_ffmpeg_progress_to_temp(
    job_id: str,
    my_token: str,
    ffmpeg_cmd: List[str],
    muxer: str,
    dest_dir: str,
    temp_prefix: str,
    on_progress,
    env: Optional[Dict[str, str]] = None,
    action_label: str = "FFmpeg conversion",
    fail_label: str = "ffmpeg conversion failed",
) -> Tuple[str, str]:
    """Run an ffmpeg command with `-progress pipe:1` into a temp file inside dest_dir."""
    proc = None
    temp_out = None
    try:
        with STATE_LOCK:
            stopped = _job_stop_reason(job_id, my_token)
        if stopped:
            return stopped, f"{action_label} {stopped}."
        stopped = on_progress(0.0, "", None)
        if stopped:
            return stopped, f"{action_label} {stopped}."
        fd, temp_out = tempfile.mkstemp(prefix=temp_prefix, suffix=".temp", dir=dest_dir or ".")
        os.close(fd)
        proc = subprocess.Popen(
            [*ffmpeg_cmd, "-f", muxer, temp_out],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
            env=env,
            **_popen_kwargs(),
        )
        stopped = _register_proc(job_id, my_token, proc)
        last_emit = time.monotonic()
        progress: Dict[str, str] = {}
        error_line = ""
        if not stopped:
            for line in _iter_process_lines(proc):
                with STATE_LOCK:
                    stopped = _job_stop_reason(job_id, my_token)
                if stopped:
                    break
                key, sep, value = line.partition("=")
                if not sep:
                    error_line = line.strip() or error_line
                elif key in ("out_time", "total_size", "speed"):
                    progress[key] = value.strip()
                elif key == "progress":
                    now = time.monotonic()
                    if value == "end" or now - last_emit >= 0.25:
                        elapsed = _parse_time_seconds(progress.get("out_time", "")) or 0.0
                        size = progress.get("total_size", "")
                        rate = progress.get("speed", "")
                        stopped = on_progress(
                            elapsed,
                            rate if rate != "N/A" else "",
                            _format_size(int(size)) if size.isdigit() else None,
                        )
                        last_emit = now
                        if stopped:
                            break
        if stopped:
            _kill_proc_tree(proc)
        rc = proc.wait()
        with STATE_LOCK:
            stopped = _job_stop_reason(job_id, my_token) or stopped
        if stopped:
            return stopped, f"{action_label} {stopped}."
        if rc != 0 or not os.path.isfile(temp_out) or not os.path.getsize(temp_out):
            return "error", error_line or f"{fail_label} (code {rc})."
        _apply_default_output_mode(temp_out)
        result_path = temp_out
        temp_out = None
        return "ok", result_path
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        with STATE_LOCK:
            stopped = _job_stop_reason(job_id, my_token)
        return (stopped, f"{action_label} {stopped}.") if stopped else ("error", str(exc))
    finally:
        if proc is not None:
            if proc.poll() is None:
                _kill_proc_tree(proc)
                proc.wait()
            if proc.stdout:
                proc.stdout.close()
            with STATE_LOCK:
                if ACTIVE_PROCS.get(job_id) is proc:
                    ACTIVE_PROCS.pop(job_id, None)
        if temp_out is not None:
            try:
                os.remove(temp_out)
            except FileNotFoundError:
                pass
            except OSError:
                pass


QUICKTIME_COMPAT_MP4_EXTS = (".mp4", ".m4v", ".mov")
QUICKTIME_COMPAT_H264_PIX_FMTS = {"", "yuv420p", "yuvj420p", "nv12"}
QUICKTIME_COMPAT_HEVC_PIX_FMTS = {"", "yuv420p", "yuvj420p", "yuv420p10le", "p010le"}
QUICKTIME_COMPAT_AUDIO_CODECS = {"aac", "alac"}


def _is_quicktime_compat_video_stream(vcodec: str, vtag: str, pix_fmt: str) -> bool:
    """Return True if the video stream codec/tag/pixel-format plays natively in QuickTime & After Effects."""
    vc = (vcodec or "").lower()
    vt = (vtag or "").lower()
    pf = (pix_fmt or "").lower()
    return (
        (vc == "h264" and pf in QUICKTIME_COMPAT_H264_PIX_FMTS)
        or (vc == "hevc" and vt == "hvc1" and pf in QUICKTIME_COMPAT_HEVC_PIX_FMTS)
    )


_STANDARD_CFR_TARGETS: Tuple[Tuple[float, str], ...] = (
    (24000.0 / 1001.0, "24000/1001"),
    (24.0, "24"),
    (25.0, "25"),
    (30000.0 / 1001.0, "30000/1001"),
    (30.0, "30"),
    (50.0, "50"),
    (60000.0 / 1001.0, "60000/1001"),
    (60.0, "60"),
)


def _parse_ffprobe_fps(raw: Any, max_fps: float = 240.0) -> Optional[float]:
    """Parse ffprobe rational ('30000/1001') or numeric ('30') FPS safely, rejecting 0/0, <=0, or >max_fps."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        if "/" in text:
            num_s, den_s = text.split("/", 1)
            try:
                num = float(num_s.strip())
                den = float(den_s.strip())
            except ValueError:
                return None
            if not math.isfinite(num) or not math.isfinite(den) or den <= 0.0:
                return None
            val = num / den
        else:
            try:
                val = float(text)
            except ValueError:
                return None
    else:
        return None
    if not math.isfinite(val) or val <= 0.0 or val > max_fps:
        return None
    return val


def _snap_cfr_fps(avg_fps: Optional[float], r_fps: Optional[float]) -> Optional[str]:
    """Pick clean NLE-friendly CFR target string from probed average/real FPS."""
    if avg_fps is not None and math.isfinite(avg_fps) and avg_fps > 0.0:
        fps = float(avg_fps)
    elif r_fps is not None and math.isfinite(r_fps) and 0.0 < r_fps <= 240.0:
        fps = float(r_fps)
    else:
        return None
    best_val, best_label = min(
        _STANDARD_CFR_TARGETS,
        key=lambda item: abs(fps - item[0]) / item[0],
    )
    if abs(fps - best_val) / best_val <= 0.02:
        return best_label
    clamped = min(60.0, max(15.0, fps))
    return f"{clamped:.3f}".rstrip("0").rstrip(".")


def _inspect_quicktime_mp4_compat(
    ffprobe_exe: Optional[str],
    file_path: str,
    force_cfr: bool = False,
) -> Dict[str, Any]:
    """Inspect whether an MP4/MOV file uses QuickTime/After Effects-compatible codecs (and CFR when force_cfr=True)."""
    data = _read_ffprobe(ffprobe_exe, file_path)
    streams = data.get("streams") or []
    fmt_name = str((data.get("format") or {}).get("format_name") or "").lower()
    videos = [st for st in streams if st.get("codec_type") == "video" and not (st.get("disposition") or {}).get("attached_pic")]
    attached_pic_indices = [
        st.get("index")
        for st in streams
        if st.get("codec_type") == "video" and (st.get("disposition") or {}).get("attached_pic") and isinstance(st.get("index"), int)
    ]
    audios = [st for st in streams if st.get("codec_type") == "audio"]
    subtitles = [st for st in streams if st.get("codec_type") == "subtitle"]
    duration = None
    try:
        seconds = float((data.get("format") or {}).get("duration"))
        if math.isfinite(seconds) and seconds > 0:
            duration = seconds
    except (TypeError, ValueError):
        pass

    ext = os.path.splitext(file_path)[1].lower()
    is_mpegts_container = (ext in QUICKTIME_COMPAT_MP4_EXTS) and ("mpegts" in fmt_name.split(","))
    if not videos:
        acodec = (audios[0].get("codec_name") or "").lower() if audios else ""
        audio_only_mp4 = bool(audios) and ext in QUICKTIME_COMPAT_MP4_EXTS
        return {
            "needs_transcode": audio_only_mp4,
            "needs_remux_mp4": is_mpegts_container,
            "is_mpegts_container": is_mpegts_container,
            "audio_only_container_fix": audio_only_mp4,
            "is_raw_mp3": audio_only_mp4 and ("mp3" in fmt_name.split(",") and not attached_pic_indices),
            "needs_video": False,
            "needs_audio": audio_only_mp4 and (acodec not in QUICKTIME_COMPAT_AUDIO_CODECS),
            "is_vfr": False,
            "target_cfr": None,
            "duration": duration,
            "has_audio": bool(audios),
            "attached_pic_indices": attached_pic_indices,
            "has_subtitles": bool(subtitles),
            "width": 0,
            "height": 0,
            "pix_fmt": "",
            "vcodec": "",
            "acodec": acodec,
        }

    v0 = videos[0]
    vcodec = (v0.get("codec_name") or "").lower()
    vtag = (v0.get("codec_tag_string") or "").lower()
    pix_fmt = (v0.get("pix_fmt") or "").lower()
    try:
        width = int(v0.get("width") or 0)
        height = int(v0.get("height") or 0)
    except (TypeError, ValueError):
        width, height = 0, 0

    r_fps = _parse_ffprobe_fps(v0.get("r_frame_rate"), max_fps=1_000_000.0)
    avg_fps = _parse_ffprobe_fps(v0.get("avg_frame_rate"))
    is_vfr = bool(r_fps and avg_fps and (r_fps > 240.0 or abs(r_fps - avg_fps) / max(avg_fps, 1.0) > 0.03))
    target_cfr = _snap_cfr_fps(avg_fps, r_fps)

    video_ok = _is_quicktime_compat_video_stream(vcodec, vtag, pix_fmt)
    acodec = (audios[0].get("codec_name") or "").lower() if audios else ""
    audio_ok = (not audios) or all((st.get("codec_name") or "").lower() in QUICKTIME_COMPAT_AUDIO_CODECS for st in audios)
    needs_video = not video_ok
    needs_audio = not audio_ok
    if force_cfr and is_vfr:
        needs_video = True
    return {
        "needs_transcode": needs_video or needs_audio or is_mpegts_container,
        "needs_remux_mp4": is_mpegts_container,
        "is_mpegts_container": is_mpegts_container,
        "needs_video": needs_video,
        "needs_audio": needs_audio,
        "is_vfr": is_vfr,
        "target_cfr": target_cfr,
        "duration": duration,
        "has_audio": bool(audios),
        "attached_pic_indices": attached_pic_indices,
        "has_subtitles": bool(subtitles),
        "width": width,
        "height": height,
        "pix_fmt": pix_fmt,
        "vcodec": vcodec,
        "acodec": acodec,
    }


def _build_quicktime_compat_cmds(ffmpeg_exe: str, src_path: str, info: Dict[str, Any]) -> List[List[str]]:
    """Build candidate ffmpeg commands (HW encoders first, libx264 fallback last) to normalize to H.264 + AAC (+ CFR)."""
    base_opts = [ffmpeg_exe, "-y", "-nostdin", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1"]
    tail: List[str] = []
    if info.get("has_audio"):
        if info.get("needs_audio"):
            tail.extend(["-map", "0:a", "-c:a", "aac", "-b:a", "192k"])
        else:
            tail.extend(["-map", "0:a", "-c:a", "copy"])
            if info.get("is_mpegts_container") and (info.get("acodec") or "").lower() == "aac":
                tail.extend(["-bsf:a", "aac_adtstoasc"])
    for out_idx, st_idx in enumerate(info.get("attached_pic_indices") or [], start=1):
        tail.extend(["-map", f"0:{st_idx}", f"-c:v:{out_idx}", "copy", f"-disposition:v:{out_idx}", "attached_pic"])
    if info.get("has_subtitles"):
        tail.extend(["-map", "0:s", "-c:s", "mov_text"])
    tail.extend(["-movflags", "+faststart", "-map_metadata", "0"])

    if not info.get("needs_video"):
        return [[*base_opts, "-i", src_path, "-map", "0:V:0", "-c:v:0", "copy", *tail]]

    base_vf_parts: List[str] = []
    w, h = int(info.get("width") or 0), int(info.get("height") or 0)
    if w <= 0 or h <= 0 or (w % 2 != 0) or (h % 2 != 0):
        base_vf_parts.append("pad=ceil(iw/2)*2:ceil(ih/2)*2")

    cfr_args: List[str] = ["-fps_mode", "cfr"] if _ffmpeg_supports_fps_mode(ffmpeg_exe) else ["-vsync", "cfr"]
    if info.get("is_vfr") and info.get("target_cfr"):
        cfr_args.extend(["-r", str(info["target_cfr"])])

    hw_cands = _get_hw_h264_encoder_candidates(ffmpeg_exe)
    encoders = [*hw_cands, "libx264"]
    cmds: List[List[str]] = []
    for enc in encoders:
        vf_parts = list(base_vf_parts)
        if enc == "h264_vaapi":
            vf_parts.append("format=nv12,hwupload")
        elif (info.get("pix_fmt") or "") not in ("yuv420p", "yuvj420p"):
            vf_parts.append("format=yuv420p")
        vf_args = ["-filter:v:0", ",".join(vf_parts)] if vf_parts else []
        cmds.append([
            *base_opts,
            *_vaapi_input_args(enc),
            "-i", src_path,
            "-map", "0:V:0",
            *vf_args,
            *cfr_args,
            *_hw_h264_codec_args(enc),
            *tail,
        ])
    return cmds


def _convert_mp4_quicktime_compat(
    src_path: str,
    job_id: str,
    my_token: str,
    ffmpeg_exe: str,
    env: Optional[Dict[str, str]] = None,
    log_fn=None,
    force_cfr: bool = False,
) -> Tuple[str, str]:
    """Ensure MP4/MOV uses QuickTime-compatible H.264/HEVC + AAC/ALAC/MP3 (and CFR when force_cfr=True) in place."""
    ext = os.path.splitext(src_path)[1].lower()
    if ext not in QUICKTIME_COMPAT_MP4_EXTS:
        return "skipped", src_path
    ffprobe_exe = _find_ffprobe_for_ffmpeg(ffmpeg_exe)
    info = _inspect_quicktime_mp4_compat(ffprobe_exe, src_path, force_cfr=force_cfr)
    if not info.get("needs_transcode"):
        return "skipped", src_path

    duration = info.get("duration")
    muxer = _FFMPEG_MUXER_BY_EXT.get(ext, "mp4")
    dest_dir = os.path.dirname(src_path) or "."

    def update_progress(seconds: float, encode_rate: str = "", file_size: Optional[str] = None) -> Optional[str]:
        with STATE_LOCK:
            stopped = _job_stop_reason(job_id, my_token)
            job = JOBS.get(job_id)
            if stopped or not job:
                return stopped
            job["stage"] = "converting"
            job["engine"] = "ffmpeg (H.264)"
            job["speed"] = encode_rate
            job["eta"] = ""
            if file_size:
                job["total_size"] = file_size
            if duration:
                pct = round(min(100.0, max(0.0, 100.0 * seconds / duration)), 1)
                job["progress"] = pct
                _set_job_status(job, f"Đang chuyển mã H.264 tương thích QuickTime ({pct:.1f}%)", "compat_h264", pct=f"{pct:.1f}")
            else:
                job["progress"] = 0.0
                _set_job_status(job, "Đang chuyển mã H.264 tương thích QuickTime...", "compat_h264_open")
            _bump_rev(job)
            snap = dict(job)
        _emit_job(snap)
        return None

    if info.get("audio_only_container_fix"):
        stem = os.path.splitext(src_path)[0]
        if info.get("is_raw_mp3"):
            out_audio = f"{stem}.mp3"
            try:
                if os.path.abspath(out_audio) != os.path.abspath(src_path):
                    os.replace(src_path, out_audio)
                _apply_default_output_mode(out_audio)
                return "ok", out_audio
            except OSError as exc:
                return "error", str(exc)
        out_m4a = f"{stem}.m4a"
        audio_cmd = [
            ffmpeg_exe, "-y", "-nostdin", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1",
            "-i", src_path, "-map", "0:a:0",
            *(["-c:a", "aac", "-b:a", "192k"] if info.get("needs_audio") else ["-c:a", "copy"]),
            *(["-bsf:a", "aac_adtstoasc"] if (info.get("is_mpegts_container") and not info.get("needs_audio") and (info.get("acodec") or "").lower() == "aac") else []),
        ]
        pics = info.get("attached_pic_indices") or []
        if pics:
            audio_cmd.extend(["-map", f"0:{pics[0]}", "-c:v:0", "copy", "-disposition:v:0", "attached_pic"])
        else:
            audio_cmd.append("-vn")
        audio_cmd.extend(["-movflags", "+faststart", "-map_metadata", "0"])
        a_status, a_res = _run_ffmpeg_progress_to_temp(
            job_id=job_id,
            my_token=my_token,
            ffmpeg_cmd=audio_cmd,
            muxer="ipod",
            dest_dir=dest_dir,
            temp_prefix=".ytdlp_qta_",
            on_progress=update_progress,
            env=env,
            action_label="Audio container normalization",
            fail_label="ffmpeg audio container normalization failed",
        )
        if a_status != "ok":
            return a_status, a_res
        temp_out = a_res
        try:
            with STATE_LOCK:
                stopped = _job_stop_reason(job_id, my_token)
                if stopped:
                    return stopped, f"Audio container normalization {stopped}."
                os.replace(temp_out, out_m4a)
                temp_out = None
                if os.path.abspath(out_m4a) != os.path.abspath(src_path) and os.path.exists(src_path):
                    os.remove(src_path)
            return "ok", out_m4a
        except OSError as exc:
            return "error", str(exc)
        finally:
            if temp_out is not None:
                try:
                    os.remove(temp_out)
                except OSError:
                    pass

    cmds = _build_quicktime_compat_cmds(ffmpeg_exe, src_path, info)
    if log_fn:
        log_fn(
            f"job {job_id} QuickTime compat transcode needed "
            f"(v={info.get('vcodec')}/{info.get('pix_fmt')}, a={info.get('acodec')}): {os.path.basename(src_path)}"
        )

    last_status, last_result = "error", "ffmpeg QuickTime conversion failed."
    for idx, cmd in enumerate(cmds):
        last_status, last_result = _run_ffmpeg_progress_to_temp(
            job_id=job_id,
            my_token=my_token,
            ffmpeg_cmd=cmd,
            muxer=muxer,
            dest_dir=dest_dir,
            temp_prefix=".ytdlp_qt_",
            on_progress=update_progress,
            env=env,
            action_label="QuickTime H.264 conversion",
            fail_label="ffmpeg QuickTime conversion failed",
        )
        if last_status == "ok":
            temp_out = last_result
            try:
                with STATE_LOCK:
                    stopped = _job_stop_reason(job_id, my_token)
                    if stopped:
                        return stopped, f"QuickTime H.264 conversion {stopped}."
                    os.replace(temp_out, src_path)
                    temp_out = None
                return "ok", src_path
            except OSError as exc:
                if log_fn:
                    log_fn(f"QuickTime H.264 replace failed: {exc}")
                return "error", str(exc)
            finally:
                if temp_out is not None:
                    try:
                        os.remove(temp_out)
                    except OSError:
                        pass
        if last_status in ("paused", "cancelled", "removed"):
            return last_status, last_result
        if idx + 1 < len(cmds) and log_fn:
            log_fn(f"job {job_id} QuickTime encoder fallback after error: {last_result}")
    return last_status, last_result


def _ensure_quicktime_mp4_compat_batch(
    job: Dict[str, Any],
    job_id: str,
    token: str,
    ffmpeg_exe: Optional[str],
    work_dir: str,
    sources: List[str],
    env: Optional[Dict[str, str]] = None,
    force_cfr: bool = False,
) -> Tuple[str, str]:
    if not ffmpeg_exe or not sources:
        return "skipped", ""
    any_converted = False
    for src_path in sources:
        if not _is_within_dir(src_path, work_dir) or not os.path.isfile(src_path):
            continue
        status, msg = _convert_mp4_quicktime_compat(
            src_path, job_id, token, ffmpeg_exe, env=env, log_fn=log, force_cfr=force_cfr
        )
        if status == "ok":
            any_converted = True
            if msg and msg != src_path:
                with STATE_LOCK:
                    jref = JOBS.get(job_id)
                    if jref and jref.get("final_file") and os.path.realpath(jref["final_file"]) == os.path.realpath(src_path):
                        jref["final_file"] = msg
                        jref["filename"] = os.path.basename(msg)
        elif status != "skipped":
            return status, msg
    return ("ok" if any_converted else "skipped"), ""


def _convert_staged_to_gif(
    job: Dict[str, Any],
    job_id: str,
    my_token: str,
    ffmpeg_exe: Optional[str],
    ffprobe_exe: Optional[str],
    src_path: str,
    playback_speed: Optional[float] = None,
    env: Optional[Dict[str, str]] = None,
) -> Tuple[str, str]:
    """Convert a staged video clip into a 2-pass palette-optimized animated GIF (with optional playback_speed)."""
    if not ffmpeg_exe:
        return "error", "Thiếu công cụ ffmpeg để tạo ảnh động GIF."
    if not src_path or not os.path.isfile(src_path):
        return "error", "Không tìm thấy tệp video nguồn để tạo GIF."

    probe_bin = ffprobe_exe or _find_ffprobe_for_ffmpeg(ffmpeg_exe)
    probe_data = _read_ffprobe(probe_bin, src_path, env=env)
    raw_duration: Optional[float] = None
    try:
        d_val = float((probe_data.get("format") or {}).get("duration"))
        if math.isfinite(d_val) and d_val > 0.0:
            raw_duration = d_val
    except (TypeError, ValueError):
        pass

    has_speed = bool(playback_speed and abs(float(playback_speed) - 1.0) >= 0.005)
    spd = float(playback_speed) if has_speed else 1.0
    expected_duration = min(45.0, raw_duration / spd) if raw_duration else None

    stem = os.path.splitext(src_path)[0]
    if has_speed:
        speed_tag = f" [{_format_speed_label(spd)}x]"
        if not stem.endswith(speed_tag):
            stem = f"{stem}{speed_tag}"
    out_gif = f"{stem}.gif"

    palette_chain = (
        "fps=15,scale='min(720,iw)':-1:flags=lanczos,"
        "split[s0][s1];[s0]palettegen=stats_mode=diff[p];"
        "[s1][p]paletteuse=dither=bayer:bayer_scale=5"
    )
    if has_speed:
        inner_filter = f"setpts=PTS/{spd:.6f},{palette_chain}"
    else:
        inner_filter = palette_chain
    filter_complex = f"[0:V:0]{inner_filter}[vout]"

    gif_cmd = [
        ffmpeg_exe, "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
        "-nostats", "-progress", "pipe:1",
        "-i", src_path,
        "-filter_complex", filter_complex,
        "-map", "[vout]",
        "-an", "-sn",
        "-t", "45",
        "-loop", "0",
    ]
    dest_dir = os.path.dirname(src_path) or "."

    def update_progress(seconds: float, encode_rate: str = "", file_size: Optional[str] = None) -> Optional[str]:
        with STATE_LOCK:
            stopped = _job_stop_reason(job_id, my_token)
            jref = JOBS.get(job_id) if job_id in JOBS else job
            if stopped or not jref:
                return stopped
            jref["stage"] = "converting"
            jref["engine"] = "ffmpeg (GIF)"
            jref["speed"] = encode_rate
            jref["eta"] = ""
            if file_size:
                jref["total_size"] = file_size
            if expected_duration and expected_duration > 0.0:
                pct = round(min(100.0, max(0.0, 100.0 * seconds / expected_duration)), 1)
                jref["progress"] = pct
                _set_job_status(jref, f"Đang tạo ảnh động GIF ({pct:.1f}%)", "converting_gif", pct=f"{pct:.1f}")
            else:
                jref["progress"] = 0.0
                _set_job_status(jref, "Đang tạo ảnh động GIF...", "converting_gif_open")
            _bump_rev(jref)
            snap = dict(jref)
        _emit_job(snap)
        return None

    status, res = _run_ffmpeg_progress_to_temp(
        job_id=job_id,
        my_token=my_token,
        ffmpeg_cmd=gif_cmd,
        muxer="gif",
        dest_dir=dest_dir,
        temp_prefix=".ytdlp_gif_",
        on_progress=update_progress,
        env=env,
        action_label="GIF conversion",
        fail_label="ffmpeg GIF conversion failed",
    )
    if status != "ok":
        return status, res

    temp_out: Optional[str] = res
    try:
        with STATE_LOCK:
            stopped = _job_stop_reason(job_id, my_token)
            if stopped:
                return stopped, f"GIF conversion {stopped}."
            os.replace(temp_out, out_gif)
            temp_out = None
            if os.path.abspath(out_gif) != os.path.abspath(src_path) and os.path.exists(src_path):
                os.remove(src_path)
            jref = JOBS.get(job_id)
            if jref is not None:
                jref["final_file"] = out_gif
                jref["filename"] = os.path.basename(out_gif)
                jref["gif_stage_source"] = out_gif
                _bump_rev(jref)
            if job is not None and job is not jref:
                job["final_file"] = out_gif
                job["filename"] = os.path.basename(out_gif)
        return "ok", out_gif
    except OSError as exc:
        return "error", str(exc)
    finally:
        if temp_out is not None:
            try:
                os.remove(temp_out)
            except OSError:
                pass


def _ffmpeg_supports_fps_mode(ffmpeg_exe: str) -> bool:
    cached = _FFMPEG_FPS_MODE_CACHE.get(ffmpeg_exe)
    if cached is not None:
        return cached
    try:
        res = subprocess.run(
            [ffmpeg_exe, "-hide_banner", "-h", "full"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            creationflags=CREATE_NO_WINDOW,
        )
        supported = "-fps_mode" in (res.stdout or "")
        _FFMPEG_FPS_MODE_CACHE[ffmpeg_exe] = supported
        return supported
    except Exception:
        return False


def _apply_speed_ffmpeg(
    src_path: str,
    speed: float,
    job_id: str,
    my_token: str,
    ffmpeg_exe: str,
    log_fn=None,
    force_cfr: bool = False,
) -> Tuple[str, str]:
    out_path = _speed_output_path(src_path, speed)
    src_ext = os.path.splitext(src_path)[1].lower()
    out_ext = os.path.splitext(out_path)[1]
    speed_label = _format_speed_label(speed)
    temp_out = None
    try:
        with STATE_LOCK:
            stopped = _job_stop_reason(job_id, my_token)
        if stopped:
            return stopped, f"Speed conversion {stopped}."
        if os.path.lexists(out_path):
            return "error", f"Staged speed output already exists: {os.path.basename(out_path)}"

        streams = _probe_media_streams(src_path, ffmpeg_exe)
        duration = streams["duration"]
        expected_duration = duration / speed if duration else None
        audio_only = src_ext in AUDIO_SPEED_CODECS or not streams["has_video"]
        if audio_only and not streams["has_audio"]:
            return "error", "No usable media streams found. Check that ffprobe is available."
        if audio_only and out_ext.lower() not in AUDIO_SPEED_CODECS:
            out_path = f"{os.path.splitext(out_path)[0]}.m4a"
            out_ext = ".m4a"
            if os.path.lexists(out_path):
                return "error", f"Staged speed output already exists: {os.path.basename(out_path)}"

        keep_subs = (not audio_only) and streams.get("has_subtitles") and out_ext in (".mp4", ".mkv", ".mov")
        muxer = _FFMPEG_MUXER_BY_EXT.get(out_ext, out_ext[1:])
        supports_fps_mode = (not audio_only) and _ffmpeg_supports_fps_mode(ffmpeg_exe)
        if force_cfr and not audio_only:
            cfr_target = _snap_cfr_fps(streams.get("avg_fps"), streams.get("r_fps")) or "30"
            fps_sync_args = [*([ "-fps_mode", "cfr"] if supports_fps_mode else ["-vsync", "cfr"]), "-r", cfr_target]
        else:
            fps_sync_args = ["-fps_mode", "vfr"] if supports_fps_mode else ["-vsync", "vfr"]

        def _build_speed_cmd(v_encoder: str) -> List[str]:
            c = [
                ffmpeg_exe, "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
                "-nostats", "-progress", "pipe:1",
                *(_vaapi_input_args(v_encoder) if not audio_only else []),
                "-i", src_path,
            ]
            if keep_subs:
                c += ["-itsscale", f"{1 / speed:.12g}", "-i", src_path]
            if audio_only:
                c += ["-map", "0:a:0"]
                if streams["has_attached_pic"] and out_ext in (".mp3", ".m4a"):
                    c += ["-map", "0:v:0", "-c:v", "copy", "-disposition:v:0", "attached_pic"]
                else:
                    c += ["-vn"]
                if streams["has_audio"]:
                    codec = AUDIO_SPEED_CODECS.get(out_ext.lower(), ("aac", "-b:a", "192k"))
                    c += ["-filter:a", _build_atempo_filter(speed), "-c:a", *codec]
            else:
                vf_str = f"setpts={1 / speed:.12g}*PTS,pad=ceil(iw/2)*2:ceil(ih/2)*2"
                if v_encoder == "h264_vaapi":
                    vf_str += ",format=nv12,hwupload"
                c += [
                    "-map", "0:V:0", "-filter:v:0", vf_str,
                    *fps_sync_args,
                    *_hw_h264_codec_args(v_encoder),
                ]
                if streams["has_audio"]:
                    codec = AUDIO_SPEED_CODECS.get(src_ext, ("aac", "-b:a", "192k"))
                    af = f"{_build_atempo_filter(speed)},asetpts=(PTS-STARTPTS)+STARTPTS/{speed:.12g}"
                    c += ["-map", "0:a:0", "-filter:a", af, "-c:a", *codec]
                pic_indices = streams.get("attached_pic_indices") or []
                if pic_indices and out_ext in (".mp4", ".mkv", ".mov"):
                    c += ["-map", f"0:{pic_indices[0]}", "-c:v:1", "copy", "-disposition:v:1", "attached_pic"]
                if keep_subs:
                    sub_codec = "copy" if out_ext == ".mkv" else "mov_text"
                    c += ["-map", "1:s", "-c:s", sub_codec]
            if out_ext in (".mp4", ".m4a", ".mov"):
                c += ["-movflags", "+faststart"]
            c += ["-map_metadata", "0"]
            return c

        def update_progress(seconds: float, encode_rate: str = "", file_size: Optional[str] = None) -> Optional[str]:
            with STATE_LOCK:
                stopped = _job_stop_reason(job_id, my_token)
                job = JOBS.get(job_id)
                if stopped or not job:
                    return stopped
                job["stage"] = "speeding"
                job["speed"] = encode_rate
                job["eta"] = ""
                if file_size:
                    job["total_size"] = file_size
                status_text = f"Đang chuyển tốc độ {speed_label}x"
                if expected_duration:
                    pct = round(min(100.0, max(0.0, 100.0 * seconds / expected_duration)), 1)
                    job["progress"] = pct
                    _set_job_status(job, f"{status_text} ({pct:.1f}%)", "speeding", speed=speed_label, pct=f"{pct:.1f}")
                else:
                    job["progress"] = 0.0
                    _set_job_status(job, f"{status_text}...", "speeding_open", speed=speed_label)
                _bump_rev(job)
                snap = dict(job)
            _emit_job(snap)
            return None

        if audio_only:
            encoders_to_try = ["libx264"]
        else:
            hw_cands = _get_hw_h264_encoder_candidates(ffmpeg_exe)
            encoders_to_try = [*hw_cands, "libx264"]

        status, result = "error", "ffmpeg speed conversion failed"
        for enc_idx, enc_name in enumerate(encoders_to_try):
            status, result = _run_ffmpeg_progress_to_temp(
                job_id=job_id,
                my_token=my_token,
                ffmpeg_cmd=_build_speed_cmd(enc_name),
                muxer=muxer,
                dest_dir=os.path.dirname(src_path) or ".",
                temp_prefix=".ytdlp_speed_",
                on_progress=update_progress,
                action_label="Speed conversion",
                fail_label="ffmpeg speed conversion failed",
            )
            if status == "ok" or status in ("paused", "cancelled", "removed"):
                break
            if enc_idx + 1 < len(encoders_to_try) and log_fn:
                next_enc = encoders_to_try[enc_idx + 1]
                log_fn(f"job {job_id} speed HW encoder {enc_name} failed ({result}), retrying with {next_enc}")
        if status != "ok":
            return status, result
        temp_out = result
        with STATE_LOCK:
            stopped = _job_stop_reason(job_id, my_token)
            if stopped:
                return stopped, f"Speed conversion {stopped}."
            if os.path.lexists(out_path):
                return "error", f"Staged speed output already exists: {os.path.basename(out_path)}"
            os.replace(temp_out, out_path)
            temp_out = None
            try:
                os.remove(src_path)
            except OSError:
                os.remove(out_path)
                raise
        return "ok", out_path
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        if log_fn:
            log_fn(f"Speed conversion failed: {exc}")
        with STATE_LOCK:
            stopped = _job_stop_reason(job_id, my_token)
        return (stopped, f"Speed conversion {stopped}.") if stopped else ("error", str(exc))
    finally:
        if temp_out is not None:
            try:
                os.remove(temp_out)
            except FileNotFoundError:
                pass
            except OSError as exc:
                if log_fn:
                    log_fn(f"Could not clean speed staging file: {exc}")


def _speed_staged_media(
    job: Dict[str, Any],
    job_id: str,
    token: str,
    ffmpeg_exe: Optional[str],
    work_dir: str,
    sources: List[str],
    speed: float,
    force_cfr: bool = False,
) -> Tuple[str, str]:
    if not ffmpeg_exe:
        return "error", "ffmpeg is required for speed conversion."
    if not sources:
        return "error", "No staged media found for speed conversion."
    with STATE_LOCK:
        stopped = _job_stop_reason(job_id, token)
        if stopped:
            return stopped, f"Speed conversion {stopped}."
        job["speed_stage_sources"] = sources
        job["final_file"] = None
        job["filename"] = None
        _bump_rev(job)
    save_jobs()

    primary = _speed_output_path(sources[0], speed)
    for src_path in sources:
        if not _is_within_dir(src_path, work_dir):
            return "error", "Invalid staged speed source."
        out_path = _speed_output_path(src_path, speed)
        # A missing source with a published output marks a finished chapter on retry.
        if not os.path.isfile(src_path) and os.path.isfile(out_path) and os.path.getsize(out_path) > 0:
            continue
        extra_kw = {"force_cfr": True} if force_cfr else {}
        result, message = _apply_speed_ffmpeg(
            src_path, speed, job_id, token, ffmpeg_exe, log_fn=log, **extra_kw
        )
        if result != "ok":
            return result, message
    return "ok", primary


def _detect_silence_trim_bounds(
    src_path: str,
    job_id: str,
    my_token: str,
    ffmpeg_exe: str,
    duration: Optional[float],
    env: Optional[Dict[str, str]] = None,
) -> Tuple[str, float, Optional[float], Optional[float], str]:
    """Run O(1)-RAM streaming FFmpeg silencedetect scan and compute safe leading/trailing trim bounds."""
    detect_cmd = [
        ffmpeg_exe, "-nostdin", "-hide_banner", "-vn", "-i", src_path,
        "-af", "silencedetect=noise=-48dB:d=0.35", "-f", "null", "-",
    ]
    proc = None
    first_interval: Optional[List[Optional[float]]] = None
    last_interval: Optional[List[Optional[float]]] = None
    last_ffmpeg_time: Optional[float] = None
    last_err = ""
    try:
        with STATE_LOCK:
            stopped = _job_stop_reason(job_id, my_token)
        if stopped:
            return stopped, 0.0, None, duration, f"Audio silence scan {stopped}."
        proc = subprocess.Popen(
            detect_cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
            env=env,
            **_popen_kwargs(),
        )
        stopped = _register_proc(job_id, my_token, proc)
        if not stopped:
            for raw_line in _iter_process_lines(proc):
                with STATE_LOCK:
                    stopped = _job_stop_reason(job_id, my_token)
                if stopped:
                    break
                ms = SILENCE_START_RE.search(raw_line)
                if ms:
                    s_val = max(0.0, float(ms.group(1)))
                    pair: List[Optional[float]] = [s_val, None]
                    if first_interval is None:
                        first_interval = pair
                    last_interval = pair
                    continue
                me = SILENCE_END_RE.search(raw_line)
                if me and last_interval is not None and last_interval[1] is None:
                    last_interval[1] = max(0.0, float(me.group(1)))
                    continue
                mf = FFMPEG_PROGRESS_RE.search(raw_line)
                if mf:
                    t_sec = _parse_time_seconds(mf.group(2))
                    if t_sec is not None and t_sec > 0.0:
                        last_ffmpeg_time = t_sec
                    continue
                stripped = raw_line.strip()
                if stripped:
                    last_err = stripped
        if stopped:
            _kill_proc_tree(proc)
        rc = proc.wait()
        with STATE_LOCK:
            stopped = _job_stop_reason(job_id, my_token) or stopped
        if stopped:
            return stopped, 0.0, None, duration, f"Audio silence scan {stopped}."
        if rc != 0:
            return "error", 0.0, None, duration, last_err or f"ffmpeg silencedetect failed (code {rc})."
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        with STATE_LOCK:
            stopped = _job_stop_reason(job_id, my_token)
        if stopped:
            return stopped, 0.0, None, duration, f"Audio silence scan {stopped}."
        return "error", 0.0, None, duration, str(exc)
    finally:
        if proc is not None:
            if proc.poll() is None:
                _kill_proc_tree(proc)
                proc.wait()
            if proc.stdout:
                proc.stdout.close()
            with STATE_LOCK:
                if ACTIVE_PROCS.get(job_id) is proc:
                    ACTIVE_PROCS.pop(job_id, None)

    eff_duration = duration if (duration and duration > 0.0) else last_ffmpeg_time
    trim_start = 0.0
    trim_end: Optional[float] = None
    if eff_duration and eff_duration > 0.35:
        if first_interval is not None:
            f_start, f_end = first_interval[0], first_interval[1]
            if f_start is not None and f_start <= 0.05 and f_end is not None and f_end < eff_duration - 0.30:
                trim_start = max(0.0, round(f_end - 0.10, 3))
        if last_interval is not None:
            l_start, l_end = last_interval[0], last_interval[1]
            if l_start is not None and l_start > trim_start + 0.30 and (l_end is None or l_end >= eff_duration - 0.08):
                cand_end = min(eff_duration, round(l_start + 0.15, 3))
                if cand_end < eff_duration - 0.02:
                    trim_end = cand_end
        if ((trim_end if trim_end is not None else eff_duration) - trim_start) < 0.30:
            trim_start = 0.0
            trim_end = None
    return "ok", trim_start, trim_end, eff_duration, ""


def _apply_audio_postprocess(
    src_path: str,
    job_id: str,
    my_token: str,
    ffmpeg_exe: str,
    loudnorm_lufs: bool = False,
    trim_silence: bool = False,
    env: Optional[Dict[str, str]] = None,
    log_fn=None,
) -> Tuple[str, str]:
    """Apply optional -14 LUFS loudness normalization and/or O(1)-RAM silence trimming in place."""
    if not loudnorm_lufs and not trim_silence:
        return "skipped", src_path
    if not src_path or not os.path.isfile(src_path):
        return "error", "Không tìm thấy tệp media để xử lý âm thanh."
    out_ext = os.path.splitext(src_path)[1].lower()
    if out_ext == ".gif":
        return "skipped", src_path

    with STATE_LOCK:
        stopped = _job_stop_reason(job_id, my_token)
    if stopped:
        return stopped, f"Audio post-processing {stopped}."

    streams = _probe_media_streams(src_path, ffmpeg_exe)
    if not streams.get("has_audio"):
        return "skipped", src_path

    duration = streams.get("duration")
    audio_only = (out_ext in AUDIO_SPEED_CODECS) or (not streams.get("has_video"))
    trim_start = 0.0
    trim_end: Optional[float] = None
    eff_duration = duration

    if trim_silence:
        with STATE_LOCK:
            stopped = _job_stop_reason(job_id, my_token)
            job = JOBS.get(job_id)
            if not stopped and job:
                job["stage"] = "postprocessing"
                job["engine"] = "ffmpeg (audio)"
                job["speed"] = ""
                job["eta"] = ""
                job["progress"] = 0.0
                _set_job_status(
                    job,
                    "Đang chuẩn hóa & cắt khoảng lặng âm thanh..." if loudnorm_lufs else "Đang cắt khoảng lặng đầu/cuối...",
                    "audio_postprocess_open" if loudnorm_lufs else "audio_trim_silence_open",
                )
                _bump_rev(job)
                scan_snap = dict(job)
            else:
                scan_snap = None
        if stopped:
            return stopped, f"Audio post-processing {stopped}."
        if scan_snap:
            _emit_job(scan_snap)

        st_scan, trim_start, trim_end, eff_duration, scan_err = _detect_silence_trim_bounds(
            src_path, job_id, my_token, ffmpeg_exe, duration, env=env
        )
        if st_scan != "ok":
            return st_scan, scan_err

    did_trim = (trim_start > 0.0) or (trim_end is not None)
    if not loudnorm_lufs and not did_trim:
        return "skipped", src_path

    if loudnorm_lufs and did_trim:
        label = "Đang chuẩn hóa -14 LUFS & cắt khoảng lặng"
    elif loudnorm_lufs:
        label = "Đang chuẩn hóa âm lượng (-14 LUFS)"
    else:
        label = "Đang cắt khoảng lặng đầu/cuối"

    eff_end = trim_end if trim_end is not None else eff_duration
    expected_duration = max(0.1, eff_end - trim_start) if (eff_end and eff_end > trim_start) else None

    src_sr = streams.get("audio_sample_rate")
    if out_ext in (".wav", ".opus"):
        target_sr = 48000
    elif src_sr in (44100, 48000):
        target_sr = int(src_sr)
    else:
        target_sr = 48000

    if out_ext == ".webm":
        base_codec = ["libopus", "-b:a", "160k"]
    elif audio_only:
        base_codec = list(AUDIO_SPEED_CODECS.get(out_ext, ("aac", "-b:a", "192k")))
    else:
        base_codec = ["aac", "-b:a", "192k"]

    codec_args = ["-c:a", *base_codec]
    if loudnorm_lufs and "-ar" not in base_codec:
        codec_args.extend(["-ar", str(target_sr)])

    trim_in_args: List[str] = []
    if trim_start > 0.0:
        trim_in_args.extend(["-ss", f"{trim_start:.3f}"])
    if trim_end is not None:
        trim_in_args.extend(["-to", f"{trim_end:.3f}"])

    muxer = _FFMPEG_MUXER_BY_EXT.get(out_ext, out_ext.lstrip(".") or "mp4")
    cmd: List[str] = [
        ffmpeg_exe, "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
        "-nostats", "-progress", "pipe:1",
        *trim_in_args,
        "-i", src_path,
    ]
    if (not audio_only) and did_trim:
        cmd.extend(["-avoid_negative_ts", "make_zero"])
    af_args = ["-af", "loudnorm=I=-14:TP=-1.5:LRA=11"] if loudnorm_lufs else []

    if audio_only:
        cmd.extend(["-map", "0:a:0"])
        if streams.get("has_attached_pic") and out_ext in (".mp3", ".m4a"):
            cmd.extend(["-map", "0:v:0", "-c:v", "copy", "-disposition:v:0", "attached_pic"])
        else:
            cmd.append("-vn")
        cmd.extend([*af_args, *codec_args])
    else:
        cmd.extend(["-map", "0:V:0", "-c:v:0", "copy"])
        cmd.extend(["-map", "0:a:0", *af_args, *codec_args])
        pic_indices = streams.get("attached_pic_indices") or []
        if pic_indices and out_ext in (".mp4", ".m4v", ".mov", ".mkv"):
            cmd.extend(["-map", f"0:{pic_indices[0]}", "-c:v:1", "copy", "-disposition:v:1", "attached_pic"])
        if streams.get("has_subtitles") and out_ext in (".mp4", ".m4v", ".mov", ".mkv", ".webm"):
            sub_codec = "copy" if out_ext == ".mkv" else ("webvtt" if out_ext == ".webm" else "mov_text")
            cmd.extend(["-map", "0:s", "-c:s", sub_codec])

    if out_ext in (".mp4", ".m4v", ".m4a", ".mov"):
        cmd.extend(["-movflags", "+faststart"])
    cmd.extend(["-map_metadata", "0"])

    dest_dir = os.path.dirname(src_path) or "."

    def update_progress(seconds: float, encode_rate: str = "", file_size: Optional[str] = None) -> Optional[str]:
        with STATE_LOCK:
            stopped_now = _job_stop_reason(job_id, my_token)
            job = JOBS.get(job_id)
            if stopped_now or not job:
                return stopped_now
            job["stage"] = "postprocessing"
            job["engine"] = "ffmpeg (audio)"
            job["speed"] = encode_rate
            job["eta"] = ""
            if file_size:
                job["total_size"] = file_size
            if expected_duration:
                pct = round(min(100.0, max(0.0, 100.0 * seconds / expected_duration)), 1)
                job["progress"] = pct
                if loudnorm_lufs and did_trim:
                    _set_job_status(job, f"{label} ({pct:.1f}%)", "audio_postprocess", pct=f"{pct:.1f}")
                elif loudnorm_lufs:
                    _set_job_status(job, f"{label} ({pct:.1f}%)", "audio_loudnorm", pct=f"{pct:.1f}")
                else:
                    _set_job_status(job, f"{label} ({pct:.1f}%)", "audio_trim_silence", pct=f"{pct:.1f}")
            else:
                job["progress"] = 0.0
                if loudnorm_lufs and did_trim:
                    _set_job_status(job, f"{label}...", "audio_postprocess_open")
                elif loudnorm_lufs:
                    _set_job_status(job, f"{label}...", "audio_loudnorm_open")
                else:
                    _set_job_status(job, f"{label}...", "audio_trim_silence_open")
            _bump_rev(job)
            snap = dict(job)
        _emit_job(snap)
        return None

    status, res = _run_ffmpeg_progress_to_temp(
        job_id=job_id,
        my_token=my_token,
        ffmpeg_cmd=cmd,
        muxer=muxer,
        dest_dir=dest_dir,
        temp_prefix=".ytdlp_ap_",
        on_progress=update_progress,
        env=env,
        action_label="Audio post-processing",
        fail_label="ffmpeg audio post-processing failed",
    )
    if status != "ok":
        if log_fn:
            log_fn(f"job {job_id} audio postprocess failed: {res}")
        return status, res

    temp_out: Optional[str] = res
    try:
        with STATE_LOCK:
            stopped = _job_stop_reason(job_id, my_token)
            if stopped:
                return stopped, f"Audio post-processing {stopped}."
            os.replace(temp_out, src_path)
            temp_out = None
            if trim_start > 0.0:
                jref = JOBS.get(job_id)
                if jref is not None:
                    trim_rounded = round(float(trim_start), 3)
                    jref["audio_trim_shift_sec"] = round(
                        max(float(jref.get("audio_trim_shift_sec") or 0.0), float(trim_start)),
                        3,
                    )
                    src_stem_key = os.path.splitext(os.path.basename(src_path))[0].lower()
                    shifts_map = jref.get("audio_trim_shifts")
                    if not isinstance(shifts_map, dict):
                        shifts_map = {}
                        jref["audio_trim_shifts"] = shifts_map
                    shifts_map[src_stem_key] = trim_rounded
        return "ok", src_path
    except OSError as exc:
        return "error", str(exc)
    finally:
        if temp_out is not None:
            try:
                os.remove(temp_out)
            except OSError:
                pass


def _apply_audio_postprocess_batch(
    job: Dict[str, Any],
    job_id: str,
    token: str,
    ffmpeg_exe: Optional[str],
    work_dir: str,
    sources: List[str],
    loudnorm_lufs: bool = False,
    trim_silence: bool = False,
    env: Optional[Dict[str, str]] = None,
) -> Tuple[str, str]:
    if not loudnorm_lufs and not trim_silence:
        return "skipped", ""
    if not ffmpeg_exe:
        return "error", "ffmpeg is required for audio post-processing."
    if not sources:
        return "skipped", ""
    any_processed = False
    for src_path in sources:
        if not _is_within_dir(src_path, work_dir) or not os.path.isfile(src_path):
            continue
        status, msg = _apply_audio_postprocess(
            src_path,
            job_id,
            token,
            ffmpeg_exe,
            loudnorm_lufs=loudnorm_lufs,
            trim_silence=trim_silence,
            env=env,
            log_fn=log,
        )
        if status == "ok":
            any_processed = True
        elif status != "skipped":
            return status, msg
    return ("ok" if any_processed else "skipped"), ""


def _salvage_live_recording(
    job: Dict[str, Any],
    job_id: str,
    my_token: str,
    ffmpeg_exe: Optional[str],
    ffprobe_exe: Optional[str],
    work_dir: str,
    target_dir: str,
    is_audio: bool = False,
    cookie_file: Optional[str] = None,
    preexisting_target_files: Optional[set[str]] = None,
    env: Optional[Dict[str, str]] = None,
) -> Tuple[int, Optional[str]]:
    """Salvage non-empty .part/.ts/.mp4 live recording fragments into a valid ISO MP4/M4A container."""
    if not ffmpeg_exe or not work_dir or not os.path.isdir(work_dir):
        return 1, None

    real_work = os.path.realpath(work_dir)
    real_excl = os.path.realpath(cookie_file) if cookie_file else None
    preexisting = preexisting_target_files or set()
    same_dir = os.path.realpath(work_dir) == os.path.realpath(target_dir)
    salvage_exts = (".part", ".ts", ".mp4", ".mkv", ".mov", ".m4a", ".webm")

    candidates: List[str] = []
    if same_dir:
        try:
            for fn in os.listdir(real_work):
                fp = os.path.join(real_work, fn)
                if not os.path.isfile(fp):
                    continue
                real_f = os.path.realpath(fp)
                if real_excl and real_f == real_excl:
                    continue
                if os.path.normcase(real_f) in preexisting:
                    continue
                lower = fn.lower()
                if lower.startswith(".ytdlp_") or lower.endswith((".ytdl", ".aria2", ".part.aria2")):
                    continue
                if lower.endswith(salvage_exts) and os.path.getsize(real_f) > 0:
                    candidates.append(real_f)
        except OSError:
            pass
    else:
        for root, _, files in os.walk(real_work):
            for fn in files:
                fp = os.path.join(root, fn)
                real_f = os.path.realpath(fp)
                if real_excl and real_f == real_excl:
                    continue
                if not _is_within_dir(real_f, real_work):
                    continue
                lower = fn.lower()
                if lower.startswith(".ytdlp_") or lower.endswith((".ytdl", ".aria2", ".part.aria2")):
                    continue
                if os.path.isfile(real_f) and lower.endswith(salvage_exts) and os.path.getsize(real_f) > 0:
                    candidates.append(real_f)

    if not candidates:
        return 1, None

    candidates.sort(key=lambda p: os.path.getsize(p), reverse=True)
    probe_bin = ffprobe_exe or _find_ffprobe_for_ffmpeg(ffmpeg_exe)

    for cand in candidates:
        with STATE_LOCK:
            if _job_stop_reason(job_id, my_token):
                return 1, None
        base = cand[:-5] if cand.lower().endswith(".part") else cand
        stem, base_ext = os.path.splitext(base)
        base_ext_l = base_ext.lower()
        if is_audio and base_ext_l in (".m4a", ".aac"):
            out_ext = ".m4a"
            out_muxer = "ipod"
        else:
            out_ext = ".mp4"
            out_muxer = "mp4"
        salvaged_out = f"{stem}{out_ext}" if stem else f"{base}{out_ext}"

        probe_data = _read_ffprobe(probe_bin, cand, env=env) if probe_bin else {}
        audios = [st for st in (probe_data.get("streams") or []) if st.get("codec_type") == "audio"]
        if probe_data:
            bsf_attempts = [bool(audios and all((st.get("codec_name") or "").lower() == "aac" for st in audios))]
        else:
            bsf_attempts = [True, False]

        fd, temp_salv = tempfile.mkstemp(prefix=".ytdlp_salv_", suffix=out_ext, dir=real_work)
        os.close(fd)
        try:
            remux_ok = False
            for use_bsf in bsf_attempts:
                cmd = [
                    ffmpeg_exe, "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
                    "-err_detect", "ignore_err", "-i", cand,
                    "-c", "copy",
                    *(["-bsf:a", "aac_adtstoasc"] if use_bsf else []),
                    "-movflags", "+faststart", "-f", out_muxer, temp_salv,
                ]
                rc_s = _run_ffmpeg_step(job_id, cmd, env or os.environ.copy())
                if rc_s == 0 and os.path.isfile(temp_salv) and os.path.getsize(temp_salv) > 0:
                    remux_ok = True
                    break
            if remux_ok:
                _apply_default_output_mode(temp_salv)
                os.replace(temp_salv, salvaged_out)
                if os.path.realpath(cand) != os.path.realpath(salvaged_out) and os.path.isfile(cand):
                    try:
                        os.remove(cand)
                    except OSError:
                        pass
                for sidecar in (f"{cand}.ytdl", f"{salvaged_out}.ytdl"):
                    if _is_within_dir(sidecar, real_work) and os.path.isfile(sidecar):
                        try:
                            os.remove(sidecar)
                        except OSError:
                            pass
                with STATE_LOCK:
                    jref = JOBS.get(job_id) or job
                    if jref is not None:
                        jref["final_file"] = salvaged_out
                        jref["filename"] = os.path.basename(salvaged_out)
                        _bump_rev(jref)
                    if job is not None and job is not jref:
                        job["final_file"] = salvaged_out
                        job["filename"] = os.path.basename(salvaged_out)
                return 0, salvaged_out
        finally:
            if os.path.exists(temp_salv):
                try:
                    os.remove(temp_salv)
                except OSError:
                    pass

    return 1, None


def _write_concat_list(list_path: str, file_paths: List[str]) -> None:
    lines = []
    for fp in file_paths:
        norm = os.path.abspath(fp).replace("\\", "/")
        esc = norm.replace("'", "'\\''")
        lines.append(f"file '{esc}'")
    with open(list_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def _run_ffmpeg_step(job_id: str, cmd: List[str], env: Dict[str, str]) -> int:
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
        env=env,
        **_popen_kwargs(),
    )
    with STATE_LOCK:
        ACTIVE_PROCS[job_id] = proc
        early_stop = job_id in CANCELLED_JOBS or job_id in PAUSED_JOBS or job_id in REMOVED_JOBS
    stopped = early_stop
    try:
        if early_stop:
            _kill_proc_tree(proc)
        for _ in _iter_process_lines(proc):
            with STATE_LOCK:
                if job_id in CANCELLED_JOBS or job_id in PAUSED_JOBS or job_id in REMOVED_JOBS:
                    stopped = True
                    break
        if stopped:
            _kill_proc_tree(proc)
        rc = proc.wait()
    finally:
        try:
            if proc.stdout:
                proc.stdout.close()
        except Exception:
            pass
        with STATE_LOCK:
            if ACTIVE_PROCS.get(job_id) is proc:
                ACTIVE_PROCS.pop(job_id, None)
    return rc


def _run_concat_ffmpeg_step(
    job_id: str,
    my_token: str,
    cmd: List[str],
    env: Optional[Dict[str, str]] = None,
) -> Tuple[int, Optional[str], str]:
    with STATE_LOCK:
        early_stop = _job_stop_reason(job_id, my_token)
    if early_stop:
        return 1, early_stop, ""
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
        env=env,
        **_popen_kwargs(),
    )
    stopped = _register_proc(job_id, my_token, proc)
    last_line = ""
    try:
        if stopped:
            _kill_proc_tree(proc)
        else:
            for raw_line in _iter_process_lines(proc):
                s_line = raw_line.strip()
                if s_line:
                    last_line = s_line
                with STATE_LOCK:
                    stopped = _job_stop_reason(job_id, my_token)
                if stopped:
                    break
        if stopped:
            _kill_proc_tree(proc)
        rc = proc.wait()
        with STATE_LOCK:
            stopped = _job_stop_reason(job_id, my_token) or stopped
    finally:
        try:
            if proc.stdout:
                proc.stdout.close()
        except Exception:
            pass
        with STATE_LOCK:
            if ACTIVE_PROCS.get(job_id) is proc:
                ACTIVE_PROCS.pop(job_id, None)
    return rc, stopped, last_line


def _concat_staged_clips(
    job: Dict[str, Any],
    job_id: str,
    my_token: str,
    ffmpeg_exe: Optional[str],
    ffprobe_exe: Optional[str],
    work_dir: str,
    clip_files: List[str],
    merged_out_base: str,
    is_audio: bool,
    env: Optional[Dict[str, str]] = None,
) -> Tuple[str, str]:
    """Concatenate multi-clip highlight segments in exact user order (fast lossless copy -> normalized fallback)."""
    if not ffmpeg_exe:
        return "error", "Thiếu công cụ ffmpeg để ghép các đoạn highlight."
    valid_clips = [
        os.path.realpath(p)
        for p in clip_files
        if isinstance(p, str) and p and _is_within_dir(p, work_dir) and os.path.isfile(p) and os.path.getsize(p) > 0
    ]
    if len(valid_clips) < 2:
        if len(valid_clips) == 1:
            return "ok", valid_clips[0]
        return "error", "Không tìm thấy đủ đoạn cắt để ghép highlight."

    with STATE_LOCK:
        stopped = _job_stop_reason(job_id, my_token)
        if stopped:
            return stopped, f"Clip merge {stopped}."
        jref = JOBS.get(job_id) if job_id in JOBS else job
        if jref is not None:
            jref["stage"] = "merging"
            jref["engine"] = "ffmpeg (highlight)"
            jref["progress"] = max(float(jref.get("progress") or 0.0), 92.0)
            jref["speed"] = ""
            jref["eta"] = ""
            _set_job_status(
                jref,
                f"Đang ghép {len(valid_clips)} đoạn highlight...",
                "merging_clips",
                count=len(valid_clips),
            )
            _bump_rev(jref)
            snap = dict(jref)
        else:
            snap = None
    if snap is not None:
        _emit_job(snap)

    clip_real_set = {os.path.realpath(p) for p in clip_files if isinstance(p, str) and p}
    if os.path.isdir(work_dir):
        try:
            for fn in os.listdir(work_dir):
                lower_fn = fn.lower()
                if (
                    lower_fn.startswith(".ytdlp_cnorm_")
                    or lower_fn.startswith(".ytdlp_concat_out_")
                    or (lower_fn.startswith("concat_clips") and lower_fn.endswith(".txt"))
                ):
                    cand = os.path.join(work_dir, fn)
                    real_cand = os.path.realpath(cand)
                    if real_cand not in clip_real_set and _is_within_dir(real_cand, work_dir) and os.path.isfile(real_cand):
                        try:
                            os.remove(real_cand)
                        except OSError:
                            pass
        except OSError:
            pass

    probe_bin = ffprobe_exe or _find_ffprobe_for_ffmpeg(ffmpeg_exe)
    probes = [_probe_concat_streams(probe_bin, sp) for sp in valid_clips] if probe_bin else []
    audio_exts = (".mp3", ".m4a", ".aac", ".flac", ".ogg", ".wav", ".opus")
    eff_is_audio = (
        bool(is_audio)
        or all(sp.lower().endswith(audio_exts) for sp in valid_clips)
        or (bool(probes) and all(p.get("video") is None and p.get("audio") is not None for p in probes))
    )
    preset_val = (
        (job.get("preset") or (job.get("params") or {}).get("preset") or "")
        if isinstance(job, dict)
        else ""
    )
    base_root, base_ext = os.path.splitext(merged_out_base)
    known_exts = {".mp4", ".mkv", ".mov", ".webm", ".mp3", ".m4a", ".wav", ".aac", ".flac", ".ogg", ".opus"}
    if base_ext.lower() in known_exts:
        stem_path = base_root
        hint_ext = base_ext.lower().lstrip(".")
    else:
        stem_path = merged_out_base
        hint_ext = ""

    if eff_is_audio:
        first_ext = os.path.splitext(valid_clips[0])[1].lower().lstrip(".")
        if hint_ext in ("mp3", "m4a", "wav"):
            target_ext = hint_ext
        elif preset_val == "audio_m4a" or first_ext == "m4a":
            target_ext = "m4a"
        elif preset_val == "audio_wav" or first_ext == "wav":
            target_ext = "wav"
        elif preset_val == "audio_mp3" or first_ext == "mp3":
            target_ext = "mp3"
        else:
            target_ext = "m4a"
    else:
        target_ext = "mp4"

    merged_out = f"{stem_path}.{target_ext}"
    if any(os.path.realpath(merged_out) == os.path.realpath(cp) for cp in valid_clips):
        merged_out = f"{stem_path} [Highlight].{target_ext}"

    temp_merged = os.path.join(work_dir, f".ytdlp_concat_out_{uuid.uuid4().hex[:6]}.{target_ext}")
    cleanup_paths: List[str] = [temp_merged]
    rc = -1
    last_err = ""
    try:
        if eff_is_audio:
            expected_codec = "aac" if target_ext == "m4a" else ("pcm_s16le" if target_ext == "wav" else "mp3")
            if probes:
                audio_sigs = [p.get("audio") for p in probes]
                can_fast = (
                    all(s is not None and s[0] == expected_codec for s in audio_sigs)
                    and len(set(audio_sigs)) == 1
                    and all(sp.lower().endswith(f".{target_ext}") for sp in valid_clips)
                )
            else:
                can_fast = all(sp.lower().endswith(f".{target_ext}") for sp in valid_clips)

            if can_fast:
                list_txt = os.path.join(work_dir, "concat_clips.txt")
                cleanup_paths.append(list_txt)
                _write_concat_list(list_txt, valid_clips)
                fast_cmd = [
                    ffmpeg_exe, "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
                    "-f", "concat", "-safe", "0", "-i", list_txt,
                    "-vn", "-c:a", "copy",
                    *(["-movflags", "+faststart"] if target_ext == "m4a" else []),
                    temp_merged,
                ]
                rc, stopped, last_err = _run_concat_ffmpeg_step(job_id, my_token, fast_cmd, env)
                if stopped:
                    return stopped, f"Clip merge {stopped}."
                if rc != 0 or not os.path.isfile(temp_merged) or os.path.getsize(temp_merged) <= 0:
                    rc = -1
                    try:
                        if os.path.exists(temp_merged):
                            os.remove(temp_merged)
                    except OSError:
                        pass

            if rc != 0:
                if target_ext == "m4a":
                    codec_args = ["-c:a", "aac", "-b:a", "192k"]
                elif target_ext == "wav":
                    codec_args = ["-c:a", "pcm_s16le"]
                else:
                    codec_args = ["-c:a", "libmp3lame", "-q:a", "2"]
                norm_files: List[str] = []
                for idx, sp in enumerate(valid_clips, start=1):
                    part_out = os.path.join(work_dir, f".ytdlp_cnorm_{idx:04d}.{target_ext}")
                    cleanup_paths.append(part_out)
                    norm_cmd = [
                        ffmpeg_exe, "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
                        "-i", sp, "-vn", "-ar", "48000", "-ac", "2",
                        *codec_args, part_out,
                    ]
                    rc, stopped, last_err = _run_concat_ffmpeg_step(job_id, my_token, norm_cmd, env)
                    if stopped:
                        return stopped, f"Clip merge {stopped}."
                    if rc != 0 or not os.path.isfile(part_out) or os.path.getsize(part_out) <= 0:
                        rc = rc or 1
                        break
                    norm_files.append(part_out)
                if rc == 0 and len(norm_files) == len(valid_clips):
                    norm_list = os.path.join(work_dir, "concat_clips_norm.txt")
                    cleanup_paths.append(norm_list)
                    _write_concat_list(norm_list, norm_files)
                    rc, stopped, last_err = _run_concat_ffmpeg_step(
                        job_id,
                        my_token,
                        [
                            ffmpeg_exe, "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
                            "-f", "concat", "-safe", "0", "-i", norm_list,
                            "-vn", "-c:a", "copy",
                            *(["-movflags", "+faststart"] if target_ext == "m4a" else []),
                            temp_merged,
                        ],
                        env,
                    )
                    if stopped:
                        return stopped, f"Clip merge {stopped}."
        else:
            v_sigs = [p.get("video") for p in probes] if probes else []
            a_sigs = [p.get("audio") for p in probes] if probes else []
            if probes:
                can_fast = (
                    all(v is not None for v in v_sigs)
                    and len(set(v_sigs)) == 1
                    and len(set(a_sigs)) == 1
                    and all(sp.lower().endswith(".mp4") for sp in valid_clips)
                    and (
                        sys.platform != "darwin"
                        or (
                            all(
                                v[0] in ("h264", "hevc") and p.get("video_qt_ok", True)
                                for p, v in zip(probes, v_sigs)
                            )
                            and all(a is None or a[0] in QUICKTIME_COMPAT_AUDIO_CODECS for a in a_sigs)
                        )
                    )
                )
            else:
                can_fast = all(sp.lower().endswith(".mp4") for sp in valid_clips)

            if can_fast:
                list_txt = os.path.join(work_dir, "concat_clips.txt")
                cleanup_paths.append(list_txt)
                _write_concat_list(list_txt, valid_clips)
                fast_cmd = [
                    ffmpeg_exe, "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
                    "-f", "concat", "-safe", "0", "-i", list_txt,
                    "-map", "0:V:0?", "-map", "0:a:0?",
                    "-c", "copy", "-movflags", "+faststart", temp_merged,
                ]
                rc, stopped, last_err = _run_concat_ffmpeg_step(job_id, my_token, fast_cmd, env)
                if stopped:
                    return stopped, f"Clip merge {stopped}."
                if rc != 0 or not os.path.isfile(temp_merged) or os.path.getsize(temp_merged) <= 0:
                    rc = -1
                    try:
                        if os.path.exists(temp_merged):
                            os.remove(temp_merged)
                    except OSError:
                        pass

            if rc != 0:
                max_h_cap = 720 if preset_val in ("720p", "clip_gif") else 1080
                dims = [(v[1], v[2]) for v in v_sigs if v and v[1] > 0 and v[2] > 0]
                if dims:
                    raw_w = max(w for w, _ in dims)
                    raw_h = max(h for _, h in dims)
                    if raw_h > max_h_cap:
                        raw_w = int(round(raw_w * (max_h_cap / raw_h)))
                        raw_h = max_h_cap
                    tgt_w = max(2, raw_w - (raw_w % 2))
                    tgt_h = max(2, raw_h - (raw_h % 2))
                else:
                    tgt_w, tgt_h = (1280, 720) if preset_val in ("720p", "clip_gif") else (1920, 1080)

                first_meta = _probe_media_streams(valid_clips[0], ffmpeg_exe) if probe_bin else {}
                tgt_fps = _snap_cfr_fps(first_meta.get("avg_fps"), first_meta.get("r_fps")) or "30"
                vf_expr = (
                    f"scale={tgt_w}:{tgt_h}:force_original_aspect_ratio=decrease,"
                    f"pad={tgt_w}:{tgt_h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={tgt_fps}"
                )
                any_has_audio = (not probes) or any(p.get("audio") is not None for p in probes)
                cand_encoders = [*_get_hw_h264_encoder_candidates(ffmpeg_exe, env=env), "libx264"]
                enc_cursor = 0

                def _build_clip_norm_cmd(v_enc: str, in_path: str, out_ts: str, clip_has_aud: bool) -> List[str]:
                    seg_vf = f"{vf_expr},format=nv12,hwupload" if v_enc == "h264_vaapi" else vf_expr
                    v_args = _hw_h264_codec_args(v_enc)
                    dev_args = _vaapi_input_args(v_enc)
                    if not any_has_audio:
                        return [
                            ffmpeg_exe, "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
                            *dev_args, "-i", in_path,
                            "-vf", seg_vf, "-map", "0:V:0", "-an",
                            *v_args, "-f", "mpegts", out_ts,
                        ]
                    if clip_has_aud:
                        return [
                            ffmpeg_exe, "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
                            *dev_args, "-i", in_path,
                            "-vf", seg_vf, "-map", "0:V:0", "-map", "0:a:0?",
                            *v_args,
                            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                            "-f", "mpegts", out_ts,
                        ]
                    return [
                        ffmpeg_exe, "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
                        *dev_args, "-i", in_path,
                        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                        "-shortest", "-vf", seg_vf, "-map", "0:V:0", "-map", "1:a:0",
                        *v_args,
                        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                        "-f", "mpegts", out_ts,
                    ]

                norm_files = []
                probe_iter = probes if probes else [{} for _ in valid_clips]
                for idx, (sp, prb) in enumerate(zip(valid_clips, probe_iter), start=1):
                    part_out = os.path.join(work_dir, f".ytdlp_cnorm_{idx:04d}.ts")
                    cleanup_paths.append(part_out)
                    clip_has_aud = (not probes) or (prb.get("audio") is not None)
                    while enc_cursor < len(cand_encoders):
                        enc_try = cand_encoders[enc_cursor]
                        rc, stopped, last_err = _run_concat_ffmpeg_step(
                            job_id,
                            my_token,
                            _build_clip_norm_cmd(enc_try, sp, part_out, clip_has_aud),
                            env,
                        )
                        if stopped:
                            return stopped, f"Clip merge {stopped}."
                        if rc == 0 and os.path.isfile(part_out) and os.path.getsize(part_out) > 0:
                            break
                        if enc_try == "libx264":
                            break
                        try:
                            if os.path.exists(part_out):
                                os.remove(part_out)
                        except OSError:
                            pass
                        enc_cursor += 1
                        log(f"job {job_id} clip concat HW encoder {enc_try} failed, falling back to {cand_encoders[enc_cursor]}")
                    if rc != 0 or not os.path.isfile(part_out) or os.path.getsize(part_out) <= 0:
                        rc = rc or 1
                        break
                    norm_files.append(part_out)
                if rc == 0 and len(norm_files) == len(valid_clips):
                    norm_list = os.path.join(work_dir, "concat_clips_norm.txt")
                    cleanup_paths.append(norm_list)
                    _write_concat_list(norm_list, norm_files)
                    mux_cmd = [
                        ffmpeg_exe, "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
                        "-f", "concat", "-safe", "0", "-i", norm_list,
                        "-c", "copy",
                        *(["-bsf:a", "aac_adtstoasc"] if any_has_audio else []),
                        "-movflags", "+faststart", temp_merged,
                    ]
                    rc, stopped, last_err = _run_concat_ffmpeg_step(job_id, my_token, mux_cmd, env)
                    if stopped:
                        return stopped, f"Clip merge {stopped}."

        with STATE_LOCK:
            stopped = _job_stop_reason(job_id, my_token)
        if stopped:
            return stopped, f"Clip merge {stopped}."
        if rc != 0 or not os.path.isfile(temp_merged) or os.path.getsize(temp_merged) <= 0:
            return "error", last_err or f"Ghép các đoạn highlight thất bại (mã {rc})."

        _apply_default_output_mode(temp_merged)
        os.replace(temp_merged, merged_out)
        if not os.path.isfile(merged_out) or os.path.getsize(merged_out) <= 0:
            return "error", "Tệp highlight sau khi ghép bị rỗng."

        real_merged = os.path.realpath(merged_out)
        for cp in valid_clips:
            try:
                real_cp = os.path.realpath(cp)
                if real_cp != real_merged and _is_within_dir(real_cp, work_dir) and os.path.isfile(real_cp):
                    os.remove(real_cp)
            except OSError:
                pass

        with STATE_LOCK:
            jref = JOBS.get(job_id) if job_id in JOBS else job
            if jref is not None:
                jref["final_file"] = merged_out
                jref["filename"] = os.path.basename(merged_out)
                jref["merged_clip_stage_source"] = merged_out
                jref["staged_clip_files"] = []
                _bump_rev(jref)
            if job is not None and job is not jref:
                job["final_file"] = merged_out
                job["filename"] = os.path.basename(merged_out)
                job["merged_clip_stage_source"] = merged_out
                job["staged_clip_files"] = []
        save_jobs()
        return "ok", merged_out
    finally:
        for tmp_p in cleanup_paths:
            try:
                if tmp_p and os.path.exists(tmp_p):
                    os.remove(tmp_p)
            except OSError:
                pass


def _merge_worker(job_id: str, worker_token: str) -> None:
    """Concatenate completed playlist/batch files in order and optionally delete source files."""
    work_dir: Optional[str] = None
    final_status: Optional[str] = None
    was_removed = False
    keep_speed_stage = False
    if not _try_acquire_live_job_lock(job_id):
        with STATE_LOCK:
            RUNNING_JOB_IDS.discard(job_id)
            if WORKER_TOKENS.get(job_id) == worker_token:
                WORKER_TOKENS.pop(job_id, None)
        return
    _sync_job_from_disk_locked(job_id)
    try:
        tools = discover_tools()
        env = build_subprocess_env(tools)
        ffmpeg_exe = tools.get("ffmpeg")
        ffprobe_exe = tools.get("ffprobe")
        sources: List[tuple[str, str, str]] = []
        with STATE_LOCK:
            job = JOBS.get(job_id)
            if not job or job_id in REMOVED_JOBS:
                was_removed = True
                return
            if job_id in CANCELLED_JOBS or job.get("status") == "cancelled":
                final_status = "cancelled"
                return
            params = dict(job.get("params") or {})
            playback_speed = params.get("playback_speed")
            force_cfr = _to_bool(params.get("force_cfr", SETTINGS.get("force_cfr", False)))
            loudnorm_lufs = _to_bool(params.get("loudnorm_lufs", SETTINGS.get("loudnorm_lufs", False)), False)
            trim_silence = _to_bool(params.get("trim_silence", SETTINGS.get("trim_silence", False)), False)
            saved_speed_sources = job.get("speed_stage_sources")
            child_ids = list(params.get("child_job_ids") or [])
            delete_sources = bool(params.get("delete_sources", True))
            merge_preset = params.get("merge_preset") or "best_mp4"
            merge_title = (params.get("merge_title") or "Playlist_Merged").strip() or "Playlist_Merged"
            policy = params.get("conflict_policy") or SETTINGS.get("conflict_policy") or "rename"
            target_dir = safe_download_dir(
                params.get("target_dir")
                or job.get("download_dir")
                or _resolve_target_dir(
                    is_audio=(merge_preset in AUDIO_PRESETS),
                    explicit_dir=None,
                    source_url=params.get("page_url") or job.get("url"),
                )
            )
            allow_partial = bool(params.get("allow_partial_merge", False))
            missing_items: List[str] = []
            for cid in child_ids:
                cj = JOBS.get(cid)
                if not cj:
                    missing_items.append(cid)
                    continue
                if cj.get("status") == "cancelled":
                    continue
                if cj.get("status") != "completed":
                    missing_items.append(cid)
                    continue
                fpath = cj.get("final_file")
                if isinstance(fpath, str) and os.path.isfile(fpath) and os.path.getsize(fpath) > 0:
                    c_dir = safe_download_dir(cj.get("download_dir") or target_dir)
                    sources.append((cid, os.path.abspath(fpath), c_dir))
                else:
                    missing_items.append(cid)

            if not ffmpeg_exe:
                raise RuntimeError("Thiếu công cụ ffmpeg để ghép nối tệp.")
            if missing_items and not allow_partial:
                raise RuntimeError(
                    f"Thiếu {len(missing_items)} tệp nguồn trong danh sách — tạm dừng ghép nối để giữ nguyên các file đã tải."
                )
            if not sources:
                raise RuntimeError("Không có tệp hợp lệ nào để ghép nối.")

            work_dir = os.path.join(target_dir, f".ytdlp_merge_{job_id}")
            os.makedirs(work_dir, exist_ok=True)
            job["stage_dir"] = work_dir
            job["download_dir"] = target_dir
            job["status"] = "running"
            job["stage"] = "merging"
            job["engine"] = "ffmpeg (ghép nối)"
            job["progress"] = 80.0
            job["speed"] = ""
            job["eta"] = ""
            job["error"] = None
            _set_job_status(job, f"Đang chuẩn bị ghép nối {len(sources)} tệp...", "merge_preparing", count=len(sources))
            _bump_rev(job)
            start_snap = dict(job)
        _emit_job(start_snap)

        raw_paths = [sp for _, sp, _ in sources]
        probes_pre = [_probe_concat_streams(ffprobe_exe, sp) for sp in raw_paths]
        is_audio_merge = merge_preset in AUDIO_PRESETS
        if not is_audio_merge:
            audio_exts = (".mp3", ".m4a", ".aac", ".flac", ".ogg", ".wav", ".opus")
            if all(sp.lower().endswith(audio_exts) for _, sp, _ in sources) or (
                probes_pre and all(p.get("video") is None and p.get("audio") is not None for p in probes_pre)
            ):
                is_audio_merge = True

        if is_audio_merge:
            target_ext = "m4a" if merge_preset == "audio_m4a" else ("wav" if merge_preset == "audio_wav" else "mp3")
        else:
            target_ext = "mp4"
        safe_stem = sanitize_filename(merge_title, strip_non_bmp=True)
        staged_out = os.path.join(work_dir, f"{safe_stem}.{target_ext}")
        rc = -1
        resume_speed = (
            playback_speed and saved_speed_sources == [staged_out]
            and (os.path.isfile(staged_out) or os.path.isfile(_speed_output_path(staged_out, playback_speed)))
        )
        probes = [] if resume_speed else probes_pre
        if resume_speed:
            rc = 0
        elif is_audio_merge:
            expected_codec = "aac" if target_ext == "m4a" else ("pcm_s16le" if target_ext == "wav" else "mp3")
            audio_sigs = [p.get("audio") for p in probes]
            can_fast = (
                len(raw_paths) == 1
                or (
                    all(s is not None and s[0] == expected_codec for s in audio_sigs)
                    and len(set(audio_sigs)) == 1
                )
            )
            if can_fast and all(sp.lower().endswith(f".{target_ext}") for sp in raw_paths):
                list_txt = os.path.join(work_dir, "concat_raw.txt")
                _write_concat_list(list_txt, raw_paths)
                fast_cmd = [
                    ffmpeg_exe, "-y", "-f", "concat", "-safe", "0", "-i", list_txt,
                    "-vn", "-c:a", "copy", staged_out,
                ]
                rc = _run_ffmpeg_step(job_id, fast_cmd, env)
                if rc != 0 and os.path.isfile(staged_out):
                    try:
                        os.remove(staged_out)
                    except OSError:
                        pass

            if rc != 0:
                norm_files: List[str] = []
                if target_ext == "m4a":
                    codec_args = ["-c:a", "aac", "-b:a", "192k"]
                elif target_ext == "wav":
                    codec_args = ["-c:a", "pcm_s16le"]
                else:
                    codec_args = ["-c:a", "libmp3lame", "-q:a", "2"]
                for idx, sp in enumerate(raw_paths, start=1):
                    with STATE_LOCK:
                        if job_id in CANCELLED_JOBS or job_id in PAUSED_JOBS or job_id in REMOVED_JOBS:
                            rc = 1
                            break
                        jref = JOBS.get(job_id)
                        if jref:
                            jref["progress"] = round(80.0 + ((idx - 1) / max(1, len(raw_paths))) * 15.0, 1)
                            _set_job_status(jref, f"Đang chuẩn hoá âm thanh {idx}/{len(raw_paths)}...", "merge_norm_audio", idx=idx, total=len(raw_paths))
                            _bump_rev(jref)
                            psnap = dict(jref)
                        else:
                            psnap = None
                    if psnap:
                        _emit_job(psnap)
                    part_out = os.path.join(work_dir, f"norm_{idx:04d}.{target_ext}")
                    norm_cmd = [
                        ffmpeg_exe, "-y", "-i", sp, "-vn", "-ar", "48000", "-ac", "2",
                        *codec_args, part_out,
                    ]
                    rc = _run_ffmpeg_step(job_id, norm_cmd, env)
                    if rc != 0 or not os.path.isfile(part_out):
                        rc = rc or 1
                        break
                    norm_files.append(part_out)
                if rc == 0 and norm_files:
                    list_txt = os.path.join(work_dir, "concat_norm.txt")
                    _write_concat_list(list_txt, norm_files)
                    rc = _run_ffmpeg_step(
                        job_id,
                        [ffmpeg_exe, "-y", "-f", "concat", "-safe", "0", "-i", list_txt, "-c:a", "copy", staged_out],
                        env,
                    )
        else:
            v_sigs = [p.get("video") for p in probes]
            a_sigs = [p.get("audio") for p in probes]
            can_fast = (
                all(v is not None for v in v_sigs)
                and len(set(v_sigs)) == 1
                and len(set(a_sigs)) == 1
                and all(sp.lower().endswith(".mp4") for sp in raw_paths)
                and (
                    sys.platform != "darwin"
                    or (
                        all(
                            v[0] in ("h264", "hevc") and p.get("video_qt_ok", True)
                            for p, v in zip(probes, v_sigs)
                        )
                        and all(a is None or a[0] in QUICKTIME_COMPAT_AUDIO_CODECS for a in a_sigs)
                    )
                )
            )
            if can_fast:
                list_txt = os.path.join(work_dir, "concat_raw.txt")
                _write_concat_list(list_txt, raw_paths)
                fast_cmd = [
                    ffmpeg_exe, "-y", "-f", "concat", "-safe", "0", "-i", list_txt,
                    "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-movflags", "+faststart", staged_out,
                ]
                rc = _run_ffmpeg_step(job_id, fast_cmd, env)
                if rc != 0 and os.path.isfile(staged_out):
                    try:
                        os.remove(staged_out)
                    except OSError:
                        pass

            if rc != 0:
                max_h_cap = 720 if merge_preset == "720p" else 1080
                dims = [(v[1], v[2]) for v in v_sigs if v and v[1] > 0 and v[2] > 0]
                if dims:
                    raw_w = max(w for w, _ in dims)
                    raw_h = max(h for _, h in dims)
                    if raw_h > max_h_cap:
                        raw_w = int(round(raw_w * (max_h_cap / raw_h)))
                        raw_h = max_h_cap
                    tgt_w = max(2, raw_w - (raw_w % 2))
                    tgt_h = max(2, raw_h - (raw_h % 2))
                else:
                    tgt_w, tgt_h = (1280, 720) if merge_preset == "720p" else (1920, 1080)

                vf_expr = (
                    f"scale={tgt_w}:{tgt_h}:force_original_aspect_ratio=decrease,"
                    f"pad={tgt_w}:{tgt_h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30"
                )
                hw_cands = _get_hw_h264_encoder_candidates(ffmpeg_exe, env=env)
                cand_encoders = [*hw_cands, "libx264"]
                enc_cursor = 0

                def _build_merge_norm_cmd(v_enc: str, in_path: str, out_ts: str, with_audio: bool) -> List[str]:
                    seg_vf = f"{vf_expr},format=nv12,hwupload" if v_enc == "h264_vaapi" else vf_expr
                    v_args = _hw_h264_codec_args(v_enc)
                    dev_args = _vaapi_input_args(v_enc)
                    if with_audio:
                        return [
                            ffmpeg_exe, "-y", *dev_args, "-i", in_path,
                            "-vf", seg_vf, "-map", "0:V:0", "-map", "0:a:0",
                            *v_args,
                            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                            "-f", "mpegts", out_ts,
                        ]
                    return [
                        ffmpeg_exe, "-y", *dev_args, "-i", in_path,
                        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                        "-shortest", "-vf", seg_vf, "-map", "0:V:0", "-map", "1:a:0",
                        *v_args,
                        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                        "-f", "mpegts", out_ts,
                    ]

                norm_files = []
                for idx, (sp, prb) in enumerate(zip(raw_paths, probes), start=1):
                    with STATE_LOCK:
                        if job_id in CANCELLED_JOBS or job_id in PAUSED_JOBS or job_id in REMOVED_JOBS:
                            rc = 1
                            break
                        jref = JOBS.get(job_id)
                        if jref:
                            jref["progress"] = round(80.0 + ((idx - 1) / max(1, len(raw_paths))) * 15.0, 1)
                            _set_job_status(jref, f"Đang chuẩn hoá video {idx}/{len(raw_paths)}...", "merge_norm_video", idx=idx, total=len(raw_paths))
                            _bump_rev(jref)
                            psnap = dict(jref)
                        else:
                            psnap = None
                    if psnap:
                        _emit_job(psnap)
                    part_out = os.path.join(work_dir, f"norm_{idx:04d}.ts")
                    has_aud = prb.get("audio") is not None
                    while enc_cursor < len(cand_encoders):
                        enc_try = cand_encoders[enc_cursor]
                        rc = _run_ffmpeg_step(job_id, _build_merge_norm_cmd(enc_try, sp, part_out, has_aud), env)
                        with STATE_LOCK:
                            seg_stopped = job_id in CANCELLED_JOBS or job_id in PAUSED_JOBS or job_id in REMOVED_JOBS
                        if rc == 0 and os.path.isfile(part_out) and os.path.getsize(part_out) > 0:
                            break
                        if enc_try == "libx264" or seg_stopped:
                            break
                        try:
                            if os.path.exists(part_out):
                                os.remove(part_out)
                        except OSError:
                            pass
                        enc_cursor += 1
                        next_enc = cand_encoders[enc_cursor]
                        log(f"merge job {job_id} HW encoder {enc_try} failed (rc={rc}), falling back to {next_enc}")
                    if rc != 0 or not os.path.isfile(part_out) or os.path.getsize(part_out) == 0:
                        rc = rc or 1
                        break
                    norm_files.append(part_out)
                if rc == 0 and norm_files:
                    list_txt = os.path.join(work_dir, "concat_norm.txt")
                    _write_concat_list(list_txt, norm_files)
                    rc = _run_ffmpeg_step(
                        job_id,
                        [
                            ffmpeg_exe, "-y", "-f", "concat", "-safe", "0", "-i", list_txt,
                            "-c", "copy", "-bsf:a", "aac_adtstoasc", "-movflags", "+faststart", staged_out,
                        ],
                        env,
                    )

        speed_result = None
        speed_error = None
        if playback_speed and rc == 0 and (resume_speed or os.path.isfile(staged_out)):
            speed_result, speed_output = _speed_staged_media(
                job,
                job_id,
                worker_token,
                ffmpeg_exe,
                work_dir,
                [staged_out],
                playback_speed,
                force_cfr=force_cfr,
            )
            if speed_result == "ok":
                staged_out = speed_output
            elif speed_result == "error":
                rc, speed_error = 1, _redact_text_urls(speed_output)
        if (loudnorm_lufs or trim_silence) and rc == 0 and os.path.isfile(staged_out) and speed_result not in ("paused", "cancelled", "removed"):
            with STATE_LOCK:
                children_did_ap = bool(sources) and all(
                    (JOBS.get(cid) or {}).get("params", {}).get("loudnorm_lufs") == loudnorm_lufs
                    and (JOBS.get(cid) or {}).get("params", {}).get("trim_silence") == trim_silence
                    for cid, _, _ in sources
                )
            if not children_did_ap:
                ap_res, ap_err = _apply_audio_postprocess_batch(
                    job,
                    job_id,
                    worker_token,
                    ffmpeg_exe,
                    work_dir,
                    [staged_out],
                    loudnorm_lufs=loudnorm_lufs,
                    trim_silence=trim_silence,
                    env=env,
                )
                if ap_res in ("paused", "cancelled", "removed"):
                    speed_result = ap_res
                elif ap_res == "error":
                    rc, speed_error = 1, _redact_text_urls(ap_err)
        if not playback_speed and force_cfr and not is_audio_merge and rc == 0 and os.path.isfile(staged_out) and speed_result not in ("paused", "cancelled", "removed"):
            compat_res, compat_err = _ensure_quicktime_mp4_compat_batch(
                job, job_id, worker_token, ffmpeg_exe, work_dir, [staged_out], env=env, force_cfr=True
            )
            if compat_res in ("paused", "cancelled", "removed"):
                speed_result = compat_res
            elif compat_res == "error":
                rc, speed_error = 1, _redact_text_urls(compat_err)

        emit_snap = None
        child_emit_snaps: List[Dict[str, Any]] = []
        with STATE_LOCK:
            job = JOBS.get(job_id)
            stop_reason = _job_stop_reason(job_id, worker_token) or speed_result
            if not job or stop_reason == "removed":
                was_removed = True
                return
            if stop_reason == "paused":
                job["status"] = "paused"
                job["stage"] = "paused"
                pct_val = f"{float(job.get('progress') or 0):.1f}"
                _set_job_status(job, f"Đã tạm dừng ghép nối ({pct_val}%)", "paused", pct=pct_val)
                final_status = "paused"
                keep_speed_stage = bool(job.get("speed_stage_sources"))
            elif stop_reason == "cancelled":
                job["status"] = "cancelled"
                job["stage"] = "cancelled"
                job["progress"] = 0.0
                _set_job_status(job, "Đã hủy ghép nối.", "cancelled")
                final_status = "cancelled"
            elif rc == 0 and os.path.isfile(staged_out) and os.path.getsize(staged_out) > 0:
                moved_path, created_merged = _move_with_policy_detail(staged_out, target_dir, policy)
                actually_moved = (
                    bool(created_merged)
                    and (not os.path.exists(staged_out))
                    and os.path.isfile(moved_path)
                    and os.path.getsize(moved_path) > 0
                )
                if actually_moved:
                    deleted_count = 0
                    if delete_sources:
                        real_out = os.path.realpath(moved_path)
                        seen_src = set()
                        for cid, sp, c_dir in sources:
                            real_src = os.path.realpath(sp)
                            if real_src == real_out or real_src in seen_src:
                                continue
                            seen_src.add(real_src)
                            cj = JOBS.get(cid)
                            if cj and cj.get("created_output") is False:
                                continue
                            if _is_within_dir(real_src, c_dir) or _is_within_dir(real_src, target_dir):
                                try:
                                    if os.path.isfile(real_src):
                                        os.remove(real_src)
                                        deleted_count += 1
                                except OSError:
                                    pass
                                cj = JOBS.get(cid)
                                if cj:
                                    cj["final_file"] = moved_path
                                    cj["filename"] = os.path.basename(moved_path)
                                    _set_job_status(cj, "Đã ghép nối & xoá file lẻ", "merged_source_deleted")
                                    _bump_rev(cj)
                                    child_emit_snaps.append(dict(cj))
                    job["status"] = "completed"
                    job["stage"] = "done"
                    job["progress"] = 100.0
                    job["speed"] = ""
                    job["eta"] = ""
                    job["final_file"] = moved_path
                    job["filename"] = os.path.basename(moved_path)
                    job["file_size"] = os.path.getsize(moved_path)
                    job["stage_dir"] = None
                    job.pop("speed_stage_sources", None)
                    job.pop("ai_subs_stage_done", None)
                    job.pop("audio_trim_shift_sec", None)
                    job.pop("audio_trim_shifts", None)
                    if delete_sources:
                        _set_job_status(
                            job,
                            f"Đã ghép xong {len(sources)} tệp & xoá {deleted_count} file lẻ!",
                            "merge_done_deleted",
                            count=len(sources),
                            deleted=deleted_count,
                        )
                    else:
                        _set_job_status(job, f"Đã ghép nối xong {len(sources)} tệp!", "merge_done", count=len(sources))
                    job["finished_at"] = time.time()
                    final_status = "completed"
                elif os.path.exists(staged_out):
                    job["status"] = "failed"
                    job["stage"] = "error"
                    job["error"] = (
                        f"Tệp đích '{os.path.basename(moved_path)}' đã tồn tại (chính sách Bỏ qua) — giữ nguyên các file lẻ."
                    )
                    _set_job_status(job, "Bỏ qua do trùng tên tệp đích — giữ nguyên file lẻ.", "merge_skip_exists")
                    job["finished_at"] = time.time()
                    final_status = "failed"
                else:
                    job["status"] = "failed"
                    job["stage"] = "error"
                    job["error"] = "Không lưu được tệp sau khi ghép nối."
                    _set_job_status(job, "Lỗi: Không lưu được tệp sau khi ghép nối.", "failed_merge_save")
                    job["finished_at"] = time.time()
                    final_status = "failed"
            elif speed_error:
                job["status"] = "failed"
                job["stage"] = "error"
                job["speed"] = ""
                job["eta"] = ""
                job["error"] = speed_error
                _set_job_status(job, f"Lỗi: {speed_error[:120]}", "failed", err=speed_error[:120])
                job["finished_at"] = time.time()
                final_status = "failed"
            else:
                job["status"] = "failed"
                job["stage"] = "error"
                job["error"] = f"Ghép nối ffmpeg thất bại (mã {rc}). Các file lẻ được giữ nguyên."
                _set_job_status(job, f"Lỗi ghép nối (mã {rc}) — giữ nguyên file lẻ.", "failed_merge_rc", rc=rc)
                job["finished_at"] = time.time()
                final_status = "failed"
            if not keep_speed_stage:
                job.pop("speed_stage_sources", None)
                job.pop("ai_subs_stage_done", None)
                job.pop("audio_trim_shift_sec", None)
                job.pop("audio_trim_shifts", None)
            _bump_rev(job)
            emit_snap = dict(job)
        save_jobs()
        for csnap in child_emit_snaps:
            _emit_job(csnap)
        if emit_snap:
            _emit_job(emit_snap)
    except Exception as exc:
        log(f"merge job {job_id} exception: {exc}")
        err_snap = None
        with STATE_LOCK:
            job = JOBS.get(job_id)
            if job and job_id not in REMOVED_JOBS:
                job["status"] = "failed"
                job["stage"] = "error"
                job["error"] = _redact_text_urls(str(exc))
                safe_exc = job["error"][:120]
                _set_job_status(job, f"Lỗi ghép nối: {safe_exc}", "failed", err=safe_exc)
                job["finished_at"] = time.time()
                _bump_rev(job)
                final_status = "failed"
                err_snap = dict(job)
        save_jobs()
        if err_snap:
            _emit_job(err_snap)
    finally:
        if not keep_speed_stage and work_dir and os.path.isdir(work_dir):
            shutil.rmtree(work_dir, ignore_errors=True)
        _release_live_job_lock(job_id)
        with STATE_LOCK:
            owns_slot = WORKER_TOKENS.get(job_id) in (None, worker_token)
            if owns_slot:
                CANCELLED_JOBS.discard(job_id)
                PAUSED_JOBS.discard(job_id)
                REMOVED_JOBS.discard(job_id)
                LIVE_STOPPING_JOBS.discard(job_id)
                LIVE_SIGNALED_PROCS.pop(job_id, None)
                ACTIVE_PROCS.pop(job_id, None)
                RUNNING_JOB_IDS.discard(job_id)
                WORKER_TOKENS.pop(job_id, None)
        _schedule_queue()


def _check_merge_group(group_id: str) -> None:
    """Update waiting merge job progress and launch _merge_worker once all batch items settle."""
    if not group_id:
        return
    emit_snap = None
    start_merge: Optional[tuple[str, str]] = None
    with STATE_LOCK:
        merge_job = next(
            (
                j for j in JOBS.values()
                if (j.get("params") or {}).get("is_merge_job")
                and (j.get("params") or {}).get("merge_group_id") == group_id
            ),
            None,
        )
        if not merge_job:
            return
        mid = merge_job["id"]
        if mid in RUNNING_JOB_IDS or merge_job.get("status") in ("completed", "cancelled"):
            return
        if merge_job.get("status") == "paused" and merge_job.get("stage") != "waiting_batch_error":
            return
        child_ids = list((merge_job.get("params") or {}).get("child_job_ids") or [])
        total = len(child_ids)
        done = 0
        active = 0
        failed = 0
        for cid in child_ids:
            cj = JOBS.get(cid)
            if not cj:
                failed += 1
                continue
            st = cj.get("status")
            if st == "completed" and cj.get("final_file") and os.path.isfile(cj["final_file"]):
                done += 1
            elif st in ("queued", "running", "paused"):
                active += 1
            elif st == "cancelled":
                continue
            else:
                failed += 1
        if active > 0:
            merge_job["status"] = "queued"
            merge_job["stage"] = "waiting_batch"
            merge_job["progress"] = round((done / max(1, total)) * 80.0, 1)
            _set_job_status(merge_job, f"Đang chờ tải xong {done}/{total} mục để ghép nối...", "waiting_batch", done=done, total=total)
            _bump_rev(merge_job)
            emit_snap = dict(merge_job)
        elif done == 0:
            merge_job["status"] = "failed"
            merge_job["stage"] = "error"
            merge_job["error"] = "Không có tệp nào tải thành công để ghép nối."
            _set_job_status(merge_job, "Lỗi: Không có tệp nào tải thành công để ghép nối.", "failed", err="Không có tệp để ghép")
            merge_job["finished_at"] = time.time()
            _bump_rev(merge_job)
            emit_snap = dict(merge_job)
        elif failed > 0:
            merge_job["status"] = "paused"
            merge_job["stage"] = "waiting_batch_error"
            merge_job["progress"] = round((done / max(1, total)) * 80.0, 1)
            _set_job_status(
                merge_job,
                f"Có {failed}/{total} mục lỗi/thiếu — thử lại mục lỗi hoặc bấm Tiếp tục để ghép {done} mục xong.",
                "waiting_batch_error",
                failed=failed,
                total=total,
                done=done,
            )
            _bump_rev(merge_job)
            emit_snap = dict(merge_job)
        else:
            token = uuid.uuid4().hex
            RUNNING_JOB_IDS.add(mid)
            WORKER_TOKENS[mid] = token
            PAUSED_JOBS.discard(mid)
            CANCELLED_JOBS.discard(mid)
            merge_job["status"] = "queued"
            merge_job["error"] = None
            merge_job["progress"] = 80.0
            merge_job["stage"] = "merging"
            _set_job_status(merge_job, f"Đã tải xong {done}/{total} mục — đang khởi tạo ghép nối...", "merge_preparing", count=done)
            _bump_rev(merge_job)
            emit_snap = dict(merge_job)
            start_merge = (mid, token)
    if emit_snap:
        save_jobs()
        _emit_job(emit_snap)
    if start_merge:
        t = threading.Thread(target=_merge_worker, args=start_merge, daemon=True)
        t.start()


def handle_start_batch(params: Dict[str, Any]) -> Dict[str, Any]:
    raw_items = params.get("items") or []
    if not isinstance(raw_items, list) or not raw_items:
        raise ValueError("Danh sách liên kết trống.")
    playback_speed = _normalize_playback_speed(params.get("playback_speed"))
    created: List[Dict[str, Any]] = []
    created_ids: List[str] = []
    skipped = 0
    batch_slice = raw_items[:200]
    skipped = max(0, len(raw_items) - len(batch_slice))
    cookies_txt = params.get("cookies_txt")
    merge_playlist = bool(params.get("merge_playlist", False))
    number_playlist = bool(params.get("number_playlist", not merge_playlist))
    delete_sources_after_merge = bool(params.get("delete_sources_after_merge", True))
    group_id = uuid.uuid4().hex[:8] if merge_playlist else None
    preset = params.get("preset") or SETTINGS.get("default_preset") or "best_mp4"
    pad_width = 3 if len(batch_slice) >= 100 else 2

    default_referer = _optional_valid_url(params.get("referer"))
    batch_page_url = _optional_valid_url(params.get("page_url")) or _optional_valid_url(params.get("playlist_url")) or default_referer
    valid_entries: List[tuple[int, str, str, Optional[str], Optional[str], bool]] = []
    for idx, entry in enumerate(batch_slice, start=1):
        if isinstance(entry, str):
            item_url, item_title, item_cookies, item_referer, item_use_title = entry, "", cookies_txt, default_referer, False
        elif isinstance(entry, dict):
            item_url = entry.get("url") or ""
            item_title = entry.get("title") or ""
            item_cookies = entry.get("cookies_txt") if isinstance(entry.get("cookies_txt"), str) else cookies_txt
            item_referer = _optional_valid_url(entry.get("referer")) or default_referer
            item_use_title = bool(entry.get("use_title_filename", False))
        else:
            skipped += 1
            continue
        try:
            clean_url = validate_url(item_url)
            valid_entries.append((idx, clean_url, item_title, item_cookies, item_referer, item_use_title))
        except Exception:
            skipped += 1

    effective_merge = merge_playlist and preset != "clip_gif" and len(valid_entries) >= 2
    effective_group_id = group_id if effective_merge else None
    effective_number = number_playlist and not effective_merge
    pad_width = 3 if len(batch_slice) >= 100 else 2
    batch_force_cfr = _to_bool(params.get("force_cfr", SETTINGS.get("force_cfr", False)))
    batch_loudnorm = _to_bool(params.get("loudnorm_lufs", SETTINGS.get("loudnorm_lufs", False)), False)
    batch_trim_silence = _to_bool(params.get("trim_silence", SETTINGS.get("trim_silence", False)), False)
    batch_auto_ai_subs = _to_bool(params.get("auto_ai_subs", SETTINGS.get("auto_ai_subs", False)), False)
    raw_batch_w_model = str(params.get("whisper_model") or SETTINGS.get("whisper_model") or "small").strip()
    batch_w_model = raw_batch_w_model if raw_batch_w_model in VALID_WHISPER_MODELS else "small"
    batch_w_lang = _sanitize_whisper_lang(params.get("whisper_lang", SETTINGS.get("whisper_lang", "auto")), strict=False)

    for idx, item_url, item_title, item_cookies, item_referer, item_use_title in valid_entries:
        try:
            job_params = {
                "url": item_url,
                "title": item_title,
                "preset": preset,
                "download_dir": params.get("download_dir"),
                "cookies_txt": item_cookies,
                "batch_group_id": effective_group_id,
                "batch_index": idx,
                "force_cfr": batch_force_cfr,
                "loudnorm_lufs": batch_loudnorm,
                "trim_silence": batch_trim_silence,
                "auto_ai_subs": batch_auto_ai_subs,
                "whisper_model": batch_w_model,
                "whisper_lang": batch_w_lang,
            }
            if item_referer:
                job_params["referer"] = item_referer
            if batch_page_url:
                job_params["page_url"] = batch_page_url
            if item_use_title:
                job_params["use_title_filename"] = True
            if effective_number:
                job_params["filename_prefix"] = f"{idx:0{pad_width}d} - "
            if not effective_merge and playback_speed is not None:
                job_params["playback_speed"] = playback_speed
            job = _create_queued_job(job_params)
            created_ids.append(job["id"])
            created.append(_job_public_view(job))
        except Exception:
            skipped += 1

    merge_job_id: Optional[str] = None
    merge_snap: Optional[Dict[str, Any]] = None
    if effective_merge and effective_group_id and len(created_ids) >= 2:
        is_audio_merge = preset in AUDIO_PRESETS
        merge_url = _optional_valid_url(params.get("playlist_url")) or created[0].get("url") or f"https://playlist.local/{group_id}"
        merge_page = batch_page_url or merge_url
        merge_dir = _resolve_target_dir(is_audio=is_audio_merge, explicit_dir=params.get("download_dir"), source_url=merge_page)
        raw_merge_title = str(params.get("merge_title") or "").strip() or f"Playlist_Merged_{group_id}"
        if raw_merge_title.startswith(("http://", "https://")):
            raw_merge_title = f"Playlist_Merged_{group_id}"
        policy = params.get("conflict_policy")
        if policy not in VALID_CONFLICT_POLICIES:
            policy = SETTINGS.get("conflict_policy") or "rename"
        merge_job_id = f"m_{group_id}"
        merge_job = {
            "id": merge_job_id,
            "rev": 1,
            "url": merge_url,
            "url_fp": _url_fingerprint(merge_url),
            "page_fp": _url_fingerprint(merge_page) if merge_page else "",
            "title": f"🔗 Ghép nối: {raw_merge_title[:160]} ({len(created_ids)} mục)",
            "preset": "playlist_merge",
            "format_id": None,
            "params": {
                "is_merge_job": True,
                "page_url": merge_page,
                "merge_group_id": group_id,
                "child_job_ids": created_ids,
                "delete_sources": delete_sources_after_merge,
                "merge_preset": preset,
                "merge_title": raw_merge_title[:160],
                "target_dir": merge_dir,
                "conflict_policy": policy,
                "force_cfr": batch_force_cfr,
                "loudnorm_lufs": batch_loudnorm,
                "trim_silence": batch_trim_silence,
            },
            "temp_files": [],
            "stage_dir": None,
            "status": "queued",
            "stage": "waiting_batch",
            "progress": 0.0,
            "speed": "",
            "eta": "",
            "total_size": "",
            "status_text": f"Đang chờ tải xong 0/{len(created_ids)} mục để ghép nối...",
            "status_code": "waiting_batch",
            "status_args": {"done": 0, "total": len(created_ids)},
            "download_dir": merge_dir,
            "final_file": None,
            "filename": None,
            "error": None,
            "created_at": time.time() + 0.001,
        }
        if playback_speed is not None:
            merge_job["params"]["playback_speed"] = playback_speed
        with STATE_LOCK:
            JOBS[merge_job_id] = merge_job
            merge_snap = _job_public_view(merge_job)

    if created:
        try:
            save_jobs(raise_on_error=True)
        except Exception:
            rollback_ids = list(created_ids) + ([merge_job_id] if merge_job_id else [])
            with STATE_LOCK:
                for rjid in rollback_ids:
                    JOBS.pop(rjid, None)
                    if rjid in JOB_QUEUE:
                        JOB_QUEUE.remove(rjid)
                    EPHEMERAL_COOKIES.pop(rjid, None)
            raise
        for jb in created:
            _emit_job(jb)
        if merge_snap:
            _emit_job(merge_snap)
        _schedule_queue()

    return {
        "added": len(created),
        "skipped": skipped,
        "merge_job_id": merge_job_id,
        "jobs": list_jobs_snapshot(),
    }


def handle_pause_download(job_id: str) -> Dict[str, Any]:
    if not job_id:
        raise ValueError("Thiếu job_id.")
    emit_snap: Optional[Dict[str, Any]] = None
    with STATE_LOCK:
        job = JOBS.get(job_id)
        if not job:
            raise ValueError("Không tìm thấy tác vụ.")
        proc = ACTIVE_PROCS.get(job_id)
        is_running = job_id in RUNNING_JOB_IDS
        if not proc and not is_running and (
            _is_job_locked_by_another_host(job_id)
            or (job.get("status") == "queued" and _is_host_pid_alive(job.get("host_pid")))
        ):
            raise RuntimeError("Tác vụ đang chạy ở tiến trình host khác.")
        if job_id in JOB_QUEUE:
            JOB_QUEUE.remove(job_id)
        if proc or (is_running and job.get("status") == "running"):
            LIVE_STOPPING_JOBS.discard(job_id)
            LIVE_SIGNALED_PROCS.pop(job_id, None)
            PAUSED_JOBS.add(job_id)
        elif job.get("status") in ("queued", "running"):
            PAUSED_JOBS.discard(job_id)
            job["status"] = "paused"
            job["stage"] = "paused"
            job["speed"] = ""
            job["eta"] = ""
            pct_val = f"{float(job.get('progress') or 0):.1f}"
            _set_job_status(job, f"Đã tạm dừng ({pct_val}%)", "paused", pct=pct_val)
            _bump_rev(job)
            emit_snap = _job_public_view(job)
    if proc:
        _kill_proc_tree(proc)
    elif emit_snap:
        save_jobs(raise_on_error=True)
        _emit_job(emit_snap)
    return {"paused": True, "job_id": job_id}


def handle_resume_download(
    job_id: str,
    cookies_txt: Optional[str] = None,
    clear_missing_cookies: bool = False,
) -> Dict[str, Any]:
    if not job_id:
        raise ValueError("Thiếu job_id.")
    start_merge: Optional[tuple[str, str]] = None
    with STATE_LOCK:
        job = JOBS.get(job_id)
        if not job:
            raise ValueError("Không tìm thấy tác vụ.")
        if job.get("status") in ("running", "queued") or job_id in RUNNING_JOB_IDS or _is_job_locked_by_another_host(job_id):
            return {"resumed": True, "job_id": job_id, "job": _job_public_view(job)}
        if (job.get("params") or {}).get("is_merge_job"):
            child_ids = list((job.get("params") or {}).get("child_job_ids") or [])
            has_active = any(
                (JOBS.get(cid) or {}).get("status") in ("queued", "running", "paused")
                for cid in child_ids
            )
            done_cnt = sum(
                1 for cid in child_ids
                if (JOBS.get(cid) or {}).get("status") == "completed"
                and (JOBS.get(cid) or {}).get("final_file")
                and os.path.isfile(JOBS[cid]["final_file"])
            )
            PAUSED_JOBS.discard(job_id)
            CANCELLED_JOBS.discard(job_id)
            prev_stage = job.get("stage")
            job["error"] = None
            if has_active:
                job["status"] = "queued"
                job["stage"] = "waiting_batch"
                _set_job_status(
                    job,
                    f"Đang chờ tải xong {done_cnt}/{len(child_ids)} mục để ghép nối...",
                    "waiting_batch",
                    done=done_cnt,
                    total=len(child_ids),
                )
                _bump_rev(job)
                snap = _job_public_view(job)
            elif done_cnt > 0:
                token = uuid.uuid4().hex
                RUNNING_JOB_IDS.add(job_id)
                WORKER_TOKENS[job_id] = token
                if isinstance(job.get("params"), dict):
                    job["params"]["allow_partial_merge"] = (
                        bool(job["params"].get("allow_partial_merge"))
                        or (prev_stage == "waiting_batch_error")
                    )
                job["status"] = "queued"
                job["stage"] = "merging"
                _set_job_status(job, f"Đang khởi tạo ghép nối {done_cnt} tệp...", "merge_preparing", count=done_cnt)
                _bump_rev(job)
                snap = _job_public_view(job)
                start_merge = (job_id, token)
            else:
                raise ValueError("Chưa có tệp nào tải hoàn tất để ghép nối.")
        else:
            prev_status = job.get("status")
            if prev_status in ("cancelled", "failed"):
                job["progress"] = 0.0
                job["final_file"] = None
                if prev_status == "cancelled":
                    job["temp_files"] = []
                old_merged = job.pop("merged_clip_stage_source", None)
                old_clips = job.pop("staged_clip_files", None)
                old_gif = job.pop("gif_stage_source", None)
                job.pop("speed_stage_sources", None)
                job.pop("ai_subs_stage_done", None)
                job.pop("audio_trim_shift_sec", None)
                job.pop("audio_trim_shifts", None)
                stage_d = job.get("stage_dir")
                if prev_status == "failed" and isinstance(stage_d, str) and stage_d and os.path.isdir(stage_d):
                    stale_candidates = []
                    if isinstance(old_merged, str) and old_merged:
                        stale_candidates.append(old_merged)
                    if isinstance(old_gif, str) and old_gif:
                        stale_candidates.append(old_gif)
                    req_secs = (job.get("params") or {}).get("sections") or []
                    if isinstance(old_clips, list) and len(req_secs) > 1 and len(old_clips) >= len(req_secs):
                        stale_candidates.extend(p for p in old_clips if isinstance(p, str))
                    for sp in stale_candidates:
                        if _is_within_dir(sp, stage_d) and os.path.isfile(sp):
                            try:
                                os.remove(sp)
                            except OSError:
                                pass
            if isinstance(cookies_txt, str) and cookies_txt.strip():
                EPHEMERAL_COOKIES[job_id] = cookies_txt
            elif clear_missing_cookies or not SETTINGS.get("use_browser_cookies"):
                EPHEMERAL_COOKIES.pop(job_id, None)
            PAUSED_JOBS.discard(job_id)
            CANCELLED_JOBS.discard(job_id)
            _ensure_host_instance_lock()
            job["host_pid"] = os.getpid()
            prev_stage = job.get("stage")
            job["error"] = None
            job["speed"] = ""
            job["eta"] = ""
            job["status"] = "queued"
            job["stage"] = "queued"
            _set_job_status(job, "Đang xếp hàng tiếp tục...", "queued")
            _bump_rev(job)
            if job_id not in JOB_QUEUE:
                JOB_QUEUE.append(job_id)
            snap = _job_public_view(job)
    save_jobs(raise_on_error=True)
    _emit_job(snap)
    if start_merge:
        t = threading.Thread(target=_merge_worker, args=start_merge, daemon=True)
        t.start()
    else:
        _schedule_queue()
    return {"resumed": True, "job_id": job_id, "job": snap}


def handle_cancel_download(job_id: str) -> Dict[str, Any]:
    if not job_id:
        raise ValueError("Thiếu job_id.")
    emit_snap: Optional[Dict[str, Any]] = None
    group_id: Optional[str] = None
    cancel_cleanup_snap: Optional[Dict[str, Any]] = None
    with STATE_LOCK:
        proc = ACTIVE_PROCS.get(job_id)
        job = JOBS.get(job_id)
        is_running = job_id in RUNNING_JOB_IDS
        if not proc and not is_running and (
            _is_job_locked_by_another_host(job_id)
            or (job and job.get("status") == "queued" and _is_host_pid_alive(job.get("host_pid")))
        ):
            raise RuntimeError("Tác vụ đang chạy ở tiến trình host khác.")
        if job_id in JOB_QUEUE:
            JOB_QUEUE.remove(job_id)
        PAUSED_JOBS.discard(job_id)
        LIVE_STOPPING_JOBS.discard(job_id)
        LIVE_SIGNALED_PROCS.pop(job_id, None)
        if job:
            group_id = (job.get("params") or {}).get("batch_group_id")
        if proc or (is_running and job and job.get("status") == "running"):
            CANCELLED_JOBS.add(job_id)
        elif job and job.get("status") != "completed":
            CANCELLED_JOBS.discard(job_id)
            EPHEMERAL_COOKIES.pop(job_id, None)
            job["status"] = "cancelled"
            job["stage"] = "cancelled"
            job["progress"] = 0.0
            job["speed"] = ""
            job["eta"] = ""
            job["final_file"] = None
            for _k in (
                "speed_stage_sources",
                "gif_stage_source",
                "staged_clip_files",
                "merged_clip_stage_source",
                "ai_subs_stage_done",
                "audio_trim_shift_sec",
                "audio_trim_shifts",
            ):
                job.pop(_k, None)
            _set_job_status(job, "Đã hủy tải.", "cancelled")
            cancel_cleanup_snap = dict(job)
            job["temp_files"] = []
            job["stage_dir"] = None
            _bump_rev(job)
            emit_snap = _job_public_view(job)
    if proc:
        _kill_proc_tree(proc)
    elif emit_snap:
        if cancel_cleanup_snap is not None:
            _cleanup_partial_files(cancel_cleanup_snap)
        save_jobs(raise_on_error=True)
        _emit_job(emit_snap)
        if group_id:
            _check_merge_group(group_id)
    return {"cancelled": True, "job_id": job_id}


def handle_remove_job(job_id: str) -> Dict[str, Any]:
    if not job_id:
        raise ValueError("Thiếu job_id.")
    group_id: Optional[str] = None
    with STATE_LOCK:
        if job_id in JOB_QUEUE:
            JOB_QUEUE.remove(job_id)
        PAUSED_JOBS.discard(job_id)
        LIVE_STOPPING_JOBS.discard(job_id)
        LIVE_SIGNALED_PROCS.pop(job_id, None)
        CANCELLED_JOBS.add(job_id)
        REMOVED_JOBS.add(job_id)
        LOCALLY_DELETED_IDS.add(job_id)
        PENDING_DELETE_IDS.add(job_id)
        proc = ACTIVE_PROCS.get(job_id)
        job = JOBS.pop(job_id, None)
        if job:
            LOCALLY_DELETED_REVS[job_id] = max(int(LOCALLY_DELETED_REVS.get(job_id, 0)), int(job.get("rev") or 1))
            group_id = (job.get("params") or {}).get("batch_group_id")
        EPHEMERAL_COOKIES.pop(job_id, None)
    if proc:
        _kill_proc_tree(proc)
    elif job and job.get("status") != "completed":
        _cleanup_partial_files(job)
    save_jobs(raise_on_error=True)
    if group_id and not proc:
        _check_merge_group(group_id)
    return {"removed": True, "job_id": job_id, "jobs": list_jobs_snapshot()}


def handle_stop_live_download(job_id: str) -> Dict[str, Any]:
    """Gracefully stop an active live recording so yt-dlp/ffmpeg flushes and finalizes the video file."""
    if not job_id:
        raise ValueError("Thiếu job_id.")
    proc: Optional[subprocess.Popen] = None
    should_signal = False
    emit_snap: Optional[Dict[str, Any]] = None
    with STATE_LOCK:
        job = JOBS.get(job_id)
        if not job:
            raise ValueError("Không tìm thấy tác vụ.")
        proc = ACTIVE_PROCS.get(job_id)
        is_running = job_id in RUNNING_JOB_IDS
        if not proc and not is_running and (
            _is_job_locked_by_another_host(job_id)
            or (job.get("status") == "queued" and _is_host_pid_alive(job.get("host_pid")))
        ):
            raise RuntimeError("Tác vụ đang chạy ở tiến trình host khác.")
        if job.get("status") != "running":
            raise ValueError("Chỉ có thể dừng & lưu khi tác vụ đang ghi trực tiếp.")
        LIVE_STOPPING_JOBS.add(job_id)
        if proc is not None and LIVE_SIGNALED_PROCS.get(job_id) is not proc:
            LIVE_SIGNALED_PROCS[job_id] = proc
            should_signal = True
        job["stage"] = "stopping_live"
        job["speed"] = ""
        job["eta"] = ""
        _set_job_status(job, "⏹ Đang dừng & hoàn thiện video Live...", "stopping_live")
        _bump_rev(job)
        emit_snap = _job_public_view(job)
    if emit_snap:
        _emit_job(emit_snap)
    if proc is not None and should_signal:
        _graceful_stop_live_proc(proc)
    return {"stopping": True, "job_id": job_id, "job": emit_snap}


def handle_pause_all() -> Dict[str, Any]:
    to_emit: List[Dict[str, Any]] = []
    running_procs: List[subprocess.Popen] = []
    with STATE_LOCK:
        # Pause all queued jobs first atomically so _schedule_queue won't start them while killing running ones
        for jid in list(JOB_QUEUE):
            job = JOBS.get(jid)
            if job and job.get("status") == "queued":
                job["status"] = "paused"
                job["stage"] = "paused"
                job["speed"] = ""
                job["eta"] = ""
                pct_val = f"{float(job.get('progress') or 0):.1f}"
                _set_job_status(job, f"Đã tạm dừng ({pct_val}%)", "paused", pct=pct_val)
                _bump_rev(job)
                to_emit.append(dict(job))
        JOB_QUEUE.clear()
        for jid, j in JOBS.items():
            if jid in CANCELLED_JOBS or j.get("status") in ("cancelled", "completed", "failed"):
                continue
            if j.get("status") == "running" or jid in RUNNING_JOB_IDS:
                PAUSED_JOBS.add(jid)
                proc = ACTIVE_PROCS.get(jid)
                if proc:
                    running_procs.append(proc)
    if to_emit:
        save_jobs(raise_on_error=True)
        for snap in to_emit:
            _emit_job(snap)
    for proc in running_procs:
        _kill_proc_tree(proc)
    return {"jobs": list_jobs_snapshot()}


def handle_resume_all(cookies_by_job: Optional[Dict[str, Optional[str]]] = None) -> Dict[str, Any]:
    with STATE_LOCK:
        targets = [
            jid for jid, j in JOBS.items()
            if j.get("status") == "paused"
        ]
    ck_map = cookies_by_job if isinstance(cookies_by_job, dict) else {}
    has_map = isinstance(cookies_by_job, dict)
    for jid in targets:
        try:
            handle_resume_download(
                jid,
                cookies_txt=ck_map.get(jid),
                clear_missing_cookies=has_map,
            )
        except Exception:
            pass
    return {"jobs": list_jobs_snapshot()}


def handle_retry_failed(cookies_by_job: Optional[Dict[str, Optional[str]]] = None) -> Dict[str, Any]:
    with STATE_LOCK:
        targets = [
            jid for jid, j in JOBS.items()
            if j.get("status") == "failed"
        ]
    ck_map = cookies_by_job if isinstance(cookies_by_job, dict) else {}
    has_map = isinstance(cookies_by_job, dict)
    for jid in targets:
        try:
            handle_resume_download(
                jid,
                cookies_txt=ck_map.get(jid),
                clear_missing_cookies=has_map,
            )
        except Exception:
            pass
    return {"jobs": list_jobs_snapshot()}


def build_idm_command(idm_path: str, direct_url: str, download_dir: str, filename: str) -> List[str]:
    """Build exact IDMan.exe command argument list."""
    return [idm_path, "/d", direct_url, "/p", download_dir, "/f", filename]


def wait_for_direct_url_ready(
    direct_url: str,
    timeout_sec: float = 20.0,
    poll_interval: float = 1.5,
    extra_headers: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Poll direct URL with extractor/IDM headers until YouTube ad-gate unlocks (HTTP 200/206)."""
    t0 = time.monotonic()
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    }
    if isinstance(extra_headers, dict):
        for k, v in extra_headers.items():
            if isinstance(k, str) and isinstance(v, str) and k.lower() != "range":
                headers[k] = v
    headers["Range"] = "bytes=0-63"
    while True:
        req = urllib.request.Request(direct_url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                status = getattr(resp, "status", 200)
                ct = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if ct in ("text/html", "application/xhtml+xml"):
                    raise RuntimeError(
                        "Liên kết trả về trang HTML thay vì tệp media (có thể cần đăng nhập hoặc link đã hết hạn)."
                    )
                chunk = resp.read(256)
                head_bytes = chunk.lstrip()[:20].lower()
                if head_bytes.startswith((b"<!doctype html", b"<html")):
                    raise RuntimeError(
                        "Liên kết trả về trang HTML thay vì tệp media (có thể cần đăng nhập hoặc link đã hết hạn)."
                    )
                verified_size: Optional[int] = None
                cr = resp.headers.get("Content-Range") or ""
                if "/" in cr:
                    total_part = cr.rsplit("/", 1)[1].strip()
                    if total_part.isdigit():
                        verified_size = int(total_part)
                elif status != 206:
                    cl = resp.headers.get("Content-Length") or ""
                    if cl.isdigit():
                        verified_size = int(cl)
                return {
                    "ready": True,
                    "http_status": status,
                    "verified_size": verified_size,
                    "waited_sec": round(time.monotonic() - t0, 2),
                }
        except urllib.error.HTTPError as exc:
            elapsed = time.monotonic() - t0
            if exc.code == 403 and elapsed < timeout_sec:
                time.sleep(min(poll_interval, max(0.2, timeout_sec - elapsed)))
                continue
            if exc.code == 403:
                raise RuntimeError(
                    "YouTube chưa mở khóa link trực tiếp cho IDM (HTTP 403). "
                    "Hãy thử lại hoặc dùng nút Tải nhanh (yt-dlp + aria2c)."
                )
            raise RuntimeError(f"Liên kết trả về HTTP {exc.code}: {exc.reason}")
        except RuntimeError:
            raise
        except Exception as exc:
            raise RuntimeError(f"Không kiểm tra được liên kết trước khi gửi IDM: {exc}")


def handle_send_to_idm(params: Dict[str, Any]) -> Dict[str, Any]:
    url = validate_url(params.get("url"))
    mode = params.get("mode") or "audio"
    format_id = params.get("format_id")
    dry_run = bool(params.get("dry_run", False))
    referer = _optional_valid_url(params.get("referer"))
    fallback_url = _optional_valid_url(params.get("fallback_url"))
    fallback_referer = _optional_valid_url(params.get("fallback_referer"))
    fallback_is_audio = bool(params.get("fallback_is_audio", False))
    tools = discover_tools()
    idm_path = tools.get("idm")
    if not idm_path:
        raise RuntimeError("Không tìm thấy IDMan.exe trong thư mục cài đặt Internet Download Manager.")

    download_dir = _resolve_target_dir(is_audio=(mode == "audio"), explicit_dir=params.get("download_dir"))
    raw_title_in = (params.get("title") or "").strip()
    has_clean_title = bool(raw_title_in and raw_title_in != url and not raw_title_in.startswith(("http://", "https://")))
    title = raw_title_in or "download"
    ext = "mp4"
    has_audio = True
    height = None
    direct_url = url
    warning = None
    verified_size: Optional[int] = None
    waited_sec = 0.0
    used_direct_mode = mode == "direct"

    if not used_direct_mode:
        env = build_subprocess_env(tools)
        if format_id:
            selector = str(format_id)
        elif mode == "progressive":
            selector = "b[protocol=https][vcodec!=none][acodec!=none][ext=mp4]/b[protocol=https][vcodec!=none][acodec!=none]/b[vcodec!=none][acodec!=none]"
        elif mode == "auto":
            selector = (
                "b[protocol^=http][vcodec!=none][acodec!=none][ext=mp4]/"
                "b[protocol^=http][vcodec!=none][acodec!=none]/"
                "ba[protocol^=http][ext=m4a]/ba[protocol^=http]"
            )
        else:
            # default audio M4A direct HTTPS
            selector = "ba[protocol=https][ext=m4a]/ba[protocol=https]/ba[ext=m4a]/ba"

        cookie_file = _write_ephemeral_cookies(params.get("cookies_txt"))
        try:
            cmd = _base_ytdlp_cmd(tools)
            if cookie_file:
                cmd.extend(["--cookies", cookie_file])
            if referer:
                cmd.extend(["--referer", referer])
            cmd.extend([
                "--dump-single-json",
                "--no-playlist",
                "--no-warnings",
                "-f", selector,
                url,
            ])
            res = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=45,
                env=env,
                creationflags=CREATE_NO_WINDOW,
            )
        finally:
            _remove_ephemeral_cookie_file(cookie_file)

        if res.returncode != 0:
            if fallback_url:
                fb_path = urllib.parse.urlparse(fallback_url).path.lower()
                if fb_path.endswith((".m3u8", ".mpd")):
                    raise RuntimeError(
                        "Luồng bắt được trên trang là HLS/DASH (.m3u8/.mpd), IDM không tải trực tiếp được. Hãy dùng nút Tải (yt-dlp)."
                    )
                fb_is_audio = fallback_is_audio or fb_path.endswith((".mp3", ".m4a", ".aac", ".flac", ".ogg", ".wav"))
                if mode == "progressive" and fb_is_audio:
                    raise RuntimeError(
                        "Không tìm thấy luồng video có tiếng trên trang để gửi IDM (chỉ phát hiện luồng âm thanh — hãy chọn Audio hoặc nút Tải)."
                    )
                if mode == "audio" and not fb_is_audio:
                    raise RuntimeError("Không tìm thấy luồng âm thanh trực tiếp trên trang để gửi IDM.")
                direct_url = fallback_url
                referer = fallback_referer or referer
                has_audio = True if fb_is_audio else None
                used_direct_mode = True
            else:
                err = (res.stderr or res.stdout or "Không lấy được link trực tiếp cho IDM.").strip()
                safe_err = _redact_text_urls(err.splitlines()[-1] if err else "Resolve link IDM thất bại")
                raise RuntimeError(safe_err)
        else:
            info = json.loads(res.stdout)
            # When single format selected, yt-dlp populates top-level url or requested_formats[0]
            if info.get("requested_formats"):
                target_fmt = info["requested_formats"][0]
            else:
                target_fmt = info

            direct_url = validate_url(target_fmt.get("url") or info.get("url"))
            proto = (target_fmt.get("protocol") or "").lower()
            url_path = urllib.parse.urlparse(direct_url).path.lower()
            if (proto and proto not in ("http", "https")) or url_path.endswith(".m3u8"):
                raise RuntimeError(
                    "Định dạng này là luồng phân mảnh (HLS/m3u8), IDM không tải trực tiếp được. "
                    "Hãy dùng nút Tải (yt-dlp + aria2c)."
                )

            title = info.get("title") or title
            ext = target_fmt.get("ext") or info.get("ext") or ext
            vcodec = target_fmt.get("vcodec") or "none"
            acodec = target_fmt.get("acodec") or "none"
            height = target_fmt.get("height")
            has_audio = acodec != "none"
            if mode == "auto" and vcodec == "none" and has_audio and not params.get("download_dir"):
                download_dir = _resolve_target_dir(is_audio=True, explicit_dir=None)

            extra_headers = dict(info.get("http_headers") or {})
            extra_headers.update(target_fmt.get("http_headers") or {})
            if referer and "Referer" not in extra_headers:
                extra_headers["Referer"] = referer

            # Wait for YouTube pre-roll ad-gate to unlock HTTP 200/206 so IDM gets exact size & works immediately
            readiness = wait_for_direct_url_ready(direct_url, timeout_sec=20.0, extra_headers=extra_headers)
            verified_size = readiness.get("verified_size") or target_fmt.get("filesize") or target_fmt.get("filesize_approx")
            waited_sec = float(readiness.get("waited_sec") or 0.0)

            if vcodec != "none" and not has_audio:
                warning = "Luồng này chỉ có hình (không có tiếng). Để tự ghép hình+tiếng 1080p/4K, hãy dùng nút Tải yt-dlp + aria2c."
            elif vcodec != "none" and height and height <= 360:
                warning = f"IDM nhận luồng gộp sẵn {height}p có tiếng (giới hạn YouTube cho 1 link đơn). Muốn 1080p/4K có tiếng hãy dùng yt-dlp + aria2c."

    if used_direct_mode:
        parsed_path = urllib.parse.urlparse(direct_url).path
        base = os.path.basename(parsed_path)
        if base and "." in base:
            stem, raw_ext = base.rsplit(".", 1)
            if not has_clean_title:
                title = stem or title
            ext = re.sub(r"[^A-Za-z0-9]", "", raw_ext)[:8] or ext
        if ext.lower() in ("mp3", "m4a", "aac", "flac", "ogg", "wav") and not params.get("download_dir"):
            download_dir = _resolve_target_dir(is_audio=True, explicit_dir=None)
        if not dry_run:
            extra_headers = {"Referer": referer} if referer else None
            readiness = wait_for_direct_url_ready(direct_url, timeout_sec=5.0, poll_interval=1.0, extra_headers=extra_headers)
            verified_size = readiness.get("verified_size")
            waited_sec = float(readiness.get("waited_sec") or 0.0)

    safe_ext = re.sub(r"[^A-Za-z0-9]", "", str(ext or "mp4"))[:8] or "mp4"
    filename = f"{sanitize_filename(title, strip_non_bmp=True)}.{safe_ext}"
    idm_cmd = build_idm_command(idm_path, direct_url, download_dir, filename)

    log(
        f"send_to_idm mode={mode} fmt={format_id or 'auto'} waited={waited_sec}s "
        f"size={verified_size} file={filename} dry_run={dry_run}"
    )

    if not dry_run:
        subprocess.Popen(idm_cmd, stdin=subprocess.DEVNULL, shell=False)

    return {
        "idm_sent": not dry_run,
        "dry_run": dry_run,
        "filename": filename,
        "download_dir": download_dir,
        "direct_url": direct_url if dry_run else None,
        "idm_cmd": idm_cmd if dry_run else None,
        "has_audio": has_audio,
        "height": height,
        "ext": safe_ext,
        "verified_size": verified_size,
        "size_text": _format_size(verified_size),
        "waited_sec": waited_sec,
        "warning": warning,
    }


def _is_path_allowed(target: str) -> bool:
    norm_target = os.path.realpath(os.path.abspath(target))
    with STATE_LOCK:
        allowed_roots = [
            os.path.realpath(SETTINGS.get("download_dir") or DEFAULT_DOWNLOAD_DIR),
            os.path.realpath(SETTINGS.get("video_dir") or DEFAULT_VIDEO_DIR),
            os.path.realpath(SETTINGS.get("audio_dir") or DEFAULT_AUDIO_DIR),
        ]
        for rd in SETTINGS.get("recent_dirs") or []:
            if isinstance(rd, str) and rd.strip():
                allowed_roots.append(os.path.realpath(rd))
        for job in JOBS.values():
            if job.get("download_dir"):
                allowed_roots.append(os.path.realpath(job["download_dir"]))
    norm_target_case = os.path.normcase(norm_target)
    for root in allowed_roots:
        root_case = os.path.normcase(root)
        try:
            if os.path.normcase(os.path.commonpath([norm_target_case, root_case])) == root_case:
                return True
        except ValueError:
            continue
    return False


def _select_file_win32(abs_path: str) -> bool:
    """Open File Explorer and select abs_path via Shell PIDL (handles spaces, commas, and Unicode)."""
    if sys.platform != "win32":
        return False
    ole32 = ctypes.windll.ole32
    shell32 = ctypes.windll.shell32
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoUninitialize.argtypes = []
    shell32.ILCreateFromPathW.argtypes = [ctypes.c_wchar_p]
    shell32.ILCreateFromPathW.restype = ctypes.c_void_p
    shell32.SHOpenFolderAndSelectItems.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
    shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long
    shell32.ILFree.argtypes = [ctypes.c_void_p]

    # COINIT_APARTMENTTHREADED (0x2) | COINIT_DISABLE_OLE1DDE (0x4)
    hr_init = ole32.CoInitializeEx(None, 0x6)
    pidl = None
    try:
        pidl = shell32.ILCreateFromPathW(abs_path)
        if not pidl:
            return False
        hr = shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
        return hr == 0
    except Exception as exc:
        log(f"_select_file_win32 failed for {abs_path}: {exc}")
        return False
    finally:
        if pidl:
            shell32.ILFree(pidl)
        if hr_init in (0, 1):
            ole32.CoUninitialize()


def _open_in_explorer(abs_target: str, fallback_dir: str) -> str:
    norm_target = os.path.normpath(os.path.abspath(abs_target))
    if sys.platform == "win32":
        if os.path.isfile(norm_target):
            if not _select_file_win32(norm_target):
                subprocess.Popen(["explorer.exe", "/select,", norm_target], stdin=subprocess.DEVNULL, shell=False)
            return norm_target
        folder = norm_target if os.path.isdir(norm_target) else os.path.normpath(fallback_dir)
        if hasattr(os, "startfile"):
            try:
                os.startfile(folder)
            except OSError:
                subprocess.Popen(["explorer.exe", folder], stdin=subprocess.DEVNULL, shell=False)
        else:
            subprocess.Popen(["explorer.exe", folder], stdin=subprocess.DEVNULL, shell=False)
        return folder

    if sys.platform == "darwin":
        if os.path.isfile(norm_target):
            subprocess.Popen(["open", "-R", norm_target], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, shell=False)
            return norm_target
        folder = norm_target if os.path.isdir(norm_target) else os.path.normpath(fallback_dir)
        subprocess.Popen(["open", folder], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, shell=False)
        return folder

    if os.path.isfile(norm_target):
        folder = os.path.dirname(norm_target) or os.path.normpath(fallback_dir)
    elif os.path.isdir(norm_target):
        folder = norm_target
    else:
        folder = os.path.normpath(fallback_dir)
    opener = shutil.which("xdg-open") or "xdg-open"
    subprocess.Popen([opener, folder], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, shell=False)
    return folder


def _launch_media_file(abs_file: str) -> str:
    norm_target = os.path.normpath(os.path.abspath(abs_file))
    if not os.path.isfile(norm_target):
        raise RuntimeError("Không tìm thấy tệp đã tải trên ổ đĩa.")
    if sys.platform == "win32":
        if hasattr(os, "startfile"):
            os.startfile(norm_target)
        else:
            subprocess.Popen(["cmd.exe", "/c", "start", "", norm_target], stdin=subprocess.DEVNULL, shell=False, creationflags=CREATE_NO_WINDOW)
        return norm_target
    if sys.platform == "darwin":
        subprocess.Popen(["open", norm_target], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, shell=False)
        return norm_target
    opener = shutil.which("xdg-open") or "xdg-open"
    subprocess.Popen([opener, norm_target], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, shell=False)
    return norm_target


def handle_open_file(params: Dict[str, Any]) -> Dict[str, Any]:
    job_id = params.get("job_id")
    target_path = None
    if isinstance(job_id, str) and job_id:
        with STATE_LOCK:
            job = JOBS.get(job_id)
            if job is not None:
                if job.get("status") != "completed":
                    raise RuntimeError("Tệp tải xuống chưa hoàn tất để mở.")
                if job.get("final_file") and os.path.isfile(job["final_file"]):
                    target_path = job["final_file"]
    elif job_id is not None and not isinstance(job_id, str):
        raise RuntimeError("Mã tác vụ (job_id) không hợp lệ.")
    if not target_path and isinstance(params.get("path"), str) and params["path"].strip():
        target_path = params["path"].strip()
    if not target_path:
        raise RuntimeError("Không tìm thấy tệp đã tải để mở.")
    abs_target = os.path.normpath(os.path.abspath(target_path))
    if not _is_path_allowed(abs_target) or not os.path.isfile(abs_target):
        raise RuntimeError("Đường dẫn tệp không hợp lệ hoặc tệp đã bị di chuyển.")
    opened_path = _launch_media_file(abs_target)
    log(f"open_file path={opened_path}")
    return {"opened": True, "path": opened_path}


def _copy_file_to_clipboard(abs_file: str, *, pasteboard_name: Optional[str] = None) -> str:
    """Copy a real OS file reference/drop-list object onto the system clipboard without string injection."""
    norm_target = os.path.normpath(os.path.abspath(abs_file))
    if not os.path.isfile(norm_target):
        raise RuntimeError("Không tìm thấy tệp đã tải trên ổ đĩa.")

    clip_env = os.environ.copy()
    clip_env["YTDLP_CLIP_FILE"] = norm_target
    if pasteboard_name:
        clip_env["YTDLP_CLIP_PB_NAME"] = pasteboard_name
    else:
        clip_env.pop("YTDLP_CLIP_PB_NAME", None)
    clip_env["PYTHONUTF8"] = "1"

    if sys.platform == "darwin":
        osa = _find_exe(["osascript", "/usr/bin/osascript"])
        if not osa:
            raise RuntimeError("Không tìm thấy công cụ osascript trên macOS.")
        # IMPORTANT: In JXA ObjC bridge, zero-arg methods like clearContents are property getters!
        # Calling pb.clearContents() throws TypeError (-2700); always access `pb.clearContents;`.
        jxa_script = (
            'ObjC.import("Foundation");\n'
            'ObjC.import("AppKit");\n'
            'function run() {\n'
            '  var env = $.NSProcessInfo.processInfo.environment;\n'
            '  var raw = ObjC.unwrap(env.objectForKey("YTDLP_CLIP_FILE"));\n'
            '  if (!raw) throw new Error("Missing YTDLP_CLIP_FILE");\n'
            '  if (!$.NSFileManager.defaultManager.fileExistsAtPath($(raw))) throw new Error("File not found");\n'
            '  var pbName = ObjC.unwrap(env.objectForKey("YTDLP_CLIP_PB_NAME"));\n'
            '  var pb = pbName ? $.NSPasteboard.pasteboardWithName($(pbName)) : $.NSPasteboard.generalPasteboard;\n'
            '  pb.clearContents;\n'
            '  var u = $.NSURL.fileURLWithPath($(raw));\n'
            '  var ok = pb.writeObjects($.NSArray.arrayWithObject(u));\n'
            '  if (!ok) throw new Error("NSPasteboard writeObjects failed");\n'
            '  return "ok";\n'
            '}\n'
        )
        res = subprocess.run(
            [osa, "-l", "JavaScript", "-e", jxa_script],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=6,
            env=clip_env,
        )
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "").strip()
            raise RuntimeError(f"Không thể chép tệp vào clipboard macOS: {err or res.returncode}")
        return norm_target

    if sys.platform == "win32":
        sys_root = os.environ.get("SystemRoot", r"C:\Windows")
        ps_exe = _find_exe([
            os.path.join(sys_root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"),
            "powershell.exe",
            "pwsh.exe",
        ])
        if not ps_exe:
            raise RuntimeError("Không tìm thấy PowerShell để chép tệp vào clipboard Windows.")
        # IMPORTANT: -Sta is mandatory for WinForms OLE Clipboard; -LiteralPath prevents `[ID]` wildcard failure!
        ps_script = (
            "$ErrorActionPreference = 'Stop'; "
            "$p = $env:YTDLP_CLIP_FILE; "
            "if (-not $p -or -not (Test-Path -LiteralPath $p -PathType Leaf)) { throw 'File not found' }; "
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$col = New-Object System.Collections.Specialized.StringCollection; "
            "[void]$col.Add($p); "
            "[System.Windows.Forms.Clipboard]::SetFileDropList($col)"
        )
        res = subprocess.run(
            [ps_exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-Sta", "-Command", ps_script],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            env=clip_env,
            creationflags=CREATE_NO_WINDOW,
        )
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "").strip()
            raise RuntimeError(f"Không thể chép tệp vào clipboard Windows: {err or res.returncode}")
        return norm_target

    # Linux (Wayland wl-copy -> X11 xclip)
    file_uri_payload = (pathlib.Path(norm_target).as_uri() + "\r\n").encode("utf-8")
    clip_cmds: List[List[str]] = []
    wl_copy_exe = _find_exe(["wl-copy"])
    wl_copy = wl_copy_exe if os.environ.get("WAYLAND_DISPLAY") else None
    xclip = _find_exe(["xclip"])
    if wl_copy:
        clip_cmds.append([wl_copy, "--type", "text/uri-list"])
    if xclip:
        clip_cmds.append([xclip, "-selection", "clipboard", "-t", "text/uri-list", "-i"])
    if not clip_cmds and wl_copy_exe:
        clip_cmds.append([wl_copy_exe, "--type", "text/uri-list"])
    if not clip_cmds:
        raise RuntimeError(
            "Thiếu công cụ clipboard Linux: hãy cài 'wl-clipboard' (Wayland) hoặc 'xclip' (X11)."
        )

    last_err = ""
    for cmd in clip_cmds:
        proc = None
        try:
            # CRITICAL: stdout=DEVNULL, stderr=DEVNULL so forked xclip/wl-copy clipboard daemon never holds pipe open!
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=clip_env,
                start_new_session=True,
            )
            assert proc.stdin is not None
            try:
                proc.stdin.write(file_uri_payload)
            finally:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
                proc.stdin = None
            rc = proc.wait(timeout=4)
            if rc == 0:
                return norm_target
            last_err = f"{os.path.basename(cmd[0])} exited with code {rc}"
        except Exception as exc:
            last_err = str(exc)
            if proc is not None and proc.poll() is None:
                _kill_proc_tree(proc)
    raise RuntimeError(f"Không thể chép tệp vào clipboard Linux: {last_err}")


def handle_copy_file_clipboard(params: Dict[str, Any]) -> Dict[str, Any]:
    job_id = params.get("job_id")
    target_path = None
    if isinstance(job_id, str) and job_id:
        with STATE_LOCK:
            job = JOBS.get(job_id)
            if job is not None:
                if job.get("status") != "completed":
                    raise RuntimeError("Tệp tải xuống chưa hoàn tất để chép vào clipboard.")
                if job.get("final_file") and os.path.isfile(job["final_file"]):
                    target_path = job["final_file"]
    elif job_id is not None and not isinstance(job_id, str):
        raise RuntimeError("Mã tác vụ (job_id) không hợp lệ.")
    if not target_path and isinstance(params.get("path"), str) and params["path"].strip():
        target_path = params["path"].strip()
    if not target_path:
        raise RuntimeError("Không tìm thấy tệp đã tải để chép vào clipboard.")
    abs_target = os.path.normpath(os.path.abspath(target_path))
    if not _is_path_allowed(abs_target) or not os.path.isfile(abs_target):
        raise RuntimeError("Đường dẫn tệp không hợp lệ hoặc tệp đã bị di chuyển.")
    copied_path = _copy_file_to_clipboard(abs_target)
    log(f"copy_file_clipboard path={copied_path}")
    return {"copied": True, "path": copied_path, "filename": os.path.basename(copied_path)}


def handle_open_folder(params: Dict[str, Any]) -> Dict[str, Any]:
    job_id = params.get("job_id")
    target_path = None
    with STATE_LOCK:
        dl_cfg = SETTINGS.get("download_dir")
    fallback_dir = safe_download_dir(dl_cfg)
    if isinstance(job_id, str) and job_id:
        with STATE_LOCK:
            job = JOBS.get(job_id)
            if job:
                if job.get("download_dir"):
                    fallback_dir = safe_download_dir(job["download_dir"])
                cand_file = job.get("final_file") if job.get("status") == "completed" else None
                if cand_file and os.path.isfile(cand_file):
                    target_path = cand_file
                elif job.get("download_dir"):
                    target_path = job["download_dir"]
    if not target_path:
        target_path = params.get("path") or fallback_dir

    abs_target = os.path.normpath(os.path.abspath(target_path))
    if not _is_path_allowed(abs_target):
        abs_target = fallback_dir

    opened_path = _open_in_explorer(abs_target, fallback_dir)
    log(f"open_folder path={opened_path}")
    return {"opened": True, "path": opened_path}


def _run_folder_picker_dialog(initial_dir: str) -> Optional[str]:
    """Open native folder picker in a dedicated subprocess (Windows/macOS/Linux)."""
    init_dir = initial_dir if initial_dir and os.path.isdir(initial_dir) else os.path.expanduser("~")
    if sys.platform == "darwin":
        osa = shutil.which("osascript")
        if osa:
            script = (
                "on run argv\n"
                "  set startDir to POSIX file (item 1 of argv)\n"
                "  POSIX path of (choose folder with prompt \"Chon thu muc luu tai xuong\" default location startDir)\n"
                "end run\n"
            )
            res = subprocess.run(
                [osa, "-e", script, init_dir],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=180,
            )
            if res.returncode == 0:
                chosen = res.stdout.rstrip("\r\n")
                return os.path.normpath(chosen) if chosen else None
            if "-128" in (res.stderr or "") or "User canceled" in (res.stderr or ""):
                return None

    if sys.platform.startswith("linux"):
        zenity = shutil.which("zenity")
        if zenity:
            res = subprocess.run(
                [
                    zenity,
                    "--file-selection",
                    "--directory",
                    "--title=Chon thu muc luu tai xuong",
                    f"--filename={init_dir.rstrip(os.sep)}{os.sep}",
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=180,
            )
            if res.returncode == 0:
                chosen = res.stdout.rstrip("\r\n")
                return os.path.normpath(chosen) if chosen else None
            if res.returncode == 1:
                return None
        kdialog = shutil.which("kdialog")
        if kdialog:
            res = subprocess.run(
                [kdialog, "--getexistingdirectory", init_dir],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=180,
            )
            if res.returncode == 0:
                chosen = res.stdout.rstrip("\r\n")
                return os.path.normpath(chosen) if chosen else None
            if res.returncode == 1:
                return None

    picker_code = (
        "import os, sys, tkinter as tk\n"
        "from tkinter import filedialog\n"
        "init_dir = sys.argv[1] if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]) else os.path.expanduser('~')\n"
        "root = tk.Tk()\n"
        "root.withdraw()\n"
        "try:\n"
        "    root.attributes('-topmost', True)\n"
        "    root.lift()\n"
        "    root.update()\n"
        "except Exception:\n"
        "    pass\n"
        "chosen = filedialog.askdirectory(parent=root, initialdir=init_dir, title='Chọn thư mục lưu tải xuống', mustexist=True)\n"
        "root.destroy()\n"
        "if chosen:\n"
        "    print(os.path.normpath(chosen))\n"
    )
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    res = subprocess.run(
        [sys.executable, "-c", picker_code, init_dir],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        env=env,
        creationflags=CREATE_NO_WINDOW,
    )
    if res.returncode != 0:
        err = (res.stderr or res.stdout or "").strip()
        raise RuntimeError(err or "Không mở được hộp thoại chọn thư mục.")
    lines = [l.strip() for l in res.stdout.splitlines() if l.strip()]
    return lines[-1] if lines else None


def handle_browse_folder(params: Dict[str, Any]) -> Dict[str, Any]:
    if not BROWSE_LOCK.acquire(blocking=False):
        raise RuntimeError("Hộp thoại chọn thư mục đang mở, vui lòng kiểm tra cửa sổ.")
    try:
        target = params.get("target") or "download_dir"
        if target not in ("download_dir", "video_dir", "audio_dir"):
            target = "download_dir"
        initial_dir = safe_download_dir(params.get("initial_dir") or SETTINGS.get(target) or SETTINGS.get("download_dir"))
        chosen = _run_folder_picker_dialog(initial_dir)
        if chosen:
            if target == "download_dir":
                saved_dir = _record_download_dir(chosen)
            else:
                saved_dir = safe_download_dir(chosen)
                with STATE_LOCK:
                    SETTINGS[target] = saved_dir
                save_settings()
            with STATE_LOCK:
                snapshot = dict(SETTINGS)
            try:
                send_msg({"type": "settings_updated", "settings": snapshot})
            except Exception:
                pass
            log(f"browse_folder target={target} selected={saved_dir}")
            return {"selected": True, "target": target, "download_dir": saved_dir, "settings": snapshot}
        with STATE_LOCK:
            snapshot = dict(SETTINGS)
        return {"selected": False, "target": target, "download_dir": snapshot.get(target) or snapshot["download_dir"], "settings": snapshot}
    finally:
        BROWSE_LOCK.release()


def handle_save_thumbnail(msg: Dict[str, Any]) -> Dict[str, Any]:
    """Extract and save the highest-quality thumbnail image (preferring PNG) into download_dir."""
    url = validate_url(msg.get("url", ""))
    referer = _optional_valid_url(msg.get("referer"))
    cookies_txt = msg.get("cookies_txt")
    custom_title = str(msg.get("title") or "").strip()

    explicit_dir = msg.get("download_dir")
    with STATE_LOCK:
        cfg_dl_dir = SETTINGS.get("download_dir") or DEFAULT_DOWNLOAD_DIR
        cfg_policy = SETTINGS.get("conflict_policy") or "rename"
        tpl_key = SETTINGS.get("filename_template") or "title_id"

    policy = msg.get("conflict_policy") if msg.get("conflict_policy") in VALID_CONFLICT_POLICIES else cfg_policy
    if policy not in VALID_CONFLICT_POLICIES:
        policy = "rename"

    raw_target = explicit_dir if (isinstance(explicit_dir, str) and explicit_dir.strip()) else cfg_dl_dir
    target_dir = safe_download_dir(raw_target)
    if not os.path.isdir(target_dir) or not os.access(target_dir, os.W_OK):
        raise RuntimeError(f"Thư mục tải xuống không thể ghi: {target_dir}")

    tools = discover_tools()
    env = build_subprocess_env(tools)
    work_dir: Optional[str] = None
    cookie_file: Optional[str] = None
    try:
        work_dir = tempfile.mkdtemp(prefix=".ytdlp_thumb_", dir=target_dir)
        cookie_file = _write_ephemeral_cookies(cookies_txt)
        cookie_args = ["--cookies", cookie_file] if cookie_file else []
        referer_args = ["--referer", referer] if referer else []

        if custom_title and not custom_title.startswith(("http://", "https://")):
            safe_stem = sanitize_filename(custom_title, strip_non_bmp=True).replace("%", "%%")
            out_tpl = f"{safe_stem}.%(ext)s"
        else:
            out_tpl = _resolve_output_template("", tpl_key)

        cmd = [
            *_base_ytdlp_cmd(tools),
            *cookie_args,
            *referer_args,
            "--skip-download",
            "--write-thumbnail",
            "--convert-thumbnails", "png",
            "--no-playlist",
            "--windows-filenames",
            "-o", out_tpl,
            url,
        ]
        res = subprocess.run(
            cmd,
            cwd=work_dir,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=40,
            env=env,
            creationflags=CREATE_NO_WINDOW,
        )

        ext_priority = {".png": 0, ".jpg": 1, ".jpeg": 2, ".webp": 3}
        candidates: List[Tuple[int, int, str]] = []
        for fname in os.listdir(work_dir):
            fpath = os.path.join(work_dir, fname)
            if cookie_file and os.path.realpath(fpath) == os.path.realpath(cookie_file):
                continue
            ext = os.path.splitext(fname)[1].lower()
            if ext in ext_priority and os.path.isfile(fpath):
                fsize = os.path.getsize(fpath)
                if fsize > 0:
                    candidates.append((ext_priority[ext], -fsize, fpath))

        if not candidates:
            raw_err = (res.stderr or res.stdout or "").strip()
            err_line = next((l for l in reversed(raw_err.splitlines()) if "ERROR:" in l), "") or (
                raw_err.splitlines()[-1] if raw_err else ""
            )
            safe_err = _redact_text_urls(err_line).strip()
            raise RuntimeError(safe_err or "Không thể trích xuất ảnh thu nhỏ (thumbnail) từ liên kết này.")

        candidates.sort()
        img_path = candidates[0][2]

        if os.path.splitext(img_path)[1].lower() == ".webp" and tools.get("ffmpeg"):
            png_cand = f"{os.path.splitext(img_path)[0]}.png"
            conv = subprocess.run(
                [
                    tools["ffmpeg"], "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
                    "-i", img_path, "-frames:v", "1", png_cand,
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=20,
                env=env,
                creationflags=CREATE_NO_WINDOW,
            )
            if conv.returncode == 0 and os.path.isfile(png_cand) and os.path.getsize(png_cand) > 0:
                try:
                    os.remove(img_path)
                except OSError:
                    pass
                img_path = png_cand

        _apply_default_output_mode(img_path)
        final_path, created = _move_with_policy_detail(img_path, target_dir, policy)
        if created:
            _apply_default_output_mode(final_path)
        log(f"save_thumbnail file={os.path.basename(final_path)}")
        return {
            "file": final_path,
            "filename": os.path.basename(final_path),
        }
    finally:
        _remove_ephemeral_cookie_file(cookie_file)
        if work_dir and os.path.isdir(work_dir):
            shutil.rmtree(work_dir, ignore_errors=True)


def handle_generate_ai_subtitles(params: Dict[str, Any]) -> Dict[str, Any]:
    """Queue an offline Whisper AI .srt subtitle generation job for a completed job or local media file."""
    job_id = params.get("job_id")
    source_job: Optional[Dict[str, Any]] = None
    target_path: Optional[str] = None

    if isinstance(job_id, str) and job_id.strip():
        jid_clean = job_id.strip()
        with STATE_LOCK:
            j = JOBS.get(jid_clean)
            if j is None:
                raise ValueError("Không tìm thấy tác vụ.")
            if j.get("status") != "completed":
                raise RuntimeError("Tác vụ chưa hoàn tất để tạo phụ đề AI.")
            fin = j.get("final_file")
            if not isinstance(fin, str) or not fin.strip():
                raise RuntimeError("Không tìm thấy tệp media của tác vụ.")
            source_job = dict(j)
            target_path = fin.strip()
    elif job_id is not None and not isinstance(job_id, str):
        raise ValueError("Mã tác vụ (job_id) không hợp lệ.")
    elif isinstance(params.get("path"), str) and params["path"].strip():
        target_path = params["path"].strip()

    if not target_path:
        raise ValueError("Thiếu đường dẫn tệp media để tạo phụ đề AI.")

    abs_media = os.path.normpath(os.path.abspath(target_path))
    real_media = os.path.realpath(abs_media)
    if not _is_path_allowed(abs_media) or not _is_path_allowed(real_media) or not os.path.isfile(real_media):
        raise RuntimeError("Đường dẫn tệp không hợp lệ hoặc tệp không tồn tại.")

    ext = os.path.splitext(real_media)[1].lower()
    if ext in _AI_SUB_REJECT_EXTS:
        raise ValueError(f"Không hỗ trợ tạo phụ đề AI cho định dạng tệp ({ext}).")

    norm_real_media = os.path.normcase(real_media)

    def _find_active_ai_sub_dup() -> Optional[Dict[str, Any]]:
        for existing in JOBS.values():
            if existing.get("preset") != "ai_subtitles":
                continue
            if existing.get("status") not in ("queued", "running"):
                continue
            ex_src = str((existing.get("params") or {}).get("source_media") or "")
            if ex_src and os.path.normcase(os.path.realpath(ex_src)) == norm_real_media:
                return {
                    "duplicate": True,
                    "duplicate_reason": "active",
                    "existing_job": _job_public_view(existing),
                }
        return None

    with STATE_LOCK:
        dup_resp = _find_active_ai_sub_dup()
        if dup_resp is not None:
            return dup_resp
        default_model = SETTINGS.get("whisper_model") or "small"
        default_lang = SETTINGS.get("whisper_lang") or "auto"

    raw_model = params.get("model") if params.get("model") is not None else default_model
    model_name = str(raw_model or "").strip()
    if model_name not in VALID_WHISPER_MODELS:
        raise ValueError("Mô hình Whisper không hợp lệ.")
    lang = _sanitize_whisper_lang(params.get("lang") if "lang" in params else default_lang, strict=True)
    embed = _to_bool(params.get("embed", False), False)

    w_info = discover_whisper_backend()
    if not w_info.get("available"):
        return {
            "missing_whisper": True,
            "whisper_install_cmd": w_info.get("install_cmd") or _whisper_install_command(),
        }

    tools = discover_tools()
    if not tools.get("ffmpeg"):
        raise RuntimeError("Chưa tìm thấy ffmpeg — cần ffmpeg để tách âm thanh tạo phụ đề AI.")

    sub_job_id = f"sub_{uuid.uuid4().hex[:8]}"
    src_url = (source_job.get("url") or "") if source_job else ""
    url_fp = _url_fingerprint(src_url) if src_url else ""
    page_fp = (source_job.get("page_fp") or "") if source_job else ""
    dl_dir = os.path.dirname(real_media)
    stage_dir = os.path.join(dl_dir, f".ytdlp_sub_{sub_job_id}")
    _ensure_host_instance_lock()

    sub_job: Dict[str, Any] = {
        "id": sub_job_id,
        "rev": 1,
        "host_pid": os.getpid(),
        "url": src_url,
        "url_fp": url_fp,
        "page_fp": page_fp,
        "fb_fp": "",
        "dedup_key": "",
        "is_live": False,
        "title": f"💬 AI .srt: {os.path.basename(real_media)[:180]}",
        "preset": "ai_subtitles",
        "format_id": None,
        "params": {
            "source_media": real_media,
            "lang": lang,
            "model": model_name,
            "embed": embed,
            "target_dir": dl_dir,
            "stage_dir": stage_dir,
        },
        "temp_files": [],
        "stage_dir": stage_dir,
        "section_duration": None,
        "status": "queued",
        "stage": "queued",
        "progress": 0.0,
        "speed": "",
        "eta": "",
        "total_size": "",
        "status_text": "Đang chờ trong hàng đợi...",
        "status_code": "queued",
        "status_args": {},
        "download_dir": dl_dir,
        "final_file": None,
        "filename": None,
        "error": None,
        "created_at": time.time(),
    }

    with STATE_LOCK:
        dup_resp = _find_active_ai_sub_dup()
        if dup_resp is not None:
            return dup_resp
        JOBS[sub_job_id] = sub_job
        JOB_QUEUE.append(sub_job_id)
        snap = _job_public_view(sub_job)
    try:
        save_jobs(raise_on_error=True)
    except Exception:
        with STATE_LOCK:
            JOBS.pop(sub_job_id, None)
            if sub_job_id in JOB_QUEUE:
                JOB_QUEUE.remove(sub_job_id)
        raise
    _emit_job(snap)
    _schedule_queue()
    return {"job": snap}


def handle_update_ytdlp() -> Dict[str, Any]:
    tools = discover_tools()
    if not tools.get("yt_dlp"):
        raise RuntimeError("Chưa tìm thấy yt-dlp.")
    env = build_subprocess_env(tools)
    res = subprocess.run(
        [tools["yt_dlp"], "-U"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
        env=env,
        creationflags=CREATE_NO_WINDOW,
    )
    out = (res.stdout or res.stderr or "").strip()
    if res.returncode != 0:
        err_msg = out.splitlines()[-1] if out else f"yt-dlp -U thất bại (mã lỗi {res.returncode})."
        raise RuntimeError(err_msg)
    ver_res = subprocess.run(
        [tools["yt_dlp"], "--version"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=5,
        env=env,
        creationflags=CREATE_NO_WINDOW,
    )
    return {
        "returncode": res.returncode,
        "message": out.splitlines()[-1] if out else "Hoàn tất kiểm tra cập nhật.",
        "version": ver_res.stdout.strip() if ver_res.returncode == 0 else None,
    }


def _apply_settings_dict(incoming: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(incoming, dict):
        raise ValueError("Dữ liệu cài đặt không hợp lệ.")
    with PERSIST_LOCK:
        with STATE_LOCK:
            prev_settings = dict(SETTINGS)
            candidate = dict(SETTINGS)
            candidate["recent_dirs"] = list(SETTINGS.get("recent_dirs") or [])

        if "download_dir" in incoming:
            resolved_dl = safe_download_dir(incoming["download_dir"])
            candidate["download_dir"] = resolved_dl
            candidate["recent_dirs"] = _dedup_recent_dirs([resolved_dl, *candidate["recent_dirs"]])
        if "use_category_dirs" in incoming:
            candidate["use_category_dirs"] = _to_bool(incoming["use_category_dirs"])
        if "video_dir" in incoming:
            candidate["video_dir"] = safe_download_dir(incoming["video_dir"])
        if "audio_dir" in incoming:
            candidate["audio_dir"] = safe_download_dir(incoming["audio_dir"])
        if "conflict_policy" in incoming:
            if incoming["conflict_policy"] not in VALID_CONFLICT_POLICIES:
                raise ValueError("Chính sách trùng tên không hợp lệ.")
            candidate["conflict_policy"] = incoming["conflict_policy"]
        if "use_aria2c" in incoming:
            candidate["use_aria2c"] = _to_bool(incoming["use_aria2c"])
        if "aria2c_connections" in incoming:
            candidate["aria2c_connections"] = _clamp_int(incoming["aria2c_connections"], 1, 16, 16)
        if "max_concurrent" in incoming:
            candidate["max_concurrent"] = _clamp_int(incoming["max_concurrent"], 1, 5, 2)
        if "rate_limit" in incoming:
            candidate["rate_limit"] = _sanitize_rate_limit(incoming["rate_limit"], strict=True)
        if "default_preset" in incoming:
            if incoming["default_preset"] not in VALID_PRESETS:
                raise ValueError("Preset mặc định không hợp lệ.")
            candidate["default_preset"] = incoming["default_preset"]
        if "filename_template" in incoming:
            if incoming["filename_template"] not in VALID_TEMPLATES:
                raise ValueError("Định dạng tên tệp không hợp lệ.")
            candidate["filename_template"] = incoming["filename_template"]
        if "show_yt_button" in incoming:
            candidate["show_yt_button"] = _to_bool(incoming["show_yt_button"])
        if "show_media_button" in incoming:
            candidate["show_media_button"] = _to_bool(incoming["show_media_button"])
        if "quiet_yt_button" in incoming:
            candidate["quiet_yt_button"] = _to_bool(incoming["quiet_yt_button"])
        if "embed_subs" in incoming:
            candidate["embed_subs"] = _to_bool(incoming["embed_subs"])
        if "save_subs_file" in incoming:
            candidate["save_subs_file"] = _to_bool(incoming["save_subs_file"])
        if "embed_thumbnail" in incoming:
            candidate["embed_thumbnail"] = _to_bool(incoming["embed_thumbnail"])
        if "sponsorblock_mode" in incoming:
            if incoming["sponsorblock_mode"] not in VALID_SPONSORBLOCK:
                raise ValueError("Chế độ SponsorBlock không hợp lệ.")
            candidate["sponsorblock_mode"] = incoming["sponsorblock_mode"]
        if "use_browser_cookies" in incoming:
            candidate["use_browser_cookies"] = _to_bool(incoming["use_browser_cookies"])
        if "notify_on_complete" in incoming:
            candidate["notify_on_complete"] = _to_bool(incoming["notify_on_complete"])
        if "force_cfr" in incoming:
            candidate["force_cfr"] = _to_bool(incoming["force_cfr"])
        if "duplicate_guard" in incoming:
            candidate["duplicate_guard"] = _to_bool(incoming["duplicate_guard"], True)
        if "smart_folder_routing" in incoming:
            candidate["smart_folder_routing"] = _to_bool(incoming["smart_folder_routing"], False)
        if "folder_rules" in incoming:
            candidate["folder_rules"] = _sanitize_folder_rules(incoming["folder_rules"])
        if "loudnorm_lufs" in incoming:
            candidate["loudnorm_lufs"] = _to_bool(incoming["loudnorm_lufs"], False)
        if "trim_silence" in incoming:
            candidate["trim_silence"] = _to_bool(incoming["trim_silence"], False)
        if "auto_ai_subs" in incoming:
            candidate["auto_ai_subs"] = _to_bool(incoming["auto_ai_subs"], False)
        if "whisper_model" in incoming:
            w_model = str(incoming["whisper_model"] or "").strip()
            if w_model not in VALID_WHISPER_MODELS:
                raise ValueError("Mô hình Whisper không hợp lệ.")
            candidate["whisper_model"] = w_model
        if "whisper_lang" in incoming:
            candidate["whisper_lang"] = _sanitize_whisper_lang(incoming["whisper_lang"], strict=True)

        with STATE_LOCK:
            SETTINGS.clear()
            SETTINGS.update(candidate)
            snapshot = json.loads(json.dumps(SETTINGS))
        try:
            _atomic_write_json(CONFIG_PATH, snapshot)
        except OSError as exc:
            with STATE_LOCK:
                SETTINGS.clear()
                SETTINGS.update(prev_settings)
            raise RuntimeError(f"Không thể ghi cấu hình xuống đĩa: {exc}") from exc
    _schedule_queue()
    return snapshot


def handle_request(msg: Dict[str, Any]) -> Dict[str, Any]:
    action = msg.get("action")
    if action in ("ping", "get_info"):
        with STATE_LOCK:
            settings_snap = json.loads(json.dumps(SETTINGS))
        return {
            "tools": get_tool_status(),
            "settings": settings_snap,
            "jobs": list_jobs_snapshot(),
        }
    if action == "probe_formats":
        return handle_probe_formats(
            msg.get("url", ""),
            msg.get("cookies_txt"),
            fallback_urls=msg.get("fallback_urls"),
            referer=msg.get("referer"),
        )
    if action == "probe_playlist":
        return handle_probe_playlist(
            msg.get("url", ""),
            msg.get("cookies_txt"),
            fallback_items=msg.get("fallback_items"),
            referer=msg.get("referer"),
        )
    if action == "start_download":
        return handle_start_download(msg)
    if action == "start_batch":
        return handle_start_batch(msg)
    if action == "pause_download":
        return handle_pause_download(msg.get("job_id", ""))
    if action in ("resume_download", "retry_download"):
        return handle_resume_download(
            msg.get("job_id", ""),
            msg.get("cookies_txt"),
            clear_missing_cookies=bool(msg.get("clear_missing_cookies", False)),
        )
    if action == "cancel_download":
        return handle_cancel_download(msg.get("job_id", ""))
    if action == "stop_live_download":
        return handle_stop_live_download(msg.get("job_id"))
    if action == "remove_job":
        return handle_remove_job(msg.get("job_id", ""))
    if action == "pause_all":
        return handle_pause_all()
    if action == "resume_all":
        return handle_resume_all(msg.get("cookies_by_job"))
    if action == "retry_failed":
        return handle_retry_failed(msg.get("cookies_by_job"))
    if action == "send_to_idm":
        return handle_send_to_idm(msg)
    if action == "save_thumbnail":
        return handle_save_thumbnail(msg)
    if action == "generate_ai_subtitles":
        return handle_generate_ai_subtitles(msg)
    if action == "open_folder":
        return handle_open_folder(msg)
    if action == "open_file":
        return handle_open_file(msg)
    if action == "copy_file_clipboard":
        return handle_copy_file_clipboard(msg)
    if action == "browse_folder":
        return handle_browse_folder(msg)
    if action == "update_ytdlp":
        return handle_update_ytdlp()
    if action == "update_settings":
        snapshot = _apply_settings_dict(msg.get("settings") or {})
        return {"settings": snapshot}
    if action == "import_settings":
        snapshot = _apply_settings_dict(msg.get("settings") or {})
        try:
            send_msg({"type": "settings_updated", "settings": snapshot})
        except Exception:
            pass
        return {"settings": snapshot}
    if action == "export_settings":
        with STATE_LOCK:
            return {"settings": json.loads(json.dumps(SETTINGS))}
    if action == "clear_history":
        removed_jobs: List[Dict[str, Any]] = []
        with STATE_LOCK:
            kept: Dict[str, Dict[str, Any]] = {}
            for jid, j in JOBS.items():
                if j.get("status") in ("queued", "running", "paused"):
                    kept[jid] = j
                else:
                    LOCALLY_DELETED_IDS.add(jid)
                    PENDING_DELETE_IDS.add(jid)
                    LOCALLY_DELETED_REVS[jid] = max(int(LOCALLY_DELETED_REVS.get(jid, 0)), int(j.get("rev") or 1))
                    EPHEMERAL_COOKIES.pop(jid, None)
                    removed_jobs.append(j)
            JOBS.clear()
            JOBS.update(kept)
        for rj in removed_jobs:
            if rj.get("status") != "completed":
                _cleanup_partial_files(rj)
        save_jobs(raise_on_error=True)
        return {"jobs": list_jobs_snapshot()}
    raise ValueError(f"Unknown action: {action}")


def _dispatch_request(msg: Dict[str, Any]) -> None:
    req_id = msg.get("requestId")
    try:
        data = handle_request(msg)
        resp: Dict[str, Any] = {"type": "response", "requestId": req_id, "ok": True, **data}
    except Exception as exc:
        safe_exc = _redact_text_urls(str(exc))
        log(f"action {msg.get('action')} error: {safe_exc}")
        resp = {"type": "response", "requestId": req_id, "ok": False, "error": safe_exc}
    send_msg(resp)


def _shutdown_host_resources() -> None:
    with STATE_LOCK:
        procs = list(ACTIVE_PROCS.values())
        ACTIVE_PROCS.clear()
        LIVE_SIGNALED_PROCS.clear()
        cookies = list(ACTIVE_COOKIE_FILES)
        ACTIVE_COOKIE_FILES.clear()
    for p in procs:
        try:
            _kill_proc_tree(p)
        except Exception:
            pass
    for ck in cookies:
        try:
            if ck and os.path.isfile(ck):
                os.remove(ck)
        except OSError:
            pass


def main() -> None:
    if sys.platform == "win32":
        msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
        msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)

    load_state()
    _ensure_host_instance_lock()
    _cleanup_stale_cookie_files()
    _cleanup_stale_job_locks()
    log("ytdlp_host started")

    def _on_signal(_signum: int, _frame: Any) -> None:
        _shutdown_host_resources()
        sys.exit(0)

    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_signal)
            except Exception:
                pass

    try:
        while True:
            try:
                msg = read_msg()
                if msg is None:
                    break
            except Exception as exc:
                log(f"read_msg error: {exc}")
                break

            t = threading.Thread(target=_dispatch_request, args=(msg,), daemon=True)
            t.start()
    finally:
        _shutdown_host_resources()


if __name__ == "__main__":
    main()
