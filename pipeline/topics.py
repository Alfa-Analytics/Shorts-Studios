"""The episode's topics for the app: from stage 03 (summary.topics), or, for an episode analysed before topics
existed, made once from its saved summary + moments (one small Claude call, no transcript) -> <run>/topics.json.
The analysis itself is never changed, so its moments and the short already made from it stay as they are."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from pipeline import llm
from pipeline.schemas.analysis import Topic
from pipeline.schemas.common import Strict

TOPICS_FILE = "topics.json"


class TopicsOut(Strict):
    topics: list[Topic]


class PitchItem(Strict):
    moment_id: str
    pitch: str


class PitchesOut(Strict):
    pitches: list[PitchItem]


PITCHES_FILE = "pitches.json"


def _pick_key(analysis: dict) -> str:
    return hashlib.sha1(json.dumps(analysis.get("selection"), sort_keys=True).encode()).hexdigest()[:12]


def saved_pitches(run_dir: Path, analysis: dict) -> dict[str, str]:
    """moment id -> one-sentence description of the short (from stage 03, or pitches.json for an older analysis)."""
    got = {p["moment_id"]: p.get("pitch") or "" for p in analysis.get("selection") or []}
    if all(got.values()):
        return got
    f = run_dir / PITCHES_FILE
    if f.exists():
        d = json.loads(f.read_text(encoding="utf-8"))
        if d.get("key") == _pick_key(analysis):
            return {**d["pitches"], **{k: v for k, v in got.items() if v}}
    return got


def backfill_pitches(cfg, run_dir: Path, log) -> dict[str, str]:
    """Pitches for picks made before stage 03 wrote them (one small Claude call on the picked moments), cached."""
    analysis = json.loads((run_dir / "analysis.json").read_text(encoding="utf-8"))
    have = saved_pitches(run_dir, analysis)
    if all(have.values()):
        return have
    by_id = {m["id"]: m for m in analysis["moments"]}
    picks = [{"moment_id": p["moment_id"], "angle": p["angle"], **{k: by_id[p["moment_id"]][k] for k in ("topic", "claim", "why_it_matters", "speaker")}}
             for p in analysis.get("selection") or [] if p["moment_id"] in by_id]  # fmt: skip
    if not picks:
        return have
    log.info("pitches: describing %d planned short(s) of %s (Claude)", len(picks), run_dir.name)
    out = llm.complete("pitches.md", json.dumps(picks, ensure_ascii=False, indent=1), PitchesOut, engine=cfg.llm.analyze_engine, config=cfg)
    pitches = {p.moment_id: p.pitch for p in out.pitches if p.moment_id in by_id}
    (run_dir / PITCHES_FILE).write_text(json.dumps({"key": _pick_key(analysis), "pitches": pitches}, ensure_ascii=False, indent=1), encoding="utf-8")
    return {**pitches, **{k: v for k, v in have.items() if v}}


def _key(analysis: dict) -> str:
    return hashlib.sha1(json.dumps([analysis.get("summary"), analysis.get("moments")], sort_keys=True).encode()).hexdigest()[:12]


def saved(run_dir: Path, analysis: dict) -> list[dict]:
    """The topics, if there are any yet (never calls Claude)."""
    topics = (analysis.get("summary") or {}).get("topics") or []
    if topics:
        return topics
    f = run_dir / TOPICS_FILE
    if f.exists():
        d = json.loads(f.read_text(encoding="utf-8"))
        if d.get("key") == _key(analysis):
            return d["topics"]
    return []


def backfill(cfg, run_dir: Path, log) -> list[dict]:
    """Topics for an older analysis (one Claude call on the summary + moments), cached in topics.json."""
    analysis = json.loads((run_dir / "analysis.json").read_text(encoding="utf-8"))
    have = saved(run_dir, analysis)
    if have:
        return have
    meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
    duration = float(meta.get("duration_s") or max((m["end"] for m in analysis["moments"]), default=0))
    text = json.dumps({"title": meta.get("title"), "duration_s": duration, "summary": analysis.get("summary"),
                       "moments": [{k: m[k] for k in ("id", "start", "end", "topic", "claim")} for m in analysis["moments"]]},
                      ensure_ascii=False, indent=1)  # fmt: skip
    log.info("topics: grouping %d moments of %s into topics (Claude)", len(analysis["moments"]), run_dir.name)
    out = llm.complete("topics.md", text, TopicsOut, engine=cfg.llm.analyze_engine, config=cfg)
    ts = sorted(out.topics, key=lambda x: x.start)
    topics = []
    for i, x in enumerate(ts):
        end = ts[i + 1].start if i + 1 < len(ts) else max(duration, x.end)
        topics.append({**x.model_dump(), "start": 0.0 if i == 0 else round(x.start, 1), "end": round(end, 1)})
    (run_dir / TOPICS_FILE).write_text(json.dumps({"key": _key(analysis), "topics": topics}, ensure_ascii=False, indent=1), encoding="utf-8")
    return topics


def group(topics: list[dict], moments: list[dict]) -> list[dict]:
    """Each moment under the topic its start falls in (moments before/after every topic go to the nearest one)."""
    if not topics:
        return [{"name": "All moments", "about": "", "start": 0.0, "end": 0.0, "moments": sorted(moments, key=lambda m: m["start"])}]
    out = [{**t, "moments": []} for t in topics]
    for m in sorted(moments, key=lambda m: m["start"]):
        i = next((k for k, t in enumerate(out) if t["start"] <= m["start"] < t["end"]), None)
        if i is None:
            i = min(range(len(out)), key=lambda k: min(abs(out[k]["start"] - m["start"]), abs(out[k]["end"] - m["start"])))
        out[i]["moments"].append(m)
    return out
