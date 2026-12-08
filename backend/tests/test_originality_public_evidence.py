"""Offline review cases from Experiment 1 of the published audiovisual Stroop study.

Source: https://doi.org/10.1371/journal.pone.0210736 (CC BY), PDF pages 5 and 7.
The method fixture ends after the condition count. The results fixture omits the
standard deviations to isolate condition/value binding. No model is dispatched.
"""

import unittest

from app.services.revision_evidence import evidence_gaps, linked_bundle
from test_originality import doc, run


METHOD = "Participants completed an AV Stroop task adapted from Donohue et al. [45], with four conditions."
RESULT = "Mean accuracy results were as follows: incongruent = 94.8%, congruent = 96.8%, audio-only = 96.9%, and visual-only = 96.0%."
CROSS_PAGE = ("Experiment 1 used an AV Stroop task adapted from Donohue et al.; "
              "mean accuracy for the incongruent condition was 94.8%.")


class PublicEvidenceTests(unittest.TestCase):
    def test_cited_verbatim_copy_requires_originality_review(self):
        report = run(METHOD, [doc(METHOD, page=5)], [{"sectionId": "s", "text": METHOD, "sourceId": "s1"}])
        match, = report["matches"]
        self.assertEqual((match["category"], match["permitted"]), ("cited_excessive_copy", False))

    def test_unattributed_quote_requires_source_attribution(self):
        report = run(f'“{METHOD}”', [doc(METHOD, page=5)])
        match, = report["matches"]
        self.assertEqual((match["category"], match["permitted"]), ("missing_attribution", False))

    def test_attributed_quote_is_preserved(self):
        text = f'“{METHOD}”'
        report = run(text, [doc(METHOD, page=5)], [{"sectionId": "s", "text": text, "sourceId": "s1"}])
        match, = report["matches"]
        self.assertEqual((match["category"], match["permitted"]), ("attributed_quotation", True))
        self.assertEqual(report["metrics"]["adjusted_similarity"], 0.0)

    def test_cross_page_scope_keeps_original_evidence_and_page_locators(self):
        method = {"id": "paper:0:methods", "sourceId": "s1", "locator": "5", "experiment": "Experiment 1"}
        result = {"id": "paper:1:results", "sourceId": "s1", "locator": "7", "experiment": "Experiment 1"}
        bundle, components, conflicts = linked_bundle(CROSS_PAGE, [(method, METHOD), (result, RESULT)])
        self.assertEqual([(row["locator"], row["text"]) for row in bundle], [("5", METHOD), ("7", RESULT)])
        self.assertEqual([row["status"] for row in components], ["supported", "supported"])
        self.assertEqual(conflicts, [])
        self.assertEqual(linked_bundle(CROSS_PAGE, [(method, METHOD),
                                                   ({**result, "experiment": "Experiment 2"}, RESULT)])[0], [])

    def test_distinct_conditions_cannot_share_a_measured_value(self):
        correct = "Mean accuracy for the incongruent condition was 94.8%."
        self.assertEqual(evidence_gaps(correct, RESULT), [])
        self.assertIn("conflicting_condition_value", evidence_gaps(correct.replace("94.8%", "96.9%"), RESULT))

    def test_adjacent_result_does_not_establish_a_different_method(self):
        wrong = "The incongruent condition in the PET study produced 94.8% accuracy."
        self.assertIn("missing_method_or_named_term", evidence_gaps(wrong, RESULT))

    def test_unreported_longitudinal_claim_stays_unresolved(self):
        self.assertIn("missing_finding", evidence_gaps("The accuracy gain persisted six months after the task.", RESULT))
