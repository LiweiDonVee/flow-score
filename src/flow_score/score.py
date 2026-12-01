"""Persistent, independently editable score tracks and analysis evidence."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator

Id = Annotated[str, Field(min_length=1, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")]
Unit = Annotated[float, Field(ge=0, le=1)]
Seconds = Annotated[float, Field(ge=0)]
Duration = Annotated[float, Field(gt=0)]
Hertz = Annotated[float, Field(gt=0)]
Index = Annotated[int, Field(ge=0)]
Sha256 = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Track = Literal["lyrics", "flow", "melody", "alignments"]
TRACKS = ("lyrics", "flow", "melody", "alignments")
Version = Literal["1.0"]


class Data(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class AudioAsset(Data):
    path: str = Field(min_length=1)
    sha256: Sha256
    sample_rate_hz: int = Field(gt=0)
    frames: int = Field(gt=0)
    channels: int = Field(gt=0)

    @property
    def duration(self) -> float:
        return self.frames / self.sample_rate_hz


class Clock(Data):
    bpm: float | None = Field(default=None, gt=0, description="Quarter notes per minute.")
    downbeat_sec: float | None = Field(default=None, description="Score time of the reference downbeat.")
    meter_numerator: int = Field(default=4, gt=0)
    meter_denominator: Literal[1, 2, 4, 8, 16, 32] = 4
    duration_sec: Duration | None = None
    beat: AudioAsset | None = None

    @model_validator(mode="after")
    def validate_beat_duration(self) -> Clock:
        if self.beat and self.duration_sec is not None:
            if abs(self.beat.duration - self.duration_sec) > 0.5 / self.beat.sample_rate_hz:
                raise ValueError("duration_sec must match the attached beat's sample length")
        return self

    @property
    def end(self) -> float | None:
        return self.beat.duration if self.beat else self.duration_sec


class LyricLine(Data):
    id: Id
    text: str
    readings: dict[Index, Index] = Field(
        default_factory=dict, description="Selected pronunciation index by zero-based word index."
    )


class FlowSlot(Data):
    id: Id
    start_sec: Seconds
    duration_sec: Duration | None = None
    accent: Literal["strong", "weak"] | None = None
    gain: Unit | None = None
    vowel_fraction: float | None = Field(default=None, gt=0, le=1)
    tags: list[str] = Field(default_factory=list)
    source_event_id: Id | None = None


class PitchPoint(Data):
    offset_sec: Seconds
    hz: Hertz


class MelodyEvent(Data):
    id: Id
    start_sec: Seconds
    duration_sec: Duration
    pitch: list[PitchPoint] = Field(min_length=1)

    @model_validator(mode="after")
    def pitch_domain(self) -> MelodyEvent:
        offsets = [point.offset_sec for point in self.pitch]
        if offsets[0] != 0 or offsets != sorted(set(offsets)) or offsets[-1] > self.duration_sec:
            raise ValueError("Pitch offsets must start at 0, increase strictly, and end within the event")
        return self


class LyricAnchor(Data):
    line_id: Id
    syllable_index: Index


class Alignment(Data):
    slot_id: Id
    lyric: LyricAnchor | None = None
    melody_ids: list[Id] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_melody(self) -> Alignment:
        if len(set(self.melody_ids)) != len(self.melody_ids):
            raise ValueError("Alignment melody_ids must be unique")
        if not self.lyric and not self.melody_ids:
            raise ValueError("An alignment needs a lyric or a melody reference")
        return self


class ObservedSyllable(Data):
    id: Id
    phrase_id: Id
    peak_sec: Seconds
    offset_sec: Seconds | None = None
    prominence: str
    confidence: str
    flags: list[str]


class ObservedPitch(Data):
    time_sec: Seconds
    hz: Hertz | None
    voiced_probability: Unit | None


class NativeProsody(Data):
    grid_basis: Literal["score_clock", "internal_placeholder"]
    document: dict[str, Any]


class Observation(Data):
    id: Id
    audio: AudioAsset
    recording_zero_sec: float
    tool: dict[str, Any]
    diagnostics: dict[str, Any]
    warnings: list[str]
    grid: dict[str, Any] | None = None
    events: list[ObservedSyllable]
    pitch: list[ObservedPitch] | None = None
    native_prosody: NativeProsody | None = None

    @model_serializer(mode="wrap")
    def serialize_take(self, handler):
        values = handler(self)
        # Keep the serialized representation and canonical hash of older takes.
        if self.native_prosody is None:
            values.pop("native_prosody", None)
        return values


def entity_key(track: Track, value: Data | dict) -> str:
    field = "slot_id" if track == "alignments" else "id"
    return value[field] if isinstance(value, dict) else getattr(value, field)


class Score(Data):
    schema_version: Version = "1.0"
    id: Id
    revision: Index = 0
    parent_sha256: Sha256 | None = None
    clock: Clock = Field(default_factory=Clock)
    lyrics: list[LyricLine] = Field(default_factory=list)
    melody: list[MelodyEvent] = Field(default_factory=list)
    flow: list[FlowSlot] = Field(default_factory=list)
    alignments: list[Alignment] = Field(default_factory=list)
    observations: list[Observation] = Field(default_factory=list)
    rhyme_profile: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def structure(self) -> Score:
        if (self.revision == 0) != (self.parent_sha256 is None):
            raise ValueError("Revision 0 has no parent; subsequent revisions require parent_sha256")
        keys = {}
        for track in TRACKS:
            rows = getattr(self, track)
            keys[track] = {entity_key(track, row) for row in rows}
            if len(keys[track]) != len(rows):
                raise ValueError(f"Duplicate IDs in {track}")
        if len({take.id for take in self.observations}) != len(self.observations):
            raise ValueError("Duplicate recording IDs")
        events = [event.id for take in self.observations for event in take.events]
        if len(set(events)) != len(events):
            raise ValueError("Duplicate observation event IDs")
        event_ids = set(events)
        for slot in self.flow:
            if slot.source_event_id is not None and slot.source_event_id not in event_ids:
                raise ValueError(f"Flow {slot.id} refers to missing observation {slot.source_event_id}")
        for tie in self.alignments:
            if tie.slot_id not in keys["flow"]:
                raise ValueError(f"Alignment refers to missing flow slot {tie.slot_id}")
            if tie.lyric and tie.lyric.line_id not in keys["lyrics"]:
                raise ValueError(f"Alignment refers to missing lyric line {tie.lyric.line_id}")
            if set(tie.melody_ids) - keys["melody"]:
                raise ValueError(f"Alignment {tie.slot_id} refers to missing melody events")
        if self.clock.end is not None:
            for row in [*self.flow, *self.melody]:
                if row.start_sec >= self.clock.end or (
                    row.start_sec + (row.duration_sec or 0) > self.clock.end + 1e-9
                ):
                    raise ValueError(f"Event {row.id} exceeds the score timeline")
        return self


def canonical_hash(score: Score) -> str:
    encoded = json.dumps(score.model_dump(mode="json"), sort_keys=True, ensure_ascii=False,
                         allow_nan=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def next_score(score: Score, **updates: Any) -> Score:
    return Score.model_validate(score.model_dump(mode="json") | updates | {
        "revision": score.revision + 1, "parent_sha256": canonical_hash(score),
    })


def digest_file(path: str | Path) -> str:
    with Path(path).open("rb") as handle:
        digest = hashlib.sha256()
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_new(path: Path, data: bytes) -> None:
    """Write an explicitly named artifact and preserve any existing file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as output:
        try:
            output.write(data)
            output.flush()
        except BaseException:
            output.close()
            path.unlink(missing_ok=True)
            raise


def audio_asset(path: str) -> AudioAsset:
    import soundfile as sf

    info = sf.info(path)
    if info.format not in {"WAV", "WAVEX", "RF64"}:
        raise ValueError("Expected a WAV audio file")
    return AudioAsset(path=path, sha256=digest_file(path), sample_rate_hz=info.samplerate,
                      frames=info.frames, channels=info.channels)
