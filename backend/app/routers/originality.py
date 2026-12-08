"""Originality review of a Studio manuscript: deterministic checks, reports and recorded review decisions."""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..config import get_settings
from ..dependencies import get_current_user
from ..models import UserResponse
from ..services.originality import EXAMPLE_POLICY, POLICY_LIMITS, STATUS_LABELS, resolve_policy
from ..services.originality_service import public_report, run_check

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
    return public_report(report, record["project"])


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
