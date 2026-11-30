import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pymupdf

from app.dependencies import get_current_user
from app.models import UserResponse
from app.routers.papers import router
from app.services.pdf_structure import analyze_pdf_structure
from app.services.claim_verification import quote_matches_pdf_page
from app.services.pdf_processing import extract_pages, original_page_texts

from tests.fixture_guard import requires_sample_pdf
from app.services.demo_research import SAMPLE_PDF as NEVES_PDF


def add(page, x, y, text, size=10, bold=False):
    page.insert_text((x, y), text, fontsize=size, fontname="hebo" if bold else "helv")


class StructureTests(unittest.TestCase):
    @unittest.skipUnless(os.getenv("CITEWISE_STUDIO_PUBLIC_PDFS"), "public scientific PDF fixture not configured")
    def test_gw190521_preserves_positioned_exponents_and_subscripts(self):
        pdf = Path(os.environ["CITEWISE_STUDIO_PUBLIC_PDFS"]) / "physics.pdf"
        _, pages = extract_pages(pdf, 40, 300_000)
        page = {item.page_number: item.text for item in pages}
        self.assertIn("10²", page[1])
        self.assertIn("10⁵", page[1])
        self.assertIn("m₁", page[4])
        self.assertIn("m₂", page[4])
        originals = original_page_texts(pdf.read_bytes(), {1, 4})
        words = originals[1].split()
        index = next(index for index, word in enumerate(words) if "10³" in word or "10²" in word)
        quote = " ".join(words[index - 4:index + 5])
        self.assertTrue(quote_matches_pdf_page(quote, originals[1]))
        self.assertFalse(quote_matches_pdf_page(quote.replace("²", "2").replace("³", "3"), originals[1]))

    def test_structured_abstract_and_front_matter_are_not_mistaken_for_body_headings(self):
        with pymupdf.open() as document:
            page = document.new_page()
            add(page, 50, 45, "Journal of Test Research")
            add(page, 50, 110, "A Comparative Study of Coastal Habitats", 19, True)
            add(page, 50, 135, "Alicia Morgan, Peter Chen")
            add(page, 50, 156, "doi:10.5555/example")
            add(page, 50, 185, "Importance: Existing surveys use different indicators.", 10, True)
            add(page, 50, 207, "Methods: The archive covers three existing research programs.")
            add(page, 50, 229, "Results: The programs reported differing definitions.")
            add(page, 50, 264, "Introduction", 13, True)
            add(page, 50, 286, "The review compared the methods reported across multiple sources.")
            add(page, 50, 315, "1.1 Field Protocols", 12, True)
            add(page, 50, 338, "Surveys were conducted on a seasonal basis.")
            add(page, 50, 361, "Findings in", 13, True)
            add(page, 50, 384, "Figure 2. Example coastal regions", 11, True)
            add(page, 50, 409, "Table 1. Sampling intervals", 11, True)
            add(page, 50, 434, "2018 14 17 23")
            add(page, 50, 473, "References", 13, True)
            add(page, 50, 495, "Morgan A. Prior observations of shoreline habitats. 2018.")
            page2 = document.new_page()
            add(page2, 50, 45, "Journal of Test Research")
            add(page2, 50, 790, "2")
            add(page2, 50, 120, "Citations are presented in the original published article.")
            result = analyze_pdf_structure(document.tobytes(), 20, 15000, {"title": "A Comparative Study of Coastal Habitats"})
        self.assertEqual([row["name"] for row in result["sections"]], ["Abstract", "Introduction", "Field Protocols", "References"])
        self.assertEqual([row["kind"] for row in result["sections"]], ["heading", "heading", "subheading", "references"])
        self.assertIn("differing definitions", result["sections"][0]["excerpt"])
        counts = result["diagnostics"]["classifications"]
        for kind in ("title", "authors", "journal_metadata", "abstract_part", "figure_caption", "table", "header", "footer", "reference_entry"):
            self.assertGreater(counts.get(kind, 0), 0, kind)

    def test_reads_left_column_before_right_and_detects_a_page_without_text(self):
        with pymupdf.open() as document:
            page = document.new_page(width=600, height=800)
            add(page, 35, 110, "Methods", 13, True)
            add(page, 315, 110, "Discussion", 13, True)
            for index in range(3):
                add(page, 35, 140 + index * 22, f"Left column entry {index} describes the sampling procedure.")
                add(page, 315, 140 + index * 22, f"Right column entry {index} discusses practical limitations.")
            document.new_page()
            result = analyze_pdf_structure(document.tobytes(), 4, 15000)
        self.assertEqual(result["diagnostics"]["multi_column_pages"], 1)
        self.assertEqual(result["unreadable_pages"], [2])
        self.assertTrue(result["partial"])
        self.assertEqual([entry["name"] for entry in result["sections"]], ["Methods", "Discussion"])
        self.assertNotIn("Right column", result["sections"][0]["excerpt"])
        self.assertIn("Right column entry 2", result["sections"][1]["excerpt"])

    @requires_sample_pdf

    def test_public_reference_and_missing_text_are_reported_without_fabricated_headings(self):
        public = NEVES_PDF
        result = analyze_pdf_structure(public.read_bytes(), 60, 300000)
        self.assertGreater(result["readable_pages"], 1)
        self.assertTrue(any(row["name"].casefold() in {"method", "methods", "results", "introduction"} for row in result["sections"]))
        with pymupdf.open() as pdf:
            pdf.new_page()
            scanned = analyze_pdf_structure(pdf.tobytes(), 3, 5000)
        self.assertEqual(scanned["sections"], [])
        self.assertEqual(scanned["readable_pages"], 0)
        self.assertEqual(scanned["unreadable_pages"], [1])

    def test_structure_endpoint_is_owner_scoped_and_does_not_require_indexed_passages(self):
        with pymupdf.open() as pdf:
            add(pdf.new_page(), 80, 180, "Discussion", 13, True)
            content = pdf.tobytes()
        app = FastAPI()
        app.include_router(router)
        owned = {"_id": "paper", "status": "needs_review"}
        app.state.paper_repository = SimpleNamespace(find=AsyncMock(side_effect=lambda owner, _: owned if owner == "writer" else None))
        load = Mock(return_value=content)
        app.state.ingestion_service = SimpleNamespace(read_original=load,
            settings=SimpleNamespace(max_pdf_pages=10, max_pdf_characters=2000))
        owner = "writer"
        app.dependency_overrides[get_current_user] = lambda: UserResponse(id=owner, email="fixture@example.org", name=None, role="user")
        with TestClient(app) as client:
            result = client.get("/api/v1/papers/paper/structure")
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()["sections"][0]["name"], "Discussion")
            owner = "other"
            self.assertEqual(client.get("/api/v1/papers/paper/structure").status_code, 404)
        load.assert_called_once_with(owned)
