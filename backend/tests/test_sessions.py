"""Sliding sign-in sessions: renewed only by user activity, capped at the absolute limit, revoked on sign-out."""
import os
import unittest
from datetime import datetime, timedelta, timezone

import jwt
from bson import ObjectId
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.config import get_settings
from app.dependencies import get_current_user
from app.repositories.sessions import _key
from app.routers.auth import router as auth_router
from app.security import ACTIVITY_HEADER, SessionRefresh, create_session_token, hash_password, read_session

USER_ID = ObjectId()
PASSWORD = "correct horse battery"


class MemorySessions:
    """Same contract as SessionRepository, kept in memory."""

    def __init__(self):
        self.records = {}

    async def create(self, user_id, auth_time, expires_at):
        session_id = f"s{len(self.records)}-{ObjectId()}"
        self.records[_key(session_id)] = {"user_id": user_id, "expires_at": expires_at, "revoked_at": None}
        return session_id

    async def is_active(self, session_id, user_id, now=None):
        record = self.records.get(_key(session_id))
        return bool(record and record["user_id"] == user_id and not record["revoked_at"]
                    and record["expires_at"] > (now or datetime.now(timezone.utc)))

    async def revoke(self, session_id):
        if record := self.records.get(_key(session_id)):
            record["revoked_at"] = datetime.now(timezone.utc)


class MemoryThrottle:
    """Same contract as AuthThrottle.admit, kept in memory."""

    def __init__(self):
        self.counts = {}

    async def admit(self, key, expires_at, limit):
        self.counts[key] = min(limit + 1, self.counts.get(key, 0) + 1)
        return self.counts[key] <= limit


class Users:
    def __init__(self):
        self.auth_throttle = MemoryThrottle()
        self.user = {"_id": USER_ID, "email": "reader@example.com", "name": "Reader", "role": "user",
                     "password_hash": hash_password(PASSWORD)}

    async def find_by_email(self, email):
        return self.user if email == self.user["email"] else None

    async def find_by_id(self, user_id):
        return self.user if user_id == str(USER_ID) else None


def make_app():
    app = FastAPI()
    app.add_middleware(SessionRefresh)
    app.include_router(auth_router)
    app.state.user_repository = Users()
    app.state.session_repository = MemorySessions()

    @app.get("/poll")
    async def poll(user=Depends(get_current_user)):
        return {"id": user.id}

    return app


class SlidingSessionTests(unittest.TestCase):
    def setUp(self):
        self.settings = get_settings()
        self.app = make_app()
        self.client = TestClient(self.app)
        self.cookie = self.settings.session_cookie_name

    def use_cookie(self, token):
        self.client.cookies.clear()
        self.client.cookies.set(self.cookie, token, domain="testserver.local", path="/")

    def current_cookie(self):
        values = [cookie.value for cookie in self.client.cookies.jar if cookie.name == self.cookie]
        self.assertEqual(len(values), 1)
        return values[0]

    def sign_in(self):
        response = self.client.post("/api/v1/auth/login", json={"email": "reader@example.com", "password": PASSWORD})
        self.assertEqual(response.status_code, 200, response.text)
        return read_session(self.current_cookie(), self.settings)

    def aged_cookie(self, claims, *, issued_ago, auth_ago=None):
        now = datetime.now(timezone.utc)
        token = create_session_token(claims.subject, self.settings, session_id=claims.session_id,
                                     auth_time=now - (auth_ago or issued_ago), now=now - issued_ago)
        self.use_cookie(token)
        return token

    def test_sign_in_creates_a_revocable_session_with_a_sixty_minute_cookie(self):
        claims = self.sign_in()
        self.assertTrue(claims.session_id)
        self.assertAlmostEqual((claims.expires_at - claims.issued_at).total_seconds(),
                               self.settings.session_duration_minutes * 60, delta=2)
        record = self.app.state.session_repository.records[_key(claims.session_id)]
        self.assertAlmostEqual((record["expires_at"] - claims.auth_time).total_seconds(), 12 * 3600, delta=2)

    def test_user_activity_renews_the_cookie_but_background_polling_does_not(self):
        claims = self.sign_in()
        old = self.aged_cookie(claims, issued_ago=timedelta(minutes=50))
        polled = self.client.get("/poll")
        self.assertEqual(polled.status_code, 200)
        self.assertNotIn("set-cookie", polled.headers)  # polling alone never extends the session
        self.assertEqual(self.current_cookie(), old)

        active = self.client.get("/poll", headers={ACTIVITY_HEADER: "1"})
        self.assertEqual(active.status_code, 200)
        self.assertIn("HttpOnly", active.headers["set-cookie"])
        renewed = read_session(self.current_cookie(), self.settings)
        self.assertEqual(renewed.session_id, claims.session_id)
        self.assertEqual(int(renewed.auth_time.timestamp()), int((datetime.now(timezone.utc) - timedelta(minutes=50)).timestamp()))
        self.assertGreater(renewed.expires_at, datetime.now(timezone.utc) + timedelta(minutes=59))

    def test_a_fresh_cookie_is_not_reissued_on_every_request(self):
        self.sign_in()
        self.assertNotIn("set-cookie", self.client.get("/poll", headers={ACTIVITY_HEADER: "1"}).headers)

    def test_idle_session_expires_after_sixty_minutes(self):
        claims = self.sign_in()
        self.aged_cookie(claims, issued_ago=timedelta(minutes=61))
        self.assertEqual(self.client.get("/poll", headers={ACTIVITY_HEADER: "1"}).status_code, 401)

    def test_activity_never_extends_beyond_twelve_hours_after_sign_in(self):
        claims = self.sign_in()
        self.aged_cookie(claims, issued_ago=timedelta(minutes=20), auth_ago=timedelta(hours=11, minutes=30))
        response = self.client.get("/poll", headers={ACTIVITY_HEADER: "1"})
        self.assertEqual(response.status_code, 200)
        renewed = read_session(self.current_cookie(), self.settings)
        self.assertEqual(renewed.expires_at, renewed.auth_time + timedelta(hours=12))  # capped, not +60 minutes

        # A cookie whose expiry claim was stretched past the limit is still refused at the limit.
        now = datetime.now(timezone.utc)
        forged_auth = now - timedelta(hours=12, minutes=1)
        token = jwt.encode({"sub": str(USER_ID), "type": "session", "sid": claims.session_id, "iat": now - timedelta(minutes=1),
                            "exp": now + timedelta(minutes=30), "auth_time": int(forged_auth.timestamp())},
                           self.settings.session_signing_secret, algorithm="HS256")
        self.use_cookie(token)
        self.assertEqual(self.client.get("/poll").status_code, 401)

    def test_sign_out_revokes_the_session_so_a_copied_cookie_stops_working(self):
        self.sign_in()
        copied = self.current_cookie()
        self.assertEqual(self.client.post("/api/v1/auth/logout").status_code, 204)
        self.use_cookie(copied)
        response = self.client.get("/poll", headers={ACTIVITY_HEADER: "1"})
        self.assertEqual(response.status_code, 401)
        self.assertNotIn("set-cookie", response.headers)

    def test_cookie_from_before_server_sessions_works_until_expiry_but_never_slides(self):
        now = datetime.now(timezone.utc)
        self.use_cookie(create_session_token(str(USER_ID), self.settings, now=now - timedelta(minutes=30)))
        response = self.client.get("/poll", headers={ACTIVITY_HEADER: "1"})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("set-cookie", response.headers)

    def test_throttled_sign_in_creates_no_session(self):
        from app.services.auth_throttle import auth_limits
        limit = auth_limits().login_account_network
        for _ in range(limit):
            self.sign_in()
        sessions = len(self.app.state.session_repository.records)
        refused = self.client.post("/api/v1/auth/login", json={"email": "reader@example.com", "password": PASSWORD})
        self.assertEqual(refused.status_code, 429)
        self.assertEqual(len(self.app.state.session_repository.records), sessions)

    def test_session_id_from_another_account_is_refused(self):
        claims = self.sign_in()
        other = create_session_token(str(ObjectId()), self.settings, session_id=claims.session_id)
        self.use_cookie(other)
        self.assertEqual(self.client.get("/poll").status_code, 401)


@unittest.skipUnless(os.getenv("CITEWISE_TEST_MONGO_URI"), "isolated MongoDB URI not configured")
class SessionRepositoryMongoTests(unittest.IsolatedAsyncioTestCase):
    async def test_store_hashes_ids_expires_records_and_revokes(self):
        from pymongo import AsyncMongoClient
        from app.repositories.sessions import SessionRepository
        client = AsyncMongoClient(os.environ["CITEWISE_TEST_MONGO_URI"])
        database = client[f"citewise_sessions_{ObjectId()}"]
        try:
            sessions = SessionRepository(database["auth_sessions"])
            await sessions.ensure_indexes()
            now = datetime.now(timezone.utc)
            session_id = await sessions.create("u1", now, now + timedelta(hours=12))
            stored = await database["auth_sessions"].find_one({})
            self.assertNotEqual(stored["_id"], session_id)  # only the hash is stored
            self.assertTrue(await sessions.is_active(session_id, "u1"))
            self.assertFalse(await sessions.is_active(session_id, "u2"))
            self.assertFalse(await sessions.is_active(session_id, "u1", now + timedelta(hours=13)))
            other = await sessions.create("u1", now, now + timedelta(hours=12))
            await sessions.revoke(session_id)
            self.assertFalse(await sessions.is_active(session_id, "u1"))
            self.assertTrue(await sessions.is_active(other, "u1"))
            self.assertEqual(await sessions.revoke_user("u1"), 1)
            self.assertFalse(await sessions.is_active(other, "u1"))
            indexes = await database["auth_sessions"].index_information()
            self.assertEqual(indexes["expires_at_1"]["expireAfterSeconds"], 0)
        finally:
            await client.drop_database(database.name)
            await client.close()


if __name__ == "__main__":
    unittest.main()
