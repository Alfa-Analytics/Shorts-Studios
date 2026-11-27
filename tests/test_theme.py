"""Theme validation (contrast, harmony, clichés, family), presets, selection and CSS output."""

import pytest
from pydantic import ValidationError

from pipeline.fonts import FONTS, font_files
from pipeline.schemas.theme import TextureSpec, Theme
from pipeline import theme as th


def base(**over) -> Theme:
    t = th.load_presets()["slate-and-ember"]
    data = t.model_dump()
    for k, v in over.items():
        if k in data["palette"]:
            data["palette"][k] = v
        else:
            data[k] = v
    return Theme.model_validate(data)


def test_all_presets_are_valid_and_there_are_five():
    presets = th.load_presets()
    assert len(presets) == 5
    for name, t in presets.items():
        assert th.validate_theme(t) == [], name
        assert t.name == name


def test_contrast_math_matches_wcag():
    assert th.contrast("#000000", "#ffffff") == pytest.approx(21.0)
    assert th.contrast("#777777", "#ffffff") == pytest.approx(4.48, abs=0.01)


def test_low_contrast_text_fails():
    errs = th.validate_theme(base(ink="#8a8a8a"))
    assert any("text/captions" in e for e in errs)


def test_low_contrast_accent_fails():
    assert any("accent" in e for e in th.validate_theme(base(accent="#e8b48f")))


def test_oversaturated_palette_fails_unless_bold():
    loud = base(feature="#ff2fd0")
    assert any("too saturated" in e for e in th.validate_theme(loud))
    bold = base(feature="#f0c04a", mood=["bold", "energetic", "sunny"])
    assert not any("feature" in e and "saturated" in e for e in th.validate_theme(bold))


def test_rainbow_base_palette_fails():
    errs = th.validate_theme(base(bg_light="#eae4d6", feature="#b9d8c0", line="#7a5a9a", bg_dark="#3a2a20"))
    assert any("colour families" in e for e in errs)


def test_cliche_needs_justification():
    green_money = base(accent="#2f7d3a")
    assert any("cliché green" in e for e in th.validate_theme(green_money, topic="How the rich invest their money"))
    ok = green_money.model_copy(update={"cliche_justification": "growth metaphor: the short is about a garden"})
    assert not any("cliché" in e for e in th.validate_theme(ok, topic="How the rich invest their money"))
    assert not any("cliché" in e for e in th.validate_theme(green_money, topic="Why wars escalate"))


def test_label_font_cannot_be_serif_and_captions_not_mono():
    t = base()
    t = t.model_copy(update={"typography": t.typography.model_copy(update={"label": "EB Garamond", "body": "IBM Plex Mono"})})
    errs = " | ".join(th.validate_theme(t))
    assert "label font" in errs and "caption (body) font" in errs


def test_unknown_font_or_bad_hex_is_a_schema_error():
    data = base().model_dump()
    data["typography"]["display"] = "Comic Sans MS"
    with pytest.raises(ValidationError):
        Theme.model_validate(data)
    data = base().model_dump()
    data["palette"]["accent"] = "orange"
    with pytest.raises(ValidationError):
        Theme.model_validate(data)


def test_family_rules():
    a = base()
    b = base(accent="#2f6fae").model_copy(update={"motif": "arch"})
    assert th.validate_family({"s01": a, "s02": b}) == []
    same_motif = th.validate_family({"s01": a, "s02": b.model_copy(update={"motif": "circle"})})
    assert any("same motif" in e for e in same_motif)
    other_tex = b.model_copy(update={"texture": TextureSpec(kind="film", strength=0.5)})
    assert any("texture" in e for e in th.validate_family({"s01": a, "s02": other_tex}))
    twin = th.validate_family({"s01": a, "s02": a.model_copy(update={"motif": "arch"})})
    assert any("same palette" in e for e in twin)


def test_preset_modes_keep_family_and_vary_motif():
    ids = ["s01", "s02", "s03", "s04", "s05"]
    themes = th.preset_themes("kraft-terracotta", ids, seed="vid")
    assert {t.name for t in themes.values()} == {"kraft-terracotta"}
    assert len({t.motif for t in themes.values()}) == 5
    r1 = th.preset_themes("random-preset", ids, seed="vid")
    assert th.preset_themes("random-preset", ids, seed="vid") == r1  # deterministic per episode
    with pytest.raises(KeyError):
        th.preset_themes("no-such-preset", ids, seed="vid")


def test_nearest_preset_by_mood():
    assert th.nearest_preset(None, ["tense", "urgent"]).name == "newsprint-signal"


def test_css_has_variables_fonts_and_procedural_texture():
    css = th.theme_css(th.load_presets()["midnight-amber"])
    for var in ("--bg-dark", "--accent", "--ground: #151a21", "--text: #e6e1d6", "--font-display", "--texture", "--texture-blend: screen"):
        assert var in css, var
    assert '@font-face { font-family: "Instrument Serif"' in css and "assets/fonts/instrument-serif/" in css
    assert "feTurbulence" in css and ".png" not in css
    assert "url(#" not in css  # a raw # ends a data: URL and silently drops the texture


def test_every_approved_font_has_files():
    for fam in FONTS:
        assert font_files(fam), fam
