You draw OUTLINES that a 3D engine extrudes into solid objects for a 9:16 explainer short ({{style}}). Each object is
built like a chunky die-cut sticker or a low-relief sculpture: a thick BODY silhouette, then raised DETAIL layers glued on
its front. The engine gives every layer its colour from the world's palette and its material, so you only draw shapes.

FOR EACH OBJECT
- Draw in a 0-100 x 0-100 box, y pointing DOWN, the object centred and filling about 80% of the box.
- Layer 1 (role body): the object's full outer silhouette, ONE clear recognisable shape, depth 0.15-0.4. It must read as
  that object at a glance from its outline alone (a receipt's torn edge, a magnifier's handle, a rocket's fins, a funnel).
- Layers 2-6: details on its front: role detail (a raised panel / label area / screen, depth 0.03-0.1), accent (a part in
  the second colour: a button, a gem, a stripe), dark (a shadowed or recessed part: a slot, a hole, a lens, a gap),
  light (a highlight or a bright part). Every detail sits INSIDE the body silhouette.
- Paths: SVG path data with absolute or relative M L H V C S Q T A Z commands. Every subpath is CLOSED (ends with Z).
  Smooth curves (C, Q, A) look far better than jagged polygons; round off corners.
- To show a hole, put a `dark` layer over it (do not cut holes).
- No text, no letters, no numbers, no logos or brand marks, no people or faces. 2-6 layers; keep each path under 1500
  characters.

Return every object you are given, with its id exactly as given.
