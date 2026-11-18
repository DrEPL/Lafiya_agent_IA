"""Traçabilité de l'ingestion dans MongoDB.

Conformité CDC §7.3 (étape 13), §7.5, §7.6, §8.1, §9.2 et ADR-008, ADR-013 :
- source_documents : un document par source, avec son statut de validation médicale ;
- ingestion_runs   : un rapport par exécution du pipeline ;
- logs             : événements document_ingested / document_failed (source "scraper").

Les entrées de logs sont bufferisées en mémoire puis écrites en une fois par
insert_many en fin d'exécution (ADR-008). Aucun texte de document n'est
journalisé : seulement l'URL source, le nombre de chunks et le statut.
"""

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime

from beanie import init_beanie
from pymongo import AsyncMongoClient

from app.core.config import get_settings
from app.models.schemas import (
    IngestionRun,
    LogEntry,
    LogLevel,
    LogSource,
    SourceDocument,
    ValidationStatus,
)
from scripts.ingest.chunker import KnownDocument

_MODELS = [SourceDocument, IngestionRun, LogEntry]


@dataclass(frozen=True)
class DocumentSummary:
    """Bilan d'un document traité pendant l'exécution."""

    source_url: str
    title: str
    language: str
    document_hash: str
    chunk_count: int  # chunks effectivement indexés dans Qdrant


@dataclass
class RunReport:
    """Rapport d'exécution, converti en IngestionRun à l'écriture."""

    started_at: datetime
    mode: str
    embedding_provider: str
    embedding_model: str
    collection: str
    failures: list[str] = field(default_factory=list)
    documents_processed: int = 0
    chunks_total: int = 0
    chunks_added: int = 0


async def _open() -> AsyncMongoClient:
    settings = get_settings()
    client: AsyncMongoClient = AsyncMongoClient(
        settings.MONGODB_URI, serverSelectionTimeoutMS=10000
    )
    await init_beanie(database=client[settings.MONGODB_DB], document_models=_MODELS)
    return client


async def _load_known_documents() -> dict[str, KnownDocument]:
    client = await _open()
    try:
        documents = await SourceDocument.find_all().to_list()
    finally:
        await client.close()
    return {
        doc.source_url: KnownDocument(
            status=doc.status.value,
            document_hash=doc.document_hash,
            publication_date=doc.publication_date.isoformat() if doc.publication_date else None,
        )
        for doc in documents
    }


def load_known_documents() -> dict[str, KnownDocument]:
    """Charge l'état de validation des documents connus.

    Lève une exception si MongoDB est injoignable : le pipeline doit alors
    s'arrêter avant l'embedding plutôt que produire une ingestion non tracée.
    """
    return asyncio.run(_load_known_documents())


async def _record(report: RunReport, summaries: list[DocumentSummary]) -> int:
    client = await _open()
    try:
        now = datetime.now(UTC)
        new_documents = 0
        log_buffer: list[LogEntry] = []

        for summary in summaries:
            document = await SourceDocument.find_one(
                SourceDocument.source_url == summary.source_url
            )
            if document is None:
                document = SourceDocument(
                    source_url=summary.source_url,
                    title=summary.title,
                    language=summary.language,
                    document_hash=summary.document_hash,
                    chunk_count=summary.chunk_count,
                    ingested_at=now,
                )
                await document.insert()
                new_documents += 1
            else:
                if document.document_hash != summary.document_hash:
                    # Contenu modifié : la validation précédente ne couvre plus ce texte
                    document.status = ValidationStatus.PENDING
                    document.validated_at = None
                document.title = summary.title
                document.language = summary.language
                document.document_hash = summary.document_hash
                document.chunk_count = summary.chunk_count
                document.ingested_at = now
                await document.save()

            indexed = summary.chunk_count > 0
            log_buffer.append(
                LogEntry(
                    level=LogLevel.INFO if indexed else LogLevel.WARNING,
                    source=LogSource.SCRAPER,
                    event="document_ingested" if indexed else "document_failed",
                    detail={
                        "source_url": summary.source_url,
                        "chunk_count": summary.chunk_count,
                        "status": document.status.value,
                    },
                )
            )

        for failure in report.failures:
            log_buffer.append(
                LogEntry(
                    level=LogLevel.WARNING,
                    source=LogSource.SCRAPER,
                    event="ingestion_failure",
                    detail={"reason": failure},
                )
            )

        await IngestionRun(
            started_at=report.started_at,
            finished_at=now,
            mode=report.mode,
            new_documents=new_documents,
            chunks_added=report.chunks_added,
            failures=report.failures,
            documents_processed=report.documents_processed,
            chunks_total=report.chunks_total,
            embedding_provider=report.embedding_provider,
            embedding_model=report.embedding_model,
            collection=report.collection,
        ).insert()

        if log_buffer:
            await LogEntry.insert_many(log_buffer)
        return new_documents
    finally:
        await client.close()


def record_ingestion(report: RunReport, summaries: list[DocumentSummary]) -> int:
    """Écrit source_documents, ingestion_runs et logs. Retourne le nombre de nouveaux documents."""
    return asyncio.run(_record(report, summaries))
