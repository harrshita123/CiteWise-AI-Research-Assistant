"""Authenticated academic discovery, isolated from user paper identifiers."""
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from starlette.concurrency import run_in_threadpool
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from time import monotonic
from uuid import UUID, uuid4

from ..dependencies import get_current_user, require_admin
from .papers import get_paper_repository
from ..services.studio_discovery import StudioSearch, log, recommend
from ..services.reference_topics import screen_literature
from ..services.studio_full_text import attach_full_text_grants
from ..config import get_settings
from ..models import UserResponse

router = APIRouter(prefix="/api/v1/discovery", tags=["discovery"])
DISCOVERY_CACHE_TTL = timedelta(days=7)
_cache_indexed = False


@router.get("/health")
async def discovery_health(request: Request, user: UserResponse = Depends(require_admin)):
    """Report only observed status; this endpoint does not probe providers."""
    return request.app.state.discovery_service.client.health()


@router.get("/diagnostics")
async def discovery_diagnostics(request: Request, user: UserResponse = Depends(require_admin)):
    cursor = request.app.state.discovery_audit.find({"owner_id": user.id}).sort("created_at", -1).limit(20)
    return [{"created_at": item["created_at"], "diagnostics": item["diagnostics"]}
            for item in await cursor.to_list(length=20)]


@router.get("")
async def discover(request: Request, query: str = Query(min_length=2, max_length=200),
                   offset: int = Query(default=0, ge=0, le=1000),
                   limit: int = Query(default=10, ge=1, le=20), user: UserResponse = Depends(get_current_user)):
    if getattr(request.app.state, "demo_mode", False):
        raise HTTPException(503, "Live academic discovery is unavailable in the demo. Open the sample from your Library.")
    try:
        result = await run_in_threadpool(request.app.state.discovery_service.search, query, offset, limit)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    diagnostics = result.pop("_diagnostics", [])
    if diagnostics:
        await request.app.state.discovery_audit.insert_one({"owner_id": user.id, "created_at": datetime.now(timezone.utc),
                                                           "diagnostics": diagnostics})
    collection = request.app.state.discovery_records
    for record in result["results"]:
        await collection.update_one({"_id": record["id"]}, {"$set": {"record": record}}, upsert=True)
    return result


@router.get("/record")
async def discovery_record(request: Request, identifier: str = Query(min_length=3, max_length=260),
                           user: UserResponse = Depends(get_current_user)):
    if not identifier.startswith(("doi:", "arxiv:", "pmid:")):
        raise HTTPException(422, "Invalid paper identifier.")
    result = await discover(request, identifier, 0, 1, user)
    if not result["results"]:
        raise HTTPException(404, "A verified record is unavailable.")
    return result["results"][0]


@router.post("/studio")
async def discover_for_studio(body: StudioSearch, request: Request,
                              user: UserResponse = Depends(get_current_user),
                              repository=Depends(get_paper_repository)):
    started = monotonic()
    try:
        operation = str(UUID(request.headers.get("X-Operation-ID", "")))
    except ValueError:
        operation = str(uuid4())
    if getattr(request.app.state, "demo_mode", False):
        raise HTTPException(503, "Academic discovery is unavailable in Demo Mode.")
    try:
        library = await repository.list_for_user(user.id, 100, 0, "ready")
    except Exception:
        # External discovery can still complete; avoid exposing database details.
        library = []
        library_unavailable = True
    else:
        library_unavailable = False
    # Reopening a project repeats the same search: serve an identical recent search (same owner, inputs and indexed
    # library) from the cache instead of calling the academic providers again. Errors and partial results are not cached.
    cache = getattr(request.app.state, "discovery_cache", None)
    global _cache_indexed
    if cache is not None and not _cache_indexed:
        try:
            await cache.create_index("expires", expireAfterSeconds=0)
            _cache_indexed = True
        except Exception:
            cache = None  # never block discovery on the cache
    cache_key = sha256(json.dumps([user.id, body.model_dump(mode="json"), sorted(str(item.get("id") or item.get("_id"))
                                   for item in library)], sort_keys=True, default=str).encode()).hexdigest()
    if cache is not None and not library_unavailable:
        hit = await cache.find_one({"_id": cache_key, "expires": {"$gt": datetime.now(timezone.utc)}})
        if hit:
            result = hit["result"]
            result["results"] = attach_full_text_grants(result["results"], user.id, get_settings().session_signing_secret)
            log("API RESPONSE", operation, started, "cache_hit", recommendation_count=len(result["results"]), dispatch_count=0)
            return {**result, "dispatch_count": 0, "cached": True}
    try:
        result = await run_in_threadpool(recommend, request.app.state.discovery_service, body, library, operation,
                                         library_unavailable=library_unavailable, semantic_candidates=True)
        phase = monotonic()
        context = {"title": body.topic, "passages": [
            {"role": "objective", "text": value[:850]}
            for value in (body.objectives, body.problem) if value
        ]}
        ingestion = getattr(request.app.state, "ingestion_service", None)
        candidates = [item for item in result["results"] if item["status"] not in
                      {"conflicting", "retracted", "withdrawn"}]
        result["results"], ranking = await run_in_threadpool(
            screen_literature, context, candidates, getattr(ingestion, "embeddings", None), operation)
        if ranking == "embeddings_unavailable":
            result["provider_errors"]["semantic_ranking"] = "Relevance checks are temporarily unavailable"
        log("SEMANTIC RANKING", operation, phase, ranking, source_count=len(result["results"]))
        if cache is not None and not result["provider_errors"] and not library_unavailable:
            await cache.replace_one({"_id": cache_key}, {"_id": cache_key, "owner_id": user.id, "result": result,
                                    "expires": datetime.now(timezone.utc) + DISCOVERY_CACHE_TTL}, upsert=True)
        result["results"] = attach_full_text_grants(result["results"], user.id, get_settings().session_signing_secret)
    except ValueError:
        raise HTTPException(422, "Enter a topic with searchable words.") from None
    log("API RESPONSE", operation, started, "partial" if result["provider_errors"] else "success",
        recommendation_count=len(result["results"]), dispatch_count=result["dispatch_count"])
    return result
