"""Originality review of a Studio manuscript: deterministic checks, reports and recorded review decisions."""
from copy import deepcopy
from typing import Literal
from uuid import UUID

from starlette.concurrency import run_in_threadpool
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..config import get_settings
from ..dependencies import get_current_user
from ..models import UserResponse
from ..services.originality import EXAMPLE_POLICY, POLICY_LIMITS, STATUS_LABELS, resolve_policy
from ..services.originality_document import originality_document, originality_pdf_bundle, report_filename
from ..services.compile_queue import CompileQueueFull, compile_queue
from ..services.orchestra_compiler import compile_pdf, compiler_available
from ..services.writing_errors import WritingProviderError
from ..services.originality_service import owned_project_papers, public_report, run_check
from ..services.claim_correction import record_issues, scientific_gate
from ..services.orchestra_materials import snapshot
from ..services.orchestra_runs import originality_targets, preflight_claims, source_profiles
from ..services.revision_evidence import prepare_revision_evidence
from ..repositories.studio_projects import ProjectConflict, ProjectDeleted
from ..telemetry import event

router = APIRouter(prefix="/api/v1/studio/projects", tags=["originality"])


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    overall_threshold: float | None = Field(default=None, ge=POLICY_LIMITS["overall_threshold"][0], le=POLICY_LIMITS["overall_threshold"][1])
    section_threshold: float | None = Field(default=None, ge=POLICY_LIMITS["section_threshold"][0], le=POLICY_LIMITS["section_threshold"][1])
    min_span_words: int | None = Field(default=None, ge=POLICY_LIMITS["min_span_words"][0], le=POLICY_LIMITS["min_span_words"][1])
    exact_copy_severity: Literal["high", "medium", "low"] | None = None
    missing_attribution_severity: Literal["high", "medium", "low"] | None = None
    exclude_quotes: bool | None = None
    exclude_bibliography: bool | None = None
    exclude_terminology: bool | None = None
    max_revision_attempts: int | None = Field(default=None, ge=0, le=POLICY_LIMITS["max_revision_attempts"][1])
    required_coverage: float | None = Field(default=None, ge=0, le=1)
    # Author opt-in: compare with open-access publications found by a topic search (only topic keywords are sent).
    external_discovery: bool | None = None
    external_limit: int | None = Field(default=None, ge=1, le=10)


class RunCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    policy: Policy | None = None
    force: bool = False


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    decision: Literal["resolved", "dismissed", "open"]
    reason: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def reason_for_dismissal(self):
        if self.decision == "dismissed" and len(self.reason) < 3:
            raise ValueError("A reason is required to dismiss a match.")
        return self


def state(request):
    app = request.app
    if getattr(app.state, "demo_mode", False) or not getattr(app.state, "originality_reports", None):
        raise HTTPException(503, "Originality review is unavailable in this workspace.")
    return app.state


def check_origin(request):
    if (origin := request.headers.get("origin")) and origin not in get_settings().cors_origins:
        raise HTTPException(403, "This request origin is not allowed.")


async def project_record(state, owner, project_id, version=None):
    record = await state.studio_repository.find(owner, project_id)
    if not record:
        raise HTTPException(404, "Research project not found.")
    if version is not None and record["version"] != version:
        raise HTTPException(409, "Save the latest project version first.")
    return record


@router.get("/originality/policy")
async def example_policy(user: UserResponse = Depends(get_current_user)):
    return {"policy": EXAMPLE_POLICY, "limits": POLICY_LIMITS, "statuses": STATUS_LABELS}


@router.get("/{project_id}/originality")
async def latest_report(project_id: UUID, request: Request, user: UserResponse = Depends(get_current_user)):
    app = state(request)
    record = await project_record(app, user.id, str(project_id))
    report = await app.originality_reports.latest(user.id, str(project_id))
    return public_report(report, record["project"])


@router.get("/{project_id}/originality/report.md")
async def download_report(project_id: UUID, request: Request, user: UserResponse = Depends(get_current_user)):
    document, filename = await stored_report_document(state(request), user.id, str(project_id))
    return report_attachment(document, filename, "text/markdown; charset=utf-8")


@router.post("/{project_id}/originality/report.pdf")
async def download_pdf_report(project_id: UUID, request: Request, user: UserResponse = Depends(get_current_user)):
    check_origin(request)
    app = state(request)
    document, filename = await stored_report_document(app, user.id, str(project_id))
    settings = get_settings()
    socket = settings.orchestra_latex_socket
    if not socket or not compiler_available(settings.orchestra_latex_image, socket):
        raise HTTPException(503, "The restricted PDF compiler is unavailable. Download Markdown instead.")
    try:
        async with compile_queue(app, settings).slot():
            pdf = await run_in_threadpool(compile_pdf, originality_pdf_bundle(document),
                                          settings.orchestra_latex_image, service_socket=socket)
    except CompileQueueFull:
        raise HTTPException(429, "The PDF compiler is busy. Try again shortly.", headers={"Retry-After": "30"}) from None
    except WritingProviderError:
        raise HTTPException(503, "The PDF compiler could not finish this report. Download Markdown instead.") from None
    return report_attachment(pdf, filename.removesuffix(".md") + ".pdf", "application/pdf")


async def stored_report_document(app, owner, project_id):
    record = await project_record(app, owner, project_id)
    report = await app.originality_reports.latest(owner, project_id)
    if not report:
        raise HTTPException(404, "Check the manuscript before downloading a report.")
    body = public_report(report, record["project"])
    history = await app.originality_reports.history(owner, project_id)
    return originality_document(body, record["project"], history), report_filename(record["project"])


def report_attachment(document, filename, media_type):
    return Response(document, media_type=media_type, headers={"Content-Disposition": f'attachment; filename="{filename}"',
                                                            "Cache-Control": "private, no-store",
                                                            "X-Content-Type-Options": "nosniff"})


@router.get("/{project_id}/originality/history")
async def report_history(project_id: UUID, request: Request, user: UserResponse = Depends(get_current_user)):
    app = state(request)
    await project_record(app, user.id, str(project_id))
    rows = await app.originality_reports.history(user.id, str(project_id))
    return [{"id": row["_id"], "created": row["created"], "status": row["status"], "attempt": row.get("attempt", 0),
             "trigger": row.get("trigger"), "project_version": row.get("project_version"), "run_id": row.get("run_id"),
             "adjusted_similarity": (row.get("metrics") or {}).get("adjusted_similarity"),
             "raw_similarity": (row.get("metrics") or {}).get("raw_similarity"),
             "open_issues": (row.get("summary") or {}).get("open_issues")} for row in rows]


@router.post("/{project_id}/originality")
async def check(project_id: UUID, body: RunCheck, request: Request, user: UserResponse = Depends(get_current_user)):
    check_origin(request)
    app = state(request)
    record = await project_record(app, user.id, str(project_id), body.version)
    overrides = body.policy.model_dump(exclude_none=True) if body.policy else None
    resolve_policy(overrides)  # validates and clamps
    report = await run_check(app, user.id, str(project_id), record, policy_overrides=overrides, force=body.force)
    scientific = await review_flagged_claims(app, user.id, str(project_id), record, report)
    return {**public_report(report, scientific.pop("project", record["project"])), "scientific": scientific}


async def review_flagged_claims(app, owner, project_id, record, report):
    """Run the deterministic evidence preflight (no model call) on claims behind flagged passages and record open
    scientific issues. Review-only releases need this here: no automatic revision run will do it."""
    project = record["project"]
    if report["status"] != "revision_required" or not getattr(app, "ingestion_service", None):
        return {"recorded": 0, "open": scientific_gate(project)["open"]}
    checked = preflight_claims(project, originality_targets(project, report))
    if not checked:
        return {"recorded": 0, "open": scientific_gate(project)["open"]}
    papers = await owned_project_papers(app.paper_repository, owner, project)
    _, checks = await run_in_threadpool(prepare_revision_evidence, app.ingestion_service, owner, snapshot(project, {}), papers,
                                        checked, source_profiles(project))
    updated = deepcopy(project)
    recorded = record_issues(updated, checks, report["_id"])
    if not recorded:
        return {"recorded": 0, "open": scientific_gate(project)["open"]}
    try:
        version = await app.studio_repository.save(owner, project_id, record["version"], updated)
    except (ProjectConflict, ProjectDeleted):
        # The author saved in the meantime; the next check records the issues against the newer version.
        return {"recorded": 0, "open": scientific_gate(project)["open"], "deferred": True}
    event("SCIENTIFIC_ISSUES_RECORDED", project_id=project_id, recorded=recorded, checked=len(checked))
    return {"recorded": recorded, "open": scientific_gate(updated)["open"], "version": version, "project": updated}


@router.post("/{project_id}/originality/{report_id}/matches/{match_id}")
async def decide(project_id: UUID, report_id: str, match_id: str, body: Decision, request: Request,
                 user: UserResponse = Depends(get_current_user)):
    check_origin(request)
    app = state(request)
    await project_record(app, user.id, str(project_id))
    if len(report_id) > 64 or len(match_id) > 64:
        raise HTTPException(404, "Match not found.")
    if not await app.originality_reports.decide(user.id, str(project_id), report_id, match_id, body.decision, body.reason, user.id):
        raise HTTPException(404, "Match not found.")
    report = await app.originality_reports.find(user.id, str(project_id), report_id)
    record = await project_record(app, user.id, str(project_id))
    return public_report(report, record["project"])
