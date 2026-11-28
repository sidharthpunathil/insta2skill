"""insta2skill: Instagram creator -> dated knowledge base + tree of agent skills."""

import argparse
import json
import shutil
import sys
from pathlib import Path

from . import asr, db, stages
from .ai import AI, UsageLimit
from .config import clean_username, creator_dir, data_dir, load_env, log
from .pipeline import Options, Pipeline, check_ready


def add_ai_args(p):
    p.add_argument("--ai", default="claude", choices=["claude", "anthropic", "openai"],
                   help="AI backend (default: the claude CLI)")
    p.add_argument("--model", default="sonnet", help="model for per-video analysis and tree placement (default sonnet)")
    p.add_argument("--skill-model", default="opus", help="model for the tree design and skill writing (default opus)")


def make_ai(args):
    model = args.model
    big = args.skill_model
    if args.ai != "claude":  # the CLI aliases only make sense for the claude CLI
        model = None if model == "sonnet" else model
        big = None if big == "opus" else big
    return AI(args.ai, model), AI(args.ai, big)


def cmd_run(args, sync=False):
    user = clean_username(args.user)
    con = db.connect()
    db.set_paused(con, user, False)
    opts = Options(sync=sync or args.sync, include_posts=args.include_posts, no_asr=args.no_asr, jobs=args.jobs,
                   limit=args.limit, video_only=args.videos_only, steps=tuple(args.steps.split(",")))
    ai, big = make_ai(args)
    problems = check_ready(opts, ai)
    if problems:
        sys.exit("Not ready:\n- " + "\n- ".join(problems) + "\nRun `insta2skill doctor` for details.")
    ok = Pipeline(user, ai, big, opts).run()
    if ok and not opts.video_only:
        log(f"Knowledge base: {stages.kb_dir(user)}")
        log(f"Install the skills: insta2skill export {user} --to ~/.claude/skills")


def cmd_pause(args):
    con = db.connect()
    user = clean_username(args.user) if args.user else "*"
    db.set_paused(con, user, True)
    print(f"Pause requested for {'all creators' if user == '*' else '@' + user}. "
          "The runner finishes its current jobs and stops. Continue with `insta2skill resume <user>`.")


def cmd_status(args):
    con = db.connect()
    users = [clean_username(args.user)] if args.user else [r["username"] for r in con.execute("SELECT username FROM creators")]
    if not users:
        print("No creators yet. Start with: insta2skill run <username>")
    for user in users:
        c = db.get_creator(con, user)
        if not c:
            print(f"@{user}: unknown")
            continue
        n = con.execute("SELECT COUNT(*), MIN(published_at), MAX(published_at) FROM videos WHERE creator=?", (user,)).fetchone()
        print(f"@{user} ({c['full_name']}): {n[0]} videos known, {(n[1] or '')[:10]} to {(n[2] or '')[:10]}")
        print(f"  discovery: reels {'complete' if c['reels_done'] else 'in progress (resumes from saved page)'}"
              f"; last sync {c['last_sync_at'] or 'never'}; {'PAUSED' if db.is_paused(con, user) else 'not paused'}")
        counts = db.job_counts(con, user)
        for kind in db.KINDS:
            s = counts.get(kind, {})
            if s:
                print(f"  {kind:<11}" + "  ".join(f"{k} {v}" for k, v in sorted(s.items())))
        for st in con.execute("SELECT stage, done_at FROM stages WHERE creator=? ORDER BY stage", (user,)):
            print(f"  {st['stage']}: done {st['done_at']}")
        if args.errors:
            for j in con.execute("SELECT kind, target, attempts, error FROM jobs WHERE creator=? AND error IS NOT NULL "
                                 "ORDER BY id DESC LIMIT 20", (user,)):
                print(f"  ! {j['kind']} {j['target']} (try {j['attempts']}): {j['error'][:160]}")
        kb = stages.kb_dir(user)
        if kb.exists():
            print(f"  knowledge base: {kb}")


def cmd_retry(args):
    con = db.connect()
    n = db.retry_failed(con, clean_username(args.user), args.kind)
    print(f"Re-queued {n} failed jobs. Run `insta2skill run {args.user}` to process them.")


def cmd_redo(args):
    """Re-queue a stage for every video (e.g. after changing the analysis prompt)."""
    con = db.connect()
    user = clean_username(args.user)
    output = {"transcribe": "transcript.json", "frames": "frames/index.json", "analyze": "analysis.json"}[args.kind]
    n = 0
    for v in db.videos(con, user):
        folder = creator_dir(user) / "videos" / v["code"]
        if not (folder / output).exists():
            continue  # never got this far; the normal queue handles it
        if args.kind == "frames":
            if args.capped and len(json.loads((folder / output).read_text())) < args.capped:
                continue
            shutil.rmtree(folder / "frames")  # same file names at a new size: start clean
        else:
            (folder / output).unlink()
        db.enqueue(con, user, args.kind, v["code"], reset=True)
        n += 1
    print(f"Queued {args.kind} (and the steps after it) for {n} videos. Run `insta2skill run {user}`.")


def cmd_stats_refresh(args):
    from .scraper import Scraper, refresh_stats
    con = db.connect()
    user = clean_username(args.user)
    n = refresh_stats(con, Scraper(), user)
    print(f"Recorded counts for {n} reels. They show in stats.md after `insta2skill stage {user} skills export`.")


def cmd_stage(args):
    user = clean_username(args.user)
    con = db.connect()
    _, big = make_ai(args)
    for stage in args.stages:
        stages.run(stage, con, user, big, rebuild_tree=args.rebuild_tree)


def cmd_export(args):
    user = clean_username(args.user)
    con = db.connect()
    stages.export(con, user)
    if args.to:
        stages.install(user, Path(args.to).expanduser())


def cmd_bundle(args):
    from . import bundle
    user = clean_username(args.user)
    con = db.connect()
    bundle.build(con, user, Path(args.to).expanduser().resolve(), name=args.name, author=args.author or "")


def cmd_doctor(args):
    import os

    ok = True

    def line(good, label, hint=""):
        nonlocal ok
        ok &= good
        print(f"{'ok ' if good else 'NO '} {label}" + (f"  ({hint})" if hint and not good else ""))

    line(bool(shutil.which("ffmpeg")), "ffmpeg", "brew install ffmpeg")
    line(bool(os.environ.get("SCRAPEBOX_URL") and os.environ.get("SCRAPEBOX_API_KEY"))
         or bool(os.environ.get("INSTAGRAM_SCRAPER_URL")), "instagram scraper configured",
         "set SCRAPEBOX_URL + SCRAPEBOX_API_KEY or INSTAGRAM_SCRAPER_URL in .env")
    why = asr.available()
    line(why is None, "speech-to-text (Qwen3-ASR on MLX)", why or "")
    line(bool(shutil.which("claude")), "claude CLI (default AI backend)", "or use --ai anthropic / --ai openai")
    print(f"{'ok ' if shutil.which('graphify') else '-- '} graphify (optional: clustering, graph.html)")
    print(f"data: {db.db_path()}")
    if os.environ.get("SCRAPEBOX_URL") or os.environ.get("INSTAGRAM_SCRAPER_URL"):
        try:
            from .scraper import Scraper

            Scraper(timeout=60, retries=1).get("health")
            print("ok  scraper answers")
        except Exception as e:
            ok = False
            print(f"NO  scraper did not answer: {e}")
    return 0 if ok else 1


def main(argv=None):
    load_env()
    p = argparse.ArgumentParser(prog="insta2skill", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    def run_parser(name, help_):
        r = sub.add_parser(name, help=help_)
        r.add_argument("user", help="username, @username or profile link")
        r.add_argument("--sync", action="store_true", help="only fetch videos newer than the ones already known")
        r.add_argument("--include-posts", action="store_true", help="also read photo and carousel posts")
        r.add_argument("--no-asr", action="store_true", help="skip speech-to-text and use captions only")
        r.add_argument("--limit", type=int, default=0, help="only process the newest N videos")
        r.add_argument("--jobs", type=int, default=4, help="parallel AI analyses (default 4)")
        r.add_argument("--videos-only", action="store_true", help="stop after per-video analysis")
        r.add_argument("--steps", default="download,transcribe,frames,analyze",
                       help="per-video steps to run, e.g. download,transcribe,frames to fetch everything before any AI")
        add_ai_args(r)
        return r

    run_parser("run", "discover, download, transcribe, analyze, then build the tree, graph, skills and export")
    run_parser("resume", "clear a pause and continue where the last run stopped")
    run_parser("sync", "fetch new videos only, process them and update the knowledge base")

    s = sub.add_parser("pause", help="ask a running run to finish its current jobs and stop")
    s.add_argument("user", nargs="?")
    s = sub.add_parser("status", help="progress, queue and failures")
    s.add_argument("user", nargs="?")
    s.add_argument("--errors", action="store_true", help="show recent job errors")
    s = sub.add_parser("retry", help="re-queue failed jobs")
    s.add_argument("user")
    s.add_argument("--kind", choices=["download", "transcribe", "frames", "analyze"])
    s = sub.add_parser("stats-refresh", help="record today's plays, likes and comments for every reel")
    s.add_argument("user")
    s = sub.add_parser("redo", help="run one per-video step again for every video")
    s.add_argument("user")
    s.add_argument("kind", choices=["transcribe", "frames", "analyze"])
    s.add_argument("--capped", type=int, metavar="N",
                   help="frames only: redo just the videos that have at least N frames (they hit the old cap)")
    s = sub.add_parser("stage", help="run global stages only: tree, graph, skills, export (skills-prep/skills-finish: skills written by agents)")
    s.add_argument("user")
    s.add_argument("stages", nargs="+", choices=["tree", "graph", "skills", "skills-prep", "skills-finish", "playbooks", "playbooks-prep", "playbooks-finish", "export"])
    s.add_argument("--rebuild-tree", action="store_true", help="design the knowledge tree again from scratch")
    add_ai_args(s)
    s = sub.add_parser("export", help="write the knowledge base folder; --to installs the skills")
    s.add_argument("user")
    s.add_argument("--to", help="skills directory, e.g. ~/.claude/skills")
    s = sub.add_parser("bundle", help="write a self-contained skills bundle (plugin, master skill, transcripts, AGENTS.md)")
    s.add_argument("user")
    s.add_argument("--to", required=True, help="bundle folder, e.g. ./my-skills")
    s.add_argument("--name", default="", help="plugin and marketplace name (default <user>-skills)")
    s.add_argument("--author", help="author name for the plugin manifest")
    sub.add_parser("doctor", help="check tools, scraper and AI backend")

    args = p.parse_args(argv)
    try:
        return dispatch(args)
    except UsageLimit as e:  # a stage hit the AI quota: leave a marker for scripts/session.sh
        (data_dir() / ".usage-limit").write_text(str(e))
        log(f"AI usage limit reached: {str(e)[:200]}")
        return 75


def dispatch(args):
    if args.cmd in ("run", "resume"):
        return cmd_run(args)
    if args.cmd == "sync":
        return cmd_run(args, sync=True)
    return {"stats-refresh": cmd_stats_refresh, "pause": cmd_pause, "status": cmd_status, "retry": cmd_retry, "redo": cmd_redo, "stage": cmd_stage,
            "export": cmd_export, "bundle": cmd_bundle, "doctor": cmd_doctor}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
