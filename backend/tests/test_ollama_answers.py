"""Local Research Q&A provider: same prompts and schemas as the OpenRouter provider, loopback transport only."""
import json
import unittest
from unittest.mock import Mock, patch

from app.providers.answers import AnswerRateLimitError, Evidence, ExternalEvidence
from app.providers.ollama_admission import OllamaAdmission
from app.providers.ollama_answers import OllamaAnswerProvider
from app.providers.ollama_studio import OllamaRESTTransport, OllamaStudioError
from app.providers.openrouter_answers import OpenRouterAnswerProvider


def setUpModule():
    # These tests stub the model requests; the server check is covered in test_ollama_health.
    server = patch("app.providers.ollama_health.OllamaHealth.state", return_value="ready")
    server.start()
    unittest.addModuleCleanup(server.stop)


def ollama_reply(content, prompt=120, output=30, reason="stop"):
    response = Mock(status_code=200)
    response.json.return_value = {"model": "local-qa", "message": {"role": "assistant", "content": content},
                                  "done_reason": reason, "prompt_eval_count": prompt, "eval_count": output}
    return response


class OllamaAnswerProviderTests(unittest.TestCase):
    def test_numerical_verifier_distinguishes_attributed_methods_from_independent_confirmation(self):
        provider = OllamaAnswerProvider("http://127.0.0.1:11435", "qwen3:4b-instruct")
        evidence = [Evidence("c1", "The methods record 12 samples in each group.")]
        with patch.object(OpenRouterAnswerProvider, "_complete", return_value={"claims": [], "requirements": []}) as send:
            provider.verify_claims("How many samples did the authors record?", [], evidence)
        prompt = send.call_args.args[2]
        self.assertIn("primary methods or results passage", prompt)
        self.assertIn("preserves the reported group, quantity and unit", prompt)
        self.assertIn("independently confirmed or causal conclusion", prompt)

    def test_external_generation_keeps_complete_individually_cited_claims(self):
        from app.services.claim_verification import split_claims

        provider = OllamaAnswerProvider("http://127.0.0.1:11435", "qwen3:4b-instruct")
        result = {"pdf_claims": [], "external_claims": [
            {"sentence": "The trial reported 66 minutes/week of additional activity.", "source_ids": ["ext1"]},
            {"sentence": "The other measure was (95% CI", "source_ids": ["ext2"]},
        ]}
        sources = [ExternalEvidence("ext1", "Trial", "https://example.org/trial", "Trial excerpt"),
                   ExternalEvidence("ext2", "Other", "https://example.org/other", "Other excerpt")]
        with patch.object(provider, "_complete", return_value=result) as dispatch:
            answer = provider.generate_with_external("How much activity?", [], sources, "No measurement in the PDF.")
        self.assertEqual(answer.external_ids, ["ext1"])
        self.assertEqual(len(claims := split_claims(answer.pdf_text, answer.external_text)), 1)
        self.assertEqual(claims[0].cited_ids, ["ext1"])
        self.assertIn("66 minutes/week", claims[0].text)
        fields = dispatch.call_args.args[1]["properties"]
        self.assertEqual(fields["pdf_claims"]["maxItems"], 0)
        self.assertEqual(fields["external_claims"]["items"]["properties"]["source_ids"]["items"]["enum"], ["ext1", "ext2"])

    def test_only_a_loopback_server_is_accepted(self):
        with self.assertRaises(ValueError):
            OllamaAnswerProvider("http://10.0.0.5:11434", "local-qa")
        self.assertTrue(OllamaAnswerProvider("http://127.0.0.1:11434", "local-qa").available())

    def test_shared_prompt_and_schema_over_the_native_local_api(self):
        provider = OllamaAnswerProvider("http://127.0.0.1:11434", "local-qa", timeout=90, context_tokens=8192)
        evidence = [Evidence("e1", "Drip irrigation raised tomato yield by 18% in two field trials.")]
        with patch("app.providers.ollama_answers.requests.Session.post",
                   return_value=ollama_reply(json.dumps({"questions": ["How much did drip irrigation raise tomato yield?"]}))) as post:
            questions = provider.recommend_questions("pdf", "", evidence, 3)
        self.assertEqual(questions, ["How much did drip irrigation raise tomato yield?"])
        url, sent = post.call_args.args[0], post.call_args.kwargs["json"]
        self.assertEqual(url, "http://127.0.0.1:11434/api/chat")
        self.assertEqual((sent["model"], sent["think"], sent["stream"]), ("local-qa", False, False))
        self.assertEqual(sent["options"]["num_ctx"], 8192)
        self.assertEqual(sent["options"]["temperature"], 0)
        self.assertEqual(sent["format"]["required"], ["questions"])
        self.assertNotIn("provider", sent)  # no paid routing fields
        self.assertNotIn("headers", post.call_args.kwargs)  # no API key is sent anywhere
        self.assertIn("Every question must be answerable", sent["messages"][0]["content"])  # shared prompt

    def test_no_fallback_model_is_tried(self):
        provider = OllamaAnswerProvider("http://127.0.0.1:11434", "local-qa")
        route = provider.router.for_stage("citewise_answer")
        self.assertEqual((route.model, route.alternatives(require_zdr=False)), ("local-qa", ()))
        failure = Mock(status_code=500)
        failure.json.return_value = {"error": "model failed"}
        with patch("app.providers.ollama_answers.requests.Session.post", return_value=failure) as post:
            with self.assertRaises(Exception):
                provider.recommend_questions("pdf", "", [Evidence("e1", "Some evidence text here.")], 2)
        self.assertTrue(all(call.kwargs["json"]["model"] == "local-qa" for call in post.call_args_list))

    def test_qa_and_studio_share_admission_but_select_models_independently(self):
        admission = OllamaAdmission(1)
        url = "http://127.0.0.1:11435"
        qa = OllamaAnswerProvider(url, "local-qa", admission=admission)
        qa._raw_final = False
        studio = OllamaRESTTransport(base_url=url, model="local-studio", admission=admission)
        studio.ready = True
        self.assertEqual((studio.base_url, studio.model), (url, "local-studio"))
        with patch.object(qa, "_post_local") as qa_post, patch.object(studio, "_request") as studio_post:
            with admission.dispatch():
                with self.assertRaises(AnswerRateLimitError):
                    qa._send("chat/completions", {"model": "local-qa", "messages": []}, 5, {})
                with self.assertRaisesRegex(OllamaStudioError, "ollama_capacity"):
                    studio.generate_prepared({})
            with self.assertRaisesRegex(OllamaStudioError, "ollama_capacity"):
                studio.generate_prepared({})
        qa_post.assert_not_called()
        studio_post.assert_not_called()


class DeepSeekTemplateTests(unittest.TestCase):
    def test_thinking_template_gets_a_closed_empty_thinking_block(self):
        # Measured: with think=false this template still produced 400 thinking tokens and an empty answer.
        provider = OllamaAnswerProvider("http://127.0.0.1:11434", "local-qa")
        show = Mock(); show.json.return_value = {"template": "<｜User｜>{{ .Prompt }}<｜Assistant｜>"}
        generate = Mock(status_code=200)
        generate.json.return_value = {"model": "local-qa", "response": json.dumps({"questions": ["What was measured?"]}),
                                      "done_reason": "stop", "prompt_eval_count": 50, "eval_count": 9}
        with patch("app.providers.ollama_answers.requests.Session.post", side_effect=[show, generate]) as post:
            self.assertEqual(provider.recommend_questions("pdf", "", [Evidence("e1", "Step counts were measured <script>.")], 1),
                             ["What was measured?"])
        url, sent = post.call_args.args[0], post.call_args.kwargs["json"]
        self.assertEqual(url, "http://127.0.0.1:11434/api/generate")
        self.assertTrue(sent["raw"])
        self.assertTrue(sent["prompt"].endswith("<｜Assistant｜><think>\n\n</think>\n\n"))
        self.assertNotIn("<script>", sent["prompt"])  # untrusted text cannot open a delimiter
        self.assertEqual(sent["format"]["properties"]["questions"]["maxItems"], OllamaAnswerProvider.MAX_ITEMS)


class AssessmentQuoteTests(unittest.TestCase):
    def test_exact_repeats_of_a_quote_are_removed(self):
        provider = OllamaAnswerProvider("http://127.0.0.1:11434", "local-qa")
        provider._raw_final = False
        quote = "postal +627 (95% CI: 198-1,056)"
        reply = {"level": "sufficient", "missing_information": "", "supporting_quotes": [
            {"chunk_id": "c1-a", "quote": quote}, {"chunk_id": "c2-b", "quote": "nurse +670 steps per day"},
            {"chunk_id": "c1-a", "quote": "  postal +627 (95% CI: 198-1,056) "}]}
        with patch("app.providers.ollama_answers.requests.Session.post", return_value=ollama_reply(json.dumps(reply))):
            result = provider.assess("How many steps?", [Evidence("c1-a", quote), Evidence("c2-b", "nurse +670 steps per day")])
        self.assertEqual([q.quote.strip() for q in result.supporting_quotes], [quote, "nurse +670 steps per day"])
        self.assertEqual(result.chunk_ids, ["c1-a", "c2-b"])


class SchemaBoundTests(unittest.TestCase):
    def test_every_statement_can_be_assessed_while_quote_lists_stay_short(self):
        from app.providers.ollama_answers import OllamaAnswerProvider
        schema = {"type": "object", "properties": {"claims": {"type": "array", "items": {"type": "object", "properties": {
            "claim_id": {"type": "string"}, "supporting": {"type": "array", "items": {"type": "object", "properties": {
                "source_id": {"type": "string"}}}}}}}}}
        bounded = OllamaAnswerProvider._bounded(schema)
        claims = bounded["properties"]["claims"]
        self.assertEqual(claims["maxItems"], OllamaAnswerProvider.MAX_CLAIM_ITEMS)
        self.assertGreater(claims["maxItems"], 8)
        self.assertEqual(claims["items"]["properties"]["supporting"]["maxItems"], OllamaAnswerProvider.MAX_ITEMS)
