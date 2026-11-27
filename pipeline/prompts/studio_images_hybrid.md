<!-- studio.images: hybrid. Appended to the mode text of art_direction.md and storyboard.md: real physical things are
     photorealistic 3D renders made by an image model (cutout layers, FLUX.1 schnell); maps, timelines, diagrams and
     anything with words or numbers are drawn by an illustrator (illustration layers, Claude SVG). -->
## art
- Two kinds of pictures are available. Real physical things (vehicles, machines, buildings, places, objects,
  anonymous figures) become photorealistic 3D renders. Maps with markers, timelines, calendars with correct numbers,
  diagrams, charts and anything that needs a word or a number are drawn by an illustrator as 3D-shaded vector art.
  Plan the world so both carry it: the real things in render, the explanations in drawings. (The renders cannot
  contain readable text; the drawings can.)

## storyboard
   Choose each object layer's type by what it shows:
   - `cutout`: a REAL PHYSICAL THING, rendered as a photorealistic 3D render by an image model. Describe the thing,
     its material, condition and a three-quarter view. It cannot contain readable text, numbers, maps or diagrams.
   - `illustration`: DRAWN by an illustrator as 3D-shaded vector art: simplified maps with markers, timelines,
     calendars and counters with correct numbers, diagrams, charts, labelled things (`labelled "WORD"`, at most 3
     words). Use it whenever the sentence is about a number, a place on a map, a sequence or a relationship.
   Mix them: most scenes have one strong rendered thing; numbers, places and sequences are drawn.
   The image model garbles anything that naturally carries numbers or markings and deforms hands: a roulette wheel,
   clock, dice, playing cards, a dial or gauge, a scoreboard, and any hand MUST be an `illustration` (drawn).

## review
- When fixing a scene in a fix: a thing that naturally carries numbers or markings (roulette wheel, clock, dice,
  cards, dials) or a hand that came out garbled or deformed must become an `illustration` layer (it is then drawn by
  the illustrator, who can draw it correctly); keep `cutout` for plain physical things.
