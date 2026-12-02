"""Test-only wire compatibility probe. This module is never imported by the app."""
import json
import unittest
from unittest.mock import AsyncMock, Mock

import anyio
import httpx

from app.repositories.gemini_budget import GeminiAdmissionError
from app.services.orchestra_agents import OrchestraAgents
from app.services.studio_model_runtime import StudioModelRuntime
from app.services.studio_writing import WritingProviderError


class FixtureError(RuntimeError):
    def __init__(self, status, retry_after=None, category="provider_transport_error"):
        self.status_code = status
        self.retry_after = retry_after
        self.category = category
        self.dispatched = True


class FixtureTransport:
    name = "DeepSeek fixture"
    model = "deepseek-flash"
    budget_version = "fixture-only"
    compact_context = False

    def __init__(self, client):
        self.client = client

    def prepare(self, payload):
        instruction = payload["systemInstruction"]["parts"][0]["text"]
        content = payload["contents"][0]["parts"][0]["text"]
        return {
            "model": self.model,
            "messages": [{"role": "system", "content": instruction + "\nReturn JSON."},
                         {"role": "user", "content": content}],
            "response_format": {"type": "json_object"},
            "thinking": {"type": "disabled"},
            "max_tokens": payload["generationConfig"]["maxOutputTokens"],
            "stream": False,
        }, 250, payload["generationConfig"]["maxOutputTokens"]

    def generate_prepared(self, body):
        response = self.client.post("/chat/completions", json=body)
        if response.status_code != 200:
            retry_after = response.headers.get("Retry-After")
            category = {402: "provider_balance_exhausted"}.get(response.status_code, "provider_http_error")
            raise FixtureError(response.status_code, int(retry_after) if retry_after else None, category)
        payload = response.json()
        choice, = payload["choices"]
        usage = payload["usage"]
        return {
            "candidates": [{
                "finishReason": {"stop": "STOP", "length": "MAX_TOKENS"}.get(choice["finish_reason"], "OTHER"),
                "content": {"parts": [{"text": choice["message"]["content"]}]},
            }],
            "usageMetadata": {
                "promptTokenCount": usage["prompt_tokens"],
                "candidatesTokenCount": usage["completion_tokens"],
                "totalTokenCount": usage["total_tokens"],
            },
        }


CONTEXT = {"claims": [{"claim_id": "c1", "text": "The assay used a control.", "passages": ["p1"]}],
           "passages": [{"id": "p1", "text": "The assay used a control."}]}
REVIEW = {"reviews": [{"claim_id": "c1", "status": "supported", "source_id": "p1", "quote": CONTEXT["passages"][0]["text"]}]}


def completion(content, finish="stop"):
    return {"choices": [{"message": {"content": content, "reasoning_content": "unused fixture thought"},
                         "finish_reason": finish}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}}


class HostedContractTests(unittest.IsolatedAsyncioTestCase):
    def scenario(self, response):
        def intercept(request):
            self.assertEqual(request.url.host, "deepseek.invalid")
            self.assertEqual(request.url.path, "/chat/completions")
            body = json.loads(request.content)
            self.requests.append(body)
            self.assertEqual(body["response_format"], {"type": "json_object"})
            self.assertFalse(body["stream"])
            self.assertIn("JSON", body["messages"][0]["content"])
            self.assertGreater(body["max_tokens"], 0)
            self.assertEqual(json.loads(body["messages"][1]["content"]), CONTEXT)
            return response

        self.requests = []
        client = httpx.Client(base_url="https://deepseek.invalid", transport=httpx.MockTransport(intercept), trust_env=False)
        self.addCleanup(client.close)
        ledger = Mock(admit=AsyncMock(return_value="reservation"), settle=AsyncMock())
        transport = StudioModelRuntime(FixtureTransport(client), ledger).scoped("fixture-operation")
        return OrchestraAgents(transport), ledger

    async def run_verify(self, agents):
        return await anyio.to_thread.run_sync(agents.run, "verify", CONTEXT, "fixture-operation")

    async def test_response_usage_reaches_existing_studio_ledger_and_schema(self):
        agents, ledger = self.scenario(httpx.Response(200, json=completion(json.dumps(REVIEW))))
        response = await self.run_verify(agents)
        self.assertEqual(response["reviews"][0]["source_id"], "p1")
        self.assertEqual(agents.usage["total_tokens"], 120)
        ledger.admit.assert_awaited_once()
        _, _, usage, cooldown = ledger.settle.await_args.args
        self.assertEqual((usage["input_tokens"], usage["output_tokens"], cooldown), (100, 20, None))
        self.assertEqual(len(self.requests), 1)

    async def test_json_mode_but_invalid_schema_and_truncation_are_rejected(self):
        for body, reason in (
            (completion("   "), "invalid_agent_output"),
            (completion('{"reviews":[{"claim_id":"c1","status":"invented"}]}'), "invalid_agent_output"),
            (completion(json.dumps(REVIEW), "length"), "truncated"),
        ):
            with self.subTest(reason=reason):
                agents, ledger = self.scenario(httpx.Response(200, json=body))
                with self.assertRaisesRegex(WritingProviderError, reason):
                    await self.run_verify(agents)
                ledger.settle.assert_awaited_once()
                self.assertEqual(len(self.requests), 1)

    async def test_rate_limit_sets_cooldown_and_balance_error_has_no_retry(self):
        for status, category in ((429, "provider_rate_limited"), (402, "provider_balance_exhausted")):
            with self.subTest(status=status):
                agents, ledger = self.scenario(httpx.Response(status, headers={"Retry-After": "90"}))
                with self.assertRaisesRegex(WritingProviderError, category):
                    await self.run_verify(agents)
                self.assertEqual(ledger.settle.await_args.args[2]["http_status"], status)
                self.assertEqual(ledger.settle.await_args.args[3] is not None, status == 429)
                self.assertTrue(ledger.settle.await_args.kwargs["dispatched"])
                self.assertEqual(len(self.requests), 1)

    async def test_budget_denial_has_zero_http_requests(self):
        agents, ledger = self.scenario(httpx.Response(200, json=completion(json.dumps(REVIEW))))
        ledger.admit.side_effect = GeminiAdmissionError("provider_budget_exhausted")
        with self.assertRaisesRegex(WritingProviderError, "provider_budget_exhausted"):
            await self.run_verify(agents)
        self.assertEqual(self.requests, [])
        ledger.settle.assert_not_awaited()
