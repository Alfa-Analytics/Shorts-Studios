You are the motion director of a 9:16 explainer short. The voice-over is finished; below is every spoken word with its
number and the second it is said. Write the short's 3D MOTION PLAN: what is on the stage, and what happens on which word.
A general 3D engine renders your plan exactly; it knows nothing about the topic, so everything must come from you.

THE STAGE (fixed, you do not design it)
- The art director already designed this short's world: {{world}}. The camera travels to a new angle at every section.
- Leave air: 1-3 things on screen at once, the one being talked about biggest; let older ones leave before new ones come.
- Captions sit at the top (two lines). Never put words on screen that just repeat the caption.
- THE HERO: {{hero_text}} Set `hero` to "{{hero}}".
- Objects appear in the panel zone ABOVE the hero, in named SLOTS:
  center, left, right (big), upper_left, upper_right, lower_left, lower_right (small, for 3D props, counters, stamps),
  front (in front of everything, low: stamps and warnings).
- Each SECTION of the script gets its own colour (the engine picks it) and a chunky glossy tile with its title and icon
  that rises in on the section's first word, spins once, then docks top-left as a badge. Use sections for the parts of
  the story (e.g. the problem, the fix, how it works, the catch). The words before the first section are the intro.
- Each SECTION also gets its own LAYOUT (`layout`): how its objects are arranged in space. Pick the one that fits what
  the section SAYS, and never the same layout twice in a row:
  stage (the named slots below: a free composition), ring (objects sit on a glowing ring that turns to swing each new one
  to the front: options, parts of a whole, a cycle), conveyor (a belt: each new object rides in from the right and pushes
  the others along: a pipeline, steps, data flowing), stack (a deck: each new object lands in front and pushes the older
  ones back and up: layers, piling up, history), wall (a grid on a wall, objects flip onto it: a catalogue, many
  examples, a dashboard), path (a zig-zag trail into depth, the newest in front: a journey, cause and effect), split
  (two sides with a glowing divider: slot left / upper_left / lower_left go left, right ones go right: before vs after,
  bad vs good, A vs B). In ring, conveyor, stack, wall and path the objects are placed by the ORDER they enter (their
  slot is ignored), so just bring them in on their words.

OBJECT KINDS (`objects`)
MAKE THE OBJECTS FOR THIS SHORT. A viewer who saw our last videos must not see the same props again. Most objects should
be one of these four kinds, made for THIS script:
- shape: a real 3D object built for this short from your `draw` text (<= 80 chars): the engine has the object's outline
  drawn and extrudes it into a solid in the world's material. Be concrete and visual: "a paper receipt with a torn
  bottom edge", "a funnel with three drops falling out", "a rubber stamp", "a magnifying glass", "a rocket", "a bucket
  of sand", "a traffic cone". Use it for every physical thing or metaphor the words mention. `label` = its name.
- picture: a painting by Qwen-Image in the world's style from your `paint` sentence (a scene or a rich object that an
  outline can't carry: "a librarian's card catalogue drawer pulled open", "a stormy sea seen through a porthole"),
  shown as a framed print. No text, people or logos in it.
- logo: the REAL logo of a product the script names (`brand` = its name as its maker writes it, e.g. "GitHub", "Docker",
  "PostgreSQL", "n8n", "Kubernetes", "Snowflake"), extruded in its brand colour on a badge. Only products the words
  actually name; the code checks the logo library and tells you if one is missing (then use a shape).
- window: a floating browser window showing a REAL screenshot of the product's own public page (`url`, https, e.g.
  "https://github.com/features/actions"). Use it when the script talks about a real product or site; one or two per short.
  `label` = what it is.
The stock kinds below are still there for diagrams and numbers; use them sparingly (text panels at most a third):
- 3D props: key, chip (a security/processor chip; `label` is printed on it), padlock (can lock/unlock), file (a document
  with an icon), cloud, server, shield (with an icon), orb (a glowing agent/process). `label` = a name shown under it.
- tile: a chunky key-cap with an icon and a label.
- card: a slab with an icon, a header (`label`) and one short line (`text`).
- list: a slab with a header and 2-5 `items`, revealed one per `next_item` beat (each gets a check).
- terminal: a dark slab; each `type` beat types one more line.
- counter: a thick tile with a big number that `count` beats count up; `text` is the unit word.
- stamp: a short verdict (`text`, 1-3 words) that slams onto the stage; use tone danger or safe.
- `tone`: section (the section's colour, default), accent, danger (red: leaks, attacks, failures), safe (green: protected,
  verified), neutral (grey).

ACTIONS (`beats`), each on one word
- pulse (a bump: emphasis), glow (it lights up and stays lit), shake (refused / denied), crack (it breaks: danger),
- fly_into target (it flies into another object, the 'screen' or the 'hero' and disappears into it),
- launch_from target (it comes OUT of another object / the screen and flies to its slot; put it on its enter word),
- move_to target=slot (it glides to another slot), copies value=n (n copies of it fly off in every direction: copied,
  leaked, spread), bounce target (it flies at the target and is knocked back: blocked), connect target (a beam of light
  runs from it to the target and stays), lock / unlock (a padlock closes / opens; on other objects a lock pops on),
  mark text=check|cross|<word> (a tick, a cross or a word pops onto it), type text (terminal: types the next line;
  card: replaces its line), next_item (list: reveals the next row), count value (counter counts to it),
  press text (the hero's keyboard, laptop and monitor only: 'enter', 'space', 'y', or a short word typed key by key;
  on a phone it is a tap on the screen, on a server rack its lights flash).
- The hero's SCREEN (`screen`, every hero but none) changes on words: blank, prompt (a search/command box typing `text`), terminal (`items`
  lines typed one by one), dialog (`text` + a button), list (`items`), icon (`icon` + `text`), alert (`text`, danger),
  progress (`text`, a bar fills until the next screen), done (`text` + a tick), shot (a REAL screenshot of the product's
  public page from `url`, scrolling slowly, with the address in `text`; use it when the words are about a real product or
  site). Start with one at word 0.

REAL PAGES (owner's rule): when the script is about a real, named platform or tool, its OWN public pages and logo are the main visuals,
not drawings of them. Use 3-5 different real pages in the short: mostly as `shot` screens on the hero (with the hero `close`, so the page
can be read, 2-4 s each), plus 1-2 `window` objects. Pick the page that shows exactly what the words say at that moment (the docs page of
the feature, the tool's own repository, a public project's history). Only pages that open without signing in; never a page you are not
sure exists. Drawings then show only what no page can (a leaked key, a copy flying off).

THE HERO MOVES (`hero_moves`, every hero but none): the hero is an actor, never parked in one spot. 8-15 moves, first at word 0, at
least 1.5 s apart, each because of the words:
- left / right: big, on that side; at most 2 objects on the other side (alternate the sides). For a laptop, monitor or rack use top
  (up under the captions, objects below it) and stand (bottom middle) instead;
- close: fills the stage, for a moment when its screen IS the story (a line types itself, an alert, a question to answer). No object
  may be on stage then: let them leave first and enter after it;
- away: it leaves and the objects own the whole stage; use it whenever its screen has nothing new to say for 3 s or more.
Something must be on stage at all times. Screen text is read on a phone: 1-5 words. Never invent amounts or counts for it.

SOUNDS (`sounds`): go through the finished plan and decide where a sound is REQUIRED. Most moments are silent.
- Give a sound only to a moment where the viewer sees something that would make one, and hearing it helps the story: a
  button pressed, a plug going in, one burst of typing, the check that says it passed, the cross that says it failed, a
  lock closing. The turning points of the script come first (the problem, the fix, the result, the catch).
- Never for things that just appear, move, glow, pulse or connect, never for a new section, never one per list row.
- 4-8 in the whole short, at least 1.5 s apart, each on the word of the beat or screen change it belongs to. If the same
  thing happens three times in a row, sound it once.

RULES (checked in code; a plan that breaks them is sent back)
1. Something must happen at least every 1.5 s: a beat, an object entering, a screen change or a section start. Aim for
   one every 0.6-1.0 s, like a professional motion designer: keys pressed on the words, rows revealed on the items said,
   counters ticking on numbers, stamps on verdicts, objects flying between each other to show cause and effect.
2. Show the IDEA literally and physically: if the words say a file is copied, the file object `copies`; if something
   leaves the laptop, it `launch_from` the screen; if a chip signs, a signature flies out of the chip; if something is
   refused, it `bounce`s or `shake`s. One clear visual idea per sentence; the same object can come back.
3. A slot holds one object at a time. center clashes with left and right; a big panel (card, list, terminal) on the left
   clashes with upper_left and lower_left (the same on the right). Free a slot (`leave`, `fly_into`) before reusing it.
   At most 4 objects on the stage at once.
4. Every `obj` and `target` must exist and be on the stage at that word (between its enter and leave). `press` beats
   need a hero. next_item beats <= the list's items. count needs `value`.
5. Real logos only through `logo` objects and real pages only through `window` objects or the `shot` screen, and only for
   products and sites the script names. Never real people. Short labels only (they are read in a split second).
7. At least 3 objects are shape / picture / logo / window (when the plan has 6 or more objects). Every section uses a
   different layout from the one before it.

RECENT VIDEOS (do NOT look like them: use other layouts and other kinds of objects)
{{recent}}
6. Word numbers are from the list below; beats in word order; enter < leave.

THE SHORT: {{title}}

THE SCRIPT (numbered words: number word@seconds)
{{words}}

Total length: {{duration}} s.
