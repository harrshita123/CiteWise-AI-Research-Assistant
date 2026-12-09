import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.dependencies import get_current_user
from app.config import Settings
from app.models import UserResponse
from app.providers.answers import AnswerRateLimitError
from app.repositories.vectors import VectorRepository
from app.routers.research import router
from app.services.pdf_processing import TextChunk, extract_pages, create_chunks, PdfValidationError
from app.services.ingestion import IngestionService
from tests.test_papers import make_pdf, test_tokenizer
from app.services.question_recommendations import QuestionRecommendationService, RecommendationIndexMissing
from app.telemetry import RequestTelemetry


class Embeddings:
    def embed(self, texts):
        vectors = []
        for text in texts:
            lowered = text.lower()
            if "method" in lowered or "design" in lowered:
                vectors.append([1.0, 0.0, 0.0, 0.0])
            elif "finding" in lowered or "result" in lowered:
                vectors.append([0.0, 1.0, 0.0, 0.0])
            elif "limit" in lowered or "caveat" in lowered:
                vectors.append([0.0, 0.0, 1.0, 0.0])
            else:
                vectors.append([0.0, 0.0, 0.0, 1.0])
        return vectors


class Provider:
    def __init__(self):
        self.calls = 0

    def available(self):
        return True

    def recommend_questions(self, mode, context, evidence, limit):
        self.calls += 1
        return [
            "What objective does the paper describe?",
            "What methodology or study design is described in the paper?",
            "What findings does the paper report?",
            "What limitations or caveats does the paper identify?",
            "What national education policy changed?",
        ]


class Papers:
    paper = {"status": "ready", "file_hash": "file-a", "chunk_count": 4, "filename": "study.pdf"}

    async def find(self, owner_id, paper_id):
        return self.paper if owner_id == "alice" and paper_id == "paper-1" else None


class Conversations:
    def __init__(self):
        self.items = {
            "conversation-1": {"_id": "conversation-1", "owner_id": "alice", "paper_id": "paper-1",
                               "messages": [{"id": "message-1", "question": "What objective does the paper describe?",
                                             "answer": "It studies monitoring.", "status": "answered", "sources": []}]}
        }

    async def find(self, owner_id, conversation_id):
        item = self.items.get(conversation_id)
        return item if item and item["owner_id"] == owner_id else None


class Ingestion:
    def __init__(self, vectors):
        self.vectors = vectors
        self.embeddings = Embeddings()


class QuestionRecommendationTests(unittest.TestCase):
    def setUp(self):
        with QuestionRecommendationService._cache_lock:
            QuestionRecommendationService._cache.clear()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.vectors = VectorRepository(Path(directory.name))
        self.vectors.save("alice", "paper-1", [
            TextChunk(0, 1, "The objective of this paper is to study online examination monitoring.", "objective"),
            TextChunk(1, 2, "Methodology: the study used a survey design with students.", "method"),
            TextChunk(2, 3, "Results and findings showed students reported privacy concerns.", "findings"),
            TextChunk(3, 4, "A limitation was the small sample and short observation period.", "limits"),
        ], Embeddings().embed([
            "objective", "methodology", "findings", "limitations",
        ]))
        self.provider = Provider()
        self.service = QuestionRecommendationService(self.vectors, Embeddings().embed, self.provider)
        self.paper = {"file_hash": "file-a", "chunk_count": 4}

    def test_starter_questions_are_grounded_diverse_and_cached(self):
        first = self.service.starter("alice", "paper-1", self.paper)
        second = self.service.starter("alice", "paper-1", self.paper)
        self.assertEqual([item.text for item in first], [item.text for item in second])
        self.assertEqual(len(first), 4)
        self.assertEqual(len({item.text.casefold() for item in first}), 4)
        self.assertEqual(self.provider.calls, 0)
        self.assertNotIn("What national education policy changed?", [item.text for item in first])

    def test_previous_or_other_users_questions_are_not_recommended(self):
        result = self.service.alternatives("alice", "paper-1", "What national education policy changed?",
                                           self.paper, ["What objective does the paper describe?"])
        self.assertNotIn("What objective does the paper describe?", [item.text for item in result])
        with self.assertRaises(RecommendationIndexMissing):
            self.service.starter("bob", "paper-1", self.paper)

    def test_missing_provider_uses_document_backed_fallback(self):
        fallback = QuestionRecommendationService(self.vectors, Embeddings().embed, None)
        items = fallback.starter("alice", "paper-1", self.paper)
        self.assertEqual({item.source.page_number for item in items}, {1, 2, 3, 4})
        self.assertFalse(fallback.provider_used)
        with self.assertRaises(RecommendationIndexMissing):
            fallback.starter("bob", "paper-1", self.paper)

    def test_rate_limit_uses_grounded_fallback_without_repeating_provider_request(self):
        provider = Mock(spec=Provider)
        provider.available.return_value = True
        provider.recommend_questions.side_effect = AnswerRateLimitError("60")
        service = QuestionRecommendationService(self.vectors, Embeddings().embed, provider)
        sparse = {**self.paper, "chunk_count": 1}
        first = service.starter("alice", "paper-1", sparse)
        self.assertTrue(first)
        self.assertEqual(service.starter("alice", "paper-1", sparse), first)
        provider.recommend_questions.assert_called_once()

    def test_concurrent_starter_cache_is_scoped_to_index_version_and_owner(self):
        provider = Mock(spec=Provider)
        services = [QuestionRecommendationService(self.vectors, Embeddings().embed, provider, local_only=True)
                    for _ in range(2)]
        with patch.object(self.vectors, "sample", wraps=self.vectors.sample) as sample:
            with ThreadPoolExecutor(2) as executor:
                results = list(executor.map(lambda service: service.starter("alice", "paper-1", self.paper), services))
            self.assertEqual(results[0], results[1])
            self.assertEqual(sample.call_count, 1)
            services[0].starter("alice", "paper-1", {**self.paper, "updated_at": "new"})
            self.assertEqual(sample.call_count, 2)
            with self.assertRaises(RecommendationIndexMissing):
                services[1].starter("bob", "paper-1", self.paper)
        provider.recommend_questions.assert_not_called()

    def test_invalid_cache_entry_is_replaced_with_valid_local_questions(self):
        service = QuestionRecommendationService(self.vectors, Embeddings().embed, self.provider, local_only=True)
        initial = service.starter("alice", "paper-1", self.paper)
        key = next(iter(QuestionRecommendationService._cache))
        QuestionRecommendationService._cache[key] = ("invalid cache entry",)
        self.assertEqual(service.starter("alice", "paper-1", self.paper), initial)
        self.assertEqual(self.provider.calls, 0)

    def test_invalid_model_recommendations_are_never_cached(self):
        provider = Mock(spec=Provider)
        provider.available.return_value = True
        provider.recommend_questions.return_value = ["Which unicorn laboratories hired 500 researchers?"]
        self.vectors.save("alice", "sparse-remote", [
            TextChunk(0, 1, "Sparse prose without an identifiable relation or research statement.", "sparse")
        ], [[0, 0, 0, 1]])
        for _ in range(2):
            service = QuestionRecommendationService(self.vectors, Embeddings().embed, provider)
            with self.assertRaises(ValueError):
                service.starter("alice", "sparse-remote", {"file_hash": "sparse", "chunk_count": 1})
        self.assertEqual(provider.recommend_questions.call_count, 2)
        self.assertEqual(len(QuestionRecommendationService._cache), 0)

    def test_automatic_suggestions_preserve_zero_model_calls_when_local_evidence_is_sparse(self):
        provider = Mock(spec=Provider)
        self.vectors.save("alice", "sparse", [TextChunk(0, 1, "Acknowledgements.", "sparse")], [[0, 0, 0, 1]])
        service = QuestionRecommendationService(self.vectors, Embeddings().embed, provider, local_only=True)
        self.assertEqual(service.starter("alice", "sparse", {"file_hash": "sparse", "chunk_count": 1}), [])
        provider.recommend_questions.assert_not_called()

    def test_missing_provider_and_unusable_text_return_no_candidates(self):
        self.vectors.save("alice", "sparse", [TextChunk(0, 1, "Acknowledgements.", "sparse")], [[0, 0, 0, 1]])
        fallback = QuestionRecommendationService(self.vectors, Embeddings().embed, None)
        self.assertEqual(fallback.starter("alice", "sparse", {"file_hash": "sparse", "chunk_count": 1}), [])
        self.assertEqual(len(QuestionRecommendationService._cache), 0)

    def test_local_fallback_skips_bibliography_even_with_legacy_section_metadata(self):
        text = "Smith, A., and Green, B. A reference approach improves accuracy on an evaluation."
        self.vectors.save("alice", "biblio", [TextChunk(0, 1, text, "ref", "Article")], [[0, 0, 0, 1]])
        service = QuestionRecommendationService(self.vectors, Embeddings().embed, None)
        self.assertEqual(service.starter("alice", "biblio", {"file_hash": "biblio", "chunk_count": 1}), [])

    def test_distinct_extracted_pdfs_produce_scoped_questions(self):
        service = QuestionRecommendationService(self.vectors, Embeddings().embed, self.provider, local_only=True)
        for paper_id, text in [("volcano", "This study reports that volcanoes produce ash during eruptions."),
                               ("bees", "This study reports that pollinators help flowering plants reproduce.")]:
            _, pages = extract_pages(make_pdf(text), 10, 10000)
            chunks = create_chunks(pages, test_tokenizer())
            self.vectors.save("alice", paper_id, chunks, Embeddings().embed([chunk.text for chunk in chunks]))
            result = service.starter("alice", paper_id, {"file_hash": paper_id, "chunk_count": len(chunks)})
            self.assertEqual(len(result), 1)
            self.assertIn("volcanoes" if paper_id == "volcano" else "pollinators", result[0].text)
            self.assertIn("volcanoes" if paper_id == "volcano" else "pollinators", result[0].source.text)

    def test_local_questions_are_specific_across_unrelated_document_structures(self):
        examples = [
            ("experimental", "We tested sodium ion batteries under repeated freeze cycles.", "sodium ion batteries", "methodology"),
            ("comparative", "We compared drip irrigation and sprinkler irrigation under drought.", "drip irrigation", "comparison"),
            ("review", "The systematic review synthesizes evidence about coastal wetlands and sediment retention.", "coastal wetlands", "review"),
            ("meta-analysis", "The meta-analysis evaluates urban heat exposure near paved playgrounds.", "urban heat exposure", "review"),
            ("case-study", "The team interviewed volunteer firefighters after a regional blackout.", "volunteer firefighters", "methodology"),
            ("methodology", "We introduce a calibration protocol for low-cost air sensors.", "calibration protocol", "theory"),
            ("theory", "The model assumes a fixed exchange rate between islands.", "fixed exchange rate", "theory"),
            ("conflict", "The experiments report mixed findings on adolescent sleep duration.", "adolescent sleep duration", "conflict"),
            ("numeric", "Table row: Mean particle retention was 74 percent after filtration.", "particle retention", "findings"),
            ("no-abstract", "Field notes. Mangrove roots reduce shoreline erosion during seasonal storms.", "Mangrove roots", "findings"),
            ("observation", "The study surveyed community nurses in rural clinics.", "community nurses", "methodology"),
            ("spanish", "Se analizaron las poblaciones de mariposas de la región.", "poblaciones de mariposas", "methodology"),
        ]
        provider = Mock(spec=Provider)
        for paper_id, text, topic, kind in examples:
            with self.subTest(paper=paper_id):
                _, pages = extract_pages(make_pdf(text), 10, 10000)
                chunks = create_chunks(pages, test_tokenizer())
                self.vectors.save("alice", paper_id, chunks, Embeddings().embed([item.text for item in chunks]))
                service = QuestionRecommendationService(self.vectors, Embeddings().embed, provider, local_only=True)
                result = service.starter("alice", paper_id, {"file_hash": paper_id, "chunk_count": len(chunks)})
                self.assertTrue(any(topic.casefold() in item.text.casefold() and item.recommendation_type == kind
                                    and topic in item.source.text for item in result), result)
                if paper_id == "numeric":
                    self.assertNotIn("74", result[0].text)
        provider.recommend_questions.assert_not_called()

    def test_category_questions_need_stated_evidence_and_fragment_topics_are_refused(self):
        from app.paper_models import ChunkResponse

        def questions(*texts):
            chunks = [ChunkResponse(chunk_index=index, page_number=1, text=text, content_hash=f"h{index}")
                      for index, text in enumerate(texts)]
            return [(kind, question) for question, _, kind in QuestionRecommendationService._local_candidates(chunks)]

        stated = questions(
            "The aim of this study was to estimate long-term step counts in older adults living alone.",
            "We conducted a cluster-randomised trial in which 412 participants were followed for two years.",
            "Steps increased by 640 per day (95% CI: 210-1,070) in the intervention arm relative to control.",
            "A limitation of this study is that accelerometers were worn for only seven days at each visit.",
            "Future research should examine whether these gains persist beyond five years of follow-up.")
        self.assertEqual([kind for kind, _ in stated][:6], ["objective", "methodology", "participants", "numerical",
                                                         "limitations", "future"])
        unstated = questions("Grassland soils store carbon in deep root systems across temperate regions.")
        self.assertFalse({"objective", "methodology", "participants", "numerical", "limitations", "future"}
                         & {kind for kind, _ in unstated})
        for fragment in ("Pedometer interventions may slightly", "this relationship", "Moreover",
                         "LITERATURE REVIEW Overview of Precision Agriculture", "Golden and Veiga",
                         "even when we com- pare with fine-tuning", "PEFT involves employing techniques [9]",
                         "change sedentary adults' exercise behaviour"):
            with self.subTest(fragment=fragment):
                self.assertIsNone(QuestionRecommendationService._clean_topic(fragment, "findings"))
        self.assertEqual(QuestionRecommendationService._clean_topic("Mangrove roots", "findings"), "mangrove roots")
        self.assertEqual(QuestionRecommendationService._clean_topic("PACE-UP 3-year follow-up", "findings"),
                         "PACE-UP 3-year follow-up")
        for text in ("Walking is recognized as an easily accessible mode of physical activity.",):
            self.assertFalse(any("passage" in question for _, question in questions(text)))

    def test_summary_distinguishes_insufficient_text_missing_index_and_owner_rejection(self):
        app = FastAPI()
        app.include_router(router)
        app.add_middleware(RequestTelemetry)
        papers = Papers()
        app.state.paper_repository = papers
        app.state.ingestion_service = Ingestion(self.vectors)
        app.state.answer_provider = self.provider
        identity = ["alice"]
        app.dependency_overrides[get_current_user] = lambda: UserResponse(
            id=identity[0], email="private@example.com", role="user")
        client = TestClient(app)
        path = "/api/v1/research/papers/paper-1/recommendations?local_only=true"
        private_title = "Private specimen title"
        papers.paper = {"filename": private_title, "status": "ready", "chunk_count": 1}
        self.vectors.save("alice", "paper-1", [
            TextChunk(0, 1, "Private content that is not usable.", "sparse", "References")
        ], [[0, 0, 0, 1]])
        with self.assertLogs("uvicorn.error", level="INFO") as logs:
            # A separate ready paper ID owns no indexed chunks.
            papers.paper = {**papers.paper, "chunk_count": 0}
            with patch.object(self.vectors, "preview", return_value=[]):
                sparse = client.get(path)
            papers.paper = {**papers.paper, "chunk_count": 5, "file_hash": "new-index"}
            with patch.object(self.vectors, "sample", return_value=[]), \
                    patch.object(self.vectors, "preview", return_value=[]):
                missing = client.get(path)
            identity[0] = "bob"
            forbidden = client.get(path)
        self.assertEqual((sparse.status_code, sparse.json()["status"]), (200, "insufficient_evidence"))
        self.assertEqual((missing.status_code, forbidden.status_code), (409, 404))
        summaries = [entry.citewise_event for entry in logs.records
                     if getattr(entry, "citewise_event", {}).get("event") == "recommendation_summary"]
        for response, report in zip((sparse, missing, forbidden), summaries, strict=True):
            self.assertEqual(response.headers["X-Request-ID"], report["request_id"])
            self.assertEqual(response.headers["X-Recommendation-Operation-ID"], report["recommendation_operation_id"])
            self.assertEqual(report["openrouter_calls"], 0)
        self.assertEqual(summaries[1]["failed_stage"], "recommendation_evidence_retrieval")
        self.assertEqual(summaries[2]["failed_stage"], "recommendation_paper_lookup")
        self.assertNotIn(private_title, str(logs.output))
        self.assertNotIn("private@example.com", str(logs.output))

    def test_missing_index_recovers_grounded_pages_from_hash_checked_original_without_writes(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        ingestion = IngestionService(Settings(storage_directory=Path(directory.name)))
        content = make_pdf("We compared rural ambulance dispatch and volunteer response across two districts.")
        ingestion.local_storage.save("paper-1", content)
        papers = Papers()
        papers.paper = {"_id": "paper-1", "file_hash": sha256(content).hexdigest(), "status": "ready",
                        "storage_provider": "local", "chunk_count": 18, "page_count": 1}
        app = FastAPI()
        app.include_router(router)
        app.add_middleware(RequestTelemetry)
        app.state.paper_repository = papers
        app.state.ingestion_service = ingestion
        app.state.answer_provider = Mock(spec=Provider)
        app.dependency_overrides[get_current_user] = lambda: UserResponse(
            id="alice", email="fixture@example.invalid", role="user")
        client = TestClient(app)
        path = "/api/v1/research/papers/paper-1/recommendations?local_only=false"
        with patch.object(ingestion.vectors, "save") as save, patch.object(
                ingestion.embeddings, "embed") as embed, self.assertLogs("uvicorn.error", level="INFO") as logs:
            reply = client.get(path)
            save.assert_not_called()
            embed.assert_not_called()
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.json()["evidence_source"], "original_pdf")
        self.assertEqual(reply.json()["status"], "ready")
        self.assertIn("rural ambulance dispatch", reply.json()["recommendations"][0]["text"])
        self.assertEqual(reply.json()["recommendations"][0]["page_number"], 1)
        self.assertIsNone(reply.json()["recommendations"][0]["chunk_index"])
        app.state.answer_provider.recommend_questions.assert_not_called()
        summary = next(record.citewise_event for record in logs.records
                       if getattr(record, "citewise_event", {}).get("event") == "recommendation_summary")
        self.assertEqual(summary["evidence_source"], "original_pdf")
        self.assertEqual(summary["openrouter_calls"], 0)
        papers.paper = {**papers.paper, "file_hash": "incorrect"}
        self.assertGreaterEqual(client.get(path).status_code, 500)

    def test_empty_pdf_is_rejected_safely(self):
        with self.assertRaises(PdfValidationError):
            extract_pages(make_pdf(""), 10, 10000)

    def test_followups_use_answer_context_and_exclude_previous_question(self):
        class ContextProvider(Provider):
            def recommend_questions(self, mode, context, evidence, limit):
                self.mode, self.context = mode, context
                return ["What objective does the paper describe?", "What findings does the paper report?"]
        provider = ContextProvider()
        service = QuestionRecommendationService(self.vectors, Embeddings().embed, provider)
        sources = [chunk.model_dump() for chunk in self.vectors.sample("alice", "paper-1", 4)
                   if chunk.page_number == 3]
        items = service.follow_up("alice", "paper-1", "What objective does the paper describe?",
                                  "The paper studies online examination monitoring.", sources,
                                  ["What objective does the paper describe?"])
        self.assertEqual(provider.mode, "follow_up")
        self.assertIn("online examination monitoring", provider.context)
        self.assertNotIn("What objective does the paper describe?", [item.text for item in items])
        self.assertTrue(any("privacy concerns" in item.text for item in items))

    def test_distinct_questions_in_same_category_are_not_discarded(self):
        class ThresholdProvider:
            def recommend_questions(self, mode, context, evidence, limit):
                return ["What is the citation precision target?", "What is the citation coverage target?",
                        "What is the retrieval latency target?"]
        text = ("Citation precision target is 90 percent. Citation coverage target is 90 percent. "
                "Retrieval latency target is 8 seconds.")
        self.vectors.save("alice", "thresholds", [TextChunk(0, 1, text, "thresholds-hash")], [[0, 0, 0, 1]])
        service = QuestionRecommendationService(self.vectors, Embeddings().embed, ThresholdProvider())
        items = service.starter("alice", "thresholds", {"file_hash": "thresholds", "chunk_count": 1})
        for target in ("citation precision", "citation coverage", "retrieval latency"):
            self.assertTrue(any(target in item.text.casefold() for item in items))

    def test_endpoints_require_owner_and_handle_missing_conversations(self):
        app = FastAPI()
        app.include_router(router)
        app.state.paper_repository = Papers()
        app.state.ingestion_service = Ingestion(self.vectors)
        app.state.answer_provider = self.provider
        app.state.conversation_repository = Conversations()
        identity = ["alice"]
        app.dependency_overrides[get_current_user] = lambda: UserResponse(
            id=identity[0], email=f"{identity[0]}@example.com", role="user")
        client = TestClient(app)

        response = client.get("/api/v1/research/papers/paper-1/recommendations")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["recommendations"]), 4)
        self.assertEqual(client.post("/api/v1/research/conversations/missing/recommendations",
                                     json={"message_id": "message-1"}).status_code, 404)
        identity[0] = "bob"
        self.assertEqual(client.get("/api/v1/research/papers/paper-1/recommendations").status_code, 404)

    def test_partial_answer_with_verified_pdf_claim_allows_followups(self):
        app = FastAPI()
        app.include_router(router)
        app.state.paper_repository = Papers()
        app.state.ingestion_service = Ingestion(self.vectors)
        app.state.answer_provider = self.provider
        app.state.conversation_repository = Conversations()
        message = app.state.conversation_repository.items["conversation-1"]["messages"][0]
        message.update(status="partially_supported", sources=[chunk.model_dump() for chunk in
                       self.vectors.sample("alice", "paper-1", 4)],
                       claims=[{"section": "pdf", "status": "supported", "supporting": [{"source_id": "c1", "quote": "survey design"}]}])
        app.dependency_overrides[get_current_user] = lambda: UserResponse(id="alice", email="alice@example.com", role="user")
        client = TestClient(app)
        response = client.post("/api/v1/research/conversations/conversation-1/recommendations", json={"message_id": "message-1"})
        self.assertEqual(response.status_code, 200)
        self.assertGreater(len(response.json()["recommendations"]), 0)
        self.assertEqual(self.provider.calls, 0)


if __name__ == "__main__":
    unittest.main()
