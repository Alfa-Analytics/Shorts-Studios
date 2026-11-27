import pytest

from pipeline import ROOT
from pipeline.config import load_config, load_dotenv
from pipeline.errors import ErrorCode, PipelineError


def test_repo_config_is_valid():
    cfg = load_config(ROOT / "config.yaml")
    assert cfg.mode == "original"
    assert cfg.llm.analyze_engine == "claude"
    assert cfg.video.width == 1080 and cfg.video.height == 1920


def test_unknown_key_fails_loudly(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("select: { shorts_per_vid: 3 }\n")
    with pytest.raises(PipelineError) as e:
        load_config(p)
    assert e.value.code == ErrorCode.CONFIG_ERROR and "shorts_per_vid" in str(e.value)


def test_dotenv_does_not_override_real_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_TOKEN", "from-env")
    monkeypatch.delenv("PEXELS_API_KEY", raising=False)
    p = tmp_path / ".env"
    p.write_text("# comment\nHF_TOKEN=from-file\nPEXELS_API_KEY='abc'\nEMPTY=\n")
    loaded = load_dotenv(p)
    assert loaded == {"PEXELS_API_KEY": "abc"}
    import os

    assert os.environ["HF_TOKEN"] == "from-env"
    monkeypatch.delenv("PEXELS_API_KEY")
