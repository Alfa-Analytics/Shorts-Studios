import pytest

from pipeline.config import Config


@pytest.fixture
def cfg(tmp_path):
    return Config(runs_dir=str(tmp_path / "runs"))
