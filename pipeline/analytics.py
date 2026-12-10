"""YouTube numbers for Postiz's Analytics page (OWNER 2026-12-10: "make a system where it fetches the analytics and show it
in the analytics tab").

Postiz's own Analytics is empty here (its channels are placeholders), so `postiz_nav.js` lays `gallery /analytics`
(pipeline/analytics.html) over that page. This module fetches, READ-ONLY, with the owner's YouTube sign-in
(pipeline/youtube.py):
- YouTube Data API: the channel's totals and every upload's views / likes / comments / length / privacy (works now);
- YouTube Analytics API: watch time, average view duration, % watched, subscribers gained per video and views per day
  (needs the API switched on in Google Cloud + the yt-analytics.readonly permission: until then the page says how).
Each YouTube video is linked to its short by the link Today saved when it was posted (approvals `posted.youtube.url`),
which also gives the short's other posts (Facebook, Reddit ...) as links. Nothing here posts or changes anything.
Saved in runs_app/analytics/youtube.json; refreshed in the background when older than REFRESH_S (a few quota units).
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from pipeline import ROOT, approvals, youtube

DATA = "https://www.googleapis.com/youtube/v3/"
REPORTS = "https://youtubeanalytics.googleapis.com/v2/reports"
ENABLE_URL = "https://console.cloud.google.com/apis/library/youtubeanalytics.googleapis.com"
REFRESH_S = 60 * 60  # a page open after an hour fetches again
MIN_GAP_S = 5 * 60  # "Refresh" at most every 5 minutes
DAYS = 28
# OWNER 2026-12-10 ("i just want the views thats okay for now"): only the Data API numbers (views, likes, comments).
# True = also ask the YouTube Analytics API (switch it on in Google Cloud + add yt-analytics.readonly to youtube.SCOPES).
DETAILED = False
_LOCK = threading.Lock()
_ID = re.compile(r"(?:shorts/|watch\?v=|youtu\.be/|/video/)([A-Za-z0-9_-]{11})")


def file(root: Path = ROOT) -> Path:
    return root / "runs_app" / "analytics" / "youtube.json"


def load(root: Path = ROOT) -> dict:
    f = file(root)
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def video_id(url: str) -> str:
    m = _ID.search(url or "")
    return m.group(1) if m else ""


def seconds(iso: str) -> int:
    """'PT1M5S' -> 65"""
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso or "")
    if not m:
        return 0
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + s


class _Api:
    def __init__(self, root: Path, opener):
        self.opener = opener
        self.token = youtube._access(root, opener)

    def get(self, url: str, params: dict) -> dict:
        req = urllib.request.Request(url + "?" + urllib.parse.urlencode(params), headers={"Authorization": "Bearer " + self.token})
        try:
            with self.opener(req, timeout=40) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            try:
                err = json.loads(e.read() or b"{}").get("error") or {}
            except ValueError:
                err = {}
            raise ApiError(e.code, err.get("message") or str(e), [x.get("reason", "") for x in err.get("errors") or []]) from e


class ApiError(Exception):
    def __init__(self, code: int, message: str, reasons: list[str]):
        super().__init__(message)
        self.code, self.reasons = code, reasons


def _why_no_analytics(e: ApiError) -> dict:
    """The owner's next step, in plain words."""
    text = str(e).lower()
    if "has not been used" in text or "disabled" in text or "accessnotconfigured" in " ".join(e.reasons).lower():
        return {"step": "enable", "text": "Switch on the YouTube Analytics API in Google Cloud (free), then press Refresh.", "link": ENABLE_URL}
    if e.code in (401, 403) and ("scope" in text or "insufficient" in text or "permission" in text):
        return {"step": "reconnect", "text": "Press Connect YouTube in Today once more and allow \"View YouTube Analytics reports\"."}
    return {"step": "error", "text": f"YouTube Analytics answered: {e}"}


def _shorts(cfg, root: Path, desktop: Path | None) -> dict[str, dict]:
    """YouTube video id -> the short it came from, with its other posts (from the posted marks)."""
    out = {}
    for v in approvals.items(cfg, root, desktop):
        posted = {p["id"]: p.get("posted") for p in v["platforms"] if p.get("posted")}
        yid = video_id((posted.get("youtube") or {}).get("url", ""))
        if yid:
            out[yid] = {"short_id": v["id"], "title": v["title"], "kind": v["kind_label"],
                        "elsewhere": [{"platform": p["id"], "label": p["label"], "url": (p.get("posted") or {}).get("url") or "",
                                       "at": (p.get("posted") or {}).get("at") or ""}
                                      for p in v["platforms"] if p.get("posted") and p["id"] != "youtube"]}  # fmt: skip
    return out


def fetch(cfg, *, root: Path = ROOT, desktop: Path | None = None, opener=urllib.request.urlopen, today: date | None = None) -> dict:
    """Everything the page shows, fetched now."""
    api = _Api(root, opener)
    ch = (api.get(DATA + "channels", {"part": "snippet,statistics,contentDetails", "mine": "true"}).get("items") or [None])[0]
    if not ch:
        raise youtube.YouTubeError("this Google account has no YouTube channel")
    uploads = ch["contentDetails"]["relatedPlaylists"]["uploads"]
    ids, page = [], ""
    while len(ids) < 500:
        got = api.get(DATA + "playlistItems", {"part": "contentDetails", "playlistId": uploads, "maxResults": 50, **({"pageToken": page} if page else {})})
        ids += [it["contentDetails"]["videoId"] for it in got.get("items") or []]
        page = got.get("nextPageToken") or ""
        if not page:
            break
    vids = []
    for i in range(0, len(ids), 50):
        vids += api.get(DATA + "videos", {"part": "snippet,statistics,contentDetails,status", "id": ",".join(ids[i:i + 50])}).get("items") or []
    linked = _shorts(cfg, root, desktop)
    videos = []
    for v in vids:
        st = v.get("statistics") or {}
        videos.append({
            "id": v["id"], "title": v["snippet"]["title"], "published": v["snippet"].get("publishedAt", ""),
            "privacy": (v.get("status") or {}).get("privacyStatus", ""), "seconds": seconds((v.get("contentDetails") or {}).get("duration", "")),
            "thumb": ((v["snippet"].get("thumbnails") or {}).get("medium") or {}).get("url", ""),
            "url": f"https://www.youtube.com/shorts/{v['id']}",
            "views": int(st.get("viewCount", 0)), "likes": int(st.get("likeCount", 0)), "comments": int(st.get("commentCount", 0)),
            "short": linked.get(v["id"]),
        })  # fmt: skip
    cs = ch.get("statistics") or {}
    out = {
        "fetched": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "channel": {"title": ch["snippet"]["title"], "subscribers": int(cs.get("subscriberCount", 0)),
                    "views": int(cs.get("viewCount", 0)), "videos": int(cs.get("videoCount", 0)),
                    "hidden_subscribers": bool(cs.get("hiddenSubscriberCount"))},
        "videos": sorted(videos, key=lambda x: x["published"], reverse=True),
        "analytics": None, "analytics_missing": None,
    }  # fmt: skip
    end = today or date.today()
    if not DETAILED:
        return out
    try:  # YouTube Analytics: per video (whole life) and per day (last DAYS days); its numbers lag ~2 days
        first = min((v["published"][:10] for v in videos), default=end.isoformat()) or end.isoformat()
        per = api.get(REPORTS, {"ids": "channel==MINE", "startDate": first, "endDate": end.isoformat(), "dimensions": "video",
                                "metrics": "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,subscribersGained",
                                "sort": "-views", "maxResults": 200})  # fmt: skip
        daily = api.get(REPORTS, {"ids": "channel==MINE", "startDate": (end - timedelta(days=DAYS - 1)).isoformat(),
                                  "endDate": end.isoformat(), "dimensions": "day",
                                  "metrics": "views,estimatedMinutesWatched,subscribersGained", "sort": "day"})  # fmt: skip
        by = {r[0]: r for r in per.get("rows") or []}
        for v in out["videos"]:
            r = by.get(v["id"])
            v["watch_minutes"] = round(r[2], 1) if r else 0
            v["avg_seconds"] = int(r[3]) if r else 0
            v["avg_percent"] = round(r[4], 1) if r else 0
            v["subs_gained"] = int(r[5]) if r else 0
        days = {r[0]: r for r in daily.get("rows") or []}
        out["analytics"] = {"days": [{"day": d, "views": int((days.get(d) or [0, 0])[1]),
                                      "watch_minutes": round((days.get(d) or [0, 0, 0])[2], 1),
                                      "subs": int((days.get(d) or [0, 0, 0, 0])[3])}
                                     for d in ((end - timedelta(days=DAYS - 1 - i)).isoformat() for i in range(DAYS))]}  # fmt: skip
    except ApiError as e:
        out["analytics_missing"] = _why_no_analytics(e)
    return out


def refresh(cfg, *, root: Path = ROOT, desktop: Path | None = None, opener=urllib.request.urlopen) -> dict:
    """Fetch and save; a failure is saved as `error` next to the last good numbers (the page keeps showing them)."""
    old = load(root)
    try:
        data = fetch(cfg, root=root, desktop=desktop, opener=opener)
    except (youtube.YouTubeError, ApiError, OSError, KeyError, ValueError) as e:
        data = {**old, "error": str(e), "tried": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    f = file(root)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(f)
    return data


_last_start = 0.0


def refresh_later(cfg_fn, *, root: Path = ROOT, desktop: Path | None = None, force: bool = False) -> bool:
    """Start a background refresh when the saved numbers are old (or the owner pressed Refresh); never two at once, and
    not more often than MIN_GAP_S. Returns whether one started."""
    global _last_start
    d = load(root)
    stamp = d.get("tried") or d.get("fetched") or ""
    try:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(stamp)).total_seconds() if stamp else 1e9
    except ValueError:
        age = 1e9
    if (not force and age < REFRESH_S) or age < MIN_GAP_S or time.monotonic() - _last_start < MIN_GAP_S:
        return False
    if not _LOCK.acquire(blocking=False):
        return False
    _last_start = time.monotonic()

    def run():
        try:
            refresh(cfg_fn(), root=root, desktop=desktop)
        finally:
            _LOCK.release()

    threading.Thread(target=run, name="yt-analytics", daemon=True).start()
    return True


def busy() -> bool:
    return _LOCK.locked()
