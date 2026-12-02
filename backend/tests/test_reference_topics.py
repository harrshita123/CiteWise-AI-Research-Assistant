import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.dependencies import get_current_user
from app.models import UserResponse
from app.providers.embeddings import LocalEmbeddings
from app.providers.gemini_reference_topics import GeminiReferenceTopics
from app.routers.studio import router
from app.services.demo_research import EXTERNAL_SOURCES, SAMPLE_IDENTITY, SAMPLE_PDF
from app.services.reference_topics import ReferenceCache, gather_context, recommend_reference, screen_directions, screen_literature
from app.services.studio_writing import WritingProviderError
from tests.fixture_guard import requires_sample_pdf


def chunk(section, text, page):
    return SimpleNamespace(section=section, text=text, page_number=page)


def record(id, title, abstract=""):
    return {"id": id, "title": title, "abstract": abstract, "authors": [], "status": "unverified", "sources": ["Crossref"]}


CASES = [
    ("AI", "Transformer models for low-resource machine translation",
     "We evaluate whether multilingual attention improves translation accuracy when bilingual training corpora are scarce.",
     "Cross-lingual attention for translation with scarce parallel corpora",
     "The authors evaluated multilingual neural translation in twelve languages with limited bilingual text.",
     "Insulation faults in oil-filled transformer models",
     "Transformer temperature and dielectric strength were measured under electrical loads in power substations."),
    ("medicine", "Major depression after pregnancy and postpartum psychotherapy",
     "The objective was to assess counseling for depressive symptoms among mothers after childbirth.",
     "Counseling interventions for postpartum depressive disorders",
     "A clinical comparison examined psychotherapy outcomes for mothers with depression following childbirth.",
     "Postpartum economic depression and regional consumer demand",
     "Household credit and spending during a regional economic depression were assessed around maternity benefit reforms."),
    ("biology", "Gene expression in drought-stressed Arabidopsis leaves",
     "We investigate transcriptional changes in Arabidopsis seedlings facing dehydration and examine plant stress genes.",
     "Transcriptional regulation of water stress in Arabidopsis",
     "RNA sequencing identified drought-responsive transcripts in leaves and seedlings following water deprivation.",
     "Facial expression under drought-related uncertainty",
     "Behavioral experiments evaluated recognition of emotional expressions in televised interviews about drought."),
    ("engineering", "Crack growth and fatigue in welded aluminum bridge joints",
     "We compare fatigue crack propagation under cyclic mechanical loading in welded aluminum specimens.",
     "Cyclic fracture of aluminum welds under variable traffic loading",
     "Material fatigue and crack propagation were quantified in welded lightweight bridge components.",
     "Driver fatigue during bridge construction shifts",
     "Shift duration and perceived fatigue were measured with diaries from aluminum bridge maintenance crews."),
    ("economics", "Monetary policy shocks and business investment",
     "The objective was to estimate how unexpected interest rate changes affect corporate investment.",
     "Firm capital spending after unexpected central bank rate changes",
     "An empirical analysis measures the investment response to central bank monetary policy surprises.",
     "Electrical shocks from business district power equipment",
     "Researchers surveyed industrial exposure to accidental shocks while equipment was replaced under investment programs."),
    ("social sciences", "Intergenerational social mobility and parental education",
     "We investigate how parental education affects the occupational mobility of children across generations.",
     "Parental schooling and intergenerational occupational attainment",
     "Household records were used to estimate how parental schooling predicts children's occupational outcomes.",
     "Social mobility analytics for bus rider education programs",
     "Mobile ticketing data measure the movement of bus riders enrolled in public transport information programs."),
]

COAST_TITLE = "Coastal marsh restoration and stormwater retention"
COAST = [
    chunk("Introduction", "We investigate whether restoring coastal marshes reduces downstream flood peaks during storms.", 1),
    chunk("Methods", "Field surveys compared sediment traps and tidal exposure across sites.", 3),
    chunk("Results", "Peak discharge declined under dense vegetation across restored wetlands.", 5),
    chunk("Limitations", "Limited sediment monitoring excluded winter flooding events.", 7),
]
COAST_SOURCE = record("wetland", "Seasonal flood retention in restored coastal wetlands",
                      "Storm surges and peak flow were compared in winter and summer salt marshes.")
PAPER = {"_id": "reference", "publication_identity": {"doi": "10.1234/a"}}


def response(data, finish="STOP"):
    return {"candidates": [{"finishReason": finish, "content": {"parts": [{"text": json.dumps(data)}]}}],
            "usageMetadata": {"promptTokenCount": 600, "candidatesTokenCount": 250}}


def topic(**updates):
    item = {"topic": "Winter flood retention across restored and unrestored salt marshes",
            "evidence_ids": ["p1", "r1"], "paper_type": "Comparative",
            "gap": "How does flood retention vary in winter?",
            "relevance": "Connects salt marsh restoration with seasonal flood retention.",
            "approach": "Compare peak flow across matched restored and unrestored marshes.",
            "contribution": "A seasonal comparison of flood retention under different restoration conditions.",
            "evidence_limitations": "The original marsh study did not monitor winter flooding."}
    return {**item, **updates}


class ReferenceTopicsTests(unittest.TestCase):
    def test_explicit_method_followup_can_pass_when_research_objectives_differ(self):
        context = {"title": "Pulse-Profiling: Monitoring hydraulic transients", "passages": [
            {"role": "objective", "text": "The experiment measures transients during valve closure."}
        ]}
        records = [
            record("followup", "Estimating prediction uncertainty in pipelines",
                   "Profiling is common in pipelines. We compare our uncertainty estimates with pulse profiling."),
            record("unrelated", "Profiling pipeline uncertainty",
                   "Profiling is common in pipelines. We estimate uncertainty under rare pressure changes."),
        ]
        embeddings = SimpleNamespace(embed=Mock(return_value=[[1, 0], [0, 1], [.8, .6], [.8, .6]]))
        rows, status = screen_literature(context, records, embeddings, "method-followup")
        self.assertEqual(status, "complete")
        self.assertEqual([row["id"] for row in rows], ["followup"])

    def test_context_keeps_section_roles_pages_and_ignores_bibliography(self):
        context = gather_context(COAST_TITLE, "", [*COAST, chunk("References", "Reference material is not primary evidence.", 9)])
        self.assertIn(("objective", 1), {(item["role"], item["page"]) for item in context["passages"]})
        self.assertIn(("limitations", 7), {(item["role"], item["page"]) for item in context["passages"]})
        self.assertNotIn(9, {item["page"] for item in context["passages"]})

    @unittest.skipUnless(Path("storage/models/all-MiniLM-L6-v2/onnx/model.onnx").is_file(), "Local MiniLM checkpoint needed")
    def test_semantic_benchmark_on_six_domains(self):
        embeddings = LocalEmbeddings(Path("storage/models"))
        for domain, title, objective, positive, abstract, decoy, decoy_abstract in CASES:
            with self.subTest(domain=domain):
                context = gather_context(title, "", [chunk("Introduction", objective, 1)])
                rows, status = screen_literature(context, [record("negative", decoy, decoy_abstract),
                                                          record("positive", positive, abstract)], embeddings, "benchmark")
                self.assertEqual(status, "complete")
                self.assertEqual([item["id"] for item in rows], ["positive"])

    @unittest.skipUnless(Path("storage/models/all-MiniLM-L6-v2/onnx/model.onnx").is_file(), "Local MiniLM checkpoint needed")
    @requires_sample_pdf
    def test_reference_endpoint_reads_a_published_pdf_and_screens_registry_candidates(self):
        app = FastAPI()
        app.include_router(router)
        app.state.studio_repository = object()
        app.state.discovery_service = object()
        app.state.paper_repository = SimpleNamespace(
            find=AsyncMock(return_value={"_id": "published", "status": "needs_review", "publication_identity": SAMPLE_IDENTITY}),
            list_for_user=AsyncMock(return_value=[]),
        )
        app.state.ingestion_service = SimpleNamespace(
            settings=SimpleNamespace(max_pdf_pages=100, max_pdf_characters=200_000),
            read_original=Mock(return_value=SAMPLE_PDF.read_bytes()),
            embeddings=LocalEmbeddings(Path("storage/models")),
        )
        app.dependency_overrides[get_current_user] = lambda: UserResponse(id="reader", email="reader@example.org", role="user")
        related = [{**record(item["id"], item["title"]), "landing_url": item["url"]} for item in EXTERNAL_SOURCES]
        decoy = record("negative", "Continuous universe models and curvature in cosmology",
                       "The spatial curvature of a continuous universe was estimated from measurements of its expansion.")
        with patch("app.services.reference_topics.recommend", return_value={
            "results": [*related, decoy], "provider_errors": {}, "dispatch_count": 2,
        }), TestClient(app) as client:
            result = client.get("/api/v1/studio/projects/reference-topics/published")
        self.assertEqual(result.status_code, 200)
        payload = result.json()
        self.assertEqual([row["id"] for row in payload["literature"]], ["e1", "e2"])
        self.assertEqual(payload["literature"][0]["landing_url"], EXTERNAL_SOURCES[0]["url"])
        self.assertEqual(payload["origin"], "literature_only")
        self.assertEqual(payload["model_dispatch_count"], 0)
        app.state.ingestion_service.read_original.assert_called_once()

    def test_discovery_filters_reference_and_shows_literature_without_a_model(self):
        embeddings = Mock()
        embeddings.embed.side_effect = lambda texts: [[1, 0] for _ in texts]
        with patch("app.services.reference_topics.recommend", return_value={
            "results": [{"id": "original", "paper_id": "reference", "title": "Original"},
                        {"id": "duplicate", "doi": "10.1234/a", "title": "Other version"}, COAST_SOURCE],
            "provider_errors": {"openalex": "rate limited"}, "dispatch_count": 2,
        }) as discover:
            result = recommend_reference(object(), gather_context(COAST_TITLE, "", COAST), [], PAPER, "operation",
                                         embeddings=embeddings)
        self.assertTrue(discover.call_args.kwargs["semantic_candidates"])
        self.assertEqual([row["id"] for row in result["literature"]], ["wetland"])
        self.assertEqual(result["model_dispatch_count"], 0)
        self.assertEqual(result["directions"], [])
        self.assertEqual(result["origin"], "literature_only")
        self.assertEqual(result["provider_errors"], {"openalex": "rate limited"})

    def test_missing_embeddings_does_not_show_unscreened_sources(self):
        rows, status = screen_literature(gather_context(COAST_TITLE, "", COAST), [COAST_SOURCE], None, "operation")
        self.assertEqual((rows, status), ([], "embeddings_unavailable"))

    def test_filename_only_reference_does_not_dispatch_academic_queries(self):
        with patch("app.services.reference_topics.recommend") as discover:
            result = recommend_reference(object(), gather_context("Private draft filename", "", COAST),
                                         [], PAPER, "operation", has_bibliographic_title=False)
        discover.assert_not_called()
        self.assertEqual(result["dispatch_count"], 0)
        self.assertEqual(result["ranking"], "no_candidates")

    def test_ollama_topics_use_indexed_context_in_one_model_call(self):
        context = gather_context(COAST_TITLE, "", COAST)
        provider = Mock(name="local topic generator")
        provider.name = "Ollama"
        provider.suggest.return_value = [{"topic": "Seasonal marsh restoration and downstream flood peaks"}]
        with patch("app.services.reference_topics.recommend", return_value={
            "provider_errors": {}, "dispatch_count": 2, "results": [COAST_SOURCE],
        }), patch("app.services.reference_topics.screen_literature", return_value=([COAST_SOURCE], "ranked")), \
                patch("app.services.reference_topics.screen_directions", side_effect=lambda items, *_: items):
            result = recommend_reference(object(), context, [], PAPER, "operation", provider=provider, embeddings=Mock())
        provider.analyze.assert_not_called()
        provider.suggest.assert_called_once()
        self.assertEqual(provider.suggest.call_args.args[0]["passages"], context["passages"])
        self.assertEqual(result["model_dispatch_count"], 1)
        self.assertEqual(result["origin"], "ai")

    def test_known_citation_ids_do_not_override_semantic_mismatch(self):
        embeddings = Mock()
        embeddings.embed.return_value = [[1, 0], [1, 0], [0, 1]]
        direction = {"topic": topic()["topic"], "evidence": [{"text": COAST[0].text}], "sources": [COAST_SOURCE]}
        self.assertEqual(screen_directions([direction], embeddings, "operation"), [])

    def test_route_denies_another_owners_pdf(self):
        app = FastAPI()
        app.include_router(router)
        app.state.studio_repository = object()
        app.state.paper_repository = SimpleNamespace(find=AsyncMock(return_value=None))
        app.dependency_overrides[get_current_user] = lambda: UserResponse(id="other", email="reader@example.org", role="user")
        with TestClient(app) as client:
            self.assertEqual(client.get("/api/v1/studio/projects/reference-topics/owned-pdf").status_code, 404)
        app.state.paper_repository.find.assert_awaited_once_with("other", "owned-pdf")

    def test_adapter_filters_title_copies_duplicates_and_invalid_citations(self):
        transport = Mock()
        adapter = GeminiReferenceTopics(transport)
        transport.generate_content.return_value = response({"topics": [
            topic(), topic(), topic(topic=COAST_TITLE), topic(evidence_ids=["p1", "unknown"]),
            topic(gap="This is a verified gap that has never been studied."),
        ]})
        result = adapter.suggest(gather_context(COAST_TITLE, "", COAST), [COAST_SOURCE], "operation")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["topic"], topic()["topic"])
        self.assertEqual(result[0]["gap_status"], "potential")
        self.assertEqual(result[0]["evidence"][0]["page"], 1)
        self.assertEqual(result[0]["sources"], [COAST_SOURCE])
        transport.generate_content.assert_called_once()
        self.assertEqual(transport.generate_content.call_args.args[0], adapter.model)

    def test_adapter_rejects_fabricated_quotes_and_truncated_output(self):
        transport = Mock()
        adapter = GeminiReferenceTopics(transport)
        context = gather_context(COAST_TITLE, "", COAST)
        transport.generate_content.return_value = response({"signals": [
            {"kind": "finding", "label": "Winter flood frequency", "passage_id": "p1",
             "quote": "Winter floods tripled after restoration."},
        ]})
        with self.assertRaisesRegex(WritingProviderError, "unanchored_signal"):
            adapter.analyze(context, "operation")
        transport.generate_content.return_value = response({}, "MAX_TOKENS")
        with self.assertRaisesRegex(WritingProviderError, "incomplete_structured_response"):
            adapter.suggest(context, [COAST_SOURCE], "operation")

    def test_budget_cache_invalidation_and_owner_scope(self):
        embeddings = Mock()
        embeddings.embed.side_effect = lambda texts: [[1, 0] for _ in texts]
        transport = Mock()
        adapter = GeminiReferenceTopics(transport)
        transport.generate_content.side_effect = lambda _, payload: (
            response({"signals": [{"kind": "objective", "label": "Flood peaks", "passage_id": "p1",
                                   "quote": "reduces downstream flood peaks during storms"}]})
            if "signals" in payload["generationConfig"]["responseJsonSchema"]["properties"]
            else response({"topics": [topic()]}))
        cache = ReferenceCache()
        context = gather_context(COAST_TITLE, "", COAST)
        with patch("app.services.reference_topics.recommend", return_value={
                "results": [COAST_SOURCE], "provider_errors": {}, "dispatch_count": 0}):
            def run(owner, version, requirements=""):
                return recommend_reference(object(), context, [], PAPER, "operation", provider=adapter, cache=cache,
                                           embeddings=embeddings, scope=(owner, version), requirements=requirements)
            self.assertEqual(run("a", 1)["model_dispatch_count"], 2)
            self.assertEqual(run("a", 1)["model_dispatch_count"], 0)
            self.assertEqual(run("a", 1, "Focus on winter")["model_dispatch_count"], 1)
            self.assertEqual(run("a", 2)["model_dispatch_count"], 2)
            self.assertEqual(run("b", 1)["model_dispatch_count"], 2)
        self.assertEqual(transport.generate_content.call_count, 7)


class SimilarPaperGroundingTests(unittest.TestCase):
    def test_local_topic_context_keeps_aim_method_and_limitation_and_the_paper_structure(self):
        from app.providers.gemini_reference_topics import indexed_topic_passages, reference_structure
        rows = [{"id": f"p{index}", "role": role, "section": section, "page": index, "text": f"{role} passage " * 10}
                for index, (role, section) in enumerate([
                    ("background", "1 Introduction"), ("subject", "2 Related Work"), ("findings", "5 Results"),
                    ("abstract", "Abstract"), ("methods", "3 Method"), ("findings", "6 Discussion"),
                    ("limitations", "7 Limitations"), ("objective", "1 Introduction")], 1)]
        context = {"title": "Reference", "passages": rows}
        roles = [row["role"] for row in indexed_topic_passages(context)]
        self.assertEqual(roles, ["objective", "methods", "limitations", "findings", "background"])
        self.assertEqual(reference_structure(context), ["1 Introduction", "2 Related Work", "5 Results", "Abstract",
                                                        "3 Method", "6 Discussion", "7 Limitations"])


class DirectionScreenThresholds(unittest.TestCase):
    """Similarity pairs measured on a reference paper's three proposed directions (2 December 2026)."""

    def screen(self, to_reference, to_source):
        from math import cos, sin, acos
        a, b = acos(to_reference), acos(to_source)
        # Unit vectors whose cosine with the title vector equals the measured similarities.
        vectors = {"title": [1.0, 0.0, 0.0], "passage": [to_reference, sin(a), 0.0], "source": [to_source, 0.0, sin(b)]}
        direction = {"topic": "title", "evidence": [{"text": "passage"}], "sources": [{"title": "source", "abstract": ""}]}
        embeddings = SimpleNamespace(embed=lambda texts: [vectors["title"], vectors["passage"], vectors["source"]])
        return bool(screen_directions([direction], embeddings, "operation"))

    def test_measured_meaningful_directions_are_kept(self):
        self.assertTrue(self.screen(.629, .329))   # extension of the reference method to a new task
        self.assertTrue(self.screen(.293, .508))   # combination with the cited method
        self.assertTrue(self.screen(.611, .388))

    def test_a_direction_unrelated_to_either_source_is_rejected(self):
        self.assertFalse(self.screen(.375, .229))
        self.assertFalse(self.screen(.20, .60))
