"""Authentication cookie helpers shared by the auth routes and dependencies."""

from __future__ import annotations

from fastapi import Response

from app.core.config import Settings

# A fixed, readable companion cookie name keeps the frontend simple even when
# the HttpOnly session cookie name is configured differently.
CSRF_COOKIE_NAME = "mindvault_csrf"
CSRF_HEADER_NAME = "X-CSRF-Token"


def _cookie_common(settings: Settings) -> dict[str, object]:
    return {
        "path": "/",
        "secure": settings.auth_cookie_secure,
        "samesite": settings.auth_cookie_samesite,
        "domain": settings.auth_cookie_domain,
    }


def set_auth_cookies(
    response: Response,
    settings: Settings,
    *,
    session_token: str,
    csrf_token: str | None,
) -> None:
    """Attach the HttpOnly session cookie and optional readable CSRF cookie."""

    common = _cookie_common(settings)
    max_age = settings.auth_session_ttl_seconds
    response.set_cookie(
        key=settings.auth_cookie_name,
        value=session_token,
        httponly=True,
        max_age=max_age,
        **common,
    )
    if csrf_token is not None:
        response.set_cookie(
            key=CSRF_COOKIE_NAME,
            value=csrf_token,
            httponly=False,
            max_age=max_age,
            **common,
        )


def clear_auth_cookies(response: Response, settings: Settings) -> None:
    """Delete both cookies with parameters matching how they were set."""

    common = _cookie_common(settings)
    response.delete_cookie(
        key=settings.auth_cookie_name,
        httponly=True,
        **common,
    )
    response.delete_cookie(
        key=CSRF_COOKIE_NAME,
        httponly=False,
        **common,
    )


__all__ = [
    "CSRF_COOKIE_NAME",
    "CSRF_HEADER_NAME",
    "clear_auth_cookies",
    "set_auth_cookies",
]
