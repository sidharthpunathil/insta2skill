"""SQLite store: creators, videos, stats history, the job queue and the knowledge tree.

One file (data/insta2skill.db) holds every creator. Each thread opens its own
connection; WAL mode lets the workers write while `status` reads.
"""

import json
import sqlite3
import time
from pathlib import Path

from .config import data_dir

SCHEMA = """
CREATE TABLE IF NOT EXISTS creators (
  username TEXT PRIMARY KEY,
  user_id TEXT, full_name TEXT, biography TEXT, followers INTEGER,
  profile_json TEXT,
  reels_cursor TEXT, reels_done INTEGER DEFAULT 0,
  posts_cursor TEXT, posts_done INTEGER DEFAULT 0,
  last_sync_at TEXT, created_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS videos (
  code TEXT PRIMARY KEY,
  creator TEXT NOT NULL,
  media_id TEXT, link TEXT, type TEXT, product_type TEXT,
  caption TEXT, published_at TEXT, duration REAL,
  video_url TEXT, image_url TEXT, is_pinned INTEGER DEFAULT 0,
  plays INTEGER, likes INTEGER, comments INTEGER,
  audio_title TEXT, audio_artist TEXT,
  raw_json TEXT,
  title TEXT, summary TEXT,
  discovered_at TEXT DEFAULT (datetime('now')),
  updated_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS videos_creator_date ON videos(creator, published_at);
CREATE TABLE IF NOT EXISTS stats (
  code TEXT NOT NULL, captured_at TEXT NOT NULL,
  plays INTEGER, likes INTEGER, comments INTEGER,
  PRIMARY KEY (code, captured_at)
);
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  creator TEXT NOT NULL, kind TEXT NOT NULL, target TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'queued',
  attempts INTEGER NOT NULL DEFAULT 0,
  run_after REAL NOT NULL DEFAULT 0,
  error TEXT, started_at REAL, finished_at REAL,
  UNIQUE (kind, target)
);
CREATE INDEX IF NOT EXISTS jobs_pick ON jobs(kind, status, run_after);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS tree_nodes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  creator TEXT NOT NULL, parent_id INTEGER, slug TEXT NOT NULL,
  name TEXT NOT NULL, description TEXT, depth INTEGER NOT NULL, position INTEGER
);
CREATE TABLE IF NOT EXISTS video_nodes (
  code TEXT NOT NULL, node_id INTEGER NOT NULL, PRIMARY KEY (code, node_id)
);
CREATE TABLE IF NOT EXISTS stages (
  creator TEXT NOT NULL, stage TEXT NOT NULL, fingerprint TEXT, done_at TEXT,
  PRIMARY KEY (creator, stage)
);
"""

MAX_ATTEMPTS = 4
# Each finished job queues the next one for the same video.
NEXT_KIND = {"download": "transcribe", "transcribe": "frames", "frames": "analyze"}
KINDS = ["download", "transcribe", "frames", "analyze"]


def db_path() -> Path:
    return data_dir() / "insta2skill.db"


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=30000")
    con.executescript(SCHEMA)
    return con


# ---------- settings / pause ----------

def get_setting(con, key, default=None):
    row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(con, key, value):
    con.execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, None if value is None else str(value)),
    )


def is_paused(con, creator) -> bool:
    return get_setting(con, f"paused:{creator}", "0") == "1" or get_setting(con, "paused:*", "0") == "1"


def set_paused(con, creator, on: bool):
    set_setting(con, f"paused:{creator}", "1" if on else "0")


# ---------- creators and videos ----------

def upsert_creator(con, username, profile: dict):
    con.execute(
        """INSERT INTO creators(username, user_id, full_name, biography, followers, profile_json)
           VALUES(?,?,?,?,?,?)
           ON CONFLICT(username) DO UPDATE SET user_id=excluded.user_id, full_name=excluded.full_name,
             biography=excluded.biography, followers=excluded.followers, profile_json=excluded.profile_json""",
        (username, profile.get("id"), profile.get("full_name"), profile.get("biography"),
         profile.get("follower_count"), json.dumps(profile)),
    )


def get_creator(con, username):
    return con.execute("SELECT * FROM creators WHERE username=?", (username,)).fetchone()


def upsert_video(con, creator: str, item: dict, captured_at: str) -> bool:
    """Stores one reel or post. Returns True when it is new."""
    video = item.get("video") or {}
    stats = item.get("stats") or {}
    audio = item.get("audio") or {}
    code = item["code"]
    is_new = con.execute("SELECT 1 FROM videos WHERE code=?", (code,)).fetchone() is None
    con.execute(
        """INSERT INTO videos(code, creator, media_id, link, type, product_type, caption, published_at,
             duration, video_url, image_url, is_pinned, plays, likes, comments, audio_title, audio_artist, raw_json)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(code) DO UPDATE SET caption=COALESCE(excluded.caption, caption),
             published_at=COALESCE(excluded.published_at, published_at),
             duration=COALESCE(excluded.duration, duration),
             video_url=COALESCE(excluded.video_url, video_url), image_url=COALESCE(excluded.image_url, image_url),
             is_pinned=excluded.is_pinned, plays=COALESCE(excluded.plays, plays),
             likes=COALESCE(excluded.likes, likes), comments=COALESCE(excluded.comments, comments),
             raw_json=CASE WHEN excluded.published_at IS NOT NULL THEN excluded.raw_json ELSE raw_json END,
             updated_at=datetime('now')""",
        (code, creator, item.get("id"), item.get("link"), item.get("type"), item.get("product_type"),
         item.get("caption"), item.get("published_at"), video.get("duration_seconds"), video.get("link"),
         item.get("image"), 1 if item.get("is_pinned") else 0, stats.get("play_count") or stats.get("view_count"),
         stats.get("like_count"), stats.get("comment_count"), audio.get("title"), audio.get("artist"),
         json.dumps(item)),
    )
    con.execute(
        "INSERT OR REPLACE INTO stats(code, captured_at, plays, likes, comments) VALUES(?,?,?,?,?)",
        (code, captured_at, stats.get("play_count") or stats.get("view_count"),
         stats.get("like_count"), stats.get("comment_count")),
    )
    return is_new


def videos(con, creator):
    return con.execute(
        "SELECT * FROM videos WHERE creator=? ORDER BY published_at DESC", (creator,)
    ).fetchall()


def video(con, code):
    return con.execute("SELECT * FROM videos WHERE code=?", (code,)).fetchone()


# ---------- job queue ----------

def enqueue(con, creator, kind, target, reset=False):
    if reset:
        con.execute(
            """INSERT INTO jobs(creator, kind, target) VALUES(?,?,?)
               ON CONFLICT(kind, target) DO UPDATE SET status='queued', attempts=0, run_after=0, error=NULL""",
            (creator, kind, target),
        )
    else:
        con.execute("INSERT OR IGNORE INTO jobs(creator, kind, target) VALUES(?,?,?)", (creator, kind, target))


def claim(con, creator, kind):
    """Atomically takes the next runnable job of this kind, or None."""
    return con.execute(
        """UPDATE jobs SET status='running', started_at=?, attempts=attempts+1
           WHERE id = (SELECT id FROM jobs WHERE creator=? AND kind=? AND status='queued' AND run_after<=?
                       ORDER BY id LIMIT 1)
           RETURNING *""",
        (time.time(), creator, kind, time.time()),
    ).fetchone()


def finish(con, job, next_kind: str | None = "auto"):
    con.execute("UPDATE jobs SET status='done', error=NULL, finished_at=? WHERE id=?", (time.time(), job["id"]))
    nxt = NEXT_KIND.get(job["kind"]) if next_kind == "auto" else next_kind
    if nxt:
        enqueue(con, job["creator"], nxt, job["target"], reset=True)  # redoing a step redoes the ones after it


def fail(con, job, error: str, retry=True):
    if retry and job["attempts"] < MAX_ATTEMPTS:
        delay = 30 * 2 ** (job["attempts"] - 1)
        con.execute(
            "UPDATE jobs SET status='queued', run_after=?, error=? WHERE id=?",
            (time.time() + delay, error[:2000], job["id"]),
        )
    else:
        con.execute(
            "UPDATE jobs SET status='failed', error=?, finished_at=? WHERE id=?",
            (error[:2000], time.time(), job["id"]),
        )


def release(con, job):
    """Puts a job back untouched (used when stopping mid-job)."""
    con.execute(
        "UPDATE jobs SET status='queued', attempts=MAX(attempts-1, 0) WHERE id=? AND status='running'", (job["id"],)
    )


def recover_running(con, creator):
    """Jobs left 'running' by a killed process go back to the queue."""
    return con.execute(
        "UPDATE jobs SET status='queued', attempts=MAX(attempts-1, 0) WHERE creator=? AND status='running'",
        (creator,),
    ).rowcount


def retry_failed(con, creator, kind=None):
    q = "UPDATE jobs SET status='queued', attempts=0, run_after=0, error=NULL WHERE creator=? AND status='failed'"
    args = [creator]
    if kind:
        q += " AND kind=?"
        args.append(kind)
    return con.execute(q, args).rowcount


def pending(con, creator, kinds=None) -> int:
    q = "SELECT COUNT(*) FROM jobs WHERE creator=? AND status IN ('queued','running')"
    args = [creator]
    if kinds:
        q += f" AND kind IN ({','.join('?' * len(kinds))})"
        args += list(kinds)
    return con.execute(q, args).fetchone()[0]


def next_run_after(con, creator):
    row = con.execute(
        "SELECT MIN(run_after) FROM jobs WHERE creator=? AND status='queued'", (creator,)
    ).fetchone()
    return row[0]


def job_counts(con, creator):
    rows = con.execute(
        "SELECT kind, status, COUNT(*) n FROM jobs WHERE creator=? GROUP BY kind, status", (creator,)
    ).fetchall()
    out = {}
    for r in rows:
        out.setdefault(r["kind"], {})[r["status"]] = r["n"]
    return out


# ---------- global stages ----------

def stage_fingerprint(con, creator, stage):
    row = con.execute("SELECT fingerprint FROM stages WHERE creator=? AND stage=?", (creator, stage)).fetchone()
    return row["fingerprint"] if row else None


def stage_done(con, creator, stage, fingerprint):
    con.execute(
        """INSERT INTO stages(creator, stage, fingerprint, done_at) VALUES(?,?,?,datetime('now'))
           ON CONFLICT(creator, stage) DO UPDATE SET fingerprint=excluded.fingerprint, done_at=excluded.done_at""",
        (creator, stage, fingerprint),
    )
