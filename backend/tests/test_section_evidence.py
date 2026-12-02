"""Evidence-first section preparation: statements that serve the section, a paragraph plan, and a ledger of what
other sections already state. Passages come from unrelated fields so no rule depends on one topic."""
import unittest

from app.services.section_evidence import ledger, section_findings, sentence_target_for, source_statements, writing_plan

AGRI = ("Article history Received 3 May 2021. Cover crops reduced nitrate leaching by 30% on sandy soils over three seasons. "
        "Yields of the following maize crop were unchanged. 12. Smith J, Lee K. Soil nitrogen. Agron J. 2019; 4: 1-9.")
MED = ("Abstract Background: Hypertension is common. In the trial, home blood-pressure monitoring lowered systolic pressure by "
       "4 mmHg at 12 months. A limitation is that adherence was self-reported and follow-up was short.")
CS = ("Retrieval augmentation reduced unsupported answers in long-form question answering. The effect was smaller for "
      "numerical questions, which remain an open problem for future research.")


def evidence():
    return [{"alias": "p1", "text": AGRI, "paper_id": "a"}, {"alias": "p2", "text": MED, "paper_id": "b"},
            {"alias": "p3", "text": CS, "paper_id": "c"}]


class SourceStatements(unittest.TestCase):
    def test_headers_reference_entries_and_fragments_are_not_findings(self):
        rows = source_statements(AGRI)
        self.assertIn("Cover crops reduced nitrate leaching by 30% on sandy soils over three seasons.", rows)
        self.assertFalse(any("Received" in row or "Agron J" in row for row in rows))
        self.assertEqual(source_statements("Parks cooled the surrounding streets by two degrees in summer and"), [])


class Findings(unittest.TestCase):
    def test_statements_other_sections_rely_on_are_set_aside(self):
        project = {"sections": [{"id": "x", "body": "Cover crops cut nitrate losses."}],
                   "claims": [{"sectionId": "x", "text": "Cover crops cut nitrate losses.", "status": "Supported",
                               "supportingQuote": "Cover crops reduced nitrate leaching by 30% on sandy soils over three seasons."}]}
        _, findings = section_findings(evidence(), "nitrate leaching blood pressure retrieval", "theme", project, "d", minimum=2)
        self.assertNotIn("Cover crops reduced nitrate leaching by 30% on sandy soils over three seasons.", [text for _, text in findings])
        # With too few fresh statements the reused one is offered rather than leaving the section empty.
        _, scarce = section_findings(evidence()[:1], "nitrate leaching", "theme", project, "d", minimum=4)
        self.assertTrue(scarce)

    def test_limitation_and_gap_sections_lead_with_their_own_kind_of_statement(self):
        _, findings = section_findings(evidence(), "evidence", "limitations", {"sections": [], "claims": []}, "d")
        self.assertIn("limitation", findings[0][1].casefold())
        _, gaps = section_findings(evidence(), "evidence", "gaps", {"sections": [], "claims": []}, "d")
        self.assertRegex(gaps[0][1], r"future research|limitation")

    def test_selected_passages_keep_ids_and_only_selected_text(self):
        passages, findings = section_findings(evidence(), "nitrate blood pressure retrieval", "theme", {"sections": [], "claims": []}, "d")
        self.assertEqual({row["alias"] for row in passages}, {alias for alias, _ in findings})
        self.assertTrue(all("Received" not in row["text"] for row in passages))


class Plan(unittest.TestCase):
    def test_comparison_points_pair_two_sources(self):
        _, findings = section_findings(evidence(), "outcomes", "comparative", {"sections": [], "claims": []}, "d")
        plan = writing_plan(findings, evidence(), "comparative")
        self.assertTrue(plan)
        sources = {row["alias"]: row["paper_id"] for row in evidence()}
        self.assertTrue(all(len({sources[alias] for alias in point["passages"]}) == 2 for point in plan))

    def test_plan_covers_findings_in_a_few_points(self):
        _, findings = section_findings(evidence(), "outcomes", "discussion", {"sections": [], "claims": []}, "d")
        plan = writing_plan(findings, evidence(), "discussion")
        self.assertLessEqual(len(plan), 3)
        self.assertEqual({point["point"] for point in plan}, {"interpret"})

    def test_sentence_target_never_exceeds_usable_findings(self):
        self.assertEqual(sentence_target_for([("p1", "a")] * 3, "seven to ten"), "2 to 3")
        self.assertEqual(sentence_target_for([("p1", "a")] * 12, "seven to ten"), "seven to ten")

    def test_ledger_lists_only_statements_still_in_other_sections(self):
        project = {"sections": [{"id": "a", "body": "Kept statement here."}, {"id": "b", "body": ""}],
                   "claims": [{"sectionId": "a", "text": "Kept statement here.", "status": "Supported"},
                              {"sectionId": "a", "text": "Removed statement.", "status": "Supported"},
                              {"sectionId": "b", "text": "Own section.", "status": "Supported"}]}
        self.assertEqual(ledger(project, "b"), ["Kept statement here."])
