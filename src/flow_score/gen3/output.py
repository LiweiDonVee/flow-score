"""Backend-specific compilation, effect comparisons and pinned audio placement."""
from __future__ import annotations

import json
from typing import Literal

from pydantic import Field

from ..gen2 import operations as g2
from ..gen2.plan import Mode, Unbound
from ..score import Data, Sha256
from .compiler import compile_backend
from .compiler_soulx import SoulXOptions
from .song import Pinned
from .store import State, allowed_input, digest, project


Backend = Literal["formant", "soulx-singer"]


class Target(Data):
    mode: Mode
    backend: Backend
    unbound: Unbound = "error"
    soulx: SoulXOptions | None = None
    accept_legacy_projection: bool = Field(default=False, description="Explicitly use the reported MIDI/partial view.")


class CompileRequest(Pinned, Target):
    detailed: bool = False
    baseline_sha256: Sha256 | None = None


class RenderRequest(Pinned, Target):
    output_path: str
    expected_effect_sha256: Sha256 | None = None


class HandoffRequest(Pinned):
    receipt_path: str
    ppq: int = Field(ge=1, le=9600)
    zero_tick: int = Field(ge=0, default=0)


def compile_state(state: State, target: Target) -> dict:
    data = compile_backend(state.document, mode=target.mode, backend=target.backend,
                           unbound=target.unbound, soulx=target.soulx)
    approximated = [key for key, curve in state.metadata.get("pitch_curves", {}).items() if not curve["exact"]]
    missing = state.metadata.get("unprojected_flow_ids", [])
    if approximated or missing:
        data["issues"].append({"severity": "warning" if target.accept_legacy_projection else "error",
                               "code": "legacy_projection", "note_ids": approximated, "slot_ids": missing,
                               "message": "Legacy pitch curves or untimed slots cannot be reproduced in this view."})
        if not target.accept_legacy_projection:
            data["ready"] = False
            data["summary"]["error_count"] += 1
    return data


def effect(before: dict, after: dict) -> dict:
    a, b = before["unit_effects"], after["unit_effects"]
    changed = sorted(key for key in a.keys() | b.keys() if a.get(key) != b.get(key))
    ready = before["ready"] and after["ready"]
    return {"status": "compared" if ready else "unavailable", "backend": after["backend"],
            "mode": after["mode"], "baseline_effect_sha256": before["effect_sha256"],
            "effect_sha256": after["effect_sha256"],
            "changed": (before["effect_sha256"] != after["effect_sha256"]) if ready else None,
            "changed_unit_ids": changed, "before_ready": before["ready"], "after_ready": after["ready"]}


def compile_song(project_path: str, revision_sha256: str, detailed: bool, baseline_sha256: str | None,
                 **settings) -> dict:
    with project(project_path) as db:
        state = db.read(revision_sha256)
        base = db.read(baseline_sha256) if baseline_sha256 else None
    target = Target(**settings)
    data = compile_state(state, target)
    result = {k: v for k, v in data.items() if k not in {"plan", "revision_sha256"}}
    if not detailed:
        for name in ("units", "unit_effects"):
            result.pop(name)
        controls = result.pop("unapplied_controls")
        result["unapplied"] = {"unit_count": len(controls),
                               "controls": sorted({c for u in controls for c in u["controls"]})}
    if base:
        result["effect"] = effect(compile_state(base, target), data)
    return result | {"revision_sha256": revision_sha256, "document_sha256": data["revision_sha256"]}


def _plan(state: State, target: Target) -> dict:
    beat = state.document.clock.beat
    if beat:
        allowed_input(beat.path)
    compiled = compile_state(state, target)
    if not compiled["ready"]:
        raise ValueError(f"Backend blocked by {compiled['summary']['error_count']} issue(s). "
                         "Run gen3-compile for all IDs and possible adjustments.")
    return compiled


def render(project_path: str, revision_sha256: str, output_path: str, expected_effect_sha256: str | None,
           **settings) -> dict:
    with project(project_path) as db:
        state = db.read(revision_sha256)
    target = Target(**settings)
    compiled = _plan(state, target)
    if expected_effect_sha256 is not None and expected_effect_sha256 != compiled["effect_sha256"]:
        raise ValueError("Backend input differs from expected_effect_sha256")
    options = target.soulx
    if target.backend == "soulx-singer" and options is None:
        options = SoulXOptions()
        target.soulx = options
    result = g2.render(compiled["plan"], compiled["plan_sha256"], output_path, target.backend, options)
    result["document_sha256"] = result.pop("revision_sha256")
    result.update(revision_sha256=revision_sha256, target=target.model_dump(mode="json"),
                  effect_sha256=compiled["effect_sha256"], issues=compiled["issues"])
    result["receipt_sha256"] = digest(result)
    return result


def handoff(project_path: str, revision_sha256: str, receipt_path: str, ppq: int, zero_tick: int) -> dict:
    with project(project_path) as db:
        state = db.read(revision_sha256)
    source = json.loads(allowed_input(receipt_path).read_text(encoding="utf-8-sig"))
    if not isinstance(source, dict) or source.get("ok") is False:
        raise ValueError("Expected a successful render receipt")
    receipt = source.get("result", source)
    if not isinstance(receipt, dict) or receipt.get("revision_sha256") != revision_sha256:
        raise ValueError("Render receipt belongs to a different song revision")
    pin = receipt.pop("receipt_sha256", None)
    if pin != digest(receipt):
        raise ValueError("Render receipt content has changed")
    target = Target.model_validate(receipt.get("target"))
    compiled = _plan(state, target)
    if compiled["effect_sha256"] != receipt.get("effect_sha256") or receipt.get("backend") != target.backend:
        raise ValueError("Render receipt belongs to a different backend input")
    audio = receipt.get("audio")
    if not isinstance(audio, dict) or not isinstance(audio.get("path"), str):
        raise ValueError("Missing dry audio file")
    allowed_input(audio["path"])
    payload = receipt | {"revision_sha256": receipt.get("document_sha256")}
    data = g2.handoff(compiled["plan"], compiled["plan_sha256"], compiled["revision_sha256"], payload, ppq, zero_tick)
    return data | {"document_sha256": data["revision_sha256"], "revision_sha256": revision_sha256,
                   "effect_sha256": compiled["effect_sha256"], "fl_project_readback": "not_performed"}
