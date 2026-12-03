"""Mémoire conversationnelle (CDC §2.5, ADR-024) : masquage, contexte, enregistrement, archivage."""

import json
from typing import Any

import pytest

from app.agent.messages import MESSAGES, StandardMessage
from app.agent.prompts import MAX_HISTORY_TURN_CHARS, triage_user_prompt
from app.agent.state import Route
from app.core.logging import event_logger
from app.core.redis import DedupState, dedup_key, payload_key
from app.core.security import EMAIL_MASK, PHONE_MASK, redact_identifiers
from app.models.schemas import MessageState
from app.services.store import HistoryTurn
from app.tasks.process_message import handle_message
from app.tasks.worker import WorkerContext
from tests.agent_fakes import Fakes, triage_result
from tests.conftest import PHONE, FakeRedis

USER = "hash-user"
FIRST = "Le diabète est-il contagieux ?"
FOLLOW_UP = "C'est vrai ?"
REWRITTEN = "Le diabète est-il une maladie contagieuse ?"
HISTORY = [
    HistoryTurn(role="user", text=FIRST),
    HistoryTurn(role="assistant", text="Non, le diabète ne se transmet pas entre personnes."),
]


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


async def deposit(redis: FakeRedis, wamid: str, text: str) -> None:
    """Simule le webhook : clé de déduplication et contenu déposé (ADR-019)."""
    await redis.set(dedup_key(wamid), DedupState.PROCESSING, nx=True, ex=604800)
    payload = {"from_number": PHONE, "message_type": "text", "text": text, "reply_id": None}
    await redis.set(payload_key(wamid), json.dumps(payload), ex=86400)


def events(wamid: str) -> list[dict[str, Any]]:
    return [e for e in event_logger.pending if e["message_id"] == wamid]


def graph_state(text: str, history: list[HistoryTurn]) -> dict[str, Any]:
    return {
        "wamid": "wamid.H1",
        "user_hash": USER,
        "message_type": "text",
        "text": text,
        "to_number": PHONE,
        "is_new_user": False,
        "profile_language": "fr",
        "language": "fr",
        "history": history,
        "flags": [],
        "llm_usage": [],
        "timings": {},
    }


# ------------------------------------------------------------------ Masquage


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Appelez-moi au +221 77 123 45 67", f"Appelez-moi au {PHONE_MASK}"),
        ("mon numéro 771234567 merci", f"mon numéro {PHONE_MASK} merci"),
        ("joignable au 77.123.45.67", f"joignable au {PHONE_MASK}"),
        ("écrivez à awa.diop@exemple.sn", f"écrivez à {EMAIL_MASK}"),
    ],
)
def test_redact_identifiers_masks_phones_and_emails(text: str, expected: str) -> None:
    assert redact_identifiers(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Ma tension est à 140/90 depuis 2 semaines",
        "Glycémie à jeun 1,26 g/L, HbA1c 7,5 %",
        "Je marche 30 minutes 5 fois par semaine",
    ],
)
def test_redact_identifiers_keeps_medical_values(text: str) -> None:
    assert redact_identifiers(text) == text


def test_triage_prompt_tags_and_truncates_history() -> None:
    prompt = triage_user_prompt(FOLLOW_UP, [("user", "x" * 2000), ("assistant", "Non.")])
    assert prompt.startswith("<historique>\n<utilisateur>\n")
    assert "x" * MAX_HISTORY_TURN_CHARS + "\n</utilisateur>" in prompt
    assert "<lafiya>\nNon.\n</lafiya>" in prompt
    assert prompt.endswith(f"<message>\n{FOLLOW_UP}\n</message>")
    assert triage_user_prompt(FOLLOW_UP) == f"<message>\n{FOLLOW_UP}\n</message>"


# ------------------------------------------------------------------ Graphe


async def test_follow_up_searches_the_rewritten_question(fakes: Fakes) -> None:
    fakes.llm.triage_value = triage_result(question=REWRITTEN)

    result = await fakes.agent.ainvoke(graph_state(FOLLOW_UP, HISTORY))

    assert result["route"] == Route.ANSWER
    assert fakes.llm.triage_histories == [HISTORY]
    # La recherche porte sur la question autonome, pas sur « C'est vrai ? »
    assert fakes.embedder.queries == [REWRITTEN]
    prompt = fakes.llm.answer_calls[0].prompt
    assert "<historique>" in prompt and FIRST in prompt
    assert prompt.endswith(f"<question>\n{FOLLOW_UP}\n</question>")
    # Ni l'historique ni la question réécrite ne sont journalisés
    logged = json.dumps([e["detail"] for e in event_logger.pending], ensure_ascii=False)
    assert REWRITTEN not in logged and FIRST not in logged
    triage_event = next(e for e in event_logger.pending if e["event"] == "triage_completed")
    assert triage_event["detail"]["follow_up"] is True
    assert triage_event["detail"]["history_turns"] == 2


async def test_rewritten_question_ignored_without_history(fakes: Fakes) -> None:
    fakes.llm.triage_value = triage_result(question=REWRITTEN)

    await fakes.agent.ainvoke(graph_state(FIRST, []))

    assert fakes.embedder.queries == [FIRST]
    assert "<historique>" not in fakes.llm.answer_calls[0].prompt


async def test_reformulation_starts_from_the_rewritten_question(fakes: Fakes) -> None:
    fakes.llm.triage_value = triage_result(question=REWRITTEN)
    fakes.search.script = [[], [fakes.search.results[0]]]

    await fakes.agent.ainvoke(graph_state(FOLLOW_UP, HISTORY))

    assert fakes.llm.reformulate_calls[0][0] == REWRITTEN


# ------------------------------------------------------------------ Worker


async def test_turns_are_saved_and_reread_as_context(
    ctx: WorkerContext, fake_redis: FakeRedis, fakes: Fakes
) -> None:
    await deposit(fake_redis, "wamid.A", f"{FIRST} Mon numéro : 77 123 45 67")
    await handle_message("wamid.A", USER, "text", ctx)

    saved = fakes.store.user_turns(USER)
    assert [(t.role, t.reply_kind) for t in saved] == [
        ("user", None),
        ("assistant", StandardMessage.WELCOME.value),
        ("assistant", "generated"),
    ]
    assert saved[0].text == f"{FIRST} Mon numéro : {PHONE_MASK}"
    assert saved[0].message_type == "text"

    await deposit(fake_redis, "wamid.B", FOLLOW_UP)
    await handle_message("wamid.B", USER, "text", ctx)

    # Accueil exclu du contexte : la question masquée puis la réponse générée
    context = fakes.llm.triage_histories[-1]
    assert [turn.role for turn in context] == ["user", "assistant"]
    assert context[0].text == saved[0].text
    loaded = next(e for e in events("wamid.B") if e["event"] == "conversation_history_loaded")
    assert loaded["detail"] == {"turns": 2}
    assert len(fakes.store.user_turns(USER)) == 5


async def test_context_keeps_the_last_three_exchanges(
    ctx: WorkerContext, fake_redis: FakeRedis, fakes: Fakes
) -> None:
    for index in range(5):
        await deposit(fake_redis, f"wamid.{index}", f"Question {index} sur le diabète")
        await handle_message(f"wamid.{index}", USER, "text", ctx)

    context = fakes.llm.triage_histories[-1]
    assert len(context) == 2 * ctx.settings.CONVERSATION_CONTEXT_EXCHANGES == 6
    assert context[0].text == "Question 1 sur le diabète"


async def test_stop_archives_history_and_saves_nothing(
    ctx: WorkerContext, fake_redis: FakeRedis, fakes: Fakes
) -> None:
    await deposit(fake_redis, "wamid.A", FIRST)
    await handle_message("wamid.A", USER, "text", ctx)
    assert fakes.store.user_turns(USER)

    await deposit(fake_redis, "wamid.STOP", "STOP")
    await handle_message("wamid.STOP", USER, "text", ctx)

    # Rien n'est supprimé de l'historique : les 3 messages sont archivés, STOP non écrit
    assert fakes.store.user_turns(USER) == []
    assert len(fakes.store.user_turns(USER, archived=True)) == 3
    assert fakes.store.deleted == [USER]
    detail = next(e for e in events("wamid.STOP") if e["event"] == "user_data_deleted")["detail"]
    assert detail["archived"] == {"conversation_turns": 3}
    assert "conversation_turns" not in detail["deleted"]
    assert fakes.sender.sent[-1][1] == MESSAGES[StandardMessage.STOP_CONFIRMED]["fr"]


async def test_archived_turns_are_never_reread(
    ctx: WorkerContext, fake_redis: FakeRedis, fakes: Fakes
) -> None:
    await deposit(fake_redis, "wamid.A", FIRST)
    await handle_message("wamid.A", USER, "text", ctx)
    await deposit(fake_redis, "wamid.STOP", "STOP")
    await handle_message("wamid.STOP", USER, "text", ctx)

    # Retour de l'utilisateur : nouveau profil, puis une relance
    await deposit(fake_redis, "wamid.B", "Comment prévenir l'hypertension ?")
    await handle_message("wamid.B", USER, "text", ctx)
    await deposit(fake_redis, "wamid.C", FOLLOW_UP)
    await handle_message("wamid.C", USER, "text", ctx)

    context = fakes.llm.triage_histories[-1]
    assert context[0].text == "Comment prévenir l'hypertension ?"
    assert all(FIRST not in turn.text for turn in context)
    assert len(fakes.store.user_turns(USER, archived=True)) == 3


async def test_stop_archive_failure_sends_no_confirmation(
    ctx: WorkerContext, fake_redis: FakeRedis, fakes: Fakes
) -> None:
    await deposit(fake_redis, "wamid.A", FIRST)
    await handle_message("wamid.A", USER, "text", ctx)
    fakes.store.fail_archive = True

    await deposit(fake_redis, "wamid.STOP", "STOP")
    await handle_message("wamid.STOP", USER, "text", ctx)

    assert fakes.store.deleted == []
    assert fakes.sender.sent[-1][1] == MESSAGES[StandardMessage.FALLBACK]["fr"]
    assert "user_data_deleted" not in [e["event"] for e in events("wamid.STOP")]


async def test_history_read_failure_still_replies(
    ctx: WorkerContext, fake_redis: FakeRedis, fakes: Fakes
) -> None:
    fakes.store.profiles[USER] = {"language": "fr"}
    fakes.store.fail_history = True
    await deposit(fake_redis, "wamid.A", FIRST)

    await handle_message("wamid.A", USER, "text", ctx)

    assert fakes.store.messages["wamid.A"]["state"] == MessageState.REPLIED
    assert fakes.llm.triage_histories == [[]]
    assert "conversation_history_failed" in [e["event"] for e in events("wamid.A")]


async def test_history_write_failure_keeps_the_reply(
    ctx: WorkerContext, fake_redis: FakeRedis, fakes: Fakes
) -> None:
    fakes.store.fail_save_turns = True
    await deposit(fake_redis, "wamid.A", FIRST)

    await handle_message("wamid.A", USER, "text", ctx)

    assert fakes.store.messages["wamid.A"]["state"] == MessageState.REPLIED
    failed = next(e for e in events("wamid.A") if e["event"] == "conversation_save_failed")
    assert failed["detail"] == {"error_type": "ConnectionError", "turns": 3}
