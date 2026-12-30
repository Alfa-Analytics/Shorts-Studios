"""Studio S3 with studio.images: claude: Claude draws every cut-out/illustration layer as an SVG illustration.

Drawings use only the theme's CSS variables for colour, so they are theme-agnostic: they are cached in
assets/library/svg/<hash>.svg by their description (+ the illustrator prompt) and reused by any later short. They are
inlined into the scene HTML (not <img>), so the theme's colours apply and every part could be animated.

Safety: every drawing is parsed and cleaned (`clean_svg`): no scripts, images, foreignObject, external links, event
handlers or style blocks; ids are prefixed per placement so two drawings never share a gradient id.
"""

from __future__ import annotations

import contextvars
import hashlib
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pipeline import PROMPTS_DIR, library, llm
from pipeline.config import Config
from pipeline.schemas.studio import SvgBatch

SVG_DIR = library.LIB / "svg"
BATCH = 2  # drawings per Claude call (~2 min each); batches run in parallel
MAX_CHARS = 30000
NS = "http://www.w3.org/2000/svg"
ALLOWED = {"svg", "g", "path", "rect", "circle", "ellipse", "polygon", "polyline", "line", "text", "tspan", "defs",
           "lineargradient", "radialgradient", "stop", "title", "desc", "clippath", "use"}  # fmt: skip


def svg_prompt(pstyle: str = "2d") -> str:
    return {"3d": "svg_asset_3d.md", "doodle": "svg_asset_doodle.md"}.get(pstyle, "svg_asset.md")


def cache_path(query: str, kind: str, pstyle: str = "2d") -> Path:
    style = (PROMPTS_DIR / svg_prompt(pstyle)).read_text(encoding="utf-8")
    h = hashlib.sha256((library._norm_query(query) + "|" + kind + "|" + style).encode()).hexdigest()[:16]
    return SVG_DIR / f"{h}.svg"


def clean_svg(svg: str) -> str:
    """Parse and sanitise one drawing; raises ValueError if it is not a usable SVG."""
    if len(svg) > MAX_CHARS:
        raise ValueError(f"drawing is {len(svg)} characters (max {MAX_CHARS})")
    if re.search(r"<!DOCTYPE|<!ENTITY", svg, re.I):
        raise ValueError("doctype/entities are not allowed")
    try:
        root = ET.fromstring(svg.strip())
    except ET.ParseError as e:
        raise ValueError(f"not valid XML: {e}") from e
    if _tag(root) != "svg" or not root.get("viewBox"):
        raise ValueError("root must be <svg> with a viewBox")
    for parent in list(root.iter()):
        for child in list(parent):
            if _tag(child) not in ALLOWED:
                parent.remove(child)
    for el in root.iter():
        for a in list(el.attrib):
            name = a.split("}")[-1].lower()
            val = el.attrib[a]
            if name.startswith("on") or (name == "href" and not val.startswith("#")) or "javascript:" in val.lower():
                del el.attrib[a]
            elif name == "style" and ("url(" in val and "url(#" not in val):
                del el.attrib[a]
    if sum(1 for _ in root.iter()) < 6:
        raise ValueError("drawing is nearly empty")
    for a in ("width", "height"):
        root.attrib.pop(a, None)
    root.set("preserveAspectRatio", "xMidYMid meet")
    ET.register_namespace("", NS)
    out = ET.tostring(root, encoding="unicode")
    return out.replace("ns0:", "").replace(":ns0", "")


def _tag(el) -> str:
    return el.tag.split("}")[-1].lower()


def place(svg: str, prefix: str) -> str:
    """Inline one cached drawing at one placement: ids (and their url(#)/href references) get a unique prefix."""
    ids = set(re.findall(r'\bid="([^"]+)"', svg))
    for i in sorted(ids, key=len, reverse=True):
        svg = svg.replace(f'id="{i}"', f'id="{prefix}-{i}"').replace(f"url(#{i})", f"url(#{prefix}-{i})").replace(f'href="#{i}"', f'href="#{prefix}-{i}"')
    return re.sub(r"^<svg\b", '<svg class="art" width="100%" height="100%"', svg)


def draw_assets(cfg: Config, needed: list[dict], log, theme_brief: str) -> dict:
    """{(key, vkey): svg markup} for every needed element; cached drawings are reused, the rest drawn in parallel
    batches. A drawing that fails twice is left out (the layer renders as a placeholder, which S5 then flags)."""
    SVG_DIR.mkdir(parents=True, exist_ok=True)
    out, todo = {}, []
    for n in needed:
        k = (n["key"], library.vkey(n["variant"], n["query"]))
        p = cache_path(n.get("draw") or n["query"], n["kind"], cfg.studio.picture_style)  # `draw`: the description + its state (stage style)
        if p.exists():
            out[k] = p.read_text(encoding="utf-8")
        else:
            todo.append((k, n, p))
    seen, uniq = set(), []
    for k, n, p in todo:  # two layers with the same description share one drawing
        if p not in seen:
            seen.add(p)
            uniq.append((k, n, p))
    log.info("drawings: %d needed, %d cached, %d to draw (Claude, %d per call)", len(needed), len(needed) - len(todo), len(uniq), BATCH)
    batches = [uniq[i : i + BATCH] for i in range(0, len(uniq), BATCH)]
    ctx = contextvars.copy_context()
    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(lambda b: ctx.copy().run(_draw_batch, cfg, b, theme_brief, log), batches))
    drawn = {p: svg for r in results for p, svg in r.items()}
    for k, n, p in todo:
        if p in drawn:
            out[k] = drawn[p]
        else:
            log.warning("drawing %s/%s failed; it will render as a placeholder", n["key"], n["variant"])
    kinds = {(n["key"], library.vkey(n["variant"], n["query"])): n["kind"] for n in needed}
    # crop objects to their content; a full-screen scene drawing (kind photo) IS the frame and is never cropped
    keys = [k for k in out if "data-tight" not in out[k][:400] and kinds.get(k) != "photo"]
    if keys:  # crop every drawing to its content (cached ones too, once), and remember it in the cache
        fitted = tighten([out[k] for k in keys])
        paths = {(n["key"], library.vkey(n["variant"], n["query"])): cache_path(n.get("draw") or n["query"], n["kind"], cfg.studio.picture_style) for n in needed}
        for k, svg in zip(keys, fitted):
            if svg is not out[k]:
                out[k] = svg
                if k in paths and paths[k].exists():
                    paths[k].write_text(svg, encoding="utf-8")
        log.info("drawings: cropped %d of %d to their content", sum(1 for k, f in zip(keys, fitted) if "data-tight" in f[:400]), len(keys))
    return out


CHROME = [r"C:\Program Files\Google\Chrome\Application\chrome.exe", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"]


def tighten(svgs: list[str]) -> list[str]:
    """Crop each drawing's viewBox to what is actually drawn (measured with getBBox in headless Chrome), plus a small
    margin. Claude often draws a wide subject in the middle of its 1000x1000 box; uncropped, it shows small with large
    empty paper around it (the S5 review's most common complaint). Drawings already cropped carry data-tight."""
    import json
    import subprocess
    import tempfile

    todo = [i for i, v in enumerate(svgs) if "data-tight" not in v[:400]]
    chrome = next((c for c in CHROME if Path(c).exists()), None)
    if not todo or not chrome:
        return svgs
    with tempfile.TemporaryDirectory(prefix="svgfit-") as tmp:
        page = Path(tmp) / "fit.html"
        boxes = "".join(f'<div class="d" id="d{i}">{svgs[i]}</div>' for i in todo)
        page.write_text("<!doctype html><html><body>" + boxes + """<pre id="out"></pre><script>
var r={};document.querySelectorAll('.d').forEach(function(d){var s=d.querySelector('svg');try{var b=s.getBBox();
r[d.id]=[b.x,b.y,b.width,b.height];}catch(e){}});document.getElementById('out').textContent=JSON.stringify(r);
</script></body></html>""", encoding="utf-8")
        try:
            dom = subprocess.run([chrome, "--headless=new", "--disable-gpu", "--no-first-run", f"--user-data-dir={Path(tmp) / 'prof'}", "--dump-dom",
                                  page.as_uri()], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90).stdout  # fmt: skip
            res = json.loads(dom.split('<pre id="out">', 1)[1].split("</pre>", 1)[0].replace("&quot;", '"'))
        except Exception:  # cropping is cosmetic: never fail a render over it
            return svgs
    out = list(svgs)
    for i in todo:
        b = res.get(f"d{i}")
        if not b or b[2] < 20 or b[3] < 20:
            continue
        m = max(b[2], b[3]) * 0.04 + 8
        vb = f"{b[0] - m:.0f} {b[1] - m:.0f} {b[2] + 2 * m:.0f} {b[3] + 2 * m:.0f}"
        out[i] = re.sub(r'viewBox="[^"]*"', f'viewBox="{vb}" data-tight="1"', svgs[i], count=1)
    return out


def _draw_batch(cfg: Config, batch: list, theme_brief: str, log) -> dict:
    lines = [f"Theme: {theme_brief}", "", "Draw these elements:"]
    for i, (k, n, p) in enumerate(batch):
        lines.append(f'- id "e{i}" ({n["kind"]}): {n.get("draw") or n["query"]}')
    got: dict = {}
    for attempt in range(2):
        missing = [(i, b) for i, b in enumerate(batch) if b[2] not in got]
        if not missing:
            break
        text = "\n".join(lines) if attempt == 0 else "\n".join(
            [f"Theme: {theme_brief}", "", "Draw these elements (your previous drawings of them were unusable):"]
            + [f'- id "e{i}" ({b[1]["kind"]}): {b[1].get("draw") or b[1]["query"]}' for i, b in missing])  # fmt: skip
        try:
            rep = llm.complete(svg_prompt(cfg.studio.picture_style), text, SvgBatch, engine=llm.engine_for(cfg, "drawing"), config=cfg)
        except llm.LLMError as e:
            log.warning("drawing batch failed: %s", str(e)[:300])
            continue
        by_id = {a.id: a.svg for a in rep.assets}
        for i, (k, n, p) in missing:
            svg = by_id.get(f"e{i}")
            if not svg:
                continue
            try:
                clean = clean_svg(svg)
            except ValueError as e:
                log.warning("drawing %s rejected: %s", n["key"], e)
                continue
            p.write_text(clean, encoding="utf-8")
            got[p] = clean
    return got
