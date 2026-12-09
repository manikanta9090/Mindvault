"""Pydantic schemas for registration, login, and safe user responses."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.core.security import PASSWORD_MAX_LENGTH, PASSWORD_MIN_LENGTH


def normalize_email(value: str) -> str:
    """Canonicalize an email for storage and lookup."""

    return value.strip().lower()


class RegisterRequest(BaseModel):
    """Validated registration payload."""

    email: EmailStr
    password: str = Field(min_length=PASSWORD_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH)
    password_confirm: str | None = Field(default=None, max_length=PASSWORD_MAX_LENGTH)

    @field_validator("email")
    @classmethod
    def _normalize_email(cls, value: EmailStr) -> str:
        return normalize_email(str(value))

    @model_validator(mode="after")
    def _passwords_must_match(self) -> RegisterRequest:
        if self.password_confirm is not None and self.password_confirm != self.password:
            raise ValueError("password confirmation does not match")
        return self


class LoginRequest(BaseModel):
    """Validated login payload. Length is bounded to avoid pathological input."""

    email: EmailStr
    password: str = Field(min_length=1, max_length=PASSWORD_MAX_LENGTH)

    @field_validator("email")
    @classmethod
    def _normalize_email(cls, value: EmailStr) -> str:
        return normalize_email(str(value))


class UserResponse(BaseModel):
    """Public account details; password material is never declared."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


__all__ = ["LoginRequest", "RegisterRequest", "UserResponse", "normalize_email"]
