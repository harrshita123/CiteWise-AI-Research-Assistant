"""Owner-scoped manuscript snapshots with optimistic concurrency."""
from datetime import datetime, timezone

from pymongo.errors import DuplicateKeyError


class ProjectConflict(Exception):
    pass


class ProjectDeleted(Exception):
    pass


class StudioProjectRepository:
    def __init__(self, collection):
        self.collection = collection

    async def ensure_indexes(self):
        await self.collection.create_index([("owner_id", 1), ("saved_at", -1)])

    async def list(self, owner, offset, limit):
        cursor = self.collection.find({"owner_id": owner, "deleted_at": {"$exists": False}}).sort([("saved_at", -1), ("_id", 1)]).skip(offset).limit(limit)
        return [self.public(row) async for row in cursor]

    async def titles_using(self, owner, paper_id, limit=5):
        """Titles of the owner's projects that approve this library paper as a source."""
        cursor = self.collection.find({"owner_id": owner, "deleted_at": {"$exists": False}, "project.approved": paper_id},
                                      {"project.title": 1, "project.topic": 1}).limit(limit)
        return [(row.get("project") or {}).get("title") or (row.get("project") or {}).get("topic") or "Untitled project"
                async for row in cursor]

    async def find(self, owner, project_id):
        row = await self.collection.find_one({"_id": f"{owner}:{project_id}", "owner_id": owner, "deleted_at": {"$exists": False}})
        return self.public(row) if row else None

    @staticmethod
    def public(row):
        return {"project": row["project"], "version": row["version"]}

    async def delete(self, owner, project_id):
        key = {"_id": f"{owner}:{project_id}", "owner_id": owner}
        # Preserve a tombstone even for a project created only in a browser. A stale autosave must not revive it.
        update = {"$set": {"deleted_at": datetime.now(timezone.utc)}, "$unset": {"project": ""}}
        try:
            await self.collection.update_one(key, update, upsert=True)
        except DuplicateKeyError:
            await self.collection.update_one(key, update)

    async def save(self, owner, project_id, version, project):
        key = {"_id": f"{owner}:{project_id}", "owner_id": owner}
        changes = {"project": project, "saved_at": datetime.now(timezone.utc)}
        if version == 0:
            try:
                await self.collection.insert_one({**key, **changes, "version": 1})
                return 1
            except DuplicateKeyError:
                pass
        else:
            result = await self.collection.update_one({**key, "version": version, "deleted_at": {"$exists": False}}, {"$set": changes, "$inc": {"version": 1}})
            if result.matched_count:
                return version + 1
        # A retry may follow a successful write whose response was lost.
        existing = await self.find(owner, project_id)
        if existing and existing["project"] == project:
            return existing["version"]
        if await self.collection.find_one({**key, "deleted_at": {"$exists": True}}, {"_id": 1}):
            raise ProjectDeleted
        raise ProjectConflict
