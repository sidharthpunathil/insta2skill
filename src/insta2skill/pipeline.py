"""Runs the queue: discovery, then per-video download -> transcribe -> frames -> analyze,
then the global stages (tree, graph, skills, export).

Stopping is always safe. `insta2skill pause` (any terminal) or the first Ctrl-C lets the
current jobs finish and exits; a second Ctrl-C stops at once and the next run puts the
interrupted jobs back in the queue. Running the same command again resumes.
"""

import json
import os
import signal
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import analyze, asr, db, media
from .ai import AI, UsageLimit
from .config import creator_dir, log
from .scraper import Scraper, discover, refresh_media
from .scraper import degraded as scraper_degraded


@dataclass
class Options:
    sync: bool = False
    include_posts: bool = False
    no_asr: bool = False
    jobs: int = 4  # parallel analyze calls
    downloads: int = 3
    max_frames: int = 20  # scene-change frames per video, sent to the analysis
    frame_width: int = 720  # wide enough to read small on-screen text
    limit: int = 0  # only process the newest N videos (0 = all)
    video_only: bool = False  # stop after per-video jobs
    steps: tuple = ("download", "transcribe", "frames", "analyze")  # which per-video steps get workers
    stages: list = field(default_factory=lambda: ["tree", "graph", "skills", "export"])


class Lock:
    """One runner per creator, so two terminals never work the same queue."""

    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        if self.path.exists():
            try:
                pid = int(self.path.read_text())
                os.kill(pid, 0)
                raise SystemExit(f"Already running (pid {pid}). Use `insta2skill pause` to stop it.")
            except (ValueError, ProcessLookupError, PermissionError):
                pass
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(str(os.getpid()))
        return self

    def __exit__(self, *exc):
        self.path.unlink(missing_ok=True)


class Pipeline:
    def __init__(self, creator: str, ai: AI, big_ai: AI, opts: Options):
        self.creator = creator
        self.root = creator_dir(creator)
        self.ai, self.big_ai, self.opts = ai, big_ai, opts
        self.stop = threading.Event()
        self.discovering = threading.Event()
        self.scraper = None
        self.counts = {"done": 0, "failed": 0}
        self.count_lock = threading.Lock()

    # ---------- control ----------

    def should_stop(self, con) -> bool:
        return self.stop.is_set() or db.is_paused(con, self.creator)

    def install_signals(self):
        def handler(signum, frame):
            if self.stop.is_set():
                log("Stopping now. Unfinished jobs go back to the queue on the next run.")
                os._exit(130)
            log("Finishing the current jobs, then stopping (Ctrl-C again to stop now)...")
            self.stop.set()

        signal.signal(signal.SIGINT, handler)
        signal.signal(signal.SIGTERM, handler)

    # ---------- main ----------

    def run(self):
        con = db.connect()
        with Lock(self.root / ".lock"):
            self.install_signals()
            back = db.recover_running(con, self.creator)
            if back:
                log(f"Put {back} interrupted jobs back in the queue")
            self.scraper = Scraper()
            if self.opts.limit:
                self._apply_limit(con)
            else:
                con.execute("UPDATE jobs SET status='queued' WHERE creator=? AND status='held'", (self.creator,))
            threads = []
            if self.opts.sync or not self._discovery_done(con):
                self.discovering.set()
                threads.append(threading.Thread(target=self._discover, name="discover", daemon=True))
            pools = {"download": self.opts.downloads, "transcribe": 1, "frames": 2, "analyze": self.opts.jobs}
            for kind, n in pools.items():
                for i in range(n if kind in self.opts.steps else 0):
                    threads.append(threading.Thread(target=self._worker, args=(kind,), name=f"{kind}-{i}", daemon=True))
            for t in threads:
                t.start()
            self._progress_loop(con, threads)
            if self.should_stop(con):
                self._stopped_message(con)
                return False
            failed = db.job_counts(con, self.creator)
            if self.opts.video_only or "analyze" not in self.opts.steps:
                return True
            from . import stages

            for stage in self.opts.stages:
                if self.should_stop(con):
                    self._stopped_message(con)
                    return False
                stages.run(stage, con, self.creator, self.big_ai, stop=lambda: self.should_stop(con))
            log(f"Done. AI calls: {self.ai.usage['calls'] + self.big_ai.usage['calls']}, "
                f"cost ${self.ai.usage['cost_usd'] + self.big_ai.usage['cost_usd']:.2f}")
            if any(v.get("failed") for v in failed.values()):
                log("Some jobs failed; see `insta2skill status` and `insta2skill retry`.")
            return True

    def _discovery_done(self, con) -> bool:
        row = db.get_creator(con, self.creator)
        if not row:
            return False
        return bool(row["reels_done"]) and (bool(row["posts_done"]) or not self.opts.include_posts)

    def _apply_limit(self, con):
        """--limit N: work only on the newest N known videos (useful for a first look)."""
        rows = con.execute(
            "SELECT code FROM videos WHERE creator=? ORDER BY published_at DESC LIMIT ?",
            (self.creator, self.opts.limit)).fetchall()
        keep = {r["code"] for r in rows}
        con.execute(
            f"UPDATE jobs SET status='held' WHERE creator=? AND status='queued' AND target NOT IN "
            f"({','.join('?' * len(keep)) or 'NULL'})", (self.creator, *keep))

    def _discover(self):
        con = db.connect()

        def enough():  # --limit: no need to page further back than the newest N
            known = con.execute("SELECT COUNT(*) FROM videos WHERE creator=?", (self.creator,)).fetchone()[0]
            return bool(self.opts.limit) and known >= self.opts.limit

        try:
            n = discover(con, self.scraper, self.creator, sync=self.opts.sync,
                         include_posts=self.opts.include_posts, stop=lambda: self.should_stop(con) or enough())
            log(f"Discovery {'paused' if self.should_stop(con) else 'finished'}: {n} new")
            if self.opts.limit:
                self._apply_limit(con)
        except Exception as e:  # keep the workers going on what is already known
            log(f"Discovery stopped: {e}. Run again to resume from the saved page.")
        finally:
            self.discovering.clear()

    def _worker(self, kind):
        con = db.connect()
        handler = getattr(self, f"do_{kind}")
        while not self.should_stop(con):
            job = db.claim(con, self.creator, kind)
            if job is None:
                if not self.discovering.is_set() and db.pending(con, self.creator, self.opts.steps) == 0:
                    return
                time.sleep(2)
                continue
            try:
                nxt = handler(job)
                db.finish(con, job, nxt)
                with self.count_lock:
                    self.counts["done"] += 1
            except UsageLimit as e:  # quota used up: put the job back and stop the whole run
                db.release(con, job)
                if not self.stop.is_set():
                    log(f"AI usage limit reached, stopping: {str(e)[:200]}")
                    (self.root.parent / ".usage-limit").write_text(str(e))
                    self.stop.set()
            except Exception as e:
                db.fail(con, job, f"{type(e).__name__}: {e}")
                log(f"  {kind} {job['target']} failed (try {job['attempts']}): {type(e).__name__}: {str(e)[:200]}")
                with self.count_lock:
                    self.counts["failed"] += 1

    def _progress_loop(self, con, threads):
        last = 0
        while any(t.is_alive() for t in threads):
            time.sleep(1)
            if time.time() - last >= 30:
                last = time.time()
                c = db.job_counts(con, self.creator)
                parts = []
                for k in db.KINDS:
                    s = c.get(k, {})
                    parts.append(f"{k} {s.get('done', 0)}/{sum(s.values())}" + (f" ({s['failed']} failed)" if s.get("failed") else ""))
                log("progress: " + " · ".join(parts))
            if self.should_stop(con) and not self.stop.is_set():
                log("Paused: finishing the current jobs...")
                self.stop.set()

    def _stopped_message(self, con):
        why = "Paused" if db.is_paused(con, self.creator) else "Stopped"
        log(f"{why}. Run `insta2skill {'resume' if why == 'Paused' else 'run'} {self.creator}` to continue.")

    # ---------- per-video jobs ----------

    def _folder(self, code) -> Path:
        return media.video_dir(self.root, code)

    def do_download(self, job):
        con = db.connect()
        code = job["target"]
        v = db.video(con, code)
        item = json.loads(v["raw_json"])

        def refresh():
            fresh = refresh_media(self.scraper, code)
            db.upsert_video(con, self.creator, fresh, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
            return fresh

        if scraper_degraded(item):  # stored from a stripped answer: get the real links first
            item = refresh()
        saved = media.download_item(item, self._folder(code), refresh=refresh)
        con.close()
        return "transcribe" if any(n.endswith(".mp4") for n in saved) else "analyze"

    def do_transcribe(self, job):
        folder = self._folder(job["target"])
        out = folder / "transcript.json"
        if out.exists():
            return "frames"
        con = db.connect()
        caption = db.video(con, job["target"])["caption"] or ""
        con.close()
        parts = []
        for video in videos_in(folder):  # the reel, or every video slide of a carousel
            if self.opts.no_asr or not media.has_audio(video):
                continue
            wav = folder / "audio.wav"
            media.extract_audio(video, wav)
            r = asr.transcribe(wav, context=caption)
            wav.unlink(missing_ok=True)
            parts.append((video.stem, r))
        if not parts:
            result = {"text": "", "words": [], "segments": [], "skipped": True}
        elif len(parts) == 1:
            result = parts[0][1]
        else:  # carousel: label each slide's speech; timestamps stay relative to that slide
            result = {"text": "\n".join(f"[{name}] {r['text']}" for name, r in parts),
                      "words": [], "segments": [{**seg, "slide": name} for name, r in parts for seg in r["segments"]]}
        out.write_text(json.dumps(result, ensure_ascii=False, indent=1))
        return "frames"

    def do_frames(self, job):
        folder = self._folder(job["target"])
        if (folder / "frames" / "index.json").exists():
            return "analyze"
        videos = videos_in(folder)
        if not videos:
            return "analyze"
        if len(videos) == 1:
            video = videos[0]
            times = media.pick_frames(media.scene_times(video), media.duration(video), self.opts.max_frames)
            media.grab_frames(video, folder / "frames", times, self.opts.frame_width)
            return "analyze"
        index = []  # carousel: frames from every video slide, sharing the frame budget
        each = max(3, self.opts.max_frames // len(videos))
        for video in videos:
            times = media.pick_frames(media.scene_times(video), media.duration(video), each)
            for f in media.grab_frames(video, folder / "frames" / video.stem, times, self.opts.frame_width):
                index.append({**f, "file": f"frames/{video.stem}/{f['file'].split('/', 1)[1]}", "slide": video.stem})
        (folder / "frames" / "index.json").write_text(json.dumps(index, indent=1))
        return "analyze"

    def do_analyze(self, job):
        code = job["target"]
        folder = self._folder(code)
        con = db.connect()
        v = db.video(con, code)
        transcript = analyze.load(folder, "transcript.json")
        frames = analyze.load(folder / "frames", "index.json") or []
        images = [folder / f["file"] for f in frames]
        slides = sorted(folder.glob("slide*.jpg"))  # image slides of a carousel are content too
        if not images and not slides:
            slides = sorted(folder.glob("cover.jpg"))  # a single photo post
        images += slides[:20]
        frames += [{"t": 0, "file": p.name, "slide": p.stem} for p in slides[:20]]
        result = self.ai.ask_json(analyze.prompt(v, transcript, frames, self.creator), analyze.SCHEMA,
                                  images=images, system=analyze.SYSTEM)
        (folder / "analysis.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
        (folder / "note.md").write_text(analyze.render_note(v, result, transcript, frames))
        con.execute("UPDATE videos SET title=?, summary=? WHERE code=?", (result["title"], result["summary"], code))
        con.close()
        log(f"  analyzed {code} ({(v['published_at'] or '')[:10]}): {result['title']}")
        return None


def videos_in(folder: Path) -> list[Path]:
    """The reel's video, or a carousel's video slides in order."""
    main = folder / "video.mp4"
    return [main] if main.exists() else sorted(folder.glob("slide*.mp4"))


def check_ready(opts: Options, ai: AI) -> list[str]:
    problems = []
    import shutil

    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            problems.append(f"{tool} not found: brew install ffmpeg")
    if not opts.no_asr and (why := asr.available()):
        problems.append(f"speech-to-text: {why} (or pass --no-asr to use captions only)")
    if why := ai.check():
        problems.append(f"AI: {why}")
    return problems
