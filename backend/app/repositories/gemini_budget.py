"""Shared MongoDB admission ledger for a single Gemini Cloud project."""
from dataclasses import dataclass
from datetime import timedelta
from uuid import uuid4

from pymongo.errors import DuplicateKeyError
from bson.codec_options import CodecOptions

from ..providers.gemini_transport import cost_micros
from .orchestra_runs import now

MINUTE = timedelta(minutes=1)
DAY = timedelta(days=1)
# Reserve for the full documented text output capacity including reasoning,
# until the response supplies authoritative input/output/total usage.
OUTPUT_RESERVATION = 65_536


@dataclass(frozen=True)
class BudgetLimits:
    minute_requests: int
    daily_requests: int
    minute_input_tokens: int
    daily_tokens: int
    daily_micros: int


class GeminiAdmissionError(RuntimeError):
    def __init__(self, category, retry_at=None):
        super().__init__(category)
        self.category, self.retry_at = category, retry_at


class GeminiBudget:
    def __init__(self, collection, scope, limits, *, combined_minute=False, free_only=False):
        self.collection = collection.with_options(codec_options=CodecOptions(tz_aware=True))
        self.scope, self.limits = scope, limits
        self.combined_minute = combined_minute
        self.free_only = free_only

    async def _ledger(self):
        ledger = await self.collection.find_one({"_id": self.scope})
        if ledger is None:
            try:
                await self.collection.insert_one({"_id": self.scope, "revision": 0, "attempts": []})
            except DuplicateKeyError:
                pass
            ledger = await self.collection.find_one({"_id": self.scope})
        return ledger

    async def admit(self, model, input_tokens, output_tokens=OUTPUT_RESERVATION):
        attempt_id = uuid4().hex
        reservation = input_tokens + output_tokens
        dollars = 0 if self.free_only else cost_micros(model, input_tokens, output_tokens)
        minute_tokens = reservation if self.combined_minute else input_tokens
        limits = self.limits
        if minute_tokens > limits.minute_input_tokens or reservation > limits.daily_tokens or dollars > limits.daily_micros:
            raise GeminiAdmissionError("provider_request_exceeds_budget")
        for _ in range(24):
            stamp, ledger = now(), await self._ledger()
            cooldown = ledger.get("cooldown")
            if cooldown and cooldown > stamp:
                raise GeminiAdmissionError("provider_cooldown", cooldown)
            daily = [row for row in ledger["attempts"] if row["at"] > stamp - DAY]
            minute = [row for row in daily if row["at"] > stamp - MINUTE]
            if (len(daily) >= limits.daily_requests or sum(row["tokens"] for row in daily) + reservation > limits.daily_tokens
                    or sum(row["cost"] for row in daily) + dollars > limits.daily_micros):
                raise GeminiAdmissionError("provider_budget_exhausted", min(row["at"] for row in daily) + DAY)
            if len(minute) >= limits.minute_requests or sum(row.get("minute_tokens", row["input"]) for row in minute) + minute_tokens > limits.minute_input_tokens:
                raise GeminiAdmissionError("provider_rate_wait", min(row["at"] for row in minute) + MINUTE)
            daily.append({"id": attempt_id, "at": stamp, "model": model, "tokens": reservation, "input": input_tokens,
                          "minute_tokens": minute_tokens,
                          "cost": dollars, "state": "reserved"})
            result = await self.collection.update_one({"_id": self.scope, "revision": ledger["revision"]},
                {"$set": {"attempts": daily}, "$inc": {"revision": 1}})
            if result.matched_count:
                return attempt_id
        raise GeminiAdmissionError("provider_rate_wait", now() + timedelta(seconds=2))

    async def settle(self, attempt, model, usage, retry_at=None, *, dispatched=True):
        incoming, total = usage.get("input_tokens"), usage.get("total_tokens")
        fields = {"attempts.$.state": "dispatched" if dispatched else "released",
                  "attempts.$.http_status": usage.get("http_status"),
                  "attempts.$.output": usage.get("output_tokens"),
                  "attempts.$.reasoning": usage.get("reasoning_tokens")}
        if not dispatched:
            await self.collection.update_one({"_id": self.scope, "attempts.id": attempt},
                {"$pull": {"attempts": {"id": attempt}}, "$inc": {"revision": 1}})
            return
        if type(incoming) is int and type(total) is int and 0 <= incoming <= total:
            fields["attempts.$.tokens"] = total
            fields["attempts.$.cost"] = 0 if self.free_only else cost_micros(model, incoming, total - incoming)
            fields["attempts.$.actual_input"] = incoming
        if retry_at:
            # Publish the provider-wide cooldown before allowing any future work.
            await self.collection.update_one({"_id": self.scope}, {"$max": {"cooldown": retry_at}, "$inc": {"revision": 1}})
        await self.collection.update_one({"_id": self.scope, "attempts.id": attempt},
            {"$set": fields, "$inc": {"revision": 1}})
