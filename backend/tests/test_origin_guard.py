import unittest

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

from app.security import OriginGuard, cross_site_write

SITE = "https://citewise-research.65-20-71-5.sslip.io"
ALLOWED = frozenset({SITE, "https://65-20-71-5.sslip.io"})


class CrossSiteWriteTests(unittest.TestCase):
    def test_rule(self):
        cases = [
            ("POST", "/api/v1/auth/logout", SITE, "same-origin", False),
            ("POST", "/api/v1/auth/logout", "https://attacker.1-2-3-4.sslip.io", "same-site", True),  # shared DNS name
            ("POST", "/api/v1/papers", "https://evil.example", "cross-site", True),
            ("DELETE", "/api/v1/research/conversations/c", "null", None, True),  # sandboxed or opaque origin
            ("PATCH", "/api/v1/research/conversations/c", None, "cross-site", True),
            ("PUT", "/api/v1/evaluation/proposals/p/cases/c", None, "same-site", True),
            ("POST", "/api/v1/auth/login", None, None, False),  # script or server client: no browser cookie to borrow
            ("POST", "/api/v1/auth/login", None, "same-origin", False),
            ("POST", "/api/v1/auth/login", None, "none", False),  # typed into the address bar or a bookmark
            ("GET", "/api/v1/papers", "https://evil.example", "cross-site", False),  # reads are guarded by CORS
            ("OPTIONS", "/api/v1/auth/login", "https://evil.example", "cross-site", False),  # preflight goes to CORS
            ("POST", "/health", "https://evil.example", "cross-site", False),
        ]
        for method, path, origin, fetch_site, refused in cases:
            with self.subTest(method=method, path=path, origin=origin, fetch_site=fetch_site):
                self.assertIs(cross_site_write(method, path, origin, fetch_site, ALLOWED), refused)


class OriginGuardTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        self.calls = []

        @app.post("/api/v1/auth/logout", status_code=204)
        async def logout():
            self.calls.append("logout")

        @app.get("/api/v1/papers")
        async def papers():
            return []

        app.add_middleware(OriginGuard, allowed_origins=ALLOWED)
        app.add_middleware(CORSMiddleware, allow_origins=list(ALLOWED), allow_credentials=True,
                           allow_methods=["GET", "POST", "DELETE"], allow_headers=["Content-Type"])
        self.client = TestClient(app)

    def test_refuses_foreign_writes_before_the_route_runs(self):
        refused = self.client.post("/api/v1/auth/logout", headers={"Origin": "https://attacker.1-2-3-4.sslip.io",
                                                                    "Sec-Fetch-Site": "same-site"})
        self.assertEqual(refused.status_code, 403)
        self.assertEqual(refused.json(), {"detail": "This request origin is not allowed."})
        self.assertEqual(self.calls, [])

    def test_keeps_the_application_and_non_browser_clients_working(self):
        self.assertEqual(self.client.post("/api/v1/auth/logout", headers={"Origin": SITE}).status_code, 204)
        self.assertEqual(self.client.post("/api/v1/auth/logout").status_code, 204)
        self.assertEqual(self.calls, ["logout", "logout"])
        read = self.client.get("/api/v1/papers", headers={"Origin": "https://evil.example"})
        self.assertEqual(read.status_code, 200)
        self.assertNotIn("access-control-allow-origin", read.headers)  # CORS still withholds the response
        preflight = self.client.options("/api/v1/auth/logout", headers={
            "Origin": SITE, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"})
        self.assertEqual(preflight.headers.get("access-control-allow-origin"), SITE)


if __name__ == "__main__":
    unittest.main()
