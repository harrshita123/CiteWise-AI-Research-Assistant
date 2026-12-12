"""Refine & Polish: protected research content, deterministic checks, runs and approval.

Model responses are mocked throughout; no inference runs in these tests.
"""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.dependencies import get_current_user
from app.models import UserResponse
from app.routers.orchestra import RefineRequest, StartRun
from app.services import refinement as r
from app.services.orchestra_runs import new_job
from app.services.refine_runs import plan, refine_step
from app.services.writing_errors import WritingProviderError
from test_originality_revision import Harness

FINDING = "Regular walking with a pedometer increased daily step counts by 2,000 steps in older adults [1]."
LIMIT = "However, the trial was small and may not generalise to younger groups."
TYPO = "The the results are discussed in Fig. 2 below."
BODY = f"{FINDING} {LIMIT}\n\n{TYPO}"
PASSAGE = "Pedometer walking increased daily step counts by 2,000 steps in older adults."
DOMAINS = {
    "computer science": ("ResNet-50 reached 92.4% top-1 accuracy on 1.2 million images, outperforming VGG-16 [4].",
                         {"ResNet-50", "92.4%", "VGG-16", "[4]"}),
    "model variants": ("GPT-Neo-125M was compared with GPT-Neo-1.3B [3].",
                       {"GPT-Neo-125M", "GPT-Neo-1.3B", "[3]"}),
    "medicine": ("In the RECOVERY trial, dexamethasone reduced 28-day mortality (RR = 0.83; 95% CI) among 2,104 "
                 "patients (Horby et al., 2021).", {"RECOVERY", "RR = 0.83", "95% CI", "2,104 patients", "(Horby et al., 2021)"}),
    "environmental science": ("In Study 2, cool roofs lowered land surface temperature by 0.8 °C across 18 cities (Fig. 3).",
                              {"Study 2", "0.8 °C", "18 cities", "Fig. 3"}),
    "physics": ("The energy is $E = mc^2$ and the measured flux was 3.2 mW (see Eq. 4; doi:10.1000/abc.12).",
                {"$E = mc^2$", "3.2 mW", "Eq. 4", "doi:10.1000/abc.12"}),
    "psychology": ("Participants described the task as “surprisingly tiring” in Experiment 1 (n = 48).",
                   {"“surprisingly tiring”", "Experiment 1", "n = 48"}),
}


def project():
    return {"id": "project", "topic": "Walking", "title": "Walking", "paperType": "Review",
            "sections": [{"id": "intro", "title": "Introduction", "body": BODY},
                         {"id": "disc", "title": "Discussion", "body": "Walking programmes were well accepted."},
                         {"id": "refs", "title": "References", "body": "[1] A walking trial. 2020."}],
            "approved": ["src"], "candidates": [{"id": "src", "title": "Walking trial", "paperId": "paper"}],
            "claims": [{"id": "c1", "sectionId": "intro", "text": FINDING, "sourceId": "src", "origin": "generated",
                        "status": "Supported", "passageId": "paper:0:hash", "passage": PASSAGE, "locator": "5"}],
            "versions": [], "originalityPolicy": None}


def polish_reply(change=lambda text: text.replace("Regular walking", "Routine walking"), verify="supported"):
    async def reply(store, job, agents, role, payload):
        agents.usage = {"model": "mock", "provider": "mock", "dispatch_count": 1, "input_tokens": 100, "output_tokens": 40}
        if role == "polish":
            return {"segments": [{"id": row["id"], "text": change(row["text"])} for row in payload["segments"]]}
        if role == "verify":
            return {"reviews": [{"claim_id": row["claim_id"], "status": verify, "source_id": "e1", "quote": PASSAGE,
                                 "opposing_source_id": None, "opposing_quote": None} for row in payload["claims"]]}
        raise AssertionError(role)
    return AsyncMock(side_effect=reply)


class ProtectedContentTests(unittest.TestCase):
    def test_research_content_is_protected_across_domains(self):
        for domain, (text, expected) in DOMAINS.items():
            with self.subTest(domain):
                found = {row.text for row in r.protected_spans(text)}
                self.assertTrue(expected <= found, (domain, expected - found))

    def test_frozen_terms_and_reasons_are_reported(self):
        spans = r.protected_spans("Daily step count rose with step count feedback.", ["step count"])
        self.assertEqual([row.kind for row in spans], ["frozen", "frozen"])
        self.assertEqual(r.describe(spans), [{"text": "step count", "kind": "frozen", "reason": r.REASONS["frozen"]}])

    def test_sentences_keep_abbreviations_and_rebuild_the_text_exactly(self):
        text = "Smith et al. (2020) used a model (Fig. 2). It worked.\n\nA new paragraph follows. And ends here."
        segments, table, _ = r.prepare(text, 0, len(text))
        self.assertEqual([row.text for row in segments][:2], ["Smith et al. (2020) used a model (Fig. 2).", "It worked."])
        self.assertEqual("".join(row.text + row.gap for row in segments), text)
        self.assertEqual(r.unmask("".join(row.masked + row.gap for row in segments), table), text)

    def test_placeholders_cover_every_protected_item(self):
        segments, table, _ = r.prepare(BODY, 0, len(BODY), claims=project()["claims"])
        self.assertIn("2,000 steps", table.values())
        self.assertIn("[1]", table.values())
        self.assertEqual(segments[0].claim_ids, ["c1"])
        self.assertNotIn("2,000", segments[0].masked)


    def test_reported_walking_trial_values_are_atomic_and_restore_exactly(self):
        original = "PACE-UP reported 33 minutes of pedometer-based activity [1]. PACE-UP and PACE-Lift reported 33 minutes [2]."
        (first, second), table, _ = r.prepare(original, 0, len(original))
        self.assertEqual(list(table.values()), ["PACE-UP", "33 minutes", "pedometer-based", "[1]",
                                                 "PACE-UP", "PACE-Lift", "33 minutes", "[2]"])
        self.assertTrue(set(first.tokens).isdisjoint(second.tokens))
        self.assertTrue(all(not any(char.isdigit() for char in token) for token in table))
        self.assertEqual(r.check_segment(first, first.masked, "academic", "balanced", set(table)), [])
        self.assertEqual(r.unmask(first.masked, table), first.text)
        for index, corruption in ((0, "9–10"), (1, "3 minutes")):
            token = first.tokens[index]
            failures = r.check_segment(first, first.masked.replace(token, corruption), "academic", "balanced", set(table))
            self.assertIn("protected_content_changed", {row["code"] for row in failures})
            self.assertIn("new_number", {row["code"] for row in failures})

    def test_marker_literals_and_nested_protected_spans_round_trip(self):
        original = 'The label ⟦CWKEEPABC⟧ follows the quotation “33 minutes in PACE-UP” and $x = 3$.'
        (segment,), table, _ = r.prepare(original, 0, len(original))
        self.assertTrue(set(table).isdisjoint({"⟦CWKEEPABC⟧"}))
        self.assertEqual(list(table.values()), ["⟦CWKEEPABC⟧", "“33 minutes in PACE-UP”", "$x = 3$"])
        self.assertEqual(r.unmask(segment.masked, table), original)

    def test_marker_changes_cannot_be_restored_as_a_valid_rewrite(self):
        original = "Study A reported 33 minutes [1] while Study B reported 48 minutes [2]."
        (segment,), table, _ = r.prepare(original, 0, len(original))
        study, duration, *_ = segment.tokens
        for changed in (
            segment.masked.replace(duration, ""),
            segment.masked.replace(duration, duration.lower()),
            segment.masked.replace(duration, duration[1:-1]),
            segment.masked + " " + duration,
            segment.masked + " ⟦CWKEEPZZ⟧",
            segment.masked + " ⟦CWKEEPABCD⟧",
            segment.masked.replace(study, "~").replace(duration, study).replace("~", duration),
        ):
            with self.subTest(changed=changed):
                self.assertTrue(r.check_segment(segment, changed, "academic", "balanced", set(table)))
        # Splitting the sentence keeps every item, in order, in this segment: not a marker change.
        split = segment.masked.replace(" while ", ". While ")
        self.assertFalse([row for row in r.check_segment(segment, split, "academic", "balanced", table) if row["code"].startswith("protected")])
        with self.assertRaises(ValueError):
            r.unmask(segment.masked.replace(duration, duration.lower()), table)


class SegmentCheckTests(unittest.TestCase):
    def setUp(self):
        self.segments, self.table, _ = r.prepare(BODY, 0, len(BODY), claims=project()["claims"])
        self.first, self.limit = self.segments[0], self.segments[1]
        self.tokens = set(self.table)

    def codes(self, segment, text, mode="standard", strength="balanced"):
        return {row["code"] for row in r.check_segment(segment, text, mode, strength, self.tokens)}

    def test_a_faithful_rewrite_passes(self):
        self.assertEqual(self.codes(self.first, self.first.masked.replace("Regular walking", "Routine walking")), set())

    def test_protected_items_are_compared_by_value_and_may_reorder_only_within_a_list(self):
        # A live false positive: "OpenAlex" occurs twice, the model reused one marker, and the proposal was refused
        # although the visible text kept both mentions.
        def outcome(text, edit):
            segment, table = r.prepare(text, 0, len(text))[0][0], r.prepare(text, 0, len(text))[1]
            tokens = r.PLACEHOLDER.findall(segment.masked)
            return [(row["code"], table.get(row["detail"], row["detail"]))
                    for row in r.check_segment(segment, edit(segment.masked, tokens), "academic", "balanced", table)
                    if row["code"].startswith("protected")]
        swap = lambda masked, tokens, i=0, j=1: masked.replace(tokens[i], "@").replace(tokens[j], tokens[i]).replace("@", tokens[j])
        repeated = "Metadata came from OpenAlex, Crossref and Semantic Scholar, and OpenAlex identifiers were deduplicated."
        self.assertEqual(outcome(repeated, lambda m, t: m.replace(t[-1], t[0])), [])
        self.assertEqual(outcome(repeated, lambda m, t: swap(m, t, 0, len(t) - 1)), [])
        self.assertEqual(outcome("We searched OpenAlex and Crossref in 2020.", swap), [])
        self.assertEqual(outcome(repeated, lambda m, t: m.replace(t[-1], "the")), [("protected_content_changed", "OpenAlex")])
        self.assertEqual(outcome("GPT-4 outperformed LLaMA-2 on the benchmark.", swap), [("protected_content_moved", "LLaMA-2")])
        self.assertEqual(outcome("GPT-4 and LLaMA-2 reached 80% and 60%, respectively.", swap), [("protected_content_moved", "LLaMA-2")])
        self.assertEqual(outcome("GPT-4 and LLaMA-2 reached 80% and 60%, respectively.", lambda m, t: swap(m, t, 2, 3)),
                         [("protected_content_moved", "60%")])

    def test_scholarly_databases_are_protected_consistently(self):
        kinds = {row["text"]: row["kind"] for row in r.describe(r.protected_spans(
            "Records from Crossref, OpenAlex, Semantic Scholar and PubMed were screened."))}
        self.assertEqual(kinds, {"Crossref": "source", "OpenAlex": "source", "Semantic Scholar": "source", "PubMed": "source"})

    def test_equivalent_negative_wording_is_not_a_reversed_conclusion(self):
        # Seen live with the local instruction model; both rewrites keep the negative meaning.
        for before, after in (("Factors that are not likely to be causal were included.", "Factors that are unlikely to be causal were included."),
                              ("Shear force cannot disrupt aggregates.", "Shear forces are insufficient to disrupt aggregates.")):
            segment = r.prepare(before, 0, len(before))[0][0]
            self.assertNotIn("possible_reversed_conclusion", self.codes(segment, after))
        segment = r.prepare("Shear force cannot disrupt aggregates.", 0, 38)[0][0]
        self.assertIn("possible_reversed_conclusion", self.codes(segment, "Shear force disrupts aggregates."))

    def test_rules_find_a_missing_space_after_a_full_stop(self):
        text = "Models hallucinate.Recently, retrieval helped."
        row, = [row for row in r.local_suggestions(text) if row["category"] == "punctuation"]
        self.assertEqual((row["original"], row["replacement"]), (".", ". "))

    def test_a_plural_subject_made_singular_is_a_new_error(self):
        # A live proofreading "fix": "these models frequently generate" -> "these model frequently generates".
        introduced = r.compare_writing("These models frequently generate errors.", "These model frequently generates errors.")["introduced"]
        self.assertEqual([row["category"] for row in introduced], ["agreement"])
        self.assertEqual(r.writing_issues("These model outputs are reported."), [])

    def test_an_equivalent_concessive_keeps_the_contrast(self):
        # Seen live: "MPs, though less dense than water, are ..." became "despite being less dense"; the contrast stays.
        segment = r.prepare("Microplastics, though less dense than water, settle in sediments.", 0, 66)[0][0]
        self.assertEqual(self.codes(segment, "Microplastics, despite being less dense than water, settle in sediments."), set())
        self.assertIn("limitation_removed", self.codes(segment, "Microplastics are less dense than water and settle in sediments."))

    def test_each_scientific_change_is_rejected_with_its_reason(self):
        first = self.first.masked
        cases = {
            "protected_content_changed": first.replace(self.first.tokens[0], "about two thousand steps"),
            "protected_content_invented": first + " ⟦99⟧",
            "new_number": first.replace("older adults", "45 older adults"),
            "new_citation": first.replace("older adults", "older adults [7]"),
            "possible_reversed_conclusion": first.replace("increased", "did not increase"),
            "new_unsupported_claim": first + " Walking also reduced blood pressure in every cohort.",
        }
        for code, text in cases.items():
            with self.subTest(code):
                self.assertIn(code, self.codes(self.first, text))
        limit = self.limit.masked
        self.assertIn("uncertainty_removed", self.codes(self.limit, limit.replace("may not generalise", "does not generalise")))
        self.assertIn("limitation_removed", self.codes(self.limit, "The trial included younger groups too."))

    def test_attribution_and_certainty_changes_are_rejected(self):
        segments, table, _ = r.prepare("Lee et al. suggested that sleep may improve recall.", 0, 51)
        changed = {row["code"] for row in r.check_segment(segments[0], "Park et al. showed that sleep improves recall.",
                                                          "academic", "balanced", set(table))}
        self.assertTrue({"attribution_changed", "certainty_increased", "uncertainty_removed"} <= changed)

    def test_strength_limits_and_grammar_mode_limit_rewriting(self):
        rewritten = f"Older people who walked using step counters took {self.first.tokens[0]} more each day {self.first.tokens[1]}."
        self.assertIn("grammar_rewrote_text", self.codes(self.first, rewritten, mode="grammar"))
        self.assertIn("change_exceeds_strength", self.codes(self.first, rewritten, strength="minimal"))
        self.assertNotIn("change_exceeds_strength", self.codes(self.first, rewritten, strength="extensive"))

    def test_a_sentence_with_a_finding_cannot_be_dropped(self):
        self.assertIn("finding_removed", self.codes(self.first, ""))

    def test_semantic_check_is_supporting_evidence_and_skips_without_the_local_model(self):
        failures, status = r.semantic_failures([(self.first, "Something else.")], "standard", "balanced", None)
        self.assertEqual((failures, status["status"]), ([], "unavailable"))
        embed = lambda texts: [[1.0, 0.0]] * (len(texts) // 2) + [[0.0, 1.0]] * (len(texts) // 2)
        failures, status = r.semantic_failures([(self.first, "Something else.")], "standard", "balanced", embed)
        self.assertEqual(failures[0]["code"], "meaning_changed")


class LocalProofreadingTests(unittest.TestCase):
    def test_rules_find_errors_and_label_style_suggestions(self):
        text = "The the model ran ,and a error appeared. " + "word " * 45 + "end."
        rows = r.local_suggestions(text)
        kinds = {(row["category"], row["severity"]) for row in rows}
        self.assertIn(("repetition", "error"), kinds)
        self.assertIn(("grammar", "error"), kinds)  # a error -> an error
        self.assertIn(("punctuation", "error"), kinds)
        self.assertIn(("length", "suggestion"), kinds)
        self.assertEqual(next(row for row in rows if row["category"] == "grammar")["replacement"], "an")

    def test_protected_content_is_never_flagged(self):
        self.assertEqual(r.local_suggestions("We used GPT-4 [1] [1] here."), [])

    def test_inconsistent_terminology_is_a_suggestion(self):
        rows = r.local_suggestions("The data set was large. Each dataset was cleaned.")
        self.assertEqual([row["category"] for row in rows], ["terminology"])


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.sections = project()["sections"]

    def refine(self, **values):
        return RefineRequest(**values).model_dump()

    def test_whole_manuscript_runs_one_bounded_stage_per_section_and_skips_references(self):
        stages = plan(self.refine(scope="manuscript"), self.sections, None)
        self.assertEqual([row["section"] for row in stages], ["intro", "disc"])
        self.assertTrue(all(row["estimated_batches"] == 2 for row in stages))  # one rewrite call and a possible check

    def test_sentence_and_paragraph_selections_are_validated(self):
        stage, = plan(self.refine(scope="sentence", start=0, end=len(FINDING)), self.sections, "intro")
        self.assertEqual((stage["start"], stage["end"]), (0, len(FINDING)))
        with self.assertRaises(WritingProviderError):
            plan(self.refine(scope="paragraph", start=5, end=5000), self.sections, "intro")

    def test_synonyms_need_a_short_target_inside_the_selection(self):
        with self.assertRaises(WritingProviderError):
            plan(self.refine(operation="synonyms", scope="sentence", start=0, end=20, target_start=30, target_end=35),
                 self.sections, "intro")

    def test_identical_requests_reuse_one_run_and_an_explicit_retry_does_not(self):
        record = {"version": 3, "project": project()}

        def job(**values):
            body = StartRun(version=3, task="refine_text", section_id="intro", refine=RefineRequest(**values))
            return new_job("owner", "project", record, body, {})
        self.assertEqual(job(mode="academic")["_id"], job(mode="academic")["_id"])
        self.assertNotEqual(job(mode="academic")["_id"], job(mode="formal")["_id"])
        self.assertNotEqual(job(mode="academic")["_id"], job(mode="academic", attempt=1)["_id"])


class RefineRunTests(unittest.TestCase):
    def setUp(self):
        self.harness = Harness(project())
        self.before = deepcopy(self.harness.saved)

    def run_refine(self, reply, **values):
        refine = RefineRequest(**{"scope": "section", **values}).model_dump()
        stages = plan(refine, self.harness.saved["project"]["sections"], "intro" if refine["scope"] != "manuscript" else None)
        results = []
        for stage in stages:
            job = self.harness.job([stage])
            job["request"].update(task="refine_text", refine=refine)
            with patch("app.services.orchestra_runs.dispatch", reply):
                finished = self.harness.run(job)
            self.assertEqual(finished.kwargs.get("final_status") or finished.args[2], "awaiting_review")
            results.append(finished.args[1])
        self.assertEqual(self.harness.saved, self.before)  # a proposal never saves manuscript text
        return results

    def test_every_writing_mode_produces_a_checked_proposal_with_its_own_instructions(self):
        for mode in r.MODES.keys() - {"grammar"}:
            with self.subTest(mode):
                # Shorten must shorten and Expand must add explanation; the others reword.
                # Shorten removes redundancy; dropping "in older adults" would remove the population (a refused change).
                change = {"shorten": lambda text: text.replace("Regular walking", "Routine walking").replace("daily step counts", "step counts"),
                          "expand": lambda text: text.replace("Regular walking", "Routine walking").replace(
                              "older adults", "older adults living independently")}.get(
                    mode, lambda text: text.replace("Regular walking", "Routine walking"))
                reply = polish_reply(change=change)
                artifact, = self.run_refine(reply, mode=mode, strength="light",
                                            instructions="Prefer British spelling." if mode == "custom" else "")
                data = artifact["data"]
                self.assertEqual(data["status"], "proposed", data.get("failures"))
                brief = next(call.args[4]["brief"] for call in reply.await_args_list if call.args[3] == "polish")
                self.assertIn(r.MODES[mode][1], brief)
                self.assertIn("Routine walking", data["refined"])
                self.assertIn("2,000 steps", data["refined"])

    def test_grammar_only_checks_the_selected_range_without_inference(self):
        reply = AsyncMock()
        end = BODY.index("The the") + len("The the")
        start = end - len("The the")
        artifact, = self.run_refine(reply, mode="grammar", scope="sentence", start=start, end=end)
        reply.assert_not_awaited()
        self.assertEqual(artifact["data"]["refined"], "The")
        self.assertEqual(artifact["data"]["start"], start)
        self.assertEqual(artifact["usage"]["dispatch_count"], 0)

    def test_another_version_is_a_new_request_and_a_spelling_fix_is_reported_as_minor(self):
        # Production: Academic mode returned the text with only "comapring" -> "comparing", and Another version returned
        # the same cached proposal ("reused, no new call") because the attempt never reached the model request.
        first, again = polish_reply(change=lambda text: text), polish_reply(change=lambda text: text)
        self.run_refine(first, mode="academic")
        self.run_refine(again, mode="academic", attempt=1)
        payloads = [call.args[4] for call in first.await_args_list + again.await_args_list if call.args[3] == "polish"]
        self.assertNotIn("variant", payloads[0])
        self.assertEqual(payloads[-1]["variant"], 1)
        words = ("Large language models differ widely in cost and accuracy across tasks. " * 12).strip()
        self.assertEqual(r.change_level(words, words)["level"], "none")
        self.assertEqual(r.change_level("A study comapring models. " + words, "A study comparing models. " + words)["level"], "minor")
        self.assertEqual(r.change_level("Models differ in cost.", "The cost of these models varies considerably.")["level"], "rewrite")
        artifact, = self.run_refine(polish_reply(), mode="academic")
        self.assertEqual(artifact["data"]["change"]["level"], "minor")
        self.assertEqual(artifact["data"]["attempt"], 0)

    def test_a_changed_refine_prompt_never_reuses_a_cached_reply(self):
        from app.services import orchestra_agents
        from app.services.orchestra_runs import _dispatch
        keys = []

        class Cache:
            async def fetch(self, key):
                keys.append(key)
                return {"segments": []}
        agents = SimpleNamespace(transport=SimpleNamespace(budget_version="v"), model=lambda role: "qwen", cache=Cache())
        job = {"_id": "run", "owner": "o", "project": "p", "source_versions": {}, "request": {"task": "refine_text"}}
        asyncio.run(_dispatch(None, job, agents, "polish", {"segments": []}))
        with patch.dict(orchestra_agents.REFINE_PROMPTS, {"polish": "A different instruction."}):
            asyncio.run(_dispatch(None, job, agents, "polish", {"segments": []}))
        asyncio.run(_dispatch(None, job, agents, "polish", {"segments": [], "variant": 1}))
        self.assertEqual(len(set(keys)), 3)

    def test_grammar_only_corrects_a_paragraph_with_long_passive_sentences_without_failing(self):
        # Notes without a correction (sentence length, passive voice) once broke the whole run.
        body = ("This study examine different LLMs. The cost of inference was measured and the latency was recorded and the "
                "throughput was reported for every model that was evaluated in the experiments across four providers and three tasks.")
        self.harness.saved["project"]["sections"][0]["body"] = body
        self.before = deepcopy(self.harness.saved)
        reply = AsyncMock()
        artifact, = self.run_refine(reply, mode="grammar", scope="paragraph", start=0, end=len(body))
        reply.assert_not_awaited()
        self.assertEqual(artifact["data"]["status"], "proposed")
        self.assertTrue(artifact["data"]["refined"].startswith("This study examines different LLMs. The cost of inference was measured"))

    def test_writing_errors_introduced_by_a_rewrite_reject_it_and_existing_errors_are_reported(self):
        reply = polish_reply(change=lambda text: text.replace("increased", "increased a").replace("Regular", "a Regular")
                             .replace("in older adults", "in a older adults"))
        data = self.run_refine(reply, mode="academic")[0]["data"]
        self.assertEqual(data["status"], "failed")
        failure = next(row for row in data["failures"] if row["code"] == "writing_error_introduced" and "a older" in row["detail"])
        self.assertEqual(failure["segment"], "s1")
        # A faithful rewrite that leaves "The the" in place passes the science checks but reports the remaining error.
        data = self.run_refine(polish_reply(), mode="academic")[0]["data"]
        self.assertEqual(data["status"], "proposed")
        writing = data["checks"]["writing"]
        self.assertEqual(writing["status"], "issues_remain")
        self.assertEqual(writing["remaining"][0]["excerpt"], "The the")
        self.assertIn("cannot reliably judge", writing["limitations"])

    def test_a_rewrite_that_ignores_its_mode_is_rejected(self):
        data = self.run_refine(polish_reply(change=lambda text: text.replace("older adults", "older adults in the community")),
                               mode="shorten")[0]["data"]
        self.assertEqual([row["code"] for row in data["failures"]], ["mode_not_followed"])
        data = self.run_refine(polish_reply(change=lambda text: text.replace("increased", "really increased")),
                               mode="formal")[0]["data"]
        self.assertIn("mode_not_followed", {row["code"] for row in data["failures"]})

    def test_failure_details_name_the_exact_change(self):
        data = self.run_refine(polish_reply(change=lambda text: text.replace("may not", "do not")), mode="academic")[0]["data"]
        failure = next(row for row in data["failures"] if row["code"] == "uncertainty_removed")
        self.assertEqual(failure["detail"], "may")
        segment = next(row for row in data["segments"] if row["id"] == failure["segment"])
        self.assertIn("may not generalise", segment["before"])
        self.assertIn("do not generalise", segment["after"])
        data = self.run_refine(polish_reply(change=lambda text: r.PLACEHOLDER.sub("two thousand steps", text, count=1)), mode="academic")[0]["data"]
        self.assertEqual(next(row for row in data["failures"] if row["code"] == "protected_content_changed")["detail"], "2,000 steps")

    def test_a_missing_or_hanging_meaning_check_never_blocks_the_run(self):
        import tempfile, time
        from pathlib import Path
        from app.services.originality_service import _embedder, embedding_ready
        # Not installed: no download is started and the check is reported as unavailable at once.
        with tempfile.TemporaryDirectory() as folder:
            embeddings = SimpleNamespace(model=SimpleNamespace(DOWNLOAD_PATH=Path(folder) / "all-MiniLM-L6-v2"), embed=lambda texts: 1 / 0)
            self.assertFalse(embedding_ready(embeddings))
            self.assertIsNone(_embedder(SimpleNamespace(embeddings=embeddings)))
            (Path(folder) / "all-MiniLM-L6-v2" / "onnx").mkdir(parents=True)
            for name in ("model.onnx", "tokenizer.json"):
                (Path(folder) / "all-MiniLM-L6-v2" / "onnx" / name).write_text("x")
            self.assertTrue(embedding_ready(embeddings))  # recovers as soon as the files are there
        # Hanging: the run finishes with the check marked as timed out; the proposal still needs the author's approval.
        def slow(*args):
            time.sleep(2)
            return [], {"status": "checked"}
        with patch("app.services.refine_runs.semantic_failures", slow), patch("app.services.refine_runs.SEMANTIC_TIMEOUT_SECONDS", .2):
            began = time.monotonic()
            data = self.run_refine(polish_reply(), mode="academic", strength="light")[0]["data"]
        self.assertLess(time.monotonic() - began, 1.8)
        self.assertEqual(data["status"], "proposed")
        self.assertEqual(data["checks"]["semantic"]["status"], "timeout")

    def test_splitting_a_long_sentence_keeps_its_protected_items_and_is_allowed(self):
        # Live: Simplify was refused because a split sentence was treated as "protected items moved".
        text = "Regular walking with a pedometer increased daily step counts by 2,000 steps in older adults [1], which was clinically relevant."
        segment, table = r.prepare(text, 0, len(text))[0][0], r.prepare(text, 0, len(text))[1]
        count, citation = r.PLACEHOLDER.findall(segment.masked)
        split = f"Walking with a pedometer increased daily steps by {count} in older adults {citation}. This was clinically relevant."
        codes = [row["code"] for row in r.check_segment(segment, split, "simplify", "balanced", table)]
        self.assertFalse([code for code in codes if code.startswith("protected")], codes)
        moved = f"Walking with a pedometer increased daily steps in older adults {citation}. This was clinically relevant, by {count}."
        self.assertIn("protected_content_moved", [row["code"] for row in r.check_segment(segment, moved, "simplify", "balanced", table)])

    def test_a_sentence_that_fails_is_held_back_and_the_safe_ones_are_offered(self):
        def change(text):
            return text.replace("may not", "do not").replace("Regular walking", "Routine walking")
        data = self.run_refine(polish_reply(change=change), mode="academic", strength="light")[0]["data"]
        self.assertEqual(data["status"], "proposed")
        self.assertTrue(data["partial"])
        self.assertIn("Routine walking", data["refined"])
        self.assertIn("may not generalise", data["refined"])  # the held-back sentence keeps the author's wording
        held, = data["held_back"]
        self.assertIn("uncertainty_removed", held["codes"])
        self.assertIn("do not generalise", held["after"])
        self.assertFalse(next(row for row in data["segments"] if row["id"] == held["segment"])["changed"])

    def test_a_broken_marker_in_one_sentence_holds_it_back_without_failing_the_run(self):
        # Live with qwen3:4b-instruct: a reply with a truncated marker made the whole run fail (stage_unavailable).
        def change(text):
            if r.PLACEHOLDER.search(text):
                return r.PLACEHOLDER.sub(lambda match: match.group()[:-1], text, count=1)
            return text.replace("younger groups", "younger populations")
        data = self.run_refine(polish_reply(change=change), mode="academic", strength="light")[0]["data"]
        self.assertEqual(data["status"], "proposed")
        self.assertTrue(data["partial"])
        self.assertIn("younger populations", data["refined"])
        self.assertIn("2,000 steps", data["refined"])
        held = next(row for row in data["held_back"] if any(code.startswith("protected") for code in row["codes"]))
        self.assertEqual(held["after"], "")

    def test_an_unsupported_rewrite_shows_its_source_evidence(self):
        data = self.run_refine(polish_reply(verify="unsupported"), mode="academic", strength="substantial")[0]["data"]
        failure = data["failures"][0]
        self.assertEqual((failure["segment"], failure["evidence"]["quote"], failure["evidence"]["locator"]), ("s1", PASSAGE, "5"))

    def test_strength_changes_the_instructions(self):
        briefs = {}
        for strength in r.STRENGTHS:
            reply = polish_reply()
            self.run_refine(reply, mode="standard", strength=strength)
            briefs[strength] = next(call.args[4]["brief"] for call in reply.await_args_list if call.args[3] == "polish")
        self.assertEqual(len(set(briefs.values())), 5)
        self.assertIn("as few words as possible", briefs["minimal"])

    def test_material_rewrites_verify_changed_statements_and_offline_grammar_uses_no_model(self):
        reply = polish_reply()
        artifact, = self.run_refine(reply, mode="academic", strength="balanced")
        self.assertEqual([call.args[3] for call in reply.await_args_list], ["polish", "verify"])
        self.assertEqual(artifact["data"]["claims"][0]["status"], "Supported")
        self.assertEqual(artifact["usage"]["dispatch_count"], 2)
        reply = polish_reply()
        artifact, = self.run_refine(reply, mode="grammar", strength="light")
        reply.assert_not_awaited()
        self.assertEqual(artifact["data"]["checks"]["verification"]["status"], "not_needed")

    def test_an_unsupported_rewrite_fails_with_a_reason(self):
        artifact, = self.run_refine(polish_reply(verify="unsupported"), mode="academic", strength="substantial")
        data = artifact["data"]
        self.assertEqual(data["status"], "failed")
        self.assertEqual(data["failures"][0]["code"], "claim_not_supported")
        self.assertTrue(data["failures"][0]["message"])

    def test_changed_protected_content_is_rejected(self):
        reply = polish_reply(change=lambda text: r.PLACEHOLDER.sub("two thousand steps", text, count=1))
        data = self.run_refine(reply, mode="academic")[0]["data"]
        self.assertEqual(data["status"], "failed")
        self.assertIn("protected_content_changed", {row["code"] for row in data["failures"]})
        self.assertEqual([call.args[3] for call in reply.await_args_list], ["polish"])  # no verification after a failure

    def test_whole_manuscript_refines_each_section_separately(self):
        artifacts = self.run_refine(polish_reply(), scope="manuscript", mode="formal")
        self.assertEqual([row["data"]["section_id"] for row in artifacts], ["intro", "disc"])

    def test_a_provider_failure_propagates_to_the_run(self):
        refine = RefineRequest(scope="section").model_dump()
        stage, = plan(refine, self.harness.saved["project"]["sections"], "intro")
        job = self.harness.job([stage])
        job["request"].update(task="refine_text", refine=refine)
        failing = AsyncMock(side_effect=WritingProviderError("provider_busy"))
        with patch("app.services.orchestra_runs.dispatch", failing), self.assertRaises(WritingProviderError):
            asyncio.run(refine_step(SimpleNamespace(state=self.harness.state), job, stage, deepcopy(self.harness.saved),
                                    SimpleNamespace(transport=None, usage={}, cache_write=None, cache=None), None))

    def test_a_changed_section_is_not_refined(self):
        refine = RefineRequest(scope="section").model_dump()
        stage, = plan(refine, self.harness.saved["project"]["sections"], "intro")
        self.harness.saved["project"]["sections"][0]["body"] = BODY.replace("small", "brief")
        job = self.harness.job([stage])
        job["request"].update(task="refine_text", refine=refine)
        reply = polish_reply()
        with patch("app.services.orchestra_runs.dispatch", reply):
            data = self.harness.run(job).args[1]["data"]
        self.assertEqual(data["failures"][0]["code"], "scope_changed")
        reply.assert_not_awaited()

    def test_proofreading_keeps_valid_model_suggestions_and_adds_rule_findings(self):
        async def reply(store, job, agents, role, payload):
            agents.usage = {"dispatch_count": 1}
            return {"suggestions": [
                {"segment_id": "s2", "original": "generalise", "replacement": "generalize", "category": "spelling",
                 "severity": "suggestion", "explanation": "American spelling."},
                {"segment_id": "s1", "original": r.PLACEHOLDER.search(payload["segments"][0]["text"]).group(), "replacement": "2000", "category": "grammar", "severity": "error",
                 "explanation": "Touches protected content."}]}
        data = self.run_refine(AsyncMock(side_effect=reply), operation="proofread")[0]["data"]
        self.assertEqual(data["dropped_suggestions"], 1)
        rows = {(row["origin"], row["category"]) for row in data["suggestions"]}
        self.assertEqual(rows, {("model", "spelling"), ("rule", "repetition")})
        spelling = next(row for row in data["suggestions"] if row["category"] == "spelling")
        self.assertEqual(BODY[spelling["start"]:spelling["end"]], "generalise")

    def test_a_model_correction_that_worsens_or_changes_the_sentence_is_dropped(self):
        async def reply(store, job, agents, role, payload):
            agents.usage = {"dispatch_count": 1}
            return {"suggestions": [
                {"segment_id": "s2", "original": "may not", "replacement": "will not", "category": "grammar",
                 "severity": "error", "explanation": "Removes the qualifier."},
                {"segment_id": "s2", "original": "the trial", "replacement": "the the trial", "category": "grammar",
                 "severity": "error", "explanation": "Introduces a repeated word."},
                {"segment_id": "s2", "original": "generalise", "replacement": "generalize", "category": "spelling",
                 "severity": "error", "explanation": "Spelling."},
                # Live: a wrong change whose explanation ignored the format.
                {"segment_id": "s2", "original": "younger groups", "replacement": "younger group", "category": "grammar",
                 "severity": "error", "explanation": "Original: 'younger groups'. Replacement: 'younger group'. Severity: High"}]}
        data = self.run_refine(AsyncMock(side_effect=reply), operation="proofread")[0]["data"]
        self.assertEqual(data["dropped_suggestions"], 3)
        self.assertEqual([row["replacement"] for row in data["suggestions"] if row["origin"] == "model"], ["generalize"])

    def test_proofreading_is_planned_in_small_batches(self):
        long = " ".join([LIMIT] * 30)
        sections = [{"id": "intro", "title": "Introduction", "body": long}]
        stage, = plan(RefineRequest(operation="proofread", scope="section").model_dump(), sections, "intro")
        self.assertEqual(stage["estimated_batches"], -(-len(long) // r.PROOFREAD_CHARACTERS))
        segments = r.prepare(long, 0, len(long))[0]
        self.assertTrue(all(sum(len(row.masked) for row in group) <= r.PROOFREAD_CHARACTERS + 100
                            for group in r.batches(segments, r.PROOFREAD_CHARACTERS)))

    def test_synonyms_refuse_protected_terms_without_a_model_call(self):
        reply = AsyncMock()
        start = BODY.index("2,000")
        data = self.run_refine(reply, operation="synonyms", scope="sentence", start=0, end=len(FINDING),
                               target_start=start, target_end=start + 5)[0]["data"]
        self.assertEqual((data["status"], data["failures"][0]["code"]), ("failed", "protected_term"))
        reply.assert_not_awaited()

    def test_synonyms_are_filtered(self):
        async def reply(store, job, agents, role, payload):
            agents.usage = {"dispatch_count": 1}
            self.assertEqual(payload["target"], "Regular")
            return {"alternatives": [{"text": "routine", "note": ""}, {"text": "regular", "note": ""},
                                     {"text": "3 times", "note": ""}, {"text": "habitually", "note": ""},
                                     {"text": "Habitual", "note": "steady"}]}
        data = self.run_refine(AsyncMock(side_effect=reply), operation="synonyms", scope="sentence", start=0,
                               end=len(FINDING), target_start=0, target_end=7)[0]["data"]
        # Same word, numbers and a different word form (an adverb for an adjective) are dropped; case follows the target.
        self.assertEqual([row["text"] for row in data["alternatives"]], ["Routine", "Habitual"])
        self.assertTrue(data["alternatives"][0]["preview"].startswith("Routine walking with a pedometer"))

    def test_a_synonym_that_breaks_the_sentence_is_dropped(self):
        async def reply(store, job, agents, role, payload):
            agents.usage = {"dispatch_count": 1}
            return {"alternatives": [{"text": "everyday", "note": ""}, {"text": "routine", "note": ""}]}
        sentence = "It was a regular walk."
        self.harness.saved["project"]["sections"][1]["body"] = f"Walking is common. {sentence}"
        refine = RefineRequest(operation="synonyms", scope="sentence", start=19, end=19 + len(sentence),
                               target_start=28, target_end=35).model_dump()
        stage, = plan(refine, self.harness.saved["project"]["sections"], "disc")
        job = self.harness.job([stage])
        job["request"].update(task="refine_text", refine=refine)
        with patch("app.services.orchestra_runs.dispatch", AsyncMock(side_effect=reply)):
            data = self.harness.run(job).args[1]["data"]
        self.assertEqual(data["target"], "regular")
        self.assertEqual([row["text"] for row in data["alternatives"]], ["routine"])  # "a everyday" is not grammatical

    def test_summaries_keep_protected_values_and_reject_new_numbers(self):
        async def good(store, job, agents, role, payload):
            agents.usage = {"dispatch_count": 1}
            count, citation = r.PLACEHOLDER.findall(payload["passage"])[:2]
            return {"paragraph": "", "points": [f"Pedometer walking added {count} {citation}.", "The small trial may not generalise."]}
        data = self.run_refine(AsyncMock(side_effect=good), operation="summarize")[0]["data"]
        self.assertEqual(data["points"][0], "Pedometer walking added 2,000 steps [1].")

        async def bad(store, job, agents, role, payload):
            agents.usage = {"dispatch_count": 1}
            return {"paragraph": "Walking added 3,500 steps.", "points": []}
        data = self.run_refine(AsyncMock(side_effect=bad), operation="summarize", summary_style="paragraph")[0]["data"]
        self.assertEqual(data["failures"][0]["code"], "new_number")
        self.assertEqual(data["failures"][0]["detail"], "3,500")  # the refusal names the number the model added

        async def numbered(store, job, agents, role, payload):
            agents.usage = {"dispatch_count": 1}
            count, citation = r.PLACEHOLDER.findall(payload["passage"])[:2]
            return {"paragraph": "", "points": [f"1. Pedometer walking added {count} {citation}.", "2) The small trial may not generalise."]}
        data = self.run_refine(AsyncMock(side_effect=numbered), operation="summarize", attempt=1)[0]["data"]
        self.assertEqual(data["status"], "proposed", data.get("failures"))  # list markers are layout, not values
        self.assertEqual(data["points"][1], "The small trial may not generalise.")


    def test_summaries_get_one_passage_a_word_budget_and_a_point_limit(self):
        body = " ".join([FINDING, LIMIT] * 4)
        self.harness.saved["project"]["sections"][0]["body"] = body
        self.before = deepcopy(self.harness.saved)

        async def many(store, job, agents, role, payload):
            agents.usage = {"dispatch_count": 1}
            many.payload = payload
            return {"paragraph": "", "points": ["Walking helped.", "Trials were small.", "More work is needed.", "Extra.", "Extra two.", "Extra three."]}
        data = self.run_refine(AsyncMock(side_effect=many), operation="summarize", summary_style="key_findings")[0]["data"]
        self.assertNotIn("segments", many.payload)
        self.assertEqual(many.payload["style"], "key_findings")
        self.assertLess(many.payload["max_words"], len(body.split()) / 2)
        self.assertEqual(len(data["points"]), many.payload["max_points"])
        self.assertLessEqual(many.payload["max_points"], 5)

    def test_a_summary_may_write_out_a_value_from_the_passage_but_not_a_new_one(self):
        # Live: "1.0" was written out instead of copied as a marker and every summary of the passage was refused.
        async def literal(store, job, agents, role, payload):
            agents.usage = {"dispatch_count": 1}
            return {"paragraph": "", "points": ["Walking added 2,000 steps in older adults.", "The trial was small."]}
        data = self.run_refine(AsyncMock(side_effect=literal), operation="summarize")[0]["data"]
        self.assertEqual(data["status"], "proposed", data.get("failures"))

        async def invented(store, job, agents, role, payload):
            agents.usage = {"dispatch_count": 1}
            return {"paragraph": "", "points": ["Walking added 3,000 steps in older adults."]}
        data = self.run_refine(AsyncMock(side_effect=invented), operation="summarize")[0]["data"]
        self.assertEqual((data["failures"][0]["code"], data["failures"][0]["detail"]), ("new_number", "3,000"))

    def test_a_summary_that_repeats_the_passage_is_refused(self):
        # Live: every sentence came back as a "key point".
        body = " ".join([FINDING, LIMIT, "Adherence was high in both groups and most participants completed the twelve-week programme.",
                         "Future trials should follow participants for longer and include younger adults with chronic conditions."])
        self.harness.saved["project"]["sections"][0]["body"] = body
        self.before = deepcopy(self.harness.saved)

        async def echo(store, job, agents, role, payload):
            agents.usage = {"dispatch_count": 1}
            return {"paragraph": payload["passage"], "points": []}
        data = self.run_refine(AsyncMock(side_effect=echo), operation="summarize", summary_style="paragraph")[0]["data"]
        self.assertEqual(data["status"], "failed")
        self.assertEqual(data["failures"][-1]["code"], "summary_not_shorter")


class LocalModelSchemaTests(unittest.TestCase):
    """The local model's grammar carries no string lengths: prose is shortened, structure is still enforced."""

    def test_a_long_synonym_note_is_shortened_and_an_empty_alternative_is_allowed(self):
        from app.services.orchestra_agents import SynonymResult
        result = SynonymResult.model_validate_json(
            '{"alternatives": [{"text": "flawed", "note": "' + "x" * 300 + '"}, {"text": "", "note": ""}]}').model_dump()
        self.assertEqual(len(result["alternatives"][0]["note"]), 120)
        self.assertEqual(result["alternatives"][1]["text"], "")

    def test_proofreading_is_bounded_to_six_rows_and_explanations_are_shortened(self):
        from pydantic import ValidationError
        from app.services.orchestra_agents import ProofreadResult
        row = {"segment_id": "s1", "original": "data shows", "replacement": "data show", "category": "agreement",
               "severity": "error", "explanation": "y" * 400}
        self.assertEqual(len(ProofreadResult.model_validate({"suggestions": [row]}).suggestions[0].explanation), 240)
        with self.assertRaises(ValidationError):
            ProofreadResult.model_validate({"suggestions": [row] * 7})


class ApplyEndpointTests(unittest.TestCase):
    def setUp(self):
        from app.routers.refine import router
        self.app = FastAPI()
        self.app.include_router(router)
        self.project_id = str(uuid4())
        self.record = {"version": 2, "project": project()}
        self.runs = {}
        self.reports = [{"_id": "old", "owner": "owner", "project": self.project_id}]

        async def find(owner, key):
            return deepcopy(self.record) if owner == "owner" and key == self.project_id else None

        async def save(owner, key, version, value):
            if version != self.record["version"]:
                from app.repositories.studio import ProjectConflict
                raise ProjectConflict()
            self.record = {"version": version + 1, "project": deepcopy(value)}
            return version + 1

        async def find_run(owner, project, run):
            row = self.runs.get(run)
            return row if row and owner == row["owner"] else None

        self.reviewed = AsyncMock(return_value=True)
        self.app.state.studio_repository = SimpleNamespace(find=find, save=save)
        self.app.state.orchestra_runs = SimpleNamespace(find=find_run, review=self.reviewed)
        self.app.state.user_repository = SimpleNamespace(find_by_id=AsyncMock(return_value=None))
        self.app.state.originality_reports = SimpleNamespace(latest=AsyncMock(side_effect=lambda owner, project: self.reports[-1]))
        self.as_user("owner")

    def as_user(self, user):
        self.app.dependency_overrides[get_current_user] = lambda: UserResponse(id=user, email=f"{user}@example.org", role="user")

    def proposal_run(self, refined, claims=None, status="awaiting_review"):
        self.runs["run1"] = {"_id": "run1", "owner": "owner", "project": self.project_id, "project_version": 2,
                             "status": status, "request": {"task": "refine_text", "refine": RefineRequest(mode="academic").model_dump()},
                             "artifacts": [{"role": "polish", "data": {"status": "proposed", "section_id": "intro",
                                                                       "refined": refined, "claims": claims or []}}]}

    def apply(self, text, start=0, end=None, source="proposal", run_id="run1", version=2, **extra):
        end = len(BODY) if end is None else end
        body = {"version": version, "run_id": run_id, "source": source,
                "changes": [{"section_id": "intro", "start": start, "end": end, "original": BODY[start:end], "text": text}], **extra}
        with TestClient(self.app) as client:
            return client.post(f"/api/v1/studio/projects/{self.project_id}/refine/apply", json=body)

    def test_an_approved_proposal_is_saved_with_history_and_verified_statements(self):
        refined_finding = FINDING.replace("Regular walking", "Routine walking")
        new = BODY.replace("Regular walking", "Routine walking")
        self.proposal_run(new, [{"id": "c1", "before": FINDING, "after": refined_finding, "status": "Supported"}])
        response = self.apply(new)
        self.assertEqual(response.status_code, 200, response.text)
        saved = self.record["project"]
        self.assertEqual(saved["sections"][0]["body"], new)
        self.assertEqual(saved["sections"][1]["body"], "Walking programmes were well accepted.")  # unrelated text kept
        self.assertEqual(saved["sectionHistory"]["intro"][-1]["body"], BODY)
        claim = saved["claims"][0]
        self.assertEqual((claim["text"], claim["status"], claim["sourceId"]), (refined_finding, "Supported", "src"))
        entry = saved["refinements"][-1]
        self.assertEqual((entry["mode"], entry["source"], entry["status"]), ("academic", "proposal", "applied"))
        self.assertNotIn(BODY, str(entry))  # the audit keeps hashes and counts, not manuscript text
        self.assertTrue(response.json()["originality_outdated"])
        self.reviewed.assert_awaited_once()

    def test_a_selected_sentence_changes_only_that_sentence(self):
        self.proposal_run("")
        new = FINDING.replace("increased", "raised")
        response = self.apply(new, 0, len(FINDING), source="partial")
        self.assertEqual(response.status_code, 200, response.text)
        body = self.record["project"]["sections"][0]["body"]
        self.assertEqual(body, BODY.replace("increased", "raised", 1))
        self.assertEqual(self.record["project"]["claims"][0]["status"], "Not checked")  # reworded, not yet re-verified

    def test_stale_text_and_newer_versions_are_refused(self):
        self.proposal_run(BODY)
        self.record["project"]["sections"][0]["body"] = BODY.replace("older adults", "older people")
        self.assertEqual(self.apply(BODY.replace("Regular", "Routine")).status_code, 409)
        self.assertEqual(self.apply(BODY, version=1).status_code, 409)
        self.assertEqual(self.record["version"], 2)

    def test_a_suggestion_still_applies_after_another_section_was_saved(self):
        self.proposal_run(BODY.replace("Regular", "Routine"))
        self.record = {"version": 3, "project": {**self.record["project"], "sections": [
            self.record["project"]["sections"][0], {"id": "disc", "title": "Discussion", "body": "Edited elsewhere."},
            self.record["project"]["sections"][2]]}}
        response = self.apply(BODY.replace("Regular", "Routine"), version=3)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.record["project"]["sections"][1]["body"], "Edited elsewhere.")

    def test_a_change_outside_the_suggestion_is_refused(self):
        self.proposal_run(BODY)
        body = {"version": 2, "run_id": "run1", "source": "proposal", "changes": [
            {"section_id": "disc", "start": 0, "end": 7, "original": "Walking", "text": "Strolling"}]}
        with TestClient(self.app) as client:
            response = client.post(f"/api/v1/studio/projects/{self.project_id}/refine/apply", json=body)
        self.assertEqual(response.status_code, 422)

    def test_an_edited_candidate_is_checked_again_without_a_model(self):
        with TestClient(self.app) as client:
            result = client.post(f"/api/v1/studio/projects/{self.project_id}/refine/check", json={
                "original": FINDING, "text": FINDING.replace("2,000 steps", "many steps").replace("in older", "in a older"),
                "mode": "shorten"}).json()
        self.assertEqual(result["missing_protected"], ["2,000 steps"])
        self.assertEqual(result["writing"]["introduced"][0]["excerpt"], "a older")
        self.assertEqual(result["mode"]["status"], "failed")

    def test_protected_content_changes_are_refused_unless_the_author_confirms_a_manual_edit(self):
        self.proposal_run(BODY)
        changed = BODY.replace("2,000 steps", "two thousand steps")
        response = self.apply(changed)
        self.assertEqual(response.status_code, 422)
        self.assertIn("2,000 steps", response.json()["detail"]["problems"][0]["missing_protected"])
        self.assertEqual(self.apply(changed, source="manual", run_id=None).status_code, 422)
        confirmed = self.apply(changed, source="manual", run_id=None, confirm_protected_changes=True)
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        self.assertEqual(self.record["project"]["refinements"][-1]["checks"]["server_protected"], "confirmed_by_author")

    def test_a_proposal_cannot_add_numbers(self):
        self.proposal_run(BODY)
        self.assertEqual(self.apply(BODY.replace("older adults", "75 older adults")).status_code, 422)

    def test_other_accounts_cannot_apply_or_restore(self):
        self.proposal_run(BODY)
        self.as_user("intruder")
        self.assertEqual(self.apply(BODY).status_code, 404)
        with TestClient(self.app) as client:
            self.assertEqual(client.post(f"/api/v1/studio/projects/{self.project_id}/refine/restore",
                                         json={"version": 2, "section_id": "intro"}).status_code, 404)

    def test_unauthenticated_requests_are_refused(self):
        self.app.dependency_overrides.clear()
        with TestClient(self.app) as client:
            self.assertEqual(client.post(f"/api/v1/studio/projects/{self.project_id}/refine/analyze",
                                         json={"text": "x"}).status_code, 401)

    def test_undo_restores_the_previous_version(self):
        self.proposal_run(BODY)
        new = BODY.replace("Regular walking", "Routine walking")
        self.assertEqual(self.apply(new).status_code, 200)
        with TestClient(self.app) as client:
            response = client.post(f"/api/v1/studio/projects/{self.project_id}/refine/restore",
                                   json={"version": 3, "section_id": "intro"})
        self.assertEqual(response.status_code, 200, response.text)
        saved = self.record["project"]
        self.assertEqual(saved["sections"][0]["body"], BODY)
        self.assertEqual(saved["claims"][0]["text"], FINDING)
        self.assertEqual([row["status"] for row in saved["refinements"]], ["applied", "restored"])

    def test_a_decided_suggestion_cannot_be_applied_again(self):
        self.proposal_run(BODY, status="completed")
        self.assertEqual(self.apply(BODY.replace("Regular", "Routine")).status_code, 409)

    def test_analysis_is_deterministic(self):
        with TestClient(self.app) as client:
            result = client.post(f"/api/v1/studio/projects/{self.project_id}/refine/analyze",
                                 json={"text": BODY, "frozen": ["pedometer"]}).json()
        self.assertIn({"text": "pedometer", "kind": "frozen", "reason": r.REASONS["frozen"]}, result["protected"])
        self.assertEqual(result["suggestions"][0]["category"], "repetition")


if __name__ == "__main__":
    unittest.main()



class RefineModelTests(unittest.TestCase):
    setUp = RefineRunTests.setUp
    run_refine = RefineRunTests.run_refine

    def test_refinement_uses_its_own_model_when_one_is_configured(self):
        seen = []

        async def reply(store, job, agents, role, payload):
            seen.append(getattr(agents.transport, "model", None))
            agents.usage = {"dispatch_count": 1}
            return {"segments": [{"id": row["id"], "text": row["text"]} for row in payload["segments"]]}
        self.harness.state.orchestra_transport = SimpleNamespace(model="studio-model", name="Ollama")
        self.harness.state.refine_transport = SimpleNamespace(model="refine-model", name="Ollama")
        self.run_refine(AsyncMock(side_effect=reply), mode="academic")
        self.assertEqual(set(seen), {"refine-model"})

        seen.clear()
        del self.harness.state.refine_transport  # not configured: refinement keeps the Studio model
        self.run_refine(AsyncMock(side_effect=reply), mode="academic", attempt=1)
        self.assertEqual(set(seen), {"studio-model"})


class RunListingTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_proposal_awaiting_review_stays_listed_behind_newer_runs(self):
        from datetime import datetime, timedelta
        from app.repositories.orchestra_runs import OrchestraRunRepository

        start = datetime(2026, 12, 11, 10)
        rows = [{"_id": "old-proposal", "owner": "u", "project": "p", "status": "awaiting_review", "created": start}]
        rows += [{"_id": f"run-{i}", "owner": "u", "project": "p", "status": "completed", "created": start + timedelta(minutes=i + 1)}
                 for i in range(15)]
        # Many newer answers waiting for the author must not push the older proposal out of the listing.
        rows += [{"_id": f"answer-{i}", "owner": "u", "project": "p", "status": "awaiting_review", "created": start + timedelta(seconds=i + 1)}
                 for i in range(45)]
        rows.append({"_id": "other", "owner": "u", "project": "q", "status": "awaiting_review", "created": start})

        class Cursor:
            def __init__(self, items): self.items = items
            def sort(self, key, direction): return Cursor(sorted(self.items, key=lambda row: row[key], reverse=direction < 0))
            def limit(self, count): return Cursor(self.items[:count])
            async def to_list(self, length): return self.items[:length]

        def find(query):
            def matches(row):
                return all(row.get(key) in value["$in"] if isinstance(value, dict) else row.get(key) == value
                           for key, value in query.items())
            return Cursor([row for row in rows if matches(row)])

        listed = await OrchestraRunRepository(SimpleNamespace(find=find)).list("u", "p")
        ids = [row["_id"] for row in listed]
        self.assertEqual(ids[:12], [f"run-{i}" for i in range(14, 2, -1)])
        self.assertEqual(ids[-1], "old-proposal")
        self.assertNotIn("other", ids)
        self.assertEqual(len(ids), 13 + 45)


class RefinementRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_connection_retry_exhaustion_fails_under_same_lease(self):
        from app.repositories.orchestra_runs import OrchestraRunRepository, now

        collection = SimpleNamespace(update_one=AsyncMock())
        repository = OrchestraRunRepository(collection)
        job = {"_id": "run", "lease": "worker", "cursor": 0, "step_retries": 2}
        deferred = await repository.defer(job, "ollama_unreachable", now(), provider_retry=True, retry_limit=2)
        self.assertFalse(deferred)
        query, update = collection.update_one.await_args.args
        self.assertEqual(query, repository.fence(job))
        self.assertEqual(update["$set"]["status"], "failed")
        self.assertEqual(update["$set"]["reason"], "ollama_unreachable")
        self.assertNotIn("$inc", update)

    async def test_pending_timeout_does_not_expire_offline_or_running_jobs(self):
        from app.repositories.orchestra_runs import OrchestraRunRepository

        collection = SimpleNamespace(update_many=AsyncMock())
        await OrchestraRunRepository(collection).expire_pending_refinements(180)
        query, update = collection.update_many.await_args.args
        self.assertEqual(query["status"], "pending")
        self.assertTrue(query["requires_model"])
        self.assertEqual(query["request.task"], "refine_text")
        self.assertEqual(update["$set"]["reason"], "ollama_queue_timeout")
