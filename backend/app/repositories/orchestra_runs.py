"""Owner-scoped, fenced manuscript job storage."""
from datetime import datetime, timedelta, timezone
from asyncio import Lock

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError


ACTIVE = ("pending", "running")
LEASE = timedelta(minutes=4)
MAX_STEP_RETRIES = 2


def now():
    return datetime.now(timezone.utc)


# Proposals awaiting the author stay listed so they restore on reopen; assistant answers also wait here.
WAITING_LIMIT = 200


class OrchestraRunRepository:
    def __init__(self, collection):
        self.collection = collection
        self.admission_lock = Lock()

    async def has_active_model_run(self, owner=None):
        query = {"status": {"$in": ACTIVE}, "requires_model": True}
        if owner is not None:
            query["owner"] = owner
        if owner:
            return bool(await self.collection.find_one(query, {"_id": 1}))
        return await self.collection.count_documents(query, limit=12) >= 12

    async def ensure_indexes(self):
        await self.collection.create_index([("owner", 1), ("project", 1), ("created", -1)])
        await self.collection.create_index([("status", 1), ("created", 1), ("lease_until", 1)])

    async def create(self, job):
        try:
            await self.collection.insert_one(job)
        except DuplicateKeyError:
            job = await self.find(job["owner"], job["project"], job["_id"])
        return job

    async def find(self, owner, project, run):
        return await self.collection.find_one({"owner": owner, "project": project, "_id": run})

    async def list(self, owner, project):
        """The 12 most recent runs, plus older ones still waiting for the author or still working, so a proposal awaiting
        review is restored on reopen however many newer runs there are. Newest first."""
        base = {"owner": owner, "project": project}
        recent = await self.collection.find(base).sort("created", -1).limit(12).to_list(12)
        waiting = await self.collection.find({**base, "status": {"$in": ["awaiting_review", "running", "queued", "pending"]}}
                                             ).sort("created", -1).limit(WAITING_LIMIT).to_list(WAITING_LIMIT)
        listed = {row["_id"] for row in recent}
        rows = recent + [row for row in waiting if row["_id"] not in listed]
        return sorted(rows, key=lambda row: (row.get("created") is not None, row.get("created") or 0), reverse=True)

    async def accepted_figures(self, owner, project, limit=8):
        """Figure runs the author accepted, newest first (not limited to the most recent runs of other kinds)."""
        return await self.collection.find({"owner": owner, "project": project, "request.task": "figure", "decision": "accepted"}
                                          ).sort("created", -1).limit(limit).to_list(limit)

    @staticmethod
    def fence(job):
        return {"_id": job["_id"], "status": "running", "lease": job["lease"], "cursor": job["cursor"]}

    async def claim(self, lease, model_available, *, fair=False, refinement_available=False):
        expired = now()
        await self.collection.update_many({"status": "running", "lease_until": {"$lt": expired}},
            {"$set": {"status": "failed", "reason": "worker_interrupted", "updated": expired},
             "$unset": {"lease": "", "lease_until": ""}})
        query = {"status": "pending", "$or": [{"ready_at": {"$exists": False}}, {"ready_at": {"$lte": expired}}]}
        if not model_available:
            if refinement_available:
                query["$and"] = [{"$or": [{"requires_model": False}, {"request.task": "refine_text"}]}]
            else:
                query["requires_model"] = False
        order = [("updated", 1), ("created", 1)] if fair else [("created", 1)]
        return await self.collection.find_one_and_update(query, {"$set": {"status": "running", "lease": lease,
            "lease_until": expired + LEASE, "updated": expired, "progress": "preparing"}}, sort=order, return_document=ReturnDocument.AFTER)

    async def reserve(self, job, token_reservation):
        query = self.fence(job)
        query["dispatches"] = {"$lt": job["request_limit"]}
        query["reserved_tokens"] = {"$lte": job["token_limit"] - token_reservation}
        result = await self.collection.update_one(query, {
            "$inc": {"dispatches": 1, "reserved_tokens": token_reservation},
            "$set": {"updated": now()},
        })
        return bool(result.matched_count)

    async def release_undispatched(self, job, token_reservation):
        await self.collection.update_one(self.fence(job), {
            "$inc": {"dispatches": -1, "reserved_tokens": -token_reservation},
        })

    async def finish_step(self, job, artifact, final_status="awaiting_review", extend=None):
        """Record a finished step. ``extend`` appends stages decided by this step (a bounded originality revision)."""
        complete = job["cursor"] + 1 == len(job["stages"]) and not extend
        status = final_status if complete else "pending"
        fields = {"status": status, "updated": now()}
        if complete and final_status == "completed":
            fields["decision"] = "accepted"
        push = {"artifacts": artifact}
        increments = {"cursor": 1}
        if extend:
            push["stages"] = {"$each": list(extend)}
            increments["expected_dispatches"] = sum(row.get("estimated_batches", 1) for row in extend
                                                    if row["role"] not in {"originality_check", "originality_literature", "originality_outline", "publication_format", "references"})
        result = await self.collection.update_one(self.fence(job), {"$push": push,
            "$inc": increments, "$set": fields,
            "$unset": {"lease": "", "lease_until": "", "reason": "", "ready_at": "", "step_retries": ""}})
        return bool(result.matched_count)

    async def advance_version(self, job, version):
        """Record a project version written by this job's own step (progressive saving)."""
        result = await self.collection.update_one(self.fence(job), {"$set": {"project_version": version, "updated": now()}})
        return bool(result.matched_count)

    async def fail(self, job, reason, retry_at=None):
        stamp = now()
        fields = {"status": "failed", "reason": reason, "updated": stamp}
        if retry_at or reason == "provider_rate_limited":
            fields["retry_at"] = retry_at or stamp + timedelta(seconds=60)
        await self.collection.update_one(self.fence(job), {"$set": fields, "$unset": {"lease": "", "lease_until": ""}})

    async def progress(self, job, phase):
        await self.collection.update_one(self.fence(job), {"$set": {"progress": phase, "updated": now()}})

    async def expire_pending_refinements(self, timeout):
        stamp = now()
        await self.collection.update_many(
            {"status": "pending", "request.task": "refine_text", "requires_model": True,
             "updated": {"$lt": stamp - timedelta(seconds=timeout)}},
            {"$set": {"status": "failed", "reason": "ollama_queue_timeout", "updated": stamp}})

    async def defer(self, job, reason, ready, provider_retry=False, *, retry_limit=MAX_STEP_RETRIES):
        if provider_retry and job.get("step_retries", 0) >= retry_limit:
            await self.fail(job, reason)
            return False
        operation = {"$set": {"status": "pending", "reason": reason, "ready_at": ready, "updated": now()},
                     "$unset": {"lease": "", "lease_until": ""}}
        if provider_retry:
            operation["$inc"] = {"step_retries": 1, "retry_count": 1}
        result = await self.collection.update_one(self.fence(job), operation)
        return bool(result.matched_count)

    async def cancel(self, owner, project, run):
        result = await self.collection.update_one({"owner": owner, "project": project, "_id": run, "status": {"$in": ACTIVE}},
            {"$set": {"status": "cancelled", "updated": now()}, "$unset": {"lease": "", "lease_until": ""}})
        return bool(result.matched_count)

    async def retry(self, owner, project, run):
        result = await self.collection.update_one({"owner": owner, "project": project, "_id": run,
            "status": {"$in": ["failed", "cancelled"]},
            "reason": {"$nin": ["budget_exhausted", "provider_request_exceeds_budget", "provider_accounting_unavailable", "research_context_changed"]},
            "$or": [{"retry_at": {"$exists": False}}, {"retry_at": {"$lte": now()}}]},
            {"$set": {"status": "pending", "updated": now()}, "$inc": {"retry_count": 1},
             "$unset": {"retry_at": "", "reason": "", "step_retries": "", "ready_at": "", "progress": ""}})
        return bool(result.matched_count)

    async def review(self, owner, project, run, decision, version, *, partial=False):
        statuses = ["awaiting_review", "failed", "cancelled"] if partial else ["awaiting_review"]
        result = await self.collection.update_one({"owner": owner, "project": project, "_id": run,
            "status": {"$in": statuses}, "project_version": version},
            {"$set": {"status": "completed", "decision": decision, "updated": now()}})
        return bool(result.matched_count)
