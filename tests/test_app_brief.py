"""The app's two-step make: analyse (01-04) -> the owner reads the brief -> make the short (05-09)."""

from __future__ import annotations

import json

import pytest

from pipeline import app

VID = "a1mI-ozLyYM"


def moment(mid, start, topic, hook, emo=5):
    return {"id": mid, "start": start, "end": start + 60, "speaker": "GUEST", "topic": topic, "claim": f"{topic} claim", "why_it_matters": "why",
            "quote_verbatim": "a quote", "hook_potential": hook, "emotional_intensity": emo, "standalone": True, "angle": "story", "connects_to": []}  # fmt: skip


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "ROOT", tmp_path)
    monkeypatch.setattr(app, "SHORTS_DIR", tmp_path / "Shorts")
    d = tmp_path / app.APP_RUNS / VID
    d.mkdir(parents=True)
    (tmp_path / "config.yaml").write_text("video:\n  template: studio\n", encoding="utf-8")
    ms = [moment("m01", 130, "Three days", 9), moment("m02", 3700, "Cash at home", 6), moment("m03", 900, "Power cuts", 4)]
    files = {
        "meta.json": {"title": "An episode", "channel": "A channel", "duration_s": 5400},
        "request.json": {"url": f"https://www.youtube.com/watch?v={VID}"},
        "transcript.json": {"engine": "whisperx", "language": "en", "segments": [{"speaker": "HOST", "text": "hello there"}, {"speaker": "GUEST", "text": "three words here"}]},
        "analysis.json": {"moments": ms, "selection": [{"moment_id": "m02", "angle": "how-to", "reason": "clearest"}],
                          "summary": {"about": "About cash.", "people": ["Host: interviewer"], "main_points": ["One."], "tone": "calm", "caution": None}},
        "selection.json": {"shorts": [{"short_id": "s01", "moment": ms[1], "angle": "how-to", "reason": "clearest", "context_text": ""}]},
    }  # fmt: skip
    for n, v in files.items():
        (d / n).write_text(json.dumps(v), encoding="utf-8")
    return d


def test_a_finished_short_goes_to_downloads_and_the_approved_desktop_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "SHORTS_DIR", tmp_path / "Shorts")
    mp4 = tmp_path / "s01.mp4"
    mp4.write_bytes(b"video")
    dest = app.deliver(mp4, "A short - s01 (vid).mp4")
    assert dest == tmp_path / "Shorts" / "A short - s01 (vid).mp4" and dest.read_bytes() == b"video"
    assert (app.APPROVED_DIR / "A short - s01 (vid).mp4").read_bytes() == b"video"
    monkeypatch.setattr(app, "APPROVED_DIR", tmp_path / "file.txt" / "Approved")  # Desktop copy fails: the job still finishes
    (tmp_path / "file.txt").write_text("x")
    assert app.deliver(mp4, "B.mp4").exists()


def test_brief_tells_the_owner_what_the_short_will_be_built_on(run):
    b = app.brief(VID)
    assert b["summary"]["about"] == "About cash." and b["duration"] == "1:30:00"
    assert b["transcript"] == {"engine": "Whisper large-v3 with speakers", "words": 5, "speakers": 2, "language": "en"}
    assert b["short"]["topic"] == "Cash at home" and b["short"]["at"] == "1:01:40-1:02:40" and b["short"]["reason"] == "clearest"
    # no topics yet: every moment in one ungrouped list, in time order, none hidden
    assert not b["grouped"] and [m["topic"] for m in b["topics"][0]["moments"]] == ["Three days", "Power cuts", "Cash at home"]
    assert [m["chosen"] for m in b["topics"][0]["moments"]] == [False, False, True] and b["shorts_made"] == []
    assert b["estimate"]["total_s"] == sum(app.expected()[s] for s in app.MAKE_STAGES) and b["style"].startswith("studio")
    with pytest.raises(ValueError):
        app.brief("../../etc")


def test_make_needs_an_analysis_first(run, monkeypatch):
    studio = app.Studio()
    assert studio.make_short("x" * 11)[0] == 400
    assert studio.make_short("../etc")[0] == 400


def test_eta_uses_edit_timings_only_for_edits():
    full = app.eta_seconds({}, None, 0, stage_ids=app.MAKE_STAGES)
    edit = app.eta_seconds({}, None, 0, stage_ids=app.MAKE_STAGES, edit=True)
    assert full == sum(app.expected()[s] for s in app.MAKE_STAGES) and edit < full


def test_notes_are_saved_shown_and_reach_the_analysis_and_the_script(run, monkeypatch):
    from pipeline.stages import BY_ID, analyze

    started = []

    class P:
        pid, returncode = 1, 0

        def poll(self):
            return 0

    monkeypatch.setattr(app.subprocess, "Popen", lambda cmd, **kw: started.append(cmd) or P())
    monkeypatch.setattr(app, "other_pipeline_running", lambda *a: False)
    monkeypatch.setattr(app, "app_config", lambda: run / "cfg.yaml")
    code, job = app.Studio().reanalyze(VID, "  Make it about the wealth tax.  ")
    assert code == 200 and job["kind"] == "analyze" and [s["id"] for s in job["steps"]] == ["03", "04"]
    assert started[0][started[0].index("--from-stage") + 1] == "03" and started[0][started[0].index("--until") + 1] == "04"
    assert (run / "owner_notes.txt").read_text(encoding="utf-8") == "Make it about the wealth tax."
    assert analyze.owner_notes(run) == "Make it about the wealth tax."
    assert app.brief(VID)["notes"] == "Make it about the wealth tax."
    assert "owner_notes.txt" in BY_ID["03"].extra_inputs and "owner_notes.txt" in BY_ID["05"].extra_inputs  # a new note re-runs them
    assert app.Studio().reanalyze("../../etc", "x")[0] == 400


def test_prompts_carry_the_owner_notes():
    from pipeline import PROMPTS_DIR

    assert "{{owner_notes}}" in (PROMPTS_DIR / "analyze.md").read_text(encoding="utf-8")
    assert "{{owner_notes}}" in (PROMPTS_DIR / "script.md").read_text(encoding="utf-8")


def test_the_estimate_follows_the_template(run):
    assert app.template() == "studio"
    studio_total = app.brief(VID)["estimate"]["total_s"]
    (run.parents[1] / "config.yaml").write_text("video:\n  template: house\n", encoding="utf-8")
    b = app.brief(VID)
    assert app.template() == "house" and b["style"].startswith("motion explainer") and b["estimate"]["total_s"] < studio_total


def test_stage_07_builds_the_motion_explainer_for_stage_08(tmp_path, monkeypatch):
    """video.template house: stage 07 runs house.make (no render, no double check); stage 08 renders its project."""
    from types import SimpleNamespace

    from pipeline import house
    from pipeline.stages import compose

    hd = tmp_path / "house" / "s01"
    (hd / "project").mkdir(parents=True)
    (hd / "plan.json").write_text(json.dumps({"look": {"name": "Plain Paper", "transition": "pop"},
                                              "scenes": [{"scene": 1, "device": "headline", "start": 0, "end": 2.5}]}), encoding="utf-8")  # fmt: skip
    seen = {}

    def fake_make(cfg, run_dir, sid, log, **kw):
        seen.update(kw)
        return {"project": str(hd / "project"), "duration": 2.5, "look": "Plain Paper", "pictures": "2 Qwen pictures", "timing": "x"}

    monkeypatch.setattr(house, "make", fake_make)
    monkeypatch.setattr(compose, "check_project", lambda proj, ctx: (True, [], []))

    class Log:
        def log(self, *a): pass

    ctx = SimpleNamespace(config=SimpleNamespace(house=SimpleNamespace(pictures="mixed")), run_dir=tmp_path, log=Log(),
                          stage=SimpleNamespace(label="[stage 07]"))  # fmt: skip
    c = compose.build_house(ctx, SimpleNamespace(short_id="s01"))
    assert seen == {"render": False, "pictures": "mixed", "check": False}
    assert c.path == "house/s01/project" and c.templates == ["house", "headline"] and c.theme == "Plain Paper" and c.lint_ok


def test_brief_groups_every_moment_under_its_topic_and_lists_the_shorts_made(run, tmp_path):
    a = json.loads((run / "analysis.json").read_text())
    a["summary"]["topics"] = [{"name": "The blackout", "about": "Days without power.", "start": 0, "end": 1000},
                              {"name": "Money at home", "about": "Keeping cash.", "start": 1000, "end": 5400}]  # fmt: skip
    (run / "analysis.json").write_text(json.dumps(a))
    (run / "out").mkdir()
    (run / "out" / "s01.mp4").write_bytes(b"x")
    (tmp_path / "Shorts").mkdir()
    (tmp_path / "Shorts" / f"An episode ({VID}).mp4").write_bytes(b"x")
    b = app.brief(VID)
    assert b["grouped"] and [t["name"] for t in b["topics"]] == ["The blackout", "Money at home"]
    assert [[m["topic"] for m in t["moments"]] for t in b["topics"]] == [["Three days", "Power cuts"], ["Cash at home"]]
    made = b["shorts_made"]
    assert len(made) == 1 and made[0]["moment"] == "m02" and made[0]["files"] == [f"An episode ({VID}).mp4"]
    assert b["topics"][1]["moments"][0]["made"] == ["s01"]
    assert [v["video_id"] for v in app.analysed_videos()] == [VID]


def test_topics_group_puts_strays_in_the_nearest_topic():
    from pipeline import topics

    ts = [{"name": "A", "about": "", "start": 100, "end": 200}, {"name": "B", "about": "", "start": 200, "end": 300}]
    g = topics.group(ts, [{"id": "m1", "start": 50}, {"id": "m2", "start": 250}, {"id": "m3", "start": 900}])
    assert [[m["id"] for m in x["moments"]] for x in g] == [["m1"], ["m2", "m3"]]


def test_brief_lists_the_shorts_it_will_make_with_their_topic(run):
    sel = json.loads((run / "selection.json").read_text())
    ms = json.loads((run / "analysis.json").read_text())["moments"]
    sel["shorts"].append({"short_id": "s02", "moment": ms[0], "angle": "story", "reason": "r", "context_text": ""})
    (run / "selection.json").write_text(json.dumps(sel))
    b = app.brief(VID)
    assert [(p["short_id"], p["idea"], p["made"]) for p in b["plan"]] == [("s01", "Cash at home", None), ("s02", "Three days", None)]
    one = app.expected()
    assert b["estimate"]["total_s"] == one["05"] + one["09"] + 2 * (one["06"] + one["07"] + one["08"])


def test_app_lets_claude_decide_how_many_shorts(run):
    from pipeline.config import load_config

    cfg = load_config(app.app_config())
    assert cfg.select.auto_count and cfg.select.shorts_per_video == app.APP_MAX_SHORTS


def test_short_file_names_carry_the_short_id(run):
    (run / "scripts.json").write_text(json.dumps({"scripts": [{"short_id": "s02", "title": "Jobs: signal / noise!"}]}))
    assert app.short_file_name(app.APP_RUNS, VID, "s02") == f"Jobs signal noise - s02 ({VID}).mp4"
    assert app.short_file_name("runs", VID, "s02") == "s02.mp4"


def test_make_runs_only_the_ticked_shorts(run, monkeypatch):
    sel = json.loads((run / "selection.json").read_text())
    ms = json.loads((run / "analysis.json").read_text())["moments"]
    sel["shorts"] += [{"short_id": "s02", "moment": ms[0], "angle": "story", "reason": "r", "context_text": ""},
                      {"short_id": "s03", "moment": ms[2], "angle": "story", "reason": "r", "context_text": ""}]  # fmt: skip
    (run / "selection.json").write_text(json.dumps(sel))
    started = []

    class P:
        pid, returncode = 1, None

        def poll(self):
            return None

    monkeypatch.setattr(app.subprocess, "Popen", lambda cmd, **kw: started.append(cmd) or P())
    monkeypatch.setattr(app, "other_pipeline_running", lambda *a: False)
    monkeypatch.setattr(app, "app_config", lambda: run / "cfg.yaml")
    monkeypatch.setattr(app.threading, "Thread", lambda **kw: type("T", (), {"start": lambda self: None})())
    assert app.Studio().make_short(VID, [])[0] == 400  # nothing ticked
    code, _ = app.Studio().make_short(VID, ["s03", "s01", "zz"])
    assert code == 200 and started[-1][started[-1].index("--only") + 1] == "s01,s03"  # selection order, unknown ids ignored
    app.Studio().make_short(VID)
    assert started[-1][started[-1].index("--only") + 1] == "s01,s02,s03"
    b = app.brief(VID)["estimate"]
    assert b["fixed_s"] + 3 * b["per_short_s"] == b["total_s"]


def test_stage_context_wants_a_list_of_shorts():
    from pipeline.runner import StageContext

    c = StageContext(stage=None, run_dir=None, config=None, log=None, only="s01, s03")
    assert c.wants("s01") and c.wants("s03") and not c.wants("s02")
    assert StageContext(stage=None, run_dir=None, config=None, log=None).wants("s09")


def test_the_design_pick_is_saved_for_the_shorts_being_made(run, monkeypatch):
    look = {"name": "Liked Look", "palette": {"bg": "#000000", "accent": "#FF0000"}}
    monkeypatch.setattr(app, "look_of", lambda k: look if k == "runs/v/s01" else None)
    app.write_design_choice(VID, ["s01", "s02"], {"look": "runs/v/s01", "hint": " warm "})
    d = json.loads((run / "design_choice.json").read_text())
    assert d["s01"] == {"look": look, "look_from": "runs/v/s01", "hint": "warm"} and d["s02"]["look_from"] == "runs/v/s01"
    assert app.brief(VID)["plan"][0]["look"] == "runs/v/s01"
    app.write_design_choice(VID, ["s02"], {"look": "", "hint": ""})  # back to a new design for s02 only
    assert set(json.loads((run / "design_choice.json").read_text())) == {"s01"}
    app.write_design_choice(VID, ["s01"], None)
    assert not (run / "design_choice.json").exists()


def test_planned_shorts_carry_a_short_pitch(run, monkeypatch):
    from pipeline import topics

    assert app.brief(VID)["plan"][0]["pitch"] == ""  # an older analysis: none yet

    class Out:
        pitches = [topics.PitchItem(moment_id="m02", pitch="Explains keeping cash at home and ends with one rule.")]

    monkeypatch.setattr(topics.llm, "complete", lambda *a, **k: Out)

    class Log:
        def info(self, *a): pass

    class Cfg:
        class llm:  # noqa: N801
            analyze_engine = "claude"

    topics.backfill_pitches(Cfg, run, Log())
    assert app.brief(VID)["plan"][0]["pitch"].startswith("Explains keeping cash")
    a = json.loads((run / "analysis.json").read_text())
    a["selection"][0]["pitch"] = "From stage 03."
    (run / "analysis.json").write_text(json.dumps(a))
    assert app.brief(VID)["plan"][0]["pitch"] == "From stage 03."


def _script(sid="s01", hook="Cash at home beats the bank."):
    return {"short_id": sid, "title": "Cash at home", "hook": hook, "hook_options": ["Your bank can close.", "One drawer, three months."],
            "body": ["Part one here.", "Part two here.", "Part three here."], "payoff": "Keep some cash.", "cta": None,
            "caption": "c", "hashtags": ["#a"]}  # fmt: skip


def test_script_check_write_edit_undo_then_make_from_the_voice(run, monkeypatch):
    started = []

    class P:
        pid, returncode = 1, None

        def poll(self):
            return None

    monkeypatch.setattr(app.subprocess, "Popen", lambda cmd, **kw: started.append(cmd) or P())
    monkeypatch.setattr(app, "other_pipeline_running", lambda *a: False)
    monkeypatch.setattr(app, "app_config", lambda: run / "cfg.yaml")
    monkeypatch.setattr(app.threading, "Thread", lambda **kw: type("T", (), {"start": lambda self: None})())
    monkeypatch.setattr(app, "_lint", lambda vid, s: {"words": len(" ".join([s["hook"], *s["body"], s["payoff"]]).split()), "seconds": 9.0, "errors": [], "warnings": []})
    # the video step needs checked scripts first
    assert app.Studio().make_short(VID, ["s01"], step="video")[0] == 400
    code, job = app.Studio().make_short(VID, ["s01"], step="script")
    assert code == 200 and job["kind"] == "script" and [s["id"] for s in job["steps"]] == ["05"]
    assert started[-1][started[-1].index("--stage") + 1] == "05" and started[-1][started[-1].index("--only") + 1] == "s01"
    # stage 05 wrote the script -> recorded for the check
    (run / "scripts.json").write_text(json.dumps({"source": {}, "scripts": [_script()], "backend": "claude"}))
    assert app.record_scripts(VID, ["s01"])
    v = app.script_view(VID)["scripts"][0]
    assert v["hook_options"] == ["Your bank can close.", "One drawer, three months."] and not v["edited"]
    # the owner swaps the opening and edits a part
    app.save_script(VID, "s01", {**_script(hook="Your bank can close."), "body": ["New part one.", "Part two here.", "Part three here.", "  "]})
    v = app.script_view(VID)["scripts"][0]
    assert v["edited"] and v["hook"] == "Your bank can close." and v["body"][0] == "New part one." and len(v["body"]) == 3
    assert "Cash at home beats the bank." in v["hook_options"]  # Claude's own opening is offered back
    with pytest.raises(ValueError):
        app.save_script(VID, "s01", {**_script(), "body": ["only one"]})
    app.revert_script(VID, "s01")
    assert not app.script_view(VID)["scripts"][0]["edited"]
    # then the video starts at the voice, never re-running the script stage
    code, job = app.Studio().make_short(VID, ["s01"], step="video")
    assert code == 200 and started[-1][started[-1].index("--from-stage") + 1] == "06" and [s["id"] for s in job["steps"]] == ["06", "07", "08", "09"]
    # a new analysis that moves s01 to another moment makes its script stale
    sel = json.loads((run / "selection.json").read_text())
    sel["shorts"][0]["moment"] = json.loads((run / "analysis.json").read_text())["moments"][0]
    (run / "selection.json").write_text(json.dumps(sel))
    assert app.fresh_scripts(VID) == {} and app.Studio().make_short(VID, ["s01"], step="video")[0] == 400


def test_library_splits_new_from_previous_grouped_by_podcast(run, tmp_path):
    shorts = tmp_path / "Shorts"
    shorts.mkdir()
    for n in [f"Cash rule - s01 ({VID}).mp4", f"Old cut - s02 ({VID}).mp4", "My test version.mp4"]:
        (shorts / n).write_bytes(b"x")
    assert app.list_videos()["new"] == []
    app.remember_new([f"Cash rule - s01 ({VID}).mp4"])
    v = app.list_videos()
    assert [f["name"] for f in v["new"]] == [f"Cash rule - s01 ({VID}).mp4"]
    assert [(g["title"], [f["name"] for f in g["files"]]) for g in v["groups"]] == [
        ("An episode", [f"Old cut - s02 ({VID}).mp4"]), ("Other versions", ["My test version.mp4"])]


def test_the_format_pick_is_saved_with_the_design(run, monkeypatch):
    monkeypatch.setattr(app, "look_of", lambda k: None)
    app.write_design_choice(VID, ["s01"], {"look": "", "hint": "", "format": "fullscreen"})
    assert json.loads((run / "design_choice.json").read_text())["s01"] == {"format": "fullscreen"}
    assert app.brief(VID)["plan"][0]["format"] == "fullscreen"
    app.write_design_choice(VID, ["s01"], {"format": "bogus"})
    assert not (run / "design_choice.json").exists()


def test_a_made_video_waits_for_keep_or_discard(tmp_path, monkeypatch):
    """OWNER 2026-12-07: "after the video is made it should ask us before saving it as a finalized product": the Desktop
    folder (where review and the calendar pick it up) gets it only after Keep; Discard deletes it."""
    monkeypatch.setattr(app, "SHORTS_DIR", tmp_path / "Shorts")
    monkeypatch.setattr(app, "ROOT", tmp_path)
    mp4 = tmp_path / "s01.mp4"
    mp4.write_bytes(b"video")
    app.deliver(mp4, "Good - s01 (pjabc123456).mp4", app.LESSONS_DIR, ask=True, video="pjabc123456", sids=["s01"])
    app.deliver(mp4, "Bad - s02 (pjabc123456).mp4", app.LESSONS_DIR, ask=True, video="pjabc123456", sids=["s02"])
    app.remember_new(["Good - s01 (pjabc123456).mp4", "Bad - s02 (pjabc123456).mp4"])
    assert not app.LESSONS_DIR.exists()  # nothing in the Desktop folder yet
    lib = app.list_videos()
    assert {f["name"]: f.get("pending") for f in lib["new"]} == {"Good - s01 (pjabc123456).mp4": "Educational", "Bad - s02 (pjabc123456).mp4": "Educational"}
    got = app.keep_video("Good - s01 (pjabc123456).mp4")
    assert (app.LESSONS_DIR / "Good - s01 (pjabc123456).mp4").read_bytes() == b"video" and "Educational" in got["message"]
    with pytest.raises(ValueError, match="not waiting"):
        app.keep_video("Good - s01 (pjabc123456).mp4")  # once only
    app.discard_video("Bad - s02 (pjabc123456).mp4")
    assert not (tmp_path / "Shorts" / "Bad - s02 (pjabc123456).mp4").exists() and not (app.LESSONS_DIR / "Bad - s02 (pjabc123456).mp4").exists()
    assert [f["name"] for f in app.list_videos()["new"]] == ["Good - s01 (pjabc123456).mp4"] and app.pending() == {}
    with pytest.raises(ValueError):
        app.discard_video("Good - s01 (pjabc123456).mp4")  # a kept video is never deleted by Discard
    assert (tmp_path / "Shorts" / "Good - s01 (pjabc123456).mp4").exists()


def test_the_2d_and_3d_looks_are_a_format_with_a_config_of_their_own(run, monkeypatch):
    """OWNER 2026-12-30: "i liked the videos u have to attach them with the shorts studio"."""
    from pipeline.config import load_config
    from pipeline.stage3d import OUTRO_LINE

    started = []

    class P:
        pid, returncode = 1, None

        def poll(self):
            return None

    monkeypatch.setattr(app.subprocess, "Popen", lambda cmd, **kw: started.append(cmd) or P())
    monkeypatch.setattr(app, "other_pipeline_running", lambda *a: False)
    monkeypatch.setattr(app.threading, "Thread", lambda **kw: type("T", (), {"start": lambda self: None})())
    assert [f["id"] for f in app.brief(VID)["formats"]] == ["cutout", "objects3d"]
    (run / "scripts.json").write_text(json.dumps({"source": {}, "scripts": [_script()], "backend": "claude"}))
    app.record_scripts(VID, ["s01"])
    code, job = app.Studio().make_short(VID, ["s01"], {"format": "cutout"}, step="video")
    assert code == 200 and job["eta_s"] == round(sum(app.expected("cutout")[s] for s in ("06", "07", "08", "09")))
    c = load_config(started[-1][started[-1].index("--config") + 1])
    assert (c.video.template, c.studio.motion, c.studio.objects3d, c.studio.review_rounds) == ("studio", "stage3d", "flat", 1)
    assert app.brief(VID)["plan"][0]["format"] == "cutout"
    s = json.loads((run / "scripts.json").read_text())["scripts"][0]  # the follow line is spoken, and is not "your edit"
    assert s["cta"] == OUTRO_LINE and json.loads((run / app.SCRIPT_CHECK).read_text())["s01"]["claude"]["cta"] == OUTRO_LINE
    app.Studio().make_short(VID, ["s01"], {"format": "objects3d"}, step="video")
    assert load_config(started[-1][started[-1].index("--config") + 1]).studio.objects3d == "3d"
    app.Studio().make_short(VID, ["s01"], {"format": "explainer"}, step="video")  # the normal look keeps the normal config
    assert load_config(started[-1][started[-1].index("--config") + 1]).studio.motion != "stage3d"
    # a LinkedIn project is one 4:5 video: not offered, and refused
    (run / "project.json").write_text(json.dumps({"name": "P", "kind": "project"}))
    monkeypatch.setattr("pipeline.project.is_project_dir", lambda d: True)
    monkeypatch.setattr("pipeline.project.is_lesson", lambda d: False)
    assert app.stage_formats(VID) == [] and app.Studio().make_short(VID, ["s01"], {"format": "cutout"}, step="video")[0] == 400


def test_a_short_remade_in_2d_loses_its_old_explainer_design(tmp_path):
    (tmp_path / "house" / "s01" / "project").mkdir(parents=True)
    app.set_old_design_aside(tmp_path, "s01")
    app.set_old_design_aside(tmp_path, "s02")  # none: nothing to do
    assert not (tmp_path / "house" / "s01").exists() and (next((tmp_path / "house_before").iterdir()) / "project").is_dir()
