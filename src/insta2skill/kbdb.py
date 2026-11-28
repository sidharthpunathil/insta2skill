"""kb.sqlite: a small, portable search database shipped with the skills (read by scripts/kb.py)."""

import json
import sqlite3
from pathlib import Path

from . import corpus
from .config import mmss

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE videos (code TEXT PRIMARY KEY, date TEXT, title TEXT, summary TEXT, link TEXT, plays INTEGER,
  likes INTEGER, comments INTEGER, duration REAL, content_type TEXT, topic_path TEXT, tree TEXT,
  platforms TEXT, tags TEXT, note TEXT);
CREATE TABLE tactics (code TEXT, date TEXT, name TEXT, goal TEXT, steps TEXT, tools TEXT, numbers TEXT,
  t REAL, time_sensitive INTEGER, why TEXT);
CREATE TABLE rules (code TEXT, date TEXT, platform TEXT, note TEXT, t REAL);
CREATE TABLE stats (code TEXT, captured_at TEXT, plays INTEGER, likes INTEGER, comments INTEGER);
CREATE VIRTUAL TABLE search USING fts5(code UNINDEXED, date UNINDEXED, kind UNINDEXED, title, body,
  tokenize='porter unicode61');
"""


def build(con, creator: str, path: Path, tree_paths: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    out = sqlite3.connect(tmp)
    out.executescript(SCHEMA)
    videos = corpus.load(con, creator)
    out.execute("INSERT INTO meta VALUES('creator', ?)", (creator,))
    if videos:
        out.execute("INSERT INTO meta VALUES('date_from', ?)", (videos[-1].date,))
        out.execute("INSERT INTO meta VALUES('date_to', ?)", (videos[0].date,))
    for v in videos:
        a = v.a
        note = f"videos/{v.date}_{v.code}/note.md"
        out.execute("INSERT INTO videos VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            v.code, v.date, a["title"], a["summary"], v.link, v.plays, v.likes, v.comments, v.duration,
            a["content_type"], " > ".join(a["topic_path"]), "; ".join(tree_paths.get(n, "") for n in v.nodes),
            ", ".join(a["platforms"]), ", ".join(a["tags"]), note))
        transcript = ""
        tj = v.folder / "transcript.json"
        if tj.exists():
            transcript = json.loads(tj.read_text()).get("text", "")
        out.execute("INSERT INTO search VALUES(?,?,?,?,?)", (
            v.code, v.date, "video", a["title"],
            "\n".join([a["summary"], " ".join(a["tags"]), v.caption, transcript])))
        for t in a["tactics"]:
            steps = "\n".join(f"{i}. {s}" for i, s in enumerate(t["steps"], 1))
            out.execute("INSERT INTO tactics VALUES(?,?,?,?,?,?,?,?,?,?)", (
                v.code, v.date, t["name"], t["goal"], steps, ", ".join(t["tools"]), "; ".join(t["numbers"]),
                t["t"], int(t["time_sensitive"]), t["why_time_sensitive"]))
            out.execute("INSERT INTO search VALUES(?,?,?,?,?)", (
                v.code, v.date, f"tactic [{mmss(t['t'])}]", t["name"],
                "\n".join([t["goal"], steps, ", ".join(t["tools"]), "; ".join(t["numbers"])])))
        for p in a["policy_notes"]:
            out.execute("INSERT INTO rules VALUES(?,?,?,?,?)", (v.code, v.date, p["platform"], p["note"], p["t"]))
            out.execute("INSERT INTO search VALUES(?,?,?,?,?)", (
                v.code, v.date, f"rule [{mmss(p['t'])}]", p["platform"], p["note"]))
    for r in con.execute(
        "SELECT s.* FROM stats s JOIN videos v ON v.code=s.code WHERE v.creator=?", (creator,)):
        out.execute("INSERT INTO stats VALUES(?,?,?,?,?)", tuple(r))
    out.commit()
    out.close()
    tmp.replace(path)
    return path
