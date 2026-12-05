import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.concurrency import run_in_threadpool

from app.config import get_settings
from app.dependencies import get_current_user
from app.providers.ollama_admission import OllamaAdmission, OllamaPilotDenied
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
