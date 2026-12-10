"""The customer site (OWNER 2026-12-09, "set up the different logins ... for the 1000 users ... a free plan and a premium
plan"): its own server on 127.0.0.1:8767 (customers.port), started by app.serve next to the gallery, published with
`tailscale funnel --https=8443`. Email + password accounts (pipeline/accounts.py), Free and Premium (pipeline/plans.py),
and a queue: customer videos are made ONE at a time on this PC, only while the owner's own app is idle.

Nothing here is shared with the owner's app: no route is passed to 127.0.0.1:8765, customer runs live in
runs_customers/u<id>/ (never runs_app), and their videos never reach Downloads, the Desktop folders, Videos (review)
or the calendar. Each job is ONE `python -m pipeline run` through stage 09 with its own config (one short, the plan's
pictures); Claude runs on CUSTOMER_ANTHROPIC_API_KEY (.env), passed only to that job (customers.require_api_key).
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import defaultdict, deque
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import yaml

from pipeline import ROOT, plans
from pipeline.accounts import DB as DB_PATH
from pipeline.accounts import AccountError, Store

BRAND_DIR = ROOT / "assets" / "brand"
BRAND = {"/brand/logo.svg": "alfaanalytics-lockup-dark.svg", "/brand/logo-light.svg": "alfaanalytics-lockup.svg", "/brand/mark.svg": "alfaanalytics-mark.svg", "/favicon.svg": "alfaanalytics-mark.svg"}
RUNS = Path("runs_customers")  # runs_customers/u<id>/<run>, .../videos/job<id>.mp4, .../uploads/job<id>/
UI = Path(__file__).with_name("customer_ui.html")
COOKIE = "as_session"
UPLOAD_TYPES = {".pdf", ".docx", ".md", ".txt", ".png", ".jpg", ".jpeg", ".webp"}
MAX_FILES = 5
LEVELS = ("beginner", "intermediate", "advanced")
OPENS_SOON = "Waiting: video making opens soon"
MARK = "Made with Alfa Studio"
_SID = re.compile(r"^s\d+\.mp4$")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _cfg():
    from pipeline.config import load_config

    return load_config(None)


def env_value(name: str, root: Path = ROOT) -> str:
    """A value from the environment or .env, without putting it into this process's environment."""
    if os.environ.get(name):
        return os.environ[name]
    f = root / ".env"
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            k, _, v = line.strip().partition("=")
            if k.strip() == name and v.strip():
                return v.strip().strip('"').strip("'")
    return ""


def user_dir(root: Path, uid: int) -> Path:
    return root / RUNS / f"u{int(uid)}"


# ---------------------------------------------------------------------------------------------------------------------
# One job: its config, its run, the finished video
# ---------------------------------------------------------------------------------------------------------------------


def job_config(root: Path, uid: int, jid: int, plan) -> Path:
    """config.yaml for ONE customer job: their own runs folder, one short, Claude drawings unless the plan paints
    (`gpu_pictures`). The owner's Models-tab picks (LM Studio etc.) are NOT used: those are the owner's settings."""
    from pipeline.config import load_config

    data = yaml.safe_load((root / "config.yaml").read_text(encoding="utf-8")) or {}
    data["runs_dir"] = (RUNS / f"u{int(uid)}").as_posix()
    data.setdefault("select", {}).update({"shorts_per_video": 1, "auto_count": False, "extra_moments": []})
    if not plan.gpu_pictures:
        data.setdefault("house", {})["pictures"] = "claude"
    out = user_dir(root, uid) / "_cfg" / f"job{int(jid)}.yaml"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("# a customer job's config, written by pipeline/customer_app.py\n" + yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
                   encoding="utf-8")  # fmt: skip
    load_config(out)
    return out


def create_run(root: Path, job: dict, plan) -> tuple[str, list[str]]:
    """Make the run folder for a job. Returns (run id, the `pipeline run` arguments that pick it)."""
    from pipeline import project

    p, kind = job["params"], job["kind"]
    runs = user_dir(root, job["user_id"])
    runs.mkdir(parents=True, exist_ok=True)
    if kind == "podcast":
        from pipeline.app import youtube_url

        vid = youtube_url(p["url"])
        if not vid:
            raise ValueError("that is not a YouTube link")
        return vid, ["--url", p["url"]]
    if kind == "topic":
        pid = project.create(runs, p["topic"], kind="lesson", level=p.get("level", "beginner"), text=p.get("notes", ""))
    elif kind == "news":
        pid = project.create(runs, p["title"], links=p.get("links", []), text=p.get("summary", ""), kind="lesson",
                             level="intermediate", news=True)  # fmt: skip
        if p.get("prompt"):
            (runs / pid / "owner_notes.txt").write_text(p["prompt"][:3000], encoding="utf-8")
    elif kind == "project":
        up = runs / "uploads" / f"job{job['id']}"
        files = sorted(up.iterdir()) if up.exists() else []
        pid = project.create(runs, p["name"], links=p.get("links", []), text=p.get("notes", ""), files=files)
    else:
        raise ValueError(f"unknown kind {kind}")
    if not plan.gpu_pictures:  # a lesson's big pictures: Claude draws them instead of Qwen-Image (no GPU)
        f = runs / pid / project.PROJECT_FILE
        info = json.loads(f.read_text(encoding="utf-8"))
        if info.get("pictures") == "mixed":
            info["pictures"] = "claude"
            f.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    return pid, ["--video", pid]


def finish_video(src: Path, dest: Path, plan) -> None:
    """The customer's copy: Free = 720 px wide + the "Made with Alfa Studio" mark; Premium = the 1080p file as it is."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if plan.quality == "1080p" and not plan.watermark:
        shutil.copy2(src, dest)
        return
    vf = []
    if plan.quality == "720p":
        vf.append("scale=720:-2:flags=lanczos")
    if plan.watermark:
        vf.append(f"drawtext=fontfile='C\\:/Windows/Fonts/segoeuib.ttf':text='{MARK}':fontsize=26:fontcolor=white@0.85:"
                  "box=1:boxcolor=black@0.35:boxborderw=10:x=w-tw-28:y=h-th-40")  # fmt: skip
    tmp = dest.with_suffix(".part.mp4")
    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-vf", ",".join(vf),
                        "-c:v", "libx264", "-crf", "23", "-preset", "veryfast", "-c:a", "aac", "-b:a", "128k",
                        "-movflags", "+faststart", str(tmp)], capture_output=True, text=True, timeout=900,
                       creationflags=NO_WINDOW)  # fmt: skip
    if r.returncode != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        raise RuntimeError("ffmpeg: " + (r.stderr or "").strip()[-300:])
    tmp.replace(dest)


def run_cost(run: Path) -> float:
    """Claude's cost of a run, from the runner's state.json (stage llm_cost_usd)."""
    try:
        st = json.loads((run / "state.json").read_text(encoding="utf-8"))
        return round(sum((s or {}).get("llm_cost_usd") or 0 for s in st.get("stages", {}).values()), 4)
    except (OSError, ValueError, AttributeError):
        return 0.0


def fail_reason(console: Path) -> str:
    """A short reason from the end of the job's console (shown to the customer; no paths, no keys)."""
    try:
        lines = console.read_text(encoding="utf-8", errors="replace").splitlines()[-40:]
    except OSError:
        return "the video could not be made"
    for line in reversed(lines):
        if "FAILED" in line or "Error" in line:
            msg = re.sub(r"[A-Za-z]:[\\/][^\s'\"]+", "<file>", line.strip())
            msg = re.sub(r"(sk-ant-|ANTHROPIC_API_KEY)\S*", "<key>", msg)
            return msg[-220:]
    return "the video could not be made"


def kill_tree(proc) -> None:
    try:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=30, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


# ---------------------------------------------------------------------------------------------------------------------
# The queue worker
# ---------------------------------------------------------------------------------------------------------------------


class Worker:
    """Makes the queued customer videos one at a time (oldest first: OWNER 2026-12-10 no Premium priority), only while the owner's app is idle and no other
    pipeline run is going. A failed, timed-out or cancelled job gives the credit back (accounts.COUNTED)."""

    def __init__(self, store: Store, cfg_fn=_cfg, *, root: Path = ROOT, studio=None, busy_fn=None, popen=subprocess.Popen,
                 finish=finish_video, key_fn=None, kill=kill_tree) -> None:  # fmt: skip
        self.store, self.cfg_fn, self.root, self.studio = store, cfg_fn, root, studio
        self.busy_fn = busy_fn
        self.popen, self.finish, self.kill = popen, finish, kill
        self.key_fn = key_fn or (lambda: env_value("CUSTOMER_ANTHROPIC_API_KEY", root))
        self.current: dict | None = None  # {"job", "proc", "console", "run", "plan", "t0"}
        self.lock = threading.Lock()
        self.last_cleanup = 0.0
        self.waiting_for = ""  # why the queue is not moving (shown to the owner)

    # -- state
    def paused(self) -> bool:
        return self.store.get("paused") == "1"

    def is_open(self, cfg=None) -> bool:
        cfg = cfg or self.cfg_fn()
        return bool(self.key_fn()) or not cfg.customers.require_api_key

    def _owner_busy(self) -> str:
        if self.studio is not None:
            try:
                if self.studio.busy():
                    return "the owner's app is making a video"
            except Exception:  # noqa: BLE001 - a broken check must never stop the queue for good
                pass
        busy = self.busy_fn
        if busy is None:
            from pipeline.app import other_pipeline_running as busy
        return "another pipeline run is going" if busy() else ""

    # -- the loop
    def tick(self, now: float | None = None) -> None:
        now = now or time.time()
        with self.lock:
            if self.current:
                self._check(now)
                return
            if now - self.last_cleanup > 3600:
                self.last_cleanup = now
                self.cleanup(now)
            nxt = self.store.next_job()
            if not nxt:
                self.waiting_for = ""
                return
            cfg = self.cfg_fn()
            if self.paused():
                self.waiting_for = "paused by the owner"
                return
            if not self.is_open(cfg):
                self.waiting_for = "no CUSTOMER_ANTHROPIC_API_KEY in .env"
                for j in self.store.queue():
                    self.store.update_job(j["id"], note=OPENS_SOON)
                return
            if why := self._owner_busy():
                self.waiting_for = why
                return
            self.waiting_for = ""
            self._start(nxt, cfg, now)

    def run_forever(self, every: float = 5.0) -> None:
        while True:
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 - the worker thread must survive one bad job
                print(f"customer worker: {e!r}", flush=True)
            time.sleep(every)

    def _start(self, job: dict, cfg, now: float) -> None:
        plan = plans.plan(cfg, job["plan"])
        try:
            run_id, args = create_run(self.root, job, plan)
            cfgfile = job_config(self.root, job["user_id"], job["id"], plan)
        except (ValueError, OSError) as e:
            self.store.update_job(job["id"], status="failed", finished=now, error=str(e)[:200], note="")
            return
        runs = user_dir(self.root, job["user_id"])
        console = runs / f"job{job['id']}.console.txt"
        env = {**os.environ, "COLUMNS": "200", "PYTHONIOENCODING": "utf-8"}
        env.pop("ANTHROPIC_API_KEY", None)
        if key := self.key_fn():
            env["ANTHROPIC_API_KEY"] = key  # this job only: the owner's own jobs keep using the owner's subscription
        with console.open("w", encoding="utf-8") as out:
            proc = self.popen([sys.executable, "-m", "pipeline", "run", *args, "--config", str(cfgfile)], cwd=str(self.root),
                              env=env, stdout=out, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)  # fmt: skip
        self.store.update_job(job["id"], status="running", started=now, run_id=run_id, note="Making your video")
        self.current = {"job": job, "proc": proc, "console": console, "run": runs / run_id, "plan": plan, "t0": now}

    def _check(self, now: float) -> None:
        cur = self.current
        job, proc = cur["job"], cur["proc"]
        rc = proc.poll()
        timeout = self.cfg_fn().customers.job_timeout_min * 60
        if rc is None:
            if now - cur["t0"] > timeout:
                self.kill(proc)
                self.store.update_job(job["id"], status="failed", finished=now, note="",
                                      error="it took too long and was stopped; your video credit is back")  # fmt: skip
                self.current = None
            return
        self.current = None
        if self.store.job(job["id"]) and self.store.job(job["id"])["status"] == "cancelled":
            return
        outs = sorted(p for p in (cur["run"] / "out").glob("s*.mp4") if _SID.match(p.name)) if (cur["run"] / "out").exists() else []
        if rc != 0 or not outs:
            self.store.update_job(job["id"], status="failed", finished=now, note="", cost_usd=run_cost(cur["run"]),
                                  error=fail_reason(cur["console"]) + " (your video credit is back)")  # fmt: skip
            return
        dest = user_dir(self.root, job["user_id"]) / "videos" / f"job{job['id']}.mp4"
        try:
            self.finish(outs[0], dest, cur["plan"])
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            self.store.update_job(job["id"], status="failed", finished=now, note="", error=f"finishing the video failed ({str(e)[:120]})")
            return
        self.store.update_job(job["id"], status="done", finished=now, video=dest.relative_to(self.root).as_posix(), note="",
                              cost_usd=run_cost(cur["run"]))  # fmt: skip

    def cancel(self, jid: int, uid: int) -> bool:
        with self.lock:
            j = self.store.job(jid, uid)
            if not j or j["status"] not in ("queued", "running"):
                return False
            if j["status"] == "running" and self.current and self.current["job"]["id"] == jid:
                self.kill(self.current["proc"])
                self.current = None
            self.store.update_job(jid, status="cancelled", finished=time.time(), note="")
            return True

    def cleanup(self, now: float | None = None) -> None:
        """Working files after customers.keep_runs_days; videos after their plan's keep_days (status "expired")."""
        now = now or time.time()
        cfg = self.cfg_fn()
        for j in self.store.all_jobs(("done", "failed", "cancelled", "deleted")):
            if not j["finished"]:
                continue
            base = user_dir(self.root, j["user_id"])
            if j["run_id"] and now - j["finished"] > cfg.customers.keep_runs_days * 86400:
                active = {x["run_id"] for x in self.store.all_jobs(("queued", "running")) if x["user_id"] == j["user_id"]}
                if j["run_id"] not in active:
                    shutil.rmtree(base / j["run_id"], ignore_errors=True)
                shutil.rmtree(base / "uploads" / f"job{j['id']}", ignore_errors=True)
            keep = plans.plan(cfg, j["plan"]).keep_days
            if j["status"] == "done" and now - j["finished"] > keep * 86400:
                if j["video"]:
                    (self.root / j["video"]).unlink(missing_ok=True)
                self.store.update_job(j["id"], status="expired", video=None)


# ---------------------------------------------------------------------------------------------------------------------
# The web side
# ---------------------------------------------------------------------------------------------------------------------


class Limiter:
    """At most `n` events per `seconds` for one key (log-in tries, sign-ups), in memory."""

    def __init__(self, n: int, seconds: float) -> None:
        self.n, self.seconds = n, seconds
        self.hits: dict[str, deque] = defaultdict(deque)
        self.lock = threading.Lock()

    def ok(self, key: str, now: float | None = None) -> bool:
        now = now or time.time()
        with self.lock:
            q = self.hits[key]
            while q and now - q[0] > self.seconds:
                q.popleft()
            if len(q) >= self.n:
                return False
            q.append(now)
            return True


def job_view(store: Store, j: dict, cfg) -> dict:
    name = plans.KINDS.get(j["kind"], (j["kind"], ""))[0]
    return {"id": j["id"], "kind": j["kind"], "kind_name": name, "title": j["title"], "status": j["status"],
            "created": j["created"], "finished": j["finished"], "position": store.position(j["id"]) if j["status"] == "queued" else None,
            "note": j.get("note") or "", "error": j.get("error") or "", "video": bool(j.get("video")) and j["status"] == "done",
            "plan": j["plan"], "expires": (j["finished"] + plans.plan(cfg, j["plan"]).keep_days * 86400) if j["status"] == "done" and j["finished"] else None}  # fmt: skip


DRAFT_PAGE = """<!doctype html><meta charset="utf-8"><title>{title} · Alfa Studio</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{{font:16px/1.6 system-ui,sans-serif;max-width:720px;margin:40px auto;padding:0 20px;color:#1d1f24}} a{{color:#2f54eb}}
.draft{{background:#fff3cd;border:1px solid #e0c46c;padding:10px 14px;border-radius:8px}}</style>
<p><a href="./"><img src="brand/logo-light.svg" alt="Alfa Analytics" height="30"></a></p><h1>{title}</h1>
<p class="draft"><b>Draft.</b> This page is a placeholder written for the owner to replace before launch. It is not legal advice.</p>
{body}"""
TERMS = """<p>Alfa Studio makes short videos from topics, news stories, YouTube interviews and your own files. By using it you
agree that:</p><ul><li>You only submit material you have the right to use.</li><li>Scripts, voices and pictures are made
by AI. Check the facts before you post a video.</li><li>No illegal, hateful or misleading content, no impersonation of
real people, no spam.</li><li>Free accounts have monthly limits; we may change plans, limits or the service.</li>
<li>We may suspend accounts that break these rules.</li></ul>"""
PRIVACY = """<p>We keep your email address, a scrambled form of your password (never the password itself), what you ask us
to make, the files you upload and the videos we make for you. Your text is sent to Anthropic's Claude to write the
scripts. Videos are kept for your plan's period and then deleted; working files after about a week. You can delete
your account and everything in it from the Account page at any time.</p>"""


def make_handler(store: Store, worker: Worker, cfg_fn=_cfg, root: Path = ROOT):
    logins, signups = Limiter(10, 900), Limiter(5, 86400)

    class Handler(BaseHTTPRequestHandler):
        server_version = "AlfaStudio"
        sys_version = ""

        def log_message(self, *a):  # quiet
            pass

        # -- helpers
        def _ip(self) -> str:
            ip = self.client_address[0]
            fwd = self.headers.get("X-Forwarded-For", "")
            if ip in ("127.0.0.1", "::1") and fwd:  # from tailscale serve / funnel on this PC
                return fwd.split(",")[0].strip()
            return ip

        def _token(self) -> str | None:
            c = SimpleCookie()
            try:
                c.load(self.headers.get("Cookie", ""))
            except Exception:  # noqa: BLE001 - a broken cookie header = not signed in
                return None
            return c[COOKIE].value if COOKIE in c else None

        def _user(self) -> dict | None:
            return store.session_user(self._token())

        def _head(self, code: int, ctype: str, length: int | None = None, extra: dict | None = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            if length is not None:
                self.send_header("Content-Length", str(length))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                             "script-src 'self' 'unsafe-inline'; img-src 'self' data:; media-src 'self'; frame-ancestors 'none'")  # fmt: skip
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()

        def _json(self, code: int, data, cookie: str | None = None) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            extra = {"Set-Cookie": cookie} if cookie else None
            self._head(code, "application/json; charset=utf-8", len(body), extra)
            self.wfile.write(body)

        def _html(self, html: str) -> None:
            body = html.encode("utf-8")
            self._head(200, "text/html; charset=utf-8", len(body))
            self.wfile.write(body)

        def _cookie(self, token: str | None) -> str:
            if not token:
                return f"{COOKIE}=; Max-Age=0; Path=/; HttpOnly; Secure; SameSite=Lax"
            return f"{COOKIE}={token}; Max-Age={30 * 86400}; Path=/; HttpOnly; Secure; SameSite=Lax"

        # -- GET
        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            u = urlparse(self.path)
            path, q = u.path, parse_qs(u.query)
            cfg = cfg_fn()
            if path in ("/", "/index.html"):
                return self._html(UI.read_text(encoding="utf-8"))
            if path in BRAND:  # OWNER 2026-12-09: the Alfa Analytics logo (assets/brand, from the owner's Downloads)
                body = (BRAND_DIR / BRAND[path]).read_bytes()
                self._head(200, "image/svg+xml", len(body), {"Cache-Control": "public, max-age=86400"})
                return self.wfile.write(body)
            if path == "/terms":
                return self._html(DRAFT_PAGE.format(title="Terms of use", body=TERMS))
            if path == "/privacy":
                return self._html(DRAFT_PAGE.format(title="Privacy", body=PRIVACY))
            if path == "/api/plans":
                return self._json(200, {"plans": plans.table(cfg), "kinds": {k: {"name": v[0], "about": v[1]} for k, v in plans.KINDS.items()},
                                        "signups_open": cfg.customers.signups_open})  # fmt: skip
            user = self._user()
            if path == "/api/me":
                if not user:
                    return self._json(401, {"error": "not signed in"})
                p = plans.plan(cfg, user["plan"])
                used = store.used_this_month(user["id"])
                return self._json(200, {"email": user["email"], "plan": user["plan"], "plan_label": p.label, "used": used,
                                        "limit": p.videos_per_month, "left": plans.videos_left(cfg, user["plan"], used),
                                        "kinds": p.kinds, "open": worker.is_open(cfg), "paused": worker.paused()})  # fmt: skip
            if not user:
                return self._json(401, {"error": "sign in first"})
            if path == "/api/jobs":
                return self._json(200, {"jobs": [job_view(store, j, cfg) for j in store.jobs_of(user["id"]) if j["status"] != "deleted"]})
            if path == "/api/news":
                from pipeline import news

                topics = (news.load(root) or {}).get("topics") or []
                return self._json(200, {"topics": [{"i": i, "title": t.get("title", ""), "idea": t.get("idea", "")} for i, t in enumerate(topics)]})
            if m := re.fullmatch(r"/video/(\d+)", path):
                j = store.job(int(m.group(1)), user["id"])  # only the user's own job
                f = root / j["video"] if j and j.get("video") and j["status"] == "done" else None
                if not f or not f.exists():
                    return self._json(404, {"error": "no such video"})
                return self._file(f, f"alfa-studio-{j['id']}.mp4", "dl" in q)
            self._json(404, {"error": "not found"})

        def _file(self, f: Path, name: str, download: bool) -> None:
            from pipeline.app import parse_range

            size = f.stat().st_size
            rng = parse_range(self.headers.get("Range"), size)
            extra = {"Accept-Ranges": "bytes"}
            if download:
                extra["Content-Disposition"] = f'attachment; filename="{name}"'
            if rng:
                a, b = rng
                extra["Content-Range"] = f"bytes {a}-{b}/{size}"
                self._head(206, "video/mp4", b - a + 1, extra)
            else:
                a, b = 0, size - 1
                self._head(200, "video/mp4", size, extra)
            if self.command == "HEAD":
                return
            with f.open("rb") as fh:
                fh.seek(a)
                left = b - a + 1
                try:
                    while left > 0:
                        chunk = fh.read(min(1 << 20, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
                except (ConnectionError, OSError):
                    pass

        # -- POST
        def do_POST(self):
            path = urlparse(self.path).path
            cfg = cfg_fn()
            if not (self.headers.get("Content-Type", "").split(";")[0].strip() == "application/json"):
                return self._json(415, {"error": "send JSON"})
            origin = urlparse(self.headers.get("Origin", "")).hostname
            host = (self.headers.get("Host", "").rsplit(":", 1)[0] or "").strip("[]")
            if not origin or origin != host:  # only this site's own page may post (a cookie-based form from elsewhere can't)
                return self._json(403, {"error": "refused"})
            cap = (cfg.customers.max_upload_mb * MAX_FILES * 4 // 3 + 2) * 1024 * 1024 if path == "/api/make" else 64 * 1024
            n = int(self.headers.get("Content-Length") or 0)
            if n > cap:
                return self._json(413, {"error": "too big"})
            try:
                data = json.loads(self.rfile.read(n) or b"{}")
                if not isinstance(data, dict):
                    raise ValueError
            except ValueError:
                return self._json(400, {"error": "bad request"})
            try:
                self._post(path, data, cfg)
            except AccountError as e:
                self._json(400, {"error": str(e)})

        def _post(self, path: str, data: dict, cfg) -> None:
            ip = self._ip()
            if path == "/api/signup":
                if not cfg.customers.signups_open:
                    return self._json(403, {"error": "sign-ups are closed right now"})
                if data.get("agree") is not True:
                    return self._json(400, {"error": "please agree to the Terms first"})
                if not signups.ok(ip):
                    return self._json(429, {"error": "too many sign-ups from here today: try again tomorrow"})
                user = store.create_user(str(data.get("email", "")), str(data.get("password", "")), max_users=cfg.customers.max_users)
                return self._json(200, {"ok": True, "email": user["email"]}, self._cookie(store.new_session(user["id"])))
            if path == "/api/login":
                email = str(data.get("email", "")).strip().lower()[:254]
                if not logins.ok(f"{ip}|{email}"):
                    return self._json(429, {"error": "too many tries: wait 15 minutes"})
                user = store.verify(email, str(data.get("password", "")))
                if not user:
                    return self._json(401, {"error": "wrong email or password"})
                return self._json(200, {"ok": True, "email": user["email"]}, self._cookie(store.new_session(user["id"])))
            if path == "/api/logout":
                store.end_session(self._token())
                return self._json(200, {"ok": True}, self._cookie(None))
            user = self._user()
            if not user:
                return self._json(401, {"error": "sign in first"})
            if path == "/api/password":
                if not store.verify(user["email"], str(data.get("old", ""))):
                    return self._json(401, {"error": "your current password is wrong"})
                store.set_password(user["id"], str(data.get("new", "")))
                return self._json(200, {"ok": True}, self._cookie(store.new_session(user["id"])))
            if path == "/api/account/delete":
                if not store.verify(user["email"], str(data.get("password", ""))):
                    return self._json(401, {"error": "your password is wrong"})
                for j in store.jobs_of(user["id"]):
                    if j["status"] in ("queued", "running"):
                        worker.cancel(j["id"], user["id"])
                store.delete_user(user["id"])
                shutil.rmtree(user_dir(root, user["id"]), ignore_errors=True)
                return self._json(200, {"ok": True}, self._cookie(None))
            if path == "/api/make":
                return self._make(user, data, cfg)
            if path in ("/api/jobs/cancel", "/api/jobs/delete"):
                try:
                    jid = int(data.get("id"))
                except (TypeError, ValueError):
                    return self._json(400, {"error": "which video?"})
                j = store.job(jid, user["id"])
                if not j:
                    return self._json(404, {"error": "no such video"})
                if path.endswith("cancel"):
                    return self._json(200 if worker.cancel(jid, user["id"]) else 409, {"ok": True})
                if j["status"] in ("queued", "running"):
                    return self._json(409, {"error": "cancel it first"})
                if j.get("video"):
                    (root / j["video"]).unlink(missing_ok=True)
                if j["status"] in ("done", "expired"):  # still counts for the month (deleting gives no credit back)
                    store.update_job(jid, status="deleted", video=None)
                else:
                    store.delete_job(jid)
                return self._json(200, {"ok": True})
            self._json(404, {"error": "not found"})

        def _make(self, user: dict, data: dict, cfg) -> None:
            kind = str(data.get("kind", ""))
            if kind not in plans.KINDS:
                return self._json(400, {"error": "pick what to make"})
            plan = plans.plan(cfg, user["plan"])
            if kind not in plan.kinds:
                return self._json(403, {"error": f"{plans.KINDS[kind][0]} is part of Premium"})
            params, files = {}, []
            if kind == "topic":
                topic = re.sub(r"\s+", " ", str(data.get("topic", ""))).strip()
                if not 3 <= len(topic) <= 80:
                    return self._json(400, {"error": "write the topic in 3 to 80 characters"})
                params = {"topic": topic, "level": data.get("level") if data.get("level") in LEVELS else "beginner",
                          "notes": str(data.get("notes", ""))[:2000]}  # fmt: skip
                title = topic
            elif kind == "news":
                from pipeline import news

                topics = (news.load(root) or {}).get("topics") or []
                try:
                    t = topics[int(data.get("index"))]
                except (TypeError, ValueError, IndexError):
                    return self._json(400, {"error": "that news story is gone: pick again"})
                params = {"title": t["title"], "links": [s["url"] for s in t.get("sources", [])][:10],
                          "summary": news.news_summary(t), "prompt": (str(data.get("prompt") or "") or t.get("prompt", ""))[:3000]}  # fmt: skip
                title = t["title"]
            elif kind == "podcast":
                from pipeline.app import youtube_url

                url = str(data.get("url", "")).strip()[:300]
                if not youtube_url(url):
                    return self._json(400, {"error": "paste a YouTube link (https://www.youtube.com/watch?v=... or https://youtu.be/...)"})
                params, title = {"url": url}, f"Podcast short ({youtube_url(url)})"
            else:  # project
                name = re.sub(r"\s+", " ", str(data.get("name", ""))).strip()
                if not 3 <= len(name) <= 80:
                    return self._json(400, {"error": "give the project a name (3 to 80 characters)"})
                links = [x.strip() for x in data.get("links") or [] if isinstance(x, str) and re.match(r"^https?://\S+$", x.strip())][:5]
                notes = str(data.get("notes", ""))[:5000]
                for f in (data.get("files") or [])[: MAX_FILES + 1]:
                    fname = Path(str((f or {}).get("name", ""))).name
                    if Path(fname).suffix.lower() not in UPLOAD_TYPES:
                        return self._json(400, {"error": f"{fname or 'a file'}: only PDF, Word, Markdown, text and pictures"})
                    try:
                        raw = base64.b64decode(str(f.get("data", "")), validate=True)
                    except ValueError:
                        return self._json(400, {"error": f"{fname}: could not read it"})
                    if len(raw) > cfg.customers.max_upload_mb * 1024 * 1024:
                        return self._json(400, {"error": f"{fname}: bigger than {cfg.customers.max_upload_mb} MB"})
                    files.append((fname, raw))
                if len(files) > MAX_FILES:
                    return self._json(400, {"error": f"at most {MAX_FILES} files"})
                if not (notes.strip() or links or files):
                    return self._json(400, {"error": "add some notes, a link or a file about the project"})
                params, title = {"name": name, "links": links, "notes": notes}, name
            job = store.add_job(user["id"], kind, title, params, user["plan"], plan.priority, limit=plan.videos_per_month)
            if files:
                up = user_dir(root, user["id"]) / "uploads" / f"job{job['id']}"
                try:
                    up.mkdir(parents=True, exist_ok=True)
                    for fname, raw in files:
                        (up / fname).write_bytes(raw)
                except OSError:
                    store.delete_job(job["id"])
                    return self._json(500, {"error": "could not save your files"})
            self._json(200, {"ok": True, "job": job_view(store, store.job(job["id"]), cfg)})

    return Handler


_LIVE: dict = {}  # the running site's worker (set by start), for the owner's overview


def overview(root: Path = ROOT) -> dict:
    """The owner's view of the customer site (GET /api/customers on 8765, and `python -m pipeline customers list`)."""
    store = Store(root / DB_PATH) if root != ROOT else Store()
    users = store.users()
    w: Worker | None = _LIVE.get("worker")
    jobs = sorted(store.all_jobs(), key=lambda j: -j["id"])
    return {
        "users": len(users), "by_plan": {p: sum(1 for u in users if u["plan"] == p) for p in sorted({u["plan"] for u in users})},
        "queue": store.queue(), "running": w.current["job"]["id"] if w and w.current else None,
        "waiting_for": w.waiting_for if w else "the customer site is not running", "paused": store.get("paused") == "1",
        "open": w.is_open() if w else None, "cost_usd": round(sum(j["cost_usd"] or 0 for j in jobs), 2),
        "recent": [{k: j[k] for k in ("id", "user_id", "kind", "title", "plan", "status", "created", "finished", "error", "cost_usd")} for j in jobs[:30]],
    }  # fmt: skip


def _start_when_ready(studio, cfg, wait_s: float = 15, tries: int = 0) -> None:
    """Retries start() until the database answers (tries=0: forever), so the site comes back on its own after a reboot."""
    n = 0
    while not tries or n < tries:
        n += 1
        time.sleep(wait_s)
        try:
            Store()
        except Exception:  # noqa: BLE001 - still down: try again
            continue
        start(studio=studio, cfg=cfg)
        print("customer site started (database is up)", flush=True)
        return


def start(studio=None, cfg=None) -> tuple[ThreadingHTTPServer, Worker] | None:
    """Started by app.serve next to the gallery: the customer site + its queue worker (daemon threads)."""
    cfg = cfg or _cfg()
    if not cfg.customers.enabled:
        return None
    try:
        store = Store()
    except Exception as e:  # noqa: BLE001 - OWNER 2026-12-10: after a reboot the app starts before Docker (Postgres)
        print(f"customer site waiting for its database: {e!r}", flush=True)
        threading.Thread(target=_start_when_ready, args=(studio, cfg), daemon=True).start()
        return None
    worker = Worker(store, studio=studio)
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", cfg.customers.port), make_handler(store, worker))
    except OSError:
        return None
    srv.daemon_threads = True
    _LIVE["worker"] = worker
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    threading.Thread(target=worker.run_forever, daemon=True).start()
    return srv, worker
