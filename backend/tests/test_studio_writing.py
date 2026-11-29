import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pymongo import AsyncMongoClient
import pymupdf

from app.dependencies import get_current_user
from app.models import UserResponse
from app.paper_models import ChunkResponse
from app.providers.answers import ClaimAssessment, ClaimQuote
from app.repositories.studio_projects import ProjectConflict, ProjectDeleted, StudioProjectRepository
from app.routers.studio import router
from app.services.pdf_processing import extract_pages
from app.services.studio_writing import Draft, Evidence, LocalWritingAdapter, context_and_draft, section_kind, trace_claims


def project(section="Methodology"):
    return {"id": str(uuid4()), "mode": "similar", "section": section, "step": 5, "title": "A new experiment",
            "topic": "Salt marsh restoration", "objectives": "Compare sediment retention", "updated": "1", "paperType": "Experimental",
            "current": "s", "ratings": {}, "sections": [{"id": "s", "title": section, "body": "Original text"}],
            "approved": ["open", "private", "owned"], "candidates": [{"id": "open", "title": "Metadata only"},
            {"id": "private", "paperId": "other-user-paper"}, {"id": "owned", "paperId": "p", "title": "Journal article"}],
            "trace": [], "followed": [], "gaps": [], "claims": [], "suggestions": [], "versions": []}


class TestIngestion(SimpleNamespace):
    __hash__ = object.__hash__


def ingestion():
    return TestIngestion(embeddings=SimpleNamespace(embed=Mock(return_value=[[0.2]])), vectors=SimpleNamespace(
        search=Mock(return_value=[ChunkResponse(chunk_index=7, page_number=5, content_hash="hash",
                                                section="Methods", text="Sediment retention was measured after three months.")])))


class WritingTests(unittest.TestCase):
    def test_section_rules_across_paper_types(self):
        for section, kind in (("Comparative results", "results"), ("Evidence synthesis and literature review", "review"),
                              ("Evaluation design", "methods"), ("Implications", "discussion"),
                              ("Theoretical framework", "introduction"), ("Conclusion", "conclusion")):
            with self.subTest(section=section):
                self.assertEqual(section_kind(section)[0], kind)

    def test_only_owned_approved_indexed_sources_are_retrieved_and_metadata_remains_separate(self):
        app = FastAPI()
        app.include_router(router)
        draft = project()
        store = SimpleNamespace(find=AsyncMock(side_effect=lambda owner, key:
            {"project": draft, "version": 4} if owner == "writer" and key == draft["id"] else None))
        app.state.studio_repository = store
        app.state.paper_repository = SimpleNamespace(find=AsyncMock(side_effect=lambda owner, key:
            {"_id": "p", "status": "ready", "publication_identity": {"status": "verified_published"}}
            if (owner, key) == ("writer", "p") else None))
        app.state.ingestion_service = ingestion()
        owner = "writer"
        app.dependency_overrides[get_current_user] = lambda: UserResponse(id=owner, email="sample@example.org", name=None, role="user")
        with TestClient(app) as client:
            url = f"/api/v1/studio/projects/{draft['id']}/write"
            data = {"version": 4, "section_id": "s", "task": "Draft section"}
            result = client.post(url, json=data)
            self.assertEqual(result.status_code, 200)
            value = result.json()
            self.assertEqual(value["evidence"][0]["page"], 5)
            self.assertEqual(value["evidence"][0]["source_id"], "owned")
            self.assertEqual(value["metadata_only_or_unavailable"], 2)
            self.assertEqual(value["dispatch_count"], 0)
            self.assertEqual(value["semantic_verification"], "not_run")
            self.assertIn("methods", app.state.ingestion_service.vectors.search.call_args.kwargs["question"])
            self.assertEqual(app.state.ingestion_service.vectors.search.call_args.args[:2], ("writer", "p"))
            self.assertEqual(client.post(url, json={**data, "version": 3}).status_code, 409)
            self.assertEqual(client.post(url, json={**data, "selected": "changed text"}).status_code, 409)
            owner = "reader"
            self.assertEqual(client.post(url, json=data).status_code, 404)

    def test_results_refuse_to_invent_measurements_or_reuse_other_papers(self):
        draft = project("Results")
        index = ingestion()
        paper = {"p": {"_id": "p", "status": "ready"}}
        args = (index, "writer", draft, draft["sections"][0], "Draft section", "", "", paper, LocalWritingAdapter(), "test")
        empty = context_and_draft(*args)
        self.assertIn("Author-provided results", empty["missing"])
        self.assertEqual(empty["evidence"], [])
        draft["findings"] = "Our trial recorded 12 observations."
        result = context_and_draft(*args)
        self.assertIn(draft["findings"], result["text"])
        self.assertEqual(result["claims"], [])
        index.vectors.search.assert_not_called()

    def test_retrieval_cache_uses_index_version_and_owner(self):
        draft = project("Literature review")
        index = ingestion()
        paper = {"p": {"_id": "p", "status": "ready", "updated_at": "v1", "file_hash": "pdf1"}}
        args = (draft, draft["sections"][0], "Compare research papers", "", "", paper, LocalWritingAdapter(), "test")
        context_and_draft(index, "writer", *args)
        context_and_draft(index, "writer", *args)
        self.assertEqual(index.vectors.search.call_count, 1)
        context_and_draft(index, "another-owner", *args)
        paper["p"]["updated_at"] = "v2"
        context_and_draft(index, "writer", *args)
        self.assertEqual(index.vectors.search.call_count, 3)

    def test_mocked_semantic_verification_checks_verbatim_evidence_and_claim_support(self):
        claim = "Sediment retention was measured after three months."
        false_claim = "Sediment retention was measured after nine months."
        evidence = Evidence("p:1:hash", "s", "p", "verified", "Study", 5, "Methods", claim)
        draft = Draft(claim + " " + false_claim, ((claim, evidence.id), (false_claim, evidence.id)))
        class Verifier:
            name = "mock"
            def assess(self, claims, passages):
                return [ClaimAssessment(item.id, "supported", [ClaimQuote(passages[0].id, claim)], []) for item in claims]
        rows, outcome = trace_claims(draft, [evidence], Verifier(), "test")
        self.assertEqual(outcome, "completed")
        self.assertEqual([row["status"] for row in rows], ["Supported", "Unsupported"])
        self.assertEqual(rows[1]["reason"], "numeric_mismatch")
        self.assertEqual(rows[0]["passage_id"], evidence.id)
        self.assertEqual(trace_claims(draft, [evidence], None, "test")[0][0]["status"], "Not checked")

    def test_synthetic_pdf_excerpts_preserve_page_and_only_flag_possible_conflict(self):
        for topic, excerpt in (
            ("Bridge fatigue", "Conflicting findings were reported in prior bridge fatigue studies."),
            ("Language access", "Interviews covered language access in local health facilities."),
        ):
            with self.subTest(topic=topic), pymupdf.open() as pdf:
                pdf.new_page().insert_text((70, 80), "Introduction")
                page = pdf.new_page()
                page.insert_text((70, 80), excerpt)
                _, pages = extract_pages(pdf.tobytes(), max_pages=3, max_characters=5000)
                index = ingestion()
                index.vectors.search.return_value = [ChunkResponse(chunk_index=1, page_number=2,
                    content_hash="fixture", section="Discussion", text=pages[-1].text)]
                draft = project("Discussion")
                draft["topic"] = topic
                result = context_and_draft(index, "writer", draft, draft["sections"][0], "Draft section", "", "",
                    {"p": {"_id": "p"}}, LocalWritingAdapter(), "synthetic")
                self.assertEqual(result["evidence"][0]["page"], 2)
                self.assertIn(excerpt, result["evidence"][0]["text"])
                self.assertEqual(result["possible_conflict"], topic == "Bridge fatigue")
                self.assertEqual(result["semantic_verification"], "not_run")

    def test_invalid_passage_and_text_outside_draft_fail_closed(self):
        draft = Draft("A claim.", (("A claim.", "missing"), ("Outside draft", "missing")))
        rows, _ = trace_claims(draft, [], None, "test")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "Unsupported")


@unittest.skipUnless(os.getenv("CITEWISE_STUDIO_TEST_MONGO_URI"), "isolated Studio MongoDB not configured")
class StudioMongoTests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_isolation_conflict_and_idempotent_retry(self):
        client = AsyncMongoClient(os.environ["CITEWISE_STUDIO_TEST_MONGO_URI"], serverSelectionTimeoutMS=2000)
        database = "studio_test_" + uuid4().hex
        try:
            repo = StudioProjectRepository(client[database]["projects"])
            await repo.ensure_indexes()
            data = project()
            self.assertEqual(await repo.save("owner", data["id"], 0, data), 1)
            self.assertEqual(await repo.save("owner", data["id"], 0, data), 1)
            version2 = {**data, "title": "Newer update"}
            self.assertEqual(await repo.save("owner", data["id"], 1, version2), 2)
            self.assertEqual(await repo.save("owner", data["id"], 1, version2), 2)
            with self.assertRaises(ProjectConflict):
                await repo.save("owner", data["id"], 1, {**data, "title": "Stale edit"})
            self.assertIsNone(await repo.find("other", data["id"]))
            self.assertEqual(await repo.list("other", 0, 25), [])
            self.assertEqual(await repo.save("other", data["id"], 0, data), 1)
            self.assertEqual((await repo.find("owner", data["id"]))["project"], version2)
        finally:
            await client.drop_database(database)
            await client.close()


    async def test_deleted_project_cannot_be_restored_by_stale_autosave(self):
        client = AsyncMongoClient(os.environ["CITEWISE_STUDIO_TEST_MONGO_URI"], serverSelectionTimeoutMS=2000)
        database = "studio_test_" + uuid4().hex
        try:
            repo = StudioProjectRepository(client[database]["projects"])
            data = project()
            await repo.save("first", data["id"], 0, data)
            await repo.save("second", data["id"], 0, data)
            await repo.delete("first", data["id"])
            self.assertIsNone(await repo.find("first", data["id"]))
            self.assertEqual(await repo.list("first", 0, 10), [])
            self.assertIsNotNone(await repo.find("second", data["id"]))
            for version in (0, 1):
                with self.assertRaises(ProjectDeleted):
                    await repo.save("first", data["id"], version, data)
        finally:
            await client.drop_database(database)
            await client.close()
