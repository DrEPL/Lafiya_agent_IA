"""État du graphe LangGraph et dépendances de l'agent (CDC §6.1).

L'état vit en mémoire le temps d'un message : il contient le texte et le
numéro de l'utilisateur, les derniers échanges relus dans conversation_turns,
ainsi que la question reformulée, les requêtes et l'échange avec le modèle
pendant la génération, qui en dérivent. Rien de cela n'est journalisé (§9.8,
§10.4). Seuls le message reçu et les réponses envoyées sont ajoutés à
l'historique par le worker, masqués (ADR-024). Aucun checkpointer n'est
configuré.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol, TypedDict

from langchain_core.messages import AIMessage, BaseMessage

from app.services.llm import LlmUsage, TriageResult
from app.services.qdrant import RetrievedChunk
from app.services.retry import RetryCallback
from app.services.store import ContactInfo, HistoryTurn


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
    history: list[HistoryTurn]  # derniers échanges (ADR-024), jamais journalisés
    # Triage (K3)
    question: str | None  # relance reformulée en question autonome, jamais journalisée
    detected_language: str | None
    language: str | None  # langue de réponse : "fr", "en", None = bilingue
    intent: str | None
    risk_level: str | None
    in_scope: bool | None
    flags: list[str]
    route: Route
    # RAG (K4 à K6)
    search_query: str | None  # dernière requête reformulée, jamais journalisée
    search_queries: list[str]  # reformulations essayées, jamais journalisées
    reformulations: int  # reformulations faites (ADR-022)
    chunks: list[RetrievedChunk]  # extraits au-dessus du seuil, recherche et outils
    messages: list[BaseMessage]  # échange avec le modèle pendant la génération
    tool_iterations: int  # tours d'appels d'outils exécutés (ADR-022)
    draft_answer: str | None
    guardrail_passed: bool | None
    # Réponse et envoi (K7)
    final_answer: str | None
    reply_kind: str | None
    sent: list[str]
    sent_texts: list[tuple[str, str]]  # (type, texte) envoyés, pour l'historique
    send_error: str | None
    # Mesures
    llm_usage: list[LlmUsage]
    timings: dict[str, float]


class LanguageModel(Protocol):
    model: str

    async def triage(
        self, text: str, history: Sequence[HistoryTurn] = ()
    ) -> tuple[TriageResult, LlmUsage]: ...

    async def reformulate(
        self, text: str, language: str, previous_queries: list[str]
    ) -> tuple[str, LlmUsage]: ...

    async def answer(
        self,
        messages: list[BaseMessage],
        tools: Sequence[Mapping[str, Any]] = (),
        *,
        tools_allowed: bool = False,
    ) -> tuple[AIMessage, LlmUsage]: ...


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
    """Accès MongoDB du graphe ; l'historique est lu et écrit par le worker."""

    async def emergency_contacts(self) -> list[ContactInfo]: ...

    async def archive_user_history(self, user_hash: str) -> int: ...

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
    # Bornes de la reformulation et des appels d'outils (ADR-022) ; 0 : désactivés
    max_reformulations: int = 0
    max_tool_iterations: int = 0
