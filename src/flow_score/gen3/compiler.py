"""Compile and compare backend inputs independently of revision and file identity."""

from __future__ import annotations

from hashlib import blake2b

from ..gen2 import plan as transport
from ..gen2.document import SongRevision, _hash, document_hash
from ..gen2.soulx import _native_rows
from ..preview import _GLIDES, _SONORANTS, _VOWELS
from . import compiler_soulx
from .compiler_soulx import SoulXOptions


def _formant(source, clock, mode, lexical, issues):
    unit = transport._compile_unit(source, clock, mode, lexical)
    for pitch in unit.pitches:
        if not 55 <= pitch.hz <= 1000 and any(
            p.symbol in transport._VOICED_SYMBOLS and
            max(p.start_sample, pitch.start_sample) < min(p.end_sample, pitch.end_sample) for p in unit.phones
        ):
            issues.append(dict(severity="error", code="pitch_out_of_range", unit_id=unit.id,
                               note_id=pitch.note_id, hz=pitch.hz, message="Voiced formant pitch must be 55–1000 Hz."))
        if pitch.note_id is None:
            issues.append(dict(severity="warning", code="default_pitch", unit_id=unit.id,
                               hz=pitch.hz, message="No aligned note. The formant guide uses its default pitch."))
    # Coalesce redundant pitch knots. Note identity never reaches the synth.
    pitches = []
    for pitch in unit.pitches:
        if pitches and pitches[-1]["hz"] == pitch.hz:
            pitches[-1]["end_sample"] = pitch.end_sample
        else:
            pitches.append(pitch.model_dump(exclude={"note_id", "midi_pitch"}))
    compiled = dict(gain=unit.gain, pitches=pitches, phones=[p.model_dump() for p in unit.phones])
    if any(p.symbol not in _GLIDES and p.symbol not in _VOWELS and p.symbol not in _SONORANTS for p in unit.phones):
        # FormantBackend uses the slot ID only as a random seed for noisy consonants.
        compiled["noise_seed"] = int.from_bytes(blake2b(unit.id.encode(), digest_size=8).digest(), "little")
    controls = list(unit.unapplied_controls)
    if mode == "score" and source.slot and "flow_timing" not in controls:
        controls.append("flow_timing")
    return dict(target=unit.requested.model_dump(mode="json"), backend_input=compiled,
                start_sample=unit.start_sample, end_sample=unit.end_sample, unapplied_controls=controls,
                timing_projection=unit.timing_projection)


def _soulx(source, clock, lexical):
    # Project only score timing and pitch. In particular, allocating consonant
    # time with a formant-only vowel fraction here would reject valid singers.
    pitches = transport._requested_pitches(source, clock)
    span, issue = transport._flow_span(source, "score", clock)
    flow = source.slot
    target = transport.UnitRequest(phonemes=lexical[2].phonemes, flow=flow,
                                   flow_sample_range=span, flow_timing_issue=issue, pitches=pitches)
    controls = ["phoneme_timing"]
    if flow:
        controls.append("flow_timing")
        controls.extend(key for key in ("gain", "accent", "vowel_fraction") if getattr(flow, key) is not None)
        if flow.tags:
            controls.append("articulation_tags")
    return dict(target=target.model_dump(mode="json"), start_sample=pitches[0].start_sample,
                end_sample=pitches[-1].end_sample, unapplied_controls=controls, timing_projection="score_notes")


def _render_plan(document, mode, unbound, singer, units, compact_notes):
    if not singer:
        return transport.compile_plan(document, mode, unbound)["plan"]

    # Gen 2 RenderPlan requires a phone schedule, though render_soulx reads
    # only requested.phonemes and score pitches. Keep this transport detail
    # out of the backend projection, restore every original request, and
    # cross-check native rows before exposing an executable plan.
    view = document.model_copy(update={
        "flow": [slot.model_copy(update={"vowel_fraction": None}) for slot in document.flow]
    })
    plan = transport.compile_plan(view, mode, unbound)["plan"]
    plan.revision_sha256 = document_hash(document)
    slots = {s.id: s for s in document.flow}
    for unit in plan.units:
        if unit.slot_id is not None:
            unit.requested.flow = slots[unit.slot_id].model_copy(deep=True)
    checks = [(n["note_id"], n["midi_pitch"], n["start_frame"], n["end_frame"], n["continuation"],
               u["backend_input"]["phonemes"], u["line_id"], n.get("compact", False))
              for u in units for n in u["backend_input"]["notes"]]
    actual = [(r["id"], r["midi_pitch"], r["start_frame"], r["end_frame"], r["continuation"],
               r["phonemes"], r["phrase"], r.get("compact", False))
              for r in _native_rows(plan, compact_notes=compact_notes)]
    if checks != actual:
        raise ValueError("The Gen 2 render transport changed SoulX-Singer conditioning")
    return plan


def compile_backend(document: SongRevision, *, mode: str, backend: str, unbound: str = "error",
                    soulx: SoulXOptions | None = None) -> dict:
    """Report semantic requests, backend inputs and every detected blocker. Never renders."""
    if mode not in ("performance", "score") or backend not in ("formant", "soulx-singer"):
        raise ValueError("Select score or performance timing and the formant or soulx-singer backend")
    if unbound not in ("error", "hum", "skip"):
        raise ValueError("Select error, hum or skip for unbound syllables")
    singer = backend == "soulx-singer"
    if soulx is not None and not singer:
        raise ValueError("SoulX options require backend='soulx-singer'")
    clock = document.clock
    rate = clock.sample_rate_hz
    issues, units = [], []
    if not 8000 <= rate <= 192000:
        issues.append(dict(severity="error", code="sample_rate", message="Use a sample rate of 8000–192000 Hz."))
    if singer and mode != "score":
        issues.append(dict(severity="error", code="unsupported_mode", message="SoulX-Singer supports only score timing."))
    syllables = {s.id: (line.id, word, s) for line in document.lyrics for word in line.words for s in word.syllables or ()}
    sources, skipped = transport._source_units(document, mode)
    if singer and mode != "score":
        sources = []
    for source in sources:
        link = source.alignment
        lexical = syllables.get(link.syllable_id) if link else None
        if not lexical:
            if unbound == "skip":
                skipped.append(source.skipped("unbound_syllable"))
                continue
            if unbound == "error" or singer:
                issues.append(dict(severity="error", code="unbound_syllable", unit_id=source.id,
                                   message="Align a resolved lyric syllable or explicitly skip this unit."))
                continue
            issues.append(dict(severity="warning", code="hum", unit_id=source.id,
                               message="Explicit hum policy substitutes a formant hum."))
        try:
            row = (_soulx(source, clock, lexical) if singer
                   else _formant(source, clock, mode, lexical, issues))
        except ValueError as exc:
            issues.append(dict(severity="error", code="unit_invalid", unit_id=source.id, message=str(exc)))
            continue
        units.append(dict(**row, unit_id=source.id, slot_id=source.slot.id if source.slot else None,
                          alignment_id=link.id if link else None, syllable_id=link.syllable_id if link else None,
                          line_id=lexical[0] if lexical else None, word_id=lexical[1].id if lexical else None))

    for item in skipped:
        issues.append(dict(severity="warning", code=item.reason, unit_id=item.id,
                           message="This unit is absent from the selected backend input."))
    if not units and not any(i["severity"] == "error" for i in issues):
        issues.append(dict(severity="error", code="no_units", message="No renderable units for the selected timing."))
    units.sort(key=lambda u: (u["start_sample"], u["unit_id"]))
    last = None
    for unit in units:
        if last and unit["start_sample"] < last["end_sample"]:
            issues.append(dict(severity="error", code="overlap", unit_id=unit["unit_id"],
                               previous_unit_id=last["unit_id"], overlap_samples=last["end_sample"]-unit["start_sample"],
                               message="Projected monophonic units overlap."))
        if not last or unit["end_sample"] > last["end_sample"]:
            last = unit
    duration = clock.end_samples or (last["end_sample"] if last else 0)
    if singer:
        soulx = soulx or SoulXOptions()
        result = compiler_soulx.project(units, rate, duration, soulx, issues)
    else:
        effects = {u["unit_id"]: _hash([rate, u["backend_input"]]) for u in units}
        result = dict(settings={}, runtime_status="builtin", windows=[], suggestions={},
                      summary=dict(note_count=sum(len(u["target"]["pitches"]) for u in units)),
                      unit_effects=effects, effect_sha256=_hash([backend, rate, duration, list(effects.values())])
                      if units else None)
    plan = None
    if not any(i["severity"] == "error" for i in issues):
        try:
            plan = _render_plan(document, mode, unbound, singer, units, soulx.compact_notes if singer else False)
        except ValueError as exc:
            issues.append(dict(severity="error", code="render_transport", message=str(exc)))
    result["summary"].update(unit_count=len(units), skipped_count=len(skipped), duration_samples=duration,
                             sample_rate_hz=rate, error_count=sum(i["severity"] == "error" for i in issues))
    return dict(**result, ready=plan is not None, issues=issues, plan=plan, backend=backend, mode=mode, unbound=unbound,
                revision_sha256=document_hash(document), plan_sha256=transport.plan_hash(plan) if plan else None,
                units=units, unapplied_controls=[dict(unit_id=u["unit_id"], controls=u["unapplied_controls"])
                                               for u in units if u["unapplied_controls"]])
