"""Webhook et file Taskiq contre le Redis local du Docker Compose (CDC §13).

Utilise la base Redis 15 et des noms de clés et de file propres au test,
nettoyés à la fin. Ignoré si Redis n'est pas joignable.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
import redis.asyncio as aioredis
from taskiq_redis import RedisStreamBroker

from app.api.webhook import get_redis
from app.core.redis import create_redis_client, dedup_key, load_payload, payload_key
from tests.conftest import PHONE, TEXT, FakeQueue, encode, message_payload, sign, text_message

REDIS_TEST_URL = "redis://localhost:6379/15"


@pytest.fixture
async def real_redis() -> AsyncIterator[aioredis.Redis]:
    client = create_redis_client(REDIS_TEST_URL)
    try:
        await client.ping()
    except Exception:
        await client.aclose()
        pytest.skip("Redis local injoignable (docker compose up -d redis)")
    yield client
    await client.flushdb()
    await client.aclose()


@pytest.fixture
async def redis_client(
    client: httpx.AsyncClient, real_redis: aioredis.Redis
) -> AsyncIterator[httpx.AsyncClient]:
    from app.main import app

    app.dependency_overrides[get_redis] = lambda: real_redis
    yield client


async def test_dedup_and_payload_in_real_redis(
    redis_client: httpx.AsyncClient, real_redis: aioredis.Redis, fake_queue: FakeQueue
) -> None:
    wamid = f"wamid.IT-{uuid.uuid4().hex}"
    body = encode(message_payload(text_message(wamid)))
    headers = {"X-Hub-Signature-256": sign(body), "Content-Type": "application/json"}

    first = await redis_client.post("/webhook", content=body, headers=headers)
    second = await redis_client.post("/webhook", content=body, headers=headers)

    assert first.status_code == second.status_code == 200
    assert len(fake_queue.calls) == 1
    assert await real_redis.get(dedup_key(wamid)) == "processing"
    assert 604000 < await real_redis.ttl(dedup_key(wamid)) <= 604800
    assert 86000 < await real_redis.ttl(payload_key(wamid)) <= 86400
    stored = await load_payload(real_redis, wamid)
    assert stored is not None
    assert stored["from_number"] == PHONE and stored["text"] == TEXT


async def test_taskiq_stream_broker_delivers_task(real_redis: aioredis.Redis) -> None:
    """La tâche part dans un stream Redis et revient avec ses seuls arguments."""
    queue = f"lafiya:test:{uuid.uuid4().hex}"
    broker = RedisStreamBroker(url=REDIS_TEST_URL, queue_name=queue)
    received: list[tuple[str, str, str]] = []

    @broker.task(task_name="test_process_message")
    async def fake_task(wamid: str, user_hash: str, message_type: str) -> None:
        received.append((wamid, user_hash, message_type))

    await broker.startup()
    try:
        await fake_task.kiq(wamid="wamid.X", user_hash="abc", message_type="text")
        assert await real_redis.xlen(queue) == 1

        async def first_message() -> bytes:
            async for message in broker.listen():
                data = message.data if hasattr(message, "data") else message
                await message.ack()  # type: ignore[union-attr]
                return data  # type: ignore[return-value]
            raise AssertionError("aucun message")

        raw = await asyncio.wait_for(first_message(), timeout=10)
        decoded = broker.formatter.loads(raw)
        assert decoded.task_name == "test_process_message"
        assert decoded.kwargs == {"wamid": "wamid.X", "user_hash": "abc", "message_type": "text"}
    finally:
        await broker.shutdown()
        await real_redis.delete(queue)
