"""Does the voice SAY each word of the script? (OWNER 2026-12-09: "from upcoming videos you have to check the voice if
it's pronouncing things right".)

The voice step's transcriber (Whisper) has a language model: it "hears" the word it expects, so a word said wrong is
often written down right. wav2vec2 (the aligner in workers/asr) has no dictionary: its raw letter stream (greedy CTC,
`ctc` in asr.json, [[time, letter], ...]) is what the audio really sounds like ("SANE FOR" for "Sonnet 4", "HE" for
"You", "DOCKS" for "times"). Each script word is compared with the letters heard in its own time slice, by a rough
sound skeleton (consonants, with letters that sound alike merged), so names spelled oddly still pass ("KARR" = "CAR",
"Vapi" = "VAPPY", "CRM" = "SEE AR EM").
"""

from __future__ import annotations

import re

ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
LETTER = {"A": "ei", "B": "bee", "C": "see", "D": "dee", "E": "ee", "F": "ef", "G": "jee", "H": "aitch", "I": "ai", "J": "jay",
          "K": "kay", "L": "el", "M": "em", "N": "en", "O": "oh", "P": "pee", "Q": "cue", "R": "ar", "S": "es", "T": "tee",
          "U": "you", "V": "vee", "W": "double you", "X": "ex", "Y": "wai", "Z": "zee"}  # fmt: skip
PAD_S = 0.08  # the slice is widened a little (word times are approximate)


def say_int(n: int) -> str:
    if n < 20:
        return ONES[n]
    if n < 100:
        return TENS[n // 10] + ("" if n % 10 == 0 else " " + ONES[n % 10])
    if n < 1000:
        return ONES[n // 100] + " hundred" + ("" if n % 100 == 0 else " " + say_int(n % 100))
    for size, name in ((10**9, "billion"), (10**6, "million"), (1000, "thousand")):
        if n >= size:
            return say_int(n // size) + " " + name + ("" if n % size == 0 else " " + say_int(n % size))
    return str(n)


def _number(tok: str) -> list[str]:
    """Ways a written number is said: 1987 -> nineteen eighty seven / one thousand ..., 3.5 -> three point five."""
    whole, _, frac = tok.replace(",", "").partition(".")
    if not whole.isdigit():
        return [tok]
    n = int(whole)
    tail = (" point " + " ".join(ONES[int(d)] for d in frac)) if frac.isdigit() else ""
    out = [say_int(n) + tail]
    if not frac and 1100 <= n <= 2099:
        out.append(f"{say_int(n // 100)} {say_int(n % 100) if n % 100 >= 10 else 'oh ' + ONES[n % 100]}")
    if not frac and n >= 100 and n % 100:
        out.append(say_int(n).replace(" hundred ", " hundred and "))
        if n < 1000:  # 340 -> "three forty"
            out.append(f"{ONES[n // 100]} {say_int(n % 100)}")
    return out


def variants(spoken: str) -> list[str]:
    """How a (spoken-form) word may sound: numbers in words, short all-capital words as letters ("CRM") or a word."""
    alts = [""]
    for tok in re.findall(r"[A-Za-z]+|\d[\d,]*(?:\.\d+)?|%|&|\+", spoken.replace("'", "").replace("’", "")):
        if tok[0].isdigit():
            opts = _number(tok)
        elif tok == "%":
            opts = ["percent"]
        elif tok == "&":
            opts = ["and"]
        elif tok == "+":
            opts = ["plus"]
        elif (tok.isupper() and len(tok) <= 5) or len(tok) == 1:  # "CRM", "AI", "p" of "p.m.": letters or a word
            opts = [" ".join(LETTER[c] for c in tok.upper()), tok.lower()]
        elif tok.lower().endswith("ed") and len(tok) > 4:  # "labelled billing": the -ed melts into the next word
            opts = [tok, tok[:-2]]
        else:
            opts = [tok]
        alts = [f"{a} {o}".strip() for a in alts for o in opts][:16]
    return alts


_SAME = str.maketrans({"D": "T", "B": "P", "G": "K", "C": "K", "Q": "K", "V": "F", "Z": "S", "J": "K"})


def skeleton(text: str) -> str:
    """Rough sound skeleton, word by word: consonants only, sound-alike letters merged (D=T, B=P, G=C=K=Q, V=F, Z=S,
    TH=F: the model mixes them), doubles collapsed. A first Y is kept (it tells "you" from "he"); H and W are dropped
    (often lost), so are silent GH and K before N."""
    return "".join(_skel_word(w) for w in re.split(r"[^A-Za-z]+", text.upper()) if w)


def _skel_word(t: str) -> str:
    t = t.replace("PH", "F").replace("TH", "F").replace("GH", "").replace("CK", "K").replace("X", "KS")
    t = re.sub(r"^KN", "N", t)
    t = t[:1] + t[1:].replace("Y", "")  # Y is a consonant only at the start ("you"); "Apify", "say": a vowel
    t = re.sub(r"[AEIOUHW]", "", t).translate(_SAME)
    return re.sub(r"(.)\1+", r"\1", t)


def _lcs(a: str, b: str) -> int:
    prev = [0] * (len(b) + 1)
    for x in a:
        cur = [0]
        for j, y in enumerate(b):
            cur.append(prev[j] + 1 if x == y else max(prev[j + 1], cur[j]))
        prev = cur
    return prev[-1]


def score(spoken: str, heard: str) -> float | None:
    """How well the letters heard contain the word: for each way of saying it, the WORST of its parts ("three point five
    times": each of the four must be there), and the best of the ways. 0-1; None = nothing to judge (no consonant)."""
    hk = skeleton(heard)
    best = None
    for alt in variants(spoken):
        parts = [k for k in (skeleton(t) for t in alt.split()) if k]
        if not parts:  # a way of saying it with no consonant at all ("a", "AI" as "A I"): it cannot be judged
            return None
        s = min(_lcs(k, hk) / len(k) for k in parts)
        best = s if best is None else max(best, s)
    return best


SCALE = {"thousand", "million", "billion", "trillion"}
LOW = 0.7  # below this the word was not said right, whatever the transcriber wrote (tuned 2026-12-09 on 27 voices:
           # real slips scored 0-0.67, a final letter melting into the next word 0.75+)
UNSURE = 0.8  # below this AND the transcriber did not hear the word either


def spoken_words(words: list, say) -> list[str]:
    """How the voice was told to say each script word (say = tts.spoken_form for one piece of text), in context:
    "$5.81 million" is said "5.81 million dollars", so "$5.81" -> "5.81" and "million" -> "million dollars"."""
    out = []
    for i, w in enumerate(words):
        nxt = re.sub(r"\W", "", words[i + 1].word).lower() if i + 1 < len(words) else ""
        prv = re.sub(r"\W", "", words[i - 1].word) if i else ""
        if w.word.startswith("$") and nxt in SCALE:
            out.append(w.word.lstrip("$"))
        elif re.sub(r"\W", "", w.word).lower() in SCALE and i and words[i - 1].word.startswith("$") and prv:
            out.append(say(w.word) + " dollars")
        else:
            out.append(say(w.word))
    return out


def heard_in(ctc: list, t0: float, t1: float) -> str:
    return "".join(c for t, c in ctc if t0 <= t <= t1).replace("|", " ").strip()


def check(words: list, ctc: list, say) -> list[dict]:
    """words: the script's words with .word/.start/.end/.matched (WordTimings.words); ctc: the raw letters heard
    (asr.json "ctc"); say: tts.spoken_form for this config. Returns the words the voice did not say right:
    [{"i", "word", "start", "heard", "score"}]. A word is looked for between the end of the word before it and the
    end of the word after it (word times are approximate, a spoken form can be several words, and a letter may land in
    the neighbour's slice); extra letters from the neighbours do not count against a word."""
    out = []
    if not ctc or not words:
        return out
    spoken = spoken_words(words, say)
    for i, w in enumerate(words):
        lo = min(w.start, words[i - 1].start if i else w.start) - PAD_S
        hi = max(w.end, words[i + 1].end if i + 1 < len(words) else w.end) + PAD_S
        heard = heard_in(ctc, lo, hi)
        s = score(spoken[i], heard)
        if s is None:
            continue
        if s < LOW or (not getattr(w, "matched", True) and s < UNSURE):
            out.append({"i": i, "word": w.word, "start": round(w.start, 2), "heard": heard, "score": round(s, 2)})
    return out


def watch(words: list[str], say_as: dict | None, watch_words) -> list[str]:
    """Heteronyms to confirm by ear (OWNER 2026-12-24: "add a check in the pipeline for such errors"). A word like
    "live" is spelled the same whether it is said /laɪv/ (live video) or /lɪv/ (the verb), so check() above — which
    compares the LETTERS heard — can never tell them apart. So any voice.watch_words word present in the script is
    returned to be listened to, UNLESS it is already pinned in voice.say_as (then the voice is forced and we trust it).
    Whole word, case-insensitive; returns each once, in the first spelling the script used."""
    want = {w.lower() for w in (watch_words or [])}
    if not want:
        return []
    pinned = {k.lower() for k in (say_as or {})}
    out: dict[str, str] = {}
    for w in words:
        key = re.sub(r"[^a-z]", "", str(w).lower())
        if key in want and key not in pinned and key not in out:
            out[key] = w
    return list(out.values())
