"""OWNER 2026-12-30: scripts, hooks and posts go through blader/humanizer's rules."""

from pipeline import humanize


def test_every_prompt_that_writes_for_viewers_holds_the_current_guide():
    for name in humanize.PROMPTS:
        text = (humanize.PROMPTS_DIR / name).read_bytes().decode("utf-8").replace("\r\n", "\n")
        assert text.count(humanize.block()) == 1, f"{name}: run python -m pipeline.humanize"
    assert "{{" not in humanize.guide()  # a running server must be able to use it as it is


def test_the_clear_tells_are_caught_and_plain_writing_is_not():
    bad = ["It's not just a tool, it's a new way to work.", "Costs fell by half. Let that sink in.", "Here's the thing: it broke.",
           "We're thrilled to announce a release.", "Let's delve into indexes.", "It runs — fast — on a laptop."]
    assert all(humanize.tells(x) for x in bad)
    good = ["We didn't lose the backups. We lost the encryption keys.", "That's GitHub Actions, and here's how it works.",
            "Follow Alfa Analytics for more.", "It isn't lying. Here's what's really happening.", "An 8-bit, on-device model — smaller, same parts."]
    assert not any(humanize.tells(x) for x in good)
