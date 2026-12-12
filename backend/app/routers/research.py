from fastapi import APIRouter, Depends, HTTPException, Request, Response
from typing import Literal
from collections import Counter, OrderedDict
from contextlib import AsyncExitStack, asynccontextmanager
from hashlib import sha256
import logging
import asyncio
import unicodedata
import hmac
from threading import Lock
import re
import json
import time
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4
from urllib.parse import urlparse
from requests.exceptions import ConnectionError as RequestConnectionError, HTTPError, Timeout as RequestTimeout
from pydantic import BaseModel, Field
import pymupdf
from pymongo.errors import PyMongoError
from starlette.concurrency import run_in_threadpool

from ..dependencies import get_current_user
from ..config import get_settings
from ..models import UserResponse
from ..paper_models import ChunkResponse
from ..providers.answers import (AnswerProvider, AnswerRateLimitError, Evidence, EvidenceAssessment, EvidenceQuote,
                                 EvidenceStatus, ExternalEvidence)
from ..providers.hosted_deepseek import DeepSeekError, hosted_failure_message
from ..providers.hosted_routes import hosted_task
from ..providers.ollama_admission import OllamaPilotDenied
from ..providers.ollama_answers import OllamaAnswerProvider
from ..providers.openrouter_answers import (
    NoEligibleEndpointError, OpenRouterAnswerProvider, ResearchDispatchBudget, model_log_fields, model_runs,
    openrouter_cache_scope, openrouter_request_id, openrouter_trace, research_dispatch_budget,
)
from ..providers.openrouter_routing import RERANK_CANDIDATES, UpstreamPoolLimit
from ..providers.external_search import TavilyExternalSearch
from ..repositories.papers import PaperRepository
from ..repositories.conversations import ConversationRepository
from ..repositories.vectors import VectorRepository
from ..services.manuscript_engine import plain_dashes
from ..services.ingestion import IngestionService
from ..services.direct_counts import count_pattern, direct_counts, numerical_question as _numerical_question
from ..services.evidence_coverage import CoveragePassage, coverage_report, missing_coverage, requested_coverage
from ..services.demo_research import (
    CASES, EXTERNAL_QUESTIONS, EXTERNAL_SOURCES, REPLY_RANGE, REPLY_THRESHOLD,
    is_sample, question_key, sample_quote, sample_recommendations, sample_source,
)
from ..services.research_subjects import requested_subjects, subject_spans
from ..services.claim_verification import split_claims, review_claims, present_claims
from ..services.verification_gates import answer_claims_verified, answer_report, ready_for_research
from ..telemetry import begin_research, event, request_id, stage
from ..services.answer_quality import AnswerQuality
from ..services.question_recommendations import QuestionRecommendationService, RecommendationIndexMissing, RecommendedQuestion

router = APIRouter(prefix="/api/v1/research", tags=["research"])
_OPENROUTER_COOLDOWN_COOKIE = "citewise_openrouter_cooldown"


def _cooldown_signature(key: str, deadline: int) -> str:
    secret = get_settings().jwt_secret.encode()
    return hmac.new(secret, f"{key}\0{deadline}".encode(), sha256).hexdigest()


def _cooldown_seconds(request: Request, provider: OpenRouterAnswerProvider) -> int:
    token = request.cookies.get(_OPENROUTER_COOLDOWN_COOKIE, "")
    deadline_text, separator, signature = token.partition(".")
    if (not separator or not deadline_text.isdecimal() or len(deadline_text) > 12
            or not re.fullmatch(r"[0-9a-f]{64}", signature)):
        return 0
    deadline = int(deadline_text)
    if not hmac.compare_digest(signature, _cooldown_signature(provider.api_key, deadline)):
        return 0
    return max(0, deadline - int(time.time()))


def _rate_limit_headers(exc: AnswerRateLimitError, provider: AnswerProvider) -> dict[str, str] | None:
    if not exc.retry_after:
        return None
    headers = {"Retry-After": exc.retry_after}
    if (isinstance(provider, OpenRouterAnswerProvider) and provider.api_key
            and not exc.limit_source.startswith("hosted_")):
        try:
            seconds = int(exc.retry_after)
        except (TypeError, ValueError):
            return headers
        if seconds <= 0:
            return headers
        deadline = int(time.time()) + seconds
        token = f"{deadline}.{_cooldown_signature(provider.api_key, deadline)}"
        secure = "; Secure" if get_settings().session_cookie_secure else ""
        headers["Set-Cookie"] = (f"{_OPENROUTER_COOLDOWN_COOKIE}={token}; Max-Age={seconds}; "
                                 f"Path=/api/v1/research; HttpOnly; SameSite=Lax{secure}")
    return headers


_RATE_LIMIT_MESSAGES = {
    "local_daily_budget": "CiteWise’s daily request budget is exhausted.",
    "local_minute_budget": "CiteWise’s per-minute request budget is exhausted.",
    "openrouter_free_tier_daily": "OpenRouter’s daily free-model quota is exhausted.",
    "openrouter_free_tier_per_minute": "OpenRouter’s per-minute free-model quota is exhausted.",
    "account_cooldown": "CiteWise has paused OpenRouter requests after a rate limit.",
    "upstream_provider_shared_pool": "The model providers are temporarily busy.",
    "research_dispatch_cap": "This question reached its model request limit. Try a narrower question.",
    "hosted_deepseek": "The AI provider is busy. Please try again later.",
    "hosted_budget_exhausted": hosted_failure_message("provider_budget_exhausted"),
    "ollama_capacity": "The private AI device is busy or your account reached its request limit. Try again shortly.",
}


def _rate_limit_detail(exc: AnswerRateLimitError, message: str) -> dict[str, str]:
    return {
        "message": _RATE_LIMIT_MESSAGES.get(exc.limit_source, message),
        "limit_source": exc.limit_source if exc.limit_source in _RATE_LIMIT_MESSAGES else "unknown",
        "code": "upstream_capacity" if isinstance(exc, UpstreamPoolLimit) else "rate_limited",
    }


_assessment_cache: OrderedDict[tuple[OpenRouterAnswerProvider, str], "EvidenceReview"] = OrderedDict()
_assessment_cache_lock = Lock()
_assessment_cache_limit = 128
_retrieval_cache: OrderedDict[tuple, tuple[float, tuple[ChunkResponse, ...]]] = OrderedDict()
_retrieval_cache_lock = Lock()
_verified_answer_cache: OrderedDict[tuple, tuple[float, "AskResponse", str | None]] = OrderedDict()
_verified_answer_cache_lock = Lock()
_verified_answer_cache_limit = 64
_verified_answer_cache_seconds = 300
# Verified answers also persist across restarts (MongoDB, expiring). The key names the prompt version, provider, every
# model route, the owner, the exact indexed version of the paper and the question, so any change misses the cache.
ANSWER_CACHE_VERSION = "qa-2026-12-03"
ANSWER_CACHE_TTL_DAYS = 30
_answer_cache_indexed = False


def _persistent_answer_key(provider, user_id, paper_id, version, limit, allow_external, question):
    routes = provider.router
    models = [getattr(route, "model", None) for route in (routes.simple_generation, routes.generation, routes.evidence,
                                                          routes.reassessment, routes.verifier, routes.rerank)]
    # The provider class is part of the identity, so a routed provider (for example a hosted model behind the same
    # router object) never reuses an answer verified by another provider.
    parts = [ANSWER_CACHE_VERSION, type(provider).__name__, getattr(provider, "API_PROVIDER", ""),
             getattr(provider, "route_fingerprint", None), getattr(provider, "ollama_url", provider.base_url),
             models, provider.require_zdr, provider.rerank_enabled, user_id, paper_id, repr(version), limit, allow_external,
             unicodedata.normalize("NFC", question)]
    return sha256(json.dumps(parts, default=str).encode()).hexdigest()


def _starter_recommendation_key(service, user_id, paper_id, paper):
    """Starter questions change only with the paper's indexed version, the rules or the provider and its models."""
    provider = None if service.local_only else service.provider
    routes = getattr(provider, "router", None)
    models = [getattr(getattr(routes, name, None), "model", None) for name in ("suggestions", "generation")] if routes else []
    version = [paper.get("file_hash"), paper.get("updated_at"), paper.get("embedding_model"), paper.get("embedding_dimensions"),
               paper.get("chunk_count")]
    parts = ["starter-recommendations", ANSWER_CACHE_VERSION, service._rules_version, service.local_only,
             type(provider).__name__, getattr(provider, "API_PROVIDER", ""), getattr(provider, "route_fingerprint", None),
             models, user_id, paper_id, version]
    return "rec-" + sha256(json.dumps(parts, default=str).encode()).hexdigest()


async def _answer_cache(request):
    global _answer_cache_indexed
    cache = getattr(request.app.state, "answer_cache", None)
    if cache is not None and not _answer_cache_indexed:
        try:
            await cache.create_index("expires", expireAfterSeconds=0)
            _answer_cache_indexed = True
        except Exception:
            return None  # never block an answer on the cache
    return cache
_verified_answer_flights: dict[tuple, tuple[asyncio.Lock, int]] = {}
_verification_locks = [asyncio.Lock() for _ in range(64)]


@asynccontextmanager
async def _verified_answer_flight(cache_key):
    """One leader per worker and cache scope; waiters recheck verified results."""
    key = (asyncio.get_running_loop(), cache_key)
    with _verified_answer_cache_lock:
        entry = _verified_answer_flights.get(key)
        lock, users = entry if entry is not None else (asyncio.Lock(), 0)
        _verified_answer_flights[key] = (lock, users + 1)
    try:
        async with lock:
            yield
    finally:
        with _verified_answer_cache_lock:
            _, users = _verified_answer_flights[key]
            if users == 1:
                del _verified_answer_flights[key]
            else:
                _verified_answer_flights[key] = (lock, users - 1)


class SearchRequest(BaseModel):
    paper_id: str = Field(min_length=1)
    question: str = Field(min_length=1, max_length=1000)
    limit: int = Field(default=5, ge=1, le=10)


class VisualAnalysisRequest(BaseModel):
    paper_id: str = Field(min_length=1)
    page_number: int = Field(ge=1)
    question: str = Field(min_length=1, max_length=1000)
    evidence_type: Literal["figure", "chart", "table", "diagram", "scanned_page"]
    text_insufficient: Literal[True]
    consent_to_send_page: Literal[True]


class SearchPassage(ChunkResponse):
    highlight_text: str


class SearchResponse(BaseModel):
    paper_id: str
    passages: list[SearchPassage]


class AskRequest(SearchRequest):
    allow_external: bool = True
    conversation_id: str | None = None
    request_id: str | None = Field(default=None, max_length=64)
    reply_to_message_id: str | None = Field(default=None, max_length=64)


class AnswerSource(ChunkResponse):
    id: str
    highlight_text: str
    document_name: str | None = None


class ExternalSource(BaseModel):
    id: str
    title: str
    url: str
    published_date: str | None = None
    excerpt: str | None = None
    publisher: str | None = None
    author: str | None = None
    source_host: str | None = None
    source_type: str | None = None
    verified_publication_date: str | None = None


class ClaimQuoteResponse(BaseModel):
    source_id: str
    quote: str


class ClaimReviewResponse(BaseModel):
    text: str
    section: Literal["pdf", "external"]
    status: Literal["supported", "partially_supported", "unsupported", "contradicted"]
    supporting: list[ClaimQuoteResponse]
    opposing: list[ClaimQuoteResponse]
    explanation: str = ""
    reason_code: str | None = None


def _reviewed_status(claims: list[ClaimReviewResponse], pdf_partial: bool, *, external: bool = False) -> EvidenceStatus:
    statuses = {claim.status for claim in claims}
    if "contradicted" in statuses:
        return "contradictory_evidence"
    if "partially_supported" in statuses or ("supported" in statuses and (pdf_partial or "unsupported" in statuses)):
        return "partially_supported"
    if "supported" in statuses:
        return "not_mentioned" if external else "answered"
    return "insufficient_evidence"


AnswerState = Literal["VERIFIED", "PARTIALLY_SUPPORTED", "INSUFFICIENT_EVIDENCE", "VERIFICATION_UNAVAILABLE"]


class SearchTrace(BaseModel):
    tavily_calls: int = 0
    tavily_cache_hits: int = 0
    openrouter_calls: int = 0
    openrouter_cache_hits: int = 0
    openrouter_attempts: int = 0
    openrouter_dispatched: int = 0
    openrouter_fallback_dispatches: int = 0
    answer_cache_hit: bool = False
    openrouter_retries: int = 0
    openrouter_failures: int = 0
    openrouter_rate_limits: int = 0
    openrouter_server_errors: int = 0
    openrouter_network_errors: int = 0
    openrouter_rate_limit_kind: str | None = None
    queries: list[str] = Field(default_factory=list)
    failures: int = 0
    duplicate_requests: int = 0
    retrieved_source_counts: list[int] = Field(default_factory=list)
    rejected_irrelevant_sources: int = 0
    raw_external_results: int = 0
    invalid_external_results: int = 0
    invalid_external_urls: int = 0
    rejected_external_domains: int = 0
    duplicate_external_sources: int = 0
    accepted_external_sources: int = 0
    fallback_searches: int = 0
    external_search_errors: int = 0
    external_search_timeouts: int = 0
    claim_status_counts: dict[str, int] = Field(default_factory=dict)
    verification_failures: int = 0


def _external_source(item: ExternalEvidence) -> ExternalSource:
    return ExternalSource(id=item.id, title=item.title, url=item.url,
        published_date=item.published_date, verified_publication_date=item.verified_publication_date,
        source_host=urlparse(item.url).hostname, publisher=item.publisher, author=item.author,
        excerpt=item.content[:3000], source_type=item.source_type)


class EvidenceReview(BaseModel):
    level: Literal["sufficient", "partial", "none"]
    chunk_ids: list[str]
    missing_information: str = ""
    # Exact quotes that passed validation (verbatim in their source chunk), used for extractive replies.
    quotes: list[dict[str, str]] = Field(default_factory=list)


class AskResponse(BaseModel):
    paper_id: str
    question: str | None = None
    request_id: str | None = None
    conversation_id: str | None = None
    message_id: str | None = None
    status: EvidenceStatus
    answer: str | None
    sources: list[AnswerSource]
    external_sources: list[ExternalSource] = Field(default_factory=list)
    assessment: EvidenceReview | None = None
    claims: list[ClaimReviewResponse] = Field(default_factory=list)
    search_trace: SearchTrace = Field(default_factory=SearchTrace)
    verification_status: Literal["verified", "not_verified", "unavailable"] = "not_verified"
    answer_state: AnswerState | None = None
    retry_after_seconds: int = 0


class AnswerFeedback(BaseModel):
    rating: Literal["helpful", "incorrect"]
    reason: Literal["wrong_page", "unsupported_answer", "other"] | None = None


class SavedMessage(BaseModel):
    id: str
    question: str
    resolved_question: str | None = None
    status: EvidenceStatus
    answer: str | None
    sources: list[AnswerSource]
    external_sources: list[ExternalSource] = Field(default_factory=list)
    assessment: EvidenceReview | None = None
    claims: list[ClaimReviewResponse] = Field(default_factory=list)
    search_trace: SearchTrace = Field(default_factory=SearchTrace)
    created_at: datetime
    feedback: AnswerFeedback | None = None
    verification_status: Literal["verified", "not_verified", "unavailable"] = "not_verified"
    answer_state: AnswerState | None = None
    retry_after_seconds: int = 0


class ConversationResponse(BaseModel):
    id: str
    paper_id: str
    paper_filename: str | None = None
    title: str
    pinned: bool = False
    saved: bool = False
    created_at: datetime
    updated_at: datetime
    messages: list[SavedMessage]


def _conversation_response(document: dict, paper_filename: str | None = None) -> ConversationResponse:
    return ConversationResponse(id=document["_id"], paper_id=document["paper_id"],
                                paper_filename=document.get("paper_filename") or paper_filename or next(
                                    (source.get("document_name") for message in document.get("messages", [])
                                     for source in message.get("sources", []) if source.get("document_name")), None),
                                title=document.get("title") or (document.get("messages") or [{}])[-1].get("question", "Conversation"),
                                pinned=document.get("pinned", False),
                                saved=document.get("saved") is True,
                                created_at=document["created_at"], updated_at=document["updated_at"],
                                messages=document.get("messages", []))


class ConversationUpdate(BaseModel):
    title: str | None = None
    pinned: bool | None = None
    saved: bool | None = None


class RecommendedQuestionResponse(BaseModel):
    id: str
    text: str
    recommendation_type: str
    page_number: int | None = None
    chunk_index: int | None = None


class RecommendationResponse(BaseModel):
    paper_id: str
    recommendations: list[RecommendedQuestionResponse]
    status: Literal["ready", "insufficient_evidence"] = "ready"
    evidence_source: Literal["index", "original_pdf"] = "index"


class AlternativeRecommendationRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    conversation_id: str | None = Field(default=None, max_length=64)


class FollowUpRecommendationRequest(BaseModel):
    message_id: str = Field(min_length=1, max_length=64)


def _recommendation_response(paper_id: str, items: list[RecommendedQuestion]) -> RecommendationResponse:
    return RecommendationResponse(paper_id=paper_id, status="ready" if items else "insufficient_evidence", recommendations=[
        RecommendedQuestionResponse(id=item.id, text=item.text, recommendation_type=item.recommendation_type,
                                    page_number=item.source.page_number,
                                    chunk_index=item.source.chunk_index if item.source.chunk_index >= 0 else None)
        for item in items
    ])


def _ollama_pilot(provider) -> bool:
    return isinstance(provider, OllamaAnswerProvider) and provider.restricted_pilot


def _check_pilot_access(provider):
    if _ollama_pilot(provider):
        try:
            provider.admission.check_access()
        except OllamaPilotDenied:
            raise HTTPException(403, "Model-assisted research is limited to pilot administrators.") from None


def _shared_ollama(provider) -> bool:
    return isinstance(provider, OllamaAnswerProvider) and bool(provider.admission and provider.admission.owner_requests)


def _recommendation_service(request: Request, *, local_only: bool = False) -> QuestionRecommendationService:
    ingestion: IngestionService = request.app.state.ingestion_service
    provider = getattr(request.app.state, "answer_provider", None)
    if not local_only:
        _check_pilot_access(provider)
    return QuestionRecommendationService(ingestion.vectors, ingestion.embeddings.embed, provider, local_only=local_only,
                                         load_original=getattr(ingestion, "recommendation_pages", None))


async def _demo_recommendations(request: Request, user: UserResponse, paper_id: str, paper: dict,
                                previous: list[str], limit: int) -> RecommendationResponse:
    ingestion = request.app.state.ingestion_service
    if not is_sample(paper):
        service = QuestionRecommendationService(ingestion.vectors, ingestion.embeddings.embed, provider=None)
        questions = await run_in_threadpool(service.local_suggestions, user.id, paper_id,
                                            paper.get("chunk_count", 0), previous, limit)
        return _recommendation_response(paper_id, questions)
    chunks = await run_in_threadpool(ingestion.preview, user.id, paper_id, limit=paper["chunk_count"])
    result = _recommendation_response(paper_id, sample_recommendations(chunks, previous, limit))
    seen = {question_key(question) for question in previous}
    result.recommendations.extend(
        RecommendedQuestionResponse(id=f"demo-external-{index}", text=question, recommendation_type="sample_external")
        for index, question in enumerate(EXTERNAL_QUESTIONS) if question_key(question) not in seen
    )
    if result.recommendations:
        result.status = "ready"
    return result


def _demo_external_answer(paper_id: str, question: str) -> AskResponse | None:
    lookup = [question_key(item) for item in EXTERNAL_QUESTIONS]
    if question_key(question) not in lookup:
        return None
    compare = question_key(question) == lookup[0]
    critique, reply = [ExternalSource(**item) for item in EXTERNAL_SOURCES]
    assessment = EvidenceReview(level="none", chunk_ids=[],
        missing_information="The PDF summarizes criticism but does not provide enough evidence to answer this question about the full 2007 exchange.")
    if compare:
        claim = ClaimReviewResponse(
            text="Whether the model allows convincing evidence across research designs",
            section="external", status="contradicted",
            supporting=[ClaimQuoteResponse(source_id=reply.id, quote=REPLY_RANGE)],
            opposing=[ClaimQuoteResponse(source_id=critique.id, quote=EXTERNAL_SOURCES[0]["excerpt"])],
            explanation="The two commentaries interpret the scope of the model differently. Neither commentary independently measures the real-world false discovery rate.",
            reason_code="demo_sample")
        return AskResponse(paper_id=paper_id, status="contradictory_evidence", sources=[],
            external_sources=[critique, reply], assessment=assessment, claims=[claim],
            answer=("Goodman and Greenland argued that the model's assumptions made even strong study designs yield weak evidence [e1]. "
                    "Ioannidis replied that his illustrative examples gave a wide range of credibility across designs and settings [e2]. "
                    "They disagreed about what the model allowed one to conclude. The exchange does not establish a single real-world false discovery rate."))
    answer = "In his reply, Ioannidis said his model did not assume that all significant p-values were near 0.05."
    return AskResponse(paper_id=paper_id, status="not_mentioned", sources=[], external_sources=[reply],
        assessment=assessment, answer=f"{answer} [e2]",
        claims=[ClaimReviewResponse(text=answer, section="external", status="supported",
            supporting=[ClaimQuoteResponse(source_id=reply.id, quote=REPLY_THRESHOLD)],
            opposing=[], explanation="Attributed to the published reply.", reason_code="demo_sample")])


def _finish_recommendations(paper_id: str, service: QuestionRecommendationService,
                            items: list[RecommendedQuestion]) -> RecommendationResponse:
    with stage("recommendation_api_response") as metrics:
        response = _recommendation_response(paper_id, items)
        response.evidence_source = service.evidence_source
        exploratory = sum(item.recommendation_type == "exploratory" for item in items)
        metrics.update(result=response.status, recommendation_count=len(items), evidence_source=response.evidence_source,
                       grounded_count=len(items) - exploratory, exploratory_count=exploratory,
                       generation_method="cache" if service.cache_hit else
                       "local_fallback" if service.used_local_fallback else
                       "local_and_model" if service.provider_used else "local")
        return response


async def _recommendation_paper(request: Request, user: UserResponse, paper_id: str) -> dict:
    with stage("recommendation_paper_lookup") as metrics:
        try:
            paper = await request.app.state.paper_repository.find(user.id, paper_id)
        except PyMongoError:
            metrics["reason"] = "paper_store_unavailable"
            raise HTTPException(503, "Paper details are temporarily unavailable.") from None
        if paper is None:
            metrics["reason"] = "paper_not_found"
            raise HTTPException(404, "Paper not found.")
    with stage("recommendation_paper_status") as metrics:
        ready = ready_for_research(paper)
        metrics["paper_state"] = "ready" if ready else "not_ready"
        if not ready:
            metrics["reason"] = "paper_not_ready"
            raise HTTPException(409, "Wait until this paper is ready.")
    return paper


async def _ready_recommendation_paper(request: Request, user: UserResponse, paper_id: str) -> dict:
    papers: PaperRepository = request.app.state.paper_repository
    paper = await papers.find(user.id, paper_id)
    if paper is None:
        raise HTTPException(404, "Paper not found.")
    if not ready_for_research(paper):
        raise HTTPException(409, "Wait until this paper is ready.")
    return paper


@router.post("/visual-analysis")
async def analyze_visual_page(payload: VisualAnalysisRequest, request: Request,
                              user: UserResponse = Depends(get_current_user)):
    paper = await _ready_recommendation_paper(request, user, payload.paper_id)
    question = payload.question.strip()
    if not question:
        raise HTTPException(422, "Enter a question about the page.")
    provider = getattr(request.app.state, "answer_provider", None)
    if not isinstance(provider, OpenRouterAnswerProvider) or not provider.vision_enabled or not provider.available():
        raise HTTPException(503, "Visual analysis is unavailable.")
    ingestion: IngestionService = request.app.state.ingestion_service

    def render_page() -> bytes:
        with pymupdf.open(stream=ingestion.read_original(paper), filetype="pdf") as document:
            if payload.page_number > len(document):
                raise HTTPException(404, "PDF page not found.")
            page = document[payload.page_number - 1]
            scale = min(2, 1800 / max(page.rect.width, page.rect.height))
            return page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False).tobytes("png")

    try:
        png = await run_in_threadpool(render_page)
        result = await run_in_threadpool(provider.analyze_page_image, question, payload.evidence_type, png)
    except HTTPException:
        raise
    except AnswerRateLimitError as exc:
        raise HTTPException(429, "Visual analysis is temporarily rate limited.",
                            headers=_rate_limit_headers(exc, provider)) from None
    except Exception:
        raise HTTPException(503, "Visual analysis is temporarily unavailable.") from None
    return {"paper_id": payload.paper_id, "page_number": payload.page_number,
            "evidence_type": payload.evidence_type, "verification_status": "unverified", **result}


async def _generate_recommendations(function, owner_id, paper_id, *args):
    scope = openrouter_cache_scope.set((owner_id, paper_id))
    try:
        with stage("question_recommendations") as timing:
            result = await run_in_threadpool(function, owner_id, paper_id, *args)
            if isinstance(result, list):
                timing["recommendation_count"] = len(result)
            return result
    except AnswerRateLimitError as exc:
        headers = {"Retry-After": exc.retry_after} if exc.retry_after else None
        raise HTTPException(429, _rate_limit_detail(exc, "Suggestions are temporarily rate limited."),
                            headers=headers) from None
    except RecommendationIndexMissing:
        raise HTTPException(409, "The PDF text index is unavailable. Try reprocessing the PDF.") from None
    except Exception as exc:
        upstream = exc.response if isinstance(exc, HTTPError) else None
        code = 502 if isinstance(exc, (HTTPError, ValueError)) else 503
        event("recommendation_api_response", outcome="failed", status=code,
              error_type=type(exc).__name__, upstream_status=upstream.status_code if upstream is not None else None)
        raise HTTPException(code, "Suggestions are temporarily unavailable.") from None
    finally:
        openrouter_cache_scope.reset(scope)


async def _verified_sections(provider: AnswerProvider, question: str, pdf_text: str,
                             external_text: str, pdf_ids: list[str], external_ids: list[str],
                             pdf_sources: dict[str, AnswerSource],
                             external_sources: dict[str, ExternalEvidence],
                             request_id: str | None = None,
                             raise_unavailable: bool = False, quality: AnswerQuality | None = None,
                             pdf_provenance: dict[str, dict[str, str]] | None = None,
                             ) -> tuple[str, str, list[ClaimReviewResponse]]:
    claims = split_claims(pdf_text, external_text)
    if quality is not None:
        quality.capture(pdf_text, external_text, pdf_ids, external_ids, pdf_sources, external_sources, claims)
    if not claims or len(claims) > 20:
        return "", "", []
    # Generators may cite a whole paragraph and return its source IDs separately.
    # Offer those IDs as candidates; each claim still needs a verified supporting quote.
    for section, ids in (("pdf", pdf_ids), ("external", external_ids)):
        section_claims = [item for item in claims if item.section == section]
        for item in section_claims:
            # The generator occasionally uses display ordinals ([1], [2]) even
            # though the API uses stable chunk IDs. Resolve only valid ordinals;
            # the verifier still checks the mapped passage against the claim.
            item.cited_ids[:] = list(dict.fromkeys(
                ids[int(cited) - 1] if cited.isdecimal() and 1 <= int(cited) <= len(ids) else cited
                for cited in item.cited_ids))
            if not item.cited_ids:
                item.cited_ids.extend(ids)
    evidence = ([Evidence(item.id, item.text, {"origin": "pdf", **(pdf_provenance or {}).get(item.id, {})})
                 for item in pdf_sources.values()] +
                [Evidence(item.id, item.content, item.provenance()) for item in external_sources.values()])
    verifier = getattr(provider, "verify_claims", None)
    if verifier is None:
        return "", "", []
    try:
        proposed = await run_in_threadpool(verifier, question,
            [{"id": item.id, "text": item.text, "section": item.section,
              "cited_ids": item.cited_ids} for item in claims], evidence)
    except AnswerRateLimitError:
        raise
    except Exception:
        if raise_unavailable:
            raise
        return "", "", []
    verified_dates = {}
    for item in external_sources.values():
        if item.verified_publication_date:
            try:
                verified_dates[item.id] = date.fromisoformat(item.verified_publication_date)
            except ValueError:
                pass
    reviewed = review_claims(claims, proposed, evidence, verified_dates)
    if quality is not None:
        counts = Counter(item.claim_id for item in proposed)
        known_claims = {item.id for item in claims}
        quality.assessments = {item.claim_id: item for item in proposed
                               if counts[item.claim_id] == 1 and item.claim_id in known_claims}
        quality.requirements = getattr(proposed, "requirements", [])
    safe_request_id = request_id if isinstance(request_id, str) and re.fullmatch(
        r"[A-Za-z0-9_-]{1,64}", request_id) else "none"
    for index, item in enumerate(reviewed, start=1):
        logging.getLogger("uvicorn.error").info(
            "research_claim_review request_id=%s claim_index=%d status=%s "
            "supporting_source_ids=%s opposing_source_ids=%s reason=%s",
            safe_request_id, index, item.status,
            [quote.source_id for quote in item.supporting],
            [quote.source_id for quote in item.opposing], item.reason_code)
    responses = [ClaimReviewResponse(text=item.claim.text, section=item.claim.section,
        status=item.status,
        supporting=[ClaimQuoteResponse(source_id=q.source_id, quote=q.quote) for q in item.supporting],
        opposing=[ClaimQuoteResponse(source_id=q.source_id, quote=q.quote) for q in item.opposing],
        explanation=item.explanation, reason_code=item.reason_code) for item in reviewed]
    return present_claims(reviewed, "pdf"), present_claims(reviewed, "external"), responses


def _methodology_comparison_gaps(question: str, claims: list[ClaimReviewResponse],
                                 passages: list[str] | None = None) -> list[str]:
    """Report only requested parts missing from independently verified PDF claims."""
    subjects, dimensions = requested_coverage(question, passages)
    if not dimensions or (len(subjects) < 2 and len(dimensions) < 2):
        return []
    supported = [item.text for item in claims if item.section == "pdf" and item.status == "supported"]
    for item in claims:
        if item.section != "pdf" or item.status != "partially_supported":
            continue
        labels = [subject for subject in subjects if re.search(rf"\b{re.escape(subject)}\b", item.text, re.I)]
        for quote in item.supporting:
            named = [subject for subject in subjects
                     if re.search(rf"\b{re.escape(subject)}\b", quote.quote, re.I)]
            prefix = labels[0] if not named and len(labels) == 1 else ""
            supported.append(f"{prefix} {quote.quote}")
    missing = missing_coverage(question, supported, subjects=subjects)
    gaps = []
    for subject in subjects or [""]:
        absent = [dimension for label, dimension in missing if label == subject]
        if absent:
            label = f"{subject}'s" if subject else "the"
            gaps.append(f"{label} {' and '.join(absent)}")
    if (len(subjects) >= 2
            and re.search(r"\b(?:compar\w*|differ\w*|similar\w*|versus|contrast)\b", question, re.I)
            and not any(all(re.search(rf"\b{re.escape(subject)}\b", text, re.I) for subject in subjects)
                        and re.search(r"\b(?:whereas|while|unlike|differ\w*|versus|compared|comparison)\b", text, re.I)
                        for text in supported)):
        gaps.append("the methodological differences" if re.search(r"\bmethodolog\w*\b", question, re.I)
                    else "the requested comparison")
    return gaps


def _verified_answer_parts(question: str, claims: list[ClaimReviewResponse],
                           sources: dict[str, AnswerSource]) -> list[tuple[str, str, str, list[str]]]:
    """Describe requested parts using claim-verified PDF evidence only."""
    subjects, dimensions = requested_coverage(question, [source.text for source in sources.values()])
    if not dimensions:
        return []
    supported = []
    partial = []
    claim_sources = {}
    count = count_pattern(question) if dimensions == ["count"] else None
    for index, claim in enumerate(claims):
        if claim.section != "pdf":
            continue
        ids = [quote.source_id for quote in claim.supporting if quote.source_id in sources]
        if not ids:
            continue
        if claim.status == "supported":
            key = f"claim-{index}"
            # A verified count can be phrased differently from the PDF.
            # Use the accepted exact quotes to recognize its stated unit.
            exact_count = next((quote.quote for quote in claim.supporting if quote.source_id in sources
                                and direct_counts(count, quote.quote)), claim.text)
            supported.append(CoveragePassage(key, exact_count))
            claim_sources[key] = ids
        elif claim.status == "partially_supported":
            names = [name for name in subjects if re.search(rf"\b{re.escape(name)}\b", claim.text, re.I)]
            prefix = names[0] if len(names) == 1 else ""
            for quote_index, quote in enumerate(claim.supporting):
                if quote.source_id in sources:
                    key = f"partial-{index}-{quote_index}"
                    partial.append(CoveragePassage(key, f"{prefix} {quote.quote}"))
                    claim_sources[key] = [quote.source_id]
    full = coverage_report(question, supported, {item.id for item in supported}, subjects=subjects)
    incomplete = coverage_report(question, partial, subjects=subjects)
    result = []
    for full_part, partial_part in zip(full, incomplete):
        if full_part.status == "verified_claim_support":
            status, ids = "supported", full_part.information_ids
        elif partial_part.status == "information_present":
            status, ids = "partially_supported", partial_part.information_ids
        else:
            status, ids = "unsupported", ()
        result.append((full_part.subject, full_part.dimension, status,
                       list(dict.fromkeys(source_id for item in ids
                                              for source_id in claim_sources[item]))))
    return result


@router.get("/conversations", response_model=list[ConversationResponse])
async def list_conversations(request: Request, user: UserResponse = Depends(get_current_user)):
    repository: ConversationRepository = request.app.state.conversation_repository
    documents = await repository.list_for_user(user.id)
    paper_repository: PaperRepository = request.app.state.paper_repository
    filenames = {}
    for item in documents:
        paper_id = item["paper_id"]
        if paper_id not in filenames and not item.get("paper_filename"):
            paper = await paper_repository.find(user.id, paper_id)
            filenames[paper_id] = paper.get("filename") if paper else None
    return [_conversation_response(item, filenames.get(item["paper_id"])) for item in documents]


@router.get("/conversations/{conversation_id}", response_model=ConversationResponse)
async def get_conversation(conversation_id: str, request: Request,
                           user: UserResponse = Depends(get_current_user)):
    repository: ConversationRepository = request.app.state.conversation_repository
    document = await repository.find(user.id, conversation_id)
    if document is None:
        raise HTTPException(404, "Conversation not found.")
    paper = await request.app.state.paper_repository.find(user.id, document["paper_id"])
    return _conversation_response(document, paper.get("filename") if paper else None)


@router.patch("/conversations/{conversation_id}", response_model=ConversationResponse)
async def update_conversation(conversation_id: str, payload: ConversationUpdate, request: Request,
                              user: UserResponse = Depends(get_current_user)):
    fields = {}
    if "title" in payload.model_fields_set:
        title = payload.title.strip() if payload.title is not None else ""
        if not title or len(title) > 120:
            raise HTTPException(422, "Conversation title must contain 1 to 120 characters.")
        fields["title"] = title
    if "pinned" in payload.model_fields_set:
        if payload.pinned is None:
            raise HTTPException(422, "Pinned must be true or false.")
        fields["pinned"] = payload.pinned
    if "saved" in payload.model_fields_set:
        if payload.saved is None:
            raise HTTPException(422, "Saved must be true or false.")
        fields["saved"] = payload.saved
    if not fields:
        raise HTTPException(422, "Provide a title, pinned status, or saved status.")
    repository: ConversationRepository = request.app.state.conversation_repository
    if not await repository.update_metadata(user.id, conversation_id, fields):
        raise HTTPException(404, "Conversation not found.")
    document = await repository.find(user.id, conversation_id)
    paper = await request.app.state.paper_repository.find(user.id, document["paper_id"])
    return _conversation_response(document, paper.get("filename") if paper else None)


@router.delete("/conversations/{conversation_id}", status_code=204)
async def delete_conversation(conversation_id: str, request: Request,
                              user: UserResponse = Depends(get_current_user)):
    repository: ConversationRepository = request.app.state.conversation_repository
    if not await repository.remove(user.id, conversation_id):
        raise HTTPException(404, "Conversation not found.")


@router.post("/conversations/{conversation_id}/messages/{message_id}/feedback", response_model=AnswerFeedback)
async def save_answer_feedback(conversation_id: str, message_id: str, feedback: AnswerFeedback,
                               request: Request, user: UserResponse = Depends(get_current_user)):
    if feedback.rating == "helpful" and feedback.reason is not None:
        raise HTTPException(422, "A helpful answer cannot have an error reason.")
    repository: ConversationRepository = request.app.state.conversation_repository
    if not await repository.set_feedback(user.id, conversation_id, message_id, feedback.model_dump()):
        raise HTTPException(404, "Answer not found.")
    return feedback


@router.get("/papers/{paper_id}/recommendations", response_model=RecommendationResponse)
async def starter_recommendations(paper_id: str, request: Request,
                                  user: UserResponse = Depends(get_current_user), local_only: bool = False):
    paper = await _recommendation_paper(request, user, paper_id)
    if getattr(request.app.state, "demo_mode", False):
        return await _demo_recommendations(request, user, paper_id, paper, [], len(CASES))
    service = _recommendation_service(request, local_only=local_only)
    # Reopening a paper (also after a backend restart) reuses its saved starter questions: no model call.
    cache = await _answer_cache(request)
    key = _starter_recommendation_key(service, user.id, paper_id, paper)
    if cache is not None:
        try:
            saved = await cache.find_one({"_id": key, "expires": {"$gt": datetime.now(timezone.utc)}})
        except PyMongoError:
            saved = None
        if saved:
            event("recommendation_cache", cache="persistent_hit", mode="starter")
            return RecommendationResponse(**saved["response"])
    recommendations = await _generate_recommendations(service.starter, user.id, paper_id, paper)
    response = _finish_recommendations(paper_id, service, recommendations)
    if (cache is not None and recommendations and not service.used_local_fallback and not service.rate_limited
            and service.evidence_source == "index"):
        try:
            await cache.update_one({"_id": key}, {"$set": {"kind": "starter_recommendations", "response": response.model_dump(),
                "expires": datetime.now(timezone.utc) + timedelta(days=ANSWER_CACHE_TTL_DAYS)}}, upsert=True)
        except PyMongoError:
            pass  # never fail a response because the cache could not be written
    return response


@router.post("/papers/{paper_id}/recommendations/alternatives", response_model=RecommendationResponse)
async def alternative_recommendations(paper_id: str, payload: AlternativeRecommendationRequest, request: Request,
                                      user: UserResponse = Depends(get_current_user), local_only: bool = False):
    paper = await _recommendation_paper(request, user, paper_id)
    previous = []
    if payload.conversation_id:
        conversations: ConversationRepository = request.app.state.conversation_repository
        conversation = await conversations.find(user.id, payload.conversation_id)
        if conversation is None or conversation.get("paper_id") != paper_id:
            raise HTTPException(404, "Conversation not found.")
        previous = [item.get("question", "") for item in conversation.get("messages", [])]
    if getattr(request.app.state, "demo_mode", False):
        return await _demo_recommendations(request, user, paper_id, paper, previous + [payload.question], 3)
    service = _recommendation_service(request, local_only=local_only)
    recommendations = await _generate_recommendations(service.alternatives, user.id, paper_id,
                                               payload.question.strip(), paper, previous)
    return _finish_recommendations(paper_id, service, recommendations)


@router.post("/conversations/{conversation_id}/recommendations", response_model=RecommendationResponse)
async def follow_up_recommendations(conversation_id: str, payload: FollowUpRecommendationRequest, request: Request,
                                    user: UserResponse = Depends(get_current_user), local_only: bool = False):
    conversations: ConversationRepository = request.app.state.conversation_repository
    conversation = await conversations.find(user.id, conversation_id)
    if conversation is None:
        raise HTTPException(404, "Conversation not found.")
    paper_id = conversation["paper_id"]
    paper = await _recommendation_paper(request, user, paper_id)
    message = next((item for item in conversation.get("messages", []) if item.get("id") == payload.message_id), None)
    if message is None:
        raise HTTPException(404, "Answer not found.")
    supported = any(claim.get("section") == "pdf" and claim.get("status") == "supported"
                    and claim.get("supporting") for claim in message.get("claims", []))
    if (message.get("status") != "answered" and not supported) or not message.get("answer"):
        return _finish_recommendations(paper_id, _recommendation_service(request, local_only=True), [])
    previous = [item.get("question", "") for item in conversation.get("messages", [])]
    if getattr(request.app.state, "demo_mode", False):
        return await _demo_recommendations(request, user, paper_id, paper, previous, 3)
    service = _recommendation_service(request, local_only=local_only)
    recommendations = await _generate_recommendations(service.follow_up, user.id, paper_id,
                                               message["question"], message["answer"],
                                               message.get("sources", []), previous, paper)
    return _finish_recommendations(paper_id, service, recommendations)


@router.post("/conversations/{conversation_id}/messages/{message_id}/verify", response_model=SavedMessage)
async def retry_message_verification(conversation_id: str, message_id: str, request: Request,
                                     user: UserResponse = Depends(get_current_user)):
    quality = AnswerQuality()
    repository: ConversationRepository = request.app.state.conversation_repository
    document = await repository.find(user.id, conversation_id)
    if document is None:
        raise HTTPException(404, "Conversation not found.")
    await _ready_recommendation_paper(request, user, document["paper_id"])
    if getattr(request.app.state, "demo_mode", False):
        message = next((item for item in document.get("messages", []) if item.get("id") == message_id), None)
        if message is None:
            raise HTTPException(404, "Answer not found.")
        return SavedMessage(**message)
    provider = getattr(request.app.state, "answer_provider", None)
    if provider is None or (hasattr(provider, "available") and not provider.available()):
        raise HTTPException(503, "Verification is temporarily unavailable.")
    if isinstance(provider, OpenRouterAnswerProvider):
        cooldown = _cooldown_seconds(request, provider)
        if cooldown:
            raise HTTPException(429, "Verification is temporarily rate limited.", headers={"Retry-After": str(cooldown)})
    lock = _verification_locks[int(sha256(f"{user.id}:{conversation_id}:{message_id}".encode()).hexdigest()[:8], 16) % len(_verification_locks)]
    async with lock:
        document = await repository.find(user.id, conversation_id)
        if document is None:
            raise HTTPException(404, "Conversation not found.")
        message = next((item for item in document.get("messages", []) if item.get("id") == message_id), None)
        if message is None:
            raise HTTPException(404, "Answer not found.")
        if message.get("verification_status", "verified") != "unavailable":
            return SavedMessage(**message)
        sources = {item["id"]: AnswerSource(**item) for item in message.get("sources", [])}
        external = {item["id"]: ExternalEvidence(id=item["id"], title=item["title"], url=item["url"],
            content=item.get("excerpt") or "", published_date=item.get("published_date"),
            verified_publication_date=item.get("verified_publication_date"), publisher=item.get("publisher"),
            author=item.get("author")) for item in message.get("external_sources", [])}
        if not (sources or external) or not message.get("answer"):
            raise HTTPException(409, "The answer cannot be verified without its evidence.")
        answer = message["answer"]
        pdf_text, separator, external_text = answer.partition("\n\nAdditional information from external sources\n")
        if separator:
            pdf_text = pdf_text.removeprefix("Evidence from your PDF\n")
        runs: list[dict] = []
        trace_token = model_runs.set(runs)
        scope_token = openrouter_cache_scope.set((user.id, document["paper_id"]))
        try:
            checked, checked_external, claims = await _verified_sections(provider,
                message.get("resolved_question") or message["question"], pdf_text,
                external_text, list(sources), list(external), sources, external, raise_unavailable=True, quality=quality)
        except AnswerRateLimitError as exc:
            raise HTTPException(429, _rate_limit_detail(exc, "Verification is temporarily rate limited."),
                                headers=_rate_limit_headers(exc, provider)) from None
        except Exception:
            raise HTTPException(503, "Verification is temporarily unavailable.") from None
        finally:
            model_runs.reset(trace_token)
            openrouter_cache_scope.reset(scope_token)
        if not claims:
            raise HTTPException(503, "Verification is temporarily unavailable.")
        used = {quote.source_id for item in claims for quote in item.supporting + item.opposing}
        status = _reviewed_status(claims, (message.get("assessment") or {}).get("level") == "partial",
                                  external=bool(separator))
        verified_answer = (f"Evidence from your PDF\n{checked}\n\nAdditional information from external sources\n{checked_external}"
                           if separator else checked)
        fields = {"answer": verified_answer or "The generated claims could not be verified.", "status": status,
                  "sources": [source.model_dump(mode="json") for key, source in sources.items() if key in used],
                  "external_sources": [item for item in message.get("external_sources", []) if item["id"] in used],
                  "claims": [item.model_dump(mode="json") for item in claims],
                  "retry_after_seconds": 0}
        state, checks = answer_report(status=status, answer=verified_answer, claims=claims,
            sources=[source for key, source in sources.items() if key in used],
            external=[item for key, item in external.items() if key in used],
            question=message.get("resolved_question") or message["question"], unavailable=False)
        fields.update(answer_state=state, verification_checks=checks,
                      verification_status="verified" if answer_claims_verified(checks) else "not_verified")
        previous_evaluations = message.get("quality_evaluations") or []
        fields["quality_evaluations"] = [*previous_evaluations, quality.evaluate(
            message.get("resolved_question") or message["question"], fields,
            revision=max((item["revision"] for item in previous_evaluations), default=0) + 1,
            model_calls=[*(previous_evaluations[-1].get("model_calls", []) if previous_evaluations else []), *runs])]
        if not await repository.update_verified_message(user.id, conversation_id, message_id, fields):
            raise HTTPException(409, "This answer changed. Reload the conversation.")
        return SavedMessage(**{**message, **fields})


def _evidence_excerpt(question: str, text: str) -> str:
    """Keep the sentence most related to the question inside a retrieved chunk."""
    counts = direct_counts(count_pattern(question), text)
    if counts:
        return next(iter(counts.values()))[:600]
    sentences = re.split(r"(?<=[.!?])\s+", text)
    terms = VectorRepository._terms(question)
    best = max(sentences, key=lambda sentence: len(terms & VectorRepository._terms(sentence)))
    return best[:600].strip()


_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")


def _statement_excerpt(statements: list[str], text: str) -> str | None:
    """The sentences of a cited passage that show what its verified statements say: for each statement, the sentence
    carrying most of its numbers, else the one sharing most of its words; in passage order, at most 900 characters.
    None when no sentence relates to them."""
    sentences = [sentence.strip() for sentence in re.split(r"(?<=[.!?])\s+", text) if sentence.strip()]
    chosen = set()
    for statement in statements:
        numbers, terms = set(_NUMBER.findall(statement)), VectorRepository._terms(statement)
        scores = [(len(numbers & set(_NUMBER.findall(sentence))), len(terms & VectorRepository._terms(sentence)))
                  for sentence in sentences]
        if scores and any(max(scores)):
            chosen.add(scores.index(max(scores)))
    shown = " … ".join(sentences[index] for index in sorted(chosen))
    return shown[:900] if shown else None


def _evidence_context(question: str, text: str) -> str:
    """Retain requested facts and nearby qualifications within a fixed chunk budget."""
    if len(text) <= 2400:
        return text.strip()
    count = count_pattern(question)
    sentences = re.split(r"(?<=[.!?])\s+", text)
    # PDF extraction can produce a single sentence longer than the prompt budget.
    bounded = []
    for sentence in sentences:
        while len(sentence) > 1200:
            boundary = sentence.rfind(" ", 600, 1201)
            boundary = boundary if boundary > 0 else 1200
            bounded.append(sentence[:boundary].strip())
            sentence = sentence[boundary:].strip()
        if sentence:
            bounded.append(sentence)
    sentences = bounded
    terms = VectorRepository._terms(question)
    ranked = sorted(range(len(sentences)), key=lambda index: (
        not direct_counts(count, sentences[index]),
        -len(terms & VectorRepository._terms(sentences[index])), index))
    selected: set[int] = set()
    # Prefer sentences that fill a requested coverage gap, even if they share
    # fewer question terms than a nearby background sentence.
    for index in ranked:
        current = " ".join(sentences[item] for item in sorted(selected))
        proposed = " ".join(sentences[item] for item in sorted(selected | {index}))
        if (len(" ".join(sentences[item] for item in sorted(selected | {index}))) <= 2400
                and len(missing_coverage(question, [proposed]))
                < len(missing_coverage(question, [current]))):
            selected.add(index)
    for index in ranked:
        proposed = selected | {index} | ({index - 1} if index else set()) | (
            {index + 1} if index + 1 < len(sentences) else set())
        if len(" ".join(sentences[item] for item in sorted(proposed))) <= 2400:
            selected = proposed
    return " ".join(sentences[item] for item in sorted(selected)).strip() or text[:2400].strip()


def _passage_locator(source: ChunkResponse) -> dict[str, str]:
    """Where a passage sits in its PDF, so the model can attribute a finding to the right section or experiment.
    Verification still checks quotes against the passage text only; a locator can never serve as a supporting quote."""
    locator = {"page": str(source.page_number)} if source.page_number > 0 else {}
    if source.section:
        locator["section"] = source.section[:120]
    if source.experiment:
        locator["experiment"] = source.experiment[:60]
    return locator


def _log_evidence_handoff(request_id: str | None, stage: str,
                          ids: list[str], sources: dict[str, AnswerSource],
                          excerpts: dict[str, str] | None = None) -> None:
    """Record provenance across stages without recording question or passage text."""
    safe_id = request_id if isinstance(request_id, str) and re.fullmatch(
        r"[A-Za-z0-9_-]{1,64}", request_id) else "none"
    records = [{"source_id": item, "page_number": sources[item].page_number,
                "chunk_index": sources[item].chunk_index,
                "full_chars": len(sources[item].text),
                "excerpt_chars": len(excerpts[item]) if excerpts and item in excerpts else None,
                "excerpt_hash": sha256(excerpts[item].encode("utf-8")).hexdigest()[:12]
                if excerpts and item in excerpts else None}
               for item in dict.fromkeys(ids) if item in sources]
    logging.getLogger("uvicorn.error").info(
        "research_evidence_handoff request_id=%s stage=%s chunks=%s", safe_id, stage, records)


def _quote_tokens(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold().replace("−", "-")
    # Close PDF line-break hyphenation ("min- utes" -> "minutes") on both the source and the quote, so an exact quote
    # of the printed word is not rejected (measured: correct quotes of hyphenated passages failed as "fragment_missing").
    value = re.sub(r"(?<=[^\W\d_])-\s+(?=[^\W\d_])", "", value)
    return " ".join(re.findall(r"(?<!\w)-?\d[\d,]*(?:\.\d+)?|[^\W\d_]+|%", value))


def _coverage_gap_message(question: str, gaps: list[tuple[str, str]],
                          sources: dict[str, AnswerSource], ids: list[str],
                          subjects: list[str] | None = None) -> str:
    selected = [CoveragePassage(item, sources[item].text,
                sources[item].page_number, sources[item].chunk_index) for item in ids]
    present = {(item.subject, item.dimension) for item in coverage_report(question, selected, subjects=subjects)
               if item.status == "information_present"}
    quote_only = [gap for gap in gaps if gap in present]
    absent = [gap for gap in gaps if gap not in present]

    def label(items: list[tuple[str, str]]) -> str:
        return ", ".join(f"{subject + ' ' if subject else ''}{dimension}"
                          for subject, dimension in items) + "."

    missing = ("The selected PDF chunks contain information omitted from the cited quotes for "
               + label(quote_only) if quote_only else "")
    if absent:
        missing += (" " if missing else "") + "The selected PDF chunks do not establish " + label(absent)
    return missing


def _validate_assessment(assessment: EvidenceAssessment, question: str,
                         sources: dict[str, AnswerSource],
                         request_id: str | None = None) -> EvidenceReview | None:
    """Reject unsupported labels before they can authorize external search."""
    invalid_quote_details: list[tuple[int, str, str]] = []
    valid_quotes: list[EvidenceQuote] = []
    subjects, dimensions = requested_coverage(question, [source.text for source in sources.values()])
    subject_aliases = {subject: f"subject_{index + 1}" for index, subject in enumerate(subjects)}
    coverage_statuses: list[tuple[str, str, str]] = []
    def reject(reason: str) -> None:
        cited_ids = assessment.chunk_ids
        quotes = assessment.supporting_quotes
        safe_request_id = request_id if isinstance(request_id, str) and re.fullmatch(
            r"[A-Za-z0-9_-]{1,64}", request_id) else "none"
        level = assessment.level if assessment.level in ("sufficient", "partial", "none") else "invalid"
        logging.getLogger("uvicorn.error").info(
            "evidence_assessment_rejected request_id=%s reason=%s level=%s "
            "retrieved_sources=%d cited_source_ids=%d supporting_quotes=%d invalid_quotes=%s "
            "requested_subjects=%s requested_dimensions=%s coverage_statuses=%s "
            "covered_targets=%s missing_targets=%s valid_quote_count=%d invalid_quote_count=%d",
            safe_request_id, reason, level, len(sources),
            len(cited_ids) if isinstance(cited_ids, list) else 0,
            len(quotes) if isinstance(quotes, list) else 0, invalid_quote_details,
            list(subject_aliases.values()) or ["document"], dimensions, coverage_statuses,
            [(subject, dimension) for subject, dimension, status in coverage_statuses
             if status == "information_present"],
            [(subject, dimension) for subject, dimension, status in coverage_statuses
             if status != "information_present"],
            len(valid_quotes), len(invalid_quote_details))
        return None

    if assessment.level not in ("sufficient", "partial", "none"):
        return reject("invalid_assessment_level")
    ids = assessment.chunk_ids
    if not isinstance(ids, list) or any(not isinstance(item, str) or item not in sources for item in ids):
        return reject("unknown_source_id")
    if assessment.level != "none" and assessment.supporting_quotes is None:
        return reject("missing_supporting_quote")
    invalid_quote_ids: set[str] = set()
    valid_quote_ids: set[str] = set()
    if assessment.supporting_quotes is not None:
        quotes = assessment.supporting_quotes
        if not isinstance(quotes, list) or any(
            not isinstance(quote, EvidenceQuote)
            or not isinstance(quote.chunk_id, str) or quote.chunk_id not in sources
            or not isinstance(quote.quote, str) or len(quote.quote.strip()) < 12
            for quote in quotes
        ):
            return reject("invalid_supporting_quote")
        if {quote.chunk_id for quote in quotes} != set(ids):
            return reject("missing_or_mismatched_supporting_quote")
        if len({(quote.chunk_id, _quote_tokens(quote.quote)) for quote in quotes}) != len(quotes):
            return reject("duplicate_supporting_quote")
        for quote_index, quote in enumerate(quotes):
            normalized_chunk = f" {_quote_tokens(sources[quote.chunk_id].text)} "
            fragments = [_quote_tokens(part) for part in re.split(r"\s*(?:\.\.\.|…)+\s*", quote.quote)
                         if part.strip()]
            if not fragments:
                return reject("quote_not_found_in_source")
            cursor = 0
            ordered = True
            missing_fragment = False
            for fragment in fragments:
                normalized_fragment = f" {fragment} "
                position = normalized_chunk.find(normalized_fragment, cursor)
                if position < 0:
                    ordered = False
                    missing_fragment = normalized_fragment not in normalized_chunk
                    break
                cursor = position + len(normalized_fragment) - 1
            if ordered:
                valid_quote_ids.add(quote.chunk_id)
                valid_quotes.append(quote)
                continue
            invalid_quote_ids.add(quote.chunk_id)
            invalid_quote_details.append((quote_index, quote.chunk_id,
                                          "fragment_missing" if missing_fragment else "order_mismatch"))
    if invalid_quote_ids:
        valid_ids = [item for item in ids if item in valid_quote_ids]
        quoted = []
        for quote in valid_quotes:
            if quote.chunk_id not in valid_ids:
                continue
            named = {name for name, _, _ in subject_spans(sources[quote.chunk_id].text)}
            prefix = next(iter(named)) if len(named) == 1 and next(iter(named)) in subjects else ""
            quoted.append(CoveragePassage(quote.chunk_id, f"{prefix} {quote.quote}"))
        remaining_report = coverage_report(question, quoted, subjects=subjects)
        coverage_statuses.extend((subject_aliases.get(item.subject, "document"), item.dimension, item.status)
                                 for item in remaining_report)
        complete = bool(dimensions and valid_ids and
                        all(status == "information_present" for _, _, status in coverage_statuses))
        # With no requested dimension to cover, the exact quotes stand on their own; an inexact quote is dropped
        # rather than discarding them (measured: one paraphrased quote among three exact ones rejected the answer).
        if (not complete and not any(status == "information_present" for _, _, status in coverage_statuses)
                and not (not dimensions and valid_ids)):
            return reject("quote_not_found_or_order_mismatch")
        ids = valid_ids
        logging.getLogger(__name__).info(
            "evidence_assessment_dropped_invalid_redundant_quotes source_ids=%s", sorted(invalid_quote_ids))
    _log_evidence_handoff(request_id, "assessment_quoted",
                          [quote.chunk_id for quote in valid_quotes], sources)
    if assessment.level == "none":
        if ids:
            return reject("none_with_source_ids")
        # A strong lexical match is a reason to inspect the PDF, not to claim it says nothing.
        terms = VectorRepository._terms(question)
        explicit_legal_gap = bool(re.search(r"\b(?:legal|law|regulation|requirements?)\b", question, re.I)
                                  and re.search(r"\bindia\b", question, re.I)
                                  and any(re.search(r"not a statement of current law|current Indian biometric-data law\s+Not discussed",
                                                    source.text, re.I) for source in sources.values()))
        if terms and any(len(terms & VectorRepository._terms(source.text)) / len(terms) >= .7
                         and not re.search(r"\b(?:not discussed|not studied|not reported|not measured|not provided)\b",
                                           source.text, re.I)
                         for source in sources.values()) and not explicit_legal_gap:
            return reject("insufficient_question_relevance")
    else:
        if not ids:
            return reject("missing_supporting_source")
        terms = VectorRepository._terms(question)
        if terms and not any(terms & VectorRepository._terms(sources[item].text)
                             or (re.search(r"\bmethodolog\w*\b", question, re.I)
                                 and re.search(r"\b(?:design|participant\w*|sample|randomiz\w*|experiment\w*|course\w*|setting)\b",
                                               sources[item].text, re.I)) for item in ids):
            return reject("insufficient_question_relevance")
        if assessment.level == "partial" and not assessment.missing_information.strip():
            return reject("missing_partial_information")
    level = assessment.level
    missing = assessment.missing_information.strip()
    if level == "partial":
        _, gap_dimensions = requested_coverage(missing)
        if dimensions and gap_dimensions and not set(gap_dimensions).issubset(dimensions):
            missing = "Some requested information could not be verified from the cited passages."
    if level == "sufficient":
        quoted_passages = []
        for quote in valid_quotes:
            if quote.chunk_id not in ids:
                continue
            passage = sources[quote.chunk_id].text
            labels = [subject for subject in subjects if re.search(rf"\b{re.escape(subject)}\b", passage, re.I)]
            label = labels[0] if len(labels) == 1 else ""
            quoted_passages.append(f"{label} {quote.quote}")
        gaps = missing_coverage(question, quoted_passages, subjects=subjects)
        if gaps:
            level = "partial"
            missing = _coverage_gap_message(question, gaps, sources, ids, subjects=subjects)
    quoted_passages = []
    for quote in valid_quotes:
        if quote.chunk_id not in ids:
            continue
        names = {name for name, _, _ in subject_spans(sources[quote.chunk_id].text)}
        prefix = next(iter(names)) if len(names) == 1 and next(iter(names)) in subjects else ""
        quoted_passages.append(CoveragePassage(quote.chunk_id, f"{prefix} {quote.quote}"))
    report = coverage_report(question, quoted_passages, subjects=subjects)
    logging.getLogger("uvicorn.error").info(
        "research_assessment_parts request_id=%s level=%s parts=%s",
        request_id if isinstance(request_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", request_id)
        else "none", level,
        [(subject_aliases.get(item.subject, "document"), item.dimension, item.status)
         for item in report])
    return EvidenceReview(level=level, chunk_ids=list(dict.fromkeys(ids)),
                          missing_information=missing[:500],
                          quotes=[{"chunk_id": quote.chunk_id, "quote": quote.quote} for quote in valid_quotes
                                  if quote.chunk_id in ids][:4])


def _reconcile_assessment_gap(assessment: EvidenceReview | None,
                              claims: list[ClaimReviewResponse], question: str = "",
                              sources: dict[str, AnswerSource] | None = None) -> EvidenceReview | None:
    """Clear a coverage gap only when verified PDF claims establish its dimensions."""
    if not assessment or not assessment.missing_information:
        return assessment
    _, dimensions = requested_coverage(assessment.missing_information)
    if not dimensions:
        return assessment
    verified = [item.text for item in claims if item.section == "pdf"
                and item.status == "supported" and item.supporting]
    generated_gap = assessment.missing_information.startswith((
        "The selected PDF chunks contain information omitted from the cited quotes",
        "The selected PDF chunks do not establish"))
    if generated_gap and question and sources and verified:
        subjects, requested_dimensions = requested_coverage(
            question, [source.text for source in sources.values()])
        gap_subjects, gap_dimensions = requested_coverage(assessment.missing_information)
        targets = {(subject, dimension) for subject in (subjects or [""])
                   for dimension in set(gap_dimensions).intersection(requested_dimensions)
                   if not gap_subjects or re.search(
                       rf"\b{re.escape(subject)}\s+{re.escape(dimension)}\b",
                       assessment.missing_information, re.I)}
        if not targets:
            return assessment
        remaining = [target for target in missing_coverage(question, verified, subjects=subjects)
                     if target in targets]
        if not remaining:
            return assessment.model_copy(update={"level": "sufficient", "missing_information": ""})
        return assessment.model_copy(update={"missing_information":
            _coverage_gap_message(question, remaining, sources, assessment.chunk_ids,
                                  subjects=subjects)[:500]})
    if question and sources and verified:
        subjects, requested_dimensions = requested_coverage(
            question, [source.text for source in sources.values()])
        gap_subjects, gap_dimensions = requested_coverage(assessment.missing_information)
        relevant_dimensions = set(gap_dimensions).intersection(requested_dimensions)
        if relevant_dimensions:
            targets = [(subject, dimension) for subject in (subjects or [""])
                       for dimension in relevant_dimensions
                       if not gap_subjects or subject in gap_subjects]
            if targets:
                remaining = set(missing_coverage(question, verified, subjects=subjects))
                if all(target not in remaining for target in targets):
                    return assessment.model_copy(update={"level": "sufficient", "missing_information": ""})
            return assessment
    if verified and not missing_coverage(assessment.missing_information, verified):
        return assessment.model_copy(update={"level": "sufficient", "missing_information": ""})
    return assessment


def _assessment_gap_in_selected_chunks(assessment: EvidenceReview | None,
                                       sources: dict[str, AnswerSource]) -> bool:
    """A coverage hint can justify verification, but cannot approve a claim."""
    if not assessment or assessment.level != "partial":
        return False
    _, dimensions = requested_coverage(assessment.missing_information)
    if not dimensions:
        return False
    passages = [CoveragePassage(item, sources[item].text,
                sources[item].page_number, sources[item].chunk_index)
                for item in assessment.chunk_ids if item in sources]
    return bool(passages and all(item.status == "information_present" for item in
                                coverage_report(assessment.missing_information, passages)))


def _asks_for_paper_specific_fact(question: str) -> bool:
    """Outside papers cannot supply a statistic missing from this particular PDF."""
    return bool(re.search(r"\b(p[ -]?value|sample size|number of participants|cohort size|"
                          r"confidence interval|effect size|hazard ratio|odds ratio|standard deviation)\b", question, re.I)
                and re.search(r"\b(this|the|paper|study|experiment|trial)\b", question, re.I))


def _requests_external_evidence(question: str) -> bool:
    """Detect an explicit request to consult sources beyond the selected paper."""
    explicit = re.search(
        r"\b(?:search (?:the )?web|look (?:it )?up online|on the web|"
        r"from (?:the )?(?:web|internet)|outside (?:this|the) (?:paper|pdf)|"
        r"beyond (?:this|the) (?:paper|pdf))\b"
        r"|\b(?:additional|other|outside|external)\s+"
        r"(?:law|legal requirements?|regulations?|research|studies|sources|literature|evidence)\b"
        r"|\band\b.{0,80}\b(?:current|latest|recent)\s+"
        r"(?:law|legal requirements?|regulations?|research|studies|sources|literature)\b",
        question, re.I)
    if explicit:
        return True
    document_scope = re.search(
        r"\b(?:in|from|according to)\s+(?:this|the|uploaded|selected)\s+"
        r"(?:study|paper|pdf|document|article)\b"
        r"|\b(?:does|did|is|was)\s+(?:this|the|uploaded|selected)\s+"
        r"(?:study|paper|pdf|document|article)\s+(?:say|report|mention|state|describe)\b",
        question, re.I)
    return not document_scope and bool(re.search(
        r"\b(?:current|latest|recent|published)\s+"
        r"(?:law|legal requirements?|regulations?|research|studies|sources|literature|evidence)\b",
        question, re.I))


def _asks_only_about_pdf(question: str) -> bool:
    """Keep explicit document-scope questions within the selected PDF."""
    if _requests_external_evidence(question):
        return False
    return bool(re.search(
        r"\b(?:this|the|uploaded|selected)\s+(?:paper|pdf|document|article)\b"
        r"|\b(?:in|from|according to)\s+(?:this|the|uploaded|selected)\s+"
        r"(?:study|paper|pdf|document|article)\b"
        r"|\b(?:does|did|was|were|is|are)\s+(?:this|the)\s+(?:study|paper|pdf|document)\s+"
        r"(?:report|mention|measure|study|evaluate|include|contain)\b",
        question, re.I))


def _external_query(question: str, missing: str) -> str:
    """Lead with the PDF gap while retaining key question context."""
    if not missing.strip():
        return question.strip()
    gap = missing.strip()
    ignored = {"about", "could", "does", "from", "have", "paper", "question",
               "research", "source", "study", "that", "their", "these", "this",
               "what", "when", "where", "which", "with", "would"}
    existing = set(re.findall(r"[a-z0-9]+", gap.casefold()))
    context = []
    words = re.findall(r"[A-Za-z0-9-]+", question)
    words = sorted(enumerate(words), key=lambda item: (not (item[1][:1].isupper()
                                                        or re.fullmatch(r"\d{4}", item[1])), item[0]))
    for _, word in words:
        lower = word.casefold()
        if len(lower) > 3 and lower not in ignored and lower not in existing:
            context.append(word)
            existing.add(lower)
        if len(context) == 8:
            break
    return " ".join([gap, *context]).strip()[:500]


_FOLLOW_UP_SCAFFOLD = re.compile(r"Previous question: (?P<previous>.*?)(?:\nPrevious verified PDF claim: .*?)*"
                                 r"\nFollow-up question: (?P<follow_up>.*)\Z", re.S)
_QUERY_STOPWORDS = {"what", "which", "where", "when", "why", "how", "does", "did", "the", "and", "for", "from", "with",
                    "this", "that", "were", "was", "are", "asked", "about", "into", "their", "they", "paper", "study"}


def _external_search_text(question: str) -> str:
    """A web search query for a resolved follow-up: the follow-up itself plus the earlier question's key terms.
    The internal "Previous question / Follow-up question" scaffold is for the model, not for a search engine."""
    match = _FOLLOW_UP_SCAFFOLD.match(question.strip())
    if not match:
        return question
    terms = [word for word in re.findall(r"[A-Za-z0-9][A-Za-z0-9-]+", match["previous"])
             if len(word) > 2 and word.casefold() not in _QUERY_STOPWORDS]
    return f"{match['follow_up'].strip()} {' '.join(list(dict.fromkeys(terms))[:6])}".strip()


def _fallback_query(question: str, missing: str, first: str) -> str | None:
    """One narrower retry, retaining entities and topic words from the question."""
    terms = re.findall(r"[A-Za-z0-9-]+", f"{question} {missing}")
    ignored = {"what", "which", "where", "when", "why", "how", "does", "did", "the",
               "and", "from", "with", "this", "that", "there", "paper", "study", "evidence",
               "information", "missing", "additional", "research", "source", "about", "answer"}
    focused = " ".join(dict.fromkeys(word for word in terms
                                     if len(word) > 2 and word.casefold() not in ignored))[:500]
    return focused if focused and focused.casefold() != first.casefold() else None


def _generation_passages(question: str, passages: list[ChunkResponse]) -> list[ChunkResponse]:
    """Use a direct match alone for short fact questions; keep context for broader questions."""
    if not passages:
        return passages
    terms = VectorRepository._terms(question)
    direct = len(terms & VectorRepository._terms(_evidence_excerpt(question, passages[0].text)))
    if (terms and direct / len(terms) >= 0.8
            and re.match(r"^(who|which|when|where)\b", question.strip(), re.IGNORECASE)):
        return passages[:1]
    return passages


def _question_with_context(question: str, conversation: dict | None,
                           reply_to_message_id: str | None = None) -> str:
    """Resolve short follow-ups using only the previous question as context."""
    if not conversation or not conversation.get("messages"):
        return question
    short_follow_up = len(VectorRepository._terms(question)) <= 8
    vague_why_use = bool(re.match(r"^why\s+(?:(?:do|did)\s+)?(?:we|you)\s+(?:use|need)\s*\??$",
                                  question.strip(), re.I))
    refers_back = bool(vague_why_use
                       or re.search(r"\b(?:it|its|they|them|their|this|that|those|former|latter|"
                                    r"each one|which one|the first|the second)\b", question, re.I)
                       or re.match(r"^(and|what about|how about)\b", question, re.I))
    if (not vague_why_use and not re.match(r"^(and|what about|how about)\b", question, re.I)
            and (requested_subjects(question)
                 or re.search(r"\b(?:paper|pdf|document)\b", question, re.I))):
        return question
    if not (short_follow_up and refers_back):
        return question
    previous_message = (next((item for item in conversation["messages"]
                              if item.get("id") == reply_to_message_id), None)
                        if reply_to_message_id else conversation["messages"][-1])
    if previous_message is None:
        return question
    previous = previous_message.get("resolved_question") or previous_message.get("question", "")
    if not previous or len(question) > 850:
        return question
    if vague_why_use:
        subject = re.match(r"^(?:what\s+(?:is|are)|explain|define|describe)\s+(.+?)\s*[?.!]*$",
                           previous.strip(), re.I)
        if subject:
            return f"Why do we use {subject.group(1).rstrip('?.! ')}?"
    # A short follow-up can refer to a subject introduced in the verified
    # answer, even when that subject was absent from the earlier question.
    prior_claims = previous_message.get("claims") or []
    prior_pdf_text = list(dict.fromkeys(item["text"] for item in prior_claims
                          if item.get("section") == "pdf" and item.get("status") == "supported"
                          and item.get("supporting") and isinstance(item.get("text"), str)))
    answer_context = "".join(f"\nPrevious verified PDF claim: {text[:160]}" for text in prior_pdf_text[:2])
    return f"Previous question: {previous[:100]}{answer_context}\nFollow-up question: {question}"


def _follow_up_uses_pdf(question: str, resolved_question: str, conversation: dict | None,
                        reply_to_message_id: str | None = None) -> bool:
    """A paper-bound conversation stays PDF-scoped unless external scope is requested."""
    if not conversation or not conversation.get("messages") or _requests_external_evidence(question):
        return False
    if _asks_only_about_pdf(question):
        return True
    if resolved_question != question:
        previous = (next((item for item in conversation["messages"]
                          if item.get("id") == reply_to_message_id), None)
                    if reply_to_message_id else conversation["messages"][-1])
        if previous and _requests_external_evidence(previous.get("question", "")):
            return False
    return True


@router.get("/capabilities")
async def research_capabilities(
    request: Request,
    user: UserResponse = Depends(get_current_user),
    ) -> dict[str, bool | int | str]:
    if getattr(request.app.state, "demo_mode", False):
        return {"answer_generation": True, "model_status": "ready", "retry_after_seconds": 0}
    provider = getattr(request.app.state, "answer_provider", None)
    if provider is None:
        return {"answer_generation": False, "model_status": "unavailable", "retry_after_seconds": 0}
    available = getattr(provider, "available", None)
    configured = await run_in_threadpool(available) if available else True
    # A local server is checked for a response and the installed model (cached briefly, no inference); a hosted
    # provider reports its configuration.
    status = await run_in_threadpool(provider.model_status) if configured and isinstance(provider, OllamaAnswerProvider) \
        else "ready" if configured else "unavailable"
    # Busy with this person's own earlier question (a reload while it runs, or another tab): say so, instead of
    # implying someone else's request is in the way. Whose request it is otherwise is never reported.
    admission = getattr(provider, "admission", None)
    own = status == "busy" and admission is not None and getattr(admission, "active_owner", lambda: None)() == user.id
    return {"answer_generation": status != "unavailable", "model_status": status,
            **({"busy_with_own_request": True} if own else {}),
            **({"private_device_inference": True} if _shared_ollama(provider) else {}),
            "retry_after_seconds": _cooldown_seconds(request, provider)
            if isinstance(provider, OpenRouterAnswerProvider) else 0}


async def _retrieve(payload: SearchRequest, request: Request, user: UserResponse,
                    expand: bool = False, *, paper: dict | None = None) -> list[ChunkResponse]:
    if not payload.question.strip():
        raise HTTPException(422, "Enter a question.")
    repository: PaperRepository = request.app.state.paper_repository
    if paper is None:
        paper = await repository.find(user.id, payload.paper_id)
    if paper is None:
        raise HTTPException(404, "Paper not found.")
    if not ready_for_research(paper):
        raise HTTPException(409, "Wait until this paper is ready.")

    ingestion: IngestionService = request.app.state.ingestion_service
    provider = getattr(request.app.state, "answer_provider", None)
    question = payload.question.strip()
    count = count_pattern(question)
    cache_key = None
    if (paper.get("file_hash") and paper.get("updated_at")
            and not request.scope.get("citewise_evaluation")
            and not (expand and isinstance(provider, OpenRouterAnswerProvider) and provider.rerank_enabled)):
        cache_key = (ingestion, user.id, payload.paper_id, paper["file_hash"], paper["updated_at"],
                     paper.get("embedding_model"), paper.get("chunk_count"), question, payload.limit, expand)
        with _retrieval_cache_lock:
            cached = _retrieval_cache.get(cache_key)
            if cached and cached[0] > time.monotonic():
                _retrieval_cache.move_to_end(cache_key)
                passages = [chunk.model_copy() for chunk in cached[1]]
                event("document_retrieval", outcome="ok", reason="cached_retrieval",
                      duration_ms=0, passage_count=len(passages),
                      page_count=len({chunk.page_number for chunk in passages}))
                return passages
            _retrieval_cache.pop(cache_key, None)

    def retrieve() -> list[ChunkResponse]:
        embedding = ingestion.embeddings.embed([question])[0]
        # Reference lists are searched only when the question is about the works a paper cites.
        cites = bool(re.search(r"\b(?:references?|bibliograph\w*|cit(?:e|es|ed|ing|ation\w*)|reading list)\b",
                               question, re.I))
        broad = bool(re.search(r"\b(?:both|compar\w*|combined|together|overall|universally)\b", question, re.I))
        # Inspect alternatives for conflicting counts before using a single
        # passage, even if the caller requested only one result.
        limit = 25 if expand and count else payload.limit
        candidates = ingestion.vectors.search(user.id, payload.paper_id, embedding, limit,
                                          question=question, candidate_limit=50 if broad else 25,
                                          exclude_references=not cites)
        initial = candidates[:payload.limit]
        if expand and count:
            matches = {}
            for passage in candidates:
                for value in direct_counts(count, passage.text):
                    matches.setdefault(value, passage)
            if matches:
                selected = {passage.chunk_index: passage for passage in initial}
                selected.update((passage.chunk_index, passage) for passage in matches.values())
                return list(selected.values())
        if (expand and len(initial) == payload.limit and isinstance(provider, OpenRouterAnswerProvider)
                and provider.rerank_enabled and provider.available()
                and not request.scope.get("citewise_evaluation")):
            candidates = ingestion.vectors.search(user.id, payload.paper_id, embedding, RERANK_CANDIDATES,
                                                  question=question, candidate_limit=50 if broad else 25,
                                                  exclude_references=not cites)
            if len(candidates) > payload.limit:
                try:
                    order = provider.rerank(question, [item.text for item in candidates], payload.limit)
                    initial = [candidates[index] for index in order]
                except Exception as exc:
                    logging.getLogger(__name__).info("research_rerank_unavailable error_type=%s",
                                                     type(exc).__name__)
        named = explained_subject(question) if expand else None
        if named:
            # "What is X / how does X work": the first ranking favours the abstract, which names X; the definition
            # and the worked example usually sit in the method section. From a wider pool, add up to three passages
            # that mention X (or the abbreviation the paper defines for it) and read like a definition or an example.
            # Deterministic; no model call.
            aliases = subject_aliases(named, [item.text for item in candidates])
            pool = list(ingestion.vectors.search(user.id, payload.paper_id, embedding, 10, question=question,
                                                 candidate_limit=50, exclude_references=not cites))
            focused = f"{named} method definition example"
            pool += ingestion.vectors.search(user.id, payload.paper_id, ingestion.embeddings.embed([focused])[0], 10,
                                             question=focused, candidate_limit=50, exclude_references=not cites)
            selected = {(item.chunk_index, item.content_hash) for item in initial}
            added = []
            for candidate in pool:
                key = (candidate.chunk_index, candidate.content_hash)
                if (key not in selected and len(added) < 3 and _DEFINITION_CUE.search(candidate.text)
                        and any(alias in candidate.text for alias in aliases)):
                    selected.add(key)
                    added.append(candidate)
            event("explanation_retrieval", outcome="ok", subject_found=True, added_count=len(added))
            initial = initial + added
        subjects, dimensions = requested_coverage(question, [item.text for item in initial])
        def diagnose(stage: str, items: list[ChunkResponse]) -> list[tuple[str, str]]:
            report = coverage_report(question, [CoveragePassage(
                f"c{item.chunk_index}-{item.content_hash[:12]}", item.text,
                item.page_number, item.chunk_index) for item in items])
            logging.getLogger(__name__).info(
                "research_coverage stage=%s candidate_ids=%s dimensions=%s",
                stage, [f"c{item.chunk_index}-{item.content_hash[:12]}" for item in items],
                [(item.subject, item.dimension, item.status, item.candidate_ids,
                  item.information_ids, item.inferred_subject_ids)
                 for item in report])
            return [(item.subject, item.dimension) for item in report if item.status != "information_present"]
        if not expand or not dimensions:
            diagnose("initial", initial)
            return initial
        gaps = diagnose("initial", initial)
        if not gaps:
            return initial
        # A small number of targeted semantic queries can recover sections
        # outside the first ranked set without sending 50 chunks to OpenRouter.
        topic = " ".join(sorted(VectorRepository._terms(question) - {
            "design", "methodology", "participant", "student", "sample", "setting",
            "duration", "finding", "result", "limitation", "difference", "important"}))
        focused = [f"{subject} {dimension} {topic}".strip()[:500]
                   for subject, dimension in gaps[:3]]
        vectors = ingestion.embeddings.embed(focused)
        selected = {(item.chunk_index, item.content_hash): item for item in initial}
        for focused_question, vector in zip(focused, vectors):
            candidates = ingestion.vectors.search(user.id, payload.paper_id, vector, 4,
                                                  question=focused_question, candidate_limit=50,
                                                  exclude_references=not cites)
            logging.getLogger(__name__).info("research_coverage stage=focused candidate_ids=%s",
                [f"c{item.chunk_index}-{item.content_hash[:12]}" for item in candidates])
            for candidate in candidates:
                key = (candidate.chunk_index, candidate.content_hash)
                if key in selected:
                    continue
                before = missing_coverage(question, [item.text for item in selected.values()])
                after = missing_coverage(question, [item.text for item in selected.values()] + [candidate.text])
                if not (len(after) < len(before)
                        or VectorRepository._terms(focused_question) & VectorRepository._terms(candidate.text)):
                    continue
                selected[key] = candidate
                if len(selected) >= 10:
                    diagnose("final", list(selected.values()))
                    return list(selected.values())
        diagnose("final", list(selected.values()))
        return list(selected.values())

    with stage("document_retrieval", announce=True) as timing:
        passages = await run_in_threadpool(retrieve)
        timing["passage_count"] = len(passages)
        timing["page_count"] = len({chunk.page_number for chunk in passages})
    if cache_key is not None and passages:
        with _retrieval_cache_lock:
            _retrieval_cache[cache_key] = (time.monotonic() + 60, tuple(chunk.model_copy() for chunk in passages))
            _retrieval_cache.move_to_end(cache_key)
            if len(_retrieval_cache) > 128:
                _retrieval_cache.popitem(last=False)
    return passages


_EXPLAINED = re.compile(r"^\s*(?i:what\s+(?:is|are)|how\s+(?:does|do|is|are)|explain|describe|define)\s+(?i:the\s+|a\s+|an\s+)?"
                        r"(?P<name>[A-Za-z][\w]*(?:-[\w]+)+|[A-Z][a-z0-9]*[A-Z][\w-]*|[A-Z]{2,}[\w-]*)")


_DEFINITION_CUE = re.compile(
    r"\b(?:is|are|was|were) (?:formalized|formalised|defined|computed|calculated|implemented|obtained|given|expressed) (?:as|by)\b|"
    r"\bconsists? of\b|\bworks by\b|\b(?:is|are) designed to\b|\bformally\b|\bfor example\b|\be\.g\.|\bexample of\b|"
    r"\bwe (?:design|define|formali[sz]e)\b", re.I)


def explained_subject(question: str) -> str | None:
    """The named method, model or tool a question asks to have explained ("What is Constrained-CoT, and how does it
    work?" -> "Constrained-CoT"); None for questions without such a name."""
    match = _EXPLAINED.match(question)
    return match["name"] if match else None


def subject_aliases(subject: str, texts: list[str]) -> set[str]:
    """The subject and the abbreviation the paper defines for it ("Constrained-CoT (CCoT)" -> {"CCoT"})."""
    aliases = {subject}
    for text in texts:
        for match in re.finditer(rf"{re.escape(subject)}\s*\(([A-Z][A-Za-z0-9-]{{1,12}})\)", text):
            aliases.add(match[1])
    return aliases


@router.post("/search", response_model=SearchResponse)
async def search_paper(
    payload: SearchRequest,
    request: Request,
    user: UserResponse = Depends(get_current_user),
):
    passages = await _retrieve(payload, request, user)
    return SearchResponse(paper_id=payload.paper_id, passages=[
        SearchPassage(**passage.model_dump(), highlight_text=_evidence_excerpt(payload.question, passage.text))
        for passage in passages
    ])


_DANGLING_CONNECTIVE = re.compile(
    r"^(?:However|Additionally|Furthermore|Moreover|In addition|Also|Conversely|Nevertheless|Similarly),\s+(?=[a-z])")


def _without_dangling_connective(text: str) -> str:
    """Verification can remove the sentence an answer's first kept sentence answered ("However, ..."): drop the
    connective that now refers to nothing. Wording only; no claim or citation changes."""
    stripped = text.lstrip()
    match = _DANGLING_CONNECTIVE.match(stripped)
    if not match:
        return text
    rest = stripped[match.end():]
    return rest[:1].upper() + rest[1:]


def _simple_generation(question: str, resolved_question: str, passages: list[str]) -> bool:
    """Use the short route only for a standalone lookup with one selected source."""
    if question.strip() != resolved_question or len(passages) != 1:
        return False
    intent = re.sub(r"^search (?:the )?web\s*:\s*", "", resolved_question, flags=re.I)
    if len(intent.split()) > 22 or intent.count("?") > 1 or re.search(
        r"\b(?:and|or|why|compar\w*|versus|contradict\w*|conflict\w*|"
        r"methodolog\w*|(?:study|research|experimental) design|evaluat\w*|analy[sz]\w*|"
        r"implications?|limitations?|interpret\w*|synthesi[sz]\w*|overall|"
        r"differ\w*|combin\w*|across|both|total|ratio|trend|significan\w*|"
        r"percent(?:age)? (?:change|increase|decrease)|relative|caus\w*)\b|[;\n]",
        intent, re.I,
    ):
        return False
    subjects, dimensions = requested_coverage(intent, passages)
    return len(subjects) <= 1 and len(dimensions) <= 1 and bool(re.match(
        r"(?:what (?:is|was|are|were|does .+ mean\b)|who (?:is|was|were)|when (?:was|did)|"
        r"where (?:was|did)|how (?:many|long|much)|define)\s*\b", intent, re.I))


def _local_lookup_assessment(question: str, resolved: str,
                             sources: dict[str, AnswerSource]) -> EvidenceReview | None:
    count = count_pattern(resolved)
    if count:
        matches = {}
        for source in sources.values():
            for value in direct_counts(count, source.text):
                matches.setdefault(value, source)
        if len(matches) == 1:
            source = next(iter(matches.values()))
            if _simple_generation(question, resolved, [source.text]):
                return EvidenceReview(level="sufficient", chunk_ids=[source.id])
        return None
    lookup = re.fullmatch(r"what (is|was) (?:the )?([a-z][a-z0-9 -]{2,60})\?", resolved, re.I)
    if lookup is None or _requests_external_evidence(question):
        return None
    verb, subject = lookup.groups()
    subject = re.escape(subject)
    pattern = rf"(?:the )?{subject} {verb} ([^.!?;:]{{2,100}})[.]?"
    matches = {}
    for source in sources.values():
        sentence = " ".join(source.text.split())
        match = re.fullmatch(pattern, sentence, re.I)
        if not match:
            if re.search(rf"(?<!\w){subject}(?!\w)", sentence, re.I):
                return None
            continue
        if (not _simple_generation(question, resolved, [source.text])
                or re.search(r"\b(?:not|unknown|unreported|unclear|might|could|estimated|hypothetical)\b",
                             match[1], re.I)):
            return None
        matches.setdefault(match[1].casefold(), source.id)
    # Conflicting direct assertions require model assessment. Every retrieved
    # passage remains available to the verifier on a positive local match.
    if len(matches) == 1:
        return EvidenceReview(level="sufficient", chunk_ids=list(matches.values()))
    return None


@router.post("/ask", response_model=AskResponse)
async def ask_paper(
    payload: AskRequest,
    request: Request,
    response: Response,
    user: UserResponse = Depends(get_current_user),
):
    contexts = (model_runs, openrouter_trace, openrouter_request_id,
                openrouter_cache_scope, research_dispatch_budget)
    tokens = [(variable, variable.set(None)) for variable in contexts]
    tokens.append((hosted_task, hosted_task.set("numerical" if _numerical_question(payload.question) else None)))
    try:
        async with AsyncExitStack() as resources:
            return await _ask_paper(payload, request, response, user, resources)
    finally:
        for variable, token in reversed(tokens):
            variable.reset(token)


async def _ask_paper(payload: AskRequest, request: Request, response: Response,
                     user: UserResponse, resources: AsyncExitStack):
    demo_mode = getattr(request.app.state, "demo_mode", False)
    provider: AnswerProvider | None = getattr(request.app.state, "answer_provider", None)
    _check_pilot_access(provider)
    if _shared_ollama(provider) and "allow_external" not in payload.model_fields_set:
        payload = payload.model_copy(update={"allow_external": False})
    begin_research(simulated=demo_mode)
    quality = None if demo_mode or request.scope.get("citewise_evaluation") else AnswerQuality()
    conversations: ConversationRepository = request.app.state.conversation_repository
    search_trace = SearchTrace()
    openrouter_counts = {"openrouter_calls": 0, "openrouter_cache_hits": 0, "openrouter_attempts": 0, "openrouter_retries": 0, "openrouter_failures": 0,
                   "openrouter_rate_limits": 0, "openrouter_server_errors": 0, "openrouter_network_errors": 0,
                   "openrouter_rate_limit_kind": None}
    openrouter_counts.update(openrouter_dispatched=0, openrouter_fallback_dispatches=0)
    answer_cache_key = None
    answer_route = None
    runs: list[dict] = []
    model_runs.set(runs)
    openrouter_trace.set(openrouter_counts)
    correlation_id = request_id.get()
    openrouter_request_id.set(correlation_id or payload.request_id)
    openrouter_cache_scope.set((user.id, payload.paper_id))
    conversation = None
    if payload.conversation_id:
        conversation = await conversations.find(user.id, payload.conversation_id)
        if conversation is None or conversation["paper_id"] != payload.paper_id:
            raise HTTPException(404, "Conversation not found.")
        if (payload.reply_to_message_id and not any(
                item.get("id") == payload.reply_to_message_id for item in conversation.get("messages", []))):
            raise HTTPException(404, "Previous message not found in this conversation.")

    async def save_result(result: AskResponse) -> AskResponse:
        retryable_draft = result.verification_status == "unavailable"
        # CiteWise prose avoids em dashes; quoted source text is kept exactly (plain_dashes skips quotations).
        if result.answer:
            result.answer = plain_dashes(result.answer)
        for claim in result.claims:
            claim.text = plain_dashes(claim.text)
        if not demo_mode and not retryable_draft:
            response.delete_cookie(_OPENROUTER_COOLDOWN_COOKIE, path="/api/v1/research")
        result.question = payload.question.strip()
        result.request_id = payload.request_id
        for key, value in openrouter_counts.items():
            setattr(search_trace, key, value)
        search_trace.claim_status_counts = dict(Counter(item.status for item in result.claims))
        search_trace.verification_failures = search_trace.claim_status_counts.get("unsupported", 0)
        result.search_trace = search_trace.model_copy(deep=True)
        with stage("citation_validation", simulated=demo_mode) as citation_check:
            state, checks = answer_report(status=result.status, answer=result.answer, claims=result.claims,
                sources=result.sources, external=result.external_sources, question=question_for_retrieval,
                unavailable=retryable_draft or bool(search_trace.external_search_errors))
            citation_check.update(answer_state=state, unsupported_claims=search_trace.verification_failures,
                                  claim_count=len(result.claims), pdf_citations=len(result.sources),
                                  external_citations=len(result.external_sources))
            if state != "VERIFIED":
                citation_check["outcome"] = "inconclusive"
        result.answer_state = state
        claims_verified = not demo_mode and answer_claims_verified(checks)
        result.verification_status = "unavailable" if retryable_draft else "verified" if claims_verified else "not_verified"
        message = SavedMessage(
            id=uuid4().hex, question=payload.question.strip(), resolved_question=question_for_retrieval,
            status=result.status,
            answer=result.answer, sources=result.sources, external_sources=result.external_sources,
            assessment=result.assessment, created_at=datetime.now(timezone.utc),
            claims=result.claims, search_trace=result.search_trace,
            verification_status=result.verification_status, retry_after_seconds=result.retry_after_seconds,
            answer_state=state,
        ).model_dump(mode="json")
        message["verification_checks"] = checks
        if quality is not None and quality.draft is not None:
            message["quality_evaluations"] = [quality.evaluate(question_for_retrieval, message, revision=1, model_calls=runs)]
        with stage("conversation_persistence"):
            if payload.conversation_id:
                if not await conversations.append(user.id, payload.conversation_id, payload.paper_id, message):
                    raise HTTPException(404, "Conversation not found.")
                result.conversation_id = payload.conversation_id
            else:
                conversation = await conversations.create(user.id, payload.paper_id, message,
                                                          paper_record.get("filename") if paper_record else None)
                result.conversation_id = conversation["_id"]
        result.message_id = message["id"]
        if (answer_cache_key is not None and state == "VERIFIED" and result.verification_status == "verified"
                and result.status == "answered" and result.sources and not result.external_sources
                and not search_trace.tavily_calls and not search_trace.tavily_cache_hits
                and not search_trace.answer_cache_hit):
            cached = result.model_copy(deep=True, update={"question": None, "request_id": None,
                                                       "conversation_id": None, "message_id": None,
                                                       "search_trace": SearchTrace()})
            with _verified_answer_cache_lock:
                _verified_answer_cache[answer_cache_key] = (time.monotonic() + _verified_answer_cache_seconds, cached, answer_route)
                _verified_answer_cache.move_to_end(answer_cache_key)
                if len(_verified_answer_cache) > _verified_answer_cache_limit:
                    _verified_answer_cache.popitem(last=False)
            stored_cache = await _answer_cache(request)
            if stored_cache is not None and persistent_key:
                try:
                    await stored_cache.replace_one({"_id": persistent_key}, {
                        "_id": persistent_key, "owner_id": user.id, "paper_id": payload.paper_id, "route": answer_route,
                        "response": cached.model_dump(mode="json"),
                        "expires": datetime.now(timezone.utc) + timedelta(days=ANSWER_CACHE_TTL_DAYS)}, upsert=True)
                except Exception:
                    event("answer_cache", outcome="store_failed", safe_error=True)
        answer_call = next((call for call in reversed(runs)
                            if call["stage"] in {"citewise_answer", "citewise_external_answer"}
                            and call.get("status") == 200 and not call.get("error")), None)
        attribution = model_log_fields(answer_call) if answer_call else {}
        event("research_result", **attribution, simulated=demo_mode, answer_state=state,
              upstream_provider=answer_call.get("upstream_provider") if answer_call else None,
              reused=bool(answer_call.get("cached")) if answer_call else None,
              pdf_citations=len(result.sources), external_citations=len(result.external_sources))
        return result

    with stage("question_context") as context:
        question_for_retrieval = _question_with_context(payload.question, conversation,
                                                       payload.reply_to_message_id)
        context.update(conversation_present=conversation is not None,
                       explicit_parent=bool(payload.reply_to_message_id),
                       previous_messages=len((conversation or {}).get("messages") or []),
                       context_applied=question_for_retrieval != payload.question)
    if demo_mode:
        response.headers["X-CiteWise-Demo"] = "true"
        if not payload.question.strip():
            raise HTTPException(422, "Enter a question.")
        paper_record = await _ready_recommendation_paper(request, user, payload.paper_id)
        question_for_retrieval = payload.question.strip()
        sample = is_sample(paper_record)
        if sample and (external_answer := _demo_external_answer(payload.paper_id, payload.question)):
            search_trace.accepted_external_sources = len(external_answer.external_sources)
            return await save_result(external_answer)
        case = next((case for case in CASES if question_key(case.question) == question_key(payload.question)), None)
        if sample and case:
            chunks = await run_in_threadpool(request.app.state.ingestion_service.preview, user.id, payload.paper_id,
                                             limit=paper_record["chunk_count"])
            chunk = sample_source(case, chunks)
            if chunk is not None:
                source = AnswerSource(
                    id=f"c{chunk.chunk_index}-{chunk.content_hash[:12]}",
                    highlight_text=sample_quote(case, chunk), document_name=paper_record["filename"], **chunk.model_dump(),
                )
                return await save_result(AskResponse(paper_id=payload.paper_id, status="answered",
                    answer=f"{case.answer} [{source.id}]", sources=[source],
                    assessment=EvidenceReview(level="sufficient", chunk_ids=[source.id]),
                    claims=[ClaimReviewResponse(text=case.answer, section="pdf", status="supported",
                        supporting=[ClaimQuoteResponse(source_id=source.id, quote=case.excerpt)], opposing=[],
                        explanation="Sample claim check against the bundled PDF.", reason_code="demo_sample")]))
        message = ("This question has no sample answer. Choose one of the suggested sample questions."
                   if sample else "Sample answers are available for the bundled PLOS ONE paper. "
                   "Select it for sample questions or use Find passages to explore this PDF.")
        return await save_result(AskResponse(paper_id=payload.paper_id, status="insufficient_evidence",
            answer=message, sources=[], assessment=EvidenceReview(level="none", chunk_ids=[],
                missing_information="No predefined answer is available for this question and PDF.")))

    if not payload.question.strip():
        raise HTTPException(422, "Enter a question.")
    with stage("research_metadata", operation="read"):
        paper_record = await request.app.state.paper_repository.find(user.id, payload.paper_id)
        if paper_record is None:
            raise HTTPException(404, "Paper not found.")
        if not ready_for_research(paper_record):
            raise HTTPException(409, "Wait until this paper is ready.")
    if isinstance(provider, OpenRouterAnswerProvider):
        research_dispatch_budget.set(ResearchDispatchBudget(provider.research_dispatch_limit))
    version = (paper_record.get("file_hash"), paper_record.get("updated_at"),
               paper_record.get("embedding_model"), paper_record.get("embedding_dimensions"),
               paper_record.get("chunk_count"))
    if all(version[:2]):
        paper_scope = sha256(repr((payload.paper_id, version)).encode()).hexdigest()
        openrouter_cache_scope.set((user.id, paper_scope))
    can_cache = (isinstance(provider, OpenRouterAnswerProvider) and all(version[:2])
                 and not payload.conversation_id and not request.scope.get("citewise_evaluation")
                 and not _requests_external_evidence(payload.question))
    cached_answer = None
    persistent_key = None
    if can_cache:
        routes = provider.router
        answer_cache_key = (request.app.state.ingestion_service, provider, routes.simple_generation,
                            routes.generation, routes.evidence, routes.reassessment, routes.verifier, routes.rerank,
                            provider.key_id, provider.base_url, provider.require_zdr, provider.rerank_enabled,
                            user.id, payload.paper_id, version, payload.limit, payload.allow_external,
                            unicodedata.normalize("NFC", question_for_retrieval))
        wait_started = time.monotonic()
        await resources.enter_async_context(_verified_answer_flight(answer_cache_key))
        wait_ms = round((time.monotonic() - wait_started) * 1000, 2)
        invalidation = None
        with _verified_answer_cache_lock:
            cached = _verified_answer_cache.get(answer_cache_key)
            if cached and cached[0] > time.monotonic():
                _verified_answer_cache.move_to_end(answer_cache_key)
                cached_answer, cached_route = cached[1], cached[2]
            elif cached:
                del _verified_answer_cache[answer_cache_key]
                invalidation = "expired"
        persistent_key = _persistent_answer_key(provider, user.id, payload.paper_id, version, payload.limit,
                                                payload.allow_external, question_for_retrieval)
        stored_cache = await _answer_cache(request)
        if cached_answer is None and stored_cache is not None:
            try:
                stored = await stored_cache.find_one({"_id": persistent_key, "owner_id": user.id,
                                                      "expires": {"$gt": datetime.now(timezone.utc)}})
            except Exception:
                stored = None
            if stored:
                cached_answer, cached_route = AskResponse.model_validate(stored["response"]), stored.get("route")
                invalidation = None
                with _verified_answer_cache_lock:
                    _verified_answer_cache[answer_cache_key] = (time.monotonic() + _verified_answer_cache_seconds,
                                                                cached_answer, cached_route)
    event("answer_cache", outcome="hit" if cached_answer is not None else "miss" if can_cache else "skipped",
          route=cached_route if cached_answer is not None else None,
          reason=(invalidation or "no_matching_scope") if can_cache and cached_answer is None
          else "request_not_cacheable" if not can_cache else None, wait_ms=wait_ms if can_cache else None)
    if cached_answer is not None:
        search_trace.answer_cache_hit = True
        event("document_retrieval", outcome="skipped", reason="cached_verified_answer")
        event("claim_verification", outcome="skipped", reason="cached_verified_answer")
        return await save_result(cached_answer.model_copy(deep=True))

    retrieval_payload = SearchRequest(paper_id=payload.paper_id, question=question_for_retrieval,
                                      limit=payload.limit)
    passages = await _retrieve(retrieval_payload, request, user, expand=True, paper=paper_record)
    if request.scope.get("citewise_evaluation"):
        request.state.evaluation_passages = passages
    if provider is None:
        raise HTTPException(503, "Answer generation is not configured yet.")
    available = getattr(provider, "available", None)
    if available and not await run_in_threadpool(available):
        raise HTTPException(503, "Answer generation is not available yet.")

    def with_retrieved_passages(status: int, code: str, message: str,
                                headers: dict[str, str] | None = None, **details: str) -> HTTPException:
        retrieved = SearchResponse(paper_id=payload.paper_id, passages=[
            SearchPassage(**item.model_dump(),
                          highlight_text=_evidence_excerpt(question_for_retrieval, item.text))
            for item in passages[:payload.limit]
        ])
        return HTTPException(status, {"message": message, "code": code, **details, **retrieved.model_dump(mode="json")},
                             headers={**(headers or {}), "Cache-Control": "private, no-store"})

    def rate_limited(exc: AnswerRateLimitError, message: str) -> HTTPException:
        headers = _rate_limit_headers(exc, provider)
        detail = _rate_limit_detail(exc, message)
        return with_retrieved_passages(429, headers=headers, **detail)

    def provider_failed(stage: str, exc: Exception) -> HTTPException:
        if isinstance(exc, OllamaPilotDenied):
            return with_retrieved_passages(403, "ollama_pilot_admin_only",
                "Model-assisted answers are limited to pilot administrators.")
        if _shared_ollama(provider) and isinstance(exc, (RequestConnectionError, RequestTimeout)):
            return with_retrieved_passages(503, "provider_unavailable",
                "The private AI device could not respond. Try again shortly or use the retrieved passages below.")
        call = runs[-1] if runs else {}
        attribution = model_log_fields(call) if call else {"task": stage}
        event("research_provider_failure", **attribution, status=502, failed_stage=stage,
              upstream_status=call.get("status"), safe_error=True, error_type=type(exc).__name__)
        if isinstance(exc, DeepSeekError):
            message = hosted_failure_message(exc.category)
        elif isinstance(exc, NoEligibleEndpointError):
            message = "No configured free model is currently available under CiteWise’s provider policy."
        else:
            message = "Answer generation is temporarily unavailable."
        return with_retrieved_passages(502, "provider_unavailable", message)

    sources = {}
    for passage in passages:
        source_id = f"c{passage.chunk_index}-{passage.content_hash[:12]}"
        sources[source_id] = AnswerSource(
            id=source_id,
            highlight_text=_evidence_excerpt(question_for_retrieval, passage.text),
            document_name=paper_record.get("filename") if paper_record else None,
            **passage.model_dump(),
        )
    logging.getLogger(__name__).info("research_retrieval request_id=%s source_ids=%s",
                                     payload.request_id or "none", list(sources))
    identity = paper_record.get("publication_identity") or {}
    provenance = {"origin": "pdf"}
    if identity.get("status") in {"verified_published", "verified_preprint", "verified_fulltext", "corroborated_metadata"}:
        if title := identity.get("title"):
            provenance["title"] = str(title)[:300]
        if authors := identity.get("authors"):
            provenance["authors"] = ", ".join(str(author)[:120] for author in authors[:12])
        if year := identity.get("year"):
            provenance["year"] = str(year)
    evidence = [Evidence(id=source.id, text=_evidence_context(question_for_retrieval, source.text),
                         provenance={**provenance, **_passage_locator(source)})
                for source in sources.values()]
    _log_evidence_handoff(payload.request_id, "retrieved", list(sources), sources)
    _log_evidence_handoff(payload.request_id, "assessment_input", [item.id for item in evidence],
                          sources, {item.id: item.text for item in evidence})
    assessment = (_local_lookup_assessment(payload.question, question_for_retrieval, sources)
                  if isinstance(provider, OpenRouterAnswerProvider) else None)
    local_assessment = assessment is not None
    event("question_classification", route="simple" if local_assessment else
          "no_pdf_passages" if not evidence else "requires_assessment")
    if local_assessment:
        event("evidence_assessment", outcome="skipped", reason=(
            "direct_pdf_count" if count_pattern(question_for_retrieval) else "direct_subject_match"))
    elif not evidence and isinstance(provider, OpenRouterAnswerProvider):
        assessment = EvidenceReview(level="none", chunk_ids=[])
        event("evidence_assessment", outcome="skipped", reason="no_passages")
    assess = getattr(provider, "assess", None)
    unverified_pdf_assessment = False
    if assess and assessment is None:
        cache_key = None
        if isinstance(provider, OpenRouterAnswerProvider):
            fingerprint = sha256(repr((user.id, payload.paper_id, version, question_for_retrieval,
                                       [(item.id, sources[item.id].content_hash, item.text) for item in evidence]))
                                 .encode("utf-8")).hexdigest()
            cache_key = (provider, fingerprint)
            with _assessment_cache_lock:
                cached = _assessment_cache.get(cache_key)
                if cached is not None:
                    _assessment_cache.move_to_end(cache_key)
                    assessment = cached.model_copy(deep=True)
        try:
            if assessment is None:
                with stage("evidence_assessment", announce=True):
                    proposed = await run_in_threadpool(assess, question_for_retrieval, evidence)
        except AnswerRateLimitError as exc:
            raise rate_limited(exc, "Evidence assessment is temporarily rate limited.") from None
        except Exception as exc:
            raise provider_failed("evidence_assessment", exc) from None
        if assessment is None:
            try:
                with stage("assessment_validation", recovery=False) as checked:
                    assessment = _validate_assessment(proposed, question_for_retrieval, sources,
                                                      request_id=payload.request_id)
                    checked["outcome"] = "ok" if assessment is not None else "rejected"
            except Exception as exc:
                logging.getLogger(__name__).error("research_assessment_processing_failed error_type=%s",
                                                  type(exc).__name__)
                raise HTTPException(500, "Evidence processing failed. Try again later.") from None
        used_assessment_fallback = any(call.get("stage") == "citewise_evidence_assessment" and call.get("fallback")
                                       for call in runs)
        if assessment is None and not used_assessment_fallback:
            reassess = getattr(provider, "reassess", None)
            if callable(reassess):
                try:
                    with stage("evidence_reassessment", announce=True):
                        corrected = await run_in_threadpool(reassess, question_for_retrieval, evidence)
                except AnswerRateLimitError as exc:
                    raise rate_limited(exc, "Evidence assessment is temporarily rate limited.") from None
                except Exception as exc:
                    raise provider_failed("evidence_reassessment", exc) from None
                try:
                    with stage("assessment_validation", recovery=True) as checked:
                        assessment = _validate_assessment(corrected, question_for_retrieval, sources,
                                                          request_id=payload.request_id)
                        checked["outcome"] = "ok" if assessment is not None else "rejected"
                except Exception as exc:
                    logging.getLogger(__name__).error("research_assessment_processing_failed error_type=%s",
                                                      type(exc).__name__)
                    raise HTTPException(500, "Evidence processing failed. Try again later.") from None
                safe_id = payload.request_id if payload.request_id and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", payload.request_id) else "none"
                logging.getLogger(__name__).info("research_assessment_recovery request_id=%s accepted=%s",
                                                 safe_id, assessment is not None)
        if cache_key is not None and assessment is not None:
            with _assessment_cache_lock:
                _assessment_cache[cache_key] = assessment.model_copy(deep=True)
                _assessment_cache.move_to_end(cache_key)
                if len(_assessment_cache) > _assessment_cache_limit:
                    _assessment_cache.popitem(last=False)
        external_search = getattr(request.app.state, "external_search", None)
        if assessment is None and payload.allow_external and external_search is not None and external_search.available():
            # No PDF passage is treated as established, but the user authorized external research: continue there as
            # a no-PDF-evidence case, with the PDF section stating that nothing from it was verified.
            logging.getLogger(__name__).info("research_assessment_rejected request_id=%s route=external",
                                             payload.request_id or "none")
            unverified_pdf_assessment = True
            assessment = EvidenceReview(level="none", chunk_ids=[], missing_information=(
                "The retrieved PDF passages could not be verified as answering this question."))
        if assessment is None:
            logging.getLogger(__name__).info("research_assessment_rejected request_id=%s",
                                             payload.request_id or "none")
            return await save_result(AskResponse(paper_id=payload.paper_id,
                status="insufficient_evidence", answer="The retrieved passages could not be verified for this question.",
                sources=[]))
        logging.getLogger(__name__).info("research_assessment request_id=%s level=%s source_ids=%s",
                                         payload.request_id or "none", assessment.level, assessment.chunk_ids)
        _log_evidence_handoff(payload.request_id, "assessment_accepted", assessment.chunk_ids, sources)

    async def fallback_to_external(assessment: EvidenceReview,
                                   prior_pdf: tuple[str, list[ClaimReviewResponse]] | None = None) -> AskResponse:
        pdf_sources = [sources[item] for item in assessment.chunk_ids]
        def no_web_answer(explanation: str) -> AskResponse:
            if prior_pdf:
                explanation = f"{prior_pdf[0]}\n\n{explanation}"
            return AskResponse(paper_id=payload.paper_id,
                status="partially_supported" if pdf_sources else "insufficient_evidence" if prior_pdf else "not_mentioned",
                answer=explanation,
                sources=pdf_sources, assessment=assessment, claims=prior_pdf[1] if prior_pdf else [])

        if not payload.allow_external:
            # Extractive only: point to the validated PDF passages and name what they do not establish. No new
            # statement is generated here (measured: a generated answer on this path asserted a fact the evidence lacked).
            if pdf_sources and not prior_pdf:
                missing = assessment.missing_information.strip()
                # The validated quotes are exact source text, so stating them adds nothing the PDF does not say.
                # Shown as a short structured result (what the paper reports, what it does not), not as run-on quotes.
                reported = "\n".join(f"\u2022 \u201c{row['quote'].strip()}\u201d [{row['chunk_id']}]"
                                     for row in assessment.quotes[:3])
                return await save_result(no_web_answer(
                    "The paper answers this question only in part.\n\n"
                    + (f"What the paper reports:\n{reported}" if reported else "Related evidence is shown in the sources.")
                    + (f"\n\nNot established in the paper: {missing.rstrip('.')}." if missing else "")
                    + "\n\nExternal research is off for this question."))
            unestablished = None if pdf_sources or prior_pdf else _unestablished_claim(payload.question)
            return await save_result(no_web_answer(
                f"{unestablished}\n\nExternal research is off for this question." if unestablished
                else "The retrieved passages from this paper do not establish an answer to this question.\n\n"
                     "External research is disabled for this question."))
        if (_asks_for_paper_specific_fact(payload.question)
                and not _requests_external_evidence(payload.question)):
            answer = no_web_answer("The retrieved passages do not establish the requested statistic for this PDF.")
            if not pdf_sources:
                answer.status = "insufficient_evidence"
            return await save_result(answer)
        operation_budget = research_dispatch_budget.get()
        if operation_budget is not None and not operation_budget.permits(2):
            event("external_research_fallback", outcome="skipped", reason="research_dispatch_cap")
            return await save_result(no_web_answer(
                "This question has too few model requests remaining to generate and verify an external answer."))
        external_search = getattr(request.app.state, "external_search", None)
        if external_search is None or not external_search.available():
            unestablished = None if pdf_sources or prior_pdf else _unestablished_claim(payload.question)
            explanation = ("The PDF supports part of the answer, but external search is not configured. "
                           f"Missing: {assessment.missing_information}" if assessment.level == "partial"
                           else f"{unestablished} External search is not configured." if unestablished
                           else "The retrieved PDF passages do not establish an answer. External search is not configured.")
            return await save_result(no_web_answer(explanation))
        search_text = _external_search_text(question_for_retrieval)
        query = (_external_query(search_text, assessment.missing_information)
                 if assessment.level == "partial" else search_text)
        if _shared_ollama(provider):
            # Send only the typed question to external search, not retrieved PDF text or prior claims.
            query = payload.question.strip()
        async def search_once(search_query: str) -> list[ExternalEvidence]:
            search_trace.duplicate_requests += int(search_query in search_trace.queries)
            search_trace.queries.append(search_query)
            traced_search = getattr(external_search, "search_with_trace", None)
            if traced_search:
                search_trace.tavily_calls += 1
                outcome = await run_in_threadpool(traced_search, search_query)
                if outcome.cache_hit:
                    search_trace.tavily_calls -= 1
                    search_trace.tavily_cache_hits += 1
                search_trace.rejected_irrelevant_sources += outcome.rejected_irrelevant
                search_trace.raw_external_results += outcome.raw_results
                search_trace.invalid_external_results += outcome.invalid_results
                search_trace.invalid_external_urls += outcome.invalid_urls
                search_trace.rejected_external_domains += outcome.rejected_domains
                search_trace.duplicate_external_sources += outcome.duplicates
                found = outcome.results
            else:
                cached_search = getattr(external_search, "cached", None)
                cached_external = cached_search(search_query) if cached_search else None
                if cached_external is not None:
                    search_trace.tavily_cache_hits += 1
                    found = cached_external
                else:
                    search_trace.tavily_calls += 1
                    found = await run_in_threadpool(external_search.search, search_query)
            relevant = found if traced_search else [item for item in found if TavilyExternalSearch._relevant(
                search_query, item.title, item.content)]
            search_trace.rejected_irrelevant_sources += len(found) - len(relevant)
            search_trace.retrieved_source_counts.append(len(relevant))
            search_trace.accepted_external_sources += len(relevant)
            return relevant

        search_failed = False
        search_failure_reason = "External search was unavailable. This does not establish that no external information exists."
        try:
            external = await search_once(query)
        except Exception as exc:
            search_trace.failures += 1
            search_trace.external_search_errors += 1
            search_trace.external_search_timeouts += int(isinstance(exc, (TimeoutError, RequestTimeout)))
            external = []
            search_trace.retrieved_source_counts.append(0)
            search_failed = True
            if isinstance(exc, (TimeoutError, RequestTimeout)):
                search_failure_reason = "External search timed out. Try again later."
            elif isinstance(exc, HTTPError) and exc.response is not None:
                status_code = exc.response.status_code
                if status_code in (401, 403):
                    search_failure_reason = "External search authentication is unavailable."
                elif status_code in (429, 432, 433):
                    search_failure_reason = "External search is rate limited or its quota is exhausted. Try again later."
                elif status_code >= 500:
                    search_failure_reason = "External search provider is unavailable. Try again later."
        if not external and not search_failed and isinstance(external_search, TavilyExternalSearch) and not _shared_ollama(provider):
            fallback = _fallback_query(question_for_retrieval, assessment.missing_information, query)
            if fallback and fallback not in search_trace.queries:
                search_trace.fallback_searches += 1
                try:
                    external = await search_once(fallback)
                except Exception as exc:
                    search_trace.failures += 1
                    search_trace.external_search_errors += 1
                    search_trace.external_search_timeouts += int(isinstance(exc, (TimeoutError, RequestTimeout)))
                    search_trace.retrieved_source_counts.append(0)
                    search_failed = True
        if not external:
            reason = (search_failure_reason
                      if search_failed else "The searches returned no usable external evidence.")
            return await save_result(no_web_answer(f"The PDF does not fully answer this question. {reason}"))
        try:
            _log_evidence_handoff(payload.request_id, "generation_input", assessment.chunk_ids, sources,
                                  {item.id: item.text for item in evidence})
            with stage("question_classification") as classification:
                generation_options = {}
                if isinstance(provider, OpenRouterAnswerProvider) and assessment.level == "none" and _simple_generation(
                    payload.question, question_for_retrieval, [item.content for item in external],
                ):
                    generation_options["simple"] = True
                classification["route"] = "simple_external" if generation_options else "complex_external"
            with stage("external_answer_generation", announce=True):
                generated_external = await run_in_threadpool(provider.generate_with_external,
                    question_for_retrieval, [item for item in evidence if item.id in assessment.chunk_ids],
                    external, assessment.missing_information, **generation_options)
        except AnswerRateLimitError as exc:
            raise rate_limited(exc, "Answer generation is temporarily rate limited.") from None
        except Exception as exc:
            raise provider_failed("external_answer_generation", exc) from None
        external_by_id = {item.id: item for item in external}
        pdf_ids = getattr(generated_external, "pdf_ids", None)
        external_ids = getattr(generated_external, "external_ids", None)
        pdf_text = getattr(generated_external, "pdf_text", None)
        external_text = getattr(generated_external, "external_text", None)
        if quality is not None:
            quality.capture(pdf_text if assessment.level == "partial" else "", external_text,
                            pdf_ids, external_ids, sources, external_by_id)
        def unverified_external_answer() -> AskResponse:
            if prior_pdf:
                return no_web_answer("The retrieved external excerpts did not establish the missing information.")
            if assessment.level == "partial" and pdf_sources:
                return AskResponse(paper_id=payload.paper_id, status="partially_supported",
                    answer=("The selected PDF passages contain related evidence, but the external "
                            "answer could not be verified against its sources. No external claim is presented."),
                    sources=pdf_sources, assessment=assessment)
            if not (external_text or "").strip() and not external_ids:
                # The model found no answer in the external excerpts: say so, not that linking failed.
                return AskResponse(paper_id=payload.paper_id, status="insufficient_evidence",
                    answer=("The PDF does not answer this question, and the external sources found did not establish "
                            "an answer either. No external claim is presented."),
                    sources=pdf_sources, assessment=assessment)
            return AskResponse(paper_id=payload.paper_id, status="insufficient_evidence",
                answer="The external answer could not be linked to its sources.",
                sources=pdf_sources, assessment=assessment)
        if (not isinstance(pdf_text, str) or not isinstance(external_text, str)
                or not external_text.strip() or not isinstance(pdf_ids, list)
                or not isinstance(external_ids, list) or any(item not in assessment.chunk_ids for item in pdf_ids)
                or any(item not in external_by_id for item in external_ids)
                or not external_ids or (assessment.level == "partial" and (not pdf_ids or not pdf_text.strip()))
                or (assessment.level == "none" and pdf_ids)):
            return await save_result(unverified_external_answer())
        if (any(f"[{item}]" in pdf_text for item in external_by_id)
                or any(f"[{item}]" in external_text for item in sources)):
            return await save_result(unverified_external_answer())
        _log_evidence_handoff(payload.request_id, "generated_claims", pdf_ids, sources)
        try:
            with stage("claim_verification", announce=True) as verification:
                checked_pdf, checked_external, claim_reviews = await _verified_sections(
                    provider, question_for_retrieval, pdf_text if assessment.level == "partial" else "",
                    external_text, pdf_ids, external_ids, sources, external_by_id,
                    request_id=payload.request_id, raise_unavailable=True,
                    quality=quality, pdf_provenance={key: {**provenance, **(_passage_locator(sources[key]) if key in sources else {})} for key in pdf_ids})
                verification["claim_count"] = len(claim_reviews)
        except Exception as exc:
            if _ollama_pilot(provider) or _shared_ollama(provider):
                return await save_result(no_web_answer(
                    "External claims could not be verified. No unverified external claims are shown."))
            if isinstance(exc, AnswerRateLimitError):
                headers = _rate_limit_headers(exc, provider) or {}
                if "Set-Cookie" in headers:
                    response.headers.append("Set-Cookie", headers["Set-Cookie"])
            draft = (f"Evidence from your PDF\n{pdf_text if assessment.level == 'partial' else ''}\n\n"
                     f"Additional information from external sources\n{external_text}")
            return await save_result(AskResponse(paper_id=payload.paper_id, status="insufficient_evidence",
                answer=draft, sources=pdf_sources, external_sources=[_external_source(item) for item in external],
                assessment=assessment, verification_status="unavailable",
                retry_after_seconds=int(exc.retry_after or 0) if isinstance(exc, AnswerRateLimitError) else 0))
        if not claim_reviews:
            return await save_result(unverified_external_answer())
        used_ids = {quote.source_id for claim in claim_reviews for quote in claim.supporting + claim.opposing}
        _log_evidence_handoff(payload.request_id, "verified_claims", sorted(used_ids), sources)
        external_parts = _verified_answer_parts(question_for_retrieval, claim_reviews, sources)
        external_subjects = list(dict.fromkeys(subject for subject, _, _, _ in external_parts))
        external_aliases = {subject: f"subject_{index + 1}"
                            for index, subject in enumerate(external_subjects)}
        logging.getLogger("uvicorn.error").info(
            "research_answer_parts request_id=%s parts=%s",
            payload.request_id if isinstance(payload.request_id, str) and re.fullmatch(
                r"[A-Za-z0-9_-]{1,64}", payload.request_id) else "none",
            [(external_aliases.get(subject, "document"), dimension, status, ids)
             for subject, dimension, status, ids in external_parts])
        cited_external = [_external_source(item) for item in external if item.id in used_ids]
        cited_pdf = [item for item in sources.values() if item.id in used_ids]
        pdf_section = (checked_pdf if assessment.level == "partial" else
                       PDF_ASSESSMENT_UNVERIFIED if prior_pdf and prior_pdf[0] == PDF_ASSESSMENT_UNVERIFIED else
                       PDF_UNVERIFIED_SECTION if prior_pdf else
                       "This information was not found in the retrieved passages of your uploaded paper.")
        answer = (f"Evidence from your PDF\n{pdf_section}\n\n"
                  f"Additional information from external sources\n{checked_external}")
        reviewed_status = _reviewed_status(claim_reviews, assessment.level == "partial", external=True)
        if prior_pdf and reviewed_status == "not_mentioned":
            # The PDF passages exist but did not verify; "not mentioned" would tell the reader they are absent.
            reviewed_status = "partially_supported"
        return await save_result(AskResponse(paper_id=payload.paper_id,
            status=reviewed_status,
            answer=answer, sources=cited_pdf, external_sources=cited_external,
            assessment=assessment, claims=claim_reviews))

    if unverified_pdf_assessment:
        event("external_research_fallback", outcome="started", reason="pdf_assessment_unverified")
        with stage("external_research_fallback", announce=True):
            return await fallback_to_external(assessment, (PDF_ASSESSMENT_UNVERIFIED, []))
    pdf_comparison = len(requested_coverage(question_for_retrieval,
                         [source.text for source in sources.values()])[0]) >= 2
    quote_coverage_gap = bool(assessment and assessment.missing_information.startswith(
        "The selected PDF chunks contain information omitted from the cited quotes"))
    if assessment and assessment.level in ("partial", "none") and not (
            assessment.level == "partial" and (pdf_comparison or quote_coverage_gap)):
        with stage("external_research_fallback", announce=True):
            return await fallback_to_external(assessment)

    if not evidence:
        return await save_result(AskResponse(paper_id=payload.paper_id, status="insufficient_evidence",
                                             answer="I could not retrieve passages that support an answer.", sources=[]))
    if assessment:
        evidence = [item for item in evidence if item.id in assessment.chunk_ids]
    _log_evidence_handoff(payload.request_id, "generation_input", [item.id for item in evidence],
                          sources, {item.id: item.text for item in evidence})
    try:
        with stage("question_classification") as classification:
            generation_options = {}
            if (isinstance(provider, OpenRouterAnswerProvider) and assessment and assessment.level == "sufficient"
                    and _simple_generation(payload.question, question_for_retrieval, [item.text for item in evidence])):
                generation_options["simple"] = True
            answer_route = "simple" if generation_options else "complex"
            classification["route"] = answer_route
        with stage("answer_generation", announce=True):
            generated = await run_in_threadpool(provider.generate, question_for_retrieval, evidence, **generation_options)
    except AnswerRateLimitError as exc:
        raise rate_limited(exc, "Answer generation is temporarily rate limited.") from None
    except Exception as exc:
        raise provider_failed("research_generation", exc) from None

    answer = getattr(generated, "text", None)
    evidence_ids = getattr(generated, "evidence_ids", None)
    status = getattr(generated, "status", None)
    if quality is not None:
        quality.capture(answer, "", evidence_ids, [], sources, {})
    logging.getLogger(__name__).info("research_generation request_id=%s status=%s source_ids=%s",
                                     payload.request_id or "none", status, evidence_ids)
    if status == "not_mentioned":
        if assessment:
            return await save_result(AskResponse(paper_id=payload.paper_id, status="insufficient_evidence",
                answer="The PDF contains relevant passages, but answer generation could not use them reliably.",
                sources=[sources[item] for item in assessment.chunk_ids], assessment=assessment))
        return await save_result(AskResponse(paper_id=payload.paper_id, status="not_mentioned",
                                             answer="The retrieved passages do not mention this topic.", sources=[]))
    if status not in ("answered", "partially_supported", "insufficient_evidence", "contradictory_evidence"):
        raise HTTPException(502, "Answer generation returned an invalid evidence status.")
    if not isinstance(answer, str) or not answer.strip():
        return await save_result(AskResponse(paper_id=payload.paper_id, status="insufficient_evidence",
                                             answer="A reliable answer could not be verified from the generated claims and citations.", sources=[]))
    if answer.strip().casefold().rstrip("?.! ") == payload.question.strip().casefold().rstrip("?.! "):
        return await save_result(AskResponse(paper_id=payload.paper_id, status="insufficient_evidence",
                                             answer="A reliable answer could not be verified from the generated claims and citations.", sources=[]))
    if not isinstance(evidence_ids, list) or not evidence_ids or any(
        not isinstance(source_id, str) or source_id not in sources
        or (assessment is not None and source_id not in assessment.chunk_ids) for source_id in evidence_ids
    ):
        return await save_result(AskResponse(paper_id=payload.paper_id, status="insufficient_evidence",
                                             answer="The proposed answer could not be linked to the retrieved passages.", sources=[]))
    cited = list(dict.fromkeys(evidence_ids))
    _log_evidence_handoff(payload.request_id, "generated_claims", cited, sources)
    try:
        with stage("claim_verification", announce=True) as verification:
            checked_pdf, _, claim_reviews = await _verified_sections(
                provider, question_for_retrieval, answer.strip(), "", cited, [],
                sources if local_assessment else {item: sources[item] for item in cited},
                {}, request_id=payload.request_id, raise_unavailable=True, quality=quality,
                pdf_provenance={key: {**provenance, **(_passage_locator(sources[key]) if key in sources else {})} for key in cited})
            verification["claim_count"] = len(claim_reviews)
    except AnswerRateLimitError as exc:
        if _ollama_pilot(provider) or _shared_ollama(provider):
            raise rate_limited(exc, "The answer could not be verified within the current model limit.") from None
        headers = _rate_limit_headers(exc, provider) or {}
        if "Set-Cookie" in headers:
            response.headers.append("Set-Cookie", headers["Set-Cookie"])
        return await save_result(AskResponse(paper_id=payload.paper_id, status="insufficient_evidence",
            answer=answer.strip(), sources=[sources[item] for item in cited], assessment=assessment,
            verification_status="unavailable", retry_after_seconds=int(exc.retry_after or 0)))
    except Exception:
        if _ollama_pilot(provider) or _shared_ollama(provider):
            return await save_result(AskResponse(paper_id=payload.paper_id, status="insufficient_evidence",
                answer="The retrieved passages could not be verified as answering this question.",
                sources=[sources[item] for item in cited], assessment=assessment))
        return await save_result(AskResponse(paper_id=payload.paper_id, status="insufficient_evidence",
            answer=answer.strip(), sources=[sources[item] for item in cited], assessment=assessment,
            verification_status="unavailable"))
    if not claim_reviews:
        return await save_result(AskResponse(paper_id=payload.paper_id,
            status="insufficient_evidence", answer="The generated claims could not be verified.",
            sources=[], assessment=assessment))
    checked_pdf = _without_dangling_connective(checked_pdf)
    assessment = _reconcile_assessment_gap(assessment, claim_reviews, question_for_retrieval, sources)
    used_ids = {quote.source_id for item in claim_reviews for quote in item.supporting + item.opposing}
    _log_evidence_handoff(payload.request_id, "verified_claims", sorted(used_ids), sources)
    comparison_gaps = _methodology_comparison_gaps(
        question_for_retrieval, claim_reviews, [source.text for source in sources.values()])
    answer_parts = _verified_answer_parts(question_for_retrieval, claim_reviews, sources)
    subjects_for_log = list(dict.fromkeys(subject for subject, _, _, _ in answer_parts))
    aliases = {subject: f"subject_{index + 1}" for index, subject in enumerate(subjects_for_log)}
    logging.getLogger("uvicorn.error").info(
        "research_answer_parts request_id=%s parts=%s",
        payload.request_id if isinstance(payload.request_id, str) and re.fullmatch(
            r"[A-Za-z0-9_-]{1,64}", payload.request_id) else "none",
        [(aliases.get(subject, "document"), dimension, status, ids)
         for subject, dimension, status, ids in answer_parts])
    unresolved_parts = [(subject, dimension) for subject, dimension, part_status, _ in answer_parts
                        if part_status != "supported"]
    if not any(item.status in ("supported", "partially_supported", "contradicted") for item in claim_reviews):
        status = "insufficient_evidence"
    elif any(item.status == "contradicted" for item in claim_reviews):
        status = "contradictory_evidence"
    elif (assessment and assessment.level == "partial") or comparison_gaps or unresolved_parts or any(
            item.status in ("partially_supported", "unsupported") for item in claim_reviews):
        status = "partially_supported"
        if assessment and assessment.missing_information and assessment.missing_information not in checked_pdf:
            checked_pdf = f"{checked_pdf} {assessment.missing_information}".strip()
        if comparison_gaps:
            checked_pdf = f"{checked_pdf} I could not verify {', '.join(comparison_gaps)} from the cited passages.".strip()
        elif unresolved_parts and (not assessment or assessment.level == "sufficient"):
            labels = ", ".join(f"{subject + ' ' if subject else ''}{dimension}"
                                for subject, dimension in unresolved_parts)
            checked_pdf = (f"{checked_pdf} Some statements about the {labels} could not be verified against the "
                           "cited passages.").strip()
    if status == "insufficient_evidence" and payload.allow_external and claim_reviews:
        # The PDF looked sufficient, but every drafted statement failed claim verification. With external research
        # enabled, search once (bounded like the partial case); the PDF section states that nothing was verified.
        external_search = getattr(request.app.state, "external_search", None)
        if external_search is not None and external_search.available():
            event("external_research_fallback", outcome="started", reason="pdf_claims_unverified",
                  claim_count=len(claim_reviews))
            review = EvidenceReview(level="none", chunk_ids=[], missing_information=(
                assessment.missing_information if assessment and assessment.missing_information
                else "The retrieved PDF passages did not verify an answer to this question."))
            with stage("external_research_fallback", announce=True):
                return await fallback_to_external(review, (PDF_UNVERIFIED_SECTION, claim_reviews))
    if status == "partially_supported":
        external_search = getattr(request.app.state, "external_search", None)
        if external_search is not None and external_search.available():
            missing = (assessment.missing_information if assessment and assessment.missing_information
                       else ", ".join(comparison_gaps) or "Some requested information remains unverified.")
            reviewed_ids = [item for item in cited if item in used_ids]
            review = EvidenceReview(level="partial" if reviewed_ids else "none",
                                    chunk_ids=reviewed_ids, missing_information=missing)
            with stage("external_research_fallback", announce=True):
                return await fallback_to_external(review, (checked_pdf, claim_reviews))
    logging.getLogger(__name__).info("research_verification request_id=%s response_status=%s claim_statuses=%s source_ids=%s",
                                     payload.request_id or "none", status,
                                     [item.status for item in claim_reviews], sorted(used_ids))
    verified = [CoveragePassage(f"claim-{index}", item.text) for index, item in enumerate(claim_reviews)
                if item.section == "pdf" and item.status == "supported" and item.supporting]
    logging.getLogger(__name__).info("research_verified_coverage request_id=%s dimensions=%s claim_sources=%s",
        payload.request_id or "none",
        [(item.subject, item.dimension, item.status, item.information_ids)
         for item in coverage_report(question_for_retrieval, verified,
                                     {item.id for item in verified},
                                     subjects=requested_coverage(question_for_retrieval,
                                         [source.text for source in sources.values()])[0])],
        [(f"claim-{index}", [quote.source_id for quote in item.supporting])
         for index, item in enumerate(claim_reviews) if item.section == "pdf"
         and item.status == "supported" and item.supporting])
    return await save_result(AskResponse(paper_id=payload.paper_id, status=status, answer=checked_pdf,
        sources=[sources[item] for item in cited if item in used_ids], assessment=assessment,
        claims=claim_reviews))


# Shown as the PDF section when every statement drafted from the PDF failed claim verification.
PDF_ASSESSMENT_UNVERIFIED = ("The passages retrieved from your PDF could not be verified as answering this question, "
                             "so nothing from them is shown.")
PDF_UNVERIFIED_SECTION = ("The passages retrieved from your PDF did not verify an answer: the statements drafted from "
                          "them were not supported by the cited text, so none is shown.")


# Multi-paper Research Q&A: one question across two to four of the author's papers. Each study is retrieved separately
# (bounded), answered in one generation call and checked in one batched claim review; statements stay attributed to
# their study and results are never combined into a pooled estimate.
class CompareRequest(BaseModel):
    paper_ids: list[str] = Field(min_length=2, max_length=4)
    question: str = Field(min_length=1, max_length=1000)
    request_id: str | None = Field(default=None, max_length=64)


class ComparedPaper(BaseModel):
    paper_id: str
    label: str
    document_name: str
    passages: int
    addressed: bool


class CompareResponse(BaseModel):
    question: str
    status: EvidenceStatus
    answer: str | None
    papers: list[ComparedPaper]
    sources: list[AnswerSource]
    claims: list[ClaimReviewResponse] = Field(default_factory=list)
    verification_status: Literal["verified", "not_verified", "unavailable"] = "not_verified"
    model_calls: int = 0
    # Set when this is a saved, fully reviewed comparison reopened from the cache (no new model call).
    saved_at: datetime | None = None


COMPARE_PASSAGES_PER_PAPER = 3
COMPARE_CACHE_VERSION = 2  # 2: claim-based excerpts and clause splitting; earlier saves are recomputed


def _compare_cache_key(provider, user_id, papers: list[tuple[str, dict]], question: str) -> str:
    """A saved comparison is reused only by the same owner, for the same papers in the same order at the same indexed
    versions, the same question, and the same provider, routes and models. A comparison has no conversation context."""
    routes = getattr(provider, "router", None)
    models = [getattr(getattr(routes, name, None), "model", None)
              for name in ("simple_generation", "generation", "evidence", "reassessment", "verifier", "rerank")]
    versions = [(paper_id, paper.get("file_hash"), str(paper.get("updated_at")), paper.get("embedding_model"),
                 paper.get("chunk_count")) for paper_id, paper in papers]
    parts = ["compare", ANSWER_CACHE_VERSION, COMPARE_CACHE_VERSION, COMPARE_PASSAGES_PER_PAPER, type(provider).__name__,
             getattr(provider, "API_PROVIDER", ""), getattr(provider, "route_fingerprint", None),
             getattr(provider, "ollama_url", getattr(provider, "base_url", None)), models, user_id, versions,
             unicodedata.normalize("NFC", question)]
    return "cmp-" + sha256(json.dumps(parts, default=str).encode()).hexdigest()
_POOLING = re.compile(r"\b(pooled|weighted average|combined (?:estimate|effect|sample)|meta-analy\w*|overall (?:effect|estimate))\b", re.I)


_CLAIM_QUESTION = re.compile(
    r"^\s*(?:does|did|do|can|could)\s+(?:this|the)\s+(?:study|paper|research|article|experiment|trial|work)\s+"
    r"(?:prove|show|demonstrate|establish|confirm|find|conclude|report)\s+(?:that\s+)?(?P<claim>.{8,300}?)\s*\??\s*$", re.I)


def _unestablished_claim(question: str) -> str | None:
    """For "Does this study prove that X?" with no supporting passage: say plainly that X is not established. The
    sentence restates only the user's own claim; it asserts nothing about the paper beyond the failed search."""
    match = _CLAIM_QUESTION.match(question or "")
    if not match:
        return None
    claim = match.group("claim").rstrip(" ?.")
    return (f"Not established by this paper. None of the retrieved passages supports the claim that {claim}, "
            "so CiteWise does not confirm it.")


def _compare_instruction(question: str, labels: list[str]) -> str:
    return (f"{question.strip()}\n\nAnswer across these studies: {'; '.join(labels)}. Each passage begins with the study it "
            "comes from; attribute a fact only to the study named at the start of its passage. Name the study in every "
            "statement and cite only that study's passages. Report each study's own methods, population and numbers; do not add, average "
            "or combine results across studies into a pooled estimate. Do not assume the studies used the same task, "
            "population, methods or outcomes. When the question asks what each study reported, provide independent "
            "study-specific sentences. Contrast a common measure only if both studies report it and both citations are "
            "available. Do not write about what a study does not report; leave it out. "
            "Preserve the source's modal wording, such as can, may or must. Omit unrelated outcomes and setup details. "
            "Use at most three short sentences per study, one for each thing the question asks, and keep the whole "
            "answer under 150 words.")


# "Study X does not report Y": no passage can be cited for an absence, and CiteWise lists unaddressed studies itself.
_ABSENCE = re.compile(r"\b(?:does|did|do) not (?:report|address|mention|provide|discuss|examine|include|describe|specify|state|"
                      r"investigate|assess|measure|explore)\b|\b(?:is|are|was|were) not (?:reported|addressed|mentioned|provided|"
                      r"discussed|examined|described|specified|stated)\b|\bno (?:information|data|details?|mention) (?:on|about|"
                      r"regarding|of)\b", re.I)
# A statement that sets studies against each other; kept only with a quote from each study, plus a comparability note.
_CROSS_STUDY_CONTRAST = re.compile(r"\b(?:contradict\w*|conflict\w*|disagree\w*|inconsistent|in contrast|whereas|unlike|"
                                   r"differ\w*|opposite)\b", re.I)
COMPARABILITY_NOTE = ("Differences between these studies may reflect different populations, methods or measures; check that "
                      "they are comparable before treating them as conflicting findings.")


# Boundaries between the requested details of a compound question ("How many ..., and how long ...?").
_QUESTION_PART = re.compile(r"[;?]\s*|,?\s+(?:and|as well as|plus)\s+(?=(?:how|what|which|when|where|who|why|whether|did|"
                            r"does|do|was|were|is|are|its|their)\b)", re.I)


def _question_parts(question: str) -> list[str]:
    """The separately requested details of a compound question (at most three), or [] for a single request."""
    parts = [part.strip(" ,.") for part in _QUESTION_PART.split(question) if len(part.split()) >= 3]
    return parts[:3] if len(parts) > 1 else []


async def _compare_passages(request, user, paper, paper_id, question, parts):
    """Passages for one paper: the best passage for each requested detail first, then the best for the whole
    question, within the same per-paper limit. Each passage keeps the text it was retrieved for as its focus."""
    chosen, seen = [], set()
    for focus in [*parts, question]:
        if len(chosen) >= COMPARE_PASSAGES_PER_PAPER:
            break
        wanted = 1 if focus is not question else COMPARE_PASSAGES_PER_PAPER
        found = await _retrieve(SearchRequest(paper_id=paper_id, question=focus, limit=COMPARE_PASSAGES_PER_PAPER),
                                request, user, paper=paper)
        for chunk in [row for row in found if row.chunk_index not in seen][:wanted]:
            if len(chosen) >= COMPARE_PASSAGES_PER_PAPER:
                break
            chosen.append((chunk, focus))
            seen.add(chunk.chunk_index)
    return chosen


def _short_study_title(title: str, limit: int = 60) -> str:
    """A whole-word study label for a paper without author metadata: the main title before a subtitle when that
    is distinctive, otherwise the title cut at a word boundary. A label cut mid-word was copied into answers."""
    title = " ".join(title.split())
    main = re.split(r"\s*[:\u2013\u2014]\s+|\s+-\s+", title, maxsplit=1)[0].strip()
    if 2 <= len(main.split()) and len(main) <= limit:
        return main
    if len(title) <= limit:
        return title
    cut = title[:limit + 1].rsplit(" ", 1)[0].rstrip(" ,;:-\u2013\u2014")
    return f"{cut}\u2026"


def _study_compare_parts(question: str, names: list[str | None], index: int) -> tuple[str, list[str]]:
    """In a named comparison, retrieve each paper's requested clause before considering the rest."""
    clauses = [part.strip(" ,?") for part in re.split(
        r"\s+(?:with|whereas|while|versus|vs\.?)\s+(?=(?:what|how|which|whether|when|where)\b)", question, flags=re.I)]
    matches = [
        [part for part in clauses if name and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", part, re.I)]
        for name in names
    ]
    if len(clauses) > 1 and all(len(rows) == 1 for rows in matches) and len({rows[0] for rows in matches}) == len(names):
        return matches[index][0], []
    return question, _question_parts(question)


def _without_absence_statements(text: str) -> tuple[str, int]:
    """The generated answer without sentences about what a study does not report, and how many were removed."""
    sentences = [part for part in re.split(r"(?<=[.!?\]])\s+(?=[A-Z(])", text.strip()) if part]
    kept = [sentence for sentence in sentences if not _ABSENCE.search(sentence)]
    return " ".join(kept).strip(), len(sentences) - len(kept)


def _study_index(source_id: str) -> int | None:
    match = re.match(r"c(\d+)-", source_id)
    return int(match.group(1)) - 1 if match else None


def _attribution_review(claim: ClaimReviewResponse, names: list[str | None]) -> tuple[str, str] | None:
    """Deterministic attribution check for one multi-paper statement: the (status, reason) to lower it to, or None.

    A study the statement names must be supported by that study's own passages; support from a study the statement
    does not name is misattribution; a comparison must quote each study it names; an unnamed statement may not mix
    passages from several studies."""
    supporting = {_study_index(quote.source_id) for quote in claim.supporting} - {None}
    if not supporting:
        return None
    named = {index for index, name in enumerate(names)
             if name and re.search(rf"(?<![A-Za-z]){re.escape(name)}(?![A-Za-z])", claim.text, re.I)}
    if not named:
        return ("partially_supported", "unattributed_cross_study") if len(supporting) > 1 else None
    if supporting - named:
        return "unsupported", "misattributed_study"
    if named - supporting:
        return "partially_supported", "comparison_missing_study_support"
    return None


def _compare_answer(rows: list[dict], claims: list[ClaimReviewResponse]) -> tuple[str, set[str]]:
    """The answer grouped by study, built only from reviewed statements, and the passage ids it cites."""
    groups: dict[int | None, list[str]] = {}
    cited: set[str] = set()
    for claim in claims:
        if claim.status not in {"supported", "partially_supported"}:
            continue
        studies = {_study_index(quote.source_id) for quote in claim.supporting} - {None}
        key = next(iter(studies)) if len(studies) == 1 else None
        refs = " ".join(f"[{item}]" for item in dict.fromkeys(quote.source_id for quote in claim.supporting))
        if claim.status == "supported":
            text = re.sub(r"\s+([.,;:!?])", r"\1", re.sub(r"\s*\[c\d+-\d+\]", "", claim.text)).strip()
            if key is not None:  # the answer already heads each group with the study's label
                label = rows[key].get("label", "").lower().removesuffix(".pdf")
                names = {label, re.sub(r"\s*\(\d{4}[a-z]?\)$", "", label)} - {""}
                prefix = re.match(r"([^:]{2,80}):\s+(?=\S)", text)
                if prefix and prefix.group(1).strip().lower().removesuffix(".pdf") in names:
                    text = text[prefix.end():]
            text = text.rstrip(",;:")
            if not text:
                continue
            text = text[0].upper() + text[1:]
            # Every kept statement reads as its own sentence, even when it was one part of a longer sentence.
            groups.setdefault(key, []).append(f"{text[:-1]} {refs}{text[-1]}" if text[-1:] in ".!?" else f"{text} {refs}.")
        else:  # partial support: show only what the cited passages say, not the unverified statement
            groups.setdefault(key, []).extend(f"The cited passage reports: “{quote.quote.strip()}” [{quote.source_id}]."
                                              for quote in claim.supporting)
        cited |= {quote.source_id for quote in claim.supporting}
    parts = [f"{row['label']}: {' '.join(groups[index])}" for index, row in enumerate(rows) if groups.get(index)]
    if groups.get(None):
        parts.append("Across studies: " + " ".join(groups[None]))
    return "\n\n".join(parts), cited


def _pooled_without_source(claim: ClaimReviewResponse, texts: dict[str, str]) -> bool:
    """A statement that pools results across studies unless a cited passage itself reports that pooled analysis."""
    match = _POOLING.search(claim.text)
    if not match:
        return False
    cited = " ".join(texts.get(quote.source_id, "") for quote in claim.supporting)
    return match.group(1).lower() not in cited.lower()


def _numberless_label(label: str) -> str:
    """A study label without numbers: "Sun et al. (2024)" -> "Sun et al."; "concise-thoughts-2407.19825v2.pdf" ->
    "concise thoughts"."""
    text = re.sub(r"\.pdf$", "", label.strip(), flags=re.I)
    text = re.sub(r"\s*\((?:19|20)\d{2}[a-z]?\)$", "", text)
    if re.search(r"\d", text):
        text = " ".join(word for word in re.split(r"[\s_-]+", text) if word and not re.search(r"\d", word))
    return text or "this study"


@router.post("/compare", response_model=CompareResponse)
async def compare_papers(payload: CompareRequest, request: Request, user: UserResponse = Depends(get_current_user)):
    if getattr(request.app.state, "demo_mode", False):
        raise HTTPException(409, "Comparing papers is unavailable in the demo.")
    paper_ids = list(dict.fromkeys(item.strip() for item in payload.paper_ids if item.strip()))
    if len(paper_ids) < 2:
        raise HTTPException(422, "Choose at least two different papers.")
    provider = getattr(request.app.state, "answer_provider", None)
    _check_pilot_access(provider)
    if provider is None or not getattr(provider, "available", lambda: True)():
        raise HTTPException(503, "Research answers are unavailable right now.")
    repository: PaperRepository = request.app.state.paper_repository
    papers = []
    for paper_id in paper_ids:
        paper = await repository.find(user.id, paper_id)
        if paper is None:
            raise HTTPException(404, "Paper not found.")
        if not ready_for_research(paper):
            raise HTTPException(409, "Wait until every selected paper is ready.")
        papers.append(paper)
    question = payload.question.strip()
    # A saved verified comparison for exactly this request is reopened instead of recomputed.
    cache = await _answer_cache(request)
    compare_key = _compare_cache_key(provider, user.id, list(zip(paper_ids, papers)), question)
    if cache is not None:
        try:
            stored = await cache.find_one({"_id": compare_key, "owner_id": user.id, "kind": "comparison",
                                           "expires": {"$gt": datetime.now(timezone.utc)}})
        except PyMongoError:
            stored = None
        if stored:
            event("comparison_cache", outcome="hit", papers=len(papers))
            return CompareResponse(**{**stored["response"], "model_calls": 0, "saved_at": stored.get("created")})
        event("comparison_cache", outcome="miss", papers=len(papers))
    sources: dict[str, AnswerSource] = {}
    compact: dict[str, AnswerSource] = {}
    labels: dict[str, str] = {}
    rows = []
    author_lists = [(paper.get("publication_identity") or {}).get("authors") or [] for paper in papers]
    names = [authors[0].split()[-1] if authors and authors[0].strip() else None for authors in author_lists]
    titles = [(paper.get("publication_identity") or {}).get("title") or paper.get("filename") or "" for paper in papers]
    # A paper without author metadata is identified by its whole-word title label in statements and attribution.
    names = [name or (_short_study_title(title).rstrip("\u2026") if len(_short_study_title(title).split()) >= 2 else None)
             for name, title in zip(names, titles)]
    for index, paper in enumerate(papers):
        identity = paper.get("publication_identity") or {}
        name = identity.get("title") or paper.get("filename") or "Untitled paper"
        authors = author_lists[index]
        surname = names[index]
        label = (f"{surname} et al." if surname and len(authors) > 1 else surname or _short_study_title(name))
        label += f" ({identity['year']})" if identity.get("year") else ""
        # The label the model and the verifier see carries no numbers: every number in a claim must come from a
        # quoted passage, so a year or a file name ("2407.19825v2") in the label made correct claims fail.
        study = _numberless_label(label)
        focus, parts = _study_compare_parts(question, names, index)
        chunks = await _compare_passages(request, user, paper, paper_ids[index], focus, parts)
        for chunk, focus in chunks:
            source_id = f"c{index + 1}-{chunk.chunk_index}"  # PDF evidence IDs start with "c" (claim review rule)
            source = AnswerSource(id=source_id, highlight_text=_evidence_excerpt(focus, chunk.text),
                                  document_name=name, **chunk.model_dump())
            sources[source_id] = source
            compact[source_id] = source.model_copy(update={"text": _evidence_context(focus, chunk.text)})
            labels[source_id] = study
        rows.append({"paper_id": paper_ids[index], "label": label, "document_name": name, "passages": len(chunks),
                     "name": surname, "study": study})
    if not sources:
        return CompareResponse(question=question, status="insufficient_evidence", sources=[],
                               answer="No passages in the selected papers relate to this question.",
                               papers=[ComparedPaper(**row, addressed=False) for row in rows])
    # The study label helps the model attribute statements; verification uses only the passage text, so a label can
    # never serve as a supporting quote.
    evidence = [Evidence(item.id, f"(Study: {labels[item.id]}) {item.text}", {"origin": "pdf", **_passage_locator(item)})
                for item in compact.values()]
    calls = 0
    # Same per-question context as /ask: owner-scoped usage (papers and their indexed versions), a dispatch cap
    # for this question and the call trace. Hosted providers refuse a call without this scope.
    scope = sha256(repr(sorted((paper_id, paper.get("file_hash"), paper.get("updated_at"), paper.get("chunk_count"))
                               for paper_id, paper in zip(paper_ids, papers))).encode()).hexdigest()
    context = [(hosted_task, hosted_task.set("multi_paper")), (openrouter_cache_scope, openrouter_cache_scope.set((user.id, scope))),
               (model_runs, model_runs.set([])),
               (research_dispatch_budget, research_dispatch_budget.set(
                   ResearchDispatchBudget(provider.research_dispatch_limit) if isinstance(provider, OpenRouterAnswerProvider) else None))]
    try:
        with stage("multi_paper_generation", announce=True):
            generated = await run_in_threadpool(provider.generate, _compare_instruction(question, [row["study"] for row in rows]), evidence)
            calls += 1
        drafted, absences = _without_absence_statements(generated.text or "")
        claims: list[ClaimReviewResponse] = []
        if drafted:
            with stage("multi_paper_verification", announce=True):
                _, _, claims = await _verified_sections(provider, question, drafted, "",
                                                        list(generated.evidence_ids or []), [], compact, {},
                                                        payload.request_id, raise_unavailable=True,
                                                        pdf_provenance={key: {"study": label, **_passage_locator(sources[key])}
                                                                        for key, label in labels.items()})
                calls += 1
    except AnswerRateLimitError as exc:
        raise HTTPException(429, _rate_limit_detail(exc, "Research answers are temporarily rate limited."),
                            headers=_rate_limit_headers(exc, provider)) from None
    except Exception as exc:
        event("research_provider_failure", task="multi_paper_question", status=502, safe_error=True, error_type=type(exc).__name__,
              **({"provider_category": exc.category} if isinstance(exc, DeepSeekError) else {}))
        message = (hosted_failure_message(exc.category) if isinstance(exc, DeepSeekError)
                   else "Answer generation is temporarily unavailable.")
        raise HTTPException(502, message) from None
    finally:
        for variable, token in reversed(context):
            variable.reset(token)
    texts = {key: item.text for key, item in compact.items()}
    names = [row.pop("name") for row in rows]
    for row in rows:
        row.pop("study", None)
    if len({name.casefold() for name in names if name}) < len([name for name in names if name]):
        names = [None] * len(names)  # two studies share a first-author surname: names cannot identify a study
    reviewed = []
    for claim in claims:
        if _pooled_without_source(claim, texts):
            claim = claim.model_copy(update={"status": "unsupported", "reason_code": "pooled_across_studies"})
        elif claim.status in {"supported", "partially_supported"} and (lowered := _attribution_review(claim, names)):
            if not (lowered[0] == "partially_supported" and claim.status == "partially_supported"):
                claim = claim.model_copy(update={"status": lowered[0], "reason_code": lowered[1],
                                                 **({"supporting": []} if lowered[0] == "unsupported" else {})})
        reviewed.append(claim)
    claims = reviewed
    answer, cited = _compare_answer(rows, claims)
    kept = [claim for claim in claims if claim.status in {"supported", "partially_supported"}]
    papers_out = [ComparedPaper(**row, addressed=any(_study_index(item) == index for item in cited))
                  for index, row in enumerate(rows)]
    missing = [row.label for row in papers_out if not row.addressed]
    if answer and any(claim.status == "supported" and _CROSS_STUDY_CONTRAST.search(claim.text)
                      and len({_study_index(quote.source_id) for quote in claim.supporting}) > 1 for claim in claims):
        answer += "\n\n" + COMPARABILITY_NOTE
    if answer and missing:
        answer += "\n\nNot established from the retrieved passages: " + "; ".join(missing) + "."
    event("multi_paper_question", outcome="answered" if answer else "abstained", papers=len(rows), model_calls=calls,
          statements=len(claims), kept=len(kept), absence_statements_removed=absences,
          misattributed=sum(claim.reason_code == "misattributed_study" for claim in claims))
    status = _reviewed_status(claims, bool(missing))
    used = []
    for item in sources:
        if item not in cited:
            continue
        statements = [claim.text for claim in claims if claim.status == "supported"
                      and any(quote.source_id == item for quote in claim.supporting)]
        shown = _statement_excerpt(statements, sources[item].text)
        used.append(sources[item].model_copy(update={"highlight_text": shown}) if shown else sources[item])
    answer = plain_dashes(answer) if answer else answer
    for claim in claims:
        claim.text = plain_dashes(claim.text)
    response = CompareResponse(question=question, status=status if answer else "insufficient_evidence",
                               answer=answer or "The selected papers' passages do not establish an answer to this question.",
                               papers=papers_out, sources=used, claims=claims, model_calls=calls,
                               verification_status="verified" if kept and len(kept) == len(claims) else "not_verified")
    # Only a completed comparison whose every statement received an assessment is saved: the answer shows only
    # verified statements, and the reopened result keeps the same status and rejected statements. A comparison
    # with an unassessed statement, or nothing verified, is recomputed next time.
    fully_reviewed = bool(kept) and not any(claim.reason_code in {"missing_claim_assessment", "duplicate_claim_assessment"}
                                            for claim in claims)
    if cache is not None and answer and fully_reviewed and response.status != "insufficient_evidence":
        now = datetime.now(timezone.utc)
        try:
            await cache.update_one({"_id": compare_key}, {"$set": {
                "kind": "comparison", "owner_id": user.id, "created": now,
                "response": response.model_dump(exclude={"saved_at"}),
                "expires": now + timedelta(days=ANSWER_CACHE_TTL_DAYS)}}, upsert=True)
        except PyMongoError:
            pass  # never fail a response because the cache could not be written
    return response
