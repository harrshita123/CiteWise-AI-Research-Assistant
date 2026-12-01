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
from .claim_verification import Claim, has_proposition_overlap, quote_matches_pdf_page, quoted_terms_supported, review_claims
from .orchestra_agents import OrchestraAgents, _numbered_extracts, candidate_extracts
from .orchestra_materials import TEMPLATES, UPSTREAM, build_context, render_figure, snapshot, source_versions_match, version
from .literature_matrix import (ASSISTED_VERSION, EMPTY_VALUES, FIELDS as MATRIX_FIELDS, NOT_FOUND,
                                assisted_cells, candidate_sentences, cell_summary, extract_paper, guard as matrix_guard,
                                locator as matrix_locator)
from .manuscript_engine import (GENERATED, REMOVE_STATUSES, apply_verification, claim_passages, clean_generated_sentence,
                                complete_sentence, frame_summary, mark_section_insufficient, LIMITATION_CUE,
                                deterministic_text, pending_claims, persist, verification_summary,
                                write_generated_section, write_plain_section, write_references)
from .manuscript_plan import PURPOSE, is_review, section_role
from .pdf_processing import original_page_texts
from .studio_writing import WritingProviderError, rank_indexed_windows, section_kind
from .verification_gates import ready_for_research

# UTF-8 bytes conservatively bound input tokens for the fixed prompt and bounded payload.
CALL_TOKEN_RESERVATION = 70_000 + OUTPUT_RESERVATION
ORCHESTRA_VERSION = "orchestra-v6"  # v6: summary synthesis prompts, no summary revision, missing evidence
NO_MODEL = {"results", "references", "figure", "keywords", "search_methods", "author_methods", "matrix"}
# Claims are verified in bounded batches after all sections are written.
VERIFY_BATCH_CLAIMS = 10
VERIFY_BATCH_CHARS = 7000
ESTIMATED_CLAIMS_PER_SECTION = 6
# Unsupported generated claims get one bounded, evidence-only revision attempt before removal.
REVISE_BATCH_CLAIMS = 4
REVISE_MAX_CLAIMS = 8
# Revision uses a rewrite and a re-verification call per batch of REVISE_BATCH_CLAIMS claims.
ESTIMATED_REVISION_CALLS = 2 * -(-REVISE_MAX_CLAIMS // REVISE_BATCH_CLAIMS)
SUMMARY_ROLES = {"abstract", "conclusion"}
MAX_SECTIONS = 16  # Matches the outline limit accepted by the project validator.
# Per-section writing targets: (evidence passages offered, sentences requested).
LENGTHS = {"concise": (6, "four to seven"), "standard": (8, "seven to ten"),
           "detailed": (10, "ten to fourteen, in two or three paragraphs")}
# A body section left empty by verification gets one redraft from different passages (at most this many per run).
MAX_SECTION_RETRIES = 3
COMPARISON_SOURCES = 2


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
        stages.append({"role": "final_verify", "estimated_batches": ESTIMATED_REVISION_CALLS + max(
            1, -(-main_drafts * ESTIMATED_CLAIMS_PER_SECTION // VERIFY_BATCH_CLAIMS))})
        # Sections that verification emptied are redrafted once from passages not used before; a section that
        # still has text skips its retry without a model call. Their claims join the summary check below.
        stages += [{**row, "retry": True, "estimated_batches": 0} for row in main
                   if row["role"] in {"section", "literature"}]
    if summaries:
        stages += summaries + [{"role": "final_verify", "estimated_batches": 1, "summary": True}]
    elif main_drafts:
        stages.append({"role": "final_verify", "estimated_batches": 1, "summary": True})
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
        return [{"role": "literature"}, {"role": "verify", "draft_cursor": 0}]
    row = next(row for row in sections if row["id"] == selected)
    flavor = section_kind(row["title"])[0]
    if flavor in {"results", "references"}:
        return [{"role": flavor, "section": selected}]
    return [{"role": kind, "section": selected},
            {"role": "verify", "section": selected, "draft_cursor": 0}]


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
        stages = [{"role": "matrix", "paper": paper_id, "assisted": provider is not None} for paper_id in list(papers)[:8]]
        if not stages:
            raise WritingProviderError("indexed_evidence_required")
    else:
        stages = plan_job(inputs["task"], materials["sections"], inputs["section_id"], (inputs["figure"] or {}).get("assisted", False),
                          project_data.get("paperType") or "Review")
        if inputs["task"] == "manuscript" and inputs.get("prepare_matrix"):
            review = project_data.get("literatureReview") or {}
            existing, assisted = review.get("notes", {}), review.get("assisted", {})
            # Re-extract a row until it has had the model-assisted pass; author-edited cells are never replaced.
            matrix = [{"role": "matrix", "paper": ref["paperId"], "assisted": provider is not None}
                      for ref in materials["references"] if ref["paperId"] in papers and (
                          assisted.get(ref["id"]) != ASSISTED_VERSION if provider is not None
                          else not any(value and value not in EMPTY_VALUES for value in existing.get(ref["id"], {}).values()))]
            stages = list({row["paper"]: row for row in matrix}.values())[:8] + stages
    calls = sum(task.get("estimated_batches", 1) for task in stages if task["role"] not in NO_MODEL or task.get("assisted"))
    versions = {key: version(value) for key, value in papers.items()}
    scope = [UPSTREAM, owner, project, record["version"], inputs, versions, ORCHESTRA_VERSION, provider]
    if inputs["task"] in {"section", "refine", "literature"}:
        scope.append(stages)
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


UNREVIEWED_REASONS = {"missing_claim_assessment", "duplicate_claim_assessment"}


def verified_artifact(draft, data, *, guard_relevance=False, tolerant=False):
    """Apply a verifier response deterministically.

    ``tolerant`` (final verification) discards a review that names a claim outside the batch and treats
    duplicated reviews as missing, instead of failing the whole batch: such claims come back with a
    reason in ``UNREVIEWED_REASONS`` so the caller can check them again rather than trusting either answer.
    """
    aliases = {row["alias"]: f"c{index}" for index, row in enumerate(draft["evidence"], 1)}
    reverse = {value: key for key, value in aliases.items()}
    evidence = [VerificationEvidence(aliases[row["alias"]], row["text"]) for row in draft["evidence"]]
    allowed = {row["claim_id"]: set(row["passages"]) for row in draft["claims"]}
    assessments, deterministic, discarded = [], {}, 0
    for row in data["reviews"]:
        claim_id = row["claim_id"]
        if claim_id not in allowed:
            if tolerant:
                discarded += 1
                continue
            raise WritingProviderError("unknown_claim")
        if row.get("deterministic"):
            deterministic[claim_id] = row["deterministic"]
        support = [ClaimQuote(aliases[row["source_id"]], row["quote"])] if row["source_id"] in allowed[claim_id] and row["quote"] else []
        opposing = [ClaimQuote(aliases[row["opposing_source_id"]], row["opposing_quote"])] if row["opposing_source_id"] in allowed[claim_id] and row["opposing_quote"] else []
        assessments.append(ClaimAssessment(claim_id, row["status"], support, opposing))
    if len({row.claim_id for row in assessments}) != len(assessments) and not tolerant:
        raise WritingProviderError("duplicate_claim_review")
    if discarded:
        event("orchestra_claim_validation", component="CLAIM VERIFICATION", outcome="rejected",
              reason="unknown_claim_review", rejected_count=discarded)
    checks = [Claim(row["claim_id"], row["text"], "pdf", [aliases[alias] for alias in row["passages"]])
              for row in draft["claims"] if row["passages"]]
    reviews = {row.claim.id: row for row in review_claims(checks, assessments, evidence)}
    mapped = {"supported": "Supported", "partially_supported": "Partially supported",
              "unsupported": "Unsupported", "contradicted": "Conflicting"}
    final = []
    for row in draft["claims"]:
        if row["claim_id"] in reviews:
            match = reviews[row["claim_id"]]
            reason = deterministic.get(row["claim_id"]) if match.reason_code == "accepted" else None
            row = {**row, "status": mapped[match.status], "reason": reason or match.reason_code,
                   "support": [{"alias": reverse[quote.source_id], "quote": quote.quote} for quote in match.supporting
                               if quote.source_id in reverse]}
            if match.opposing:
                row["opposition"] = [{"alias": reverse[quote.source_id], "quote": quote.quote}
                                     for quote in match.opposing if quote.source_id in reverse]
            if guard_relevance and row["status"] == "Supported":
                excerpt = [item["quote"] for item in row["support"]]
                if not has_proposition_overlap(row["text"], excerpt):
                    row.update(status="Unsupported", reason="irrelevant_supporting_quote", support=[])
                elif not quoted_terms_supported(row["text"], excerpt):
                    row.update(status="Unsupported", reason="quoted_term_missing", support=[])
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
        retried = [row for row in job["artifacts"] if (row.get("data") or {}).get("retry")]
        target = next((row for row in saved["project"].get("sections", []) if row["id"] == step.get("section")), None)
        if step.get("retry") and (not target or target.get("body", "").strip() or len(retried) >= MAX_SECTION_RETRIES):
            # Only an empty section is redrafted; a filled one (or an exhausted retry allowance) costs no call.
            data = {"kind": "retry_skipped", "section": step.get("section"),
                    "reason": "section_has_text" if target and target.get("body", "").strip() else "retry_limit"}
        elif role == "figure":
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
                data = {"kind": "references", "section": step.get("section"), "note": "Export builds references from cited, approved sources."}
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
            assisted = False
            found, failures = {}, 0
            if step.get("assisted") and getattr(agents.transport, "name", None) == "Ollama":
                candidates, failures = await run_in_threadpool(candidate_sentences, app.state.ingestion_service, job["owner"],
                                                               papers[selected])
                if candidates:
                    try:
                        response = await dispatch(store, job, agents, "matrix", {"passages": [
                            {"id": key, "text": row["quote"]} for key, row in candidates.items()]})
                        found = assisted_cells(candidates, [{"column": row["column"], "extract_id": row["passage_id"]}
                                                            for row in response["cells"]])
                        assisted = True
                        await _save_cache(agents)
                        artifact_usage = agents.usage
                    except WritingProviderError as exc:
                        agents.cache_write = None
                        artifact_usage = {**agents.usage, "error": exc.category}
                        if exc.category in {"research_context_changed", "run_cancelled"}:
                            raise
                else:
                    assisted = True  # Nothing extractable: no call is needed to say so.
            if not assisted:
                found, failures = await run_in_threadpool(extract_paper, app.state.ingestion_service, job["owner"], papers[selected])
                found = {field: cell for field, cell in found.items() if matrix_guard(field, cell["quote"], cell["section"])}
            cells = [{"column": field, "quote": cell["quote"], "source_id": source_id,
                      "title": (papers[selected].get("publication_identity") or {}).get("title") or papers[selected].get("filename"),
                      "page": cell["page"], "section": cell["section"], "evidence_id": cell["evidence_id"]}
                     for field, cell in found.items()]
            event("orchestra_context", component="LITERATURE MATRIX", operation_id=operation, agent=role,
                  field_count=len(cells), failed_source_count=failures, assisted=assisted,
                  dispatch_count=(artifact_usage or {}).get("dispatch_count") or 0)
            if progressive:
                def fill(project):
                    review = project.get("literatureReview") or {"columns": [], "notes": {}}
                    columns = {column["id"] for column in review.get("columns", [])}
                    review["columns"] = review.get("columns", []) + [
                        {"id": field, "label": rule["label"]} for field, rule in MATRIX_FIELDS.items() if field not in columns]
                    if "locator" not in columns:
                        review["columns"].append({"id": "locator", "label": "Evidence locator"})
                    row = review.setdefault("notes", {}).setdefault(source_id, {})
                    generated = review.setdefault("generated", {}).setdefault(source_id, {})
                    for field in [*MATRIX_FIELDS, "locator"]:
                        current = row.get(field) or ""
                        # Only empty cells and cells still holding CiteWise's own earlier value are replaced.
                        if current in EMPTY_VALUES or current == generated.get(field):
                            if field == "locator":
                                value = "; ".join(dict.fromkeys(matrix_locator(c) for c in found.values() if matrix_locator(c))) or NOT_FOUND
                            else:
                                cell = found.get(field)
                                value = cell_summary(field, cell)
                            row[field] = generated[field] = value
                    if assisted:
                        review.setdefault("assisted", {})[source_id] = ASSISTED_VERSION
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
            if step.get("retry"):
                # Avoid the passages the first draft of this section used: verification rejected what it wrote from them.
                used |= {row.get("id") for artifact in job["artifacts"] if artifact.get("section") == step.get("section")
                         for row in (artifact.get("data") or {}).get("evidence", []) if isinstance(row, dict)}
            passage_limit, sentence_target = LENGTHS.get(job["request"].get("length") or "concise", LENGTHS["concise"])
            context = await run_in_threadpool(build_context, app.state.ingestion_service, job["owner"], source,
                                                papers, heading, job["request"]["instructions"],
                                                per_paper=7 if getattr(agents.transport, "name", None) == "Ollama" else 3)
            if getattr(agents.transport, "name", None) == "Ollama":
                idea = source["idea"]
                context["evidence"] = rank_indexed_windows(context["evidence"], " ".join((
                    heading, PURPOSE.get(purpose, ""), idea["topic"], idea["researchQuestions"], idea["objectives"],
                    job["request"]["instructions"])), focus=heading, avoid=used,
                    limit=passage_limit * 2 if purpose in {"limitations", "gaps"} else passage_limit)
            elif getattr(agents.transport, "compact_context", False) is True:
                context["evidence"] = [{**item, "text": item["text"][:420]} for item in context["evidence"][:4]]
            event("orchestra_context", component="EVIDENCE RETRIEVAL", operation_id=operation, project_id=job["project"],
                  agent=role, passage_count=len(context["evidence"]), source_count=len(papers), cache_hit=context["cache_hit"],
                  retrieved_source_count=len({item["paper_id"] for item in context["evidence"]}),
                  failed_source_count=context["failed_sources"])
            if purpose in {"limitations", "gaps"}:
                # Offer passages that report limitations first, so the section is written from stated limitations.
                context["evidence"] = sorted(context["evidence"], key=lambda row: not LIMITATION_CUE.search(row.get("text", "")))[:passage_limit]
            if progressive and purpose == "comparative" and len({row.get("paper_id") for row in context["evidence"]}) < COMPARISON_SOURCES:
                # A comparison needs comparable evidence from at least two sources; one source is never "compared".
                written = await persist(app, job, lambda project: mark_section_insufficient(
                    project, step["section"], job["_id"], "Comparable evidence from at least two indexed sources"))
                data = {"kind": "draft", "section": step.get("section"), "text": "", "claims": [], "written": written,
                        "skipped": "single_source_comparison", "retry": bool(step.get("retry"))}
                artifact = {"role": role, "section": step.get("section"), "data": data, "usage": {}}
                await store.finish_step(job, artifact, final_status="completed")
                return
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
            if role in {"section", "literature"} and purpose not in SUMMARY_ROLES:
                payload["sentence_target"] = sentence_target
            if progressive and role in {"section", "literature"}:
                written = [row for row in saved_project["sections"] if row["id"] != step.get("section") and row["body"].strip()
                           and section_role(row["title"]) not in {"keywords", "references", "search_methods"}]
                payload["written_sections"] = [{"heading": row["title"], "summary": row["body"][:240]} for row in written][-5:]
                if purpose in {"abstract", "conclusion"}:
                    # The summary is written from the source passages behind verified statements. The body text
                    # itself is not sent: the local model copied it verbatim, and copies are rejected as duplicates.
                    payload["written_sections"] = [{"heading": row["title"]} for row in written][-8:]
                    payload["prior_sections"] = [row["title"] for row in written][:12]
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
                    summary = purpose in SUMMARY_ROLES
                    review = is_review(source["idea"].get("paperType") or "Review")
                    data["written"] = await persist(app, job, lambda project: write_generated_section(
                        project, step["section"], frame_summary(project, data, purpose, review) if summary else data,
                        job["_id"], summary=summary, purpose=purpose))
                    data["retry"] = bool(step.get("retry"))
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
            "ollama_queue_timeout", "ollama_empty_output",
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
    sections = {row["id"]: row for row in project.get("sections", [])
                if section_role(row["title"]) not in SUMMARY_ROLES}
    by_section = {}
    for claim in project.get("claims", []):
        section = sections.get(claim.get("sectionId"))
        if (not section or claim.get("status") != "Supported" or not claim.get("passageId")
                or not claim.get("passage") or not claim.get("text")
                or claim["text"] not in section.get("body", "")):
            continue
        by_section.setdefault(section["id"], []).append(claim)
    groups = sorted(by_section.values(), key=lambda claims:
                    section_role(sections[claims[0]["sectionId"]]["title"]) not in {"discussion", "comparative", "limitations"})
    ordered = (claims[index] for index in range(max(map(len, groups), default=0))
               for claims in groups if index < len(claims))
    rows, seen = [], set()
    for claim in ordered:
        if claim["passageId"] in seen:
            continue
        seen.add(claim["passageId"])
        locator = claim.get("locator") or ""
        rows.append({"alias": f"p{len(rows) + 1}", "id": claim["passageId"], "source_id": claim.get("sourceId"),
                     "paper_id": claim["passageId"].split(":", 1)[0], "identity": claim.get("identity") or "",
                     "title": "", "page": int(locator) if locator.isdigit() else None,
                     "section": None if locator.isdigit() else locator or None,
                     "source_format": claim.get("sourceFormat") or "pdf", "version": claim.get("evidenceVersion"),
                     # Only source text: the writer summarizes the evidence instead of copying body sentences,
                     # and verification later reads ``passage``, never a generated sentence.
                     "text": (claim.get("passage") or "")[:850],
                     "passage": claim.get("passage") or ""})
        if len(rows) == limit:
            break
    return rows


def pack_batches(claims, max_claims=VERIFY_BATCH_CLAIMS, max_chars=VERIFY_BATCH_CHARS):
    """Group claims into bounded verification batches.

    A batch's size is what its prompt actually carries: each claim's text plus every distinct cited passage
    once (``_evidence_batch`` aliases a shared passage a single time). Claims keep manuscript order.
    """
    groups, batch, seen, size = [], [], set(), 0
    for claim in claims:
        rows = claim_passages(claim)
        weight = len(claim["text"]) + sum(len(row["text"][:850]) for row in rows if row["id"] not in seen)
        if batch and (len(batch) >= max_claims or size + weight > max_chars):
            groups.append(batch)
            batch, seen, size = [], set(), 0
            weight = len(claim["text"]) + sum(len(row["text"][:850]) for row in rows)
        batch.append(claim)
        seen.update(row["id"] for row in rows)
        size += weight
    if batch:
        groups.append(batch)
    return groups


def _evidence_batch(claims):
    """Alias every cited source passage of a batch once. Returns (aliases, evidence rows, claim alias lists)."""
    aliases, evidence, cited = {}, [], {}
    for claim in claims:
        ids = []
        for row in claim_passages(claim):
            if row["id"] not in aliases:
                aliases[row["id"]] = f"e{len(aliases) + 1}"
                evidence.append({"alias": aliases[row["id"]], "id": row["id"], "text": row["text"][:850]})
            ids.append(aliases[row["id"]])
        cited[claim["id"]] = list(dict.fromkeys(ids))
    return aliases, evidence, cited


def _outcome(row, evidence):
    by_alias = {item["alias"]: item["id"] for item in evidence}
    support = (row.get("support") or [{}])[0]
    return {"status": row["status"], "reason": row.get("reason"), "quote": support.get("quote"),
            "passageId": by_alias.get(support.get("alias"))}


async def recover_claim_evidence(app, job, agents, store, claims, outcomes, allowance):
    """Try one independently checked batch of alternative evidence before editing claims."""
    candidates = [claim for claim in claims
                  if claim.get("origin") == GENERATED and outcomes.get(claim["id"], {}).get("status") == "Unsupported"][:4]
    if not candidates or allowance < 1 or not hasattr(app.state, "ingestion_service"):
        return {}, []
    papers = await check_source_versions(app, job)
    group, alternatives = [], {}
    for claim in candidates:
        original = claim_passages(claim)
        # Preserve study attribution. Look for a better passage in the same approved papers.
        source_ids = {row.get("sourceId") for row in original}
        if len(source_ids) != 1:
            continue
        cited_papers = {ref["paperId"] for ref in job["snapshot"]["references"] if ref["id"] in source_ids}
        pool = {key: paper for key, paper in papers.items() if key in cited_papers}
        if not pool:
            continue
        context = await run_in_threadpool(build_context, app.state.ingestion_service, job["owner"],
                                          job["snapshot"], pool, claim["text"], "", per_paper=4)
        old_ids = {row["id"] for row in original}
        rows = rank_indexed_windows([row for row in context["evidence"] if row["id"] not in old_ids],
                                    claim["text"], limit=2)
        found = [{"id": row["id"], "text": row["text"], "sourceId": row["source_id"],
                  "locator": str(row["page"] or row["section"]), "version": row["version"],
                  "sourceFormat": row["source_format"], "identity": row["identity"]}
                 for row in rows if has_proposition_overlap(claim["text"], [row["text"]])]
        if found:
            alternatives[claim["id"]] = found
            group.append({**claim, "evidencePassages": found})
    if not group:
        return {}, []
    _, evidence, cited = _evidence_batch(group)
    checks = [{"claim_id": f"k{index}", "text": claim["text"], "passages": cited[claim["id"]],
               "status": "Not checked", "support": []} for index, claim in enumerate(group, 1)]
    real_ids = {row["claim_id"]: claim["id"] for row, claim in zip(checks, group)}
    try:
        reviewed = await dispatch(store, job, agents, "verify", {
            "claims": [{key: row[key] for key in ("claim_id", "text", "passages")} for row in checks],
            "passages": [{"id": row["alias"], "text": row["text"]} for row in evidence]})
        checked = verified_artifact({"claims": checks, "evidence": evidence}, reviewed,
                                    guard_relevance=True, tolerant=True)
        await _save_cache(agents)
    except WritingProviderError as exc:
        agents.cache_write = None
        if exc.category in {"research_context_changed", "run_cancelled", "provider_accounting_unavailable",
                            "ollama_unreachable"}:
            raise
        return {}, [{**agents.usage, "stage": "evidence_remap", "error": exc.category}]
    recovered = {}
    for row in checked["claims"]:
        if row["status"] == "Supported" and row["support"]:
            claim_id = real_ids[row["claim_id"]]
            outcome = _outcome(row, evidence)
            match = next(item for item in alternatives[claim_id] if item["id"] == outcome["passageId"])
            recovered[claim_id] = {**outcome, "reason": "evidence_mapping_corrected", "replacementPassage": match}
    return recovered, [{**agents.usage, "stage": "evidence_remap"}]


async def _save_cache(agents):
    if agents.cache and agents.cache_write:
        try:
            await agents.cache.save(*agents.cache_write)
        except Exception:
            pass
    agents.cache_write = None


async def revision_allowance(store, job):
    """Model calls revision may use without starving later stages (summary sections and their check)."""
    later = job.get("stages", [])[job.get("cursor", 0) + 1:]
    reserve = sum(2 if stage["role"] == "final_verify" else 1 for stage in later if stage["role"] not in NO_MODEL)
    current = job.get("dispatches", 0)
    finder = getattr(store, "find", None)
    if finder:
        try:
            current = ((await finder(job["owner"], job["project"], job["_id"])) or {}).get("dispatches", current)
        except Exception:
            pass
    return max(0, job["request_limit"] - current - reserve)


async def revise_claims(job, agents, store, claims, ollama, max_calls=None):
    """One bounded revision attempt for unsupported generated claims, re-verified against the same passages.

    A revision is accepted only when the verifier and the deterministic checks find it Supported by a
    quotation from the claim's own source passages. Nothing outside those passages can enter the text.
    """
    revised, usage, spent = {}, [], 0
    for start in range(0, len(claims), REVISE_BATCH_CLAIMS):
        if max_calls is not None and spent + 2 > max_calls:
            usage.append({"stage": "revise", "skipped": "revision_budget_reserved", "claims": len(claims) - start})
            break
        spent += 2
        group = claims[start:start + REVISE_BATCH_CLAIMS]
        _, evidence, cited = _evidence_batch(group)
        alias_of = {claim["id"]: f"k{index}" for index, claim in enumerate(group, 1)}
        real_id = {alias: claim_id for claim_id, alias in alias_of.items()}
        try:
            proposal = await dispatch(store, job, agents, "revise", {
                "claims": [{"claim_id": alias_of[claim["id"]], "text": claim["text"], "passages": cited[claim["id"]]} for claim in group],
                "passages": [{"id": row["alias"], "text": row["text"]} for row in evidence]})
            await _save_cache(agents)
            usage.append({**agents.usage, "stage": "revise"})
            by_id = {claim["id"]: claim for claim in group}
            candidates = []
            for row in proposal["revisions"]:
                claim = by_id.get(real_id.get(row["claim_id"]))
                text, problem = clean_generated_sentence(row.get("text") or "")
                if problem:
                    continue  # A revision may not adopt a source's first-person voice either.
                ids = [alias for alias in row.get("evidence_ids") or [] if claim and alias in cited[claim["id"]]]
                if (not claim or not ids or not complete_sentence(text) or len(text) > 600
                        or text.casefold() == claim["text"].casefold() or any(item["claim_id"] == alias_of[claim["id"]] for item in candidates)):
                    continue
                candidates.append({"claim_id": alias_of[claim["id"]], "text": text, "passages": ids, "status": "Not checked", "support": []})
            if not candidates:
                continue
            reviewed = await dispatch(store, job, agents, "verify", {
                "claims": [{"claim_id": row["claim_id"], "text": row["text"], "passages": row["passages"]} for row in candidates],
                "passages": [{"id": row["alias"], "text": row["text"]} for row in evidence]})
            usage.append({**agents.usage, "stage": "revise_verify"})
            checked = verified_artifact({"evidence": evidence, "claims": candidates}, reviewed, guard_relevance=ollama,
                                        tolerant=True)
            await _save_cache(agents)
        except WritingProviderError as exc:
            agents.cache_write = None
            usage.append({**agents.usage, "error": exc.category})
            if exc.category in {"research_context_changed", "run_cancelled", "ollama_unreachable"}:
                raise
            break  # Budget, timeout or invalid output: fall back to removing the claims.
        for row in checked["claims"]:
            if row["status"] == "Supported" and row.get("support"):
                revised[real_id[row["claim_id"]]] = {**_outcome(row, evidence), "revisedText": row["text"],
                                            "reason": "revised_from_evidence"}
    return revised, usage


async def final_verification(app, job, agents, store):
    """Verify all pending generated claims in bounded batches, revise unsupported ones once, then apply."""
    saved = await app.state.studio_repository.find(job["owner"], job["project"])
    if not saved or saved["version"] != job["project_version"]:
        raise WritingProviderError("research_context_changed")
    claims = pending_claims(saved["project"])
    ollama = getattr(agents.transport, "name", None) == "Ollama"
    outcomes, usage, failed = {}, [], 0
    checkable = claims
    if ollama:
        # The local verifier may only quote a candidate extract that shares proposition terms with the claim.
        # A claim without one cannot be supported, so it is decided deterministically, without a model call.
        checkable = []
        for claim in claims:
            _, evidence, cited = _evidence_batch([claim])
            extracts = _numbered_extracts([{"id": row["alias"], "text": row["text"]} for row in evidence], 480)
            if candidate_extracts({"text": claim["text"], "passages": cited[claim["id"]]}, extracts):
                checkable.append(claim)
            else:
                outcomes[claim["id"]] = {"status": "Unsupported", "reason": "no_overlapping_extract",
                                         "quote": None, "passageId": None}
    groups = pack_batches(checkable)
    batch_count = len(groups)
    deterministic = len(outcomes)
    retried, requeued = set(), set()
    while groups:
        group = groups.pop(0)
        _, evidence, cited = _evidence_batch(group)
        # Short claim aliases keep prompts and structured output small; they map back after the check.
        alias_of = {claim["id"]: f"k{index}" for index, claim in enumerate(group, 1)}
        pseudo = {"evidence": evidence, "claims": [{"claim_id": alias_of[claim["id"]], "text": claim["text"], "status": "Not checked",
                                                    "passages": cited[claim["id"]], "support": []} for claim in group]}
        try:
            reviewed = await dispatch(store, job, agents, "verify", {
                "claims": [{"claim_id": row["claim_id"], "text": row["text"], "passages": row["passages"]} for row in pseudo["claims"]],
                "passages": [{"id": row["alias"], "text": row["text"]} for row in evidence]})
            checked = verified_artifact(pseudo, reviewed, guard_relevance=ollama, tolerant=True)
            # Cache only a response that passed validation, so a retry never replays a rejected answer.
            await _save_cache(agents)
        except WritingProviderError as exc:
            agents.cache_write = None
            if exc.category == "model_context_too_large" and len(group) > 1:
                # Split an oversized batch instead of sending the whole manuscript at once.
                middle = len(group) // 2
                groups[:0] = [group[:middle], group[middle:]]
                batch_count += 1
                continue
            usage.append({**agents.usage, "error": exc.category})
            key = tuple(claim["id"] for claim in group)
            if exc.category in {"unknown_claim", "duplicate_claim_review", "invalid_agent_output", "truncated"} and key not in retried:
                # One bounded retry for malformed structured output; the checks themselves are unchanged.
                retried.add(key)
                groups.insert(0, group)
                batch_count += 1
                continue
            if exc.category in {"provider_rate_limited", "provider_busy", "ollama_timeout", "ollama_queue_timeout", "ollama_unreachable",
                                "research_context_changed", "run_cancelled", "budget_exhausted", "provider_accounting_unavailable"}:
                raise
            failed += 1
            continue
        usage.append(agents.usage)
        real_id = {alias: claim_id for claim_id, alias in alias_of.items()}
        unreviewed = []
        for row in checked["claims"]:
            if row.get("reason") in UNREVIEWED_REASONS:
                unreviewed.append(real_id[row["claim_id"]])
            elif row["status"] != "Not checked":
                outcomes[real_id[row["claim_id"]]] = _outcome(row, evidence)
        # Claims the verifier skipped or answered twice are checked once more on their own batch;
        # if they are still unanswered they stay "Not checked" and the manuscript reports verification incomplete.
        again = [claim for claim in group if claim["id"] in unreviewed and claim["id"] not in requeued]
        if again:
            requeued.update(claim["id"] for claim in again)
            groups.append(again)
            batch_count += 1

    check_pdf_quotes = ollama and hasattr(app.state, "ingestion_service")
    original_rejections = await check_original_pdf_quotes(app, job, claims, outcomes) if check_pdf_quotes else {}
    for claim_id, reason in original_rejections.items():
        outcomes[claim_id] = {"status": "Unsupported", "reason": reason, "quote": None, "passageId": None}

    recoverable = any(claim.get("origin") == GENERATED and outcomes.get(claim["id"], {}).get("status") == "Unsupported"
                      for claim in claims)
    recovered, recovery_usage = await recover_claim_evidence(app, job, agents, store, claims, outcomes,
                                                            await revision_allowance(store, job) if ollama and recoverable else 0)
    outcomes.update(recovered)
    usage += recovery_usage

    # The Abstract and Conclusion restate already-verified body text, so an unsupported summary sentence is
    # removed rather than rewritten (measured: no summary rewrite was ever accepted, at two calls per batch).
    roles = {row["id"]: section_role(row["title"]) for row in saved["project"].get("sections", [])}
    removable = [claim for claim in claims if claim.get("origin") == GENERATED
                 and roles.get(claim.get("sectionId")) not in SUMMARY_ROLES
                 and outcomes.get(claim["id"], {}).get("status") in REMOVE_STATUSES][:REVISE_MAX_CLAIMS]
    allowance = await revision_allowance(store, job) if removable else 0
    revised, revision_usage = (await revise_claims(job, agents, store, removable, ollama, allowance)
                               if removable else ({}, []))
    usage += revision_usage
    for claim_id, outcome in revised.items():
        outcomes[claim_id] = {**outcome, "originalStatus": outcomes[claim_id]["status"]}

    if check_pdf_quotes:
        changed = [claim for claim in claims if claim["id"] in revised or claim["id"] in recovered]
        changed_rejections = await check_original_pdf_quotes(app, job, changed, outcomes)
        for claim_id, reason in changed_rejections.items():
            revised.pop(claim_id, None)
            recovered.pop(claim_id, None)
            outcomes[claim_id] = {"status": "Unsupported", "reason": reason, "quote": None, "passageId": None}
        event("orchestra_pdf_quote_validation", operation_id=job["_id"], rejected_count=len(original_rejections),
              recovery_rejected_count=len(changed_rejections))

    def apply(project):
        removed = apply_verification(project, outcomes, job["_id"])
        summary = verification_summary(project, removed, job["_id"], failed)
        summary["revised"] = (summary.get("revised") or [])[-40:] + [
            {"claimId": claim_id, "text": outcome["revisedText"]} for claim_id, outcome in revised.items()]
        return removed, summary

    removed, summary = await persist(app, job, apply)
    event("orchestra_claim_validation", component="FINAL VERIFICATION", operation_id=job["_id"], agent="final_verify",
          claim_count=len(claims), batch_count=batch_count, failed_batch_count=failed, removed_count=len(removed),
          deterministic_count=deterministic, remapped_count=len(recovered),
          revision_attempts=len(removable), revised_count=len(revised),
          supported_count=summary["counts"].get("Supported", 0), dispatch_count=sum(row.get("dispatch_count") or 0 for row in usage))
    totals = {"total_dispatch_count": sum(row.get("dispatch_count") or 0 for row in usage),
              "total_input_tokens": sum(row.get("input_tokens") or 0 for row in usage),
              "total_output_tokens": sum(row.get("output_tokens") or 0 for row in usage)}
    return ({"kind": "final_verification", "claim_count": len(claims), "batch_count": batch_count, "failed_batches": failed,
             "deterministic": deterministic,
             "outcomes": len(outcomes), "removed": removed, "revision_attempts": len(removable), "revised": len(revised),
             "summary": summary},
            {"batches": usage, **totals})


async def check_original_pdf_quotes(app, job, claims, outcomes):
    checks = {}
    rejected = {}
    if not claims:
        return rejected
    references = {ref["id"]: ref["paperId"] for ref in job["snapshot"]["references"]}
    for claim in claims:
        outcome = outcomes.get(claim["id"], {})
        quote = outcome.get("quote")
        if outcome.get("status") not in {"Supported", "Partially supported"} or not quote:
            continue
        passage = outcome.get("replacementPassage") or next(
            (row for row in claim_passages(claim) if row["id"] == outcome.get("passageId")), {})
        source_format = passage.get("sourceFormat") or (
            claim.get("sourceFormat") if passage.get("id") == claim.get("passageId") else None)
        if source_format in {"jats", "xml"}:
            continue
        if source_format != "pdf" and not any(char.isdigit() for char in outcome.get("revisedText", claim["text"])):
            continue
        paper = references.get(passage.get("sourceId"))
        locator = str(passage.get("locator") or "")
        if not paper or not re.fullmatch(r"[1-9][0-9]{0,4}", locator):
            rejected[claim["id"]] = "original_pdf_page_unavailable"
            continue
        checks.setdefault(paper, []).append((claim["id"], int(locator), quote))
    if not checks:
        return rejected
    papers = await check_source_versions(app, job)
    for paper, rows in checks.items():
        if papers.get(paper, {}).get("source_format") in {"jats", "xml"}:
            continue
        try:
            content = await run_in_threadpool(app.state.ingestion_service.read_original, papers[paper])
            pages = await run_in_threadpool(original_page_texts, content, {number for _, number, _ in rows})
        except (OSError, RuntimeError, ValueError, KeyError):
            pages = {}
        for claim_id, number, quote in rows:
            if not pages.get(number):
                rejected[claim_id] = "original_pdf_page_unavailable"
            elif not quote_matches_pdf_page(quote, pages[number]):
                rejected[claim_id] = "original_pdf_quote_mismatch"
    return rejected


async def check_source_versions(app, job):
    papers = await owned_papers(app.state.paper_repository, job["owner"], job["snapshot"]["references"])
    if not source_versions_match(job["source_versions"], papers):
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
