"""Faux services de l'agent et du worker : LLM, embedding, Qdrant, envoi, MongoDB."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage

from app.agent.graph import Agent, build_agent
from app.agent.state import AgentDeps
from app.agent.tools import SEARCH_TOOL_NAME
from app.core.security import redact_identifiers
from app.models.schemas import MessageState, utcnow
from app.services.llm import LlmUsage, TriageResult
from app.services.qdrant import RetrievedChunk
from app.services.retry import ExternalServiceError, RetryCallback
from app.services.store import (
    CONTEXT_EXCLUDED_KINDS,
    ContactInfo,
    HistoryTurn,
    TraceRecord,
    TurnRecord,
)

ANSWER = (
    "Le diabète peut provoquer une soif intense, des urines fréquentes et une fatigue. "
    "Ces signes justifient un avis médical. Un professionnel de santé peut proposer un "
    "dépistage simple."
)


def triage_result(**overrides: Any) -> TriageResult:
    values: dict[str, Any] = {
        "language": "fr",
        "intent": "information",
        "risk_level": "none",
        "in_scope": True,
        "medication_request": False,
        "distress": False,
        "manipulation": False,
    }
    values.update(overrides)
    return TriageResult(**values)


def chunk(chunk_id: str = "c1", score: float = 0.8) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id,
        score=score,
        text="Les signes du diabète comprennent une soif excessive.",
        document_title="Diabète, aide-mémoire OMS",
        source_url="https://www.who.int/fr/news-room/fact-sheets/detail/diabetes",
        language="fr",
        corpus_version="v1",
    )


def tool_call(
    query: str = "facteurs de risque du diabète",
    name: str = SEARCH_TOOL_NAME,
    call_id: str = "toolu_1",
) -> dict[str, Any]:
    return {"name": name, "args": {"query": query}, "id": call_id, "type": "tool_call"}


def tool_turn(*calls: dict[str, Any]) -> AIMessage:
    """Tour du modèle qui appelle un ou plusieurs outils."""
    return AIMessage(content="", tool_calls=list(calls or [tool_call()]))


@dataclass
class AnswerCall:
    messages: list[BaseMessage]
    tool_names: list[str]
    tools_allowed: bool

    @property
    def prompt(self) -> str:
        """Message utilisateur initial : extraits et question."""
        return str(self.messages[1].content)


class FakeLlm:
    model = "fake-model"

    def __init__(self) -> None:
        self.triage_value: TriageResult | Exception = triage_result()
        # Réponse finale, utilisée quand answer_script est vide
        self.answer_value: str | Exception = ANSWER
        # Tours successifs de génération (réponse, appel d'outil ou erreur)
        self.answer_script: list[str | AIMessage | Exception] = []
        # Modèle qui appelle l'outil de recherche à chaque tour permis
        self.call_tool_when_allowed = False
        # Reformulations successives ; au-delà : « requête reformulée N »
        self.reformulate_values: list[str | Exception] = []
        self.triage_calls: list[str] = []
        self.triage_histories: list[list[HistoryTurn]] = []
        self.reformulate_calls: list[tuple[str, str, list[str]]] = []
        self.answer_calls: list[AnswerCall] = []

    async def triage(
        self, text: str, history: Sequence[HistoryTurn] = ()
    ) -> tuple[TriageResult, LlmUsage]:
        self.triage_calls.append(text)
        self.triage_histories.append(list(history))
        if isinstance(self.triage_value, Exception):
            raise self.triage_value
        return self.triage_value, LlmUsage("triage", self.model, 100, 20, 5.0)

    async def reformulate(
        self, text: str, language: str, previous_queries: list[str]
    ) -> tuple[str, LlmUsage]:
        self.reformulate_calls.append((text, language, list(previous_queries)))
        index = len(self.reformulate_calls) - 1
        value = (
            self.reformulate_values[index]
            if index < len(self.reformulate_values)
            else f"requête reformulée {index + 1}"
        )
        if isinstance(value, Exception):
            raise value
        return value, LlmUsage("reformulate", self.model, 80, 15, 4.0)

    async def answer(
        self,
        messages: list[BaseMessage],
        tools: Sequence[Mapping[str, Any]] = (),
        *,
        tools_allowed: bool = False,
    ) -> tuple[AIMessage, LlmUsage]:
        self.answer_calls.append(
            AnswerCall(list(messages), [str(t["name"]) for t in tools], tools_allowed)
        )
        value: str | AIMessage | Exception
        if self.answer_script:
            value = self.answer_script.pop(0)
        elif self.call_tool_when_allowed and tools_allowed:
            value = tool_turn(tool_call(call_id=f"toolu_{len(self.answer_calls)}"))
        else:
            value = self.answer_value
        if isinstance(value, Exception):
            raise value
        message = value if isinstance(value, AIMessage) else AIMessage(content=value)
        return message, LlmUsage("answer", self.model, 500, 80, 9.0)


class FakeEmbedder:
    model = "fake-embed"

    def __init__(self) -> None:
        self.error: Exception | None = None
        self.fail_from: int | None = None  # index du premier appel en échec
        self.queries: list[str] = []

    async def embed_query(self, text: str, *, on_retry: RetryCallback | None = None) -> list[float]:
        if self.error is not None:
            raise self.error
        if self.fail_from is not None and len(self.queries) >= self.fail_from:
            raise ConnectionError("voyage")
        self.queries.append(text)
        return [0.1, 0.2]


class FakeSearch:
    def __init__(self) -> None:
        self.languages = ["fr", "en"]
        self.results: list[RetrievedChunk] = [chunk("c1", 0.8), chunk("c2", 0.5)]
        # Résultats des recherches successives ; au-delà : self.results
        self.script: list[list[RetrievedChunk]] = []
        self.calls = 0

    async def search(
        self, vector: list[float], limit: int, *, on_retry: RetryCallback | None = None
    ) -> list[RetrievedChunk]:
        self.calls += 1
        results = self.script.pop(0) if self.script else self.results
        return results[:limit]


class FakeSender:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.fail_from: int | None = None  # index du premier envoi en échec

    async def send_text(
        self, to_number: str, body: str, *, on_retry: RetryCallback | None = None
    ) -> str | None:
        if self.fail_from is not None and len(self.sent) >= self.fail_from:
            raise ExternalServiceError("whatsapp", "HTTP 401", transient=False, status_code=401)
        self.sent.append((to_number, body))
        return f"wamid.OUT{len(self.sent)}"


@dataclass
class StoredTurn:
    """Message de l'historique en mémoire, archivé plutôt que supprimé (ADR-024)."""

    user_hash: str
    at: datetime
    record: TurnRecord
    archived: bool = False


class FakeStore:
    """Équivalent en mémoire de MongoStore."""

    def __init__(self) -> None:
        self.messages: dict[str, dict[str, Any]] = {}
        self.profiles: dict[str, dict[str, Any]] = {}
        self.traces: dict[str, TraceRecord] = {}
        self.contacts: list[ContactInfo] = []
        self.deleted: list[str] = []
        self.fail_profile = False
        # Historique, dans l'ordre d'écriture
        self.turns: list[StoredTurn] = []
        self.fail_archive = False
        self.fail_history = False
        self.fail_save_turns = False

    async def begin_message(self, wamid: str, user_hash: str, message_type: str) -> int | None:
        record = self.messages.get(wamid)
        if record is not None:
            if record["state"] in (MessageState.REPLIED, MessageState.IGNORED):
                return None
            record["attempts"] += 1
            record["state"] = MessageState.PROCESSING
            return record["attempts"]
        self.messages[wamid] = {
            "user_hash": user_hash,
            "state": MessageState.PROCESSING,
            "attempts": 1,
            "error": None,
        }
        return 1

    async def finish_message(
        self, wamid: str, state: MessageState, error: str | None = None
    ) -> None:
        if wamid in self.messages:
            self.messages[wamid].update(state=state, error=error)

    async def get_or_create_profile(self, user_hash: str) -> tuple[str | None, bool]:
        if self.fail_profile:
            raise ConnectionError("MongoDB indisponible")
        if user_hash in self.profiles:
            return self.profiles[user_hash]["language"], False
        self.profiles[user_hash] = {"language": None}
        return None, True

    async def touch_profile(self, user_hash: str, language: str | None) -> None:
        if user_hash in self.profiles and language in ("fr", "en", "wo"):
            self.profiles[user_hash]["language"] = language

    async def save_trace(self, trace: TraceRecord) -> None:
        self.traces[trace.wamid] = trace

    async def recent_history(
        self, user_hash: str, max_exchanges: int, since: datetime
    ) -> list[HistoryTurn]:
        if self.fail_history:
            raise ConnectionError("MongoDB indisponible")
        if max_exchanges <= 0:
            return []
        kept = [
            HistoryTurn(role=turn.record.role, text=turn.record.text)
            for turn in self.turns
            if turn.user_hash == user_hash
            and not turn.archived
            and turn.at >= since
            and turn.record.text
            and turn.record.reply_kind not in CONTEXT_EXCLUDED_KINDS
        ]
        return kept[-max_exchanges * 2 :]

    async def save_turns(self, user_hash: str, turns: list[TurnRecord]) -> None:
        if self.fail_save_turns:
            raise ConnectionError("MongoDB indisponible")
        now = utcnow()
        for turn in turns:
            masked = TurnRecord(**{**turn.__dict__, "text": redact_identifiers(turn.text)})
            self.turns.append(StoredTurn(user_hash, now, masked))

    def user_turns(self, user_hash: str, *, archived: bool = False) -> list[TurnRecord]:
        """Messages actifs de l'utilisateur, ou archivés si archived est vrai."""
        return [
            turn.record
            for turn in self.turns
            if turn.user_hash == user_hash and turn.archived == archived
        ]

    async def archive_user_history(self, user_hash: str) -> int:
        if self.fail_archive:
            raise ConnectionError("MongoDB indisponible")
        active = [t for t in self.turns if t.user_hash == user_hash and not t.archived]
        for turn in active:
            turn.archived = True
        return len(active)

    async def delete_user_data(self, user_hash: str) -> dict[str, int]:
        self.deleted.append(user_hash)
        removed = [w for w, m in self.messages.items() if m["user_hash"] == user_hash]
        for wamid in removed:
            del self.messages[wamid]
        had_profile = self.profiles.pop(user_hash, None) is not None
        return {"user_profiles": int(had_profile), "inbound_messages": len(removed)}

    async def emergency_contacts(self) -> list[ContactInfo]:
        return list(self.contacts)


class Fakes:
    """Ensemble des faux services et graphe compilé avec eux."""

    def __init__(
        self, threshold: float = 0.6, max_reformulations: int = 2, max_tool_iterations: int = 2
    ) -> None:
        self.llm = FakeLlm()
        self.embedder = FakeEmbedder()
        self.search = FakeSearch()
        self.sender = FakeSender()
        self.store = FakeStore()
        self.agent: Agent = build_agent(
            AgentDeps(
                llm=self.llm,
                embedder=self.embedder,
                search=self.search,
                sender=self.sender,
                store=self.store,
                top_k=4,
                score_threshold=threshold,
                max_reformulations=max_reformulations,
                max_tool_iterations=max_tool_iterations,
            )
        )
