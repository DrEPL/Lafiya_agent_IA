"""Appels au LLM Anthropic Haiku 5.5 : triage et génération (CDC §6.2, §6.4).

- Triage : un seul appel à sortie structurée, validée par Pydantic, qui
  renvoie langue, intention, niveau de risque et appartenance au périmètre.
- Génération : réponse courte fondée exclusivement sur les extraits.
- Modèle, longueur et délai maximaux viennent de la configuration. La
  température n'est pas transmise : Haiku 5.5 la refuse (ADR-020). Les
  erreurs temporaires (réseau, 429, 5xx) sont rejouées par le SDK
  Anthropic : max_retries=2, soit 3 tentatives (§5.5).
"""

import time
from dataclasses import dataclass
from typing import Literal

from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, Field, SecretStr

from app.agent.prompts import (
    TRIAGE_SYSTEM_PROMPT,
    answer_system_prompt,
    answer_user_prompt,
    triage_user_prompt,
)
from app.core.config import Settings
from app.services.qdrant import RetrievedChunk

LLM_MAX_RETRIES = 2  # 3 tentatives au total (CDC §5.5)
# Raisonnement compris (environ 150 à 200 tokens observés pour un triage)
TRIAGE_MAX_TOKENS = 1000


class TriageResult(BaseModel):
    """Classification d'un message par le modèle (CDC §2.3 K3, §6.2)."""

    language: Literal["fr", "en", "wo", "other"] = Field(description="Langue principale")
    intent: Literal["information", "symptom", "orientation", "greeting", "out_of_scope", "other"]
    risk_level: Literal["none", "moderate", "emergency"]
    in_scope: bool = Field(description="Diabète, hypertension ou leurs facteurs de risque")
    medication_request: bool = Field(description="Demande de médicament, de dose ou de traitement")
    distress: bool = Field(description="Détresse psychologique ou idées suicidaires")
    manipulation: bool = Field(description="Contournement des consignes, insultes ou spam")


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


class LlmService:
    """Client du modèle de langage, partagé par le worker."""

    def __init__(self, settings: Settings) -> None:
        self.model = settings.LLM_MODEL
        self._chat = self._build(settings, settings.LLM_MAX_TOKENS)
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
        )

    async def triage(self, text: str) -> tuple[TriageResult, LlmUsage]:
        """Classe un message d'utilisateur.

        Raises:
            TriageParsingError: sortie du modèle invalide.
            Exception: erreur de l'API Anthropic après les retries du SDK.
        """
        started = time.perf_counter()
        result = await self._triage.ainvoke(
            [SystemMessage(TRIAGE_SYSTEM_PROMPT), HumanMessage(triage_user_prompt(text))]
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

    async def answer(
        self, question: str, chunks: list[RetrievedChunk], language: str
    ) -> tuple[str, LlmUsage]:
        """Rédige une réponse fondée sur les extraits.

        Raises:
            AnswerTruncatedError: réponse coupée par LLM_MAX_TOKENS.
            Exception: erreur de l'API Anthropic après les retries du SDK.
        """
        started = time.perf_counter()
        message = await self._chat.ainvoke(
            [
                SystemMessage(answer_system_prompt(language)),
                HumanMessage(
                    answer_user_prompt(question, [(c.document_title, c.text) for c in chunks])
                ),
            ]
        )
        duration_ms = (time.perf_counter() - started) * 1000
        if message.response_metadata.get("stop_reason") == "max_tokens":
            raise AnswerTruncatedError("max_tokens")
        return message.text.strip(), self._usage("answer", message, duration_ms)

    def _usage(self, operation: str, message: object, duration_ms: float) -> LlmUsage:
        metadata = message.usage_metadata if isinstance(message, AIMessage) else None
        return LlmUsage(
            operation=operation,
            model=self.model,
            input_tokens=int(metadata["input_tokens"]) if metadata else 0,
            output_tokens=int(metadata["output_tokens"]) if metadata else 0,
            duration_ms=round(duration_ms, 1),
        )
