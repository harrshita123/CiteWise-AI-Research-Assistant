"""Optional open-access comparison coverage: topic-only queries, exact counts, cache reuse, no Library changes."""
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from app.services.evidence_acquisition import AcquiredEvidence
from app.services.originality_external import cache_id, fetch_texts, search_records, topic_query
from app.services.originality_service import run_check
from app.services.studio_full_text import FullTextError

COPIED = "Regular walking with a pedometer increased daily step counts by about two thousand steps in older adults."
PROJECT = {"title": "Pedometer walking programmes", "topic": "walking", "approved": [], "candidates": [{"id": "s1", "doi": "10.1000/known", "title": "Known paper"}],
           "claims": [], "sections": [{"id": "k", "title": "Keywords", "body": "pedometer; primary care"},
                                      {"id": "i", "title": "Introduction", "body": f"{COPIED} Our review compares later outcomes across settings."}]}
SETTINGS = SimpleNamespace(max_pdf_size_mb=25, max_pdf_pages=300, max_pdf_characters=2_000_000)
RECORDS = [{"title": "Known paper", "doi": "10.1000/known"}, {"title": "Open trial", "doi": "10.1000/open", "pdf_url": "https://example.org/a.pdf"},
           {"title": "Closed trial", "doi": "10.1000/closed"}]


class Discovery:
    def __init__(self):
        self.queries = []
        self.client = None

    def search(self, query, offset, limit):
        self.queries.append(query)
        return {"results": RECORDS}


def acquire(grant, limit, client=None, operation=None):
    if grant["doi"] == "10.1000/closed":
        raise FullTextError("no_candidate")
    return AcquiredEvidence("pdf", b"%PDF", "OpenAlex", "page", "example.org")


def extract(evidence, tokenizer, pages, characters):
    return {}, [SimpleNamespace(page_number=2, text=f"Methods. {COPIED} Results follow.")]


INGESTION = SimpleNamespace(embeddings=SimpleNamespace(tokenizer=lambda: object()))


class ExternalCoverageTests(unittest.TestCase):
    def test_only_topic_metadata_is_sent_never_manuscript_text(self):
        query = topic_query(PROJECT)
        self.assertEqual(query, "Pedometer walking programmes pedometer primary care")
        self.assertNotIn("Regular walking", query)

    def test_counts_are_exact_and_known_sources_are_skipped(self):
        discovery = Discovery()
        records, coverage = search_records(discovery, PROJECT, 6)
        self.assertEqual([row["title"] for row in records], ["Open trial", "Closed trial"])
        with patch("app.services.originality_external.acquire_evidence", side_effect=acquire), \
             patch("app.services.originality_external.extract_evidence", side_effect=extract):
            docs, coverage, fresh = fetch_texts(discovery, INGESTION, SETTINGS, records, {}, coverage)
        self.assertEqual((coverage["discovered"], coverage["accessible"], coverage["compared"]), (2, 1, 1))
        self.assertEqual(coverage["unavailable"], [{"title": "Closed trial", "reason": "no_candidate"}])
        self.assertEqual([row.kind for row in docs], ["external"])
        self.assertEqual(len(fresh), 2)  # the unavailable result is cached too, so it is not retried every check
        with patch("app.services.originality_external.acquire_evidence", side_effect=AssertionError("no refetch")):
            _, again, new = fetch_texts(discovery, INGESTION, SETTINGS, records, fresh, search_records(discovery, PROJECT, 6)[1])
        self.assertEqual((again["accessible"], new), (1, {}))

    def test_check_with_authorised_external_coverage_reports_and_detects(self):
        discovery = Discovery()
        cache = SimpleNamespace(fetch=AsyncMock(return_value={}), save=AsyncMock())
        reports = []

        async def create(report):
            row = {"_id": "r", **report}
            reports.append(row)
            return row
        state = SimpleNamespace(discovery_service=discovery, originality_external_cache=cache, ingestion_service=SimpleNamespace(
            vectors=SimpleNamespace(collection=None, paper_filter=None), embeddings=SimpleNamespace(tokenizer=lambda: object())),
            paper_repository=SimpleNamespace(find=AsyncMock(return_value=None)),
            originality_reports=SimpleNamespace(cached=AsyncMock(return_value=None), create=create, decisions=AsyncMock(return_value={})))
        record = {"version": 1, "project": {**PROJECT, "originalityPolicy": {"external_discovery": True}}}
        with patch("app.services.originality_external.acquire_evidence", side_effect=acquire), \
             patch("app.services.originality_external.extract_evidence", side_effect=extract), \
             patch("app.services.originality_service._embedder", return_value=None):
            report = asyncio.run(run_check(state, "owner", "p", record))
        external = report["coverage"]["external"]
        self.assertEqual((external["discovered"], external["accessible"], external["compared"]), (2, 1, 1))
        self.assertEqual(report["status"], "revision_required")
        self.assertEqual(report["matches"][0]["source"]["kind"], "external")
        self.assertEqual(discovery.queries, ["Pedometer walking programmes pedometer primary care"])
        cache.save.assert_awaited_once()
        self.assertTrue(cache_id(RECORDS[1]).startswith("external:"))

    def test_external_coverage_is_off_unless_authorised(self):
        discovery = Discovery()
        state = SimpleNamespace(discovery_service=discovery, ingestion_service=SimpleNamespace(vectors=None, embeddings=None),
                                paper_repository=SimpleNamespace(find=AsyncMock(return_value=None)),
                                originality_reports=SimpleNamespace(cached=AsyncMock(return_value=None), decisions=AsyncMock(return_value={}),
                                                                    create=AsyncMock(side_effect=lambda report: {"_id": "r", **report})))
        report = asyncio.run(run_check(state, "owner", "p", {"version": 1, "project": PROJECT}))
        self.assertEqual(discovery.queries, [])
        self.assertNotIn("external", report["coverage"])
        self.assertEqual(report["status"], "insufficient_source_coverage")


if __name__ == "__main__":
    unittest.main()
