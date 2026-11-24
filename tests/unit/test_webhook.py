"""Webhook WhatsApp avec faux Redis et fausse file (CDC §2.3 W1 à W5, §5, §13)."""

import json

import httpx

from app.core.logging import event_logger
from app.core.redis import dedup_key, payload_key
from app.core.security import hash_phone_number
from tests.conftest import (
    HASH_SECRET,
    PHONE,
    TEXT,
    VERIFY_TOKEN,
    FakeQueue,
    FakeRedis,
    encode,
    message_payload,
    sign,
    text_message,
)

USER_HASH = hash_phone_number(PHONE, HASH_SECRET)


def events() -> list[str]:
    return [entry["event"] for entry in event_logger.pending]


async def post(client: httpx.AsyncClient, body: bytes, signature: str | None = None):
    headers = {"Content-Type": "application/json"}
    headers["X-Hub-Signature-256"] = signature if signature is not None else sign(body)
    return await client.post("/webhook", content=body, headers=headers)


# ------------------------------------------------------------------ GET /webhook


async def test_verification_returns_challenge(client: httpx.AsyncClient) -> None:
    params = {"hub.mode": "subscribe", "hub.verify_token": VERIFY_TOKEN, "hub.challenge": "42"}
    response = await client.get("/webhook", params=params)
    assert response.status_code == 200
    assert response.text == "42"
    assert "webhook_verified" in events()


async def test_verification_with_wrong_token_is_refused(client: httpx.AsyncClient) -> None:
    params = {"hub.mode": "subscribe", "hub.verify_token": "faux", "hub.challenge": "42"}
    response = await client.get("/webhook", params=params)
    assert response.status_code == 403
    assert "webhook_verification_failed" in events()


# ------------------------------------------------------------------ POST /webhook


async def test_text_message_is_queued(
    client: httpx.AsyncClient, fake_redis: FakeRedis, fake_queue: FakeQueue
) -> None:
    response = await post(client, encode(message_payload(text_message())))

    assert response.status_code == 200
    assert fake_queue.calls == [("wamid.TEST1", USER_HASH, "text")]
    assert fake_redis.data[dedup_key("wamid.TEST1")] == "processing"
    assert fake_redis.ttl[dedup_key("wamid.TEST1")] == 604800
    stored = json.loads(fake_redis.data[payload_key("wamid.TEST1")])
    assert stored["from_number"] == PHONE and stored["text"] == TEXT
    assert fake_redis.ttl[payload_key("wamid.TEST1")] == 86400
    assert events() == [
        "webhook_received",
        "signature_verified",
        "webhook_parsed",
        "message_queued",
        "http_request",
    ]


async def test_task_arguments_and_logs_contain_no_personal_data(
    client: httpx.AsyncClient, fake_queue: FakeQueue
) -> None:
    await post(client, encode(message_payload(text_message())))

    assert PHONE not in str(fake_queue.calls) and TEXT not in str(fake_queue.calls)
    logged = json.dumps(event_logger.pending, default=str)
    assert PHONE not in logged
    assert TEXT not in logged
    assert "Awa Diop" not in logged


async def test_http_request_log_is_correlated(client: httpx.AsyncClient) -> None:
    await post(client, encode(message_payload(text_message())))
    request_log = event_logger.pending[-1]
    assert request_log["event"] == "http_request"
    assert request_log["endpoint"] == "POST /webhook"
    assert request_log["status_code"] == 200
    assert request_log["message_id"] == "wamid.TEST1"
    assert request_log["duration_ms"] >= 0


async def test_duplicate_is_acknowledged_without_requeue(
    client: httpx.AsyncClient, fake_queue: FakeQueue
) -> None:
    body = encode(message_payload(text_message()))
    first = await post(client, body)
    second = await post(client, body)

    assert first.status_code == second.status_code == 200
    assert len(fake_queue.calls) == 1
    assert events().count("duplicate_detected") == 1


async def test_invalid_signature_is_rejected(
    client: httpx.AsyncClient, fake_queue: FakeQueue
) -> None:
    body = encode(message_payload(text_message()))
    response = await post(client, body, signature=sign(body, "mauvais-secret"))
    assert response.status_code == 403
    assert fake_queue.calls == []
    assert "signature_failed" in events()
    assert "signature_verified" not in events()


async def test_missing_signature_is_rejected(client: httpx.AsyncClient) -> None:
    response = await post(client, encode(message_payload(text_message())), signature="")
    assert response.status_code == 403


async def test_missing_app_secret_refuses_everything(
    client: httpx.AsyncClient, settings, fake_queue: FakeQueue
) -> None:
    settings.WHATSAPP_APP_SECRET = ""
    body = encode(message_payload(text_message()))
    response = await post(client, body, signature=sign(body, ""))
    assert response.status_code == 403
    assert fake_queue.calls == []
    assert event_logger.pending[1]["detail"] == {"reason": "app_secret_missing"}


async def test_invalid_json_with_valid_signature(client: httpx.AsyncClient) -> None:
    response = await post(client, b"{pas du json")
    assert response.status_code == 400
    assert "webhook_invalid_json" in events()


async def test_queue_failure_releases_key_and_returns_500(
    client: httpx.AsyncClient, fake_redis: FakeRedis, fake_queue: FakeQueue
) -> None:
    body = encode(message_payload(text_message()))
    fake_queue.fail = True
    response = await post(client, body)

    assert response.status_code == 500
    assert dedup_key("wamid.TEST1") not in fake_redis.data
    assert payload_key("wamid.TEST1") not in fake_redis.data
    assert "message_queue_failed" in events()

    # Le renvoi de Meta est alors traité normalement
    fake_queue.fail = False
    retry = await post(client, body)
    assert retry.status_code == 200
    assert fake_queue.calls == [("wamid.TEST1", USER_HASH, "text")]


async def test_redis_failure_returns_500(
    client: httpx.AsyncClient, fake_redis: FakeRedis, fake_queue: FakeQueue
) -> None:
    fake_redis.fail_set = True
    response = await post(client, encode(message_payload(text_message())))
    assert response.status_code == 500
    assert fake_queue.calls == []


async def test_stale_message_is_ignored(client: httpx.AsyncClient, fake_queue: FakeQueue) -> None:
    old = text_message(age_seconds=8 * 24 * 3600)
    response = await post(client, encode(message_payload(old)))
    assert response.status_code == 200
    assert fake_queue.calls == []
    assert "stale_event_ignored" in events()


async def test_statuses_are_logged_not_queued(
    client: httpx.AsyncClient, fake_queue: FakeQueue
) -> None:
    statuses = [
        {"id": "wamid.OUT1", "status": "read", "recipient_id": PHONE},
        {"id": "wamid.OUT2", "status": "failed", "recipient_id": PHONE, "errors": [{"code": 1}]},
    ]
    response = await post(client, encode(message_payload(statuses=statuses)))
    assert response.status_code == 200
    assert fake_queue.calls == []
    failed = [e for e in event_logger.pending if e["event"] == "whatsapp_status_failed"]
    assert len(failed) == 1 and failed[0]["level"] == "ERROR"
    assert PHONE not in json.dumps(event_logger.pending, default=str)


async def test_several_messages_are_all_queued(
    client: httpx.AsyncClient, fake_queue: FakeQueue
) -> None:
    body = encode(message_payload(text_message("wamid.A"), text_message("wamid.B")))
    response = await post(client, body)
    assert response.status_code == 200
    assert [call[0] for call in fake_queue.calls] == ["wamid.A", "wamid.B"]


async def test_each_message_has_a_complete_timeline(client: httpx.AsyncClient) -> None:
    body = encode(message_payload(text_message("wamid.A"), text_message("wamid.B")))
    await post(client, body)
    for wamid in ("wamid.A", "wamid.B"):
        timeline = [e["event"] for e in event_logger.pending if e["message_id"] == wamid]
        assert timeline[:4] == [
            "webhook_received",
            "signature_verified",
            "webhook_parsed",
            "message_queued",
        ]
    received = [e for e in event_logger.pending if e["event"] == "webhook_received"]
    assert received[0]["timestamp"] <= event_logger.pending[-1]["timestamp"]


async def test_unsupported_type_is_queued_for_standard_reply(
    client: httpx.AsyncClient, fake_queue: FakeQueue
) -> None:
    image = {"from": PHONE, "id": "wamid.IMG", "type": "image", "image": {"id": "m"}}
    response = await post(client, encode(message_payload(image)))
    assert response.status_code == 200
    assert fake_queue.calls == [("wamid.IMG", USER_HASH, "image")]


async def test_health_probe_is_not_logged_at_info(client: httpx.AsyncClient) -> None:
    response = await client.get("/health")
    assert response.status_code == 200
    assert "http_request" not in events()
