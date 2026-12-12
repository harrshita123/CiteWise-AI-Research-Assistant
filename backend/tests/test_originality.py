"""Originality detection: expected values below are counted by hand from the fixture sentences."""
import asyncio
import os
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.dependencies import get_current_user
from app.models import UserResponse
from app.services.compile_queue import CompileQueueFull
from app.services import originality as o
from app.services.originality_corpus import build_corpus
from app.services.originality_service import comparable_sections, run_check

COPIED = "Regular walking with a pedometer increased daily step counts by about two thousand steps in older adults."  # 17 words
OWN = "Our synthesis considers how adherence differs between settings and populations over time."  # 12 words
COVERED = {"text_sources": 1, "coverage_ratio": 1.0}


def doc(text, source_id="s1", doc_id=None, page=3, kind="source"):
    return o.SourceDoc(id=doc_id or f"{source_id}:0", kind=kind, text=text, source_id=source_id, paper_id="p-" + source_id,
                       title="Source " + source_id, page=page, source_section="Results").prepare()


def run(body, docs, claims=(), policy=None, embed=None, sections=None, coverage=COVERED, decisions=None):
    sections = sections or [{"id": "s", "title": "Introduction", "body": body}]
    return o.evaluate(sections, docs, list(claims), policy or o.resolve_policy(), coverage, embed, decisions)


class PreprocessingTests(unittest.TestCase):
    def test_tokens_keep_original_offsets_and_normalise(self):
        text = "The “ﬁnal” Re-analysis’s results"
        tokens = o.tokenize(text)
        self.assertEqual([text[t.start:t.end] for t in tokens], ["The", "ﬁnal", "Re", "analysis’s", "results"])
        self.assertEqual(tokens[1].text, "final")
        self.assertEqual(tokens[3].text, "analysiss")

    def test_pdf_hyphenation_and_soft_hyphens_are_repaired_in_sources(self):
        self.assertEqual(o.clean_source_text("experi-\n ment with co­horts"), "experiment with cohorts")

    def test_sentences_respect_abbreviations(self):
        text = "Smith et al. reported gains. The effect, e.g. in trials, held. Fig. 2 shows it."
        self.assertEqual([text[a:b].strip() for a, b in o.sentences(text)],
                         ["Smith et al. reported gains.", "The effect, e.g. in trials, held.", "Fig. 2 shows it."])

    def test_quotes_citations_and_section_kinds(self):
        self.assertEqual(o.quoted_spans('He said “walking helps adults” today'), [(8, 30)])
        kinds = [row["kind"] for row in o.citation_markers("A [3] and B (Smith, 2020) and [@source-x].")]
        self.assertEqual(kinds, ["numeric", "author_year", "source"])
        self.assertEqual(o.section_kind("References"), "bibliography")
        self.assertEqual(o.section_kind("Index Terms"), "keywords")

    def test_winnowing_is_deterministic_and_selects_window_minima(self):
        words = o.tokenize(COPIED)
        first = o.fingerprint([t.text for t in words])
        self.assertEqual(first, o.fingerprint([t.text for t in o.tokenize(COPIED)]))
        hashes = o.kgram_hashes([t.text for t in words])
        self.assertLessEqual(len(first), len(hashes))
        self.assertTrue(all(any(value == min(hashes[i:i + o.WINDOW]) for value, _ in o.winnow(hashes) if i <= _ < i + o.WINDOW)
                            for i in range(len(hashes) - o.WINDOW + 1)))


class MatchingTests(unittest.TestCase):
    def test_a_span_found_in_two_overlapping_chunks_of_one_paper_is_reported_once(self):
        first, second = doc("Intro text. " + COPIED, doc_id="s1:0"), doc(COPIED + " Later text.", doc_id="s1:1", page=3)
        other_paper = doc(COPIED, source_id="s2")
        report = run(COPIED, [first, second, other_paper])
        exact = [row for row in report["matches"] if row["method"] == "exact"]
        self.assertEqual(sorted(row["source"]["paper_id"] for row in exact), ["p-s1", "p-s2"])
        self.assertEqual(report["metrics"]["matched_words_exact"], 17)

    def test_exact_copied_sentence_is_measured_by_hand(self):
        report = run(f"{COPIED} {OWN}", [doc("Background. " + COPIED + " Further text follows here.")])
        self.assertEqual(report["metrics"]["eligible_words"], 29)
        self.assertEqual(report["metrics"]["matched_words_raw"], 17)
        self.assertEqual(report["metrics"]["raw_similarity"], 58.6)  # 17 / 29
        self.assertEqual(report["metrics"]["adjusted_similarity"], 58.6)
        match = report["matches"][0]
        self.assertEqual(match["category"], "exact_overlap")
        self.assertEqual(match["severity"], "high")
        self.assertEqual(match["text"], COPIED[:-1])  # the highlight is the original manuscript text
        self.assertEqual((match["source"]["page"], match["source"]["section"]), (3, "Results"))
        self.assertEqual(match["source"]["excerpt"]["matched"], COPIED[:-1])
        self.assertEqual(report["status"], "revision_required")
        self.assertEqual(report["affected_sections"], ["s"])

    def test_partially_copied_sentence_counts_only_the_copied_words(self):
        body = "In community programmes, daily step counts by about two thousand steps in older adults were sustained."
        report = run(body, [doc(COPIED)])
        # copied run: daily step counts by about two thousand steps in older adults = 11 of 16 words
        self.assertEqual(report["metrics"]["matched_words_raw"], 11)
        self.assertEqual(report["metrics"]["eligible_words"], 16)
        self.assertEqual(report["metrics"]["raw_similarity"], 68.8)

    def test_overlap_shorter_than_the_minimum_span_is_not_copying(self):
        report = run("Programmes raised daily step counts by about two thousand in some trials.", [doc(COPIED)])
        self.assertEqual(report["matches"], [])  # "daily step counts by about two thousand" is 7 words
        self.assertEqual(report["status"], "no_unresolved_issues")

    def test_near_duplicate_with_minor_edits(self):
        source = "Participants in the nurse supported group walked thirty three more minutes per week than controls at follow up."
        body = "Participants in the nurse supported group walked 33 more minutes per week compared with controls at follow up."
        report = run(body, [doc(source)])
        self.assertEqual(len(report["matches"]), 1)
        match = report["matches"][0]
        self.assertEqual(match["method"], "near_duplicate")
        self.assertEqual(match["details"]["jaccard"], 0.391)  # 9 shared of 23 distinct word trigrams
        self.assertEqual(match["category"], "missing_attribution")

    def test_properly_quoted_and_cited_text_is_a_permitted_exclusion(self):
        quote = "most published research findings are false under strict assumptions of the original model"
        body = f"Neves and colleagues argue that “{quote}” in their simulation."
        claims = [{"sectionId": "s", "text": body, "sourceId": "s1"}]
        report = run(body, [doc(f"We find that {quote} as stated.")], claims)
        match = report["matches"][0]
        self.assertEqual(match["category"], "attributed_quotation")
        self.assertTrue(match["permitted"])
        self.assertGreater(report["metrics"]["raw_similarity"], 0)
        self.assertEqual(report["metrics"]["adjusted_similarity"], 0.0)
        self.assertEqual(report["status"], "no_unresolved_issues")

    def test_quotation_without_attribution_needs_a_citation(self):
        quote = "most published research findings are false under strict assumptions of the original model"
        report = run(f"It has been said that “{quote}” in simulations.", [doc(quote)])
        self.assertEqual(report["matches"][0]["category"], "missing_attribution")
        self.assertEqual(report["status"], "revision_required")

    def test_cited_but_copied_text_still_requires_revision(self):
        claims = [{"sectionId": "s", "text": COPIED, "sourceId": "s1"}]
        report = run(f"{COPIED} {OWN}", [doc(COPIED)], claims)
        self.assertEqual(report["matches"][0]["category"], "cited_excessive_copy")
        self.assertEqual(report["status"], "revision_required")

    def test_citation_to_another_source_does_not_attribute_the_copy(self):
        claims = [{"sectionId": "s", "text": COPIED, "sourceId": "other"}]
        report = run(COPIED, [doc(COPIED)], claims)
        self.assertEqual(report["matches"][0]["category"], "exact_overlap")

    def test_unattributed_paraphrase_is_only_an_indicator_for_human_review(self):
        source = "Pedometer use raised physical activity among older adults in primary care."
        body = "Among older adults in primary care, physical activity rose when pedometers were used."
        same = lambda texts: [[1.0, 0.0] for _ in texts]
        report = run(body, [doc(source)], embed=same)
        self.assertEqual([row["method"] for row in report["matches"]], ["semantic"])
        self.assertEqual(report["matches"][0]["category"], "human_review")
        self.assertEqual(report["metrics"]["raw_similarity"], 0.0)  # semantic similarity never enters the percentage
        self.assertEqual(report["status"], "human_review_required")
        without = run(body, [doc(source)])
        self.assertEqual(without["matches"], [])

    def test_independent_synthesis_has_no_matches(self):
        body = ("Across the included trials, adherence to step targets declined after support ended, although two cohorts "
                "maintained part of the gain when counselling continued.")
        report = run(body, [doc(COPIED), doc("Costs per participant were modest in the nurse arm.", "s2")])
        self.assertEqual(report["matches"], [])
        self.assertEqual(report["metrics"]["raw_similarity"], 0.0)

    def test_common_scientific_phrasing_is_terminology(self):
        report = run("On the other hand it is also the case that walking groups differ in intensity.",
                     [doc("On the other hand it is also the case that costs rose in later years.")])
        self.assertEqual(report["matches"][0]["category"], "standard_terminology")
        self.assertEqual(report["status"], "no_unresolved_issues")

    def test_naming_a_source_by_its_title_is_bibliographic(self):
        source = o.SourceDoc(id="t:0", kind="source", text="The effect of sleep deprivation on cognitive performance in students. Results follow.",
                             source_id="s1", title="The Effect of Sleep Deprivation on Cognitive Performance in Students").prepare()
        report = run("A study titled the effect of sleep deprivation on cognitive performance in students was reviewed.", [source])
        self.assertEqual(report["matches"][0]["category"], "bibliographic")
        self.assertEqual(report["status"], "no_unresolved_issues")

    def test_mathematical_expression(self):
        report = run("We use y = a + b x + c z + d w + e v as the form.", [doc("The model is y = a + b x + c z + d w + e v here.")])
        self.assertEqual(report["matches"][0]["category"], "mathematical")
        self.assertEqual(report["metrics"]["adjusted_similarity"], 0.0)

    def test_bibliography_and_keywords_are_not_compared(self):
        project = {"sections": [{"id": "a", "title": "Introduction", "body": "x"}, {"id": "k", "title": "Keywords", "body": "y"},
                                {"id": "r", "title": "References", "body": "z"}]}
        self.assertEqual([row["id"] for row in comparable_sections(project)], ["a"])

    def test_one_passage_matched_by_several_sources_counts_once(self):
        report = run(f"{COPIED} {OWN}", [doc(COPIED, "s1"), doc(COPIED, "s2")])
        self.assertEqual(len([row for row in report["matches"] if row["method"] == "exact"]), 2)
        self.assertEqual(report["metrics"]["matched_words_raw"], 17)

    def test_repeated_manuscript_content_is_reported_separately(self):
        sentence = "Adherence to daily step targets declined after the structured support period ended in most cohorts."
        sections = [{"id": "a", "title": "Results summary", "body": sentence},
                    {"id": "b", "title": "Discussion", "body": f"{sentence} Other factors also mattered."}]
        report = run("", [doc("Unrelated text about costs and staffing in clinics.")], sections=sections)
        repeated = [row for row in report["matches"] if row["category"] == "repeated_content"]
        self.assertEqual([row["section_id"] for row in repeated], ["b"])
        self.assertEqual(report["metrics"]["raw_similarity"], 0.0)
        self.assertEqual(report["status"], "human_review_required")

    def test_empty_manuscript_and_missing_corpus(self):
        self.assertEqual(run("", [doc(COPIED)])["status"], "failed")
        report = run(COPIED, [], coverage={"text_sources": 0, "coverage_ratio": 0.0})
        self.assertEqual(report["status"], "insufficient_source_coverage")
        self.assertNotEqual(report["status_label"], "0%")

    def test_dismissed_match_leaves_the_adjusted_score_with_its_reason(self):
        first = run(f"{COPIED} {OWN}", [doc(COPIED)])
        identifier = first["matches"][0]["id"]
        second = run(f"{COPIED} {OWN}", [doc(COPIED)], decisions={identifier: {"decision": "dismissed", "reason": "Licensed text"}})
        self.assertEqual(second["metrics"]["adjusted_similarity"], 0.0)
        self.assertEqual(second["metrics"]["raw_similarity"], 58.6)
        self.assertEqual(second["matches"][0]["review_reason"], "Licensed text")
        self.assertEqual(second["status"], "no_unresolved_issues")

    def test_section_threshold_triggers_review_even_when_overall_is_low(self):
        long_own = " ".join([OWN] * 12)
        sections = [{"id": "a", "title": "Introduction", "body": long_own},
                    {"id": "b", "title": "Background", "body": f"{COPIED} {OWN}"}]
        policy = o.resolve_policy({"exact_copy_severity": "low"})
        report = o.evaluate(sections, [doc(COPIED)], [], policy, COVERED)
        self.assertLess(report["metrics"]["adjusted_similarity"], policy["overall_threshold"])
        self.assertEqual(report["summary"]["sections_over_threshold"], ["b"])
        self.assertEqual(report["status"], "revision_required")

    def test_policy_overrides_are_clamped_and_labelled(self):
        policy = o.resolve_policy({"overall_threshold": 500, "min_span_words": 2, "label": "x", "unknown": 1})
        self.assertEqual(policy["overall_threshold"], 60.0)
        self.assertEqual(policy["min_span_words"], 5)
        self.assertIn("Custom", policy["label"])
        self.assertIn("Not an IEEE, Springer or university rule", o.EXAMPLE_POLICY["label"])


class CorpusTests(unittest.TestCase):
    def test_corpus_reads_only_the_owners_indexed_sources_and_reports_coverage(self):
        calls = []

        class Collection:
            def get(self, where, include, limit):
                calls.append(where)
                return {"documents": [COPIED], "metadatas": [{"chunk_index": 0, "page_number": 4, "section": "Methods > Outcomes"}]}
        vectors = SimpleNamespace(collection=Collection(), paper_filter=lambda owner, paper: {"owner": owner, "paper": paper})
        project = {"approved": ["a", "b", "c"], "candidates": [
            {"id": "a", "title": "Indexed", "paperId": "p1"}, {"id": "b", "title": "Abstract", "abstract": "Short abstract text here."},
            {"id": "c", "title": "Nothing"}, {"id": "d", "title": "Not approved", "paperId": "p9"}]}
        papers = {"p1": {"_id": "p1", "status": "ready", "publication_identity": {"title": "Indexed", "status": "verified_published"}}}
        docs, coverage = build_corpus(SimpleNamespace(vectors=vectors), "owner", project, papers)
        self.assertEqual(calls, [{"owner": "owner", "paper": "p1"}])
        self.assertEqual([row.kind for row in docs], ["source", "abstract"])
        self.assertEqual((coverage["full_text_sources"], coverage["abstract_only_sources"], coverage["unavailable_sources"]), (1, 1, 1))
        self.assertEqual(coverage["coverage_ratio"], 0.333)
        self.assertEqual((docs[0].page, docs[0].source_section), (4, "Methods > Outcomes"))


class ServiceAndEndpointTests(unittest.TestCase):
    def test_review_only_mode_is_visible_before_and_after_a_report(self):
        app, project_id, _ = self._app()
        app.dependency_overrides[get_current_user] = lambda: UserResponse(id="owner", email="o@example.org", role="user")
        with patch("app.services.originality_service.get_settings",
                   return_value=SimpleNamespace(orchestra_automatic_originality_revision_enabled=False,
                                                orchestra_ai_claim_correction_enabled=False)), TestClient(app) as client:
            url = f"/api/v1/studio/projects/{project_id}/originality"
            self.assertFalse(client.get(url).json()["automatic_revision_enabled"])
            self.assertFalse(client.get(url).json()["ai_correction_enabled"])
            report = client.post(url, json={"version": 2}).json()
            self.assertFalse(report["automatic_revision_enabled"])
            self.assertEqual((report["status"], report["model_calls"]), ("revision_required", 0))

    def _app(self):
        from app.routers.originality import router
        app = FastAPI()
        app.include_router(router)
        project_id = str(uuid4())
        project = {"sections": [{"id": "s", "title": "Introduction", "body": f"{COPIED} {OWN}"}],
                   "approved": ["a"], "candidates": [{"id": "a", "title": "Indexed", "paperId": "p1"}], "claims": []}
        record = {"version": 2, "project": project}
        reports = []

        async def find(owner, key):
            return record if owner == "owner" and key == project_id else None

        class Reports:
            async def cached(self, owner, project, key):
                return next((row for row in reports if row["owner"] == owner and row["cache_key"] == key), None)
            async def create(self, report):
                row = {"_id": uuid4().hex, **report}
                reports.append(row)
                return row
            async def decisions(self, owner, project):
                return {}
            async def latest(self, owner, project):
                return next((row for row in reversed(reports) if row["owner"] == owner and row["project"] == project), None)

            async def history(self, owner, project):
                return [row for row in reversed(reports) if row["owner"] == owner and row["project"] == project]

        class Collection:
            def get(self, where, include, limit):
                return {"documents": [COPIED], "metadatas": [{"chunk_index": 0, "page_number": 2}]}
        app.state.studio_repository = SimpleNamespace(find=find)
        app.state.paper_repository = SimpleNamespace(find=AsyncMock(return_value={"_id": "p1", "status": "ready"}))
        app.state.ingestion_service = SimpleNamespace(vectors=SimpleNamespace(collection=Collection(), paper_filter=lambda o_, p: {}),
                                                      embeddings=None)
        app.state.originality_reports = Reports()
        app.state.user_repository = SimpleNamespace(find_by_id=AsyncMock(return_value=None))
        return app, project_id, reports

    def test_check_is_cached_for_an_unchanged_manuscript_and_owner_scoped(self):
        app, project_id, reports = self._app()
        app.dependency_overrides[get_current_user] = lambda: UserResponse(id="owner", email="o@example.org", role="user")
        with TestClient(app) as client:
            url = f"/api/v1/studio/projects/{project_id}/originality"
            self.assertEqual(client.get(url).json()["status"], "not_checked")
            first = client.post(url, json={"version": 2})
            self.assertEqual(first.status_code, 200)
            body = first.json()
            self.assertEqual(body["status"], "revision_required")
            self.assertEqual(body["model_calls"], 0)
            self.assertFalse(body["outdated"])
            self.assertNotIn("owner", body)
            again = client.post(url, json={"version": 2})
            self.assertEqual(again.json()["id"], body["id"])
            self.assertEqual(len(reports), 1)  # reopening the unchanged manuscript recomputed nothing
            self.assertEqual(client.post(url, json={"version": 1}).status_code, 409)
        app.dependency_overrides[get_current_user] = lambda: UserResponse(id="intruder", email="i@example.org", role="user")
        with TestClient(app) as client:
            self.assertEqual(client.get(f"/api/v1/studio/projects/{project_id}/originality").status_code, 404)
            self.assertEqual(client.post(f"/api/v1/studio/projects/{project_id}/originality", json={"version": 2}).status_code, 404)

    def test_markdown_download_is_owner_scoped_and_available_with_unresolved_matches(self):
        app, project_id, reports = self._app()
        base = f"/api/v1/studio/projects/{project_id}/originality"
        url = base + "/report.md"
        with TestClient(app) as client:
            self.assertEqual(client.get(url).status_code, 401)
            app.dependency_overrides[get_current_user] = lambda: UserResponse(id="owner", email="o@example.org", role="user")
            self.assertEqual(client.get(url).status_code, 404)
            self.assertEqual(client.post(base, json={"version": 2}).json()["status"], "revision_required")
            response = client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["content-disposition"], 'attachment; filename="plagiarism-report-manuscript.md"')
            self.assertEqual(response.headers["content-type"], "text/markdown; charset=utf-8")
            self.assertEqual(response.headers["cache-control"], "private, no-store")
            self.assertIn("## Recorded check history", response.text)
            self.assertIn("## Before final export", response.text)
            self.assertEqual(len(reports), 1)
            app.dependency_overrides[get_current_user] = lambda: UserResponse(id="intruder", email="i@example.org", role="user")
            self.assertEqual(client.get(url).status_code, 404)

    def test_pdf_download_requires_owner_and_uses_only_restricted_socket(self):
        app, project_id, reports = self._app()
        base = f"/api/v1/studio/projects/{project_id}/originality"
        url = base + "/report.pdf"
        settings = SimpleNamespace(cors_origins=["http://localhost:5173"], orchestra_latex_socket="",
                                   orchestra_latex_image="pinned-test-image",
                                   orchestra_latex_concurrency=1, orchestra_latex_queue=1)
        with (TestClient(app) as client,
              patch("app.routers.originality.get_settings", return_value=settings),
              patch("app.routers.originality.compiler_available", return_value=True),
              patch("app.routers.originality.compile_pdf", return_value=b"%PDF-1.5") as compile):
            self.assertEqual(client.post(url).status_code, 401)
            app.dependency_overrides[get_current_user] = lambda: UserResponse(id="owner", email="o@example.org", role="user")
            self.assertEqual(client.post(base, json={"version": 2}).json()["status"], "revision_required")
            self.assertEqual(client.post(url).status_code, 503)
            compile.assert_not_called()
            settings.orchestra_latex_socket = "/run/restricted-test.sock"
            self.assertEqual(client.post(url, headers={"Origin": "https://other.example"}).status_code, 403)
            response = client.post(url)
            self.assertEqual((response.status_code, response.content), (200, b"%PDF-1.5"))
            self.assertEqual(response.headers["Content-Disposition"], 'attachment; filename="plagiarism-report-manuscript.pdf"')
            self.assertEqual(response.headers["Cache-Control"], "private, no-store")
            self.assertEqual(compile.call_args.kwargs, {"service_socket": "/run/restricted-test.sock"})
            self.assertIn(b"Before final export", compile.call_args.args[0]["manuscript.tex"])
            app.dependency_overrides[get_current_user] = lambda: UserResponse(id="intruder", email="i@example.org", role="user")
            self.assertEqual(client.post(url).status_code, 404)
            self.assertEqual(len(reports), 1)
            compile.assert_called_once()
            # A full compiler queue refuses the request and says when to retry.
            app.dependency_overrides[get_current_user] = lambda: UserResponse(id="owner", email="o@example.org", role="user")
            app.state.latex_compile_queue = SimpleNamespace(slot=lambda: (_ for _ in ()).throw(CompileQueueFull()))
            busy = client.post(url)
            self.assertEqual((busy.status_code, busy.headers.get("Retry-After")), (429, "30"))
            compile.assert_called_once()

    @unittest.skipUnless(os.getenv("CITEWISE_TEST_LATEX_SOCKET"), "restricted compiler fixture not configured")
    def test_originality_attachment_through_rootless_socket(self):
        import pymupdf

        app, project_id, _ = self._app()
        base = f"/api/v1/studio/projects/{project_id}/originality"
        with TestClient(app) as client:
            self.assertEqual(client.post(base + "/report.pdf").status_code, 401)
            app.dependency_overrides[get_current_user] = lambda: UserResponse(id="owner", email="o@example.org", role="user")
            report = client.post(base, json={"version": 2}).json()
            self.assertEqual(report["status"], "revision_required")
            pdf = client.post(base + "/report.pdf")
            self.assertEqual(pdf.status_code, 200, pdf.text[:250] if pdf.status_code != 200 else "")
            self.assertIn(".pdf", pdf.headers["Content-Disposition"])
            self.assertEqual(pdf.headers["Cache-Control"], "private, no-store")
            with pymupdf.open(stream=pdf.content, filetype="pdf") as document:
                text = " ".join(" ".join(page.get_text().split()) for page in document)
            self.assertIn("Plagiarism & Originality report", text)
            self.assertIn("project version 2", text)
            unresolved = report["summary"]["open_issues"]
            self.assertIn(f"Unresolved matches {unresolved}", text)
            self.assertIn(f"| Unresolved matches | {unresolved} |", client.get(base + "/report.md").text)
            app.dependency_overrides[get_current_user] = lambda: UserResponse(id="intruder", email="i@example.org", role="user")
            self.assertEqual(client.post(base + "/report.pdf").status_code, 404)

    def test_anonymous_requests_are_rejected(self):
        app, project_id, _ = self._app()
        with TestClient(app) as client:
            self.assertEqual(client.get(f"/api/v1/studio/projects/{project_id}/originality").status_code, 401)

    def test_dismissal_requires_a_reason(self):
        app, project_id, _ = self._app()
        app.dependency_overrides[get_current_user] = lambda: UserResponse(id="owner", email="o@example.org", role="user")
        with TestClient(app) as client:
            answer = client.post(f"/api/v1/studio/projects/{project_id}/originality/r/matches/m", json={"decision": "dismissed"})
        self.assertEqual(answer.status_code, 422)


@unittest.skipUnless(os.environ.get("CITEWISE_TEST_MONGO_URI"), "set CITEWISE_TEST_MONGO_URI for the MongoDB repository test")
class RepositoryMongoTests(unittest.TestCase):
    def test_reports_and_decisions_never_cross_owners(self):
        from pymongo import AsyncMongoClient
        from app.repositories.originality import OriginalityReportRepository

        async def scenario():
            client = AsyncMongoClient(os.environ["CITEWISE_TEST_MONGO_URI"])
            name = "citewise_test_originality_" + uuid4().hex[:8]
            try:
                repository = OriginalityReportRepository(client[name]["originality_reports"])
                await repository.ensure_indexes()
                report = await repository.create({"owner": "a", "project": "p", "cache_key": "k", "status": "revision_required",
                                                  "matches": [{"id": "m1", "review": "open"}]})
                self.assertIsNone(await repository.find("b", "p", report["_id"]))
                self.assertIsNone(await repository.latest("b", "p"))
                self.assertIsNone(await repository.cached("b", "p", "k"))
                self.assertFalse(await repository.decide("b", "p", report["_id"], "m1", "dismissed", "no", "b"))
                self.assertTrue(await repository.decide("a", "p", report["_id"], "m1", "dismissed", "Licensed", "a"))
                self.assertEqual((await repository.decisions("a", "p"))["m1"]["reason"], "Licensed")
                self.assertEqual(await repository.decisions("b", "p"), {})
                stored = await repository.find("a", "p", report["_id"])
                self.assertEqual(stored["matches"][0]["review"], "dismissed")
            finally:
                await client.drop_database(name)
                await client.close()
        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
