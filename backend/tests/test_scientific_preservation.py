"""Rewrites must not add relationships or drop conditions the text states. Exact cases from the live evaluation with
qwen3:4b-instruct, and equivalent legitimate rewrites that must still pass. No model."""
import unittest

from app.services import refinement as r


def codes(before, after, mode="academic"):
    segments, table, _ = r.prepare(before, 0, len(before))
    masked_after = after
    for token, value in sorted(table.items(), key=lambda row: -len(row[1])):
        masked_after = masked_after.replace(value, token, 1)
    return {row["code"] for row in r.check_segment(segments[0], masked_after, mode, "balanced", table)}


class ScientificPreservationTests(unittest.TestCase):
    def test_live_failures_are_now_refused(self):
        # Academic added "non-linear and context-dependent" to "these factors may interact".
        self.assertIn("relationship_added", codes(
            "Latency requirements, privacy constraints and the cost of errors also affect which model is appropriate, and these factors may "
            "interact in ways that published benchmarks do not capture.",
            "Latency constraints, privacy limitations, and the financial implications of error propagation collectively shape the selection of "
            "an appropriate model; these factors may interact in non-linear and context-dependent ways that are not adequately represented in "
            "existing benchmark evaluations."))
        # Academic turned "grows with" into a "proportional increase".
        self.assertIn("relationship_added", codes(
            "Data volume matters because inference cost grows with the number of tokens processed.",
            "Data volume exerts a significant impact due to the proportional increase in inference cost as the number of tokens processed escalates."))
        # Shorten removed the condition "in aqueous environments".
        self.assertIn("condition_removed", codes(
            "Microplastics (MPs), though less dense than water, are frequently recovered from sediments in aqueous environments, indicating they "
            "can cross the buoyancy barrier.",
            "Microplastics (MPs), though less dense than water, are frequently recovered from sediments, indicating they can cross the buoyancy "
            "barrier.", mode="shorten"))

    def test_equivalent_rewrites_still_pass(self):
        for before, after, mode in [
            ("Latency requirements, privacy constraints and the cost of errors also affect which model is appropriate, and these factors may "
             "interact in ways that published benchmarks do not capture.",
             "Latency requirements, privacy constraints and the cost of errors all influence which model is appropriate, and these factors may "
             "interact in ways that published benchmarks do not capture.", "standard"),
            ("Data volume matters because inference cost grows with the number of tokens processed.",
             "Data volume is important because inference cost increases with the number of tokens processed.", "academic"),
            ("Microplastics (MPs), though less dense than water, are frequently recovered from sediments in aqueous environments, indicating they "
             "can cross the buoyancy barrier.",
             "Although less dense than water, microplastics (MPs) are often recovered from sediments in aqueous environments, so they can cross "
             "the buoyancy barrier.", "shorten"),
            ("Retention increased in aqueous environments.", "Retention increased in water environments.", "simplify"),
            ("Walking helped in older adults.", "Walking helped older adults.", "shorten"),
            ("In addition, the effect was small.", "The effect was also small.", "shorten"),
            ("Exposure was correlated with risk in the cohort.", "In the cohort, exposure correlated with risk.", "academic"),
        ]:
            with self.subTest(after):
                found = codes(before, after, mode)
                self.assertFalse(found & {"relationship_added", "condition_removed"}, found)

    def test_the_rules_are_general_across_domains(self):
        self.assertIn("condition_removed", codes("Enzyme activity fell under acidic conditions.", "Enzyme activity fell."))
        self.assertIn("condition_removed", codes("Symptoms improved among patients with mild asthma.", "Symptoms improved.", mode="shorten"))
        self.assertIn("relationship_added", codes("Income was associated with turnout.", "Income was causally linked to turnout."))
        self.assertIn("relationship_added", codes("Stress rose with load.", "Stress rose exponentially with load."))
        self.assertEqual(r.dropped_conditions("We looked at the data in a large and definitive trial.", "We examined data from a large trial."), [])


if __name__ == "__main__":
    unittest.main()
