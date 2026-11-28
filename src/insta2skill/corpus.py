"""Loads every analyzed video of a creator, with its tree placement, for the global stages."""

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from . import db
from .config import creator_dir


@dataclass
class Video:
    code: str
    date: str  # YYYY-MM-DD
    published_at: str
    link: str
    plays: int
    likes: int
    comments: int
    duration: float
    caption: str
    a: dict  # analysis.json
    folder: Path
    nodes: list = field(default_factory=list)  # tree node ids

    @property
    def title(self):
        return self.a["title"].replace(" \u2014 ", ", ").replace("\u2014", ", ").replace("\u2013", "-")

    def cite(self, t: float | None = None) -> str:
        from .config import mmss

        return f"({self.code}, {self.date}{', ' + mmss(t) if t else ''})"


def load(con, creator: str) -> list[Video]:
    root = creator_dir(creator) / "videos"
    out = []
    node_map = {}
    for r in con.execute(
        "SELECT vn.code, vn.node_id FROM video_nodes vn JOIN tree_nodes t ON t.id=vn.node_id WHERE t.creator=?",
        (creator,)):
        node_map.setdefault(r["code"], []).append(r["node_id"])
    for v in db.videos(con, creator):
        p = root / v["code"] / "analysis.json"
        if not p.exists():
            continue
        out.append(Video(
            code=v["code"], date=(v["published_at"] or "")[:10], published_at=v["published_at"] or "",
            link=v["link"], plays=v["plays"] or 0, likes=v["likes"] or 0, comments=v["comments"] or 0,
            duration=v["duration"] or 0, caption=v["caption"] or "", a=json.loads(p.read_text()),
            folder=p.parent, nodes=node_map.get(v["code"], []),
        ))
    return out  # newest first


def fingerprint(videos: list[Video], extra: str = "") -> str:
    h = hashlib.sha256(extra.encode())
    for v in sorted(videos, key=lambda v: v.code):
        h.update(v.code.encode())
        h.update(json.dumps(v.a, sort_keys=True).encode())
    return h.hexdigest()[:16]


def tree(con, creator: str) -> list[dict]:
    rows = con.execute("SELECT * FROM tree_nodes WHERE creator=? ORDER BY depth, position, id", (creator,)).fetchall()
    return [dict(r) for r in rows]
