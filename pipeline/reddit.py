"""The Reddit section (OWNER 2026-12-07): the owner's raw engineering notes -> a screen-recording script + Reddit post.

"Make another section for platform reddit: the guardrail for Claude or whatever LLM we use there should follow this
strictly." The owner's six Reddit rules live in ONE file, `prompts/reddit_rules.md`, and every model that writes for
Reddit gets them: this section (`prompts/reddit_studio.md`), the Reddit title of a finished short
(`prompts/social_posts.md` via `social.write_texts`) and Postiz's Agent (`qwen_gate.DRAFT_RULE`).

The rules are not left to the model. In code:

- Rule 6 (anonymization) runs BEFORE the model sees anything: `Scrubber` replaces API keys, tokens, passwords,
  connection-string passwords, private keys, emails, links, IP addresses, bare domains and the client names the owner
  lists with placeholders, on this PC. Only the scrubbed text is sent, saved and shown again.
- `problems()` checks every answer: buzzwords (1), sales pitch / CTA / links (2), every shot has an on-screen callout of
  at most 10 words on a 16:9 screen (3), no greeting / logo / title card at 0:00 (4), the naive-failure and trade-off
  beats are there and the first comment names a limitation (5), nothing private leaked back (6), plus the owner's
  production format (3 titles A/B/C, the 5-beat arc in 45-75 s, a checklist of each kind, a first comment with a
  benchmark table and a question) and "no invented metrics": every number must be in the owner's input.
- A broken answer gets ONE repair call with the list of problems; if it is still broken it is saved with its problems
  and can't be put into the calendar.
- Fallback: a vague idea without real numbers gets 3 questions (`status: need_info`), never a script with fake metrics.

Records: runs_app/reddit/<id>.json. The model is the Models tab's "Reddit posts" part (`llm.reddit_engine`).
"""

from __future__ import annotations

import json
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Literal

from pydantic import Field

from pipeline import ROOT, llm
from pipeline.schemas.common import Strict

PROMPT = "reddit_studio.md"
RULES = "reddit_rules.md"
DIR = "reddit"
DOMAINS = ["Data Engineering", "AI Agents", "RAG", "Cloud Cost", "IT Automation"]
FIELDS = ("domain", "target_subreddit", "problem_baseline", "what_failed", "working_fix", "verified_metrics", "notes")
BEATS = ("cold_open", "naive_failure", "fix", "proof", "tradeoffs")
BEAT_LABEL = {"cold_open": "The Cold Open", "naive_failure": "The Naive Failure", "fix": "The Architecture / Code Fix",
              "proof": "Live Execution & Proof", "tradeoffs": "Trade-offs & Limits"}  # fmt: skip
ANGLES = ("metric", "postmortem", "tradeoff")
_LOCK = threading.Lock()


class RedditError(Exception):
    pass


def rules_text() -> str:
    """The owner's six Reddit rules, word for word (the one source every Reddit writer reads)."""
    return (llm.PROMPTS_DIR / RULES).read_text(encoding="utf-8").strip()


# ---------------------------------------------------------------- the answer


class Title(Strict):
    angle: Literal["metric", "postmortem", "tradeoff"]
    title: str = Field(description="the Reddit post title")


class Shot(Strict):
    start: str = Field(description='"m:ss"')
    end: str = Field(description='"m:ss"')
    beat: Literal["cold_open", "naive_failure", "fix", "proof", "tradeoffs"]
    screen_action: str = Field(description="what to record on screen")
    callout: str = Field(description="on-screen callout / burned-in caption, at most 10 words")
    voiceover: str = Field(description='optional voiceover, concise and flat; "" when none')


class CheckItem(Strict):
    kind: Literal["command", "data", "display", "mask"]
    text: str


class RedditPack(Strict):
    status: Literal["ready", "need_info"]
    questions: list[str] = Field(description='exactly 3 when status is "need_info", else []')
    domain: str
    subreddit: str = Field(description='the target subreddit name without "r/"')
    titles: list[Title] = Field(description="3: metric, postmortem, tradeoff (in that order)")
    shots: list[Shot] = Field(description="the shot list, 45-75 seconds, the 5 beats in order")
    checklist: list[CheckItem]
    first_comment: str = Field(description="Reddit markdown: stack & versions, before/after table, limits, one question")
    anonymized: list[str] = Field(description='what you replaced, as "what -> placeholder" (never the secret itself)')


# ---------------------------------------------------------------- rule 6, on this PC, before the model sees anything

_SECRETS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"), "<REDACTED_PRIVATE_KEY>", "private key"),
    (re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{16,}"), "<REDACTED_API_KEY>", "API key"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "<REDACTED_AWS_KEY>", "API key"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"), "<REDACTED_API_KEY>", "API key"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), "<REDACTED_TOKEN>", "token"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), "<REDACTED_TOKEN>", "token"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "<REDACTED_JWT>", "token"),
    (re.compile(r"(?i)\bbearer\s+(?!<REDACTED)[A-Za-z0-9._~+/=-]{12,}"), "Bearer <REDACTED_TOKEN>", "token"),
]  # fmt: skip
_KV = re.compile(r"(?i)\b((?:api[_-]?key|apikey|secret|token|password|passwd|pwd|access[_-]?key|client[_-]?secret|auth)\w*)"
                 r"(\s*[:=]\s*)(['\"]?)(?!<REDACTED)([^\s'\",;]{4,})\3")  # fmt: skip
_CONN = re.compile(r"\b([a-z][a-z0-9+.-]*://)([^\s:/@]+):(?!<REDACTED)([^\s@/]+)@")
_URL = re.compile(r"\bhttps?://[^\s)>\]'\"]+", re.I)
_LOCAL_URL = re.compile(r"^https?://(localhost|127\.0\.0\.1|0\.0\.0\.0)([:/]|$)", re.I)
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
_IP = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_TLDS = "com|io|net|org|co|ai|dev|cloud|internal|local|corp|biz|tech|xyz|info|uk|pk"
_DOMAIN = re.compile(rf"\b(?:[a-z0-9-]+\.)+(?:{_TLDS})\b(?!\.\w)", re.I)
_SAFE_IPS = {"127.0.0.1", "0.0.0.0", "10.0.0.x"}


def hide_list(text: str) -> list[str]:
    """The owner's "names to hide" box: one per line or comma separated."""
    return [h.strip() for h in re.split(r"[,\n;]", text or "") if len(h.strip()) >= 2]


class Scrubber:
    """Replaces private things with placeholders, the same thing always with the same placeholder."""

    def __init__(self, hide: list[str]):
        self.hide = sorted({h for h in hide}, key=len, reverse=True)
        self.names: dict[str, str] = {}
        self.domains: dict[str, str] = {}
        self.found: dict[str, int] = {}

    def _count(self, what: str, n: int = 1) -> None:
        if n:
            self.found[what] = self.found.get(what, 0) + n

    def __call__(self, text: str) -> str:
        t = str(text or "")
        for rx, rep, what in _SECRETS:
            t, n = rx.subn(rep, t)
            self._count(what, n)
        t, n = _CONN.subn(lambda m: f"{m[1]}{m[2]}:<REDACTED>@", t)
        self._count("password", n)
        t, n = _KV.subn(lambda m: f"{m[1]}{m[2]}{m[3]}<REDACTED>{m[3]}", t)
        self._count("password or key", n)
        self._count("link", len([u for u in _URL.findall(t) if not _LOCAL_URL.match(u)]))
        t = _URL.sub(lambda m: m[0] if _LOCAL_URL.match(m[0]) else "<link removed>", t)
        self._count("email", len([e for e in _EMAIL.findall(t) if not e.lower().endswith(".example")]))
        t = _EMAIL.sub(lambda m: m[0] if m[0].lower().endswith(".example") else "person@acme.example", t)
        for h in self.hide:  # before the domain rule: "globex.com" in the list becomes a client, not acme1.example
            rx = re.compile(rf"(?<![\w-]){re.escape(h)}(?![\w-])", re.I)
            if rx.search(t):  # a letter only for a name that is really there: the first one found is Client A
                label = self.names.setdefault(h.lower(), f"Client {chr(65 + len(self.names) % 26)}")
                t, n = rx.subn(label, t)
                self._count("client name", n)
        t, n = _IP.subn(lambda m: m[0] if m[0] in _SAFE_IPS or m[0].startswith("127.") else "10.0.0.x", t)
        self._count("IP address", n)

        def dom(m: re.Match) -> str:
            return self.domains.setdefault(m[0].lower(), f"acme{len(self.domains) + 1}.example")

        t, n = _DOMAIN.subn(dom, t)
        self._count("domain", n)
        return t

    def summary(self) -> list[str]:
        return [f"{n} {what}{'' if n == 1 else 's'}" for what, n in sorted(self.found.items())]


def leaks(text: str, hide: list[str] | None = None) -> list[str]:
    """Private things still in a text (rule 6): secrets, emails, outside links, IPs, real domains, hidden names."""
    out = []
    if any(rx.search(text) for rx, _, _ in _SECRETS) or _KV.search(text) or _CONN.search(text):
        out.append("a key, token or password")
    if [e for e in _EMAIL.findall(text) if not e.lower().endswith(".example")]:
        out.append("an email address")
    if [u for u in _URL.findall(text) if not _LOCAL_URL.match(u)]:
        out.append("a link")
    if [ip for ip in _IP.findall(text) if ip not in _SAFE_IPS and not ip.startswith("127.")]:
        out.append("an IP address")
    doms = sorted({d.lower() for d in _DOMAIN.findall(text)})
    if doms:
        out.append("a real domain (" + ", ".join(doms[:3]) + ")")
    for h in hide or []:
        if re.search(rf"(?<![\w-]){re.escape(h)}(?![\w-])", text, re.I):
            out.append("a name from your hide list")
            break
    return out


# ---------------------------------------------------------------- rules 1-5, checked in code

BUZZWORDS = [
    r"game[- ]?chang\w*", r"revolution\w*", r"seamless\w*", r"unlock\w*", r"leverag\w*", r"cutting[- ]edge",
    r"end[- ]to[- ]end", r"next[- ]level", r"supercharg\w*", r"synerg\w*", r"best[- ]in[- ]class", r"world[- ]class",
    r"state[- ]of[- ]the[- ]art", r"empower\w*", r"transformative", r"disrupt\w*", r"paradigm", r"unleash\w*",
    r"skyrocket\w*", r"blazing(ly)?[- ]fast", r"turnkey", r"holistic", r"robust solution", r"innovative",
    r"harness(ing)? the power", r"take (it|your \w+) to the next", r"magic(al)?ly",
]  # fmt: skip
CTA = [
    r"\bdm (us|me)\b", r"\bpm (us|me)\b", r"\bdm for\b", r"book (a|your) (call|demo|meeting)", r"schedule a (call|demo)",
    r"check out our", r"our agency", r"our (company|firm|services)", r"\bhire us\b", r"contact us", r"reach out",
    r"get in touch", r"link in (bio|comments?)", r"visit our", r"\bsign up\b", r"\bsubscribe\b", r"free (consultation|audit|trial)",
    r"we help (companies|teams|businesses)", r"let us help", r"(drop|send) (us|me) a (message|line)", r"\bfollow (us|me)\b",
]  # fmt: skip
INTRO = re.compile(r"^\s*(hey|hi|hello|welcome|what'?s up|in this video|today,? (we|i)|so,? today|let'?s (talk|dive|get)|"
                   r"ever wondered|quick (intro|video)|i'?m going to show)", re.I)  # fmt: skip
INTRO_SCREEN = re.compile(r"\b(logo|intro animation|title card|splash|face ?cam|webcam|talking head|channel name)\b", re.I)
LIMITS = re.compile(r"limit|trade-?off|edge case|does(n'?t| not) (work|scale|fit)|won'?t work|breaks|fails? when|don'?t use|"
                    r"not (worth|a fit)|caveat|downside", re.I)  # fmt: skip
_NUM = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")


def _hits(patterns: list[str], text: str) -> list[str]:
    return sorted({m.group(0).lower() for p in patterns for m in re.finditer(rf"(?<![\w-]){p}", text, re.I)})


def word_problems(text: str, where: str) -> list[str]:
    """Rules 1 and 2: buzzwords and sales pitch."""
    probs = []
    if b := _hits(BUZZWORDS, text):
        probs.append(f"{where}: marketing buzzwords ({', '.join(b)}): use plain engineering words (rule 1)")
    if c := _hits(CTA, text):
        probs.append(f"{where}: sales pitch / call to action ({', '.join(c)}) (rule 2)")
    return probs


def text_problems(text: str, where: str) -> list[str]:
    """Rules 1, 2 and 6 for any Reddit text (also used for a finished short's Reddit title and the Agent)."""
    probs = word_problems(text, where)
    for what in leaks(text):
        probs.append(f"{where}: {what} (rules 2 and 6: no links, nothing private)")
    return probs


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "").rstrip(".") for n in _NUM.findall(text or "")}


def _secs(t: str) -> int | None:
    m = re.fullmatch(r"\s*(\d{1,2}):([0-5]\d)\s*", t or "")
    return int(m[1]) * 60 + int(m[2]) if m else None


def problems(p: RedditPack, given: dict, hide: list[str] | None = None) -> list[str]:
    """Every way an answer breaks the owner's rules or production format. [] = ready to use."""
    probs: list[str] = []
    every = json.dumps(p.model_dump(), ensure_ascii=False)
    for what in leaks(every, hide):
        probs.append(f"anonymization: the answer contains {what} (rule 6)")
    if p.status == "need_info":
        if len(p.questions) != 3 or any("?" not in q for q in p.questions):
            probs.append("fallback: ask exactly 3 short questions (each ending with ?)")
        return probs
    source = " ".join(str(given.get(k) or "") for k in (*FIELDS, "answers"))
    have = _numbers(source)
    if not have:
        probs.append('fallback: the input has no real numbers: answer with status "need_info" and 3 questions')
    # 1 + 2: words, pitch, links
    texts = [("title " + "ABC"[i], t.title) for i, t in enumerate(p.titles)]
    texts += [(f"shot {s.start}", f"{s.screen_action}\n{s.callout}\n{s.voiceover}") for s in p.shots]
    texts.append(("first comment", p.first_comment))
    for where, txt in texts:
        probs += word_problems(txt, where)
    # titles
    if [t.angle for t in p.titles] != list(ANGLES):
        probs.append("titles: exactly 3, in this order: metric (A), postmortem (B), tradeoff (C)")
    for i, t in enumerate(p.titles):
        if not 15 <= len(t.title) <= 300:
            probs.append(f"title {'ABC'[i]}: {len(t.title)} characters (15-300)")
        if "#" in t.title or re.search(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", t.title):
            probs.append(f"title {'ABC'[i]}: no hashtags or emoji")
    # the shot list: 5 beats in order, 45-75 s, mute-first (3), no intro (4), failure + trade-offs (5)
    if not p.shots:
        probs.append("shots: the shot list is empty")
    else:
        beats = [s.beat for s in p.shots]
        order = [b for i, b in enumerate(beats) if i == 0 or beats[i - 1] != b]
        if order != list(BEATS):
            probs.append("shots: the 5 beats in this order, each once: cold_open, naive_failure, fix, proof, tradeoffs (rule 5)")
        times = [(_secs(s.start), _secs(s.end)) for s in p.shots]
        if any(a is None or b is None or b <= a for a, b in times):
            probs.append('shots: every start/end is "m:ss" and end is after start')
        else:
            if times[0][0] != 0:
                probs.append("shots: the first shot starts at 0:00 (rule 4)")
            if any(times[i][0] < times[i - 1][1] for i in range(1, len(times))):
                probs.append("shots: shots overlap or go back in time")
            total = times[-1][1]
            if not 45 <= total <= 75:
                probs.append(f"shots: {total} s in total, keep it 45-75 s")
            first_end = max((b for (a, b), s in zip(times, p.shots) if s.beat == "cold_open"), default=99)
            if first_end > 6:
                probs.append("shots: the cold open (the pain / receipt) is over by 0:05")
        for s in p.shots:
            n = len(s.callout.split())
            if not 1 <= n <= 10:
                probs.append(f"shot {s.start}: the on-screen callout has {n} words: 1-10 (rule 3, viewers are on mute)")
            if not s.screen_action.strip():
                probs.append(f"shot {s.start}: say what is on screen (rule 3)")
        s0 = p.shots[0]
        if INTRO.search(s0.callout) or INTRO.search(s0.voiceover):
            probs.append("shot 0:00: no greeting or 'in this video' (rule 4): open on the terminal, failing query, cost spike or diagram")
        if INTRO_SCREEN.search(s0.screen_action):
            probs.append("shot 0:00: no logo, title card or face cam (rule 4)")
    # checklist
    kinds = {c.kind for c in p.checklist}
    if missing := [k for k in ("command", "data", "display", "mask") if k not in kinds]:
        probs.append(f"checklist: add at least one {', '.join(missing)} item")
    if not any(re.search(r"1[2-5]\d\s*%", c.text) for c in p.checklist if c.kind == "display"):
        probs.append("checklist: a display item with the browser zoom (125%-150%)")
    # first comment
    fc = p.first_comment
    if not re.search(r"^\s*\|.*\|\s*$", fc, re.M) or not re.search(r"^\s*\|?\s*:?-{3,}:?\s*\|", fc, re.M):
        probs.append("first comment: a before/after benchmark table (markdown | table |)")
    if not LIMITS.search(fc):
        probs.append("first comment: a short summary of the edge cases / limitations (rule 5)")
    if "?" not in fc:
        probs.append("first comment: end with one genuine technical question for the subreddit")
    # no invented metrics: every number in what Reddit sees must be in the owner's input
    shown = " ".join([t.title for t in p.titles] + [f"{s.callout} {s.voiceover}" for s in p.shots] + [fc])
    shown = re.sub(r"\b\d{1,2}:\d{2}\b|16:9|r/\w+", " ", shown)
    new = sorted(n for n in _numbers(shown) - have if not (n.isdigit() and int(n) <= 10))
    if new:
        probs.append(f"metrics: {', '.join(new[:8])} {'is' if len(new) == 1 else 'are'} not in your notes: never invent or compute numbers")
    return probs


# ---------------------------------------------------------------- write, keep, list


def _dir(root: Path) -> Path:
    d = root / "runs_app" / DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def _file(root: Path, rid: str) -> Path:
    if not re.fullmatch(r"r\d{8}-\d{6}-[0-9a-f]{4}", rid or ""):
        raise RedditError("no such Reddit post")
    return _dir(root) / f"{rid}.json"


def load(rid: str, root: Path = ROOT) -> dict:
    f = _file(root, rid)
    if not f.is_file():
        raise RedditError("no such Reddit post")
    return json.loads(f.read_text(encoding="utf-8"))


def _save(rec: dict, root: Path) -> None:
    f = _file(root, rec["id"])
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(f)


def items(root: Path = ROOT) -> list[dict]:
    out = []
    for f in sorted(_dir(root).glob("r*.json"), reverse=True):
        try:
            r = json.loads(f.read_text(encoding="utf-8"))
        except ValueError:
            continue
        p = r.get("pack") or {}
        out.append({"id": r["id"], "created": r["created"], "status": p.get("status"), "ok": r.get("ok"),
                    "title": ((p.get("titles") or [{}])[0].get("title") or (r.get("form") or {}).get("problem_baseline") or "(no title yet)")[:120],
                    "subreddit": p.get("subreddit") or (r.get("form") or {}).get("target_subreddit", ""),
                    "drafts": len(r.get("drafts") or [])})  # fmt: skip
    return out


def write(cfg, form: dict, *, answers: list[dict] | None = None, rid: str | None = None, root: Path = ROOT,
          engine: str | None = None, complete: Callable = llm.complete) -> dict:  # fmt: skip
    """The owner's form (+ answers to earlier questions) -> a checked RedditPack, saved. The model only sees scrubbed text."""
    hide = hide_list(str(form.get("hide") or ""))
    scrub = Scrubber(hide)
    given = {k: scrub(str(form.get(k) or "").strip()) for k in FIELDS}
    qa = [{"question": scrub(str(a.get("question") or "")), "answer": scrub(str(a.get("answer") or "").strip())}
          for a in answers or [] if str(a.get("answer") or "").strip()]  # fmt: skip
    given["target_subreddit"] = given["target_subreddit"].strip().removeprefix("/").removeprefix("r/")
    if not any(given[k] for k in FIELDS if k not in ("domain", "target_subreddit")) and not qa:
        raise RedditError("write what happened first: the notes, or the baseline / failure / fix / metrics boxes")
    given["answers"] = "\n".join(f"Q: {a['question']}\nA: {a['answer']}" for a in qa)
    payload = {"domain": given["domain"], "target_subreddit": ("r/" + given["target_subreddit"]) if given["target_subreddit"] else "",
               **{k: given[k] for k in FIELDS[2:]}, "answers": qa}  # fmt: skip
    engine = engine or llm.engine_for(cfg, "reddit")
    text_in = json.dumps(payload, ensure_ascii=False, indent=1)
    run = lambda t: complete(PROMPT, t, RedditPack, engine=engine, config=cfg, variables={"reddit_rules": rules_text()})  # noqa: E731
    pack = run(text_in)
    probs = problems(pack, given, hide)
    repaired = False
    if probs:  # one repair call
        fix = (text_in + "\n\nYour last answer breaks these rules. Fix every one and answer again in full:\n- " + "\n- ".join(probs)
               + "\n\nYour last answer:\n" + pack.model_dump_json(indent=1))  # fmt: skip
        pack2 = run(fix)
        probs2 = problems(pack2, given, hide)
        if len(probs2) <= len(probs):
            pack, probs, repaired = pack2, probs2, True
    data = pack.model_dump()
    data["subreddit"] = data["subreddit"].strip().removeprefix("/").removeprefix("r/") or given["target_subreddit"]
    now = datetime.now(timezone.utc).isoformat()
    with _LOCK:
        old = load(rid, root) if rid else {}
        rec = {
            "id": old.get("id") or f"r{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}",
            "created": old.get("created") or now, "updated": now, "engine": engine,
            "form": {**{k: given[k] for k in FIELDS}, "hide": "\n".join(hide)}, "answers": qa,
            "scrubbed": scrub.summary(), "pack": data, "problems": probs, "repaired": repaired,
            "ok": pack.status == "ready" and not probs, "drafts": old.get("drafts", []),
        }  # fmt: skip
        _save(rec, root)
    return rec


def to_calendar(cfg, rid: str, title: str, media: list[dict], et: str, *, pz=None, root: Path = ROOT) -> dict:
    """The recorded video + one of the titles -> ONE Reddit draft in the calendar (never posted). The first comment is
    pasted by hand right after posting, as the owner's workflow says."""
    from pipeline import social

    rec = load(rid, root)
    if not rec.get("ok"):
        raise RedditError("this one still breaks the Reddit rules: write it again first")
    title = str(title or "").strip()
    probs = text_problems(title, "title")
    if re.search(r"#", title):
        probs.append("title: no hashtags")
    new = sorted(n for n in _numbers(title) - _numbers(json.dumps(rec["form"]) + json.dumps(rec.get("answers"))) if not (n.isdigit() and int(n) <= 10))
    if new:
        probs.append(f"title: {', '.join(new)} not in your notes")
    if probs:
        raise RedditError("; ".join(probs))
    sub = rec["pack"].get("subreddit") or rec["form"].get("target_subreddit")
    if not sub:
        raise RedditError("which subreddit? write it in the form and try again")
    got = social.compose(cfg, [{"platform": "reddit", "text": "", "title": title, "subreddits": [sub], "et": et}], media,
                         pz=pz, root=root, source=f"Reddit section: {title[:80]}")  # fmt: skip
    with _LOCK:
        rec = load(rid, root)
        rec.setdefault("drafts", []).append({"title": title, "subreddit": sub, **got["reddit"]})
        _save(rec, root)
    return rec
