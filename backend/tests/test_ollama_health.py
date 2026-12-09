import json
import unittest
from unittest.mock import patch

import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.models import UserResponse
from app.providers.ollama_admission import OllamaAdmission
from app.providers.ollama_answers import OllamaAnswerProvider
from app.providers.ollama_health import OllamaHealth, OllamaUnavailable, ollama_health
from app.providers.ollama_studio import OllamaRESTTransport, OllamaStudioError
from app.routers.orchestra import router as orchestra_router
from app.dependencies import get_current_user

URL = "http://127.0.0.1:11435"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Reply:
    def __init__(self, status=200, body=b""):
        self.status_code = status
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_content(self, size):
        for start in range(0, len(self.body), size):
            yield self.body[start:start + size]


class Session:
    """Records every request; answers with the queued replies or exceptions."""

    def __init__(self, outcomes, calls):
        self.outcomes, self.calls, self.trust_env = outcomes, calls, True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, url, **options):
        self.calls.append((url, options, self.trust_env))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def tags(*names):
    return Reply(body=json.dumps({"models": [{"name": name, "digest": "a" * 64} for name in names]}).encode())


def health(outcomes, clock=None):
    calls = []
    return OllamaHealth(URL, clock=clock or Clock(), session_factory=lambda: Session(outcomes, calls)), calls


class OllamaHealthTests(unittest.TestCase):
    def test_reads_the_model_list_with_bounded_timeouts_and_no_inference(self):
        check, calls = health([tags("qwen3:4b-instruct", "deepseek-r1:8b")])
        self.assertEqual(check.state("deepseek-r1:8b"), "ready")
        self.assertEqual(check.state("qwen3:4b-instruct"), "ready")
        self.assertEqual(check.state("llama3:70b"), "model_missing")
        (url, options, trust_env), = calls  # one request serves every model and caller in the cache period
        self.assertEqual(url, f"{URL}/api/tags")
        self.assertEqual(options["timeout"], (2.0, 3.0))
        self.assertFalse(options["allow_redirects"])
        self.assertFalse(trust_env)  # no proxy from the environment

    def test_unresponsive_or_invalid_servers_are_unavailable(self):
        for outcome in (requests.ConnectTimeout(), requests.ReadTimeout(), requests.ConnectionError(),
                        Reply(502), Reply(body=b"not json"), Reply(body=b'{"models": "none"}'),
                        Reply(body=b" " * (600 * 1024))):
            with self.subTest(outcome=type(outcome).__name__):
                check, _ = health([outcome])
                self.assertEqual(check.state("deepseek-r1:8b"), "unavailable")
                with self.assertRaises(requests.ConnectionError):
                    check.require("deepseek-r1:8b")

    def test_results_are_cached_and_recovery_is_noticed_after_a_short_failure_period(self):
        clock = Clock()
        check, calls = health([requests.ReadTimeout(), tags("m"), tags()], clock)
        self.assertEqual(check.state("m"), "unavailable")
        clock.now += 4.9
        self.assertEqual(check.state("m"), "unavailable")
        self.assertEqual(len(calls), 1)
        clock.now += 0.2  # failure cached for 5 s
        self.assertEqual(check.state("m"), "ready")
        clock.now += 14.9
        self.assertEqual(check.state("m"), "ready")
        self.assertEqual(len(calls), 2)
        check.invalidate()  # for example after a dispatch lost its connection
        self.assertEqual(check.state("m"), "model_missing")
        self.assertEqual(len(calls), 3)

    def test_one_check_is_shared_per_server(self):
        self.assertIs(ollama_health(URL), ollama_health(URL + "/"))
        self.assertIsNot(ollama_health(URL), ollama_health("http://127.0.0.1:11434"))


class AdapterTests(unittest.TestCase):
    def test_answers_fail_at_once_as_a_connection_error_without_dispatching(self):
        provider = OllamaAnswerProvider(URL, "qwen3:4b-instruct")
        record = {}
        with patch.object(provider.health, "state", return_value="unavailable"), \
                patch.object(provider, "_finish_attempt"), patch.object(provider, "_post_local") as post:
            with self.assertRaises(requests.ConnectionError):
                provider._send("chat/completions", {"model": "qwen3:4b-instruct", "messages": []}, 60, record)
        post.assert_not_called()

    def test_a_lost_connection_during_an_answer_forces_a_fresh_check(self):
        provider = OllamaAnswerProvider(URL, "qwen3:4b-instruct")
        with patch.object(provider.health, "state", return_value="ready"), \
                patch.object(provider.health, "invalidate") as invalidate, patch.object(provider, "_finish_attempt"), \
                patch.object(provider, "_post_local", side_effect=requests.ReadTimeout()):
            with self.assertRaises(requests.ReadTimeout):
                provider._send("chat/completions", {"model": "qwen3:4b-instruct", "messages": []}, 60, {})
        invalidate.assert_called_once()

    def test_answer_status_distinguishes_ready_busy_and_unavailable(self):
        admission = OllamaAdmission(6, owner_requests=5)
        provider = OllamaAnswerProvider(URL, "qwen3:4b-instruct", admission=admission)
        with patch.object(provider.health, "state", side_effect=["unavailable", "model_missing", "ready", "ready"]):
            self.assertEqual(provider.model_status(), "unavailable")
            self.assertEqual(provider.model_status(), "unavailable")
            self.assertEqual(provider.model_status(), "ready")
            admission._active = "someone"
            self.assertTrue(admission.busy())
            self.assertEqual(provider.model_status(), "busy")
        self.assertTrue(provider.available())  # configuration only, safe on the event loop

    def test_studio_defers_instead_of_waiting_when_the_server_is_unavailable(self):
        transport = OllamaRESTTransport(base_url=URL, model="deepseek-r1:8b", admission=OllamaAdmission(6, owner_requests=5))
        transport.ready = True
        with patch.object(transport.health, "state", return_value="unavailable"), \
                patch.object(transport, "_request") as request:
            with self.assertRaises(OllamaStudioError) as caught:
                transport.generate_prepared({"model": "deepseek-r1:8b", "messages": []})
        request.assert_not_called()
        self.assertEqual(caught.exception.category, "ollama_unreachable")
        self.assertFalse(caught.exception.dispatched)  # a run with no dispatch is deferred, keeping its checkpoint

    def test_studio_status(self):
        transport = OllamaRESTTransport(base_url=URL, model="deepseek-r1:8b")
        with patch.object(transport.health, "state", return_value="ready"):
            self.assertEqual(transport.model_status(), "unavailable")  # startup preflight has not passed
            transport.ready = True
            self.assertEqual(transport.model_status(), "ready")
            with transport._generation:
                self.assertEqual(transport.model_status(), "busy")
        with patch.object(transport.health, "state", return_value="model_missing"):
            self.assertEqual(transport.model_status(), "unavailable")


class CapabilityEndpointTests(unittest.TestCase):
    def test_studio_capabilities_report_the_server_state(self):
        app = FastAPI()
        app.include_router(orchestra_router)
        app.dependency_overrides[get_current_user] = lambda: UserResponse(id="owner", email="owner@example.org", role="user")
        app.state.orchestra_runs = object()
        transport = OllamaRESTTransport(base_url=URL, model="deepseek-r1:8b")
        transport.ready = True
        app.state.orchestra_transport = transport
        with TestClient(app) as client, patch.object(transport.health, "state", side_effect=["unavailable", "ready"]):
            down = client.get("/api/v1/studio/projects/orchestra/capabilities").json()
            up = client.get("/api/v1/studio/projects/orchestra/capabilities").json()
        self.assertEqual((down["model_transport"], down["model_status"]), (True, "unavailable"))
        self.assertEqual(up["model_status"], "ready")
        app.state.orchestra_transport = None
        with TestClient(app) as client:
            self.assertEqual(client.get("/api/v1/studio/projects/orchestra/capabilities").json()["model_status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
