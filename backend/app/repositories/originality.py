"""Owner-scoped originality reports. Every read and write filters on the owner, so reports never cross accounts."""
from datetime import datetime, timezone
from uuid import uuid4


def now():
    return datetime.now(timezone.utc)


class OriginalityReportRepository:
    def __init__(self, collection):
        self.collection = collection

    async def ensure_indexes(self):
        await self.collection.create_index([("owner", 1), ("project", 1), ("created", -1)])
        await self.collection.create_index([("owner", 1), ("project", 1), ("cache_key", 1)])

    async def latest(self, owner, project):
        return await self.collection.find_one({"owner": owner, "project": project}, sort=[("created", -1)])

    async def find(self, owner, project, report):
        return await self.collection.find_one({"_id": report, "owner": owner, "project": project})

    async def cached(self, owner, project, cache_key):
        return await self.collection.find_one({"owner": owner, "project": project, "cache_key": cache_key}, sort=[("created", -1)])

    async def history(self, owner, project, limit=20):
        cursor = self.collection.find({"owner": owner, "project": project},
                                      {"matches": 0}).sort("created", -1).limit(limit)
        return [row async for row in cursor]

    async def create(self, report):
        stamp = now()
        record = {"_id": uuid4().hex, "created": stamp, "updated": stamp, **report}
        await self.collection.insert_one(record)
        return record

    async def decisions(self, owner, project):
        """Review decisions recorded on any earlier report of this project, by match id (latest wins)."""
        merged = {}
        cursor = self.collection.find({"owner": owner, "project": project, "decisions": {"$exists": True}},
                                      {"decisions": 1}).sort("created", 1)
        async for row in cursor:
            merged.update(row.get("decisions") or {})
        return merged

    async def decide(self, owner, project, report, match, decision, reason, actor):
        result = await self.collection.update_one(
            {"_id": report, "owner": owner, "project": project, "matches.id": match},
            {"$set": {f"decisions.{match}": {"decision": decision, "reason": reason, "by": actor, "at": now()},
                      "matches.$.review": decision, "matches.$.review_reason": reason, "updated": now()}})
        return bool(result.matched_count)
