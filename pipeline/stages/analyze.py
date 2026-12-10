"""Stage 03 analyze: transcript.json -> analysis.json.

One Claude call sees the whole transcript (plus the chapter list) and returns candidate moments AND
the top picks (stages 03 + 04 in a single call, see prompts/analyze.md).

Every moment is then checked against the transcript; failures go to `dropped` with a reason:
  - start/end must be inside the episode, and start < end
  - it must not sit mostly inside an excluded chapter (ads, sponsor reads, cold open)
  - quote_verbatim must fuzzy-match transcript words near [start, end] (select.min_quote_match).
    This catches invented quotes.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from pathlib import Path

from pipeline import llm
from pipeline.config import Config
from pipeline.runner import StageContext
from pipeline.schemas import Analysis, AnalysisLLMOutput, Chapter, DroppedMoment, Moment, Segment, Transcript
from pipeline.stages.transcribe import fmt_ts

PROMPT = "analyze.md"
PROJECT_PROMPT = "project_brief.md"  # a LinkedIn project short (pipeline/project.py)
LESSON_PROMPT = "lesson_brief.md"  # an educational short (project kind "lesson", the "Explain a topic" tab)
NEWS_PROMPT = "news_brief.md"  # OWNER 2026-12-07: a news short (a lesson made from news articles, Reddit tab > Latest news)
PERSPECTIVE = {
    "we": "Alfa Analytics, about its OWN project, in the first person plural (\"we built ...\", \"here's how you can do it\").",
    "neutral": "a neutral explainer in the third person (\"this project ...\", \"here's how to build one\").",
}
QUOTE_PAD_S = 15.0  # Claude only sees line start times, so allow some slack around [start, end]
WORDS_PER_SECOND = 2.5  # narration pace, for the prompt's word budget


def run(ctx: StageContext) -> Analysis:
    from pipeline import project

    t = ctx.read_input(Transcript)
    cfg = ctx.config.select
    doc = t.engine == "document"  # a LinkedIn project: the owner's documents, paragraph numbers instead of seconds
    excluded = [] if doc else excluded_chapters(t.source.chapters, cfg.exclude_chapters)
    if not doc:
        ctx.log.info("excluded chapters: %s", ", ".join(f"{c.title} ({fmt_ts(c.start)})" for c in excluded) or "none")

    variables = prompt_variables(t, ctx.config, excluded, owner_notes(ctx.run_dir))
    info = project.load_info(ctx.run_dir) if doc else None
    if info:
        variables |= project_variables(info, ctx.config)
    out = llm.complete(
        (NEWS_PROMPT if info.news else LESSON_PROMPT if info.kind == "lesson" else PROJECT_PROMPT) if info else PROMPT,
        project_input(t) if doc else build_input(t, excluded),
        AnalysisLLMOutput,
        engine=ctx.config.llm.analyze_engine,
        config=ctx.config,
        variables=variables,
    )
    kept, dropped = validate_moments(out.moments, t, excluded, cfg.min_quote_match)
    for d in dropped:
        ctx.log.warning("dropped %s (%s-%s %r): %s", d.moment.id, fmt_ts(d.moment.start), fmt_ts(d.moment.end), d.moment.topic, d.reason)
    ids = {m.id for m in kept}
    kept = [m.model_copy(update={"connects_to": [c for c in m.connects_to if c in ids and c != m.id]}) for m in kept]
    ctx.log.info("%d moments from the LLM, %d kept, %d dropped; %d picks", len(out.moments), len(kept), len(dropped), len(out.selection))
    backend = next((c.backend for c in reversed(llm.call_log.get() or []) if c.ok), ctx.config.llm.analyze_engine)
    return Analysis(
        source=t.source,
        moments=kept,
        dropped=dropped,
        selection=out.selection,
        summary=out.summary.model_copy(update={"topics": tidy_topics(out.summary.topics, t)}) if out.summary else None,
        # a project short tells the whole project, so its script writer reads every paragraph
        contexts={m.id: project.document_lines(t) if doc else context_lines(t.segments, m.start, m.end, cfg.context_seconds) for m in kept},
        excluded_chapters=[c.title for c in excluded],
        backend=backend,
    )


def tidy_topics(topics: list, t: Transcript) -> list:
    """Topics in time order, inside the episode, each ending where the next starts (no gaps, no overlaps)."""
    if not topics:
        return []
    last = max((s.end for s in t.segments), default=0.0)
    ts = sorted(topics, key=lambda x: x.start)
    out = []
    for i, x in enumerate(ts):
        start = 0.0 if i == 0 else max(0.0, min(x.start, last))
        end = ts[i + 1].start if i + 1 < len(ts) else max(last, x.end)
        if end > start:
            out.append(x.model_copy(update={"start": round(start, 1), "end": round(end, 1)}))
    return out


def excluded_chapters(chapters: list[Chapter], patterns: list[str]) -> list[Chapter]:
    rx = [re.compile(p, re.I) for p in patterns]
    return [c for c in chapters if any(r.fullmatch(c.title.strip()) for r in rx)]


OWNER_NOTES = "owner_notes.txt"  # the owner's instructions from the app (after reading the brief); stages 03 and 05


def owner_notes(run_dir: Path) -> str:
    f = run_dir / OWNER_NOTES
    return f.read_text(encoding="utf-8").strip() if f.exists() else ""


def notes_block(notes: str) -> str:
    return notes if notes else "(none)"


def prompt_variables(t: Transcript, config: Config, excluded: list[Chapter], notes: str = "") -> dict:
    s = config.select
    return {
        "title": t.source.title,
        "channel": t.source.channel,
        "excluded_chapters": ", ".join(f'"{c.title}" ({fmt_ts(c.start)}-{fmt_ts(c.end)})' for c in excluded) or "none",
        "owner_notes": notes_block(notes),
        "candidates": s.candidates,
        "shorts_per_video": s.shorts_per_video,
        "selection_rule": (
            f"Decide how many shorts this episode deserves: between 1 and {s.shorts_per_video}. Pick ONE moment for each "
            "topic whose idea is strong enough to carry its own short (the best moment of that topic), and nothing else: "
            "a weak or repetitive extra short is worse than one fewer. A useful, practical idea counts as much as a "
            "dramatic story."
            if s.auto_count
            else f"Pick the best {s.shorts_per_video} moments for shorts."
        ),
        "min_seconds": s.min_seconds,
        "max_seconds": s.max_seconds,
        "min_words": round(s.min_seconds * WORDS_PER_SECOND),
        "max_words": round(s.max_seconds * WORDS_PER_SECOND),
    }


LEVEL = {
    "beginner": "beginners: smart people with no background in the topic. No jargon without a plain explanation; one everyday analogy.",
    "intermediate": "people who already work near the topic (analysts, developers, managers of data teams): skip the basics, "
    "go one level deeper into how it works and where it goes wrong.",
    "advanced": "practitioners: precise terms, the real mechanism, trade-offs and pitfalls; no hand-holding.",
}


def project_variables(info, config: Config) -> dict:
    if getattr(info, "kind", "project") == "lesson":
        return {
            "level": LEVEL[info.level],
            "audience": info.audience or "curious professionals scrolling short videos who want to understand tech, AI and data",
            "candidates": "2-4",  # one topic has a few angles
            "selection_rule": (
                "Pick ONE angle (the clearest full explanation of the topic) unless the owner's instructions ask for more; "
                f"never more than {config.select.shorts_per_video}."
            ),
            "perspective_rule": "a friendly teacher talking straight to the viewer (\"you\").",
        }
    return {
        "perspective_rule": PERSPECTIVE[info.perspective],
        "audience": info.audience or "professionals on LinkedIn who might want to build something similar",
        "candidates": "2-5",  # one project has a few angles, not a podcast's 15-25 moments
        "selection_rule": (
            "Pick ONE angle (normally the full recap) unless the owner's instructions ask for more; never more than "
            f"{config.select.shorts_per_video}."
        ),
    }


def project_input(t: Transcript) -> str:
    from pipeline import project

    sources = list(dict.fromkeys(s.speaker for s in t.segments))
    return (f"PROJECT: {t.source.title}\nSOURCES ({len(sources)}): " + "; ".join(sources) + f"\nPARAGRAPHS: {len(t.segments)}\n\n"
            "DOCUMENTS:\n" + project.document_lines(t) + "\n")  # fmt: skip


def build_input(t: Transcript, excluded: list[Chapter]) -> str:
    skip = {c.title for c in excluded}
    chapters = "\n".join(
        f"- [{fmt_ts(c.start)} | {c.start:.0f}-{c.end:.0f}] {c.title}" + ("  (EXCLUDED)" if c.title in skip else "")
        for c in t.source.chapters
    ) or "(no chapters)"
    lines = "\n".join(f"[{fmt_ts(s.start)} | {s.start:.0f}] {s.speaker}: {s.text}" for s in t.segments)
    return (
        f"EPISODE: {t.source.title}\nCHANNEL: {t.source.channel}\nDURATION: {fmt_ts(t.source.duration_s)} "
        f"({t.source.duration_s:.0f} s)\n\nCHAPTERS:\n{chapters}\n\nTRANSCRIPT:\n{lines}\n"
    )


# ---------------------------------------------------------------- validation


def _norm_tokens(text: str) -> list[str]:
    return re.sub(r"[^a-z0-9']+", " ", text.lower().replace("’", "'")).split()


def _range_tokens(segments: list[Segment], start: float, end: float) -> list[str]:
    toks: list[str] = []
    for s in segments:
        if s.end < start or s.start > end:
            continue
        if s.words:
            toks += [tok for w in s.words if start <= w.start <= end for tok in _norm_tokens(w.word)]
        else:
            toks += _norm_tokens(s.text)
    return toks


def quote_match(quote: str, segments: list[Segment], start: float, end: float) -> float:
    """Best fuzzy ratio (0-1) between the quote and any same-length run of transcript words in the range."""
    q = _norm_tokens(quote)
    if not q:
        return 0.0
    r = _range_tokens(segments, start - QUOTE_PAD_S, end + QUOTE_PAD_S)
    if not r:
        return 0.0
    n = len(q)
    best = 0.0
    for size in {max(1, n - 2), n, n + 2}:
        for i in range(0, max(1, len(r) - size + 1)):
            sm = SequenceMatcher(None, q, r[i : i + size], autojunk=False)
            if sm.real_quick_ratio() <= best or sm.quick_ratio() <= best:
                continue
            best = max(best, sm.ratio())
            if best == 1.0:
                return best
    return best


def _overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def validate_moments(
    moments: list[Moment], t: Transcript, excluded: list[Chapter], min_match: float
) -> tuple[list[Moment], list[DroppedMoment]]:
    kept: list[Moment] = []
    dropped: list[DroppedMoment] = []
    seen: set[str] = set()
    duration = t.source.duration_s
    for m in moments:
        reason = None
        if m.id in seen:
            reason = "duplicate id"
        elif not (0 <= m.start < m.end <= duration + 1):
            reason = f"times {m.start:.0f}-{m.end:.0f} are not inside the episode (0-{duration:.0f})"
        else:
            in_excluded = sum(_overlap(m.start, m.end, c.start, c.end) for c in excluded)
            if in_excluded > 0.5 * (m.end - m.start):
                reason = "inside an excluded chapter (" + ", ".join(c.title for c in excluded if _overlap(m.start, m.end, c.start, c.end)) + ")"
            else:
                score = quote_match(m.quote_verbatim, t.segments, m.start, m.end)
                if score < min_match:
                    reason = f"quote not found in the transcript near {fmt_ts(m.start)} (best match {score:.0%} < {min_match:.0%})"
        seen.add(m.id)
        if reason:
            dropped.append(DroppedMoment(moment=m, reason=reason))
        else:
            kept.append(m)
    return kept, dropped


def context_lines(segments: list[Segment], start: float, end: float, pad: float) -> str:
    return "\n".join(
        f"[{fmt_ts(s.start)}] {s.speaker}: {s.text}" for s in segments if s.end >= start - pad and s.start <= end + pad
    )
