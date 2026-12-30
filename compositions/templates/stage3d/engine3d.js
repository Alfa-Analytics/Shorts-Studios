// General 3D stage engine (studio motion "stage3d", pipeline/stage3d.py). It renders ANY world + motion plan
// (window.__plan3d: world = set, hero, palette, light, material, camera, backdrops; sections, objects, beats, screen,
// key presses, the voice's loudness envelope, all with resolved times). Nothing here is written for a topic.
// Everything on screen is a pure function of the timeline time t: HyperFrames seeks frames in any order.
import * as THREE from "three";
import { RoundedBoxGeometry } from "three/addons/geometries/RoundedBoxGeometry.js";
import { SVGLoader } from "three/addons/loaders/SVGLoader.js";
import { RoomEnvironment } from "three/addons/environments/RoomEnvironment.js";
import { Reflector } from "three/addons/objects/Reflector.js";
import { EffectComposer } from "three/addons/postprocessing/EffectComposer.js";
import { RenderPass } from "three/addons/postprocessing/RenderPass.js";
import { UnrealBloomPass } from "three/addons/postprocessing/UnrealBloomPass.js";
import { ShaderPass } from "three/addons/postprocessing/ShaderPass.js";
import { OutputPass } from "three/addons/postprocessing/OutputPass.js";
import { GTAOPass } from "three/addons/postprocessing/GTAOPass.js";
import { BokehPass } from "three/addons/postprocessing/BokehPass.js";
import { HDRLoader } from "three/addons/loaders/HDRLoader.js";

const P = window.__plan3d;
const DUR = P.duration;
const W = P.world || {};
const PAL = W.palette || {};
const css = (v, d) => getComputedStyle(document.documentElement).getPropertyValue(v).trim() || d;
const ACC = PAL.accent || css("--accent", "#ff8a3d"), ACC2 = PAL.accent2 || ACC, TEXT = PAL.text || css("--text", "#edebe6"),
  GROUND = PAL.ground || css("--ground", "#17171a"), FLOOR = PAL.floor || GROUND, INK = "#0e0e10";
const F_CAP = W.caption_font || "Montserrat", F_MONO = "JetBrains Mono", F_NUM = "Anton";
const lum = (h) => { const c = new THREE.Color(h); return 0.2126 * c.r + 0.7152 * c.g + 0.0722 * c.b; };
const LIGHT_WORLD = lum(GROUND) > 0.35;
/* OWNER 2026-12-29 ("we have to keep it simple so that it doesn't strain the eyes", reference video: a plain near-black
   ground with nothing in it): background "simple" (the default) = one flat calm colour with a barely visible soft light
   behind the story; no set, no backdrops, no dust, no pulsing. "set" = the full built sets. Movement stays on the objects. */
const SIMPLE = W.background !== "set";
/* objects "flat" = 2D cut-outs on the same plan, layout, captions and sounds; "3d" (the default) = everything as before */
const FLAT = W.objects === "flat" && SIMPLE;
const FEATURE = PAL.panel || "#" + new THREE.Color(GROUND).lerp(new THREE.Color(LIGHT_WORLD ? "#ffffff" : TEXT), LIGHT_WORLD ? 0.55 : 0.12).getHexString();
const PANEL_TEXT = lum(FEATURE) < 0.4 ? "#f2f2f0" : "#16161a";
const SCREEN_TEXT = "#edebe6";

// ------------------------------------------------------------------ colours: the short's own palette, varied per section
const accent = new THREE.Color(ACC), accent2 = new THREE.Color(ACC2);
const aH = {}; accent.getHSL(aH, THREE.SRGBColorSpace);
const hsl = (h, s, l) => new THREE.Color().setHSL(((h % 1) + 1) % 1, s, l, THREE.SRGBColorSpace);
const shift = (c, dh, dl) => { const o = {}; c.getHSL(o, THREE.SRGBColorSpace); return hsl(o.h + dh, Math.max(0.55, o.s), Math.min(0.66, Math.max(0.42, o.l + dl))); };
/* the section colours, danger and safe come from the colour engine (pipeline/palette3d.py: comfortable lightness and
   saturation, small hue steps from the accent); the old shifts are only a fallback for plans made before it */
const SEC_COL = P.sections.map((_, i) => (PAL.sections && PAL.sections.length ? new THREE.Color(PAL.sections[i % PAL.sections.length])
  : [accent, accent2, shift(accent, 0.07, 0.04), shift(accent2, -0.07, 0.03), shift(accent, -0.09, -0.03), shift(accent2, 0.1, 0.05)][i % 6].clone()));
const DANGER = PAL.danger ? new THREE.Color(PAL.danger) : hsl(0.0, 0.62, 0.6), SAFE = PAL.safe ? new THREE.Color(PAL.safe) : hsl(0.37, 0.5, 0.52), NEUTRAL = new THREE.Color(PAL.neutral || 0x8a8a94);
/* the ROOM (haze, glow, shafts, horizon, backdrops) keeps the ground's own colour family; only objects, screens and
   captions carry the accents, so a section change never floods the picture with one colour */
const MOOD = P.sections.map((_, i) => (PAL.moods && PAL.moods.length ? new THREE.Color(PAL.moods[i % PAL.moods.length]) : SEC_COL[i].clone()));
const hex = (c) => "#" + c.getHexString();
const relLum = (h) => { const c = new THREE.Color(h); return 0.2126 * c.r + 0.7152 * c.g + 0.0722 * c.b; };  /* linear: WCAG luminance */
const inkOn = (fill) => { const L = relLum(fill); return (L + 0.05) / 0.0569 >= 1.05 / (L + 0.05) ? "#141416" : "#ffffff"; };

// ------------------------------------------------------------------ helpers (closed form)
const clamp = (x, a = 0, b = 1) => Math.min(b, Math.max(a, x));
const smooth = (x) => { x = clamp(x); return x * x * (3 - 2 * x); };
const expoOut = (x) => (x >= 1 ? 1 : 1 - Math.pow(2, -10 * clamp(x)));
const expoIn = (x) => (x <= 0 ? 0 : Math.pow(2, 10 * (clamp(x) - 1)));
const backOut = (x, s = 1.9) => { x = clamp(x) - 1; return 1 + x * x * ((s + 1) * x + s); };
const lerp = (a, b, k) => a + (b - a) * k;
function spring(tau, f = 1.6, z = 0.7) {
  if (tau <= 0) return 0;
  const w = 2 * Math.PI * f, wd = w * Math.sqrt(1 - z * z);
  return 1 - Math.exp(-z * w * tau) * (Math.cos(wd * tau) + (z / Math.sqrt(1 - z * z)) * Math.sin(wd * tau));
}
const kick = (tau, a, f = 2.2, d = 4.5) => (tau <= 0 ? 0 : a * Math.exp(-d * tau) * Math.sin(2 * Math.PI * f * tau));
const pulse = (tau, rise = 0.05, decay = 8) => (tau < 0 ? 0 : tau < rise ? tau / rise : Math.exp(-(tau - rise) * decay));
function rng(seed) { return () => { seed |= 0; seed = (seed + 0x6d2b79f5) | 0; let x = Math.imul(seed ^ (seed >>> 15), 1 | seed);
  x = (x + Math.imul(x ^ (x >>> 7), 61 | x)) ^ x; return ((x ^ (x >>> 14)) >>> 0) / 4294967296; }; }

// ------------------------------------------------------------------ renderer, light, film finish
const canvas = document.getElementById("world-canvas");
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, preserveDrawingBuffer: true });
const PR = P.pixel_ratio || 1.5; // drawn larger, shown at 1080 wide: sharper edges
renderer.setPixelRatio(PR); renderer.setSize(1080, 1920, false);
/* Neutral (Khronos PBR) keeps the palette's hues and saturation; ACES greyed and darkened them */
renderer.toneMapping = FLAT ? THREE.NoToneMapping : THREE.NeutralToneMapping; renderer.toneMappingExposure = LIGHT_WORLD ? 1.42 : 1.55;
renderer.outputColorSpace = THREE.SRGBColorSpace;
renderer.shadowMap.enabled = !FLAT; renderer.shadowMap.type = THREE.PCFSoftShadowMap;
const scene = new THREE.Scene();
const BG = new THREE.Color(GROUND);
if (SIMPLE && !FLAT) { // the plain ground must come out of the tone mapping as exactly the colour that was picked
  const tone = (c, k) => { let v = [c.r, c.g, c.b].map((x) => x * k * renderer.toneMappingExposure); const lo = Math.min(...v), off = lo < 0.08 ? lo - 6.25 * lo * lo : 0.04; v = v.map((x) => x - off);
    const pk = Math.max(...v), s0 = 0.8 - 0.04; if (pk < s0) return v; const d = 1 - s0, np = 1 - d * d / (pk + d - s0), g = 1 - 1 / (0.15 * (pk - np) + 1); return v.map((x) => x * np / pk * (1 - g) + np * g); };
  const want = (BG.r + BG.g + BG.b) / 3; let a = 0, b = 12; for (let i = 0; i < 40; i++) { const m = (a + b) / 2, v = tone(BG, m); if ((v[0] + v[1] + v[2]) / 3 < want) a = m; else b = m; } BG.multiplyScalar((a + b) / 2);
}
scene.background = BG.clone();
const FOG = W.fog ?? 0.4;
// fog starts behind the stage (the camera is ~11-13 away), so only the set fades, never the objects
scene.fog = new THREE.Fog(BG.clone(), (LIGHT_WORLD ? 19 : 14) - 3 * FOG, (LIGHT_WORLD ? 48 : 36) - 12 * FOG);
const pmrem = new THREE.PMREMGenerator(renderer);
scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture; scene.environmentIntensity = LIGHT_WORLD ? 0.55 : 0.5;
/* REALISM (OWNER 2026-12-29): the world's light comes from a real photographed place (Poly Haven HDRI, CC0, picked per world
   mood by pipeline/stage3d.env_for). Its brightness is measured and normalised, so a sunny dusk and a dim office light the
   objects by the same overall amount; only the colour and the shape of the reflections change. */
const ENV_READY = !P.env_map ? Promise.resolve() : new Promise((res) => {
  new HDRLoader().setDataType(THREE.FloatType).load(P.env_map, (tex) => {
    const d = tex.image.data, CH = d.length / (tex.image.width * tex.image.height); let s = 0, n = 0;
    for (let i = 0; i < d.length; i += CH) { s += 0.2126 * d[i] + 0.7152 * d[i + 1] + 0.0722 * d[i + 2]; n++; }
    const mean = Math.max(0.02, s / Math.max(1, n));
    /* lamps, tubes and the sun are capped at a few times the room's average: a reflection is a soft highlight, never a
       blown-out white streak that the glow turns into a blob */
    const cap = mean * 5;
    for (let i = 0; i < d.length; i += CH) { const L = 0.2126 * d[i] + 0.7152 * d[i + 1] + 0.0722 * d[i + 2]; if (L > cap) { const k = cap / L; d[i] *= k; d[i + 1] *= k; d[i + 2] *= k; } }
    tex.mapping = THREE.EquirectangularReflectionMapping; scene.environment = pmrem.fromEquirectangular(tex).texture; tex.dispose();
    scene.environmentIntensity = clamp((LIGHT_WORLD ? 0.3 : 0.26) / mean, 0.08, 1.0); window.__hfEnvInfo = { mean, intensity: scene.environmentIntensity }; res();
  }, undefined, () => res());
});
const camera = new THREE.PerspectiveCamera(32, 1080 / 1920, 0.1, 200);
const TEXT_LAYER = 1; camera.layers.enable(TEXT_LAYER); /* letters live on their own layer: the mirror floor's camera sees layer 0 only, see mirrorFloor: its camera drops this layer, so no text shows upside down in a reflection */
const keyL = new THREE.DirectionalLight(new THREE.Color(PAL.key_light || "#fff0e0"), LIGHT_WORLD ? 2.0 : 2.4);
keyL.position.set(-4, 8, 6); keyL.castShadow = true; keyL.shadow.mapSize.set(2048, 2048); keyL.shadow.radius = 6; keyL.shadow.bias = -0.0004;
Object.assign(keyL.shadow.camera, { left: -7, right: 7, top: 8, bottom: -4, near: 1, far: 30 }); scene.add(keyL);
const rimL = new THREE.DirectionalLight(new THREE.Color(PAL.rim_light || "#bcd2ff"), 1.6); rimL.position.set(5, 4, -6); scene.add(rimL);
const hemi = new THREE.HemisphereLight(0xffffff, new THREE.Color(FLOOR), LIGHT_WORLD ? 0.5 : 0.25); scene.add(hemi);
const under = new THREE.PointLight(0xffffff, 0, 6, 1.6); scene.add(under);
const composer = new EffectComposer(renderer);
composer.setPixelRatio(PR); composer.setSize(1080, 1920);
composer.addPass(new RenderPass(scene, camera));
/* REALISM: contact shadows where things meet (ground-truth ambient occlusion) and a real lens focus. Both see only solid
   things: letters (TEXT_LAYER) and light effects (FX_LAYER: glows, dust, beams, additive planes) are left out, so no dark
   halo forms around a floating label and no glow gets a shadow. */
const FX_LAYER = 2; camera.layers.enable(FX_LAYER);
const aoCam = camera.clone(), dofCam = camera.clone();
const gtao = new GTAOPass(scene, aoCam, 1080, 1920);
gtao.output = GTAOPass.OUTPUT.Default; gtao.blendIntensity = LIGHT_WORLD ? 1.15 : 1.35;
gtao.updateGtaoMaterial({ radius: 0.7, distanceExponent: 1.4, thickness: 1.4, scale: 1.15, samples: 16, distanceFallOff: 1, screenSpaceRadius: false });
gtao.updatePdMaterial({ lumaPhi: 10, depthPhi: 2, normalPhi: 3, radius: 6, radiusExponent: 1, rings: 2, samples: 16 });
if (window.__hfDebugAO) { gtao.output = GTAOPass.OUTPUT.AO; window.__gtao = gtao; } /* debugging only: shows the contact shadows alone */
if (!FLAT) composer.addPass(gtao);
const dof = new BokehPass(scene, dofCam, { focus: 12, aperture: 0.00055, maxblur: 0.0065 });
if (!FLAT) composer.addPass(dof);
function syncLensCams() { // the AO and focus cameras follow the real one; AO sees solid things only, focus sees solid things + letters
  aoCam.copy(camera); aoCam.layers.set(0); aoCam.updateMatrixWorld();
  dofCam.copy(camera); dofCam.layers.set(0); dofCam.layers.enable(TEXT_LAYER); dofCam.updateMatrixWorld();
  scene.traverse((o) => { if (o.layers.mask !== 1) return; const m = o.material;
    if (o.isPoints || o.isLine || o.isSprite || (m && !Array.isArray(m) && (m.blending === THREE.AdditiveBlending || m.depthWrite === false))) o.layers.set(FX_LAYER); });
}
const bloom = new UnrealBloomPass(new THREE.Vector2(1080, 1920), (LIGHT_WORLD ? 0.25 : SIMPLE ? 0.45 : 1) * (0.12 + 0.6 * (W.bloom ?? 0.4)), 0.5, LIGHT_WORLD ? 0.99 : 0.9);
if (!FLAT) composer.addPass(bloom);
composer.addPass(new OutputPass());
const FILM = new ShaderPass({
  uniforms: { tDiffuse: { value: null }, time: { value: 0 }, vig: { value: FLAT ? 0.02 : SIMPLE ? 0.1 : LIGHT_WORLD ? 0.22 : 0.42 }, grain: { value: SIMPLE ? 0.012 : 0.035 }, ca: { value: SIMPLE ? 0 : 0.0016 } },
  vertexShader: "varying vec2 vUv; void main(){ vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }",
  fragmentShader: `uniform sampler2D tDiffuse; uniform float time, vig, grain, ca; varying vec2 vUv;
    void main(){ vec2 d = vUv - 0.5; float r = dot(d, d);
      vec3 c = vec3(texture2D(tDiffuse, vUv + d * ca).r, texture2D(tDiffuse, vUv).g, texture2D(tDiffuse, vUv - d * ca).b);
      c *= 1.0 - vig * r * 1.7;
      float n = fract(sin(dot(vUv * vec2(1620.0, 2880.0) + time * 61.7, vec2(12.9898, 78.233))) * 43758.5453);
      gl_FragColor = vec4(c + (n - 0.5) * grain, 1.0); }`,
});
composer.addPass(FILM);

// ------------------------------------------------------------------ helpers for textures and materials
function radialTex(stops, size = 512) {
  const c = document.createElement("canvas"); c.width = c.height = size; const g = c.getContext("2d");
  const rg = g.createRadialGradient(size / 2, size / 2, 0, size / 2, size / 2, size / 2);
  stops.forEach(([o, col]) => rg.addColorStop(o, col)); g.fillStyle = rg; g.fillRect(0, 0, size, size);
  const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; return t;
}
function noiseTex(base, amt = 18, size = 512, seed = 3) { // procedural paper / concrete grain (no file needed)
  const c = document.createElement("canvas"); c.width = c.height = size; const g = c.getContext("2d"), r = rng(seed);
  g.fillStyle = base; g.fillRect(0, 0, size, size); const img = g.getImageData(0, 0, size, size);
  for (let i = 0; i < img.data.length; i += 4) { const n = (r() - 0.5) * amt; img.data[i] += n; img.data[i + 1] += n; img.data[i + 2] += n; }
  g.putImageData(img, 0, 0); const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; t.wrapS = t.wrapT = THREE.RepeatWrapping; return t;
}
const additive = (map) => new THREE.MeshBasicMaterial({ map, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, toneMapped: false, fog: false });
const TOON = (() => { const d = new Uint8Array([70, 150, 255]); const t = new THREE.DataTexture(d, 3, 1, THREE.RedFormat); t.minFilter = t.magFilter = THREE.NearestFilter; t.needsUpdate = true; return t; })();
// surfaces (OWNER 2026-12-29 realism): smudges and fingerprints on gloss and glass, plaster grain on clay, brushed metal
const SURF_READY = [];
const SURF = (() => { if (!P.surfaces) return {}; const L = new THREE.TextureLoader(), out = {};
  ["smudge_nor", "smudge_rough", "plaster_nor", "plaster_rough", "concrete_nor", "concrete_rough"].forEach((n) => {
    const tx = L.load(P.surfaces + n + ".jpg"); tx.wrapS = tx.wrapT = THREE.RepeatWrapping; tx.anisotropy = 8; out[n] = tx;
    SURF_READY.push(new Promise((res) => { const im = new Image(); im.onload = im.onerror = () => res(); im.src = P.surfaces + n + ".jpg"; })); });
  return out; })();
const BRUSH = (() => { // brushed metal: fine horizontal streaks, made here (no file): a height field turned into a normal map
  const N = 512, r = rng(11), hgt = new Float32Array(N * N), row = new Float32Array(N);
  for (let y = 0; y < N; y++) row[y] = r();
  for (let y = 0; y < N; y++) for (let x = 0; x < N; x++) hgt[y * N + x] = 0.7 * (row[y] + row[(y + 1) % N] + row[(y + N - 1) % N]) / 3 + 0.3 * r() * 0.35;
  const c = document.createElement("canvas"); c.width = c.height = N; const g = c.getContext("2d"), img = g.createImageData(N, N);
  for (let y = 0; y < N; y++) for (let x = 0; x < N; x++) { const H = (xx, yy) => hgt[((yy + N) % N) * N + ((xx + N) % N)];
    const nx = (H(x - 1, y) - H(x + 1, y)) * 2.5, ny = (H(x, y - 1) - H(x, y + 1)) * 2.5, l = Math.hypot(nx, ny, 1), i = (y * N + x) * 4;
    img.data[i] = 128 + 127 * nx / l; img.data[i + 1] = 128 + 127 * ny / l; img.data[i + 2] = 255 * (1 / l); img.data[i + 3] = 255; }
  g.putImageData(img, 0, 0); const tx = new THREE.CanvasTexture(c); tx.wrapS = tx.wrapT = THREE.RepeatWrapping; tx.colorSpace = THREE.NoColorSpace; return tx; })();
function dress(m, kind = W.material) { // put the surface on a material (toon stays flat: that is its look)
  if (!SURF.smudge_nor || kind === "toon" || !m || m.isMeshBasicMaterial) return m;
  if (kind === "metal") { m.normalMap = BRUSH; m.normalScale = new THREE.Vector2(0.32, 0.32); m.roughnessMap = SURF.smudge_rough; m.roughness = Math.min(0.62, (m.roughness ?? 0.3) * 1.55); }
  else if (kind === "clay") { m.normalMap = SURF.plaster_nor; m.normalScale = new THREE.Vector2(0.55, 0.55); m.roughnessMap = SURF.plaster_rough; }
  else if (kind === "glass") { m.normalMap = SURF.smudge_nor; m.normalScale = new THREE.Vector2(0.05, 0.05); m.roughnessMap = SURF.smudge_rough; m.roughness = Math.max(0.16, m.roughness ?? 0.1); }
  else if (kind === "paper") { m.normalMap = SURF.plaster_nor; m.normalScale = new THREE.Vector2(0.22, 0.22); }
  else { m.normalMap = SURF.smudge_nor; m.normalScale = new THREE.Vector2(0.08, 0.08); m.roughnessMap = SURF.smudge_rough; m.roughness = Math.min(0.7, (m.roughness ?? 0.38) * 1.5); }
  m.needsUpdate = true; return m;
}
function mk(col, o = {}) { if (FLAT) return new THREE.MeshBasicMaterial({ color: col, transparent: true }); return dress(mkBase(col, o)); }
function mkBase(col, o = {}) { // every object's material follows the world's material choice
  const em = { emissive: o.emissive ?? 0x000000, emissiveIntensity: o.emissiveIntensity ?? 1 };
  switch (W.material) {
    case "metal": return new THREE.MeshPhysicalMaterial({ color: col, metalness: o.metalness ?? 0.82, roughness: Math.min(o.roughness ?? 0.3, 0.4), clearcoat: 0.4, envMapIntensity: 1.1, transparent: true, ...em });
    case "clay": return new THREE.MeshStandardMaterial({ color: col, roughness: 0.92, metalness: (o.metalness ?? 0) > 0.8 ? 0.5 : 0, transparent: true, ...em });
    case "glass": return new THREE.MeshPhysicalMaterial({ color: col, roughness: 0.1, metalness: 0, transmission: o.metalness > 0.8 ? 0 : 0.55, thickness: 0.5, ior: 1.45, clearcoat: 1, envMapIntensity: 1.2, transparent: true, ...em });
    case "toon": return new THREE.MeshToonMaterial({ color: col, gradientMap: TOON, transparent: true, ...em });
    default: return new THREE.MeshPhysicalMaterial({ color: col, roughness: 0.38, metalness: 0.1, clearcoat: 0.35, clearcoatRoughness: 0.4, envMapIntensity: 0.4, transparent: true, ...o });
  }
}
const AMP = P.env || [];
const amp = (t) => { const x = t * 30, i = Math.floor(x), f = x - i; return ((AMP[i] || 0) * (1 - f) + (AMP[i + 1] || 0) * f) / 100; };
const SECT_T = P.sections.map((s) => s.t);
const sectionAt = (t) => { let s = -1; SECT_T.forEach((st, i) => { if (t >= st) s = i; }); return s; };
const secCol = (s) => (s >= 0 ? SEC_COL[s] : accent);
function stageColour(t) {
  const s = sectionAt(t); if (s < 0) return accent.clone();
  return secCol(s - 1).clone().lerp(secCol(s), smooth((t - SECT_T[s]) / 0.45));
}
function moodColour(t) {
  if (!MOOD.length) return accent.clone(); const s = sectionAt(t); if (s <= 0) return MOOD[0].clone();
  return MOOD[s - 1].clone().lerp(MOOD[s], smooth((t - SECT_T[s]) / 0.9));
}
const BEATS_AT = [...SECT_T, ...P.beats.filter((b) => ["crack", "bounce", "mark"].includes(b.do)).map((b) => b.t)];
const STOPS = [...SECT_T, ...(P.recap !== null && P.recap !== undefined ? [P.recap] : [])];
const FLY = W.camera === "flythrough";
const travel = (t) => STOPS.reduce((s, st) => s + smooth((t - st) / 1.15), 0) + (FLY ? t * 0.09 : 0); // the world moves past at each section

// ------------------------------------------------------------------ the set (one of 8, built from the world's choices)
const env = new THREE.Group(); scene.add(env);
const world = new THREE.Group(); scene.add(world);
const TEXFILE = P.texture ? new THREE.TextureLoader().load(P.texture, (t) => { t.colorSpace = THREE.SRGBColorSpace; t.wrapS = t.wrapT = THREE.RepeatWrapping; }) : null;
const surface = (col, rough = 0.7, rep = 2) => { const m = new THREE.MeshStandardMaterial({ color: col, roughness: rough, metalness: 0.05 });
  if (SURF.concrete_nor) { const nm = SURF.concrete_nor.clone(); nm.repeat.set(rep * 2, rep * 2); nm.needsUpdate = true; m.normalMap = nm; m.normalScale = new THREE.Vector2(0.45, 0.45); }
  const tx = TEXFILE ? TEXFILE.clone() : (LIGHT_WORLD ? noiseTex(hex(new THREE.Color(col)), 14) : null); if (tx) { tx.repeat.set(rep, rep); tx.wrapS = tx.wrapT = THREE.RepeatWrapping; tx.needsUpdate = true; m.map = tx; } return m; };
function mirrorFloor(tint = 0.85) {
  const mirror = new Reflector(new THREE.PlaneGeometry(60, 60), { textureWidth: 720, textureHeight: 1280, color: 0x8a8a90 });
  mirror.rotation.x = -Math.PI / 2; scene.add(mirror);
  /* the mirror's camera is a CLONE of ours (layers copied), so take the text layer away from it: no upside-down letters in the floor */
  const mirrorBefore = mirror.onBeforeRender;
  mirror.onBeforeRender = function (r, s, c) { if (s.overrideMaterial) return; /* AO / focus passes: no second reflection render */
    this.getReflectionCamera(c).layers.disable(TEXT_LAYER); mirrorBefore.call(this, r, s, c); };
  const f = new THREE.Color(FLOOR), c = `${f.r * 255 | 0},${f.g * 255 | 0},${f.b * 255 | 0}`;
  const tintM = new THREE.Mesh(new THREE.PlaneGeometry(60, 60), new THREE.MeshBasicMaterial({ map: radialTex([[0, `rgba(${c},${tint * 0.6})`], [0.2, `rgba(${c},${tint * 0.9})`], [0.5, `rgba(${c},${Math.min(1, tint + 0.08)})`]], 1024),
    transparent: true, depthWrite: false, toneMapped: false }));
  tintM.rotation.x = -Math.PI / 2; tintM.position.y = 0.003; scene.add(tintM);
}
function solidFloor(col, rough = 0.75) { const m = new THREE.Mesh(new THREE.PlaneGeometry(80, 80), surface(col, rough, 10)); m.rotation.x = -Math.PI / 2; m.receiveShadow = true; scene.add(m); return m; }
function shadowCatcher() { const m = new THREE.Mesh(new THREE.PlaneGeometry(30, 30), new THREE.ShadowMaterial({ opacity: LIGHT_WORLD ? 0.22 : 0.4 })); m.rotation.x = -Math.PI / 2; m.position.y = 0.006; m.receiveShadow = true; scene.add(m); }
const SET = W.set || "grid_void";
const ELEVATED = !FLAT && W.camera === "topdown" || (!SIMPLE && SET === "diorama");
const glowM = additive(radialTex([[0, "rgba(255,255,255,0.2)"], [0.35, "rgba(255,255,255,0.06)"], [1, "rgba(255,255,255,0)"]]));
const glow = new THREE.Mesh(new THREE.PlaneGeometry(18, 18), glowM); glow.position.set(0, 3, -10); scene.add(glow);
if (LIGHT_WORLD) { glowM.blending = THREE.NormalBlending; glowM.toneMapped = true; } // a colour wash, never a white haze, on a light ground
const lightShafts = [];
function shafts(n, xs, h = 14) { const tex = (() => { const c = document.createElement("canvas"); c.width = 64; c.height = 512; const g = c.getContext("2d"); const lg = g.createLinearGradient(0, 0, 0, 512);
    lg.addColorStop(0, "rgba(255,255,255,0.22)"); lg.addColorStop(1, "rgba(255,255,255,0)"); g.fillStyle = lg; g.fillRect(0, 0, 64, 512); const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; return t; })();
  for (let i = 0; i < n; i++) { const m = new THREE.Mesh(new THREE.PlaneGeometry(1.6, h), additive(tex)); m.material.fog = true; m.position.set(xs[i % xs.length], h / 2, -4 - i * 4); m.rotation.z = 0.12 * (i % 2 ? 1 : -1); env.add(m); lightShafts.push(m); } }
let setUpdate = () => {};
const R = rng(11);
if (SIMPLE) {
  /* a plain ground needs no deep band behind the captions: a short one, so it never washes out the objects below */
  const scrimEl = document.getElementById("scrim"); if (scrimEl) { const g = (p) => `color-mix(in srgb, var(--ground) ${p}%, transparent)`; scrimEl.style.height = "460px";
    scrimEl.style.background = `linear-gradient(to bottom, ${g(50)} 0px, ${g(70)} 230px, ${g(60)} 340px, ${g(0)} 460px)`; }
  glowM.opacity = LIGHT_WORLD ? 0 : 0.16; glowM.transparent = true;
  if (LIGHT_WORLD) { // paper: things throw one soft shadow on the sheet behind and under them, nothing else is there
    const sm = new THREE.ShadowMaterial({ opacity: 0.16, color: 0x15131c });
    const back = new THREE.Mesh(new THREE.PlaneGeometry(60, 40), sm); back.position.set(0, 8, P.hero && P.hero !== "none" ? -1.35 : -0.95); back.receiveShadow = true; scene.add(back);
    keyL.position.set(-1.8, 4.6, 10); /* nearly frontal: the shadow stays close to its object */
    keyL.shadow.radius = 14; keyL.shadow.blurSamples = 25; }
} else if (SET === "grid_void") {
  mirrorFloor(0.9);
  const lines = []; for (let i = -20; i <= 20; i++) { lines.push(i, 0.01, -40, i, 0.01, 12, -20, 0.01, i * 1 - 14, 20, 0.01, i * 1 - 14); }
  const g = new THREE.BufferGeometry(); g.setAttribute("position", new THREE.Float32BufferAttribute(lines, 3));
  const gm = new THREE.LineBasicMaterial({ color: MOOD[0] || accent, transparent: true, opacity: 0.35, fog: true }); const grid = new THREE.LineSegments(g, gm); env.add(grid);
  const rings = [0, 1, 2].map((i) => { const m = new THREE.Mesh(new THREE.TorusGeometry(2.2 + i * 1.4, 0.03, 12, 128), new THREE.MeshBasicMaterial({ color: accent2, transparent: true, opacity: 0.5, toneMapped: false }));
    m.position.set(i % 2 ? 4.5 : -4.5, 4 + i, -12 - i * 4); env.add(m); return m; });
  const hz = new THREE.Mesh(new THREE.PlaneGeometry(60, 6), additive(radialTex([[0, "rgba(255,255,255,0.35)"], [1, "rgba(255,255,255,0)"]]))); hz.position.set(0, 1.5, -26); scene.add(hz);
  setUpdate = (t, a, tr, col) => { grid.position.z = (tr * 3 + t * 0.35) % 1; gm.color.copy(col); gm.opacity = 0.25 + 0.35 * a; hz.material.color.copy(col);
    rings.forEach((m, i) => { m.rotation.set(t * 0.2 + i, t * 0.13 * (i + 1), 0); m.material.opacity = 0.25 + 0.5 * a; m.material.color.copy(col); }); };
} else if (SET === "pillar_hall") {
  mirrorFloor(0.88); shadowCatcher();
  const pm = surface(FLOOR, 0.55, 1); const geo = new RoundedBoxGeometry(0.9, 11, 0.9, 3, 0.08);
  const pillars = []; for (let i = 0; i < 12; i++) for (const s of [-1, 1]) { const m = new THREE.Mesh(geo, pm); m.position.set(s * (4.6 + (i % 3) * 0.2), 5.5, 6 - i * 4); m.castShadow = true; env.add(m); pillars.push(m); }
  shafts(10, [-2.6, 2.6, -1.2, 1.4]);
  setUpdate = (t, a, tr, col) => { const z = (tr * 4) % 4; pillars.forEach((m, k) => { const i = Math.floor(k / 2); m.position.z = 6 - i * 4 + z; });
    lightShafts.forEach((m, i) => { m.material.opacity = 0.5 + 0.5 * a + 0.2 * Math.sin(t * 0.7 + i); m.material.color.copy(col).lerp(new THREE.Color(0xffffff), 0.5); m.position.z = -4 - i * 4 + ((tr * 4) % 4); }); };
} else if (SET === "cyclorama") {
  const cm = surface(FLOOR, 0.82, 3); cm.side = THREE.DoubleSide;
  const fl = new THREE.Mesh(new THREE.PlaneGeometry(40, 18), cm); fl.rotation.x = -Math.PI / 2; fl.position.z = 1; fl.receiveShadow = true; env.add(fl);
  const curve = new THREE.Mesh(new THREE.CylinderGeometry(4, 4, 40, 32, 1, true, Math.PI, Math.PI / 2), cm); curve.rotation.z = Math.PI / 2; curve.position.set(0, 4, -8); curve.receiveShadow = true; env.add(curve);
  const wall = new THREE.Mesh(new THREE.PlaneGeometry(40, 6), cm); wall.position.set(0, 7, -12); env.add(wall);
  const panels = [0, 1, 2].map((i) => { const m = new THREE.Mesh(new THREE.PlaneGeometry(3.4, 1.2), new THREE.MeshBasicMaterial({ color: 0xffffff, toneMapped: false, transparent: true, opacity: 0.85 }));
    m.position.set(-5 + i * 5, 7.6, -2 - i); m.rotation.x = Math.PI / 2.6; env.add(m); return m; });
  setUpdate = (t, a, tr, col) => { env.rotation.y = 0.32 * Math.sin(tr * 1.4); panels.forEach((m, i) => { m.position.x = -6 + i * 6 + 1.2 * Math.sin(t * 0.25 + i * 2 + tr); m.material.opacity = 0.55 + 0.4 * a; m.material.color.copy(new THREE.Color(0xffffff).lerp(col, 0.25)); }); };
} else if (SET === "floating_isles") {
  const pm = surface(FLOOR, 0.6, 1);
  const base = new THREE.Mesh(new THREE.CylinderGeometry(3.0, 2.2, 0.8, 48), pm); base.position.y = -0.4; base.receiveShadow = true; scene.add(base);
  const isles = []; for (let i = 0; i < 10; i++) { const r = 0.6 + R() * 1.6, m = new THREE.Mesh(new THREE.CylinderGeometry(r, r * 0.7, 0.45 + R() * 0.4, 32), pm);
    m.position.set((R() < 0.5 ? -1 : 1) * (3.5 + R() * 6), -2 + R() * 7, -4 - R() * 16); m.castShadow = true; env.add(m); isles.push([m, m.position.clone(), R() * 6]); }
  const clouds = []; const ct = radialTex([[0, "rgba(255,255,255,0.5)"], [1, "rgba(255,255,255,0)"]]); for (let i = 0; i < 14; i++) { const m = new THREE.Mesh(new THREE.PlaneGeometry(6, 3), new THREE.MeshBasicMaterial({ map: ct, transparent: true, depthWrite: false, opacity: 0.35 }));
    m.position.set(R() * 30 - 15, -3 + R() * 10, -8 - R() * 14); env.add(m); clouds.push([m, m.position.x]); }
  setUpdate = (t, a, tr) => { isles.forEach(([m, p, ph]) => { m.position.y = p.y + 0.3 * Math.sin(t * 0.6 + ph) - (tr * 1.2) % 1; m.rotation.y = t * 0.05 + ph; });
    clouds.forEach(([m, x0], i) => { m.position.x = ((x0 + t * (0.25 + 0.05 * i) + tr * 4 + 15) % 30) - 15; }); base.position.y = -0.4 + 0.04 * Math.sin(t * 0.8); };
} else if (SET === "water_floor") {
  mirrorFloor(0.7);
  const disc = new THREE.Mesh(new THREE.CircleGeometry(2.4, 64), new THREE.MeshBasicMaterial({ color: new THREE.Color(MOOD[0] || accent2).lerp(new THREE.Color(0xffffff), 0.45), toneMapped: false, fog: false, transparent: true, opacity: 0.6 })); disc.position.set(0, 2.6, -30); scene.add(disc);
  const dglow = new THREE.Mesh(new THREE.PlaneGeometry(26, 26), additive(radialTex([[0, "rgba(255,255,255,0.4)"], [1, "rgba(255,255,255,0)"]]))); dglow.position.set(0, 4, -27.5); scene.add(dglow);
  const ringT = radialTex([[0, "rgba(255,255,255,0)"], [0.82, "rgba(255,255,255,0)"], [0.9, "rgba(255,255,255,0.55)"], [1, "rgba(255,255,255,0)"]]);
  const rip = BEATS_AT.concat(P.beats.filter((b) => b.do === "pulse").map((b) => b.t)).sort((a, b) => a - b).map(() => { const m = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), additive(ringT)); m.material.fog = true; m.rotation.x = -Math.PI / 2; m.position.y = 0.02; scene.add(m); return m; });
  const ripT = BEATS_AT.concat(P.beats.filter((b) => b.do === "pulse").map((b) => b.t)).sort((a, b) => a - b);
  setUpdate = (t, a, tr, col) => { dglow.material.color.copy(col); disc.position.x = 2 * Math.sin(tr * 0.9);
    rip.forEach((m, i) => { const tau = t - ripT[i]; const on = tau > 0 && tau < 2.6; m.visible = on; if (!on) return; const s = 1 + tau * 6; m.scale.set(s, s, 1); m.material.opacity = 1 - tau / 2.6; m.material.color.copy(col); }); };
} else if (SET === "slab_canyon") {
  solidFloor(FLOOR, 0.6);
  const sm = surface(FLOOR, 0.7, 1); const slabs = [];
  for (let i = 0; i < 9; i++) for (const s of [-1, 1]) { const h = 6 + R() * 8, m = new THREE.Mesh(new RoundedBoxGeometry(2.2 + R(), h, 1.4, 3, 0.1), sm);
    m.position.set(s * (5.2 + R() * 2.5), h / 2 - 1, 4 - i * 4.5); m.rotation.set(0, R() * 0.5 - 0.25, s * (0.12 + R() * 0.16)); m.castShadow = true; m.receiveShadow = true; env.add(m); slabs.push([m, m.position.z]); }
  shafts(6, [-1.5, 1.8, 0.2]); keyL.position.set(-1, 12, 2);
  setUpdate = (t, a, tr, col) => { slabs.forEach(([m, z0], i) => { m.position.z = z0 + ((tr * 4.5) % 4.5); m.rotation.y += 0; });
    lightShafts.forEach((m, i) => { m.material.opacity = 0.6 + 0.5 * a; m.material.color.copy(col).lerp(new THREE.Color(0xffffff), 0.6); }); };
} else if (SET === "diorama") {
  const tm = surface(FLOOR, 0.75, 2);
  const table = new THREE.Mesh(new RoundedBoxGeometry(11, 0.5, 8, 4, 0.18), tm); table.position.set(0, -0.25, -0.5); table.receiveShadow = true; env.add(table);
  const bm = mk(new THREE.Color(FLOOR).lerp(MOOD[0] || accent, 0.35)); const blocks = [];
  for (let i = 0; i < 70; i++) { const x = R() * 10 - 5, z = R() * 7 - 4; if (Math.abs(x) < 2.4 && z > -2.2) continue; const h = 0.2 + R() * 1.3,
    m = new THREE.Mesh(new RoundedBoxGeometry(0.35 + R() * 0.5, h, 0.35 + R() * 0.5, 2, 0.04), bm); m.position.set(x, h / 2, z - 0.5); m.castShadow = true; m.receiveShadow = true; env.add(m); blocks.push([m, h, R() * 6]); }
  setUpdate = (t, a, tr) => { env.rotation.y = 0.45 * Math.sin(tr * 1.2) + 0.03 * Math.sin(t * 0.3); blocks.forEach(([m, h, ph]) => { const s = 1 + 0.35 * a * (0.5 + 0.5 * Math.sin(ph + t * 3)); m.scale.y = s; m.position.y = h * s / 2; }); };
} else { // paper_studio: a light world of paper walls and cut-paper shapes
  solidFloor(FLOOR, 1); const wm = surface(FLOOR, 1, 4);
  const wall = new THREE.Mesh(new THREE.PlaneGeometry(60, 30), wm); wall.position.set(0, 12, -14); wall.receiveShadow = true; env.add(wall);
  /* big shapes are big areas of colour: soft pastels of the short's own palette (mixed toward the paper), never loud */
  const shapes = []; const cols = [0, 1, 2, 3].map((i) => SEC_COL[i % SEC_COL.length].clone().lerp(new THREE.Color(FLOOR), 0.5));
  for (let i = 0; i < 7; i++) { const sh = new THREE.Shape(); const r = 1.0 + R() * 1.3, kind = i % 3;
    if (kind === 0) sh.absarc(0, 0, r, 0, Math.PI * 2, false); else if (kind === 1) { sh.moveTo(-r, -r * 0.6); sh.lineTo(r, -r * 0.6); sh.lineTo(0, r); sh.closePath(); }
    else { sh.moveTo(-r * 1.4, 0); for (let k = 0; k <= 8; k++) sh.lineTo(-r * 1.4 + k * r * 0.35, (k % 2 ? 0.35 : 0) * r); sh.lineTo(r * 1.4, -r * 0.5); sh.lineTo(-r * 1.4, -r * 0.5); sh.closePath(); }
    const m = new THREE.Mesh(new THREE.ExtrudeGeometry(sh, { depth: 0.06, bevelEnabled: false }), new THREE.MeshStandardMaterial({ color: cols[i % 4], roughness: 1 }));
    m.position.set((i % 2 ? -1 : 1) * (2.6 + (i >> 1) * 1.6), 0.9 + R() * 2.4, -11 - R() * 2.5); /* a few big shapes on the back wall, low, never up behind the captions */ m.castShadow = true; env.add(m); shapes.push([m, m.position.clone(), R() * 6]); }
  setUpdate = (t, a, tr) => { shapes.forEach(([m, p, ph]) => { m.rotation.z = 0.15 * Math.sin(t * 0.5 + ph); m.position.y = p.y + 0.15 * Math.sin(t * 0.7 + ph); m.position.x = p.x + 0.8 * Math.sin(tr * 1.3 + ph); }); };
}
if (!SIMPLE && ["cyclorama", "slab_canyon", "diorama", "paper_studio", "floating_isles"].includes(SET)) shadowCatcher();

// Qwen-Image backdrops (one per act), cross-faded at the sections, far behind the set
const BD_TONE = LIGHT_WORLD ? new THREE.Color(GROUND).lerp(new THREE.Color(0xffffff), 0.88) : new THREE.Color(PAL.body || GROUND).multiplyScalar(0.8); /* a plate is atmosphere: dimmed toward the ground, never brighter than the story in front of it */
const BD = (SIMPLE ? [] : P.backdrops || []).map((src, i) => { const m = new THREE.Mesh(new THREE.PlaneGeometry(52, 29), new THREE.MeshBasicMaterial({ color: BD_TONE, transparent: true, opacity: 0, depthWrite: false, fog: false, toneMapped: false }));
  m.position.set(0, 9, -30 - i * 0.2); scene.add(m); return { m, src }; });
const bdReady = Promise.all(BD.map((b) => new THREE.TextureLoader().loadAsync(b.src).then((tx) => { tx.colorSpace = THREE.SRGBColorSpace; b.m.material.map = tx; b.m.material.needsUpdate = true; }).catch(() => {})));
const actOf = (t) => (BD.length ? Math.min(BD.length - 1, Math.floor((Math.max(0, sectionAt(t)) + (sectionAt(t) < 0 ? 0 : 1)) * BD.length / Math.max(1, P.sections.length + 1))) : 0);
const DUST = 220, dustPos = new Float32Array(DUST * 3), dustSeed = [];
{ const r = rng(7); for (let i = 0; i < DUST; i++) dustSeed.push([r() * 12 - 6, r() * 9, r() * 14 - 10, r() * 6.28, 0.08 + r() * 0.18]); }
const dustGeo = new THREE.BufferGeometry(); dustGeo.setAttribute("position", new THREE.BufferAttribute(dustPos, 3));
scene.add(new THREE.Points(dustGeo, new THREE.PointsMaterial({ size: 0.05, map: radialTex([[0, "rgba(255,255,255,1)"], [1, "rgba(255,255,255,0)"]], 64),
  transparent: true, opacity: LIGHT_WORLD || SIMPLE ? 0.0 : 0.45, depthWrite: false, blending: THREE.AdditiveBlending, toneMapped: false })));

// ------------------------------------------------------------------ the hero (laptop, phone, monitor, server rack or none)
const HERO_KIND = P.hero || "none";
const HERO = HERO_KIND !== "none";
const PY = HERO ? 2.66 : 2.0; // the panel zone's centre
const OBJ_TILT = ELEVATED ? -0.3 : 0; // objects lean back to face a high camera
const heroG = new THREE.Group(); world.add(heroG); heroG.visible = HERO;
const heroCol = new THREE.Color(PAL.body || (LIGHT_WORLD ? "#c9c9cf" : "#3a3a42"));
const body = W.material === "clay" || W.material === "toon" ? mk(heroCol) : dress(new THREE.MeshPhysicalMaterial({ color: heroCol, metalness: 0.75, roughness: 0.42, clearcoat: 0.6, clearcoatRoughness: 0.3 }), "metal");
const scr = document.createElement("canvas"); scr.width = 1024; scr.height = 640; const sx = scr.getContext("2d");
const portrait = HERO_KIND === "phone";
const shown = portrait ? Object.assign(document.createElement("canvas"), { width: 640, height: 1024 }) : scr;
const stex = new THREE.CanvasTexture(shown); stex.colorSpace = THREE.SRGBColorSpace; stex.anisotropy = 8;
const screenMat = new THREE.MeshBasicMaterial({ map: stex, toneMapped: false });
let screenMesh = new THREE.Object3D(), hinge = null, keys = [], lid = null, leds = [];
const castAll = (g) => g.traverse((o) => { if (o.isMesh) o.castShadow = true; });
function keyboard(parent, y, z0, scale = 1) {
  const km = () => new THREE.MeshStandardMaterial({ color: LIGHT_WORLD ? 0xe8e8ec : 0x1e1e24, roughness: 0.5, metalness: 0.2 });
  for (let r = 0; r < 4; r++) for (let c = 0; c < 13; c++) { const m = new THREE.Mesh(new RoundedBoxGeometry(0.2 * scale, 0.06, 0.2 * scale, 2, 0.025), km());
    m.position.set((-6 * 0.235 + c * 0.235) * scale, y, z0 + [-0.66, -0.425, -0.19, 0.045][r] * scale); parent.add(m); keys.push(m); }
  const sp = new THREE.Mesh(new RoundedBoxGeometry(1.35 * scale, 0.06, 0.2 * scale, 2, 0.025), km()); sp.position.set(0, y, z0 + 0.28 * scale); parent.add(sp); keys.push(sp);
}
if (FLAT) { /* flatHero() builds it, once the sticker tools exist */ } else if (HERO_KIND === "laptop") {
  const BW = 3.4, BH = 0.14, BD2 = 2.3, LH = 2.1;
  heroG.add(new THREE.Mesh(new RoundedBoxGeometry(BW, BH, BD2, 5, 0.06), body)); keyboard(heroG, BH / 2 + 0.03, 0);
  const pad = new THREE.Mesh(new RoundedBoxGeometry(1.15, 0.012, 0.62, 2, 0.006), body); pad.position.set(0, BH / 2 + 0.004, 0.72); heroG.add(pad);
  hinge = new THREE.Group(); hinge.position.set(0, BH / 2, -BD2 / 2 + 0.04); heroG.add(hinge);
  lid = new THREE.Mesh(new RoundedBoxGeometry(BW, LH, 0.08, 5, 0.04), body); lid.position.set(0, LH / 2, 0); hinge.add(lid);
  screenMesh = new THREE.Mesh(new THREE.PlaneGeometry(3.14, 1.96), screenMat); screenMesh.position.set(0, LH / 2 + 0.02, 0.042); hinge.add(screenMesh);
  heroG.scale.setScalar(0.76);
} else if (HERO_KIND === "monitor") {
  const st = new THREE.Mesh(new RoundedBoxGeometry(1.2, 0.08, 0.8, 3, 0.03), body); st.position.y = 0.04; heroG.add(st);
  const neck = new THREE.Mesh(new RoundedBoxGeometry(0.22, 1.1, 0.12, 2, 0.04), body); neck.position.set(0, 0.6, -0.25); heroG.add(neck);
  hinge = new THREE.Group(); hinge.position.set(0, 1.0, -0.2); heroG.add(hinge);
  lid = new THREE.Mesh(new RoundedBoxGeometry(3.5, 2.15, 0.12, 5, 0.05), body); lid.position.set(0, 0.75, 0); hinge.add(lid);
  screenMesh = new THREE.Mesh(new THREE.PlaneGeometry(3.3, 2.0), screenMat); screenMesh.position.set(0, 0.77, 0.064); hinge.add(screenMesh);
  const kb = new THREE.Mesh(new RoundedBoxGeometry(2.9, 0.08, 1.0, 3, 0.03), body); kb.position.set(0, 0.04, 1.35); heroG.add(kb); keyboard(heroG, 0.1, 1.55, 0.8);
  heroG.scale.setScalar(0.72);
} else if (HERO_KIND === "phone") {
  const dock = new THREE.Mesh(new RoundedBoxGeometry(1.4, 0.18, 0.9, 3, 0.06), body); dock.position.y = 0.09; heroG.add(dock);
  hinge = new THREE.Group(); hinge.position.set(0, 0.16, -0.1); hinge.rotation.x = -0.18; heroG.add(hinge);
  lid = new THREE.Mesh(new RoundedBoxGeometry(1.15, 2.3, 0.11, 6, 0.1), body); lid.position.set(0, 1.15, 0); hinge.add(lid);
  screenMesh = new THREE.Mesh(new THREE.PlaneGeometry(1.03, 2.16), screenMat); screenMesh.position.set(0, 1.15, 0.057); hinge.add(screenMesh);
  heroG.scale.setScalar(0.8);
} else if (HERO_KIND === "server_rack") {
  // a low, wide rack (top at ~1.5) so the panel zone above it stays clear; big front display
  const cab = new THREE.Mesh(new RoundedBoxGeometry(2.3, 1.78, 1.0, 4, 0.06), body); cab.position.y = 0.89; heroG.add(cab);
  const um = new THREE.MeshStandardMaterial({ color: LIGHT_WORLD ? 0xdedee4 : 0x18181d, roughness: 0.45, metalness: 0.4 });
  for (let u = 0; u < 3; u++) { const m = new THREE.Mesh(new RoundedBoxGeometry(2.05, 0.24, 0.04, 2, 0.02), um); m.position.set(0, 0.22 + u * 0.29, 0.51); heroG.add(m);
    for (let k = 0; k < 9; k++) { const l = new THREE.Mesh(new THREE.BoxGeometry(0.07, 0.07, 0.02), new THREE.MeshStandardMaterial({ color: 0x111111, emissive: 0xffffff, emissiveIntensity: 0 })); l.position.set(-0.86 + k * 0.11, 0.22 + u * 0.29, 0.535); heroG.add(l); leds.push(l); } }
  screenMesh = new THREE.Mesh(new THREE.PlaneGeometry(2.05, 0.78), screenMat); screenMesh.position.set(0, 1.27, 0.505); heroG.add(screenMesh);
  heroG.scale.setScalar(0.84);
}
castAll(heroG);
const ring = new THREE.Mesh(new THREE.PlaneGeometry(6.5, 4.6), additive(radialTex([[0, "rgba(255,255,255,0.9)"], [0.4, "rgba(255,255,255,0.25)"], [1, "rgba(255,255,255,0)"]])));
ring.material.fog = true; ring.rotation.x = -Math.PI / 2; ring.position.y = 0.012; ring.visible = HERO && !LIGHT_WORLD && !FLAT; world.add(ring);
const KEYIX = {}; ["1234567890-=", "qwertyuiop[]", "asdfghjkl;'", "zxcvbnm,./"].forEach((row, r) => [...row].forEach((ch, c) => { KEYIX[ch] = r * 13 + c + (r === 3 ? 1 : 0); }));
const keyIndex = (k) => (k === "enter" ? 2 * 13 + 12 : k === "space" || k === " " ? keys.length - 1 : k === "ctrl" ? 3 * 13 : KEYIX[k] ?? null);
const PRESSES = (P.keys || []).map((p) => ({ k: keys.length ? keyIndex(p.key) : 0, at: p.t, amp: p.key === "enter" ? 1.6 : 1.1 })).filter((p) => p.k !== null);

// ------------------------------------------------------------------ canvas drawing helpers + icons
function rr(c, x, y, w, h, r) { c.beginPath(); c.roundRect(x, y, w, h, r); }
let TXT_DEF = null; // the screen sets this: screens are always dark, so their text is always light
function txt(c, s, x, y, size, { w = 700, f = F_CAP, col = TXT_DEF || PANEL_TEXT, al = "left", base = "middle", max = 0 } = {}) {
  c.font = `${w} ${size}px "${f}"`; c.fillStyle = col; c.textAlign = al; c.textBaseline = base;
  if (max && c.measureText(s).width > max) { const k = max / c.measureText(s).width; c.font = `${w} ${Math.floor(size * k)}px "${f}"`; }
  c.fillText(s, x, y);
}
function check(c, x, y, r, col, p = 1) {
  c.lineWidth = r * 0.28; c.lineCap = "round"; c.lineJoin = "round"; c.strokeStyle = col; c.beginPath();
  const pts = [[x - r * 0.5, y], [x - r * 0.12, y + r * 0.4], [x + r * 0.55, y - r * 0.45]];
  c.moveTo(...pts[0]); const k1 = clamp(p * 2), k2 = clamp(p * 2 - 1);
  c.lineTo(lerp(pts[0][0], pts[1][0], k1), lerp(pts[0][1], pts[1][1], k1));
  if (k2 > 0) c.lineTo(lerp(pts[1][0], pts[2][0], k2), lerp(pts[1][1], pts[2][1], k2)); c.stroke();
}
function cross(c, x, y, r, col, p = 1) { c.lineWidth = r * 0.28; c.lineCap = "round"; c.strokeStyle = col; const k1 = clamp(p * 2), k2 = clamp(p * 2 - 1);
  c.beginPath(); c.moveTo(x - r * 0.45, y - r * 0.45); c.lineTo(x - r * 0.45 + r * 0.9 * k1, y - r * 0.45 + r * 0.9 * k1); c.stroke();
  if (k2 > 0) { c.beginPath(); c.moveTo(x + r * 0.45, y - r * 0.45); c.lineTo(x + r * 0.45 - r * 0.9 * k2, y - r * 0.45 + r * 0.9 * k2); c.stroke(); } }
function icon(c, kind, x, y, s, col) {
  c.save(); c.strokeStyle = col; c.fillStyle = col; c.lineWidth = Math.max(2, s * 0.09); c.lineCap = "round"; c.lineJoin = "round";
  const L = (pts, close) => { c.beginPath(); c.moveTo(x + pts[0][0] * s, y + pts[0][1] * s); pts.slice(1).forEach(([a, b]) => c.lineTo(x + a * s, y + b * s)); if (close) c.closePath(); c.stroke(); };
  const O = (a, b, r, fill) => { c.beginPath(); c.arc(x + a * s, y + b * s, r * s, 0, 7); fill ? c.fill() : c.stroke(); };
  const R = (a, b, w, h, r, fill) => { rr(c, x + a * s, y + b * s, w * s, h * s, r * s); fill ? c.fill() : c.stroke(); };
  switch (kind) {
    case "key": O(-0.24, 0, 0.17); L([[-0.07, 0], [0.42, 0]]); L([[0.3, 0], [0.3, 0.14]]); L([[0.18, 0], [0.18, 0.11]]); break;
    case "lock": case "unlock": R(-0.3, -0.04, 0.6, 0.46, 0.07); c.beginPath(); c.arc(x, y - (kind === "unlock" ? 0.2 : 0.06) * s, 0.2 * s, Math.PI, 0); c.stroke();
      if (kind === "lock") L([[-0.2, -0.06], [-0.2, -0.04]]); L([[0.2, kind === "unlock" ? -0.2 : -0.06], [0.2, -0.04]]); O(0, 0.18, 0.05, true); break;
    case "chip": R(-0.28, -0.28, 0.56, 0.56, 0.06); for (let i = -1; i <= 1; i++) { L([[i * 0.15, -0.28], [i * 0.15, -0.42]]); L([[i * 0.15, 0.28], [i * 0.15, 0.42]]); L([[-0.28, i * 0.15], [-0.42, i * 0.15]]); L([[0.28, i * 0.15], [0.42, i * 0.15]]); } R(-0.12, -0.12, 0.24, 0.24, 0.03, true); break;
    case "laptop": R(-0.34, -0.3, 0.68, 0.44, 0.04); L([[-0.46, 0.24], [0.46, 0.24]]); break;
    case "phone": R(-0.2, -0.4, 0.4, 0.8, 0.08); O(0, 0.3, 0.035, true); break;
    case "cloud": c.beginPath(); c.arc(x - 0.18 * s, y + 0.06 * s, 0.17 * s, Math.PI * 0.5, Math.PI * 1.5); c.arc(x + 0.02 * s, y - 0.1 * s, 0.22 * s, Math.PI * 1.1, Math.PI * 1.95); c.arc(x + 0.24 * s, y + 0.06 * s, 0.17 * s, Math.PI * 1.5, Math.PI * 0.5); c.closePath(); c.stroke(); break;
    case "server": for (let i = 0; i < 3; i++) { R(-0.36, -0.38 + i * 0.27, 0.72, 0.2, 0.04); O(-0.22, -0.28 + i * 0.27, 0.035, true); } break;
    case "file": L([[-0.26, -0.4], [0.1, -0.4], [0.28, -0.22], [0.28, 0.4], [-0.26, 0.4]], true); L([[0.1, -0.4], [0.1, -0.22], [0.28, -0.22]]); L([[-0.14, 0], [0.16, 0]]); L([[-0.14, 0.14], [0.1, 0.14]]); break;
    case "folder": L([[-0.4, -0.26], [-0.1, -0.26], [0, -0.16], [0.4, -0.16], [0.4, 0.32], [-0.4, 0.32]], true); break;
    case "copy": R(-0.3, -0.36, 0.44, 0.54, 0.05); R(-0.14, -0.18, 0.44, 0.54, 0.05); break;
    case "shield": c.beginPath(); c.moveTo(x, y - 0.42 * s); c.lineTo(x + 0.34 * s, y - 0.28 * s); c.quadraticCurveTo(x + 0.32 * s, y + 0.22 * s, x, y + 0.42 * s); c.quadraticCurveTo(x - 0.32 * s, y + 0.22 * s, x - 0.34 * s, y - 0.28 * s); c.closePath(); c.stroke(); break;
    case "warning": L([[0, -0.4], [0.42, 0.34], [-0.42, 0.34]], true); L([[0, -0.12], [0, 0.1]]); O(0, 0.22, 0.035, true); break;
    case "check": check(c, x, y, s * 0.55, col); break;
    case "cross": cross(c, x, y, s * 0.6, col); break;
    case "user": O(0, -0.16, 0.16); c.beginPath(); c.arc(x, y + 0.42 * s, 0.32 * s, Math.PI * 1.08, Math.PI * 1.92); c.stroke(); break;
    case "users": O(-0.14, -0.14, 0.13); O(0.18, -0.1, 0.11); c.beginPath(); c.arc(x - 0.14 * s, y + 0.36 * s, 0.26 * s, Math.PI * 1.1, Math.PI * 1.9); c.stroke(); break;
    case "terminal": R(-0.4, -0.3, 0.8, 0.6, 0.06); L([[-0.24, -0.1], [-0.1, 0], [-0.24, 0.1]]); L([[0, 0.12], [0.2, 0.12]]); break;
    case "signature": c.beginPath(); c.moveTo(x - 0.42 * s, y + 0.1 * s); c.bezierCurveTo(x - 0.25 * s, y - 0.4 * s, x - 0.1 * s, y + 0.35 * s, x + 0.05 * s, y - 0.05 * s); c.bezierCurveTo(x + 0.15 * s, y - 0.3 * s, x + 0.25 * s, y + 0.2 * s, x + 0.42 * s, y - 0.02 * s); c.stroke(); L([[-0.4, 0.3], [0.4, 0.3]]); break;
    case "backup": c.beginPath(); c.arc(x, y, 0.32 * s, -Math.PI * 0.2, Math.PI * 1.5); c.stroke(); L([[0.06, -0.42], [0.14, -0.3], [0.0, -0.24]]); break;
    case "eye": c.beginPath(); c.moveTo(x - 0.45 * s, y); c.quadraticCurveTo(x, y - 0.45 * s, x + 0.45 * s, y); c.quadraticCurveTo(x, y + 0.45 * s, x - 0.45 * s, y); c.stroke(); O(0, 0, 0.13, true); break;
    case "bolt": c.beginPath(); [[0.08, -0.44], [-0.24, 0.06], [0, 0.06], [-0.08, 0.44], [0.24, -0.06], [0, -0.06]].forEach(([a, b], i) => (i ? c.lineTo(x + a * s, y + b * s) : c.moveTo(x + a * s, y + b * s))); c.closePath(); c.fill(); break;
    case "link": c.save(); c.translate(x, y); c.rotate(-0.78); rr(c, -0.42 * s, -0.12 * s, 0.46 * s, 0.24 * s, 0.12 * s); c.stroke(); rr(c, -0.04 * s, -0.12 * s, 0.46 * s, 0.24 * s, 0.12 * s); c.stroke(); c.restore(); break;
    case "search": O(-0.06, -0.06, 0.24); L([[0.12, 0.12], [0.36, 0.36]]); break;
    case "clock": O(0, 0, 0.38); L([[0, -0.22], [0, 0], [0.16, 0.1]]); break;
    case "star": c.beginPath(); for (let i = 0; i < 10; i++) { const a = -Math.PI / 2 + i * Math.PI / 5, r = (i % 2 ? 0.17 : 0.4) * s; i ? c.lineTo(x + Math.cos(a) * r, y + Math.sin(a) * r) : c.moveTo(x + Math.cos(a) * r, y + Math.sin(a) * r); } c.closePath(); c.fill(); break;
    case "enter": L([[0.38, -0.36], [0.38, 0.08], [-0.34, 0.08]]); L([[-0.12, -0.14], [-0.36, 0.08], [-0.12, 0.3]]); break;
    case "pages": for (let i = 2; i >= 0; i--) { const o = i * 0.12; R(-0.3 + o, -0.4 + o * 0.6, 0.5, 0.66, 0.05, !i); } break;
    case "plan": { const n = [[-0.32, -0.26], [0.32, -0.26], [0, 0.3]]; L(n, true); n.forEach(([a, b]) => O(a, b, 0.11, true)); break; }
    case "upload": L([[0, 0.3], [0, -0.36]]); L([[-0.22, -0.14], [0, -0.36], [0.22, -0.14]]); L([[-0.38, 0.4], [0.38, 0.4]]); break;
    case "download": L([[0, -0.36], [0, 0.24]]); L([[-0.22, 0.02], [0, 0.24], [0.22, 0.02]]); L([[-0.38, 0.4], [0.38, 0.4]]); break;
    case "database": c.beginPath(); c.ellipse(x, y - 0.28 * s, 0.32 * s, 0.11 * s, 0, 0, 7); c.stroke(); L([[-0.32, -0.28], [-0.32, 0.28]]); L([[0.32, -0.28], [0.32, 0.28]]); c.beginPath(); c.ellipse(x, y + 0.28 * s, 0.32 * s, 0.11 * s, 0, 0, Math.PI); c.stroke(); c.beginPath(); c.ellipse(x, y, 0.32 * s, 0.11 * s, 0, 0, Math.PI); c.stroke(); break;
    case "code": L([[-0.2, -0.24], [-0.42, 0], [-0.2, 0.24]]); L([[0.2, -0.24], [0.42, 0], [0.2, 0.24]]); L([[0.08, -0.32], [-0.08, 0.32]]); break;
    case "mail": R(-0.4, -0.28, 0.8, 0.56, 0.05); L([[-0.4, -0.24], [0, 0.06], [0.4, -0.24]]); break;
    case "money": O(0, 0, 0.38); txt(c, "$", x, y + s * 0.03, s * 0.5, { w: 900, col, al: "center" }); break;
    case "chart": L([[-0.4, 0.36], [0.4, 0.36]]); [[-0.28, 0.1], [-0.02, -0.12], [0.24, -0.34]].forEach(([a, h]) => R(a, h, 0.16, 0.36 - h, 0.02, true)); break;
    case "gear": O(0, 0, 0.2); for (let i = 0; i < 8; i++) { const a = (i * Math.PI) / 4; L([[Math.cos(a) * 0.28, Math.sin(a) * 0.28], [Math.cos(a) * 0.4, Math.sin(a) * 0.4]]); } break;
    case "question": c.beginPath(); c.arc(x, y - 0.14 * s, 0.2 * s, Math.PI * 1.1, Math.PI * 0.45); c.stroke(); L([[0.05, 0.06], [0, 0.16]]); O(0, 0.32, 0.04, true); break;
    default: O(0, 0, 0.3);
  }
  c.restore();
}

// ------------------------------------------------------------------ object builders
const SLOT = { center: [0, 0, 0], left: [-0.84, 0, 0], right: [0.84, 0, 0], upper_left: [-0.98, 0.74, 0.25], upper_right: [0.98, 0.74, 0.25],
  lower_left: [-1.02, -0.5, 0.55], lower_right: [1.02, -0.5, 0.55], front: [0, -0.5, 0.85] }; // outer slots stay inside the 9:16 frame at every camera angle
const SMALL = (slot) => slot.startsWith("upper") || slot.startsWith("lower");
/* OWNER 2026-12-29 ("we have to be dynamic"): each section arranges its objects its own way (P.sections[i].layout):
   stage = the named slots; ring = on a turning ring, the newest swings to the front; conveyor = a belt, each new object
   pushes the others along; stack = a deck, the newest in front, older ones pushed back and up; wall = a grid on a wall;
   path = a zig-zag trail into depth, the newest in front; split = two sides with a divider (compare). Stamps and the
   front slot keep their stage place in every layout. */
const LAYOUT = (s) => (s >= 0 && P.sections[s] && P.sections[s].layout) || "stage";
const layoutOf = (o) => (o.kind === "stamp" || o.slot === "front" ? "stage" : LAYOUT(sectionAt(o.t0 + 0.05)));
const slotPos = (slot) => { const s = SLOT[slot] || SLOT.center; return new THREE.Vector3(s[0], PY + s[1], s[2]); };
function toneCol(o) {
  if (o.tone === "danger") return DANGER; if (o.tone === "safe") return SAFE; if (o.tone === "neutral") return NEUTRAL;
  if (o.tone === "accent") return accent; return secCol(sectionAt(o.t0 + 0.05));
}
// an object's name: big type on a chip of the ground colour, so it reads on any set, backdrop or light (and on a phone)
function drawLabel(l, s) {
  const c = l.ctx, W2 = l.cv.width, H2 = l.cv.height; c.clearRect(0, 0, W2, H2);
  c.font = `800 ${Math.round(H2 * 0.5)}px "${F_CAP}"`; const tw = Math.min(W2 - 8, c.measureText(s).width + H2 * 0.7);
  l.mesh.userData.frac = tw / W2; /* the chip's real share of the plane */
  rr(c, (W2 - tw) / 2, H2 * 0.1, tw, H2 * 0.8, H2 * 0.4); c.fillStyle = GROUND + "c8"; c.fill();
  txt(c, s, W2 / 2, H2 / 2 + 1, H2 * 0.5, { w: 800, al: "center", col: TEXT, max: W2 - H2 * 0.7 }); l.tex.needsUpdate = true;
}
function canvasPlane(w, h, px = 280) {
  const cv = document.createElement("canvas"); cv.width = Math.max(8, Math.round(w * px)); cv.height = Math.max(8, Math.round(h * px));
  const tex = new THREE.CanvasTexture(cv); tex.colorSpace = THREE.SRGBColorSpace; tex.anisotropy = 8;
  const mat = new THREE.MeshBasicMaterial({ map: tex, transparent: true, toneMapped: false, depthWrite: false });
  if (!FLAT) mat.color.setScalar(0.86); /* text and faces stay under the bloom threshold: glow is for lights, never for letters */
  const mesh = new THREE.Mesh(new THREE.PlaneGeometry(w, h), mat); mesh.layers.set(TEXT_LAYER);
  return { mesh, cv, ctx: cv.getContext("2d"), tex, mat };
}
const phys = (col, o = {}) => mk(col, o);
function slab(rec, w, h, d, col, { paper = false, px = 280 } = {}) {
  // paper is paper in every world (a metal or glass world would turn it into a mirror that blooms white)
  const m = paper ? dress(new THREE.MeshStandardMaterial({ color: LIGHT_WORLD ? col : (PAL.neutral || "#a8a39a"), roughness: 0.8, metalness: 0, transparent: true }), "paper") /* bloom works on the lit (HDR) value: a white sheet flares */
    : phys(col, col === FEATURE ? { roughness: 0.3, metalness: 0.3, clearcoat: 0.8, envMapIntensity: 1 } : {});
  rec.g.add(new THREE.Mesh(new RoundedBoxGeometry(w, h, d, 4, Math.min(0.06, d / 2)), m)); rec.mats.push(m); rec.emis.push(m);
  const f = canvasPlane(w, h, px); f.mesh.position.z = d / 2 + 0.003; if (paper) f.mat.color.setScalar(LIGHT_WORLD ? 0.95 : 0.8); /* under the bloom threshold */ rec.g.add(f.mesh); rec.mats.push(f.mat); rec.face = f; rec.w = w; rec.h = h; rec.d = d; return rec;
}
function sizeFor(o) {
  const lay = layoutOf(o), side = lay !== "stage" && lay !== "wall" ? true : o.slot === "left" || o.slot === "right", small = lay === "wall" || (lay === "stage" && SMALL(o.slot));
  if (o.kind === "window" && FLAT) return small ? [1.5, 1.06] : side ? [1.95, 1.36] : [2.4, 1.64]; /* a real page has to be readable */
  if (o.kind === "window") return small ? [1.1, 0.78] : side ? [1.5, 1.06] : o.slot === "front" ? [1.6, 1.1] : [2.3, 1.56];
  if (o.kind === "card") return small ? [1.05, 0.62] : side ? [1.45, 1.15] : [2.5, 0.95];
  if (o.kind === "list") return small ? [1.05, 0.9] : side ? [1.45, 1.4] : [2.2, 1.5];
  if (o.kind === "terminal") return small ? [1.05, 0.7] : side ? [1.45, 1.2] : [2.5, 1.1];
  if (o.kind === "stamp") return [Math.min(2.2, 0.5 + 0.11 * Math.max(4, (o.text || o.label).length)), 0.44];
  return null;
}
function propScale(o) { const lay = layoutOf(o); if (lay === "wall") return 0.62; if (lay !== "stage") return lay === "split" ? 0.92 : 0.86;
  return SMALL(o.slot) ? 0.6 : o.slot === "front" ? 0.7 : o.slot === "center" ? 1.0 : 0.86; }
// ------------------------------------------------------------------ objects made for this short (pipeline/objects3d.py)
const READY = [], IMG_CACHE = {};
function loadImg(src) { return IMG_CACHE[src] || (IMG_CACHE[src] = new Promise((res) => { const im = new Image(); im.onload = () => res(im); im.onerror = () => res(null); im.src = src; })); }
const SVGL = new SVGLoader();
const DARK_PART = new THREE.Color(GROUND).lerp(new THREE.Color(0x000000), LIGHT_WORLD ? 0.55 : 0.35), LIGHT_PART = new THREE.Color(LIGHT_WORLD ? "#ffffff" : TEXT).multiplyScalar(0.86);
function roleCol(role, col) {
  if (role === "detail") return new THREE.Color(FEATURE); if (role === "dark") return DARK_PART.clone(); if (role === "light") return LIGHT_PART.clone();
  if (role === "accent") return (col.equals(accent2) ? accent : accent2).clone(); return col.clone();
}
/* Claude's outline layers -> solid 3D: the body silhouette extruded thick with a soft bevel, each detail glued proud on
   its front; y flipped (SVG y points down), centred, fitted to `size` */
function extrude(rec, layers, view, size, colFor, matFor) {
  const inner = new THREE.Group(), laid = []; let front = 0, n = 0;
  layers.forEach((ly) => { let shapes = [];
    try { SVGL.parse(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${view} ${view}"><path d="${ly.d}"/></svg>`).paths.forEach((pth) => shapes.push(...SVGLoader.createShapes(pth))); } catch (e) { shapes = []; }
    if (!shapes.length) return;
    const first = n === 0, depth = Math.max(view * 0.006, (first ? ly.depth : Math.min(ly.depth, 0.06)) * view), u = view / 100;
    const geo = new THREE.ExtrudeGeometry(shapes, { depth, curveSegments: 14, bevelEnabled: true, bevelSegments: first ? 4 : 2,
      bevelThickness: Math.min((first ? 2.2 : 0.7) * u, depth * 0.3), bevelSize: Math.min((first ? 1.4 : 0.45) * u, depth * 0.2) });
    { const uv = geo.attributes.uv; for (let i = 0; i < uv.count; i++) uv.setXY(i, uv.getX(i) / view, uv.getY(i) / view); } /* surface maps at object scale */
    geo.computeBoundingBox(); const bb = geo.boundingBox;
    /* a dark mark on a dark panel can't be read: there it is drawn light (the same shape, only its colour) */
    const onPanel = ly.role === (LIGHT_WORLD ? "light" : "dark") && laid.some((q) => q.role === "detail" && bb.min.x > q.x0 && bb.max.x < q.x1 && bb.min.y > q.y0 && bb.max.y < q.y1), part = onPanel ? { ...ly, role: LIGHT_WORLD ? "dark" : "light" } : ly; /* on paper the panel is white, so there a light mark turns dark */
    const m = matFor(part, colFor(part)), mesh = new THREE.Mesh(geo, m);
    /* each layer sits on top of every layer it overlaps: a thin check mark is never buried inside a thicker panel */
    geo.computeBoundingBox(); const gb = geo.boundingBox, under = laid.filter((q) => gb.min.x < q.x1 && gb.max.x > q.x0 && gb.min.y < q.y1 && gb.max.y > q.y0);
    const z = first ? 0 : Math.max(front, ...under.map((q) => q.top)) + 0.1 * u; mesh.position.z = z;
    if (first) front = gb.max.z; else laid.push({ role: ly.role, x0: gb.min.x, x1: gb.max.x, y0: gb.min.y, y1: gb.max.y, top: z + gb.max.z });
    inner.add(mesh); rec.mats.push(m); if (ly.role === "body" || ly.role === "accent") rec.emis.push(m); n++; });
  if (!n) return false;
  const s = size / view; inner.scale.set(s, -s, s); inner.updateMatrixWorld(true);
  const box = new THREE.Box3().setFromObject(inner), c = box.getCenter(new THREE.Vector3()), sz = box.getSize(new THREE.Vector3());
  inner.position.sub(c); rec.g.add(inner); rec.w = sz.x; rec.h = sz.y; rec.d = sz.z; return true;
}
// ------------------------------------------------------------------ FLAT: 2D cut-outs (OWNER 2026-12-30, "flat cut-out 2d version")
/* The same outlines, drawn as paper stickers: flat colour, a white cut edge, one soft shadow, no light, no thickness. Each
   sticker is one canvas on a plane facing the camera; its parts drop on one after another as it enters. */
const EDGE_PX = 11, FLAT_PX = 420, FLAT_M = 0.12;
const circ = (x, y, r, hole) => `M${x - r} ${y}A${r} ${r} 0 1 ${hole ? 0 : 1} ${x + r} ${y}A${r} ${r} 0 1 ${hole ? 0 : 1} ${x - r} ${y}Z`;
const rect2 = (x, y, w, h, r) => `M${x + r} ${y}H${x + w - r}A${r} ${r} 0 0 1 ${x + w} ${y + r}V${y + h - r}A${r} ${r} 0 0 1 ${x + w - r} ${y + h}H${x + r}A${r} ${r} 0 0 1 ${x} ${y + h - r}V${y + r}A${r} ${r} 0 0 1 ${x + r} ${y}Z`;
function pathBox(d, view) { const b = { x0: 1e9, x1: -1e9, y0: 1e9, y1: -1e9 };
  try { SVGL.parse(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${view} ${view}"><path d="${d}"/></svg>`).paths.forEach((p) => p.subPaths.forEach((q) => q.getPoints(16).forEach((v) => {
    b.x0 = Math.min(b.x0, v.x); b.x1 = Math.max(b.x1, v.x); b.y0 = Math.min(b.y0, v.y); b.y1 = Math.max(b.y1, v.y); }))); } catch (e) { return null; }
  return b.x1 > b.x0 && b.y1 > b.y0 ? b : null; }
/* parts: [{ d, col }] in a view x view box, the first is the body; s = world units per view unit */
function sticker(parts, view, s, { z = 0 } = {}) {
  const laid = parts.map((p) => ({ ...p, box: pathBox(p.d, view), path: new Path2D(p.d) })).filter((p) => p.box); if (!laid.length) return null;
  const B = laid.reduce((a, p) => ({ x0: Math.min(a.x0, p.box.x0), x1: Math.max(a.x1, p.box.x1), y0: Math.min(a.y0, p.box.y0), y1: Math.max(a.y1, p.box.y1) }), { x0: 1e9, x1: -1e9, y0: 1e9, y1: -1e9 });
  const w = (B.x1 - B.x0) * s, h = (B.y1 - B.y0) * s, f = canvasPlane(w + 2 * FLAT_M, h + 2 * FLAT_M, FLAT_PX), k = s * FLAT_PX; f.mat.side = THREE.DoubleSide; f.mesh.position.z = z;
  const cut = document.createElement("canvas"); cut.width = f.cv.width; cut.height = f.cv.height; const cc = cut.getContext("2d");
  let last = -1;
  const draw = (a) => { // a = seconds since it entered
    const kEnd = Math.min(a, 0.3 + laid.length * 0.09 + 0.3); if (kEnd === last) return; last = kEnd;
    const put = (c, p, i, fn) => { const q = i === 0 ? 1 : backOut((a - 0.16 - i * 0.09) / 0.28, 1.6); if (q <= 0.01) return; const mx = (p.box.x0 + p.box.x1) / 2, my = (p.box.y0 + p.box.y1) / 2;
      c.save(); c.translate(FLAT_M * FLAT_PX, FLAT_M * FLAT_PX); c.scale(k, k); c.translate(mx - B.x0, my - B.y0); c.scale(q, q); c.translate(-mx, -my); fn(c, p, q); c.restore(); };
    cc.clearRect(0, 0, cut.width, cut.height); cc.lineJoin = "round"; cc.fillStyle = cc.strokeStyle = "#ffffff";
    laid.forEach((p, i) => put(cc, p, i, (c, q, z2) => { c.lineWidth = 2 * EDGE_PX / (k * z2); c.stroke(q.path); c.fill(q.path); }));
    const c = f.ctx; c.clearRect(0, 0, f.cv.width, f.cv.height); c.save(); c.shadowColor = LIGHT_WORLD ? "rgba(20,24,30,0.30)" : "rgba(0,0,0,0.6)"; c.shadowBlur = 20; c.shadowOffsetY = 9; c.drawImage(cut, 0, 0); c.restore();
    laid.forEach((p, i) => put(c, p, i, (g, q) => { if (i) { g.shadowColor = "rgba(20,24,30,0.22)"; g.shadowBlur = 6; g.shadowOffsetY = 3; } g.fillStyle = q.col; g.fill(q.path); }));
    f.tex.needsUpdate = true; };
  draw(9); return { ...f, w, h, draw };
}
const flatRect = (w, h, col, r = 0.06, z = 0) => sticker([{ d: rect2(0, 0, w * 100, h * 100, r * 100), col }], Math.max(w, h) * 100, 0.01, { z });
/* outline layers -> coloured parts, with the same rule as extrude(): a mark never disappears on a panel of its own tone */
function flatParts(layers, view, col) { const laid = [];
  return layers.map((ly, i) => { const b = pathBox(ly.d, view); if (!b) return null;
    const onPanel = i && ly.role === (LIGHT_WORLD ? "light" : "dark") && laid.some((q) => q.role === "detail" && b.x0 > q.x0 && b.x1 < q.x1 && b.y0 > q.y0 && b.y1 < q.y1);
    laid.push({ role: ly.role, ...b }); return { d: ly.d, col: hex(roleCol(onPanel ? (LIGHT_WORLD ? "dark" : "light") : ly.role, col)) }; }).filter(Boolean); }
function buildFlat(o, clone) {
  const rec = { o, g: new THREE.Group(), mats: [], emis: [{ emissive: new THREE.Color() }], w: 0.9, h: 0.9, d: 0.02, face: null, label: null, flat: null };
  const col = toneCol(o), chex = hex(col), D = hex(DARK_PART), Lt = "#ffffff", steel = "#a9adb6";
  const add = (st, main = true) => { rec.g.add(st.mesh); rec.mats.push(st.mat); if (main) { rec.flat = st; rec.w = st.w; rec.h = st.h; } return st; };
  const face = (w, h, y = 0, px = 280) => { const f = canvasPlane(w, h, px); f.mesh.position.set(0, y, 0.012); rec.g.add(f.mesh); rec.mats.push(f.mat); rec.face = f; };
  const box = (w, h, c, px, r) => { add(flatRect(w, h, c, r)); face(w, h, 0, px); };
  switch (o.kind) {
    case "shape": { const st = o.svg && sticker(flatParts(o.svg, 100, col), 100, 0.0135); /* a cut-out has no depth to read: it is shown larger */ if (st) add(st); else { box(0.86, 0.86, chex); rec.fallbackTile = true; } break; }
    case "key": add(sticker([{ d: circ(26, 50, 20) + circ(26, 50, 9, true) + rect2(44, 45, 48, 10, 3) + rect2(80, 50, 8, 17, 2) + rect2(66, 50, 8, 13, 2), col: chex }], 100, 0.011)); break;
    case "chip": { let pins = ""; for (let i = 0; i < 6; i++) { const p = 20 + i * 12 - 2.5; pins += rect2(p, 2, 5, 96, 1) + rect2(2, p, 96, 5, 1); }
      add(sticker([{ d: pins, col: steel }, { d: rect2(9, 9, 82, 82, 6), col: "#24242b" }, { d: rect2(33, 36, 34, 34, 5), col: chex }], 100, 0.01)); face(0.86, 0.86); rec.chip = true; break; }
    case "padlock": { const sh = add(sticker([{ d: "M20 60V36A30 30 0 0 1 80 36V60H66V36A16 16 0 0 0 34 36V60Z", col: steel }], 100, 0.0075, { z: -0.01 }), false), grp = new THREE.Group(); rec.g.remove(sh.mesh); sh.mesh.position.y = 0.36; grp.add(sh.mesh); rec.g.add(grp); rec.shackle = grp;
      add(flatRect(0.72, 0.6, chex, 0.08)); face(0.72, 0.6); rec.h = 1.0; break; }
    case "cloud": add(sticker([{ d: "M24 78A20 20 0 0 1 22 38A26 26 0 0 1 70 30A24 24 0 0 1 78 78Z", col: LIGHT_WORLD ? hex(col.clone().lerp(new THREE.Color("#ffffff"), 0.7)) : "#f2f2f4" }], 100, 0.013)); break;
    case "server": add(sticker([0, 1, 2].map((i) => ({ d: rect2(0, 2 + i * 29, 80, 26, 4), col: "#2b2b33" })), 100, 0.01)); face(0.8, 0.84); rec.server = true; break;
    case "shield": add(sticker([{ d: "M50 4L88 18Q86 74 50 96Q14 74 12 18Z", col: chex }], 100, 0.01)); face(0.6, 0.6, 0.02); break;
    case "file": box(0.72, 0.92, "#f7f5ef"); break;
    case "orb": add(sticker([{ d: circ(50, 50, 42), col: hex(col.clone().lerp(new THREE.Color("#ffffff"), 0.65)) }, { d: circ(50, 50, 30), col: chex }, { d: circ(50, 50, 13), col: Lt }], 100, 0.0105)); break;
    case "logo": { const L = o.logo || {}; add(sticker([{ d: rect2(0, 0, 100, 100, 18), col: L.plate || "#f4f3ef" }], 100, 0.01)); const m = L.d && sticker([{ d: L.d, col: L.fg || "#16161a" }], 24, 0.66 / 24, { z: 0.012 }); 
      if (m) { const c = m.ctx, k = 0.66 / 24 * FLAT_PX, b = pathBox(L.d, 24); c.clearRect(0, 0, m.cv.width, m.cv.height); c.save(); c.translate(FLAT_M * FLAT_PX, FLAT_M * FLAT_PX); c.scale(k, k); c.translate(-b.x0, -b.y0); c.fillStyle = L.fg || "#16161a"; c.fill(new Path2D(L.d)); c.restore(); m.tex.needsUpdate = true; add(m, false); } break; }
    case "picture": { box(1.3, 1.3, "#ffffff", 500, 0.03); const f = rec.face; if (o.img) READY.push(loadImg(o.img).then((im) => { if (!im) return; const p = f.cv.width * 0.045; f.ctx.drawImage(im, p, p, f.cv.width - 2 * p, f.cv.height - 2 * p); f.tex.needsUpdate = true; })); rec.still = true; break; }
    case "tile": box(0.86, 0.86, chex, 280, 0.1); break;
    case "counter": box(0.8, 0.8, chex, 280, 0.1); break;
    case "window": { const [w, h] = sizeFor(o); box(w, h, "#1b1b20", 440); if (o.img) READY.push(loadImg(o.img).then((im) => { rec.img = im; })); break; }
    default: { const [w, h] = sizeFor(o) || [0.86, 0.86]; box(w, h, o.kind === "stamp" ? chex : o.kind === "terminal" ? "#121216" : FEATURE); }
  }
  if (!clone && o.label && !["tile", "card", "list", "terminal", "counter", "stamp", "window"].includes(o.kind)) {
    const l = canvasPlane(2.0, 0.33, 300); drawLabel(l, o.label); l.mat.depthTest = false; l.mesh.renderOrder = 20; rec.label = l; world.add(l.mesh); l.mesh.visible = false; }
  rec.g.visible = false; world.add(rec.g); return rec;
}
/* the hero as a cut-out: the same screen, a flat body around it */
function flatHero() {
  const bc = hex(heroCol), dk = hex(heroCol.clone().lerp(new THREE.Color("#000000"), 0.22)), put = (g, st, x, y, z) => { st.mesh.position.set(x, y, z); g.add(st.mesh); };
  hinge = new THREE.Group(); heroG.add(hinge);
  const scrAt = (g, w, h, y, z) => { screenMesh = new THREE.Mesh(new THREE.PlaneGeometry(w, h), screenMat); screenMesh.position.set(0, y, z); g.add(screenMesh); };
  if (HERO_KIND === "laptop") { hinge.position.set(0, 0.2, 0); put(hinge, flatRect(3.44, 2.24, bc, 0.13), 0, 1.12, 0); scrAt(hinge, 3.2, 2.0, 1.13, 0.012);
    put(heroG, sticker([{ d: "M0 0H420V10Q418 22 400 22H20Q2 22 0 10Z", col: bc }, { d: "M170 0H250Q249 9 240 9H180Q171 9 170 0Z", col: dk }], 420, 0.01), 0, 0.1, 0.02); heroG.scale.setScalar(0.66); }
  else if (HERO_KIND === "monitor") { put(heroG, sticker([{ d: "M60 0H100L108 60H52Z", col: dk }, { d: rect2(10, 56, 140, 12, 5), col: bc }], 160, 0.01), 0, 0.34, -0.01); hinge.position.set(0, 0.62, 0); put(hinge, flatRect(3.5, 2.2, bc, 0.1), 0, 1.1, 0); scrAt(hinge, 3.3, 2.0, 1.1, 0.012); heroG.scale.setScalar(0.76); }
  else if (HERO_KIND === "phone") { hinge.position.set(0, 0.02, 0); put(hinge, flatRect(1.17, 2.3, bc, 0.16), 0, 1.15, 0); scrAt(hinge, 1.03, 2.16, 1.15, 0.012); heroG.scale.setScalar(0.84); }
  else if (HERO_KIND === "server_rack") { put(heroG, sticker([{ d: rect2(0, 0, 230, 178, 8), col: bc }, ...[0, 1, 2].map((i) => ({ d: rect2(12, 92 + i * 28, 206, 22, 4), col: dk })), ...[0, 1, 2].flatMap((i) => [0, 1, 2].map((q) => ({ d: circ(26 + q * 13, 103 + i * 28, 3.6), col: q ? hex(SAFE) : hex(accent) })))], 230, 0.01), 0, 0.89, 0); scrAt(heroG, 2.05, 0.78, 1.33, 0.012); heroG.scale.setScalar(0.88); }
}

if (FLAT && HERO) flatHero();
/* the hero is an actor too (OWNER 2026-12-30, "the phone is static ... make it dynamic"): it slides aside, comes close, moves up or
   leaves, at the plan's hero moves (P.poses); arrange() gives the objects whatever room each pose leaves */
const POSES = []; const HB = { w: 1, h: 1, y: 0, s: heroG.scale.x };
if (FLAT && HERO) { heroG.updateMatrixWorld(true); const B = new THREE.Box3().setFromObject(heroG); HB.w = B.max.x - B.min.x; HB.h = B.max.y - B.min.y; HB.y = B.min.y; }
function poseOf(name) { const slim = HERO_KIND === "phone";
  if (name === "away") return { name, x: 0, y: -4.6, s: 1, r: 0 };
  if (name === "close") { const s = Math.min(3.3 / HB.w, 3.5 / HB.h); return { name, x: 0, y: 1.78 - (HB.y + HB.h / 2) * s, s, r: 0 }; }
  if (slim && (name === "left" || name === "right" || name === "top")) { const m = name === "left" ? -1 : 1, s = 1.5; return { name: m < 0 ? "left" : "right", x: m * 0.93, y: 1.72 - (HB.y + HB.h / 2) * s, s, r: -m * 0.045 }; }
  if (!slim && (name === "left" || name === "top")) return { name: "top", x: 0, y: 3.66 - HB.y - HB.h, s: 1, r: 0 };
  return { name: "stand", x: 0, y: 0, s: 1, r: 0 }; }
const poseCut = (q) => q.t + (q.name === "away" ? 0.3 : -0.2); // room is made before it comes, and taken only once it has left
function poseIx(t) { let k = 0; POSES.forEach((q, i) => { if (t >= poseCut(q)) k = i; }); return k; }
function heroAt(t, settled) { if (settled) return POSES[poseIx(t)]; let q = { ...POSES[0] }, lean = 0;
  for (let i = 1; i < POSES.length && t > POSES[i].t; i++) { const n = POSES[i], k = smooth((t - n.t) / 0.7); lean += (n.x - q.x) * -0.16 * Math.sin(Math.PI * k); q = { name: n.name, x: lerp(q.x, n.x, k), y: lerp(q.y, n.y, k), s: lerp(q.s, n.s, k), r: lerp(q.r, n.r, k) }; }
  q.r += lean; return q; }
function build(o, clone = false) {
  if (FLAT) return buildFlat(o, clone);
  const rec = { o, g: new THREE.Group(), mats: [], emis: [], w: 0.9, h: 0.9, d: 0.3, face: null, label: null };
  const col = toneCol(o), chex = hex(col);
  switch (o.kind) {
    case "key": { const m = phys(col, { metalness: 0.85, roughness: 0.3, clearcoat: 0.6, envMapIntensity: 1 });
      const ringM = new THREE.Mesh(new THREE.TorusGeometry(0.2, 0.07, 20, 48), m); ringM.position.x = -0.3;
      const shaft = new THREE.Mesh(new THREE.CylinderGeometry(0.05, 0.05, 0.62, 20), m); shaft.rotation.z = Math.PI / 2; shaft.position.x = 0.16;
      rec.g.add(ringM, shaft); [[0.3, 0.12], [0.4, 0.08], [0.18, 0.1]].forEach(([x, h]) => { const tb = new THREE.Mesh(new RoundedBoxGeometry(0.06, h, 0.06, 2, 0.015), m); tb.position.set(x, -0.04 - h / 2, 0); rec.g.add(tb); });
      rec.mats.push(m); rec.emis.push(m); rec.w = 0.9; rec.h = 0.5; break; }
    case "chip": { const body = phys(0x1a1a20, { metalness: 0.3, roughness: 0.35, clearcoat: 0.8, envMapIntensity: 1 });
      rec.g.add(new THREE.Mesh(new RoundedBoxGeometry(0.86, 0.86, 0.16, 3, 0.04), body)); rec.mats.push(body);
      const pin = phys(0xc9c9cf, { metalness: 0.95, roughness: 0.25, envMapIntensity: 1 }); rec.mats.push(pin);
      for (let i = 0; i < 6; i++) { const p = -0.3 + i * 0.12; [[p, 0.49, 0.06, 0.12], [p, -0.49, 0.06, 0.12], [0.49, p, 0.12, 0.06], [-0.49, p, 0.12, 0.06]].forEach(([x, y, w, h]) => { const pm = new THREE.Mesh(new THREE.BoxGeometry(w, h, 0.05), pin); pm.position.set(x, y, 0); rec.g.add(pm); }); }
      const f = canvasPlane(0.86, 0.86); f.mesh.position.z = 0.083; rec.g.add(f.mesh); rec.mats.push(f.mat); rec.face = f; rec.chip = true;
      const core = phys(col, { emissive: col, emissiveIntensity: 0.25 }); const cm = new THREE.Mesh(new RoundedBoxGeometry(0.34, 0.34, 0.04, 2, 0.02), core); cm.position.z = 0.1; rec.g.add(cm); rec.mats.push(core); rec.emis.push(core);
      rec.w = 1.0; rec.h = 1.0; rec.d = 0.2; break; }
    case "padlock": { const m = phys(col, { clearcoat: 0.6 }); const steel = phys(0xc9c9cf, { metalness: 0.95, roughness: 0.22, envMapIntensity: 1 });
      rec.g.add(new THREE.Mesh(new RoundedBoxGeometry(0.72, 0.6, 0.3, 4, 0.08), m));
      const sh = new THREE.Group(); const arc = new THREE.Mesh(new THREE.TorusGeometry(0.22, 0.055, 16, 40, Math.PI), steel); arc.position.y = 0.26;
      const l1 = new THREE.Mesh(new THREE.CylinderGeometry(0.055, 0.055, 0.22, 16), steel); l1.position.set(-0.22, 0.17, 0);
      const l2 = l1.clone(); l2.position.x = 0.22; sh.add(arc, l1, l2); rec.g.add(sh); rec.shackle = sh;
      const f = canvasPlane(0.72, 0.6); f.mesh.position.z = 0.153; rec.g.add(f.mesh); rec.face = f; rec.mats.push(m, steel, f.mat); rec.emis.push(m); rec.w = 0.75; rec.h = 1.0; break; }
    case "file": slab(rec, 0.72, 0.92, 0.05, "#f2f0ea", { paper: true }); break;
    case "cloud": { const m = phys(0xf2f2f4, { roughness: 0.7, clearcoat: 0, envMapIntensity: 0.8 });
      [[-0.3, -0.04, 0.24], [0, 0.08, 0.32], [0.3, -0.02, 0.25], [0.12, -0.12, 0.22], [-0.12, -0.14, 0.22]].forEach(([x, y, r]) => { const s2 = new THREE.Mesh(new THREE.SphereGeometry(r, 32, 20), m); s2.position.set(x, y, 0); s2.scale.z = 0.7; rec.g.add(s2); });
      rec.mats.push(m); rec.emis.push(m); rec.w = 1.1; rec.h = 0.7; break; }
    case "server": { const m = phys(0x24242b, { metalness: 0.4, roughness: 0.32, clearcoat: 0.8, envMapIntensity: 1 }); rec.mats.push(m);
      const f = canvasPlane(0.8, 0.84); for (let i = 0; i < 3; i++) { const b = new THREE.Mesh(new RoundedBoxGeometry(0.8, 0.26, 0.5, 3, 0.04), m); b.position.y = -0.29 + i * 0.29; rec.g.add(b); }
      f.mesh.position.z = 0.252; rec.g.add(f.mesh); rec.mats.push(f.mat); rec.face = f; rec.server = true; rec.w = 0.85; rec.h = 0.9; break; }
    case "shield": { const sh = new THREE.Shape(); sh.moveTo(0, 0.46); sh.lineTo(0.38, 0.32); sh.quadraticCurveTo(0.36, -0.24, 0, -0.46); sh.quadraticCurveTo(-0.36, -0.24, -0.38, 0.32); sh.closePath();
      const geo = new THREE.ExtrudeGeometry(sh, { depth: 0.16, bevelEnabled: true, bevelThickness: 0.04, bevelSize: 0.04, bevelSegments: 4 }); geo.translate(0, 0, -0.1);
      const m = phys(col, { clearcoat: 0.5 }); rec.g.add(new THREE.Mesh(geo, m)); const f = canvasPlane(0.6, 0.6); f.mesh.position.set(0, 0.04, 0.115); rec.g.add(f.mesh);
      rec.face = f; rec.mats.push(m, f.mat); rec.emis.push(m); rec.w = 0.85; rec.h = 1.0; break; }
    case "tile": slab(rec, 0.86, 0.86, 0.34, chex); break;
    case "counter": slab(rec, 0.8, 0.8, 0.24, chex); break;
    case "stamp": { const [w, h] = sizeFor(o); slab(rec, w, h, 0.07, chex); break; }
    case "card": case "list": case "terminal": { const [w, h] = sizeFor(o); slab(rec, w, h, 0.1, o.kind === "terminal" ? "#121216" : FEATURE); break; }
    case "shape": { const ok = o.svg && extrude(rec, o.svg, 100, 1.0, (ly) => roleCol(ly.role, col), (ly, c) => mk(c, ly.role === "dark" ? { roughness: 0.85 } : {}));
      if (!ok) { slab(rec, 0.86, 0.86, 0.34, chex); rec.fallbackTile = true; } break; }
    case "logo": { const L = o.logo || {}, pc = new THREE.Color(L.plate || "#f4f3ef"); if (relLum(L.plate || "#f4f3ef") > 0.5) pc.multiplyScalar(0.66); /* a lit white badge would bloom into a blob */
      const plateM = new THREE.MeshPhysicalMaterial({ color: pc, roughness: 0.5, metalness: 0, clearcoat: 0.25, clearcoatRoughness: 0.5, envMapIntensity: 0.3, transparent: true });
      rec.g.add(new THREE.Mesh(new RoundedBoxGeometry(1.0, 1.0, 0.18, 5, 0.16), plateM)); rec.mats.push(plateM); rec.emis.push(plateM);
      const mark = { g: new THREE.Group(), mats: rec.mats, emis: rec.emis };
      if (L.d && extrude(mark, [{ role: "body", depth: 0.22, d: L.d }], 24, 0.66, () => new THREE.Color(L.fg || "#16161a"),
        (ly, c) => new THREE.MeshPhysicalMaterial({ color: relLum(hex(c)) > 0.5 ? c.multiplyScalar(0.8) : c, roughness: 0.4, metalness: 0.05, clearcoat: 0.4, envMapIntensity: 0.35, transparent: true }))) { mark.g.position.z = 0.09 + mark.d / 2; rec.g.add(mark.g); }
      rec.w = 1.0; rec.h = 1.0; rec.d = 0.18; break; }
    case "picture": { const S2 = 1.2, frame = mk(new THREE.Color(FEATURE), { roughness: 0.45 });
      rec.g.add(new THREE.Mesh(new RoundedBoxGeometry(S2 + 0.1, S2 + 0.1, 0.07, 3, 0.03), frame));
      const pm = new THREE.MeshBasicMaterial({ color: 0xdcdcdc, transparent: true, toneMapped: false }); /* under the bloom threshold */
      const pl = new THREE.Mesh(new THREE.PlaneGeometry(S2, S2), pm); pl.position.z = 0.037; rec.g.add(pl); rec.mats.push(frame, pm); rec.emis.push(frame);
      if (o.img) READY.push(loadImg(o.img).then((im) => { if (!im) return; const tx = new THREE.Texture(im); tx.colorSpace = THREE.SRGBColorSpace; tx.anisotropy = 8; tx.needsUpdate = true; pm.map = tx; pm.needsUpdate = true; }));
      rec.w = S2 + 0.1; rec.h = S2 + 0.1; rec.d = 0.07; break; }
    case "window": { const [w, h] = sizeFor(o); slab(rec, w, h, 0.08, "#1b1b20", { px: 440 }); if (o.img) READY.push(loadImg(o.img).then((im) => { rec.img = im; })); break; }
    case "orb": { const core = new THREE.MeshPhysicalMaterial({ color: "#ffffff", emissive: "#ffffff", emissiveIntensity: 0.5, roughness: 0.2, transparent: true }); /* a soft light, not a white blob */
      const rm = new THREE.MeshStandardMaterial({ color: 0xffffff, emissive: col, emissiveIntensity: 1, transparent: true });
      const r1 = new THREE.Mesh(new THREE.TorusGeometry(0.34, 0.025, 16, 96), rm), r2 = new THREE.Mesh(new THREE.TorusGeometry(0.42, 0.022, 16, 96), rm);
      rec.g.add(new THREE.Mesh(new THREE.SphereGeometry(0.2, 40, 28), core), r1, r2); rec.rings = [r1, r2]; rec.mats.push(core, rm); rec.w = 0.9; rec.h = 0.9; break; }
  }
  if (!clone && o.label && !["tile", "card", "list", "terminal", "counter", "stamp", "window"].includes(o.kind)) {
    const l = canvasPlane(2.0, 0.33, 300); drawLabel(l, o.label); l.mat.depthTest = false; l.mesh.renderOrder = 20; /* a name is always readable, never hidden behind an object */ rec.label = l; world.add(l.mesh); l.mesh.visible = false;
  }
  rec.g.traverse((x) => { if (x.isMesh && !x.material.map) x.castShadow = true; });
  rec.g.visible = false; world.add(rec.g); return rec;
}
// overlays: a mark badge and a crack decal on any object
function overlay(rec, w, h) { const p = canvasPlane(w, h, 260); p.mesh.position.z = rec.d / 2 + 0.03; rec.g.add(p.mesh); rec.mats.push(p.mat); return p; }

// ------------------------------------------------------------------ objects + their beats
const BY_OBJ = {}; P.beats.forEach((b) => { (BY_OBJ[b.obj] = BY_OBJ[b.obj] || []).push(b); });
const OBJS = P.objects.map((o) => {
  const rec = build(o); rec.beats = (BY_OBJ[o.id] || []).slice().sort((a, b) => a.t - b.t);
  rec.flyInto = rec.beats.find((b) => b.do === "fly_into"); rec.launch = rec.beats.find((b) => b.do === "launch_from");
  rec.end = rec.flyInto ? Math.min(o.t1, rec.flyInto.t + 0.45) : o.t1;
  if (rec.beats.some((b) => b.do === "mark" || (b.do === "lock" && o.kind !== "padlock") || (b.do === "unlock" && o.kind !== "padlock"))) rec.mark = overlay(rec, 0.42, 0.42);
  if (rec.beats.some((b) => b.do === "crack")) rec.crack = overlay(rec, rec.w * 0.95, rec.h * 0.95);
  rec.clones = []; rec.beats.filter((b) => b.do === "copies").forEach((b) => { const n = clamp(b.value || 4, 2, 6);
    for (let i = 0; i < n; i++) rec.clones.push({ b, i, n, rec: build({ ...o, label: "" }, true) }); });
  if (rec.mark) { rec.mark.mesh.position.set(rec.w / 2 - 0.02, rec.h / 2 + 0.05, rec.d / 2 + 0.06) /* on the corner, clear of a card's own title */; }
  return rec;
});
const OBJ = Object.fromEntries(OBJS.map((r) => [r.o.id, r]));
const beams = P.beats.filter((b) => b.do === "connect").map((b) => {
  const m = new THREE.MeshBasicMaterial({ color: 0xffffff, transparent: true, toneMapped: false, depthWrite: false });
  const beam = new THREE.Mesh(new THREE.CylinderGeometry(0.022, 0.022, 1, 12), m); world.add(beam); beam.visible = false;
  const dots = [0, 1, 2].map(() => { const d = new THREE.Mesh(new THREE.SphereGeometry(0.05, 16, 12), m.clone()); world.add(d); d.visible = false; return d; });
  return { b, beam, dots, m };
});

// ------------------------------------------------------------------ layouts (see LAYOUT above) + the set piece of each
const SEC_RECS = P.sections.map(() => []);
OBJS.forEach((rec) => { rec.lay = layoutOf(rec.o); if (rec.lay !== "stage") { const s = sectionAt(rec.o.t0 + 0.05); if (s >= 0) SEC_RECS[s].push(rec); else rec.lay = "stage"; } });
SEC_RECS.forEach((rs) => { rs.sort((a, b) => a.o.t0 - b.o.t0); rs.forEach((r, i) => { r.li = i; r.peers = rs; }); });
const aliveW = (r, t) => smooth((t - r.o.t0) / 0.6) * (1 - smooth((t - r.end) / 0.5));
const newer = (rec, t) => rec.peers.reduce((s, r) => s + (r.li > rec.li ? aliveW(r, t) : 0), 0);
const RING_R = 1.05, RING_Z = -RING_R * 0.55;
function ringRot(rs, t) { let rot = 0; const n = Math.max(4, rs.length); rs.forEach((r) => { if (t >= r.o.t0) rot = lerp(rot, -r.li * 2 * Math.PI / n, smooth((t - r.o.t0) / 0.8)); }); return rot; }
function layoutPos(rec, t) { // [x, y, z, scale] in the panel zone
  const k = newer(rec, t);
  switch (rec.lay) {
    case "ring": { const n = Math.max(4, rec.peers.length), a = rec.li * 2 * Math.PI / n + ringRot(rec.peers, t); return [RING_R * Math.sin(a), PY - 0.12 + 0.3 * (1 - Math.cos(a)), RING_R * Math.cos(a) + RING_Z, 1 - 0.14 * (1 - Math.cos(a))]; }
    case "conveyor": return [0.8 - 0.8 * k, PY - 0.05, 0.1, 1];
    case "stack": { const q = Math.min(1, k); return [(rec.li % 2 ? 0.72 : -0.72) * q, PY - 0.2 + 0.92 * q, 0.35 - 0.5 * q, 1 - 0.46 * q]; } // the older one steps up to a corner, small and whole
    case "wall": { const c = rec.li % 3, r = Math.floor(rec.li / 3) % 2; return [(c - 1) * 0.98, PY + 0.48 - r * 0.98, -0.35, 1]; }
    case "path": { const q = Math.min(1, k); return [0.62 * Math.sin(k * 1.9 + 0.3), PY - 0.24 + 0.94 * q, 0.42 - 0.6 * k, 1 - 0.45 * q]; }
    case "split": { const s = rec.o.slot, side = s.includes("left") ? -1 : s.includes("right") ? 1 : 0, dy = s.startsWith("upper") ? 0.62 : s.startsWith("lower") ? -0.5 : 0; return [side * 0.74, PY + dy, 0.05, rec.face && rec.w > 1.2 ? 0.8 : 1]; }
  }
  return [0, PY, 0, 1];
}
const DRESS = P.sections.map((s, i) => {
  const lay = LAYOUT(i); if (lay === "stage" || FLAT || (SIMPLE && lay !== "conveyor")) return null; /* OWNER 2026-12-30: no panel, ring, trail or divider running behind objects and the phone; only the belt, which things stand on */
  const g = new THREE.Group(); world.add(g); const col = SEC_COL[i], glows = [], solids = [];
  const glowMat = () => { const m = new THREE.MeshBasicMaterial({ color: col.clone().lerp(new THREE.Color(0xffffff), 0.2).multiplyScalar(0.9), transparent: true, opacity: 0, toneMapped: false, depthWrite: false }); glows.push(m); return m; };
  const solid = (c, o = {}) => { const m = mk(c, o); m.transparent = true; m.opacity = 0; solids.push(m); return m; };
  const rec = { g, glows, solids, lay, i, spin: null, belt: null };
  if (lay === "ring") { const m = glowMat(), sp = new THREE.Group(); sp.position.set(0, PY - 0.62, RING_Z); g.add(sp); rec.spin = sp;
    const tor = new THREE.Mesh(new THREE.TorusGeometry(RING_R, 0.014, 8, 160), m); tor.rotation.x = Math.PI / 2; sp.add(tor);
    for (let k = 0; k < 28; k++) { const d = new THREE.Mesh(new THREE.SphereGeometry(k % 7 ? 0.018 : 0.04, 10, 8), m); const a = k / 28 * Math.PI * 2; d.position.set(Math.sin(a) * RING_R, 0, Math.cos(a) * RING_R); sp.add(d); } }
  if (lay === "conveyor") { const belt = new THREE.Mesh(new RoundedBoxGeometry(3.4, 0.1, 0.75, 3, 0.04), solid(new THREE.Color(FEATURE).lerp(new THREE.Color(GROUND), 0.3), { roughness: 0.55 })); belt.position.set(0, PY - 0.66, 0.1); g.add(belt);
    const cv = document.createElement("canvas"); cv.width = 512; cv.height = 64; const c = cv.getContext("2d"); c.strokeStyle = "#ffffff"; c.lineWidth = 6;
    for (let x = -64; x < 576; x += 64) { c.beginPath(); c.moveTo(x, 8); c.lineTo(x + 22, 32); c.lineTo(x, 56); c.stroke(); }
    const tx = new THREE.CanvasTexture(cv); tx.wrapS = THREE.RepeatWrapping; tx.repeat.set(3, 1); const m = glowMat(); m.map = tx; m.color.multiplyScalar(0.8);
    const top = new THREE.Mesh(new THREE.PlaneGeometry(3.3, 0.3), m); top.rotation.x = -Math.PI / 2; top.position.set(0, PY - 0.605, 0.1); g.add(top); rec.belt = tx;
    [-1.7, 1.7].forEach((x) => { const r = new THREE.Mesh(new THREE.CylinderGeometry(0.075, 0.075, 0.78, 24), solid(new THREE.Color(0x9a9aa3), { metalness: 0.9, roughness: 0.3 })); r.rotation.x = Math.PI / 2; r.position.set(x, PY - 0.66, 0.1); g.add(r); }); }
  if (lay === "wall") { const w2 = new THREE.Mesh(new RoundedBoxGeometry(3.2, 2.15, 0.06, 3, 0.03), solid(new THREE.Color(GROUND).lerp(MOOD[i], 0.3), { roughness: 0.35 })); w2.position.set(0, PY - 0.02, -0.66); g.add(w2); rec.solidMax = 0.42; }
  if (lay === "path") { const m = glowMat(); for (let u = 0; u <= 4.01; u += 0.12) { const d = new THREE.Mesh(new THREE.SphereGeometry(0.022, 8, 6), m); d.position.set(0.62 * Math.sin(u * 1.9 + 0.3), PY - 0.72 + 0.3 * u, 0.42 - 0.6 * u); g.add(d); } }
  if (lay === "split") { const m = glowMat(); const dv = new THREE.Mesh(new THREE.BoxGeometry(0.02, SIMPLE ? 1.7 : 2.5, 0.02), m); dv.position.set(0, PY + (SIMPLE ? -0.12 : 0.05), 0); g.add(dv);
    [-1, 1].forEach((sd) => { const pool = new THREE.Mesh(new THREE.CircleGeometry(0.62, 48), glowMat()); pool.rotation.x = -Math.PI / 2; pool.position.set(sd * 0.74, PY - 0.72, 0.05); pool.material.color.copy(sd < 0 ? accent : accent2).multiplyScalar(0.55); g.add(pool); }); }
  return rec;
}).filter(Boolean);
function placeDress(t) {
  DRESS.forEach((d) => { const st = SECT_T[d.i], nx = d.i + 1 < SECT_T.length ? SECT_T[d.i + 1] : (P.recap ?? DUR + 1);
    const op = smooth((t - st) / 0.5) * (1 - smooth((t - nx + 0.25) / 0.4)); d.g.visible = op > 0.004; if (!d.g.visible) return;
    d.glows.forEach((m) => (m.opacity = 0.75 * op)); d.solids.forEach((m) => (m.opacity = op * (d.solidMax ?? 1))); d.g.position.y = (1 - op) * -0.5;
    if (d.spin) d.spin.rotation.y = ringRot(SEC_RECS[d.i], t) + t * 0.05;
    if (d.belt) d.belt.offset.x = -(t * 0.3 + SEC_RECS[d.i].reduce((s, r) => s + smooth((t - r.o.t0) / 0.6), 0) * 0.95 / 1.1); });
}

// section tiles
const TILES = P.sections.map((s, i) => {
  const rec = build({ id: "_tile" + i, kind: "tile", slot: "center", label: s.title, icon: s.icon, tone: "section", t0: s.t + 0.01, t1: DUR });
  const c = rec.face.ctx, S = rec.face.cv.width; rec.drawTile = () => { c.clearRect(0, 0, S, S);
    const hi = c.createLinearGradient(0, 0, 0, S); hi.addColorStop(0, "rgba(255,255,255,0.12)"); hi.addColorStop(1, "rgba(255,255,255,0)"); c.fillStyle = hi; rr(c, 10, 10, S - 20, S - 20, 34); c.fill();
    const ink = inkOn(hex(SEC_COL[i])); icon(c, s.icon, S / 2, S * 0.42, S * 0.42, ink); txt(c, s.title.toUpperCase(), S / 2, S * 0.83, S * 0.085, { w: 800, al: "center", col: ink, max: S * 0.86 });
    txt(c, String(i + 1), S * 0.11, S * 0.12, S * 0.1, { w: 900, col: ink + "cc" }); rec.face.tex.needsUpdate = true; };
  return rec;
});

// ------------------------------------------------------------------ faces (drawn from the beats that have happened)
/* a text panel's face carries its own unlit backing in the panel colour: however a warm lamp or a light world lights the
   slab, the letters keep their contrast (a lit slab read as pale peach under white text) */
function panelBack(c, w, h) { rr(c, 4, 4, w - 8, h - 8, Math.min(w, h) * 0.08); c.fillStyle = FEATURE; c.fill(); }
function beatsUpTo(rec, kind, t) { return rec.beats.filter((b) => b.do === kind && b.t <= t); }
function drawFace(rec, t) {
  const f = rec.face; if (!f || rec.still) return; /* a painting is drawn once, when it loads */ const o = rec.o, c = f.ctx, w = f.cv.width, h = f.cv.height, col = hex(toneCol(o));
  c.clearRect(0, 0, w, h);
  if (o.kind === "window") { if (rec.drawn) return; const bar = Math.round(h * 0.11);
    c.fillStyle = "#1b1b20"; c.fillRect(0, 0, w, h); c.fillStyle = "#2c2c34"; c.fillRect(0, 0, w, bar);
    ["#ff6159", "#ffbd2e", "#28c941"].forEach((d, i) => { c.fillStyle = d; c.beginPath(); c.arc(bar * 0.55 + i * bar * 0.5, bar / 2, bar * 0.16, 0, 7); c.fill(); });
    rr(c, bar * 2.1, bar * 0.2, w - bar * 2.6, bar * 0.6, bar * 0.3); c.fillStyle = "#16161b"; c.fill();
    txt(c, o.text || o.label || "", bar * 2.4, bar / 2 + 1, bar * 0.36, { w: 600, col: "#c9c9d0", max: w - bar * 3.2 });
    if (rec.img) { const im = rec.img, dh = h - bar, sh = Math.min(im.height, dh * im.width / w); c.drawImage(im, 0, 0, im.width, sh, 0, bar, w, sh * w / im.width); }
    rec.drawn = !!rec.img; f.tex.needsUpdate = true; return; }
  if ((o.kind === "tile" || rec.fallbackTile) && !rec.drawTile) { const hi = c.createLinearGradient(0, 0, 0, h); hi.addColorStop(0, "rgba(255,255,255,0.12)"); hi.addColorStop(1, "rgba(255,255,255,0)");
    c.fillStyle = hi; rr(c, 10, 10, w - 20, h - 20, 34); c.fill(); icon(c, o.icon || "star", w / 2, h * 0.42, w * 0.42, inkOn(col)); txt(c, (o.label || "").toUpperCase(), w / 2, h * 0.83, w * 0.085, { w: 800, al: "center", col: inkOn(col), max: w * 0.86 }); }
  else if (o.kind === "counter") { const cs = beatsUpTo(rec, "count", t); let v = 0, from = 0;
    cs.forEach((b, i) => { from = i ? cs[i - 1].value || 0 : 0; v = Math.round(lerp(from, b.value || 0, expoOut((t - b.t) / 0.6))); });
    txt(c, String(v), w / 2, h * 0.45, h * 0.5, { w: 400, f: F_NUM, al: "center", col: inkOn(col), max: w * 0.86 }); txt(c, (o.text || o.label || "").toUpperCase(), w / 2, h * 0.8, h * 0.12, { w: 800, al: "center", col: inkOn(col), max: w * 0.86 }); }
  else if (o.kind === "stamp") { txt(c, (o.text || o.label).toUpperCase(), w / 2, h / 2 + 2, h * 0.42, { w: 800, al: "center", col: inkOn(col), f: F_CAP, max: w * 0.9 }); }
  else if (o.kind === "card") { panelBack(c, w, h); const types = beatsUpTo(rec, "type", t); const line = types.length ? types[types.length - 1].text : o.text;
    const k = types.length ? clamp((t - types[types.length - 1].t) / 0.45) : 1; const shown = line.slice(0, Math.ceil(line.length * k));
    if (o.icon && w / h < 2) { const s = h * 0.36, pad = h * 0.1; rr(c, pad, pad, s, s, s * 0.2); c.fillStyle = col + "33"; c.fill(); icon(c, o.icon, pad + s / 2, pad + s / 2, s * 0.66, col);
      txt(c, (o.label || "").toUpperCase(), pad + s + pad * 0.7, pad + s / 2, h * 0.13, { w: 700, f: F_MONO, col, max: w - s - pad * 2.7 - h * 0.12 });
      txt(c, shown, pad, h * 0.72, h * 0.22, { w: 800, max: w - pad * 2 }); f.tex.needsUpdate = true; return; }
    const ix = o.icon ? h * 0.5 : 0; if (o.icon) { rr(c, h * 0.12, h * 0.12, h * 0.76, h * 0.76, h * 0.14); c.fillStyle = col + "33"; c.fill(); icon(c, o.icon, h * 0.5, h * 0.5, h * 0.5, col); }
    txt(c, (o.label || "").toUpperCase(), ix + h * 0.6 * (o.icon ? 1 : 0) + 36, h * 0.3, Math.min(34, h * 0.16), { w: 700, f: F_MONO, col, max: w - ix - (o.icon ? h * 0.6 : 0) - 130 });
    txt(c, shown, ix + h * 0.6 * (o.icon ? 1 : 0) + 36, h * 0.62, Math.min(74, h * 0.3), { w: 800, max: w - ix - h * 0.6 - 60 }); }
  else if (o.kind === "list") { panelBack(c, w, h); txt(c, (o.label || "").toUpperCase(), 34, 44, 30, { w: 700, f: F_MONO, col, max: w - 60 });
    const n = beatsUpTo(rec, "next_item", t); const rowH = Math.min(72, (h - 90) / Math.max(1, o.items.length));
    o.items.forEach((it, i) => { const b = n[i]; if (!b) return; const k = clamp((t - b.t) / 0.22), y = 96 + i * rowH + (1 - expoOut(k)) * 18;
      c.globalAlpha = k; rr(c, 24, y - rowH * 0.4, w - 48, rowH * 0.8, 14); c.fillStyle = "#ffffff10"; c.fill();
      check(c, 58, y, rowH * 0.22, col, clamp((t - b.t - 0.1) / 0.2)); txt(c, it, 96, y + 2, Math.min(38, rowH * 0.5), { w: 700, max: w - 130 }); c.globalAlpha = 1; }); }
  else if (o.kind === "terminal") { c.fillStyle = "#2a2a32"; c.fillRect(0, 0, w, 46); ["#ff6159", "#ffbd2e", "#28c941"].forEach((d, i) => { c.fillStyle = d; c.beginPath(); c.arc(28 + i * 26, 23, 8, 0, 7); c.fill(); });
    if (o.label) txt(c, o.label, w / 2, 24, 22, { w: 700, f: F_MONO, col: SCREEN_TEXT + "99", al: "center" });
    const types = beatsUpTo(rec, "type", t); const lh = Math.min(56, (h - 70) / Math.max(4, types.length)); const first = Math.max(0, types.length - Math.floor((h - 70) / lh));
    types.slice(first).forEach((b, i) => { const k = clamp((t - b.t) / Math.max(0.25, Math.min(0.7, b.text.length * 0.03))), s = b.text.slice(0, Math.ceil(b.text.length * k));
      txt(c, "$", 26, 80 + i * lh, lh * 0.6, { w: 700, f: F_MONO, col }); txt(c, s, 60, 80 + i * lh, lh * 0.6, { w: 500, f: F_MONO, col: SCREEN_TEXT, max: w - 80 });
      if (i === types.length - 1 - first && Math.floor(t * 2.4) % 2 === 0) { c.font = `500 ${lh * 0.6}px "${F_MONO}"`; c.fillStyle = col; c.fillRect(64 + c.measureText(s).width, 80 + i * lh - lh * 0.3, lh * 0.32, lh * 0.6); } }); }
  else if (o.kind === "file") { c.fillStyle = INK + "22"; c.beginPath(); c.moveTo(w * 0.72, 0); c.lineTo(w, h * 0.22); c.lineTo(w * 0.72, h * 0.22); c.fill();
    if (o.icon) icon(c, o.icon, w / 2, h * 0.38, w * 0.42, INK); for (let l = 0; l < 3; l++) { c.fillStyle = INK + "44"; c.fillRect(w * 0.16, h * (0.66 + l * 0.08), w * (0.68 - l * 0.14), h * 0.03); } }
  else if (rec.chip) { txt(c, (o.label || "").toUpperCase(), w / 2, h * 0.17, h * 0.1, { w: 800, f: F_MONO, col: SCREEN_TEXT + "cc", al: "center", max: w * 0.8 }); }
  else if (o.kind === "padlock") { c.fillStyle = INK + "aa"; c.beginPath(); c.arc(w / 2, h * 0.45, h * 0.09, 0, 7); c.fill(); c.fillRect(w / 2 - h * 0.035, h * 0.45, h * 0.07, h * 0.22); }
  else if (rec.server) { for (let i = 0; i < 3; i++) { const y = h * (0.15 + i * 0.345); for (let k = 0; k < 3; k++) { c.fillStyle = (k === 0 ? col : "#5fd384") + (Math.sin(t * 6 + i * 2 + k) > 0 ? "ff" : "55"); c.beginPath(); c.arc(w * (0.12 + k * 0.08), y, h * 0.03, 0, 7); c.fill(); }
    c.fillStyle = "#ffffff18"; c.fillRect(w * 0.42, y - h * 0.02, w * 0.48, h * 0.04); } }
  else if (o.kind === "shield") { icon(c, o.icon || "check", w / 2, h / 2, w * 0.6, inkOn(col)); }
  f.tex.needsUpdate = true;
}
function drawMark(rec, t) { const m = rec.mark; if (!m) return; const c = m.ctx, s = m.cv.width; c.clearRect(0, 0, s, s);
  const bs = rec.beats.filter((b) => (b.do === "mark" || b.do === "lock" || b.do === "unlock") && b.t <= t); if (!bs.length) { m.mesh.visible = false; return; }
  const b = bs[bs.length - 1], k = backOut((t - b.t) / 0.3, 2.4); m.mesh.visible = true; m.mesh.scale.setScalar(Math.max(0.01, lerp(1.8, 1, clamp(k)) * clamp((t - b.t) / 0.08)));
  const good = b.text === "check" || b.do === "lock", bad = b.text === "cross"; const cc = hex(good ? SAFE : bad ? DANGER : toneCol(rec.o));
  c.fillStyle = cc; c.beginPath(); c.arc(s / 2, s / 2, s * 0.46, 0, 7); c.fill();
  const ink = inkOn(cc);
  if (b.do === "lock" || b.do === "unlock") icon(c, b.do, s / 2, s / 2, s * 0.62, ink);
  else if (good) check(c, s / 2, s / 2 + 3, s * 0.3, ink, clamp((t - b.t) / 0.2)); else if (bad) cross(c, s / 2, s / 2, s * 0.36, ink, clamp((t - b.t) / 0.2));
  else txt(c, b.text.toUpperCase(), s / 2, s / 2 + 2, s * 0.2, { w: 900, al: "center", col: ink, max: s * 0.8 }); m.tex.needsUpdate = true; }
function drawCrack(rec, t) { const cr = rec.crack; if (!cr) return; const b = rec.beats.find((x) => x.do === "crack"); const k = clamp((t - b.t) / 0.3);
  cr.mesh.visible = k > 0; if (k <= 0) return; const c = cr.ctx, w = cr.cv.width, h = cr.cv.height, r = rng(rec.o.id.length * 31 + 5); c.clearRect(0, 0, w, h);
  c.strokeStyle = hex(DANGER); c.lineWidth = 5; c.lineCap = "round";
  for (let n = 0; n < 4; n++) { c.beginPath(); let x = w * (0.45 + r() * 0.1), y = h * (0.45 + r() * 0.1); c.moveTo(x, y); const a = n * 1.6 + r();
    for (let s2 = 0; s2 < 5 * k; s2++) { x += Math.cos(a + (r() - 0.5)) * w * 0.09; y += Math.sin(a + (r() - 0.5)) * h * 0.09; c.lineTo(x, y); } c.stroke(); }
  cr.tex.needsUpdate = true; }

// ------------------------------------------------------------------ placing an object for a frame
const tmpV = new THREE.Vector3();
function fade(rec, op) { rec.mats.forEach((m) => (m.opacity = op)); rec.g.visible = op > 0.004; }
function targetPos(name, out) {
  if (name === "screen" || name === "hero") return screenMesh.getWorldPosition(out);
  const r = OBJ[name]; if (r) return out.copy(r.g.position);
  return out.copy(slotPos(name));
}
function baseSlot(rec, t) { // the slot position, following any move_to
  let p = slotPos(rec.o.slot); rec.beats.filter((b) => b.do === "move_to" && b.t <= t + 0.5).forEach((b) => { p = p.clone().lerp(slotPos(b.target), smooth((t - b.t) / 0.55)); }); return p;
}
function place(rec, t) {
  const o = rec.o, t0 = rec.launch ? Math.min(o.t0, rec.launch.t) : o.t0;
  if (t < t0 || t > rec.end + 0.36) { fade(rec, 0); if (rec.label) rec.label.mesh.visible = false; return false; }
  const a = t - t0, isProp = IS_PROP(o), at = arrAt(o.id, t), full = isProp ? propScale(o) : 1;
  const base = at ? new THREE.Vector3(at.x, at.y, ARR_Z) : baseSlot(rec, t), sc0 = at ? at.s : full; // its own space (arrange)
  let pos = base.clone(), rx = 0, ry = 0, rz = 0, sc = sc0, op = clamp(a / 0.1);
  if (rec.launch && a < 0.62) { // out of another object / the screen, an arc to its slot
    const from = targetPos(rec.launch.target, new THREE.Vector3()), k = expoOut(a / 0.55); pos = from.clone().lerp(base, k); pos.y += Math.sin(clamp(a / 0.55) * Math.PI) * 0.55;
    sc = sc0 * lerp(0.15, 1, k); ry = (1 - k) * 3.2;
  } else if (o.kind === "stamp") { const k = backOut(a / 0.28, 2.6); sc = sc0 * lerp(1.35, 1, clamp(k)); rz = -0.08; op = clamp(a / 0.06); }
  else if (rec.lay === "conveyor") { const pi = spring(a, 1.3, 0.78); pos.x += (1 - pi) * 0.7; sc = sc0 * (0.3 + 0.7 * pi); rz = (1 - pi) * -0.25; } // rides in on the belt from the right
  else if (rec.lay === "ring") { const pi = spring(a, 1.3, 0.7); pos.y += (1 - pi) * 0.4; sc = sc0 * (0.3 + 0.7 * pi); ry += (1 - pi) * 2.4; } // drops onto the ring, spinning
  else if (rec.lay === "wall") { const pi = spring(a, 1.5, 0.7); pos.z += (1 - pi) * 1.6; ry = (1 - pi) * 1.4; } // flips onto the wall from the front
  else { const pi = spring(a, 1.45, 0.68); pos.y -= (1 - pi) * 0.25; pos.z -= (1 - pi) * 0.5; rx = -(1 - pi) * 1.15; sc = sc0 * (0.3 + 0.7 * pi); } // grows in its own space
  // idle life: a slow float and turn (3D props turn more; a cut-out only sways)
  if (FLAT) { rx = 0; if (rec.launch && a < 0.62) { ry = 0; rz = -0.5 * (1 - expoOut(a / 0.55)); } else if (rec.lay === "stage") rz += -0.22 * (1 - spring(a, 1.45, 0.6)); rz += 0.022 * Math.sin(t * 1.1 + base.x * 3 + base.y); if (rec.flat) rec.flat.draw(a); }
  pos.y += 0.03 * Math.sin(t * 1.6 + base.x * 2); if (!FLAT) ry += (isProp ? 0.22 : 0.06) * Math.sin(t * 0.8 + base.y);
  // actions
  for (const b of rec.beats) { const tau = t - b.t; if (tau < 0) continue;
    if (b.do === "pulse") sc *= 1 + 0.2 * pulse(tau, 0.04, 6);
    else if (b.do === "shake") pos.x += kick(tau, 0.12, 7, 6);
    else if (b.do === "bounce" && tau < 0.9) { const tg = targetPos(b.target, new THREE.Vector3()), go = tau < 0.25 ? expoIn(tau / 0.25) * 0.62 : 0.62 * (1 - spring(tau - 0.25, 1.4, 0.55));
      pos.lerp(tg, Math.max(0, go)); rz += kick(tau - 0.25, 0.5, 3, 5); }
    else if (b.do === "fly_into" && tau < 0.5) { const tg = targetPos(b.target, new THREE.Vector3()), k = expoIn(tau / 0.45); pos.lerp(tg, k); sc *= 1 - 0.9 * k; op *= 1 - 0.6 * k; }
    else if (b.do === "glow" && FLAT) sc *= 1 + 0.12 * pulse(tau, 0.08, 3); /* no light in 2D: a slow swell instead */
    else if (b.do === "glow") rec.emis.forEach((m) => m.emissive && m.emissive.copy(toneCol(o)).multiplyScalar(0.35 * smooth(tau / 0.3) + 0.25 * pulse(tau, 0.05, 3)));
  }
  if (!rec.beats.some((b) => b.do === "glow" && t >= b.t)) rec.emis.forEach((m) => m.emissive && m.emissive.setRGB(0, 0, 0));
  if (rec.shackle) { let up = 0.1; rec.beats.forEach((b) => { if (t < b.t) return; if (b.do === "lock") up = lerp(0.1, 0, spring(t - b.t, 1.8, 0.5)); if (b.do === "unlock") up = lerp(0, 0.22, spring(t - b.t, 1.6, 0.6)); }); rec.shackle.position.y = up; }
  if (rec.rings) { rec.rings[0].rotation.set(t * 2.1, t * 1.3, 0); rec.rings[1].rotation.set(-t * 1.4, 0.6, t * 1.7); }
  const out = t > rec.end ? expoIn((t - rec.end) / 0.34) : 0; // leave: sink back into depth
  if (!(rec.flyInto && t >= rec.flyInto.t)) { if (rec.lay === "conveyor") pos.x -= out * 0.8; else pos.z -= out * 1.2; sc *= 1 - 0.7 * out; op *= 1 - out; }
  else if (t > rec.flyInto.t + 0.45) op = 0;
  if (!at) { const lim = Math.max(0, 1.36 - (rec.w || 0.9) * sc / 2); if (Math.abs(pos.x) > lim) pos.x = Math.sign(pos.x) * lim; } // never past the 9:16 frame edge
  rec.g.position.copy(pos); rec.g.rotation.set(rx + OBJ_TILT, ry, rz); rec.g.scale.setScalar(Math.max(0.001, sc)); fade(rec, op);
  if (rec.label) { const l = rec.label.mesh, k = sc / sc0; const lo = op * (at ? at.n * at.n : 1); l.visible = lo > 0.01; rec.label.mat.opacity = lo; l.scale.setScalar(Math.max(0.001, Math.min(1, k) * Math.max(NAME_MIN, sc0 / full)));
    l.position.set(pos.x, pos.y - rec.h * sc / 2 - 0.04 - 0.15 * l.scale.x, pos.z + 0.04); } // the name sits under its object, inside the space arrange() kept for it
  drawFace(rec, t); drawMark(rec, t); drawCrack(rec, t);
  return true;
}
function placeClones(rec, t) {
  rec.clones.forEach(({ b, i, n, rec: cr }) => { const tau = t - b.t;
    if (tau < 0 || tau > 1.3 || !rec.g.visible) { fade(cr, 0); return; }
    const a = Math.PI * (0.08 + 0.84 * (n > 1 ? i / (n - 1) : 0.5)), k = expoOut(tau / 0.9), dist = 1.5; // a fan upwards, never into the hero
    cr.g.position.set(rec.g.position.x + Math.cos(a) * dist * k, rec.g.position.y + Math.sin(a) * dist * 0.75 * k, rec.g.position.z - 0.6 * k + 0.2);
    if (FLAT) cr.g.rotation.set(0, 0, tau * 1.4 * (i % 2 ? 1 : -1)); else cr.g.rotation.set(tau * 3 * (i % 2 ? 1 : -1), tau * 4, 0); cr.g.scale.setScalar(rec.g.scale.x * lerp(0.9, 0.55, k));
    fade(cr, clamp(tau / 0.08) * (1 - smooth((tau - 0.8) / 0.5)) * 0.9); drawFace(cr, t); });
}

// ------------------------------------------------------------------ the laptop screen
const SCR = P.screen || [];
const SHOT = {}; SCR.forEach((e) => { if (e.show === "shot" && e.img) READY.push(loadImg(e.img).then((im) => { SHOT[e.img] = im; })); });
/* a real page, scrolling slowly as if someone reads it */
function drawShot(c, im, lt, x, y, w, h) { const sh = Math.min(im.height, h * im.width / w), maxS = Math.max(0, im.height - sh), sy = Math.min(maxS, Math.max(0, (lt - 1.0) * 45 * im.width / w));
  c.drawImage(im, 0, sy, im.width, sh, x, y, w, sh * w / im.width); }
function screenWidget(e, lt, t, col) {
  TXT_DEF = SCREEN_TEXT; try { screenBody(e, lt, t, col); } finally { TXT_DEF = null; }
}
function screenBody(e, lt, t, col) {
  const c = sx;
  const bg = c.createLinearGradient(0, 0, 0, 640); bg.addColorStop(0, "#22222a"); bg.addColorStop(1, "#131317"); c.fillStyle = bg; c.fillRect(0, 0, 1024, 640);
  const halo = c.createRadialGradient(512, 340, 10, 512, 340, 560); halo.addColorStop(0, col + "40"); halo.addColorStop(1, col + "00"); c.fillStyle = halo; c.fillRect(0, 0, 1024, 640);
  c.fillStyle = "#2c2c34"; c.fillRect(0, 0, 1024, 56); ["#ff6159", "#ffbd2e", "#28c941"].forEach((d, i) => { c.fillStyle = d; c.beginPath(); c.arc(36 + i * 30, 28, 9, 0, 7); c.fill(); });
  if (!e) return;
  const T = e.text || "";
  if (e.show === "prompt") { const k = clamp(lt / Math.max(0.3, Math.min(0.9, T.length * 0.05))), s = T.slice(0, Math.ceil(T.length * k));
    rr(c, 112, 250, 800, 112, 56); c.fillStyle = "#1b1b21"; c.fill(); c.lineWidth = 5; c.strokeStyle = col; c.stroke(); icon(c, e.icon || "search", 176, 306, 52, SCREEN_TEXT);
    txt(c, s, 220, 306, 44, { w: 600, max: 660 }); if (Math.floor(t * 2.2) % 2 === 0) { c.font = `600 44px "${F_CAP}"`; c.fillStyle = col; c.fillRect(224 + Math.min(660, c.measureText(s).width), 278, 5, 56); } }
  else if (e.show === "terminal") { (e.items.length ? e.items : [T]).forEach((ln, i) => { const k = clamp((lt - i * 0.45) / Math.max(0.25, ln.length * 0.035)); if (k <= 0) return;
      const [mk, body] = termLine(ln, e.items), x = mk ? 100 + mk.length * 24 : 80; if (mk) txt(c, mk, 80, 130 + i * 70, 40, { w: 700, f: F_MONO, col }); txt(c, body.slice(0, Math.ceil(body.length * k)), x, 130 + i * 70, 40, { w: 500, f: F_MONO, max: 964 - x }); }); }
  else if (e.show === "dialog") { rr(c, 212, 160, 600, 320, 26); c.fillStyle = "#1c1c22"; c.fill(); c.lineWidth = 4; c.strokeStyle = SCREEN_TEXT + "33"; c.stroke();
    txt(c, T, 512, 250, 44, { w: 700, al: "center", max: 540 }); const fl = pulse(lt - 0.4, 0.04, 3); rr(c, 412, 330, 200, 90, 45); c.fillStyle = col; c.globalAlpha = 0.6 + 0.4 * fl; c.fill(); c.globalAlpha = 1; txt(c, "OK", 512, 376, 40, { w: 800, col: INK, al: "center" }); }
  else if (e.show === "list") { e.items.forEach((it, i) => { const k = clamp((lt - i * 0.25) / 0.2); if (k <= 0) return; c.globalAlpha = k; check(c, 150, 150 + i * 80, 18, col, k); txt(c, it, 190, 152 + i * 80, 44, { w: 700, max: 740 }); c.globalAlpha = 1; }); }
  else if (e.show === "icon") { const k = backOut(lt / 0.35); c.save(); c.translate(512, 270); c.scale(k, k); icon(c, e.icon || "star", 0, 0, 200, col); c.restore(); txt(c, T, 512, 470, 50, { w: 800, al: "center", max: 860 }); }
  else if (e.show === "alert") { const fl = 0.5 + 0.5 * Math.abs(Math.sin(lt * 5)); c.fillStyle = hex(DANGER) + Math.round(40 + 50 * fl).toString(16); c.fillRect(0, 56, 1024, 584);
    icon(c, "warning", 512, 250, 180, hex(DANGER)); txt(c, T, 512, 450, 52, { w: 800, al: "center", max: 860 }); }
  else if (e.show === "progress") { const nxt = SCR.find((x) => x.t > e.t), span = nxt ? nxt.t - e.t : 2.5, k = clamp(lt / span);
    txt(c, T, 512, 230, 44, { w: 700, al: "center", max: 860, col: SCREEN_TEXT + "cc" }); rr(c, 162, 300, 700, 60, 30); c.fillStyle = "#ffffff18"; c.fill(); rr(c, 162, 300, Math.max(60, 700 * expoOut(k)), 60, 30); c.fillStyle = col; c.fill(); }
  else if (e.show === "shot") { const im = SHOT[e.img]; if (im) drawShot(c, im, lt, 0, 56, 1024, 584); else icon(c, "code", 512, 300, 160, col);
    if (T) { rr(c, 140, 12, 744, 32, 16); c.fillStyle = "#1b1b21"; c.fill(); txt(c, T, 160, 29, 20, { w: 600, col: SCREEN_TEXT + "bb", max: 700 }); } }
  else if (e.show === "done") { const k = backOut(lt / 0.35); c.save(); c.translate(512, 260); c.scale(k, k); c.fillStyle = hex(SAFE); c.beginPath(); c.arc(0, 0, 92, 0, 7); c.fill(); check(c, 0, 6, 62, SCREEN_TEXT, clamp(lt / 0.3)); c.restore(); txt(c, T, 512, 450, 50, { w: 800, al: "center", max: 860 }); }
}
/* a phone shows its own tall page: one thing, letters big enough for a real phone (640 x 1024) */
function termLine(ln, all) { const own = /^\s*(\$|>>>)\s*/, m = String(ln).match(own); // a line may bring its own prompt; then a line without one is the answer
  return m ? [m[1], String(ln).slice(m[0].length)] : [(all || []).some((q) => own.test(q)) ? "" : "$", String(ln)]; }
function phoneText(c, s, x, y, size, o) { const ws = String(s).split(/\s+/), L = []; let z = size;
  for (; z > 30; z -= 4) { c.font = `${o.w || 800} ${z}px "${o.f || F_CAP}"`; L.length = 0; let ln = ""; ws.forEach((w) => { const n = ln ? ln + " " + w : w; if (c.measureText(n).width > o.max && ln) { L.push(ln); ln = w; } else ln = n; }); if (ln) L.push(ln); if (L.length <= (o.lines || 3) && L.every((q) => c.measureText(q).width <= o.max)) break; }
  const lh = z * 1.18; let n = o.chars ?? 1e9; const y0 = o.top ? y + lh / 2 : y - (L.length - 1) * lh / 2; L.forEach((q, i) => { if (n <= 0) return; txt(c, q.slice(0, n), x, y0 + i * lh, z, { w: o.w || 800, al: o.al || "center", col: o.col, f: o.f, max: o.max + 4 }); n -= q.length + 1; }); return { h: L.length * lh, z, last: L[L.length - 1] || "" }; }
function phonePage(c, e, lt, t, col) {
  const lite = LIGHT_WORLD, bg = lite ? "#ffffff" : "#17171c", ink = lite ? "#1c1c22" : "#f4f4f6", soft = lite ? "#00000010" : "#ffffff16", T = e ? e.text || "" : "", M = 320;
  c.fillStyle = bg; c.fillRect(0, 0, 640, 1024); if (!e) return; const bad = e.show === "alert";
  if (bad) { c.fillStyle = hex(DANGER); c.fillRect(0, 0, 640, 1024); } const on = bad ? inkOn(hex(DANGER)) : ink;
  c.fillStyle = on + "18"; rr(c, 235, 26, 170, 34, 17); c.fill();
  const k = backOut(lt / 0.35), ic = (name, y, s, q) => { c.save(); c.translate(M, y); c.scale(k, k); icon(c, name, 0, 0, s, q); c.restore(); };
  if (e.show === "prompt") { ic(e.icon || "search", 250, 190, col); rr(c, 40, 420, 560, 330, 44); c.fillStyle = soft; c.fill(); c.lineWidth = 8; c.strokeStyle = col; c.stroke();
    phoneText(c, T, 84, 585, 70, { max: 476, al: "left", col: on, lines: 3, chars: Math.ceil(T.length * clamp(lt / Math.max(0.3, Math.min(1.1, T.length * 0.05)))) }); if (Math.floor(t * 2.2) % 2 === 0) { c.fillStyle = col; c.fillRect(M - 60, 800, 120, 12); } }
  else if (e.show === "terminal") { let y = 130; (e.items.length ? e.items : [T]).slice(0, 5).forEach((ln, i) => { const q = clamp((lt - i * 0.45) / Math.max(0.25, ln.length * 0.035)); if (q <= 0) return; const [mk, body] = termLine(ln, e.items), s = mk ? mk + " " + body : body; y += phoneText(c, s, 44, y, 78, { max: 556, al: "left", w: 700, f: F_MONO, col: on, top: true, lines: 4, chars: s.length - body.length + Math.ceil(body.length * q) }).h + 44; }); }
  else if (e.show === "dialog") { const up = (1 - expoOut(lt / 0.45)) * 700; c.fillStyle = "#00000026"; c.fillRect(0, 0, 640, 1024); rr(c, 32, 270 + up, 576, 560, 52); c.fillStyle = lite ? "#ffffff" : "#26262e"; c.fill(); c.lineWidth = 6; c.strokeStyle = on + "22"; c.stroke();
    phoneText(c, T, M, 440 + up, 74, { max: 500, col: on, lines: 3 }); const fl = pulse(lt - 0.6, 0.06, 3); rr(c, 92 - 8 * fl, 640 + up - 5 * fl, 456 + 16 * fl, 130 + 10 * fl, 65); c.fillStyle = col; c.fill(); txt(c, "OK", M, 706 + up, 66, { w: 800, al: "center", col: inkOn(col) }); }
  else if (e.show === "list") { const n = Math.min(5, e.items.length), h = Math.min(170, 800 / Math.max(1, n)); e.items.slice(0, n).forEach((it, i) => { const q = expoOut((lt - i * 0.22) / 0.4); if (lt < i * 0.22) return; const y = 512 - n * h / 2 + i * h + 20, x = (1 - q) * 640; rr(c, 34 + x, y, 572, h - 24, 34); c.fillStyle = soft; c.fill();
      c.fillStyle = col; c.beginPath(); c.arc(92 + x, y + (h - 24) / 2, 15, 0, 7); c.fill(); phoneText(c, it, 134 + x, y + (h - 24) / 2, 56, { max: 452, al: "left", col: on, lines: 2 }); }); }
  else if (e.show === "progress") { const nxt = SCR.find((x) => x.t > e.t), q = clamp(lt / (nxt ? nxt.t - e.t : 2.5)); ic(e.icon || "mail", 290, 220, col); phoneText(c, T, M, 560, 74, { max: 560, col: on, lines: 3 }); rr(c, 50, 740, 540, 76, 38); c.fillStyle = soft; c.fill(); rr(c, 50, 740, Math.max(76, 540 * expoOut(q)), 76, 38); c.fillStyle = col; c.fill(); }
  else if (e.show === "icon" || bad) { const wob = bad ? 1 + 0.06 * Math.abs(Math.sin(lt * 5)) : 1; ic(bad ? "warning" : e.icon || "star", 380, 300 * wob, bad ? on : col); phoneText(c, T, M, 700, 84, { max: 560, col: on, lines: 3 }); }
  else if (e.show === "done") { c.save(); c.translate(M, 390); c.scale(k, k); c.fillStyle = hex(SAFE); c.beginPath(); c.arc(0, 0, 150, 0, 7); c.fill(); check(c, 0, 8, 96, inkOn(hex(SAFE)), clamp(lt / 0.3)); c.restore(); phoneText(c, T, M, 700, 84, { max: 560, col: on, lines: 3 }); }
}
function drawPhone(c, t) { const col = hex(accent); let k = -1; SCR.forEach((e, i) => { if (t >= e.t) k = i; }); const e = k >= 0 ? SCR[k] : null, lt = e ? t - e.t : t;
  const one = (q, u) => { if (q && q.show === "shot" && SHOT[q.img]) { c.fillStyle = "#101014"; c.fillRect(0, 0, 640, 1024); drawShot(c, SHOT[q.img], u, 0, 64, 640, 960); } else phonePage(c, q, u, t, col); };
  if (k > 0 && lt < 0.4) { const x = Math.round(640 * smooth(lt / 0.4)); [[SCR[k - 1], -x, t - SCR[k - 1].t], [e, 640 - x, lt]].forEach(([q, dx, u]) => { c.save(); c.beginPath(); c.rect(Math.max(0, dx), 0, 640 - Math.abs(dx), 1024); c.clip(); c.translate(dx, 0); one(q, u); c.restore(); }); } else one(e, lt); }
const off = document.createElement("canvas"); off.width = 1024; off.height = 640;
function drawScreen(t) {
  if (t < 0.55) { sx.fillStyle = "#08080a"; sx.fillRect(0, 0, 1024, 640); return; }
  const col = hex(stageColour(t)); let k = -1; SCR.forEach((e, i) => { if (t >= e.t) k = i; });
  const e = k >= 0 ? SCR[k] : null, lt = e ? t - e.t : t;
  if (k > 0 && lt < 0.42) { screenWidget(SCR[k - 1], t - SCR[k - 1].t, t, col); off.getContext("2d").drawImage(scr, 0, 0); screenWidget(e, lt, t, col);
    const x = expoOut(lt / 0.42) * 1100 - 40, cur = off.getContext("2d"); // keep the new frame right of the wipe edge, the old one left
    const newImg = document.createElement("canvas"); newImg.width = 1024; newImg.height = 640; newImg.getContext("2d").drawImage(scr, 0, 0);
    sx.drawImage(off, 0, 0); sx.save(); sx.beginPath(); sx.rect(0, 0, x, 640); sx.clip(); sx.drawImage(newImg, 0, 0); sx.restore();
    const eg = sx.createLinearGradient(x - 30, 0, x + 30, 0); eg.addColorStop(0, col + "00"); eg.addColorStop(0.5, col + "ee"); eg.addColorStop(1, col + "00"); sx.fillStyle = eg; sx.fillRect(x - 30, 54, 60, 586);
    void cur;
  } else screenWidget(e, lt, t, col);
}


// ------------------------------------------------------------------ one frame
// one shot type per section, so no two sections are framed alike: [yaw, height, distance, look x, look y]
const SHOTS = { wide: [0.1, 0.8, 1.3, 0, -0.05], close_r: [0.3, 0.35, -2.4, 0.22, 0.5], low_l: [-0.3, -1.0, -0.7, -0.15, 0.25],
  high: [0.05, 1.5, -0.4, 0, 0.3], close_l: [-0.32, 0.25, -2.2, -0.24, 0.5], side_r: [0.42, -0.35, -1.1, 0.2, 0.2], push: [0, 0.2, -1.6, 0, 0.35] };
const ORDER = ["close_r", "low_l", "wide", "close_l", "high", "side_r", "push"];
const FRAMES = [[0, 0, 0, 0, 0], ...Array.from({ length: STOPS.length }, (_, i) => (i === STOPS.length - 1 && P.recap != null ? SHOTS.wide : SHOTS[ORDER[(i + (P.seed || 0)) % ORDER.length]]))];
function framing(t) { // at every section the camera flies to the next shot (1.2 s, eased)
  let f = FRAMES[0].slice(); STOPS.forEach((st, i) => { const nx = FRAMES[i + 1], k = smooth((t - st) / 1.2); f = f.map((v, j) => lerp(v, nx[j], k)); });
  return f;
}
// ------------------------------------------------------------------ everything gets its own space (OWNER 2026-12-29, "so that they dont overlap")
/* Worked out once at the start (so a frame depends on t only): time is cut where something enters, leaves or moves; for each
   piece every object + its name, the section tile and the hero are boxes on the screen, and the boxes are pushed apart from
   where the layout wants them, the older ones shrinking first. place() glides between these arrangements. */
const GAP = 0.14, MAKE_ROOM = 0.4, GLIDE = 0.45, ARR_Z = 0.15, LABEL_H = 0.3, KEEP = { stack: 2, path: 2, conveyor: 2 }, NAME_MIN = 0.74;
const IS_PROP = (o) => !["card", "list", "terminal", "stamp", "window"].includes(o.kind);
const lastUse = (rec) => Math.max(rec.o.t0 + 1.2, ...P.beats.filter((b) => b.obj === rec.o.id || b.target === rec.o.id).map((b) => b.t + 0.35));
{ // who stays: at most three objects at once, the oldest one that is done leaves for the new one; none outlives its section into the next tile or the recap
  const byT = OBJS.slice().sort((a, b) => a.o.t0 - b.o.t0), cut = (r, t) => { r.end = Math.max(r.o.t0 + 0.6, Math.min(r.end, t)); };
  byT.forEach((n, i) => { const on = byT.slice(0, i).filter((r) => r.end > n.o.t0); let over = on.length + 1 - 3;
    for (const r of on) if (over > 0 && lastUse(r) <= n.o.t0) { cut(r, n.o.t0 - MAKE_ROOM - 0.15); over--; }
    if (KEEP[n.lay]) { const mates = on.filter((r) => r.peers === n.peers && r.end > n.o.t0); mates.slice(0, Math.max(0, mates.length + 1 - KEEP[n.lay])).forEach((r) => cut(r, n.o.t0 - MAKE_ROOM - 0.15)); } });
  const marks = [...SECT_T, ...(P.recap != null ? [P.recap] : [])];
  OBJS.forEach((r) => marks.forEach((m) => { if (r.o.t0 < m - 0.6 && r.end > m - 0.35 && (m === P.recap || r.end < m + 0.8 || lastUse(r) <= m + 0.1)) cut(r, m - 0.35); }));
}
const TILE_T = P.sections.map((s, i) => { const nextT = i + 1 < SECT_T.length ? SECT_T[i + 1] : (P.recap ?? DUR + 1), first = Math.min(1e9, ...OBJS.filter((r) => r.o.t0 >= s.t - 0.3 && r.end > s.t).map((r) => r.o.t0)), busy = OBJS.some((r) => r.o.t0 < s.t && r.end > s.t);
  const big = !busy && first >= s.t + 0.8, dock = big ? Math.min(s.t + 0.75, first - 0.45) : s.t; return { t: s.t, big, dock, gone: Math.min(nextT - 0.3, dock + 1.5) }; });
function relax(items, obst, R) { // push the boxes apart; true when nothing touches
  for (let it = 0; it < 140; it++) { let worst = 0;
    const fit = (a) => { a.x = clamp(a.x, Math.min(R.mid || 0, R.x0 + a.w / 2), Math.max(R.mid || 0, R.x1 - a.w / 2)); if (a.side) a.x = a.side < 0 ? Math.min(a.x, -a.w / 2 - GAP / 2) : Math.max(a.x, a.w / 2 + GAP / 2);
      a.y = a.lockY ?? clamp(a.y, Math.min((R.y0 + R.y1) / 2, R.y0 + a.h / 2), Math.max((R.y0 + R.y1) / 2, R.y1 - a.h / 2)); };
    const push = (a, b, fixed) => { const dx = b.x - a.x, dy = b.y - a.y, px = (a.w + b.w) / 2 + GAP - Math.abs(dx), py = (a.h + b.h) / 2 + GAP - Math.abs(dy); if (px <= 0 || py <= 0) return; worst = Math.max(worst, Math.min(px, py));
      const alongX = a.lockY != null && b.lockY != null ? true : px < py, k = fixed ? 1 : 0.5; if (alongX) { const s = dx >= 0 ? 1 : -1; if (!fixed) b.x += s * px * k; a.x -= s * px * k; } else { const s = dy >= 0 ? 1 : -1; if (!fixed) b.y += s * py * k; a.y -= s * py * k; } };
    items.forEach(fit); // first inside the frame, then apart: what is checked is what is shown
    for (let i = 0; i < items.length; i++) { obst.forEach((o) => push(items[i], o, true)); for (let j = i + 1; j < items.length; j++) push(items[i], items[j], false); }
    if (worst < 0.012) return items.every((a) => a.w <= R.x1 - R.x0 + 0.01 && a.x - a.w / 2 >= R.x0 - 0.02 && a.x + a.w / 2 <= R.x1 + 0.02 && a.y + a.h / 2 <= R.y1 + 0.02 && (a.lockY != null || a.y - a.h / 2 >= R.y0 - 0.02)); }
  return false;
}
/* 2D: two things already on screen never trade sides, they would slide through each other */
function swaps(items, bx, prev) { let n = 0; items.forEach((a, i) => items.forEach((b, j) => { const p = prev[a.id], q = prev[b.id]; if (j <= i || !p || !q) return; const was = p.bx - q.bx, is = bx[i].x - bx[j].x; if (was * is < 0 && Math.abs(was) > 0.2 && Math.abs(is) > 0.2) n++; })); return n; }
function solve(items, obst, R, prev) { // items: oldest first; each has size(s) -> [w, h] and the place it wants
  if (FLAT && items.length === 1 && !items[0].side && !items[0].belt) { items = [{ ...items[0], dx: R.mid || 0 }]; prev = {}; } /* one cut-out alone stands in the middle */
  const n = items.length, cx = (R.x0 + R.x1) / 2, cy = R.cy ?? PY, seeds = [items.map((a) => [a.dx, a.dy])];
  seeds.push(items.map((a) => (prev[a.id] ? [prev[a.id].bx, prev[a.id].by] : [a.dx, a.dy])));
  if (n > 1) { const w = R.x1 - R.x0; seeds.push(items.map((a, i) => [R.x0 + w * (i + 0.5) / n, cy]), items.map((a, i) => [cx, R.y1 - (R.y1 - R.y0) * (i + 0.5) / n]),
    items.map((a, i) => (i === n - 1 ? [cx, cy - 0.45] : [R.x0 + w * (i + 0.5) / (n - 1), cy + 0.75])), items.map((a, i) => (i === n - 1 ? [cx, cy + 0.6] : [R.x0 + w * (i + 0.5) / (n - 1), cy - 0.6])),
    items.map((a, i) => [i % 2 ? 0.7 : -0.7, cy + 0.6 - 1.1 * Math.floor(i / 2)]),
    ...[1, -1].map((m) => items.map((a, i) => (i === n - 1 ? [cx, cy + 0.4] : [m * (i % 2 ? 1 : -1), cy - 0.9 + 1.3 * Math.floor(i / 2)])))); } // beside a narrow hero
  let best = null; // the one being talked about (the newest) and text panels keep their size, the older ones give way
  const wt = items.map((a, i) => (i === n - 1 ? 2.2 : 1) * (a.text ? 1.6 : 1)), W0 = wt.reduce((p, q) => p + q, 0);
  seeds.forEach((seed) => [0.86, 0.7, 0.46].slice(0, n > 3 ? 3 : n > 1 ? 2 : 1).forEach((old) => { for (let q = 1.25; q > 0.22; q *= 0.94) { const s = items.map((a, i) => Math.min(R.big || 1, i === n - 1 ? (R.big || 1) * q : a.text ? q * Math.max(old, 0.7) : q * old));
      const bx = items.map((a, i) => { const [w, h] = a.size(s[i]); return { x: seed[i][0], y: seed[i][1], w, h, side: a.side, lockY: a.belt ? PY - 0.6 - a.lh(s[i]) + h / 2 : null }; }); // on a conveyor: standing on the belt
      if (!relax(bx, obst, R)) continue; let far = 0, moved = 0; bx.forEach((b, i) => { const a = items[i]; far += Math.hypot(b.x - a.dx, b.y - a.dy) / n; if (prev[a.id]) moved += Math.hypot(b.x - prev[a.id].bx, b.y - prev[a.id].by) / n; });
      const score = s.reduce((p, v, i) => p + v * wt[i], 0) / W0 - 0.1 * far - 0.14 * moved - (FLAT ? 0.8 * swaps(items, bx, prev) : 0); if (!best || score > best.score) best = { score, s, bx }; break; } }));
  return best;
}
const ARR = {}; // id -> [{ t, x, y, s }]
function arrAt(id, t) { const ks = ARR[id]; if (!ks) return null; let { x, y, s, n } = ks[0]; for (let i = 1; i < ks.length && t > ks[i].t; i++) { const k = smooth((t - ks[i].t) / GLIDE); x = lerp(x, ks[i].x, k); y = lerp(y, ks[i].y, k); s = lerp(s, ks[i].s, k); n = lerp(n, ks[i].n, k); } return { x, y, s, n }; }
function setPoses() { // checked against what is on screen: a close-up only when nothing else is there
  if (!FLAT || !HERO) return; const busy = (a, b) => OBJS.some((r) => r.o.t0 - MAKE_ROOM < b && r.end + 0.3 > a) || TILE_T.some((q) => q.t - 0.2 < b && q.gone + 0.32 > a);
  const L = (P.poses || []).filter((q) => q.t < DUR && (P.recap == null || q.t < P.recap)).sort((a, b) => a.t - b.t); if (!L.length || L[0].t > 0) L.unshift({ t: 0, pose: "stand" }); if (P.recap != null) L.push({ t: P.recap - 0.2, pose: "stand" });
  for (let i = L.length - 1; i >= 0; i--) { const q = L[i], end = i + 1 < L.length ? L[i + 1].t : DUR; if (q.pose !== "close" || !busy(q.t + 0.35, end - 0.1)) continue; // something is still there: come close for the longest stretch without it
    let a = -1, best = [0, 0]; for (let x = q.t; x <= end + 0.001; x += 0.05) { const free = x < end - 0.05 && !busy(x + 0.35, x + 0.4); if (free && a < 0) a = x; if (!free && a >= 0) { if (x - a > best[1] - best[0]) best = [a, x]; a = -1; } }
    if (best[1] - best[0] < 1.3) continue; const put = []; if (best[0] - q.t > 0.45) put.push({ t: q.t, pose: "side" }); put.push({ t: put.length ? best[0] : q.t, pose: "close" }); if (end - best[1] > 0.45) put.push({ t: best[1] + 0.1, pose: "side" }); L.splice(i, 1, ...put); }
  let side = 1; L.forEach((q, i) => { const end = i + 1 < L.length ? L[i + 1].t : DUR; let nm = q.pose; if (nm === "side" || nm === "close" && busy(q.t + 0.35, end - 0.1)) nm = side > 0 ? "left" : "right"; const p = poseOf(nm); if (p.name === "left") side = -1; if (p.name === "right") side = 1;
    const z = POSES[POSES.length - 1]; if (!z || z.name !== p.name) POSES.push({ t: q.t, ...p }); }); }
function arrange() {
  setPoses();
  const rows = [...OBJS.map((r) => ({ id: r.o.id, r, on: r.o.t0 - MAKE_ROOM, off: r.end + (FLAT ? 0.36 : 0.15) })), ...TILE_T.flatMap((q, i) => [q.big && { id: "_tile" + i, big: true, on: q.t - 0.2, off: q.dock }, { id: "_tile" + i, on: q.dock - (q.big ? 0 : 0.2), off: q.gone + 0.32 }].filter(Boolean))].filter((q) => q.off > q.on);
  const cuts = [...new Set([...rows.flatMap((q) => [q.on, q.off]), ...P.beats.filter((b) => b.do === "move_to").map((b) => b.t), ...POSES.slice(1).map(poseCut)])].sort((a, b) => a - b).filter((t) => t < DUR), T = []; cuts.forEach((t) => { if (!T.length || t - T[T.length - 1] > 0.22) T.push(t); });
  const v = new THREE.Vector3(), nd = (x, y) => world.localToWorld(v.set(x, y, ARR_Z)).project(camera), prev = {};
  const inv = (nx, ny) => { let x = 0, y = PY; for (let i = 0; i < 5; i++) { const a = nd(x, y), ax = a.x, ay = a.y, sx2 = nd(x + 0.1, y).x - ax, sy2 = nd(x, y + 0.1).y - ay; x += clamp((nx - ax) * 0.1 / sx2, -4, 4); y += clamp((ny - ay) * 0.1 / sy2, -4, 4); } return [x, y]; };
  T.forEach((t, ti) => { const t1 = ti + 1 < T.length ? T[ti + 1] : DUR, on = rows.filter((q) => q.on < t1 - 0.01 && q.off > t + 0.01); if (!on.length) return;
    const pose = POSES.length ? POSES[poseIx(t + 0.05)].name : "stand", roomy = pose !== "stand", R = { x0: -9, x1: 9, y0: roomy ? -9 : PY - 1.4, y1: 9 }, H = { x0: 9, x1: -9, y0: 9, y1: -9 };
    [t + 0.05, (t + t1) / 2, FLAT ? t1 - 0.03 : t1].forEach((u) => { renderAt(clamp(u, 0, DUR), true); world.updateMatrixWorld();
      R.x0 = Math.max(R.x0, inv(-0.9, 0)[0], inv(-0.9, 0.5)[0]); R.x1 = Math.min(R.x1, inv(0.9, 0)[0], inv(0.9, 0.5)[0]); R.y1 = Math.min(R.y1, inv(-0.6, 0.52)[1], inv(0.6, 0.52)[1]); R.y0 = Math.max(R.y0, inv(-0.6, -0.62)[1], inv(0.6, -0.62)[1]); // clear of the app's own buttons and text at the bottom
      if (HERO) { const B = new THREE.Box3().setFromObject(heroG), c = new THREE.Vector3(); for (let i = 0; i < 8; i++) { c.set(i & 1 ? B.max.x : B.min.x, i & 2 ? B.max.y : B.min.y, i & 4 ? B.max.z : B.min.z).project(camera); const p = inv(c.x, c.y); H.x0 = Math.min(H.x0, p[0]); H.x1 = Math.max(H.x1, p[0]); H.y0 = Math.min(H.y0, p[1]); H.y1 = Math.max(H.y1, p[1]); } } });
    if (pose === "left") R.x0 = H.x1 + GAP; if (pose === "right") R.x1 = H.x0 - GAP; if (pose === "top") R.y1 = Math.min(R.y1, H.y0 - GAP);
    if (roomy) { R.mid = (R.x0 + R.x1) / 2; R.cy = (R.y0 + R.y1) / 2; R.big = 1.35; }
    const obst = HERO && !roomy ? [{ x: (H.x0 + H.x1) / 2, y: (H.y0 + H.y1) / 2 - 1.5, w: H.x1 - H.x0 + 0.06, h: H.y1 - H.y0 + 3.1 }] : []; // nothing hides below the hero either
    if (HERO && !roomy && H.x1 - H.x0 > 0.62 * (R.x1 - R.x0)) R.y0 = Math.min(H.y1 + GAP, R.y1 - 0.6); // a wide hero: everything lives above it
    const full4 = new Set(on.map((q) => q.id)).size >= 4, newest = Math.max(...on.filter((q) => q.r).map((q) => q.r.o.t0), 0); // four things: the older names, already read, make room
    const seen = {}, items = []; on.sort((a, b) => a.on - b.on).forEach((q) => { if (seen[q.id]) return; seen[q.id] = 1;
      if (!q.r) { const k = 1.14 * (q.big ? 1.2 : 0.6); items.unshift({ id: q.id, full: q.big ? 1.2 : 0.6, size: (s) => [k * s, k * s], dx: q.big ? R.mid || 0 : roomy ? R.x0 + 0.4 : -0.95, dy: q.big ? (R.cy ?? PY) + 0.05 : roomy ? R.y1 - 0.4 : PY + 1, lh: () => 0 }); return; }
      const r = q.r, o = r.o, full = IS_PROP(o) ? propScale(o) : 1, tu = Math.max(o.t0, Math.min(t + 1.1, DUR)), lp = r.lay !== "stage" ? layoutPos(r, tu) : null, b = lp ? new THREE.Vector3(lp[0], lp[1], 0) : baseSlot(r, t + 0.6);
      const named = !!r.label && !(full4 && o.t0 < newest && t - o.t0 > 1), frac = named ? r.label.mesh.userData.frac || 0.6 : 0, ls = (s) => Math.max(NAME_MIN, s), lh = (s) => (named ? LABEL_H * ls(s) + 0.04 : 0);
      items.push({ id: q.id, full, lh, named: named ? 1 : 0, size: (s) => [Math.max((r.w + 0.38 * r.d + (r.mark ? 0.34 : 0)) * full * s, 2 * frac * ls(s)), (r.h + 0.24 * r.d + (r.mark ? 0.34 : 0)) * full * s + 0.03 + lh(s)], dx: roomy ? R.mid + b.x * (pose === "left" || pose === "right" ? 0.4 : 1) : b.x, dy: b.y - lh(1) / 2 + (roomy ? R.cy - PY : 0), text: !IS_PROP(o) && o.kind !== "stamp", belt: r.lay === "conveyor" && !FLAT, side: r.lay === "split" && pose !== "left" && pose !== "right" && Math.abs(b.x) > 0.1 ? Math.sign(b.x) : 0 }); });
    const best = solve(items, obst, R, prev) || solve(items.map((a) => ({ ...a, side: 0, belt: false })), obst, R, prev); if (!best) { (window.__hfArrFail = window.__hfArrFail || []).push({ t, t1, ids: items.map((a) => a.id), R: { ...R }, obst }); return; }
    items.forEach((a, i) => { const b = best.bx[i], s = best.s[i], key = { t, x: b.x, y: b.y + a.lh(s) / 2, s: a.full * s, n: a.named ?? 1 }; prev[a.id] = { bx: b.x, by: b.y }; const L = (ARR[a.id] = ARR[a.id] || []), z = L[L.length - 1];
      if (!z || Math.abs(z.x - key.x) + Math.abs(z.y - key.y) + Math.abs(z.s - key.s) + Math.abs(z.n - key.n) > 0.02) L.push(key); }); });
}

function renderAt(t, planning = false) {
  t = clamp(t, 0, DUR); const col = stageColour(t), a = amp(t), tr = travel(t);
  const p = smooth(t / DUR); let punch = 0; BEATS_AT.forEach((b) => (punch += kick(t - b, 0.28, 1.8, 4.2)));
  const [fy, fh, fd, lx, ly] = framing(t);
  const baseH = ELEVATED ? 5.6 : HERO ? 3.05 : 2.6, look = ELEVATED ? 2.25 : HERO ? 1.86 : SIMPLE ? 2.15 : 1.6;
  let yaw = fy, h = baseH + fh - 0.25 * p, dist = (ELEVATED ? 11.2 : 12.6) - (SIMPLE ? (HERO ? 0.7 : 2.6) : 0) + fd - 1.1 * p - punch, roll = 0;
  if (W.camera === "orbit" || !W.camera) yaw += 0.09 * Math.sin((2 * Math.PI * t) / 24);
  if (W.camera === "crane") h += 0.7 * Math.sin((2 * Math.PI * t) / 17);
  if (FLY) roll = 0.025 * Math.sin(t * 0.6);
  if (W.camera === "handheld") { yaw += 0.012 * Math.sin(t * 1.7) + 0.008 * Math.sin(t * 3.1); h += 0.05 * Math.sin(t * 1.3) + 0.03 * Math.sin(t * 2.9); roll = 0.006 * Math.sin(t * 2.3); }
  let lookX = lx, lookY = look + ly;
  if (FLAT) { yaw = 0; roll = 0; lookX = 0.25 * lx; lookY = (HERO ? 2.0 : 2.1) + 0.2 * ly; h = lookY; dist = 11.9 + 0.22 * fd - 0.5 * p - 0.5 * punch - (HERO ? 0 : 1.2); } /* seen straight on: only small slides and pushes */
  camera.position.set(FLAT ? lookX : Math.sin(yaw) * dist, h, Math.cos(yaw) * dist); camera.up.set(Math.sin(roll), Math.cos(roll), 0); camera.lookAt(lookX, lookY, 0);
  camera.updateMatrixWorld(); dof.uniforms.focus.value = camera.position.distanceTo(new THREE.Vector3(lx, look + ly, 0.2)); /* the lens focuses where it looks */
  scene.environmentRotation.y = 0.35 * tr + 0.03 * t; /* reflections slide as the world moves, like a real room around a moving camera */
  // background: the set moves at the sections and pulses with the voice, the glow drifts, a backdrop per act
  const mood = moodColour(t); setUpdate(t, a, tr, mood);
  glow.material.color.copy(mood).multiplyScalar(LIGHT_WORLD ? 1 : 1.5); glow.position.set(1.6 * Math.sin(t / 3.7 + tr), 3 + 0.6 * Math.sin(t / 2.9), -10);
  let beat = 0; SECT_T.forEach((b) => (beat += pulse(t - b, 0.08, 2.2))); if (SIMPLE) { glow.position.set(0, 2.6, -10); glow.scale.setScalar(1); } else glow.scale.setScalar(0.85 + 0.25 * beat + 0.25 * a + 0.05 * Math.sin(t * 1.3));
  const act = actOf(t); BD.forEach((b, i) => { const target = i === act ? 1 : 0; const st = STOPS.find((s) => Math.abs(t - s) < 1.2); const k = st !== undefined ? smooth((t - st + 0.2) / 1.0) : 1;
    b.m.material.opacity = (LIGHT_WORLD ? 0.5 : 0.75) * (target ? k : 1 - k) * (i === act || (st !== undefined && i === actOf(st - 0.01)) ? 1 : 0); b.m.position.x = -2.5 * Math.sin(yaw) * 3 + 0.6 * Math.sin(t / 9 + i); });
  for (let i = 0; i < DUST; i++) { const [x, y, z, ph, v] = dustSeed[i]; dustPos[i * 3] = x + 0.25 * Math.sin(t * 0.4 + ph); dustPos[i * 3 + 1] = (y + t * v) % 9; dustPos[i * 3 + 2] = z; }
  dustGeo.attributes.position.needsUpdate = true;
  keyL.intensity = (LIGHT_WORLD ? 2.0 : 2.4) * (1 + 0.12 * a);
  if (HERO) {
    heroG.position.set(0, -0.6 * (1 - spring(t, 1.1, 0.75)) - (P.recap != null && t > P.recap ? 0.55 * spring(t - P.recap, 1.0) : 0), 0);
    let hy = -0.3; SECT_T.forEach((st, i) => (hy += (i % 2 ? -0.2 : 0.2) * spring(t - st, 1.0)));
    if (P.recap !== null && P.recap !== undefined && t > P.recap) hy = lerp(hy, 0, spring(t - P.recap, 0.9));
    heroG.rotation.y = hy + 0.04 * Math.sin(t * 0.7);
    if (FLAT) { const q = heroAt(t, planning); heroG.rotation.y = 0; heroG.rotation.z = q.r + 0.012 * Math.sin(t * 0.9); heroG.position.x = q.x; heroG.position.y += q.y;
      let pop = 0, shake = 0; if (!planning) SCR.forEach((e, i) => { const u = t - e.t; if (i === 0 || u < 0 || u > 1.2) return; if (e.show === "alert") shake += 0.055 * Math.sin(u * 46) * Math.exp(-5 * u); else pop += 0.045 * pulse(u, 0.07, 7); });
      heroG.position.x += shake; heroG.rotation.z += shake * 0.5; heroG.scale.setScalar(HB.s * q.s * (1 + pop)); heroG.position.y -= pop * 1.2; heroG.visible = q.y > -4.4; }
    let hop = 0; [...SECT_T, ...PRESSES.filter((q) => q.amp > 1.5).map((q) => q.at)].forEach((b) => (hop += kick(t - b, 0.1, 1.8, 5))); heroG.position.y += planning && FLAT ? 0 : hop;
    const enterAt = PRESSES.filter((q) => q.amp > 1.5 && q.at <= t).pop();
    if (HERO_KIND === "laptop") hinge.rotation.x = -Math.PI / 2 * (1 - spring(t - 0.12, 1.0, 0.72)) - 0.27 + (enterAt ? kick(t - enterAt.at, 0.07, 2.6, 6) : 0);
    if (HERO_KIND === "monitor") hinge.rotation.x = -0.06 + (enterAt ? kick(t - enterAt.at, 0.04, 2.6, 6) : 0);
    if (HERO_KIND === "phone") { let tap = 0; PRESSES.forEach((q) => (tap += kick(t - q.at, 0.05, 3, 7))); hinge.rotation.x = -0.18 + tap; }
    if (FLAT && HERO_KIND !== "server_rack") hinge.rotation.x = HERO_KIND === "laptop" ? -Math.PI / 2 * (1 - clamp(spring(t - 0.12, 1.0, 0.8))) : 0;
    ring.material.color.copy(col).lerp(mood, 0.75); ring.material.opacity = SIMPLE ? 0.12 : 0.45 + 0.45 * beat + 0.3 * a; under.color.copy(mood); under.intensity = SIMPLE && LIGHT_WORLD ? 0 : 3 + 3 * beat; under.position.set(0, 0.5, 0.6);
    if (keys.length) { const kp = new Float32Array(keys.length); for (const e of PRESSES) { const v = pulse(t - e.at, 0.04, 9) * e.amp; if (v > kp[e.k]) kp[e.k] = v; }
      keys.forEach((k, i) => { k.position.y = k.userData.y0 ?? (k.userData.y0 = k.position.y); k.position.y = k.userData.y0 - 0.03 * Math.min(1, kp[i]); k.material.emissive.copy(col).multiplyScalar(Math.min(2.2, kp[i] * 1.6)); }); }
    if (leds.length) { let fl = 0; PRESSES.forEach((q) => (fl += pulse(t - q.at, 0.03, 5))); leds.forEach((l, i) => { const on = Math.sin(t * (3 + (i % 5)) + i * 1.7) > 0.2 ? 1 : 0.15; l.material.emissive.copy(i % 3 ? col : SAFE); l.material.emissiveIntensity = on * (0.6 + a) + 1.5 * fl; }); }
    heroG.updateMatrixWorld(true);
    drawScreen(t);
    let cur = null; SCR.forEach((e) => { if (t >= e.t) cur = e; });
    if (portrait && FLAT) drawPhone(shown.getContext("2d"), t);
    else if (portrait && cur && cur.show === "shot" && SHOT[cur.img]) { const pc = shown.getContext("2d"); pc.fillStyle = "#101014"; pc.fillRect(0, 0, 640, 1024); drawShot(pc, SHOT[cur.img], t - cur.t, 0, 64, 640, 960); pc.font = `600 26px "${F_CAP}"`; pc.fillStyle = "#ffffffaa"; pc.fillText("9:41", 40, 46); }
    else if (portrait) { const pc = shown.getContext("2d"); pc.fillStyle = "#101014"; pc.fillRect(0, 0, 640, 1024); pc.drawImage(scr, 0, 56, 1024, 584, 0, 300, 640, 365);
      pc.fillStyle = "#ffffff55"; pc.fillRect(250, 990, 140, 8); pc.font = `600 26px "${F_CAP}"`; pc.fillStyle = "#ffffffaa"; pc.fillText("9:41", 40, 46); }
    stex.needsUpdate = true;
  }

  if (planning) return; // arrange() only needs the camera and the hero
  // section tiles: rise in big from depth, spin once, dock as the badge; all line up for the recap
  const ROWX = (n) => Array.from({ length: n }, (_, i) => (i - (n - 1) / 2) * Math.min(0.84, 2.5 / Math.max(1, n - 1 || 1)));
  TILES.forEach((rec, i) => {
    const s = P.sections[i], q = TILE_T[i]; let on = false;
    if (t >= s.t && t < q.gone + 0.4) { on = true; const a = t - s.t, drop = spring(a, 1.2, 0.62), spin = expoOut(a / 0.7), leave = t > q.gone ? expoIn((t - q.gone) / 0.38) : 0, at = arrAt("_tile" + i, t) || { x: -0.95, y: PY + 1, s: 0.6 };
      rec.g.position.set(at.x, lerp(at.y - 0.3, at.y, drop) + leave * 0.2, lerp(-5, ARR_Z, drop));
      if (FLAT) rec.g.rotation.set(0, (1 - spin) * Math.PI * 2, 0.03 * Math.sin(t * 1.2)); else rec.g.rotation.set(0.05 * Math.sin(t * 1.7), (1 - spin) * Math.PI * 2 + 0.15 * Math.sin(t * 1.2), 0); rec.g.scale.setScalar(at.s); fade(rec, clamp(a / 0.08) * (1 - leave));
      rec.emis[0].emissive.copy(SEC_COL[i]).multiplyScalar(0.2 * pulse(a - 0.25, 0.05, 3)); }
    if (P.recap !== null && P.recap !== undefined && t >= P.recap) { on = true; const n = TILES.length, xs = ROWX(n), a = spring(t - P.recap - i * 0.09, 1.3, 0.66);
      const lit = pulse(t - P.recap - 0.5 - i * 0.3, 0.05, 2.5), hopv = kick(t - (DUR - 1.4) - i * 0.13, 0.12, 1.6, 3.2);
      const rows = n > 4 ? 2 : 1, cols = Math.ceil(n / rows), r = Math.floor(i / cols), c = i % cols, inRow = r < rows - 1 ? cols : n - cols * (rows - 1);
      const gx = (c - (inRow - 1) / 2) * Math.min(1.02, 2.3 / Math.max(1, cols - 1)), gy = rows === 2 ? (r === 0 ? 0.62 : -0.5) : 0.1;
      rec.g.position.set(gx, lerp(PY + gy - 0.3, PY + gy, a) + Math.max(0, hopv) + 0.04 * Math.sin(t * 2 + i), 0.3);
      if (FLAT) rec.g.rotation.set(0, (1 - a) * 1.5, 0.03 * Math.sin(t * 1.3 + i) - hopv * 0.4); else rec.g.rotation.set(0.32 + (1 - a) * 1.5, (c - (inRow - 1) / 2) * 0.16 + 0.1 * Math.sin(t * 1.3 + i) - hopv * 0.6, 0);
      rec.g.scale.setScalar(Math.min(0.82, 2.4 / cols) * (1 + 0.16 * lit)); fade(rec, clamp((t - P.recap - i * 0.09) / 0.12)); rec.emis[0].emissive.copy(SEC_COL[i]).multiplyScalar(0.22 * lit); }
    if (!on) fade(rec, 0);
  });
  placeDress(t);
  OBJS.forEach((rec) => { place(rec, t); placeClones(rec, t); });
  { // every object stays WHOLE inside the frame and under the captions, measured on screen (any camera, any depth)
    camera.updateMatrixWorld(); world.updateMatrixWorld(); const pa = new THREE.Vector3(), pb = new THREE.Vector3(), EDGE = 0.92, TOP = 0.54;
    OBJS.forEach((r) => { if (!r.g.visible || t > r.end) return; const g = r.g, near = g.position.z + r.d * g.scale.x / 2;
      const measure = () => { const hw = (r.w * Math.abs(Math.cos(g.rotation.y)) + r.d * Math.abs(Math.sin(g.rotation.y))) * g.scale.x / 2, hh = r.h * g.scale.x / 2;
        world.localToWorld(pa.set(g.position.x - hw, g.position.y - hh, near)).project(camera); world.localToWorld(pb.set(g.position.x + hw, g.position.y + hh, near)).project(camera); return [hw, hh]; };
      let [hw, hh] = measure(); const wide = pb.x - pa.x; if (wide > 2 * EDGE) { g.scale.multiplyScalar(2 * EDGE / wide); [hw, hh] = measure(); }
      const px = 2 * hw / Math.max(1e-4, pb.x - pa.x), py = 2 * hh / Math.max(1e-4, pb.y - pa.y);
      const dx = pb.x > EDGE ? -(pb.x - EDGE) * px : pa.x < -EDGE ? (-EDGE - pa.x) * px : 0, dy = pb.y > TOP ? -(pb.y - TOP) * py : 0;
      g.position.x += dx; g.position.y += dy; if (r.label) { r.label.mesh.position.x += dx; r.label.mesh.position.y += dy; } }); }
  { // section tiles stay whole at the sides too, however close the camera is
    camera.updateMatrixWorld(); world.updateMatrixWorld(); const EDGE_T = 0.9, qa = new THREE.Vector3(), qb = new THREE.Vector3();
    TILES.forEach((r) => { if (!r.g.visible) return; const g = r.g, hw = 0.56 * g.scale.x;
      world.localToWorld(qa.set(g.position.x - hw, g.position.y, g.position.z + 0.15)).project(camera); world.localToWorld(qb.set(g.position.x + hw, g.position.y, g.position.z + 0.15)).project(camera);
      const span = qb.x - qa.x; if (span <= 0.0001) return; const per = (2 * hw) / span;
      if (qb.x > EDGE_T) g.position.x -= (qb.x - EDGE_T) * per; else if (qa.x < -EDGE_T) g.position.x += (-EDGE_T - qa.x) * per;
      const top = world.localToWorld(qa.set(g.position.x, g.position.y + hw, g.position.z + 0.15)).project(camera).y, bot = world.localToWorld(qb.set(g.position.x, g.position.y - hw, g.position.z + 0.15)).project(camera).y;
      if (top > 0.52 && top > bot) g.position.y -= (top - 0.52) * 2 * hw / (top - bot); }); } /* and under the captions */
  { // a name chip never covers ANOTHER object: it moves to the other side of its own object when it would
    const rects = OBJS.filter((r) => r.g.visible).map((r) => { const s = r.g.scale.x; return { r, x0: r.g.position.x - r.w * s / 2, x1: r.g.position.x + r.w * s / 2, y0: r.g.position.y - r.h * s / 2, y1: r.g.position.y + r.h * s / 2 }; });
    const hit = (l, own) => { const hw = l.scale.x * (l.userData.frac || 0.6), hh = 0.33 * l.scale.y * 0.45;
      return rects.some((q) => q.r !== own && l.position.x + hw > q.x0 && l.position.x - hw < q.x1 && l.position.y + hh > q.y0 && l.position.y - hh < q.y1); };
    OBJS.forEach((r) => { if (!r.label || !r.label.mesh.visible) return; const l = r.label.mesh; if (!hit(l, r)) return;
      const s = r.g.scale.x, old = l.position.y, up = old > r.g.position.y; l.position.y = up ? r.g.position.y - r.h * s / 2 - 0.2 : r.g.position.y + r.h * s / 2 + 0.16;
      if (hit(l, r)) l.position.y = old; });
  }
  { // name chips never sit on each other: a chip that overlaps an earlier one moves up or down by one chip height
    const ls = OBJS.filter((r) => r.label && r.label.mesh.visible).map((r) => r.label.mesh).sort((p, q) => q.position.y - p.position.y);
    for (let i = 1; i < ls.length; i++) for (let j = 0; j < i; j++) { const A = ls[j], B = ls[i], wA = 2.0 * A.scale.x * (A.userData.frac || 0.62), wB = 2.0 * B.scale.x * (B.userData.frac || 0.62), hh = 0.33 * Math.max(A.scale.y, B.scale.y);
      if (Math.abs(A.position.x - B.position.x) < (wA + wB) / 2 && Math.abs(A.position.y - B.position.y) < hh) B.position.y = A.position.y - hh * 1.05; } }
  { // a name chip never runs off the frame: one past the side edge slides back in (measured on screen, so it holds for any camera move)
    camera.updateMatrixWorld(); world.updateMatrixWorld(); const EDGE = 0.9, pa = new THREE.Vector3(), pb = new THREE.Vector3();
    OBJS.forEach((r) => { if (!r.label || !r.label.mesh.visible) return; const l = r.label.mesh, hw = l.scale.x * (l.userData.frac || 0.62);
      world.localToWorld(pa.set(l.position.x - hw, l.position.y, l.position.z)).project(camera); world.localToWorld(pb.set(l.position.x + hw, l.position.y, l.position.z)).project(camera);
      const span = pb.x - pa.x; if (span <= 0.0001) return; const per = (2 * hw) / span;
      if (pb.x > EDGE) l.position.x -= (pb.x - EDGE) * per; else if (pa.x < -EDGE) l.position.x += (-EDGE - pa.x) * per;
      // nor up behind the captions: there it goes under its own object instead
      const topAt = () => { world.localToWorld(pa.set(l.position.x, l.position.y + 0.17 * l.scale.y, l.position.z)).project(camera); return pa.y; };
      if (topAt() > 0.53) { l.position.y = r.g.position.y - r.h * r.g.scale.x / 2 - 0.12; l.position.z = r.g.position.z + r.d * r.g.scale.x / 2 + 0.3; } }); }
  const heroBox = HERO && beams.length ? beamBox() : null;
  beams.forEach(({ b, beam, dots, m }) => { const a = OBJ[b.obj]; const life = 1 - smooth((t - b.t - 2.2) / 0.5); // a beam shows the link, then fades
    const on = life > 0.01 && a && a.g.visible && t >= b.t && (b.target === "screen" || b.target === "hero" || (OBJ[b.target] && OBJ[b.target].g.visible));
    if (!on) { beam.visible = false; dots.forEach((d) => (d.visible = false)); return; }
    const A = a.g.position.clone(), B = targetPos(b.target, new THREE.Vector3()), k = expoOut((t - b.t) / 0.4);
    const dir = B.clone().sub(A), L0 = dir.length(); dir.normalize(); const reach = (r, dy) => (r ? Math.min((r.w / 2 * r.g.scale.x + 0.05) / Math.max(0.01, Math.abs(dir.x)), (r.h / 2 * r.g.scale.x + 0.05 + (dy < 0 && r.label ? 0.36 : 0)) / Math.max(0.01, Math.abs(dir.y))) : 0);
    const ra = reach(a, dir.y), rb = OBJ[b.target] ? reach(OBJ[b.target], -dir.y) : heroBox ? Math.max(0, L0 - enterBox(A, dir, heroBox)) + 0.04 : 0; if (ra + rb > L0 - 0.08) { beam.visible = false; dots.forEach((d) => (d.visible = false)); return; }
    A.addScaledVector(dir, ra); B.addScaledVector(dir, -rb); A.z -= 0.4; B.z -= 0.4; /* behind whatever stands between */ const E = A.clone().lerp(B, k), mid = A.clone().add(E).multiplyScalar(0.5), len = A.distanceTo(E);
    beam.visible = true; beam.position.copy(mid); beam.scale.set(1, Math.max(0.001, len), 1); beam.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), E.clone().sub(A).normalize());
    m.color.copy(stageColour(t)).lerp(new THREE.Color(0xffffff), 0.3); m.opacity = Math.min(a.mats[0].opacity, 0.85) * life;
    dots.forEach((d, i) => { const f = ((t - b.t) * 0.9 + i / 3) % 1; d.visible = k >= 1; d.material.opacity = life; d.material.transparent = true; d.position.copy(A).lerp(B, f); d.material.color.copy(m.color); }); });
  FILM.uniforms.time.value = t;
  syncLensCams();
  composer.render();
}

// a link to the hero stops at its edge, never across its screen
function beamBox() { const w = new THREE.Box3().setFromObject(HERO_KIND === "phone" ? hinge : heroG), o = new THREE.Box3(), p = new THREE.Vector3();
  for (let i = 0; i < 8; i++) o.expandByPoint(world.worldToLocal(p.set(i & 1 ? w.max.x : w.min.x, i & 2 ? w.max.y : w.min.y, i & 4 ? w.max.z : w.min.z))); return o; }
function enterBox(A, dir, B) { // how far from A along dir (seen from the front: x and y) the box begins
  let near = 0; for (const k of ["x", "y"]) { if (Math.abs(dir[k]) < 1e-4) continue; near = Math.max(near, Math.min((B.min[k] - A[k]) / dir[k], (B.max[k] - A[k]) / dir[k])); } return near; }

window.addEventListener("hf-seek", (e) => renderAt(e.detail.time));
const fonts = [`800 40px "${F_CAP}"`, `700 40px "${F_CAP}"`, `600 40px "${F_CAP}"`, `900 40px "${F_CAP}"`, `700 40px "${F_MONO}"`, `500 40px "${F_MONO}"`, `400 40px "${F_NUM}"`];
Promise.all([...fonts.map((f) => (document.fonts ? document.fonts.load(f) : Promise.resolve())), bdReady, ENV_READY, ...SURF_READY, ...READY]).catch(() => {}).then(() => {
  TILES.forEach((r) => r.drawTile()); OBJS.forEach((r) => { if (r.label) drawLabel(r.label, r.o.label); });
  arrange(); renderAt(0); if (window.__hfWorldReady) window.__hfWorldReady();
});
