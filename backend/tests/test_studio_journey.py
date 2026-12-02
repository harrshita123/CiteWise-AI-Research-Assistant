"""Isolated staging journey. Uses real MongoDB, PDF extraction and Chroma."""
import hashlib
import json
import os
import re
import tempfile
from time import monotonic, sleep
import unittest
from pathlib import Path
from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pymupdf
from fastapi import FastAPI, Header
from fastapi.testclient import TestClient
from pymongo import AsyncMongoClient, MongoClient

from app.dependencies import get_current_user
from app.config import get_settings
from app.models import UserResponse
from app.providers.answers import ClaimAssessment, ClaimQuote
from app.providers.embeddings import LocalEmbeddings
from app.providers.gemini_studio import GeminiStudioAdapter
from app.providers.groq_studio import MODEL, GroqRESTTransport
from app.providers.ollama_studio import OllamaRESTTransport
from app.repositories.gemini_budget import BudgetLimits, GeminiBudget
from app.repositories.orchestra_cache import OrchestraCache
from app.repositories.orchestra_runs import OrchestraRunRepository, now
from app.repositories.papers import PaperRepository
from app.repositories.studio_projects import StudioProjectRepository
from app.repositories.vectors import VectorRepository
from app.routers.discovery import router as discovery
from app.routers.studio import router as studio
from app.routers.orchestra import router as orchestra
from app.services.orchestra_runs import execute_step
from app.services.evidence_recovery import coverage_recovery_target, recovery_queries
from app.services.studio_model_runtime import StudioModelRuntime
from app.services.paper_discovery import AcademicClient, PaperDiscoveryService
from app.services.pdf_processing import create_chunks, extract_pages
from app.telemetry import RequestTelemetry
from scripts.compare_engines_e2e import legacy_stages
from scripts.live_studio_e2e import Client
from test_groq_studio import groq_reply
from test_studio_discovery import crossref, openalex, provider_responses
from test_studio_writing import TestIngestion, project
from test_papers import test_tokenizer


class LocalJourneySessionTests(unittest.TestCase):
    def test_legacy_comparison_does_not_inherit_batched_retry_stages(self):
        section = {"role": "section", "section": "intro"}
        current = [section, {"role": "final_verify"}, {**section, "retry": True}, {"role": "references"}]
        self.assertEqual(legacy_stages(current),
                         [section, {"role": "verify", "draft_cursor": 0, "section": "intro"}, {"role": "references"}])

    def test_studio_poll_reauthenticates_once_after_session_expiry(self):
        client = Client("http://127.0.0.1:8010")
        path = "/api/v1/studio/projects/project/orchestra/runs/run"
        replies = [SimpleNamespace(status_code=code, text="") for code in (200, 401, 200, 200)]
        with patch.object(client.session, "request", side_effect=replies) as request:
            client.authenticate("e2e@example.com")
            self.assertIs(client.call("GET", path), replies[-1])
        self.assertEqual([call.args[0] for call in request.call_args_list], ["POST", "GET", "POST", "GET"])
        self.assertEqual(request.call_args_list[-1].args[1], client.api + path)

    def test_test_credentials_are_never_sent_to_a_non_loopback_host(self):
        client = Client("https://production.example.com")
        with patch.object(client.session, "request") as request:
            with self.assertRaises(ValueError):
                client.authenticate("e2e@example.com")
        request.assert_not_called()


class LocalEvidenceRecoveryTests(unittest.TestCase):
    def test_missing_questions_extend_the_source_target_only_within_the_cap(self):
        self.assertEqual(coverage_recovery_target(8, 8, [{"status": "missing"}]), 10)
        self.assertEqual(coverage_recovery_target(19, 8, [{"status": "missing"}]), 20)
        self.assertEqual(coverage_recovery_target(8, 8, [{"status": "covered"}]), 8)

    def test_recovery_prioritizes_the_unanswered_question_before_later_pages(self):
        project = {"topic": "River sediment monitoring", "researchQuestions": "Which instruments were calibrated?"}
        missing = "Where did the researchers collect upstream samples?"
        queries = recovery_queries(project, SimpleNamespace, focus=(missing,))
        self.assertEqual([(query.topic, query.page) for query in queries],
                         [(missing, 1), (project["topic"], 2), (project["topic"], 3)])


FIXTURES = (
    ("Bridge fatigue", "Comparative", [
        "Field measurements tracked crack growth in bridge deck joints over 18 months.",
        "The laboratory protocol measured crack growth under repeated load cycles.",
        "The review identified differences between laboratory and field measurements.",
    ]),
    ("Language access", "Review", [
        "A survey covered 24 interpreters working at local health facilities.",
        "Interviews asked patients about telephone interpretation.",
        "The review described interpreter training and scheduling barriers.",
    ]),
)


class FixtureEmbeddings:
    def embed(self, texts):
        return [[1.0, 0.15 if "methods" in text.casefold() else 0.02] for text in texts]


def fixture_pdf(excerpt, heading, section):
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((72, 85), f"Introduction\n{heading} background and study overview.")
        page = pdf.new_page()
        page.insert_text((72, 85), f"{section}\n{excerpt}")
        return pdf.tobytes()


@unittest.skipUnless(os.getenv("CITEWISE_STUDIO_TEST_MONGO_URI"), "isolated Studio MongoDB not configured")
class StagingJourney(unittest.TestCase):
    def setUp(self):
        uri = os.environ["CITEWISE_STUDIO_TEST_MONGO_URI"]
        self.db = "writing_stage_" + uuid4().hex
        self.mongo = MongoClient(uri, serverSelectionTimeoutMS=2500)
        self.addCleanup(self.mongo.close)
        self.addCleanup(self.mongo.drop_database, self.db)
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.vectors = VectorRepository(Path(directory) / "chroma")
        self.embeddings = FixtureEmbeddings()
        @asynccontextmanager
        async def lifespan(app):
            async with AsyncMongoClient(uri, serverSelectionTimeoutMS=2500) as connection:
                store = connection[self.db]
                app.state.studio_repository = StudioProjectRepository(store["studio_projects"])
                await app.state.studio_repository.ensure_indexes()
                app.state.paper_repository = PaperRepository(store["papers"])
                app.state.orchestra_runs = OrchestraRunRepository(store["orchestra_runs"])
                if isinstance(getattr(app.state, "orchestra_transport", None), OllamaRESTTransport):
                    app.state.orchestra_cache = OrchestraCache(store["studio_writing_cache"])
                    await app.state.orchestra_cache.ensure_indexes()
                yield

        self.app = FastAPI(lifespan=lifespan)
        self.app.include_router(studio)
        self.app.include_router(discovery)
        self.app.add_middleware(RequestTelemetry)
        self.app.dependency_overrides[get_current_user] = lambda owner=Header("writer", alias="X-Test-Owner"): UserResponse(
            id=owner, email="fixture@example.org", name=None, role="user")
        self.app.state.ingestion_service = TestIngestion(vectors=self.vectors, embeddings=self.embeddings)

    def seed(self, topic, paper_type, excerpts):
        draft = project("Literature review")
        draft.update(topic=topic, paperType=paper_type, researchQuestions=f"How do methods differ in {topic.lower()}?",
                     decisions="Organize by study method.", gaps=[{"description": "Check scope."}],
                     versions=[{"id": "prior", "title": "Earlier outline", "sections": []}], candidates=[], approved=[])
        for index, excerpt in enumerate([*excerpts, "Private control paragraph."]):
            identifier = str(uuid4())
            title = f"{topic}, fixture {index + 1}"
            owner = "writer" if index < len(excerpts) else "other"
            headings = ("Field Methods", "Laboratory Methods", "Review Findings", "Private")
            if paper_type == "Review":
                headings = ("Survey Methods", "Interview Methods", "Scoping Review", "Private")
            content = fixture_pdf(excerpt, topic, headings[index])
            _, pages = extract_pages(content, max_pages=5, max_characters=5000)
            chunks = create_chunks(pages, test_tokenizer())
            self.vectors.save(owner, identifier, chunks, self.embeddings.embed([chunk.text for chunk in chunks]))
            self.mongo[self.db]["papers"].insert_one({"_id": identifier, "owner_id": owner, "status": "ready",
                "file_hash": hashlib.sha256(content).hexdigest(), "updated_at": "fixture-v1", "chunk_count": len(chunks),
                "filename": title + ".pdf", "publication_identity": {"title": title, "status": "library_record"}})
            draft["candidates"].append({"id": f"source-{index}", "paperId": identifier, "title": title})
            draft["approved"].append(f"source-{index}")
        draft["candidates"].append({"id": "metadata", "title": "Uninspected record"})
        draft["approved"].append("metadata")
        return draft

    @unittest.skipUnless(os.getenv("CITEWISE_STUDIO_PUBLIC_PDFS"), "three public Studio PDFs not configured")
    def test_public_papers_for_both_entry_modes_with_real_index(self):
        folder = Path(os.environ["CITEWISE_STUDIO_PUBLIC_PDFS"])
        fixtures = (
            ("acl.pdf", "Prefix-tuning for language generation", "0.1% of the parameters", "new"),
            ("plos.pdf", "Pedometer-based walking and long-term health outcomes", "pedometer-based walking", "similar"),
            ("physics.pdf", "GW190521 binary black hole merger", "gw190521", "similar"),
        )
        self.embeddings = LocalEmbeddings(Path("storage/models"))
        self.app.state.ingestion_service.embeddings = self.embeddings
        for filename, topic, phrase, mode in fixtures:
            with self.subTest(file=filename):
                identifier = str(uuid4())
                content = (folder / filename).read_bytes()
                _, pages = extract_pages(content, max_pages=30, max_characters=300_000)
                chunks = create_chunks(pages, self.embeddings.tokenizer())
                self.vectors.save("writer", identifier, chunks, self.embeddings.embed([chunk.text for chunk in chunks]))
                self.mongo[self.db]["papers"].insert_one({"_id": identifier, "owner_id": "writer", "status": "ready",
                    "file_hash": hashlib.sha256(content).hexdigest(), "updated_at": "exercise", "chunk_count": len(chunks),
                    "filename": filename, "publication_identity": {"title": topic, "status": "library_record"}})
                draft = project("Literature review")
                draft.update(mode=mode, topic=topic, objectives=phrase, candidates=[{"id": "public", "paperId": identifier,
                             "title": topic}], approved=["public"])
                url = f"/api/v1/studio/projects/{draft['id']}"
                with TestClient(self.app) as client:
                    self.assertEqual(client.post(f"{url}/save", json={"version": 0, "project": draft}).status_code, 200)
                    preparation = client.post(f"{url}/prepare", json={"version": 1})
                    self.assertEqual(preparation.status_code, 200)
                    self.assertEqual(preparation.json()["origin"], "indexed_evidence_only")
                    evidence = preparation.json()["evidence"]
                    self.assertTrue(all(row["sourceId"] == "public" and row["page"] > 0 for row in evidence))
                    self.assertTrue(any(phrase in " ".join(row["text"].lower().split()) for row in evidence))
                    self.assertTrue(preparation.json()["outline"])
                    preview = client.post(f"{url}/write", json={"version": 1, "section_id": "s", "task": "Draft section"})
                    self.assertEqual(preview.status_code, 200)
                    self.assertTrue(any(row["paper_id"] == identifier and row["page"] > 0 for row in preview.json()["evidence"]))
                    draft["sections"][0]["body"] = f"Author draft based on {topic}."
                    self.assertEqual(client.post(f"{url}/save", json={"version": 1, "project": draft}).json()["version"], 2)
                with TestClient(self.app) as reopened:
                    response = reopened.get("/api/v1/studio/projects")
                    saved = next(row for row in response.json() if row["project"]["id"] == draft["id"])
                    self.assertEqual(saved["project"]["sections"], draft["sections"])
                    self.assertEqual(saved["version"], 2)

    @unittest.skipUnless(os.getenv("CITEWISE_GROQ_TRIAL_PDFS"), "public Groq trial PDFs not configured")
    def test_groq_literature_review_journey(self):
        self.groq_mock_time = now()
        with (patch.object(GroqRESTTransport, "_request", side_effect=self.mock_groq) as network,
              patch("app.repositories.gemini_budget.now", side_effect=lambda: self.groq_mock_time)):
            self.groq_literature_journey()
        self.assertEqual([call.args[0] for call in network.call_args_list], ["GET", "POST", "POST"])

    @unittest.skipUnless(os.getenv("CITEWISE_RUN_GROQ_LIVE") == "1", "explicit Groq live trial required")
    def test_groq_live_literature_review_journey(self):
        self.groq_literature_journey(live=True)

    @unittest.skipUnless(os.getenv("CITEWISE_OLLAMA_TEST_PDFS"), "explicit local Ollama trial required")
    def test_ollama_live_literature_review_journey(self):
        self.groq_literature_journey(ollama=True)

    @staticmethod
    def mock_groq(method, path, body=None):
        if method == "GET":
            return {"data": [{"id": MODEL, "active": True}]}, {}
        payload = json.loads(body["messages"][1]["content"])
        if "claims" in payload:
            response = {"reviews": [{"claim_id": row["claim_id"], "status": "supported",
                "source_id": row["passages"][0], "quote": row["text"], "opposing_source_id": None,
                "opposing_quote": None} for row in payload["claims"]]}
        else:
            per_work = {}
            for excerpt in payload["passages"]:
                per_work.setdefault(excerpt["work"], excerpt)
            response = {"segments": [{"text": " ".join(row["text"][:165].rsplit(maxsplit=1)[0].split()),
                "evidence_ids": [row["id"]], "kind": "published_claim"} for row in per_work.values()], "missing": []}
        return groq_reply(response), {"x-ratelimit-limit-tokens": "8000", "x-ratelimit-limit-requests": "1000"}

    def groq_literature_journey(self, live=False, ollama=False):
        uri = os.environ["CITEWISE_STUDIO_TEST_MONGO_URI"]
        self.assertRegex(uri, r"^mongodb://127\.0\.0\.1:[0-9]+$")
        folder = Path(os.environ["CITEWISE_OLLAMA_TEST_PDFS" if ollama else "CITEWISE_GROQ_TRIAL_PDFS"])
        settings = get_settings() if live else None
        if live:
            self.assertTrue(settings.studio_groq_api_key and settings.studio_groq_free_confirmed,
                            "Configure the backend key and confirm GroqCloud Free")
            self.assertTrue(all((settings.studio_groq_minute_tokens, settings.studio_groq_daily_tokens,
                                 settings.studio_groq_minute_requests, settings.studio_groq_daily_requests)),
                            "Confirm the organization's actual limits first")
        transport = GroqRESTTransport(settings.studio_groq_api_key.get_secret_value() if live else "fixture",
                                      settings.studio_groq_minute_tokens if live else 8000, free_confirmed=True)
        if ollama:
            transport = OllamaRESTTransport()
        # One model metadata lookup. Only an actual literature draft and its verifier may dispatch afterward.
        transport.preflight()
        if live:
            print("Groq Studio trial: authenticated model lookup available", flush=True)
        self.app.include_router(orchestra)
        self.app.state.orchestra_transport = transport
        draft = self.seed_public_adaptation(folder)
        project_url = f"/api/v1/studio/projects/{draft['id']}"
        with TestClient(self.app) as client:
            async def configure():
                async with AsyncMongoClient(uri) as connection:
                    self.app.state.orchestra_budget = GeminiBudget(connection[self.db]["groq_trial_ledger"], "isolated-free-trial",
                        BudgetLimits(min(2, settings.studio_groq_minute_requests) if live else 2,
                                     min(2, settings.studio_groq_daily_requests) if live else 2,
                                     transport.minute_tokens, min(16000, settings.studio_groq_daily_tokens) if live else 16000, 0),
                        combined_minute=True, free_only=True)
                    await run_trial()

            async def run_trial():
                # Each step is the same leased worker operation that a normal Studio request uses.
                for _ in range(2):
                    leased = await self.app.state.orchestra_runs.claim(uuid4().hex, True)
                    if not leased:
                        return
                    await execute_step(self.app, leased)
                    if not live and not ollama:
                        self.groq_mock_time += timedelta(seconds=61)

            saved = client.post(f"{project_url}/save", json={"version": 0, "project": draft})
            self.assertEqual(saved.status_code, 200)
            collection = f"{project_url}/orchestra/runs"
            instructions = ("Write exactly two short sentences, one describing how each named method adapts the model. "
                            "Describe the core mechanism only. Do not include numbers, example models, performance or general background.")
            if not ollama:
                instructions = ("Write exactly two brief factual statements, one supported by each paper. "
                                "Cite one passage per statement. Omit framing and comparisons of superiority.")
            response = client.post(collection, json={"version": 1, "task": "literature", "request_limit": 2,
                "token_limit": 16384, "instructions": instructions})
            self.assertEqual(response.status_code, 202, response.text)
            job_url = f"{collection}/{response.json()['id']}"
            deadline = monotonic() + 105
            while True:
                client.portal.call(run_trial if ollama else configure)
                job = client.get(job_url).json()
                if job["status"] != "pending" or monotonic() > deadline:
                    break
                if not live:
                    break
                sleep(2)
            usage = [{key: value for key, value in item.get("usage", {}).items() if value is not None} for item in job["artifacts"]]
            if live:
                print("Groq Studio trial:", json.dumps({"status": job["status"], "reason": job["reason"],
                      "admitted": job["dispatches"], "usage": usage}), flush=True)
            if ollama:
                print("Ollama literature trial:", json.dumps({"status": job["status"], "reason": job["reason"],
                      "admitted": job["dispatches"], "usage": usage}), flush=True)
                if report := os.getenv("CITEWISE_OLLAMA_PUBLIC_REPORT"):
                    Path(report).write_text(json.dumps(job, indent=2), encoding="utf-8")
            self.assertEqual(job["status"], "awaiting_review", (job["status"], job["reason"]))
            self.assertEqual(job["dispatches"], 2)
            data = job["artifacts"][-1]["data"]
            self.assertTrue(data["claims"])
            evidence = {row["alias"]: row for row in data["evidence"]}
            self.assertEqual(len({row["source_id"] for row in evidence.values()}), 2)
            self.assertTrue(all(row["status"] == "Supported" and row["support"] for row in data["claims"]),
                            [(row["status"], row.get("reason"), row["passages"]) for row in data["claims"]])
            reviewed = client.post(f"{job_url}/review", json={"version": 1, "decision": "accepted"})
            self.assertEqual(reviewed.status_code, 200, reviewed.text)
            self.assertEqual(reviewed.json()["decision"], "accepted")
            cited = []
            used_sources = set()
            for claim in data["claims"]:
                passage = evidence[claim["support"][0]["alias"]]
                self.assertGreater(passage["page"], 0)
                used_sources.add(passage["source_id"])
                cited.append(claim["text"] + " [@source-" + passage["source_id"] + "]")
            self.assertEqual(len(used_sources), 2)
            draft["sections"][0]["body"] = "\n\n".join(cited)
            self.assertEqual(client.post(f"{project_url}/save", json={"version": 1, "project": draft}).json()["version"], 2)
            rows = client.get("/api/v1/studio/projects").json()
            persisted = next(row for row in rows if row["project"]["id"] == draft["id"])
            self.assertEqual(persisted["project"]["sections"][0]["body"], draft["sections"][0]["body"])

    def seed_public_adaptation(self, folder):
        return self.seed_indexed_public_papers(folder, "Parameter-efficient adaptation of language models",
            "Compare prefix tuning and low-rank adaptation.",
            [("acl.pdf", "Prefix-Tuning: Optimizing Continuous Prompts for Generation"),
             ("lora.pdf", "LoRA: Low-Rank Adaptation of Large Language Models")])

    def seed_indexed_public_papers(self, folder, topic, objectives, papers):
        self.embeddings = LocalEmbeddings(Path("storage/models"))
        self.app.state.ingestion_service.embeddings = self.embeddings
        draft = project("Literature review")
        draft.update(topic=topic, objectives=objectives, candidates=[], approved=[])
        draft["sections"][0]["body"] = ""
        for filename, title in papers:
            identifier = str(uuid4())
            content = (folder / filename).read_bytes()
            _, pages = extract_pages(content, max_pages=30, max_characters=250_000)
            chunks = create_chunks(pages[:2], self.embeddings.tokenizer())
            self.vectors.save("writer", identifier, chunks, self.embeddings.embed([chunk.text for chunk in chunks]))
            self.mongo[self.db]["papers"].insert_one({"_id": identifier, "owner_id": "writer", "status": "ready",
                 "file_hash": hashlib.sha256(content).hexdigest(), "updated_at": "trial", "chunk_count": len(chunks),
                 "filename": filename, "publication_identity": {"title": title, "status": "library_record"}})
            source_id = f"source-{len(draft['candidates'])}"
            draft["candidates"].append({"id": source_id, "paperId": identifier, "title": title})
            draft["approved"].append(source_id)
        return draft

    @unittest.skipUnless(os.getenv("CITEWISE_OLLAMA_MANUSCRIPT") == "1", "explicit local manuscript trial required")
    def test_ollama_compact_manuscript(self):
        self.assertRegex(os.environ["CITEWISE_STUDIO_TEST_MONGO_URI"], r"^mongodb://127\.0\.0\.1:[0-9]+$")
        transport = OllamaRESTTransport()
        transport.preflight()
        self.app.state.orchestra_transport = transport
        self.app.include_router(orchestra)
        draft = self.seed_public_adaptation(Path(os.environ["CITEWISE_OLLAMA_TEST_PDFS"]))
        draft.update(mode="new", paperType="Review", researchQuestions="How do prefix tuning and LoRA adapt a frozen language model?")
        draft["sections"] = [{"id": identity, "title": heading, "body": ""} for identity, heading in [
            ("abstract", "Abstract"), ("methods", "Adaptation methods"), ("lit", "Literature review"), ("references", "References")
        ]]
        url = f"/api/v1/studio/projects/{draft['id']}"
        collection = f"{url}/orchestra/runs"
        with TestClient(self.app) as client:
            self.assertEqual(client.post(f"{url}/save", json={"version": 0, "project": draft}).status_code, 200)
            start = client.post(collection, json={"version": 1, "task": "manuscript", "prepare_matrix": True,
                "instructions": "Describe the two adaptation mechanisms, with no numerical results or model examples. Keep every factual sentence short and cite an exact supporting passage."})
            self.assertEqual(start.status_code, 202, start.text)
            detail_url = f"{collection}/{start.json()['id']}"

            async def run():
                while leased := await self.app.state.orchestra_runs.claim(uuid4().hex, True):
                    await execute_step(self.app, leased)

            client.portal.call(run)
            detail = client.get(detail_url).json()
            print(json.dumps({"status": detail["status"], "reason": detail["reason"], "stages": detail["stages"],
                  "dispatches": detail["dispatches"], "artifacts": [{"role": artifact["role"], "section": artifact["section"],
                  "usage": artifact["usage"], "claims": [claim["status"] for claim in artifact["data"].get("claims", [])]}
                  for artifact in detail["artifacts"]]}), flush=True)
            # Unified engine: the run saves each step into the project and finishes "completed" after one
            # batched final verification; nothing is inserted by hand.
            self.assertEqual(detail["status"], "completed", detail["reason"])
            self.assertEqual(detail["stages"][:2], ["matrix", "matrix"])
            self.assertIn("final_verify", detail["stages"])
            self.assertEqual(detail["stages"][-1], "references")
            self.assertTrue(any(row["data"]["cells"] for row in detail["artifacts"] if row["role"] == "matrix"))
            saved = client.get(url).json()
            project_data, version = saved["project"], saved["version"]
            bodies = {row["id"]: row["body"] for row in project_data["sections"]}
            self.assertTrue(all(bodies[key].strip() for key in ("methods", "lit", "abstract")), bodies)
            self.assertFalse(any("[@source-" in body or re.search(r"\[\d+\]", body) for key, body in bodies.items()
                                 if key != "references"))
            live = [claim for claim in project_data["claims"] if claim["text"] in bodies.get(claim["sectionId"], "")]
            sourced = [claim for claim in live if claim.get("passageId")]
            self.assertTrue(sourced)
            self.assertTrue(all(claim["sourceId"] in project_data["approved"] and claim["status"] in {"Supported", "Partially supported"}
                                for claim in sourced), [(claim["status"], claim["text"]) for claim in sourced])
            self.assertTrue(all(claim["status"] == "Framing" for claim in live if not claim.get("passageId")))
            self.assertEqual(project_data["verification"]["status"], "complete")
            reopened = next(item for item in client.get("/api/v1/studio/projects").json() if item["project"]["id"] == draft["id"])
            self.assertEqual(reopened["project"]["sections"], project_data["sections"])
            draft["sections"] = project_data["sections"]
            blocked = client.post(f"{url}/orchestra/export", json={"version": version, "format": "docx"})
            self.assertEqual((blocked.status_code, blocked.json()["detail"]["code"]), (422, "unverified_export_reference"))
            self.assertTrue(blocked.json()["detail"]["references"])  # the affected sources are named
            status = client.get(f"{url}/orchestra/reference-status").json()["references"]
            self.assertTrue(status and not any(row["verified"] for row in status.values()))
            # Populate this isolated fixture with publisher/registry metadata after
            # proving that the export does not accept unchecked Library identities.
            identities = [
                {"status": "verified_published", "doi": "10.18653/v1/2021.acl-long.353",
                 "authors": ["Xiang Lisa Li", "Percy Liang"], "year": 2021, "venue": "ACL-IJCNLP"},
                {"status": "verified_preprint", "doi": "10.48550/arXiv.2106.09685",
                 "authors": ["Edward J. Hu", "Yelong Shen", "Phillip Wallis", "Zeyuan Allen-Zhu",
                             "Yuanzhi Li", "Shean Wang", "Lu Wang", "Weizhu Chen"], "year": 2021, "venue": "arXiv"},
            ]
            for source, identity in zip(draft["candidates"], identities):
                self.mongo[self.db]["papers"].update_one({"_id": source["paperId"]},
                    {"$set": {"publication_identity": {"title": source["title"], **identity}}})
            # The review reads the current Library status, not the status saved when the bibliography was written.
            status = client.get(f"{url}/orchestra/reference-status").json()["references"]
            self.assertTrue(all(row["verified"] for row in status.values()), status)
            exported = client.post(f"{url}/orchestra/export", json={"version": version, "format": "docx"})
            self.assertEqual(exported.status_code, 200, exported.headers.get("content-type"))
            self.assertTrue(exported.content.startswith(b"PK"))

    @unittest.skipUnless(os.getenv("CITEWISE_OLLAMA_PHYSICS") == "1", "explicit local physics trial required")
    def test_live_public_physics_matrix(self):
        self.assertRegex(os.environ["CITEWISE_STUDIO_TEST_MONGO_URI"], r"^mongodb://127\.0\.0\.1:[0-9]+$")
        transport = OllamaRESTTransport()
        transport.preflight()
        self.app.state.orchestra_transport = transport
        self.app.include_router(orchestra)
        folder = Path(os.environ["CITEWISE_OLLAMA_TEST_PDFS"])
        draft = self.seed_indexed_public_papers(folder, "Gravitational-wave observation of a binary black hole merger",
            "Characterize the observed signal, detector network and analysis.",
            [("physics.pdf", "GW190521: A Binary Black Hole Merger with a Total Mass of 150 Solar Masses")])
        draft["reference"] = draft["candidates"][0]
        url = f"/api/v1/studio/projects/{draft['id']}"
        collection = f"{url}/orchestra/runs"
        with TestClient(self.app) as client:
            self.assertEqual(client.post(f"{url}/save", json={"version": 0, "project": draft}).status_code, 200)
            started = client.post(collection, json={"version": 1, "task": "matrix"})
            self.assertEqual(started.status_code, 202, started.text)

            async def run():
                leased = await self.app.state.orchestra_runs.claim(uuid4().hex, True)
                await execute_step(self.app, leased)

            client.portal.call(run)
            detail = client.get(f"{collection}/{started.json()['id']}").json()
            self.assertEqual(detail["status"], "awaiting_review", detail["reason"])
            artifact, = detail["artifacts"]
            self.assertTrue(artifact["data"]["cells"])
            _, pages = extract_pages((folder / "physics.pdf").read_bytes(), max_pages=30, max_characters=250_000)
            for cell in artifact["data"]["cells"]:
                page = next(row for row in pages if row.page_number == cell["page"])
                self.assertIn(" ".join(cell["quote"].split()), " ".join(page.text.split()))
            print("Physics matrix:", detail["dispatches"], [(cell["column"], cell["page"]) for cell in artifact["data"]["cells"]],
                  artifact["usage"], flush=True)

    @unittest.skipUnless(os.getenv("CITEWISE_OLLAMA_REMAINING") == "1", "explicit local follow-up trial required")
    def test_ollama_remaining_studio_agents(self):
        self.assertRegex(os.environ["CITEWISE_STUDIO_TEST_MONGO_URI"], r"^mongodb://127\.0\.0\.1:[0-9]+$")
        only = set(os.getenv("CITEWISE_OLLAMA_ONLY", "").split(",")) - {""}

        def selected(stage):
            if only and stage not in only:
                self.skipTest("outside this focused local rerun")

        transport = OllamaRESTTransport()
        transport.preflight()
        self.app.include_router(orchestra)
        self.app.state.orchestra_transport = transport
        self.app.state.studio_model_runtime = StudioModelRuntime(transport, None)
        self.app.state.discovery_service = PaperDiscoveryService(AcademicClient())
        folder = Path(os.environ["CITEWISE_OLLAMA_TEST_PDFS"])
        draft = self.seed_public_adaptation(folder)
        draft.update(mode="new", researchQuestions="How do prefix tuning and LoRA limit the parameters updated during adaptation?")
        draft["sections"][0]["body"] = "Prefix tuning keeps the language model parameters frozen."
        draft["suggestions"] = [{"id": "prior-question", "sectionId": "s", "task": "Ask about selected text",
                                  "question": "What stays frozen during prefix tuning?", "text": "", "state": "dismissed"}]
        project_url = f"/api/v1/studio/projects/{draft['id']}"
        with TestClient(self.app) as client:
            self.assertEqual(client.post(f"{project_url}/save", json={"version": 0, "project": draft}).status_code, 200)
            with self.subTest(workflow="Start New Research: planning and gaps"):
                selected("plan")
                response = client.post(f"{project_url}/prepare", json={"version": 1})
                self.assertEqual(response.status_code, 200, response.text)
                plan = response.json()
                print("Ollama planning:", plan["origin"], "evidence", len(plan["evidence"]), "gaps", len(plan["opportunities"]), flush=True)
                self.assertEqual(plan["origin"], "ai_review_required")
                self.assertTrue(plan["plan"]["objectives"] and plan["outline"] and plan["evidence"])
                self.assertTrue(plan["opportunities"])
                for item in plan["opportunities"]:
                    self.assertTrue(item.get("evidenceIds"))

            stages = [
                ("outline", "Propose a concise comparison outline for these two approaches."),
                ("matrix", "Extract short verbatim passages about the methods. Omit findings or limitations without exact evidence."),
                ("section", "Write one factual sentence about prefix tuning keeping the underlying language model frozen."),
                ("refine", "Rephrase the existing sentence without adding facts. Use evidence from Prefix-Tuning."),
            ]
            for task, instructions in stages:
                with self.subTest(agent=task):
                    selected(task)
                    payload = {"version": 1, "task": task, "instructions": instructions}
                    if task in {"section", "refine"}:
                        payload["section_id"] = "s"
                    collection = f"{project_url}/orchestra/runs"
                    started = client.post(collection, json=payload)
                    self.assertEqual(started.status_code, 202, started.text)
                    job_url = f"{collection}/{started.json()['id']}"

                    async def run_job():
                        while leased := await self.app.state.orchestra_runs.claim(uuid4().hex, True):
                            await execute_step(self.app, leased)

                    client.portal.call(run_job)
                    job = client.get(job_url).json()
                    print("Ollama agent:", task, job["status"], job.get("reason"),
                          [artifact.get("usage") for artifact in job["artifacts"]], flush=True)
                    self.assertEqual(job["status"], "awaiting_review", job.get("reason"))
                    output = job["artifacts"][-1]["data"]
                    if task == "outline":
                        self.assertTrue(output["section_plan"] and output["evidence"])
                    elif task == "matrix":
                        self.assertTrue(any(artifact["data"]["cells"] for artifact in job["artifacts"]))
                    else:
                        self.assertTrue(output["claims"])
                        self.assertTrue(all(row["status"] == "Supported" and row["support"] for row in output["claims"]),
                                        [(row["status"], row.get("reason")) for row in output["claims"]])

            with self.subTest(agent="research assistant"):
                selected("assistant")
                question = {"version": 1, "section_id": "s",
                    "task": "Ask about selected text", "selected": draft["sections"][0]["body"],
                    "instructions": "Answer with one short factual sentence. In prefix tuning do the base language model parameters remain frozen?"}
                response = client.post(f"{project_url}/write", json=question)
                self.assertEqual(response.status_code, 200, response.text)
                preview = response.json()
                print("Ollama assistant:", preview["semantic_verification"], "requests", preview["dispatch_count"], flush=True)
                self.assertEqual(preview["provider"], "Ollama")
                self.assertTrue(preview["claims"])
                self.assertTrue(all(row["status"] == "Supported" and row.get("supporting_quote") for row in preview["claims"]),
                                [(row["status"], row.get("reason")) for row in preview["claims"]])
                repeat = client.post(f"{project_url}/write", json=question).json()
                self.assertTrue(repeat["cache_hit"])
                self.assertEqual(repeat["dispatch_count"], 0)
                self.assertEqual(repeat["claims"], preview["claims"])

            with self.subTest(workflow="Write Similar Research Paper: reference topics"):
                selected("topics")
                similar = {**draft, "id": str(uuid4()), "mode": "similar", "reference": draft["candidates"][0]}
                self.assertEqual(client.post(f"/api/v1/studio/projects/{similar['id']}/save",
                                             json={"version": 0, "project": similar}).status_code, 200)
                records = [
                    {**crossref("The Power of Scale for Parameter-Efficient Prompt Tuning",
                                "10.18653/v1/2021.emnlp-main.243", 2021),
                     "author": [{"given": "Brian", "family": "Lester"}],
                     "container-title": ["Proceedings of EMNLP"],
                     "abstract": "Soft prompt tuning learns continuous prompts with frozen language models. "
                                 "The authors compare it with prefix tuning and study the effect of increasing model size."},
                    {**crossref("P-Tuning: Prompt Tuning Can Be Comparable to Fine-tuning Across Scales and Tasks",
                                "10.18653/v1/2022.acl-short.8", 2022),
                     "author": [{"given": "Xiao", "family": "Liu"}],
                     "container-title": ["Proceedings of ACL"],
                     "abstract": "P-Tuning v2 evaluates continuous prompts with frozen language models "
                                 "across model sizes and natural language understanding tasks."},
                ]
                with self.assertLogs("uvicorn.error", level="INFO") as captured, patch(
                    "app.services.paper_discovery.requests.get", side_effect=provider_responses(records, [])
                ):
                    response = client.get(f"/api/v1/studio/projects/reference-topics/{similar['reference']['paperId']}")
                for log_record in captured.records:
                    payload = getattr(log_record, "citewise_event", {})
                    if payload.get("event") in {"studio_topic_generation", "studio_recommendation_validation",
                                                "studio_final_recommendations", "studio_duplicate_removal"}:
                        print(json.dumps(payload), flush=True)
                self.assertEqual(response.status_code, 200, response.text)
                directions = response.json()
                print("Ollama reference topics:", directions["origin"], "directions", len(directions["directions"]),
                      "requests", directions["model_dispatch_count"], flush=True)
                self.assertEqual(directions["origin"], "ai")
                self.assertTrue(directions["directions"])
                self.assertTrue(all(item["evidence"] and item["sources"] for item in directions["directions"]))

    def test_persistence_discovery_permissions_retrieval_and_recovery(self):
        draft = self.seed(*FIXTURES[0])
        topic = draft["topic"]
        url = f"/api/v1/studio/projects/{draft['id']}"
        self.app.state.discovery_service = PaperDiscoveryService(AcademicClient())
        listing = provider_responses([crossref(topic)], [openalex(topic)])
        with TestClient(self.app) as client:
            first = client.post(f"{url}/save", json={"version": 0, "project": draft})
            self.assertEqual(first.status_code, 200)
            self.assertEqual(first.json()["version"], 1)
            with patch("app.services.paper_discovery.requests.get", side_effect=listing) as transport:
                discovery_body = {"topic": topic}
                response = client.post("/api/v1/discovery/studio", json=discovery_body)
                self.assertEqual(response.status_code, 200)
                payload = response.json()
                # Crossref, OpenAlex relevance search, and the OpenAlex open-access query that supplies
                # accessible alternatives when full text is unavailable.
                self.assertEqual(payload["dispatch_count"], 3)
                self.assertTrue(any(row["sources"] == ["Crossref", "OpenAlex"] for row in payload["results"]))
                self.assertEqual(client.post("/api/v1/discovery/studio", json=discovery_body).json()["dispatch_count"], 0)
                self.assertEqual(transport.call_count, 3)
                self.assertIn("open_access.is_oa:true", str(transport.call_args_list))
            response = client.post(f"{url}/write", json={"version": 1, "section_id": "s", "task": "Draft section"})
            self.assertEqual(response.status_code, 200)
            preview = response.json()
            self.assertEqual({row["source_id"] for row in preview["evidence"]}, {"source-0", "source-1", "source-2"})
            for excerpt in FIXTURES[0][2]:
                self.assertTrue(any(row["page"] == 2 and excerpt in row["text"] for row in preview["evidence"]))
            self.assertEqual(preview["metadata_only_or_unavailable"], 2)
            self.assertEqual(client.post(f"{url}/write", headers={"X-Test-Owner": "other"},
                                         json={"version": 1, "section_id": "s", "task": "Draft section"}).status_code, 404)
            draft["sections"][0]["body"] = "Approved review section."
            self.assertEqual(client.post(f"{url}/save", json={"version": 1, "project": draft}).json()["version"], 2)
            stale = {**draft, "title": "Stale"}
            self.assertEqual(client.post(f"{url}/save", json={"version": 1, "project": stale}).status_code, 409)
        with TestClient(self.app) as new_session:
            recovered = new_session.get("/api/v1/studio/projects").json()[0]
            self.assertEqual(recovered["project"], draft)
            self.assertEqual(recovered["version"], 2)
            self.assertEqual(new_session.get("/api/v1/studio/projects", headers={"X-Test-Owner": "other"}).json(), [])


    def test_mock_gemini_review_uses_three_pdfs_and_saves_only_approved_text(self):
        outcomes = (
            ("The field study followed cracks for 18 months.", "The field study lasted 81 months.",
             "The laboratory study used a cyclic loading protocol."),
            ("The survey included 24 interpreters.", "The survey included 42 interpreters.",
             "The interviews examined interpretation by telephone."),
        )
        for fixture, (supported, wrong, unchecked) in zip(FIXTURES, outcomes):
            with self.subTest(topic=fixture[0]):
                draft = self.seed(*fixture)
                url = f"/api/v1/studio/projects/{draft['id']}"
                excerpts = fixture[2]
                class Transport:
                    calls = 0
                    def generate_content(self, model, payload):
                        self.calls += 1
                        sent = json.loads(payload["contents"][0]["parts"][0]["text"])
                        assert model == "gemini-3.1-pro-preview"
                        assert sent["research_question"] == draft["researchQuestions"] and sent["paper_type"] == draft["paperType"]
                        aliases = [next(row["passage_id"] for row in sent["passages"] if excerpt in row["text"]) for excerpt in excerpts]
                        assert "Private control paragraph." not in str(sent) and "Uninspected record" not in str(sent)
                        generated = {"segments": [{"text": supported, "passage_id": aliases[0]},
                                                  {"text": wrong, "passage_id": aliases[0]},
                                                  {"text": unchecked, "passage_id": aliases[1]}],
                                     "missing": ["Check whether the studies used comparable sampling."]}
                        return {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(generated)}]}}],
                                "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 54}}
                class Verifier:
                    name = "mock semantic reviewer"
                    def assess(self, claims, passages):
                        return [ClaimAssessment(claim.id, "supported", [ClaimQuote(claim.cited_ids[0], excerpts[0])], [])
                                for claim in claims[:2]]
                mocked = Transport()
                self.app.state.studio_writing_adapter = GeminiStudioAdapter(mocked)
                self.app.state.studio_semantic_verifier = Verifier()
                with TestClient(self.app) as client:
                    self.assertEqual(client.post(f"{url}/save", json={"version": 0, "project": draft}).status_code, 200)
                    with self.assertLogs("uvicorn.error", level="INFO") as logs:
                        response = client.post(f"{url}/write", json={"version": 1, "section_id": "s", "task": "Draft section"})
                    self.assertEqual(response.status_code, 200)
                    preview = response.json()
                    self.assertEqual(preview["usage"]["simulated_calls"], 1)
                    self.assertEqual(preview["usage"]["input_tokens"], 120)
                    self.assertEqual(preview["dispatch_count"], 0)
                    self.assertEqual(mocked.calls, 1)
                    self.assertEqual([row["status"] for row in preview["claims"]], ["Supported", "Unsupported", "Not checked"])
                    self.assertEqual(preview["claims"][0]["page"], 2)
                    self.assertIn("WRITING VALIDATION", "\n".join(logs.output))
                    self.assertNotIn(supported, "\n".join(logs.output))
                    self.assertNotIn(excerpts[0], "\n".join(logs.output))
                    before = self.mongo[self.db]["studio_projects"].find_one({"_id": "writer:" + draft["id"]})
                    self.assertEqual(before["project"]["sections"][0]["body"], "Original text")
                    claim = preview["claims"][0]
                    passage = next(row for row in preview["evidence"] if row["id"] == claim["passage_id"])
                    draft["versions"].insert(0, {"id": "before-insert", "title": draft["title"], "sections": [dict(draft["sections"][0])]})
                    draft["sections"][0]["body"] = supported + " [@source-source-0]"
                    draft["claims"] = [{"id": "approved-trace", "text": supported, "sourceId": claim["source_id"],
                                        "status": claim["status"], "locator": str(claim["page"]), "passageId": claim["passage_id"],
                                        "passage": passage["text"], "contextVersion": preview["project_version"]}]
                    self.assertEqual(client.post(f"{url}/save", json={"version": 1, "project": draft}).json()["version"], 2)
                with TestClient(self.app) as recovered:
                    latest = next(row for row in recovered.get("/api/v1/studio/projects").json() if row["project"]["id"] == draft["id"])
                    self.assertEqual(latest["version"], 2)
                    self.assertIn("[@source-source-0]", latest["project"]["sections"][0]["body"])
                    self.assertNotIn(wrong, latest["project"]["sections"][0]["body"])
                    self.assertEqual(latest["project"]["claims"][0]["passageId"], claim["passage_id"])
                    self.assertEqual(latest["project"]["versions"][0]["sections"][0]["body"], "Original text")
                    self.assertEqual(latest["project"]["decisions"], "Organize by study method.")
