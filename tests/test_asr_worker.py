"""workers/asr/transcribe.py: how written numbers are spelled for the word aligner (no GPU, no model)."""

import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("asr_transcribe", Path(__file__).parents[1] / "workers" / "asr" / "transcribe.py")
asr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(asr)


def test_numbers_are_spelled_for_the_aligner():
    said = {w: " ".join(asr.spoken(w).split()) for w in ["20%", "$5", "1987", "1900", "2000", "2005", "2.5", "1,250,000", "55", "$40k", "43,"]}
    assert said == {
        "20%": "twenty percent", "$5": "five dollars", "1987": "nineteen eighty seven", "1900": "nineteen hundred",
        "2000": "two thousand", "2005": "two thousand five", "2.5": "two point five",
        "1,250,000": "one million two hundred fifty thousand", "55": "fifty five", "$40k": "forty thousand dollars", "43,": "forty three ,",
    }  # fmt: skip
    assert asr.letters("O'Leary's,") == "O'LEARY'S" and asr.letters("20%.") == "TWENTYPERCENT"
