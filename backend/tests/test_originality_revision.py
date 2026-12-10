"""The orchestrator's bounded originality revision loop, with mocked providers and an in-memory project store."""
import asyncio
from copy import deepcopy
import os
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from app.routers.orchestra import Materials, StartRun
from app.config import get_settings
from app.services.manuscript_engine import write_generated_section
from app.services.orchestra_runs import execute_step, new_job, originality_issue_delta, plan_job
from app.services.passage_revision import draft_overlap, target_passages
from app.services.revision_evidence import evidence_gaps, linked_bundle, prepare_revision_evidence

COPIED = "Regular walking with a pedometer increased daily step counts by about two thousand steps in older adults."
PAPER = {"_id": "paper", "status": "ready", "file_hash": "h", "index_updated_at": "t", "embedding_model": "m", "chunk_count": 1,
         "publication_identity": {"title": "Walking trial", "status": "verified_published", "doi": "10.1/x"}}
METHOD_CLAIM = "A controlled trial found that Ridge-Match reduced error by 12% in adults under low-light conditions."
MISSING_METHOD = "A controlled trial found that the intervention reduced error by 12% in adults."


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
            "claims": claims if claims is not None else [{"id": "c1", "sectionId": "intro", "text": body, "sourceId": "src",
                                                          "origin": "generated", "status": "Supported",
                                                          "passageId": "paper:0:hash", "passage": COPIED}],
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
                                     fail=AsyncMock(), defer=AsyncMock(), progress=AsyncMock())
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
    def test_targets_the_matched_claim_inside_a_mixed_paragraph(self):
        authored = "The author independently recorded this context. "
        adjacent = " The trial retained its original study design."
        data = project()
        body = authored + COPIED + adjacent
        section = {**data["sections"][0], "body": body}
        claims = [*data["claims"], {**data["claims"][0], "id": "c2", "text": adjacent.strip()}]
        match = {"id": "match", "start": len(authored) + 4, "end": len(authored) + 40}
        target, = target_passages(section, claims, [match])
        self.assertEqual((target["text"], target["claim_ids"], target["matched_ranges"]), (COPIED, ["c1"], [[4, 40]]))
        match["start"] = len(authored) - 3
        self.assertEqual(list(target_passages(section, claims, [match])), [])

    def test_targets_two_claims_only_when_a_match_spans_both(self):
        adjacent = " The trial retained its original study design."
        data = project()
        section = {**data["sections"][0], "body": COPIED + adjacent}
        claims = [*data["claims"], {**data["claims"][0], "id": "c2", "text": adjacent.strip()}]
        match = {"id": "match", "start": len(COPIED) - 10, "end": len(COPIED) + 10}
        target, = target_passages(section, claims, [match])
        self.assertEqual((target["text"], target["claim_ids"]), (section["body"], ["c1", "c2"]))

    def test_full_manuscript_ends_with_an_originality_check_and_revision_jobs_start_with_one(self):
        self.assertEqual(plan_job("originality_revision", [{"id": "a", "title": "Introduction", "body": "Text."}], None),
                         [{"role": "originality_check", "attempt": 0}])
        saved = {"version": 1, "project": {**project(""), "sections": [{"id": "intro", "title": "Introduction", "body": ""}]}}
        job = new_job("owner", "project", saved, StartRun(task="manuscript", version=1, materials=Materials()), {"paper": PAPER})
        self.assertEqual(job["stages"][-1], {"role": "originality_check", "attempt": 0})
        opted_out = new_job("owner", "project", saved, StartRun(task="manuscript", version=1, materials=Materials(),
                                                                originality_check=False), {"paper": PAPER})
        self.assertNotIn("originality_check", [row["role"] for row in opted_out["stages"]])


class EvidencePreflightTests(unittest.TestCase):
    def test_two_pages_cover_separate_assertions_of_the_same_experiment(self):
        method = "Experiment A used Ridge-Match to classify acoustic signals."
        result = "Experiment A reduced classification error for underwater acoustic signals by 12%."
        claim = f"{method[:-1]}; {result}"
        pages = [({"id": f"paper:{index}:hash", "sourceId": "src", "locator": str(index)}, excerpt)
                 for index, excerpt in ((2, method), (9, result))]
        bundle, coverage, conflicts = linked_bundle(claim, pages)
        self.assertEqual([row["locator"] for row in bundle], ["2", "9"])
        self.assertEqual([row["status"] for row in coverage], ["supported", "supported"])
        self.assertEqual(conflicts, [])
        self.assertEqual(linked_bundle(claim, [pages[0], (pages[1][0], result.replace("Experiment A", "Experiment B"))])[0], [])
        result_text = "Classification error for underwater acoustic signals fell by 12%."
        same_experiment = ({**pages[1][0], "experiment": "Experiment A"}, result_text)
        bundle, _, _ = linked_bundle(claim, [pages[0], same_experiment])
        self.assertEqual([row["text"] for row in bundle], [method, result_text])
        different_experiment = ({**pages[1][0], "experiment": "Experiment B"}, result_text)
        self.assertEqual(linked_bundle(claim, [pages[0], different_experiment])[0], [])
        opposing = ({**pages[1][0], "id": "paper:12:hash", "locator": "12"}, result.replace("12%", "8%"))
        conflict_bundle, _, conflicts = linked_bundle(claim, [*pages, opposing])
        self.assertEqual(conflict_bundle, [])
        self.assertEqual(conflicts[0]["locator"], "12")
        other_source = ({**pages[1][0], "sourceId": "other"}, result)
        self.assertEqual(linked_bundle(claim, [pages[0], other_source])[0], [])

    def test_preflight_recovers_non_adjacent_method_and_result_locations(self):
        method = "Experiment 2 used Ridge-Match to classify acoustic signals."
        result = "Experiment 2 reduced classification error for underwater acoustic signals by 12%."
        claim = {**project(f"{method[:-1]}; {result}")["claims"][0],
                 "passageId": "paper:4:method", "passage": method}
        indexed = [
            SimpleNamespace(chunk_index=4, page_number=2, content_hash="method", section="Methods", text=method),
            SimpleNamespace(chunk_index=20, page_number=9, content_hash="result", section="Results", text=result),
        ]

        def preview(owner, paper, offset, limit):
            self.assertEqual((owner, paper), ("owner", "paper"))
            return [chunk for chunk in indexed if offset <= chunk.chunk_index < offset + limit]

        ingestion = SimpleNamespace(vectors=SimpleNamespace(preview=preview))
        snapshot = {"references": [{"id": "src", "paperId": "paper"}]}
        with patch("app.services.revision_evidence.build_context", return_value={"evidence": []}):
            prepared, checks = prepare_revision_evidence(ingestion, "owner", snapshot,
                                                         {"paper": {**PAPER, "chunk_count": 21}}, [claim], {})
        self.assertEqual(checks[0]["retrieval"], "indexed_bundle")
        self.assertEqual(checks[0]["rules"], [])
        self.assertEqual([row["locator"] for row in prepared[0]["evidencePassages"]], ["2", "9"])

    def test_attribution_repair_counts_only_for_the_same_source_and_overlap(self):
        old = {"section_id": "intro", "category": "missing_attribution", "severity": "high", "text": COPIED,
               "source": {"source_id": "src", "page": 3}, "review": "open"}
        repaired = {**old, "category": "near_duplicate", "severity": "medium", "attributed": True}
        self.assertEqual(originality_issue_delta({"matches": [old]}, {"matches": [repaired]}, "intro"), (0, 1))
        new = {**old, "text": "Different copying"}
        self.assertEqual(originality_issue_delta({"matches": [old]}, {"matches": [new]}, "intro"), (1, 0))
        self.assertEqual(originality_issue_delta({"matches": [old]}, {"matches": [{**repaired, "source": {"source_id": "other"}}]},
                                                "intro"), (0, 0))

    def test_value_alone_does_not_cover_the_method_conditions_or_unit(self):
        self.assertEqual(evidence_gaps(METHOD_CLAIM, METHOD_CLAIM), [])
        gaps = evidence_gaps(METHOD_CLAIM, MISSING_METHOD.replace("12%", "12 kg"))
        self.assertTrue({"missing_numerical_value_or_unit", "missing_measurement_unit",
                         "missing_method_or_named_term", "missing_experimental_condition"} <= set(gaps))

    def test_attributed_finding_cannot_be_assigned_to_an_unrelated_author(self):
        claim = "Rivera et al. (2021) found that controlled walking improved mobility in adults."
        source = "Controlled walking improved mobility in adults."
        self.assertIn("misattributed_author", evidence_gaps(claim, source, ("Walking trial 2021", "A. Song")))
        self.assertNotIn("misattributed_author", evidence_gaps(claim, source, ("Walking trial 2021", "J. Rivera")))

    def test_a_complete_adjacent_passage_keeps_the_original_source_and_locator(self):
        claim = {**project(METHOD_CLAIM)["claims"][0], "passageId": "paper:4:old", "passage": MISSING_METHOD}
        nearby = SimpleNamespace(chunk_index=5, page_number=3, content_hash="new", section=None, text=METHOD_CLAIM)
        vectors = SimpleNamespace(preview=Mock(return_value=[nearby]))
        snapshot = {"references": [{"id": "src", "paperId": "paper"}]}
        with patch("app.services.revision_evidence.build_context") as ranked:
            prepared, checks = prepare_revision_evidence(SimpleNamespace(vectors=vectors), "owner", snapshot, {"paper": PAPER},
                                                         [claim], {})
        vectors.preview.assert_called_once_with("owner", "paper", offset=3, limit=3)
        ranked.assert_not_called()
        passage, = prepared[0]["evidencePassages"]
        self.assertEqual((passage["id"], passage["sourceId"], passage["locator"], passage["text"], passage["sourceFormat"],
                          passage["identity"]), ("paper:5:new", "src", "3", METHOD_CLAIM, "pdf", "verified_published"))
        self.assertIn("missing_method_or_named_term", checks[0]["stored_rules"])
        self.assertEqual((checks[0]["retrieval"], checks[0]["rules"]), ("indexed", []))
        self.assertEqual(claim["passage"], MISSING_METHOD)

    def test_early_overlap_flags_copied_prose_and_respects_a_cited_quotation(self):
        draft = {"claims": [{"claim_id": "draft-1", "kind": "published_claim", "text": COPIED, "passages": ["e1"]}],
                 "evidence": [{"alias": "e1", "source_id": "src", "text": COPIED}]}
        self.assertEqual(draft_overlap(draft, "Background", {})[0]["rule_id"], "cited_excessive_copy")
        draft["claims"][0]["text"] = '"' + COPIED + '"'
        self.assertEqual(draft_overlap(draft, "Background", {}), [])

    def test_replacing_one_comparative_claim_can_retain_the_other_verified_source(self):
        draft = {"claims": [{"claim_id": "draft-1", "kind": "published_claim", "text": COPIED, "passages": ["e1"]}],
                 "evidence": [{"id": "paper:0:hash", "alias": "e1", "source_id": "src", "text": COPIED}]}
        result = write_generated_section(project("", claims=[]), "intro", draft, "run", purpose="comparative")
        self.assertEqual(result["rejection_rules"], [{"claim_id": "draft-1", "rule_id": "comparison_requires_two_sources"}])
        result = write_generated_section(project("", claims=[]), "intro", draft, "run", purpose="comparative",
                                         existing_comparison_sources={"other-verified-source"})
        self.assertEqual(result["sentences"], 1)


class RevisionLoopTests(unittest.TestCase):
    def setUp(self):
        # The experimental automatic loop is off by default; these tests exercise it when explicitly enabled.
        settings = get_settings().model_copy(update={"orchestra_automatic_originality_revision_enabled": True})
        patcher = patch("app.services.orchestra_runs.get_settings", return_value=settings)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_release_switch_keeps_detection_and_stops_automatic_revision(self):
        harness = Harness(project())
        settings = get_settings().model_copy(update={"orchestra_automatic_originality_revision_enabled": False})
        with patch("app.services.orchestra_runs.get_settings", return_value=settings):
            result = harness.run(harness.job([{"role": "originality_check", "attempt": 0}]))
        self.assertEqual(result.kwargs["extend"], [])
        self.assertEqual(result.args[1]["data"]["stopped"], "automatic_revision_disabled")
        self.assertTrue(harness.reports.rows)
        self.assertEqual(harness.saved["project"]["sections"][0]["body"], COPIED)

    def test_same_table_cannot_lend_a_percentage_from_another_condition(self):
        passage = "Mean accuracy results were as follows: incongruent = 94.8%, audio-only = 96.9%."
        self.assertIn("conflicting_condition_value",
                      evidence_gaps("Mean accuracy for the incongruent condition was 96.9%.", passage))
        self.assertNotIn("conflicting_condition_value",
                         evidence_gaps("Mean accuracy for the incongruent condition was 94.8%.", passage))

    def test_missing_method_after_lookup_records_a_gap_without_dispatch(self):
        harness = Harness(project(METHOD_CLAIM))
        harness.saved["project"]["claims"][0].update(passage=MISSING_METHOD, passageId="paper:4:old")
        harness.state.ingestion_service.vectors.preview = Mock(return_value=[])
        stage = {"role": "section", "section": "intro", "action": "originality", "attempt": 1,
                 "passage": {"text": METHOD_CLAIM, "claim_ids": ["c1"], "digest": "target"}}
        with (
            patch("app.services.revision_evidence.build_context", return_value={"evidence": []}),
            patch("app.services.orchestra_runs.dispatch", new_callable=AsyncMock) as dispatch,
        ):
            data = harness.run(harness.job([stage])).args[1]["data"]
        self.assertEqual(data["diagnostics"]["stage"], "evidence_preflight")
        self.assertIn({"claim_id": "c1", "rule_id": "missing_method_or_named_term"}, data["diagnostics"]["rules"])
        self.assertEqual(data["author_action"], "scientific_claim_review")
        check, = data["evidence_checks"]
        self.assertEqual(check["claim_text"], METHOD_CLAIM)
        self.assertEqual(check["review_passages"][0]["quote"], MISSING_METHOD)
        dispatch.assert_not_awaited()
        self.assertEqual(harness.saved["project"]["sections"][0]["body"], METHOD_CLAIM)

    def test_rejection_diagnostics_identify_the_rule_and_keep_draft_text_out(self):
        stages = [{"role": "section", "section": "intro", "action": "originality", "attempt": 1,
                   "passage": {"text": COPIED, "claim_ids": ["c1"], "digest": "target"}}]
        private_fragment = "A fragment without a sentence ending"
        for aliases, stage, rule, incomplete in [
            (["e1"], "manuscript_validation", "fragment", True),
            (["unknown"], "proposal_citations", "unknown_citation", False),
        ]:
            with self.subTest(rule=rule):
                harness = Harness(project())
                response = {"segments": [{"text": private_fragment, "kind": "published_claim", "evidence_ids": aliases}],
                            "missing": []}
                with patch("app.services.orchestra_runs.dispatch", AsyncMock(return_value=response)) as dispatch:
                    data = harness.run(harness.job(stages)).args[1]["data"]
                self.assertEqual(data["diagnostics"]["stage"], stage)
                self.assertEqual(data["diagnostics"]["rules"], [{"claim_id": "claim-1", "rule_id": rule}])
                self.assertEqual(data["diagnostics"]["incomplete"], incomplete)
                self.assertEqual(data["diagnostics"]["citation_mapping_failed"], aliases == ["unknown"])
                self.assertNotIn(private_fragment, str(data))
                self.assertEqual(dispatch.await_count, 1)
                self.assertEqual(harness.saved["project"]["sections"][0]["body"], COPIED)
    def test_failure_returns_to_literature_review_and_appends_bounded_stages(self):
        harness = Harness(project())
        call = harness.run(harness.job([{"role": "originality_check", "attempt": 0}]))
        artifact, extension = call.args[1], call.kwargs["extend"]
        self.assertEqual(artifact["data"]["status"], "revision_required")
        self.assertEqual([row["role"] for row in extension],
                         ["originality_literature", "originality_outline", "section", "references", "originality_check"])
        self.assertEqual(extension[2]["action"], "originality")
        self.assertEqual(extension[2]["passage"]["text"], COPIED)
        self.assertEqual(extension[2]["passage"]["claim_ids"], ["c1"])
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
        harness = Harness(project(), request_limit=1)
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
        # Legacy snapshots without provable generated provenance are sent to the author.
        self.assertEqual(call.kwargs["extend"], [])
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

    def test_rejected_passage_is_never_saved_or_rescheduled(self):
        authored = "The author independently recorded this methodological context."
        harness = Harness(project())
        harness.saved["project"]["sections"][0]["body"] += "\n\n" + authored
        first = harness.run(harness.job([{"role": "originality_check", "attempt": 0}]))
        section_stage = first.kwargs["extend"][2]
        job = harness.job([section_stage])
        response = AsyncMock(return_value={"segments": [], "missing": []})
        with patch("app.services.orchestra_runs.dispatch", response), \
             patch("app.services.orchestra_runs.check_source_versions", AsyncMock(return_value={"paper": PAPER})):
            outcome = harness.run(job).args[1]
        self.assertEqual(response.await_args.args[4]["draft"], COPIED)
        self.assertEqual(response.await_args.args[4]["following_context"], "\n\n" + authored)
        self.assertEqual(outcome["data"]["reason"], "missing_revision_findings")
        self.assertEqual(response.await_count, 1)
        self.assertEqual(harness.saved["project"]["sections"][0]["body"], COPIED + "\n\n" + authored)
        follow_up = harness.job([{"role": "originality_check", "attempt": 1, "passage_review": True}])
        follow_up["artifacts"] = [outcome]
        final = harness.run(follow_up)
        self.assertEqual(final.kwargs["extend"], [])
        self.assertEqual(final.args[1]["data"]["stopped"], "no_safe_passages")

    def test_verified_improvement_replaces_only_the_matched_passage(self):
        authored = "The author independently recorded this methodological context."
        harness = Harness(project())
        harness.saved["project"]["sections"][0]["body"] += "\n\n" + authored
        first = harness.run(harness.job([{"role": "originality_check", "attempt": 0}]))
        job = harness.job([first.kwargs["extend"][2]])
        text = "In older adults, pedometer-guided walking yielded roughly two thousand additional steps per day."
        responses = AsyncMock(side_effect=[
            {"segments": [{"text": text, "kind": "published_claim", "evidence_ids": ["e1"]}], "missing": []},
            {"reviews": [{"claim_id": "k1", "status": "supported", "source_id": "e1", "quote": COPIED,
                          "opposing_source_id": None, "opposing_quote": None}]},
        ])
        with patch("app.services.orchestra_runs.dispatch", responses), \
             patch("app.services.orchestra_runs.check_source_versions", AsyncMock(return_value={"paper": PAPER})):
            result = harness.run(job).args[1]["data"]
        self.assertTrue(result["accepted"], result)
        self.assertLess(result["matched_words_after"], result["matched_words_before"])
        self.assertEqual(harness.saved["project"]["sections"][0]["body"], text + "\n\n" + authored)
        self.assertEqual(harness.saved["project"]["claims"][0]["sourceId"], "src")
        self.assertEqual(harness.saved["project"]["sectionHistory"]["intro"][-1]["body"], COPIED + "\n\n" + authored)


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
