"""OWNER 2026-12-18: the News scripts tab: list the daily scripts, a recording per script, made one at a time."""

import io
import json
import types

import pytest

from pipeline import gallery, newsvideos, selfvid


def _day(root, day="2026-12-17", n=2):
    d = root / "runs_app" / "news_scripts" / day
    d.mkdir(parents=True)
    scripts = []
    for i in range(1, n + 1):
        f = f"cloud-cost-{i:02d}-story-{i}.md"
        (d / f).write_text("# x", encoding="utf-8")
        scripts.append({"title": f"Story {i}", "hook": "Hook.", "script": "word " * 150, "file": f,
                        "sources": [{"title": "A post", "url": "https://example.com/a", "source": "Blog", "n": 1}]})
    (d / "index.json").write_text(json.dumps({"domains": [{"domain": "Cloud Cost", "scripts": scripts}]}), encoding="utf-8")
    return d


def _upload(root, vid):
    selfvid.save_upload(vid, "me.mp4", io.BytesIO(b"x" * 10), 10, root=root)


class FakeStudio:
    def __init__(self):
        self.job, self.started, self.busy_why = None, [], None

    def busy(self):
        return self.busy_why

    def start_self(self, vid):
        self.started.append(vid)
        self.job = types.SimpleNamespace(video_id=vid, status="running", output="", error="")
        return 200, {}


def test_scripts_are_listed_newest_day_first_with_their_text_and_sources(tmp_path):
    _day(tmp_path, "2026-12-16", 1)
    _day(tmp_path, "2026-12-17", 2)
    items = newsvideos.scripts(tmp_path)
    assert [s["date"] for s in items] == ["2026-12-17", "2026-12-17", "2026-12-16"]
    s = items[0]
    assert s["key"] == "2026-12-17/cloud-cost-01-story-1.md" and s["title"] == "Story 1" and s["domain"] == "Cloud Cost"
    assert s["words"] == 150 and s["sources"][0]["url"] == "https://example.com/a"
    assert s["status"] == "" and s["done"] is False


def test_a_recording_goes_in_line_and_is_made_by_the_worker_one_at_a_time(tmp_path):
    _day(tmp_path)
    k1, k2 = (s["key"] for s in newsvideos.scripts(tmp_path))
    v1 = newsvideos.attach(k1, "split", "claude", root=tmp_path)
    assert selfvid.meta(selfvid.run_dir(v1, tmp_path))["template"] == "split"
    with pytest.raises(ValueError):
        newsvideos.queue(k1, root=tmp_path)  # nothing uploaded yet
    _upload(tmp_path, v1)
    newsvideos.queue(k1, root=tmp_path)
    v2 = newsvideos.attach(k2, root=tmp_path)
    assert selfvid.meta(selfvid.run_dir(v2, tmp_path))["template"] == "out"  # OWNER 2026-12-30: head out of the box
    _upload(tmp_path, v2)
    newsvideos.queue(k2, root=tmp_path)

    st = FakeStudio()
    st.busy_why = "Shorts Studio is busy"
    assert newsvideos.tick(st, tmp_path) is None and st.started == []  # waits while the owner's job runs
    st.busy_why = None
    assert newsvideos.tick(st, tmp_path) == f"started {k1}"  # the oldest first
    st.busy_why = "busy with it"
    assert newsvideos.tick(st, tmp_path) is None  # still being made: the second waits
    st.job.status, st.job.output = "done", "Story 1 (sv).mp4"
    assert newsvideos.tick(st, tmp_path) == f"made {k1}"
    st.busy_why = None
    assert newsvideos.tick(st, tmp_path) == f"started {k2}"
    assert st.started == [v1, v2]
    one = {s["key"]: s for s in newsvideos.scripts(tmp_path)}[k1]
    assert one["status"] == "made" and one["output"] == "Story 1 (sv).mp4" and one["done"] is True


def test_a_failed_video_says_why_and_can_be_uploaded_again(tmp_path):
    _day(tmp_path, n=1)
    key = newsvideos.scripts(tmp_path)[0]["key"]
    vid = newsvideos.attach(key, root=tmp_path)
    _upload(tmp_path, vid)
    newsvideos.queue(key, root=tmp_path)
    st = FakeStudio()
    newsvideos.tick(st, tmp_path)
    st.job.status, st.job.error = "failed", "the pipeline exited with code 1"
    newsvideos.tick(st, tmp_path)
    s = newsvideos.scripts(tmp_path)[0]
    assert s["status"] == "failed" and "code 1" in s["error"] and s["done"] is False
    assert newsvideos.attach(key, root=tmp_path) != vid  # a new try gets a new run


def test_after_an_app_restart_a_finished_video_counts_as_made(tmp_path):
    _day(tmp_path, n=1)
    key = newsvideos.scripts(tmp_path)[0]["key"]
    vid = newsvideos.attach(key, root=tmp_path)
    newsvideos.set_status(key, "making", tmp_path)
    out = selfvid.run_dir(vid, tmp_path) / "out"
    out.mkdir()
    (out / "s01.mp4").write_bytes(b"v")
    newsvideos.tick(FakeStudio(), tmp_path)  # a fresh Studio: no job
    assert newsvideos.scripts(tmp_path)[0]["status"] == "made"


def test_marking_done_by_hand_and_bad_keys(tmp_path):
    _day(tmp_path, n=1)
    key = newsvideos.scripts(tmp_path)[0]["key"]
    newsvideos.mark(key, True, root=tmp_path)
    assert newsvideos.scripts(tmp_path)[0]["done"] is True
    newsvideos.mark(key, False, root=tmp_path)
    assert newsvideos.scripts(tmp_path)[0]["done"] is False
    for bad in ("../../etc/passwd", "2026-12-17/../x.md", "2026-12-17/nope.md"):
        with pytest.raises(ValueError):
            newsvideos.mark(bad, True, root=tmp_path)


def test_the_tab_works_on_the_website_but_not_the_n8n_trigger():
    assert gallery.studio_allowed("GET", "/api/news-scripts")
    for p in ("/api/news-scripts/attach", "/api/news-scripts/queue", "/api/news-scripts/mark"):
        assert gallery.studio_allowed("POST", p)
    assert not gallery.studio_allowed("POST", "/api/news-scripts/run")
