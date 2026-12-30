"""The shorts gallery (OWNER 2026-12-04): a read-only web page of the finished videos in the three Desktop folders
(Educational Shorts, LinkedIn Project Shorts, Finalized Shorts), for the team on the tailnet.

It is its OWN small server on 127.0.0.1:8766, started next to the app server (`app.serve`), so publishing it with
`tailscale serve --bg --https=5443 http://127.0.0.1:8766` (tailnet only, like Plane on :9443) exposes ONLY this page and
the videos: never the app's job controls, the calendar API or the Qwen gate. GET only; a video is found by its exact
file name in its folder (no paths from the request ever reach the file system), streamed with HTTP ranges so phones can
seek. Putting a video in a folder posts it; removing it takes it down. Thumbnails and durations are made once by
ffmpeg/ffprobe and cached in runs_app/gallery/.

OWNER 2026-12-04 ("an option for him to approve the videos; the approved ones go to my content calendar"): the
supervisor approves, asks for changes or rejects each video here (pipeline/approvals.py, the same store as the local
/review screen). Approved -> drafts in the Postiz calendar (approvals.add_to_calendar, in a thread); a verdict taken
back -> those drafts are removed. The ONLY writes are POST /api/review, /api/review/calendar, /api/posted (a "posted on <platform>" mark, by hand) and /api/caption (the supervisor's caption
per platform: saved for the short, and a calendar draft of it replaced at the same time, approvals.set_caption), JSON only (a browser
page elsewhere can't send them without a CORS preflight this server never answers). The reviewer's name is the one
typed on the page, else the Tailscale login (tailscale serve adds Tailscale-User-Name)."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import socket
import subprocess
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from pipeline import ROOT, approvals, aspect, social, vertical
from pipeline.approvals import parse_name

PORT = 8766
TAILSCALE_PORT = 5443
DESKTOP = Path.home() / "Desktop"
SECTIONS = {  # id -> (Desktop folder, label, frame)
    "educational": ("Educational Shorts", "Educational", "9:16"),
    "linkedin": ("LinkedIn Project Shorts", "LinkedIn Shorts", "4:5"),
    "finalized": ("Finalized Shorts", "Finalized Shorts", "9:16"),
    "selfexplained": ("Self-Explained Shorts", "Self-Explained", "9:16"),  # OWNER 2026-12-11: the owner's own recordings
}
CACHE = ROOT / "runs_app" / "gallery"
PAGE = Path(__file__).with_name("gallery.html")
_LOCK = threading.Lock()  # one ffmpeg per new video at a time


def folder(section: str, desktop: Path | None = None) -> Path:
    return (desktop or DESKTOP) / SECTIONS[section][0]


def find(section: str, name: str, desktop: Path | None = None) -> Path | None:
    """The video file of that exact name in that section's folder, or None (never builds a path from the request)."""
    if section not in SECTIONS:
        return None
    d = folder(section, desktop)
    return next((f for f in d.glob("*.mp4") if f.name == name), None) if d.is_dir() else None


def _key(f: Path) -> str:
    st = f.stat()
    return hashlib.sha1(f"{f.name}|{st.st_size}|{int(st.st_mtime)}".encode()).hexdigest()[:16]


def _probe(f: Path, cache: Path) -> dict:
    """{duration, width, height} by ffprobe, cached by the file's name + size + time."""
    out = cache / f"{_key(f)}.json"
    try:
        return json.loads(out.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    info: dict = {}
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:format=duration",
                            "-of", "json", str(f)], capture_output=True, text=True, timeout=30)  # fmt: skip
        j = json.loads(r.stdout or "{}")
        s = (j.get("streams") or [{}])[0]
        info = {"duration": round(float((j.get("format") or {}).get("duration") or 0), 1), "width": s.get("width"), "height": s.get("height")}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
    cache.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(info), encoding="utf-8")
    return info


def thumbnail(f: Path, cache: Path = CACHE) -> Path | None:
    """A poster frame (2 s in, 480 px wide), made once per file version."""
    out = cache / f"{_key(f)}.jpg"
    if out.exists():
        return out
    with _LOCK:
        if not out.exists():
            cache.mkdir(parents=True, exist_ok=True)
            try:
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "2", "-i", str(f), "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "4",
                                str(out)], capture_output=True, timeout=60)  # fmt: skip
            except (OSError, subprocess.SubprocessError):
                return None
    return out if out.exists() else None


# OWNER 2026-12-07 ("the videos load very slowly"): the public link goes through Tailscale Funnel, which carries only
# ~0.2-0.5 MB/s (this PC uploads ~15 MB/s), while a finished 1080x1920 short is ~4 Mbit/s = ~0.5 MB/s: it buffers. So the
# player streams a light copy made once per file version (540 px wide, ~1 Mbit/s, the player is never wider), and
# Download still gives the original. Made in the background, one at a time, at low priority; until it exists the page
# plays the original (the URL says which, so a stream never switches files halfway).
PREVIEW_WIDTH = 540
_PLOCK = threading.Lock()
_QUEUE: list[Path] = []
_QLOCK = threading.Lock()


def preview_file(f: Path, cache: Path = CACHE) -> Path:
    return cache / "web" / f"{_key(f)}.mp4"


def preview(f: Path, cache: Path = CACHE) -> Path | None:
    out = preview_file(f, cache)
    return out if out.exists() else None


def make_preview(f: Path, cache: Path = CACHE, *, run=subprocess.run) -> Path | None:
    out = preview_file(f, cache)
    if out.exists():
        return out
    with _PLOCK:
        if out.exists():
            return out
        tmp = out.with_name(out.stem + ".part.mp4")
        flags = (0x00004000 | 0x08000000) if os.name == "nt" else 0  # below-normal priority, no console window
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            run(["ffmpeg", "-v", "error", "-y", "-i", str(f), "-vf", f"scale='min({PREVIEW_WIDTH},iw)':-2", "-c:v", "libx264",
                 "-preset", "veryfast", "-crf", "26", "-maxrate", "1200k", "-bufsize", "2400k", "-pix_fmt", "yuv420p",
                 "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", "-threads", "2", str(tmp)],
                capture_output=True, timeout=900, creationflags=flags)  # fmt: skip
            if tmp.exists() and tmp.stat().st_size > 1000:
                tmp.replace(out)
        except (OSError, subprocess.SubprocessError):
            pass
        finally:
            tmp.unlink(missing_ok=True)
    return out if out.exists() else None


def _drain(cache: Path) -> None:
    while True:
        with _QLOCK:
            if not _QUEUE:
                return
            f = _QUEUE[0]
        try:
            if f.exists():
                make_preview(f, cache)
        except Exception:  # noqa: BLE001  (one bad file never stops the others)
            pass
        finally:
            with _QLOCK:
                _QUEUE.remove(f)


def preview_later(f: Path, cache: Path = CACHE) -> None:
    """Queue a light copy (one background worker makes them in order)."""
    with _QLOCK:
        if f in _QUEUE or preview_file(f, cache).exists():
            return
        _QUEUE.append(f)
        first = len(_QUEUE) == 1
    if first:
        threading.Thread(target=_drain, args=(cache,), name="gallery-previews", daemon=True).start()


def _run_dir(vid: str | None, root: Path) -> Path | None:
    if not vid or not re.fullmatch(r"[A-Za-z0-9_-]{6,20}", vid):
        return None
    return next((d for d in (root / "runs_app" / vid, root / "runs" / vid) if d.is_dir()), None)


def post_text(vid: str | None, sid: str | None, root: Path = ROOT) -> str:
    """The short's own post text: a LinkedIn project's linkedin.txt, else its script's caption + hashtags."""
    d = _run_dir(vid, root)
    if not d or not sid:
        return ""
    li = d / "out" / f"{sid}.linkedin.txt"
    if li.exists():
        return li.read_text(encoding="utf-8").strip()
    try:
        s = next(x for x in json.loads((d / "scripts.json").read_text(encoding="utf-8")).get("scripts", []) if x.get("short_id") == sid)
    except (OSError, ValueError, StopIteration):
        try:  # OWNER 2026-12-11: a self-explanatory video has no script, its caption is in out/manifest.json
            s = next(x for x in json.loads((d / "out" / "manifest.json").read_text(encoding="utf-8")).get("shorts", []) if x.get("short_id") == sid)
        except (OSError, ValueError, StopIteration):
            return ""
    tags = " ".join(t if t.startswith("#") else f"#{t}" for t in s.get("hashtags") or [])
    return "\n\n".join(x for x in ((s.get("caption") or "").strip(), tags) if x)


def _cfg():
    from pipeline.app import app_config
    from pipeline.config import load_config

    return load_config(app_config())


def _review(v: dict | None) -> dict:
    """What the page shows of one video's review: status, the review history, the calendar drafts."""
    if not v:
        return {"status": "waiting", "status_label": approvals.STATUS_LABEL[approvals.UNDER_REVIEW], "reviews": [], "calendar": {"state": "none"},
                "platforms": []}  # fmt: skip
    return {k: v.get(k) for k in ("id", "status", "status_label", "reviews", "calendar", "platforms", "kind_label", "listen")}


def videos(desktop: Path | None = None, root: Path = ROOT, cache: Path = CACHE, cfg=None) -> dict:
    """Every section with its videos (and, with a config, each one's review and calendar state), newest first."""
    out = []
    reviews = {}
    if cfg is not None:
        try:
            reviews = {v["id"]: v for v in approvals.items(cfg, root, desktop) if v.get("present")}
        except Exception:  # noqa: BLE001  (the gallery still shows the videos when the review store can't be read)
            reviews = {}
    for sec, (_, label, frame) in SECTIONS.items():
        d = folder(sec, desktop)
        items = []
        for f in d.glob("*.mp4") if d.is_dir() else []:
            p = parse_name(f.name)
            st = f.stat()
            items.append({
                "section": sec, "name": f.name, "title": p["title"], "version": p["version"], "short": p["sid"], "run": p["vid"],
                "added": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(), "size_mb": round(st.st_size / 2**20, 1),
                **_probe(f, cache), "text": post_text(p["vid"], p["sid"], root), "id": approvals.item_id(sec, f.name),
                "review": _review(reviews.get(approvals.item_id(sec, f.name))) if cfg is not None else None,
                "web": preview(f, cache) is not None,
                "ig": vertical.state(f, cache, root),  # OWNER 2026-12-16: a 9:16 copy for Instagram (same|ready|making|none)
                "ratios": aspect.states(f, cache, root),  # OWNER 2026-12-23: 9:16 / 4:5 / 1:1 / 16:9 (same|ready|making|can)
            })  # fmt: skip
            if not items[-1]["web"]:
                preview_later(f, cache)
        items.sort(key=lambda x: x["added"], reverse=True)
        out.append({"id": sec, "label": label, "frame": frame, "videos": items})
    return {"sections": out, "updated": datetime.now(timezone.utc).isoformat()}


def _web(cfg_fn) -> str:
    """Postiz's address in a browser (its tailnet one)."""
    try:
        return social.web_url(cfg_fn())
    except Exception:  # noqa: BLE001
        return "http://127.0.0.1:4007"


def _to_postiz(web: str) -> bytes:
    """The gallery is no longer a site of its own (OWNER 2026-12-04: "remove the ui, we shifted it into the content
    calendar"): its address forwards to Postiz > Videos, and an old #v=<section>/<name> link opens that video there."""
    return f"""<!doctype html><meta charset="utf-8"><title>Videos · Alfa Studio</title>
<script>const h = location.hash.startsWith("#v=") ? "=" + location.hash.slice(3) : "";
location.replace({json.dumps(web + "/launches#videos")} + h);</script>
<p style="font:15px system-ui;margin:40px">Video review is in Alfa Studio: <a href="{web}/launches#videos">open Videos</a>.</p>
""".encode()


_IPS: set[str] = set()


# OWNER 2026-12-07: Postiz moved from the tailnet :4443 to the public address; `tailscale serve --https=4443
# http://127.0.0.1:8766/old-calendar` sends old links here and they are forwarded to the same page on the new address
OLD_CALENDAR = "old-calendar"

# OWNER 2026-12-07 ("i cant see the integrated shorts studio in the website" -> "Everyone with the link", told it spends
# their Claude usage + GPU time and can fill the disk): Postiz's "Make videos" is Shorts Studio (127.0.0.1:8765, never
# published itself) passed through here under /studio/, for EVERY visitor. Only the routes its own tabs use (make a
# short, LinkedIn projects, explain a topic, edit, colours, models, Reddit + news) are passed; Today's real posting,
# the calendar inbound API, the Qwen gate, the Timeline / Review / Content screens and the calendar switches never are.
STUDIO = "studio"
STUDIO_ADDR = ("127.0.0.1", 8765)
STUDIO_MAX_BODY = 200_000_000  # an upload (project file, picture, clip) is far smaller; nothing bigger is read
STUDIO_GET = {"/", "/favicon.ico", "/video", "/api/status", "/api/videos", "/api/scripts", "/api/models", "/api/looks",
              "/api/look-thumb", "/api/analysed", "/api/projects", "/api/brief", "/api/reddit", "/api/reddit/item", "/api/news",
              "/api/self/list", "/api/self/templates", "/api/news-scripts",
              # OWNER 2026-12-16 ("make sure this is accessed by everyone ... the approved videos, Today ... and everything";
              # chose: Today without the one-click Post buttons, + Timeline, Content, Reddit, Make videos for everyone)
              "/api/today", "/api/review/items", "/api/review/video", "/api/review/ratios", "/api/content", "/api/content/media"}  # fmt: skip
STUDIO_POST = {"/api/generate", "/api/project/create", "/api/project/upload", "/api/project/analyse", "/api/final/keep",
               "/api/final/discard", "/api/reanalyze", "/api/make", "/api/models", "/api/scripts/save", "/api/scripts/revert",
               "/api/stop", "/api/reddit/write", "/api/reddit/calendar", "/api/news/refresh", "/api/news/make",
               "/api/self/create", "/api/self/upload", "/api/self/start",
               "/api/news-scripts/attach", "/api/news-scripts/queue", "/api/news-scripts/mark",
               "/api/timeline/posted", "/api/content/add", "/api/calendar/media"}  # fmt: skip
# NEVER passed, whatever the lists above say: Today's one-click posting with the owner's own sign-ins (YouTube API,
# Facebook / Reddit / X browser), the calendar inbound API, the Qwen gate, the customer overview
STUDIO_NEVER = ("/api/today/", "/calendar/", "/qwen-gate", "/api/customers")
STUDIO_BOTH = ("/api/edit/", "/api/colours/")  # the Edit a short and Colours tabs
# app_ui.html asks for root paths (/api/..., /video?f=); on this site they live under /studio/
_STUDIO_PATHS = re.compile(rb"""(["'`])/(api/|video\?|favicon\.ico)""")


def studio_allowed(method: str, path: str) -> bool:
    """May this Shorts Studio route be used from the website? (Only what the Make videos tabs need.)"""
    if any(path.startswith(p) for p in STUDIO_NEVER):
        return False
    if any(path.startswith(p) and re.fullmatch(r"[a-z0-9_/-]+", path[len(p):]) for p in STUDIO_BOTH):
        return True
    return path in (STUDIO_GET if method in ("GET", "HEAD") else STUDIO_POST if method == "POST" else ())


def studio_page(html: bytes) -> bytes:
    """Shorts Studio's page with its own links pointed at /studio/ on this site. OWNER 2026-12-09 ("even on the public
    url it should be called the same"): its tab title is "Make videos · Alfa Studio"."""
    html = html.replace(b"<title>Shorts Studio</title>", "<title>Make videos · Alfa Studio</title>".encode(), 1)
    # not the owner's PC: the page hides what only works there (Today's one-click Post / Connect YouTube buttons)
    flag = b"<script>window.__ssPublic = true;</script>"
    html = html.replace(b"<head>", b"<head>" + flag, 1) if b"<head>" in html else flag + html
    return _STUDIO_PATHS.sub(rb"\1/" + STUDIO.encode() + rb"/\2", html)


def _own_ips() -> set[str]:
    """This PC's addresses (its tailnet 100.x one included), looked up once."""
    if not _IPS:
        try:
            _IPS.update(a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None))
        except OSError:
            pass
        _IPS.update(("127.0.0.1", "::1"))
    return _IPS


def make_handler(desktop: Path | None = None, root: Path = ROOT, cache: Path = CACHE, cfg_fn=None, after=None, set_caption=None,
                 studio=None, swap=None):  # fmt: skip
    """cfg_fn: the config loader (None in tests that only browse); after(cfg, iid, verdict): what runs after a verdict
    (default: approvals.after_review in a thread, i.e. into / out of the calendar). studio: the app's job runner (the
    supervisor's video edits render there, one job at a time); swap(cfg, iid): the calendar swap after a revert."""
    cfg_fn = cfg_fn or _cfg

    def swap_later(cfg, iid: str) -> None:
        if swap:
            swap(cfg, iid)
        else:
            threading.Thread(target=approvals.swap_video, args=(cfg, iid), kwargs={"root": root, "desktop": desktop}, daemon=True).start()

    def edit_job(iid: str) -> dict | None:
        j = getattr(studio, "job", None)
        if j and j.kind in ("vedit", "vremake") and (j.target or {}).get("id") == iid:
            return j.view()
        return None

    def caption(cfg, iid, platform, text, title, by):
        if set_caption:  # tests
            return set_caption(cfg, iid, platform, text, title, by)
        return approvals.set_caption(cfg, iid, platform, text, title, by, root=root, desktop=desktop)

    def run_after(cfg, iid: str, verdict: str) -> None:
        if after:
            after(cfg, iid, verdict)
        else:
            threading.Thread(target=approvals.after_review, args=(cfg, iid, verdict), kwargs={"root": root, "desktop": desktop},
                             daemon=True).start()  # fmt: skip

    class Handler(BaseHTTPRequestHandler):
        server_version = "ShortsGallery"

        def log_message(self, *a) -> None:  # quiet: the app log stays readable
            pass

        def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _file(self, f: Path, ctype: str, download: str | None = None) -> None:
            size = f.stat().st_size
            start, end = 0, size - 1
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", "").strip())
            if m and (m[1] or m[2]):
                if m[1]:
                    start, end = int(m[1]), min(int(m[2]) if m[2] else size - 1, size - 1)
                else:  # the last N bytes
                    start = max(0, size - int(m[2]))
                if start > end or start >= size:
                    self._send(416, b"", "text/plain", {"Content-Range": f"bytes */{size}"})
                    return
            part = bool(m and (m[1] or m[2]))
            self.send_response(206 if part else 200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Cache-Control", "private, max-age=300")
            if part:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            if download:
                self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{_quote(download)}")
            self.end_headers()
            if self.command == "HEAD":
                return
            with f.open("rb") as fh:
                fh.seek(start)
                left = end - start + 1
                try:
                    while left > 0:
                        chunk = fh.read(min(1 << 20, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):  # the viewer seeked or closed
                    pass

        def do_HEAD(self) -> None:  # noqa: N802
            self.do_GET()

        def do_GET(self) -> None:  # noqa: N802
            u = urlparse(self.path)
            parts = [unquote(x) for x in u.path.split("/") if x]
            if parts[:1] == [STUDIO]:
                self._studio(u)
                return
            if parts[:1] == [OLD_CALENDAR]:  # OWNER 2026-12-07: old https://...:4443 links (tailscale serve :4443 -> here)
                rest = u.path[len(OLD_CALENDAR) + 1:].lstrip("/")
                where = _web(cfg_fn).rstrip("/") + "/" + rest + (f"?{u.query}" if u.query else "")
                self._send(302, b"", "text/plain", {"Location": where, "Cache-Control": "no-cache"})  # the browser keeps the #part
            elif not parts and "embed=1" not in u.query:  # OWNER 2026-12-04: no separate site; the review is in Postiz > Videos
                self._send(200, _to_postiz(_web(cfg_fn)), "text/html; charset=utf-8", {"Cache-Control": "no-cache"})
            elif not parts:
                self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8", {"Cache-Control": "no-cache"})
            elif parts == ["api", "ratio"]:  # OWNER 2026-12-23: one video's aspect-ratio copies (same|ready|making|can)
                q = parse_qs(u.query)
                f = find(q.get("section", [""])[0], q.get("name", [""])[0], desktop)
                if f is None:
                    self._send(404, b"no such video", "text/plain")
                else:
                    self._send(200, json.dumps(aspect.states(f, cache, root)).encode(), "application/json", {"Cache-Control": "no-store"})
            elif parts == ["api", "videos"]:
                body = videos(desktop, root, cache, cfg_fn())
                body["me"] = self.headers.get("Tailscale-User-Name") or ""
                body["postiz"] = _web(cfg_fn)
                body["can_post"] = self._this_pc()  # OWNER 2026-12-17: one-click Post buttons in the video window, this PC only
                raw = json.dumps(body).encode()
                if "gzip" in (self.headers.get("Accept-Encoding") or ""):  # ~70 KB -> ~12 KB over the slow tunnel
                    self._send(200, gzip.compress(raw, 6), "application/json", {"Cache-Control": "no-cache", "Content-Encoding": "gzip", "Vary": "Accept-Encoding"})
                else:
                    self._send(200, raw, "application/json", {"Cache-Control": "no-cache", "Vary": "Accept-Encoding"})
            elif parts == ["api", "post", "subs"]:  # the short's suggested subreddits for "Post on Reddit" (this PC only)
                iid = (parse_qs(u.query).get("id") or [""])[0]
                if not self._this_pc():
                    self._json(403, {"error": "posting only works on this PC"})
                elif not self._known(iid):
                    self._json(404, {"error": "that video is no longer on the site"})
                else:
                    rd = approvals.captions(cfg_fn(), iid, root=root, desktop=desktop).get("reddit")
                    subs = rd.get("subreddits") if isinstance(rd, dict) else None
                    self._json(200, {"subreddits": [str(x).strip().removeprefix("r/") for x in (subs or []) if str(x).strip()]})
            elif parts == ["api", "captions"]:  # the per-platform captions of one video (Claude writes them the first time)
                iid = (parse_qs(u.query).get("id") or [""])[0]
                if not self._known(iid):
                    self._json(404, {"error": "that video is no longer on the site"})
                    return
                try:
                    self._json(200, approvals.captions(cfg_fn(), iid, root=root, desktop=desktop))
                except approvals.ReviewError as e:
                    self._json(400, {"error": str(e)})
                except Exception as e:  # noqa: BLE001  (Claude could not write them: say so on the page)
                    self._json(500, {"error": f"the captions could not be written: {str(e)[:200]}"})
            elif len(parts) == 3 and parts[0] in ("video", "thumb", "download"):
                f = find(parts[1], parts[2], desktop)
                if not f:
                    self._send(404, b"not found", "text/plain")
                elif parts[0] == "thumb":
                    t = thumbnail(f, cache)
                    if t:  # the URL carries the file's version (?m=), so it never changes: cache it for good
                        self._send(200, t.read_bytes(), "image/jpeg", {"Cache-Control": "private, max-age=31536000, immutable"})
                    else:
                        self._send(404, b"no thumbnail", "text/plain")
                else:
                    q = parse_qs(u.query)
                    dl = parts[0] == "download" or "dl" in q
                    ar = q.get("ar", [""])[0]
                    if ar in aspect.RATIOS:  # ?ar=1x1: the video in another aspect ratio (OWNER 2026-12-23)
                        got = aspect.ready(f, ar, cache, root)
                        if got is None:  # asked for: made in the background (~1 min), the page asks again
                            self._send(409, json.dumps({"state": aspect.later(f, ar, cache, root)}).encode(), "application/json")
                        else:
                            self._file(got, "video/mp4", (aspect.download_name(f, ar) if got != f else f.name) if dl else None)
                        return
                    if "ig" in q:  # ?ig=1: the 9:16 copy for Instagram (OWNER 2026-12-16)
                        ig = vertical.ready(f, cache)
                        if ig is None:
                            vertical.later(f, cache, root)
                            self._send(409, b"the 9:16 copy is still being made, try again in a minute", "text/plain")
                        else:
                            self._file(ig, "video/mp4", (f.stem + " (9x16).mp4" if ig != f else f.name) if dl else None)
                        return
                    if dl and "orig" not in q:  # OWNER 2026-12-27: Download gives the phone-fit 9:16 copy once made
                        got = vertical.phone(f, cache, root)  # (?orig=1: the original file)
                        self._file(got, "video/mp4", f.stem + " (9x16).mp4" if got != f else f.name)
                        return
                    light = None if dl or "w" not in q else preview(f, cache)  # ?w=1: the light copy for watching
                    self._file(light or f, "video/mp4", f.name if dl else None)
            elif parts and parts[0] == "api" and parts[1:2] == ["edit"]:  # the supervisor's video editor (pipeline/video_edit.py)
                self._edit_get(parts[2:], parse_qs(u.query))
            elif parts == ["analytics"]:  # OWNER 2026-12-10: YouTube numbers, laid over Postiz > Analytics (read-only)
                self._send(200, Path(__file__).with_name("analytics.html").read_bytes(), "text/html; charset=utf-8", {"Cache-Control": "no-cache"})
            elif parts == ["api", "analytics"]:  # the saved numbers; an old copy (or ?fresh=1) starts a background fetch
                from pipeline import analytics

                started = analytics.refresh_later(cfg_fn, root=root, desktop=desktop, force="fresh=1" in u.query)
                body = {**analytics.load(root), "refreshing": started or analytics.busy()}
                self._send(200, json.dumps(body).encode(), "application/json", {"Cache-Control": "no-cache"})
            elif parts == ["postiz-nav.js"]:  # Postiz's left menu items (nginx adds this script to Postiz pages)
                js = Path(__file__).with_name("postiz_nav.js").read_bytes()
                if self._this_pc():  # Shorts Studio's own items (Content, Timeline, Agent model) only exist here
                    js = b"window.__ssLocal = true;\n" + js
                self._send(200, js, "text/javascript; charset=utf-8", {"Cache-Control": "no-cache"})
            elif parts == ["favicon.ico"]:
                ico = root / "assets" / "app" / "shorts_studio.ico"
                self._send(200, ico.read_bytes(), "image/x-icon") if ico.exists() else self._send(404, b"", "text/plain")
            else:
                self._send(404, b"not found", "text/plain")

        def _this_pc(self) -> bool:
            """Is the browser on this PC? Through tailscale serve the client is in X-Forwarded-For (this PC's own
            tailnet address when it is this PC); straight to 127.0.0.1:8766 there is no Tailscale header at all."""
            if self.headers.get("Tailscale-Funnel-Request"):  # the public internet (tailscale funnel), never this PC
                return False
            fwd = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
            if fwd:
                return fwd in _own_ips()
            return self.client_address[0] in ("127.0.0.1", "::1") and not self.headers.get("Tailscale-User-Login") \
                and not self.headers.get("Tailscale-User-Name")

        def _edit_get(self, what: list[str], q: dict) -> None:
            from pipeline import video_edit

            iid = (q.get("id") or [""])[0]
            if not self._known(iid):
                self._json(404, {"error": "that video is no longer on the site"})
                return
            try:
                if what == []:
                    out = video_edit.describe(cfg_fn(), iid, root=root, desktop=desktop)
                    self._json(200, {**out, "job": edit_job(iid), "busy": studio.busy() if studio else "rendering is not available here"})
                elif what == ["status"]:
                    rec = approvals._load(root).get(iid, {})
                    self._json(200, {"job": edit_job(iid), "busy": studio.busy() if studio else "rendering is not available here",
                                     "edits": rec.get("video_edits", [])[-10:]})  # fmt: skip
                elif what == ["frame"]:  # a still of the short as designed (its uncut render), for the scene list
                    t = video_edit.target(iid, root=root, desktop=desktop)
                    src = t["run"] / "out" / f"{t['sid']}.mp4"
                    src = src if src.exists() else t["file"]
                    at = max(0.0, float((q.get("t") or ["0"])[0]))
                    out = cache / f"{_key(src)}-{at:.1f}.jpg"
                    if not out.exists():
                        cache.mkdir(parents=True, exist_ok=True)
                        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{at:.2f}", "-i", str(src), "-frames:v", "1", "-vf", "scale=240:-2",
                                        "-q:v", "5", str(out)], capture_output=True, timeout=60)  # fmt: skip
                    if out.exists():
                        self._send(200, out.read_bytes(), "image/jpeg", {"Cache-Control": "private, max-age=3600"})
                    else:
                        self._send(404, b"no frame", "text/plain")
                elif what == ["picture"]:  # one of the short's pictures, as designed
                    from pipeline import house_edit

                    t = video_edit.target(iid, root=root, desktop=desktop)
                    body, ctype = house_edit.picture(f"{t['run'].parent.name}/{t['video']}/{t['sid']}", (q.get("art") or [""])[0])
                    if ctype == "image/svg+xml":
                        body = video_edit.preview_svg(t, body)
                    self._send(200, body, ctype, {"Cache-Control": "private, max-age=600", "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})
                else:
                    self._json(404, {"error": "not found"})
            except (video_edit.EditError, ValueError) as e:
                self._json(400, {"error": str(e)})

        def _edit_post(self, path: str, data: dict, iid: str) -> None:
            from pipeline import video_edit

            cfg = cfg_fn()
            by = str(data.get("by") or "").strip() or self.headers.get("Tailscale-User-Name") or "Supervisor"
            try:
                if path == "/api/edit/suggest":  # Claude turns the request into edits; nothing is saved
                    self._json(200, video_edit.suggest(cfg, iid, str(data.get("request", "")), root=root, desktop=desktop))
                    return
                if path == "/api/edit/revert":
                    if studio and studio.busy():
                        raise video_edit.EditError(studio.busy())
                    video_edit.revert(cfg, iid, root=root, desktop=desktop)
                    video_edit.log_edit(iid, "Back to the original video", by, "done", root=root)
                    swap_later(cfg, iid)
                    self._json(200, {"ok": True, "message": "The original video is back in its folder (and in its calendar drafts)."})
                    return
                if path == "/api/edit/remake":  # new spoken words: stages 06-09 for this short
                    if not studio:
                        raise video_edit.EditError("rendering is not available here")
                    if studio.busy():
                        raise video_edit.EditError(studio.busy())
                    prep = video_edit.prepare_remake(cfg, iid, data.get("script") or {}, root=root, desktop=desktop, again=bool(data.get("again")),
                                                     retake=bool(data.get("retake")))
                    what = str(data.get("what") or "").strip()[:200] or "The voice is recorded again with the new words."  # the fix note on the review
                    code, out = studio.start_vedit(prep["target"], remake=True, by=by, what=what)
                    video_edit.log_edit(iid, what, by, "started" if code == 200 else "saved", root=root)
                    self._json(code, {**out, "lint": prep["lint"]})
                    return
                out = video_edit.save(cfg, iid, data.get("edits") or {}, by, root=root, desktop=desktop)
                if path == "/api/edit/save":
                    self._json(200, out)
                    return
                if not studio:  # /api/edit/render
                    raise video_edit.EditError("rendering is not available here")
                what = str(data.get("what") or "Edited").strip()[:200]
                code, job = studio.start_vedit(video_edit.target(iid, root=root, desktop=desktop), by=by, what=what)
                video_edit.log_edit(iid, what, by, "started" if code == 200 else "saved", root=root)
                self._json(code, {**out, **job})
            except video_edit.EditError as e:
                self._json(400, {"error": str(e)})
            except Exception as e:  # noqa: BLE001  (e.g. Claude could not be reached: say so on the page)
                self._json(500, {"error": f"that did not work: {str(e)[:250]}"})

        def _known(self, iid: str) -> bool:
            return any(v["id"] == iid for s in videos(desktop, root, cache)["sections"] for v in s["videos"])

        def _json(self, code: int, obj) -> None:
            self._send(code, json.dumps(obj).encode(), "application/json", {"Cache-Control": "no-store"})

        def _studio(self, u) -> None:
            """/studio/<path>: Shorts Studio's Make videos, passed through to 127.0.0.1:8765 (allowlisted routes only)."""
            import http.client

            path = u.path[len(STUDIO) + 1:] or "/"
            if path == "/" and self.command in ("GET", "HEAD") and "embed=" not in u.query:
                self._send(302, b"", "text/plain", {"Location": f"/{STUDIO}/?embed=studio", "Cache-Control": "no-cache"})
                return
            body = None
            if self.command == "POST":  # read first: a refusal before the body is read resets the connection on Windows
                n = int(self.headers.get("Content-Length") or 0)
                if n > STUDIO_MAX_BODY:
                    self.close_connection = True
                    self._json(413, {"error": "that file is too large"})
                    return
                body = self.rfile.read(n) if n else b""
            if not studio_allowed(self.command, path):
                self._json(403, {"error": "that part of Alfa Studio only works on the owner's PC"})
                return
            fwd = {"Host": "%s:%d" % STUDIO_ADDR}
            if self.command == "POST":
                origin = self.headers.get("Origin") or ""  # a page on another website can't make videos here
                if not origin or urlparse(origin).hostname != (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]"):
                    self._json(403, {"error": "only from the Make videos page itself"})
                    return
                fwd.update({"Origin": "http://%s:%d" % STUDIO_ADDR, "Content-Type": self.headers.get("Content-Type") or "application/octet-stream"})
            if self.headers.get("Range"):
                fwd["Range"] = self.headers["Range"]
            try:
                c = http.client.HTTPConnection(*STUDIO_ADDR, timeout=900)  # some steps wait for Claude (news, edits)
                c.request("GET" if self.command == "HEAD" else self.command, path + (f"?{u.query}" if u.query else ""), body=body, headers=fwd)
                r = c.getresponse()
            except OSError:
                self._json(503, {"error": "Make videos is not running on the owner's PC right now"})
                return
            try:
                keep = {k: v for k, v in r.getheaders() if k.lower() in ("content-type", "cache-control", "content-range", "accept-ranges", "content-disposition")}
                if path == "/":
                    self._send(r.status, studio_page(r.read()), keep.get("Content-Type", "text/html; charset=utf-8"), {**keep, "Cache-Control": "no-store"})
                    return
                self.send_response(r.status)
                for k, v in keep.items():
                    self.send_header(k, v)
                if r.getheader("Content-Length"):
                    self.send_header("Content-Length", r.getheader("Content-Length"))
                else:
                    self.close_connection = True
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                if self.command == "HEAD":
                    return
                while chunk := r.read(1 << 16):
                    self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):  # the viewer seeked or closed
                pass
            finally:
                c.close()

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path == f"/{STUDIO}" or path.startswith(f"/{STUDIO}/"):
                self._studio(urlparse(self.path))
                return
            if path not in ("/api/review", "/api/review/calendar", "/api/caption", "/api/posted", "/api/post") and not path.startswith("/api/edit/"):
                n = int(self.headers.get("Content-Length") or 0)
                if n <= 262144:  # read it first: a refusal before the body is read resets the connection on Windows
                    self.rfile.read(n)
                else:
                    self.close_connection = True
                self._send(405, b"read only", "text/plain", {"Allow": "GET, HEAD"})
                return
            if not self.headers.get("Content-Type", "").startswith("application/json"):  # forces a CORS preflight elsewhere
                self._json(415, {"error": "JSON only"})
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
                data = json.loads(self.rfile.read(min(n, 262144)) or b"{}")
            except ValueError:
                self._json(400, {"error": "bad request"})
                return
            iid = str(data.get("id", ""))
            if not self._known(iid):
                self._json(404, {"error": "that video is no longer on the site"})
                return
            if path.startswith("/api/edit/"):
                if path not in ("/api/edit/save", "/api/edit/render", "/api/edit/suggest", "/api/edit/revert", "/api/edit/remake"):
                    self._json(404, {"error": "not found"})
                else:
                    self._edit_post(path, data, iid)
                return
            cfg = cfg_fn()
            if path == "/api/post":  # OWNER 2026-12-17: "an option for posting in the platforms" in the video window
                self._post(cfg, iid, data)
                return
            try:
                if path == "/api/caption":  # the supervisor's caption: saved, and the calendar draft (if any) replaced
                    by = str(data.get("by") or "").strip() or self.headers.get("Tailscale-User-Name") or "Supervisor"
                    title = data.get("title")
                    self._json(200, caption(cfg, iid, str(data.get("platform", "")), data.get("text"), None if title is None else str(title), by))
                    return
                if path == "/api/posted":  # OWNER 2026-12-11: "a button ... that I have posted this on LinkedIn" (by hand)
                    out = approvals.set_posted(cfg, iid, str(data.get("platform", "")), bool(data.get("posted")), root=root,
                                               desktop=desktop, how="by hand")  # fmt: skip
                    self._json(200, _review(out))
                    return
                if path == "/api/review":
                    by = str(data.get("by") or "").strip() or self.headers.get("Tailscale-User-Name") or "Supervisor"
                    out = approvals.review(cfg, iid, str(data.get("verdict", "")), str(data.get("comment", "")), by, root=root, desktop=desktop)
                    if out["status"] == "approved" or out["calendar"]["state"] in ("added", "adding", "failed"):
                        if out["status"] == "approved":
                            out["calendar"] = {**out["calendar"], "state": "adding", "message": "Writing the captions and adding the drafts…"}
                        run_after(cfg, iid, out["status"])
                else:  # try the calendar again after a failure
                    if (approvals._load(root).get(iid) or {}).get("status") != "approved":
                        self._json(400, {"error": "only an approved video goes into the calendar"})
                        return
                    run_after(cfg, iid, "approved")
                    out = {"ok": True}
                self._json(200, out)
            except approvals.ReviewError as e:
                self._json(400, {"error": str(e)})

        def _post(self, cfg, iid: str, data: dict) -> None:
            """One-click posting, the same as Today's buttons (pipeline/publish.py): approved + not posted only, one video
            per click. ONLY from a browser on this PC: it posts with the owner's own sign-ins, so the public link (Funnel)
            and other tailnet devices are refused (OWNER 2026-12-16 kept the Post buttons off the public pages)."""
            from pipeline import publish, youtube

            if not self._this_pc():
                self._json(403, {"error": "posting only works on this PC (it uses your own sign-ins)"})
                return
            plat = str(data.get("platform", ""))
            try:
                if plat == "youtube":
                    out = publish.post_youtube(cfg, iid, root=root, desktop=desktop)
                elif plat == "facebook":
                    out = publish.post_facebook(cfg, iid, root=root, desktop=desktop)
                elif plat == "reddit":
                    out = publish.post_reddit(cfg, iid, str(data.get("subreddit", "")), root=root, desktop=desktop)
                elif plat == "x":
                    out = publish.post_x(cfg, iid, root=root, desktop=desktop)
                else:
                    self._json(400, {"error": "Post works for YouTube, Facebook, Reddit and X; mark the rest posted by hand"})
                    return
                view = next((v for v in approvals.items(cfg, root, desktop) if v["id"] == iid), None)
                self._json(200, {**out, "review": _review(view) if view else None})
            except (publish.PublishError, youtube.YouTubeError, approvals.ReviewError, OSError) as e:
                self._json(400, {"error": str(e)})

        def do_PUT(self) -> None:  # noqa: N802
            self._send(405, b"read only", "text/plain", {"Allow": "GET, HEAD, POST"})

        do_DELETE = do_PATCH = do_PUT  # noqa: N815

    return Handler


def _quote(name: str) -> str:
    from urllib.parse import quote

    return quote(name, safe="")


def warm(desktop: Path | None = None, cache: Path = CACHE) -> None:
    """Make every missing thumbnail and duration once, so the first visitor sees posters, not grey cards."""
    for sec in SECTIONS:
        d = folder(sec, desktop)
        for f in d.glob("*.mp4") if d.is_dir() else []:
            try:
                _probe(f, cache)
                thumbnail(f, cache)
                preview_later(f, cache)
                if sec in ("educational", "linkedin", "finalized"):  # OWNER 2026-12-27: podcast shorts get one too
                    vertical.later(f, cache)  # the phone-fit 9:16 copy, pages in a safe box (OWNER 2026-12-21)
            except OSError:
                continue


def start(port: int = PORT, studio=None) -> ThreadingHTTPServer | None:
    """Run the gallery in a background thread (the app server calls this, with its job runner for video edits); None
    when the port is taken."""
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(studio=studio))
    except OSError as e:
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} shorts gallery not started on {port}: {e}", flush=True)
        return None
    srv.daemon_threads = True
    if studio is not None:  # the 9:16 Instagram copies wait while a Shorts Studio job runs
        vertical.BUSY = lambda: bool(studio.busy())
    threading.Thread(target=srv.serve_forever, name="gallery", daemon=True).start()
    threading.Thread(target=warm, name="gallery-thumbs", daemon=True).start()
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} shorts gallery on http://127.0.0.1:{port}/ (tailnet: tailscale serve --https={TAILSCALE_PORT})", flush=True)
    return srv
