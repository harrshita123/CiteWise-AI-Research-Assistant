"""Regression tests: matrix fields must mean what their column says, evidence types stay distinct, the writer's
certainty is checked, and per-section generation counts survive verification. Sentences are drawn from several
unrelated disciplines so no rule depends on one topic."""
import unittest

from app.services.claim_verification import certainty_overstated
from app.services.literature_matrix import design_label, design_summary, guard, semantic_mismatch, study_design
from app.services.manuscript_engine import (apply_verification, clear_generated_section, map_author_claims, unmapped_sentences,
                                           write_generated_section)
from app.services.orchestra_runs import plan_job
from app.services.studio_writing import WritingProviderError
from app.services.orchestra_runs import annotate_passages


def cell(quote, section="Methods", page=3):
    return {"quote": quote, "section": section, "page": page}


class MatrixSemanticsTests(unittest.TestCase):
    def test_hypotheses_are_not_findings(self):
        for sentence in (
            "We hypothesized that higher soil moisture would increase maize yield across the trial plots.",
            "Adolescents with heavier social media use are expected to report more depressive symptoms in this cohort.",
            "We predict that retrieval augmentation will reduce hallucination rates in long-form answers.",
        ):
            self.assertEqual(semantic_mismatch("findings", sentence, "Introduction"), "hypothesis_not_finding", sentence)
            self.assertFalse(guard("findings", sentence, "Results"), sentence)

    def test_confirmed_hypotheses_remain_findings(self):
        sentence = "Results showed that the hypothesized increase in maize yield was confirmed in 2019, with a 12% gain."
        self.assertIsNone(semantic_mismatch("findings", sentence, "Results"))

    def test_background_statements_in_introduction_are_not_findings(self):
        sentence = "Microplastic concentrations increased significantly in coastal sediments over the past decade."
        self.assertEqual(semantic_mismatch("findings", sentence, "Introduction"), "background_statement_not_finding")
        self.assertIsNone(semantic_mismatch("findings", sentence, "Results"))

    def test_advantages_are_not_limitations(self):
        for sentence in (
            "The proposed sensor network overcomes the main limitations of manual field scouting in large farms.",
            "Our framework addresses the drawbacks of previous retrieval methods that relied on keyword matching.",
            "Limitations of existing perovskite encapsulation methods include moisture ingress and thermal stress.",
        ):
            self.assertEqual(semantic_mismatch("limitations", sentence, "Discussion"), "advantage_not_limitation", sentence)
        own = "A limitation of this study is that it could not address moisture ingress over longer periods."
        self.assertIsNone(semantic_mismatch("limitations", own, "Limitations"))

    def test_planned_procedures_are_not_completed_methods(self):
        for sentence in (
            "We will recruit 300 adolescents from secondary schools and administer the PHQ-9 questionnaire.",
            "Water samples will be collected monthly at twelve coastal stations using a manta trawl.",
        ):
            self.assertEqual(semantic_mismatch("methods", sentence, "Methods"), "planned_not_completed_method", sentence)
        done = "Water samples were collected monthly at twelve coastal stations using a manta trawl."
        self.assertIsNone(semantic_mismatch("methods", done, "Methods"))

    def test_background_prevalence_is_not_the_study_population(self):
        for sentence in (
            "Depression affects more than 280 million people worldwide according to recent estimates.",
            "Type 2 diabetes prevalence is estimated at 10% of adults globally.",
        ):
            self.assertEqual(semantic_mismatch("population", sentence, "Introduction"), "background_statistic_not_sample")
            self.assertEqual(semantic_mismatch("sample_size", sentence, "Introduction"), "background_statistic_not_sample")
        sample = "A total of 1,204 adults with type 2 diabetes were enrolled from 14 clinics."
        self.assertIsNone(semantic_mismatch("population", sample, "Methods"))


class StudyDesignTests(unittest.TestCase):
    def test_designs_across_disciplines(self):
        cases = {
            "Meta-analysis": {"methods": cell("We conducted a meta-analysis of 42 randomized trials of exercise programs.")},
            "Systematic review": {"methods": cell("Records were screened following the PRISMA guidelines for systematic reviews.")},
            "Simulation or modelling study": {"methods": cell("Monte Carlo simulations were run for 10,000 synthetic galaxy mergers.")},
            "Proposed methodology (not yet performed)": {"methods": cell("We will recruit 120 farmers and survey irrigation practices.")},
            "Randomized or controlled experiment": {"methods": cell("Participants were randomized to the intervention or a control group.")},
            "Experimental study": {"methods": cell("We trained the retrieval model on two benchmarks and evaluated it on a third.")},
            "Survey study": {"methods": cell("An online survey of 2,310 respondents was administered in 2022.")},
            "Observational study": {"methods": cell("This cross-sectional study used registry data from 2015 to 2020.")},
            "Literature review (secondary evidence)": {"objective": cell("This review summarizes recent evidence on soil carbon.", "Abstract")},
            "Theoretical or conceptual analysis": {"contribution": cell("We derive a theoretical framework linking trust to adoption.", "Introduction")},
        }
        for label, cells in cases.items():
            found, _ = study_design(cells)
            self.assertEqual(found, label, cells)
            self.assertEqual(design_label(design_summary(cells)), label)

    def test_designs_mentioned_in_passing_are_not_the_papers_own(self):
        for quote in (
            "Although longitudinal designs can establish temporal order, they do not rule out confounding.",
            "A retrospective cohort study of a national survey reported lower mortality with more activity.",
            "For the control group, a sample of fixed size is drawn from a normal distribution.",
            "Particle concentrations in respondents' homes were measured with a sampling pump for 24 hours.",
        ):
            self.assertIsNone(study_design({"methods": cell(quote)})[0], quote)

    def test_review_and_pooled_analysis_wording(self):
        self.assertEqual(study_design({"objective": cell("We review the evidence for intermediate-mass black holes and outline open problems.", "Abstract")})[0],
                         "Literature review (secondary evidence)")
        self.assertEqual(study_design({"findings": cell("x"), "methods": cell("The pooled estimate across six cohorts was r = 0.12.")})[0],
                         "Meta-analysis")

    def test_no_design_is_reported_without_evidence(self):
        self.assertEqual(study_design({})[0], None)
        self.assertEqual(design_summary({}), "Not found in retrieved passages")
        self.assertEqual(design_label("Not found in retrieved passages"), "")
        self.assertEqual(design_label("An author note about trials"), "")

    def test_summary_keeps_quote_and_locator(self):
        summary = design_summary({"methods": cell("This cross-sectional study used registry data from 2015 to 2020.", page=4)})
        self.assertTrue(summary.startswith("Observational study · “This cross-sectional study"))
        self.assertTrue(summary.endswith("p. 4"))


class WriterEvidenceCueTests(unittest.TestCase):
    def test_passages_carry_recorded_design_and_secondary_flags(self):
        project = {"literatureReview": {"notes": {"s1": {"design": "Survey study · “An online survey …” · p. 2"},
                                                  "s2": {"design": "Not found in retrieved passages"}}}}
        evidence = [{"alias": "p1", "source_id": "s1", "text": "Respondents reported more sleep loss."},
                    {"alias": "p2", "source_id": "s2", "text": "Earlier trials found benefits [12, 14]."},
                    {"alias": "p3", "source_id": "s2", "text": "Smith et al. reported lower yields under drought."}]
        passages = [{"id": "p1"}, {"id": "p2"}, {"id": "p3"}]
        annotate_passages(passages, evidence, project)
        self.assertEqual(passages[0], {"id": "p1", "design": "Survey study"})
        self.assertEqual(passages[1], {"id": "p2", "secondary": True})
        self.assertEqual(passages[2], {"id": "p3", "secondary": True})


class CertaintyTests(unittest.TestCase):
    def test_hedged_or_correlational_sources_do_not_support_definite_effects(self):
        self.assertTrue(certainty_overstated("Cover cropping reduces nitrate leaching.",
                                             ["Cover cropping may reduce nitrate leaching in sandy soils."]))
        self.assertTrue(certainty_overstated("Screen time increases depressive symptoms in adolescents.",
                                             ["Screen time was associated with depressive symptoms in adolescents."]))

    def test_matching_certainty_is_accepted(self):
        self.assertFalse(certainty_overstated("Cover cropping may reduce nitrate leaching.",
                                              ["Cover cropping may reduce nitrate leaching in sandy soils."]))
        self.assertFalse(certainty_overstated("Cover cropping reduced nitrate leaching by 30%.",
                                              ["Cover cropping reduced nitrate leaching by 30% and may improve soil carbon."]))
        self.assertFalse(certainty_overstated("The model improves recall on both benchmarks.",
                                              ["The model improves recall on both benchmarks."]))


def draft(*sentences):
    return {"evidence": [{"alias": "p1", "id": "passage-1", "source_id": "s1", "text": "Source passage text.", "page": 2}],
            "claims": [{"claim_id": f"c{index}", "text": text, "passages": ["p1"], "kind": "published_claim"}
                       for index, text in enumerate(sentences)]}


class SectionTallyTests(unittest.TestCase):
    def test_generation_counts_survive_removal_and_redraft(self):
        project = {"sections": [{"id": "d", "title": "Discussion", "body": ""}], "claims": []}
        write_generated_section(project, "d", draft(
            "Drip irrigation reduced water use by 25% in the tomato field trials.",
            "Drip irrigation reduced water use by 25% in the tomato field trials.",  # duplicate: rejected
            "Mulching lowered soil temperature during the summer months in two regions."), "run")
        section = project["sections"][0]
        self.assertEqual(section["generated"]["tally"], {"drafted": 3, "rejected": 1, "removed": 0, "revised": 0})
        first, second = project["claims"]
        apply_verification(project, {first["id"]: {"status": "Unsupported"},
                                     second["id"]: {"status": "Supported", "revisedText": "Mulching lowered soil temperature in two regions during summer."}}, "run")
        self.assertEqual(section["generated"]["tally"], {"drafted": 3, "rejected": 1, "removed": 1, "revised": 1})
        section["body"] = ""
        project["claims"] = []
        write_generated_section(project, "d", draft("Raised beds improved drainage on clay soils in the wet season."), "run")
        self.assertEqual(section["generated"]["tally"], {"drafted": 4, "rejected": 1, "removed": 1, "revised": 1})



class SectionActionTests(unittest.TestCase):
    def setUp(self):
        self.project = {"sections": [{"id": "d", "title": "Discussion", "body": ""}], "claims": []}
        write_generated_section(self.project, "d", draft(
            "Drip irrigation reduced water use by 25% in the tomato field trials.",
            "Mulching lowered soil temperature during the summer months in two regions."), "run", purpose="discussion")
        self.section = self.project["sections"][0]

    def test_plan_is_one_section_then_shared_check_then_references(self):
        sections = [{"id": "d", "title": "Discussion", "body": "Text."}, {"id": "k", "title": "Keywords", "body": ""}]
        stages = plan_job("section_action", sections, "d", action="expand")
        self.assertEqual([row["role"] for row in stages], ["section", "final_verify", "references"])
        self.assertEqual(stages[0]["action"], "expand")
        self.assertEqual(plan_job("section_action", sections, "d", action="review")[0]["role"], "author_claims")
        with self.assertRaises(WritingProviderError):
            plan_job("section_action", sections, "k", action="regenerate")  # built from records, not written by the model
        with self.assertRaises(WritingProviderError):
            plan_job("section_action", [{"id": "d", "title": "Discussion", "body": ""}], "d", action="improve")

    def test_regenerate_refuses_author_text_without_consent(self):
        self.section["body"] += " The author adds that costs fell for smallholders in 2021."
        self.assertEqual(unmapped_sentences(self.project, self.section), ["The author adds that costs fell for smallholders in 2021."])
        self.assertEqual(clear_generated_section(self.project, "d"), "author_content_present")
        self.assertTrue(self.section["body"])
        self.assertEqual(clear_generated_section(self.project, "d", allow_author=True), "cleared")
        self.assertEqual((self.section["body"], self.project["claims"]), ("", []))
        self.assertEqual(self.section["generated"]["tally"]["drafted"], 2)  # earlier generation stays counted

    def test_expand_appends_new_claims_and_keeps_checked_ones(self):
        first = self.project["claims"][0]
        first.update(status="Supported", checkedHash=first["hash"])
        result = write_generated_section(self.project, "d", draft(
            "Drip irrigation reduced water use by 25% in the tomato field trials.",  # repeats: rejected
            "Raised beds improved drainage on clay soils during the wet season."), "run2", purpose="discussion", append=True)
        self.assertEqual(result["sentences"], 1)
        self.assertTrue(self.section["body"].startswith("Drip irrigation reduced water use"))
        self.assertTrue(self.section["body"].endswith("Raised beds improved drainage on clay soils during the wet season."))
        self.assertEqual(len(self.project["claims"]), 3)
        self.assertEqual(self.project["claims"][0]["status"], "Supported")
        self.assertEqual(self.section["generated"]["state"], "pending_verification")

    def test_author_sentences_are_mapped_for_checking_not_trusted(self):
        sentence = "The author adds that costs fell for smallholders in 2021."
        self.section["body"] += " " + sentence
        rows = [{"id": "passage-9", "source_id": "s2", "text": "Costs fell for smallholders in 2021.", "page": 4}]
        self.assertEqual(map_author_claims(self.project, "d", {sentence: rows, "Not in the body at all.": rows}, "run3"), {"mapped": 1})
        claim = self.project["claims"][-1]
        self.assertEqual((claim["origin"], claim["status"], claim["passageId"]), ("author", "Not checked", "passage-9"))
        self.assertEqual(unmapped_sentences(self.project, self.section), [])
        # An author claim judged unsupported stays in the text and is labelled, never deleted.
        apply_verification(self.project, {claim["id"]: {"status": "Unsupported"}}, "run3")
        self.assertIn(sentence, self.section["body"])
        self.assertEqual(self.project["claims"][-1]["status"], "Unsupported")


if __name__ == "__main__":
    unittest.main()


class VisualSuggestionTests(unittest.TestCase):
    def project(self):
        return {
            "approved": ["a", "b", "c"], "researchQuestions": "How does sleep duration relate to grades?\nWhich interventions help?",
            "candidates": [{"id": "a", "title": "One", "authors": "Lee, Park", "date": "2020"},
                           {"id": "b", "title": "Two", "authors": "Diaz", "date": "2021"},
                           {"id": "c", "title": "Three", "authors": "Okoro", "date": "2019"}],
            "literatureReview": {"notes": {
                "a": {"design": "Survey study · “An online survey of 2,310 respondents was administered.” · p. 3"},
                "b": {"design": "Observational study · “This cohort study followed 900 students.” · p. 2"},
                "c": {"design": "Not found in retrieved passages"}}},
            "sections": [{"id": "i", "title": "Introduction", "body": "Text."}, {"id": "t1", "title": "Sleep and Grades", "body": "Text."},
                         {"id": "t2", "title": "School Start Times", "body": "Text."}, {"id": "c", "title": "Comparative Analysis", "body": "Text."}],
            "claims": [],
        }

    def test_design_table_uses_only_stated_designs(self):
        from app.services.manuscript_visuals import suggestions
        result = suggestions(self.project())
        table = next(row for row in result["tables"] if row["kind"] == "study_designs")
        self.assertEqual([row[1] for row in table["rows"]], ["Survey study", "Observational study"])
        self.assertEqual(table["sourceIds"], ["a", "b"])  # the source without a stated design is omitted, not guessed
        self.assertEqual(table["section"], "Comparative Analysis")

    def test_structure_diagram_is_labelled_conceptual(self):
        from app.services.manuscript_visuals import suggestions
        figure = next(row for row in suggestions(self.project())["figures"] if row["id"] == "figure-review-structure")
        self.assertEqual(figure["nature"], "conceptual")
        self.assertIn("does not show relationships established by evidence", figure["caption"])
        self.assertEqual(figure["concepts"].splitlines()[:2], ["Research question: How does sleep duration relate to grades?",
                                                              "Research question: Which interventions help?"])
        self.assertNotRegex(figure["concepts"], r"\d+\s*%")  # no numbers are introduced

    def test_design_candidates_feed_study_design(self):
        self.assertEqual(study_design({"design_1": cell("Data were collected across three waves from 1,200 participants.")})[0],
                         "Observational study")


class CorrectionAndSectionSearchTests(unittest.TestCase):
    def test_correction_targets_only_generated_sentences_in_the_flagged_excerpt(self):
        from app.services.orchestra_runs import flagged_claims
        project = {"sections": [{"id": "d", "title": "Discussion", "body": ""}], "claims": []}
        write_generated_section(project, "d", draft("Screen time causes depressive symptoms in adolescents across cohorts.",
                                                    "Mulching lowered soil temperature during the summer months in two regions."), "run")
        sentence = "Screen time causes depressive symptoms in adolescents across cohorts."
        generated, authored = flagged_claims(project, "d", sentence)
        self.assertEqual([claim["text"] for claim in generated], [sentence])
        self.assertEqual(authored, [])
        project["claims"][0]["origin"] = "author"
        self.assertEqual(flagged_claims(project, "d", sentence)[0], [])  # author text is never rewritten
        self.assertEqual(plan_job("section_action", project["sections"], "d", action="correct")[0]["role"], "correct_issue")

    def test_an_applied_correction_can_be_restored(self):
        # Found in live browser testing: Correct from evidence rewrote the sentence but offered no Restore.
        import asyncio
        from unittest import mock
        from app.services import orchestra_runs
        project = {"sections": [{"id": "d", "title": "Discussion", "body": ""}], "claims": []}
        write_generated_section(project, "d", draft("Mulching lowered soil temperature in all regions.",
                                                    "Cover crops may reduce nitrate leaching on sandy soils."), "run")
        before = project["sections"][0]["body"]
        claim = project["claims"][0]
        fixed = "Mulching lowered soil temperature during summer in two regions."

        async def revise(job, agents, store, claims, ollama):
            return {claim["id"]: {"status": "Supported", "revisedText": fixed, "passageId": claim["passageId"]}}, []

        async def persist(app, job, mutate):
            return mutate(project)
        with mock.patch.object(orchestra_runs, "revise_claims", revise), mock.patch.object(orchestra_runs, "persist", persist):
            result, _ = asyncio.run(orchestra_runs.correct_issue(None, {"_id": "fix"}, mock.Mock(), None, project, "d",
                                                                 "Mulching lowered soil temperature in all regions."))
        self.assertEqual(result["status"], "revised")
        self.assertIn(fixed, project["sections"][0]["body"])
        history = project["sectionHistory"]["d"]
        self.assertEqual((history[-1]["runId"], history[-1]["body"]), ("fix", before))

    def test_section_search_uses_the_sections_own_gaps(self):
        from app.services.evidence_recovery import section_focus
        project = {"topic": "Urban trees and heat", "researchQuestions": "How do street trees change surface temperature?",
                   "sections": [{"id": "l", "title": "Limitations", "body": "x", "generated": {"missing": ["Long-term field measurements"]}},
                                {"id": "e", "title": "Discussion", "body": "x"}],
                   "claims": [{"sectionId": "l", "status": "Unsupported", "text": "Canopy cover reduced night-time temperatures."}],
                   "verification": {"removed": [{"sectionId": "l", "text": "Irrigation amplified cooling effects."}]}}
        queries = section_focus(project, "l")
        self.assertEqual(queries, ("Urban trees and heat Long-term field measurements",
                                   "Urban trees and heat Canopy cover reduced night-time temperatures",
                                   "Urban trees and heat Irrigation amplified cooling effects"))
        self.assertEqual(section_focus(project, "e"), ("Urban trees and heat Discussion street trees change surface temperature",))
        self.assertEqual(section_focus(project, "missing"), ())



class WritingCheckTests(unittest.TestCase):
    def test_trailing_passage_alias_is_removed_not_fatal(self):
        from app.services.manuscript_engine import clean_generated_sentence
        for raw in ("Performance metrics and regular feedback were linked to productivity in remote teams. ID: p7",
                    "Performance metrics and regular feedback were linked to productivity in remote teams (p7).",
                    "Performance metrics and regular feedback were linked to productivity in remote teams [ID p7, p9]"):
            self.assertEqual(clean_generated_sentence(raw),
                             ("Performance metrics and regular feedback were linked to productivity in remote teams.", None), raw)

    def test_alias_inside_a_sentence_and_section_talk_are_rejected(self):
        from app.services.manuscript_engine import clean_generated_sentence
        self.assertEqual(clean_generated_sentence("Blurred boundaries can harm wellbeing, according to the study with ID p23."),
                         ("Blurred boundaries can harm wellbeing.", None))
        self.assertEqual(clean_generated_sentence("Isolation and stress rose when boundaries were unclear, referencing p6."),
                         ("Isolation and stress rose when boundaries were unclear.", None))
        self.assertEqual(clean_generated_sentence("Referencing p6 shows that isolation rose.")[1], "meta_reference")
        self.assertEqual(clean_generated_sentence("Tree canopy lowers surface temperatures, as supported by p6, p7, p8."),
                         ("Tree canopy lowers surface temperatures.", None))
        self.assertEqual(clean_generated_sentence("Studies p6 and p7 show that tree canopy lowers surface temperatures.")[1], "meta_reference")
        self.assertEqual(clean_generated_sentence("Cooling was reported by p6 for three cities.")[1], "meta_reference")
        self.assertEqual(clean_generated_sentence("Autonomy varied by job type and industry with ID p15."),
                         ("Autonomy varied by job type and industry.", None))
        for raw in ("The study with ID p22 indicates that strict controls avoid disparities in opportunity.",
                    "The findings from p14 suggest that flexible schedules can enhance productivity.",
                    "The purpose of this section is to summarize research on irrigation scheduling.",
                    "As background for the current investigation, the literature on soil carbon is reviewed."):
            self.assertEqual(clean_generated_sentence(raw)[1], "meta_reference", raw)
        # Gene and protein names that look like aliases are not touched.
        self.assertIsNone(clean_generated_sentence("Mutations in the p53 gene were reported in 40% of the tumours.")[1])

    def test_every_sentence_in_a_segment_is_checked(self):
        from app.services.manuscript_engine import clean_generated_sentence
        segment = "Commuting time fell for remote employees. This review synthesizes evidence from twelve surveys."
        self.assertEqual(clean_generated_sentence(segment)[1], "source_voice")


class EvidenceRankingTests(unittest.TestCase):
    def test_findings_outrank_aims_and_bylines_on_topic_overlap(self):
        from app.services.studio_writing import evidence_value, rank_indexed_windows
        rows = [
            {"id": "aims", "paper_id": "a", "title": "Study A", "section": "4. Objectives",
             "text": "This study aims to examine soil moisture and maize yield. To assess irrigation timing and maize yield. To analyse soil moisture."},
            {"id": "byline", "paper_id": "b", "title": "Study B", "section": "",
             "text": "Ana Lopez¹, Ravi Kumar², Mei Chen³, soil moisture and maize yield under drip irrigation in semi-arid regions."},
            {"id": "results", "paper_id": "c", "title": "Study C", "section": "Results",
             "text": "Drip irrigation increased maize yield by 18% and soil moisture was higher in the treated plots (p < 0.01)."},
        ]
        self.assertEqual([evidence_value(row, row["text"]) for row in rows], [0, 0, 2])
        ranked = rank_indexed_windows(rows, "soil moisture maize yield irrigation", limit=3)
        self.assertEqual(ranked[0]["id"], "results")
        self.assertEqual({row["id"] for row in ranked}, {"aims", "byline", "results"})  # demoted, never hidden



class ParaphraseVerificationTests(unittest.TestCase):
    def test_semantic_candidates_use_local_embeddings_only(self):
        from app.services.orchestra_runs import semantic_quotes

        class Fake:
            def embed(self, texts):
                return [[1.0, 0.0] if "boundar" in text or "balance" in text else [0.0, 1.0] for text in texts]
        quotes = ["Wellbeing depended on work-life boundaries and social connection.", "The survey ran in 2022."]
        self.assertEqual(semantic_quotes(Fake(), "Remote work strains work-life balance.", quotes), [quotes[0]])
        self.assertEqual(semantic_quotes(None, "x", quotes), [])

    def test_paraphrase_alone_is_not_support(self):
        from app.services.orchestra_runs import verified_artifact
        quote = "Wellbeing outcomes depend on work-life boundaries and social connection."
        draft = {"evidence": [{"alias": "p1", "text": quote}],
                 "claims": [{"claim_id": "k1", "text": "Remote employees fare worse when home and job time blur together.",
                             "passages": ["p1"], "status": "Not checked", "support": [], "semantic_quotes": [quote]},
                            {"claim_id": "k2", "text": "Remote employees fare worse when home and job time blur together.",
                             "passages": ["p1"], "status": "Not checked", "support": []}]}
        reviews = {"reviews": [{"claim_id": key, "status": "supported", "source_id": "p1", "quote": quote,
                                "opposing_source_id": None, "opposing_quote": None} for key in ("k1", "k2")]}
        rows = {row["claim_id"]: row for row in verified_artifact(draft, reviews, guard_relevance=True, tolerant=True)["claims"]}
        # Support found only through embedding similarity is not support (measured on reviewed claims: 10 of 16 such
        # statements were unsupported); the statement goes to bounded revision from its evidence instead.
        self.assertEqual((rows["k1"]["status"], rows["k1"]["reason"]), ("Unsupported", "paraphrase_not_confirmed"))
        self.assertEqual(rows["k2"]["status"], "Unsupported")  # without semantic closeness the shared-term guard still applies



class LocalContextTests(unittest.TestCase):
    def test_local_writer_gets_no_bibliographic_records_or_empty_materials(self):
        from app.services.orchestra_agents import local_writing_context
        context = {"idea": {"topic": "T", "title": "T", "researchQuestions": "Q?", "decisions": "", "problem": "P", "findings": ""},
                   "materials": {"notes": "", "methodology": "", "study_state": "unspecified", "results": "", "guidelines": ""},
                   "citation_bank": {"r1": {"title": "x"}}, "passages": [{"id": "p1"}], "section": "Discussion"}
        trimmed = local_writing_context(context)
        self.assertEqual(trimmed["idea"], {"topic": "T", "researchQuestions": "Q?"})
        self.assertNotIn("citation_bank", trimmed)
        self.assertNotIn("materials", trimmed)
        self.assertEqual(trimmed["passages"], [{"id": "p1"}])
        self.assertIn("methodology", local_writing_context({**context, "materials": {"methodology": "Survey of 40 farms"}})["materials"])



class FragmentTests(unittest.TestCase):
    def test_dangling_endings_and_bank_keys_are_rejected_or_stripped(self):
        from app.services.manuscript_engine import clean_generated_sentence
        self.assertEqual(clean_generated_sentence("Neighbourhood greenness was linked to cardiovascular disease, as.")[1], "meta_reference")
        self.assertEqual(clean_generated_sentence("Shading and evapotranspiration cool streets, as stated in the abstract of r1."),
                         ("Shading and evapotranspiration cool streets.", None))
        self.assertEqual(clean_generated_sentence("Parks lowered air temperature by 1.5 degrees, as highlighted in p6."),
                         ("Parks lowered air temperature by 1.5 degrees.", None))

    def test_evidence_limitations_count_as_limitations(self):
        from app.services.manuscript_engine import LIMITATION_CUE
        self.assertTrue(LIMITATION_CUE.search("Many studies found associations that were null or not statistically significant."))
        self.assertTrue(LIMITATION_CUE.search("Most evidence comes from cross-sectional designs with self-reported outcomes."))

    def test_windows_are_trimmed_to_whole_sentences(self):
        from app.services.studio_writing import snap_to_sentences
        window = ("pedometers and those that did not. Green space use was higher among active adults in all three cities studied. "
                  "Associations with mortality were weaker in older cohorts across the reviewed studies. However, the research question, as well as the")
        self.assertEqual(snap_to_sentences(window), "Green space use was higher among active adults in all three cities studied. "
                         "Associations with mortality were weaker in older cohorts across the reviewed studies.")
        whole = "Shade from trees lowered surface temperatures by up to 12 degrees in the measured streets during summer afternoons."
        self.assertEqual(snap_to_sentences(whole), whole)


    def test_overstated_paraphrase_is_still_downgraded(self):
        from app.services.orchestra_runs import verified_artifact
        quote = "Street trees may reduce afternoon surface temperatures in dense neighbourhoods."
        claim = "Planting street trees cuts heat in crowded districts."
        draft = {"evidence": [{"alias": "p1", "text": quote}],
                 "claims": [{"claim_id": "k1", "text": claim, "passages": ["p1"], "status": "Not checked", "support": [],
                             "semantic_quotes": [quote]}]}
        reviews = {"reviews": [{"claim_id": "k1", "status": "supported", "source_id": "p1", "quote": quote,
                                "opposing_source_id": None, "opposing_quote": None}]}
        row = verified_artifact(draft, reviews, guard_relevance=True, tolerant=True)["claims"][0]
        self.assertEqual(row["status"], "Unsupported")  # paraphrase-only support is never accepted, overstated or not


class SectionAwareRankingTests(unittest.TestCase):
    def test_aims_and_design_passages_are_usable_where_the_section_describes_studies(self):
        from app.services.studio_writing import evidence_value
        aims = {"section": "2. Objectives", "text": "This study aims to examine soil moisture. To assess maize yield."}
        method = {"section": "Methods", "text": "Plots were irrigated weekly and soil moisture was logged hourly for two seasons."}
        byline = {"section": "", "text": "Ana Lopez¹, Ravi Kumar², Mei Chen³, soil moisture and maize yield."}
        self.assertEqual(evidence_value(aims, aims["text"], "discussion"), 0)
        self.assertEqual(evidence_value(aims, aims["text"], "introduction"), 1)
        self.assertEqual(evidence_value(method, method["text"], "methods"), 2)
        self.assertEqual(evidence_value(byline, byline["text"], "introduction"), 0)



class OvergeneralizationTests(unittest.TestCase):
    def test_absolute_scope_not_in_the_source_is_detected(self):
        from app.services.claim_verification import overgeneralized
        quote = "Drip irrigation increased tomato yield by 18% while using 30% less water than furrow irrigation."
        self.assertTrue(overgeneralized("Drip irrigation doubles yields for every crop.", [quote]))
        self.assertTrue(overgeneralized("Retrieval augmentation eliminates hallucination.", ["Retrieval reduced unsupported answers."]))
        self.assertFalse(overgeneralized("Drip irrigation raised tomato yields by 18% with 30% less water.", [quote]))
        self.assertFalse(overgeneralized("All participants completed the survey.", ["All participants completed the survey in 2022."]))


class EvidencePreservingImproveTests(unittest.TestCase):
    def setUp(self):
        from app.services.manuscript_engine import snapshot_section
        self.snapshot = snapshot_section
        self.project = {"sections": [{"id": "d", "title": "Discussion", "body": "", "generated": None}], "claims": []}
        texts = ["Drip irrigation raised tomato yield by 18% in two field trials.",
                 "Mulching lowered soil temperature during summer in two regions.",
                 "Cover crops may reduce nitrate leaching on sandy soils."]
        evidence = [{"alias": f"p{i}", "id": f"passage-{i}", "source_id": "s1", "text": text, "page": 2} for i, text in enumerate(texts)]
        write_generated_section(self.project, "d", {"evidence": evidence, "claims": [
            {"claim_id": f"c{i}", "text": text, "passages": [f"p{i}"], "kind": "published_claim"} for i, text in enumerate(texts)]},
            "first", purpose="discussion")
        for claim in self.project["claims"]:
            claim["status"] = "Supported"
        self.section = self.project["sections"][0]
        self.original = self.section["body"]

    def improve(self, rewritten):
        """Simulate an Improve Writing run: snapshot, replace the section, verification outcome per rewritten claim."""
        from app.services.manuscript_engine import clear_generated_section, preserve_verified
        self.snapshot(self.project, "d", "run")
        clear_generated_section(self.project, "d")
        evidence = [{"alias": f"p{i}", "id": passage, "source_id": "s1", "text": text, "page": 2}
                    for i, (text, passage, _) in enumerate(rewritten)]
        write_generated_section(self.project, "d", {"evidence": evidence, "claims": [
            {"claim_id": f"r{i}", "text": text, "passages": [f"p{i}"], "kind": "published_claim"} for i, (text, _, _) in enumerate(rewritten)]},
            "run", purpose="discussion")
        outcomes = {claim["id"]: {"status": status} for claim, (_, _, status) in zip(self.project["claims"], rewritten)}
        apply_verification(self.project, outcomes, "run")
        return preserve_verified(self.project, "d", "run")

    def test_successful_rewrite_keeps_every_verified_fact(self):
        result = self.improve([("In two field trials, drip irrigation raised tomato yield by 18%.", "passage-0", "Supported"),
                               ("Soil temperature was lowered by mulching during summer in two regions.", "passage-1", "Supported"),
                               ("Nitrate leaching on sandy soils may be reduced by cover crops.", "passage-2", "Supported")])
        self.assertEqual((result["status"], result["carried"], result["restored"]), ("improved", 3, 0))

    def test_a_dropped_or_failed_fact_is_restored_not_lost(self):
        # The number is dropped from one rewrite (fails verification and is removed): the original sentence returns.
        result = self.improve([("Drip irrigation clearly improved tomato yields.", "passage-0", "Unsupported"),
                               ("Soil temperature was lowered by mulching during summer in two regions.", "passage-1", "Supported"),
                               ("Nitrate leaching on sandy soils may be reduced by cover crops.", "passage-2", "Supported")])
        self.assertEqual((result["status"], result["restored"]), ("improved_with_restored_statements", 1))
        self.assertIn("Drip irrigation raised tomato yield by 18% in two field trials.", self.section["body"])
        self.assertNotIn("clearly improved", self.section["body"])
        restored = next(c for c in self.project["claims"] if c["text"].startswith("Drip irrigation raised"))
        self.assertEqual((restored["status"], restored["passageId"]), ("Supported", "passage-0"))

    def test_a_supported_but_weakened_rewrite_is_replaced_by_the_original(self):
        # The rewrite would still verify against its passage but drops the hedge: the verified original replaces the
        # weaker sentence in place (no duplicate); the intact rewrites stay.
        result = self.improve([("In two field trials, drip irrigation raised tomato yield by 18%.", "passage-0", "Supported"),
                               ("Soil temperature was lowered by mulching during summer in two regions.", "passage-1", "Supported"),
                               ("Cover crops reduce nitrate leaching on sandy soils.", "passage-2", "Supported")])
        self.assertEqual((result["status"], result["restored"], result["replaced_weakened"]),
                         ("improved_with_restored_statements", 1, 1))
        body = self.section["body"]
        self.assertIn("Cover crops may reduce nitrate leaching", body)
        self.assertNotIn("Cover crops reduce", body)
        self.assertIn("In two field trials, drip irrigation", body)
        self.assertIn("Soil temperature was lowered by mulching", body)
        self.assertEqual(len([c for c in self.project["claims"] if c["text"] in body]), 3)

    def test_weakening_most_statements_reverts_the_section(self):
        result = self.improve([("Drip irrigation raised tomato yield in field trials.", "passage-0", "Supported"),
                               ("Soil temperature was lowered by mulching during summer in two regions.", "passage-1", "Supported"),
                               ("Cover crops reduce nitrate leaching on sandy soils.", "passage-2", "Supported")])
        self.assertTrue(result["reverted"])
        self.assertEqual(self.section["body"], self.original)

    def test_detail_retention_rules(self):
        from app.services.manuscript_engine import retains_details
        self.assertTrue(retains_details("In two trials, yield rose by 18% (Lin et al., 2021).", "Lin et al. reported an 18% yield rise in two trials."))
        self.assertFalse(retains_details("Yield rose in two trials (Lin, 2021).", "Lin et al. reported an 18% yield rise in two trials."))
        self.assertFalse(retains_details("Yield rose by 18%.", "Lin et al. reported an 18% yield rise."))
        self.assertFalse(retains_details("Screen time predicted sleep loss.", "Screen time was not associated with sleep loss."))
        self.assertFalse(retains_details("Exposure lowers cognition.", "Exposure might lower cognition."))
        self.assertTrue(retains_details("Exposure might lower cognition, at 1,200 m.", "Exposure might lower cognition at 1200 m."))

    def test_losing_most_verified_information_reverts_the_section(self):
        # Qualifier dropped ("may") and causal claims introduced: both fail and the section returns unchanged.
        result = self.improve([("Cover crops eliminate nitrate leaching.", "passage-2", "Unsupported"),
                               ("Mulching causes cooler soils everywhere.", "passage-1", "Unsupported")])
        self.assertTrue(result["reverted"])
        self.assertEqual(self.section["body"], self.original)
        self.assertEqual(sorted(c["status"] for c in self.project["claims"]), ["Supported"] * 3)

    def test_history_is_bounded_and_plan_includes_preservation(self):
        for run in range(5):
            self.snapshot(self.project, "d", f"r{run}")
        self.assertEqual([entry["runId"] for entry in self.project["sectionHistory"]["d"]], ["r2", "r3", "r4"])
        sections = [{"id": "d", "title": "Discussion", "body": "Text."}]
        self.assertEqual([row["role"] for row in plan_job("section_action", sections, "d", action="improve")],
                         ["section", "final_verify", "preserve_verified", "references"])
        self.assertEqual([row["role"] for row in plan_job("section_action", sections, "d", action="regenerate")],
                         ["section", "final_verify", "references"])



class ReferenceTitleTests(unittest.TestCase):
    def test_file_name_titles_are_cleaned_but_registry_titles_are_not(self):
        from app.services.manuscript_plan import clean_file_title, reference_entry
        self.assertEqual(clean_file_title("Influence of Ur- ban Green Spaces on Urban Heat Island Effect.pdf"),
                         "Influence of Urban Green Spaces on Urban Heat Island Effect")
        self.assertEqual(clean_file_title("Short- and long-term effects of shade"), "Short- and long-term effects of shade")
        entry = reference_entry({"status": "not_verified"}, {"title": "Cooling by Parks.pdf", "authors": "A. Lee", "date": "2021"})
        self.assertIn("Cooling by Parks.", entry)
        self.assertNotIn(".pdf", entry)



class PurposeReviewTransportTests(unittest.TestCase):
    def test_purpose_review_request_is_prepared_by_the_local_transport(self):
        import json
        from app.providers.ollama_studio import OllamaRESTTransport
        from app.services.orchestra_agents import OrchestraAgents
        from app.services.orchestra_runs import purpose_review_payload

        class Capture(OllamaRESTTransport):
            def __init__(self):
                super().__init__()
                self.model, self.prepared = "deepseek-r1:8b", None
            def generate_content(self, model, payload):
                self.prepared = self.prepare(payload)
                raise RuntimeError("stop before network")
        project = {"sections": [{"id": f"s{i}", "title": title, "body": f"{title} text about evidence. " * 30}
                                for i, title in enumerate(["Introduction", "Background", "Discussion", "Limitations",
                                                           "Research Gaps", "Conclusion", "Comparative Analysis", "Theme A"])]}
        aliases, payload = purpose_review_payload(project)
        transport = Capture()
        with self.assertRaises(Exception):
            OrchestraAgents(transport).run("purpose_review", payload, "op")
        body = transport.prepared[0] if isinstance(transport.prepared, tuple) else transport.prepared
        text = json.dumps(body)
        self.assertIn("Theme A", text)  # all eight sections reach the model, not only the first six
        self.assertNotIn("KeyError", text)



class SupportQuoteTests(unittest.TestCase):
    def test_titles_keywords_and_reference_entries_cannot_be_support(self):
        from app.services.orchestra_agents import _numbered_extracts
        text = ("Cooling Effect of Green Space and Water on Urban Heat Island and the Perception of Residents: A Case Study of Xi'an City. "
                "Keywords: green infrastructure; urban trees; heat mitigation; heat-related mortality 1. "
                "Parks larger than ten hectares lowered nearby air temperatures by up to two degrees in summer.")
        quotes = [quote for _, quote in _numbered_extracts([{"id": "p1", "text": text}], 480).values()]
        self.assertEqual(quotes, ["Parks larger than ten hectares lowered nearby air temperatures by up to two degrees in summer."])

    def test_linked_reference_lists_are_bibliography(self):
        from app.services.studio_writing import is_bibliography
        chunk = ("Space on Urban Heat Island in Tropical Megacities. Front. Environ. Sci. 2022, 10, 1073914. [CrossRef] 14. Paudel, S.; "
                 "States, S.L. Urban Green Spaces and Sustainability: Exploring the Ecosystem Services and Disservices of Grassy Lawns "
                 "versus Floral Meadows. Urban For. Urban Green. 2023, 80, 127857. [CrossRef] 15. Huang, R.; Yang, M.; Lin, G.; Ma, X.")
        self.assertTrue(is_bibliography(None, chunk))
        prose = ("Parks lowered air temperature in all three cities. Studies indicate that neighborhoods with abundant green coverage "
                 "experience lower temperatures (Davis & Jones, 2021), and these effects were strongest at night.")
        self.assertFalse(is_bibliography(None, prose))



class KnownAliasTests(unittest.TestCase):
    def test_aliases_given_to_the_writer_never_reach_the_text(self):
        from app.services.manuscript_engine import strip_known_aliases
        aliases = {"p3", "p14", "p7"}
        self.assertEqual(strip_known_aliases("Green spaces cool nearby streets, as indicated in the systematic review of p3.", aliases),
                         ("Green spaces cool nearby streets.", False))
        self.assertEqual(strip_known_aliases("Parks cool cities, which is supported by the literature review of p14.", aliases),
                         ("Parks cool cities.", False))
        self.assertEqual(strip_known_aliases("The review of p7 found lower temperatures in parks.", aliases)[1], True)
        self.assertEqual(strip_known_aliases("Mutations in p53 were reported in 40% of tumours.", aliases), ("Mutations in p53 were reported in 40% of tumours.", False))

    def test_bracketed_trailing_pointers_are_removed_not_rejected(self):
        # Observed in a live Improve Writing run: 8 of 10 rewrites ended "…, as stated in the research on X (p9)." and
        # were all discarded as leaked aliases. The pointer is bookkeeping; the statement is kept.
        from app.services.manuscript_engine import strip_known_aliases
        aliases = {"p3", "p14", "p7"}
        for text in ("Soil moisture fell during drought, as stated in the research on irrigation (p3).",
                     "Soil moisture fell during drought, as discussed in the literature on irrigation (p3 and p14).",
                     "Soil moisture fell during drought, as reported by Okafor et al. (p7).",
                     "Soil moisture fell during drought [p3, p14]."):
            self.assertEqual(strip_known_aliases(text, aliases), ("Soil moisture fell during drought.", False), text)
        self.assertTrue(strip_known_aliases("Soil moisture (p3) fell during drought.", aliases)[1])
        self.assertTrue(strip_known_aliases("Soil moisture fell by 12% (p3; Table 2).", aliases)[1])

    def test_writer_output_is_cleaned_before_saving(self):
        project = {"sections": [{"id": "d", "title": "Discussion", "body": ""}], "claims": []}
        evidence = [{"alias": "p3", "id": "x", "source_id": "s", "text": "t", "page": 1}]
        write_generated_section(project, "d", {"evidence": evidence, "claims": [
            {"claim_id": "a", "text": "Shade from street trees lowered surface temperature in summer, as reported in the review of p3.", "passages": ["p3"]},
            {"claim_id": "b", "text": "The study p3 measured air temperature across forty parks in three cities.", "passages": ["p3"]}]}, "run")
        self.assertEqual(project["sections"][0]["body"], "Shade from street trees lowered surface temperature in summer.")


class PlainDashTests(unittest.TestCase):
    """Generated prose avoids em dashes; quoted source text is preserved exactly."""

    def test_em_dashes_outside_quotes_become_commas_or_ranges(self):
        from app.services.manuscript_engine import clean_generated_sentence, plain_dashes
        self.assertEqual(plain_dashes("Green space — especially parks — lowered stress."),
                         "Green space, especially parks, lowered stress.")
        self.assertEqual(plain_dashes("Scores rose by 5—10 points."), "Scores rose by 5–10 points.")
        self.assertEqual(plain_dashes("The authors wrote “a — b” here — notably."), "The authors wrote “a — b” here, notably.")
        self.assertEqual(clean_generated_sentence("Retrieval — when grounded — helped.")[0], "Retrieval, when grounded, helped.")


class PlainArtifactTests(unittest.TestCase):
    def test_model_written_fields_lose_em_dashes_but_author_text_and_quotes_are_kept(self):
        from app.services.manuscript_engine import plain_artifact_data
        data = {"text": "Gains were large — mainly for novices.", "points": ["Speed rose — quality held."],
                "missing": ["Long-run effects — not studied."], "summary": "Short — clear.",
                "claims": [{"text": "Agents improved — on average.", "passage": "Source text — verbatim."}],
                "segments": [{"before": "Your own text — kept.", "after": "Rewritten — text."}],
                "evidence": [{"text": "Passage — exact."}], "quote": "The authors wrote “a — b”."}
        out = plain_artifact_data(data)
        self.assertEqual(out["text"], "Gains were large, mainly for novices.")
        self.assertEqual(out["points"], ["Speed rose, quality held."])
        self.assertEqual(out["missing"], ["Long-run effects, not studied."])
        self.assertEqual(out["claims"][0]["text"], "Agents improved, on average.")
        self.assertEqual(out["claims"][0]["passage"], "Source text — verbatim.")
        self.assertEqual(out["segments"][0], {"before": "Your own text — kept.", "after": "Rewritten, text."})
        self.assertEqual(out["evidence"], data["evidence"])
        self.assertEqual(out["quote"], data["quote"])
        self.assertEqual(plain_artifact_data({"text": "He said “x — y” — then left."})["text"], "He said “x — y”, then left.")

    def test_prompts_ask_for_no_em_dashes(self):
        from app.services.orchestra_agents import POLICY, REFINE_POLICY
        self.assertIn("Do not use em dashes", POLICY)
        self.assertIn("Do not add em dashes", REFINE_POLICY)
        self.assertNotIn("—", POLICY + REFINE_POLICY)
