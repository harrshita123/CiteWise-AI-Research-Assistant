"""Server-owned, restartable PaperOrchestra project workflow."""
import asyncio
from datetime import timedelta
from hashlib import sha256
import json
import re
from time import monotonic
from uuid import uuid4

from anyio import from_thread
from starlette.concurrency import run_in_threadpool

from ..providers.answers import ClaimAssessment, ClaimQuote, Evidence as VerificationEvidence
from ..repositories.gemini_budget import GeminiAdmissionError, OUTPUT_RESERVATION
from ..repositories.orchestra_runs import now
from ..telemetry import event, request_id
from .claim_verification import Claim, has_proposition_overlap, review_claims
from .orchestra_agents import OrchestraAgents
from .orchestra_materials import TEMPLATES, UPSTREAM, build_context, render_figure, snapshot, version
from .literature_matrix import FIELDS as MATRIX_FIELDS, NOT_REPORTED, extract_paper, locator as matrix_locator
from .manuscript_engine import (apply_verification, deterministic_text, pending_claims, persist, verification_summary,
                                write_generated_section, write_plain_section, write_references)
from .manuscript_plan import PURPOSE, is_review, section_role
from .studio_writing import WritingProviderError, rank_indexed_windows, section_kind
from .verification_gates import ready_for_research

# UTF-8 bytes conservatively bound input tokens for the fixed prompt and bounded payload.
CALL_TOKEN_RESERVATION = 70_000 + OUTPUT_RESERVATION
ORCHESTRA_VERSION = "orchestra-v4"
NO_MODEL = {"results", "references", "figure", "keywords", "search_methods", "author_methods", "matrix"}
# Claims are verified in bounded batches after all sections are written.
VERIFY_BATCH_CLAIMS = 8
VERIFY_BATCH_CHARS = 6000
ESTIMATED_CLAIMS_PER_SECTION = 6
MAX_SECTIONS = 16  # Matches the outline limit accepted by the project validator.


def stable_hash(value):
    return sha256(json.dumps(value, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()


def manuscript_stages(sections, paper_type="Review"):
    """Draft every empty section once, then verify all claims together, then build references."""
    order = {"conclusion": 1, "abstract": 2}
    targets = sorted((row for row in sections if not row["body"].strip()),
                     key=lambda row: order.get(section_role(row["title"]), 0))
    review = is_review(paper_type)
    stages, drafted = [], 0
    for row in targets:
        purpose = section_role(row["title"])
        if purpose == "references":
            continue
        if purpose in {"keywords", "search_methods", "results"}:
            role = purpose
        elif purpose == "methods":
            role = "search_methods" if review else "author_methods"
        elif purpose == "literature":
            role = "literature"
        else:
            role = "section"
        stages.append({"role": role, "section": row["id"], "purpose": purpose})
        drafted += role not in NO_MODEL
    if not stages:
        raise WritingProviderError("manuscript_has_no_empty_sections")
    # Conclusion and abstract summarize the verified body, so they are written after the main check
    # and verified in their own small batch.
    summaries = [row for row in stages if row["purpose"] in {"conclusion", "abstract"}]
    main = [row for row in stages if row not in summaries]
    main_drafts = sum(row["role"] not in NO_MODEL for row in main)
    stages = main
    if main_drafts:
        stages.append({"role": "final_verify", "estimated_batches": max(1, -(-main_drafts * ESTIMATED_CLAIMS_PER_SECTION // VERIFY_BATCH_CLAIMS))})
    if summaries:
        stages += summaries + [{"role": "final_verify", "estimated_batches": 1, "summary": True}]
    if any(section_role(row["title"]) == "references" for row in sections):
        stages.append({"role": "references"})
    return stages


def plan_job(kind, sections, selected, assisted_figure=False, paper_type="Review"):
    if kind == "verify_manuscript":
        return [{"role": "final_verify", "estimated_batches": 3}, {"role": "references"}]
    if kind == "assist":
        return [{"role": "assist", "section": selected}]
    if kind == "manuscript":
        if not sections:
            raise WritingProviderError("approved_outline_required")
        return manuscript_stages(sections, paper_type)
    if kind == "outline":
        return [{"role": "outline"}]
    if kind == "review_manuscript":
        if not any(row["body"].strip() for row in sections):
            raise WritingProviderError("manuscript_text_required")
        return [{"role": "manuscript_review"}]
    if kind in {"section", "refine", "verify"} and not selected:
        raise WritingProviderError("section_required")
    if kind == "figure":
        return ([{"role": "figure_plan"}] if assisted_figure else []) + [{"role": "figure"}]
    if kind == "verify":
        return [{"role": "verify", "section": selected, "author_draft": True}]
    if kind == "literature":
        return [{"role": "literature"}]
    tasks = []
    if kind == "manuscript" and not sections:
        raise WritingProviderError("approved_outline_required")
    summary_order = {"conclusion": 1, "conclusions": 1, "abstract": 2, "references": 3, "bibliography": 3}
    targets = sorted(sections, key=lambda row: summary_order.get(row["title"].strip().casefold(), 0)) if kind == "manuscript" else [
        next(row for row in sections if row["id"] == selected)]
    for row in targets:
        if kind == "manuscript" and row["body"].strip():
            continue
        flavor = section_kind(row["title"])[0]
        role = flavor if flavor in {"results", "references"} else kind if kind == "refine" else "section"
        if kind == "manuscript" and flavor == "review":
            role = "literature"
        cursor = len(tasks)
        tasks.append({"role": role, "section": row["id"]})
    if not tasks:
        raise WritingProviderError("manuscript_has_no_empty_sections")
    return tasks


async def owned_papers(repository, owner, references):
    result = {}
    for reference in references:
        paper_id = reference["paperId"]
        if paper_id and paper_id not in result:
            paper = await repository.find(owner, paper_id)
            if paper and ready_for_research(paper):
                result[paper_id] = paper
    return result


def new_job(owner, project, record, requested, papers, provider=None):
    inputs = requested.model_dump()
    project_data = record["project"]
    if inputs["task"] == "manuscript" and sum(bool(row["title"].strip()) for row in project_data.get("sections", [])) > MAX_SECTIONS:
        raise WritingProviderError("manuscript_section_limit")
    materials = snapshot(project_data, inputs["materials"], inputs["section_id"])
    if inputs["section_id"] and not any(row["id"] == inputs["section_id"] for row in materials["sections"]):
        raise WritingProviderError("section_not_found")
    if inputs["task"] == "matrix":
        stages = [{"role": "matrix", "paper": paper_id} for paper_id in list(papers)[:8]]
        if not stages:
            raise WritingProviderError("indexed_evidence_required")
    else:
        stages = plan_job(inputs["task"], materials["sections"], inputs["section_id"], (inputs["figure"] or {}).get("assisted", False),
                          project_data.get("paperType") or "Review")
        if inputs["task"] == "manuscript" and inputs.get("prepare_matrix"):
            existing = (project_data.get("literatureReview") or {}).get("notes", {})
            matrix = [{"role": "matrix", "paper": ref["paperId"]} for ref in materials["references"]
                      if ref["paperId"] in papers and not any(value and value != NOT_REPORTED
                                                               for value in existing.get(ref["id"], {}).values())]
            stages = list({row["paper"]: row for row in matrix}.values())[:8] + stages
    calls = sum(task.get("estimated_batches", 1) for task in stages if task["role"] not in NO_MODEL)
    versions = {key: version(value) for key, value in papers.items()}
    scope = [UPSTREAM, owner, project, record["version"], inputs, versions, ORCHESTRA_VERSION, provider]
    stamp = now()
    return {"_id": stable_hash(scope), "owner": owner, "project": project, "project_version": record["version"],
            "status": "pending", "created": stamp, "updated": stamp, "stages": stages,
            "request": inputs, "snapshot": materials, "source_versions": versions, "requires_model": calls > 0,
            "expected_dispatches": calls, "request_limit": inputs["request_limit"], "token_limit": inputs["token_limit"],
            "provider": provider,
            "dispatches": 0, "reserved_tokens": 0, "retry_count": 0, "cursor": 0, "artifacts": []}


def _passages(context):
    return [{"id": row["alias"], "text": row["text"][:850], "section": row["section"],
             "page": row["page"], "format": row["source_format"], "work": row["title"][:90]}
            for row in context["evidence"][:10]]


def _validate_draft(data, evidence, section):
    """Deterministically keep only segments whose evidence IDs exist in the approved evidence.

    A segment citing an unknown ID is dropped (and counted) instead of failing the whole section.
    """
    known = {row["alias"]: row for row in evidence}
    claims = []
    rejected = 0
    for index, segment in enumerate(data["segments"]):
        aliases = list(dict.fromkeys(segment["evidence_ids"]))
        if any(alias not in known for alias in aliases):
            rejected += 1
            continue
        if "[@source-" in segment["text"] or re.search(r"\\(?:cite|input|include|write|begin)\b", segment["text"]):
            raise WritingProviderError("embedded_markup")
        if segment["kind"] == "author_material":
            raise WritingProviderError("unverified_author_material")
        claims.append({"claim_id": f"claim-{index + 1}", "kind": segment["kind"], "text": segment["text"],
                       "passages": aliases,
                       "status": "Insufficient evidence" if not aliases and segment["kind"] == "published_claim" else "Not checked",
                       "support": []})
    if not claims and rejected:
        raise WritingProviderError("unknown_citation")
    return {"kind": "draft", "section": section, "text": "\n\n".join(row["text"] for row in claims),
            "claims": claims, "missing": [value[:350] for value in data["missing"]],
            "evidence": list(known.values()), "verification": "not_run", "rejected_segments": rejected}


def verified_artifact(draft, data, *, guard_relevance=False):
    aliases = {row["alias"]: f"c{index}" for index, row in enumerate(draft["evidence"], 1)}
    reverse = {value: key for key, value in aliases.items()}
    evidence = [VerificationEvidence(aliases[row["alias"]], row["text"]) for row in draft["evidence"]]
    allowed = {row["claim_id"]: set(row["passages"]) for row in draft["claims"]}
    assessments = []
    for row in data["reviews"]:
        claim_id = row["claim_id"]
        if claim_id not in allowed:
            raise WritingProviderError("unknown_claim")
        support = [ClaimQuote(aliases[row["source_id"]], row["quote"])] if row["source_id"] in allowed[claim_id] and row["quote"] else []
        opposing = [ClaimQuote(aliases[row["opposing_source_id"]], row["opposing_quote"])] if row["opposing_source_id"] in allowed[claim_id] and row["opposing_quote"] else []
        assessments.append(ClaimAssessment(claim_id, row["status"], support, opposing))
    if len({row.claim_id for row in assessments}) != len(assessments):
        raise WritingProviderError("duplicate_claim_review")
    checks = [Claim(row["claim_id"], row["text"], "pdf", [aliases[alias] for alias in row["passages"]])
              for row in draft["claims"] if row["passages"]]
    reviews = {row.claim.id: row for row in review_claims(checks, assessments, evidence)}
    mapped = {"supported": "Supported", "partially_supported": "Partially supported",
              "unsupported": "Unsupported", "contradicted": "Conflicting"}
    final = []
    for row in draft["claims"]:
        if row["claim_id"] in reviews:
            match = reviews[row["claim_id"]]
            row = {**row, "status": mapped[match.status], "reason": match.reason_code,
                   "support": [{"alias": reverse[quote.source_id], "quote": quote.quote} for quote in match.supporting
                               if quote.source_id in reverse]}
            if match.opposing:
                row["opposition"] = [{"alias": reverse[quote.source_id], "quote": quote.quote}
                                     for quote in match.opposing if quote.source_id in reverse]
            if guard_relevance and row["status"] == "Supported" and not has_proposition_overlap(
                row["text"], [item["quote"] for item in row["support"]]
            ):
                row.update(status="Unsupported", reason="irrelevant_supporting_quote", support=[])
        final.append(row)
    return {**draft, "claims": final, "verification": "completed"}


def reviewable_draft(draft):
    supported = [claim for claim in draft["claims"] if claim["status"] == "Supported" and claim["support"]]
    withheld = [claim for claim in draft["claims"] if claim not in supported]
    if not supported or not withheld:
        return draft
    return {**draft, "claims": supported, "withheld": withheld,
            "text": "\n\n".join(claim["text"] for claim in supported)}


async def execute_step(app, job):
    store = app.state.orchestra_runs
    began = monotonic()
    step = job["stages"][job["cursor"]]
    role = step["role"]
    operation = job["_id"]
    source = job["snapshot"]
    agents = OrchestraAgents(getattr(app.state, "orchestra_transport", None))
    agents.budget = getattr(app.state, "orchestra_budget", None)
    agents.cache = getattr(app.state, "orchestra_cache", None)
    agents.cache_write = None
    artifact_usage = {}
    progressive = job["request"]["task"] in {"manuscript", "verify_manuscript"}
    correlation = request_id.set(job.get("request_id"))
    try:
        event("orchestra_stage", component="RESEARCH ORCHESTRATOR", operation_id=operation, project_id=job["project"],
              run_id=operation, agent=role, outcome="started", retry_count=job["retry_count"])
        saved = await app.state.studio_repository.find(job["owner"], job["project"])
        if not saved or saved["version"] != job["project_version"]:
            raise WritingProviderError("research_context_changed")
        if job.get("provider") and job["provider"] != getattr(agents.transport, "budget_version", None):
            raise WritingProviderError("research_provider_changed")
        if role == "figure":
            data = await run_in_threadpool(render_figure, job["request"]["figure"])
        elif role == "figure_plan":
            if agents.transport is None:
                raise WritingProviderError("transport_disabled")
            options = job["request"]["figure"]
            plan = await dispatch(store, job, agents, role, {
                "diagram": options["chart"] == "conceptual", "chart": options["chart"],
                "title": options["title"], "caption": options["caption"], "units": options["units"],
                "x": options["x"], "y": options["y"], "steps": options["concepts"],
                "constraints": "Keep the selected chart. Suggest a caption without claiming any data, results or trends.",
            })
            if plan["chart"] != options["chart"]:
                raise WritingProviderError("figure_chart_mismatch")
            data = {"kind": "figure_plan", "title": "Suggested figure caption", "text": plan["caption"]}
            artifact_usage = agents.usage
        elif role in {"results", "keywords", "search_methods", "author_methods"}:
            saved_project = (await app.state.studio_repository.find(job["owner"], job["project"]))["project"]
            papers = await owned_papers(app.state.paper_repository, job["owner"], source["references"])
            text, origin = deterministic_text(role, saved_project, papers, source["materials"])
            missing = [] if text else [{"results": "Author-provided measured results and analysis",
                                        "author_methods": "Your study design, data and procedures"}.get(role, "Not enough recorded detail")]
            written = await persist(app, job, lambda project: write_plain_section(
                project, step["section"], text, job["_id"], origin)) if progressive and text else {"status": "skipped"}
            data = {"kind": "author_results" if role == "results" else role, "section": step["section"], "text": text,
                    "missing": missing, "written": written, "origin": origin}
        elif role == "references":
            if progressive:
                papers = await owned_papers(app.state.paper_repository, job["owner"], source["references"])
                written = await persist(app, job, lambda project: write_references(project, papers, job["_id"]))
                data = {"kind": "references", "section": step.get("section"), "written": written}
            else:
                data = {"kind": "references", "section": step["section"], "note": "Export builds references from cited, approved sources."}
        elif role == "final_verify":
            data, artifact_usage = await final_verification(app, job, agents, store)
        elif role == "manuscript_review":
            review = {row["id"]: {"title": row["title"], "excerpt": row["body"][:1500]} for row in source["sections"] if row["body"].strip()}
            response = await dispatch(store, job, agents, role, {"sections": review})
            if any(item["section_id"] not in review or item["excerpt"] not in review[item["section_id"]]["excerpt"]
                   for item in response["issues"]):
                raise WritingProviderError("invalid_manuscript_review_quote")
            data = {"kind": "manuscript_review", "issues": [{**item, "section_title": review[item["section_id"]]["title"]}
                                                            for item in response["issues"]]}
            artifact_usage = agents.usage
        elif role == "matrix":
            selected = step["paper"]
            papers = await check_source_versions(app, job)
            source_id = next(ref["id"] for ref in source["references"] if ref["paperId"] == selected)
            found, failures = await run_in_threadpool(extract_paper, app.state.ingestion_service, job["owner"], papers[selected])
            cells = [{"column": field, "quote": cell["quote"], "source_id": source_id,
                      "title": (papers[selected].get("publication_identity") or {}).get("title") or papers[selected].get("filename"),
                      "page": cell["page"], "section": cell["section"], "evidence_id": cell["evidence_id"]}
                     for field, cell in found.items()]
            event("orchestra_context", component="LITERATURE MATRIX", operation_id=operation, agent=role,
                  field_count=len(cells), failed_source_count=failures, dispatch_count=0)
            if progressive:
                def fill(project):
                    review = project.get("literatureReview") or {"columns": [], "notes": {}}
                    columns = {column["id"] for column in review.get("columns", [])}
                    review["columns"] = review.get("columns", []) + [
                        {"id": field, "label": rule["label"]} for field, rule in MATRIX_FIELDS.items() if field not in columns]
                    if "locator" not in columns:
                        review["columns"].append({"id": "locator", "label": "Evidence locator"})
                    row = review.setdefault("notes", {}).setdefault(source_id, {})
                    for field in MATRIX_FIELDS:
                        if not row.get(field) or row[field] == NOT_REPORTED:
                            cell = found.get(field)
                            row[field] = f"“{cell['quote']}” · {matrix_locator(cell)}" if cell else NOT_REPORTED
                    if not row.get("locator") or row["locator"] == NOT_REPORTED:
                        row["locator"] = "; ".join(dict.fromkeys(matrix_locator(c) for c in found.values() if matrix_locator(c))) or NOT_REPORTED
                    project["literatureReview"] = review
                await persist(app, job, fill)
            data = {"kind": "matrix", "title": "Literature matrix notes", "cells": cells}
        elif "draft_cursor" in step:
            draft = job["artifacts"][step["draft_cursor"]]["data"]
            cited = {alias for row in draft["claims"] for alias in row["passages"]}
            if cited:
                await check_source_versions(app, job)
                reviewed = await dispatch(store, job, agents, role, {"claims": draft["claims"],
                    "passages": [row for row in _passages({"evidence": draft["evidence"]}) if row["id"] in cited]})
                data = verified_artifact(draft, reviewed, guard_relevance=getattr(agents.transport, "name", None) == "Ollama")
                if job["request"]["task"] != "refine":
                    data = reviewable_draft(data)
            else:
                data = draft
                event("orchestra_verification_skipped", operation_id=operation, reason="no_cited_claims")
            artifact_usage = agents.usage
        else:
            if agents.transport is None:
                raise WritingProviderError("transport_disabled")
            papers = await check_source_versions(app, job)
            section = next((row for row in source["sections"] if row["id"] == step.get("section")), None)
            heading = section["title"] if section else role
            saved_project = (await app.state.studio_repository.find(job["owner"], job["project"]))["project"] if progressive else None
            purpose = step.get("purpose") or (section_role(heading) if section else None)
            used = {passage for claim in (saved_project or {}).get("claims", []) for passage in (claim.get("passageIds") or [])}
            context = await run_in_threadpool(build_context, app.state.ingestion_service, job["owner"], source,
                                                papers, heading, job["request"]["instructions"],
                                                per_paper=7 if getattr(agents.transport, "name", None) == "Ollama" else 3)
            if getattr(agents.transport, "name", None) == "Ollama":
                idea = source["idea"]
                context["evidence"] = rank_indexed_windows(context["evidence"], " ".join((
                    heading, PURPOSE.get(purpose, ""), idea["topic"], idea["researchQuestions"], idea["objectives"],
                    job["request"]["instructions"])), focus=heading, avoid=used, limit=6)
            elif getattr(agents.transport, "compact_context", False) is True:
                context["evidence"] = [{**item, "text": item["text"][:420]} for item in context["evidence"][:4]]
            event("orchestra_context", component="EVIDENCE RETRIEVAL", operation_id=operation, project_id=job["project"],
                  agent=role, passage_count=len(context["evidence"]), source_count=len(papers), cache_hit=context["cache_hit"],
                  retrieved_source_count=len({item["paper_id"] for item in context["evidence"]}),
                  failed_source_count=context["failed_sources"])
            needs_evidence = role in {"literature", "section", "refine", "verify", "assist"} or (
                role == "outline" and getattr(agents.transport, "name", None) == "Ollama")
            if needs_evidence and not context["evidence"]:
                raise WritingProviderError("indexed_evidence_required")
            payload = {"idea": source["idea"], "materials": source["materials"], "passages": _passages(context),
                       "citation_bank": context["citation_bank"], "section": heading, "instructions": job["request"]["instructions"],
                       "outline": [row["title"] for row in source["sections"]], "draft": section["body"] if section else ""}
            prior_outline = next((row["data"] for row in job["artifacts"] if row["role"] == "outline"), None)
            if prior_outline:
                payload["agent_outline"] = [{"title": row["title"], "purpose": row["purpose"][:200]}
                                            for row in prior_outline["section_plan"]]
            if purpose in PURPOSE and role in {"section", "literature", "refine"}:
                payload.update(section_purpose=PURPOSE[purpose], paper_type=source["idea"].get("paperType") or "Review")
            if progressive and role in {"section", "literature"}:
                written = [row for row in saved_project["sections"] if row["id"] != step.get("section") and row["body"].strip()
                           and section_role(row["title"]) not in {"keywords", "references", "search_methods"}]
                payload["written_sections"] = [{"heading": row["title"], "summary": row["body"][:240]} for row in written][-5:]
                if purpose in {"abstract", "conclusion"}:
                    payload["prior_sections"] = [f"{row['title']}: {row['body'][:420]}" for row in written][:8]
                    verified = summary_evidence(saved_project)
                    if verified:
                        context["evidence"] = verified
                        payload["passages"] = _passages(context)
            elif role == "section":
                if getattr(agents.transport, "compact_context", False) is True:
                    section_titles = {row["id"]: row["title"] for row in source["sections"]}
                    payload["written_sections"] = [{"heading": section_titles.get(artifact["section"], ""),
                        "summary": artifact["data"]["text"][:180]}
                        for artifact in job["artifacts"] if artifact["role"] == "verify" and artifact.get("section")
                        and artifact["data"].get("text") and artifact["data"].get("claims")
                        and all(claim["status"] == "Supported" for claim in artifact["data"]["claims"])][-3:]
                if literature := next((job["artifacts"][index]["data"] for index, stage in enumerate(job["stages"][:job["cursor"]])
                    if "draft_cursor" in stage and job["stages"][stage["draft_cursor"]]["role"] == "literature"), None):
                    payload["verified_literature"] = "\n".join(claim["text"] for claim in literature["claims"]
                                                                  if claim["status"] == "Supported")[:1600]
                if heading.strip().casefold() in {"abstract", "conclusion", "conclusions"}:
                    payload["prior_sections"] = [r["body"][:350] for r in source["sections"] if r["body"]][:8]
                    payload["prior_sections"].extend([r["data"]["text"][:350] for r in job["artifacts"]
                        if r["role"] == "verify" and r.get("section") and all(c["status"] == "Supported" for c in r["data"]["claims"])][:8])
            if role == "outline":
                venue = job["request"]["venue"]
                payload["template"] = (TEMPLATES / venue / "template.tex").read_text()[:5000] if venue != "article" else ""
                venue_rules = (TEMPLATES / venue / "guidelines.md").read_text()[:2200] if venue != "article" else ""
                payload["guidelines"] = venue_rules + "\n" + source["materials"].get("guidelines", "")
                data = await dispatch(store, job, agents, role, payload)
                known = {item["id"] for item in payload["passages"]}
                if any(not set(row["evidence_ids"]) <= known for row in data["section_plan"]):
                    raise WritingProviderError("unknown_citation")
                data.update(kind="outline", evidence=context["evidence"])
            elif role == "verify":
                sentences = [text.strip()[:1100] for text in re.split(r"(?<=[.!?])\s+", section["body"]) if text.strip()][:12]
                draft = _validate_draft({"segments": [{"text": text, "evidence_ids": [row["id"] for row in payload["passages"][:3]],
                    "kind": "published_claim"} for text in sentences], "missing": []}, context["evidence"][:10], step.get("section"))
                cited = {alias for row in draft["claims"] for alias in row["passages"]}
                if cited:
                    reviewed = await dispatch(store, job, agents, role, {"claims": draft["claims"],
                        "passages": [row for row in _passages({"evidence": draft["evidence"]}) if row["id"] in cited]})
                    data = verified_artifact(draft, reviewed, guard_relevance=getattr(agents.transport, "name", None) == "Ollama")
                else:
                    data = draft
            else:
                output = await dispatch(store, job, agents, role, payload)
                data = _validate_draft(output, context["evidence"][:10], step.get("section"))
                if role == "assist":
                    data["kind"] = "assist"
                if progressive and role in {"section", "literature"}:
                    data["written"] = await persist(app, job, lambda project: write_generated_section(
                        project, step["section"], data, job["_id"]))
            artifact_usage = agents.usage
        if role == "verify":
            claims = data.get("claims", [])
            event("orchestra_claim_validation", component="CLAIM VERIFICATION", operation_id=operation, agent=role,
                  claim_count=len(claims), supported_count=sum(row["status"] == "Supported" for row in claims),
                  withheld_count=len(data.get("withheld", [])), outcome=data.get("verification"),
                  duration_ms=round((monotonic() - began) * 1000, 2))
        artifact = {"role": role, "section": step.get("section"), "data": data, "usage": artifact_usage}
        if await store.finish_step(job, artifact, final_status="completed" if progressive else "awaiting_review"):
            event("orchestra_artifact_save", component="ARTIFACT SAVE", operation_id=operation, project_id=job["project"],
                  agent=role, outcome="complete", duration_ms=round((monotonic() - began) * 1000, 2))
            if agents.cache_write:
                try:
                    await agents.cache.save(*agents.cache_write)
                except Exception:
                    event("orchestra_cache", operation_id=operation, agent=role, outcome="failed", reason="cache_unavailable")
    except GeminiAdmissionError as exc:
        if exc.category == "provider_budget_exhausted":
            await store.fail(job, exc.category, exc.retry_at)
        elif exc.retry_at:
            await store.defer(job, exc.category, exc.retry_at)
        else:
            await store.fail(job, exc.category)
        event("orchestra_admission", operation_id=operation, agent=role, outcome="blocked", reason=exc.category)
    except WritingProviderError as exc:
        if agents.budget and exc.category in {"provider_rate_limited", "provider_busy"}:
            await store.defer(job, exc.category, provider_retry_at(agents, job), provider_retry=True)
        elif getattr(agents.transport, "name", None) == "Ollama" and exc.category in {
            "ollama_timeout", "ollama_queue_timeout", "ollama_empty_output",
        }:
            await store.defer(job, exc.category, now() + timedelta(seconds=2), provider_retry=True)
        elif exc.category != "run_cancelled":
            await store.fail(job, exc.category)
        event("orchestra_stage", component="RESEARCH ORCHESTRATOR", operation_id=operation,
              project_id=job["project"], agent=role, outcome="failed", reason=exc.category,
              duration_ms=round((monotonic() - began) * 1000, 2))
    except Exception:
        await store.fail(job, "stage_unavailable")
        event("orchestra_stage", component="RESEARCH ORCHESTRATOR", operation_id=operation,
              project_id=job["project"], agent=role, outcome="failed", reason="stage_unavailable",
              duration_ms=round((monotonic() - began) * 1000, 2))
    finally:
        request_id.reset(correlation)


def summary_evidence(project, limit=8):
    """Evidence for the abstract and conclusion: passages behind statements that already passed verification."""
    bodies = {row["id"]: row.get("body", "") for row in project.get("sections", [])}
    rows, seen = [], set()
    for claim in project.get("claims", []):
        if (claim.get("status") != "Supported" or not claim.get("passageId") or claim["passageId"] in seen
                or claim.get("text", "") not in bodies.get(claim.get("sectionId"), "")):
            continue
        seen.add(claim["passageId"])
        locator = claim.get("locator") or ""
        rows.append({"alias": f"p{len(rows) + 1}", "id": claim["passageId"], "source_id": claim.get("sourceId"),
                     "paper_id": claim["passageId"].split(":", 1)[0], "identity": claim.get("identity") or "",
                     "title": "", "page": int(locator) if locator.isdigit() else None,
                     "section": None if locator.isdigit() else locator or None,
                     "source_format": claim.get("sourceFormat") or "pdf", "version": claim.get("evidenceVersion"),
                     "text": f"{claim['text']} Source passage: {claim.get('passage') or ''}"[:850]})
        if len(rows) == limit:
            break
    return rows


async def final_verification(app, job, agents, store):
    """Verify all pending generated claims in bounded batches, then apply the outcome to the project."""
    saved = await app.state.studio_repository.find(job["owner"], job["project"])
    if not saved or saved["version"] != job["project_version"]:
        raise WritingProviderError("research_context_changed")
    claims = pending_claims(saved["project"])
    ollama = getattr(agents.transport, "name", None) == "Ollama"
    groups, batch, size = [], [], 0
    for claim in claims:
        weight = len(claim["text"]) + len(claim.get("passage") or "")
        if batch and (len(batch) >= VERIFY_BATCH_CLAIMS or size + weight > VERIFY_BATCH_CHARS):
            groups.append(batch)
            batch, size = [], 0
        batch.append(claim)
        size += weight
    if batch:
        groups.append(batch)
    batch_count = len(groups)
    outcomes, usage, failed = {}, [], 0
    while groups:
        group = groups.pop(0)
        aliases, evidence = {}, []
        for claim in group:
            if claim["passageId"] not in aliases:
                aliases[claim["passageId"]] = f"e{len(aliases) + 1}"
                evidence.append({"alias": aliases[claim["passageId"]], "text": (claim.get("passage") or "")[:850]})
        pseudo = {"evidence": evidence, "claims": [{"claim_id": claim["id"], "text": claim["text"], "status": "Not checked",
                                                    "passages": [aliases[claim["passageId"]]], "support": []} for claim in group]}
        try:
            reviewed = await dispatch(store, job, agents, "verify", {
                "claims": [{"claim_id": row["claim_id"], "text": row["text"], "passages": row["passages"]} for row in pseudo["claims"]],
                "passages": [{"id": row["alias"], "text": row["text"]} for row in evidence]})
            if agents.cache and agents.cache_write:
                try:
                    await agents.cache.save(*agents.cache_write)
                except Exception:
                    pass
                agents.cache_write = None
            checked = verified_artifact(pseudo, reviewed, guard_relevance=ollama)
        except WritingProviderError as exc:
            if exc.category == "model_context_too_large" and len(group) > 1:
                # Split an oversized batch instead of sending the whole manuscript at once.
                middle = len(group) // 2
                groups[:0] = [group[:middle], group[middle:]]
                batch_count += 1
                continue
            usage.append({**agents.usage, "error": exc.category})
            if exc.category in {"provider_rate_limited", "provider_busy", "ollama_timeout", "ollama_queue_timeout",
                                "research_context_changed", "run_cancelled", "budget_exhausted", "provider_accounting_unavailable"}:
                raise
            failed += 1
            continue
        usage.append(agents.usage)
        for row in checked["claims"]:
            if row["status"] != "Not checked":
                outcomes[row["claim_id"]] = {"status": row["status"], "reason": row.get("reason"),
                                             "quote": (row.get("support") or [{}])[0].get("quote")}

    def apply(project):
        removed = apply_verification(project, outcomes, job["_id"])
        return removed, verification_summary(project, removed, job["_id"], failed)

    removed, summary = await persist(app, job, apply)
    event("orchestra_claim_validation", component="FINAL VERIFICATION", operation_id=job["_id"], agent="final_verify",
          claim_count=len(claims), batch_count=batch_count, failed_batch_count=failed, removed_count=len(removed),
          supported_count=summary["counts"].get("Supported", 0), dispatch_count=sum(row.get("dispatch_count") or 0 for row in usage))
    totals = {"total_dispatch_count": sum(row.get("dispatch_count") or 0 for row in usage),
              "total_input_tokens": sum(row.get("input_tokens") or 0 for row in usage),
              "total_output_tokens": sum(row.get("output_tokens") or 0 for row in usage)}
    return ({"kind": "final_verification", "claim_count": len(claims), "batch_count": batch_count, "failed_batches": failed,
             "outcomes": len(outcomes), "removed": removed, "summary": summary},
            {"batches": usage, **totals})


async def check_source_versions(app, job):
    papers = await owned_papers(app.state.paper_repository, job["owner"], job["snapshot"]["references"])
    if {key: version(value) for key, value in papers.items()} != job["source_versions"]:
        raise WritingProviderError("research_context_changed")
    return papers


def provider_retry_at(agents, job):
    default = min(60 * (2 ** min(job.get("step_retries", 0), 2)), 240)
    return now() + timedelta(seconds=max(agents.retry_after or 0, default))


async def dispatch(store, job, agents, role, payload):
    if not agents.transport:
        raise WritingProviderError("transport_disabled")
    model = agents.model(role)
    provider = getattr(agents.transport, "budget_version", None)
    key = stable_hash([ORCHESTRA_VERSION, UPSTREAM, job["owner"], job["project"], job["source_versions"], model,
                       provider if isinstance(provider, str) else None, role, payload])
    if agents.cache:
        try:
            found = await agents.cache.fetch(key)
        except Exception:
            event("orchestra_cache", operation_id=job["_id"], agent=role, outcome="failed", reason="cache_unavailable")
            found = None
        event("orchestra_cache", operation_id=job["_id"], agent=role, cache_hit=found is not None)
        if found is not None:
            agents.usage = {"model": model, "dispatch_count": 0, "cache_hit": True}
            return found

    attempt = None

    async def admit(model, wire_payload):
        nonlocal attempt
        output_tokens = OUTPUT_RESERVATION
        input_tokens = len(json.dumps(wire_payload, ensure_ascii=False).encode()) + 64
        if isinstance(getattr(agents.transport, "budget_version", None), str):
            _, input_tokens, output_tokens = agents.transport.prepare(wire_payload)
        if input_tokens > CALL_TOKEN_RESERVATION - OUTPUT_RESERVATION:
            raise WritingProviderError("model_context_too_large")
        if agents.budget:
            attempt = await agents.budget.admit(model, input_tokens, output_tokens)
        if not await store.reserve(job, input_tokens + output_tokens):
            active = await store.find(job["owner"], job["project"], job["_id"])
            raise WritingProviderError("budget_exhausted" if active and active["status"] == "running" else "run_cancelled")
        event("orchestra_admission", operation_id=job["_id"], agent=role, model=model, outcome="reserved",
              reserved_tokens=input_tokens + output_tokens)

    agents.before_dispatch = lambda model, wire: from_thread.run(admit, model, wire)
    retry = None
    try:
        result = await run_in_threadpool(agents.run, role, payload, job["_id"])
        if agents.cache:
            agents.cache_write = (key, result)
        return result
    except WritingProviderError as exc:
        if exc.category in {"provider_rate_limited", "provider_busy"}:
            retry = provider_retry_at(agents, job)
        elif exc.category in {"provider_credentials", "provider_model_unavailable"}:
            retry = now() + timedelta(minutes=10)
        raise
    finally:
        if attempt:
            try:
                await agents.budget.settle(attempt, model, agents.usage, retry, dispatched=bool(agents.usage.get("dispatch_count")))
            except Exception:
                raise WritingProviderError("provider_accounting_unavailable") from None


async def run_worker(app):
    while True:
        try:
            job = await app.state.orchestra_runs.claim(uuid4().hex, getattr(app.state, "orchestra_transport", None) is not None)
            if job:
                await execute_step(app, job)
                await asyncio.sleep(0)
            else:
                await asyncio.sleep(0.8)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            event("orchestra_worker_error", component="RESEARCH ORCHESTRATOR", outcome="failed",
                  reason=type(exc).__name__)
            await asyncio.sleep(2)
