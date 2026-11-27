"""Colour editing for motion-explainer shorts (pipeline/house.py) in the app (Shorts Studio, tab "Colours").

The owner changes the whole video's palette and the colours of each picture. Saved in house/<sid>/overrides.json
(`look.palette`, `art_colors`: {picture id: {role: hex}}); the cached design stays as Claude made it. A re-render
(`python -m pipeline house`, ~1 min, no GPU, no Claude) recolours Claude's drawings through CSS variables and Qwen's
palette-snapped pictures pixel-exactly (house.recolour).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from pipeline import ROOT
from pipeline import theme as T

ROOTS = ("runs", "runs_app")
PALETTE_ROLES = ("bg", "ink", "accent", "muted", "card")
ART_ROLES = ("ink", "muted", "tint", "accent")
HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")
SHORTS_DIR = Path.home() / "Downloads" / "Shorts"


def resolve(key: str) -> tuple[str, str, str, Path]:
    """'runs/<video id>/<short id>' -> (root, video id, short id, house dir); refuses anything else."""
    m = re.fullmatch(r"(runs|runs_app)/([A-Za-z0-9_-]{6,20})/(s\d{2})", key or "")
    if not m:
        raise ValueError("unknown short")
    root, vid, sid = m.groups()
    hd = ROOT / root / vid / "house" / sid
    if not (hd / "plan.json").exists():
        raise ValueError(f"{sid} of {vid} has no motion-explainer design")
    return root, vid, sid, hd


def _json(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _title(root: str, vid: str, sid: str) -> str:
    scripts = _json(ROOT / root / vid / "scripts.json", {}).get("scripts", [])
    return next((s.get("title") or "" for s in scripts if s.get("short_id") == sid), "")


def mp4_name(sid: str, look: str) -> str:
    """The file a colour re-render is copied to in Downloads/Shorts."""
    safe = re.sub(r"[^\w .,()-]+", "", look).strip()[:40]
    return f"{sid} (colours edited - {safe}).mp4"


def shorts() -> list[dict]:
    out = []
    for root in ROOTS:
        for plan in sorted((ROOT / root).glob("*/house/s*/plan.json")):
            sid, vid = plan.parent.name, plan.parents[2].name
            look = _json(plan, {}).get("look", {})
            over = _json(plan.parent / "overrides.json", {})
            out.append({"key": f"{root}/{vid}/{sid}", "short_id": sid, "video_id": vid, "title": _title(root, vid, sid), "look": look.get("name", ""),
                        "edited": bool(over.get("art_colors") or (over.get("look") or {}).get("palette")),
                        "rendered": (plan.parent / f"{sid}_house.mp4").exists()})  # fmt: skip
    return out


def _guess_file(hd: Path, piece: dict) -> tuple[str, Path | None]:
    """For shorts rendered before pictures.json existed: the newest picture file of this piece."""
    pngs = [p for p in (hd / "photos").glob(f"{piece['id']}-*.png") if not any(x in p.name for x in (".preview", ".raw", "-rc"))]
    snapped = [p for p in pngs if "-snap" in p.name]  # palette-snapped (recolourable) beats a graded render
    if snapped or pngs:
        return "qwen", max(snapped or pngs, key=lambda p: p.stat().st_mtime)
    svgs = list((hd / "art").glob(f"{piece['id']}-*.svg"))
    return ("claude", max(svgs, key=lambda p: p.stat().st_mtime)) if svgs else ("claude", None)


def picture_file(hd: Path, piece: dict) -> tuple[str, Path | None]:
    used = _json(hd / "pictures.json", {}).get(piece["id"])
    if used and Path(used["file"]).exists():
        f = Path(used["file"])
        if used["by"] == "qwen" and "-rc" in f.name:  # the designed-colour original, not an earlier recolour
            f = f.with_name(f.name.split("-rc")[0] + ".png")
        return used["by"], f
    return _guess_file(hd, piece)


def contrast_notes(p: dict) -> list[str]:
    """Readability warnings for an edited palette (the same limits the designer is held to)."""
    notes = []
    for a, b, lim, what in (("ink", "bg", 4.5, "Text on the background"), ("ink", "card", 4.5, "Text on cards"),
                            ("accent", "bg", 3.0, "Highlight on the background"), ("accent", "card", 3.0, "Highlight on cards")):  # fmt: skip
        c = T.contrast(p[a], p[b])
        if c < lim:
            notes.append(f"{what} is hard to read (contrast {c:.1f}:1, needs {lim:g}:1)")
    return notes


def describe(key: str) -> dict:
    from pipeline.house import draw_ground, draw_palette

    root, vid, sid, hd = resolve(key)
    plan = _json(hd / "plan.json", {})
    over = _json(hd / "overrides.json", {})
    base = plan["look"]["palette"]
    pal = {**base, **((over.get("look") or {}).get("palette") or {})}
    pics = []
    for a in plan["art"]:
        by, f = picture_file(hd, a)
        if not f:
            continue
        ground_role = "bg" if a["kind"] == "panorama" or plan["look"].get("cards") == "none" else "card"  # = house.draw_ground
        pics.append({"id": a["id"], "kind": a["kind"], "by": by, "description": a["description"], "type": f.suffix[1:],
                     "colors": (over.get("art_colors") or {}).get(a["id"], {}), "ground_role": ground_role,
                     "recolourable": f.suffix == ".svg" or "-snap" in f.name,
                     "base": {**draw_palette(base), "ground": draw_ground(plan["look"], a["kind"]), "bg": base["bg"]}})  # fmt: skip
    name = mp4_name(sid, plan["look"].get("name", ""))
    return {"key": key, "short_id": sid, "video_id": vid, "title": _title(root, vid, sid), "look": plan["look"].get("name", ""),
            "art_style": plan["look"].get("art_style"), "palette_base": base, "palette": pal, "pictures": pics,
            "notes": contrast_notes(pal), "mp4": name if (SHORTS_DIR / name).exists() else None}  # fmt: skip


def picture(key: str, pid: str) -> tuple[bytes, str]:
    """A picture's file in its designed colours (the app recolours it live): (bytes, content type)."""
    _, _, _, hd = resolve(key)
    piece = next((a for a in _json(hd / "plan.json", {}).get("art", []) if a["id"] == pid), None)
    if not piece:
        raise ValueError("unknown picture")
    _, f = picture_file(hd, piece)
    if not f:
        raise ValueError("this picture has no file yet")
    return f.read_bytes(), "image/svg+xml" if f.suffix == ".svg" else "image/png"


def save(key: str, palette: dict | None, art_colors: dict | None) -> dict:
    """Write the colour edits into overrides.json (other overrides, e.g. the text style, are kept)."""
    _, _, _, hd = resolve(key)
    plan = _json(hd / "plan.json", {})
    base = plan["look"]["palette"]
    ids = {a["id"] for a in plan["art"]}
    over = _json(hd / "overrides.json", {})
    look = over.setdefault("look", {})
    pal = {r: str((palette or {}).get(r) or base[r]).upper() for r in PALETTE_ROLES}
    bad = [r for r, c in pal.items() if not HEX.match(c)]
    if bad:
        raise ValueError(f"not a colour: {', '.join(bad)}")
    if any(pal[r] != base[r].upper() for r in PALETTE_ROLES):
        look["palette"] = pal
    else:
        look.pop("palette", None)
    clean = {}
    for pid, cols in (art_colors or {}).items():
        if pid in ids:
            c = {r: str(v).upper() for r, v in (cols or {}).items() if r in ART_ROLES and HEX.match(str(v))}
            if c:
                clean[pid] = c
    if clean:
        over["art_colors"] = clean
    else:
        over.pop("art_colors", None)
    if not look:
        over.pop("look", None)
    (hd / "overrides.json").write_text(json.dumps(over, indent=1), encoding="utf-8")
    return {"notes": contrast_notes(pal), "edited": bool(clean or look.get("palette"))}


def revert(key: str) -> None:
    """Back to Claude's colours (other overrides stay)."""
    save(key, None, None)
