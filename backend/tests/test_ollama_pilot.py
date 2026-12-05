import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.concurrency import run_in_threadpool

from app.config import get_settings
from app.dependencies import get_current_user
from app.providers.ollama_admission import OllamaAdmission, OllamaBusy, OllamaPilotDenied, ollama_owner
from app.providers.ollama_studio import OllamaStudioError
from app.security import create_session_token


class PilotAccessTests(unittest.TestCase):
    def test_signed_admin_can_dispatch_but_signed_user_and_anonymous_cannot(self):
        settings = get_settings().model_copy(update={"ollama_pilot_admin_only": True})
        app = FastAPI()
        app.state.user_repository = SimpleNamespace(find_by_id=AsyncMock(side_effect=lambda owner: {
            "_id": owner, "email": f"{owner}@example.test", "role": owner,
        }))
        admission = OllamaAdmission(6, admin_only=True)
        upstream = Mock()

        def generate():
            with admission.dispatch():
                upstream()

        @app.get("/inference")
        async def inference(user=Depends(get_current_user)):
            try:
                await run_in_threadpool(generate)
            except OllamaPilotDenied:
                raise HTTPException(403) from None
            return {"ok": True}

        with patch("app.dependencies.get_settings", return_value=settings), TestClient(app) as client:
            self.assertEqual(client.get("/inference").status_code, 401)
            for role, expected in (("user", 403), ("admin", 200), ("user", 403)):
                client.cookies.set(settings.session_cookie_name, create_session_token(role, settings))
                self.assertEqual(client.get("/inference").status_code, expected)
        upstream.assert_called_once()

    def test_signed_regular_account_is_admitted_and_anonymous_is_blocked(self):
        settings = get_settings().model_copy(update={"ollama_pilot_admin_only": False})
        app = FastAPI()
        app.state.user_repository = SimpleNamespace(find_by_id=AsyncMock(return_value={
            "_id": "regular", "email": "regular@example.test", "role": "user",
        }))
        admission = OllamaAdmission(6, owner_requests=5)

        def inference_owner():
            with admission.dispatch():
                return ollama_owner.get()

        @app.get("/inference")
        async def inference(user=Depends(get_current_user)):
            return await run_in_threadpool(inference_owner)

        with patch("app.dependencies.get_settings", return_value=settings), TestClient(app) as client:
            self.assertEqual(client.get("/inference").status_code, 401)
            client.cookies.set(settings.session_cookie_name, create_session_token("regular", settings))
            self.assertEqual(client.get("/inference").json(), "regular")

    def test_queue_is_bounded_and_reserves_capacity_for_another_owner(self):
        admission = OllamaAdmission(3, owner_requests=2, queue_size=1, wait_seconds=1)
        next_started = Event()
        self.addCleanup(ollama_owner.reset, ollama_owner.set("one"))

        def next_owner():
            ollama_owner.set("two")
            next_started.set()
            with admission.dispatch():
                return True

        with ThreadPoolExecutor() as executor:
            with admission.dispatch():
                future = executor.submit(next_owner)
                self.assertTrue(next_started.wait(0.5))
                with self.assertRaises(OllamaBusy), admission.dispatch():
                    pass
                self.assertFalse(future.done())
            self.assertTrue(future.result(timeout=2))
        with admission.dispatch():
            pass
        with self.assertRaises(OllamaBusy), admission.dispatch():
            pass

    def test_owner_limit_leaves_shared_capacity(self):
        admission = OllamaAdmission(3, owner_requests=2)
        token = ollama_owner.set("one")
        try:
            for _ in range(2):
                with admission.dispatch():
                    pass
            with self.assertRaises(OllamaBusy), admission.dispatch():
                pass
            ollama_owner.set("two")
            with admission.dispatch():
                pass
        finally:
            ollama_owner.reset(token)


class StartupRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_metadata_probe_can_reconnect_without_inference(self):
        from app.main import _connect_ollama_studio, _reconnect_ollama_studio

        app = SimpleNamespace(state=SimpleNamespace())
        transport = Mock(model="deepseek-r1:8b")
        transport.preflight.side_effect = [OllamaStudioError("ollama_unreachable"), None]
        self.assertFalse(await _connect_ollama_studio(app, transport))
        self.assertEqual(app.state.studio_model_problem, "ollama_unreachable")
        with patch.object(asyncio, "sleep", new_callable=AsyncMock):
            await _reconnect_ollama_studio(app, transport)
        self.assertIsNone(app.state.studio_model_problem)
        self.assertIs(app.state.orchestra_transport, transport)
        transport.generate_prepared.assert_not_called()
