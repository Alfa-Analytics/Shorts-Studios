"""Studio S1/S2 checks, motion presets, library and the layer compositor (no Claude, no GPU)."""

import json
import re
from pathlib import Path

import pytest

from pipeline import library, motion, studio, studio_render
from pipeline.schemas import Script, TimedSentence, TimedWord, WordTimings
from pipeline.schemas.studio import ArtDirection, SceneGraph
from pipeline.theme import load_presets

TEXT = "One small plan was sold as quick. It grew and grew. Nobody planned the ending at all."


def wt():
    words, t, sent = [], 0.1, 0
    for w in TEXT.split():
        words.append(TimedWord(word=w, start=round(t, 2), end=round(t + 0.3, 2), sentence=sent, matched=True))
        t += 0.45 if not w.endswith(".") else 0.9
        sent += w.endswith(".")
    return WordTimings(short_id="s01", duration_s=round(t + 0.3, 2), match_ratio=1, words=words,
                       sentences=[TimedSentence(text="x", part="body", beat=0, start=0, end=1)] * 3)  # fmt: skip


def script():
    return Script(short_id="s01", title="T", hook="One small plan was sold as quick.", body=["It grew and grew.", "a.", "b."],
                  payoff="Nobody planned the ending at all.", caption="c", hashtags=["#a"])  # fmt: skip


def theme():
    t = load_presets()["slate-and-ember"].model_dump()
    t["transitions"] = ["focus-pull", "fold", "torn-paper"]
    return t


def art(**kw):
    c = lambda n: {"name": n, "mapping": "a = b", "scene_ideas": [f"idea {i}" for i in range(6)],  # noqa: E731
                   "scores": {"clarity": 8, "visual_potential": 8, "freshness": 6}, "weakness": "w"}
    return ArtDirection.model_validate({"candidates": [c("a paper boat on a pond"), c("a sand timer on a shelf"), c("a ladder against a wall")],
                                        "chosen": 0, "why_chosen": "clear", "theme": theme()} | kw)  # fmt: skip


def graph(**over):
    w = wt()
    d = w.duration_s
    scenes = [
        {"scene": 1, "start": 0.0, "end": 3.4, "voice": "One small plan was sold as quick.", "template": "hero", "transition_in": "focus-pull",
         "muted_reading": "a small object", "layers": [{"id": "bg", "type": "texture"}, {"id": "frame", "type": "motif", "motion": "settle"},
         {"id": "obj1", "type": "cutout", "asset_query": "a small folded paper boat", "consistency_key": "paper-boat", "variant": "base",
          "motion": "pop-soft", "at": 0.2}, {"id": "label", "type": "text", "text": "the plan", "motion": "fade-up"}]},
        {"scene": 2, "start": 3.4, "end": 5.6, "voice": "It grew and grew.", "template": "big-number", "transition_in": "fold",
         "muted_reading": "it grows", "layers": [{"id": "bg", "type": "texture"}, {"id": "obj1", "type": "cutout", "asset_query": "a large paper boat",
          "consistency_key": "paper-boat", "variant": "huge", "motion": "scale-in"},
         {"id": "line1", "type": "svg", "svg_d": "M200 900 Q540 700 880 900", "stroke": "line", "motion": "draw-on"},
         {"id": "num", "type": "text", "text": "10 TIMES BIGGER"}]},
        {"scene": 3, "start": 5.6, "end": d, "voice": "Nobody planned the ending at all.", "template": "split-compare", "transition_in": "torn-paper",
         "muted_reading": "no ending", "layers": [{"id": "bg", "type": "texture"}, {"id": "obj1", "type": "cutout", "asset_query": "an empty pond",
          "consistency_key": "empty-pond", "variant": "base", "motion": "settle"}, {"id": "label", "type": "text", "text": "no end"}]},
    ]  # fmt: skip
    data = {"short_id": "s01", "metaphor": "a paper boat on a pond", "scenes": scenes}
    return SceneGraph.model_validate(json.loads(json.dumps(data)) | over)


def test_good_graph_has_no_problems():
    assert studio.graph_problems(graph(), art(), wt(), script()) == []


def test_graph_rules():
    g = graph()
    g.scenes[1].end = 5.0  # gap
    g.scenes[2].layers[1].asset_query = "a smiling face portrait"
    g.scenes[0].layers[3].text = "far too many words here for one headline"
    g.scenes[1].transition_in = "crack-split"
    errs = " | ".join(studio.graph_problems(g, art(), wt(), script()))
    for needle in ("no gaps", "no faces", "2-6 word headline", "not one of the theme's"):
        assert needle in errs, needle


def test_fix_timing_removes_overlaps_and_covers_the_voice():
    g = graph()
    g.scenes[1].start = 1.0  # overlaps scene 1
    g.scenes[2].end = 99.0
    g.scenes[1].layers[1].at = 0.2
    f = studio.fix_timing(g, wt().duration_s)
    assert [s.start for s in f.scenes] == [0.0, 3.4, 5.6] and f.scenes[-1].end == round(wt().duration_s, 3)
    assert f.scenes[1].layers[1].at == 3.4  # moved inside its scene
    assert not any("no gaps" in e for e in studio.graph_problems(f, art(), wt(), script()))


def test_hook_within_one_second_and_svg_syntax():
    g = graph()
    g.scenes[0].layers = [g.scenes[0].layers[0], g.scenes[0].layers[3]]  # no object at all in scene 1
    g.scenes[1].layers[2].svg_d = "M0 0 L5000 5000"
    errs = " | ".join(studio.graph_problems(g, art(), wt(), script()))
    assert "hook within 1 second" in errs and "outside the 1080x1920" in errs


def test_art_problems_recent_metaphor_and_samey_candidates():
    errs = studio.art_problems(art(), "topic", {}, recent=["a paper boat on a pond"])
    assert any("recent short" in e for e in errs)
    same = art()
    same.candidates[1].name = "a paper boat on a small pond"
    assert any("variations of one world" in e for e in studio.art_problems(same, "topic", {}, recent=[]))


def test_every_motion_preset_produces_gsap():
    for m in motion.PRESETS:
        js = motion.motion_js("#x", m, 0.2, 3.0, path=(m == "draw-on"))
        assert js.startswith(("tl.", "(function", "document")), m
        assert "-=" not in js and "+=" not in js  # relative values fight other tweens


def test_draw_on_is_only_for_paths():
    assert "getTotalLength" not in motion.motion_js("#box", "draw-on", 0.2, 3.0)  # a div has no path length
    assert "getTotalLength" in motion.motion_js("#p", "draw-on", 0.2, 3.0, path=True)


def test_entrance_then_drift_do_not_overlap():
    js = motion.motion_js("#x", "settle", 1.0, 5.0)
    start_drift = float(re.findall(r",([\d.]+)\);", js)[-1])
    assert start_drift >= 1.0 + 1.1  # settle lasts 1.1 s


@pytest.fixture
def lib(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "LIB", tmp_path)
    monkeypatch.setattr(library, "INDEX", tmp_path / "library.json")
    monkeypatch.setattr(library, "EMB", tmp_path / "embeddings.json")
    return tmp_path


def test_library_roundtrip(lib):
    p = library.path_for("paper-boat", "Base", "a small folded paper boat")
    p.parent.mkdir(parents=True)
    p.write_bytes(b"png")
    library.add("paper-boat", "Base", "a small folded paper boat", "prompt", 1, "cutout", 0.4, "m", file=p)
    assert library.find("paper-boat", "base", "a folded small paper boat")["file"] == "paper-boat/base.png"  # any word order
    assert library.find("other-key", "x", "a folded small paper boat") is not None  # same description, any key
    assert library.find("paper-boat", "base", "a paper boat, sinking") is None  # a changed description is a new picture
    assert library.find("other-key", "x", "a red bicycle") is None
    assert library.tags("a small folded paper boat, seen from above") == ["boat", "folded", "paper"]


def test_rejected_picture_is_never_reused_and_gets_new_noise(lib):
    q = "a small folded paper boat"
    p = library.path_for("paper-boat", "base", q)
    p.parent.mkdir(parents=True)
    p.write_bytes(b"png")
    library.add("paper-boat", "base", q, "prompt", 1, "cutout", 0.4, "m", file=p)
    library.reject("paper-boat/base.png", "garbled letters on the hull")
    assert library.find("paper-boat", "base", q) is None
    p2 = library.path_for("paper-boat", "base", q)
    assert p2 != p and p2.name.startswith("base-")
    assert library.seed_for("paper-boat", library.rejections(q)) != library.seed_for("paper-boat")


def test_semantic_match_needs_near_identical_text_and_agreeing_image(lib):
    (lib / "k").mkdir()
    (lib / "k" / "base.png").write_bytes(b"png")
    library.add("k", "base", "q", "p", 1, "cutout", 0.4, "m", file=lib / "k" / "base.png")
    emb = {"k/base.png": {"q": [1.0, 0.0], "img": [0.3, 0.95]}}
    assert library.best_match([1.0, 0.0], "cutout", emb)[0]["file"] == "k/base.png"
    assert library.best_match([0.9, 0.436], "cutout", emb)[0] is None  # text cosine 0.90 < 0.95
    assert library.best_match([1.0, 0.0], "illustration", emb)[0] is None  # other kind
    assert library.best_match([1.0, 0.0], "cutout", emb, exclude_keys={"k"})[0] is None


def test_variants_are_made_from_the_anchor_picture(lib, monkeypatch, tmp_path):
    import logging

    jobs = []

    def fake_worker(worker, script, args, **kw):
        job = json.loads(open(args[0], encoding="utf-8").read())
        jobs.append(job)
        for it in job["items"]:
            open(it["out"], "wb").write(b"png")
        return [json.dumps({"id": it["id"], "ok": True, "seed": it["seed"], "alpha": 0.3, "px": 700}) for it in job["items"]]

    monkeypatch.setattr(studio_render, "run_worker", fake_worker)
    monkeypatch.setattr(studio_render, "free_vram_gb", lambda i: 22.0)
    needed = [{"key": "jar", "variant": "base", "query": "an empty glass jar", "kind": "cutout"},
              {"key": "jar", "variant": "circled", "query": "an empty glass jar", "kind": "cutout"},
              {"key": "jar", "variant": "full", "query": "a glass jar full of buttons", "kind": "cutout"},
              {"key": "box", "variant": "base", "query": "a cardboard box", "kind": "cutout"}]  # fmt: skip
    found = studio_render.make_assets(needed, tmp_path / "work", logging.getLogger("t"), gpu=1, search=False)
    items = {it["id"]: it for it in jobs[0]["items"]}
    jb, jf, bb = (f"jar/{library.vkey('base', 'an empty glass jar')}", f"jar/{library.vkey('full', 'a glass jar full of buttons')}",
                  f"box/{library.vkey('base', 'a cardboard box')}")  # fmt: skip
    assert set(items) == {jb, jf, bb}  # 'circled' reuses the base picture
    assert items[jf]["init"] == items[jb]["out"] + ".raw.png" and items[jf]["strength"] >= 0.9
    assert "init" not in items[bb] and items[jf]["seed"] == items[jb]["seed"]
    vk = library.vkey
    assert found[("jar", vk("circled", "an empty glass jar"))]["file"] == found[("jar", vk("base", "an empty glass jar"))]["file"]
    assert library.find("jar", "full", "a glass jar full of buttons")["made_from"] == "jar/base"


def test_hand_on_its_own_is_rejected():
    g = graph()
    g.scenes[2].layers[1].asset_query = "an anonymous adult hand reaching forward"
    assert any("hand on its own" in e for e in studio.graph_problems(g, art(), wt(), script()))
    g.scenes[2].layers[1].asset_query = "an anonymous hand in a plain sleeve holding a paper boat"
    assert not any("hand on its own" in e for e in studio.graph_problems(g, art(), wt(), script()))


MONO_CHECK = """
import sys; sys.path.insert(0, sys.argv[1]); import numpy as np; from PIL import Image; import treat
a = np.zeros((100, 100, 4), np.uint8); a[..., 3] = 255; a[..., :3] = (200, 140, 60)   # a whole warm object
a[45:55, 45:55, :3] = (230, 40, 20)                                                  # one small saturated mark
pal = dict(ink='#1d1d1f', bg_light='#efe9dc', accent='#c8402a', feature='#d9b48a')
out = np.asarray(treat.treat(Image.fromarray(a, 'RGBA'), 'mono_accent', pal).convert('RGB'), dtype=float)
sat = (out.max(-1) - out.min(-1)) / np.maximum(out.max(-1), 1)
print(round(float((sat > 0.35).mean()), 3), round(float(sat[50, 50]), 2))
"""


def test_mono_accent_keeps_only_a_small_colour_detail():
    import subprocess

    from pipeline import ROOT

    py = ROOT / "workers" / "image" / ".venv" / "Scripts" / "python.exe"
    if not py.exists():
        pytest.skip("image worker env not installed")
    r = subprocess.run([str(py), "-c", MONO_CHECK, str(ROOT / "workers" / "image")], capture_output=True, text=True)
    share, mark = map(float, r.stdout.split() or ["1", "0"])
    assert share <= 0.09, r.stderr  # the warm object went black-and-white; the colour stays in a small detail
    assert mark > 0.35  # ...which is the saturated mark


def test_image_prompt_has_subject_and_safety():
    pr = library.image_prompt("cutout", "a worn manila folder.")
    assert "a worn manila folder" in pr and "no faces" in pr and "<!--" not in pr


def test_compositor_builds_placeholder_project(tmp_path):
    from pipeline.schemas import Theme

    audio = tmp_path / "v.wav"
    audio.write_bytes(b"RIFF")
    info = studio_render.build_project(tmp_path / "p", graph(), Theme.model_validate(theme()), wt(), audio, {}, upto=2)
    assert info["scenes"] == [1, 2] and info["duration"] == 5.6
    idx = (tmp_path / "p" / "index.html").read_text(encoding="utf-8")
    sc1 = (tmp_path / "p" / "compositions" / "sc01.html").read_text(encoding="utf-8")
    assert 'data-composition-src="compositions/sc02.html"' in idx and "{{" not in idx + sc1
    assert "ly-placeholder" in sc1 and "paper-boat" in sc1
    assert "--accent:" in idx and "@font-face" in idx


def test_studio_templates_never_hard_code_colours_or_fonts():
    from pipeline.fonts import FONTS

    for f in studio_render.TEMPLATES.glob("*.html"):
        t = f.read_text(encoding="utf-8")
        assert not re.search(r"#[0-9a-fA-F]{6}\b|\brgba?\(", t), f.name
        assert not any(fam in t for fam in FONTS), f.name


def test_no_layout_slot_reaches_the_captions_or_the_label():
    for name, lay in studio_render.LAYOUTS.items():
        slots = lay["slots"] if not lay.get("clip") else []  # zoom-detail is clipped by its frame shape
        for cx, cy, s in slots + ([lay["motif"]] if lay.get("motif") else []):
            assert cy + s / 2 <= 1270, (name, cy, s)  # captions start at 1290
            assert cy - s / 2 >= 330, (name, cy, s)  # the tiny label sits at ~318
    for name, (cx, cy, s) in studio_render.PLACEMENTS.items():
        assert cy + s / 2 <= 1270, name


def test_overlapping_objects_are_pulled_apart_inside_the_frame():
    from pipeline.schemas.studio import StoryScene

    s = StoryScene.model_validate({"scene": 1, "start": 0, "end": 3, "voice": "v", "template": "hero", "transition_in": "fold", "muted_reading": "m",
                                   "layers": [{"id": "a", "type": "cutout", "placement": "inside-frame"},
                                              {"id": "b", "type": "cutout", "placement": "right"},
                                              {"id": "c", "type": "cutout", "placement": "foreground"}]})  # fmt: skip
    sl = studio_render.object_slots(s)
    (ax, _, as_), (bx, _, bs) = sl["a"], sl["b"]
    assert bx - ax >= (as_ + bs) * studio_render.INNER / 2  # side by side, no longer stacked
    assert ax - as_ * studio_render.INNER / 2 >= 49 and bx + bs * studio_render.INNER / 2 <= 1031
    assert sl["c"] == studio_render.PLACEMENTS["foreground"]  # deliberate depth layering is left alone


def test_layout_brief_lists_every_template():
    brief = studio_render.layout_brief()
    assert all(f"- {t}:" in brief for t in studio_render.LAYOUTS)


def test_variant_strength_grows_with_the_change():
    v = studio_render.variant_strength
    assert v("a glass jar with a cork lid, side view", "a glass jar with a cork lid, side view, circled") == 0.9
    assert v("a small wooden box with lit windows", "a small wooden box with dark windows") == 1.0  # light is global
    assert v("a glass jar with a cork lid", "a cracked glass jar, cork lid missing, shards around it") == 1.0


def test_3d_stage_and_kinetic_captions(tmp_path):
    from pipeline.schemas import Theme

    audio = tmp_path / "v.wav"
    audio.write_bytes(b"RIFF")
    studio_render.build_project(tmp_path / "p", graph(), Theme.model_validate(theme()), wt(), audio, {}, depth3d=True, captions="kinetic3d")
    sc2 = (tmp_path / "p" / "compositions" / "sc02.html").read_text(encoding="utf-8")
    assert 'class="zw" style="transform: translateZ(90px) scale(0.9400)"' in sc2  # the object stands forward, scaled back
    assert "translateZ(-90px)" in sc2 and "rotationY:" in sc2 and "-fly',{z:-420" in sc2
    cap = (tmp_path / "p" / "compositions" / "captions.html").read_text(encoding="utf-8")
    assert 'class="cwi"' in cap and "rotationX: -100" in cap and cap.count('class="clip cap"') >= 4
    flat = tmp_path / "q"
    studio_render.build_project(flat, graph(), Theme.model_validate(theme()), wt(), audio, {}, depth3d=False, captions="quiet")
    assert "translateZ" not in (flat / "compositions" / "sc02.html").read_text(encoding="utf-8")


def test_key_words_in_captions():
    assert studio_render.is_key_word("1991,", False) and studio_render.is_key_word("Washington", False)
    assert not studio_render.is_key_word("The", True) and not studio_render.is_key_word("plan", False)


def test_same_name_and_state_with_two_descriptions_are_two_pictures():
    g = graph()
    g.scenes[2].layers[1] = g.scenes[0].layers[2].model_copy(update={"asset_query": "a paper boat, half sunk"})  # same key + variant
    keys = {(n["key"], library.vkey(n["variant"], n["query"])) for n in studio_render.needed_assets(g.scenes)}
    assert len([k for k in keys if k[0] == "paper-boat"]) == 3


def test_domed_official_building_is_flagged_as_a_landmark():
    g = graph()
    g.scenes[2].layers[1].asset_query = "an anonymous government building with a large stone dome"
    assert any("famous real landmark" in e for e in studio.graph_problems(g, art(), wt(), script()))


def test_svg_drawings_are_sanitised_and_placed_with_unique_ids():
    from pipeline import svgart

    raw = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 1000" width="10" onload="x()"><script>alert(1)</script>'
           '<defs><linearGradient id="g"><stop style="stop-color:var(--accent)"/></linearGradient></defs>'
           '<image href="http://evil/x.png"/><a href="http://x"><rect/></a><rect style="fill:url(#g)" width="5" height="5"/>'
           '<circle r="3" onclick="y()"/><path d="M0 0L1 1"/><ellipse rx="1" ry="1"/><use href="https://x#a"/></svg>')  # fmt: skip
    clean = svgart.clean_svg(raw)
    for bad in ("script", "onload", "onclick", "<image", "http://evil", "https://x", "http://x", 'width="10"'):
        assert bad not in clean, bad
    placed = svgart.place(clean, "sc01-obj1")
    assert 'id="sc01-obj1-g"' in placed and "url(#sc01-obj1-g)" in placed and placed.startswith('<svg class="art"')
    with pytest.raises(ValueError):
        svgart.clean_svg("<svg><rect/></svg>")  # no viewBox


def test_drawings_are_inlined_into_scenes(tmp_path):
    from pipeline import svgart
    from pipeline.schemas import Theme

    audio = tmp_path / "v.wav"
    audio.write_bytes(b"RIFF")
    svg = svgart.clean_svg('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 1000"><g><path d="M0 0L9 9"/><rect/><circle/><ellipse/></g></svg>')
    g = graph()
    ly = g.scenes[0].layers[2]
    files = {(ly.consistency_key, library.vkey(ly.variant, ly.asset_query)): svg}
    studio_render.build_project(tmp_path / "p", g, Theme.model_validate(theme()), wt(), audio, files)
    sc1 = (tmp_path / "p" / "compositions" / "sc01.html").read_text(encoding="utf-8")
    assert 'class="art-box"' in sc1 and '<svg class="art"' in sc1 and "ly-placeholder" not in sc1.split("sc01-obj1")[1][:400]


def test_claude_images_add_the_drawing_notes_to_the_prompts():
    from pipeline.config import load_config

    cfg = load_config()
    assert cfg.studio.images == "hybrid"
    hyb = studio.mode_text(cfg, "storyboard", metaphor="m")  # Qwen-Image: full-screen scene photos + drawings
    assert cfg.studio.photo_model == "qwen" and "highly detailed 3D render" in hyb and "DRAWN by an illustrator" in hyb  # picture_style: 3d
    flat = cfg.model_copy(update={"studio": cfg.studio.model_copy(update={"picture_style": "2d"})})
    assert "flat 2D illustration" in studio.mode_text(flat, "storyboard", metaphor="m") and "{{" not in hyb
    fx = cfg.model_copy(update={"studio": cfg.studio.model_copy(update={"photo_model": "flux"})})
    assert "photorealistic 3D render" in studio.mode_text(fx, "storyboard", metaphor="m")
    cl = cfg.model_copy(update={"studio": cfg.studio.model_copy(update={"images": "claude"})})
    assert "DRAWN by an illustrator" in studio.mode_text(cl, "storyboard", metaphor="m")
    flux = cfg.model_copy(update={"studio": cfg.studio.model_copy(update={"images": "flux"})})
    assert "illustrator" not in studio.mode_text(flux, "storyboard", metaphor="m")


def test_literal_mode_rejects_paperwork_and_pictures_of_things():
    g = graph()
    g.scenes[2].layers[1].asset_query = "a glossy photo print card showing a generic oil refinery"
    assert any("paperwork or a picture" in e for e in studio.graph_problems(g, art(), wt(), script(), literal=True))
    assert not any("paperwork" in e for e in studio.graph_problems(g, art(), wt(), script(), literal=False))
    g.scenes[2].layers[1].asset_query = "a generic oil refinery with tall distillation towers"
    assert not any("paperwork" in e for e in studio.graph_problems(g, art(), wt(), script(), literal=True))


def test_every_cut_is_one_camera_move(tmp_path):
    from pipeline.schemas import Theme

    audio = tmp_path / "v.wav"
    audio.write_bytes(b"RIFF")
    studio_render.build_project(tmp_path / "p", graph(), Theme.model_validate(theme()), wt(), audio, {}, depth3d=True, transitions="camera")
    sc1, sc2, sc3 = ((tmp_path / "p" / "compositions" / f"sc0{i}.html").read_text(encoding="utf-8") for i in (1, 2, 3))
    assert "tl.to('#sc01-scene',{rotationY:" in sc1  # scene 2 arrives with "fold" -> scene 1 swings away (orbit)
    assert "tl.fromTo('#sc02-scene',{rotationY:" in sc2 and "tl.to('#sc02-scene',{x:" in sc2  # 3 arrives by whip-pan
    assert "tl.fromTo('#sc03-scene',{x:" in sc3 and "tl.to('#sc03-scene'" not in sc3  # the last scene doesn't leave
    assert studio_render.camera_move("something-new") == "dolly-through"


def test_a_new_picture_style_never_reuses_old_pictures(lib):
    p = lib / "boat" / "base.png"
    p.parent.mkdir(parents=True)
    p.write_bytes(b"png")
    e = library.add("boat", "base", "a paper boat", "p", 1, "cutout", 0.4, "m", file=p)
    assert library.find("boat", "base", "a paper boat", style=library.style_of("cutout"))["file"] == e["file"]
    assert library.find("boat", "base", "a paper boat", style="older-style") is None


def test_dynamic_themes_differ_from_the_rest_of_the_episode():
    from pipeline.theme import hls, hue_distance, rotate_accent, validate_dynamic

    a = load_presets()["slate-and-ember"]
    same = a.model_copy(update={"name": "copy"})
    errs = validate_dynamic(same, {"s01": a})
    assert any("colour family" in e for e in errs) and any("motif" in e for e in errs) and any("display font" in e for e in errs)
    turned = rotate_accent(same, {"s01": a})
    assert hue_distance(hls(turned.palette.accent)[0], hls(a.palette.accent)[0]) >= 35
    assert not any("colour family" in e for e in validate_dynamic(turned, {"s01": a}))


def test_literal_mode_rejects_miniatures_of_the_real_thing():
    g = graph()
    g.scenes[2].layers[1].asset_query = "a row of miniature grey bomber jet models parked on green felt"
    assert any("paperwork or a picture" in e for e in studio.graph_problems(g, art(), wt(), script(), literal=True))


def test_drawings_are_cropped_to_their_content():
    from pipeline import svgart

    if not any(Path(c).exists() for c in svgart.CHROME):
        pytest.skip("Chrome not installed")
    wide = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 1000"><rect x="100" y="450" width="800" height="100"/></svg>'
    out = svgart.tighten([wide])[0]
    vb = [float(v) for v in re.search(r'viewBox="([^"]+)"', out).group(1).split()]
    assert 'data-tight="1"' in out and vb[3] < 300 and vb[2] > 800  # cropped to the wide strip
    assert svgart.tighten([out]) == [out]  # already cropped: left alone


def test_qwen_engine_prompts_with_a_key_colour_and_its_own_worker(lib, monkeypatch, tmp_path):
    import logging

    assert library.key_colour("a tall pine tree in a field") == "magenta" and library.key_colour("a grey warship") == "green"
    pr = library.image_prompt("cutout", "a grey warship at sea", "qwen")
    assert "solid pure green" in pr and "{{" not in pr and "3D render of a grey warship at sea" in pr
    assert library.style_of("cutout", "qwen") != library.style_of("cutout", "flux")
    calls = []

    def fake_worker(worker, script, args, **kw):
        calls.append((worker, script))
        job = json.loads(open(args[0], encoding="utf-8").read())
        for it in job["items"]:
            open(it["out"], "wb").write(b"png")
        return [json.dumps({"id": it["id"], "ok": True, "seed": it["seed"], "alpha": 0.3, "px": 700}) for it in job["items"]]

    monkeypatch.setattr(studio_render, "run_worker", fake_worker)
    monkeypatch.setattr(studio_render, "free_vram_gb", lambda i: 22.0)
    needed = [{"key": "ship", "variant": "base", "query": "a grey warship", "kind": "cutout"},
              {"key": "ship", "variant": "burning", "query": "a grey warship on fire, thick smoke", "kind": "cutout"}]  # fmt: skip
    found = studio_render.make_assets(needed, tmp_path / "w", logging.getLogger("t"), gpu=1, search=False, engine="qwen", multi_gpu=False)
    assert calls == [("qwen", "generate.py")] and len(found) == 2
    job = json.loads(open(tmp_path / "w" / "image_job.json", encoding="utf-8").read())
    assert all("init" not in it and it["key"] == "green" for it in job["items"])  # no img2img on the qwen worker
    assert library.find("ship", "base", "a grey warship", style=library.style_of("cutout", "qwen"))["model"].startswith("qwen-image")


def test_photo_layers_are_full_screen_scenes(tmp_path):
    from pipeline.schemas import Theme
    from pipeline.schemas.studio import Layer

    g = graph()
    s0 = g.scenes[0]
    photo = Layer(id="bg", type="photo", asset_query="a grey warship at anchor in a calm strait at dusk, eye level, wide",
                  consistency_key="strait", variant="dusk")
    g = g.model_copy(update={"scenes": [s0.model_copy(update={"layers": [photo, *s0.layers[1:]]}), *g.scenes[1:]]})
    need = studio_render.needed_assets(g.scenes)
    assert {"key": "strait", "variant": "dusk", "query": photo.asset_query, "kind": "photo"} in need
    assert "flat 2D editorial illustration" in library.image_prompt("photo", photo.asset_query, "qwen")
    audio = tmp_path / "v.wav"
    audio.write_bytes(b"RIFF")
    files = {("strait", library.vkey("dusk", photo.asset_query)): "strait__dusk.png"}
    studio_render.build_project(tmp_path / "p", g, Theme.model_validate(theme()), wt(), audio, files)
    sc1 = (tmp_path / "p" / "compositions" / "sc01.html").read_text(encoding="utf-8")
    assert 'class="ly ly-photo"' in sc1 and 'src="assets/el/strait__dusk.png"' in sc1 and "photo-scrim" in sc1
    assert "translateZ(-320px)" in sc1  # deep behind every other layer
    two = s0.model_copy(update={"layers": [photo, photo.model_copy(update={"id": "bg2"}), *s0.layers[1:]]})
    errs = studio.graph_problems(g.model_copy(update={"scenes": [two, *g.scenes[1:]]}), art(), wt(), script())
    assert any("more than one photo layer" in e for e in errs)


def test_qwen_draws_every_cutout():
    import logging

    from pipeline.studio_run import route_marked

    g = graph()
    cut = [ly for s in g.scenes for ly in s.layers if ly.type == "cutout"]
    assert cut
    out = route_marked(g, logging.getLogger("t"), every_cutout=True)
    assert not [ly for s in out.scenes for ly in s.layers if ly.type == "cutout"]


def test_photo_briefs_move_exclusions_to_the_negative_prompt():
    pos, neg = library.split_negatives("an empty conference hall with a long table, warm light, no people, no flags, no emblems")
    assert pos == "an empty conference hall with a long table, warm light" and neg == ["people", "flags", "emblems"]
    p = library.image_prompt("photo", "a quiet harbour at dawn, no flags", "qwen")
    assert "flag" not in p.lower() and "harbour" in p
    assert "human figure" in library.photo_negatives("a quiet harbour at dawn, domes in silhouette")  # no people asked for
    assert "human figure" not in library.photo_negatives("a jet on an apron, ground crew walking past")


def test_every_scene_render_shares_the_shorts_look():
    from pipeline.schemas import Theme

    t = Theme.model_validate(theme())
    look = studio_render.render_look(t)
    assert "colour palette" in look and studio_render.colour_name(t.palette.line) in look and t.mood[0] in look and "accent" not in look
    a = library.image_prompt("photo", "a quiet harbour at dawn", "qwen", look=look)
    b = library.image_prompt("photo", "an empty airfield at night", "qwen", look=look)
    assert look in a and look in b  # the same palette sentence in every prompt of the short
    assert library.style_of("photo", "qwen", look) != library.style_of("photo", "qwen", look + " other")  # no reuse across palettes
    assert studio_render.colour_name("#d8404f").endswith("red") and "black" in studio_render.colour_name("#101010")


def test_wan_clip_lengths_fill_the_scene():
    assert studio_render.clip_frames(4.0, 0.75) == 73  # 3 s played at 0.75 fills 4 s
    assert (studio_render.clip_frames(2.0, 0.75) - 1) % 4 == 0
    assert studio_render.clip_frames(30.0, 0.75) == studio_render.WAN_MAX_FRAMES


def test_scene_render_becomes_a_muted_slowed_video(tmp_path):
    from pipeline.schemas import Theme
    from pipeline.schemas.studio import Layer

    g = graph()
    s0 = g.scenes[0]
    photo = Layer(id="bg", type="photo", asset_query="a quiet harbour at dawn, eye level, wide", consistency_key="harbour", variant="dawn")
    g = g.model_copy(update={"scenes": [s0.model_copy(update={"layers": [photo, *s0.layers[1:]]}), *g.scenes[1:]]})
    k = ("harbour", library.vkey("dawn", photo.asset_query))
    uses = studio_render.photo_uses(g.scenes)
    assert uses[k] > g.scenes[0].end - g.scenes[0].start  # the transitions overlap too
    audio = tmp_path / "v.wav"
    audio.write_bytes(b"RIFF")
    studio_render.build_project(tmp_path / "p", g, Theme.model_validate(theme()), wt(), audio, {k: "harbour__dawn.png"},
                                clips={k: {"file": "harbour__dawn.mp4", "seconds": 3.0}})
    sc1 = (tmp_path / "p" / "compositions" / "sc01.html").read_text(encoding="utf-8")
    tag = re.search(r"<video[^>]*>", sc1).group(0)
    assert 'class="clip"' in tag and "muted" in tag and 'src="assets/el/harbour__dawn.mp4"' in tag and "data-playback-rate=" in tag
    rate = float(re.search(r'data-playback-rate="([\d.]+)"', tag).group(1))
    dur = float(re.search(r'data-duration="([\d.]+)"', tag).group(1))
    assert abs(3.0 / rate - dur) < 0.05 or rate == 1.0  # slowed just enough to fill the scene


def test_motion_is_skipped_cleanly_when_wan_cannot_run(tmp_path, monkeypatch):
    import logging

    from pipeline import studio_run
    from pipeline.config import load_config

    cfg = load_config()
    cfg = cfg.model_copy(update={"studio": cfg.studio.model_copy(update={"video_ai": "wan"})})
    monkeypatch.setattr(studio_render, "animate_photos", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("GPU 1 has 2 GB free")))
    g = graph()
    assert studio_run.motion_clips(cfg, g, {("x", "y"): {}}, tmp_path, tmp_path, logging.getLogger("t")) == {}


def test_photos_never_show_marked_things_and_line_art_avoids_their_subject():
    from pipeline.schemas.studio import Layer

    g = graph()
    s0 = g.scenes[0]
    bad = Layer(id="bg", type="photo", asset_query="a dim casino with a roulette wheel and betting felt, eye level", consistency_key="casino")
    line = Layer(id="ln", type="svg", svg_d="M120 900 L960 900", stroke="line")
    g2 = g.model_copy(update={"scenes": [s0.model_copy(update={"layers": [bad, line, *s0.layers[1:3]]}), *g.scenes[1:]]})
    errs = studio.graph_problems(g2, art(), wt(), script())
    assert any("carries numbers or markings" in e for e in errs)
    assert any("svg 'ln'" in e and "subject" in e for e in errs)
    assert "brand logo" in library.photo_negatives("a petrol station at night")


def test_motion_is_off_by_default(tmp_path):
    import logging

    from pipeline import studio_run
    from pipeline.config import load_config

    cfg = load_config()
    assert cfg.studio.video_ai == "off"  # owner, 2026-11-14: still renders animated by HyperFrames only
    assert studio_run.motion_clips(cfg, graph(), {("x", "y"): {}}, tmp_path, tmp_path, logging.getLogger("t")) == {}


def test_a_failed_image_worker_keeps_the_library_pictures(tmp_path, monkeypatch):
    import logging

    def boom(*a, **k):
        raise RuntimeError("OSError: [WinError 4551] An Application Control policy has blocked this file")

    monkeypatch.setattr(studio_render, "run_worker", boom)
    monkeypatch.setattr(studio_render, "free_vram_gb", lambda i: 24.0)
    monkeypatch.setattr(library, "find", lambda key, variant, query, style=None: {"file": "x/kept.png"} if key == "kept" else None)
    monkeypatch.setattr(library, "path_for", lambda key, variant, query=None: tmp_path / key / "p.png")
    needed = [{"key": "kept", "variant": None, "query": "a harbour", "kind": "photo"},
              {"key": "new", "variant": None, "query": "a bridge", "kind": "photo"}]
    found = studio_render.make_assets(needed, tmp_path, logging.getLogger("t"), gpu=1, search=False, engine="qwen")
    assert [k[0] for k in found] == ["kept"]  # the library picture survives; the failed one is simply missing


def test_scene_renders_are_graded_onto_the_theme_palette(tmp_path, monkeypatch):
    import json as _json
    import logging
    from types import SimpleNamespace

    from pipeline.schemas import Theme

    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        seen["job"] = _json.loads(open(cmd[-1], encoding="utf-8").read())
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(studio_render.subprocess, "run", fake_run)
    t = Theme.model_validate(theme())
    studio_render.treat_assets({("harbour", "dawn"): {"file": "harbour/dawn.png", "kind": "photo"}}, t, tmp_path, logging.getLogger("t"))
    assert seen["cmd"][-2].endswith("grade.py") and seen["job"]["palette"]["accent"] == t.palette.accent
    caps = (studio_render.TEMPLATES / "captions.html").read_text(encoding="utf-8")
    assert "var(--accent) 24%, var(--text)" in caps and ".cw.key { margin" in caps  # captions in the theme's colours


def test_every_scene_explains_itself_with_a_headline():
    g = graph()
    g.scenes[2].layers = [ly for ly in g.scenes[2].layers if ly.type != "text"]
    errs = studio.graph_problems(g, art(), wt(), script())
    assert any("scene 3: no headline" in e for e in errs)
    lit = studio.mode_text(__import__("pipeline.config", fromlist=["load_config"]).load_config(), "storyboard", metaphor="m")
    assert "EXPLAIN, don't decorate" in lit and "label" in lit


def test_the_speakers_analogy_is_never_pictured():
    from pipeline.schemas.studio import Layer

    g = graph()
    s0 = g.scenes[0]
    casino = Layer(id="bg", type="photo", asset_query="a dark casino with a green baize gaming table under a lamp", consistency_key="casino")
    g2 = g.model_copy(update={"scenes": [s0.model_copy(update={"layers": [casino, *s0.layers[1:]]}), *g.scenes[1:]]})
    errs = studio.graph_problems(g2, art(), wt(), script(), literal=True)
    assert any("pictures the comparison" in e for e in errs)
    assert not any("pictures the comparison" in e for e in studio.graph_problems(g, art(), wt(), script(), literal=True))


def test_panels_over_a_render_stay_inside_the_frame(tmp_path):
    from pipeline.schemas import Theme
    from pipeline.schemas.studio import Layer, StoryScene

    photo = Layer(id="bg", type="photo", asset_query="a carrier at sea", consistency_key="sea")
    objs = [Layer(id=f"o{i}", type="illustration", asset_query=f"a drawn step {i}", consistency_key=f"step-{i}", label="STEP") for i in range(3)]
    s = StoryScene(scene=1, start=0, end=3, voice="v", template="sequence", transition_in="fold", muted_reading="m",
                   layers=[photo, *objs, Layer(id="t", type="text", text="three steps")])
    html_, _ = studio_render.scene_parts(s, "sc01", Theme.model_validate(theme()), 0, 3.0, {}, "s", None, False, 1, depth3d=True)
    for m in re.finditer(r'class="ly ly-cut[^"]*on-photo[^"]*" style="left:(-?\d+)px; top:-?\d+px; width:(\d+)px', html_):
        left, w = int(m.group(1)), int(m.group(2))
        assert left >= studio_render.SAFE_X[0] and left + w <= studio_render.SAFE_X[1]


def test_claude_writes_the_picture_prompts_from_the_script(tmp_path, monkeypatch):
    import logging

    from pipeline import llm, studio_run
    from pipeline.config import load_config
    from pipeline.schemas.studio import Layer, PicturePromptSet

    run = tmp_path / "run"
    (run / "studio" / "s01").mkdir(parents=True)
    sc = script()
    from types import SimpleNamespace

    from pipeline import runner

    monkeypatch.setattr(runner, "read_model", lambda path, model: SimpleNamespace(scripts=[sc]))
    g = graph()
    photo = Layer(id="bg", type="photo", asset_query="a quiet harbour at dawn", consistency_key="harbour", variant="dawn")
    g = g.model_copy(update={"scenes": [g.scenes[0].model_copy(update={"layers": [photo, *g.scenes[0].layers[1:]]}), *g.scenes[1:]]})
    needed = studio_render.needed_assets(g.scenes)
    pid = f"harbour/{library.vkey('dawn', photo.asset_query)}"
    calls = []

    def fake_complete(prompt_name, user, schema, **kw):
        calls.append((prompt_name, user))
        return PicturePromptSet(prompts=[{"id": pid, "prompt": "A small harbour of fishing boats tied up at a stone pier at first light."}])

    monkeypatch.setattr(llm, "complete", fake_complete)
    got = studio_run.picture_prompts(load_config(), run, "s01", g, needed, logging.getLogger("t"))
    assert got == {pid: "A small harbour of fishing boats tied up at a stone pier at first light."}
    assert calls[0][0] == "image_prompts.md" and "SCRIPT (the whole voiceover)" in calls[0][1] and "headline: 'the plan'" in calls[0][1]
    studio_run.picture_prompts(load_config(), run, "s01", g, needed, logging.getLogger("t"))
    assert len(calls) == 1  # cached: the same picture never costs a second call
    assert "fishing boats" in library.image_prompt("photo", got[pid], "qwen", look="L.") and "flat 2D editorial illustration" in \
        library.image_prompt("photo", got[pid], "qwen", look="L.")


def test_a_picture_batch_splits_over_both_gpus(tmp_path, monkeypatch):
    import json as _json
    import logging

    started = {}

    def fake_worker(worker, script, args, *, gpu, **kw):
        its = _json.loads(open(args[0], encoding="utf-8").read())["items"]
        started[gpu] = [it["id"] for it in its]
        return [_json.dumps({"id": it["id"], "ok": False}) for it in its]

    monkeypatch.setattr(studio_render, "run_worker", fake_worker)
    monkeypatch.setattr(studio_render, "free_vram_gb", lambda i: 24.0 if i == 1 else 21.0)
    monkeypatch.setattr(library, "find", lambda *a, **k: None)
    monkeypatch.setattr(library, "path_for", lambda key, variant, query=None: tmp_path / key / "p.png")
    needed = [{"key": f"scene-{i}", "variant": None, "query": f"a place number {i}", "kind": "photo"} for i in range(6)]
    studio_render.make_assets(needed, tmp_path, logging.getLogger("t"), search=False, engine="qwen", min_free_gb=20, multi_gpu=True)
    assert sorted(started) == [0, 1] and len(started[0]) == 3 and len(started[1]) == 3  # 6 pictures, 3 per card
    assert not set(started[0]) & set(started[1])
    started.clear()
    monkeypatch.setattr(studio_render, "free_vram_gb", lambda i: 24.0 if i == 1 else 8.0)  # LM Studio holds GPU 0
    studio_render.make_assets(needed, tmp_path, logging.getLogger("t"), search=False, engine="qwen", min_free_gb=20, multi_gpu=True)
    assert list(started) == [1] and len(started[1]) == 6


def test_picture_style_switches_template_negatives_and_drawings():
    from pipeline import svgart

    p3 = library.image_prompt("photo", "a harbour at dawn", "qwen", look="L.", pstyle="3d")
    p2 = library.image_prompt("photo", "a harbour at dawn", "qwen", look="L.", pstyle="2d")
    assert "highly detailed 3D render" in p3 and "flat 2D editorial illustration" in p2
    assert "flat 2D" in library.photo_negatives("a harbour", "3d") and "3D render" in library.photo_negatives("a harbour", "2d")
    assert library.style_of("photo", "qwen", "L.", "3d") != library.style_of("photo", "qwen", "L.", "2d")  # no reuse across styles
    assert svgart.cache_path("a map", "illustration", "3d") != svgart.cache_path("a map", "illustration", "2d")


def test_no_object_ever_overlaps_another_the_headline_or_the_captions():
    from pipeline.schemas.studio import Layer, StoryScene

    cap = (studio_render.TEMPLATES / "captions.html").read_text(encoding="utf-8")
    assert "bottom: 200px" in cap  # captions in the bottom band
    for tpl, lay in studio_render.LAYOUTS.items():
        if lay.get("grid") or lay.get("clip"):
            continue
        for photo in (True, False):
            for n in range(1, 6):
                layers = ([Layer(id="bg", type="photo", asset_query="a harbour", consistency_key="sea")] if photo else []) + \
                    [Layer(id=f"o{i}", type="illustration", asset_query=f"thing {i}", consistency_key=f"k{i}", label="LABEL") for i in range(n)]
                if not 2 <= len(layers) <= 5:
                    continue
                s = StoryScene(scene=1, start=0, end=3, voice="v", template=tpl, transition_in="fold", muted_reading="m", layers=layers)
                boxes = studio_render.object_boxes(s)
                top = studio_render.TOP_BY_TEXT.get(lay["text"], 455)
                for i, (x0, y0, x1, y1) in enumerate(boxes):
                    assert x0 >= studio_render.SAFE_X[0] - 1 and x1 <= studio_render.SAFE_X[1] + 1, (tpl, photo, n, "frame")
                    assert y0 >= top - 1 and y1 + studio_render.LABEL_ROOM <= studio_render.CAPTION_TOP + 1, (tpl, photo, n, "bands")
                    for j, (a0, b0, a1, b1) in enumerate(boxes):
                        if j <= i:
                            continue
                        ow = min(x1, a1) - max(x0, a0)
                        oh = min(y1 + studio_render.LABEL_ROOM, b1 + studio_render.LABEL_ROOM) - max(y0, b0)
                        assert ow <= 0 or oh <= 0, (tpl, photo, n, i, j, "overlap")


def test_captions_headlines_and_numbers_use_the_fixed_bold_fonts(tmp_path):
    from pipeline.config import load_config
    from pipeline.schemas import Theme

    cfg = load_config()
    assert cfg.studio.caption_font == "Montserrat" and cfg.studio.number_font == "Anton"
    audio = tmp_path / "v.wav"
    audio.write_bytes(b"RIFF")
    studio_render.build_project(tmp_path / "p", graph(), Theme.model_validate(theme()), wt(), audio, {},
                                fonts={"caption": "Montserrat", "number": "Anton"})
    idx = (tmp_path / "p" / "index.html").read_text(encoding="utf-8")
    assert '--font-caption: "Montserrat"' in idx and '--font-number: "Anton"' in idx
    assert "montserrat/montserrat-latin-800-normal.woff2" in idx and "anton/anton-latin-400-normal.woff2" in idx
    caps = (studio_render.TEMPLATES / "captions.html").read_text(encoding="utf-8")
    assert "var(--font-caption" in caps and "uppercase" in caps


def test_new_fonts_reach_an_existing_project(tmp_path):
    from pipeline.schemas import Theme

    audio = tmp_path / "v.wav"
    audio.write_bytes(b"RIFF")
    (tmp_path / "p" / "assets" / "fonts" / "inter").mkdir(parents=True)  # a project built before the new fonts existed
    studio_render.build_project(tmp_path / "p", graph(), Theme.model_validate(theme()), wt(), audio, {},
                                fonts={"caption": "Montserrat", "number": "Anton"})
    assert (tmp_path / "p" / "assets" / "fonts" / "montserrat" / "montserrat-latin-800-normal.woff2").exists()
    assert (tmp_path / "p" / "assets" / "fonts" / "anton" / "anton-latin-400-normal.woff2").exists()


def test_scenes_cut_cleanly_with_no_transition_animation(tmp_path):
    from pipeline.config import load_config
    from pipeline.schemas import Theme

    assert load_config().studio.transitions == "cut"
    audio = tmp_path / "v.wav"
    audio.write_bytes(b"RIFF")
    g = graph()
    studio_render.build_project(tmp_path / "p", g, Theme.model_validate(theme()), wt(), audio, {}, transitions="cut")
    idx = (tmp_path / "p" / "index.html").read_text(encoding="utf-8")
    starts = [float(x) for x in re.findall(r'data-composition-id="sc\d+"[^>]*data-start="([\d.]+)"', idx)]
    durs = [float(x) for x in re.findall(r'data-composition-id="sc\d+"[^>]*data-duration="([\d.]+)"', idx)]
    for k in range(len(starts) - 1):
        assert abs(starts[k] + durs[k] - starts[k + 1]) < 0.002  # scene k ends exactly where k+1 begins: no overlap
    sc2 = (tmp_path / "p" / "compositions" / "sc02.html").read_text(encoding="utf-8")
    assert "#sc02-scene'" not in sc2  # no camera move on the scene container (in or out)


def test_panels_over_a_scene_picture_stay_below_its_subject():
    from pipeline.schemas.studio import Layer, StoryScene

    for tpl, lay in studio_render.LAYOUTS.items():
        if lay.get("grid") or lay.get("clip"):
            continue
        for n in (1, 2, 3):
            layers = [Layer(id="bg", type="photo", asset_query="a harbour", consistency_key="sea")] + \
                [Layer(id=f"o{i}", type="illustration", asset_query=f"thing {i}", consistency_key=f"k{i}", label="L") for i in range(n)]
            s = StoryScene(scene=1, start=0, end=3, voice="v", template=tpl, transition_in="fold", muted_reading="m", layers=layers)
            for x0, y0, x1, y1 in studio_render.object_boxes(s):
                assert y0 >= studio_render.PHOTO_PANEL_TOP - 1 and y1 + studio_render.LABEL_ROOM <= studio_render.CAPTION_TOP + 1, (tpl, n)


def test_quality_switch_sets_the_high_quality_preset():
    from pipeline.config import load_config

    cfg = load_config()
    hi = type(cfg).model_validate({**cfg.model_dump(), "studio": {**cfg.studio.model_dump(), "quality": "high", "lightning": True}})
    assert hi.studio.lightning is True and hi.studio.min_score >= 4 and hi.video.render_quality == "delivery"
    fast = type(cfg).model_validate({**cfg.model_dump(), "studio": {**cfg.studio.model_dump(), "quality": "fast", "lightning": True},
                                     "video": {**cfg.video.model_dump(), "render_quality": "looks"}})
    assert fast.studio.lightning is True and fast.video.render_quality == "looks"


def test_the_producers_colour_request_reaches_the_art_director(monkeypatch, tmp_path):
    import logging

    from pipeline import llm
    from pipeline.config import load_config

    cfg = load_config()
    cfg = cfg.model_copy(update={"theme": cfg.theme.model_copy(update={"colors": "brown and cream", "colors_shorts": ["s01"]})})
    assert cfg.theme.colors_for("s01") == "brown and cream" and cfg.theme.colors_for("s02") == ""
    seen = {}

    def fake(prompt, user, schema, **kw):
        seen["theme"] = kw["variables"]["theme_instructions"]
        return art()

    monkeypatch.setattr(llm, "complete", fake)
    from pipeline.schemas.theme import Theme as _T
    other = {"s02": _T.model_validate(theme())}  # another short with the same accent: no variety complaint for a colour request
    from types import SimpleNamespace

    sh = SimpleNamespace(angle="a", moment=SimpleNamespace(topic="t", claim="c", why_it_matters="w", speaker="g", quote_verbatim="q",
                                                           emotional_intensity=5))
    studio.art_direction(cfg, script(), sh, "ep", other, tmp_path, logging.getLogger("t"))
    assert "COLOUR REQUEST FROM THE PRODUCER" in seen["theme"] and "brown and cream" in seen["theme"] and "Earlier shorts" not in seen["theme"]


def test_lightning_is_permanent_drops_negatives_and_appends_positive_guardrails(tmp_path, monkeypatch):
    import json as _json
    import logging

    from pipeline.config import load_config

    cfg = load_config()
    assert cfg.studio.lightning is True and cfg.studio.lightning_guardrails
    assert not re.search(r"\bno\s", cfg.studio.lightning_guardrails, re.I)  # positive words only: "no X" makes the model paint X
    jobs = []

    def fake_worker(worker, script, args, *, gpu, **kw):
        jobs.append(_json.loads(open(args[0], encoding="utf-8").read()))
        return []

    monkeypatch.setattr(studio_render, "run_worker", fake_worker)
    monkeypatch.setattr(studio_render, "free_vram_gb", lambda i: 24.0)
    monkeypatch.setattr(library, "find", lambda *a, **k: None)
    monkeypatch.setattr(library, "path_for", lambda key, variant, query=None: tmp_path / key / "p.png")
    needed = [{"key": "harbour", "variant": None, "query": "a quiet harbour at dawn", "kind": "photo"}]
    studio_render.make_assets(needed, tmp_path, logging.getLogger("t"), gpu=1, search=False, engine="qwen", lightning=True,
                              multi_gpu=False, guardrails=cfg.studio.lightning_guardrails)
    item = jobs[0]["items"][0]
    assert jobs[0]["lightning"] is True and "negative" not in item  # nothing negative is even sent
    assert item["prompt"].rstrip().endswith(cfg.studio.lightning_guardrails.strip())  # guardrails at the very end
    jobs.clear()
    studio_render.make_assets(needed, tmp_path, logging.getLogger("t"), gpu=1, search=False, engine="qwen", lightning=False,
                              multi_gpu=False, guardrails=cfg.studio.lightning_guardrails)
    assert "negative" in jobs[0]["items"][0] and cfg.studio.lightning_guardrails not in jobs[0]["items"][0]["prompt"]


def test_art_direction_and_storyboard_ask_claude_once(monkeypatch, tmp_path):
    """OWNER 2026-11-20: one try each, even when the checks still find problems (they are logged, not retried)."""
    import logging
    from types import SimpleNamespace

    from pipeline import llm
    from pipeline.config import load_config
    from pipeline.schemas.studio import SceneGraph

    cfg = load_config()
    assert cfg.studio.art_attempts == 1 and cfg.studio.storyboard_attempts == 1
    calls = []

    def fake(prompt, user, schema, **kw):
        calls.append(prompt)
        return art() if prompt == "art_direction.md" else SceneGraph.model_validate(graph())

    monkeypatch.setattr(llm, "complete", fake)
    monkeypatch.setattr(studio, "art_problems", lambda *a, **k: ["a problem"])
    monkeypatch.setattr(studio, "graph_problems", lambda *a, **k: ["a problem"])
    sh = SimpleNamespace(angle="a", moment=SimpleNamespace(topic="t", claim="c", why_it_matters="w", speaker="g", quote_verbatim="q",
                                                           emotional_intensity=5))
    ad = studio.art_direction(cfg, script(), sh, "ep", {}, tmp_path, logging.getLogger("t"))
    _, errs = studio.storyboard(cfg, ad, wt(), script(), logging.getLogger("t"))
    assert calls == ["art_direction.md", "storyboard.md"] and errs == ["a problem"]
