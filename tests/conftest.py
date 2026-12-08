"""Fixtures communes : configuration de test, faux Redis, payloads Meta signés, validation."""

import hashlib
import hmac
import json
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from app.api import review_deps
from app.api.webhook import get_enqueuer, get_media_deleter, get_redis
from app.core.config import Settings, get_settings
from app.core.logging import event_logger
from app.main import app
from app.review_main import app as review_app
from app.services import review_auth
from tests.review_fakes import FakeDirectory, FakeReviewQdrant, FakeReviewStore

APP_SECRET = "test-app-secret"
VERIFY_TOKEN = "test-verify-token"
HASH_SECRET = "test-hash-secret"
PHONE = "221770000001"
TEXT = "Quels sont les signes du diabète ?"


@pytest.fixture
def settings() -> Settings:
    """Configuration isolée du fichier .env."""
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        MONGODB_URI="mongodb://localhost:27017",
        QDRANT_URL="http://localhost:6333",
        QDRANT_API_KEY="",
        USER_HASH_SECRET=HASH_SECRET,
        WHATSAPP_APP_SECRET=APP_SECRET,
        WHATSAPP_VERIFY_TOKEN=VERIFY_TOKEN,
    )


class FakeRedis:
    """Sous-ensemble asynchrone de redis.asyncio.Redis utilisé par l'application."""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.ttl: dict[str, int | None] = {}
        self.fail_set = False

    async def set(
        self,
        key: str,
        value: str,
        *,
        nx: bool = False,
        xx: bool = False,
        ex: int | None = None,
        keepttl: bool = False,
    ) -> bool | None:
        if self.fail_set:
            raise ConnectionError("Redis indisponible")
        exists = key in self.data
        if (nx and exists) or (xx and not exists):
            return None
        self.data[key] = str(value)
        if not keepttl:
            self.ttl[key] = ex
        return True

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def incr(self, key: str) -> int:
        value = int(self.data.get(key, "0")) + 1
        self.data[key] = str(value)
        self.ttl.setdefault(key, None)
        return value

    async def expire(self, key: str, seconds: int) -> bool:
        if key not in self.data:
            return False
        self.ttl[key] = seconds
        return True

    async def exists(self, *keys: str) -> int:
        return sum(key in self.data for key in keys)

    async def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if self.data.pop(key, None) is not None:
                removed += 1
            self.ttl.pop(key, None)
        return removed

    def lock(
        self, name: str, timeout: float | None = None, blocking_timeout: float | None = None
    ) -> "FakeLock":
        return FakeLock(self, name)


class FakeLock:
    """Verrou Redis simulé : refusé si la clé est déjà posée."""

    def __init__(self, redis: FakeRedis, name: str) -> None:
        self.redis = redis
        self.name = name

    async def acquire(self) -> bool:
        return bool(await self.redis.set(self.name, "1", nx=True))

    async def release(self) -> None:
        await self.redis.delete(self.name)


class FakeQueue:
    """Remplace la mise en file Taskiq et enregistre les appels."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self.fail = False

    async def __call__(self, wamid: str, user_hash: str, message_type: str) -> None:
        if self.fail:
            raise ConnectionError("broker indisponible")
        self.calls.append((wamid, user_hash, message_type))


@pytest.fixture
def fake_redis() -> FakeRedis:
    return FakeRedis()


@pytest.fixture
def fake_queue() -> FakeQueue:
    return FakeQueue()


class FakeMediaDeleter:
    """Remplace la mise en file de la suppression d'un média (ADR-025)."""

    def __init__(self) -> None:
        self.media_ids: list[str] = []

    async def __call__(self, media_id: str) -> None:
        self.media_ids.append(media_id)


@pytest.fixture
def media_deleter() -> FakeMediaDeleter:
    return FakeMediaDeleter()


@pytest.fixture(autouse=True)
def clear_events() -> None:
    event_logger.clear()


@pytest.fixture
async def client(
    settings: Settings,
    fake_redis: FakeRedis,
    fake_queue: FakeQueue,
    media_deleter: FakeMediaDeleter,
) -> AsyncIterator[httpx.AsyncClient]:
    """Client HTTP sur l'application, sans lifespan ni service externe."""
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_redis] = lambda: fake_redis
    app.dependency_overrides[get_enqueuer] = lambda: fake_queue
    app.dependency_overrides[get_media_deleter] = lambda: media_deleter
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def fast_password_hashing(monkeypatch: pytest.MonkeyPatch) -> None:
    """scrypt à coût réduit : le réglage réel coûte 0,7 s par empreinte."""
    monkeypatch.setattr(review_auth, "SCRYPT_N", 2**4)
    review_auth._dummy_hash.cache_clear()


@pytest.fixture
def directory() -> FakeDirectory:
    return FakeDirectory()


@pytest.fixture
def review_store() -> FakeReviewStore:
    return FakeReviewStore()


@pytest.fixture
def review_qdrant() -> FakeReviewQdrant:
    return FakeReviewQdrant()


@pytest.fixture
async def review_client(
    settings: Settings,
    fake_redis: FakeRedis,
    directory: FakeDirectory,
    review_store: FakeReviewStore,
    review_qdrant: FakeReviewQdrant,
) -> AsyncIterator[httpx.AsyncClient]:
    """Client HTTP sur l'application de validation (ADR-027), sans lifespan."""
    review_app.dependency_overrides[get_settings] = lambda: settings
    review_app.dependency_overrides[review_deps.get_redis] = lambda: fake_redis
    review_app.dependency_overrides[review_deps.get_directory] = lambda: directory
    review_app.dependency_overrides[review_deps.get_store] = lambda: review_store
    review_app.dependency_overrides[review_deps.get_qdrant] = lambda: review_qdrant
    transport = httpx.ASGITransport(app=review_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http
    review_app.dependency_overrides.clear()


def sign(body: bytes, secret: str = APP_SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def message_payload(
    *messages: dict[str, Any], statuses: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """Payload au format WhatsApp Cloud API."""
    value: dict[str, Any] = {
        "messaging_product": "whatsapp",
        "metadata": {"display_phone_number": "221330000000", "phone_number_id": "123"},
        "contacts": [{"profile": {"name": "Awa Diop"}, "wa_id": PHONE}],
    }
    if messages:
        value["messages"] = list(messages)
    if statuses:
        value["statuses"] = statuses
    return {
        "object": "whatsapp_business_account",
        "entry": [{"id": "WABA", "changes": [{"field": "messages", "value": value}]}],
    }


def text_message(wamid: str = "wamid.TEST1", text: str = TEXT, age_seconds: int = 0) -> dict:
    return {
        "from": PHONE,
        "id": wamid,
        "timestamp": str(int(time.time()) - age_seconds),
        "type": "text",
        "text": {"body": text},
    }


def encode(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload).encode("utf-8")
