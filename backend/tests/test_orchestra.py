import asyncio
import json
from hashlib import sha256
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4
from zipfile import ZipFile
from io import BytesIO
from xml.etree import ElementTree

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pymongo import AsyncMongoClient

from app.dependencies import get_current_user
from app.models import UserResponse
from app.repositories.orchestra_runs import OrchestraRunRepository, now
from app.routers.orchestra import Figure, Materials, StartRun, router
from app.services.orchestra_agents import OrchestraAgents
from app.services.orchestra_compiler import compile_pdf
from app.services.orchestra_docx import WORD, manuscript_docx
from app.services.orchestra_export import archive, manuscript_files
from app.services.orchestra_materials import UPSTREAM, build_context, render_figure, snapshot, source_versions_match, version
from app.services.orchestra_runs import (
    CALL_TOKEN_RESERVATION, _validate_draft, execute_step, new_job, plan_job, verified_artifact,
)
from app.services.studio_writing import WritingProviderError


QUOTE = "Seedling survival was 80 percent in the shaded plots."
CLAIM = QUOTE
PROJECT = {"id": "project", "topic": "Restoration trial", "title": "Restoration trial", "paperType": "Observational",
           "approved": ["owned-source"], "candidates": [{"id": "owned-source", "paperId": "paper"}],
           "sections": [{"id": "abstract", "title": "Abstract", "body": ""}, {"id": "intro", "title": "Introduction", "body": ""},
                        {"id": "results", "title": "Results", "body": ""}]}
PAPER = {"_id": "paper", "status": "ready", "updated_at": "version", "file_hash": "hash",
         "chunk_count": 1, "publication_identity": {"status": "verified_fulltext", "title": "Seedling Trial",
                                                    "doi": "10.1234/trial"}}
FIGURE = Figure(chart="line", title="Survival", x="day", y="survival", data_csv="day,survival\n1,2\n3,4")
EVIDENCE = {"alias": "p1", "id": "paper:0:hash", "text": QUOTE, "paper_id": "paper", "source_id": "owned-source",
            "identity": "verified_fulltext", "title": "Source", "format": "xml", "source_format": "xml",
            "page": None, "section": "Results, paragraph 2", "version": ["hash"]}


def draft(text=CLAIM, citation="p1"):
    return {"segments": [{"text": text, "evidence_ids": [citation], "kind": "published_claim"}], "missing": []}


class SourceVersionTests(unittest.TestCase):
    def test_identity_updates_do_not_invalidate_indexed_evidence(self):
        starting = {**PAPER, "index_updated_at": "indexed"}
        expected = {"paper": version(starting)}
        verified = {**starting, "updated_at": "metadata-only", "publication_identity": {"status": "verified_published"}}
        self.assertTrue(source_versions_match(expected, {"paper": verified}))
        self.assertFalse(source_versions_match(expected, {"paper": {**verified, "index_updated_at": "reindexed"}}))
        self.assertFalse(source_versions_match(expected, {}))
        legacy = {"paper": ["hash", "version", "", "1"]}
        self.assertTrue(source_versions_match(legacy, {"paper": starting}))
        self.assertFalse(source_versions_match(legacy, {"paper": verified}))


def replies(payload, finish="STOP"):
    return {"candidates": [{"finishReason": finish, "content": {"parts": [{"text": json.dumps(payload)}]}}],
            "usageMetadata": {"promptTokenCount": 28, "candidatesTokenCount": 16, "thoughtsTokenCount": 2}}


def proposal():
    return {"section_plan": [{"title": "Canopy and seedling survival", "purpose": "Describe the comparative evidence.",
                              "points": ["Compare shade treatments"], "evidence_ids": ["p1"], "figures": [], "missing": []}],
            "search_directions": ["Canopy shade and restoration survival"]}


class AgentTests(unittest.TestCase):
    def test_cross_domain_evidence_benchmark_rejects_changed_values(self):
        corpus = Path(__file__).resolve().parents[1] / "benchmarks/paper_orchestra/evidence_cases.json"
        for case in json.loads(corpus.read_text()):
            with self.subTest(case["domain"]):
                evidence = {**EVIDENCE, "text": case["passage"], "source_format": case["format"],
                            "page": case.get("page"), "section": case.get("section")}
                candidate = _validate_draft(draft(case["claim"]), [evidence], "results")
                # Deliberately overconfident mock verdict exercises the independent numerical gate.
                result = verified_artifact(candidate, {"reviews": [{"claim_id": "claim-1", "status": "supported",
                    "source_id": "p1", "quote": case["passage"], "opposing_source_id": "", "opposing_quote": ""}]})
                self.assertEqual(result["claims"][0]["status"], case["expected"])
                self.assertEqual(result["evidence"][0]["page"], case.get("page"))
                self.assertEqual(result["evidence"][0]["section"], case.get("section"))

    def test_docx_includes_verified_citations_and_embeds_author_figure(self):
        project = {**PROJECT, "sections": [{"title": "Methods", "body": "A & B [@source-owned-source]."}]}
        figure = render_figure(FIGURE.model_dump())
        from base64 import b64decode
        png = b64decode(figure["image_png"])
        data = manuscript_docx(project, {"paper": PAPER}, [(figure, png)])
        with ZipFile(BytesIO(data)) as package:
            self.assertIsNone(package.testzip())
            document = ElementTree.fromstring(package.read("word/document.xml"))
            text = " ".join(node.text for node in document.iter(f"{{{WORD}}}t"))
            self.assertIn("A & B [1].", text)
            self.assertIn("10.1234/trial", text)
            self.assertEqual(package.read("word/media/figure-1.png"), png)
            relationships = ElementTree.fromstring(package.read("word/_rels/document.xml.rels"))
            self.assertEqual(relationships[0].get("Target"), "media/figure-1.png")

    def test_pinned_upstream_outline_validates_and_reuses_literature_task_extraction(self):
        transport = Mock()
        transport.generate_content.return_value = replies(proposal())
        adapter = OrchestraAgents(transport)
        result = adapter.run("outline", {"idea": {"topic": "Wetland restoration"}, "materials": {},
            "template": "", "guidelines": "", "passages": [{"id": "p1", "text": QUOTE}]}, "operation")
        self.assertEqual(UPSTREAM, "d9bae997e793a015ed38bb1605be9eb58c00284f")
        self.assertEqual(result["search_tasks"][0]["section"], "Introduction")
        self.assertEqual(result["section_plan"][0]["evidence_ids"], ["p1"])
        self.assertEqual(adapter.usage["input_tokens"], 28)
        transport.generate_content.assert_called_once()

    def test_literature_writer_and_refiner_use_only_one_call_each(self):
        transport = Mock()
        transport.generate_content.return_value = replies(draft())
        adapter = OrchestraAgents(transport)
        context = {"citation_bank": {"r1": {"title": "Seedling trial", "abstract": "Inspect sources.", "authors": []}}}
        for role in ("literature", "section", "refine"):
            self.assertEqual(adapter.run(role, context, "operation")["segments"][0]["evidence_ids"], ["p1"])
        self.assertEqual(transport.generate_content.call_count, 3)
        self.assertIn("REFERENCE LIBRARY", str(transport.generate_content.call_args.args[1]))
        self.assertNotIn("AIza", str(transport.generate_content.call_args.args[1]))

    def test_reject_truncation_and_malformed_output(self):
        transport = Mock()
        adapter = OrchestraAgents(transport)
        for reply, error in [(replies({}, "MAX_TOKENS"), "truncated"), (replies({"invalid": []}), "invalid_agent_output")]:
            transport.generate_content.return_value = reply
            with self.assertRaisesRegex(WritingProviderError, error):
                adapter.run("section", {"citation_bank": {}}, "operation")

    def test_rate_limit_has_no_inline_retry(self):
        transport = Mock()
        failure = RuntimeError("Private upstream text")
        failure.status_code = 429
        transport.generate_content.side_effect = failure
        with self.assertRaisesRegex(WritingProviderError, "provider_rate_limited"):
            OrchestraAgents(transport).run("section", {"citation_bank": {}}, "operation")
        transport.generate_content.assert_called_once()

    def test_source_quote_numbers_and_ids(self):
        cited = _validate_draft(draft(), [EVIDENCE], "intro")
        with self.assertRaisesRegex(WritingProviderError, "unknown_citation"):
            _validate_draft(draft(citation="invented"), [EVIDENCE], "intro")
        data = {"reviews": [{"claim_id": "claim-1", "status": "supported", "source_id": "p1",
            "quote": QUOTE, "opposing_source_id": None, "opposing_quote": None}]}
        self.assertEqual(verified_artifact(cited, data)["claims"][0]["status"], "Supported")
        bad = _validate_draft(draft("Seedling survival was 90 percent in the shaded plots."), [EVIDENCE], "intro")
        self.assertEqual(verified_artifact(bad, data)["claims"][0]["status"], "Unsupported")
        data["reviews"][0]["quote"] = "A fabricated quotation."
        self.assertEqual(verified_artifact(cited, data)["claims"][0]["status"], "Unsupported")

    def test_relevant_excerpt_does_not_support_an_unquoted_organization(self):
        exact = "Volunteers sampled sediment near freshwater rivers throughout the monitoring study."
        evidence = {**EVIDENCE, "text": exact}
        claim = 'Volunteers from “River Trust” sampled sediment near freshwater rivers throughout the monitoring study.'
        cited = _validate_draft(draft(claim), [evidence], "intro")
        data = {"reviews": [{"claim_id": "claim-1", "status": "supported", "source_id": "p1",
                            "quote": exact, "opposing_source_id": None, "opposing_quote": None}]}
        result = verified_artifact(cited, data, guard_relevance=True)["claims"][0]
        self.assertEqual((result["status"], result["reason"]), ("Unsupported", "quoted_term_missing"))
        direct = claim.replace("“River Trust”", "River Trust")
        data["reviews"][0]["quote"] = direct
        cited = _validate_draft(draft(claim), [{**evidence, "text": direct}], "intro")
        self.assertEqual(verified_artifact(cited, data, guard_relevance=True)["claims"][0]["status"], "Supported")

    def test_xml_keeps_section_locator_and_no_page_zero(self):
        chunk = SimpleNamespace(page_number=0, section="Results, paragraph 2", chunk_index=0,
                                content_hash=sha256(QUOTE.encode()).hexdigest(), text=QUOTE)
        with patch("app.services.orchestra_materials.retrieve", return_value=([("paper", chunk)], 0, False)):
            context = build_context(None, "owner", snapshot(PROJECT, {}), {"paper": PAPER}, "Results", "")
        self.assertEqual(context["evidence"][0]["source_format"], "xml")
        self.assertIsNone(context["evidence"][0]["page"])
        self.assertEqual(context["evidence"][0]["section"], "Results, paragraph 2")

    def test_plot_uses_actual_data_and_rejects_missing_values(self):
        with self.assertRaisesRegex(WritingProviderError, "valid_author_csv_required"):
            render_figure(FIGURE.model_copy(update={"data_csv": "day,survival\n1,no"}).model_dump())
        result = render_figure(FIGURE.model_dump())
        self.assertEqual((result["source"], result["row_count"]), ("author_csv", 2))
        self.assertTrue(result["image_png"].startswith("iVBOR"))
        for kind in ("line", "bar", "scatter", "distribution", "conceptual"):
            options = FIGURE.model_copy(update={"chart": kind, "concepts": "Collect samples\nAnalyze samples"})
            self.assertTrue(render_figure(options.model_dump())["image_png"].startswith("iVBOR"))

    def test_full_plan_drafts_once_per_section_then_verifies_in_one_stage(self):
        stages = plan_job("manuscript", PROJECT["sections"], None, paper_type="Observational")
        # Main sections, one batched check, then the abstract written from verified text and checked once more.
        # A body section emptied by verification gets one retry (skipped without a call when it has text).
        self.assertEqual([stage["role"] for stage in stages],
                         ["section", "results", "final_verify", "section", "section", "final_verify"])
        self.assertEqual((stages[3].get("retry"), stages[3]["estimated_batches"]), (True, 0))
        self.assertEqual(stages[-2]["section"], "abstract")
        self.assertNotIn("verify", [stage["role"] for stage in stages])

    def test_standalone_drafts_verify_before_review(self):
        for role, section in (("section", "intro"), ("refine", "intro"), ("literature", None)):
            with self.subTest(role=role):
                stages = plan_job(role, PROJECT["sections"], section)
                self.assertEqual([stage["role"] for stage in stages], [role, "verify"])
                self.assertEqual(stages[1]["draft_cursor"], 0)

    def test_manuscript_orders_conclusions_and_abstract_after_main_sections(self):
        sections = [
            {"id": name.lower(), "title": name, "body": ""}
            for name in ("Abstract", "Conclusion", "Methods", "References", "Discussion")
        ]
        stages = plan_job("manuscript", sections, None, paper_type="Experimental")
        self.assertEqual([row.get("section") for row in stages],
                         ["methods", "discussion", None, "discussion", "conclusion", "abstract", None, None])
        self.assertEqual([row["role"] for row in stages],
                         ["author_methods", "section", "final_verify", "section", "section", "section", "final_verify", "references"])
        self.assertTrue(stages[3]["retry"])
        review = plan_job("manuscript", sections, None, paper_type="Review")
        self.assertEqual(review[0]["role"], "search_methods")

    def test_optional_matrix_keeps_verifier_indices_aligned_and_skips_saved_notes(self):
        request = StartRun(task="manuscript", version=1, materials=Materials(), prepare_matrix=True)
        filled = {"notes": {"owned-source": {"methods": "Saved evidence."}}}
        for saved, expected in ((None, 1), (filled, 0)):
            with self.subTest(matrix=saved):
                record = {"version": 1, "project": {**PROJECT, "literatureReview": saved}}
                job = new_job("owner", "project", record, request, {"paper": PAPER})
                self.assertEqual(sum(row["role"] == "matrix" for row in job["stages"]), expected)
                self.assertNotIn("verify", [row["role"] for row in job["stages"]])

    def test_manuscript_does_not_repeat_completed_sections_or_literature(self):
        sections = [*PROJECT["sections"], {"id": "lit", "title": "Literature review", "body": ""}]
        sections = [{**row, "body": "Approved draft"} if row["id"] == "intro" else row for row in sections]
        stages = plan_job("manuscript", sections, None)
        self.assertEqual([row["role"] for row in stages if not row.get("retry")].count("literature"), 1)
        self.assertEqual([row["role"] for row in stages if row.get("retry")].count("literature"), 1)
        self.assertNotIn("intro", [row.get("section") for row in stages])
        self.assertEqual(plan_job("review_manuscript", sections, None), [{"role": "manuscript_review"}])

    def test_author_manuscript_archives_escaped_macros_and_validated_references(self):
        project = {**PROJECT, "sections": [{"title": "Results", "body": r"\input{/secret} Results [@source-owned-source]"}]}
        metadata = {"paper": {**PAPER, "publication_identity": {**PAPER["publication_identity"], "status": "verified_published"}}}
        for venue in ("article", "cvpr2025", "iclr2025"):
            with ZipFile(BytesIO(archive(manuscript_files(project, metadata, venue)))) as bundle:
                latex = bundle.read("manuscript.tex").decode()
                self.assertIn(r"\textbackslash{}input\{/secret\}", latex)
                self.assertNotIn(r"\input{/secret}", latex)
                self.assertIn(r"\cite{ref1}", latex)
                self.assertIn(b"10.1234/trial", bundle.read("references.bib"))
                if venue != "article":
                    self.assertIn("LICENSE-PaperOrchestra", bundle.namelist())
                    self.assertIn("{hyperref}", latex)
        with self.assertRaisesRegex(WritingProviderError, "unverified_export_reference"):
            manuscript_files(project, {}, "article")

    def test_compiler_rejects_unconfigured_or_failed_container(self):
        with self.assertRaisesRegex(WritingProviderError, "latex_sandbox_unavailable"):
            compile_pdf({"manuscript.tex": b""}, "")
        with patch("app.services.orchestra_compiler.shutil.which", return_value="/bin/docker"), \
             patch("app.services.orchestra_compiler.subprocess.run", return_value=SimpleNamespace(returncode=1)) as launch:
            with self.assertRaisesRegex(WritingProviderError, "latex_compile_failed"):
                compile_pdf({"manuscript.tex": b""}, "registry.example/tex@sha256:" + "a" * 64)
        command = launch.call_args.args[0]
        self.assertIn("--network=none", command)
        self.assertIn("--read-only", command)
        self.assertIn("-no-shell-escape", command[-1])


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_non_progressive_references_stage_without_section_is_deterministic(self):
        store = SimpleNamespace(finish_step=AsyncMock(return_value=True), fail=AsyncMock(), reserve=AsyncMock())
        record = {"version": 1, "project": PROJECT}
        job = new_job("owner", "project", record, StartRun(task="manuscript", version=1), {})
        job["request"]["task"] = "legacy_benchmark"
        job["stages"] = [{"role": "references"}]
        app = SimpleNamespace(state=SimpleNamespace(orchestra_runs=store,
            studio_repository=SimpleNamespace(find=AsyncMock(return_value=record))))

        await execute_step(app, job)

        self.assertEqual(store.finish_step.await_args.args[1]["data"]["kind"], "references")
        store.fail.assert_not_awaited()
        store.reserve.assert_not_awaited()

    async def test_assisted_plot_suggestion_cannot_modify_author_data_or_caption(self):
        store = SimpleNamespace(reserve=AsyncMock(return_value=True), finish_step=AsyncMock(return_value=True), fail=AsyncMock())
        record = {"version": 1, "project": PROJECT}
        figure = FIGURE.model_copy(update={"assisted": True, "caption": "Author caption"})
        job = new_job("owner", "project", record, StartRun(task="figure", version=1, figure=figure), {})
        transport = Mock()
        transport.generate_content.return_value = replies({"chart": "line", "title": "Suggestion", "caption": "For review"})
        app = SimpleNamespace(state=SimpleNamespace(
            orchestra_runs=store, orchestra_transport=transport,
            studio_repository=SimpleNamespace(find=AsyncMock(return_value=record)),
        ))
        await execute_step(app, job)
        self.assertEqual(store.finish_step.await_args.args[1]["data"]["text"], "For review")
        job["cursor"] = 1
        await execute_step(app, job)
        figure_artifact = store.finish_step.await_args.args[1]["data"]
        self.assertEqual((figure_artifact["caption"], figure_artifact["row_count"]), ("Author caption", 2))
        store.fail.assert_not_awaited()
        store.reserve.assert_awaited_once()
        transport.generate_content.assert_called_once()

    async def test_mocked_full_manuscript_saves_sections_progressively_and_verifies_once(self):
        saved = {"version": 1, "project": json.loads(json.dumps(PROJECT))}

        async def find(owner, project):
            return json.loads(json.dumps(saved))

        async def save(owner, project_id, version, project):
            self.assertEqual(version, saved["version"])
            saved.update(version=version + 1, project=json.loads(json.dumps(project)))
            return saved["version"]

        store = SimpleNamespace(reserve=AsyncMock(return_value=True), finish_step=AsyncMock(return_value=True), fail=AsyncMock(),
                                advance_version=AsyncMock(return_value=True))
        texts = iter([CLAIM, "In the shaded plots, 80 percent of seedlings survived."])

        def generate(_, data):
            properties = data["generationConfig"]["responseJsonSchema"]["properties"]
            if "segments" in properties:
                return replies(draft(next(texts)))
            payload = json.loads(data["contents"][0]["parts"][0]["text"])
            return replies({"reviews": [{"claim_id": claim["claim_id"], "status": "supported",
                                         "source_id": claim["passages"][0], "quote": QUOTE} for claim in payload["claims"]]})

        transport = Mock()
        transport.generate_content.side_effect = generate
        request = StartRun(task="manuscript", version=1, materials=Materials())
        job = new_job("owner", "project", saved, request, {"paper": PAPER})
        state = SimpleNamespace(orchestra_runs=store, orchestra_transport=transport, ingestion_service=None,
                                studio_repository=SimpleNamespace(find=find, save=save),
                                paper_repository=SimpleNamespace(find=AsyncMock(return_value=PAPER)))
        context = {"evidence": [EVIDENCE], "citation_bank": {}, "cache_hit": True, "failed_sources": 0}
        with patch("app.services.orchestra_runs.build_context", return_value=context):
            for cursor in range(len(job["stages"])):
                job["cursor"] = cursor
                await execute_step(SimpleNamespace(state=state), job)
                store.fail.assert_not_awaited()
                job["artifacts"].append(store.finish_step.await_args.args[1])
        project = saved["project"]
        bodies = {row["id"]: row["body"] for row in project["sections"]}
        self.assertEqual(bodies["intro"], CLAIM)
        self.assertTrue(bodies["abstract"])
        self.assertEqual(bodies["results"], "")
        self.assertNotIn("[@source-", "".join(bodies.values()))
        claims = {row["sectionId"]: row for row in project["claims"]}
        self.assertEqual(claims["intro"]["status"], "Supported")
        self.assertEqual((claims["intro"]["sourceId"], claims["intro"]["passageId"]), ("owned-source", "paper:0:hash"))
        self.assertEqual(project["verification"]["status"], "complete")
        # Two drafting calls and two batched checks (body, then abstract); no per-section verification.
        self.assertEqual(transport.generate_content.call_count, 4)
        self.assertEqual(claims["abstract"]["status"], "Supported")
        self.assertEqual(job["artifacts"][-1]["data"]["batch_count"], 1)
        self.assertEqual(store.finish_step.await_args.kwargs["final_status"], "completed")

    async def test_budget_failure_keeps_previous_artifacts(self):
        with patch("app.services.orchestra_runs.build_context", return_value={
            "evidence": [EVIDENCE], "citation_bank": {}, "cache_hit": True, "failed_sources": 0,
        }):
            record = {"version": 1, "project": PROJECT}
            job = new_job("owner", "project", record, StartRun(task="outline", version=1, materials=Materials()), {"paper": PAPER})
            store = SimpleNamespace(reserve=AsyncMock(return_value=False), find=AsyncMock(return_value={"status": "running"}),
                           fail=AsyncMock(), finish_step=AsyncMock())
            transport = Mock()
            state = SimpleNamespace(orchestra_runs=store, orchestra_transport=transport, ingestion_service=None,
                studio_repository=SimpleNamespace(find=AsyncMock(return_value=record)),
                paper_repository=SimpleNamespace(find=AsyncMock(return_value=PAPER)))
            await execute_step(SimpleNamespace(state=state), job)
        store.fail.assert_awaited_once_with(job, "budget_exhausted")
        store.finish_step.assert_not_awaited()
        transport.generate_content.assert_not_called()

    async def test_dispatched_ollama_timeout_pauses_at_current_checkpoint(self):
        from app.providers.ollama_studio import MODEL, OllamaStudioError

        record = {"version": 1, "project": PROJECT}
        request = StartRun(task="outline", version=1, materials=Materials())
        job = new_job("owner", "project", record, request, {"paper": PAPER})
        store = SimpleNamespace(reserve=AsyncMock(return_value=True), fail=AsyncMock(),
                                defer=AsyncMock(), finish_step=AsyncMock())
        transport = Mock()
        transport.name = "Ollama"
        transport.model = MODEL
        transport.generate_content.side_effect = OllamaStudioError("ollama_timeout", dispatched=True)
        state = SimpleNamespace(orchestra_runs=store, orchestra_transport=transport, ingestion_service=None,
                                studio_repository=SimpleNamespace(find=AsyncMock(return_value=record)),
                                paper_repository=SimpleNamespace(find=AsyncMock(return_value=PAPER)))
        with patch("app.services.orchestra_runs.build_context", return_value={
            "evidence": [EVIDENCE], "citation_bank": {}, "cache_hit": True, "failed_sources": 0,
        }), patch("app.services.orchestra_runs.rank_indexed_windows", return_value=[EVIDENCE]):
            await execute_step(SimpleNamespace(state=state), job)
        transport.generate_content.assert_called_once()
        store.fail.assert_awaited_once_with(job, "ollama_timeout")
        store.defer.assert_not_awaited()
        store.finish_step.assert_not_awaited()
        self.assertEqual(job["cursor"], 0)


class EndpointTests(unittest.TestCase):
    def test_owner_isolation_disabled_transport_and_local_figure_submission(self):
        app = FastAPI()
        app.include_router(router)
        project = uuid4()
        record = {"version": 3, "project": PROJECT}
        async def find(owner, key):
            return record if owner == "owner" and key == str(project) else None
        app.state.studio_repository = SimpleNamespace(find=find)
        app.state.paper_repository = SimpleNamespace(find=AsyncMock(return_value=PAPER))
        app.state.orchestra_runs = SimpleNamespace(create=AsyncMock(side_effect=lambda job: job))
        app.dependency_overrides[get_current_user] = lambda: UserResponse(id="owner", email="owner@example.org", role="user")
        with TestClient(app) as client:
            self.assertEqual(client.post(f"/api/v1/studio/projects/{uuid4()}/orchestra/runs",
                json={"version": 3, "task": "outline"}).status_code, 404)
            url = f"/api/v1/studio/projects/{project}/orchestra/runs"
            self.assertEqual(client.post(url, json={"version": 3, "task": "outline"}).status_code, 503)
            answer = client.post(url, json={"version": 3, "task": "figure", "figure": FIGURE.model_dump()})
        self.assertEqual(answer.status_code, 202)
        self.assertEqual(answer.json()["expected_dispatches"], 0)
        app.state.orchestra_runs.create.assert_awaited_once()


@unittest.skipUnless(os.getenv("ORCHESTRA_TEST_MONGO", "").startswith("mongodb://127.0.0.1:"), "requires isolated loopback MongoDB")
class MongoRunTests(unittest.IsolatedAsyncioTestCase):
    async def test_retry_and_partial_review_preserve_completed_checkpoints(self):
        async with AsyncMongoClient(os.environ["ORCHESTRA_TEST_MONGO"], serverSelectionTimeoutMS=2000) as client:
            name = "orchestra_test_" + uuid4().hex
            try:
                store = OrchestraRunRepository(client[name]["runs"])
                job = new_job("owner", "project", {"version": 1, "project": PROJECT},
                    StartRun(task="manuscript", version=1, materials=Materials()), {"paper": PAPER})
                await store.create(job)
                first = await store.claim("first", True)
                self.assertTrue(await store.finish_step(first, {"role": first["stages"][0]["role"]}))
                second = await store.claim("second", True)
                self.assertTrue(await store.defer(second, "ollama_timeout", now(), provider_retry=True))
                resumed = await store.claim("resumed", True)
                self.assertEqual((resumed["cursor"], resumed["retry_count"], len(resumed["artifacts"])), (1, 1, 1))
                await store.fail(resumed, "ollama_timeout")
                self.assertFalse(await store.review("owner", "project", job["_id"], "accepted", 1))
                self.assertTrue(await store.review("owner", "project", job["_id"], "accepted", 1, partial=True))
                final = await store.find("owner", "project", job["_id"])
                self.assertEqual((final["status"], final["cursor"], len(final["artifacts"])), ("completed", 1, 1))
            finally:
                await client.drop_database(name)

    async def test_dedup_fences_cancel_and_resume_conserve_reservations(self):
        async with AsyncMongoClient(os.environ["ORCHESTRA_TEST_MONGO"], serverSelectionTimeoutMS=2000) as client:
            name = "orchestra_test_" + uuid4().hex
            try:
                store = OrchestraRunRepository(client[name]["runs"])
                await store.ensure_indexes()
                job = new_job("owner", "project", {"version": 1, "project": PROJECT},
                              StartRun(task="outline", version=1, materials=Materials()), {"paper": PAPER})
                await asyncio.gather(store.create(job.copy()), store.create(job.copy()))
                self.assertEqual(len(await store.list("owner", "project")), 1)
                leased = await store.claim("first", True)
                self.assertTrue(await store.reserve(leased, CALL_TOKEN_RESERVATION))
                self.assertTrue(await store.cancel("owner", "project", job["_id"]))
                self.assertFalse(await store.finish_step(leased, {"role": "outline"}))
                self.assertIsNone(await store.find("other", "project", job["_id"]))
                self.assertTrue(await store.retry("owner", "project", job["_id"]))
                resumed = await store.claim("second", True)
                self.assertEqual(resumed["dispatches"], 1)
                self.assertFalse(await store.reserve(leased, CALL_TOKEN_RESERVATION))
                await store.collection.update_one({"_id": job["_id"]}, {"$set": {"lease_until": now()}})
                await asyncio.sleep(.03)
                self.assertIsNone(await store.claim("background", True))
                interrupted = await store.find("owner", "project", job["_id"])
                self.assertEqual((interrupted["reason"], interrupted["dispatches"]), ("worker_interrupted", 1))
                self.assertTrue(await store.retry("owner", "project", job["_id"]))
                final = await store.claim("third", True)
                self.assertTrue(await store.finish_step(final, {"role": "outline"}))
            finally:
                await client.drop_database(name)
