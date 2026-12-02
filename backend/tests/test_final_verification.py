"""Final batched verification: source-only evidence, every cited passage, bounded evidence-backed revision."""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from app.services.manuscript_engine import apply_verification, claim_passages, write_generated_section
from app.services.orchestra_runs import (
    _evidence_batch, check_original_pdf_quotes, final_verification, recover_claim_evidence, summary_evidence,
)
from app.services.studio_writing import WritingProviderError

SOURCE_A = "Seedling survival was 80 percent in the shaded plots after two seasons."
SOURCE_B = "Unshaded plots showed survival of 45 percent over the same period."


class OriginalPDFQuoteTests(unittest.IsolatedAsyncioTestCase):
    async def test_pdf_checks_the_physical_page_and_keeps_xml_on_its_own_path(self):
        passage = {"id": "indexed", "text": SOURCE_A, "sourceId": "ref", "sourceFormat": "pdf", "locator": "2"}
        claim = {"id": "claim", "text": SOURCE_A, "evidencePassages": [passage]}
        outcome = {"claim": {"status": "Supported", "quote": SOURCE_A, "passageId": "indexed"}}
        job = {"snapshot": {"references": [{"id": "ref", "paperId": "paper"}]}}
        ingestion = SimpleNamespace(read_original=Mock(return_value=b"original"))
        app = SimpleNamespace(state=SimpleNamespace(ingestion_service=ingestion))
        with patch("app.services.orchestra_runs.check_source_versions",
                   new=AsyncMock(return_value={"paper": {}})), patch(
                   "app.services.orchestra_runs.original_page_texts", return_value={2: SOURCE_B}) as original:
            self.assertEqual(await check_original_pdf_quotes(app, job, [claim], outcome),
                             {"claim": "original_pdf_quote_mismatch"})
            original.assert_called_once_with(b"original", {2})
            original.return_value = {2: SOURCE_A}
            self.assertEqual(await check_original_pdf_quotes(app, job, [claim], outcome), {})
            claim["text"] = "Shade affected seedling survival in the trial."
            outcome["claim"]["quote"] = "Introduction Shade affected seedling survival Methods The plots were surveyed."
            self.assertEqual(await check_original_pdf_quotes(app, job, [claim], outcome),
                             {"claim": "original_pdf_quote_mismatch"})
            passage.update(sourceFormat="xml", locator="Results")
            self.assertEqual(await check_original_pdf_quotes(app, job, [claim], outcome), {})
            self.assertEqual(original.call_count, 3)


def reply(payload):
    return {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(payload)}]}}],
            "usageMetadata": {"promptTokenCount": 30, "candidatesTokenCount": 12}}


def project_with(claims_text, passages):
    project = {"approved": ["s1", "s2"], "candidates": [{"id": "s1", "paperId": "p1"}, {"id": "s2", "paperId": "p2"}],
               "sections": [{"id": "body", "title": "Discussion", "body": ""}], "claims": []}
    evidence = [{"alias": f"p{index}", "id": f"paper{index}:0:h", "source_id": f"s{index}", "text": text, "page": index,
                 "section": None, "identity": "verified_published", "source_format": "pdf", "version": ["v"]}
                for index, text in enumerate(passages, 1)]
    draft = {"evidence": evidence, "claims": [{"claim_id": f"c{index}", "text": text, "passages": aliases,
                                               "kind": "published_claim"}
                                              for index, (text, aliases) in enumerate(claims_text, 1)]}
    write_generated_section(project, "body", draft, "run")
    return project


def harness(project, generate):
    saved = {"version": 1, "project": json.loads(json.dumps(project))}

    async def find(owner, project_id):
        return json.loads(json.dumps(saved))

    async def save(owner, project_id, version, data):
        saved.update(version=version + 1, project=json.loads(json.dumps(data)))
        return saved["version"]

    store = SimpleNamespace(reserve=AsyncMock(return_value=True), advance_version=AsyncMock(return_value=True))
    app = SimpleNamespace(state=SimpleNamespace(orchestra_runs=store, studio_repository=SimpleNamespace(find=find, save=save)))
    transport = Mock()
    transport.generate_content.side_effect = generate
    from app.services.orchestra_agents import OrchestraAgents
    agents = OrchestraAgents(transport)
    agents.cache = agents.budget = None
    agents.cache_write = None
    job = {"_id": "run", "owner": "o", "project": "p", "project_version": 1, "source_versions": {}, "request_limit": 28,
           "token_limit": 10 ** 9, "retry_count": 0}
    return app, job, agents, store, saved, transport


def payload_of(data):
    return json.loads(data["contents"][0]["parts"][0]["text"])


class EvidenceRemappingTests(unittest.IsolatedAsyncioTestCase):
    async def test_original_page_mismatch_triggers_recovery_and_checks_the_replacement(self):
        text = "Seedling survival was high in the shaded plots."
        project = project_with([(text, ["p1"])], [SOURCE_A])
        app, job, agents, store, saved, transport = harness(project, None)
        transport.name = "Ollama"
        app.state.ingestion_service = SimpleNamespace(read_original=Mock(return_value=b"original"))
        job["snapshot"] = {"references": project["candidates"]}
        replacement = {"id": "p1:4:new", "source_id": "s1", "paper_id": "p1", "title": "Seedling survival",
                       "text": SOURCE_A, "page": 5,
                       "section": "Results", "source_format": "pdf", "identity": "verified_published", "version": ["v"]}
        review = {"reviews": [{"claim_id": "k1", "status": "supported", "source_id": "e1", "quote": SOURCE_A,
                               "opposing_source_id": None, "opposing_quote": None}]}
        with (
            patch("app.services.orchestra_runs.check_source_versions", new=AsyncMock(return_value={"p1": {}})),
            patch("app.services.orchestra_runs.original_page_texts", side_effect=[{1: SOURCE_B}, {5: SOURCE_A}]) as original,
            patch("app.services.orchestra_runs.build_context", return_value={"evidence": [replacement]}),
            patch("app.services.orchestra_runs.dispatch", new=AsyncMock(return_value=review)),
        ):
            data, _ = await final_verification(app, job, agents, store)
        self.assertEqual([call.args[1] for call in original.call_args_list], [{1}, {5}])
        self.assertEqual(data["removed"], [])
        claim = saved["project"]["claims"][0]
        self.assertEqual((claim["status"], claim["locator"], claim["text"]), ("Supported", "5", text))

    async def test_replaces_unrelated_locator_with_independently_verified_same_paper_passage(self):
        text = "Seedling survival was 80 percent in the shaded plots."
        project = project_with([(text, ["p1"])], ["Plots were surveyed in early April."])
        claim = project["claims"][0]
        app, job, agents, store, _, _ = harness(project, None)
        app.state.ingestion_service = object()
        job["snapshot"] = {"references": project["candidates"]}
        evidence = {"id": "p1:4:new", "source_id": "s1", "paper_id": "p1", "text": SOURCE_A,
                    "page": 5, "section": "Results", "title": "Seedling survival", "source_format": "pdf",
                    "identity": "verified_published", "version": ["v"]}
        review = {"reviews": [{"claim_id": "k1", "status": "supported", "source_id": "e1", "quote": SOURCE_A,
                               "opposing_source_id": None, "opposing_quote": None}]}
        with patch("app.services.orchestra_runs.check_source_versions", new=AsyncMock(return_value={"p1": {}, "p2": {}})), \
                patch("app.services.orchestra_runs.build_context", return_value={"evidence": [evidence]}) as retrieve, \
                patch("app.services.orchestra_runs.dispatch", new=AsyncMock(return_value=review)) as verify:
            outcomes, _ = await recover_claim_evidence(app, job, agents, store, [claim],
                                                       {claim["id"]: {"status": "Unsupported"}}, 1)
        self.assertEqual(retrieve.call_args.args[3], {"p1": {}})
        verify.assert_awaited_once()
        self.assertEqual(outcomes[claim["id"]]["reason"], "evidence_mapping_corrected")
        apply_verification(project, outcomes, "run")
        self.assertEqual((claim["passageId"], claim["locator"], claim["text"]), ("p1:4:new", "5", text))


class SourceOnlyEvidenceTests(unittest.TestCase):
    def test_summary_sentences_are_verified_against_the_source_not_the_generated_text(self):
        project = project_with([("Seedling survival was 80 percent in shaded plots.", ["p1"])], [SOURCE_A])
        project["claims"][0]["status"] = "Supported"
        rows = summary_evidence(project)
        self.assertEqual(rows[0]["text"], SOURCE_A)  # writing context is the source passage only
        self.assertEqual(rows[0]["passage"], SOURCE_A)
        project["sections"].append({"id": "abstract", "title": "Abstract", "body": ""})
        write_generated_section(project, "abstract", {"evidence": rows, "claims": [{
            "claim_id": "a1", "text": "Shade raised seedling survival to 80 percent.", "passages": ["p1"],
            "kind": "published_claim"}]}, "run")
        abstract = next(row for row in project["claims"] if row["sectionId"] == "abstract")
        self.assertEqual(abstract["passage"], SOURCE_A)
        self.assertEqual([row["text"] for row in claim_passages(abstract)], [SOURCE_A])
        self.assertNotIn("shaded plots.", " ".join(row["text"] for row in claim_passages(abstract)).replace(SOURCE_A, ""))

    def test_every_cited_passage_is_sent_to_verification(self):
        project = project_with([("Survival was 80 percent with shade and 45 percent without it.", ["p1", "p2"])],
                               [SOURCE_A, SOURCE_B])
        claim = project["claims"][0]
        self.assertEqual(len(claim_passages(claim)), 2)
        _, evidence, cited = _evidence_batch([claim])
        self.assertEqual({row["text"] for row in evidence}, {SOURCE_A, SOURCE_B})
        self.assertEqual(cited[claim["id"]], ["e1", "e2"])

    def test_older_claims_without_passage_lists_still_verify_their_primary_passage(self):
        claim = {"id": "x", "text": "T.", "passageId": "p:0", "passage": SOURCE_A, "sourceId": "s1"}
        self.assertEqual(claim_passages(claim)[0]["text"], SOURCE_A)


class RevisionTests(unittest.IsolatedAsyncioTestCase):
    async def test_provider_outage_stops_verification_without_saving_or_retrying(self):
        project = project_with([(SOURCE_A, ["p1"]), (SOURCE_B, ["p2"])], [SOURCE_A, SOURCE_B])
        app, job, agents, store, saved, _ = harness(project, None)
        unavailable = AsyncMock(side_effect=WritingProviderError("ollama_unreachable"))
        with patch("app.services.orchestra_runs.dispatch", new=unavailable):
            with self.assertRaises(WritingProviderError) as caught:
                await final_verification(app, job, agents, store)
        self.assertEqual(caught.exception.category, "ollama_unreachable")
        unavailable.assert_awaited_once()
        self.assertEqual(saved["version"], 1)
        self.assertTrue(all(claim["status"] == "Not checked" for claim in saved["project"]["claims"]))

    async def test_unsupported_claim_is_revised_from_its_own_evidence_then_reverified(self):
        project = project_with([("Seedling survival was 95 percent in the shaded plots.", ["p1"])], [SOURCE_A])
        calls = []

        def generate(_, data):
            properties = data["generationConfig"]["responseJsonSchema"]["properties"]
            body = payload_of(data)
            calls.append("revise" if "revisions" in properties else "verify")
            if "revisions" in properties:
                extract = body["claims"][0]["extract_ids"][0]
                return reply({"revisions": [{"claim_id": body["claims"][0]["claim_id"],
                                             "text": "Seedling survival was 80 percent in the shaded plots after two seasons.",
                                             "extract_ids": [extract]}]})
            claim = body["claims"][0]
            if "95" in claim["text"]:
                return reply({"reviews": [{"claim_id": claim["claim_id"], "status": "unsupported"}]})
            return reply({"reviews": [{"claim_id": claim["claim_id"], "status": "supported",
                                       "source_id": claim["passages"][0], "quote": SOURCE_A}]})

        app, job, agents, store, saved, _ = harness(project, generate)
        data, usage = await final_verification(app, job, agents, store)
        self.assertEqual(calls, ["verify", "revise", "verify"])
        body = saved["project"]["sections"][0]["body"]
        self.assertEqual(body, "Seedling survival was 80 percent in the shaded plots after two seasons.")
        claim = saved["project"]["claims"][0]
        self.assertEqual((claim["status"], claim["reason"]), ("Supported", "revised_from_evidence"))
        self.assertEqual(claim["revisedFrom"], "Seedling survival was 95 percent in the shaded plots.")
        self.assertEqual((claim["sourceId"], claim["passageId"]), ("s1", "paper1:0:h"))
        self.assertEqual(claim["checkedHash"], claim["hash"])
        self.assertEqual((data["revised"], data["removed"]), (1, []))
        self.assertEqual(usage["total_dispatch_count"], 3)

    async def test_revision_that_fails_reverification_or_adds_facts_is_removed(self):
        project = project_with([("Seedling survival was 95 percent in the shaded plots.", ["p1"])], [SOURCE_A])

        def generate(_, data):
            properties = data["generationConfig"]["responseJsonSchema"]["properties"]
            body = payload_of(data)
            if "revisions" in properties:
                return reply({"revisions": [{"claim_id": body["claims"][0]["claim_id"],
                                             "text": "Seedling survival doubled in every forest worldwide.",
                                             "extract_ids": body["claims"][0]["extract_ids"][:1]}]})
            claim = body["claims"][0]
            # The verifier claims support with a quotation that is not in the source: deterministic checks reject it.
            return reply({"reviews": [{"claim_id": claim["claim_id"], "status": "supported" if "doubled" in claim["text"] else "unsupported",
                                       "source_id": claim["passages"][0], "quote": "survival doubled in every forest"}]})

        app, job, agents, store, saved, _ = harness(project, generate)
        data, _ = await final_verification(app, job, agents, store)
        self.assertEqual(saved["project"]["sections"][0]["body"], "")
        self.assertEqual(saved["project"]["claims"], [])
        self.assertEqual((data["revised"], len(data["removed"])), (0, 1))

    async def test_revision_budget_failure_falls_back_to_removal(self):
        project = project_with([("Seedling survival was 95 percent in the shaded plots.", ["p1"])], [SOURCE_A])

        def generate(_, data):
            claim = payload_of(data)["claims"][0]
            return reply({"reviews": [{"claim_id": claim["claim_id"], "status": "unsupported"}]})

        app, job, agents, store, saved, transport = harness(project, generate)
        store.reserve = AsyncMock(side_effect=[True, False])
        store.find = AsyncMock(return_value={"status": "running"})
        data, _ = await final_verification(app, job, agents, store)
        self.assertEqual(transport.generate_content.call_count, 1)
        self.assertEqual(saved["project"]["sections"][0]["body"], "")
        self.assertEqual(len(data["removed"]), 1)

    async def test_malformed_batch_is_retried_once_with_short_claim_aliases(self):
        project = project_with([("Seedling survival was 80 percent in the shaded plots.", ["p1"])], [SOURCE_A])
        seen = []

        def generate(_, data):
            claim = payload_of(data)["claims"][0]
            seen.append(claim["claim_id"])
            if len(seen) == 1:  # The model answers about a claim that was never sent.
                return reply({"reviews": [{"claim_id": "k9", "status": "supported", "source_id": "e1", "quote": SOURCE_A}]})
            return reply({"reviews": [{"claim_id": claim["claim_id"], "status": "supported", "source_id": "e1", "quote": SOURCE_A}]})

        app, job, agents, store, saved, _ = harness(project, generate)
        data, _ = await final_verification(app, job, agents, store)
        self.assertEqual(seen, ["k1", "k1"])
        self.assertEqual((data["failed_batches"], data["batch_count"]), (0, 2))
        self.assertEqual(saved["project"]["claims"][0]["status"], "Supported")
        self.assertEqual(saved["project"]["verification"]["status"], "complete")

    async def test_revision_in_source_voice_is_rejected(self):
        project = project_with([("Seedling survival was 95 percent in the shaded plots.", ["p1"])], [SOURCE_A])

        def generate(_, data):
            properties = data["generationConfig"]["responseJsonSchema"]["properties"]
            body = payload_of(data)
            if "revisions" in properties:
                return reply({"revisions": [{"claim_id": "k1", "text": "In this study we found 80 percent survival in shaded plots.",
                                             "extract_ids": body["claims"][0]["extract_ids"][:1]}]})
            return reply({"reviews": [{"claim_id": "k1", "status": "unsupported"}]})

        app, job, agents, store, saved, transport = harness(project, generate)
        data, _ = await final_verification(app, job, agents, store)
        self.assertEqual(transport.generate_content.call_count, 2)  # verify + revise; no re-check of a rejected revision
        self.assertEqual((data["revised"], len(data["removed"])), (0, 1))

    def test_ollama_verification_schema_only_allows_batch_claim_ids(self):
        from app.services.orchestra_agents import OrchestraAgents
        transport = Mock()
        transport.name = "Ollama"
        transport.model = "deepseek-r1:8b"
        captured = {}

        def generate(_, data):
            captured["schema"] = data["generationConfig"]["responseJsonSchema"]
            return reply({"reviews": [{"claim_id": "k1", "status": "supported", "support_id": "", "opposition_id": ""}]})

        transport.generate_content.side_effect = generate
        OrchestraAgents(transport).run("verify", {"claims": [{"claim_id": "k1", "text": "Seedling survival was 80 percent.",
                                                              "passages": ["e1"]}],
                                                  "passages": [{"id": "e1", "text": SOURCE_A}]}, "op")
        self.assertIn('"enum": ["k1"]', json.dumps(captured["schema"]))

    def test_revision_never_duplicates_another_sentence(self):
        project = project_with([("Seedling survival was 80 percent in the shaded plots after two seasons.", ["p1"]),
                                ("Shade had no measurable effect on seedlings.", ["p1"])], [SOURCE_A])
        first, second = project["claims"]
        removed = apply_verification(project, {
            first["id"]: {"status": "Supported", "quote": SOURCE_A},
            second["id"]: {"status": "Supported", "quote": SOURCE_A, "originalStatus": "Unsupported",
                           "revisedText": "Seedling survival was 80 percent in the shaded plots after two seasons."}}, "run")
        self.assertEqual(len(removed), 1)
        self.assertEqual(project["sections"][0]["body"], first["text"])


class BudgetReservationTests(unittest.IsolatedAsyncioTestCase):
    async def test_main_revision_leaves_calls_for_conclusion_abstract_and_their_check(self):
        from app.services.orchestra_runs import revision_allowance
        job = {"_id": "r", "owner": "o", "project": "p", "request_limit": 28, "cursor": 11, "dispatches": 20,
               "stages": [{"role": "section"}] * 11 + [{"role": "final_verify"}, {"role": "section"}, {"role": "section"},
                                                      {"role": "final_verify"}, {"role": "references"}]}
        store = SimpleNamespace(find=AsyncMock(return_value={"dispatches": 20}))
        self.assertEqual(await revision_allowance(store, job), 4)  # 28 - 20 - (1 + 1 + 2)
        store.find = AsyncMock(return_value={"dispatches": 25})
        self.assertEqual(await revision_allowance(store, job), 0)

    async def test_revision_stops_when_its_allowance_is_spent(self):
        from app.services.orchestra_runs import revise_claims
        transport = Mock()
        from app.services.orchestra_agents import OrchestraAgents
        agents = OrchestraAgents(transport)
        agents.cache = None
        revised, usage = await revise_claims({"_id": "r"}, agents, SimpleNamespace(), [{"id": "x", "text": "T."}], False, 1)
        self.assertEqual((revised, usage[0]["skipped"]), ({}, "revision_budget_reserved"))
        transport.generate_content.assert_not_called()

    def test_abstract_may_restate_the_body_but_not_copy_it(self):
        project = project_with([("Seedling survival was 80 percent in the shaded plots after two seasons.", ["p1"])], [SOURCE_A])
        project["sections"].append({"id": "abstract", "title": "Abstract", "body": ""})
        evidence = [{"alias": "p1", "id": "paper1:0:h", "source_id": "s1", "text": SOURCE_A, "page": 1, "section": None}]
        draft = {"evidence": evidence, "claims": [
            {"claim_id": "a", "text": "Seedling survival was 80 percent in the shaded plots after two seasons.", "passages": ["p1"], "kind": "published_claim"},
            {"claim_id": "b", "text": "Shaded plots retained 80 percent of seedlings across two seasons.", "passages": ["p1"], "kind": "published_claim"}]}
        result = write_generated_section(project, "abstract", draft, "run", summary=True)
        self.assertEqual(result["duplicates_removed"], 1)
        self.assertEqual(project["sections"][1]["body"], "Shaded plots retained 80 percent of seedlings across two seasons.")


class GeneratedTextHygieneTests(unittest.TestCase):
    def test_copied_citation_markers_are_removed_and_mappings_kept(self):
        project = project_with([("Models consult domain data during generation, improving accuracy [154], [155].", ["p1"]),
                                ("Grounding reduced errors in open-domain answers (Lewis et al., 2020).", ["p1"])], [SOURCE_A])
        body = project["sections"][0]["body"]
        self.assertNotRegex(body, r"\[\d+\]|et al\.")
        self.assertEqual(len(project["claims"]), 2)
        self.assertTrue(all(row["passageId"] == "paper1:0:h" for row in project["claims"]))

    def test_source_first_person_voice_is_not_adopted(self):
        project = project_with([("Our survey focuses on the scope of earlier studies.", ["p1"]),
                                ("This study systematically examines hallucination in language models.", ["p1"]),
                                ("Users in the US market were surveyed about chat apps.", ["p1"])], [SOURCE_A])
        result_texts = [row["text"] for row in project["claims"]]
        self.assertEqual(result_texts, ["Users in the US market were surveyed about chat apps."])

    def test_mostly_contained_sentence_counts_as_duplicate(self):
        from app.services.manuscript_engine import _tokens, near_duplicate
        first = "Retrieval grounding lowered hallucination rates in open domain question answering benchmarks."
        self.assertTrue(near_duplicate("Retrieval grounding lowered hallucination rates in open domain question answering.",
                                       [_tokens(first)]))
        self.assertFalse(near_duplicate("Seedling survival differed between shaded and open plots.", [_tokens(first)]))


class CancelFenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_run_does_not_save_a_section_finished_after_the_cancel(self):
        from app.services.manuscript_engine import persist
        from app.services.studio_writing import WritingProviderError
        save = AsyncMock(return_value=2)
        app = SimpleNamespace(state=SimpleNamespace(
            studio_repository=SimpleNamespace(find=AsyncMock(return_value={"version": 1, "project": {"sections": []}}), save=save),
            orchestra_runs=SimpleNamespace(advance_version=AsyncMock(return_value=False))))
        with self.assertRaisesRegex(WritingProviderError, "run_cancelled"):
            await persist(app, {"owner": "o", "project": "p", "project_version": 1}, lambda project: None)
        save.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()


class EngineEfficiencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_unsupported_summary_sentence_is_removed_without_a_revision_call(self):
        project = project_with([("Seedling survival was 80 percent in the shaded plots after two seasons.", ["p1"])], [SOURCE_A])
        project["claims"][0]["status"] = "Supported"
        project["sections"].append({"id": "abstract", "title": "Abstract", "body": ""})
        write_generated_section(project, "abstract", {"evidence": summary_evidence(project), "claims": [{
            "claim_id": "a1", "text": "Shade tripled survival in every studied forest.", "passages": ["p1"],
            "kind": "published_claim"}]}, "run", summary=True)
        calls = []

        def generate(_, data):
            properties = data["generationConfig"]["responseJsonSchema"]["properties"]
            calls.append("revise" if "revisions" in properties else "verify")
            claim = payload_of(data)["claims"][0]
            return reply({"reviews": [{"claim_id": claim["claim_id"], "status": "unsupported"}]})

        app, job, agents, store, saved, _ = harness(project, generate)
        data, _ = await final_verification(app, job, agents, store)
        self.assertEqual(calls, ["verify"])
        self.assertEqual((data["revision_attempts"], len(data["removed"])), (0, 1))
        abstract = next(row for row in saved["project"]["sections"] if row["id"] == "abstract")
        self.assertEqual(abstract["body"], "")

    def test_call_estimate_covers_drafts_batches_and_revision(self):
        from app.services.orchestra_runs import ESTIMATED_REVISION_CALLS, REVISE_BATCH_CLAIMS, REVISE_MAX_CLAIMS, manuscript_stages
        sections = [{"id": title, "title": title, "body": ""} for title in
                    ("Abstract", "Introduction", "Background", "Discussion", "Conclusion", "References")]
        stages = manuscript_stages(sections)
        main = next(row for row in stages if row["role"] == "final_verify" and not row.get("summary"))
        self.assertEqual(ESTIMATED_REVISION_CALLS, 2 * -(-REVISE_MAX_CLAIMS // REVISE_BATCH_CLAIMS))
        self.assertGreaterEqual(main["estimated_batches"], ESTIMATED_REVISION_CALLS + 1)
        self.assertEqual([row["role"] for row in stages][-1], "references")

    def test_missing_evidence_is_recorded_and_paragraphs_follow_sources(self):
        project = {"sections": [{"id": "body", "title": "Discussion", "body": ""}], "claims": []}
        evidence = [{"alias": "p1", "id": "a:0:h", "source_id": "s1", "text": SOURCE_A, "page": 1},
                    {"alias": "p2", "id": "b:0:h", "source_id": "s2", "text": SOURCE_B, "page": 2}]
        texts = [("Shaded seedlings survived at 80 percent after two seasons.", "p1"),
                 ("Survival in the shaded plots was measured over two seasons.", "p1"),
                 ("The shaded plots were compared after the second season.", "p1"),
                 ("Unshaded plots retained 45 percent of their seedlings.", "p2"),
                 ("Survival without shade was recorded for the same period.", "p2"),
                 ("Open plots had lower survival than any shaded plot.", "p2")]
        draft = {"evidence": evidence, "missing": ["Soil moisture measurements"],
                 "claims": [{"claim_id": f"c{i}", "text": text, "passages": [alias], "kind": "published_claim"}
                            for i, (text, alias) in enumerate(texts)]}
        write_generated_section(project, "body", draft, "run")
        section = project["sections"][0]
        self.assertEqual(section["generated"]["missing"], ["Soil moisture measurements"])
        self.assertEqual(len(section["body"].split("\n\n")), 2)
        self.assertTrue(section["body"].split("\n\n")[1].startswith("Unshaded plots"))


class OutlineAndMissingTests(unittest.TestCase):
    def test_theme_sections_scale_with_indexed_sources(self):
        from app.services.manuscript_plan import build_outline
        themes = ["Sampling Strategies", "Identification Methods", "Reporting Units", "Sediment Processes"]
        two = build_outline("Review", "Microplastics in rivers", themes, source_count=2)
        six = build_outline("Review", "Microplastics in rivers", themes, source_count=6)
        self.assertEqual([title for title in themes if title in two], themes[:2])
        self.assertEqual([title for title in themes if title in six], themes[:3])

    def test_section_sentences_misplaced_in_missing_are_not_shown_as_gaps(self):
        project = {"sections": [{"id": "body", "title": "Discussion", "body": ""}], "claims": []}
        evidence = [{"alias": "p1", "id": "a:0:h", "source_id": "s1", "text": SOURCE_A, "page": 1}]
        draft = {"evidence": evidence, "claims": [{"claim_id": "c1", "text": "Shaded seedlings survived at 80 percent.",
                                                   "passages": ["p1"], "kind": "published_claim"}],
                 "missing": ["Soil moisture data", "Faure et al. conducted an ecosystemic review of microplastics in Lake "
                             "Geneva, finding plastics in water and sediment but not in biota, which suggests a gap."]}
        write_generated_section(project, "body", draft, "run")
        self.assertEqual(project["sections"][0]["generated"]["missing"], ["Soil moisture data"])


class BibliographyMetadataTests(unittest.TestCase):
    def test_fulltext_identity_takes_missing_fields_only_from_the_same_doi_record(self):
        from app.services.orchestra_export import with_registry_metadata
        identity = {"status": "verified_fulltext", "title": "Seedling Trial", "doi": "10.1/Abc"}
        source = {"doi": "10.1/abc", "authors": "Ana Rivera, Luis Torres", "date": "2021-04-01", "venue": "Forest Ecology"}
        filled = with_registry_metadata(identity, source)
        self.assertEqual((filled["authors"], filled["year"], filled["venue"]), (["Ana Rivera", "Luis Torres"], 2021, "Forest Ecology"))
        self.assertEqual(filled["title"], "Seedling Trial")
        self.assertEqual(with_registry_metadata(identity, {**source, "doi": "10.1/other"}), identity)
        self.assertEqual(with_registry_metadata({**identity, "venue": "Kept"}, source)["venue"], "Kept")


class HeadingTests(unittest.TestCase):
    def test_numbered_section_labels_are_removed_from_theme_headings(self):
        from app.services.manuscript_plan import clean_heading
        self.assertEqual(clean_heading("Section 1: Performance Comparison"), "Performance Comparison")
        self.assertEqual(clean_heading("Theme II - Efficiency Analysis"), "Efficiency Analysis")
        self.assertEqual(clean_heading("2.1 Applicability Across Tasks"), "Applicability Across Tasks")
        self.assertEqual(clean_heading("Sectional Analysis of Rivers"), "Sectional Analysis of Rivers")


class VerificationEfficiencyTests(unittest.IsolatedAsyncioTestCase):
    """Fewer model calls without weakening the checks: each case keeps the outcome the model path would give."""

    def local(self, project, generate):
        app, job, agents, store, saved, transport = harness(project, generate)
        transport.name = "Ollama"
        return app, job, agents, store, saved, transport

    async def test_claim_without_overlapping_extract_is_decided_without_a_model_call(self):
        project = project_with([("Seedling survival was 80 percent in the shaded plots.", ["p1"]),
                                ("Quantum annealers factor large semiprimes efficiently.", ["p1"])], [SOURCE_A])
        verified = []

        def generate(_, data):
            properties = data["generationConfig"]["responseJsonSchema"]["properties"]
            body = payload_of(data)
            if "revisions" in properties:
                return reply({"revisions": []})
            verified.extend(row["text"] for row in body["claims"])
            claim = body["claims"][0]
            return reply({"reviews": [{"claim_id": claim["claim_id"], "status": "supported",
                                       "support_id": claim["candidate_extract_ids"][0], "opposition_id": ""}]})

        app, job, agents, store, saved, _ = self.local(project, generate)
        data, usage = await final_verification(app, job, agents, store)
        self.assertEqual(verified, ["Seedling survival was 80 percent in the shaded plots."])
        self.assertEqual(data["deterministic"], 1)
        self.assertEqual([row["reason"] for row in data["removed"]], ["no_overlapping_extract"])
        self.assertNotIn("Quantum", saved["project"]["sections"][0]["body"])
        self.assertEqual([row["status"] for row in saved["project"]["claims"]], ["Supported"])

    async def test_unknown_review_is_discarded_and_an_unanswered_claim_is_checked_once_more(self):
        project = project_with([("Seedling survival was 80 percent in the shaded plots.", ["p1"]),
                                ("Unshaded plots showed survival of 45 percent.", ["p2"])], [SOURCE_A, SOURCE_B])
        batches = []

        def generate(_, data):
            body = payload_of(data)
            batches.append([row["text"] for row in body["claims"]])
            first = body["claims"][0]
            reviews = [{"claim_id": first["claim_id"], "status": "supported",
                        "support_id": first["candidate_extract_ids"][0], "opposition_id": ""}]
            if len(batches) == 1:
                # The verifier answers about a claim outside the batch and skips the second claim.
                reviews.append({"claim_id": "k9", "status": "supported", "support_id": "", "opposition_id": ""})
            return reply({"reviews": reviews})

        app, job, agents, store, saved, _ = self.local(project, generate)
        data, _ = await final_verification(app, job, agents, store)
        self.assertEqual(len(batches), 2)
        self.assertEqual(batches[1], ["Unshaded plots showed survival of 45 percent."])
        self.assertEqual((data["failed_batches"], data["batch_count"]), (0, 2))
        self.assertEqual([row["status"] for row in saved["project"]["claims"]], ["Supported", "Supported"])
        self.assertEqual(saved["project"]["verification"]["status"], "complete")

    async def test_claim_still_unanswered_after_its_second_check_stays_not_checked(self):
        project = project_with([("Seedling survival was 80 percent in the shaded plots.", ["p1"])], [SOURCE_A])
        app, job, agents, store, saved, transport = self.local(project, lambda _, data: reply({"reviews": []}))
        data, _ = await final_verification(app, job, agents, store)
        self.assertEqual(transport.generate_content.call_count, 2)
        self.assertEqual(saved["project"]["claims"][0]["status"], "Not checked")
        self.assertTrue(saved["project"]["sections"][0]["body"])  # unverified text is kept and reported, not deleted
        self.assertEqual(saved["project"]["verification"]["status"], "incomplete")

    async def test_duplicated_answer_is_asked_again_not_trusted(self):
        project = project_with([("Seedling survival was 80 percent in the shaded plots.", ["p1"])], [SOURCE_A])
        responses = [reply({"reviews": [{"claim_id": "k1", "status": "supported", "support_id": "", "opposition_id": ""}] * 2}),
                     reply({"reviews": [{"claim_id": "k1", "status": "supported", "support_id": "e1.1", "opposition_id": ""}]})]

        def generate(_, data):
            return responses.pop(0)

        app, job, agents, store, saved, transport = self.local(project, generate)
        cache = SimpleNamespace(fetch=AsyncMock(return_value=None), save=AsyncMock())
        agents.cache = cache
        await final_verification(app, job, agents, store)
        self.assertEqual(transport.generate_content.call_count, 2)
        self.assertEqual(cache.save.await_count, 2)  # both validated; the duplicate answer was re-asked, not trusted
        self.assertEqual(saved["project"]["claims"][0]["status"], "Supported")

    def test_batches_count_a_shared_passage_once(self):
        from app.services.orchestra_runs import pack_batches
        passage = {"id": "a", "text": "x" * 800}
        claims = [{"id": str(index), "text": "y" * 100, "evidencePassages": [passage]} for index in range(6)]
        self.assertEqual(len(pack_batches(claims, max_claims=10, max_chars=1500)), 1)
        distinct = [{"id": str(index), "text": "y" * 100, "evidencePassages": [{"id": str(index), "text": "x" * 800}]}
                    for index in range(6)]
        self.assertEqual(len(pack_batches(distinct, max_claims=10, max_chars=1500)), 6)


class ManuscriptQualityTests(unittest.TestCase):
    def test_prompt_placeholders_and_passage_talk_never_reach_the_manuscript(self):
        from app.services.manuscript_engine import clean_generated_sentence
        self.assertEqual(clean_generated_sentence("Studies of X found that use did not predict symptoms.")[1], "meta_reference")
        self.assertEqual(clean_generated_sentence("The passage states that retrieval helps.")[1], "meta_reference")
        self.assertEqual(clean_generated_sentence("The current review synthesized eleven studies.")[1], "source_voice")
        self.assertEqual(clean_generated_sentence("This systematic review synthesized empirical research.")[1], "source_voice")
        self.assertEqual(clean_generated_sentence("This narrative meta-analysis pooled twelve trials.")[1], "source_voice")
        self.assertIsNone(clean_generated_sentence("This approach reduced sampling time.")[1])
        self.assertEqual(clean_generated_sentence("The design limits causal conclusions, as mentioned in the passage."),
                         ("The design limits causal conclusions.", None))
        self.assertEqual(clean_generated_sentence("One cohort study found X-ray exposure was low.")[1], None)

    def test_abstract_framing_is_factual_unsourced_and_never_counted_as_verified(self):
        from app.services.manuscript_engine import frame_summary
        project = project_with([("Seedling survival was 80 percent in the shaded plots.", ["p1"])], [SOURCE_A])
        project["claims"][0]["status"] = "Supported"
        project["topic"] = "Shade and seedling survival"
        project["sections"].append({"id": "abstract", "title": "Abstract", "body": ""})
        evidence = summary_evidence(project)
        draft = {"evidence": evidence, "claims": [{"claim_id": "a1", "kind": "published_claim", "passages": ["p1"],
                 "text": "Shaded seedlings survived at higher rates than unshaded ones over two seasons."}]}
        write_generated_section(project, "abstract", frame_summary(project, draft, "abstract"), "run", summary=True)
        body = project["sections"][1]["body"]
        self.assertTrue(body.startswith("This review examines published evidence on shade and seedling survival."))
        self.assertIn("1 publication whose full text was accessible", body)
        self.assertTrue(body.endswith("indicative rather than exhaustive."))
        statuses = [row["status"] for row in project["claims"] if row["sectionId"] == "abstract"]
        self.assertEqual(sorted(statuses), ["Framing", "Framing", "Framing", "Not checked"])

    def test_summary_with_only_framing_is_reported_as_missing_evidence(self):
        from app.services.manuscript_engine import frame_summary
        project = project_with([], [SOURCE_A])
        project["topic"] = "Shade and seedling survival"
        project["sections"].append({"id": "abstract", "title": "Abstract", "body": ""})
        write_generated_section(project, "abstract", frame_summary(project, {"evidence": [], "claims": []}, "abstract"),
                                "run", summary=True)
        generated = project["sections"][1]["generated"]
        self.assertEqual(generated["state"], "insufficient_evidence")
        self.assertIn("An evidence-backed synthesis of the main findings", generated["missing"])

    def test_keywords_fall_back_to_topic_phrases(self):
        from app.services.manuscript_plan import keywords_text
        self.assertEqual(keywords_text({"topic": "Effects of structured exercise interventions on glycemic control in "
                                                 "adults with type 2 diabetes"}),
                         "Structured exercise interventions; Glycemic control; Type 2 diabetes")


class SectionOpeningTests(unittest.TestCase):
    def test_pronoun_subject_sentences_are_rejected(self):
        from app.services.manuscript_engine import clean_generated_sentence
        self.assertEqual(clean_generated_sentence("It highlights that retrieval reduces errors.")[1], "meta_reference")
        self.assertIsNone(clean_generated_sentence("Items were scored twice.")[1])

    def test_connective_left_at_the_start_of_a_section_is_removed_with_its_mapping(self):
        project = project_with([("Seedling survival was 80 percent in the shaded plots.", ["p1"]),
                                ("Additionally, unshaded plots showed survival of 45 percent.", ["p2"])], [SOURCE_A, SOURCE_B])
        first, second = project["claims"]
        first.update(status="Unsupported")
        second.update(status="Supported", checkedHash=second["hash"])
        apply_verification(project, {first["id"]: {"status": "Unsupported"}}, "run")
        body = project["sections"][0]["body"]
        self.assertEqual(body, "Unshaded plots showed survival of 45 percent.")
        claim, = project["claims"]
        self.assertEqual(claim["text"], body)
        self.assertEqual(claim["checkedHash"], claim["hash"])


class AttributionTests(unittest.TestCase):
    def test_ambiguous_source_references_are_rejected(self):
        from app.services.manuscript_engine import clean_generated_sentence
        self.assertEqual(clean_generated_sentence("The paper demonstrates that tuning fails.")[1], "source_voice")
        self.assertEqual(clean_generated_sentence("The introduction presents a new architecture.")[1], "source_voice")
        self.assertEqual(clean_generated_sentence("Accuracy rose, as reported in Table 3.")[1], "meta_reference")
        self.assertIsNone(clean_generated_sentence("Section sizes varied widely across rivers.")[1])

    def test_framing_keeps_title_case_topics_and_acronyms(self):
        from app.services.manuscript_engine import _subject
        self.assertEqual(_subject("Prefix-Tuning with Soft Prompts for Encoder-Decoder Summarization"),
                         "the topic “Prefix-Tuning with Soft Prompts for Encoder-Decoder Summarization”")
        self.assertEqual(_subject("RAG for clinical QA"), "RAG for clinical QA")
        self.assertEqual(_subject("Microplastic contamination in freshwater rivers"), "microplastic contamination in freshwater rivers")


class SectionPurposeTests(unittest.TestCase):
    def test_limitations_keep_only_limitations(self):
        project = project_with([], [SOURCE_A, SOURCE_B])
        draft = {"evidence": [{"alias": "p1", "id": "paper1:0:h", "source_id": "s1", "text": SOURCE_A, "page": 1, "section": None,
                               "identity": "verified_published", "source_format": "pdf", "version": ["v"]}],
                 "claims": [{"claim_id": "a", "kind": "published_claim", "passages": ["p1"],
                             "text": "Shaded plots improve seedling survival to 80 percent after two seasons."},
                            {"claim_id": "b", "kind": "published_claim", "passages": ["p1"],
                             "text": "The survival data come from only two seasons, which limits long-term conclusions."}]}
        result = write_generated_section(project, "body", draft, "run", purpose="limitations")
        self.assertEqual(result["off_purpose_removed"], 1)
        self.assertTrue(project["sections"][0]["body"].startswith("The survival data come from only two seasons"))

    def test_comparison_from_one_source_is_not_presented(self):
        project = project_with([], [SOURCE_A, SOURCE_B])
        evidence = [{"alias": "p1", "id": "paper1:0:h", "source_id": "s1", "text": SOURCE_A, "page": 1, "section": None,
                     "identity": "verified_published", "source_format": "pdf", "version": ["v"]}]
        claims = [{"claim_id": "a", "kind": "published_claim", "passages": ["p1"],
                   "text": "Seedling survival reached 80 percent in shaded plots after two seasons."}]
        result = write_generated_section(project, "body", {"evidence": evidence, "claims": claims}, "run", purpose="comparative")
        self.assertEqual(result["status"], "insufficient_evidence")
        self.assertEqual(project["sections"][0]["body"], "")
        self.assertEqual(project["sections"][0]["generated"]["missing"], ["Comparable evidence from at least two indexed sources"])
        evidence.append({"alias": "p2", "id": "paper2:0:h", "source_id": "s2", "text": SOURCE_B, "page": 2, "section": None,
                         "identity": "verified_published", "source_format": "pdf", "version": ["v"]})
        claims.append({"claim_id": "b", "kind": "published_claim", "passages": ["p2"],
                       "text": "Unshaded plots showed survival of 45 percent over the same period."})
        project["sections"][0]["generated"] = None
        result = write_generated_section(project, "body", {"evidence": evidence, "claims": claims}, "run", purpose="comparative")
        self.assertEqual(result["status"], "written")


class CopiedLayoutTests(unittest.TestCase):
    def test_pdf_layout_debris_and_source_internal_voice_are_rejected(self):
        from app.services.manuscript_engine import clean_generated_sentence
        rejected = ["Machine Learning for Disease Detection and Prevention Crop diseases are among the most threatening factors.",
                    "AI improves resource efficiency, contributing directly to long-term food security. nitrogen leaching decreased.",
                    "The literature search for this review was conducted using keywords such as precision agriculture.",
                    "RESULTS AND DISCUSSION The model reduced spraying by half."]
        for text in rejected:
            self.assertIsNotNone(clean_generated_sentence(text)[1], text)
        self.assertEqual(clean_generated_sentence("Farm sectors face climate pressure, as stated in the introduction."),
                         ("Farm sectors face climate pressure.", None))
        for text in ("Convolutional neural networks detected leaf blight with 96 percent accuracy in field images.",
                     "Artificial Intelligence (AI) has emerged as a tool for crop monitoring in several studies."):
            self.assertIsNone(clean_generated_sentence(text)[1], text)


class PassageAliasTests(unittest.TestCase):
    def test_internal_passage_ids_never_reach_the_text(self):
        from app.services.manuscript_engine import clean_generated_sentence
        for text in ("About 10% of binaries escape, according to p27.", "Kicks hinder binaries, a concern raised in passage p14."):
            self.assertEqual(clean_generated_sentence(text)[1], "meta_reference")
        self.assertIsNone(clean_generated_sentence("Masses near 85 solar masses lie in the pair-instability gap.")[1])


class ClauseLevelVerificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_assertion_is_verified_and_the_verdicts_are_merged(self):
        # A supported first clause must not carry an unsupported second clause into "Supported".
        text = "Seedling survival was 80 percent in the shaded plots after two seasons, which doubled timber yields in later decades."
        project = project_with([(text, ["p1"])], [SOURCE_A])
        seen = []

        def generate(_, data):
            reviews = []
            for claim in payload_of(data)["claims"]:
                seen.append((claim["text"], claim.get("context", "")))
                supported = "timber" not in claim["text"]
                reviews.append({"claim_id": claim["claim_id"], "status": "supported" if supported else "unsupported",
                                "source_id": "e1" if supported else None, "quote": SOURCE_A if supported else None})
            return reply({"reviews": reviews})

        app, job, agents, store, saved, _ = harness(project, generate)
        await final_verification(app, job, agents, store)
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[1][1], "Seedling survival was 80 percent in the shaded plots after two seasons.")
        claim = saved["project"]["claims"][0]
        self.assertEqual((claim["status"], claim["text"]), ("Partially supported", text))
        self.assertIn(text, saved["project"]["sections"][0]["body"])

    async def test_a_single_assertion_is_sent_once(self):
        project = project_with([("Seedling survival was 80 percent in the shaded plots after two seasons.", ["p1"])], [SOURCE_A])
        seen = []

        def generate(_, data):
            claims = payload_of(data)["claims"]
            seen.extend(claims)
            return reply({"reviews": [{"claim_id": claim["claim_id"], "status": "supported", "source_id": "e1", "quote": SOURCE_A}
                                      for claim in claims]})

        app, job, agents, store, saved, _ = harness(project, generate)
        await final_verification(app, job, agents, store)
        self.assertEqual((len(seen), saved["project"]["claims"][0]["status"]), (1, "Supported"))
