# insta2skill design

## Goal

Give an AI agent everything a creator has taught in short videos, in a form it can search and trust: who said it, when, with what steps and numbers, and whether it is likely out of date. The first target is @edward.builds (Edward Sturm), whose reels cover SEO, growth tactics and AI tools. His paid course, Compact Keywords, was turned into skills earlier with course2skill; this tool covers the free, fast-moving short-form side.

## Pipeline

```
discover ──▶ download ──▶ transcribe ──▶ frames ──▶ analyze ──▶ tree ──▶ graph ──▶ skills ──▶ export
 scraper      CDN mp4      Qwen3-ASR      ffmpeg      AI per      AI       no AI      AI per     files
 pages        + cover      word times     scenes      video       once                branch
```

The first five steps are per-video jobs in the SQLite queue. The last four are global stages that run once the queue is empty.

### Discover

`users/profile`, then `users/reels` page by page (12 per page, about 40 seconds each through the free proxy pool). After each page the cursor is written to `creators.reels_cursor`, so a run that stops mid-profile continues from the same page. In sync mode discovery starts at the newest page and stops at the first page with nothing new, since new reels always come first.

Each reel is upserted with its full JSON. Plays, likes and comments also go to `stats` with the capture time, one row per video per sync.

The free route sometimes returns a stripped page: no `published_at`, no video links, `has_more` without a cursor. `get_page` treats that as transient and asks again with backoff (up to 8 tries). The upsert never overwrites a known date, duration or link with an empty one.

### Per-video jobs

| Step | Output in `data/<creator>/videos/<code>/` | Notes |
|---|---|---|
| download | `video.mp4`, `cover.jpg`, slides | via `.part` files; on 403/404/410 fetch fresh links from `posts/details` once |
| transcribe | `transcript.json` (text, words with times, timed segments) | 16 kHz mono WAV, Qwen3-ASR 1.7B with the forced aligner, caption passed as context so tool names come out right; one GPU job at a time |
| frames | `frames/t00m12s.jpg`, `frames/index.json` | first frame plus scene changes (`select=gt(scene,0.3)`), at least 2 s apart, up to 8, 540 px wide |
| analyze | `analysis.json`, `note.md` | one AI call with metadata, caption, timed transcript and the frames |

Worker threads per step: 3 downloads, 1 transcription, 2 frame jobs, 4 analyses (`--jobs`). Each thread claims a job with one `UPDATE ... RETURNING` statement, so two threads never take the same job. A finished job queues the next step for the same video. When a step is redone, the steps after it run again too.

### The analysis schema

The per-video schema is in `analyze.py`. The fields that matter most for staying current:

- `tactics[]`: name, goal, every step in order with exact settings, tools, numbers, the second in the video, and `time_sensitive` with a reason. A tactic is time-sensitive when it depends on a platform feature, policy, ranking behaviour, price or UI.
- `policy_notes[]`: statements about how a platform works right now, with the platform and the second in the video.
- `claims[]` typed as stat, policy, algorithm, result, opinion or prediction.
- `on_screen[]`: what the frames show that the audio does not say. Edward often shows a regex, a menu path or a result on screen.

### Tree

One call with every video as a line (code, date, topic path, title, tactic names) designs 4 to 12 branches, 3 to 12 topics each, and optional subtopics. Placement runs in batches of 60 videos, 1 to 3 nodes each, using node paths like `seo/google-search-console`. A video the AI skips goes to the branch whose name matches its top topic. After the first build, syncs place only new videos; `--rebuild-tree` starts over.

Branches are framed as jobs a user wants done, because each branch becomes a skill and a skill's description has to match how people ask.

### Graph

`graph.py` writes graphify's `graph.json` (node-link format) straight from the analyses, with no extra AI calls. Node types: creator, topic (tree nodes), video, tactic, tool, platform and month. Tools and platforms are shared nodes, which links a tactic to every other video that uses the same tool. `graphify cluster-only` then adds communities, `GRAPH_REPORT.md` and `graph.html`, and `graphify query`, `explain` and `path` work on the file.

### Skills

The rules come from two sources.

Anthropic's skill guide: a folder with `SKILL.md` (exact name), `scripts/`, `references/` and `assets/`, and no README inside the skill. Frontmatter has a kebab-case `name` without "claude" or "anthropic", and a `description` under 1024 characters with no angle brackets that says what the skill does and when to use it. Critical instructions go at the top, detail moves to references, error handling and examples are included, and triggering, functional and baseline tests are kept.

Uber's post: steps are numbered with one objective each and a way to check them, a troubleshooting table where "try again" does not count as a fix, code instead of model calls for deterministic lookups, eval sets per skill, and a linter for these checks.

How insta2skill applies them:

- Frontmatter is assembled in code (the description goes through `json.dumps`), so YAML can't break.
- `references/` are generated from the analyses, so coverage is complete regardless of what the model writes. The model writes only `SKILL.md` and `evals/evals.json`.
- The branch material sent to the model is capped at 350,000 characters, newest first; anything past the cap is still in `references/`.
- `lint()` checks name, description length and characters, line count, numbered steps, a Troubleshooting section, at least one `(CODE, YYYY-MM-DD)` citation, no em dashes, and that every linked reference file exists. One fix pass runs on failure, and remaining problems are logged.
- Each branch skill is fingerprinted (its videos' analyses, its tree node, the prompt version) in the `stages` table, so a sync rewrites only the branches that changed.
- The router skill is written without AI: a branch table, the most recent videos, the search commands, and a troubleshooting table. It carries `scripts/kb.py` and `assets/kb.sqlite`, and branch skills point to it with `../<router>/scripts/kb.py`.

### Dates

Instagram has no edit history for advice, and SEO rules change several times a year, so every layer keeps dates:

- Every citation is `(CODE, YYYY-MM-DD)`, and tactics add the time in the video.
- `timeline.md` and each branch's `references/timeline.md` run oldest first, so a change in advice shows up as a later entry.
- `rules.md` groups platform statements and time-sensitive tactics by platform, newest first.
- Each skill opens with the same rules: give the date, prefer newer sources, flag time-sensitive tactics older than 12 months, and say when a question falls after the knowledge base's end date.
- `kb.py` prints each result's age next to its date.
- `stats` keeps every sync's numbers, so performance can be read over time.

## Failure handling

| Problem | What happens |
|---|---|
| scraper 5xx or timeout | retried 5 times with backoff, 10 s up to 120 s |
| degraded page | asked again up to 8 times; discovery is not marked complete |
| discovery fails partway | workers keep processing what is known; the next run resumes from the saved cursor |
| expired CDN link | fresh links from `posts/details`, one more try |
| a job raises | back in the queue after 30 s, 60 s, 120 s; failed after 4 tries; `retry` re-queues |
| process killed | jobs left `running` go back to `queued` at the next start |
| two runs for one creator | a lock file with the pid refuses the second |
| skill fails lint | one fix pass, then logged |

## Not built

- Comments are not read, by choice.
- Long videos are cut into fixed 100-second windows for ASR. Cutting at silences, as course2skill does, matters only for videos much longer than a reel.
- No A/B or blind evaluation runs automatically. `evals/evals.json` holds the test prompts; running them with and without the skill, as Uber does, is a manual step for now.

The phase two list in the README's TODO section tracks the gaps found after the first full build: the unfinished posts grid, failed posts, the frame cap, carousel slides and stats over time.
