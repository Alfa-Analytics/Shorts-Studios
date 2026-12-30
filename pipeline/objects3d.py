"""Objects made FOR one 3D short (OWNER 2026-12-29: "all the design boxes everything they look the same ... we have to be
dynamic ... if i am talking about github u can use github images"; chose logos + real screens, and every object kind):

- shape: Claude draws the object's OUTLINE as layered flat SVG paths (prompts/stage3d_shapes.md, schemas Shapes3D); the
  engine extrudes them into a real 3D object in the world's material (three.js SVGLoader + ExtrudeGeometry). Outlines
  are kept in assets/library/shapes3d/ by their description, so a later short reuses them for free.
- picture: Qwen-Image paints the thing in the world's style (plate, no cut-out); shown as a framed print.
- logo: the product's real mark from Simple Icons (npm simple-icons, CC0 data; the marks stay their owners'), extruded
  in its brand colour on a badge that reads on the world's ground. Only products the script names (prompt rule).
- window / screen "shot": a real screenshot of the product's own public page (headless Chrome, `shot3d.cjs`), only for
  https addresses whose host resolves to public internet addresses.

Everything here fails soft: a missing outline, logo, painting or screenshot turns that object into a labelled tile (see
`stage3d.resolve`), the short still renders.
"""

from __future__ import annotations

import hashlib
import html
import ipaddress
import json
import re
import socket
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

from pipeline.schemas.stage3d import Plan3D, ShapeDef, ShapeReview, Shapes3D, World3D

ROOT = Path(__file__).resolve().parent.parent
SI = ROOT / "node_modules" / "simple-icons"
SHAPE_LIB = ROOT / "assets" / "library" / "shapes3d"
SHOT_JS = Path(__file__).resolve().parent / "shot3d.cjs"
PATH_RE = re.compile(r"^[Mm][MmLlHhVvCcSsQqTtAaZz0-9eE.,+\-\s]*$")
NUM_RE = re.compile(r"-?\d*\.?\d+(?:[eE][-+]?\d+)?")
BATCH = 5  # outlines per Claude call (the calls run at the same time)
BAD_HOSTS = (".local", ".internal", ".lan", ".home", ".ts.net", ".localhost", ".arpa", ".corp")


# ---------------------------------------------------------------- logos (Simple Icons)


def _key(s: str) -> str:
    s = s.lower().replace("+", "plus").replace("&", "and").replace(".", "dot")
    return re.sub(r"[^a-z0-9]", "", s)


_LOGOS: dict[str, dict] | None = None


def _logo_index() -> dict[str, dict]:
    global _LOGOS
    if _LOGOS is None:
        _LOGOS = {}
        try:
            data = json.loads((SI / "data" / "simple-icons.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = []
        for x in data if isinstance(data, list) else []:
            slug = x.get("slug") or _key(x["title"])
            rec = {"title": x["title"], "slug": slug, "hex": "#" + x["hex"].lower()}
            for name in (x["title"], slug, *(x.get("aliases", {}).get("aka", []) if isinstance(x.get("aliases"), dict) else [])):
                _LOGOS.setdefault(_key(name), rec)
    return _LOGOS


def find_logo(brand: str) -> dict | None:
    """{'title', 'slug', 'hex', 'd'} for a product name ('GitHub', 'github', 'Git Hub'), or None (no such mark)."""
    rec = _logo_index().get(_key(brand or ""))
    if not rec:
        return None
    try:
        svg = (SI / "icons" / f"{rec['slug']}.svg").read_text(encoding="utf-8")
    except OSError:
        return None
    m = re.search(r'<path d="([^"]+)"', svg)
    return {**rec, "d": m.group(1)} if m else None


def logo_colours(hex_: str, ground: str) -> tuple[str, str]:
    """The mark keeps its brand colour; the badge behind it is light or dark, whichever the mark reads on, so a black
    GitHub cat shows on a dark world too."""
    from pipeline.theme import contrast

    plate = "#f4f3ef" if contrast(hex_, "#f4f3ef") >= contrast(hex_, "#17171b") else "#17171b"
    if contrast(hex_, plate) < 2.2:  # a mid-grey mark: ink on the badge instead
        hex_ = "#17171b" if plate == "#f4f3ef" else "#f4f3ef"
    return hex_, plate


# ---------------------------------------------------------------- real screenshots


def safe_url(url: str, dns: bool = True) -> str | None:
    """None when `url` may be fetched: https, no login in it, a public host name whose every address is a public internet
    address (`dns=False`: the form only, no lookup, for the plan checks). Otherwise the reason it is refused."""
    try:
        u = urlsplit(url.strip())
    except ValueError:
        return "not a web address"
    if u.scheme != "https":
        return "only https addresses"
    if u.username or u.password or "@" in u.netloc:
        return "no logins in the address"
    host = (u.hostname or "").lower().rstrip(".")
    if not host or "." not in host or host == "localhost" or host.endswith(BAD_HOSTS):
        return "not a public site"
    try:
        ipaddress.ip_address(host)
        return "a site name, not a number address"
    except ValueError:
        pass
    if len(url) > 300:
        return "address too long"
    if not dns:
        return None
    try:
        addrs = {a[4][0] for a in socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)}
    except OSError:
        return "the site does not resolve"
    if not addrs or not all(ipaddress.ip_address(a.split("%")[0]).is_global for a in addrs):
        return "not a public site"
    return None


_CHROME: str | None = None


def chrome() -> str:
    global _CHROME
    if _CHROME is None:
        from pipeline.doctor import hyperframes_bin

        r = subprocess.run([hyperframes_bin(), "browser", "path"], capture_output=True, text=True, timeout=120)
        lines = [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()]
        _CHROME = lines[-1] if r.returncode == 0 and lines else ""
    return _CHROME


def screenshot(url: str, out: Path, mobile: bool = False, timeout: int = 70) -> bool:
    if out.exists():
        return True
    if safe_url(url) or not chrome():
        return False
    out.parent.mkdir(parents=True, exist_ok=True)
    w, h, dpr = (412, 892, 2) if mobile else (720, 860, 2)  # narrow, so the text can be read on a phone (OWNER 2026-12-30: real pages lead)
    try:
        r = subprocess.run(["node", str(SHOT_JS), chrome(), url, str(out), str(w), str(h), str(dpr)], capture_output=True, text=True,
                           timeout=timeout, cwd=str(ROOT))
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0 and out.exists() and out.stat().st_size > 4000


def shot_name(url: str, mobile: bool) -> str:
    return f"shot-{hashlib.sha256((url.strip() + ('|m' if mobile else '|720')).encode()).hexdigest()[:12]}.png"


# ---------------------------------------------------------------- outlines (Claude), kept in the library


def path_problem(d: str) -> str | None:
    d = d.strip()
    if not d or len(d) > 6000:
        return "empty or longer than 6000 characters"
    if not PATH_RE.match(d):
        return "only M L H V C S Q T A Z commands and numbers"
    if not re.search(r"[Zz]\s*$", d):
        return "every shape must be closed (end with Z)"
    nums = [float(x) for x in NUM_RE.findall(d)]
    if len(nums) < 4:
        return "too few points"
    if any(abs(v) > 140 for v in nums):
        return "coordinates must stay in the 0-100 box"
    return None


def shape_problems(s: ShapeDef) -> list[str]:
    out = []
    for i, ly in enumerate(s.layers):
        p = path_problem(ly.d)
        if p:
            out.append(f"shape '{s.id}' layer {i}: {p}")
    if s.layers and s.layers[0].role != "body":
        out.append(f"shape '{s.id}': the first layer must be the body silhouette")
    return out


def _lib_file(draw: str, prompt_text: str) -> Path:
    return SHAPE_LIB / f"{hashlib.sha256((draw.strip().lower() + prompt_text).encode()).hexdigest()[:16]}.json"


SHEET_COL = {"body": "#6fcf97", "detail": "#3b3f45", "accent": "#f2994a", "dark": "#17181b", "light": "#f4f1ea"}


def shape_sheet(shapes: dict[str, list[dict]], want: dict[str, str], out: Path) -> bool:
    """All outlines on one picture, layer over layer as the engine stacks them, for the look-over (local file, no network)."""
    if not chrome() or not shapes:
        return False
    out.parent.mkdir(parents=True, exist_ok=True)
    cells = "".join(
        '<div><svg viewBox="-4 -4 108 108">' + "".join(f'<path d="{html.escape(ly["d"], quote=True)}" fill="{SHEET_COL[ly["role"]]}"/>' for ly in lays)
        + f"</svg><b>{html.escape(k)}</b><p>{html.escape(want[k])}</p></div>" for k, lays in shapes.items())
    page = out.with_suffix(".html")
    page.write_text('<meta charset="utf-8"><style>body{margin:0;background:#cfd6da;font:15px sans-serif;display:grid;grid-template-columns:repeat(4,300px)}'
                    'div{width:276px;height:356px;padding:12px;overflow:hidden}svg{width:260px;height:260px;display:block}p{margin:2px 0}</style>' + cells, encoding="utf-8")
    out.unlink(missing_ok=True)
    try:
        subprocess.run([chrome(), "--headless", "--hide-scrollbars", f"--window-size=1200,{380 * ((len(shapes) + 3) // 4)}",
                        f"--screenshot={out.resolve()}", page.resolve().as_uri()], capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return out.exists() and out.stat().st_size > 2000


def review_shapes(cfg, out_dir: Path, got: dict[str, list[dict]], want: dict[str, str], log, engine: str) -> dict[str, str] | None:
    """OWNER 2026-12-29 ("some of the video objects are not well drawn ... u need to see them"): Claude LOOKS at the
    drawings; returns {id: how to redraw it}, None when it could not look. A failure never stops the short (the drawings are used as they are)."""
    from pipeline import llm

    sheet = out_dir / "shapes_sheet.png"
    try:
        if not shape_sheet(got, want, sheet):
            return None
        tok = llm.debug_dir.set(out_dir / "llm")
        try:
            r = llm.complete(ROOT / "pipeline" / "prompts" / "stage3d_shape_review.md",
                             "The drawings, left to right, top to bottom:\n" + "\n".join(f"- {k}: {want[k]}" for k in got),
                             ShapeReview, engine=engine, config=cfg, images=[sheet])
        finally:
            llm.debug_dir.reset(tok)
        return {b.id: b.fix for b in r.bad if b.id in got}
    except Exception as e:  # noqa: BLE001
        log.warning("stage3d: the drawings were not looked over (%s)", str(e).splitlines()[0][:200])
        return None


def make_shapes(cfg, out_dir: Path, plan: Plan3D, world: World3D | None, log, engine: str | None = None) -> dict[str, list[dict]]:
    """Outlines for every `shape` object: from the library when the same description was drawn before, else ONE Claude
    call for all the new ones (+ one repair call for broken paths). Returns {object id: [layer, ...]}."""
    from pipeline import llm

    prompt = ROOT / "pipeline" / "prompts" / "stage3d_shapes.md"
    ptxt = prompt.read_text(encoding="utf-8")
    want = {o.id: o.draw.strip() or o.label or o.id for o in plan.objects if o.kind == "shape"}
    got: dict[str, list[dict]] = {}
    todo = {}
    seen: set[str] = set()  # drawings Claude has already looked at
    for oid, draw in want.items():
        f = _lib_file(draw, ptxt)
        if f.exists():
            try:
                rec = json.loads(f.read_text(encoding="utf-8"))
                got[oid] = rec["layers"]
                if rec.get("seen"):
                    seen.add(oid)
                continue
            except (OSError, ValueError, KeyError):
                pass
        todo[oid] = draw
    if not todo and seen >= set(want):
        if want:
            log.info("stage3d: %d outline(s) reused from the library", len(want))
        return got
    engine = engine or llm.engine_for(cfg, "design")
    style = f"{world.material} objects in '{world.name}'" if world else "glossy objects"

    def batch(part: dict[str, str]) -> list[ShapeDef]:  # one Claude call + one repair for a few outlines
        ask = "Draw these objects:\n" + "\n".join(f"- id '{k}': {v}" for k, v in part.items())
        tok = llm.debug_dir.set(out_dir / "llm")
        try:
            res = llm.complete(prompt, ask, Shapes3D, engine=engine, config=cfg, variables={"style": style})
            bad = {s.id: shape_problems(s) for s in res.shapes if s.id in part}
            broken = [p for ps in bad.values() for p in ps] + [f"shape '{k}' is missing" for k in part if k not in bad]
            if broken:
                fix = ("These outlines break the rules. Return ONLY the broken or missing shapes again, fixed.\n\nPROBLEMS:\n- "
                       + "\n- ".join(broken[:30]) + "\n\n" + ask)
                again = llm.complete(prompt, fix, Shapes3D, engine=engine, config=cfg, variables={"style": style})
                return [s for s in res.shapes if not bad.get(s.id)] + list(again.shapes)
            return list(res.shapes)
        finally:
            llm.debug_dir.reset(tok)

    from concurrent.futures import ThreadPoolExecutor
    import contextvars

    def draw_all(jobs: dict[str, str]) -> dict[str, list[dict]]:  # a few outlines per call, the calls at the same time
        items = list(jobs.items())
        parts = [dict(items[i:i + BATCH]) for i in range(0, len(items), BATCH)]
        t0, out = time.monotonic(), {}
        with ThreadPoolExecutor(max_workers=min(4, len(parts))) as ex:
            for f in [ex.submit(contextvars.copy_context().run, batch, part) for part in parts]:
                try:
                    for s in f.result():
                        if s.id in jobs and s.id not in out and not shape_problems(s):
                            out[s.id] = [ly.model_dump() for ly in s.layers]
                except Exception as e:  # noqa: BLE001 - those objects become tiles
                    log.warning("stage3d: outlines skipped (%s)", str(e).splitlines()[0][:200])
        log.info("stage3d: Claude drew %d of %d outline(s) in %.0fs (%d calls at once)", len(out), len(jobs), time.monotonic() - t0, len(parts))
        return out

    if todo:
        got.update(draw_all(todo))
    # one drawing per description is enough to look at (three "push" cards are one drawing)
    fresh = {want[k]: k for k in reversed(list(want)) if k in got and k not in seen}
    look = {k: got[k] for k in fresh.values()}
    bad = review_shapes(cfg, out_dir, look, want, log, engine) if look else {}
    if bad:
        log.info("stage3d: %d of %d drawing(s) redrawn after a look: %s", len(bad), len(look), "; ".join(f"{k}: {v[:90]}" for k, v in bad.items()))
        redone = draw_all({k: f"{want[k]}. An earlier drawing was rejected: {fix}" for k, fix in bad.items()})
        got.update(redone)
    SHAPE_LIB.mkdir(parents=True, exist_ok=True)
    for k in look:
        for other in want:
            if want[other] == want[k]:
                got[other] = got[k]
        _lib_file(want[k], ptxt).write_text(json.dumps({"draw": want[k], "layers": got[k], "seen": bad is not None}, indent=1), encoding="utf-8")
    return got


# ---------------------------------------------------------------- Qwen-Image pictures (painted in the world's style)


PICTURE_RULE = (", one single subject centred on a plain softly lit backdrop, product-shot framing, rich detail, "
                "no text, no letters, no numbers, no logos, no people, no hands")


def picture_items(plan: Plan3D, world: World3D | None, d: Path) -> tuple[list[dict], dict[str, Path]]:
    look = (f", in the look of {world.name}, {world.material} materials, {world.palette.accent} and {world.palette.accent2} accents"
            if world else "")
    items, outs = [], {}
    for o in plan.objects:
        if o.kind != "picture" or not o.paint.strip():
            continue
        prompt = o.paint.strip().rstrip(".") + look + PICTURE_RULE
        f = d / f"pic-{hashlib.sha256(prompt.encode()).hexdigest()[:12]}.png"
        outs[o.id] = f
        if not f.exists() and not any(i["out"] == str(f) for i in items):
            items.append({"id": f"pic_{o.id}", "prompt": prompt, "out": str(f), "seed": int(hashlib.sha256(prompt.encode()).hexdigest()[:7], 16),
                          "plate": True, "width": 1024, "height": 1024})
    return items, outs


def make_pictures(cfg, out_dir: Path, plan: Plan3D, world: World3D | None, log) -> dict[str, Path]:
    from pipeline.gpu import require_vram, run_worker

    d = out_dir / "pictures"
    d.mkdir(parents=True, exist_ok=True)
    items, outs = picture_items(plan, world, d)
    if items:
        try:
            gpu = cfg.studio.image_gpu if cfg.studio.image_gpu is not None else 1
            require_vram(gpu, cfg.studio.image_min_free_vram_gb, stage="stage3d pictures", log=log)
            job = d / "_job.json"
            job.write_text(json.dumps({"items": items, "lightning": cfg.studio.lightning, "low_ram": True}), encoding="utf-8")
            t0 = time.monotonic()
            run_worker("qwen", "generate.py", [str(job)], gpu=gpu, stage="stage3d pictures", log=log, timeout_s=1800)
            log.info("stage3d: Qwen-Image painted %d object picture(s) in %.0fs", len(items), time.monotonic() - t0)
        except Exception as e:  # noqa: BLE001 - those objects become tiles
            log.warning("stage3d: object pictures skipped (%s)", str(e).splitlines()[0][:200])
    return {k: f for k, f in outs.items() if f.exists()}


def make_screens(out_dir: Path, plan: Plan3D, log) -> dict[str, Path]:
    """Real screenshots for `window` objects and `shot` screens: {url|mobile flag: png}."""
    d = out_dir / "screens"
    mobile_hero = plan.hero == "phone"
    want = {(o.url.strip(), False) for o in plan.objects if o.kind == "window" and o.url.strip()}
    want |= {(s.url.strip(), mobile_hero) for s in plan.screen if s.show == "shot" and s.url.strip()}
    got = {}
    t0 = time.monotonic()
    for url, mob in sorted(want):
        f = d / shot_name(url, mob)
        why = None if f.exists() else safe_url(url)
        if why:
            log.warning("stage3d: screenshot of %s refused (%s)", url[:80], why)
            continue
        if screenshot(url, f, mobile=mob):
            got[f"{url}|{int(mob)}"] = f
        else:
            log.warning("stage3d: screenshot of %s failed", url[:80])
    if want:
        log.info("stage3d: %d of %d screenshot(s) in %.0fs", len(got), len(want), time.monotonic() - t0)
    return got


def make_all(cfg, out_dir: Path, plan: Plan3D, world: World3D | None, log) -> dict:
    """Outlines (Claude), pictures (Qwen, GPU) and screenshots (Chrome) at the same time."""
    from concurrent.futures import ThreadPoolExecutor
    import contextvars

    with ThreadPoolExecutor(max_workers=3) as ex:
        run = lambda fn, *a: ex.submit(contextvars.copy_context().run, fn, *a)  # noqa: E731
        fs = run(make_shapes, cfg, out_dir, plan, world, log)
        fp = run(make_pictures, cfg, out_dir, plan, world, log)
        fw = run(make_screens, out_dir, plan, log)
        return {"shapes": fs.result(), "pictures": fp.result(), "screens": fw.result()}
