# insta2skill

insta2skill turns everything an Instagram creator has posted into a dated knowledge base and a set of agent skills. It downloads every reel, transcribes it on your Mac, captures the frames where the picture changes, and has an AI study each video. Then it sorts the videos into a topic tree and writes skills that Claude Code, Codex or any other agent can load. Every tactic in them links back to the video it came from and carries that video's date, because platform rules and SEO advice go out of date.

**Before:**
> A creator's profile with 2,400 reels posted over four years. The tactic you half remember is in one of them. You don't know which one, and you can't tell whether it still works.

**After:**
> **You:** What does this creator say about finding keywords I almost rank for?
>
> **Agent:** Filter Search Console to queries in positions 11 to 20, sort by impressions, and add those exact phrases to the page's title and first paragraph ([CODE](https://www.instagram.com/reel/CODE/), 2025-03-14). That video is 20 months old, so check the Search Console menus before you follow it.

(An illustrative answer. Real answers cite real videos.)

A first full run on one creator's 2,413 reels produced 13 topic skills, 80 topic playbooks, a router skill, and a search index over 2,867 step-by-step tactics and 1,725 dated platform rules.

## What makes the skills useful

1. **Every fact has a date and a link.** Citations look like `([CODE](https://www.instagram.com/reel/CODE/), 2025-03-14)`, and every skill tells the agent to show that link whenever it uses the fact.
2. **Newer beats older.** When two videos disagree, the skills follow the newer one and say the advice changed. Time-sensitive tactics older than 12 months are flagged for checking.
3. **Nothing is summarized away.** Each topic playbook covers every video on its topic. The master skill lists the few videos that sit in no playbook, and every video's note and full transcript ships with the skills.
4. **The agent can see the video.** Key frames are kept with each transcript and named by time (`t01m05s.jpg` is the frame at 1:05), so an agent can read on-screen text, settings and prompts that were never said out loud.
5. **Search is code.** `scripts/kb.py` (standard library only) searches every video, tactic and rule, so the agent reads search results instead of loading thousands of notes.

## Installation

Requirements: macOS on Apple Silicon (for local speech to text), Python 3.12+, `ffmpeg` and `uv`.

```sh
brew install ffmpeg uv
uv sync --extra asr          # Qwen3-ASR on MLX for local speech to text
cp .env.example .env         # then fill in the scraper settings
uv run insta2skill doctor
```

### Getting the videos

insta2skill reads Instagram through [omkarcloud/instagram-scraper](https://github.com/omkarcloud/instagram-scraper). Run the scraper and point insta2skill at it:

```sh
INSTAGRAM_SCRAPER_URL=http://localhost:8000    # in .env
```

Videos download straight from Instagram's CDN. Stored links expire after a few days, so a download that hits a 403 or a connection reset fetches fresh links for that post and tries again. When the scraper returns a stripped page (no dates, no video links, no next cursor), insta2skill asks again, so a bad answer never ends discovery early or overwrites good data. Instagram rate limits heavy use; when it does, stop the run and resume it later from the same page.

### AI backends

| `--ai` | How it runs | Setup |
|---|---|---|
| `claude` (default) | `claude -p` with structured output; reads frames with its Read tool | `claude` on PATH |
| `anthropic` | Messages API, frames sent inline | `ANTHROPIC_API_KEY`, optional `ANTHROPIC_BASE_URL` |
| `openai` | any OpenAI-compatible `/chat/completions` | `OPENAI_API_KEY`, optional `OPENAI_BASE_URL`, `OPENAI_MODEL` |

By default Sonnet studies each video and places it in the tree, and Opus designs the tree and writes the skills. `--model` and `--skill-model` change those. When a base URL points somewhere other than the provider's own host, the key is also sent as `Authorization: Bearer`, so gateways and proxies work.

## Usage

Build the knowledge base for one creator:

```sh
uv run insta2skill run <user>
```

To try the pipeline on a few videos first, add `--limit 3`; a later run without it processes the rest. To fetch and transcribe everything before spending anything on AI, run `--steps download,transcribe,frames` first.

Install the skills into Claude Code:

```sh
uv run insta2skill export <user> --to ~/.claude/skills
```

Then ask in plain language: "what does this creator say about Search Console regex filters?" or "what changed in their advice this year?". The router skill picks the right topic skill, and for anything else it searches:

```sh
python3 scripts/kb.py search "regex search console"
python3 scripts/kb.py latest --days 90
python3 scripts/kb.py video CODE          # link, note, transcript and frames for one video
python3 scripts/kb.py transcript CODE     # the full timestamped transcript
python3 scripts/kb.py rules google
python3 scripts/kb.py top --by plays
```

### A bundle for any project or agent

`insta2skill bundle` writes one self-contained folder you can drop into any project or hand to any agent:

```sh
uv run insta2skill bundle <user> --to my-skills --name my-skills
my-skills/install.sh --user --link                # every project, through ~/.claude/skills
my-skills/install.sh --project ../my-app          # one project, in its .claude/skills
claude plugin marketplace add ./my-skills && claude plugin install my-skills@my-skills   # or as a plugin
```

The bundle holds:

- every skill, plus a master skill that indexes all of them, with each playbook's video count and date range
- each video's note, timestamped transcript and key frames
- `sources.csv`, mapping every video code to its date, title, link and files
- the knowledge graph
- `AGENTS.md` and `CLAUDE.md` with the same rules, for Codex, Cursor and other agents
- a Claude Code plugin and marketplace manifest

Without `--name`, the bundle is named `<user>-skills`. Key frames stay in the local folder; the bundle's `.gitignore` keeps them out of git. The `--link` install makes symlinks, so running `bundle` again updates every project at once. Don't combine the user install with the plugin, or each skill shows up twice.

### Keeping it current

```sh
uv run insta2skill sync <user>
```

`sync` reads from the newest reel and stops at the first page with nothing new. It processes the new videos, places them in the existing tree, and rewrites only the playbooks and skills whose videos changed; each one's input is fingerprinted, so unchanged skills cost nothing. `stats-refresh` records today's plays, likes and comments for every reel, so `stats.md` can show which videos are still growing. To redesign the tree from scratch, run `insta2skill stage <user> tree skills export --rebuild-tree`.

### Pause and resume

Every step is resumable. Discovery saves its cursor after each page, and each video moves through a queue of jobs (`download`, `transcribe`, `frames`, `analyze`), each retried with backoff.

```sh
insta2skill pause <user>      # from any terminal: finish the current jobs, then stop
insta2skill resume <user>     # continue where it stopped
insta2skill status <user> --errors
insta2skill retry <user>      # re-queue failed jobs
```

Ctrl-C once does the same as `pause`; a second Ctrl-C stops immediately, and the next run puts the interrupted jobs back in the queue. A lock file stops two runs from working on the same creator. When the AI usage limit is reached, the run puts its jobs back and stops cleanly, and `scripts/session.sh` waits and continues, so long runs can go unattended overnight (see [docs/phase-two.md](docs/phase-two.md)).

## How it works

1. **Discover.** Page through the reels tab (and with `--include-posts`, the posts grid, including carousels) and store every post's full scraper record.
2. **Download and transcribe.** Fetch each video and transcribe it locally with word timestamps.
3. **Frames.** Capture a frame at each scene change, so on-screen text, menus and results are kept.
4. **Analyze.** The AI reads the caption, transcript and frames, and writes a structured note: tactics with steps, tools and numbers, platform rules, quotes, what the frames show, and whether each tactic is time-sensitive.
5. **Tree and graph.** The AI designs a topic tree (branches, topics, subtopics) and places every video in it. A knowledge graph links topics, tools and tactics.
6. **Skills.** One skill per branch, a playbook per topic, a router skill with the search database, and dated overview files: `tree.md`, `timeline.md`, `whats-new.md`, `rules.md` and `stats.md`.

The skill format follows Anthropic's *Complete Guide to Building Skills for Claude* and the lessons in Uber's post on evaluating a million skill invocations a month:

- **Progressive disclosure.** Frontmatter stays a few hundred characters, `SKILL.md` stays under 500 lines, and full detail lives in `references/`, which the agent reads only when it needs it.
- **Descriptions that trigger.** Each description says what the skill does and when to use it, names the phrases users say, ends with a "Not for ..." line, stays under 1024 characters and has no angle brackets. Skill names are kebab-case and never contain "claude" or "anthropic".
- **Procedures an agent can follow.** Numbered steps with one objective each, exact settings and numbers, a way to check each step worked, and a troubleshooting table of problem, cause and fix.
- **Evals and a linter.** Each skill ships `evals/evals.json` with prompts that should trigger it, near misses that should not, and functional tests listing facts the answer must include. A linter checks the hard rules; a skill that fails gets one fix pass.

### Writing the skills with agents

The `skills` and `playbooks` stages write with one model call each. For large creators, coding agents such as Claude Code subagents can write them instead, which gives longer playbooks:

1. `insta2skill stage <user> skills-prep playbooks-prep` writes an agent brief for each branch skill (`skills/<name>/_work/brief.md`) and for each topic whose videos changed (`skills/<name>/_playbooks_work/`).
2. An agent reads each brief and writes the files it names, running the linter until it passes.
3. `insta2skill stage <user> playbooks-finish skills-finish export` records each playbook, adds the dated sources tables, assembles every `SKILL.md`, and builds the router and the search database.

## Output

`data/<user>/kb/` holds:

| Path | Contents |
|---|---|
| `README.md`, `AGENTS.md` | how a person or an agent finds their way around |
| `tree.md` | the topic tree with video counts and date spans |
| `timeline.md`, `whats-new.md` | every video by month, and the last 90 days |
| `rules.md` | dated platform rules and every time-sensitive tactic, by platform |
| `stats.md` | top videos by plays, likes and comments, by branch, type and month, and which ones are still growing |
| `videos/<date>_<code>/` | `note.md`, `analysis.json`, `transcript.json`, `metadata.json`, `frames/` |
| `skills/<user>-playbook/` | router skill with `scripts/kb.py` and the search database |
| `skills/<user>-<branch>/` | one skill per branch: `SKILL.md`, `references/topics/`, `references/playbooks/`, `evals/evals.json` |
| `knowledge-graph/` | `graph.json`, plus `graph.html` and `GRAPH_REPORT.md` when graphify is installed |
| `kb.sqlite` | full-text search over videos, tactics and rules, plus every stats snapshot |

All pipeline state lives in `data/insta2skill.db` (SQLite in WAL mode): discovery cursors, every post with its stats history, the job queue, and the topic tree.

## Commands

```sh
insta2skill run <user> [--limit N] [--steps ...] [--no-asr] [--include-posts] [--jobs 4]
insta2skill sync <user>
insta2skill pause [user] | resume <user> | status [user] [--errors] | retry <user> [--kind K]
insta2skill redo <user> transcribe|frames|analyze [--capped N]   # run a step again for every video
insta2skill stats-refresh <user>                     # record today's plays, likes and comments
insta2skill stage <user> tree graph skills export [--rebuild-tree]
insta2skill stage <user> playbooks | skills-prep | skills-finish | playbooks-prep | playbooks-finish
insta2skill export <user> [--to ~/.claude/skills]
insta2skill bundle <user> --to DIR [--name NAME] [--author NAME]
insta2skill doctor
```

`--no-asr` skips speech to text and works from captions and frames only. `--include-posts` also reads photo and carousel posts; their images go to the AI in place of frames.

## Privacy and cost

- Downloads, transcription and frame capture run on your machine.
- Captions, transcripts and frames go only to the AI backend you choose.
- The AI study of each video is the main cost. Run `--steps download,transcribe,frames` first, then `--limit` to check the output. Each run ends with its number of AI calls and, with the claude CLI, its cost.
- Use it on content you have the right to study, and check before you share an export or a bundle: it contains the creator's transcripts and frames.

## Roadmap

- **Sharper frames.** A hybrid frame picker (scene changes plus at least one frame every few seconds, grabbed just after each cut, up to 20 frames at 720 px), so text overlays and screen recordings are read in full. The `frames` session and `redo <user> frames --capped N` exist; see [docs/phase-two.md](docs/phase-two.md#later-sharper-frames).
- **Better speech recognition.** Split audio at silences instead of fixed 100-second windows, and pass a glossary of tool names as context.
- **Fact-level playbook checks.** Compare each playbook with the per-video tactics and list the ones it leaves out. Today's check proves every video is cited, not that every tactic made it in.

## Development

```sh
uv sync --extra asr --group dev
uv run pytest
```

The design notes are in [docs/design.md](docs/design.md).
