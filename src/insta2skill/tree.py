"""The knowledge tree: branches (one skill each) > topics > subtopics, with every video placed.

The AI proposes the tree from all topic paths at once, then places videos in batches.
Later syncs place only new videos into the existing tree; `--rebuild-tree` starts over.
"""

from . import corpus
from .ai import AI
from .config import log, slug

BATCH = 60

TREE_SCHEMA = {
    "type": "object", "required": ["branches"],
    "properties": {"branches": {"type": "array", "items": {
        "type": "object", "required": ["name", "description", "topics"],
        "properties": {
            "name": {"type": "string"}, "description": {"type": "string"},
            "topics": {"type": "array", "items": {
                "type": "object", "required": ["name", "description"],
                "properties": {
                    "name": {"type": "string"}, "description": {"type": "string"},
                    "subtopics": {"type": "array", "items": {
                        "type": "object", "required": ["name", "description"],
                        "properties": {"name": {"type": "string"}, "description": {"type": "string"}}}},
                }}},
        }}}},
}

ASSIGN_SCHEMA = {
    "type": "object", "required": ["placements"],
    "properties": {"placements": {"type": "array", "items": {
        "type": "object", "required": ["code", "nodes"],
        "properties": {"code": {"type": "string"},
                       "nodes": {"type": "array", "items": {"type": "string"},
                                 "description": "1-3 node paths, most specific first"}}}}},
}


def line(v: corpus.Video) -> str:
    tactics = "; ".join(t["name"] for t in v.a["tactics"][:6])
    return f"{v.code} | {v.date} | {' > '.join(v.a['topic_path'])} | {v.title} | {tactics}"


def propose(ai: AI, creator: str, videos: list[corpus.Video]) -> dict:
    prompt = "\n".join([
        f"Below is every video by @{creator}: code | date | topic path | title | tactics.",
        "Design a knowledge tree that an AI agent will use to find this creator's know-how.",
        "- 4 to 12 branches. Each branch becomes one agent skill, so a branch is a job someone wants done",
        "  (for example 'Keyword research', 'Instagram growth'), not a format or a date.",
        "- 3 to 12 topics per branch; add subtopics only where a topic has many distinct methods.",
        "- Every video must fit somewhere. Put promos and life stories in their own small branch.",
        "- Short, plain names. Descriptions say what knowledge lives there.",
        "",
        *[line(v) for v in videos],
    ])
    return ai.ask_json(prompt, TREE_SCHEMA)


def save_tree(con, creator: str, proposal: dict):
    con.execute("DELETE FROM video_nodes WHERE node_id IN (SELECT id FROM tree_nodes WHERE creator=?)", (creator,))
    con.execute("DELETE FROM tree_nodes WHERE creator=?", (creator,))

    def add(parent, depth, pos, node, prefix):
        path = f"{prefix}/{slug(node['name'], 40)}" if prefix else slug(node["name"], 40)
        cur = con.execute(
            "INSERT INTO tree_nodes(creator, parent_id, slug, name, description, depth, position) VALUES(?,?,?,?,?,?,?)",
            (creator, parent, path, node["name"], node.get("description", ""), depth, pos))
        return cur.lastrowid, path

    for bi, b in enumerate(proposal["branches"]):
        bid, bpath = add(None, 0, bi, b, "")
        for ti, t in enumerate(b.get("topics") or []):
            tid, tpath = add(bid, 1, ti, t, bpath)
            for si, s in enumerate(t.get("subtopics") or []):
                add(tid, 2, si, s, tpath)


def place(ai: AI, con, creator: str, videos: list[corpus.Video], stop=lambda: False):
    nodes = corpus.tree(con, creator)
    by_path = {n["slug"]: n["id"] for n in nodes}
    listing = "\n".join(f"{n['slug']}  ({n['name']}: {n['description']})" for n in nodes)
    for i in range(0, len(videos), BATCH):
        if stop():
            return False
        batch = videos[i:i + BATCH]
        prompt = "\n".join([
            "Knowledge tree (node path, then name and description):", listing, "",
            "Place each video below in 1-3 nodes, using the exact node paths above, most specific first.",
            "Prefer the deepest node that fits. Videos: code | date | topic path | title | tactics", "",
            *[line(v) for v in batch],
        ])
        out = ai.ask_json(prompt, ASSIGN_SCHEMA)
        codes = {v.code for v in batch}
        placed = 0
        for p in out.get("placements", []):
            if p.get("code") not in codes:
                continue
            for path in p.get("nodes", [])[:3]:
                nid = by_path.get(path.strip().strip("/"))
                if nid:
                    con.execute("INSERT OR IGNORE INTO video_nodes(code, node_id) VALUES(?,?)", (p["code"], nid))
                    placed += 1
        log(f"  placed batch {i // BATCH + 1}: {len(batch)} videos, {placed} placements")
    return True


def build(con, creator: str, ai: AI, rebuild=False, stop=lambda: False):
    videos = corpus.load(con, creator)
    if not videos:
        log("tree: no analyzed videos yet")
        return
    has_tree = bool(corpus.tree(con, creator))
    if rebuild or not has_tree:
        log(f"tree: designing the knowledge tree from {len(videos)} videos")
        save_tree(con, creator, propose(ai, creator, videos))
        todo = videos
    else:
        todo = [v for v in videos if not v.nodes]
    if todo:
        log(f"tree: placing {len(todo)} videos")
        place(ai, con, creator, todo, stop)
    # Anything the AI skipped still needs a home: put it in its best branch by topic name, or the first.
    nodes = corpus.tree(con, creator)
    branches = [n for n in nodes if n["depth"] == 0]
    for v in corpus.load(con, creator):
        if not v.nodes and branches:
            first = (v.a["topic_path"] or [""])[0].lower()
            best = next((b for b in branches if first and first in b["name"].lower()), branches[-1])
            con.execute("INSERT OR IGNORE INTO video_nodes(code, node_id) VALUES(?,?)", (v.code, best["id"]))


def branch_of(nodes: list[dict]) -> dict:
    """node id -> its depth-0 ancestor id."""
    by_id = {n["id"]: n for n in nodes}
    out = {}
    for n in nodes:
        cur = n
        while cur["parent_id"]:
            cur = by_id[cur["parent_id"]]
        out[n["id"]] = cur["id"]
    return out
