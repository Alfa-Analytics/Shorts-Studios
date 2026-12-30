"""The hook guide (21 formulas from Jakeschincariol/youtube-agent-skill, MIT), the hint score and the five hooks."""

import json

from pipeline import hooks
from pipeline.schemas import HookIdea, Script, ScriptDraft, Scripts, ScriptsLLMOutput
from pipeline.stages import script as stage


def test_formulas_guide_and_licence():
    f = hooks.formulas()
    assert len(f) == 21 and all(x["fails_when"] and x["example"] for x in f)
    assert "Jake Schincariol" in (hooks.FORMULA_FILE.parent / "LICENSE").read_text(encoding="utf-8")
    guide = hooks.guide()
    assert "{{" not in guide and all(x["id"] in guide for x in f)


def test_score_is_the_repos_and_only_a_hint():
    fake = hooks.score("Ask AI for a source, and it may hand you a book that doesn't exist. It isn't lying. Here's what's really happening.")
    plain = hooks.score("What is an AI hallucination?")
    assert fake[0] == 40 and plain[0] == 33 and fake[1]


def _draft(n=5):
    base = {k: v for k, v in _script().items()}
    return ScriptDraft(**base, hooks=[HookIdea(text=base["hook"] if i == 0 else f"Other hook {i}.", formula=hooks.formulas()[i]["id"]) for i in range(n)])


def _script():
    fields = {"short_id": "s01", "title": "T", "hook": "Main hook here.", "body": ["One line.", "Two lines.", "Three lines."], "payoff": "So that is it.", "cta": ""}
    out = {}
    for name, f in Script.model_fields.items():
        if name in fields:
            out[name] = fields[name]
        elif f.is_required():
            out[name] = {"int": 0, "float": 0.0}.get(getattr(f.annotation, "__name__", ""), "x" if f.annotation is str else [])
    return out


def test_five_hooks_go_beside_scripts_json_not_into_it(tmp_path):
    ideas = {}
    plain = stage._split_hooks(ScriptsLLMOutput.model_construct(scripts=[_draft()]), ideas)
    assert type(plain[0]) is Script and len(plain[0].hook_options) == 3 and "hooks" not in plain[0].model_dump()
    assert len(ideas["s01"]) == 5
    hooks.save(tmp_path, ideas)
    hooks.save(tmp_path, {"s02": [{"text": "B", "formula": ""}]})  # --only s02 keeps the others
    assert set(hooks.load(tmp_path)) == {"s01", "s02"}
    cards = hooks.cards(tmp_path, "s01", plain[0].model_dump())
    assert len(cards) == 5 and cards[0]["text"] == "Main hook here." and all(c["formula"] and c["tip"] for c in cards)


def test_a_repaired_hook_stays_one_of_the_five():
    s = Script(**{**_script(), "hook": "Repaired hook."})
    five = stage._with_main([{"text": f"h{i}", "formula": "x"} for i in range(5)], s)
    assert len(five) == 5 and five[0]["text"] == "Repaired hook."


def test_every_script_prompt_uses_the_guide():
    from pipeline import PROMPTS_DIR

    for f in ("script", "lesson_script", "news_script", "project_script"):
        t = (PROMPTS_DIR / f"{f}.md").read_text(encoding="utf-8")
        assert t.count("{{hook_guide}}") == 1 and "2 OTHER hook" not in t
