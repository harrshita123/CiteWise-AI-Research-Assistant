"""Server-side sign-in sessions, so signing out revokes the session cookie before it expires.

Only a SHA-256 hash of the random session id is stored; the id itself lives inside the signed cookie.
Records expire on their own (TTL index) at the absolute session limit.
"""
from datetime import datetime, timezone
from hashlib import sha256
from secrets import token_urlsafe
from typing import Any

from pymongo.asynchronous.collection import AsyncCollection


def _key(session_id: str) -> str:
    return sha256(session_id.encode()).hexdigest()


class SessionRepository:
    def __init__(self, collection: AsyncCollection[dict[str, Any]]):
        self.collection = collection

    async def ensure_indexes(self) -> None:
        await self.collection.create_index("expires_at", expireAfterSeconds=0)
        await self.collection.create_index("user_id")

    async def create(self, user_id: str, auth_time: datetime, expires_at: datetime) -> str:
        session_id = token_urlsafe(32)
        await self.collection.insert_one({"_id": _key(session_id), "user_id": user_id, "auth_time": auth_time,
                                          "expires_at": expires_at, "revoked_at": None})
        return session_id

    async def is_active(self, session_id: str, user_id: str, now: datetime | None = None) -> bool:
        record = await self.collection.find_one({"_id": _key(session_id)}, {"user_id": 1, "expires_at": 1, "revoked_at": 1})
        if not record or record.get("user_id") != user_id or record.get("revoked_at"):
            return False
        expires = record["expires_at"]
        if expires.tzinfo is None:  # MongoDB returns naive UTC datetimes by default
            expires = expires.replace(tzinfo=timezone.utc)
        return expires > (now or datetime.now(timezone.utc))

    async def revoke(self, session_id: str) -> None:
        await self.collection.update_one({"_id": _key(session_id), "revoked_at": None},
                                         {"$set": {"revoked_at": datetime.now(timezone.utc)}})

    async def revoke_user(self, user_id: str) -> int:
        """Ends every session of one account (for a future password change or account action)."""
        result = await self.collection.update_many({"user_id": user_id, "revoked_at": None},
                                                   {"$set": {"revoked_at": datetime.now(timezone.utc)}})
        return result.modified_count
