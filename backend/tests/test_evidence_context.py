"""Section and experiment context survives indexing and reaches the answer prompts (synthetic PDF, no model calls)."""
import tempfile
import unittest
from pathlib import Path

import pymupdf

from app.paper_models import ChunkResponse
from app.providers.answers import Evidence
from app.providers.openrouter_answers import passage_block
from app.routers.research import _external_search_text, _passage_locator
from app.repositories.vectors import VectorRepository
from app.services.pdf_processing import _BOLD_FONT, TextChunk, create_chunks, extract_pages
from app.services.revision_evidence import evidence_gaps
from tests.test_papers import test_tokenizer

BODY = ("Participants completed the task in a quiet room and responded with a button press after each trial. "
        "Responses were recorded and checked for accuracy before analysis. ") * 3


def multi_study_pdf():
    """Headings set at 1.2 times the body size with the float noise real PDFs carry (11.9999 pt for 10 pt text)."""
    document = pymupdf.open()
    pages = [
        [("Introduction", True), (BODY, False)],
        [("Experiment 1", True), ("Materials and methods", True), ("Group A reported 41 percent accuracy. " + BODY, False)],
        [("Experiment 2", True), ("Results", True), ("Group B reported 87 percent accuracy. " + BODY, False)],
        [("Discussion", True), ("Limits of the button task", True), ("Both experiments used one task. " + BODY, False),
         ("Participants", True), ("Volunteers were students. " + BODY, False)],
        [("References", True), ("1. Author A. A paper title. Journal 2020;1:1-2.", False)],
    ]
    for lines in pages:
        page = document.new_page()
        y = 72
        for text, heading in lines:
            box = pymupdf.Rect(72, y, 520, y + (24 if heading else 400))
            page.insert_textbox(box, text, fontsize=11.9999 if heading else 10, fontname="hebo" if heading else "helv")
            y += 26 if heading else 410
    return document.tobytes()


class EvidenceContextTests(unittest.TestCase):
    def setUp(self):
        _, pages = extract_pages(multi_study_pdf(), 10, 100000)
        self.chunks = create_chunks(pages, test_tokenizer(), chunk_tokens=60, overlap_tokens=5)

    def chunk(self, phrase):
        return next(row for row in self.chunks if phrase in row.text)

    def test_headings_at_the_size_threshold_are_detected(self):
        self.assertEqual(self.chunks[0].section, "Introduction")
        self.assertEqual(self.chunk("1. Author A.").section, "References")

    def test_findings_stay_with_their_experiment(self):
        first, second = self.chunk("41 percent"), self.chunk("87 percent")
        self.assertEqual((first.section, first.experiment, first.page_number), ("Materials and methods", "Experiment 1", 2))
        self.assertEqual((second.section, second.experiment, second.page_number), ("Results", "Experiment 2", 3))

    def test_a_heading_followed_by_another_heading_is_not_a_passage(self):
        self.assertFalse(any(row.text.strip() in {"Experiment 1", "Experiment 2"} for row in self.chunks))

    def test_general_sections_end_the_experiment_and_keep_their_parent(self):
        discussion = self.chunk("Both experiments used one task")
        self.assertIsNone(discussion.experiment)
        self.assertEqual(discussion.section, "Discussion > Limits of the button task")
        # A standard subsection name outside an experiment stays under its major section.
        self.assertEqual(self.chunk("Volunteers were students").section, "Discussion > Participants")

    def test_answer_prompts_carry_the_location_but_not_inside_the_quote_text(self):
        source = ChunkResponse(chunk_index=3, page_number=3, text="Group B reported 87 percent accuracy.",
                               content_hash="h", section="Results", experiment="Experiment 2")
        locator = _passage_locator(source)
        self.assertEqual(locator, {"page": "3", "section": "Results", "experiment": "Experiment 2"})
        block = passage_block(Evidence("c3", source.text, {"origin": "pdf", **locator}))
        self.assertEqual(block, "[c3] (location: page 3; section Results; study part Experiment 2)\n"
                                "Group B reported 87 percent accuracy.")
        # Without a location the prompt is unchanged.
        self.assertEqual(passage_block(Evidence("c3", source.text, {"origin": "pdf"})), "[c3] Group B reported 87 percent accuracy.")


FILL = ("Field teams calibrated every instrument against a reference thermometer before each campaign. "
        "Data were screened for sensor faults and missing intervals before analysis. ")


def urban_heat_pdf():
    """A synthetic two-study urban heat paper (test data, not research findings) with a misleading reference list."""
    document = pymupdf.open()
    pages = [
        [("Introduction", True), ("Urban heat islands raise city temperatures relative to rural land. " + FILL, False)],
        [("Study 1", True), ("Methods", True), ("Study 1 placed 48 air temperature sensors across 32 neighbourhoods. " + FILL, False)],
        [("Study 1", True), ("Results", True), ("In Study 1, neighbourhoods with more than 30 percent tree canopy were "
                                                "2.1 degrees Celsius cooler in the afternoon. " + FILL, False)],
        [("Study 2", True), ("Methods", True), ("Study 2 analysed satellite land surface temperature for 18 cities. " + FILL, False)],
        [("Study 2", True), ("Results", True), ("In Study 2, cool roofs lowered land surface temperature by 0.8 degrees "
                                                "Celsius. " + FILL, False)],
        [("Discussion", True), ("Neither study tested causation. " + FILL, False)],
        [("References", True), ("1. Example A. Tree canopy cooled cities by 4.5 degrees Celsius. Urban Climate 2019;3:1-9.", False)],
    ]
    for lines in pages:
        page, y = document.new_page(), 72
        for text, heading in lines:
            page.insert_textbox(pymupdf.Rect(72, y, 520, y + (24 if heading else 400)), text,
                                fontsize=11.9999 if heading else 10, fontname="hebo" if heading else "helv")
            y += 26 if heading else 410
    return document.tobytes()


class UrbanHeatGroundingTests(unittest.TestCase):
    """Claims stay tied to the study, section and page that state them; reference entries are not findings."""

    def setUp(self):
        _, pages = extract_pages(urban_heat_pdf(), 10, 100000)
        self.chunks = create_chunks(pages, test_tokenizer())

    def chunk(self, phrase):
        return next(row for row in self.chunks if phrase in row.text)

    def test_each_finding_keeps_its_study_section_and_page(self):
        located = [(row.page_number, row.section, row.experiment) for row in
                   (self.chunk("48 air temperature"), self.chunk("2.1 degrees"), self.chunk("satellite"), self.chunk("0.8 degrees"))]
        self.assertEqual(located, [(2, "Methods", "Study 1"), (3, "Results", "Study 1"),
                                   (4, "Methods", "Study 2"), (5, "Results", "Study 2")])
        self.assertEqual((self.chunk("causation").section, self.chunk("causation").experiment), ("Discussion", None))
        self.assertEqual((self.chunk("4.5 degrees").section, self.chunk("4.5 degrees").experiment), ("References", None))
        self.assertFalse(any(row.text.strip() in {"Study 1", "Study 2"} for row in self.chunks))

    def test_a_claim_is_checked_against_the_passage_it_cites(self):
        study1, study2 = self.chunk("2.1 degrees").text, self.chunk("0.8 degrees").text
        self.assertEqual(evidence_gaps("In Study 1, neighbourhoods with more than 30 percent tree canopy were "
                                       "2.1 degrees Celsius cooler in the afternoon.", study1), [])
        # The other study's number, a number from the reference list, and a finding moved between studies all fail.
        self.assertIn("missing_numerical_value_or_unit",
                      evidence_gaps("In Study 2, cool roofs lowered land surface temperature by 2.1 degrees Celsius.", study2))
        self.assertIn("missing_numerical_value_or_unit", evidence_gaps("Tree canopy cooled cities by 4.5 degrees Celsius.", study1))
        self.assertIn("missing_finding",
                      evidence_gaps("In Study 1, cool roofs lowered land surface temperature by 0.8 degrees Celsius.", study1))


class PublisherStyleTests(unittest.TestCase):
    def test_bold_named_fonts(self):
        """Some publishers mark bold only in the font name (BMC: "QdytggAdvTTaf7f9f4f.B")."""
        for name in ("QdytggAdvTTaf7f9f4f.B", "Helvetica-Bold", "MinionPro-Semibold", "Times-BI", "Arial,Bold"):
            self.assertTrue(_BOLD_FONT.search(name), name)
        for name in ("NxgxpdAdvTT99c4c969", "Helvetica", "TimesNewRoman", "NimbusSans-Regular"):
            self.assertFalse(_BOLD_FONT.search(name), name)

    def test_small_reference_heading_starts_the_reference_list(self):
        document = pymupdf.open()
        page = document.new_page()
        page.insert_textbox(pymupdf.Rect(72, 72, 520, 92), "Methods", fontsize=10, fontname="hebo")
        page.insert_textbox(pymupdf.Rect(72, 100, 520, 400), "Steps were counted with a pedometer for seven days. " * 6,
                            fontsize=9.5, fontname="helv")
        page.insert_textbox(pymupdf.Rect(72, 410, 520, 425), "References", fontsize=7.5, fontname="helv")
        page.insert_textbox(pymupdf.Rect(72, 430, 520, 500), "1. Author B. Steps and health. J Health. 2010;3:4-5.",
                            fontsize=7.5, fontname="helv")
        _, pages = extract_pages(document.tobytes(), 10, 100000)
        self.assertEqual([heading for _, heading in pages[0].headings], ["Methods", "References"])

    def test_table_column_named_references_does_not_start_the_reference_list(self):
        document = pymupdf.open()
        page = document.new_page()
        page.insert_textbox(pymupdf.Rect(72, 72, 520, 92), "Methods", fontsize=10, fontname="hebo")
        page.insert_textbox(pymupdf.Rect(72, 100, 520, 200), "Microplastics are particles under 5 mm in size. " * 3,
                            fontsize=9.5, fontname="helv")
        for y, cell in ((210, "Plastic Type"), (225, "Health Impacts"), (240, "References"), (255, "[22–25]"),
                        (270, "1 Polyethylene 0.06 to 11.06 µm"), (285, "[26–30]")):
            page.insert_textbox(pymupdf.Rect(72, y, 520, y + 14), cell, fontsize=9.5, fontname="helv")
        page.insert_textbox(pymupdf.Rect(72, 320, 520, 336), "References", fontsize=9.5, fontname="helv")
        page.insert_textbox(pymupdf.Rect(72, 340, 520, 400), "1. Akdogan, Z.; Guven, B. Microplastics in the environment. 2019.",
                            fontsize=9.5, fontname="helv")
        _, pages = extract_pages(document.tobytes(), 10, 100000)
        headings = pages[0].headings
        self.assertEqual([heading for _, heading in headings], ["Methods", "References"])
        self.assertIn("Akdogan", pages[0].text[headings[-1][0]:])
        self.assertNotIn("Polyethylene", pages[0].text[headings[-1][0]:])

    def test_author_name_reference_list_still_starts_the_reference_list(self):
        document = pymupdf.open()
        page = document.new_page()
        page.insert_textbox(pymupdf.Rect(72, 72, 520, 92), "Methods", fontsize=10, fontname="hebo")
        page.insert_textbox(pymupdf.Rect(72, 100, 520, 200), "Agents resolved more chats per hour. " * 3,
                            fontsize=9.5, fontname="helv")
        page.insert_textbox(pymupdf.Rect(72, 210, 520, 226), "References", fontsize=9.5, fontname="helv")
        page.insert_textbox(pymupdf.Rect(72, 230, 520, 290), "Acemoglu, Daron, “The Simple Macroeconomics of AI,” 2024.",
                            fontsize=9.5, fontname="helv")
        _, pages = extract_pages(document.tobytes(), 10, 100000)
        self.assertEqual([heading for _, heading in pages[0].headings], ["Methods", "References"])


class ReferenceExclusionTests(unittest.TestCase):
    def test_reference_entries_are_not_answer_evidence_unless_asked(self):
        with tempfile.TemporaryDirectory() as directory:
            vectors = VectorRepository(Path(directory))
            chunks = [TextChunk(0, 4, "Participants wore a pedometer for seven days to measure daily steps.", "a", "Methods"),
                      TextChunk(1, 12, "4. World Health Organisation. Global recommendations on physical activity "
                                       "for health. Geneva: WHO; 2010.", "b", "References")]
            vectors.save("owner", "paper", chunks, [[1.0, 0.0], [1.0, 0.0]])
            question = "How did the study measure physical activity?"
            found = vectors.search("owner", "paper", [1.0, 0.0], 5, question=question, exclude_references=True)
            self.assertEqual([row.section for row in found], ["Methods"])
            both = vectors.search("owner", "paper", [1.0, 0.0], 5, question=question)
            self.assertEqual(len(both), 2)

    def test_a_named_experiment_ranks_its_own_passages_first(self):
        with tempfile.TemporaryDirectory() as directory:
            vectors = VectorRepository(Path(directory))
            chunks = [TextChunk(0, 9, "Participants. 24 individuals were enrolled in this experiment.", "a", "Materials and methods",
                                "Experiment 2"),
                      TextChunk(1, 5, "Participants. Twenty-nine participants were recruited.", "b", "Materials and methods",
                                "Experiment 1")]
            vectors.save("owner", "paper", chunks, [[1.0, 0.0], [0.9, 0.1]])
            found = vectors.search("owner", "paper", [1.0, 0.0], 2, question="How many participants completed Experiment 1?")
            self.assertEqual(found[0].experiment, "Experiment 1")

    def test_methods_sections_answer_how_a_study_was_done(self):
        with tempfile.TemporaryDirectory() as directory:
            vectors = VectorRepository(Path(directory))
            chunks = [TextChunk(0, 9, "Daily steps rose in both groups, and physical activity remained higher.", "a", "Discussion"),
                      TextChunk(1, 4, "Physical activity was measured by accelerometry over 7 days at baseline and 12 months.",
                                "b", "Methods > Outcomes")]
            vectors.save("owner", "paper", chunks, [[1.0, 0.0], [0.9, 0.1]])
            how = vectors.search("owner", "paper", [1.0, 0.0], 2, question="How did the study measure physical activity?")
            self.assertEqual(how[0].section, "Methods > Outcomes")
            what = vectors.search("owner", "paper", [1.0, 0.0], 2, question="What happened to physical activity?")
            self.assertEqual(what[0].section, "Discussion")


class FollowUpSearchTests(unittest.TestCase):
    def test_web_search_gets_the_follow_up_not_the_prompt_scaffold(self):
        resolved = ("Previous question: What daily step-count increase were trial participants asked to build up to?\n"
                    "Previous verified PDF claim: Participants built up to 3,000 extra steps.\n"
                    "Follow-up question: How does that compare with the current WHO recommendation?")
        query = _external_search_text(resolved)
        self.assertTrue(query.startswith("How does that compare with the current WHO recommendation?"))
        self.assertNotIn("Previous question", query)
        self.assertNotIn("3,000", query)  # verified PDF claims are not sent to web search
        self.assertIn("step-count", query)
        self.assertEqual(_external_search_text("What is the primary outcome?"), "What is the primary outcome?")


if __name__ == "__main__":
    unittest.main()
