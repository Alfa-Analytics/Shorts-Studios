"""Stage 04 select: analysis.json -> selection.json.

With Claude, stage 03 already returned the picks; here they are checked:
  - the moment must still exist (it may have been dropped by stage 03's quote check)
  - no moment twice, no topic twice
Any gap is filled from the remaining moments by score:
  score = sum(weights * normalised fields) - same_topic_penalty for each already-picked similar topic.
"""

from __future__ import annotations

import re

from pipeline.config import SelectCfg
from pipeline.errors import ErrorCode, PipelineError
from pipeline.runner import StageContext
from pipeline.schemas import Analysis, Moment, SelectedShort, Selection

_STOP = {"the", "a", "an", "of", "in", "on", "and", "to", "for", "is", "why", "how", "what", "s"}


def run(ctx: StageContext) -> Selection:
    a = ctx.read_input(Analysis)
    cfg = ctx.config.select
    if not a.moments:
        raise PipelineError(ErrorCode.INVALID_RECORD, "analysis.json has no usable moments", stage=ctx.stage.label)
    by_id = {m.id: m for m in a.moments}
    picks: list[tuple[Moment, str, str]] = []

    for p in a.selection or []:
        m = by_id.get(p.moment_id)
        if m is None:
            ctx.log.warning("pick %s skipped: moment was dropped in stage 03 or does not exist", p.moment_id)
        elif any(m.id == x.id for x, _, _ in picks):
            ctx.log.warning("pick %s skipped: picked twice", p.moment_id)
        elif any(same_topic(m.topic, x.topic) for x, _, _ in picks):
            ctx.log.warning("pick %s skipped: same topic as an earlier pick (%r)", p.moment_id, m.topic)
        else:
            picks.append((m, p.angle, p.reason))
        if len(picks) == cfg.shorts_per_video:
            break

    # the producer's own choices (select.extra_moments) take the next free slots, before any fill by score
    for mid in cfg.extra_moments:
        m = by_id.get(mid)
        if len(picks) >= cfg.shorts_per_video:
            break
        if m is None:
            ctx.log.warning("extra moment %s skipped: not in analysis.json", mid)
        elif any(m.id == x.id for x, _, _ in picks):
            continue
        else:
            ctx.log.info("slot %d: %s chosen by the producer", len(picks) + 1, m.id)
            picks.append((m, m.angle, "chosen by the producer (select.extra_moments)"))

    target = (len(picks) or 1) if cfg.auto_count else cfg.shorts_per_video  # auto: Claude's number of picks, never padded
    while len(picks) < target:
        chosen = [x for x, _, _ in picks]
        rest = [m for m in a.moments if m not in chosen]
        if not rest:
            ctx.log.warning("only %d usable moments; wanted %d", len(picks), cfg.shorts_per_video)
            break
        best = max(rest, key=lambda m: score(m, cfg, chosen))
        ctx.log.info("filled slot %d with %s by score %.2f", len(picks) + 1, best.id, score(best, cfg, chosen))
        picks.append((best, best.angle, f"filled by score ({score(best, cfg, chosen):.2f}); not in the LLM's picks"))

    shorts = [
        SelectedShort(
            short_id=f"s{i:02d}",
            moment=m,
            angle=angle,
            reason=reason,
            score=round(score(m, cfg, []), 2),
            context_text=a.contexts.get(m.id, ""),
        )
        for i, (m, angle, reason) in enumerate(picks, start=1)
    ]
    for s in shorts:
        ctx.log.info("%s <- %s [%s] %s", s.short_id, s.moment.id, s.angle, s.moment.topic)
    return Selection(source=a.source, shorts=shorts)


def _topic_words(topic: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", topic.lower()) if w not in _STOP}


def same_topic(a: str, b: str) -> bool:
    wa, wb = _topic_words(a), _topic_words(b)
    if not wa or not wb:
        return a.strip().lower() == b.strip().lower()
    return len(wa & wb) / len(wa | wb) >= 0.5


def score(m: Moment, cfg: SelectCfg, already: list[Moment]) -> float:
    w = cfg.weights
    base = (
        w.get("hook_potential", 0) * m.hook_potential
        + w.get("emotional_intensity", 0) * m.emotional_intensity
        + w.get("standalone", 0) * (10 if m.standalone else 3)
    )
    return base - cfg.same_topic_penalty * sum(same_topic(m.topic, x.topic) for x in already)
