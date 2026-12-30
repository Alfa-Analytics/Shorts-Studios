"""The studio: per-short art direction (S1) and storyboard (S2), designed by Claude from the short's content.

  S1  art_direction(): 3 metaphor candidates (scored), the pick, and a theme.json built around it.
      Checks: theme contrast/harmony/clichés (pipeline/theme.py), episode family, metaphor not in recent history.
  S2  storyboard(): scene_graph.json, 2-5 s beats cut on the real word timings, each scene as <= 5 layers.
      Checks: coverage and timing, templates, hook in 1 s, layer rules, consistency keys, SVG syntax, no faces/logos.
Both regenerate with the problems listed (theme.regenerate_attempts) and keep the best attempt.

Outputs go to runs/<id>/studio/<short_id>/. The metaphor history (last 10) is assets/library/metaphor_history.json.
"""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from pipeline import PROMPTS_DIR, ROOT, llm
from pipeline.config import Config
from pipeline.schemas import Script, SelectedShort, Theme, WordTimings
from pipeline.schemas.studio import ArtDirection, SceneGraph
from pipeline.scriptlint import _ALLOWED_FACE, _BANNED_SUBJECT, spoken_text
from pipeline.theme import rotate_accent, validate_dynamic, validate_theme

HISTORY = ROOT / "assets" / "library" / "metaphor_history.json"
HISTORY_KEEP = 10
_KEY = re.compile(r"^[a-z0-9]+(-[a-z0-9]+){0,6}$")
_DOME = re.compile(r"\bdomed?\b|\bcupola\b|\brotunda\b", re.I)
_OFFICIAL = re.compile(r"government|parliament|capitol|congress|senate|palace|ministry|legislat|colonnade|portico|state house", re.I)
_HAND = re.compile(r"\bhands?\b", re.I)
_HOLDS = re.compile(r"\b(holding|holds|gripping|grips|offering|offers|pinching|pinches|clutching|carrying|pressing|with)\b\s+\w+", re.I)
_SVG = re.compile(r"^[MLCQAZmlcqaz0-9.,\s-]+$")


@contextmanager
def _llm_dir(path: Path):
    tok = llm.debug_dir.set(path)
    calls: list = []
    tok2 = llm.call_log.set(calls)
    try:
        yield calls
    finally:
        llm.debug_dir.reset(tok)
        llm.call_log.reset(tok2)


# ---------------------------------------------------------------- history


def recent_metaphors() -> list[str]:
    if not HISTORY.exists():
        return []
    return [h["metaphor"] for h in json.loads(HISTORY.read_text(encoding="utf-8"))][-HISTORY_KEEP:]


def remember_metaphor(name: str, video_id: str, short_id: str) -> None:
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    hist = json.loads(HISTORY.read_text(encoding="utf-8")) if HISTORY.exists() else []
    hist = [h for h in hist if not (h["video_id"] == video_id and h["short_id"] == short_id)]
    hist.append({"metaphor": name, "video_id": video_id, "short_id": short_id, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    HISTORY.write_text(json.dumps(hist[-50:], indent=1), encoding="utf-8")


def _similar(a: str, b: str) -> bool:
    wa = {w for w in re.findall(r"[a-z]+", a.lower()) if len(w) > 3}
    wb = {w for w in re.findall(r"[a-z]+", b.lower()) if len(w) > 3}
    return bool(wa and wb) and len(wa & wb) / len(wa | wb) >= 0.5


# ---------------------------------------------------------------- S1 art direction


def art_input(script: Script, sh: SelectedShort, episode_title: str) -> str:
    m = sh.moment
    return (
        f"EPISODE: {episode_title}\n\nSHORT TITLE: {script.title}\n\nVOICEOVER SCRIPT:\n{spoken_text(script)}\n\n"
        f"SOURCE MOMENT\n- claim: {m.claim}\n- why it matters: {m.why_it_matters}\n- best line ({m.speaker}): \"{m.quote_verbatim}\"\n"
        f"- angle: {sh.angle}\n- emotional intensity: {m.emotional_intensity}/10\n"
    )


def art_problems(ad: ArtDirection, topic: str, family: dict[str, Theme], recent: list[str]) -> list[str]:
    errs = [f"theme: {e}" for e in validate_theme(ad.theme, topic)]
    errs += [f"theme variety: {e}" for e in validate_dynamic(ad.theme, family)]
    chosen = ad.candidates[ad.chosen]
    for r in recent:
        if _similar(chosen.name, r):
            errs.append(f"metaphor {chosen.name!r} is too close to a recent short's metaphor {r!r}: pick or invent another")
    names = [c.name for c in ad.candidates]
    if any(_similar(names[i], names[j]) for i in range(3) for j in range(i + 1, 3)):
        errs.append("the three candidates are variations of one world: make them genuinely different")
    return errs


def images_prompt(cfg: Config) -> str:
    """The images part of the mode text: hybrid with Qwen-Image = full-screen scene photos + drawings."""
    if cfg.studio.images == "hybrid" and cfg.studio.photo_model == "qwen" and cfg.studio.motion != "stage":
        return "studio_images_scenes.md"  # the stage style has no scene photos: cut-outs + drawings (studio_images_hybrid.md)
    return f"studio_images_{cfg.studio.images}.md"


STYLE_TEXT = {
    "3d": {"picture_style": "highly detailed 3D renders in a premium animated-film style", "picture_one": "highly detailed 3D render",
           "drawing_style": "3D-shaded vector art"},
    "2d": {"picture_style": "flat 2D editorial illustrations in a modern explainer style", "picture_one": "flat 2D illustration",
           "drawing_style": "flat 2D vector art"},
}  # fmt: skip


def mode_text(cfg: Config, section: str, **fill: str) -> str:
    """One section (art | storyboard | review) of prompts/studio_<visuals>.md, with its {{placeholders}} filled."""
    import re as _re

    text = (PROMPTS_DIR / f"studio_{cfg.studio.visuals}.md").read_text(encoding="utf-8")
    text = _re.sub(r"<!--.*?-->", "", text, flags=_re.S)
    m = _re.search(rf"^## {section}\n(.*?)(?=^## |\Z)", text, flags=_re.S | _re.M)
    out = m.group(1).strip() if m else ""
    if section in ("art", "storyboard", "review") and cfg.studio.images in ("claude", "hybrid"):
        img = _re.sub(r"<!--.*?-->", "", (PROMPTS_DIR / images_prompt(cfg)).read_text(encoding="utf-8"), flags=_re.S)
        mi = _re.search(rf"^## {section}\n(.*?)(?=^## |\Z)", img, flags=_re.S | _re.M)
        out += "\n" + (mi.group(1).rstrip() if mi else "")
    if section in ("art", "storyboard", "review") and cfg.studio.motion == "stage":
        st = _re.sub(r"<!--.*?-->", "", (PROMPTS_DIR / "studio_stage.md").read_text(encoding="utf-8"), flags=_re.S)
        ms = _re.search(rf"^## {section}\n(.*?)(?=^## |\Z)", st, flags=_re.S | _re.M)
        out += "\n" + (ms.group(1).rstrip() if ms else "")
    for k, v in {**STYLE_TEXT[cfg.studio.picture_style], **fill}.items():
        out = out.replace("{{" + k + "}}", v)
    return out


def art_direction(cfg: Config, script: Script, sh: SelectedShort, episode_title: str, family: dict[str, Theme], out_dir: Path, log) -> ArtDirection:
    recent = recent_metaphors()
    theme_txt = (PROMPTS_DIR / "theme_design.md").read_text(encoding="utf-8").strip()
    colors = cfg.theme.colors_for(script.short_id)
    if colors:  # the producer's colour request wins over variety between the episode's shorts
        family = {}
        theme_txt += (f"\n  COLOUR REQUEST FROM THE PRODUCER (must follow): build the whole palette from {colors}. The ground, "
                      "feature and line tones come from those colours (lighter and darker tints of them); the accent is the "
                      "richest, deepest or warmest shade within the same colours, never an unrelated hue. Text must still meet "
                      "the contrast rules on the ground.")  # fmt: skip
    if family:  # dynamic themes: every short of the episode must look clearly different
        used = "; ".join(f"{sid}: {t.ground} ground, accent {t.palette.accent}, display {t.typography.display}, texture {t.texture.kind}, "
                         f"motif {t.motif}" for sid, t in family.items())
        theme_txt += (f"\n  Earlier shorts of this episode already use: {used}. Make this short's theme clearly DIFFERENT from all of "
                      "them: another accent hue family (at least 35 degrees away), another display font, another motif, and "
                      "preferably another ground and texture.")  # fmt: skip
    mode = cfg.theme.mode
    bias = f"\nMood bias from the producer: lean the mood towards: {mode.split(':', 1)[1].strip()}." if mode.startswith("auto-with-bias:") else ""
    variables = {"world_task": mode_text(cfg, "art", recent_metaphors="; ".join(recent) or "none yet"),
                 "theme_instructions": "Design `theme` as JSON: " + theme_txt, "bias": bias}  # fmt: skip
    topic = f"{script.title}. {sh.moment.topic}. {sh.moment.claim}"
    base_input = art_input(script, sh, episode_title)
    best, best_errs = None, None
    user_input = base_input
    for attempt in range(cfg.studio.art_attempts):
        ad = llm.complete("art_direction.md", user_input, ArtDirection, engine=llm.engine_for(cfg, "design"), config=cfg, variables=variables)
        errs = art_problems(ad, topic, family, recent)
        chosen = ad.candidates[ad.chosen]
        if cfg.studio.visuals == "literal" and (ana := _ANALOGY.search(f"{chosen.name} {chosen.mapping}")):
            errs.append(f"the chosen world pictures the speaker's comparison ({ana.group(0)!r}), not the real subject: choose a world "
                        "built from the real things the script is about (the analogy belongs in headline text only)")
        if cfg.studio.visuals == "literal" and (prop := _PROP.search(f"{chosen.name} {chosen.mapping}")):
            errs.append(f"the chosen world shows paperwork or pictures ({prop.group(0)!r}) instead of the real things: choose a world "
                        "where the subjects themselves appear at their real scale")
        log.info("S1 %s attempt %d: chose %r (%d problems)", script.short_id, attempt + 1, ad.candidates[ad.chosen].name, len(errs))
        if best is None or len(errs) < len(best_errs):
            best, best_errs = ad, errs
        if not errs:
            break
        user_input = base_input + "\n\nYOUR PREVIOUS ART DIRECTION HAD PROBLEMS. Fix every one:\n" + "\n".join(f"- {e}" for e in errs) + \
            "\n\nPrevious reply:\n" + ad.model_dump_json()  # fmt: skip
    if any("same colour family" in e for e in best_errs):
        turned = rotate_accent(best.theme, family, topic)
        if turned is not best.theme:
            log.info("S1 %s: accent turned %s -> %s to differ from the episode's other shorts", script.short_id, best.theme.palette.accent,
                     turned.palette.accent)  # fmt: skip
            best = best.model_copy(update={"theme": turned})
            best_errs = art_problems(best, topic, family, recent)
    if best_errs:
        log.warning("S1 %s: %d problem(s) left (studio.art_attempts %d): %s", script.short_id, len(best_errs), cfg.studio.art_attempts,
                    "; ".join(best_errs))  # fmt: skip
    return best


# ---------------------------------------------------------------- S2 storyboard


def words_input(wt: WordTimings) -> str:
    lines = []
    for si, s in enumerate(wt.sentences):
        ws = [w for w in wt.words if w.sentence == si]
        lines.append(f"S{si + 1} ({s.start:.2f}-{s.end:.2f}): " + " ".join(f"[{w.start:.2f}]{w.word}" for w in ws))
    return "\n".join(lines)


def storyboard_input(ad: ArtDirection, wt: WordTimings, script: Script) -> str:
    c = ad.candidates[ad.chosen]
    t = ad.theme
    quote = f'\nVERBATIM QUOTE in the script: "{script.verbatim_quote.text}" ({script.verbatim_quote.attribution})' if script.verbatim_quote else "\nNo verbatim quote: do not use the quote template."
    return (
        f"METAPHOR: {c.name}\nMAPPING: {c.mapping}\nSCENE IDEAS FROM THE ART DIRECTOR: {'; '.join(c.scene_ideas)}\n"
        f"THEME: mood {', '.join(t.mood)}; ground {t.ground}; motif {t.motif}; photo treatment {t.photo_treatment}; "
        f"transitions {', '.join(t.transitions)}{quote}\n\nTOTAL DURATION: {wt.duration_s:.2f} s\n\nTIMED VOICEOVER:\n{words_input(wt)}\n"
    )


def _tokens(text: str) -> list[str]:
    return re.sub(r"[^a-z0-9']+", " ", text.lower().replace("’", "'")).split()


_PROP = re.compile(r"\b(miniatures?|scale[- ]models?|models? of|toys?|toy-like|figurines?|tiny .{0,20}figures|"
                   r"folders?|file folder|dossiers?|documents?|paperwork|desks?|photo ?(print|card)s?|print card|polaroids?|"
                   r"posters?|screens? showing|monitor showing|card showing|showing a (photo|picture)|picture of|photograph of)\b", re.I)


# the world of a comparison or analogy the speaker uses (games, gambling, sports): never pictured; the real subject is
# shown and the analogy lives in the headline (owner 2026-11-14: "the pictures are not relevant to the video")
_ANALOGY = re.compile(r"\b(casinos?|roulette|poker|blackjack|baccarat|gambl\w*|betting|bets?|bookies?|bookmakers?|croupiers?|"
                      r"(?:casino|poker|gambling|betting) chips?|chip stacks?|stacks? of (?:plain )?(?:casino |poker )?chips|"
                      r"gaming tables?|card tables?|felt tables?|green baize|baize|dice|playing cards?|slot machines?|chess\w*|"
                      r"checkers|board games?|football|soccer|basketball|boxing ring|race ?track)\b", re.I)


# things a full-screen render garbles (S5, s02 3D: fake numbers on every roulette felt and wheel, deformed hands)
_PHOTO_MARKED = re.compile(r"\b(roulette|betting (?:grid|layout|table|felt)|felt (?:layout|grid)|numbered|clocks?|watch face|dice|"
                           r"playing cards?|dials?|gauges?|speedometer|scoreboards?|calendars?|banknotes?|coins?|hands?|fingers?)\b", re.I)
PHOTO_BAND = (60, 445, 1020, 970)  # where a scene picture's subject sits (high in the frame): drawings and lines stay out
HEADLINE_BOX = (60, 285, 1020, 445)  # the scene's headline bar (index.html .ly-label)  # where a full-screen render's subject sits: line art stays out of it


def graph_problems(g: SceneGraph, ad: ArtDirection, wt: WordTimings, script: Script, literal: bool = False,
                   stage: bool = False) -> list[str]:
    """`stage`: the stage style (studio.motion: stage): text is an optional 1-3 word label, no scene photos, one hero
    object recurs (pipeline/stage.py)."""
    errs: list[str] = []
    sc = g.scenes
    if not sc:
        return ["no scenes"]
    if stage:
        from pipeline import stage as st

        hk = st.hero_key(sc)
        have = sum(any(ly.consistency_key == hk for ly in s.layers) for s in sc) if hk else 0
        if have < 0.7 * len(sc):
            errs.append("stage style: one hero `cutout` must recur with the same consistency_key in at least 70% of the scenes "
                        f"(now {have} of {len(sc)})")
    if abs(sc[0].start) > 0.05:
        errs.append(f"scene 1 must start at 0.0 (starts at {sc[0].start})")
    if abs(sc[-1].end - wt.duration_s) > 0.4:
        errs.append(f"the last scene must end at the total duration {wt.duration_s:.2f} (ends at {sc[-1].end})")
    for k, s in enumerate(sc):
        n = k + 1
        if s.scene != n:
            errs.append(f"scene numbers must run 1..N in order (got {s.scene} at position {n})")
        d = s.end - s.start
        if not 1.8 <= d <= 5.5:
            errs.append(f"scene {n}: lasts {d:.1f}s; beats are 2-5 s")
        if k + 1 < len(sc) and abs(s.end - sc[k + 1].start) > 0.06:
            errs.append(f"scene {n} ends at {s.end} but scene {n + 1} starts at {sc[k + 1].start}: no gaps or overlaps")
        spoken = [w for w in wt.words if s.start - 0.15 <= w.start < s.end - 0.05]
        said = set(_tokens(" ".join(w.word for w in spoken)))
        claimed = _tokens(s.voice)
        if claimed and said and len([t for t in claimed if t in said]) / len(claimed) < 0.7:
            errs.append(f"scene {n}: `voice` does not match the words actually spoken between {s.start} and {s.end}")
        if s.transition_in not in ad.theme.transitions and k > 0:
            errs.append(f"scene {n}: transition {s.transition_in!r} is not one of the theme's {ad.theme.transitions}")
        if k >= 2 and sc[k - 1].template == s.template == sc[k - 2].template:
            errs.append(f"scenes {n - 2}-{n}: template {s.template!r} three times in a row")
        if s.template == "quote" and not script.verbatim_quote:
            errs.append(f"scene {n}: quote template but the script has no verbatim quote")
        ids = [ly.id for ly in s.layers]
        if len(set(ids)) != len(ids):
            errs.append(f"scene {n}: layer ids repeat")
        texts = [ly for ly in s.layers if ly.type == "text"]
        if len(texts) > 1:
            errs.append(f"scene {n}: more than one text layer")
        if stage:
            for ly in texts:
                if not ly.text or len(ly.text.split()) > 4:
                    errs.append(f"scene {n}: stage style: text {ly.id!r} must be a short 1-3 word label (or the number)")
            if any(ly.type in ("photo", "motif") for ly in s.layers):
                errs.append(f"scene {n}: stage style: no photo or motif layers (the stage ground is drawn for you)")
            if sum(ly.type in ("cutout", "illustration", "clip") for ly in s.layers) > 3:
                errs.append(f"scene {n}: stage style: at most 3 object layers (the hero + 1-2 panels)")
            texts = []  # the headline rules below don't apply on the stage
        for ly in texts:
            if not ly.text or len(ly.text.split()) > 6:
                errs.append(f"scene {n}: text layer {ly.id!r} must be a 2-6 word headline")
        if not texts and s.template != "quote" and not stage:
            errs.append(f"scene {n}: no headline: add one `text` layer of 2-6 words that states the point of this beat "
                        "(big-number: the number with its unit), so a first-time viewer understands it")
        if sum(ly.stroke == "accent" for ly in s.layers) > 1:
            errs.append(f"scene {n}: more than one accent element")
        if sum(ly.type == "photo" for ly in s.layers) > 1:
            errs.append(f"scene {n}: more than one photo layer (one full-screen scene photo per scene)")
        for ly in s.layers:
            if literal and ly.type in ("photo", "cutout", "illustration") and ly.asset_query and (m := _ANALOGY.search(ly.asset_query)):
                errs.append(f"scene {n}: {ly.id!r} pictures the comparison ({m.group(0)!r}) instead of the real subject: show who/what "
                            "the sentence is really about and put the analogy in the headline text")
            if ly.type == "photo" and ly.asset_query and (m := _PHOTO_MARKED.search(ly.asset_query)):
                errs.append(f"scene {n}: photo {ly.id!r} shows {m.group(0)!r}, which carries numbers or markings (or is a hand) that the "
                            "3D renderer garbles: keep it out of the photo and show it as an `illustration` over the scene")
            if ly.type in ("photo", "cutout", "illustration", "clip"):
                if not ly.asset_query or not ly.consistency_key:
                    errs.append(f"scene {n}: {ly.type} {ly.id!r} needs asset_query and consistency_key")
                    continue
                if not _KEY.match(ly.consistency_key):
                    errs.append(f"scene {n}: consistency_key {ly.consistency_key!r} must be lowercase-hyphenated")
                bad = _BANNED_SUBJECT.search(ly.asset_query)
                if bad and not _ALLOWED_FACE.search(ly.asset_query):
                    errs.append(f"scene {n}: {ly.id!r} asset_query mentions {bad.group(0)!r}: no faces, people's likenesses, logos or text")
                if _DOME.search(ly.asset_query) and _OFFICIAL.search(ly.asset_query):
                    errs.append(f"scene {n}: {ly.id!r} a domed official building reads as a famous real landmark: describe an anonymous "
                                "building without a dome (e.g. a plain modern concrete block, a walled compound)")
                if literal and not (stage and ly.type == "illustration") and (prop := _PROP.search(ly.asset_query)):  # a stage panel IS a card or screen
                    errs.append(f"scene {n}: {ly.id!r} is paperwork or a picture of the thing ({prop.group(0)!r}): show the real thing "
                                "the sentence names, itself, at its real scale")
                if _HAND.search(ly.asset_query) and not _HOLDS.search(ly.asset_query):
                    errs.append(f"scene {n}: {ly.id!r} is a hand on its own: describe the hand together with the object it holds "
                                "(one cut-out, e.g. 'an anonymous hand in a plain sleeve holding ...')")
            if ly.type == "svg":
                if not ly.svg_d or not _SVG.match(ly.svg_d) or not re.match(r"^\s*[Mm]", ly.svg_d):
                    errs.append(f"scene {n}: svg {ly.id!r} needs svg_d path data starting with M (M/L/C/Q/A/Z only)")
                else:
                    nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", ly.svg_d)]
                    if any(v < -60 or v > 1980 for v in nums):
                        errs.append(f"scene {n}: svg {ly.id!r} has coordinates outside the 1080x1920 canvas")
            if ly.label and len(ly.label.split()) > 3:
                errs.append(f"scene {n}: label {ly.label!r} on {ly.id!r} must be 1-3 words")
            if ly.at is not None and not (s.start - 0.5 <= ly.at <= s.end):
                errs.append(f"scene {n}: layer {ly.id!r} `at` {ly.at} is outside the scene ({s.start}-{s.end})")
    errs += svg_overlaps(sc)
    first = sc[0]
    visible = [ly for ly in first.layers if ly.type in ("photo", "cutout", "illustration", "motif", "svg") and (ly.at is None or ly.at <= 1.0)]
    if not visible:
        errs.append("scene 1 must hook within 1 second: its main object (cutout/illustration/motif) must be on screen by 1.0 s")
    keys = [ly.consistency_key for s in sc for ly in s.layers if ly.consistency_key]
    if keys and len(set(keys)) == len(keys) and len(keys) >= 6:
        errs.append("no object ever returns: reuse recurring objects (same consistency_key, new variant) so the story feels continuous")
    return errs


def svg_overlaps(scenes) -> list[str]:
    """Line art drawn across an object reads as a mistake: flag paths whose points mostly fall on an object."""
    from pipeline.studio_render import LAYOUTS, object_boxes

    LAYOUTS_TEXT = {k: v["text"] for k, v in LAYOUTS.items()}

    errs = []
    for s in scenes:
        boxes = object_boxes(s) + ([PHOTO_BAND] if any(ly.type == "photo" for ly in s.layers) else [])
        if any(ly.type == "text" for ly in s.layers) and LAYOUTS_TEXT.get(s.template) == "label":
            boxes.append(HEADLINE_BOX)  # the headline bar: arrows drawn there were hidden behind it (S5, s02 v4)
        for ly in s.layers:
            if ly.type != "svg" or not ly.svg_d or not boxes:
                continue
            nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", ly.svg_d)]
            pts = list(zip(nums[0::2], nums[1::2]))
            if len(pts) < 2:
                continue
            inside = sum(any(x0 <= x <= x1 and y0 <= y <= y1 for x0, y0, x1, y1 in boxes) for x, y in pts)
            if inside / len(pts) > 0.4:
                errs.append(f"scene {s.scene}: svg {ly.id!r} is drawn across an object or the scene's subject; move it into the free space "
                            "(over a photo: the band y 450-590 under the headline, or the frame edges)")
    return errs


def fix_timing(g: SceneGraph, duration: float) -> SceneGraph:
    """Deterministic repair of the beat grid: scenes in order, contiguous, from 0.0 to the end of the voice. A scene
    whose start fell before the previous end (an overlap) starts at that end instead; a layer's `at` is kept inside
    the first 55% of its scene (S5 found frames half-empty when layers arrived late). Storyboard retries and the S5 review can't fix timing (S5 keeps each scene's start/end), so this runs
    on every graph."""
    scenes = sorted(g.scenes, key=lambda s: s.scene)
    out, t = [], 0.0
    for i, s in enumerate(scenes):
        end = round(duration, 3) if i == len(scenes) - 1 else max(s.end, t + 0.5)
        latest = t + (end - t) * 0.55  # every layer has landed by 55% of the beat: the composed picture holds the rest
        layers = [ly.model_copy(update={"at": round(min(max(ly.at, t), latest), 3)}) if ly.at is not None else ly for ly in s.layers]
        out.append(s.model_copy(update={"start": round(t, 3), "end": round(end, 3), "layers": layers}))
        t = end
    return g.model_copy(update={"scenes": out})


def storyboard(cfg: Config, ad: ArtDirection, wt: WordTimings, script: Script, log) -> tuple[SceneGraph, list[str]]:
    c = ad.candidates[ad.chosen]
    from pipeline.studio_render import layout_brief

    variables = {"transitions": ", ".join(ad.theme.transitions), "motif": ad.theme.motif, "metaphor": c.name, "layouts": layout_brief(),
                 "rule_one": mode_text(cfg, "storyboard", metaphor=c.name)}  # fmt: skip
    base = storyboard_input(ad, wt, script)
    best, best_errs, user_input = None, None, base
    for attempt in range(cfg.studio.storyboard_attempts):
        g = llm.complete("storyboard.md", user_input, SceneGraph, engine=llm.engine_for(cfg, "design"), config=cfg, variables=variables)
        g = fix_timing(g.model_copy(update={"short_id": script.short_id, "metaphor": c.name}), wt.duration_s)
        errs = graph_problems(g, ad, wt, script, literal=cfg.studio.visuals == "literal", stage=cfg.studio.motion == "stage")
        log.info("S2 %s attempt %d: %d scenes, %d problems", script.short_id, attempt + 1, len(g.scenes), len(errs))
        if best is None or len(errs) < len(best_errs):
            best, best_errs = g, errs
        if not errs:
            break
        user_input = base + "\n\nYOUR PREVIOUS SCENE GRAPH HAD PROBLEMS. Fix every one and return the whole graph:\n" + \
            "\n".join(f"- {e}" for e in errs) + "\n\nPrevious reply:\n" + g.model_dump_json()  # fmt: skip
    return best, best_errs


# ---------------------------------------------------------------- readable outputs


def storyboard_markdown(ad: ArtDirection, g: SceneGraph, errs: list[str]) -> str:
    out = ["# Art direction", ""]
    for i, c in enumerate(ad.candidates):
        s = c.scores
        mark = "**CHOSEN** " if i == ad.chosen else ""
        out += [f"## {mark}{i + 1}. {c.name}  (clarity {s.clarity}, visual {s.visual_potential}, fresh {s.freshness})", "",
                f"- mapping: {c.mapping}", f"- weakness: {c.weakness}", f"- scenes: {'; '.join(c.scene_ideas)}", ""]  # fmt: skip
    t = ad.theme
    out += [f"Why: {ad.why_chosen}", "", f"Theme **{t.name}**: {', '.join(t.mood)} · {t.ground} ground · {t.texture.kind} {t.texture.strength} · "
            f"{t.motif} · {t.photo_treatment} · {t.typography.display} / {t.typography.body} / {t.typography.label} · {', '.join(t.transitions)}", "",
            "# Scene graph", "", "| # | time | template | in | voice | muted reading | layers |", "|---|---|---|---|---|---|---|"]  # fmt: skip
    for s in g.scenes:
        layers = "<br>".join(
            f"{ly.id}: {ly.type}" + (f" `{ly.consistency_key}`/{ly.variant}" if ly.consistency_key else "") + (f" \"{ly.text}\"" if ly.text else "")
            + (f" ({ly.motion})" if ly.motion != "none" else "") for ly in s.layers
        )  # fmt: skip
        out.append(f"| {s.scene} | {s.start:.1f}-{s.end:.1f} | {s.template} | {s.transition_in} | {s.voice} | {s.muted_reading} | {layers} |")
    if errs:
        out += ["", "Unresolved checks:", *[f"- {e}" for e in errs]]
    return "\n".join(out) + "\n"
