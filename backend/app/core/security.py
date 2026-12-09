"""Password hashing, session tokens, and CSRF tokens.

Passwords use Argon2id through ``argon2-cffi``. Session and CSRF tokens are
generated with :mod:`secrets`; only SHA-256 digests are stored in the database.
"""

from __future__ import annotations

from hashlib import sha256
from secrets import token_urlsafe

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from argon2.low_level import Type

PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 128
_SESSION_TOKEN_BYTES = 32

# Type.ID is Argon2id. Parameters follow argon2-cffi's current secure defaults.
_PASSWORD_HASHER = PasswordHasher(type=Type.ID)

# Hashing a throwaway value lets unknown-email logins do roughly the same work
# as real ones without ever accepting the dummy password.
_DUMMY_PASSWORD_HASH = _PASSWORD_HASHER.hash("mindvault-timing-equalization")


def hash_password(password: str) -> str:
    """Return an Argon2id hash for ``password``."""

    return _PASSWORD_HASHER.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Return whether ``password`` matches ``password_hash`` without raising."""

    try:
        return _PASSWORD_HASHER.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def verify_dummy_password(password: str) -> None:
    """Burn comparable hashing time for a non-existent account."""

    verify_password(password, _DUMMY_PASSWORD_HASH)


def needs_rehash(password_hash: str) -> bool:
    """Return whether a stored hash should be upgraded on next login."""

    try:
        return _PASSWORD_HASHER.check_needs_rehash(password_hash)
    except InvalidHashError:  # pragma: no cover - defensive for corrupt hashes
        return True


def generate_session_token() -> str:
    """Return a cryptographically secure opaque session token."""

    return token_urlsafe(_SESSION_TOKEN_BYTES)


def hash_session_token(token: str) -> str:
    """Return the SHA-256 digest stored for a session token."""

    return sha256(token.encode("utf-8")).hexdigest()


def generate_csrf_token() -> str:
    """Return a cryptographically secure CSRF token."""

    return token_urlsafe(_SESSION_TOKEN_BYTES)


__all__ = [
    "PASSWORD_MAX_LENGTH",
    "PASSWORD_MIN_LENGTH",
    "generate_csrf_token",
    "generate_session_token",
    "hash_password",
    "hash_session_token",
    "needs_rehash",
    "verify_dummy_password",
    "verify_password",
]
