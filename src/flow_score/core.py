"""The shared operation registry for both public transports."""

from __future__ import annotations

from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
import os
from pathlib import Path
from typing import Any, Callable, Literal

from pydantic import Field, ValidationError, model_validator
from pydantic_core import to_jsonable_python

from . import __version__, e2b
from .analysis import (
    Reference, analyze_prosody, analyze_recording, evaluate, export_prosody, grid_projection, prosody_config, seed_flow,
)
from .basalt import basalt_capabilities
from .gen2 import operations as gen2
from .gen2.document import SongRevision, revise_document
from .gen2.plan import RenderPlan, compile_plan
from .gen3 import operations as gen3
from .gen3.compiler_soulx import SoulXOptions as Gen3SoulXOptions
from .lyrics import (
    DictionaryOptions, LyricBackend, ModelSize, Quantization, ScoringBackend, analysis_for, bind_line, compare_rhyme, find_rhymes,
    model_download, model_selection, model_status, rank_candidates, search_lyrics, seed_melody, suggest_lyrics,
    validate_lyric_anchors,
)
from .revision import Alternative, Edit, LyricSpan, Policy, assess, compare_scores, revise, write
from .singing import SingingPlanRequest, SingingRenderRequest, plan_singing, render_singing, singing_capabilities
from .score import (
    Alignment, Clock, Data, FlowSlot, Id, Index, LyricLine, MelodyEvent, Score, Seconds,
    audio_asset, canonical_hash, next_score,
)


class Empty(Data):
    pass


class SchemaRequest(Data):
    command: str | None = None


class ScoreRequest(Data):
    score: Score


class NewRequest(Data):
    id: Id
    clock: Clock = Field(default_factory=Clock)
    beat_path: str | None = None
    lyrics: list[LyricLine] = Field(default_factory=list)
    flow: list[FlowSlot] = Field(default_factory=list)
    melody: list[MelodyEvent] = Field(default_factory=list)
    alignments: list[Alignment] = Field(default_factory=list)
    rhyme_profile: dict[str, Any] = Field(default_factory=dict)


class ClockRequest(ScoreRequest):
    clock: Clock
    beat_path: str | None = None


class AnalyzeRequest(ScoreRequest):
    audio_path: str
    take_id: Id = "take-1"
    recording_zero_sec: float = 0
    analysis_parameters: dict | None = None
    include_pitch: bool = False


class ProsodyConfigRequest(Data):
    bpm: float = Field(gt=0)
    beat_zero_seconds: float = 0.0
    grid: str = "auto"
    profile: str = "default"
    vocal_gate: Literal["none", "pyin"] = "none"
    pyin_min_probability: float = Field(default=0.30, ge=0, le=1)


class AnalyzeProsodyRequest(ProsodyConfigRequest):
    audio_path: str = Field(min_length=1)
    output_path: str | None = None


class ExportProsodyRequest(ScoreRequest):
    take_id: Id
    output_path: str | None = None
    allow_placeholder_grid: bool = False


class GridRequest(ScoreRequest):
    subdivisions: int = Field(ge=1)
    take_id: Id | None = None


class SeedFlowRequest(ScoreRequest):
    take_id: Id
    event_ids: list[Id] | None = None
    include_melody: bool = False


class SeedMelodyRequest(ScoreRequest):
    melody_ids: list[Id] | None = None


class AlignRequest(ScoreRequest):
    line_id: Id
    slot_ids: list[Id]
    syllable_indices: list[Index] | None = None


class CheckRequest(ScoreRequest):
    rhyme_targets: dict[Id, str] | None = None
    policy: Policy | None = None
    baseline: Score | None = None


class CompareRequest(Data):
    before: Score
    after: Score


class ReviseRequest(ScoreRequest):
    alternatives: list[Alternative] = Field(min_length=1)
    policy: Policy | None = None


class ModelOptions(Data):
    model: ModelSize | None = None
    quantization: Quantization | None = None


class ModelDownloadRequest(ModelOptions):
    cache_only: bool = False
    cache_dir: str | None = Field(default=None, min_length=1)


class WriteRequest(ScoreRequest, ModelOptions):
    span: LyricSpan
    source: Literal["provided", "dictionary", "qwen"] = "provided"
    texts: list[str] | None = None
    target: str | None = None
    intent: str = ""
    limit: int = Field(default=8, ge=1, le=100)
    rhyme_strength: float | None = Field(default=None, ge=0)
    target_syllables: int | None = Field(default=None, ge=1)
    use_model_for_ranking: bool | None = None
    scoring_backend: LyricBackend = "auto"
    policy: Policy | None = None
    companion_edits: list[Edit] | None = None
    dictionary_options: DictionaryOptions | None = None


class RhymeProfileRequest(Data):
    profile: dict | None = None
    profile_path: str | None = Field(default=None, min_length=1)


class CompareRhymeRequest(RhymeProfileRequest):
    candidate: str = Field(min_length=1)
    target: str = Field(min_length=1)


class FindRhymesRequest(DictionaryOptions, RhymeProfileRequest):
    target: str = Field(min_length=1)
    limit: int = Field(default=20, ge=1, le=100, strict=True)


class RhymeContextRequest(ModelOptions, RhymeProfileRequest):
    target: str = Field(min_length=1)
    left: str = ""
    right: str = ""
    intent: str = ""
    strength: float = Field(default=2.0, ge=0)
    target_syllables: int | None = Field(default=None, ge=1, strict=True)

    @model_validator(mode="after")
    def target_is_set(self) -> RhymeContextRequest:
        if not self.target.strip():
            raise ValueError("Rhyme target must be nonempty")
        return self


class RankCandidatesRequest(RhymeContextRequest):
    candidates: list[str] = Field(min_length=1, max_length=32)
    use_model: bool = True
    model_scores: list[float] | None = None
    scoring_backend: ScoringBackend = "auto"


class SuggestLyricsRequest(RhymeContextRequest):
    count: int = Field(default=8, ge=1, le=12, strict=True)


class SearchLyricsRequest(ModelOptions, RhymeProfileRequest):
    target: str = Field(min_length=1)
    left: str = ""
    intent: str = ""
    beam_width: int = Field(default=20, ge=1, le=64, strict=True)
    branch_top_k: int = Field(default=20, ge=1, le=100, strict=True)
    max_new_tokens: int = Field(default=12, ge=1, le=48, strict=True)
    min_new_tokens: int = Field(default=2, ge=1, le=48, strict=True)
    strength: float = Field(default=2.0, ge=0)
    length_normalization: float = Field(default=0.0, ge=0, le=1)
    limit: int = Field(default=10, ge=1, le=100, strict=True)
    microbatch_size: int = Field(default=1, ge=1, le=8, strict=True)

    @model_validator(mode="after")
    def token_budget(self) -> SearchLyricsRequest:
        if not self.target.strip():
            raise ValueError("Rhyme target must be nonempty")
        if self.min_new_tokens > self.max_new_tokens:
            raise ValueError("min_new_tokens must not exceed max_new_tokens")
        return self


class PreviewRequest(ScoreRequest):
    unbound: Literal["hum", "skip", "error"] = "hum"


class RenderRequest(PreviewRequest):
    output_path: str
    backend: str = "formant"
    sample_rate: int | None = Field(default=None, ge=8000, le=192000)


class DiffSingerRequest(PreviewRequest):
    phone_map: dict[str, str]
    f0_timestep: float = Field(default=0.01, ge=0.001, le=0.050)
    silence_phone: str = "SP"


class EvaluateRequest(ScoreRequest):
    take_id: Id
    references: list[Reference] = Field(min_length=1)
    window_start_sec: Seconds
    window_end_sec: Seconds
    tolerance_ms: float = Field(gt=0)
    anchor: Literal["manual_syllable_onset", "manual_vowel_onset", "manual_acoustic_peak", "manual_note_onset"]
    reference_source: str


def _clock(clock: Clock, beat_path: str | None) -> Clock:
    if beat_path is None:
        return clock
    if clock.beat is not None:
        raise ValueError("Specify either clock.beat or beat_path")
    return Clock.model_validate(clock.model_dump() | {"beat": audio_asset(beat_path)})


def _result(score: Score) -> dict:
    return {"score": score, "score_sha256": canonical_hash(score)}


def new(id: Id, clock: Clock, beat_path: str | None, lyrics: list[LyricLine], flow: list[FlowSlot],
        melody: list[MelodyEvent], alignments: list[Alignment], rhyme_profile: dict) -> dict:
    score = Score(id=id, clock=_clock(clock, beat_path), lyrics=lyrics, flow=flow, melody=melody,
                  alignments=alignments, rhyme_profile=rhyme_profile)
    return validate(score)


def validate(score: Score) -> dict:
    validate_lyric_anchors(score, analysis_for(score))
    return _result(score)


def set_clock(score: Score, clock: Clock, beat_path: str | None) -> dict:
    updated = _clock(clock, beat_path)
    return _result(score if updated == score.clock else next_score(score, clock=updated))


def render_wav(**request: Any) -> dict:
    from .preview import render

    return render(**request)


def export_diffsinger(**request: Any) -> dict:
    from .preview import diffsinger_input

    return diffsinger_input(**request)


def capabilities() -> dict:
    dependencies = {}
    for name in ("mumble-rhyme", "freestyle-prosody-extractor", "librosa", "torch", "mcp"):
        try:
            dependencies[name] = version(name)
        except PackageNotFoundError:
            dependencies[name] = None
    executable = os.getenv("FLOW_SCORE_MUMBLE_EXECUTABLE")
    model, quantization = model_selection()
    return {"version": __version__, "score_schema_version": "1.0", "song_revision_schema_version": "2.0",
            "dependencies": dependencies,
            "project_schema_version": "3.0", "project_format": ".flow.sqlite",
            "default_song_entry": "gen3-new", "import_song": "gen3-import",
            "operations": list(OPERATIONS), "preview_entry_point_group": "flow_score.preview",
            "default_preview_backend": "formant", "dictionary_language": "English with ARPAbet overrides",
            "singing": singing_capabilities(),
            "gen3_render_modes": {"formant": ["score", "performance"], "soulx-singer": ["score"]},
            "gen3_soulx_defaults": Gen3SoulXOptions().model_dump(mode="json"),
            "gen2_render_modes": {"formant": ["score", "performance"], "soulx-singer": ["score"]},
            "lyrics_scoring": e2b.capabilities(),
            "basalt_scoring": basalt_capabilities(),
            "local_model": {"model_size": model, "quantization": quantization,
                            "rhyme_conditioned_route": "configured_mumble_cli" if executable else "in_process",
                            "configured_executable_exists": Path(executable).is_file() if executable else None},
            "clock": "seconds from beat-file sample zero where a beat is attached"}


def schema(command: str | None) -> dict:
    if command is None:
        return {"score": Score.model_json_schema(), "song_revision": SongRevision.model_json_schema(),
                "render_plan": RenderPlan.model_json_schema(), "operations": list(OPERATIONS)}
    if command not in OPERATIONS:
        raise ValueError(f"Unknown command {command}")
    return {"command": command, "request": OPERATIONS[command].request.model_json_schema()}


@dataclass(frozen=True)
class Operation:
    request: type[Data]
    handler: Callable[..., dict]
    description: str


OPERATIONS = {
    "capabilities": Operation(Empty, capabilities, "Inspect installed dependencies and available tools."),
    "schema": Operation(SchemaRequest, schema, "Get the Score JSON Schema or a specific operation's request schema."),
    "new": Operation(NewRequest, new, "Create a Score with any combination of text, melody, Flow, or a local beat."),
    "validate": Operation(ScoreRequest, validate, "Validate and normalize Score JSON and check its lyric references."),
    "set-clock": Operation(ClockRequest, set_clock, "Set session tempo, downbeat, duration or beat reference."),
    "analyze": Operation(AnalyzeRequest, analyze_recording, "Attach WAV analysis as observation evidence."),
    "prosody-config": Operation(ProsodyConfigRequest, prosody_config, "Validate and return the extractor's effective configuration."),
    "analyze-prosody": Operation(AnalyzeProsodyRequest, analyze_prosody, "Analyze a local WAV directly into native prosody JSON."),
    "export-prosody": Operation(ExportProsodyRequest, export_prosody, "Read or write the complete native extractor document."),
    "grid": Operation(GridRequest, grid_projection, "Interpret timing on a grid without changing the underlying times."),
    "seed-flow": Operation(SeedFlowRequest, seed_flow, "Adopt selected recording observations as editable Flow targets."),
    "seed-melody": Operation(SeedMelodyRequest, seed_melody, "Copy selected melody intervals into Flow and link their pitch."),
    "align": Operation(AlignRequest, bind_line, "Bind caller-ordered Flow slots to a line or explicit lyric syllables."),
    "check": Operation(CheckRequest, assess, "Inspect stress, vowels, consonants, rhymes and named constraints."),
    "compare": Operation(CompareRequest, compare_scores, "Show changed tracks, entities and fields between two scores."),
    "revise": Operation(ReviseRequest, revise, "Evaluate independent caller-edited score alternatives under explicit rules."),
    "write": Operation(WriteRequest, write, "Evaluate supplied, dictionary or local Qwen lyric alternatives in a span."),
    "compare-rhyme": Operation(CompareRhymeRequest, compare_rhyme, "Explain rhyme directly between two words or phrases."),
    "find-rhymes": Operation(FindRhymesRequest, find_rhymes, "Search CMUdict with rhyme, frequency, and grouping controls."),
    "search-lyrics": Operation(SearchLyricsRequest, search_lyrics, "Search real token paths with separate raw language and rhyme scores."),
    "rank-candidates": Operation(RankCandidatesRequest, rank_candidates, "Rank lyrics with native rhyme and meter. Auto uses the configured English rap scorer. Use model_scores or use_model=false to skip inference."),
    "suggest-lyrics": Operation(SuggestLyricsRequest, suggest_lyrics, "Generate and rank standalone lyric suggestions with their native proposal record."),
    "model-status": Operation(ModelOptions, model_status, "Read the selected Mumble Rhyme runtime and pinned model status."),
    "model-download": Operation(ModelDownloadRequest, model_download, "Resolve or download the pinned snapshot, optionally using cached files only."),
    "render": Operation(RenderRequest, render_wav, "Write and measure a beat-aligned dry preview WAV."),
    "singing-plan": Operation(SingingPlanRequest, plan_singing, "Compile selected aligned melody events into a monophonic MIDI note score."),
    "singing-render": Operation(SingingRenderRequest, render_singing, "Sing an English MIDI note score with local SoulX-Singer and write a sample-zero dry WAV."),
    "diffsinger-input": Operation(DiffSingerRequest, export_diffsinger, "Compile acoustic .ds segment data for DiffSinger."),
    "evaluate": Operation(EvaluateRequest, evaluate, "Measure observation timing against independent reference annotations."),
    "gen2-new": Operation(gen2.NewRequest, gen2.new_document, "Create a Gen 2 song with independent lyrics, Flow and notes."),
    "gen2-analyze": Operation(gen2.AnalyzeRequest, gen2.analyze_take, "Analyze a local recording into a separate Gen 2 observation attachment."),
    "gen2-adopt": Operation(gen2.AdoptRequest, gen2.adopt_take, "Adopt selected recording candidates into a new Gen 2 song revision."),
    "gen2-revise": Operation(gen2.RevisionRequest, revise_document, "Evaluate local edits with stable syllable IDs against a pinned song revision."),
    "gen2-plan": Operation(gen2.PlanRequest, compile_plan, "Compile a song revision in explicit score or performance mode."),
    "gen2-render": Operation(gen2.RenderRequest, gen2.render, "Render a plan-bound dry WAV using formant or score-mode SoulX-Singer."),
    "gen2-handoff": Operation(gen2.HandoffRequest, gen2.handoff, "Verify render identity and compute beat-aligned DAW placement."),
    **gen3.operations(Operation),
}


def execute(command: str, request: dict | Data) -> dict:
    operation = OPERATIONS[command]
    try:
        data = operation.request.model_validate(request)
        result = operation.handler(**{name: getattr(data, name) for name in operation.request.model_fields})
        return {"ok": True, "result": to_jsonable_python(result)}
    except ValidationError as exc:
        return {"ok": False, "error": {"code": "invalid_data", "details": [
            {"location": list(item["loc"]), "code": item["type"], "message": item["msg"]}
            for item in exc.errors(include_url=False, include_input=False, include_context=False)
        ]}}
    except (TypeError, ValueError) as exc:
        return {"ok": False, "error": {"code": "invalid_request", "message": str(exc)}}
    except (ImportError, OSError, RuntimeError) as exc:
        return {"ok": False, "error": {"code": "operation_failed", "message": str(exc)}}
