"""Client for omkarcloud/instagram-scraper, reached through Scrapebox or run directly.

Scrapebox: GET {SCRAPEBOX_URL}/api/scrapers/instagram-scraper/call/<path> with a Bearer key;
it handles proxy routing (SCRAPEBOX_PROXY=auto tries direct, then proxy pools).
Direct: GET {INSTAGRAM_SCRAPER_URL}/<path> on a self-hosted copy.
"""

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from . import db
from .config import USER_AGENT, log

SCRAPER_NAME = os.environ.get("SCRAPEBOX_SCRAPER", "instagram-scraper")


class ScraperError(RuntimeError):
    pass


class Scraper:
    def __init__(self, timeout=180, retries=5):
        self.timeout = timeout
        self.retries = retries
        direct = os.environ.get("INSTAGRAM_SCRAPER_URL")
        box = os.environ.get("SCRAPEBOX_URL")
        if direct:
            self.base = direct.rstrip("/")
            self.headers = {}
        elif box:
            key = os.environ.get("SCRAPEBOX_API_KEY", "")
            if not key:
                raise ScraperError("SCRAPEBOX_URL is set but SCRAPEBOX_API_KEY is empty")
            self.base = f"{box.rstrip('/')}/api/scrapers/{SCRAPER_NAME}/call"
            self.headers = {"Authorization": f"Bearer {key}"}
            proxy = os.environ.get("SCRAPEBOX_PROXY")
            if proxy:
                self.headers["X-Scrapebox-Proxy"] = proxy
        else:
            raise ScraperError(
                "No scraper configured. Set SCRAPEBOX_URL and SCRAPEBOX_API_KEY, or INSTAGRAM_SCRAPER_URL (see .env.example)"
            )
        self.headers["User-Agent"] = USER_AGENT

    def get(self, path: str, **params) -> dict:
        query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        url = f"{self.base}/{path.lstrip('/')}" + (f"?{query}" if query else "")
        last = None
        for attempt in range(self.retries):
            try:
                req = urllib.request.Request(url, headers=self.headers)
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return json.load(resp)
            except urllib.error.HTTPError as e:
                body = e.read()[:300].decode("utf-8", "replace")
                last = f"HTTP {e.code} on {path}: {body}"
                if e.code in (400, 401, 403, 404) and attempt >= 1:
                    break  # not transient
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ConnectionError) as e:
                last = f"{type(e).__name__} on {path}: {e}"
            wait = min(10 * 2**attempt, 120)
            log(f"  scraper: {last}; retry in {wait}s")
            time.sleep(wait)
        raise ScraperError(last or f"request to {path} failed")


def degraded(item: dict) -> bool:
    """The free proxy route sometimes yields a stripped answer: no date and no video link."""
    is_video = item.get("type") == "video" or item.get("product_type") in ("reel", "clips")
    return not item.get("published_at") or (is_video and not (item.get("video") or {}).get("link"))


def get_page(scraper: Scraper, path: str, feed: str, attempts=8, **params) -> dict:
    """One feed page, asked again while the answer is degraded (it usually comes back whole)."""
    for attempt in range(attempts):
        data = scraper.get(path, **params)
        items = data.get(feed) or []
        # The posts grid never carries dates or video links; the download step fetches each post's details.
        bad = sum(degraded(i) for i in items) if feed == "reels" else 0
        no_cursor = data.get("has_more") and not data.get("next_cursor")
        if not bad and not no_cursor:
            return data
        wait = min(5 * 2**attempt, 90)
        log(f"  {feed}: degraded answer ({bad}/{len(items)} items without date or video"
            f"{', no cursor' if no_cursor else ''}); asking again in {wait}s")
        time.sleep(wait)
    raise ScraperError(f"{feed}: answers stayed degraded after {attempts} tries")


def discover(con, scraper: Scraper, username: str, sync=False, include_posts=False, stop=lambda: False):
    """Pages through reels (and posts) and stores every item.

    Full mode keeps each feed's cursor in the db after every page, so a stopped run
    resumes at the same page. Sync mode starts from the newest item and stops at the
    first page with nothing new.
    """
    profile = scraper.get("users/profile", user=username)
    db.upsert_creator(con, username, profile)
    log(f"{profile.get('full_name') or username}: {profile.get('follower_count')} followers")
    captured = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    feeds = [("reels", "users/reels")] + ([("posts", "users/posts")] if include_posts else [])
    new_total = 0
    for feed, path in feeds:
        row = db.get_creator(con, username)
        if not sync and row[f"{feed}_done"]:
            continue
        cursor = None if sync else row[f"{feed}_cursor"]
        page = 0
        while not stop():
            data = get_page(scraper, path, feed, user=username, cursor=cursor)
            items = data.get(feed) or []
            new = 0
            for item in items:
                if not item.get("code"):
                    continue
                if db.upsert_video(con, username, item, captured):
                    new += 1
                    db.enqueue(con, username, "download", item["code"])
            new_total += new
            page += 1
            last_date = (items[-1].get("published_at") or "")[:10] if items else "-"
            log(f"  {feed} page {page}: {len(items)} items, {new} new (back to {last_date})")
            cursor = data.get("next_cursor")
            more = bool(data.get("has_more") and cursor)
            if not sync:
                con.execute(f"UPDATE creators SET {feed}_cursor=?, {feed}_done=? WHERE username=?",
                            (cursor, 0 if more else 1, username))
            # New items always come first, so in a sync a page with nothing new means we are caught up.
            if not more or (sync and new == 0):
                break
    if not stop():
        con.execute("UPDATE creators SET last_sync_at=? WHERE username=?", (captured, username))
    return new_total


def refresh_stats(con, scraper: Scraper, username: str, stop=lambda: False) -> int:
    """Pages the whole reels feed again only to record today's plays, likes and comments for
    every reel (one stats row per reel per run). The cursor is kept in settings, so a stopped
    run resumes; new reels found on the way are queued as usual."""
    key = f"stats_cursor:{username}"
    row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    cursor = row[0] if row else None
    captured = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    seen = page = 0
    while not stop():
        data = get_page(scraper, "users/reels", "reels", user=username, cursor=cursor)
        items = [i for i in data.get("reels") or [] if i.get("code")]
        for item in items:
            if db.upsert_video(con, username, item, captured):
                db.enqueue(con, username, "download", item["code"])
        seen += len(items)
        page += 1
        log(f"  stats page {page}: {len(items)} reels (back to {(items[-1].get('published_at') or '')[:10] if items else '-'})")
        cursor = data.get("next_cursor")
        if not (data.get("has_more") and cursor):
            con.execute("DELETE FROM settings WHERE key=?", (key,))
            break
        con.execute("INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)", (key, cursor))
    return seen


def refresh_media(scraper: Scraper, code: str, attempts=6) -> dict:
    """Fresh CDN links for one post (stored links expire after a few days)."""
    for attempt in range(attempts):
        item = scraper.get("posts/details", post=code)
        if not degraded(item):
            return item
        time.sleep(min(5 * 2**attempt, 60))
    raise ScraperError(f"posts/details for {code} stayed degraded")
