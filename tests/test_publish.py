"""The Today tab (pipeline/publish.py). OWNER 2026-12-09: the owner posts by hand; the tab lists what to post and
"Mark posted" stops a video being posted twice. No real browser, no real Claude."""

from __future__ import annotations

import json
import threading
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import pytest

from pipeline import approvals, publish, social, youtube

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
LESSON = "How RAG lets AI read your documents - s01 (pjcd6cf51f0).mp4"
CAPS = {"linkedin": {"text": "Hook.\n\nTakeaway.\n\n#a #b #c", "title": None, "limit": 3000},
        "youtube": {"text": "What RAG does.\n#AI #RAG #Shorts", "title": "How RAG lets AI read your documents", "limit": 5000},
        "x": {"text": "One plain point. #ai", "title": None, "limit": 280}}  # fmt: skip


def captions(iid):
    return {"platforms": [{"platform": p, "label": social.PLATFORMS[p]["label"], **c} for p, c in CAPS.items()]}


@pytest.fixture(autouse=True)
def _no_real_copies(monkeypatch):
    """today() asks for each video's phone-fit copy: never let the background worker render a real one here."""
    from pipeline import vertical

    monkeypatch.setattr(vertical, "later", lambda *a, **k: True)


@pytest.fixture
def world(tmp_path, cfg):
    d = tmp_path / "runs_app" / "pjcd6cf51f0"
    (d / "out").mkdir(parents=True)
    (d / "project.json").write_text(json.dumps({"name": "RAG", "kind": "lesson"}))
    man = {"video_id": "pjcd6cf51f0", "title": "How RAG lets AI read your documents", "shorts": [{"short_id": "s01", "file": "s01.mp4",
           "title": "How RAG lets AI read your documents", "caption": "c", "hashtags": ["#ai"], "duration_s": 60.0, "script_text": "x"}]}  # fmt: skip
    (d / "out" / "manifest.json").write_text(json.dumps(man))
    desk = tmp_path / "Desktop"
    (desk / "Educational Shorts").mkdir(parents=True)
    (desk / "Educational Shorts" / LESSON).write_bytes(b"MP4")
    iid = approvals.item_id("educational", LESSON)
    approvals.review(cfg, iid, "approved", root=tmp_path, desktop=desk)
    store = approvals._load(tmp_path)
    at = lambda h: social.labels(NOW + timedelta(hours=h))  # noqa: E731
    store[iid]["calendar"] = {"state": "added", "platforms": {"linkedin": {"postiz": "p1", "when": at(3)},  # today
                                                              "youtube": {"postiz": "p2", "when": at(-50)},  # late
                                                              "x": {"postiz": "p3", "when": at(26)}}}  # tomorrow  # fmt: skip
    approvals._save(tmp_path, store)
    return tmp_path, desk, iid


def today(cfg, world):
    root, desk, _ = world
    return publish.today(cfg, root=root, desktop=desk, now=NOW, captions=captions)["groups"]


def test_today_lists_late_today_and_tomorrow_per_platform(cfg, world):
    g = today(cfg, world)
    assert [r["platform"] for r in g["late"]] == ["youtube"] and [r["platform"] for r in g["today"]] == ["linkedin"]
    assert [r["platform"] for r in g["tomorrow"]] == ["x"] and g["done"] == []
    li = g["today"][0]
    assert li["text"] == CAPS["linkedin"]["text"] and li["compose"].startswith("https://www.linkedin.com/")
    assert g["late"][0]["post_title"] == CAPS["youtube"]["title"]
    assert {s["platform"]: s["posted"] for s in li["status"]} == {"linkedin": False, "youtube": False, "x": False}


def test_mark_posted_moves_it_to_posted_today_shows_it_everywhere_and_undo_brings_it_back(cfg, world):
    """OWNER 2026-12-09: "an option for posted so that I don't post the video twice, and it tells me posting is done"."""
    root, desk, iid = world
    approvals.set_posted(cfg, iid, "linkedin", True, root=root, desktop=desk, now=NOW)
    g = today(cfg, world)
    assert [r["platform"] for r in g["done"]] == ["linkedin"] and g["today"] == []  # no longer offered
    for r in g["late"] + g["tomorrow"] + g["done"]:  # every row of that video says LinkedIn is done
        assert {s["platform"]: s["posted"] for s in r["status"]} == {"linkedin": True, "youtube": False, "x": False}
    approvals.set_posted(cfg, iid, "linkedin", False, root=root, desktop=desk, now=NOW)  # "Undo, not posted"
    g = today(cfg, world)
    assert [r["platform"] for r in g["today"]] == ["linkedin"] and g["done"] == []


def test_posted_on_an_earlier_day_is_not_listed_again(cfg, world):
    root, desk, iid = world
    approvals.set_posted(cfg, iid, "youtube", True, root=root, desktop=desk, now=NOW - timedelta(days=2))
    g = today(cfg, world)
    assert all(r["platform"] != "youtube" for k in g for r in g[k])


@pytest.mark.parametrize("status", ["waiting", "fixed", "changes", "rejected"])
def test_today_shows_only_approved_videos(cfg, world, status):
    """OWNER 2026-12-09: the Today tab lists approved videos only (its calendar times stay, it just is not shown)."""
    root, desk, iid = world
    approvals.review(cfg, iid, status, "Look again." if status in ("changes", "rejected") else "", root=root, desktop=desk)
    g = today(cfg, world)
    assert all(g[k] == [] for k in ("late", "today", "tomorrow", "done"))


def test_nothing_posts_by_itself_only_one_click_youtube_and_facebook():
    """OWNER 2026-12-09: "remove the automated posting, I will post them myself"; YouTube came back through its
    official API, on a click."""
    from pathlib import Path

    from pipeline import ROOT

    assert not hasattr(publish, "start") and not hasattr(publish, "sign_in")
    app = (ROOT / "pipeline" / "app.py").read_text(encoding="utf-8") + Path(ROOT / "pipeline" / "app_ui.html").read_text(encoding="utf-8")
    for gone in ("/api/today/publish", "/api/today/signin", "publish_browser", "Post now", "Post all", "post_all"):
        assert gone not in app, gone


def test_post_on_youtube_uploads_marks_posted_with_the_link_and_never_twice(cfg, world):
    root, desk, iid = world
    seen = []

    def upload(video, title, text, **kw):
        seen.append((video.name, title, text, kw["tags"], kw["privacy"]))
        return {"id": "XYZ", "url": "https://youtube.com/shorts/XYZ", "privacy": "private"}

    out = publish.post_youtube(cfg, iid, root=root, desktop=desk, captions=captions, upload=upload)
    assert seen == [(LESSON, CAPS["youtube"]["title"], CAPS["youtube"]["text"], ["AI", "RAG", "Shorts"], "public")]
    assert out["url"] == "https://youtube.com/shorts/XYZ" and "private" in out["note"]
    yt = next(p for p in approvals.items(cfg, root, desk)[0]["platforms"] if p["id"] == "youtube")
    assert yt["posted"]["url"] == out["url"] and yt["posted"]["how"] == "api"
    with pytest.raises(publish.PublishError, match="already marked posted"):
        publish.post_youtube(cfg, iid, root=root, desktop=desk, captions=captions, upload=upload)
    assert len(seen) == 1


def test_post_on_youtube_refuses_a_video_that_is_not_approved(cfg, world):
    root, desk, iid = world
    approvals.review(cfg, iid, "changes", "Fix the voice.", root=root, desktop=desk)
    with pytest.raises(publish.PublishError, match="approved"):
        publish.post_youtube(cfg, iid, root=root, desktop=desk, captions=captions, upload=lambda *a, **k: pytest.fail("must not upload"))


class Resp:
    def __init__(self, body=b"{}", headers=None):
        self.body, self.headers = body, headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self.body


@pytest.fixture

def yt_env(monkeypatch, tmp_path):
    monkeypatch.setattr("pipeline.config.load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("YOUTUBE_CLIENT_ID", "cid")
    monkeypatch.setenv("YOUTUBE_CLIENT_SECRET", "sec")
    return tmp_path


def test_youtube_needs_its_keys_then_a_sign_in(monkeypatch, tmp_path):
    monkeypatch.setattr("pipeline.config.load_dotenv", lambda *a, **k: None)
    monkeypatch.delenv("YOUTUBE_CLIENT_ID", raising=False)
    assert youtube.status(tmp_path)["configured"] is False
    monkeypatch.setenv("YOUTUBE_CLIENT_ID", "cid")
    monkeypatch.setenv("YOUTUBE_CLIENT_SECRET", "sec")
    s = youtube.status(tmp_path)
    assert s["configured"] and not s["connected"] and "Connect" in s["note"]


def test_youtube_connect_signs_in_once_and_keeps_only_the_refresh_token(yt_env):
    root = yt_env

    def browser(url):  # Google sends the browser back to our one-off local server with a code
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        assert q["access_type"] == "offline" and "youtube.upload" in q["scope"] and q["code_challenge_method"] == "S256"
        back = q["redirect_uri"] + "?" + urllib.parse.urlencode({"code": "C0DE", "state": q["state"]})
        threading.Thread(target=lambda: urllib.request.urlopen(back, timeout=10).read(), daemon=True).start()

    def opener(req, timeout=None):
        if req.full_url == youtube.TOKEN:
            form = dict(urllib.parse.parse_qsl(req.data.decode()))
            assert form["code"] == "C0DE" and form["code_verifier"]
            return Resp(json.dumps({"access_token": "AT", "refresh_token": "RT"}).encode())
        return Resp(json.dumps({"items": [{"snippet": {"title": "Alfa Analytics"}}]}).encode())

    s = youtube.connect(root, timeout=10, open_browser=browser, opener=opener)
    assert s["connected"] and s["channel"] == "Alfa Analytics"
    assert json.loads(youtube.token_file(root).read_text()) == {"refresh_token": "RT", "channel": "Alfa Analytics"}


def test_youtube_upload_is_resumable_and_reports_the_privacy_youtube_gave(yt_env, tmp_path):
    root = yt_env
    youtube.token_file(root).parent.mkdir(parents=True)
    youtube.token_file(root).write_text(json.dumps({"refresh_token": "RT"}))
    v = tmp_path / "v.mp4"
    v.write_bytes(b"VIDEO")
    seen = []

    def opener(req, timeout=None):
        seen.append((req.get_method(), req.full_url))
        if req.full_url == youtube.TOKEN:
            return Resp(json.dumps({"access_token": "AT"}).encode())
        if req.full_url == youtube.UPLOAD:
            meta = json.loads(req.data)
            assert meta["snippet"]["title"] == "Title" and meta["status"]["privacyStatus"] == "public"
            assert req.headers["Authorization"] == "Bearer AT" and req.headers["X-upload-content-length"] == "5"
            return Resp(headers={"Location": "https://upload.example/session"})
        assert req.full_url == "https://upload.example/session" and req.data == b"VIDEO"
        return Resp(json.dumps({"id": "XYZ", "status": {"privacyStatus": "private"}}).encode())

    out = youtube.upload(v, "Title", "Desc #AI", tags=["AI"], root=root, opener=opener)
    assert out == {"id": "XYZ", "url": "https://youtube.com/shorts/XYZ", "privacy": "private"}
    assert [m for m, _ in seen] == ["POST", "POST", "PUT"]


def test_only_this_apps_own_page_may_post_state():
    assert publish.allowed("application/json", "http://127.0.0.1:8765", "127.0.0.1:8765")
    assert not publish.allowed("text/plain", "", "127.0.0.1:8765")
    assert not publish.allowed("application/json", "https://evil.example", "127.0.0.1:8765")
    assert not publish.allowed("application/json", "", "alfa.tail3294ae.ts.net")


PROJECT = "Six countries, one dashboard - s01 (pj0a1b2c3d4).mp4"


@pytest.fixture
def project_video(tmp_path, cfg, world):
    """An approved LinkedIn project short: its kind goes to LinkedIn + Reddit, not YouTube."""
    root, desk, _ = world
    d = root / "runs_app" / "pj0a1b2c3d4"
    (d / "out").mkdir(parents=True)
    (d / "project.json").write_text(json.dumps({"name": "Dashboard"}))
    man = {"video_id": "pj0a1b2c3d4", "title": "Six countries, one dashboard", "shorts": [{"short_id": "s01", "file": "s01.mp4",
           "title": "Six countries, one dashboard", "caption": "c", "hashtags": ["#data"], "duration_s": 50.0, "script_text": "x"}]}  # fmt: skip
    (d / "out" / "manifest.json").write_text(json.dumps(man))
    (desk / "LinkedIn Project Shorts").mkdir(parents=True)
    (desk / "LinkedIn Project Shorts" / PROJECT).write_bytes(b"MP4")
    pid = approvals.item_id("linkedin", PROJECT)
    approvals.review(cfg, pid, "approved", root=root, desktop=desk)
    return pid


def test_every_approved_video_not_on_youtube_gets_post_on_youtube(cfg, world, project_video):
    """OWNER 2026-12-10: "add post on youtube for every approved video" (not only the kinds whose platforms include it)."""
    root, desk, iid = world
    out = publish.today(cfg, root=root, desktop=desk, now=NOW, captions=captions)
    ids = [v["id"] for v in out["not_on_youtube"]]
    assert project_video in ids and iid not in ids  # the lesson already has its YouTube row (late) with the button
    seen = []

    def upload(video, title, text, **kw):
        seen.append((video.name, title, text))
        return {"id": "P1", "url": "https://youtube.com/shorts/P1", "privacy": "private"}

    project_caps = lambda i: {"platforms": [{"platform": "linkedin", "label": "LinkedIn", "text": "We built it. #data #bi"},  # noqa: E731
                                            {"platform": "reddit", "label": "Reddit", "text": "", "title": "Six countries"}]}
    publish.post_youtube(cfg, project_video, root=root, desktop=desk, captions=project_caps, upload=upload)
    assert seen == [(PROJECT, "Six countries, one dashboard", "We built it. #data #bi")]  # its title + its LinkedIn post
    view = next(v for v in approvals.items(cfg, root, desk) if v["id"] == project_video)
    plats = [p["id"] for p in view["platforms"]]  # its kind's platforms, then YouTube: shown in its status line now
    assert plats[:-1] == list(cfg.social.defaults["project"]) and plats[-1] == "youtube"
    out = publish.today(cfg, root=root, desktop=desk, now=NOW, captions=captions)
    assert project_video not in [v["id"] for v in out["not_on_youtube"]]
    approvals.review(cfg, iid, "changes", "Fix it.", root=root, desktop=desk)
    assert iid not in [v["id"] for v in publish.today(cfg, root=root, desktop=desk, now=NOW, captions=captions)["not_on_youtube"]]


def test_youtube_texts_fit_youtubes_limits():
    view = {"title": "T" * 140, "name": "x.mp4"}
    title, text = publish.youtube_texts(view, [{"platform": "x", "text": "a <b> c " + "w" * 6000}])
    assert len(title) == 100 and title.endswith("…") and "<" not in text and ">" not in text and len(text) == 5000
    assert publish.youtube_texts({"title": "Plain", "name": "x"}, []) == ("Plain", "Plain")


def test_post_on_facebook_posts_one_video_marks_it_with_the_link_and_never_twice(cfg, world, project_video, tmp_path):
    """OWNER 2026-12-10: "just a button which I click and the posting happens ... for yt and facebook (using the
    playwright)": one approved video per click, its Facebook caption, then marked posted."""
    root, desk, iid = world
    profile = tmp_path / "chrome-profile"
    profile.mkdir()
    out = publish.today(cfg, root=root, desktop=desk, now=NOW, captions=captions)
    assert project_video in [v["id"] for v in out["not_on_facebook"]]
    jobs = []

    def run(job):
        jobs.append(json.loads(job.read_text(encoding="utf-8")))
        return [{"step": "opening Chrome"}, {"step": "posting"}, {"ok": True, "url": "https://www.facebook.com/reel/42"}]

    caps = lambda i: {"platforms": [{"platform": "facebook", "label": "Facebook", "text": "Like a chef with recipe cards."}]}  # noqa: E731
    got = publish.post_facebook(cfg, project_video, root=root, desktop=desk, captions=caps, run=run, profile=profile)
    assert got["url"] == "https://www.facebook.com/reel/42" and not got["note"]
    assert len(jobs) == 1 and jobs[0]["text"] == "Like a chef with recipe cards." and jobs[0]["video"].endswith(PROJECT)
    assert jobs[0]["profile"] == str(profile)
    view = next(v for v in approvals.items(cfg, root, desk) if v["id"] == project_video)
    fbp = next(p for p in view["platforms"] if p["id"] == "facebook")["posted"]
    assert fbp["url"] == "https://www.facebook.com/reel/42" and fbp["how"] == "browser"
    assert project_video not in [v["id"] for v in publish.today(cfg, root=root, desktop=desk, now=NOW, captions=captions)["not_on_facebook"]]
    with pytest.raises(publish.PublishError, match="already"):
        publish.post_facebook(cfg, project_video, root=root, desktop=desk, captions=caps, run=run, profile=profile)
    assert len(jobs) == 1


def test_facebook_counts_as_posted_once_post_was_clicked_but_not_before(cfg, world, project_video, tmp_path):
    root, desk, _ = world
    profile = tmp_path / "chrome-profile"
    profile.mkdir()
    caps = lambda i: {"platforms": []}  # noqa: E731
    stopped = lambda job: [{"step": "adding the video"}, {"ok": False, "error": "Facebook never enabled Post"}]  # noqa: E731
    with pytest.raises(publish.PublishError, match="Not posted: Facebook never enabled Post"):
        publish.post_facebook(cfg, project_video, root=root, desktop=desk, captions=caps, run=stopped, profile=profile)
    view = next(v for v in approvals.items(cfg, root, desk) if v["id"] == project_video)
    assert not any(p["id"] == "facebook" and p.get("posted") for p in view["platforms"])
    # clicked Post, then the link step broke: marked posted anyway, so the button never posts it a second time
    after = lambda job: [{"step": "posting"}, {"ok": False, "error": "timeout"}]  # noqa: E731
    got = publish.post_facebook(cfg, project_video, root=root, desktop=desk, captions=caps, run=after, profile=profile)
    assert got["url"] == "https://www.facebook.com/me" and "check your profile" in got["note"]


def test_post_on_facebook_refuses_unapproved_videos_and_a_missing_sign_in(cfg, world, project_video, tmp_path):
    root, desk, iid = world
    never = lambda job: pytest.fail("must not run")  # noqa: E731
    with pytest.raises(publish.PublishError, match="sign-in"):
        publish.post_facebook(cfg, project_video, root=root, desktop=desk, captions=captions, run=never, profile=tmp_path / "nope")
    (tmp_path / "p").mkdir()
    approvals.review(cfg, project_video, "changes", "Fix it.", root=root, desktop=desk)
    with pytest.raises(publish.PublishError, match="approved"):
        publish.post_facebook(cfg, project_video, root=root, desktop=desk, captions=captions, run=never, profile=tmp_path / "p")


def test_facebook_text_falls_back_to_another_platform_then_the_title():
    v = {"title": "The title", "name": "x.mp4"}
    assert publish.facebook_text(v, [{"platform": "linkedin", "text": "LI"}, {"platform": "facebook", "text": "FB"}]) == "FB"
    assert publish.facebook_text(v, [{"platform": "linkedin", "text": "LI"}]) == "LI"
    assert publish.facebook_text(v, []) == "The title"


def test_post_on_reddit_posts_one_video_to_the_picked_subreddit_and_never_twice(cfg, world, project_video, tmp_path):
    """OWNER 2026-12-10: "add a button for reddit as well same as facebook": one video, the subreddit the owner picked."""
    root, desk, _ = world
    profile = tmp_path / "chrome-profile"
    profile.mkdir()
    out = publish.today(cfg, root=root, desktop=desk, now=NOW, captions=captions)
    assert out["reddit"]["ready"] is not None and "not_on_reddit" in out
    jobs = []

    def run(job):
        jobs.append(json.loads(job.read_text(encoding="utf-8")))
        return [{"step": "posting"}, {"ok": True, "url": "https://www.reddit.com/r/n8n/comments/abc/x/", "where": "r/n8n"}]

    caps = lambda i: {"platforms": [{"platform": "reddit", "label": "Reddit", "text": "", "title": "Built a thing  with n8n",  # noqa: E731
                                     "subreddits": ["n8n", "automation"]}]}
    with pytest.raises(publish.PublishError, match="subreddit name"):
        publish.post_reddit(cfg, project_video, "not a sub!", root=root, desktop=desk, captions=caps, run=run, profile=profile)
    got = publish.post_reddit(cfg, project_video, "r/n8n", root=root, desktop=desk, captions=caps, run=run, profile=profile)
    assert got["where"] == "r/n8n" and got["url"].endswith("/comments/abc/x/") and not got["note"]
    assert jobs == [{"video": jobs[0]["video"], "title": "Built a thing with n8n", "subreddit": "n8n", "profile": str(profile), "dry": False}]
    view = next(v for v in approvals.items(cfg, root, desk) if v["id"] == project_video)
    assert next(p for p in view["platforms"] if p["id"] == "reddit")["posted"]["how"] == "browser"
    with pytest.raises(publish.PublishError, match="already"):
        publish.post_reddit(cfg, project_video, "n8n", root=root, desktop=desk, captions=caps, run=run, profile=profile)
    assert len(jobs) == 1


def test_reddit_stops_without_posting_when_the_rules_ban_ai_and_a_check_posts_nothing(cfg, world, project_video, tmp_path):
    root, desk, _ = world
    profile = tmp_path / "chrome-profile"
    profile.mkdir()
    caps = lambda i: {"platforms": []}  # noqa: E731
    banned = lambda job: [{"step": "opening r/dataengineering"}, {"ok": False, "error": "r/dataengineering's rules ban AI-made content"}]  # noqa: E731
    with pytest.raises(publish.PublishError, match="ban AI-made content"):
        publish.post_reddit(cfg, project_video, "dataengineering", root=root, desktop=desk, captions=caps, run=banned, profile=profile)
    check = lambda job: [{"step": "waiting"}, {"ok": True, "dry": True, "url": "", "where": "your profile (u/me)"}]  # noqa: E731
    got = publish.post_reddit(cfg, project_video, "my profile", root=root, desktop=desk, captions=caps, run=check, profile=profile, dry=True)
    assert "Nothing was posted" in got["note"]
    view = next(v for v in approvals.items(cfg, root, desk) if v["id"] == project_video)
    assert not any(p["id"] == "reddit" and p.get("posted") for p in view["platforms"])


def test_reddit_title_comes_from_its_reddit_texts_even_when_reddit_is_not_its_kinds_platform():
    v = {"title": "Video title", "name": "x.mp4"}
    assert publish.reddit_choices(v, [], {"title": "Reddit  title", "subreddits": ["r/LocalLLaMA"]}) == ("Reddit title", ["LocalLLaMA"])
    assert publish.reddit_choices(v, []) == ("Video title", [])


def test_today_carries_each_shorts_youtube_views_from_the_analytics_numbers(cfg, world):
    """OWNER 2026-12-10: "add the views to the today tab too"."""
    from pipeline import analytics

    root, desk, iid = world
    f = analytics.file(root)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"fetched": "2026-12-10T10:00:00+00:00", "videos": [
        {"id": "A", "views": 135, "likes": 1, "comments": 0, "url": "https://www.youtube.com/shorts/A", "short": {"short_id": iid}},
        {"id": "B", "views": 7, "likes": 0, "comments": 0, "url": "u", "short": None}]}))  # fmt: skip
    v = publish.today(cfg, root=root, desktop=desk, now=NOW, captions=captions)["views"]
    assert v == {"updated": "2026-12-10T10:00:00+00:00", "by_id": {iid: {"views": 135, "likes": 1, "comments": 0, "url": "https://www.youtube.com/shorts/A"}}}
    f.unlink()
    assert publish.today(cfg, root=root, desktop=desk, now=NOW, captions=captions)["views"] == {"updated": "", "by_id": {}}


def test_post_on_x_posts_one_video_with_its_x_text_and_never_twice(cfg, world, project_video, tmp_path):
    """OWNER 2026-12-10: "can we have a button for twitter/ as well"."""
    root, desk, _ = world
    profile = tmp_path / "chrome-profile"
    profile.mkdir()
    assert project_video in [v["id"] for v in publish.today(cfg, root=root, desktop=desk, now=NOW, captions=captions)["not_on_x"]]
    jobs = []

    def run(job):
        jobs.append(json.loads(job.read_text(encoding="utf-8")))
        return [{"step": "posting"}, {"ok": True, "url": "https://x.com/alfa/status/1"}]

    caps = lambda i: {"platforms": [], "x": "Six countries, one dashboard. #data"}  # noqa: E731  # X isn't a project platform
    got = publish.post_x(cfg, project_video, root=root, desktop=desk, captions=caps, run=run, profile=profile, seconds=lambda v: 67)
    assert got == {"url": "https://x.com/alfa/status/1", "note": ""}
    assert jobs[0]["text"] == "Six countries, one dashboard. #data" and jobs[0]["dry"] is False
    with pytest.raises(publish.PublishError, match="already"):
        publish.post_x(cfg, project_video, root=root, desktop=desk, captions=caps, run=run, profile=profile, seconds=lambda v: 67)
    assert project_video not in [v["id"] for v in publish.today(cfg, root=root, desktop=desk, now=NOW, captions=captions)["not_on_x"]]


def test_x_refuses_long_videos_and_is_not_marked_when_x_says_it_failed(cfg, world, project_video, tmp_path):
    root, desk, _ = world
    profile = tmp_path / "chrome-profile"
    profile.mkdir()
    caps = lambda i: {"platforms": [], "x": "t"}  # noqa: E731
    never = lambda job: pytest.fail("must not run")  # noqa: E731
    with pytest.raises(publish.PublishError, match="up to 2:20"):
        publish.post_x(cfg, project_video, root=root, desktop=desk, captions=caps, run=never, profile=profile, seconds=lambda v: 175)
    said = lambda job: [{"step": "posting"}, {"ok": False, "clicked": True, "error": "X said after Post: Something went wrong"}]  # noqa: E731
    with pytest.raises(publish.PublishError, match="Something went wrong"):
        publish.post_x(cfg, project_video, root=root, desktop=desk, captions=caps, run=said, profile=profile, seconds=lambda v: 60)
    view = next(v for v in approvals.items(cfg, root, desk) if v["id"] == project_video)
    assert not any(p["id"] == "x" and p.get("posted") for p in view["platforms"])


def test_x_text_fits_the_shorter_x_limit():  # OWNER 2026-12-14: at most social.X_MAX (180), not 280
    v = {"title": "T", "name": "x.mp4"}
    assert publish.x_text(v, [{"platform": "x", "text": "mine"}], "other") == "mine"
    assert publish.x_text(v, [], "w" * 300).endswith("…") and len(publish.x_text(v, [], "w" * 300)) <= 180
    assert publish.x_text(v, []) == "T"


def test_today_instagram_tab_lists_approved_lessons_and_projects(cfg, world, monkeypatch):
    """OWNER 2026-12-16: "a new tab in Today which shows me Instagram videos (educational + project) so I can post them"."""
    root, desk, iid = world
    monkeypatch.setattr(publish, "_ig_state", lambda v, d: "same")
    caps = lambda i: {**captions(i), "instagram": "The Instagram caption. #ai"}  # noqa: E731
    ig = publish.today(cfg, root=root, desktop=desk, now=NOW, captions=caps)["instagram"]
    assert [v["id"] for v in ig] == [iid] and ig[0]["text"] == "The Instagram caption. #ai" and ig[0]["posted"] is None
    assert ig[0]["ig"] == "same" and ig[0]["kind"] == "lesson"
    approvals.set_posted(cfg, iid, "instagram", True, root=root, desktop=desk, now=NOW)  # "Mark posted on Instagram"
    ig = publish.today(cfg, root=root, desktop=desk, now=NOW, captions=caps)["instagram"]
    assert ig[0]["posted"] and ig[0]["posted"]["at"] == "2026-12-07"
    approvals.review(cfg, iid, "waiting", root=root, desktop=desk)  # not approved -> not listed
    assert publish.today(cfg, root=root, desktop=desk, now=NOW, captions=caps)["instagram"] == []


def test_today_youtube_shorts_tab_lists_approved_lessons_and_projects(cfg, world, project_video, monkeypatch):
    """OWNER 2026-12-23: "the same nine ratio sixteen option for youtube shorts ... a new tab for youtube"."""
    root, desk, iid = world
    monkeypatch.setattr(publish, "_ig_state", lambda v, d: "ready")
    project_caps = {"platforms": [{"platform": "linkedin", "label": "LinkedIn", "text": "We built it. #data"}],
                    "youtube": {"title": "Six countries on one screen", "text": "How we built it. #bi"}}  # its own YouTube texts
    caps = lambda i: project_caps if i == project_video else captions(i)  # noqa: E731
    yt = publish.today(cfg, root=root, desktop=desk, now=NOW, captions=caps)["youtube_shorts"]
    by = {v["id"]: v for v in yt}
    assert set(by) == {iid, project_video} and all(v["ig"] == "ready" and v["posted"] is None for v in yt)
    assert (by[iid]["post_title"], by[iid]["text"]) == (CAPS["youtube"]["title"], CAPS["youtube"]["text"])
    assert (by[project_video]["post_title"], by[project_video]["text"]) == ("Six countries on one screen", "How we built it. #bi")
    approvals.set_posted(cfg, iid, "youtube", True, root=root, desktop=desk, now=NOW)  # "Mark posted on YouTube"
    yt = publish.today(cfg, root=root, desktop=desk, now=NOW, captions=caps)["youtube_shorts"]
    assert [v["id"] for v in yt] == [project_video, iid] and yt[1]["posted"]["at"] == "2026-12-07"  # posted ones last


def test_post_on_youtube_uploads_the_9x16_copy_of_a_project(cfg, world, project_video, monkeypatch, tmp_path):
    """OWNER 2026-12-23: a YouTube Short gets the same 9:16 copy as Instagram, never the 4:5 LinkedIn file."""
    from pipeline import vertical

    root, desk, _ = world
    tall = tmp_path / "copy.white.mp4"
    monkeypatch.setattr(vertical, "for_instagram", lambda f, **kw: tall)
    seen = []

    def upload(video, title, text, **kw):
        seen.append(video)
        return {"id": "P1", "url": "https://youtube.com/shorts/P1", "privacy": "private"}

    publish.post_youtube(cfg, project_video, root=root, desktop=desk, captions=lambda i: {"platforms": []}, upload=upload)
    assert seen == [tall]
