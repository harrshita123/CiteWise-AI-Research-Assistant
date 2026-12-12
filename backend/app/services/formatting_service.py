"""Format a saved manuscript with a publication template: render, compile in the sandbox, validate, cache. No model."""
from __future__ import annotations

import asyncio
import hashlib
import json
from time import monotonic

from starlette.concurrency import run_in_threadpool

from .claim_correction import scientific_gate
from ..telemetry import event
from .compile_queue import compile_queue
from .orchestra_compiler import CompileFailed, compile_pdf_with_log, compiler_available
from .orchestra_export import UnverifiedReferences
from .writing_errors import WritingProviderError
from .orchestra_export import manuscript_files
from .publication_templates import (PROFILES, RENDERER_VERSION, canonical, log_checks, manuscript_revision, pdf_checks,
                                    render_latex, structural_checks)


async def originality_gate(state, owner, project_id, project) -> dict:
    from .originality import manuscript_fingerprint
    from .originality_service import comparable_sections
    repository = getattr(state, "originality_reports", None)
    report = await repository.latest(owner, project_id) if repository else None
    if not report:
        return {"code": "originality_not_checked", "report": None, "message": "The originality check has not been run."}
    if report.get("manuscript_fingerprint") != manuscript_fingerprint(comparable_sections(project)):
        return {"code": "originality_outdated", "report": report["_id"], "message": "The manuscript changed after the originality check."}
    if report.get("status") != "no_unresolved_issues":
        open_issues = (report.get("summary") or {}).get("open_issues", 0)
        return {"code": "originality_unresolved", "report": report["_id"],
                "message": f"Originality review is unresolved ({report.get('status_label') or report.get('status')}; {open_issues} open issues)."}
    return {"code": "", "report": report["_id"], "message": ""}


def validation_summary(issues: list[dict], compiled: bool, sandbox: bool, final: bool = True) -> dict:
    """"Template validation completed" only for a final check whose actual checks all passed."""
    blocking = [row for row in issues if row["severity"] == "blocking"]
    if not sandbox:
        status, label = "compiler_unavailable", "Preview unavailable: the LaTeX sandbox is not configured"
    elif not compiled:
        status, label = "compile_failed", "Compilation failed"
    elif blocking:
        status, label = "blocking_issues", "Template validation found blocking issues"
    elif not final:
        status, label = "draft_passed", "Draft check passed. Run final validation before submission."
    else:
        status, label = "passed", "Template validation completed"
    return {"status": status, "label": label, "blocking": len(blocking), "advisory": len(issues) - len(blocking), "issues": issues}


def references_digest(paper_meta: dict) -> str:
    """The cited papers' publication details. A preview made before an edition was chosen or a record was verified is
    not reused, because its references and draft notice would be out of date."""
    rows = sorted([paper_id, identity.get("status"), identity.get("title"), identity.get("doi"), identity.get("year"),
                   identity.get("venue"), identity.get("arxiv_id"), identity.get("authors"), identity.get("selected_edition")]
                  for paper_id, identity in ((key, (paper or {}).get("publication_identity") or {})
                                             for key, paper in (paper_meta or {}).items()))
    return hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()


async def format_manuscript(state, settings, owner, project_id, record, paper_meta, template, *, citation_style="numeric",
                            allow_unverified=False, disclosure="", figures=(), final=False) -> dict:
    """Render and validate; an identical request (same revision, template and options) reuses the stored artifact."""
    profile = PROFILES[template]
    began = monotonic()
    project = record["project"]
    revision = manuscript_revision(project, record["version"])
    originality = await originality_gate(state, owner, project_id, project)
    scientific = scientific_gate(project)
    options = {"citation_style": citation_style, "allow_unverified": allow_unverified, "disclosure": disclosure, "final": final,
               "figures": [hashlib.sha256(content).hexdigest() for _, content in figures], "originality": originality,
               "scientific": scientific}
    service_socket = getattr(settings, "orchestra_latex_socket", "")
    sandbox = compiler_available(settings.orchestra_latex_image, service_socket)
    references = references_digest(paper_meta)
    cache_identity = [RENDERER_VERSION, template, profile["version"], revision["fingerprint"], options, settings.orchestra_latex_image,
                      references]
    if service_socket:
        cache_identity.extend(("socket", sandbox))
    key = hashlib.sha256(json.dumps(cache_identity, sort_keys=True).encode()).hexdigest()
    repository = state.formatting_artifacts
    event("PUBLICATION_TEMPLATE_SELECTED", project_id=project_id, template=template, model_call_count=0)
    if cached := await repository.cached(owner, project_id, key):
        event("FORMAT_VALIDATION_COMPLETED", project_id=project_id, template=template, cache_hit=True,
              status=cached["validation"]["status"])
        return cached
    event("MANUSCRIPT_RENDER_STARTED", project_id=project_id, template=template)
    try:
        if profile["renderer"] == "orchestra":
            # General Article: the same LaTeX source as its export, validated against the article profile.
            doc = canonical(project, paper_meta, citation_style, allow_unverified)
            files = manuscript_files(project, paper_meta, template, figures, disclosure, citation_style, allow_unverified)
        else:
            files, doc = render_latex(project, paper_meta, template, figures, disclosure, citation_style, allow_unverified, revision)
    except UnverifiedReferences:
        raise
    issues = structural_checks(doc, profile, final)
    if originality["code"]:
        # A formatted document is never called final while its originality review is missing, outdated or unresolved.
        issues.append({"code": originality["code"], "severity": "blocking" if final else "advisory", "message": originality["message"]})
    if scientific["code"]:
        # Tracked apart from similarity: a similarity decision cannot clear a scientific issue.
        issues.append({"code": scientific["code"], "severity": "blocking" if final else "advisory", "message": scientific["message"]})
    pdf, log, measurements, compiled = None, "", {}, False
    retryable = False
    if sandbox:
        async with compile_queue(state, settings).slot():  # raises CompileQueueFull when the bounded queue is full
            try:
                pdf, log = await run_in_threadpool(compile_pdf_with_log, files, settings.orchestra_latex_image,
                                                   settings.orchestra_latex_workdir or None, service_socket=service_socket)
                compiled = True
            except CompileFailed as exc:
                log = exc.log
                errors = [line[2:].strip() for line in log.splitlines() if line.startswith("! ")][:3]
                issues.append({"code": "compile_failed", "severity": "blocking",
                               "message": "LaTeX could not compile the manuscript" + (f": {errors[0]}" if errors else ".")})
            except WritingProviderError as exc:
                if exc.category not in {"latex_sandbox_unavailable", "latex_timeout", "latex_resource_limit", "latex_image_mismatch"}:
                    raise
                retryable = True
                sandbox = exc.category != "latex_sandbox_unavailable"
                issues.append({"code": exc.category, "severity": "blocking",
                               "message": "The LaTeX compiler could not complete this request. Try again shortly."})
        issues += log_checks(log)
        if pdf:
            measurements, measured = await run_in_threadpool(pdf_checks, pdf, profile,
                                                             (project.get("publication") or {}).get("page_limit"))
            issues += measured
        event("PDF_COMPILATION_COMPLETED", project_id=project_id, template=template, outcome="ok" if compiled else "failed",
              page_count=measurements.get("page_count"), duration_ms=round((monotonic() - began) * 1000, 2))
    validation = validation_summary(issues, compiled, sandbox, final)
    artifact = await repository.create({
        "owner": owner, "project": project_id, "cache_key": key if not retryable else None,
        "template": template, "template_version": profile["version"],
        "renderer_version": RENDERER_VERSION, "revision": revision, "references_digest": references,
        "options": {k: v for k, v in options.items() if k != "figures"},
        "figure_count": len(figures), "publication": {"authors": doc["authors"], "keywords": doc["keywords"],
                                                       "running_title": doc.get("running_title", "")},
        "validation": validation, "measurements": measurements, "has_pdf": bool(pdf), "model_calls": 0,
        "source_bytes": len(files["manuscript.tex"]), "duration_ms": round((monotonic() - began) * 1000, 2)}, pdf)
    event("FORMAT_VALIDATION_COMPLETED", project_id=project_id, template=template, cache_hit=False, status=validation["status"],
          blocking_count=validation["blocking"], advisory_count=validation["advisory"])
    return artifact


def public_artifact(artifact: dict | None, project: dict | None = None, version: int | None = None,
                    paper_meta: dict | None = None) -> dict | None:
    if not artifact:
        return None
    body = {key: value for key, value in artifact.items() if key not in {"owner", "cache_key", "_id", "pdf", "references_digest"}}
    body["id"] = artifact["_id"]
    if project is not None:
        body["outdated"] = manuscript_revision(project, version)["fingerprint"] != (artifact.get("revision") or {}).get("fingerprint")
        if paper_meta is not None and artifact.get("references_digest") != references_digest(paper_meta):
            body["outdated"] = True
    return body
