"""Deterministic figure and table suggestions, and their export."""
import io
import unittest
import zipfile

from app.services.manuscript_visuals import comparison_table, selection_flow, suggestions
from app.services.orchestra_docx import manuscript_docx
from app.services.orchestra_export import manuscript_files

ROW = {"objective": "“This review examines AI for crop disease detection.” · p. 1", "methods": "Not found in retrieved passages",
       "population": "Not reported", "findings": "“Detection accuracy exceeded 95 percent in field images.” · p. 7",
       "limitations": "“Few datasets were collected outside laboratories.” · p. 9"}


def project(rows=2):
    candidates = [{"id": f"s{index}", "title": f"Study {index}", "authors": f"Ana Ruiz{index}, Bo Li", "date": "2024",
                   "paperId": f"p{index}", "fullTextStatus": "evidence_indexed"} for index in range(rows)]
    candidates.append({"id": "meta", "title": "Metadata only", "authors": "", "date": ""})
    return {"candidates": candidates, "approved": [row["id"] for row in candidates],
            "literatureReview": {"notes": {f"s{index}": ROW for index in range(rows)}},
            "sections": [{"id": "c", "title": "Comparative Analysis", "body": "Studies differ."}],
            "claims": [{"sourceId": "s0", "status": "Supported", "text": "Studies differ.", "sectionId": "c"}]}


class VisualSuggestionTests(unittest.TestCase):
    def test_comparison_table_quotes_matrix_values_and_needs_two_studies(self):
        table = comparison_table(project())
        self.assertEqual(table["columns"][0], "Study")
        self.assertEqual(table["rows"][0][0], "Ruiz0 et al. (2024)")
        self.assertEqual(table["rows"][0][1], "“This review examines AI for crop disease detection.” (p. 1)")
        self.assertEqual(table["rows"][0][2], "Not found in retrieved passages")
        self.assertIsNone(comparison_table(project(rows=1)))  # one study is not a comparison

    def test_selection_flow_counts_come_from_the_project(self):
        figure = selection_flow(project())
        self.assertEqual(figure["concepts"].splitlines(), [
            "Records identified through academic search (n = 3)", "Approved for this review (n = 3)",
            "Full text retrieved and indexed (n = 2)", "Cited in the manuscript after verification (n = 1)"])
        self.assertTrue(all(len(line) <= 60 for line in figure["concepts"].splitlines()))
        self.assertEqual(len(suggestions(project())["figures"]), 1)


class TableExportTests(unittest.TestCase):
    def manuscript(self, accepted=True):
        data = {**project(), "title": "T", "topic": "T", "claims": []}
        data["tables"] = [{**comparison_table(project()), "accepted": accepted}]
        return data

    def test_accepted_table_follows_the_comparative_section_in_latex_and_docx(self):
        tex = manuscript_files(self.manuscript(), {}, "article")["manuscript.tex"].decode()
        self.assertIn("\\usepackage{longtable,array}", tex)
        self.assertLess(tex.index("\\section{Comparative Analysis}"), tex.index("\\begin{longtable}"))
        two_column = manuscript_files(self.manuscript(), {}, "cvpr2025")["manuscript.tex"].decode()
        self.assertIn("\\begin{table*}", two_column)
        document = zipfile.ZipFile(io.BytesIO(manuscript_docx(self.manuscript(), {}))).read("word/document.xml").decode()
        self.assertIn("<w:tbl>", document)
        self.assertIn("Table 1. Comparison of the reviewed studies", document)

    def test_unaccepted_or_malformed_tables_are_not_exported(self):
        self.assertNotIn("longtable", manuscript_files(self.manuscript(accepted=False), {}, "article")["manuscript.tex"].decode())
        broken = self.manuscript()
        broken["tables"][0]["rows"] = [["only one cell"]]
        self.assertNotIn("longtable", manuscript_files(broken, {}, "article")["manuscript.tex"].decode())
