"""Motion graphics layer: every component renders, follows the HyperFrames contract, and bad specs are dropped."""

import re

from pipeline import mograph

SAMPLE = {
    "counter-dots": {"value": 1000, "dots": 20, "cols": 10, "label": "x"},
    "waffle": {"cells": 100, "lit": [99], "big": "1%"},
    "timeline": {"from_year": 2020, "to_year": 2023, "note": "n"},
    "badge": {"lines": ["a", "b"]},
    "ledger": {"from": 1, "to": 6, "rows": 5},
    "min-bar": {"value": 10},
    "tiles": {"names": ["a", "b", "c", "d"], "note": "n", "note_at": 1.0, "dim_at": 0.9},
    "strike": {"a": "A", "b": "B"},
    "flow": {"nodes": ["A", "B", "C"], "edge_labels": ["x", "y"], "return_label": "z", "break_edge": 1, "break_at": 1.0, "note": "n"},
    "gauge": {"to": 0.8},
    "deal": {"title": "T", "sign": False, "stamp": "S"},
    "days": {"planned": 3, "actual": 10, "grow_at": 1.5, "label_a": "a", "label_b": "b"},
    "compare": {"left": "A", "right": "B", "sub_right": "c", "strike_right_at": 1.2},
}


def test_every_component_renders_inside_the_contract():
    items = [{"kind": k, "start": 1.0 + n * 3, "end": 3.5 + n * 3, **p} for n, (k, p) in enumerate(SAMPLE.items())]
    html = mograph.composition(mograph.clean(items), 60.0)
    assert set(SAMPLE) == set(mograph.KINDS)
    assert html.count('class="clip mg-host"') == len(SAMPLE)
    assert 'window.__timelines["mograph"] = tl;' in html and "<template>" in html
    assert "visibility" not in html and "autoAlpha" not in html  # never on a clip (or anything else here)
    assert "Math.random" not in html and "Date.now" not in html
    for m in re.finditer(r'<div id="(mg\d+)-clip"[^>]*data-start="([\d.]+)" data-duration="([\d.]+)"', html):
        assert float(m.group(3)) > 0
    assert not re.search(r'(stroke|fill)="var\(', html)  # theme variables go through style, not SVG attributes


def test_clean_drops_bad_items_and_clamps():
    out = mograph.clean([{"kind": "nope", "start": 0, "end": 2}, {"kind": "waffle", "start": 1, "end": 1.1},
                         {"kind": "badge", "start": 0, "end": 2, "y": 99999, "lines": ["x" * 500]}])  # fmt: skip
    assert len(out) == 1 and out[0]["y"] == 1700 and len(out[0]["lines"][0]) == 60


def test_hold_keeps_the_last_graphic_on_screen():
    html = mograph.composition(mograph.clean([{"kind": "badge", "start": 0, "end": 3, "hold": True}]), 3.0)
    assert "tl.to('#mg0-in',{opacity:0" not in html
