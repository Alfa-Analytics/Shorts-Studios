"""OWNER 2026-12-23: "there should be an option to download the videos in different aspect ratios" (pipeline/aspect.py)."""

import json
from pathlib import Path

import pytest

from pipeline import aspect, gallery, vertical


@pytest.fixture
def video(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    f = tmp_path / "Desktop" / "LinkedIn Project Shorts" / "Six countries - s01 (pjb081f6b1a).mp4"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"MP4")
    size = {"w": 1080, "h": 1350}
    monkeypatch.setattr(gallery, "_probe", lambda f, c: {"width": size["w"], "height": size["h"], "duration": 60})
    monkeypatch.setattr(vertical, "ready", lambda f, c=None, r=None: None)  # no Instagram copy yet
    monkeypatch.setattr(vertical, "queued", lambda f: False)
    return f, cache, size


def test_the_videos_own_ratio_downloads_as_it_is(video):
    f, cache, size = video
    assert aspect.native(f, cache) == "4x5" and aspect.ready(f, "4x5", cache) == f
    assert aspect.states(f, cache) == {"9x16": "can", "4x5": "same", "1x1": "can", "16x9": "can"}
    size.update(w=1920, h=1080)
    assert aspect.native(f, cache) == "16x9"
    size.update(w=1000, h=700)
    assert aspect.native(f, cache) is None


def test_a_made_copy_is_ready_and_named_after_the_video(video):
    f, cache, _ = video
    out = aspect.copy_file(f, "1x1", cache)
    out.parent.mkdir(parents=True)
    out.write_bytes(b"SQ")
    assert aspect.ready(f, "1x1", cache) == out and aspect.state(f, "1x1", cache) == "ready"
    assert aspect.download_name(f, "1x1") == "Six countries - s01 (pjb081f6b1a) (1x1).mp4"


def test_916_is_the_instagram_copy(video, monkeypatch, tmp_path):
    f, cache, _ = video
    ig = tmp_path / "ig.white.mp4"
    monkeypatch.setattr(vertical, "ready", lambda f, c=None, r=None: ig)
    assert aspect.ready(f, "9x16", cache) == ig and aspect.state(f, "9x16", cache) == "ready"


def test_a_short_with_a_design_is_rebuilt_in_that_frame(video, monkeypatch, tmp_path):
    f, cache, _ = video
    run_dir = tmp_path / "runs_app" / "pjb081f6b1a"
    monkeypatch.setattr(aspect, "design_of", lambda f, root=None: (run_dir, "s01"))
    built = []

    def rebuild(rd, sid, ratio, tmp):
        built.append((rd, sid, ratio))
        p = tmp_path / f"project_{ratio}"
        p.mkdir()
        (p / "index.html").write_text("x")
        return p

    monkeypatch.setattr(aspect, "rebuild", rebuild)
    monkeypatch.setattr(vertical, "apply_short_cut", lambda full, out, rd, sid: full.replace(out))

    def run(cmd, **kw):
        assert Path(kw["cwd"]).name == "project_16x9" and "render" in cmd
        Path(cmd[cmd.index("--output") + 1]).write_bytes(b"WIDE")
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    out = aspect.make(f, "16x9", cache, run=run)
    assert out == aspect.copy_file(f, "16x9", cache) and out.read_bytes() == b"WIDE" and built == [(run_dir, "s01", "16x9")]
    assert not list(out.parent.glob("*.part.mp4")) and not list(out.parent.glob("*.run"))


def test_a_video_without_a_design_is_fitted_by_ffmpeg(video, monkeypatch):
    f, cache, _ = video
    monkeypatch.setattr(aspect, "design_of", lambda f, root=None: None)
    seen = []

    def run(cmd, **kw):
        seen.append(cmd)
        Path(cmd[-1]).write_bytes(b"FIT")
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    out = aspect.make(f, "1x1", cache, run=run)
    assert out.read_bytes() == b"FIT"
    vf = seen[0][seen[0].index("-filter_complex") + 1]
    assert "scale=1080:1080:force_original_aspect_ratio=decrease" in vf and "gblur" in vf  # whole video, blurred fill, no crop


def test_asking_queues_one_copy_at_a_time(video, monkeypatch):
    f, cache, _ = video
    made = []
    monkeypatch.setattr(aspect, "make", lambda f, r, c=None, root=None: made.append(r))
    monkeypatch.setattr(aspect.threading, "Thread", lambda target, args, **kw: type("T", (), {"start": lambda s: None})())
    assert aspect.later(f, "1x1", cache) == "making" and aspect.later(f, "1x1", cache) == "making"
    assert aspect._QUEUE == [(f, "1x1")] and aspect.state(f, "1x1", cache) == "making"
    assert aspect.later(f, "4x5", cache) == "same" and aspect._QUEUE == [(f, "1x1")]  # its own size needs no copy
    aspect._drain(cache, Path("."))
    assert made == ["1x1"] and aspect._QUEUE == []


def test_design_of_skips_full_screen_designs(tmp_path, monkeypatch):
    run_dir = tmp_path / "pjb081f6b1a"
    hd = run_dir / "house" / "s01"
    hd.mkdir(parents=True)
    monkeypatch.setattr(vertical, "source_of", lambda f, root=None: (run_dir, "s01"))
    (hd / "plan.json").write_text(json.dumps({"look": {"format": "explainer"}}))
    assert aspect.design_of(Path("x.mp4")) == (run_dir, "s01")
    (hd / "plan.json").write_text(json.dumps({"look": {"format": "fullscreen"}}))
    assert aspect.design_of(Path("x.mp4")) is None
