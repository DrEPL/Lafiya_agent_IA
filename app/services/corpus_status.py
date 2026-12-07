"""Recopie des statuts de validation de MongoDB vers Qdrant (ADR-027).

MongoDB (source_documents) fait foi ; Qdrant en garde une copie dans la
charge utile « status » de chaque point, que la recherche filtre. Le champ
index_sync du document dit si la dernière recopie a réussi. Ce module ne lit
ni n'écrit MongoDB : l'appelant charge les documents et enregistre ceux dont
index_sync a changé.
"""

from dataclasses import dataclass, field

from qdrant_client import AsyncQdrantClient

from app.models.schemas import IndexSync, SourceDocument
from app.services.qdrant import set_document_status
from app.services.retry import ExternalServiceError, RetryCallback


@dataclass
class SyncReport:
    """Bilan d'une réconciliation."""

    synced: int = 0
    failed: list[str] = field(default_factory=list)  # source_url en échec
    skipped: int = 0  # documents non tentés après un échec
    changed: list[SourceDocument] = field(default_factory=list)  # index_sync modifié


async def sync_document_status(
    client: AsyncQdrantClient,
    collection: str,
    document: SourceDocument,
    *,
    on_retry: RetryCallback | None = None,
) -> IndexSync:
    """Recopie le statut d'un document dans Qdrant et met à jour index_sync.

    Ne lève pas d'exception : un échec est rendu par IndexSync.FAILED.
    """
    try:
        await set_document_status(
            client, collection, document.source_url, document.status.value, on_retry=on_retry
        )
    except ExternalServiceError:
        document.index_sync = IndexSync.FAILED
    else:
        document.index_sync = IndexSync.OK
    return document.index_sync


async def sync_statuses(
    client: AsyncQdrantClient,
    collection: str,
    documents: list[SourceDocument],
    *,
    on_retry: RetryCallback | None = None,
) -> SyncReport:
    """Recopie le statut de tous les documents dans Qdrant.

    S'arrête au premier échec : Qdrant est alors probablement indisponible, et
    chaque document coûterait ses retries. Les documents non tentés gardent
    leur index_sync. Idempotent : relancer ne change rien de plus.
    """
    report = SyncReport()
    for position, document in enumerate(documents):
        before = document.index_sync
        result = await sync_document_status(client, collection, document, on_retry=on_retry)
        if result != before:
            report.changed.append(document)
        if result == IndexSync.FAILED:
            report.failed.append(document.source_url)
            report.skipped = len(documents) - position - 1
            break
        report.synced += 1
    return report
