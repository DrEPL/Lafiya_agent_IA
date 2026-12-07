"""Outils que le modèle peut appeler pendant la génération (ADR-022).

Chaque outil déclare un nom, une description et un schéma d'arguments
Pydantic, transmis au modèle par bind_tools. Le nœud tools du graphe valide
les arguments puis exécute l'appel, dans la limite de
AGENT_MAX_TOOL_ITERATIONS tours et d'un appel par tour.

Règles communes à tout outil :
- il ne renvoie au modèle que des données validées ;
- ses arguments dérivent du texte de l'utilisateur : ils ne sont jamais
  journalisés, seul ToolOutcome.detail l'est ;
- un outil n'est atteignable qu'après le triage et la recherche : les
  branches de sécurité (urgence, détresse, médicament, hors périmètre) n'en
  appellent aucun.

Outils des notes vocales (ADR-025), proposés seulement quand le message reçu
est une note vocale ; une conversation écrite garde le seul outil de recherche :
- send_voice_note et send_message : le texte passe le garde-fou dans
  l'outil, avant tout envoi ; un seul envoi par message ; l'accueil part
  d'abord au premier contact. Après un envoi, le graphe se termine.
- save_user_profile : enregistre seulement ce que la personne a dit
  explicitement (langue de réponse, genre) ; seuls les noms des champs sont
  journalisés.

Un futur outil métier (centres de santé...) devra d'abord être concilié avec
la règle 5 du prompt de génération (aucun numéro, adresse ni nom
d'établissement) et la règle phone_number du garde-fou.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, cast

from pydantic import BaseModel, Field

from app.agent.delivery import TEXT, VOICE, Outgoing, deliver
from app.agent.guardrail import check_answer
from app.agent.messages import StandardMessage, render
from app.agent.prompts import NO_ANSWER_MARKER, format_extracts
from app.agent.state import AgentDeps, AgentStore, Embedder, Route, Searcher
from app.core.logging import event_logger
from app.models.schemas import LogLevel
from app.services.llm import MAX_QUERY_CHARS
from app.services.qdrant import RetrievedChunk
from app.services.retry import RetryCallback

SEARCH_TOOL_NAME = "search_corpus"
SEND_VOICE_TOOL_NAME = "send_voice_note"
SEND_TEXT_TOOL_NAME = "send_message"
PROFILE_TOOL_NAME = "save_user_profile"
# Outils proposés seulement pour une note vocale (ADR-025)
VOICE_TOOL_NAMES = frozenset({SEND_VOICE_TOOL_NAME, SEND_TEXT_TOOL_NAME, PROFILE_TOOL_NAME})
MAX_SENT_CHARS = 1500
# Texte renvoyé au modèle quand la recherche n'apporte aucun extrait nouveau
NO_NEW_EXTRACT = "Aucun nouvel extrait pertinent. Réponds avec les extraits déjà fournis."


@dataclass(frozen=True)
class ToolContext:
    """Contexte d'exécution d'un appel d'outil."""

    wamid: str
    known_chunk_ids: frozenset[str] = frozenset()
    on_retry: RetryCallback | None = None
    state: Mapping[str, Any] = field(default_factory=dict)  # état du graphe, en lecture


@dataclass(frozen=True)
class ToolOutcome:
    """Résultat d'un appel d'outil.

    Attributes:
        content: Texte renvoyé au modèle (résultat de l'outil).
        chunks: Extraits validés à ajouter à la trace de la réponse (§6.6).
        detail: Métadonnées journalisables, sans texte de l'utilisateur.
        status: "ok", ou motif du refus (journalisé).
        updates: Champs de l'état du graphe modifiés par l'outil (envoi, profil).
    """

    content: str
    chunks: list[RetrievedChunk] = field(default_factory=list)
    detail: dict[str, object] = field(default_factory=dict)
    status: str = "ok"
    updates: dict[str, Any] = field(default_factory=dict)


class AgentTool(Protocol):
    name: str
    description: str
    args_model: type[BaseModel]

    async def run(self, args: BaseModel, context: ToolContext) -> ToolOutcome: ...


def tool_spec(tool: AgentTool) -> dict[str, Any]:
    """Schéma de l'outil au format Anthropic, pour bind_tools."""
    return {
        "name": tool.name,
        "description": tool.description,
        "input_schema": tool.args_model.model_json_schema(),
    }


class SearchCorpusArgs(BaseModel):
    query: str = Field(
        min_length=3,
        max_length=MAX_QUERY_CHARS,
        description=(
            "Requête de recherche courte, en français ou en anglais, sans nom ni détail personnel"
        ),
    )


class SearchCorpusTool:
    """Recherche d'extraits complémentaires dans le corpus validé.

    Mêmes garanties que le nœud retrieve : extraits validés, langues du
    corpus, seuil de score. Les extraits déjà fournis au modèle sont exclus.
    """

    name: str = SEARCH_TOOL_NAME
    description: str = (
        "Recherche d'autres extraits validés de documents de l'OMS sur le "
        "diabète, l'hypertension artérielle et leurs facteurs de risque. À "
        "utiliser seulement si les extraits déjà fournis ne permettent pas de "
        "répondre."
    )
    args_model: type[BaseModel] = SearchCorpusArgs

    def __init__(
        self, embedder: Embedder, search: Searcher, top_k: int, score_threshold: float
    ) -> None:
        self._embedder = embedder
        self._search = search
        self._top_k = top_k
        self._threshold = score_threshold

    async def run(self, args: BaseModel, context: ToolContext) -> ToolOutcome:
        query = cast(SearchCorpusArgs, args).query
        vector = await self._embedder.embed_query(query, on_retry=context.on_retry)
        candidates = await self._search.search(vector, self._top_k, on_retry=context.on_retry)
        relevant = [chunk for chunk in candidates if chunk.score >= self._threshold]
        new = [chunk for chunk in relevant if chunk.chunk_id not in context.known_chunk_ids]
        detail: dict[str, object] = {
            "results": len(candidates),
            "relevant": len(relevant),
            "new": len(new),
            "top_score": round(candidates[0].score, 4) if candidates else None,
            "threshold": self._threshold,
            "chunk_ids": [chunk.chunk_id for chunk in new],
        }
        if not new:
            return ToolOutcome(NO_NEW_EXTRACT, [], detail)
        content = format_extracts([(chunk.document_title, chunk.text) for chunk in new])
        return ToolOutcome(content, new, detail)


class SendArgs(BaseModel):
    text: str = Field(
        min_length=1,
        max_length=MAX_SENT_CHARS,
        description="Réponse complète à envoyer à la personne, rédigée selon les règles",
    )


class SendTool:
    """Envoi de la réponse par le modèle, après le garde-fou (ADR-025)."""

    args_model: type[BaseModel] = SendArgs

    def __init__(self, deps: AgentDeps, name: str, channel: str, description: str) -> None:
        self._deps = deps
        self.name = name
        self.channel = channel
        self.description = description

    async def run(self, args: BaseModel, context: ToolContext) -> ToolOutcome:
        text = cast(SendArgs, args).text.strip()
        state = context.state
        wamid = context.wamid
        if state.get("delivered"):
            return ToolOutcome(
                "Une réponse a déjà été envoyée pour ce message. N'envoie rien d'autre.",
                status="already_sent",
            )
        if NO_ANSWER_MARKER in text:
            event_logger.emit(
                "no_relevant_source",
                message_id=wamid,
                detail={"reason": "model_no_answer", "via": self.name},
            )
            return ToolOutcome("", status="no_answer", updates={"route": Route.NO_SOURCE})
        check = check_answer(text)
        if not check.passed:
            event_logger.emit(
                "guardrail_failed",
                level=LogLevel.WARNING,
                message_id=wamid,
                detail={"reasons": check.reasons, "via": self.name},
            )
            return ToolOutcome(
                "Réponse refusée par le contrôle.",
                status="guardrail_failed",
                updates={"route": Route.FALLBACK, "guardrail_passed": False},
            )
        max_chars = self._deps.voice_max_answer_chars
        if self.channel == VOICE and len(text) > max_chars:
            return ToolOutcome(
                f"Réponse trop longue pour une note vocale ({len(text)} caractères, "
                f"{max_chars} au plus) : raccourcis-la à 2 ou 3 phrases et rappelle l'outil.",
                status="too_long",
                detail={"chars": len(text), "max_chars": max_chars},
            )
        event_logger.emit("guardrail_passed", message_id=wamid, detail={"via": self.name})

        outgoing: list[Outgoing] = []
        if state.get("is_new_user"):
            welcome = render(StandardMessage.WELCOME, state.get("language"))
            outgoing.append(Outgoing(StandardMessage.WELCOME.value, welcome))
        outgoing.append(Outgoing("generated", text, self.channel))
        delivery = await deliver(state, self._deps, outgoing)
        updates: dict[str, Any] = {
            "route": Route.ANSWER,
            "guardrail_passed": True,
            "draft_answer": text,
            "final_answer": text,
            "reply_kind": "generated",
            "delivered": True,
            **delivery.as_state(),
        }
        if delivery.send_error:
            return ToolOutcome("L'envoi a échoué.", status="send_failed", updates=updates)
        return ToolOutcome(
            "Réponse envoyée.", detail={"chars": len(text), "sent": delivery.sent}, updates=updates
        )


class SaveUserProfileArgs(BaseModel):
    gender: Literal["female", "male"] | None = Field(
        default=None,
        description=("Seulement si la personne a dit explicitement être une femme ou un homme"),
    )
    preferred_language: Literal["fr", "en", "wo"] | None = Field(
        default=None,
        description=(
            "Seulement si la personne a demandé explicitement à être répondue dans cette langue"
        ),
    )


class SaveUserProfileTool:
    """Enregistre les choix exprimés par la personne (ADR-025)."""

    name: str = PROFILE_TOOL_NAME
    description: str = (
        "Enregistre la langue de réponse que la personne vient de demander "
        "explicitement (« réponds-moi en wolof »), ou le genre qu'elle vient "
        "d'indiquer explicitement. Parler une langue n'est pas une demande. Ne "
        "jamais déduire le genre de la voix, du prénom ou du style."
    )
    args_model: type[BaseModel] = SaveUserProfileArgs

    def __init__(self, store: AgentStore) -> None:
        self._store = store

    async def run(self, args: BaseModel, context: ToolContext) -> ToolOutcome:
        values = cast(SaveUserProfileArgs, args)
        if values.gender is None and values.preferred_language is None:
            return ToolOutcome("Aucune information à enregistrer.", status="empty")
        fields = await self._store.save_user_profile(
            str(context.state.get("user_hash") or ""), values.gender, values.preferred_language
        )
        updates: dict[str, Any] = {}
        content = "Profil enregistré."
        if values.gender is not None:
            updates["gender"] = values.gender
        language = values.preferred_language
        if language is not None:
            updates.update(
                chosen_language=language,
                reply_language=language,
                language="en" if language == "en" else "fr",
            )
            content += (
                " Rédige ta réponse en anglais."
                if language == "en"
                else " Rédige ta réponse en français"
                + (" : elle sera traduite en wolof avant d'être lue." if language == "wo" else ".")
            )
        return ToolOutcome(content, detail={"fields": fields}, updates=updates)


def build_tools(deps: AgentDeps) -> Sequence[AgentTool]:
    """Outils mis à la disposition du modèle ; aucun si les appels sont désactivés.

    Les outils des notes vocales n'existent que si la transcription est
    configurée ; le nœud generate ne les propose que pour une note vocale.
    """
    if deps.max_tool_iterations <= 0:
        return []
    tools: list[AgentTool] = [
        SearchCorpusTool(deps.embedder, deps.search, deps.top_k, deps.score_threshold)
    ]
    if deps.transcriber is not None:
        if deps.synthesizer is not None:
            tools.append(
                SendTool(
                    deps,
                    SEND_VOICE_TOOL_NAME,
                    VOICE,
                    (
                        "Envoie la réponse en note vocale. Réponse courte et orale, contrôlée "
                        "avant l'envoi ; un seul envoi par message."
                    ),
                )
            )
        tools.append(
            SendTool(
                deps,
                SEND_TEXT_TOOL_NAME,
                TEXT,
                (
                    "Envoie la réponse par écrit, si la personne le demande. Réponse "
                    "contrôlée avant l'envoi ; un seul envoi par message."
                ),
            )
        )
        tools.append(SaveUserProfileTool(deps.store))
    return tools
