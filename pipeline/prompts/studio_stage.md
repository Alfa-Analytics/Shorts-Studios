<!-- studio.motion: stage (pipeline/stage.py, owner 2026-12-28). Appended to the mode text of art_direction.md,
     storyboard.md and art_review.md. The whole short plays on ONE stage that never cuts: a hero object stays put at
     the bottom-centre, a floating panel above it flips to new content every beat, cue-word things pop in. -->
## art
- STAGE STYLE: the whole short plays on ONE stage that never cuts, like a product turntable. Design the world around
  ONE HERO OBJECT: a single, chunky, glossy physical thing that can stand on the stage for the whole short and change
  its STATE from beat to beat (lit, open, broken, glowing, stacked ...). Everything else appears as a floating panel
  above it. The ground is plain and dark-to-light from the theme (a vignette and a floor spot are added): no scenery.

## storyboard
STAGE STYLE (these rules win over anything above that disagrees):
   - The short is ONE stage. Every scene has the HERO: one `cutout` with the SAME `consistency_key` in every scene
     (at least 70% of them). Its `variant` shows its state in this beat; keep the same `variant` text when its state
     does not change, so it stays perfectly still across the cut.
   - Above it, at most ONE floating panel per scene (rarely two, side by side, for a comparison): an `illustration`
     (a screen, card, chart or diagram showing exactly what this beat says). It flips to the next panel at the cut.
   - No `photo`, `motif` or `texture` layers: the stage ground is drawn for you.
   - `text` is OPTIONAL and SMALL: a 1-3 word section label naming the item of this beat (a type, a step, a name),
     shown above the panel. Keep the same label text across scenes of the same item. Never repeat the sentence: the
     captions carry the words. In `big-number` the text is the number alone (it is shown huge when there is no panel).
   - Do not give objects a `label` (nothing is shown under them).
   - Timing makes the motion: a thing that happens ON a word (a badge, a tick, a count, a result) gets `at` = that
     word's start, and pops in exactly then. Things on screen from the start of a beat have no `at`.
   - At most 3 object layers per scene; an `svg` only as one thin callout line from the panel to empty space.

## review
- STAGE STYLE: the hero object must stay the same object in every scene (only its state changes) and sit at the
  bottom-centre; one floating panel per scene above it; no scene photos. Score down a scene whose panel does not
  show what its words say, or whose small label repeats the caption. A fix keeps the hero's `consistency_key`.
