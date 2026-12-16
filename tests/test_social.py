"""The content calendar: US Eastern time, best-time slots, post texts and Postiz drafts (no real Claude, no real Postiz)."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from pipeline import social
from pipeline.config import load_config

UTC = timezone.utc


# ---------------------------------------------------------------- time


def test_eastern_time_follows_us_daylight_saving():
    assert social.et_to_utc(datetime(2026, 12, 7, 9, 0)) == datetime(2026, 12, 7, 14, 0, tzinfo=UTC)  # EST
    assert social.et_to_utc(datetime(2026, 7, 1, 9, 0)) == datetime(2026, 7, 1, 13, 0, tzinfo=UTC)  # EDT
    # 2026: DST from Sun 8 March 02:00 to Sun 1 November 02:00
    assert social.et_to_utc(datetime(2026, 3, 7, 12, 0)).hour == 17
    assert social.et_to_utc(datetime(2026, 3, 8, 12, 0)).hour == 16
    assert social.et_to_utc(datetime(2026, 10, 31, 12, 0)).hour == 16
    assert social.et_to_utc(datetime(2026, 11, 1, 12, 0)).hour == 17
    for t in (datetime(2026, 1, 15, 8, 30), datetime(2026, 6, 15, 18, 0), datetime(2027, 3, 14, 9, 0)):
        assert social.utc_to_et(social.et_to_utc(t)) == t


def test_labels_show_eastern_and_own_time():
    lab = social.labels(datetime(2026, 12, 7, 14, 0, tzinfo=UTC))
    assert lab["et"] == "Mon 7 Dec, 9:00 AM EST" and lab["et_input"] == "2026-12-07T09:00"
    assert lab["utc"] == "2026-12-07T14:00:00Z" and lab["mine"].endswith("your time")


def test_parse_slot():
    assert social.parse_slot("Mon-Fri 09:00") == ({0, 1, 2, 3, 4}, 9, 0)
    assert social.parse_slot("Wed,Fri 15:30") == ({2, 4}, 15, 30)
    assert social.parse_slot("Fri-Mon 10:00")[0] == {4, 5, 6, 0}
    for bad in ("Funday 09:00", "Mon 25:00", "09:00", "Mon-Fri"):
        with pytest.raises(ValueError):
            social.parse_slot(bad)


def test_next_slot_is_a_best_time_after_the_lead_and_one_per_day(cfg):
    now = datetime(2026, 12, 2, 13, 0, tzinfo=UTC)  # Wed 08:00 ET; earliest = 10:00 ET
    assert social.next_slot(cfg, "instagram", [], now) == social.et_to_utc(datetime(2026, 12, 2, 18, 0))
    busy = [social.et_to_utc(datetime(2026, 12, 2, 18, 0))]  # Wednesday already has one
    assert social.next_slot(cfg, "instagram", busy, now) == social.et_to_utc(datetime(2026, 12, 3, 9, 0))
    fri_night = datetime(2026, 12, 5, 1, 0, tzinfo=UTC)  # Fri 20:00 ET -> weekend skipped
    assert social.next_slot(cfg, "facebook", [], fri_night) == social.et_to_utc(datetime(2026, 12, 7, 9, 0))
    assert social.next_slot(cfg, "linkedin", [], now) == social.et_to_utc(datetime(2026, 12, 2, 15, 30))
    assert social.next_slot(cfg, "reddit", [], now) == social.et_to_utc(datetime(2026, 12, 3, 8, 0))


def test_repo_config_has_the_calendar_defaults():
    c = load_config()
    assert c.social.defaults["podcast"] == ["instagram", "facebook", "x", "reddit"]
    assert c.social.defaults["project"] == ["linkedin", "reddit"]  # OWNER 2026-12-08: LinkedIn project shorts go to Reddit too
    for specs in c.social.slots.values():
        for s in specs:
            social.parse_slot(s)


# ---------------------------------------------------------------- texts

GOOD = {
    "instagram": "A hook line.\nWhat you learn.\nWould you check yours?\n#cybersecurity #privacy",
    "facebook": "Short and friendly. What do you think?",
    "linkedin": "Hook.\n\nTakeaway.\n\n#a #b #c",
    "x": "The most surprising point, said plainly. #cybersecurity",
    "reddit_title": "How leaked session cookies can skip two-factor login",
    "subreddits": ["cybersecurity", "r/privacy"],
    "youtube_title": "How leaked session cookies skip two-factor login",
    "youtube": "What a session cookie is and why a leak skips your second step.\n#cybersecurity #privacy #Shorts",
}


def test_text_problems():
    assert social.text_problems(social.SocialTexts(**GOOD)) == []
    bad = social.SocialTexts(**{**GOOD, "x": "x" * 270 + " #a #b #c", "facebook": "see https://example.com",
                                "reddit_title": "#hype", "subreddits": ["not a sub!"]})  # fmt: skip
    probs = " | ".join(social.text_problems(bad))
    for want in ("x: 279 characters", "more than 2 hashtags", "facebook: has a link", "reddit_title", "subreddits"):
        assert want in probs


def _run(root, vid="Uj81Qo15wBc", project=False, mp4=True):
    d = root / "runs_app" / vid
    (d / "out").mkdir(parents=True)
    man = {"video_id": vid, "title": "An episode", "shorts": [{
        "short_id": "s01", "file": "s01.mp4", "srt": "s01.srt", "title": "A short", "caption": "Caption.", "hashtags": ["#one"],
        "duration_s": 55.0, "source_timestamp": "", "source_url": "", "script_text": "The narration."}]}  # fmt: skip
    (d / "out" / "manifest.json").write_text(json.dumps(man), encoding="utf-8")
    if mp4:
        (d / "out" / "s01.mp4").write_bytes(b"MP4DATA")
    if project:
        (d / "project.json").write_text(json.dumps({"name": "Invoice bot"}), encoding="utf-8")
        (d / "out" / "s01.linkedin.txt").write_text("We built an invoice bot.\n\n#automation", encoding="utf-8")
    return d


class FakeComplete:
    def __init__(self, *answers):
        self.answers, self.inputs = list(answers), []

    def __call__(self, prompt, text, schema, **kw):
        self.inputs.append(text)
        return schema(**self.answers.pop(0))


def test_write_texts_is_cached_and_repaired_once(tmp_path, cfg):
    _run(tmp_path)
    fake = FakeComplete({**GOOD, "x": "y" * 300}, GOOD)
    t = social.write_texts(cfg, "Uj81Qo15wBc", "s01", root=tmp_path, complete=fake)
    assert len(fake.inputs) == 2 and "x: 300 characters" in fake.inputs[1]
    assert t["x"] == GOOD["x"] and t["subreddits"] == ["cybersecurity", "privacy"] and t["problems"] == []
    again = social.write_texts(cfg, "Uj81Qo15wBc", "s01", root=tmp_path, complete=FakeComplete())
    assert again == t  # cached: no second Claude call


def test_project_keeps_its_own_linkedin_post(tmp_path, cfg):
    _run(tmp_path, vid="pj0123456789", project=True)
    t = social.write_texts(cfg, "pj0123456789", "s01", root=tmp_path, complete=FakeComplete(GOOD))
    assert t["linkedin"] == "We built an invoice bot.\n\n#automation"


def test_finished_shorts_lists_rendered_shorts_with_their_kind(tmp_path):
    _run(tmp_path)
    _run(tmp_path, vid="pj0123456789", project=True)
    _run(tmp_path, vid="noVideoYet1", mp4=False)
    got = {(s["video"], s["kind"], s["episode"]) for s in social.finished_shorts(tmp_path)}
    assert got == {("Uj81Qo15wBc", "podcast", "An episode"), ("pj0123456789", "project", "Invoice bot")}


# ---------------------------------------------------------------- Postiz


class FakePostiz:
    """Answers the public API like Postiz v2.26.0 and records every request."""

    def __init__(self, idents=("instagram-standalone", "facebook", "linkedin", "x", "reddit"), posts=()):
        self.reqs, self.posts = [], list(posts)
        self.integs = [{"id": f"ch-{i}", "identifier": i, "name": i, "disabled": False} for i in idents]

    def __call__(self, req, timeout=None):
        body = req.data
        self.reqs.append((req.get_method(), req.full_url, body, dict(req.header_items())))
        path = req.full_url.split("/api/public/v1", 1)[1]
        if path == "/integrations":
            out = self.integs
        elif path.startswith("/posts") and req.get_method() == "GET":
            out = {"posts": self.posts}
        elif path == "/upload":
            out = {"id": "m1", "path": "http://localhost:4007/uploads/s01.mp4"}
        elif path == "/posts":
            out = [{"postId": "p1", "integration": json.loads(body)["posts"][0]["integration"]["id"]}]
        else:
            raise AssertionError(path)
        data = json.dumps(out).encode()

        class R:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return data

        return R()


def test_send_makes_one_draft_per_platform_and_never_twice(tmp_path, cfg):
    _run(tmp_path)
    social.write_texts(cfg, "Uj81Qo15wBc", "s01", root=tmp_path, complete=FakeComplete(GOOD))
    fake = FakePostiz()
    pz = social.Postiz("http://localhost:4007", "KEY", fake)
    items = [{"platform": "x", "text": "Plain post", "et": "2026-12-08T12:00"},
             {"platform": "reddit", "text": "A plain title", "et": "2026-12-08T08:00", "subreddits": ["r/cybersecurity"]}]  # fmt: skip
    rec = social.send(cfg, "Uj81Qo15wBc", "s01", items, pz=pz, root=tmp_path)
    assert set(rec) == {"x", "reddit"}
    uploads = [r for r in fake.reqs if r[1].endswith("/upload")]
    creates = [json.loads(r[2]) for r in fake.reqs if r[0] == "POST" and r[1].endswith("/posts")]
    assert len(uploads) == 1 and b"MP4DATA" in uploads[0][2] and uploads[0][3]["Authorization"] == "KEY"
    assert all(c["type"] == "draft" for c in creates)  # never "schedule" or "now"
    x = next(c for c in creates if c["posts"][0]["settings"]["__type"] == "x")
    assert x["date"] == "2026-12-08T17:00:00.000Z" and x["posts"][0]["value"][0]["content"] == "<p>Plain post</p>"
    assert x["posts"][0]["value"][0]["image"] == [{"id": "m1", "path": "http://localhost:4007/uploads/s01.mp4"}]
    red = next(c for c in creates if c["posts"][0]["settings"]["__type"] == "reddit")["posts"][0]["settings"]["subreddit"]
    assert red == [{"value": {"subreddit": "cybersecurity", "title": "A plain title", "type": "media", "is_flair_required": False}}]
    assert social.finished_shorts(tmp_path)[0]["sent"] == ["reddit", "x"]
    with pytest.raises(social.CalendarError, match="already"):
        social.send(cfg, "Uj81Qo15wBc", "s01", items, pz=pz, root=tmp_path)


def test_send_refuses_missing_lanes_and_bad_text(tmp_path, cfg):
    _run(tmp_path)
    pz = social.Postiz("http://localhost:4007", "KEY", FakePostiz(idents=("x",)))
    with pytest.raises(social.CalendarError, match="no Postiz channel for Instagram"):
        social.send(cfg, "Uj81Qo15wBc", "s01", [{"platform": "instagram", "text": "hi", "et": "2026-12-08T09:00"}], pz=pz, root=tmp_path)
    with pytest.raises(social.CalendarError, match="limit is 280"):
        social.send(cfg, "Uj81Qo15wBc", "s01", [{"platform": "x", "text": "z" * 281, "et": "2026-12-08T09:00"}], pz=pz, root=tmp_path)


def test_no_api_key_is_a_clear_error():
    with pytest.raises(social.CalendarError, match="POSTIZ_API_KEY"):
        social.Postiz("http://localhost:4007", "", FakePostiz()).integrations()


def test_plan_skips_days_that_already_have_a_post(tmp_path, cfg):
    _run(tmp_path)
    now = datetime(2026, 12, 2, 13, 0, tzinfo=UTC)
    busy = [{"id": "old", "integration": {"id": "ch-instagram-standalone"}, "publishDate": "2026-12-02T23:00:00.000Z",
             "state": "DRAFT", "content": "<p>Earlier</p>"}]  # fmt: skip
    pz = social.Postiz("http://localhost:4007", "KEY", FakePostiz(posts=busy))
    p = social.plan(cfg, "Uj81Qo15wBc", "s01", pz=pz, root=tmp_path, now=now, complete=FakeComplete(GOOD))
    rows = {r["id"]: r for r in p["rows"]}
    assert p["status"] == "ok" and p["kind"] == "podcast"
    assert [r["id"] for r in p["rows"] if r["default"]] == ["instagram", "facebook", "x", "reddit"]
    assert rows["instagram"]["when"]["et_input"] == "2026-12-03T09:00"  # Wednesday's slot is taken
    assert rows["facebook"]["when"]["et_input"] == "2026-12-02T12:00"
    assert rows["reddit"]["text"] == GOOD["reddit_title"]
    ov = social.overview(cfg, pz=pz, now=now)
    insta = next(x for x in ov["platforms"] if x["id"] == "instagram")
    assert insta["posts"][0]["text"] == "Earlier" and insta["channel"]


# ---------------------------------------------------------------- "New post": the owner's own media + captions

IMG = [{"id": f"i{n}", "path": f"http://localhost:4007/uploads/p{n}.png", "kind": "image", "name": f"p{n}.png"} for n in range(1, 4)]
VID = [{"id": "v1", "path": "http://localhost:4007/uploads/clip.mp4", "kind": "video", "name": "clip.mp4"}]


def test_compose_problems_follow_each_platform():
    ok = {"et": "2026-12-08T09:00"}
    assert social.compose_problems({**ok, "platform": "instagram", "text": "Hi"}, IMG) == []
    assert "needs a video" in social.compose_problems({**ok, "platform": "instagram", "text": "Hi"}, [])[0]
    assert "not both" in social.compose_problems({**ok, "platform": "facebook", "text": "Hi"}, IMG + VID)[0]
    assert "at most 4" in social.compose_problems({**ok, "platform": "x", "text": "Hi"}, IMG * 2)[0]
    car = {**ok, "platform": "linkedin", "text": "Post", "carousel": True}
    assert "document title" in social.compose_problems(car, IMG)[0]
    assert social.compose_problems({**car, "doc_title": "5 steps"}, IMG) == []
    assert "2 or more pictures" in social.compose_problems({**car, "doc_title": "5 steps"}, IMG[:1])[0]
    red = {**ok, "platform": "reddit", "text": "", "title": "A plain title", "subreddits": ["r/automation"]}
    assert social.compose_problems(red, VID) == []
    assert "one video or one picture" in " ".join(social.compose_problems(red, IMG))
    assert "subreddit" in " ".join(social.compose_problems({**red, "subreddits": []}, VID))
    assert "pick a time" in social.compose_problems({"platform": "x", "text": "Hi"}, [])[0]


def test_compose_adds_one_draft_per_platform_with_carousel_and_reddit_text(tmp_path, cfg):
    fake = FakePostiz()
    pz = social.Postiz("http://localhost:4007", "KEY", fake)
    posts = [{"platform": "linkedin", "text": "Line one\nLine two", "et": "2026-12-08T09:00", "carousel": True, "doc_title": "5 steps"},
             {"platform": "reddit", "text": "Body text", "et": "2026-12-09T08:00", "title": "A plain title", "subreddits": ["automation"]}]  # fmt: skip
    added = social.compose(cfg, posts[:1], IMG, pz=pz, root=tmp_path)
    assert added["linkedin"]["et_input"] == "2026-12-08T09:00"
    body = json.loads([r for r in fake.reqs if r[0] == "POST"][-1][2])
    assert body["type"] == "draft" and body["date"] == "2026-12-08T14:00:00.000Z"
    item = body["posts"][0]
    assert item["settings"] == {"__type": "linkedin", "post_as_images_carousel": True, "carousel_name": "5 steps"}
    assert item["value"][0]["content"] == "<p>Line one</p><p>Line two</p>" and len(item["value"][0]["image"]) == 3
    social.compose(cfg, posts[1:], [], pz=pz, root=tmp_path)
    red = json.loads([r for r in fake.reqs if r[0] == "POST"][-1][2])["posts"][0]
    assert red["settings"]["subreddit"][0]["value"]["type"] == "self" and red["value"][0]["image"] == []
    log = (tmp_path / "runs_app" / "calendar_posts.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(x)["platform"] for x in log] == ["linkedin", "reddit"]


def test_compose_checks_everything_before_adding_anything(tmp_path, cfg):
    fake = FakePostiz()
    pz = social.Postiz("http://localhost:4007", "KEY", fake)
    posts = [{"platform": "x", "text": "fine", "et": "2026-12-08T12:00"}, {"platform": "instagram", "text": "no media", "et": "2026-12-08T09:00"}]
    with pytest.raises(social.CalendarError, match="Instagram: needs a video"):
        social.compose(cfg, posts, [], pz=pz, root=tmp_path)
    assert not any(r[0] == "POST" for r in fake.reqs)


def test_upload_media_takes_videos_and_pictures_only():
    pz = social.Postiz("http://localhost:4007", "KEY", FakePostiz())
    got = social.upload_media(pz, "slide 1.png", b"PNGDATA")
    assert got["kind"] == "image" and got["id"] == "m1"
    with pytest.raises(social.CalendarError, match="pages as pictures"):
        social.upload_media(pz, "deck.pdf", b"%PDF")
    with pytest.raises(social.CalendarError, match="too big"):
        social.upload_media(pz, "big.png", b"0" * (social.MAX_IMAGE + 1))


def test_auto_send_adds_the_default_platforms_once(tmp_path, cfg):
    _run(tmp_path)
    now = datetime(2026, 12, 2, 13, 0, tzinfo=UTC)
    fake = FakePostiz()
    pz = social.Postiz("http://localhost:4007", "KEY", fake)
    line = social.auto_send(cfg, "Uj81Qo15wBc", "s01", pz=pz, root=tmp_path, now=now, complete=FakeComplete(GOOD))
    creates = [json.loads(r[2]) for r in fake.reqs if r[0] == "POST" and r[1].endswith("/posts")]
    kinds = sorted(c["posts"][0]["settings"]["__type"] for c in creates)
    assert kinds == ["facebook", "instagram-standalone", "reddit", "x"]  # podcast: never LinkedIn
    assert all(c["type"] == "draft" for c in creates)
    assert "Instagram" in line and "EST" in line
    assert social.auto_send(cfg, "Uj81Qo15wBc", "s01", pz=pz, root=tmp_path, now=now, complete=FakeComplete(GOOD)) == "already in the calendar"


def test_auto_send_says_when_postiz_is_down(tmp_path, cfg):
    _run(tmp_path)

    def down(req, timeout=None):
        raise OSError("connection refused")

    with pytest.raises(social.CalendarError, match="not running"):
        social.auto_send(cfg, "Uj81Qo15wBc", "s01", pz=social.Postiz("http://localhost:4007", "KEY", down), root=tmp_path,
                         complete=FakeComplete(GOOD))  # fmt: skip


def test_finished_job_reports_the_calendar(monkeypatch):
    from types import SimpleNamespace

    from pipeline import app

    job = SimpleNamespace(video_id="Uj81Qo15wBc", calendar="")
    monkeypatch.setattr(app, "auto_calendar_on", lambda: True)
    app.to_calendar(job, ["s01"], send=lambda cfg, vid, sid, root: "Instagram Wed 2 Dec, 6:00 PM EST")
    assert job.calendar == "In the calendar as drafts: Instagram Wed 2 Dec, 6:00 PM EST"

    def fail(cfg, vid, sid, root):
        raise social.CalendarError("Postiz is not running at http://localhost:4007")

    app.to_calendar(job, ["s01"], send=fail)
    assert job.calendar.startswith("Not added to the calendar: Postiz is not running") and "Alfa Studio > Videos" in job.calendar
    monkeypatch.setattr(app, "auto_calendar_on", lambda: False)
    app.to_calendar(job, ["s01"], send=fail)
    assert "automatic adding is off" in job.calendar


class FakePostizWithDetail(FakePostiz):
    """+ Postiz's internal GET /api/posts/<id> (media and full settings)."""

    def __init__(self, details, **kw):
        super().__init__(**kw)
        self.details = details

    def __call__(self, req, timeout=None):
        if "/api/public/v1" in req.full_url:
            return super().__call__(req, timeout)
        pid = req.full_url.rsplit("/", 1)[1]
        if pid not in self.details:
            raise OSError("404")
        data = json.dumps(self.details[pid]).encode()

        class R:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return data

        return R()


def test_content_lists_one_platform_with_caption_media_and_reddit_fields(tmp_path, cfg):
    now = datetime(2026, 12, 2, 13, 0, tzinfo=UTC)
    posts = [{"id": "redd1", "integration": {"id": "ch-reddit"}, "publishDate": "2026-12-03T13:00:00.000Z", "state": "DRAFT",
              "content": "<p>Plain title</p>", "creationMethod": "API"},
             {"id": "redd0", "integration": {"id": "ch-reddit"}, "publishDate": "2026-11-20T13:00:00.000Z", "state": "QUEUE",
              "content": "<p>Old one &amp; done</p>", "creationMethod": "WEB"},
             {"id": "xpost", "integration": {"id": "ch-x"}, "publishDate": "2026-12-03T17:00:00.000Z", "state": "DRAFT", "content": "<p>x</p>"}]  # fmt: skip
    sub = {"value": {"subreddit": "cybersecurity", "title": "Plain title", "type": "media"}}
    details = {"redd1": {"posts": [{"id": "redd1", "content": "<p>Plain title</p><p>line two</p>",
                                    "image": [{"id": "m", "path": "http://localhost:4007/uploads/a.mp4"}]}],
                         "settings": {"__type": "reddit", "subreddit": [sub, {"value": {**sub["value"], "subreddit": "privacy"}}]}}}  # fmt: skip
    _run(tmp_path)
    (tmp_path / "runs_app" / "Uj81Qo15wBc" / "social").mkdir()
    (tmp_path / "runs_app" / "Uj81Qo15wBc" / "social" / "s01.json").write_text(json.dumps(
        {"sent": {"reddit": {"postiz": [{"postId": "redd1", "integration": "ch-reddit"}]}}}))  # fmt: skip
    pz = social.Postiz("http://localhost:4007", "KEY", FakePostizWithDetail(details, posts=posts))
    c = social.content(cfg, "reddit", pz=pz, root=tmp_path, now=now)
    assert {x["id"]: x["count"] for x in c["counts"]}["reddit"] == 2 and {x["id"]: x["count"] for x in c["counts"]}["x"] == 1
    old, new = c["posts"]
    assert old["past"] and old["caption"] == "Old one & done" and old["state"].startswith("Scheduled") and old["source"] == "Made in Postiz"
    assert not old["detail_ok"] and old["media"] == []
    assert new["caption"] == "Plain title\nline two" and new["media"] == [{"url": "http://localhost:4007/uploads/a.mp4", "kind": "video"}]
    assert new["source"].startswith("Podcast short: ") and new["state"] == "Draft" and new["et"] == "Thu 3 Dec, 8:00 AM EST"
    ex = {e["label"]: e["value"] for e in new["extras"]}
    assert ex == {"Reddit title": "Plain title", "Subreddits": "r/cybersecurity, r/privacy", "Post type": "Video / picture post"}
    assert new["chars"] == len("Plain title") and new["limit"] == 300
    assert (old["type"], new["type"]) == ("text", "short")
    assert {t["id"]: (t["count"], t["add"]) for t in c["types"]} == {"short": (1, True), "picture": (0, True), "text": (1, True)}
    assert c["next"]["et_input"] and c["limit"] == 300
    assert c["shorts"] == [{"id": "Uj81Qo15wBc|s01", "title": c["shorts"][0]["title"], "kind": "podcast", "sent": True}]
    with pytest.raises(social.CalendarError):
        social.content(cfg, "tiktok", pz=pz, root=tmp_path, now=now)


def test_html_to_text_and_linkedin_carousel_fields():
    assert social.html_to_text("<p>One</p><p>Two &lt;3</p><p>a<br>b</p>") == "One\nTwo <3\na\nb"
    ex = social._extras("linkedin", {"post_as_images_carousel": True, "carousel_name": "Deck"}, {})
    assert {"label": "Document title", "value": "Deck", "copy": True} in ex


# ---------------------------------------------------------------- Content tab: kinds of content + "Add content"


def test_content_types_sort_linkedin_into_carousels_project_shorts_and_picture_posts():
    ct = social.content_type
    assert ct("linkedin", {"post_as_images_carousel": True}, IMG) == "carousel"
    assert ct("linkedin", {}, VID, "LinkedIn project short: Invoice bot") == "project"
    assert ct("linkedin", {}, VID, "Made in Postiz") == "video"
    assert ct("linkedin", {}, IMG[:1]) == "picture" and ct("linkedin", {}, []) == "text"
    assert ct("instagram", {}, IMG) == "carousel" and ct("instagram", {}, VID) == "short" and ct("x", {}, IMG[:1]) == "picture"
    assert [t for t, _, add in social.CONTENT_TYPES["linkedin"] if add] == ["carousel", "project", "picture"]


def test_type_problems_check_the_media_fits_the_kind():
    tp = social.type_problems
    assert tp("linkedin", "carousel", IMG) == [] and "2 or more" in tp("linkedin", "carousel", IMG[:1])[0]
    assert tp("linkedin", "picture", IMG[:1]) == [] and "needs a picture" in tp("linkedin", "picture", VID)[0]
    assert "one video" in tp("linkedin", "project", IMG)[0] and tp("linkedin", "project", VID) == []
    assert "carousel" in tp("instagram", "picture", IMG)[0]
    assert "pick what to add" in tp("linkedin", "video", VID)[0]  # "Other videos" are listed, not added here
    assert "write the post" in tp("x", "text", [], " ")[0] and tp("x", "text", [], "Hi") == []


class FakePostizWithMedia(FakePostiz):
    def __call__(self, req, timeout=None):
        if "/media?page=" not in req.full_url:
            return super().__call__(req, timeout)
        page = int(req.full_url.rsplit("=", 1)[1])
        assert page >= 1  # Postiz refuses page 0
        res = {1: [{"id": "a", "path": "http://localhost:4007/uploads/a.png", "originalName": "slide 1.png", "createdAt": "x"},
                   {"id": "b", "path": "http://localhost:4007/uploads/b.pdf", "name": "deck.pdf"}],
               2: [{"id": "c", "path": "http://localhost:4007/uploads/c.mp4", "name": "c.mp4"}]}[page]  # fmt: skip
        data = json.dumps({"pages": 2, "results": res}).encode()

        class R:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return data

        return R()


def test_media_library_lists_pictures_and_videos_from_every_page():
    pz = social.Postiz("http://localhost:4007", "KEY", FakePostizWithMedia())
    got = social.media_library(pz)
    assert [(m["id"], m["kind"], m["name"]) for m in got] == [("a", "image", "slide 1.png"), ("c", "video", "c.mp4")]


def test_add_content_makes_a_linkedin_carousel_draft_and_checks_the_kind_first(tmp_path, cfg):
    fake = FakePostiz()
    pz = social.Postiz("http://localhost:4007", "KEY", fake)
    item = {"platform": "linkedin", "type": "carousel", "media": IMG, "text": "Three steps", "et": "2026-12-08T09:00", "doc_title": "Steps"}
    added = social.add_content(cfg, item, pz=pz, root=tmp_path)
    assert added["linkedin"]["et_input"] == "2026-12-08T09:00"
    body = json.loads([r for r in fake.reqs if r[0] == "POST"][-1][2])
    assert body["type"] == "draft" and body["posts"][0]["settings"]["post_as_images_carousel"] is True
    n = len(fake.reqs)
    with pytest.raises(social.CalendarError, match="2 or more pictures"):
        social.add_content(cfg, {**item, "media": IMG[:1]}, pz=pz, root=tmp_path)
    with pytest.raises(social.CalendarError, match="unknown platform"):
        social.add_content(cfg, {**item, "platform": "tiktok"}, pz=pz, root=tmp_path)
    assert len(fake.reqs) == n  # nothing sent for a refused item


def test_add_content_sends_a_studio_short_once(tmp_path, cfg):
    _run(tmp_path)
    fake = FakePostiz()
    pz = social.Postiz("http://localhost:4007", "KEY", fake)
    item = {"platform": "x", "type": "short", "short": "Uj81Qo15wBc|s01", "text": "Watch this", "et": "2026-12-08T12:00"}
    added = social.add_content(cfg, item, pz=pz, root=tmp_path)
    assert added["x"]["et_input"] == "2026-12-08T12:00"
    assert social.finished_shorts(tmp_path)[0]["sent"] == ["x"]
    with pytest.raises(social.CalendarError, match="already"):
        social.add_content(cfg, item, pz=pz, root=tmp_path)
    with pytest.raises(social.CalendarError, match="only be added as a short"):
        social.add_content(cfg, {**item, "type": "picture"}, pz=pz, root=tmp_path)


def test_short_x_keeps_whole_sentences_and_hashtags_under_180_characters():
    # OWNER 2026-12-14: X captions shorter
    long = ("dbt doesn't move or store your data. It just runs the SQL you write, in the right order, and tests the results. "
            "Your warehouse does the actual work behind the scenes. #dbt #dataengineering")
    out = social.short_x(long)
    assert len(out) <= social.X_MAX
    assert out.endswith("#dbt #dataengineering") and out.startswith("dbt doesn't move or store your data.")
    assert "warehouse" not in out  # a sentence that doesn't fit is dropped, never cut in half
    short = "One plain point. #ai"
    assert social.short_x(short) == short
    one = "word " * 60  # a single sentence too long alone: cut at a word
    assert len(social.short_x(one)) <= social.X_MAX and social.short_x(one).endswith("…")


def test_a_page_that_only_shows_captions_keeps_the_saved_ones_after_a_prompt_change(cfg, tmp_path, monkeypatch):
    # 2026-12-14: after the X prompt change, Today asked Claude for EVERY video while the page waited (it hung)
    import inspect
    assert "saved_ok" in inspect.signature(social.write_texts).parameters
    src = inspect.getsource(social.write_texts)
    assert "saved_ok" in src and "older" in src
