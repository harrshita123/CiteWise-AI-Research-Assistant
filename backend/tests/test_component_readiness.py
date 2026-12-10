import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from fastapi.responses import JSONResponse

from app import main
from app.dependencies import get_current_user, get_user_repository, require_admin


class ComponentReadinessTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app)
        self.addCleanup(self.client.close)

    def test_details_require_an_administrator(self):
        overrides = main.app.dependency_overrides
        overrides[get_user_repository] = lambda: object()
        self.addCleanup(overrides.pop, get_user_repository)
        self.assertEqual(self.client.get("/api/v1/admin/readiness").status_code, 401)
        overrides[get_current_user] = lambda: SimpleNamespace(role="user")
        self.addCleanup(overrides.pop, get_current_user)
        self.assertEqual(self.client.get("/api/v1/admin/readiness").status_code, 403)

    def test_existing_probes_keep_their_contract_when_mongo_fails(self):
        command = AsyncMock(side_effect=RuntimeError("database down"))
        mongo = SimpleNamespace(admin=SimpleNamespace(command=command))
        with patch.object(main.app.state, "mongo_client", mongo, create=True):
            health = self.client.get("/health")
            readiness = self.client.get("/ready")
        self.assertEqual((health.status_code, health.json()), (200, {"status": "ok"}))
        self.assertEqual((readiness.status_code, readiness.json()), (503, {"status": "unavailable"}))

    def test_reports_partial_outage_without_running_generation(self):
        main.app.dependency_overrides[require_admin] = lambda: object()
        self.addCleanup(main.app.dependency_overrides.pop, require_admin)
        configured = SimpleNamespace(orchestra_latex_image="pinned", orchestra_latex_socket="")
        with (
            patch.object(main, "readiness", return_value=JSONResponse({}, status_code=503)),
            patch.object(main, "_retrieval_available", return_value=True),
            patch.object(main, "research_capabilities", side_effect=ConnectionError),
            patch.object(main, "studio_capabilities", return_value={"model_status": "ready"}),
            patch.object(main, "compiler_available", return_value=True),
            patch.object(main, "get_settings", return_value=configured),
        ):
            response = self.client.get("/api/v1/admin/readiness")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "backend": "available",
            "database": "unavailable",
            "document_retrieval": "available",
            "research_inference": "unavailable",
            "studio_inference": "ready",
            "research_ollama_model": "not_configured",
            "studio_ollama_model": "not_configured",
            "refinement_ollama_model": "not_configured",
            "pdf_compilation": "configured",
        })


class RefinePreflightTests(unittest.IsolatedAsyncioTestCase):
    async def test_preflight_failure_leaves_explicit_route_selected_for_recovery(self):
        transport = SimpleNamespace(model="qwen", preflight=unittest.mock.Mock(
            side_effect=main.OllamaStudioError("ollama_unreachable")))
        app = SimpleNamespace(state=SimpleNamespace(refine_transport=transport))
        self.assertFalse(await main._connect_refine_model(app, transport))
        self.assertIs(app.state.refine_transport, transport)
        transport.preflight.side_effect = None
        self.assertTrue(await main._connect_refine_model(app, transport))
        self.assertIs(app.state.refine_transport, transport)
