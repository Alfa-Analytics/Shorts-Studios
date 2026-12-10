"""The Content Calendar desktop app launcher (no real Docker, Edge or Postiz)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from pipeline import calendar_app


def _cfg(tmp_path):
    (tmp_path / "postiz").mkdir()
    (tmp_path / "postiz" / "docker-compose.yaml").write_text("services: {}\n")
    return SimpleNamespace(social=SimpleNamespace(postiz_url="http://localhost:4007", postiz_dir=str(tmp_path / "postiz")))


class Opener:
    def __init__(self, ok):
        self.ok = ok

    def __call__(self, url, timeout=None):
        if not self.ok:
            raise OSError("refused")

        class R:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        return R()


class Rec:
    def __init__(self, docker_after=0):
        self.cmds, self.n, self.docker_after = [], 0, docker_after

    def run(self, cmd, **kw):
        self.cmds.append(("run", cmd, kw.get("cwd")))
        if cmd[:2] == ["docker", "info"]:
            self.n += 1
            return SimpleNamespace(returncode=0 if self.n > self.docker_after else 1)
        return SimpleNamespace(returncode=0)

    def popen(self, cmd, **kw):
        self.cmds.append(("popen", cmd, None))


def _edge(tmp_path, monkeypatch):
    exe = tmp_path / "msedge.exe"
    exe.write_text("")
    monkeypatch.setattr("pipeline.app.EDGE", [exe])
    return exe


def test_postiz_up_opens_the_calendar_window_only(tmp_path, monkeypatch):
    _edge(tmp_path, monkeypatch)
    rec = Rec()
    assert calendar_app.launch(_cfg(tmp_path), gate=lambda: None, opener=Opener(True), run=rec.run, popen=rec.popen, root=tmp_path) == "open"
    (kind, cmd, _), = rec.cmds
    assert kind == "popen" and "--app=http://localhost:4007/launches" in cmd
    assert any(a.startswith("--user-data-dir=") and a.endswith("edge-profile") for a in cmd)


def test_postiz_down_starts_docker_then_compose_and_shows_the_starting_page(tmp_path, monkeypatch):
    _edge(tmp_path, monkeypatch)
    docker = tmp_path / "Docker Desktop.exe"
    docker.write_text("")
    rec = Rec(docker_after=2)
    cfg = _cfg(tmp_path)
    got = calendar_app.launch(cfg, gate=lambda: None, opener=Opener(False), run=rec.run, popen=rec.popen, root=tmp_path, sleep=lambda s: None, docker_exe=docker)
    assert got == "started"
    window = rec.cmds[0][1]
    assert any(a.startswith("--app=file:") and a.endswith("calendar_starting.html") for a in window)
    assert ("popen", [str(docker)], None) in rec.cmds
    assert ("run", ["docker", "compose", "up", "-d"], cfg.social.postiz_dir) in rec.cmds
    page = (tmp_path / "runs_app" / "calendar_starting.html").read_text(encoding="utf-8")
    assert "http://localhost:4007/launches" in page and "favicon.ico" in page


def test_docker_already_running_is_not_started_again(tmp_path, monkeypatch):
    _edge(tmp_path, monkeypatch)
    rec = Rec()
    calendar_app.launch(_cfg(tmp_path), gate=lambda: None, opener=Opener(False), run=rec.run, popen=rec.popen, root=tmp_path,
                        docker_exe=Path("C:/nowhere/Docker Desktop.exe"))  # fmt: skip
    assert not any(k == "popen" and "Docker Desktop" in c[0] for k, c, _ in rec.cmds)
    assert any(c == ["docker", "compose", "up", "-d"] for _, c, _ in rec.cmds)


def test_repo_icon_exists():
    from pipeline import ROOT

    ico = ROOT / "assets" / "app" / "content_calendar.ico"
    assert ico.read_bytes()[:4] == b"\x00\x00\x01\x00"


def test_review_app_starts_the_server_then_opens_the_review_screen(tmp_path, monkeypatch):
    _edge(tmp_path, monkeypatch)
    rec, started = Rec(), []
    assert calendar_app.review_app(root=tmp_path, popen=rec.popen, gate=lambda: started.append(1))
    (kind, cmd, _), = rec.cmds
    assert started and "--app=http://127.0.0.1:8765/review" in cmd
    assert any(a.startswith("--user-data-dir=") and a.endswith("review-profile") for a in cmd)
