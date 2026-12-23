"""Motion explainer (pipeline/house.py): look/plan checks, every device builds, design is cached and repaired (mocked LLM)."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from pipeline import house
from pipeline.schemas.house import HousePlan

ICON = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200"><circle class="c" cx="100" cy="100" r="60" fill="red"/><path class="a" d="M40 40 L160 160"/><rect class="f c" x="60" y="60" width="80" height="80"/><line class="g dash" x1="0" y1="190" x2="200" y2="190"/></svg>'
MAP = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 400"><path class="c" d="M40 40 L360 60 L340 360 L60 340 Z"/><circle class="af" cx="120" cy="120" r="9"/><circle class="af" cx="220" cy="200" r="9"/><circle class="af" cx="300" cy="300" r="9"/></svg>'
WIDE = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 600"><rect class="c" x="100" y="100" width="800" height="400"/><path class="m" d="M200 500 L500 200 L800 500 Z"/><line class="a" x1="100" y1="550" x2="900" y2="550"/></svg>'
PANO = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 4000 500"><line class="c" x1="0" y1="430" x2="4000" y2="430"/><rect class="c" x="300" y="300" width="200" height="130"/><rect class="c" x="2600" y="300" width="200" height="130"/><circle class="g" cx="3500" cy="200" r="60"/></svg>'

LOOK = {"name": "Test Look", "why": "test", "palette": {"bg": "#F2EDE4", "ink": "#1B1B1B", "accent": "#B3261E", "muted": "#8C8478", "card": "#FBF8F3"},
        "headline_font": "anton", "body_font": "montserrat", "quote_font": "eb-garamond", "art_style": "line", "texture": "paper",
        "background": "panorama", "cards": "soft", "motion": "snappy", "transition": "pop", "captions": "pop", "caption_case": "upper", "score": "pulse",
        "align": "center", "anchor": "middle", "caption_position": "low", "chrome": "none"}  # fmt: skip


def words_for(text: str, start: float = 0.2, step: float = 0.32) -> list[dict]:
    return [{"word": w, "start": round(start + k * step, 3), "end": round(start + k * step + 0.25, 3), "sentence": 0} for k, w in enumerate(text.split())]


def full_plan() -> tuple[dict, list[dict], float]:
    """A plan that uses all 14 devices, with words spoken at known times."""
    words = words_for(" ".join(f"word{k}" for k in range(200)))
    devs = [d for d in house.DEVICES if d not in house.PROJECT_DEVICES]  # stack/build/flow: LinkedIn project shorts only
    scenes = []
    for k, dev in enumerate(devs):
        s0, s1 = k * 3.0, (k + 1) * 3.0
        mid = s0 + 1.2
        sc = {"scene": k + 1, "start": s0, "end": s1, "device": dev, "captions": [], "sfx": [{"t": s0 + 0.1, "kind": "whoosh"}, {"t": mid, "kind": "impact"}]}
        sc |= {
            "headline": {"text": "THREE DAYS?", "accent": "DAYS?", "label": "THE PLAN", "swap_text": "FORTY DAYS.", "swap_at": mid},
            "big-number": {"value": 1234.5, "decimals": 1, "prefix": "$", "suffix": "M", "label": "SPENT", "at": mid},
            "blocks": {"solid": 3, "dashed": 2, "at": mid, "total": 20, "swap_at": mid + 0.8, "text": "3 DAYS", "swap_text": "20 DAYS", "block_times": [s0 + 0.3, s0 + 0.5, s0 + 0.7]},
            "hero": {"art": "scene", "label": "THE DESK", "text": "PLAN", "at": mid},
            "photo": {"art": "tallpic", "label": "FOCUS", "text": "THE DESK AT DAWN", "accent": "DAWN", "focus": "top", "at": mid},
            "gauge": {"lo": "LIMITED", "hi": "TOTAL", "gauge_from": 0.1, "gauge_to": 0.9, "at": mid, "label": "IMPACT"},
            "list": {"items": [{"art": "thing", "label": "ONE", "at": s0 + 0.4}, {"art": "thing", "label": "TWO", "at": s0 + 0.9},
                               {"label": "THREE", "at": s0 + 1.4}, {"art": "thing", "at": s0 + 1.9}]},  # fmt: skip
            "compare": {"left": {"label": "NOW", "art": "place"}, "right": {"label": "THEN", "value": "43 DAYS"}, "symbol": "≈", "at": mid, "right_at": mid + 0.5},
            "bars": {"items": [{"label": "A", "value": 10, "at": s0 + 0.5}, {"label": "B", "value": 43, "at": s0 + 1.0}], "suffix": "%", "label": "SHARE"},
            "timeline": {"items": [{"label": "1991", "at": s0 + 0.5}, {"label": "TODAY", "at": s0 + 1.5}]},
            "steps": {"items": [{"label": "STRIKE", "art": "thing", "at": s0 + 0.4}, {"label": "PARALYSIS", "at": s0 + 1.2}, {"label": "TALKS", "at": s0 + 2.0}]},
            "map": {"art": "place", "label": "THE REGION", "at": mid},
            "quote": {"quote": " ".join(w["word"] for w in words if s0 <= w["start"] < s1)[:60], "attribution": "A PERSON, A ROLE", "attribution_at": s0 + 0.4},
            "question": {"text": "WHO IS LEFT?", "art": "scene", "at": mid},
            "endcard": {"lines": ["JUDGE THE TARGETS,", "NOT THE NUMBER."], "accent": "TARGETS", "at": mid},
            "annotate": {"art": "scene", "callouts": [{"label": "THE ROOF", "region": "top", "at": s0 + 0.6},
                                                      {"label": "THE DOOR", "region": "bottom-right", "at": s0 + 1.2}]},
            "zoom": {"art": "scene", "focus": "top-right", "at": mid, "label": "THE DETAIL"},
            "scale": {"items": [{"art": "thing", "label": "SMALL", "value": 10, "at": s0 + 0.4}, {"art": "thing", "label": "BIG", "value": 40, "at": s0 + 1.2}]},
            "units": {"art": "thing", "total": 20, "solid": 4, "at": mid, "label": "1 IN 5"},
        }[dev]
        if dev != "quote":
            spoken = [w["word"] for w in words if s0 <= w["start"] < s1]
            sc["captions"] = [" ".join(spoken[i : i + 3]) for i in range(0, len(spoken), 3)]
            sc["captions"][0] = "*" + sc["captions"][0]
        scenes.append(sc)
    plan = {"look": dict(LOOK), "art": [{"id": "thing", "kind": "icon", "description": "a thing"}, {"id": "place", "kind": "map", "description": "a place"},
                                        {"id": "scene", "kind": "wide", "description": "a scene"}, {"id": "pano", "kind": "panorama", "description": "a strip"},
                                        {"id": "tallpic", "kind": "tall", "description": "a quiet desk at dawn by a window"}],
            "scenes": scenes}  # fmt: skip
    return plan, words, len(devs) * 3.0


ART = {"thing": ICON, "place": MAP, "scene": WIDE, "pano": PANO, "tallpic": WIDE}


def test_plan_schema_accepts_full_plan():
    plan, _, _ = full_plan()
    HousePlan.model_validate(plan)


def test_fit_keeps_text_inside_width():
    size, lines = house.fit("WHO IS LEFT TO NEGOTIATE WITH AFTER ALL OF THIS", "montserrat", 900, 230, 60, 3)
    assert len(lines) <= 3
    assert all(len(ln) * size * house.FONT_WIDTH["montserrat"] <= 900 for ln in lines)
    big, one = house.fit("43", "anton", 900, 330, 100, 1)
    assert big == 330 and one == ["43"]


def test_accent_survives_line_breaks():
    html = house.lines_html(["JUDGE THE", "TARGETS NOW"], "the targets")
    assert html.count('class="acc"') == 2


@pytest.mark.parametrize("look_change,expect", [
    ({}, None),
    ({"palette": {**LOOK["palette"], "ink": "#9A958F"}}, "ink"),
    ({"palette": {**LOOK["palette"], "accent": "#E9C9C4"}}, "accent"),
    ({"palette": {**LOOK["palette"], "muted": "#EDE8DF"}}, "muted"),
])  # fmt: skip
def test_look_contrast(look_change, expect):
    probs = house.look_problems({**LOOK, **look_change}, [])
    if expect is None:
        assert probs == []
    else:
        assert any(p.startswith(expect) for p in probs), probs


def test_look_must_differ_from_recent():
    recent = [{"name": "Old", **{k: LOOK[k] for k in house.LOOK_KEYS}, "bg": LOOK["palette"]["bg"], "accent": LOOK["palette"]["accent"]}]
    probs = house.look_problems(LOOK, recent)
    assert any("too close" in p for p in probs) and any("same art style and motion" in p for p in probs)
    other = {**LOOK, "art_style": "flat", "motion": "drift", "background": "dots", "captions": "karaoke", "score": "pad",
             "palette": {**LOOK["palette"], "bg": "#14202B", "ink": "#EEF2F5", "accent": "#F2B134", "muted": "#5A6B7A", "card": "#1D2C3A"}}  # fmt: skip
    assert house.look_problems(other, recent) == []


def test_full_plan_has_no_fatal_problems():
    plan, words, duration = full_plan()
    fatal, _ = house.plan_problems(house.normalise(plan, duration), words, duration)
    assert fatal == []


def test_plan_problems_catch_broken_plans():
    plan, words, duration = full_plan()
    plan["scenes"][3]["art"] = "missing"
    plan["scenes"][10]["art"] = "thing"  # map device with an icon
    plan["scenes"][5]["items"] = plan["scenes"][5]["items"][:1]
    plan["scenes"][0]["text"] = None
    plan["look"]["background"] = "panorama"
    plan["art"] = [a for a in plan["art"] if a["kind"] != "panorama"]
    fatal, _ = house.plan_problems(house.normalise(plan, duration), words, duration)
    text = " | ".join(fatal)
    for bit in ("'missing' is not in the art list", "is a icon, needs map", "1 items", "needs `text`", "no art piece has kind 'panorama'"):
        assert bit in text, text


def test_plan_problems_soft_variety_and_captions():
    plan, words, duration = full_plan()
    for sc in plan["scenes"][:3]:
        sc["device"] = "headline"
        sc["text"] = "SAME"
    plan["scenes"][4]["captions"] = []
    _, soft = house.plan_problems(house.normalise(plan, duration), words, duration)
    assert any("never 3 in a row" in s for s in soft)
    assert any("scene 5" in s and "captions cover" in s for s in soft)


def test_normalise_makes_scenes_contiguous_and_clamps_times():
    plan, _, duration = full_plan()
    plan["scenes"][0]["start"] = 0.4
    plan["scenes"][1]["start"] = 3.2
    plan["scenes"][1]["at"] = 99.0
    plan["scenes"][-1]["end"] = duration - 2
    p = house.normalise(plan, duration)
    s = p["scenes"]
    assert s[0]["start"] == 0 and s[-1]["end"] == duration
    assert all(abs(a["end"] - b["start"]) < 1e-9 for a, b in zip(s, s[1:]))
    assert s[1]["at"] <= s[1]["end"] - 0.3


@pytest.mark.parametrize("variant", [
    {},
    {"art_style": "flat", "texture": "halftone", "background": "grid", "cards": "outline", "motion": "bouncy", "transition": "wipe", "captions": "karaoke"},
    {"art_style": "cutout", "texture": "scanlines", "background": "shapes", "cards": "none", "motion": "drift", "transition": "flip", "captions": "highlight",
     "headline_font": "fraunces", "body_font": "space-grotesk", "quote_font": "instrument-serif", "caption_case": "sentence"},
    {"art_style": "blueprint", "texture": "none", "background": "dots", "cards": "flat", "motion": "mechanical", "transition": "blur", "captions": "block",
     "palette": {"bg": "#13243A", "ink": "#EAF1F8", "accent": "#FFB547", "muted": "#5F7EA0", "card": "#1B3150"}},
])  # fmt: skip
def test_every_device_builds_in_every_look(tmp_path, variant):
    plan, words, duration = full_plan()
    plan["look"] |= variant
    if plan["look"]["background"] != "panorama":
        plan["art"] = [a for a in plan["art"] if a["kind"] != "panorama"]
    plan = house.normalise(plan, duration)
    audio = tmp_path / "mix.wav"
    audio.write_bytes(b"RIFF0000WAVE")
    run_dir = tmp_path / "run"
    proj = house.build_project(run_dir, "s01", plan, ART, words, audio, duration)
    comps = sorted((proj / "compositions").glob("*.html"))
    assert len(comps) == len(plan["scenes"]) + 2
    index = (proj / "index.html").read_text(encoding="utf-8")
    for c in comps:
        body = c.read_text(encoding="utf-8")
        assert 'window.__timelines["' in body
        assert not re.search(r"#[0-9A-Fa-f]{6}\b", body), f"{c.name} writes a colour (only CSS variables allowed)"
        assert "fill=\"red\"" not in body  # the drawing's own colours are stripped
    assert "--accent:" in index and "@font-face" in index
    for fam in {plan["look"]["headline_font"], plan["look"]["body_font"], plan["look"]["quote_font"]}:
        assert (proj / "assets" / "fonts" / fam).is_dir()
    caps = (proj / "compositions" / "captions.html").read_text(encoding="utf-8")
    assert caps.count('class="clip cap"') > 10


def test_a_4x5_copy_scales_the_916_layout_into_the_feed_frame(tmp_path):
    # LinkedIn project shorts: the same plan, pictures and sound, built again at 1080x1350 into project_4x5/
    plan, words, duration = full_plan()
    plan["art"] = [a for a in plan["art"] if a["kind"] != "panorama"]
    plan = house.normalise(plan, duration)
    plan["look"]["background"] = "dots"
    audio = tmp_path / "mix.wav"
    audio.write_bytes(b"RIFF0000WAVE")
    run_dir = tmp_path / "run"
    p916 = house.build_project(run_dir, "s01", plan, ART, words, audio, duration)
    tok = house._FRAME.set("4x5")
    try:
        p45 = house.build_project(run_dir, "s01", plan, ART, words, audio, duration)
    finally:
        house._FRAME.reset(tok)
    assert house.frame_h() == 1920 and p916.name == "project" and p45.name == "project_4x5"
    i916, i45 = (p / "index.html" for p in (p916, p45))
    assert 'data-height="1920"' in i916.read_text(encoding="utf-8") and 'data-resolution="portrait"' in i916.read_text(encoding="utf-8")
    idx = i45.read_text(encoding="utf-8")
    assert 'data-height="1920"' not in idx and idx.count('data-height="1350"') >= len(plan["scenes"]) + 3 and "height: 1350px" in idx
    pos = house.structure(plan["look"])["caption_position"]
    k, fx, fy = house.fit_4x5(pos)
    g, f = house.GEOMETRY[pos], house.FIT_4X5[pos]
    assert abs(g["top"] * k + fy - f["top"]) < 0.01 and abs(g["height"] * k - f["height"]) < 0.01 and abs(fx * 2 + 1080 * k - 1080) < 0.01
    assert f"scale({k:.4f})" in idx and f"top: {f['cap']}px" in idx  # captions in 4:5 pixels
    scene = (p45 / "compositions" / "s01.html").read_text(encoding="utf-8")
    assert '<div class="fit"><div class="cam"' in scene and 'data-height="1350"' in scene
    assert 'class="fit"' not in (p916 / "compositions" / "s01.html").read_text(encoding="utf-8")
    for pos2, f2 in house.FIT_4X5.items():  # every 4:5 content box and caption line sits inside the frame
        assert 0 < f2["top"] and f2["top"] + f2["height"] <= 1350 and 60 < f2["cap"] < 1290


def project_plan() -> tuple[dict, list[dict], float]:
    """A LinkedIn build walkthrough: headline, stack, flow, three build steps (one with a screenshot), list, endcard."""
    plan, words, duration = full_plan()
    s = lambda k: (k * 3.0, (k + 1) * 3.0)  # noqa: E731
    it = lambda label, k, note=None, art=None: {"label": label, "note": note, "art": art, "value": None, "at": s(k)[0] + 0.5}  # noqa: E731
    scenes = [
        {"device": "headline", "text": "NOBODY TYPES INVOICES", "label": "THE PROBLEM"},
        {"device": "stack", "variant": "rows", "label": "Built with", "items": [it("n8n", 1, "runs the workflow"), it("Claude", 1, "reads each invoice"),
                                                                               it("Supabase", 1, "stores everything")]},
        {"device": "flow", "label": "invoice", "items": [it("Inbox", 2), it("AI reads it", 2, "14 details"), it("Accounts", 2)]},
        {"device": "build", "value": 1, "total": 3, "text": "Add an email trigger", "label": "n8n"},
        {"device": "build", "value": 2, "total": 3, "text": "Send each file to the AI", "label": "Claude", "art": "shot1"},
        {"device": "build", "value": 3, "total": 3, "text": "Save it and flag the unclear ones", "accent": "flag"},
        {"device": "list", "variant": "rows", "items": [it("A workflow tool", 6), it("An AI model", 6)]},
        {"device": "endcard", "lines": ["Inbox to accounts", "untouched"]},
    ]
    plan["scenes"] = [{"scene": k + 1, "start": s(k)[0], "end": s(k)[1], "captions": [], "sfx": [], **sc} for k, sc in enumerate(scenes)]
    duration = s(len(scenes))[0]
    return plan, words, duration


def test_a_linkedin_build_walkthrough_uses_its_own_devices_and_no_charts(tmp_path):
    plan, words, duration = project_plan()
    plan = house.normalise(plan, duration)
    kinds = {"shot1": "photo"}
    fatal, _ = house.plan_problems(plan, words, duration, extra_kinds=kinds, project=True)
    assert not [f for f in fatal if "stack" in f or "build" in f or "never uses" in f or "only for LinkedIn" in f], fatal
    podcast = json.loads(json.dumps(plan))
    podcast["scenes"][0]["device"], podcast["scenes"][0]["gauge_from"] = "gauge", 0.1
    assert any("never uses gauge" in f for f in house.plan_problems(podcast, words, duration, extra_kinds=kinds, project=True)[0])
    assert any("only for LinkedIn project shorts" in f for f in house.plan_problems(plan, words, duration, extra_kinds=kinds)[0])
    no_steps = json.loads(json.dumps(plan))
    no_steps["scenes"] = [sc for sc in no_steps["scenes"] if sc["device"] != "build"]
    assert any("`build` scene" in f for f in house.plan_problems(no_steps, words, duration, extra_kinds=kinds, project=True)[0])
    # the walkthrough builds: tool cards with their jobs, a moving packet, numbered steps
    audio = tmp_path / "mix.wav"
    audio.write_bytes(b"RIFF0000WAVE")
    shot = tmp_path / "shot.png"
    shot.write_bytes(PNG_1x1 if "PNG_1x1" in globals() else b"\x89PNG\r\n\x1a\n")
    plan["look"]["walkthrough"] = True  # set by make() for project shorts
    flow = next(sc for sc in plan["scenes"] if sc["device"] == "flow")
    flow["variant"] = "horizontal"
    flow["items"].append({**flow["items"][-1], "label": "Review"})  # 4 boxes: too many side by side -> stacked
    proj = house.build_project(tmp_path / "run", "s01", plan, ART, words, audio, duration, {"shot1": shot})
    comps = {p.stem: p.read_text(encoding="utf-8") for p in (proj / "compositions").glob("s*.html")}
    assert not any("slot('#" in b for b in comps.values())  # items pop in whole: no empty placeholder cards
    assert 'class="flw"' in comps["s03"] and 'class="flw h"' not in comps["s03"]
    assert "fitWide('#s02-st')" in comps["s02"] and "document.fonts.forEach" in comps["s02"]  # text measured after the fonts load
    assert "runs the workflow" in comps["s02"] and 'class="stk"' in comps["s02"] and "Built with" in comps["s02"]
    assert 'class="pkt"' in comps["s03"] and "tl.to('#s03-pk',{y:" in comps["s03"]
    # OWNER 2026-12-07 ("the pagination is still shown" in LinkedIn shorts): "Step 2", never "/ 3" or progress bars
    assert "Step 2<" in comps["s05"] and " / 03" not in comps["s05"] and 'class="bdots"' not in comps["s05"] and "with <b>Claude</b>" in comps["s05"] and "assets/pics/shot1.png" in comps["s05"]
    for body in comps.values():
        assert not re.search(r"#[0-9A-Fa-f]{6}\b", body)  # colours only through the theme's CSS variables


def test_a_project_short_offers_the_owners_pictures_not_a_guest_photo(tmp_path):
    from pipeline import project

    run_dir = tmp_path / "pj0123456789"
    (run_dir / "sources").mkdir(parents=True)
    assert house.project_shots(run_dir) == {}  # no project.json: a video run
    (run_dir / "project.json").write_text(json.dumps({"name": "X"}), encoding="utf-8")
    for n in ("crm-dashboard_v2.png", "notes.md", "flow.jpg"):
        (run_dir / "sources" / n).write_bytes(b"x")
    shots = house.project_shots(run_dir)
    assert list(shots) == ["shot1", "shot2"] and shots["shot1"].name == "crm-dashboard_v2.png"
    assert house.shot_about(shots["shot1"]) == "crm dashboard v2" and project.is_project_dir(run_dir)


def test_design_is_cached_and_repaired(tmp_path, monkeypatch):
    plan, words, duration = full_plan()
    run_dir = tmp_path / "a1b2c3d4e5f"
    (run_dir / "audio").mkdir(parents=True)
    (run_dir / "audio" / "s01.words.json").write_text(json.dumps({"short_id": "s01", "duration_s": duration, "words": words}), encoding="utf-8")
    monkeypatch.setattr(house, "HISTORY", tmp_path / "looks.json")
    broken = json.loads(json.dumps(plan))
    broken["scenes"][3]["art"] = "missing"
    replies = [broken, plan]
    calls = []

    def fake_complete(prompt, text, schema, **kw):
        calls.append(text)
        return schema.model_validate(replies[min(len(calls) - 1, 1)])

    monkeypatch.setattr(house.llm, "complete", fake_complete)

    class Cfg:
        class llm:  # noqa: N801
            script_engine = "claude"

    class Log:
        def info(self, *a): pass
        def warning(self, *a): pass

    got = house.design(Cfg, run_dir, "s01", Log())
    assert len(calls) == 2 and "'missing' is not in the art list" in calls[1]
    assert got["scenes"][3]["art"] == "scene"
    assert json.loads((tmp_path / "looks.json").read_text())[-1]["name"] == "Test Look"
    house.design(Cfg, run_dir, "s01", Log())
    assert len(calls) == 2  # cached
    house.design(Cfg, run_dir, "s01", Log(), bias="dark and calm")
    assert len(calls) == 4  # a new leaning designs again; the same look as last time is sent back once for a change
    assert "same art style and motion" in calls[3]


@pytest.mark.parametrize("score", ["pulse", "pad", "tick", "drone", "none"])
def test_every_score_synthesises(tmp_path, score):
    from pipeline.tools import find_exe

    try:
        find_exe("ffmpeg")
    except Exception:
        pytest.skip("ffmpeg not available")
    voice = tmp_path / "voice.wav"
    house._ff(["-f", "lavfi", "-i", "sine=f=220:d=2", "-ac", "1", "-ar", "24000", str(voice)])
    plan = {"look": {**LOOK, "score": score}, "scenes": [{"sfx": [{"t": 0.2, "kind": k} for k in ("whoosh", "impact", "pop", "tick")]}]}
    out = house.make_sound(tmp_path / "w", voice, plan, 2.0, tmp_path / "mix.wav")
    assert out.stat().st_size > 100_000


def test_hold_reveals_moves_a_late_cut_and_captions_follow():
    plan, words, duration = full_plan()
    plan = house.normalise(plan, duration)
    cmp = next(sc for sc in plan["scenes"] if sc["device"] == "compare")
    cmp["right_at"] = cmp["end"] - 0.35
    k = plan["scenes"].index(cmp)
    nxt = plan["scenes"][k + 1]
    for it in nxt.get("items") or []:
        it["at"] = max(it["at"], nxt["start"] + 1.0)
    shown = house.hold_reveals(plan)
    assert shown["scenes"][k]["end"] > cmp["end"] and shown["scenes"][k + 1]["start"] == shown["scenes"][k]["end"]
    assert plan["scenes"][k]["end"] == cmp["end"]  # the saved plan is untouched
    before = sum(len(c["words"]) for c in house.all_caption_chunks(plan, words))
    after = sum(len(c["words"]) for c in house.all_caption_chunks(shown, words))
    assert before == after and all(t is not None for c in house.all_caption_chunks(shown, words) for _, t, _ in c["words"])


def test_qwen_pictures_replace_drawings_but_maps_stay_svg(tmp_path):
    plan, words, duration = full_plan()
    plan = house.normalise(plan, duration)
    pics = {}
    for a in plan["art"]:
        if a["kind"] in house.PHOTO_KINDS:
            f = tmp_path / f"{a['id']}.png"
            f.write_bytes(b"\x89PNG fake")
            pics[a["id"]] = f
    audio = tmp_path / "mix.wav"
    audio.write_bytes(b"RIFF0000WAVE")
    proj = house.build_project(tmp_path / "run", "s01", plan, ART, words, audio, duration, pics)
    hero = next((proj / "compositions").glob("s04.html")).read_text(encoding="utf-8")  # scene 4 = hero (wide piece)
    assert '<img class="art photo piece"' in hero and 'src="assets/pics/scene.png"' in hero
    mp = (proj / "compositions" / "s11.html").read_text(encoding="utf-8")  # scene 11 = map: still a drawing
    assert "<svg" in mp and "<img" not in mp
    assert (proj / "assets" / "pics" / "thing.png").exists()


def test_photo_palette_and_prompt_use_the_look():
    pp = house.photo_palette(LOOK["palette"])
    assert pp["bg_dark"] == LOOK["palette"]["ink"] and pp["accent"] == LOOK["palette"]["accent"]
    assert "Restrained colour palette" in house.photo_look(LOOK["palette"])


def test_rendered_pictures_carry_claudes_colours_and_the_analogy_rule():
    plan, words, duration = full_plan()
    plan = house.normalise(plan, duration)
    fatal, _ = house.plan_problems(plan, words, duration, "qwen")
    assert any("picture_style is missing" in f for f in fatal) and any("need `colors`" in f for f in fatal)
    plan["look"]["picture_style"] = "papercut"
    for a in plan["art"]:
        if a["kind"] in house.PHOTO_KINDS:
            a["colors"] = [{"part": "the body", "color": "ink"}, {"part": "the top", "color": "accent"}]
            a["backdrop"] = "card"
    assert house.plan_problems(plan, words, duration, "qwen")[0] == []
    plan["art"][0]["description"] = "a stack of poker chips"
    assert any("comparison" in f for f in house.plan_problems(plan, words, duration)[0])

    class Cfg:
        class studio:  # noqa: N801
            lightning, lightning_guardrails = True, "Sharp focus."

        class house:  # noqa: N801
            qwen_style = "free"

    prompt = house.photo_prompt(Cfg, plan["art"][2], plan["look"])
    pal = plan["look"]["palette"]
    assert pal["ink"].upper() in prompt and pal["accent"].upper() in prompt and pal["card"].upper() in prompt
    assert "paper-collage" in prompt.lower() and "Sharp focus." in prompt and prompt.endswith(house.FLAT_END)


def test_pictures_are_never_3d():
    # OWNER 2026-11-28: no 3D pictures. Claude cannot pick 3d or clay, and an old or missing style paints instead
    plan, _, duration = full_plan()
    for style in ("3d", "clay"):
        with pytest.raises(Exception):
            HousePlan.model_validate({**plan, "look": {**plan["look"], "picture_style": style}})

    class Cfg:
        class studio:  # noqa: N801
            lightning, lightning_guardrails = False, ""

        class house:  # noqa: N801
            qwen_style = "free"

    plan = house.normalise(plan, duration)
    piece = next(a for a in plan["art"] if a["kind"] in house.PHOTO_KINDS)
    for style in (None, "3d", "clay"):
        look = {**plan["look"], "picture_style": style}
        for prompt in (house.photo_prompt(Cfg, piece, look), house.tall_prompt(Cfg, piece, look)):
            assert "3D" not in prompt and "clay" not in prompt.lower() and "gouache" in prompt.lower()
            assert "flat 2D" in prompt and prompt.endswith(house.FLAT_END) and "cinematic" not in prompt
    assert house.flat_subject("A gleaming dark blue sedan on a polished, shiny floor") == "A dark blue sedan on a floor"
    assert "soft shadows" not in house.PICTURE_STYLES["papercut"] and "laid flat" in house.PICTURE_STYLES["papercut"]
    assert "3d" not in house.PHOTO_NOTE.lower().replace("never 3d", "")
    from pipeline.config import load_config
    from pipeline import library

    assert load_config().studio.picture_style == "2d" and "3D render" in library.photo_negatives("a car", "2d")


def test_text_like_copies_another_shorts_text_style_and_keeps_it(tmp_path):
    run = tmp_path / "run"
    plan, _, _ = full_plan()
    other = json.loads(json.dumps(plan))
    other["look"] |= {"headline_font": "fraunces", "body_font": "dm-sans", "quote_font": "eb-garamond", "captions": "highlight", "caption_case": "sentence"}
    (run / "house" / "s03").mkdir(parents=True)
    (run / "house" / "s04").mkdir(parents=True)
    (run / "house" / "s03" / "plan.json").write_text(json.dumps(other), encoding="utf-8")
    got = house.apply_overrides(run, "s04", plan, "s03")
    assert got["look"]["headline_font"] == "fraunces" and got["look"]["captions"] == "highlight"
    assert got["look"]["palette"] == plan["look"]["palette"] and plan["look"]["headline_font"] == "anton"  # colours stay, cached plan untouched
    again = house.apply_overrides(run, "s04", plan)  # a later re-render keeps it
    assert again["look"]["body_font"] == "dm-sans"


def test_cutout_prompt_is_strict_and_uses_claudes_colours():
    plan, _, _ = full_plan()
    piece = {"id": "thing", "kind": "icon", "description": "A bridge span over a river",
             "colors": [{"part": "the deck", "color": "ink"}, {"part": "the river", "color": "muted"}, {"part": "the lamp", "color": "accent"}],
             "backdrop": "bg"}  # fmt: skip

    class Cfg:
        class studio:  # noqa: N801
            lightning, lightning_guardrails = True, "smooth unmarked walls, signs and screens"

        class house:  # noqa: N801
            qwen_style = "cutout"

    prompt = house.photo_prompt(Cfg, piece, plan["look"])
    pal = plan["look"]["palette"]
    assert prompt.startswith("A minimal flat cut-paper collage illustration") and "a bridge span over a river" in prompt
    for role in ("ink", "muted", "accent"):
        assert pal[role].upper() in prompt
    assert "walls" not in prompt and "signs" not in prompt  # nothing unwanted is named (Lightning has no negative prompt)
    assert "These are the only colours" in prompt and "pure green (#00B140) colour from edge to edge" in prompt  # icon: keyed out
    assert "frame" not in prompt  # Qwen paints a framed card when it reads "frame"
    wide = house.photo_prompt(Cfg, {**piece, "kind": "wide"}, plan["look"])
    assert "solid" in wide and "green" not in wide and pal["card"].upper() in wide


@pytest.mark.parametrize("struct", [
    {"align": "left", "anchor": "top", "caption_position": "top", "chrome": "header", "background": "grid"},
    {"align": "right", "anchor": "bottom", "caption_position": "bottom", "chrome": "frame", "background": "dots"},
    {"align": "center", "anchor": "middle", "caption_position": "low", "chrome": "progress"},
])  # fmt: skip
def test_every_structure_and_variant_builds(tmp_path, struct):
    plan, words, duration = full_plan()
    plan["look"] |= struct
    if plan["look"]["background"] != "panorama":
        plan["art"] = [a for a in plan["art"] if a["kind"] != "panorama"]
    alt = {"headline": "huge", "big-number": "ring", "hero": "circle", "compare": "stacked", "timeline": "horizontal", "list": "rows"}
    for sc in plan["scenes"]:
        sc["variant"] = alt.get(sc["device"])
    plan = house.normalise(plan, duration)
    plan["title"] = "A test title"
    audio = tmp_path / "mix.wav"
    audio.write_bytes(b"RIFF0000WAVE")
    proj = house.build_project(tmp_path / "run", "s01", plan, ART, words, audio, duration)
    index = (proj / "index.html").read_text(encoding="utf-8")
    # OWNER 2026-12-17: a 9:16 short never puts its captions at the bottom (Instagram / Shorts cut and cover it there)
    pos = "low" if struct["caption_position"] == "bottom" else struct["caption_position"]
    assert f"text-align: {struct['align']}" in index and f"top: {house.GEOMETRY[pos]['cap']}px" in index
    assert "top: 1640px" not in index
    bg = (proj / "compositions" / "bg.html").read_text(encoding="utf-8")
    if struct["chrome"] == "frame":
        assert "chrome-frame" in bg
    else:  # OWNER 2026-12-07: no title strip / page counter and no progress bar, even when a plan asks for them
        assert "chrome-hdr" not in bg and "A test title" not in bg and "chrome-prog" not in bg and "/ 0" not in bg
    comps = {c.name: c.read_text(encoding="utf-8") for c in (proj / "compositions").glob("s*.html")}
    allhtml = " ".join(comps.values())
    for bit in ('class="ring"', "circwrap", 'class="pair stacked"', 'class="hline"', 'class="card tile row"'):
        assert bit in allhtml, bit


def test_structure_must_change_between_shorts():
    plan, _, _ = full_plan()
    plan["look"] |= {"align": "left", "anchor": "top", "caption_position": "top", "chrome": "header"}
    devs = [sc["device"] for sc in plan["scenes"]]
    recent = [{"name": "Old", "align": "left", "anchor": "top", "caption_position": "top", "chrome": "header", "devices": devs}]
    probs = " | ".join(house.structure_problems(plan, recent))
    assert "same structure" in probs and "opens with" in probs and "repeat" in probs and "first layout variant" in probs
    plan["look"]["chrome"] = "frame"
    plan["scenes"] = plan["scenes"][::-1]
    plan["scenes"][0]["variant"] = "huge" if plan["scenes"][0]["device"] == "headline" else None
    for sc in plan["scenes"]:
        if sc["device"] == "hero":
            sc["variant"] = "bleed"
    assert house.structure_problems(plan, recent) == []


def test_explaining_variants_build_and_are_counted(tmp_path):
    plan, words, duration = full_plan()
    for sc in plan["scenes"]:
        if sc["device"] == "compare":
            sc["variant"], sc["right"] = "wipe", {"label": "AFTER", "art": "scene"}
            sc["left"]["art"] = "scene"
        if sc["device"] == "steps":
            sc["variant"] = "chain"
            for it in sc["items"]:
                it["art"] = "thing"
        if sc["device"] == "map":
            sc["variant"] = "route"
    plan = house.normalise(plan, duration)
    assert house.plan_problems(plan, words, duration)[0] == []
    assert house.explainers(plan) == {"annotate", "zoom", "scale", "units", "compare:wipe", "steps:chain", "map:route"}
    audio = tmp_path / "mix.wav"
    audio.write_bytes(b"RIFF0000WAVE")
    proj = house.build_project(tmp_path / "run", "s01", plan, ART, words, audio, duration)
    allhtml = " ".join(c.read_text(encoding="utf-8") for c in (proj / "compositions").glob("s*.html"))
    for bit in ('class="card annot"', 'class="zin"', 'class="scale"', 'class="units"', 'class="card wipe"', 'class="chain"', "a route"):
        assert bit in allhtml, bit
    recent = [{"name": "Old", "explainers": sorted(house.explainers(plan))}]
    assert any("same devices as the last short" in p for p in house.structure_problems(plan, recent))


def _png(path: Path, w: int, h: int, rgba: bool) -> Path:
    """A PNG header that png_info reads (the pixels are never decoded in these tests)."""
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + w.to_bytes(4, "big") + h.to_bytes(4, "big") + bytes([8, 6 if rgba else 2]) + b"\x00" * 20)
    return path


def test_drawing_prompt_wraps_claudes_brief_in_the_looks_style_and_colours():
    plan, _, _ = full_plan()
    brief = {"view": "straight side view", "picture": "A small steel cash box with a hinged lid and a round lock on the front",
             "colors": [{"part": "the box", "color": "ink"}, {"part": "the lock", "color": "accent"}, {"part": "the lid", "color": "accent"}]}  # fmt: skip
    for style in house.ART_STYLES:
        look = {**plan["look"], "art_style": style}
        p = house.drawing_prompt({"id": "box", "kind": "icon", "description": "a cash box"}, brief, look)
        assert p.startswith(house.DRAW_STYLES[style].split(":")[0]) and "Straight side view. A small steel cash box" in p
        assert look["palette"]["ink"].upper() in p and look["palette"]["accent"].upper() in p and p.count(look["palette"]["accent"].upper()) == 1
        assert "pure white background" in p  # Qwen paints white exactly; snap.py removes it
        assert "These are the only colours" in p and "green" not in p
        for word in ("sticker", "frame", "no ", "paper texture", "collage"):
            assert word not in p.lower().replace("cut-paper", "")
    wide = house.drawing_prompt({"id": "w", "kind": "panorama", "description": "x"}, brief, plan["look"])
    assert "continuous thin ground line" in wide


def test_drawings_are_drawn_on_the_colour_they_sit_on():
    look = dict(LOOK)
    assert house.draw_ground(look, "icon") == look["palette"]["card"] and house.draw_ground(look, "panorama") == look["palette"]["bg"]
    assert house.draw_ground({**look, "cards": "none"}, "wide") == look["palette"]["bg"]
    dark = {**look, "palette": {"bg": "#101418", "ink": "#F2EEE6", "accent": "#F2A33A", "muted": "#5A6470", "card": "#1A2028"}}
    assert house.draw_backdrop(look) == "#FFFFFF" and house.draw_backdrop(dark) == "#000000"


def test_picture_uses_tell_the_brief_writer_about_callouts_focus_and_units():
    plan, _, duration = full_plan()
    uses = house.picture_uses(house.normalise(plan, duration))
    scene = " ".join(uses["scene"])
    assert "'THE ROOF' points at the top" in scene and "pushes into the top-right region" in scene
    assert any("drawn 20 times" in u for u in uses["thing"]) and "background strip" in uses["pano"][0]


def test_picture_briefs_are_cached_and_cover_every_drawn_piece(tmp_path, monkeypatch):
    plan, _, duration = full_plan()
    plan = house.normalise(plan, duration)
    calls = []

    def fake_complete(prompt, text, schema, **kw):
        calls.append((prompt, text))
        return schema.model_validate({"pictures": [{"id": "thing", "view": "front view", "picture": "a round thing",
                                                    "colors": [{"part": "the thing", "color": "ink"}]}]})  # fmt: skip

    monkeypatch.setattr(house.llm, "complete", fake_complete)

    class Cfg:
        class llm:  # noqa: N801
            script_engine = "claude"

    class Log:
        def info(self, *a): pass

    got = house.picture_briefs(Cfg, tmp_path, "s01", plan, Log())
    assert set(got) == {"thing", "scene", "pano"} and got["thing"]["picture"] == "a round thing"  # the map stays an SVG
    assert got["scene"]["picture"] == "a scene"  # skipped by Claude: drawn from the plan's description
    assert calls[0][0] == house.PICTURE_PROMPT and "callouts:" in calls[0][1]
    house.picture_briefs(Cfg, tmp_path, "s01", plan, Log())
    assert len(calls) == 1


def test_drawn_pictures_keep_their_shape_and_the_panorama_can_be_drawn(tmp_path):
    plan, words, duration = full_plan()
    plan = house.normalise(plan, duration)
    pics = {"thing": _png(tmp_path / "thing.png", 600, 400, True), "scene": _png(tmp_path / "scene.png", 1500, 700, True),
            "pano": _png(tmp_path / "pano.png", 2200, 520, True)}  # fmt: skip
    audio = tmp_path / "mix.wav"
    audio.write_bytes(b"RIFF0000WAVE")
    proj = house.build_project(tmp_path / "run", "s01", plan, ART, words, audio, duration, pics)
    hero = (proj / "compositions" / "s04.html").read_text(encoding="utf-8")
    m = re.search(r'<img class="art photo drawn piece"[^>]*width="(\d+)" height="(\d+)"', hero)
    assert m and abs(int(m.group(1)) / int(m.group(2)) - 1500 / 700) < 0.02  # its real shape, not 16:9
    bg = (proj / "compositions" / "bg.html").read_text(encoding="utf-8")
    assert 'src="assets/pics/pano.png"' in bg and "tl.fromTo('#pano img'" in bg
    assert "inset(0% 100% 0% 0%)" in hero  # a drawing is laid down, not blurred in


def test_claude_reviews_drawings_redraws_rejects_and_keeps_the_better(tmp_path, monkeypatch):
    plan, _, duration = full_plan()
    plan = house.normalise(plan, duration)
    briefs = {k: {"id": k, "view": "front view", "picture": f"a {k}", "colors": [{"part": "it", "color": "ink"}]} for k in ("thing", "scene", "pano")}
    monkeypatch.setattr(house, "picture_briefs", lambda *a, **k: briefs)
    rounds = []

    def fake_round(cfg, d, look, todo, log):
        rounds.append([(a["id"], b["picture"]) for a, b, _ in todo])
        r = lambda b: "r2" if "cleaner" in b["picture"] else "r1"  # noqa: E731  (real files are named by their prompt)
        return {a["id"]: (tmp_path / f"{a['id']}-{r(b)}.png", tmp_path / f"{a['id']}-{r(b)}.preview.png") for a, b, _ in todo}

    monkeypatch.setattr(house, "_draw_round", fake_round)
    asked = []

    def fake_complete(prompt, text, schema, **kw):
        asked.append((prompt, len(kw.get("images") or [])))
        if prompt == house.REVIEW_PROMPT:
            return schema.model_validate({"verdicts": [{"id": "thing", "ok": True}, {"id": "scene", "ok": False, "problem": "blob", "picture": "a cleaner scene"},
                                                       {"id": "pano", "ok": False, "problem": "grain", "picture": "a cleaner strip"}]})  # fmt: skip
        return schema.model_validate({"choices": [{"id": "scene", "better": "second", "why": "clean"}, {"id": "pano", "better": "first", "why": "clearer"}]})

    monkeypatch.setattr(house.llm, "complete", fake_complete)

    class Cfg:
        class llm:  # noqa: N801
            script_engine = "claude"

        class house:  # noqa: N801
            review_drawings = True

    class Log:
        def info(self, *a): pass
        def warning(self, *a): pass

    (tmp_path / "run" / "house" / "s01" / "photos").mkdir(parents=True)
    got = house.make_drawings(Cfg, tmp_path / "run", "s01", plan, Log())
    assert rounds[1] == [("scene", "a cleaner scene"), ("pano", "a cleaner strip")]  # only the rejected ones, from the rewritten briefs
    assert asked == [(house.REVIEW_PROMPT, 3), (house.PICK_PROMPT, 4)]  # Claude saw every drawing, then both versions of each redraw
    assert got["thing"].name == "thing-r1.png" and got["scene"].name == "scene-r2.png" and got["pano"].name == "pano-r1.png"
    house.make_drawings(Cfg, tmp_path / "run", "s01", plan, Log())
    assert len(asked) == 2  # the review and the pick are cached by the drawings' files


def test_mixed_mode_claude_draws_icons_maps_panorama_and_annotated_pieces_qwen_paints_pictures():
    plan, _, duration = full_plan()
    plan = house.normalise(plan, duration)
    plan["art"].append({"id": "obj", "kind": "square", "description": "an object"})
    assert house.qwen_ids(plan, "mixed") == {"obj"}  # "scene" is wide but annotated: Claude draws it
    for sc in plan["scenes"]:
        if sc["device"] == "annotate":
            sc["art"] = "obj"
    assert house.qwen_ids(plan, "mixed") == {"scene"}
    assert house.qwen_ids(plan, "claude") == set() and "pano" in house.qwen_ids(plan, "qwen-drawing")
    assert "you draw the icons, maps and the panorama yourself" in house.MIXED_NOTE


def test_drawing_prompts_ask_for_intact_smooth_shapes():
    plan, _, _ = full_plan()
    brief = {"view": "side view", "picture": "Five stacks of coins in a row", "colors": [{"part": "the coins", "color": "muted"}]}
    for style in house.DRAW_STYLES:
        p = house.drawing_prompt({"id": "c", "kind": "square", "description": "coins"}, brief, {**plan["look"], "art_style": style})
        assert house.DRAW_QUALITY in p and "irregular" not in p and "torn" not in p.replace("nothing broken, melted or torn", "")


def test_a_drawing_on_the_wrong_backdrop_is_drawn_again_and_the_cleaner_kept(tmp_path, monkeypatch):
    plan, _, duration = full_plan()
    plan = house.normalise(plan, duration)
    briefs = {k: {"id": k, "view": "", "picture": k, "colors": []} for k in ("thing", "scene", "pano")}
    monkeypatch.setattr(house, "picture_briefs", lambda *a, **k: briefs)
    rounds, checks = [], {}

    def fake_round(cfg, d, look, todo, log):
        rounds.append([(a["id"], seed) for a, _, seed in todo])
        out = {}
        for a, _, seed in todo:
            f = tmp_path / f"{a['id']}-{seed}.png"
            out[a["id"]] = (f, f)
            # round 1: "scene" came out on a black backdrop; its redraw is clean
            checks[f.name] = {"bad": a["id"] == "scene" and len(rounds) == 1, "backdrop_off": 200 if a["id"] == "scene" and len(rounds) == 1 else 5,
                              "backdrop_plain": 0.2 if a["id"] == "scene" and len(rounds) == 1 else 0.98}  # fmt: skip
        return out

    monkeypatch.setattr(house, "_draw_round", fake_round)
    monkeypatch.setattr(house, "drawing_check", lambda f: checks.get(f.name, {}))

    class Cfg:
        class house:  # noqa: N801
            review_drawings = False

    class Log:
        def info(self, *a): pass
        def warning(self, *a): pass

    (tmp_path / "run" / "house" / "s01" / "photos").mkdir(parents=True)
    got = house.make_drawings(Cfg, tmp_path / "run", "s01", plan, Log())
    assert len(rounds) == 2 and [i for i, _ in rounds[1]] == ["scene"]  # only the bad one, with another seed
    assert got["scene"].name != rounds[0][[i for i, _ in rounds[0]].index("scene")][1] and got["scene"].name.endswith(f"{rounds[1][0][1]}.png")


def test_a_picked_look_is_sent_to_claude_and_kept_exactly(tmp_path, monkeypatch):
    plan, words, duration = full_plan()
    run_dir = tmp_path / "a1b2c3d4e5f"
    (run_dir / "audio").mkdir(parents=True)
    (run_dir / "audio" / "s01.words.json").write_text(json.dumps({"short_id": "s01", "duration_s": duration, "words": words}), encoding="utf-8")
    monkeypatch.setattr(house, "HISTORY", tmp_path / "looks.json")
    calls = []

    def fake_complete(prompt, text, schema, **kw):
        calls.append(text)
        return schema.model_validate(plan)

    monkeypatch.setattr(house.llm, "complete", fake_complete)

    class Cfg:
        class llm:  # noqa: N801
            script_engine = "claude"

    class Log:
        def info(self, *a): pass
        def warning(self, *a): pass

    house.design(Cfg, run_dir, "s01", Log())  # the look is now in the recent history
    picked = {**plan["look"], "name": "Liked Look", "motion": "drift", "transition": "blur", "palette": {**plan["look"]["palette"], "accent": "#AA2200"}}
    got = house.design(Cfg, run_dir, "s01", Log(), look=picked)
    assert "THE OWNER PICKED THIS LOOK (from the short 'Liked Look'" in calls[-1]
    assert got["look"]["name"] == "Liked Look" and got["look"]["motion"] == "drift" and got["look"]["palette"]["accent"] == "#AA2200"
    assert "same art style and motion" not in calls[-1]  # repeating a liked look is not a problem
    (run_dir / house.DESIGN_CHOICE).write_text(json.dumps({"s01": {"look": picked, "hint": "calm"}}), encoding="utf-8")
    assert house.design_choice(run_dir, "s01")["hint"] == "calm" and house.design_choice(run_dir, "s02") == {}


RICH = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">'
        + "".join(f'<circle class="c" cx="{20 + 25 * k}" cy="{30 + 20 * k}" r="12"/>' for k in range(7)) + "</svg>")


def test_drawings_go_one_per_call_all_at_once(tmp_path, monkeypatch):
    import threading
    import time as _t

    from pipeline.schemas.studio import SvgBatch

    plan, words, duration = full_plan()
    run_dir = tmp_path / "a1b2c3d4e5f"
    calls, live, peak = [], [0], [0]
    lock = threading.Lock()

    def fake_complete(prompt, text, schema, **kw):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        _t.sleep(0.2)
        ids = [ln.split('"')[1] for ln in text.splitlines() if ln.startswith("- id ")]
        calls.append(ids)
        with lock:
            live[0] -= 1
        return SvgBatch.model_validate({"assets": [{"id": i, "svg": RICH} for i in ids]})

    monkeypatch.setattr(house.llm, "complete", fake_complete)

    class Cfg:
        class llm:  # noqa: N801
            script_engine = "claude"

    class Log:
        def info(self, *a): pass
        def warning(self, *a): pass

    art = house.draw_art(Cfg, run_dir, "s01", plan, Log())
    assert set(art) == {a["id"] for a in plan["art"]}
    assert all(len(c) == 1 for c in calls) and len(calls) == len(plan["art"])
    assert peak[0] == min(6, len(plan["art"]))  # all at once (up to 6)


def test_full_screen_format_is_asked_for_and_its_frame_enforced(tmp_path, monkeypatch):
    plan, words, duration = full_plan()
    run_dir = tmp_path / "a1b2c3d4e5f"
    (run_dir / "audio").mkdir(parents=True)
    (run_dir / "audio" / "s01.words.json").write_text(json.dumps({"short_id": "s01", "duration_s": duration, "words": words}), encoding="utf-8")
    monkeypatch.setattr(house, "HISTORY", tmp_path / "looks.json")
    calls = []

    def fake_complete(prompt, text, schema, **kw):
        calls.append(text)
        return schema.model_validate(plan)

    monkeypatch.setattr(house.llm, "complete", fake_complete)

    class Cfg:
        class llm:  # noqa: N801
            script_engine = "claude"

    class Log:
        def info(self, *a): pass
        def warning(self, *a): pass

    got = house.design(Cfg, run_dir, "s01", Log(), fmt="fullscreen")
    assert "FORMAT: FULL-SCREEN PICTURES" in calls[0]
    lk = got["look"]
    assert lk["format"] == "fullscreen" and lk["background"] == "plain" and lk["cards"] == "none" and lk["caption_position"] == "low"
    assert lk["picture_style"] and lk["chrome"] in ("none", "progress")
    assert house.structure_problems(got, [{"name": "x", "devices": [s["device"] for s in got["scenes"]]}]) == []


def test_photo_scene_fills_the_screen_and_moves(tmp_path):
    plan, words, duration = full_plan()
    sc = next(s for s in plan["scenes"] if s["device"] == "photo")
    kinds = {a["id"]: a["kind"] for a in plan["art"]}
    pic = tmp_path / "tallpic.png"
    pic.write_bytes(b"x")
    html = house._scene_html(sc, "s9", plan["look"], ART, kinds, words, False, photos={"tallpic": "assets/pics/tallpic.png"},
                             dims={"tallpic": (928, 1664, False)})  # fmt: skip
    assert 'class="fsbox"' in html and 'class="fsimg"' in html and "assets/pics/tallpic.png" in html
    assert "THE DESK AT" in html and '<span class="fsk">DAWN</span>' in html and "#s9-im" in html and "y:-40" in html  # focus top


def test_tall_prompt_paints_a_whole_scene_in_the_short_colours():
    class Cfg:
        class studio:  # noqa: N801
            lightning, lightning_guardrails = False, ""

    look = {**LOOK, "picture_style": "painted"}
    p = house.tall_prompt(Cfg, {"id": "t", "kind": "tall", "description": "a quiet desk at dawn by a window"}, look)
    assert "complete vertical scene" in p and "desk at dawn" in p and look["palette"]["bg"].upper() in p and "No text" in p
    assert house.PHOTO_SIZE["tall"] == (928, 1664)


def test_full_screen_pictures_never_use_a_clipping_transition():
    plan, words, duration = full_plan()
    sc = next(s for s in plan["scenes"] if s["device"] == "photo")
    kinds = {a["id"]: a["kind"] for a in plan["art"]}
    look = {**plan["look"], "format": "fullscreen", "transition": "wipe"}
    html = house._scene_html(sc, "s9", look, ART, kinds, words, False, photos={"tallpic": "p.png"}, dims={"tallpic": (928, 1664, False)})
    assert "tl.fromTo('#s9-st',{opacity:0,x:260}" in html and "tl.fromTo('#s9-st',{clipPath" not in html  # slid in, not wiped


def test_square_and_landscape_frames_fit_the_916_layout(tmp_path):
    """OWNER 2026-12-23: "download the videos in different aspect ratios": 1:1 and 16:9 built like 4:5."""
    plan, words, duration = full_plan()
    plan["art"] = [a for a in plan["art"] if a["kind"] != "panorama"]
    plan = house.normalise(plan, duration)
    plan["look"]["background"] = "shapes"
    audio = tmp_path / "mix.wav"
    audio.write_bytes(b"RIFF0000WAVE")
    run_dir = tmp_path / "run"
    for fr, (w, h) in {"1x1": (1080, 1080), "16x9": (1920, 1080)}.items():
        tok = house._FRAME.set(fr)
        try:
            proj = house.build_project(run_dir, "s01", plan, ART, words, audio, duration)
            assert house.frame_w() == w and house.frame_h() == h
        finally:
            house._FRAME.reset(tok)
        assert proj.name == f"project_{fr}"
        idx = (proj / "index.html").read_text(encoding="utf-8")
        assert f'data-width="{w}" data-height="{h}"' in idx and "data-resolution" not in idx and 'data-height="1920"' not in idx
        pos = house.structure(plan["look"])["caption_position"]
        k, fx, fy = house.fit_box(pos, fr)
        g, f = house.GEOMETRY[pos], house.FIT[fr][pos]
        assert abs(fx * 2 + 1080 * k - w) < 0.01 and abs(g["top"] * k + fy - f["top"]) < 0.01
        assert f"scale({k:.4f})" in idx and f"top: {f['cap']}px" in idx
        assert ("left: 310px !important" in idx) == (fr == "16x9")  # 16:9 captions stay a readable line
        scene = (proj / "compositions" / "s01.html").read_text(encoding="utf-8")
        assert '<div class="fit"><div class="cam"' in scene and f'data-width="{w}" data-height="{h}"' in scene
        for f2 in house.FIT[fr].values():  # every content box and caption line sits inside the frame
            assert 0 < f2["top"] and f2["top"] + f2["height"] <= h and 60 < f2["cap"] < h - 40 and f2["who"] < h - 40
    assert house.frame_w() == 1080 and house.frame_h() == 1920  # the default frame is untouched


def test_headlines_break_in_natural_places():
    """OWNER 2026-12-23 ("the text are not alligned"): a number or a short word never ends a line, the last line is
    never one lonely word when a balanced break exists, an end card keeps its own lines whole, and a hyphenated word
    never breaks at its hyphen."""
    from pipeline.house import _units, accent_html, fit_lines, wrap

    assert _units("4 steps 1 scorecard".split()) == ["4 steps", "1 scorecard"]
    assert _units("Every spike, a reason".split())[-1] == "a reason"
    lines = wrap("Two tools Four steps Every spike, a reason".split(), 20)
    assert all(not ln.split()[-1].isdigit() for ln in lines)
    assert wrap("one two three four five six".split(), 30) == ["one two three four five six"]
    assert len(wrap("alpha beta gamma delta epsilon".split(), 22)[-1]) > 6  # balanced, not "... / epsilon"
    size, got = fit_lines(["Nothing goes live", "AI does the writing", "You keep final click"], "x", 940, 190, 70, 5)
    assert got == ["Nothing goes live", "AI does the writing", "You keep final click"]
    assert '<span class="nb">Add-on</span>' in accent_html("Add-on", None)
