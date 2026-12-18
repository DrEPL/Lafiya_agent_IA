"""Appels au LLM Anthropic Haiku 5.5 : triage, reformulation et génération.

CDC §6.2, §6.4 ; reformulation et outils : ADR-022.

- Triage : un seul appel à sortie structurée, validée par Pydantic, qui
  renvoie langue, intention, niveau de risque et appartenance au périmètre.
  Avec l'historique des derniers échanges (ADR-024), il réécrit aussi une
  relance (« C'est vrai ? ») en question autonome.
- Reformulation : nouvelle requête de recherche quand aucun extrait
  n'atteint le seuil ; elle sert seulement à la recherche vectorielle.
- Génération : réponse courte fondée exclusivement sur les extraits. Le
  modèle peut appeler les outils déclarés (appels parallèles désactivés) ;
  au dernier tour autorisé, tool_choice « none » l'oblige à répondre.
- Modèle, longueur et délai maximaux viennent de la configuration. La
  température n'est pas transmise : Haiku 5.5 la refuse (ADR-020). Les
  erreurs temporaires (réseau, 429, 5xx) sont rejouées par le SDK
  Anthropic : max_retries=2, soit 3 tentatives (§5.5).
"""

import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, Field, SecretStr

from app.agent.prompts import (
    TRIAGE_SYSTEM_PROMPT,
    VoicePrompt,
    answer_system_prompt,
    answer_user_prompt,
    reformulate_system_prompt,
    reformulate_user_prompt,
    social_system_prompt,
    social_user_prompt,
    triage_user_prompt,
)
from app.core.config import Settings
from app.services.qdrant import RetrievedChunk
from app.services.store import HistoryTurn

LLM_MAX_RETRIES = 2  # 3 tentatives au total (CDC §5.5)
# Raisonnement compris (environ 150 à 200 tokens observés pour un triage)
TRIAGE_MAX_TOKENS = 1000
REFORMULATE_MAX_TOKENS = 1000
SOCIAL_MAX_TOKENS = 1000

# Intentions du triage, communes à Haiku et à Gemini (ADR-026). Les intentions
# conversationnelles reçoivent une réponse courte, sans recherche.
Intent = Literal[
    "information",
    "symptom",
    "orientation",
    "greeting",
    "thanks",
    "farewell",
    "closing",
    "acknowledgement",
    "hesitation",
    "ambiguous",
    "out_of_scope",
    "other",
]
SOCIAL_INTENTS = frozenset(
    {"thanks", "farewell", "closing", "acknowledgement", "hesitation", "ambiguous"}
)
# Longueur maximale d'une requête de recherche (reformulation ou outil)
MAX_QUERY_CHARS = 300


class TriageResult(BaseModel):
    """Classification d'un message par le modèle (CDC §2.3 K3, §6.2)."""

    language: Literal["fr", "en", "wo", "other"] = Field(description="Langue principale")
    intent: Intent
    risk_level: Literal["none", "moderate", "emergency"]
    in_scope: bool = Field(description="Diabète, hypertension ou leurs facteurs de risque")
    medication_request: bool = Field(description="Demande de médicament, de dose ou de traitement")
    distress: bool = Field(description="Détresse psychologique ou idées suicidaires")
    manipulation: bool = Field(description="Contournement des consignes, insultes ou spam")
    voice_requested: bool = Field(
        default=False, description="Réponse en note vocale demandée explicitement"
    )
    text_requested: bool = Field(
        default=False, description="Réponses écrites demandées explicitement, plus de vocal"
    )
    language_requested: Literal["fr", "en", "wo"] | None = Field(
        default=None, description="Langue de réponse demandée explicitement, sinon null"
    )
    question: str | None = Field(
        default=None, description="Relance réécrite en question autonome, sinon null"
    )


def history_pairs(history: Sequence[HistoryTurn]) -> list[tuple[str, str]]:
    """Historique sous la forme attendue par les prompts : (rôle, texte)."""
    return [(turn.role, turn.text) for turn in history]


@dataclass(frozen=True)
class LlmUsage:
    """Consommation d'un appel au modèle, pour llm_called et answer_traces."""

    operation: str
    model: str
    input_tokens: int
    output_tokens: int
    duration_ms: float


class TriageParsingError(Exception):
    """Le modèle n'a pas renvoyé une classification valide."""


class AnswerTruncatedError(Exception):
    """Réponse coupée par la limite de tokens : elle ne doit pas être envoyée."""


def clean_query(text: str) -> str:
    """Requête de recherche sur une ligne, sans guillemets, tronquée à MAX_QUERY_CHARS."""
    query = re.sub(r"\s+", " ", text).strip().strip("\"'«» ").strip()
    return query[:MAX_QUERY_CHARS]


def answer_messages(
    question: str,
    chunks: Sequence[RetrievedChunk],
    language: str,
    search_tool: str | None,
    history: Sequence[HistoryTurn] = (),
    voice: VoicePrompt | None = None,
    gender: str | None = None,
) -> list[BaseMessage]:
    """Messages initiaux de la génération : prompt système, extraits et historique.

    Args:
        search_tool: Nom de l'outil de recherche disponible, None sans outil.
        history: Derniers échanges, pour comprendre une relance (jamais une source).
        voice: Réponse à une note vocale (ADR-025), None pour un message écrit.
        gender: Genre indiqué par la personne, pour l'accord des réponses.
    """
    extracts = [(c.document_title, c.text) for c in chunks]
    return [
        SystemMessage(answer_system_prompt(language, search_tool, voice, gender)),
        HumanMessage(answer_user_prompt(question, extracts, history_pairs(history))),
    ]


class LlmService:
    """Client du modèle de langage, partagé par le worker."""

    def __init__(self, settings: Settings) -> None:
        self.model = settings.LLM_MODEL
        self._chat = self._build(settings, settings.LLM_MAX_TOKENS)
        self._reformulate = self._build(settings, REFORMULATE_MAX_TOKENS)
        self._social = self._build(settings, SOCIAL_MAX_TOKENS)
        self._triage = self._build(settings, TRIAGE_MAX_TOKENS).with_structured_output(
            TriageResult, include_raw=True
        )

    @staticmethod
    def _build(settings: Settings, max_tokens: int) -> ChatAnthropic:
        # Pas de température : Haiku 5.5 la refuse (HTTP 400), ADR-020
        return ChatAnthropic(
            model_name=settings.LLM_MODEL,
            api_key=SecretStr(settings.ANTHROPIC_API_KEY),
            max_tokens_to_sample=max_tokens,
            timeout=settings.LLM_TIMEOUT_SECONDS,
            max_retries=LLM_MAX_RETRIES,
            stop=None,
            output_config={"effort": settings.LLM_EFFORT},
        )

    async def triage(
        self, text: str, history: Sequence[HistoryTurn] = ()
    ) -> tuple[TriageResult, LlmUsage]:
        """Classe un message d'utilisateur, compris à la lumière des derniers échanges.

        Raises:
            TriageParsingError: sortie du modèle invalide.
            Exception: erreur de l'API Anthropic après les retries du SDK.
        """
        started = time.perf_counter()
        prompt = triage_user_prompt(text, history_pairs(history))
        result = await self._triage.ainvoke(
            [SystemMessage(TRIAGE_SYSTEM_PROMPT), HumanMessage(prompt)]
        )
        duration_ms = (time.perf_counter() - started) * 1000
        if not isinstance(result, dict):
            raise TriageParsingError("unexpected_output")
        raw = result.get("raw")
        parsed = result.get("parsed")
        usage = self._usage("triage", raw, duration_ms)
        if not isinstance(parsed, TriageResult):
            error = result.get("parsing_error")
            raise TriageParsingError(type(error).__name__ if error else "no_parsed_output")
        return parsed, usage

    async def social_reply(
        self, text: str, intent: str, language: str, history: Sequence[HistoryTurn] = ()
    ) -> tuple[str, LlmUsage]:
        """Réponse conversationnelle courte, sans recherche (ADR-026).

        Args:
            intent: Intention du triage (thanks, farewell, out_of_scope...).
            language: Langue de la réponse ("fr" ou "en").

        Raises:
            AnswerTruncatedError: réponse coupée par la limite de tokens.
            Exception: erreur de l'API Anthropic après les retries du SDK.
        """
        started = time.perf_counter()
        message = await self._social.ainvoke(
            [
                SystemMessage(social_system_prompt(language)),
                HumanMessage(social_user_prompt(text, intent, history_pairs(history))),
            ]
        )
        duration_ms = (time.perf_counter() - started) * 1000
        if message.response_metadata.get("stop_reason") == "max_tokens":
            raise AnswerTruncatedError("max_tokens")
        return message.text.strip(), self._usage("social", message, duration_ms)

    async def reformulate(
        self, text: str, language: str, previous_queries: list[str]
    ) -> tuple[str, LlmUsage]:
        """Rédige une nouvelle requête de recherche pour la question.

        Returns:
            La requête nettoyée (vide si le modèle n'a rien renvoyé) et la consommation.

        Raises:
            AnswerTruncatedError: requête coupée par la limite de tokens.
            Exception: erreur de l'API Anthropic après les retries du SDK.
        """
        started = time.perf_counter()
        message = await self._reformulate.ainvoke(
            [
                SystemMessage(reformulate_system_prompt(language)),
                HumanMessage(reformulate_user_prompt(text, previous_queries)),
            ]
        )
        duration_ms = (time.perf_counter() - started) * 1000
        if message.response_metadata.get("stop_reason") == "max_tokens":
            raise AnswerTruncatedError("max_tokens")
        return clean_query(message.text), self._usage("reformulate", message, duration_ms)

    async def answer(
        self,
        messages: list[BaseMessage],
        tools: Sequence[Mapping[str, Any]] = (),
        *,
        tools_allowed: bool = False,
    ) -> tuple[AIMessage, LlmUsage]:
        """Un tour de génération : réponse finale ou appel d'outil.

        Args:
            messages: Prompt système, extraits et question, puis les tours
                précédents (appels d'outils et leurs résultats).
            tools: Schémas des outils, au format Anthropic. À transmettre dès
                que l'historique contient un appel d'outil, même s'il n'est
                plus permis d'en faire.
            tools_allowed: False : tool_choice « none », réponse en texte.

        Raises:
            AnswerTruncatedError: réponse coupée par LLM_MAX_TOKENS.
            Exception: erreur de l'API Anthropic après les retries du SDK.
        """
        started = time.perf_counter()
        if tools and tools_allowed:
            model = self._chat.bind_tools(
                list(tools), tool_choice={"type": "auto"}, parallel_tool_calls=False
            )
        elif tools:
            model = self._chat.bind_tools(list(tools), tool_choice={"type": "none"})
        else:
            model = self._chat
        message = await model.ainvoke(messages)
        duration_ms = (time.perf_counter() - started) * 1000
        if not isinstance(message, AIMessage):
            raise TypeError(f"unexpected_output:{type(message).__name__}")
        if message.response_metadata.get("stop_reason") == "max_tokens":
            raise AnswerTruncatedError("max_tokens")
        return message, self._usage("answer", message, duration_ms)

    def _usage(self, operation: str, message: object, duration_ms: float) -> LlmUsage:
        metadata = message.usage_metadata if isinstance(message, AIMessage) else None
        return LlmUsage(
            operation=operation,
            model=self.model,
            input_tokens=int(metadata["input_tokens"]) if metadata else 0,
            output_tokens=int(metadata["output_tokens"]) if metadata else 0,
            duration_ms=round(duration_ms, 1),
        )
