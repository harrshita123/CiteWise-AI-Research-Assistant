from typing import Any

from fastapi import Depends, HTTPException, Request, status

from .config import get_settings
from .models import UserResponse
from .providers.ollama_admission import ollama_owner, ollama_pilot_admin
from .repositories.users import UserRepository
from .security import ACTIVITY_HEADER, read_session, refreshed_session_token, session_cookie_header
from .telemetry import recommendation_active, stage


def get_user_repository(request: Request) -> UserRepository:
    return request.app.state.user_repository


def to_user_response(user: dict[str, Any]) -> UserResponse:
    return UserResponse(
        id=str(user["_id"]),
        email=user["email"],
        name=user.get("name"),
        role=user["role"],
    )


async def get_current_user(
    request: Request,
    user_repository: UserRepository = Depends(get_user_repository),
) -> UserResponse:
    settings = get_settings()
    with stage("recommendation_auth" if recommendation_active() else "session_validation"):
        token = request.cookies.get(settings.session_cookie_name)
        if not token:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Sign in is required.")
        claims = read_session(token, settings)
        if claims.session_id:
            sessions = getattr(request.app.state, "session_repository", None)
            if sessions is None or not await sessions.is_active(claims.session_id, claims.subject):
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Your session has ended. Please sign in again.")
        user = await user_repository.find_by_id(claims.subject)

        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Your account is no longer available.",
            )
        # Renew only for requests the browser marks as recent user activity, never for background polling alone.
        if request.headers.get(ACTIVITY_HEADER) == "1" and (renewed := refreshed_session_token(claims, settings)):
            request.state.session_cookie = session_cookie_header(renewed, settings)

    current_user = to_user_response(user)
    token = ollama_pilot_admin.set(settings.ollama_pilot_admin_only and current_user.role == "admin")
    owner_token = ollama_owner.set(current_user.id)
    try:
        yield current_user
    finally:
        ollama_owner.reset(owner_token)
        ollama_pilot_admin.reset(token)


async def require_admin(current_user: UserResponse = Depends(get_current_user)) -> UserResponse:
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator access is required.",
        )

    return current_user
