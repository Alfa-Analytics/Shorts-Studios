import pytest

from pipeline.config import Config


@pytest.fixture(autouse=True)
def _no_real_desktop(tmp_path, monkeypatch):
    """A finished job copies the short to the owner's Desktop folder: never let a test write there."""
    from pipeline import app

    monkeypatch.setattr(app, "APPROVED_DIR", tmp_path / "Approved")
    monkeypatch.setattr(app, "PROJECTS_DIR", tmp_path / "LinkedIn")
    monkeypatch.setattr(app, "LESSONS_DIR", tmp_path / "Educational")
    monkeypatch.setattr(app, "SELF_DIR", tmp_path / "SelfExplained")


@pytest.fixture(autouse=True)
def _no_real_lm_studio(tmp_path, monkeypatch):
    """The GPU-turn state stays in the test's folder, and no test loads or unloads a real LM Studio model."""
    from pipeline import lmturn

    monkeypatch.setattr(lmturn, "STATE", tmp_path / "lmstudio_turn.json")

    def no_lms(args, timeout):
        raise AssertionError(f"a test tried to run lms {args}")

    monkeypatch.setattr(lmturn, "_lms", no_lms)


@pytest.fixture
def cfg(tmp_path):
    return Config(runs_dir=str(tmp_path / "runs"))
