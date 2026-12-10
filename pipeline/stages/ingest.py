"""Stage 01 ingest: request.json -> meta.json (+ source.m4a, source.info.json, source.en.json3).

Downloads with yt_dlp.YoutubeDL (in-process, not a subprocess). Re-running the same URL
hits the cache because the run dir is keyed by the YouTube video id.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

import yt_dlp
from yt_dlp.networking.exceptions import TransportError
from yt_dlp.utils import DownloadError

from pipeline.errors import ErrorCode, PipelineError
from pipeline.runner import StageContext
from pipeline.schemas import Chapter, IngestRequest, Meta
from pipeline.tools import find_exe

RETRIES = 3
BACKOFF_S = (5, 20, 60)
FORBIDDEN_BACKOFF_S = (3, 10, 30)  # a 403 is usually one refused stream link: a new attempt gets a fresh one

UPDATE_HINT = "First update yt-dlp (YouTube changes often break old versions): .\\make.ps1 update-ytdlp"
FORBIDDEN_HINT = (
    "YouTube refused the download {n} times (HTTP 403 Forbidden). This is usually temporary: try again in a few minutes. "
    "If it keeps happening, save fresh YouTube cookies to {path}, or update yt-dlp (.\\make.ps1 update-ytdlp)."
)
COOKIES_HINT = (
    "YouTube is bot-checking this machine. Export fresh Netscape-format cookies from a browser where "
    "you are logged in to YouTube and save them to {path}, then re-run."
)


class _YdlLogger:
    """Route yt-dlp's chatter into the run log (debug noise dropped)."""

    def __init__(self, log: logging.Logger) -> None:
        self.log = log

    def debug(self, msg: str) -> None:
        if not msg.startswith("[debug] "):
            self.log.info("yt-dlp: %s", msg)

    def info(self, msg: str) -> None:
        self.log.info("yt-dlp: %s", msg)

    def warning(self, msg: str) -> None:
        self.log.warning("yt-dlp: %s", msg)

    def error(self, msg: str) -> None:
        self.log.error("yt-dlp: %s", msg)


def _base_opts(ctx: StageContext) -> dict:
    opts: dict = {
        "logger": _YdlLogger(ctx.log),
        "noprogress": True,
        "retries": 10,
        "fragment_retries": 10,
        "socket_timeout": 30,
        "overwrites": ctx.force,
        "noplaylist": True,
    }
    if ffmpeg := find_exe("ffmpeg"):
        opts["ffmpeg_location"] = str(Path(ffmpeg).parent)
    if deno := find_exe("deno"):
        opts["js_runtimes"] = {"deno": {"path": deno}}
    else:
        ctx.log.warning("deno not found: YouTube downloads may fail JS challenges (.\\make.ps1 setup)")
    cookies = ctx.config.path(ctx.config.ingest.cookies_file)
    if cookies.exists():
        opts["cookiefile"] = str(cookies)
        ctx.log.info("using cookies from %s", cookies)
    else:
        ctx.log.warning("no cookies file at %s; YouTube may bot-check this download", cookies)
    return opts


def _is_bot_check(msg: str) -> bool:
    m = msg.lower()
    return "not a bot" in m or "sign in to confirm" in m


def _is_network(e: DownloadError) -> bool:
    exc = e.exc_info[1] if getattr(e, "exc_info", None) else None
    if isinstance(exc, (TransportError, TimeoutError, ConnectionError)):
        return True
    m = str(e).lower()
    return any(s in m for s in ("timed out", "connection", "temporary failure", "getaddrinfo", "http error 5", "network is unreachable"))


def _is_forbidden(msg: str) -> bool:
    return "http error 403" in msg.lower()


def _download(ctx: StageContext, url: str, opts: dict, what: str) -> dict:
    """extract_info with our own retry/backoff on network errors and structured error codes."""
    for attempt in range(1, RETRIES + 1):
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
                return ydl.sanitize_info(info)
        except DownloadError as e:
            msg = str(e)
            if _is_bot_check(msg):
                cookies = ctx.config.path(ctx.config.ingest.cookies_file)
                raise PipelineError(ErrorCode.YOUTUBE_BOT_CHECK, COOKIES_HINT.format(path=cookies), record=msg[:300]) from e
            if _is_forbidden(msg) and attempt < RETRIES:  # 2026-11-20: eocM1C3HfQg got a 403, the same download worked a minute later
                wait = FORBIDDEN_BACKOFF_S[attempt - 1]
                ctx.log.warning("%s: YouTube refused the download link (HTTP 403, attempt %d/%d), retrying with a fresh link in %ds",
                                what, attempt, RETRIES, wait)  # fmt: skip
                time.sleep(wait)
                continue
            if _is_forbidden(msg):
                cookies = ctx.config.path(ctx.config.ingest.cookies_file)
                raise PipelineError(ErrorCode.EXTRACTOR_ERROR, f"{what} failed. " + FORBIDDEN_HINT.format(n=RETRIES, path=cookies), record=msg[:300]) from e
            if _is_network(e) and attempt < RETRIES:
                wait = BACKOFF_S[attempt - 1]
                ctx.log.warning("%s: network error (attempt %d/%d), retrying in %ds: %s", what, attempt, RETRIES, wait, msg[:200])
                time.sleep(wait)
                continue
            if _is_network(e):
                raise PipelineError(ErrorCode.NETWORK_ERROR, f"{what} failed after {RETRIES} attempts", record=msg[:300]) from e
            raise PipelineError(ErrorCode.EXTRACTOR_ERROR, f"{what} failed. {UPDATE_HINT}", record=msg[:500]) from e
    raise AssertionError("unreachable")


def run(ctx: StageContext) -> Meta:
    req = ctx.read_input(IngestRequest)
    if req.mode == "project":  # a LinkedIn project short: the owner's documents, nothing to download
        from pipeline import project

        return project.ingest(ctx)
    run_dir = ctx.run_dir
    audio = run_dir / "source.m4a"
    info_file = run_dir / "source.info.json"
    captions = run_dir / "source.en.json3"

    if audio.exists() and info_file.exists() and not ctx.force:
        ctx.log.info("source.m4a already downloaded; reusing it (use --force to re-download)")
        info = json.loads(info_file.read_text(encoding="utf-8"))
    else:
        opts = _base_opts(ctx) | {
            "format": "bestaudio[ext=m4a]/bestaudio",
            "outtmpl": {"default": str(run_dir / "source.%(ext)s")},
            "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "m4a"}],
            "writeinfojson": True,
            "writesubtitles": True,
            "writeautomaticsub": True,
            "subtitleslangs": ["en"],
            "subtitlesformat": "json3",
        }
        info = _download(ctx, req.url, opts, "audio download")

    if info.get("id") != req.video_id:
        raise PipelineError(ErrorCode.INVALID_RECORD, f"downloaded id {info.get('id')!r} != requested {req.video_id!r}")
    if info.get("is_live"):
        raise PipelineError(ErrorCode.INVALID_RECORD, "this is a live stream; wait until it has ended")
    if not audio.exists():
        raise PipelineError(ErrorCode.INVALID_RECORD, f"yt-dlp finished but {audio.name} is missing", record=sorted(p.name for p in run_dir.iterdir()))

    video_file = None
    if req.keep_video or req.mode == "clip":
        video = run_dir / "source.mp4"
        if not video.exists() or ctx.force:
            _download(ctx, req.url, _base_opts(ctx) | {
                "format": "bestvideo[height<=1080]+bestaudio",
                "merge_output_format": "mp4",
                "outtmpl": {"default": str(run_dir / "source.%(ext)s")},
            }, "video download")  # fmt: skip
        video_file = video.name

    chapters = [
        Chapter(title=c.get("title") or f"Chapter {i + 1}", start=float(c["start_time"]), end=float(c["end_time"]))
        for i, c in enumerate(info.get("chapters") or [])
    ]
    meta = Meta(
        video_id=req.video_id,
        url=req.url,
        title=info.get("title") or req.video_id,
        channel=info.get("channel") or info.get("uploader") or "",
        duration_s=float(info.get("duration") or 0),
        upload_date=info.get("upload_date"),
        chapters=chapters,
        has_youtube_captions=captions.exists(),
        audio_file=audio.name,
        video_file=video_file,
        info_json_file=info_file.name,
        captions_file=captions.name if captions.exists() else None,
    )
    size_mb = audio.stat().st_size / 1e6
    ctx.log.info(
        "ingest: %r by %s, %.0f min, %d chapters, captions=%s, audio %.0f MB",
        meta.title, meta.channel, meta.duration_s / 60, len(chapters), meta.has_youtube_captions, size_mb,
    )  # fmt: skip
    return meta
