# Realism files for the 3D style (OWNER 2026-12-29)

From Poly Haven (https://polyhaven.com), all **CC0** (public domain: any use, no credit needed). Exact download URLs and
sha256 in `sources.json`.

- `hdri/*.hdr` (1k): real photographed places; their light and reflections light every object
  (`pipeline/stage3d.ENV_FILES`, picked per world mood by `env_for`). The place itself is never shown.
- `surface/*_nor.jpg`, `*_rough.jpg` (1k): surface relief + roughness: `smudge` (smooth_concrete_floor: fingerprints / wear
  on gloss and glass), `plaster` (white_plaster_02: clay, paper fibre), `concrete` (concrete_floor_02: set surfaces).
  Brushed metal is made in code (engine3d.js `BRUSH`).
