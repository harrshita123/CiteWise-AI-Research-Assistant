"""Deterministic assertion checks applied after the model verifier (manuscript writing only).

Examples come from several unrelated fields so that no rule depends on one topic. Every check may only lower a
verdict; none can turn an unsupported statement into a supported one."""
import unittest

from app.services.assertion_checks import (assertion_issues, assertion_parts, capped_status, cited_years, merged_status,
                                           strip_author_year)


def reasons(*args, **kwargs):
    return {reason for _, reason in assertion_issues(*args, **kwargs)}


class ContradictionAndNumbers(unittest.TestCase):
    def test_negation_against_every_matching_source_clause(self):
        quote = "Screen time was not associated with sleep duration in the adolescent cohort."
        self.assertIn("negation_mismatch", reasons("Screen time was associated with shorter sleep duration in adolescents.", [quote], [quote]))
        self.assertNotIn("negation_mismatch", reasons("Screen time was not associated with sleep duration in adolescents.", [quote], [quote]))

    def test_a_matching_clause_elsewhere_in_the_passage_prevents_a_false_contradiction(self):
        passage = "Reviews linked residential greenery with lower cardiovascular mortality, while no impact of GI on lung cancer was found."
        self.assertNotIn("negation_mismatch", reasons("No impact of green infrastructure on lung cancer was found.",
                                                      ["Existing studies of green infrastructure used different assumptions."], [passage]))

    def test_with_or_without_is_not_a_negation(self):
        quote = "Participants received a pedometer by post or with practice nurse consultations."
        self.assertNotIn("negation_mismatch", reasons("Participants received a pedometer with or without practice nurse consultations.",
                                                      [quote], [quote]))

    def test_same_value_with_a_different_unit(self):
        quote = "Large parks of more than 10 ha produced the strongest cooling."
        self.assertIn("unit_mismatch", reasons("Large parks of more than 10 km produced the strongest cooling.", [quote], [quote]))
        self.assertNotIn("unit_mismatch", reasons("Large parks of more than 10 hectares produced the strongest cooling.", [quote], [quote]))

    def test_citation_years_are_not_reported_numbers(self):
        self.assertEqual(strip_author_year("Evidence from Harris et al. (2018) shows 630 more steps."), "Evidence from Harris et al. shows 630 more steps.")
        self.assertEqual(strip_author_year("Error fell by 12% (Lee and Park, 2021)."), "Error fell by 12%.")
        self.assertEqual(cited_years("Lee and Park (2021) and (Ono et al., 2019) agree."), {"2021", "2019"})
        self.assertEqual(strip_author_year("In 2018, 45 sites were added."), "In 2018, 45 sites were added.")


class Attribution(unittest.TestCase):
    QUOTE = "The transformer reduced word error rate by 12% on the benchmark."

    def test_named_author_must_be_a_source_author(self):
        self.assertIn("misattributed_author", reasons("Garcia et al. found that the transformer reduced word error rate by 12%.",
                                                      [self.QUOTE], [self.QUOTE], "Speech models 2021", "Wei Chen, Ana Ruiz"))
        self.assertNotIn("misattributed_author", reasons("Chen et al. found that the transformer reduced word error rate by 12%.",
                                                         [self.QUOTE], [self.QUOTE], "Speech models 2021", "Wei Chen, Ana Ruiz"))
        # Without a known author list the name is not judged.
        self.assertNotIn("misattributed_author", reasons("Garcia et al. found the transformer reduced word error rate by 12%.",
                                                         [self.QUOTE], [self.QUOTE], "Speech models 2021", ""))

    def test_citation_year_must_match_the_source(self):
        self.assertIn("misattributed_year", reasons("Chen et al. (2019) report that the transformer reduced word error rate by 12%.",
                                                    [self.QUOTE], [self.QUOTE], "Speech models 2021", "Wei Chen"))

    def test_study_design_must_be_the_sources_own(self):
        quote = "Pedometer programmes have shown increased walking in earlier work."
        self.assertIn("study_design_not_in_source", reasons("A randomised controlled trial showed that pedometer programmes increased walking.",
                                                            [quote], [quote], "Daily steps and body composition: a cross-sectional study 2015"))
        self.assertNotIn("study_design_not_in_source", reasons("A cross-sectional study linked pedometer programmes to increased walking.",
                                                               [quote], [quote], "Daily steps and body composition: a cross-sectional study 2015"))

    def test_named_study_must_appear_in_the_evidence(self):
        quote = "Three-year follow-up of PACE-UP showed persistent effects on steps per day."
        self.assertIn("named_study_not_in_source", reasons("PACE-Lift showed persistent effects on steps per day at three years.", [quote], [quote]))
        self.assertNotIn("named_study_not_in_source", reasons("PACE-UP showed persistent effects on steps per day at three years.", [quote], [quote]))

    def test_reference_entries_and_citation_headers_are_not_findings(self):
        entry = "14. Harris T, Kerry SM, Limb ES. Effect of a primary care walking intervention. PLoS Med. 2017; 14(2): e1002210."
        self.assertIn("reference_entry_as_evidence", reasons("A primary care walking intervention increased physical activity.", [entry], [entry]))


class FindingType(unittest.TestCase):
    def test_aim_reported_as_a_finding(self):
        quote = "This study aimed to report changes in walking capacity and body strength after ten weeks."
        self.assertIn("aim_or_hypothesis_as_finding", reasons("Participants maintained improved walking capacity and body strength after ten weeks.", [quote], [quote]))
        self.assertNotIn("aim_or_hypothesis_as_finding", reasons("The study examined changes in walking capacity and body strength after ten weeks.", [quote], [quote]))

    def test_simulated_result_reported_as_observed(self):
        quote = "Simulations projected that doubling tree cover would reduce peak surface temperature by 2 °C."
        self.assertIn("simulated_as_observed", reasons("Doubling tree cover reduced peak surface temperature by 2 °C.", [quote], [quote]))
        self.assertNotIn("simulated_as_observed", reasons("Simulations projected that doubling tree cover would reduce peak surface temperature by 2 °C.", [quote], [quote]))

    def test_population_the_source_does_not_mention(self):
        quote = "Mindfulness training reduced reported anxiety among university students."
        self.assertIn("population_or_scope_changed", reasons("Mindfulness training reduced reported anxiety among older adults.", [quote], [quote]))

    def test_fragments_and_unrelated_statements(self):
        quote = "Cover crops reduced nitrate leaching on sandy soils over three seasons."
        self.assertIn("incomplete_statement", reasons("Cover crops act.", [quote], [quote]))
        self.assertIn("incomplete_statement", reasons("Sensors are being replaced by more capable devices such.", [quote], [quote]))
        self.assertIn("mostly_not_in_source", reasons(
            "Quantum dots improved photovoltaic efficiency under concentrated illumination in perovskite tandem laboratory devices.", [quote], [quote]))

    def test_paraphrase_skips_word_coverage_only(self):
        quote = "Wellbeing depends on work-life boundaries and social connection."
        claim = "Remote employees fare worse when home and job time blur together and colleagues feel distant."
        self.assertNotIn("mostly_not_in_source", reasons(claim, [quote], [quote], paraphrase=True))
        self.assertIn("mostly_not_in_source", reasons(claim, [quote], [quote]))


class StatusAndClauses(unittest.TestCase):
    def test_checks_only_lower_a_status(self):
        self.assertEqual(capped_status("Supported", [("partial", "x")]), ("Partially supported", "x"))
        self.assertEqual(capped_status("Partially supported", [("unsupported", "y")]), ("Unsupported", "y"))
        self.assertEqual(capped_status("Unsupported", [("partial", "x")]), ("Unsupported", None))
        self.assertEqual(capped_status("Supported", []), ("Supported", None))

    def test_assertion_parts_and_merge(self):
        parts = assertion_parts("Shaded plots kept seedling survival at 80 percent after two seasons, thereby doubling later timber yields.")
        self.assertEqual(len(parts), 2)
        self.assertEqual(parts[1][1], "Shaded plots kept seedling survival at 80 percent after two seasons.")
        self.assertEqual(assertion_parts("Shaded plots kept seedling survival at 80 percent.")[0][1], "")
        self.assertEqual(merged_status(["Supported", "Supported"]), "Supported")
        self.assertEqual(merged_status(["Supported", "Unsupported"]), "Partially supported")
        self.assertEqual(merged_status(["Unsupported", "Unsupported"]), "Unsupported")


class IncompleteSourceSentences(unittest.TestCase):
    def test_cut_sentence_is_offered_but_capped(self):
        from app.services.orchestra_agents import _numbered_extracts, is_incomplete_quote
        passage = {"id": "p1", "text": "Parks cooled streets. Strategically located and adequately maintained urban green spaces can lead to "
                                       "a noticeable reduction in ambient temperatures, contributing to Keywords: Urban Heat"}
        complete = _numbered_extracts([passage], 480)
        offered = _numbered_extracts([passage], 480, incomplete=True)
        self.assertEqual(len(complete), 1)
        self.assertEqual(len(offered), 2)
        cut = list(offered.values())[1][1]
        self.assertNotIn("Keywords", cut)
        self.assertTrue(is_incomplete_quote(cut))

    def test_support_from_a_cut_sentence_is_partial(self):
        from app.services.orchestra_runs import verified_artifact
        cut = "Strategically located and adequately maintained urban green spaces can lead to a noticeable reduction in ambient temperatures"
        draft = {"evidence": [{"alias": "p1", "text": cut}],
                 "claims": [{"claim_id": "k1", "text": "Strategically located and maintained urban green spaces can lead to a noticeable reduction in ambient temperatures.",
                             "passages": ["p1"], "status": "Not checked", "support": []}]}
        reviews = {"reviews": [{"claim_id": "k1", "status": "supported", "source_id": "p1", "quote": cut,
                                "opposing_source_id": None, "opposing_quote": None}]}
        row = verified_artifact(draft, reviews, guard_relevance=True, tolerant=True)["claims"][0]
        self.assertEqual((row["status"], row["reason"]), ("Partially supported", "incomplete_source_sentence"))


class MeasuredFalseRejections(unittest.TestCase):
    """Cases a reviewer found wrongly rejected in the v12 benchmark manuscript."""

    def test_negative_result_wording_is_one_polarity(self):
        quote = "Many studies found associations between health indicators and urban green space that were null or not statistically significant."
        claim = "Many studies reported null or non-significant associations between green space access and health indicators."
        self.assertNotIn("negation_mismatch", reasons(claim, [quote], [quote]))

    def test_not_only_is_not_a_negation(self):
        quote = "Green spaces mitigate temperature and provide other environmental services such as storm water management."
        self.assertNotIn("negation_mismatch", reasons("Green spaces not only mitigate temperature but also provide storm water management services.",
                                                      [quote], [quote]))

    def test_a_work_the_passage_cites_may_be_named(self):
        quote = "Studies have established that low income and minority areas are denied access to green spaces (Haque & Sharifi, 2024)."
        claim = "Low income and minority areas are denied access to green spaces, as reported by Haque & Sharifi (2024)."
        self.assertNotIn("misattributed_author", reasons(claim, [quote], [quote], "Urban green space review 2024", "Ana Ruiz"))

    def test_a_clause_is_not_judged_as_a_fragment(self):
        quote = "Green spaces support storm water management."
        self.assertNotIn("incomplete_statement", reasons("Storm water management.", [quote], [quote], clause_part=True))


class FreshHeldOutFalseRejections(unittest.TestCase):
    """Wrong removals found in the fresh held-out sample (sleep deprivation manuscript)."""

    def test_a_secondary_citation_year_in_the_passage_is_correct(self):
        quote = "In an extensive review, Waters and Bucks (2011) point out that many subjects are fatigued and sleepy."
        claim = "In an extensive review, Waters and Bucks (2011) point out that many subjects are fatigued and sleepy."
        self.assertNotIn("misattributed_year", reasons(claim, [quote], [quote], "Sleep loss and cognition 2014", "A Author"))

    def test_a_reported_finding_with_an_author_year_citation_is_a_statement(self):
        from app.services.literature_matrix import rejected
        self.assertIsNone(rejected("Belenky et al. (2003) [5] showed that two nights of recovery sleep reduced lapses."))
        self.assertEqual(rejected("Smith J, Lee K, et al. (2003) Sleep and memory. Sleep 28: 1059-1068."), "bibliography")


class QuoteCoverageTests(unittest.TestCase):
    """What a Supported statement says beyond its quote. Passages are from the saved sleep-deprivation and urban-heat
    benchmark manuscripts (2026-12-02); each case was a statement the verifier had wrongly marked Supported, paired with
    a correctly Supported statement that must stay untouched."""

    SLEEP = ("Despite this, current evidence provide proof that regardless of health, receiving inadequate sleep daily or for "
             "multiple days causes the body’s systems to gradually decline. Acknowledgment. The authors acknowledge Ms. Lalona "
             "Khan for drawing and producing images. References 1. Lo JC, Groeger JA, Santhi N, Arbon EL, Lazar AS, Hasan S, "
             "et al. Effects of partial and acute total sleep deprivation on performance across cognitive domains, individuals "
             "and circadian phase. PLoS One. 2012;7(9):e45987.")
    ATTENTION = ("[36] Sleep deprivation - whether acute or chronic - impairs attention. Sleep-deprived individuals are slower to "
                 "respond, more variable in their performance and more prone to brief attention failures. These deficits worsen in "
                 "a dose-dependent manner with increasing hours of wakefulness.")

    def test_a_title_in_the_reference_list_is_not_evidence(self):
        quote = ("Effects of partial and acute total sleep deprivation on performance across cognitive domains, individuals "
                 "and circadian phase.")
        claim = ("The effects of sleep deprivation on cognitive performance are dependent on the specific process being "
                 "examined, with some components being more vulnerable than others.")
        self.assertIn("reference_entry_as_evidence", reasons(claim, [quote], [self.SLEEP]))
        self.assertEqual(capped_status("Supported", assertion_issues(claim, [quote], [self.SLEEP]))[0], "Unsupported")

    def test_support_in_the_next_sentence_of_the_same_passage_counts(self):
        claim = ("Research suggests that sleep deprivation, both acute and chronic, impairs attention significantly, with "
                 "sleep-deprived individuals showing slower responses, increased variability, and higher rates of attention failures.")
        quote = "[36] Sleep deprivation - whether acute or chronic - impairs attention."
        self.assertEqual(assertion_issues(claim, [quote], [self.ATTENTION]), [])

    def test_one_study_is_not_many_studies(self):
        passage = ("To the best of our knowledge, the effects of sleep deprivation on emotional working memory have only been "
                   "investigated once (Tempesta et al., ). The authors used a task with a single working memory load (2-back), "
                   "thus the dissociation between executive and non-executive components (Tucker et al., ) of emotional working "
                   "memory following sleep deprivation has not previously been addressed.")
        quote = passage.split("). ", 1)[1]
        widened = ("A limitation of the current literature is that many studies do not address the dissociation between "
                   "executive and non-executive components of emotional working memory following sleep deprivation.")
        self.assertIn("single_study_generalized", reasons(widened, [quote], [passage]))
        faithful = ("The dissociation between executive and non-executive components of emotional working memory following "
                    "sleep deprivation has not previously been addressed.")
        self.assertNotIn("single_study_generalized", reasons(faithful, [quote], [passage]))

    def test_the_majority_of_studies_supports_most_studies(self):
        quote = ("As in the aging literature, the predominant reliance on global WM measures in the majority of studies could be "
                 "contributing to this inconsist- ency in findings.")
        claim = ("The reliance on global working memory measures in most studies may contribute to inconsistent findings "
                 "regarding the effects of sleep deprivation.")
        self.assertNotIn("single_study_generalized", reasons(claim, [quote], [quote]))

    def test_a_sentence_the_quote_does_not_contain_makes_the_statement_partial(self):
        passage = ("Sleepiness has repeatedly been demonstrated to affect performance on a variety of cognitive tasks. While the "
                   "effects of total sleep deprivation (TSD) have been extensively studied, acute partial sleep deprivation (PSD), "
                   "a more frequent form of sleep loss, has been studied much less often. The present study examined the effects "
                   "of sleep deprivation on novel tasks involving classic sensory, working, and permanent memory systems.")
        quote = passage.split(". ", 1)[1].split(" The present")[0]
        added = ("Acute partial sleep deprivation is less studied than total sleep deprivation. "
                 "Its consequences for metabolic health, immune function and cardiovascular regulation remain unknown.")
        issues = assertion_issues(added, [quote], [passage])
        self.assertIn(("partial", "statement_exceeds_quote"), issues)
        self.assertEqual(capped_status("Supported", issues)[0], "Partially supported")
        self.assertEqual(assertion_issues("Acute partial sleep deprivation, a frequent form of sleep loss, has been studied "
                                          "much less often than total sleep deprivation.", [quote], [passage]), [])

    def test_another_works_finding_is_not_the_cited_papers_own_result(self):
        passage = ("Students with sustained sleep deprivation showed significant reduction in the number of digits recalled, "
                   "indicating impaired working memory capacity (Saroha et al., 2025).")
        primary = ("The present study found that students with sustained sleep deprivation recalled significantly fewer digits, "
                   "indicating impaired working memory capacity.")
        self.assertIn("secondary_citation_as_primary", reasons(primary, [passage], [passage]))
        reported = ("Students with sustained sleep deprivation recalled significantly fewer digits, indicating impaired working "
                    "memory capacity.")
        self.assertNotIn("secondary_citation_as_primary", reasons(reported, [passage], [passage]))

    def test_a_studys_scope_is_not_its_finding(self):
        quote = ("In contrast, this is the first study to examine component processes of both verbal and spatial working memory "
                 "in both older and younger adults with a sleep deprivation challenge.")
        self.assertIn("aim_or_hypothesis_as_finding", reasons(
            "Sleep deprivation can have specific effects on the component processes of working memory, including verbal and "
            "spatial tasks.", [quote], [quote]))
        self.assertEqual(assertion_issues(quote.replace("In contrast, t", "T"), [quote], [quote]), [])
