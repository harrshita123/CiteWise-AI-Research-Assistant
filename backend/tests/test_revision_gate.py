"""Quality-preserving acceptance gate for originality revisions."""
import unittest

from app.services.revision_gate import assess, number_present, numbers, preserve_list, terms

S = "methods"
BEFORE = ("LoRA reduces trainable parameters by 10,000 times compared with full fine-tuning of GPT-3. "
          "QLoRA reaches 99.3% of ChatGPT performance after 24 hours of training on one GPU. "
          "Prefix-tuning updates 0.1% of parameters while keeping the language model frozen.")
CLAIMS = [
    {"sectionId": S, "status": "Supported", "sourceId": "hu", "passageIds": ["p1"],
     "text": "LoRA reduces trainable parameters by 10,000 times compared with full fine-tuning of GPT-3."},
    {"sectionId": S, "status": "Supported", "sourceId": "dettmers", "passageIds": ["p2"],
     "text": "QLoRA reaches 99.3% of ChatGPT performance after 24 hours of training on one GPU."},
    {"sectionId": S, "status": "Partially supported", "sourceId": "li",
     "text": "Prefix-tuning updates 0.1% of parameters while keeping the language model frozen."},
]
GOOD = ("Compared with full fine-tuning of GPT-3, low-rank adaptation (LoRA) needs 10,000 times fewer trainable parameters. "
        "Training QLoRA for 24 hours on a single GPU reached 99.3% of ChatGPT's performance. "
        "With the language model frozen, Prefix-tuning changes only 0.1% of the parameters.")
GOOD_CLAIMS = [
    {"sectionId": S, "status": "Supported", "sourceId": "hu", "text": GOOD.split(". ")[0] + "."},
    {"sectionId": S, "status": "Supported", "sourceId": "dettmers", "text": GOOD.split(". ")[1] + "."},
    {"sectionId": S, "status": "Partially supported", "sourceId": "li", "text": GOOD.split(". ")[2]},
]


class GateTests(unittest.TestCase):
    def test_a_faithful_synthesis_with_every_fact_is_accepted(self):
        result = assess(S, BEFORE, CLAIMS, GOOD, GOOD_CLAIMS)
        self.assertTrue(result["accepted"], result)
        self.assertEqual(result["checks"]["numbers"]["missing"], 0)

    def test_losing_supported_statements_is_rejected_even_if_the_text_is_original(self):
        # The observed case: Existing Methods went from five fully supported statements to one.
        short = GOOD.split(". ")[0] + "."
        result = assess(S, BEFORE, CLAIMS, short, GOOD_CLAIMS[:1])
        self.assertFalse(result["accepted"])
        self.assertIn("supported_claims", result["failed"])
        self.assertEqual(result["checks"]["supported_claims"]["supported_after"], 1)

    def test_lost_numbers_and_units_reject_the_revision(self):
        changed = GOOD.replace("99.3%", "almost all").replace("24 hours", "a day")
        claims = [{**row, "text": row["text"].replace("99.3%", "almost all").replace("24 hours", "a day")} for row in GOOD_CLAIMS]
        result = assess(S, BEFORE, CLAIMS, changed, claims)
        self.assertFalse(result["accepted"])
        self.assertIn("numbers", result["failed"])
        self.assertIn("99.3%", result["lost"]["numbers"])

    def test_lost_method_terms_and_attribution_reject_the_revision(self):
        vague = ("Compared with full fine-tuning, one adaptation method needs 10,000 times fewer trainable parameters. "
                 "Another reached 99.3% of the reference performance after 24 hours on one GPU. "
                 "A third changes only 0.1% of the parameters with the language model frozen.")
        claims = [{"sectionId": S, "status": "Supported", "sourceId": "hu", "text": part.strip() + ("" if part.endswith(".") else ".")}
                  for part in vague.split(". ")]
        result = assess(S, BEFORE, CLAIMS, vague, claims)
        self.assertFalse(result["accepted"])
        self.assertIn("method_terms", result["failed"])
        self.assertIn("attribution", result["failed"])
        self.assertTrue({"lora", "qlora", "prefix-tuning"} <= set(result["lost"]["terms"]))

    def test_an_emptied_section_always_fails(self):
        result = assess(S, BEFORE, CLAIMS, "", [])
        self.assertFalse(result["accepted"])
        self.assertIn("completeness", result["failed"])

    def test_shortened_abstract_that_drops_a_supported_finding_fails(self):
        # The observed case: 101 -> 64 words with three supported statements reduced to two.
        result = assess(S, BEFORE, CLAIMS, " ".join(GOOD.split(". ")[:2]) + ".", GOOD_CLAIMS[:2])
        self.assertFalse(result["accepted"])

    def test_meaning_check_uses_local_embeddings_when_available(self):
        def embed(texts):  # first three are the earlier findings; the revision covers only the first
            return [[1.0, 0.0], [0.0, 1.0], [0.0, 1.0]] + [[1.0, 0.0] for _ in texts[3:]]
        result = assess(S, BEFORE, CLAIMS, GOOD, GOOD_CLAIMS, embed=embed)
        self.assertFalse(result["checks"]["meaning"]["passed"])
        self.assertEqual(result["checks"]["meaning"]["covered"], 1)

    def test_copied_wording_is_not_kept_just_to_keep_length(self):
        # Keeping the copied text unchanged passes the information checks; originality is judged by the recheck.
        self.assertTrue(assess(S, BEFORE, CLAIMS, BEFORE, CLAIMS)["accepted"])

    def test_number_and_term_extraction(self):
        self.assertTrue({"10000x", "99.3%", "24h", "0.1%"} <= numbers(BEFORE))
        self.assertIn("98-99%", numbers("about 98-99% of performance"))
        self.assertIn("qlora", terms(BEFORE))
        self.assertNotIn("long-term", terms("long-term outcomes"))

    def test_numeric_checks_require_the_whole_value_and_matching_unit(self):
        self.assertTrue(number_present("24h", "The duration was 24 hours."))
        self.assertFalse(number_present("24h", "The duration was 124 hours."))
        self.assertFalse(number_present("24h", "The duration was 24 days."))
        self.assertFalse(number_present("-24mg", "The difference was 24 mg."))

    def test_preserve_list_is_bounded_and_puts_supported_first(self):
        rows = preserve_list(BEFORE, list(reversed(CLAIMS)), S, limit=2)
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row["text"] in BEFORE for row in rows))
        self.assertEqual({row["source_id"] for row in rows}, {"hu", "dettmers"})  # fully supported findings come first


if __name__ == "__main__":
    unittest.main()
