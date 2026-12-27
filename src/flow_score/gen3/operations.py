"""One decision path for direct edits, proposed lyrics, and existing song comparisons."""
from __future__ import annotations

from pydantic import Field, ValidationError, model_validator

from ..gen2.document import _EditConflict
from ..gen2.plan import Mode, Unbound
from ..score import Id, Sha256
from . import lyrics, output, query, song
from .compiler_soulx import SoulXOptions
from .edit import Alternative, apply, outside
from .policy import Policy, assess, facts
from .store import State, project


class Criteria(song.Pinned):
    policy: Policy = Field(default_factory=Policy)
    mode: Mode = "score"
    scope: list[Id] | None = Field(default=None, min_length=1,
        description="Pin every musical object outside these occurrence IDs on both versions.")
    backend: output.Backend | None = None
    unbound: Unbound = "error"
    soulx: SoulXOptions | None = None
    require_renderable: bool = False
    require_backend_change: bool = False
    require_verified_sources: bool = False

    @model_validator(mode="after")
    def target(self):
        if (self.require_backend_change or self.require_renderable) and self.backend is None:
            raise ValueError("Choose a backend to enforce backend requirements")
        if self.soulx is not None and self.backend != "soulx-singer":
            raise ValueError("SoulX options require the soulx-singer backend")
        return self


class AssessRequest(Criteria):
    baseline_sha256: Sha256 | None = None
    occurrence_ids: list[Id] | None = Field(default=None, min_length=1)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=16, ge=1, le=512)


class CompareRequest(Criteria):
    baseline_sha256: Sha256


class RevisionRequest(Criteria):
    alternatives: list[Alternative] = Field(min_length=1, max_length=100)


class ProposeRequest(Criteria):
    options: lyrics.ProposalOptions


class Review:
    def __init__(self, baseline: State | None, *, policy, mode, scope, backend, unbound, soulx,
                 require_renderable, require_backend_change, require_verified_sources):
        self.base = baseline
        self.policy = policy
        self.mode = mode
        self.scope = scope
        self.before_scope = outside(baseline, scope) if scope and baseline else None
        self.require_renderable = require_renderable
        self.require_effect = require_backend_change
        self.require_sources = require_verified_sources
        self.target = output.Target(mode=mode, backend=backend, unbound=unbound, soulx=soulx) if backend else None
        self.compiled = output.compile_state(baseline, self.target) if baseline and backend else None

    def check(self, current: State) -> dict:
        previous = self.base.document if self.base else None
        rules = assess(current.document, self.policy, baseline=previous, mode=self.mode,
                       rhyme_profile=current.metadata.get("rhyme_profile"))
        refs = song.evidence(current, baseline=previous)
        failed = ["hard_constraints"] if not rules["eligible"] else []
        result = {"constraints": rules, "evidence": refs, "mode": self.mode,
                  "structural_status": "valid", "backend_status": "unspecified"}
        if self.require_sources and (refs["unverified_slot_ids"] or refs["unattached_take_ids"]):
            failed.append("unverified_sources")
        if self.base is not None:
            result["diff"] = query.difference(self.base, current)
        if self.scope:
            try:
                after_scope = outside(current, self.scope)
            except ValueError:
                after_scope = None
            status = "unknown" if self.before_scope is None else "pass" if self.before_scope == after_scope else "fail"
            result["scope"] = {"status": status, "occurrence_ids": self.scope, "outside_before": self.before_scope,
                               "outside_after": after_scope}
            if status != "pass":
                failed.append("outside_scope")
        if self.target:
            compiled = output.compile_state(current, self.target)
            result["backend_status"] = "compiled" if compiled["ready"] else "blocked"
            result["backend"] = {"name": self.target.backend, "summary": compiled["summary"],
                                 "runtime_status": compiled["runtime_status"],
                                 "effect_sha256": compiled["effect_sha256"], "issues": compiled["issues"]}
            if self.require_renderable and not compiled["ready"]:
                failed.append("backend_blocked")
            elif self.require_renderable and compiled["runtime_status"] not in {"builtin", "paths_configured"}:
                failed.append("backend_runtime_unavailable")
            if self.compiled:
                result["effect"] = output.effect(self.compiled, compiled)
            if self.require_effect and result.get("effect", {}).get("changed") is not True:
                failed.append("backend_change_not_proven")
        result.update(eligible=not failed, failures=failed)
        return result


def evaluate(project_path: str, revision_sha256: str, baseline_sha256: str | None, *,
             occurrence_ids=None, offset=0, limit=None, **criteria) -> dict:
    with project(project_path) as db:
        current = db.read(revision_sha256)
        before = db.read(baseline_sha256) if baseline_sha256 else None
    result = {"revision_sha256": revision_sha256, "baseline_sha256": baseline_sha256,
              **Review(before, **criteria).check(current)}
    if limit is not None:
        result["facts"] = facts(current.document, mode=criteria["mode"], occurrence_ids=occurrence_ids,
                                offset=offset, limit=limit)
    return result


def _branch(project_path: str, before: State, alternatives: list[Alternative], criteria: dict) -> dict:
    if len({alt.id for alt in alternatives}) != len(alternatives):
        raise ValueError("Each alternative needs a unique ID")
    review = Review(before, **criteria)
    candidates, accepted = [], []
    for alt in alternatives:
        row = {"id": alt.id, "eligible": False}
        try:
            after = apply(before, alt)
            row.update(review.check(after))
        except _EditConflict as error:
            row.update(status="rejected", code=error.code, details=error.details)
        except (ValidationError, ValueError) as error:
            row.update(status="rejected", code="invalid_edit", message=str(error))
        else:
            if row["eligible"]:
                row.update(status="eligible", revision_sha256=after.sha, changed=after is not before)
                if after is not before:
                    accepted.append((after, alt.id))
            else:
                row.update(status="rejected", code=row["failures"][0])
        candidates.append(row)
    if accepted:
        with project(project_path, write=True) as db:
            for state, label in accepted:
                db.save(state, label, before)
    return {"base_sha256": before.sha, "candidates": candidates}


def revise(project_path: str, revision_sha256: str, alternatives: list[Alternative], **criteria) -> dict:
    with project(project_path) as db:
        before = db.read(revision_sha256)
    return _branch(project_path, before, alternatives, criteria)


def propose(project_path: str, revision_sha256: str, options: lyrics.ProposalOptions, **criteria) -> dict:
    with project(project_path) as db:
        before = db.read(revision_sha256)
    items = lyrics.propose(before.document, options, rhyme_profile=before.metadata.get("rhyme_profile"))
    alternatives = [Alternative(id=row["id"], edits=row["edits"]) for row in items]
    result = _branch(project_path, before, alternatives, criteria)
    for row, item in zip(result["candidates"], items):
        row["proposal"] = item["proposal"] | {"base_sha256": revision_sha256,
                                              "candidate_sha256": row.get("revision_sha256")}
    return result


def operations(operation):
    return {
        "gen3-new": operation(song.NewRequest, song.new, "Create a .flow.sqlite song with independent tracks."),
        "gen3-import": operation(song.ImportRequest, song.load, "Import a saved Score, document or portable song into a new project."),
        "gen3-history": operation(query.Page, query.history, "List immutable candidates with hashes and parents."),
        "gen3-inspect": operation(query.InspectRequest, query.inspect, "Inspect a window by occurrence, word, line, slot or note ID."),
        "gen3-revise": operation(RevisionRequest, revise, "Branch local edits, enforce scope and constraints, return compact differences."),
        "gen3-assess": operation(AssessRequest, evaluate, "Assess the selected pronunciation and projected musical facts."),
        "gen3-compare": operation(CompareRequest, evaluate, "Compare two pinned song revisions with optional backend effects."),
        "gen3-propose": operation(ProposeRequest, propose, "Assess separate song branches. Supplied English rap lyrics use the configured default scorer unless options.use_model_for_ranking is false or model_scores are supplied."),
        "gen3-analyze": operation(song.AnalyzeRequest, song.analyze, "Analyze a local recording to a new immutable observation attachment."),
        "gen3-adopt": operation(song.AdoptRequest, song.adopt, "Adopt chosen acoustic candidates with pinned observation evidence."),
        "gen3-assets": operation(song.Pinned, query.assets, "List referenced audio paths without opening them."),
        "gen3-compile": operation(output.CompileRequest, output.compile_song, "Preflight backend inputs, short notes and window boundaries. Compare effective controls."),
        "gen3-render": operation(output.RenderRequest, output.render, "Render a pinned song. For English singing use score mode and soulx-singer. Record actual backend inputs."),
        "gen3-handoff": operation(output.HandoffRequest, output.handoff, "Verify the receipt and dry audio, then calculate expected DAW placement."),
        "gen3-export": operation(song.ExportRequest, song.export, "Save portable JSON or export an explicit legacy projection."),
    }
