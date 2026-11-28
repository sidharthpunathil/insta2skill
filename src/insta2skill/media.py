"""Downloads, audio extraction and scene-change frames (ffmpeg)."""

import json
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

from .config import USER_AGENT, mmss


def video_dir(creator_root: Path, code: str) -> Path:
    d = creator_root / "videos" / code
    d.mkdir(parents=True, exist_ok=True)
    return d


def fetch(url: str, dest: Path, timeout=120) -> None:
    """Streams a URL to dest through a .part file, so a stopped download never looks finished."""
    part = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp, open(part, "wb") as out:
        shutil.copyfileobj(resp, out, 1 << 20)
    if part.stat().st_size == 0:
        part.unlink()
        raise RuntimeError(f"empty download from {url[:80]}")
    part.rename(dest)


def media_urls(item: dict) -> list[tuple[str, str]]:
    """(filename, url) for everything worth keeping from a reel or post."""
    out = []
    if (item.get("video") or {}).get("link"):
        out.append(("video.mp4", item["video"]["link"]))
    if item.get("image"):
        out.append(("cover.jpg", item["image"]))
    for i, part in enumerate(item.get("carousel") or [], 1):
        if (part.get("video") or {}).get("link"):
            out.append((f"slide{i:02d}.mp4", part["video"]["link"]))
        elif part.get("image"):
            out.append((f"slide{i:02d}.jpg", part["image"]))
    return out


def download_item(item: dict, folder: Path, refresh=None) -> list[str]:
    """Downloads every file of a post. On an expired or unreachable CDN link (403/404/410, or a
    connection reset from a CDN host that is far away) calls refresh() once for fresh links."""
    saved = []
    for attempt in (0, 1):
        try:
            for name, url in media_urls(item):
                dest = folder / name
                if not dest.exists():
                    fetch(url, dest)
                saved.append(name)
            return saved
        except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
            expired = not isinstance(e, urllib.error.HTTPError) or e.code in (403, 404, 410)
            if attempt == 0 and refresh and expired:
                item = refresh()
                saved = []
                continue
            raise
    return saved


def run(cmd: list[str], timeout=600) -> str:
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed: {p.stderr[-800:]}")
    return p.stderr + p.stdout


def has_audio(video: Path) -> bool:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0",
         str(video)], capture_output=True, text=True,
    ).stdout
    return bool(out.strip())


def extract_audio(video: Path, wav: Path) -> None:
    if not wav.exists():
        tmp = wav.with_suffix(".tmp.wav")
        run(["ffmpeg", "-y", "-v", "error", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000", str(tmp)])
        tmp.rename(wav)


def duration(video: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video)],
        capture_output=True, text=True,
    ).stdout.strip()
    try:
        return float(out)
    except ValueError:
        return 0.0


def scene_times(video: Path, threshold=0.3) -> list[float]:
    """Seconds where the picture changes a lot (ffmpeg scene score)."""
    out = run(["ffmpeg", "-v", "info", "-i", str(video), "-vf", f"select='gt(scene,{threshold})',showinfo",
               "-an", "-f", "null", "-"])
    return [float(t) for t in re.findall(r"pts_time:([0-9.]+)", out)]


def pick_frames(times: list[float], length: float, max_frames=20, min_gap=1.5) -> list[float]:
    """First frame, then scene changes at least min_gap apart, thinned evenly to max_frames."""
    picked = [0.5]
    for t in sorted(times):
        if t - picked[-1] >= min_gap and t < max(length - 0.3, 0.6):
            picked.append(round(t, 2))
    if len(picked) > max_frames:
        step = (len(picked) - 1) / (max_frames - 1)
        picked = [picked[round(i * step)] for i in range(max_frames)]
    return picked


def grab_frames(video: Path, folder: Path, times: list[float], width=720) -> list[dict]:
    folder.mkdir(exist_ok=True)
    frames = []
    for t in times:
        name = f"t{mmss(t).replace(':', 'm')}s.jpg"
        dest = folder / name
        if not dest.exists():
            run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1",
                 "-vf", f"scale='min({width},iw)':-2", "-q:v", "3", str(dest)])
        frames.append({"t": t, "file": f"frames/{name}"})
    (folder / "index.json").write_text(json.dumps(frames, indent=1))
    return frames
