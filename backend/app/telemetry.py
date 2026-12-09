"""Allowlisted operational events. Never pass request bodies or exception messages."""
from asyncio import CancelledError
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from itertools import count
import json
import logging
import os
import re
import time
import traceback
from pathlib import Path
from threading import Lock
from uuid import uuid4

from pymongo.monitoring import ServerHeartbeatListener
from starlette.datastructures import Headers, MutableHeaders

request_id: ContextVar[str | None] = ContextVar("request_id", default=None)
logger = logging.getLogger("uvicorn.error")


_workflow = ContextVar("research_workflow", default=None)
_recommendation = ContextVar("recommendation_workflow", default=None)
_RECOMMENDATION_STAGES = {
    "recommendation_request": ("RECOMMENDATION REQUEST", "Recommendation request started"),
    "recommendation_auth": ("AUTH", "Recommendation access check"),
    "recommendation_paper_lookup": ("PAPER LOOKUP", "Owned paper lookup"),
    "recommendation_paper_status": ("PAPER STATUS", "Paper readiness check"),
    "recommendation_evidence_retrieval": ("EVIDENCE RETRIEVAL", "Indexed passage lookup"),
    "recommendation_original_pdf": ("PDF EXTRACTION", "Original PDF evidence recovery"),
    "pdf_extraction": ("PDF EXTRACTION", "PDF text extraction"),
    "recommendation_topic_extraction": ("TOPIC EXTRACTION", "Document topic extraction"),
    "recommendation_local_generation": ("LOCAL GENERATION", "Local question generation"),
    "recommendation_cache": ("CACHE LOOKUP", "Recommendation cache lookup"),
    "recommendation_model": ("MODEL ROUTER", "Optional remote recommendation generation"),
    "recommendation_validation": ("RECOMMENDATION VALIDATION", "Candidate grounding checks"),
    "recommendation_deduplication": ("DEDUPLICATION", "Duplicate recommendation check"),
    "recommendation_response_parsing": ("RESPONSE PARSING", "Provider JSON schema check"),
    "recommendation_api_response": ("API RESPONSE", "Recommendation response prepared"),
    "recommendation_summary": ("RECOMMENDATION SUMMARY", "Recommendation journey completed"),
}
_MESSAGES = {
    **_RECOMMENDATION_STAGES,
    "studio_reference_extraction": ("PDF STRUCTURE", "Extract layout and detect reference sections"),
    "ORIGINALITY_CHECK_STARTED": ("ORIGINALITY", "Originality check started"),
    "COMPARISON_CORPUS_READY": ("ORIGINALITY", "Comparison corpus prepared"),
    "EXACT_MATCH_CHECK_COMPLETED": ("ORIGINALITY", "Exact and near-duplicate matching completed"),
    "SEMANTIC_MATCH_CHECK_COMPLETED": ("ORIGINALITY", "Semantic similarity indicators completed"),
    "ORIGINALITY_REPORT_COMPLETED": ("ORIGINALITY", "Originality report saved"),
    "ORIGINALITY_REVISION_REQUIRED": ("ORIGINALITY", "Originality policy requires revision"),
    "LITERATURE_REVIEW_RESTARTED": ("ORIGINALITY REVISION", "Returned to literature review for affected sections"),
    "MANUSCRIPT_SECTION_REGENERATED": ("ORIGINALITY REVISION", "Affected section regenerated"),
    "EVIDENCE_RECHECK_COMPLETED": ("ORIGINALITY REVISION", "Evidence verification repeated after revision"),
    "ORIGINALITY_RECHECK_COMPLETED": ("ORIGINALITY REVISION", "Originality rechecked after revision"),
    "ORIGINALITY_REVISION_RESTORED": ("ORIGINALITY REVISION", "Emptied rewrite restored to the previous version for the author"),
    "REVISION_QUALITY_GATE": ("ORIGINALITY REVISION", "Revision quality gate evaluated"),
    "OUTLINE_REASSESSED": ("ORIGINALITY REVISION", "Outline reassessed around revised sections"),
    "EXTERNAL_COVERAGE_COMPLETED": ("ORIGINALITY", "Open-access comparison sources prepared"),
    "REVISION_LIMIT_REACHED": ("ORIGINALITY REVISION", "Automatic revision limit reached; human review required"),
    "PUBLICATION_TEMPLATE_SELECTED": ("FORMATTING", "Publication template selected"),
    "MANUSCRIPT_RENDER_STARTED": ("FORMATTING", "Manuscript rendering started"),
    "PDF_COMPILATION_COMPLETED": ("FORMATTING", "Formatted PDF compiled"),
    "FORMAT_VALIDATION_COMPLETED": ("FORMATTING", "Formatting validation completed"),
    "EXPORT_COMPLETED": ("EXPORT", "Manuscript export completed"),
    "studio_research_project": ("RESEARCH PROJECT", "Load Studio projects"),
    "studio_draft_save": ("DRAFT SAVE", "Save Studio project"),
    "studio_context_building": ("CONTEXT BUILDING", "Build section context"),
    "studio_evidence_retrieval": ("EVIDENCE RETRIEVAL", "Retrieve owned PDF passages"),
    "studio_model_router": ("MODEL ROUTER", "Choose Studio writing adapter"),
    "studio_section_writing": ("SECTION WRITING", "Prepare section preview"),
    "studio_claim_verification": ("CLAIM VERIFICATION", "Validate semantic assessments against retrieved evidence"),
    "studio_writing_validation": ("WRITING VALIDATION", "Validate structured writing output"),
    "studio_citation_trace": ("CITATION TRACE", "Check passage references"),
    "studio_final_response": ("FINAL RESPONSE", "Prepare Studio response"),
    "application_start": ("STARTUP", "Application starting"),
    "configuration_validation": ("STARTUP", "Environment configuration check"),
    "application_lifespan_failure": ("STARTUP", "Application startup or shutdown failed"),
    "api_ready": ("STARTUP", "API ready"),
    "database_startup": ("MONGODB", "MongoDB connection"),
    "database_readiness": ("MONGODB", "MongoDB readiness check"),
    "database_connection_retry": ("MONGODB", "MongoDB driver retrying connection check"),
    "database_connection_failure": ("MONGODB", "MongoDB driver connection check failed"),
    "database_connection_recovered": ("MONGODB", "MongoDB driver connection recovered"),
    "database_indexes": ("MONGODB", "Database initialization and index checks"),
    "storage_configuration": ("PDF", "PDF storage configuration"),
    "research_services": ("STARTUP", "Research services initialization"),
    "provider_configuration": ("STARTUP", "External provider configuration"),
    "auth_database": ("MONGODB", "Authentication database operation"),
    "google_credential_check": ("AUTH", "Google credential verification"),
    "session_validation": ("AUTH", "Session validation"),
    "auth_attempt": ("AUTH", "Authentication attempt"),
    "logout_result": ("AUTH", "Logout response"),
    "session_created": ("AUTH", "Session created"),
    "auth_result": ("AUTH", "Authentication response"),
    "pdf_upload": ("PDF", "PDF upload started"),
    "pdf_validation": ("PDF", "PDF validation"),
    "pdf_extraction": ("EXTRACTION", "PDF text extraction"),
    "pdf_classification": ("PDF", "Research-paper classification"),
    "pdf_chunking": ("CHUNKING", "Text chunking"),
    "pdf_indexing": ("CHUNKING", "Embeddings and retrieval index preparation"),
    "pdf_storage": ("PDF", "PDF storage"),
    "pdf_processing": ("PDF", "PDF processing"),
    "pdf_metadata": ("MONGODB", "PDF metadata write"),
    "pdf_processing_failure": ("PDF", "PDF processing failed"),
    "pdf_result": ("PDF", "PDF upload outcome"),
    "answer_cache": ("RESEARCH", "Verified answer cache check"),
    "research_start": ("RESEARCH", "Question received"),
    "question_context": ("RESEARCH", "Question context prepared"),
    "question_classification": ("CLASSIFICATION", "Question type identified"),
    "research_metadata": ("MONGODB", "Research paper metadata read"),
    "document_retrieval": ("RETRIEVAL", "Relevant PDF passage search"),
    "evidence_assessment": ("ASSESSMENT", "Evidence sufficiency check"),
    "evidence_reassessment": ("ASSESSMENT", "Evidence sufficiency recheck"),
    "assessment_validation": ("ASSESSMENT", "Evidence assessment validation"),
    "model_selection": ("MODEL ROUTER", "AI model selection"),
    "openrouter_send": ("OPENROUTER", "API request starting"),
    "openrouter_http_response": ("OPENROUTER", "API transport finished"),
    "openrouter_attempt": ("OPENROUTER", "API attempt completed"),
    "openrouter_outcome": ("OPENROUTER", "Model attempt outcome"),
    "openrouter_rerank_validation": ("OPENROUTER", "Rerank response validation"),
    "openrouter_usage": ("OPENROUTER", "Reported token usage"),
    "openrouter_blocked": ("OPENROUTER", "Model attempt blocked before transport"),
    "openrouter_endpoint_unavailable": ("OPENROUTER", "Eligible provider endpoint unavailable"),
    "openrouter_endpoint_skipped": ("OPENROUTER", "Model skipped during endpoint cooldown"),
    "openrouter_rate_limit": ("OPENROUTER", "Provider rate limit received"),
    "openrouter_retry": ("OPENROUTER", "Retry scheduled"),
    "quota_unconfirmed": ("MONGODB", "Reservation update could not be confirmed"),
    "quota_admission": ("MONGODB", "Quota reservation admission"),
    "quota_dispatch": ("MONGODB", "Quota reservation dispatch"),
    "quota_finalize": ("MONGODB", "Quota reservation finalization"),
    "answer_generation": ("GENERATION", "PDF answer generation"),
    "external_answer_generation": ("GENERATION", "External answer generation"),
    "claim_verification": ("VERIFICATION", "Claim assessment"),
    "citation_validation": ("CITATIONS", "Citation checks"),
    "tavily_request": ("TAVILY", "Tavily search"),
    "external_research_fallback": ("EXTERNAL", "External evidence evaluation"),
    "conversation_persistence": ("MONGODB", "Conversation history write"),
    "model_fallback": ("FALLBACK", "Alternate model selected"),
    "openrouter_reused": ("OPENROUTER", "Provider call skipped; reusing result"),
    "question_recommendations": ("RECOMMENDATIONS", "Research suggestions"),
    "recommendations_local": ("RECOMMENDATIONS", "Document-derived suggestions used"),
    "research_summary": ("RESPONSE", "Research request summary"),
    "research_result": ("RESPONSE", "Research response prepared"),
    "research_provider_failure": ("OPENROUTER", "Research provider failure"),
    "http_request": ("HTTP", "HTTP response completed"),
    "http_exception": ("HTTP", "Unexpected backend error"),
}
_STAGE_MESSAGES = {
    "database_startup": ("Connecting to MongoDB", "MongoDB connection established", "MongoDB connection failed"),
    "database_indexes": ("Initializing database indexes", "Database indexes checked", "Database index check failed"),
    "pdf_extraction": ("Extracting PDF text", "PDF pages extracted", "PDF extraction failed"),
    "document_retrieval": ("Searching relevant PDF passages", "PDF passage search complete", "PDF retrieval failed"),
    "evidence_assessment": ("Checking evidence sufficiency", "Evidence assessment received", "Evidence assessment failed"),
    "claim_verification": ("Checking answer claims", "Claims assessed", "Claim verification failed"),
    "answer_generation": ("Generating PDF answer", "PDF answer returned by provider", "PDF answer generation failed"),
    "external_answer_generation": ("Generating external answer", "External answer returned by provider", "External answer generation failed"),
    "tavily_request": ("Starting Tavily search", "Tavily response received", "Tavily search failed"),
}
_REPLACED_MESSAGES = (
    "research_claim_review ", "research_evidence_handoff ", "research_answer_parts ",
    "research_assessment_parts ", "evidence_assessment_rejected ",
)
_AUTH_ROUTES = {f"/api/v1/auth/{path}": operation for path, operation in (
    ("login", "password_login"), ("google", "google_callback"), ("signup", "signup"),
    ("logout", "logout"), ("demo", "demo_guest"),
)}
_ANSI = {"info": "34", "success": "32", "warning": "33", "error": "31"}


_TASK_NAMES = {
    "citewise_answer": "PDF answer",
    "citewise_external_answer": "External answer",
    "citewise_evidence_assessment": "Evidence assessment",
    "citewise_evidence_reassessment": "Evidence reassessment",
    "citewise_claim_verification": "Claim verification",
    "citewise_question_recommendations": "Research recommendations",
    "citewise_evaluation_proposals": "Evaluation proposals",
    "citewise_visual_analysis": "Visual analysis",
    "retrieval_reranking": "Retrieval reranking",
}
_SUMMARY_STAGES = {
    "document_retrieval": "Retrieval",
    "evidence_assessment": "Assessment",
    "evidence_reassessment": "Reassessment",
    "assessment_validation": "Assessment validation",
    "answer_generation": "PDF generation",
    "external_answer_generation": "External generation",
    "claim_verification": "Verification",
    "citation_validation": "Citations",
    "external_research_fallback": "External evidence",
    "conversation_persistence": "History",
}
_SUMMARY_ATTEMPT_FIELDS = ("task", "model", "model_name", "upstream_provider", "model_role", "operation_id",
                   "attempt", "status", "error_type", "outcome", "finish_reason", "api_provider",
                   "prompt_tokens", "completion_tokens", "reasoning_tokens", "total_tokens")


class ResearchWorkflow:
    def __init__(self):
        self.steps = count(1)
        self.stages = {}
        self.stage_reasons = {}
        self.attempts = []
        self.classification = None
        self.result = None
        self.simulated = False
        self.id = uuid4().hex
        self.cache = None
        self.retrieval_ms = None
        self.retrieval_passages = None
        self.retrieval_pages = None
        self.quota_blocks = {}
        self.openrouter_calls = 0
        self.deepseek_calls = 0
        self.generative_calls = 0
        self.fallback_calls = 0
        self.fallback_reasons = []
        self.tavily_calls = 0

    def observe(self, name, fields):
        if name in _SUMMARY_STAGES:
            status = fields.get("outcome") or fields.get("phase")
            if status:
                self.stages[name] = status
            if fields.get("reason"):
                self.stage_reasons[name] = fields["reason"]
            if name == "document_retrieval" and "duration_ms" in fields:
                self.retrieval_ms = fields["duration_ms"]
                self.retrieval_passages = fields.get("passage_count")
                self.retrieval_pages = fields.get("page_count")
        elif name == "answer_cache":
            self.cache = fields.get("outcome")
            if fields.get("route"):
                self.classification = fields["route"]
        elif name == "openrouter_send":
            self.openrouter_calls += 1
            self.generative_calls += fields.get("task") != "retrieval_reranking"
            self.fallback_calls += bool(fields.get("fallback"))
        elif name == "hosted_research_outcome":
            self.deepseek_calls += fields["dispatch_count"]
            self.generative_calls += fields["dispatch_count"]
            if len(self.attempts) < 32:
                self.attempts.append({key: fields[key] for key in _SUMMARY_ATTEMPT_FIELDS
                                      if fields.get(key) is not None})
        elif name == "tavily_request" and fields.get("phase") == "started":
            self.tavily_calls += 1
        elif name in {"openrouter_outcome", "openrouter_blocked", "openrouter_reused"} and len(self.attempts) < 32:
            self.attempts.append({key: fields[key] for key in _SUMMARY_ATTEMPT_FIELDS if fields.get(key) is not None})
            if name == "openrouter_blocked":
                source = fields.get("limit_source") or "unknown"
                self.quota_blocks[source] = self.quota_blocks.get(source, 0) + 1
        elif name == "model_fallback" and len(self.fallback_reasons) < 32:
            self.fallback_reasons.append({key: fields[key] for key in ("operation_id", "reason", "fallback_model")})
        elif name == "question_classification":
            if fields.get("route"):
                self.classification = fields["route"]
        elif name == "research_result":
            self.result = fields.get("answer_state")
            self.simulated = fields.get("simulated", False)

    def summary(self, *, status, duration_ms, interrupted):
        outcome = ("interrupted" if interrupted else "failed" if status >= 400 else
                   "simulated" if self.simulated else "verified" if self.result == "VERIFIED" else "completed")
        providers = {"OpenRouter": self.openrouter_calls}
        if self.deepseek_calls:
            providers["DeepSeek"] = self.deepseek_calls
        event("research_summary", status=status, outcome=outcome, duration_ms=duration_ms,
              task=self.classification, answer_state=self.result, cache=self.cache,
              retrieval_ms=self.retrieval_ms, retrieval_passages=self.retrieval_passages,
              retrieval_pages=self.retrieval_pages, openrouter_calls=self.openrouter_calls,
              dispatches_by_provider=providers, quota_blocks=self.quota_blocks,
              generative_calls=self.generative_calls, fallback_calls=self.fallback_calls,
              tavily_calls=self.tavily_calls,
              stages={stage: self.stages.get(stage, "not_started") for stage in _SUMMARY_STAGES},
              model_attempts=self.attempts, fallback_reasons=self.fallback_reasons,
              stage_reasons=self.stage_reasons)


def _severity(fields):
    status = fields.get("status")
    if type(status) is int and status >= 400:
        return logging.ERROR if status >= 500 else logging.WARNING
    if fields.get("outcome") in {"transport_failed", "http_failed", "output_limit"}:
        return logging.ERROR
    if fields.get("outcome") in {"failed", "cancelled", "interrupted", "provider_rejected", "provider_finish_rejected", "malformed_response", "rejected"}:
        return logging.WARNING
    if fields.get("result") in {"rejected", "failed"}:
        return logging.WARNING
    return logging.INFO


class OperationalFormatter(logging.Formatter):
    def __init__(self, output_format: str, color: bool = False, show_frames: bool = False):
        super().__init__()
        self.output_format = output_format
        self.color = output_format == "pretty" and color
        self.show_frames = show_frames

    def format(self, record):
        timestamp = datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds")
        payload = getattr(record, "citewise_event", None)
        if payload is None:
            # Dependencies may include secrets in exception strings or log arguments.
            # Uvicorn's static lifecycle messages are safe. Omit arbitrary messages.
            name = record.msg if isinstance(record.msg, str) else ""
            trusted_lifecycle = {
                "Started server process [%d]", "Finished server process [%d]",
                "Waiting for application startup.", "Application startup complete.",
                "Application startup failed. Exiting.", "Shutting down",
                "Waiting for application shutdown.", "Application shutdown complete.",
            }
            message = record.getMessage() if name in trusted_lifecycle else "Server or application diagnostic"
            payload = {"event": "server_diagnostic", "request_id": request_id.get(),
                       "component": "SERVER", "message": message, "logger": record.name}
        if self.output_format == "json":
            return json.dumps({"timestamp": timestamp, "level": record.levelname, **payload},
                              separators=(",", ":"), default=lambda _: None)
        fields = dict(payload)
        name = fields.pop("event")
        correlation = fields.pop("request_id") or "-"
        component = fields.pop("component")
        message = fields.pop("message")
        step = fields.pop("step", None)
        duration = fields.pop("duration_ms", None)
        if not self.show_frames:
            fields.pop("frames", None)
        details = [f"duration={duration:.2f}ms"] if duration is not None else []
        for key, value in fields.items():
            if value is None or key in {"task", "task_label", "model_name", "fallback", "model_attempts"}:
                continue
            if key == "stages":
                rendered = ", ".join(f"{_SUMMARY_STAGES[stage]} {status.replace('_', ' ')}"
                                     for stage, status in value.items())
            elif isinstance(value, dict):
                rendered = ", ".join(f"{label}={value}" for label, value in value.items())
            elif isinstance(value, list):
                rendered = ", ".join(str(item) for item in value)
            else:
                rendered = str(value)
            rendered = "".join(char if char.isprintable() else "?" for char in rendered)
            details.append(f"{key}={rendered}")
        prefix = f"[{timestamp}] [{record.levelname}] [{component}] [{correlation}]"
        if task := payload.get("task"):
            prefix += f" [{payload.get('task_label') or _TASK_NAMES.get(task, task.replace('_', ' ').capitalize())}]"
        if model_name := payload.get("model_name"):
            prefix += f" [{model_name}]"
        if step is not None:
            message = f"Step {step:02d} · {message}"
        line = f"{prefix} {message}" + (" | " + " | ".join(details) if details else "")
        if name == "research_summary" and fields.get("model_attempts"):
            for call in fields["model_attempts"]:
                task = _TASK_NAMES.get(call["task"], call["task"])
                identity = call.get("model_name", call["model"])
                state = call.get("error_type") or call.get("outcome", "")
                http_status = f" HTTP {call['status']}" if "status" in call else ""
                providers = " / ".join(call[key] for key in ("api_provider", "upstream_provider") if call.get(key))
                usage = ", ".join(f"{call[key]} {key.removesuffix('_tokens')}" for key in (
                    "prompt_tokens", "completion_tokens", "reasoning_tokens", "total_tokens") if key in call)
                details = " · ".join(item for item in (providers, f"{state}{http_status}", usage) if item)
                line += f"\n  {task} · {identity} ({call.get('model_role', 'primary')}) · {details}"
        if name in {"research_start", "research_summary"}:
            line = "\n" + line
        if self.color:
            outcome = fields.get("outcome")
            successful = (fields.get("simulated") is not True and
                          (outcome in {"ok", "http_success", "verified"} or name in {"api_ready", "session_created"}
                           or fields.get("result") in {"accepted", "ready", "success"}) and
                          fields.get("result") != "inconclusive")
            style = ("error" if record.levelno >= logging.ERROR else
                     "warning" if record.levelno >= logging.WARNING else "success" if successful else "info")
            return f"\x1b[{_ANSI[style]}m{line}\x1b[0m"
        return line


class OperationalFilter(logging.Filter):
    def __init__(self, compact: bool):
        super().__init__()
        self.compact = compact

    def filter(self, record):
        if record.name.startswith("app.") and record.levelno < logging.WARNING:
            return False
        return not (isinstance(record.msg, str) and (
            record.msg.startswith(_REPLACED_MESSAGES) or
            (isinstance(getattr(record, "citewise_event", None), dict) and
             self.compact and record.levelno == logging.INFO and
             record.citewise_event["event"] in {"openrouter_attempt", "quota_admission", "quota_dispatch", "quota_finalize"}) or
            record.name == "uvicorn.error" and record.msg == "Application startup complete."
        ))


def configure_logging(output_format="pretty", level="INFO", color=True):
    server = logging.getLogger("uvicorn")
    access = logging.getLogger("uvicorn.access")
    access.disabled = True
    for handler in server.handlers:
        stream = getattr(handler, "stream", None)
        use_color = color and not os.getenv("NO_COLOR") and getattr(stream, "isatty", lambda: False)()
        handler.setFormatter(OperationalFormatter(output_format, use_color, show_frames=level == "DEBUG"))
        handler.addFilter(OperationalFilter(compact=output_format == "pretty" and level != "DEBUG"))
    logger.setLevel(level)
    application = logging.getLogger("app")
    if server.handlers:
        application.handlers = list(server.handlers)
        application.propagate = False
        application.setLevel(level)


def begin_research(*, simulated: bool):
    if request_id.get() is not None:
        _workflow.set(ResearchWorkflow())
    event("research_start", simulated=simulated)


def research_operation_id():
    workflow = _workflow.get()
    return workflow.id if workflow is not None else None


class RecommendationWorkflow:
    def __init__(self):
        self.id = uuid4().hex
        self.dispatches = 0
        self.fallbacks = 0
        self.stages = {}
        self.metrics = {}
        self.failure = None

    def observe(self, name, fields):
        if name == "openrouter_send":
            self.dispatches += 1
            self.fallbacks += int(bool(fields.get("fallback")))
        if name in _RECOMMENDATION_STAGES and name not in {"recommendation_request", "recommendation_summary"}:
            outcome = fields.get("outcome")
            if outcome:
                self.stages[name] = outcome
            for key in ("indexed_chunk_count", "retrieved_chunk_count", "chunks_examined", "candidate_count",
                        "rejected_count", "duplicate_count", "grounded_count", "exploratory_count",
                        "recommendation_count", "generation_method", "paper_state", "result", "cache", "evidence_source"):
                if key in fields:
                    self.metrics[key] = fields[key]
            if outcome in {"failed", "rejected"} and name != "recommendation_api_response" and self.failure is None:
                self.failure = (name, fields.get("reason") or fields.get("error_type") or "rejected")


def recommendation_active() -> bool:
    return _recommendation.get() is not None


def event(name: str, *, level: int = logging.INFO, **fields) -> None:
    component, message = _MESSAGES.get(name, ("APP", name.replace("_", " ").capitalize()))
    if name in _STAGE_MESSAGES:
        starting, completed, failed = _STAGE_MESSAGES[name]
        message = (starting if fields.get("phase") == "started" else
                   completed if fields.get("outcome") == "ok" else failed)
    workflow = _workflow.get()
    payload = {"event": name, "request_id": request_id.get(), "component": component,
               "message": message, **fields}
    if workflow is not None:
        payload["research_operation_id"] = workflow.id
    if (recommendation := _recommendation.get()) is not None:
        payload["recommendation_operation_id"] = recommendation.id
        recommendation.observe(name, fields)
    if workflow is not None and name not in {"research_start", "research_summary", "http_request", "http_exception"}:
        workflow.observe(name, fields)
        payload["step"] = next(workflow.steps)
    logger.log(max(level, _severity(fields)), "%s", json.dumps(payload, separators=(",", ":"), default=lambda _: None),
               extra={"citewise_event": payload})


def exception_fields(exc: BaseException) -> dict:
    # Validation errors and transport errors can embed document text or signed URLs.
    return {"error_type": type(exc).__name__, "frames": [
        f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}"
        for frame in traceback.extract_tb(exc.__traceback__, limit=-12)
    ]}


@contextmanager
def stage(name: str, **fields):
    started = time.perf_counter()
    announce = fields.pop("announce", False)
    if announce:
        event(name, phase="started", **fields)
    outcome = "ok"
    try:
        yield fields
    except CancelledError:
        outcome = "cancelled"
        raise
    except Exception as exc:
        outcome = "failed"
        fields.update(exception_fields(exc))
        status = getattr(exc, "status_code", None)
        if type(status) is int:
            fields["status"] = status
        raise
    finally:
        event(name, level=logging.WARNING if outcome == "failed" else logging.INFO,
              duration_ms=round((time.perf_counter() - started) * 1000, 2),
              outcome=fields.pop("outcome", outcome), **fields)


class MongoConnectionTelemetry(ServerHeartbeatListener):
    """Report real driver retries once per outage without hostnames or topology."""
    def __init__(self):
        self._outages = {}
        self._lock = Lock()

    def failed(self, heartbeat):
        with self._lock:
            if heartbeat.connection_id in self._outages:
                return
            self._outages[heartbeat.connection_id] = False
        event("database_connection_failure", level=logging.WARNING,
              error_type=type(heartbeat.reply).__name__)

    def started(self, heartbeat):
        with self._lock:
            if self._outages.get(heartbeat.connection_id) is not False:
                return
            self._outages[heartbeat.connection_id] = True
        event("database_connection_retry", level=logging.WARNING)

    def succeeded(self, heartbeat):
        with self._lock:
            retried = self._outages.pop(heartbeat.connection_id, None)
        if retried is not None:
            event("database_connection_recovered", outcome="ok")


class RequestTelemetry:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        supplied = Headers(scope=scope).get("x-request-id", "")
        correlation_id = supplied if re.fullmatch(r"[a-f0-9]{32}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", supplied) else uuid4().hex
        token = request_id.set(correlation_id)
        workflow_token = _workflow.set(None)
        started = time.perf_counter()
        method = scope["method"]
        if method not in {"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD", "TRACE", "CONNECT"}:
            method = "OTHER"
        status = 500
        started_response = False
        interrupted = False
        retry_after = None
        auth_operation = _AUTH_ROUTES.get(scope["path"]) if method == "POST" else None
        recommendation = RecommendationWorkflow() if method in {"GET", "POST"} and re.fullmatch(
            r"/api/v1/research/(?:papers|conversations)/[^/]+/recommendations(?:/alternatives)?/?",
            scope["path"]) else None
        recommendation_token = _recommendation.set(recommendation)
        if recommendation:
            event("recommendation_request", phase="started")
        if auth_operation:
            event("auth_attempt", operation=auth_operation)

        async def observed_send(message):
            nonlocal status, started_response, retry_after
            if message["type"] == "http.response.start":
                started_response = True
                status = message["status"]
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = correlation_id
                if recommendation:
                    headers["X-Recommendation-Operation-ID"] = recommendation.id
                delay = headers.get("Retry-After", "")
                if re.fullmatch(r"[0-9]{1,9}", delay):
                    retry_after = int(delay)
            await send(message)

        try:
            await self.app(scope, receive, observed_send)
        except CancelledError:
            interrupted = True
            raise
        except Exception as exc:
            interrupted = started_response
            event("http_exception", level=logging.ERROR, status=status if interrupted else 500,
                  safe_error=not interrupted, **exception_fields(exc))
            # Prevent the server from logging unredacted exception messages and arguments.
            if started_response:
                raise RuntimeError("Unexpected application error") from None
            await observed_send({"type": "http.response.start", "status": 500,
                                 "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": b'{"detail":"Internal server error"}'})
        finally:
            route = getattr(scope.get("route"), "path", None) or "unmatched"
            if auth_operation:
                event("logout_result" if auth_operation == "logout" else "auth_result",
                      operation=auth_operation, status=status,
                      result="success" if status < 400 else "failed",
                      safe_error=True if status >= 400 else None)
            research = route == "/api/v1/research/ask"
            finished = (("Research request failed" if status >= 400 or interrupted else "Final response sent")
                        if research else "HTTP request failed" if status >= 400 or interrupted else "HTTP response completed")
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            if research and (workflow := _workflow.get()) is not None:
                workflow.summary(status=status, duration_ms=duration_ms, interrupted=interrupted)
            if recommendation:
                failed_stage, reason = recommendation.failure or (
                    ("recommendation_auth", "unauthorized") if status in {401, 403} else
                    ("recommendation_request", "request_rejected"))
                event("recommendation_summary", status=status, duration_ms=duration_ms,
                      outcome="failed" if status >= 400 or interrupted else "ok",
                      openrouter_calls=recommendation.dispatches, fallback_calls=recommendation.fallbacks,
                      tavily_calls=0, stage_outcomes=recommendation.stages,
                      failed_stage=failed_stage if status >= 400 else None,
                      reason=reason if status >= 400 else None, **recommendation.metrics)
            event("http_request", method=method, route=route, status=status,
                  outcome="interrupted" if interrupted else "failed" if status >= 400 else "ok",
                  safe_error=True if status >= 400 else None, retry_after=retry_after,
                  error_category=(("server_error" if status >= 500 else "request_rejected") if status >= 400 else None),
                  component="RESPONSE" if research else "HTTP", message=finished,
                  duration_ms=duration_ms)
            _workflow.reset(workflow_token)
            _recommendation.reset(recommendation_token)
            request_id.reset(token)
