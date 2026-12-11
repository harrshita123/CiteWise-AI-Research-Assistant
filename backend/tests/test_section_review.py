import unittest

from app.services.claim_correction import current_hash
from app.services.originality import manuscript_fingerprint
from app.services.originality_service import comparable_sections, public_report
from app.services.section_review import section_fingerprint


def project(**changes):
    body = {
        "sections": [
            {"id": "intro", "title": "Introduction", "body": "Walking programmes raise daily step counts in older adults."},
            {"id": "methods", "title": "Methods", "body": "Two trials were followed for three years in primary care."},
            {"id": "results", "title": "Results", "body": "Step counts stayed higher than control at three years."},
        ],
        "claims": [], "scientificReview": {"issues": []}, "originality": {},
    }
    body.update(changes)
    return body


def match(section, *, severity="high", category="exact_overlap", attributed=False, permitted=False, review="open"):
    return {"id": f"m-{section}-{severity}-{category}", "section_id": section, "severity": severity, "category": category,
            "attributed": attributed, "permitted": permitted, "review": review}


def report(proj, *, matches=(), similarity=None, status="revision_required", fingerprints=True):
    sections = comparable_sections(proj)
    similarity = similarity or {}
    body = {
        "_id": "r1", "status": status, "status_label": status, "policy": {"section_threshold": 30, "overall_threshold": 20},
        "manuscript_fingerprint": manuscript_fingerprint(sections), "matches": list(matches),
        "metrics": {"adjusted_similarity": 0, "sections": [
            {"section_id": row["id"], "eligible": True, "adjusted_similarity": similarity.get(row["id"], 0)} for row in sections]},
    }
    if fingerprints:
        body["section_fingerprints"] = {row["id"]: section_fingerprint(row) for row in sections}
    return body


def review(proj, stored):
    body = public_report(stored, proj)
    return {row["section_id"]: row for row in body["section_review"]}, body["next_action"]


class SectionReviewTests(unittest.TestCase):
    def test_before_any_check_every_section_is_not_checked(self):
        rows, action = review(project(), None)
        self.assertEqual({row["status"] for row in rows.values()}, {"not_checked"})
        self.assertEqual(action["code"], "check")

    def test_zero_similarity_does_not_hide_an_unsupported_scientific_statement(self):
        proj = project()
        claim = {"id": "k1", "text": "Step counts stayed higher than control at three years.", "sectionId": "results",
                 "passageId": "p1"}
        proj["claims"] = [claim]
        proj["scientificReview"]["issues"] = [{"id": "s1", "claimId": "k1", "claimHash": current_hash(claim),
                                               "sectionId": "results", "status": "open", "text": claim["text"]}]
        rows, action = review(proj, report(proj, status="no_unresolved_issues"))
        self.assertEqual(rows["results"]["similarity"], 0)
        self.assertEqual(rows["results"]["status"], "needs_scientific_review")
        self.assertEqual(rows["intro"]["status"], "eligible")
        self.assertEqual((action["code"], action["section_id"]), ("review_section", "results"))

    def test_a_permitted_attributed_quotation_overlaps_without_needing_review(self):
        proj = project()
        quoted = match("intro", severity="low", category="properly_quoted", attributed=True, permitted=True)
        rows, _ = review(proj, report(proj, matches=[quoted], similarity={"intro": 12}, status="no_unresolved_issues"))
        self.assertEqual(rows["intro"]["status"], "eligible")
        self.assertEqual(rows["intro"]["attributed_matches"], 1)

    def test_copied_passages_and_section_threshold_need_originality_review_highest_severity_first(self):
        proj = project()
        stored = report(proj, matches=[match("methods", severity="medium"), match("intro"), match("intro", severity="medium",
                                                                                                    attributed=True)],
                        similarity={"results": 34})
        rows, action = review(proj, stored)
        self.assertEqual(rows["intro"]["status"], "needs_originality_review")
        self.assertIn("2 passages closely match a source (1 cited)", rows["intro"]["reason"])
        self.assertIn("34% of this section matches sources, above the 30% limit", rows["results"]["reason"])
        self.assertEqual(action["section_id"], "intro")

    def test_the_recommended_section_is_the_first_in_review_order(self):
        proj = project()
        stored = report(proj, matches=[match("intro", severity="medium"), match("methods"), match("methods", severity="medium"),
                                       match("results")], similarity={"results": 50})
        rows, action = review(proj, stored)
        self.assertEqual({rows[key]["high_severity"] for key in ("methods", "results")}, {1})
        self.assertEqual(action["section_id"], "methods")

    def test_only_the_edited_section_needs_a_recheck(self):
        proj = project()
        stored = report(proj, matches=[match("methods")])
        proj["sections"][0]["body"] += " A new sentence."
        rows, action = review(proj, stored)
        self.assertEqual(rows["intro"]["status"], "recheck_required")
        self.assertEqual(rows["methods"]["status"], "needs_originality_review")
        self.assertEqual(rows["results"]["status"], "eligible")
        self.assertEqual(action["section_id"], "methods")

    def test_a_report_without_section_fingerprints_marks_every_section_when_the_manuscript_changed(self):
        proj = project()
        stored = report(proj, fingerprints=False, status="no_unresolved_issues")
        proj["sections"][2]["body"] = "Rewritten."
        rows, action = review(proj, stored)
        self.assertEqual({row["status"] for row in rows.values()}, {"recheck_required"})
        self.assertEqual(action["code"], "recheck")

    def test_resolved_matches_still_need_a_manuscript_recheck_before_formatting(self):
        proj = project()
        stored = report(proj, matches=[match("methods", review="resolved")])
        rows, action = review(proj, stored)
        self.assertEqual(rows["methods"]["status"], "eligible")
        self.assertEqual(action["code"], "recheck")
        rows, action = review(proj, report(proj, status="no_unresolved_issues"))
        self.assertEqual(action["code"], "format")

    def test_handed_over_minor_and_thin_evidence_sections_are_distinguished(self):
        proj = project(originality={"needsAuthor": ["intro"], "literature": {"results": {"needs_more_sources": True}}})
        stored = report(proj, matches=[match("methods", severity="low", category="close_paraphrase")],
                        status="human_review_required")
        rows, _ = review(proj, stored)
        self.assertEqual(rows["intro"]["status"], "author_review_required")
        self.assertEqual(rows["methods"]["status"], "author_review_required")
        self.assertIn("minor overlap", rows["methods"]["reason"])
        self.assertEqual(rows["results"]["status"], "insufficient_evidence")

    def test_an_empty_section_is_never_reported_as_passed(self):
        proj = project()
        proj["sections"].append({"id": "limits", "title": "Limitations", "body": ""})
        rows, _ = review(proj, report(proj, status="no_unresolved_issues"))
        self.assertEqual(rows["limits"]["status"], "insufficient_evidence")
        self.assertEqual(rows["limits"]["label"], "Insufficient evidence")
        self.assertEqual(rows["results"]["status"], "eligible")

    def test_section_fingerprints_are_not_exposed(self):
        proj = project()
        self.assertNotIn("section_fingerprints", public_report(report(proj), proj))


if __name__ == "__main__":
    unittest.main()
