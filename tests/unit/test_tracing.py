"""Traces LangFuse (ADR-029) : clés absentes, masquage du numéro, branchement du worker."""

import json
from typing import Any, cast

import langfuse
import pytest
from langchain_core.callbacks import BaseCallbackHandler
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.core.config import Settings
from app.core.tracing import NUMBER_MASK, TRACE_NAME, Tracer, mask_phone_numbers
from app.tasks.process_message import handle_message
from app.tasks.worker import WorkerContext
from tests.agent_fakes import Fakes
from tests.conftest import PHONE, TEXT, FakeRedis
from tests.unit.test_process_message import WAMID, deposit

USER = "hash-user"


def decoded(value: object) -> str:
    """Valeur d'attribut lisible : le SDK encode les entrées et sorties en JSON."""
    try:
        return json.dumps(json.loads(str(value)), ensure_ascii=False)
    except ValueError:
        return str(value)


def with_keys(settings: Settings) -> Settings:
    return settings.model_copy(
        update={"LANGFUSE_PUBLIC_KEY": "pk-lf-test", "LANGFUSE_SECRET_KEY": "sk-lf-test"}
    )


def test_numbers_are_masked_at_any_depth_and_text_is_kept() -> None:
    data = {
        "to_number": PHONE,
        "text": f"{TEXT} Mon numéro : {PHONE}",
        "nested": [{"from_number": PHONE, "score": 0.7}, ("a", {"to_number": PHONE})],
    }

    masked = mask_phone_numbers(data=data)

    assert masked["to_number"] == NUMBER_MASK
    assert masked["nested"][0] == {"from_number": NUMBER_MASK, "score": 0.7}
    assert masked["nested"][1] == ["a", {"to_number": NUMBER_MASK}]
    # Décision ADR-029 : le contenu des messages est envoyé tel quel
    assert masked["text"] == data["text"]


def test_tracer_is_disabled_without_keys(settings: Settings) -> None:
    tracer = Tracer(settings)

    assert not settings.langfuse_enabled
    assert not tracer.enabled
    assert tracer.graph_config(WAMID, USER, ["text"]) == {}
    tracer.shutdown()


def test_graph_config_carries_user_session_and_wamid(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    created: dict[str, Any] = {}

    class FakeLangfuse:
        def __init__(self, **kwargs: Any) -> None:
            created.update(kwargs)

    class FakeHandler(BaseCallbackHandler):
        def __init__(self, public_key: str) -> None:
            self.public_key = public_key

    monkeypatch.setattr(langfuse, "Langfuse", FakeLangfuse)
    monkeypatch.setattr("langfuse.langchain.CallbackHandler", FakeHandler)
    tracer = Tracer(with_keys(settings))

    config = tracer.graph_config(WAMID, USER, ["text"])

    assert created["base_url"] == "https://cloud.langfuse.com"
    assert created["mask"] is mask_phone_numbers
    assert config["run_name"] == TRACE_NAME
    assert config["metadata"] == {
        "langfuse_user_id": USER,
        "langfuse_session_id": USER,
        "langfuse_tags": ["text"],
        "wamid": WAMID,
    }
    callbacks = config.get("callbacks")
    assert isinstance(callbacks, list)
    [handler] = callbacks
    assert isinstance(handler, FakeHandler) and handler.public_key == "pk-lf-test"


async def test_worker_trace_keeps_message_and_masks_number(
    settings: Settings, fake_redis: FakeRedis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Graphe exécuté avec le vrai SDK, spans capturés en mémoire au lieu d'être envoyés."""
    exporter = InMemorySpanExporter()
    real_langfuse = langfuse.Langfuse
    monkeypatch.setattr(
        langfuse, "Langfuse", lambda **kwargs: real_langfuse(**kwargs, span_exporter=exporter)
    )
    fakes = Fakes()
    tracer = Tracer(with_keys(settings))
    ctx = WorkerContext(
        settings=settings,
        redis=cast(Any, fake_redis),
        store=fakes.store,
        agent=fakes.agent,
        sender=fakes.sender,
        tracer=tracer,
    )
    await deposit(fake_redis)

    await handle_message(WAMID, USER, "text", ctx)
    tracer.shutdown()

    spans = exporter.get_finished_spans()
    assert any(span.name == TRACE_NAME for span in spans)
    exported = " ".join(
        decoded(value) for span in spans for value in (span.attributes or {}).values()
    )
    assert TEXT in exported
    assert NUMBER_MASK in exported
    assert PHONE not in exported
    assert USER in exported
    assert fakes.sender.sent  # la réponse est partie
