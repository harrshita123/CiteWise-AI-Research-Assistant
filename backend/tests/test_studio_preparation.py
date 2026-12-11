from datetime import datetime, timezone
import socket
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.dependencies import get_current_user
from app.models import UserResponse
from app.providers.embeddings import LocalEmbeddings
from app.routers.studio import router
from app.services.demo_research import SAMPLE_IDENTITY, SAMPLE_PDF
from app.services.reference_topics import screen_literature
from app.services.studio_discovery import StudioSearch, arxiv_id, rank
from app.services.evidence_acquisition import AcquiredEvidence
from app.services.studio_full_text import (
    FullTextError, _destination, acquire_full_text, attach_full_text_grants, download_open_pdf,
    matches_publication, open_grant, resolve_candidates,
)
from app.services.studio_preparation import PLAN_FIELDS, clean_outline, prepare
from tests.fixture_guard import requires_sample_pdf


SECRET = "k" * 64


class FullTextTests(unittest.TestCase):
    def test_grant_is_owner_bound_and_issued_for_any_open_access_locator(self):
        record = {"id": "doi:1", "title": "Example", "pdf_url": "https://journal.example/paper.pdf", "sources": ["OpenAlex"]}
        doi_only = {"id": "doi:2", "title": "DOI only", "doi": "10.1/x", "sources": ["Crossref"]}
        arxiv_only = {"id": "ax", "title": "arXiv only", "arxiv_id": "2401.00001", "sources": ["Crossref"]}
        library = {"id": "lib", "title": "Owned", "doi": "10.1/y", "paper_id": "p1", "sources": ["CiteWise Library"]}
        locator_less = {"id": "none", "title": "No locator", "sources": ["Crossref"]}
        pdf_grant, doi_grant, arxiv_grant, owned, bare = attach_full_text_grants(
            [record, doi_only, arxiv_only, library, locator_less], "reader", SECRET)
        self.assertEqual(open_grant(pdf_grant["full_text_grant"], "reader", SECRET)["url"], record["pdf_url"])
        self.assertEqual(open_grant(doi_grant["full_text_grant"], "reader", SECRET)["doi"], "10.1/x")
        self.assertEqual(open_grant(arxiv_grant["full_text_grant"], "reader", SECRET)["arxiv_id"], "2401.00001")
        # Library papers (already indexed) and records with no locator stay ungranted.
        self.assertNotIn("full_text_grant", owned)
        self.assertNotIn("full_text_grant", bare)
        with self.assertRaises(FullTextError):
            open_grant(pdf_grant["full_text_grant"], "different-reader", SECRET)

    def test_resolver_orders_direct_then_arxiv_then_unpaywall_locations(self):
        client = SimpleNamespace(crossref_email="r@example.org", json=Mock(return_value={
            "doi": "10.1/x", "best_oa_location": {"url_for_pdf": "https://pub.example/best.pdf"},
            "oa_locations": [{"url_for_pdf": "https://repo.example/copy.pdf"}, {"url_for_pdf": None}]}))
        grant = {"url": "https://oa.example/direct.pdf", "arxiv_id": "2401.00001", "doi": "10.1/x"}
        self.assertEqual(resolve_candidates(grant, client), [
            "https://oa.example/direct.pdf", "https://arxiv.org/pdf/2401.00001",
            "https://pub.example/best.pdf", "https://repo.example/copy.pdf"])
        client.json.assert_called_once_with("unpaywall", "/v2/10.1%2Fx")

    def test_resolver_skips_unpaywall_without_contact_email(self):
        client = SimpleNamespace(crossref_email="", json=Mock())
        self.assertEqual(resolve_candidates({"doi": "10.1/x", "arxiv_id": "2401.1"}, client),
                         ["https://arxiv.org/pdf/2401.1"])
        client.json.assert_not_called()

    def test_resolver_tolerates_unpaywall_failure(self):
        client = SimpleNamespace(crossref_email="r@example.org", json=Mock(side_effect=RuntimeError))
        self.assertEqual(resolve_candidates({"doi": "10.1/x"}, client), [])

    def test_acquire_tries_candidates_until_identity_matches(self):
        with patch("app.services.studio_full_text.resolve_candidates",
                   return_value=["https://a/1.pdf", "https://a/2.pdf"]), \
             patch("app.services.studio_full_text.download_open_pdf",
                   side_effect=[FullTextError("not_pdf"), b"%PDF-ok"]) as download, \
             patch("app.services.studio_full_text.matches_publication", return_value=True):
            self.assertEqual(acquire_full_text({"title": "T"}, 10, object()), b"%PDF-ok")
        self.assertEqual(download.call_count, 2)

    def test_acquire_rejects_when_no_candidate_matches_identity(self):
        with patch("app.services.studio_full_text.resolve_candidates", return_value=["https://a/1.pdf"]), \
             patch("app.services.studio_full_text.download_open_pdf", return_value=b"%PDF-wrong"), \
             patch("app.services.studio_full_text.matches_publication", return_value=False):
            with self.assertRaisesRegex(FullTextError, "publication_identity_mismatch"):
                acquire_full_text({"title": "T"}, 10, object())

    def test_acquire_without_candidates_reports_no_candidate(self):
        with patch("app.services.studio_full_text.resolve_candidates", return_value=[]):
            with self.assertRaisesRegex(FullTextError, "no_candidate"):
                acquire_full_text({"title": "T"}, 10, None)

    def test_doi_without_direct_oa_pdf_resolves_via_unpaywall(self):
        # Regression (RL-DOVS): a DOI with no OpenAlex OA PDF must not be permanently
        # unavailable when an open copy exists elsewhere.
        record = {"id": "doi:rldovs", "title": "RL-DOVS", "doi": "10.1109/lra.2020.1234567", "sources": ["OpenAlex"]}
        signed = attach_full_text_grants([record], "reader", SECRET)[0]
        self.assertIn("full_text_grant", signed)
        grant = open_grant(signed["full_text_grant"], "reader", SECRET)
        self.assertIsNone(grant["url"])
        client = SimpleNamespace(crossref_email="r@example.org", json=Mock(return_value={
            "doi": "10.1109/lra.2020.1234567",
            "best_oa_location": {"url_for_pdf": "https://repo.example/rldovs.pdf"}}))
        with patch("app.services.studio_full_text.download_open_pdf", return_value=b"%PDF-data") as download, \
             patch("app.services.studio_full_text.matches_publication", return_value=True):
            self.assertEqual(acquire_full_text(grant, 10, client), b"%PDF-data")
        download.assert_called_once_with("https://repo.example/rldovs.pdf", 10)

    def test_arxiv_identifier_derived_from_doi_or_landing(self):
        self.assertEqual(arxiv_id("10.48550/arXiv.2401.01234", None), "2401.01234")
        self.assertEqual(arxiv_id("10.1/other", "https://arxiv.org/abs/2401.01234"), "2401.01234")
        self.assertIsNone(arxiv_id("10.1/other", "https://journal.example/paper"))

    def test_rejects_unsafe_destinations_and_private_dns_answers(self):
        for url in ("http://publisher.org/p.pdf", "https://127.0.0.1/p.pdf",
                    "https://publisher.org:8443/p.pdf", "https://name@publisher.org/p.pdf"):
            with self.subTest(url=url), self.assertRaises(FullTextError):
                _destination(url)
        local = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]
        global_ip = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        with patch("app.services.studio_full_text.socket.getaddrinfo", return_value=global_ip + local):
            with self.assertRaisesRegex(FullTextError, "unsafe_address"):
                _destination("https://publisher.org/p.pdf")
        with patch("app.services.studio_full_text.socket.getaddrinfo", return_value=global_ip):
            self.assertEqual(_destination("https://publisher.org/p.pdf"), ("publisher.org", "93.184.216.34", "/p.pdf"))

    def test_checked_redirect_and_streaming_size_limit(self):
        response = Mock(status=302)
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.getheader.return_value = "https://localhost/private"
        connection = Mock()
        connection.getresponse.return_value = response
        with patch("app.services.studio_full_text._destination", side_effect=[
            ("publisher.org", "93.184.216.34", "/p.pdf"), FullTextError("unsafe_address"),
        ]), patch("app.services.studio_full_text.http.client.HTTPSConnection", return_value=connection) as https:
            with self.assertRaisesRegex(FullTextError, "unsafe_address"):
                download_open_pdf("https://publisher.org/p.pdf", 20)
            https.assert_called_once()
        response.status = 200
        response.getheader.side_effect = lambda name, default=None: "application/pdf" if name == "Content-Type" else default
        response.read1.return_value = b"%PDF-" + b"x" * 16
        with patch("app.services.studio_full_text._destination", return_value=("publisher.org", "93.184.216.34", "/p.pdf")), \
             patch("app.services.studio_full_text.http.client.HTTPSConnection", return_value=connection):
            with self.assertRaisesRegex(FullTextError, "too_large"):
                download_open_pdf("https://publisher.org/p.pdf", 20)

    @requires_sample_pdf

    def test_downloaded_publication_must_match_the_grant(self):
        data = SAMPLE_PDF.read_bytes()
        self.assertTrue(matches_publication(data, SAMPLE_IDENTITY))
        self.assertFalse(matches_publication(data, {**SAMPLE_IDENTITY, "doi": "10.1234/different"}))
        self.assertFalse(matches_publication(b"HTML", SAMPLE_IDENTITY))

    @requires_sample_pdf

    def test_approved_owner_batch_ingests_and_reports_unavailable(self):
        app = FastAPI()
        app.include_router(router)
        identity = {**SAMPLE_IDENTITY, "id": "doi:sample", "pdf_url": "https://publisher.org/a.pdf", "sources": ["OpenAlex"]}
        signed = attach_full_text_grants([identity], "owner", SECRET)[0]
        sources = [{"id": "a", "registryId": signed["id"], "fullTextGrant": signed["full_text_grant"]},
                   {"id": "b", "registryId": signed["id"], "fullTextGrant": signed["full_text_grant"]}]
        project = {"approved": ["a", "b"], "candidates": sources}
        app.state.studio_repository = SimpleNamespace(find=AsyncMock(return_value={"project": project, "version": 4}))
        app.state.paper_repository = SimpleNamespace(find_by_hash=AsyncMock(return_value=None),
            find_by_studio_record=AsyncMock(return_value=None), update=AsyncMock())
        app.state.ingestion_service = object()
        app.state.upload_lock = object()
        app.dependency_overrides[get_current_user] = lambda: UserResponse(id="owner", email="reader@example.org", role="user")
        settings = SimpleNamespace(cors_origins=[], session_signing_secret=SECRET, max_pdf_size_mb=10)
        with TestClient(app) as client, patch("app.routers.studio.get_settings", return_value=settings), \
             patch("app.routers.studio.acquire_evidence", side_effect=[
                 AcquiredEvidence("pdf", SAMPLE_PDF.read_bytes(), "OpenAlex", "page", "publisher.org"),
                 FullTextError("unavailable")]) as fetch, \
             patch("app.routers.studio.upload_paper", new_callable=AsyncMock) as ingest:
            ingest.return_value = SimpleNamespace(paper=SimpleNamespace(id="indexed", status="ready"))
            path = f"/api/v1/studio/projects/{uuid4()}/acquire"
            self.assertEqual(client.post(path, json={"version": 3, "source_ids": ["a"]}).status_code, 409)
            self.assertEqual(client.post(path, json={"version": 4, "source_ids": ["unapproved"]}).status_code, 403)
            fetch.assert_not_called()
            result = client.post(path, json={"version": 4, "source_ids": ["a", "b"]})
        self.assertEqual(result.status_code, 200)
        statuses = {row["source_id"]: row["status"] for row in result.json()["sources"]}
        self.assertEqual(statuses, {"a": "evidence_indexed", "b": "full_text_unavailable"})
        ingest.assert_awaited_once()
        app.state.paper_repository.update.assert_awaited_once_with("owner", "indexed", studio_open_record="doi:sample")


class PreparationTests(unittest.TestCase):
    def setUp(self):
        self.project = {"id": "p", "topic": "Soil carbon in restored grasslands", "paperType": "Review",
                        "approved": ["source", "metadata"], "candidates": [
                            {"id": "source", "paperId": "pdf"}, {"id": "metadata", "abstract": "Metadata alone."},
                        ]}
        self.owned = {"pdf": {"_id": "pdf", "file_hash": "version-1", "updated_at": datetime.now(timezone.utc)}}
        self.chunk = SimpleNamespace(page_number=7, section="Regional carbon sampling",
                                     text="This study did not quantify carbon below twenty centimeters. "
                                          "Future studies should compare deeper soil samples across restored grasslands.")

    def test_xml_only_sources_keep_their_section_locator_during_preparation(self):
        chunk = SimpleNamespace(**{**vars(self.chunk), "page_number": 0})
        with patch("app.services.studio_preparation.retrieve", return_value=([("pdf", chunk)], 0, False)):
            result = prepare(object(), "owner", self.project, self.owned, None, "operation")
        self.assertEqual(result["origin"], "indexed_evidence_only")
        for row in [*result["evidence"], *result["opportunities"]]:
            self.assertIsNone(row["page"])
            self.assertEqual(row["section"], self.chunk.section)

    def test_only_indexed_evidence_can_support_local_observations(self):
        with patch("app.services.studio_preparation.retrieve", return_value=([("pdf", self.chunk)], 0, False)):
            result = prepare(object(), "owner", self.project, self.owned, None, "operation")
        self.assertIsNone(result["plan"])
        self.assertEqual(result["model_dispatch_count"], 0)
        self.assertEqual({row["kind"] for row in result["opportunities"]}, {"Documented limitation", "Potential gap"})
        self.assertTrue(all(row["page"] == 7 and row["sourceId"] == "source" for row in result["opportunities"]))
        # Headings of the source PDF are never copied into the manuscript outline.
        self.assertNotIn("Regional carbon sampling", result["outline"])
        self.assertEqual(result["outline"][:3], ["Abstract", "Keywords", "Introduction"])
        self.assertEqual(result["outline"][-2:], ["Conclusion", "References"])
        self.assertEqual(clean_outline(["", "Introduction", "introduction", "##", " Evidence synthesis "]),
                         ["Introduction", "Evidence synthesis"])

    def test_model_plan_is_reviewable_cached_and_uses_known_evidence_only(self):
        provider = Mock(model="mock-gemini", cache_version="held-out")
        provider.prepare_plan.return_value = {
            **{field: "" for field in PLAN_FIELDS}, "objectives": "Compare depth profiles for soil carbon recovery.",
            "paperType": "Review", "outline": ["Carbon profiles by soil depth"], "evidence_ids": ["p1"],
            "opportunities": [{"description": "Would deeper sampling change estimated soil carbon recovery?",
                               "evidence_ids": ["p1"]}],
        }
        with patch("app.services.studio_preparation.retrieve", return_value=([("pdf", self.chunk)], 0, False)):
            initial = prepare(object(), "owner", self.project, self.owned, provider, "operation")
            repeated = prepare(object(), "owner", self.project, self.owned, provider, "operation")
            provider.prepare_plan.return_value["evidence_ids"] = ["invented"]
            invalid = prepare(object(), "different-owner", self.project, self.owned, provider, "operation")
        self.assertEqual(initial["origin"], "ai_review_required")
        self.assertEqual((initial["model_dispatch_count"], repeated["model_dispatch_count"]), (1, 0))
        self.assertEqual(initial["opportunities"][-1]["page"], 7)
        self.assertIsNone(invalid["plan"])
        self.assertNotIn("objectives", self.project)


class SavedPlanTests(PreparationTests):
    """A completed plan is reused after the short in-memory cache is gone (a restart, or a reopen minutes later)."""

    class Store:
        def __init__(self):
            self.rows = {}

        def get(self, key):
            return self.rows.get(key)

        def put(self, key, plan):
            self.rows[key] = plan

    def provider(self):
        provider = Mock(model="mock-plan", cache_version="saved-plan-test")
        provider.prepare_plan.return_value = {
            **{field: "" for field in PLAN_FIELDS}, "objectives": "Compare depth profiles for soil carbon recovery.",
            "paperType": "Review", "outline": ["Carbon profiles by soil depth"], "evidence_ids": ["p1"],
            "opportunities": [{"description": "Would deeper sampling change estimated soil carbon recovery?",
                               "evidence_ids": ["p1"]}]}
        return provider

    def test_a_saved_plan_is_restored_without_a_model_call_after_the_memory_cache_is_emptied(self):
        from app.services import studio_preparation
        store, provider = self.Store(), self.provider()
        with patch("app.services.studio_preparation.retrieve", return_value=([("pdf", self.chunk)], 0, False)):
            first = prepare(object(), "owner", self.project, self.owned, provider, "operation", store)
            studio_preparation._cache._items.clear()  # a backend restart
            reopened = prepare(object(), "owner", self.project, self.owned, provider, "operation", store)
        self.assertEqual((first["model_dispatch_count"], reopened["model_dispatch_count"]), (1, 0))
        self.assertEqual(provider.prepare_plan.call_count, 1)
        self.assertEqual(reopened["plan"], first["plan"])
        self.assertEqual(reopened["outline"], first["outline"])

    def test_changed_inputs_do_not_reuse_a_saved_plan(self):
        from app.services import studio_preparation
        store, provider = self.Store(), self.provider()
        with patch("app.services.studio_preparation.retrieve", return_value=([("pdf", self.chunk)], 0, False)):
            prepare(object(), "owner", self.project, self.owned, provider, "operation", store)
            studio_preparation._cache._items.clear()
            changed = {**self.project, "topic": "Soil carbon in grazed grasslands"}
            prepare(object(), "owner", changed, self.owned, provider, "operation", store)
            newer = {"pdf": {**self.owned["pdf"], "file_hash": "version-2"}}
            prepare(object(), "owner", self.project, newer, provider, "operation", store)
            prepare(object(), "another-owner", self.project, self.owned, provider, "operation", store)
        self.assertEqual(provider.prepare_plan.call_count, 4)


# Separate from the original reference-topics threshold calibration set.
HOLDOUT = [
    ("computer science", "Retrieval augmented language generation hallucination detection",
     "Detecting factual hallucinations in retrieval augmented generation", "Language models grounded in retrieved passages are evaluated for unsupported statements.",
     "Physical activity and depression in adults", "A review compares exercise frequency with changes in depressive symptoms."),
    ("medicine", "Ambulatory blood pressure monitoring for hypertension diagnosis",
     "Home and ambulatory pressure measurements for diagnosing hypertension", "Repeated blood pressure readings reveal masked hypertension in outpatient visits.",
     "Pressure sensor monitoring in ambulatory robots", "Sensors measure hydraulic pressure in robotic legs during locomotion."),
    ("engineering", "Corrosion of steel reinforcement in chloride exposed concrete",
     "Chloride induced corrosion of steel rebar in reinforced concrete", "The study measures rebar corrosion rates during saltwater exposure.",
     "Concrete reinforcement learning benchmarks", "A machine learning evaluation uses concrete tasks to benchmark reinforcement learning."),
    ("biology", "Bee pollinator visitation in native wildflower meadows",
     "Bee visitation patterns in restored wildflower meadows", "Pollinator observations compared floral visits by native bees along meadow transects.",
     "Bee algorithm scheduling in floral distribution networks", "An artificial bee colony optimization algorithm routes flower shipments."),
    ("economics", "Housing rent responses to minimum wage increases",
     "Housing rents after local minimum wage increases", "Municipal policy changes are used to estimate effects of higher wages on rent.",
     "Minimum material requirements for modular housing", "Engineers estimate minimum structural reinforcement for low-rise housing."),
    ("environment", "Urban tree canopy and summertime surface temperature",
     "Cooling from urban tree canopy across neighborhoods in summer", "Satellite observations compare urban surface temperature with tree cover.",
     "Canopy temperature and flowering in greenhouse tree crops", "Temperature exposure and phenology are measured in managed greenhouse trees."),
    ("social sciences", "Language barriers and immigrant access to municipal services",
     "Immigrant access to municipal services through language assistance", "Interviews examine translation barriers in public service offices.",
     "Programming language barriers in municipal service APIs", "A technical comparison evaluates software language compatibility in city data services."),
]


@unittest.skipUnless(Path("storage/models/all-MiniLM-L6-v2/onnx/model.onnx").is_file(), "Offline MiniLM required")
class HeldOutRankingTests(unittest.TestCase):
    def test_unseen_abstracts_and_owned_library_decoys(self):
        embeddings = LocalEmbeddings(Path("storage/models"))
        def record(identifier, title, abstract, **extra):
            return {"id": identifier, "title": title, "abstract": abstract, "status": "library_record",
                    "authors": [], "sources": [], **extra}
        legacy_decoys = 0
        for domain, topic, positive, abstract, decoy, distractor in HOLDOUT:
            with self.subTest(domain=domain):
                candidates = [record("related", positive, abstract), record("owned-decoy", decoy, distractor, paper_id="mine")]
                before = rank(candidates, StudioSearch(topic=topic))
                legacy_decoys += any(row["id"] == "owned-decoy" for row in before)
                result, state = screen_literature({"title": topic, "passages": []}, candidates, embeddings, "held-out")
                self.assertEqual(state, "complete")
                self.assertEqual([row["id"] for row in result], ["related"])
                self.assertTrue(result[0]["relevance_terms"])
        self.assertGreaterEqual(legacy_decoys, 5)

    def test_new_and_reference_followup_use_same_pipeline_for_all_pages_and_registry_cache(self):
        from app.routers.discovery import router as discovery
        from app.routers.papers import get_paper_repository
        from app.services.paper_discovery import AcademicClient, PaperDiscoveryService
        from test_studio_discovery import crossref, provider_responses

        _, topic, title, abstract, decoy, distractor = HOLDOUT[0]
        related = {**crossref(title, "10.1234/retrieval"), "abstract": abstract}
        irrelevant = {**crossref(decoy, "10.1234/exercise"), "abstract": distractor}
        app = FastAPI()
        app.include_router(discovery)
        app.state.discovery_service = PaperDiscoveryService(AcademicClient())
        app.state.ingestion_service = SimpleNamespace(embeddings=LocalEmbeddings(Path("storage/models")))
        repo = SimpleNamespace(list_for_user=AsyncMock(return_value=[
            {"_id": "private-exercise", "filename": decoy,
             "publication_identity": {"title": decoy, "abstract": distractor}},
        ]))
        app.dependency_overrides[get_paper_repository] = lambda: repo
        app.dependency_overrides[get_current_user] = lambda: UserResponse(id="a", email="a@example.org", role="user")
        with TestClient(app) as client, patch("app.services.paper_discovery.requests.get",
                                             side_effect=provider_responses([related, irrelevant])) as dispatch:
            pages = [
                client.post("/api/v1/discovery/studio", json={"topic": topic, "page": 1}),
                client.post("/api/v1/discovery/studio", json={"topic": topic, "page": 2, "semantic": True}),
                client.post("/api/v1/discovery/studio", json={"topic": topic, "page": 1, "semantic": True}),
            ]
        self.assertEqual([page.status_code for page in pages], [200, 200, 200])
        self.assertEqual([[row["title"] for row in page.json()["results"]] for page in pages], [[title]] * 3)
        self.assertEqual([page.json()["dispatch_count"] for page in pages], [3, 3, 0])  # Crossref + two OpenAlex queries
        self.assertEqual(dispatch.call_count, 6)  # two pages x three queries; the repeat is cached

    def test_fixed_ranker_on_separate_holdout(self):
        # Designed after the topic-only gate was fixed. These pairs are not threshold-tuning examples.
        cases = [
            ("Sparse mixture of experts routing in multilingual language models",
             "Routing multilingual tokens in sparse mixture of experts language models", "The benchmark compares gating across languages.",
             "Multilingual expert routing in customer contact centers", "Operations teams schedule agents for incoming calls."),
            ("Continuous glucose monitoring in gestational diabetes",
             "Glucose monitoring for managing gestational diabetes", "Sensor readings track glycemic control during pregnancy.",
             "Continuous glucose monitoring in food fermentation", "Industrial glucose sensors track sugar consumption during brewing."),
            ("Thermal fatigue of solder joints in semiconductor packaging",
             "Temperature cycling and solder joint fatigue in semiconductor packages", "Repeated heating produced cracks in solder connections.",
             "Thermal fatigue in industrial shift workers", "Researchers evaluated heat exposure and reported exhaustion during shifts."),
            ("Mycorrhizal fungi and phosphorus uptake in wheat roots",
             "Phosphorus acquisition by mycorrhizal wheat root systems", "Fungal colonization changes nutrient absorption by wheat seedlings.",
             "Phosphorus uptake by iron oxide filters", "The filters removed phosphorus from municipal wastewater."),
            ("Central bank independence and inflation expectations",
             "Inflation expectations and central bank institutional independence", "Survey estimates link monetary governance with expected inflation.",
             "Independence expectations in central bank workplace teams", "The case study describes employee autonomy at a financial institution."),
            ("Microplastic transport from rivers into coastal sediment",
             "River-borne microplastics accumulating in coastal sediments", "Field measurements track plastic particles from rivers to estuary deposits.",
             "River sediment transport after bridge construction", "Hydraulic modeling estimates mineral sediment movement at bridge piers."),
            ("Tenant eviction and residential displacement among low income families",
             "Eviction and residential displacement of low income renters", "Household interviews describe forced moves after eviction proceedings.",
             "Tenant eviction policies in multitenant cloud deployments", "The system removes tenants from a pool of execution environments."),
        ]
        embeddings = LocalEmbeddings(Path("storage/models"))
        for topic, positive, abstract, negative, distractor in cases:
            with self.subTest(topic=topic):
                records = [{"id": key, "title": title, "abstract": text}
                           for key, title, text in (("positive", positive, abstract), ("negative", negative, distractor))]
                result, _ = screen_literature({"title": topic, "passages": []}, records, embeddings, "fixed-holdout")
                self.assertEqual([row["id"] for row in result], ["positive"])


class LandingPageTests(unittest.TestCase):
    def test_only_declared_citation_pdf_url_is_used(self):
        from app.services.studio_full_text import landing_pdf_urls
        page = (b'<html><head><meta name="citation_title" content="T">'
                b'<meta content="/article/download/5/9" name="citation_pdf_url">'
                b'<a href="/other.pdf">other</a></head></html>')
        with patch("app.services.studio_full_text._fetch", return_value=(page, "text/html")):
            self.assertEqual(landing_pdf_urls("https://journal.example/article/view/5"),
                             (["https://journal.example/article/download/5/9"], None))
        with patch("app.services.studio_full_text._fetch", return_value=(b"<html><a href='/x.pdf'>x</a></html>", "text/html")):
            self.assertEqual(landing_pdf_urls("https://journal.example/a"), ([], "no_pdf_link"))
        with patch("app.services.studio_full_text._fetch", side_effect=FullTextError("access_refused")):
            self.assertEqual(landing_pdf_urls("https://journal.example/a"), ([], "access_refused"))


class PublicationMatchTests(unittest.TestCase):
    TITLE = "Role of Precision Agriculture and AI in Improving Crop Productivity"

    def check(self, identity, grant):
        from app.services.studio_full_text import matches_publication
        with patch("app.services.studio_full_text.extract_identity_input", return_value=identity):
            return matches_publication(b"%PDF-x", grant)

    def test_masthead_title_falls_back_to_the_complete_title_on_the_front_page(self):
        identity = {"first": "Journal of Science Innovations\n" + self.TITLE + "\nA. Author, B. Author", "text": "",
                    "layout_title": "Journal of Science Innovations", "metadata_title": ""}
        self.assertTrue(self.check(identity, {"title": self.TITLE, "doi": None}))
        self.assertFalse(self.check(identity, {"title": self.TITLE + " in Rice", "doi": None}))
        self.assertFalse(self.check(identity, {"title": "AI in Crops", "doi": None}))  # too short to rely on

    def test_printed_doi_conflict_always_rejects(self):
        identity = {"first": self.TITLE + "\nDOI: 10.1000/v4i1p101", "text": "", "layout_title": self.TITLE, "metadata_title": ""}
        self.assertFalse(self.check(identity, {"title": self.TITLE, "doi": "10.1000/v4i2p101"}))

    def test_title_label_is_ignored(self):
        identity = {"first": "TITLE " + self.TITLE, "text": "", "layout_title": "TITLE " + self.TITLE, "metadata_title": ""}
        self.assertTrue(self.check(identity, {"title": self.TITLE, "doi": None}))


class PlanCleaningTests(unittest.TestCase):
    def test_truncated_echo_keeps_the_authors_text_and_meta_talk_is_cleared(self):
        from app.services.studio_preparation import clean_plan
        questions = "How effective are AI algorithms in detecting crop diseases?\nWhich models predict crop yields best?"
        plan = {"domain": "Agricultural Science", "problem": "Crop disease detection with AI.",
                "objectives": "To analyze AI for crop disease detection and yield", "researchQuestions": questions[:70],
                "direction": "Agricultural Science", "assumptions": "The user's requirements are provided and I must use them.",
                "unknowns": "", "contribution": "A synthesis of AI methods for crop monitoring."}
        inputs = {"objectives": "To analyze AI for crop disease detection and yield prediction in precision agriculture.",
                  "researchQuestions": questions}
        cleaned, cleared = clean_plan(dict(plan), inputs)
        self.assertEqual(cleaned["objectives"], inputs["objectives"])
        self.assertEqual(cleaned["researchQuestions"], questions)
        self.assertEqual((cleaned["direction"], cleaned["assumptions"]), ("", ""))
        self.assertEqual(sorted(cleared), ["assumptions", "direction"])
        self.assertEqual(cleaned["contribution"], plan["contribution"])

    def test_compact_context_shortens_on_a_boundary(self):
        from app.providers.groq_studio import shorten
        text = "How effective are AI algorithms in detecting crop diseases? " * 10
        short = shorten(text, 160)
        self.assertTrue(short.endswith("?"))
        self.assertLessEqual(len(short), 160)


class SavedPlansStoreTests(unittest.TestCase):
    """The durable plan store is called from the preparation worker thread against an async collection."""

    class AsyncCollection:
        def __init__(self):
            self.rows = {}

        async def find_one(self, query):
            row = self.rows.get(query["_id"])
            return row if row and row["owner_id"] == query["owner_id"] and row["kind"] == query["kind"] else None

        async def update_one(self, query, update, *, upsert):
            assert upsert is True
            self.rows[query["_id"]] = {"_id": query["_id"], **update["$set"]}

    def test_a_plan_written_from_a_worker_thread_is_read_back_only_by_its_owner(self):
        import anyio
        from app.routers.studio import SavedPlans
        collection = self.AsyncCollection()
        key = ("studio_plan_v1", "owner", "project", "model", "v1", "fingerprint")
        plan = {"objectives": "Compare outcomes.", "outline": ["Introduction"]}

        async def scenario():
            await anyio.to_thread.run_sync(SavedPlans(collection, "owner").put, key, plan)
            mine = await anyio.to_thread.run_sync(SavedPlans(collection, "owner").get, key)
            theirs = await anyio.to_thread.run_sync(SavedPlans(collection, "someone-else").get, key)
            return mine, theirs

        mine, theirs = anyio.run(scenario)
        self.assertEqual(mine, plan)
        self.assertIsNone(theirs)
        self.assertIsNone(SavedPlans(None, "owner").get(key))


class ConcurrentPreparationTests(unittest.TestCase):
    def test_a_second_preparation_waits_for_the_running_one_instead_of_running_alongside_it(self):
        import asyncio
        from uuid import uuid4
        from app.routers import studio
        running, overlaps, order = 0, [], []

        async def slow(project_id, body, request, user):
            nonlocal running
            running += 1
            overlaps.append(running)
            order.append("start")
            await asyncio.sleep(0.05)
            running -= 1
            order.append("end")
            return {"ok": True}

        user = SimpleNamespace(id="owner")
        project = uuid4()

        async def scenario():
            with patch.object(studio, "_prepare_research", slow):
                return await asyncio.gather(*(studio.prepare_research(project, None, None, user) for _ in range(3)))

        results = asyncio.run(scenario())
        self.assertEqual(results, [{"ok": True}] * 3)
        self.assertEqual(max(overlaps), 1)
        self.assertEqual(order, ["start", "end"] * 3)
