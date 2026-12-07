"""Reprise des statuts posés avant l'interface de validation (ADR-023, ADR-027).

Les documents « validated » et « rejected » de source_documents ont été posés à
la main par le responsable du projet, sans validateur ni historique. Ce script
les rattache au rôle project_lead et écrit une entrée d'historique pour chacun.
Les documents validés restent servis par le RAG ; l'interface les présente
« à relire par le référent ». Le script est idempotent : un document qui a déjà
un rôle de validateur n'est pas modifié.
- Sans --apply : compte les documents concernés, sans rien modifier.
- Avec --apply : l'administrateur retape le nombre annoncé ; la reprise a lieu
  seulement s'il correspond, puis un événement review_history_backfilled (sans
  texte de document) est consigné dans logs.

Usage :
    .venv\\Scripts\\python.exe -m scripts.backfill_review_history
    .venv\\Scripts\\python.exe -m scripts.backfill_review_history --apply
"""

import argparse
import asyncio
from datetime import UTC, datetime

from beanie import init_beanie
from pymongo import AsyncMongoClient

from app.core.config import get_settings
from app.models.schemas import (
    DocumentReview,
    LogEntry,
    LogLevel,
    LogSource,
    ReviewAction,
    ReviewerRole,
    SourceDocument,
    ValidationStatus,
    utcnow,
)

# Décision du responsable du projet sur les statuts du nouveau cluster (ADR-023)
ADR_023_DECISION_DATE = datetime(2026, 12, 2, tzinfo=UTC)
BACKFILLED_STATUSES = (ValidationStatus.VALIDATED, ValidationStatus.REJECTED)
COMMENTS = {
    ValidationStatus.VALIDATED: (
        "Validation prononcée par le responsable du projet avant l'interface de validation "
        "(ADR-023). À relire par le référent médical."
    ),
    ValidationStatus.REJECTED: (
        "Rejet prononcé par le responsable du projet avant l'interface de validation "
        "(ADR-015, ADR-023)."
    ),
}


def needs_backfill(document: SourceDocument) -> bool:
    """Vrai pour un statut posé à la main, sans validateur enregistré."""
    return document.status in BACKFILLED_STATUSES and document.validated_by_role is None


def backfill_document(document: SourceDocument, now: datetime) -> DocumentReview | None:
    """Rattache la décision au responsable du projet et retourne l'entrée d'historique.

    Retourne None si le document n'est pas concerné. Le statut n'est pas modifié :
    un document validé reste servi par le RAG.
    """
    if not needs_backfill(document) or document.id is None:
        return None
    document.validated_by_role = ReviewerRole.PROJECT_LEAD
    document.reviewed_hash = document.document_hash
    document.validated_at = document.validated_at or ADR_023_DECISION_DATE
    document.last_comment = COMMENTS[document.status]
    return DocumentReview(
        document_id=document.id,
        source_url=document.source_url,
        action=ReviewAction(document.status.value),
        from_status=None,  # statut antérieur inconnu : base recréée le 2026-12-02
        to_status=document.status,
        document_hash=document.document_hash,
        reviewer_role=ReviewerRole.PROJECT_LEAD,
        comment=document.last_comment,
        created_at=now,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Reprise des statuts de validation posés avant l'interface (ADR-027)"
    )
    parser.add_argument("--apply", action="store_true", help="appliquer après confirmation")
    return parser.parse_args()


async def main(apply: bool) -> None:
    settings = get_settings()
    client: AsyncMongoClient = AsyncMongoClient(settings.MONGODB_URI)
    try:
        await init_beanie(
            database=client[settings.MONGODB_DB],
            document_models=[SourceDocument, DocumentReview, LogEntry],
        )
        documents = [d for d in await SourceDocument.find_all().to_list() if needs_backfill(d)]
        counts = {
            status.value: sum(1 for d in documents if d.status == status)
            for status in BACKFILLED_STATUSES
        }
        print(f"Documents à reprendre : {len(documents)} {counts}.")
        if not documents or not apply:
            if documents:
                print("Aucune modification (relancer avec --apply pour reprendre).")
            return

        answer = input(f"Pour confirmer, tapez le nombre de documents ({len(documents)}) : ")
        if answer.strip() != str(len(documents)):
            print("Confirmation incorrecte : aucune modification.")
            return

        now = utcnow()
        done = 0
        for document in documents:
            review = backfill_document(document, now)
            if review is None:
                continue
            await document.save()
            await review.insert()
            done += 1
        await LogEntry(
            level=LogLevel.INFO,
            source=LogSource.REVIEW,
            event="review_history_backfilled",
            detail={"documents": done, **counts},
        ).insert()
        print(f"Documents repris : {done}.")
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main(parse_args().apply))
