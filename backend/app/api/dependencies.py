"""Reusable authentication dependencies for protected routes."""

from __future__ import annotations

from secrets import compare_digest
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.cookies import CSRF_COOKIE_NAME, CSRF_HEADER_NAME
from app.core.database import get_db
from app.core.security import hash_session_token
from app.models import User
from app.services.auth import (
    AuthenticationError,
    CsrfTokenError,
    session_for_token,
    user_for_session,
)

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _verify_csrf(request: Request, auth_session: object, settings: Settings) -> None:
    """Validate the double-submit token when CSRF protection is enabled."""

    if not settings.auth_csrf_protection:
        return
    if request.method.upper() in _SAFE_METHODS:
        return

    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    header_token = request.headers.get(CSRF_HEADER_NAME)
    if (
        not cookie_token
        or not header_token
        or not compare_digest(cookie_token, header_token)
    ):
        raise CsrfTokenError()

    stored_hash = getattr(auth_session, "csrf_token_hash", None)
    if not stored_hash or not compare_digest(
        hash_session_token(header_token), stored_hash
    ):
        raise CsrfTokenError()


def get_current_user(
    request: Request,
    session: Annotated[Session, Depends(get_db)],
) -> User:
    """Resolve the active user owning the session cookie, or raise 401."""

    settings: Settings = request.app.state.settings
    token = request.cookies.get(settings.auth_cookie_name)
    auth_session = session_for_token(
        session,
        token,
        use_csrf=settings.auth_csrf_protection,
    )
    if auth_session is None:
        raise AuthenticationError()

    user = user_for_session(session, auth_session)
    if user is None:
        raise AuthenticationError()

    _verify_csrf(request, auth_session, settings)
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


__all__ = ["CurrentUser", "get_current_user"]
