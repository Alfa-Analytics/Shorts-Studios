"""Instagram's 9:16 copies of 4:5 videos (pipeline/vertical.py). No real rendering: HyperFrames is a fake."""

import json
import os
import time
from pathlib import Path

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


def test_a_9x16_video_without_a_design_is_used_as_it_is(tmp_path):
    cache = tmp_path / "cache"
    f = _video(tmp_path, "Lesson - s01 (pjabc123def).mp4", 1080, 1920, cache)
    assert vertical.is_vertical(f, cache)
    assert vertical.ready(f, cache, tmp_path) == f
    assert vertical.state(f, cache, tmp_path) == "same"


def test_a_9x16_lesson_with_a_design_gets_its_own_safe_copy(tmp_path, monkeypatch):
    # OWNER 2026-12-21: words kept off the edges on Instagram, educational videos too
    cache = tmp_path / "cache"
    f = _video(tmp_path, "Lesson - s01 (pjabc123def).mp4", 1080, 1920, cache)
    d = tmp_path / "runs_app" / "pjabc123def"
    (d / "house" / "s01" / "project").mkdir(parents=True)
    (d / "house" / "s01" / "project" / "index.html").write_text("<html></html>", encoding="utf-8")
    monkeypatch.setattr(vertical, "source_of", lambda f, root=None: (d, "s01"))
    assert vertical.ready(f, cache, tmp_path) is None  # not the zooming original
    calls = []
    out = vertical.make(f, d, "s01", cache, run=_fake_render(calls))
    assert out == vertical.copy_file(f, cache) and f".{vertical.COPY_TAG}." in out.name
    assert vertical.ready(f, cache, tmp_path) == out
    assert vertical.state(f, cache, tmp_path) == "ready"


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
    (d / "house" / "s01" / "project" / "index.html").write_text("<html>9x16</html>", encoding="utf-8")
    seen = []

    def render(cmd, **kw):
        seen.append((Path(kw["cwd"]) / "index.html").read_text(encoding="utf-8"))  # the folder it renders from
        return _fake_render(calls)(cmd, **kw)

    calls = []
    out = vertical.make(f, d, "s01", cache, run=render)
    assert out == vertical.copy_file(f, cache) and out.read_bytes() == b"rendered"
    assert seen == ["<html>9x16</html>"]  # a copy of the 9:16 project, not project_4x5
    assert not Path(calls[0][1]).exists()  # the safe-box copy of the design is deleted afterwards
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


# a real scene host from pipeline/house.py's index.html (pj5ff992811), 2026-12-21
HOST = ('<div id="s03" data-composition-id="s03" data-composition-src="compositions/s03.html" data-start="7.100" '
        'data-duration="4.210" data-track-index="2" data-track-kind="graphics" data-width="1080" data-height="1920" style="z-index: 12"></div>')
BG = ('<div id="bg" data-composition-id="bg" data-composition-src="compositions/bg.html" data-start="0" data-duration="65.809" '
      'data-track-index="1" data-track-kind="graphics" data-width="1080" data-height="1920" style="z-index: 2">')


def test_safe_frame_puts_every_page_in_the_safe_box_and_keeps_the_zooms():
    # OWNER 2026-12-21: keep the zoom in / out, but the words must not reach the edges on a phone
    page = "tl.fromTo('#s03-cam',{scale:1},{scale:M.push,duration:4.210,ease:'none'},0);"
    out = vertical.safe_frame(BG + HOST + page)
    assert f'style="z-index: 12; transform: scale({vertical.SAFE_SCALE}); transform-origin: {vertical.SAFE_ORIGIN}"' in out
    assert BG in out  # the background stays full size
    caps = ('<div id="captions" data-composition-id="captions" data-composition-src="compositions/captions.html" data-start="0" '
            'data-duration="61.894" data-track-index="5" data-track-kind="captions" data-width="1080" data-height="1920" style="z-index: 800"></div>')
    assert f"transform-origin: {vertical.CAPTION_ORIGIN}" in vertical.safe_frame(caps)  # the captions too, at their own height
    assert page in out  # the zoom itself is untouched
    assert vertical.safe_frame(out) == out  # never boxed twice
    assert vertical.safe_frame(HOST, {"s03"}) == HOST  # a full-screen picture page stays full size


def test_safe_project_leaves_the_original_alone_and_skips_full_picture_pages(tmp_path):
    src = tmp_path / "project"
    (src / "compositions").mkdir(parents=True)
    host4 = HOST.replace("s03", "s04").replace("z-index: 12", "z-index: 13")
    (src / "index.html").write_text(HOST + host4, encoding="utf-8")
    (src / "compositions" / "s03.html").write_text("tl.to('#s03-z',{scale:2.3});", encoding="utf-8")
    (src / "compositions" / "s04.html").write_text("tl.fromTo('#s04-im',{scale:1.03,x:0,y:0},{scale:1.1,x:-20,y:0});", encoding="utf-8")
    out = vertical.safe_project(src, tmp_path / "work")
    idx = (out / "index.html").read_text(encoding="utf-8")
    assert idx.count("transform: scale(") == 1 and 'id="s03"' in idx.split("transform: scale(")[0]
    assert (src / "index.html").read_text(encoding="utf-8") == HOST + host4


def test_safe_frame_still_matches_what_house_writes():
    # if pipeline/house.py changes how it writes a page's host, safe_frame() must be changed with it
    src = (Path(vertical.__file__).parent / "house.py").read_text(encoding="utf-8")
    assert """<div id="{x}" data-composition-id="{x}" data-composition-src="compositions/{x}.html" """ in src
    assert "f'style=\"z-index: {10 + k}\"></div>'" in src
    assert "-im',{{scale:1.03,x:0,y:0}}" in src
    assert 'data-track-kind="captions" data-width="{frame_w()}" data-height="{frame_h()}" style="z-index: 800"></div>' in src


def test_instagram_accent_reads_on_the_white():
    # OWNER 2026-12-22: every Instagram copy on the same white; a light accent made for a dark page is darkened
    from pipeline import theme as T

    for accent in ("#7FE0A8", "#FF8A5B", "#F2B33D", "#5FE3B8"):
        out = vertical.instagram_accent(accent)
        assert T.contrast(out, vertical.INSTAGRAM_PALETTE["bg"]) >= vertical.ACCENT_CONTRAST
    assert vertical.instagram_accent("#0F7C7A") == "#0F7C7A"  # already dark enough: unchanged


def test_instagram_palette_is_the_one_white_with_the_videos_own_accent():
    pal = vertical.instagram_palette({"look": {"palette": {"bg": "#221A2E", "ink": "#F5EFE6", "accent": "#0F7C7A", "muted": "#6E5C82", "card": "#2F2540"}}})
    assert pal == {**vertical.INSTAGRAM_PALETTE, "accent": "#0F7C7A"}


def test_white_project_recolours_a_copy_and_never_the_short(tmp_path, monkeypatch):
    from pipeline import house

    run = tmp_path / "runs_app" / "pjabc123def"
    hd = run / "house" / "s01"
    (hd / "project").mkdir(parents=True)
    (hd / "plan.json").write_text(json.dumps({"look": {"palette": {"bg": "#221A2E", "ink": "#F5EFE6", "accent": "#7FE0A8", "muted": "#6E5C82", "card": "#2F2540"}}}), encoding="utf-8")
    (hd / "overrides.json").write_text(json.dumps({"cut": {"start": 1.0}}), encoding="utf-8")
    seen = {}

    def fake_make(cfg, run_dir, sid, log, render=True, keep=False, check=True, **kw):
        seen.update(run=run_dir, keep=keep, render=render, over=json.loads((run_dir / "house" / sid / "overrides.json").read_text(encoding="utf-8")))
        (run_dir / "house" / sid / "project" / "index.html").write_text("<html>white</html>", encoding="utf-8")

    monkeypatch.setattr(house, "make", fake_make)
    monkeypatch.setattr(gallery, "_cfg", lambda: None)
    out = vertical.white_project(run, "s01", tmp_path / "tmp_run")
    assert out == tmp_path / "tmp_run" / "house" / "s01" / "project" and (out / "index.html").read_text(encoding="utf-8") == "<html>white</html>"
    assert seen["run"] == tmp_path / "tmp_run" and seen["keep"] and not seen["render"]  # the colour-edit path, no render
    assert seen["over"]["look"]["palette"]["bg"] == vertical.INSTAGRAM_PALETTE["bg"] and seen["over"]["cut"] == {"start": 1.0}
    assert json.loads((hd / "overrides.json").read_text(encoding="utf-8")) == {"cut": {"start": 1.0}}  # the short is untouched
    assert not (hd / "project" / "index.html").exists()


def test_white_project_failing_keeps_the_own_colours(tmp_path):
    run = tmp_path / "runs_app" / "pjabc123def"
    (run / "house" / "s01" / "project").mkdir(parents=True)  # no plan.json: the re-colour can't be built
    assert vertical.white_project(run, "s01", tmp_path / "tmp_run") is None


def test_phone_gives_the_copy_once_made_else_the_file(tmp_path, monkeypatch):
    from pipeline import vertical

    f = tmp_path / "Some video - s01 (abc123def45).mp4"
    f.write_bytes(b"video")
    queued = []
    monkeypatch.setattr(vertical, "later", lambda f, cache=None, root=None: queued.append(f) or True)
    assert vertical.phone(f, tmp_path) == f and queued == [f]  # not made yet: the file itself, the copy queued
    c = vertical.copy_file(f, tmp_path)
    c.parent.mkdir(parents=True, exist_ok=True)
    c.write_bytes(b"copy")
    assert vertical.phone(f, tmp_path) == c


def test_title_links_only_when_one_file_links_to_the_short(tmp_path, monkeypatch):
    from pipeline import approvals, vertical

    a, b, c = (str(tmp_path / n) for n in ("Car.mp4", "Portfolio - cards.mp4", "Portfolio - full.mp4"))
    monkeypatch.setattr(approvals, "scan", lambda root=None: {"1": {"file": a, "link": "vidA|s01"},
                                                              "2": {"file": b, "link": "vidB|s01"},
                                                              "3": {"file": c, "link": "vidB|s01"}})
    monkeypatch.setattr(vertical, "_LINKS", {"at": 0.0, "map": {}})
    m = vertical._title_links(tmp_path)
    assert m == {a.lower(): "vidA|s01"}  # two versions of one short: neither is rebuilt from the run's one design


def test_educational_shorts_are_the_phone_fit_version_themselves(tmp_path, monkeypatch):
    from pipeline import vertical

    f = tmp_path / "Educational Shorts" / "How RAG works - s01 (pjabc123def).mp4"
    f.parent.mkdir()
    f.write_bytes(b"video")
    monkeypatch.setattr(vertical, "make", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no copy of a phone-fit file")))
    assert vertical.is_phone_fit(f)
    assert vertical.ready(f, tmp_path) == f and vertical.phone(f, tmp_path) == f and vertical.for_instagram(f, cache=tmp_path) == f
    assert vertical.state(f, tmp_path, tmp_path) == "same" and vertical.later(f, tmp_path, tmp_path)


def test_phone_version_falls_back_to_the_render(tmp_path, monkeypatch):
    from pipeline import vertical

    mp4 = tmp_path / "s01.mp4"
    monkeypatch.setattr(vertical, "make", lambda *a, **k: None)
    assert vertical.phone_version(mp4, tmp_path, "s01") == mp4
    monkeypatch.setattr(vertical, "make", lambda *a, **k: tmp_path / "copy.mp4")
    assert vertical.phone_version(mp4, tmp_path, "s01") == tmp_path / "copy.mp4"
