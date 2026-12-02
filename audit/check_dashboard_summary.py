"""Measure owner-scoped Dashboard query counts against disposable loopback data."""
import argparse
import asyncio
import re
from uuid import uuid4

from pymongo import AsyncMongoClient, monitoring

from app.repositories.papers import PaperRepository


class Counter(monitoring.CommandListener):
    def __init__(self):
        self.commands = []

    def started(self, event):
        if event.command_name in {"aggregate", "count", "find", "getMore"}:
            self.commands.append(event.command_name)

    def succeeded(self, event):
        pass

    def failed(self, event):
        pass


async def check(uri, expected):
    counter = Counter()
    name = "citewise_summary_audit_" + uuid4().hex
    async with AsyncMongoClient(uri, event_listeners=[counter], serverSelectionTimeoutMS=2000) as mongo:
        try:
            store = PaperRepository(mongo[name].papers)
            await store.ensure_indexes()
            statuses = ["ready", "ready", "processing", "failed", "needs_review", "not_research", None]
            await store.collection.insert_many([
                {"owner_id": "owner-fixture", "file_hash": str(index), "status": status}
                for index, status in enumerate(statuses)
            ] + [{"owner_id": "other-fixture", "file_hash": "fixture", "status": "ready"}])
            for owner, wanted in (
                ("owner-fixture", {"total": 7, "ready": 2, "processing": 1, "failed": 1}),
                ("empty-fixture", {"total": 0, "ready": 0, "processing": 0, "failed": 0}),
            ):
                counter.commands.clear()
                assert await store.summary_for_user(owner) == wanted
                assert len(counter.commands) == expected, counter.commands
                print(f"PASS {owner}: {len(counter.commands)} database commands, counts compatible")
        finally:
            await mongo.drop_database(name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mongo", default="mongodb://127.0.0.1:27017")
    parser.add_argument("--expect-commands", type=int, required=True)
    options = parser.parse_args()
    if not re.fullmatch(r"mongodb://127\.0\.0\.1:\d+", options.mongo):
        parser.error("Use a disposable loopback Mongo database.")
    asyncio.run(check(options.mongo, options.expect_commands))
