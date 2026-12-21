#!/usr/bin/env bash
set -euo pipefail

export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.deno/bin:$HOME/.bun/bin:$HOME/.local/bin:/Library/Frameworks/Python.framework/Versions/Current/bin:/opt/local/bin:/snap/bin:$PATH"
for py_user_bin in "$HOME"/Library/Python/3.*/bin; do
  if [ -d "$py_user_bin" ]; then
    export PATH="$py_user_bin:$PATH"
  fi
done

OS_NAME="$(uname -s)"
if ! command -v python3 >/dev/null 2>&1; then
  echo "[ERR] python3 is required to generate Native Messaging manifests and run the bridge." >&2
  if [ "$OS_NAME" = "Darwin" ]; then
    echo "  Install on macOS (Homebrew): brew install python3" >&2
    echo "  Install on Ubuntu/Debian   : sudo apt update && sudo apt install -y python3" >&2
  else
    echo "  Install on Ubuntu/Debian   : sudo apt update && sudo apt install -y python3" >&2
    echo "  Install on macOS (Homebrew): brew install python3" >&2
  fi
  exit 1
fi

ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
HOST_SH="$ROOT_DIR/host/ytdlp_host.sh"
HOST_PY="$ROOT_DIR/host/ytdlp_host.py"
KEY_INFO="$ROOT_DIR/host/extension_key_info.json"

EXT_ID="bokhbbhiiojnhnmpemjccnbjmhibocjk"
if [ -f "$KEY_INFO" ] && command -v python3 >/dev/null 2>&1; then
  DETECTED_ID="$(python3 -c 'import json, sys
try:
    with open(sys.argv[1], "r", encoding="utf-8") as f:
        val = (json.load(f).get("extensionId") or "").strip()
    if len(val) == 32 and all("a" <= c <= "p" for c in val):
        print(val)
except Exception:
    pass' "$KEY_INFO")"
  if [ -n "$DETECTED_ID" ]; then
    EXT_ID="$DETECTED_ID"
  fi
fi

if [ "${1:-}" != "" ]; then
  if printf '%s' "$1" | grep -Eq '^[a-p]{32}$'; then
    EXT_ID="$1"
  else
    echo "[ERR] Invalid Chrome Extension ID '$1' (expected 32 lowercase characters a-p)." >&2
    exit 1
  fi
fi

chmod 755 "$HOST_SH" "$HOST_PY"

if [ "$OS_NAME" = "Darwin" ]; then
  BASE_DIRS=(
    "$HOME/Library/Application Support/Google/Chrome"
    "$HOME/Library/Application Support/Google/Chrome Beta"
    "$HOME/Library/Application Support/Google/Chrome Dev"
    "$HOME/Library/Application Support/Google/Chrome Canary"
    "$HOME/Library/Application Support/Chromium"
    "$HOME/Library/Application Support/Arc/User Data"
    "$HOME/Library/Application Support/Microsoft Edge"
    "$HOME/Library/Application Support/Microsoft Edge Beta"
    "$HOME/Library/Application Support/Microsoft Edge Dev"
    "$HOME/Library/Application Support/Microsoft Edge Canary"
    "$HOME/Library/Application Support/BraveSoftware/Brave-Browser"
    "$HOME/Library/Application Support/BraveSoftware/Brave-Browser-Beta"
    "$HOME/Library/Application Support/BraveSoftware/Brave-Browser-Nightly"
    "$HOME/Library/Application Support/Vivaldi"
    "$HOME/Library/Application Support/com.operasoftware.Opera"
    "$HOME/Library/Application Support/com.operasoftware.OperaGX"
  )
  DEFAULT_BASE="$HOME/Library/Application Support/Google/Chrome"
else
  XDG_CFG="${XDG_CONFIG_HOME:-$HOME/.config}"
  BASE_DIRS=(
    "$XDG_CFG/google-chrome"
    "$XDG_CFG/google-chrome-beta"
    "$XDG_CFG/google-chrome-unstable"
    "$XDG_CFG/chromium"
    "$XDG_CFG/microsoft-edge"
    "$XDG_CFG/microsoft-edge-beta"
    "$XDG_CFG/microsoft-edge-dev"
    "$XDG_CFG/BraveSoftware/Brave-Browser"
    "$XDG_CFG/BraveSoftware/Brave-Browser-Beta"
    "$XDG_CFG/BraveSoftware/Brave-Browser-Nightly"
    "$XDG_CFG/vivaldi"
    "$XDG_CFG/vivaldi-snapshot"
    "$XDG_CFG/opera"
  )
  DEFAULT_BASE="$XDG_CFG/google-chrome"
fi

TARGET_HOSTS=()
for base in "${BASE_DIRS[@]}"; do
  if [ -d "$base" ]; then
    TARGET_HOSTS+=("$base/NativeMessagingHosts")
  fi
done
if [ "${#TARGET_HOSTS[@]}" -eq 0 ]; then
  TARGET_HOSTS+=("$DEFAULT_BASE/NativeMessagingHosts")
fi

MANIFEST_JSON="$(python3 -c 'import json, sys; print(json.dumps({"name": "com.antigravity.ytdlp", "description": "YT-DLP + aria2c + IDM Native Messaging Bridge", "path": sys.argv[1], "type": "stdio", "allowed_origins": [f"chrome-extension://{sys.argv[2]}/"]}, indent=2))' "$HOST_SH" "$EXT_ID")"

for dir in "${TARGET_HOSTS[@]}"; do
  mkdir -p "$dir"
  printf '%s\n' "$MANIFEST_JSON" > "$dir/com.antigravity.ytdlp.json"
  echo "[OK] Registered Native Messaging Host -> $dir/com.antigravity.ytdlp.json"
done
echo "Extension ID: $EXT_ID"

echo ""
echo "=== Check tools ==="
for tool in python3 yt-dlp ffmpeg ffprobe aria2c deno node; do
  if p="$(command -v "$tool" 2>/dev/null)"; then
    printf "  %-10s: OK (%s)\n" "$tool" "$p"
  else
    printf "  %-10s: MISSING\n" "$tool"
  fi
done

if [ "$OS_NAME" = "Darwin" ]; then
  echo "  Install missing (macOS Homebrew): brew install yt-dlp ffmpeg aria2 deno node"
else
  echo "  Install missing (Ubuntu/Debian) : sudo apt install -y python3 ffmpeg aria2 nodejs zenity && pip3 install -U yt-dlp"
fi

echo ""
echo "Ready! Open chrome://extensions -> Enable Developer mode -> Load unpacked -> select:"
echo "  $ROOT_DIR/extension"
