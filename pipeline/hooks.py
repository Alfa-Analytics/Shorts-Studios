"""Hooks: the first line of a short (OWNER 2026-12-30: "use this Jakeschincariol/youtube-agent-skill").

The 21 formulas (assets/hooks/hooks.json, unchanged) and the scorer below are adapted from
https://github.com/Jakeschincariol/youtube-agent-skill (skills/yt-script), MIT License, Copyright (c) 2026 Jake
Schincariol: the licence text is in assets/hooks/LICENSE.

Stage 05 gives Claude the formulas (`guide`) and gets 5 hooks per short; the script check shows each with its formula,
its score and what to improve. The scorer counts words. Its author measured it on 74 real hooks: it catches bad ones and
hardly tells a hit from a miss, so it is shown as a hint and never picks the hook by itself."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from pipeline import PROMPTS_DIR, ROOT

FORMULA_FILE = ROOT / "assets" / "hooks" / "hooks.json"
SIDE_FILE = "hooks.json"  # runs/<id>/hooks.json: {short_id: [{text, formula}]}
COUNT = 5

_FILLER = {"basically", "actually", "literally", "just", "really", "very", "so", "kind", "sort", "like", "guys", "hey", "welcome", "today",
           "video", "subscribe", "channel"}  # fmt: skip
_VAGUE = {"amazing", "incredible", "insane", "crazy", "huge", "massive", "game", "changer", "secret", "powerful", "ultimate", "best",
          "revolutionary", "mind", "blowing", "unbelievable"}  # fmt: skip
_CONCRETE = re.compile(r"\b(\d[\d,.]*\s?(%|k|m|x|s|m|h)?|\$\d|\d+\s?(second|minute|hour|day|week|month|year)s?)\b", re.I)
_YOU = re.compile(r"\b(you|your|you're|youre|yourself)\b", re.I)
_STAKE = re.compile(r"\b(lose|lost|wasting|waste|quit|fail|broke|cost|risk|before|stop|never|die|dying|dead)\b", re.I)
_CURIOSITY = re.compile(r"\b(why|how|what|which|until|before|but|nobody|almost|except|reason|actually)\b", re.I)

TIPS = {
    "specificity": "swap a vague word for a number, a name or a concrete thing",
    "address": 'say "you" in the first six words',
    "stakes": "say what it costs the viewer",
    "curiosity": "leave the answer out, so there is something to wait for",
    "brevity": "keep it to 9-24 words",
}


@lru_cache
def formulas() -> list[dict]:
    return json.loads(FORMULA_FILE.read_text(encoding="utf-8"))["hooks"]


def _clamp(x: float) -> int:
    return int(max(0, min(100, x)))


def _words(t: str) -> list[str]:
    return re.findall(r"[a-z0-9'%$.]+", t.lower())


def parts(text: str) -> dict[str, int]:
    t = (text or "").replace("’", "'").strip()
    w = _words(t)
    if not w:
        return dict.fromkeys(TIPS, 0)
    named = min(18, 6 * sum(1 for x in t.split()[1:] if x[:1].isupper()))
    spec = 34 + 22 * len(_CONCRETE.findall(t)) - 16 * sum(x in _VAGUE for x in w) - 5 * sum(x in _FILLER for x in w) + named
    you = 26 + 20 * len(_YOU.findall(t)) + (30 if _YOU.search(" ".join(t.split()[:6])) else 0)
    stake = 22 + 26 * len(_STAKE.findall(t)) + (14 if _CONCRETE.search(t) else 0)
    closed = re.search(r"\b(because|so that|which means)\b", t, re.I)
    cur = 24 + 17 * len(_CURIOSITY.findall(t)) + (18 if t.endswith("?") else 0) - (18 if closed else 0)
    n = len(w)
    brief = 100 if 9 <= n <= 24 else max(30, 100 - (9 - n) * 11) if n < 9 else max(10, 100 - (n - 24) * 7)
    return {"specificity": _clamp(spec), "address": _clamp(you), "stakes": _clamp(stake), "curiosity": _clamp(cur), "brevity": _clamp(brief)}


def score(text: str) -> tuple[int, str]:
    """(0-100, how to improve it): 60% the mean of the five properties, 40% the weakest one, as in the original."""
    p = parts(text)
    low = min(p, key=p.get)
    return round(0.6 * sum(p.values()) / len(p) + 0.4 * p[low]), TIPS[low]


def formula_name(fid: str) -> str:
    return next((f["name"] for f in formulas() if f["id"] == fid), "")


def guide() -> str:
    """The formulas as prompt text; {{hook_guide}} in the script prompts (prompts/hook_guide.md)."""
    rows = "\n".join(f'- `{f["id"]}` ({f["name"]}): {f["shape"]} E.g. "{f["example"]}" Careful: {f["fails_when"]}' for f in formulas())
    return (PROMPTS_DIR / "hook_guide.md").read_text(encoding="utf-8").strip().replace("{{formulas}}", rows)


def save(run_dir: Path, found: dict[str, list[dict]]) -> None:
    """Adds / replaces the hooks of these shorts in the run's side file (scripts.json keeps its shape)."""
    f = run_dir / SIDE_FILE
    data = load(run_dir) | found
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(f)


def load(run_dir: Path) -> dict[str, list[dict]]:
    try:
        d = json.loads((run_dir / SIDE_FILE).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def cards(run_dir: Path, sid: str, script: dict) -> list[dict]:
    """The choices for the script check: Claude's own hook first, then the others (an older script: its hook_options)."""
    key = lambda t: re.sub(r"\s+", " ", t or "").strip()  # noqa: E731
    named = {key(h.get("text")): h.get("formula", "") for h in load(run_dir).get(sid, [])}
    main = key(script.get("hook"))
    fresh = main in named  # the side file belongs to this script, not to an earlier one
    texts = [main, *(named if fresh else map(key, script.get("hook_options") or []))]
    out = []
    for t in dict.fromkeys(x for x in texts if x):
        s, tip = score(t)
        out.append({"text": t, "formula": formula_name(named.get(t, "")) if fresh else "", "score": s, "tip": tip})
    return out
