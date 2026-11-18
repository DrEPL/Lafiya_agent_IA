"""Indexation des vecteurs dans Qdrant (local ou Cloud).

Crée la collection si elle n'existe pas.
Taille des vecteurs adaptée au provider actif :
    EMBEDDING_PROVIDER=ollama  → 768 dims (nomic-embed-text)
    EMBEDDING_PROVIDER=openai  → 1536 dims (text-embedding-3-small)

Upsert par lots de 100 points — idempotent grâce aux IDs uuid5.
Conformité CDC §6.3 et §7.4, ADR-006 : collection unique lafiya_corpus_who,
métadonnées obligatoires, index de charge utile sur language et status.
"""

import logging
import os

from qdrant_client import QdrantClient
from qdrant_client.http.models import (
    Distance,
    FieldCondition,
    Filter,
    FilterSelector,
    MatchAny,
    PayloadSchemaType,
    PointStruct,
    VectorParams,
)

from scripts.ingest.chunker import TextChunk
from scripts.ingest.embedder import get_embedding_model, get_vector_size

logger = logging.getLogger("lafiya.upsert")

BATCH_SIZE = 100

# Payload additionnel pour traçabilité
EMBEDDING_PROVIDER = os.getenv("EMBEDDING_PROVIDER", "ollama")
CORPUS_VERSION = os.getenv("CORPUS_VERSION", "v1")

# Champs filtrés : language et status à la recherche (CDC §6.3),
# document_id pour le remplacement des chunks d'un document (CDC §7.5)
INDEXED_PAYLOAD_FIELDS = ("language", "status", "document_id")


def _build_client(qdrant_url: str, qdrant_api_key: str) -> QdrantClient:
    """Construit le client Qdrant (local ou Cloud selon l'URL)."""
    is_local = "localhost" in qdrant_url or "127.0.0.1" in qdrant_url
    if is_local:
        # Connexion locale — pas besoin de clé API
        return QdrantClient(url=qdrant_url, timeout=30)
    return QdrantClient(url=qdrant_url, api_key=qdrant_api_key, timeout=30)


def _ensure_collection(
    client: QdrantClient,
    collection_name: str,
    vector_size: int,
) -> None:
    """Crée la collection si elle n'existe pas.

    Si elle existe avec une taille différente, lève une ValueError
    pour forcer une recréation manuelle (sécurité anti-corruption).
    """
    existing = {c.name for c in client.get_collections().collections}
    if collection_name in existing:
        # Vérifier la cohérence des dimensions
        info = client.get_collection(collection_name)
        vectors_cfg = info.config.params.vectors
        if isinstance(vectors_cfg, dict):
            # Multi-vecteurs : on vérifie le premier
            existing_size = next(iter(vectors_cfg.values())).size
        elif vectors_cfg is not None:
            existing_size = vectors_cfg.size  # type: ignore[union-attr]
        else:
            existing_size = 0
        if existing_size != vector_size:
            raise ValueError(
                f"Collection '{collection_name}' existe avec {existing_size} dims "
                f"mais le provider actuel requiert {vector_size} dims. "
                "Supprimez la collection manuellement (Qdrant Dashboard) et relancez."
            )
        logger.info("Collection '%s' déjà existante (%d dims).", collection_name, existing_size)
    else:
        client.create_collection(
            collection_name=collection_name,
            vectors_config=VectorParams(size=vector_size, distance=Distance.COSINE),
        )
        logger.info(
            "Collection '%s' créée (%d dims, cosinus, provider=%s).",
            collection_name,
            vector_size,
            EMBEDDING_PROVIDER,
        )

    # Création idempotente des index de charge utile (filtres language / status)
    for field_name in INDEXED_PAYLOAD_FIELDS:
        client.create_payload_index(
            collection_name=collection_name,
            field_name=field_name,
            field_schema=PayloadSchemaType.KEYWORD,
        )


def upsert_embeddings(
    embedded: list[tuple[TextChunk, list[float]]],
    qdrant_url: str,
    qdrant_api_key: str,
    collection_name: str,
    replace_document_ids: set[str] | None = None,
) -> int:
    """Indexe les vecteurs dans Qdrant.

    Args:
        embedded:             Paires (chunk, vecteur) issues de l'embedder.
        qdrant_url:           URL du serveur Qdrant (local ou Cloud).
        qdrant_api_key:       Clé API Qdrant (vide pour usage local).
        collection_name:      Nom de la collection cible.
        replace_document_ids: Documents dont les anciens points sont supprimés
                              avant l'écriture (CDC §7.5) : un nouveau découpage
                              laisserait sinon des chunks orphelins.

    Returns:
        Nombre de points effectivement upsertés.
    """
    vector_size = get_vector_size()
    embedding_model = get_embedding_model()
    client = _build_client(qdrant_url, qdrant_api_key)
    _ensure_collection(client, collection_name, vector_size)

    if replace_document_ids:
        client.delete(
            collection_name=collection_name,
            points_selector=FilterSelector(
                filter=Filter(
                    must=[
                        FieldCondition(
                            key="document_id", match=MatchAny(any=sorted(replace_document_ids))
                        )
                    ]
                )
            ),
            wait=True,
        )
        logger.info(
            "Anciens points supprimés pour %d documents avant réécriture.",
            len(replace_document_ids),
        )

    total_upserted = 0
    total_batches = (len(embedded) + BATCH_SIZE - 1) // BATCH_SIZE

    for batch_idx in range(0, len(embedded), BATCH_SIZE):
        batch = embedded[batch_idx : batch_idx + BATCH_SIZE]
        batch_num = batch_idx // BATCH_SIZE + 1

        points = [
            PointStruct(
                id=chunk.chunk_id,
                vector=vector,
                payload={
                    # Métadonnées obligatoires (CDC §7.4, ADR-006)
                    "source_url": chunk.url,
                    "document_title": chunk.title,
                    "publication_date": chunk.publication_date,
                    "language": chunk.language,
                    "status": chunk.status,
                    "chunk_index": chunk.chunk_index,
                    "content_hash": chunk.content_hash,
                    "document_id": chunk.document_id,
                    "document_hash": chunk.document_hash,
                    "embedding_model": embedding_model,
                    "corpus_version": CORPUS_VERSION,
                    # Métadonnées complémentaires
                    "source": chunk.source,
                    "topic": chunk.topic,
                    "doc_type": chunk.doc_type,
                    "total_chunks": chunk.total_chunks,
                    "token_count": chunk.token_count,
                    "text": chunk.text,
                    "scraped_at": chunk.scraped_at,
                    "embedding_provider": EMBEDDING_PROVIDER,
                },
            )
            for chunk, vector in batch
        ]

        client.upsert(collection_name=collection_name, points=points, wait=True)
        total_upserted += len(points)
        logger.info(
            "Upsert batch %d/%d — %d points (total : %d)",
            batch_num,
            total_batches,
            len(points),
            total_upserted,
        )

    logger.info("Indexation terminée : %d points dans '%s'.", total_upserted, collection_name)
    return total_upserted
