"""Stage 03: transcript.json -> analysis.json."""

from __future__ import annotations

from pydantic import Field

from pipeline.schemas.common import Strict
from pipeline.schemas.transcript import SourceInfo


class Moment(Strict):
    id: str = Field(description="Short stable id, e.g. m01")
    start: float = Field(description="Start time in seconds from episode start")
    end: float = Field(description="End time in seconds from episode start")
    speaker: str
    topic: str
    claim: str
    why_it_matters: str
    quote_verbatim: str = Field(description="Exact words copied from the transcript in [start, end]")
    hook_potential: int = Field(ge=1, le=10)
    emotional_intensity: int = Field(ge=1, le=10)
    standalone: bool = Field(description="Makes sense without the rest of the episode")
    angle: str = Field(description="counterintuitive | story | how-to | myth-bust | ...")
    connects_to: list[str] = Field(default=[], description="ids of moments this sets up or pays off")


class Pick(Strict):
    moment_id: str
    angle: str
    reason: str = Field(description="Why this beat the other candidates")
    pitch: str = Field(default="", description="For the owner, max 30 words: what this short will tell and the takeaway it ends on")


class Topic(Strict):
    """One part of the episode, in order (the app groups the moments under these)."""

    name: str = Field(description="2-5 words, specific, e.g. 'Steve Jobs on focus'")
    about: str = Field(description="1-2 plain sentences: what is said in this part, attributed when it is an opinion")
    start: float = Field(description="Seconds: start of the first transcript line of this part")
    end: float = Field(description="Seconds: start of the first line of the next part (the episode's end for the last)")


class EpisodeSummary(Strict):
    """What the whole episode is about, for the owner (the app shows it before a short is made)."""

    about: str = Field(description="3-4 plain sentences: what this episode is about, who talks, the main thread, and where it goes")
    people: list[str] = Field(default=[], description="Who speaks, each 'NAME or role: what they bring', e.g. 'Host: interviewer'")
    main_points: list[str] = Field(description="4-7 of the episode's main points, one sentence each, in the order they come up")
    tone: str = Field(description="A few words on the tone, e.g. 'calm expert analysis', 'heated debate'")
    caution: str | None = Field(default=None, description="One sentence when claims in it are contested or one-sided; else null")
    topics: list[Topic] = Field(default=[], description="Every topic of the episode, in order, together covering all of it")


class AnalysisLLMOutput(Strict):
    """What the analyze prompt asks Claude to return (03 + 04 in one call)."""

    summary: EpisodeSummary
    moments: list[Moment]
    selection: list[Pick]


class DroppedMoment(Strict):
    moment: Moment
    reason: str


class Analysis(Strict):
    source: SourceInfo
    moments: list[Moment]
    dropped: list[DroppedMoment] = []
    selection: list[Pick] | None = None  # present when the engine did 03+04 together
    summary: EpisodeSummary | None = None  # the whole episode in brief (the app's analysis screen)
    contexts: dict[str, str] = {}  # moment id -> transcript.txt lines around it (for stage 05)
    excluded_chapters: list[str] = []
    backend: str
