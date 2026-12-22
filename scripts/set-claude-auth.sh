#!/usr/bin/env bash
# Store a Claude Code OAuth token for the summary job's Haiku judge and Sonnet fallback.
# Run it yourself in a terminal tab: bash scripts/set-claude-auth.sh
# The token is read with a hidden prompt, written to ~/.config/sefaria-pageindex/claude.env (mode 600,
# directory mode 700), and never echoed; only the file path is printed.
set -euo pipefail

if [ ! -t 0 ]; then
  echo "Run this in an interactive terminal (it needs a hidden prompt)." >&2
  exit 2
fi

DIR="$HOME/.config/sefaria-pageindex"
FILE="$DIR/claude.env"

read -r -s -p "Claude Code OAuth token (hidden): " TOKEN
echo
[ -n "$TOKEN" ] || { echo "No token entered." >&2; exit 2; }

umask 077
mkdir -p "$DIR"
chmod 700 "$DIR"
printf 'CLAUDE_CODE_OAUTH_TOKEN=%s\n' "$TOKEN" > "$FILE"
chmod 600 "$FILE"
unset TOKEN
echo "$FILE"
