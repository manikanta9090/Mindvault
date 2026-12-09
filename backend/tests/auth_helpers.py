"""Shared helpers for authenticated API tests."""

from __future__ import annotations

from fastapi.testclient import TestClient

TEST_EMAIL = "tester@example.com"
TEST_PASSWORD = "CorrectHorseBatteryStaple1!"
TEST_PASSWORD_CONFIRM = TEST_PASSWORD


def register(
    client: TestClient,
    *,
    email: str = TEST_EMAIL,
    password: str = TEST_PASSWORD,
) -> dict[str, object]:
    """Register a default test account and keep the session cookie."""

    response = client.post(
        "/auth/register",
        json={
            "email": email,
            "password": password,
            "password_confirm": password,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def login(
    client: TestClient,
    *,
    email: str = TEST_EMAIL,
    password: str = TEST_PASSWORD,
) -> dict[str, object]:
    """Log in to an existing test account and keep the session cookie."""

    response = client.post(
        "/auth/login",
        json={"email": email, "password": password},
    )
    assert response.status_code == 200, response.text
    return response.json()


def current_user(client: TestClient) -> dict[str, object]:
    """Return the authenticated profile for the current client."""

    response = client.get("/auth/me")
    assert response.status_code == 200, response.text
    return response.json()


def current_user_id(client: TestClient) -> str:
    return str(current_user(client)["id"])


__all__ = [
    "TEST_EMAIL",
    "TEST_PASSWORD",
    "TEST_PASSWORD_CONFIRM",
    "current_user",
    "current_user_id",
    "login",
    "register",
]
