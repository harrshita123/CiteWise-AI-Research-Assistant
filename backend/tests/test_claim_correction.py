"""Author-approved scientific claim corrections: propose from approved evidence, verify, apply only after approval."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app.config import get_settings
from app.routers.orchestra import RunReview, review_correction
from app.services.claim_correction import (StaleProposal, apply_correction, confirm_issue, keep_server_owned, open_issues,
                                           record_issues, scientific_gate)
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
