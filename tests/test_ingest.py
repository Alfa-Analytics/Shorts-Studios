"""Stage 01 error mapping and meta.json building, with yt-dlp mocked (no network)."""

import json

import pytest
from yt_dlp.networking.exceptions import TransportError
from yt_dlp.utils import DownloadError

from pipeline.errors import ErrorCode
from pipeline.runner import run_stages, write_json
from pipeline.schemas import IngestRequest, Meta
from pipeline.stages import BY_ID, ingest

VID = "a1mI-ozLyYM"
INFO = {
    "id": VID,
    "title": "Episode",
    "channel": "Chan",
    "duration": 600,
    "upload_date": "20261105",
    "chapters": [{"title": "Intro", "start_time": 0, "end_time": 60}, {"title": "", "start_time": 60, "end_time": 600}],
}


class FakeYDL:
    """Stands in for yt_dlp.YoutubeDL: each call pops the next scripted outcome."""

    outcomes: list = []
    seen_opts: list = []

    def __init__(self, opts):
        self.opts = opts
        FakeYDL.seen_opts.append(opts)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def extract_info(self, url, download):
        out = FakeYDL.outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        base = self.opts["outtmpl"]["default"].replace("%(ext)s", "")
        open(base + "m4a", "wb").write(b"audio")
        open(base + "info.json", "w").write(json.dumps(out))
        open(base + "en.json3", "w").write("{}")
        return out

    def sanitize_info(self, info):
        return info


@pytest.fixture
def ydl(monkeypatch):
    FakeYDL.outcomes = []
    FakeYDL.seen_opts = []
    monkeypatch.setattr(ingest.yt_dlp, "YoutubeDL", FakeYDL)
    monkeypatch.setattr(ingest.time, "sleep", lambda s: None)
    return FakeYDL


def run01(cfg):
    write_json(cfg.runs_path / VID / "request.json", IngestRequest(url=f"https://youtu.be/{VID}", video_id=VID))
    return run_stages(VID, cfg, [BY_ID["01"]])


def test_success_writes_meta(cfg, ydl):
    ydl.outcomes = [INFO]
    res = run01(cfg)
    assert res.status == "done"
    meta = Meta.model_validate_json((cfg.runs_path / VID / "meta.json").read_text())
    assert meta.duration_s == 600 and meta.has_youtube_captions
    assert [c.title for c in meta.chapters] == ["Intro", "Chapter 2"]
    opts = ydl.seen_opts[0]
    assert opts["format"] == "bestaudio[ext=m4a]/bestaudio"
    assert opts["writeinfojson"] and opts["subtitlesformat"] == "json3"


def test_bot_check(cfg, ydl):
    ydl.outcomes = [DownloadError("ERROR: [youtube] x: Sign in to confirm you’re not a bot.")]
    res = run01(cfg)
    assert res.error_code == ErrorCode.YOUTUBE_BOT_CHECK
    assert "cookies" in res.error_message


def test_extractor_error_says_update_ytdlp(cfg, ydl):
    ydl.outcomes = [DownloadError("ERROR: [youtube] x: Unable to extract player response")]
    res = run01(cfg)
    assert res.error_code == ErrorCode.EXTRACTOR_ERROR
    assert "update-ytdlp" in res.error_message


def test_network_retries_then_succeeds(cfg, ydl):
    net = DownloadError("ERROR: timed out", exc_info=(TransportError, TransportError("timed out"), None))
    ydl.outcomes = [net, net, INFO]
    assert run01(cfg).status == "done"
    assert len(ydl.seen_opts) == 3


def test_forbidden_is_retried_with_a_fresh_link(cfg, ydl):
    ydl.outcomes = [DownloadError("ERROR: unable to download video data: HTTP Error 403: Forbidden"), INFO]
    assert run01(cfg).status == "done"
    assert len(ydl.seen_opts) == 2


def test_forbidden_three_times_explains_itself(cfg, ydl):
    ydl.outcomes = [DownloadError("ERROR: unable to download video data: HTTP Error 403: Forbidden")] * 3
    res = run01(cfg)
    assert res.error_code == ErrorCode.EXTRACTOR_ERROR and "HTTP 403" in res.error_message and "try again in a few minutes" in res.error_message


def test_network_gives_up_after_3(cfg, ydl):
    net = DownloadError("ERROR: Connection reset")
    ydl.outcomes = [net, net, net]
    res = run01(cfg)
    assert res.error_code == ErrorCode.NETWORK_ERROR


def test_wrong_id_is_rejected(cfg, ydl):
    ydl.outcomes = [INFO | {"id": "otherid1234"}]
    res = run01(cfg)
    assert res.error_code == ErrorCode.INVALID_RECORD
