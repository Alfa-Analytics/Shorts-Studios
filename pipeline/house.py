"""Motion explainer shorts: every short designs its own look and scenes (owner, 2026-11-17).

One Claude call (prompts/house_plan.md) turns a short's narration + real word timings into plan.json:
  look   - palette, fonts, art style, texture, background, cards, motion, transition, caption style, score
  art    - the drawings its scenes need, drawn by Claude in the look's art style (prompts/house_art.md)
  scenes - one focal device per beat (DEVICES), timed on the spoken words, with captions and SFX
Code checks it (look_problems: contrast + variety against recent looks; plan_problems: timing, fields, art, captions),
asks Claude once to repair it, then renders: art (cached by style + description) -> synthesised score + SFX (ffmpeg)
-> HyperFrames project -> check -> render. Colours and fonts reach the scenes ONLY as CSS variables; nothing visual is
written for a topic. No image model is used.
"""

from __future__ import annotations

import contextvars
import hashlib
import html as H
import json
import math
import random
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pipeline import ROOT, llm
from pipeline import theme as T

W, HT, FPS = 1080, 1920, 30
CAP_Y = 1300
# structure (look.caption_position): where the captions sit and the box the scenes' content gets
GEOMETRY = {"low": {"cap": 1300, "top": 200, "height": 1020}, "bottom": {"cap": 1640, "top": 230, "height": 1290},
            "top": {"cap": 320, "top": 470, "height": 1060}}  # fmt: skip
VARIANTS = {"headline": ("stack", "huge"), "big-number": ("plain", "ring"), "hero": ("card", "bleed", "circle"), "compare": ("side", "stacked", "wipe"),
            "timeline": ("vertical", "horizontal"), "list": ("grid", "rows"), "steps": ("cards", "chain"), "map": ("pins", "route"),
            "stack": ("rows", "grid"), "flow": ("vertical", "horizontal")}  # fmt: skip
# pictures doing an explaining job (owner 2026-11-18: "the pictures are the same, like a level")
EXPLAINERS = {"annotate", "zoom", "scale", "units", "compare:wipe", "steps:chain", "map:route"}
REGION_XY = {"top-left": (0.25, 0.25), "top": (0.5, 0.22), "top-right": (0.75, 0.25), "left": (0.22, 0.5), "center": (0.5, 0.5),
             "right": (0.78, 0.5), "bottom-left": (0.25, 0.75), "bottom": (0.5, 0.78), "bottom-right": (0.75, 0.75)}  # fmt: skip
STRUCT_KEYS = ("align", "anchor", "caption_position", "chrome")
STRUCT_DEFAULT = {"align": "center", "anchor": "middle", "caption_position": "low", "chrome": "none"}  # plans made before 2026-11-18
# OWNER 2026-12-07: "in the videos I don't want the pagination titles": no header strip (title + "03 / 09" scene counter)
# and no progress bar in ANY short. Plans that chose them (old ones too, re-rendered or edited) render with none.
RETIRED_CHROME = {"header": "none", "progress": "none"}
PANO_TOP, PANO_H, PANO_VB = 1460, 380, (4000, 500)
# A second frame for LinkedIn project shorts (OWNER 2026-11-30): 4:5 = 1080x1350, built from the same plan, pictures and
# sound. The scenes keep their 9:16 layout inside a `.fit` box that scales it so the 9:16 content box lands on the 4:5
# one below (nothing reflows, nothing can overflow); captions, the "who" card and the background are placed in 4:5 pixels.
FRAMES = {"9x16": HT, "4x5": 1350, "1x1": 1080, "16x9": 1080}
FRAME_W = {"16x9": 1920}  # every other frame is W (1080) wide
FIT_4X5 = {"low": {"cap": 1040, "top": 140, "height": 820, "who": 1150}, "bottom": {"cap": 1235, "top": 140, "height": 980, "who": 960},
           "top": {"cap": 190, "top": 300, "height": 960, "who": 1170}}  # fmt: skip  (tops clear the header strip at y 70)
PANO_4X5 = (1130, 220)  # top, height: the panorama band under the captions
# OWNER 2026-12-23 ("an option to download the videos in different aspect ratios - our system should be designed in such a
# way"): two more frames built the same way as 4:5 (the 9:16 layout scaled into the frame's content box; captions, the who
# card and the background in the frame's own pixels): 1:1 square and 16:9 landscape (1920 wide, the content box centred)
FIT = {"4x5": FIT_4X5,
       "1x1": {"low": {"cap": 850, "top": 70, "height": 680, "who": 960}, "bottom": {"cap": 990, "top": 60, "height": 820, "who": 790},
               "top": {"cap": 120, "top": 220, "height": 790, "who": 960}},
       "16x9": {"low": {"cap": 900, "top": 40, "height": 740, "who": 990}, "bottom": {"cap": 995, "top": 40, "height": 840, "who": 820},
                "top": {"cap": 90, "top": 170, "height": 860, "who": 960}}}  # fmt: skip
PANO_FIT = {"4x5": PANO_4X5, "1x1": (900, 160), "16x9": (920, 150)}
_FRAME: contextvars.ContextVar[str] = contextvars.ContextVar("house_frame", default="9x16")  # per thread: stage 07 builds shorts in parallel


def frame_h() -> int:
    return FRAMES[_FRAME.get()]


def frame_w() -> int:
    return FRAME_W.get(_FRAME.get(), W)


def is_4x5() -> bool:
    return _FRAME.get() == "4x5"


def is_fitted() -> bool:
    """Any frame but 9:16: the 9:16 layout scaled into place (4:5, 1:1, 16:9)."""
    return _FRAME.get() != "9x16"


def fit_box(pos: str, frame: str | None = None) -> tuple[float, float, float]:
    """(scale, x, y) that put the 9:16 content box of caption position `pos` onto the frame's one, centred."""
    frame = frame or _FRAME.get()
    g, f = GEOMETRY[pos], FIT[frame][pos]
    k = f["height"] / g["height"]
    return k, (FRAME_W.get(frame, W) - W * k) / 2, f["top"] - g["top"] * k


def fit_4x5(pos: str) -> tuple[float, float, float]:
    return fit_box(pos, "4x5")


HISTORY = ROOT / "assets" / "library" / "house_looks.json"
PLAN_PROMPT, ART_PROMPT, PICTURE_PROMPT, REVIEW_PROMPT = "house_plan.md", "house_art.md", "house_picture.md", "house_picture_review.md"
PICK_PROMPT = "house_picture_pick.md"
SNAP_VERSION = "6"  # workers/qwen/snap.py: smoothing, colours snapped per AREA (no blotches), the ground flood-filled away
FONT_FAMILY = {"anton": "Anton", "montserrat": "Montserrat", "space-grotesk": "Space Grotesk", "fraunces": "Fraunces",
               "instrument-serif": "Instrument Serif", "dm-sans": "DM Sans", "inter": "Inter", "eb-garamond": "EB Garamond",
               "ibm-plex-mono": "IBM Plex Mono", "jetbrains-mono": "JetBrains Mono"}  # fmt: skip
# average glyph width (em) of upper-case text: used to fit words to the frame without measuring
FONT_WIDTH = {"anton": 0.47, "montserrat": 0.8, "space-grotesk": 0.68, "fraunces": 0.68, "instrument-serif": 0.5, "dm-sans": 0.68,
              "inter": 0.7, "eb-garamond": 0.62, "ibm-plex-mono": 0.62, "jetbrains-mono": 0.62}  # fmt: skip
ART_STYLES = {
    "line": "LINE: clean hand-drawn line art with one stroke weight. Strokes only (`c`, `g`, `a`); no fills except `af` pins. "
    "Smooth, confident curves with small overshoots at corners; generous empty space; not ruler-perfect, not scribbly.",
    "doodle": "DOODLE: a thick felt-tip marker drawing: slightly wobbly lines, a little hatching (short parallel `g` strokes) "
    "for shade, playful simplified shapes. Mostly strokes; a few `f` fills are fine.",
    "flat": "FLAT: a flat vector illustration built from filled shapes (`f`, `m`, `i`, `af`), almost no outlines (a few `c` "
    "details at most), simple geometric forms with clear silhouettes, no gradients.",
    "blueprint": "BLUEPRINT: a technical drawing: thin precise `c` lines, `g dash` construction and dimension lines, centre "
    "marks and circles, orthographic or isometric views. Strokes only.",
    "cutout": "CUTOUT: a cut-paper collage: every part is one filled shape (`f`, `m`, `i`, `af`) with slightly irregular "
    "hand-cut edges, layered; a few `c` strokes for small details; no outlines around the shapes.",
}
STROKE = {"line": 3.5, "doodle": 6.0, "flat": 3.0, "blueprint": 2.2, "cutout": 3.0}
MOTION = {  # durations (s), eases and camera push of each motion personality
    "snappy": {"in": 0.32, "ease": "expo.out", "spring": "back.out(1.8)", "stag": 0.05, "draw": 0.55, "push": 1.04},
    "smooth": {"in": 0.7, "ease": "power3.out", "spring": "power3.out", "stag": 0.1, "draw": 0.9, "push": 1.05},
    "bouncy": {"in": 0.55, "ease": "back.out(2.2)", "spring": "elastic.out(1,0.55)", "stag": 0.08, "draw": 0.6, "push": 1.03},
    "mechanical": {"in": 0.24, "ease": "power4.out", "spring": "power4.out", "stag": 0.04, "draw": 0.35, "push": 1.0},
    "drift": {"in": 0.95, "ease": "sine.out", "spring": "sine.out", "stag": 0.13, "draw": 1.1, "push": 1.08},
}
TRANSITIONS = {  # (hidden state, shown state, leaving state) of a scene's stage
    "pop": ("opacity:0,scale:0.86", "opacity:1,scale:1", "opacity:0,scale:0.94"),
    "slide": ("opacity:0,x:260", "opacity:1,x:0", "opacity:0,x:-260"),
    "wipe": ("clipPath:'inset(0% 100% 0% 0%)'", "clipPath:'inset(0% 0% 0% 0%)'", "clipPath:'inset(0% 0% 0% 100%)'"),
    "zoom": ("opacity:0,scale:1.4", "opacity:1,scale:1", "opacity:0,scale:0.7"),
    "flip": ("opacity:0,rotationY:80,transformPerspective:1400", "opacity:1,rotationY:0,transformPerspective:1400",
             "opacity:0,rotationY:-80,transformPerspective:1400"),  # fmt: skip
    "blur": ("opacity:0,filter:'blur(26px)',scale:1.06", "opacity:1,filter:'blur(0px)',scale:1", "opacity:0,filter:'blur(20px)'"),
}
REQUIRED = {"photo": ["art"], "headline": ["text"], "big-number": ["value", "at"], "blocks": ["solid"], "hero": ["art"],
            "gauge": ["lo", "hi", "gauge_from", "gauge_to", "at"], "list": ["items"], "compare": ["left", "right"],
            "bars": ["items"], "timeline": ["items"], "steps": ["items"], "map": ["art", "at"], "quote": ["quote", "attribution"],
            "question": ["text", "at"], "endcard": ["lines"], "annotate": ["art", "callouts"], "zoom": ["art", "focus", "at"],
            "scale": ["items"], "units": ["art", "total", "solid", "at"], "stack": ["items"], "build": ["value", "text"], "flow": ["items"]}  # fmt: skip
ITEM_COUNT = {"list": (2, 4), "bars": (2, 5), "timeline": (2, 5), "steps": (2, 4), "scale": (2, 3), "stack": (2, 5), "flow": (3, 5)}
# pictures: "claude" = every piece is a Claude SVG drawing; "qwen" = scenes, objects and icons are Qwen-Image renders
# (studio.picture_style, Lightning, GPU studio.image_gpu) graded onto the look's palette; maps and the panorama stay drawings
PHOTO_KINDS = ("wide", "square", "icon")
PHOTO_SIZE = {"wide": (1664, 928), "square": (1328, 1328), "icon": (1024, 1024), "tall": (928, 1664)}
PHOTO_NOTE = """PICTURES: art of kind wide, square and icon will be RENDERED by an image model (maps and the panorama stay drawings).
- Set look.picture_style to the 2D rendering style that suits this short: flat (flat vector shapes), papercut (layered
  paper cut-outs), painted (gouache illustration), line (ink outlines with flat fills). Never 3D renders.
- Each rendered piece shows ONE subject (an object, a vehicle, a building, a group of anonymous figures, a landscape
  element) on a plain backdrop: no rooms, walls, signs, posters, screens, papers or anything that could carry writing,
  no flags, logos or faces.
- YOU decide its colours: `colors` lists 2-5 main parts, each painted with one palette role (ink, muted, card, bg,
  accent); `backdrop` is the plain colour behind it (usually card, so the picture sits in its card). Use `accent` for
  at most ONE part: the thing that matters. Every picture of the short uses only these palette colours."""
# OWNER 2026-11-28: no 3D pictures, so 3d and clay are gone; an unknown or old style falls back to painted
# Positive words only: Lightning ignores negative prompts, so "flat 2D, drawn rather than rendered" is said outright
# (2026-11-28 test: "layers with soft shadows" and "cinematic" gave glossy 3D cars and shaded figures)
PICTURE_STYLES = {
    "flat": "A flat 2D vector illustration in a modern picture-book style: every shape one solid colour, simple geometric "
            "forms, clean edges, flat even light, matte colours, drawn rather than rendered.",
    "papercut": "A flat 2D paper-collage illustration: simple shapes cut from matte coloured paper and laid flat side by side, "
                "each shape one solid colour, crisp cut edges, flat even light, drawn rather than rendered.",
    "painted": "A flat 2D gouache illustration: flat opaque brush strokes, simple bold shapes, visible paper grain, calm "
               "editorial picture-book style, flat even light, painted rather than rendered.",
    "line": "A flat 2D editorial illustration with confident even outlines and solid flat colour fills, simple shapes, flat "
            "even light, drawn rather than rendered.",
}  # fmt: skip
FLAT_END = "Everything is a simple flat 2D illustration: solid colour shapes, matte surfaces, simplified stylised shapes, like a modern picture book."
_RENDER_WORDS = re.compile(r"\b(gleaming|glossy|shiny|polished|reflective|metallic|photorealistic|realistic|cinematic|"
                           r"hyper-?detailed|3D|three-dimensional)\b,?\s*", re.I)  # fmt: skip


def flat_subject(subject: str) -> str:
    """Claude's picture description without render words ("a gleaming sedan" -> "a sedan"): they pull the model to 3D."""
    return re.sub(r"\s{2,}", " ", _RENDER_WORDS.sub("", subject)).strip()
CUTOUT_PROMPT = (
    "A minimal flat cut-paper collage illustration in a clean editorial vector style, showing only {subject}. "
    "It is built from a few large flat shapes of matte coloured paper with crisp, slightly irregular hand-cut edges, layered "
    "so that each shape casts a small soft shadow. Bold, simplified geometric silhouettes; every surface is one single flat "
    "colour. Exact colours: {parts}. These are the only colours of the subject. {placement} {background}"
)
CUTOUT_PLACE = {"keyed": "The subject is shown whole and centred, large, filling about three quarters of the image.",
                "wide": "A few cut-paper shapes stand side by side in a calm row across the middle, with empty space above and below."}  # fmt: skip
CUTOUT_BACK = {"keyed": "It is a single paper sticker photographed against a studio chroma-key screen: the whole background is one "
                         "perfectly flat, untextured, evenly lit pure {key} ({keyhex}) colour from edge to edge, and only the "
                         "sticker itself is paper.",
               "wide": "Behind them, the background is one completely flat, uniform, solid {back} colour from edge to edge."}  # fmt: skip
KEY_HEX = {"green": "#00B140", "magenta": "#FF00FF"}  # the worker's key colours (workers/qwen/generate.py KEYS)
KEYED_KINDS = ("icon", "square")  # cut-paper objects are keyed out and sit directly on their card, like Claude's drawings
# qwen_style "drawing" (OWNER 2026-11-18: "the drawings made by Qwen, same quality as Claude"): every picture but the maps
# is drawn by Qwen-Image in the look's own art style, from a detailed brief Claude writes per picture (house_picture.md),
# on a flat key colour that is keyed out (transparent, like an SVG), then every pixel is snapped to the palette.
DRAWN_KINDS = ("wide", "square", "icon", "panorama")
# pictures "mixed" (OWNER 2026-11-18, the default): Claude draws (icons, maps, the panorama, and any picture that gets
# callouts, whose parts must be exactly where the labels point); Qwen paints the PICTURES (wide scenes and square
# objects) in the look's own art style and Claude's colours, from Claude's brief; no review step.
MIXED_KINDS = ("wide", "square")
MIXED_NOTE = """PICTURES: you draw the icons, maps and the panorama yourself (later, in the art style). Art of kind wide and
square becomes a PICTURE painted by an image model in the look's art_style and palette from briefs written later,
except a piece used by `annotate` (you draw that one, so its parts are exactly where the callouts point). Leave
`colors`, `backdrop` and `picture_style` null. Each picture shows ONE clear subject (an object, a vehicle, a building,
a machine, a group of anonymous figures, a simple landscape): nothing that carries writing (signs, screens, papers,
banknote faces, labels), no flags, logos or faces."""
DRAW_SIZE = {"wide": (1664, 928), "square": (1328, 1328), "icon": (1024, 1024), "panorama": (2304, 576)}
LINE_STYLES = ("line", "doodle", "blueprint")  # strokes only: thin shapes, so a gentler cleanup and no edge erosion
DRAWING_NOTE = """PICTURES: art of kind wide, square, icon and panorama will be drawn by an image model in the look's art_style
from briefs written later (maps stay vector drawings so their pins can animate). Leave `colors`, `backdrop` and
`picture_style` null. Each piece shows ONE clear, simple subject (an object, a vehicle, a building, a machine, a group of
anonymous figures, a simple landscape): nothing that carries writing (signs, screens, papers, banknote faces, labels),
no flags, logos or faces. For an annotate or zoom piece, the description says where each part is in the picture."""
SPEAKER_NOTE = """REAL PHOTO: a real HD photo of {name} ({role}), taken from the episode's own video, is available as art
id `speaker` (do not list it in `art`). Use it once where the short introduces them or turns to what they say: a `hero`
scene (variant `circle` or `card`) with their name as `label`. A `quote` scene by them shows the photo automatically.
Never describe or draw this person in any other art piece."""
SHOTS_NOTE = """THE OWNER'S OWN PICTURES of the project (screenshots, diagrams, a logo) are available as art ids of kind photo
(do not list them in `art`): {shots}. Show each one at most once, in a `hero` scene (variant `card`) at the moment the
narration talks about what it shows, with a 1-3 word `label`. Use the ones that fit; you need not use all. Never redraw
or describe them in another art piece."""
MAX_SHOTS = 6
PROJECT_NOTE = """LINKEDIN BUILD WALKTHROUGH. This short shows how the project was BUILT: the problem, the tools, the build steps
and the result. It is not a podcast explainer, so it looks and flows differently. Devices, roughly in this order:
- open with a `headline` (the problem or the result) or a `hero` (variant card) of the owner's main screenshot;
- one `stack` scene (variant rows or grid) where the narration names the tools: one item per tool, `label` = the tool's
  name as said (or its role, e.g. "AI model", when no name is said), `note` = its job in <= 28 characters, `at` = its
  word, optional icon `art`;
- a `flow` scene (variant vertical or horizontal) where the narration says what happens when it runs: 3-5 items in order
  (`label` the tool or stage, optional `note`, `at` its word), and the scene's `label` = the thing that moves through it
  (e.g. "invoice", "lead");
- one `build` scene PER BUILD STEP the narration gives, in order: `value` = the step number (1, 2, 3 ...), `total` = how
  many steps, `text` = the action in <= 40 characters as an instruction ("Add a webhook trigger"), `label` = the tool of
  that step as said (or null), `at` = the word where that step starts, optional `art` (an icon, or the owner's
  screenshot that shows it). Build scenes may follow each other;
- `hero` (variant card) for the owner's screenshots, `list` (variant rows) for "what you need", `steps` for a short
  recap; close with a `headline` or an `endcard` on the result.
ILLUSTRATE EVERYTHING, simply: every `stack` item, every `flow` item and every `build` scene gets its own `art`: a clear
icon or small drawing of what that tool or step DOES (an envelope for an inbox, a chip for an AI model, a magnifier for a
check, a cabinet for a database), one idea per picture, recognisable at a glance, no words or interface screens in it.
Show "what we built" as a wide drawing of the idea itself (things going in, the result coming out), not as a screenshot.
Never use gauge, big-number, bars, blocks, units, scale, compare, map, quote, question, photo or timeline: no charts and no
statistics devices. Look: a clean, professional product look: `chrome` none, `cards` soft or outline, `background` plain or dots, `art_style` flat or line."""
# OWNER 2026-12-04: educational shorts (the app's "Explain a topic" tab, project kind "lesson"): a hand-drawn lesson on a
# tech / AI / data topic. The look is always `doodle` (forced in design). Pictures "mixed" (OWNER 2026-12-04): Qwen-Image draws
# the big pictures (wide, square) in doodle style from Claude's briefs; Claude draws the icons and diagrams, which draw themselves.
LESSON_NOTE = """EDUCATIONAL DOODLE LESSON. This short TEACHES one tech / AI / data idea, like a teacher sketching on a whiteboard while
talking: every sentence gets a drawing that appears stroke by stroke as it is said. It is not a podcast story and not a
product walkthrough. Devices that teach well, roughly following the narration:
- the hook: a `question` (the viewer's question, `at` its key word) or a `headline`;
- WHAT IT IS: a `hero` (variant card or circle) with a doodle of the idea itself, `label` = the term;
- THE ANALOGY: `compare` (variant side or wipe: the everyday thing vs the real thing) or `annotate` (the analogy drawing
  with callouts naming which part is which);
- HOW IT WORKS: `flow` (variant vertical: the horizontal one is too small to read on a phone; 3-5 items in order, `label` = the thing that moves through it,
  each item with its own icon `art`) or `steps` (variant chain) for "First / Then / Finally", one item per step at its
  word; `zoom` to look inside one part;
- THE EXAMPLE: `annotate` on a drawing of the example (a small table, a document, a chart) or `bars` / `big-number` /
  `units` when the example has numbers (only numbers the narration says out loud: never a count made up for a picture);
- THE MISTAKE: `compare` (myth vs fact) or `list` (variant rows);
- close with a `headline` (the takeaway) or an `endcard`.
`stack` (variant rows or grid: the parts of a system, one card per part with its job) is fine when the narration names
the parts. Never `photo`, `quote`, `build`, `map`, `gauge`, `timeline` or `blocks`.
DRAW EVERYTHING: every hero, flow item, stack item, annotate and zoom gets its own simple doodle (`art`): one idea per
drawing, recognisable at a glance, the way a good teacher would sketch it (a stack of papers for documents, a magnifier
for search, a brain-shaped chip for a model, a cylinder for a database, arrows between them). No words inside drawings.
Look: `art_style` doodle (always); a light paper or whiteboard `bg` (off-white, cream, pale grey) with dark marker `ink`
and ONE bright marker `accent`; `texture` paper or none; `background` plain or dots; `cards` outline or none; `motion`
smooth or bouncy (the drawing must have time to draw itself); `captions` highlight or block; `chrome` none."""
# OWNER 2026-12-07: a NEWS short (Reddit tab > Latest news > Make the video): a lesson made from this week's news
# articles, with voice and captions but NOT doodles ("a different style than doodling"): clean cards, data devices and
# illustrations in flat / line / blueprint / cutout (the owner's pick, or the designer's when "auto").
NEWS_NOTE = """NEWS EXPLAINER. This short explains ONE piece of this week's tech / AI / data news: what happened, why it matters,
how it works, the numbers, and the catch. It is not a doodle lesson and not a podcast story: a crisp, modern news look.
Devices, roughly following the narration:
- the hook: a `headline` (the news in a few words) or a `big-number` when the hook is a figure;
- WHAT HAPPENED: a `hero` (variant card) with an illustration of the product or idea, `label` = its name as said;
- WHY IT MATTERS / HOW IT WORKS: `flow` (variant vertical, 3-5 items in order, each with its own icon `art`), `steps`
  (variant chain) for "First / Then", `stack` (variant rows) when the narration names the parts, `annotate` or `zoom`;
- THE NUMBERS: `big-number`, `bars`, `compare`, `units`, `scale` or `gauge`, ONLY with numbers the narration says out loud;
  a `timeline` when the narration gives dates;
- THE CATCH: `compare` (variant side: what it does vs what it doesn't) or `list` (variant rows);
- close with a `headline` (the takeaway) or an `endcard`.
Never `photo`, `quote` or `build`. Illustrate products and ideas as simple objects (a database cylinder, a chip, a
cloud, a server rack, a document stack): no logos, brand marks, screenshots or real people.
Look: `art_style` {art_style}; a calm, modern palette (dark or light) with ONE strong accent; `cards` soft or outline;
`background` plain, dots or grid; `motion` snappy or smooth; `captions` highlight or block; `chrome` none."""
NEWS_BANNED = {"photo", "quote", "build"}
NEWS_STYLES = ("flat", "line", "blueprint", "cutout")
LESSON_DEVICES_OK = {"stack", "flow"}  # project devices a lesson (or a news short) may use
LESSON_BANNED = {"photo", "quote", "build", "map", "gauge", "timeline", "blocks"}
DRAW_STYLES = {  # positive words only (Lightning ignores negative prompts); mirrors ART_STYLES, Claude's own SVG rules
    "line": "A minimalist editorial line drawing in clean vector style, like a hand-drawn SVG illustration: every shape is "
            "drawn only with smooth, confident outlines of one single even stroke weight with rounded ends, shapes left open "
            "and unfilled, simple forms, generous empty space, a crisp and airy look.",
    "doodle": "A playful hand-drawn felt-tip marker doodle in clean vector style: thick outlines of one even weight with a "
              "gentle hand wobble, a few short parallel hatching strokes for shade, simplified friendly shapes, a few areas "
              "filled with one flat light colour.",
    "flat": "A flat vector illustration in the style of a modern editorial icon set: built from simple geometric filled "
            "shapes, each one a single perfectly uniform solid colour, crisp clean edges, a clear bold silhouette, shapes "
            "defined purely by areas of colour, a few thin dark lines for small details.",
    "blueprint": "A precise technical blueprint drawing in clean vector style: thin even pen lines of one weight, thinner "
                 "dashed construction lines, small centre marks and circles, an orthographic view, lines only, shapes left "
                 "open and unfilled, exact and engineered.",
    "cutout": "A flat digital vector illustration with a cut-paper look: the subject alone, built from a few large solid shapes "
              "with clean smooth edges, its parts overlapping in simple layers, bold simplified silhouettes, every shape one "
              "perfectly uniform clean colour, a crisp graphic look like a modern editorial SVG.",
}  # fmt: skip
# OWNER 2026-12-04 ("the doodling was not consistent"): a lesson's Qwen pictures sit next to Claude's self-drawing icons,
# so they are drawn the same way: clean ink outlines, light plain insides, the accent on one small part only (no grey
# shading, no hatching, no whole object in the accent, no paper specks)
LESSON_DRAW_STYLE = ("A clean hand-drawn marker doodle in crisp vector style, like a whiteboard sketch by a good teacher: "
                     "thick smooth dark outlines of one even weight with rounded ends, simple friendly shapes, insides left "
                     "plain and light, flat and clean, one small detail picked out in a single bright colour.")
LESSON_BRIEF_RULE = ("LESSON PICTURES: these sit next to self-drawing marker icons, so keep them just as clean. Write NO "
                     "shading, hatching, texture, gradients or stains into `picture`. Colours: outlines and small details `ink`; "
                     "every large area `card` or `tint` (light and plain); `accent` on exactly ONE small part (a lens rim, a "
                     "button, a tag, one page: never a whole object, the body of a figure or most of the picture); `muted` "
                     "only for a thin secondary part.")
DRAW_QUALITY = ("Every object is complete, intact and well formed, with correct proportions, clean straight or smoothly curved "
                "outlines and solid even colour fills; simple shapes, generous spacing, nothing broken, melted or torn.")
DRAW_PLACE = {
    "icon": "One single subject, centred, drawn large and bold so it reads at a small size, with an even margin of empty "
            "background on all four sides.",
    "square": "One subject, centred, filling about three quarters of the image, with an even margin of empty background on "
              "all four sides.",
    "wide": "A wide composition spread from left to right across the image, with an even margin of empty background along "
            "every edge.",
    "panorama": "A long, low horizontal strip read from left to right: small simple things stand side by side, evenly spaced, "
                "on one continuous thin ground line running the full width, with empty background above them.",
}  # fmt: skip
DRAW_BACK = "Isolated on a plain, solid, pure {name} background, one even colour from edge to edge, with nothing else on it."
# s07: a green key made Qwen paint mint, add green blobs and tint the subject green; the card colour drifted onto the
# palette's tint. Pure white (or black for dark palettes) is what Qwen paints exactly; snap.py flood-fills it away.
MAX_CHARS = {"text": 40, "swap_text": 40, "label": 30, "lo": 14, "hi": 14}


def house_dir(run_dir: Path, sid: str) -> Path:
    return run_dir / "house" / sid


def _sha(*parts: str) -> str:
    return hashlib.sha1("\x00".join(parts).encode("utf-8")).hexdigest()


# --- text helpers -------------------------------------------------------------------------------------------------


def _norm(w: str) -> str:
    return re.sub(r"[^a-z0-9'-]", "", w.lower().replace("’", "'"))


_NUMLIKE = re.compile(r"^[$€£#~+-]?[\d.,]+[%xX+]?$")


def _units(words: list[str]) -> list[str]:
    """Words that stay on one line together (OWNER 2026-12-23, "the text are not alligned"): a number or a one/two-letter
    word joins the word after it, so a line never ends on "5" or "a" ("5 steps", "a month", "No one-size-fits-all")."""
    out: list[str] = []
    carry = ""
    for k, w in enumerate(words):
        w = f"{carry} {w}" if carry else w
        carry = ""
        core = w.split()[-1].strip(".,:;!?()\"'")
        if k < len(words) - 1 and (len(core) <= 2 or _NUMLIKE.match(core)):
            carry = w
        else:
            out.append(w)
    if carry:
        out.append(carry)
    return out


def _greedy(units: list[str], per_line: float) -> list[str]:
    lines: list[str] = []
    for w in units:
        if lines and len(lines[-1]) + 1 + len(w) <= per_line:
            lines[-1] += " " + w
        else:
            lines.append(w)
    return lines


def wrap(words: list[str], per_line: float) -> list[str]:
    """Greedy wrap, then balanced: the narrowest width that still needs the same number of lines, so the last line is
    never one lonely word ("Every / spike, a / reason" -> "Every spike, / a reason")."""
    units = _units(words)
    if not units:
        return []
    best = _greedy(units, per_line)
    w, floor = per_line, max(len(u) for u in units)
    while w - 1 >= floor:
        w -= 1
        t = _greedy(units, w)
        if len(t) > len(best):
            break
        best = t
    return best


def fit(text: str, font: str, max_w: float, max_px: int, min_px: int, max_lines: int) -> tuple[int, list[str]]:
    """The largest font size (px) at which `text` fits `max_w` in at most `max_lines` lines, and those lines."""
    letters = [c for c in text if c.isalpha()]
    upper = sum(c.isupper() for c in letters) / max(1, len(letters))
    k = FONT_WIDTH.get(font, 0.66) * (1.0 if upper > 0.6 else 0.84)
    words = text.split()
    size = max_px
    while True:
        per_line = max_w / (size * k)
        lines = wrap(words, per_line)
        if (len(lines) <= max_lines and all(len(ln) <= per_line for ln in lines)) or size <= min_px:
            return size, lines
        size -= 4


def fit_lines(given: list[str], font: str, max_w: float, max_px: int, min_px: int, max_total: int) -> tuple[int, list[str]]:
    """Like fit, for text that already has its own line breaks: each given line may wrap, all share one size."""
    text = " ".join(given)
    letters = [c for c in text if c.isalpha()]
    upper = sum(c.isupper() for c in letters) / max(1, len(letters))
    k = FONT_WIDTH.get(font, 0.66) * (1.0 if upper > 0.6 else 0.84)
    if len(given) <= max_total:  # each given line whole if that still reads big (no "AI does the / writing")
        for size in range(max_px, max(min_px, int(max_px * 0.42)) - 1, -4):
            if all(len(g) <= max_w / (size * k) for g in given):
                return size, list(given)
    size = max_px
    while True:
        per_line = max_w / (size * k)
        lines = [ln for g in given for ln in wrap(g.split(), per_line)]
        if (len(lines) <= max_total and all(len(ln) <= per_line for ln in lines)) or size <= min_px:
            return size, lines
        size -= 4


def accent_html(text: str, accent: str | None) -> str:
    """Escaped text with the accent word(s) wrapped in .acc (matched word by word, so it survives line breaks)."""
    keys = {_norm(w) for w in (accent or "").split() if _norm(w)}
    def one(w: str) -> str:
        e = H.escape(w)
        e = f'<span class="nb">{e}</span>' if "-" in w.strip("-") else e  # "Add-on" never breaks at its hyphen
        return f'<span class="acc">{e}</span>' if _norm(w) in keys else e
    return " ".join(one(w) for w in text.split())


def lines_html(lines: list[str], accent: str | None) -> str:
    return "".join(f'<span class="ln">{accent_html(ln, accent)}</span>' for ln in lines)


def fmt_num(v: float, dec: int) -> str:
    return f"{v:,.{dec}f}"


def caption_chunks(scene: dict, words: list[dict]) -> list[dict]:
    """The plan's caption chunks timed on the real words: [{start, end, words: [(text, t, key)]}]."""
    s0, s1 = scene["start"], scene["end"]
    pool = [w for w in words if s0 - 0.15 <= w["start"] < s1]
    out, k = [], 0
    for chunk in scene.get("captions") or []:
        got = []
        for tok in chunk.split():
            key = "*" in tok
            clean = tok.replace("*", "")
            t = None
            for j in range(k, len(pool)):  # the next spoken word that matches (tolerates small script/voice differences)
                if _norm(pool[j]["word"]) == _norm(clean):
                    t, k = pool[j]["start"], j + 1
                    break
            got.append((clean, t, key))
        times = [t for _, t, _ in got if t is not None]
        if not times:
            continue
        start = min(times)
        out.append({"start": start, "words": [(c, t if t is not None else start, key) for c, t, key in got]})
    for i, c in enumerate(out):
        nxt = out[i + 1]["start"] if i + 1 < len(out) else min(s1, max(t for _, t, _ in c["words"]) + 1.2)
        c["end"] = max(c["start"] + 0.4, min(nxt, s1))
    return out


def all_caption_chunks(plan: dict, words: list[dict]) -> list[dict]:
    """Every caption chunk of the short, matched in order over ALL the words (so a moved cut never drops a word):
    [{start, end, words: [(text, t, key)]}]."""
    out, k = [], 0
    for sc in plan["scenes"]:
        while k < len(words) and words[k]["start"] < sc["start"] - 2.0:  # never drift far behind the scene
            k += 1
        show = sc.get("captions_show") or []  # the supervisor's spelling fixes (video_edit), shown in place of the chunk
        for ci, chunk in enumerate(sc.get("captions") or []):
            got = []
            for tok in chunk.split():
                clean = tok.replace("*", "")
                t = None
                for j in range(k, min(len(words), k + 10)):
                    if _norm(words[j]["word"]) == _norm(clean):
                        t, k = words[j]["start"], j + 1
                        if plan["look"].get("caption_case") == "sentence" and clean.isupper() and clean != "I":
                            clean = re.sub(r"[^\w'’%$-]+$", "", words[j]["word"]) or clean  # the spoken word's own casing
                        break
                got.append((clean, t, "*" in tok))
            times = [t for _, t, _ in got if t is not None]
            if times and ci < len(show) and (show[ci] or "").split():
                got = shown_words(got, show[ci], min(times), max(times))
            if times:
                out.append({"start": min(times), "words": [(c, t if t is not None else min(times), key) for c, t, key in got], "last": max(times)})
    for i, c in enumerate(out):
        nxt = out[i + 1]["start"] if i + 1 < len(out) else c["last"] + 1.2
        c["end"] = max(c["start"] + 0.4, min(nxt, c["last"] + 1.6))
    return out


def shown_words(got: list[tuple], text: str, t0: float, t1: float) -> list[tuple]:
    """A caption chunk shown with other words (the supervisor's fix): word for word on the spoken times when the count
    matches, else spread evenly from the chunk's first to its last spoken word; *word* marks the keyword."""
    toks = text.split()
    if len(toks) == len(got):
        return [(t.replace("*", ""), g[1], "*" in t or g[2]) for t, g in zip(toks, got)]
    step = (t1 - t0) / max(1, len(toks) - 1)
    return [(t.replace("*", ""), round(t0 + i * step, 3), "*" in t) for i, t in enumerate(toks)]


def _beats(sc: dict) -> list[float]:
    ts = [sc[f] for f in TIME_FIELDS if sc.get(f) is not None]
    ts += [it["at"] for it in sc.get("items") or []] + list(sc.get("block_times") or [])
    return ts


def hold_reveals(plan: dict, hold: float = 1.0) -> dict:
    """A copy of the plan where every scene's last reveal stays on screen >= `hold` s: the cut moves later into the
    next scene's lead-in when that scene has room (its first beat and the quote's first word are never touched)."""
    plan = json.loads(json.dumps(plan))
    sc_ = plan["scenes"]
    for k in range(len(sc_) - 1):
        sc, nxt = sc_[k], sc_[k + 1]
        beats = _beats(sc)
        if not beats or nxt["device"] == "quote":
            continue
        need = max(beats) + hold - sc["end"]
        if need <= 0:
            continue
        nb = _beats(nxt)
        limit = min((min(nb) - 0.3) if nb else nxt["end"] - 1.5, nxt["end"] - 1.5)
        new_end = min(sc["end"] + need, limit)
        if new_end > sc["end"]:
            sc["end"] = nxt["start"] = round(new_end, 3)
    return plan


# --- look ---------------------------------------------------------------------------------------------------------


def on_accent(p: dict) -> str:
    """The palette colour that reads best on the accent."""
    return max((p["ink"], p["bg"], p["card"]), key=lambda c: T.contrast(c, p["accent"]))


def tint(p: dict) -> str:
    """Light fill for drawings: the card colour moved 30% towards muted."""
    a, b = T.rgb(p["card"]), T.rgb(p["muted"])
    return "#" + "".join(f"{round((x + (y - x) * 0.3) * 255):02X}" for x, y in zip(a, b))


LOOK_KEYS = ("art_style", "motion", "background", "transition", "score", "texture", "cards")  # text style is fixed (config house.*)


def look_problems(look: dict, recent: list[dict]) -> list[str]:
    p, c, out = look["palette"], T.contrast, []
    if c(p["ink"], p["bg"]) < 4.5:
        out.append(f"ink {p['ink']} on bg {p['bg']} is {c(p['ink'], p['bg']):.1f}:1 (needs 4.5)")
    if look["cards"] != "none" and c(p["ink"], p["card"]) < 4.5:
        out.append(f"ink {p['ink']} on card {p['card']} is {c(p['ink'], p['card']):.1f}:1 (needs 4.5)")
    if c(p["accent"], p["bg"]) < 3:
        out.append(f"accent {p['accent']} on bg {p['bg']} is {c(p['accent'], p['bg']):.1f}:1 (needs 3)")
    if look["cards"] != "none" and c(p["accent"], p["card"]) < 3:
        out.append(f"accent {p['accent']} on card {p['card']} is {c(p['accent'], p['card']):.1f}:1 (needs 3)")
    if c(p["muted"], p["bg"]) < 1.6:
        out.append(f"muted {p['muted']} on bg {p['bg']} is {c(p['muted'], p['bg']):.1f}:1 (needs 1.6)")
    if look["captions"] == "block" and c(p["bg"], p["ink"]) < 4.5:
        out.append("block captions: bg text on the ink box needs 4.5:1")
    # text on the accent and accent keywords on the ink box: root_css switches to a readable form by itself
    for r in recent[-3:]:
        same = [k for k in LOOK_KEYS if r.get(k) == look[k]]
        if len(same) >= 5:
            out.append(f"too close to the recent look '{r.get('name')}' (same {', '.join(same)})")
    if recent:
        last = recent[-1]
        if last.get("art_style") == look["art_style"] and last.get("motion") == look["motion"]:
            out.append(f"same art style and motion as the last short ('{last.get('name')}'): change them")
        if (last.get("accent") and T.hue_distance(T.hls(last["accent"])[0], T.hls(p["accent"])[0]) < 20
                and abs(T.luminance(last["bg"]) - T.luminance(p["bg"])) < 0.1):  # fmt: skip
            out.append(f"palette too close to the last short's ('{last.get('name')}'): change the accent or the ground")
    return out


def load_history() -> list[dict]:
    try:
        return json.loads(HISTORY.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def explainers(plan: dict) -> set[str]:
    out = set()
    for sc in plan["scenes"]:
        key = sc["device"] if sc["device"] in EXPLAINERS else f"{sc['device']}:{sc.get('variant')}"
        if key in EXPLAINERS:
            out.add(key)
    return out


def structure(look: dict) -> dict:
    st = {k: look.get(k) or STRUCT_DEFAULT[k] for k in STRUCT_KEYS}
    st["chrome"] = RETIRED_CHROME.get(st["chrome"], st["chrome"])
    return st


def add_history(video: str, sid: str, look: dict, devices: list[str] | None = None, jobs: list[str] | None = None) -> None:
    hist = [h for h in load_history() if not (h.get("video") == video and h.get("short") == sid and h.get("name") == look["name"])]
    hist.append({"video": video, "short": sid, "name": look["name"], **{k: look[k] for k in LOOK_KEYS},
                 "bg": look["palette"]["bg"], "accent": look["palette"]["accent"], **structure(look), "devices": devices or [], "explainers": jobs or []})  # fmt: skip
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    HISTORY.write_text(json.dumps(hist[-30:], indent=1), encoding="utf-8")


def recent_text(recent: list[dict]) -> str:
    if not recent:
        return "(none yet)"
    return "\n".join(f"- '{r.get('name')}': bg {r.get('bg')}, accent {r.get('accent')}, {r.get('art_style')} art, {r.get('motion')} motion, "
                     f"{r.get('background')} background, {r.get('transition')} cuts, {r.get('captions')} captions, "
                     f"{r.get('texture')} texture, {r.get('score')} score; STRUCTURE align {r.get('align', 'center')}, anchor "
                     f"{r.get('anchor', 'middle')}, captions {r.get('caption_position', 'low')}, chrome {r.get('chrome', 'none')}; "
                     f"devices in order: {' > '.join(r.get('devices') or []) or '(unknown)'}; explained with: "
                     f"{', '.join(r.get('explainers') or []) or 'pictures in cards only'}" for r in recent)  # fmt: skip


def _bigrams(devs: list[str]) -> set[tuple[str, str]]:
    return set(zip(devs, devs[1:]))


def structure_problems(plan: dict, recent: list[dict], project: bool = False) -> list[str]:
    """The skeleton must change from short to short: structure fields, opening device, order of devices, variants.
    project: a LinkedIn build walkthrough shows the owner's screenshots and its own devices, not the podcast explainers."""
    out = []
    devs = [sc["device"] for sc in plan["scenes"]]
    st = structure(plan["look"])
    if plan["look"].get("format") == "fullscreen":  # one picture per scene by design: the device-variety rules don't apply
        return out
    if recent:
        last = recent[-1]
        old = structure({k: last.get(k) for k in STRUCT_KEYS})  # retired chrome in the history counts as none
        if all(old[k] == st[k] for k in STRUCT_KEYS):
            out.append(f"same structure as the last short ('{last.get('name')}': {', '.join(f'{k} {st[k]}' for k in STRUCT_KEYS)}): change it")
        if last.get("devices") and last["devices"][0] == devs[0]:
            out.append(f"opens with '{devs[0]}' like the last short: open differently")
    for r in recent[-3:]:
        if r.get("devices"):
            mine = _bigrams(devs)
            shared = len(mine & _bigrams(r["devices"])) / max(1, len(mine))
            if shared > 0.5:
                out.append(f"{shared:.0%} of the scene-to-scene steps repeat '{r.get('name')}': reorder the story")
    jobs = explainers(plan)
    pictures = [a for a in plan["art"] if a["kind"] != "panorama"]
    heroes = sum(1 for sc in plan["scenes"] if sc["device"] == "hero")
    if heroes > 2 and not project:
        out.append(f"{heroes} plain picture scenes (hero): at most 2; give pictures explaining jobs (annotate, zoom, scale, units, wipe, chain, route)")
    if len(pictures) >= 3 and len(jobs) < 2 and not project:
        out.append(f"only {len(jobs)} explaining device(s) ({', '.join(sorted(jobs)) or 'none'}): use at least 2 of annotate, zoom, scale, "
                   "units, compare wipe, steps chain, map route")  # fmt: skip
    if recent and recent[-1].get("explainers") and jobs and jobs <= set(recent[-1]["explainers"]) and not project:
        out.append(f"explains with the same devices as the last short ({', '.join(sorted(jobs))}): use other ones")
    with_variants = [sc for sc in plan["scenes"] if sc["device"] in VARIANTS]
    if len(with_variants) >= 3 and not any(sc.get("variant") not in (None, VARIANTS[sc["device"]][0]) for sc in with_variants):
        out.append("every scene uses its first layout variant: vary them")
    for sc in plan["scenes"]:
        if sc.get("variant") and sc["variant"] not in VARIANTS.get(sc["device"], ()):
            out.append(f"scene {sc['scene']}: '{sc['variant']}' is not a variant of {sc['device']} ({', '.join(VARIANTS.get(sc['device'], ())) or 'none'})")
    return out


# --- plan ---------------------------------------------------------------------------------------------------------

TIME_FIELDS = ("at", "swap_at", "right_at", "attribution_at")


def normalise(plan: dict, duration: float) -> dict:
    """Contiguous scenes from 0 to the end, every beat time inside its scene (fixes small timing slips silently)."""
    scenes = sorted(plan["scenes"], key=lambda s: s["start"])
    for k, sc in enumerate(scenes):
        sc["scene"] = k + 1
        sc["start"] = 0.0 if k == 0 else scenes[k - 1]["end"]
        sc["end"] = duration if k == len(scenes) - 1 else max(sc["start"] + 0.5, scenes[k + 1]["start"])
        lo, hi = sc["start"] + 0.05, max(sc["start"] + 0.05, sc["end"] - 0.3)
        clamp = lambda t: min(hi, max(lo, float(t)))  # noqa: E731
        for f in TIME_FIELDS:
            if sc.get(f) is not None:
                sc[f] = clamp(sc[f])
        if sc.get("block_times"):
            sc["block_times"] = [clamp(t) for t in sc["block_times"]]
        for it in sc.get("items") or []:
            it["at"] = clamp(it["at"])
        sc["sfx"] = [{**e, "t": min(sc["end"] - 0.05, max(sc["start"], e["t"]))} for e in sc.get("sfx") or []]
    plan["scenes"] = scenes
    return plan


def plan_problems(plan: dict, words: list[dict], duration: float, pictures: str = "claude",
                  extra_kinds: dict | None = None, project: bool = False, lesson: bool = False, news: bool = False) -> tuple[list[str], list[str]]:
    """(fatal, soft) problems: fatal ones would break the render, soft ones make a worse video.
    project: a LinkedIn project short (a build walkthrough): its own devices, no podcast charts."""
    from pipeline.studio import _ANALOGY

    fatal, soft = [], []
    for a in plan["art"]:
        if m := _ANALOGY.search(a["description"]):
            fatal.append(f"art '{a['id']}' pictures the speaker's comparison ({m.group(0)!r}), not the real subject: show the real "
                         "people, places or things (the analogy may only be in on-screen words)")  # fmt: skip
    if pictures == "qwen":
        if not plan["look"].get("picture_style"):
            fatal.append("look.picture_style is missing (pictures are rendered)")
        for a in plan["art"]:
            if a["kind"] not in PHOTO_KINDS:
                continue
            cols = a.get("colors") or []
            if len(cols) < 2 or not a.get("backdrop"):
                fatal.append(f"art '{a['id']}': rendered pictures need `colors` (2-5 parts, each a palette role) and a `backdrop`")
            if sum(1 for c in cols if c["color"] == "accent") > 1:
                soft.append(f"art '{a['id']}': the accent paints more than one part (one at most)")
    kinds = {a["id"]: a["kind"] for a in plan["art"]} | (extra_kinds or {})
    scenes = plan["scenes"]
    if plan["look"].get("format") == "fullscreen":
        if T.luminance(plan["look"]["palette"]["bg"]) > 0.25 or T.luminance(plan["look"]["palette"]["ink"]) < 0.5:
            soft.append("full-screen pictures: use a dark bg and a light ink (every word sits over a picture)")
        if sum(1 for sc in scenes if sc["device"] == "photo") < max(2, len(scenes) // 2):
            soft.append("full-screen pictures: most scenes must be `photo` scenes")
    if len(scenes) < 3:
        fatal.append(f"only {len(scenes)} scenes")
    if plan["look"]["background"] == "panorama" and "panorama" not in kinds.values():
        fatal.append("background is 'panorama' but no art piece has kind 'panorama'")

    def art_ok(ref: str | None, allowed: tuple[str, ...], where: str) -> None:
        if ref is None:
            return
        if ref not in kinds:
            fatal.append(f"{where}: art '{ref}' is not in the art list")
        elif kinds[ref] not in allowed:
            fatal.append(f"{where}: art '{ref}' is a {kinds[ref]}, needs {' or '.join(allowed)}")

    for sc in scenes:
        n, dev = sc["scene"], sc["device"]
        where = f"scene {n} ({dev})"
        length = sc["end"] - sc["start"]
        if length < 1.2 or length > 8.5:
            soft.append(f"{where} lasts {length:.1f} s (keep beats 2-6 s)")
        for f in REQUIRED[dev]:
            if sc.get(f) in (None, [], ""):
                fatal.append(f"{where}: needs `{f}`")
        for f, mx in MAX_CHARS.items():
            if sc.get(f) and len(sc[f]) > mx:
                soft.append(f"{where}: `{f}` is {len(sc[f])} characters (max {mx})")
        if dev in ITEM_COUNT and sc.get("items"):
            a, b = ITEM_COUNT[dev]
            if not a <= len(sc["items"]) <= b:
                fatal.append(f"{where}: {len(sc['items'])} items (needs {a}-{b})")
            for it in sc["items"]:
                if dev == "list" and not (it.get("art") or it.get("label")):
                    fatal.append(f"{where}: every item needs art or a label")
                if dev in ("stack", "flow") and it.get("note") and len(it["note"]) > 28:
                    soft.append(f"{where}: item note '{it['note']}' is longer than 28 characters")
                if dev in ("bars", "timeline", "steps", "stack", "flow") and not it.get("label"):
                    fatal.append(f"{where}: every item needs a label")
                if dev == "bars" and it.get("value") is None:
                    fatal.append(f"{where}: every bar needs a value")
                art_ok(it.get("art"), ("icon", "square"), where)
        art_ok(sc.get("art"), {"photo": ("tall",), "hero": ("wide", "square", "photo"), "map": ("map",), "build": ("wide", "square", "icon", "photo"),
                               "question": ("wide", "square", "icon", "photo")}.get(dev, ("wide", "square", "icon", "map")), where)  # fmt: skip
        for side in ("left", "right"):
            if sc.get(side):
                art_ok(sc[side].get("art"), ("square", "icon", "map") + (("wide",) if sc.get("variant") == "wipe" else ()), f"{where} {side}")
                if not sc[side].get("art") and not sc[side].get("value"):
                    fatal.append(f"{where}: `{side}` needs art or a value")
        if dev == "gauge":
            for f in ("gauge_from", "gauge_to"):
                if sc.get(f) is not None and not 0 <= sc[f] <= 1:
                    fatal.append(f"{where}: `{f}` must be 0-1")
        if dev == "blocks" and sc.get("solid"):
            if not 1 <= sc["solid"] <= 12:
                fatal.append(f"{where}: `solid` must be 1-12")
            if sc.get("total") and not sc["solid"] <= sc["total"] <= 60:
                fatal.append(f"{where}: `total` must be between `solid` and 60")
            if sc.get("total") and sc.get("swap_at") is None:
                fatal.append(f"{where}: `total` needs `swap_at`")
            if sc.get("dashed") and sc.get("at") is None:
                fatal.append(f"{where}: `dashed` needs `at`")
            if sc.get("block_times") and len(sc["block_times"]) != sc["solid"]:
                fatal.append(f"{where}: `block_times` needs one time per solid square")
        if dev == "annotate" and sc.get("callouts"):
            if not 2 <= len(sc["callouts"]) <= 4:
                fatal.append(f"{where}: 2-4 callouts")
            for co in sc["callouts"]:
                if len(co["label"]) > 18:
                    soft.append(f"{where}: callout '{co['label']}' is longer than 18 characters")
        if dev in ("annotate", "zoom"):
            art_ok(sc.get("art"), ("wide", "square"), where)
        if dev == "units":
            art_ok(sc.get("art"), ("icon", "square"), where)
            if sc.get("total") and not 4 <= sc["total"] <= 60:
                fatal.append(f"{where}: `total` must be 4-60")
            if sc.get("total") and sc.get("solid") and not 1 <= sc["solid"] <= sc["total"]:
                fatal.append(f"{where}: `solid` must be 1-`total`")
        if dev == "scale":
            for it in sc.get("items") or []:
                if not it.get("art") or not it.get("value") or it["value"] <= 0:
                    fatal.append(f"{where}: every item needs `art` and a positive `value`")
        if dev == "compare" and sc.get("variant") == "wipe" and not (sc.get("left", {}) or {}).get("art") or \
                dev == "compare" and sc.get("variant") == "wipe" and not (sc.get("right", {}) or {}).get("art"):  # fmt: skip
            fatal.append(f"{where}: a wipe needs `art` on both sides")
        if dev == "steps" and sc.get("variant") == "chain" and any(not it.get("art") for it in sc.get("items") or []):
            fatal.append(f"{where}: a chain needs `art` on every item")
        if dev == "endcard" and sc.get("lines") and not 1 <= len(sc["lines"]) <= 3:
            fatal.append(f"{where}: 1-3 lines")
        for chunk in sc.get("captions") or []:
            if len(chunk.split()) > 5:
                soft.append(f"{where}: caption chunk '{chunk}' has more than 4 words")
        spoken = [w for w in words if sc["start"] - 0.05 <= w["start"] < sc["end"]]
        if dev != "quote" and spoken:
            got = sum(len(c["words"]) for c in caption_chunks(sc, words))
            if got < 0.8 * len(spoken):
                soft.append(f"{where}: captions cover {got} of its {len(spoken)} spoken words (cover all, in order)")
    devs = [sc["device"] for sc in scenes]
    for k in range(2, len(devs)):
        if devs[k] == devs[k - 1] == devs[k - 2] and not (project and devs[k] == "build"):  # build steps may follow each other
            soft.append(f"scenes {k - 1}-{k + 1} all use '{devs[k]}' (never 3 in a row)")
    if project:
        if banned := sorted(set(devs) & PODCAST_DEVICES):
            fatal.append(f"a LinkedIn build walkthrough never uses {', '.join(banned)}: show the build with stack, build, flow, hero, list, steps")
        if "stack" not in devs:
            fatal.append("no `stack` scene: show the tools of the build (one card per tool with its job)")
        if devs.count("build") < 2:
            fatal.append(f"{devs.count('build')} `build` scene(s): give every build step its own `build` scene (at least 2)")
        bare = [f"scene {sc['scene']} ({sc['device']})" for sc in scenes if (sc["device"] == "build" and not sc.get("art"))
                or (sc["device"] in ("stack", "flow") and any(not it.get("art") for it in sc.get("items") or []))]  # fmt: skip
        if bare:
            soft.append(f"{', '.join(bare)}: give every build step and every stack/flow item its own simple illustration (`art`)")
        steps = [sc for sc in scenes if sc["device"] == "build"]
        if [int(sc.get("value") or 0) for sc in steps] != list(range(1, len(steps) + 1)):
            soft.append("`build` scenes must be numbered 1, 2, 3 ... in order (`value`), with `total` = how many")
    elif used := sorted(set(devs) & (PROJECT_DEVICES - (LESSON_DEVICES_OK if lesson or news else set()))):
        fatal.append(f"{', '.join(used)} are only for LinkedIn project shorts")
    if news and (banned := sorted(set(devs) & NEWS_BANNED)):
        fatal.append(f"a news short never uses {', '.join(banned)}: tell it with headline, hero, flow, steps, big-number, bars, compare, timeline, list")
    if lesson:
        if banned := sorted(set(devs) & LESSON_BANNED):
            fatal.append(f"a doodle lesson never uses {', '.join(banned)}: teach with question, hero, compare, annotate, flow, steps, zoom, list")
        bare = [f"scene {sc['scene']} ({sc['device']})" for sc in scenes if (sc["device"] in ("hero", "annotate", "zoom") and not sc.get("art"))
                or (sc["device"] in ("stack", "flow") and any(not it.get("art") for it in sc.get("items") or []))]  # fmt: skip
        if bare:
            soft.append(f"{', '.join(bare)}: a lesson draws everything: give each of these its own simple doodle (`art`)")
    if len(set(devs)) < min(5, len(devs) - 1):
        soft.append(f"only {len(set(devs))} different devices (use at least 5)")
    return fatal, soft


def narration_input(sid: str, wj: dict, script: dict | None) -> str:
    words, duration = wj["words"], float(wj["duration_s"])
    lines = [f"Short {sid}. Duration: {duration:.3f} s (the last scene ends here)."]
    if script:
        text = " ".join([script.get("hook") or "", *(script.get("body") or []), script.get("payoff") or "", script.get("cta") or ""]).strip()
        lines.append(f"Title: {script.get('title', '')}\nNarration: {text}")
        q = script.get("verbatim_quote")
        if q:
            lines.append(f'Quoted line in it: "{q.get("text")}" (said by {q.get("attribution")})')
    lines.append("Spoken words with their start times (s), one sentence per line:")
    sent: dict[int, list[str]] = {}
    for w in words:
        sent.setdefault(int(w.get("sentence", 0)), []).append(f"{w['start']:.2f} {w['word']}")
    lines += ["  " + " | ".join(v) for _, v in sorted(sent.items())]
    return "\n".join(lines)


GPU_LOCK = threading.Lock()  # one GPU job at a time (Qwen pictures, the outro voice) when shorts are made in parallel
HISTORY_LOCK = threading.Lock()  # house_looks.json is read-modify-written by every design
FULLSCREEN_NOTE = """FORMAT: FULL-SCREEN PICTURES (the owner chose this for the short). Nearly every scene uses device `photo`:
one painted picture fills the whole 9:16 screen, the camera moves slowly across it, a bold headline sits on top.
- Each `photo` scene: `art` = an art piece of kind `tall` describing ONE complete scene for that moment, like a still
  from a film: a real place with the people or things the words are about, concrete and visual (never one object on a
  plain background). Anonymous, faceless people only; no text, letters, numbers, signs, screens with writing, logos,
  flags or real landmarks. Keep the top quarter and the bottom third calm (sky, wall, floor, a table top): the headline
  and the captions sit there.
- `text`: a bold headline of 2-6 words for that moment (a number like "80%" may be the headline; `accent` colours a
  word of it); optional `label`: a 1-3 word kicker above it; optional `focus` (a region) where the camera drifts to.
- A different picture for every scene. Something that comes back (the same person, the same desk) is described the
  same way each time so it looks the same.
- You may also use `quote` for the guest's own words and at most one `big-number` or `compare` scene; everything else
  is `photo`.
- look: `picture_style` (painted, papercut, flat or line) to suit the story; a DARK `bg` with LIGHT `ink`
  (every word sits over a picture); `cards` none; `background` plain; `chrome` none; `caption_position`
  low; `anchor` top."""
FS_CLIPPING = ("wipe",)  # transitions that clip the stage box: they would crop a full-screen picture to the content area
FS_ROOT = ' class="fsmode"'  # the captions page of a full-screen short: words get a shadow over the pictures
FS_PANS = [(0, 0, 1.14), (-38, 0, 1.12), (38, -26, 1.12), (0, 34, 1.13), (-28, -36, 1.12), (30, 22, 1.13)]  # x, y, scale over a scene
FS_FOCUS = {"top-left": (-40, -40), "top": (0, -40), "top-right": (40, -40), "left": (-45, 0), "center": (0, 0), "right": (45, 0),
            "bottom-left": (-40, 40), "bottom": (0, 40), "bottom-right": (40, 40)}  # fmt: skip
DESIGN_CHOICE = "design_choice.json"  # the owner's design pick per short, from the app: {sid: {"look", "look_from", "hint"}}
LOOK_NOTE = """THE OWNER PICKED THIS LOOK (from the short '{name}' they liked). Use it EXACTLY as given: the same palette, fonts,
art style, motion, background, transition, texture, cards, captions, score and layout. Do not invent another look; design
this short's scenes and art for it (its art style decides how every drawing is made). The look:
{look}"""


def design_choice(run_dir: Path, sid: str) -> dict:
    """The owner's design pick for one short (empty = Claude designs a new look)."""
    f = run_dir / DESIGN_CHOICE
    return (json.loads(f.read_text(encoding="utf-8")).get(sid) or {}) if f.exists() else {}


def design(cfg, run_dir: Path, sid: str, log, bias: str = "", redesign: bool = False, pictures: str = "claude",
           speaker: dict | None = None, look: dict | None = None, fmt: str = "explainer", shots: dict[str, str] | None = None) -> dict:
    """plan.json for one short (cached by its inputs): look + art + timed scenes, checked and repaired once.
    look: a look the owner picked (another short's): Claude designs the scenes for it and it is kept exactly."""
    from pipeline.schemas.house import HousePlan

    hd = house_dir(run_dir, sid)
    hd.mkdir(parents=True, exist_ok=True)
    wj = json.loads((run_dir / "audio" / f"{sid}.words.json").read_text(encoding="utf-8"))
    words, duration = wj["words"], float(wj["duration_s"])
    script = None
    sp = run_dir / "scripts.json"
    if sp.exists():
        script = next((s for s in json.loads(sp.read_text(encoding="utf-8")).get("scripts", []) if s.get("short_id") == sid), None)
    text = narration_input(sid, wj, script)
    if pictures == "qwen":
        text += "\n\n" + PHOTO_NOTE
    elif pictures == "qwen-drawing":
        text += "\n\n" + DRAWING_NOTE
    elif pictures == "mixed":
        text += "\n\n" + MIXED_NOTE
    if speaker:
        text += "\n\n" + SPEAKER_NOTE.format(name=speaker["name"], role=speaker.get("role") or "the guest")
    if shots:  # a LinkedIn project short: the owner's screenshots, shown as they are
        text += "\n\n" + SHOTS_NOTE.format(shots="; ".join(f"`{k}` ({about})" for k, about in shots.items()))
    extra = ({"speaker": "photo"} if speaker else {}) | {k: "photo" for k in shots or {}}
    from pipeline import project as project_mod

    is_lesson = project_mod.is_lesson(run_dir)  # an educational doodle lesson: teaching devices, always doodle art
    is_news = is_lesson and project_mod.is_news(run_dir)  # a news short: a lesson's pipeline, its own look (never doodle)
    news_style = project_mod.load_info(run_dir).art_style if is_news else "auto"
    is_project = project_mod.is_project_dir(run_dir) and not is_lesson
    if is_news:
        text += "\n\n" + NEWS_NOTE.format(art_style=news_style if news_style in NEWS_STYLES else "flat, line, blueprint or cutout (never doodle)")
    elif is_lesson:
        text += "\n\n" + LESSON_NOTE
    elif is_project:  # a LinkedIn build walkthrough: its own devices and order, no podcast charts
        text += "\n\n" + PROJECT_NOTE
    if look:
        text += "\n\n" + LOOK_NOTE.format(name=look.get("name", "?"), look=json.dumps(look, ensure_ascii=False))
    if fmt == "fullscreen":
        text += "\n\n" + FULLSCREEN_NOTE
    prompts ="".join((llm.PROMPTS_DIR / p).read_text(encoding="utf-8") for p in (PLAN_PROMPT,))
    eng = llm.engine_for(cfg, "design")
    key = _sha(text, prompts, bias) if eng == "claude" else _sha(text, prompts, bias, eng)
    plan_p, meta_p = hd / "plan.json", hd / "design.json"
    if not redesign and plan_p.exists() and meta_p.exists():
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
        if meta.get("key") == key:
            log.info("house design: cached (%s)", meta.get("look"))
            return json.loads(plan_p.read_text(encoding="utf-8"))
    recent = [] if look else [h for h in load_history()][-6:]  # a picked look is meant to repeat: no "too close to recent" checks
    variables = {"recent": recent_text(recent), "bias": bias or "(none)"}
    t0 = time.monotonic()

    def ask(inp: str) -> tuple[dict, list[str], list[str]]:
        rep = llm.complete(PLAN_PROMPT, inp, HousePlan, engine=llm.engine_for(cfg, "design"), config=cfg, variables=variables)
        p = normalise(rep.model_dump(), duration)
        if look:
            p["look"] = {**p["look"], **look}  # the owner's pick, exactly
        if is_news:  # OWNER 2026-12-07: news shorts are never doodles; the owner's pick wins
            p["look"].update(art_style=news_style if news_style in NEWS_STYLES else p["look"]["art_style"] if p["look"]["art_style"] in NEWS_STYLES else "flat",
                             picture_style=None)  # fmt: skip
        elif is_lesson:  # a lesson is always drawn as doodles that draw themselves (whatever was answered or picked)
            p["look"].update(art_style="doodle", picture_style=None)
        if fmt == "fullscreen" and not is_lesson:  # the frame every full-screen picture needs, whatever was answered
            p["look"].update(format="fullscreen", background="plain", cards="none", caption_position="low", anchor="top",
                             picture_style=p["look"].get("picture_style") or "painted")  # fmt: skip
            if p["look"].get("chrome") in ("header", "frame", "progress"):  # OWNER 2026-12-07: no header / progress bar
                p["look"]["chrome"] = "none"
            if p["look"].get("transition") in FS_CLIPPING:
                p["look"]["transition"] = "slide"
        fatal, soft = plan_problems(p, words, duration, pictures, extra_kinds=extra or None, project=is_project, lesson=is_lesson and not is_news,
                                    news=is_news)  # fmt: skip
        return p, fatal + look_problems(p["look"], recent), soft + structure_problems(p, recent, project=is_project)

    plan, fatal, soft = ask(text)
    rounds = 1
    if fatal or soft:
        log.info("house design: %d problem(s), asking for a repair: %s", len(fatal) + len(soft), "; ".join((fatal + soft)[:4]))
        fix = (f"{text}\n\n---\nYOUR PREVIOUS DESIGN (JSON):\n{json.dumps(plan, ensure_ascii=False)}\n\n"
               "It has these problems. Return the WHOLE corrected design (keep what is fine):\n- " + "\n- ".join(fatal + soft))  # fmt: skip
        p2, f2, s2 = ask(fix)
        rounds = 2
        if (len(f2), len(s2)) <= (len(fatal), len(soft)) or (fatal and not f2):
            plan, fatal, soft = p2, f2, s2
    hard = [f for f in fatal if "contrast" not in f and ":1" not in f and "close to" not in f and "same art style" not in f]
    if hard:
        raise RuntimeError("house design still broken after a repair: " + "; ".join(hard))
    plan_p.write_text(json.dumps(plan, indent=1, ensure_ascii=False), encoding="utf-8")
    meta = {"key": key, "look": plan["look"]["name"], "why": plan["look"]["why"], "rounds": rounds, "seconds": round(time.monotonic() - t0, 1),
            "problems_left": fatal + soft, "bias": bias}  # fmt: skip
    meta_p.write_text(json.dumps(meta, indent=1, ensure_ascii=False), encoding="utf-8")
    with HISTORY_LOCK:
        add_history(run_dir.name, sid, plan["look"], [sc["device"] for sc in plan["scenes"]], sorted(explainers(plan)))
    log.info("house design: '%s' in %.0f s (%d call(s), %d problem(s) left)", plan["look"]["name"], meta["seconds"], rounds, len(fatal + soft))
    return plan


# --- art ----------------------------------------------------------------------------------------------------------


def art_file(d: Path, piece: dict, style: str, engine: str = "claude") -> Path:
    """A drawing's cache file: by style + kind + description (+ the model, when it is not Claude)."""
    parts = (style, piece["kind"], piece["description"]) + (() if engine in ("claude", "") else (engine,))
    return d / f"{piece['id']}-{_sha(*parts)[:8]}.svg"


def draw_art(cfg, run_dir: Path, sid: str, plan: dict, log, skip: set[str] | None = None) -> dict[str, str]:
    """Every art piece of the plan (except `skip`), drawn by Claude in the look's art style; cached by style + kind +
    description."""
    from pipeline.schemas.studio import SvgBatch
    from pipeline.svgart import clean_svg

    d = house_dir(run_dir, sid) / "art"
    d.mkdir(parents=True, exist_ok=True)
    style = plan["look"]["art_style"]
    pieces = {a["id"]: a for a in plan["art"] if a["id"] not in (skip or set())}
    eng_of = {k: art_engine(cfg, a) for k, a in pieces.items()}  # who draws each piece (pictures may have their own model)
    for attempt in range(2):
        todo = [p for p in pieces.values() if not art_file(d, p, style, eng_of[p["id"]]).exists()]
        if not todo:
            break
        # one piece per call, all at once: the step takes as long as the slowest single drawing (was 2 per call in
        # rounds of 4: 5 pieces took 183 s on 2026-11-23); CLAUDE_SLOTS caps the processes across parallel shorts
        groups = [[p] for p in todo]
        log.info("house art (%s): drawing %d piece(s) in %d call(s)%s", style, len(todo), len(groups), " (retry)" if attempt else "")

        def call(group: list[dict]) -> None:
            text = "Draw these pieces:\n" + "\n".join(f'- id "{p["id"]}" ({p["kind"]}): {p["description"]}' for p in group)
            eng = eng_of[group[0]["id"]]
            try:
                rep = llm.complete(ART_PROMPT, text, SvgBatch, engine=eng, config=cfg, variables={"style": ART_STYLES[style]})
            except llm.LLMError as e:
                log.warning("house art call failed: %s", str(e)[:200])
                return
            for a in rep.assets:
                if a.id in pieces and pieces[a.id] in group:
                    try:
                        art_file(d, pieces[a.id], style, eng).write_text(clean_svg(a.svg), encoding="utf-8")
                    except ValueError as e:
                        log.warning("house art %s rejected: %s", a.id, e)

        ctxs = [contextvars.copy_context() for _ in groups]  # each worker thread keeps the caller's call log
        with ThreadPoolExecutor(max_workers=min(6, len(groups))) as ex:
            list(ex.map(lambda cg: cg[0].run(call, cg[1]), zip(ctxs, groups)))
    missing = [p["id"] for p in pieces.values() if not art_file(d, p, style, eng_of[p["id"]]).exists()]
    if missing:
        raise RuntimeError(f"house art could not be drawn: {', '.join(missing)}")
    return {k: art_file(d, p, style, eng_of[k]).read_text(encoding="utf-8") for k, p in pieces.items()}


def art_engine(cfg, piece: dict) -> str:
    """The model that draws one piece: the scene/object pictures (wide, square) follow the picture model when pictures are
    drawn instead of painted (house.pictures "claude", the app's "Pictures made by"); everything else the drawing model."""
    if getattr(getattr(cfg, "house", None), "pictures", "mixed") == "claude" and piece.get("kind") in MIXED_KINDS:
        return llm.engine_for(cfg, "picture")
    return llm.engine_for(cfg, "drawing")


def photo_palette(p: dict) -> dict:
    """The look's palette in the roles workers/qwen/grade.py maps luminance onto (dark -> feature -> line -> light)."""
    dark, light = sorted((p["bg"], p["ink"], p["card"]), key=T.luminance)[0], sorted((p["bg"], p["ink"], p["card"]), key=T.luminance)[-1]
    a, b = T.rgb(p["muted"]), T.rgb(light)
    line = "#" + "".join(f"{round((x + (y - x) * 0.45) * 255):02X}" for x, y in zip(a, b))
    return {"bg_dark": dark, "feature": p["muted"], "line": line, "accent": p["accent"], "bg_light": light}


def photo_look(p: dict) -> str:
    """The palette in words for the image model (no accent: asked for one, Qwen paints a red object into every scene)."""
    from pipeline.studio_render import colour_name

    pp = photo_palette(p)
    return (f"Restrained colour palette for the whole image: {colour_name(pp['bg_dark'])} for the shadows, {colour_name(pp['feature'])} "
            f"and {colour_name(pp['line'])} for large areas and mid-tones, {colour_name(pp['bg_light'])} for highlights; harmonious, "
            "low-saturation colour throughout.")  # fmt: skip


def photo_prompt(cfg, piece: dict, look: dict) -> str:
    """The image prompt: the look's picture style, the subject, and the colours CLAUDE chose for each part (palette roles
    turned into colour names + hex), on the plain backdrop it chose. No palette guessing by the image model."""
    from pipeline import library
    from pipeline.studio_render import colour_name

    pal = look["palette"]
    named = lambda role: f"{colour_name(pal[role])} ({pal[role].upper()})"  # noqa: E731
    subject = library.photo_subject(piece["description"]).strip().rstrip(".")
    if cfg.house.qwen_style == "cutout":  # Claude's own cut-paper drawing style (s03)
        parts = "; ".join(f"{c['part']} {named(c['color'])}" for c in piece.get("colors") or [])
        mode = "keyed" if piece["kind"] in KEYED_KINDS else "wide"
        prompt = CUTOUT_PROMPT.format(subject=subject[0].lower() + subject[1:], parts=parts, placement=CUTOUT_PLACE[mode],
                                      background=CUTOUT_BACK[mode].format(key=library.key_colour(subject), back=named("card"),
                                                                         keyhex=KEY_HEX[library.key_colour(subject)]))  # fmt: skip
        return " ".join(prompt.split())
    frame = "One single subject, shown whole and centred with a generous empty margin around it" if piece["kind"] == "icon" else \
        "One clear subject filling the middle of the frame"
    parts = "; ".join(f"{c['part']} in {named(c['color'])}" for c in piece.get("colors") or [])
    back = named(piece.get("backdrop") or "card")
    style = PICTURE_STYLES.get(look.get("picture_style") or "painted", PICTURE_STYLES["painted"])
    people = "" if library.wants_people(subject) else " Deserted and unpopulated."
    prompt = (f"{style} {flat_subject(subject)}. {frame}.{people} Colours: {parts}. Use only these colours and their lighter and "
              f"darker shades. Plain flat {back} background, completely empty behind the subject. Clean, unmarked, unbranded surfaces.")
    if cfg.studio.lightning and cfg.studio.lightning_guardrails:
        prompt += " " + cfg.studio.lightning_guardrails
    return " ".join(f"{prompt} {FLAT_END}".split())


def tall_prompt(cfg, piece: dict, look: dict) -> str:
    """A full-screen 9:16 painting: a complete scene in the look's picture style, in the short's colour mood."""
    from pipeline import library
    from pipeline.studio_render import colour_name

    pal = look["palette"]
    named = lambda role: f"{colour_name(pal[role])} ({pal[role].upper()})"  # noqa: E731
    subject = library.photo_subject(piece["description"]).strip().rstrip(".")
    style = PICTURE_STYLES.get(look.get("picture_style") or "painted", PICTURE_STYLES["painted"])
    people = "" if library.wants_people(subject) else " No people."
    prompt = (f"{style} {flat_subject(subject)}. A complete vertical scene filling the whole frame edge to edge, a simple, clear "
              f"composition, the main subject in the middle of the frame, calm simple areas at the top and the bottom.{people} "
              f"Colour mood: {named('bg')} and {named('muted')} tones with a few touches of {named('accent')}. No text, letters, "
              "numbers, signs, logos or screens with writing.")  # fmt: skip
    if cfg.studio.lightning and cfg.studio.lightning_guardrails:
        prompt += " " + cfg.studio.lightning_guardrails
    return " ".join(f"{prompt} {FLAT_END}".split())


def make_tall(cfg, run_dir: Path, sid: str, plan: dict, log) -> dict[str, Path]:
    """Qwen-Image paints every `tall` piece as a full-screen 928x1664 scene -> {id: png}. Cached by prompt; one worker run."""
    from pipeline import library
    from pipeline.gpu import require_vram, run_worker

    d = house_dir(run_dir, sid) / "photos"
    d.mkdir(parents=True, exist_ok=True)
    out, jobs = {}, []
    for a in [a for a in plan["art"] if a["kind"] == "tall"]:
        prompt = tall_prompt(cfg, a, plan["look"])
        w, h = PHOTO_SIZE["tall"]
        f = d / f"{a['id']}-tall-{_sha(prompt, str(w), str(h), str(cfg.studio.lightning))[:8]}.png"
        out[a["id"]] = f
        if not f.exists():
            jobs.append({"id": a["id"], "prompt": prompt, "out": str(f), "seed": int(_sha(a["id"], a["description"])[:7], 16), "plate": True,
                         "width": w, "height": h, "negative": library.photo_negatives(a["description"], cfg.studio.picture_style)})  # fmt: skip
    if jobs:
        gpu = cfg.studio.image_gpu
        require_vram(gpu, cfg.studio.image_min_free_vram_gb, stage="house pictures", log=log)
        job = d / "_tall_job.json"
        job.write_text(json.dumps({"items": jobs, "lightning": cfg.studio.lightning, "low_ram": True, "size": 1024, "min_px": 420,
                                   "min_alpha": 0.06, "max_alpha": 0.9, "retries": 2}), encoding="utf-8")  # fmt: skip
        log.info("house pictures: painting %d full-screen picture(s) with Qwen-Image on GPU %d", len(jobs), gpu)
        run_worker("qwen", "generate.py", [str(job)], gpu=gpu, stage="house pictures", log=log, timeout_s=3600)
        missing = [j["id"] for j in jobs if not Path(j["out"]).exists()]
        if missing:
            raise RuntimeError(f"Qwen-Image did not paint: {', '.join(missing)}")
    return out


def make_photos(cfg, run_dir: Path, sid: str, plan: dict, log) -> dict[str, Path]:
    """Qwen-Image renders of the plan's wide/square/icon pieces, graded onto the look's palette -> {id: png}. Cached by
    prompt + size; one worker run on studio.image_gpu (checks free VRAM first, never touches other GPU programs)."""
    from pipeline import library
    from pipeline.gpu import require_vram, run_worker

    d = house_dir(run_dir, sid) / "photos"
    d.mkdir(parents=True, exist_ok=True)
    look = plan["look"]
    pieces = [a for a in plan["art"] if a["kind"] in PHOTO_KINDS]
    jobs = []
    for a in pieces:
        prompt = photo_prompt(cfg, a, look)
        w, h = PHOTO_SIZE[a["kind"]]
        h8 = _sha(prompt, str(w), str(h), str(cfg.studio.lightning))[:8]
        a["_raw"] = d / f"{a['id']}-{h8}.png"
        keyed = cfg.house.qwen_style == "cutout" and a["kind"] in KEYED_KINDS
        if not a["_raw"].exists():
            item = {"id": a["id"], "prompt": prompt, "out": str(a["_raw"]), "seed": int(_sha(a["id"], a["description"])[:7], 16)}
            if keyed:  # rendered on a flat key colour, keyed out and trimmed by the worker (RGBA)
                item["key"] = library.key_colour(a["description"])
            else:
                item |= {"plate": True, "width": w, "height": h, "negative": library.photo_negatives(a["description"], cfg.studio.picture_style)}
            jobs.append(item)
    if jobs:
        gpu = cfg.studio.image_gpu
        require_vram(gpu, cfg.studio.image_min_free_vram_gb, stage="house pictures", log=log)
        job = d / "_job.json"
        job.write_text(json.dumps({"items": jobs, "lightning": cfg.studio.lightning, "low_ram": True, "size": 1024, "min_px": 420,
                                   "min_alpha": 0.06, "max_alpha": 0.9, "retries": 2}), encoding="utf-8")  # fmt: skip
        log.info("house pictures: rendering %d with Qwen-Image on GPU %d", len(jobs), gpu)
        run_worker("qwen", "generate.py", [str(job)], gpu=gpu, stage="house pictures", log=log, timeout_s=3600)
        missing = [j["id"] for j in jobs if not Path(j["out"]).exists()]
        if missing:
            raise RuntimeError(f"Qwen-Image did not render: {', '.join(missing)}")
    out = {a["id"]: a.pop("_raw") for a in pieces}  # Claude chose the colours in the prompt: no grade on top
    if cfg.house.qwen_style == "cutout":  # every pixel -> the nearest colour Claude chose (workers/qwen/snap.py): coloured like a drawing
        pal = look["palette"]
        snapped = {k: v.with_name(v.stem + f"-snap{_sha(json.dumps(pal))[:6]}.png") for k, v in out.items()}
        plates = {a["id"] for a in pieces if a["kind"] not in KEYED_KINDS}
        todo = [{"id": k, "src": str(out[k]), "out": str(snapped[k]), "palette": [pal[r] for r in ("ink", "accent", "muted", "card", "bg")],
                 "backdrop": pal["card"] if k in plates else None} for k in out if not snapped[k].exists()]  # fmt: skip
        if todo:
            job = d / "_snap_job.json"
            job.write_text(json.dumps({"items": todo}), encoding="utf-8")
            py = ROOT / "workers" / "qwen" / ".venv" / "Scripts" / "python.exe"
            r = subprocess.run([str(py), "-I", str(ROOT / "workers" / "qwen" / "snap.py"), str(job)], capture_output=True, text=True,
                               encoding="utf-8", errors="replace")  # fmt: skip
            if r.returncode != 0:
                log.warning("palette snap failed (%s); using the renders as they are", (r.stderr.strip().splitlines() or ["?"])[-1][:200])
            for line in r.stdout.splitlines():
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get("border_plain") is not None and rec["border_plain"] < 0.6:
                    log.warning("house picture %s: only %.0f%% of its border is the plain card colour (a scene was painted behind it)",
                                rec["id"], 100 * rec["border_plain"])  # fmt: skip
        out = {k: (snapped[k] if snapped[k].exists() else v) for k, v in out.items()}
    return out


def draw_palette(p: dict) -> dict[str, str]:
    """The colours a drawing may use, by role, exactly as the renderer paints Claude's SVG classes (c/i, g/m, f, a/af)."""
    return {"ink": p["ink"], "muted": p["muted"], "tint": tint(p), "accent": p["accent"]}


def draw_ground(look: dict, kind: str) -> str:
    """The colour a drawing is drawn on = the colour it sits on in the video (card, or the ground for the panorama and
    for looks without cards)."""
    p = look["palette"]
    return p["bg"] if kind == "panorama" or look.get("cards") == "none" else p["card"]


def draw_backdrop(look: dict) -> str:
    """What Qwen draws on: pure white, or pure black when the palette's colours are lighter (farthest from them all)."""
    cols = [T.rgb(c) for c in draw_palette(look["palette"]).values()]
    gap = lambda hx: min(sum((x - y) ** 2 for x, y in zip(T.rgb(hx), c)) for c in cols)  # noqa: E731
    return "#FFFFFF" if gap("#FFFFFF") >= gap("#000000") else "#000000"


# OWNER 2026-12-04: a chart drawn by Qwen came out as a smeared purple block. A picture made of data (chart, graph,
# axes, table, spreadsheet, grid, diagram) is always Claude's own drawing in a mix: it needs exact marks, not a painting.
CHART_WORDS = re.compile(r"\b(chart|graph|plot|scatter|axis|axes|x-axis|y-axis|histogram|spreadsheet|data table|table of|"
                         r"rows and columns|grid of cells|diagram|flowchart|dashboard|bar chart|pie chart|line chart)\b", re.I)


def chart_like(text: str | None) -> bool:
    """A picture made of data marks (chart, axes, table, diagram): Claude draws it, never Qwen."""
    return bool(CHART_WORDS.search(text or ""))


def qwen_ids(plan: dict, mode: str) -> set[str]:
    """The art pieces Qwen paints in this pictures mode (the rest are Claude's SVG drawings)."""
    if mode == "qwen":
        return {a["id"] for a in plan["art"] if a["kind"] in PHOTO_KINDS}
    if mode == "qwen-drawing":
        return {a["id"] for a in plan["art"] if a["kind"] in DRAWN_KINDS}
    if mode == "mixed":
        annotated = {sc.get("art") for sc in plan["scenes"] if sc["device"] == "annotate"}
        return {a["id"] for a in plan["art"] if a["kind"] in MIXED_KINDS and a["id"] not in annotated and not chart_like(a["description"])}
    return set()


def picture_uses(plan: dict) -> dict[str, list[str]]:
    """{art id: how the scenes use it}: the brief writer needs to know a callout's region, a zoom's focus, a units icon."""
    uses: dict[str, list[str]] = {}
    for a in plan["art"]:
        if a["kind"] == "panorama":
            uses.setdefault(a["id"], []).append("the background strip panning slowly behind every scene, at low opacity")
    for sc in plan["scenes"]:
        dev = sc["device"] + (f" ({sc['variant']})" if sc.get("variant") else "")
        said = " ".join(re.sub(r"\*", "", c) for c in sc.get("captions") or [])[:160]
        refs = [(sc.get("art"), "")] + [(it.get("art"), f" item '{it.get('label') or ''}'") for it in sc.get("items") or []]
        refs += [((sc.get(s) or {}).get("art"), f" {s} side '{(sc.get(s) or {}).get('label') or ''}'") for s in ("left", "right")]
        for ref, role in refs:
            if not ref:
                continue
            u = f"scene {sc['scene']}, {dev}{role}: narration \"{said}\""
            if sc["device"] == "annotate" and ref == sc.get("art"):
                u += "; callouts: " + ", ".join(f"'{c['label']}' points at the {c['region']}" for c in sc.get("callouts") or [])
            if sc["device"] == "zoom" and ref == sc.get("art"):
                u += f"; the camera pushes into the {sc.get('focus')} region" + (f" to show '{sc['label']}'" if sc.get("label") else "")
            if sc["device"] == "units":
                u += f"; drawn {sc.get('total')} times, small, in a grid"
            uses.setdefault(ref, []).append(u)
    return uses


def picture_briefs(cfg, run_dir: Path, sid: str, plan: dict, log, ids: set[str] | None = None) -> dict[str, dict]:
    """{id: {view, picture, colors}}: Claude's detailed brief for every picture Qwen draws (cached by its input)."""
    from pipeline.schemas.house import PictureBriefs
    from pipeline.studio_render import colour_name

    look = plan["look"]
    ids = qwen_ids(plan, "qwen-drawing") if ids is None else ids
    pieces = [a for a in plan["art"] if a["id"] in ids]
    if not pieces:
        return {}
    pal = draw_palette(look["palette"])
    uses = picture_uses(plan)
    lines = [f"Short: '{look['name']}'. Art style: {look['art_style']}. Palette roles: "
             + ", ".join(f"{r} = {colour_name(c)} ({c})" for r, c in pal.items()) + ".", "", "Pictures:"]  # fmt: skip
    for a in pieces:
        lines.append(f'- id "{a["id"]}" ({a["kind"]}): {a["description"]}')
        lines += [f"    used in {u}" for u in uses.get(a["id"], ["(not used by a scene)"])]
    from pipeline import project as project_mod

    doodle = project_mod.is_lesson(run_dir) and not project_mod.is_news(run_dir)  # a news short is a lesson, but not doodled
    if doodle:  # clean doodles that match Claude's own icons (LESSON_DRAW_STYLE)
        lines += ["", LESSON_BRIEF_RULE]
    text = "\n".join(lines)
    style = _draw_style({**look, "lesson": doodle})
    d = house_dir(run_dir, sid) / "photos"
    d.mkdir(parents=True, exist_ok=True)
    cache = d / f"briefs-{_sha(text, style, (llm.PROMPTS_DIR / PICTURE_PROMPT).read_text(encoding='utf-8'))[:8]}.json"
    if cache.exists():
        log.info("house picture briefs: cached")
        return json.loads(cache.read_text(encoding="utf-8"))
    t0 = time.monotonic()
    rep = llm.complete(PICTURE_PROMPT, text, PictureBriefs, engine=llm.engine_for(cfg, "picture"), config=cfg, variables={"style": style})
    got = {b.id: b.model_dump() for b in rep.pictures}
    for a in pieces:  # a piece Claude skipped still gets drawn, from its plan description
        got.setdefault(a["id"], {"id": a["id"], "view": "", "picture": a["description"], "colors": [{"part": "the subject", "color": "ink"}]})
    got = {a["id"]: got[a["id"]] for a in pieces}
    cache.write_text(json.dumps(got, indent=1, ensure_ascii=False), encoding="utf-8")
    log.info("house picture briefs: %d written by Claude in %.0f s", len(got), time.monotonic() - t0)
    return got


def _draw_style(look: dict) -> str:
    """The Qwen style block: a lesson's doodles are the clean lesson style, everything else the look's art style."""
    return LESSON_DRAW_STYLE if look.get("lesson") and look["art_style"] == "doodle" else DRAW_STYLES[look["art_style"]]


def drawing_prompt(piece: dict, brief: dict, look: dict) -> str:
    """Qwen prompt = fixed style block (the look's art style) + Claude's brief + the exact colours + placement + key."""
    from pipeline.studio_render import colour_name

    pal = draw_palette(look["palette"])
    named = lambda role: f"{colour_name(pal[role])} ({pal[role].upper()})"  # noqa: E731
    style = look["art_style"]
    seen, parts = set(), []
    for c in brief.get("colors") or []:
        if c["color"] == "accent" and "accent" in seen:  # one accent part at most
            continue
        seen.add(c["color"])
        parts.append(f"{c['part']} {named(c['color'])}")
    if style in LINE_STYLES:
        colours = f"Every line is {named('ink')}" + (f", except: {'; '.join(parts)}" if parts else "") + ". These are the only colours."
    else:
        colours = f"Exact flat colours: {'; '.join(parts)}; small dark details {named('ink')}. These are the only colours."
    view = (brief.get("view") or "").strip().rstrip(".")
    picture = " ".join((brief.get("picture") or piece["description"]).split()).rstrip(".")
    back = "white" if draw_backdrop(look) == "#FFFFFF" else "black"
    # the plain backdrop is said first (the model weighs early words most: "poster"-like wording made it paint full scenes)
    lead = f"The subject alone, isolated on a plain pure {back} background."
    prompt = (f"{_draw_style(look)} {lead} {view[:1].upper() + view[1:] + '. ' if view else ''}{picture}. {colours} {DRAW_QUALITY} "
              f"{DRAW_PLACE[piece['kind']]} {DRAW_BACK.format(name=back)}")
    return " ".join(prompt.split())


def _draw_round(cfg, d: Path, look: dict, todo: list[tuple[dict, dict, int]], log) -> dict[str, tuple[Path, Path]]:
    """Draw (Qwen-Image, keyed) and palette-snap the given (piece, brief, seed)s -> {id: (snapped png, preview png)};
    every file is cached by its prompt + seed + size."""
    from pipeline.gpu import require_vram, run_worker

    lines = look["art_style"] in LINE_STYLES
    pal = draw_palette(look["palette"])
    jobs, raw, ground = [], {}, {}
    for a, brief, seed in todo:
        prompt = drawing_prompt(a, brief, look)
        w, h = DRAW_SIZE[a["kind"]]
        ground[a["id"]] = draw_ground(look, a["kind"])
        raw[a["id"]] = d / f"{a['id']}-{_sha(prompt, str(w), str(h), str(cfg.studio.lightning), str(seed))[:8]}.png"
        if not raw[a["id"]].exists():  # drawn on its own ground colour (a plate); snap.py removes that ground
            jobs.append({"id": a["id"], "prompt": prompt, "out": str(raw[a["id"]]), "seed": seed, "plate": True, "width": w, "height": h})
    if jobs:
        gpu = cfg.studio.image_gpu
        require_vram(gpu, cfg.studio.image_min_free_vram_gb, stage="house pictures", log=log)
        job = d / "_job.json"
        job.write_text(json.dumps({"items": jobs, "lightning": cfg.studio.lightning, "low_ram": True, "min_px": 420, "max_alpha": 0.9,
                                   "retries": 2}), encoding="utf-8")  # fmt: skip
        log.info("house drawings: %d drawn by Qwen-Image on GPU %d (%s style)", len(jobs), gpu, look["art_style"])
        run_worker("qwen", "generate.py", [str(job)], gpu=gpu, stage="house pictures", log=log, timeout_s=3600)
        missing = [j["id"] for j in jobs if not Path(j["out"]).exists()]
        if missing:
            raise RuntimeError(f"Qwen-Image did not draw: {', '.join(missing)}")
    specks = 40 if look.get("lesson") else 0  # a lesson doodle loses its loose specks (snap.drop_specks)
    tag = _sha(json.dumps(pal), str(lines), SNAP_VERSION, *(["specks40"] if specks else []))[:6]
    out = {k: (v.with_name(f"{v.stem}-snap{tag}.png"), v.with_name(f"{v.stem}-snap{tag}.preview.png")) for k, v in raw.items()}
    wanted = draw_backdrop(look)
    items = [{"id": k, "src": str(raw[k]), "out": str(s), "palette": list(pal.values()), "mode": 3 if lines else 5, "smooth": 3 if lines else 5,
              "ground": ground[k], "preview": str(p), "card": ground[k], "wanted": wanted, "specks": specks}
             for k, (s, p) in out.items() if not s.exists() or not p.exists() or not s.with_suffix(".check.json").exists()]  # fmt: skip
    if items:
        job = d / "_snap_job.json"
        job.write_text(json.dumps({"items": items}), encoding="utf-8")
        py = ROOT / "workers" / "qwen" / ".venv" / "Scripts" / "python.exe"
        r = subprocess.run([str(py), "-I", str(ROOT / "workers" / "qwen" / "snap.py"), str(job)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")  # fmt: skip
        if r.returncode != 0:
            log.warning("palette snap failed (%s); using the drawings as they are", (r.stderr.strip().splitlines() or ["?"])[-1][:200])
        for line in r.stdout.splitlines():  # keep each picture's backdrop check next to it (the redraw decision)
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("id") in out and "bad" in rec:
                out[rec["id"]][0].with_suffix(".check.json").write_text(json.dumps(rec), encoding="utf-8")
    return {k: ((s, p) if s.exists() else (raw[k], raw[k])) for k, (s, p) in out.items()}


def drawing_check(snapped: Path) -> dict:
    """The backdrop check saved next to a snapped drawing ({} when none)."""
    try:
        return json.loads(snapped.with_suffix(".check.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def review_drawings(cfg, d: Path, look: dict, pieces: list[dict], briefs: dict, files: dict[str, tuple[Path, Path]], log) -> dict[str, dict]:
    """Claude looks at every drawing (on its card colour) against its brief -> {id: {ok, problem, picture}}; cached by
    the drawings' files, so a re-run never re-pays for the same pictures."""
    from pipeline.schemas.house import PictureReview

    lines = ["Pictures, in the order of the images:"]
    for k, a in enumerate(pieces):
        b = briefs[a["id"]]
        lines.append(f'{k + 1}. id "{a["id"]}" ({a["kind"]}), brief: {b.get("view") or ""}. {b.get("picture")}')
    text = "\n".join(lines)
    style = ART_STYLES[look["art_style"]]
    names = [files[a["id"]][0].name for a in pieces]
    cache = d / f"review-{_sha(text, *names, (llm.PROMPTS_DIR / REVIEW_PROMPT).read_text(encoding='utf-8'))[:8]}.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    try:
        rep = llm.complete(REVIEW_PROMPT, text, PictureReview, engine=llm.engine_for(cfg, "photo"), config=cfg, variables={"style": style},
                           images=[files[a["id"]][1] for a in pieces])  # fmt: skip
    except llm.LLMError as e:
        log.warning("house drawing review failed (%s): keeping the drawings", str(e)[:200])
        return {}
    got = {v.id: v.model_dump() for v in rep.verdicts if v.id in briefs}
    cache.write_text(json.dumps(got, indent=1, ensure_ascii=False), encoding="utf-8")
    return got


def pick_drawings(cfg, d: Path, look: dict, pieces: list[dict], briefs: dict, first: dict, second: dict, log) -> dict[str, dict]:
    """Claude compares the first and the second drawing of each redrawn picture -> {id: {better, why}}; cached by files.
    Without an answer the second (redrawn) one is kept."""
    from pipeline.schemas.house import PicturePick

    lines = ["Pictures, each shown as a pair (first, then second):"]
    for k, a in enumerate(pieces):
        lines.append(f'{k + 1}. id "{a["id"]}" ({a["kind"]}), brief: {briefs[a["id"]].get("picture")}')
    text = "\n".join(lines)
    names = [p.name for a in pieces for p in (first[a["id"]][0], second[a["id"]][0])]
    cache = d / f"pick-{_sha(text, *names, (llm.PROMPTS_DIR / PICK_PROMPT).read_text(encoding='utf-8'))[:8]}.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    try:
        rep = llm.complete(PICK_PROMPT, text, PicturePick, engine=llm.engine_for(cfg, "photo"), config=cfg,
                           variables={"style": ART_STYLES[look["art_style"]]},
                           images=[p for a in pieces for p in (first[a["id"]][1], second[a["id"]][1])])  # fmt: skip
    except llm.LLMError as e:
        log.warning("house drawing pick failed (%s): keeping the redrawn ones", str(e)[:200])
        return {}
    got = {c.id: c.model_dump() for c in rep.choices}
    cache.write_text(json.dumps(got, indent=1, ensure_ascii=False), encoding="utf-8")
    return got


def make_drawings(cfg, run_dir: Path, sid: str, plan: dict, log, ids: set[str] | None = None) -> dict[str, Path]:
    """qwen_style 'drawing': Claude's briefs -> Qwen-Image on a key colour -> keyed out, trimmed -> palette snap ->
    Claude reviews every drawing; the ones it rejects are drawn once more from its rewritten brief (new seed).
    {id: transparent png}. One worker run per round on studio.image_gpu (checks free VRAM first)."""
    briefs = picture_briefs(cfg, run_dir, sid, plan, log, ids)
    if not briefs:
        return {}
    from pipeline import project as project_mod

    d = house_dir(run_dir, sid) / "photos"
    look = {**plan["look"], "lesson": project_mod.is_lesson(run_dir) and not project_mod.is_news(run_dir)}  # a lesson draws in LESSON_DRAW_STYLE
    pieces = [a for a in plan["art"] if a["id"] in briefs]
    seed = {a["id"]: int(_sha(a["id"], a["description"])[:7], 16) for a in pieces}
    files = _draw_round(cfg, d, look, [(a, briefs[a["id"]], seed[a["id"]]) for a in pieces], log)
    # a picture painted on the wrong (or a noisy) backdrop leaves a grainy panel behind the subject: draw it once more
    # with another seed and keep whichever came out cleaner (code only, no Claude)
    bad = [a for a in pieces if drawing_check(files[a["id"]][0]).get("bad")]
    if bad:
        log.info("house drawings: %d on a wrong backdrop, drawing again: %s", len(bad), ", ".join(a["id"] for a in bad))
        again = _draw_round(cfg, d, look, [(a, briefs[a["id"]], seed[a["id"]] + 104729) for a in bad], log)
        for a in bad:
            c1, c2 = drawing_check(files[a["id"]][0]), drawing_check(again[a["id"]][0])
            score = lambda c: (bool(c.get("bad")), -c.get("backdrop_plain", 0.0), c.get("backdrop_off", 999))  # noqa: E731
            if c2 and score(c2) < score(c1):
                files[a["id"]] = again[a["id"]]
    report = {"round1": {}, "redrawn": {}}
    if cfg.house.review_drawings:
        verdicts = review_drawings(cfg, d, look, pieces, briefs, files, log)
        report["round1"] = verdicts
        redo = [a for a in pieces if not verdicts.get(a["id"], {}).get("ok", True) and verdicts[a["id"]].get("picture")]
        if redo:
            log.info("house drawings: Claude sent back %d: %s", len(redo),
                     "; ".join(f"{a['id']} ({verdicts[a['id']].get('problem')})" for a in redo))  # fmt: skip
            new = {a["id"]: {**briefs[a["id"]], "picture": verdicts[a["id"]]["picture"]} for a in redo}
            second = _draw_round(cfg, d, look, [(a, new[a["id"]], seed[a["id"]] + 7919) for a in redo], log)
            picks = pick_drawings(cfg, d, look, redo, new, {a["id"]: files[a["id"]] for a in redo}, second, log)
            for a in redo:
                if picks.get(a["id"], {}).get("better", "second") == "second":
                    files[a["id"]] = second[a["id"]]
            report["redrawn"] = {a["id"]: new[a["id"]]["picture"] for a in redo}
            report["kept"] = {k: v for k, v in picks.items()}
            log.info("house drawings: Claude kept the redraw for %d of %d", sum(1 for a in redo if picks.get(a["id"], {}).get("better", "second") == "second"), len(redo))
        else:
            log.info("house drawings: Claude passed all %d", len(pieces))
    (d / "review.json").write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    return {k: s for k, (s, _) in files.items()}


def recolour(designed: dict, plan: dict, photos: dict[str, Path], log) -> dict[str, Path]:
    """Qwen pictures (palette-snapped: every pixel is one of the designed colours) repainted with the edited palette
    and the picture's own colours (overrides from the app) -> {id: png}. Exact colour swaps, no GPU, cached."""
    base, look = designed["look"], plan["look"]
    kinds = {a["id"]: a["kind"] for a in plan["art"]}
    out, todo = dict(photos), []
    for k, src in photos.items():
        if "-snap" not in src.name or k not in kinds:
            continue
        before = {**draw_palette(base["palette"]), "ground": draw_ground(base, kinds[k]), "bg": base["palette"]["bg"]}
        after = {**draw_palette(look["palette"]), **{r: c for r, c in ((look.get("art_colors") or {}).get(k) or {}).items() if r in ART_VARS},
                 "ground": draw_ground(look, kinds[k]), "bg": look["palette"]["bg"]}  # fmt: skip  (bg: s04-style cut-outs)
        swap = {before[r].upper(): after[r].upper() for r in before if before[r].upper() != after[r].upper()}
        if not swap:
            continue
        dst = src.with_name(f"{src.stem}-rc{_sha(json.dumps(swap, sort_keys=True))[:6]}.png")
        out[k] = dst
        if not dst.exists():
            todo.append({"id": k, "src": str(src), "out": str(dst), "swap": swap})
    if todo:
        job = house_dir_of(next(iter(photos.values()))) / "_recolour_job.json"
        job.write_text(json.dumps({"recolour": todo}), encoding="utf-8")
        py = ROOT / "workers" / "qwen" / ".venv" / "Scripts" / "python.exe"
        r = subprocess.run([str(py), "-I", str(ROOT / "workers" / "qwen" / "snap.py"), str(job)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")  # fmt: skip
        if r.returncode != 0:
            log.warning("recolour failed (%s); using the pictures' designed colours", (r.stderr.strip().splitlines() or ["?"])[-1][:200])
        log.info("house pictures: %d recoloured to the edited colours", len(todo))
    return {k: (v if v.exists() else photos[k]) for k, v in out.items()}


def house_dir_of(picture: Path) -> Path:
    return picture.parent


def png_info(path: Path) -> tuple[int, int, bool] | None:
    """(width, height, has alpha) from a PNG header, or None."""
    try:
        head = Path(path).read_bytes()[:26]
    except OSError:
        return None
    if len(head) < 26 or head[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    w, h = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    return w, h, head[25] in (4, 6)


ART_VARS = {"ink": "--ink", "muted": "--muted", "tint": "--tint", "accent": "--accent"}


def art_vars(colors: dict | None) -> str:
    """CSS variables that recolour one drawing (owner's per-picture colours from the app: role -> hex)."""
    return "".join(f";{ART_VARS[r]}:{c}" for r, c in (colors or {}).items() if r in ART_VARS and re.fullmatch(r"#[0-9A-Fa-f]{6}", str(c)))


def inline_art(svg: str, cls: str, width_px: float, stroke_px: float, ident: str = "", colors: dict | None = None) -> str:
    """An art piece inlined at `width_px`, its own colour/stroke attributes removed (the theme classes decide), with the
    stroke converted to the piece's units so every drawing shows the same weight on screen."""
    m = re.search(r'viewBox="\s*[-\d.]+\s+[-\d.]+\s+([\d.]+)\s+([\d.]+)"', svg)
    vbw = float(m.group(1)) if m else 1000.0
    sw = stroke_px * vbw / max(1.0, width_px)
    svg = re.sub(r'\s(?:fill|stroke|stroke-width|stroke-opacity|fill-opacity|opacity|style|id)="[^"]*"', "", svg.strip())
    head, rest = svg.split(">", 1)
    head = re.sub(r'\s(width|height|class)="[^"]*"', "", head)
    idattr = f' id="{ident}"' if ident else ""
    return re.sub(r"^<svg\b", f'<svg class="art {cls}"{idattr} style="--sw:{sw:.3f}{art_vars(colors)}" width="{width_px:.0f}"', head, count=1) + ">" + rest


# --- scene devices: each returns (stage html, js) in the scene's local time -------------------------------------------

JS_HELPERS = r"""
      function q(s) { return Array.prototype.slice.call(document.querySelectorAll(s)); }
      function fitWide(root) {  /* measured after the fonts load: no headline, step or label may be wider than its box */
        q(root + ' .hl, ' + root + ' .stx b, ' + root + ' .fbox b, ' + root + ' .tlbl, ' + root + ' .lbl, ' + root + ' .kicker').forEach(function (el) {
          var box = el.closest('.card') || el.closest('.stage'), cs = getComputedStyle(box);
          var room = box.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
          var fs = parseFloat(getComputedStyle(el).fontSize), n = 0;
          while (el.scrollWidth > room + 1 && fs > 18 && n++ < 40) { fs *= 0.94; el.style.fontSize = fs.toFixed(1) + 'px'; }
        });
        unclash(root);
      }
      function fitTo(s, room, text) {  /* a counted number: sized by its FINAL text, so it never outgrows its ring */
        var el = document.querySelector(s); if (!el) return;
        var was = el.textContent, fs = parseFloat(getComputedStyle(el).fontSize), n = 0;
        el.textContent = text;
        while (el.scrollWidth > room && fs > 18 && n++ < 60) { fs *= 0.95; el.style.fontSize = fs.toFixed(1) + 'px'; }
        el.textContent = was;
      }
      function unclash(root) {  /* callout chips on one picture never sit on top of each other (OWNER 2026-12-23):
                                    a chip that would hit one already placed goes to the OTHER side of its dot first,
                                    and only then further out, with its leader stretched to reach it */
        q(root + ' .abox').forEach(function (box) {
          var chips = Array.prototype.slice.call(box.querySelectorAll('.chip')), placed = [];
          function hits(x0, y, w, h) {
            return placed.some(function (r) { return x0 < r.x + r.w + 10 && x0 + w + 10 > r.x && y < r.y + r.h + 8 && y + h + 8 > r.y; });
          }
          chips.forEach(function (ch) {
            var w = ch.offsetWidth, h = ch.offsetHeight, x0 = ch.offsetLeft - w / 2, y0 = ch.offsetTop;
            var up = ch.getAttribute('data-up') === '1', L = 64, dot = up ? y0 + 118 : y0 - L;  /* dev_annotate's own offsets */
            var cands = [], k;
            for (k = 0; k < 10; k++) {  /* own side, other side, then each a step further out */
              cands.push({up: up, y: up ? dot - 118 - k * (h + 8) : dot + L + k * (h + 8), extra: k * (h + 8)});
              cands.push({up: !up, y: !up ? dot - 118 - k * (h + 8) : dot + L + k * (h + 8), extra: k * (h + 8)});
            }
            var pick = cands[0];
            for (k = 0; k < cands.length; k++) { if (!hits(x0, cands[k].y, w, h)) { pick = cands[k]; break; } }
            if (pick.y !== y0) {
              ch.style.top = pick.y.toFixed(0) + 'px';
              var ld = box.querySelector('#' + ch.getAttribute('data-lead'));
              if (ld) {
                var len = L + pick.extra;
                ld.style.height = len.toFixed(0) + 'px';
                ld.style.top = (pick.up ? dot - len : dot).toFixed(0) + 'px';
              }
            }
            placed.push({x: x0, y: pick.y, w: w, h: h});
          });
        });
      }
      function cls(el) { return ' ' + (el.getAttribute('class') || '') + ' '; }
      function shapes(s) { return q(['path','line','polyline','polygon','circle','ellipse','rect'].map(function (t) { return s + ' ' + t; }).join(',')); }
      function pop(s, t) { tl.fromTo(s, {opacity: 0, scale: 0.82}, {opacity: 1, scale: 1, duration: M.in, ease: M.spring}, t); }
      function rise(s, t) { tl.fromTo(s, {opacity: 0, y: 44}, {opacity: 1, y: 0, duration: M.in, ease: M.ease}, t); }
      function fade(s, t, d) { tl.fromTo(s, {opacity: 0}, {opacity: 1, duration: d || 0.25, ease: 'none'}, t); }
      function dim(s, t, o) { tl.to(s, {opacity: o, duration: 0.3, ease: 'power1.out'}, t); }
      function gone(s, t) { tl.to(s, {opacity: 0, y: -40, duration: 0.2, ease: 'power2.in'}, t); }
      function stroke(el, t, d) {
        var L = Math.max(1, el.getTotalLength ? el.getTotalLength() : 1);
        tl.fromTo(el, {strokeDasharray: L + ' ' + L, strokeDashoffset: L, opacity: 0}, {strokeDashoffset: 0, opacity: 1, duration: d, ease: 'power1.inOut'}, t);
      }
      function reveal(s, t, span, skipPins) {
        q(s).filter(function (el) { return el.tagName === 'IMG'; }).concat(q(s + ' img')).forEach(function (el) {
          if (cls(el).indexOf(' drawn ') >= 0 && M.lesson) {  /* a lesson doodle: a soft marker sweep, never a hard cut edge */
            el.style.webkitMaskImage = el.style.maskImage = 'linear-gradient(120deg, #000 calc(var(--wp) - 35%), transparent var(--wp))';
            tl.fromTo(el, {'--wp': '30%'}, {'--wp': '140%', duration: Math.max(0.6, Math.min(0.9, span || 1)), ease: 'power1.out'}, t);
            return;
          }
          if (cls(el).indexOf(' drawn ') >= 0) {  /* a drawing: laid down left to right, like Claude's strokes */
            tl.fromTo(el, {opacity: 0, clipPath: 'inset(0% 100% 0% 0%)'}, {opacity: 1, clipPath: 'inset(0% 0% 0% 0%)', duration: Math.max(0.6, Math.min(1.4, span || M.draw * 1.6)), ease: 'power1.inOut'}, t);
            return;
          }
          tl.fromTo(el, {opacity: 0, scale: 1.08, filter: 'blur(12px)'}, {opacity: 1, scale: 1, filter: 'blur(0px)', duration: Math.max(0.5, M.draw * 1.3), ease: M.ease}, t);
        });
        var els = shapes(s).filter(function (el) { return !(skipPins && cls(el).indexOf(' af ') >= 0); });
        if (M.lesson) {  /* a lesson: the outlines draw one after another, then the colour fills in softly under them */
          var lines = els.filter(function (el) { var c = cls(el); return (/ (c|g|a) /.test(c) || c.trim() === '') && c.indexOf(' dash ') < 0; });
          var fills = els.filter(function (el) { return lines.indexOf(el) < 0; });
          var d = Math.min(M.draw, 0.45), st = lines.length ? Math.max(0, span - d) / lines.length : 0;
          lines.forEach(function (el, k) { stroke(el, t + k * st, d); });
          if (fills.length) { tl.fromTo(fills, {opacity: 0}, {opacity: 1, duration: 0.4, ease: 'power1.out'}, t + span * 0.35); }
          return;
        }
        var step = els.length ? span / els.length : 0;
        els.forEach(function (el, k) {
          var t0 = t + k * step, c = cls(el);
          var stroked = / (c|g|a) /.test(c) || c.trim() === '';
          if (!stroked || c.indexOf(' dash ') >= 0) {
            tl.fromTo(el, {opacity: 0, scale: 0.7, transformOrigin: '50% 50%'}, {opacity: 1, scale: 1, duration: M.draw * 0.7, ease: M.spring}, t0);
          } else { stroke(el, t0, M.draw); }
        });
      }
      function show(s, t) { tl.fromTo(s, {opacity: 0}, {opacity: 1, duration: 0.25, ease: 'power1.out'}, t); }
      function slot(s, t) { tl.fromTo(s, {opacity: 0, scale: 0.92}, {opacity: 0.4, scale: 1, duration: M.in, ease: M.ease}, t); }
      function lit(s, t) { tl.to(s, {opacity: 1, duration: 0.2, ease: 'none'}, t); tl.to(s, {scale: 1.05, duration: 0.12, yoyo: true, repeat: 1, ease: 'power1.out'}, t); }
      function grow(s, t, d) { tl.fromTo(s, {scaleX: 0, transformOrigin: '0% 50%'}, {scaleX: 1, duration: d, ease: M.ease}, t); }
      function growY(s, t, d) { tl.fromTo(s, {scaleY: 0, transformOrigin: '50% 0%'}, {scaleY: 1, duration: d, ease: 'none'}, t); }
      function fmt(v, dec) { var p = v.toFixed(dec).split('.'); p[0] = p[0].replace(/\B(?=(\d{3})+(?!\d))/g, ','); return p.join('.'); }
      function count(s, to, t, d, dec, pre, suf) {
        var el = document.querySelector(s), o = {v: 0};
        tl.fromTo(o, {v: 0}, {v: to, duration: d, ease: 'power2.out', onUpdate: function () { el.textContent = pre + fmt(o.v, dec) + suf; }}, t);
      }
"""


class Ctx:
    """What a device needs: ids, the look, the art and the scene's local clock."""

    def __init__(self, sc: dict, x: str, look: dict, art: dict, kinds: dict, words: list[dict], photos: dict | None = None,
                 dims: dict | None = None, seen: set | None = None):
        self.sc, self.x, self.look, self.art, self.kinds, self.words = sc, x, look, art, kinds, words
        self.seen = seen or set()  # pictures an earlier scene already drew (a lesson shows them again, never redraws them)
        self.lesson = bool(look.get("lesson"))
        self.photos = photos or {}
        self.dims = dims or {}  # {ref: (w, h, transparent)} of the real picture files
        self.s0 = sc["start"]
        self.dur = sc["end"] - sc["start"]
        self.fh, self.fb, self.fq = look["headline_font"], look["body_font"], look["quote_font"]
        self.stroke = STROKE[look["art_style"]]
        v = sc.get("variant")
        self.variant = v if v in VARIANTS.get(sc["device"], ()) else (VARIANTS.get(sc["device"]) or (None,))[0]

    def t(self, abs_t: float | None, default: float) -> float:
        return round(max(0.05, (abs_t - self.s0) if abs_t is not None else default), 3)

    def draw(self, ref: str, cls: str, width: float, ident: str = "") -> str:
        if ref in self.photos:  # a rendered picture: its own shape (a keyed drawing is transparent, like an SVG)
            w, h, clear = self.dims.get(ref) or (*(PHOTO_SIZE.get(self.kinds[ref]) or DRAW_SIZE.get(self.kinds[ref], (1000, 1000))), False)
            idattr = f' id="{ident}"' if ident else ""
            drawn = " drawn" if clear else ""
            return f'<img class="art photo{drawn} {cls}"{idattr} src="{self.photos[ref]}" width="{width:.0f}" height="{width * h / w:.0f}" alt="">'
        return inline_art(self.art[ref], cls, width, self.stroke, ident, (self.look.get("art_colors") or {}).get(ref))

    def slot(self, sel: str, k: int, t: float) -> str:
        """An item's empty place shows from the start and lights up on its word; an item due before its place could
        settle simply pops in on its word. A LinkedIn walkthrough (look.walkthrough) never shows empty places: they
        read as broken cards on a feed, so every item simply pops in on its word."""
        if self.look.get("walkthrough") or self.lesson:  # a lesson: no empty boxes waiting for their drawing either
            return f"pop('{sel}',{max(0.05, t - 0.05):.3f});"
        s0 = 0.1 + k * 0.1
        if t <= s0 + MOTION[self.look["motion"]]["in"] + 0.1:
            return f"pop('{sel}',{max(0.05, t - 0.05):.3f});"
        return f"slot('{sel}',{s0:.2f});lit('{sel}',{t:.3f});"

    def span(self, frac: float = 0.45, cap: float = 2.2) -> float:
        if self.lesson:  # a lesson's picture is finished early: a half-drawn picture held for seconds reads as broken
            cap = min(cap, 1.3)
        return round(min(cap, max(0.6, self.dur * frac)), 2)

    def art_in(self, sel: str, t: float, span: float) -> str:
        """The scene's main picture appears: drawn stroke by stroke, or (a lesson showing the same picture as an
        earlier scene) simply there again, so only the new marks on it move."""
        if self.lesson and self.sc.get("art") in self.seen:
            return f"show('{sel}',{t:.3f});"
        return f"reveal('{sel}',{t:.3f},{span});"


def _kicker(c: Ctx, text: str | None, ident: str) -> str:
    return f'<div class="kicker" id="{ident}">{H.escape(text)}</div>' if text else ""


def dev_headline(c: Ctx) -> tuple[str, str]:
    sc, x = c.sc, c.x
    words = sc["text"].split()
    if c.variant == "huge" and len(words) <= 5:  # one giant word per line ("4 a month" -> "4 a" no: numbers and short words join the next)
        words = _units(words)
        size = min(fit(w, c.fh, 940, 330, 110, 1)[0] for w in words)
        size, lines = min(size, int(1000 / (len(words) * 1.0))), words
    else:
        size, lines = fit(sc["text"], c.fh, 940, 230, 84, 3)
    hb = ""
    if sc.get("swap_text"):
        s2, l2 = fit(sc["swap_text"], c.fh, 940, 230, 84, 3)
        hb = f'<div class="hl" id="{x}-hb" style="font-size:{s2}px;opacity:0">{lines_html(l2, sc.get("accent"))}</div>'
    html = _kicker(c, sc.get("label"), f"{x}-k") + f'<div class="swap"><div class="hl" id="{x}-ha" style="font-size:{size}px">{lines_html(lines, sc.get("accent"))}</div>{hb}</div>'
    js = f"rise('#{x}-k',0.1);" if sc.get("label") else ""
    js += f"tl.fromTo('#{x}-ha .ln',{{opacity:0,y:{size * 0.4:.0f}}},{{opacity:1,y:0,duration:M.in,ease:M.ease,stagger:M.stag*2}},0.12);"
    if hb:
        t = c.t(sc.get("swap_at"), c.dur / 2)
        js += f"gone('#{x}-ha',{t - 0.05:.3f});tl.fromTo('#{x}-hb',{{opacity:0,y:70}},{{opacity:1,y:0,duration:M.in,ease:M.spring}},{t + 0.1:.3f});"
    return html, js


def dev_big_number(c: Ctx) -> tuple[str, str]:
    sc, x = c.sc, c.x
    dec, pre, suf = int(sc.get("decimals") or 0), sc.get("prefix") or "", sc.get("suffix") or ""
    final = pre + fmt_num(sc["value"], dec) + suf
    ring = c.variant == "ring"
    size, _ = fit(final, c.fh, 500 if ring else 960, 260 if ring else 330, 40 if ring else 90, 1)
    num = f'<div class="num" id="{x}-n" style="font-size:{size}px">{H.escape(pre + fmt_num(0, dec) + suf)}</div>'
    if ring:
        num = (f'<div class="ring"><svg class="art" id="{x}-rg" style="--sw:14" width="660" height="660" viewBox="0 0 660 660">'
               f'<circle class="g" cx="330" cy="330" r="310" style="opacity:.35"/><circle class="a" cx="330" cy="330" r="310"/></svg>{num}</div>')  # fmt: skip
    html = num + (f'<div class="lbl" id="{x}-l">{H.escape(sc["label"])}</div>' if sc.get("label") else "")
    t = c.t(sc.get("at"), 0.3)
    d = round(max(0.4, min(1.1, c.dur - t - 0.7)), 2)  # the number lands with time to read it before the cut
    js = f"fitTo('#{x}-n',{520 if ring else 960},{json.dumps(final)});" if ring else ""  # OWNER 2026-12-23: never wider than its ring
    js += f"pop('#{x}-n',0.08);count('#{x}-n',{sc['value']},{t},{d},{dec},{json.dumps(pre)},{json.dumps(suf)});"
    js += f"tl.fromTo('#{x}-n',{{scale:1.12}},{{scale:1,duration:0.4,ease:M.spring}},{t + d:.3f});"
    js += f"rise('#{x}-l',0.35);" if sc.get("label") else ""
    if ring:
        js += f"stroke(q('#{x}-rg circle')[1],{t:.3f},{max(0.4, d):.2f});"
    return html, js


def _blocks_svg(ident: str, solid: int, dashed: int, size: int, gap: int, sw: float) -> str:
    n = solid + dashed + (1 if dashed else 0)
    w = n * size + (n - 1) * gap
    parts, xx = [], 0
    for k in range(solid):
        parts.append(f'<rect class="a ol" x="{xx + 4}" y="4" width="{size - 8}" height="{size - 8}" rx="{size * 0.1:.0f}"/>'
                     f'<rect class="af blk" id="{ident}-f{k}" style="opacity:0" x="{xx + 4}" y="4" width="{size - 8}" height="{size - 8}" rx="{size * 0.1:.0f}"/>')  # fmt: skip
        xx += size + gap
    if dashed:
        cx, h = xx + size / 2, size / 2
        parts.append(f'<line class="a plus" x1="{cx - size * 0.28:.0f}" y1="{h}" x2="{cx + size * 0.28:.0f}" y2="{h}"/>'
                     f'<line class="a plus" x1="{cx}" y1="{h - size * 0.28:.0f}" x2="{cx}" y2="{h + size * 0.28:.0f}"/>')  # fmt: skip
        xx += size + gap
        for _ in range(dashed):
            parts.append(f'<rect class="g dash" style="opacity:0" x="{xx + 4}" y="4" width="{size - 8}" height="{size - 8}" rx="{size * 0.1:.0f}"/>')
            xx += size + gap
    return f'<svg class="art blocks" id="{ident}" style="--sw:{sw}" width="{w}" height="{size}" viewBox="0 0 {w} {size}">' + "".join(parts) + "</svg>"


def dev_blocks(c: Ctx) -> tuple[str, str]:
    sc, x = c.sc, c.x
    solid, dashed = int(sc["solid"]), int(sc.get("dashed") or 0)
    n = solid + dashed + (1 if dashed else 0)
    gap = 22 if n <= 6 else 14
    size = int(min(124, (900 - (n - 1) * gap) / n))
    head = ""
    if sc.get("text"):
        s1, l1 = fit(sc["text"], c.fh, 940, 190, 80, 2)
        head = f'<div class="hl" id="{x}-ha" style="font-size:{s1}px">{lines_html(l1, sc.get("accent"))}</div>'
        if sc.get("swap_text"):
            s2, l2 = fit(sc["swap_text"], c.fh, 940, 190, 80, 2)
            head += f'<div class="hl" id="{x}-hb" style="font-size:{s2}px;opacity:0">{lines_html(l2, sc.get("accent"))}</div>'
        head = f'<div class="swap">{head}</div>'
    row = f'<div id="{x}-row">{_blocks_svg(f"{x}-b", solid, dashed, size, gap, 5)}</div>'
    grid = ""
    total = int(sc.get("total") or 0)
    if total:
        cols = min(12, max(4, math.ceil(math.sqrt(total * 1.8))))
        cell = int(min(70, (900 - (cols - 1) * 10) / cols))
        cells = "".join(f'<i class="{"p" if k < solid else ""}" style="width:{cell}px;height:{cell}px"></i>' for k in range(total))
        grid = f'<div class="cells" id="{x}-grid" style="grid-template-columns:repeat({cols},{cell}px)">{cells}</div>'
    html = head + f'<div class="swap">{row}{grid}</div>' + (f'<div class="lbl" id="{x}-l">{H.escape(sc["label"])}</div>' if sc.get("label") else "")
    js = f"tl.fromTo('#{x}-ha .ln',{{opacity:0,y:50}},{{opacity:1,y:0,duration:M.in,ease:M.ease,stagger:M.stag*2}},0.1);" if head else ""
    times = sc.get("block_times") or [sc["start"] + 0.3 + 0.18 * k for k in range(solid)]
    for k, ta in enumerate(times):
        t = c.t(ta, 0.3)
        js += f"stroke(q('#{x}-b rect.ol')[{k}],{t:.3f},M.draw);tl.fromTo('#{x}-b-f{k}',{{opacity:0}},{{opacity:1,duration:0.2}},{t + M_FILL:.3f});"
    if dashed:
        t = c.t(sc.get("at"), c.dur / 2)
        js += f"q('#{x}-b .plus').forEach(function(el,k){{stroke(el,{t:.3f}+k*0.08,0.3);}});"
        js += f"tl.fromTo('#{x}-b .dash',{{opacity:0,scale:0.6,transformOrigin:'50% 50%'}},{{opacity:1,scale:1,duration:M.in,ease:M.spring,stagger:M.stag*2}},{t + 0.2:.3f});"
    if total:
        t = c.t(sc.get("swap_at"), c.dur / 2)
        js += f"gone('#{x}-row',{t - 0.05:.3f});tl.fromTo('#{x}-grid i',{{opacity:0,scale:0.3}},{{opacity:1,scale:1,duration:0.25,ease:M.spring,stagger:0.012}},{t + 0.05:.3f});"
        if sc.get("swap_text"):
            js += f"gone('#{x}-ha',{t - 0.05:.3f});tl.fromTo('#{x}-hb',{{opacity:0,y:70}},{{opacity:1,y:0,duration:M.in,ease:M.spring}},{t + 0.1:.3f});"
    js += f"rise('#{x}-l',0.4);" if sc.get("label") else ""
    return html, js


M_FILL = 0.35  # a block fills this long after its outline starts drawing


def dev_hero(c: Ctx) -> tuple[str, str]:
    sc, x = c.sc, c.x
    wide = c.kinds[sc["art"]] == "wide"
    stamp = (f'<div class="stampw"><div class="stamp" id="{x}-sp" style="opacity:0">{H.escape(sc["text"])}</div></div>'
             if sc.get("text") else "")  # fmt: skip
    if c.variant == "bleed":  # full width, no card
        html = f'<div class="hero bleed" id="{x}-c">{c.draw(sc["art"], "piece", 960 if wide else 820)}{stamp}</div>'
    elif c.variant == "circle":  # a round crop
        html = f'<div class="hero circwrap" id="{x}-c"><div class="card circ">{c.draw(sc["art"], "piece", 600)}</div>{stamp}</div>'
    else:
        html = f'<div class="card hero" id="{x}-c">{c.draw(sc["art"], "piece", 860 if wide else 620)}{stamp}</div>'
    html += f'<div class="lbl" id="{x}-l">{H.escape(sc["label"])}</div>' if sc.get("label") else ""
    js = f"pop('#{x}-c',0.05);" + c.art_in(f"#{x}-c .art", 0.05 if c.lesson else 0.25, c.span())
    if stamp:
        js += f"tl.fromTo('#{x}-sp',{{opacity:0,scale:2}},{{opacity:1,scale:1,duration:M.in,ease:M.spring}},{c.t(sc.get('at'), c.dur * 0.6):.3f});"
    js += f"rise('#{x}-l',0.5);" if sc.get("label") else ""
    return html, js


def dev_photo(c: Ctx) -> tuple[str, str]:
    """Full-screen pictures format: the painting fills the frame (Ken Burns move), a shade keeps words readable."""
    sc, x = c.sc, c.x
    ref = sc["art"]
    if ref in c.photos:
        pic = f'<img class="fsimg" id="{x}-im" src="{c.photos[ref]}" alt="">'
    else:  # no painting (Qwen could not run): the drawing, large, on the ground
        pic = f'<div class="fsimg fsdraw" id="{x}-im">{c.draw(ref, "piece", 1000)}</div>'
    dx, dy, s = FS_PANS[int(_sha(x)[:4], 16) % len(FS_PANS)]
    if sc.get("focus") in FS_FOCUS:
        dx, dy = FS_FOCUS[sc["focus"]]
    head = H.escape(sc.get("text") or "")
    if head and sc.get("accent") and sc["accent"] in (sc.get("text") or ""):
        head = head.replace(H.escape(sc["accent"]), f'<span class="fsk">{H.escape(sc["accent"])}</span>', 1)
    kick = f'<div class="fskick" id="{x}-kk">{H.escape(sc["label"])}</div>' if sc.get("label") else ""
    html = (f'<div class="fsbox" id="{x}-fb">{pic}<div class="fsshade"></div></div>'
            f'<div class="fstext" id="{x}-tx">{kick}<div class="fshead">{head}</div></div>')  # fmt: skip
    js = f"tl.fromTo('#{x}-im',{{scale:1.03,x:0,y:0}},{{scale:{s},x:{dx},y:{dy},duration:{c.dur:.3f},ease:'none'}},0);"
    js += f"rise('#{x}-tx',{c.t(sc.get('at'), 0.25):.3f});" if head or kick else ""
    return html, js


def dev_gauge(c: Ctx) -> tuple[str, str]:
    sc, x = c.sc, c.x
    arc = "M60 300 A240 240 0 0 1 540 300"
    g = (f'<svg width="600" height="330" viewBox="0 0 600 330"><path class="gtrack" d="{arc}"/>'
         f'<path class="garc" id="{x}-arc" d="{arc}" pathLength="1" stroke-dasharray="1" stroke-dashoffset="{1 - sc["gauge_from"]:.3f}"/></svg>'
         f'<div class="needle" id="{x}-nd"></div><div class="hub"></div>')  # fmt: skip
    html = _kicker(c, sc.get("label"), f"{x}-k") + (f'<div class="card gcard" id="{x}-c"><div class="gauge">{g}</div>'
            f'<div class="glabels"><span>{H.escape(sc["lo"])}</span><span class="acc">{H.escape(sc["hi"])}</span></div></div>')  # fmt: skip
    ang = lambda v: -90 + 180 * v  # noqa: E731
    t = c.t(sc.get("at"), 0.8)
    js = (f"rise('#{x}-k',0.1);" if sc.get("label") else "") + f"pop('#{x}-c',0.08);tl.set('#{x}-nd',{{rotation:{ang(sc['gauge_from']):.1f}}},0);"
    js += f"tl.to('#{x}-nd',{{rotation:{ang(sc['gauge_to']):.1f},duration:1.3,ease:'elastic.out(1,0.8)'}},{t:.3f});"
    js += f"tl.to('#{x}-arc',{{attr:{{'stroke-dashoffset':{1 - sc['gauge_to']:.3f}}},duration:0.9,ease:'power2.out'}},{t:.3f});"
    return html, js


def dev_list(c: Ctx) -> tuple[str, str]:
    sc, x = c.sc, c.x
    items = sc["items"]
    rows = c.variant == "rows"
    cols = 1 if rows else 3 if len(items) == 3 else 2
    tw = 860 if rows else 290 if cols == 3 else 410
    tiles = ""
    for k, it in enumerate(items):
        pic = c.draw(it["art"], "icon", 170 if rows else tw * 0.62 if cols == 2 else tw * 0.7) if it.get("art") else ""
        lab = f'<div class="tlbl" id="{x}-l{k}" style="opacity:0">{H.escape(it["label"])}</div>' if it.get("label") else ""
        tiles += f'<div class="card tile{" row" if rows else ""}" id="{x}-t{k}" style="width:{tw}px;opacity:0">{pic}{lab}</div>'
    html = f'<div class="tiles" style="grid-template-columns:repeat({cols},{tw}px)">{tiles}</div>'
    js = ""
    for k, it in enumerate(items):
        t = c.t(it["at"], 0.3 + k * 0.5)
        js += c.slot(f'#{x}-t{k}', k, t) + f"reveal('#{x}-t{k} .art',{t:.3f},0.6);"
        js += f"rise('#{x}-l{k}',{t + 0.1:.3f});" if it.get("label") else ""
    return html, js


def _side(c: Ctx, side: dict, ident: str, hidden: bool) -> str:
    if side.get("art"):
        body = c.draw(side["art"], "piece", 250 if c.variant == "stacked" else 300)
    elif c.variant == "stacked":  # OWNER 2026-12-23: the side is a wide row (value beside its label): one line, never broken
        size, lines = fit(side["value"], c.fh, 430, 130, 40, 1)
        body = f'<div class="sval" style="font-size:{size}px;white-space:nowrap">{H.escape(side["value"])}</div>'
    else:
        size, lines = fit(side["value"], c.fh, 330, 150, 56, 2)
        body = f'<div class="sval" style="font-size:{size}px">{lines_html(lines, None)}</div>'
    style = ' style="opacity:0"' if hidden else ""
    return f'<div class="card side" id="{ident}"{style}><div class="sbody">{body}</div><div class="slbl">{H.escape(side["label"])}</div></div>'


def dev_compare(c: Ctx) -> tuple[str, str]:
    sc, x = c.sc, c.x
    if c.variant == "wipe" and sc["left"].get("art") and sc["right"].get("art"):
        w, h = _pic_box(c, sc["left"]["art"], 860 if c.kinds[sc["left"]["art"]] == "wide" else 720)
        html = (f'<div class="card wipe"><div class="wbox" style="width:{w}px;height:{h}px">'
                f'<div class="wl">{c.draw(sc["left"]["art"], "piece", w)}</div>'
                f'<div class="wr" id="{x}-wr">{c.draw(sc["right"]["art"], "piece", w)}</div>'
                f'<i class="wbar" id="{x}-wb" style="opacity:0"></i>'
                f'<span class="chip wtag l"><b>{H.escape(sc["left"]["label"])}</b></span>'
                f'<span class="chip wtag r"><b id="{x}-rt" style="opacity:0">{H.escape(sc["right"]["label"])}</b></span></div></div>')  # fmt: skip
        tr = c.t(sc.get("right_at"), c.dur * 0.5)
        js = f"pop('#{x}-st .wipe',0.05);reveal('#{x}-st .wl .art',0.2,{min(c.span(0.35, 1.4), max(0.5, tr - 0.4)):.2f});"
        js += (f"tl.fromTo('#{x}-wr',{{clipPath:'inset(0% 100% 0% 0%)'}},{{clipPath:'inset(0% 0% 0% 0%)',duration:0.9,ease:'power2.inOut'}},{tr:.3f});"
               f"tl.fromTo('#{x}-wb',{{opacity:1,x:0}},{{opacity:1,x:{w},duration:0.9,ease:'power2.inOut'}},{tr:.3f});tl.to('#{x}-wb',{{opacity:0,duration:0.15}},{tr + 0.9:.3f});"
               f"pop('#{x}-rt',{tr + 0.7:.3f});")  # fmt: skip
        return html, js
    sym = sc.get("symbol") or "vs"
    html = (f'<div class="pair{" stacked" if c.variant == "stacked" else ""}">{_side(c, sc["left"], f"{x}-L", False)}<div class="sym" id="{x}-sy" style="opacity:0">{H.escape(sym)}</div>'
            f'{_side(c, sc["right"], f"{x}-R", True)}</div>')  # fmt: skip
    ts = c.t(sc.get("at"), c.dur * 0.35)
    tr = c.t(sc.get("right_at"), ts + 0.4)
    js = f"pop('#{x}-L',0.08);reveal('#{x}-L .art',0.3,1.0);pop('#{x}-sy',{ts:.3f});pop('#{x}-R',{tr:.3f});reveal('#{x}-R .art',{tr + 0.15:.3f},1.0);"
    return html, js


def dev_bars(c: Ctx) -> tuple[str, str]:
    sc, x = c.sc, c.x
    items = sc["items"]
    top = max(abs(float(it["value"])) for it in items) or 1.0
    dec = 0 if all(float(it["value"]).is_integer() for it in items) else 1
    suf = sc.get("suffix") or ""
    rows = "".join(f'<div class="bar"><div class="blbl">{H.escape(it["label"])}</div><div class="btrack"><div class="bfill" id="{x}-b{k}" '
                   f'style="width:{max(3, 100 * abs(float(it["value"])) / top):.1f}%"></div></div><div class="bval" id="{x}-v{k}">{H.escape(fmt_num(0, dec) + suf)}</div></div>'
                   for k, it in enumerate(items))  # fmt: skip
    html = _kicker(c, sc.get("label"), f"{x}-k") + f'<div class="card bars" id="{x}-c">{rows}</div>'
    js = (f"rise('#{x}-k',0.1);" if sc.get("label") else "") + f"pop('#{x}-c',0.08);"
    for k, it in enumerate(items):
        t = c.t(it["at"], 0.4 + k * 0.5)
        js += f"grow('#{x}-b{k}',{t:.3f},M.in*2);count('#{x}-v{k}',{float(it['value'])},{t:.3f},M.in*2,{dec},'',{json.dumps(suf)});"
    return html, js


def dev_timeline(c: Ctx) -> tuple[str, str]:
    sc, x = c.sc, c.x
    items = sc["items"]
    if c.variant == "horizontal":
        w = int(940 / len(items))
        cells = "".join(f'<div class="hit" id="{x}-r{k}" style="width:{w}px;opacity:0"><i class="tdot"></i><span id="{x}-l{k}" style="opacity:0">'
                        f'{H.escape(it["label"])}</span></div>' for k, it in enumerate(items))  # fmt: skip
        html = f'<div class="hline"><div class="hbar" id="{x}-bar" style="left:{w / 2:.0f}px;right:{w / 2:.0f}px"></div><div class="hrow">{cells}</div></div>'
        times = [c.t(it["at"], 0.3 + k * 0.6) for k, it in enumerate(items)]
        js = f"grow('#{x}-bar',0.15,{max(0.6, times[-1] - 0.05):.3f});"
        js += "".join(c.slot(f'#{x}-r{k}', k, t) + f"rise('#{x}-l{k}',{t:.3f});" for k, t in enumerate(times))
        return html, js
    rows = "".join(f'<div class="trow" id="{x}-r{k}" style="opacity:0"><i class="tdot"></i><span id="{x}-l{k}" style="opacity:0">{H.escape(it["label"])}</span></div>'
                   for k, it in enumerate(items))  # fmt: skip
    html = f'<div class="tline"><div class="tbar" id="{x}-bar"></div>{rows}</div>'
    times = [c.t(it["at"], 0.3 + k * 0.6) for k, it in enumerate(items)]
    js = f"growY('#{x}-bar',0.15,{max(0.6, times[-1] - 0.05):.3f});"
    js += "".join(c.slot(f'#{x}-r{k}', k, t) + f"rise('#{x}-l{k}',{t:.3f});" for k, t in enumerate(times))
    return html, js


def dev_steps(c: Ctx) -> tuple[str, str]:
    sc, x = c.sc, c.x
    if c.variant == "chain" and all(it.get("art") for it in sc["items"]):
        n = len(sc["items"])
        pw = int(min(300, (940 - (n - 1) * 70) / n))
        parts = []
        for k, it in enumerate(sc["items"]):
            if k:
                parts.append(f'<svg class="art arrow" id="{x}-a{k}" style="--sw:6" width="60" height="50" viewBox="0 0 60 50">'
                             '<line class="a" x1="4" y1="25" x2="52" y2="25"/><polyline class="a" points="36,10 54,25 36,40"/></svg>')  # fmt: skip
            parts.append(f'<div class="link" id="{x}-s{k}" style="opacity:0"><div class="card lpic">{c.draw(it["art"], "icon", pw - 30)}</div>'
                         f'<span id="{x}-l{k}" style="opacity:0">{H.escape(it["label"])}</span></div>')  # fmt: skip
        js = ""
        for k, it in enumerate(sc["items"]):
            t = c.t(it["at"], 0.3 + k * 0.7)
            if k:
                js += f"reveal('#{x}-a{k}',{max(0.05, t - 0.3):.3f},0.25);"
            js += c.slot(f'#{x}-s{k}', k, t) + f"rise('#{x}-l{k}',{t:.3f});reveal('#{x}-s{k} .art',{t + 0.1:.3f},0.5);"
        return f'<div class="chain">{"".join(parts)}</div>', js
    parts = []
    for k, it in enumerate(sc["items"]):
        if k:
            parts.append(f'<svg class="art arrow" id="{x}-a{k}" style="--sw:5" width="60" height="64" viewBox="0 0 60 64">'
                         '<line class="a" x1="30" y1="4" x2="30" y2="56"/><polyline class="a" points="14,40 30,58 46,40"/></svg>')  # fmt: skip
        pic = c.draw(it["art"], "icon", 150) if it.get("art") else ""
        parts.append(f'<div class="card step" id="{x}-s{k}" style="opacity:0">{pic}<span id="{x}-l{k}" style="opacity:0">{H.escape(it["label"])}</span></div>')
    html = f'<div class="steps">{"".join(parts)}</div>'
    js = ""
    for k, it in enumerate(sc["items"]):
        t = c.t(it["at"], 0.3 + k * 0.7)
        if k:
            js += f"reveal('#{x}-a{k}',{max(0.05, t - 0.3):.3f},0.25);"
        js += c.slot(f'#{x}-s{k}', k, t) + f"rise('#{x}-l{k}',{t:.3f});reveal('#{x}-s{k} .art',{t + 0.1:.3f},0.5);"
    return html, js


# --- LinkedIn project shorts: the build, not the talk (OWNER 2026-11-30: "show how we actually made it, the tools, what to do")


def dev_stack(c: Ctx) -> tuple[str, str]:
    """The tools of the build: one card per tool (name + its job), stacked like layers (rows) or in a grid."""
    sc, x = c.sc, c.x
    items = sc["items"]
    grid = c.variant == "grid"
    cards = ""
    for k, it in enumerate(items):
        ic = f'<div class="sic">{c.draw(it["art"], "icon", 96)}</div>' if it.get("art") else f'<div class="sic sno">{k + 1:02d}</div>'
        note = f'<span>{H.escape(it.get("note") or "")}</span>' if it.get("note") else ""
        cards += f'<div class="card lay{" g" if grid else ""}" id="{x}-t{k}" style="opacity:0">{ic}<div class="stx"><b>{H.escape(it["label"])}</b>{note}</div></div>'
    html = _kicker(c, sc.get("label") or "Built with", f"{x}-k") + f'<div class="stk{" grid" if grid else ""}">{cards}</div>'
    js = f"rise('#{x}-k',0.1);"
    for k, it in enumerate(items):
        t = c.t(it["at"], 0.35 + k * 0.5)
        js += c.slot(f"#{x}-t{k}", k, t) + f"reveal('#{x}-t{k} .art',{t + 0.05:.3f},0.5);"
    return html, js


def dev_build(c: Ctx) -> tuple[str, str]:
    """One build step: "STEP 2", the action in big type, the tool as a chip, and an optional picture (an icon, a drawing
    or one of the owner's screenshots). OWNER 2026-12-07 (LinkedIn shorts, "the pagination is still shown"): no "/ 5"
    and no progress bars; `total` stays in the plan but is never drawn."""
    sc, x = c.sc, c.x
    n = int(sc.get("value") or 1)
    size, lines = fit(sc["text"], c.fh, 920, 96, 54, 3)
    pic = ""
    if sc.get("art"):
        if c.kinds.get(sc["art"]) == "photo":
            w, _ = _pic_box(c, sc["art"], 820)
            pic = f'<div class="card bpic" id="{x}-p" style="opacity:0">{c.draw(sc["art"], "piece", w)}</div>'
        else:
            pic = f'<div class="bpic plain" id="{x}-p" style="opacity:0">{c.draw(sc["art"], "icon", 380)}</div>'  # big enough to read on a phone
    tool = f'<div class="btool" id="{x}-tool" style="opacity:0">with <b>{H.escape(sc["label"])}</b></div>' if sc.get("label") else ""
    html = (f'<div class="bld"><div class="bhead" id="{x}-h"><span class="bstep">Step {n}</span></div>'
            f'<div class="hl btxt" id="{x}-tx" style="font-size:{size}px">{lines_html(lines, sc.get("accent"))}</div>{tool}{pic}</div>')  # fmt: skip
    tt = c.t(sc.get("at"), min(0.9, c.dur * 0.3))
    js = f"rise('#{x}-h',0.05);rise('#{x}-tx',0.25);"
    js += (f"pop('#{x}-tool',{tt:.3f});" if tool else "") + (f"pop('#{x}-p',{tt + 0.25:.3f});reveal('#{x}-p .art',{tt + 0.3:.3f},0.7);" if pic else "")
    return html, js


def dev_flow(c: Ctx) -> tuple[str, str]:
    """What happens when it runs: the tools as boxes in order, and the thing being processed (`label`, e.g. "invoice")
    travels from box to box on each item's word."""
    sc, x = c.sc, c.x
    items = sc["items"]
    # side by side only for <= 3 boxes, and never in a LinkedIn walkthrough: a phone feed reads a stacked flow far better
    across = c.variant == "horizontal" and len(items) <= 3 and not c.look.get("walkthrough")
    bw, bh, gap = (int((900 - (len(items) - 1) * 62) / len(items)), 170, 40) if across else (520, 118, 46)
    boxes = ""
    for k, it in enumerate(items):
        ic = c.draw(it["art"], "icon", 70) if it.get("art") else ""
        note = f'<span>{H.escape(it["note"])}</span>' if it.get("note") else ""
        boxes += (f'<div class="card fbox" id="{x}-b{k}" style="width:{bw}px;height:{bh}px;opacity:0">{ic}<div><b>{H.escape(it["label"])}</b>{note}</div></div>')
        if k < len(items) - 1:
            boxes += f'<i class="farr{" h" if across else ""}" id="{x}-a{k}" style="opacity:0"></i>'
    pkt = f'<div class="pkt" id="{x}-pk" style="opacity:0">{H.escape(sc.get("label") or "data")}</div>'
    html = f'<div class="flw{" h" if across else ""}" id="{x}-fl">{boxes}{pkt}</div>'
    js = ""
    step = (bw + 62) if across else (bh + gap + 22)  # one box + one arrow
    for k, it in enumerate(items):
        t = c.t(it["at"], 0.35 + k * 0.6)
        js += c.slot(f"#{x}-b{k}", k, t) + f"reveal('#{x}-b{k} .art',{t:.3f},0.4);"
        if k:
            js += f"pop('#{x}-a{k - 1}',{max(0.05, t - 0.35):.3f});"
        move = f"x:{k * step}" if across else f"y:{k * step}"
        js += (f"pop('#{x}-pk',{t:.3f});" if k == 0 else f"tl.to('#{x}-pk',{{{move},duration:0.45,ease:M.ease}},{max(0.05, t - 0.15):.3f});")
    return html, js


PROJECT_DEVICES = {"stack", "build", "flow"}  # only in LinkedIn project shorts
PODCAST_DEVICES = {"gauge", "big-number", "bars", "blocks", "units", "scale", "compare", "map", "quote", "question", "photo", "timeline"}  # never in them


def dev_map(c: Ctx) -> tuple[str, str]:
    sc, x = c.sc, c.x
    html = f'<div class="card mapc" id="{x}-c">{c.draw(sc["art"], "map", 640)}</div>'
    html += f'<div class="lbl" id="{x}-l">{H.escape(sc["label"])}</div>' if sc.get("label") else ""
    t = c.t(sc.get("at"), c.dur * 0.55)
    js = f"pop('#{x}-c',0.05);reveal('#{x}-c .art',0.25,{min(c.span(), max(0.6, t - 0.4)):.2f},true);"
    if c.variant == "route":  # the pins appear one by one and a dashed path draws from each to the next
        js += (f"(function(){{var svg=document.querySelector('#{x}-c svg.art');var pins=q('#{x}-c .af');if(pins.length<2)return;"
               "var pts=pins.map(function(p){var b=p.getBBox();return [b.x+b.width/2,b.y+b.height/2];});"
               "var d='M'+pts.map(function(p){return p[0].toFixed(1)+' '+p[1].toFixed(1);}).join(' L');"
               "var path=document.createElementNS('http://www.w3.org/2000/svg','path');path.setAttribute('d',d);path.setAttribute('class','a route');"
               "svg.insertBefore(path,pins[0]);"
               f"tl.fromTo(pins,{{opacity:0,scale:0,transformOrigin:'50% 50%'}},{{opacity:1,scale:1,duration:0.3,ease:M.spring,stagger:0.35}},{t:.3f});"
               f"stroke(path,{t + 0.15:.3f},Math.max(0.6,0.35*pins.length));}})();")  # fmt: skip
    else:
        js += f"tl.fromTo('#{x}-c .af',{{opacity:0,scale:0,transformOrigin:'50% 50%'}},{{opacity:1,scale:1,duration:0.35,ease:M.spring,stagger:0.15}},{t:.3f});"
    js += f"rise('#{x}-l',0.5);" if sc.get("label") else ""
    return html, js


def dev_quote(c: Ctx) -> tuple[str, str]:
    sc, x = c.sc, c.x
    toks = sc["quote"].split()
    spoken = [w for w in c.words if sc["start"] - 0.05 <= w["start"] < sc["end"]]
    spans, times, j = [], [], 0
    for tok in toks:
        t = None
        for k in range(j, len(spoken)):
            if _norm(spoken[k]["word"]) == _norm(tok):
                t, j = spoken[k]["start"], k + 1
                break
        times.append(t)
        acc = " acc" if sc.get("accent") and _norm(tok) in {_norm(a) for a in sc["accent"].split()} else ""
        spans.append(f'<span class="qw{acc}" id="{x}-w{len(spans)}">{H.escape(tok)}</span>')
    last = sc["start"] + 0.3
    times = [last := (t if t is not None else last + 0.25) for t in times]
    size, _ = fit(sc["quote"], c.fq, 900, 104, 54, 7)
    from pipeline.speaker import is_them

    face = "speaker" in c.photos and is_them(sc.get("attribution"), c.look.get("speaker"))
    if face:  # the real photo of the person quoted (a frame of the episode), round, above the quote
        size = min(size, 86)
    html = (f'<div class="qface" id="{x}-f">{c.draw("speaker", "face", 300)}</div>' if face else "") + (f'<div class="quote" style="font-size:{size}px"><span class="qmark">“</span>{" ".join(spans)}<span class="qmark">”</span></div>'
            f'<div class="attrib" id="{x}-at" style="opacity:0">{H.escape(sc["attribution"])}</div>')  # fmt: skip
    js = f"pop('#{x}-f',0.05);" if face else ""
    js += f"tl.fromTo('#{x}-st .qmark',{{opacity:0,scale:0.5}},{{opacity:1,scale:1,duration:M.in,ease:M.spring}},0.1);"
    js += "".join(f"tl.fromTo('#{x}-w{k}',{{opacity:0,filter:'blur(6px)'}},{{opacity:1,filter:'blur(0px)',duration:0.16}},{c.t(t, 0.2):.3f});" for k, t in enumerate(times))
    js += f"rise('#{x}-at',{c.t(sc.get('attribution_at'), 0.5):.3f});"
    return html, js


def dev_question(c: Ctx) -> tuple[str, str]:
    sc, x = c.sc, c.x
    size, lines = fit(sc["text"], c.fh, 820, 124, 60, 3)
    pic = f'<div id="{x}-p">{c.draw(sc["art"], "piece", 700 if c.kinds[sc["art"]] == "wide" else 460)}</div>' if sc.get("art") else ""
    html = f'<div class="qblock" id="{x}-q" style="font-size:{size}px;opacity:0">{lines_html(lines, None)}</div>' + pic
    t = c.t(sc.get("at"), c.dur * 0.5)
    js = f"reveal('#{x}-p',0.1,{min(c.span(), max(0.6, t - 0.3)):.2f});dim('#{x}-p',{t:.3f},0.35);" if pic else ""
    js += f"pop('#{x}-q',{t:.3f});"
    return html, js


def dev_endcard(c: Ctx) -> tuple[str, str]:
    sc, x = c.sc, c.x
    size, lines = fit_lines(sc["lines"], c.fh, 940, 190, 70, len(sc["lines"]) + 2)
    body = "".join(f'<span class="ln">{accent_html(ln, sc.get("accent"))}</span>' for ln in lines)
    html = (f'<div class="hl endc" id="{x}-h" style="font-size:{size}px">{body}</div>'
            f'<svg class="art uline" id="{x}-u" style="--sw:8" width="620" height="40" viewBox="0 0 620 40"><path class="a" d="M8 26 Q310 8 612 22"/></svg>')  # fmt: skip
    js = f"tl.fromTo('#{x}-h .ln',{{opacity:0,y:60}},{{opacity:1,y:0,duration:M.in,ease:M.ease,stagger:M.stag*3}},0.1);"
    js += f"reveal('#{x}-u',{c.t(sc.get('at'), 0.9):.3f},0.4);"
    return html, js


def _region_xy(region: str | None) -> tuple[float, float]:
    return REGION_XY.get(region or "center", (0.5, 0.5))


def _pic_box(c: Ctx, ref: str, width: int) -> tuple[int, int]:
    """(width, height) a picture takes on screen."""
    if ref in c.photos:
        w, h = (c.dims.get(ref) or PHOTO_SIZE.get(c.kinds[ref]) or DRAW_SIZE.get(c.kinds[ref], (1000, 1000)))[:2]
    else:
        m = re.search(r'viewBox="\s*[-\d.]+\s+[-\d.]+\s+([\d.]+)\s+([\d.]+)"', c.art[ref])
        w, h = (float(m.group(1)), float(m.group(2))) if m else (1, 1)
    return width, int(width * h / w)


def dev_annotate(c: Ctx) -> tuple[str, str]:
    """A picture with callouts pointing at its parts: dot on the part, a short leader, the label chip."""
    sc, x = c.sc, c.x
    w, h = _pic_box(c, sc["art"], 880 if c.kinds[sc["art"]] == "wide" else 700)
    marks = []
    for k, co in enumerate(sc["callouts"]):
        px, py = _region_xy(co["region"])
        up = py >= 0.5  # the chip sits on the side of the dot facing the picture's middle
        chip_y = py * h - (118 if up else -64)
        marks.append(f'<i class="cdot" id="{x}-d{k}" style="left:{px * w - 15:.0f}px;top:{py * h - 15:.0f}px;opacity:0"></i>'
                     f'<i class="clead" id="{x}-ln{k}" style="left:{px * w - 2:.0f}px;top:{(py * h - 64) if up else py * h:.0f}px"></i>'
                     f'<span class="chip" data-up="{1 if up else 0}" data-lead="{x}-ln{k}" style="left:{min(max(px * w, 130), w - 130):.0f}px;top:{chip_y:.0f}px">'
                     f'<b id="{x}-c{k}" style="opacity:0">{H.escape(co["label"])}</b></span>')  # fmt: skip
    html = (_kicker(c, sc.get("label"), f"{x}-k") +
            f'<div class="card annot" id="{x}-p"><div class="abox" style="width:{w}px;height:{h}px">{c.draw(sc["art"], "piece", w)}{"".join(marks)}</div></div>')  # fmt: skip
    js = (f"rise('#{x}-k',0.1);" if sc.get("label") else "") + f"pop('#{x}-p',0.05);" + c.art_in(f"#{x}-p .art", 0.05 if c.lesson else 0.2, c.span(0.35, 1.6))
    for k, co in enumerate(sc["callouts"]):
        t = c.t(co["at"], 0.6 + k * 0.6)
        js += (f"pop('#{x}-d{k}',{t:.3f});tl.fromTo('#{x}-ln{k}',{{scaleY:0,transformOrigin:'50% {'100%' if _region_xy(co['region'])[1] >= 0.5 else '0%'}'}},"
               f"{{scaleY:1,duration:0.25,ease:M.ease}},{t + 0.05:.3f});pop('#{x}-c{k}',{t + 0.15:.3f});")  # fmt: skip
    return html, js


def dev_zoom(c: Ctx) -> tuple[str, str]:
    """A picture, then the camera pushes into the region holding the detail."""
    sc, x = c.sc, c.x
    w, h = _pic_box(c, sc["art"], 880 if c.kinds[sc["art"]] == "wide" else 720)
    fx, fy = _region_xy(sc["focus"])
    html = (f'<div class="card zbox" id="{x}-p"><div class="zclip" style="width:{w}px;height:{h}px"><div class="zin" id="{x}-z">'
            f'{c.draw(sc["art"], "piece", w)}</div><i class="zring" id="{x}-r" style="left:{fx * w - 110:.0f}px;top:{fy * h - 110:.0f}px;opacity:0"></i></div></div>')  # fmt: skip
    html += f'<div class="lbl" id="{x}-l" style="opacity:0">{H.escape(sc["label"])}</div>' if sc.get("label") else ""
    t = c.t(sc.get("at"), c.dur * 0.45)
    js = f"pop('#{x}-p',0.05);" + c.art_in(f"#{x}-p .art", 0.05 if c.lesson else 0.2, round(min(c.span(0.35, 1.6), max(0.5, t - 0.6)), 2))
    js += f"pop('#{x}-r',{max(0.1, t - 0.45):.3f});tl.to('#{x}-r',{{opacity:0,duration:0.2}},{t:.3f});"
    push = 1.6 if c.lesson else 2.3  # a lesson's thin doodle lines: a gentle push keeps the detail and its context in frame
    js += f"tl.to('#{x}-z',{{scale:{push},transformOrigin:'{fx * 100:.0f}% {fy * 100:.0f}%',duration:1.1,ease:'power3.inOut'}},{t:.3f});"
    js += f"rise('#{x}-l',{t + 0.6:.3f});" if sc.get("label") else ""
    return html, js


def dev_scale(c: Ctx) -> tuple[str, str]:
    """2-3 pictures drawn at sizes proportional to their values (area), standing on one baseline."""
    sc, x = c.sc, c.x
    items = sc["items"]
    top = max(float(it["value"]) for it in items)
    sizes = [max(90.0, 520 * math.sqrt(float(it["value"]) / top)) for it in items]
    fitk = min(1.0, 900 / (sum(sizes) + 40 * (len(items) - 1)))
    dec = 0 if all(float(it["value"]).is_integer() for it in items) else 1
    cols = "".join(f'<div class="scol" id="{x}-s{k}" style="opacity:0"><div class="spic">{c.draw(it["art"], "icon", sizes[k] * fitk)}</div>'
                   f'<div class="sval2" id="{x}-v{k}">{H.escape(fmt_num(0, dec))}</div><div class="slbl2">{H.escape(it["label"])}</div></div>'
                   for k, it in enumerate(items))  # fmt: skip
    html = _kicker(c, sc.get("label"), f"{x}-k") + f'<div class="scale">{cols}</div>'
    js = f"rise('#{x}-k',0.1);" if sc.get("label") else ""
    for k, it in enumerate(items):
        t = c.t(it["at"], 0.3 + k * 0.7)
        js += (f"tl.fromTo('#{x}-s{k}',{{opacity:0,scale:0.3,transformOrigin:'50% 100%'}},{{opacity:1,scale:1,duration:M.in*1.4,ease:M.spring}},{t:.3f});"
               f"reveal('#{x}-s{k} .art',{t + 0.1:.3f},0.5);count('#{x}-v{k}',{float(it['value'])},{t:.3f},0.8,{dec},'','');")  # fmt: skip
    return html, js


def dev_units(c: Ctx) -> tuple[str, str]:
    """One icon repeated `total` times; `solid` of them light up on their word."""
    sc, x = c.sc, c.x
    total, solid = int(sc["total"]), int(sc["solid"])
    cols = min(10, max(3, math.ceil(math.sqrt(total * 0.9))))
    rows = math.ceil(total / cols)
    cell = int(min(170, 900 / cols, 760 / rows))
    cells = "".join(f'<div class="unit" id="{x}-u{k}" style="width:{cell}px;height:{cell}px;opacity:0">{c.draw(sc["art"], "icon", cell * 0.86)}</div>'
                    for k in range(total))  # fmt: skip
    html = (f'<div class="units" style="grid-template-columns:repeat({cols},{cell}px)">{cells}</div>'
            f'<div class="ucount"><span class="num" id="{x}-n" style="font-size:150px">0</span><span class="uof"> / {total}</span></div>'
            + (f'<div class="lbl" id="{x}-l">{H.escape(sc["label"])}</div>' if sc.get("label") else ""))  # fmt: skip
    t = c.t(sc.get("at"), c.dur * 0.45)
    js = f"tl.fromTo('#{x}-st .unit',{{opacity:0,scale:0.5}},{{opacity:0.22,scale:1,duration:0.3,ease:M.ease,stagger:{min(0.04, 1.0 / total):.3f}}},0.1);"
    js += f"tl.to('{', '.join(f'#{x}-u{k}' for k in range(solid))}',{{opacity:1,duration:0.2,stagger:{min(0.08, 0.9 / solid):.3f}}},{t:.3f});"
    js += f"count('#{x}-n',{solid},{t:.3f},{min(1.0, 0.9 + 0.0):.2f},0,'','');rise('#{x}-l',0.4);" if sc.get("label") else f"count('#{x}-n',{solid},{t:.3f},0.9,0,'','');"
    return html, js


DEVICES = {"headline": dev_headline, "big-number": dev_big_number, "blocks": dev_blocks, "hero": dev_hero, "gauge": dev_gauge,
           "list": dev_list, "compare": dev_compare, "bars": dev_bars, "timeline": dev_timeline, "steps": dev_steps, "map": dev_map,
           "quote": dev_quote, "question": dev_question, "endcard": dev_endcard, "annotate": dev_annotate, "zoom": dev_zoom,
           "scale": dev_scale, "units": dev_units, "photo": dev_photo, "stack": dev_stack, "build": dev_build, "flow": dev_flow}  # fmt: skip


def _motion_js(look: dict) -> str:
    return "      var M = " + json.dumps({**MOTION[look["motion"]], "lesson": bool(look.get("lesson"))}) + ";\n"


def _scene_html(sc: dict, x: str, look: dict, art: dict, kinds: dict, words: list[dict], last: bool, photos: dict | None = None,
                dims: dict | None = None, seen: set | None = None) -> str:
    c = Ctx(sc, x, look, art, kinds, words, photos, dims, seen)
    body, js = (dev_outro if sc["device"] == "outro" else DEVICES[sc["device"]])(c)  # the closing scene is added by make(), not designed
    trans = look["transition"]
    if look.get("format") == "fullscreen" and trans in FS_CLIPPING:  # a clip-path transition would crop the picture to the stage
        trans = "slide"
    hid, shown, leave = TRANSITIONS[trans]
    wrap_js = f"tl.fromTo('#{x}-st',{{{hid}}},{{{shown},duration:M.in*1.3,ease:M.ease}},0);"
    wrap_js += f"tl.fromTo('#{x}-cam',{{scale:1}},{{scale:M.push,duration:{c.dur:.3f},ease:'none'}},0);"
    if not last:
        wrap_js += f"tl.to('#{x}-st',{{{leave},duration:0.26,ease:'power2.in'}},{max(0.3, c.dur - 0.28):.3f});"
    return (f'<template>\n  <style>#root {{ position: absolute; inset: 0; }}</style>\n'
            f'  <div id="root" data-composition-id="{x}" data-width="{frame_w()}" data-height="{frame_h()}">\n'
            + (f'    <div class="fit">' if is_fitted() else "    ")  # 4:5, 1:1, 16:9: the 9:16 layout, scaled into place (root_css .fit)
            + f'<div class="cam" id="{x}-cam"><div class="stage" id="{x}-st">{body}</div></div>' + ("</div>" if is_fitted() else "") + "\n  </div>\n"
            # the fonts load first, then the text is measured (fitWide) and the timeline built and registered last
            f"  <script>\n    (function () {{\n      var fl = []; document.fonts.forEach(function (f) {{ fl.push(f.load().catch(function () {{}})); }});\n"
            f"      Promise.all(fl).then(function () {{\n      const tl = gsap.timeline({{ paused: true }});\n{_motion_js(look)}{JS_HELPERS}"
            f"      fitWide('#{x}-st');\n      {wrap_js}\n      {js}\n      window.__timelines[\"{x}\"] = tl;\n      }});\n    }})();\n  </script>\n</template>\n")  # fmt: skip


# --- background, captions, root -----------------------------------------------------------------------------------


def _chrome_html(plan: dict, duration: float) -> tuple[str, list[str]]:
    """The persistent structure element of the short (look.chrome): progress bar, header strip, or page frame."""
    kind = structure(plan["look"])["chrome"]
    js: list[str] = []
    if kind == "progress":
        js.append(f"tl.fromTo('#prog',{{scaleX:0,transformOrigin:'0% 50%'}},{{scaleX:1,duration:{duration:.3f},ease:'none'}},0);")
        return '<div id="prog" class="chrome-prog"></div>', js
    if kind == "header":
        n = len([s for s in plan["scenes"] if s["device"] != "outro"])
        counters = "".join(f'<span class="cnt" id="cnt{k}" style="opacity:{1 if k == 0 else 0}">{k + 1:02d} / {n:02d}</span>' for k in range(n))
        for k, sc in enumerate([s for s in plan["scenes"] if s["device"] != "outro"][1:], start=1):
            js.append(f"tl.set('#cnt{k - 1}',{{opacity:0}},{sc['start']:.3f});tl.set('#cnt{k}',{{opacity:1}},{sc['start']:.3f});")
        js.append(f"tl.fromTo('#hdr',{{opacity:0,y:-30}},{{opacity:1,y:0,duration:0.5,ease:'power2.out'}},0.05);")
        title = H.escape(plan.get("title") or plan["look"]["name"])
        return f'<div id="hdr" class="chrome-hdr"><span class="ttl">{title}</span><span class="cnts">{counters}</span></div>', js
    if kind == "frame":
        js.append("tl.fromTo('#frm',{opacity:0,scale:1.03},{opacity:1,scale:1,duration:0.6,ease:'power2.out'},0.05);")
        ticks = "".join(f'<i class="tick {k}"></i>' for k in ("tl", "tr", "bl", "br"))
        return f'<div id="frm" class="chrome-frame">{ticks}</div>', js
    return "", js


RETIRED_BACKGROUNDS = {"grid": "plain"}  # OWNER 2026-11-18: no grid lines (older plans that chose them render plain)


def _bg_html(plan: dict, art: dict, duration: float, pics: dict | None = None, dims: dict | None = None) -> str:
    look = plan["look"]
    kind = RETIRED_BACKGROUNDS.get(look["background"], look["background"])
    js = [_motion_js(look) + JS_HELPERS]
    dark = T.luminance(look["palette"]["bg"]) < 0.2
    if kind == "panorama":
        ref = next(a["id"] for a in plan["art"] if a["kind"] == "panorama")
        pw, ph = ((dims or {}).get(ref) or (*DRAW_SIZE["panorama"], True))[:2] if ref in (pics or {}) else PANO_VB
        p_top, p_h = PANO_FIT[_FRAME.get()] if is_fitted() else (PANO_TOP, PANO_H)
        width = max(frame_w() + 200, p_h * pw / ph)
        travel = width - frame_w()
        speed = travel / max(1.0, duration)
        op = 0.45 if dark else 0.35
        body = (f'<img class="art photo drawn pano" src="{pics[ref]}" width="{width:.0f}" height="{p_h}" alt="" style="object-fit:contain">'
                if ref in (pics or {}) else inline_art(art[ref], "pano", width, STROKE[look["art_style"]], colors=(look.get("art_colors") or {}).get(ref)))  # fmt: skip
        inner = f'<div id="pano-wrap" style="position:absolute;left:0;top:{p_top}px;height:{p_h}px;opacity:{op}"><div id="pano">{body}</div></div>'
        if ref in (pics or {}):
            js.append("tl.fromTo('#pano img',{opacity:0},{opacity:1,duration:1.2,ease:'none'},0);")
        js.append(f"tl.fromTo('#pano',{{x:0}},{{x:{-travel:.0f},duration:{duration:.3f},ease:'none'}},0);")
        for sc in plan["scenes"]:
            if sc["device"] == "quote":
                js.append(f"tl.to('#pano-wrap',{{opacity:0,duration:0.3}},{max(0, sc['start'] - 0.05):.3f});")
                if sc["end"] < duration - 0.5:
                    js.append(f"tl.to('#pano-wrap',{{opacity:{op},duration:0.4}},{sc['end']:.3f});")
        js.append(f"var sc={p_h / PANO_VB[1]:.4f},sp={speed:.3f};shapes('#pano').forEach(function(el){{var b=el.getBBox();"
                  f"var t=(b.x*sc-{frame_w() + 40})/sp;if(t<=0)return;var c=cls(el);if(/ (c|g|a) /.test(c)||c.trim()===''){{if(c.indexOf(' dash ')<0){{stroke(el,t,M.draw);return;}}}}"
                  "tl.fromTo(el,{opacity:0},{opacity:1,duration:0.4},t);});")  # fmt: skip
    elif kind in ("grid", "dots"):
        inner = f'<div id="pat" class="pat {kind}"></div>'
        js.append(f"tl.fromTo('#pat',{{x:0,y:0}},{{x:-180,y:-90,duration:{duration:.3f},ease:'none'}},0);")
    elif kind == "shapes":
        rnd = random.Random(_sha(json.dumps(look["palette"])))
        blobs = []
        for k in range(5):
            size = rnd.randint(340, 720)
            left, top = rnd.randint(-200, frame_w() - 200), rnd.randint(-150, frame_h() - 300)
            fill = "var(--accent)" if k == 0 else "var(--muted)"
            radius = "50%" if rnd.random() < 0.6 else f"{rnd.randint(40, 120)}px"
            blobs.append(f'<div class="blob" id="blob{k}" style="left:{left}px;top:{top}px;width:{size}px;height:{size}px;border-radius:{radius};background:{fill}"></div>')
            js.append(f"tl.fromTo('#blob{k}',{{x:0,y:0,rotation:0}},{{x:{rnd.randint(-160, 160)},y:{rnd.randint(-220, 220)},rotation:{rnd.randint(-40, 40)},duration:{duration:.3f},ease:'sine.inOut'}},0);")
        inner = "".join(blobs)
    else:
        inner = ""
    chrome, cjs = _chrome_html(plan, duration)
    if plan.get("outro_at") and chrome:
        cjs.append(f"tl.to('#{dict(header='hdr', progress='prog', frame='frm').get(structure(plan['look'])['chrome'], 'hdr')}',"
                   f"{{opacity:0,duration:0.45,ease:'power1.out'}},{plan['outro_at']:.3f});")
    inner += chrome
    js += cjs
    return (f'<template>\n  <style>#root {{ position: absolute; inset: 0; overflow: hidden; }}</style>\n'
            f'  <div id="root" data-composition-id="bg" data-width="{frame_w()}" data-height="{frame_h()}">\n    {inner}\n  </div>\n'
            "  <script>\n    (function () {\n      const tl = gsap.timeline({ paused: true });\n" + "\n      ".join(js)
            + '\n      window.__timelines["bg"] = tl;\n    })();\n  </script>\n</template>\n')  # fmt: skip


WHO_S = 3.2  # how long the "who is this" card stays


def _who_html(plan: dict, words: list[dict], who: dict | None, duration: float) -> tuple[str, str]:
    """OWNER 2026-11-20: the guest's real photo appears when the narration first says their name, so viewers know who
    it is: a card with the round photo, the name and the role, for ~3 s over whatever scene is on."""
    from pipeline.speaker import first_mention

    t = first_mention(words, (who or {}).get("name"))
    if not who or t is None or t > duration - 1.0:
        return "", ""
    start = max(0.0, t - 0.15)
    dur = min(WHO_S, duration - start)
    html = (f'    <div id="who" class="clip who" data-start="{start:.3f}" data-duration="{dur:.3f}" data-track-index="1">'
            f'<div class="whoi" id="who-i"><div class="whof"><img src="{who["src"]}" alt=""></div>'
            f'<div class="whot"><div class="whon">{H.escape(who["name"])}</div>'
            + (f'<div class="whor">{H.escape(who["role"])}</div>' if who.get("role") else "") + "</div></div></div>")  # fmt: skip
    js = (f"tl.fromTo('#who-i',{{opacity:0,y:-36,scale:0.92}},{{opacity:1,y:0,scale:1,duration:0.38,ease:'back.out(1.6)'}},{start:.3f});"
          f"tl.to('#who-i',{{opacity:0,y:-24,duration:0.3,ease:'power2.in'}},{start + dur - 0.32:.3f});")  # fmt: skip
    return html, js


def outro_logo_svg(look: dict, cls: str) -> str:
    """The channel logo as inline SVG, the light-lettering version on dark grounds; sized by CSS."""
    o = look.get("outro") or {}
    dark = T.luminance(look["palette"]["bg"]) < 0.35
    try:
        svg = Path(o["logo_dark"] if dark else o["logo"]).read_text(encoding="utf-8")
    except (OSError, KeyError):
        return ""
    svg = re.sub(r"<svg\b([^>]*?)\swidth=\"[^\"]*\"\s+height=\"[^\"]*\"", r"<svg\1", svg, count=1)
    return svg.replace("<svg", f'<svg class="{cls}"', 1)


def dev_outro(c: Ctx) -> tuple[str, str]:
    """The closing scene (OWNER 2026-11-21): the channel logo large, the follow line under it, while the channel voice
    says house.outro_line; then the music fades out."""
    x, o = c.x, c.look.get("outro") or {}
    html = (f'<div class="outscene"><div id="{x}-lg">{outro_logo_svg(c.look, "outlogo")}</div>'
            f'<div class="outtxt" id="{x}-tx">{H.escape(o.get("text") or "")}</div><div class="outbar" id="{x}-br"></div></div>')
    t_voice = c.t(o.get("voice_at"), 0.45)
    js = f"pop('#{x}-lg',0.12);rise('#{x}-tx',{t_voice:.3f});grow('#{x}-br',{t_voice + 0.2:.3f},0.6);"
    return html, js


def _captions_html(plan: dict, words: list[dict], who: dict | None = None, duration: float | None = None) -> str:
    style = plan["look"]["captions"]
    groups, js = [], []
    n = 0
    for ch in all_caption_chunks(plan, words):
        ws = ""
        for text, _, key in ch["words"]:
            k = " k" if key else ""
            if style == "highlight":
                ws += f'<span class="w{k}">{H.escape(text)}{"<i class=\"ul\"></i>" if key else ""}</span>'
            elif style == "karaoke":
                ws += f'<span class="w kk"><span class="b0">{H.escape(text)}</span><span class="b1{k}">{H.escape(text)}</span></span>'
            else:
                ws += f'<span class="w{k}">{H.escape(text)}</span>'
        groups.append(f'    <div id="cap{n}" class="clip cap" data-start="{ch["start"]:.3f}" data-duration="{ch["end"] - ch["start"]:.3f}" data-track-index="0">'
                      f'<div class="ci {style}" id="cap{n}-i">{ws}</div></div>')  # fmt: skip
        t0 = ch["start"]
        if style in ("highlight", "karaoke"):
            js.append(f"tl.fromTo('#cap{n}-i',{{opacity:0,y:18}},{{opacity:1,y:0,duration:0.18,ease:'power2.out'}},{t0:.3f});")
        if style == "block":
            js.append(f"tl.fromTo('#cap{n}-i',{{opacity:0,scale:0.9}},{{opacity:1,scale:1,duration:0.18,ease:'back.out(1.6)'}},{t0:.3f});")
        for k, (_, t, key) in enumerate(ch["words"]):
            tt = max(t0, t - 0.04)
            sel = f"#cap{n}-i .w:nth-child({k + 1})"
            if style in ("pop", "block"):
                js.append(f"tl.fromTo('{sel}',{{opacity:0,y:14,scale:0.85}},{{opacity:1,y:0,scale:1,duration:0.18,ease:'back.out(1.6)'}},{tt:.3f});")
            elif style == "highlight" and key:
                js.append(f"tl.fromTo('{sel} .ul',{{scaleX:0,transformOrigin:'0% 50%'}},{{scaleX:1,duration:0.22,ease:'power2.out'}},{tt:.3f});")
            elif style == "karaoke":
                js.append(f"tl.fromTo('{sel} .b1',{{opacity:0}},{{opacity:1,duration:0.08}},{tt:.3f});")
        n += 1
    full = duration if duration is not None else (words[-1]["end"] if words else 0.0)
    for block, block_js in (_who_html(plan, words, who, plan.get("outro_at") or full),):
        if block:
            groups.append(block)
            js.append(block_js)
    return (f'<template>\n  <style>#root {{ position: absolute; inset: 0; }}</style>\n'
            f'  <div id="root"{FS_ROOT if plan["look"].get("format") == "fullscreen" else ""} data-composition-id="captions" data-width="{frame_w()}" '
            f'data-height="{frame_h()}">\n' + "\n".join(groups) + "\n  </div>\n"
            "  <script>\n    (function () {\n      const tl = gsap.timeline({ paused: true });\n      " + "\n      ".join(js)
            + '\n      window.__timelines["captions"] = tl;\n    })();\n  </script>\n</template>\n')  # fmt: skip


def font_files(key: str) -> list[tuple[int, str, str]]:
    out = []
    for f in sorted((ROOT / "assets" / "fonts" / key).glob("*.woff2")):
        m = re.search(r"-(\d{3})-(normal|italic)\.woff2$", f.name)
        if m:
            out.append((int(m.group(1)), m.group(2), f.name))
    return out


def font_roles(look: dict) -> dict[str, tuple[str, int, str]]:
    """(family, weight, style) of the headline, body and quote text."""
    def heavy(key: str) -> tuple[str, int, str]:
        return FONT_FAMILY[key], max(w for w, s, _ in font_files(key) if s == "normal"), "normal"

    def body(key: str) -> tuple[str, int, str]:
        ws = [w for w, s, _ in font_files(key) if s == "normal"]
        return FONT_FAMILY[key], 700 if 700 in ws else max(ws), "normal"

    def quote(key: str) -> tuple[str, int, str]:
        files = font_files(key)
        for st in ("italic", "normal"):
            for w in (500, 400, 700):
                if (w, st) in {(a, b) for a, b, _ in files}:
                    return FONT_FAMILY[key], w, st
        return heavy(key)

    return {"h": heavy(look["headline_font"]), "b": body(look["body_font"]), "q": quote(look["quote_font"])}


def root_css(look: dict) -> str:
    p = look["palette"]
    st = structure(look)
    if look["background"] == "panorama":  # the panorama lives in the bottom third
        st["caption_position"] = "low"
    # OWNER 2026-12-17 ("when i post them and on mobile it cuts the words"): 9:16 captions at the bottom (y 1640) sit where
    # Instagram / YouTube Shorts cut the feed preview to 4:5 and lay their own caption + buttons over the video, so a 9:16
    # short always puts them at the low position (y 1300). The 4:5 LinkedIn frame keeps its bottom captions.
    if not is_fitted() and st["caption_position"] == "bottom":
        st["caption_position"] = "low"
    geo = GEOMETRY[st["caption_position"]]
    # the "who is this" card: in the empty band below the captions (top captions: below the content), never over the scene
    who_top = {"low": 1450, "bottom": 1390, "top": 1620}[st["caption_position"]]
    cap_top = geo["cap"]
    fit = ""
    if is_fitted():  # captions and the who card in the frame's pixels; the scenes' 9:16 layout scaled into its content box
        f45 = FIT[_FRAME.get()][st["caption_position"]]
        cap_top, who_top = f45["cap"], f45["who"]
        k, fx, fy = fit_box(st["caption_position"])
        fit = (f"      .fit {{ position: absolute; left: 0; top: 0; width: {W}px; height: {HT}px; transform-origin: 0 0; "
               f"transform: translate({fx:.1f}px, {fy:.1f}px) scale({k:.4f}); }}\n")
        if frame_w() > W:  # 16:9: the captions stay a readable line under the centred content, not 1780 px wide
            fit += f"      .cap {{ left: {(frame_w() - 1300) // 2}px !important; right: {(frame_w() - 1300) // 2}px !important; }}\n"
    items = {"center": "center", "left": "flex-start", "right": "flex-end"}[st["align"]]
    if (st["anchor"], st["caption_position"]) in (("top", "bottom"), ("bottom", "top")):
        st["anchor"] = "middle"
    justify = {"top": "flex-start", "middle": "center", "bottom": "flex-end"}[st["anchor"]]
    talign = st["align"]
    roles = font_roles(look)
    faces = []
    for key in dict.fromkeys((look["headline_font"], look["body_font"], look["quote_font"])):
        for w, st, name in font_files(key):
            faces.append(f'      @font-face {{ font-family: "{FONT_FAMILY[key]}"; src: url("assets/fonts/{key}/{name}") format("woff2"); font-weight: {w}; font-style: {st}; }}')
    dark = T.luminance(p["bg"]) < 0.2
    tex = look["texture"]
    if tex in T.TEXTURES:
        uri, op = T.texture_css(tex, 0.5)
        texture = f"background-image: {uri}; opacity: {op}; mix-blend-mode: {'overlay' if dark else 'multiply'};"
    elif tex == "halftone":
        texture = f"background-image: radial-gradient(var(--{'bg' if dark else 'ink'}) 1.2px, transparent 1.7px); background-size: 7px 7px; opacity: .07;"
    elif tex == "scanlines":
        texture = "background-image: repeating-linear-gradient(0deg, var(--ink) 0 2px, transparent 2px 6px); opacity: .05;"
    else:
        texture = "display: none;"
    cards = {"soft": "background: var(--card); border-radius: 28px; box-shadow: 0 18px 44px rgba(0,0,0,.18), 0 3px 8px rgba(0,0,0,.08);",
             "outline": "background: var(--card); border-radius: 18px; border: 4px solid var(--ink);",
             "flat": "background: var(--card); border-radius: 10px;",
             "none": "background: transparent;"}[look["cards"]]  # fmt: skip
    c = T.contrast
    if c(on_accent(p), p["accent"]) >= 4.5:
        qblock = "background: var(--accent); color: var(--on-accent);"
    else:  # no palette colour reads on the accent: the question sits on a card with an accent frame instead
        qblock = "background: var(--card); color: var(--ink); border: 8px solid var(--accent);"
    block_key = "color: var(--accent);" if c(p["accent"], p["ink"]) >= 3 else "color: var(--bg); text-decoration: underline var(--accent) .14em; text-underline-offset: .12em;"
    art_extra = ".art.piece, .art.icon, .art.map { filter: drop-shadow(7px 9px 0 rgba(0,0,0,.2)); }" if look["art_style"] == "cutout" else ""
    (fh, wh, sh), (fb, wb, sb), (fq, wq, sq) = roles["h"], roles["b"], roles["q"]
    return "\n".join(faces) + f"""
      :root {{ --bg: {p["bg"]}; --ink: {p["ink"]}; --accent: {p["accent"]}; --muted: {p["muted"]}; --card: {p["card"]}; --tint: {tint(p)};
               --on-accent: {on_accent(p)}; --fh: "{fh}"; --wh: {wh}; --fb: "{fb}"; --wb: {wb}; --fq: "{fq}"; --wq: {wq}; --sq: {sq}; }}
      * {{ margin: 0; padding: 0; box-sizing: border-box; }}
      html, body {{ width: {frame_w()}px; height: {frame_h()}px; overflow: hidden; background: var(--bg); }}
{fit}
      #root {{ position: relative; width: 100%; height: 100%; background: var(--bg); }}
      #tex {{ position: absolute; inset: 0; z-index: 900; pointer-events: none; {texture} }}
      .cam {{ position: absolute; inset: 0; transform-origin: 540px 720px; }}
      .stage {{ position: absolute; left: 60px; right: 60px; top: {geo["top"]}px; height: {geo["height"]}px; display: flex; flex-direction: column;
               align-items: {items}; justify-content: {justify}; gap: 44px; }}
      .stage .hl, .stage .lbl, .stage .kicker, .stage .quote, .stage .attrib, .stage .qblock {{ text-align: {talign}; }}
      .stage .swap {{ justify-items: {items}; }}
      .ring {{ position: relative; width: 660px; height: 660px; display: flex; align-items: center; justify-content: center; }}
      .ring svg {{ position: absolute; left: 0; top: 0; }}
      .hero.bleed {{ padding: 0; }} .hero.circwrap {{ padding: 0; }}
      .circ {{ width: 680px; height: 680px; border-radius: 50%; overflow: hidden; display: flex; align-items: center; justify-content: center; }}
      .pair.stacked {{ flex-direction: column; gap: 14px; }}
      .pair.stacked .side {{ width: 820px; min-height: 0; flex-direction: row; justify-content: flex-start; padding: 22px 36px; gap: 36px; }}
      .pair.stacked .sym {{ width: auto; font-size: 72px; line-height: 1; }}
      .tile.row {{ flex-direction: row; justify-content: flex-start; min-height: 0; padding: 22px 40px; gap: 40px; }}
      .tile.row .tlbl {{ font-size: 54px; text-align: left; }}
      .hline {{ position: relative; width: 940px; }}
      .hbar {{ position: absolute; top: 30px; height: 10px; border-radius: 5px; background: var(--accent); }}
      .hrow {{ display: flex; }}
      .hit {{ display: flex; flex-direction: column; align-items: center; gap: 28px; text-align: center; font-family: var(--fh); font-weight: var(--wh);
              font-size: 52px; line-height: 1.04; color: var(--ink); }}
      .hit .tdot {{ position: relative; left: auto; top: auto; margin: 0; }}
      .annot {{ padding: 30px; }} .abox, .wbox {{ position: relative; }}
      .cdot {{ position: absolute; width: 30px; height: 30px; border-radius: 50%; background: var(--accent); box-shadow: 0 0 0 8px var(--card); }}
      .clead {{ position: absolute; width: 4px; height: 64px; background: var(--accent); }}
      .chip {{ position: absolute; transform: translateX(-50%); white-space: nowrap; }}
      .chip b {{ display: inline-block; padding: 10px 20px; border-radius: 12px; background: var(--ink); color: var(--bg); font-family: var(--fb);
                 font-weight: var(--wb); font-size: 34px; }}
      .zbox {{ padding: 26px; }} .zclip {{ position: relative; overflow: hidden; border-radius: 14px; }}
      .zring {{ position: absolute; width: 220px; height: 220px; border-radius: 50%; border: 8px solid var(--accent); }}
      .scale {{ display: flex; align-items: flex-end; justify-content: center; gap: 40px; }}
      .scol {{ display: flex; flex-direction: column; align-items: center; gap: 14px; }}
      .sval2 {{ font-family: var(--fh); font-weight: var(--wh); font-size: 84px; line-height: 1; color: var(--accent); }}
      .slbl2 {{ font-family: var(--fb); font-weight: var(--wb); font-size: 38px; color: var(--ink); text-align: center; }}
      .units {{ display: grid; gap: 8px; justify-content: center; }}
      .unit {{ display: flex; align-items: center; justify-content: center; }}
      .ucount {{ font-family: var(--fh); font-weight: var(--wh); color: var(--ink); line-height: 1; }}
      .ucount .num {{ display: inline-block; }} .uof {{ font-size: 80px; color: var(--muted); }}
      .wipe {{ padding: 26px; }} .wbox {{ overflow: hidden; border-radius: 14px; }}
      .wl, .wr {{ position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; }}
      .wr {{ background: var(--card); }}
      .wbar {{ position: absolute; left: 0; top: 0; bottom: 0; width: 8px; margin-left: -4px; background: var(--accent); }}
      .wtag {{ top: 18px; transform: none; }} .wtag.l {{ left: 18px; }} .wtag.r {{ right: 18px; }}
      .chain {{ display: flex; align-items: center; justify-content: center; gap: 10px; }}
      .link {{ display: flex; flex-direction: column; align-items: center; gap: 18px; }}
      .lpic {{ padding: 15px; }}
      .link span {{ font-family: var(--fb); font-weight: var(--wb); font-size: 36px; color: var(--ink); text-align: center; max-width: 300px; line-height: 1.1; }}
      .art .route {{ fill: none; stroke-dasharray: 14 10; }}
      .chrome-prog {{ position: absolute; left: 0; right: 0; top: 0; height: 12px; background: var(--accent); }}
      .chrome-hdr {{ position: absolute; left: 60px; right: 60px; top: 70px; display: flex; justify-content: space-between; align-items: baseline;
                     padding-bottom: 18px; border-bottom: 3px solid var(--ink); font-family: var(--fb); font-weight: var(--wb); font-size: 32px;
                     letter-spacing: .06em; color: var(--ink); }}
      .chrome-hdr .ttl {{ text-transform: uppercase; max-width: 760px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
      .chrome-hdr .cnts {{ display: grid; color: var(--accent); }} .chrome-hdr .cnt {{ grid-area: 1 / 1; }}
      .chrome-frame {{ position: absolute; inset: 34px; border: 4px solid var(--ink); border-radius: 22px; }}
      .chrome-frame .tick {{ position: absolute; width: 56px; height: 56px; border: 0 solid var(--accent); }}
      .chrome-frame .tl {{ left: 14px; top: 14px; border-left-width: 8px; border-top-width: 8px; }}
      .chrome-frame .tr {{ right: 14px; top: 14px; border-right-width: 8px; border-top-width: 8px; }}
      .chrome-frame .bl {{ left: 14px; bottom: 14px; border-left-width: 8px; border-bottom-width: 8px; }}
      .chrome-frame .br {{ right: 14px; bottom: 14px; border-right-width: 8px; border-bottom-width: 8px; }}
      .card {{ {cards} }}
      .art {{ display: block; overflow: visible; }}
      .art path, .art line, .art polyline, .art polygon, .art circle, .art ellipse, .art rect {{
        fill: none; stroke: none; stroke-width: calc(var(--sw) * 1px); stroke-linecap: round; stroke-linejoin: round; }}
      .art :is(path, line, polyline, polygon, circle, ellipse, rect):not([class]) {{ stroke: var(--ink); }}
      .art .c {{ stroke: var(--ink); }} .art .g {{ stroke: var(--muted); }} .art .a {{ stroke: var(--accent); }}
      .art .f {{ fill: var(--tint); }} .art .m {{ fill: var(--muted); }} .art .i {{ fill: var(--ink); }} .art .af {{ fill: var(--accent); }}
      .art .dash {{ stroke-dasharray: 10 9; }}
      img.photo {{ border-radius: 18px; object-fit: contain; }} img.photo.drawn {{ border-radius: 0; }}
      {art_extra}
      .pat {{ position: absolute; left: 0; top: 0; width: {frame_w() + 400}px; height: {frame_h() + 400}px; opacity: .16; }}
      .pat.grid {{ background-image: linear-gradient(var(--muted) 2px, transparent 2px), linear-gradient(90deg, var(--muted) 2px, transparent 2px); background-size: 90px 90px; }}
      .pat.dots {{ background-image: radial-gradient(var(--muted) 4px, transparent 4.5px); background-size: 60px 60px; }}
      .blob {{ position: absolute; opacity: .12; }}
      .hl {{ font-family: var(--fh); font-weight: var(--wh); line-height: 1.02; color: var(--ink); text-align: center; letter-spacing: .005em; }}
      .hl .ln {{ display: block; white-space: nowrap; }}
      .acc {{ color: var(--accent); }}
      .swap {{ display: grid; justify-items: center; align-items: center; }} .swap > * {{ grid-area: 1 / 1; }}
      .kicker {{ font-family: var(--fb); font-weight: var(--wb); font-size: 40px; letter-spacing: .14em; text-transform: uppercase; color: var(--accent); text-align: center; }}
      .lbl {{ font-family: var(--fb); font-weight: var(--wb); font-size: 50px; letter-spacing: .04em; color: var(--ink); text-align: center; max-width: 940px; }}
      .num {{ font-family: var(--fh); font-weight: var(--wh); line-height: 1; color: var(--accent); white-space: nowrap; }}
      .cells {{ display: grid; gap: 10px; }}
      .cells i {{ display: block; border-radius: 8px; border: 3px solid var(--muted); }}
      .cells i.p {{ background: var(--accent); border-color: var(--accent); }}
      .hero {{ position: relative; padding: 40px; }}
      .stampw {{ position: absolute; right: 26px; bottom: 26px; transform: rotate(-8deg); }}
      .stamp {{ padding: 12px 26px; border: 6px solid var(--accent); border-radius: 12px; color: var(--accent); background: var(--card);
               font-family: var(--fh); font-weight: var(--wh); font-size: 64px; line-height: 1; white-space: nowrap; }}
      .gcard {{ width: 740px; padding: 46px 70px 40px; }}
      .gauge {{ position: relative; width: 600px; height: 330px; }}
      .gtrack {{ fill: none; stroke: var(--muted); stroke-opacity: .35; stroke-width: 22; stroke-linecap: round; }}
      .garc {{ fill: none; stroke: var(--accent); stroke-width: 22; }}
      .needle {{ position: absolute; left: 293px; top: 80px; width: 14px; height: 220px; border-radius: 7px; background: var(--ink); transform-origin: 50% 100%; }}
      .hub {{ position: absolute; left: 274px; top: 274px; width: 52px; height: 52px; border-radius: 50%; background: var(--ink); }}
      .glabels {{ display: flex; justify-content: space-between; margin-top: 18px; font-family: var(--fb); font-weight: var(--wb); font-size: 36px;
                  letter-spacing: .06em; text-transform: uppercase; color: var(--ink); }}
      .tiles {{ display: grid; gap: 26px; justify-content: center; }}
      .tile {{ min-height: 250px; padding: 26px 18px; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 16px; }}
      .tlbl {{ font-family: var(--fb); font-weight: var(--wb); font-size: 40px; color: var(--ink); text-align: center; line-height: 1.1; }}
      .pair {{ display: flex; align-items: center; gap: 20px; }}
      .side {{ width: 400px; min-height: 470px; padding: 30px; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 22px; }}
      .sval {{ font-family: var(--fh); font-weight: var(--wh); color: var(--accent); line-height: 1; text-align: center; }}
      .slbl {{ font-family: var(--fb); font-weight: var(--wb); font-size: 42px; letter-spacing: .06em; text-transform: uppercase; color: var(--ink); text-align: center; }}
      .sym {{ width: 100px; text-align: center; font-family: var(--fh); font-weight: var(--wh); font-size: 92px; color: var(--accent); }}
      .bars {{ width: 940px; padding: 44px 40px; display: flex; flex-direction: column; gap: 34px; }}
      .bar {{ display: grid; grid-template-columns: 250px 1fr 170px; align-items: center; gap: 22px; }}
      .blbl {{ font-family: var(--fb); font-weight: var(--wb); font-size: 38px; color: var(--ink); line-height: 1.05; }}
      .btrack {{ height: 46px; border-radius: 23px; background: var(--tint); overflow: hidden; }}
      .bfill {{ height: 100%; border-radius: 23px; background: var(--accent); }}
      .bval {{ font-family: var(--fh); font-weight: var(--wh); font-size: 58px; color: var(--ink); text-align: right; white-space: nowrap; }}
      .tline {{ position: relative; width: 820px; }}
      .tbar {{ position: absolute; left: 31px; top: 60px; bottom: 60px; width: 10px; border-radius: 5px; background: var(--accent); }}
      .trow {{ position: relative; height: 200px; display: flex; align-items: center; padding-left: 120px; font-family: var(--fh); font-weight: var(--wh);
               font-size: 76px; color: var(--ink); line-height: 1.02; }}
      .tdot {{ position: absolute; left: 6px; top: 50%; width: 60px; height: 60px; margin-top: -30px; border-radius: 50%; background: var(--bg);
               border: 10px solid var(--accent); }}
      .stk {{ display: grid; gap: 18px; width: 920px; }}
      .stk.grid {{ display: flex; flex-wrap: wrap; justify-content: center; }} .stk.grid .lay {{ width: 451px; }}
      .stk .lay {{ display: grid; grid-template-columns: 112px 1fr; align-items: center; gap: 24px; padding: 20px 28px; min-height: 128px; }}
      .stk .lay.g {{ grid-template-columns: 1fr; justify-items: center; text-align: center; padding: 26px 18px; }}
      .stk .sic {{ width: 104px; height: 104px; display: grid; place-items: center; border-radius: 22px; background: var(--tint); }}
      .stk .sno {{ font-family: var(--fh); font-weight: var(--wh); font-size: 44px; color: var(--accent); }}
      .stk .stx b {{ display: block; font-family: var(--fh); font-weight: var(--wh); font-size: 46px; line-height: 1.05; color: var(--ink); }}
      .stk .stx span {{ display: block; margin-top: 6px; font-family: var(--fb); font-weight: var(--wb); font-size: 29px; line-height: 1.15; color: var(--ink); opacity: .72; }}
      .bld {{ width: 940px; display: flex; flex-direction: column; gap: 30px; align-items: inherit; }}
      .bhead {{ display: flex; align-items: center; gap: 26px; }}
      .bstep {{ font-family: var(--fb); font-weight: 800; font-size: 36px; letter-spacing: .18em; text-transform: uppercase; color: var(--accent); }}
      .bdots {{ display: flex; gap: 10px; }} .bdots i {{ width: 54px; height: 10px; border-radius: 5px; background: var(--ink); opacity: .18; transform-origin: 0 50%; }}
      .bdots i.on {{ background: var(--accent); opacity: 1; }}
      .btxt {{ text-align: inherit; }}
      .btool {{ display: inline-flex; gap: 12px; align-items: center; padding: 12px 26px; border-radius: 999px; background: var(--ink);
               color: var(--bg); font-family: var(--fb); font-size: 32px; }} .btool b {{ font-weight: 800; }}
      .bpic {{ padding: 16px; align-self: center; }} .bpic.plain {{ padding: 0; }}
      .flw {{ position: relative; display: flex; flex-direction: column; align-items: center; gap: 0; }} .flw.h {{ flex-direction: row; }}
      .fbox {{ display: flex; align-items: center; justify-content: center; gap: 18px; padding: 14px 22px; text-align: center; }}
      .fbox b {{ display: block; font-family: var(--fh); font-weight: var(--wh); font-size: 40px; line-height: 1.05; color: var(--ink); }}
      .fbox span {{ display: block; font-family: var(--fb); font-size: 26px; color: var(--ink); opacity: .7; margin-top: 4px; }}
      .farr {{ display: block; width: 6px; height: 68px; background: var(--accent); border-radius: 3px; position: relative; }}
      .farr::after {{ content: ""; position: absolute; left: -11px; bottom: -4px; border: 14px solid transparent; border-top-color: var(--accent); border-bottom: 0; }}
      .farr.h {{ width: 62px; height: 6px; }} .farr.h::after {{ left: auto; right: -4px; bottom: -11px; border: 14px solid transparent; border-left-color: var(--accent); border-right: 0; }}
      .pkt {{ position: absolute; left: calc(50% + 274px); top: 30px; width: max-content; max-width: 250px; padding: 8px 16px; border-radius: 22px; background: var(--accent);
             color: var(--on-accent); font-family: var(--fb); font-weight: 800; font-size: 24px; line-height: 1.15; text-align: center;
             box-shadow: 0 8px 22px rgba(0,0,0,.18); }}  /* wraps to 2 lines: a long label never leaves the frame */
      .flw.h .pkt {{ left: 0; top: -70px; }}
      .steps {{ display: flex; flex-direction: column; align-items: center; gap: 10px; }}
      .step {{ width: 760px; min-height: 140px; padding: 20px 36px; display: flex; align-items: center; justify-content: center; gap: 30px;
               font-family: var(--fb); font-weight: var(--wb); font-size: 50px; color: var(--ink); text-align: center; line-height: 1.08; }}
      .mapc {{ padding: 34px; }}
      .quote {{ font-family: var(--fq); font-weight: var(--wq); font-style: var(--sq); line-height: 1.16; color: var(--ink); text-align: center; max-width: 940px; }}
      .qmark {{ display: inline-block; color: var(--accent); font-size: 1.2em; line-height: .5; }}
      .who {{ position: absolute; left: 0; right: 0; top: {who_top}px; display: flex; justify-content: center; z-index: 950; }}
      .whoi {{ display: flex; align-items: center; gap: 26px; padding: 16px 44px 16px 16px; border-radius: 999px; background: var(--card);
              border: 4px solid var(--accent); box-shadow: 0 18px 50px rgba(0,0,0,.28); }}
      .whof {{ width: 150px; height: 150px; border-radius: 50%; overflow: hidden; flex: none; }}
      .whof img {{ width: 100%; height: 100%; object-fit: cover; display: block; }}
      .whon {{ font-family: var(--fh); font-weight: var(--wh); font-size: 58px; line-height: 1.02; color: var(--ink); white-space: nowrap; }}
      .whor {{ font-family: var(--fb); font-weight: var(--wb); font-size: 30px; letter-spacing: .08em; text-transform: uppercase; color: var(--accent);
              margin-top: 6px; white-space: nowrap; }}
      .fsbox {{ position: absolute; left: -60px; right: -60px; top: -{geo["top"]}px; height: {HT}px; overflow: hidden; background: var(--bg); z-index: 0; }}
      .fsimg {{ position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; display: block; transform-origin: 50% 45%; }}
      .fsdraw {{ display: flex; align-items: center; justify-content: center; }}
      .fsshade {{ position: absolute; inset: 0; background: linear-gradient(to bottom, rgba(0,0,0,.62) 0%, rgba(0,0,0,.18) 24%, rgba(0,0,0,0) 40%,
                  rgba(0,0,0,0) 52%, rgba(0,0,0,.55) 70%, rgba(0,0,0,.78) 100%); }}
      .fstext {{ position: relative; z-index: 2; color: #fff; text-align: {talign}; text-shadow: 0 4px 26px rgba(0,0,0,.55); margin-top: 40px; }}
      .fshead {{ font-family: var(--fh); font-weight: var(--wh); font-size: 104px; line-height: 1.02; letter-spacing: -.01em; }}
      .fshead .fsk {{ color: var(--accent); }}
      .fskick {{ font-family: var(--fb); font-weight: 700; font-size: 34px; letter-spacing: .14em; text-transform: uppercase; color: var(--accent); margin-bottom: 18px; }}
      .fsmode .cap {{ text-shadow: 0 3px 16px rgba(0,0,0,.8), 0 0 2px rgba(0,0,0,.6); }}
      .outscene {{ position: absolute; left: 0; right: 0; top: -{geo["top"]}px; height: {HT}px; display: flex; flex-direction: column;
                   align-items: center; justify-content: center; gap: 46px; padding-bottom: 80px; }}
      .outscene .outlogo {{ width: 860px; height: auto; display: block; }}
      .outtxt {{ font-family: var(--fh); font-weight: var(--wh); font-size: 56px; line-height: 1.1; color: var(--ink); text-align: center;
                white-space: nowrap; }}
      .outbar {{ width: 220px; height: 10px; border-radius: 5px; background: var(--accent); }}
      .qface {{ width: 300px; height: 300px; border-radius: 50%; overflow: hidden; margin-bottom: 34px; border: 7px solid var(--accent);
               box-shadow: 0 14px 40px rgba(0,0,0,.25); box-sizing: border-box; }}
      .qface img.photo {{ width: 100%; height: 100%; border-radius: 0; object-fit: cover; display: block; }}
      .attrib {{ font-family: var(--fb); font-weight: var(--wb); font-size: 32px; letter-spacing: .08em; text-transform: uppercase; color: var(--ink); text-align: center; max-width: 900px; }}
      .qblock {{ width: 920px; padding: 60px 56px; border-radius: 26px; {qblock} font-family: var(--fh);
                 font-weight: var(--wh); line-height: 1.02; text-align: center; }}
      .qblock .ln, .sval .ln {{ display: block; }}
      .endc .ln {{ display: block; }} .endc {{ line-height: 1.08; }} .nb {{ white-space: nowrap; }}
      .cap {{ position: absolute; left: 70px; right: 70px; top: {cap_top}px; transform: translateY(-50%); text-align: {talign}; font-family: var(--fb);
              font-weight: var(--wb); font-size: 60px; line-height: 1.14; color: var(--ink); {"text-transform: uppercase;" if look["caption_case"] == "upper" else ""} }}
      .cap .w {{ display: inline-block; margin: 0 .13em; position: relative; }} .cap .k {{ color: var(--accent); }}
      .cap .ul {{ position: absolute; left: 0; right: 0; bottom: -.05em; height: .13em; border-radius: .07em; background: var(--accent); }}
      .cap .kk {{ display: inline-grid; }} .cap .kk > span {{ grid-area: 1 / 1; }}
      .cap .b0 {{ color: var(--muted); }} .cap .b1 {{ color: var(--ink); }} .cap .b1.k {{ color: var(--accent); }}
      .cap .block {{ display: inline-block; padding: 16px 30px 20px; border-radius: 16px; background: var(--ink); color: var(--bg); }}
      .cap .block .k {{ {block_key} }}
"""


def build_project(run_dir: Path, sid: str, plan: dict, art: dict, words: list[dict], audio: Path, duration: float,
                  photos: dict[str, Path] | None = None) -> Path:
    from pipeline import collage

    look = plan["look"]
    kinds = {a["id"]: a["kind"] for a in plan["art"]} | {k: "photo" for k in photos or {} if k == "speaker" or k.startswith("shot")}
    proj = house_dir(run_dir, sid) / (f"project_{_FRAME.get()}" if is_fitted() else "project")
    if proj.exists():  # empty it, but keep the folder (Windows locks a folder a shell or preview is sitting in)
        for child in proj.iterdir():
            shutil.rmtree(child, ignore_errors=True) if child.is_dir() else child.unlink(missing_ok=True)
    (proj / "compositions").mkdir(parents=True, exist_ok=True)
    (proj / "assets" / "vendor").mkdir(parents=True, exist_ok=True)
    shutil.copy2(collage.GSAP, proj / "assets" / "vendor" / "gsap.min.js")
    for fam in dict.fromkeys((look["headline_font"], look["body_font"], look["quote_font"])):
        shutil.copytree(ROOT / "assets" / "fonts" / fam, proj / "assets" / "fonts" / fam, dirs_exist_ok=True)
    shutil.copy2(audio, proj / "assets" / "mix.wav")
    pics, dims = {}, {}
    for ref, src in (photos or {}).items():
        (proj / "assets" / "pics").mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, proj / "assets" / "pics" / f"{ref}.png")
        pics[ref] = f"assets/pics/{ref}.png"
        if info := png_info(src):
            dims[ref] = info
    hosts = [f'      <div id="bg" data-composition-id="bg" data-composition-src="compositions/bg.html" data-start="0" data-duration="{duration:.3f}" '
             f'data-track-index="1" data-track-kind="graphics" data-width="{frame_w()}" data-height="{frame_h()}" style="z-index: 2"></div>']  # fmt: skip
    scenes = plan["scenes"]
    seen: set[str] = set()  # main pictures already drawn by an earlier scene
    for k, sc in enumerate(scenes):
        x = f"s{sc['scene']:02d}"
        (proj / "compositions" / f"{x}.html").write_text(_scene_html(sc, x, look, art, kinds, words, k == len(scenes) - 1, pics, dims, set(seen)),
                                                         encoding="utf-8")  # fmt: skip
        if sc.get("art"):
            seen.add(sc["art"])
        end = min(duration, sc["end"])
        hosts.append(f'      <div id="{x}" data-composition-id="{x}" data-composition-src="compositions/{x}.html" data-start="{sc["start"]:.3f}" '
                     f'data-duration="{end - sc["start"]:.3f}" data-track-index="{2 + k % 2}" data-track-kind="graphics" data-width="{frame_w()}" data-height="{frame_h()}" '
                     f'style="z-index: {10 + k}"></div>')  # fmt: skip
    (proj / "compositions" / "bg.html").write_text(_bg_html(plan, art, duration, pics, dims), encoding="utf-8")
    who = {"name": look.get("speaker"), "role": look.get("speaker_role"), "src": pics["speaker"]} if "speaker" in pics and look.get("speaker") else None
    (proj / "compositions" / "captions.html").write_text(_captions_html(plan, words, who, duration), encoding="utf-8")
    index = f"""<!doctype html>
<!-- Motion explainer (pipeline/house.py): look '{H.escape(look["name"])}', built from {house_dir(run_dir, sid).relative_to(run_dir).as_posix()}/plan.json -->
<html lang="en"{"" if is_fitted() else ' data-resolution="portrait"'}>
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width={frame_w()}, height={frame_h()}" />
    <title>{H.escape(look["name"])}</title>
    <script src="assets/vendor/gsap.min.js"></script>
    <style>
{root_css(look)}    </style>
  </head>
  <body>
    <div id="root" data-composition-id="main" data-start="0" data-duration="{duration:.3f}" data-fps="{FPS}" data-width="{frame_w()}" data-height="{frame_h()}">
{chr(10).join(hosts)}
      <div id="captions" data-composition-id="captions" data-composition-src="compositions/captions.html" data-start="0" data-duration="{duration:.3f}" data-track-index="5" data-track-kind="captions" data-width="{frame_w()}" data-height="{frame_h()}" style="z-index: 800"></div>
      <div id="tex" data-layout-ignore></div>
      <audio id="mix" class="clip" src="assets/mix.wav" data-start="0" data-duration="{duration:.3f}" data-track-index="6" data-volume="1"></audio>
    </div>
    <script>
      const tl = gsap.timeline({{ paused: true }});
      window.__timelines["main"] = tl;
      tl.seek(0);
    </script>
  </body>
</html>
"""
    (proj / "index.html").write_text(index, encoding="utf-8")
    return proj


# --- sound --------------------------------------------------------------------------------------------------------


def _ff(args: list[str]) -> None:
    from pipeline.tools import find_exe

    r = subprocess.run([find_exe("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {r.stderr.strip()[-400:]}")


def score_args(kind: str, d: float) -> list[str]:
    """ffmpeg inputs + filter for a synthesised music bed (no samples, no outside service)."""
    tail = f"afade=t=in:d=0.8,afade=t=out:st={max(0, d - 1.8):.2f}:d=1.7"
    if kind == "pulse":
        return ["-f", "lavfi", "-i", f"sine=f=55:d={d}", "-f", "lavfi", "-i", f"sine=f=82.41:d={d}", "-f", "lavfi", "-i", f"anoisesrc=d={d}:c=brown:a=0.12:seed=3",
                "-filter_complex", f"[0][1][2]amix=inputs=3:normalize=0,tremolo=f=1.6:d=0.7,lowpass=f=520,{tail},volume=1.4"]  # fmt: skip
    if kind == "pad":
        tones = (110.0, 130.81, 164.81, 220.0)
        args = []
        for f in tones:
            args += ["-f", "lavfi", "-i", f"sine=f={f}:d={d}"]
        mix = "".join(f"[{k}]" for k in range(len(tones)))
        return args + ["-filter_complex", f"{mix}amix=inputs={len(tones)}:normalize=0,tremolo=f=0.18:d=0.4,lowpass=f=1100,aecho=0.8:0.6:180:0.3,{tail},volume=0.8"]
    if kind == "tick":
        return ["-f", "lavfi", "-i", f"aevalsrc=exprs='0.6*sin(2*PI*1900*t)*exp(-120*mod(t,0.5))':d={d}:s=48000",
                "-f", "lavfi", "-i", f"sine=f=49:d={d}",
                "-filter_complex", f"[1]volume=0.6[h];[0][h]amix=inputs=2:normalize=0,lowpass=f=5000,{tail}"]  # fmt: skip
    if kind == "drone":
        return ["-f", "lavfi", "-i", f"sine=f=41.2:d={d}", "-f", "lavfi", "-i", f"anoisesrc=d={d}:c=brown:a=0.18:seed=4",
                "-filter_complex", f"[0][1]amix=inputs=2:normalize=0,lowpass=f=300,tremolo=f=0.12:d=0.5,{tail},volume=1.6"]  # fmt: skip
    raise ValueError(kind)


SFX = {
    "whoosh": ["-f", "lavfi", "-i", "anoisesrc=d=0.5:c=pink:a=0.7:seed=5", "-af",
               "highpass=f=450,lowpass=f=4500,afade=t=in:d=0.26:curve=exp,afade=t=out:st=0.26:d=0.24:curve=exp"],
    "impact": ["-f", "lavfi", "-i", "sine=f=46:d=0.9", "-f", "lavfi", "-i", "anoisesrc=d=0.09:c=brown:a=0.9:seed=9", "-filter_complex",
               "[0]afade=t=out:st=0.03:d=0.85:curve=exp,volume=2.2[b];[1]lowpass=f=1400,afade=t=out:st=0.01:d=0.08[c];[b][c]amix=inputs=2:normalize=0"],
    "pop": ["-f", "lavfi", "-i", "sine=f=880:d=0.14", "-af", "afade=t=in:d=0.005,afade=t=out:st=0.01:d=0.13:curve=exp,volume=0.8"],
    "tick": ["-f", "lavfi", "-i", "sine=f=2300:d=0.04", "-af", "afade=t=out:st=0.002:d=0.038:curve=exp,volume=0.7"],
}  # fmt: skip
SFX_GAIN = {"whoosh": "-9dB", "impact": "-6dB", "pop": "-10dB", "tick": "-12dB"}


def outro_voice(cfg, log) -> Path | None:
    """house.outro_line spoken by the channel voice (pipeline/tts.py: the same engine and settings as stage 06), trimmed
    and mastered -> assets/brand/voice/outro-<key>.wav. Made once per wording/voice, then reused by every short."""
    from pipeline import tts
    from pipeline.gpu import require_vram, run_worker

    vc = cfg.voice
    key = _sha(cfg.house.outro_line, *[str(x) for x in tts.voice_signature(cfg)])[:10]
    d = ROOT / "assets" / "brand" / "voice"
    out = d / f"outro-{key}.wav"
    with GPU_LOCK:
        return _outro_voice(cfg, log, out, d, key)


def _outro_voice(cfg, log, out: Path, d: Path, key: str) -> Path | None:
    from pipeline import tts
    from pipeline.gpu import require_vram, run_worker

    vc = cfg.voice
    if not out.exists():
        d.mkdir(parents=True, exist_ok=True)
        raw = d / f"outro-{key}.raw.wav"
        require_vram(cfg.gpus.voice, vc.min_free_vram_gb, stage="house outro voice", log=log)
        log.info("house outro: speaking %r with %s (GPU %d)", cfg.house.outro_line, tts.voice_name(cfg), cfg.gpus.voice)
        tts.synth(cfg, [{"id": "outro", "text": cfg.house.outro_line, "out": str(raw)}], d / "_outro_job.json", runner=run_worker,
                  stage="house outro voice", log=log, timeout_s=600)  # fmt: skip
        trim = "silenceremove=start_periods=1:start_threshold=-45dB,areverse,silenceremove=start_periods=1:start_threshold=-45dB,areverse"
        _ff(["-i", str(raw), "-af", f"{trim},loudnorm=I={vc.loudness_lufs}:TP=-1.5:LRA=11,aresample=48000", "-ac", "1", "-c:a", "pcm_s16le", str(out)])
        raw.unlink(missing_ok=True)
    return out if out.exists() else None


def wav_seconds(p: Path) -> float:
    import wave

    with wave.open(str(p), "rb") as w:
        return w.getnframes() / float(w.getframerate())


def make_sound(work: Path, voice: Path, plan: dict, duration: float, out: Path) -> Path:
    """The look's music bed ducked under the voice, plus its SFX hits, padded to the full length. The voice arrives already
    mastered (stage 06: -16 LUFS, one linear gain), so the mix only gets a peak limiter: no second loudness pass, which
    would re-adjust the gain over time and make the voice pump."""
    work.mkdir(parents=True, exist_ok=True)
    kind = plan["look"]["score"]
    files = {}
    for name, args in SFX.items():
        files[name] = work / f"{name}.wav"
        _ff([*args, "-ac", "2", "-ar", "48000", str(files[name])])
    pad = f",apad=whole_dur={duration:.3f}"  # the voice padded to the full length: the score plays on and fades out in the ending
    args, parts, labels = ["-i", str(voice)], [f"[0:a]aresample=48000,aformat=channel_layouts=stereo{pad},asplit=2[v][sc]"], ["[v]"]
    idx = 1
    o = (plan.get("look") or {}).get("outro") or {}
    if o.get("voice"):  # the closing scene's spoken line, placed on its time, mixed into the voice track
        ms = int(o["voice_at"] * 1000)
        args += ["-i", str(o["voice"])]
        parts[0] = (f"[0:a]aresample=48000,aformat=channel_layouts=stereo{pad}[n];[1:a]aresample=48000,aformat=channel_layouts=stereo,"
                    f"adelay={ms}|{ms}[o];[n][o]amix=inputs=2:duration=first:normalize=0,asplit=2[v][sc]")  # fmt: skip
        idx = 2
    if kind != "none":
        score = work / f"score-{kind}.wav"
        _ff([*score_args(kind, duration + 0.2), "-ac", "2", "-ar", "48000", str(score)])
        args += ["-i", str(score)]
        parts += [f"[{idx}:a]volume=-20dB[m]", "[m][sc]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=420[md]"]
        labels.append("[md]")
        idx += 1
    else:
        parts[0] = parts[0].replace(",asplit=2[v][sc]", "[v]")
    hits = [(e["t"], e["kind"]) for sc in plan["scenes"] for e in sc.get("sfx", [])]
    for k, (t, name) in enumerate(hits):
        args += ["-i", str(files[name])]
        ms = int(max(0.0, t) * 1000)
        parts.append(f"[{idx}:a]adelay={ms}|{ms},volume={SFX_GAIN[name]}[x{k}]")
        labels.append(f"[x{k}]")
        idx += 1
    parts.append("".join(labels) + f"amix=inputs={len(labels)}:duration=first:normalize=0,alimiter=limit=0.84:attack=5:release=60:level=false,aresample=48000,apad[out]")
    _ff([*args, "-filter_complex", ";".join(parts), "-map", "[out]", "-t", f"{duration:.3f}", "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", str(out)])
    return out


TEXT_KEYS = ("headline_font", "body_font", "quote_font", "captions", "caption_case")


def apply_overrides(run_dir: Path, sid: str, plan: dict, text_like: str | None = None) -> dict:
    """The owner's lasting changes to a short's designed look, kept in house/<sid>/overrides.json (the cached design
    stays as Claude made it). `text_like` copies another short's text style (fonts + caption style + case) once."""
    hd = house_dir(run_dir, sid)
    o_path = hd / "overrides.json"
    over = json.loads(o_path.read_text(encoding="utf-8")) if o_path.exists() else {}
    if text_like:
        src = json.loads((house_dir(run_dir, text_like) / "plan.json").read_text(encoding="utf-8"))["look"]
        over.setdefault("look", {}).update({k: src[k] for k in TEXT_KEYS})
        over["text_from"] = text_like
        o_path.write_text(json.dumps(over, indent=1), encoding="utf-8")
    if over.get("look") or over.get("art_colors"):
        plan = json.loads(json.dumps(plan))
        plan["look"].update(over.get("look") or {})
        if over.get("art_colors"):
            plan["look"]["art_colors"] = over["art_colors"]
    return apply_text_edits(plan, over)


def _field(obj, path: str):
    """(container, key) of a dotted path like 'items.1.label' inside a scene; None when it is not there."""
    parts = path.split(".")
    for part in parts[:-1]:
        obj = obj[int(part)] if isinstance(obj, list) and part.isdigit() and int(part) < len(obj) else obj.get(part) if isinstance(obj, dict) else None
        if obj is None:
            return None
    last = parts[-1]
    if isinstance(obj, list):
        return (obj, int(last)) if last.isdigit() and int(last) < len(obj) else None
    return (obj, last) if isinstance(obj, dict) else None


def apply_text_edits(plan: dict, over: dict) -> dict:
    """The supervisor's edits from the Videos editor (pipeline/video_edit.py, kept in overrides.json): `texts`
    {scene: {path: text}} replace on-screen words, `captions` {scene: [chunk, ...]} the shown caption words (the spoken
    words still time them), `art_desc` {art id: description} a picture to draw again. A copy; the design is untouched."""
    texts, caps, desc = over.get("texts") or {}, over.get("captions") or {}, over.get("art_desc") or {}
    if not (texts or caps or desc):
        return plan
    plan = json.loads(json.dumps(plan))
    by_n = {str(sc["scene"]): sc for sc in plan["scenes"]}
    for n, fields in texts.items():
        sc = by_n.get(str(n))
        for path, val in (fields or {}).items() if sc else ():
            spot = _field(sc, path)
            if spot is None:
                continue
            box, key = spot
            if path == "value":  # a big number
                try:
                    box[key] = float(str(val).replace(",", ""))
                except ValueError:
                    pass
            else:
                box[key] = str(val)
        if sc and sc.get("accent") and not any(sc["accent"] in (sc.get(f) or "") for f in ("text", "swap_text")):
            sc["accent"] = None  # the highlighted word is no longer in the text
    for n, chunks in caps.items():
        if str(n) in by_n:
            by_n[str(n)]["captions_show"] = [str(c or "") for c in chunks]
    for a in plan["art"]:
        if a["id"] in desc:
            a["description"] = str(desc[a["id"]])
    return plan


def claude_cost(calls: list) -> dict:
    """Claude calls of one short, grouped: {plan|art: {calls, usd, output_tokens}} (usd = what Claude reports at API prices)."""
    out = {g: {"calls": 0, "usd": 0.0, "output_tokens": 0} for g in ("plan", "art", "briefs")}
    for r in calls:
        g = out["art" if r.prompt_file == ART_PROMPT else "briefs" if r.prompt_file in (PICTURE_PROMPT, REVIEW_PROMPT, PICK_PROMPT) else "plan"]
        g["calls"] += 1
        g["usd"] = round(g["usd"] + (r.cost_usd or 0.0), 4)
        g["output_tokens"] += int((r.usage or {}).get("output_tokens") or 0)
    return out


# --- one call -------------------------------------------------------------------------------------------------------


def project_shots(run_dir: Path) -> dict[str, Path]:
    """A LinkedIn project short's own pictures (sources/*.png|jpg|webp) as art ids shot1, shot2, ...; {} for a video."""
    from pipeline import project

    return {f"shot{i + 1}": f for i, f in enumerate(project.images(run_dir)[:MAX_SHOTS])} if project.is_project_dir(run_dir) else {}


def shot_about(f: Path) -> str:
    """What Claude knows about one of the owner's pictures: its file name in words ("crm-dashboard_v2.png" -> "crm dashboard v2")."""
    return re.sub(r"[_\-.]+", " ", f.stem).strip() or "a picture of the project"


def make(cfg, run_dir: Path, sid: str, log, render: bool = True, bias: str = "", redesign: bool = False, pictures: str = "claude",
         text_like: str | None = None, keep: bool = False, check: bool = True, frames: tuple[str, ...] = ()) -> dict:
    """design (cached) -> art (cached) -> sound -> HyperFrames project -> check -> render. Returns paths and timings.
    keep=True (the app's colour edits): the saved design and the exact picture files of the last render, recoloured;
    never calls Claude or the GPU, even when prompts or settings changed since the short was made.
    frames: other frames ('4x5', '1x1', '16x9') to build too, each into house/<sid>/project_<frame> (info['frames'])."""
    import os

    from pipeline.doctor import hyperframes_bin

    t0 = t_start = time.monotonic()
    hd = house_dir(run_dir, sid)
    calls: list = []
    token = llm.call_log.set(calls)  # every Claude call of this short, with what it would cost at API prices
    steps: dict[str, float] = {}  # seconds per step, saved to timing.json

    def lap(name: str, since: float) -> float:
        now = time.monotonic()
        steps[name] = round(now - since, 1)
        return now

    if pictures == "qwen" and cfg.house.qwen_style == "drawing":
        pictures = "qwen-drawing"  # every drawing but the maps by Qwen, from Claude's briefs
    from pipeline import project

    speaker = None
    shots = project_shots(run_dir)  # a LinkedIn project short: the owner's screenshots instead of a guest's photo
    if getattr(cfg.house, "speaker_photo", False) and not project.is_project_dir(run_dir):  # the guest's real photo: a frame of the episode's video
        from pipeline.speaker import make_speaker

        try:
            speaker = make_speaker(cfg, run_dir, sid, log)
        except Exception as e:  # noqa: BLE001  (a missing photo must never stop the short)
            log.warning("speaker photo skipped: %s: %s", type(e).__name__, str(e)[:200])
        t0 = lap("speaker photo (video frames + Claude pick)", t0)
    side: dict = {}  # pictures made next to the drawings (non-keep path)
    if keep:
        from pipeline.house_edit import picture_file

        plan = designed = json.loads((hd / "plan.json").read_text(encoding="utf-8"))
        wj = json.loads((run_dir / "audio" / f"{sid}.words.json").read_text(encoding="utf-8"))
        words, duration = wj["words"], float(wj["duration_s"])
        art, kept = {}, {}
        for a in plan["art"]:
            _, f = picture_file(hd, a)
            if f is None:
                raise RuntimeError(f"picture '{a['id']}' has no file yet: make the short once before re-rendering it")
            if f.suffix == ".svg":
                art[a["id"]] = f.read_text(encoding="utf-8")
            else:
                kept[a["id"]] = f
        o_path = hd / "overrides.json"
        redraw = (json.loads(o_path.read_text(encoding="utf-8")) if o_path.exists() else {}).get("art_desc") or {}
        redraw = {k: v for k, v in redraw.items() if any(a["id"] == k for a in plan["art"])}
        if redraw:  # OWNER 2026-12-04: the supervisor's "draw this picture again" (video_edit): Claude, cached by description
            plan = designed = apply_text_edits(plan, {"art_desc": redraw})
            drawn = draw_art(cfg, run_dir, sid, {"look": plan["look"], "art": [a for a in plan["art"] if a["id"] in redraw]}, log)
            for k in redraw:
                kept.pop(k, None)
                art[k] = drawn[k]
        t_plan = t_draw = lap("saved design + pictures", t0)
        llm.call_log.reset(token)
    else:
        kept = None
        try:
            choice = design_choice(run_dir, sid)  # the owner's pick in the app: another short's look and/or a few words
            hint = "; ".join(x for x in (bias, choice.get("hint", "").strip()) if x)
            fmt = choice.get("format") or getattr(cfg.house, "format", "explainer")
            if project.is_lesson(run_dir):  # a doodle lesson is always drawn cards, never full-screen paintings
                fmt = "explainer"
            plan = design(cfg, run_dir, sid, log, bias=hint, redesign=redesign, pictures=pictures, speaker=speaker, look=choice.get("look"),
                          fmt=fmt, shots={k: project.picture_notes(run_dir).get(f.name) or shot_about(f) for k, f in shots.items()})  # fmt: skip
            designed = plan  # the pictures are always made in the designed colours; the owner's colour edits recolour them
            t_plan = lap("design (Claude)", t0)
            wj = json.loads((run_dir / "audio" / f"{sid}.words.json").read_text(encoding="utf-8"))
            words, duration = wj["words"], float(wj["duration_s"])
            photo_ids = qwen_ids(plan, pictures)
            tall_ids = {a["id"] for a in plan["art"] if a["kind"] == "tall"}  # full-screen paintings: always Qwen
            side: dict = {}

            def pictures_side() -> None:  # briefs (Claude) -> Qwen (GPU, one short at a time) -> Claude redraws any Qwen failure
                if tall_ids:
                    with GPU_LOCK:
                        t = time.monotonic()
                        side["tall"] = make_tall(cfg, run_dir, sid, plan, log)
                        side["qwen_tall"] = time.monotonic() - t
                if not (pictures in ("qwen-drawing", "mixed") and photo_ids):
                    return
                t = time.monotonic()
                briefs = picture_briefs(cfg, run_dir, sid, plan, log, photo_ids)
                side["briefs"] = time.monotonic() - t
                charts = [k for k, b in briefs.items() if chart_like(b.get("picture"))]  # a chart: Claude's, never Qwen's
                with GPU_LOCK:
                    t = time.monotonic()
                    made_q = make_drawings(cfg, run_dir, sid, plan, log, set(photo_ids) - set(charts)) if set(photo_ids) - set(charts) else {}
                    side["qwen"] = time.monotonic() - t
                if charts:
                    log.info("house drawings: %s %s a chart: Claude draws it", ", ".join(charts), "are" if len(charts) > 1 else "is")
                failed = [k for k, f in made_q.items() if drawing_check(Path(f)).get("bad")]
                if failed:  # a picture Qwen failed twice: Claude draws it now, while the other drawings are still coming
                    log.info("house drawings: Qwen failed twice on %s: Claude draws %s instead", ", ".join(failed), "them" if len(failed) > 1 else "it")
                failed += charts
                if failed:
                    side["fixed"] = draw_art(cfg, run_dir, sid, plan, log, skip={a["id"] for a in plan["art"]} - set(failed))
                side["made"] = {k: f for k, f in made_q.items() if k not in failed}

            both = (pictures in ("qwen-drawing", "mixed") and photo_ids) or tall_ids
            with ThreadPoolExecutor(max_workers=2) as ex:
                fa = ex.submit(contextvars.copy_context().run, draw_art, cfg, run_dir, sid, plan, log, set(photo_ids) | tall_ids)
                fb = ex.submit(contextvars.copy_context().run, pictures_side) if both else None
                art = fa.result()
                if fb:
                    fb.result()
            art.update(side.get("fixed") or {})
            t_draw = lap("drawings (Claude) + pictures (Qwen) side by side" if both else "drawings (Claude)", t_plan)
            if both:
                steps["  of which picture briefs (Claude)"] = round(side.get("briefs", 0), 1)
                steps["  of which Qwen pictures (GPU)"] = round(side.get("qwen", 0) + side.get("qwen_tall", 0), 1)
        finally:
            llm.call_log.reset(token)
    if cfg.house.fixed_text:  # OWNER 2026-11-18: one text style for every short
        plan = json.loads(json.dumps(plan))
        plan["look"].update({k: getattr(cfg.house, k) for k in TEXT_KEYS})
    plan = apply_overrides(run_dir, sid, plan, text_like)
    shown = hold_reveals(plan)
    sp = run_dir / "scripts.json"
    if sp.exists():  # the header strip (chrome: header) shows the short's title
        shown["title"] = next((x.get("title") for x in json.loads(sp.read_text(encoding="utf-8")).get("scripts", []) if x.get("short_id") == sid), None)
    if keep:
        made = kept
        photos = recolour(designed, plan, made, log)
        t_art = lap("recolour pictures", t_draw)
    elif pictures in ("qwen-drawing", "mixed") and ("made" in side or "tall" in side):  # made above, next to the drawings
        made = {**side.get("made", {}), **side.get("tall", {})}
        photos = recolour(designed, plan, made, log)  # full-screen paintings are not palette-snapped: they pass through
        t_art = lap("recolour pictures", t_draw)
    elif pictures in ("qwen-drawing", "mixed"):
        token = llm.call_log.set(calls)  # Claude's review of the drawings (when on) counts too
        try:
            made = make_drawings(cfg, run_dir, sid, designed, log, qwen_ids(designed, pictures))
            # a picture Qwen failed twice (wrong or grainy backdrop even after a second seed) is drawn by Claude instead,
            # as a clean vector drawing like the short's other drawings (code decision, no review)
            failed = [k for k, f in made.items() if drawing_check(Path(f)).get("bad")]
            if failed:
                log.info("house drawings: Qwen failed twice on %s: Claude draws %s instead", ", ".join(failed), "them" if len(failed) > 1 else "it")
                art.update(draw_art(cfg, run_dir, sid, designed, log, skip={a["id"] for a in designed["art"]} - set(failed)))
                made = {k: f for k, f in made.items() if k not in failed}
        finally:
            llm.call_log.reset(token)
        photos = recolour(designed, plan, made, log)
        t_art = lap("pictures (Qwen-Image + cut-out + palette snap)", t_draw)
    else:
        made = photos = make_photos(cfg, run_dir, sid, designed, log) if pictures == "qwen" else {}
        t_art = lap("pictures (Qwen-Image + grade)", t_draw) if pictures == "qwen" else time.monotonic()
    used = {a["id"]: {"by": "qwen", "file": str(made[a["id"]])} if a["id"] in made else {"by": "claude", "file": str(art_file(hd / "art", a, designed["look"]["art_style"], art_engine(cfg, a)))}
            for a in designed["art"]}  # fmt: skip  (the app's colour editor shows these)
    (hd / "pictures.json").write_text(json.dumps(used, indent=1), encoding="utf-8")
    if getattr(cfg.house, "outro", False):  # the ending (OWNER 2026-11-21): the last card lands, then a closing scene of its own
        try:
            ov = outro_voice(cfg, log)
        except Exception as e:  # noqa: BLE001  (no voice line: the closing scene still shows, silent)
            log.warning("house outro voice skipped: %s: %s", type(e).__name__, str(e)[:200])
            ov = None
        start = round(duration + 0.5, 3)  # half a second for the takeaway to land after the narration's tail
        voice_at = round(start + 0.45, 3)
        end = round(voice_at + (wav_seconds(ov) if ov else 2.0) + 1.4, 3)
        last = shown["scenes"][-1]
        last["end"] = start
        last["sfx"] = [*last.get("sfx", []), {"t": max(last["start"], round(duration - 0.55, 3)), "kind": "impact"}]
        shown["outro_at"] = start
        shown["look"]["outro"] = {"text": cfg.house.outro_text, "logo": str(ROOT / cfg.house.outro_logo), "logo_dark": str(ROOT / cfg.house.outro_logo_dark),
                                  "voice": str(ov) if ov else None, "voice_at": voice_at, "line": cfg.house.outro_line}  # fmt: skip
        shown["scenes"].append({"scene": len(shown["scenes"]) + 1, "start": start, "end": end, "device": "outro", "captions": [],
                                "sfx": [{"t": round(start + 0.05, 3), "kind": "whoosh"}]})  # fmt: skip
        duration = end
    if shots:  # the owner's own pictures, never recoloured
        photos = {**photos, **shots}
    lesson = project.is_lesson(run_dir)
    if lesson and not project.is_news(run_dir):  # a news short animates like the other shorts (not self-drawing doodles)
        shown["look"]["lesson"] = True  # self-drawing doodles: outlines then fills, no empty boxes, no redraws (Ctx, reveal)
    if project.is_project_dir(run_dir) and not lesson:
        shown["look"]["walkthrough"] = True  # LinkedIn build walkthrough: items pop in whole (Ctx.slot)
    if speaker:  # a real photo, never recoloured: it goes to the project as it is
        photos = {**photos, "speaker": Path(speaker["file"])}
        shown["look"]["speaker"] = speaker["name"]
        shown["look"]["speaker_role"] = speaker.get("role")
    cost = claude_cost(calls)
    if calls:
        (hd / "cost.json").write_text(json.dumps(cost, indent=1), encoding="utf-8")
    mix = make_sound(hd / "sound", run_dir / "audio" / f"{sid}.wav", shown, duration, hd / "sound" / "mix.wav")
    t_snd = lap("sound (ffmpeg)", t_art)
    proj = build_project(run_dir, sid, shown, art, words, mix, duration, photos)
    proj45 = None
    if project.is_project_dir(run_dir) and not lesson and plan["look"].get("format") != "fullscreen":  # LinkedIn: also the 4:5 feed version
        tok = _FRAME.set("4x5")
        try:
            proj45 = build_project(run_dir, sid, shown, art, words, mix, duration, photos)
        finally:
            _FRAME.reset(tok)
    extra = {}  # OWNER 2026-12-23: the same short in other aspect ratios (pipeline/aspect.py)
    for fr in frames:
        if fr == "4x5" and proj45:
            extra[fr] = proj45
        elif fr in FIT and plan["look"].get("format") != "fullscreen":
            tok = _FRAME.set(fr)
            try:
                extra[fr] = build_project(run_dir, sid, shown, art, words, mix, duration, photos)
            finally:
                _FRAME.reset(tok)
    t_bld = lap("build project" + (" (9:16 + 4:5)" if proj45 else "") + "".join(f" + {f}" for f in extra if f != "4x5"), t_snd)
    env = {**os.environ, "CI": "1"}
    chk = None
    if check:  # stage 07 (video.template: house) runs its own check
        chk = subprocess.run([hyperframes_bin(), "check", str(proj), "--json"], capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
        lap("check (HyperFrames)", t_bld)
        (hd / "check.json").write_text(chk.stdout, encoding="utf-8")
    look = plan["look"]
    info = {"look": f"{look['name']} ({look['art_style']} art, {look['motion']} motion, {look['transition']} cuts, {look['captions']} captions, "
                    f"{look['background']} background, {look['score']} score)",  # fmt: skip
            "devices": " ".join(sc["device"] for sc in plan["scenes"]), "project": str(proj), "project_4x5": str(proj45) if proj45 else None, "frames": {k: str(v) for k, v in extra.items()},
            "design_s": round(t_plan - t0, 1), "art_s": round(t_art - t_plan, 1), "duration": duration,
            "pictures": f"{len(photos)} Qwen-Image {'render' if pictures == 'qwen' else 'picture'}(s) + {len(art)} Claude drawing(s)"
                        if photos else f"{len(art)} Claude drawing(s)",
            "claude": "cached (no calls)" if not calls else f"{cost['plan']['calls']} plan call(s) ${cost['plan']['usd']:.2f} + "
                      f"{cost['art']['calls']} drawing call(s) ${cost['art']['usd']:.2f} + {cost['briefs']['calls']} picture-brief call(s) "
                      f"${cost['briefs']['usd']:.2f} at API prices (Team plan: counts against its usage, not billed per call)"}  # fmt: skip
    try:
        info["check_ok"] = json.loads(chk.stdout).get("ok") if chk else None
    except ValueError:
        info["check_ok"] = None
    if render:
        mp4 = hd / f"{sid}_house.mp4"
        t1 = time.monotonic()
        r = subprocess.run([hyperframes_bin(), "render", "--quality", "delivery", "--fps", str(FPS), "--output", str(mp4)], cwd=str(proj),
                           capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)  # fmt: skip
        if r.returncode != 0 or not mp4.exists():
            raise RuntimeError(f"render failed: {(r.stdout + r.stderr)[-800:]}")
        info |= {"mp4": str(mp4), "render_s": round(time.monotonic() - t1, 1)}
        steps["render (HyperFrames)"] = info["render_s"]
    info["total_s"] = steps["TOTAL"] = round(time.monotonic() - t_start, 1)
    (hd / "timing.json").write_text(json.dumps(steps, indent=1), encoding="utf-8")
    info["timing"] = " | ".join(f"{k} {v:.0f}s" for k, v in steps.items())
    return info
