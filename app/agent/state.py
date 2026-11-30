"""État du graphe LangGraph et dépendances de l'agent (CDC §6.1).

L'état vit en mémoire le temps d'un message : il contient le texte et le
numéro de l'utilisateur, qui ne sont jamais journalisés ni écrits dans
MongoDB (§9.8, §10.4). Aucun checkpointer n'est configuré.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, TypedDict

from app.services.llm import LlmUsage, TriageResult
from app.services.qdrant import RetrievedChunk
from app.services.retry import RetryCallback
from app.services.store import ContactInfo


class Route(StrEnum):
    """Branche suivie par le message dans le graphe."""

    UNSUPPORTED = "unsupported_type"
    HELP = "help"
    STOP = "stop"
    GREETING = "greeting"
    EMERGENCY = "emergency"
    DISTRESS = "distress"
    MEDICATION = "medication"
    OUT_OF_SCOPE = "out_of_scope"
    NEUTRAL = "neutral"
    RAG = "rag"
    NO_SOURCE = "no_source"
    FALLBACK = "fallback"
    ANSWER = "answer"  # réponse générée, garde-fou passé


class AgentState(TypedDict, total=False):
    # Entrée
    wamid: str
    user_hash: str
    message_type: str
    text: str | None
    to_number: str  # relu depuis Redis, jamais journalisé
    is_new_user: bool
    profile_language: str | None
    # Triage (K3)
    detected_language: str | None
    language: str | None  # langue de réponse : "fr", "en", None = bilingue
    intent: str | None
    risk_level: str | None
    in_scope: bool | None
    flags: list[str]
    route: Route
    # RAG (K4 à K6)
    chunks: list[RetrievedChunk]
    draft_answer: str | None
    guardrail_passed: bool | None
    # Réponse et envoi (K7)
    final_answer: str | None
    reply_kind: str | None
    sent: list[str]
    send_error: str | None
    # Mesures
    llm_usage: list[LlmUsage]
    timings: dict[str, float]


class LanguageModel(Protocol):
    model: str

    async def triage(self, text: str) -> tuple[TriageResult, LlmUsage]: ...

    async def answer(
        self, question: str, chunks: list[RetrievedChunk], language: str
    ) -> tuple[str, LlmUsage]: ...


class Embedder(Protocol):
    @property
    def model(self) -> str: ...

    async def embed_query(
        self, text: str, *, on_retry: RetryCallback | None = None
    ) -> list[float]: ...


class Searcher(Protocol):
    languages: list[str]

    async def search(
        self, vector: list[float], limit: int, *, on_retry: RetryCallback | None = None
    ) -> list[RetrievedChunk]: ...


class Sender(Protocol):
    async def send_text(
        self, to_number: str, body: str, *, on_retry: RetryCallback | None = None
    ) -> str | None: ...


class AgentStore(Protocol):
    async def emergency_contacts(self) -> list[ContactInfo]: ...

    async def delete_user_data(self, user_hash: str) -> dict[str, int]: ...


@dataclass
class AgentDeps:
    """Clients externes de l'agent, créés une fois au démarrage du worker."""

    llm: LanguageModel
    embedder: Embedder
    search: Searcher
    sender: Sender
    store: AgentStore
    top_k: int
    score_threshold: float
