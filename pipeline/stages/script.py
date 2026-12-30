"""Stage 05 script: selection.json -> scripts.json.

All scripts for an episode come from ONE Claude call (so hooks don't repeat each other). Each
script is then linted against the hard rules (pipeline/scriptlint.py); scripts that break them are sent
back once (script.repair_rounds) with the exact problems. Whatever is still wrong after that is kept
in scripts.json `lint` and shown in the review report.

--only s02 rewrites just that short and keeps the others (their hooks are passed in to avoid repeats).
"""

from __future__ import annotations

import json
import re
from collections import Counter

from pipeline import PROMPTS_DIR, llm
from pipeline import hooks as hook_lib
from pipeline.config import Config
from pipeline.errors import ErrorCode, PipelineError
from pipeline.runner import StageContext, read_model

from pipeline.schemas import Script, ScriptDraft, ScriptLint, Scripts, ScriptsLLMOutput, SelectedShort, Selection, Theme
from pipeline.scriptlint import lint_script
from pipeline.theme import MOTIFS, nearest_preset, preset_themes, validate_family, validate_theme, write_theme
from pipeline.stages.analyze import owner_notes
from pipeline.stages.transcribe import fmt_ts

PROMPT = "script.md"
PROJECT_PROMPT = "project_script.md"  # a LinkedIn project short (pipeline/project.py)
LESSON_PROMPT = "lesson_script.md"  # an educational short (project kind "lesson")
NEWS_PROMPT = "news_script.md"  # OWNER 2026-12-07: a news short (a lesson made from news articles)


def run(ctx: StageContext) -> Scripts:
    sel = ctx.read_input(Selection)
    cfg = ctx.config
    targets = [s for s in sel.shorts if ctx.wants(s.short_id)]
    if not targets:
        raise PipelineError(ErrorCode.INVALID_RECORD, f"--only {ctx.only}: no such short in selection.json", stage=ctx.stage.label)
    previous: dict = {}
    prev_themes: dict = {}
    prev_source: dict = {}
    if ctx.only and ctx.output_path.exists():
        old = read_model(ctx.output_path, Scripts, stage=ctx.stage.label)
        previous = {s.short_id: s for s in old.scripts}
        prev_lint, prev_themes, prev_source = old.lint, old.themes, old.theme_source
    else:
        prev_lint = {}
    other_hooks = [s.hook for sid, s in previous.items() if sid not in {t.short_id for t in targets}]

    by_id = {s.short_id: s for s in targets}
    out = _call(ctx, targets, other_hooks, repair=None)
    ideas: dict[str, list[dict]] = {}
    scripts = {s.short_id: s for s in _split_hooks(out, ideas)}
    _check_ids(ctx, by_id, scripts)

    design = theme_mode_auto(cfg)
    other_themes = {sid: t for sid, t in prev_themes.items() if sid not in scripts}

    def problems_for() -> dict[str, list[str]]:
        """Script lint errors + theme problems (auto mode), per short."""
        out = {sid: list(lints[sid].errors) for sid in scripts}
        if design:
            for sid, p in theme_problems(scripts, by_id, other_themes).items():
                out[sid] += p
        return out

    doc = is_project(sel)
    lints = {sid: lint_script(s, cfg, by_id[sid].context_text, doc) for sid, s in scripts.items()}
    rounds = max(cfg.script.repair_rounds, cfg.theme.regenerate_attempts if design else 0)
    for round_no in range(1, rounds + 1):
        probs = problems_for()
        bad = [sid for sid, p in probs.items() if p]
        if not bad:
            break
        for sid in bad:
            ctx.log.info("repair round %d: %s: %s", round_no, sid, "; ".join(probs[sid]))
        repair = {sid: {"draft": scripts[sid].model_dump(), "problems": probs[sid]} for sid in bad}
        fixed = _call(ctx, [by_id[sid] for sid in bad], other_hooks + [scripts[s].hook for s in scripts if s not in bad], repair=repair)
        fixed_ideas: dict[str, list[dict]] = {}
        for s in _split_hooks(fixed, fixed_ideas):
            if s.short_id in bad:
                old_s, old_lint = scripts[s.short_id], lints[s.short_id]
                scripts[s.short_id], lints[s.short_id] = s, lint_script(s, cfg, by_id[s.short_id].context_text, doc)
                if len(problems_for()[s.short_id]) > len(probs[s.short_id]):  # never trade a draft for a worse one
                    scripts[s.short_id], lints[s.short_id] = old_s, old_lint
                elif s.short_id in fixed_ideas:
                    ideas[s.short_id] = fixed_ideas[s.short_id]

    themes, sources = choose_themes(ctx, scripts, by_id, other_themes, sel.source.video_id)
    tdir = ctx.run_dir / "themes"
    for sid, t in themes.items():
        write_theme(t, tdir / f"{sid}.json")
        ctx.log.info("%s: theme %s (%s): %s, %s, %s, %s / %s", sid, t.name, sources[sid], ", ".join(t.mood), t.texture.kind, t.motif,
                     t.typography.display, t.typography.body)  # fmt: skip

    for sid, lint in lints.items():
        level = ctx.log.warning if lint.errors else ctx.log.info
        level("%s: %d words (~%.0fs), longest sentence %d, overlap %.0f%%%s", sid, lint.word_count, lint.seconds_est,
              lint.longest_sentence, lint.overlap * 100, ("; STILL BROKEN: " + "; ".join(lint.errors)) if lint.errors else "")  # fmt: skip

    if spoken_outro(cfg) and not doc:
        from pipeline.stage3d import with_outro

        scripts = {sid: with_outro(s) for sid, s in scripts.items()}
    hook_lib.save(ctx.run_dir, {sid: _with_main(ideas.get(sid, []), s) for sid, s in scripts.items() if ideas.get(sid)})
    merged = {**previous, **scripts}
    order = [s.short_id for s in sel.shorts if s.short_id in merged]
    all_lint = {**prev_lint, **{sid: ScriptLint(**vars(lint)) for sid, lint in lints.items()}}
    backend = next((c.backend for c in reversed(llm.call_log.get() or []) if c.ok), cfg.llm.script_engine)
    all_themes = {**prev_themes, **themes}
    all_sources = {**prev_source, **sources}
    return Scripts(
        source=sel.source, scripts=[merged[i] for i in order], lint={i: all_lint[i] for i in order if i in all_lint},
        themes={i: all_themes[i] for i in order if i in all_themes}, theme_source={i: all_sources[i] for i in order if i in all_sources},
        backend=backend,
    )  # fmt: skip


# ---------------------------------------------------------------- themes


def theme_mode_auto(cfg: Config) -> bool:
    return cfg.video.template == "collage" and cfg.theme.mode == "auto"


def _topic(sh: SelectedShort, s: Script) -> str:
    return f"{s.title}. {sh.moment.topic}. {sh.moment.claim}"


def theme_problems(scripts: dict[str, Script], by_id: dict[str, SelectedShort], others: dict[str, Theme]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {sid: [] for sid in scripts}
    for sid, s in scripts.items():
        if s.theme is None:
            out[sid].append("theme is missing: design this short's theme")
        else:
            out[sid] += [f"theme: {e}" for e in validate_theme(s.theme, _topic(by_id[sid], s))]
    fam = {sid: s.theme for sid, s in scripts.items() if s.theme} | others
    for e in validate_family(fam):
        for sid in scripts:
            if re.search(rf"\b{sid}\b", e) or "should share" in e:
                out[sid].append(f"theme family: {e}")
    return out


def choose_themes(ctx: StageContext, scripts: dict[str, Script], by_id: dict[str, SelectedShort], others: dict[str, Theme],
                  video_id: str) -> tuple[dict[str, Theme], dict[str, str]]:  # fmt: skip
    """The theme each short renders with. Generated themes that still fail after regeneration fall back to the
    nearest preset; family rules (shared texture/fonts, distinct motifs) are then enforced deterministically."""
    cfg = ctx.config
    ids = list(scripts)
    if cfg.video.template != "collage":
        return {}, {}
    if cfg.theme.mode != "auto":
        themes = preset_themes(cfg.theme.mode, ids, seed=video_id)
        return themes, {sid: f"preset:{t.name}" for sid, t in themes.items()}
    themes: dict[str, Theme] = {}
    sources: dict[str, str] = {}
    for sid, s in scripts.items():
        t = s.theme
        errs = validate_theme(t, _topic(by_id[sid], s)) if t else ["missing"]
        if t and not errs:
            themes[sid], sources[sid] = t, "generated"
        else:
            fb = nearest_preset(t)
            ctx.log.warning("%s: generated theme still fails (%s); using preset %s", sid, "; ".join(errs[:3]), fb.name)
            themes[sid], sources[sid] = fb, f"fallback:{fb.name}"
    # family: one texture kind and one display/body pairing for the episode (the most common), distinct motifs
    fam = {**others, **themes}
    tex = Counter(t.texture.kind for t in fam.values()).most_common(1)[0][0]
    typo = Counter((t.typography.display, t.typography.body) for t in fam.values()).most_common(1)[0][0]
    used = {t.motif for sid, t in others.items()}
    for sid in ids:
        t = themes[sid]
        upd: dict = {}
        if t.texture.kind != tex:
            upd["texture"] = t.texture.model_copy(update={"kind": tex})
        if (t.typography.display, t.typography.body) != typo:
            upd["typography"] = t.typography.model_copy(update={"display": typo[0], "body": typo[1]})
        motif = t.motif
        if motif in used:
            motif = next((m for m in MOTIFS if m not in used), motif)
            upd["motif"] = motif
        used.add(motif)
        if upd:
            themes[sid] = t.model_copy(update=upd)
            ctx.log.info("%s: theme adjusted to fit the episode family: %s", sid, ", ".join(upd))
            if sources[sid] == "generated":
                sources[sid] = "generated+family-fix"
    for e in validate_family({**others, **themes}):
        ctx.log.warning("theme family: %s", e)
    return themes, sources


def _check_ids(ctx: StageContext, wanted: dict, got: dict) -> None:
    missing = sorted(set(wanted) - set(got))
    if missing:
        raise PipelineError(ErrorCode.LLM_INVALID_OUTPUT, f"the LLM returned no script for {missing}", stage=ctx.stage.label)
    for extra in sorted(set(got) - set(wanted)):
        ctx.log.warning("ignoring unexpected script %s", extra)
        got.pop(extra)


def _call(ctx: StageContext, shorts: list[SelectedShort], other_hooks: list[str], *, repair: dict | None) -> ScriptsLLMOutput:
    sel = ctx.read_input(Selection)
    doc = is_project(sel)
    variables = prompt_variables(ctx.config, sel, other_hooks, owner_notes(ctx.run_dir))
    lesson = news = False
    if doc:
        from pipeline import project
        from pipeline.stages.analyze import project_variables

        info = project.load_info(ctx.run_dir)
        lesson, news = info.kind == "lesson", info.news
        variables |= project_variables(info, ctx.config)
    return llm.complete(
        NEWS_PROMPT if news else LESSON_PROMPT if lesson else PROJECT_PROMPT if doc else PROMPT,
        build_input(shorts, repair, project=doc, lesson=lesson, news=news),
        ScriptsLLMOutput,
        engine=ctx.config.llm.script_engine,
        config=ctx.config,
        variables=variables,
    )


def _split_hooks(out: ScriptsLLMOutput, ideas: dict[str, list[dict]]) -> list[Script]:
    """The LLM's drafts as plain Scripts; their five hooks go into `ideas` (short_id -> [{text, formula}])."""
    done = []
    for d in out.scripts:
        if isinstance(d, ScriptDraft):
            others = [h.text for h in d.hooks if h.text.strip() != d.hook.strip()]
            if d.hooks:
                ideas[d.short_id] = [h.model_dump() for h in d.hooks]
            d = Script(**{k: getattr(d, k) for k in Script.model_fields} | {"hook_options": (others or d.hook_options)[:3]})
        done.append(d)
    return done


def _with_main(ideas: list[dict], s: Script) -> list[dict]:
    """The script's own hook is always one of the five (a repair may have changed its wording)."""
    if any(i["text"].strip() == s.hook.strip() for i in ideas):
        return ideas[: hook_lib.COUNT]
    return [{"text": s.hook, "formula": ""}, *ideas][: hook_lib.COUNT]


def is_project(sel: Selection) -> bool:
    from pipeline import project

    return project.is_project_url(sel.source.url)


def spoken_outro(cfg: Config) -> bool:
    """3D stage shorts open and end properly (OWNER 2026-12-30): stage3d.OPENING_RULE + the spoken follow line."""
    return cfg.video.template == "studio" and cfg.studio.motion == "stage3d"


def visuals_text(cfg: Config) -> str:
    if cfg.video.template != "collage":
        from pipeline.stage3d import OPENING_RULE

        return (PROMPTS_DIR / "visuals_kinetic.md").read_text(encoding="utf-8") + (OPENING_RULE if spoken_outro(cfg) else "")
    theme = (PROMPTS_DIR / "theme_design.md").read_text(encoding="utf-8").strip() if theme_mode_auto(cfg) else (
        "null. The look comes from a preset; still pick `transition`s from: crack, torn, brush, ink, fold, focus, grow.")
    return (PROMPTS_DIR / "visuals_collage.md").read_text(encoding="utf-8").replace("{{theme_instructions}}", theme)


def prompt_variables(cfg: Config, sel: Selection, other_hooks: list[str], notes: str = "") -> dict:
    sc, s = cfg.script, cfg.select
    hooks = ""
    if other_hooks:
        hooks = "\nOther shorts from this episode already use these hooks; do not echo them:\n" + "\n".join(f"- {h}" for h in other_hooks) + "\n"
    return {
        "title": sel.source.title,
        "channel": sel.source.channel,
        "other_hooks": hooks,
        "owner_notes": notes or "(none)",
        "max_sentence_words": sc.max_sentence_words,
        "min_words": round(s.min_seconds * sc.words_per_second),
        "max_words": round(s.max_seconds * sc.words_per_second),
        "min_seconds": s.min_seconds,
        "max_seconds": s.max_seconds,
        "banned_phrases": ", ".join(f'"{p}"' for p in sc.banned_phrases),
        "max_quote_words": sc.max_quote_words,
        "visuals": visuals_text(cfg),
        "hook_guide": hook_lib.guide(),
    }


def build_input(shorts: list[SelectedShort], repair: dict | None = None, project: bool = False, lesson: bool = False, news: bool = False) -> str:
    parts = []
    if repair:
        parts.append(
            "REVISION. Your previous drafts below broke the hard rules. Rewrite ONLY these shorts, fixing every "
            "listed problem and keeping what was good. Return all of them."
        )
    parts.append(f"Write {len(shorts)} script(s).")
    for s in shorts:
        m = s.moment
        block = [
            f"\n=== {s.short_id} ===",
            f"ANGLE: {s.angle}",
            f"TOPIC: {m.topic}",
            f"CLAIM: {m.claim}",
            f"WHY IT MATTERS: {m.why_it_matters}",
            f"BEST LINE ({m.speaker}): \"{m.quote_verbatim}\"",
            f"SOURCE: paragraphs {m.start:.0f}-{m.end:.0f} of the documents" if project else f"SOURCE: {fmt_ts(m.start)}-{fmt_ts(m.end)} in the episode",
            f"WHY PICKED: {s.reason}",
            "THE NEWS ARTICLES (and the owner's video prompt):" if news else "THE LESSON NOTES (and the owner's material):" if lesson else "THE PROJECT'S DOCUMENTS:" if project else "TRANSCRIPT AROUND THE MOMENT:",
            s.context_text,
        ]
        if repair and s.short_id in repair:
            r = repair[s.short_id]
            block += ["YOUR DRAFT:", json.dumps(r["draft"], ensure_ascii=False), "PROBLEMS TO FIX:", *[f"- {p}" for p in r["problems"]]]
        parts.append("\n".join(block))
    return "\n".join(parts) + "\n"
