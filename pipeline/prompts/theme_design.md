design this short's look as JSON, chosen from its topic and mood (not copied from any example):
  - `name`: a short slug; `mood`: 2-3 words ("warm, hopeful, earthy", "tense, clinical, cold", "bold, energetic, sunny").
  - `ground`: "light" (scenes on paper) or "dark" (scenes on the dark tone).
  - `palette` (#rrggbb): `bg_light` (the paper), `bg_dark`, `feature` (fill of the framing shape and panels),
    `ink` (the darkest colour), `line` (thin line work), `accent` (the ONE accent: highlighted caption word and one key detail),
    `accent2` (optional, only for one key moment, else null).
    Rules, checked automatically: text on the ground and labels on `feature` need WCAG AA contrast 4.5:1, the accent
    3:1 on the ground; `ink` is near-black; the base colours stay in one colour family and are muted (low saturation),
    unless the mood is explicitly bold/energetic; never a rainbow. Avoid colour clichés (not every health topic is blue,
    not every money topic is green); if a cliché truly fits, explain why in `cliche_justification`.
  - `texture`: `kind` one of paper, newsprint, concrete, fabric, riso, film; `strength` 0.1-1.0.
  - `motif`: the recurring framing shape that fits the metaphor: circle, arch, window, blob, hexagon or torn.
  - `photo_treatment`: mono_accent (black-and-white with the accent as the one colour), duotone (in theme colours) or tint.
    Choose by the objects: if an object's own colour carries the meaning (a manila folder, rust, a red light, fresh vs
    rotten food), mono_accent would turn it grey and the viewer loses it: use tint. mono_accent suits objects that read
    by shape alone.
  - `typography`: `display`, `body` (captions) and `label` fonts, ONLY from: Inter, DM Sans, Space Grotesk (sans);
    Fraunces, EB Garamond, Instrument Serif (serif); IBM Plex Mono, JetBrains Mono (mono). The label is a mono or sans;
    captions are never mono.
  - `transitions`: the 2-4 transitions that fit this mood and the story's beats, chosen by meaning, from:
    `crack-split` (a problem, a break), `torn-paper` (a reveal, a rupture), `brush-reveal` (building, fixing),
    `ink-bleed` (something spreading), `fold` (a turn, a reversal), `focus-pull` (a realisation),
    `motif-iris` (opening into the framing shape: a new chapter, zooming in).
  The shorts of this episode are a FAMILY: use the SAME texture kind and the SAME display + body fonts for all of them,
  but give each short its own palette (a different accent or ground) and its own motif.
