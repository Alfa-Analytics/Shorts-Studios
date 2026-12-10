"""Stage 09 publish-prep: render.json (+ scripts.json, selection.json, words) -> out/manifest.json.

Writes, per short: out/<short_id>.srt (from the voiceover word timings), plus out/manifest.json and
out/README.md listing file, title, caption, hashtags, duration, the source moment it was inspired by
(with a YouTube link at that second) and the script text. Nothing is uploaded.
"""

from __future__ import annotations

from pipeline.runner import StageContext, read_model
from pipeline.schemas import Manifest, ManifestEntry, Render, Scripts, Selection, TimedWord, WordTimings
from pipeline.scriptlint import spoken_text
from pipeline.stages.transcribe import fmt_ts

SRT_MAX_WORDS = 7
SRT_MAX_CHARS = 42


def run(ctx: StageContext) -> Manifest:
    rend = ctx.read_input(Render)
    scripts = {s.short_id: s for s in read_model(ctx.run_dir / "scripts.json", Scripts, stage=ctx.stage.label).scripts}
    sel = read_model(ctx.run_dir / "selection.json", Selection, stage=ctx.stage.label)
    shorts = {s.short_id: s for s in sel.shorts}
    out = ctx.run_dir / "out"
    entries = []
    for r in rend.shorts:
        sc, sh = scripts[r.short_id], shorts[r.short_id]
        wt = read_model(ctx.run_dir / "audio" / f"{r.short_id}.words.json", WordTimings, stage=ctx.stage.label)
        (out / f"{r.short_id}.srt").write_text(to_srt(wt.words), encoding="utf-8")
        m = sh.moment
        doc = sel.source.url.startswith("project:")  # a LinkedIn project short: the post goes next to the video
        if doc and not (ctx.run_dir / "lesson_notes.json").exists():  # a lesson's post is written per platform by the Calendar
            (out / f"{r.short_id}.linkedin.txt").write_text(linkedin_post(sc), encoding="utf-8")
        entries.append(
            ManifestEntry(
                short_id=r.short_id, file=f"{r.short_id}.mp4", srt=f"{r.short_id}.srt", title=sc.title, caption=sc.caption,
                hashtags=sc.hashtags, duration_s=r.duration_s,
                source_timestamp=f"paragraphs {m.start:.0f}-{m.end:.0f}" if doc else f"{fmt_ts(m.start)}-{fmt_ts(m.end)}",
                source_url="" if doc else youtube_at(sel.source.url, m.start), script_text=spoken_text(sc),
                file_4x5=f"{r.short_id}.4x5.mp4" if (out / f"{r.short_id}.4x5.mp4").exists() else None,
            )  # fmt: skip
        )
    manifest = Manifest(video_id=sel.source.video_id, title=sel.source.title, shorts=entries)
    (out / "README.md").write_text(readme(manifest, sel), encoding="utf-8")
    ctx.log.info("wrote out/manifest.json, out/README.md and %d .srt files", len(entries))
    return manifest


def linkedin_post(sc) -> str:
    """The text to paste into LinkedIn with the video: Claude's post (caption) and its hashtags on the last line."""
    post = sc.caption.replace("\\n", "\n").strip()  # Claude sometimes writes the line breaks as the two characters \n
    return f"{post}\n\n{' '.join(sc.hashtags)}\n"


def youtube_at(url: str, seconds: float) -> str:
    return f"{url}{'&' if '?' in url else '?'}t={int(seconds)}s"


def _srt_ts(t: float) -> str:
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms % 3600000 // 60000:02d}:{ms % 60000 // 1000:02d},{ms % 1000:03d}"


def srt_cues(words: list[TimedWord]) -> list[tuple[float, float, str]]:
    cues: list[list[TimedWord]] = []
    cur: list[TimedWord] = []
    for w in words:
        if cur and (
            len(cur) >= SRT_MAX_WORDS
            or len(" ".join(x.word for x in cur + [w])) > SRT_MAX_CHARS
            or w.sentence != cur[-1].sentence
            or w.start - cur[-1].end > 0.4
        ):
            cues.append(cur)
            cur = []
        cur.append(w)
    if cur:
        cues.append(cur)
    out = []
    for i, c in enumerate(cues):
        end = c[-1].end + 0.2
        if i + 1 < len(cues):
            end = min(end, cues[i + 1][0].start)
        out.append((c[0].start, max(end, c[0].start + 0.3), " ".join(w.word for w in c)))
    return out


def to_srt(words: list[TimedWord]) -> str:
    return "".join(f"{i}\n{_srt_ts(a)} --> {_srt_ts(b)}\n{text}\n\n" for i, (a, b, text) in enumerate(srt_cues(words), start=1))


def readme(m: Manifest, sel: Selection) -> str:
    lines = [f"# Shorts from: {m.title}", "", f"Source: {sel.source.url} ({sel.source.channel})", "",
             "Original shorts: our own scripts and voice, inspired by the moments below. Nothing has been uploaded.", ""]  # fmt: skip
    for e in m.shorts:
        lines += [
            f"## {e.short_id}: {e.title}", "",
            f"- File: `{e.file}` ({e.duration_s:.1f} s), captions: `{e.srt}`",
            f"- Inspired by: {e.source_timestamp} in the episode ({e.source_url})",
            f"- Caption: {e.caption}",
            f"- Hashtags: {' '.join(e.hashtags)}", "",
            "Script:", "", f"> {e.script_text}", "",
        ]  # fmt: skip
    return "\n".join(lines)
