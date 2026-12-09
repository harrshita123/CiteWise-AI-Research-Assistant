"""Section and experiment context survives indexing and reaches the answer prompts (synthetic PDF, no model calls)."""
import unittest

import pymupdf

from app.paper_models import ChunkResponse
from app.providers.answers import Evidence
from app.providers.openrouter_answers import passage_block
from app.routers.research import _passage_locator
from app.services.pdf_processing import create_chunks, extract_pages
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
        [("Discussion", True), ("Limits of the button task", True), ("Both experiments used one task. " + BODY, False)],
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

    def test_general_sections_end_the_experiment_and_keep_their_parent(self):
        discussion = self.chunk("Both experiments used one task")
        self.assertIsNone(discussion.experiment)
        self.assertEqual(discussion.section, "Discussion > Limits of the button task")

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


if __name__ == "__main__":
    unittest.main()
