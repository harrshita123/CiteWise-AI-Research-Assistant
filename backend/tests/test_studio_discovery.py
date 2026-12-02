import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.dependencies import get_current_user
from app.routers.papers import get_paper_repository
from app.models import UserResponse
from app.routers.discovery import router
from app.services.paper_discovery import AcademicClient, PaperDiscoveryService
from app.services.studio_discovery import StudioSearch, plan, recommend


def crossref(title="Water quality monitoring with field calibration", doi="10.1234/match", year=2014):
    item = {"title": [title], "type": "journal-article", "author": [{"given": "Ada", "family": "Smith"}],
            "container-title": ["Example Journal"], "published": {"date-parts": [[year]]}}
    if doi:
        item["DOI"] = doi
    return item


def openalex(title="Water quality monitoring with field calibration", doi="10.1234/match"):
    return {"id": "https://openalex.org/W123", "doi": f"https://doi.org/{doi}" if doi else None,
            "title": title, "type": "article", "publication_year": 2014, "is_retracted": False,
            "primary_location": {"source": {"display_name": "Example Journal"}},
            "authorships": [{"author": {"display_name": "Ada Smith"}}], "cited_by_count": 200,
            "best_oa_location": {"is_oa": True, "pdf_url": "https://example.org/open.pdf"},
            "abstract_inverted_index": {"Calibration": [0], "improves": [1], "precision.": [2]}}


def response(status, body=None, headers=None):
    result = MagicMock(status_code=status, headers=headers or {})
    result.iter_content.return_value = [json.dumps(body).encode()]
    result.__enter__.return_value = result
    return result


def provider_responses(crossref_records=None, openalex_records=None, crossref_status=200, openalex_status=200):
    def dispatch(url, **kwargs):
        if url == "https://api.crossref.org/works":
            return response(crossref_status, {"message": {"items": crossref_records or []}}, {"Retry-After": "60"})
        if url == "https://api.openalex.org/works":
            return response(openalex_status, {"results": openalex_records or []}, {"Retry-After": "60"})
        raise AssertionError(f"Unexpected provider route {url}")
    return dispatch


class StudioDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.service = PaperDiscoveryService(AcademicClient())
        self.body = StudioSearch(topic="water quality monitoring", objectives="compare field calibration", domain="environment")
        self.operation = str(uuid4())

    def test_two_batched_dispatches_and_no_dispatch_on_repeat(self):
        rows = [crossref(year=2014), crossref("Water quality", "10.1234/current", 2025)]
        with patch("app.services.paper_discovery.requests.get", side_effect=provider_responses(rows, [openalex()])) as dispatch:
            with self.assertLogs("uvicorn.error", level="INFO") as events:
                first = recommend(self.service, self.body, [], self.operation)
                second = recommend(self.service, self.body, [], self.operation)
        self.assertEqual(dispatch.call_count, 3)  # Crossref, OpenAlex, OpenAlex open-access
        self.assertEqual((first["dispatch_count"], second["dispatch_count"]), (3, 0))
        self.assertEqual(first["results"], second["results"])
        first_record = first["results"][0]
        self.assertEqual(first_record["status"], "corroborated_metadata")
        self.assertEqual(first_record["abstract"], "Calibration improves precision.")
        self.assertEqual(first_record["pdf_url"], "https://example.org/open.pdf")
        self.assertIn("Potential foundational work", first_record["categories"])
        self.assertNotIn(self.body.topic, "\n".join(events.output))
        self.assertTrue(any("PUBLICATION DEDUPLICATION" in line and '"deduplicated_count":2' in line for line in events.output))
        self.assertTrue(any("DISCOVERY SUMMARY" in line and '"dispatch_count":3' in line for line in events.output))

    def test_provider_cooldown_and_partial_failure(self):
        with patch("app.services.paper_discovery.requests.get", side_effect=provider_responses([crossref()], openalex_status=429)) as dispatch:
            first = recommend(self.service, self.body, [], self.operation)
            second = recommend(self.service, self.body, [], self.operation)
        self.assertEqual(dispatch.call_count, 2)
        self.assertEqual(first["provider_errors"], {"openalex": "rate limited"})
        self.assertEqual(first["results"][0]["status"], "registry_record")
        self.assertEqual(second["dispatch_count"], 0)

    def test_identical_concurrent_requests_do_not_duplicate_dispatch(self):
        start = Barrier(2)
        def request():
            start.wait()
            return recommend(self.service, self.body, [], str(uuid4()))
        with patch("app.services.paper_discovery.requests.get", side_effect=provider_responses([crossref()], [openalex()])) as dispatch:
            with ThreadPoolExecutor(max_workers=2) as workers:
                totals = list(workers.map(lambda _: request(), range(2)))
        self.assertEqual(sum(item["dispatch_count"] for item in totals), 3)
        self.assertEqual(dispatch.call_count, 3)  # Crossref, OpenAlex, OpenAlex open-access

    def test_retractions_conflicts_and_invalid_rows_are_excluded(self):
        rows = [crossref(), crossref("Water quality remote sensing", "10.1234/retracted"), crossref("Unknown", None)]
        alex = [openalex("Completely different title"), {**openalex(doi="10.1234/retracted"), "is_retracted": True}, 42]
        with patch("app.services.paper_discovery.requests.get", side_effect=provider_responses(rows, alex)):
            result = recommend(self.service, self.body, [], self.operation)
        self.assertEqual(result["results"], [])

    def test_missing_fields_and_no_doi_title_author_deduplication(self):
        unregistered = openalex(doi=None)
        unregistered.pop("abstract_inverted_index")
        unregistered["best_oa_location"]["pdf_url"] = "javascript:alert(1)"
        with patch("app.services.paper_discovery.requests.get", side_effect=provider_responses([crossref()], [unregistered])):
            result = recommend(self.service, self.body, [], self.operation)
        self.assertEqual(len(result["results"]), 1)
        self.assertEqual(result["results"][0]["status"], "registry_record")
        self.assertIsNone(result["results"][0]["pdf_url"])
        self.assertEqual(result["results"][0]["abstract"], "")

    def test_ranking_across_eight_domains(self):
        for topic, method in (
            ("neural translation", "benchmark"), ("hypertension adherence", "randomized"),
            ("bridge fatigue", "simulation"), ("pollinator diversity", "survey"),
            ("river sediment", "calibration"), ("labor mobility", "regression"),
            ("housing displacement", "ethnography"), ("urban heat equity", "longitudinal"),
        ):
            with self.subTest(domain=topic):
                title = f"{topic.title()} with {method}"
                rows = [crossref("Symphonic architecture for ancient operas", "10.1234/unrelated"),
                        crossref(title)]
                with patch("app.services.paper_discovery.requests.get", side_effect=provider_responses(rows)):
                    result = recommend(PaperDiscoveryService(AcademicClient()), StudioSearch(topic=topic, objectives=method), [], self.operation)
                self.assertEqual([item["title"] for item in result["results"]], [title])
                self.assertIn("objectives", result["results"][0]["matches"])

    def test_plan_uses_keywords_and_excludes_addresses(self):
        broad, focused = plan(StudioSearch(topic="Water quality researcher@example.org https://example.org/private", domain="ecology", objectives="calibration"))
        self.assertEqual(broad, "water quality")
        self.assertEqual(focused, "water quality ecology calibration")

    def test_reopening_repeats_no_identical_provider_search_and_cache_is_owner_scoped(self):
        # Measured: reopening a finished project ran three 7-8 s external searches. An identical recent search by the
        # same owner over the same library is served from the cache; another owner or input searches again.
        class Collection:
            def __init__(self):
                self.rows = {}
            async def create_index(self, *args, **kwargs):
                return "expires_1"
            async def find_one(self, query):
                row = self.rows.get(query["_id"])
                return row if row and row["expires"] > query["expires"]["$gt"] else None
            async def replace_one(self, query, row, upsert=False):
                self.rows[query["_id"]] = row
        app = FastAPI()
        app.include_router(router)
        app.state.discovery_service = self.service
        app.state.discovery_cache = Collection()
        app.state.ingestion_service = SimpleNamespace(embeddings=SimpleNamespace(embed=lambda texts: [[1, 0] for _ in texts]))
        owner = "a"
        app.dependency_overrides[get_current_user] = lambda: UserResponse(id=owner, name="Researcher", email="sample@example.org", role="user")
        repo = MagicMock()
        repo.list_for_user = AsyncMock(return_value=[])
        app.dependency_overrides[get_paper_repository] = lambda: repo
        with TestClient(app) as client, patch("app.services.paper_discovery.requests.get", side_effect=provider_responses()) as dispatch:
            first = client.post("/api/v1/discovery/studio", json=self.body.model_dump())
            calls = dispatch.call_count
            again = client.post("/api/v1/discovery/studio", json=self.body.model_dump())
            self.assertEqual(dispatch.call_count, calls)  # no provider request on reopening
            owner = "b"
            other = client.post("/api/v1/discovery/studio", json=self.body.model_dump())
        self.assertNotIn("cached", other.json())  # another owner never receives the first owner's cached response
        self.assertTrue(again.json()["cached"])
        self.assertEqual([row["title"] for row in again.json()["results"]], [row["title"] for row in first.json()["results"]])
        self.assertEqual(again.json()["dispatch_count"], 0)

    def test_authenticated_route_scopes_library_to_current_user_and_does_not_cache_private_rows(self):
        app = FastAPI()
        app.include_router(router)
        app.state.discovery_service = self.service
        app.state.ingestion_service = SimpleNamespace(embeddings=SimpleNamespace(embed=lambda texts: [[1, 0] for _ in texts]))
        owner = "a"
        def authenticate():
            if not owner:
                raise HTTPException(401, "Sign in")
            return UserResponse(id=owner, name="Researcher", email="sample@example.org", role="user")
        async def get_library(owner_id, *_):
            return [{"_id": f"private-{owner_id}", "filename": f"Water quality monitoring {owner_id}"}]
        repo = MagicMock()
        repo.list_for_user = AsyncMock(side_effect=get_library)
        app.dependency_overrides[get_current_user] = authenticate
        app.dependency_overrides[get_paper_repository] = lambda: repo
        with TestClient(app) as client, patch("app.services.paper_discovery.requests.get", side_effect=provider_responses()) as dispatch:
            first = client.post("/api/v1/discovery/studio", json=self.body.model_dump())
            owner = "b"
            second = client.post("/api/v1/discovery/studio", json=self.body.model_dump())
            owner = ""
            self.assertEqual(client.post("/api/v1/discovery/studio", json=self.body.model_dump()).status_code, 401)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual([row["paper_id"] for row in first.json()["results"]], ["private-a"])
        self.assertEqual([row["paper_id"] for row in second.json()["results"]], ["private-b"])
        self.assertEqual(dispatch.call_count, 3)  # Crossref, OpenAlex, OpenAlex open-access
