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


class UnresolvedEditionReferenceTests(unittest.TestCase):
    EDITIONS = [
        {"key": "doi:10.1126/science.adh2586", "status": "verified_published", "venue": "Science", "year": 2023,
         "title": "Experimental evidence on the productivity effects of generative artificial intelligence",
         "authors": ["Shakked Noy", "Whitney Zhang"], "doi": "10.1126/science.adh2586"},
        {"key": "doi:10.2139/ssrn.4375283", "status": "registry_record", "year": 2023, "doi": "10.2139/ssrn.4375283",
         "title": "Experimental Evidence on the Productivity Effects of Generative Artificial Intelligence",
         "authors": ["Shakked Noy", "Whitney Zhang"]},
    ]

    def test_fields_every_edition_shares_name_the_work_without_choosing_an_edition(self):
        from app.services.manuscript_plan import reference_entry
        identity = {"status": "conflicting", "reason_code": "ambiguous_editions", "editions": self.EDITIONS}
        entry = reference_entry(identity, {"title": "noy-zhang-mit.pdf"})
        self.assertEqual(entry, "Shakked Noy, Whitney Zhang (2023). "
                                "Experimental Evidence on the Productivity Effects of Generative Artificial Intelligence.")
        self.assertNotIn("Science", entry)
        self.assertNotIn("doi", entry)

    def test_editions_that_disagree_give_nothing(self):
        from app.services.manuscript_plan import agreed_edition_record
        other = [self.EDITIONS[0], {**self.EDITIONS[1], "title": "A different paper"}]
        self.assertEqual(agreed_edition_record({"reason_code": "ambiguous_editions", "editions": other}), {})
        years = [self.EDITIONS[0], {**self.EDITIONS[1], "year": 2024}]
        self.assertNotIn("year", agreed_edition_record({"reason_code": "ambiguous_editions", "editions": years}))
        self.assertEqual(agreed_edition_record({"reason_code": "not_found", "editions": self.EDITIONS}), {})

    def test_draft_export_record_carries_the_agreed_fields_and_stays_unverified(self):
        from app.services.orchestra_export import reference_records
        project = {"approved": ["s1"], "candidates": [{"id": "s1", "paperId": "p1", "title": "noy-zhang-mit.pdf"}],
                   "sections": [{"title": "Results", "body": "Time fell [@source-s1]."}]}
        meta = {"p1": {"publication_identity": {"status": "conflicting", "reason_code": "ambiguous_editions",
                                                "editions": self.EDITIONS}}}
        with self.assertRaises(Exception):
            reference_records(project, meta)
        number, record = reference_records(project, meta, allow_unverified=True)["s1"]
        self.assertTrue(record["unverified"])
        self.assertEqual(record["authors"], ["Shakked Noy", "Whitney Zhang"])
        self.assertTrue(record["title"].startswith("Experimental Evidence"))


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
        # Braced, so a marker opening a table row after "\\" is not read as a spacing argument (live draft PDF failure).
        self.assertEqual(escape("漢"), "{[}U+6F22{]}")
        self.assertEqual(escape("pre\ufb01x \ufb02ow"), "prefix flow")
        # Registry author names and units use typographic hyphens and thin spaces (seen in a live final PDF export).
        self.assertEqual(escape("Freak\u2010Poli, 5\u2009mm, a\u2011b, x\u200by"), "Freak-Poli, 5\\,mm, a-b, xy")
        self.assertEqual(escape("Methods \u203a Data analysis"), "Methods \\textgreater{} Data analysis")


class MarkdownExportTests(unittest.TestCase):
    """Markdown goes through the server export with the same citation and verification rules as DOCX and LaTeX."""

    def project(self):
        return UnverifiedReferenceTests.project(self)

    def test_clean_text_gets_claim_level_citations_and_numbered_references(self):
        from app.services.orchestra_export import manuscript_markdown
        meta = {"p1": {"publication_identity": {"status": "verified_published", "title": "Shade and seedlings",
                                                "authors": ["Ana Ruiz"], "year": 2021, "doi": "10.1/abc"}}}
        text = manuscript_markdown(self.project(), meta, disclosure="Drafted with AI assistance.").decode()
        self.assertIn("Shade raised survival [1].", text)
        self.assertIn("## References", text)
        self.assertIn("[1] ", text)
        self.assertIn("## AI assistance disclosure", text)
        self.assertNotIn("DRAFT", text)
        self.assertNotIn("[@source-", text)

    def test_unverified_publication_blocks_final_and_marks_the_draft(self):
        from app.services.orchestra_export import UnverifiedReferences, manuscript_markdown
        meta = {"p1": {"publication_identity": {"status": "not_verified", "title": "Shade and seedlings"}}}
        with self.assertRaises(UnverifiedReferences):
            manuscript_markdown(self.project(), meta)
        draft = manuscript_markdown(self.project(), meta, allow_unverified=True).decode()
        self.assertIn("DRAFT", draft)
        self.assertIn("(publication metadata not yet verified)", draft)

    def test_unverified_statement_makes_a_draft_and_no_citation_style_removes_markers(self):
        from app.services.orchestra_export import manuscript_markdown
        project = self.project()
        project["claims"][0]["status"] = "Not checked"
        meta = {"p1": {"publication_identity": {"status": "verified_published", "title": "Shade and seedlings", "doi": "10.1/abc"}}}
        text = manuscript_markdown(project, meta, citation_style="none").decode()
        self.assertIn("final evidence verification is incomplete", text)
        self.assertNotIn("[1]", text.split("## References")[0])


class BibTitleCaseTests(unittest.TestCase):
    def test_acronyms_keep_their_capitals_in_sentence_case_styles(self):
        entry = bib_entry(1, {"title": "Generative AI at Work", "authors": ["Erik Brynjolfsson"], "year": 2023})
        self.assertIn("title = {Generative {AI} at Work}", entry)
        entry = bib_entry(1, {"title": "CEBench: Cost of LLM Pipelines", "authors": ["Wenbo Sun"], "year": 2024})
        self.assertIn("title = {{CEBench}: Cost of {LLM} Pipelines}", entry)
