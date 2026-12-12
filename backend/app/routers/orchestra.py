"""Authenticated PaperOrchestra jobs, progress polling, review and export."""
from copy import deepcopy
from hashlib import sha256
from contextlib import asynccontextmanager
import asyncio
import base64
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response

from ..config import get_settings
from ..dependencies import get_current_user
from ..models import UserResponse
from ..services.manuscript_plan import VERIFIED_IDENTITIES
from ..services.compile_queue import CompileQueueFull, compile_queue
from ..services.claim_correction import (InvalidStatement, StaleProposal, apply_correction, confirm_issue, correct_claim, current_hash,
                                         manual_correction, open_issues, record_check_failure, record_rejection, scientific_gate)
from ..services.manuscript_engine import claim_passages, snapshot_section
from ..services.orchestra_materials import version as index_version
from ..services.originality_service import owned_project_papers
from ..services.revision_evidence import review_passages, source_passages
from ..services.orchestra_compiler import compile_pdf, compiler_available
from ..services.originality_service import run_check as originality_check
from ..repositories.studio_projects import ProjectConflict, ProjectDeleted
from ..services.publication_templates import PROFILES as PUBLICATION_PROFILES, manuscript_revision, render_latex
from ..services.orchestra_docx import manuscript_docx
from ..services.orchestra_export import (UnverifiedReferences, archive, manuscript_files, manuscript_markdown, reference_records,
                                         unverified_records, verification_state, with_claim_citations)
from ..services.manuscript_engine import plain_artifact_data
from ..services.orchestra_materials import UPSTREAM, figure_data, snapshot, source_versions_match
from ..services.orchestra_runs import (CALL_TOKEN_RESERVATION, REUSABLE_TASKS, hosted_studio, new_job, owned_papers,
                                       required_hosted_routes, source_profiles, stable_hash, studio_model_available,
                                       studio_provider)
from ..services.studio_writing import WritingProviderError
from ..telemetry import event, request_id

MAX_REUSE_ATTEMPTS = 20

router = APIRouter(prefix="/api/v1/studio/projects", tags=["paper-orchestra"])
Venue = Literal["article", "cvpr2025", "iclr2025"]
ExportVenue = Literal["article", "cvpr2025", "iclr2025", "ieee_conference", "springer_lncs"]


class Materials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    notes: str = Field(default="", max_length=2200)
    methodology: str = Field(default="", max_length=2200)
    study_state: Literal["proposal", "completed", "unspecified"] = "unspecified"
    results: str = Field(default="", max_length=3200)
    guidelines: str = Field(default="", max_length=1800)


class Figure(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    chart: Literal["line", "bar", "scatter", "distribution", "conceptual"]
    title: str = Field(min_length=1, max_length=100)
    caption: str = Field(default="", max_length=350)
    x: str = Field(default="", max_length=60)
    y: str = Field(default="", max_length=60)
    units: str = Field(default="", max_length=80)
    data_csv: str = Field(default="", max_length=16_000)
    concepts: str = Field(default="", max_length=400)
    assisted: bool = False


class RefineRequest(BaseModel):
    """Refine & Polish settings; the proposal they produce is applied only after the author approves it."""
    model_config = ConfigDict(extra="forbid")
    operation: Literal["rewrite", "proofread", "synonyms", "summarize"] = "rewrite"
    scope: Literal["manuscript", "section", "paragraph", "sentence"] = "section"
    mode: Literal["standard", "academic", "fluency", "formal", "simplify", "shorten", "expand", "grammar", "natural",
                  "custom"] = "standard"
    strength: Literal["minimal", "light", "balanced", "substantial", "extensive"] = "balanced"
    frozen: list[str] = Field(default_factory=list, max_length=40)
    instructions: str = Field(default="", max_length=600)
    summary_style: Literal["paragraph", "key_points", "key_findings"] = "key_points"
    start: int = Field(default=0, ge=0, le=200_000)
    end: int = Field(default=0, ge=0, le=200_000)
    target_start: int = Field(default=0, ge=0, le=200_000)
    target_end: int = Field(default=0, ge=0, le=200_000)
    # An explicit retry gets a new run; an identical request otherwise returns the earlier proposal without a call.
    attempt: int = Field(default=0, ge=0, le=50)

    @field_validator("frozen")
    @classmethod
    def _frozen(cls, value):
        rows = [" ".join(str(item).split())[:80] for item in value]
        return list(dict.fromkeys(row for row in rows if row))


class StartRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1, le=2_000_000_000)
    task: Literal["outline", "literature", "section", "refine", "verify", "figure", "manuscript", "review_manuscript", "matrix",
                  "verify_manuscript", "assist", "section_action", "originality_revision", "claim_correction",
                  "originality_rewrite", "refine_text"]
    section_id: str | None = Field(default=None, max_length=128)
    # For claim_correction: the saved claim to correct from its own approved source (applied only after approval).
    claim_id: str | None = Field(default=None, max_length=128)
    # One section only: regenerate or improve its generated text, expand it from unused evidence, or map and
    # check statements the author added. Replacing text the author wrote needs replace=True (explicit consent).
    action: Literal["regenerate", "expand", "improve", "review", "correct"] | None = None
    replace: bool = False
    # For action "correct": the excerpt a purpose review flagged; only generated sentences inside it are revised.
    excerpt: str = Field(default="", max_length=240)
    instructions: str = Field(default="", max_length=900)
    venue: Venue = "article"
    materials: Materials | None = None
    figure: Figure | None = None
    prepare_matrix: bool = False
    refine: RefineRequest | None = None
    # A full manuscript ends with the deterministic originality check (and bounded revision when the policy requires it).
    originality_check: bool = True
    # A writing target, not a guarantee: the evidence decides the final length and nothing is padded.
    length: Literal["concise", "standard", "detailed"] = "concise"
    request_limit: int = Field(default=40, ge=0, le=40)
    token_limit: int = Field(default=40 * CALL_TOKEN_RESERVATION, ge=0, le=40 * CALL_TOKEN_RESERVATION)


class RunReview(BaseModel):
    version: int = Field(ge=1)
    decision: Literal["accepted", "rejected"]


class IssueDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    decision: Literal["author_confirmed"]
    # What the author checked in the source; recorded in the audit, never inferred.
    note: str = Field(min_length=12, max_length=600)


class EvidenceLookup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: str = Field(min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=600)


class ManualCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    claim_hash: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1, max_length=600)
    source_id: str = Field(min_length=1, max_length=80)
    passage_id: str = Field(min_length=1, max_length=200)
    # False checks the statement and returns the resulting section without saving anything.
    apply: bool = False


class ExportRequest(BaseModel):
    version: int = Field(ge=1)
    venue: ExportVenue = "article"
    format: Literal["archive", "latex", "bibtex", "pdf", "docx", "markdown"] = "archive"
    citation_style: Literal["numeric", "none"] = "numeric"
    figures: list[str] = Field(default_factory=list, max_length=8)
    disclosure: str = Field(default="", max_length=600)
    # An explicitly requested draft may include cited sources whose publication metadata is unverified; they are
    # marked in the references and named in the draft notice. A final export never includes them.
    allow_unverified_draft: bool = False


def state(request):
    app = request.app
    if getattr(app.state, "demo_mode", False) or not getattr(app.state, "orchestra_runs", None):
        raise HTTPException(503, "PaperOrchestra is unavailable in this workspace.")
    return app.state


def check_origin(request):
    if (origin := request.headers.get("origin")) and origin not in get_settings().cors_origins:
        raise HTTPException(403, "This request origin is not allowed.")


async def current(state, owner, project, version=None):
    record = await state.studio_repository.find(owner, project)
    if not record:
        raise HTTPException(404, "Research project not found.")
    if version is not None and record["version"] != version:
        raise HTTPException(409, "Save the latest project version first.")
    return record


async def lookup(state, owner, project, run):
    await current(state, owner, project)
    if not (job := await state.orchestra_runs.find(owner, project, run)):
        raise HTTPException(404, "Writing run not found.")
    return job


@asynccontextmanager
async def studio_queue(app, user, job):
    admission = getattr(app, "ollama_admission", None)
    if not (admission and admission.owner_requests and job.get("requires_model")):
        yield
        return
    repository = app.orchestra_runs
    async with repository.admission_lock:
        existing = await repository.find(user.id, job["project"], job["_id"])
        if not existing or existing["status"] not in ("pending", "running"):
            if await repository.has_active_model_run(user.id):
                raise HTTPException(429, "You already have a writing job in progress.", headers={"Retry-After": "60"})
            if await repository.has_active_model_run():
                raise HTTPException(429, "The writing queue is full. Try again shortly.", headers={"Retry-After": "60"})
        yield


def public(job, details=False):
    result = {key: job[key] for key in ("status", "project_version", "cursor", "dispatches", "retry_count",
        "expected_dispatches", "request_limit", "token_limit", "reserved_tokens", "created", "updated")}
    result.update(id=job["_id"], task=job["request"]["task"], section_id=job["request"].get("section_id"), action=job["request"].get("action"),
                  reason=job.get("reason"), decision=job.get("decision"),
                  retry_at=job.get("ready_at") or job.get("retry_at"), stages=[row["role"] for row in job["stages"]],
                  stage_sections=[row.get("section") for row in job["stages"]],
                  stage_retries=[bool(row.get("retry")) for row in job["stages"]],
                  stage_actions=[row.get("action") for row in job["stages"]],
                  stage_attempts=[row.get("attempt") if row.get("attempt") is not None else row.get("originality_attempt")
                                  for row in job["stages"]])
    if job.get("progress"):
        result["progress"] = job["progress"]
    if details:
        result["artifacts"] = [
            {**row, "data": plain_artifact_data({key: value for key, value in row["data"].items() if key != "image_png"})}
            for row in job["artifacts"]]
    return result


@router.get("/orchestra/capabilities")
async def capabilities(request: Request, user: UserResponse = Depends(get_current_user)):
    app = state(request)
    transport = getattr(app, "orchestra_transport", None)
    hosted = hosted_studio(app)
    drafting = hosted[1].get("manuscript_generation") if hosted else None
    model_status = await run_in_threadpool(transport.model_status) if callable(getattr(transport, "model_status", None)) \
        and not drafting else "ready" if studio_model_available(app) else "unavailable"
    refine_transport = getattr(app, "refine_transport", None)
    refine_status = await run_in_threadpool(refine_transport.model_status) if refine_transport else model_status
    return {"upstream": UPSTREAM, "model_transport": studio_model_available(app), "model_status": model_status,
            "model_provider": "DeepSeek" if drafting else getattr(transport, "name", None),
            "model": drafting.model if drafting else getattr(transport, "model", None),
            "hosted_roles": sorted(hosted[1]) if hosted else [],
            "refine_model": getattr(refine_transport or transport, "model", None),
            "refine_model_status": refine_status,
            "pdf_export": compiler_available(get_settings().orchestra_latex_image, get_settings().orchestra_latex_socket)}


@router.get("/{project_id}/orchestra/runs")
async def list_runs(project_id: UUID, request: Request, user: UserResponse = Depends(get_current_user)):
    app = state(request)
    await current(app, user.id, str(project_id))
    rows = await app.orchestra_runs.list(user.id, str(project_id))
    return [public(row) for row in rows]


@router.post("/{project_id}/orchestra/runs", status_code=202)
async def start_run(project_id: UUID, body: StartRun, request: Request, user: UserResponse = Depends(get_current_user)):
    check_origin(request)
    if body.task == "claim_correction" and not get_settings().orchestra_ai_claim_correction_enabled:
        raise HTTPException(409, "Model-written correction proposals are experimental and disabled. Correct the claim manually.")
    if body.task == "originality_rewrite" and not get_settings().orchestra_originality_rewrite_proposals_enabled:
        raise HTTPException(409, "Suggested rewrites are turned off. Edit the passage in the section editor.")
    app, project = state(request), str(project_id)
    record = await current(app, user.id, project, body.version)
    if not record["project"].get("topic", "").strip():
        raise HTTPException(422, "Enter a research topic.")
    try:
        materials = body.materials or Materials.model_validate(record["project"].get("orchestraMaterials", {}))
    except ValueError:
        raise HTTPException(422, "Saved research materials are invalid.") from None
    body = body.model_copy(update={"materials": materials})
    data = snapshot(record["project"], materials.model_dump())
    local_grammar = body.task == "refine_text" and body.refine and body.refine.operation == "rewrite" and body.refine.mode == "grammar"
    papers = {} if local_grammar else await owned_papers(app.paper_repository, user.id, data["references"])
    try:
        if body.task == "figure":
            if not body.figure:
                raise WritingProviderError("figure_input_required")
            figure_data(body.figure.model_dump())
        transport = getattr(app, "orchestra_transport", None)
        configured = studio_provider(app)
        provider = configured if not local_grammar and (body.task != "figure" or (body.figure and body.figure.assisted)) else None
        job = new_job(user.id, project, record, body, papers, provider if isinstance(provider, str) else None)
    except WritingProviderError as exc:
        raise HTTPException(422, exc.category) from None
    if body.task in REUSABLE_TASKS:
        # The same request on unchanged content returns its saved (or still running) result, with no model call, so it
        # also works while the model is unavailable. A failed or rejected attempt is kept for the audit trail and the
        # request moves on to the next numbered attempt, which a later identical request then finds and reuses.
        base = job["_id"]
        for attempt in range(MAX_REUSE_ATTEMPTS):
            candidate = base if attempt == 0 else stable_hash([base, "attempt", attempt])
            existing = await app.orchestra_runs.find(user.id, project, candidate)
            if existing is None:
                job["_id"] = candidate
                break
            if existing.get("status") in {"failed", "cancelled"} or existing.get("decision") == "rejected":
                continue
            event("orchestra_job_reused", component="JOB REUSE", project_id=project, run_id=existing["_id"],
                  task=body.task, status=existing.get("status"))
            return public(existing, True)
        else:
            job["_id"] = stable_hash([base, job["created"]])
    if (job["requires_model"] and getattr(getattr(app, "ollama_admission", None), "admin_only", False) is True
            and user.role != "admin"):
        raise HTTPException(403, "Model-assisted writing is limited to pilot administrators.")
    hosted = hosted_studio(app)
    if job["requires_model"] and hosted and transport is None and (missing := required_hosted_routes(job) - set(hosted[1])):
        # Hosted-only Studio: a task whose model stages have no configured route is refused before any dispatch.
        raise HTTPException(503, "This task is not enabled for the hosted AI provider (" + ", ".join(sorted(missing)) + ").")
    refinement = getattr(app, "refine_transport", None) if body.task == "refine_text" else None
    if job["requires_model"] and refinement and not refinement.ready:
        raise HTTPException(503, "The configured refinement model is temporarily unavailable. Your original manuscript is safely saved.")
    if job["requires_model"] and not studio_model_available(app) and refinement is None:
        if (problem := getattr(app, "studio_model_problem", None)) and problem.startswith("ollama_"):
            raise HTTPException(503, f"Local AI is unavailable ({problem}).")
        raise HTTPException(503, "PaperOrchestra model access is disabled.")
    if body.task == "section_action" and not body.action:
        raise HTTPException(422, "Choose a section action.")
    if body.task == "section_action" and body.action == "improve":
        section = next((row for row in record["project"].get("sections", []) if row.get("id") == body.section_id), None)
        revision = ((section or {}).get("generated") or {}).get("revision") or {}
        if (section and revision.get("status") == "reverted"
                and revision.get("bodyHash") == sha256(section.get("body", "").encode()).hexdigest()[:24]):
            # The last attempt on this exact text could not improve it without losing verified information.
            raise HTTPException(409, "Improve writing already found no safe improvement for this text. Edit the section "
                                     "or use Regenerate instead.")
    if body.task in {"literature", "manuscript", "verify", "verify_manuscript", "assist", "section_action",
                     "claim_correction", "originality_rewrite"} and not papers:
        raise HTTPException(422, "Approve at least one indexed source first.")
    capacities = [route.max_input_tokens + route.max_output_tokens for route in (hosted[1].values() if hosted else [])]
    capacities += [transport.request_capacity] if transport is not None and hasattr(transport, "request_capacity") else []
    max_tokens = max(capacities) if job.get("provider") and capacities else CALL_TOKEN_RESERVATION
    if job["expected_dispatches"] > body.request_limit or job["expected_dispatches"] * max_tokens > body.token_limit:
        raise HTTPException(422, "The requested job exceeds its request or token budget.")
    job["request_id"] = request_id.get()
    async with studio_queue(app, user, job):
        job = await app.orchestra_runs.create(job)
    event("orchestra_job_start", component="JOB START", project_id=project, run_id=job["_id"],
          task=body.task, source_count=len(papers), expected_dispatches=job["expected_dispatches"])
    return public(job, True)


@router.get("/{project_id}/orchestra/runs/{run}")
async def get_run(project_id: UUID, run: str, request: Request, user: UserResponse = Depends(get_current_user)):
    return public(await lookup(state(request), user.id, str(project_id), run), True)


@router.post("/{project_id}/orchestra/runs/{run}/cancel")
async def cancel(project_id: UUID, run: str, request: Request, user: UserResponse = Depends(get_current_user)):
    check_origin(request)
    app, project = state(request), str(project_id)
    await lookup(app, user.id, project, run)
    if not await app.orchestra_runs.cancel(user.id, project, run):
        raise HTTPException(409, "This run cannot be cancelled.")
    return public(await lookup(app, user.id, project, run), True)


@router.post("/{project_id}/orchestra/runs/{run}/retry")
async def retry(project_id: UUID, run: str, request: Request, user: UserResponse = Depends(get_current_user)):
    check_origin(request)
    app, project = state(request), str(project_id)
    job = await lookup(app, user.id, project, run)
    await current(app, user.id, project, job["project_version"])
    async with studio_queue(app, user, job):
        if not await app.orchestra_runs.retry(user.id, project, run):
            raise HTTPException(409, "This run is not eligible to resume yet.")
    return public(await lookup(app, user.id, project, run), True)


@router.post("/{project_id}/orchestra/runs/{run}/review")
async def review(project_id: UUID, run: str, body: RunReview, request: Request, user: UserResponse = Depends(get_current_user)):
    check_origin(request)
    app, project = state(request), str(project_id)
    job = await lookup(app, user.id, project, run)
    await current(app, user.id, project, body.version)
    if body.decision == "accepted" and job["request"]["task"] == "refine_text":
        raise HTTPException(409, "Apply refined text through Refine & Polish, where it is checked again before saving.")
    if body.decision == "accepted":
        if body.version != job["project_version"]:
            raise HTTPException(409, "Research context changed. Prepare a new run.")
        papers = await owned_papers(app.paper_repository, user.id, job["snapshot"]["references"])
        if not source_versions_match(job["source_versions"], papers):
            raise HTTPException(409, "Indexed evidence changed. Prepare a new run.")
    correction = await review_correction(app, user.id, project, run, job, body)
    correction = correction or await review_rewrite(app, user.id, project, run, job, body)
    partial = job["status"] in {"failed", "cancelled"} and job["request"]["task"] == "manuscript" and any(
        row["role"] == "verify" and row["data"].get("claims") and
        all(claim["status"] == "Supported" and claim.get("support") for claim in row["data"]["claims"])
        for row in job["artifacts"]
    )
    if not await app.orchestra_runs.review(user.id, project, run, body.decision, job["project_version"], partial=partial):
        raise HTTPException(409, "This run is not awaiting review.")
    result = public(await lookup(app, user.id, project, run), True)
    return {**result, "correction": correction} if correction else result


async def save_checked(app, owner, project_id, record, updated):
    try:
        return await app.studio_repository.save(owner, project_id, record["version"], updated)
    except (ProjectConflict, ProjectDeleted):
        raise HTTPException(409, "The manuscript changed. Review the proposal again.") from None


async def review_correction(app, owner, project_id, run, job, body):
    """Apply an approved claim correction, or record its rejection. Anything stale stays unapplied."""
    proposal = next((row["data"] for row in job["artifacts"] if row["role"] == "claim_correction"), None)
    if job["request"]["task"] != "claim_correction" or job["status"] != "awaiting_review" or not proposal:
        return None
    if proposal.get("status") != "proposed":
        if body.decision == "accepted":
            raise HTTPException(409, "There is no supported correction to apply.")
        return None
    record = await current(app, owner, project_id, body.version)
    updated = deepcopy(record["project"])
    if body.decision == "rejected":
        record_rejection(updated, proposal, run)
        await save_checked(app, owner, project_id, record, updated)
        event("CLAIM_CORRECTION_REJECTED", project_id=project_id, run_id=run)
        return {"status": "rejected"}
    claim = next((row for row in updated.get("claims", []) if row["id"] == proposal["claim_id"]), {})
    try:
        entry = apply_correction(updated, proposal, run, source_profiles(updated).get(claim.get("sourceId"), ("", "")))
    except StaleProposal as exc:
        event("CLAIM_CORRECTION_STALE", project_id=project_id, run_id=run, reason=str(exc))
        raise HTTPException(409, "The manuscript or its evidence changed after this proposal. Request a new proposal.") from None
    version = await save_checked(app, owner, project_id, record, updated)
    originality = None
    if getattr(app, "originality_reports", None):
        # The similarity report is rechecked on the corrected manuscript; it never decides the scientific issue.
        report = await originality_check(app, owner, project_id, {"project": updated, "version": version},
                                         trigger="correction_applied", run_id=run)
        originality = {"status": report["status"], "adjusted_similarity": report["metrics"].get("adjusted_similarity"),
                       "open_issues": report["summary"]["open_issues"]}
    event("CLAIM_CORRECTION_APPLIED", project_id=project_id, run_id=run, evidence_recheck=entry["evidenceRecheck"]["status"])
    return {"status": "applied", "version": version, "evidence_recheck": entry["evidenceRecheck"],
            "scientific": scientific_gate(updated), "originality": originality}


async def review_rewrite(app, owner, project_id, run, job, body):
    """Apply an approved section rewrite, or record its rejection. A stale proposal is never applied."""
    result = next((row["data"] for row in job["artifacts"] if row["role"] == "originality_rewrite"), None)
    if job["request"]["task"] != "originality_rewrite" or job["status"] != "awaiting_review" or not result:
        return None
    proposal = result.get("proposal") if result.get("accepted") else None
    if not proposal:
        if body.decision == "accepted":
            raise HTTPException(409, "There is no checked replacement to apply.")
        return {"status": "closed"}
    record = await current(app, owner, project_id, body.version)
    updated = deepcopy(record["project"])
    if body.decision == "rejected":
        event("ORIGINALITY_REWRITE_REJECTED", project_id=project_id, run_id=run, section_id=proposal["section_id"])
        return {"status": "rejected"}
    section = next((row for row in updated.get("sections", []) if row.get("id") == proposal["section_id"]), None)
    claims = {row["id"]: row for row in updated.get("claims", [])}
    if (not section or section.get("body") != proposal["section_before"]
            or any(claim_id not in claims or current_hash(claims[claim_id]) != digest
                   for claim_id, digest in proposal["replaced_claims"].items())):
        event("ORIGINALITY_REWRITE_STALE", project_id=project_id, run_id=run, section_id=proposal["section_id"])
        raise HTTPException(409, "The section changed after this rewrite was proposed. Request a new rewrite.")
    snapshot_section(updated, section["id"], run)  # the previous version stays restorable
    section["body"] = proposal["section_after"]
    updated["claims"] = [row for row in updated["claims"] if row["id"] not in proposal["replaced_claims"]] + proposal["claims"]
    version = await save_checked(app, owner, project_id, record, updated)
    originality = None
    if getattr(app, "originality_reports", None):
        report = await originality_check(app, owner, project_id, {"project": updated, "version": version},
                                         trigger="rewrite_applied", run_id=run)
        originality = {"status": report["status"], "adjusted_similarity": report["metrics"].get("adjusted_similarity"),
                       "open_issues": report["summary"]["open_issues"]}
    event("ORIGINALITY_REWRITE_APPLIED", project_id=project_id, run_id=run, section_id=section["id"])
    return {"status": "applied", "version": version, "originality": originality}


@router.post("/{project_id}/scientific-issues/{issue_id}")
async def decide_issue(project_id: UUID, issue_id: str, body: IssueDecision, request: Request,
                       user: UserResponse = Depends(get_current_user)):
    """The author keeps a flagged claim after checking it against the source; the note is kept in the audit."""
    check_origin(request)
    app, project = state(request), str(project_id)
    record = await current(app, user.id, project, body.version)
    updated = deepcopy(record["project"])
    try:
        entry = confirm_issue(updated, issue_id[:64], " ".join(body.note.split()))
    except StaleProposal:
        raise HTTPException(409, "This issue is no longer open.") from None
    version = await save_checked(app, user.id, project, record, updated)
    event("SCIENTIFIC_ISSUE_CONFIRMED", project_id=project, issue_id=issue_id[:64])
    return {"version": version, "audit": entry, "scientific": scientific_gate(updated)}


async def _approved_source(app, owner, project, source_id):
    """One of the project's approved, indexed sources; never a source outside the project."""
    approved = set(project.get("approved", []))
    source = next((row for row in project.get("candidates", []) if row.get("id") == source_id and source_id in approved), None)
    if not source or not source.get("paperId"):
        raise HTTPException(422, "Cite one of the project's approved sources with an indexed PDF.")
    paper = (await owned_project_papers(app.paper_repository, owner, {"candidates": [source], "approved": [source_id]})).get(source["paperId"])
    if not paper or not paper.get("chunk_count"):
        raise HTTPException(422, "This source has no indexed full text to check against.")
    return source, paper


def _target(project, issue_id=None, claim_id=None):
    """The claim to correct, and the open scientific issue it belongs to when addressed through one."""
    if issue_id is not None:
        issue = next((row for row in open_issues(project) if row["id"] == issue_id), None)
        if issue is None:
            raise HTTPException(409, "This issue is no longer open.")
        claim_id = issue["claimId"]
    else:
        issue = None
    claim = next((row for row in project.get("claims", []) if row.get("id") == claim_id), None)
    if claim is None:
        raise HTTPException(409, "This statement is no longer in the manuscript.")
    stored = issue.get("reviewPassages", []) if issue else [
        {"passage_id": row["id"], "source_id": row.get("sourceId"), "locator": str(row.get("locator") or ""),
         "quote": row.get("text", "")[:850]} for row in claim_passages(claim)]
    return issue, claim, stored


def _passage_view(row, source, paper):
    metadata = paper.get("publication_identity") or {}
    return {**row, "identity": metadata.get("status") or "library_record", "version": index_version(paper),
            "title": metadata.get("title") or source.get("title") or "", "paperId": source["paperId"]}


async def _evidence(request, user, project_id, body, issue_id=None, claim_id=None):
    check_origin(request)
    app, project = state(request), str(project_id)
    record = await app.studio_repository.find(user.id, project)
    if not record:
        raise HTTPException(404, "Project not found.")
    _, _, stored = _target(record["project"], issue_id, claim_id)
    source, paper = await _approved_source(app, user.id, record["project"], body.source_id)
    rows = await run_in_threadpool(source_passages, app.ingestion_service, user.id, source["paperId"], paper, source["id"], body.text,
                                   [row["passage_id"] for row in stored])
    ranked = review_passages(body.text, rows.values(), limit=6)
    seen, passages = set(), []
    for row in [*[row for row in stored if row.get("source_id") == source["id"]], *ranked]:
        if row["passage_id"] in seen or row["passage_id"] not in rows:
            continue
        seen.add(row["passage_id"])
        passage = rows[row["passage_id"]]
        passages.append({"passage_id": passage["id"], "source_id": source["id"], "paper_id": source["paperId"],
                         "locator": passage["locator"], "page": int(passage["locator"]) if passage["locator"].isdecimal() else None,
                         "quote": row["quote"], "text": passage["text"]})
    return {"source_id": source["id"], "title": _passage_view({}, source, paper)["title"], "passages": passages}


async def _correct(request, user, project_id, body, issue_id=None, claim_id=None):
    """Apply the author's own corrected statement and citation once it passes the deterministic evidence rules.

    The passage text is read from the index on the server; the browser only names it. ``apply=False`` returns the
    resulting section without saving. A statement that fails the rules is not applied, and the failed check is kept in
    the audit. Similarity is rechecked after a change.
    """
    check_origin(request)
    app, project = state(request), str(project_id)
    record = await current(app, user.id, project, body.version)
    updated = deepcopy(record["project"])
    issue, claim, stored = _target(updated, issue_id, claim_id)
    source, paper = await _approved_source(app, user.id, updated, body.source_id)
    rows = await run_in_threadpool(source_passages, app.ingestion_service, user.id, source["paperId"], paper, source["id"], body.text,
                                   [row["passage_id"] for row in stored] + [body.passage_id])
    passage = rows.get(body.passage_id)
    if passage is None and body.passage_id in {row["passage_id"] for row in stored}:
        raise HTTPException(409, "The source index changed. Look up the evidence again.")
    if passage is None:
        raise HTTPException(422, "Choose a passage from this approved source.")
    profile = source_profiles(updated).get(source["id"], ("", ""))
    view = _passage_view(passage, source, paper)
    try:
        if issue is not None:
            result = manual_correction(updated, issue["id"], body.claim_hash, body.text, view, profile, apply=body.apply)
        else:
            result = correct_claim(updated, claim["id"], body.claim_hash, body.text, view, profile, apply=body.apply)
    except InvalidStatement as exc:
        message = {"nothing_changed": "Write one complete sentence that changes the claim or its citation.",
                   "author_text": "This is your own text. Edit it directly in Write."}.get(str(exc), "Write one complete sentence of at most 600 characters.")
        raise HTTPException(422, message) from None
    except StaleProposal:
        event("SCIENTIFIC_CORRECTION_STALE", project_id=project, claim_id=claim["id"])
        raise HTTPException(409, "The statement changed after you opened it. Review it again.") from None
    if result["status"] == "ready":
        return {"status": "ready", "version": record["version"], "preview": result["preview"], "scientific": scientific_gate(updated)}
    if result["status"] != "applied" and not body.apply:
        # A failed check while drafting changes nothing and is not an attempt to apply; it is not written to the audit.
        return {"status": result["status"], "rules": result["rules"], "citation": result["citation"], "version": record["version"],
                "scientific": scientific_gate(updated)}
    if result["status"] != "applied":
        entry = record_check_failure(updated, claim, body.text, result)
        version = await save_checked(app, user.id, project, record, updated)
        event("SCIENTIFIC_CORRECTION_CHECK_FAILED", project_id=project, claim_id=claim["id"], rules=",".join(result["rules"]))
        return {"status": result["status"], "rules": result["rules"], "citation": result["citation"], "version": version,
                "audit": entry, "scientific": scientific_gate(updated)}
    version = await save_checked(app, user.id, project, record, updated)
    originality = None
    if getattr(app, "originality_reports", None):
        report = await originality_check(app, user.id, project, {"project": updated, "version": version},
                                         trigger="manual_correction", run_id=result["run_id"])
        originality = {"status": report["status"], "adjusted_similarity": report["metrics"].get("adjusted_similarity"),
                       "open_issues": report["summary"]["open_issues"]}
    event("SCIENTIFIC_CORRECTION_APPLIED", project_id=project, claim_id=claim["id"],
          evidence_recheck=result["audit"]["evidenceRecheck"]["status"])
    return {"status": "applied", "version": version, "audit": result["audit"],
            "scientific": scientific_gate(updated), "originality": originality}


@router.post("/{project_id}/scientific-issues/{issue_id}/evidence")
async def issue_evidence(project_id: UUID, issue_id: str, body: EvidenceLookup, request: Request,
                         user: UserResponse = Depends(get_current_user)):
    """Exact passages of an approved source near the author's statement, with their PDF pages. No model call."""
    return await _evidence(request, user, project_id, body, issue_id=issue_id[:64])


@router.post("/{project_id}/scientific-issues/{issue_id}/correction")
async def correct_issue(project_id: UUID, issue_id: str, body: ManualCorrection, request: Request,
                        user: UserResponse = Depends(get_current_user)):
    return await _correct(request, user, project_id, body, issue_id=issue_id[:64])


@router.post("/{project_id}/claims/{claim_id}/evidence")
async def claim_evidence(project_id: UUID, claim_id: str, body: EvidenceLookup, request: Request,
                         user: UserResponse = Depends(get_current_user)):
    """Passages for rewording a cited statement behind a similarity match, with their PDF pages. No model call."""
    return await _evidence(request, user, project_id, body, claim_id=claim_id[:80])


@router.post("/{project_id}/claims/{claim_id}/correction")
async def correct_statement(project_id: UUID, claim_id: str, body: ManualCorrection, request: Request,
                            user: UserResponse = Depends(get_current_user)):
    """Reword a cited statement (for example behind a similarity match) and keep its evidence link."""
    return await _correct(request, user, project_id, body, claim_id=claim_id[:80])


@router.get("/{project_id}/orchestra/runs/{run}/figure")
async def figure(project_id: UUID, run: str, request: Request, user: UserResponse = Depends(get_current_user)):
    job = await lookup(state(request), user.id, str(project_id), run)
    data = next((item["data"] for item in job["artifacts"] if item["role"] == "figure"), None)
    if not data:
        raise HTTPException(404, "Figure not found.")
    return Response(base64.b64decode(data["image_png"]), media_type="image/png", headers={"Cache-Control": "private, no-store"})


@router.get("/{project_id}/orchestra/reference-status")
async def reference_status(project_id: UUID, request: Request, user: UserResponse = Depends(get_current_user)):
    """Current publication status of each cited source, read from the Library records (no provider or model call). The
    saved bibliography records the status at writing time; an author may since have re-checked a paper or chosen its
    edition, and final export already uses the current status."""
    app, project_id = state(request), str(project_id)
    project = (await current(app, user.id, project_id))["project"]
    cited = {row.get("sourceId") for row in project.get("references") or []}
    sources = [{"id": row["id"], "paperId": row.get("paperId")} for row in project.get("candidates", [])
               if row["id"] in cited and row.get("paperId")][:100]
    metadata = await owned_papers(app.paper_repository, user.id, sources)
    rows = {}
    for source in sources:
        identity = (metadata.get(source["paperId"]) or {}).get("publication_identity") or {}
        rows[source["id"]] = {"paperId": source["paperId"], "status": identity.get("status"),
                              "reason_code": identity.get("reason_code"),
                              "verified": identity.get("status") in VERIFIED_IDENTITIES}
    return {"references": rows}


@router.post("/{project_id}/orchestra/export")
async def export(project_id: UUID, body: ExportRequest, request: Request, user: UserResponse = Depends(get_current_user)):
    check_origin(request)
    app, project_id = state(request), str(project_id)
    saved = await current(app, user.id, project_id, body.version)
    project = saved["project"]
    references = [{"id": row["id"], "paperId": row.get("paperId")} for row in project["candidates"]
                  if row["id"] in project["approved"]][:100]
    metadata = await owned_papers(app.paper_repository, user.id, references)
    figures = []
    wide = set((project.get("publication") or {}).get("full_width_figures") or [])
    for run in dict.fromkeys(body.figures):
        job = await lookup(app, user.id, project_id, run)
        item = next((row["data"] for row in job["artifacts"] if row["role"] == "figure"), None)
        if job.get("decision") != "accepted" or not item:
            raise HTTPException(409, "Review each figure before including it.")
        figures.append(({**item, "span": "full" if run in wide else "column"}, base64.b64decode(item["image_png"])))
    formatted = PUBLICATION_PROFILES[body.venue]["renderer"] in {"ieee", "lncs"}
    if formatted and body.format == "docx":
        # A Word file is only called IEEE or LNCS formatted when it comes from a validated Word template; none is bundled.
        raise HTTPException(422, "DOCX export is not available in IEEE or LNCS format. Export PDF or LaTeX, or choose General Article for DOCX.")
    revision = manuscript_revision(project, saved["version"])
    try:
        if body.format == "docx":
            content = manuscript_docx(project, metadata, figures, body.disclosure, body.citation_style, body.allow_unverified_draft)
            media, filename = "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "manuscript.docx"
        elif body.format == "markdown":
            content = manuscript_markdown(project, metadata, body.disclosure, body.citation_style, body.allow_unverified_draft)
            media, filename = "text/markdown; charset=utf-8", "manuscript.md"
        elif formatted:
            files, _ = render_latex(project, metadata, body.venue, figures, body.disclosure, body.citation_style,
                                    body.allow_unverified_draft, revision)
        else:
            files = manuscript_files(project, metadata, body.venue, figures, body.disclosure, body.citation_style,
                                     body.allow_unverified_draft)
        if body.format == "pdf":
            settings = get_settings()
            try:
                async with compile_queue(app, settings).slot():
                    content = await run_in_threadpool(compile_pdf, files, settings.orchestra_latex_image,
                                                      settings.orchestra_latex_workdir or None,
                                                      service_socket=settings.orchestra_latex_socket)
            except CompileQueueFull:
                raise HTTPException(429, "A PDF is already compiling.", headers={"Retry-After": "30"}) from None
            media, filename = "application/pdf", "manuscript.pdf"
        elif body.format == "archive":
            content, media, filename = archive(files), "application/zip", "manuscript-source.zip"
        elif body.format in {"latex", "bibtex"}:
            filename = "manuscript.tex" if body.format == "latex" else "references.bib"
            content, media = files[filename], "text/plain"
    except UnverifiedReferences as exc:
        event("orchestra_export", component="MANUSCRIPT EXPORT", project_id=project_id, outcome="blocked",
              reason=exc.category, unverified_count=len(exc.references))
        raise HTTPException(422, {"code": exc.category, "references": exc.references,
                                  "message": "Some cited sources have unverified publication metadata."}) from None
    except WritingProviderError as exc:
        event("orchestra_export", component="MANUSCRIPT EXPORT", project_id=project_id, outcome="failed", reason=exc.category)
        raise HTTPException(422, exc.category) from None
    verification, unresolved = verification_state(project)
    draft_references = len(unverified_records(reference_records(with_claim_citations(project), metadata, True))) \
        if body.allow_unverified_draft else 0
    if draft_references:
        verification = "incomplete"
    event("orchestra_export", component="MANUSCRIPT EXPORT", project_id=project_id, outcome="complete", format=body.format,
          verification=verification, unresolved_count=unresolved, unverified_reference_count=draft_references)
    return Response(content, media_type=media, headers={"Content-Disposition": f'attachment; filename="{filename}"',
                                                        "Cache-Control": "private, no-store",
                                                        "X-CiteWise-Verification": verification,
                                                        "X-CiteWise-Unverified": str(unresolved),
                                                        "X-CiteWise-Unverified-References": str(draft_references),
                                                        "X-CiteWise-Revision": f"{revision['version']}:{revision['fingerprint'][:16]}"})
