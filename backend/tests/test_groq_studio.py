import json
import os
import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace
from uuid import uuid4

from pymongo import AsyncMongoClient
from starlette.concurrency import run_in_threadpool

from app.providers.groq_studio import MODEL, GroqRESTTransport, GroqStudioError, strict_schema
from app.repositories.gemini_budget import BudgetLimits, GeminiAdmissionError, GeminiBudget
from app.services.orchestra_agents import OrchestraAgents, VerificationResult
from app.services.studio_model_runtime import StudioModelRuntime
from app.services.studio_writing import WritingProviderError


def groq_reply(content, reason="stop"):
    return {"choices": [{"message": {"content": json.dumps(content)}, "finish_reason": reason}],
            "usage": {"prompt_tokens": 320, "completion_tokens": 90, "total_tokens": 410,
                      "completion_tokens_details": {"reasoning_tokens": 30}}}


class GroqTransportTests(unittest.TestCase):
    def test_preflight_and_strict_wire_use_only_the_free_model(self):
        transport = GroqRESTTransport("secret-fixture", 8000, free_confirmed=True)
        with patch.object(transport, "_request", side_effect=[({"data": [{"id": MODEL, "active": True}]}, {}),
                   (groq_reply({"reviews": []}), {"x-ratelimit-limit-tokens": "8000"})]) as upstream:
            self.assertFalse(transport.ready)
            transport.preflight()
            agents = OrchestraAgents(transport)
            self.assertEqual(agents.run("verify", {"claims": [], "passages": []}, "test"), {"reviews": []})
        metadata, request = upstream.call_args_list
        self.assertEqual(metadata.args, ("GET", "models"))
        self.assertEqual(request.args[:2], ("POST", "chat/completions"))
        body = request.args[2]
        self.assertEqual(body["model"], MODEL)
        self.assertEqual(body["reasoning_effort"], "low")
        self.assertNotIn("tools", body)
        self.assertTrue(body["response_format"]["json_schema"]["strict"])
        schema = strict_schema(VerificationResult.model_json_schema())
        row = schema["properties"]["reviews"]["items"]
        self.assertEqual(set(row["required"]), set(row["properties"]))
        self.assertFalse(row["additionalProperties"])
        self.assertEqual(agents.usage["input_tokens"], 320)
        self.assertEqual(agents.usage["output_tokens"], 60)
        self.assertEqual(agents.usage["reasoning_tokens"], 30)
        self.assertEqual(agents.usage["rate_limits"]["x-ratelimit-limit-tokens"], 8000)

    def test_missing_confirmation_blocks_network_and_truncated_output_fails_closed(self):
        transport = GroqRESTTransport("fixture", 8000)
        with patch.object(transport, "_request") as send:
            with self.assertRaisesRegex(GroqStudioError, "free_account_not_confirmed"):
                transport.preflight()
            send.assert_not_called()
        transport.ready = True
        with patch.object(transport, "_request", return_value=(groq_reply({"segments": []}, "length"), {})):
            with self.assertRaisesRegex(WritingProviderError, "truncated"):
                OrchestraAgents(transport).run("literature", {"citation_bank": {}}, "test")

    def test_actual_request_is_compacted_and_preserves_evidence_ids(self):
        transport = GroqRESTTransport("fixture", 8000)
        payload = {"systemInstruction": {"parts": [{"text": "a" * 2000}]},
                   "contents": [{"parts": [{"text": json.dumps({"passages": [
                       {"id": f"p{i}", "text": "a" * 800} for i in range(5)], "draft": "x" * 6000})}]}],
                   "generationConfig": {"responseJsonSchema": {"type": "object"}, "maxOutputTokens": 3000}}
        wire, input_tokens, output_tokens = transport.prepare(payload)
        passages = json.loads(wire["messages"][1]["content"])["passages"]
        self.assertEqual([row["id"] for row in passages], ["p0", "p1", "p2", "p3", "p4"])
        self.assertLessEqual(input_tokens + output_tokens, 8000)


class ImmediateStudioTests(unittest.IsolatedAsyncioTestCase):
    async def test_accounted_request_applies_shared_cooldown_and_counts_failed_dispatch(self):
        ledger = SimpleNamespace(admit=AsyncMock(return_value="attempt"), settle=AsyncMock())
        transport = GroqRESTTransport("fixture", 8000)
        transport.ready = True
        scoped = StudioModelRuntime(transport, ledger).scoped("operation")
        payload = {"systemInstruction": {"parts": [{"text": "fixture"}]}, "contents": [{"parts": [{"text": "{}"}]}],
                   "generationConfig": {"responseJsonSchema": {"type": "object"}, "maxOutputTokens": 250}}
        with patch.object(transport, "_request", side_effect=GroqStudioError("provider_http_error", 429, 75, True)) as call:
            with self.assertRaisesRegex(WritingProviderError, "provider_rate_limited"):
                await run_in_threadpool(scoped.generate_content, MODEL, payload)
            call.assert_called_once()
        self.assertEqual(scoped.dispatches, 1)
        self.assertIsNotNone(ledger.settle.await_args.args[3])
        self.assertTrue(ledger.settle.await_args.kwargs["dispatched"])


@unittest.skipUnless(os.getenv("ORCHESTRA_TEST_MONGO", "").startswith("mongodb://127.0.0.1:"), "isolated MongoDB required")
class SharedGroqBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_combined_free_tokens_and_zero_paid_reservations(self):
        async with AsyncMongoClient(os.environ["ORCHESTRA_TEST_MONGO"]) as client:
            name = "groq_studio_test_" + uuid4().hex
            try:
                collection = client[name]["ledger"]
                budget = GeminiBudget(collection, "free-test", BudgetLimits(3, 3, 8000, 12000, 0),
                                      combined_minute=True, free_only=True)
                attempt = await budget.admit(MODEL, 6200, 1300)
                with self.assertRaisesRegex(GeminiAdmissionError, "provider_rate_wait"):
                    await budget.admit(MODEL, 500, 100)
                await budget.settle(attempt, MODEL, {"input_tokens": 1500, "total_tokens": 1700})
                row = (await collection.find_one({"_id": "free-test"}))["attempts"][0]
                self.assertEqual((row["tokens"], row["minute_tokens"], row["cost"]), (1700, 7500, 0))
            finally:
                await client.drop_database(name)
