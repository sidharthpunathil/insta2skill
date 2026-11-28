import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

from insta2skill import asr, db, media, skills
from insta2skill.ai import parse_json


@pytest.fixture
def con(tmp_path):
    return db.connect(tmp_path / "t.db")


def item(code, date="2026-01-02T03:04:05Z", plays=10):
    return {"code": code, "id": "1", "link": f"https://www.instagram.com/reel/{code}/", "type": "video",
            "product_type": "reel", "caption": "cap", "published_at": date,
            "video": {"link": "https://x/v.mp4", "duration_seconds": 30}, "stats": {"play_count": plays}}


def test_queue_claim_chain_and_retry(con):
    assert db.upsert_video(con, "u", item("A"), "t1") is True
    assert db.upsert_video(con, "u", item("A", plays=20), "t2") is False  # update, new stats row
    assert con.execute("SELECT COUNT(*) FROM stats WHERE code='A'").fetchone()[0] == 2
    db.enqueue(con, "u", "download", "A")
    job = db.claim(con, "u", "download")
    assert job["status"] == "running" and db.claim(con, "u", "download") is None
    db.finish(con, job)
    assert db.claim(con, "u", "transcribe")["target"] == "A"  # next step queued

    db.enqueue(con, "u", "download", "B")
    job = db.claim(con, "u", "download")
    db.fail(con, job, "boom")
    assert db.claim(con, "u", "download") is None  # backoff: not runnable yet
    con.execute("UPDATE jobs SET run_after=0")
    for _ in range(db.MAX_ATTEMPTS - 1):
        job = db.claim(con, "u", "download")
        db.fail(con, job, "boom")
        con.execute("UPDATE jobs SET run_after=0")
    assert con.execute("SELECT status FROM jobs WHERE target='B'").fetchone()[0] == "failed"
    assert db.retry_failed(con, "u") == 1


def test_recover_running_and_pause(con):
    db.enqueue(con, "u", "analyze", "A")
    db.claim(con, "u", "analyze")
    assert db.recover_running(con, "u") == 1
    assert db.claim(con, "u", "analyze")["attempts"] == 1  # the interrupted try is not counted
    assert not db.is_paused(con, "u")
    db.set_paused(con, "u", True)
    assert db.is_paused(con, "u") and not db.is_paused(con, "other")
    db.set_paused(con, "*", True)
    assert db.is_paused(con, "other")


def test_pick_frames():
    times = [0.2, 1.0, 3.0, 3.5, 9.0, 12.0, 29.9]
    assert media.pick_frames(times, 30) == [0.5, 3.0, 9.0, 12.0]
    many = [float(i) * 2.5 for i in range(1, 40)]
    picked = media.pick_frames(many, 100, max_frames=5)
    assert len(picked) == 5 and picked[0] == 0.5 and picked == sorted(picked)


def test_segments_split_on_pause_and_length():
    words = [["a", 0, 0.2], ["b", 0.3, 0.5], ["c", 2.0, 2.2]]
    segs = asr.segments(words)
    assert [s["text"] for s in segs] == ["a b", "c"] and segs[1]["start"] == 2.0
    long = [[f"w{i}", i * 0.1, i * 0.1 + 0.05] for i in range(30)]
    assert len(asr.segments(long, max_words=14)) == 3


def test_lint(tmp_path):
    (tmp_path / "references").mkdir()
    (tmp_path / "references" / "a.md").write_text("x")
    good = "# T\n\n1. Step (DXs4k6nD3V6, 2026-04-29)\n\nSee references/a.md\n\n## Troubleshooting\n"
    assert skills.lint("edward-builds-seo", "Does X. Use when Y.", good, tmp_path) == []
    errs = skills.lint("Claude Skill", "a <b>", good.replace("references/a.md", "references/missing.md"), tmp_path)
    assert any("bad name" in e for e in errs) and any("angle" in e for e in errs) and any("missing" in e for e in errs)
    assert skills.skill_name("anthropic.fan", "SEO tips") == "x-fan-seo-tips"


def test_parse_json():
    assert parse_json('Sure:\n```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json('x {"b": [1, 2]} y') == {"b": [1, 2]}


def test_kb_script_search(tmp_path, monkeypatch, capsys):
    path = tmp_path / "kb.sqlite"
    con = sqlite3.connect(path)
    con.executescript("""
      CREATE TABLE videos (code TEXT, date TEXT, title TEXT, summary TEXT, link TEXT, plays INTEGER, likes INTEGER,
        comments INTEGER, duration REAL, content_type TEXT, topic_path TEXT, tree TEXT, platforms TEXT, tags TEXT, note TEXT);
      CREATE VIRTUAL TABLE search USING fts5(code UNINDEXED, date UNINDEXED, kind UNINDEXED, title, body);
      INSERT INTO search VALUES('A', '2025-06-28', 'video', 'Regex in Search Console', 'paste this regex filter');
      INSERT INTO search VALUES('B', '2026-04-29', 'video', 'Gmail logo', 'animate your logo');
    """)
    con.commit()
    spec = importlib.util.spec_from_file_location("kb", Path(skills.__file__).parent / "templates" / "kb.py")
    kb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(kb)
    monkeypatch.setenv("INSTA2SKILL_KB", str(path))
    kb.main(["search", "regex", "console"])
    out = capsys.readouterr().out
    assert "A video: Regex in Search Console" in out and "Gmail" not in out


def test_usage_limit_detection():
    from insta2skill.ai import LIMIT_RE
    assert LIMIT_RE.search("You've hit your 5-hour limit · resets 8:40am")
    assert not LIMIT_RE.search("bad JSON in reply")


def test_videos_in_carousel(tmp_path):
    from insta2skill.pipeline import videos_in
    (tmp_path / "slide02.mp4").write_bytes(b"")
    (tmp_path / "slide01.mp4").write_bytes(b"")
    assert [p.name for p in videos_in(tmp_path)] == ["slide01.mp4", "slide02.mp4"]
    (tmp_path / "video.mp4").write_bytes(b"")
    assert [p.name for p in videos_in(tmp_path)] == ["video.mp4"]


def test_pick_frames_new_cap():
    from insta2skill.media import pick_frames
    times = [i * 1.6 for i in range(1, 60)]
    picked = pick_frames(times, 100.0)
    assert len(picked) == 20 and picked[0] == 0.5


def test_playbook_change_detection(con, tmp_path, monkeypatch, capsys):
    """Old playbooks are adopted before new videos arrive; only changed topics get briefs, and
    finish records a playbook only once an agent has rewritten it."""
    import os
    from types import SimpleNamespace
    from insta2skill import stages

    skills_dir = tmp_path / "kb" / "skills"
    out = skills_dir / "edward-builds-seo" / "references" / "playbooks" / "titles.md"
    out.parent.mkdir(parents=True)
    out.write_text("old playbook")
    topic = {"name": "Titles", "description": "d"}
    vids = [SimpleNamespace(date="2026-01-01")]
    state = {"fp": "v1"}

    def jobs(con, creator):
        fresh = out.exists() and db.stage_fingerprint(con, creator, "playbook:x") == state["fp"]
        yield topic, vids, out, "playbook:x", state["fp"], not fresh

    monkeypatch.setattr(stages, "playbook_jobs", jobs)
    monkeypatch.setattr(stages, "kb_dir", lambda c: tmp_path / "kb")
    monkeypatch.setattr(stages, "playbook_brief", lambda *a, **k: "brief")
    monkeypatch.setattr(skills, "sources_table", lambda v: "\n\n## Sources (every video on this topic)\n")

    stages.adopt_playbooks(con, "edward.builds")  # what the tree stage does first
    assert db.stage_fingerprint(con, "edward.builds", "playbook:x") == "v1"
    stages.prep_playbooks(con, "edward.builds")
    assert not (out.parent.parent.parent / "_playbooks_work").exists()

    state["fp"] = "v2"  # the tree stage placed a new video in this topic
    stages.prep_playbooks(con, "edward.builds")
    brief = out.parent.parent.parent / "_playbooks_work" / "titles.md"
    assert brief.exists()

    os.utime(out, (0, 0))  # agent has not rewritten it yet
    stages.finish_playbooks(con, "edward.builds")
    assert db.stage_fingerprint(con, "edward.builds", "playbook:x") == "v1" and brief.exists()

    out.write_text("new playbook — rewritten")
    stages.finish_playbooks(con, "edward.builds")
    assert db.stage_fingerprint(con, "edward.builds", "playbook:x") == "v2"
    assert not brief.exists() and not brief.parent.exists()
    assert out.read_text().startswith("new playbook, rewritten") and "## Sources" in out.read_text()


def test_transcript_md():
    from insta2skill.bundle import transcript_md
    out = transcript_md({"title": "T", "code": "ABC", "date": "2026-01-02", "link": "L"},
                        {"segments": [{"start": 0, "text": " hi "}, {"start": 65.4, "text": "there"}, {"start": 70, "text": " "}]})
    assert out.splitlines()[0] == "# Transcript: T"
    assert "[00:00] hi" in out and "[01:05] there" in out and "[01:10]" not in out
    assert "hello" in transcript_md({"code": "X"}, {"text": "hello", "segments": []})


def test_kb_script_finds_library(tmp_path, monkeypatch, capsys):
    """kb.py run from a bundle prints the note and transcript paths from the master's library."""
    import sqlite3
    import shutil as sh
    tpl = Path(__file__).parent.parent / "src" / "insta2skill" / "templates" / "kb.py"
    router = tmp_path / "skills" / "x-playbook"
    (router / "scripts").mkdir(parents=True)
    (router / "assets").mkdir()
    sh.copy(tpl, router / "scripts" / "kb.py")
    con = sqlite3.connect(router / "assets" / "kb.sqlite")
    con.execute("CREATE TABLE videos (code, date, title, summary, link, plays, likes, comments, tree, topic_path, note)")
    con.execute("CREATE TABLE tactics (code, name, goal, steps, tools, numbers, time_sensitive, why)")
    con.execute("CREATE TABLE rules (code, date, platform, note)")
    con.execute("INSERT INTO videos VALUES ('ABC', '2026-01-02', 'T', 'S', 'L', 1, 1, 1, 't', 'p', 'videos/2026-01-02_ABC/note.md')")
    con.commit(); con.close()
    vid = tmp_path / "skills" / "x-master" / "library" / "videos" / "2026-01-02_ABC"
    vid.mkdir(parents=True)
    (vid / "note.md").write_text("note")
    (vid / "transcript.md").write_text("[00:00] words")
    (vid / "frames").mkdir()
    (vid / "frames" / "t00m03s.jpg").write_bytes(b"")
    spec = importlib.util.spec_from_file_location("kbmod", router / "scripts" / "kb.py")
    kb = importlib.util.module_from_spec(spec); spec.loader.exec_module(kb)
    monkeypatch.delenv("INSTA2SKILL_LIBRARY", raising=False)
    kb.main(["video", "ABC"])
    out = capsys.readouterr().out
    assert str(vid / "note.md") in out and str(vid / "transcript.md") in out
    assert f"frames: {vid / 'frames'} (1 images, named by time: t00m03s)" in out
    kb.main(["transcript", "ABC"])
    assert "[00:00] words" in capsys.readouterr().out


def test_linkify_citations():
    from insta2skill.bundle import linkify
    links = {"DY18KCpspFb": "https://www.instagram.com/reel/DY18KCpspFb/", "DYaU2YNPMoz": "https://x/DYaU2YNPMoz/"}
    text = ("Do it (DY18KCpspFb, 2026-05-27, 00:12; DYaU2YNPMoz, 2026-05-16). "
            "Unknown (AAAAAAAAAAA, 2026-01-01). Already [DY18KCpspFb](https://www.instagram.com/reel/DY18KCpspFb/). "
            "Code only `DY18KCpspFb`, 2026-05-27.")
    out = linkify(text, links)
    assert "([DY18KCpspFb](https://www.instagram.com/reel/DY18KCpspFb/), 2026-05-27, 00:12; [DYaU2YNPMoz](https://x/DYaU2YNPMoz/), 2026-05-16)" in out
    assert "(AAAAAAAAAAA, 2026-01-01)" in out
    assert out.count("[DY18KCpspFb]") == 2 and "`DY18KCpspFb`" in out
    assert linkify(out, links) == out  # running twice changes nothing


def test_add_link_rule():
    from insta2skill.bundle import add_link_rule
    body = "## Critical\n\n- Every fact.\n- Say the date when you give advice, like X.\n- When two videos disagree."
    out = add_link_rule(body)
    lines = out.splitlines()
    assert lines[4].startswith("- Show the source video's link") and lines[5].startswith("- When two")
    assert add_link_rule(out) == out
    assert add_link_rule("no section") == "no section"
