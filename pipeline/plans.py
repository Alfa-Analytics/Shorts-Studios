"""Free and Premium (OWNER 2026-12-09): what each plan allows, read from config.yaml `customers.plans`.

Premium is shown to customers but can't be bought yet ("coming soon"); the owner gives it with
`python -m pipeline customers set-plan <email> premium`.
"""

from __future__ import annotations

from pipeline.config import Config, PlanCfg

KINDS = {  # what a customer can make: kind -> (name, one line)
    "topic": ("Explain a topic", "A short that teaches one tech, AI or data topic, with drawings and a voice"),
    "news": ("News short", "A short about one of this week's tech and AI news stories"),
    "podcast": ("Podcast short", "An original short in our own words about one idea from a YouTube interview"),
    "project": ("LinkedIn project", "A build walkthrough of your project, from your files and links"),
}
COMING_SOON = {"premium"}  # plans that can't be bought yet


def plan(cfg: Config, name: str) -> PlanCfg:
    return cfg.customers.plans.get(name) or cfg.customers.plans["free"]


def allowed(cfg: Config, plan_name: str, kind: str) -> bool:
    return kind in plan(cfg, plan_name).kinds


def videos_left(cfg: Config, plan_name: str, used: int) -> int:
    return max(0, plan(cfg, plan_name).videos_per_month - used)


def table(cfg: Config) -> list[dict]:
    """The plans as the Plans page shows them."""
    out = []
    for key, p in cfg.customers.plans.items():
        out.append({
            "key": key, "label": p.label, "coming_soon": key in COMING_SOON,
            "lines": [
                f"{p.videos_per_month} videos a month",
                "Kinds: " + ", ".join(KINDS[k][0] for k in p.kinds),
                f"{p.quality}" + (", with a small \"Made with Alfa Studio\" mark" if p.watermark else ", no mark"),
                # OWNER 2026-12-10: say where the pictures are made; no queue line; storage said as "saved in our database"
                "Pictures made with our own AI models on our servers (local GPUs)" if p.gpu_pictures else "Pictures made with cloud AI models",
                (f"Up to {p.videos_per_month} videos" + (" a month" if p.videos_per_month > 3 else "") + " saved in our database for "
                 + (f"{p.keep_days} days" if p.keep_days < 365 else f"{p.keep_days // 365} year" + ("s" if p.keep_days >= 730 else ""))),
            ],
        })  # fmt: skip
    return out
