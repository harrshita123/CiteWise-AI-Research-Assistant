"""Exported bibliographies print every validated field, and the LaTeX sandbox can use a shared work folder."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from app.services.orchestra_compiler import compile_pdf
from app.services.orchestra_export import bib_entry, manuscript_files


class BibliographyTests(unittest.TestCase):
    def test_article_entry_prints_authors_year_venue_and_doi_link(self):
        entry = bib_entry(1, {"title": "Sampling & sorting_microplastics", "authors": ["Ana Ruiz", "Bo Li"], "year": 2021,
                              "venue": "Environmental Chemistry Letters", "doi": "10.1007/s10311-021-01227-6"})
        self.assertTrue(entry.startswith("@article{ref1,"))
        for field in ("author = {Ana Ruiz and Bo Li}", "journal = {Environmental Chemistry Letters}", "year = {2021}",
                      "title = {Sampling \\& sorting\\_microplastics}",
                      "note = {\\url{https://doi.org/10.1007/s10311-021-01227-6}}"):
            self.assertIn(field, entry)

    def test_malformed_doi_is_never_turned_into_a_link_and_missing_fields_stay_missing(self):
        entry = bib_entry(2, {"title": "Untitled preprint", "doi": "10.1/x} \\input{evil}"})
        self.assertEqual(entry, "@misc{ref2,\n  title = {Untitled preprint}\n}")

    def test_article_template_loads_url_for_doi_links(self):
        project = {"title": "T", "topic": "T", "approved": [], "candidates": [], "claims": [],
                   "sections": [{"id": "a", "title": "Introduction", "body": "Text."}]}
        tex = manuscript_files(project, {}, "article")["manuscript.tex"].decode()
        self.assertIn("\\usepackage{url}", tex)


class SandboxFolderTests(unittest.TestCase):
    def test_build_folder_is_created_under_the_configured_workdir(self):
        with TemporaryDirectory() as root, patch("app.services.orchestra_compiler.compiler_available", return_value=True), \
                patch("app.services.orchestra_compiler.shutil.which", return_value="/usr/bin/docker"), \
                patch("app.services.orchestra_compiler.subprocess.run") as run:
            run.return_value.returncode = 1
            workdir = Path(root) / "latex-work"
            with self.assertRaises(Exception):
                compile_pdf({"manuscript.tex": b"x"}, "img@sha256:" + "a" * 64, str(workdir))
            source = next(part for part in run.call_args.args[0] if part.startswith("type=bind,source=") and part.endswith("/src,readonly"))
            self.assertIn(str(workdir.resolve()), str(Path(source.split("source=")[1].split(",")[0]).resolve()))


if __name__ == "__main__":
    unittest.main()


class VersionSafeReferenceTests(unittest.TestCase):
    PREPRINT = {"status": "verified_preprint", "title": "A Survey on Hallucination", "authors": ["Lei Huang", "Bing Qin"],
                "year": 2023, "arxiv_id": "2311.05232v2"}
    JOURNAL_RECORD = {"doi": "10.1145/3703155", "venue": "ACM Transactions on Information Systems", "date": "2024-11-01"}

    def test_preprint_is_cited_as_the_preprint_that_was_read_not_the_journal_record(self):
        from app.services.manuscript_plan import reference_entry
        entry = reference_entry(self.PREPRINT, self.JOURNAL_RECORD)
        self.assertEqual(entry, "Lei Huang, Bing Qin (2023). A Survey on Hallucination. arXiv preprint arXiv:2311.05232v2. "
                                "https://arxiv.org/abs/2311.05232v2")
        self.assertNotIn("3703155", entry)
        bib = bib_entry(1, self.PREPRINT)
        self.assertIn("howpublished = {arXiv preprint arXiv:2311.05232v2}", bib)
        self.assertIn("\\url{https://arxiv.org/abs/2311.05232v2}", bib)

    def test_registry_fields_fill_gaps_only_for_the_same_doi(self):
        from app.services.manuscript_plan import reference_entry
        published = {"status": "verified_published", "title": "T", "authors": ["A B"], "doi": "10.1/abc"}
        self.assertEqual(reference_entry(published, {"doi": "10.1/ABC", "venue": "J", "date": "2020"}),
                         "A B (2020). T. J. https://doi.org/10.1/abc")
        self.assertEqual(reference_entry(published, {"doi": "10.9/other", "venue": "Other", "date": "2020"}),
                         "A B. T. https://doi.org/10.1/abc")


class LatexLayoutTests(unittest.TestCase):
    def test_keywords_follow_the_abstract_unnumbered(self):
        project = {"title": "T", "topic": "T", "approved": [], "candidates": [], "claims": [], "sections": [
            {"id": "a", "title": "Abstract", "body": "Summary."}, {"id": "k", "title": "Keywords", "body": "Glycemic control; Exercise"},
            {"id": "i", "title": "Introduction", "body": "Text."}]}
        tex = manuscript_files(project, {}, "article")["manuscript.tex"].decode()
        self.assertIn("\\noindent\\textbf{Keywords:} Glycemic control; Exercise", tex)
        self.assertNotIn("\\section{Keywords}", tex)
        self.assertLess(tex.index("\\end{abstract}"), tex.index("Keywords:"), )
        self.assertLess(tex.index("Keywords:"), tex.index("\\section{Introduction}"))


class UnverifiedReferenceTests(unittest.TestCase):
    def project(self):
        return {"title": "T", "topic": "T", "approved": ["s1"], "claims": [
                    {"sourceId": "s1", "status": "Supported", "text": "Shade raised survival.", "sectionId": "a"}],
                "candidates": [{"id": "s1", "paperId": "p1", "title": "Shade and seedlings", "doi": "10.1/abc"}],
                "sections": [{"id": "a", "title": "Discussion", "body": "Shade raised survival."}]}

    def test_final_export_names_the_unverified_reference_and_draft_marks_it(self):
        from app.services.orchestra_export import UnverifiedReferences
        meta = {"p1": {"publication_identity": {"status": "not_verified", "title": "Shade and seedlings"}}}
        with self.assertRaises(UnverifiedReferences) as caught:
            manuscript_files(self.project(), meta, "article")
        self.assertEqual(caught.exception.references[0]["title"], "Shade and seedlings")
        files = manuscript_files(self.project(), meta, "article", allow_unverified=True)
        tex, bib = files["manuscript.tex"].decode(), files["references.bib"].decode()
        self.assertIn("publication metadata is unverified for: Shade and seedlings", tex)
        self.assertIn("DRAFT", tex)
        self.assertIn("note = {Publication metadata not yet verified}", bib)
        self.assertNotIn("author =", bib)  # nothing is filled in for an unverified record


class AuthorFieldTests(unittest.TestCase):
    def test_affiliations_listed_as_authors_are_dropped_and_comma_names_braced(self):
        entry = bib_entry(1, {"title": "T", "venue": "J", "year": 2025, "doi": "10.1000/x", "unverified": True, "authors": [
            "Department of Electrical, Faculty of Engineering, Universiti Kebangsaan Malaysia, 43600", "Seri Mustaza", "Smith, John"]})
        self.assertIn("author = {Seri Mustaza and {Smith, John}}", entry)
        self.assertNotIn("Department", entry)
        self.assertEqual(entry.count("note ="), 1)
        self.assertIn("note = {Publication metadata not yet verified. \\url{https://doi.org/10.1000/x}}", entry)


class UnicodeEscapeTests(unittest.TestCase):
    def test_scientific_symbols_become_latex_math_and_unknown_characters_stay_visible(self):
        from app.services.orchestra_export import escape
        self.assertEqual(escape("∼10 M⊙"), "$\\sim$10 M$\\odot$")
        self.assertEqual(escape("α ≤ 0.5"), "$\\alpha$ $\\leq$ 0.5")
        self.assertEqual(escape("CO₂ m²"), "CO$_{2}$ m\\textsuperscript{2}")
        self.assertEqual(escape("Lazić — “ok”"), "Lazić — “ok”")
        self.assertEqual(escape("漢"), "[U+6F22]")
