# Motion library

Named, reusable motion presets for studio layers (`pipeline/motion.py`). Storyboards (S2) pick one per layer;
the compositor turns it into GSAP. Calm by design: 0.6-1.2 s entrances on power2/power3/expo eases, then a slow
continuous move for the rest of the scene. No shake, glitch or bounce. Preview: `python -m pipeline studio-library`.

| preset | kind | what it does |
|---|---|---|
| `breathe` | continuous | grows 2.5% once, very slowly |
| `draw-on` | special | SVG line draws itself on |
| `drift` | continuous | slowly drifts across |
| `fade-up` | entrance + slow drift | fades in rising 26 px |
| `multiply-grid` | special | one object becomes a 3x3 grid (multiply-grid template) |
| `none` | special | already there |
| `orbit` | continuous | slowly turns 4 degrees while drifting |
| `pop-soft` | entrance + slow drift | settles from 94% (no overshoot) |
| `rise` | entrance + slow drift | rises 80 px into place |
| `scale-in` | entrance + slow drift | grows from 86% while fading in |
| `settle` | entrance + slow drift | lands with a 2.5 degree turn, like paper placed on a table |
| `sink` | entrance + slow drift | drops 60 px into place |
| `slide-in-down` | entrance + slow drift | slides down into place |
| `slide-in-left` | entrance + slow drift | slides 140 px in from the left |
| `slide-in-right` | entrance + slow drift | slides in from the right |
| `slide-in-up` | entrance + slow drift | slides up into place |
| `slow-push` | continuous | slowly grows 7% for the whole scene |
| `stagger-in` | special | children appear one after another |

Every scene also gets depth (2.5D): a slow camera push towards its main object, layers drifting by depth
(paper < frame < lines < objects < foreground), a few degrees of perspective turn on cut-outs, deeper shadows for nearer objects.

# Transitions

`pipeline/collage.py` (studio names map onto the same pieces):

| transition | meaning | how |
|---|---|---|
| `crack-split` | a problem, a break | a crack line draws across, the new scene opens along it |
| `torn-paper` | a reveal, a rupture | the new scene rises with a torn top edge |
| `brush-reveal` | building, fixing | a brush stroke in the feature colour sweeps across and wipes the new scene in |
| `ink-bleed` | something spreading | the new scene spreads from a corner like ink, soft-edged |
| `fold` | a turn, a reversal | the new scene turns in like a page from its left edge, shaded while angled |
| `focus-pull` | a realisation | the new scene comes into focus from a blur |
| `motif-iris` | a new chapter, zooming in | the new scene opens from the centre of the framing shape |
