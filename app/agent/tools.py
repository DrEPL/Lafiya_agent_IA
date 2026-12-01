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

Un futur outil métier (centres de santé...) devra d'abord être concilié avec
la règle 5 du prompt de génération (aucun numéro, adresse ni nom
d'établissement) et la règle phone_number du garde-fou.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, cast

from pydantic import BaseModel, Field

from app.agent.prompts import format_extracts
from app.agent.state import AgentDeps, Embedder, Searcher
from app.services.llm import MAX_QUERY_CHARS
from app.services.qdrant import RetrievedChunk
from app.services.retry import RetryCallback

SEARCH_TOOL_NAME = "search_corpus"
# Texte renvoyé au modèle quand la recherche n'apporte aucun extrait nouveau
NO_NEW_EXTRACT = "Aucun nouvel extrait pertinent. Réponds avec les extraits déjà fournis."


@dataclass(frozen=True)
class ToolContext:
    """Contexte d'exécution d'un appel d'outil."""

    wamid: str
    known_chunk_ids: frozenset[str] = frozenset()
    on_retry: RetryCallback | None = None


@dataclass(frozen=True)
class ToolOutcome:
    """Résultat d'un appel d'outil.

    Attributes:
        content: Texte renvoyé au modèle (résultat de l'outil).
        chunks: Extraits validés à ajouter à la trace de la réponse (§6.6).
        detail: Métadonnées journalisables, sans texte de l'utilisateur.
    """

    content: str
    chunks: list[RetrievedChunk] = field(default_factory=list)
    detail: dict[str, object] = field(default_factory=dict)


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
        "Recherche d'autres extraits validés de documents de l'OMS sur le diabète, "
        "l'hypertension artérielle et leurs facteurs de risque. À utiliser seulement "
        "si les extraits déjà fournis ne permettent pas de répondre."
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


def build_tools(deps: AgentDeps) -> Sequence[AgentTool]:
    """Outils mis à la disposition du modèle ; aucun si les appels sont désactivés."""
    if deps.max_tool_iterations <= 0:
        return []
    return [SearchCorpusTool(deps.embedder, deps.search, deps.top_k, deps.score_threshold)]
