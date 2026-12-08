import json
import logging
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.telemetry import RequestTelemetry, stage


class RequestTelemetryTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.add_middleware(RequestTelemetry)

        @app.get("/papers/{paper_id}")
        def read_paper(paper_id: str):
            with stage("document_retrieval"):
                if paper_id == "failure":
                    raise ValueError("private document and password")
            return {"status": "ok"}

        self.client = TestClient(app, raise_server_exceptions=False)

    def get(self, path, headers=None):
        with self.assertLogs("uvicorn.error", level="INFO") as logs:
            response = self.client.get(path, headers=headers)
        return response, [json.loads(record.getMessage()) for record in logs.records]

    def test_records_route_template_and_correlates_threadpool_work(self):
        request_id = "a" * 32
        response, events = self.get("/papers/private-id?query=private-query", {"X-Request-ID": request_id})
        self.assertEqual(response.headers["X-Request-ID"], request_id)
        self.assertEqual([item["request_id"] for item in events], [request_id, request_id])
        self.assertEqual(events[-1]["route"], "/papers/{paper_id}")
        self.assertEqual(events[-1]["status"], 200)
        self.assertNotIn("private-", str(events))

    def test_exception_frames_exclude_sensitive_messages_and_headers(self):
        response, events = self.get("/papers/failure", {"X-Request-ID": "private-password"})
        self.assertEqual(response.status_code, 500)
        self.assertEqual(events[-1]["status"], 500)
        self.assertTrue(events[1]["frames"])
        self.assertEqual({item["request_id"] for item in events}, {response.headers["X-Request-ID"]})
        self.assertNotIn("private", str(events))


class OperationalLoggingTests(unittest.TestCase):
    def test_terminal_colors_and_json_preserve_the_same_event(self):
        from app.telemetry import OperationalFormatter, event

        with self.assertLogs("uvicorn.error", level="INFO") as logs:
            event("api_ready")
            event("research_start")
            event("openrouter_rate_limit", status=429)
            event("http_exception", status=500, frames=["example.py:5:handler"])
        pretty = OperationalFormatter("pretty", color=True)
        stored = OperationalFormatter("json", color=True)
        self.assertEqual(
            [pretty.format(record)[:5] for record in logs.records],
            ["\x1b[32m", "\x1b[34m", "\x1b[33m", "\x1b[31m"],
        )
        self.assertNotIn("example.py", pretty.format(logs.records[-1]))
        saved = stored.format(logs.records[-1])
        self.assertNotIn("\x1b", saved)
        self.assertEqual(json.loads(saved)["frames"], ["example.py:5:handler"])
        generic = logging.LogRecord("app", logging.ERROR, "", 1, "private token %s", ("secret",), None)
        self.assertNotIn("secret", pretty.format(generic))
        self.assertNotIn("private token", stored.format(generic))

    def test_configuration_disables_uvicorn_access_output(self):
        from app.telemetry import configure_logging, OperationalFormatter

        access = logging.getLogger("uvicorn.access")
        server = logging.getLogger("uvicorn")
        app = logging.getLogger("app")
        error = logging.getLogger("uvicorn.error")
        with patch.object(access, "disabled", False), patch.object(server, "handlers", [logging.StreamHandler()]), \
                patch.object(app, "handlers", []), patch.object(app, "propagate", True), \
                patch.object(app, "level", app.level), patch.object(error, "level", error.level):
            configure_logging("json")
            self.assertTrue(access.disabled)
            self.assertIsInstance(server.handlers[0].formatter, OperationalFormatter)
            self.assertEqual(server.handlers[0].formatter.output_format, "json")

    def test_driver_retry_messages_are_deduplicated_and_hide_hosts(self):
        from app.telemetry import MongoConnectionTelemetry

        listener = MongoConnectionTelemetry()
        heartbeat = Mock(connection_id=("private-database.example", 27017), reply=OSError("secret-uri"))
        with self.assertLogs("uvicorn.error", level="INFO") as logs:
            listener.started(heartbeat)
            listener.failed(heartbeat)
            listener.started(heartbeat)
            listener.failed(heartbeat)
            listener.started(heartbeat)
            listener.succeeded(heartbeat)
        self.assertEqual([record.citewise_event["event"] for record in logs.records], [
            "database_connection_failure", "database_connection_retry", "database_connection_recovered",
        ])
        self.assertNotIn("private-database", str(logs.output))
        self.assertNotIn("secret-uri", str(logs.output))

    def test_authentication_failure_omits_credentials(self):
        from app.config import Settings
        from app.dependencies import get_user_repository
        from app.routers.auth import get_settings, router

        app = FastAPI()
        app.add_middleware(RequestTelemetry)
        app.include_router(router)
        settings = Settings(_env_file=None, mongodb_uri="mongodb://private-db",
                            jwt_secret="j" * 40, google_client_id="fixture.apps.googleusercontent.com",
                            cloudinary_cloud_name="fixture", cloudinary_api_key="fixture",
                            cloudinary_api_secret="fixture", citewise_demo_mode=False)
        users = Mock(find_by_email=AsyncMock(return_value=None),
                     auth_throttle=Mock(admit=AsyncMock(return_value=True)))
        app.dependency_overrides[get_settings] = lambda: settings
        app.dependency_overrides[get_user_repository] = lambda: users
        with TestClient(app) as client, self.assertLogs("uvicorn.error", level="INFO") as logs:
            response = client.post("/api/v1/auth/login", json={
                "email": "private@example.org", "password": "private-password",
            })
        self.assertEqual(response.status_code, 401)
        events = [record.citewise_event for record in logs.records]
        self.assertEqual([item["event"] for item in events], [
            "auth_attempt", "auth_database", "auth_result", "http_request",
        ])
        self.assertEqual(events[-2]["status"], 401)
        self.assertEqual({item["request_id"] for item in events}, {response.headers["X-Request-ID"]})
        self.assertNotIn("private", str(events))


class StartupLoggingTests(unittest.IsolatedAsyncioTestCase):
    async def test_startup_sequence_and_connection_failure(self):
        from app.config import Settings

        settings = Settings(_env_file=None, citewise_demo_mode=False, mongodb_uri="mongodb://private-db",
                            jwt_secret="j" * 40, google_client_id="fixture.apps.googleusercontent.com",
                            cloudinary_cloud_name="fixture", cloudinary_api_key="fixture",
                            cloudinary_api_secret="fixture", openrouter_api_key="mock-provider-key",
                            tavily_api_key="mock-external-key")
        with patch("app.config.get_settings", return_value=settings):
            from app import main

        for failed in (False, True):
            with self.subTest(failed=failed):
                client = MagicMock(close=AsyncMock())
                client.admin.command = AsyncMock(side_effect=OSError("private mongo URI") if failed else None)
                repository = Mock(ensure_indexes=AsyncMock())
                with (
                    patch.object(main, "settings", settings),
                    patch.object(main, "AsyncMongoClient", return_value=client),
                    patch.object(main, "MongoClient", return_value=MagicMock()) as coordination,
                    patch.object(main, "run_worker", new_callable=AsyncMock),
                    patch.object(main, "UserRepository", return_value=repository),
                    patch.object(main, "SessionRepository", return_value=repository),
                    patch.object(main, "PaperRepository", return_value=repository),
                    patch.object(main, "ConversationRepository", return_value=repository),
                    patch.object(main, "EvaluationRepository", return_value=repository),
                    patch.object(main, "StudioProjectRepository", return_value=repository),
                    patch.object(main, "OrchestraRunRepository", return_value=repository),
                    patch.object(main, "OriginalityReportRepository", return_value=repository),
                    patch.object(main, "FormattingArtifactRepository", return_value=repository),
                    patch.object(main, "ExternalTextCache", return_value=repository),
                    patch.object(main, "run_orchestra_worker", new_callable=AsyncMock),
                    self.assertLogs("uvicorn.error", level="INFO") as logs,
                ):
                    if failed:
                        with self.assertRaisesRegex(RuntimeError, "service lifecycle failed"):
                            async with main.lifespan(FastAPI()):
                                self.fail("A failed connection must not finish startup")
                    else:
                        async with main.lifespan(FastAPI()):
                            pass
                events = [record.citewise_event for record in logs.records]
                names = [item["event"] for item in events]
                self.assertEqual(names[:3], ["application_start", "configuration_validation", "database_startup"])
                self.assertEqual(events[3]["outcome"], "failed" if failed else "ok")
                if failed:
                    self.assertEqual(names[-1], "application_lifespan_failure")
                    self.assertNotIn("api_ready", names)
                    self.assertNotIn("database_indexes", names)
                    self.assertNotIn("private mongo URI", str(events))
                    coordination.assert_not_called()
                else:
                    self.assertEqual(names[-1], "api_ready")
                    self.assertEqual(repository.ensure_indexes.await_count, 10)  # includes sessions, originality reports, external texts, formatting
                    providers = next(item for item in events if item["event"] == "provider_configuration")
                    self.assertEqual((providers["openrouter"], providers["tavily"]), ("configured", "configured"))
                    coordination.return_value.close.assert_called_once()
                    self.assertNotIn("mock-provider-key", str(events))
                client.close.assert_awaited_once()
