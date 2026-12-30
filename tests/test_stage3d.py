"""3D stage plan: checks, sanitising, time resolution and the project build (no Claude, no GPU, no render)."""

from __future__ import annotations

import subprocess
import json
import wave
from pathlib import Path

import pytest

from pipeline import stage3d
from pipeline.schemas.assets import TimedWord
from pipeline.schemas.stage3d import Plan3D


def _words(n=40, step=0.5):
    return [TimedWord(word=f"w{i}", start=0.3 + i * step, end=0.3 + i * step + 0.35, sentence=i // 8, matched=True) for i in range(n)]


def _plan(**kw):
    base = {
        "hero": "laptop",
        "sections": [{"title": "Problem", "icon": "warning", "word": 8}, {"title": "Fix", "icon": "chip", "word": 24, "layout": "conveyor"}],
        "objects": [
            {"id": "f", "kind": "file", "slot": "center", "enter": 1, "leave": 8, "label": "key file", "icon": "key"},
            {"id": "c", "kind": "chip", "slot": "left", "enter": 9, "label": "chip"},
            {"id": "s", "kind": "stamp", "slot": "front", "enter": 12, "text": "LEAKED", "tone": "danger"},
            {"id": "l", "kind": "list", "slot": "center", "enter": 25, "label": "steps", "items": ["one", "two"]},
        ],
        "beats": [{"word": w, "do": "pulse", "obj": "f"} for w in range(2, 8)]
        + [{"word": w, "do": "glow", "obj": "c"} for w in range(10, 24)]
        + [{"word": 26, "do": "next_item", "obj": "l"}, {"word": 28, "do": "next_item", "obj": "l"}]
        + [{"word": w, "do": "press", "text": "y"} for w in range(29, 40)],
        "screen": [{"word": 0, "show": "blank"}, {"word": 5, "show": "prompt", "text": "ssh in"}],
        "recap": None,
    }
    base.update(kw)
    return Plan3D.model_validate(base)


def test_a_good_plan_has_no_problems():
    w = _words()
    assert stage3d.plan_problems(_plan(), w, 20.6) == []


def test_missing_object_dead_target_and_slot_clash_are_found():
    w = _words()
    p = _plan(objects=_plan().objects + [Plan3D.model_fields["objects"].annotation.__args__[0].model_validate(
        {"id": "x", "kind": "card", "slot": "right", "enter": 10, "leave": 14, "label": "x", "text": "y"})])
    p = p.model_copy(update={"beats": p.beats + [Plan3D.model_fields["beats"].annotation.__args__[0].model_validate(
        {"word": 39, "do": "bounce", "obj": "f", "target": "ghost"})]})
    probs = stage3d.plan_problems(p, w, 20.6)
    assert any("'f' is not on the stage" in x for x in probs)
    assert any("ghost" in x for x in probs)
    assert not any("'c' (left) and 'x' (right)" in x for x in probs)  # left and right don't clash
    p2 = _plan(objects=[*_plan().objects[:1], _plan().objects[1].model_copy(update={"slot": "center", "enter": 5})])
    assert any("clashing slots" in x for x in stage3d.plan_problems(p2, w, 20.6))


def test_quiet_gaps_and_list_overflow_are_found():
    w = _words()
    beats = [b for b in _plan().beats if not 10 <= b.word < 24]
    probs = stage3d.plan_problems(_plan(beats=[b.model_dump() for b in beats] + [{"word": 30, "do": "next_item", "obj": "l"}]), w, 20.6)
    assert any("nothing happens" in x for x in probs)
    assert any("more next_item" in x for x in probs)


def test_sanitize_drops_broken_beats_and_resolve_gives_seconds():
    w = _words()
    p = _plan(beats=[b.model_dump() for b in _plan().beats] + [{"word": 39, "do": "pulse", "obj": "ghost"}])
    p, dropped = stage3d.sanitize(p, w, 20.6)
    assert dropped == ["pulse@39"]
    r = stage3d.resolve(_plan(beats=[{"word": 3, "do": "press", "text": "add"}, {"word": 4, "do": "press", "text": "enter"}]), w, 20.6)
    assert [k["key"] for k in r["keys"]] == ["a", "d", "d", "enter"]
    assert r["keys"][0]["t"] == pytest.approx(w[3].start)
    assert r["screen"][0]["t"] == 0.0
    f = next(o for o in r["objects"] if o["id"] == "f")
    assert f["t0"] == pytest.approx(w[1].start - 0.1) and f["t1"] == pytest.approx(w[8].start)
    c = next(o for o in r["objects"] if o["id"] == "c")  # no leave: ends with its section
    assert c["t1"] == pytest.approx(w[24].start)


def test_accent_is_stable_per_title():
    assert stage3d.accent_for("a") == stage3d.accent_for("a") != stage3d.accent_for("b")


def test_build_writes_a_project(tmp_path, monkeypatch):
    w = _words()
    wav = tmp_path / "v.wav"
    with wave.open(str(wav), "wb") as f:
        f.setnchannels(1); f.setsampwidth(2); f.setframerate(16000); f.writeframes(b"\0\0" * 16000 * 21)
    monkeypatch.setattr("pipeline.captionsync.snap_words", lambda wav, words, **k: (words, 0))
    monkeypatch.setattr("pipeline.captionsync.check", lambda *a, **k: {"ok": True})
    r = stage3d.resolve(_plan(), w, 20.6)
    proj = tmp_path / "p"
    assert stage3d.build(proj, r, w, wav, 20.6, "A <title>", fps=30) == {"ok": True}
    html = (proj / "index.html").read_text(encoding="utf-8")
    assert "{{" not in html and "A &lt;title&gt;" in html and 'data-duration="20.600"' in html
    plan = json.loads(html.split("window.__plan3d = ")[1].split(";\n")[0])
    assert plan["hero"] == "laptop" and len(plan["objects"]) == 4
    for f in ("assets/engine3d.js", "assets/vendor/three/three.module.js", "assets/vendor/three/addons/objects/Reflector.js",
              "assets/voice.wav", "compositions/captions.html"):
        assert (proj / f).exists(), f


def test_engine_names_no_colour_but_the_css_variables():
    js = (Path(stage3d.TEMPLATE) / "engine3d.js").read_text(encoding="utf-8")
    assert 'css("--accent"' in js and "window.__plan3d" in js and 'addEventListener("hf-seek"' in js
    assert "Math.random" not in js and "Date.now" not in js  # deterministic frames


def _world(**kw):
    from pipeline.schemas.stage3d import World3D

    d = {"name": "teal vault", "set": "pillar_hall", "hero": "server_rack", "material": "glass", "camera": "crane",
         "palette": {"ground": "#06121a", "floor": "#0c2230", "accent": "#19e3c4", "accent2": "#ff7a3d", "key_light": "#bfefff",
                     "rim_light": "#19e3c4", "text": "#f2fbff"},
         "fog": 0.4, "bloom": 0.5, "caption_font": "Space Grotesk", "highlight": "pill", "sound": "digital", "music_key": 2,
         "music_minor": True, "tempo": 96, "backdrops": ["a deep teal vault fading into mist"], "texture": ""}
    d.update(kw)
    return World3D.model_validate(d)


def test_a_good_world_passes_and_bad_ones_are_named():
    assert stage3d.world_problems(_world(), []) == []
    bad = _world(palette={**_world().palette.model_dump(), "text": "#0a1a22", "accent": "#555555"}, backdrops=["a city with a logo"])
    probs = " | ".join(stage3d.world_problems(bad, []))
    assert "contrast" in probs and "is grey" in probs and "logos" in probs


def test_the_variety_guard_refuses_a_repeat_of_recent_shorts():
    hist = [{"title": "old", "set": "pillar_hall", "hero": "server_rack", "camera": "crane", "accent_hue": 172}]
    probs = " | ".join(stage3d.world_problems(_world(background="set"), hist, title="new"))
    assert "last 3 shorts" in probs and "used by the last short" in probs and "camera crane" in probs and "accent hue" in probs
    assert stage3d.world_problems(_world(), hist, title="old") == []  # a re-run of the same short is not a repeat
    fixed = stage3d.force_variety(_world(), hist)
    assert fixed.set != "pillar_hall" and fixed.camera != "crane"


def test_build_with_a_world_sets_its_look_and_mixes_sound(tmp_path, monkeypatch):
    w = _words()
    wav = tmp_path / "v.wav"
    with wave.open(str(wav), "wb") as f:
        f.setnchannels(1); f.setsampwidth(2); f.setframerate(16000); f.writeframes(b"\0\0" * 16000 * 21)
    monkeypatch.setattr("pipeline.captionsync.snap_words", lambda wav, words, **k: (words, 0))
    monkeypatch.setattr("pipeline.captionsync.check", lambda *a, **k: {"ok": True})
    made = {}

    def fake_mix(plan, world, voice, out, seed, ffmpeg, log=None):
        made["world"] = world
        out.write_bytes(b"RIFF")
        return out

    monkeypatch.setattr("pipeline.sfx.make", fake_mix)
    monkeypatch.setattr("pipeline.tools.find_exe", lambda *a: "ffmpeg")
    bd = tmp_path / "bd.png"
    bd.write_bytes(b"png")
    proj = tmp_path / "p"
    stage3d.build(proj, stage3d.resolve(_plan(), w, 20.6), w, wav, 20.6, "T", fps=30, world=_world(), backdrops=[bd])
    html = (proj / "index.html").read_text(encoding="utf-8")
    plan = json.loads(html.split("window.__plan3d = ")[1].split(";\n")[0])
    assert plan["world"]["set"] == "pillar_hall" and plan["backdrops"] == ["assets/bd0.png"] and len(plan["env"]) > 0
    from pipeline.palette3d import harmonize

    soft = harmonize(_world().palette.model_dump())
    assert f"--accent: {soft['accent']}" in html and '"Space Grotesk"' in html and 'src="assets/mix.wav"' in html
    assert plan["world"]["palette"]["sections"][0] == soft["accent"] and plan["world"]["palette"]["danger"] and plan["world"]["palette"]["safe"]
    assert made["world"]["sound"] == "digital"
    caps = (proj / "compositions" / "captions.html").read_text(encoding="utf-8")
    assert "hl-pill" in caps and "legible" in caps and 'id="scrim"' in html
    assert (proj / "assets/vendor/three/addons/postprocessing/UnrealBloomPass.js").exists()


def test_the_music_bed_covers_the_short():
    from pipeline import sfx

    mu = sfx.music(stage3d.resolve(_plan(), _words(), 20.6), 20.6, 2, True, 96)
    assert len(mu) >= int(20.6 * sfx.PAD_SR)


def test_engine_parses_as_javascript():
    """`node --check` misses errors in this module file, so parse its body directly (imports stripped)."""
    import re
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    src = re.sub(r"^import .*$", "", (stage3d.TEMPLATE / "engine3d.js").read_text(encoding="utf-8"), flags=re.M)
    r = subprocess.run([node, "-e", "new Function(require('fs').readFileSync(0, 'utf8'))"], input=src, capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr[-400:]


def test_no_line_comment_hides_code():
    """A `//` comment put in front of more statements on the same line silently drops them (it happened twice)."""
    import re

    for i, line in enumerate((stage3d.TEMPLATE / "engine3d.js").read_text(encoding="utf-8").splitlines(), 1):
        m = re.search(r"(?<![:\"'/])//(.*)$", line)
        assert not (m and re.search(r"[;{}]\s*\S+\s*[=(.]", m.group(1))), f"engine3d.js:{i}: code after a // comment"


# ---------------------------------------------------------------- comfortable, readable colours (OWNER 2026-12-29)


def test_the_colour_engine_softens_neon_and_keeps_every_word_readable():
    from pipeline.palette3d import contrast, harmonize, to_oklch

    neon = {"ground": "#000000", "floor": "#101010", "accent": "#a8ff00", "accent2": "#ff00aa", "key_light": "#ffffff",
            "rim_light": "#00ffff", "text": "#cccccc"}
    h = harmonize(neon, 6)
    for k in ("accent", "accent2", *h["sections"]):
        L, C, H = to_oklch(h[k] if k in h else k)
        assert C <= 0.151 and not (100 <= H <= 135), (k, L, C, H)  # never neon, never the sickly yellow-green
    assert contrast(h["text"], h["ground"]) >= 7 and to_oklch(h["ground"])[1] <= 0.066
    assert all(contrast(c, h["ground"]) >= 3 for c in [h["accent"], h["accent2"], *h["sections"], h["danger"], h["safe"]])
    light = harmonize({**neon, "ground": "#fbf7ee", "text": "#444444", "accent": "#ff7a00"}, 4)
    assert contrast(light["text"], light["ground"]) >= 7 and to_oklch(light["accent"])[0] >= 0.6  # an orange, not a brown
    again = harmonize({k: v for k, v in h.items() if k not in ("sections", "danger", "safe")}, 6)
    assert all(abs(a - b) < 0.01 for k in ("ground", "text", "accent", "accent2") for a, b in zip(to_oklch(h[k])[:2], to_oklch(again[k])[:2]))


def test_the_room_stands_apart_from_the_accent_and_is_never_mud():
    from pipeline.palette3d import _gap, contrast, harmonize, to_oklch

    base = {"floor": "#14201c", "accent2": "#76bfe0", "key_light": "#ffffff", "rim_light": "#ffffff", "text": "#f3ede6"}
    for ground, accent in (("#0b1411", "#6bce7b"), ("#1b1714", "#ff9466"), ("#101428", "#5aa9ff"), ("#000000", "#ffc040")):
        h = harmonize({**base, "ground": ground, "accent": accent}, 5)
        gh = to_oklch(h["ground"])[2]
        assert _gap(gh, to_oklch(h["accent"])[2]) >= 70 and (gh >= 185 or gh <= 10), (ground, gh)
        assert len(h["moods"]) == 5 and all(_gap(to_oklch(m)[2], gh) <= 36 for m in h["moods"])
        assert contrast(h["text"], h["ground"]) >= 7 and to_oklch(h["panel"])[1] >= 0.04
        again = harmonize({k: h[k] for k in ("ground", *base, "accent")}, 5)
        assert _gap(to_oklch(again["ground"])[2], gh) < 4


def test_the_simple_background_is_plain_paper_or_near_black_and_paints_nothing(tmp_path):
    from pipeline.palette3d import harmonize_world, to_oklch

    paper = harmonize_world(_world(palette={**_world().palette.model_dump(), "ground": "#fffaf0", "text": "#ffffff"}))
    L, C, _ = to_oklch(paper.palette.ground)
    assert 0.90 <= L <= 0.95 and C <= 0.02 and to_oklch(paper.palette.text)[0] < 0.3  # soft paper (never white), dark ink
    hist = [{"title": "old", "hero": "phone", "camera": "orbit", "accent_hue": 10}]
    assert any("dark ground" in p for p in stage3d.world_problems(harmonize_world(_world()), hist, "new"))
    assert not any("dark ground" in p for p in stage3d.world_problems(paper, hist, "new"))
    w = harmonize_world(_world())
    L, C, _ = to_oklch(w.palette.ground)
    assert w.background == "simple" and L <= 0.19 and C <= 0.03 and to_oklch(w.palette.text)[0] > 0.9
    assert harmonize_world(w).palette.ground == w.palette.ground
    assert stage3d.make_backdrops(None, tmp_path, w, None) == ([], None)
    js = (stage3d.TEMPLATE / "engine3d.js").read_text(encoding="utf-8")
    assert "if (SIMPLE) {" in js and "SIMPLE ? [] : P.backdrops" in js


def test_accent2_is_moved_into_harmony_and_kept_when_it_already_is():
    from pipeline.palette3d import partner_hue

    assert partner_hue(280, 40) == 40          # a triad (purple + coral) stays
    assert partner_hue(200, 20) == 20          # an opposite stays
    assert abs(((partner_hue(200, 210) - 200) % 360)) >= 25  # a near-miss is moved away
    g = partner_hue(30, 115) - 30
    assert 25 <= g % 360 <= 70 or 100 <= g % 360 <= 180   # the clash gap is left


def test_text_on_coloured_things_picks_the_ink_that_reads():
    from pipeline.palette3d import contrast, ink_on

    for fill in ("#fcb442", "#6363c6", "#2bd29f", "#fc9285", "#1a1d24", "#f3eee4"):
        assert contrast(ink_on(fill), fill) >= 4.5, fill


def test_unreadable_caption_fonts_are_retired():
    w = _world(caption_font="JetBrains Mono")
    assert w.caption_font == "Space Grotesk" and _world(caption_font="Anton").caption_font == "Montserrat"


def test_glow_never_reaches_letters_and_backdrops_stay_behind():
    js = (stage3d.TEMPLATE / "engine3d.js").read_text(encoding="utf-8")
    assert "mat.color.setScalar(0.86)" in js and "LIGHT_WORLD ? 0.99 : 0.9)" in js  # text faces below the bloom threshold
    assert "BD_TONE" in js and "inkOn(" in js and "PAL.sections" in js
    assert "lerp(new THREE.Color(FLOOR), 0.5)" in js  # big paper shapes are pastels of the palette
    assert js.count("panelBack(c, w, h)") >= 2  # cards and lists keep their own unlit backing behind the text


def test_only_the_chosen_sounds_are_heard():
    """OWNER 2026-12-30: no whooshes; the plan says where a sound is required, everything else is silent."""
    from pipeline import sfx

    r = stage3d.resolve(_plan(), _words(), 20.6)
    assert r["sounds"] == [] and max(sfx.effects(r, 20.6, "soft", 1)) == 0  # beats, objects, sections: silent
    for kind in ("click", "type", "success", "fail", "lock"):
        fx = sfx.effects({"sounds": [{"kind": kind, "t": 1.0}]}, 4, "punchy", 1)
        assert max(fx[: int(0.98 * sfx.SR)]) == 0 and 0.05 < max(abs(x) for x in fx) < 0.6 and max(fx[int(2 * sfx.SR):]) == 0, kind
    assert not hasattr(sfx, "Whooshes")


def test_sounds_are_few_spaced_and_on_something_seen():
    w, p = _words(), _plan()
    on = p.beats[0].word
    snd = lambda *ws: [{"word": x, "kind": "click", "why": "x"} for x in ws]  # noqa: E731
    assert stage3d.plan_problems(_plan(sounds=snd(on)), w, 20.6) == []
    crowded = _plan(sounds=snd(on, on, on + 1))
    assert any("after the one before" in x for x in stage3d.plan_problems(crowded, w, 20.6))
    assert len(stage3d.sanitize(crowded, w, 20.6)[0].sounds) == 1
    assert any("at most 10" in x for x in stage3d.plan_problems(_plan(sounds=snd(*[on] * 11)), w, 20.6))
    empty = p.model_copy(update={"beats": [], "objects": [], "screen": [], "sounds": crowded.sounds})
    assert any("nothing happens on screen" in x for x in stage3d.sound_problems(empty, w))


def test_nothing_runs_behind_or_across_the_objects():
    """OWNER 2026-12-30 ("the objects they overlap sometimes"): set pieces, link beams and badges, not only the boxes."""
    js = (stage3d.TEMPLATE / "engine3d.js").read_text(encoding="utf-8")
    assert 'SIMPLE && lay !== "conveyor"' in js  # the plain background has no wall panel, ring, trail or divider
    assert "enterBox(A, dir, heroBox)" in js  # a link stops at the hero's edge
    assert "GAP = 0.14" in js and js.count("(r.mark ? 0.34 : 0)") == 2  # a badge has its own room


def test_the_short_ends_on_the_follow_line():
    from types import SimpleNamespace as NS

    def said(text):
        return [NS(word=x, start=i * 0.4, end=i * 0.4 + 0.3) for i, x in enumerate(text.split())]

    body, scene, at, total = stage3d.timing(None, said("So write it once. Follow Alfa Analytics for more."))
    assert [x.word for x in body] == ["So", "write", "it", "once."] and 1.5 <= at < 1.6 and scene > at and total == pytest.approx(3.5 + stage3d.OUTRO_HOLD)
    body, scene, at, total = stage3d.timing(None, said("So write it once."))  # an older voice: a silent end card
    assert len(body) == 4 and at > 1.5 and total > at + 2
    host = stage3d._outro_host(1.5, 5.0)
    assert 'data-start="1.500"' in host and 'data-duration="3.500"' in host and stage3d._outro_host(None, 5) == ""


def test_stage_05_adds_the_opening_rule_and_the_follow_line():
    from pipeline.config import load_config
    from pipeline.stages import script

    cfg = load_config()
    on = cfg.model_copy(update={"video": cfg.video.model_copy(update={"template": "studio"}), "studio": cfg.studio.model_copy(update={"motion": "stage3d"})})
    off = on.model_copy(update={"studio": on.studio.model_copy(update={"motion": "camera"})})
    assert "OPENING (this look)" in script.visuals_text(on) and "OPENING (this look)" not in script.visuals_text(off)
    assert stage3d.OUTRO_LINE == "Follow Alfa Analytics for more."


# ---------------------------------------------------------------- objects made for the short (OWNER 2026-12-29)


def _made_plan(objs, sections=None, screen=None):
    base = _plan().model_dump()
    base["objects"] = objs
    base["beats"] = [{"word": w, "do": "press", "text": "y"} for w in range(1, 40)]
    if sections is not None:
        base["sections"] = sections
    if screen is not None:
        base["screen"] = screen
    return Plan3D.model_validate(base)


def test_made_objects_are_checked():
    w = _words()
    objs = [{"id": "a", "kind": "shape", "slot": "center", "enter": 1, "leave": 4},
            {"id": "b", "kind": "logo", "slot": "left", "enter": 5, "leave": 7, "brand": "NoSuchBrandXyz"},
            {"id": "c", "kind": "window", "slot": "right", "enter": 5, "leave": 7, "url": "http://github.com"},
            {"id": "d", "kind": "picture", "slot": "center", "enter": 30, "leave": 33},
            {"id": "e", "kind": "window", "slot": "left", "enter": 34, "leave": 36, "url": "https://192.168.1.10/admin"}]
    probs = stage3d.plan_problems(_made_plan(objs, screen=[{"word": 0, "show": "shot"}]), w, 20.6)
    text = " | ".join(probs)
    assert "shape 'a' needs `draw`" in text
    assert "no logo for 'NoSuchBrandXyz'" in text
    assert "window 'c': only https" in text
    assert "picture 'd' needs `paint`" in text
    assert "window 'e'" in text
    assert "screen shot at word 0" in text


def test_layouts_must_change_and_made_objects_are_wanted():
    w = _words()
    secs = [{"title": "A", "icon": "star", "word": 8, "layout": "ring"}, {"title": "B", "icon": "star", "word": 24, "layout": "ring"}]
    objs = [{"id": f"k{i}", "kind": "card", "slot": ["left", "right"][i % 2], "enter": 1 + i * 6, "leave": 5 + i * 6, "label": "x", "text": "y"}
            for i in range(6)]
    probs = stage3d.plan_problems(_made_plan(objs, sections=secs), w, 20.6)
    assert any("both use layout 'ring'" in p for p in probs)
    secs[1]["layout"] = "wall"
    probs = stage3d.plan_problems(_made_plan(objs, sections=secs), w, 20.6)
    assert not any("layout" in p for p in probs)
    assert any("made for this short" in p for p in probs)
    assert any("text panels" in p for p in probs)


def test_layout_objects_skip_the_slot_rule():
    w = _words()
    secs = [{"title": "A", "icon": "star", "word": 8, "layout": "stack"}, {"title": "B", "icon": "star", "word": 24, "layout": "stage"}]
    objs = [{"id": "p", "kind": "shape", "slot": "center", "enter": 9, "leave": 20, "draw": "a rubber stamp"},
            {"id": "q", "kind": "shape", "slot": "center", "enter": 12, "leave": 20, "draw": "an ink pad"}]
    probs = stage3d.plan_problems(_made_plan(objs, sections=secs), w, 20.6)
    assert not any("clashing slots" in p for p in probs)
    assert stage3d.layout_of(_made_plan(objs, sections=secs), _made_plan(objs, sections=secs).objects[0]) == "stack"


def test_attach_uses_what_was_made_and_falls_back(tmp_path):
    w = _words()
    img = tmp_path / "x.png"
    img.write_bytes(b"\x89PNG fake")
    objs = [{"id": "s1", "kind": "shape", "slot": "center", "enter": 1, "leave": 3, "draw": "a funnel"},
            {"id": "s2", "kind": "shape", "slot": "left", "enter": 4, "leave": 6, "draw": "a cone"},
            {"id": "g", "kind": "logo", "slot": "right", "enter": 4, "leave": 6, "brand": "GitHub"},
            {"id": "p", "kind": "picture", "slot": "center", "enter": 9, "leave": 12, "paint": "a drawer of cards"},
            {"id": "q", "kind": "picture", "slot": "center", "enter": 13, "leave": 15, "paint": "a sea"},
            {"id": "v", "kind": "window", "slot": "center", "enter": 25, "leave": 28, "url": "https://github.com/features/actions"}]
    plan = _made_plan(objs, screen=[{"word": 0, "show": "shot", "url": "https://github.com"}, {"word": 5, "show": "blank"}])
    layers = [{"role": "body", "depth": 0.3, "d": "M10 10 L90 10 L50 90 Z"}]
    made = {"shapes": {"s1": layers}, "pictures": {"p": img}, "screens": {"https://github.com|0": img}}
    r = stage3d.attach(stage3d.resolve(plan, w, 20.6), made, tmp_path / "proj", "#151519")
    by = {o["id"]: o for o in r["objects"]}
    assert by["s1"]["svg"] == layers and by["s1"]["kind"] == "shape"
    assert by["s2"]["kind"] == "tile" and by["s2"]["label"] == "a cone"
    assert by["g"]["logo"]["plate"] == "#f4f3ef" and by["g"]["label"] == "GitHub" and by["g"]["logo"]["d"].startswith("M")
    assert by["p"]["img"] == "assets/obj/p.png" and (tmp_path / "proj" / "assets" / "obj" / "p.png").exists()
    assert by["q"]["kind"] == "tile"
    assert by["v"]["kind"] == "card" and by["v"]["text"] == "github.com/features/actions"
    assert r["screen"][0]["img"] == "assets/obj/screen0.png" and r["screen"][0]["text"] == "github.com"


def test_urls_logos_and_outlines():
    from pipeline import objects3d as o3

    assert o3.safe_url("https://github.com/x", dns=False) is None
    for bad in ("http://github.com", "https://localhost/a", "https://10.0.0.2", "https://box.local", "https://alfa.tail3294ae.ts.net",
                "https://user:pw@github.com", "ftp://github.com"):
        assert o3.safe_url(bad, dns=False), bad
    lg = o3.find_logo("git hub")
    assert lg and lg["title"] == "GitHub" and lg["hex"] == "#181717"
    assert o3.find_logo("Definitely Not A Brand") is None
    from pipeline.theme import contrast

    for hx in ("#181717", "#2496ed", "#ffd700", "#777777"):
        fg, plate = o3.logo_colours(hx, "#151519")
        assert contrast(fg, plate) >= 2.2
    assert o3.path_problem("M10 10 L90 10 L50 90 Z") is None
    assert "closed" in o3.path_problem("M10 10 L90 10 L50 90")
    assert "commands" in o3.path_problem("M10 10 <script>")
    assert "0-100" in o3.path_problem("M10 10 L900 10 L50 90 Z")


def test_outlines_come_from_the_library_or_one_call(tmp_path, monkeypatch):
    import logging

    from pipeline import llm, objects3d as o3
    from pipeline.schemas.stage3d import Shapes3D

    monkeypatch.setattr(o3, "SHAPE_LIB", tmp_path / "lib")
    monkeypatch.setattr(o3, "review_shapes", lambda *a, **k: {})  # the look-over has its own test
    calls = []

    def fake(prompt, ask, schema, **kw):
        calls.append(ask)
        ids = [ln.split("'")[1] for ln in ask.splitlines() if ln.startswith("- id '")]
        return Shapes3D(shapes=[{"id": i, "layers": [{"role": "body", "depth": 0.3, "d": "M10 10 L90 10 L50 90 Z"}]} for i in ids])

    monkeypatch.setattr(llm, "complete", fake)
    monkeypatch.setattr(llm, "engine_for", lambda cfg, part: "claude")
    plan = _made_plan([{"id": "a", "kind": "shape", "slot": "center", "enter": 1, "leave": 3, "draw": "a funnel"},
                       {"id": "b", "kind": "shape", "slot": "left", "enter": 4, "leave": 6, "draw": "a cone"}])
    got = o3.make_shapes(None, tmp_path, plan, None, logging.getLogger("t"))
    assert set(got) == {"a", "b"} and len(calls) == 1 and len(list((tmp_path / "lib").glob("*.json"))) == 2
    got2 = o3.make_shapes(None, tmp_path, plan, None, logging.getLogger("t"))
    assert got2 == got and len(calls) == 1  # the library answers, no second call


def test_engine_has_the_made_objects_and_layouts():
    js = (stage3d.TEMPLATE / "engine3d.js").read_text(encoding="utf-8")
    for s in ('import { SVGLoader }', "function extrude(", 'case "shape"', 'case "logo"', 'case "picture"', 'case "window"',
              "function layoutPos(", 'case "ring"', 'case "conveyor"', 'case "stack"', 'case "wall"', 'case "path"', 'case "split"',
              "placeDress(t)", "...READY]", "function drawShot(", 'e.show === "shot"'):
        assert s in js, s
    assert "addons/loaders/SVGLoader.js" in stage3d.THREE_FILES


def test_realism_light_and_surfaces_are_picked_and_shipped():
    """OWNER 2026-12-29 realism: a photographed light per world mood (its own pick, else one for its set; light worlds get
    daylight), the HDRI + surface maps exist, and the engine uses them with contact shadows and a lens focus."""
    from pipeline import stage3d
    w = _world()
    assert stage3d.env_for(w) in stage3d.ENV_FILES
    assert stage3d.env_for(w.model_copy(update={"env": "dusk"})) == "dusk"
    light = w.model_copy(update={"palette": w.palette.model_copy(update={"ground": "#f2efe8"})})
    assert stage3d.env_for(light) in ("soft_window", "overcast", "studio")
    for name in stage3d.ENV_FILES.values():
        assert (stage3d.ENV_DIR / "hdri" / f"{name}.hdr").exists()
    for n in ("smudge", "plaster", "concrete"):
        for k in ("nor", "rough"):
            assert (stage3d.ENV_DIR / "surface" / f"{n}_{k}.jpg").exists()
    eng = (stage3d.TEMPLATE / "engine3d.js").read_text(encoding="utf-8")
    for needle in ("GTAOPass", "BokehPass", "HDRLoader", "environmentRotation", "dress(", "syncLensCams"):
        assert needle in eng
    assert "addons/loaders/HDRLoader.js" in stage3d.THREE_FILES


def test_a_bad_drawing_is_redrawn_after_a_look(tmp_path, monkeypatch):
    """OWNER 2026-12-29 ("some of the video objects are not well drawn ... u need to see them"): Claude looks at the
    drawings once; a rejected one is redrawn; a look that failed is not remembered as done."""
    import logging

    from pipeline import llm, objects3d as o3
    from pipeline.schemas.stage3d import ShapeReview, Shapes3D

    monkeypatch.setattr(o3, "SHAPE_LIB", tmp_path / "lib")
    monkeypatch.setattr(o3, "shape_sheet", lambda got, want, out: True)
    monkeypatch.setattr(llm, "engine_for", lambda cfg, part: "claude")
    asks, looks, broken = [], [], [True]

    def fake(prompt, ask, schema, **kw):
        if schema is ShapeReview:
            looks.append(kw["images"])
            if broken[0]:
                raise RuntimeError("no answer")
            return ShapeReview(bad=[{"id": "b", "fix": "the cone needs a round base"}])
        asks.append(ask)
        ids = [ln.split("'")[1] for ln in ask.splitlines() if ln.startswith("- id '")]
        d = "M20 20 L80 20 L50 80 Z" if "round base" in ask else "M10 10 L90 10 L50 90 Z"
        return Shapes3D(shapes=[{"id": i, "layers": [{"role": "body", "depth": 0.3, "d": d}]} for i in ids])

    monkeypatch.setattr(llm, "complete", fake)
    plan = _made_plan([{"id": "a", "kind": "shape", "slot": "center", "enter": 1, "leave": 3, "draw": "a funnel"},
                       {"id": "b", "kind": "shape", "slot": "left", "enter": 4, "leave": 6, "draw": "a cone"}])
    log = logging.getLogger("t")
    o3.make_shapes(None, tmp_path, plan, None, log)  # the look fails: drawings kept, not marked as seen
    broken[0] = False
    got = o3.make_shapes(None, tmp_path, plan, None, log)
    assert len(looks) == 2 and len(asks) == 2 and "round base" in asks[1] and "'a'" not in asks[1]
    assert got["b"][0]["d"].startswith("M20") and got["a"][0]["d"].startswith("M10")
    assert o3.make_shapes(None, tmp_path, plan, None, log) == got and len(looks) == 2  # looked at once


def test_every_object_gets_its_own_space():
    """OWNER 2026-12-29 ("so that they dont overlap"): the engine's box solver leaves no two boxes touching, whatever the
    sizes, and never reports an arrangement as fine when it is not. Runs the real functions from the engine in Node."""
    import json
    import shutil
    import subprocess
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    src = (stage3d.ENGINE_DIR / "engine3d.js").read_text(encoding="utf-8") if hasattr(stage3d, "ENGINE_DIR") else \
        (Path(__file__).parents[1] / "compositions/templates/stage3d/engine3d.js").read_text(encoding="utf-8")
    assert "arrange(); renderAt(0);" in src and "arrAt(o.id, t)" in src
    body = src[src.index("function relax("):src.index("const ARR = {}")]
    js = ("const FLAT=false,GAP=0.08,PY=2.66,clamp=(x,a=0,b=1)=>Math.min(b,Math.max(a,x));\n" + body + """
const R={x0:-0.99,x1:1.44,y0:1.7,y1:3.57},hero=[{x:0,y:-0.77,w:2.28,h:4.77}],bad=[];let seed=7;const rnd=()=>(seed=(seed*16807)%2147483647)/2147483647;
for(let k=0;k<150;k++){const n=1+k%4,items=Array.from({length:n},(_,i)=>{const w=0.5+rnd()*1.3,h=0.5+rnd()*1.0;return{id:"o"+i,size:(s)=>[w*s,h*s],lh:()=>0,dx:(rnd()-0.5)*2,dy:PY+(rnd()-0.5)*1.4};});
 const b=solve(items,hero,R,{}); if(!b){bad.push("none "+k);continue;}
 const all=[...b.bx,...hero]; for(let i=0;i<all.length;i++)for(let j=i+1;j<all.length;j++){const p=all[i],q=all[j];if((p.w+q.w)/2-Math.abs(p.x-q.x)>0.001&&(p.h+q.h)/2-Math.abs(p.y-q.y)>0.001)bad.push([k,i,j]);}
 b.bx.forEach((p)=>{if(p.x-p.w/2<R.x0-0.03||p.x+p.w/2>R.x1+0.03||p.y+p.h/2>R.y1+0.03)bad.push("out "+k);});}
console.log(JSON.stringify(bad));""")
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr[-500:]
    assert json.loads(out.stdout) == []


def test_the_hero_moves_instead_of_standing_still():
    from types import SimpleNamespace

    from pipeline.schemas.stage3d import HeroMove

    src = (stage3d.ROOT / "compositions/templates/stage3d/engine3d.js").read_text(encoding="utf-8")
    assert "function heroAt(" in src and "function drawPhone(" in src and "setPoses();" in src
    words = [SimpleNamespace(word=f"w{i}", start=i * 0.5, end=i * 0.5 + 0.4) for i in range(60)]
    base = dict(hero="phone", objects=[dict(id="a", kind="chip", slot="left", enter=20, leave=30, label="A", tone="accent")], beats=[],
                screen=[dict(word=0, show="blank"), dict(word=8, show="alert", text="Hi"), dict(word=22, show="list", items=["x"])])
    p = Plan3D.model_validate(base)
    auto = stage3d.hero_poses(p, words, stage3d._spans(p, words, 30), 30)
    assert auto[0]["t"] == 0 and len({q["pose"] for q in auto}) >= 2 and "close" in {q["pose"] for q in auto}
    own = p.model_copy(update={"hero_moves": [HeroMove(word=10, pose="away"), HeroMove(word=2, pose="left")]})
    assert [q["pose"] for q in stage3d.hero_poses(own, words, {}, 30)] == ["left", "away"]
    assert stage3d.hero_poses(p.model_copy(update={"hero": "none"}), words, {}, 30) == []


def test_flat_cutouts_are_a_choice_and_3d_stays_the_default():
    from pipeline.config import Config
    from pipeline.schemas.stage3d import World3D
    assert World3D.model_fields["objects"].default == "3d"
    studio = Config.model_fields["studio"].annotation
    assert studio.model_fields["objects3d"].default == "3d"
    js = (stage3d.TEMPLATE / "engine3d.js").read_text(encoding="utf-8")
    assert 'const FLAT = W.objects === "flat"' in js
    # 2D has no light, lens or tilt, and every stock object has a cut-out of its own
    for p in ("gtao", "dof", "bloom"):
        assert f"if (!FLAT) composer.addPass({p});" in js
    flat = js[js.index("function buildFlat("):js.index("function flatHero(")]
    for kind in ("shape", "key", "chip", "padlock", "cloud", "server", "shield", "file", "orb", "logo", "picture", "tile", "counter", "window"):
        assert f'case "{kind}"' in flat, kind
    hero = js[js.index("function flatHero("):js.index("if (FLAT && HERO) flatHero();")]
    for kind in ("laptop", "monitor", "phone", "server_rack"):
        assert f'"{kind}"' in hero, kind


def test_a_cut_out_video_always_has_a_device_and_paintings_stay():
    w = _world().model_copy(update={"objects": "flat", "hero": "none"})
    assert any("hero none" in p for p in stage3d.world_problems(w, []))
    assert stage3d.force_variety(w, [{"hero": "phone", "set": "x", "camera": "y"}]).hero == "laptop"
    assert stage3d.force_variety(w, []).hero == "phone"
    js = (stage3d.ROOT / "compositions" / "templates" / "stage3d" / "engine3d.js").read_text(encoding="utf-8")
    assert "if (!f || rec.still) return;" in js  # a painting is not wiped on every frame
    assert "res.status() >= 400" in (stage3d.ROOT / "pipeline" / "shot3d.cjs").read_text(encoding="utf-8")
    assert "gravatar" in (stage3d.ROOT / "pipeline" / "shot3d.cjs").read_text(encoding="utf-8")  # real people are hidden on real pages


def test_a_terminal_line_never_gets_a_second_prompt():
    js = (stage3d.ROOT / "compositions" / "templates" / "stage3d" / "engine3d.js").read_text(encoding="utf-8")
    fn = js[js.index("function termLine("):js.index("function phoneText(")]
    calls = 'console.log(JSON.stringify([termLine("npm test", ["npm test"]), termLine("$ ollama run", []), ' \
            'termLine(">>> Hi", [">>> Hi", "Hello"]), termLine("Hello", [">>> Hi", "Hello"])]))'
    out = subprocess.run(["node", "-e", fn + calls], capture_output=True, text=True, timeout=30, check=True).stdout
    assert json.loads(out) == [["$", "npm test"], ["$", "ollama run"], [">>>", "Hi"], ["", "Hello"]]
    assert '"$ " + ln' not in js


def test_a_2d_project_is_shown_in_the_phone_safe_box_once(tmp_path):
    """OWNER 2026-12-31: "make the 2d videos phone fit as well"."""
    from pipeline.vertical import SAFE_SCALE

    (tmp_path / "assets").mkdir()
    (tmp_path / "compositions").mkdir()
    page = (stage3d.TEMPLATE / "index.html").read_text(encoding="utf-8").replace("{{PLAN_JSON}}", '{"a": 1}')
    (tmp_path / "index.html").write_text(page, encoding="utf-8")
    (tmp_path / "compositions" / "outro.html").write_text((stage3d.TEMPLATE / "outro.html").read_text(encoding="utf-8"), encoding="utf-8")
    eng = tmp_path / "assets" / "engine3d.js"
    eng.write_text((stage3d.TEMPLATE / "engine3d.js").read_text(encoding="utf-8"), encoding="utf-8")
    assert stage3d.phone_fit(tmp_path) and not stage3d.phone_fit(tmp_path)  # the second time there is nothing left to do
    out, js = (tmp_path / "index.html").read_text(encoding="utf-8"), eng.read_text(encoding="utf-8")
    assert out.count(f"window.__plan3d.safe = {{scale: {SAFE_SCALE}") == 1 and out.count("scale(0.84)") == 1
    assert js.count("camera.setViewOffset(") == 1 and js.index("camera.setViewOffset(") < js.index("composer.render();") < js.index("camera.clearViewOffset()")
    assert "width: 605px" in (tmp_path / "compositions" / "outro.html").read_text(encoding="utf-8")
    widest = stage3d.PHONE_TEXT * 920 / 2 + abs((0.36 * 1080 - 540) * (1 - SAFE_SCALE))
    assert widest < 540 - 0.09 * 1080  # the widest caption line stays clear of what a tall phone cuts off
