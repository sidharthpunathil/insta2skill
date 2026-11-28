# Phase two

Phase one built the knowledge base for @edward.builds: 2,412 analyzed videos (2022-11-25 to 2026-11-26), 13 branch skills, 80 topic playbooks, a router skill with full-text search, and the knowledge graph. It is in `data/edward.builds/kb/`. Phase two closes the gaps from the README's TODO list. The work is split into sessions you can run one at a time, for example one per night.

## How sessions work

```sh
cd ~/Documents/Projects/insta2skill
nohup caffeinate -i scripts/session.sh <session> edward.builds >> data/logs/session.log 2>&1 &
tail -f data/logs/session.log
```

- Each session is independent and resumable. Stop it with `uv run insta2skill pause edward.builds` and start the same command again later; it continues from the SQLite queue.
- **AI usage limit:** when the subscription limit is reached, the run puts the current jobs back, stops cleanly and writes `data/.usage-limit`. The session script then waits 30 minutes, re-queues and continues, for up to about 20 hours. A session started at night finishes on its own even if the limit only resets in the morning.
- `caffeinate -i` keeps the Mac awake while the session runs. Keep it on power, and leave the lid open unless an external display is connected.
- Check progress any time: `uv run insta2skill status edward.builds`.

## The sessions

Run them in this order. Each one can be its own night. The `frames` session is kept for later; see the end of this page.

| Session | What it does | Time | AI use |
|---|---|---|---|
| `fetch` | Finishes the posts grid (paused when the scraper was rate limited), downloads and processes the 19 waiting posts and any new ones, including every carousel slide | 30 to 90 min | small |
| `stats` | Pages every reel again to record today's plays, likes and comments, so `stats.md` can show which videos are still growing | 30 to 60 min | none |
| `tree` | Places new and re-analyzed videos in the tree and rebuilds the knowledge graph | 15 to 30 min | small |
| `skills` | Rewrites only the playbooks and branch skills whose videos changed, adds dated sources tables, builds the router and exports | 1 to 2 h | moderate to heavy |

`all` runs the four in order in one go. Run `stats` again whenever you want another data point for growth (weekly works well).

After `skills`, install with `uv run insta2skill export edward.builds --to ~/.claude/skills`.

### About the `skills` session

It writes each changed playbook with one `claude -p` call (Sonnet), unattended. In phase one the playbooks were written by Claude Code subagents with a second pass to expand them, which gave longer playbooks. For that quality again, use the agent route in a Claude Code session instead of the `skills` session:

1. `uv run insta2skill stage edward.builds skills-prep` and `playbooks-prep`.
2. One Sonnet subagent per brief writes the outputs. Tell them not to condense, and that naming Claude or Anthropic in content is fine (only skill names avoid those words).
3. `uv run insta2skill stage edward.builds playbooks-finish skills-finish export`.

Before it places new videos, the `tree` stage records a fingerprint for every playbook that has none yet (the phase-one playbooks). After that, `playbooks` and `playbooks-prep` rewrite only the topics whose videos changed.

## What changed in the code for phase two

- **Downloads from unreachable CDN hosts.** A connection reset now fetches fresh links once, the same way an expired link does.
- **Sharper frames (for later).** Up to 20 frames per video at 720 px (was 8 at 540 px), at least 1.5 s apart, for any video framed from now on. `insta2skill redo <user> frames --capped 8` redoes only the videos that hit the old cap.
- **Carousels.** Every video slide is transcribed (labelled `[slide01]`, `[slide02]` in the transcript) and gets frames from a shared budget, and every image slide goes to the analysis next to the frames.
- **Stats over time.** `insta2skill stats-refresh <user>` records a new count per reel; `stats.md` gets a "Still growing" table once a reel has two counts.
- **Usage limits.** An AI quota error no longer uses up a job's retries: the job goes back to the queue, and the run stops with exit code 75 and `data/.usage-limit`.
- **Unattended playbooks.** `insta2skill stage <user> playbooks` writes the playbooks whose videos changed.

## Later: sharper frames

Not part of phase two. The code exists (`scripts/session.sh frames <user>`), but it is not in `all`.

The AI sees on-screen text (regexes, prompts, dashboards, tool lists) only through still frames. Today a video gets at most 8 frames at 540 px, taken at scene changes. Measured on samples on 2026-11-28:

- **960 videos hit the 8-frame cap.** They have about 12 scene changes each (median length 53 s), so 8 frames saw about 70% of them. 20 frames at 720 px would see about 99%.
- **530 videos got only 1 to 3 frames.** These are mostly talking-head and screen-recording videos (median length 30 s), where text overlays and scrolling do not count as a scene change. The median video has an 18-second stretch with no frame. A more sensitive threshold finds 5 changes (0.1) or 8 (0.05) where the current one finds 2.

When this is picked up, a hybrid picker covers both groups better than raising the cap alone: scene changes at threshold 0.15, plus at least one frame every 4 seconds, each grabbed 0.5 s after the cut so overlay text has finished drawing, near-duplicates dropped, up to 20 frames at 720 px. Applied to every video, that means re-analyzing about 2,400 videos, about as much AI as the original overnight run. Re-analyzed videos should also be placed in the tree again.

## Not built yet

Comments are out of scope by choice.

- **Better speech recognition.** Split audio at silences instead of fixed 100-second windows, and pass a glossary of tool names as context. Re-running all videos takes about 6 to 7 hours locally and uses no AI, so it suits a night of its own once built.
- **Fact-level playbook checks.** Compare each playbook with the per-video tactics in the database and list the ones it does not mention.
