"""Knowledge graph in graphify's graph.json format, built from the analyses (no extra AI calls).

Nodes: creator, tree nodes, videos, tactics, tools, platforms and months. Tools and platforms
are shared across videos, which is what links one trick to every other video that uses the
same tool. Then `graphify cluster-only` adds communities, GRAPH_REPORT.md and graph.html, and
`graphify query/explain/path --graph <file>` work on it.
"""

import json
import shutil
import subprocess
from pathlib import Path

from . import corpus
from .config import log, mmss, slug


def build(con, creator: str, out_dir: Path) -> Path:
    videos = corpus.load(con, creator)
    nodes_db = corpus.tree(con, creator)
    nodes, links = {}, []

    def node(nid, label, kind, **extra):
        if nid not in nodes:
            nodes[nid] = {"id": nid, "label": label, "norm_label": label.lower(), "file_type": kind,
                          "_origin": "insta2skill", **extra}
        return nid

    def link(a, b, relation, source_file=None, location=None, weight=1.0):
        links.append({"source": a, "target": b, "relation": relation, "confidence": "EXTRACTED",
                      "confidence_score": 1.0, "source_file": source_file, "source_location": location,
                      "weight": weight})

    root = node(f"creator_{slug(creator)}", f"@{creator}", "creator")
    for n in nodes_db:
        nid = node(f"topic_{slug(n['slug'], 120)}", n["name"], "topic", rationale=n["description"],
                   tree_path=n["slug"])
        parent = next((f"topic_{slug(p['slug'], 120)}" for p in nodes_db if p["id"] == n["parent_id"]), root)
        link(parent, nid, "contains")
    node_ids = {n["id"]: f"topic_{slug(n['slug'], 120)}" for n in nodes_db}

    for v in videos:
        src = f"videos/{v.code}/note.md"
        vid = node(f"video_{v.code}", v.title, "video", source_file=src, source_url=v.link, captured_at=v.date,
                   rationale=v.a["summary"], plays=v.plays, likes=v.likes)
        link(root, vid, "published", src)
        month = node(f"month_{v.date[:7]}", v.date[:7], "month")
        link(vid, month, "published_in", src)
        for nid in v.nodes:
            if nid in node_ids:
                link(vid, node_ids[nid], "covers", src)
        for p in v.a.get("platforms", []):
            link(vid, node(f"platform_{slug(p)}", p, "platform"), "about", src)
        for i, t in enumerate(v.a.get("tactics", [])):
            tid = node(f"tactic_{v.code}_{i}", t["name"], "tactic", source_file=src, source_location=f"[{mmss(t['t'])}]",
                       captured_at=v.date, rationale=t["goal"], time_sensitive=t["time_sensitive"])
            link(vid, tid, "teaches", src, f"[{mmss(t['t'])}]")
            for tool in t.get("tools", []):
                link(tid, node(f"tool_{slug(tool)}", tool, "tool"), "uses", src)
        for tool in v.a.get("tools", []):
            link(vid, node(f"tool_{slug(tool['name'])}", tool["name"], "tool", rationale=tool["what_for"]), "mentions", src)

    graph = {"directed": True, "multigraph": False,
             "graph": {"name": f"@{creator}", "built_by": "insta2skill"},
             "nodes": list(nodes.values()), "links": links, "hyperedges": []}
    gdir = out_dir / "graphify-out"
    gdir.mkdir(parents=True, exist_ok=True)
    path = gdir / "graph.json"
    path.write_text(json.dumps(graph, ensure_ascii=False, indent=1))
    log(f"graph: {len(nodes)} nodes, {len(links)} links")
    if shutil.which("graphify"):
        p = subprocess.run(["graphify", "cluster-only", str(out_dir), "--no-label"], capture_output=True, text=True,
                           timeout=900)
        if p.returncode != 0:
            log(f"graph: graphify cluster-only failed, keeping the plain graph: {p.stderr[-300:]}")
    else:
        log("graph: graphify not installed (uv tool install graphifyy); skipping clustering and graph.html")
    return path
