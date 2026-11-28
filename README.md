# insta2skill

Turn every video an Instagram creator has posted into a dated knowledge base and a tree of agent skills.

```sh
insta2skill run edward.builds
```

It finds every reel, downloads it, transcribes it on your Mac with word timestamps, grabs the frames where the picture changes, and has an AI study each video together with its caption and frames. It then sorts everything into a knowledge tree, builds a knowledge graph, and writes one agent skill per branch of the tree, plus a router skill that searches the whole collection. Every tactic carries the date of the video it came from, because platform rules, ranking and SEO advice change.

## What you get

`data/<creator>/kb/` holds:

| Path | Contents |
|---|---|
| `README.md`, `AGENTS.md` | how a person or an agent should find their way around |
| `tree.md` | the knowledge tree: branches, topics, subtopics, video counts and date spans |
| `timeline.md` | every video by month, oldest first, so you can see advice change |
| `whats-new.md` | the last 90 days |
| `rules.md` | dated statements about platform rules and every time-sensitive tactic, by platform |
| `stats.md` | plays, likes and comments: top videos, by branch, by content type, by month |
| `videos/<date>_<code>/` | `note.md` (tactics with steps, tools, numbers, quotes, on-screen text, transcript), `analysis.json`, `transcript.json`, `metadata.json`, `frames/` |
| `skills/<creator>-playbook/` | router skill with `scripts/kb.py` and the search database |
| `skills/<creator>-<branch>/` | one skill per branch: `SKILL.md`, `references/topics/*.md`, `references/timeline.md`, `references/videos.md`, `evals/evals.json` |
| `knowledge-graph/graphify-out/` | `graph.json` (plus `graph.html` and `GRAPH_REPORT.md` when graphify is installed) |
| `kb.sqlite` | full-text search over transcripts, tactics and rules, plus every stats snapshot |

Install the skills into Claude Code:

```sh
insta2skill export edward.builds --to ~/.claude/skills
```

Then ask Claude things like "what does Edward Sturm say about Search Console regex filters?" or "what changed in his Instagram advice this year?". The router skill picks the branch skill, and for anything else it runs `scripts/kb.py`:

```sh
python3 scripts/kb.py search "regex search console"
python3 scripts/kb.py latest --days 90
python3 scripts/kb.py video DLdc7-KM3ux
python3 scripts/kb.py rules google
python3 scripts/kb.py top --by plays
python3 scripts/kb.py transcript DLdc7-KM3ux
```

### A bundle for any project or agent

`insta2skill bundle` writes a self-contained folder: every skill, a master skill that indexes all of them (each topic playbook with its video count and dates, plus the videos that sit in no playbook), every video's note and timestamped transcript, the knowledge graph, `AGENTS.md` for other agents, and a Claude Code plugin manifest.

```sh
insta2skill bundle edward.builds --to ebskills
ebskills/install.sh --user --link                 # every project, through ~/.claude/skills
ebskills/install.sh --project ../my-app           # one project, in its .claude/skills
claude plugin marketplace add ./ebskills && claude plugin install ebskills@ebskills   # or as a plugin
```

Every citation in the bundle links to its source video, and every skill, `AGENTS.md` and the bundle README carry the rule that an answer shows the video link for each fact it gives. `library/sources.csv` in the master skill maps every video code to its link.

The `--link` install makes symlinks, so running `bundle` again updates every project at once. Don't use the user install and the plugin together, or each skill shows up twice.

## Quick start

```sh
brew install ffmpeg uv
uv sync --extra asr          # Qwen3-ASR on MLX for local speech to text (Apple Silicon)
cp .env.example .env         # then fill in the scraper settings
uv run insta2skill doctor
uv run insta2skill run edward.builds
```

The default AI backend is the `claude` CLI: Sonnet studies each video and places it in the tree, and Opus designs the tree and writes the skills. `--model` and `--skill-model` change those choices, and `--ai anthropic` or `--ai openai` use an API key instead (see below).

## Getting the videos

insta2skill reads Instagram through [omkarcloud/instagram-scraper](https://github.com/omkarcloud/instagram-scraper). Run it one of two ways:

- **Through Scrapebox.** Set `SCRAPEBOX_URL` and `SCRAPEBOX_API_KEY`. Calls go to `/api/scrapers/instagram-scraper/call/...`, and `SCRAPEBOX_PROXY` picks the proxy route for each call (`auto` tries a direct connection first, then the proxy pools). A read-scope API key is enough.
- **Self-hosted.** Run the scraper yourself and set `INSTAGRAM_SCRAPER_URL=http://localhost:8000`.

Videos download straight from Instagram's CDN. Stored links expire after a few days, so a download that hits a 403 fetches fresh links for that post and tries again.

The free proxy route sometimes answers with a stripped page: no dates, no video links and no next cursor. insta2skill spots that and asks again, so a bad answer never ends discovery early or gets stored over good data.

## Pause, resume and the queue

Everything is resumable. All state lives in `data/insta2skill.db` (SQLite, WAL mode):

- `creators` keeps the discovery cursor for each feed, saved after every page, so a stopped run picks up at the same page.
- `videos` holds every reel with its full scraper record. `stats` adds a row of plays, likes and comments for every video at every sync, so you can see how a video's numbers grew.
- `jobs` is the queue: one row per video per step (`download`, `transcribe`, `frames`, `analyze`). A finished step queues the next one. A failed step retries with backoff (30 s, 60 s, 120 s) and is marked failed after 4 tries.
- `tree_nodes` and `video_nodes` hold the knowledge tree and where each video sits in it.

```sh
insta2skill pause edward.builds    # from any terminal: finish the current jobs, then stop
insta2skill resume edward.builds   # continue where it stopped
insta2skill status edward.builds --errors
insta2skill retry edward.builds    # re-queue failed jobs
```

Ctrl-C once does the same as `pause`. Pressing it again stops immediately, and the next run puts the interrupted jobs back in the queue. A lock file stops two runs from working on the same creator.

To fetch and transcribe everything before spending anything on AI:

```sh
insta2skill run edward.builds --steps download,transcribe,frames
insta2skill run edward.builds      # later: analysis, tree, graph, skills, export
```

To try the whole pipeline on a few videos first, use `--limit 3`. A later run without `--limit` processes the rest.

## Keeping it current

```sh
insta2skill sync edward.builds
```

`sync` reads from the newest reel and stops at the first page with nothing new. It processes the new videos, places them in the existing tree, and rewrites only the skills whose branch changed. Each skill's input is fingerprinted, so unchanged skills cost nothing. To design the tree again from scratch, run `insta2skill stage edward.builds tree skills export --rebuild-tree`.

## How the skills are built

The skill format follows Anthropic's *Complete Guide to Building Skills for Claude* and the lessons in Uber's post on evaluating a million skill invocations a month:

- **Progressive disclosure.** Each skill's frontmatter is a few hundred characters. `SKILL.md` stays under 500 lines, and the full detail for every topic lives in `references/topics/*.md`, which the agent reads only when it needs them.
- **Descriptions that trigger.** Each description says what the skill does and when to use it, names the creator and the phrases users say, ends with a "Not for ..." line, stays under 1024 characters, and contains no angle brackets. Skill names are kebab-case and never contain "claude" or "anthropic".
- **Procedures an agent can follow.** Numbered steps, one objective per step, exact settings and numbers, how to check each step worked, and a troubleshooting table of problem, cause and fix.
- **Dates first.** Each skill opens with a section on checking dates: follow the newer video when two disagree, give the date with any advice, and treat time-sensitive tactics older than 12 months as unverified.
- **Code for lookups.** Search runs in `scripts/kb.py` (standard library only), so the agent reads search results instead of loading every note.
- **Nothing lost.** Reference files are generated from the per-video analyses, so every tactic, step and number is in a skill even if the AI-written `SKILL.md` leaves it out.
- **Topic playbooks.** Each of the tree's topics also gets `references/playbooks/<topic>.md`, written from all of that topic's material with no cap: every tactic with its steps, a numbers table, a dated "What changed over time" list, and a sources table with each video's posting time in UTC. The branch `SKILL.md` links to them.
- **Evals and a linter.** Each skill ships `evals/evals.json` with prompts that should trigger it, near misses that should not, and functional tests with facts the answer must include. A linter checks the guide's hard rules plus numbered steps, a troubleshooting section, citations and links to reference files. A skill that fails gets one fix pass.

### Writing the skills with agents

The default `skills` stage writes each `SKILL.md` with one model call. For large creators you can hand the writing to coding agents (for example Claude Code subagents) instead:

1. `insta2skill stage <user> skills-prep` writes each branch's references and an agent brief at `skills/<name>/_work/brief.md`.
2. An agent reads the brief and writes `description.txt`, `body.md` and `evals.json` next to it, running the linter until it passes.
3. `insta2skill stage <user> playbooks-prep` writes a brief in `skills/<name>/_playbooks_work/` for each topic whose videos changed since its playbook was written. An agent writes each playbook to the path the brief names, and `playbooks-finish` records it and adds the dated sources table.
4. `insta2skill stage <user> playbooks-finish skills-finish export` adds the dated sources tables, assembles every `SKILL.md`, builds the router and the search database, and exports.

## AI backends

| `--ai` | How it runs | Setup |
|---|---|---|
| `claude` (default) | `claude -p` with structured output; reads video frames with its Read tool | `claude` on PATH |
| `anthropic` | Messages API, frames sent inline | `ANTHROPIC_API_KEY`, optional `ANTHROPIC_BASE_URL` |
| `openai` | any OpenAI-compatible `/chat/completions` | `OPENAI_API_KEY`, optional `OPENAI_BASE_URL`, `OPENAI_MODEL` |

When a base URL points somewhere other than the provider's own host, the key is also sent as `Authorization: Bearer`, so gateways and proxies work.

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
insta2skill bundle <user> --to DIR [--name ebskills] [--author NAME]
insta2skill doctor
```

`--no-asr` skips speech to text and works from captions and frames only. `--include-posts` also reads photo and carousel posts; their images go to the AI in place of frames.

## Privacy and cost

- Downloads, transcription and frame capture run on your machine.
- Captions, transcripts and frames go only to the AI backend you choose.
- The AI study of each video is the main cost. Running `--steps download,transcribe,frames` first, then `--limit` to check the output, keeps surprises small. The end of each run reports the number of AI calls and, with the claude CLI, the cost.
- Use it on content you have the right to study, and check before you share an export: it contains the creator's transcripts and frames.

## TODO: next version

Phase two ran on 2026-11-28 against @edward.builds: 2,413 analyzed videos (2022-11-25 to 2026-11-26). The `tree` session placed the one new video, only the playbook and branch skill it touched were rewritten (by Sonnet subagents, with an expansion pass), and the 14 skills were exported and installed. Instagram rate limited the scraper for most of the day, so these were left for the next version:

- [ ] **Finish the posts grid** (`fetch`). Paging stopped on rate limits; it resumes from the saved page.
- [ ] **Process the 25 waiting posts** (`fetch`). 20 are queued (3 of them new reels found by `stats`) and 5 failed on rate limits; `fetch` re-queues the failed ones first. Then run `tree` and the skills route again.
- [ ] **Stats over time** (`stats`). The 2026-11-28 pass recorded about 660 reels (back to mid 2025) before Instagram answered 401; it resumes from its saved page. Run it again weekly for growth data. `SCRAPEBOX_PROXY=auto` (direct first) pages about 25 times faster than the free proxy pool while Instagram allows it.

Parked, not in the plan for now:

- **Sharper frames** (`frames`). 960 videos hit the old cap of 8 frames at 540 px, and 530 more got only 1 to 3 frames because text overlays and scrolling do not count as scene changes. See [docs/phase-two.md](docs/phase-two.md#later-sharper-frames) for the measurements and the planned hybrid picker.
- **Better speech recognition** (not built). Split on silence instead of fixed 100-second windows, and pass a glossary of tool names as context.
- **Fact-level coverage checks for playbooks** (not built). The current check proves every video is cited, not that every tactic made it in.

Run the sessions one at a time when Instagram is not rate limiting (`scripts/session.sh fetch|stats|tree|skills <user>`); [docs/phase-two.md](docs/phase-two.md) explains each one.

## Development

```sh
uv sync --extra asr --group dev
uv run pytest
```

The design notes are in [docs/design.md](docs/design.md).
