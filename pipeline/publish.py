"""The "Today" tab: what the owner has to post today, by hand.

OWNER 2026-12-09 ("remove the automated posting, I will post them myself; I just want an option for posted so that I
don't post the video twice, and it tells me posting is done for LinkedIn, YouTube, Reddit"): nothing posts by itself.
The Chrome / Playwright poster and the YouTube API upload were taken out of the app (their code is kept, unused, in
C:/posting-automation/removed-from-app-2026-12-09). The tab lists approved videos whose calendar time is late, today or
tomorrow, one row per platform, with the caption, "Copy caption & open <platform>", "Download video" and "Mark posted";
every row also says which of that video's platforms are posted already. The posted mark is the Timeline's
(`approvals.set_posted`), so a platform marked posted leaves the list and is never offered again. Served by the app
server (127.0.0.1:8765) only: never on the public site.

The ONE exception (OWNER 2026-12-09, after setting up a Google API client): YouTube can be uploaded from the Today
tab through the official YouTube Data API (pipeline/youtube.py), only when the owner clicks "Post on YouTube" and
confirms; it is then marked posted with its link. A new Google project's uploads stay private until Google's audit.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pipeline import ROOT, analytics, approvals, social, youtube

# where "Copy caption & open" goes (the page fills in the text itself where the platform allows it)
COMPOSE = {
    "instagram": "https://www.instagram.com/",
    "facebook": "https://www.facebook.com/",
    "reddit": "https://www.reddit.com/submit",
    "linkedin": "https://www.linkedin.com/feed/?shareActive=true",
    "x": "https://x.com/compose/post",
    "youtube": "https://www.youtube.com/upload",
}
YT_PRIVACY = "public"  # what we ask for; an unverified Google project gets private until its audit
YT_CATEGORY = "28"  # Science & Technology
_YT_LOCK = threading.Lock()
_FB_LOCK = threading.Lock()
# OWNER 2026-12-10 ("just a button which I click and the posting happens ... for yt and facebook (using the playwright)"):
# Facebook goes up through Chrome with the owner's saved sign-in (pipeline/fb_post.cjs), ONE video per click, to the
# owner's profile, with the AI label. Never scheduled, never several at once.
FB_PROFILE = Path("C:/posting-automation/data/chrome-profile")
FB_SCRIPT = ROOT / "pipeline" / "fb_post.cjs"
X_SCRIPT = ROOT / "pipeline" / "x_post.cjs"  # OWNER 2026-12-10 "can we have a button for twitter/ as well"
X_MAX_S = 140  # X takes videos up to 2:20 on a normal account
REDDIT_SCRIPT = ROOT / "pipeline" / "reddit_post.cjs"  # OWNER 2026-12-10 "add a button for reddit as well same as facebook"
_SUB = re.compile(r"^(profile|[A-Za-z0-9_]{2,21})$")
FB_TIMEOUT_S = 15 * 60


class PublishError(Exception):
    """Something the owner can act on."""


def allowed(content_type: str, origin: str, host: str) -> bool:
    """A POST that changes posting state must come from Shorts Studio's own page on this PC: JSON (another site's form
    or no-CORS request can't send that without asking first), a local Host (no DNS rebinding) and, if sent, our own
    Origin. (Also used by the Reddit and news routes.)"""
    from urllib.parse import urlparse

    return ("application/json" in (content_type or "") and host.rsplit(":", 1)[0] in ("127.0.0.1", "localhost")
            and (not origin or urlparse(origin).netloc == host))  # fmt: skip


def _local_day(utc_iso: str) -> datetime:
    return datetime.fromisoformat(utc_iso.replace("Z", "+00:00")).astimezone()


INSTAGRAM_KINDS = ("lesson", "project")  # OWNER 2026-12-16: Today > Instagram lists these (educational + LinkedIn project)


def _ig_state(v: dict, desktop: Path | None) -> str | None:
    """'same' | 'ready' | 'making' | 'none': the 9:16 copy an Instagram row downloads (pipeline/vertical.py)."""
    from pipeline import gallery, vertical

    f = gallery.find(v.get("folder") or "", v.get("name") or "", desktop) if v.get("folder") in gallery.SECTIONS else None
    return vertical.state(f) if f else None


def today(cfg, *, root: Path = ROOT, desktop: Path | None = None, now: datetime | None = None, captions=None) -> dict:
    """Approved videos per platform: late (planned before today, not posted), today, tomorrow, and posted today.
    Each row carries `status`: every platform of that video and whether it is posted."""
    now = (now or datetime.now(timezone.utc)).astimezone()
    day = now.date()
    captions = captions or (lambda iid: approvals.captions(cfg, iid, root=root, desktop=desktop))
    groups: dict[str, list] = {"late": [], "today": [], "tomorrow": [], "done": []}
    texts_cache: dict[str, dict] = {}
    for v in approvals.items(cfg, root, desktop):
        if not v["present"] or v["status"] != "approved":  # OWNER 2026-12-09: approved videos only
            continue
        status = [{"platform": p["id"], "label": p["label"], "posted": bool(p.get("posted"))} for p in v["platforms"]]
        for p in v["platforms"]:
            when, posted = p.get("when") or {}, p.get("posted")
            if posted:
                if posted.get("marked") and _local_day(posted["marked"]).date() == day:
                    grp = "done"
                else:
                    continue
            elif not when.get("utc"):
                continue
            else:
                d = _local_day(when["utc"]).date()
                grp = "late" if d < day else "today" if d == day else "tomorrow" if d == day + timedelta(days=1) else None
                if not grp:
                    continue
            if v["id"] not in texts_cache:
                try:
                    got = captions(v["id"])
                    texts_cache[v["id"]] = {c["platform"]: c for c in got["platforms"]}
                    texts_cache[v["id"]].setdefault("reddit", got.get("reddit") or {})
                except approvals.ReviewError as e:
                    texts_cache[v["id"]] = {"_error": str(e)}
            cap = texts_cache[v["id"]].get(p["id"]) or {}
            groups[grp].append({
                "id": v["id"], "title": v["title"], "kind": v["kind"], "kind_label": v["kind_label"], "name": v["name"],
                "platform": p["id"], "label": p["label"], "when": when or None, "posted": posted or None,
                "text": cap.get("text"), "post_title": cap.get("title"), "limit": cap.get("limit"),
                "text_error": texts_cache[v["id"]].get("_error"), "compose": COMPOSE.get(p["id"], ""), "status": status,
                "subreddits": cap.get("subreddits") if p["id"] == "reddit" else None,
                "ig": _ig_state(v, desktop) if p["id"] == "instagram" else None,  # OWNER 2026-12-16: Instagram gets 9:16
            })  # fmt: skip
    for k in ("late", "today", "tomorrow"):
        groups[k].sort(key=lambda r: (r["when"] or {}).get("utc", ""))
    # OWNER 2026-12-10 ("add post on youtube for every approved video"): every approved video not on YouTube yet,
    # whatever its kind's platforms are; one with a YouTube row above already has the button there
    has_row = {r["id"] for k in ("late", "today", "tomorrow") for r in groups[k] if r["platform"] == "youtube"}
    not_on_yt = [{"id": v["id"], "title": v["title"], "kind": v["kind"], "kind_label": v["kind_label"], "name": v["name"],
                  "status": [{"platform": p["id"], "label": p["label"], "posted": bool(p.get("posted"))} for p in v["platforms"]]}
                 for v in approvals.items(cfg, root, desktop)
                 if v["present"] and v["status"] == "approved" and v["id"] not in has_row
                 and not any(p["id"] == "youtube" and p.get("posted") for p in v["platforms"])]  # fmt: skip
    has_fb = {r["id"] for k in ("late", "today", "tomorrow") for r in groups[k] if r["platform"] == "facebook"}
    not_on_fb = [{"id": v["id"], "title": v["title"], "kind": v["kind"], "kind_label": v["kind_label"], "name": v["name"],
                  "status": [{"platform": p["id"], "label": p["label"], "posted": bool(p.get("posted"))} for p in v["platforms"]]}
                 for v in approvals.items(cfg, root, desktop)
                 if v["present"] and v["status"] == "approved" and v["id"] not in has_fb
                 and not any(p["id"] == "facebook" and p.get("posted") for p in v["platforms"])]  # fmt: skip
    has_rd = {r["id"] for k in ("late", "today", "tomorrow") for r in groups[k] if r["platform"] == "reddit"}
    def subs(iid):  # the short's suggested subreddits, for the "Post on Reddit" picker
        if iid not in texts_cache:
            try:
                got = captions(iid)
                texts_cache[iid] = {c["platform"]: c for c in got["platforms"]}
                texts_cache[iid].setdefault("reddit", got.get("reddit") or {})
            except approvals.ReviewError as e:
                texts_cache[iid] = {"_error": str(e)}
        return (texts_cache[iid].get("reddit") or {}).get("subreddits") or []

    not_on_rd = [{"id": v["id"], "title": v["title"], "kind": v["kind"], "kind_label": v["kind_label"], "name": v["name"],
                  "subreddits": subs(v["id"]), "status": [{"platform": p["id"], "label": p["label"], "posted": bool(p.get("posted"))} for p in v["platforms"]]}
                 for v in approvals.items(cfg, root, desktop)
                 if v["present"] and v["status"] == "approved" and v["id"] not in has_rd
                 and not any(p["id"] == "reddit" and p.get("posted") for p in v["platforms"])]  # fmt: skip
    has_x = {r["id"] for k in ("late", "today", "tomorrow") for r in groups[k] if r["platform"] == "x"}
    not_on_x = [{"id": v["id"], "title": v["title"], "kind": v["kind"], "kind_label": v["kind_label"], "name": v["name"],
                 "status": [{"platform": p["id"], "label": p["label"], "posted": bool(p.get("posted"))} for p in v["platforms"]]}
                for v in approvals.items(cfg, root, desktop)
                if v["present"] and v["status"] == "approved" and v["id"] not in has_x
                and not any(p["id"] == "x" and p.get("posted") for p in v["platforms"])]  # fmt: skip
    # OWNER 2026-12-16 ("I JUST WANT THE EDUCATIONAL AND THE PROJECT VIDEOS ... A NEW TAB IN TODAYS WHICH WOULD SHOW ME
    # INSTAGRAM VIDEOS SO THAT I CAN POST THEM"): every approved lesson and project video, 9:16 (pipeline/vertical.py),
    # with its Instagram caption; posted ones (newest first) can be undone
    # OWNER 2026-12-23 ("the same nine ratio sixteen option for youtube shorts ... a new tab for youtube"): the same list
    # for YouTube Shorts, with its YouTube title + description (youtube_texts)
    def vertical_list(plat: str) -> list[dict]:
        out = []
        for v in approvals.items(cfg, root, desktop):
            if not (v["present"] and v["status"] == "approved" and v["kind"] in INSTAGRAM_KINDS):
                continue
            title, err = None, None
            try:
                got = captions(v["id"])
            except approvals.ReviewError as e:
                got, err = {}, str(e)
            if plat == "youtube":
                title, text = youtube_texts(v, _with_youtube(got))
            else:
                text = got.get(plat) or ""
            mark = next((p.get("posted") for p in v["platforms"] if p["id"] == plat), None)
            out.append({"id": v["id"], "title": v["title"], "kind": v["kind"], "kind_label": v["kind_label"], "name": v["name"],
                        "post_title": title, "text": text, "text_error": err, "ig": _ig_state(v, desktop), "posted": mark or None,
                        "status": [{"platform": p["id"], "label": p["label"], "posted": bool(p.get("posted"))} for p in v["platforms"]]})  # fmt: skip
        return [r for r in out if not r["posted"]] + sorted((r for r in out if r["posted"]), key=lambda r: r["posted"].get("at") or "", reverse=True)

    insta, yt_shorts = vertical_list("instagram"), vertical_list("youtube")
    return {"day": now.strftime("%A %d %B").replace(" 0", " "), "groups": groups, "not_on_youtube": not_on_yt, "not_on_x": not_on_x,
            "instagram": insta, "youtube_shorts": yt_shorts,
            "not_on_facebook": not_on_fb, "not_on_reddit": not_on_rd, "youtube": youtube.status(root), "views": views(root),
            "facebook": facebook_status(), "reddit": facebook_status(script=REDDIT_SCRIPT), "x": facebook_status(script=X_SCRIPT)}


YT_FALLBACK = ("linkedin", "facebook", "instagram", "x", "reddit")  # whose text a video without YouTube texts uses


def youtube_texts(view: dict, caps: list[dict]) -> tuple[str, str]:
    """Title (<= 100 characters) and description (<= 5000) for YouTube: the short's YouTube texts, else (a video whose
    kind doesn't go to YouTube) its title and the first other platform's post text."""
    by = {c["platform"]: c for c in caps}
    yt = by.get("youtube") or {}
    title = " ".join((yt.get("title") or "").split()) or " ".join((view["title"] or view["name"]).split())
    text = yt.get("text") or next((by[p]["text"] for p in YT_FALLBACK if (by.get(p) or {}).get("text")), "") or title
    text = text.replace("<", "").replace(">", "")  # YouTube refuses angle brackets in titles and descriptions
    title = title.replace("<", "").replace(">", "")
    return (title if len(title) <= 100 else title[:99].rstrip() + "…"), text[:5000]


def _with_youtube(got: dict) -> list[dict]:
    """The captions' platforms plus the short's own YouTube texts when YouTube isn't one of its kind's platforms."""
    caps = list(got.get("platforms") or [])
    yt = got.get("youtube") or {}
    if not any(c["platform"] == "youtube" for c in caps) and (yt.get("title") or yt.get("text")):
        caps.append({"platform": "youtube", "title": yt.get("title") or "", "text": yt.get("text") or ""})
    return caps


def _phone_file(iid: str, root: Path, desktop: Path | None) -> Path:
    """OWNER 2026-12-27 ("rerender all of the videos ... for mobile phones so that it fits"; chose "phone-fit version
    everywhere"): every Post button uploads the phone-fit 9:16 copy (made now when missing, ~1 min), else the video itself
    (no design to make one from: a self video, an older short)."""
    from pipeline import vertical

    return vertical.for_instagram(approvals.video_path(iid, root, desktop), root=root)


def post_youtube(cfg, iid: str, *, root: Path = ROOT, desktop: Path | None = None, captions=None, upload=youtube.upload) -> dict:
    """Upload one approved video to YouTube (the owner clicked "Post on YouTube" and confirmed). Marks it posted with
    its link. Returns {url, privacy, note}."""
    captions = captions or (lambda i: approvals.captions(cfg, i, root=root, desktop=desktop))
    view = next((v for v in approvals.items(cfg, root, desktop) if v["id"] == iid), None)
    if not view or not view["present"]:
        raise PublishError("that video is no longer in its folder")
    if view["status"] != "approved":
        raise PublishError("only an approved video can be posted")
    plat = next((p for p in view["platforms"] if p["id"] == "youtube"), None) or {}
    if plat.get("posted"):
        raise PublishError("this video is already marked posted on YouTube")
    try:
        caps = _with_youtube(captions(iid))
    except approvals.ReviewError:
        caps = []  # no texts yet: its title is used
    title, text = youtube_texts(view, caps)
    if not _YT_LOCK.acquire(blocking=False):
        raise PublishError("another YouTube upload is running; wait for it to finish")
    try:
        tags = [t.lstrip("#") for t in re.findall(r"#\w+", text)][:15]
        f = _phone_file(iid, root, desktop)  # OWNER 2026-12-23 / 12-27: the phone-fit 9:16 copy, every kind
        out = upload(f, title, text, tags=tags, privacy=YT_PRIVACY, category=YT_CATEGORY, root=root)
        approvals.set_posted(cfg, iid, "youtube", True, root=root, desktop=desktop, url=out["url"], how="api")
    finally:
        _YT_LOCK.release()
    note = "" if out["privacy"] == YT_PRIVACY else (
        f"YouTube made it {out['privacy']}: a new Google project's uploads stay private until Google's audit. "
        "Switch it to Public in YouTube Studio.")
    return {"url": out["url"], "privacy": out["privacy"], "note": note}


FB_FALLBACK = ("instagram", "linkedin", "x", "reddit")  # whose text a video without a Facebook text uses


def facebook_status(profile: Path | None = None, script: Path | None = None) -> dict:
    """Can "Post on Facebook" run on this PC? (the saved Chrome sign-in and the poster are there)"""
    profile, script = profile or FB_PROFILE, script or FB_SCRIPT
    if not script.exists():
        return {"ready": False, "why": "the poster is missing"}
    if not profile.exists():
        return {"ready": False, "why": "the posting Chrome with your sign-ins is missing"}
    return {"ready": True, "busy": _FB_LOCK.locked()}


def facebook_text(view: dict, caps: list[dict]) -> str:
    """The video's Facebook caption, else another platform's post text, else its title."""
    by = {c["platform"]: c for c in caps}
    return next((by[p]["text"] for p in ("facebook", *FB_FALLBACK) if (by.get(p) or {}).get("text")), "") or view["title"] or view["name"]


def _run_fb(job: Path, script: Path | None = None) -> list[dict]:
    """Run a browser poster (Facebook by default); returns every JSON line it printed."""
    try:
        out = subprocess.run(["node", str(script or FB_SCRIPT), str(job)], capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=FB_TIMEOUT_S, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b"").decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        out += "\n" + json.dumps({"ok": False, "error": "it took longer than 15 minutes"})
    lines = []
    for ln in out.splitlines():
        try:
            lines.append(json.loads(ln))
        except ValueError:
            pass
    return lines


def post_facebook(cfg, iid: str, *, root: Path = ROOT, desktop: Path | None = None, captions=None, run=_run_fb,
                  profile: Path | None = None) -> dict:
    """Post one approved video to the owner's Facebook profile (the owner clicked "Post on Facebook" and confirmed).
    Once the poster clicked Post it counts as posted, even if the link can't be found, so it is never posted twice."""
    captions = captions or (lambda i: approvals.captions(cfg, i, root=root, desktop=desktop))
    view = next((v for v in approvals.items(cfg, root, desktop) if v["id"] == iid), None)
    if not view or not view["present"]:
        raise PublishError("that video is no longer in its folder")
    if view["status"] != "approved":
        raise PublishError("only an approved video can be posted")
    if any(p["id"] == "facebook" and p.get("posted") for p in view["platforms"]):
        raise PublishError("this video is already marked posted on Facebook")
    st = facebook_status(profile)
    if not st["ready"]:
        raise PublishError(st["why"])
    try:
        caps = captions(iid)["platforms"]
    except approvals.ReviewError:
        caps = []
    text = facebook_text(view, caps)
    if not _FB_LOCK.acquire(blocking=False):
        raise PublishError("another Facebook or Reddit post is running; wait for it to finish")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            job = Path(tmp) / "job.json"
            job.write_text(json.dumps({"video": str(_phone_file(iid, root, desktop)), "text": text,
                                       "profile": str(profile or FB_PROFILE)}), encoding="utf-8")
            lines = run(job)
        done = next((x for x in lines if x.get("ok") is True), None)
        clicked = any(x.get("step") == "posting" for x in lines)
        if not done and not clicked:
            err = next((x.get("error") for x in reversed(lines) if x.get("ok") is False), "") or "the poster stopped"
            raise PublishError(f"Not posted: {err}")
        url = (done or {}).get("url") or "https://www.facebook.com/me"
        approvals.set_posted(cfg, iid, "facebook", True, root=root, desktop=desktop, url=url, how="browser")
    finally:
        _FB_LOCK.release()
    note = "" if done else "Post was clicked but the poster stopped after it: check your profile. It is marked posted so it won't go up twice."
    return {"url": url, "note": note}


def reddit_choices(view: dict, caps: list[dict], extra: dict | None = None) -> tuple[str, list[str]]:
    """The Reddit title (the short's Reddit title, else its title; <= 300 characters) and its suggested subreddits.
    extra = captions()["reddit"]: the same for a kind whose platforms don't include Reddit."""
    rd = next((c for c in caps if c["platform"] == "reddit"), None) or extra or {}
    title = " ".join((rd.get("title") or view["title"] or view["name"]).split())[:300]
    return title, [str(x).strip().removeprefix("r/") for x in (rd.get("subreddits") or []) if str(x).strip()]


def post_reddit(cfg, iid: str, subreddit: str, *, root: Path = ROOT, desktop: Path | None = None, captions=None,
                run=None, profile: Path | None = None, dry: bool = False) -> dict:
    """Post one approved video to ONE subreddit (or "profile" = the owner's own Reddit profile), after the owner
    clicked "Post on Reddit", picked where and confirmed. Same rules as Facebook: one at a time (the same Chrome), never
    twice, and once Post was clicked it counts as posted. The poster stops (nothing posted) when the community's rules
    ban AI-made content, it needs a flair, or it takes no videos."""
    sub = str(subreddit or "").strip().removeprefix("r/").removeprefix("/r/")
    if sub.lower() in ("profile", "u/me", "me", "my profile"):
        sub = "profile"
    if not _SUB.match(sub):
        raise PublishError("give a subreddit name like dataengineering, or profile for your own Reddit profile")
    captions = captions or (lambda i: approvals.captions(cfg, i, root=root, desktop=desktop))
    view = next((v for v in approvals.items(cfg, root, desktop) if v["id"] == iid), None)
    if not view or not view["present"]:
        raise PublishError("that video is no longer in its folder")
    if view["status"] != "approved":
        raise PublishError("only an approved video can be posted")
    if any(p["id"] == "reddit" and p.get("posted") for p in view["platforms"]):
        raise PublishError("this video is already marked posted on Reddit")
    st = facebook_status(profile, REDDIT_SCRIPT)
    if not st["ready"]:
        raise PublishError(st["why"])
    try:
        got = captions(iid)
        caps, extra = got["platforms"], got.get("reddit")
    except approvals.ReviewError:
        caps, extra = [], None
    title, _ = reddit_choices(view, caps, extra)
    if not _FB_LOCK.acquire(blocking=False):  # the same Chrome profile as Facebook: one browser post at a time
        raise PublishError("another Facebook or Reddit post is running; wait for it to finish")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            job = Path(tmp) / "job.json"
            job.write_text(json.dumps({"video": str(_phone_file(iid, root, desktop)), "title": title, "subreddit": sub,
                                       "profile": str(profile or FB_PROFILE), "dry": dry}), encoding="utf-8")
            lines = (run or (lambda j: _run_fb(j, REDDIT_SCRIPT)))(job)
        done = next((x for x in lines if x.get("ok") is True), None)
        clicked = any(x.get("step") == "posting" for x in lines)
        if not done and not clicked:
            err = next((x.get("error") for x in reversed(lines) if x.get("ok") is False), "") or "the poster stopped"
            raise PublishError(f"Not posted: {err}")
        if dry:
            return {"url": "", "note": f"Check passed: {(done or {}).get('where') or sub} would take it. Nothing was posted."}
        where = "your profile" if sub == "profile" else f"r/{sub}"
        url = (done or {}).get("url") or "https://www.reddit.com/"
        approvals.set_posted(cfg, iid, "reddit", True, root=root, desktop=desktop, url=url, how="browser")
    finally:
        _FB_LOCK.release()
    note = "" if done else f"Post was clicked in {where} but the poster stopped after it: check Reddit. It is marked posted so it won't go up twice."
    return {"url": url, "where": where, "note": note}


def views(root: Path = ROOT) -> dict:
    """OWNER 2026-12-10 ("add the views to the today tab too"): each short's YouTube views / likes / comments, from the
    numbers the Analytics page saved (pipeline/analytics.py). {"updated": iso, "by_id": {short id: {...}}}"""
    d = analytics.load(root)
    by = {v["short"]["short_id"]: {"views": v["views"], "likes": v["likes"], "comments": v["comments"], "url": v["url"]}
          for v in d.get("videos") or [] if v.get("short")}
    return {"updated": d.get("fetched") or "", "by_id": by}

def x_text(view: dict, caps: list[dict], extra: str = "") -> str:
    """The short's X post (its X caption, else the X text written for it), else its title; <= social.X_MAX characters."""
    by = {c["platform"]: c for c in caps}
    text = (by.get("x") or {}).get("text") or extra or view["title"] or view["name"]
    return social.short_x(text)


def _seconds(video: Path) -> float:
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video)],
                             capture_output=True, text=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        return float(out.strip() or 0)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0.0


def post_x(cfg, iid: str, *, root: Path = ROOT, desktop: Path | None = None, captions=None, run=None,
           profile: Path | None = None, dry: bool = False, seconds=_seconds) -> dict:
    """Post one approved video to the owner's X account (the owner clicked "Post on X" and confirmed). Same rules as
    Facebook: one browser post at a time (the same Chrome), never twice, and once Post was clicked it counts as posted
    (unless X said right away that it failed)."""
    view = next((v for v in approvals.items(cfg, root, desktop) if v["id"] == iid), None)
    if not view or not view["present"]:
        raise PublishError("that video is no longer in its folder")
    if view["status"] != "approved":
        raise PublishError("only an approved video can be posted")
    if any(p["id"] == "x" and p.get("posted") for p in view["platforms"]):
        raise PublishError("this video is already marked posted on X")
    st = facebook_status(profile, X_SCRIPT)
    if not st["ready"]:
        raise PublishError(st["why"])
    video = _phone_file(iid, root, desktop)
    if seconds(video) > X_MAX_S:
        raise PublishError(f"X takes videos up to {X_MAX_S // 60}:{X_MAX_S % 60:02d}; this one is longer: post it by hand with a shorter cut")
    captions = captions or (lambda i: approvals.captions(cfg, i, root=root, desktop=desktop))
    try:
        got = captions(iid)
        caps, extra = got["platforms"], got.get("x") or ""
    except approvals.ReviewError:
        caps, extra = [], ""
    text = x_text(view, caps, extra)
    if not _FB_LOCK.acquire(blocking=False):  # the same Chrome profile as Facebook / Reddit: one browser post at a time
        raise PublishError("another Facebook, Reddit or X post is running; wait for it to finish")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            job = Path(tmp) / "job.json"
            job.write_text(json.dumps({"video": str(video), "text": text, "profile": str(profile or FB_PROFILE), "dry": dry}), encoding="utf-8")
            lines = (run or (lambda j: _run_fb(j, X_SCRIPT)))(job)
        done = next((x for x in lines if x.get("ok") is True), None)
        refused = next((x for x in lines if x.get("ok") is False and x.get("clicked")), None)
        clicked = any(x.get("step") == "posting" for x in lines)
        if refused or (not done and not clicked):
            err = (refused or {}).get("error") or next((x.get("error") for x in reversed(lines) if x.get("ok") is False), "") or "the poster stopped"
            raise PublishError(f"Not posted: {err}")
        if dry:
            return {"url": "", "note": "Check passed: X would take it. Nothing was posted."}
        url = (done or {}).get("url") or "https://x.com/home"
        approvals.set_posted(cfg, iid, "x", True, root=root, desktop=desktop, url=url, how="browser")
    finally:
        _FB_LOCK.release()
    note = "" if done else "Post was clicked but the poster stopped after it: check X. It is marked posted so it won't go up twice."
    return {"url": url, "note": note}
