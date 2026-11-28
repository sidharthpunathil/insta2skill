#!/usr/bin/env bash
# Run one phase-two session unattended (see docs/phase-two.md for what each one does).
#   scripts/session.sh <session> <username>
# Sessions: fetch | stats | tree | skills | all   (frames: kept for later, not part of `all`)
# Every session resumes from the queue, so you can stop it (Ctrl-C or `insta2skill pause`) and
# start it again later. When the AI usage limit is reached, the run stops cleanly, this script
# waits 30 minutes, re-queues the jobs and continues, until the work is done.
# Start it in the background and keep the Mac awake:
#   nohup caffeinate -i scripts/session.sh frames edward.builds >> data/logs/session.log 2>&1 &
set -u
SESSION="${1:?usage: session.sh <fetch|stats|tree|skills|all|frames> <username>}"
U="${2:?usage: session.sh <session> <username>}"
cd "$(dirname "$0")/.."
DATA="${INSTA2SKILL_DATA:-data}"
LIMIT="$DATA/.usage-limit"
WAIT=1800
say() { echo "$(date '+%F %T') [session $SESSION] $*"; }

# Runs a command until it ends without hitting the AI limit (at most 40 tries, about 20 hours).
until_done() {
  for i in $(seq 1 40); do
    rm -f "$LIMIT"
    "$@"
    rc=$?
    if [ -f "$LIMIT" ]; then  # written by insta2skill when the AI quota is used up
      say "AI usage limit reached; waiting $((WAIT / 60)) minutes (try $i)"
      sleep $WAIT
      uv run insta2skill retry "$U" >/dev/null
      continue
    fi
    return $rc
  done
  say "gave up after 40 tries"; return 1
}

fetch() {   # finish the posts grid, download and process anything new or failed
  uv run insta2skill retry "$U"
  until_done uv run insta2skill run "$U" --include-posts --videos-only
}

frames() {  # sharper frames for videos that hit the old 8-frame cap, then analyze them again
  if [ ! -f "$DATA/.frames-redo-queued" ]; then
    uv run insta2skill redo "$U" frames --capped 8 && touch "$DATA/.frames-redo-queued"
  fi
  until_done uv run insta2skill run "$U" --videos-only
  uv run insta2skill retry "$U" && until_done uv run insta2skill run "$U" --videos-only
}

stats() {   # record today's plays, likes and comments for every reel (no AI)
  uv run insta2skill stats-refresh "$U"
}

tree() {    # place new or re-analyzed videos in the tree, rebuild the graph
  until_done uv run insta2skill stage "$U" tree graph --model sonnet --skill-model sonnet
}

skills() {  # rewrite the playbooks and skills whose videos changed, then export
  until_done uv run insta2skill stage "$U" playbooks --skill-model sonnet
  until_done uv run insta2skill stage "$U" playbooks-finish skills export --skill-model sonnet
}

say "start"
case "$SESSION" in
  fetch|frames|stats|tree|skills) "$SESSION" ;;
  all) fetch && stats && tree && skills ;;
  *) echo "unknown session $SESSION"; exit 2 ;;
esac
rc=$?
uv run insta2skill status "$U" --errors | head -20
say "finished (exit $rc)"
exit $rc
