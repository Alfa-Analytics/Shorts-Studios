"""Collage style: scene lint, theme handling in stage 05, and the compositor (no Claude, no GPU)."""

import json
import re

import pytest

from pipeline import collage, llm
from pipeline.config import Config
from pipeline.runner import run_stages, write_json
from pipeline.schemas import Moment, Script, Scripts, SelectedShort, Selection, SourceInfo, TimedSentence, TimedWord, WordTimings
from pipeline.scriptlint import lint_scenes, lint_script
from pipeline.stages import BY_ID
from pipeline.theme import load_presets

VID = "a1mI-ozLyYM"
TEXT = ("Three days. That was the promise, and it lasted forty-three. In 1991 America planned a short air war against Iraq. "
        "It didn't stay short at all. It ran for 43 days. Iraq's army still wasn't broken by the end. "
        "Now a new three-day plan for Iran sits on the desk. Pape argues the name is new but the pitch is old. "
        "Quick, clean, contained. Last time, that pitch cost six extra weeks of bombing. "
        "Someone sells you a three-day war? Check how the last one went.")  # fmt: skip


def scenes(theme_transitions=("focus", "brush")):
    starts = ["Three days.", "That was the promise", "In 1991 America planned", "It didn't stay short", "It ran for 43",
              "Iraq's army still wasn't", "Now a new three-day", "Pape argues the name", "Quick, clean, contained.",
              "Last time, that pitch", "Someone sells you a", "Check how the last"]  # fmt: skip
    tmpl = ["hero", "hand", "compare", "hero", "number", "diagram", "hero", "grid", "multiply", "hero", "compare", "hero"]
    out = []
    for i, (s, t) in enumerate(zip(starts, tmpl)):
        subj = {"hero": 1, "hand": 1, "compare": 2, "number": 0, "diagram": 0, "grid": 3, "multiply": 1}[t]
        sc = {"starts_at": s, "template": t, "label": "LABEL", "transition": theme_transitions[i % len(theme_transitions)],
              "subjects": [{"key": f"paper-object-{j}", "prompt": "a folded paper calendar page, studio photo", "label": "x"} for j in range(subj)]}
        if t == "number":
            sc["number"] = "43 days"
        if t == "diagram":
            sc["nodes"] = ["plan", "strike", "stall"]
        out.append(sc)
    return out


def body():
    sents = re.split(r"(?<=[.?!]) ", TEXT)
    return sents[2:4], sents[4:6], sents[6:8], sents[8:10]


def script(sid="s01", theme=None, **kw):
    s = re.split(r"(?<=[.?!]) ", TEXT)
    data = dict(short_id=sid, title="Three Days", hook=" ".join(s[0:2]), body=[" ".join(s[2:4]), " ".join(s[4:6]), " ".join(s[6:8]), " ".join(s[8:10])],
                payoff=" ".join(s[10:]), caption="c", hashtags=["#a"], metaphor={"name": "a planning table", "mapping": "plan = a calendar"},
                scenes=scenes(), theme=theme)  # fmt: skip
    return data | kw


@pytest.fixture
def ccfg(cfg):
    cfg.video.template = "collage"
    return cfg


# ---------------------------------------------------------------- lint


def test_good_v2_script_passes_scene_lint():
    assert lint_scenes(Script(**script())) == []
    assert lint_script(Script(**script()), Config(), "unrelated source").errors == []


def test_scene_rules():
    sc = scenes()
    sc[1]["template"] = sc[2]["template"] = "hero"
    sc[1]["subjects"] = sc[2]["subjects"] = [sc[0]["subjects"][0]]
    errs = " | ".join(lint_scenes(Script(**script(scenes=sc))))
    assert "three times in a row" in errs
    sc = scenes()
    sc[0]["subjects"][0]["prompt"] = "a smiling man's face, portrait"
    assert "no faces" in " | ".join(lint_scenes(Script(**script(scenes=sc))))
    sc[0]["subjects"][0]["prompt"] = "a person seen from behind, faceless silhouette"
    assert "no faces" not in " | ".join(lint_scenes(Script(**script(scenes=sc))))
    sc = scenes()
    sc[3]["starts_at"] = "words that are never spoken"
    assert "not the start of a later sentence" in " | ".join(lint_scenes(Script(**script(scenes=sc))))
    sc = scenes()
    sc[4]["number"] = "99 years"
    assert "not spoken" in " | ".join(lint_scenes(Script(**script(scenes=sc))))
    assert "no metaphor" in " | ".join(lint_scenes(Script(**script(metaphor=None))))


def test_transition_must_come_from_theme():
    t = load_presets()["newsprint-signal"]  # crack, torn
    errs = " | ".join(lint_scenes(Script(**script(theme=t.model_dump()))))
    assert "not one of the theme's" in errs


# ---------------------------------------------------------------- stage 05 themes


class FakeClaude:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    def raw(self, system_prompt, user_input):
        self.calls.append((system_prompt, user_input))
        return llm.RawReply(text=json.dumps(self.replies.pop(0)), cost_usd=0.3)


def selection(*ids):
    m = Moment(id="m01", start=10, end=60, speaker="GUEST", topic="Iran strike plan", claim="A three day plan became 43 days", why_it_matters="w",
               quote_verbatim="x", hook_potential=9, emotional_intensity=7, standalone=True, angle="history")  # fmt: skip
    return Selection(source=SourceInfo(video_id=VID, url="u", title="Ep", channel="Chan", duration_s=600),
                     shorts=[SelectedShort(short_id=i, moment=m, angle="a", reason="r", context_text="unrelated source text") for i in ids])  # fmt: skip


def themed(preset, motif, accent=None, transitions=("focus", "brush")):
    t = load_presets()[preset].model_dump()
    t["motif"], t["transitions"] = motif, list(transitions)
    if accent:
        t["palette"]["accent"] = accent
    return t


def test_auto_themes_are_validated_repaired_and_written(ccfg, monkeypatch):
    good1 = themed("slate-and-ember", "circle")
    bad2 = themed("slate-and-ember", "arch", accent="#e8c9b8")  # accent fails contrast
    fixed2 = themed("slate-and-ember", "arch", accent="#2f5d8a")
    be = FakeClaude([{"scripts": [script("s01", good1), script("s02", bad2)]}, {"scripts": [script("s02", fixed2)]}])
    monkeypatch.setitem(llm.BACKENDS, "claude", lambda cfg: be)
    d = ccfg.runs_path / VID
    write_json(d / "selection.json", selection("s01", "s02"))
    res = run_stages(VID, ccfg, [BY_ID["05"]])
    assert res.status == "done", res.error_message
    assert len(be.calls) == 2 and "theme: contrast accent" in be.calls[1][1]
    assert "design this short's look" in be.calls[0][0] and "Fraunces, EB Garamond" in be.calls[0][0]
    out = Scripts.model_validate_json((d / "scripts.json").read_text())
    assert out.theme_source == {"s01": "generated", "s02": "generated"}
    assert out.themes["s02"].palette.accent == "#2f5d8a"
    assert json.loads((d / "themes" / "s02.json").read_text())["motif"] == "arch"


def test_still_invalid_theme_falls_back_to_preset_and_family_is_enforced(ccfg, monkeypatch):
    bad = themed("slate-and-ember", "circle", accent="#eeeeee")
    other = themed("kraft-terracotta", "circle")  # different texture/fonts and same motif: family fixes
    be = FakeClaude([{"scripts": [script("s01", bad), script("s02", other)]}, {"scripts": [script("s01", bad), script("s02", other)]}])
    monkeypatch.setitem(llm.BACKENDS, "claude", lambda cfg: be)
    d = ccfg.runs_path / VID
    write_json(d / "selection.json", selection("s01", "s02"))
    assert run_stages(VID, ccfg, [BY_ID["05"]]).status == "done"
    out = Scripts.model_validate_json((d / "scripts.json").read_text())
    assert out.theme_source["s01"].startswith("fallback:")
    t1, t2 = out.themes["s01"], out.themes["s02"]
    assert t1.texture.kind == t2.texture.kind and (t1.typography.display, t1.typography.body) == (t2.typography.display, t2.typography.body)
    assert t1.motif != t2.motif


def test_preset_mode_uses_the_preset(ccfg, monkeypatch):
    ccfg.theme.mode = "midnight-amber"
    be = FakeClaude([{"scripts": [script("s01", None, scenes=scenes(("ink", "focus")))]}])
    monkeypatch.setitem(llm.BACKENDS, "claude", lambda cfg: be)
    d = ccfg.runs_path / VID
    write_json(d / "selection.json", selection("s01"))
    assert run_stages(VID, ccfg, [BY_ID["05"]]).status == "done"
    out = Scripts.model_validate_json((d / "scripts.json").read_text())
    assert out.theme_source == {"s01": "preset:midnight-amber"}
    assert "design this short's look" not in be.calls[0][0]


# ---------------------------------------------------------------- compositor


def timings():
    words, t, sent = [], 0.15, 0
    for w in TEXT.split():
        words.append(TimedWord(word=w, start=round(t, 3), end=round(t + 0.28, 3), sentence=sent, matched=True))
        t += 0.32 if not w.endswith((".", "?")) else 0.7
        sent += w.endswith((".", "?"))
    return WordTimings(short_id="s01", duration_s=round(t + 0.5, 2), match_ratio=1, words=words,
                       sentences=[TimedSentence(text="x", part="body", beat=0, start=0, end=1)])  # fmt: skip


def test_build_writes_a_complete_project(tmp_path):
    wt = timings()
    audio = tmp_path / "v.wav"
    audio.write_bytes(b"RIFF")
    s = Script(**script())
    theme = load_presets()["slate-and-ember"]
    info = collage.build(tmp_path / "proj", s, theme, wt, audio, wt.duration_s, 30)
    proj = tmp_path / "proj"
    assert len(info["scenes"]) == len(s.scenes) and info["caption_groups"] > 3
    starts = [x["start"] for x in info["scenes"]]
    assert starts == sorted(starts) and starts[0] == 0
    html_all = "".join(f.read_text(encoding="utf-8") for f in [proj / "index.html", *(proj / "compositions").glob("*.html")])
    assert "{{" not in html_all and "--accent: #c4501f" in html_all
    assert (proj / "assets" / "fonts" / "fraunces").is_dir() and (proj / "theme.json").exists()
    assert {x["transition"] for x in info["scenes"]} <= set(theme.transitions)


def test_templates_never_hard_code_colours_or_fonts():
    from pipeline.fonts import FONTS

    for f in (collage.TEMPLATES).glob("*.html"):
        css_js = f.read_text(encoding="utf-8")
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b(?![\w-])(?=[;\s\"'),])", re.sub(r"#\{\{SID\}\}[\w-]*|#root|#\w+-\w+", "", css_js)), f.name
        assert not re.search(r"\brgba?\(|\bhsla?\(", css_js), f.name
        for fam in FONTS:
            assert fam not in css_js, (f.name, fam)
        assert "url(" not in css_js.replace("url(#", ""), f.name  # no texture or image files


def test_scene_times_follow_the_voice():
    wt = timings()
    s = Script(**script())
    times = collage.scene_times(s, wt.words, wt.duration_s)
    assert times[0][0] == 0.0
    assert times[4][2] is not None and wt.words[times[4][2]].word == "It"
