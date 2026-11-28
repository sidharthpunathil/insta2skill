#!/usr/bin/env bash
# Unattended full build for one creator:
#   1. fetch everything (discovery of reels + posts grid, download, transcribe, frames), looping until done
#   2. analyze every video, then tree, graph, skills and export
#   3. retry anything that failed, once
# Usage: scripts/overnight.sh edward.builds   (keeps the Mac awake with caffeinate)
set -u
USER_NAME="${1:?usage: overnight.sh <username>}"
cd "$(dirname "$0")/.."
DB=data/insta2skill.db
say() { echo "$(date '+%F %T') [overnight] $*"; }
q() { sqlite3 "$DB" "$1"; }

fetch_done() {
  local disc pending
  disc=$(q "select reels_done and posts_done from creators where username='$USER_NAME'")
  pending=$(q "select count(*) from jobs where creator='$USER_NAME' and kind in ('download','transcribe','frames') and status in ('queued','running')")
  [ "$disc" = "1" ] && [ "$pending" = "0" ]
}

say "phase 1: fetch, transcribe, frames"
for i in $(seq 1 12); do
  uv run insta2skill run "$USER_NAME" --include-posts --steps download,transcribe,frames,analyze --videos-only
  if fetch_done; then break; fi
  if [ "$(q "select value from settings where key='paused:$USER_NAME'")" = "1" ]; then say "paused by user"; exit 0; fi
  say "fetch not complete yet (attempt $i), waiting 2 minutes"
  sleep 120
done
uv run insta2skill retry "$USER_NAME" --kind download
uv run insta2skill retry "$USER_NAME" --kind transcribe
uv run insta2skill retry "$USER_NAME" --kind frames
uv run insta2skill run "$USER_NAME" --include-posts --steps download,transcribe,frames,analyze --videos-only
uv run insta2skill status "$USER_NAME"

say "phase 2: analyze, tree, graph, skills, export"
uv run insta2skill run "$USER_NAME" --include-posts
uv run insta2skill retry "$USER_NAME"
uv run insta2skill run "$USER_NAME" --include-posts
uv run insta2skill status "$USER_NAME" --errors
say "finished"
