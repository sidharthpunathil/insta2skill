"""Per-video study: one AI call turns metadata, transcript and frames into structured knowledge."""

import json
from pathlib import Path

from .config import mmss

_str = {"type": "string"}
_strs = {"type": "array", "items": _str}
_t = {"type": "number", "description": "seconds into the video, 0 if from the caption"}

SCHEMA = {
    "type": "object",
    "required": ["title", "summary", "content_type", "topic_path", "platforms", "tags", "tactics", "tools",
                 "claims", "policy_notes", "warnings", "resources", "quotes", "on_screen", "hook", "cta", "is_promo"],
    "properties": {
        "title": {"type": "string", "description": "specific title, max 80 chars, names the actual trick"},
        "summary": {"type": "string", "description": "2-4 sentences: what is taught and why it works"},
        "content_type": {"type": "string",
                         "enum": ["tutorial", "tip", "case_study", "story", "opinion", "news", "promo", "other"]},
        "topic_path": {**_strs, "description": "2-4 levels, broad to narrow, e.g. [SEO, Google Search Console, Regex query filters]"},
        "platforms": {**_strs, "description": "platforms or products the advice is about, e.g. Google Search, Instagram, ChatGPT"},
        "tags": _strs,
        "hook": {"type": "object", "required": ["text", "t"], "properties": {"text": _str, "t": _t}},
        "tactics": {"type": "array", "items": {
            "type": "object",
            "required": ["name", "goal", "steps", "tools", "numbers", "t", "time_sensitive", "why_time_sensitive"],
            "properties": {
                "name": _str, "goal": _str,
                "steps": {**_strs, "description": "every step in order, with exact settings, menu paths, prompts, regexes"},
                "tools": _strs, "numbers": {**_strs, "description": "every figure, threshold, price, stat, as said"},
                "t": _t,
                "time_sensitive": {"type": "boolean",
                                   "description": "true if it depends on a platform feature, policy, algorithm, price or UI that can change"},
                "why_time_sensitive": _str,
            }}},
        "tools": {"type": "array", "items": {"type": "object", "required": ["name", "what_for"],
                                             "properties": {"name": _str, "what_for": _str, "url": _str}}},
        "claims": {"type": "array", "items": {"type": "object", "required": ["claim", "kind", "t"], "properties": {
            "claim": _str, "t": _t,
            "kind": {"type": "string", "enum": ["stat", "policy", "algorithm", "result", "opinion", "prediction"]}}}},
        "policy_notes": {"type": "array", "items": {"type": "object", "required": ["note", "platform", "t"],
                                                    "properties": {"note": _str, "platform": _str, "t": _t}},
                         "description": "statements about how a platform's rules, ranking or features work right now"},
        "warnings": _strs,
        "resources": {"type": "array", "items": {"type": "object", "required": ["name"],
                                                 "properties": {"name": _str, "url": _str}}},
        "quotes": {"type": "array", "items": {"type": "object", "required": ["text", "t"],
                                              "properties": {"text": _str, "t": _t}}},
        "on_screen": {"type": "array", "items": {"type": "object", "required": ["t", "shows"],
                                                 "properties": {"t": _t, "shows": _str}},
                      "description": "what the frames show that the audio does not say: text overlays, UI, numbers"},
        "cta": _str,
        "is_promo": {"type": "boolean", "description": "mainly an ad or a pitch for the creator's own product"},
    },
}

SYSTEM = (
    "You study short-form videos and turn each one into exact, reusable knowledge for an AI agent. "
    "Never invent anything: every item must come from the transcript, the caption or a frame. "
    "Keep exact wording for settings, prompts, regexes, menu paths, numbers and tool names."
)


def prompt(v, transcript: dict | None, frames: list[dict], creator: str) -> str:
    lines = [
        f"Creator: @{creator}",
        f"Video: {v['link']}  (code {v['code']}, {v['product_type'] or v['type']})",
        f"Published: {v['published_at']}",
        f"Length: {round(v['duration'] or 0)}s   Plays: {v['plays']}   Likes: {v['likes']}   Comments: {v['comments']}",
        "", "Caption:", v["caption"] or "(none)", "",
    ]
    if transcript and transcript.get("segments"):
        lines.append("Transcript ([mm:ss] start of each line):")
        lines += [f"[{mmss(s['start'])}] {s['text']}" for s in transcript["segments"]]
    elif transcript and transcript.get("text"):
        lines += ["Transcript:", transcript["text"]]
    else:
        lines.append("Transcript: (no speech; rely on the caption and frames)")
    if frames:
        lines += ["", "Frames (scene changes), file and time:"]
        lines += [f"- {f['file']} at [{mmss(f['t'])}]" for f in frames]
    lines += [
        "",
        "Extract everything this video teaches:",
        "- tactics: every distinct trick or method with all steps in order. A video can hold several.",
        "- Copy exact regexes, prompts, settings and numbers. Read on-screen text from the frames.",
        "- Mark time_sensitive when the advice depends on a platform feature, policy, ranking behaviour, "
        "price or UI that may change, and say why.",
        "- policy_notes: statements about how Google, Instagram, TikTok, AI search etc. work right now.",
        "- t is the second in the video where it is said or shown.",
        "- topic_path goes broad to narrow and uses common names (SEO, Google Search Console, Reddit marketing...).",
    ]
    return "\n".join(lines)


def render_note(v, a: dict, transcript: dict | None, frames: list[dict]) -> str:
    """The per-video markdown note that skills and agents cite."""
    date = (v["published_at"] or "")[:10]
    out = [
        f"# {a['title']}",
        "",
        f"- Video: {v['link']} (`{v['code']}`)",
        f"- Published: {date}",
        f"- Topic: {' > '.join(a['topic_path'])}",
        f"- Type: {a['content_type']}{' (promo)' if a.get('is_promo') else ''}",
        f"- Platforms: {', '.join(a['platforms']) or '-'}",
        f"- Plays {v['plays'] or 0:,} · likes {v['likes'] or 0:,} · comments {v['comments'] or 0:,} · {round(v['duration'] or 0)}s",
        f"- Tags: {', '.join(a['tags'])}",
        "",
        a["summary"],
        "",
    ]
    if a.get("hook", {}).get("text"):
        out += [f"**Hook** [{mmss(a['hook']['t'])}]: {a['hook']['text']}", ""]
    for i, t in enumerate(a["tactics"], 1):
        flag = f" (time-sensitive as of {date}: {t['why_time_sensitive']})" if t["time_sensitive"] else ""
        out += [f"## Tactic {i}: {t['name']} [{mmss(t['t'])}]{flag}", "", f"Goal: {t['goal']}", ""]
        out += [f"{n}. {s}" for n, s in enumerate(t["steps"], 1)]
        if t["tools"]:
            out += ["", f"Tools: {', '.join(t['tools'])}"]
        if t["numbers"]:
            out += [f"Numbers: {'; '.join(t['numbers'])}"]
        out.append("")
    sections = [
        ("Tools", [f"- {x['name']}: {x['what_for']}{' (' + x['url'] + ')' if x.get('url') else ''}" for x in a["tools"]]),
        ("Claims", [f"- [{mmss(c['t'])}] ({c['kind']}) {c['claim']}" for c in a["claims"]]),
        (f"Platform rules as of {date}", [f"- [{mmss(p['t'])}] {p['platform']}: {p['note']}" for p in a["policy_notes"]]),
        ("Warnings", [f"- {w}" for w in a["warnings"]]),
        ("Resources", [f"- {r['name']}{': ' + r['url'] if r.get('url') else ''}" for r in a["resources"]]),
        ("On screen", [f"- [{mmss(o['t'])}] {o['shows']}" for o in a["on_screen"]]),
        ("Quotes", [f"- [{mmss(q['t'])}] \"{q['text']}\"" for q in a["quotes"]]),
    ]
    for head, rows in sections:
        if rows:
            out += [f"## {head}", "", *rows, ""]
    if a.get("cta"):
        out += [f"CTA: {a['cta']}", ""]
    if frames:
        out += ["## Frames", "", *[f"- [{mmss(f['t'])}] ![]({f['file']})" for f in frames], ""]
    out += ["## Caption", "", v["caption"] or "(none)", ""]
    if transcript and transcript.get("segments"):
        out += ["## Transcript", "", *[f"[{mmss(s['start'])}] {s['text']}" for s in transcript["segments"]], ""]
    return "\n".join(out)


def load(folder: Path, name: str):
    p = folder / name
    return json.loads(p.read_text()) if p.exists() else None
