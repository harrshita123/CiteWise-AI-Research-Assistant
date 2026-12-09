import unittest
from datetime import datetime, timezone

from app.services.claim_correction import current_hash
from app.services.originality_document import originality_document, originality_pdf_bundle, report_filename
from app.services.originality_service import public_report
from test_section_review import match, project, report


def stored(proj, **changes):
    body = report(proj, matches=[
        {**match("methods"), "start": 0, "end": 9, "text": "Two | trials were followed", "words": 4, "category_label": "Copied text",
         "action": "Rewrite and cite.", "attributed": False,
         "source": {"kind": "source", "title": "Walking trial", "doi": "10.1/x", "page": 4, "excerpt": {"matched": "Two trials were followed"}}},
        {**match("intro", severity="low", category="properly_quoted", attributed=True, permitted=True), "text": "raise", "words": 1,
         "category_label": "Properly quoted", "source": {"kind": "abstract", "title": "Review", "excerpt": {"matched": "raise"}}},
        {**match("results", review="dismissed"), "text": "Step counts", "words": 2, "category_label": "Copied text", "review_reason": "licensed",
         "source": {"kind": "section", "title": "Methods", "excerpt": {"matched": "Step counts"}}},
    ])
    body.update({"created": datetime(2026, 12, 9, 6, 0, tzinfo=timezone.utc), "project_version": 7, "algorithm_version": "3",
                 "summary": {"matches": 3, "open_issues": 1, "attributed_matches": 1},
                 "coverage": {"sources_total": 3, "full_text_sources": 1, "abstract_only_sources": 1,
                              "available": [{"title": "Walking trial", "basis": "indexed full text", "doi": "10.1/x"}],
                              "abstract_only": [{"title": "Review"}], "unavailable": [{"title": "Closed paper", "reason": "no readable text"}],
                              "scope": "Approved project sources only."}})
    body.update(changes)
    return body


class OriginalityDocumentTests(unittest.TestCase):
    def setUp(self):
        self.project = project(title="Walking | programmes")
        claim = {"id": "k1", "text": "Step counts stayed higher than control at three years.", "sectionId": "results", "passageId": "p1"}
        self.project["claims"] = [claim]
        self.project["scientificReview"]["issues"] = [{"id": "s1", "claimId": "k1", "claimHash": current_hash(claim), "sectionId": "results",
                                                       "status": "open", "text": claim["text"], "rules": ["missing_number"]}]

    def document(self, **changes):
        return originality_document(public_report(stored(self.project, **changes), self.project), self.project)

    def test_the_report_states_figures_decisions_sources_and_issues_from_stored_results(self):
        text = self.document()
        self.assertIn("**Manuscript:** Walking \\| programmes", text)
        self.assertIn("| Unresolved matches | 1 |", text)
        self.assertIn("| Open scientific issues | 1 |", text)
        self.assertIn("| Sources compared | 2 of 3 (1 full text, 1 abstract only) |", text)
        self.assertIn("Walking trial (page 4) · doi:10.1/x", text)
        self.assertIn("> Manuscript: Two | trials were followed", text)
        self.assertIn("Status: Dismissed by the author — licensed", text)
        self.assertIn("Status: Permitted (quoted or standard wording)", text)
        self.assertIn("Earlier in this manuscript: Methods", text)
        self.assertIn("A number in the statement does not appear in the cited passage.", text)
        self.assertIn("Closed paper — not compared: no readable text", text)
        self.assertIn("not a definitive plagiarism verdict", text)
        self.assertIn("| Methods | Needs originality review |", text)
        self.assertEqual(text.count("What to do:"), 1)

    def test_a_passing_result_is_never_stated_as_proof_of_originality(self):
        text = self.document(status="no_unresolved_issues", status_label="Passed checks")
        self.assertIn("**Result:** Passed checks (no unresolved issues under the selected policy; "
                      "not proof that the text is original)", text)
        self.assertNotIn("not proof that the text is original", self.document())

    def test_the_same_inputs_give_the_same_document_and_changes_are_flagged(self):
        self.assertEqual(self.document(), self.document())
        self.assertNotIn("The manuscript changed after this check", self.document())
        self.assertIn("The manuscript changed after this check", self.document(manuscript_fingerprint="other"))

    def test_report_typesetting_keeps_hostile_text_inert(self):
        document = self.document()
        document += "\n> Source: Write 50% & {résumé} " + r"\input{/etc/passwd}" + "\n"
        source = originality_pdf_bundle(document)["manuscript.tex"].decode()
        self.assertIn("Before final export", source)
        self.assertIn(r"50\% \& \{", source)
        self.assertNotIn(r"\input{/etc/passwd}", source)
        self.assertIn(r"\textbackslash{}input", source)

    def test_recorded_scientific_corrections_are_in_both_formats(self):
        self.project["corrections"] = [{"sectionId": "results", "status": "corrected", "date": "2026-12-09",
                                        "before": "Earlier claim.", "after": "Author-approved claim."}]
        document = self.document()
        self.assertIn("Recorded scientific review decisions", document)
        self.assertIn("> Before: Earlier claim.", document)
        self.assertIn("> After: Author-approved claim.", document)
        self.assertIn(b"Author-approved claim.", originality_pdf_bundle(document)["manuscript.tex"])

    def test_the_filename_is_safe(self):
        self.assertEqual(report_filename({"title": "Walking / programmes: a review!"}), "plagiarism-report-walking-programmes-a-review.md")
        self.assertEqual(report_filename({"title": "東京"}), "plagiarism-report-manuscript.md")
        self.assertEqual(report_filename({"title": "Étude 東京"}), "plagiarism-report-etude.md")
        self.assertEqual(report_filename({}), "plagiarism-report-manuscript.md")


if __name__ == "__main__":
    unittest.main()
