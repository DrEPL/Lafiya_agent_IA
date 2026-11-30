"""Vectorisation des questions des utilisateurs (worker, étape K4).

Le provider et le modèle doivent être ceux qui ont servi à indexer la
collection (ADR-011, ADR-016) : Voyage AI `voyage-4` en production, avec
input_type "query" pour les questions ("document" à l'ingestion), ou Ollama
`nomic-embed-text` en développement local.
"""

import httpx

from app.core.config import Settings
from app.services.retry import (
    ExternalServiceError,
    RetryCallback,
    call_with_retries,
    error_from_response,
    error_from_transport,
)

SERVICE = "embedding"
VOYAGE_API_URL = "https://api.voyageai.com/v1/embeddings"
VOYAGE_VECTOR_SIZE = 1024  # identique à scripts/ingest/embedder.py
TIMEOUT_SECONDS = 15.0


class QueryEmbedder:
    """Calcule le vecteur d'une question avec le provider de la collection."""

    def __init__(self, settings: Settings, http: httpx.AsyncClient) -> None:
        self._settings = settings
        self._http = http

    @property
    def model(self) -> str:
        """Nom du modèle d'embedding actif."""
        if self._settings.EMBEDDING_PROVIDER == "ollama":
            return self._settings.OLLAMA_EMBED_MODEL
        return self._settings.VOYAGE_EMBED_MODEL

    async def embed_query(self, text: str, *, on_retry: RetryCallback | None = None) -> list[float]:
        """Vectorise une question.

        Raises:
            ExternalServiceError: clé absente ou refusée, ou service
                indisponible après les retries.
        """
        return await call_with_retries(lambda: self._embed_once(text), on_retry=on_retry)

    async def _embed_once(self, text: str) -> list[float]:
        if self._settings.EMBEDDING_PROVIDER == "ollama":
            url = f"{self._settings.OLLAMA_BASE_URL.rstrip('/')}/api/embeddings"
            body: dict[str, object] = {"model": self._settings.OLLAMA_EMBED_MODEL, "prompt": text}
            headers: dict[str, str] = {}
        else:
            if not self._settings.VOYAGE_API_KEY:
                raise ExternalServiceError(SERVICE, "VOYAGE_API_KEY absente", transient=False)
            url = VOYAGE_API_URL
            body = {
                "model": self._settings.VOYAGE_EMBED_MODEL,
                "input": [text],
                "input_type": "query",
                "output_dimension": VOYAGE_VECTOR_SIZE,
            }
            headers = {"Authorization": f"Bearer {self._settings.VOYAGE_API_KEY}"}

        try:
            response = await self._http.post(
                url, json=body, headers=headers, timeout=TIMEOUT_SECONDS
            )
        except httpx.TransportError as exc:
            raise error_from_transport(SERVICE, exc, idempotent=True) from exc
        if not response.is_success:
            raise error_from_response(SERVICE, response)

        data = response.json()
        if self._settings.EMBEDDING_PROVIDER == "ollama":
            return data["embedding"]
        return data["data"][0]["embedding"]
