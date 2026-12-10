"""YouTube numbers on Postiz > Analytics (OWNER 2026-12-10). Fake YouTube: no network, no real token."""

from __future__ import annotations

import io
import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from pipeline import analytics, approvals, gallery
from pipeline.config import Config

LESSON = "How RAG lets AI read your documents (pjcd6cf51f0).mp4"


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_youtube(analytics_on=True, seen=None):
    def opener(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else req
        if seen is not None:
            seen.append(url)
        if url.startswith("https://oauth2.googleapis.com/token"):
            return Resp(json.dumps({"access_token": "AT"}).encode())
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        if "/channels" in url:
            return Resp(json.dumps({"items": [{"snippet": {"title": "Alfa Media "}, "contentDetails": {"relatedPlaylists": {"uploads": "UU1"}},
                                               "statistics": {"viewCount": "142", "subscriberCount": "3", "videoCount": "2"}}]}).encode())  # fmt: skip
        if "/playlistItems" in url:
            return Resp(json.dumps({"items": [{"contentDetails": {"videoId": "AAAAAAAAAAA"}}, {"contentDetails": {"videoId": "BBBBBBBBBBB"}}]}).encode())
        if "/videos" in url:
            assert q["id"] == ["AAAAAAAAAAA,BBBBBBBBBBB"]
            return Resp(json.dumps({"items": [
                {"id": "AAAAAAAAAAA", "snippet": {"title": "RAG explained", "publishedAt": "2026-12-08T10:00:00Z"}, "status": {"privacyStatus": "public"},
                 "contentDetails": {"duration": "PT1M5S"}, "statistics": {"viewCount": "135", "likeCount": "1", "commentCount": "0"}},
                {"id": "BBBBBBBBBBB", "snippet": {"title": "Not from the app", "publishedAt": "2026-12-09T10:00:00Z"}, "status": {"privacyStatus": "private"},
                 "contentDetails": {"duration": "PT59S"}, "statistics": {"viewCount": "7"}}]}).encode())  # fmt: skip
        if "youtubeanalytics" in url:
            if not analytics_on:
                body = {"error": {"code": 403, "message": "YouTube Analytics API has not been used in project 1 before or it is disabled.",
                                  "errors": [{"reason": "accessNotConfigured"}]}}  # fmt: skip
                raise urllib.error.HTTPError(url, 403, "Forbidden", {}, io.BytesIO(json.dumps(body).encode()))
            if q["dimensions"] == ["video"]:
                return Resp(json.dumps({"rows": [["AAAAAAAAAAA", 135, 80.5, 36, 55.4, 2]]}).encode())
            return Resp(json.dumps({"rows": [["2026-12-09", 40, 25.0, 1], ["2026-12-10", 95, 55.5, 1]]}).encode())
        raise AssertionError(url)

    return opener


@pytest.fixture
def world(tmp_path, monkeypatch, cfg):
    monkeypatch.setattr("pipeline.config.load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("YOUTUBE_CLIENT_ID", "cid")
    monkeypatch.setenv("YOUTUBE_CLIENT_SECRET", "sec")
    tok = tmp_path / "runs_app" / "youtube" / "token.json"
    tok.parent.mkdir(parents=True)
    tok.write_text(json.dumps({"refresh_token": "RT"}))
    d = tmp_path / "runs_app" / "pjcd6cf51f0" / "out"
    d.mkdir(parents=True)
    (d / "manifest.json").write_text(json.dumps({"video_id": "pjcd6cf51f0", "title": "How RAG lets AI read your documents",
                                                  "shorts": [{"short_id": "s01", "file": "s01.mp4", "title": "How RAG lets AI read your documents"}]}))  # fmt: skip
    (tmp_path / "runs_app" / "pjcd6cf51f0" / "project.json").write_text(json.dumps({"name": "RAG", "kind": "lesson"}))
    desk = tmp_path / "Desktop"
    (desk / "Educational Shorts").mkdir(parents=True)
    (desk / "Educational Shorts" / LESSON).write_bytes(b"MP4")
    iid = approvals.item_id("educational", LESSON)
    approvals.review(cfg, iid, "approved", root=tmp_path, desktop=desk)
    approvals.set_posted(cfg, iid, "youtube", True, root=tmp_path, desktop=desk, url="https://youtube.com/shorts/AAAAAAAAAAA", how="api")
    approvals.set_posted(cfg, iid, "facebook", True, root=tmp_path, desktop=desk, url="https://www.facebook.com/reel/9", how="browser")
    return tmp_path, desk


def test_numbers_per_video_are_linked_to_their_short_and_its_other_posts(cfg, world, monkeypatch):
    monkeypatch.setattr(analytics, "DETAILED", True)
    root, desk = world
    d = analytics.fetch(cfg, root=root, desktop=desk, opener=fake_youtube(), today=date(2026, 12, 10))
    assert d["channel"] == {"title": "Alfa Media ", "subscribers": 3, "views": 142, "videos": 2, "hidden_subscribers": False}
    first, other = d["videos"][1], d["videos"][0]  # newest first
    assert first["id"] == "AAAAAAAAAAA" and first["views"] == 135 and first["likes"] == 1 and first["seconds"] == 65
    assert first["short"]["kind"] == "Educational short"
    assert [(e["label"], e["url"]) for e in first["short"]["elsewhere"]] == [("Facebook", "https://www.facebook.com/reel/9")]
    assert first["avg_seconds"] == 36 and first["avg_percent"] == 55.4 and first["subs_gained"] == 2 and first["watch_minutes"] == 80.5
    assert other["short"] is None and other["privacy"] == "private" and other["avg_seconds"] == 0
    days = d["analytics"]["days"]
    assert len(days) == analytics.DAYS and days[-1] == {"day": "2026-12-10", "views": 95, "watch_minutes": 55.5, "subs": 1}
    assert days[0]["views"] == 0 and d["analytics_missing"] is None


def test_without_the_analytics_api_the_basic_numbers_still_show_with_the_next_step(cfg, world, monkeypatch):
    monkeypatch.setattr(analytics, "DETAILED", True)
    root, desk = world
    d = analytics.refresh(cfg, root=root, desktop=desk, opener=fake_youtube(analytics_on=False))
    assert d["analytics"] is None and d["analytics_missing"]["step"] == "enable" and "console.cloud.google.com" in d["analytics_missing"]["link"]
    assert [v["views"] for v in d["videos"]] == [7, 135]
    assert analytics.load(root)["channel"]["views"] == 142  # saved


def test_a_failed_fetch_keeps_the_last_numbers(cfg, world):
    root, desk = world
    analytics.refresh(cfg, root=root, desktop=desk, opener=fake_youtube())

    def down(req, timeout=None):
        raise urllib.error.URLError("no network")

    d = analytics.refresh(cfg, root=root, desktop=desk, opener=down)
    assert d["channel"]["views"] == 142 and "no network" in d["error"]


def test_video_ids_from_every_kind_of_youtube_link():
    assert analytics.video_id("https://youtube.com/shorts/AAAAAAAAAAA") == "AAAAAAAAAAA"
    assert analytics.video_id("https://www.youtube.com/watch?v=BBBBBBBBBBB&t=1") == "BBBBBBBBBBB"
    assert analytics.video_id("https://youtu.be/CCCCCCCCCCC") == "CCCCCCCCCCC"
    assert analytics.video_id("https://www.facebook.com/reel/1") == ""
    assert analytics.seconds("PT1H2M3S") == 3723 and analytics.seconds("P0D") == 0


def test_the_analytics_page_and_its_data_are_served_read_only(tmp_path, monkeypatch):
    (tmp_path / "runs_app" / "analytics").mkdir(parents=True)
    analytics.file(tmp_path).write_text(json.dumps({"fetched": "2099-01-01T00:00:00+00:00", "channel": {"title": "X"}, "videos": []}))
    started = []
    monkeypatch.setattr(analytics, "refresh_later", lambda cfg_fn, **k: started.append(k["force"]) or False)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), gallery.make_handler(tmp_path / "Desktop", tmp_path, tmp_path / "cache", cfg_fn=Config))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        page = urllib.request.urlopen(base + "/analytics").read().decode()
        assert "api/analytics" in page and "Views per day" in page
        d = json.load(urllib.request.urlopen(base + "/api/analytics"))
        assert d["channel"]["title"] == "X" and d["refreshing"] is False
        urllib.request.urlopen(base + "/api/analytics?fresh=1").read()
        assert started == [False, True]
    finally:
        srv.shutdown()


def test_postiz_analytics_page_shows_our_numbers():
    js = (Path(__file__).parents[1] / "pipeline" / "postiz_nav.js").read_text(encoding="utf-8")
    assert 'location.pathname.startsWith("/analytics")' in js and "/analytics\" title=\"Analytics\"" in js


def test_refresh_later_waits_between_fetches(tmp_path, monkeypatch):
    runs = []
    monkeypatch.setattr(analytics, "refresh", lambda cfg, **k: runs.append(1))
    monkeypatch.setattr(analytics, "_last_start", 0.0)
    (tmp_path / "runs_app" / "analytics").mkdir(parents=True)
    analytics.file(tmp_path).write_text(json.dumps({"fetched": "2000-01-01T00:00:00+00:00"}))
    assert analytics.refresh_later(Config, root=tmp_path) is True
    for _ in range(50):
        if not analytics.busy():
            break
        threading.Event().wait(0.02)
    assert runs == [1]
    assert analytics.refresh_later(Config, root=tmp_path, force=True) is False  # pressed again within 5 minutes


def test_views_only_by_default_no_analytics_call_and_no_note(cfg, world):
    """OWNER 2026-12-10: "i just want the views thats okay for now"."""
    root, desk = world
    seen = []
    d = analytics.fetch(cfg, root=root, desktop=desk, opener=fake_youtube(analytics_on=False, seen=seen))
    assert d["analytics"] is None and d["analytics_missing"] is None
    assert [v["views"] for v in d["videos"]] == [7, 135] and not any("youtubeanalytics" in u for u in seen)
