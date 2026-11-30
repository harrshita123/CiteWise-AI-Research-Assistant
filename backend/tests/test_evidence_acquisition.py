import re
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.dependencies import get_current_user
from app.models import UserResponse
from app.routers.studio import router
from app.services.evidence_acquisition import AcquiredEvidence, acquire_evidence, extract_evidence
from app.services.jats import create_jats_chunks, jats_identity, jats_units, matches_jats
from app.services.studio_full_text import FullTextError, attach_full_text_grants

SECRET = "k" * 64

JATS = b"""<?xml version="1.0"?>
<pmc-articleset><article>
<front><article-meta>
<title-group><article-title>Universal Evidence Across Domains</article-title></title-group>
<article-id pub-id-type="doi">10.1234/universal</article-id>
<article-id pub-id-type="pmcid">123456</article-id>
<abstract><p>This abstract describes a cross-domain study with enough length to be retained.</p></abstract>
</article-meta></front>
<body>
<sec><title>Introduction</title><p>The introduction motivates universal evidence acquisition in detail here.</p></sec>
<sec><title>Methods</title><p>We describe the experimental methods and materials used across disciplines.</p>
<sec><title>Analysis</title><p>A nested subsection describes the statistical procedure applied to the data.</p></sec></sec>
</body></article></pmc-articleset>"""


class FakeTokenizer:
    """Word-level offsets, enough to exercise the token-window chunker."""
    def encode(self, text, add_special_tokens=False):
        return SimpleNamespace(offsets=[(m.start(), m.end()) for m in re.finditer(r"\S+", text)])


class JatsTests(unittest.TestCase):
    def test_identity_reads_title_doi_and_pmcid(self):
        identity = jats_identity(JATS)
        self.assertEqual(identity["title"], "Universal Evidence Across Domains")
        self.assertEqual(identity["doi"], "10.1234/universal")
        self.assertEqual(identity["pmcid"], "PMC123456")

    def test_matching_doi_is_authoritative_and_mismatch_is_rejected(self):
        self.assertTrue(matches_jats(JATS, {"doi": "10.1234/UNIVERSAL", "title": "A different title entirely"}))
        self.assertFalse(matches_jats(JATS, {"doi": "10.9999/other", "title": "Universal Evidence Across Domains"}))
        # No DOI to compare falls back to an exact title match.
        self.assertTrue(matches_jats(JATS, {"doi": None, "title": "Universal Evidence Across Domains"}))
        self.assertFalse(matches_jats(JATS, {"doi": None, "title": "Unrelated paper"}))

    def test_units_carry_section_locators_including_nested(self):
        locators = [locator for locator, _ in jats_units(JATS, 100_000)]
        self.assertIn("Abstract", locators)
        self.assertIn("Introduction", locators)
        self.assertIn("Methods", locators)
        self.assertIn("Methods › Analysis", locators)

    def test_chunks_use_section_locator_and_no_page(self):
        chunks = create_jats_chunks(jats_units(JATS, 100_000), FakeTokenizer())
        self.assertTrue(chunks)
        self.assertTrue(all(chunk.page_number == 0 for chunk in chunks))
        self.assertTrue(all(chunk.section for chunk in chunks))
        self.assertEqual([c.chunk_index for c in chunks], list(range(len(chunks))))


class AcquisitionOrderTests(unittest.TestCase):
    def test_arxiv_pdf_is_tried_first(self):
        with patch("app.services.evidence_acquisition.download_open_pdf", return_value=b"%PDF-x") as download, \
             patch("app.services.evidence_acquisition.matches_publication", return_value=True):
            evidence = acquire_evidence({"arxiv_id": "2401.00001", "title": "T"}, 10, client=None)
        self.assertEqual((evidence.fmt, evidence.provider, evidence.locator_kind), ("pdf", "arXiv", "page"))
        self.assertIn("arxiv.org/pdf/2401.00001", download.call_args[0][0])

    def test_structured_jats_resolves_when_pdfs_absent(self):
        client = SimpleNamespace(crossref_email="r@e.org", json=Mock(return_value={
            "is_oa": True, "best_oa_location": {"url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC123456/"},
            "oa_locations": []}))
        with patch("app.services.evidence_acquisition._fetch_jats", return_value=JATS) as fetch:
            evidence = acquire_evidence({"doi": "10.1234/universal", "title": "Universal Evidence Across Domains"},
                                        10, client)
        self.assertEqual((evidence.fmt, evidence.provider, evidence.locator_kind), ("jats", "PMC", "section"))
        self.assertEqual(fetch.call_args[0][0], "PMC123456")

    def test_no_accessible_copy_raises(self):
        client = SimpleNamespace(crossref_email="r@e.org", json=Mock(return_value={
            "is_oa": False, "best_oa_location": None, "oa_locations": [],
            "esearchresult": {"idlist": []}}))
        with self.assertRaises(FullTextError), \
                patch("app.services.evidence_acquisition.landing_pdf_urls", return_value=([], "no_pdf_link")):
            acquire_evidence({"doi": "10.1/x", "title": "T"}, 10, client)

    def test_landing_page_declared_pdf_is_tried_and_identity_checked(self):
        client = SimpleNamespace(crossref_email="r@e.org", json=Mock(return_value={
            "is_oa": True, "best_oa_location": {"url_for_landing_page": "https://journal.example/article/7"},
            "oa_locations": [], "esearchresult": {"idlist": []}}))
        with patch("app.services.evidence_acquisition.landing_pdf_urls",
                   return_value=(["https://journal.example/article/7/pdf"], None)) as landing, \
                patch("app.services.evidence_acquisition.download_open_pdf", return_value=b"%PDF-x") as download, \
                patch("app.services.evidence_acquisition.matches_publication", return_value=True):
            evidence = acquire_evidence({"doi": "10.1/x", "title": "T"}, 10, client)
        self.assertEqual((evidence.provider, evidence.fmt), ("Publisher page", "pdf"))
        self.assertEqual(landing.call_args_list[0].args[0], "https://journal.example/article/7")
        download.assert_called_once_with("https://journal.example/article/7/pdf", 10)

    def test_most_informative_failure_is_reported(self):
        client = SimpleNamespace(crossref_email="r@e.org", json=Mock(return_value={
            "is_oa": True, "best_oa_location": {"url_for_pdf": "https://a.example/x.pdf"}, "oa_locations": [],
            "esearchresult": {"idlist": []}}))
        with patch("app.services.evidence_acquisition.download_open_pdf",
                   side_effect=[FullTextError("connection_failed"), FullTextError("access_refused")]), \
                patch("app.services.evidence_acquisition.landing_pdf_urls", return_value=([], "not_found")):
            with self.assertRaisesRegex(FullTextError, "access_refused"):
                acquire_evidence({"doi": "10.1/x", "title": "T", "url": "https://b.example/y.pdf"}, 10, client)

    def test_extract_dispatches_by_format(self):
        summary, chunks = extract_evidence(AcquiredEvidence("jats", JATS, "PMC", "section", "PMC123456"),
                                           FakeTokenizer(), 300, 100_000)
        self.assertEqual(summary["locator_kind"], "section")
        self.assertGreater(summary["section_count"], 0)
        self.assertTrue(all(c.page_number == 0 for c in chunks))


class StructuredIngestionTests(unittest.TestCase):
    def test_jats_evidence_creates_ready_record_indexes_and_links_project(self):
        app = FastAPI()
        app.include_router(router)
        record = {"id": "doi:uni", "title": "Universal Evidence Across Domains",
                  "doi": "10.1234/universal", "sources": ["OpenAlex"]}
        signed = attach_full_text_grants([record], "owner", SECRET)[0]
        source = {"id": "a", "registryId": signed["id"], "fullTextGrant": signed["full_text_grant"]}
        project = {"approved": ["a"], "candidates": [source]}
        paper_repo = SimpleNamespace(find=AsyncMock(), find_by_hash=AsyncMock(return_value=None),
            find_by_studio_record=AsyncMock(return_value=None), create=AsyncMock(), update=AsyncMock(),
            remove=AsyncMock())
        app.state.studio_repository = SimpleNamespace(find=AsyncMock(return_value={"project": project, "version": 4}))
        app.state.paper_repository = paper_repo
        app.state.ingestion_service = SimpleNamespace(
            embeddings=SimpleNamespace(tokenizer=lambda: FakeTokenizer(), model_name="minilm", dimensions=384),
            index_sections=Mock(return_value={"chunk_count": 2}), vectors=SimpleNamespace(remove=Mock()))
        app.state.discovery_service = SimpleNamespace(client=None)
        app.dependency_overrides[get_current_user] = lambda: UserResponse(id="owner", email="r@e.org", role="user")
        settings = SimpleNamespace(cors_origins=[], session_signing_secret=SECRET, max_pdf_size_mb=10,
                                   max_pdf_pages=300, max_pdf_characters=2_000_000)
        evidence = AcquiredEvidence("jats", JATS, "PMC", "section", "PMC123456")
        with TestClient(app) as client, patch("app.routers.studio.get_settings", return_value=settings), \
             patch("app.routers.studio.acquire_evidence", return_value=evidence):
            path = f"/api/v1/studio/projects/{uuid4()}/acquire"
            result = client.post(path, json={"version": 4, "source_ids": ["a"]})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["sources"][0]["status"], "evidence_indexed")
        # A research-ready, section-anchored record was created and linked to the project.
        created = paper_repo.create.await_args[0][0]
        self.assertEqual(created["studio_open_record"], "doi:uni")
        self.assertEqual(created["source_format"], "jats")
        self.assertEqual(created["storage_provider"], "none")
        app.state.ingestion_service.index_sections.assert_called_once()
        self.assertEqual(paper_repo.update.await_args.kwargs["status"], "ready")


if __name__ == "__main__":
    unittest.main()
