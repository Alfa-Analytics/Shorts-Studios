"""Writing that sounds like a person (OWNER 2026-12-30: "for the videos linkedin posts and everything i told u for the
hooks and shorts you can use this ... humanizer github repo"): github.com/blader/humanizer v5.0.2 (MIT, kept with its
licence in assets/humanizer/, also a project skill: /humanizer). prompts/humanize_guide.md is our short version of it plus the
owner's workflow (draft, humanize, check every fact, final text only).

The guide stands word for word inside every prompt that writes for viewers, between two marker lines, so a server that is
already running picks it up without a restart. After editing the guide: python -m pipeline.humanize
"""

from __future__ import annotations

import re
from pathlib import Path

PROMPTS_DIR = Path(__file__).parent / "prompts"
PROMPTS = ("script.md", "lesson_script.md", "news_script.md", "project_script.md", "news_scripts.md", "social_posts.md",
           "reddit_studio.md", "self_plan.md")  # fmt: skip
START, END = "<!-- humanize_guide: start (edit humanize_guide.md, then: python -m pipeline.humanize) -->", "<!-- humanize_guide: end -->"
# the few tells that are never right in our texts; the rest needs judgement and stays with the model
TELLS = {
    r"\bnot (?:just|only|merely) [^.?!]{2,60}[.,;—–-]+ ?(?:it|this|that|they)(?:'s|’s| is|'re|’re| are)\b": "\"not just X, it's Y\"",
    r"\blet that sink in\b": "\"let that sink in\"",
    r"\bhere(?:'s|’s| is) the (?:thing|kicker)\b": "\"here's the thing\"",
    r"\b(?:thrilled|excited) to (?:announce|share|unveil)\b": "\"thrilled to announce\"",
    r"\b(?:delve[sd]?|delving|tapestry|(?:a|is a|enduring) testament to|ever-evolving|in today's fast-paced)\b": "a stock AI word",
}


def guide() -> str:
    return (PROMPTS_DIR / "humanize_guide.md").read_text(encoding="utf-8").strip()


def block() -> str:
    return f"{START}\n{guide()}\n{END}"


def tells(text: str) -> list[str]:
    """What still sounds machine-written, as problems for the repair call."""
    out = []
    for pat, what in TELLS.items():
        m = re.search(pat, text or "", re.I)
        if m:
            out.append(f"sounds machine-written ({what}): {m.group(0)!r}; say it plainly")
    n = len(re.findall(r"\s[—–]\s|\w—\w", text or ""))
    if n > 1:
        out.append(f"{n} dashes used as connectors; use commas, full stops or words")
    return out


def sync() -> list[str]:
    """Put the current guide into every prompt (at its end the first time). -> the files changed."""
    done = []
    for name in PROMPTS:
        f = PROMPTS_DIR / name
        raw = f.read_bytes().decode("utf-8")
        nl = "\r\n" if "\r\n" in raw else "\n"
        old = raw.replace("\r\n", "\n")
        if START in old:
            new = old[: old.index(START)] + block() + old[old.index(END) + len(END) :]
        else:
            new = old.rstrip() + "\n\n" + block() + "\n"
        if new != old:
            f.write_bytes(new.replace("\n", nl).encode("utf-8"))
            done.append(name)
    return done


if __name__ == "__main__":
    print("updated:", ", ".join(sync()) or "nothing (already current)")
