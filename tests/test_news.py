"""Latest news in the Reddit tab (pipeline/news.py). Fake feeds, fake model: nothing leaves the PC."""

from __future__ import annotations

import io
import json
from datetime import datetime, timedelta, timezone

import pytest

from pipeline import news
from pipeline.config import Config
from tests.test_project import fake  # noqa: F401  (the fixture)

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)


def rss(*items: tuple[str, str, datetime, str]) -> bytes:
    body = "".join(f"<item><title>{t}</title><link>{u}</link><pubDate>{d:%a, %d %b %Y %H:%M:%S} GMT</pubDate>"
                   f"<description>&lt;p&gt;{s}&lt;/p&gt;</description></item>" for t, u, d, s in items)  # fmt: skip
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>{body}</channel></rss>'.encode()


def atom(title: str, url: str, d: datetime, summary: str) -> bytes:
    return (f'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>{title}</title><link rel="alternate" href="{url}"/>'
            f"<updated>{d.isoformat()}</updated><summary>{summary}</summary></entry></feed>").encode()  # fmt: skip


HN = json.dumps({"hits": [
    {"objectID": "1", "title": "DuckDB 1.4 adds spatial joins", "url": "https://duckdb.org/2026/12/05/spatial", "points": 412,
     "num_comments": 120, "created_at": "2026-12-05T10:00:00Z"},
    {"objectID": "2", "title": "Ask HN: what do you run on-call?", "url": None, "points": 150, "num_comments": 300,
     "created_at": "2026-12-06T10:00:00Z"},
]}).encode()  # fmt: skip


def github(d: datetime) -> bytes:  # the GitHub repo search API shape: {"items": [...]}, no "hits"
    return json.dumps({"total_count": 1, "items": [
        {"full_name": "walidboulanouar/freefall", "html_url": "https://github.com/walidboulanouar/freefall",
         "description": "The #1 open-source alternative to OpenAI Skydive", "stargazers_count": 24691,
         "created_at": d.strftime("%Y-%m-%dT%H:%M:%SZ")}]}).encode()  # fmt: skip

FEEDS = {
    "Hacker News": "https://hn.example/search?since={since}",
    "DuckDB": "https://duckdb.example/feed.xml",
    "Hugging Face": "https://hf.example/feed.xml",
    "Dead": "https://dead.example/feed.xml",
}
BODIES = {
    "https://duckdb.example/feed.xml": rss(
        ("DuckDB 1.4 adds spatial joins", "https://duckdb.org/2026/12/05/spatial", NOW - timedelta(days=2), "Spatial joins run 58x faster than 1.3"),
        ("Old post", "https://duckdb.org/old", NOW - timedelta(days=30), "old")),
    "https://hf.example/feed.xml": atom("Smaller embedding model for RAG", "https://huggingface.co/blog/embed", NOW - timedelta(days=1),
                                       "A 300M model with 8192 context"),
}  # fmt: skip


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def opener(req, timeout=0):
    url = req.full_url
    if url.startswith("https://hn.example/"):
        assert "since=" + str(int((NOW - timedelta(days=7)).timestamp())) in url
        return _Resp(HN)
    if url in BODIES:
        return _Resp(BODIES[url])
    raise OSError("connection refused")


def cfg(**news_kw) -> Config:
    c = Config()
    c.news = c.news.model_copy(update={"feeds": FEEDS, **news_kw})
    return c


def test_config_has_news_defaults():
    c = Config()
    assert c.news.days == 7 and c.news.feeds and all(u.startswith("https://") for u in c.news.feeds.values())


def test_parse_rss_atom_and_hn():
    r = news.parse("DuckDB", BODIES["https://duckdb.example/feed.xml"])
    assert r[0]["title"] == "DuckDB 1.4 adds spatial joins" and r[0]["summary"] == "Spatial joins run 58x faster than 1.3"
    assert r[0]["when"] == NOW - timedelta(days=2)
    a = news.parse("HF", BODIES["https://hf.example/feed.xml"])
    assert a[0]["url"] == "https://huggingface.co/blog/embed"
    h = news.parse("Hacker News", HN)
    assert h[1]["url"] == "https://news.ycombinator.com/item?id=2" and "412 points" in h[0]["summary"]
    assert h[0]["summary"].endswith("comments on Hacker News")  # HN JSON ("hits") still reads as HN, not GitHub


def test_parse_github_new_repos():
    g = news.parse("GitHub new repos", github(NOW - timedelta(days=2)))
    assert g[0]["title"] == "walidboulanouar/freefall"
    assert g[0]["url"] == "https://github.com/walidboulanouar/freefall"
    assert g[0]["when"] == NOW - timedelta(days=2)
    assert "open-source alternative to OpenAI Skydive" in g[0]["summary"] and "24691 stars" in g[0]["summary"]


def test_github_feed_substitutes_since_date_and_keeps_fresh_repos():
    seen = {}

    def op(req, timeout=0):
        seen["url"] = req.full_url
        return _Resp(github(NOW - timedelta(days=2)))

    c = cfg()
    c.news = c.news.model_copy(update={"feeds": {"GitHub new repos": "https://api.github.com/search/repositories?q=created:>{since_date}+stars:>10"}})
    stories, report = news.fetch_all(c, opener=op, now=NOW)
    assert "created:>2026-11-30" in seen["url"]  # {since_date} = NOW - 7 days, as YYYY-MM-DD
    assert [s["title"] for s in stories] == ["walidboulanouar/freefall"]


def test_fetch_keeps_fresh_dedupes_and_reports():
    stories, report = news.fetch_all(cfg(), opener=opener, now=NOW)
    titles = [s["title"] for s in stories]
    assert "Old post" not in titles  # older than 7 days
    assert titles.count("DuckDB 1.4 adds spatial joins") == 1  # on HN and DuckDB's blog: once
    assert [s["n"] for s in stories] == list(range(1, len(stories) + 1))
    rep = {r["source"]: r for r in report}
    assert rep["Dead"]["count"] == 0 and "connection refused" in rep["Dead"]["error"]
    assert rep["Hugging Face"]["count"] == 1


def topic(**kw) -> news.Topic:
    d = {"title": "DuckDB spatial joins", "domain": "Data Engineering",
         "why_now": "DuckDB 1.4 adds spatial joins that run 58x faster than 1.3.", "sources": [1],
         "idea": "What the new spatial join changes for anyone joining map data.",
         "prompt": "Make a news explainer short about DuckDB spatial joins. Hook: DuckDB 1.4 joins map data 58x faster than 1.3. "
                   "The catch: it needs the spatial extension."}  # fmt: skip
    d.update(kw)
    return news.Topic(**d)


STORIES = [{"n": 1, "title": "DuckDB 1.4 adds spatial joins", "summary": "Spatial joins run 58x faster than 1.3", "url": "u", "source": "DuckDB"}]


def test_topic_checks():
    assert news.topic_problems(topic(), STORIES) == []
    bad = news.topic_problems(topic(why_now="Spatial joins are 70% cheaper."), STORIES)
    assert any("70" in p and "not in its sources" in p for p in bad)
    assert any("link" in p for p in news.topic_problems(topic(idea="See https://duckdb.org/x"), STORIES))
    assert any("buzzwords" in p for p in news.topic_problems(topic(idea="A game-changer for joins."), STORIES))
    assert any("no story 9" in p for p in news.topic_problems(topic(sources=[9]), STORIES))
    assert any("47" in p for p in news.topic_problems(topic(prompt="Make a short: it took 47 minutes before."), STORIES))


def test_refresh_drops_broken_topics_and_links_come_from_feeds(tmp_path):
    calls = []

    def complete(prompt, text, schema, **kw):
        calls.append(text)
        assert prompt == "news_ideas.md" and schema is news.NewsPick and kw["variables"]["days"] == "7"
        n = next(line for line in text.splitlines() if "DuckDB 1.4" in line).split("]")[0].strip("[")
        return news.NewsPick(topics=[topic(sources=[int(n)]), topic(title="Made up", why_now="It is 70% cheaper.", sources=[int(n)])])

    rec = news.refresh(cfg(), root=tmp_path, engine="claude", complete=complete, opener=opener, now=NOW)
    assert len(calls) == 2 and "breaks these rules" in calls[1]  # one repair call
    assert [t["title"] for t in rec["topics"]] == ["DuckDB spatial joins"]
    assert rec["dropped"][0]["title"] == "Made up"
    t = rec["topics"][0]
    assert t["sources"][0]["url"].startswith("https://duckdb.org/")
    assert news.load(tmp_path)["fetched"] == NOW.isoformat()
    assert not news.stale(rec, cfg(), now=NOW + timedelta(hours=1)) and news.stale(rec, cfg(), now=NOW + timedelta(hours=13))
    assert news.stale({}, cfg())


def test_refresh_without_any_feed_says_why(tmp_path):
    c = cfg()
    c.news = c.news.model_copy(update={"feeds": {"Dead": "https://dead.example/feed.xml"}})
    with pytest.raises(news.NewsError, match="connection refused"):
        news.refresh(c, root=tmp_path, complete=lambda *a, **k: None, opener=opener, now=NOW)


def test_one_refresh_at_a_time(tmp_path):
    news._LOCK.acquire()
    try:
        with pytest.raises(news.NewsError, match="already"):
            news.refresh(cfg(), root=tmp_path, complete=lambda *a, **k: None, opener=opener, now=NOW)
    finally:
        news._LOCK.release()


def _pick_duckdb(prompt, text, schema, **kw):
    n = next(line for line in text.splitlines() if "DuckDB 1.4" in line).split("]")[0].strip("[")
    return news.NewsPick(topics=[topic(sources=[int(n)])])


def test_make_project_is_a_news_lesson_from_the_articles(tmp_path):
    from pipeline import project

    rec = news.refresh(cfg(), root=tmp_path, engine="claude", complete=_pick_duckdb, opener=opener, now=NOW)
    runs = tmp_path / "runs_app"
    with pytest.raises(news.NewsError, match="gone"):
        news.make_project(runs, 5, root=tmp_path)
    pid = news.make_project(runs, 0, "Make it about the speed only, for data engineers.", "line", root=tmp_path)
    d = runs / pid
    info = project.load_info(d)
    assert info.kind == "lesson" and info.news and info.art_style == "line" and project.is_news(d) and project.is_lesson(d)
    assert info.pictures == "claude"  # no GPU needed
    assert info.links == [s["url"] for s in rec["topics"][0]["sources"]]
    assert (d / "owner_notes.txt").read_text(encoding="utf-8").startswith("Make it about the speed only")
    summary = (d / project.SOURCES / project.PASTED).read_text(encoding="utf-8")
    assert "58x" in summary and "DuckDB" in summary  # the feed facts are a source too
    assert news.load(tmp_path)["topics"][0]["made"] == [pid]
    pid2 = news.make_project(runs, 0, "", "doodle", root=tmp_path)  # empty prompt = the topic's own; doodle is not a news look
    assert project.load_info(runs / pid2).art_style == "auto"
    assert (runs / pid2 / "owner_notes.txt").read_text(encoding="utf-8") == rec["topics"][0]["prompt"]


def test_news_short_design_rules():
    """A news short: data devices (big-number, bars, compare, timeline) and stack / flow are fine; photo, quote and build are not."""
    from pipeline import house
    from tests.test_house import project_plan

    plan, words, duration = project_plan()
    plan = house.normalise(plan, duration)
    assert "build" in [sc["device"] for sc in plan["scenes"]]
    fatal, _ = house.plan_problems(plan, words, duration, extra_kinds={"shot1": "photo"}, news=True)
    assert any("a news short never uses build" in f for f in fatal)
    clean = json.loads(json.dumps(plan))
    clean["scenes"] = [sc for sc in clean["scenes"] if sc["device"] not in house.NEWS_BANNED]
    fatal, _ = house.plan_problems(clean, words, duration, news=True)
    assert not [f for f in fatal if "never uses" in f or "only for LinkedIn" in f], fatal
    assert "{art_style}" in house.NEWS_NOTE and "doodle" not in house.NEWS_STYLES


ARTICLE = """DuckDB 1.4 adds spatial joins. The new join runs 58x faster than DuckDB 1.3 on the benchmark.

It works by building an R-tree index on one side of the join first. Then each row of the other side probes the index.

The spatial extension must be installed first. Very small tables gain little from it."""


def test_a_news_short_runs_01_to_04_from_its_articles_only(tmp_path, fake, monkeypatch):  # noqa: F811
    from pipeline import project
    from pipeline.runner import run_stages
    from pipeline.schemas import Transcript
    from pipeline.stages import BY_ID

    monkeypatch.setattr(project, "link_text", lambda url: ARTICLE)
    cfg = Config(runs_dir=str(tmp_path / "runs"))
    pid = project.create(cfg.runs_path, "DuckDB spatial joins", kind="lesson", level="intermediate", news=True, art_style="flat",
                         links=["https://duckdb.org/2026/12/05/spatial"], text="DuckDB spatial joins. DuckDB 1.4 adds spatial joins.")  # fmt: skip
    d = cfg.runs_path / pid
    (d / "owner_notes.txt").write_text("Make a news explainer short about DuckDB spatial joins.", encoding="utf-8")
    brief = {"summary": {"about": "DuckDB news.", "people": [], "main_points": ["Spatial joins."], "tone": "news", "caution": None,
                         "topics": [{"name": "The news", "about": "x", "start": 0, "end": 4}]},
             "moments": [{"id": "m01", "start": 0, "end": 4, "speaker": "https://duckdb.org/2026/12/05/spatial", "topic": "Spatial joins",
                          "claim": "DuckDB joins maps faster.", "why_it_matters": "x", "quote_verbatim": "The new join runs 58x faster than DuckDB 1.3 on the benchmark.",
                          "hook_potential": 8, "emotional_intensity": 6, "standalone": True, "angle": "news-explainer"}],
             "selection": [{"moment_id": "m01", "angle": "news-explainer", "reason": "the story"}]}  # fmt: skip
    be = fake(brief)  # ONE reply: no teaching-notes call before the brief
    res = run_stages(pid, cfg, [BY_ID[i] for i in ("01", "02", "03", "04")])
    assert res.status == "done", res.error_message
    assert len(be.calls) == 1 and not (d / project.LESSON_NOTES).exists()
    system, user = be.calls[0]
    assert "NEWS EXPLAINER" in system and "Make a news explainer short" in system and "{{" not in system
    t = Transcript.model_validate_json((d / "transcript.json").read_text(encoding="utf-8"))
    assert {s.speaker for s in t.segments} == {"News summary", "https://duckdb.org/2026/12/05/spatial"}
    from pipeline import app

    monkeypatch.setattr(app, "ROOT", tmp_path)
    assert app.NEWS_STEPS["01"] == "Read the news articles"
