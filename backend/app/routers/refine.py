"""Refine & Polish endpoints that need no model: analysis, approval and restore.

Proposals are writing runs (task ``refine_text``) started through the orchestra runs endpoint. This router applies text
only after the author approves it, re-checks protected research content on the server, keeps the previous version in
the section history, and records the refinement without storing manuscript text in the audit.
"""
from copy import deepcopy
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from ..dependencies import get_current_user
from ..models import UserResponse
from ..services.manuscript_engine import snapshot_section
from ..services.refinement import (WRITING_LIMITATIONS, compare_writing, mode_compliance, describe, local_suggestions, new_numbers, protected_changes, protected_spans,
                                   refinement_record, remap_claims, text_hash)
from ..telemetry import event
from .orchestra import check_origin, current, lookup, save_checked, state

router = APIRouter(prefix="/api/v1/studio/projects", tags=["refine"])
HISTORY_LIMIT = 200


class Analyze(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(max_length=60_000)
    frozen: list[str] = Field(default_factory=list, max_length=40)


class Check(BaseModel):
    model_config = ConfigDict(extra="forbid")
    original: str = Field(max_length=60_000)
    text: str = Field(max_length=80_000)
    mode: str = Field(default="standard", max_length=20)
    frozen: list[str] = Field(default_factory=list, max_length=40)


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")
    section_id: str = Field(max_length=128)
    start: int = Field(ge=0, le=200_000)
    end: int = Field(ge=0, le=200_000)
    original: str = Field(max_length=60_000)
    text: str = Field(max_length=80_000)


class Apply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    run_id: str | None = Field(default=None, max_length=128)
    # proposal: the checked suggestion as shown; partial: some of its changes; manual: the author's own edit;
    # suggestions: accepted proofreading suggestions; synonym: one chosen alternative.
    source: Literal["proposal", "partial", "manual", "suggestions", "synonym"]
    changes: list[Change] = Field(min_length=1, max_length=20)
    frozen: list[str] = Field(default_factory=list, max_length=40)
    # The author confirms an edit that changes protected content (allowed for the author's own manual edits only).
    confirm_protected_changes: bool = False


class Restore(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    section_id: str = Field(max_length=128)


def _now():
    return datetime.now(timezone.utc).isoformat()


@router.post("/{project_id}/refine/analyze")
async def analyze(project_id: UUID, body: Analyze, request: Request, user: UserResponse = Depends(get_current_user)):
    """Protected research content and rule-based proofreading for a passage. Deterministic: no model call."""
    check_origin(request)
    await current(state(request), user.id, str(project_id))
    spans = protected_spans(body.text, body.frozen)
    return {"protected": describe(spans),
            "spans": [{"start": row.start, "end": row.end, "kind": row.kind} for row in spans],
            "suggestions": local_suggestions(body.text, body.frozen)}


@router.post("/{project_id}/refine/check")
async def check(project_id: UUID, body: Check, request: Request, user: UserResponse = Depends(get_current_user)):
    """Re-check a candidate after the author accepts some changes or edits it: protected content, new numbers,
    writing quality and mode direction. Deterministic: no model call."""
    check_origin(request)
    await current(state(request), user.id, str(project_id))
    writing = compare_writing(body.original, body.text, body.frozen)
    return {"missing_protected": protected_changes(body.original, body.text, body.frozen)[:20],
            "new_numbers": new_numbers(body.original, body.text)[:20], "writing": {**writing, "limitations": WRITING_LIMITATIONS},
            "mode": mode_compliance(body.original, body.text, body.mode)}


@router.post("/{project_id}/refine/apply")
async def apply(project_id: UUID, body: Apply, request: Request, user: UserResponse = Depends(get_current_user)):
    """Save approved refined text. Stale text, or protected content changed without the author's confirmation,
    is refused and nothing changes."""
    check_origin(request)
    app, project = state(request), str(project_id)
    record = await current(app, user.id, project, body.version)
    proposal, job = None, None
    if body.run_id:
        job = await lookup(app, user.id, project, body.run_id)
        if job["request"]["task"] != "refine_text" or job["status"] != "awaiting_review":
            raise HTTPException(409, "This suggestion is no longer waiting for review.")
        # Other sections may have been saved since (for example while a long manuscript is refined section by
        # section); what matters is that the refined passage itself is unchanged, which is checked below.
        proposed_sections = {row["data"].get("section_id") for row in job.get("artifacts", [])
                             if row["role"] == "polish" and row["data"].get("status") == "proposed"}
        if body.source in {"proposal", "partial"} and any(change.section_id not in proposed_sections for change in body.changes):
            raise HTTPException(422, "A change is outside this suggestion.")
    elif body.source in {"proposal", "partial"}:
        raise HTTPException(422, "A suggestion is required.")
    updated = deepcopy(record["project"])
    sections = {row["id"]: row for row in updated.get("sections", [])}
    request_settings = (job or {}).get("request", {}).get("refine") or {}
    frozen = list(dict.fromkeys([*body.frozen, *(request_settings.get("frozen") or [])]))
    by_section: dict[str, list[Change]] = {}
    for change in body.changes:
        section = sections.get(change.section_id)
        if section is None or not (change.start <= change.end <= len(section.get("body", ""))) \
                or section["body"][change.start:change.end] != change.original:
            event("REFINEMENT_STALE", project_id=project, run_id=body.run_id, section_id=change.section_id)
            raise HTTPException(409, "This part of the manuscript changed. Review the current text and try again.")
        by_section.setdefault(change.section_id, []).append(change)
    problems = []
    for change in body.changes:
        missing = protected_changes(change.original, change.text, frozen)
        added = new_numbers(change.original, change.text) if body.source != "manual" else []
        if missing or added:
            problems.append({"section_id": change.section_id, "missing_protected": missing[:12], "new_numbers": added[:12]})
    if problems and not (body.source == "manual" and body.confirm_protected_changes):
        event("REFINEMENT_APPLY_REFUSED", project_id=project, run_id=body.run_id, source=body.source,
              reason="protected_content_changed", sections=len(problems))
        raise HTTPException(422, {"code": "protected_content_changed", "problems": problems,
                                  "message": "Protected research content (citations, numbers, names, quotations or equations) "
                                             "would change. Keep it, or confirm the change as your own edit."})
    proposals = {row["data"].get("section_id"): row["data"] for row in (job or {}).get("artifacts", [])
                 if row["role"] == "polish" and row["data"].get("status") == "proposed"}
    run_id = body.run_id or f"refine-{text_hash(_now())}"
    entries, rechecked_total, removed_total = [], 0, []
    created = _now()
    for section_id, changes in by_section.items():
        section = sections[section_id]
        old_body = section["body"]
        snapshot_section(updated, section_id, run_id)  # the previous version stays restorable
        new_body, shift, spans = old_body, 0, []
        for change in sorted(changes, key=lambda row: row.start):
            start, end = change.start + shift, change.end + shift
            new_body = new_body[:start] + change.text + new_body[end:]
            spans.append((change.start, change.end, start, start + len(change.text)))
            shift += len(change.text) - (change.end - change.start)
        section["body"] = new_body
        section_rechecked = 0
        for old_start, old_end, new_start, new_end in spans:
            rechecked, removed = remap_claims(updated.get("claims", []), section_id, old_body, old_start, old_end,
                                              new_body, new_start, new_end, proposals.get(section_id), run_id)
            section_rechecked += rechecked
            removed_total += removed
        rechecked_total += section_rechecked
        proposal = proposals.get(section_id) or {}
        checks = {key: value for key, value in (proposal.get("checks") or {}).items()} if proposal else {}
        checks["server_protected"] = "confirmed_by_author" if problems else "passed"
        scope = request_settings.get("scope") or ("section" if len(changes) == 1 and changes[0].start == 0
                                                  and changes[0].end == len(old_body) else "selection")
        entries.append(refinement_record(run_id, section_id, scope, {**request_settings, "frozen": frozen} if request_settings
                                         else {"operation": body.source, "frozen": frozen},
                                         old_body, new_body, body.source, checks, section_rechecked, created))
    history = updated.setdefault("refinements", [])
    history.extend(entries)
    del history[:-HISTORY_LIMIT]
    version = await save_checked(app, user.id, project, record, updated)
    if job is not None:
        await app.orchestra_runs.review(user.id, project, body.run_id, "accepted", job["project_version"])
    latest = await app.originality_reports.latest(user.id, project) if getattr(app, "originality_reports", None) else None
    event("REFINEMENT_APPLIED", project_id=project, run_id=run_id, source=body.source, sections=len(by_section),
          statements_to_verify=rechecked_total, statements_removed=len(removed_total),
          words_before=sum(row["wordsBefore"] for row in entries), words_after=sum(row["wordsAfter"] for row in entries))
    return {"version": version, "project": updated, "refinements": entries, "statements_to_verify": rechecked_total,
            "statements_removed": removed_total, "originality_outdated": latest is not None}


@router.post("/{project_id}/refine/restore")
async def restore(project_id: UUID, body: Restore, request: Request, user: UserResponse = Depends(get_current_user)):
    """Undo: bring back a section's previous version (text, statements and status) from its history."""
    check_origin(request)
    app, project = state(request), str(project_id)
    record = await current(app, user.id, project, body.version)
    updated = deepcopy(record["project"])
    section = next((row for row in updated.get("sections", []) if row["id"] == body.section_id), None)
    history = (updated.get("sectionHistory") or {}).get(body.section_id) or []
    if section is None or not history:
        raise HTTPException(409, "There is no earlier version of this section.")
    entry = history.pop()
    before = section.get("body", "")
    section["body"] = entry.get("body", "")
    if entry.get("generated") is not None:
        section["generated"] = entry["generated"]
    updated["claims"] = [row for row in updated.get("claims", []) if row.get("sectionId") != body.section_id] + entry.get("claims", [])
    created = _now()
    rows = updated.setdefault("refinements", [])
    rows.append({**refinement_record(entry.get("runId") or "restore", body.section_id, "section", {"operation": "restore"},
                                     before, section["body"], "restore", {}, 0, created), "status": "restored"})
    del rows[:-HISTORY_LIMIT]
    version = await save_checked(app, user.id, project, record, updated)
    event("REFINEMENT_RESTORED", project_id=project, section_id=body.section_id)
    return {"version": version, "project": updated}
