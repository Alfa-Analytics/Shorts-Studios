"""OWNER 2026-12-04: the supervisor's review and the owner's posting timeline.

- The videos are the MP4s in the owner's Desktop folders "Finalized Shorts" (podcast shorts), "Educational Shorts"
  (lesson shorts) and "LinkedIn Project Shorts" (project shorts). Each file is one item (id = its folder + file name), so two versions of a short are two items.
- The supervisor (on this PC, the Review screen /review, or on any tailnet device, the shorts gallery
  pipeline/gallery.py at https://alfa.tail3294ae.ts.net:5443/) watches each video and gives a verdict: approved, needs
  changes or rejected, with a comment. Every review is kept.
- Approved -> it goes into the Postiz calendar as DRAFTS, for its kind's platforms (config social.defaults: educational
  shorts on LinkedIn, YouTube and X), at the next free best US times, with captions Claude writes (cached per short).
  THIS file is uploaded (the one the supervisor approved). A platform that already has that short is skipped.
  Taken back (needs changes / rejected after approval) -> those drafts are deleted again, unless marked as posted.
- The owner marks per platform whether it has been posted (the Timeline). Nothing here ever publishes anything.
State: runs_app/approvals.json.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from pipeline import ROOT, llm, social

DESKTOP = Path.home() / "Desktop"
FOLDERS = {"finalized": ("Finalized Shorts", "podcast"), "educational": ("Educational Shorts", "lesson"),
           "linkedin": ("LinkedIn Project Shorts", "project"),  # OWNER 2026-12-04: LinkedIn shorts are approved too (the gallery)
           "selfexplained": ("Self-Explained Shorts", "self")}  # OWNER 2026-12-11: the owner's own recordings, explained
KIND_LABEL = {"podcast": "Podcast short", "lesson": "Educational short", "project": "Project short", "self": "Self-explanatory video"}
STORE = "approvals.json"
VERDICTS = {"approved": "Approved", "changes": "Needs changes", "rejected": "Rejected"}
# OWNER 2026-12-08 ("an option for under review, so that the videos are under review first"): every video starts
# "Under review" (status key "waiting"), and any video can be put back there (no comment needed); a video fixed after
# "Needs changes" / "Rejected" goes back there by itself (`reopen`).
# OWNER 2026-12-08 ("a different category for those we change after a feedback"): a fixed video goes to its OWN status
# "Fixed, check again" (key "fixed"), not the general Under review pile; fixed again before the supervisor looked = a new note.
UNDER_REVIEW = "waiting"
FIXED = "fixed"
STATUS_LABEL = {UNDER_REVIEW: "Under review", FIXED: "Fixed, check again", **VERDICTS}
APP_RUNS = "runs_app"
_LOCK = threading.RLock()  # one change at a time (the web server has a thread per request)
_CAL = threading.Lock()  # one calendar add/remove at a time: best slots stay free of clashes


class ReviewError(Exception):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def item_id(folder: str, name: str) -> str:
    return hashlib.sha1(f"{folder}/{name}".lower().encode()).hexdigest()[:12]


def _norm(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (t or "").lower())


def parse_name(name: str) -> dict:
    """'<title> - s01 (<run id>) (<version>).mp4' or an older '<title> - <version>.mp4' -> its parts."""
    stem = Path(name).stem
    m = re.match(r"^(?P<title>.*?) - (?P<sid>s\d{2}) \((?P<vid>[A-Za-z0-9_-]{6,20})\)\s*(?P<rest>.*)$", stem)
    if m:
        return {"title": m["title"].strip(), "sid": m["sid"], "vid": m["vid"], "version": m["rest"].strip().strip("()").strip()}
    title, _, version = stem.partition(" - ")
    return {"title": title.strip(), "sid": None, "vid": None, "version": version.strip()}


def _link(p: dict, kind: str, shorts: list[dict]) -> str | None:
    """Which finished Shorts Studio short a file is ('<run>|<short>'): by the ids in its name, else by its title."""
    if p["vid"] and p["sid"] and any(s["video"] == p["vid"] and s["short"] == p["sid"] for s in shorts):
        return f"{p['vid']}|{p['sid']}"
    same = [s for s in shorts if _norm(s["title"]) == _norm(p["title"]) and s["kind"] == kind]
    return f"{same[0]['video']}|{same[0]['short']}" if same else None


# ---------------------------------------------------------------- store


def _store_file(root: Path) -> Path:
    return root / APP_RUNS / STORE


def _load(root: Path) -> dict:
    try:
        return json.loads(_store_file(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(root: Path, data: dict) -> None:
    f = _store_file(root)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(f)


# ---------------------------------------------------------------- items


def _view(cfg, iid: str, rec: dict, live: dict | None) -> dict:
    kind = (live or rec).get("kind", "podcast")
    status = rec.get("status", "waiting")
    plats = list(cfg.social.defaults.get(kind, []))
    # OWNER 2026-12-10 ("post on youtube for every approved video"): a platform it went out on outside its kind's
    # defaults (a project short on YouTube, a lesson on Facebook) is listed too, so its status line is complete
    plats += [p for p in (rec.get("posted") or {}) if p not in plats]
    cal = rec.get("calendar") or {}
    return {
        **{k: (live or rec).get(k) for k in ("name", "folder", "folder_label", "kind", "title", "version", "made", "size_mb", "link")},
        "id": iid, "present": live is not None, "kind_label": KIND_LABEL.get(kind, kind),
        "status": status, "status_label": STATUS_LABEL.get(status, status),
        "reviews": rec.get("reviews", []), "last_review": (rec.get("reviews") or [None])[-1],
        "platforms": [{"id": p, "label": social.PLATFORMS[p]["label"], "when": (cal.get("platforms") or {}).get(p, {}).get("when"),
                       "note": (cal.get("platforms") or {}).get(p, {}).get("note"),
                       "posted": (rec.get("posted") or {}).get(p)} for p in plats if p in social.PLATFORMS],
        "calendar": {"state": cal.get("state", "none"), "message": cal.get("message", "")},
        "listen": said_wrong((live or rec).get("link") or ""),
    }  # fmt: skip


def said_wrong(link: str, root: Path = ROOT) -> list[str]:
    """Words the voice check could not get said right (OWNER 2026-12-09, stage 06 `said_wrong`): "listen to these"."""
    run, _, sid = link.partition("|")
    f = root / APP_RUNS / run / "assets.json"
    if not run or not sid or not f.is_file():
        return []
    try:
        return next((a.get("said_wrong") or [] for a in json.loads(f.read_text(encoding="utf-8")).get("shorts", []) if a.get("short_id") == sid), [])
    except (OSError, ValueError):
        return []


def scan(root: Path = ROOT, desktop: Path | None = None) -> dict[str, dict]:
    """The videos in the review folders right now: id -> what we know from the file."""
    shorts = social.finished_shorts(root)
    out = {}
    for key, (folder, kind) in FOLDERS.items():
        d = (desktop or DESKTOP) / folder
        for f in sorted(d.glob("*.mp4")) if d.is_dir() else []:
            p = parse_name(f.name)
            st = f.stat()
            out[item_id(key, f.name)] = {
                "file": str(f), "name": f.name, "folder": key, "folder_label": folder, "kind": kind, "title": p["title"],
                "version": p["version"], "made": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(),
                "size_mb": round(st.st_size / 2**20, 1), "link": _link(p, kind, shorts),
            }  # fmt: skip
    return out


def items(cfg, root: Path = ROOT, desktop: Path | None = None) -> list[dict]:
    """Every video in the folders (newest first), plus ones that left the folder but were reviewed or posted."""
    live, store = scan(root, desktop), _load(root)
    out = [_view(cfg, iid, store.get(iid, {}), it) for iid, it in live.items()]
    out += [_view(cfg, iid, rec, None) for iid, rec in store.items() if iid not in live and rec.get("name")]
    return sorted(out, key=lambda x: x.get("made") or "", reverse=True)


def _snapshot(live: dict) -> dict:
    return {k: live[k] for k in ("name", "folder", "folder_label", "kind", "title", "version", "made", "size_mb", "link")}


def video_path(iid: str, root: Path = ROOT, desktop: Path | None = None) -> Path:
    it = scan(root, desktop).get(iid)
    if not it:
        raise ReviewError("that video is no longer in the folder")
    return Path(it["file"])


def review(cfg, iid: str, verdict: str, comment: str = "", by: str = "", *, root: Path = ROOT, desktop: Path | None = None,
           now: datetime | None = None) -> dict:  # fmt: skip
    """The supervisor's verdict on one video. Returns the item."""
    if verdict not in STATUS_LABEL:
        raise ReviewError(f"verdict must be one of {', '.join(STATUS_LABEL)}")
    comment = str(comment or "").strip()[:4000]
    if verdict in ("changes", "rejected") and not comment:
        raise ReviewError("say what should change (a comment is needed when it is not approved)")
    live = scan(root, desktop).get(iid)
    with _LOCK:
        store = _load(root)
        rec = store.get(iid) or {}
        if not live and not rec:
            raise ReviewError("no such video")
        if live:
            rec.update(_snapshot(live))
        rec.setdefault("reviews", []).append({"at": (now or _now()).isoformat(), "by": str(by or "Supervisor").strip()[:60],
                                              "verdict": verdict, "comment": comment})  # fmt: skip
        rec["status"] = verdict
        store[iid] = rec
        _save(root, store)
    return _view(cfg, iid, rec, live)


def reopen(cfg, iid: str, note: str, by: str = "Shorts Studio", *, root: Path = ROOT, desktop: Path | None = None) -> dict | None:
    """A video fixed after "Needs changes" / "Rejected" goes to "Fixed, check again" with what was done (OWNER 2026-12-08);
    one fixed again before the supervisor looked gets another note. Approved or plain under-review videos are left as they
    are. Returns the item when it was moved."""
    rec = _load(root).get(iid) or {}
    if rec.get("status") not in ("changes", "rejected", FIXED):
        return None
    return review(cfg, iid, FIXED, plain_note(note), by, root=root, desktop=desktop)


def plain_note(text: str) -> str:
    """OWNER 2026-12-08 ("dont use any : apostrophes or grammar things, make it simple"): a fix note has no colons,
    semicolons, quote marks or apostrophes and no "Fixed:" start (the status already says it was fixed)."""
    t = re.sub(r"^\s*fixed\s*[:\-]\s*", "", str(text or ""), flags=re.I)
    t = re.sub(r"[\"'‘’“”`]", "", t)
    t = re.sub(r"\s*[:;]\s*", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t or "Changed after the review."


def set_posted(cfg, iid: str, platform: str, posted: bool, at: str | None = None, *, root: Path = ROOT,
               desktop: Path | None = None, now: datetime | None = None, url: str | None = None, how: str | None = None) -> dict:  # fmt: skip
    """The owner's "posted / not posted" for one platform (the date it went out: today unless given). OWNER 2026-12-07:
    the Today tab's Publish button also keeps the post's link and how it went out (browser / api / by hand)."""
    if platform not in social.PLATFORMS:
        raise ReviewError(f"unknown platform {platform!r}")
    if at and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", at):
        raise ReviewError("the posted date must look like 2026-12-08")
    live = scan(root, desktop).get(iid)
    with _LOCK:
        store = _load(root)
        rec = store.get(iid) or {}
        if not live and not rec:
            raise ReviewError("no such video")
        if live:
            rec.update(_snapshot(live))
        marks = rec.setdefault("posted", {})
        if posted:
            marks[platform] = {"at": at or social.utc_to_et(now or _now()).strftime("%Y-%m-%d"), "marked": (now or _now()).isoformat()}
            marks[platform].update({k: v for k, v in (("url", url), ("how", how)) if v})
        else:
            marks.pop(platform, None)
        store[iid] = rec
        _save(root, store)
    return _view(cfg, iid, rec, live)


# ---------------------------------------------------------------- calendar


def _set_cal(root: Path, iid: str, **cal) -> None:
    with _LOCK:
        store = _load(root)
        rec = store.setdefault(iid, {})
        rec["calendar"] = {**(rec.get("calendar") or {}), **cal}
        _save(root, store)


def add_to_calendar(cfg, iid: str, *, pz: social.Postiz | None = None, root: Path = ROOT, desktop: Path | None = None,
                    now: datetime | None = None, complete: Callable = llm.complete) -> dict:  # fmt: skip
    """An approved video -> a DRAFT per platform of its kind at its next free best time. Never raises: the result is
    kept on the item (calendar.state added | failed) and returned."""
    with _CAL:
        now = now or _now()
        _set_cal(root, iid, state="adding", message="Writing the captions and adding the drafts…")
        done: dict[str, dict] = dict((_load(root).get(iid, {}).get("calendar") or {}).get("platforms") or {})
        try:
            live = scan(root, desktop).get(iid)
            if not live:
                raise ReviewError("the video is no longer in its folder")
            if not live["link"]:
                raise ReviewError("can't tell which Shorts Studio short this file is (its name was changed?), so its "
                                  "captions can't be written: add it from the Content tab instead")  # fmt: skip
            video, sid = live["link"].split("|")
            texts = social.write_texts(cfg, video, sid, root=root, complete=complete)
            pz = pz or social.client(cfg)
            chans = social.channels(pz)
            busy = social.taken(pz, chans, now)
            d = social.run_dir_for(video, root)
            sent = social.sent_record(d, sid)
            media = None
            src = f"{KIND_LABEL.get(live['kind'], 'Short')}: {live['title']}"
            for plat in cfg.social.defaults.get(live["kind"], []):
                if plat in done and done[plat].get("postiz"):
                    continue
                if plat in sent:
                    done[plat] = {"when": sent[plat].get("when"), "note": "this short was already in the calendar"}
                    continue
                if plat not in chans:
                    done[plat] = {"when": None, "note": f"no {social.PLATFORMS[plat]['label']} lane in Postiz yet"}
                    continue
                if media is None:  # the approved file itself, uploaded once
                    up = pz.upload(Path(live["file"]))
                    media = [{"id": up["id"], "path": up["path"], "kind": "video", "name": live["name"]}]
                use = media
                if plat == "instagram":  # OWNER 2026-12-16: Instagram gets 9:16 (a 4:5 project short's 9:16 copy)
                    from pipeline import vertical

                    igf = vertical.for_instagram(Path(live["file"]), root=root)
                    if igf != Path(live["file"]):
                        up = pz.upload(igf)
                        use = [{"id": up["id"], "path": up["path"], "kind": "video", "name": igf.name}]
                when = social.next_slot(cfg, plat, [x["when"] for x in busy[plat]], now)
                text = texts.get("reddit_title", "") if plat == "reddit" else texts.get(plat, "")
                title = texts.get("reddit_title") if plat == "reddit" else texts.get("youtube_title") or live["title"] if plat == "youtube" else None
                post = {"platform": plat, "text": text, "et": social.utc_to_et(when).strftime("%Y-%m-%dT%H:%M"),
                        "title": title, "subreddits": texts.get("subreddits")}  # fmt: skip
                got = social.compose(cfg, [post], use, pz=pz, root=root, source=src)[plat]
                busy[plat].append({"when": when})
                when_l = {k: v for k, v in got.items() if k != "postiz"}
                done[plat] = {"when": when_l, "postiz": got.get("postiz")}
                sent[plat] = {"when": when_l, "text": text, "postiz": got.get("postiz"), "approval": iid}
                social._write_sent(d, sid, sent)  # the Calendar tab and Content screen see it; never added twice
                _set_cal(root, iid, platforms=done)
            added = [f"{social.PLATFORMS[p]['label']} {v['when']['et']}" + (" (already in the calendar)" if v.get("note") else "")
                     for p, v in done.items() if v.get("when")]  # fmt: skip
            notes = [f"{social.PLATFORMS[p]['label']}: {v['note']}" for p, v in done.items() if v.get("note") and not v.get("when")]
            msg = ("In the calendar as drafts: " + "; ".join(added) if added else "Nothing was added") + (". " + "; ".join(notes) if notes else "")
            _set_cal(root, iid, state="added", message=msg, platforms=done)
        except (ReviewError, social.CalendarError, OSError, ValueError, KeyError) as e:
            _set_cal(root, iid, state="failed", message=f"Not added to the calendar: {str(e)[:400]}", platforms=done)
        except Exception as e:  # noqa: BLE001  (a PipelineError from the caption call; never kill the server thread)
            _set_cal(root, iid, state="failed", message=f"Not added to the calendar: {str(e)[:400]}", platforms=done)
    return _load(root).get(iid, {}).get("calendar", {})


def remove_from_calendar(cfg, iid: str, *, pz: social.Postiz | None = None, root: Path = ROOT) -> dict:
    """Approval taken back: delete the drafts this approval added (not ones marked as posted)."""
    with _CAL:
        rec = _load(root).get(iid, {})
        done = dict((rec.get("calendar") or {}).get("platforms") or {})
        posted = rec.get("posted") or {}
        if not any(v.get("postiz") for v in done.values()):
            return rec.get("calendar") or {}
        pz = pz or social.client(cfg)
        kept, gone = [], []
        for plat, v in list(done.items()):
            if not v.get("postiz"):
                continue
            if plat in posted:
                kept.append(social.PLATFORMS[plat]["label"])
                continue
            try:
                for g in v["postiz"]:
                    if isinstance(g, dict) and g.get("postId"):
                        pz._call("DELETE", f"/posts/{g['postId']}")
            except social.CalendarError as e:
                _set_cal(root, iid, state="failed", message=f"Could not take it out of the calendar: {str(e)[:300]}", platforms=done)
                return _load(root)[iid]["calendar"]
            gone.append(social.PLATFORMS[plat]["label"])
            done.pop(plat)
            if rec.get("link"):  # the short may be added again later
                video, sid = rec["link"].split("|")
                try:
                    d = social.run_dir_for(video, root)
                    sent = social.sent_record(d, sid)
                    if (sent.get(plat) or {}).get("approval") == iid:
                        sent.pop(plat)
                        social._write_sent(d, sid, sent)
                except social.CalendarError:
                    pass
        msg = ("Taken out of the calendar: " + ", ".join(gone) if gone else "") + (f" (kept, marked as posted: {', '.join(kept)})" if kept else "")
        _set_cal(root, iid, state="removed" if not done else "added", message=msg.strip(), platforms=done)
        return _load(root)[iid]["calendar"]


# ---------------------------------------------------------------- captions (OWNER 2026-12-04)
# "if my supervisor changes the caption it should also make changes and send it to the content calendar": the
# supervisor edits a video's caption per platform (the gallery). The edit is saved as that short's text for the platform
# (social.save_texts, so a later approval uses it) and, when the video already has a draft there, the draft is
# replaced at the same time slot: the new draft is made first, then the old one deleted (Postiz's public API has no
# edit). A platform marked as posted is never changed.

CAPTION_FIELDS = {  # platform -> (text key, title key): what the supervisor edits
    "instagram": ("instagram", None), "facebook": ("facebook", None), "linkedin": ("linkedin", None), "x": ("x", None),
    "youtube": ("youtube", "youtube_title"), "reddit": (None, "reddit_title"),
}  # fmt: skip


def _post_for(plat: str, texts: dict, et: str) -> dict:
    """The calendar post for one platform from the short's texts (as add_to_calendar builds it)."""
    text = texts.get("reddit_title", "") if plat == "reddit" else texts.get(plat, "")
    title = texts.get("reddit_title") if plat == "reddit" else texts.get("youtube_title") if plat == "youtube" else None
    return {"platform": plat, "text": text, "et": et, "title": title, "subreddits": texts.get("subreddits")}


def _live_link(iid: str, root: Path, desktop: Path | None) -> tuple[dict, str, str]:
    live = scan(root, desktop).get(iid)
    if not live:
        raise ReviewError("that video is no longer in its folder")
    if not live["link"]:
        raise ReviewError("can't tell which Shorts Studio short this file is (its name was changed?), so it has no captions here")
    video, sid = live["link"].split("|")
    return live, video, sid


def captions(cfg, iid: str, *, root: Path = ROOT, desktop: Path | None = None, complete: Callable = llm.complete) -> dict:
    """The video's caption for every platform of its kind (written by Claude the first time, then cached), and whether
    each one is already a draft in the calendar."""
    live, video, sid = _live_link(iid, root, desktop)
    try:
        texts = social.write_texts(cfg, video, sid, root=root, complete=complete, saved_ok=True)
    except social.CalendarError as e:
        raise ReviewError(str(e)) from e
    rec = _load(root).get(iid, {})
    done = (rec.get("calendar") or {}).get("platforms") or {}
    out = []
    for plat in cfg.social.defaults.get(live["kind"], []):
        if plat not in social.PLATFORMS:
            continue
        tk, hk = CAPTION_FIELDS[plat]
        d = done.get(plat) or {}
        text = texts.get(tk, "") if tk else None
        if plat == "x" and text:
            text = social.short_x(text)  # OWNER 2026-12-14: X captions shorter (older ones were written up to 260)
        out.append({"platform": plat, "label": social.PLATFORMS[plat]["label"], "text": text,
                    "title": texts.get(hk, "") if hk else None, "limit": social.PLATFORMS[plat]["limit"],
                    "title_limit": 100 if plat == "youtube" else 200 if plat == "reddit" else None,
                    "in_calendar": bool(d.get("postiz")), "when": d.get("when"), "posted": bool((rec.get("posted") or {}).get(plat)),
                    **({"subreddits": list(texts.get("subreddits") or [])} if plat == "reddit" else {})})  # fmt: skip
    # Reddit's title + subreddits even when Reddit isn't one of its kind's platforms (Today's one-click "Post on Reddit")
    reddit = {"title": texts.get("reddit_title", ""), "subreddits": list(texts.get("subreddits") or [])}
    # and X's text for the same reason (OWNER 2026-12-10, "can we have a button for twitter/ as well")
    return {"id": iid, "platforms": out, "edits": rec.get("caption_edits", []), "reddit": reddit, "x": texts.get("x", ""),
            "instagram": texts.get("instagram") or texts.get("facebook") or texts.get("linkedin") or "",  # Today > Instagram
            "youtube": {"title": texts.get("youtube_title", ""), "text": texts.get("youtube", "")}}  # Today > YouTube


def set_caption(cfg, iid: str, platform: str, text: str | None = None, title: str | None = None, by: str = "", *,
                pz: social.Postiz | None = None, root: Path = ROOT, desktop: Path | None = None, now: datetime | None = None,
                complete: Callable = llm.complete) -> dict:  # fmt: skip
    """Save the supervisor's caption for one platform; if that platform already has a draft of this video, replace it
    (same time) so the calendar shows the new text. Returns {platform, saved, calendar: updated|saved|posted, message}."""
    live, video, sid = _live_link(iid, root, desktop)
    if platform not in cfg.social.defaults.get(live["kind"], []) or platform not in CAPTION_FIELDS:
        raise ReviewError(f"{platform} is not one of this video's platforms")
    tk, hk = CAPTION_FIELDS[platform]
    new = {}
    if tk:
        new[tk] = str(text or "").strip()
        if not new[tk]:
            raise ReviewError("the caption is empty")
    if hk and title is not None:
        new[hk] = " ".join(str(title).split())
        if not new[hk]:
            raise ReviewError("the title is empty")
    try:
        texts = {**social.write_texts(cfg, video, sid, root=root, complete=complete, saved_ok=True), **new}
    except social.CalendarError as e:
        raise ReviewError(str(e)) from e
    post = _post_for(platform, texts, "2000-01-01T00:00")
    probs = social.compose_problems(post, [{"kind": "video", "path": live["file"]}])
    if hk and len(texts.get(hk, "")) > (100 if platform == "youtube" else 200):
        probs.append(f"{social.PLATFORMS[platform]['label']}: the title is too long")
    if hk and "#" in texts.get(hk, ""):
        probs.append(f"{social.PLATFORMS[platform]['label']}: no hashtags in the title")
    if platform == "x" and len(texts.get("x", "")) > social.X_MAX:  # OWNER 2026-12-14: X captions shorter
        probs.append(f"X: {len(texts['x'])} characters, keep it at most {social.X_MAX}")
    if probs:
        raise ReviewError("; ".join(probs))
    with _CAL:
        social.save_texts(video, sid, new, root=root)
        with _LOCK:
            store = _load(root)
            rec = store.setdefault(iid, {})
            rec.update(_snapshot(live))
            rec.setdefault("caption_edits", []).append({"at": (now or _now()).isoformat(), "by": str(by or "Supervisor").strip()[:60],
                                                        "platform": platform})  # fmt: skip
            _save(root, store)
        rec = _load(root).get(iid, {})
        done = dict((rec.get("calendar") or {}).get("platforms") or {})
        cur = done.get(platform) or {}
        lab = social.PLATFORMS[platform]["label"]
        if not cur.get("postiz"):
            msg = "Saved. It goes into the calendar with this caption when the video is approved." if rec.get("status") != "approved" \
                else f"Saved. {lab} has no draft of this video in the calendar, so nothing else changed."
            return {"platform": platform, "saved": True, "calendar": "saved", "message": msg}
        if (rec.get("posted") or {}).get(platform):
            return {"platform": platform, "saved": True, "calendar": "posted",
                    "message": f"Saved, but {lab} is marked as posted, so the calendar post was not changed."}
        if not (cur.get("when") or {}).get("et_input"):
            raise ReviewError("the calendar draft has no time on record: approve the video again")
        try:
            pz = pz or social.client(cfg)
            when = _replace_draft(cfg, iid, live, video, sid, platform, texts, cur, _upload(pz, live), pz, root, "caption edited")
        except social.CalendarError as e:
            raise ReviewError(f"saved, but the calendar draft could not be updated: {str(e)[:300]}") from e
        return {"platform": platform, "saved": True, "calendar": "updated", "message": f"Saved and updated in the calendar: {lab} {when.get('et', '')}"}


def _upload(pz, live: dict) -> list[dict]:
    up = pz.upload(Path(live["file"]))
    return [{"id": up["id"], "path": up["path"], "kind": "video", "name": live["name"]}]


def _replace_draft(cfg, iid: str, live: dict, video: str, sid: str, platform: str, texts: dict, cur: dict, media: list[dict], pz,
                   root: Path, why: str) -> dict:  # fmt: skip
    """One platform's draft of this video made again at the same time (new draft first, then the old one deleted:
    Postiz's public API has no edit), recorded on the item and in the short's sent record. Returns its `when`."""
    et = (cur.get("when") or {}).get("et_input")
    got = social.compose(cfg, [_post_for(platform, texts, et)], media, pz=pz, root=root,
                         source=f"{KIND_LABEL.get(live['kind'], 'Short')}: {live['title']} ({why})")[platform]  # fmt: skip
    for g in cur.get("postiz") or []:  # the new draft is in: now the old one goes
        if isinstance(g, dict) and g.get("postId"):
            try:
                pz._call("DELETE", f"/posts/{g['postId']}")
            except social.CalendarError:
                pass  # already gone
    when = {k: v for k, v in got.items() if k != "postiz"}
    with _LOCK:
        store = _load(root)
        rec = store.setdefault(iid, {})
        cal = rec.setdefault("calendar", {})
        cal.setdefault("platforms", {})[platform] = {"when": when, "postiz": got.get("postiz")}
        _save(root, store)
    d = social.run_dir_for(video, root)
    sent = social.sent_record(d, sid)
    sent[platform] = {"when": when, "text": texts.get("reddit_title", "") if platform == "reddit" else texts.get(platform, ""),
                      "postiz": got.get("postiz"), "approval": iid}  # fmt: skip
    social._write_sent(d, sid, sent)
    return when


def swap_video(cfg, iid: str, *, pz: social.Postiz | None = None, root: Path = ROOT, desktop: Path | None = None,
               complete: Callable = llm.complete) -> dict:  # fmt: skip
    """OWNER 2026-12-04 (the supervisor edits videos in Postiz > Videos; "swap the video"): every draft of this video in
    the calendar that is not marked posted gets the edited file, at the same time with the same text. Never raises:
    returns {swapped: [...], failed: [...], message}."""
    try:
        live, video, sid = _live_link(iid, root, desktop)
    except ReviewError as e:
        return {"swapped": [], "failed": [], "message": str(e)}
    with _CAL:
        rec = _load(root).get(iid, {})
        done = (rec.get("calendar") or {}).get("platforms") or {}
        todo = [p for p, d in done.items() if (d or {}).get("postiz") and (d.get("when") or {}).get("et_input")
                and not (rec.get("posted") or {}).get(p)]  # fmt: skip
        if not todo:
            return {"swapped": [], "failed": [], "message": "Not in the calendar: nothing to swap."}
        swapped, failed = [], []
        try:
            texts = social.write_texts(cfg, video, sid, root=root, complete=complete)
            pz = pz or social.client(cfg)
            media = _upload(pz, live)
        except social.CalendarError as e:
            return {"swapped": [], "failed": todo, "message": f"The calendar drafts still have the old video: {str(e)[:200]}"}
        for plat in todo:
            try:
                _replace_draft(cfg, iid, live, video, sid, plat, texts, done[plat], media, pz, root, "edited video")
                swapped.append(plat)
            except social.CalendarError:
                failed.append(plat)
        lab = ", ".join(social.PLATFORMS[p]["label"] for p in swapped)
        msg = (f"The calendar drafts now have the edited video ({lab})." if swapped else "") +               (f" Could not swap: {', '.join(social.PLATFORMS[p]['label'] for p in failed)}." if failed else "")
        return {"swapped": swapped, "failed": failed, "message": msg.strip()}


def summary(views: list[dict]) -> dict:
    """Counts for the screens' headers."""
    c = {k: 0 for k in STATUS_LABEL}
    for v in views:
        if v["present"]:
            c[v["status"]] = c.get(v["status"], 0) + 1
    c["to_post"] = sum(1 for v in views if v["status"] == "approved" for p in v["platforms"] if not p["posted"])
    c["posted"] = sum(1 for v in views for p in v["platforms"] if p["posted"])
    return c


def after_review(cfg, iid: str, verdict: str, *, root: Path = ROOT, desktop: Path | None = None, **kw) -> dict:
    """Run in a thread after a verdict: approved -> into the calendar; taken back -> out of it."""
    if verdict == "approved":
        return add_to_calendar(cfg, iid, root=root, desktop=desktop, **kw)
    return remove_from_calendar(cfg, iid, root=root, pz=kw.get("pz"))
