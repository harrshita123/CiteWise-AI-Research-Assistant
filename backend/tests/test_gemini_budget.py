import asyncio
from datetime import timedelta
import os
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from pymongo import AsyncMongoClient

from app.providers.gemini_transport import GeminiRESTTransport, GeminiTransportError, MODELS, cost_micros, structured_schema
from app.repositories.gemini_budget import BudgetLimits, GeminiAdmissionError, GeminiBudget, OUTPUT_RESERVATION
from app.repositories.orchestra_runs import now
from app.repositories.orchestra_runs import OrchestraRunRepository
from app.services.orchestra_agents import DraftResult, OrchestraAgents, VerificationResult
from app.services.orchestra_runs import dispatch


class TransportTests(unittest.TestCase):
    def test_wire_schema_is_bounded_and_live_transport_defaults_off(self):
        with patch("app.providers.gemini_transport.requests.Session") as connection:
            with self.assertRaises(GeminiTransportError):
                GeminiRESTTransport("fixture").generate_content(MODELS.flash, {})
        connection.assert_not_called()
        schema = structured_schema(DraftResult.model_json_schema())
        self.assertNotIn("$defs", schema)
        segment = schema["properties"]["segments"]["items"]
        self.assertFalse(segment["additionalProperties"])
        self.assertNotIn("maxLength", segment["properties"]["text"])
        verify = structured_schema(VerificationResult.model_json_schema())
        self.assertEqual(verify["properties"]["reviews"]["items"]["properties"]["source_id"]["type"], ["string", "null"])

    def test_one_post_sanitizes_rejection_and_honors_retry_after(self):
        payload = {"systemInstruction": {}, "contents": [], "tools": ["ignored"],
                   "generationConfig": {"responseJsonSchema": {"type": "object"}, "maxOutputTokens": 400}}
        with patch("app.providers.gemini_transport.requests.Session") as maker:
            session = maker.return_value.__enter__.return_value
            response = session.post.return_value.__enter__.return_value
            response.status_code = 429
            response.headers = {"Retry-After": "97"}
            with self.assertRaises(GeminiTransportError) as raised:
                GeminiRESTTransport("fixture", live_approved=True).generate_content(MODELS.flash, payload)
            url, = session.post.call_args.args
            self.assertNotIn("fixture", url)
            self.assertNotIn("tools", session.post.call_args.kwargs["json"])
            self.assertEqual(raised.exception.retry_after, 97)
            self.assertEqual(raised.exception.status_code, 429)
            session.post.assert_called_once()
            response.iter_content.assert_not_called()


class CacheDispatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_cache_hit_performs_no_admission_and_source_changes_miss(self):
        transport = Mock()
        agents = OrchestraAgents(transport)
        agents.cache = Mock(fetch=AsyncMock(side_effect=[{"segments": [], "missing": []}, None]))
        agents.budget = Mock(admit=AsyncMock(return_value="a"), settle=AsyncMock())
        store = Mock(reserve=AsyncMock(return_value=True))
        job = {"_id": "job", "owner": "owner", "project": "project", "source_versions": {"paper": "v1"}}
        payload = {"citation_bank": {}}
        await dispatch(store, job, agents, "section", payload)
        store.reserve.assert_not_called()
        transport.generate_content.assert_not_called()
        transport.generate_content.return_value = {"candidates": [{"finishReason": "STOP",
            "content": {"parts": [{"text": '{"segments":[],"missing":[]}'}]}}]}
        await dispatch(store, {**job, "source_versions": {"paper": "v2"}}, agents, "section", payload)
        self.assertNotEqual(*[item.args[0] for item in agents.cache.fetch.call_args_list])
        self.assertEqual(agents.usage["dispatch_count"], 1)
        agents.budget.settle.assert_awaited_once()
        transport.generate_content.assert_called_once()


@unittest.skipUnless(os.getenv("ORCHESTRA_TEST_MONGO", "").startswith("mongodb://127.0.0.1:"), "requires isolated loopback MongoDB")
class SharedBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_workers_share_limits_cooldown_and_settlement(self):
        async with AsyncMongoClient(os.environ["ORCHESTRA_TEST_MONGO"]) as client:
            name = "gemini_budget_test_" + uuid4().hex
            try:
                collection = client[name]["ledger"]
                limits = BudgetLimits(2, 3, 1700, 200_000, 2_000_000)
                workers = [GeminiBudget(collection, "cloud-project", limits) for _ in range(8)]
                results = await asyncio.gather(*(worker.admit(MODELS.flash, 500) for worker in workers), return_exceptions=True)
                admitted = [value for value in results if isinstance(value, str)]
                self.assertEqual(len(admitted), 2)
                self.assertTrue(all(isinstance(value, GeminiAdmissionError) for value in results if value not in admitted))
                until = now() + timedelta(seconds=90)
                await workers[0].settle(admitted[0], MODELS.flash, {"input_tokens": 100, "total_tokens": 200}, until)
                with self.assertRaisesRegex(GeminiAdmissionError, "provider_cooldown"):
                    await workers[1].admit(MODELS.drafting, 500)
                await workers[0].settle(admitted[1], MODELS.flash, {"http_status": 503})
                attempts = {item["id"]: item for item in (await collection.find_one({"_id": "cloud-project"}))["attempts"]}
                self.assertEqual(attempts[admitted[0]]["cost"], cost_micros(MODELS.flash, 100, 100))
                self.assertEqual(attempts[admitted[1]]["tokens"], 500 + OUTPUT_RESERVATION)
                self.assertNotIn("api_key", str(attempts))
                self.assertIsInstance(await GeminiBudget(collection, "different-project", limits).admit(MODELS.flash, 500), str)
                cost = cost_micros(MODELS.drafting, 500, OUTPUT_RESERVATION)
                spending = GeminiBudget(collection, "cost-limited", BudgetLimits(10, 10, 5000, 300_000, cost))
                first = await spending.admit(MODELS.drafting, 500)
                with self.assertRaisesRegex(GeminiAdmissionError, "provider_budget_exhausted") as exhausted:
                    await spending.admit(MODELS.drafting, 500)
                self.assertGreater(exhausted.exception.retry_at, now())
                await spending.settle(first, MODELS.drafting, {}, dispatched=False)
                self.assertIsInstance(await spending.admit(MODELS.drafting, 500), str)
            finally:
                await client.drop_database(name)

    async def test_retry_defers_the_same_cursor_and_keeps_admitted_usage(self):
        async with AsyncMongoClient(os.environ["ORCHESTRA_TEST_MONGO"]) as client:
            name = "gemini_retry_test_" + uuid4().hex
            try:
                store = OrchestraRunRepository(client[name]["runs"])
                await store.create({"_id": "job", "owner": "owner", "project": "p", "status": "pending",
                                    "cursor": 2, "created": now(), "dispatches": 1, "reserved_tokens": 300})
                job = await store.claim("first", True)
                self.assertTrue(await store.defer(job, "provider_busy", now() + timedelta(minutes=2), provider_retry=True))
                self.assertIsNone(await store.claim("too_early", True))
                await store.collection.update_one({"_id": "job"}, {"$set": {"ready_at": now() - timedelta(seconds=1)}})
                resumed = await store.claim("resumed", True)
                self.assertEqual((resumed["cursor"], resumed["dispatches"], resumed["reserved_tokens"], resumed["step_retries"]),
                                 (2, 1, 300, 1))
            finally:
                await client.drop_database(name)
