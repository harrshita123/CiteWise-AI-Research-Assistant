import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from fastapi import HTTPException, Response, status
from google.auth import exceptions as google_auth_exceptions
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2 import id_token
from jwt import InvalidTokenError
from pwdlib import PasswordHash

from .config import Settings, get_settings
from .telemetry import event

password_hash = PasswordHash.recommended()
dummy_password_hash = password_hash.hash("citewise-dummy-password")


def _verify_google_credential(credential: str, client_id: str) -> dict[str, Any]:
    return id_token.verify_oauth2_token(credential, GoogleRequest(), client_id)


async def verify_google_credential(credential: str) -> dict[str, Any]:
    settings = get_settings()

    try:
        profile = await asyncio.to_thread(
            _verify_google_credential,
            credential,
            settings.google_client_id,
        )
    except (ValueError, google_auth_exceptions.GoogleAuthError) as error:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Google sign-in could not be verified.",
        ) from error

    if profile.get("iss") not in {"accounts.google.com", "https://accounts.google.com"}:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Google sign-in came from an unexpected issuer.",
        )

    if profile.get("email_verified") is not True:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Google account email must be verified.",
        )

    if not profile.get("sub") or not profile.get("email"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Google sign-in did not include the required account details.",
        )

    return profile


def hash_password(password: str) -> str:
    return password_hash.hash(password)


def verify_password(password: str, stored_hash: str) -> bool:
    return password_hash.verify(password, stored_hash)


# Sliding sessions: each cookie lasts `session_duration_minutes` and is reissued while the person is actively using
# CiteWise (the browser marks such requests with ACTIVITY_HEADER; background polling does not). A session never outlives
# `session_max_hours` after sign-in (the `auth_time` claim), and a server-side record lets sign-out revoke it.
ACTIVITY_HEADER = "X-CiteWise-Activity"
SESSION_REFRESH_AFTER = timedelta(minutes=5)


@dataclass(frozen=True)
class SessionClaims:
    subject: str
    session_id: str | None  # None only for cookies issued before server-side sessions existed
    auth_time: datetime
    issued_at: datetime
    expires_at: datetime


def session_limit(auth_time: datetime, settings: Settings) -> datetime:
    return auth_time + timedelta(hours=settings.session_max_hours)


def create_session_token(user_id: str, settings: Settings, *, session_id: str | None = None,
                         auth_time: datetime | None = None, now: datetime | None = None) -> str:
    issued_at = now or datetime.now(timezone.utc)
    auth_time = auth_time or issued_at
    expires_at = min(issued_at + timedelta(minutes=settings.session_duration_minutes), session_limit(auth_time, settings))
    claims = {"sub": user_id, "type": "session", "iat": issued_at, "exp": expires_at,
              "auth_time": int(auth_time.timestamp())}
    if session_id:
        claims["sid"] = session_id
    return jwt.encode(claims, settings.session_signing_secret, algorithm="HS256")


def _invalid(detail: str = "Your session is invalid.") -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail)


def read_session(token: str, settings: Settings, now: datetime | None = None) -> SessionClaims:
    try:
        payload = jwt.decode(
            token,
            settings.session_signing_secret,
            algorithms=["HS256"],
            options={"require": ["sub", "exp", "iat"]},
        )
    except InvalidTokenError as error:
        raise _invalid("Your session is invalid or has expired.") from error

    if payload.get("type") != "session":
        raise _invalid()

    subject = payload.get("sub")
    if not isinstance(subject, str) or not subject:
        raise _invalid()
    session_id = payload.get("sid")
    if session_id is not None and (not isinstance(session_id, str) or not session_id):
        raise _invalid()
    issued_at = datetime.fromtimestamp(payload["iat"], timezone.utc)
    auth_value = payload.get("auth_time", payload["iat"])
    if not isinstance(auth_value, (int, float)) or isinstance(auth_value, bool):
        raise _invalid()
    auth_time = datetime.fromtimestamp(auth_value, timezone.utc)
    if auth_time > issued_at or (now or datetime.now(timezone.utc)) >= session_limit(auth_time, settings):
        raise _invalid("Your session has reached its maximum length. Please sign in again.")
    return SessionClaims(subject, session_id, auth_time, issued_at, datetime.fromtimestamp(payload["exp"], timezone.utc))


def read_session_subject(token: str, settings: Settings) -> str:
    return read_session(token, settings).subject


def refreshed_session_token(claims: SessionClaims, settings: Settings, now: datetime | None = None) -> str | None:
    """A new cookie value when an active person's session is due for renewal, else None.

    Only server-side sessions slide; nothing is extended past the absolute limit."""
    now = now or datetime.now(timezone.utc)
    if not claims.session_id or now - claims.issued_at < SESSION_REFRESH_AFTER:
        return None
    if claims.expires_at >= session_limit(claims.auth_time, settings):
        return None
    return create_session_token(claims.subject, settings, session_id=claims.session_id, auth_time=claims.auth_time, now=now)


def session_cookie_header(token: str, settings: Settings, now: datetime | None = None) -> tuple[bytes, bytes]:
    """The Set-Cookie header for a session token, with the same attributes as sign-in uses."""
    expires = datetime.fromtimestamp(jwt.decode(token, options={"verify_signature": False})["exp"], timezone.utc)
    max_age = max(0, int((expires - (now or datetime.now(timezone.utc))).total_seconds()))
    response = Response()
    response.set_cookie(key=settings.session_cookie_name, value=token, httponly=True, secure=settings.session_cookie_secure,
                        samesite="lax", max_age=max_age, path="/")
    return next((name, value) for name, value in response.raw_headers if name == b"set-cookie")


class SessionRefresh:
    """Adds the renewed session cookie chosen during authentication to the outgoing response."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def with_cookie(message):
            if message["type"] == "http.response.start" and message["status"] < 500:
                header = scope.get("state", {}).get("session_cookie")
                if header:
                    message = {**message, "headers": [*message.get("headers", []), header]}
            await send(message)

        await self.app(scope, receive, with_cookie)


UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def cross_site_write(method, path, origin, fetch_site, allowed_origins):
    """True for a state-changing API request that a browser sent from a page outside the allowed origins.

    SameSite=Lax keeps the session cookie off cross-site requests, but a "same-site" page (any other host under the
    same registrable domain, which for a shared DNS name like sslip.io can be anyone's) still sends it, and a form or
    a request without a body needs no CORS preflight. Browsers send ``Origin`` on every such request, so a write is
    refused when ``Origin`` names another site, or when it is missing but ``Sec-Fetch-Site`` says the request came
    from another origin. Clients that send neither (scripts, health checks) are unaffected; they hold no browser cookie
    an attacker could borrow.
    """
    if method not in UNSAFE_METHODS or not path.startswith("/api/"):
        return False
    if origin is not None:
        return origin not in allowed_origins
    return fetch_site in {"cross-site", "same-site"}


class OriginGuard:
    """Refuses browser writes from other origins for every API route, before authentication or body parsing."""

    def __init__(self, app, allowed_origins):
        self.app = app
        self.allowed_origins = frozenset(allowed_origins)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = {key: value for key, value in scope.get("headers", []) if key in (b"origin", b"sec-fetch-site")}
            origin, fetch_site = headers.get(b"origin"), headers.get(b"sec-fetch-site")
            if cross_site_write(scope["method"], scope["path"], origin.decode("latin-1") if origin is not None else None,
                                fetch_site.decode("latin-1") if fetch_site is not None else None, self.allowed_origins):
                event("request_origin_rejected", component="SECURITY", method=scope["method"], path=scope["path"],
                      fetch_site=fetch_site.decode("latin-1") if fetch_site is not None else None, status=403)
                response = Response('{"detail":"This request origin is not allowed."}', status_code=403,
                                    media_type="application/json")
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
