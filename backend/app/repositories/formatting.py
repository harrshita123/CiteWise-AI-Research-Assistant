"""Owner-scoped formatted manuscripts (validation results and the compiled preview PDF)."""
from datetime import datetime, timezone
from uuid import uuid4

from bson import Binary


def now():
    return datetime.now(timezone.utc)


class FormattingArtifactRepository:
    def __init__(self, collection):
        self.collection = collection

    async def ensure_indexes(self):
        await self.collection.create_index([("owner", 1), ("project", 1), ("template", 1), ("created", -1)])
        await self.collection.create_index([("owner", 1), ("project", 1), ("cache_key", 1)])

    async def cached(self, owner, project, cache_key):
        return await self.collection.find_one({"owner": owner, "project": project, "cache_key": cache_key}, {"pdf": 0},
                                              sort=[("created", -1)])

    async def latest(self, owner, project, template=None):
        query = {"owner": owner, "project": project, **({"template": template} if template else {})}
        return await self.collection.find_one(query, {"pdf": 0}, sort=[("created", -1)])

    async def find(self, owner, project, artifact, with_pdf=False):
        return await self.collection.find_one({"_id": artifact, "owner": owner, "project": project}, None if with_pdf else {"pdf": 0})

    async def create(self, record, pdf: bytes | None):
        stamp = now()
        row = {"_id": uuid4().hex, "created": stamp, "updated": stamp, **record}
        if pdf:
            row["pdf"] = Binary(pdf)
        await self.collection.insert_one(row)
        row.pop("pdf", None)
        return row
