"""The pronunciation check (OWNER 2026-12-09): cases are the raw letters wav2vec2 heard in real voiceovers."""

from types import SimpleNamespace as W

import pytest

from pipeline import pronounce as P


@pytest.mark.parametrize("said, heard", [
    ("you", "HE TURNED DO"),                       # the car alarm: "He turned down the alarm"
    ("Sonnet", "CLAUD SONA FOR AN"),               # "Claude Sonnet 4" said "Sona for"
    ("Sonnet", "CLAUD SANA FOUR"),
    ("3.5 times", "UP THREE POINT FIVE DOCKS SIX"),  # "went up 3.5x" said "docks"
])  # fmt: skip
def test_a_word_said_wrong_scores_low(said, heard):
    assert P.score(said, heard) < P.LOW


@pytest.mark.parametrize("said, heard", [
    ("you", "IT YOU DON T"), ("Sonnet", "CLAUD SONNET FOUR"), ("3.5 times", "UP THREE POINT FIVE TIMES SIX"),
    ("KARR", "D CAR A"),                 # a brand said "car"
    ("Vapi", "OW VAPPY AN"), ("Apify", "IT APPIFHIE SCRAPES"), ("ElevenLabs", "D ELEVEN LABS D"),
    ("CRM", "ADD A SEE OUR EM WEB"),     # letters
    ("Kevin", "TOLD CEVENOLEIRY"),       # the model writes a K sound as C
    ("340", "CLEO S THREE FORTY IS"), ("108", "AFTER ONE HUNDRED AND EIGHT"), ("1987", "IN NINETEEN EIGHTY SEVEN"),
    ("N eight N", "AN EIGHT N RUNS"), ("Cal dot com", "DIALS CALDOT CAM BOOKS"),
    ("labelled", "EMAILS LABEL BUILLING"),  # the -ed melts into the next word
    ("waking", "T EIGHTEEN WAKING HOURS"),  # "g h" across two words is no silent GH
])  # fmt: skip
def test_a_word_said_right_passes(said, heard):
    assert P.score(said, heard) >= P.UNSURE


def test_words_with_no_consonant_are_not_judged():
    assert P.score("a", "ZZZ") is None and P.score("AI", "QQ") is None and P.score("I", "") is None


def test_check_looks_between_the_neighbours_and_keeps_money_in_context():
    say = lambda t: t.replace("$5.81", "5 dollars and 81 cents")  # noqa: E731  (what spoken_form does to the word alone)
    words = [W(word="A", start=0.0, end=0.1, matched=True), W(word="$5.81", start=0.2, end=0.6, matched=True),
             W(word="million", start=0.7, end=1.0, matched=True), W(word="goal", start=1.1, end=1.3, matched=True)]
    letters = "A|FIVE|POINT|EIGHT|ONE|MILLION|DOLLARS|GOAL"
    ctc = [[round(0.02 + i * 1.28 / len(letters), 3), c] for i, c in enumerate(letters)]
    assert P.spoken_words(words, say)[1:3] == ["5.81", "million dollars"]
    assert P.check(words, ctc, say) == []
    bad = [[t, c] for t, c in ctc if t < 0.5] + [[0.6, "X"]]  # nothing after "five"
    assert [b["word"] for b in P.check(words, bad, say)] == ["million", "goal"]


def test_an_unheard_word_is_held_to_a_higher_bar():
    w = [W(word="labels", start=0.0, end=0.5, matched=False)]
    heard = [[0.1, c] for c in "LABEL"]  # 3 of its 4 sounds: 0.75
    assert P.check(w, heard, lambda t: t)[0]["score"] == 0.75  # the transcriber did not hear it either: flagged
    w[0].matched = True
    assert P.check(w, heard, lambda t: t) == []  # the transcriber heard it: a last letter melting away is fine


# OWNER 2026-12-24: the heteronym watch list (words the letter-based check can't catch, e.g. "live" the adjective vs verb).
def test_watch_flags_heteronyms_not_pinned_in_say_as():
    words = "WebRTC sends live video; first read the files, which can lead to errors".split()
    watch = ["live", "read", "lead", "tear"]
    # nothing pinned -> every watch word present is flagged, once, in script order and spelling
    assert P.watch(words, {}, watch) == ["live", "read", "lead"]
    # "live" pinned in say_as (voice forced) -> only the others are flagged
    assert P.watch(words, {"live": "lyve"}, watch) == ["read", "lead"]


def test_watch_is_case_insensitive_and_whole_word():
    words = ["Live", "lives", "delivery", "alive", "Read"]  # only whole-word "Live" and "Read" count
    assert P.watch(words, {}, ["live", "read"]) == ["Live", "Read"]
    assert P.watch(words, {"LIVE": "lyve"}, ["live", "read"]) == ["Read"]  # say_as match ignores case


def test_watch_empty_list_or_no_hits():
    assert P.watch(["hello", "world"], {}, []) == []
    assert P.watch(["hello", "world"], {}, ["live"]) == []
    assert P.watch([], {}, ["live"]) == []
