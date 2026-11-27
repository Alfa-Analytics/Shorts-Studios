"""Preview clips of the studio's motion and transition libraries, rendered through the real compositor.

python -m pipeline studio-library  ->  runs/_library/motion.mp4, transitions.mp4 (+ contact sheets)
Each beat shows one named preset on a placeholder object, labelled with its name. Generic by design (grey boxes).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from pipeline.motion import PRESETS
from pipeline.schemas import TimedSentence, TimedWord, WordTimings
from pipeline.schemas.studio import SceneGraph
from pipeline.studio_render import build_project
from pipeline.theme import load_presets
from pipeline.tools import find_exe

TRANSITIONS = ["focus-pull", "motif-iris", "ink-bleed", "brush-reveal", "torn-paper", "crack-split", "fold"]


def _graph(beats: list[dict], beat_s: float) -> SceneGraph:
    scenes = []
    for i, b in enumerate(beats):
        start, end = round(i * beat_s, 3), round((i + 1) * beat_s, 3)
        layers = [{"id": "bg", "type": "texture"}, {"id": "frame", "type": "motif", "motion": "settle"}]
        layers.append({"id": "obj", "type": "cutout", "asset_query": "placeholder", "consistency_key": "demo-object", "variant": b["name"],
                       "motion": b.get("motion", "none"), "at": start + 0.15})  # fmt: skip
        if b.get("svg"):
            layers.append({"id": "line", "type": "svg", "svg_d": "M180 1180 C400 1120 680 1240 900 1170", "stroke": "accent", "motion": "draw-on", "at": start + 0.2})
        layers.append({"id": "label", "type": "text", "text": b["name"], "motion": "fade-up", "at": start})
        scenes.append({"scene": i + 1, "start": start, "end": end, "voice": b["name"], "template": "hero",
                       "transition_in": b.get("transition", "focus-pull"), "muted_reading": b["name"], "layers": layers})  # fmt: skip
    return SceneGraph.model_validate({"short_id": "library", "metaphor": "library preview", "scenes": scenes})


def render_previews(out_dir: Path, hf: str, env: dict) -> dict[str, Path]:
    theme = load_presets()["slate-and-ember"].model_copy(update={"transitions": TRANSITIONS[:4]})
    ffmpeg = find_exe("ffmpeg")
    out_dir.mkdir(parents=True, exist_ok=True)
    jobs = {
        "motion": (_graph([{"name": m, "motion": m, "svg": m == "draw-on"} for m in PRESETS if m not in ("multiply-grid",)], 2.0), 2.0),
        "transitions": (_graph([{"name": "start"}] + [{"name": t, "transition": t} for t in TRANSITIONS], 2.2), 2.2),
    }
    results = {}
    for name, (graph, beat) in jobs.items():
        duration = graph.scenes[-1].end
        silent = out_dir / f"{name}.wav"
        subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", f"{duration}", str(silent)], check=True)
        wt = WordTimings(short_id=name, duration_s=duration, match_ratio=1, words=[TimedWord(word=" ", start=0, end=0.1, sentence=0, matched=True)],
                         sentences=[TimedSentence(text="", part="body", beat=0, start=0, end=duration)])  # fmt: skip
        proj = out_dir / name
        build_project(proj, graph, theme, wt, silent, {})
        mp4 = out_dir / f"{name}.mp4"
        subprocess.run([hf, "render", "--quality", "draft", "--output", str(mp4)], cwd=str(proj), capture_output=True, text=True, env=env, check=True)
        frames = []
        for s in graph.scenes:
            f = out_dir / f"_{name}{s.scene:02d}.png"
            at = s.start + (0.45 if name == "transitions" else 1.2)
            subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{at:.2f}", "-i", str(mp4), "-frames:v", "1", "-vf", "crop=1080:1100:0:250,scale=200:-2", str(f)])
            frames.append(f)
        sheet = out_dir / f"{name}-contact.jpg"
        args = sum((["-i", str(f)] for f in frames), [])
        subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args, "-filter_complex", f"hstack=inputs={len(frames)}", "-q:v", "3", str(sheet)])
        for f in frames:
            f.unlink(missing_ok=True)
        results[name] = mp4
    return results
