"""Transactional admission for hosted inference. Amounts are integer USD micros."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from uuid import uuid4

from pymongo import ReturnDocument
from pymongo.errors import PyMongoError
from pymongo.write_concern import WriteConcern


class HostedAdmissionError(Exception):
    def __init__(self, category, retry_after=None):
        self.category = category
        self.retry_after = retry_after
        super().__init__(category)


@dataclass(frozen=True)
class HostedLimits:
    daily_micros: int
    monthly_micros: int
    qa_daily_micros: int
    studio_daily_micros: int
    concurrency: int
    minute_requests: int
    minute_tokens: int

    def __post_init__(self):
        if any(type(value) is not int or value <= 0 for value in vars(self).values()):
            raise ValueError("Hosted usage limits must be positive integers.")


@dataclass(frozen=True)
class HostedPrice:
    input_micros_per_million: int
    output_micros_per_million: int
    cached_input_micros_per_million: int

    def __post_init__(self):
        if (any(type(value) is not int or value < 0 for value in vars(self).values())
                or not self.input_micros_per_million or not self.output_micros_per_million
                or self.cached_input_micros_per_million > self.input_micros_per_million):
            raise ValueError("Invalid hosted model pricing.")

    def cost(self, incoming, outgoing, cached=0):
        numerator = ((incoming - cached) * self.input_micros_per_million
                     + cached * self.cached_input_micros_per_million
                     + outgoing * self.output_micros_per_million)
        return (numerator + 999_999) // 1_000_000


class HostedUsage:
    """One ledger namespace per provider billing account, shared by Q&A and Studio."""

    def __init__(self, database, account, limits, *, clock=None):
        self.client = database.client
        self.counters = database["hosted_usage_counters"]
        self.attempts = database["hosted_usage_attempts"]
        self.account = account
        self.limits = limits
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        # PyMongo returns naive UTC dates unless the collection requests aware dates.
        self.counters = self.counters.with_options(codec_options=self.counters.codec_options.with_options(tz_aware=True))

    def ensure_indexes(self):
        self.counters.create_index("expires", expireAfterSeconds=0)
        self.counters.with_options(write_concern=WriteConcern("majority")).update_one(
            {"_id": f"{self.account}:active"}, {"$setOnInsert": {"revision": 0}}, upsert=True)
        self.attempts.create_index([("account", 1), ("state", 1), ("expires", 1)])
        self.attempts.create_index([("account", 1), ("operation_key", 1)])
        self.attempts.create_index([("account", 1), ("user", 1), ("created", -1)])

    def check_transactions(self):
        """Startup proof that this deployment supports the multi-document transactions admission needs
        (a replica set or Atlas). Reads one document inside a majority transaction; writes nothing."""
        self._transaction(lambda session: self.counters.find_one({"_id": f"{self.account}:active"}, session=session))

    def _transaction(self, callback):
        try:
            with self.client.start_session() as session:
                return session.with_transaction(callback, write_concern=WriteConcern("majority"))
        except PyMongoError:
            raise HostedAdmissionError("provider_accounting_unavailable") from None

    def admit(self, *, user, lane, model, duplicate_key, operation_key, incoming, outgoing, price, lease_seconds):
        if not user or lane not in {"qa", "studio"}:
            raise HostedAdmissionError("provider_usage_scope_required")
        now = self.clock()
        day, month = now.strftime("%Y-%m-%d"), now.strftime("%Y-%m")
        owner = sha256(user.encode()).hexdigest()
        ref = f"{self.account}:active"
        ticket = uuid4().hex
        expires = now + timedelta(seconds=lease_seconds)
        reserved = price.cost(incoming, outgoing)
        minute = now.strftime("%Y-%m-%dT%H:%M")
        buckets = {
            f"month:{month}": self.limits.monthly_micros,
            f"day:{day}": self.limits.daily_micros,
            f"{lane}:{day}": getattr(self.limits, f"{lane}_daily_micros"),
        }
        token_key = f"{self.account}:minute:{minute}"

        def reserve(session):
            # Every admission writes this document. Concurrent transactions retry
            # against a fresh snapshot before seeing the remaining capacity.
            state = self.counters.find_one_and_update(
                {"_id": ref}, {"$inc": {"revision": 1}}, upsert=True,
                return_document=ReturnDocument.AFTER, session=session,
            )
            active = [item for item in state.get("active", []) if item["expires"] > now]
            if any(item["key"] == duplicate_key for item in active):
                raise HostedAdmissionError("provider_request_in_progress", 1)
            if self.attempts.find_one({"account": self.account, "operation_key": operation_key,
                                       "dispatched": {"$ne": False}}, {"_id": 1}, session=session):
                raise HostedAdmissionError("provider_operation_already_dispatched")
            if state.get("frozen"):
                raise HostedAdmissionError("provider_accounting_unavailable")
            if (until := state.get("cooldown")) and until > now:
                raise HostedAdmissionError("provider_cooldown", int((until - now).total_seconds()) + 1)
            if len(active) >= self.limits.concurrency:
                raise HostedAdmissionError("provider_rate_wait", 1)
            pace = self.counters.find_one({"_id": token_key}, session=session) or {}
            if (pace.get("requests", 0) >= self.limits.minute_requests
                    or pace.get("tokens", 0) + incoming + outgoing > self.limits.minute_tokens):
                raise HostedAdmissionError("provider_rate_wait", 60 - now.second)
            for key, cap in buckets.items():
                identity = {"_id": f"{self.account}:{key}"}
                total = self.counters.find_one(identity, session=session) or {}
                if total.get("committed_micros", 0) + reserved > cap:
                    raise HostedAdmissionError("provider_budget_exhausted")
                self.counters.update_one(identity, {"$inc": {"committed_micros": reserved}},
                                         upsert=True, session=session)
            self.counters.update_one({"_id": token_key}, {"$inc": {"requests": 1, "tokens": incoming + outgoing},
                                     "$setOnInsert": {"expires": now + timedelta(hours=1)}}, upsert=True, session=session)
            active.append({"ticket": ticket, "key": duplicate_key, "expires": expires})
            self.counters.update_one({"_id": ref}, {"$set": {"active": active}}, session=session)
            self.attempts.insert_one({
                "_id": ticket, "account": self.account, "user": owner, "lane": lane, "model": model,
                "created": now, "expires": expires, "state": "reserved", "buckets": list(buckets),
                "operation_key": operation_key,
                "reserved_micros": reserved, "reserved_input_tokens": incoming, "reserved_output_tokens": outgoing,
                "price": vars(price).copy(),
            }, session=session)
            return ticket

        return self._transaction(reserve)

    def settle(self, ticket, usage, *, status=None, category=None, dispatched=True, cooldown=None):
        """Finalize once. A dispatched request with missing usage keeps its full reserve."""
        def finalize(session):
            attempt = self.attempts.find_one({"_id": ticket, "account": self.account, "state": "reserved"},
                                             session=session)
            if attempt is None:
                return False
            actual_cost = None
            if not dispatched:
                actual_cost = 0
            elif usage.input_tokens is not None and usage.output_tokens is not None:
                price = HostedPrice(**attempt["price"])
                # A missing cache split keeps the worst-case hold because actual cost is unknown.
                if usage.cached_tokens is not None or price.cached_input_micros_per_million == price.input_micros_per_million:
                    actual_cost = price.cost(usage.input_tokens, usage.output_tokens, usage.cached_tokens or 0)
            charge = attempt["reserved_micros"] if actual_cost is None else actual_cost
            delta = charge - attempt["reserved_micros"]
            if delta:
                for bucket in attempt["buckets"]:
                    self.counters.update_one({"_id": f"{self.account}:{bucket}"},
                                             {"$inc": {"committed_micros": delta}}, session=session)
            update = {"$pull": {"active": {"ticket": ticket}}}
            if cooldown:
                update["$max"] = {"cooldown": cooldown}
            if (delta > 0 or (usage.input_tokens or 0) > attempt["reserved_input_tokens"]
                    or (usage.output_tokens or 0) > attempt["reserved_output_tokens"]):
                update["$set"] = {"frozen": True}
            self.counters.update_one({"_id": f"{self.account}:active"}, update, session=session)
            self.attempts.update_one({"_id": ticket}, {"$set": {
                "state": "settled" if actual_cost is not None else "usage_unknown",
                "calculated_micros": actual_cost, "accounted_micros": charge,
                "status": status, "category": category, "dispatched": dispatched, **vars(usage),
            }}, session=session)
            return True
        return self._transaction(finalize)

    def reconcile_expired(self, usage):
        """Restart recovery, with no redispatch and no refund for ambiguous attempts."""
        cutoff = self.clock()
        tickets = self.attempts.find({"account": self.account, "state": "reserved", "expires": {"$lte": cutoff}},
                                     projection={"_id": 1}).limit(100)
        return sum(self.settle(row["_id"], usage, category="dispatch_unknown") for row in tickets)
