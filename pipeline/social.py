"""The content calendar (OWNER 2026-12-02): finished shorts go into the owner's self-hosted Postiz (C:\\postiz) as
DRAFTS on one calendar lane per platform (Instagram, Facebook, LinkedIn, X, Reddit). Nothing is ever published.

- `finished_shorts()` lists every short with an mp4 in runs_app/<id>/out/ (podcast or LinkedIn project).
- `write_texts()` writes the post text for every platform in ONE Claude call (prompts/social_posts.md), checked by
  `text_problems()` with one repair call, cached in <run>/social/<sid>.texts.json. A LinkedIn project keeps the
  LinkedIn post stage 05 already wrote.
- `next_slot()` picks the next best US time per platform (config `social.slots`, US Eastern) that is free in Postiz.
- `send()` uploads the mp4 to Postiz once and creates one draft per platform (type "draft": never scheduled), recorded
  in <run>/social/<sid>.json so the same short is not added twice.

Postiz is only called over its public API (AGPL: no Postiz code is copied here). US Eastern time is computed with the
fixed US daylight-saving rule (2nd Sunday of March to 1st Sunday of November) because Windows Python has no tzdata.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import urllib.error
import urllib.request
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from pydantic import Field

from pipeline import ROOT, humanize, llm
from pipeline import reddit as reddit_rules
from pipeline.schemas.common import Strict

APP_RUNS = "runs_app"
PROMPT = "social_posts.md"
TEXTS_VERSION = 2  # 2: + YouTube title and description

PLATFORMS: dict[str, dict] = {
    "instagram": {"label": "Instagram", "providers": ("instagram", "instagram-standalone"), "limit": 2200},
    "facebook": {"label": "Facebook", "providers": ("facebook",), "limit": 5000},
    "linkedin": {"label": "LinkedIn", "providers": ("linkedin", "linkedin-page"), "limit": 3000},
    "x": {"label": "X", "providers": ("x",), "limit": 280},
    "reddit": {"label": "Reddit", "providers": ("reddit",), "limit": 300},  # the title; the video is the post
    # OWNER 2026-12-04: educational shorts go on YouTube too. The post text is the video's description; the title
    # (up to 100 characters) goes in the settings.
    "youtube": {"label": "YouTube", "providers": ("youtube",), "limit": 5000},
}
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
# what Postiz v2.26.0 takes into its media library (no PDFs: a LinkedIn carousel is made from pictures)
MEDIA_TYPES = {".mp4": "video/mp4", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif"}
MAX_IMAGE = 10 * 1024 * 1024
MAX_VIDEO = 1024 * 1024 * 1024
_SUB = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_]{1,20}$")


class CalendarError(Exception):
    """Something the owner can act on (Postiz not running, no API key, a missing channel ...)."""


# ---------------------------------------------------------------- US Eastern time


def _nth_sunday(year: int, month: int, n: int) -> date:
    d = date(year, month, 1)
    d += timedelta(days=(6 - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _dst_on(wall: datetime) -> bool:
    """Daylight time for an Eastern wall-clock time (naive)."""
    start = datetime.combine(_nth_sunday(wall.year, 3, 2), datetime.min.time()).replace(hour=2)
    end = datetime.combine(_nth_sunday(wall.year, 11, 1), datetime.min.time()).replace(hour=2)
    return start <= wall < end


def et_to_utc(wall: datetime) -> datetime:
    """Eastern wall-clock (naive) -> aware UTC."""
    return (wall + timedelta(hours=4 if _dst_on(wall) else 5)).replace(tzinfo=timezone.utc)


def utc_to_et(t: datetime) -> datetime:
    """Aware time -> Eastern wall-clock (naive)."""
    u = t.astimezone(timezone.utc).replace(tzinfo=None)
    edt = u - timedelta(hours=4)
    return edt if _dst_on(edt) else u - timedelta(hours=5)


def labels(t: datetime) -> dict:
    """What the app shows: the US Eastern time and the owner's own (this PC's) time."""
    et, mine = utc_to_et(t), t.astimezone()
    zone = "EDT" if _dst_on(et) else "EST"
    return {
        "utc": t.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "et": et.strftime("%a %d %b, %I:%M %p").replace(" 0", " ") + f" {zone}",
        "et_input": et.strftime("%Y-%m-%dT%H:%M"),
        "mine": mine.strftime("%a %d %b, %I:%M %p").replace(" 0", " ") + " your time",
    }


# ---------------------------------------------------------------- best-time slots


def parse_slot(spec: str) -> tuple[set[int], int, int]:
    """'Mon-Fri 09:00' / 'Wed,Fri 15:30' -> ({weekday numbers}, hour, minute)."""
    try:
        days_s, hm = spec.strip().rsplit(" ", 1)
        hour, minute = (int(x) for x in hm.split(":"))
        days: set[int] = set()
        for part in days_s.lower().replace(" ", "").split(","):
            if "-" in part:
                a, b = (DAYS.index(x[:3]) for x in part.split("-"))
                days |= set(range(a, b + 1)) if a <= b else set(range(a, 7)) | set(range(0, b + 1))
            else:
                days.add(DAYS.index(part[:3]))
        if not (0 <= hour < 24 and 0 <= minute < 60) or not days:
            raise ValueError
        return days, hour, minute
    except (ValueError, IndexError) as e:
        raise ValueError(f"bad social slot {spec!r}: use e.g. 'Mon-Fri 09:00' or 'Wed,Fri 15:30'") from e


def next_slot(cfg, platform: str, taken: list[datetime], now: datetime | None = None) -> datetime:
    """The first best-time slot (US Eastern) at least `lead_hours` ahead on a US day with fewer than `per_day` posts
    for this platform. `taken` = the platform's posts already in the calendar (aware datetimes)."""
    sc = cfg.social
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    slots = [parse_slot(s) for s in sc.slots.get(platform, [])]
    if not slots:
        raise CalendarError(f"no posting times set for {platform} (config social.slots)")
    per_day: dict[date, int] = {}
    for t in taken:
        d = utc_to_et(t).date()
        per_day[d] = per_day.get(d, 0) + 1
    earliest = now + timedelta(hours=sc.lead_hours)
    day0 = utc_to_et(now).date()
    for i in range(sc.horizon_days + 1):
        d = day0 + timedelta(days=i)
        if per_day.get(d, 0) >= sc.per_day:
            continue
        times = sorted({(h, m) for days, h, m in slots if d.weekday() in days})
        for h, m in times:
            t = et_to_utc(datetime(d.year, d.month, d.day, h, m))
            if t >= earliest:
                return t
    raise CalendarError(f"no free {PLATFORMS[platform]['label']} slot in the next {sc.horizon_days} days")


# ---------------------------------------------------------------- finished shorts


def kind_of(run_dir: Path) -> str:
    """podcast | project (a LinkedIn build walkthrough) | lesson (an educational short, the "Explain a topic" tab) |
    self (OWNER 2026-12-11: the owner's own recording, the "Self-explanatory videos" tab)."""
    if (run_dir / "selfvid.json").exists():
        return "self"
    if not (run_dir / "project.json").exists():
        return "podcast"
    try:
        return "lesson" if json.loads((run_dir / "project.json").read_text(encoding="utf-8")).get("kind") == "lesson" else "project"
    except (OSError, ValueError):
        return "project"


def finished_shorts(root: Path = ROOT) -> list[dict]:
    """Every short with a rendered mp4 in runs_app/<id>/out/ (newest first)."""
    out = []
    for man in (root / APP_RUNS).glob("*/out/manifest.json"):
        d = man.parent.parent
        try:
            m = json.loads(man.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        kind = kind_of(d)
        if kind in ("project", "lesson"):
            try:
                episode = json.loads((d / "project.json").read_text(encoding="utf-8")).get("name") or m.get("title", "")
            except (OSError, ValueError):
                episode = m.get("title", "")
        else:
            episode = m.get("title", "")
        for s in m.get("shorts") or []:
            mp4 = man.parent / s["file"]
            if not mp4.is_file():
                continue
            sent = sent_record(d, s["short_id"])
            out.append({
                "video": d.name, "short": s["short_id"], "title": s["title"], "episode": episode, "kind": kind,
                "duration": s.get("duration_s"), "made": mp4.stat().st_mtime, "sent": sorted(sent),
            })  # fmt: skip
    return sorted(out, key=lambda x: -x["made"])


def _short(run_dir: Path, sid: str) -> dict:
    m = json.loads((run_dir / "out" / "manifest.json").read_text(encoding="utf-8"))
    for s in m["shorts"]:
        if s["short_id"] == sid:
            return {**s, "episode": m.get("title", "")}
    raise CalendarError(f"{run_dir.name} has no finished short {sid}")


def run_dir_for(video: str, root: Path = ROOT) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,20}", video or ""):
        raise CalendarError("bad video id")
    d = root / APP_RUNS / video
    if not (d / "out" / "manifest.json").exists():
        raise CalendarError(f"{video} has no finished shorts")
    return d


def mp4_for(run_dir: Path, sid: str) -> Path:
    p = run_dir / "out" / _short(run_dir, sid)["file"]
    if not p.is_file():
        raise CalendarError(f"{p} is missing")
    return p


# ---------------------------------------------------------------- the post texts


class SocialTexts(Strict):
    instagram: str = Field(description="Instagram Reels caption: hook line, 2-4 short lines, a question, then 3-5 hashtags")
    facebook: str = Field(description="Facebook Reels post: 2-4 short sentences and a question, at most 2 hashtags")
    linkedin: str = Field(description="LinkedIn post: hook line, 3-6 short paragraphs, a takeaway, 3 hashtags")
    x: str = Field(description="X post, at most 180 characters INCLUDING hashtags, at most 2 hashtags, no links")
    reddit_title: str = Field(description="Reddit post title: plain, specific, no hashtags, no emoji, at most 200 characters")
    subreddits: list[str] = Field(description="2-4 subreddit names (no r/) where this video is on-topic")
    youtube_title: str = Field(description="YouTube Shorts title: specific, plain, at most 90 characters, no hashtags")
    youtube: str = Field(description="YouTube description: 2-4 short lines on what the viewer learns, then 3 hashtags")


# OWNER 2026-12-14 ("for x i want captions little shorter because they only allow less characters"): an X post is
# written at most X_MAX characters (hashtags included), and any longer X text (an older one, or the fallback from
# another platform) is shortened by short_x before it is shown, copied or posted
X_MAX = 180


def short_x(text: str, limit: int = X_MAX) -> str:
    """An X post of at most `limit` characters: whole sentences that fit, then up to 2 of its hashtags; a first
    sentence that is too long alone is cut at a word with an ellipsis."""
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    tags = re.findall(r"#\w+", text)[:2]
    body = re.sub(r"\s*#\w+", "", text).strip()
    tail = (" " + " ".join(tags)) if tags else ""
    if limit - len(tail) < 60:  # no room for both: the words matter more than the tags
        tail = ""
    room = limit - len(tail)
    out = ""
    for sent in re.split(r"(?<=[.!?])\s+", body):
        cand = (out + " " + sent).strip()
        if len(cand) > room:
            break
        out = cand
    if not out:
        out = body[: room - 1].rsplit(" ", 1)[0].rstrip(",;:-") + "…"
    return out + tail


def text_problems(t: SocialTexts) -> list[str]:
    probs = []
    for name in ("instagram", "facebook", "linkedin", "x", "youtube"):
        txt = getattr(t, name)
        if not txt.strip():
            probs.append(f"{name}: empty")
        if len(txt) > PLATFORMS[name]["limit"]:
            probs.append(f"{name}: {len(txt)} characters, the limit is {PLATFORMS[name]['limit']}")
        if re.search(r"https?://|www\.", txt):
            probs.append(f"{name}: has a link (no links: X charges extra for them and they hurt reach)")
        probs += [f"{name}: {p}" for p in humanize.tells(txt)]  # OWNER 2026-12-30: blader/humanizer
    if len(t.x) > X_MAX:
        probs.append(f"x: {len(t.x)} characters, keep it at most {X_MAX}")
    if len(re.findall(r"#\w+", t.instagram)) > 5:
        probs.append("instagram: more than 5 hashtags")
    if len(re.findall(r"#\w+", t.x)) > 2:
        probs.append("x: more than 2 hashtags")
    if not 10 <= len(t.reddit_title) <= 200:
        probs.append(f"reddit_title: {len(t.reddit_title)} characters, keep it 10-200")
    if "#" in t.reddit_title:
        probs.append("reddit_title: no hashtags on Reddit")
    probs += reddit_rules.text_problems(t.reddit_title, "reddit_title")  # OWNER 2026-12-07: the Reddit rules, strictly
    if not 5 <= len(t.youtube_title) <= 100:
        probs.append(f"youtube_title: {len(t.youtube_title)} characters, keep it 5-100 (90 is best)")
    if "#" in t.youtube_title:
        probs.append("youtube_title: no hashtags in the title (put them at the end of the description)")
    bad = [s for s in t.subreddits if not _SUB.match(s.removeprefix("r/"))]
    if bad or not 1 <= len(t.subreddits) <= 4:
        probs.append(f"subreddits: give 2-4 plain names like 'cybersecurity' (got {t.subreddits})")
    return probs


def _texts_input(short: dict, kind: str) -> dict:
    return {
        "kind": kind, "title": short["title"], "episode": short["episode"], "caption": short["caption"],
        "hashtags": short["hashtags"], "narration": short["script_text"], "duration_s": short["duration_s"],
    }  # fmt: skip


def _texts_key(inp: dict) -> str:
    prompt = (Path(llm.__file__).parent / "prompts" / PROMPT).read_text(encoding="utf-8")
    return hashlib.sha1(json.dumps([TEXTS_VERSION, inp, prompt, reddit_rules.rules_text()], sort_keys=True).encode()).hexdigest()[:12]


def _inp_key(inp: dict) -> str:
    """The short itself (not the prompt): texts someone edited by hand stay while this is the same."""
    return hashlib.sha1(json.dumps(inp, sort_keys=True).encode()).hexdigest()[:12]


def project_post(run_dir: Path, short: dict) -> str:
    """The LinkedIn post stage 05/09 already wrote for a project short."""
    f = run_dir / "out" / f"{short['short_id']}.linkedin.txt"
    if f.exists():
        return f.read_text(encoding="utf-8").strip()
    tags = " ".join(short.get("hashtags") or [])
    return (short["caption"].strip() + ("\n\n" + tags if tags else "")).strip()


def write_texts(cfg, video: str, sid: str, *, root: Path = ROOT, log=None, complete: Callable = llm.complete,
                saved_ok: bool = False) -> dict:
    """The post text for every platform (cached). Returns {platform: text, reddit_title, subreddits, problems}.
    saved_ok: a page that only SHOWS captions (Today, Videos) takes the saved texts of the same short even after a prompt
    change, instead of asking Claude for every video while the page waits (2026-12-14: Today hung after the X change)."""
    d = run_dir_for(video, root)
    short, kind = _short(d, sid), kind_of(d)
    inp = _texts_input(short, kind)
    key = _texts_key(inp)
    f = d / "social" / f"{sid}.texts.json"
    if f.exists():
        got = json.loads(f.read_text(encoding="utf-8"))
        same_short = got.get("inp_key") == _inp_key(inp)
        older = saved_ok and "inp_key" not in got  # saved before inp_key existed: still fine to SHOW
        if got.get("key") == key or older or (same_short and (got.get("edited") or saved_ok)):
            return got["texts"]  # a hand edit survives a prompt change, not a change of the short
    engine = llm.engine_for(cfg, "script")
    text_in = json.dumps(inp, ensure_ascii=False, indent=1)
    if log:
        log.info("calendar: writing the post texts for %s %s (%s)", video, sid, engine)
    rules = {"reddit_rules": reddit_rules.rules_text()}
    t = complete(PROMPT, text_in, SocialTexts, engine=engine, config=cfg, variables=rules)
    probs = text_problems(t)
    if probs:  # one repair call
        fix = text_in + "\n\nYour last answer had these problems, fix them and answer again in full:\n- " + "\n- ".join(probs)
        fix += "\n\nYour last answer:\n" + t.model_dump_json(indent=1)
        t2 = complete(PROMPT, fix, SocialTexts, engine=engine, config=cfg, variables=rules)
        if len(text_problems(t2)) <= len(probs):
            t, probs = t2, text_problems(t2)
    texts = t.model_dump()
    texts["subreddits"] = [s.removeprefix("r/") for s in texts["subreddits"]]
    if kind == "project":
        texts["linkedin"] = project_post(d, short)
    texts["problems"] = text_problems(SocialTexts(**{k: texts[k] for k in SocialTexts.model_fields}))
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps({"key": key, "inp_key": _inp_key(inp), "texts": texts}, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(f)
    return texts


def save_texts(video: str, sid: str, texts: dict, root: Path = ROOT) -> None:
    """The owner's edits replace the cached texts (same key, so they stay until the short itself changes)."""
    d = run_dir_for(video, root)
    f = d / "social" / f"{sid}.texts.json"
    if not f.exists():
        raise CalendarError("write the texts first")
    got = json.loads(f.read_text(encoding="utf-8"))
    for k in ("instagram", "facebook", "linkedin", "x", "reddit_title", "youtube", "youtube_title"):
        if isinstance(texts.get(k), str):
            got["texts"][k] = texts[k]
    if isinstance(texts.get("subreddits"), list):
        got["texts"]["subreddits"] = [str(s).strip().removeprefix("r/") for s in texts["subreddits"] if str(s).strip()]
    got["texts"]["problems"] = text_problems(SocialTexts(**{k: got["texts"][k] for k in SocialTexts.model_fields}))
    got["edited"] = True
    f.write_text(json.dumps(got, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------- Postiz


def web_url(cfg) -> str:
    """Where a browser opens Postiz (the tailnet address since 2026-12-04); the API itself is called at postiz_url."""
    return (getattr(cfg.social, "postiz_web_url", "") or cfg.social.postiz_url).rstrip("/")


def api_key() -> str:
    from pipeline.config import load_dotenv

    load_dotenv()
    return os.environ.get("POSTIZ_API_KEY", "").strip()


class Postiz:
    """The few public-API calls we need (https://docs.postiz.com/public-api)."""

    def __init__(self, base_url: str, key: str, opener: Callable = urllib.request.urlopen, timeout: float = 20) -> None:
        self.base = base_url.rstrip("/") + "/api/public/v1"
        self.key, self.open, self.timeout = key, opener, timeout

    def _call(self, method: str, path: str, *, body: dict | None = None, data: bytes | None = None,
              ctype: str = "application/json", timeout: float | None = None):  # fmt: skip
        if not self.key:
            raise CalendarError("no Postiz API key: add POSTIZ_API_KEY to .env (Postiz > Settings > Developers > Public API)")
        payload = json.dumps(body).encode() if body is not None else data
        req = urllib.request.Request(self.base + path, data=payload, method=method,
                                     headers={"Authorization": self.key, **({"Content-Type": ctype} if payload is not None else {})})  # fmt: skip
        try:
            with self.open(req, timeout=timeout or self.timeout) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", "replace")[:300]
            if e.code == 401:
                raise CalendarError("Postiz refused the API key (POSTIZ_API_KEY in .env)") from e
            raise CalendarError(f"Postiz said {e.code} on {method} {path}: {msg}") from e
        except (urllib.error.URLError, OSError) as e:
            raise CalendarError(f"Postiz is not running at {self.base.split('/api/')[0]} (start Docker Desktop): {e}") from e
        return json.loads(raw or b"null")

    def integrations(self) -> list[dict]:
        return self._call("GET", "/integrations") or []

    def detail(self, post_id: str) -> dict:
        """One post as Postiz's own page sees it (media + full settings: the public API leaves those out). This is
        Postiz's internal API; the no-login setup (C:/postiz/nginx.autologin.conf) signs every local request in."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", post_id or ""):
            raise CalendarError("bad post id")
        url = self.base.split("/api/public")[0] + f"/api/posts/{post_id}"
        try:
            with self.open(urllib.request.Request(url), timeout=self.timeout) as r:
                return json.loads(r.read() or b"null") or {}
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise CalendarError(f"Postiz did not give post {post_id}: {e}") from e

    def posts(self, start: datetime, end: datetime) -> list[dict]:
        q = f"?startDate={_iso(start)}&endDate={_iso(end)}"
        got = self._call("GET", "/posts" + q.replace(":", "%3A"))
        return (got or {}).get("posts", []) if isinstance(got, dict) else (got or [])

    def upload(self, path: Path) -> dict:
        return self.upload_bytes(path.name, path.read_bytes())

    def upload_bytes(self, name: str, data: bytes) -> dict:
        ctype = MEDIA_TYPES.get(Path(name).suffix.lower(), "application/octet-stream")
        safe = re.sub(r'[^A-Za-z0-9._ -]', "_", Path(name).name) or "file"
        boundary = "----shorts" + uuid.uuid4().hex
        head = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{safe}"\r\n'
                f"Content-Type: {ctype}\r\n\r\n").encode()  # fmt: skip
        body = head + data + f"\r\n--{boundary}--\r\n".encode()
        got = self._call("POST", "/upload", data=body, ctype=f"multipart/form-data; boundary={boundary}", timeout=300)
        if not isinstance(got, dict) or not got.get("path"):
            raise CalendarError(f"Postiz upload gave no file path: {str(got)[:200]}")
        return got

    def create(self, body: dict) -> list:
        return self._call("POST", "/posts", body=body) or []


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def client(cfg, opener: Callable = urllib.request.urlopen) -> Postiz:
    # Postiz listens on 127.0.0.1 only; "localhost" tries IPv6 (::1) first on Windows and costs ~2 s per call
    return Postiz(re.sub(r"//localhost(?=[:/]|$)", "//127.0.0.1", cfg.social.postiz_url), api_key(), opener)


def channels(pz: Postiz) -> dict[str, dict]:
    """platform -> its Postiz channel (the first enabled one)."""
    out: dict[str, dict] = {}
    for i in pz.integrations():
        for plat, p in PLATFORMS.items():
            if i.get("identifier") in p["providers"] and not i.get("disabled") and plat not in out:
                out[plat] = i
    return out


def _parse_t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def taken(pz: Postiz, chans: dict[str, dict], now: datetime | None = None, days: int = 60) -> dict[str, list[dict]]:
    """platform -> its posts in the calendar from now on: [{id, when, text}]."""
    now = now or datetime.now(timezone.utc)
    by_id = {c["id"]: plat for plat, c in chans.items()}
    out: dict[str, list[dict]] = {p: [] for p in PLATFORMS}
    for p in pz.posts(now - timedelta(days=1), now + timedelta(days=days)):
        integ = p.get("integration") or {}
        plat = by_id.get(integ.get("id") or p.get("integrationId"))
        if not plat or p.get("deletedAt"):
            continue
        out[plat].append({"id": p.get("id"), "when": _parse_t(p["publishDate"]), "state": p.get("state"),
                          "text": re.sub(r"<[^>]+>", " ", p.get("content") or "").strip()[:140]})  # fmt: skip
    for v in out.values():
        v.sort(key=lambda x: x["when"])
    return out


def to_html(text: str) -> str:
    """Postiz stores post bodies as HTML: one <p> per line."""
    return "".join(f"<p>{html.escape(line)}</p>" for line in text.strip().split("\n"))


def settings_for(platform: str, identifier: str, texts: dict, *, has_media: bool = True, doc_title: str = "") -> dict:
    """Postiz settings per platform. `doc_title` set = a LinkedIn document carousel (Postiz turns the pictures into
    one PDF with that title)."""
    if platform == "instagram":
        return {"__type": identifier, "post_type": "post"}
    if platform == "x":
        return {"__type": "x", "who_can_reply_post": "everyone"}
    if platform == "reddit":
        kind = "media" if has_media else "self"  # v2.26.0: self|link|media (the docs' "video" is refused)
        return {"__type": "reddit", "subreddit": [
            {"value": {"subreddit": s, "title": texts["reddit_title"], "type": kind, "is_flair_required": False}}
            for s in texts["subreddits"]]}  # fmt: skip
    if platform == "linkedin" and doc_title:
        return {"__type": identifier, "post_as_images_carousel": True, "carousel_name": doc_title}
    if platform == "youtube":  # v2.26.0: title 1-100 (required), type public|private|unlisted, tags optional
        tags = list(dict.fromkeys(re.findall(r"#(\w+)", texts.get("youtube") or "")))[:8]
        return {"__type": "youtube", "title": str(texts.get("youtube_title") or "").strip()[:100], "type": "public",
                "selfDeclaredMadeForKids": "no", "tags": [{"value": t, "label": t} for t in tags]}  # fmt: skip
    return {"__type": identifier}


SENT_FILE = "{sid}.json"


def sent_record(run_dir: Path, sid: str) -> dict:
    f = run_dir / "social" / SENT_FILE.format(sid=sid)
    if f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8")).get("sent", {})
        except ValueError:
            return {}
    return {}


def plan(cfg, video: str, sid: str, *, pz: Postiz | None = None, root: Path = ROOT, now: datetime | None = None,
         complete: Callable = llm.complete, log=None) -> dict:  # fmt: skip
    """What the Calendar tab shows for one short: per platform the text, the suggested US time and whether it's in."""
    d = run_dir_for(video, root)
    short, kind = _short(d, sid), kind_of(d)
    texts = write_texts(cfg, video, sid, root=root, complete=complete, log=log)
    sent = sent_record(d, sid)
    pz = pz or client(cfg)
    status, chans, busy = "ok", {}, {p: [] for p in PLATFORMS}
    try:
        chans = channels(pz)
        busy = taken(pz, chans, now)
    except CalendarError as e:
        status = str(e)
    rows = []
    for plat, p in PLATFORMS.items():
        when = next_slot(cfg, plat, [x["when"] for x in busy[plat]], now)
        rows.append({
            "id": plat, "label": p["label"], "limit": p["limit"], "default": plat in cfg.social.defaults[kind],
            "channel": bool(chans.get(plat)), "sent": sent.get(plat), "when": labels(when),
            "text": texts["reddit_title"] if plat == "reddit" else texts.get(plat, ""),
            **({"title": texts.get("youtube_title", "")} if plat == "youtube" else {}),
        })  # fmt: skip
    return {"video": video, "short": sid, "title": short["title"], "kind": kind, "status": status, "rows": rows,
            "subreddits": texts["subreddits"], "problems": texts.get("problems", [])}  # fmt: skip


def send(cfg, video: str, sid: str, items: list[dict], *, pz: Postiz | None = None, root: Path = ROOT) -> dict:
    """items: [{platform, text, et: 'YYYY-MM-DDTHH:MM' (US Eastern)}] (+ subreddits for reddit). Uploads the mp4 once,
    then one DRAFT per platform at its time. Platforms already in the calendar for this short are skipped."""
    d = run_dir_for(video, root)
    pz = pz or client(cfg)
    chans = channels(pz)
    rec = sent_record(d, sid)
    todo = [it for it in items if it.get("platform") in PLATFORMS and it["platform"] not in rec]
    if not todo:
        raise CalendarError("nothing new to add: those platforms already have this short")
    missing = [PLATFORMS[it["platform"]]["label"] for it in todo if it["platform"] not in chans]
    if missing:
        raise CalendarError(f"no Postiz channel for {', '.join(missing)} yet (calendar setup not finished)")
    texts_f = d / "social" / f"{sid}.texts.json"
    texts = json.loads(texts_f.read_text(encoding="utf-8"))["texts"] if texts_f.exists() else {}
    from pipeline import vertical

    # OWNER 2026-12-16: Instagram gets 9:16; OWNER 2026-12-27 ("... for mobile phones so that it fits"): every platform
    # gets the phone-fit 9:16 copy (pipeline/vertical.py), else the video itself
    mp4 = vertical.for_instagram(mp4_for(d, sid), d, sid)
    media = pz.upload(mp4)
    image = [{"id": media["id"], "path": media["path"]}]
    ig_image = image
    group = uuid.uuid4().hex[:12]
    for it in todo:
        plat, text = it["platform"], str(it.get("text") or "").strip()
        if not text:
            raise CalendarError(f"{PLATFORMS[plat]['label']}: the text is empty")
        if len(text) > PLATFORMS[plat]["limit"]:
            raise CalendarError(f"{PLATFORMS[plat]['label']}: {len(text)} characters, the limit is {PLATFORMS[plat]['limit']}")
        try:
            when = et_to_utc(datetime.strptime(str(it.get("et")), "%Y-%m-%dT%H:%M"))
        except ValueError as e:
            raise CalendarError(f"{PLATFORMS[plat]['label']}: bad time {it.get('et')!r}") from e
        ch = chans[plat]
        t = dict(texts)
        content = text
        if plat == "reddit":
            subs = [str(s).strip().removeprefix("r/") for s in (it.get("subreddits") or texts.get("subreddits") or []) if str(s).strip()]
            if not subs or any(not _SUB.match(s) for s in subs):
                raise CalendarError(f"Reddit: give 1-4 subreddit names (got {subs})")
            t.update(reddit_title=text, subreddits=subs[:4])
        if plat == "youtube":
            title = str(it.get("title") or texts.get("youtube_title") or _short(d, sid)["title"]).strip()[:100]
            t.update(youtube=text, youtube_title=title)
        body = {"type": "draft", "date": _iso(when), "shortLink": False, "tags": [],
                "posts": [{"integration": {"id": ch["id"]}, "group": group, "value": [{"content": to_html(content), "image": ig_image if plat == "instagram" else image}],
                           "settings": settings_for(plat, ch["identifier"], t)}]}  # fmt: skip
        try:
            got = pz.create(body)
        except CalendarError as e:
            done = [PLATFORMS[p]["label"] for p in rec]
            raise CalendarError(f"{PLATFORMS[plat]['label']} failed: {e}" + (f" (already added: {', '.join(done)})" if done else "")) from e
        rec[plat] = {"when": labels(when), "text": text, "postiz": got, "group": group}
        _write_sent(d, sid, rec)  # after each one, so a failure half way never adds a platform twice
    return rec


def _write_sent(run_dir: Path, sid: str, rec: dict) -> None:
    f = run_dir / "social" / SENT_FILE.format(sid=sid)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps({"sent": rec}, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(f)


def overview(cfg, *, pz: Postiz | None = None, now: datetime | None = None, days: int = 21) -> dict:
    """Each platform's section in the app: its channel and its posts in the next `days` days."""
    pz = pz or client(cfg)
    try:
        chans = channels(pz)
        busy = taken(pz, chans, now, days)
    except CalendarError as e:
        return {"status": str(e), "postiz": web_url(cfg), "platforms": []}
    plats = [{"id": plat, "label": p["label"], "channel": bool(chans.get(plat)), "limit": p["limit"],
              "next": labels(next_slot(cfg, plat, [x["when"] for x in busy[plat]], now)),
              "posts": [{"id": x["id"], "state": x["state"], "text": x["text"], **labels(x["when"])} for x in busy[plat]]}
             for plat, p in PLATFORMS.items()]  # fmt: skip
    return {"status": "ok", "postiz": web_url(cfg), "platforms": plats}


# ---------------------------------------------------------------- the owner's own posts ("New post" in the Calendar tab)

COMPOSE_LOG = "calendar_posts.jsonl"


def media_kind(name: str) -> str:
    ext = Path(name).suffix.lower()
    if ext not in MEDIA_TYPES:
        raise CalendarError(f"{Path(name).name}: use an MP4 video or a JPG / PNG / WEBP / GIF picture"
                            + (" (for a PDF carousel, upload its pages as pictures)" if ext == ".pdf" else ""))  # fmt: skip
    return "video" if ext == ".mp4" else "image"


def upload_media(pz: Postiz, name: str, data: bytes) -> dict:
    """One file from the composer straight into Postiz's media library."""
    kind = media_kind(name)
    if not data:
        raise CalendarError(f"{name}: the file is empty")
    if len(data) > (MAX_VIDEO if kind == "video" else MAX_IMAGE):
        raise CalendarError(f"{name}: too big (pictures up to 10 MB, videos up to 1 GB)")
    got = pz.upload_bytes(name, data)
    return {"id": got["id"], "path": got["path"], "kind": kind, "name": Path(name).name}


def compose_problems(post: dict, media: list[dict]) -> list[str]:
    """What each platform refuses (rules of the platforms as Postiz v2.26.0 applies them)."""
    plat = post.get("platform")
    if plat not in PLATFORMS:
        return [f"unknown platform {plat!r}"]
    lab, text = PLATFORMS[plat]["label"], str(post.get("text") or "").strip()
    vids = [m for m in media if m["kind"] == "video"]
    imgs = [m for m in media if m["kind"] == "image"]
    probs = []
    if vids and (len(vids) > 1 or imgs):
        probs.append(f"{lab}: one video on its own, or pictures (not both)")
    limit = 40000 if plat == "reddit" else PLATFORMS[plat]["limit"]  # Reddit: the limit is on the title
    if len(text) > limit:
        probs.append(f"{lab}: {len(text)} characters, the limit is {limit}")
    if plat == "instagram":
        if not media:
            probs.append("Instagram: needs a video or at least one picture")
        if len(imgs) > 10:
            probs.append("Instagram: at most 10 pictures in a carousel")
    elif plat == "x":
        if not text and not media:
            probs.append("X: write a post or add media")
        if len(imgs) > 4:
            probs.append("X: at most 4 pictures")
    elif plat == "facebook":
        if not text and not media:
            probs.append("Facebook: write a post or add media")
        if len(imgs) > 10:
            probs.append("Facebook: at most 10 pictures")
    elif plat == "linkedin":
        if not text and not media:
            probs.append("LinkedIn: write a post or add media")
        if post.get("carousel"):
            if len(imgs) < 2 or vids:
                probs.append("LinkedIn: a document carousel needs 2 or more pictures and no video")
            if not str(post.get("doc_title") or "").strip():
                probs.append("LinkedIn: give the carousel a document title")
            elif len(str(post["doc_title"])) > 100:
                probs.append("LinkedIn: keep the document title under 100 characters")
        elif len(imgs) > 20:
            probs.append("LinkedIn: at most 20 pictures")
    elif plat == "youtube":
        if len(vids) != 1 or imgs:
            probs.append("YouTube: one video (a Short)")
        if not 1 <= len(str(post.get("title") or "").strip()) <= 100:
            probs.append("YouTube: a title of 1-100 characters is needed")
    elif plat == "reddit":
        title = str(post.get("title") or "").strip()
        if not 3 <= len(title) <= 300:
            probs.append("Reddit: a title of 3-300 characters is needed")
        if len(media) > 1:
            probs.append("Reddit: one video or one picture")
        subs = [str(s).strip().removeprefix("r/") for s in post.get("subreddits") or [] if str(s).strip()]
        if not subs or len(subs) > 4 or any(not _SUB.match(s) for s in subs):
            probs.append("Reddit: give 1-4 subreddit names (no r/)")
        if not media and not text:
            probs.append("Reddit: a text post needs some text")
    if not post.get("et"):
        probs.append(f"{lab}: pick a time")
    return probs


def compose(cfg, posts: list[dict], media: list[dict], *, pz: Postiz | None = None, root: Path = ROOT, source: str = "") -> dict:
    """The owner's own post: one DRAFT per ticked platform at its own time, all with the same uploaded media (already
    in Postiz, from upload_media). Everything is checked before anything is added. `source` = where it came from, shown
    in the Content tab (default: the "New post" composer)."""
    if not posts:
        raise CalendarError("tick at least one platform")
    media = [{"id": str(m["id"]), "path": str(m["path"]), "kind": m.get("kind") or media_kind(str(m["path"])),
              "name": str(m.get("name") or "")} for m in media if isinstance(m, dict) and m.get("id") and m.get("path")]  # fmt: skip
    probs = [p for post in posts for p in compose_problems(post, media)]
    if probs:
        raise CalendarError("; ".join(probs))
    pz = pz or client(cfg)
    chans = channels(pz)
    missing = [PLATFORMS[p["platform"]]["label"] for p in posts if p["platform"] not in chans]
    if missing:
        raise CalendarError(f"no Postiz channel for {', '.join(missing)} yet")
    image = [{"id": m["id"], "path": m["path"]} for m in media]
    group, added = uuid.uuid4().hex[:12], {}
    for post in posts:
        plat, ch = post["platform"], chans[post["platform"]]
        try:
            when = et_to_utc(datetime.strptime(str(post["et"]), "%Y-%m-%dT%H:%M"))
        except ValueError as e:
            raise CalendarError(f"{PLATFORMS[plat]['label']}: bad time {post['et']!r}") from e
        texts = {"reddit_title": str(post.get("title") or "").strip(), "youtube_title": str(post.get("title") or "").strip(),
                 "youtube": str(post.get("text") or ""),
                 "subreddits": [str(s).strip().removeprefix("r/") for s in post.get("subreddits") or [] if str(s).strip()][:4]}  # fmt: skip
        doc = str(post.get("doc_title") or "").strip() if post.get("carousel") else ""
        body = {"type": "draft", "date": _iso(when), "shortLink": False, "tags": [],
                "posts": [{"integration": {"id": ch["id"]}, "group": group,
                           "value": [{"content": to_html(str(post.get("text") or "")), "image": image}],
                           "settings": settings_for(plat, ch["identifier"], texts, has_media=bool(media), doc_title=doc)}]}  # fmt: skip
        try:
            got = pz.create(body)
        except CalendarError as e:
            done = [PLATFORMS[p]["label"] for p in added]
            raise CalendarError(f"{PLATFORMS[plat]['label']} failed: {e}" + (f" (already added: {', '.join(done)})" if done else "")) from e
        added[plat] = {**labels(when), "postiz": got}
        _log_compose(root, {"platform": plat, "when": added[plat]["utc"], "text": str(post.get("text") or "")[:500],
                            "doc_title": doc, "media": [m["name"] for m in media], "postiz": got, **({"source": source} if source else {})})  # fmt: skip
    return added


def _log_compose(root: Path, rec: dict) -> None:
    f = root / APP_RUNS / COMPOSE_LOG
    f.parent.mkdir(parents=True, exist_ok=True)
    with f.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(), **rec}, ensure_ascii=False) + "\n")


def auto_send(cfg, video: str, sid: str, *, pz: Postiz | None = None, root: Path = ROOT, now: datetime | None = None,
              complete: Callable = llm.complete, log=None) -> str:  # fmt: skip
    """OWNER 2026-12-02: a newly made short goes into the calendar by itself: the texts are written (one Claude call,
    cached) and each of its default platforms (podcast: Instagram, Facebook, X, Reddit; project: LinkedIn) gets a DRAFT
    at its next best US time. Platforms already in the calendar for this short are left alone. Returns one line for
    the owner ("Instagram Wed 2 Dec, 6:00 PM EST, ..."). Raises CalendarError when Postiz can't be reached."""
    pz = pz or client(cfg)
    p = plan(cfg, video, sid, pz=pz, root=root, now=now, complete=complete, log=log)
    if p["status"] != "ok":
        raise CalendarError(p["status"])
    items = [{"platform": r["id"], "text": r["text"], "et": r["when"]["et_input"], "subreddits": p["subreddits"]}
             for r in p["rows"] if r["default"] and r["channel"] and not r["sent"] and str(r["text"] or "").strip()]  # fmt: skip
    if not items:
        return "already in the calendar"
    rec = send(cfg, video, sid, items, pz=pz, root=root)
    return ", ".join(f"{PLATFORMS[i['platform']]['label']} {rec[i['platform']]['when']['et']}" for i in items)


# ---------------------------------------------------------------- the Content tab: every post of one platform

STATES = {"DRAFT": "Draft", "QUEUE": "Scheduled (this lane can't publish, so Postiz will mark it failed)", "PUBLISHED": "Published",
          "ERROR": "Failed"}  # fmt: skip
CREATED_BY = {"UI": "Made in Postiz", "WEB": "Made in Postiz", "API": "Shorts Studio", "AI": "Postiz Agent", "AGENT": "Postiz Agent", "MCP": "Postiz Agent"}


# OWNER 2026-12-02: what kinds of content each platform has. LinkedIn = carousels, project portfolio shorts (from
# Shorts Studio) and picture posts. (id, label, can be added from the Content tab)
CONTENT_TYPES: dict[str, list[tuple[str, str, bool]]] = {
    "linkedin": [("carousel", "Carousels", True), ("project", "Project portfolio shorts", True), ("picture", "Picture posts", True),
                 ("lesson", "Educational shorts", False), ("video", "Other videos", False), ("text", "Text posts", False)],
    "instagram": [("short", "Shorts (Reels)", True), ("picture", "Picture posts", True), ("carousel", "Carousels", True)],
    "facebook": [("short", "Shorts (videos)", True), ("picture", "Picture posts", True), ("text", "Text posts", True)],
    "x": [("short", "Shorts (videos)", True), ("picture", "Picture posts", True), ("text", "Text posts", True)],
    "reddit": [("short", "Shorts (videos)", True), ("picture", "Picture posts", True), ("text", "Text posts", True)],
    "youtube": [("short", "Shorts", True)],
}  # fmt: skip
VIDEO_TYPES = ("short", "project", "video")


def content_type(platform: str, st: dict, media: list[dict], source: str = "") -> str:
    """Which kind of content one post is (see CONTENT_TYPES)."""
    vids = [m for m in media if m.get("kind") == "video"]
    imgs = [m for m in media if m.get("kind") == "image"]
    if platform == "linkedin" and st.get("post_as_images_carousel"):
        return "carousel"
    if vids:
        if platform != "linkedin":
            return "short"
        if source.startswith("LinkedIn project short"):
            return "project"
        return "lesson" if source.startswith(("Lesson short", "Educational short")) else "video"
    if platform == "instagram" and len(imgs) > 1:
        return "carousel"
    return "picture" if imgs else "text"


def type_problems(platform: str, ctype: str, media: list[dict], text: str = "") -> list[str]:
    """Does the media fit the kind of content picked in the Content tab?"""
    lab = PLATFORMS[platform]["label"]
    known = {t for t, _, add in CONTENT_TYPES.get(platform, []) if add}
    if ctype not in known:
        return [f"{lab}: pick what to add ({', '.join(sorted(known))})"]
    vids = [m for m in media if m.get("kind") == "video"]
    imgs = [m for m in media if m.get("kind") == "image"]
    if ctype in VIDEO_TYPES and (len(vids) != 1 or imgs):
        return [f"{lab}: a short is one video (no pictures)"]
    if ctype == "picture" and (not imgs or vids):
        return [f"{lab}: a picture post needs a picture (and no video)"]
    if ctype == "picture" and platform in ("instagram", "reddit") and len(imgs) > 1:
        return [f"{lab}: one picture (for more, add a carousel)" if platform == "instagram" else "Reddit: one picture"]
    if ctype == "carousel" and (len(imgs) < 2 or vids):
        return [f"{lab}: a carousel needs 2 or more pictures (and no video)"]
    if ctype == "text" and media:
        return [f"{lab}: a text post has no video or pictures"]
    if ctype == "text" and not text.strip():
        return [f"{lab}: write the post"]
    return []


def media_library(pz: Postiz, pages: int = 5) -> list[dict]:
    """Postiz's Media library (newest first): the videos and pictures already uploaded there."""
    out: list[dict] = []
    for page in range(1, pages + 1):
        got = pz._call("GET", f"/media?page={page}") or {}
        for m in got.get("results") or []:
            path = str(m.get("path") or "")
            name = str(m.get("originalName") or m.get("name") or Path(path).name)
            ext = Path(path.split("?")[0]).suffix.lower()
            if m.get("id") and path and ext in MEDIA_TYPES:
                out.append({"id": m["id"], "path": path, "name": name, "kind": "video" if ext == ".mp4" else "image",
                            "at": m.get("createdAt")})  # fmt: skip
        if page >= int(got.get("pages") or 1):
            break
    return out


def add_content(cfg, item: dict, *, pz: Postiz | None = None, root: Path = ROOT) -> dict:
    """The Content tab's "Add content": one DRAFT on one platform. Either a finished Shorts Studio short (`short` =
    "<video>|<short id>": its mp4 is uploaded and the short is marked as sent there) or media already in Postiz
    (uploaded from the PC or picked from its Media library) with the caption."""
    plat, ctype = str(item.get("platform") or ""), str(item.get("type") or "")
    if plat not in PLATFORMS:
        raise CalendarError(f"unknown platform {plat!r}")
    text = str(item.get("text") or "").strip()
    pz = pz or client(cfg)
    if item.get("short"):
        if ctype not in VIDEO_TYPES:
            raise CalendarError("a Shorts Studio short can only be added as a short")
        video, _, sid = str(item["short"]).partition("|")
        line = str(item.get("title") or text) if plat == "reddit" else text
        one = {"platform": plat, "text": line, "et": item.get("et"), "subreddits": item.get("subreddits")}
        if plat == "youtube" and item.get("title"):
            one["title"] = item["title"]
        rec = send(cfg, video, sid, [one], pz=pz, root=root)
        return {plat: rec[plat]["when"]}
    media = [{"id": str(m["id"]), "path": str(m["path"]), "kind": m.get("kind") or media_kind(str(m["path"])),
              "name": str(m.get("name") or "")} for m in item.get("media") or [] if isinstance(m, dict) and m.get("id") and m.get("path")]  # fmt: skip
    probs = type_problems(plat, ctype, media, text)
    if probs:
        raise CalendarError("; ".join(probs))
    post = {"platform": plat, "text": text, "et": item.get("et"), "carousel": ctype == "carousel" and plat == "linkedin",
            "doc_title": item.get("doc_title"), "title": item.get("title"), "subreddits": item.get("subreddits")}  # fmt: skip
    return compose(cfg, [post], media, pz=pz, root=root)


def html_to_text(body: str) -> str:
    """Postiz's post HTML -> the caption as the owner wrote it (one line per paragraph)."""
    t = re.sub(r"<br\s*/?>", "\n", body or "", flags=re.I)
    t = re.sub(r"</(p|div|li|h\d)>", "\n", t, flags=re.I)
    t = html.unescape(re.sub(r"<[^>]+>", "", t))
    return re.sub(r"\n{3,}", "\n\n", t).strip()


def _sources(root: Path) -> dict[str, dict]:
    """Postiz post id -> where it came from in Shorts Studio (a short, or the "New post" composer)."""
    out: dict[str, dict] = {}
    for f in sorted((root / APP_RUNS).glob("*/social/*.json")):
        if f.name.endswith(".texts.json"):
            continue
        try:
            sent = json.loads(f.read_text(encoding="utf-8")).get("sent", {})
            title = _short(f.parent.parent, f.stem)["title"]
        except (ValueError, OSError, KeyError, CalendarError):
            continue
        kind = kind_of(f.parent.parent)
        for v in sent.values():
            for got in v.get("postiz") or []:
                if isinstance(got, dict) and got.get("postId"):
                    out[got["postId"]] = {"from": {"project": "LinkedIn project short", "lesson": "Lesson short", "self": "Self-explanatory video"}.get(kind, "Podcast short") + f": {title}"}
    log = root / APP_RUNS / COMPOSE_LOG
    for line in log.read_text(encoding="utf-8").splitlines() if log.exists() else []:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        for got in e.get("postiz") or []:
            if isinstance(got, dict) and got.get("postId"):
                out[got["postId"]] = {"from": str(e.get("source") or "New post (Calendar tab)")}
    return out


def _extras(platform: str, st: dict, post: dict) -> list[dict]:
    """The platform's own fields the owner needs next to the caption."""
    out = []
    if platform == "reddit":
        subs = [sub.get("value") or {} for sub in st.get("subreddit") or []]
        title = next((v["title"] for v in subs if v.get("title")), "")
        if title:
            out.append({"label": "Reddit title", "value": title, "copy": True})
        names = [f"r/{v['subreddit']}" for v in subs if v.get("subreddit")]
        if names:
            out.append({"label": "Subreddits", "value": ", ".join(names), "copy": True})
        if subs and subs[0].get("type"):
            out.append({"label": "Post type", "value": {"media": "Video / picture post", "self": "Text post", "link": "Link post"}.get(subs[0]["type"], subs[0]["type"])})
    elif platform == "linkedin":
        if st.get("post_as_images_carousel"):
            out.append({"label": "Posted as", "value": "Document carousel (the pictures become one PDF)"})
            if st.get("carousel_name"):
                out.append({"label": "Document title", "value": st["carousel_name"], "copy": True})
    elif platform == "x" and st.get("who_can_reply_post"):
        out.append({"label": "Who can reply", "value": str(st["who_can_reply_post"])})
    elif platform == "youtube" and st.get("title"):
        out.append({"label": "YouTube title", "value": str(st["title"]), "copy": True})
    elif platform == "instagram" and st.get("post_type"):
        out.append({"label": "Post type", "value": str(st["post_type"])})
    for k in ("title", "description"):
        if post.get(k):
            out.append({"label": k.title(), "value": str(post[k]), "copy": True})
    return out


def content(cfg, platform: str, *, pz: Postiz | None = None, root: Path = ROOT, now: datetime | None = None,
            back_days: int = 60, ahead_days: int = 240) -> dict:  # fmt: skip
    """The Content tab: every post on one platform's lane (drafts included), with its full caption, media, time and
    platform fields, plus the post count of every platform."""
    from concurrent.futures import ThreadPoolExecutor

    if platform not in PLATFORMS:
        raise CalendarError(f"unknown platform {platform!r}")
    pz = pz or client(cfg)
    now = now or datetime.now(timezone.utc)
    chans = channels(pz)
    by_id = {c["id"]: plat for plat, c in chans.items()}
    rows: dict[str, list[dict]] = {p: [] for p in PLATFORMS}
    for p in pz.posts(now - timedelta(days=back_days), now + timedelta(days=ahead_days)):
        plat = by_id.get((p.get("integration") or {}).get("id") or p.get("integrationId"))
        if plat and not p.get("deletedAt"):
            rows[plat].append(p)
    mine = sorted(rows[platform], key=lambda p: p["publishDate"])

    def full(p: dict) -> dict:
        try:
            d = pz.detail(p["id"])
        except CalendarError:
            return {}
        post = next((x for x in d.get("posts") or [] if x.get("id") == p["id"]), None)
        return {**post, "_settings": d.get("settings")} if post else {}

    with ThreadPoolExecutor(8) as ex:
        details = list(ex.map(full, mine))
    src = _sources(root)
    base, limit, posts = web_url(cfg), PLATFORMS[platform]["limit"], []
    for p, d in zip(mine, details):
        st = d.get("_settings") or d.get("settings") or p.get("settings") or {}
        if isinstance(st, str):
            try:
                st = json.loads(st)
            except ValueError:
                st = {}
        caption = html_to_text(d.get("content") or p.get("content") or "")
        media = []
        for m in d.get("image") or []:
            url = m.get("path") or m.get("url") or ""
            if url:
                media.append({"url": url, "kind": "video" if url.lower().split("?")[0].endswith((".mp4", ".mov", ".webm")) else "image"})
        extras = _extras(platform, st, d)
        title = next((e["value"] for e in extras if e["label"] == "Reddit title"), None)
        source = src.get(p["id"], {"from": CREATED_BY.get(str(p.get("creationMethod") or "").upper(), "Postiz")})["from"]
        when = _parse_t(p["publishDate"])
        posts.append({"id": p["id"], "group": p.get("group"), "state": STATES.get(p.get("state") or "", (p.get("state") or "").title()), "past": when < now, **labels(when),
                      "caption": caption, "chars": len(title if platform == "reddit" and title else caption), "limit": limit,
                      "media": media, "extras": extras, "detail_ok": bool(d), "preview": f"{base}/p/{p['id']}?share=true",
                      "source": source, "type": content_type(platform, st, media, source)})  # fmt: skip
    count = {t: sum(1 for x in posts if x["type"] == t) for t, _, _ in CONTENT_TYPES[platform]}
    types = [{"id": t, "label": lab, "count": count[t], "add": add} for t, lab, add in CONTENT_TYPES[platform] if add or count[t]]
    upcoming = [_parse_t(p["publishDate"]) for p in rows[platform]]
    shorts = [{"id": f"{x['video']}|{x['short']}", "title": x["title"], "kind": x["kind"], "sent": platform in x["sent"]}
              for x in finished_shorts(root)]  # fmt: skip
    return {"status": "ok", "platform": platform, "label": PLATFORMS[platform]["label"], "postiz": base, "types": types,
            "limit": PLATFORMS[platform]["limit"],
            "next": labels(next_slot(cfg, platform, upcoming, now)), "shorts": shorts,
            "counts": [{"id": k, "label": v["label"], "count": len(rows[k]), "channel": bool(chans.get(k))} for k, v in PLATFORMS.items()],
            "posts": posts}  # fmt: skip
