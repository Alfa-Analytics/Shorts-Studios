"""One pydantic schema per stage input/output. Files under runs/<video_id>/."""

from pipeline.schemas.analysis import Analysis, AnalysisLLMOutput, DroppedMoment, EpisodeSummary, Moment, Pick
from pipeline.schemas.assets import Assets, ShortAssets, TimedSentence, TimedWord, WordTimings
from pipeline.schemas.common import Strict
from pipeline.schemas.compose import Compose, Composition
from pipeline.schemas.ingest import Chapter, IngestRequest, Meta, ProjectInfo
from pipeline.schemas.publish import Manifest, ManifestEntry
from pipeline.schemas.render import Render, RenderedShort
from pipeline.schemas.run import RunResult, StageRecord
from pipeline.schemas.script import HookIdea, Metaphor, Scene, Script, ScriptDraft, ScriptLint, Scripts, ScriptsLLMOutput, Subject, VerbatimQuote, VisualBeat
from pipeline.schemas.theme import Palette, TextureSpec, Theme, Typography
from pipeline.schemas.selection import SelectedShort, Selection
from pipeline.schemas.transcript import Segment, SourceInfo, Transcript, Word

__all__ = [
    "Analysis", "AnalysisLLMOutput", "Assets", "Chapter", "Compose", "Composition",
    "DroppedMoment", "IngestRequest", "Manifest", "ManifestEntry", "Meta", "Moment", "Pick",
    "Render", "RenderedShort", "RunResult", "Metaphor", "Palette", "Scene", "HookIdea", "Script", "ScriptDraft", "ScriptLint", "Subject", "TextureSpec", "Theme", "Typography", "Scripts", "ScriptsLLMOutput",
    "Segment", "SelectedShort", "Selection", "ShortAssets", "TimedSentence", "TimedWord", "WordTimings", "SourceInfo", "StageRecord",
    "Strict", "Transcript", "VerbatimQuote", "VisualBeat", "Word",
]
