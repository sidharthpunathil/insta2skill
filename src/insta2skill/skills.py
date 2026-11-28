"""The skill tree: one router skill for the creator plus one skill per knowledge-tree branch.

Follows Anthropic's skill guide (kebab-case names, a description that says what and when in
under 1024 characters, no angle brackets in frontmatter, a focused SKILL.md with references/
loaded on demand) and Uber's lessons (numbered steps with checks, a troubleshooting table,
code over model calls for lookups, evals per skill, a linter).

References are generated from the data, so nothing a video taught is lost; the AI writes only
each branch's SKILL.md synthesis and its eval prompts.
"""

import json
import re
import shutil
from datetime import date
from pathlib import Path

from . import corpus
from .ai import AI
from .config import log, mmss, slug

PROMPT_VERSION = "1"
MAX_DIGEST = 350_000  # characters of branch material sent in one call
MAX_LINES = 500

FRESHNESS = """## Critical: check the date of everything

- Every fact here comes from a dated video. Platforms change their rules, ranking and UI often.
- Say the date when you give advice, like "as of 2025-06 ({code_hint})".
- When two videos disagree, follow the newer one and mention that the advice changed.
- Treat time-sensitive tactics older than 12 months as unverified: tell the user to check them first.
- Nothing after {as_of} is covered. Say so when the user asks about newer changes."""

SKILL_SCHEMA = {
    "type": "object", "required": ["description", "body", "evals"],
    "properties": {
        "description": {"type": "string", "description": "what the skill does + when to use it, trigger phrases, "
                                                         "negative triggers; under 900 characters; no angle brackets"},
        "body": {"type": "string", "description": "SKILL.md body in Markdown, without frontmatter"},
        "evals": {"type": "object", "required": ["should_trigger", "should_not_trigger", "functional"], "properties": {
            "should_trigger": {"type": "array", "items": {"type": "string"}},
            "should_not_trigger": {"type": "array", "items": {"type": "string"}},
            "functional": {"type": "array", "items": {"type": "object", "required": ["prompt", "must_include"],
                                                      "properties": {"prompt": {"type": "string"},
                                                                     "must_include": {"type": "array",
                                                                                      "items": {"type": "string"}}}}},
        }},
    },
}


def skill_name(*parts) -> str:
    name = slug("-".join(parts), 64)
    return re.sub(r"(claude|anthropic)", "x", name)  # reserved words in skill names


# ---------- deterministic references ----------

def tactic_md(v: corpus.Video, t: dict) -> list[str]:
    flag = f" **Time-sensitive** ({t['why_time_sensitive']})." if t["time_sensitive"] else ""
    out = [f"#### {t['name']} {v.cite(t['t'])}", "", f"Goal: {t['goal']}.{flag}", ""]
    out += [f"{i}. {s}" for i, s in enumerate(t["steps"], 1)]
    if t["tools"]:
        out += ["", f"Tools: {', '.join(t['tools'])}"]
    if t["numbers"]:
        out += [f"Numbers: {'; '.join(t['numbers'])}"]
    return out + [""]


def posted(v) -> str:
    """Full posting time, e.g. 2026-09-26 17:55 UTC."""
    return f"{v.published_at[:10]} {v.published_at[11:16]} UTC" if len(v.published_at) >= 16 else v.date


def video_md(v: corpus.Video) -> list[str]:
    a = v.a
    out = [f"### {a['title']}", "",
           f"[{v.code}]({v.link}) · posted {posted(v)} · {v.plays:,} plays · note: `kb/videos/{v.date}_{v.code}/note.md`", "",
           a["summary"], ""]
    for t in a["tactics"]:
        out += tactic_md(v, t)
    if a["policy_notes"]:
        out += [f"Platform rules as of {v.date}:"] + [f"- {p['platform']}: {p['note']} [{mmss(p['t'])}]"
                                                      for p in a["policy_notes"]] + [""]
    if a["warnings"]:
        out += ["Warnings:"] + [f"- {w}" for w in a["warnings"]] + [""]
    return out


def write_references(folder: Path, branch: dict, topics: list[dict], videos_by_node: dict, all_videos: list):
    ref = folder / "references"
    if (ref / "topics").exists():  # playbooks/ (agent-written) survive a rebuild
        shutil.rmtree(ref / "topics")
    (ref / "topics").mkdir(parents=True)
    files = []
    for t in topics:
        vids = videos_by_node.get(t["id"], [])
        subs = [s for s in t["children"]]
        if not vids and not any(videos_by_node.get(s["id"]) for s in subs):
            continue
        name = f"topics/{slug(t['name'])}.md"
        out = [f"# {t['name']}", "", t["description"], "",
               "Newest first. Each tactic cites (video code, date, time in video).", ""]
        for v in vids:
            out += video_md(v)
        for s in subs:
            sv = videos_by_node.get(s["id"], [])
            if sv:
                out += [f"## {s['name']}", "", s["description"], ""]
                for v in sv:
                    out += video_md(v)
        (ref / name).write_text("\n".join(out))
        files.append((name, t, len({v.code for v in vids} | {v.code for s in subs for v in videos_by_node.get(s['id'], [])})))
    # Chronological view: the same knowledge ordered by date, oldest first, so changes show up.
    out = [f"# {branch['name']}: timeline", "", "Oldest first. Later entries can replace earlier advice.", ""]
    month = None
    for v in sorted(all_videos, key=lambda v: v.published_at):
        if v.date[:7] != month:
            month = v.date[:7]
            out += [f"## {month}", ""]
        flags = sum(t["time_sensitive"] for t in v.a["tactics"])
        out.append(f"- {posted(v)} [{v.code}]({v.link}) {v.title}" + (f" ({flags} time-sensitive)" if flags else ""))
        for p in v.a["policy_notes"]:
            out.append(f"  - rule: {p['platform']}: {p['note']}")
    (ref / "timeline.md").write_text("\n".join(out) + "\n")
    out = [f"# {branch['name']}: videos", "", "| Posted | Code | Title | Plays | Likes |", "|---|---|---|---|---|"]
    out += [f"| {posted(v)} | [{v.code}]({v.link}) | {v.title.replace('|', '/')} | {v.plays:,} | {v.likes:,} |"
            for v in all_videos]
    (ref / "videos.md").write_text("\n".join(out) + "\n")
    return files


# ---------- AI-written SKILL.md ----------

def digest(videos: list) -> str:
    out = []
    for v in sorted(videos, key=lambda v: v.published_at, reverse=True):
        a = v.a
        out.append(f"### {a['title']} ({v.code}, {v.date}, posted {posted(v)}, {v.plays:,} plays)")
        out.append(a["summary"])
        for t in a["tactics"]:
            ts = f" TIME-SENSITIVE: {t['why_time_sensitive']}" if t["time_sensitive"] else ""
            out.append(f"- Tactic [at {mmss(t['t'])} in video] {t['name']}: {t['goal']}.{ts}")
            out += [f"  {i}. {s}" for i, s in enumerate(t["steps"], 1)]
            if t["tools"] or t["numbers"]:
                out.append(f"  tools: {', '.join(t['tools'])} | numbers: {'; '.join(t['numbers'])}")
        out += [f"- Rule ({p['platform']}): {p['note']}" for p in a["policy_notes"]]
        out += [f"- Warning: {w}" for w in a["warnings"]]
        out.append("")
    return "\n".join(out)


def skill_prompt(creator, name, router, branch, refs, material, as_of, date_from, count) -> str:
    ref_list = "\n".join(f"- references/{f} ({t['name']}, {n} videos)" for f, t, n in refs)
    return f"""Write an agent skill from the knowledge of @{creator}'s Instagram videos.

Skill name: {name}
Branch: {branch['name']}: {branch['description']}
Material: {count} videos from {date_from} to {as_of}, newest first, below.

Return JSON with:
1. description: what the skill does and when to use it, in under 900 characters. Name the creator,
   the jobs it helps with and the phrases a user would say ("how do I...", tool names). End with
   one negative trigger ("Not for ..."). No angle brackets.
2. body: the SKILL.md body in Markdown (no frontmatter), under 400 lines, for an LLM reader:
   - "# <title>" then one line on what this covers and the date range.
   - Start with this section verbatim, filling the braces:
{FRESHNESS.format(code_hint="video CODE", as_of=as_of)}
   - "## When to use" with the user goals this serves.
   - "## Core principles": the creator's recurring beliefs and rules of thumb, each cited.
   - "## Procedures": the main workflows as numbered steps. Each step has one objective, exact
     settings, prompts, regexes and numbers from the videos, and how to check it worked. Use
     if/then rules where the creator gives them. Merge videos that teach the same thing and keep
     the newest version, noting what changed and when.
   - "## Numbers and thresholds": a table of every figure with its source and date.
   - "## What changed over time": dated list of advice or platform rules that shifted.
   - "## Troubleshooting": a table Problem | Likely cause | Fix, from the creator's warnings and
     mistakes. "Try again" is not a fix.
   - "## Examples": 2-3 of "User says: ... / Actions: ... / Result: ...".
   - "## References": list the reference files below and say when to read each one.
   - "## Search everything": tell the agent to run `python3 ../{router}/scripts/kb.py search "<words>"`
     (also `latest`, `video CODE`, `tactics TOOL`, `rules PLATFORM`) for anything not in this file.
   Cite every fact as (CODE, YYYY-MM-DD). Never invent; use only the material. No em dashes.
3. evals: 6 prompts that should trigger this skill, 4 that should not (near misses that belong
   to other topics), and 4 functional tests: a user prompt plus facts the answer must include.

Reference files in this skill:
{ref_list}

Material:
{material}
"""


def lint(name: str, description: str, body: str, folder: Path) -> list[str]:
    """Checks the guide's hard rules and Uber's quality checks; returns problems."""
    errs = []
    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name) or re.search(r"claude|anthropic", name):
        errs.append(f"bad name {name!r}")
    if len(description) > 1024:
        errs.append(f"description is {len(description)} chars (max 1024)")
    if re.search(r"[<>]", description):
        errs.append("description has angle brackets")
    lines = body.count("\n") + 1
    if lines > MAX_LINES:
        errs.append(f"body is {lines} lines (max {MAX_LINES}); move detail to references/")
    if not re.search(r"^\s*1\. ", body, re.M):
        errs.append("no numbered steps")
    if "## Troubleshooting" not in body:
        errs.append("no '## Troubleshooting' section")
    if not re.search(r"\([A-Za-z0-9_-]{8,}, \d{4}-\d{2}-\d{2}", body):
        errs.append("no citations like (CODE, YYYY-MM-DD)")
    if "—" in body or "—" in description:
        errs.append("contains em dashes")
    for ref in set(re.findall(r"references/[\w./-]+\.md", body)):
        if not (folder / ref).exists():
            errs.append(f"links to missing file {ref}")
    return errs


def frontmatter(name, description, creator, as_of, date_from, count) -> str:
    return "\n".join([
        "---",
        f"name: {name}",
        f"description: {json.dumps(description, ensure_ascii=False)}",
        "metadata:",
        "  generator: insta2skill",
        f"  source: https://www.instagram.com/{creator}/",
        f"  as-of: \"{as_of}\"",
        f"  covers: \"{date_from} to {as_of}\"",
        f"  videos: {count}",
        f"  version: \"{as_of}\"",
        "---",
        "",
    ])


def branch_videos(branch, topics, videos_by_node):
    ids = {branch["id"]} | {t["id"] for t in topics} | {s["id"] for t in topics for s in t["children"]}
    vids = list({v.code: v for nid in ids for v in videos_by_node.get(nid, [])}.values())
    return sorted(vids, key=lambda v: v.published_at, reverse=True)


def prepare_branch(creator, router, branch, topics, videos_by_node, out_root: Path, as_of):
    """Writes references/ and returns (folder, prompt, meta) for one branch skill; None if it has no videos."""
    name = skill_name(creator, branch["name"])
    folder = out_root / name
    folder.mkdir(parents=True, exist_ok=True)
    vids = branch_videos(branch, topics, videos_by_node)
    if not vids:
        return None
    refs = write_references(folder, branch, topics, videos_by_node, vids)
    material = digest(vids)
    if len(material) > MAX_DIGEST:
        # shortcut: drop the oldest material past the cap; references/ still hold all of it.
        material = material[:MAX_DIGEST] + "\n\n(older videos omitted here; they are in references/)"
    date_from = vids[-1].date
    prompt = skill_prompt(creator, name, router, branch, refs, material, as_of, date_from, len(vids))
    meta = {"name": name, "branch": branch["name"], "videos": len(vids), "from": date_from, "to": vids[0].date}
    return folder, prompt, meta


PLAYBOOK_SPEC = """Write a topic playbook for an agent skill, from @{creator}'s Instagram videos.

Topic: {topic}: {description}
Branch skill: {skill}
Material: {count} videos from {date_from} to {as_of}, newest first. This is ALL the material for the topic.

Write Markdown to {out}. Structure:
- "# {topic}: playbook" then one line with the date range and video count.
- "## What this covers" (2-4 lines).
- "## Current best practice": the newest working methods as numbered procedures. Each step has one
  objective, exact settings, prompts, tools and numbers from the videos, and how to check it worked.
- "## All tactics": every distinct tactic in the material, grouped by theme. Merge videos that teach
  the same thing into one entry and cite all of them; keep each tactic's steps and numbers.
- "## Numbers and thresholds": a table Figure | Value | Source.
- "## What changed over time": dated list of advice or platform rules that shifted, oldest first.
- "## Warnings and mistakes".
- "## Open questions / time-sensitive": tactics flagged time-sensitive, with dates, that a user should verify.
Dates: every fact carries its video's date, because SEO advice and Google's policies change often. Cite as
(CODE, YYYY-MM-DD, mm:ss) where mm:ss is where in the video it is said (shown as "at mm:ss in video" in the
material); use (CODE, YYYY-MM-DD) when no time is given. Start every procedure, rule and number with
"As of YYYY-MM-DD" when it is time-sensitive. A sources table with full posting times is appended automatically.
Rules: cover every video in the material; nothing may be dropped (a video with nothing new is still
cited next to the tactic it repeats). Cite every fact as (CODE, YYYY-MM-DD). Never invent. No em dashes
or en dashes. Plain, specific prose. Length follows the material (roughly 4-8 lines per distinct tactic).

Material:
{material}
"""


def playbook_briefs(creator, branch, videos_by_node, out_root: Path, as_of) -> list:
    """One brief per topic with the topic's full material; agents write references/playbooks/<topic>.md."""
    folder = out_root / skill_name(creator, branch["name"])
    work = folder / "_playbooks_work"
    work.mkdir(parents=True, exist_ok=True)
    (folder / "references" / "playbooks").mkdir(parents=True, exist_ok=True)
    made = []
    for t in branch["children"]:
        vids = topic_videos(t, videos_by_node)
        if not vids:
            continue
        out = folder / "references" / "playbooks" / f"{slug(t['name'])}.md"
        brief = work / f"{slug(t['name'])}.md"
        brief.write_text(PLAYBOOK_SPEC.format(
            creator=creator, topic=t["name"], description=t["description"], skill=folder.name,
            count=len(vids), date_from=vids[-1].date, as_of=vids[0].date, out=out, material=digest(vids)))
        made.append((brief, out, len(vids), brief.stat().st_size))
    return made


def sources_table(vids) -> str:
    rows = [f"| {posted(v)} | [{v.code}]({v.link}) | {v.title.replace('|', '/')} | {v.plays:,} |"
            for v in sorted(vids, key=lambda v: v.published_at, reverse=True)]
    return ("\n\n## Sources (every video on this topic)\n\nPosting times are UTC, from Instagram. Newest first.\n\n"
            "| Posted | Video | Title | Plays |\n|---|---|---|---|\n" + "\n".join(rows) + "\n")


def topic_videos(t, videos_by_node):
    vids = list({v.code: v for nid in [t["id"]] + [c["id"] for c in t["children"]]
                 for v in videos_by_node.get(nid, [])}.values())
    return sorted(vids, key=lambda v: v.published_at, reverse=True)


def finish_playbooks(creator, branch, videos_by_node, out_root: Path) -> list:
    """Appends the dated sources table to each agent-written playbook; returns missing ones."""
    folder = out_root / skill_name(creator, branch["name"])
    missing = []
    for t in branch["children"]:
        vids = topic_videos(t, videos_by_node)
        if not vids:
            continue
        f = folder / "references" / "playbooks" / f"{slug(t['name'])}.md"
        if not f.exists():
            missing.append(str(f))
            continue
        text = f.read_text().split("\n\n## Sources (every video on this topic)")[0].rstrip()
        f.write_text(text + sources_table(vids))
    return missing


def playbook_section(folder: Path) -> str:
    books = sorted((folder / "references" / "playbooks").glob("*.md"))
    if not books:
        return ""
    lines = ["", "## Topic playbooks", "",
             "Each topic has a full playbook built from every video on it, with all tactics, numbers and dated changes. "
             "Read the matching one before answering in depth:", ""]
    for b in books:
        first = b.read_text().split("\n", 1)[0].lstrip("# ").strip()
        lines.append(f"- `references/playbooks/{b.name}`: {first}")
    return "\n".join(lines) + "\n"


def save_branch(folder: Path, creator, out: dict, meta: dict, as_of) -> dict:
    """Writes SKILL.md and evals from {description, body, evals}; returns meta with description and lint."""
    description = out["description"].replace("<", "").replace(">", "")[:1024]
    (folder / "SKILL.md").write_text(
        frontmatter(meta["name"], description, creator, as_of, meta["from"], meta["videos"]) + out["body"].strip() + "\n"
        + playbook_section(folder))
    (folder / "evals").mkdir(exist_ok=True)
    (folder / "evals" / "evals.json").write_text(json.dumps(out["evals"], indent=1, ensure_ascii=False))
    return {**meta, "description": description, "lint": lint(meta["name"], description, out["body"], folder)}


def write_branch_skill(ai: AI, creator, router, branch, topics, videos_by_node, out_root: Path, as_of) -> dict:
    prep = prepare_branch(creator, router, branch, topics, videos_by_node, out_root, as_of)
    if not prep:
        return {}
    folder, prompt, meta = prep
    out = ai.ask_json(prompt, SKILL_SCHEMA)
    errs = lint(meta["name"], out["description"], out["body"], folder)
    if errs:
        log(f"  {meta['name']}: fixing {len(errs)} lint problems: {'; '.join(errs)}")
        fix = (f"This SKILL.md failed checks: {'; '.join(errs)}.\nFix only those problems and return the same "
               f"JSON fields.\n\nDescription:\n{out['description']}\n\nBody:\n{out['body']}\n\nEvals:\n"
               f"{json.dumps(out['evals'])}")
        out = ai.ask_json(fix, SKILL_SCHEMA)
    meta = save_branch(folder, creator, out, meta, as_of)
    if meta["lint"]:
        log(f"  {meta['name']}: still has lint problems: {'; '.join(meta['lint'])}")
    return meta


# ---------- the router skill (no AI) ----------

def write_router(creator, full_name, router, branch_skills, nodes, videos, out_root: Path, kb_file: Path,
                 extra_refs: dict):
    folder = out_root / router
    for sub in ("scripts", "assets", "references", "evals"):
        (folder / sub).mkdir(parents=True, exist_ok=True)
    shutil.copy(Path(__file__).parent / "templates" / "kb.py", folder / "scripts" / "kb.py")
    shutil.copy(kb_file, folder / "assets" / "kb.sqlite")
    for name, text in extra_refs.items():
        (folder / "references" / name).write_text(text)
    as_of, date_from = videos[0].date, videos[-1].date
    who = f"{full_name} (@{creator})" if full_name else f"@{creator}"
    topics = ", ".join(s["branch"] for s in branch_skills)
    description = (
        f"Router and search for the knowledge in {who}'s Instagram videos ({len(videos)} videos, "
        f"{date_from} to {as_of}): {topics}. Use when the user asks what {full_name or creator} teaches or "
        f"recommends, asks for the creator's tricks, tactics or tools on these topics, asks what is new or what changed "
        f"recently, or wants a dated source for a claim. Points to the topic skill that fits and searches every "
        f"transcript by date. Not for general questions that do not need this creator's methods."
    )
    if len(description) > 1024:
        description = description[:1000].rsplit(" ", 1)[0] + "."
    rows = [f"| `{s['name']}` | {s['branch']} | {s['videos']} | {s['from']} to {s['to']} |" for s in branch_skills]
    latest = [f"- {v.title} ({v.code}, {v.date})" for v in videos[:12]]
    body = f"""# {who}: knowledge router

Everything {who} taught in {len(videos)} Instagram videos from {date_from} to {as_of}, as a tree of skills.

{FRESHNESS.format(code_hint="video CODE", as_of=as_of)}

## Instructions

1. Pick the branch skill from the table below that matches the user's goal and follow it.
   Check: the branch's description covers the user's request.
2. If no branch fits, or you need a fact the branch skill does not have, search all videos:
   `python3 scripts/kb.py search "<keywords>"`. Check: results show dates and video codes.
3. Read the top result in full: `python3 scripts/kb.py video CODE`.
4. For "what's new" or "what changed" questions run `python3 scripts/kb.py latest --days 90`
   and `python3 scripts/kb.py rules <platform>`, then compare dates.
5. Answer with the method, its source as (CODE, YYYY-MM-DD) and how old it is.

## Branches (one skill each)

| Skill | Branch | Videos | Dates |
|---|---|---|---|
{chr(10).join(rows)}

The full tree with every topic is in `references/tree.md`.

## Most recent videos

{chr(10).join(latest)}

## References

- `references/tree.md`: the knowledge tree with video counts per topic.
- `references/timeline.md`: every video by month, oldest first; read it to see how advice changed.
- `references/whats-new.md`: the last 90 days of videos.
- `references/rules.md`: dated statements about platform rules, ranking and policies.
- `references/stats.md`: what performed best (plays, likes, comments) by topic and over time.

## Search commands

| Command | Use |
|---|---|
| `python3 scripts/kb.py search "words"` | full-text search over transcripts, tactics and rules |
| `python3 scripts/kb.py latest --days 90` | recent videos |
| `python3 scripts/kb.py video CODE` | one video in full |
| `python3 scripts/kb.py tactics TOOL` | tactics that use a tool |
| `python3 scripts/kb.py rules PLATFORM` | dated platform rules |
| `python3 scripts/kb.py timeline 2025` | videos by month |
| `python3 scripts/kb.py top --by plays` | best performing videos |

## Troubleshooting

| Problem | Likely cause | Fix |
|---|---|---|
| `knowledge base not found` | the skill folder was moved without `assets/` | set `INSTA2SKILL_KB` to the kb.sqlite path |
| search returns nothing | the words are not in any transcript | use fewer, simpler words or the tool's name; try `tactics` |
| two videos disagree | the advice changed | follow the newer video and say what changed |
| the user asks about something after {as_of} | the knowledge base ends there | say so; run `insta2skill sync {creator}` to update |
"""
    (folder / "SKILL.md").write_text(frontmatter(router, description, creator, as_of, date_from, len(videos)) + body)
    evals = {
        "should_trigger": [f"What does {full_name or creator} recommend for {s['branch'].lower()}?"
                           for s in branch_skills[:6]] + [f"What's new from {full_name or creator} lately?"],
        "should_not_trigger": ["What's the weather in Paris?", "Write a Python function to sort a list"],
        "functional": [{"prompt": "What did he post most recently?", "must_include": [videos[0].code]}],
    }
    (folder / "evals" / "evals.json").write_text(json.dumps(evals, indent=1, ensure_ascii=False))
    return {"name": router, "description": description, "lint": lint(router, description, body, folder)}


def tree_with_children(nodes):
    by_parent = {}
    for n in nodes:
        by_parent.setdefault(n["parent_id"], []).append({**n, "children": []})
    def attach(n):
        n["children"] = [attach(c) for c in by_parent.get(n["id"], [])]
        return n
    return [attach(b) for b in by_parent.get(None, [])]


def today() -> str:
    return date.today().isoformat()
