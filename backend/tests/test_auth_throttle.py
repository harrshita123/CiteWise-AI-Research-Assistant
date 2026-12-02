import asyncio
import os
import re
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from pymongo import AsyncMongoClient
from pymongo.errors import AutoReconnect, DuplicateKeyError

from app.services.auth_throttle import AuthLimits, AuthThrottle, client_network, enforce_auth_limit


class AuthLimiterTests(unittest.TestCase):
    def setUp(self):
        self.counters = {}
        self.app = FastAPI()
        self.limits_patch = patch("app.services.auth_throttle.auth_limits",
                                  return_value=AuthLimits(login_account_network=2, login_network=4, signup_network=2,
                                                          google_network=2, demo_network=2))
        self.limits_patch.start()
        self.addCleanup(self.limits_patch.stop)
        self.admit = AsyncMock(side_effect=self.count)
        self.work = Mock()

        @self.app.post("/{operation}")
        async def route(operation: str, request: Request, email: str = ""):
            await enforce_auth_limit(request, Mock(admit=self.admit), "fixture-secret", operation, email)
            self.work(operation)
            return {"ok": True}

        self.client = TestClient(self.app, client=("192.0.2.7", 1234))
        self.addCleanup(self.client.close)

    async def count(self, key, expires_at, limit):
        self.counters[key] = self.counters.get(key, 0) + 1
        return self.counters[key] <= limit

    def test_login_caps_one_account_without_blocking_another_and_ignores_client_headers(self):
        alice = "/login?email=alice@example.com"
        self.assertEqual(self.client.post(alice).status_code, 200)
        self.assertEqual(self.client.post("/login?email=ALICE%40example.com").status_code, 200)
        blocked = self.client.post(alice, headers={"X-Forwarded-For": "198.51.100.25", "X-Real-IP": "198.51.100.26"})
        self.assertEqual(blocked.status_code, 429)
        self.assertGreaterEqual(int(blocked.headers["retry-after"]), 1)
        self.assertNotIn("alice", blocked.text)
        self.assertEqual(self.client.post("/login?email=bob@example.com").status_code, 200)
        self.assertEqual(self.client.post("/login?email=other@example.com").status_code, 429)
        self.assertEqual(self.work.call_count, 3)
        self.assertTrue(all(len(key) == 64 for key in self.counters))

    def test_signup_google_and_demo_have_separate_network_windows(self):
        with patch("app.services.auth_throttle.time", return_value=119.25) as wall:
            for operation in ("signup", "google", "demo"):
                self.assertEqual(self.client.post(f"/{operation}").status_code, 200)
                self.assertEqual(self.client.post(f"/{operation}").status_code, 200)
                blocked = self.client.post(f"/{operation}")
                self.assertEqual((blocked.status_code, blocked.headers["retry-after"]), (429, "1"))
            wall.return_value = 120.25
            self.assertEqual(self.client.post("/signup").status_code, 200)

    def test_storage_outage_blocks_expensive_authentication_without_disclosing_backend(self):
        self.admit.side_effect = AutoReconnect("private database detail")
        result = self.client.post("/login")
        self.assertEqual(result.status_code, 503)
        self.assertNotIn("private database detail", result.text)
        self.work.assert_not_called()

    def test_ipv6_addresses_group_by_prefix_and_mapped_ipv4_shares_its_ipv4_key(self):
        def network(host):
            return client_network(Mock(client=Mock(host=host)))

        self.assertEqual(network("2001:db8:1234:5678::1"), network("2001:db8:1234:5678::feed"))
        self.assertNotEqual(network("2001:db8:1234:5678::1"), network("2001:db8:1234:5679::1"))
        self.assertEqual(network("::ffff:192.0.2.7"), network("192.0.2.7"))


class MongoCounterTests(unittest.IsolatedAsyncioTestCase):
    async def test_duplicate_upsert_retries_atomic_update_without_upsert(self):
        collection = Mock(find_one_and_update=AsyncMock(side_effect=[DuplicateKeyError("race"), {"count": 3}]))
        counter = AuthThrottle(collection)
        self.assertFalse(await counter.admit("fixture", datetime.now(timezone.utc), 2))
        self.assertTrue(collection.find_one_and_update.await_args_list[0].kwargs["upsert"])
        self.assertNotIn("upsert", collection.find_one_and_update.await_args_list[1].kwargs)

    @unittest.skipUnless(re.fullmatch(r"mongodb://127\.0\.0\.1:\d+", os.environ.get("CITEWISE_AUTH_TEST_MONGO", "")),
                         "requires an isolated loopback MongoDB")
    async def test_concurrent_worker_counters_admit_exactly_the_limit(self):
        uri = os.environ["CITEWISE_AUTH_TEST_MONGO"]
        db = "citewise_auth_test_" + uuid4().hex
        async with AsyncMongoClient(uri) as one, AsyncMongoClient(uri) as two:
            first, second = (AuthThrottle(client[db].buckets) for client in (one, two))
            try:
                await first.ensure_index()
                end = datetime.now(timezone.utc) + timedelta(minutes=2)
                requests = [counter.admit("simultaneous", end, 5) for counter in [first, second] * 12]
                self.assertEqual(sum(await asyncio.gather(*requests)), 5)
                self.assertEqual((await first.collection.find_one({"_id": "simultaneous"}))["count"], 6)
                self.assertEqual((await first.collection.index_information())["expires_at_1"]["expireAfterSeconds"], 0)
            finally:
                await one.drop_database(db)
