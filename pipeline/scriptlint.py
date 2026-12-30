"""Hard-rule checks for spoken scripts (stage 05 repair loop and the review report)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from pipeline import humanize
from pipeline.config import Config
from pipeline.schemas import Script

_SENT_END = re.compile(r"(?:(?<=[.!?])|(?<=[.!?][\"'”’)]))\s+")
_QUOTED = re.compile(r"[\"“]([^\"”]+)[\"”]")


def spoken_parts(s: Script) -> list[str]:
    return [s.hook, *s.body, s.payoff, *([s.cta] if s.cta else [])]


def spoken_text(s: Script) -> str:
    return " ".join(p.strip() for p in spoken_parts(s))


def sentences(text: str) -> list[str]:
    return [x.strip() for x in _SENT_END.split(text.strip()) if x.strip()]


def words(text: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9']+(?:[-.][A-Za-z0-9']+)*", text)


def _tokens(text: str) -> list[str]:
    return re.sub(r"[^a-z0-9']+", " ", text.lower().replace("’", "'")).split()


def ngram_overlap(script_text: str, source_text: str, n: int = 5) -> float:
    """Share of the script's n-word runs that also appear in the source."""
    st = _tokens(script_text)
    grams = [tuple(st[i : i + n]) for i in range(len(st) - n + 1)]
    if not grams:
        return 0.0
    src = _tokens(source_text)
    src_grams = {tuple(src[i : i + n]) for i in range(len(src) - n + 1)}
    return sum(g in src_grams for g in grams) / len(grams)


@dataclass
class Lint:
    word_count: int
    seconds_est: float
    longest_sentence: int
    overlap: float
    errors: list[str] = field(default_factory=list)  # hard rules: trigger a repair
    warnings: list[str] = field(default_factory=list)


def lint_script(s: Script, cfg: Config, source_text: str, project: bool = False) -> Lint:
    """project: a LinkedIn project short told from the owner's own documents. Reusing their wording is fine there (no
    originality limit), but every number spoken must be in the documents."""
    sc, sel = cfg.script, cfg.select
    text = spoken_text(s)
    wc = len(words(text))
    sents = sentences(text)
    lens = [len(words(x)) for x in sents]
    # the allowed verbatim line is excluded from the originality check
    quoted = [q for q in _QUOTED.findall(text) if len(words(q)) >= 4]
    own = _QUOTED.sub(" ", text) if quoted else text
    lint = Lint(
        word_count=wc,
        seconds_est=round(wc / sc.words_per_second, 1),
        longest_sentence=max(lens, default=0),
        overlap=round(ngram_overlap(own, source_text), 3),
    )
    lo, hi = round(sel.min_seconds * sc.words_per_second), round(sel.max_seconds * sc.words_per_second)
    if not lo <= wc <= hi:
        lint.errors.append(f"{wc} words; must be {lo}-{hi} ({sel.min_seconds}-{sel.max_seconds} s spoken)")
    for x, n in zip(sents, lens):
        if n > sc.max_sentence_words:
            lint.errors.append(f"sentence has {n} words (max {sc.max_sentence_words}): {x!r}")
    if len(sentences(s.hook)) > 2:
        lint.errors.append("hook has more than 2 sentences")
    low = text.lower()
    for p in sc.banned_phrases:
        if p.lower() in low:
            lint.errors.append(f"banned phrase {p!r}")
    lint.errors += humanize.tells(text) + [f"caption: {p}" for p in humanize.tells(s.caption)]  # OWNER 2026-12-30: blader/humanizer
    if re.search(r"^\s*([-*•]|\d+[.)])\s", "\n".join(spoken_parts(s)), re.M):
        lint.errors.append("bullet-point formatting in spoken text")
    if len(quoted) > 1:
        lint.errors.append(f"{len(quoted)} quoted lines; at most one verbatim quote is allowed")
    if s.verbatim_quote:
        q = s.verbatim_quote.text
        if len(words(q)) > sc.max_quote_words:
            lint.errors.append(f"verbatim quote has {len(words(q))} words (max {sc.max_quote_words})")
        if _tokens(q) and " ".join(_tokens(q)) not in " ".join(_tokens(text)):
            lint.warnings.append("verbatim_quote text is not spoken in the script")
        if ngram_overlap(q, source_text, n=min(5, max(1, len(_tokens(q))))) < 0.8:
            lint.errors.append(f"verbatim quote is not really in the transcript: {q!r}")
    elif quoted:
        lint.warnings.append("script quotes someone but verbatim_quote is empty")
    if project:
        known = set(_numbers(source_text))
        invented = [n for n in dict.fromkeys(_numbers(text)) if n and n not in known]
        if invented:
            lint.errors.append(f"number(s) not in the project's documents: {', '.join(invented)}; use only the documents' numbers")
    elif lint.overlap > sc.max_overlap:
        lint.errors.append(f"{lint.overlap:.0%} of 5-word runs are copied from the transcript (max {sc.max_overlap:.0%}); rewrite in our own words")
    no_contractions = not re.search(r"\b\w+'(s|re|ve|ll|d|t|m)\b", text.replace("’", "'"))
    if no_contractions and wc > 40:
        lint.warnings.append("no contractions: may sound stiff when spoken")
    if cfg.video.template == "collage":
        lint.errors += lint_scenes(s)
    return lint


# ---------------------------------------------------------------- collage scenes

_BANNED_SUBJECT = re.compile(r"\b(face|faces|facial|portrait|selfie|smiling|smile|eyes|logo|logos|brand|branded|trademark|celebrity|famous|"
                             r"politician|president|text|words|letters|caption|signage)\b", re.I)
_ALLOWED_FACE = re.compile(r"\b(faceless|no face|without (a )?face|face (not visible|hidden|out of frame)|from behind|back view)\b", re.I)
_KEY = re.compile(r"^[a-z0-9]+(-[a-z0-9]+){0,5}$")
NEEDS = {"hero": (1, 2), "hand": (1, 2), "compare": (2, 2), "multiply": (1, 1), "grid": (3, 6), "diagram": (0, 3), "number": (0, 1), "quote": (0, 0)}


def _numbers(text: str) -> list[str]:
    """Whole numbers in the text, commas removed: '8,000 attacks in 1991' -> ['8000', '1991']."""
    return [n.replace(",", "").rstrip(".") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)] or [""]


def _norm(text: str) -> list[str]:
    return _tokens(text)


def lint_scenes(s: Script) -> list[str]:
    errs: list[str] = []
    if not s.metaphor:
        errs.append("no metaphor: pick ONE visual metaphor for the short")
    if not s.scenes:
        return errs + ["no scenes: plan one scene per spoken sentence"]
    sents = sentences(spoken_text(s))
    sent_toks = [_norm(x) for x in sents]
    pos = -1
    for k, sc in enumerate(s.scenes):
        head = _norm(sc.starts_at)
        match = next((i for i in range(pos + 1, len(sents)) if head and sent_toks[i][: len(head)] == head), None)
        if match is None:
            errs.append(f"scene {k + 1}: starts_at {sc.starts_at!r} is not the start of a later sentence (copy the sentence's first words exactly)")
        else:
            pos = match
        if k == 0 and match not in (0, None):
            errs.append("scene 1 must start at the first sentence of the hook")
        lo, hi = NEEDS[sc.template]
        n = len(sc.subjects)
        if not lo <= n <= hi:
            errs.append(f"scene {k + 1} ({sc.template}): needs {lo}-{hi} subjects, has {n}")
        if len(sc.label.split()) > 4 or len(sc.label) > 28:
            errs.append(f"scene {k + 1}: label {sc.label!r} is too long (max 4 words / 28 characters)")
        if sc.template == "number":
            if not sc.number or not re.search(r"\d", sc.number):
                errs.append(f"scene {k + 1}: number template needs `number` with digits")
            elif _numbers(sc.number)[0] not in _numbers(spoken_text(s)):
                errs.append(f"scene {k + 1}: number {sc.number!r} is not spoken in the script")
        if sc.template == "quote" and not s.verbatim_quote:
            errs.append(f"scene {k + 1}: quote template but the script has no verbatim_quote")
        if sc.template == "diagram" and not 2 <= len(sc.nodes) <= 5:
            errs.append(f"scene {k + 1}: diagram needs 2-5 nodes")
        for sub in sc.subjects:
            if not _KEY.match(sub.key):
                errs.append(f"scene {k + 1}: subject key {sub.key!r} must be lowercase-hyphenated (e.g. 'casino-chip-stack')")
            bad = _BANNED_SUBJECT.search(sub.prompt)
            if bad and not _ALLOWED_FACE.search(sub.prompt):
                errs.append(f"scene {k + 1}: subject {sub.key!r} prompt mentions {bad.group(0)!r}: no faces, logos, brands or text in cut-outs")
        if s.theme and sc.transition not in s.theme.transitions:
            errs.append(f"scene {k + 1}: transition {sc.transition!r} is not one of the theme's {s.theme.transitions}")
        if k >= 2 and s.scenes[k - 1].template == sc.template == s.scenes[k - 2].template:
            errs.append(f"scenes {k - 1}-{k + 1}: template {sc.template!r} three times in a row")
    covered = len(s.scenes) / max(1, len(sents))
    if covered < 0.6:
        errs.append(f"{len(s.scenes)} scenes for {len(sents)} sentences: show (almost) every sentence; merge only very short ones")
    if sum(sc.template == "quote" for sc in s.scenes) > 1:
        errs.append("more than one quote scene")
    return errs
