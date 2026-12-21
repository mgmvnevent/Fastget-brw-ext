#!/usr/bin/env bash
set -euo pipefail

OS_NAME="$(uname -s)"
if [ "$OS_NAME" = "Darwin" ]; then
  DIRS=(
    "$HOME/Library/Application Support/Google/Chrome/NativeMessagingHosts"
    "$HOME/Library/Application Support/Google/Chrome Beta/NativeMessagingHosts"
    "$HOME/Library/Application Support/Google/Chrome Dev/NativeMessagingHosts"
    "$HOME/Library/Application Support/Google/Chrome Canary/NativeMessagingHosts"
    "$HOME/Library/Application Support/Chromium/NativeMessagingHosts"
    "$HOME/Library/Application Support/Arc/User Data/NativeMessagingHosts"
    "$HOME/Library/Application Support/Microsoft Edge/NativeMessagingHosts"
    "$HOME/Library/Application Support/Microsoft Edge Beta/NativeMessagingHosts"
    "$HOME/Library/Application Support/Microsoft Edge Dev/NativeMessagingHosts"
    "$HOME/Library/Application Support/Microsoft Edge Canary/NativeMessagingHosts"
    "$HOME/Library/Application Support/BraveSoftware/Brave-Browser/NativeMessagingHosts"
    "$HOME/Library/Application Support/BraveSoftware/Brave-Browser-Beta/NativeMessagingHosts"
    "$HOME/Library/Application Support/BraveSoftware/Brave-Browser-Nightly/NativeMessagingHosts"
    "$HOME/Library/Application Support/Vivaldi/NativeMessagingHosts"
    "$HOME/Library/Application Support/com.operasoftware.Opera/NativeMessagingHosts"
    "$HOME/Library/Application Support/com.operasoftware.OperaGX/NativeMessagingHosts"
  )
else
  XDG_CFG="${XDG_CONFIG_HOME:-$HOME/.config}"
  DIRS=(
    "$XDG_CFG/google-chrome/NativeMessagingHosts"
    "$XDG_CFG/google-chrome-beta/NativeMessagingHosts"
    "$XDG_CFG/google-chrome-unstable/NativeMessagingHosts"
    "$XDG_CFG/chromium/NativeMessagingHosts"
    "$XDG_CFG/microsoft-edge/NativeMessagingHosts"
    "$XDG_CFG/microsoft-edge-beta/NativeMessagingHosts"
    "$XDG_CFG/microsoft-edge-dev/NativeMessagingHosts"
    "$XDG_CFG/BraveSoftware/Brave-Browser/NativeMessagingHosts"
    "$XDG_CFG/BraveSoftware/Brave-Browser-Beta/NativeMessagingHosts"
    "$XDG_CFG/BraveSoftware/Brave-Browser-Nightly/NativeMessagingHosts"
    "$XDG_CFG/vivaldi/NativeMessagingHosts"
    "$XDG_CFG/vivaldi-snapshot/NativeMessagingHosts"
    "$XDG_CFG/opera/NativeMessagingHosts"
  )
fi

for dir in "${DIRS[@]}"; do
  target="$dir/com.antigravity.ytdlp.json"
  if [ -f "$target" ]; then
    rm -f "$target"
    echo "[OK] Removed $target"
  fi
done
echo "[DONE] Native Messaging Host uninstalled."
