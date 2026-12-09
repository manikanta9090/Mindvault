"""Registration, login, logout, and current-user endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.orm import Session

from app.api.dependencies import CurrentUser
from app.core.config import Settings
from app.core.cookies import clear_auth_cookies, set_auth_cookies
from app.core.database import get_db
from app.schemas.auth import LoginRequest, RegisterRequest, UserResponse
from app.services.auth import login_user, register_user, revoke_session

router = APIRouter(prefix="/auth", tags=["auth"])


def _settings(request: Request) -> Settings:
    return request.app.state.settings


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an account and sign in",
    description=(
        "Creates a user with an Argon2id password hash, starts a server-side "
        "session, and sets the HttpOnly authentication cookie."
    ),
)
def register(
    payload: RegisterRequest,
    request: Request,
    response: Response,
    session: Annotated[Session, Depends(get_db)],
) -> UserResponse:
    settings = _settings(request)
    user, credentials = register_user(
        session,
        email=str(payload.email),
        password=payload.password,
        settings=settings,
    )
    set_auth_cookies(
        response,
        settings,
        session_token=credentials.session_token,
        csrf_token=credentials.csrf_token,
    )
    return UserResponse.model_validate(user)


@router.post(
    "/login",
    response_model=UserResponse,
    summary="Sign in with email and password",
)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    session: Annotated[Session, Depends(get_db)],
) -> UserResponse:
    settings = _settings(request)
    user, credentials = login_user(
        session,
        email=str(payload.email),
        password=payload.password,
        settings=settings,
    )
    set_auth_cookies(
        response,
        settings,
        session_token=credentials.session_token,
        csrf_token=credentials.csrf_token,
    )
    return UserResponse.model_validate(user)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Sign out and revoke the current session",
    description=(
        "Revokes the presented session when it exists and always clears the "
        "authentication cookies, so logging out twice is safe."
    ),
)
def logout(
    request: Request,
    response: Response,
    session: Annotated[Session, Depends(get_db)],
) -> None:
    settings = _settings(request)
    revoke_session(session, request.cookies.get(settings.auth_cookie_name))
    clear_auth_cookies(response, settings)


@router.get(
    "/me",
    response_model=UserResponse,
    summary="Return the authenticated user",
)
def me(user: CurrentUser) -> UserResponse:
    return UserResponse.model_validate(user)
