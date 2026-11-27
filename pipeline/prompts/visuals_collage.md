- `metaphor`: ONE visual world for this short, chosen from its idea, and every scene stays inside it.
  `name` is the world ("a roulette table", "a house and its foundations", "a forest before a fire season"),
  `mapping` says what stands for what ("leaders = gamblers, gas prices = chips, the election = the bookie").
  Pick something concrete and photographable with objects and hands, not abstract shapes or maps.
  No two shorts in this batch use the same metaphor.
- `scenes`: the picture for every spoken sentence, in order. The video is a calm, premium, handmade-looking 2D
  paper collage: cut-out photos of objects and hands on flat illustrated paper, thin lines drawing themselves on,
  lots of empty space. A viewer with the sound off must understand each sentence from its scene.
  - One scene per sentence. You may merge two very short sentences into one scene. The first scene starts at the hook.
  - `starts_at`: the first 3-6 words of the sentence where the scene starts, copied EXACTLY from the script.
  - `template`, and what each needs:
    - `hero`: one object (or two) inside the short's framing shape. The default way to show a thing. 1-2 subjects.
    - `compare`: two subjects side by side, split by a line (before/after, us/them, small/large). Exactly 2 subjects.
    - `multiply`: one object becoming a grid of copies (scale, spreading, "millions of"). Exactly 1 subject.
    - `diagram`: a plan / blueprint panel whose lines draw on, with 2-5 short `nodes` (a process, a chain of cause and effect). 0-3 subjects.
    - `grid`: 3-6 textured shapes, each with a small `label` (options, categories, parts). 3-6 subjects with labels.
    - `hand`: a hand holding or presenting an object (choosing, offering, holding power). 1-2 subjects; the hand is
      drawn by the template, so give the object(s) only.
    - `number`: one big number. Set `number` exactly as it is spoken ("43 days", "8,000", "90%"). 0-1 subject.
    - `quote`: the verbatim line on a quote card. Only for the sentence with the verbatim quote. No subjects.
    Never use the same template three scenes in a row. Use `number` for every number that matters.
  - `label`: a tiny label shown above the subject, max 4 words ("THE PLAN", "1991", "GAS PRICES"). Not the sentence itself.
  - `subjects`: the cut-out photos the scene needs. Each is ONE object photographed on a plain background:
    `key` is a reusable, generic, lowercase-hyphenated id ("casino-chip-stack", "paper-calendar-page", "fighter-jet-model");
    reuse the same key whenever the same object returns. `prompt` describes the object plainly for an image
    generator ("a tall stack of red and white casino chips, studio photo, plain background").
    NEVER faces, real or recognisable people, politicians, logos, brands, flags with emblems, or any text/writing.
    People only as anonymous hands, silhouettes or seen from behind.
  - `transition`: how the scene enters, chosen by meaning, and one of this short's theme transitions:
    `crack` = a problem or a break, `torn` = a reveal or a rupture, `brush` = building or fixing,
    `ink` = something spreading, `fold` = a turn or a reversal, `focus` = a realisation, `grow` = something emerging from the subject.
- `theme`: {{theme_instructions}}
