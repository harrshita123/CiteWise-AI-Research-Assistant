"""Publication formatting workspace: template registry, formatted preview and validation. No model calls."""
import base64
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import Response

from ..config import get_settings
from ..dependencies import get_current_user
from ..models import UserResponse
from ..services.claim_correction import scientific_gate
from ..services.compile_queue import CompileQueueFull
from ..services.formatting_service import format_manuscript, originality_gate, public_artifact
from ..services.orchestra_compiler import compiler_available
from ..services.writing_errors import WritingProviderError
from ..services.orchestra_export import UnverifiedReferences
from ..services.orchestra_runs import owned_papers
from ..services.publication_templates import TEMPLATE_IDS, manuscript_revision, public_profiles
from ..telemetry import event

router = APIRouter(prefix="/api/v1/studio/projects", tags=["formatting"])
Template = Literal["article", "ieee_conference", "springer_lncs", "cvpr2025", "iclr2025"]
FORMATTED = {"article", "ieee_conference", "springer_lncs"}


class FormatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    template: Template
    citation_style: Literal["numeric", "none"] = "numeric"
    allow_unverified_draft: bool = False
    final: bool = False
    disclosure: str = Field(default="", max_length=600)
    figures: list[str] = Field(default_factory=list, max_length=8)
    # Without an explicit list, every figure the author accepted is included.
    include_accepted_figures: bool = True


def state(request):
    app = request.app
    if getattr(app.state, "demo_mode", False) or not getattr(app.state, "formatting_artifacts", None):
        raise HTTPException(503, "Publication formatting is unavailable in this workspace.")
    return app.state


def check_origin(request):
    if (origin := request.headers.get("origin")) and origin not in get_settings().cors_origins:
        raise HTTPException(403, "This request origin is not allowed.")


async def project_record(app, owner, project_id, version=None):
    record = await app.studio_repository.find(owner, project_id)
    if not record:
        raise HTTPException(404, "Research project not found.")
    if version is not None and record["version"] != version:
        raise HTTPException(409, "Save the latest project version first.")
    return record


@router.get("/publication-templates")
async def templates(user: UserResponse = Depends(get_current_user)):
    settings = get_settings()
    return {"templates": public_profiles(), "pdf_preview": compiler_available(settings.orchestra_latex_image, settings.orchestra_latex_socket),
            "note": "Templates follow the publisher's files; CiteWise does not certify acceptance or compliance."}


@router.post("/{project_id}/format")
async def format_project(project_id: UUID, body: FormatRequest, request: Request, user: UserResponse = Depends(get_current_user)):
    check_origin(request)
    app, project_id = state(request), str(project_id)
    if body.template not in FORMATTED:
        raise HTTPException(422, "Use Export for this template; the formatting preview supports General Article, IEEE Conference and Springer LNCS.")
    record = await project_record(app, user.id, project_id, body.version)
    project = record["project"]
    references = [{"id": row["id"], "paperId": row.get("paperId")} for row in project.get("candidates", [])
                  if row["id"] in project.get("approved", [])][:100]
    metadata = await owned_papers(app.paper_repository, user.id, references)
    figures = []
    run_ids = list(dict.fromkeys(body.figures))
    if not run_ids and body.include_accepted_figures and getattr(app, "orchestra_runs", None):
        run_ids = [row["_id"] for row in await app.orchestra_runs.accepted_figures(user.id, project_id)]
    wide = set((project.get("publication") or {}).get("full_width_figures") or [])
    for run in run_ids:
        job = await app.orchestra_runs.find(user.id, project_id, run) if getattr(app, "orchestra_runs", None) else None
        item = next((row["data"] for row in (job or {}).get("artifacts", []) if row["role"] == "figure"), None)
        if not job or job.get("decision") != "accepted" or not item:
            raise HTTPException(409, "Review each figure before including it.")
        figures.append(({**item, "span": "full" if run in wide else "column"}, base64.b64decode(item["image_png"])))
    try:
        artifact = await format_manuscript(app, get_settings(), user.id, project_id, record, metadata, body.template,
                                           citation_style=body.citation_style, allow_unverified=body.allow_unverified_draft,
                                           disclosure=body.disclosure, figures=figures, final=body.final)
    except UnverifiedReferences as exc:
        raise HTTPException(422, {"code": exc.category, "references": exc.references,
                                  "message": "Some cited sources have unverified publication metadata."}) from None
    except CompileQueueFull:
        raise HTTPException(429, "Several documents are already being typeset. Try again in a minute.", headers={"Retry-After": "30"}) from None
    except WritingProviderError as exc:
        raise HTTPException(422, exc.category) from None
    return public_artifact(artifact, project, record["version"])


@router.get("/{project_id}/format")
async def latest(project_id: UUID, request: Request, template: Template | None = None, user: UserResponse = Depends(get_current_user)):
    app, project_id = state(request), str(project_id)
    record = await project_record(app, user.id, project_id)
    artifact = await app.formatting_artifacts.latest(user.id, project_id, template)
    project = record["project"]
    references = [{"id": row["id"], "paperId": row.get("paperId")} for row in project.get("candidates", [])
                  if row["id"] in project.get("approved", [])][:100]
    metadata = await owned_papers(app.paper_repository, user.id, references)
    return {"artifact": public_artifact(artifact, project, record["version"], metadata),
            "revision": manuscript_revision(record["project"], record["version"])}


@router.get("/{project_id}/format/{artifact_id}/pdf")
async def pdf(project_id: UUID, artifact_id: str, request: Request, download: bool = False,
              user: UserResponse = Depends(get_current_user)):
    app, project_id = state(request), str(project_id)
    record = await project_record(app, user.id, project_id)
    artifact = await app.formatting_artifacts.find(user.id, project_id, artifact_id[:64], with_pdf=True)
    if not artifact or not artifact.get("pdf"):
        raise HTTPException(404, "Formatted document not found.")
    outdated = manuscript_revision(record["project"], record["version"])["fingerprint"] != artifact["revision"]["fingerprint"]
    if download and outdated:
        raise HTTPException(409, "The manuscript changed after this document was formatted. Format it again before downloading.")
    if download:
        if artifact["validation"]["status"] != "passed":
            raise HTTPException(409, "Complete final validation before downloading the submission PDF.")
        for gate in (await originality_gate(app, user.id, project_id, record["project"]), scientific_gate(record["project"])):
            if gate["code"]:
                raise HTTPException(409, gate["message"])
        event("EXPORT_COMPLETED", project_id=project_id, format="pdf", template=artifact["template"],
              validation=artifact["validation"]["status"])
    name = f"manuscript-{artifact['template'].replace('_', '-')}.pdf"
    return Response(bytes(artifact["pdf"]), media_type="application/pdf", headers={
        "Content-Disposition": f'{"attachment" if download else "inline"}; filename="{name}"', "Cache-Control": "private, no-store",
        "X-CiteWise-Revision": f"{artifact['revision']['version']}:{artifact['revision']['fingerprint'][:16]}",
        "X-CiteWise-Outdated": "1" if outdated else "0", "X-CiteWise-Validation": artifact["validation"]["status"],
        "X-Content-Type-Options": "nosniff"})


assert set(TEMPLATE_IDS) >= set(Template.__args__)
