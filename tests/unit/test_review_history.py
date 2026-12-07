"""Historique de validation (ADR-027) : remise en attente par l'ingestion et reprise ADR-023.

Les modèles Beanie sont construits par model_construct, sans MongoDB.
"""

from datetime import UTC, datetime

import pytest
from beanie import PydanticObjectId

from app.models.schemas import (
    DocumentReview,
    IndexSync,
    ReviewAction,
    ReviewerRole,
    SourceDocument,
    ValidationStatus,
)
from scripts import backfill_review_history as backfill
from scripts.ingest import tracking
from scripts.ingest.tracking import DocumentSummary

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def construct_reviews(monkeypatch: pytest.MonkeyPatch) -> None:
    """Construit les entrées d'historique sans initialiser Beanie."""
    monkeypatch.setattr(tracking, "DocumentReview", DocumentReview.model_construct)
    monkeypatch.setattr(backfill, "DocumentReview", DocumentReview.model_construct)


def source_document(**fields: object) -> SourceDocument:
    values: dict[str, object] = {
        "id": PydanticObjectId(),
        "source_url": "https://iris.example/doc.pdf",
        "title": "Ancien titre",
        "language": "fr",
        "document_hash": "hash-1",
        "status": ValidationStatus.VALIDATED,
        "validated_at": None,
        "validated_by": None,
        "validated_by_role": None,
        "reviewed_hash": None,
        "last_comment": None,
        "index_sync": IndexSync.OK,
        "chunk_count": 3,
    }
    values.update(fields)
    return SourceDocument.model_construct(**values)


def summary(document_hash: str) -> DocumentSummary:
    return DocumentSummary(
        source_url="https://iris.example/doc.pdf",
        title="Nouveau titre",
        language="fr",
        document_hash=document_hash,
        chunk_count=5,
    )


# ------------------------------------------------------------------ Ingestion


def test_unchanged_content_keeps_status_without_history() -> None:
    document = source_document()

    reset = tracking.refresh_document(document, summary("hash-1"), NOW)

    assert reset is None
    assert document.status == ValidationStatus.VALIDATED
    assert document.title == "Nouveau titre"
    assert document.chunk_count == 5
    assert document.ingested_at == NOW


@pytest.mark.parametrize(
    "status",
    [
        ValidationStatus.VALIDATED,
        ValidationStatus.REJECTED,
        ValidationStatus.CHANGES_REQUESTED,
    ],
)
def test_changed_content_resets_to_pending_with_history(status: ValidationStatus) -> None:
    decided_at = datetime(2026, 12, 3, tzinfo=UTC)
    document = source_document(
        status=status,
        validated_at=decided_at,
        validated_by="reviewer-1",
        validated_by_role=ReviewerRole.MEDICAL_REFERENT,
        reviewed_hash="hash-1",
    )

    reset = tracking.refresh_document(document, summary("hash-2"), NOW)

    assert document.status == ValidationStatus.PENDING
    assert document.document_hash == "hash-2"
    # La dernière décision reste lisible : reviewed_hash ne couvre plus le contenu
    assert document.validated_at == decided_at
    assert document.validated_by == "reviewer-1"
    assert document.reviewed_hash == "hash-1"
    assert reset is not None
    assert reset.action == ReviewAction.RESET_BY_INGESTION
    assert reset.document_id == document.id
    assert reset.from_status == status
    assert reset.to_status == ValidationStatus.PENDING
    assert reset.document_hash == "hash-2"
    assert reset.reviewer_id is None
    assert reset.created_at == NOW


def test_changed_content_of_pending_document_writes_no_history() -> None:
    document = source_document(status=ValidationStatus.PENDING)

    reset = tracking.refresh_document(document, summary("hash-2"), NOW)

    assert reset is None
    assert document.status == ValidationStatus.PENDING
    assert document.document_hash == "hash-2"


# ------------------------------------------------------------------ Reprise ADR-023


def test_backfill_attaches_validated_document_to_project_lead() -> None:
    document = source_document()

    review = backfill.backfill_document(document, NOW)

    # Le document reste servi par le RAG, marqué à relire par le référent
    assert document.status == ValidationStatus.VALIDATED
    assert document.validated_by_role == ReviewerRole.PROJECT_LEAD
    assert document.validated_by is None
    assert document.reviewed_hash == "hash-1"
    assert document.validated_at == backfill.ADR_023_DECISION_DATE
    assert document.last_comment is not None
    assert "référent" in document.last_comment
    assert review is not None
    assert review.action == ReviewAction.VALIDATED
    assert review.from_status is None
    assert review.to_status == ValidationStatus.VALIDATED
    assert review.reviewer_role == ReviewerRole.PROJECT_LEAD
    assert review.document_hash == "hash-1"
    assert review.created_at == NOW


def test_backfill_keeps_existing_decision_date() -> None:
    decided_at = datetime(2026, 12, 1, tzinfo=UTC)
    document = source_document(status=ValidationStatus.REJECTED, validated_at=decided_at)

    review = backfill.backfill_document(document, NOW)

    assert review is not None
    assert review.action == ReviewAction.REJECTED
    assert document.validated_at == decided_at


@pytest.mark.parametrize(
    "fields",
    [
        {"status": ValidationStatus.PENDING},
        {"status": ValidationStatus.CHANGES_REQUESTED},
        {"validated_by_role": ReviewerRole.MEDICAL_REFERENT},
    ],
)
def test_backfill_skips_documents_without_manual_status(fields: dict[str, object]) -> None:
    document = source_document(**fields)

    assert backfill.backfill_document(document, NOW) is None
    assert document.reviewed_hash is None


def test_backfill_is_idempotent() -> None:
    document = source_document()

    assert backfill.backfill_document(document, NOW) is not None
    assert backfill.backfill_document(document, NOW) is None
