"""The Content Calendar's inbound API (/calendar/v1): other apps send posts, carousels and shorts in as drafts.
No real Postiz, no real downloads, no real PDF rendering."""

from __future__ import annotations

import base64
import json
from datetime import datetime, timezone

import pytest

from pipeline import calendar_api as capi
from pipeline import social

NOW = datetime(2026, 12, 2, 13, 0, tzinfo=timezone.utc)  # Wed 08:00 ET
PNG = b"\x89PNG\r\n\x1a\nDATA"
PDF = b"%PDF-1.7 three pages"
KEY = {"Authorization": "Bearer k"}


class R:
    def __init__(self, data):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        return self.data


class FakePostiz:
    def __init__(self):
        self.reqs, self.n = [], 0

    def __call__(self, req, timeout=None):
        path, m = req.full_url.split("/api/public/v1", 1)[1], req.get_method()
        self.reqs.append((m, path, req.data))
        if path == "/integrations":
            out = [{"id": f"ch-{i}", "identifier": i, "name": i, "disabled": False} for i in ("instagram-standalone", "facebook", "linkedin", "x", "reddit")]
        elif path.startswith("/posts") and m == "GET":
            out = {"posts": []}
        elif path == "/upload":
            self.n += 1
            ext = ".mp4" if b"ftyp" in (req.data or b"") or b"MP4DATA" in (req.data or b"") else ".png"
            out = {"id": f"m{self.n}", "path": f"http://localhost:4007/uploads/{self.n}{ext}"}
        elif path == "/posts":
            out = [{"postId": f"p{len(self.creates())}", "integration": "x"}]
        else:
            raise AssertionError(path)
        return R(json.dumps(out).encode())

    def creates(self):
        return [json.loads(d) for m, p, d in self.reqs if m == "POST" and p == "/posts"]

    def uploads(self):
        return [p for m, p, d in self.reqs if p == "/upload"]


def fake_render(pdf, out_dir):
    out_dir.mkdir(parents=True, exist_ok=True)
    pages = [out_dir / f"page{n:02d}.png" for n in range(1, 4)]
    for p in pages:
        p.write_bytes(PNG)
    return pages


FILES = {"https://files.example/deck.pdf": PDF, "https://files.example/a.png": PNG, "https://canva.example/share": b"<!doctype html>"}


@pytest.fixture
def call(tmp_path, cfg, monkeypatch):
    monkeypatch.setattr(capi, "api_key", lambda: "k")
    fake = FakePostiz()
    pz = social.Postiz("http://localhost:4007", "KEY", fake)

    def go(method, path, body=None, headers=KEY, query=None, raw=None):
        data = raw if raw is not None else json.dumps(body).encode() if body is not None else b""
        return capi.handle(cfg, method, capi.PREFIX + path, query or {}, headers, data, pz=pz, root=tmp_path, now=NOW,
                           get=lambda url: FILES[url] if url in FILES else (_ for _ in ()).throw(capi.ApiError(400, "404")), render=fake_render)  # fmt: skip

    go.fake = fake
    return go


def test_the_index_is_open_and_everything_else_needs_the_key(call, monkeypatch):
    code, idx = call("GET", "", headers={})
    assert code == 200 and idx["drafts_only"] and any(e["path"] == "/calendar/v1/linkedin/carousel" for e in idx["endpoints"])
    assert call("GET", "/platforms", headers={})[0] == 401
    assert call("GET", "/platforms", headers={"Authorization": "Bearer nope"})[0] == 401
    assert call("GET", "/platforms", headers={"X-Api-Key": "k"})[0] == 200
    monkeypatch.setattr(capi, "api_key", lambda: "")
    code, out = call("GET", "/platforms")
    assert code == 503 and capi.KEY_ENV in out["error"]


def test_platforms_lists_kinds_limits_and_next_best_time(call):
    code, out = call("GET", "/platforms")
    li = next(p for p in out["platforms"] if p["id"] == "linkedin")
    assert code == 200 and li["lane"] and li["caption_limit"] == 3000
    assert [t["id"] for t in li["types"]][:3] == ["carousel", "project", "picture"]
    assert li["next"]["et"] == "Wed 2 Dec, 3:30 PM EST"


def test_linkedin_post_with_a_picture_and_a_ref_goes_in_once(call, tmp_path):
    body = {"text": "We shipped it.", "pictures": [{"data": base64.b64encode(PNG).decode(), "name": "shot.png"}],
            "when": "2026-12-08T09:00", "ref": "notion:abc", "source": "n8n"}  # fmt: skip
    code, out = call("POST", "/linkedin/post", body)
    assert code == 201 and out["added"]["type"] == "picture" and out["added"]["when"]["et_input"] == "2026-12-08T09:00"
    (post,) = call.fake.creates()
    assert post["type"] == "draft" and post["date"] == "2026-12-08T14:00:00.000Z"
    assert post["posts"][0]["value"][0]["content"] == "<p>We shipped it.</p>" and len(post["posts"][0]["value"][0]["image"]) == 1
    assert social._sources(tmp_path)["p1"] == {"from": "Sent by n8n"}
    code, out = call("POST", "/linkedin/post", body)
    assert code == 409 and out["added"]["ref"] == "notion:abc" and len(call.fake.creates()) == 1
    code, out = call("POST", "/linkedin/post", {"text": "Just words"})  # no pictures: a text post at the next best slot
    assert code == 201 and out["added"]["type"] == "text" and out["added"]["when"]["et_input"] == "2026-12-02T15:30"


def test_a_carousel_pdf_becomes_one_picture_per_page(call):
    code, out = call("POST", "/linkedin/carousel", {"text": "Swipe.", "title": "Five steps", "pdf": {"url": "https://files.example/deck.pdf"},
                                                    "when": "2026-12-09T14:00:00Z"})  # fmt: skip
    assert code == 201 and out["added"]["from_pdf"] and out["added"]["media"] == 3
    (post,) = call.fake.creates()
    assert post["posts"][0]["settings"] == {"__type": "linkedin", "post_as_images_carousel": True, "carousel_name": "Five steps"}
    assert len(post["posts"][0]["value"][0]["image"]) == 3 and post["date"] == "2026-12-09T14:00:00.000Z"


def test_bad_requests_say_what_is_wrong_and_add_nothing(call):
    cases = [("/linkedin/carousel", {"text": "x", "pdf": {"url": "https://files.example/deck.pdf"}}, "title"),
             ("/linkedin/carousel", {"text": "x", "title": "T", "pdf": {"url": "https://canva.example/share"}}, "web page"),
             ("/linkedin/carousel", {"text": "x", "title": "T", "pictures": [{"url": "https://files.example/a.png"}]}, "2 or more"),
             ("/linkedin/post", {"text": "x", "when": "2026-11-01T09:00"}, "in the past"),
             ("/linkedin/post", {"text": "x", "when": "tomorrow"}, "bad `when`"),
             ("/linkedin/post", {}, "write the post"),
             ("/linkedin/project-short", {"text": "x"}, "`short`"),
             ("/linkedin/story", {"text": "x"}, "no endpoint"),
             ("/posts", {"platform": "tiktok", "type": "short"}, "platform must be"),
             ("/posts", {"platform": "x", "type": "carousel"}, "type for x")]  # fmt: skip
    for path, body, msg in cases:
        code, out = call("POST", path, body)
        assert code in (400, 404) and msg in out["error"], (path, out)
    assert call("POST", "/posts", raw=b"not json")[0] == 400
    assert call.fake.creates() == []


def test_a_studio_project_short_goes_in_with_its_own_linkedin_post(call, tmp_path):
    d = tmp_path / "runs_app" / "pj0123456789"
    (d / "out").mkdir(parents=True)
    (d / "project.json").write_text(json.dumps({"name": "Invoice bot"}))
    (d / "out" / "manifest.json").write_text(json.dumps({"video_id": d.name, "title": "Invoice bot", "shorts": [
        {"short_id": "s01", "file": "s01.mp4", "title": "Invoice bot", "caption": "c", "hashtags": []}]}))  # fmt: skip
    (d / "out" / "s01.mp4").write_bytes(b"MP4DATA")
    (d / "out" / "s01.linkedin.txt").write_text("We built an invoice bot.")
    code, out = call("GET", "/shorts", query={"kind": ["project"]})
    assert code == 200 and out["shorts"] == [{"id": f"{d.name}|s01", "title": "Invoice bot", "kind": "project", "episode": "Invoice bot", "in_calendar": []}]
    code, out = call("POST", "/linkedin/project-short", {"short": f"{d.name}|s01"})
    assert code == 201 and out["added"]["type"] == "project"
    (post,) = call.fake.creates()
    assert post["posts"][0]["value"][0]["content"] == "<p>We built an invoice bot.</p>" and post["type"] == "draft"
    code, out = call("POST", "/linkedin/project-short", {"short": f"{d.name}|s01"})
    assert code == 409 and "already" in out["error"]


def test_the_general_form_and_raw_media_upload(call):
    code, out = call("POST", "/posts", {"platform": "reddit", "type": "picture", "text": "", "title": "A plain title",
                                        "subreddits": ["automation"], "media": [{"url": "https://files.example/a.png"}]})  # fmt: skip
    assert code == 201 and out["added"]["platform"] == "reddit"
    sub = call.fake.creates()[0]["posts"][0]["settings"]["subreddit"][0]["value"]
    assert sub["title"] == "A plain title" and sub["subreddit"] == "automation"
    code, up = call("POST", "/media", raw=PNG, query={"name": ["slide.png"]})
    assert code == 201 and up["kind"] == "image"
    code, out = call("POST", "/posts", {"platform": "x", "type": "picture", "text": "Look", "media": [up]})
    assert code == 201 and len(call.fake.uploads()) == 2  # the already-uploaded picture is not uploaded again
