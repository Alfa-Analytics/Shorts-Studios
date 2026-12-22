"""Weekly news scripts (pipeline/newsscripts.py). Fake feeds, fake model: nothing leaves the PC, no real Claude."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from pipeline import newsscripts as ns
from pipeline.config import Config
from tests.test_news import NOW, cfg, opener  # the fake feeds + fake opener (NOW = 2026-12-07, a Monday)

# A ~140-word, one-minute script that obeys the rules: only the sources' numbers (58, 1.3, 1.4), no links, no buzzwords.
GOOD = (
    "DuckDB just made spatial joins 58x faster. Here is what changed. The new release adds a spatial join that builds "
    "an index on one side of the join first, then probes it from the other side. If you join map data, point in polygon "
    "or nearest neighbour work is usually the slow part of the query, and it now runs in a fraction of the time. Why it "
    "matters: you can keep this work inside DuckDB instead of moving it to a heavier geospatial database. How it works: "
    "first DuckDB builds the spatial index, then each row looks up only the candidates near it, so it skips most of the "
    "comparisons. The number to know is 58x faster than the previous version on their own benchmark. The catch: you "
    "still need the spatial extension installed, and very small tables gain little. For anyone joining location data, "
    "that is a real speedup."
)

STORIES = [{"n": 1, "title": "DuckDB 1.4 adds spatial joins", "summary": "Spatial joins run 58x faster than 1.3", "url": "u", "source": "DuckDB"}]


def script(**kw) -> ns.Script:
    d = {"title": "DuckDB spatial joins run 58x faster", "sources": [1],
         "hook": "DuckDB just made spatial joins 58x faster.", "script": GOOD}
    d.update(kw)
    return ns.Script(**d)


def test_config_has_per_domain_default():
    assert Config().news.per_domain == 5


def test_script_checks():
    assert ns.script_problems(script(), STORIES) == []
    assert any("70" in p and "not in its sources" in p for p in ns.script_problems(script(script=GOOD + " It is also 70% cheaper."), STORIES))
    assert any("buzzword" in p for p in ns.script_problems(script(hook="A game-changer for joins."), STORIES))
    assert any("link" in p for p in ns.script_problems(script(script=GOOD + " See https://duckdb.org/x"), STORIES))
    assert any("word" in p for p in ns.script_problems(script(script="Too short to be a minute."), STORIES))
    assert any("no story 9" in p for p in ns.script_problems(script(sources=[9]), STORIES))


def _fake(calls):
    def complete(prompt, text, schema, **kw):
        assert prompt == "news_scripts.md" and schema is ns.DomainScripts
        assert kw["variables"]["domain"] == "Data Engineering" and kw["variables"]["days"] == "7"
        calls.append(text)
        n = int(next(line for line in text.splitlines() if "DuckDB 1.4" in line).split("]")[0].strip("["))
        good = script(sources=[n])
        bad = script(title="Made up", sources=[n], script=GOOD + " And it is 70% cheaper than before.")  # invented number
        return ns.DomainScripts(scripts=[good, bad])  # the broken one is dropped in code, after one repair call
    return complete


def test_run_writes_a_folder_and_drops_broken_scripts(tmp_path):
    calls = []
    rec = ns.run(cfg(), root=tmp_path, domains=["Data Engineering"], engine="claude", complete=_fake(calls), opener=opener, now=NOW)

    assert len(calls) == 2 and "breaks these rules" in calls[1]  # one repair call
    assert rec["total"] == 1 and rec["engine"] == "claude" and rec["days"] == 7
    d = rec["domains"][0]
    assert d["domain"] == "Data Engineering"
    assert [s["title"] for s in d["scripts"]] == ["DuckDB spatial joins run 58x faster"]
    assert d["dropped"][0]["title"] == "Made up"

    folder = tmp_path / "runs_app" / "news_scripts" / NOW.strftime("%Y-%m-%d")
    files = {p.name for p in folder.iterdir()}
    assert "all.md" in files and "index.json" in files
    md = d["scripts"][0]["file"]
    assert md.startswith("data-engineering-01-") and md in files
    body = (folder / md).read_text(encoding="utf-8")
    assert "## Script" in body and "58x faster" in body and "DuckDB 1.4 adds spatial joins" in body
    assert d["scripts"][0]["sources"][0]["url"].startswith("https://duckdb.org/")  # links come from the feeds
    saved = json.loads((folder / "index.json").read_text(encoding="utf-8"))
    assert saved["total"] == 1 and saved["folder"] == str(folder)


def test_rerun_clears_stale_scripts(tmp_path):
    folder = tmp_path / "runs_app" / "news_scripts" / NOW.strftime("%Y-%m-%d")
    folder.mkdir(parents=True)
    (folder / "data-engineering-99-stale.md").write_text("from an earlier run", encoding="utf-8")  # a leftover slug
    ns.run(cfg(), root=tmp_path, domains=["Data Engineering"], engine="claude", complete=_fake([]), opener=opener, now=NOW)
    assert not (folder / "data-engineering-99-stale.md").exists()  # the re-run cleared it


def test_daily_domain_rotates_weekdays():
    want = {7: "Data Engineering", 8: "AI Agents", 9: "RAG", 10: "Cloud Cost", 11: "IT Automation"}
    for day, dom in want.items():
        assert ns.daily_domain(datetime(2026, 12, day, tzinfo=timezone.utc)) == dom
    assert ns.daily_domain(datetime(2026, 12, 12, tzinfo=timezone.utc)) is None  # Saturday
    assert ns.daily_domain(datetime(2026, 12, 13, tzinfo=timezone.utc)) is None  # Sunday


def test_run_daily_writes_only_todays_category(tmp_path):
    rec = ns.run(cfg(), root=tmp_path, daily=True, engine="claude", complete=_fake([]), opener=opener, now=NOW)  # Monday
    assert rec["total"] == 1 and [d["domain"] for d in rec["domains"]] == ["Data Engineering"]
    assert len(rec["domains"][0]["scripts"]) == 1  # per_domain forced to 1 in daily mode
    folder = tmp_path / "runs_app" / "news_scripts" / NOW.strftime("%Y-%m-%d")
    assert (folder / rec["domains"][0]["scripts"][0]["file"]).exists()


def test_run_daily_skips_the_weekend_without_calling_the_model(tmp_path):
    def never(*a, **k):
        raise AssertionError("the model must not be called on a weekend")

    sat = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)
    rec = ns.run(cfg(), root=tmp_path, daily=True, complete=never, opener=opener, now=sat)
    assert rec["skipped"] == "weekend" and rec["total"] == 0 and rec["folder"] is None
    assert not (tmp_path / "runs_app" / "news_scripts").exists()  # nothing written


def test_one_run_at_a_time(tmp_path):
    ns._LOCK.acquire()
    try:
        import pytest

        with pytest.raises(ns.NewsScriptError, match="already"):
            ns.run(cfg(), root=tmp_path, complete=lambda *a, **k: None, opener=opener, now=NOW)
    finally:
        ns._LOCK.release()


# OWNER 2026-12-18 ("add the catch up"): a daily script missed at 7:00 New York time is written when the app is up
def test_missed_today_only_on_weekdays_after_7am_new_york_and_only_when_not_written(tmp_path):
    from datetime import datetime, timezone

    from pipeline import newsscripts

    fri_before = datetime(2026, 12, 18, 11, 59, tzinfo=timezone.utc)  # 06:59 EST
    fri_after = datetime(2026, 12, 18, 12, 1, tzinfo=timezone.utc)  # 07:01 EST
    sat = datetime(2026, 12, 19, 15, 0, tzinfo=timezone.utc)
    july_after = datetime(2026, 7, 17, 11, 1, tzinfo=timezone.utc)  # 07:01 EDT (summer time)
    assert not newsscripts.missed_today(tmp_path, fri_before)
    assert newsscripts.missed_today(tmp_path, fri_after)
    assert newsscripts.missed_today(tmp_path, july_after)
    assert not newsscripts.missed_today(tmp_path, sat)  # weekends have no script
    day = tmp_path / "runs_app" / newsscripts.DIR / "2026-12-18"
    day.mkdir(parents=True)
    (day / "index.json").write_text("{}", encoding="utf-8")
    assert not newsscripts.missed_today(tmp_path, fri_after)  # already written (by n8n or an earlier catch-up)
