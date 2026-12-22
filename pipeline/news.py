"""Latest news for the Reddit tab (OWNER 2026-12-07).

"Show me the latest news of the topics it can make the video from (latest resources only), give us an idea as well,
let me know the resources it fetched, and when I select a topic it should write the prompt for me."

1. `fetch_all` reads the free public feeds in `config news.feeds` (Hacker News search API, arXiv, tech / AI / data
   blogs: no key, no paid service) in parallel, keeps only stories from the last `news.days` days, the newest
   `news.per_feed` per feed, and reports what each feed gave (or why it failed).
2. ONE model call (`prompts/news_ideas.md`, the Reddit tab's model `llm.reddit_engine`) picks `news.topics` topics
   worth a ~1 minute explainer short, each with its source story numbers, an idea, and a VIDEO PROMPT.
3. `topic_problems` checks every topic in code: real source numbers, no number that is not in its own sources, no
   links / domains, no buzzwords or sales pitch (the Reddit rules' word lists). One repair call; a topic that is still
   broken is dropped, never shown.
4. OWNER 2026-12-07 ("when I tell it to write it starts asking questions... after fetching the news there should be a
   video prompt and the short should be made accordingly"): "Make the video" in the app turns a topic into a news
   short: a lesson project (`project.create(news=True)`) whose sources are the topic's article links + `news_summary`,
   with the (edited) video prompt as the owner's instructions; voice + captions, not doodles (house.NEWS_NOTE).

Source links shown to the owner always come from the feeds, never from the model. Saved in runs_app/news/latest.json.
"""

from __future__ import annotations

import html
import json
import re
import threading
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Callable

from pydantic import Field

from pipeline import ROOT, llm
from pipeline import reddit as rr
from pipeline.schemas.common import Strict

PROMPT = "news_ideas.md"
DIR = "news"
FILE = "latest.json"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) news-reader/1.0",
      "Accept": "application/rss+xml, application/atom+xml, application/xml, application/json;q=0.9, */*;q=0.5"}  # fmt: skip
_LOCK = threading.Lock()


class NewsError(Exception):
    pass


class Topic(Strict):
    title: str
    domain: str
    why_now: str
    sources: list[int] = Field(min_length=1, max_length=4)
    idea: str
    prompt: str  # the video prompt: what the short says, in what order, which numbers it shows


class NewsPick(Strict):
    topics: list[Topic]


# ---------------------------------------------------------------- reading the feeds

_TAG = re.compile(r"<[^>]+>")


def clean(text: str, limit: int = 0) -> str:
    t = " ".join(html.unescape(_TAG.sub(" ", html.unescape(text or ""))).split())
    return (t[: limit - 1].rstrip() + "…") if limit and len(t) > limit else t


def when(text: str) -> datetime | None:
    s = (text or "").strip()
    if not s:
        return None
    try:
        d = parsedate_to_datetime(s)  # RSS: "Mon, 07 Dec 2026 09:00:00 GMT"
    except (TypeError, ValueError, IndexError):
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))  # Atom / JSON: ISO 8601
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _child(el: ET.Element, *names: str) -> ET.Element | None:
    for c in el:
        if _local(c.tag) in names:
            return c
    return None


def _link(el: ET.Element) -> str:
    alt = ""
    for c in el:
        if _local(c.tag) != "link":
            continue
        if c.get("href"):  # Atom
            if c.get("rel", "alternate") == "alternate":
                return c.get("href", "")
            alt = alt or c.get("href", "")
        elif (c.text or "").strip():  # RSS
            return c.text.strip()
    return alt


def parse(source: str, body: bytes) -> list[dict]:
    """One feed's answer -> stories {title, url, source, when (datetime|None), summary}."""
    if body.lstrip()[:1] in (b"{", b"["):  # a JSON API: GitHub repo search or the Hacker News search API (Algolia)
        data = json.loads(body)
        if isinstance(data, dict) and "items" in data and "hits" not in data:  # GitHub repo search (new repos this week)
            out = []
            for h in data.get("items", []):
                desc, stars = clean(h.get("description") or ""), h.get("stargazers_count") or 0
                out.append({"title": clean(h.get("full_name") or ""), "url": h.get("html_url") or "", "source": source,
                            "when": when(h.get("created_at") or ""),
                            "summary": (f"{desc} · " if desc else "") + f"a new GitHub repo this week with {stars} stars"})  # fmt: skip
            return out
        out = []
        for h in data.get("hits", []):  # Hacker News (Algolia)
            hn = f"https://news.ycombinator.com/item?id={h.get('objectID', '')}"
            pts, com = h.get("points") or 0, h.get("num_comments") or 0
            out.append({"title": clean(h.get("title") or ""), "url": h.get("url") or hn, "discuss": hn, "source": source,
                        "when": when(h.get("created_at") or ""), "summary": f"{pts} points and {com} comments on Hacker News"})  # fmt: skip
        return out
    root = ET.fromstring(body)  # Python's expat refuses entity-expansion bombs
    out = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        t = _child(el, "title")
        d = _child(el, "pubdate", "published", "updated", "date", "issued")
        s = _child(el, "description", "summary", "content", "encoded")
        title = clean(t.text if t is not None else "")
        if title:
            out.append({"title": title, "url": _link(el), "source": source, "when": when(d.text if d is not None else ""),
                        "summary": clean(s.text if s is not None else "", 400)})  # fmt: skip
    return out


def _norm(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def fetch_all(cfg, *, opener: Callable = urllib.request.urlopen, now: datetime | None = None) -> tuple[list[dict], list[dict]]:
    """Every feed in parallel -> (fresh stories newest first, numbered from 1; a report line per feed)."""
    nc = cfg.news
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=nc.days)

    def one(item: tuple[str, str]) -> tuple[str, str, list[dict], str]:
        name, url = item
        url = url.replace("{since}", str(int(since.timestamp()))).replace("{since_date}", since.strftime("%Y-%m-%d"))
        try:
            with opener(urllib.request.Request(url, headers=UA), timeout=25) as r:
                body = r.read(8_000_000)
            got = parse(name, body)
        except Exception as e:  # noqa: BLE001  (one dead feed must not stop the rest)
            return name, url, [], f"{type(e).__name__}: {str(e)[:120]}"
        fresh = sorted([s for s in got if s["when"] and since <= s["when"] <= now + timedelta(hours=12) and s["url"]],
                       key=lambda s: s["when"], reverse=True)  # fmt: skip
        return name, url, fresh[: nc.per_feed], ""

    with ThreadPoolExecutor(max_workers=min(12, max(1, len(nc.feeds)))) as ex:
        results = list(ex.map(one, nc.feeds.items()))
    stories, seen, report = [], {}, []
    for name, url, fresh, err in results:
        kept = 0
        for s in fresh:
            keys = {s["url"].split("#")[0].rstrip("/"), _norm(s["title"])}
            twin = next((seen[k] for k in keys if k in seen), None)
            if twin is not None:  # the same story from another feed: one story, both summaries (their facts count)
                if s["summary"] and s["summary"] not in twin["summary"]:
                    twin["summary"] = clean(f"{twin['summary']} · {s['source']}: {s['summary']}", 700)
                for k in keys:
                    seen[k] = twin
                continue
            for k in keys:
                seen[k] = s
            stories.append(s)
            kept += 1
        report.append({"source": name, "url": url.split("?")[0], "count": kept, "error": err})
    stories.sort(key=lambda s: s["when"], reverse=True)
    if len(stories) > nc.max_stories:  # fair share: newest first, but every feed keeps some
        per = max(3, nc.max_stories // max(1, sum(1 for r in report if r["count"])))
        firsts, rest, count = [], [], {}
        for s in stories:
            count[s["source"]] = count.get(s["source"], 0) + 1
            (firsts if count[s["source"]] <= per else rest).append(s)
        stories = sorted((firsts + rest)[: nc.max_stories], key=lambda s: s["when"], reverse=True)
    for i, s in enumerate(stories, 1):
        s["n"] = i
    return stories, report


# ---------------------------------------------------------------- checks

_PARTS = re.compile(r"\s+((?:Hook|What happened|Why it matters|How it works|Numbers to show|The catch|End on):)")


def _numbers(text: str) -> set[str]:
    return {n for n in rr._numbers(text) if not (n.isdigit() and int(n) <= 10)}


def topic_problems(t: Topic, stories: list[dict]) -> list[str]:
    by_n = {s["n"]: s for s in stories}
    where = f'topic "{t.title[:50]}"'
    bad = [n for n in t.sources if n not in by_n]
    if bad:
        return [f"{where}: there is no story {', '.join(map(str, bad))}: use the numbers from the list"]
    probs = []
    known = set()
    for n in t.sources:
        known |= rr._numbers(by_n[n]["title"] + " " + by_n[n]["summary"])
    for field in ("title", "why_now", "idea", "prompt"):
        text = getattr(t, field)
        extra = sorted(_numbers(text) - known)
        if extra:
            probs.append(f"{where}, {field}: the numbers {', '.join(extra)} are not in its sources: use only the sources' numbers")
        probs += rr.text_problems(text, f"{where}, {field}")
    return probs


def news_summary(topic: dict) -> str:
    """The facts a news short starts from (its "News summary" source): the topic + every source's feed summary. The
    articles themselves are read from their links in stage 01."""
    lines = [f"{topic['title']}. {topic['why_now']}"]
    for s in topic.get("sources") or []:
        lines.append(f"{s['source']} ({s['when'][:10]}): {s['title']}." + (f" {s['summary']}" if s.get("summary") else ""))
    return "\n\n".join(lines)


# ---------------------------------------------------------------- refresh / load

def _file(root: Path) -> Path:
    d = root / "runs_app" / DIR
    d.mkdir(parents=True, exist_ok=True)
    return d / FILE


def load(root: Path = ROOT) -> dict:
    f = _file(root)
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def stale(rec: dict, cfg, now: datetime | None = None) -> bool:
    if not rec.get("fetched"):
        return True
    if cfg.news.refresh_hours <= 0:
        return False
    age = (now or datetime.now(timezone.utc)) - datetime.fromisoformat(rec["fetched"])
    return age > timedelta(hours=cfg.news.refresh_hours)


def busy() -> bool:
    return _LOCK.locked()


def _listing(stories: list[dict]) -> str:
    return "\n".join(f"[{s['n']}] {s['source']} · {s['when']:%Y-%m-%d} · {s['title']}" + (f"\n    {s['summary']}" if s["summary"] else "")
                     for s in stories)  # fmt: skip


def refresh(cfg, *, root: Path = ROOT, engine: str | None = None, complete: Callable = llm.complete,
            opener: Callable = urllib.request.urlopen, now: datetime | None = None) -> dict:  # fmt: skip
    """Read the feeds, let the model pick the topics, check them, save. One refresh at a time."""
    if not _LOCK.acquire(blocking=False):
        raise NewsError("it is already getting the news: wait a minute")
    try:
        now = now or datetime.now(timezone.utc)
        stories, report = fetch_all(cfg, opener=opener, now=now)
        if not stories:
            raise NewsError("no news feed answered with stories from the last "
                            f"{cfg.news.days} days: " + "; ".join(f"{r['source']}: {r['error'] or 'nothing new'}" for r in report))  # fmt: skip
        engine = engine or llm.engine_for(cfg, "reddit")
        var = {"days": str(cfg.news.days), "count": str(cfg.news.topics), "domains": ", ".join(rr.DOMAINS)}
        text_in = _listing(stories)
        run = lambda t: complete(PROMPT, t, NewsPick, engine=engine, config=cfg, variables=var)  # noqa: E731
        pick = run(text_in)
        probs = [p for t in pick.topics for p in topic_problems(t, stories)]
        repaired = False
        if probs:  # one repair call
            fix = (text_in + "\n\nYour last answer breaks these rules. Fix every one and answer again in full:\n- " + "\n- ".join(probs)
                   + "\n\nYour last answer:\n" + pick.model_dump_json(indent=1))  # fmt: skip
            pick2 = run(fix)
            if sum(len(topic_problems(t, stories)) for t in pick2.topics) <= len(probs):
                pick, repaired = pick2, True
        by_n = {s["n"]: s for s in stories}
        topics, dropped = [], []
        for t in pick.topics:
            p = topic_problems(t, stories)
            if p:
                dropped.append({"title": t.title, "problems": p})
                continue
            d = t.model_dump()
            d["prompt"] = _PARTS.sub(lambda m: "\n" + m[1], d["prompt"]).strip()  # one part per line: easy to read and edit
            d["sources"] = [_public(by_n[n]) for n in dict.fromkeys(t.sources)]
            topics.append(d)
        rec = {"fetched": now.isoformat(), "engine": engine, "days": cfg.news.days, "feeds": report,
               "stories": [_public(s) for s in stories], "topics": topics, "dropped": dropped, "repaired": repaired}  # fmt: skip
        _file(root).write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        return rec
    finally:
        _LOCK.release()


def _public(s: dict) -> dict:
    out = {k: s[k] for k in ("n", "title", "url", "source", "summary")}
    out["when"] = s["when"].isoformat()
    if s.get("discuss") and s["discuss"] != s["url"]:
        out["discuss"] = s["discuss"]
    return out


def make_project(runs: Path, index: int, prompt: str = "", art_style: str = "auto", *, root: Path = ROOT) -> str:
    """"Make the video": topic `index` of the latest news -> a news short project (a lesson, news=True) in `runs`: its
    articles as links, the feed facts as the "News summary" source, the (edited) video prompt as the owner's
    instructions. Returns the project id; the app then starts it like any topic short (brief, script check, video)."""
    from pipeline import project

    rec = load(root)
    topics = rec.get("topics") or []
    if not 0 <= index < len(topics):
        raise NewsError("that news topic is gone: refresh the news and pick again")
    t = topics[index]
    prompt = (prompt or t["prompt"]).strip()
    if len(prompt) < 20:
        raise NewsError("write the video prompt first (a sentence or two about what the short should say)")
    pid = project.create(runs, t["title"], links=[s["url"] for s in t["sources"]], text=news_summary(t), kind="lesson",
                         level="intermediate", news=True, art_style=art_style)  # fmt: skip
    (runs / pid / "owner_notes.txt").write_text(prompt[:3000], encoding="utf-8")
    t.setdefault("made", []).append(pid)
    with _LOCK:
        _file(root).write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    return pid
