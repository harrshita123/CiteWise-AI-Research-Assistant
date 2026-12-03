"""Integration of the hosted DeepSeek adapter with CiteWise startup, Research Q&A and Research Studio.

No network and no billable call: the hosted chat is a mock, and every test checks routing, scoping or refusal
before any request could be sent."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.dependencies import get_current_user
from app.models import UserResponse
from app.providers.hosted_deepseek import DeepSeekError, DeepSeekRoute, hosted_failure_message
from app.providers.hosted_routes import (
    HostedStudioTransport, RoutedResearchProvider, hosted_task, routes_fingerprint, studio_profile, studio_route_role,
)
from app.providers.openrouter_routing import ModelRouter
from app.services.orchestra_runs import dispatch, required_hosted_routes, studio_model_available, studio_provider
from app.services.studio_writing import WritingProviderError

FLASH = DeepSeekRoute("deepseek-flash", 16000, 512, 25)
NUMBERS = DeepSeekRoute("deepseek-flash", 12000, 256, 25)
PRO = DeepSeekRoute("deepseek-v4-pro", 24000, 1536, 60)
REFINE = DeepSeekRoute("deepseek-v4-pro", 24000, 1024, 60)


def provider(routes):
    return RoutedResearchProvider("", ModelRouter(), hosted=Mock(), routes=routes, require_zdr=False)


class QuestionRouteTests(unittest.TestCase):
    def test_each_question_kind_uses_its_configured_route_or_the_base_route_of_the_same_provider(self):
        routed = provider({"qa": FLASH, "complex_synthesis": PRO, "numerical": NUMBERS})
        token = hosted_task.set("numerical")
        try:
            self.assertEqual(routed._generation_role("citewise_answer", simple=True), "numerical")
        finally:
            hosted_task.reset(token)
        self.assertEqual(routed._generation_role("citewise_answer", simple=True), "qa")
        self.assertEqual(routed._generation_role("citewise_answer", simple=False), "complex_synthesis")
        # Not configured: the base route of the same hosted provider, never another provider.
        self.assertEqual(routed._generation_role("citewise_external_answer", simple=False), "complex_synthesis")
        token = hosted_task.set("multi_paper")
        try:
            self.assertEqual(routed._generation_role("citewise_answer", simple=False), "complex_synthesis")
        finally:
            hosted_task.reset(token)
        external = provider({"complex_synthesis": PRO, "external_evidence": FLASH})
        self.assertEqual(external._generation_role("citewise_external_answer", simple=False), "external_evidence")

    def test_route_fingerprint_isolates_saved_answers_by_model_and_limits(self):
        first = provider({"qa": FLASH}).route_fingerprint
        self.assertEqual(first, provider({"qa": FLASH}).route_fingerprint)
        self.assertNotEqual(first, provider({"qa": PRO}).route_fingerprint)
        self.assertNotEqual(first, provider({"qa": NUMBERS}).route_fingerprint)
        # Studio routes do not change the Q&A identity.
        self.assertEqual(first, provider({"qa": FLASH, "manuscript_generation": PRO}).route_fingerprint)

    def test_saved_answer_key_changes_with_the_hosted_route(self):
        from app.routers.research import _persistent_answer_key
        keys = {_persistent_answer_key(provider({"qa": route}), "u", "p", ("h", "v"), 5, True, "Q?") for route in (FLASH, PRO)}
        self.assertEqual(len(keys), 2)


class StudioRouteTests(unittest.TestCase):
    def test_refinement_actions_use_the_refinement_route(self):
        self.assertEqual(studio_route_role("section", "improve"), "manuscript_refinement")
        self.assertEqual(studio_route_role("literature", "expand"), "manuscript_refinement")
        self.assertEqual(studio_route_role("section", "regenerate"), "manuscript_generation")
        self.assertEqual(studio_route_role("section"), "manuscript_generation")
        self.assertEqual(studio_route_role("revise"), "manuscript_refinement")
        self.assertEqual(studio_route_role("verify", "improve"), "manuscript_verification")
        self.assertEqual(studio_route_role("outline"), "manuscript_planning")
        self.assertIsNone(studio_route_role("references"))

    def test_required_routes_are_known_before_any_dispatch(self):
        improve = {"request": {"action": "improve"}, "stages": [
            {"role": "section", "section": "s1", "action": "improve"}, {"role": "verify", "section": "s1"},
            {"role": "preserve_verified", "section": "s1"}, {"role": "references"}]}
        self.assertEqual(required_hosted_routes(improve), {"manuscript_refinement", "manuscript_verification"})
        self.assertEqual(required_hosted_routes({"stages": [{"role": "outline"}]}), {"manuscript_planning"})
        self.assertEqual(required_hosted_routes({"stages": [{"role": "final_verify"}, {"role": "references"}]}),
                         {"manuscript_verification", "manuscript_refinement"})
        self.assertEqual(required_hosted_routes({"stages": [{"role": "matrix", "assisted": False}]}), set())

    def test_runs_are_pinned_to_the_hosted_route_profile(self):
        legacy = SimpleNamespace(budget_version="ollama-v1")
        studio = {"manuscript_generation": PRO, "manuscript_verification": FLASH}
        state = SimpleNamespace(hosted_chat=Mock(), hosted_studio_routes=studio, orchestra_transport=legacy)
        pinned = studio_provider(state)
        self.assertTrue(pinned.startswith("hosted-deepseek:"))
        self.assertNotEqual(pinned, studio_provider(SimpleNamespace(**{**vars(state), "hosted_studio_routes":
                                                                         {**studio, "manuscript_generation": REFINE}})))
        self.assertEqual(studio_provider(SimpleNamespace(hosted_chat=None, hosted_studio_routes={}, orchestra_transport=legacy)),
                         "ollama-v1")
        self.assertTrue(studio_model_available(SimpleNamespace(hosted_chat=Mock(), hosted_studio_routes=studio,
                                                               orchestra_transport=None)))
        self.assertFalse(studio_model_available(SimpleNamespace(hosted_chat=None, hosted_studio_routes={},
                                                                orchestra_transport=None)))
        self.assertIsNone(studio_profile({}, None))


class RecordingAgents:
    """The parts of OrchestraAgents that dispatch uses; run() records the transport and budget it saw."""

    def __init__(self, transport=None, hosted=None, budget=None):
        self.transport, self.hosted, self.budget = transport, hosted, budget
        self.cache, self.usage, self.seen = None, {}, []

    def model(self, role):
        return getattr(self.transport, "model", "legacy-model")

    def run(self, role, payload, operation):
        self.seen.append((role, self.transport, self.budget))
        return {"ok": True}


class StudioDispatchTests(unittest.TestCase):
    def job(self, **extra):
        return {"_id": "run-1", "owner": "owner-1", "project": "project-1", "source_versions": {}, "cursor": 0,
                "stages": [{"role": "section", "section": "s1", "action": "improve"}], "request": {"action": "improve"},
                "retry_count": 2, **extra}

    def test_each_dispatch_gets_its_own_hosted_transport_and_the_legacy_budget_is_not_debited(self):
        chat = Mock()
        routes = {"manuscript_generation": PRO, "manuscript_refinement": REFINE, "manuscript_verification": FLASH}
        legacy, budget = SimpleNamespace(name="Ollama", model="deepseek-r1:8b"), Mock()
        agents = RecordingAgents(legacy, (chat, routes), budget)
        store = Mock()
        asyncio.run(dispatch(store, self.job(), agents, "section", {"x": 1}))
        asyncio.run(dispatch(store, self.job(), agents, "verify", {"x": 1}))
        (_, first, first_budget), (_, second, _) = agents.seen
        self.assertIsInstance(first, HostedStudioTransport)
        self.assertEqual(first.route, REFINE)  # improve -> refinement route, not drafting
        self.assertEqual(second.route, FLASH)
        self.assertIsNone(first_budget)  # the hosted ledger owns the spend for this dispatch
        self.assertEqual((first.user, first.project), ("owner-1", "project-1"))
        self.assertEqual(first.operation, "run-1:0:2:section:1")  # stable across restarts; a retry changes it
        self.assertEqual(second.operation, "run-1:0:2:verify:2")
        self.assertIs(agents.transport, legacy)  # restored after each dispatch
        self.assertIs(agents.budget, budget)

    def test_unconfigured_role_without_a_legacy_transport_is_refused_before_dispatch(self):
        agents = RecordingAgents(None, (Mock(), {"manuscript_generation": PRO}))
        with self.assertRaises(WritingProviderError) as caught:
            asyncio.run(dispatch(Mock(), self.job(), agents, "outline", {}))
        self.assertEqual(caught.exception.category, "hosted_role_not_configured")
        self.assertEqual(agents.seen, [])

    def test_unconfigured_role_keeps_the_explicit_legacy_transport(self):
        legacy = SimpleNamespace(name="Ollama", model="deepseek-r1:8b")
        agents = RecordingAgents(legacy, (Mock(), {"manuscript_generation": PRO}))
        asyncio.run(dispatch(Mock(), self.job(), agents, "outline", {}))
        self.assertIs(agents.seen[0][1], legacy)


class StartupConfigurationTests(unittest.TestCase):
    ENV = {"CITEWISE_HOSTED_DEEPSEEK_ENABLED": "true", "CITEWISE_HOSTED_DEEPSEEK_DATA_APPROVED": "true",
           "DEEPSEEK_API_KEY": "fixture-key", "DEEPSEEK_BILLING_ACCOUNT": "fixture-account",
           "DEEPSEEK_LIMITS_JSON": '{"daily_micros":250000,"monthly_micros":250000,"qa_daily_micros":100000,'
                                   '"studio_daily_micros":150000,"concurrency":1,"minute_requests":2,"minute_tokens":56000}',
           "DEEPSEEK_PRICES_JSON": '{"deepseek-flash":{"input_micros_per_million":300000,"output_micros_per_million":1200000,'
                                   '"cached_input_micros_per_million":6000}}'}

    def configure(self, routes, qa_provider="openrouter", env=None):
        from app import main
        environment = {**self.ENV, "CITEWISE_HOSTED_AI_ROUTES_JSON": routes, **(env or {})}
        chat = Mock()
        with patch.object(main, "hosted_environment", return_value=environment), \
                patch("app.providers.hosted_routes.HostedConfiguration.create_chat", return_value=chat):
            result = main.configure_hosted(SimpleNamespace(research_qa_provider=qa_provider), Mock(), Mock())
        return result, chat

    def test_disabled_by_default(self):
        from app import main
        with patch.object(main, "hosted_environment", return_value={}):
            self.assertEqual(main.configure_hosted(SimpleNamespace(research_qa_provider="openrouter"), Mock(), Mock()),
                             (None, {}, {}))

    def test_startup_checks_transactions_reconciles_and_dispatches_nothing(self):
        routes = ('{"qa":{"provider":"deepseek","model":"deepseek-flash","max_input_tokens":16000,"max_output_tokens":512,'
                  '"timeout":25},"manuscript_verification":{"provider":"deepseek","model":"deepseek-flash",'
                  '"max_input_tokens":20000,"max_output_tokens":1024,"timeout":45}}')
        (chat, qa, studio), created = self.configure(routes)
        self.assertIs(chat, created)
        self.assertEqual((sorted(qa), sorted(studio)), (["qa"], ["manuscript_verification"]))
        created.ledger.check_transactions.assert_called_once()
        created.ledger.reconcile_expired.assert_called_once()
        created.complete.assert_not_called()

    def test_local_qa_cannot_be_combined_with_hosted_qa_routes_but_hosted_studio_is_independent(self):
        qa = '{"qa":{"provider":"deepseek","model":"deepseek-flash","max_input_tokens":16000,"max_output_tokens":512,"timeout":25}}'
        with self.assertRaisesRegex(ValueError, "Local Ollama"):
            self.configure(qa, qa_provider="ollama")
        studio = ('{"manuscript_verification":{"provider":"deepseek","model":"deepseek-flash","max_input_tokens":20000,'
                  '"max_output_tokens":1024,"timeout":45}}')
        (_, qa_routes, studio_routes), _ = self.configure(studio, qa_provider="ollama")
        self.assertEqual((qa_routes, sorted(studio_routes)), ({}, ["manuscript_verification"]))

    def test_invalid_configuration_and_unapproved_data_handling_fail_closed(self):
        with self.assertRaises(ValueError):
            self.configure('{"qa":{"provider":"deepseek","model":"unpriced-model","max_input_tokens":1,"max_output_tokens":1,"timeout":1}}')
        with self.assertRaisesRegex(ValueError, "approval"):
            self.configure("{}", env={"CITEWISE_HOSTED_DEEPSEEK_DATA_APPROVED": "false"})


class CompareIntegrationTests(unittest.TestCase):
    def test_compound_question_parts(self):
        from app.routers.research import _question_parts
        self.assertEqual(_question_parts("How many participants did each study include, and how long was the sleep deprivation?"),
                         ["How many participants did each study include", "how long was the sleep deprivation"])
        self.assertEqual(_question_parts("What did each study find about working memory?"), [])

    def test_each_requested_detail_gets_a_passage_from_every_paper(self):
        from app.routers import research
        chunk = lambda index, text: SimpleNamespace(chunk_index=index, text=text)
        found = {"How many participants did each study include": [chunk(4, "61 participants"), chunk(1, "intro")],
                 "how long was the sleep deprivation": [chunk(7, "36 hours awake"), chunk(1, "intro")],
                 "Q": [chunk(1, "intro"), chunk(2, "methods"), chunk(4, "61 participants")]}
        with patch.object(research, "_retrieve", new=AsyncMock(side_effect=lambda search, *a, **k: found[search.question])):
            chosen = asyncio.run(research._compare_passages(None, None, {}, "p", "Q", list(found)[:2]))
        self.assertEqual([(row.chunk_index, focus) for row, focus in chosen],
                         [(4, "How many participants did each study include"), (7, "how long was the sleep deprivation"), (1, "Q")])

    def test_hosted_failure_is_reported_safely_and_the_call_is_scoped(self):
        import tempfile
        from pathlib import Path
        from app.routers.research import router
        from app.repositories.vectors import VectorRepository
        from app.services.pdf_processing import TextChunk
        from test_research import Conversations, Ingestion, MultiPaperQuestionTests

        seen = {}

        class Failing:
            research_dispatch_limit = 6

            def generate(self, question, evidence):
                from app.providers.openrouter_answers import openrouter_cache_scope
                seen.update(scope=openrouter_cache_scope.get(), task=hosted_task.get())
                raise DeepSeekError("provider_budget_exhausted")

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        vectors = VectorRepository(Path(directory.name))
        vectors.save("alice", "p-a", [TextChunk(0, 3, "Trial Aster enrolled 120 adults.", "ha")], [[0.0, 1.0]])
        vectors.save("alice", "p-b", [TextChunk(0, 5, "Cohort Birch followed 900 adolescents.", "hb")], [[0.0, 1.0]])
        app = FastAPI()
        app.include_router(router)
        app.state.paper_repository = MultiPaperQuestionTests.TwoPapers()
        app.state.ingestion_service = Ingestion(vectors)
        app.state.conversation_repository = Conversations()
        app.state.answer_provider = Failing()
        app.dependency_overrides[get_current_user] = lambda: UserResponse(id="alice", email="a@example.com", role="user")
        response = TestClient(app).post("/api/v1/research/compare", json={"paper_ids": ["p-a", "p-b"],
                                                                          "question": "How many adults did each study enroll?"})
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["detail"], hosted_failure_message("provider_budget_exhausted"))
        self.assertEqual(seen["scope"][0], "alice")
        self.assertEqual(seen["task"], "multi_paper")
        self.assertIsNone(hosted_task.get())  # reset after the request


if __name__ == "__main__":
    unittest.main()
