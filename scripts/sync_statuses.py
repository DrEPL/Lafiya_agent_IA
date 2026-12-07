"""Réconciliation des statuts de validation entre MongoDB et Qdrant (ADR-027).

Recopie le statut de chaque document de source_documents sur ses points
Qdrant, sans recalcul d'embedding, puis enregistre index_sync. Lancée à la fin
de chaque ingestion, elle couvre une décision prise pendant un run qui avait lu
les anciens statuts. À lancer aussi à la main après une panne de Qdrant.
Un événement document_statuses_synced (sans texte de document) est consigné
dans logs.

Usage :
    .venv\\Scripts\\python.exe -m scripts.sync_statuses
"""

import asyncio

from beanie import init_beanie
from pymongo import AsyncMongoClient

from app.core.config import get_settings
from app.models.schemas import LogEntry, LogLevel, LogSource, SourceDocument
from app.services.corpus_status import SyncReport, sync_statuses
from app.services.qdrant import create_qdrant_client


async def reconcile(log_source: LogSource) -> SyncReport:
    """Recopie tous les statuts dans Qdrant et enregistre index_sync.

    Lève une exception si MongoDB est injoignable ; un échec de Qdrant est
    rendu dans le bilan et sur chaque document concerné.
    """
    settings = get_settings()
    mongo: AsyncMongoClient = AsyncMongoClient(settings.MONGODB_URI, serverSelectionTimeoutMS=10000)
    qdrant = create_qdrant_client(settings)
    try:
        await init_beanie(
            database=mongo[settings.MONGODB_DB], document_models=[SourceDocument, LogEntry]
        )
        documents = await SourceDocument.find_all().to_list()
        report = await sync_statuses(qdrant, settings.QDRANT_COLLECTION, documents)
        for document in report.changed:
            await document.save()
        await LogEntry(
            level=LogLevel.WARNING if report.failed else LogLevel.INFO,
            source=log_source,
            event="document_statuses_synced",
            detail={
                "documents": len(documents),
                "synced": report.synced,
                "failed": report.failed,
                "skipped": report.skipped,
            },
        ).insert()
        return report
    finally:
        await qdrant.close()
        await mongo.close()


def describe(report: SyncReport) -> str:
    """Résumé lisible d'une réconciliation."""
    text = f"Statuts recopiés dans Qdrant : {report.synced}"
    if report.failed:
        text += f", échec pour {report.failed[0]}, {report.skipped} non tenté(s)"
    return text + "."


if __name__ == "__main__":
    print(describe(asyncio.run(reconcile(LogSource.REVIEW))))
