"""Local speech to text: Qwen3-ASR on MLX with word timestamps from the forced aligner.

Install with `uv sync --extra asr` (Apple Silicon). The models load once per process.
"""

import os
import threading
from pathlib import Path

ASR_MODEL = os.environ.get("INSTA2SKILL_ASR_MODEL", "Qwen/Qwen3-ASR-1.7B")
ALIGNER_MODEL = os.environ.get("INSTA2SKILL_ALIGNER_MODEL", "Qwen/Qwen3-ForcedAligner-0.6B")
WINDOW = 100.0  # seconds per ASR call; reels are short, long videos are cut into windows

_lock = threading.Lock()
_models = None


def available() -> str | None:
    """None when ready, else the reason it is not."""
    try:
        import mlx_qwen3_asr  # noqa: F401
        import soundfile  # noqa: F401
    except ImportError as e:
        return f"{e.name} is not installed: run `uv sync --extra asr`"
    return None


def _load():
    global _models
    if _models is None:
        os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
        import mlx_qwen3_asr as qasr

        model, _ = qasr.load_model(ASR_MODEL)
        _models = (qasr, model, qasr.ForcedAligner(ALIGNER_MODEL))
    return _models


def transcribe(wav: Path, context: str = "", language: str | None = "English") -> dict:
    """Returns {"text", "words": [[word, start, end]], "segments": [{start, end, text}]}."""
    import numpy as np
    import soundfile as sf

    audio, rate = sf.read(str(wav), dtype="float32", always_2d=False)
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    total = len(audio) / rate
    texts, words = [], []
    with _lock:  # one GPU, one transcription at a time
        qasr, model, aligner = _load()
        start = 0.0
        # shortcut: fixed windows can split a word at the boundary; cut at silences if long videos matter.
        while start < total:
            end = min(start + WINDOW, total)
            clip = np.ascontiguousarray(audio[int(start * rate):int(end * rate)])
            if len(clip) >= rate // 5 and float(np.abs(clip).max(initial=0.0)) >= 1e-4:
                r = qasr.transcribe((clip, rate), model=model, forced_aligner=aligner, return_timestamps=True,
                                    language=language, context=context[:1500])
                texts.append((r.text or "").strip())
                for s in r.segments or []:
                    words.append([str(s.get("text", "")), start + float(s.get("start", 0)),
                                  start + float(s.get("end", 0))])
            start = end
    return {"text": " ".join(t for t in texts if t), "words": words, "segments": segments(words)}


def segments(words: list, max_words=14, gap=0.6) -> list[dict]:
    """Groups words into short timed lines: a new line after a pause or max_words."""
    out, cur = [], []
    for w in words:
        if cur and (len(cur) >= max_words or w[1] - cur[-1][2] > gap):
            out.append(cur)
            cur = []
        cur.append(w)
    if cur:
        out.append(cur)
    return [{"start": round(c[0][1], 2), "end": round(c[-1][2], 2), "text": " ".join(x[0] for x in c)} for c in out]
