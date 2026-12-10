"""OWNER 2026-12-03: the Content Calendar's own inbound API, so other apps (n8n, a Notion automation, a script) can send
content to the calendar. Everything goes into Postiz as a DRAFT; nothing is ever published.

Base: http://127.0.0.1:8765/calendar/v1 (from Docker containers: http://host.docker.internal:8765/calendar/v1).
Key: CALENDAR_API_KEY in .env, sent as `Authorization: Bearer <key>` (or `X-Api-Key: <key>`). GET /calendar/v1 lists
every endpoint without a key.

Media in a request is a list of items, each one of:
  {"url": "https://..."}              the calendar downloads it (a picture, an MP4, or a PDF)
  {"data": "<base64>", "name": "x.png"}  the file itself
  {"id": "...", "path": "..."}       already in Postiz (from POST /calendar/v1/media)
A PDF becomes one picture per page (Windows' own PDF engine, pipeline/pdf_pages.ps1): that is how a carousel kept as
one PDF goes in. `when` = an ISO time with a zone, "YYYY-MM-DDTHH:MM" (US Eastern), a day "YYYY-MM-DD" (that day's best
slot), or left out (the next free best slot). `ref` = the sender's own id: the same ref is never added twice (409).
`source` = the sender's name, shown in the Content screen as "From: Sent by <source>".
"""

from __future__ import annotations

import base64
import binascii
import hmac
import json
import os
import re
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from pipeline import ROOT, social

PREFIX = "/calendar/v1"
KEY_ENV = "CALENDAR_API_KEY"
APP_RUNS = "runs_app"
INBOX = "calendar_inbox.json"  # ref -> what was added (so a sender's retry never adds a draft twice)
PDF_SCRIPT = Path(__file__).with_name("pdf_pages.ps1")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MAX_DOWNLOAD = 300 * 2**20
MAX_PAGES = 50
_LOCK = threading.Lock()

ENDPOINTS = [
    ("GET", "", "This list.", None),
    ("GET", "/platforms", "Each platform: its kinds of content, caption limit and next free best time (US Eastern).", None),
    ("GET", "/posts?platform=linkedin[&type=carousel]", "Everything in the calendar for one platform (caption, media, time, state).", None),
    ("GET", "/shorts[?kind=project|podcast]", "Finished Shorts Studio shorts that can be sent (id = 'video|short').", None),
    ("POST", "/media?name=<file name>", "Raw file bytes -> Postiz's media library. Returns {id, path, kind}.", None),
    ("POST", "/linkedin/post", "A LinkedIn post with pictures (or text only).",
     {"text": "caption (required)", "pictures": "[media] optional, up to 20", "when": "optional", "ref": "optional", "source": "optional"}),
    ("POST", "/linkedin/carousel", "A LinkedIn document carousel: ONE PDF or 2+ pictures.",
     {"text": "caption", "title": "document title (required, <= 100)", "pdf": "media item, or", "pictures": "[media] 2+",
      "when": "optional", "ref": "optional", "source": "optional"}),
    ("POST", "/linkedin/project-short", "A project portfolio short: one from Shorts Studio, or your own MP4.",
     {"short": "'video|short' from /shorts, or", "video": "media item (MP4)", "text": "caption (default for a Shorts Studio short: its own LinkedIn post)",
      "when": "optional", "ref": "optional", "source": "optional"}),
    ("POST", "/posts", "Any platform, any kind (the general form).",
     {"platform": "instagram|facebook|linkedin|x|reddit", "type": "a kind from /platforms", "text": "caption",
      "media": "[media]", "short": "'video|short' instead of media", "title": "Reddit title / LinkedIn carousel title",
      "subreddits": "[names] (Reddit)", "when": "optional", "ref": "optional", "source": "optional"}),
]  # fmt: skip


class ApiError(Exception):
    def __init__(self, code: int, message: str, extra: dict | None = None):
        super().__init__(message)
        self.code, self.extra = code, extra or {}


def api_key() -> str:
    from pipeline.config import load_dotenv

    load_dotenv()
    return os.environ.get(KEY_ENV, "").strip()


def authorized(headers) -> bool:
    key = api_key()
    if not key:
        raise ApiError(503, f"the calendar API has no key yet: add {KEY_ENV} to .env")
    got = str(headers.get("Authorization") or "")
    got = got[7:].strip() if got.lower().startswith("bearer ") else str(headers.get("X-Api-Key") or "").strip()
    return bool(got) and hmac.compare_digest(got, key)


def index() -> dict:
    return {"name": "Alfa Studio API", "version": 1, "base": PREFIX, "drafts_only": True,
            "auth": f"Authorization: Bearer <{KEY_ENV} from .env>  (or X-Api-Key)",
            "media_item": {"url": "https://... (picture, MP4 or PDF)", "data": "<base64> + name", "id+path": "from POST /media"},
            "when": "ISO time with zone | YYYY-MM-DDTHH:MM (US Eastern) | YYYY-MM-DD (that day's best slot) | omitted (next best slot)",
            "endpoints": [{"method": m, "path": PREFIX + p, "does": d, **({"body": b} if b else {})} for m, p, d, b in ENDPOINTS]}  # fmt: skip


# ---------------------------------------------------------------- media


def sniff(data: bytes) -> str:
    """What a file really is (a link can lead to a web page)."""
    for head, ext in ((b"%PDF", ".pdf"), (b"\x89PNG", ".png"), (b"\xff\xd8", ".jpg"), (b"GIF8", ".gif")):
        if data.startswith(head):
            return ext
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data[4:8] == b"ftyp":
        return ".mp4"
    raise ApiError(400, "a media item is not a picture, MP4 or PDF (a link to a web page, like a Canva or Drive share link?)")


def download(url: str, opener: Callable = urllib.request.urlopen) -> bytes:
    if not re.match(r"https?://", url or ""):
        raise ApiError(400, f"media url must start with http(s)://: {str(url)[:80]}")
    try:
        with opener(urllib.request.Request(url, headers={"User-Agent": "content-calendar"}), timeout=120) as r:
            data = r.read(MAX_DOWNLOAD + 1)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(400, f"can't download {url.split('?')[0][-80:]}: {e}") from e
    if len(data) > MAX_DOWNLOAD:
        raise ApiError(400, f"{url.split('?')[0][-60:]} is bigger than {MAX_DOWNLOAD // 2**20} MB")
    return data


def render_pdf(pdf: Path, out_dir: Path, width: int = 1080, run: Callable = subprocess.run) -> list[Path]:
    """Every page of a PDF as a PNG, with Windows' own PDF engine (pipeline/pdf_pages.ps1)."""
    got = run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(PDF_SCRIPT), str(pdf), str(out_dir), str(width)],
              capture_output=True, text=True, timeout=600, creationflags=NO_WINDOW)  # fmt: skip
    pages = [Path(x.strip()) for x in (got.stdout or "").splitlines() if x.strip().lower().endswith(".png")]
    if got.returncode != 0 or not pages:
        raise ApiError(400, f"could not turn the PDF into pictures: {(got.stderr or '').strip()[:200]}")
    return pages


def resolve(pz: social.Postiz, items, *, get: Callable = download, render: Callable = render_pdf) -> tuple[list[dict], bool]:
    """Media items -> files in Postiz's media library ([{id, path, kind, name}], one of them was a PDF)."""
    if items in (None, ""):
        return [], False
    if not isinstance(items, list):
        items = [items]
    out, had_pdf = [], False
    for i, m in enumerate(items, 1):
        if not isinstance(m, dict):
            raise ApiError(400, f"media item {i}: use {{url}}, {{data, name}} or {{id, path}}")
        if m.get("id") and m.get("path"):
            out.append({"id": str(m["id"]), "path": str(m["path"]), "kind": social.media_kind(str(m["path"])), "name": str(m.get("name") or "")})
            continue
        if m.get("data"):
            try:
                data = base64.b64decode(str(m["data"]).split(",")[-1], validate=True)
            except (binascii.Error, ValueError) as e:
                raise ApiError(400, f"media item {i}: data is not base64") from e
        elif m.get("url"):
            data = get(str(m["url"]))
        else:
            raise ApiError(400, f"media item {i}: use {{url}}, {{data, name}} or {{id, path}}")
        ext = sniff(data)
        stem = re.sub(r"[^A-Za-z0-9 _-]", "_", Path(str(m.get("name") or "")).stem or (str(m.get("url") or "").split("?")[0].rsplit("/", 1)[-1].rsplit(".", 1)[0]))[:60] or f"file{i}"
        if ext != ".pdf":
            out.append(_upload(pz, f"{stem}{ext}", data))
            continue
        had_pdf = True
        with tempfile.TemporaryDirectory(prefix="calpdf_") as tmp:
            pdf = Path(tmp) / "in.pdf"
            pdf.write_bytes(data)
            pages = render(pdf, Path(tmp) / "pages")
            if len(pages) > MAX_PAGES:
                raise ApiError(400, f"the PDF has {len(pages)} pages (at most {MAX_PAGES})")
            out += [_upload(pz, f"{stem} {n:02d}.png", p.read_bytes()) for n, p in enumerate(pages, 1)]
    return out, had_pdf


def _upload(pz, name: str, data: bytes) -> dict:
    try:
        return social.upload_media(pz, name, data)
    except social.CalendarError as e:
        raise ApiError(400, str(e)) from e


# ---------------------------------------------------------------- time, refs


def when_et(cfg, platform: str, when, pz: social.Postiz, now: datetime | None = None) -> str:
    """The request's `when` -> 'YYYY-MM-DDTHH:MM' US Eastern (what compose/send take)."""
    now = now or datetime.now(timezone.utc)
    w = str(when or "").strip()
    busy = lambda: [x["when"] for x in social.taken(pz, social.channels(pz), now)[platform]]  # noqa: E731
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", w):
            day = social.et_to_utc(datetime.fromisoformat(w))
            t = social.next_slot(cfg, platform, busy(), max(day, now))
        elif w:
            t = datetime.fromisoformat(w.replace("Z", "+00:00"))
            t = t.astimezone(timezone.utc) if t.tzinfo else social.et_to_utc(t.replace(second=0, microsecond=0))
            if t < now - timedelta(minutes=5):
                raise ApiError(400, f"`when` is in the past: {w}")
        else:
            t = social.next_slot(cfg, platform, busy(), now)
    except ValueError as e:
        raise ApiError(400, f"bad `when` {w!r}: use 2026-12-08T09:00 (US Eastern), an ISO time with a zone, or a day") from e
    return social.utc_to_et(t).strftime("%Y-%m-%dT%H:%M")


def _inbox(root: Path) -> Path:
    return root / APP_RUNS / INBOX


def _seen(root: Path, ref: str) -> dict | None:
    try:
        return json.loads(_inbox(root).read_text(encoding="utf-8")).get(ref) if ref else None
    except (OSError, ValueError):
        return None


def _remember(root: Path, ref: str, rec: dict) -> None:
    if not ref:
        return
    f = _inbox(root)
    f.parent.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data[ref] = rec
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(f)


# ---------------------------------------------------------------- adding


def add(cfg, item: dict, *, pz: social.Postiz, root: Path = ROOT, now: datetime | None = None, get: Callable = download,
        render: Callable = render_pdf) -> dict:  # fmt: skip
    """One draft from a request: {platform, type, text, media | short, title, subreddits, when, ref, source}."""
    plat, ctype = str(item.get("platform") or ""), str(item.get("type") or "")
    if plat not in social.PLATFORMS:
        raise ApiError(400, f"platform must be one of {', '.join(social.PLATFORMS)}")
    kinds = {t for t, _, _ in social.CONTENT_TYPES[plat]}
    if ctype not in kinds:
        raise ApiError(400, f"type for {plat} must be one of {', '.join(sorted(kinds))}")
    ref = str(item.get("ref") or "").strip()[:200]
    source = re.sub(r"\s+", " ", str(item.get("source") or "")).strip()[:60] or "another app"
    text = str(item.get("text") or "").strip()
    with _LOCK:  # one at a time: refs and best slots stay right when a sender fires several requests at once
        if ref and (old := _seen(root, ref)):
            raise ApiError(409, f"ref {ref!r} is already in the calendar", {"added": old})
        et = when_et(cfg, plat, item.get("when"), pz, now)
        if item.get("short"):
            rec = _send_short(cfg, item, plat, ctype, text, et, pz=pz, root=root)
        else:
            media, had_pdf = resolve(pz, item.get("media"), get=get, render=render)
            if ctype == "text":
                probs = [f"{plat}: a text post has no video or pictures"] if media else [] if text else [f"{plat}: write the post"]
            else:  # "video" (LinkedIn's other videos) has the same rule as a project short: one video
                probs = social.type_problems(plat, "project" if ctype == "video" else ctype, media, text)
            if probs:
                raise ApiError(400, "; ".join(probs))
            post = {"platform": plat, "text": text, "et": et, "carousel": ctype == "carousel" and plat == "linkedin",
                    "doc_title": item.get("title") if plat == "linkedin" else None,
                    "title": item.get("title") if plat == "reddit" else None, "subreddits": item.get("subreddits")}  # fmt: skip
            try:
                added = social.compose(cfg, [post], media, pz=pz, root=root, source=f"Sent by {source}")
            except social.CalendarError as e:
                raise ApiError(400, str(e)) from e
            rec = {"platform": plat, "type": ctype, "when": added[plat], "media": len(media), "from_pdf": had_pdf}
        rec = {**rec, "ref": ref or None, "source": source, "at": (now or datetime.now(timezone.utc)).isoformat()}
        _remember(root, ref, rec)
    return rec


def _send_short(cfg, item, plat, ctype, text, et, *, pz, root) -> dict:
    if ctype not in social.VIDEO_TYPES:
        raise ApiError(400, "a Shorts Studio short goes in as a short (type short, or project on LinkedIn)")
    video, _, sid = str(item["short"]).partition("|")
    try:
        d = social.run_dir_for(video, root)
        short = social._short(d, sid)
        if not text:
            text = social.project_post(d, short) if plat == "linkedin" and social.kind_of(d) == "project" else \
                next(r["text"] for r in social.plan(cfg, video, sid, pz=pz, root=root)["rows"] if r["id"] == plat)  # fmt: skip
        line = str(item.get("title") or text) if plat == "reddit" else text
        rec = social.send(cfg, video, sid, [{"platform": plat, "text": line, "et": et, "subreddits": item.get("subreddits")}], pz=pz, root=root)
    except social.CalendarError as e:
        raise ApiError(409 if "already have this short" in str(e) else 400, str(e)) from e
    return {"platform": plat, "type": ctype, "when": rec[plat]["when"], "media": 1, "short": f"{video}|{sid}"}


# ---------------------------------------------------------------- routing


def _linkedin(kind: str, body: dict) -> dict:
    """The three LinkedIn shortcuts -> the general form."""
    keep = {k: body.get(k) for k in ("text", "when", "ref", "source")}
    if kind == "post":
        pics = body.get("pictures") or body.get("media") or []
        return {**keep, "platform": "linkedin", "type": "picture" if pics else "text", "media": pics}
    if kind == "carousel":
        if not str(body.get("title") or "").strip():
            raise ApiError(400, "a carousel needs a `title` (the document title LinkedIn shows, up to 100 characters)")
        media = body.get("pdf") or body.get("pictures") or body.get("media")
        if not media:
            raise ApiError(400, "a carousel needs a `pdf` (one PDF) or 2+ `pictures`")
        return {**keep, "platform": "linkedin", "type": "carousel", "media": media, "title": body["title"]}
    if kind == "project-short":
        if not body.get("short") and not body.get("video"):
            raise ApiError(400, "send `short` ('video|short' from /calendar/v1/shorts) or `video` (an MP4 media item)")
        return {**keep, "platform": "linkedin", "type": "project", "short": body.get("short"), "media": body.get("video")}
    raise ApiError(404, f"no endpoint {PREFIX}/linkedin/{kind} (see GET {PREFIX})")


def handle(cfg, method: str, path: str, query: dict, headers, body: bytes, *, pz: social.Postiz | None = None,
           root: Path = ROOT, now: datetime | None = None, get: Callable = download, render: Callable = render_pdf) -> tuple[int, dict]:  # fmt: skip
    """One request under /calendar/v1 -> (HTTP status, JSON)."""
    sub = path[len(PREFIX):].rstrip("/") if path.startswith(PREFIX) else path
    q = lambda k, d="": (query.get(k) or [d])[0]  # noqa: E731
    try:
        if method == "GET" and sub == "":
            return 200, index()
        if not authorized(headers):
            return 401, {"error": f"missing or wrong key: send Authorization: Bearer <{KEY_ENV} from .env>"}
        pz = pz or social.client(cfg)
        if method == "GET":
            if sub == "/platforms":
                chans, now_ = social.channels(pz), now or datetime.now(timezone.utc)
                busy = social.taken(pz, chans, now_)
                return 200, {"platforms": [{"id": p, "label": v["label"], "caption_limit": v["limit"], "lane": p in chans,
                                            "types": [{"id": t, "label": lab} for t, lab, _ in social.CONTENT_TYPES[p]],
                                            "next": social.labels(social.next_slot(cfg, p, [x["when"] for x in busy[p]], now_))}
                                           for p, v in social.PLATFORMS.items()]}  # fmt: skip
            if sub == "/posts":
                c = social.content(cfg, q("platform", "linkedin"), pz=pz, root=root, now=now)
                posts = [p for p in c["posts"] if not q("type") or p["type"] == q("type")]
                return 200, {"platform": c["platform"], "types": c["types"], "posts": posts}
            if sub == "/shorts":
                rows = [{"id": f"{x['video']}|{x['short']}", "title": x["title"], "kind": x["kind"], "episode": x["episode"],
                         "in_calendar": x["sent"]} for x in social.finished_shorts(root) if not q("kind") or x["kind"] == q("kind")]  # fmt: skip
                return 200, {"shorts": rows}
            return 404, {"error": f"no endpoint GET {path} (see GET {PREFIX})"}
        if method != "POST":
            return 405, {"error": "use GET or POST"}
        if sub == "/media":
            return 201, _upload(pz, q("name", "file"), body)
        try:
            data = json.loads(body or b"{}")
        except ValueError as e:
            raise ApiError(400, "the body must be JSON") from e
        if not isinstance(data, dict):
            raise ApiError(400, "the body must be a JSON object")
        if sub == "/posts":
            return 201, {"added": add(cfg, data, pz=pz, root=root, now=now, get=get, render=render)}
        if sub.startswith("/linkedin/"):
            return 201, {"added": add(cfg, _linkedin(sub[len("/linkedin/"):], data), pz=pz, root=root, now=now, get=get, render=render)}
        return 404, {"error": f"no endpoint POST {path} (see GET {PREFIX})"}
    except ApiError as e:
        return e.code, {"error": str(e)[:600], **e.extra}
    except social.CalendarError as e:
        return 502 if "not running" in str(e) else 400, {"error": str(e)[:600]}
