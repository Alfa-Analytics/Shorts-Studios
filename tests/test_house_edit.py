"""Colour editing of motion-explainer shorts (pipeline/house_edit.py + house.py recolouring) used by the app."""

from __future__ import annotations

import json

import pytest

from pipeline import house, house_edit

PAL = {"bg": "#EFE4C8", "ink": "#1C2433", "accent": "#2D6A4F", "muted": "#B8AC8A", "card": "#FAF4E2"}
SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200"><rect class="f c" x="10" y="10" width="80" height="80"/></svg>'


@pytest.fixture
def short(tmp_path, monkeypatch):
    monkeypatch.setattr(house_edit, "ROOT", tmp_path)
    monkeypatch.setattr(house_edit, "SHORTS_DIR", tmp_path / "Shorts")
    hd = tmp_path / "runs" / "a1mI-ozLyYM" / "house" / "s07"
    (hd / "art").mkdir(parents=True)
    (hd / "photos").mkdir()
    plan = {"look": {"name": "Pantry Shelf", "palette": dict(PAL), "art_style": "cutout", "cards": "soft"},
            "art": [{"id": "map", "kind": "map", "description": "a map"}, {"id": "tin", "kind": "square", "description": "a tin"}], "scenes": []}  # fmt: skip
    (hd / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    (hd / "art" / "map-1234abcd.svg").write_text(SVG, encoding="utf-8")
    (hd / "photos" / "tin-aaaa1111-snapbbbb22.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    (hd / "overrides.json").write_text(json.dumps({"look": {"headline_font": "fraunces"}}), encoding="utf-8")
    return "runs/a1mI-ozLyYM/s07", hd


def test_resolve_refuses_anything_but_a_short():
    for bad in ("", "../x/s01", "runs/a1mI-ozLyYM/s1", "C:/runs/a1mI-ozLyYM/s01", "runs/a1mI-ozLyYM/s01/../../x"):
        with pytest.raises(ValueError):
            house_edit.resolve(bad)


def test_describe_lists_claude_drawings_and_qwen_pictures(short):
    key, _ = short
    d = house_edit.describe(key)
    assert d["palette"] == PAL and d["notes"] == []
    by = {p["id"]: (p["by"], p["type"]) for p in d["pictures"]}
    assert by == {"map": ("claude", "svg"), "tin": ("qwen", "png")}
    tin = next(p for p in d["pictures"] if p["id"] == "tin")
    assert tin["base"]["tint"] == house.tint(PAL) and tin["base"]["ground"] == PAL["card"]
    assert house_edit.picture(key, "map") == (SVG.encode(), "image/svg+xml")
    assert [s["short_id"] for s in house_edit.shorts()] == ["s07"]


def test_save_keeps_other_overrides_and_flags_unreadable_colours(short):
    key, hd = short
    res = house_edit.save(key, {**PAL, "ink": "#f0f0f0"}, {"tin": {"accent": "#c0392b", "bogus": "#000000"}, "nope": {"ink": "#000000"}})
    over = json.loads((hd / "overrides.json").read_text(encoding="utf-8"))
    assert over["look"]["headline_font"] == "fraunces" and over["look"]["palette"]["ink"] == "#F0F0F0"
    assert over["art_colors"] == {"tin": {"accent": "#C0392B"}}
    assert any("Text on the background" in n for n in res["notes"])
    with pytest.raises(ValueError):
        house_edit.save(key, {**PAL, "bg": "red"}, None)
    house_edit.revert(key)
    over = json.loads((hd / "overrides.json").read_text(encoding="utf-8"))
    assert over == {"look": {"headline_font": "fraunces"}}


def test_overrides_reach_the_renderer(tmp_path):
    run = tmp_path / "run"
    hd = run / "house" / "s07"
    hd.mkdir(parents=True)
    (hd / "overrides.json").write_text(json.dumps({"look": {"palette": {**PAL, "bg": "#000000"}}, "art_colors": {"map": {"ink": "#FF0000"}}}), encoding="utf-8")
    plan = {"look": {"palette": dict(PAL)}, "art": [], "scenes": []}
    got = house.apply_overrides(run, "s07", plan)
    assert got["look"]["palette"]["bg"] == "#000000" and got["look"]["art_colors"] == {"map": {"ink": "#FF0000"}}
    assert plan["look"]["palette"]["bg"] == PAL["bg"]  # the cached design is untouched
    svg = house.inline_art(SVG, "piece", 400, 3.0, colors={"ink": "#FF0000", "evil": "x;}", "tint": "url(x)"})
    assert 'style="--sw:1.500;--ink:#FF0000"' in svg


def test_recolour_swaps_the_designed_colours_for_the_edited_ones(tmp_path, monkeypatch):
    src = tmp_path / "tin-aaaa1111-snapbbbb22.png"
    src.write_bytes(b"x")
    designed = {"look": {"palette": dict(PAL), "cards": "soft"}, "art": [{"id": "tin", "kind": "square"}]}
    plan = json.loads(json.dumps(designed))
    plan["look"]["palette"]["accent"] = "#C0392B"
    plan["look"]["art_colors"] = {"tin": {"ink": "#000000"}}
    jobs = []

    def fake_run(cmd, **kw):
        job = json.loads(open(cmd[-1], encoding="utf-8").read())
        jobs.append(job)
        for it in job["recolour"]:
            open(it["out"], "wb").write(b"y")

        class R:
            returncode, stdout, stderr = 0, "", ""

        return R()

    monkeypatch.setattr(house.subprocess, "run", fake_run)

    class Log:
        def info(self, *a): pass
        def warning(self, *a): pass

    got = house.recolour(designed, plan, {"tin": src}, Log())
    assert got["tin"].name.startswith("tin-aaaa1111-snapbbbb22-rc")
    assert jobs[0]["recolour"][0]["swap"] == {PAL["accent"]: "#C0392B", PAL["ink"]: "#000000"}
    assert house.recolour(designed, designed, {"tin": src}, Log()) == {"tin": src}  # nothing changed: the original
    house.recolour(designed, plan, {"tin": src}, Log())
    assert len(jobs) == 1  # cached
