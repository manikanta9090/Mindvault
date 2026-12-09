"""Registration, login, session resolution, and revocation.

Sessions are opaque random tokens stored only as SHA-256 digests. Every
authenticated request revalidates the session's expiry and revocation state
against SQLite, so logout and administrative revocation take effect immediately.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import delete, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import AppError
from app.core.security import (
    generate_csrf_token,
    generate_session_token,
    hash_password,
    hash_session_token,
    needs_rehash,
    verify_dummy_password,
    verify_password,
)
from app.models import AuthSession, User
from app.schemas.auth import normalize_email


class AuthenticationError(AppError):
    """No valid authenticated session was supplied."""

    status_code = 401
    code = "unauthorized"
    default_message = "Authentication is required."


class InvalidCredentialsError(AuthenticationError):
    """The email/password pair is wrong; the message is deliberately generic."""

    code = "invalid_credentials"
    default_message = "Email or password is incorrect."


class InactiveAccountError(AuthenticationError):
    """The account exists but has been disabled."""

    code = "account_inactive"
    default_message = "This account is not active."


class EmailAlreadyRegisteredError(AppError):
    """Registration attempted to reuse an existing email address."""

    status_code = 409
    code = "email_already_registered"
    default_message = "An account with this email already exists."


class CsrfTokenError(AppError):
    """A state-changing request lacked a valid CSRF token."""

    status_code = 403
    code = "csrf_failed"
    default_message = "The request could not be verified. Please refresh and try again."


@dataclass(frozen=True)
class SessionCredentials:
    """Raw cookie values returned exactly once when a session is created."""

    session_token: str
    csrf_token: str | None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    """Normalize SQLite's naive datetimes before comparisons."""

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _new_session(user: User, settings: Settings) -> tuple[AuthSession, SessionCredentials]:
    now = _utc_now()
    token = generate_session_token()
    csrf_token = generate_csrf_token() if settings.auth_csrf_protection else None
    auth_session = AuthSession(
        user_id=user.id,
        token_hash=hash_session_token(token),
        csrf_token_hash=hash_session_token(csrf_token) if csrf_token else None,
        created_at=now,
        last_used_at=now,
        expires_at=now + timedelta(seconds=settings.auth_session_ttl_seconds),
    )
    return auth_session, SessionCredentials(session_token=token, csrf_token=csrf_token)


def _purge_stale_sessions(session: Session, user_id: UUID) -> None:
    """Drop expired or revoked sessions opportunistically on new logins."""

    now = _utc_now()
    session.execute(
        delete(AuthSession).where(
            AuthSession.user_id == user_id,
            or_(
                AuthSession.expires_at <= now,
                AuthSession.revoked_at.is_not(None),
            ),
        )
    )


def _start_session(
    session: Session,
    user: User,
    settings: Settings,
    *,
    commit: bool,
) -> SessionCredentials:
    _purge_stale_sessions(session, user.id)
    auth_session, credentials = _new_session(user, settings)
    session.add(auth_session)
    if commit:
        session.commit()
    return credentials


def register_user(
    session: Session,
    *,
    email: str,
    password: str,
    settings: Settings,
) -> tuple[User, SessionCredentials]:
    """Create an account and an authenticated session in one transaction."""

    canonical_email = normalize_email(email)
    if session.scalar(select(User.id).where(User.email == canonical_email)) is not None:
        raise EmailAlreadyRegisteredError()

    user = User(email=canonical_email, password_hash=hash_password(password))
    session.add(user)
    try:
        session.flush()
        credentials = _start_session(session, user, settings, commit=False)
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise EmailAlreadyRegisteredError() from exc
    except Exception:
        session.rollback()
        raise

    session.refresh(user)
    return user, credentials


def login_user(
    session: Session,
    *,
    email: str,
    password: str,
    settings: Settings,
) -> tuple[User, SessionCredentials]:
    """Verify credentials and create a fresh session."""

    canonical_email = normalize_email(email)
    user = session.scalar(select(User).where(User.email == canonical_email))
    if user is None:
        verify_dummy_password(password)
        raise InvalidCredentialsError()

    if not verify_password(password, user.password_hash):
        raise InvalidCredentialsError()
    if not user.is_active:
        raise InactiveAccountError()

    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)

    try:
        credentials = _start_session(session, user, settings, commit=False)
        session.commit()
    except Exception:
        session.rollback()
        raise

    return user, credentials


def session_for_token(
    session: Session,
    token: str | None,
    *,
    use_csrf: bool,
) -> AuthSession | None:
    """Return a live session for ``token`` or ``None`` when invalid/expired."""

    if not token:
        return None

    auth_session = session.scalar(
        select(AuthSession).where(AuthSession.token_hash == hash_session_token(token))
    )
    if auth_session is None:
        return None
    if auth_session.revoked_at is not None:
        return None
    if _as_utc(auth_session.expires_at) <= _utc_now():
        return None
    if use_csrf and auth_session.csrf_token_hash is None:
        return None
    return auth_session


def user_for_session(session: Session, auth_session: AuthSession) -> User | None:
    """Load the active user that owns ``auth_session``."""

    user = session.get(User, auth_session.user_id)
    if user is None or not user.is_active:
        return None
    return user


def revoke_session(session: Session, token: str | None) -> None:
    """Revoke the session for ``token``; missing or stale tokens are ignored."""

    if not token:
        return
    auth_session = session.scalar(
        select(AuthSession).where(AuthSession.token_hash == hash_session_token(token))
    )
    if auth_session is None or auth_session.revoked_at is not None:
        return
    auth_session.revoked_at = _utc_now()
    session.commit()


__all__ = [
    "AuthenticationError",
    "CsrfTokenError",
    "EmailAlreadyRegisteredError",
    "InactiveAccountError",
    "InvalidCredentialsError",
    "SessionCredentials",
    "login_user",
    "register_user",
    "revoke_session",
    "session_for_token",
    "user_for_session",
]
