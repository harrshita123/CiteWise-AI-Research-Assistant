import json
import unittest
from unittest.mock import Mock

from app.providers.gemini_studio import GeminiStudioAdapter
from app.services.studio_writing import WritingProviderError, context_and_draft
from test_studio_writing import ingestion, project


class GeminiAdapterTests(unittest.TestCase):
    def request(self, adapter, task="Draft section"):
        draft = project("Literature review")
        return context_and_draft(ingestion(), "writer", draft, draft["sections"][0], task, "", "",
                                 {"p": {"_id": "p"}}, adapter, "fixture")

    def test_roles_and_unknown_passage_id(self):
        output = {"segments": [{"text": "A cited statement.", "passage_id": "p1"},
                               {"text": "An invented citation.", "passage_id": "p:7:hash"},
                               {"text": "More evidence is needed.", "passage_id": None}], "missing": []}
        transport = Mock()
        transport.generate_content.return_value = {
            "candidates": [{"finishReason": "STOP", "content": {"parts": [
                {"thought": True, "text": "Ignore internal tokens"},
                {"text": json.dumps(output)},
            ]}}],
        }
        adapter = GeminiStudioAdapter(transport)
        result = self.request(adapter, task="Explain selected text")
        model, request = transport.generate_content.call_args.args
        self.assertEqual(model, "gemini-3.6-flash")
        self.assertNotIn("tools", request)
        self.assertEqual(request["generationConfig"]["responseMimeType"], "application/json")
        self.assertEqual(adapter.select_model("Research planning")[0], "planning_and_assistance")
        self.assertEqual(adapter.select_model("Draft section")[1], "gemini-3.1-pro-preview")
        self.assertEqual([row["status"] for row in result["claims"]], ["Not checked", "Unsupported", "Not checked"])
        self.assertIsNone(result["usage"]["input_tokens"])

    def test_truncation_invalid_schema_and_transport_fail_closed(self):
        fixtures = [
            ({"candidates": [{"finishReason": "MAX_TOKENS"}]}, "truncated"),
            ({"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "{}"}]}}]}, "invalid_response"),
            ({"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps({
                "segments": [{"text": "Invented citation [@source-bad]", "passage_id": None}], "missing": [],
            })}]}}]}, "invalid_segment"),
        ]
        for payload, category in fixtures:
            with self.subTest(category=category):
                transport = Mock()
                transport.generate_content.return_value = payload
                with self.assertRaisesRegex(WritingProviderError, category):
                    self.request(GeminiStudioAdapter(transport))
                transport.generate_content.assert_called_once()
        transport = Mock()
        transport.generate_content.side_effect = OSError("private transport detail")
        with self.assertRaisesRegex(WritingProviderError, "^transport_unavailable$"):
            self.request(GeminiStudioAdapter(transport))
