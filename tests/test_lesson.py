"""Educational doodle lessons (OWNER 2026-12-04, the app's "Explain a topic" tab): a project of kind "lesson" whose
documents Claude writes first (lesson notes), its own brief and script prompts, always doodle art, 9:16 only."""

from __future__ import annotations

import json

from pipeline import house, llm, project, social
from pipeline.config import Config
from pipeline.runner import run_stages
from pipeline.schemas import Analysis, Transcript
from pipeline.stages import BY_ID
from tests.test_house import project_plan
from tests.test_project import fake  # noqa: F401  (the fixture)

NOTES = {"title": "How RAG feeds an AI your documents", "notes": [
    {"heading": "What it is", "text": "RAG stands for retrieval augmented generation. The AI first looks up the right passages, then answers with them."},
    {"heading": "Analogy", "text": "Think of a librarian. The library is your documents and the librarian fetches the right page before answering."},
    {"heading": "How it works", "text": "First the documents are split into small chunks. Then each chunk is stored in a vector database."},
    {"heading": "How it works", "text": "When a question comes in, the closest chunks are found and handed to the model with the question."},
    {"heading": "Example", "text": "For example, say you have 3 documents and ask about the refund policy: only the refund page is passed on."},
]}  # fmt: skip


def lesson_brief(quote: str) -> dict:
    summary = {"about": "RAG explained.", "people": ["Analysts: know why chatbots cite documents"], "main_points": ["It looks things up first."],
               "tone": "friendly beginner explainer", "caution": None, "topics": [{"name": "What it is", "about": "Definition.", "start": 0, "end": 2}]}  # fmt: skip
    m = {"id": "m01", "start": 0, "end": 5, "speaker": "Lesson notes", "topic": "How RAG works", "claim": "RAG looks up before it answers.",
         "why_it_matters": "x", "quote_verbatim": quote, "hook_potential": 8, "emotional_intensity": 6, "standalone": True, "angle": "explainer"}  # fmt: skip
    return {"summary": summary, "moments": [m], "selection": [{"moment_id": "m01", "angle": "explainer", "reason": "the full explainer"}]}


def test_a_lesson_writes_its_notes_then_runs_stages_01_to_04(tmp_path, fake):  # noqa: F811
    cfg = Config(runs_dir=str(tmp_path / "runs"))
    pid = project.create(cfg.runs_path, "What is RAG?", kind="lesson", level="beginner", audience="marketers")
    d = cfg.runs_path / pid
    info = project.load_info(d)
    assert info.kind == "lesson" and info.pictures == "mixed" and info.perspective == "neutral" and project.is_lesson(d)
    (d / "owner_notes.txt").write_text("use a librarian analogy", encoding="utf-8")
    be = fake(NOTES, lesson_brief("The AI first looks up the right passages, then answers with them."))
    res = run_stages(pid, cfg, [BY_ID[i] for i in ("01", "02", "03", "04")])
    assert res.status == "done", res.error_message
    notes_system, notes_user = be.calls[0]
    assert "TEACHING NOTES" in notes_system and "TOPIC: What is RAG?" in notes_user and "librarian analogy" in notes_user
    assert "none: write from your own knowledge" in notes_user
    t = Transcript.model_validate_json((d / "transcript.json").read_text(encoding="utf-8"))
    assert t.engine == "document" and len(t.segments) == 5 and {s.speaker for s in t.segments} == {"Lesson notes"}
    brief_system, brief_user = be.calls[1]
    assert "EDUCATIONAL" in brief_system and "beginners" in brief_system and "marketers" in brief_system and "{{" not in brief_system
    a = Analysis.model_validate_json((d / "analysis.json").read_text(encoding="utf-8"))
    assert [m.id for m in a.moments] == ["m01"]  # the quote is checked against the notes like any document
    # cached: running stage 01 again with the same inputs costs no Claude call
    assert project.lesson_notes(type("C", (), {"run_dir": d, "config": cfg, "log": __import__("logging").getLogger("t")})(), info, []) \
        and len(be.calls) == 2


def test_a_lesson_uses_the_lesson_prompts_and_its_own_steps(tmp_path, monkeypatch):
    from pipeline import app
    from pipeline.stages import analyze

    monkeypatch.setattr(app, "ROOT", tmp_path)
    lesson = app.create_project({"kind": "lesson", "name": "Overfitting explained", "level": "advanced", "notes": "end with when not to use it"})["project"]
    proj = app.create_project({"name": "Lead Scorer"})["project"]
    d = tmp_path / app.APP_RUNS / lesson
    assert project.load_info(d).level == "advanced" and (d / "owner_notes.txt").read_text() == "end with when not to use it"
    assert [p["project"] for p in app.projects_list("lesson")] == [lesson] and [p["project"] for p in app.projects_list()] == [proj]
    assert app.step_names(lesson)["01"] == "Write the lesson notes" and app.step_names(proj)["01"] == "Read your files"
    assert app.final_dir(app.APP_RUNS, lesson) == app.LESSONS_DIR and app.final_dir(app.APP_RUNS, proj) == app.PROJECTS_DIR
    assert app.project_view(d)["kind"] == "lesson"
    v = analyze.project_variables(project.load_info(d), Config())
    assert "practitioners" in v["level"] and "teacher" in v["perspective_rule"]
    for name in ("lesson_notes.md", "lesson_brief.md", "lesson_script.md"):
        assert (llm.PROMPTS_DIR / name).exists() and name in {p for s in BY_ID.values() for p in s.prompts}
    # the Calendar treats it as its own kind, with its own default platforms
    assert social.kind_of(d) == "lesson" and social.kind_of(tmp_path / app.APP_RUNS / proj) == "project"
    assert Config().social.defaults["lesson"] == ["linkedin", "youtube", "x"]  # OWNER 2026-12-04


def test_a_doodle_lesson_teaches_with_drawings_and_no_build_or_photo_devices():
    plan, words, duration = project_plan()
    plan = house.normalise(plan, duration)
    devs = [sc["device"] for sc in plan["scenes"]]
    fatal, _ = house.plan_problems(plan, words, duration, extra_kinds={"shot1": "photo"}, lesson=True)
    assert any("never uses build" in f for f in fatal) and "build" in devs
    assert not [f for f in fatal if "only for LinkedIn" in f and ("stack" in f or "flow" in f)]  # stack and flow are fine in a lesson
    teach = json.loads(json.dumps(plan))
    teach["scenes"] = [sc for sc in teach["scenes"] if sc["device"] != "build"]
    teach["scenes"].append({**teach["scenes"][-1], "scene": 99, "device": "hero", "art": None})
    fatal, soft = house.plan_problems(teach, words, duration, lesson=True)
    assert not [f for f in fatal if "never uses" in f or "only for LinkedIn" in f], fatal
    assert any("a lesson draws everything" in s for s in soft)
    assert "doodle" in house.LESSON_NOTE and "photo" in house.LESSON_BANNED


def test_a_lesson_draws_cleanly_no_empty_boxes_no_redraws_and_clean_qwen_doodles():
    """OWNER 2026-12-04 ("the doodling was not consistent"): a lesson's pictures finish drawing early (outlines, then
    the fills), items pop in whole (no grey placeholder boxes), a picture shown again is not redrawn, the zoom is
    gentle, and Qwen's doodles use the clean lesson style (no hatching, accent on one small part)."""
    from tests.test_house import ART, LOOK, full_plan

    plan, words, _ = full_plan()
    kinds = {a["id"]: a["kind"] for a in plan["art"]}
    by = {sc["device"]: sc for sc in plan["scenes"]}
    lesson = {**LOOK, "art_style": "doodle", "lesson": True}
    hero = house._scene_html(by["hero"], "s1", lesson, ART, kinds, words, False)
    assert '"lesson": true' in hero and "M.lesson" in hero and "reveal('#s1-c .art',0.050,1.3)" in hero
    again = house._scene_html(by["annotate"], "s2", lesson, ART, kinds, words, False, seen={"scene"})
    assert "show('#s2-p .art'" in again and "reveal('#s2-p .art'" not in again  # same picture: shown, not redrawn
    lst = house._scene_html(by["list"], "s3", lesson, ART, kinds, words, False)
    assert "slot('#s3-t" not in lst and "pop('#s3-t0'" in lst  # no empty places waiting
    assert "scale:1.6" in house._scene_html(by["zoom"], "s4", lesson, ART, kinds, words, False)
    # a podcast short keeps its own motion
    pod = house._scene_html(by["list"], "s3", LOOK, ART, kinds, words, False)
    assert '"lesson": false' in pod and "scale:2.3" in house._scene_html(by["zoom"], "s4", LOOK, ART, kinds, words, False)
    assert "reveal('#s2-p .art'" in house._scene_html(by["annotate"], "s2", LOOK, ART, kinds, words, False, seen={"scene"})
    # Qwen: the lesson style, not the hatched doodle
    piece = {"id": "bot", "kind": "icon", "description": "a robot"}
    brief = {"view": "front view", "picture": "a robot", "colors": [{"part": "the visor", "color": "accent"}]}
    p = house.drawing_prompt(piece, brief, lesson)
    assert house.LESSON_DRAW_STYLE in p and "hatching" not in p
    assert "hatching" in house.drawing_prompt(piece, brief, {**lesson, "lesson": False})


def test_lesson_doodles_lose_their_loose_specks():
    """snap.drop_specks runs in the qwen worker's own env (numpy): checked there when it is installed."""
    import subprocess

    import pytest

    from pipeline import ROOT

    py = ROOT / "workers" / "qwen" / ".venv" / "Scripts" / "python.exe"
    if not py.exists():
        pytest.skip("the qwen worker env is not installed")
    code = "; ".join([
        "import sys", "import numpy as np", f"sys.path.insert(0, {str(ROOT / 'workers' / 'qwen')!r})", "from snap import drop_specks",
        "keep = np.zeros((200, 200), bool)", "keep[60:140, 60:140] = True", "keep[10:13, 10:13] = True",
        "keep[20:24, 150:190] = True", "keep[30:190, 0:3] = True", "out = drop_specks(keep, 20)",
        "assert out[100, 100] and out[22, 170] and not out[11, 11] and not out[100, 1]", "print('ok')"])  # fmt: skip
    r = subprocess.run([str(py), "-I", "-c", code], capture_output=True, text=True)
    assert r.stdout.strip() == "ok", r.stderr  # the subject and a motion stroke stay; a speck and an edge line go


def test_charts_and_tables_are_never_painted_by_qwen_in_a_mix():
    plan = {"art": [{"id": "bot", "kind": "square", "description": "a friendly robot reading a book"},
                    {"id": "dots", "kind": "square", "description": "a scatter plot with one lonely dot far from the cluster"},
                    {"id": "sheet", "kind": "wide", "description": "a spreadsheet with messy rows"}], "scenes": []}  # fmt: skip
    assert house.qwen_ids(plan, "mixed") == {"bot"}
    assert house.chart_like("Two thick lines meeting in an L shape like a chart's axes") and not house.chart_like("a worn pair of shoes")
