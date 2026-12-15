"""Clients du worker, créés une fois au démarrage et réutilisés (CDC §4.5, §12).

Le contexte regroupe Redis, MongoDB (via Beanie), le client HTTP partagé
(Voyage, API Graph de Meta), Qdrant, le LLM, les services des notes vocales
(ElevenLabs, Gemini pour le wolof, ADR-025), le graphe compilé et le client
LangFuse (ADR-029).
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
from app.core.tracing import Tracer
from app.models.schemas import MessageState
from app.services.embeddings import QueryEmbedder
from app.services.llm import LlmService
from app.services.qdrant import CorpusSearch, create_qdrant_client
from app.services.store import HistoryTurn, MongoStore, ProfileInfo, TraceRecord, TurnRecord
from app.services.translation import WolofTranslator
from app.services.voice import SpeechSynthesizer, SpeechTranscriber, create_elevenlabs_client
from app.services.whatsapp import WhatsAppSender

HTTP_TIMEOUT_SECONDS = 15.0


class WorkerStore(AgentStore, Protocol):
    """Opérations MongoDB utilisées par la tâche (MongoStore en production)."""

    async def begin_message(self, wamid: str, user_hash: str, message_type: str) -> int | None: ...

    async def finish_message(
        self, wamid: str, state: MessageState, error: str | None = None
    ) -> None: ...

    async def get_or_create_profile(self, user_hash: str) -> ProfileInfo: ...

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
    tracer: Tracer | None = None
    http: httpx.AsyncClient | None = None
    qdrant: AsyncQdrantClient | None = None


def create_worker_context(settings: Settings, redis: aioredis.Redis) -> WorkerContext:
    """Crée les clients externes et compile le graphe."""
    http = httpx.AsyncClient(timeout=HTTP_TIMEOUT_SECONDS)
    qdrant = create_qdrant_client(settings)
    store = MongoStore()
    sender = WhatsAppSender(settings, http)
    transcriber, synthesizer, translator = _voice_services(settings)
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
        transcriber=transcriber,
        synthesizer=synthesizer,
        translator=translator,
        voice_max_input_bytes=settings.VOICE_MAX_INPUT_BYTES,
        voice_max_answer_chars=settings.VOICE_MAX_ANSWER_CHARS,
    )
    return WorkerContext(
        settings=settings,
        redis=redis,
        store=store,
        agent=build_agent(deps),
        sender=sender,
        tracer=Tracer(settings),
        http=http,
        qdrant=qdrant,
    )


def _voice_services(
    settings: Settings,
) -> tuple[SpeechTranscriber | None, SpeechSynthesizer | None, WolofTranslator | None]:
    """Services des notes vocales (ADR-025) ; aucun sans clé ElevenLabs."""
    if not settings.voice_available:
        return None, None, None
    client = create_elevenlabs_client(settings)
    transcriber = SpeechTranscriber(client, settings.ELEVENLABS_STT_MODEL)
    synthesizer = SpeechSynthesizer(
        client,
        settings.ELEVENLABS_TTS_MODEL,
        settings.ELEVENLABS_VOICE_ID,
        settings.ELEVENLABS_TTS_FORMAT,
        female_voice_id=settings.ELEVENLABS_VOICE_ID_FEMALE,
        wolof_voice_id=settings.ELEVENLABS_VOICE_ID_WOLOF,
    )
    translator = WolofTranslator(settings) if settings.GEMINI_API_KEY else None
    return transcriber, synthesizer, translator


async def close_worker_context(context: WorkerContext) -> None:
    """Envoie les dernières traces, puis ferme les clients HTTP et Qdrant."""
    if context.tracer is not None:
        context.tracer.shutdown()
    if context.http is not None:
        await context.http.aclose()
    if context.qdrant is not None:
        await context.qdrant.close()
