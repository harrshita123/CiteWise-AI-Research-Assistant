"""Author-requested section rewrites: checked proposals that change nothing until the author approves them.

Mocked model responses and an in-memory project store; no inference.
"""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app.config import get_settings
from app.routers.orchestra import RunReview, review_rewrite
from app.services.orchestra_runs import new_job, plan_job
from test_originality_revision import COPIED, PAPER, Harness, project

REWRITE = "In older adults, pedometer-guided walking yielded roughly two thousand additional steps per day."
AUTHORED = "The author independently recorded this methodological context."


def proposal_reply(status="supported"):
    return AsyncMock(side_effect=[
        {"segments": [{"text": REWRITE, "kind": "published_claim", "evidence_ids": ["e1"]}], "missing": []},
        {"reviews": [{"claim_id": "k1", "status": status, "source_id": "e1", "quote": COPIED,
                      "opposing_source_id": None, "opposing_quote": None}]},
    ])


class RewriteProposalTests(unittest.TestCase):
    def setUp(self):
        settings = get_settings().model_copy(update={"orchestra_originality_rewrite_proposals_enabled": True,
                                                     "orchestra_automatic_originality_revision_enabled": False})
        patcher = patch("app.services.orchestra_runs.get_settings", return_value=settings)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.harness = Harness(project())
        self.harness.saved["project"]["sections"][0]["body"] += "\n\n" + AUTHORED
        self.harness.saved["project"]["claims"][0]["locator"] = "5"  # the PDF page the claim was drafted from
        self.before = deepcopy(self.harness.saved)

    def propose(self, reply):
        job = self.harness.job([{"role": "originality_rewrite", "section": "intro", "estimated_batches": 2}])
        job["request"]["task"] = "originality_rewrite"
        with patch("app.services.orchestra_runs.dispatch", reply), \
             patch("app.services.orchestra_runs.check_source_versions", AsyncMock(return_value={"paper": PAPER})):
            finished = self.harness.run(job)
        job["status"] = finished.kwargs.get("final_status") or finished.args[2]
        job["artifacts"] = [finished.args[1]]
        return job, finished.args[1]["data"]

    def review(self, job, decision, version=None):
        app = SimpleNamespace(studio_repository=self.harness.state.studio_repository, originality_reports=None)
        return asyncio.run(review_rewrite(app, "owner", "project", "run", job,
                                          RunReview(version=version or self.harness.saved["version"], decision=decision)))

    def test_a_checked_rewrite_waits_for_approval_and_changes_nothing(self):
        reply = proposal_reply()
        job, data = self.propose(reply)
        self.assertEqual(job["status"], "awaiting_review")
        self.assertEqual(reply.await_count, 2)  # one rewrite and one verification call
        self.assertTrue(data["accepted"], data)
        self.assertEqual(data["reason"], "checks_passed_awaiting_approval")
        proposal = data["proposal"]
        self.assertEqual((proposal["passage_before"], proposal["passage_after"]), (COPIED, REWRITE))
        self.assertEqual(proposal["section_after"], REWRITE + "\n\n" + AUTHORED)  # the author's text is kept
        self.assertEqual(proposal["citations"][0]["quote"], COPIED)
        self.assertEqual(proposal["citations"][0]["page"], 5)
        self.assertLess(data["matched_words_after"], data["matched_words_before"])
        self.assertEqual(self.harness.saved, self.before)  # nothing saved before approval

    def test_an_approved_rewrite_is_applied_and_the_previous_version_kept(self):
        job, _ = self.propose(proposal_reply())
        outcome = self.review(job, "accepted")
        self.assertEqual(outcome["status"], "applied")
        saved = self.harness.saved["project"]
        self.assertEqual(saved["sections"][0]["body"], REWRITE + "\n\n" + AUTHORED)
        self.assertEqual(saved["sectionHistory"]["intro"][-1]["body"], COPIED + "\n\n" + AUTHORED)
        self.assertEqual([row["text"] for row in saved["claims"]], [REWRITE])
        self.assertEqual(saved["claims"][0]["sourceId"], "src")

    def test_a_rejected_rewrite_changes_nothing(self):
        job, _ = self.propose(proposal_reply())
        self.assertEqual(self.review(job, "rejected")["status"], "rejected")
        self.assertEqual(self.harness.saved, self.before)

    def test_a_rewrite_is_not_applied_after_the_section_changed(self):
        job, _ = self.propose(proposal_reply())
        edited = deepcopy(self.harness.saved)
        edited["project"]["sections"][0]["body"] += " Added later."
        edited["version"] += 1
        self.harness.saved = edited
        with self.assertRaises(HTTPException) as raised:
            self.review(job, "accepted")
        self.assertEqual(raised.exception.status_code, 409)
        self.assertEqual(self.harness.saved, edited)

    def test_a_rewrite_the_verifier_rejects_is_reported_and_cannot_be_applied(self):
        job, data = self.propose(proposal_reply(status="unsupported"))
        self.assertFalse(data["accepted"])
        self.assertEqual(data["reason"], "evidence_not_fully_supported")
        self.assertNotIn("proposal", data)
        self.assertEqual(self.harness.saved, self.before)
        with self.assertRaises(HTTPException) as raised:
            self.review(job, "accepted")
        self.assertEqual(raised.exception.status_code, 409)
        self.assertEqual(self.review(job, "rejected")["status"], "closed")
        self.assertEqual(self.harness.saved, self.before)

    def test_author_written_text_is_not_offered_for_a_model_rewrite(self):
        self.harness.saved["project"]["claims"][0]["origin"] = "author"
        reply = proposal_reply()
        _, data = self.propose(reply)
        self.assertFalse(data["accepted"])
        self.assertEqual(reply.await_count, 0)
        self.assertEqual(self.harness.saved["project"]["sections"][0]["body"], COPIED + "\n\n" + AUTHORED)

    def test_the_task_plans_two_model_calls_for_one_section(self):
        self.assertEqual(plan_job("originality_rewrite", [], "intro"),
                         [{"role": "originality_rewrite", "section": "intro", "estimated_batches": 2}])


if __name__ == "__main__":
    unittest.main()
