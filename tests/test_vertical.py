"""Instagram's 9:16 copies of 4:5 videos (pipeline/vertical.py). No real rendering: HyperFrames is a fake."""

import json
import os
import time

from pipeline import gallery, vertical


def _video(tmp_path, name, w, h, cache):
    f = tmp_path / "desk" / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"mp4" * 100)
    cache.mkdir(parents=True, exist_ok=True)
    (cache / f"{gallery._key(f)}.json").write_text(json.dumps({"duration": 10.0, "width": w, "height": h}), encoding="utf-8")
    return f


def _run(tmp_path, sid="s01", stale=False):
    d = tmp_path / "runs_app" / "pjabc123def"
    for sub in ("project", "project_4x5"):
        p = d / "house" / sid / sub
        p.mkdir(parents=True, exist_ok=True)
        (p / "index.html").write_text("<html></html>", encoding="utf-8")
    if stale:  # the 9:16 project an hour older than the 4:5 one
        old = time.time() - 3600
        os.utime(d / "house" / sid / "project" / "index.html", (old, old))
    return d


def _fake_render(calls):
    def run(cmd, **kw):
        calls.append((cmd, kw.get("cwd")))
        out = cmd[cmd.index("--output") + 1]
        with open(out, "wb") as fh:
            fh.write(b"rendered")

        class R:
            returncode, stdout, stderr = 0, "", ""

        return R()

    return run


def test_a_9x16_video_is_used_as_it_is(tmp_path):
    cache = tmp_path / "cache"
    f = _video(tmp_path, "Lesson - s01 (pjabc123def).mp4", 1080, 1920, cache)
    assert vertical.is_vertical(f, cache)
    assert vertical.ready(f, cache) == f
    assert vertical.state(f, cache, tmp_path) == "same"


def test_a_4x5_video_without_its_9x16_project_has_no_copy(tmp_path):
    cache = tmp_path / "cache"
    f = _video(tmp_path, "Project - s01 (pjabc123def).mp4", 1080, 1350, cache)
    assert not vertical.is_vertical(f, cache)
    assert vertical.ready(f, cache) is None
    assert vertical.state(f, cache, tmp_path) == "none"  # no run folder, nothing to render


def test_make_renders_the_9x16_project(tmp_path):
    cache = tmp_path / "cache"
    f = _video(tmp_path, "Project - s01 (pjabc123def).mp4", 1080, 1350, cache)
    d = _run(tmp_path)
    calls = []
    out = vertical.make(f, d, "s01", cache, run=_fake_render(calls))
    assert out == vertical.copy_file(f, cache) and out.read_bytes() == b"rendered"
    assert calls and calls[0][1] == str(d / "house" / "s01" / "project")  # the 9:16 project, not project_4x5
    assert vertical.ready(f, cache) == out
    assert vertical.make(f, d, "s01", cache, run=_fake_render(calls)) == out and len(calls) == 1  # made once per version


def test_a_stale_9x16_project_is_not_rendered(tmp_path):
    cache = tmp_path / "cache"
    f = _video(tmp_path, "Project - s01 (pjabc123def).mp4", 1080, 1350, cache)
    d = _run(tmp_path, stale=True)
    calls = []
    assert vertical.make(f, d, "s01", cache, run=_fake_render(calls)) is None
    assert not calls


def test_later_queues_a_4x5_video_with_a_project(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    f = _video(tmp_path, "Project - s01 (pjabc123def).mp4", 1080, 1350, cache)
    _run(tmp_path)
    made = []
    monkeypatch.setattr(vertical, "make", lambda f, d, sid, cache=None, **k: made.append((f, d, sid)))
    monkeypatch.setattr(vertical, "BUSY", None)
    assert vertical.state(f, cache, tmp_path) == "making"
    for _ in range(50):
        if made:
            break
        time.sleep(0.05)
    assert made and made[0][2] == "s01"


def test_for_instagram_gives_the_copy(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    f = _video(tmp_path, "Project - s01 (pjabc123def).mp4", 1080, 1350, cache)
    d = _run(tmp_path)
    calls = []
    monkeypatch.setattr(vertical.subprocess, "run", _fake_render(calls))
    got = vertical.for_instagram(f, d, "s01", cache)
    assert got == vertical.copy_file(f, cache)
    sq = _video(tmp_path, "Lesson - s02 (pjabc123def).mp4", 1080, 1920, cache)
    assert vertical.for_instagram(sq, d, "s02", cache) == sq
