"""The approved fonts: open-source (OFL) files in assets/fonts/, the ONLY fonts a theme may use.

Themes pick a display / body / label family from here; compose writes @font-face rules from this table,
so templates never name a font themselves.
"""

from __future__ import annotations

from typing import Literal

from pipeline import ROOT

FONTS_DIR = ROOT / "assets" / "fonts"

# family -> folder, classification, weights shipped (latin), italics shipped
FONTS: dict[str, dict] = {
    "Inter": {"dir": "inter", "kind": "sans", "weights": (400, 500, 700), "italic": True},
    "DM Sans": {"dir": "dm-sans", "kind": "sans", "weights": (400, 500, 700), "italic": True},
    "Space Grotesk": {"dir": "space-grotesk", "kind": "sans", "weights": (400, 500, 700), "italic": False},
    "Fraunces": {"dir": "fraunces", "kind": "serif", "weights": (400, 500, 700), "italic": True},
    "EB Garamond": {"dir": "eb-garamond", "kind": "serif", "weights": (400, 500, 700), "italic": True},
    "Instrument Serif": {"dir": "instrument-serif", "kind": "serif", "weights": (400,), "italic": True},
    "IBM Plex Mono": {"dir": "ibm-plex-mono", "kind": "mono", "weights": (400, 500, 700), "italic": True},
    "JetBrains Mono": {"dir": "jetbrains-mono", "kind": "mono", "weights": (400, 500, 700), "italic": True},
    # bold shorts-style captions / headlines / big numbers (owner, 2026-11-15); Fontsource 5.3.0, OFL-1.1
    "Montserrat": {"dir": "montserrat", "kind": "sans", "weights": (700, 800, 900), "italic": False},
    "Anton": {"dir": "anton", "kind": "sans", "weights": (400,), "italic": False},
}
FontName = Literal["Inter", "DM Sans", "Space Grotesk", "Fraunces", "EB Garamond", "Instrument Serif", "IBM Plex Mono", "JetBrains Mono",
                   "Montserrat", "Anton"]


def font_files(family: str) -> list[tuple[int, str, str]]:
    """(weight, style, path relative to assets/fonts) for every file of a family."""
    f = FONTS[family]
    out = []
    for w in f["weights"]:
        for style in ("normal", "italic") if f["italic"] else ("normal",):
            rel = f"{f['dir']}/{f['dir']}-latin-{w}-{style}.woff2"
            if (FONTS_DIR / rel).exists():
                out.append((w, style, rel))
    return out


def font_face_css(families: list[str], url_prefix: str = "assets/fonts/") -> str:
    rules = []
    for fam in dict.fromkeys(families):
        for w, style, rel in font_files(fam):
            rules.append(
                f'@font-face {{ font-family: "{fam}"; font-style: {style}; font-weight: {w}; font-display: block; '
                f'src: url("{url_prefix}{rel}") format("woff2"); }}'
            )
    return "\n".join(rules)
