"""Manual edits (Shorts Studio Edit tab): cleaning, applying to the graph/words, caption CSS, safe keys."""

import pytest

from pipeline import editor
from tests.test_studio import graph, wt


def test_clean_edits_drops_bad_input():
    e = editor.clean_edits({
        "captions": {"3": "Kyiv", "x": "bad", "4": "  "},
        "caption_style": {"size_pct": 900, "bottom_px": -5, "color": "red", "key_color": "#ff8800", "uppercase": False},
        "scenes": {"2": {"texts": {"text": "New headline"}, "upload": "../../etc.png"}, "z": {"texts": {"a": "b"}}},
    })  # fmt: skip
    assert e["captions"] == {"3": "Kyiv"}
    assert e["caption_style"] == {"uppercase": False, "size_pct": 200, "bottom_px": 0, "key_color": "#ff8800"}
    assert e["scenes"] == {"2": {"texts": {"text": "New headline"}}}


def test_edits_change_a_copy_of_graph_and_words():
    g, w = graph(), wt()
    s = g.scenes[0]
    tid = next(ly.id for ly in s.layers if ly.type == "text" and ly.text)
    lid = next((ly.id for ly in s.layers if ly.label), None)
    edits = {"scenes": {str(s.scene): {"texts": {tid: "Edited headline"}, **({"labels": {lid: "New label"}} if lid else {})}},
             "captions": {"0": "HELLO"}}  # fmt: skip
    g2, w2 = editor.apply_graph(g, edits), editor.apply_words(w, edits)
    assert next(ly.text for ly in g2.scenes[0].layers if ly.id == tid) == "Edited headline"
    if lid:
        assert next(ly.label for ly in g2.scenes[0].layers if ly.id == lid) == "New label"
    assert w2.words[0].word == "HELLO" and w.words[0].word != "HELLO"  # the original is untouched
    assert next(ly.text for ly in g.scenes[0].layers if ly.id == tid) != "Edited headline"


def test_new_picture_description_replaces_the_photo_query():
    g = graph()
    s = next((x for x in g.scenes if any(ly.type == "photo" for ly in x.layers)), None)
    if s is None:
        pytest.skip("the sample graph has no photo layer")
    g2 = editor.apply_graph(g, {"scenes": {str(s.scene): {"picture": "a red tractor in a wheat field"}}})
    sc = next(x for x in g2.scenes if x.scene == s.scene)
    assert next(ly.asset_query for ly in sc.layers if ly.type == "photo") == "a red tractor in a wheat field"


def test_caption_css():
    assert editor.caption_css({}) == ""
    css = editor.caption_css({"caption_style": {"show": True, "size_pct": 120, "bottom_px": 320, "uppercase": False, "color": "#ffffff"}})
    assert "zoom: 1.20" in css and "bottom: 320px" in css and "text-transform: none" in css and "#ffffff" in css
    assert "display: none" in editor.caption_css({"caption_style": {"show": False}})


def test_keys_cannot_escape_the_run_folders():
    assert editor.resolve("runs/a1mI-ozLyYM/s09") == ("runs", "a1mI-ozLyYM", "s09")
    for bad in ("runs/../../x/s01", "C:/Windows/s01", "runs_qwen38/a1mI-ozLyYM/s01", "runs/a1mI-ozLyYM/s1"):
        with pytest.raises(ValueError):
            editor.resolve(bad)


def test_save_and_revert(tmp_path):
    e = editor.save_edits(tmp_path, {"captions": {"1": "x"}})
    assert e == {"captions": {"1": "x"}} and editor.load_edits(tmp_path) == e
    editor.revert(tmp_path)
    assert editor.load_edits(tmp_path) == {}


def test_layout_split_merge_and_contiguity():
    g, w = graph(), wt()
    s1 = g.scenes[0]
    mid = round((s1.start + s1.end) / 2, 2)
    lay = [{"from": s1.scene, "start": s1.start, "end": mid}, {"from": s1.scene, "start": mid, "end": s1.end}]
    lay += [{"from": s.scene, "start": s.start, "end": s.end} for s in g.scenes[1:]]
    g2 = editor.apply_graph(g, {"layout": lay}, w)
    assert len(g2.scenes) == len(g.scenes) + 1 and [s.scene for s in g2.scenes] == list(range(1, len(g2.scenes) + 1))
    assert g2.scenes[0].end == g2.scenes[1].start == mid and g2.scenes[-1].end == g.scenes[-1].end
    assert all(a.end == b.start for a, b in zip(g2.scenes, g2.scenes[1:]))
    assert g2.scenes[1].layers == s1.layers  # a split half starts as a copy of its scene


def test_upload_layer_gets_its_own_key_and_is_not_generated():
    g = graph()
    s = next((x for x in g.scenes if any(ly.type == "photo" for ly in x.layers)), None)
    if s is None:
        pytest.skip("the sample graph has no photo layer")
    g2 = editor.apply_graph(g, {"scenes": {str(s.scene): {"upload": "uploads/0123456789ab.png"}}})
    ly = next(ly for ly in next(x for x in g2.scenes if x.scene == s.scene).layers if ly.type == "photo")
    assert ly.consistency_key == "upload-0123456789ab" and editor.is_upload({"key": ly.consistency_key})


def test_clean_edits_layout_trim_transition():
    e = editor.clean_edits({"layout": [{"from": 1, "start": 0, "end": 3}, {"from": 2, "start": 3, "end": 3.2}, {"from": "x"}],
                            "trim": {"start": 0.5, "end": 0}, "scenes": {"2": {"transition": "fade"}, "3": {"transition": "warp"}}})  # fmt: skip
    assert e["layout"] == [{"from": 1, "start": 0, "end": 3}]  # too-short and broken segments dropped
    assert e["trim"] == {"start": 0.5} and e["scenes"] == {"2": {"transition": "fade"}}


def test_transition_js_targets_the_scene():
    assert '#sc03-scene' in editor.transition_js("fade", "sc03") and editor.transition_js("cut", "sc03") == ""


def _voice_wav(path, seconds):
    import wave

    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes(b"\x01\x00\x01\x00" * int(48000 * seconds))


def test_inserted_silent_scene_rebuilds_voice_words_and_timeline(tmp_path):
    import logging
    import wave

    from pipeline.config import load_config

    g, w = graph(), wt()
    D = g.scenes[-1].end
    audio = tmp_path / "voice.wav"
    _voice_wav(audio, D)
    run = tmp_path / "run"
    (run / "studio" / "s01").mkdir(parents=True)
    lay = [{"from": s.scene, "start": s.start, "end": s.end} for s in g.scenes]
    lay.insert(1, {"insert": "abcdef12"})
    edits = editor.clean_edits({"layout": lay, "inserts": {"abcdef12": {"kind": "silent", "seconds": 2.5, "headline": "Meanwhile"}}})
    g2, w2, a2 = editor.apply_structure(load_config(), run, "s01", g, w, audio, edits, logging.getLogger("t"))
    assert len(g2.scenes) == len(g.scenes) + 1 and abs(g2.scenes[-1].end - (D + 2.5)) < 0.01
    assert g2.scenes[1].voice == "" and abs(g2.scenes[1].end - g2.scenes[1].start - 2.5) < 0.01
    assert any(ly.type == "photo" and ly.consistency_key == "insert-abcdef12" for ly in g2.scenes[1].layers)
    assert all(a.end == b.start for a, b in zip(g2.scenes, g2.scenes[1:]))
    # words after the insert moved 2.5 s later; the new voiceover is 2.5 s longer
    later = [x for x in w.words if x.start >= g.scenes[0].end]
    assert later and abs(w2.words[len(w2.words) - len(later)].start - (later[0].start + 2.5)) < 0.01
    with wave.open(str(a2), "rb") as f:
        assert abs(f.getnframes() / f.getframerate() - (D + 2.5)) < 0.01


def test_clean_edits_look_sound_overlays():
    e = editor.clean_edits({
        "filter": {"brightness": 1.0, "warmth": 0.4, "vignette": 5},
        "scenes": {"1": {"motion": "zoom-in", "filter": {"contrast": 1.2}}, "2": {"motion": "spin"}},
        "overlays": [{"text": "Hi", "start": 1, "end": 3, "bg": "neon", "color": "red"}, {"text": "", "start": 0, "end": 2}],
        "audio": {"voice_db": 2, "music": "../../secret.m4a"},
        "inserts": {"zz": {"kind": "silent"}, "abcdef12": {"kind": "narration", "text": "  "}},
    })  # fmt: skip
    assert e["filter"] == {"warmth": 0.4, "vignette": 1.0}  # defaults dropped, out-of-range clipped
    assert e["scenes"] == {"1": {"motion": "zoom-in", "filter": {"contrast": 1.2}}}
    assert e["overlays"][0]["bg"] == "none" and e["overlays"][0]["color"] == "#ffffff" and len(e["overlays"]) == 1
    assert e["audio"] == {"voice_db": 2.0} and "inserts" not in e


def test_motion_filters_overlays_rewrite_the_project(tmp_path):
    comp = tmp_path / "compositions"
    comp.mkdir()
    (comp / "sc01.html").write_text("const tl = gsap.timeline({ paused: true });\ntl.fromTo('#sc01-bg-dp',{scale:1.14,x:-30},{scale:1.0,x:30,duration:4.10,ease:'sine.out'},0);")
    (comp / "captions.html").write_text("<style>\n  </style>\n  <div id=\"root\">\n  </div>\n  <script>\n      window.__timelines[\"captions\"] = tl;\n</script>")
    (tmp_path / "index.html").write_text('<head></head><div id="sc01" data-composition-id="sc01" data-start="0.000" data-duration="4.100" style="z-index:10"></div>')
    g = graph()
    g = g.model_copy(update={"scenes": [g.scenes[0].model_copy(update={"scene": 1})]})
    edits = {"scenes": {"1": {"motion": "pan-left", "filter": {"vignette": 0.5, "saturation": 0.5}}},
             "overlays": [{"text": "BREAKING", "start": 1, "end": 3, "x": 540, "y": 300, "size": 90, "color": "#ffffff", "bg": "dark", "font": "number", "anim": "pop"}]}  # fmt: skip
    editor.apply_motion(tmp_path, g, edits)
    editor.apply_filters(tmp_path, g, edits)
    editor.apply_overlays(tmp_path, edits)
    assert "x:-80" in (comp / "sc01.html").read_text() and "duration:4.10" in (comp / "sc01.html").read_text()
    idx = (tmp_path / "index.html").read_text()
    assert "filter: saturate(0.5)" in idx and "#sc01::after" in idx
    cap = (comp / "captions.html").read_text()
    assert 'id="ov0"' in cap and "BREAKING" in cap and "tl.fromTo('#ov0'" in cap


def test_post_render_trims_and_mixes_music(tmp_path):
    import subprocess

    from pipeline.tools import find_exe

    ff, fp = find_exe("ffmpeg"), find_exe("ffprobe")
    run = tmp_path / "run"
    sdir = run / "studio" / "s01"
    (sdir / "uploads").mkdir(parents=True)
    (run / "out").mkdir()
    mp4 = run / "out" / "s01.part.mp4"
    subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=108x192:d=6:r=30", "-f", "lavfi", "-i",
                    "sine=f=220:d=6", "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(mp4)], check=True)  # fmt: skip
    subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=f=440:d=2", "-ac", "2", "-c:a", "aac",
                    str(sdir / "uploads" / "0123456789ab.m4a")], check=True)  # fmt: skip
    editor.save_edits(sdir, {"trim": {"start": 1, "end": 1}, "audio": {"music": "uploads/0123456789ab.m4a", "music_db": -12, "voice_db": 2}})
    editor.post_render(run, "s01", mp4, ff, fp)
    dur = float(subprocess.run([fp, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(mp4)], capture_output=True, text=True).stdout)
    assert abs(dur - 4.0) < 0.15 and (run / "out" / "s01.trim.json").exists()
