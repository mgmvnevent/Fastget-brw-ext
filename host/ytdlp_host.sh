#!/usr/bin/env bash
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.deno/bin:$HOME/.bun/bin:$HOME/.local/bin:/Library/Frameworks/Python.framework/Versions/Current/bin:/opt/local/bin:/snap/bin:$PATH"
for py_user_bin in "$HOME"/Library/Python/3.*/bin; do
  if [ -d "$py_user_bin" ]; then
    export PATH="$py_user_bin:$PATH"
  fi
done
if [ -z "${SSL_CERT_FILE:-}" ] && [ -f "/etc/ssl/cert.pem" ]; then
  export SSL_CERT_FILE="/etc/ssl/cert.pem"
fi
DIR="$(cd "$(dirname "$0")" && pwd)"
exec python3 -u "$DIR/ytdlp_host.py" "$@"
