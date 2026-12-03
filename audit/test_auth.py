"""Exercise the real app’s auth and CORS middleware without starting its lifespan."""
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock, patch

import jwt
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.repositories.studio_projects import StudioProjectRepository
from app.security import create_session_token
from app.services.studio_full_text import FullTextError, _destination


class AuthAudit(unittest.TestCase):
    def setUp(self):
        self.user = {"_id": "fixture-user", "email": "audit@example.com", "name": "Audit Researcher", "role": "user"}
        self.settings = get_settings()
        self.client = TestClient(app, base_url="https://testserver")
        self.addCleanup(self.client.close)
        self.users = Mock(
            auth_throttle=Mock(admit=AsyncMock(return_value=True)),
            create_password_user=AsyncMock(side_effect=self.create_account),
            find_by_email=AsyncMock(side_effect=lambda email: self.user if email == self.user["email"] and
                                       "password_hash" in self.user else None),
            find_by_id=AsyncMock(side_effect=lambda uid: self.user if uid == self.user["_id"] else None),
        )
        app.state.user_repository = self.users
        # Sign-in creates a revocable server-side session (normally created at startup); same contract, in memory.
        from test_sessions import MemorySessions
        self.sessions = MemorySessions()
        app.state.session_repository = self.sessions
        self.addCleanup(lambda: delattr(app.state, "session_repository"))
        self.payload = {"name": "Audit Researcher", "email": "audit@example.com", "password": "fixture-password"}

    def create_account(self, name, email, password_hash):
        if "password_hash" in self.user:
            return None
        self.user["password_hash"] = password_hash
        return self.user

    def test_signup_duplicate_login_logout_and_cookie_attributes(self):
        auth = "/api/v1/auth"
        created = self.client.post(auth + "/signup", json=self.payload)
        self.assertEqual(created.status_code, 201)
        attrs = {part.strip().lower() for part in created.headers["set-cookie"].split(";")[1:]}
        self.assertTrue({"httponly", "secure", "samesite=lax", "path=/"} <= attrs)
        self.assertEqual(self.client.get(auth + "/me").json()["id"], self.user["_id"])
        self.assertEqual(self.client.post(auth + "/signup", json=self.payload).status_code, 409)
        self.assertFalse({"password", "password_hash"} & created.json()["user"].keys())
        copied = self.client.cookies.get(self.settings.session_cookie_name)
        logged_out = self.client.post(auth + "/logout")
        self.assertEqual(logged_out.status_code, 204)
        self.assertIn("Max-Age=0", logged_out.headers["set-cookie"])
        self.assertEqual(self.client.get(auth + "/me").status_code, 401)
        # Sign-out revokes the session server-side: a copied cookie stops working too.
        revoked = self.client.get(auth + "/me", headers={"Cookie": f"{self.settings.session_cookie_name}={copied}"})
        self.assertEqual(revoked.status_code, 401)
        invalid = self.client.post(auth + "/login", json={**self.payload, "password": "wrong-password"})
        unknown = self.client.post(auth + "/login", json={**self.payload, "email": "unknown@example.com"})
        self.assertEqual((invalid.status_code, unknown.status_code), (401, 401))
        self.assertEqual(invalid.json(), unknown.json())
        self.assertEqual(self.client.post(auth + "/login", json=self.payload).status_code, 200)
        self.assertEqual(self.client.get(auth + "/me").status_code, 200)

    def test_unauthenticated_and_expired_cookie_are_rejected_on_protected_routes(self):
        now = datetime.now(timezone.utc)
        expired = jwt.encode({"sub": self.user["_id"], "type": "session", "iat": now - timedelta(minutes=2),
                              "exp": now - timedelta(minutes=1)}, self.settings.session_signing_secret, algorithm="HS256")
        for path in ("/api/v1/auth/me", "/api/v1/papers", "/api/v1/studio/projects"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 401)
                self.assertEqual(self.client.get(path, headers={"Cookie": f"{self.settings.session_cookie_name}={expired}"}).status_code, 401)
        self.users.find_by_id.assert_not_awaited()

    def test_cors_allows_only_the_configured_origin(self):
        preflight = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "Content-Type"}
        allowed = self.client.options("/api/v1/auth/login", headers={**preflight, "Origin": "https://audit.example"})
        denied = self.client.options("/api/v1/auth/login", headers={**preflight, "Origin": "https://other.example"})
        self.assertEqual((allowed.status_code, denied.status_code), (200, 400))
        self.assertEqual(allowed.headers["access-control-allow-origin"], "https://audit.example")
        self.assertEqual(allowed.headers["access-control-allow-credentials"], "true")
        self.assertNotIn("access-control-allow-origin", denied.headers)

    def test_invalid_signup_never_reaches_account_storage(self):
        reply = self.client.post("/api/v1/auth/signup", json={"name": " ", "email": "wrong", "password": "short"})
        self.assertEqual(reply.status_code, 422)
        self.users.create_password_user.assert_not_awaited()

    def test_invalid_auth_payloads_do_not_echo_submitted_values(self):
        fixtures = (
            ("signup", {**self.payload, "password": "canary7"}, "canary7"),
            ("login", {**self.payload, "password": "synthetic-overlong-password" * 6}, "synthetic-overlong-password"),
            ("google", {"credential": {"token": "synthetic-google-value"}}, "synthetic-google-value"),
            ("login", {**self.payload, "email": "synthetic-invalid-email"}, "synthetic-invalid-email"),
        )
        for route, body, canary in fixtures:
            with self.subTest(route=route), self.assertLogs("uvicorn.error", level="INFO") as logs:
                reply = self.client.post("/api/v1/auth/" + route, json=body)
                self.assertEqual(reply.status_code, 422)
                self.assertEqual(reply.json(), {"detail": "Check the authentication fields and try again."})
                self.assertEqual(reply.headers["cache-control"], "no-store")
                self.assertNotIn(canary, reply.text)
            self.assertNotIn(canary, " ".join(logs.output))
        self.users.auth_throttle.admit.assert_not_awaited()
        self.users.create_password_user.assert_not_awaited()

    def test_throttled_sensitive_routes_skip_credential_and_account_work(self):
        self.users.auth_throttle.admit.return_value = False
        with patch("app.routers.auth.hash_password") as hash_password, patch(
                "app.routers.auth.verify_google_credential", new=AsyncMock()) as google:
            for route, body in (("signup", self.payload), ("login", self.payload),
                                ("google", {"credential": "fixture-google-credential"})):
                response = self.client.post("/api/v1/auth/" + route, json=body)
                self.assertEqual(response.status_code, 429, route)
                self.assertNotIn(self.payload["email"], response.text)
            hash_password.assert_not_called()
            google.assert_not_awaited()
            self.users.create_password_user.assert_not_awaited()
            self.users.find_by_email.assert_not_awaited()

    def test_saved_project_lookup_requires_the_authenticated_owner(self):
        project_id = "21a1e84f-ecb5-4207-9bbe-47f239454890"
        row = {"_id": f"second-user:{project_id}", "owner_id": "second-user",
               "project": {"id": project_id}, "version": 1}
        collection = Mock(find_one=AsyncMock(side_effect=lambda query: row if query["_id"] == row["_id"] and
                                           query["owner_id"] == row["owner_id"] else None))
        repo = StudioProjectRepository(collection)
        path = f"/api/v1/studio/projects/{project_id}"

        def cookie_for(owner):
            token = create_session_token(owner, self.settings)
            return {"Cookie": f"{self.settings.session_cookie_name}={token}"}

        second = {**self.user, "_id": "second-user"}
        self.users.find_by_id.side_effect = lambda uid: second if uid == second["_id"] else self.user
        with patch.object(app.state, "studio_repository", repo, create=True):
            self.assertEqual(self.client.get(path, headers=cookie_for(self.user["_id"])).status_code, 404)
            owner = self.client.get(path, headers=cookie_for(second["_id"]))
            self.assertEqual((owner.status_code, owner.json()["project"]["id"]), (200, project_id))

    def test_liveness_is_separate_from_database_readiness(self):
        mock_command = AsyncMock(return_value={"ok": 1})
        with patch.object(app.state, "mongo_client", Mock(admin=Mock(command=mock_command)), create=True):
            self.assertEqual(self.client.get("/health").json(), {"status": "ok"})
            self.assertEqual(self.client.get("/ready").status_code, 200)
            mock_command.side_effect = OSError("fixture database unavailable")
            unavailable = self.client.get("/ready")
            self.assertEqual((unavailable.status_code, unavailable.json()), (503, {"status": "unavailable"}))

    def test_pdf_fetch_refuses_nonpublic_dns_answers_before_connecting(self):
        for ip in ("127.0.0.1", "10.1.0.8", "169.254.169.254", "::1", "::ffff:127.0.0.1"):
            with self.subTest(ip=ip), patch("app.services.studio_full_text.socket.getaddrinfo",
                                            return_value=[(0, 0, 0, "", (ip, 443))]):
                with self.assertRaisesRegex(FullTextError, "unsafe_address"):
                    _destination("https://publisher.example/article.pdf")


if __name__ == "__main__":
    unittest.main()
