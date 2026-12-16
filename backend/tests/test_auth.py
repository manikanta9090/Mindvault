"""Authentication, session, and per-user isolation tests."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import Settings
from app.main import create_app
from app.models import KnowledgeItem, User
from app.services.rag import NO_RELEVANT_INFORMATION_ANSWER
from tests.auth_helpers import TEST_EMAIL, TEST_PASSWORD, login, register
from tests.phase44_helpers import KeywordEmbedder

NOTE_PAYLOAD = {
    "title": "Node.js runtime",
    "content": "Node.js is a JavaScript runtime used for servers.",
    "source_type": "NOTE",
}


@pytest.fixture
def anonymous_client(tmp_path: Path) -> Iterator[TestClient]:
    """A client with no session cookie; the shared fixture auto-registers."""

    settings = Settings(
        cors_origins=("http://localhost:5173",),
        database_url=f"sqlite:///{(tmp_path / 'auth.db').as_posix()}",
        chroma_path=tmp_path / "chroma-auth",
        auth_cookie_secure=False,
    )
    app = create_app(settings)
    app.state.embedder = KeywordEmbedder()
    with TestClient(app) as client:
        yield client


def _register(
    client: TestClient,
    *,
    email: str = "person@example.com",
    password: str = TEST_PASSWORD,
) -> dict[str, object]:
    response = client.post(
        "/auth/register",
        json={"email": email, "password": password, "password_confirm": password},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_register_returns_safe_user_and_sets_httponly_cookie(
    anonymous_client: TestClient,
) -> None:
    body = _register(anonymous_client, email="  Person@Example.COM ")

    assert set(body) == {"id", "email", "is_active", "created_at", "updated_at"}
    assert body["email"] == "person@example.com"
    assert body["is_active"] is True
    assert "password" not in str(body).lower()

    cookie = anonymous_client.cookies.get("mindvault_session")
    assert cookie
    set_cookie = anonymous_client.post(
        "/auth/login", json={"email": "person@example.com", "password": TEST_PASSWORD}
    ).headers.get("set-cookie", "")
    assert "httponly" in set_cookie.lower()
    assert "samesite=lax" in set_cookie.lower()
    assert "secure" not in set_cookie.lower()

    current = anonymous_client.get("/auth/me")
    assert current.status_code == 200
    assert current.json()["email"] == "person@example.com"


def test_password_is_hashed_with_argon2id(anonymous_client: TestClient) -> None:
    _register(anonymous_client)

    with anonymous_client.app.state.database.session_factory() as session:
        user = session.scalar(select(User))

    assert user is not None
    assert user.password_hash.startswith("$argon2id$")
    assert TEST_PASSWORD not in user.password_hash


def test_duplicate_email_is_rejected_case_insensitively(
    anonymous_client: TestClient,
) -> None:
    _register(anonymous_client, email="person@example.com")

    duplicate = anonymous_client.post(
        "/auth/register",
        json={
            "email": "PERSON@example.com",
            "password": TEST_PASSWORD,
            "password_confirm": TEST_PASSWORD,
        },
    )

    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "email_already_registered"


def test_login_failures_are_generic_and_do_not_leak_account_state(
    anonymous_client: TestClient,
) -> None:
    _register(anonymous_client, email="person@example.com")

    wrong_password = anonymous_client.post(
        "/auth/login",
        json={"email": "person@example.com", "password": "definitely-wrong"},
    )
    unknown_email = anonymous_client.post(
        "/auth/login",
        json={"email": "nobody@example.com", "password": "definitely-wrong"},
    )

    assert wrong_password.status_code == 401
    assert unknown_email.status_code == 401
    assert wrong_password.json() == unknown_email.json()
    assert wrong_password.json()["error"]["message"] == "Email or password is incorrect."


def test_login_sets_a_fresh_session(anonymous_client: TestClient) -> None:
    _register(anonymous_client, email="person@example.com")
    anonymous_client.cookies.clear()

    body = login(anonymous_client, email="person@example.com")

    assert body["email"] == "person@example.com"
    assert anonymous_client.get("/auth/me").status_code == 200


def test_signup_logout_login_with_same_credentials(anonymous_client: TestClient) -> None:
    registered = _register(anonymous_client, email="person@example.com")
    assert anonymous_client.get("/auth/me").status_code == 200

    logout = anonymous_client.post("/auth/logout")
    assert logout.status_code == 204
    anonymous_client.cookies.clear()
    assert anonymous_client.get("/auth/me").status_code == 401

    logged_in = login(anonymous_client, email="person@example.com", password=TEST_PASSWORD)
    assert logged_in["id"] == registered["id"]
    assert logged_in["email"] == "person@example.com"
    assert anonymous_client.get("/auth/me").status_code == 200


def test_logout_revokes_the_server_session_even_if_the_cookie_is_replayed(
    anonymous_client: TestClient,
) -> None:
    _register(anonymous_client)
    original_token = anonymous_client.cookies.get("mindvault_session")
    assert original_token

    logout = anonymous_client.post("/auth/logout")
    assert logout.status_code == 204
    assert "mindvault_session=" in logout.headers.get("set-cookie", "")
    assert anonymous_client.get("/auth/me").status_code == 401

    # Replaying the old opaque token must not resurrect the session.
    anonymous_client.cookies.set("mindvault_session", original_token, path="/")
    assert anonymous_client.get("/auth/me").status_code == 401


def test_inactive_accounts_lose_access_immediately(
    anonymous_client: TestClient,
) -> None:
    body = _register(anonymous_client)

    with anonymous_client.app.state.database.session_factory() as session:
        user = session.get(User, UUID(str(body["id"])))
        assert user is not None
        user.is_active = False
        session.commit()

    assert anonymous_client.get("/auth/me").status_code == 401
    assert anonymous_client.get("/items").status_code == 401


def test_private_routes_require_authentication(anonymous_client: TestClient) -> None:
    assert anonymous_client.get("/items").status_code == 401
    assert anonymous_client.post("/ingest", json=NOTE_PAYLOAD).status_code == 401
    assert (
        anonymous_client.post("/query", json={"question": "Node.js"}).status_code == 401
    )
    assert anonymous_client.get("/health").status_code == 200


def test_ingested_items_are_owned_and_isolated_between_users(
    client: TestClient,
) -> None:
    owner = client.get("/auth/me").json()
    created = client.post("/ingest", json=NOTE_PAYLOAD)
    assert created.status_code == 201, created.text

    with client.app.state.database.session_factory() as session:
        item = session.scalar(select(KnowledgeItem))
        assert item is not None
        assert str(item.user_id) == owner["id"]

    # Switch to a second account on the same browser session.
    client.cookies.clear()
    register(client, email="second@example.com")

    page = client.get("/items").json()
    assert page["total"] == 0
    assert page["items"] == []

    answer = client.post("/query", json={"question": "Node.js runtime"})
    assert answer.status_code == 200, answer.text
    assert answer.json() == {
        "answer": NO_RELEVANT_INFORMATION_ANSWER,
        "sources": [],
    }

    # The original owner still sees exactly their own item.
    client.cookies.clear()
    login(client, email=TEST_EMAIL)
    page = client.get("/items").json()
    assert page["total"] == 1
    assert page["items"][0]["id"] == created.json()["id"]


def test_auth_cookie_settings_are_validated() -> None:
    with pytest.raises(ValueError):
        Settings(auth_cookie_samesite="none", auth_cookie_secure=False)
    with pytest.raises(ValueError):
        Settings(
            environment="production",
            auth_cookie_secure=False,
        )
    with pytest.raises(ValueError):
        Settings(cors_origins=("*",))
