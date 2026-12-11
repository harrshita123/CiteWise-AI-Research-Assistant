"""Research Studio persistence and writing, separate from research Q&A."""
import asyncio
import json
import re
from datetime import datetime, timedelta, timezone
from functools import partial
from anyio import from_thread
from hashlib import sha256
from io import BytesIO
from time import monotonic
from uuid import uuid4
from types import SimpleNamespace
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError
from starlette.datastructures import Headers
from starlette.concurrency import run_in_threadpool

from ..config import get_settings
from ..dependencies import get_current_user
from ..models import UserResponse
from ..providers.gemini_reference_topics import GeminiReferenceTopics
from ..providers.gemini_studio import GeminiStudioAdapter
from ..repositories.studio_projects import ProjectConflict, ProjectDeleted
from ..services.claim_correction import keep_server_owned
from ..services.evidence_acquisition import acquire_evidence, extract_evidence
from ..services.pdf_structure import analyze_pdf_structure
from ..services.publication_identity import extracted_paper_metadata
from ..services.orchestra_materials import version as source_version
from ..services.orchestra_runs import stable_hash
from ..services.manuscript_plan import clean_keywords, valid_domain
from ..services.reference_topics import ReferenceCache, fingerprint, gather_context, recommend_reference
from ..services.evidence_recovery import (coverage_recovery_target, section_focus, eligible, known_keys, measure_coverage, record_keys, recovery_queries,
                                          research_questions, source_from_record)
from ..services.reference_topics import screen_literature
from ..services.manuscript_visuals import suggestions as visual_suggestions
from ..services.studio_discovery import StudioSearch, log, recommend
from ..services.studio_full_text import FullTextError, attach_full_text_grants, open_grant
from ..services.studio_preparation import prepare
from ..services.studio_model_runtime import StudioSemanticVerifier
from ..services.verification_gates import ready_for_research
from ..services.studio_writing import LocalWritingAdapter, WritingProviderError, context_and_draft, section_kind
from ..telemetry import event, stage
from .papers import get_upload_lock, upload_paper

reference_cache = ReferenceCache()

router = APIRouter(prefix="/api/v1/studio/projects", tags=["research-studio"])


class ProjectSave(BaseModel):
    version: int = Field(ge=0, le=2_000_000_000)
    project: dict


class AcquireReferences(BaseModel):
    version: int = Field(gt=0)
    source_ids: list[str] = Field(min_length=1, max_length=8)


class RecoverEvidence(BaseModel):
    version: int = Field(ge=1)
    # A configurable initial target (about 8-15 full texts suits a broad narrative review); never a requirement.
    target: int = Field(default=8, ge=1, le=20)
    max_attempts: int = Field(default=12, ge=0, le=20)
    auto_approve: bool = False
    check_question_coverage: bool = False
    # Find evidence for one manuscript section (its unsupported statements and missing evidence) instead of the whole topic.
    section_id: str | None = Field(default=None, max_length=128)


RECOVERY_SECONDS = 240


class PrepareResearch(BaseModel):
    version: int = Field(gt=0)


class UnderstandRequest(BaseModel):
    version: int = Field(gt=0)


class WritingRequest(BaseModel):
    version: int = Field(gt=0)
    section_id: str = Field(min_length=1, max_length=128)
    task: Literal["Draft section", "Explain selected text", "Improve writing", "Find related sources",
                  "Compare research papers", "Identify missing evidence", "Suggest a revision",
                  "Check claims and citations", "Ask about selected text"]
    instructions: str = Field(default="", max_length=2000)
    selected: str = Field(default="", max_length=3000)


def repository(request):
    if getattr(request.app.state, "demo_mode", False):
        raise HTTPException(503, "Research Studio is unavailable in Demo Mode.")
    return request.app.state.studio_repository


def validate(project, project_id):
    lists = ("sections", "approved", "candidates", "trace", "followed", "gaps", "claims", "suggestions", "versions")
    texts = ("id", "updated", "title", "topic", "current", "paperType")
    if (project.get("id") != project_id or project.get("mode") not in ("new", "similar")
            or not all(isinstance(project.get(field), str) for field in texts)
            or not isinstance(project.get("ratings"), dict)
            or type(project.get("step")) is not int
            or not 0 <= project["step"] < (7 if project.get("mode") == "new" else 6)
            or any(not isinstance(project.get(field), list) for field in lists)
            or len(json.dumps(project, ensure_ascii=True)) > 2_000_000):
        raise HTTPException(422, "Invalid or oversized research project.")
    text_context = ("objectives", "problem", "direction", "researchQuestions", "decisions", "contribution", "findings")
    outline = project.get("preparedOutline", [])
    if (any(field in project and not isinstance(project[field], str) for field in text_context)
            or not isinstance(outline, list) or len(outline) > 16
            or any(not isinstance(heading, str) or len(heading) > 110 for heading in outline)
            or any(not isinstance(source, str) for source in project["approved"])
            or any(not isinstance(item, dict) or not all(isinstance(item.get(field), str) for field in ("id", "title", "body"))
                   for item in project["sections"])
            or len({item["id"] for item in project["sections"]}) != len(project["sections"])
            or any(not isinstance(source, dict) or not isinstance(source.get("id"), str)
                   or (source.get("paperId") is not None and not isinstance(source["paperId"], str))
                   for source in project["candidates"])
            or any(not isinstance(item, dict) or not isinstance(item.get("description"), str) for item in project["gaps"])
            or any(not isinstance(item, dict) or not isinstance(item.get("text"), str) for item in project["claims"])):
        raise HTTPException(422, "Invalid project sections or sources.")


@router.get("/reference-topics/{paper_id}")
async def reference_topics(paper_id: str, request: Request, user: UserResponse = Depends(get_current_user)):
    repository(request)
    paper = await request.app.state.paper_repository.find(user.id, paper_id)
    if not paper or paper.get("status") not in {"ready", "needs_review"}:
        raise HTTPException(404, "Reference paper not available.")
    if (problem := getattr(request.app.state, "studio_model_problem", None)) and problem.startswith("ollama_"):
        raise HTTPException(503, f"Local AI is unavailable ({problem}).")
    started, operation = monotonic(), uuid4().hex
    identity = paper.get("publication_identity") or {}
    extracted = extracted_paper_metadata(paper.get("identity_input") or {}) or {}
    bibliographic_title = identity.get("title") or extracted.get("title")
    title = bibliographic_title or paper.get("filename", "").removesuffix(".pdf")
    abstract = identity.get("abstract") or extracted.get("abstract") or ""
    chunks = []
    if ready_for_research(paper) and paper.get("chunk_count"):
        try:
            chunks = await run_in_threadpool(request.app.state.ingestion_service.vectors.sample,
                                             user.id, paper_id, paper["chunk_count"], 32)
        except Exception:
            log("REFERENCE PASSAGES", operation, started, "unavailable", reason="index_unavailable")
    sections = " ".join(chunk.section or "" for chunk in chunks).casefold()
    if not all(any(key in sections for key in names) for names in (
        ("abstract", "introduction"), ("method", "design", "protocol"), ("result", "finding", "discussion"),
    )):
        try:
            ingestion = request.app.state.ingestion_service
            def inspect():
                settings = ingestion.settings
                return analyze_pdf_structure(ingestion.read_original(paper), settings.max_pdf_pages, settings.max_pdf_characters,
                                             {"title": identity.get("title") or extracted.get("title")})
            structure = await run_in_threadpool(inspect)
            if not (identity.get("title") or extracted.get("title")) and structure["title"]:
                title = bibliographic_title = structure["title"]
            sections = structure["sections"]
            chunks = [*chunks, *(SimpleNamespace(section=item["name"], text=item["excerpt"], page_number=item["page"])
                                for item in sections if item["excerpt"] and item["kind"] != "references")]
        except Exception:
            log("REFERENCE STRUCTURE", operation, started, "unavailable", reason="original_pdf_unavailable")
    context = gather_context(title, abstract, chunks)
    log("PAPER ANALYSIS", operation, started, passage_count=len(context["passages"]), abstract_available=bool(abstract))
    ingestion = request.app.state.ingestion_service
    scope = (user.id, paper_id, str(paper.get("updated_at")), paper.get("file_hash"), paper.get("chunk_count"))
    try:
        library = await request.app.state.paper_repository.list_for_user(user.id, 100, 0, "ready")
        library_unavailable = False
    except Exception:
        library, library_unavailable = [], True
    provider = getattr(request.app.state, "studio_topic_provider", None)
    runtime = getattr(request.app.state, "studio_model_runtime", None)
    accounted = runtime.scoped(operation) if runtime and ready_for_research(paper) else None
    if accounted and getattr(runtime.transport, "busy", lambda: False)():
        # The local model runs one generation at a time. Waiting behind a manuscript run made this
        # request time out; answer at once and let the author retry when the model is free.
        log("TOPIC GENERATION", operation, started, "deferred", reason="local_model_busy")
        raise HTTPException(503, "Local AI is busy writing a manuscript. Try topic suggestions again when it finishes.",
                            headers={"Retry-After": "30"})
    if accounted:
        provider = GeminiReferenceTopics(accounted)
    result = await run_in_threadpool(recommend_reference, request.app.state.discovery_service, context,
                                     library, paper, operation, embeddings=getattr(ingestion, "embeddings", None),
                                     library_unavailable=library_unavailable,
                                     provider=provider,
                                     cache=reference_cache, scope=scope,
                                     has_bibliographic_title=bool(bibliographic_title))
    if accounted:
        result["model_dispatch_count"] = accounted.dispatches
        if accounted.name == "Ollama" and result.get("model_error"):
            raise HTTPException(502, f"Local AI could not suggest topics ({result['model_error']}).")
    log("REFERENCE TOPICS RESPONSE", operation, started, recommendation_count=len(result["directions"]),
        dispatch_count=result["dispatch_count"], model_dispatch_count=result["model_dispatch_count"])
    secret = get_settings().session_signing_secret
    result["literature"] = attach_full_text_grants(result["literature"], user.id, secret)
    # Add owner-signed capabilities to the response without modifying cached directions.
    result["directions"] = [{**row, "sources": attach_full_text_grants(row["sources"], user.id, secret)}
                            for row in result["directions"]]
    return result


async def acquire_source(source, user, request, settings, operation=None):
    paper_repository = request.app.state.paper_repository
    try:
        grant = open_grant(source.get("fullTextGrant"), user.id, settings.session_signing_secret)
        if grant.get("record") != source.get("registryId"):
            raise FullTextError("grant_source_mismatch")
        existing = await paper_repository.find_by_studio_record(user.id, grant["record"])
        if existing:
            return {"status": "evidence_indexed" if ready_for_research(existing) else "full_text_retrieved",
                    "paper_id": str(existing["_id"])}
        client = getattr(getattr(request.app.state, "discovery_service", None), "client", None)
        evidence = await run_in_threadpool(acquire_evidence, grant, settings.max_pdf_size_mb * 1024 * 1024,
                                           client, operation)
    except FullTextError as error:
        return {"status": "full_text_unavailable", "reason": str(error)}

    # Structured full text (e.g. PMC JATS XML) is indexed as section-anchored evidence.
    if evidence.fmt != "pdf":
        return await ingest_structured_evidence(evidence, grant, user, request, settings)

    content = evidence.content
    digest = sha256(content).hexdigest()
    existing = await paper_repository.find_by_hash(user.id, digest)
    if existing:
        return {"status": "evidence_indexed" if ready_for_research(existing) else "full_text_retrieved",
                "paper_id": str(existing["_id"])}
    title = re.sub(r"[^\w .,-]", " ", grant["title"]).strip()[:170] or "Open access paper"
    file = UploadFile(BytesIO(content), filename=title + ".pdf",
                      headers=Headers({"content-type": "application/pdf"}))
    try:
        result = await upload_paper(request, file, user, paper_repository,
                                    request.app.state.ingestion_service, get_upload_lock(request))
    except HTTPException as error:
        if error.status_code == 409:
            winner = await paper_repository.find_by_hash(user.id, digest)
            if winner and ready_for_research(winner):
                return {"status": "evidence_indexed", "paper_id": str(winner["_id"])}
        return {"status": "processing_failed", "reason": f"upload_http_{error.status_code}"}
    finally:
        await file.close()
    await paper_repository.update(user.id, result.paper.id, studio_open_record=grant["record"])
    return {"status": "evidence_indexed" if result.paper.status == "ready" else "full_text_retrieved",
            "paper_id": result.paper.id}


async def ingest_structured_evidence(evidence, grant, user, request, settings):
    """Index non-PDF full text (JATS XML) as section-anchored evidence and link it to the project.

    Creates a research-ready library record (section locators, no PDF storage) and
    indexes its chunks into the same vector store the PDF path uses.
    """
    paper_repository = request.app.state.paper_repository
    ingestion = request.app.state.ingestion_service
    digest = sha256(evidence.content).hexdigest()
    existing = await paper_repository.find_by_hash(user.id, digest)
    if existing:
        return {"status": "evidence_indexed" if ready_for_research(existing) else "full_text_retrieved",
                "paper_id": str(existing["_id"])}
    try:
        tokenizer = ingestion.embeddings.tokenizer()
        summary, chunks = await run_in_threadpool(
            extract_evidence, evidence, tokenizer, settings.max_pdf_pages, settings.max_pdf_characters)
    except Exception:
        return {"status": "processing_failed", "reason": "structured_text_extraction_failed"}
    paper_id = uuid4().hex
    title = re.sub(r"[^\w .,:;()\-]", " ", grant["title"]).strip()[:255] or "Open access article"
    paper = {
        "_id": paper_id, "owner_id": user.id, "filename": title, "file_hash": digest,
        "status": "processing", "storage_provider": "none", "source_format": evidence.fmt,
        "embedding_model": ingestion.embeddings.model_name,
        "embedding_dimensions": ingestion.embeddings.dimensions,
        "created_at": datetime.now(timezone.utc), "studio_open_record": grant["record"],
        "publication_identity": {"status": "verified_fulltext", "title": grant["title"],
                                 "doi": grant.get("doi"), "source": evidence.provider,
                                 "reference": evidence.source_ref, "locator_kind": evidence.locator_kind},
    }
    try:
        await paper_repository.create(paper)
    except DuplicateKeyError:
        winner = await paper_repository.find_by_hash(user.id, digest)
        if winner:
            return {"status": "evidence_indexed" if ready_for_research(winner) else "full_text_retrieved",
                    "paper_id": str(winner["_id"])}
        return {"status": "processing_failed", "reason": "duplicate_record"}
    try:
        await run_in_threadpool(ingestion.index_sections, user.id, paper_id, chunks)
        await paper_repository.update(user.id, paper_id, status="ready", page_count=0,
                                      chunk_count=len(chunks), section_count=summary.get("section_count", 0))
    except Exception:
        try:
            await run_in_threadpool(ingestion.vectors.remove, user.id, paper_id)
            await paper_repository.remove(user.id, paper_id)
        except Exception:
            await paper_repository.update(user.id, paper_id, status="failed", error="Evidence indexing failed.")
        return {"status": "processing_failed", "reason": "structured_indexing_failed"}
    return {"status": "evidence_indexed", "paper_id": paper_id}


@router.post("/{project_id}/acquire")
async def acquire_references(project_id: UUID, body: AcquireReferences, request: Request,
                             user: UserResponse = Depends(get_current_user)):
    settings = get_settings()
    origin = request.headers.get("origin")
    if origin and origin not in settings.cors_origins:
        raise HTTPException(403, "This request origin is not allowed.")
    operation = str(project_id)
    saved = await repository(request).find(user.id, operation)
    if saved is None or saved["version"] != body.version:
        raise HTTPException(409, "Save the latest project before retrieving full text.")
    project = saved["project"]
    approved = set(project["approved"])
    candidates = {row["id"]: row for row in project["candidates"]}
    ids = list(dict.fromkeys(body.source_ids))
    if any(source_id not in approved or source_id not in candidates for source_id in ids):
        raise HTTPException(403, "Approve the source before retrieving full text.")
    lock = getattr(request.app.state, "studio_acquisition_lock", None)
    if lock is None:
        lock = request.app.state.studio_acquisition_lock = asyncio.Lock()
    if lock.locked():
        raise HTTPException(429, "Another reference batch is being processed.", headers={"Retry-After": "5"})
    results = []
    async with lock:
        log("REFERENCE APPROVAL", operation, monotonic(), source_count=len(ids))
        for source_id in ids:
            started = monotonic()
            try:
                result = await acquire_source(candidates[source_id], user, request, settings, operation)
            except Exception:
                result = {"status": "processing_failed", "reason": "import_unavailable"}
            log("FULL TEXT ACQUISITION", operation, started, result["status"], reason=result.get("reason"))
            results.append({"source_id": source_id, **result})
    return {"sources": results}


@router.get("/{project_id}/visual-suggestions")
async def suggest_visuals(project_id: UUID, request: Request, user: UserResponse = Depends(get_current_user)):
    """Deterministic figure and table suggestions from the saved project (no model call, no invented values)."""
    saved = await repository(request).find(user.id, str(project_id))
    if saved is None:
        raise HTTPException(404, "Project not found.")
    return visual_suggestions(saved["project"])


@router.post("/{project_id}/recover-evidence")
async def recover_evidence(project_id: UUID, body: RecoverEvidence, request: Request,
                           user: UserResponse = Depends(get_current_user)):
    """Widen discovery and acquire accessible, relevant full texts until the evidence target is met.

    Bounded by ``max_attempts`` acquisitions and a time budget. Recovered sources are returned for the
    author to approve, or added to the approved set when ``auto_approve`` was chosen. Coverage per research
    question is reported either way.
    """
    settings = get_settings()
    origin = request.headers.get("origin")
    if origin and origin not in settings.cors_origins:
        raise HTTPException(403, "This request origin is not allowed.")
    operation = str(project_id)
    saved = await repository(request).find(user.id, operation)
    if saved is None or saved["version"] != body.version:
        raise HTTPException(409, "Save the latest project before recovering evidence.")
    project = saved["project"]
    lock = getattr(request.app.state, "studio_acquisition_lock", None)
    if lock is None:
        lock = request.app.state.studio_acquisition_lock = asyncio.Lock()
    if lock.locked():
        raise HTTPException(429, "Another reference batch is being processed.", headers={"Retry-After": "5"})
    started = monotonic()
    approved = set(project.get("approved", []))
    papers = request.app.state.paper_repository

    async def indexed_ids(sources):
        found = []
        for row in sources:
            if row.get("paperId") and row["paperId"] not in found:
                paper = await papers.find(user.id, row["paperId"])
                if paper and ready_for_research(paper):
                    found.append(row["paperId"])
        return found

    before = await indexed_ids([row for row in project["candidates"] if row["id"] in approved])
    attempts, added, searched = [], [], 0
    questions = research_questions(project)
    coverage, focus = None, ()
    target = body.target
    if body.section_id:
        focus = section_focus(project, body.section_id)
        if not focus:
            raise HTTPException(404, "Manuscript section not found.")
        # A few new sources for this section, not a new evidence base for the whole review.
        target = len(before) + min(3, body.target)
    async with lock:
        if not body.section_id and body.check_question_coverage and project.get("autoRecoverEvidence") is True and len(before) >= target:
            coverage = await run_in_threadpool(measure_coverage, request.app.state.ingestion_service, user.id,
                                               before, questions)
            focus = tuple(row["question"] for row in coverage if row["status"] == "missing")
            target = coverage_recovery_target(len(before), target, coverage)
        if len(before) < target and body.max_attempts:
            known = known_keys(project["candidates"])
            pool = {}
            for query in recovery_queries(project, StudioSearch, focus=focus):
                if monotonic() - started > 60:
                    break
                try:
                    found = await run_in_threadpool(recommend, request.app.state.discovery_service, query, [], operation,
                                                    semantic_candidates=True)
                except Exception:
                    continue
                searched += 1
                for record in found["results"]:
                    if eligible(record, known) and not any(record_keys(record) & record_keys(other) for other in pool.values()):
                        pool[record["id"]] = record
            focus_texts = list(focus) if body.section_id else []
            context = {"title": project["topic"], "passages": [{"role": "objective", "text": value[:850]}
                       for value in (*focus_texts, project.get("objectives"), project.get("problem"), *research_questions(project)) if value]}
            ranked, _ = await run_in_threadpool(screen_literature, context, list(pool.values()),
                                                getattr(request.app.state.ingestion_service, "embeddings", None), operation, 20)
            ranked = attach_full_text_grants(ranked, user.id, settings.session_signing_secret)
            for record in ranked:
                if not record.get("full_text_grant"):
                    continue
                if len(before) + len(added) >= target or len(attempts) >= body.max_attempts:
                    break
                if monotonic() - started > RECOVERY_SECONDS:
                    attempts.append({"title": record["title"][:200], "status": "skipped", "reason": "time_budget"})
                    break
                source = source_from_record(record)
                step = monotonic()
                try:
                    result = await acquire_source(source, user, request, settings, operation)
                except Exception:
                    result = {"status": "processing_failed", "reason": "import_unavailable"}
                log("EVIDENCE RECOVERY", operation, step, result["status"], reason=result.get("reason"))
                attempts.append({"title": record["title"][:200], "doi": record.get("doi"), "status": result["status"],
                                 "reason": result.get("reason")})
                if result["status"] == "evidence_indexed" and result.get("paper_id") not in before:
                    source.update(paperId=result["paper_id"], fullTextStatus="evidence_indexed")
                    added.append(source)
    after = before + [row["paperId"] for row in added]
    if coverage is None or added:
        coverage = await run_in_threadpool(measure_coverage, request.app.state.ingestion_service, user.id, after, questions)
    version = saved["version"]
    if body.auto_approve and added:
        project["candidates"] = project["candidates"] + added
        project["approved"] = project["approved"] + [row["id"] for row in added]
        try:
            version = await repository(request).save(user.id, operation, saved["version"], project)
        except (ProjectConflict, ProjectDeleted):
            raise HTTPException(409, "The project changed while evidence was recovered; the sources stay in your Library.") from None
    log("EVIDENCE RECOVERY", operation, started, "complete", indexed_before=len(before), indexed_after=len(after),
        target=target, attempt_count=len(attempts), search_count=searched,
        covered=sum(row["status"] == "covered" for row in coverage), missing=sum(row["status"] == "missing" for row in coverage))
    return {"indexed_before": len(before), "indexed_after": len(after), "target": target, "attempts": attempts,
            "sources": added, "approved": bool(body.auto_approve and added), "coverage": coverage, "version": version,
            "met_target": len(after) >= target}


@router.get("")
async def list_projects(request: Request, offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=50),
                        user: UserResponse = Depends(get_current_user)):
    with stage("studio_research_project", action="list") as timing:
        rows = await repository(request).list(user.id, offset, limit)
        timing["project_count"] = len(rows)
    return rows


@router.get("/{project_id}")
async def get_project(project_id: UUID, request: Request, user: UserResponse = Depends(get_current_user)):
    """Return the saved project, including sections the writing engine saved while generating."""
    record = await repository(request).find(user.id, str(project_id))
    if record is None:
        raise HTTPException(404, "Research project not found.")
    return record


@router.post("/{project_id}/understand")
async def understand_topic(project_id: UUID, body: UnderstandRequest, request: Request,
                           user: UserResponse = Depends(get_current_user)):
    """One structured model call: domain, problem, objectives, questions, paper type, scope and keywords."""
    operation = str(project_id)
    saved = await repository(request).find(user.id, operation)
    if not saved or saved["version"] != body.version:
        raise HTTPException(409, "Save the latest project before analysing the topic.")
    project = saved["project"]
    topic = project["topic"].strip()
    if len(topic) < 3:
        raise HTTPException(422, "Enter a research topic first.")
    runtime = getattr(request.app.state, "studio_model_runtime", None)
    if runtime is None:
        problem = getattr(request.app.state, "studio_model_problem", None)
        raise HTTPException(503, "Local AI is unavailable. Start Ollama and reload the page." if problem and problem.startswith("ollama_")
                            else "AI topic analysis is not enabled in this workspace. You can fill in the plan yourself.")
    accounted = runtime.scoped(operation)
    reference = project.get("reference") or {}
    context = {"topic": topic[:300], "reference_title": (reference.get("title") or "")[:300],
               "reference_abstract": (reference.get("abstract") or "")[:1200]}
    cache = getattr(request.app.state, "orchestra_cache", None)
    key = stable_hash(["studio-understand-v1", user.id, accounted.model, accounted.cache_version, context])
    result = None
    if cache:
        try:
            result = await cache.fetch(key)
        except Exception:
            result = None
    usage = {"dispatch_count": 0, "cache_hit": result is not None}
    if result is None:
        from ..services.orchestra_agents import OrchestraAgents
        agents = OrchestraAgents(accounted)
        try:
            result = await run_in_threadpool(agents.run, "understand", context, operation)
        except WritingProviderError as failure:
            raise HTTPException(502 if failure.category not in {"model_context_too_large"} else 422,
                                "CiteWise could not analyse this topic. Try again, or describe it in a few more words.") from None
        usage = {key: agents.usage.get(key) for key in ("dispatch_count", "input_tokens", "output_tokens", "duration_ms")}
        if cache:
            try:
                await cache.save(key, result)
            except Exception:
                pass
    domain = valid_domain(result["domain"], topic)
    plan = {"domain": domain, "problem": result["problem"].strip(), "objectives": result["objectives"].strip(),
            "researchQuestions": "\n".join(question.strip() for question in result["research_questions"] if question.strip()),
            "paperType": result["paper_type"], "direction": result["scope"].strip(),
            "scope": result["scope"].strip(), "keywords": clean_keywords(result["keywords"])}
    log("RESEARCH UNDERSTANDING", operation, monotonic(), "complete", model_dispatch_count=usage.get("dispatch_count"),
        domain_valid=bool(domain), keyword_count=len(plan["keywords"]))
    return {"plan": plan, "model_dispatch_count": usage.get("dispatch_count") or 0, "usage": usage}


class SavedPlans:
    """Completed research plans in the existing answer cache (TTL-indexed, owner-scoped), read and written from the
    preparation worker thread. A cache failure never blocks preparation: it behaves as a miss."""
    DAYS = 30

    def __init__(self, collection, owner):
        self.collection, self.owner = collection, owner

    @staticmethod
    def _id(key):
        return "plan-" + fingerprint(list(key))

    def get(self, key):
        if self.collection is None:
            return None
        try:
            row = from_thread.run(self.collection.find_one, {
                "_id": self._id(key), "owner_id": self.owner, "kind": "studio_plan",
                "expires": {"$gt": datetime.now(timezone.utc)}})
        except Exception as exc:
            event("studio_plan_cache", outcome="read_failed", error_type=type(exc).__name__)
            return None
        event("studio_plan_cache", outcome="saved_result_restored" if row else "cache_miss",
              **({} if row else {"miss_reason": "no_saved_plan_for_these_inputs"}))
        return row.get("plan") if row else None

    def put(self, key, plan):
        if self.collection is None:
            return
        now = datetime.now(timezone.utc)
        try:
            from_thread.run(partial(self.collection.update_one, upsert=True), {"_id": self._id(key)}, {"$set": {
                # Stored as the JSON the API returns: the plan can hold values the database cannot encode directly.
                "kind": "studio_plan", "owner_id": self.owner, "created": now, "plan": json.loads(json.dumps(plan, default=str)),
                "expires": now + timedelta(days=self.DAYS)}})
            event("studio_plan_cache", outcome="saved")
        except Exception as exc:
            event("studio_plan_cache", outcome="write_failed", error_type=type(exc).__name__)


_preparation_locks: dict[tuple, asyncio.Lock] = {}


@router.post("/{project_id}/prepare")
async def prepare_research(project_id: UUID, body: PrepareResearch, request: Request,
                           user: UserResponse = Depends(get_current_user)):
    """One preparation per owner and project at a time. A reopen or refresh while one runs waits for it and then
    reuses the plan it saved, instead of starting a second model request (which the model queue would refuse)."""
    key = (user.id, str(project_id))
    lock = _preparation_locks.setdefault(key, asyncio.Lock())
    waited = lock.locked()
    async with lock:
        if waited:
            event("studio_prepare", outcome="duplicate_request_prevented", operation_id=str(project_id))
        return await _prepare_research(project_id, body, request, user)


async def _prepare_research(project_id: UUID, body: PrepareResearch, request: Request, user: UserResponse):
    operation = str(project_id)
    saved = await repository(request).find(user.id, operation)
    if not saved or saved["version"] != body.version:
        raise HTTPException(409, "Save the latest project before preparing research.")
    if (problem := getattr(request.app.state, "studio_model_problem", None)) and problem.startswith("ollama_"):
        raise HTTPException(503, f"Local AI is unavailable ({problem}).")
    project = saved["project"]
    if not project["topic"].strip():
        raise HTTPException(422, "Enter a research topic first.")
    approved = set(project["approved"])
    ids = list(dict.fromkeys(source["paperId"] for source in project["candidates"]
                             if source["id"] in approved and source.get("paperId")))[:8]
    owned = {}
    for paper_id in ids:
        paper = await request.app.state.paper_repository.find(user.id, paper_id)
        if paper and ready_for_research(paper):
            owned[paper_id] = paper
    provider = getattr(request.app.state, "studio_planning_provider", None)
    runtime = getattr(request.app.state, "studio_model_runtime", None)
    accounted = runtime.scoped(operation) if runtime else None
    if accounted:
        provider = GeminiReferenceTopics(accounted)
    result = await run_in_threadpool(prepare, request.app.state.ingestion_service, user.id, project, owned, provider, operation,
                                     SavedPlans(getattr(request.app.state, "answer_cache", None), user.id))
    if accounted:
        result["model_dispatch_count"] = accounted.dispatches
        if accounted.name == "Ollama" and result.get("model_error"):
            raise HTTPException(502, f"Local AI could not prepare the project ({result['model_error']}).")
    return result


@router.post("/{project_id}/save")
async def save_project(project_id: UUID, body: ProjectSave, request: Request,
                       user: UserResponse = Depends(get_current_user)):
    operation = str(project_id)
    with stage("studio_draft_save", operation_id=operation) as timing:
        store = repository(request)
        validate(body.project, operation)
        saved = await store.find(user.id, operation)
        keep_server_owned((saved or {}).get("project"), body.project)
        try:
            version = await store.save(user.id, operation, body.version, body.project)
        except ProjectDeleted:
            raise HTTPException(410, "This project has been deleted.") from None
        except ProjectConflict:
            raise HTTPException(409, "A newer version exists. This browser copy has been retained.") from None
        timing["version"] = version
    return {"version": version}


@router.delete("/{project_id}")
async def delete_project(project_id: UUID, request: Request, user: UserResponse = Depends(get_current_user)):
    origin = request.headers.get("origin")
    if origin and origin not in get_settings().cors_origins:
        raise HTTPException(403, "This request origin is not allowed.")
    operation = str(project_id)
    with stage("studio_research_project", action="delete", operation_id=operation):
        await repository(request).delete(user.id, operation)
    return {"deleted": True}


@router.post("/{project_id}/write")
async def write_section(project_id: UUID, body: WritingRequest, request: Request, response: Response,
                        user: UserResponse = Depends(get_current_user)):
    """Deprecated single-section preview kept for API compatibility. The Studio UI writes only through the unified
    Orchestra engine (``/orchestra/runs``); this route saves nothing and is not used by the application."""
    operation = str(project_id)
    response.headers["Deprecation"] = "true"
    response.headers["Link"] = f'</api/v1/studio/projects/{operation}/orchestra/runs>; rel="successor-version"'
    log("LEGACY WRITE ROUTE", operation, monotonic(), "deprecated")
    with stage("studio_context_building", operation_id=operation) as timing:
        record = await repository(request).find(user.id, operation)
        if record is None:
            raise HTTPException(404, "Research project not found.")
        if record["version"] != body.version:
            raise HTTPException(409, "Save the latest project version before requesting a preview.")
        project = record["project"]
        log("WRITING WORKSPACE INITIALIZATION", operation, monotonic(), section_count=len(project["sections"]))
        section = next((row for row in project["sections"] if row["id"] == body.section_id), None)
        if section is None:
            raise HTTPException(404, "Draft section not found.")
        if body.selected and body.selected not in section["body"]:
            raise HTTPException(409, "The selected writing changed. Select the text again.")
        owned = {}
        kind, _ = section_kind(section["title"])
        if kind not in {"results", "references"}:
            approved = set(project["approved"])
            ids = list(dict.fromkeys(source["paperId"] for source in project["candidates"]
                                     if source["id"] in approved and source.get("paperId")))[:8]
            for paper_id in ids:
                paper = await request.app.state.paper_repository.find(user.id, paper_id)
                if paper and ready_for_research(paper):
                    owned[paper_id] = paper
        timing.update(approved_source_count=len(project["approved"]), eligible_source_count=len(owned), section_kind=kind)
    adapter = getattr(request.app.state, "studio_writing_adapter", LocalWritingAdapter())
    if (problem := getattr(request.app.state, "studio_model_problem", None)) and kind not in {"results", "references"}:
        raise HTTPException(503, f"Writing assistance is unavailable ({problem}).")
    verifier = getattr(request.app.state, "studio_semantic_verifier", None)
    runtime = getattr(request.app.state, "studio_model_runtime", None)
    accounted = runtime.scoped(operation) if runtime else None
    if accounted and kind not in {"results", "references"}:
        if not owned:
            raise HTTPException(422, "Approve indexed research evidence before requesting writing assistance.")
        adapter, verifier = GeminiStudioAdapter(accounted), StudioSemanticVerifier(accounted)
    cache = getattr(request.app.state, "orchestra_cache", None) if accounted else None
    key = stable_hash(["studio-structured-write-v2", user.id, operation, accounted.model, accounted.cache_version, body.model_dump(),
                       {identity: source_version(paper) for identity, paper in owned.items()}]) if cache else None
    if key:
        try:
            cached = await cache.fetch(key)
        except Exception:
            cached = None
            log("STUDIO WRITING CACHE", operation, monotonic(), "unavailable")
        if cached is not None:
            log("STUDIO WRITING CACHE", operation, monotonic(), "hit", model_dispatch_count=0)
            return {**cached, "dispatch_count": 0, "project_version": body.version, "cache_hit": True}
    with stage("studio_final_response", operation_id=operation) as timing:
        try:
            result = await run_in_threadpool(context_and_draft, request.app.state.ingestion_service, user.id,
                                             project, section, body.task, body.instructions, body.selected, owned, adapter, operation,
                                             verifier)
        except WritingProviderError as failure:
            timing["reason"] = failure.category
            status = 422 if failure.category in {"indexed_evidence_required", "model_context_too_large"} else (
                429 if failure.category in {"provider_rate_limited", "provider_budget_exhausted", "provider_rate_wait",
                                             "provider_cooldown"} else 502)
            raise HTTPException(status, f"Writing assistance could not complete ({failure.category}).") from None
        result["dispatch_count"] = accounted.dispatches if accounted else 0
        timing.update(passage_count=len(result["evidence"]), dispatch_count=result["dispatch_count"])
    if (key and result["semantic_verification"] == "completed" and result["claims"]
            and all(claim["status"] == "Supported" and claim.get("supporting_quote") for claim in result["claims"])):
        try:
            await cache.save(key, result)
        except Exception:
            log("STUDIO WRITING CACHE", operation, monotonic(), "unavailable")
    return {**result, "project_version": body.version}
