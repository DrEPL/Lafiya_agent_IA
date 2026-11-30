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
"""

from dataclasses import dataclass

from qdrant_client import AsyncQdrantClient
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse
from qdrant_client.http.models import FieldCondition, Filter, MatchAny, MatchValue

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
        except UnexpectedResponse as exc:
            status = exc.status_code or 0
            raise ExternalServiceError(
                SERVICE,
                f"HTTP {status}",
                transient=status == 429 or status >= 500,
                status_code=status,
            ) from exc
        except ResponseHandlingException as exc:  # erreurs réseau et délais
            raise ExternalServiceError(SERVICE, type(exc).__name__, transient=True) from exc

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
