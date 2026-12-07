"""Recherche vectorielle dans le corpus validé (worker, étape K4).

Conformité CDC (§6.3, §7.4) :
- Filtre status = validated : seuls les documents validés par le référent
  médical sont interrogés.
- Filtre de langue : toutes les langues du corpus (RAG_SEARCH_LANGUAGES,
  fr et en par défaut) pour toute question, la réponse étant rédigée dans la
  langue de l'utilisateur (ADR-020, écart au §2.3 K4).
- Chaque extrait porte ses métadonnées (source, titre, date, version).
- Le seuil de score est appliqué par l'agent, pour journaliser le meilleur
  score même quand il est insuffisant (calibrage, §13).
- set_document_status recopie le statut de validation décidé dans MongoDB sur
  les points d'un document, sans réingestion (ADR-027).
- fetch_document_chunks lit tous les extraits d'un document, quel que soit
  leur statut, pour la relecture par un validateur (ADR-027).
"""

from dataclasses import dataclass
from functools import partial

from qdrant_client import AsyncQdrantClient
from qdrant_client.conversions.common_types import PointId
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse
from qdrant_client.http.models import (
    FieldCondition,
    Filter,
    FilterSelector,
    MatchAny,
    MatchValue,
    Record,
)

from app.core.config import Settings
from app.services.retry import ExternalServiceError, RetryCallback, call_with_retries

SERVICE = "qdrant"
TIMEOUT_SECONDS = 10
PAYLOAD_FIELDS = [
    "text",
    "document_title",
    "source_url",
    "publication_date",
    "language",
    "document_id",
    "corpus_version",
]


@dataclass(frozen=True)
class RetrievedChunk:
    """Extrait du corpus retourné par la recherche, avec ses métadonnées."""

    chunk_id: str
    score: float
    text: str
    document_title: str
    source_url: str
    language: str
    publication_date: str | None = None
    document_id: str | None = None
    corpus_version: str | None = None


def qdrant_connection(settings: Settings) -> tuple[str, str | None]:
    """URL et clé de l'instance interrogée : Qdrant local si configuré, sinon Cloud."""
    if settings.QDRANT_LOCAL_URL:
        return settings.QDRANT_LOCAL_URL, None
    return settings.QDRANT_URL, settings.QDRANT_API_KEY or None


def create_qdrant_client(settings: Settings) -> AsyncQdrantClient:
    """Crée le client Qdrant asynchrone réutilisé par le worker."""
    url, api_key = qdrant_connection(settings)
    return AsyncQdrantClient(url=url, api_key=api_key, timeout=TIMEOUT_SECONDS)


def _service_error(exc: UnexpectedResponse | ResponseHandlingException) -> ExternalServiceError:
    """Traduit une erreur du client Qdrant ; seules 429, 5xx et le réseau sont rejouées."""
    if isinstance(exc, UnexpectedResponse):
        status = exc.status_code or 0
        return ExternalServiceError(
            SERVICE,
            f"HTTP {status}",
            transient=status == 429 or status >= 500,
            status_code=status,
        )
    return ExternalServiceError(SERVICE, type(exc).__name__, transient=True)  # réseau, délais


SCROLL_PAGE_SIZE = 256


def _document_filter(document_id: str) -> Filter:
    return Filter(must=[FieldCondition(key="document_id", match=MatchValue(value=document_id))])


async def set_document_status(
    client: AsyncQdrantClient,
    collection: str,
    document_id: str,
    status: str,
    *,
    on_retry: RetryCallback | None = None,
) -> None:
    """Recopie le statut de validation sur tous les points d'un document (ADR-027).

    Aucun recalcul d'embedding : seule la charge utile « status » change, sur
    le filtre document_id (indexé). Un document sans point n'est pas une erreur.

    Raises:
        ExternalServiceError: Qdrant indisponible après les retries, ou
            requête refusée.
    """

    selector = FilterSelector(filter=_document_filter(document_id))

    async def _set_once() -> None:
        try:
            await client.set_payload(
                collection_name=collection,
                payload={"status": status},
                points=selector,
                wait=True,
            )
        except (UnexpectedResponse, ResponseHandlingException) as exc:
            raise _service_error(exc) from exc

    await call_with_retries(_set_once, on_retry=on_retry)


@dataclass(frozen=True)
class DocumentChunk:
    """Extrait d'un document, pour la relecture par un validateur (ADR-027)."""

    chunk_index: int
    text: str
    token_count: int | None = None


async def _scroll_page(
    client: AsyncQdrantClient, collection: str, document_id: str, offset: PointId | None
) -> tuple[list[Record], PointId | None]:
    try:
        return await client.scroll(
            collection_name=collection,
            scroll_filter=_document_filter(document_id),
            limit=SCROLL_PAGE_SIZE,
            offset=offset,
            with_payload=["chunk_index", "text", "token_count"],
            with_vectors=False,
        )
    except (UnexpectedResponse, ResponseHandlingException) as exc:
        raise _service_error(exc) from exc


async def fetch_document_chunks(
    client: AsyncQdrantClient,
    collection: str,
    document_id: str,
    *,
    on_retry: RetryCallback | None = None,
) -> list[DocumentChunk]:
    """Tous les extraits d'un document, quel que soit leur statut, par chunk_index.

    Un document compte au plus quelques centaines d'extraits : ils sont lus en
    entier puis triés, chunk_index n'ayant pas d'index de tri dans Qdrant.

    Raises:
        ExternalServiceError: Qdrant indisponible après les retries, ou
            requête refusée.
    """
    chunks: list[DocumentChunk] = []
    offset: PointId | None = None
    while True:
        points, offset = await call_with_retries(
            partial(_scroll_page, client, collection, document_id, offset), on_retry=on_retry
        )
        for point in points:
            payload = point.payload or {}
            token_count = payload.get("token_count")
            chunks.append(
                DocumentChunk(
                    chunk_index=int(payload.get("chunk_index", 0)),
                    text=str(payload.get("text", "")),
                    token_count=int(token_count) if token_count is not None else None,
                )
            )
        if offset is None:
            break
    return sorted(chunks, key=lambda chunk: chunk.chunk_index)


class CorpusSearch:
    """Recherche des extraits validés les plus proches d'un vecteur."""

    def __init__(self, client: AsyncQdrantClient, collection: str, languages: list[str]) -> None:
        self._client = client
        self._collection = collection
        self.languages = languages

    async def search(
        self, vector: list[float], limit: int, *, on_retry: RetryCallback | None = None
    ) -> list[RetrievedChunk]:
        """Retourne au plus `limit` extraits validés, par score décroissant.

        Raises:
            ExternalServiceError: Qdrant indisponible après les retries, ou
                requête refusée.
        """
        return await call_with_retries(lambda: self._search_once(vector, limit), on_retry=on_retry)

    async def _search_once(self, vector: list[float], limit: int) -> list[RetrievedChunk]:
        query_filter = Filter(
            must=[
                FieldCondition(key="status", match=MatchValue(value="validated")),
                FieldCondition(key="language", match=MatchAny(any=self.languages)),
            ]
        )
        try:
            response = await self._client.query_points(
                collection_name=self._collection,
                query=vector,
                query_filter=query_filter,
                limit=limit,
                with_payload=PAYLOAD_FIELDS,
                with_vectors=False,
            )
        except (UnexpectedResponse, ResponseHandlingException) as exc:
            raise _service_error(exc) from exc

        chunks: list[RetrievedChunk] = []
        for point in response.points:
            payload = point.payload or {}
            chunks.append(
                RetrievedChunk(
                    chunk_id=str(point.id),
                    score=float(point.score),
                    text=str(payload.get("text", "")),
                    document_title=str(payload.get("document_title", "")),
                    source_url=str(payload.get("source_url", "")),
                    language=str(payload.get("language", "")),
                    publication_date=payload.get("publication_date"),
                    document_id=payload.get("document_id"),
                    corpus_version=payload.get("corpus_version"),
                )
            )
        return chunks
