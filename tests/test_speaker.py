"""The guest's real photo (pipeline/speaker.py): frame times, the crop, matching a quote's speaker, the quote scene."""

from __future__ import annotations

from pipeline import house, speaker


def test_frames_are_spread_inside_the_moment():
    ts = speaker.frame_times(100.0, 180.0)
    assert len(ts) == speaker.N_FRAMES and 102 < ts[0] < ts[-1] < 178 and ts == sorted(ts)


def test_crop_centres_a_portrait_on_the_face_inside_the_frame():
    face = [0.40, 0.20, 0.50, 0.40]  # x0, y0, x1, y1 of the face in a 1920x1080 frame (216 px tall)
    side, x, y = speaker.crop_box(face, 1920, 1080)
    assert 300 <= side <= 1080 and 0 <= x <= 1920 - side and 0 <= y <= 1080 - side
    assert x < 0.40 * 1920 and x + side > 0.50 * 1920 and y < 0.20 * 1080  # the whole face is inside
    assert abs((x + side / 2) - 0.45 * 1920) < 2  # centred on the face
    side, x, y = speaker.crop_box([0.92, 0.0, 1.0, 0.2], 1920, 1080)  # at the edge: pushed back inside
    assert x + side <= 1920 and y >= 0


def test_a_quote_is_matched_to_the_person_by_surname():
    assert speaker.is_them("Kevin O'Leary, investor", "Kevin O'Leary")
    assert speaker.is_them("O'LEARY, SHARK TANK", "Kevin O'Leary")
    assert not speaker.is_them("Steven Bartlett, host", "Kevin O'Leary") and not speaker.is_them(None, "Kevin O'Leary")


def test_the_quote_scene_shows_the_speakers_photo(tmp_path):
    words = [{"word": w, "start": 0.3 + k * 0.3, "end": 0.5 + k * 0.3} for k, w in enumerate("this is not genius".split())]
    sc = {"scene": 1, "start": 0.0, "end": 3.0, "device": "quote", "quote": "this is not genius", "attribution": "Kevin O'Leary, investor",
          "attribution_at": 1.5, "captions": [], "sfx": []}  # fmt: skip
    look = {"headline_font": "fraunces", "body_font": "dm-sans", "quote_font": "eb-garamond", "art_style": "flat", "motion": "smooth",
            "speaker": "Kevin O'Leary"}  # fmt: skip
    c = house.Ctx(sc, "s01", look, {}, {"speaker": "photo"}, words, {"speaker": "assets/pics/speaker.png"}, {"speaker": (800, 800, False)})
    html, js = house.dev_quote(c)
    assert '<div class="qface" id="s01-f"><img class="art photo face"' in html and "pop('#s01-f'" in js
    c2 = house.Ctx({**sc, "attribution": "Steven Bartlett, host"}, "s01", look, {}, {"speaker": "photo"}, words, {"speaker": "x.png"}, {})
    assert "qface" not in house.dev_quote(c2)[0]  # someone else's words: no photo


def _w(text, step=0.4):
    return [{"word": w, "start": round(k * step, 2), "end": round(k * step + 0.3, 2)} for k, w in enumerate(text.split())]


def test_first_mention_finds_the_name_as_it_is_spoken():
    assert speaker.first_mention(_w("Shark Tank's Kevin O'Leary says his mother"), "Kevin O'Leary") == 0.8  # starts at "Kevin"
    assert speaker.first_mention(_w("His mother taught O'Leary’s whole method"), "Kevin O'Leary") == 1.2  # possessive, curly quote
    assert speaker.first_mention(_w("Professor Pape says the next eight weeks"), "Robert Pape") == 0.4
    assert speaker.first_mention(_w("A Kevin said nothing about money"), "Kevin O'Leary") is None  # a first name alone is not him
    assert speaker.first_mention(_w("nobody is named here"), "Robert Pape") is None


def test_the_who_card_appears_when_the_name_is_first_said():
    words = _w("Shark Tank investor Kevin O'Leary says his mother never put more than five percent in one stock")
    plan = {"look": {"captions": "highlight", "caption_case": "sentence"}, "scenes": []}
    html, js = house._who_html(plan, words, {"name": "Kevin O'Leary", "role": "investor", "src": "assets/pics/speaker.png"}, 10.0)
    assert 'data-start="1.050"' in html and 'src="assets/pics/speaker.png"' in html and "Kevin O&#x27;Leary" in html and "investor" in html
    assert "tl.fromTo('#who-i'" in js and "opacity:1" in js  # visible end state (HyperFrames cold-seek rule)
    assert house._who_html(plan, words, None, 10.0) == ("", "")
    assert house._who_html(plan, _w("no name at all here"), {"name": "Kevin O'Leary", "src": "x"}, 10.0) == ("", "")


def test_the_closing_scene_shows_the_logo_and_follow_line_while_the_voice_speaks():
    from pipeline import ROOT

    o = {"text": "Follow Alfa Analytics for more", "logo": str(ROOT / "assets/brand/alfa_analytics_logo.svg"),
         "logo_dark": str(ROOT / "assets/brand/alfa_analytics_logo_light.svg"), "voice_at": 53.8, "voice": "x.wav"}
    look = {"headline_font": "fraunces", "body_font": "dm-sans", "quote_font": "eb-garamond", "art_style": "flat", "motion": "smooth",
            "palette": {"bg": "#E3E9DD"}, "outro": o}
    sc = {"scene": 16, "start": 53.35, "end": 59.0, "device": "outro", "captions": [], "sfx": []}
    html, js = house.dev_outro(house.Ctx(sc, "s16", look, {}, {}, []))
    assert 'class="outlogo"' in html and "#111625" in html and 'width="410"' not in html  # original lettering on light, sized by CSS
    assert "Follow Alfa Analytics for more" in html and "rise('#s16-tx',0.450)" in js  # the line appears as the voice starts
    dark, _ = house.dev_outro(house.Ctx(sc, "s16", {**look, "palette": {"bg": "#1B1D17"}}, {}, {}, []))
    assert "#111625" not in dark and "#FFFFFF" in dark  # white lettering on a dark ground
