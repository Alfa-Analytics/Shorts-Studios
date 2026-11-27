<!-- Prompt template for the full-screen scene pictures made with Qwen-Image (`photo` layers; studio.images: hybrid +
     studio.photo_model: qwen). Owner 2026-11-14: "I don't want 3D images inside the video": every scene is a flat 2D
     editorial illustration in ONE look per short ({{look}}: the theme palette as colour names + mood, same in every
     prompt). {{subject}} is the picture prompt Claude wrote for this scene from the script and its explanation
     (prompts/image_prompts.md), or the storyboard brief; "no X" phrases and frame-thirds directions are removed
     (library.photo_subject). Name only what we WANT: the model paints anything named, even after "no", and with the
     Lightning LoRA the negative prompt is off. {{people}} is "Deserted and unpopulated." unless people are asked for. -->
A flat 2D editorial illustration, one continuous vertical scene: {{subject}}. {{people}}
Modern explainer-video illustration style: bold simple shapes, clean crisp edges, flat colour fills with a little soft
shading, subtle paper grain, clear silhouettes, an uncluttered composition with one clear focal subject in the middle
of the frame and calm open space above and below it. {{look}} Plain, unmarked, unbranded surfaces.
