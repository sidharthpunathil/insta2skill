#!/usr/bin/env python3
"""Search a creator's video knowledge base (standard library only).

  python3 scripts/kb.py search "regex search console"   full-text search, newest first
  python3 scripts/kb.py latest [--days 90]              what the creator taught recently
  python3 scripts/kb.py video CODE                      everything about one video
  python3 scripts/kb.py transcript CODE                 the video's full timestamped transcript
  python3 scripts/kb.py tactics TOOL_OR_WORD            tactics that use a tool or word
  python3 scripts/kb.py rules [PLATFORM]                dated platform rules and policy notes
  python3 scripts/kb.py timeline [YYYY or YYYY-MM]      videos by month
  python3 scripts/kb.py top [--by plays|likes|comments] best performing videos

Every row shows its date: platforms change, so prefer the newest source and say how old it is.
The database is assets/kb.sqlite next to this script, or the path in INSTA2SKILL_KB.
Per-video notes and transcripts come from a sibling skill's library/ folder when one is
installed (a bundle's master skill), or from the path in INSTA2SKILL_LIBRARY.
"""

import os
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path


def connect():
    path = Path(os.environ.get("INSTA2SKILL_KB") or Path(__file__).resolve().parent.parent / "assets" / "kb.sqlite")
    if not path.exists():
        sys.exit(f"knowledge base not found at {path}; set INSTA2SKILL_KB")
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def library():
    """The folder holding videos/<date>_<code>/note.md and transcript.md, if any."""
    if os.environ.get("INSTA2SKILL_LIBRARY"):
        return Path(os.environ["INSTA2SKILL_LIBRARY"])
    for lib in sorted(Path(__file__).resolve().parents[2].glob("*/library")):
        if (lib / "videos").is_dir():
            return lib
    return None


def video_file(v, name):
    lib = library()
    f = lib / Path(v["note"]).parent / name if lib and v["note"] else None
    return f if f and f.exists() else None


def frames_line(v):
    d = video_file(v, "frames")
    if not d:
        return "not installed (needs the bundle library)"
    imgs = sorted(d.glob("*.jpg"))
    return f"{d} ({len(imgs)} images, named by time: {', '.join(i.stem for i in imgs[:4])}{' ...' if len(imgs) > 4 else ''})"


def age(d):
    try:
        days = (date.today() - date.fromisoformat(d)).days
    except ValueError:
        return ""
    return f"{days // 30} months old" if days > 60 else f"{days} days old"


def fts_query(text):
    words = [w for w in "".join(c if c.isalnum() else " " for c in text).split() if w]
    return " OR ".join(f'"{w}"' for w in words)


def search(con, text, limit=20):
    rows = con.execute(
        "SELECT code, date, kind, title, snippet(search, 4, '[', ']', ' ... ', 18) AS snip, bm25(search) AS rank "
        "FROM search WHERE search MATCH ? ORDER BY rank LIMIT ?", (fts_query(text), limit)).fetchall()
    for r in sorted(rows, key=lambda r: r["date"], reverse=True):  # best matches, shown newest first
        print(f"{r['date']} ({age(r['date'])}) {r['code']} {r['kind']}: {r['title']}\n    {r['snip']}")
    if not rows:
        print("no matches")


def latest(con, days=90):
    since = (date.today() - timedelta(days=days)).isoformat()
    for r in con.execute("SELECT * FROM videos WHERE date>=? ORDER BY date DESC", (since,)):
        print(f"{r['date']} {r['code']} [{r['tree']}] {r['title']} ({r['plays'] or 0:,} plays)\n    {r['summary']}")


def video(con, code):
    v = con.execute("SELECT * FROM videos WHERE code=?", (code,)).fetchone()
    if not v:
        sys.exit("unknown code")
    print(f"{v['title']}\n{v['link']}  {v['date']} ({age(v['date'])})  {v['plays'] or 0:,} plays\n"
          f"tree: {v['tree']}\ntopic: {v['topic_path']}\n"
          f"note: {video_file(v, 'note.md') or v['note']}\n"
          f"transcript: {video_file(v, 'transcript.md') or 'not installed (needs the bundle library)'}\n"
          f"frames: {frames_line(v)}\n\n{v['summary']}\n")
    for t in con.execute("SELECT * FROM tactics WHERE code=?", (code,)):
        flag = f"  [time-sensitive: {t['why']}]" if t["time_sensitive"] else ""
        print(f"## {t['name']}{flag}\n{t['goal']}\n{t['steps']}\ntools: {t['tools']}\nnumbers: {t['numbers']}\n")
    for r in con.execute("SELECT * FROM rules WHERE code=?", (code,)):
        print(f"rule ({r['platform']}): {r['note']}")


def tactics(con, word):
    like = f"%{word}%"
    for t in con.execute(
        "SELECT * FROM tactics WHERE tools LIKE ? OR name LIKE ? OR steps LIKE ? ORDER BY date DESC LIMIT 40",
        (like, like, like)):
        print(f"{t['date']} ({age(t['date'])}) {t['code']}: {t['name']}{' [time-sensitive]' if t['time_sensitive'] else ''}"
              f"\n    tools: {t['tools']}")


def rules(con, platform=None):
    q, args = "SELECT * FROM rules", ()
    if platform:
        q, args = q + " WHERE platform LIKE ?", (f"%{platform}%",)
    for r in con.execute(q + " ORDER BY date DESC LIMIT 80", args):
        print(f"{r['date']} ({age(r['date'])}) {r['platform']}: {r['note']} ({r['code']})")


def timeline(con, prefix=""):
    month = None
    for r in con.execute("SELECT * FROM videos WHERE date LIKE ? ORDER BY date DESC", (f"{prefix}%",)):
        if r["date"][:7] != month:
            month = r["date"][:7]
            print(f"\n{month}")
        print(f"  {r['date']} {r['code']} {r['title']}")


def transcript(con, code):
    v = con.execute("SELECT * FROM videos WHERE code=?", (code,)).fetchone()
    if not v:
        sys.exit("unknown code")
    f = video_file(v, "transcript.md")
    if not f:
        sys.exit("no transcript installed: it ships in the bundle's library/ folder")
    print(f.read_text())


def top(con, by="plays"):
    by = by if by in ("plays", "likes", "comments") else "plays"
    for r in con.execute(f"SELECT * FROM videos ORDER BY {by} DESC LIMIT 25"):
        print(f"{r[by] or 0:>12,} {by}  {r['date']} {r['code']} {r['title']}")


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return
    con = connect()
    cmd, rest = argv[0], argv[1:]
    opt = lambda name, default: rest[rest.index(name) + 1] if name in rest else default
    if cmd == "search" and rest:
        search(con, " ".join(rest))
    elif cmd == "latest":
        latest(con, int(opt("--days", 90)))
    elif cmd == "video" and rest:
        video(con, rest[0])
    elif cmd == "transcript" and rest:
        transcript(con, rest[0])
    elif cmd == "tactics" and rest:
        tactics(con, " ".join(rest))
    elif cmd == "rules":
        rules(con, " ".join(rest) or None)
    elif cmd == "timeline":
        timeline(con, rest[0] if rest else "")
    elif cmd == "top":
        top(con, opt("--by", "plays"))
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
