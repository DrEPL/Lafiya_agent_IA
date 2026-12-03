"""Tâche du worker de bout en bout, avec faux Redis, faux MongoDB et faux services (§2.3, §13)."""

import json

import pytest

from app.agent.messages import MESSAGES, StandardMessage
from app.core.logging import event_logger
from app.core.redis import DedupState, dedup_key, payload_key, user_lock_key
from app.models.schemas import MessageState
from app.tasks.process_message import handle_message
from app.tasks.worker import WorkerContext
from tests.agent_fakes import Fakes
from tests.conftest import PHONE, TEXT, FakeRedis

WAMID = "wamid.W1"
USER = "hash-user"


@pytest.fixture
def fakes() -> Fakes:
    return Fakes()


@pytest.fixture
def ctx(settings, fake_redis: FakeRedis, fakes: Fakes) -> WorkerContext:
    return WorkerContext(
        settings=settings,
        redis=fake_redis,  # type: ignore[arg-type]
        store=fakes.store,
        agent=fakes.agent,
        sender=fakes.sender,
    )


async def deposit(redis: FakeRedis, wamid: str = WAMID, text: str | None = TEXT) -> None:
    """Simule le webhook : clé de déduplication et contenu déposé (ADR-019)."""
    await redis.set(dedup_key(wamid), DedupState.PROCESSING, nx=True, ex=604800)
    payload = {"from_number": PHONE, "message_type": "text", "text": text, "reply_id": None}
    await redis.set(payload_key(wamid), json.dumps(payload), ex=86400)


def events(wamid: str = WAMID) -> list[str]:
    return [e["event"] for e in event_logger.pending if e["message_id"] == wamid]


async def test_full_timeline_and_cleanup(
    ctx: WorkerContext, fake_redis: FakeRedis, fakes: Fakes
) -> None:
    await deposit(fake_redis)
    await handle_message(WAMID, USER, "text", ctx)

    assert events() == [
        "worker_started",
        "llm_called",
        "triage_completed",
        "qdrant_search_completed",
        "llm_called",
        "guardrail_passed",
        "whatsapp_sent",
        "whatsapp_sent",
        "langgraph_completed",
        "message_completed",
        "conversation_saved",
    ]
    # Premier contact : accueil puis réponse, au numéro relu dans Redis
    assert [to for to, _ in fakes.sender.sent] == [PHONE, PHONE]
    assert fakes.store.messages[WAMID]["state"] == MessageState.REPLIED
    assert fakes.store.profiles[USER]["language"] == "fr"
    # K8 : clé à « done », contenu supprimé, verrou libéré
    assert fake_redis.data[dedup_key(WAMID)] == DedupState.DONE
    assert payload_key(WAMID) not in fake_redis.data
    assert user_lock_key(USER) not in fake_redis.data


async def test_trace_links_answer_to_chunks_without_text(
    ctx: WorkerContext, fake_redis: FakeRedis, fakes: Fakes
) -> None:
    await deposit(fake_redis)
    await handle_message(WAMID, USER, "text", ctx)

    trace = fakes.store.traces[WAMID]
    assert trace.chunk_ids == ["c1"] and trace.scores == [0.8]
    assert trace.reply_kind == "generated" and trace.guardrail_passed is True
    assert trace.input_tokens == 600 and trace.output_tokens == 100
    assert trace.model_id == ctx.settings.LLM_MODEL and trace.corpus_version == "v1"
    assert TEXT not in json.dumps(trace.__dict__)


async def test_logs_contain_neither_text_nor_number(
    ctx: WorkerContext, fake_redis: FakeRedis
) -> None:
    await deposit(fake_redis)
    await handle_message(WAMID, USER, "text", ctx)
    logged = json.dumps(event_logger.pending, default=str)
    assert PHONE not in logged
    assert TEXT not in logged


async def test_known_user_gets_no_second_welcome(
    ctx: WorkerContext, fake_redis: FakeRedis, fakes: Fakes
) -> None:
    await deposit(fake_redis, "wamid.A")
    await handle_message("wamid.A", USER, "text", ctx)
    await deposit(fake_redis, "wamid.B")
    await handle_message("wamid.B", USER, "text", ctx)

    welcome = MESSAGES[StandardMessage.WELCOME]["fr"]
    assert [body for _, body in fakes.sender.sent].count(welcome) == 1
    assert len(fakes.sender.sent) == 3


async def test_redelivered_task_is_not_processed_twice(
    ctx: WorkerContext, fake_redis: FakeRedis, fakes: Fakes
) -> None:
    await deposit(fake_redis)
    await handle_message(WAMID, USER, "text", ctx)
    sent = len(fakes.sender.sent)

    await handle_message(WAMID, USER, "text", ctx)
    assert len(fakes.sender.sent) == sent
    assert "message_already_processed" in events()


async def test_missing_payload_fails_without_reply(
    ctx: WorkerContext, fake_redis: FakeRedis, fakes: Fakes
) -> None:
    await fake_redis.set(dedup_key(WAMID), DedupState.PROCESSING, nx=True, ex=604800)
    await handle_message(WAMID, USER, "text", ctx)

    assert fakes.sender.sent == []
    assert fakes.store.messages[WAMID]["state"] == MessageState.FAILED
    assert "payload_missing" in events()


async def test_unexpected_error_sends_fallback(
    ctx: WorkerContext, fake_redis: FakeRedis, fakes: Fakes
) -> None:
    fakes.store.fail_profile = True
    await deposit(fake_redis)
    await handle_message(WAMID, USER, "text", ctx)

    assert [body for _, body in fakes.sender.sent] == [
        "\n\n".join(MESSAGES[StandardMessage.FALLBACK][lang] for lang in ("fr", "en"))
    ]
    error = next(e for e in event_logger.pending if e["event"] == "worker_error")
    assert error["detail"]["error_type"] == "ConnectionError"
    assert "Traceback" in error["detail"]["stacktrace"]
    assert "fallback_sent" in events()
    assert fakes.store.messages[WAMID]["state"] == MessageState.FAILED
    assert payload_key(WAMID) not in fake_redis.data


async def test_send_failure_marks_message_failed(
    ctx: WorkerContext, fake_redis: FakeRedis, fakes: Fakes
) -> None:
    fakes.sender.fail_from = 0
    await deposit(fake_redis)
    await handle_message(WAMID, USER, "text", ctx)

    assert fakes.store.messages[WAMID]["state"] == MessageState.FAILED
    assert fakes.store.messages[WAMID]["error"] == "whatsapp:ExternalServiceError"
    completed = next(e for e in event_logger.pending if e["event"] == "message_completed")
    assert completed["level"] == "ERROR"


async def test_stop_removes_profile_and_states(
    ctx: WorkerContext, fake_redis: FakeRedis, fakes: Fakes
) -> None:
    await deposit(fake_redis, "wamid.A")
    await handle_message("wamid.A", USER, "text", ctx)
    await deposit(fake_redis, "wamid.STOP", text="stop")
    await handle_message("wamid.STOP", USER, "text", ctx)

    assert USER not in fakes.store.profiles
    assert fakes.store.messages == {}
    assert MESSAGES[StandardMessage.STOP_CONFIRMED]["fr"] in fakes.sender.sent[-1][1]


async def test_user_lock_timeout_still_processes(
    ctx: WorkerContext, fake_redis: FakeRedis, fakes: Fakes
) -> None:
    await fake_redis.set(user_lock_key(USER), "1")  # verrou tenu par un autre worker
    await deposit(fake_redis)
    await handle_message(WAMID, USER, "text", ctx)
    assert "user_lock_timeout" in events()
    assert fakes.store.messages[WAMID]["state"] == MessageState.REPLIED
    assert fake_redis.data[user_lock_key(USER)] == "1"  # verrou d'autrui intact
