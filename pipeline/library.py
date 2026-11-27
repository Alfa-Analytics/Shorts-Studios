"""Asset library (studio S3): neutral cut-outs that every future short can reuse.

assets/library/<consistency_key>/<variant-slug>.png   neutral transparent PNG (no theme treatment)
assets/library/library.json                           one entry per element: key, variant, query, prompt, seed, kind ...

assets/library/embeddings.json                        CLIP ViT-L/14 vectors per file: its query text + its image

Lookup: exact first (same consistency key + variant, or the same normalised query), then by meaning: a new object's
description is compared with every library image and description (CLIP, workers/image/embed.py). Reuse needs a
near-identical description (text cosine >= REUSE_TEXT) and an image that agrees (text->image >= REUSE_IMAGE); measured
on the library, different objects that merely share materials score <= 0.93 text-text, so state changes
("opened" vs "closed") are not reused by accident. Only a key's first (anchor) variant is searched by meaning; the
key's other variants are made from that anchor (img2img) so one object stays the same object across scenes.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from pipeline import PROMPTS_DIR, ROOT

LIB = ROOT / "assets" / "library"
INDEX = LIB / "library.json"


def slug(text: str, n: int = 48) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "base").lower()).strip("-")[:n] or "base"


def _norm_query(q: str) -> str:
    return " ".join(sorted(set(re.findall(r"[a-z]+", q.lower()))))


def load_index() -> list[dict]:
    return json.loads(INDEX.read_text(encoding="utf-8")) if INDEX.exists() else []


REUSE_TEXT = 0.95
REUSE_IMAGE = 0.22
EMB = LIB / "embeddings.json"
_STOP = set("a an the of on in with and or to for at by from its it as is are be very small large big plain unmarked view seen "
            "side top front above below angle three quarter slightly soft even light background backdrop isolated left only".split())  # fmt: skip


def tags(query: str) -> list[str]:
    """Content words of a description: what the object is and what state it is in (for browsing the library)."""
    return sorted({w for w in re.findall(r"[a-z]+", query.lower()) if w not in _STOP and len(w) > 2})


def load_embeddings() -> dict:
    return json.loads(EMB.read_text(encoding="utf-8")) if EMB.exists() else {}


def save_embeddings(d: dict) -> None:
    EMB.parent.mkdir(parents=True, exist_ok=True)
    EMB.write_text(json.dumps(d), encoding="utf-8")


def _dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def best_match(query_vec: list[float], kind: str, emb: dict, exclude_keys: set[str] = frozenset(), style: str | None = None,
               reuse_text: float = REUSE_TEXT) -> tuple[dict | None, float, float]:  # fmt: skip
    """The library entry that means the same thing as a new description -> (entry or None, text cos, image cos)."""
    best, bt, bi = None, 0.0, 0.0
    for e in load_index():
        v = emb.get(e["file"])
        if not v or e.get("kind", "cutout") != kind or e["key"] in exclude_keys or not (LIB / e["file"]).exists() or e.get("rejected"):
            continue
        if style is not None and e.get("style") != style:
            continue
        t, i = _dot(query_vec, v["q"]), _dot(query_vec, v["img"])
        if t > bt:
            best, bt, bi = e, t, i
    if best and bt >= reuse_text and bi >= REUSE_IMAGE:
        return best, bt, bi
    return None, bt, bi


def raw_for(entry: dict) -> Path:
    """The full generated image (before the cut-out) that variants are made from."""
    return LIB / (entry["file"] + ".raw.png")


def vkey(variant: str | None, query: str | None) -> str:
    """A picture's identity in one short: its state AND its description. Two layers may share a consistency key and a
    variant name but describe different pictures; keyed by name alone, the second was silently dropped."""
    import hashlib

    return f"{slug(variant or 'base')}-{hashlib.sha1(_norm_query(query or '').encode()).hexdigest()[:6]}"


def _template(kind: str, model: str, pstyle: str = "2d") -> str:
    if kind == "illustration":
        return "image_illustration.md"
    if kind == "photo":
        return "image_photo_qwen_3d.md" if pstyle == "3d" else "image_photo_qwen.md"
    return "image_cutout_qwen.md" if model == "qwen" else "image_cutout.md"


def style_of(kind: str, model: str = "flux", look: str = "", pstyle: str = "2d") -> str:
    """The picture style a library entry was made with (engine + prompt template + the short's look): a new style never
    reuses old pictures, and a scene rendered in another short's palette is not reused either."""
    import hashlib

    if look:
        return style_of(kind, model, pstyle=pstyle) + "-" + hashlib.sha1(look.encode()).hexdigest()[:8]
    tmpl = (PROMPTS_DIR / _template(kind, model, pstyle)).read_text(encoding="utf-8")
    return model + "-" + hashlib.sha1(re.sub(r"<!--.*?-->", "", tmpl, flags=re.S).encode()).hexdigest()[:10] if model != "flux" else \
        hashlib.sha1(re.sub(r"<!--.*?-->", "", tmpl, flags=re.S).encode()).hexdigest()[:10]


_GREENISH = re.compile(r"\b(green|grass|grassy|lawn|tree|trees|forest|leaf|leaves|felt|jungle|olive|moss|field|meadow|lime|emerald)\b", re.I)


_NO_PHRASE = re.compile(r"(?:,\s*|;\s*|\.\s*|\band\s+|^)(?:with\s+)?(?:no|without)\s+([^,.;]+)", re.I)
_PEOPLE = re.compile(r"\b(people|person|persons|figures?|crews?|soldiers?|sailors?|pilots?|troops|crowds?|men|women|man|woman|workers?|"
                     r"guards?|officials?|someone|commuters?|drivers?|staff|negotiators?|diplomats?|leaders?)\b", re.I)
PHOTO_NEGATIVE = ["text", "letters", "numbers", "caption", "sign", "signage", "logo", "watermark", "flag", "national flag", "banner",
                  "emblem", "insignia", "coat of arms", "face", "portrait", "brand logo", "company logo", "corporate branding",
                  "brand colours", "trademark", "fuel brand", "shop sign", "famous landmark", "monument", "roundel",
                  "aircraft insignia", "uniform patch"]  # fmt: skip  (S5, s02: a real petrol brand on a canopy)


def split_negatives(subject: str) -> tuple[str, list[str]]:
    """'a quiet street at dusk, no people, no flags' -> ('a quiet street at dusk', ['people', 'flags']). Naming a thing in
    the positive prompt makes the image model paint it, even after 'no', so exclusions move to the negative prompt."""
    neg = [m.group(1).strip() for m in _NO_PHRASE.finditer(subject)]
    pos = _NO_PHRASE.sub("", subject).strip(" ,;.")
    return pos, [n for n in neg if n]


_THIRDS = re.compile(r"[,;]?\s*[^,;.]*\b(?:upper|lower|top|bottom|middle)\s+(?:two\s+)?thirds?\b[^,;.]*", re.I)


def wants_people(subject: str) -> bool:
    return bool(_PEOPLE.search(split_negatives(subject)[0]))


def photo_subject(subject: str) -> str:
    """The brief as the image model should read it: no 'no X' phrases (they go negative) and no frame-thirds
    directions (they make the model stack two panels)."""
    return _THIRDS.sub("", split_negatives(subject)[0]).strip(" ,;.")


def photo_negatives(subject: str, pstyle: str = "2d") -> str:
    """The negative prompt for a scene photo: our standing exclusions, the brief's own 'no X' phrases, and people
    unless the brief asks for them (the model adds a lone figure to empty scenes otherwise)."""
    pos, neg = split_negatives(subject)
    extra = [] if _PEOPLE.search(pos) else ["people", "person", "man", "woman", "human figure", "actor", "crowd"]
    extra += ["split screen", "diptych", "two panels", "collage", "frame border", "letterbox"]
    extra += (["photograph", "live action", "film grain", "flat 2D", "cartoon outline"] if pstyle == "3d" else
              ["3D render", "CGI", "photorealistic", "photograph", "film grain"])  # fmt: skip
    return ", ".join(dict.fromkeys(PHOTO_NEGATIVE + extra + neg))


def key_colour(subject: str) -> str:
    """The flat background colour a chroma-keyed engine paints behind the subject: green, or magenta for green subjects."""
    return "magenta" if _GREENISH.search(subject) else "green"


def find(key: str, variant: str | None, query: str, style: str | None = None) -> dict | None:
    """Exact reuse: an entry with the same description (normalised words), preferring the same key. A changed
    description is a different picture; rejected pictures (S5 review) are never reused."""
    nq = _norm_query(query)
    hits = [e for e in load_index() if e.get("norm_query") == nq and not e.get("rejected") and (LIB / e["file"]).exists()
            and (style is None or e.get("style") == style)]
    hits.sort(key=lambda e: (e["key"] != key, e["variant"] != slug(variant or "base")))
    return hits[0] if hits else None


def path_for(key: str, variant: str | None, query: str | None = None) -> Path:
    """key/variant.png, or key/variant-<hash>.png when that name already holds a different (or rejected) picture."""
    plain = LIB / key / f"{slug(variant or 'base')}.png"
    if query is None:
        return plain
    rel = plain.relative_to(LIB).as_posix()
    taken = any(e["file"] == rel and (e.get("norm_query") != _norm_query(query) or e.get("rejected")) for e in load_index())
    if not taken and not (plain.exists() and not any(e["file"] == rel for e in load_index())):
        return plain
    import hashlib

    h = hashlib.sha1((_norm_query(query) + f"#{rejections(query)}").encode()).hexdigest()[:6]
    return LIB / key / f"{slug(variant or 'base')}-{h}.png"


def rejections(query: str) -> int:
    nq = _norm_query(query)
    return sum(1 for e in load_index() if e.get("norm_query") == nq and e.get("rejected"))


def reject(file: str, why: str) -> None:
    """S5 review found this picture broken (garbled text, deformed object, ...): never reuse it."""
    entries = load_index()
    for e in entries:
        if e["file"] == file:
            e["rejected"], e["rejected_why"] = True, why[:200]
    INDEX.write_text(json.dumps(entries, indent=1), encoding="utf-8")


def add(key: str, variant: str | None, query: str, prompt: str, seed: int, kind: str, alpha: float, model: str,
        made_from: str | None = None, file: Path | None = None, engine: str = "flux", look: str = "", pstyle: str = "2d") -> dict:  # fmt: skip
    rel = (file or path_for(key, variant)).relative_to(LIB).as_posix()
    entries = [e for e in load_index() if e["file"] != rel]
    e = {"key": key, "variant": slug(variant or "base"), "file": rel, "query": query, "norm_query": _norm_query(query), "tags": tags(query),
         "made_from": made_from, "prompt": prompt, "style": style_of(kind, engine, look if kind == "photo" else "", pstyle), "seed": seed, "kind": kind, "alpha": alpha, "model": model,
         "added": datetime.now(timezone.utc).isoformat(timespec="seconds")}  # fmt: skip
    entries.append(e)
    INDEX.parent.mkdir(parents=True, exist_ok=True)
    INDEX.write_text(json.dumps(entries, indent=1), encoding="utf-8")
    return e


def image_prompt(kind: str, subject: str, model: str = "flux", look: str = "", pstyle: str = "2d") -> str:
    tmpl = (PROMPTS_DIR / _template(kind, model, pstyle)).read_text(encoding="utf-8")
    tmpl = re.sub(r"<!--.*?-->", "", tmpl, flags=re.S).strip()
    tmpl = tmpl.replace("{{key}}", key_colour(subject))
    if kind == "photo":
        tmpl = tmpl.replace("{{people}}", "" if wants_people(subject) else "Deserted and unpopulated.").replace("{{look}}", look)
        subject = photo_subject(subject)
    return " ".join(tmpl.replace("{{subject}}", subject.strip().rstrip(".")).split())


def seed_for(key: str, salt: int = 0) -> int:
    """Same consistency key -> same seed (variants of one object start from the same noise); different keys differ.
    `salt` (the number of rejected pictures of this description) gives a regenerated picture new noise."""
    import hashlib

    return int.from_bytes(hashlib.sha256((key + (f"#{salt}" if salt else "")).encode()).digest()[:4], "little") % 2_000_000_000


def clip_prompt(subject: str) -> str:
    """FLUX's CLIP encoder reads only 77 tokens: give it the subject alone (T5 gets the full brief)."""
    words = subject.strip().rstrip(".").split()
    return "3D render of " + " ".join(words[:40])
