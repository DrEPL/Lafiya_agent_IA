"""Clients du worker, créés une fois au démarrage et réutilisés (CDC §4.5, §12).

Le contexte regroupe Redis, MongoDB (via Beanie), le client HTTP partagé
(Voyage, API Graph de Meta), Qdrant, le LLM et le graphe compilé.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import httpx
import redis.asyncio as aioredis
from qdrant_client import AsyncQdrantClient

from app.agent.graph import Agent, build_agent
from app.agent.state import AgentDeps, AgentStore, Sender
from app.core.config import Settings
from app.models.schemas import MessageState
from app.services.embeddings import QueryEmbedder
from app.services.llm import LlmService
from app.services.qdrant import CorpusSearch, create_qdrant_client
from app.services.store import HistoryTurn, MongoStore, TraceRecord, TurnRecord
from app.services.whatsapp import WhatsAppSender

HTTP_TIMEOUT_SECONDS = 15.0


class WorkerStore(AgentStore, Protocol):
    """Opérations MongoDB utilisées par la tâche (MongoStore en production)."""

    async def begin_message(self, wamid: str, user_hash: str, message_type: str) -> int | None: ...

    async def finish_message(
        self, wamid: str, state: MessageState, error: str | None = None
    ) -> None: ...

    async def get_or_create_profile(self, user_hash: str) -> tuple[str | None, bool]: ...

    async def touch_profile(self, user_hash: str, language: str | None) -> None: ...

    async def save_trace(self, trace: TraceRecord) -> None: ...

    async def recent_history(
        self, user_hash: str, max_exchanges: int, since: datetime
    ) -> list[HistoryTurn]: ...

    async def save_turns(self, user_hash: str, turns: list[TurnRecord]) -> None: ...


@dataclass
class WorkerContext:
    settings: Settings
    redis: aioredis.Redis
    store: WorkerStore
    agent: Agent
    sender: Sender
    http: httpx.AsyncClient | None = None
    qdrant: AsyncQdrantClient | None = None


def create_worker_context(settings: Settings, redis: aioredis.Redis) -> WorkerContext:
    """Crée les clients externes et compile le graphe."""
    http = httpx.AsyncClient(timeout=HTTP_TIMEOUT_SECONDS)
    qdrant = create_qdrant_client(settings)
    store = MongoStore()
    sender = WhatsAppSender(settings, http)
    deps = AgentDeps(
        llm=LlmService(settings),
        embedder=QueryEmbedder(settings, http),
        search=CorpusSearch(qdrant, settings.QDRANT_COLLECTION, settings.rag_search_languages),
        sender=sender,
        store=store,
        top_k=settings.RAG_TOP_K,
        score_threshold=settings.RAG_SCORE_THRESHOLD,
        max_reformulations=settings.RAG_MAX_REFORMULATIONS,
        max_tool_iterations=settings.AGENT_MAX_TOOL_ITERATIONS,
    )
    return WorkerContext(
        settings=settings,
        redis=redis,
        store=store,
        agent=build_agent(deps),
        sender=sender,
        http=http,
        qdrant=qdrant,
    )


async def close_worker_context(context: WorkerContext) -> None:
    """Ferme les clients HTTP et Qdrant."""
    if context.http is not None:
        await context.http.aclose()
    if context.qdrant is not None:
        await context.qdrant.close()
