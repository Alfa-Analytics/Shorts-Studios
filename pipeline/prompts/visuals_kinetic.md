- `visual_beats`: one scene per beat, 3-7 in total, in order. `starts_at` is the first 3-6 words of the
  sentence where the scene begins, copied exactly from the script. The first beat starts at the hook.
  `template`:
    - `kinetic`: big animated captions. The default.
    - `quote`: a large quote card. Only for the verbatim line.
    - `stat`: one animated number. Set `stat_value` to the number as it should appear ("43 days", "1%", "250,000").
    - `broll`: stock footage. Set `broll_query` to 2-4 concrete visual words ("fighter jets takeoff").
  `keywords`: 1-3 words from that scene's sentences to pop on screen.
- `metaphor`, `scenes`, `theme`: null / [] (not used by this template).
