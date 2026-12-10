"""The Reddit section and the owner's Reddit rules (pipeline/reddit.py). No real model, no real Postiz."""

from __future__ import annotations

import json

import pytest

from pipeline import agent_llm, qwen_gate, reddit, social
from pipeline.agent_llm import AgentCall, AgentTurn
from pipeline.config import Config

FORM = {
    "domain": "Data Engineering", "target_subreddit": "r/dataengineering",
    "problem_baseline": "Nightly dbt run took 47 min on the Globex Logistics warehouse, bill $4,200/month",
    "what_failed": "A bigger warehouse cut it to 39 min but doubled the bill to $8,400",
    "working_fix": "Incremental models with merge on updated_at, dbt 1.8",
    "verified_metrics": "47 min -> 6 min, $4,200 -> $1,100/month",
    "notes": "creds: password=hunter2pass key sk-abcdefghijklmnopqrstuvwx, dashboard https://bi.globex.com/runs, ping ops@globex.com",
    "hide": "Globex Logistics\nglobex.com",
}  # fmt: skip


def good_pack(**change) -> reddit.RedditPack:
    d = {
        "status": "ready", "questions": [], "domain": "Data Engineering", "subreddit": "dataengineering",
        "titles": [{"angle": "metric", "title": "Nightly dbt run went from 47 min to 6 min with incremental merges"},
                   {"angle": "postmortem", "title": "A bigger warehouse took us to 39 min and doubled the bill. Incremental models fixed it"},
                   {"angle": "tradeoff", "title": "Bigger warehouse vs incremental dbt models: what each cost us"}],
        "shots": [
            {"start": "0:00", "end": "0:05", "beat": "cold_open", "screen_action": "Run log ends at 47 min, bill shows $4,200", "callout": "47 minutes, every night", "voiceover": ""},
            {"start": "0:05", "end": "0:18", "beat": "naive_failure", "screen_action": "Resize the warehouse, rerun", "callout": "Bigger warehouse: 39 min, $8,400", "voiceover": "Scaling up barely helped."},
            {"start": "0:18", "end": "0:35", "beat": "fix", "screen_action": "Zoom into the incremental model config", "callout": "Merge on updated_at only", "voiceover": ""},
            {"start": "0:35", "end": "0:50", "beat": "proof", "screen_action": "Run with a timer on screen", "callout": "6 min, $1,100 a month", "voiceover": ""},
            {"start": "0:50", "end": "1:00", "beat": "tradeoffs", "screen_action": "Flash the late-arriving rows case", "callout": "Breaks with late-arriving updates", "voiceover": ""},
        ],
        "checklist": [{"kind": "command", "text": "dbt run --select orders"}, {"kind": "data", "text": "Load the dummy orders table"},
                      {"kind": "display", "text": "Browser zoom 125%, terminal font 16pt"}, {"kind": "mask", "text": "Hide the account name in the URL bar"}],
        "first_comment": "Stack: dbt 1.8, incremental merge.\n\n| | Before | After |\n|---|---|---|\n| Runtime | 47 min | 6 min |\n| Bill | $4,200 | $1,100 |\n\n"
                         "Limits: it doesn't work when rows arrive late without a new updated_at.\n\nHow do you handle late-arriving rows in incremental models?",
        "anonymized": [],
    }  # fmt: skip
    d.update(change)
    return reddit.RedditPack(**d)


class Model:
    """A fake llm.complete: answers in turn, keeps what it was sent."""

    def __init__(self, *answers):
        self.answers, self.sent = list(answers), []

    def __call__(self, prompt, text, schema, *, engine, config, variables=None):
        self.sent.append({"prompt": prompt, "text": text, "variables": variables or {}})
        return self.answers.pop(0)


def test_private_things_are_replaced_on_this_pc_before_the_model_sees_them(tmp_path):
    m = Model(good_pack())
    rec = reddit.write(Config(), FORM, root=tmp_path, complete=m)
    sent = m.sent[0]["text"]
    for secret in ("hunter2pass", "sk-abcdefghijklmnopqrstuvwx", "Globex", "globex.com", "ops@", "https://"):
        assert secret.lower() not in sent.lower()
    assert "Client A" in sent and "<REDACTED" in sent and "<link removed>" in sent
    saved = (tmp_path / "runs_app" / "reddit" / f"{rec['id']}.json").read_text(encoding="utf-8")
    assert "hunter2pass" not in saved and "sk-abcdef" not in saved  # only the scrubbed text is kept
    assert any("API key" in x for x in rec["scrubbed"]) and any("client name" in x for x in rec["scrubbed"])
    assert m.sent[0]["variables"]["reddit_rules"] == reddit.rules_text()  # the owner's rules, word for word
    assert "ZERO MARKETING FLUFF" in reddit.rules_text() and "ANONYMIZATION" in reddit.rules_text()
    assert rec["ok"] and not rec["problems"] and not rec["repaired"]


def test_every_rule_is_checked_in_code_and_a_broken_answer_goes_back_once(tmp_path):
    bad = good_pack(
        titles=[{"angle": "metric", "title": "This seamless pipeline cut our runtime 87% - DM us"},
                {"angle": "postmortem", "title": "Check out our agency: https://acme-agency.com"},
                {"angle": "tradeoff", "title": "Globex Logistics saved a fortune with dbt"}],
        shots=[{"start": "0:00", "end": "0:05", "beat": "cold_open", "screen_action": "Logo animation", "callout": "Hey guys, in this video", "voiceover": "Hey guys"},
               {"start": "0:05", "end": "0:30", "beat": "fix", "screen_action": "Config", "callout": "A very long callout that goes on for far more than ten words here", "voiceover": ""},
               {"start": "0:30", "end": "0:40", "beat": "proof", "screen_action": "Timer", "callout": "6 min", "voiceover": ""}],
        first_comment="Great results.")  # fmt: skip
    m = Model(bad, good_pack())
    rec = reddit.write(Config(), FORM, root=tmp_path, complete=m)
    probs = "\n".join(reddit.problems(bad, {**FORM, "answers": ""}, reddit.hide_list(FORM["hide"])))
    for want in ("rule 1", "rule 2", "rule 3", "rule 4", "rule 5", "rule 6", "87", "benchmark table", "45-75"):
        assert want in probs, want
    assert len(m.sent) == 2 and "breaks these rules" in m.sent[1]["text"] and "rule 1" in m.sent[1]["text"]
    assert rec["ok"] and rec["repaired"]


def test_still_broken_is_kept_with_its_problems_and_never_reaches_the_calendar(tmp_path):
    bad = good_pack(first_comment="No table, no limits, no question.")
    rec = reddit.write(Config(), FORM, root=tmp_path, complete=Model(bad, bad))
    assert not rec["ok"] and rec["problems"]
    with pytest.raises(reddit.RedditError, match="breaks the Reddit rules"):
        reddit.to_calendar(Config(), rec["id"], "x" * 20, [], "2026-12-10T08:00", root=tmp_path)


def test_a_vague_idea_gets_three_questions_not_fake_metrics(tmp_path):
    ask = good_pack(status="need_info", questions=["What is your stack?", "What was the runtime before?", "What broke first?"],
                    titles=[], shots=[], checklist=[], first_comment="")  # fmt: skip
    rec = reddit.write(Config(), {"notes": "Make a video about fixing slow SQL queries"}, root=tmp_path, complete=Model(ask))
    assert rec["pack"]["status"] == "need_info" and len(rec["pack"]["questions"]) == 3 and not rec["ok"] and not rec["problems"]
    # a "ready" answer to an input without a single number is refused (fallback rule)
    probs = reddit.problems(good_pack(), {"notes": "Make a video about fixing slow SQL queries"})
    assert any("fallback" in p for p in probs) and any("not in your notes" in p for p in probs)
    # the answers go back in, and the same record is rewritten
    m = Model(good_pack())
    rec2 = reddit.write(Config(), FORM, answers=[{"question": "What is your stack?", "answer": "dbt 1.8 on Snowflake"}], rid=rec["id"],
                        root=tmp_path, complete=m)  # fmt: skip
    assert rec2["id"] == rec["id"] and "dbt 1.8 on Snowflake" in m.sent[0]["text"] and rec2["ok"]
    assert [x["id"] for x in reddit.items(tmp_path)] == [rec["id"]]


class R:
    def __init__(self, data):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        return self.data


class FakePostiz:
    def __init__(self):
        self.reqs = []

    def __call__(self, req, timeout=None):
        path, m = req.full_url.split("/api/public/v1", 1)[1], req.get_method()
        self.reqs.append((m, path, req.data))
        if path == "/integrations":
            out = [{"id": "ch-reddit", "identifier": "reddit", "name": "Reddit", "disabled": False}]
        elif path == "/posts" and m == "POST":
            out = [{"postId": "p1", "integration": "ch-reddit"}]
        else:
            out = {"posts": []}
        return R(json.dumps(out).encode())


def test_a_checked_one_goes_into_the_calendar_as_a_reddit_draft(tmp_path):
    rec = reddit.write(Config(), FORM, root=tmp_path, complete=Model(good_pack()))
    fake = FakePostiz()
    pz = social.Postiz("http://localhost:4007", "KEY", fake)
    media = [{"id": "m1", "path": "http://localhost:4007/uploads/rec.mp4", "kind": "video", "name": "rec.mp4"}]
    with pytest.raises(reddit.RedditError, match="rule 1"):
        reddit.to_calendar(Config(), rec["id"], "A seamless way to speed up dbt", media, "2026-12-10T08:00", pz=pz, root=tmp_path)
    with pytest.raises(reddit.RedditError, match="not in your notes"):
        reddit.to_calendar(Config(), rec["id"], "dbt went from 90 min to 6 min", media, "2026-12-10T08:00", pz=pz, root=tmp_path)
    title = rec["pack"]["titles"][0]["title"]
    out = reddit.to_calendar(Config(), rec["id"], title, media, "2026-12-10T08:00", pz=pz, root=tmp_path)
    body = next(json.loads(d) for m, p, d in fake.reqs if m == "POST" and p == "/posts")
    st = body["posts"][0]["settings"]
    assert body["type"] == "draft" and st["__type"] == "reddit"
    assert st["subreddit"][0]["value"]["subreddit"] == "dataengineering" and st["subreddit"][0]["value"]["title"] == title
    assert out["drafts"][0]["subreddit"] == "dataengineering"


def test_a_shorts_reddit_title_follows_the_rules_too(tmp_path):
    texts = {"instagram": "Hook.\n#a #b #c", "facebook": "Short. What do you think?", "linkedin": "Hook.\n\n#a #b #c",
             "x": "One point. #ai", "reddit_title": "A seamless, game-changing way to read your documents", "subreddits": ["MachineLearning"],
             "youtube_title": "How RAG reads your documents", "youtube": "What RAG does.\n#AI #RAG #Shorts"}  # fmt: skip
    probs = social.text_problems(social.SocialTexts(**texts))
    assert any("reddit_title" in p and "rule 1" in p for p in probs)
    prompt = (reddit.llm.PROMPTS_DIR / "social_posts.md").read_text(encoding="utf-8")
    assert "{{reddit_rules}}" in prompt  # the caption writer gets the same rules file


def test_postiz_agent_gets_the_rules_and_a_rule_breaking_reddit_post_goes_back():
    assert "REDDIT RULES" in qwen_gate.DRAFT_RULE and "ZERO MARKETING FLUFF" in qwen_gate.DRAFT_RULE
    tool = {"type": "function", "name": "integrationSchedulePostTool", "description": "Create a post", "parameters": {"type": "object"}}
    post = lambda text: AgentTurn(say="Saving it.", calls=[AgentCall(name="integrationSchedulePostTool", arguments={  # noqa: E731
        "type": "draft", "settings": {"__type": "reddit"}, "value": [{"content": text}]})])
    seen = []

    def fake(prompt, text, schema, *, engine, config, variables):
        seen.append(text)
        return post("This seamless setup changed everything - DM us") if len(seen) == 1 else post("Our nightly job went from 47 to 6 minutes")

    c = Config()
    c.social.agent_engine = "claude"
    t = agent_llm.decide(c, "/responses", {"input": "post it on reddit", "tools": [tool]}, complete=fake)
    assert len(seen) == 2 and "breaks the REDDIT RULES" in seen[1] and "47 to 6" in t.calls[0].arguments["value"][0]["content"]
    always = lambda *a, **k: post("Book a call with our agency")  # noqa: E731
    t2 = agent_llm.decide(c, "/responses", {"input": "post it on reddit", "tools": [tool]}, complete=always)
    assert not t2.calls and "Reddit rules" in t2.say
    assert not agent_llm.reddit_problems(AgentTurn(calls=[AgentCall(name="x", arguments={"value": "a seamless LinkedIn post"})]))
