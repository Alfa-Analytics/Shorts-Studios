"""Weekly news scripts (OWNER 2026-12-17).

"Make a small ~1 minute script for the top 5 topics from each category, and store them in a folder."

A standalone deliverable next to the Reddit tab's news flow (`pipeline/news.py`): it does NOT make videos. For each
domain in `reddit.DOMAINS` it reads this week's free public feeds (the same `news.fetch_all`, so "last week max" is
enforced there), then ONE model call per domain picks up to `news.per_domain` stories in that area and writes a
ready-to-record ~1 minute voiceover script for each. Every script is checked in code (numbers only from its sources,
no links, no buzzwords, no call to action: the Reddit word rules) with one repair call; a script that is still broken
is dropped. The scripts are written to `runs_app/news_scripts/<date>/` as one Markdown file each, plus an `index.json`
and a combined `all.md`.

Run it: `python -m pipeline news-scripts` (all five domains) or `--domains "AI Agents,RAG"`. Intended to be scheduled
later by an n8n trigger (owner 2026-12-17, approach C), which just runs this command.
"""

from __future__ import annotations

import json
import re
import threading
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from pydantic import Field

from pipeline import ROOT, llm
from pipeline import news
from pipeline import reddit as rr
from pipeline.schemas.common import Strict

PROMPT = "news_scripts.md"
DIR = "news_scripts"
_LOCK = threading.Lock()


class NewsScriptError(Exception):
    pass


class Script(Strict):
    title: str
    sources: list[int] = Field(min_length=1, max_length=4)
    hook: str
    script: str  # the ~1 minute spoken voiceover, hook line first


class DomainScripts(Strict):
    scripts: list[Script]


# ---------------------------------------------------------------- checks

MIN_WORDS, MAX_WORDS = 90, 220  # a one-minute spoken script is ~130-170 words; this is the hard outer band


def script_problems(s: Script, stories: list[dict]) -> list[str]:
    """Same rules as a news topic (news.topic_problems): real source numbers, no invented numbers, no links, no
    buzzwords or call to action; plus a one-minute length band."""
    by_n = {x["n"]: x for x in stories}
    where = f'script "{s.title[:50]}"'
    bad = [n for n in s.sources if n not in by_n]
    if bad:
        return [f"{where}: there is no story {', '.join(map(str, bad))}: use the numbers from the list"]
    known: set[str] = set()
    for n in s.sources:
        known |= rr._numbers(by_n[n]["title"] + " " + by_n[n]["summary"])
    probs: list[str] = []
    for field in ("title", "hook", "script"):
        text = getattr(s, field)
        extra = sorted(news._numbers(text) - known)
        if extra:
            probs.append(f"{where}, {field}: the numbers {', '.join(extra)} are not in its sources: use only the sources' numbers")
        probs += rr.text_problems(text, f"{where}, {field}")
    words = len(s.script.split())
    if words < MIN_WORDS:
        probs.append(f"{where}: the script is only {words} words; a one-minute script is about 130 to 170 words")
    elif words > MAX_WORDS:
        probs.append(f"{where}: the script is {words} words; keep it near one minute, about 130 to 170 words")
    return probs


# ---------------------------------------------------------------- writing the folder

def slug(text: str, limit: int = 48) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return (s[:limit].rstrip("-")) or "untitled"


def _one_file(domain: str, s: dict, when: str) -> str:
    srcs = "\n".join(f"- {x['source']} ({x['when'][:10]}): {x['title']} — {x['url']}" for x in s["sources"])
    words = len(s["script"].split())
    return (f"# {s['title']}\n\n"
            f"- Area: {domain}\n- Written: {when[:10]}\n- Length: about {words} words (~{round(words / 2.5)} seconds spoken)\n\n"
            f"## Hook\n\n{s['hook']}\n\n## Script\n\n{s['script']}\n\n## Sources\n\n{srcs}\n")


def _write(root: Path, now: datetime, engine: str, domains_out: list[dict]) -> Path:
    folder = root / "runs_app" / DIR / now.strftime("%Y-%m-%d")
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("*.md"):  # a re-run on the same day replaces its scripts, never leaves orphans from before
        old.unlink()
    when = now.isoformat()
    combined = [f"# News scripts — {now:%Y-%m-%d}\n\n_Model: {engine}. One take per story; record straight from the Script section._\n"]
    for d in domains_out:
        dslug = slug(d["domain"])
        for i, s in enumerate(d["scripts"], 1):
            name = f"{dslug}-{i:02d}-{slug(s['title'])}.md"
            (folder / name).write_text(_one_file(d["domain"], s, when), encoding="utf-8")
            s["file"] = name
        if d["scripts"]:
            combined.append(f"\n---\n\n## {d['domain']}\n")
            for i, s in enumerate(d["scripts"], 1):
                combined.append(f"\n### {i}. {s['title']}\n\n**Hook:** {s['hook']}\n\n{s['script']}\n")
    (folder / "all.md").write_text("\n".join(combined), encoding="utf-8")
    return folder  # run() writes index.json; _write only fills each script's "file" name


# ---------------------------------------------------------------- run

def daily_domain(now: datetime | None = None) -> str | None:
    """OWNER 2026-12-17: one category per weekday, rotating, so a daily trigger makes exactly 5 scripts a week.
    Mon -> Data Engineering, Tue -> AI Agents, Wed -> RAG, Thu -> Cloud Cost, Fri -> IT Automation; weekend -> None."""
    wd = (now or datetime.now(timezone.utc)).weekday()  # Monday = 0 ... Sunday = 6
    return rr.DOMAINS[wd] if wd < len(rr.DOMAINS) else None


DAILY_AT_ET = 7  # the n8n schedule "0 7 * * 1-5" America/New_York


def missed_today(root: Path = ROOT, now: datetime | None = None) -> bool:
    """OWNER 2026-12-18 ("add the catch up"): is today's daily script overdue? True on a weekday once 07:00 New York time
    has passed (on the folder's own UTC date) and that day's folder has no index.json: the PC was off or not signed in
    at 7:00, and n8n never makes up a missed run."""
    from pipeline import social

    now = now or datetime.now(timezone.utc)
    if daily_domain(now) is None:
        return False
    day = now.astimezone(timezone.utc).date()
    due = social.et_to_utc(datetime(day.year, day.month, day.day, DAILY_AT_ET))
    return now >= due and not (root / "runs_app" / DIR / day.strftime("%Y-%m-%d") / "index.json").exists()


def catch_up(cfg_of: Callable, root: Path = ROOT, first_wait: float = 180, every: float = 1800, tries: int = 3, log=print):
    """A thread in the app server: a few minutes after start, then every 30 min, write today's missed daily script
    (at most `tries` attempts a day, so a dead feed never costs Claude calls all day)."""
    import threading
    import time

    def loop():
        done: dict[str, int] = {}
        time.sleep(first_wait)
        while True:
            try:
                now = datetime.now(timezone.utc)
                key = now.strftime("%Y-%m-%d")
                if missed_today(root, now) and done.get(key, 0) < tries:
                    done[key] = done.get(key, 0) + 1
                    rec = run(cfg_of(), root=root, daily=True)
                    log(f"news scripts: caught up {key} ({rec.get('total', 0)} written)")
            except Exception as e:  # noqa: BLE001 - try again on the next round
                log(f"news scripts: catch-up failed: {e!r}"[:300])
            time.sleep(every)

    t = threading.Thread(target=loop, name="news-scripts-catch-up", daemon=True)
    t.start()
    return t


def run(cfg, *, root: Path = ROOT, daily: bool = False, domains: list[str] | None = None, per_domain: int | None = None,
        engine: str | None = None, complete: Callable = llm.complete, opener: Callable = urllib.request.urlopen,
        now: datetime | None = None) -> dict:  # fmt: skip
    """Read this week's feeds once, write up to `per_domain` ~1-minute scripts per domain to a dated folder. One run at
    a time. `daily=True`: only today's weekday category, one script (the n8n trigger uses this); weekends do nothing.
    Returns the record (also saved as index.json)."""
    if not _LOCK.acquire(blocking=False):
        raise NewsScriptError("it is already writing the news scripts: wait a minute")
    try:
        now = now or datetime.now(timezone.utc)
        if daily:
            d = daily_domain(now)
            if d is None:
                return {"written": now.isoformat(), "engine": engine or "", "days": cfg.news.days, "folder": None,
                        "total": 0, "domains": [], "skipped": "weekend", "weekday": now.strftime("%A")}  # fmt: skip
            domains, per_domain = [d], 1
        domains = domains or list(rr.DOMAINS)
        per = per_domain or cfg.news.per_domain
        engine = engine or llm.engine_for(cfg, "reddit")
        stories, feeds = news.fetch_all(cfg, opener=opener, now=now)
        if not stories:
            raise NewsScriptError("no news feed answered with stories from the last "
                                  f"{cfg.news.days} days: " + "; ".join(f"{r['source']}: {r['error'] or 'nothing new'}" for r in feeds))  # fmt: skip
        listing = news._listing(stories)
        by_n = {s["n"]: s for s in stories}
        domains_out: list[dict] = []
        for domain in domains:
            var = {"domain": domain, "count": str(per), "days": str(cfg.news.days), "domains": ", ".join(rr.DOMAINS)}
            ask = lambda t: complete(PROMPT, t, DomainScripts, engine=engine, config=cfg, variables=var)  # noqa: E731
            pick = ask(listing)
            probs = [p for s in pick.scripts for p in script_problems(s, stories)]
            if probs:  # one repair call
                fix = (listing + "\n\nYour last answer breaks these rules. Fix every one and answer again in full:\n- "
                       + "\n- ".join(probs) + "\n\nYour last answer:\n" + pick.model_dump_json(indent=1))  # fmt: skip
                pick2 = ask(fix)
                if sum(len(script_problems(s, stories)) for s in pick2.scripts) <= len(probs):
                    pick = pick2
            kept, dropped = [], []
            for s in pick.scripts[:per]:
                p = script_problems(s, stories)
                if p:
                    dropped.append({"title": s.title, "problems": p})
                    continue
                d = s.model_dump()
                d["sources"] = [news._public(by_n[n]) for n in dict.fromkeys(s.sources)]
                kept.append(d)
            domains_out.append({"domain": domain, "scripts": kept, "dropped": dropped})
        folder = _write(root, now, engine, domains_out)
        rec = {"written": now.isoformat(), "engine": engine, "days": cfg.news.days, "folder": str(folder),
               "total": sum(len(d["scripts"]) for d in domains_out), "domains": domains_out, "feeds": feeds}  # fmt: skip
        (folder / "index.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        return rec
    finally:
        _LOCK.release()
