"""The customer site (OWNER 2026-12-09): accounts, Free / Premium, the queue worker, and that customers can't see each
other's videos or reach the owner's app. No real Claude, GPU, ffmpeg or pipeline run."""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from pipeline import ROOT, accounts, customer_app, plans
from pipeline.accounts import AccountError, Store
from pipeline.config import load_config


# OWNER 2026-12-10: the live site keeps its accounts in Postgres (schema alfa_studio). Every test here also runs against
# Postgres when CUSTOMER_TEST_DATABASE_URL points at a THROWAWAY schema (its tables are emptied); otherwise SQLite only.
PG_TEST = os.environ.get("CUSTOMER_TEST_DATABASE_URL", "")


@pytest.fixture(params=["sqlite", "postgres"])
def world(request, tmp_path):
    shutil.copy(ROOT / "config.yaml", tmp_path / "config.yaml")
    cfg = load_config(tmp_path / "config.yaml")
    if request.param == "postgres":
        if not PG_TEST:
            pytest.skip("CUSTOMER_TEST_DATABASE_URL is not set")
        assert "schema=" in PG_TEST and "schema=alfa_studio&" not in PG_TEST + "&", "use a throwaway schema, never the live one"
        store = Store(url=PG_TEST)
        with store._db() as db:
            db.execute("truncate users, sessions, jobs, kv restart identity")
    else:
        store = Store(tmp_path / "accounts.db")
    return tmp_path, cfg, store


class FakeProc:
    def __init__(self, rc=0):
        self.rc, self.pid = rc, 4242

    def poll(self):
        return self.rc


def fake_popen(root: Path, rc=0, make=True):
    calls = []

    def popen(cmd, cwd, env, stdout, stderr, creationflags):
        calls.append({"cmd": cmd, "env": env})
        cfgfile = Path(cmd[cmd.index("--config") + 1])
        runs = root / load_config(cfgfile).runs_dir
        run = cmd[cmd.index("--video") + 1] if "--video" in cmd else "dQw4w9WgXcQ"
        if make:
            (runs / run / "out").mkdir(parents=True, exist_ok=True)
            (runs / run / "out" / "s01.mp4").write_bytes(b"video")
        return FakeProc(rc)

    return popen, calls


def worker(world, **kw):
    root, cfg, store = world
    popen, calls = fake_popen(root, **{k: kw.pop(k) for k in ("rc", "make") if k in kw})
    finished = []

    def finish(src, dest, plan):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(src.read_bytes())
        finished.append(plan)

    w = customer_app.Worker(store, lambda: cfg, root=root, busy_fn=kw.pop("busy_fn", lambda: False), popen=popen, finish=finish,
                            key_fn=kw.pop("key_fn", lambda: "sk-test"), kill=lambda p: None, **kw)  # fmt: skip
    return w, calls, finished


# ------------------------------------------------------------------------------------------------- accounts


def test_passwords_are_hashed_and_checked(world):
    _, _, store = world
    u = store.create_user("Ann@Example.com", "a long password")
    assert u["email"] == "ann@example.com" and u["plan"] == "free"
    with store._db() as db:
        h = db.execute("select pw_hash from users").fetchone()["pw_hash"]
    assert h.startswith("scrypt$") and "a long password" not in h
    assert store.verify("ANN@example.com", "a long password")["id"] == u["id"]
    assert store.verify("ann@example.com", "wrong password!") is None and store.verify("nobody@example.com", "a long password") is None


def test_signup_rules(world):
    _, _, store = world
    with pytest.raises(AccountError, match="10 characters"):
        store.create_user("b@example.com", "short")
    with pytest.raises(AccountError, match="email"):
        store.create_user("not-an-email", "a long password")
    store.create_user("b@example.com", "a long password", max_users=2)
    with pytest.raises(AccountError, match="already"):
        store.create_user("B@example.com", "a long password", max_users=2)
    store.create_user("c@example.com", "a long password", max_users=2)
    with pytest.raises(AccountError, match="full"):
        store.create_user("d@example.com", "a long password", max_users=2)


def test_sessions_expire_and_end_and_a_disabled_user_is_out(world):
    _, _, store = world
    u = store.create_user("e@example.com", "a long password")
    t = store.new_session(u["id"])
    assert store.session_user(t)["id"] == u["id"] and store.session_user("made-up") is None
    store.end_session(t)
    assert store.session_user(t) is None
    old = store.new_session(u["id"], days=-1)
    assert store.session_user(old) is None
    t2 = store.new_session(u["id"])
    store.set_disabled(u["id"], True)
    assert store.session_user(t2) is None and store.verify("e@example.com", "a long password") is None


def test_quota_counts_the_month_and_failed_or_cancelled_videos_come_back(world):
    _, _, store = world
    u = store.create_user("f@example.com", "a long password")
    jobs = [store.add_job(u["id"], "topic", f"T{i}", {}, "free", 1, limit=3) for i in range(3)]
    with pytest.raises(AccountError, match="all 3 videos"):
        store.add_job(u["id"], "topic", "T4", {}, "free", 1, limit=3)
    store.update_job(jobs[0]["id"], status="failed")
    assert store.used_this_month(u["id"]) == 2
    store.update_job(jobs[1]["id"], status="done")
    store.update_job(jobs[1]["id"], status="deleted")  # deleting a made video gives no credit back
    assert store.used_this_month(u["id"]) == 2
    assert accounts.month_start(time.time()) <= time.time()


def test_the_queue_is_oldest_first_for_both_plans(world):
    """OWNER 2026-12-10: "remove the premium queue priority"."""
    _, _, store = world
    from pipeline.config import Config

    plans_cfg = Config().customers.plans
    assert plans_cfg["free"].priority == plans_cfg["premium"].priority
    a = store.create_user("g@example.com", "a long password")
    b = store.create_user("h@example.com", "a long password", plan="premium")
    j1 = store.add_job(a["id"], "topic", "free one", {}, "free", plans_cfg["free"].priority, limit=3)
    j2 = store.add_job(b["id"], "topic", "premium one", {}, "premium", plans_cfg["premium"].priority, limit=40)
    assert [j["id"] for j in store.queue()] == [j1["id"], j2["id"]] and store.position(j2["id"]) == 2


# ------------------------------------------------------------------------------------------------- plans


def test_plans_free_and_premium(world):
    _, cfg, _ = world
    assert plans.allowed(cfg, "free", "topic") and plans.allowed(cfg, "free", "news")
    assert not plans.allowed(cfg, "free", "podcast") and not plans.allowed(cfg, "free", "project")
    assert plans.allowed(cfg, "premium", "podcast") and plans.allowed(cfg, "premium", "project")
    t = {p["key"]: p for p in plans.table(cfg)}
    assert t["premium"]["coming_soon"] and not t["free"]["coming_soon"]
    assert any("Made with Alfa Studio" in line for line in t["free"]["lines"]) and "40 videos a month" in t["premium"]["lines"]


def test_a_job_config_is_the_customers_own(world):
    root, cfg, _ = world
    f = customer_app.job_config(root, 7, 3, plans.plan(cfg, "free"))
    c = load_config(f)
    assert c.runs_dir == "runs_customers/u7" and c.select.shorts_per_video == 1 and c.house.pictures == "claude"
    c2 = load_config(customer_app.job_config(root, 7, 4, plans.plan(cfg, "premium")))
    assert c2.house.pictures == load_config(root / "config.yaml").house.pictures


# ------------------------------------------------------------------------------------------------- the worker


def test_the_worker_makes_a_free_topic_video_without_gpu_pictures(world):
    root, cfg, store = world
    u = store.create_user("i@example.com", "a long password")
    j = store.add_job(u["id"], "topic", "Vector search", {"topic": "Vector search", "level": "beginner", "notes": ""}, "free", 1, limit=3)
    w, calls, finished = worker(world)
    w.tick()
    run = store.job(j["id"])
    assert run["status"] == "running" and run["run_id"].startswith("pj")
    info = json.loads((root / "runs_customers" / f"u{u['id']}" / run["run_id"] / "project.json").read_text(encoding="utf-8"))
    assert info["kind"] == "lesson" and info["pictures"] == "claude"
    assert calls[0]["env"]["ANTHROPIC_API_KEY"] == "sk-test" and "runs_app" not in " ".join(calls[0]["cmd"])
    w.tick()
    done = store.job(j["id"])
    assert done["status"] == "done" and done["video"] == f"runs_customers/u{u['id']}/videos/job{j['id']}.mp4"
    assert (root / done["video"]).read_bytes() == b"video" and finished[0].watermark and finished[0].quality == "720p"


def test_the_worker_waits_for_the_owner_and_for_the_key(world):
    root, cfg, store = world
    u = store.create_user("j@example.com", "a long password")
    j = store.add_job(u["id"], "topic", "X", {"topic": "Topic X"}, "free", 1, limit=3)
    w, calls, _ = worker(world, busy_fn=lambda: True)
    w.tick()
    assert not calls and store.job(j["id"])["status"] == "queued" and "pipeline run" in w.waiting_for
    w2, calls2, _ = worker(world, key_fn=lambda: "")
    w2.tick()
    assert not calls2 and store.job(j["id"])["note"] == customer_app.OPENS_SOON
    store.put("paused", "1")
    w3, calls3, _ = worker(world)
    w3.tick()
    assert not calls3 and w3.waiting_for == "paused by the owner"


def test_a_failed_job_gives_the_credit_back(world):
    _, _, store = world
    u = store.create_user("k@example.com", "a long password")
    j = store.add_job(u["id"], "topic", "X", {"topic": "Topic X"}, "free", 1, limit=3)
    w, _, _ = worker(world, rc=1, make=False)
    w.tick()
    w.tick()
    assert store.job(j["id"])["status"] == "failed" and "credit is back" in store.job(j["id"])["error"]
    assert store.used_this_month(u["id"]) == 0


def test_cleanup_expires_old_videos(world):
    root, cfg, store = world
    u = store.create_user("l@example.com", "a long password")
    j = store.add_job(u["id"], "topic", "X", {"topic": "Topic X"}, "free", 1, limit=3)
    v = root / "runs_customers" / f"u{u['id']}" / "videos" / f"job{j['id']}.mp4"
    v.parent.mkdir(parents=True)
    v.write_bytes(b"v")
    store.update_job(j["id"], status="done", finished=time.time() - 31 * 86400, video=v.relative_to(root).as_posix())
    w, _, _ = worker(world)
    w.cleanup()
    assert store.job(j["id"])["status"] == "expired" and not v.exists()


# ------------------------------------------------------------------------------------------------- the web side


@pytest.fixture
def site(world):
    root, cfg, store = world
    w, calls, _ = worker(world)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), customer_app.make_handler(store, w, cfg_fn=lambda: cfg, root=root))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield base, store, w, root
    srv.shutdown()


def call(base, path, body=None, cookie=None, origin=True):
    h = {}
    if cookie:
        h["Cookie"] = cookie
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
        if origin:
            h["Origin"] = base
    req = urllib.request.Request(base + path, data=data, headers=h, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"{}") if "json" in r.headers.get("Content-Type", "") else r.read(), r.headers
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}"), e.headers


def signup(base, email):
    code, d, h = call(base, "/api/signup", {"email": email, "password": "a long password", "agree": True})
    assert code == 200, d
    sc = h["Set-Cookie"]
    assert "HttpOnly" in sc and "Secure" in sc and "SameSite=Lax" in sc
    return sc.split(";")[0]


def test_sign_up_log_in_and_the_plans_page(site):
    base, store, _, _ = site
    assert call(base, "/api/me")[0] == 401
    code, d, _ = call(base, "/api/plans")
    assert code == 200 and {p["key"] for p in d["plans"]} == {"free", "premium"}
    assert call(base, "/api/signup", {"email": "m@example.com", "password": "a long password"})[0] == 400  # no "agree"
    c = signup(base, "m@example.com")
    code, me, _ = call(base, "/api/me", cookie=c)
    assert code == 200 and me["plan"] == "free" and me["left"] == 3 and me["kinds"] == ["topic", "news"]
    assert call(base, "/api/login", {"email": "m@example.com", "password": "wrong password"})[0] == 401
    assert call(base, "/api/login", {"email": "m@example.com", "password": "a long password"})[0] == 200
    code, page, _ = call(base, "/")
    assert code == 200 and b"Alfa" in page and b'src="brand/logo.svg"' in page
    for logo in ("/brand/logo.svg", "/brand/mark.svg", "/favicon.svg"):
        code, svg, h = call(base, logo)
        assert code == 200 and h["Content-Type"] == "image/svg+xml" and svg.startswith(b"<svg") and b"<script" not in svg


def test_posts_need_this_sites_origin(site):
    base, *_ = site
    assert call(base, "/api/signup", {"email": "n@example.com", "password": "a long password", "agree": True}, origin=False)[0] == 403
    req = urllib.request.Request(base + "/api/login", data=b"{}", headers={"Content-Type": "application/json", "Origin": "https://evil.example"}, method="POST")
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req, timeout=10)
    assert e.value.code == 403


def test_free_cant_make_premium_kinds_and_videos_are_private(site):
    base, store, w, root = site
    a, b = signup(base, "o@example.com"), signup(base, "p@example.com")
    code, d, _ = call(base, "/api/make", {"kind": "podcast", "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"}, cookie=a)
    assert code == 403 and "Premium" in d["error"]
    code, d, _ = call(base, "/api/make", {"kind": "topic", "topic": "How caching works"}, cookie=a)
    assert code == 200 and d["job"]["status"] == "queued" and d["job"]["position"] == 1
    jid = d["job"]["id"]
    w.tick()
    w.tick()
    assert store.job(jid)["status"] == "done"
    assert call(base, f"/video/{jid}", cookie=a)[0] == 200
    assert call(base, f"/video/{jid}", cookie=b)[0] == 404  # another customer's video
    assert call(base, f"/video/{jid}")[0] == 401
    assert call(base, "/api/jobs/delete", {"id": jid}, cookie=b)[0] == 404
    _, jobs, _ = call(base, "/api/jobs", cookie=b)
    assert jobs["jobs"] == []


def test_premium_can_make_a_podcast_short(site):
    base, store, w, _ = site
    c = signup(base, "q@example.com")
    store.set_plan(store.user_by_email("q@example.com")["id"], "premium")
    code, d, _ = call(base, "/api/make", {"kind": "podcast", "url": "https://youtu.be/dQw4w9WgXcQ"}, cookie=c)
    assert code == 200
    w.tick()
    assert store.job(d["job"]["id"])["run_id"] == "dQw4w9WgXcQ"


def test_delete_account_removes_everything(site):
    base, store, _, root = site
    c = signup(base, "r@example.com")
    uid = store.user_by_email("r@example.com")["id"]
    call(base, "/api/make", {"kind": "topic", "topic": "How caching works"}, cookie=c)
    (root / "runs_customers" / f"u{uid}").mkdir(parents=True, exist_ok=True)
    assert call(base, "/api/account/delete", {"password": "wrong password!"}, cookie=c)[0] == 401
    assert call(base, "/api/account/delete", {"password": "a long password"}, cookie=c)[0] == 200
    assert store.user_by_email("r@example.com") is None and not (root / "runs_customers" / f"u{uid}").exists()
    assert call(base, "/api/me", cookie=c)[0] == 401


def test_the_customer_site_never_forwards_to_the_owners_app():
    src = (ROOT / "pipeline" / "customer_app.py").read_text(encoding="utf-8")
    assert "8765" not in src.replace("127.0.0.1:8765", "") or "HTTPConnection" not in src
    assert "HTTPConnection" not in src and "runs_app/approvals" not in src and "APPROVED_DIR" not in src


def test_the_live_store_is_postgres_when_the_url_is_set(monkeypatch, tmp_path):
    monkeypatch.setenv(accounts.URL_ENV, "")
    monkeypatch.setattr(accounts, "ROOT", tmp_path)
    assert Store().kind == "sqlite"
    with pytest.raises(ValueError, match="postgresql://"):
        Store(url="mysql://x@y/z")
    assert accounts.where("postgresql://alfa_studio:secret@127.0.0.1:5432/postgres") == \
        "PostgreSQL alfa_studio@127.0.0.1:5432/postgres schema alfa_studio"  # never the password


def test_after_a_reboot_the_site_waits_for_its_database(monkeypatch):
    """OWNER 2026-12-10 ("accessible ... even when the system reboots"): the app starts before Docker, so Postgres is down
    at first; the customer site must retry on its own instead of staying off until the next restart."""
    tries, started = [], []

    def flaky_store():
        tries.append(1)
        if len(tries) < 3:
            raise ConnectionError("port 5432 not answering yet")
        return object()

    monkeypatch.setattr(customer_app, "Store", flaky_store)
    monkeypatch.setattr(customer_app.time, "sleep", lambda s: None)
    monkeypatch.setattr(customer_app.threading, "Thread", lambda target, args, daemon: type("T", (), {"start": lambda self: target(*args)})())
    real_start = customer_app.start
    monkeypatch.setattr(customer_app, "start", lambda studio=None, cfg=None: started.append(cfg) if len(tries) >= 3 else real_start(studio, cfg))
    cfg = load_config(ROOT / "config.yaml")
    assert real_start(None, cfg) is None  # database down: returns at once, keeps trying in the background
    assert started == [cfg] and len(tries) == 3
