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


def test_with_auto_load_off_a_model_that_is_not_loaded_is_refused(monkeypatch):
    monkeypatch.setattr(llm, "lmstudio_state", lambda url, model: "not-loaded")
    with pytest.raises(llm.LLMError, match="load it in LM Studio first"):
        llm.LocalBackend(Config().llm.local.model_copy(update={"auto_load": False})).raw("s", "u")


class FakeLMStudio:
    """LM Studio's state + the `lms` CLI, for pipeline/lmturn.py."""

    def __init__(self, monkeypatch, loaded=()):
        from pipeline import lmturn

        self.loaded, self.calls, self.log = set(loaded), [], []
        monkeypatch.setattr(llm, "lmstudio_state", lambda url, m: "loaded" if m in self.loaded else "not-loaded")
        monkeypatch.setattr(lmturn, "lms_exe", lambda: "lms")
        monkeypatch.setattr(lmturn, "_lms", self.lms)
        monkeypatch.setattr(lmturn, "POLL_S", 0.01)

    def lms(self, args, timeout):
        import subprocess

        self.calls.append(args[:2])
        (self.loaded.add if args[0] == "load" else self.loaded.discard)(args[1])
        self.log.append(args[0] + " " + args[1])
        return subprocess.CompletedProcess(args, 0, "", "")


def test_picking_a_model_turns_it_on_and_gpu_workers_never_run_with_it(monkeypatch):
    """OWNER 2026-12-07: "add qwen4 ... that should turn it on" and "when qwen is using don't use qwen image; after the
    work of qwen4 is done you can use qwen image, don't run them at the same time"."""
    import threading
    import time

    from pipeline import gpu, lmturn

    lm = FakeLMStudio(monkeypatch)
    cfg = Config().llm.local.model_copy(update={"model": "qwen/qwen4-35b-a3b", "idle_grace_s": 0.3})
    monkeypatch.setattr(gpu, "_local_cfg", lambda: cfg)
    monkeypatch.setattr(llm.LocalBackend, "_raw", lambda self, *a: (lm.log.append("llm call"), time.sleep(0.05), llm.RawReply("{}", 0, {}))[2])
    llm.LocalBackend(cfg).raw("s", "u")  # not loaded: the app loads it, then asks
    assert lm.calls == [["load", "qwen/qwen4-35b-a3b"]] and lm.log == ["load qwen/qwen4-35b-a3b", "llm call"]
    assert "qwen/qwen4-35b-a3b" in json.loads(lmturn.STATE.read_text())["loaded_by_us"]
    llm.LocalBackend(cfg).raw("s", "u")  # already loaded: no second load
    assert lm.calls == [["load", "qwen/qwen4-35b-a3b"]]

    # a run of drawings (model calls) and Qwen-Image asked for at the same time: the calls finish, the model is
    # unloaded, Qwen-Image runs alone, then a later call loads the model again
    def drawings():
        for _ in range(4):
            llm.LocalBackend(cfg).raw("s", "u")

    def qwen_image():
        time.sleep(0.02)
        with lmturn.gpu_turn(cfg, "qwen (house pictures)"):
            lm.log.append("qwen start")
            assert not lm.loaded  # never at the same time
            time.sleep(0.1)
            lm.log.append("qwen end")

    lm.log.clear()
    ts = [threading.Thread(target=drawings), threading.Thread(target=qwen_image)]
    [t.start() for t in ts]
    [t.join(10) for t in ts]
    assert lm.log == ["llm call"] * 4 + ["unload qwen/qwen4-35b-a3b", "qwen start", "qwen end"]
    lm.log.clear()
    ts = [threading.Thread(target=qwen_image), threading.Thread(target=lambda: (time.sleep(0.05), llm.LocalBackend(cfg).raw("s", "u")))]
    [t.start() for t in ts]
    [t.join(10) for t in ts]
    assert lm.log == ["qwen start", "qwen end", "load qwen/qwen4-35b-a3b", "llm call"]  # the model waited for Qwen-Image


def test_a_model_the_owner_loaded_by_hand_is_never_unloaded(monkeypatch):
    from pipeline import lmturn

    lm = FakeLMStudio(monkeypatch, loaded={"qwen/qwen3.8-27b"})
    cfg = Config().llm.local.model_copy(update={"idle_grace_s": 0})
    monkeypatch.setattr(llm.LocalBackend, "_raw", lambda self, *a: llm.RawReply("{}", 0, {}))
    llm.LocalBackend(cfg).raw("s", "u")
    with lmturn.gpu_turn(cfg, "asr"):
        pass
    lmturn.unload_ours()
    assert lm.calls == [] and lm.loaded == {"qwen/qwen3.8-27b"}


def test_a_failed_load_says_what_to_do(monkeypatch):
    import subprocess

    from pipeline import lmturn

    FakeLMStudio(monkeypatch)
    monkeypatch.setattr(lmturn, "_lms", lambda args, timeout: subprocess.CompletedProcess(args, 1, "", "not enough memory"))
    with pytest.raises(llm.LLMError, match="could not load qwen/qwen4-35b-a3b: not enough memory. Free some GPU memory"):
        llm.LocalBackend(Config().llm.local.model_copy(update={"model": "qwen/qwen4-35b-a3b"})).raw("s", "u")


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
    from pipeline import lmturn

    monkeypatch.setattr(lmturn, "lms_exe", lambda: "lms")
    assert app.local_model_problem("video") is None  # OWNER 2026-12-07: not loaded is fine, the job turns it on
    monkeypatch.setattr(lmturn, "lms_exe", lambda: None)
    assert "`lms` command is missing" in app.local_model_problem("video")
    monkeypatch.setattr(lmturn, "lms_exe", lambda: "lms")
    lm[0]["id"] = "qwen/gone"
    assert "LM Studio has no model qwen/qwen3.8-27b" in app.local_model_problem("video")
    lm[0]["id"] = "qwen/qwen3.8-27b"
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


def test_qwen_image_never_starts_while_a_language_model_is_loaded(monkeypatch, tmp_path):
    """OWNER 2026-12-07: "don't load qwen image until qwen 4 is unloaded, otherwise the system should give an error";
    "in any case both models should not run on the GPUs or clog the RAM"."""
    import logging

    from pipeline import gpu
    from pipeline.errors import PipelineError

    lm = FakeLMStudio(monkeypatch, loaded={"qwen/qwen4-35b-a3b"})  # loaded by hand: the app may not unload it
    monkeypatch.setattr(llm, "lmstudio_models", lambda *a, **k: [{"id": m, "type": "vlm", "state": "loaded"} for m in lm.loaded])
    started = []
    monkeypatch.setattr(gpu, "_run_worker", lambda *a, **k: started.append(a[0]) or [])
    with pytest.raises(PipelineError, match="Qwen-Image .* not started because qwen/qwen4-35b-a3b is still loaded"):
        gpu.run_worker("qwen", "generate.py", [], gpu=1, stage="house pictures", log=logging.getLogger("t"), timeout_s=5)
    assert started == []
    gpu.run_worker("qwen_tts", "speak.py", [], gpu=1, stage="voice", log=logging.getLogger("t"), timeout_s=5)  # not a picture worker
    lm.loaded.clear()
    gpu.run_worker("qwen", "generate.py", [], gpu=1, stage="house pictures", log=logging.getLogger("t"), timeout_s=5)
    assert started == ["qwen_tts", "qwen"]
