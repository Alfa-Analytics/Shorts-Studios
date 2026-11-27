# Podcast → original shorts

Give it a YouTube link to a long interview. It finds the best ideas, writes original 30–60 s scripts about them,
voices them, animates them, and renders 1080×1920 MP4s with captions, titles and hashtags, plus a review page to
judge them.

```powershell
uv run python -m pipeline run --url "https://www.youtube.com/watch?v=..."
```

Output: `runs/<video_id>/out/` (MP4s, .srt captions, manifest.json, README.md) and `runs/<video_id>/review.html`.

## Setup (Windows 11, NVIDIA GPUs)

Needs: [uv](https://docs.astral.sh/uv/), Python 3.12 from python.org, Node 22+, ffmpeg + ffprobe on PATH,
Google Chrome, an NVIDIA driver with CUDA 12.6+, and the Claude Code CLI logged in (`claude`).

```powershell
.\make.ps1 setup    # main env, both GPU worker envs, HyperFrames, deno, .env
.\make.ps1 doctor   # every check should be PASS (WARN is OK)
```

Then fill in `.env`:

- `HF_TOKEN`: a Hugging Face **read** token, needed for speaker labels. First accept the terms at
  https://huggingface.co/pyannote/speaker-diarization-community-1.
- `CLAUDE_CODE_OAUTH_TOKEN`: optional; only for unattended runs (`claude setup-token`).

Optional:

- `assets/voice/me.wav`: 10–30 s of you speaking clearly. Without it, the built-in Chatterbox voice is used.
- `assets/music/`: music beds (mp3/wav). One is picked per short and ducked under the voice.
- `secrets/youtube_cookies.txt`: Netscape-format cookies, if YouTube starts bot-checking downloads.

## Everyday use

| Want to… | Run |
|---|---|
| Make shorts from a video | `uv run python -m pipeline run --url <url>` |
| Re-run one stage | `uv run python -m pipeline run --video <id> --stage 05` |
| Re-run from a stage on | `... --from-stage 05` |
| Redo one short only | `... --from-stage 05 --only s02` |
| Rebuild the review page | `uv run python -m pipeline review --video <id>` |
| See the stages | `uv run python -m pipeline stages` |
| Delete old source audio | `uv run python -m pipeline cleanup` |
| Run the tests | `uv run pytest` |

Everything is cached: re-running skips stages whose inputs and settings haven't changed. Add `--force` to redo.
Tweak behaviour in `config.yaml` (number of shorts, length, voice, pacing, colours) and the prompts in
`pipeline/prompts/`.

## The look: the animation studio

Each short is a calm paper-collage explainer built around one visual metaphor, designed from scratch from its own
script (`video.template: studio`, the default):

1. **Art direction**: Claude proposes three metaphors, scores them, picks one and designs the short's theme
   (palette, paper texture, framing shape, photo treatment, fonts, transitions), checked for contrast and harmony.
2. **Storyboard**: 2–5 second scenes on the real voice timings, each with a layout, layers, motion and transition.
3. **Assets**: every object is taken from the local library (`assets/library/`, searched by meaning) or generated
   on the GPU with FLUX.1 schnell and cut out with BiRefNet. An object that returns later is made from its first
   picture, so it stays the same object. No faces, people, logos or writing.
4. **Animation**: HyperFrames layers with depth (camera push, parallax), named motion presets and transitions.
5. **Art-director review**: after the first render Claude looks at one frame per scene, scores it 1–5 and redoes
   the weak scenes (up to 2 rounds).

Per short: `runs/<id>/studio/<sid>/` holds the art direction, theme, scene graph, storyboard and `review.html`
(before/after of every redone scene). `uv run python -m pipeline studio-variety --videos <id1>,<id2>` puts all
shorts of several episodes side by side. `theme.mode: auto-with-bias:<words>` leans the mood. The older looks are
still there: `video.template: collage` (preset scenes) or `kinetic` (v1). See the preset themes with
`uv run python -m pipeline themes --preview`.

First run on a new PC downloads FLUX.1 schnell FP8 (~17.6 GB, Apache-2.0), BiRefNet (MIT) and CLIP ViT-L/14 (1.7 GB).
Image generation needs ~14 GB free on one GPU.

## The review page

`runs/<id>/review.html` shows each short with its player, contact sheet, the source moment (with a YouTube link at
that second), the script and its rule checks, loudness and video checks, and an originality score. Rate each
short, write notes, and click **Download feedback.json**. Put the file in the run folder and the next report
shows your notes.

## Windows notes

- **Smart App Control** is on for this PC and blocks some unsigned DLLs. That is why the envs use the signed
  python.org Python and CUDA 12.6 torch builds. If an import fails with "DLL load failed", retry once (SAC
  sometimes allows a file on the second load), then check Event Viewer → CodeIntegrity → Operational.
- **GPUs are shared** with LM Studio and llama-server. GPU stages check free VRAM first and stop with
  `GPU_UNAVAILABLE` instead of crashing. `gpus:` in `config.yaml` picks the cards.
- **YouTube breaks old yt-dlp versions.** If downloads fail with an extractor error, run `.\make.ps1 update-ytdlp`.

## Costs

Claude runs through your Claude Code login: analysis about $0.60 and scripts about $0.50 per episode, plus per
short the studio's art direction, storyboard and review (roughly $1–2 per short, as reported by Claude). On a
subscription that counts against your usage limits. Everything else (voice, images, rendering) runs locally.
