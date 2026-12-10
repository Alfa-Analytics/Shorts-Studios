"""The supervisor's review + the owner's posting timeline (pipeline/approvals.py). No real Postiz, no real Claude."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from pipeline import approvals, social

NOW = datetime(2026, 12, 4, 13, 0, tzinfo=timezone.utc)  # Fri 08:00 ET
TEXTS = {"instagram": "Hook.\n#a #b #c", "facebook": "Short. What do you think?", "linkedin": "Hook.\n\nTakeaway.\n\n#a #b #c",
         "x": "One plain point. #ai", "reddit_title": "A plain and honest title for this", "subreddits": ["MachineLearning"],
         "youtube_title": "How RAG lets AI read your documents", "youtube": "What RAG does.\n#AI #RAG #Shorts"}  # fmt: skip


def fake_complete(*a, **k):
    return social.SocialTexts(**TEXTS)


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
    def __init__(self, idents=("instagram-standalone", "facebook", "linkedin", "x", "reddit", "youtube")):
        self.reqs, self.idents = [], idents

    def __call__(self, req, timeout=None):
        path, m = req.full_url.split("/api/public/v1", 1)[1], req.get_method()
        self.reqs.append((m, path, req.data))
        if path == "/integrations":
            out = [{"id": f"ch-{i}", "identifier": i, "name": i, "disabled": False} for i in self.idents]
        elif path.startswith("/posts") and m == "GET":
            out = {"posts": []}
        elif path == "/upload":
            out = {"id": "m1", "path": "http://localhost:4007/uploads/v.mp4"}
        elif path == "/posts" and m == "POST":
            out = [{"postId": f"p{len(self.creates())}", "integration": "ch"}]
        elif path.startswith("/posts/") and m == "DELETE":
            out = {"id": path.rsplit("/", 1)[1]}
        else:
            raise AssertionError((m, path))
        return R(json.dumps(out).encode())

    def creates(self):
        return [json.loads(d) for m, p, d in self.reqs if m == "POST" and p == "/posts"]

    def deletes(self):
        return [p.rsplit("/", 1)[1] for m, p, d in self.reqs if m == "DELETE"]


def _run(root, vid, title, lesson=False):
    d = root / "runs_app" / vid
    (d / "out").mkdir(parents=True)
    if lesson:
        (d / "project.json").write_text(json.dumps({"name": title, "kind": "lesson"}))
    man = {"video_id": vid, "title": title, "shorts": [{"short_id": "s01", "file": "s01.mp4", "title": title, "caption": "c",
           "hashtags": ["#ai"], "duration_s": 60.0, "script_text": "The narration."}]}  # fmt: skip
    (d / "out" / "manifest.json").write_text(json.dumps(man))
    (d / "out" / "s01.mp4").write_bytes(b"MP4DATA")
    return d


@pytest.fixture
def world(tmp_path):
    _run(tmp_path, "pjcd6cf51f0", "How RAG lets AI read your documents", lesson=True)
    _run(tmp_path, "mpAZehPviLQ", "Steve Jobs' 80/20 Signal Rule")
    desk = tmp_path / "Desktop"
    (desk / "Educational Shorts").mkdir(parents=True)
    (desk / "Finalized Shorts").mkdir()
    (desk / "Educational Shorts" / "How RAG lets AI read your documents - s01 (pjcd6cf51f0).mp4").write_bytes(b"A")
    (desk / "Educational Shorts" / "How RAG lets AI read your documents - s01 (pjcd6cf51f0) (Claude doodles only).mp4").write_bytes(b"B")
    (desk / "Finalized Shorts" / "Steve Jobs' 80-20 Signal Rule - Claude design, Qwen pictures.mp4").write_bytes(b"C")
    (desk / "Finalized Shorts" / "notes.txt").write_text("not a video")
    return tmp_path, desk


def _by_name(cfg, root, desk):
    return {v["name"]: v for v in approvals.items(cfg, root, desk)}


def test_file_names_are_read_and_linked_to_their_short(cfg, world):
    root, desk = world
    p = approvals.parse_name("How RAG lets AI read your documents - s01 (pjcd6cf51f0) (Claude doodles only).mp4")
    assert p == {"title": "How RAG lets AI read your documents", "sid": "s01", "vid": "pjcd6cf51f0", "version": "Claude doodles only"}
    assert approvals.parse_name("What Really Ends Most Marriages.mp4")["title"] == "What Really Ends Most Marriages"
    v = _by_name(cfg, root, desk)
    assert len(v) == 3  # MP4s only
    rag = v["How RAG lets AI read your documents - s01 (pjcd6cf51f0).mp4"]
    assert rag["link"] == "pjcd6cf51f0|s01" and rag["kind"] == "lesson" and rag["status"] == "waiting"
    assert [p["id"] for p in rag["platforms"]] == ["linkedin", "youtube", "x"]  # OWNER: educational -> LinkedIn, YouTube, X
    jobs = v["Steve Jobs' 80-20 Signal Rule - Claude design, Qwen pictures.mp4"]
    assert jobs["link"] == "mpAZehPviLQ|s01" and jobs["kind"] == "podcast" and jobs["version"] == "Claude design, Qwen pictures"


def test_a_verdict_needs_a_comment_unless_approved(cfg, world):
    root, desk = world
    iid = approvals.item_id("educational", "How RAG lets AI read your documents - s01 (pjcd6cf51f0).mp4")
    with pytest.raises(approvals.ReviewError, match="comment"):
        approvals.review(cfg, iid, "changes", "", root=root, desktop=desk)
    with pytest.raises(approvals.ReviewError, match="verdict"):
        approvals.review(cfg, iid, "maybe", "x", root=root, desktop=desk)
    v = approvals.review(cfg, iid, "changes", "The voice is too fast.", "Sara", root=root, desktop=desk, now=NOW)
    assert v["status"] == "changes" and v["last_review"]["by"] == "Sara" and v["last_review"]["comment"] == "The voice is too fast."
    v = approvals.review(cfg, iid, "approved", root=root, desktop=desk, now=NOW)
    assert v["status_label"] == "Approved" and len(v["reviews"]) == 2


def test_approved_goes_into_the_calendar_once_and_comes_out_when_taken_back(cfg, world):
    root, desk = world
    fake = FakePostiz()
    pz = social.Postiz("http://localhost:4007", "KEY", fake)
    main = approvals.item_id("educational", "How RAG lets AI read your documents - s01 (pjcd6cf51f0).mp4")
    approvals.review(cfg, main, "approved", root=root, desktop=desk)
    cal = approvals.after_review(cfg, main, "approved", root=root, desktop=desk, pz=pz, now=NOW, complete=fake_complete)
    assert cal["state"] == "added" and set(cal["platforms"]) == {"linkedin", "youtube", "x"}
    creates = fake.creates()
    assert all(c["type"] == "draft" for c in creates) and len([r for r in fake.reqs if r[1] == "/upload"]) == 1
    yt = next(c for c in creates if c["posts"][0]["settings"]["__type"] == "youtube")["posts"][0]["settings"]
    assert yt["title"] == "How RAG lets AI read your documents" and yt["type"] == "public"
    assert [t["value"] for t in yt["tags"]] == ["AI", "RAG", "Shorts"]
    li = next(c for c in creates if c["posts"][0]["settings"]["__type"] == "linkedin")
    assert li["date"] == "2026-12-04T20:30:00.000Z"  # next LinkedIn slot: Fri 15:30 ET
    log = [json.loads(x) for x in (root / "runs_app" / "calendar_posts.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {e["source"] for e in log} == {"Educational short: How RAG lets AI read your documents"}
    assert social.content_type("linkedin", {}, [{"kind": "video"}], log[0]["source"]) == "lesson"
    assert sorted(social.sent_record(root / "runs_app" / "pjcd6cf51f0", "s01")) == ["linkedin", "x", "youtube"]
    # the other version of the same short: approved too, but the short is already in the calendar
    other = approvals.item_id("educational", "How RAG lets AI read your documents - s01 (pjcd6cf51f0) (Claude doodles only).mp4")
    approvals.review(cfg, other, "approved", root=root, desktop=desk)
    cal2 = approvals.add_to_calendar(cfg, other, root=root, desktop=desk, pz=pz, now=NOW, complete=fake_complete)
    assert len(fake.creates()) == 3 and "already in the calendar" in cal2["message"]
    # taken back: the drafts go, except one the owner marked as posted
    approvals.set_posted(cfg, main, "x", True, root=root, desktop=desk, now=NOW)
    approvals.review(cfg, main, "rejected", "Wrong topic for this week.", root=root, desktop=desk)
    cal3 = approvals.after_review(cfg, main, "rejected", root=root, desktop=desk, pz=pz)
    assert sorted(fake.deletes()) == sorted(cal["platforms"][p]["postiz"][0]["postId"] for p in ("linkedin", "youtube"))
    assert "kept, marked as posted: X" in cal3["message"]
    assert sorted(social.sent_record(root / "runs_app" / "pjcd6cf51f0", "s01")) == ["x"]


def test_a_missing_lane_is_reported_not_fatal(cfg, world):
    root, desk = world
    pz = social.Postiz("http://localhost:4007", "KEY", FakePostiz(idents=("linkedin", "x")))
    iid = approvals.item_id("educational", "How RAG lets AI read your documents - s01 (pjcd6cf51f0).mp4")
    cal = approvals.add_to_calendar(cfg, iid, root=root, desktop=desk, pz=pz, now=NOW, complete=fake_complete)
    assert cal["state"] == "added" and "no YouTube lane" in cal["message"]


def test_an_unknown_file_fails_with_a_reason(cfg, world):
    root, desk = world
    (desk / "Finalized Shorts" / "Some renamed clip.mp4").write_bytes(b"D")
    iid = approvals.item_id("finalized", "Some renamed clip.mp4")
    cal = approvals.add_to_calendar(cfg, iid, root=root, desktop=desk, pz=social.Postiz("http://x", "KEY", FakePostiz()), now=NOW,
                                    complete=fake_complete)  # fmt: skip
    assert cal["state"] == "failed" and "which Shorts Studio short" in cal["message"]


def test_posted_marks_and_counts(cfg, world):
    root, desk = world
    iid = approvals.item_id("finalized", "Steve Jobs' 80-20 Signal Rule - Claude design, Qwen pictures.mp4")
    approvals.review(cfg, iid, "approved", root=root, desktop=desk)
    v = approvals.set_posted(cfg, iid, "instagram", True, "2026-12-05", root=root, desktop=desk)
    ig = next(p for p in v["platforms"] if p["id"] == "instagram")
    assert ig["posted"]["at"] == "2026-12-05"
    with pytest.raises(approvals.ReviewError, match="date"):
        approvals.set_posted(cfg, iid, "instagram", True, "5 Dec", root=root, desktop=desk)
    s = approvals.summary(approvals.items(cfg, root, desk))
    assert s["waiting"] == 2 and s["approved"] == 1 and s["posted"] == 1 and s["to_post"] == 3
    v = approvals.set_posted(cfg, iid, "instagram", False, root=root, desktop=desk)
    assert not next(p for p in v["platforms"] if p["id"] == "instagram")["posted"]
    (desk / "Finalized Shorts" / "Steve Jobs' 80-20 Signal Rule - Claude design, Qwen pictures.mp4").unlink()
    gone = _by_name(cfg, root, desk)["Steve Jobs' 80-20 Signal Rule - Claude design, Qwen pictures.mp4"]
    assert not gone["present"] and gone["status"] == "approved"  # reviewed videos stay on the timeline


def test_the_supervisor_edits_a_caption_and_the_calendar_draft_is_replaced(cfg, world):
    """OWNER 2026-12-04: a caption the supervisor changes is saved for the short and, when it is already a draft in the
    calendar, the draft is replaced (same time; new one made first, then the old one deleted). Posted ones never change."""
    root, desk = world
    fake = FakePostiz()
    pz = social.Postiz("http://localhost:4007", "KEY", fake)
    iid = approvals.item_id("educational", "How RAG lets AI read your documents - s01 (pjcd6cf51f0).mp4")
    caps = approvals.captions(cfg, iid, root=root, desktop=desk, complete=fake_complete)
    by = {c["platform"]: c for c in caps["platforms"]}
    assert list(by) == ["linkedin", "youtube", "x"] and by["youtube"]["title"] == TEXTS["youtube_title"] and not by["x"]["in_calendar"]
    # not approved yet: saved, used later
    out = approvals.set_caption(cfg, iid, "linkedin", "A better LinkedIn post.\n\n#ai", by="Sara", pz=pz, root=root, desktop=desk)
    assert out["calendar"] == "saved" and fake.creates() == []
    assert social.write_texts(cfg, "pjcd6cf51f0", "s01", root=root, complete=fake_complete)["linkedin"] == "A better LinkedIn post.\n\n#ai"
    with pytest.raises(approvals.ReviewError, match="280"):
        approvals.set_caption(cfg, iid, "x", "x" * 300, pz=pz, root=root, desktop=desk)
    with pytest.raises(approvals.ReviewError, match="not one of"):
        approvals.set_caption(cfg, iid, "reddit", None, "A title", pz=pz, root=root, desktop=desk)
    # approved: the drafts use the edited caption
    approvals.review(cfg, iid, "approved", root=root, desktop=desk)
    cal = approvals.add_to_calendar(cfg, iid, root=root, desktop=desk, pz=pz, now=NOW, complete=fake_complete)
    li = next(c for c in fake.creates() if c["posts"][0]["settings"]["__type"] == "linkedin")
    assert "A better LinkedIn post." in li["posts"][0]["value"][0]["content"]
    old_x = cal["platforms"]["x"]["postiz"][0]["postId"]
    # edited after approval: a new X draft at the same time, the old one deleted
    out = approvals.set_caption(cfg, iid, "x", "Sharper X post. #ai", by="Sara", pz=pz, root=root, desktop=desk)
    assert out["calendar"] == "updated" and fake.deletes() == [old_x]
    new_x = fake.creates()[-1]
    x_first = next(c for c in fake.creates() if c["posts"][0]["settings"]["__type"] == "x")
    assert new_x["date"] == x_first["date"] and "Sharper X post." in new_x["posts"][0]["value"][0]["content"]
    rec = approvals._load(root)[iid]
    assert rec["calendar"]["platforms"]["x"]["postiz"][0]["postId"] != old_x and [e["platform"] for e in rec["caption_edits"]] == ["linkedin", "x"]
    assert social.sent_record(root / "runs_app" / "pjcd6cf51f0", "s01")["x"]["text"] == "Sharper X post. #ai"
    # the YouTube title too; and a posted platform is saved but not touched in the calendar
    n = len(fake.creates())
    approvals.set_posted(cfg, iid, "youtube", True, root=root, desktop=desk, now=NOW)
    out = approvals.set_caption(cfg, iid, "youtube", "New description.\n#AI", "A new title", pz=pz, root=root, desktop=desk)
    assert out["calendar"] == "posted" and len(fake.creates()) == n


def test_videos_start_under_review_and_can_go_back_there(tmp_path):
    """OWNER 2026-12-08: "an option for under review, so that the videos are under review first"."""
    from pipeline.config import Config

    desk, root = tmp_path / "Desktop", tmp_path / "root"
    (desk / "Educational Shorts").mkdir(parents=True)
    (desk / "Educational Shorts" / "What is RAG - s01 (pjcd6cf51f0).mp4").write_bytes(b"x")
    cfg = Config()
    iid = next(iter(approvals.scan(root, desk)))
    assert approvals.items(cfg, root=root, desktop=desk)[0]["status_label"] == "Under review"
    with pytest.raises(approvals.ReviewError, match="comment is needed"):
        approvals.review(cfg, iid, "changes", "", "Sup", root=root, desktop=desk)
    approvals.review(cfg, iid, "changes", "Say n8n right", "Sup", root=root, desktop=desk)
    out = approvals.reopen(cfg, iid, "Fixed: n8n said \"right\"", root=root, desktop=desk)  # fixed -> its own category
    assert out["status"] == "fixed" and out["status_label"] == "Fixed, check again"
    last = approvals._load(root)[iid]["reviews"][-1]
    assert last["verdict"] == "fixed" and last["comment"] == "n8n said right"  # plain: no Fixed:, no quote marks
    approvals.reopen(cfg, iid, "and the title", root=root, desktop=desk)  # fixed again before the supervisor looked: a new note
    assert [r["comment"] for r in approvals._load(root)[iid]["reviews"][-2:]] == ["n8n said right", "and the title"]
    assert approvals.summary(approvals.items(cfg, root=root, desktop=desk))["fixed"] == 1
    approvals.review(cfg, iid, "approved", "", "Sup", root=root, desktop=desk)
    assert approvals.reopen(cfg, iid, "caption", root=root, desktop=desk) is None  # an approved video stays approved
    out = approvals.review(cfg, iid, "waiting", "", "Sup", root=root, desktop=desk)  # back under review by hand, no comment needed
    assert out["status"] == "waiting" and out["status_label"] == "Under review"


def test_words_the_voice_check_could_not_fix_are_shown(tmp_path):
    """OWNER 2026-12-09: stage 06's said_wrong reaches the review panel ("Voice check, please listen to ...")."""
    run = tmp_path / approvals.APP_RUNS / "pjcd6cf51f0"
    run.mkdir(parents=True)
    (run / "assets.json").write_text(json.dumps({"shorts": [{"short_id": "s01", "said_wrong": ["Sonnet (16.9s, heard SANA)"]}]}))
    assert approvals.said_wrong("pjcd6cf51f0|s01", root=tmp_path) == ["Sonnet (16.9s, heard SANA)"]
    assert approvals.said_wrong("pjcd6cf51f0|s02", root=tmp_path) == [] and approvals.said_wrong("", root=tmp_path) == []
