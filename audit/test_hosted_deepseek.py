"""Official DeepSeek adapter tests. Every HTTP response is intercepted in process."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import os
from threading import Barrier
import unittest
from uuid import uuid4
from unittest.mock import Mock, patch

import httpx
from pymongo import MongoClient

from app.providers.answers import AnswerRateLimitError, Evidence
from app.providers.hosted_deepseek import DeepSeekChat, DeepSeekError, DeepSeekRoute, HostedUsageReport
from app.providers.hosted_routes import HostedConfiguration, RoutedResearchProvider, studio_transport_for_role
from app.providers.openrouter_answers import (
    ModelRouter, ResearchDispatchBudget, openrouter_cache_scope, research_dispatch_budget,
)
from app.providers.openrouter_routing import GENERATION_MODEL
from app.repositories.hosted_usage import HostedAdmissionError, HostedLimits, HostedPrice, HostedUsage
from app.services.orchestra_agents import OrchestraAgents
from app.services.studio_writing import WritingProviderError

FLASH = DeepSeekRoute("deepseek-flash", 16000, 512, 5)
PRO = DeepSeekRoute("deepseek-v4-pro", 24000, 1024, 6, thinking=True)
PRICE = HostedPrice(1_000_000, 2_000_000, 250_000)
SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"], "additionalProperties": False}
MESSAGES = [{"role": "user", "content": "Private fixture, not an actual publication"}]
USAGE = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120, "prompt_cache_hit_tokens": 10,
         "completion_tokens_details": {"reasoning_tokens": 5}}
KEY = "backend-fixture-api-key"


def reply(value, finish="stop", usage=USAGE):
    return httpx.Response(200, json={"choices": [{"message": {"content": value,
        "reasoning_content": "internal-thought-canary"}, "finish_reason": finish}], "usage": usage})


class DeepSeekTests(unittest.TestCase):
    def build(self, handler, ledger=None):
        if ledger is None:
            ledger = Mock(admit=Mock(return_value="fixture"), clock=Mock(return_value=datetime.now(timezone.utc)))
        requests = []

        def intercept(request):
            self.assertEqual(str(request.url), "https://api.deepseek.com/chat/completions")
            self.assertEqual(request.headers["Authorization"], "Bearer " + KEY)
            requests.append(json.loads(request.content))
            return handler(request)

        chat = DeepSeekChat(KEY, ledger, {FLASH.model: PRICE, PRO.model: PRICE},
                            http_client=httpx.Client(transport=httpx.MockTransport(intercept), trust_env=False))
        self.addCleanup(chat.close)
        return chat, ledger, requests

    def complete(self, chat, *, schema=SCHEMA, stream=False, **scope):
        return chat.complete(FLASH, MESSAGES, schema=schema, stream=stream, **(
            {"user": "fixture-user", "lane": "qa", "operation": "fixture-operation"} | scope
        ))

    def scoped_qa(self, chat, routes, cap=2):
        scope = openrouter_cache_scope.set(("user", "paper-version"))
        budget = research_dispatch_budget.set(ResearchDispatchBudget(cap))
        self.addCleanup(openrouter_cache_scope.reset, scope)
        self.addCleanup(research_dispatch_budget.reset, budget)
        return RoutedResearchProvider("openrouter-fixture", ModelRouter(GENERATION_MODEL, 20),
                                      hosted=chat, routes=routes)

    def test_simple_and_complex_qa_reuse_existing_answer_schema(self):
        answer = {"status": "answered", "text": "The assay used a control [p1].", "evidence_ids": ["p1"]}
        chat, ledger, requests = self.build(lambda _: reply(json.dumps(answer)))
        provider = self.scoped_qa(chat, {"qa": FLASH, "complex_synthesis": PRO})
        evidence = [Evidence("p1", "The assay used a control.")]
        for simple in (True, False):
            response = provider.generate("Did the assay use a control?", evidence, simple=simple)
            self.assertEqual(response.evidence_ids, ["p1"])
        self.assertEqual([row["model"] for row in requests], [FLASH.model, PRO.model])
        self.assertEqual([row["thinking"]["type"] for row in requests], ["disabled", "enabled"])
        self.assertTrue(all(row["response_format"] == {"type": "json_object"} for row in requests))
        self.assertEqual(ledger.settle.call_args.args[1], HostedUsageReport(100, 20, 5, 10, 120))
        with self.assertRaises(AnswerRateLimitError):
            provider.generate("Did the assay use a control?", evidence, simple=True)
        self.assertEqual(len(requests), 2)

    def test_research_endpoint_validates_citation_reports_calls_and_reuses_only_verified_answer(self):
        from app.services.pdf_processing import TextChunk
        from app.telemetry import RequestTelemetry
        from test_research import ResearchTests

        fixture = ResearchTests("test_simple_routing_requires_one_independent_lookup_and_one_passage")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        app = fixture.client.app
        app.add_middleware(RequestTelemetry)
        passage, source = "The Alpha measurement was eight units.", "c0-hash-measure"
        app.state.ingestion_service.vectors.save("alice", "paper-1",
            [TextChunk(0, 1, passage, "hash-measurement")], [[1.0, 0.0]])
        answer = {"status": "answered", "text": f"The Alpha measurement was eight units [{source}].",
                  "evidence_ids": [source]}
        verified = {"claims": [{"claim_id": "claim-1", "status": "supported",
            "supporting": [{"source_id": source, "quote": passage}], "opposing": [],
            "explanation": "Direct observation.", "question_fit": "direct",
            "evidence_use": "establishes_claim", "unsupported_source_ids": [], "scope_preserved": True}],
            "requirements": [{"requirement": "Identify the result", "addressed_by": ["claim-1"]}]}
        replies = iter((answer, verified))
        chat, _, requests = self.build(lambda _: reply(json.dumps(next(replies))))
        app.state.answer_provider = RoutedResearchProvider("fixture", ModelRouter(),
            hosted=chat, routes={"qa": FLASH, "claim_verification": PRO})
        paper = {"status": "ready", "filename": "paper.pdf", "file_hash": "fixture-digest",
                 "updated_at": "v1", "embedding_model": "fixture", "chunk_count": 1}
        question = {"paper_id": "paper-1", "question": "What was the Alpha measurement?"}
        with patch.object(app.state.paper_repository, "find", return_value=paper), \
                patch("app.providers.openrouter_answers.requests.post", side_effect=AssertionError("Unexpected OpenRouter call")), \
                self.assertLogs("uvicorn.error", level="INFO") as logs:
            first = fixture.client.post("/api/v1/research/ask", json=question)
            cached = fixture.client.post("/api/v1/research/ask", json=question)
        for result in (first, cached):
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["verification_status"], "verified")
            self.assertEqual([row["page_number"] for row in result.json()["sources"]], [1])
        self.assertEqual([row["model"] for row in requests], [FLASH.model, PRO.model])
        message = app.state.conversation_repository.items[first.json()["conversation_id"]]["messages"][0]
        self.assertNotEqual(message["quality_evaluations"][0]["state"], "FAILED")
        summaries = [record.citewise_event for record in logs.records
                     if getattr(record, "citewise_event", {}).get("event") == "research_summary"]
        self.assertEqual(summaries[0]["dispatches_by_provider"], {"OpenRouter": 0, "DeepSeek": 2})
        self.assertEqual([row["total_tokens"] for row in summaries[0]["model_attempts"]], [120, 120])
        self.assertEqual(summaries[1]["generative_calls"], 0)

    def test_missing_roles_stay_on_existing_provider_and_zdr_cannot_be_overridden(self):
        chat, _, requests = self.build(lambda _: self.fail("Unexpected hosted dispatch"))
        provider = self.scoped_qa(chat, {"qa": FLASH})
        with patch.object(RoutedResearchProvider.__bases__[0], "_complete", return_value={"ok": True}) as fallback:
            self.assertEqual(provider._complete("citewise_evidence_assessment", SCHEMA, "system", "user"), {"ok": True})
            fallback.assert_called_once()
        self.assertEqual(requests, [])
        with self.assertRaisesRegex(ValueError, "zero-data-retention"):
            RoutedResearchProvider("fixture", provider.router, hosted=chat, routes={"qa": FLASH}, require_zdr=True)

    def test_paperorchestra_section_and_verification_use_separately_selected_models(self):
        segment = {"text": "The assay used a control.", "kind": "published_claim", "evidence_ids": ["p1"]}
        reviews = [{"claim_id": "c1", "status": "supported", "source_id": "p1",
                    "quote": "The assay used a control."}]
        def respond(request):
            if json.loads(request.content)["model"] == PRO.model:
                return reply(json.dumps({"segments": [segment], "missing": []}))
            return reply(json.dumps({"reviews": reviews}))
        chat, ledger, requests = self.build(respond)
        routes = {"manuscript_generation": PRO, "manuscript_verification": FLASH}
        scope = {"user": "owner", "project": "project", "operation": "job:checkpoint"}
        writing = OrchestraAgents(studio_transport_for_role(chat, routes, "section", None, **scope))
        verification = OrchestraAgents(studio_transport_for_role(chat, routes, "verify", None, **scope))
        passages = [{"id": "p1", "text": "The assay used a control."}]
        draft = writing.run("section", {"citation_bank": {}, "passages": passages}, scope["operation"])
        self.assertEqual(draft["segments"], [segment])
        claims = [{"claim_id": "c1", "text": segment["text"], "passages": ["p1"]}]
        result = verification.run("verify", {"claims": claims, "passages": passages}, scope["operation"])
        self.assertEqual(result["reviews"][0]["quote"], segment["text"])
        self.assertEqual(verification.usage["reasoning_tokens"], 5)
        self.assertEqual(ledger.admit.call_args.kwargs["lane"], "studio")
        self.assertEqual([row["model"] for row in requests], [PRO.model, FLASH.model])

    def test_plain_chat_and_complete_sse(self):
        chat, _, requests = self.build(lambda _: reply("answer"))
        self.assertEqual(self.complete(chat, schema=None).content, "answer")
        self.assertEqual(requests[0]["response_format"]["type"], "text")
        chunks = [
            {"choices": [{"delta": {"reasoning_content": "private thought"}, "finish_reason": None}]},
            {"choices": [{"delta": {"content": '{"ok":'}, "finish_reason": None}]},
            {"choices": [{"delta": {"content": 'true}'}, "finish_reason": None}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": USAGE},
        ]
        wire = ": keep alive\n\n" + "".join("data: " + json.dumps(row) + "\n\n" for row in chunks)
        chat, _, requests = self.build(lambda _: httpx.Response(200, text=wire + "data: [DONE]\n\n"))
        response = self.complete(chat, stream=True)
        self.assertEqual(response.value, {"ok": True})
        self.assertEqual(response.usage.total_tokens, 120)
        self.assertEqual(requests[0]["stream_options"], {"include_usage": True})
        chat, ledger, _ = self.build(lambda _: httpx.Response(200, text=wire))
        with self.assertRaisesRegex(DeepSeekError, "incomplete_response"):
            self.complete(chat, stream=True)
        self.assertEqual(ledger.settle.call_args.args[1].total_tokens, 120)

    def test_invalid_blank_and_truncated_output_retains_usage(self):
        for content, finish, expected in (
            ("{}", "stop", "invalid_provider_json"), ('{"ok": NaN}', "stop", "invalid_provider_json"),
            ("    ", "stop", "empty_provider_response"), ('{"ok":true}', "length", "truncated"),
            ('{"ok":true}', "content_filter", "incomplete_response"),
        ):
            with self.subTest(expected=expected):
                chat, ledger, requests = self.build(lambda _: reply(content, finish))
                with self.assertRaisesRegex(DeepSeekError, expected):
                    self.complete(chat)
                self.assertEqual(ledger.settle.call_args.args[1].output_tokens, 20)
                self.assertEqual(len(requests), 1)

    def test_provider_errors_are_sanitized_and_never_fallback(self):
        for status, expected in ((400, "provider_invalid_request"), (401, "provider_credentials"),
                                 (402, "provider_balance_exhausted"), (403, "provider_credentials"),
                                 (404, "provider_model_unavailable"), (429, "provider_rate_limited"),
                                 (503, "provider_busy")):
            with self.subTest(status=status):
                chat, ledger, requests = self.build(lambda _: httpx.Response(
                    status, text=KEY + MESSAGES[0]["content"], headers={"Retry-After": "99"}))
                with patch("app.providers.hosted_deepseek.event") as logger:
                    with self.assertRaisesRegex(DeepSeekError, expected) as error:
                        self.complete(chat)
                self.assertNotIn(KEY, str(error.exception))
                self.assertNotIn(KEY, str(logger.call_args_list))
                self.assertNotIn(MESSAGES[0]["content"], str(logger.call_args_list))
                self.assertEqual(len(requests), 1)
                self.assertEqual(ledger.settle.call_args.kwargs["status"], status)
                cooldown = ledger.settle.call_args.kwargs["cooldown"]
                if status in {429, 503}:
                    self.assertEqual(cooldown - ledger.clock(), timedelta(seconds=99))

    def test_only_pre_dispatch_connection_failure_is_retried(self):
        def recover(request):
            if len(requests) == 1:
                raise httpx.ConnectTimeout("fixture", request=request)
            return reply('{"ok":true}')
        chat, ledger, requests = self.build(recover)
        with patch("app.providers.hosted_deepseek.sleep"):
            self.assertTrue(self.complete(chat).value["ok"])
        self.assertEqual(len(requests), 2)
        ledger.admit.assert_called_once()
        ledger.settle.assert_called_once()
        def timeout(request):
            raise httpx.ReadTimeout("never log this", request=request)
        chat, ledger, requests = self.build(timeout)
        with self.assertRaisesRegex(DeepSeekError, "provider_timeout"):
            self.complete(chat)
        self.assertEqual(len(requests), 1)
        self.assertTrue(ledger.settle.call_args.kwargs["dispatched"])
        self.assertIsNone(ledger.settle.call_args.args[1].total_tokens)

    def test_pre_dispatch_cancel_returns_reserve_without_http(self):
        chat, ledger, requests = self.build(lambda _: self.fail("No request expected"))
        def cancel():
            raise WritingProviderError("run_cancelled")
        with self.assertRaisesRegex(WritingProviderError, "run_cancelled"):
            self.complete(chat, before_dispatch=cancel)
        self.assertEqual(requests, [])
        self.assertFalse(ledger.settle.call_args.kwargs["dispatched"])

    def test_budget_denial_never_reaches_http(self):
        chat, ledger, requests = self.build(lambda _: self.fail("No request expected"))
        ledger.admit.side_effect = HostedAdmissionError("provider_budget_exhausted")
        with self.assertRaisesRegex(DeepSeekError, "provider_budget_exhausted"):
            self.complete(chat)
        ledger.settle.assert_not_called()
        self.assertEqual(requests, [])

    def test_opt_in_configuration_redacts_key(self):
        self.assertIsNone(HostedConfiguration.from_environment({"DEEPSEEK_API_KEY": KEY}))
        with self.assertRaisesRegex(ValueError, "explicit approval"):
            HostedConfiguration.from_environment({"CITEWISE_HOSTED_DEEPSEEK_ENABLED": "true"})
        config = HostedConfiguration.from_environment({
            "CITEWISE_HOSTED_DEEPSEEK_ENABLED": "true", "CITEWISE_HOSTED_DEEPSEEK_DATA_APPROVED": "true",
            "DEEPSEEK_API_KEY": KEY, "DEEPSEEK_BILLING_ACCOUNT": "fixture",
            "DEEPSEEK_LIMITS_JSON": json.dumps(vars(HostedLimits(10000, 20000, 5000, 8000, 2, 5, 30000))),
            "DEEPSEEK_PRICES_JSON": json.dumps({FLASH.model: vars(PRICE)}),
            "CITEWISE_HOSTED_AI_ROUTES_JSON": json.dumps({"qa": {"provider": "deepseek", **vars(FLASH)}}),
        })
        self.assertEqual(config.routes["qa"], FLASH)
        self.assertNotIn(KEY, repr(config))


@unittest.skipUnless(os.environ.get("CITEWISE_HOSTED_TEST_MONGO_PORT"), "Requires isolated MongoDB replica set")
class HostedLedgerTests(unittest.TestCase):
    def setUp(self):
        port = int(os.environ["CITEWISE_HOSTED_TEST_MONGO_PORT"])
        self.client = MongoClient("127.0.0.1", port, directConnection=True, timeoutMS=7000)
        self.db = self.client[f"citewise_hosted_fixture_{uuid4().hex}"]
        self.addCleanup(self.client.close)
        self.addCleanup(self.client.drop_database, self.db.name)
        self.now = datetime.now(timezone.utc).replace(day=2, hour=0, minute=0, second=0)
        self.limits = HostedLimits(250, 400, 200, 125, 3, 10, 1000)
        self.ledger = HostedUsage(self.db, "fixture", self.limits, clock=lambda: self.now)
        self.ledger.ensure_indexes()
        self.ledger.counters.drop_index("expires_1")

    def admit(self, key, lane="qa", *, user="alice", operation=None):
        return self.ledger.admit(user=user, lane=lane, model=FLASH.model, duplicate_key=key,
                                 operation_key=operation or key, incoming=60, outgoing=20,
                                 price=PRICE, lease_seconds=15)

    def test_concurrent_owners_cannot_exceed_budget_and_usage_stays_per_user(self):
        gate = Barrier(6)
        def try_admit(index):
            gate.wait(10)
            try:
                return self.admit(str(index), user=f"user-{index}")
            except HostedAdmissionError as exc:
                self.assertEqual(exc.category, "provider_budget_exhausted")
                return None
        with ThreadPoolExecutor(max_workers=6) as pool:
            tickets = [ticket for ticket in pool.map(try_admit, range(6)) if ticket]
        self.assertEqual(len(tickets), 2)
        self.assertEqual(len(self.ledger.attempts.distinct("user")), 2)
        self.assertEqual(self.ledger.attempts.count_documents({"user": {"$regex": "^user-"}}), 0)
        with self.assertRaisesRegex(HostedAdmissionError, "provider_budget_exhausted"):
            self.admit("studio", "studio")
        self.assertTrue(self.ledger.settle(tickets[0], HostedUsageReport(20, 10, cached_tokens=4)))
        self.assertFalse(self.ledger.settle(tickets[0], HostedUsageReport(20, 10, cached_tokens=4)))
        studio = self.admit("studio", "studio")
        row = self.ledger.attempts.find_one({"_id": tickets[0]})
        self.assertEqual((row["input_tokens"], row["output_tokens"], row["calculated_micros"]), (20, 10, 37))
        self.assertTrue(self.ledger.settle(studio, HostedUsageReport(), category="run_cancelled", dispatched=False))
        self.assertEqual(self.ledger.attempts.find_one({"_id": studio})["calculated_micros"], 0)

    def test_duplicates_crash_recovery_and_no_automatic_redispatch(self):
        ticket = self.admit("same", operation="checkpoint")
        with self.assertRaisesRegex(HostedAdmissionError, "provider_request_in_progress"):
            self.admit("same", operation="other-checkpoint")
        self.now += timedelta(seconds=20)
        restarted = HostedUsage(self.db, "fixture", self.limits, clock=lambda: self.now)
        self.assertEqual(restarted.reconcile_expired(HostedUsageReport()), 1)
        self.assertEqual(restarted.reconcile_expired(HostedUsageReport()), 0)
        record = restarted.attempts.find_one({"_id": ticket})
        self.assertEqual(record["state"], "usage_unknown")
        self.assertIsNone(record["calculated_micros"])
        self.assertEqual(record["accounted_micros"], 100)
        with self.assertRaisesRegex(HostedAdmissionError, "provider_operation_already_dispatched"):
            self.admit("same", operation="checkpoint")

    def test_cooldown_minute_capacity_and_monthly_limit(self):
        ticket = self.admit("present")
        self.ledger.settle(ticket, HostedUsageReport(), status=429, cooldown=self.now + timedelta(seconds=120))
        with self.assertRaisesRegex(HostedAdmissionError, "provider_cooldown"):
            self.admit("next", "studio")
        self.now += timedelta(seconds=121)
        self.admit("next", "studio")
        with self.assertRaisesRegex(HostedAdmissionError, "provider_budget_exhausted"):
            self.admit("studio-over", "studio")
        # Accumulate committed holds on new days within a fixed billing month.
        self.now = self.now.replace(day=1, hour=0, minute=0, second=0)
        for day in (3, 4, 5):
            self.now = self.now.replace(day=day)
            if day < 5:
                self.admit(f"day-{day}")
            else:
                with self.assertRaisesRegex(HostedAdmissionError, "provider_budget_exhausted"):
                    self.admit(f"day-{day}")

    def test_predispatch_cancellation_can_resume_and_reported_overage_freezes_admission(self):
        ticket = self.admit("same", operation="checkpoint")
        self.ledger.settle(ticket, HostedUsageReport(), category="run_cancelled", dispatched=False)
        resumed = self.admit("same", operation="checkpoint")
        self.ledger.settle(resumed, HostedUsageReport(100, 40, cached_tokens=0))
        record = self.ledger.attempts.find_one({"_id": resumed})
        self.assertEqual(record["calculated_micros"], 180)
        self.assertEqual(record["accounted_micros"], 180)
        with self.assertRaisesRegex(HostedAdmissionError, "provider_accounting_unavailable"):
            self.admit("later")

    def test_request_token_and_concurrency_fences(self):
        self.ledger.limits = HostedLimits(500, 500, 500, 500, 1, 1, 170)
        ticket = self.admit("one")
        with self.assertRaisesRegex(HostedAdmissionError, "provider_rate_wait"):
            self.admit("two")
        self.ledger.settle(ticket, HostedUsageReport(30, 10, cached_tokens=0))
        with self.assertRaisesRegex(HostedAdmissionError, "provider_rate_wait"):
            self.admit("two")
        self.ledger.limits = HostedLimits(500, 500, 500, 500, 3, 10, 130)
        with self.assertRaisesRegex(HostedAdmissionError, "provider_rate_wait"):
            self.admit("two")
