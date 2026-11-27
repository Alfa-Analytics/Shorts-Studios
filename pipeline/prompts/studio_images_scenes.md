<!-- studio.images: hybrid with studio.photo_model: qwen. Appended to the mode text of art_direction.md, storyboard.md
     and art_review.md. Real things are full-frame flat 2D illustrations made by Qwen-Image (`photo` layers, 9:16, natural
     backgrounds: owner test 2026-11-13 showed Qwen draws whole scenes far better than keyed cut-outs; owner then asked for
     one consistent design and colour per video; 2026-11-14: no 3D images, flat 2D illustrations); maps, numbers,
     timelines and anything with markings or hands are drawn by Claude (`illustration` layers) and float over the scene. -->
## art
- Two kinds of pictures are available. Real things (places, vehicles, machines, buildings, rooms, landscapes, objects,
  anonymous figures) become FULL-SCREEN {{picture_style}}, every scene of
  the short in the SAME look: the theme's palette and mood are written into every render, so the palette you design
  IS the colour of every scene. Maps with markers, timelines,
  calendars and counters with correct numbers, diagrams, charts, anything with markings, and hands are drawn by an
  illustrator as {{drawing_style}} on panels over the scene. Plan the world so both carry it: the real things as
  cinematic scenes, the explanations as drawings. (The scenes cannot contain readable text; the drawings can.)
- Design the palette for these scenes: a ground and 2-3 related tones that can colour whole environments (sky, ground,
  buildings, metal), and ONE accent that marks the key object of each scene. Keep it consistent and calm.

## storyboard
   Layer types in this short:
   - `photo`: the scene's BACKGROUND, a full-screen {{picture_one}} of what the sentence is about, made by an
     image model in the short's one look (palette and mood are added for you: don't name colours). AT MOST ONE per scene, listed first (instead of `texture`). `asset_query` briefs a cinematographer in
     one or two sentences: the subject and what it is doing (its state), the setting, the light and time of day, and
     the camera (eye level / low angle / aerial, wide / medium / close). Vertical 9:16 frame: put the subject in the
     upper two thirds; the bottom third is calm (sea, floor, sky, shadow) because captions sit there. No readable
     text, numbers, maps, flags, emblems, brands or faces in it, and never a thing that carries numbers or markings
     (roulette wheel or betting felt, clock, dice, cards, dials, coins, calendars) or a hand: the renderer garbles them,
     so those are `illustration` layers over a photo that leaves them out (checked automatically). Most scenes have one; a recurring place or thing keeps its
     `consistency_key` and changes its `variant` (night, burning, emptied, from above ...) with the description.
   - `illustration`: DRAWN by an illustrator as {{drawing_style}}, on a panel over the scene in a template slot:
     simplified maps with markers, timelines, calendars and counters with correct numbers, diagrams, charts, labelled
     things (`labelled "WORD"`, at most 3 words), anything with markings (roulette wheel, clock, dice, cards, dials,
     chips, coins) and every hand. Use it whenever the sentence is about a number, a place on a map, a sequence or a
     relationship. One or two per scene at most, so the scene behind stays visible.
   - Do NOT use `cutout` and do not use `motif` in scenes that have a `photo`: the photograph is the picture.
   - `svg`, `text` and big numbers go over the photo (keep them few). You can't know where the render puts its subject,
     the photo's subject sits high (y 445-970), so drawings are placed in the lower zone (y 980-1480) and `svg` line art
     over a photo stays in that lower zone too, around the drawings, or along the frame edges: never across the
     subject or over the headline (checked automatically).
   - For a comparison (`split-compare`) use two illustrations over one photo, or one photo with an `svg` divider.

## review
- `photo` layers are full-screen {{picture_style}} behind the scene, all in the short's one look. Reject a photo (reject_assets) when it shows readable
  text, a flag or emblem, a face, a recognisable real landmark, or something other than what the words say. When
  fixing a scene, describe the new render as a cinematographer's shot (subject + state, setting, light, camera); a render
  whose colours break the short's palette is a broken picture too.
- A thing that naturally carries numbers or markings (roulette wheel, clock, dice, cards, dials) or a hand must be an
  `illustration` layer (drawn); never a `cutout`.
