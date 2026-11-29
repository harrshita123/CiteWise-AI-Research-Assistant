"""Short-lived cache of locally validated structured stage inputs and results."""
from datetime import timedelta

from pymongo.errors import DuplicateKeyError

from .orchestra_runs import now


class OrchestraCache:
    def __init__(self, collection):
        self.collection = collection

    async def ensure_indexes(self):
        await self.collection.create_index("expires", expireAfterSeconds=0)

    async def fetch(self, key):
        record = await self.collection.find_one({"_id": key, "expires": {"$gt": now()}})
        return record.get("value") if record else None

    async def save(self, key, value):
        try:
            await self.collection.update_one({"_id": key}, {"$set": {
                "value": value, "expires": now() + timedelta(days=2),
            }}, upsert=True)
        except DuplicateKeyError:
            pass
