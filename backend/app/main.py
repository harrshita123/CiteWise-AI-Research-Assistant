import asyncio
import logging
import os
from contextlib import AsyncExitStack, asynccontextmanager, suppress

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from dotenv import dotenv_values
from starlette.concurrency import run_in_threadpool
from pymongo import AsyncMongoClient, MongoClient

from .config import get_settings
from .dependencies import require_admin
from .models import UserResponse
from .telemetry import MongoConnectionTelemetry, RequestTelemetry, configure_logging, event, exception_fields, stage
from .repositories.users import UserRepository
from .repositories.sessions import SessionRepository
from .security import ACTIVITY_HEADER, OriginGuard, SessionRefresh
from .routers.admin import router as admin_router
from .routers.auth import router as auth_router
from .repositories.papers import PaperRepository
from .repositories.conversations import ConversationRepository
from .repositories.evaluations import EvaluationRepository
from .routers.papers import router as papers_router
from .routers.research import research_capabilities, router as research_router
from .routers.evaluation import router as evaluation_router
from .routers.discovery import router as discovery_router
from .routers.studio import router as studio_router
from .routers.orchestra import capabilities as studio_capabilities, router as orchestra_router
from .routers.refine import router as refine_router
from .repositories.studio_projects import StudioProjectRepository
from .repositories.orchestra_runs import OrchestraRunRepository
from .repositories.orchestra_cache import OrchestraCache
from .repositories.originality import OriginalityReportRepository
from .routers.originality import router as originality_router
from .repositories.formatting import FormattingArtifactRepository
from .services.originality_external import ExternalTextCache
from .routers.formatting import router as formatting_router
from .repositories.gemini_budget import BudgetLimits, GeminiBudget
from .providers.gemini_transport import GeminiRESTTransport
from .providers.groq_studio import GroqRESTTransport, GroqStudioError
from .providers.ollama_admission import OllamaAdmission
from .providers.ollama_studio import OllamaRESTTransport, OllamaStudioError
from .services.studio_model_runtime import StudioModelRuntime
from .services.orchestra_runs import run_worker as run_orchestra_worker
from .services.paper_discovery import AcademicClient, PaperDiscoveryService
from .services.ingestion import IngestionService
from .services.orchestra_compiler import compiler_available
from .services.identity_worker import run_worker
from .services.provider_coordination import ProviderCoordinator
from .providers.ollama_answers import OllamaAnswerProvider
from .providers.openrouter_answers import OpenRouterAnswerProvider
from .providers.hosted_deepseek import HostedUsageReport
from .providers.hosted_routes import HostedConfiguration, QA_LANE_ROLES, RoutedResearchProvider, STUDIO_ROLES
from .providers.openrouter_routing import ModelRouter, SharedRequestBudget
from .providers.external_search import TavilyExternalSearch

try:
    settings = get_settings()
except Exception as exc:
    configure_logging("json" if os.getenv("LOG_FORMAT") == "json" else "pretty", color=False)
    event("configuration_validation", level=logging.ERROR, outcome="failed", **exception_fields(exc))
    raise RuntimeError("CiteWise environment configuration is invalid") from None

configure_logging(settings.log_format, settings.log_level, settings.log_color)


async def _connect_ollama_studio(app, transport):
    try:
        await asyncio.to_thread(transport.preflight)
    except OllamaStudioError as exc:
        app.state.studio_model_problem = exc.category
        event("studio_provider_preflight", provider="Ollama", outcome="failed", reason=exc.category,
              http_status=exc.status_code)
        return False
    app.state.studio_model_problem = None
    app.state.orchestra_transport = transport
    app.state.studio_model_runtime = StudioModelRuntime(transport, None)
    event("studio_provider_preflight", provider="Ollama", model=transport.model, outcome="ready")
    return True


async def _connect_refine_model(app, transport):
    """Preflight the explicitly selected refinement model."""
    try:
        await asyncio.to_thread(transport.preflight)
    except OllamaStudioError as exc:
        event("refine_provider_preflight", provider="Ollama", model=transport.model, outcome="failed", reason=exc.category)
        return False
    event("refine_provider_preflight", provider="Ollama", model=transport.model, outcome="ready")
    return True


async def _reconnect_refine_model(app, transport):
    while True:
        await asyncio.sleep(30)
        if await _connect_refine_model(app, transport):
            return


async def _reconnect_ollama_studio(app, transport):
    while True:
        await asyncio.sleep(30)
        if await _connect_ollama_studio(app, transport):
            return


@asynccontextmanager
async def _lifespan(app: FastAPI):
    event("application_start", mode="demo" if settings.citewise_demo_mode else "live")
    event("configuration_validation", outcome="ok")
    app.state.ollama_admission = (
        OllamaAdmission(settings.ollama_shared_minute_requests, admin_only=settings.ollama_pilot_admin_only,
                        owner_requests=settings.ollama_owner_minute_requests,
                        fair=settings.ollama_fair_scheduling_enabled,
                        interactive_wait_seconds=settings.ollama_interactive_wait_seconds,
                        background_wait_seconds=settings.ollama_background_wait_seconds)
        if settings.ollama_shared_minute_requests else None
    )
    disconnected_studio = None
    disconnected_refine = None
    async with AsyncExitStack() as resources:
        with stage("database_startup", announce=True):
            client = AsyncMongoClient(
                settings.citewise_demo_mongodb_uri if settings.citewise_demo_mode else settings.mongodb_uri,
                event_listeners=[MongoConnectionTelemetry()],
            )
            resources.push_async_callback(client.close)
            async with asyncio.timeout(10):
                await client.admin.command({"ping": 1})
        app.state.mongo_client = client
        database = client[settings.citewise_demo_database if settings.citewise_demo_mode else settings.mongodb_database]

        with stage("database_indexes", announce=True):
            for name, repository_type in (
                ("user", UserRepository), ("paper", PaperRepository),
                ("conversation", ConversationRepository), ("evaluation", EvaluationRepository),
            ):
                collection = "evaluation_runs" if name == "evaluation" else f"{name}s"
                repository = repository_type(database[collection])
                await repository.ensure_indexes()
                setattr(app.state, f"{name}_repository", repository)
            app.state.session_repository = SessionRepository(database["auth_sessions"])  # revocable sign-ins
            await app.state.session_repository.ensure_indexes()

            if not settings.citewise_demo_mode:
                app.state.studio_repository = StudioProjectRepository(database["studio_projects"])
                await app.state.studio_repository.ensure_indexes()
                app.state.orchestra_runs = OrchestraRunRepository(database["orchestra_runs"])
                await app.state.orchestra_runs.ensure_indexes()
                app.state.originality_reports = OriginalityReportRepository(database["originality_reports"])
                await app.state.originality_reports.ensure_indexes()
                app.state.originality_external_cache = ExternalTextCache(database["originality_external_texts"])
                await app.state.originality_external_cache.ensure_indexes()
                app.state.formatting_artifacts = FormattingArtifactRepository(database["formatting_artifacts"])
                await app.state.formatting_artifacts.ensure_indexes()
                app.state.orchestra_transport = app.state.orchestra_budget = app.state.orchestra_cache = None
                app.state.studio_model_runtime = None
                app.state.studio_model_problem = None
                if settings.studio_gemini_enabled:
                    app.state.orchestra_cache = OrchestraCache(database["studio_writing_cache"])
                    await app.state.orchestra_cache.ensure_indexes()
                    app.state.orchestra_budget = GeminiBudget(database["studio_gemini_budget"], settings.studio_gemini_project.strip(),
                        BudgetLimits(settings.studio_gemini_minute_requests, settings.studio_gemini_daily_requests,
                            settings.studio_gemini_minute_input_tokens, settings.studio_gemini_daily_tokens,
                            settings.studio_gemini_daily_micros))
                    app.state.orchestra_transport = GeminiRESTTransport(settings.studio_gemini_api_key.get_secret_value(), live_approved=True)
                if settings.studio_groq_enabled:
                    transport = GroqRESTTransport(settings.studio_groq_api_key.get_secret_value(),
                                                  settings.studio_groq_minute_tokens, free_confirmed=True)
                    try:
                        await asyncio.to_thread(transport.preflight)
                    except GroqStudioError as exc:
                        app.state.studio_model_problem = exc.category
                        event("studio_provider_preflight", provider="Groq", outcome="failed", reason=exc.category, http_status=exc.status_code)
                    else:
                        app.state.orchestra_cache = OrchestraCache(database["studio_writing_cache"])
                        await app.state.orchestra_cache.ensure_indexes()
                        app.state.orchestra_budget = GeminiBudget(
                            database["studio_groq_budget"], settings.studio_groq_organization.strip(),
                            BudgetLimits(settings.studio_groq_minute_requests, settings.studio_groq_daily_requests,
                                         settings.studio_groq_minute_tokens, settings.studio_groq_daily_tokens, 0),
                            combined_minute=True, free_only=True)
                        app.state.orchestra_transport = transport
                        app.state.studio_model_runtime = StudioModelRuntime(transport, app.state.orchestra_budget)
                        event("studio_provider_preflight", provider="Groq", model=transport.model, outcome="ready")
                if settings.studio_ollama_enabled:
                    transport = OllamaRESTTransport(settings.studio_ollama_context_tokens, settings.studio_ollama_output_tokens,
                                                   settings.studio_ollama_timeout_seconds, think=settings.studio_ollama_think,
                                                   base_url=settings.studio_ollama_url, model=settings.studio_ollama_model,
                                                   admission=app.state.ollama_admission)
                    app.state.orchestra_cache = OrchestraCache(database["studio_writing_cache"])
                    await app.state.orchestra_cache.ensure_indexes()
                    if not await _connect_ollama_studio(app, transport):
                        disconnected_studio = transport
                    refine_model = settings.studio_refine_ollama_model.strip()
                    if refine_model and refine_model != settings.studio_ollama_model:
                        refinement = OllamaRESTTransport(
                            settings.studio_ollama_context_tokens, settings.studio_ollama_output_tokens,
                            settings.studio_ollama_timeout_seconds, think=False, base_url=settings.studio_ollama_url,
                            model=refine_model, admission=app.state.ollama_admission)
                        app.state.refine_transport = refinement
                        if not await _connect_refine_model(app, refinement):
                            disconnected_refine = refinement

        with stage("research_services", announce=True):
            _configure_services(app, resources)
        if getattr(app.state, "hosted_studio_routes", None) and getattr(app.state, "orchestra_cache", None) is None:
            # Hosted Studio dispatches are cached like any other provider's, so repeated work costs nothing.
            app.state.orchestra_cache = OrchestraCache(database["studio_writing_cache"])
            await app.state.orchestra_cache.ensure_indexes()
        orchestra_worker = asyncio.create_task(run_orchestra_worker(app)) if not settings.citewise_demo_mode else None
        reconnect = (asyncio.create_task(_reconnect_ollama_studio(app, disconnected_studio))
                     if disconnected_studio else None)
        refine_reconnect = (asyncio.create_task(_reconnect_refine_model(app, disconnected_refine))
                            if disconnected_refine else None)
        reconciler = asyncio.create_task(_reconcile_hosted(app)) if getattr(app.state, "hosted_chat", None) else None
        event("api_ready")
        try:
            yield
        finally:
            for task in (reconnect, refine_reconnect):
                if task:
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
            if reconciler:
                reconciler.cancel()
                with suppress(asyncio.CancelledError):
                    await reconciler
            if orchestra_worker:
                orchestra_worker.cancel()
                with suppress(asyncio.CancelledError):
                    await orchestra_worker
            if worker := getattr(app.state, "identity_worker", None):
                worker.cancel()
                with suppress(asyncio.CancelledError):
                    await worker


HOSTED_RECONCILE_SECONDS = 300


async def _reconcile_hosted(app: FastAPI):
    """Bounded settlement of hosted reservations whose lease expired after startup (no redispatch, no refund)."""
    while True:
        await asyncio.sleep(HOSTED_RECONCILE_SECONDS)
        try:
            settled = await asyncio.to_thread(app.state.hosted_chat.ledger.reconcile_expired, HostedUsageReport())
            if settled:
                event("hosted_usage_reconciled", level=logging.WARNING, settled=settled, provider="DeepSeek")
        except Exception as exc:
            event("hosted_usage_reconciled", level=logging.ERROR, outcome="failed", error_type=type(exc).__name__)


def hosted_environment():
    """Hosted provider variables from the service environment, falling back to backend/.env (never logged)."""
    env_file = settings.model_config.get("env_file")
    values = {key: value for key, value in dotenv_values(env_file).items() if value is not None} if env_file else {}
    return {**values, **os.environ}


def configure_hosted(settings, collections, resources):
    """Hosted DeepSeek (disabled by default). Invalid configuration, missing transaction support or failed
    accounting setup stops startup. Startup dispatches no completion."""
    hosted = HostedConfiguration.from_environment(hosted_environment())
    if hosted is None:
        return None, {}, {}
    qa = {role: route for role, route in hosted.routes.items() if role in QA_LANE_ROLES}
    studio = {role: route for role, route in hosted.routes.items() if role in set(STUDIO_ROLES.values())}
    if qa and settings.research_qa_provider == "ollama":
        raise ValueError("Local Ollama Research Q&A cannot be combined with hosted Q&A routes.")
    chat = hosted.create_chat(collections)
    resources.callback(chat.close)
    chat.ledger.check_transactions()
    settled = chat.ledger.reconcile_expired(HostedUsageReport())
    event("hosted_provider_configuration", provider="DeepSeek", qa_roles=sorted(qa), studio_roles=sorted(studio),
          models=sorted({route.model for route in hosted.routes.values()}), reconciled=settled, dispatch_count=0)
    return chat, qa, studio


def _configure_services(app: FastAPI, resources: AsyncExitStack):
    app.state.ingestion_service = IngestionService(settings)
    directory = settings.data_directory
    existing = next((path for path in (directory, *directory.parents) if path.exists()), directory)
    writable = existing.is_dir() and os.access(existing, os.W_OK | os.X_OK)
    event("storage_configuration", level=logging.INFO if writable else logging.WARNING,
          backend="local" if settings.citewise_demo_mode else "cloudinary",
          local_data="writable" if writable else "unavailable",
          remote_check="not_run" if not settings.citewise_demo_mode else None)
    database_name = settings.citewise_demo_database if settings.citewise_demo_mode else settings.mongodb_database
    database = app.state.mongo_client[database_name]
    app.state.discovery_records = database["discovery_records"]
    app.state.discovery_audit = database["discovery_audit"]
    app.state.discovery_cache = database["studio_discovery_cache"]  # expiring copies of identical recent searches
    app.state.answer_cache = database["research_answer_cache"]  # expiring copies of fully verified PDF answers
    app.state.upload_lock = asyncio.Lock()
    app.state.demo_mode = settings.citewise_demo_mode
    app.state.identity_worker = None
    app.state.hosted_chat, app.state.hosted_studio_routes = None, {}
    if settings.citewise_demo_mode:
        app.state.discovery_service = None
        app.state.answer_provider = None
        app.state.external_search = None
        event("provider_configuration", openrouter="disabled", tavily="disabled", mode="demo")
        return

    coordination_client = MongoClient(settings.mongodb_uri, serverSelectionTimeoutMS=5000)
    resources.callback(coordination_client.close)
    collections = coordination_client[database_name]
    app.state.discovery_service = PaperDiscoveryService(AcademicClient(
        settings.openalex_api_key.get_secret_value() if settings.openalex_api_key else "",
        settings.crossref_contact_email, ProviderCoordinator(collections["academic_provider_state"]),
        ncbi_key=settings.ncbi_api_key.get_secret_value() if settings.ncbi_api_key else ""))
    key = settings.openrouter_api_key.get_secret_value() if settings.openrouter_api_key else ""
    models = ModelRouter(settings.openrouter_generation_model, settings.answer_timeout_seconds,
                         verification=settings.openrouter_verification_model,
                         recommendation=settings.openrouter_recommendation_model,
                         fallback=settings.openrouter_generation_fallback,
                         structured_fallback=settings.openrouter_structured_fallback_model,
                         external_generation=settings.openrouter_external_generation_model,
                         rerank=settings.openrouter_rerank_model, vision=settings.openrouter_vision_model,
                         output_limits=settings.openrouter_output_limits)
    budget = SharedRequestBudget(collections["llm_request_budget"],
                                 "openrouter", settings.openrouter_daily_limit, settings.openrouter_minute_limit)
    try:
        chat, hosted_qa, hosted_studio = configure_hosted(settings, collections, resources)
    except Exception as exc:
        # Configuration messages name no secret; other failures (for example missing transaction support) are named
        # by type only.
        reason = str(exc) if isinstance(exc, ValueError) else getattr(exc, "category", None) or type(exc).__name__
        event("hosted_provider_configuration", level=logging.ERROR, provider="DeepSeek", outcome="failed", reason=reason)
        raise RuntimeError(f"Hosted AI configuration failed: {reason}") from None
    app.state.hosted_chat, app.state.hosted_studio_routes = chat, hosted_studio
    if settings.research_qa_provider == "ollama":
        # Local testing only: Research Q&A on a loopback Ollama model, independent of the Studio model.
        app.state.answer_provider = OllamaAnswerProvider(settings.research_qa_ollama_url, settings.research_qa_ollama_model,
                                                         timeout=settings.research_qa_ollama_timeout_seconds,
                                                         context_tokens=settings.research_qa_ollama_context_tokens,
                                                         admission=getattr(app.state, "ollama_admission", None))
    else:
        options = dict(budget=budget, require_zdr=settings.openrouter_require_zdr,
                       rerank_enabled=settings.openrouter_rerank_enabled, vision_enabled=settings.openrouter_vision_enabled,
                       research_dispatch_limit=settings.openrouter_research_dispatch_limit)
        # Hosted Q&A roles replace only the roles they name; other roles keep their OpenRouter route. A hosted
        # failure surfaces its own safe category and never switches to another paid provider.
        app.state.answer_provider = (RoutedResearchProvider(key, models, hosted=chat, routes=hosted_qa, **options)
                                     if hosted_qa else OpenRouterAnswerProvider(key, models, **options))
    app.state.external_search = TavilyExternalSearch(
        settings.tavily_api_key.get_secret_value() if settings.tavily_api_key else "")
    event("provider_configuration", research_qa=settings.research_qa_provider,
          research_qa_model=settings.research_qa_ollama_model if settings.research_qa_provider == "ollama" else None,
          openrouter="configured" if key else "missing",
          tavily="configured" if settings.tavily_api_key else "missing", mode="live",
          hosted_qa=sorted(hosted_qa), hosted_studio=sorted(hosted_studio))
    app.state.identity_worker = asyncio.create_task(run_worker(
        app.state.paper_repository, app.state.discovery_service, app.state.ingestion_service.read_original))


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        async with _lifespan(app):
            yield
    except Exception as exc:
        event("application_lifespan_failure", level=logging.ERROR, **exception_fields(exc))
        raise RuntimeError("CiteWise service lifecycle failed") from None


app = FastAPI(title="CiteWise API", version="0.1.0", lifespan=lifespan)

# Added first, so it runs inside the CORS layer: browser writes from other origins are refused on every API route.
app.add_middleware(OriginGuard, allowed_origins=settings.cors_origins)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Content-Type", "X-Request-ID", "X-Operation-ID", ACTIVITY_HEADER],
    expose_headers=["Retry-After", "X-Request-ID", "X-Recommendation-Operation-ID", "X-CiteWise-Verification", "X-CiteWise-Unverified", "X-CiteWise-Outdated"],
)

app.add_middleware(SessionRefresh)  # renewed sliding-session cookie (see security.py)
app.add_middleware(RequestTelemetry)



app.include_router(auth_router)
app.include_router(admin_router)
app.include_router(papers_router)
app.include_router(discovery_router)
app.include_router(formatting_router)
app.include_router(studio_router)
app.include_router(orchestra_router)
app.include_router(refine_router)
app.include_router(originality_router)
app.include_router(research_router)
app.include_router(evaluation_router)


@app.get("/health")
async def health_check() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready", include_in_schema=False)
async def readiness(request: Request):
    try:
        with stage("database_readiness"):
            async with asyncio.timeout(2):
                await request.app.state.mongo_client.admin.command({"ping": 1})
    except Exception:
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return {"status": "ready"}


def _retrieval_available(app: FastAPI) -> bool:
    ingestion = app.state.ingestion_service
    data = ingestion.settings.data_directory
    model = ingestion.embeddings.model.DOWNLOAD_PATH / "onnx"
    if not (data / "chroma" / "chroma.sqlite3").is_file():
        return False
    if not all((model / filename).is_file() for filename in ("model.onnx", "tokenizer.json")):
        return False
    ingestion.vectors.collection.count()
    return True


@app.get("/api/v1/admin/readiness", include_in_schema=False)
async def component_readiness(request: Request, user: UserResponse = Depends(require_admin)) -> dict[str, str]:
    """Operational details without changing the liveness or database probe contracts."""
    app = request.app

    async def probe(check, *args):
        try:
            async with asyncio.timeout(4):
                return await check(*args)
        except Exception as exc:
            event("component_readiness", outcome="unavailable", **exception_fields(exc))
            return None

    def installed_state(provider):
        if isinstance(provider, (OllamaAnswerProvider, OllamaRESTTransport)):
            return provider.health.state(provider.model)
        return "not_configured"

    qa_provider = getattr(app.state, "answer_provider", None)
    studio_provider = getattr(app.state, "orchestra_transport", None)
    refinement_provider = getattr(app.state, "refine_transport", None) or studio_provider
    database, retrieval, qa, studio, qa_model, studio_model, refine_model = await asyncio.gather(
        readiness(request),
        probe(run_in_threadpool, _retrieval_available, app),
        probe(research_capabilities, request, user),
        probe(studio_capabilities, request, user),
        probe(run_in_threadpool, installed_state, qa_provider),
        probe(run_in_threadpool, installed_state, studio_provider),
        probe(run_in_threadpool, installed_state, refinement_provider),
    )
    config = get_settings()
    socket = config.orchestra_latex_socket
    pdf = compiler_available(config.orchestra_latex_image, socket) and (not socket or os.access(socket, os.W_OK))
    demo = getattr(app.state, "demo_mode", False)
    return {
        "backend": "available",
        "database": "available" if isinstance(database, dict) else "unavailable",
        "document_retrieval": "available" if retrieval is True else "unavailable",
        "research_inference": "disabled" if demo else (qa or {}).get("model_status", "unavailable"),
        "studio_inference": "disabled" if demo else (studio or {}).get("model_status", "unavailable"),
        "research_ollama_model": qa_model or "unavailable",
        "studio_ollama_model": studio_model or "unavailable",
        "refinement_ollama_model": refine_model or "unavailable",
        "pdf_compilation": "configured" if pdf and not demo else "unavailable",
    }
