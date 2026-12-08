"""Author-approved scientific claim corrections: propose from approved evidence, verify, apply only after approval."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app.config import get_settings
from app.routers.orchestra import ManualCorrection, RunReview, correct_issue, review_correction
from app.services.claim_correction import (InvalidStatement, StaleProposal, apply_correction, confirm_issue, keep_server_owned,
                                           correct_claim, manual_correction, open_issues, record_check_failure, record_issues,
                                           scientific_gate)
from test_originality_revision import PAPER, Harness, project

WRONG = ("Prefix-Tuning achieves 98-99% of full fine-tuning performance with fewer than 5% of trainable parameters "
         "on table-to-text generation.")
PASSAGE = ("LoRA and QLoRA retain 98-99% of full fine-tuning performance while training fewer than 5% of the "
           "parameters of the base model.")
PROPOSAL = ("LoRA and QLoRA retain 98-99% of full fine-tuning performance while training fewer than 5% of the "
            "base model's parameters.")
# Adds a study design the passage does not state, so the existing verifier marks it only partially supported.
DESIGN_ADDED = ("One survey reports that LoRA and QLoRA retain 98-99% of full fine-tuning performance while training "
                "fewer than 5% of the parameters of the base model.")
REVIEW = {"passage_id": "paper:14:p15", "source_id": "src", "locator": "15", "quote": PASSAGE}
CHECK = {"claim_id": "c1", "retrieval": "indexed", "rules": ["missing_method_or_named_term"], "review_passages": [REVIEW]}


def harness():
    test = Harness(project(WRONG))
    test.saved["project"]["claims"][0].update(passage=WRONG, passageId="paper:8:p9", hash="h-wrong")
    return test


def correction_job(test):
    job = test.job([{"role": "claim_correction", "section": "intro", "claim": "c1"}])
    job["request"] = {**job["request"], "task": "claim_correction", "section_id": "intro", "claim_id": "c1"}
    return job


def answers(text=PROPOSAL, status="supported"):
    return AsyncMock(side_effect=[
        {"revisions": [{"claim_id": "k1", "text": text, "evidence_ids": ["e1"]}]},
        {"reviews": [{"claim_id": "k1", "status": status, "source_id": "e1", "quote": PASSAGE,
                      "opposing_source_id": None, "opposing_quote": None}]},
    ])


class ProposalTests(unittest.TestCase):
    def propose(self, test, dispatch, check=CHECK):
        with (
            patch("app.services.orchestra_runs.prepare_revision_evidence", return_value=([], [deepcopy(check)])),
            patch("app.services.orchestra_runs.check_source_versions", AsyncMock(return_value={"paper": PAPER})),
            patch("app.services.orchestra_runs.dispatch", dispatch),
        ):
            result = test.run(correction_job(test))
        self.assertEqual(result.kwargs["final_status"], "awaiting_review")
        return result.args[1]["data"]

    def test_a_verified_proposal_is_shown_but_never_saved_before_approval(self):
        test = harness()
        dispatch = answers()
        data = self.propose(test, dispatch)
        self.assertEqual(data["status"], "proposed", data)
        self.assertEqual(dispatch.await_count, 2)  # one revision, one verification
        self.assertEqual((data["before"], data["after"]), (WRONG, PROPOSAL))
        self.assertEqual(data["citations"][0]["locator"], "15")
        self.assertEqual(data["verification"]["status"], "Supported")
        self.assertNotEqual(data["attribution"]["before"]["methods"], data["attribution"]["after"]["methods"])
        self.assertIn("similarity_before", data["overlap"])
        self.assertEqual(test.saved["project"]["sections"][0]["body"], WRONG)
        self.assertNotIn("corrections", test.saved["project"])

    def test_missing_evidence_abstains_without_a_model_call_and_is_not_retried(self):
        test = harness()
        dispatch = AsyncMock()
        data = self.propose(test, dispatch, {**CHECK, "review_passages": []})
        self.assertEqual(data["status"], "insufficient_evidence")
        dispatch.assert_not_awaited()
        self.assertEqual(test.saved["project"]["corrections"][-1]["status"], "insufficient_evidence")
        again = self.propose(test, dispatch, {**CHECK, "review_passages": []})
        self.assertEqual((again["status"], again["previous"]), ("already_attempted", "insufficient_evidence"))
        dispatch.assert_not_awaited()
        self.assertEqual(test.saved["project"]["sections"][0]["body"], WRONG)

    def test_an_unsupported_proposal_is_recorded_and_not_offered(self):
        meta = ("Prefix-tuning does not achieve 98-99% of full fine-tuning performance; the claim is unsupported by the "
                "provided extracts, which attribute this performance to LoRA and QLoRA.")
        for dispatch in (answers(status="unsupported"), answers(DESIGN_ADDED), answers(meta), answers("")):
            with self.subTest(dispatch=dispatch):
                test = harness()
                data = self.propose(test, dispatch)
                self.assertEqual(data["status"], "no_supported_proposal")
                self.assertNotIn("after", data)
                self.assertEqual(test.saved["project"]["sections"][0]["body"], WRONG)
                self.assertEqual(test.saved["project"]["corrections"][-1]["status"], "no_supported_proposal")
                self.assertEqual(len(data["rejected_proposals"]), 1)  # shown for diagnosis, never applied


class ApplyTests(unittest.TestCase):
    def proposal(self):
        test = harness()
        record_issues(test.saved["project"], [CHECK], "preflight")
        data = ProposalTests.propose(ProposalTests(), test, answers())
        return test, data

    def test_approval_applies_the_exact_proposal_with_history_audit_and_evidence(self):
        test, data = self.proposal()
        updated = deepcopy(test.saved["project"])
        self.assertEqual(scientific_gate(updated)["code"], "scientific_review_unresolved")
        entry = apply_correction(updated, data, "run")
        self.assertEqual(updated["sections"][0]["body"], PROPOSAL)
        claim = updated["claims"][0]
        self.assertEqual((claim["text"], claim["status"], claim["passageId"]), (PROPOSAL, "Supported", "paper:14:p15"))
        self.assertEqual(claim["evidencePassages"][0]["text"], PASSAGE)
        self.assertEqual(updated["sectionHistory"]["intro"][-1]["body"], WRONG)
        self.assertEqual((entry["before"], entry["after"], entry["evidenceRecheck"]["status"]), (WRONG, PROPOSAL, "passed"))
        self.assertEqual(updated["scientificReview"]["issues"][0]["status"], "corrected")
        self.assertEqual(scientific_gate(updated)["code"], "")

    def test_a_stale_proposal_is_never_applied(self):
        test, data = self.proposal()
        updated = deepcopy(test.saved["project"])
        updated["sections"][0]["body"] += " The author added a sentence."
        before = deepcopy(updated)
        with self.assertRaises(StaleProposal):
            apply_correction(updated, data, "run")
        self.assertEqual(updated, before)

    def test_router_applies_on_approval_and_records_rejection(self):
        for decision in ("accepted", "rejected"):
            with self.subTest(decision=decision):
                test, data = self.proposal()
                job = {"request": {"task": "claim_correction"}, "status": "awaiting_review",
                       "artifacts": [{"role": "claim_correction", "data": data}]}
                app = SimpleNamespace(studio_repository=test.state.studio_repository, originality_reports=None)
                result = asyncio.run(review_correction(app, "owner", "project", "run", job,
                                                       RunReview(version=test.saved["version"], decision=decision)))
                saved = test.saved["project"]
                if decision == "accepted":
                    self.assertEqual(result["status"], "applied")
                    self.assertEqual(saved["sections"][0]["body"], PROPOSAL)
                else:
                    self.assertEqual(result["status"], "rejected")
                    self.assertEqual(saved["sections"][0]["body"], WRONG)
                    self.assertEqual(saved["corrections"][-1]["status"], "rejected")
                    self.assertTrue(open_issues(saved))

    def test_router_refuses_a_stale_version(self):
        test, data = self.proposal()
        job = {"request": {"task": "claim_correction"}, "status": "awaiting_review",
               "artifacts": [{"role": "claim_correction", "data": data}]}
        app = SimpleNamespace(studio_repository=test.state.studio_repository, originality_reports=None)
        with self.assertRaises(HTTPException) as raised:
            asyncio.run(review_correction(app, "owner", "project", "run", job,
                                          RunReview(version=test.saved["version"] + 1, decision="accepted")))
        self.assertEqual(raised.exception.status_code, 409)
        self.assertEqual(test.saved["project"]["sections"][0]["body"], WRONG)


class IssueTests(unittest.TestCase):
    def test_similarity_decisions_and_browser_saves_cannot_clear_a_scientific_issue(self):
        data = project(WRONG)
        data["claims"][0]["hash"] = "h"
        record_issues(data, [CHECK], "run")
        data["originality"] = {"status": "no_unresolved_issues"}  # a similarity decision leaves the issue open
        self.assertEqual(scientific_gate(data)["open"], 1)
        browser = deepcopy(data)
        browser["scientificReview"] = {"issues": []}
        browser["corrections"] = [{"status": "applied"}]
        keep_server_owned(data, browser)
        self.assertEqual(browser["scientificReview"], data["scientificReview"])
        self.assertNotIn("corrections", browser)
        self.assertEqual(scientific_gate(browser)["open"], 1)

    def test_author_confirmation_closes_the_issue_with_an_audit_note(self):
        data = project(WRONG)
        data["claims"][0]["hash"] = "h"
        record_issues(data, [CHECK], "run")
        issue, = open_issues(data)
        entry = confirm_issue(data, issue["id"], "Checked page 15 of the approved PDF.")
        self.assertEqual((entry["status"], entry["note"]), ("author_confirmed", "Checked page 15 of the approved PDF."))
        self.assertEqual(scientific_gate(data)["code"], "")
        with self.assertRaises(StaleProposal):
            confirm_issue(data, issue["id"], "Checked again.")

    def test_review_only_originality_step_records_issues_and_skips_flagged_claims(self):
        test = Harness(project())
        settings = get_settings().model_copy(update={"orchestra_automatic_originality_revision_enabled": True})
        with (
            patch("app.services.orchestra_runs.get_settings", return_value=settings),
            patch("app.services.orchestra_runs.prepare_revision_evidence", return_value=([], [deepcopy(CHECK)])),
            patch("app.services.orchestra_runs.check_source_versions", AsyncMock(return_value={"paper": PAPER})),
        ):
            result = test.run(test.job([{"role": "originality_check", "attempt": 0}]))
        data = result.args[1]["data"]
        self.assertEqual(data["scientific_issues"], 1)
        self.assertEqual(result.kwargs["extend"], [])  # the flagged claim is left for the author, not rewritten
        self.assertIn("intro", data["needs_author"])
        self.assertEqual(scientific_gate(test.saved["project"])["open"], 1)


if __name__ == "__main__":
    unittest.main()


INDEXED = {"id": "paper:14:p15", "text": "Background. " + PASSAGE + " Further text.", "sourceId": "src", "locator": "15",
           "sourceFormat": "pdf", "identity": "verified_published", "version": ["index-v2"], "title": "Walking trial"}
AUTHOR_TEXT = ("LoRA and QLoRA retained 98-99% of full fine-tuning performance while training fewer than 5% of the "
               "base model's parameters.")


class ManualCorrectionTests(unittest.TestCase):
    def issue(self):
        data = deepcopy(harness().saved["project"])
        record_issues(data, [CHECK], "preflight")
        issue, = open_issues(data)
        return data, issue

    def test_an_author_edit_that_passes_the_evidence_rules_is_applied_with_history_and_audit(self):
        data, issue = self.issue()
        result = manual_correction(data, issue["id"], issue["claimHash"], AUTHOR_TEXT, INDEXED)
        self.assertEqual(result["status"], "applied", result)
        self.assertEqual(data["sections"][0]["body"], AUTHOR_TEXT)
        self.assertEqual(data["sectionHistory"]["intro"][-1]["body"], WRONG)
        claim = data["claims"][0]
        self.assertEqual((claim["passageId"], claim["locator"], claim["status"]), ("paper:14:p15", "15", "Supported"))
        entry = data["corrections"][-1]
        self.assertEqual((entry["method"], entry["before"], entry["after"]), ("author_edit", WRONG, AUTHOR_TEXT))
        # Recorded as an evidence-rule check, never as an independent scientific review.
        self.assertEqual(entry["verification"], {"method": "deterministic_evidence_rules", "status": "passed",
                                                 "independent_review": False})
        self.assertEqual(entry["evidenceRecheck"]["status"], "passed")
        self.assertEqual(data["scientificReview"]["issues"][0]["status"], "corrected")
        self.assertEqual(scientific_gate(data)["code"], "")

    def test_an_edit_the_cited_passage_does_not_support_is_not_applied(self):
        data, issue = self.issue()
        before = deepcopy(data)
        result = manual_correction(data, issue["id"], issue["claimHash"],
                                   "LoRA and QLoRA retained 90% of full fine-tuning performance with 2% of parameters.", INDEXED)
        self.assertEqual(result["status"], "evidence_check_failed")
        self.assertTrue(result["rules"])
        self.assertEqual(data, before)
        entry = record_check_failure(data, data["claims"][0], "LoRA retained 90%.", result)
        self.assertEqual(entry["status"], "evidence_check_failed")
        self.assertEqual(scientific_gate(data)["open"], 1)  # still open; the failed check is only recorded

    def test_a_correction_can_move_the_citation_to_another_approved_source(self):
        data, issue = self.issue()
        data["approved"].append("src2")
        data["candidates"].append({"id": "src2", "title": "Adapter survey", "paperId": "paper2"})
        other = {**INDEXED, "id": "paper2:3:p4", "sourceId": "src2", "locator": "4"}
        result = manual_correction(data, issue["id"], issue["claimHash"], AUTHOR_TEXT, other)
        self.assertEqual(result["status"], "applied")
        self.assertEqual((data["claims"][0]["sourceId"], data["claims"][0]["locator"]), ("src2", "4"))
        self.assertEqual(data["corrections"][-1]["attribution"]["after"]["sourceId"], "src2")

    def test_stale_or_invalid_author_edits_change_nothing(self):
        data, issue = self.issue()
        before = deepcopy(data)
        with self.assertRaises(StaleProposal):
            manual_correction(data, issue["id"], "an-older-hash", AUTHOR_TEXT, INDEXED)
        with self.assertRaises(InvalidStatement):
            manual_correction(data, issue["id"], issue["claimHash"], "LoRA and", INDEXED)
        self.assertEqual(data, before)
        manual_correction(data, issue["id"], issue["claimHash"], AUTHOR_TEXT, INDEXED)
        with self.assertRaises(StaleProposal):  # already corrected: a second submission is refused
            manual_correction(data, issue["id"], issue["claimHash"], AUTHOR_TEXT, INDEXED)

    def test_router_applies_the_edit_and_rechecks_similarity_with_the_server_side_passage(self):
        test = harness()
        record_issues(test.saved["project"], [CHECK], "preflight")
        issue, = open_issues(test.saved["project"])
        reports = SimpleNamespace()
        app = SimpleNamespace(studio_repository=test.state.studio_repository, paper_repository=test.state.paper_repository,
                              ingestion_service=None, originality_reports=reports)
        checked = AsyncMock(return_value={"status": "no_unresolved_issues", "metrics": {"adjusted_similarity": 3.1},
                                          "summary": {"open_issues": 0}})
        request = SimpleNamespace(app=SimpleNamespace(state=app))
        body = ManualCorrection(version=test.saved["version"], claim_hash=issue["claimHash"], text=AUTHOR_TEXT,
                                source_id="src", passage_id="paper:14:p15", apply=True)
        user = SimpleNamespace(id="owner")
        with (
            patch("app.routers.orchestra.check_origin"), patch("app.routers.orchestra.state", return_value=app),
            patch("app.routers.orchestra.source_passages", return_value={"paper:14:p15": INDEXED}),
            patch("app.routers.orchestra.originality_check", checked),
        ):
            preview = asyncio.run(correct_issue("00000000-0000-0000-0000-000000000001", issue["id"],
                                                body.model_copy(update={"apply": False}), request, user))
            self.assertEqual(preview["status"], "ready")
            self.assertEqual((preview["preview"]["sectionBefore"], preview["preview"]["sectionAfter"]), (WRONG, AUTHOR_TEXT))
            self.assertEqual(test.saved["project"]["sections"][0]["body"], WRONG)  # a preview saves nothing
            checked.assert_not_awaited()
            result = asyncio.run(correct_issue("00000000-0000-0000-0000-000000000001", issue["id"], body, request, user))
            self.assertEqual(result["status"], "applied")
            self.assertEqual(result["originality"]["adjusted_similarity"], 3.1)
            self.assertEqual(checked.await_args.kwargs["trigger"], "manual_correction")
            self.assertEqual(test.saved["project"]["sections"][0]["body"], AUTHOR_TEXT)
            stale = body.model_copy(update={"version": result["version"]})
            with self.assertRaises(HTTPException) as raised:  # the issue is closed now
                asyncio.run(correct_issue("00000000-0000-0000-0000-000000000001", issue["id"], stale, request, user))
            self.assertEqual(raised.exception.status_code, 409)


class ReleaseDefaultsTests(unittest.TestCase):
    def test_review_only_release_defaults_and_experimental_proposals_are_refused(self):
        from app.config import Settings
        from app.routers.orchestra import StartRun, start_run
        self.assertFalse(Settings.model_fields["orchestra_automatic_originality_revision_enabled"].default)
        self.assertFalse(Settings.model_fields["orchestra_ai_claim_correction_enabled"].default)
        defaults = get_settings().model_copy(update={"orchestra_ai_claim_correction_enabled": False})
        body = StartRun(version=1, task="claim_correction", section_id="intro", claim_id="c1")
        with patch("app.routers.orchestra.check_origin"), patch("app.routers.orchestra.get_settings", return_value=defaults):
            with self.assertRaises(HTTPException) as raised:
                asyncio.run(start_run("00000000-0000-0000-0000-000000000001", body, SimpleNamespace(), SimpleNamespace(id="owner")))
        self.assertEqual(raised.exception.status_code, 409)


class StandaloneCheckTests(unittest.TestCase):
    def test_a_review_only_originality_check_records_scientific_issues_without_a_model_call(self):
        from app.routers.originality import review_flagged_claims
        from app.services.originality_service import run_check
        test = Harness(project())
        dispatch = AsyncMock()

        async def scenario():
            report = await run_check(test.state, "owner", "project", deepcopy(test.saved))
            self.assertEqual(report["status"], "revision_required")
            with (
                patch("app.routers.originality.prepare_revision_evidence", return_value=([], [deepcopy(CHECK)])),
                patch("app.services.orchestra_runs.dispatch", dispatch),
            ):
                return await review_flagged_claims(test.state, "owner", "project", deepcopy(test.saved), report)

        result = asyncio.run(scenario())
        self.assertEqual((result["recorded"], result["open"]), (1, 1))
        self.assertEqual(test.saved["version"], result["version"])
        self.assertEqual(scientific_gate(test.saved["project"])["code"], "scientific_review_unresolved")
        dispatch.assert_not_awaited()
        again = asyncio.run(review_flagged_claims(test.state, "owner", "project", deepcopy(test.saved),
                                                  {"status": "no_unresolved_issues", "_id": "r2"}))
        self.assertEqual((again["recorded"], again["open"]), (0, 1))  # a clear similarity report does not close it


class StatementCorrectionTests(unittest.TestCase):
    def test_a_cited_statement_behind_a_similarity_match_can_be_reworded_with_its_evidence(self):
        from app.routers.orchestra import correct_statement
        test = harness()  # no scientific issue: the claim is only behind a similarity match
        claim = test.saved["project"]["claims"][0]
        app = SimpleNamespace(studio_repository=test.state.studio_repository, paper_repository=test.state.paper_repository,
                              ingestion_service=None, originality_reports=None)
        body = ManualCorrection(version=test.saved["version"], claim_hash="h-wrong", text=AUTHOR_TEXT, source_id="src",
                                passage_id="paper:14:p15", apply=True)
        with (
            patch("app.routers.orchestra.check_origin"), patch("app.routers.orchestra.state", return_value=app),
            patch("app.routers.orchestra.source_passages", return_value={"paper:14:p15": INDEXED}),
        ):
            result = asyncio.run(correct_statement("00000000-0000-0000-0000-000000000001", claim["id"], body,
                                                   SimpleNamespace(), SimpleNamespace(id="owner")))
        self.assertEqual(result["status"], "applied")
        saved = test.saved["project"]
        self.assertEqual(saved["sections"][0]["body"], AUTHOR_TEXT)
        self.assertEqual((saved["claims"][0]["status"], saved["claims"][0]["checkMethod"]), ("Supported", "deterministic_evidence_rules"))
        self.assertEqual(saved["corrections"][-1]["method"], "author_edit")

    def test_author_written_statements_are_edited_in_the_editor_not_here(self):
        data = deepcopy(harness().saved["project"])
        data["claims"][0]["origin"] = "author"
        with self.assertRaises(InvalidStatement):
            correct_claim(data, "c1", "h-wrong", AUTHOR_TEXT, INDEXED)


class DuplicateWordingTests(unittest.TestCase):
    def test_wording_that_repeats_another_statement_is_refused_without_change(self):
        data = deepcopy(harness().saved["project"])
        data["sections"][0]["body"] = WRONG + " " + AUTHOR_TEXT
        data["claims"].append({"id": "c2", "sectionId": "intro", "text": AUTHOR_TEXT, "sourceId": "src", "origin": "generated",
                               "status": "Supported", "passageId": "paper:14:p15", "passage": PASSAGE})
        before = deepcopy(data)
        result = correct_claim(data, "c1", "h-wrong", AUTHOR_TEXT, INDEXED)
        self.assertEqual((result["status"], result["rules"]), ("evidence_check_failed", ["revision_duplicates_text"]))
        self.assertEqual(data, before)
