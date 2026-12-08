"""The orchestrator's bounded originality revision loop, with mocked providers and an in-memory project store."""
import asyncio
from copy import deepcopy
import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from app.routers.orchestra import Materials, StartRun
from app.services.orchestra_runs import execute_step, new_job, plan_job

COPIED = "Regular walking with a pedometer increased daily step counts by about two thousand steps in older adults."
PAPER = {"_id": "paper", "status": "ready", "file_hash": "h", "index_updated_at": "t", "embedding_model": "m", "chunk_count": 1,
         "publication_identity": {"title": "Walking trial", "status": "verified_published", "doi": "10.1/x"}}


class Reports:
    def __init__(self):
        self.rows = []

    async def cached(self, owner, project, key):
        return next((row for row in self.rows if row["cache_key"] == key and row["owner"] == owner), None)

    async def create(self, report):
        row = {"_id": uuid4().hex, **report}
        self.rows.append(row)
        return row

    async def decisions(self, owner, project):
        return {}

    async def find(self, owner, project, report):
        return next((row for row in self.rows if row["_id"] == report and row["owner"] == owner), None)


def project(body=COPIED, extra_sections=(), claims=None):
    sections = [{"id": "intro", "title": "Introduction", "body": body}, *extra_sections]
    return {"id": "project", "topic": "Walking", "title": "Walking", "paperType": "Review", "sections": sections,
            "approved": ["src"], "candidates": [{"id": "src", "title": "Walking trial", "paperId": "paper"}],
            "claims": claims if claims is not None else [{"id": "c1", "sectionId": "intro", "text": body, "sourceId": "other",
                                                          "status": "Supported", "passageIds": ["paper:0:hash"]}],
            "versions": [], "originalityPolicy": None}


class Harness:
    def __init__(self, data, request_limit=40):
        self.saved = {"version": 1, "project": data}
        self.reports = Reports()

        async def find(owner, key):
            return deepcopy(self.saved) if owner == "owner" else None

        async def save(owner, key, version, value):
            self.saved = {"version": version + 1, "project": deepcopy(value)}
            return version + 1

        class Collection:
            def get(self, where, include, limit):
                return {"documents": [f"Background. {COPIED} More."], "metadatas": [{"chunk_index": 0, "page_number": 5}]}
        self.store = SimpleNamespace(finish_step=AsyncMock(return_value=True), advance_version=AsyncMock(return_value=True),
                                     fail=AsyncMock(), defer=AsyncMock())
        self.state = SimpleNamespace(
            orchestra_runs=self.store, orchestra_transport=None, originality_reports=self.reports,
            studio_repository=SimpleNamespace(find=find, save=save),
            paper_repository=SimpleNamespace(find=AsyncMock(return_value=PAPER)),
            ingestion_service=SimpleNamespace(vectors=SimpleNamespace(collection=Collection(), paper_filter=lambda o, p: {}),
                                              embeddings=None))
        self.request_limit = request_limit

    def job(self, stages):
        return {"_id": "run", "owner": "owner", "project": "project", "project_version": self.saved["version"], "stages": stages,
                "cursor": 0, "artifacts": [], "retry_count": 0, "dispatches": 0, "request_limit": self.request_limit,
                "provider": None, "requires_model": True, "source_versions": {"paper": ["index-v2", "h", "t", "m", "1"]},
                "request": {"task": "originality_revision", "instructions": "", "length": "concise", "venue": "article"},
                "snapshot": {"idea": {"topic": "Walking", "paperType": "Review", "researchQuestions": "", "objectives": ""},
                             "references": [{"id": "src", "paperId": "paper", "title": "Walking trial"}],
                             "sections": [{"id": row["id"], "title": row["title"], "body": row["body"]} for row in self.saved["project"]["sections"]],
                             "materials": {}}}

    def run(self, job):
        asyncio.run(execute_step(SimpleNamespace(state=self.state), job))
        self.store.fail.assert_not_awaited()
        return self.store.finish_step.await_args


class PlanningTests(unittest.TestCase):
    def test_full_manuscript_ends_with_an_originality_check_and_revision_jobs_start_with_one(self):
        self.assertEqual(plan_job("originality_revision", [{"id": "a", "title": "Introduction", "body": "Text."}], None),
                         [{"role": "originality_check", "attempt": 0}])
        saved = {"version": 1, "project": {**project(""), "sections": [{"id": "intro", "title": "Introduction", "body": ""}]}}
        job = new_job("owner", "project", saved, StartRun(task="manuscript", version=1, materials=Materials()), {"paper": PAPER})
        self.assertEqual(job["stages"][-1], {"role": "originality_check", "attempt": 0})
        opted_out = new_job("owner", "project", saved, StartRun(task="manuscript", version=1, materials=Materials(),
                                                                originality_check=False), {"paper": PAPER})
        self.assertNotIn("originality_check", [row["role"] for row in opted_out["stages"]])


class RevisionLoopTests(unittest.TestCase):
    def test_failure_returns_to_literature_review_and_appends_bounded_stages(self):
        harness = Harness(project())
        call = harness.run(harness.job([{"role": "originality_check", "attempt": 0}]))
        artifact, extension = call.args[1], call.kwargs["extend"]
        self.assertEqual(artifact["data"]["status"], "revision_required")
        self.assertEqual([row["role"] for row in extension],
                         ["originality_literature", "originality_outline", "section", "final_verify", "references", "originality_check"])
        self.assertEqual(extension[2]["action"], "originality")
        self.assertEqual([row["text"] for row in extension[2]["preserve"]], [COPIED])  # supported findings travel with the rewrite
        self.assertEqual(extension[2]["preserve"][0]["passages"], ["paper:0:hash"])
        self.assertEqual(extension[-1]["attempt"], 1)
        self.assertEqual(extension[-1]["before"], artifact["data"]["report_id"])
        state = harness.saved["project"]["originality"]
        self.assertEqual((state["status"], state["attempt"]), ("regenerating", 0))

    def test_revision_limit_requests_human_review_instead_of_looping(self):
        harness = Harness(project())
        call = harness.run(harness.job([{"role": "originality_check", "attempt": 3}]))
        self.assertEqual(call.kwargs["extend"], [])
        self.assertEqual(call.args[1]["data"]["stopped"], "revision_limit")
        self.assertEqual(harness.saved["project"]["originality"]["status"], "human_review_required")

    def test_author_written_text_is_never_rewritten_automatically(self):
        harness = Harness(project(claims=[]))  # no claim covers the sentence: the author wrote it
        call = harness.run(harness.job([{"role": "originality_check", "attempt": 0}]))
        self.assertEqual(call.kwargs["extend"], [])
        self.assertEqual(call.args[1]["data"]["needs_author"], ["intro"])
        self.assertEqual(call.args[1]["data"]["stopped"], "author_text")

    def test_insufficient_model_budget_stops_before_starting_a_revision(self):
        harness = Harness(project(), request_limit=2)
        call = harness.run(harness.job([{"role": "originality_check", "attempt": 0}]))
        self.assertEqual(call.args[1]["data"]["stopped"], "revision_budget")

    def test_clean_manuscript_needs_no_revision(self):
        harness = Harness(project("Across trials, adherence declined after support ended, although counselling helped in two cohorts."))
        call = harness.run(harness.job([{"role": "originality_check", "attempt": 0}]))
        self.assertEqual(call.args[1]["data"]["status"], "no_unresolved_issues")
        self.assertEqual(call.kwargs["extend"], [])

    def test_a_rewrite_emptied_by_verification_is_restored_not_counted_as_improvement(self):
        harness = Harness(project(""))
        harness.saved["project"]["sectionHistory"] = {"intro": [{"runId": "run", "body": COPIED, "generated": {"state": "verified"},
                                                                 "claims": [{"id": "c1", "sectionId": "intro", "text": COPIED, "sourceId": "other", "status": "Supported"}]}]}
        job = harness.job([{"role": "originality_check", "attempt": 1, "before": "previous"}])
        job["artifacts"] = [{"role": "originality_check", "data": {"regenerating": ["intro"]}}]
        call = harness.run(job)
        data = call.args[1]["data"]
        self.assertEqual([(row["section"], row["words_before"], row["words_after"]) for row in data["restored"]], [("intro", 17, 0)])
        self.assertIn("supported_claims", data["restored"][0]["failed"])
        self.assertEqual(harness.saved["project"]["sections"][0]["body"], COPIED)  # the previous text came back
        self.assertEqual(data["status"], "revision_required")  # and is measured as it is, not as an empty section
        # Attempts remain, so the rolled-back section is revised again with its preserved findings.
        self.assertEqual([row["role"] for row in call.kwargs["extend"]][:3], ["originality_literature", "originality_outline", "section"])
        self.assertEqual(call.kwargs["extend"][2]["preserve"][0]["text"], COPIED)
        self.assertTrue(call.kwargs["extend"][2]["rejected"] is not None)
        self.assertEqual(harness.saved["project"]["originality"]["restored"], ["intro"])

    def test_literature_step_preserves_a_full_version_and_reassesses_sources(self):
        harness = Harness(project())
        first = harness.run(harness.job([{"role": "originality_check", "attempt": 0}]))
        literature = first.kwargs["extend"][0]
        job = harness.job([literature])
        context = {"evidence": [{"id": "paper:0:hash", "paper_id": "paper", "text": COPIED, "section": "", "page": 5,
                                 "source_format": "pdf", "title": "Walking trial", "alias": "p1"}],
                   "citation_bank": {}, "cache_hit": True, "failed_sources": 0}
        with patch("app.services.orchestra_runs.build_context", return_value=context):
            call = harness.run(job)
        data = call.args[1]["data"]
        self.assertEqual(data["sections"]["intro"]["pages"], [5])
        self.assertTrue(data["sections"]["intro"]["needs_more_sources"])  # one indexed source cannot be synthesised across
        saved = harness.saved["project"]
        self.assertEqual(saved["versions"][0]["title"], "Before originality revision 1")
        self.assertEqual(saved["versions"][0]["sections"][0]["body"], COPIED)

    def test_regeneration_avoids_copied_wording_and_keeps_the_previous_section(self):
        harness = Harness(project())
        first = harness.run(harness.job([{"role": "originality_check", "attempt": 0}]))
        section_stage = first.kwargs["extend"][2]
        job = harness.job([section_stage])
        job["request"]["task"] = "originality_revision"
        sent = {}

        def generate(_, data):
            payload = json.loads(data["contents"][0]["parts"][0]["text"])
            sent.update(payload)
            text = ("A pedometer programme for older adults was associated with roughly two thousand additional daily steps "
                    "in one trial.")
            return {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(
                {"segments": [{"text": text, "evidence_ids": [payload["passages"][0]["id"]], "kind": "published_claim"}],
                 "missing": []})}]}}], "usageMetadata": {"promptTokenCount": 28, "candidatesTokenCount": 16}}
        transport = Mock()
        transport.generate_content.side_effect = generate
        harness.state.orchestra_transport = transport
        harness.store.reserve = AsyncMock(return_value=True)
        evidence = {"id": "paper:0:hash", "paper_id": "paper", "text": f"Background. {COPIED} More.", "section": "Results",
                    "page": 5, "source_format": "pdf", "title": "Walking trial", "alias": "p1", "source_id": "src",
                    "identity": {}, "version": "v"}
        context = {"evidence": [evidence], "citation_bank": {}, "cache_hit": True, "failed_sources": 0}
        with patch("app.services.orchestra_runs.build_context", return_value=context), \
             patch("app.services.orchestra_runs.check_source_versions", AsyncMock(return_value={"paper": PAPER})):
            asyncio.run(execute_step(SimpleNamespace(state=harness.state), job))
        if harness.store.fail.await_count:
            self.fail(f"step failed: {harness.store.fail.await_args}")
        self.assertEqual(sent["draft"], "")
        self.assertTrue(any("two thousand steps in older adults" in text for text in sent["copied_wording"]))
        self.assertIn("original synthesis", sent["instructions"])
        saved = harness.saved["project"]
        self.assertEqual(saved["sectionHistory"]["intro"][-1]["body"], COPIED)  # recoverable previous text
        self.assertNotEqual(saved["sections"][0]["body"], COPIED)


@unittest.skipUnless(os.environ.get("CITEWISE_TEST_MONGO_URI"), "set CITEWISE_TEST_MONGO_URI for the MongoDB repository test")
class StageExtensionMongoTests(unittest.TestCase):
    def test_finish_step_appends_stages_atomically_and_keeps_the_run_pending(self):
        from pymongo import AsyncMongoClient
        from app.repositories.orchestra_runs import OrchestraRunRepository

        async def scenario():
            client = AsyncMongoClient(os.environ["CITEWISE_TEST_MONGO_URI"])
            name = "citewise_test_extension_" + uuid4().hex[:8]
            try:
                repository = OrchestraRunRepository(client[name]["orchestra_runs"])
                job = {"_id": "run", "owner": "o", "project": "p", "status": "running", "cursor": 0, "artifacts": [],
                       "stages": [{"role": "originality_check", "attempt": 0}], "expected_dispatches": 0, "lease": "L"}
                await repository.collection.insert_one(dict(job))
                extend = [{"role": "originality_literature"}, {"role": "section", "section": "a"},
                          {"role": "final_verify", "estimated_batches": 2}, {"role": "references"}, {"role": "originality_check"}]
                with patch.object(OrchestraRunRepository, "fence", staticmethod(lambda row: {"_id": row["_id"], "cursor": row["cursor"]})):
                    self.assertTrue(await repository.finish_step(job, {"role": "originality_check"}, "completed", extend=extend))
                stored = await repository.collection.find_one({"_id": "run"})
                self.assertEqual((stored["status"], stored["cursor"], len(stored["stages"])), ("pending", 1, 6))
                self.assertEqual(stored["expected_dispatches"], 3)  # one section draft plus two verification batches
            finally:
                await client.drop_database(name)
                await client.close()
        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
