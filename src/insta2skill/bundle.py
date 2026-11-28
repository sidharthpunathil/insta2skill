"""A self-contained skills bundle any project or agent can use.

    insta2skill bundle <user> --to <dir> [--name NAME]   (default <user>-skills)

Layout of <dir>:
  .claude-plugin/plugin.json, marketplace.json   install as a Claude Code plugin
  skills/<creator>-master/                         master skill: index of everything, plus
      library/videos/<date>_<code>/note.md, transcript.md   every video's note and transcript
      library/knowledge-graph/                     graph.json and GRAPH_REPORT.md
  skills/<router>/ and skills/<branch>/            the skills from the knowledge base
  AGENTS.md                                        instructions for any LLM agent
  README.md, install.sh                            how to install into a project or a user folder
"""

import csv
import json
import re
import shutil
from pathlib import Path

from . import skills, stages
from .config import log, slug


def mmss(seconds) -> str:
    s = int(seconds or 0)
    return f"{s // 60:02d}:{s % 60:02d}"


def transcript_md(meta: dict, transcript: dict) -> str:
    """Readable transcript: a header, then one "[mm:ss] text" line per segment."""
    head = [f"# Transcript: {meta.get('title') or meta.get('code', '')}", ""]
    for key, label in (("code", "Video"), ("date", "Published"), ("link", "Link")):
        if meta.get(key):
            head.append(f"- {label}: {meta[key]}")
    lines = [f"[{mmss(seg.get('start'))}] {seg.get('text', '').strip()}"
             for seg in transcript.get("segments") or [] if seg.get("text", "").strip()]
    if not lines and transcript.get("text"):
        lines = [transcript["text"].strip()]
    return "\n".join(head + ["", *lines]) + "\n"


CITE = re.compile(r"(?<![\[\w/`-])([A-Za-z0-9_-]{11})(?=, 20\d\d-\d\d-\d\d)")


def linkify(text: str, links: dict) -> str:
    """Turns citations like (CODE, 2025-06-01) into ([CODE](link), 2025-06-01) for known codes."""
    return CITE.sub(lambda m: f"[{m[1]}]({links[m[1]]})" if m[1] in links else m[1], text)


LINK_RULE = "- Show the source video's link with every fact, tactic or number you give, like ([CODE](https://www.instagram.com/reel/CODE/), 2025-06-01), so the user can watch it. Citations here already carry their links: keep them in your answer. If you only have a code, `kb.py video CODE` prints the link."


def add_link_rule(text: str) -> str:
    """Puts the show-the-link rule after the date rule in a skill's "check the date" section."""
    if "Show the source video's link" in text:
        return text
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if line.startswith("- Say the date when you give advice"):
            lines.insert(i + 1, LINK_RULE)
            return "\n".join(lines)
    return text


def linkify_tree(root: Path, links: dict) -> int:
    """Links citations in every Markdown file under root, leaving SKILL.md frontmatter alone."""
    n = 0
    for f in root.rglob("*.md"):
        if f.name == "transcript.md":
            continue
        text = f.read_text()
        head, body = "", text
        if f.name == "SKILL.md" and text.startswith("---\n") and "\n---\n" in text[4:]:
            cut = text.index("\n---\n", 4) + 5
            head, body = text[:cut], text[cut:]
        new = linkify(body, links)
        if f.name == "SKILL.md":
            new = add_link_rule(new)
        if new != body:
            f.write_text(head + new)
            n += 1
    return n


def build(con, creator: str, dest: Path, name: str = "", author: str = "") -> Path:
    kb = stages.kb_dir(creator)
    src_skills = kb / "skills"
    if not src_skills.exists():
        raise SystemExit("No skills yet. Run the stages up to `export` first.")
    nodes, videos, by_node, paths = stages.placement(con, creator)
    router = skills.skill_name(creator, "playbook")
    master = skills.skill_name(creator, "master")
    name = name or skills.skill_name(creator, "skills")
    dest.mkdir(parents=True, exist_ok=True)

    # skills, as exported (agent work folders and generator metadata left out)
    out = dest / "skills"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir()
    for d in sorted(src_skills.iterdir()):
        if d.is_dir():
            shutil.copytree(d, out / d.name, ignore=shutil.ignore_patterns(
                ".insta2skill.json", "_work", "_playbooks_work", ".DS_Store"))

    # library: every video's note and transcript, and the knowledge graph
    lib = out / master / "library"
    notes = frames = 0
    sources = []
    for v in videos:
        folder = kb / "videos" / f"{v.date}_{v.code}"
        if not (folder / "note.md").exists():
            continue
        target = lib / "videos" / folder.name
        target.mkdir(parents=True, exist_ok=True)
        shutil.copy(folder / "note.md", target / "note.md")
        if (folder / "transcript.json").exists():
            meta = {"title": v.title, "code": v.code, "date": v.date, "link": v.link}
            (target / "transcript.md").write_text(
                transcript_md(meta, json.loads((folder / "transcript.json").read_text())))
        images = sorted((folder / "frames").glob("*.jpg")) if (folder / "frames").is_dir() else []
        if images:
            (target / "frames").mkdir(exist_ok=True)
            for img in images:
                shutil.copy(img, target / "frames" / img.name)
        frames += len(images)
        sources.append({"code": v.code, "date": v.date, "posted_utc": v.published_at, "title": v.title,
                        "link": v.link, "plays": v.plays or "",
                        "topics": "; ".join(paths.get(n, "") for n in v.nodes),
                        "note": f"library/videos/{folder.name}/note.md",
                        "transcript": f"library/videos/{folder.name}/transcript.md" if (target / "transcript.md").exists() else "",
                        "frames": f"library/videos/{folder.name}/frames/" if images else "",
                        "frame_count": len(images)})
        notes += 1
    with open(lib / "sources.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(sources[0]) if sources else ["code"])
        w.writeheader()
        w.writerows(sources)
    graph = kb / "knowledge-graph"
    for f in ("graph.json", "GRAPH_REPORT.md"):
        hits = list(graph.rglob(f)) if graph.exists() else []
        if hits:
            (lib / "knowledge-graph").mkdir(parents=True, exist_ok=True)
            shutil.copy(hits[0], lib / "knowledge-graph" / f)

    # master skill
    branches = skills.tree_with_children(nodes)
    rows, books, loose = [], [], []
    placed_in_topic = set()
    for b in branches:
        bname = skills.skill_name(creator, b["name"])
        bvids = skills.branch_videos(b, b["children"], by_node)
        if bvids:
            rows.append(f"| `{bname}` | {b['name']} | {len(bvids)} | {bvids[-1].date} to {bvids[0].date} |")
        for t in b["children"]:
            tv = skills.topic_videos(t, by_node)
            if not tv:
                continue
            placed_in_topic |= {v.code for v in tv}
            book = f"../{bname}/references/playbooks/{slug(t['name'])}.md"
            if (out / bname / "references" / "playbooks" / f"{slug(t['name'])}.md").exists():
                books.append(f"| {b['name']} | {t['name']} | `{book}` | {len(tv)} | {tv[-1].date} to {tv[0].date} |")
    for v in videos:
        if v.code not in placed_in_topic:
            loose.append(f"- {v.title} ({v.code}, {v.date}): `library/videos/{v.date}_{v.code}/note.md`")
    first, last = videos[-1].date, videos[0].date
    full = (con.execute("SELECT full_name FROM creators WHERE username=?", (creator,)).fetchone() or [""])[0]
    who = f"{full} (@{creator})" if full else f"@{creator}"
    (out / master).mkdir(exist_ok=True)
    (out / master / "SKILL.md").write_text(MASTER.format(
        name=master, who=who, n=len(videos), first=first, last=last, router=router,
        branches=len(rows), playbooks=len(books), notes=notes, frames=frames,
        branch_rows="\n".join(rows), book_rows="\n".join(books),
        loose="\n".join(loose) or "- none", desc=master_description(who, len(videos), first, last, nodes)))

    linked = linkify_tree(out, {v.code: v.link for v in videos if v.link})

    # Claude Code plugin and marketplace
    plug = dest / ".claude-plugin"
    plug.mkdir(exist_ok=True)
    desc = f"{who}: {len(videos)} Instagram videos ({first} to {last}) as {len(rows) + 2} dated skills, " \
           f"{len(books)} playbooks, every transcript and full-text search."
    (plug / "plugin.json").write_text(json.dumps(
        {"name": name, "version": last, "description": desc,
         **({"author": {"name": author}} if author else {}),
         "keywords": ["skills", "knowledge-base", creator]}, indent=2) + "\n")
    (plug / "marketplace.json").write_text(json.dumps(
        {"name": name, "owner": {"name": author or name}, "metadata": {"description": desc},
         "plugins": [{"name": name, "source": "./", "description": desc}]}, indent=2) + "\n")

    # instructions for agents and people
    fmt = dict(name=name, who=who, n=len(videos), first=first, last=last, master=master, router=router,
               branches=len(rows), playbooks=len(books), creator=creator)
    (dest / "AGENTS.md").write_text(AGENTS.format(**fmt))
    (dest / "CLAUDE.md").write_text("@AGENTS.md\n")  # Claude Code opened in this folder reads the same rules
    (dest / "README.md").write_text(README.format(**fmt))
    (dest / "install.sh").write_text(INSTALL.format(**fmt))
    (dest / "install.sh").chmod(0o755)
    # frames are hundreds of MB: keep them in the local bundle, out of its git repository
    (dest / ".gitignore").write_text(".DS_Store\nskills/*/library/videos/*/frames/\n")
    log(f"bundle: {dest} ({len(rows) + 2} skills, {len(books)} playbooks, {notes} video notes and transcripts, "
        f"{frames} frames, citations linked in {linked} files)")
    return dest


def master_description(who, n, first, last, nodes) -> str:
    topics = ", ".join(b["name"] for b in nodes if b["depth"] == 0)
    d = (f"Start here for anything {who} teaches. Master index of all {n} of the creator's Instagram videos "
         f"({first} to {last}): points to every topic skill, every topic playbook, each video's note and "
         f"full transcript, the knowledge graph and full-text search. Topics: {topics}. Use when the user "
         f"asks what the creator teaches or recommends, wants their tactics, tools or exact words, asks what changed "
         f"or what is new, or needs a dated source. Not for general questions that do not need this creator.")
    return d if len(d) <= 1020 else d[:1017] + "..."


MASTER = """---
name: {name}
description: "{desc}"
---
# {who}: master index

Everything {who} taught in {n} Instagram videos from {first} to {last}. Nothing is summarized away:
every video is in a topic playbook or listed below, and every video's note and full transcript is in
`library/`. All paths here are relative to this skill's folder (its base directory).

## Critical: check the date of everything

- Every fact comes from a dated video. Platforms change their rules, ranking and UI often.
- Say the date when you give advice, like "as of 2025-06 (video CODE)".
- When two videos disagree, follow the newer one and mention that the advice changed.
- Treat time-sensitive tactics older than 12 months as unverified: tell the user to check them first.
- Nothing after {last} is covered. Say so when the user asks about newer changes.

## How the knowledge is organized

1. This master index: every skill, playbook and video below.
2. {branches} topic skills (`../<skill>/SKILL.md`): the core principles, procedures, numbers and changes over time for one area.
3. {playbooks} topic playbooks (`../<skill>/references/playbooks/<topic>.md`): every tactic from every video on one topic, with a dated sources table.
4. The library (`library/videos/<date>_<code>/`): `note.md` (summary, tactics, rules, numbers), `transcript.md` (word for word, timestamped) for {notes} videos, plus `frames/` (key frames named by time, like `t01m05s.jpg` at 1:05; {frames} in the full local build, left out of git copies).
5. Search (`../{router}/scripts/kb.py`, Python standard library only) across every video, tactic and platform rule.
6. The knowledge graph (`library/knowledge-graph/graph.json`, `GRAPH_REPORT.md`): how topics, tools and tactics connect.

## How to answer

1. Pick the topic skill or playbook from the tables below and read it. Check: it covers the user's goal.
2. For a fact it does not have, search: `python3 ../{router}/scripts/kb.py search "<keywords>"`.
3. Read the best match in full: `python3 ../{router}/scripts/kb.py video CODE` (prints the link and the note, transcript and frames paths), and `transcript CODE` for the exact words.
4. To see what a video shows (on-screen text, settings, dashboards, prompts), look at the images in its `frames/` folder when it is there. Frame names give the time, so they line up with the transcript. Without frames, use the note, which describes what was on screen.
5. For what is new or what changed: `latest --days 90` and `rules <platform>`, then compare dates.
6. Answer with the method, its source as ([CODE](link), YYYY-MM-DD) and how old it is, and give the user the video link so they can watch it.

## Source videos

Every citation in these skills links to the original Instagram video, like
([DT30VYhDKV2](https://www.instagram.com/reel/DT30VYhDKV2/), 2026-01-23). `library/sources.csv` lists all
{n} videos with code, date, posting time (UTC), title, link, plays, topics and the paths to the note,
transcript and frames. Instagram usually needs a login, so read the transcript and frames here instead of
fetching the link; give the link to the user.

Other search commands: `tactics TOOL`, `timeline YYYY-MM`, `top --by plays`. Run them from this skill's
folder, or use the full path to `kb.py`.

## Topic skills

| Skill | Area | Videos | Dates |
|---|---|---|---|
{branch_rows}

The router skill `{router}` has the search script and overview files: `references/tree.md`, `timeline.md`,
`whats-new.md`, `rules.md` and `stats.md`.

## Topic playbooks (read the one that matches)

| Area | Topic | File | Videos | Dates |
|---|---|---|---|---|
{book_rows}

## Videos not in any playbook

These sit directly under an area, not a topic. Read their notes when relevant:

{loose}
"""

AGENTS = """# {name}: instructions for agents

This folder is a knowledge base of {who}: {n} Instagram videos from {first} to {last}, as {branches} topic
skills, {playbooks} topic playbooks, every video's note and transcript, and a search script.

1. Start with `skills/{master}/SKILL.md`. It indexes every skill and playbook.
2. Open the matching `skills/<skill>/SKILL.md`, then its `references/playbooks/<topic>.md` for full detail.
3. Search everything: `python3 skills/{router}/scripts/kb.py search "words"`
   (also `latest`, `video CODE`, `transcript CODE`, `tactics TOOL`, `rules PLATFORM`, `timeline YEAR`, `top`).
4. Each video's note, transcript and key frames (images named by time): `skills/{master}/library/videos/<date>_<code>/`.
   Look at the frames to see what a video shows. `skills/{master}/library/sources.csv` maps every video code to its link.
5. Cite sources as ([CODE](link), YYYY-MM-DD) and say how old they are. Prefer newer videos when advice conflicts.

## Rule: show the video link wherever you show knowledge

Every fact, tactic, number, quote or summary you give from this knowledge base must carry the link to the
video it came from, like ([DT30VYhDKV2](https://www.instagram.com/reel/DT30VYhDKV2/), 2026-01-23). This
applies to answers, lists, tables, summaries, plans and documents you write from it. The citations in these
files already carry their links: keep them. If you only have a code, get the link from
`python3 skills/{router}/scripts/kb.py video CODE` or `skills/{master}/library/sources.csv`.
   Nothing after {last} is covered.

Paths inside a SKILL.md are relative to that skill's folder.
"""

README = """# {name}

{who}: {n} Instagram videos ({first} to {last}) turned into dated agent skills. It has {branches} topic
skills, {playbooks} topic playbooks, a master index, every video's note and full transcript (plus key frames in a local build), and
full-text search (Python standard library, no installs). Every citation links to the original Instagram video.

## Use it in Claude Code

As a plugin, available in every project:

```sh
claude plugin marketplace add /path/to/{name}
claude plugin install {name}@{name}
```

Or copy the skills into one project (or link them, so updates show up):

```sh
/path/to/{name}/install.sh --project /path/to/project          # copies into .claude/skills
/path/to/{name}/install.sh --project /path/to/project --link   # symlinks instead
/path/to/{name}/install.sh --user                              # ~/.claude/skills, every project
```

Start with the `{master}` skill. Ask things like "what does {who} recommend for ...?" and the right
skill loads.

## Use it with other agents

Point the agent at `AGENTS.md` (Codex, Cursor and others read it), or copy `skills/` wherever your agent
loads skills from. Search works anywhere Python 3 runs:

```sh
python3 skills/{router}/scripts/kb.py search "search console regex"
python3 skills/{router}/scripts/kb.py transcript CODE
```

## Rule: every answer shows its video link

Wherever knowledge from this bundle is shown (answers, lists, tables, summaries, plans, documents), each fact
carries the link to the Instagram video it came from, like
([DT30VYhDKV2](https://www.instagram.com/reel/DT30VYhDKV2/), 2026-01-23), so you can watch the source. Every
skill states this rule, and every citation in the files already has its link. `skills/{master}/library/sources.csv`
lists the link for all {n} videos.

## Dates matter

Every fact cites its video as (CODE, YYYY-MM-DD). SEO advice and platform rules change, so check how old a
tactic is before using it. Nothing after {last} is covered.

## Rebuild

This folder is generated by insta2skill: `insta2skill bundle {creator} --to <this folder> --name {name}`.
"""

INSTALL = """#!/usr/bin/env bash
# Install the {name} skills.
#   ./install.sh --project DIR [--link]   into DIR/.claude/skills
#   ./install.sh --user [--link]          into ~/.claude/skills (every project)
# --link makes symlinks, so a rebuilt bundle shows up without reinstalling.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
dest="" link=0
while [ $# -gt 0 ]; do
  case "$1" in
    --project) dest="${{2:?--project needs a directory}}/.claude/skills"; shift 2 ;;
    --user) dest="$HOME/.claude/skills"; shift ;;
    --link) link=1; shift ;;
    *) echo "usage: $0 --project DIR | --user [--link]" >&2; exit 2 ;;
  esac
done
[ -n "$dest" ] || {{ echo "usage: $0 --project DIR | --user [--link]" >&2; exit 2; }}
mkdir -p "$dest"
for d in "$here"/skills/*/; do
  n="$(basename "$d")"
  rm -rf "${{dest:?}}/$n"
  if [ "$link" = 1 ]; then ln -s "${{d%/}}" "$dest/$n"; else cp -R "${{d%/}}" "$dest/$n"; fi
  echo "installed $dest/$n"
done
"""
