"""Shared authentication limits backed by expiring atomic MongoDB counters."""
import asyncio
import hmac
from datetime import datetime, timezone
from functools import lru_cache
from ipaddress import ip_address, ip_network
from math import ceil
from time import time

from fastapi import HTTPException, Request
from pydantic import Field
from pydantic_settings import BaseSettings
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError


class AuthLimits(BaseSettings, env_prefix="AUTH_RATE_"):
    window_seconds: int = Field(60, ge=10, le=3600)
    login_network: int = Field(60, ge=1)
    login_account_network: int = Field(10, ge=1)
    signup_network: int = Field(15, ge=1)
    google_network: int = Field(60, ge=1)
    demo_network: int = Field(6, ge=1)
    concurrent: int = Field(4, ge=1, le=32)


@lru_cache
def auth_limits() -> AuthLimits:
    return AuthLimits()


@lru_cache
def auth_slots(scope: str, limit: int) -> asyncio.Semaphore:
    return asyncio.Semaphore(limit)


def client_network(request: Request) -> str:
    # The ASGI server supplies the peer, after applying its trusted-proxy policy.
    try:
        address = ip_address(request.client.host if request.client else "")
    except ValueError:
        return "unavailable"
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped:
        return str(mapped)
    return str(address) if address.version == 4 else str(ip_network((address, 64), strict=False))


class AuthThrottle:
    def __init__(self, collection):
        self.collection = collection

    async def ensure_index(self) -> None:
        await self.collection.create_index("expires_at", expireAfterSeconds=0)

    async def admit(self, key: str, expires_at: datetime, limit: int) -> bool:
        # Saturation prevents a blocked counter from growing indefinitely.
        update = [{"$set": {"expires_at": expires_at, "count": {
            "$min": [limit + 1, {"$add": [{"$ifNull": ["$count", 0]}, 1]}],
        }}}]
        try:
            row = await self.collection.find_one_and_update(
                {"_id": key}, update, upsert=True, return_document=ReturnDocument.AFTER)
        except DuplicateKeyError:
            # Another worker inserted this bucket while this request tried the upsert.
            row = await self.collection.find_one_and_update(
                {"_id": key}, update, return_document=ReturnDocument.AFTER)
        return bool(row and row["count"] <= limit)


async def enforce_auth_limit(request: Request, throttle: AuthThrottle, secret: str,
                             operation: str, email: str | None = None) -> None:
    limits = auth_limits()
    current = time()
    end = (int(current) // limits.window_seconds + 1) * limits.window_seconds
    retry_after = str(max(1, ceil(end - current)))
    expires_at = datetime.fromtimestamp(end, timezone.utc)
    network = client_network(request)
    scopes = [(network, getattr(limits, f"{operation}_network"))]
    if operation == "login" and email:
        scopes.append((f"{network}\0{email.strip().casefold()}", limits.login_account_network))
    try:
        async with asyncio.timeout(2):
            for scope, limit in scopes:
                key = hmac.digest(secret.encode(), f"auth-rate\0{operation}\0{end}\0{scope}".encode(), "sha256").hex()
                if not await throttle.admit(key, expires_at, limit):
                    raise HTTPException(429, "Too many authentication attempts. Please try again shortly.",
                                        headers={"Retry-After": retry_after})
    except (PyMongoError, TimeoutError):
        raise HTTPException(503, "Sign-in and registration are temporarily unavailable. Try again shortly.",
                            headers={"Retry-After": "5"}) from None
