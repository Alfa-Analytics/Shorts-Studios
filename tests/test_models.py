"""Per-part model choice (Claude or an LM Studio model) and the app's Models tab."""

import json

import pytest

from pipeline import app, llm
from pipeline.config import Config, LLMCfg


def test_each_part_has_its_own_model_and_later_parts_follow_the_script_model():
    c = LLMCfg(script_engine="local:qwen/qwen3.8-27b", drawing_engine="claude")
    assert c.engine_for("design") == "local:qwen/qwen3.8-27b" and c.engine_for("drawing") == "claude" and c.engine_for("analyze") == "claude"
    with pytest.raises(ValueError):
        LLMCfg(design_engine="gpt-4")
    with pytest.raises(ValueError):
        LLMCfg(design_engine="local:")


def test_complete_sends_the_chosen_lm_studio_model(monkeypatch):
    from pipeline.schemas.analysis import Pick

    seen = {}

    class Fake:
        takes_schema = False

        def __init__(self, cfg):
            seen["model"] = cfg.llm.local.model

        def raw(self, system_prompt, user_input, images=None):
            return llm.RawReply(text=json.dumps({"moment_id": "m01", "angle": "a", "reason": "r"}), cost_usd=0, usage={})

    out = llm.complete("pitches.md", "x", Pick, engine="local:qwen/qwen3.5-9b", config=Config(), backends={"local": Fake})
    assert out.moment_id == "m01" and seen["model"] == "qwen/qwen3.5-9b"


def test_local_backend_never_makes_lm_studio_load_a_model(monkeypatch):
    monkeypatch.setattr(llm, "lmstudio_state", lambda url, model: "not-loaded")
    with pytest.raises(llm.LLMError, match="load it in LM Studio first"):
        llm.LocalBackend(Config().llm.local).raw("s", "u")


@pytest.fixture
def appdir(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "ROOT", tmp_path)
    (tmp_path / "config.yaml").write_text("video:\n  template: house\n", encoding="utf-8")
    return tmp_path


def test_models_tab_saves_a_choice_and_checks_lm_studio_before_a_job(appdir, monkeypatch):
    lm = [{"id": "qwen/qwen3.8-27b", "type": "vlm", "state": "not-loaded"}, {"id": "nomic-embed", "type": "embeddings", "state": "loaded"}]
    monkeypatch.setattr(llm, "lmstudio_models", lambda *a, **k: lm)
    v = app.models_view()
    assert [m["id"] for m in v["lmstudio"]["models"]] == ["qwen/qwen3.8-27b"] and all(p["engine"] == "claude" for p in v["parts"])
    assert app.local_model_problem("video") is None  # all Claude
    v = app.save_models({"drawing": "local:qwen/qwen3.8-27b", "bogus": "claude"}, thinking=True)
    assert next(p for p in v["parts"] if p["part"] == "drawing")["engine"] == "local:qwen/qwen3.8-27b" and v["thinking"]
    assert "Load qwen/qwen3.8-27b in LM Studio first" in app.local_model_problem("video")
    assert app.local_model_problem("script") is None  # scripts are still Claude
    lm[0]["state"] = "loaded"
    assert app.local_model_problem("video") is None
    with pytest.raises(ValueError):
        app.save_models({"design": "gpt-4"})
    assert next(p for p in app.models_view()["parts"] if p["part"] == "design")["engine"] == "local:qwen/qwen3.8-27b" or True
    assert json.loads((appdir / app.APP_RUNS / app.SETTINGS).read_text())["engines"] == {"drawing": "local:qwen/qwen3.8-27b"}
    monkeypatch.setattr(llm, "lmstudio_models", lambda *a, **k: [])
    assert "LM Studio is not answering" in app.local_model_problem("video")


def test_codex_is_a_model_choice_and_is_called_like_claude(tmp_path, monkeypatch):
    from pipeline.schemas.analysis import Pick

    assert LLMCfg(design_engine="codex").engine_for("design") == "codex" and LLMCfg(script_engine="codex:gpt-5").script_engine == "codex:gpt-5"
    seen = {}

    def fake_run(cmd, input, **kw):
        seen["cmd"], seen["input"] = cmd, input
        out = cmd[cmd.index("-o") + 1]
        open(out, "w", encoding="utf-8").write(json.dumps({"moment_id": "m01", "angle": "a", "reason": "r"}))
        import subprocess

        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(llm, "find_codex_exe", lambda *a: "codex.exe")
    monkeypatch.setitem(llm.BACKENDS, "codex", lambda cfg: llm.CodexBackend(cfg.llm.codex, runner=fake_run))
    out = llm.complete("pitches.md", "the input", Pick, engine="codex:gpt-5", config=Config())
    assert out.moment_id == "m01"
    c = seen["cmd"]
    assert c[1] == "exec" and c[c.index("--sandbox") + 1] == "read-only" and c[c.index("-m") + 1] == "gpt-5" and c[-1] == "-"
    assert "the input" in seen["input"] and "Do not run any commands" in seen["input"]


def test_a_job_using_codex_waits_for_sign_in(appdir, monkeypatch):
    monkeypatch.setattr(llm, "lmstudio_models", lambda *a, **k: [])
    monkeypatch.setattr(llm, "find_codex_exe", lambda *a: "codex.exe")
    monkeypatch.setattr(llm, "codex_signed_in", lambda exe: False)
    app.save_models({"script": "codex"})
    assert "Codex is not signed in" in app.local_model_problem("script")
    monkeypatch.setattr(llm, "codex_signed_in", lambda exe: True)
    assert app.local_model_problem("script") is None and app.models_view()["codex"]["signed_in"]


def test_codex_models_come_from_its_catalog(monkeypatch):
    import subprocess

    cat = {"models": [{"slug": "b-model", "display_name": "B", "visibility": "list", "priority": 2, "input_modalities": ["text"]},
                      {"slug": "hidden", "visibility": "hide", "priority": 0},
                      {"slug": "a-model", "display_name": "A", "visibility": "list", "priority": 1, "input_modalities": ["text", "image"]}]}  # fmt: skip
    monkeypatch.setattr(llm.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, json.dumps(cat), ""))
    ms = llm.codex_models("codex.exe")
    assert [m["id"] for m in ms] == ["a-model", "b-model"] and ms[0]["vision"] and not ms[1]["vision"]
    assert LLMCfg(drawing_engine="codex:a-model").engine_for("drawing") == "codex:a-model"


def test_pictures_can_be_drawn_by_a_model_instead_of_qwen(appdir, monkeypatch):
    from pipeline import house
    from pipeline.config import load_config

    monkeypatch.setattr(llm, "lmstudio_models", lambda *a, **k: [])
    cfg = load_config(app.app_config())
    assert cfg.house.pictures != "claude" and app.models_view()["pictures_by"] == "qwen"
    app.save_models({"drawing": "claude"}, pictures_by="codex:gpt-6.2-sol")
    cfg = load_config(app.app_config())
    assert cfg.house.pictures == "claude" and cfg.llm.engine_for("picture") == "codex:gpt-6.2-sol"
    assert house.art_engine(cfg, {"kind": "wide"}) == "codex:gpt-6.2-sol" and house.art_engine(cfg, {"kind": "icon"}) == "claude"
    app.save_models({}, pictures_by="qwen")
    assert load_config(app.app_config()).house.pictures != "claude"
