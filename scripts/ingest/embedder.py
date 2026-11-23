"""Génération des embeddings via Ollama (dev local) ou Voyage AI (prod).

Le provider actif est fixé par EMBEDDING_PROVIDER (fichier .env, ADR-016) :
    ollama → nomic-embed-text (768 dims), local et gratuit
    voyage → voyage-4 (1024 dims), API Voyage AI, multilingue

Anthropic ne propose pas de modèle d'embeddings ; Voyage AI est le fournisseur
qu'il recommande. Les vecteurs de deux providers ne sont pas comparables :
changer de provider impose de recréer la collection Qdrant.

Traitement par lots avec retry sur erreurs transitoires et repli chunk par
chunk sur erreur de contenu (ADR-014).
"""

import logging
import time

import httpx

from app.core.config import get_settings
from scripts.ingest.chunker import TextChunk

logger = logging.getLogger("lafiya.embedder")

OLLAMA_VECTOR_SIZE = 768

VOYAGE_API_URL = "https://api.voyageai.com/v1/embeddings"
VOYAGE_VECTOR_SIZE = 1024  # dimension par défaut de la série voyage-4
VOYAGE_TIMEOUT_SECONDS = 60.0
DEFAULT_RETRY_AFTER_SECONDS = 60.0

MAX_RETRIES = 5
INITIAL_BACKOFF = 2.0  # secondes
# Attentes successives tolérées sur un quota dépassé (429) avant d'arrêter
# l'embedding : un chunk n'est jamais écarté pour une raison de quota.
MAX_RATE_LIMIT_WAITS = 30


class EmbeddingAuthError(Exception):
    """Clé API absente ou refusée : inutile de poursuivre."""


class EmbeddingInputError(Exception):
    """Erreur liée au contenu d'un texte : réessayer le lot entier ne sert à rien."""


class EmbeddingRateLimitError(Exception):
    """Quota de requêtes ou de tokens dépassé (HTTP 429)."""

    def __init__(self, message: str, retry_after: float) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class EmbeddingQuotaExhaustedError(Exception):
    """Quota toujours dépassé après MAX_RATE_LIMIT_WAITS attentes : arrêt de l'embedding."""


def get_embedding_provider() -> str:
    """Retourne le provider actif ("ollama" ou "voyage")."""
    return get_settings().EMBEDDING_PROVIDER


def get_vector_size() -> int:
    """Retourne la taille du vecteur selon le provider actif."""
    return OLLAMA_VECTOR_SIZE if get_embedding_provider() == "ollama" else VOYAGE_VECTOR_SIZE


def get_embedding_model() -> str:
    """Retourne le nom du modèle d'embedding actif (métadonnée Qdrant, CDC §7.4)."""
    settings = get_settings()
    if settings.EMBEDDING_PROVIDER == "ollama":
        return settings.OLLAMA_EMBED_MODEL
    return settings.VOYAGE_EMBED_MODEL


# ------------------------------------------------------------------ Ollama


def _embed_ollama(texts: list[str]) -> list[list[float]]:
    """Embedding via Ollama (HTTP local, aucun coût)."""
    import ollama  # import local : inutile si provider = voyage

    settings = get_settings()
    client = ollama.Client(host=settings.OLLAMA_BASE_URL)
    vectors: list[list[float]] = []
    for text in texts:
        resp = client.embeddings(model=settings.OLLAMA_EMBED_MODEL, prompt=text)
        vectors.append(resp["embedding"])
    return vectors


# ------------------------------------------------------------------ Voyage AI


def _embed_voyage(texts: list[str], input_type: str = "document") -> list[list[float]]:
    """Embedding via l'API REST Voyage AI.

    input_type vaut "document" à l'ingestion et devra valoir "query" pour
    vectoriser les questions des utilisateurs (préfixe d'instruction Voyage).
    """
    settings = get_settings()
    response = httpx.post(
        VOYAGE_API_URL,
        headers={"Authorization": f"Bearer {settings.VOYAGE_API_KEY}"},
        json={
            "model": settings.VOYAGE_EMBED_MODEL,
            "input": texts,
            "input_type": input_type,
            "output_dimension": VOYAGE_VECTOR_SIZE,
            "truncation": False,  # un texte trop long doit échouer, pas être tronqué
        },
        timeout=VOYAGE_TIMEOUT_SECONDS,
    )
    if response.status_code in (401, 403):
        raise EmbeddingAuthError(f"Voyage AI a refusé la clé (HTTP {response.status_code})")
    if response.status_code == 429:
        retry_after = response.headers.get("Retry-After", "")
        delay = float(retry_after) if retry_after.isdigit() else DEFAULT_RETRY_AFTER_SECONDS
        raise EmbeddingRateLimitError("Quota Voyage AI dépassé (HTTP 429)", delay)
    if response.status_code in (400, 413, 422):
        raise EmbeddingInputError(f"HTTP {response.status_code} : {response.text[:200]}")
    response.raise_for_status()

    data = sorted(response.json()["data"], key=lambda item: item["index"])
    return [item["embedding"] for item in data]


# ------------------------------------------------------------------ Repli


def _embed(texts: list[str]) -> list[list[float]]:
    if get_embedding_provider() == "ollama":
        return _embed_ollama(texts)
    return _embed_voyage(texts)


def _embed_with_quota(texts: list[str]) -> list[list[float]]:
    """Appelle le provider en attendant la fin du quota (429) autant que nécessaire.

    Les erreurs de quota ne consomment pas les tentatives normales et ne
    déclenchent jamais le repli : elles ne disent rien du contenu des textes.
    """
    for wait in range(1, MAX_RATE_LIMIT_WAITS + 1):
        try:
            return _embed(texts)
        except EmbeddingRateLimitError as exc:
            logger.warning(
                "  Quota dépassé (429) — attente %.0fs (%d/%d)",
                exc.retry_after,
                wait,
                MAX_RATE_LIMIT_WAITS,
            )
            time.sleep(exc.retry_after)
    raise EmbeddingQuotaExhaustedError(
        f"Quota toujours dépassé après {MAX_RATE_LIMIT_WAITS} attentes : "
        "réduisez EMBEDDING_BATCH_SIZE ou vérifiez le niveau du compte Voyage"
    )


def _is_input_error(exc: Exception) -> bool:
    """Erreur liée au contenu d'un texte : réessayer le lot entier ne sert à rien."""
    return isinstance(exc, EmbeddingInputError) or "exceeds the context length" in str(exc)


def _embed_one_by_one(batch: list[TextChunk]) -> list[tuple[TextChunk, list[float]]]:
    """Vectorise un lot chunk par chunk pour n'écarter que les chunks fautifs."""
    results: list[tuple[TextChunk, list[float]]] = []
    for chunk in batch:
        try:
            results.append((chunk, _embed_with_quota([chunk.text])[0]))
        except (EmbeddingAuthError, EmbeddingQuotaExhaustedError):
            raise
        except Exception as exc:
            logger.error(
                "  Chunk écarté (%s #%d, %d caractères) : %s",
                chunk.document_id,
                chunk.chunk_index,
                len(chunk.text),
                exc,
            )
    return results


# ------------------------------------------------------------------ Public API


def embed_chunks(chunks: list[TextChunk]) -> list[tuple[TextChunk, list[float]]]:
    """Génère les embeddings pour une liste de chunks.

    Args:
        chunks: Chunks à embedder (sortie de chunker.py).

    Returns:
        Liste de tuples (chunk, vecteur). Les chunks en erreur sont ignorés.
    """
    settings = get_settings()
    provider = settings.EMBEDDING_PROVIDER
    batch_size = settings.EMBEDDING_BATCH_SIZE
    logger.info("Provider embedding : %s — modèle : %s", provider, get_embedding_model())

    if provider == "voyage" and not settings.VOYAGE_API_KEY:
        logger.error("VOYAGE_API_KEY manquant dans .env (ou EMBEDDING_PROVIDER=ollama en dev).")
        return []

    results: list[tuple[TextChunk, list[float]]] = []
    total_batches = (len(chunks) + batch_size - 1) // batch_size

    try:
        for batch_idx in range(0, len(chunks), batch_size):
            batch = chunks[batch_idx : batch_idx + batch_size]
            batch_num = batch_idx // batch_size + 1
            logger.info(
                "Embedding batch %d/%d (%d chunks)...", batch_num, total_batches, len(batch)
            )

            texts = [c.text for c in batch]
            backoff = INITIAL_BACKOFF

            for attempt in range(1, MAX_RETRIES + 1):
                try:
                    vectors = _embed_with_quota(texts)
                    for chunk, vector in zip(batch, vectors, strict=True):
                        results.append((chunk, vector))
                    logger.info("  Batch %d OK — %d vecteurs", batch_num, len(batch))
                    break

                except (EmbeddingAuthError, EmbeddingQuotaExhaustedError):
                    raise

                except Exception as exc:
                    if _is_input_error(exc) or attempt == MAX_RETRIES:
                        # Repli : un chunk fautif ne doit pas faire perdre tout le lot
                        logger.warning(
                            "  Batch %d en échec (%s) — repli chunk par chunk", batch_num, exc
                        )
                        recovered = _embed_one_by_one(batch)
                        results.extend(recovered)
                        logger.info(
                            "  Batch %d : %d/%d chunks récupérés",
                            batch_num,
                            len(recovered),
                            len(batch),
                        )
                        break

                    logger.warning(
                        "  Erreur (%s) — attente %.1fs (tentative %d/%d)",
                        exc,
                        backoff,
                        attempt,
                        MAX_RETRIES,
                    )
                    time.sleep(backoff)
                    backoff = min(backoff * 2, 60.0)

    except EmbeddingAuthError as exc:
        logger.error("  %s — vérifiez VOYAGE_API_KEY dans .env", exc)
    except EmbeddingQuotaExhaustedError as exc:
        logger.error("  Embedding interrompu : %s", exc)

    logger.info("Embedding terminé : %d/%d chunks vectorisés", len(results), len(chunks))
    return results
