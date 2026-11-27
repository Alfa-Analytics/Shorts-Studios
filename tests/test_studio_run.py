"""Studio inside the pipeline: S1/S2 caching, S5 review application, variety check (no Claude, no GPU)."""

import json
import logging

import pytest

from pipeline import library, studio_pages, studio_run
from pipeline.config import load_config
from pipeline.schemas import Theme
from pipeline.schemas.studio import ArtReview
from tests.test_studio import art, graph, script, wt

LOG = logging.getLogger("t")


@pytest.fixture
def lib(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "LIB", tmp_path / "lib")
    monkeypatch.setattr(library, "INDEX", tmp_path / "lib" / "library.json")
    return tmp_path / "lib"


def test_review_rejects_broken_pictures_and_swaps_in_fixed_scenes(lib):
    g = graph()
    p = lib / "paper-boat" / "base.png"
    p.parent.mkdir(parents=True)
    p.write_bytes(b"png")
    library.add("paper-boat", "base", "a small folded paper boat", "p", 1, "cutout", 0.4, "m", file=p)
    fix = g.scenes[1].model_copy(update={"template": "hero", "start": 99.0, "voice": "changed"})  # timing/voice are restored
    rv = ArtReview(scores=[{"scene": 1, "score": 2, "problems": ["garbled letters on the hull"], "reject_assets": ["obj1"]},
                           {"scene": 2, "score": 2, "problems": ["cramped"]}, {"scene": 3, "score": 4}],
                   fixes=[fix, g.scenes[2].model_copy(update={"template": "quote"})], summary="s")  # fmt: skip
    new, done = studio_run.apply_review(g, rv, 3, art(), wt(), script(), LOG)
    assert done["replaced"] == [2] and new.scenes[1].template == "hero"
    assert new.scenes[1].start == g.scenes[1].start and new.scenes[1].voice == g.scenes[1].voice
    assert new.scenes[2].template == g.scenes[2].template  # scene 3 scored 4: its "fix" is ignored
    assert done["rejected"] and library.find("paper-boat", "base", "a small folded paper boat") is None


def test_review_drops_a_fix_that_breaks_the_rules(lib):
    g = graph()
    bad = g.scenes[1].model_copy(update={"transition_in": "crack-split"})  # not one of the theme's transitions
    rv = ArtReview(scores=[{"scene": 2, "score": 1}], fixes=[bad], summary="s")
    new, done = studio_run.apply_review(g, rv, 3, art(), wt(), script(), LOG)
    assert done["replaced"] == [] and done["dropped"] and new.scenes[1].transition_in == g.scenes[1].transition_in


def test_plan_is_cached_by_its_inputs(tmp_path, monkeypatch):
    import pipeline.studio as studio

    calls = {"art": 0, "graph": 0}

    def fake_art(*a, **k):
        calls["art"] += 1
        return art()

    def fake_board(*a, **k):
        calls["graph"] += 1
        return graph(), []

    monkeypatch.setattr(studio, "art_direction", fake_art)
    monkeypatch.setattr(studio, "storyboard", fake_board)
    monkeypatch.setattr(studio, "remember_metaphor", lambda *a: None)
    cfg = load_config()
    run_dir = tmp_path / "vid"
    sh = None
    p1 = studio_run.plan(cfg, run_dir, script(), sh, "ep", wt(), LOG)
    p2 = studio_run.plan(cfg, run_dir, script(), sh, "ep", wt(), LOG)
    assert calls == {"art": 1, "graph": 1} and p2["reused"] == ["S1", "S2"] and p1["graph"].metaphor == p2["graph"].metaphor
    w2 = wt()
    w2.words[0].start += 0.05  # new voice timings -> new storyboard, same art direction
    studio_run.plan(cfg, run_dir, script(), sh, "ep", w2, LOG)
    assert calls == {"art": 1, "graph": 2}
    assert json.loads((run_dir / "studio" / "s01" / "inputs.json").read_text())["graph"]


def test_variety_counts_visible_differences():
    from pipeline.theme import load_presets

    pres = list(load_presets().values())
    a = {"metaphor": "a paper boat", "theme": pres[0]}
    same = {"metaphor": "a paper boat", "theme": Theme.model_validate(pres[0].model_dump())}
    other = {"metaphor": "a sand timer", "theme": pres[1]}
    assert studio_pages.differences(a, same) == []
    assert "metaphor" in studio_pages.differences(a, other) and len(studio_pages.differences(a, other)) >= 3


def test_review_loop_keeps_the_best_round(tmp_path, monkeypatch):
    from pipeline import llm
    from pipeline.schemas import Scripts

    run_dir = tmp_path / "vid"
    sdir = run_dir / "studio" / "s01"
    sdir.mkdir(parents=True)
    (run_dir / "audio").mkdir()
    (run_dir / "audio" / "s01.words.json").write_text(wt().model_dump_json(), encoding="utf-8")
    sc = script()
    (run_dir / "scripts.json").write_text(json.dumps({"scripts": [sc.model_dump()]}), encoding="utf-8")
    monkeypatch.setattr("pipeline.runner.read_model", lambda path, model, **k: Scripts.model_construct(scripts=[sc]) if model is Scripts
                        else model.model_validate_json(path.read_text(encoding="utf-8")))  # fmt: skip
    (sdir / "art_direction.json").write_text(art().model_dump_json(), encoding="utf-8")
    (sdir / "scene_graph.json").write_text(graph().model_dump_json(), encoding="utf-8")
    mp4 = run_dir / "s01.mp4"
    mp4.write_bytes(b"v0")

    def fake_frames(m, g, out, width=540):
        out.mkdir(parents=True, exist_ok=True)
        f = out / "sc01.jpg"
        f.write_bytes(b"jpg")
        return [f]

    means = iter([(2, 4), (2, 5), (1, 4)])  # scene 1 stays weak; round 1 scores best

    def fake_complete(*a, **k):
        m, other = next(means)
        fix = graph().scenes[0].model_copy(update={"muted_reading": f"try {other}"})
        return ArtReview(scores=[{"scene": 1, "score": m}, {"scene": 2, "score": other}, {"scene": 3, "score": 4}], fixes=[fix], summary="s")

    renders = []

    def rebuild(g):
        renders.append(g)
        mp4.write_bytes(f"v{len(renders)}".encode())
        return mp4

    monkeypatch.setattr(studio_run, "scene_frames", fake_frames)
    monkeypatch.setattr(llm, "complete", fake_complete)
    cfg = load_config()  # this test scripts exactly 2 fix rounds at min score 3 (the "fast" preset)
    cfg = cfg.model_copy(update={"studio": cfg.studio.model_copy(update={"quality": "fast", "review_rounds": 2, "min_score": 3})})
    rec = studio_run.review_loop(cfg, run_dir, "s01", mp4, rebuild, LOG)
    assert [r["mean"] for r in rec["rounds"]] == [3.33, 3.67, 3.0] and len(renders) == 2
    assert rec["kept_round"] == 1 and mp4.read_bytes() == b"v1"  # the best version is put back
    assert json.loads((sdir / "scene_graph.json").read_text())["scenes"][0]["muted_reading"] == "try 4"


def test_focus_scenes_keeps_only_the_lowest():
    rv = ArtReview(scores=[{"scene": 1, "score": 3}, {"scene": 2, "score": 1}, {"scene": 3, "score": 2}, {"scene": 4, "score": 5}],
                   fixes=[], summary="s")  # fmt: skip
    assert studio_run.focus_scenes(rv, 4) == {1, 2, 3}
    assert studio_run.focus_scenes(rv, 4, focus=2) == {2, 3}


def test_review_stops_when_a_round_does_not_help(tmp_path, monkeypatch):
    from pipeline import llm
    from pipeline.schemas import Scripts

    run_dir = tmp_path / "run"
    sdir = studio_run.studio_dir(run_dir, "s01")
    sdir.mkdir(parents=True)
    (run_dir / "audio").mkdir(parents=True)
    (run_dir / "audio" / "s01.words.json").write_text(wt().model_dump_json(), encoding="utf-8")
    sc = script()
    monkeypatch.setattr("pipeline.runner.read_model", lambda path, model, **k: Scripts.model_construct(scripts=[sc]) if model is Scripts
                        else model.model_validate_json(path.read_text(encoding="utf-8")))  # fmt: skip
    (sdir / "art_direction.json").write_text(art().model_dump_json(), encoding="utf-8")
    (sdir / "scene_graph.json").write_text(graph().model_dump_json(), encoding="utf-8")
    mp4 = run_dir / "s01.mp4"
    mp4.write_bytes(b"v0")

    def fake_frames(m, g, out, width=540):
        out.mkdir(parents=True, exist_ok=True)
        f = out / "sc01.jpg"
        f.write_bytes(b"jpg")
        return [f]

    means = iter([(2, 4), (2, 4), (1, 5)])  # round 1 does not beat round 0: no round 2

    def fake_complete(*a, **k):
        m, other = next(means)
        fix = graph().scenes[0].model_copy(update={"muted_reading": f"try {m}{other}"})
        return ArtReview(scores=[{"scene": 1, "score": m}, {"scene": 2, "score": other}, {"scene": 3, "score": 4}], fixes=[fix], summary="s")

    renders = []

    def rebuild(g):
        renders.append(g)
        mp4.write_bytes(f"v{len(renders)}".encode())
        return mp4

    monkeypatch.setattr(studio_run, "scene_frames", fake_frames)
    monkeypatch.setattr(llm, "complete", fake_complete)
    cfg = load_config()
    cfg = cfg.model_copy(update={"studio": cfg.studio.model_copy(update={"quality": "fast", "review_rounds": 3, "min_score": 3,
                                                                         "review_min_gain": 0.1})})  # fmt: skip
    rec = studio_run.review_loop(cfg, run_dir, "s01", mp4, rebuild, LOG)
    assert [r["mean"] for r in rec["rounds"]] == [3.33, 3.33] and len(renders) == 1 and "stopped" in rec
    assert rec["kept_round"] == 1


def test_hybrid_draws_things_with_markings_and_hands():
    g = graph()
    g.scenes[0].layers[2] = g.scenes[0].layers[2].model_copy(update={"asset_query": "a polished roulette wheel, three-quarter view"})
    g.scenes[2].layers[1] = g.scenes[2].layers[1].model_copy(update={"asset_query": "an anonymous hand holding a paper boat"})
    r = studio_run.route_marked(g, LOG)
    assert r.scenes[0].layers[2].type == "illustration" and r.scenes[2].layers[1].type == "illustration"
    assert r.scenes[1].layers[1].type == "cutout"  # a plain physical thing stays a render


def test_hybrid_draws_everything_when_flux_cannot_run(tmp_path, monkeypatch):
    import pipeline.studio_render as sr
    import pipeline.svgart as svgart

    drawn = []

    def fake_draw(cfg, needed, log, brief):
        drawn.extend(n["key"] for n in needed)
        svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 1000"><g><rect/><circle/><path d="M0 0"/><ellipse/></g></svg>'
        return {(n["key"], library.vkey(n["variant"], n["query"])): svg for n in needed}

    def broken_flux(*a, **k):
        raise RuntimeError("worker image/generate.py exited with 1: operator torchvision::nms does not exist")

    monkeypatch.setattr(svgart, "draw_assets", fake_draw)
    monkeypatch.setattr(sr, "make_assets", broken_flux)
    cfg = load_config()
    audio = tmp_path / "v.wav"
    audio.write_bytes(b"RIFF")
    info = studio_run.build(cfg, tmp_path / "vid", "s01", art(), graph(), wt(), audio, None, tmp_path / "proj", LOG)
    assert info["placeholders"] == [] and {"paper-boat", "empty-pond"} <= set(drawn)
