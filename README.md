# Fastget (YT-DLP + IDM Bridge) v2.5.0

> **English** · **[Tiếng Việt](./README.vi.md)**

A cross-platform **Manifest V3** browser extension and local **Python Native Messaging Host** for Chrome, Edge, Brave, Arc, Vivaldi, Opera, and Chromium. It combines multi-connection downloads (`yt-dlp` + `aria2c` + `ffmpeg`), an all-in-one HTML5 video player, hardware-accelerated creator-ready encoding, offline Local Whisper AI subtitles, and automatic Windows IDM integration.

---

## Key Features (`v2.5.0`)

### Creator & Media Engine
- **GPU Hardware H.264 Encoding:** Uses `VideoToolbox` (macOS), `NVENC` / `QSV` / `AMF` (Windows), or `VAAPI` (Linux) with automatic `libx264` fallback. Outputs QuickTime, Premiere Pro, and After Effects–ready MP4 (`avc1` + `AAC` + `+faststart`).
- **Constant Frame Rate (CFR) Lock:** Prevents variable-frame-rate (VFR) audio drift when importing footage into After Effects or Premiere Pro.
- **Pro Audio, GIF & Cover Exports:** Uncompressed **48 kHz PCM WAV**, crisp **2-pass palette Animated GIF**, highest-resolution **Cover PNG**, and smart audio-only detection (`.mp3` / `.m4a`) with embedded artwork and metadata.
- **Chapters & On-Demand Playlist Scanning:** Split video chapters into separate files, or scan playlists on demand (`Shift+Click` range selection, auto-numbered `01 - ...` naming, or clip/playlist merging).
- **Direct OS Clipboard File Copy (`Copy File`):** Copies finished media files straight to the system clipboard on macOS, Windows, and Linux so you can paste (`Cmd+V` / `Ctrl+V`) directly into Premiere Pro, After Effects, Finder, File Explorer, Telegram, or Slack.
- **Cross-Platform Safe Output Paths:** Passes relative `-o` templates with per-process `cwd` while preserving `--windows-filenames`, keeping filenames cross-platform safe without breaking special directory names (such as macOS Finder folders containing `/` stored as `:` on APFS, or folders containing `%`).

### All-in-One Video Player & Multi-Clip Highlight
- **CORS-Safe Volume Booster (100%–400%) & Voice Clarity EQ:** Includes post-gain `DynamicsCompressor` limiting and safe fallback/recovery on cross-origin streams.
- **Multi-Clip Highlight Builder:** Select multiple A–B segments on the same video and either merge them into **one Highlight reel** or export **individual clips**.
- **Precision Playback Controls:** Speed control beyond 2× (`S`/`D`/`R`/`G`), per-domain remembered speed, **Hold-to-Speed** (hold `H` for 2×), frame-stepping (`-1f` / `+1f`), A–B looping, full-resolution frame snapshot, 90° rotation / horizontal flip, and Picture-in-Picture (PiP).

### Smart Download Manager & Automation
- **Chrome Side Panel & Global Shortcuts:** Open the Download Manager right alongside your video (`Alt+Shift+Y`) and trigger instant downloads with global hotkeys.
- **Duplicate Download Guard:** Detects existing files and lets you either open the saved copy or download anyway.
- **Smart Folder Routing:** Routes downloads by site category and custom per-domain rules.
- **Automatic Audio Post-Processing:** Optional **`-14 LUFS` loudness normalization** and **leading/trailing silence trimming**.
- **Graceful Stop & Save for Live Streams:** Sends a clean interrupt so live recordings finalize a valid `moov` atom without corrupting the MP4.
- **Queue, Batch & Bilingual UI:** Multi-threaded queue (1–5 concurrent jobs), automatic batch dialog when pasting multiple URLs, JSON v2 settings backup/restore, and symmetric **English / Vietnamese** UI (Light & Dark themes, WCAG AA).

### Offline AI Subtitles (`.srt`) via Local Whisper
- Runs **100% locally** with zero cloud API calls. Supports **`mlx-whisper`** (Apple Silicon optimized), **`faster-whisper`**, **`openai-whisper`**, and **`whisper.cpp`**.
- Automatically rescales `.srt` timestamps when playback speed is adjusted and displays one-click install hints when Whisper is not installed.

### Universal Media Sniffing & Windows IDM Integration
- Detects video/audio streams (including HLS `.m3u8`, MP4, and MP3) across standard web pages and nested frames, falling back cleanly when a page URL is unsupported directly by `yt-dlp`.
- Automatically detects and connects **Internet Download Manager (`IDMan.exe`)** on Windows (hidden cleanly on macOS and Linux).

---

## Pre-Built Downloads (`v2.5.0`)

Download the package for your operating system from the **[v2.5.0 Release](https://github.com/mgmvnevent/Fastget-brw-ext/releases/tag/v2.5.0)**:

| Package | Size | SHA-256 |
| --- | ---: | --- |
| `yt-dlp-chrome-bridge-v2.5.0-portable-all-os.zip` | 321,530 B | `8ea440503664f219f64ac7044d158ee933abf410f87ee0fe7be54a346ef6e239` |
| `yt-dlp-chrome-bridge-v2.5.0-windows.zip` | 318,474 B | `7d65d4a96bd06b66fdabe0dcd568e4046d82941b550007c7123d5a484295e609` |
| `yt-dlp-chrome-bridge-v2.5.0-macos.zip` | 318,395 B | `80e719e5bd9e37a440c20ea065570295ec64ffefcb9f4fc684717519364eeb80` |
| `yt-dlp-chrome-bridge-v2.5.0-linux.tar.gz` | 308,921 B | `d8da9f9a45213c2e11b23617bd78d4a4912e2e3e95dd39b4226276ef7097d480` |

---

## Requirements

- **Required:** Python 3.9+, `yt-dlp`, `ffmpeg` / `ffprobe`
- **Recommended:** `aria2c` (faster multi-connection downloads), `deno` or `node` (faster YouTube JS challenge decoding)
- **Optional — Offline AI Subtitles (Local Whisper):**
  - **macOS (Apple Silicon):**
    ```bash
    uv tool install --python 3.12 mlx-whisper
    ```
  - **Windows / Linux (or Intel macOS):**
    ```bash
    uv tool install --python 3.12 faster-whisper
    ```
- **Windows only (optional):** **IDM (`IDMan.exe`)** is detected automatically if installed.

---

## Quick Installation

Extract the archive (or clone this repository) to a permanent folder—do not delete or move it after loading the extension.

### 1. Windows
1. Open PowerShell inside the folder and run:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install_host.ps1
   ```
   *(Uninstall host: `powershell -ExecutionPolicy Bypass -File .\uninstall_host.ps1`)*
2. Open `chrome://extensions` (or `edge://extensions`) → enable **Developer mode** → click **Load unpacked** → select the `extension/` folder.

### 2. macOS
1. Install dependencies with Homebrew:
   ```bash
   brew install yt-dlp ffmpeg aria2 node
   ```
2. Run the native host installer in Terminal:
   ```bash
   chmod +x ./install_host.sh ./uninstall_host.sh ./host/ytdlp_host.sh ./host/ytdlp_host.py
   ./install_host.sh
   ```
   *(Uninstall host: `./uninstall_host.sh`)*
3. Open `chrome://extensions` → enable **Developer mode** → **Load unpacked** → select the `extension/` folder.

### 3. Linux (Ubuntu / Debian / Fedora / Arch)
1. Install dependencies *(prefer up-to-date `yt-dlp` via `pipx`, `pip3`, or the official release binary if your distro package is outdated)*:
   ```bash
   sudo apt install -y python3 ffmpeg aria2 nodejs zenity
   pip3 install -U yt-dlp
   ```
2. Run the native host installer:
   ```bash
   chmod +x ./install_host.sh ./uninstall_host.sh ./host/ytdlp_host.sh ./host/ytdlp_host.py
   ./install_host.sh
   ```
   *(Uninstall host: `./uninstall_host.sh`)*
3. Open `chrome://extensions` → enable **Developer mode** → **Load unpacked** → select the `extension/` folder.

Fixed Extension ID: `bokhbbhiiojnhnmpemjccnbjmhibocjk`

---

## Keyboard Shortcuts

### Global Browser Commands
| Shortcut | Action |
| --- | --- |
| `Alt+Shift+D` | Quick download active tab (default video preset) |
| `Alt+Shift+M` | Quick download active tab as MP3 audio |
| `Alt+Shift+Y` | Open Download Manager Side Panel |

### Video Player Shortcuts
| Key | Action |
| --- | --- |
| `S` / `D` | Decrease / increase playback speed |
| `R` | Reset playback speed to `1.0×` |
| `G` | Toggle favorite speed |
| `H` (hold) | Hold-to-Speed (`2×`) |
| `Z` / `X` | Seek backward / forward (`10s`) |
| `V` | Toggle speed badge |

---

## Project Structure

```text
Fastget-brw-ext/
├── extension/              # Chrome MV3 extension (popup, side panel, YouTube & universal players, speed controller)
├── host/
│   ├── ytdlp_host.py       # Cross-platform Python Native Messaging host (yt-dlp, aria2c, ffmpeg, Whisper)
│   ├── test_host.py        # Unit & integration test suite (68 tests)
│   ├── extension_key_info.json
│   ├── ytdlp_host.sh       # macOS / Linux host launcher
│   └── ytdlp_host.bat      # Windows host launcher
├── install_host.sh         # macOS / Linux native host installer
├── uninstall_host.sh
├── install_host.ps1        # Windows native host installer
├── uninstall_host.ps1
├── README.md
└── README.vi.md
```

---

## Running Tests

```bash
cd host
python3 -m unittest test_host
```

Verified on macOS with Python 3.9.6 and Python 3.14.10 (`68 tests — OK`, 1 live-network test skipped offline).

---

## Privacy & Security

- All downloads, post-processing, clipboard actions, and Local Whisper transcriptions run **locally on your machine**—no external telemetry or backend server is used.
- Browser cookies passed for authenticated downloads are written to ephemeral temporary files and deleted immediately after each job completes or fails.
- Query secrets/tokens are redacted from logs and stored job metadata.
- The public RSA key inside `extension/manifest.json` and `host/extension_key_info.json` is intentionally public so Chrome assigns a consistent extension ID (`bokhbbhiiojnhnmpemjccnbjmhibocjk`) for Native Messaging.
