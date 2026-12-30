"""3D stage plan (studio motion "stage3d", OWNER 2026-12-28: "make it dynamic"): Claude's per-word motion plan for one
short, rendered by the general three.js engine (compositions/templates/stage3d/engine3d.js). Nothing in the engine is
written for a topic: the hero, the sections, every object and every action come from this plan. Word numbers refer to
the numbered word list in the prompt (the voice's real word timings)."""

from __future__ import annotations

from typing import Literal

from pydantic import field_validator, Field

from pipeline.schemas.common import Strict

ICONS = ("key", "lock", "unlock", "chip", "laptop", "phone", "cloud", "server", "file", "folder", "copy", "shield", "warning",
         "check", "cross", "user", "users", "terminal", "signature", "backup", "eye", "bolt", "link", "search", "clock", "star",
         "enter", "pages", "plan", "upload", "download", "database", "code", "mail", "money", "chart", "gear", "question")
KINDS = ("key", "chip", "padlock", "file", "cloud", "server", "shield", "tile", "card", "list", "terminal", "counter", "stamp", "orb",
         "shape", "picture", "logo", "window")
PANELS = ("card", "list", "terminal")  # wide slabs with text
# OWNER 2026-12-29 ("all the design boxes ... look the same ... we have to be dynamic"; chose logos + real screens and all
# three object kinds): objects made FOR this short: shape = a 3D object extruded from Claude's own outline drawing,
# picture = a Qwen-Image painting in the world's style, logo = the real product mark (Simple Icons), window = a real
# screenshot of the product's public page
UNIQUE = ("shape", "picture", "logo", "window")
LAYOUTS = ("stage", "ring", "conveyor", "stack", "wall", "path", "split")
SLOTS = ("center", "left", "right", "upper_left", "upper_right", "lower_left", "lower_right", "front")
ACTIONS = ("pulse", "fly_into", "launch_from", "move_to", "copies", "bounce", "lock", "unlock", "crack", "glow", "mark",
           "type", "next_item", "count", "connect", "shake", "press")
SCREENS = ("blank", "prompt", "terminal", "dialog", "list", "icon", "alert", "progress", "done", "shot")

Icon = Literal["key", "lock", "unlock", "chip", "laptop", "phone", "cloud", "server", "file", "folder", "copy", "shield", "warning",
               "check", "cross", "user", "users", "terminal", "signature", "backup", "eye", "bolt", "link", "search", "clock", "star",
               "enter", "pages", "plan", "upload", "download", "database", "code", "mail", "money", "chart", "gear", "question"]  # fmt: skip


class Section(Strict):
    title: str = Field(description="1-2 words, at most 16 characters: the section's name on its tile")
    icon: Icon
    word: int = Field(description="Number of the word where this section starts (its tile rises in on this word)")
    layout: Literal["stage", "ring", "conveyor", "stack", "wall", "path", "split"] = Field(
        default="stage", description="How this section's objects are arranged in space (see LAYOUTS in the prompt)")


class Obj(Strict):
    id: str = Field(description="Short unique id, lowercase, e.g. 'keyfile'")
    kind: Literal["key", "chip", "padlock", "file", "cloud", "server", "shield", "tile", "card", "list", "terminal", "counter", "stamp", "orb",
                  "shape", "picture", "logo", "window"]  # fmt: skip
    slot: Literal["center", "left", "right", "upper_left", "upper_right", "lower_left", "lower_right", "front"]
    enter: int = Field(description="Word number where it appears")
    leave: int | None = Field(default=None, description="Word number where it leaves; null = at the end of its section")
    label: str = Field(default="", description="At most 22 characters: the name under a 3D object / the header of a panel / a tile's name")
    icon: Icon | None = Field(default=None, description="tile, card, shield, file, counter: the picture on it")
    text: str = Field(default="", description="card: one short line (<= 40 chars); stamp: 1-3 words; counter: unit word")
    items: list[str] = Field(default_factory=list, description="list: 2-5 rows of <= 24 chars, revealed one by one with next_item")
    tone: Literal["section", "accent", "danger", "safe", "neutral"] = "section"
    draw: str = Field(default="", description="shape: the object to build in 3D, concretely (<= 80 chars), e.g. 'a paper receipt with a torn bottom edge'")
    paint: str = Field(default="", description="picture: one sentence for Qwen-Image: the thing or scene to paint (no text, no people)")
    brand: str = Field(default="", description="logo: the product's name as written by its maker, e.g. 'GitHub' (only products the script names)")
    url: str = Field(default="", description="window: the product's own public https page to show as a real screenshot")


class Beat(Strict):
    word: int = Field(description="Word number the action lands on")
    do: Literal["pulse", "fly_into", "launch_from", "move_to", "copies", "bounce", "lock", "unlock", "crack", "glow", "mark",
                "type", "next_item", "count", "connect", "shake", "press"]  # fmt: skip
    obj: str = Field(default="", description="Id of the object that acts ('hero' for the laptop; empty for press)")
    target: str = Field(default="", description="fly_into/launch_from/bounce/connect: an object id, 'screen' or 'hero'; move_to: a slot name")
    text: str = Field(default="", description="type: the line typed (<= 34 chars); mark: 'check', 'cross' or 1 word; press: a key ('enter', 'space', 'y') or a short word typed on the keyboard")
    value: int | None = Field(default=None, description="count: the number to count to; copies: how many copies (2-6)")


class Screen(Strict):
    word: int = Field(description="Word number where the laptop screen changes to this")
    show: Literal["blank", "prompt", "terminal", "dialog", "list", "icon", "alert", "progress", "done", "shot"]
    text: str = Field(default="", description="<= 30 characters")
    url: str = Field(default="", description="shot: the product's own public https page, shown on the screen as a real screenshot")
    items: list[str] = Field(default_factory=list, description="terminal: lines (<= 28 chars, typed one by one); list: rows")
    icon: Icon | None = None


class Sound(Strict):
    word: int = Field(description="Word number the sound lands on")
    kind: Literal["click", "type", "success", "fail", "lock"] = Field(
        description="click: a button / plug / switch; type: a short burst of typing; success: a check, an answer arriving; fail: refused, failed; lock: locked / unlocked")
    why: str = Field(description="What the viewer SEES at that moment that would really make this sound (<= 60 characters)")


class HeroMove(Strict):
    word: int = Field(description="Word number where the hero starts to move")
    pose: Literal["left", "right", "top", "stand", "close", "away"] = Field(
        description="left / right: big, on that side, objects on the other; top: up under the captions, objects below; stand: bottom middle; close: fills the "
                    "stage (no object may be on it); away: gone, the objects own the stage")


class Plan3D(Strict):
    hero: Literal["laptop", "phone", "monitor", "server_rack", "none"] = Field(description="The object that stays on the stage the whole time (the world's hero)")
    sections: list[Section] = Field(default_factory=list, description="0-6 sections in order; each gets its own colour and tile")
    objects: list[Obj] = Field(description="Every thing that appears above the hero, at most 24")
    beats: list[Beat] = Field(description="The actions, in word order: something on nearly every spoken word")
    screen: list[Screen] = Field(default_factory=list, description="The hero laptop's screen, in word order (first at word 0)")
    hero_moves: list[HeroMove] = Field(default_factory=list, description="Where the hero is, in word order (first at word 0): it is an actor, never parked")
    sounds: list[Sound] = Field(default_factory=list, description="The few moments that need a sound, in word order: 4-8, never more than 10")
    recap: int | None = Field(default=None, description="Word number where all section tiles line up for the ending, or null")


# ---------------------------------------------------------------- the world (designed per short, OWNER 2026-12-28:
# "every video dynamic, not same"): set, hero, palette, light, material, camera, captions, sound, Qwen backdrops

SETS = ("cyclorama", "grid_void", "pillar_hall", "floating_isles", "water_floor", "slab_canyon", "diorama", "paper_studio")
HEROES = ("laptop", "phone", "monitor", "server_rack", "none")
MATERIALS = ("glossy", "metal", "clay", "glass", "toon")
CAMERAS = ("orbit", "crane", "flythrough", "topdown", "handheld")
CAPTION_FONTS = ("Montserrat", "Space Grotesk", "DM Sans", "Inter", "Fraunces", "Instrument Serif", "Anton", "JetBrains Mono")
HIGHLIGHTS = ("box", "pill", "underline")
SOUND_PACKS = ("soft", "punchy", "digital")


class Palette3D(Strict):
    ground: str = Field(description="#rrggbb: the sky/background colour")
    floor: str = Field(description="#rrggbb: floor / set surfaces")
    accent: str = Field(description="#rrggbb: the short's main colour (saturated)")
    accent2: str = Field(description="#rrggbb: a second colour for contrast moments")
    key_light: str = Field(description="#rrggbb: main light colour")
    rim_light: str = Field(description="#rrggbb: edge light colour")
    text: str = Field(description="#rrggbb: caption text; must read on the ground (contrast >= 4.5)")


class World3D(Strict):
    name: str = Field(description="The world in a few words, e.g. 'cold glass corridor at night'")
    set: Literal["cyclorama", "grid_void", "pillar_hall", "floating_isles", "water_floor", "slab_canyon", "diorama", "paper_studio"]
    hero: Literal["laptop", "phone", "monitor", "server_rack", "none"]
    material: Literal["glossy", "metal", "clay", "glass", "toon"]
    camera: Literal["orbit", "crane", "flythrough", "topdown", "handheld"]
    palette: Palette3D
    fog: float = Field(ge=0, le=1, description="0 = crisp, 1 = thick haze")
    bloom: float = Field(ge=0, le=1, description="glow around bright things")
    caption_font: Literal["Montserrat", "Space Grotesk", "DM Sans", "Inter", "Fraunces"] = Field(
        description="caption typeface: only faces that read at a glance on a moving picture on a phone")
    highlight: Literal["box", "pill", "underline"]

    @field_validator("caption_font", mode="before")
    @classmethod
    def _readable_font(cls, v):  # OWNER 2026-12-29 "the fonts are not readable": mono, condensed and thin faces retired
        return {"JetBrains Mono": "Space Grotesk", "Instrument Serif": "Fraunces", "Anton": "Montserrat"}.get(v, v)

    sound: Literal["soft", "punchy", "digital"]
    music_key: int = Field(ge=0, le=11, description="0 = C ... 11 = B: the background music's key")
    music_minor: bool = True
    tempo: int = Field(ge=70, le=130, description="music beats per minute")
    backdrops: list[str] = Field(min_length=1, max_length=3, description="1-3 Qwen-Image prompts for wide backdrop paintings behind the set (one per act); no text, logos or people")
    texture: str = Field(default="", description="Optional Qwen-Image prompt for a seamless surface texture used on walls / slabs / the table")
    background: Literal["simple", "set"] = Field(default="simple", description="leave as simple: set by the config, not by you")
    objects: Literal["3d", "flat"] = Field(default="3d", description="leave as 3d: set by the config, not by you")
    env: Literal["", "studio", "warm_studio", "soft_window", "neon", "warehouse", "night_office", "dusk", "overcast"] = Field(
        default="", description="the real photographed place whose light the objects reflect (OWNER 2026-12-29 realism); empty = chosen from the set")


# ---------------------------------------------------------------- Claude's outline drawings for `shape` objects


class ShapeLayer(Strict):
    role: Literal["body", "detail", "accent", "dark", "light"] = Field(
        description="body = the main mass (section colour); detail = a raised part in the panel colour; accent = the second colour; dark / light = shading parts")
    depth: float = Field(ge=0.02, le=0.6, description="how thick this layer is, in units of the 100-wide drawing / 100 (body 0.15-0.4, details 0.03-0.1)")
    d: str = Field(description="SVG path data in a 0-100 x 0-100 box (y down), closed shapes only: M L H V C Q A Z commands")


class ShapeDef(Strict):
    id: str = Field(description="The object id this outline is for")
    layers: list[ShapeLayer] = Field(min_length=1, max_length=6, description="First the body silhouette, then raised details on its front")


class Shapes3D(Strict):
    shapes: list[ShapeDef]


class BadShape(Strict):
    id: str
    fix: str = Field(max_length=400, description="what is wrong and how to redraw it")


class ShapeReview(Strict):
    bad: list[BadShape] = Field(default_factory=list)


class Review3D(Strict):
    scores: list[int] = Field(description="One score 1-5 per frame, in order")
    problems: list[str] = Field(default_factory=list, description="Concrete problems seen")
    plan_notes: str = Field(default="", description="Instructions to rewrite the motion plan; empty if nothing to fix")
