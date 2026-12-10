"""The supervisor edits a video inside the content calendar (OWNER 2026-12-04, pipeline/video_edit.py): text, captions,
cut, colours, pictures, describe changes (Claude, mocked), the spoken words (a remake), and the calendar swap.
No real Claude, no render, no Postiz."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_approvals import NOW, TEXTS, FakePostiz, fake_complete  # noqa: E402

from pipeline import approvals, gallery, house, social, video_edit  # noqa: E402
from pipeline.schemas.house import EditSuggestion  # noqa: E402

VID, SID = "pjcd6cf51f0", "s01"
NAME = "How RAG lets AI read your documents - s01 (pjcd6cf51f0).mp4"
PAL = {"bg": "#F4F1EA", "ink": "#1D2128", "accent": "#2F6FDE", "muted": "#9AA0AB", "card": "#FFFFFF"}


def _scene(n, a, b, device, **kw):
    return {"scene": n, "start": a, "end": b, "device": device, "captions": kw.pop("captions", []), "sfx": [], **kw}


PLAN = {
    "look": {"name": "Blue Marker", "palette": PAL, "art_style": "doodle", "captions": "highlight", "caption_case": "sentence"},
    "art": [{"id": "lib", "kind": "wide", "description": "A library shelf with books", "colors": None, "backdrop": None},
            {"id": "sky", "kind": "tall", "description": "A tall sky painting", "colors": None, "backdrop": None}],
    "scenes": [
        _scene(1, 0.0, 4.0, "headline", text="RAG reads your files", accent="files", label="The idea", captions=["RAG *reads* your", "files first"]),
        _scene(2, 4.0, 8.0, "steps", items=[{"label": "Find", "note": None, "art": None, "value": None, "at": 4.5},
                                            {"label": "Answer", "note": None, "art": None, "value": None, "at": 6.0}], captions=["find then answer"]),
        _scene(3, 8.0, 12.0, "big-number", value=3.0, prefix="", suffix=" steps", label="That's all", at=9.0, captions=["three steps"]),
        _scene(4, 12.0, 16.0, "hero", art="lib", text="Like a library", captions=["like a library"]),
    ],
}
WORDS = [{"word": w, "start": float(i), "end": float(i) + 0.8} for i, w in enumerate(
    "RAG reads your files first find then answer three steps like a library".split())]


@pytest.fixture
def world(tmp_path, monkeypatch):
    root, desk = tmp_path, tmp_path / "Desktop"
    run = root / "runs_app" / VID
    hd = run / "house" / SID
    (hd).mkdir(parents=True)
    (run / "out").mkdir()
    (run / "audio").mkdir()
    (run / "project.json").write_text(json.dumps({"name": "RAG", "kind": "lesson"}))
    man = {"video_id": VID, "title": "How RAG lets AI read your documents", "shorts": [{"short_id": SID, "file": "s01.mp4", "title": "How RAG lets AI read your documents",
           "caption": "c", "hashtags": ["#ai"], "duration_s": 20.0, "script_text": "The narration."}]}  # fmt: skip
    (run / "out" / "manifest.json").write_text(json.dumps(man))
    (run / "out" / "s01.mp4").write_bytes(b"OUT")
    (hd / "plan.json").write_text(json.dumps(PLAN))
    (run / "audio" / "s01.words.json").write_text(json.dumps({"words": WORDS, "duration_s": 16.0}))
    (run / "audio" / "s01.wav").write_bytes(b"WAV")
    (run / "scripts.json").write_text(json.dumps({"scripts": [{"short_id": SID, "title": "How RAG lets AI read your documents", "hook": "RAG reads your files first.",
                                                               "body": ["Find.", "Then answer.", "Three steps."], "payoff": "Like a library.", "cta": None,
                                                               "caption": "RAG in a minute.", "hashtags": ["#ai"]}]}))  # fmt: skip
    (desk / "Educational Shorts").mkdir(parents=True)
    (desk / "Educational Shorts" / NAME).write_bytes(b"ORIGINAL")
    monkeypatch.setattr(gallery, "_probe", lambda f, c: {"duration": 20.0, "width": 1080, "height": 1920})
    return root, desk, approvals.item_id("educational", NAME)


def test_text_caption_and_picture_edits_change_a_copy_of_the_design():
    over = {"texts": {"1": {"text": "RAG reads your docs", "label": "Idea"}, "2": {"items.1.label": "Reply"}, "3": {"value": "4"}},
            "captions": {"1": ["RAG *reads* yours", "docs first"]}, "art_desc": {"lib": "A tidy bookshelf"}}  # fmt: skip
    p = house.apply_text_edits(PLAN, over)
    s1, s2, s3 = p["scenes"][:3]
    assert s1["text"] == "RAG reads your docs" and s1["label"] == "Idea" and s1["accent"] is None  # "files" is gone, so is its highlight
    assert s2["items"][1]["label"] == "Reply" and s3["value"] == 4.0 and p["art"][0]["description"] == "A tidy bookshelf"
    assert PLAN["scenes"][0]["text"] == "RAG reads your files"  # the design itself is untouched
    chunks = house.all_caption_chunks(p, WORDS)
    assert [w[0] for w in chunks[0]["words"]] == ["RAG", "reads", "yours"] and chunks[0]["words"][1][2]  # same count: word for word, keyword kept
    assert [w[0] for w in chunks[1]["words"]] == ["docs", "first"] and [w[1] for w in chunks[1]["words"]] == [3.0, 4.0]


def test_edits_are_checked_and_only_real_changes_are_kept(world):
    root, desk, iid = world
    t = video_edit.target(iid, root=root, desktop=desk)
    c = video_edit.clean(t, {"texts": {"1": {"text": "RAG reads your files", "label": "Idea"}}, "captions": {"2": ["find then answer"]},
                             "palette": {**PAL, "bg": "#101114"}, "art_desc": {"lib": "A library shelf with books"}, "cut": {"scenes": [2]}})  # fmt: skip
    assert c["texts"] == {"1": {"label": "Idea"}} and c["captions"] == {} and c["art_desc"] == {} and c["palette"]["BG".lower()] == "#101114"
    assert c["cut"] == {"scenes": [2]}
    for bad, msg in (({"texts": {"1": {"text": "x" * 41}}}, "at most 40"), ({"texts": {"9": {"text": "a"}}}, "no scene 9"),
                     ({"texts": {"1": {"quote": "a"}}}, "no text"), ({"texts": {"1": {"text": " "}}}, "can't be empty"),
                     ({"texts": {"3": {"value": "lots"}}}, "must be a number"), ({"art_desc": {"sky": "A different tall sky picture"}}, "full-screen"),
                     ({"cut": {"scenes": [1, 2, 3, 4]}}, "every scene"), ({"cut": {"start": 9, "end": 9}}, "less than 5"),
                     ({"palette": {"bg": "blue"}}, "not a colour")):  # fmt: skip
        with pytest.raises(video_edit.EditError, match=msg):
            video_edit.clean(t, bad)


def test_the_cut_keeps_the_right_parts():
    times = {1: (0.0, 4.0), 2: (4.0, 8.0), 3: (8.0, 12.0), 4: (12.0, 16.0)}
    assert video_edit.keep_ranges(20.0, {}, times) == [(0.0, 20.0)]
    assert video_edit.keep_ranges(20.0, {"start": 1, "end": 2, "scenes": [2, 3]}, times) == [(1.0, 4.0), (12.0, 18.0)]
    assert video_edit.keep_ranges(20.0, {"scenes": [1]}, times) == [(4.0, 20.0)]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_apply_cut_joins_the_kept_parts(tmp_path):
    src, dst = tmp_path / "in.mp4", tmp_path / "out.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=25:duration=6", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=6", "-shortest", "-c:v", "libx264", "-c:a", "aac", str(src)], check=True)  # fmt: skip
    video_edit.apply_cut(src, dst, [(0.0, 1.5), (3.0, 4.0)], 6.0)
    d = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(dst)],
                             capture_output=True, text=True).stdout)  # fmt: skip
    assert abs(d - 2.5) < 0.15


def test_save_backs_up_once_and_revert_puts_the_original_back(cfg, world):
    root, desk, iid = world
    d = video_edit.describe(cfg, iid, root=root, desktop=desk)
    assert [s["n"] for s in d["scenes"]] == [1, 2, 3, 4] and not d["edited"] and d["kind"] == "lesson"
    s1 = d["scenes"][0]
    assert {f["path"] for f in s1["fields"]} == {"text", "label"} and s1["said"].startswith("RAG reads")
    assert [f["path"] for f in d["scenes"][1]["fields"]] == ["items.0.label", "items.1.label"]
    assert [a["can_redraw"] for a in d["art"]] == [True, False] and d["art"][0]["scenes"] == [4]
    video_edit.save(cfg, iid, {"texts": {"1": {"text": "RAG reads your docs"}}, "cut": {"scenes": [2]}, "palette": {**PAL, "accent": "#C2410C"}},
                    root=root, desktop=desk)  # fmt: skip
    hd = root / "runs_app" / VID / "house" / SID
    over = json.loads((hd / "overrides.json").read_text())
    assert over["texts"] == {"1": {"text": "RAG reads your docs"}} and over["cut"] == {"scenes": [2]} and over["look"]["palette"]["accent"] == "#C2410C"
    assert (hd / "edit_backup" / "original.mp4").read_bytes() == b"ORIGINAL"
    d = video_edit.describe(cfg, iid, root=root, desktop=desk)
    assert d["edited"] and d["has_original"] and d["scenes"][0]["fields"][0]["now"] == "RAG reads your docs"
    # the render's result replaces the file in its folder (same name); the backup keeps the first original
    (hd / "edited.mp4").write_bytes(b"EDITED")
    video_edit.deliver(video_edit.target(iid, root=root, desktop=desk), hd / "edited.mp4")
    assert (desk / "Educational Shorts" / NAME).read_bytes() == b"EDITED" and (hd / "edit_backup" / "original.mp4").read_bytes() == b"ORIGINAL"
    video_edit.revert(cfg, iid, root=root, desktop=desk)
    assert (desk / "Educational Shorts" / NAME).read_bytes() == b"ORIGINAL" and not (hd / "overrides.json").exists()
    assert not (hd / "edit_backup").exists()
    with pytest.raises(video_edit.EditError, match="not been edited"):
        video_edit.revert(cfg, iid, root=root, desktop=desk)


def test_describe_changes_turns_the_request_into_editor_edits(cfg, world):
    root, desk, iid = world
    seen = {}

    def claude(prompt, text, schema, **kw):
        seen["prompt"], seen["text"] = prompt, text
        return EditSuggestion(reply="Changed scene 1's headline, cut scene 2, darker background.",
                              texts=[{"scene": 1, "field": "text", "text": "RAG reads your docs"}],
                              captions=[{"scene": 4, "chunk": 0, "text": "like a Library"}], colors=[{"role": "bg", "color": "#101114"}],
                              remove_scenes=[2], redraw=[{"art": "lib", "description": "A tidy bookshelf with labelled boxes"}],
                              cannot=["new music"])  # fmt: skip

    out = video_edit.suggest(cfg, iid, "fix the headline, drop the steps, darker please", root=root, desktop=desk, complete=claude)
    assert seen["prompt"] == "video_edit.md" and "drop the steps" in seen["text"] and '"spoken"' in seen["text"]
    e = out["edits"]
    assert e["texts"] == {"1": {"text": "RAG reads your docs"}} and e["captions"]["4"] == ["like a Library"]
    assert e["palette"]["bg"] == "#101114" and e["cut"]["scenes"] == [2] and e["art_desc"] == {"lib": "A tidy bookshelf with labelled boxes"}
    assert out["cannot"] == ["new music"] and out["problems"] == [] and out["script"] is None
    assert not (root / "runs_app" / VID / "house" / SID / "overrides.json").exists()  # nothing saved until the supervisor says so


def test_new_spoken_words_save_the_script_pin_the_look_and_drop_scene_edits(cfg, world, monkeypatch):
    root, desk, iid = world
    from pipeline import app

    monkeypatch.setattr(app, "ROOT", root)
    monkeypatch.setattr(app, "_lint", lambda vid, s: {"errors": [], "warnings": [], "words": 10, "seconds": 5})
    monkeypatch.setattr(app, "fresh_scripts", lambda vid: {SID: json.loads((root / "runs_app" / VID / "scripts.json").read_text())["scripts"][0]})
    (root / "runs_app" / VID / app.SCRIPT_CHECK).write_text(json.dumps({SID: {"claude": {}}}))
    video_edit.save(cfg, iid, {"texts": {"1": {"text": "RAG reads your docs"}}, "palette": {**PAL, "accent": "#C2410C"}}, root=root, desktop=desk)
    with pytest.raises(video_edit.EditError, match="the same"):
        video_edit.prepare_remake(cfg, iid, {"hook": "RAG reads your files first.", "body": ["Find.", "Then answer.", "Three steps."],
                                             "payoff": "Like a library."}, root=root, desktop=desk)  # fmt: skip
    out = video_edit.prepare_remake(cfg, iid, {"hook": "RAG reads your files first.", "body": ["Find it.", "Then answer.", "Three steps."],
                                               "payoff": "Like a library."}, root=root, desktop=desk)  # fmt: skip
    run = root / "runs_app" / VID
    s = json.loads((run / "scripts.json").read_text())["scripts"][0]
    assert s["body"][0] == "Find it." and out["target"]["sid"] == SID
    choice = json.loads((run / "design_choice.json").read_text())[SID]
    assert choice["look"]["name"] == "Blue Marker" and choice["look"]["palette"]["accent"] == "#C2410C"  # same look, colour edit kept
    over = json.loads((run / "house" / SID / "overrides.json").read_text())
    assert "texts" not in over and over["look"]["palette"]["accent"] == "#C2410C"
    assert json.loads((run / "house" / SID / "edit_backup" / "scripts.json").read_text())["scripts"][0]["body"][0] == "Find."
    # OWNER 2026-12-08 (a word said wrong, e.g. "n8n"): the same words can be spoken again after a pronunciation fix
    same = {"hook": "RAG reads your files first.", "body": ["Find it.", "Then answer.", "Three steps."], "payoff": "Like a library."}
    assert video_edit.prepare_remake(cfg, iid, same, root=root, desktop=desk, again=True)["target"]["sid"] == SID
    seed = lambda: json.loads((run / "scripts.json").read_text())["scripts"][0].get("voice_seed", 0)  # noqa: E731
    assert seed() == 0  # "again" alone keeps the same take
    video_edit.prepare_remake(cfg, iid, same, root=root, desktop=desk, retake=True)  # OWNER 2026-12-09: a new take
    video_edit.prepare_remake(cfg, iid, same, root=root, desktop=desk, retake=True)
    assert seed() == 2
    from pipeline.schemas import Script, ScriptsLLMOutput
    assert "voice_seed" not in str(ScriptsLLMOutput.model_json_schema())  # the LLM never sees it
    assert Script.model_validate(json.loads((run / "scripts.json").read_text())["scripts"][0]).voice_seed == 2


def test_an_edited_video_is_swapped_into_its_calendar_drafts(cfg, world):
    root, desk, iid = world
    fake = FakePostiz()
    pz = social.Postiz("http://localhost:4007", "KEY", fake)
    assert video_edit.target(iid, root=root, desktop=desk)["sid"] == SID
    assert approvals.swap_video(cfg, iid, pz=pz, root=root, desktop=desk, complete=fake_complete)["swapped"] == []  # not in the calendar
    approvals.review(cfg, iid, "approved", root=root, desktop=desk)
    cal = approvals.add_to_calendar(cfg, iid, root=root, desktop=desk, pz=pz, now=NOW, complete=fake_complete)
    old = {p: d["postiz"][0]["postId"] for p, d in cal["platforms"].items()}
    approvals.set_posted(cfg, iid, "youtube", True, root=root, desktop=desk, now=NOW)
    n_up = sum(1 for m, p, _ in fake.reqs if p == "/upload")
    out = approvals.swap_video(cfg, iid, pz=pz, root=root, desktop=desk, complete=fake_complete)
    assert sorted(out["swapped"]) == ["linkedin", "x"] and "edited video" in out["message"]
    assert sorted(fake.deletes()) == sorted([old["linkedin"], old["x"]])  # the posted YouTube one is left alone
    assert sum(1 for m, p, _ in fake.reqs if p == "/upload") == n_up + 1  # the new file is uploaded once
    rec = approvals._load(root)[iid]["calendar"]["platforms"]
    assert rec["youtube"]["postiz"][0]["postId"] == old["youtube"] and rec["x"]["postiz"][0]["postId"] != old["x"]
    assert TEXTS["x"] in fake.creates()[-1]["posts"][0]["value"][0]["content"] or any(TEXTS["x"] in c["posts"][0]["value"][0]["content"] for c in fake.creates()[-2:])


class FakeStudio:
    def __init__(self):
        self.started, self.job = [], None

    def busy(self):
        return None

    def start_vedit(self, t, remake=False, by="", what=""):
        self.started.append((t["sid"], remake, by, what))
        return 200, {"kind": "vedit", "status": "running", "detail": "Rendering your edits"}


def _call(url, body=None):
    req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(), method="GET" if body is None else "POST",
                                 headers={"Content-Type": "application/json", "Tailscale-User-Name": "Sup"})  # fmt: skip
    try:
        r = urllib.request.urlopen(req, timeout=10)
        return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_the_editor_routes_in_the_gallery(cfg, world):
    root, desk, iid = world
    studio, swaps = FakeStudio(), []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), gallery.make_handler(desk, root, root / "cache", cfg_fn=lambda: cfg, studio=studio,
                                                                     swap=lambda c, i: swaps.append(i)))  # fmt: skip
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    site = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        code, d = _call(f"{site}/api/edit?id={iid}")
        assert code == 200 and len(d["scenes"]) == 4 and d["busy"] is None and d["job"] is None
        assert _call(f"{site}/api/edit?id=nope")[0] == 404
        code, out = _call(f"{site}/api/edit/save", {"id": iid, "edits": {"texts": {"1": {"text": "x" * 50}}}})
        assert code == 400 and "at most 40" in out["error"]
        code, out = _call(f"{site}/api/edit/render", {"id": iid, "edits": {"texts": {"1": {"text": "RAG reads docs"}}}, "what": "Text in scene 1"})
        assert code == 200 and studio.started == [(SID, False, "Sup", "Text in scene 1")]
        assert approvals._load(root)[iid]["video_edits"][-1]["what"] == "Text in scene 1"
        code, out = _call(f"{site}/api/edit/revert", {"id": iid})
        assert code == 200 and swaps == [iid] and (desk / "Educational Shorts" / NAME).read_bytes() == b"ORIGINAL"
        assert _call(f"{site}/api/edit/nope", {"id": iid})[0] == 404
    finally:
        srv.shutdown()
