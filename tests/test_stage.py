"""Stage style (studio.motion: stage) and top captions (studio.captions: top2): pipeline/stage.py."""

import re

from pipeline import stage, studio, studio_render
from pipeline.config import StudioCfg
from pipeline.fonts import FONTS
from pipeline.schemas import Theme
from pipeline.schemas.studio import SceneGraph
from tests.test_studio import art, script, theme, wt


def stage_graph() -> SceneGraph:
    w = wt()
    hero = lambda v: {"id": "hero", "type": "cutout", "asset_query": "a chunky glossy paper boat", "consistency_key": "paper-boat",  # noqa: E731
                      "variant": v, "motion": "none"}
    scenes = [
        {"scene": 1, "start": 0.0, "end": 3.4, "voice": "One small plan was sold as quick.", "template": "hero", "transition_in": "focus-pull",
         "muted_reading": "a boat and a plan", "layers": [hero("base"), {"id": "card", "type": "illustration", "asset_query": "a small plan card",
          "consistency_key": "plan-card", "variant": "base", "motion": "none"}, {"id": "t", "type": "text", "text": "The plan"}]},
        {"scene": 2, "start": 3.4, "end": 5.6, "voice": "It grew and grew.", "template": "big-number", "transition_in": "fold",
         "muted_reading": "it grows", "layers": [hero("base"), {"id": "chart", "type": "illustration", "asset_query": "a rising bar chart",
          "consistency_key": "growth-chart", "variant": "base", "motion": "none"},
          {"id": "tick", "type": "illustration", "asset_query": "a tick badge", "consistency_key": "tick", "variant": "base", "at": 4.6},
          {"id": "t", "type": "text", "text": "10x"}]},
        {"scene": 3, "start": 5.6, "end": w.duration_s, "voice": "Nobody planned the ending at all.", "template": "split-compare",
         "transition_in": "torn-paper", "muted_reading": "no ending", "layers": [hero("sinking"), {"id": "card", "type": "illustration",
          "asset_query": "an empty ending card", "consistency_key": "end-card", "variant": "base", "motion": "none"}]},
    ]  # fmt: skip
    return SceneGraph.model_validate({"short_id": "s01", "metaphor": "a paper boat on a pond", "scenes": scenes})


def test_defaults_stay_the_old_look():
    s = StudioCfg()
    assert s.motion == "camera" and s.captions == "kinetic3d"


def test_hero_and_roles():
    g = stage_graph()
    assert stage.hero_key(g.scenes) == "paper-boat"
    r = stage.roles(g.scenes[1], "paper-boat")
    assert r["hero"][1] == stage.HERO and set(r) == {"hero", "p0", "p1"}  # two panels side by side
    assert set(stage.roles(g.scenes[0], "paper-boat")) == {"hero", "p0"}


def test_changes_at_a_cut():
    g = stage_graph()
    a, b, c = (stage.roles(s, "paper-boat") for s in g.scenes)
    assert stage.change("hero", a["hero"], b["hero"]) == "stay"  # same state: the base never moves
    assert stage.change("hero", b["hero"], c["hero"]) == "morph"  # new state: cross-fade in place, never a flip
    assert stage.change("p0", a["p0"], c["p0"]) == "flip"  # a panel turns to its next content
    assert stage.change("p0", a["p0"], b["p0"]) == "swap"  # the panel moved (one -> two panels): sink + rise
    assert stage.change("p1", None, b["p1"]) == "in" and stage.change("p1", b["p1"], None) == "out"


def test_top_groups_and_key_word():
    w = wt()
    gs = stage.top_groups(w.words, w.duration_s)
    assert all(1 <= len(g["words"]) <= stage.TOP_MAX_WORDS for g in gs)
    assert all(g["start"] + g["duration"] <= w.duration_s + 1e-6 for g in gs)
    assert [i for g in gs for i in g["words"]] == list(range(len(w.words)))  # every word once, in order
    for g, n in zip(gs, gs[1:]):
        if g["dims"]:  # a dimmed line leaves when the line after next arrives
            assert g["leave"] >= n["start"]
        assert g["start"] < n["start"]
    from pipeline.schemas import TimedWord

    ws = [TimedWord(word=x, start=i, end=i + 0.3, sentence=0, matched=True) for i, x in enumerate("we sold 40 units".split())]
    assert stage.key_index(ws, [0, 1, 2, 3]) == 2  # the number gets the box


def test_stage_build(tmp_path):
    audio = tmp_path / "v.wav"
    audio.write_bytes(b"RIFF")
    studio_render.build_project(tmp_path / "p", stage_graph(), Theme.model_validate(theme()), wt(), audio, {}, captions="top2", motion="stage")
    idx = (tmp_path / "p" / "index.html").read_text(encoding="utf-8")
    sc1, sc2, sc3 = ((tmp_path / "p" / "compositions" / f"sc0{i}.html").read_text(encoding="utf-8") for i in (1, 2, 3))
    cap = (tmp_path / "p" / "compositions" / "captions.html").read_text(encoding="utf-8")
    assert 'id="stage-ground"' in idx and ".sc-scene { background: transparent; }" in idx and "{{" not in idx
    assert 'data-start="3.220"' in idx  # scene 2 starts one half-flip before its beat
    assert "filter:'blur(24px)'" not in sc2  # no whip-pan camera moves on the stage
    assert "y:130" in sc1  # scene 1's panel sinks away: scene 2 lays out two panels, so it is a swap, not a flip
    assert "back.out(2.2)" in sc2  # the tick pops on its cue word
    assert "scale:0.97" in sc3  # the hero's new state cross-fades in
    assert 'class="clip tcap"' in cap and 'class="hl"' in cap and "blur(10px)" in cap
    assert "ly-objlabel" not in sc1 + sc2 + sc3
    one = stage_graph()
    one.scenes[1].layers.pop(2)  # scene 2 without the tick: its one panel flips in where scene 1's was
    studio_render.build_project(tmp_path / "q", one, Theme.model_validate(theme()), wt(), audio, {}, captions="top2", motion="stage")
    q1, q2 = ((tmp_path / "q" / "compositions" / f"sc0{i}.html").read_text(encoding="utf-8") for i in (1, 2))
    assert re.search(r"rotationY:-?90", q1) and re.search(r"rotationY:-?90,filter:'blur\(8px\)'", q2)


def test_stage_files_never_hard_code_colours_or_fonts():
    for name, css in (("captions_top.html", (studio_render.TEMPLATES / "captions_top.html").read_text(encoding="utf-8")), ("stage.CSS", stage.CSS)):
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b(?![\w-])(?=[;\s\"'),])", re.sub(r"#root|#[\w-]+ \{", "", css)), name
        assert not re.search(r"\brgba?\(|\bhsla?\(", css), name
        assert not any(f in css for f in FONTS), name


def test_stage_graph_rules():
    g = stage_graph()
    assert studio.graph_problems(g, art(), wt(), script(), stage=True) == []
    g.scenes[0].layers[1].asset_query = "a floating card showing the plan"  # a panel is a card by design on the stage
    assert studio.graph_problems(g, art(), wt(), script(), literal=True, stage=True) == []
    assert any("headline" in e for e in studio.graph_problems(g, art(), wt(), script()))  # the old rules want headlines
    g.scenes[0].layers[2].text = "a whole long sentence as a label"
    g.scenes[2].layers[0].consistency_key = "other-boat"
    g.scenes[1].layers[0].consistency_key = "third-boat"
    errs = " | ".join(studio.graph_problems(g, art(), wt(), script(), stage=True))
    assert "1-3 word label" in errs and "hero `cutout` must recur" in errs


def test_stage_prompt_text_only_when_on(monkeypatch):
    from pipeline.config import load_config

    cfg = load_config()
    assert "STAGE STYLE" not in studio.mode_text(cfg, "storyboard")
    cfg.studio.motion = "stage"
    assert "STAGE STYLE" in studio.mode_text(cfg, "storyboard") and studio.images_prompt(cfg) != "studio_images_scenes.md"


def test_each_hero_state_is_its_own_drawing(tmp_path, monkeypatch):
    from pipeline import svgart
    from pipeline.studio_run import stage_states

    q = "a chunky glossy laptop"
    needed = [{"key": "laptop", "variant": v, "query": q, "kind": "illustration"} for v in ("base", "cracked bar", "gleaming bar")]
    needed.append({"key": "card", "variant": "base", "query": "a plan card", "kind": "illustration"})
    stage_states(needed)
    assert "draw" not in needed[0] and "draw" not in needed[3]  # the base state and one-state objects keep their brief
    assert needed[1]["draw"].endswith("cracked bar") and needed[2]["draw"].endswith("gleaming bar")
    paths = {svgart.cache_path(n.get("draw") or n["query"], n["kind"]) for n in needed}
    assert len(paths) == 4  # four pictures, not two


def test_big_number_sits_over_the_hero(tmp_path):
    g = stage_graph()
    g.scenes[1].layers = [g.scenes[1].layers[0], g.scenes[1].layers[3]]  # hero + number, no panel
    audio = tmp_path / "v.wav"
    audio.write_bytes(b"RIFF")
    studio_render.build_project(tmp_path / "p", g, Theme.model_validate(theme()), wt(), audio, {}, captions="top2", motion="stage")
    sc2 = (tmp_path / "p" / "compositions" / "sc02.html").read_text(encoding="utf-8")
    top = int(re.search(r'class="ly st-number" style="top:(\d+)px; font-size:(\d+)px', sc2).group(1))
    assert top < stage.HERO[1] - stage.HERO[2] / 2  # above the hero's box, never on it
