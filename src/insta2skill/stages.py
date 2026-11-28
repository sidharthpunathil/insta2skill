"""Global stages after every video is analyzed: tree, graph, skills, export.

Output lives in data/<creator>/kb/:
  README.md, AGENTS.md          how a person or an agent navigates it
  tree.md, timeline.md, whats-new.md, rules.md, stats.md
  videos/<date>_<code>/          note.md, transcript, analysis.json, frames
  skills/<router>/ + skills/<branch>/   the skill tree
  knowledge-graph/graphify-out/  graph.json (+ graph.html, GRAPH_REPORT.md with graphify)
  kb.sqlite                      full-text search database
"""

import json
import shutil
from collections import defaultdict
from datetime import date, timedelta

from . import corpus, db, graph, kbdb, skills, tree
from .ai import AI
from .config import slug, creator_dir, log, mmss


def run(stage: str, con, creator: str, ai: AI, stop=lambda: False, rebuild_tree=False):
    log(f"== {stage} ==")
    if stage == "tree":
        adopt_playbooks(con, creator)  # before new videos change what the topics hold
        tree.build(con, creator, ai, rebuild=rebuild_tree, stop=stop)
    elif stage == "graph":
        graph.build(con, creator, kb_dir(creator) / "knowledge-graph")
    elif stage == "skills":
        build_skills(con, creator, ai, stop)
    elif stage == "playbooks-prep":
        prep_playbooks(con, creator)
    elif stage == "playbooks":
        build_playbooks(con, creator, ai, stop)
    elif stage == "playbooks-finish":
        finish_playbooks(con, creator)
    elif stage in ("skills-prep", "skills-finish"):
        build_skills(con, creator, ai, stop, mode=stage.split("-")[1])
    elif stage == "export":
        export(con, creator)
    else:
        raise ValueError(f"unknown stage {stage}")


def kb_dir(creator):
    return creator_dir(creator) / "kb"


def placement(con, creator):
    nodes = corpus.tree(con, creator)
    videos = corpus.load(con, creator)
    by_node = defaultdict(list)
    for v in videos:  # newest first
        for nid in v.nodes:
            by_node[nid].append(v)
    paths = {n["id"]: n["slug"] for n in nodes}
    return nodes, videos, by_node, paths


# ---------- dated overview documents ----------

def tree_md(creator, nodes, by_node, skill_names):
    out = [f"# Knowledge tree for @{creator}", "",
           "Branches are skills; topics and subtopics are reference files inside them.", ""]
    for b in skills.tree_with_children(nodes):
        codes = {v.code for n in [b, *b["children"], *[s for t in b["children"] for s in t["children"]]]
                 for v in by_node.get(n["id"], [])}
        out += [f"## {b['name']} ({len(codes)} videos), skill `{skill_names.get(b['id'], '')}`", "", b["description"], ""]
        for t in b["children"]:
            vids = by_node.get(t["id"], [])
            span = f", {vids[-1].date} to {vids[0].date}" if vids else ""
            out.append(f"- **{t['name']}** ({len(vids)} videos{span}): {t['description']}")
            for s in t["children"]:
                sv = by_node.get(s["id"], [])
                out.append(f"  - {s['name']} ({len(sv)}): {s['description']}")
        out.append("")
    return "\n".join(out)


def timeline_md(creator, videos, paths):
    out = [f"# Timeline of @{creator}", "", "Every video by month, oldest first. Later advice can replace earlier advice.", ""]
    month = None
    for v in sorted(videos, key=lambda v: v.published_at):
        if v.date[:7] != month:
            month = v.date[:7]
            out += ["", f"## {month}", ""]
        where = "; ".join(paths.get(n, "") for n in v.nodes)
        flags = sum(t["time_sensitive"] for t in v.a["tactics"])
        out.append(f"- {v.date} [{v.code}]({v.link}) **{v.title}** [{where}]" + (f" ({flags} time-sensitive)" if flags else ""))
        for t in v.a["tactics"]:
            out.append(f"  - {t['name']}" + (" (time-sensitive)" if t["time_sensitive"] else ""))
    return "\n".join(out) + "\n"


def whats_new_md(creator, videos, days=90):
    since = (date.today() - timedelta(days=days)).isoformat()
    recent = [v for v in videos if v.date >= since]
    out = [f"# What's new from @{creator} (last {days} days, since {since})", ""]
    if not recent:
        out.append(f"No videos since {since}. Newest: {videos[0].date if videos else '-'}.")
    for v in recent:
        out += [f"## {v.date}: {v.title}", "", f"[{v.code}]({v.link}) · {v.plays:,} plays", "", v.a["summary"], ""]
        out += [f"- {t['name']}" + (f" (time-sensitive: {t['why_time_sensitive']})" if t["time_sensitive"] else "")
                for t in v.a["tactics"]]
        out.append("")
    return "\n".join(out)


def rules_md(creator, videos):
    by_platform = defaultdict(list)
    for v in videos:
        for p in v.a["policy_notes"]:
            by_platform[p["platform"].strip() or "General"].append((v, p))
        for t in v.a["tactics"]:
            if t["time_sensitive"]:
                by_platform["Time-sensitive tactics"].append((v, {"note": f"{t['name']}: {t['why_time_sensitive']}", "t": t["t"]}))
    out = [f"# Platform rules and time-sensitive advice from @{creator}", "",
           "Newest first within each platform. These change: check the date before relying on one.", ""]
    for platform in sorted(by_platform, key=lambda k: (-len(by_platform[k]), k)):
        out += [f"## {platform}", ""]
        out += [f"- {v.date} ({v.code}, [{mmss(p['t'])}]): {p['note']}" for v, p in by_platform[platform]]
        out.append("")
    return "\n".join(out)


def growth_rows(con, by_code):
    from datetime import datetime
    rows = con.execute("""SELECT code, MIN(captured_at) first, MAX(captured_at) last FROM stats
                          GROUP BY code HAVING COUNT(*) > 1""").fetchall()
    out = []
    for r in rows:
        if r["code"] not in by_code:
            continue
        a = con.execute("SELECT plays FROM stats WHERE code=? AND captured_at=?", (r["code"], r["first"])).fetchone()
        b = con.execute("SELECT plays FROM stats WHERE code=? AND captured_at=?", (r["code"], r["last"])).fetchone()
        if a and b and a[0] is not None and b[0] is not None:
            days = (datetime.fromisoformat(r["last"][:10]) - datetime.fromisoformat(r["first"][:10])).days
            out.append((b[0] - a[0], days, r["first"], r["last"], by_code[r["code"]]))
    return sorted(out, key=lambda x: -x[0])


def stats_md(con, creator, videos, nodes, by_node):
    out = [f"# Performance of @{creator}'s videos", "",
           f"Counts as of the last sync. History of each video's counts is in kb.sqlite (table stats).", ""]
    if not videos:
        return "\n".join(out)
    out += ["## Top 25 by plays", "", "| Plays | Likes | Comments | Date | Video |", "|---|---|---|---|---|"]
    for v in sorted(videos, key=lambda v: v.plays, reverse=True)[:25]:
        out.append(f"| {v.plays:,} | {v.likes:,} | {v.comments:,} | {v.date} | [{v.code}]({v.link}) {v.title.replace('|', '/')} |")
    growth = growth_rows(con, {v.code: v for v in videos})
    if growth:
        out += ["", "## Still growing", "",
                "Plays gained between the first and the last recorded count (`insta2skill stats-refresh` adds a count).",
                "", "| Plays gained | Over | From | To | Video |", "|---|---|---|---|---|"]
        for gain, days, first, last, v in growth[:25]:
            out.append(f"| {gain:+,} | {days} days | {first[:10]} | {last[:10]} | [{v.code}]({v.link}) {v.title.replace('|', '/')} |")
    out += ["", "## By branch", "", "| Branch | Videos | Median plays | Best video |", "|---|---|---|---|"]
    for b in [n for n in nodes if n["depth"] == 0]:
        ids = {b["id"]} | {n["id"] for n in nodes if n["parent_id"] == b["id"]}
        ids |= {n["id"] for n in nodes if n["parent_id"] in ids}
        vids = list({v.code: v for i in ids for v in by_node.get(i, [])}.values())
        if vids:
            plays = sorted(v.plays for v in vids)
            best = max(vids, key=lambda v: v.plays)
            out.append(f"| {b['name']} | {len(vids)} | {plays[len(plays) // 2]:,} | {best.title.replace('|', '/')} ({best.plays:,}) |")
    out += ["", "## By content type", "", "| Type | Videos | Median plays |", "|---|---|---|"]
    by_type = defaultdict(list)
    for v in videos:
        by_type[v.a["content_type"]].append(v.plays)
    for k, ps in sorted(by_type.items(), key=lambda kv: -len(kv[1])):
        ps.sort()
        out.append(f"| {k} | {len(ps)} | {ps[len(ps) // 2]:,} |")
    out += ["", "## Posting cadence", "", "| Month | Videos | Median plays |", "|---|---|---|"]
    by_month = defaultdict(list)
    for v in videos:
        by_month[v.date[:7]].append(v.plays)
    for m in sorted(by_month, reverse=True):
        ps = sorted(by_month[m])
        out.append(f"| {m} | {len(ps)} | {ps[len(ps) // 2]:,} |")
    return "\n".join(out) + "\n"


# ---------- stages ----------

def build_skills(con, creator, ai: AI | None, stop=lambda: False, mode="ai"):
    """mode "ai": write each branch SKILL.md with one model call. mode "prep": write references and
    an agent brief (_work/brief.md) per branch and stop. mode "finish": read what agents wrote in
    _work/ (description.txt, body.md, evals.json), lint it, then build the router and kb.sqlite."""
    nodes, videos, by_node, paths = placement(con, creator)
    if not videos or not nodes:
        log("skills: nothing to write yet (run the tree stage first)")
        return
    out_root = kb_dir(creator) / "skills"
    out_root.mkdir(parents=True, exist_ok=True)
    router = skills.skill_name(creator, "playbook")
    as_of = videos[0].date
    made, briefs = [], []
    for b in skills.tree_with_children(nodes):
        if stop():
            return
        bvids = skills.branch_videos(b, b["children"], by_node)
        name = skills.skill_name(creator, b["name"])
        folder = out_root / name
        fp = corpus.fingerprint(bvids, skills.PROMPT_VERSION + json.dumps(b, sort_keys=True, default=str))
        stage = f"skill:{name}"
        fresh = db.stage_fingerprint(con, creator, stage) == fp and (folder / "SKILL.md").exists()
        if fresh and not (folder / "_work").exists():
            made.append(json.loads((folder / ".insta2skill.json").read_text()))
            continue
        if mode == "ai":
            log(f"skills: writing {name} from {len(bvids)} videos")
            meta = skills.write_branch_skill(ai, creator, router, b, b["children"], by_node, out_root, as_of)
        elif mode == "prep":
            prep = skills.prepare_branch(creator, router, b, b["children"], by_node, out_root, as_of)
            if prep:
                work = folder / "_work"
                work.mkdir(exist_ok=True)
                (work / "brief.md").write_text(prep[1])
                (work / "meta.json").write_text(json.dumps(prep[2]))
                briefs.append((name, len(bvids), work))
            continue
        else:  # finish
            work = folder / "_work"
            need = [work / f for f in ("description.txt", "body.md", "evals.json")]
            if not all(f.exists() for f in need):
                log(f"skills: {name} has no agent output in {work}, skipped")
                continue
            out = {"description": need[0].read_text().strip(), "body": need[1].read_text(),
                   "evals": json.loads(need[2].read_text())}
            meta = skills.save_branch(folder, creator, out, json.loads((work / "meta.json").read_text()), as_of)
            shutil.rmtree(work)
        if meta:
            (folder / ".insta2skill.json").write_text(json.dumps(meta, indent=1))
            db.stage_done(con, creator, stage, fp)
            made.append(meta)
    if mode == "prep":
        for name, n, work in briefs:
            print(f"{name}\t{n}\t{work}")
        return briefs
    keep = {m["name"] for m in made} | {router}
    for d in out_root.iterdir():  # branches that no longer exist
        if d.is_dir() and d.name not in keep:
            shutil.rmtree(d)
    kb_file = kbdb.build(con, creator, kb_dir(creator) / "kb.sqlite", paths)
    row = db.get_creator(con, creator)
    names = {b["id"]: skills.skill_name(creator, b["name"]) for b in nodes if b["depth"] == 0}
    extra = {"tree.md": tree_md(creator, nodes, by_node, names),
             "timeline.md": timeline_md(creator, videos, paths),
             "whats-new.md": whats_new_md(creator, videos),
             "rules.md": rules_md(creator, videos),
             "stats.md": stats_md(con, creator, videos, nodes, by_node)}
    r = skills.write_router(creator, row["full_name"] if row else "", router, made, nodes, videos, out_root, kb_file, extra)
    for m in [r, *made]:
        if m.get("lint"):
            log(f"  lint {m['name']}: {'; '.join(m['lint'])}")
    log(f"skills: {len(made) + 1} skills in {out_root}")


def playbook_jobs(con, creator):
    """Every topic playbook as (topic, videos, out file, stage key, fingerprint, needs writing)."""
    nodes, _, by_node, _ = placement(con, creator)
    root = kb_dir(creator) / "skills"
    for b in skills.tree_with_children(nodes):
        for t in b["children"]:
            vids = skills.topic_videos(t, by_node)
            if not vids:
                continue
            out = root / skills.skill_name(creator, b["name"]) / "references" / "playbooks" / f"{slug(t['name'])}.md"
            stage = f"playbook:{out.parent.parent.parent.name}/{out.stem}"
            fp = corpus.fingerprint(vids, skills.PLAYBOOK_SPEC)
            fresh = out.exists() and db.stage_fingerprint(con, creator, stage) == fp
            yield t, vids, out, stage, fp, not fresh


def adopt_playbooks(con, creator):
    """Record the fingerprint of every playbook written before fingerprints were kept, as it stands
    now. The tree stage calls this before placing new videos, so a topic that gains videos is
    rewritten later instead of being adopted with them."""
    n = 0
    for _, _, out, stage, fp, _ in playbook_jobs(con, creator):
        if out.exists() and db.stage_fingerprint(con, creator, stage) is None:
            db.stage_done(con, creator, stage, fp)
            n += 1
    if n:
        log(f"playbooks: adopted {n} existing playbooks as current")


def playbook_brief(creator, t, vids, out, full_path=False):
    return skills.PLAYBOOK_SPEC.format(
        creator=creator, topic=t["name"], description=t["description"], skill=out.parent.parent.parent.name,
        count=len(vids), date_from=vids[-1].date, as_of=vids[0].date, out=out if full_path else out.name,
        material=skills.digest(vids))


def clean_playbook(text):
    text = text.strip().replace(" \u2014 ", ", ").replace("\u2014", ", ")
    return text.replace(" \u2013 ", " - ").replace("\u2013", "-")


def build_playbooks(con, creator, ai: AI, stop=lambda: False):
    """Unattended playbooks: one model call per topic whose videos changed."""
    adopt_playbooks(con, creator)
    for t, vids, out, stage, fp, needed in playbook_jobs(con, creator):
        if stop():
            return
        if not needed:
            continue
        log(f"playbooks: writing {out.parent.parent.parent.name}/{out.name} from {len(vids)} videos")
        out.parent.mkdir(parents=True, exist_ok=True)
        text = ai.ask(playbook_brief(creator, t, vids, out) + "\n\nReply with the playbook Markdown only, no preamble. Do not condense.")
        out.write_text(clean_playbook(text) + skills.sources_table(vids))
        db.stage_done(con, creator, stage, fp)


def prep_playbooks(con, creator):
    """Agent route: one brief per topic whose videos changed, in skills/<name>/_playbooks_work/.
    Prints count, brief size, brief path and output path per brief."""
    adopt_playbooks(con, creator)
    n = 0
    for t, vids, out, stage, fp, needed in playbook_jobs(con, creator):
        if not needed:
            continue
        work = out.parent.parent.parent / "_playbooks_work"
        work.mkdir(parents=True, exist_ok=True)
        out.parent.mkdir(parents=True, exist_ok=True)
        brief = work / f"{out.stem}.md"
        brief.write_text(playbook_brief(creator, t, vids, out, full_path=True))
        print(f"{len(vids)}\t{brief.stat().st_size}\t{brief}\t{out}")
        n += 1
    log(f"playbooks-prep: {n} briefs")


def finish_playbooks(con, creator):
    """Agent route: take each playbook an agent wrote from a brief, record it as current, and
    refresh the dated sources table on every playbook (plays change after stats-refresh)."""
    done = 0
    for _, vids, out, stage, fp, _ in playbook_jobs(con, creator):
        brief = out.parent.parent.parent / "_playbooks_work" / f"{out.stem}.md"
        if not out.exists():
            log(f"playbook missing: {out}")
            continue
        text = out.read_text().split("\n\n## Sources (every video on this topic)")[0]
        if brief.exists():
            if out.stat().st_mtime < brief.stat().st_mtime:
                log(f"playbook not rewritten since its brief: {out}")
                continue
            text = clean_playbook(text)
            db.stage_done(con, creator, stage, fp)
            brief.unlink()
            done += 1
        out.write_text(text.rstrip() + skills.sources_table(vids))
    for work in (kb_dir(creator) / "skills").glob("*/_playbooks_work"):
        if not any(work.iterdir()):
            work.rmdir()
        else:
            log(f"playbooks-finish: briefs left without a playbook in {work}")
    log(f"playbooks-finish: {done} agent playbooks recorded")


def export(con, creator):
    nodes, videos, by_node, paths = placement(con, creator)
    root = kb_dir(creator)
    root.mkdir(parents=True, exist_ok=True)
    vroot = root / "videos"
    vroot.mkdir(exist_ok=True)
    for v in videos:  # notes, transcripts and frames; the mp4 files stay in data/<creator>/videos
        dest = vroot / f"{v.date}_{v.code}"
        dest.mkdir(exist_ok=True)
        for name in ("note.md", "analysis.json", "transcript.json"):
            if (v.folder / name).exists():
                shutil.copy2(v.folder / name, dest / name)
        if (v.folder / "frames").exists():
            shutil.copytree(v.folder / "frames", dest / "frames", dirs_exist_ok=True)
        (dest / "metadata.json").write_text(json.dumps(dict(db.video(con, v.code)), ensure_ascii=False, indent=1,
                                                       default=str))
    kbdb.build(con, creator, root / "kb.sqlite", paths)
    names = {b["id"]: skills.skill_name(creator, b["name"]) for b in nodes if b["depth"] == 0}
    (root / "tree.md").write_text(tree_md(creator, nodes, by_node, names))
    (root / "timeline.md").write_text(timeline_md(creator, videos, paths))
    (root / "whats-new.md").write_text(whats_new_md(creator, videos))
    (root / "rules.md").write_text(rules_md(creator, videos))
    (root / "stats.md").write_text(stats_md(con, creator, videos, nodes, by_node))
    row = db.get_creator(con, creator)
    router = skills.skill_name(creator, "playbook")
    skill_dirs = sorted(d.name for d in (root / "skills").iterdir() if d.is_dir()) if (root / "skills").exists() else []
    readme = f"""# Knowledge base: {row['full_name'] if row and row['full_name'] else ''} (@{creator})

Built by insta2skill from {len(videos)} Instagram videos, {videos[-1].date if videos else '-'} to {videos[0].date if videos else '-'}.
Last sync: {row['last_sync_at'] if row else '-'}.

## Start here

| File | What it holds |
|---|---|
| `tree.md` | the knowledge tree: branches, topics, video counts and date spans |
| `timeline.md` | every video by month, oldest first, so you can see advice change |
| `whats-new.md` | the last 90 days |
| `rules.md` | dated statements about platform rules and time-sensitive tactics |
| `stats.md` | what performed best, by topic, type and month |
| `skills/` | the skill tree: `{router}` routes to one skill per branch |
| `videos/<date>_<code>/note.md` | one note per video: tactics with steps, tools, numbers, quotes, transcript |
| `knowledge-graph/graphify-out/` | graph of videos, tactics, tools, topics and months |
| `kb.sqlite` | full-text search: `python3 skills/{router}/scripts/kb.py search "words"` |

## Skills

{chr(10).join(f'- `skills/{d}/`' for d in skill_dirs)}

Install them with `insta2skill export {creator} --to ~/.claude/skills`.

## Dates matter

Every tactic carries the date of the video it came from. Platforms change rules and ranking often:
prefer the newest source, and treat time-sensitive advice older than a year as unverified.
"""
    (root / "README.md").write_text(readme)
    (root / "AGENTS.md").write_text(f"""# Instructions for agents

This folder is a knowledge base of @{creator}'s Instagram videos.

1. Read `tree.md` to find the branch for the question.
2. Open `skills/<branch skill>/SKILL.md` and follow it; read its `references/` only when needed.
3. Search everything with `python3 skills/{router}/scripts/kb.py search "words"`
   (`latest`, `video CODE`, `tactics TOOL`, `rules PLATFORM`, `timeline YEAR`, `top`).
4. Cite sources as (CODE, YYYY-MM-DD) and say how old they are. Prefer newer videos when advice conflicts.
5. Graph questions: `graphify query "question" --graph knowledge-graph/graphify-out/graph.json`.
""")
    log(f"export: {root}")


def install(creator, dest):
    src = kb_dir(creator) / "skills"
    if not src.exists():
        raise SystemExit("No skills yet. Run `insta2skill run` first.")
    dest.mkdir(parents=True, exist_ok=True)
    for d in sorted(src.iterdir()):
        if d.is_dir():
            target = dest / d.name
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(d, target, ignore=shutil.ignore_patterns(".insta2skill.json"))
            log(f"installed {target}")
