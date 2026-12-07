"""Connexion des validateurs du corpus (ADR-027), sans MongoDB ni Redis."""

from collections.abc import AsyncIterator

import httpx
import pytest
from beanie import PydanticObjectId

from app.api.review_deps import (
    CSRF_COOKIE,
    CSRF_HEADER,
    SESSION_COOKIE,
    get_directory,
    get_redis,
)
from app.core.config import Settings, get_settings
from app.core.logging import event_logger
from app.main import app as webhook_app
from app.models.schemas import Reviewer, ReviewerRole
from app.review_main import app as review_app
from app.services import review_auth
from app.services.review_auth import generate_key, hash_key
from tests.conftest import FakeRedis

KEY = generate_key()


class FakeDirectory:
    """Comptes en mémoire, construits sans initialiser Beanie."""

    def __init__(self) -> None:
        self.reviewers: dict[str, Reviewer] = {}
        self.logins: list[str] = []

    def add(self, key: str, role: ReviewerRole = ReviewerRole.MEDICAL_REFERENT) -> Reviewer:
        reviewer = Reviewer.model_construct(
            id=PydanticObjectId(),
            display_name="Référent test",
            role=role,
            key_hash=hash_key(key),
            active=True,
            last_login_at=None,
        )
        self.reviewers[str(reviewer.id)] = reviewer
        return reviewer

    async def by_key_hash(self, key_hash: str) -> Reviewer | None:
        return next((r for r in self.reviewers.values() if r.key_hash == key_hash), None)

    async def by_id(self, reviewer_id: str) -> Reviewer | None:
        return self.reviewers.get(reviewer_id)

    async def record_login(self, reviewer: Reviewer) -> None:
        self.logins.append(str(reviewer.id))


@pytest.fixture
def directory() -> FakeDirectory:
    return FakeDirectory()


@pytest.fixture
async def review_client(
    settings: Settings, fake_redis: FakeRedis, directory: FakeDirectory
) -> AsyncIterator[httpx.AsyncClient]:
    """Client HTTP sur l'application de validation, sans lifespan."""
    review_app.dependency_overrides[get_settings] = lambda: settings
    review_app.dependency_overrides[get_redis] = lambda: fake_redis
    review_app.dependency_overrides[get_directory] = lambda: directory
    transport = httpx.ASGITransport(app=review_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http
    review_app.dependency_overrides.clear()


async def login(client: httpx.AsyncClient, key: str = KEY) -> httpx.Response:
    return await client.post("/api/review/auth/login", json={"key": key})


def csrf(client: httpx.AsyncClient) -> dict[str, str]:
    return {CSRF_HEADER: client.cookies[CSRF_COOKIE]}


# ------------------------------------------------------------------ Clés


def test_generated_keys_are_unique_and_hashed() -> None:
    first, second = generate_key(), generate_key()

    assert first != second
    assert len(first) >= 43  # 32 octets en base64 URL
    assert hash_key(first) != first
    assert hash_key(f"  {first}\n") == hash_key(first)


# ------------------------------------------------------------------ Connexion


async def test_login_opens_session_with_cookies(
    review_client: httpx.AsyncClient, directory: FakeDirectory, fake_redis: FakeRedis
) -> None:
    reviewer = directory.add(KEY)

    response = await login(review_client)

    assert response.status_code == 200
    assert response.json() == {
        "id": str(reviewer.id),
        "display_name": "Référent test",
        "role": "medical_referent",
        "can_decide": True,
    }
    assert directory.logins == [str(reviewer.id)]
    cookies = response.headers.get_list("set-cookie")
    session_cookie = next(c for c in cookies if c.startswith(f"{SESSION_COOKIE}="))
    csrf_cookie = next(c for c in cookies if c.startswith(f"{CSRF_COOKIE}="))
    assert "HttpOnly" in session_cookie
    assert "samesite=strict" in session_cookie.lower()
    assert "HttpOnly" not in csrf_cookie
    # Redis ne garde que l'empreinte de l'identifiant de session, pour 8 h
    session_id = review_client.cookies[SESSION_COOKIE]
    keys = [k for k in fake_redis.data if k.startswith(review_auth.SESSION_PREFIX)]
    assert len(keys) == 1
    assert session_id not in keys[0]
    assert fake_redis.ttl[keys[0]] == review_auth.SESSION_TTL_SECONDS
    assert any(e["event"] == "review_login" for e in event_logger.pending)


async def test_secure_cookie_outside_development(
    review_client: httpx.AsyncClient, directory: FakeDirectory, settings: Settings
) -> None:
    directory.add(KEY)
    review_app.dependency_overrides[get_settings] = lambda: settings.model_copy(
        update={"ENVIRONMENT": "production"}
    )

    response = await login(review_client)

    assert all("Secure" in c for c in response.headers.get_list("set-cookie"))


async def test_wrong_key_is_refused_without_session(
    review_client: httpx.AsyncClient, directory: FakeDirectory, fake_redis: FakeRedis
) -> None:
    directory.add(KEY)

    response = await login(review_client, "mauvaise-cle")

    assert response.status_code == 401
    assert SESSION_COOKIE not in review_client.cookies
    assert not any(k.startswith(review_auth.SESSION_PREFIX) for k in fake_redis.data)
    failures = [e for e in event_logger.pending if e["event"] == "review_login_failed"]
    assert failures and failures[0]["detail"] is None  # ni clé ni adresse journalisées


async def test_disabled_account_cannot_log_in(
    review_client: httpx.AsyncClient, directory: FakeDirectory
) -> None:
    directory.add(KEY).active = False

    assert (await login(review_client)).status_code == 401


async def test_login_is_blocked_after_five_failures(
    review_client: httpx.AsyncClient, directory: FakeDirectory, fake_redis: FakeRedis
) -> None:
    directory.add(KEY)
    for _ in range(review_auth.MAX_LOGIN_FAILURES):
        assert (await login(review_client, "mauvaise-cle")).status_code == 401

    # Même la bonne clé est refusée pendant la fenêtre
    assert (await login(review_client)).status_code == 429
    counters = [k for k in fake_redis.data if k.startswith(review_auth.LOGIN_FAILURES_PREFIX)]
    assert fake_redis.ttl[counters[0]] == review_auth.LOGIN_WINDOW_SECONDS


async def test_failures_are_counted_per_forwarded_address(
    review_client: httpx.AsyncClient, directory: FakeDirectory
) -> None:
    directory.add(KEY)
    for _ in range(review_auth.MAX_LOGIN_FAILURES):
        await review_client.post(
            "/api/review/auth/login",
            json={"key": "mauvaise-cle"},
            headers={"X-Forwarded-For": "198.51.100.7, 10.0.0.1"},
        )

    other = await review_client.post(
        "/api/review/auth/login", json={"key": KEY}, headers={"X-Forwarded-For": "203.0.113.9"}
    )

    assert other.status_code == 200


async def test_successful_login_clears_failures(
    review_client: httpx.AsyncClient, directory: FakeDirectory, fake_redis: FakeRedis
) -> None:
    directory.add(KEY)
    await login(review_client, "mauvaise-cle")

    assert (await login(review_client)).status_code == 200
    assert not any(k.startswith(review_auth.LOGIN_FAILURES_PREFIX) for k in fake_redis.data)


async def test_empty_key_is_rejected(review_client: httpx.AsyncClient) -> None:
    assert (await login(review_client, "")).status_code == 422


# ------------------------------------------------------------------ Session


async def test_me_returns_connected_reviewer(
    review_client: httpx.AsyncClient, directory: FakeDirectory
) -> None:
    directory.add(KEY, role=ReviewerRole.PROJECT_LEAD)
    await login(review_client)

    response = await review_client.get("/api/review/auth/me")

    assert response.status_code == 200
    assert response.json()["role"] == "project_lead"
    assert response.json()["can_decide"] is True


@pytest.mark.parametrize("cookie", [None, "session-inconnue"])
async def test_me_requires_a_valid_session(
    review_client: httpx.AsyncClient, cookie: str | None
) -> None:
    if cookie:
        review_client.cookies.set(SESSION_COOKIE, cookie)

    assert (await review_client.get("/api/review/auth/me")).status_code == 401


async def test_expired_session_is_refused(
    review_client: httpx.AsyncClient, directory: FakeDirectory, fake_redis: FakeRedis
) -> None:
    directory.add(KEY)
    await login(review_client)
    # Expiration simulée : Redis a supprimé la clé de session
    for key in [k for k in fake_redis.data if k.startswith(review_auth.SESSION_PREFIX)]:
        await fake_redis.delete(key)

    assert (await review_client.get("/api/review/auth/me")).status_code == 401


async def test_disabling_account_ends_open_sessions(
    review_client: httpx.AsyncClient, directory: FakeDirectory, fake_redis: FakeRedis
) -> None:
    reviewer = directory.add(KEY)
    await login(review_client)
    reviewer.active = False

    assert (await review_client.get("/api/review/auth/me")).status_code == 401
    assert not any(k.startswith(review_auth.SESSION_PREFIX) for k in fake_redis.data)


# ------------------------------------------------------------------ Déconnexion et CSRF


async def test_logout_closes_session(
    review_client: httpx.AsyncClient, directory: FakeDirectory, fake_redis: FakeRedis
) -> None:
    directory.add(KEY)
    await login(review_client)

    response = await review_client.post("/api/review/auth/logout", headers=csrf(review_client))

    assert response.status_code == 204
    assert not any(k.startswith(review_auth.SESSION_PREFIX) for k in fake_redis.data)
    assert (await review_client.get("/api/review/auth/me")).status_code == 401


@pytest.mark.parametrize("token", [None, "jeton-faux"])
async def test_logout_requires_csrf_token(
    review_client: httpx.AsyncClient, directory: FakeDirectory, token: str | None
) -> None:
    directory.add(KEY)
    await login(review_client)
    headers = {CSRF_HEADER: token} if token else {}

    response = await review_client.post("/api/review/auth/logout", headers=headers)

    assert response.status_code == 403
    assert (await review_client.get("/api/review/auth/me")).status_code == 200


# ------------------------------------------------------------------ Séparation des applications


def test_webhook_app_exposes_no_review_route() -> None:
    paths = webhook_app.openapi()["paths"]

    assert not any(path.startswith("/api/review") for path in paths)
