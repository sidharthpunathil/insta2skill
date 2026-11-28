"""Paths, .env loading and small shared helpers."""

import os
import re
import sys
import time
from pathlib import Path

USER_AGENT = "insta2skill/0.1"


def load_env(path: Path = Path(".env")) -> None:
    """Reads KEY=VALUE lines into os.environ without overriding what is already set."""
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def data_dir() -> Path:
    return Path(os.environ.get("INSTA2SKILL_DATA", "data")).resolve()


def creator_dir(username: str) -> Path:
    return data_dir() / username


def slug(text: str, max_len: int = 48) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:max_len].rstrip("-") or "untitled"


def clean_username(user: str) -> str:
    user = user.strip().rstrip("/")
    m = re.search(r"instagram\.com/([^/?#]+)", user)
    if m:
        user = m.group(1)
    return user.lstrip("@").lower()


def mmss(seconds: float) -> str:
    s = int(seconds or 0)
    return f"{s // 60:02d}:{s % 60:02d}"


def log(msg: str) -> None:
    sys.stderr.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
    sys.stderr.flush()
