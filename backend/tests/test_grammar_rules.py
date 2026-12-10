"""Offline Grammar Check: known errors are corrected, correct research writing is left alone. No model."""
import unittest

from app.services import refinement as r
from app.services.grammar_rules import spelling_available


def corrected(text):
    out, cursor = "", 0
    for row in r.local_suggestions(text):
        if row["replacement"] is None or row["start"] < cursor:
            continue
        out += text[cursor:row["start"]] + row["replacement"]
        cursor = row["end"]
    return out + text[cursor:]


class GrammarRuleTests(unittest.TestCase):
    def test_known_errors_are_corrected(self):
        self.assertTrue(spelling_available())
        for wrong, right in [("This study examine different LLMs.", "This study examines different LLMs."),
                             ("The the results are significant.", "The results are significant."),
                             ("The results shows an improvement.", "The results show an improvement."),
                             ("This reasearch compares different models.", "This research compares different models."),
                             ("The model was trained.The results were recorded.", "The model was trained. The results were recorded."),
                             ("The researchers has evaluated the model.", "The researchers have evaluated the model."),
                             ("A study comapring different models.", "A study comparing different models."),
                             ("The model can improves recall.", "The model can improve recall."),
                             ("It does not shows a difference.", "It does not show a difference."),
                             ("The trial has evaluate adherence.", "The trial has evaluated adherence."),
                             ("They is consistent with earlier work.", "They are consistent with earlier work."),
                             ("This finding suggest a trend.", "This finding suggests a trend."),
                             ("We should of measured it again.", "We should have measured it again.")]:
            with self.subTest(wrong):
                self.assertEqual(corrected(wrong), right)

    def test_the_reported_production_sentence_and_protected_acronym_plurals(self):
        self.assertEqual(corrected("This review examines published evidence on comparing different LLM and cost effectiveness for a specific task."),
                         "This review examines published evidence on comparing different LLMs and cost-effectiveness for a specific task.")
        self.assertEqual(corrected("This reasearch compares different LLM."), "This research compares different LLMs.")
        self.assertEqual(corrected("The the results shows an improvement."), "The results show an improvement.")
        for text in ["We compared different LLM providers.", "It used several GB of memory.", "Different AI and ML methods were used."]:
            self.assertEqual(corrected(text), text)
        # The acronym itself is unchanged: protection still counts it.
        self.assertEqual(r.protected_changes("different LLM and", "different LLMs and"), [])

    def test_countable_plurals_take_fewer(self):
        # Live: the AI check proposed "less studies" -> "less study"; the rule gives the right correction.
        self.assertEqual(corrected("There was less studies on domain tasks."), "There was fewer studies on domain tasks.")
        self.assertEqual(corrected("It took less hours than before."), "It took fewer hours than before.")
        for text in ["This is less serious than expected.", "We used less data and less energy.", "It costs less than 10% of that."]:
            self.assertEqual(corrected(text), text)

    def test_overlapping_corrections_finish_on_check_again(self):
        once = corrected("We measured it ,, again.")
        self.assertEqual(corrected(once), "We measured it, again.")

    def test_correct_research_writing_is_not_changed(self):
        for text in ["The performance of the models shows a consistent gain.",
                     "Microplastics are present in sediments.",
                     "We analysed randomised trials of behaviour and modelling in organisations.",
                     "Heteroaggregation, preprocessing and hyperparameters were tuned for multimodal tokenization.",
                     "LoRA and QLoRA reduce GPU memory by 65% (Hu et al., 2021) [3].",
                     "(i) dissecting the retrieval targets and (ii) ranking them.",
                     "The confounders and covariates were selected a priori.",
                     "The aim is to examine whether the results remain stable.",
                     "Let the model generate ten candidates.",
                     "These data suggest that adherence may decline over time.",
                     "The analysis shows that the series is stationary.",
                     "Each participant received a pedometer; the participants were followed for 3 years."]:
            with self.subTest(text):
                self.assertEqual(corrected(text), text)
                self.assertFalse([row for row in r.local_suggestions(text) if row["severity"] == "error"])

    def test_protected_content_is_never_corrected(self):
        text = "The GPT-4o-mini modle and Smith et al. (2020) report 33 minutes."
        rows = r.local_suggestions(text, ["modle"])
        self.assertFalse([row for row in rows if row["original"] == "modle"])

    def test_every_correction_has_a_plain_explanation(self):
        for row in r.local_suggestions("This study examine teh results.The results shows gains."):
            self.assertTrue(row["explanation"]) and self.assertLess(len(row["explanation"]), 120)


if __name__ == "__main__":
    unittest.main()
