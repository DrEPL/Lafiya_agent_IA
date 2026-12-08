"""Faux objets de la validation du corpus (ADR-027) : comptes, stockage, Qdrant.

Les modèles Beanie sont construits par model_construct, sans MongoDB.
"""

from datetime import UTC, datetime
from typing import Any

import httpx
from beanie import PydanticObjectId
from qdrant_client.http.exceptions import UnexpectedResponse
from qdrant_client.http.models import Record

from app.models.schemas import (
    DocumentReview,
    IndexSync,
    Reviewer,
    ReviewerRole,
    SourceDocument,
    ValidationStatus,
)
from app.services.review_auth import hash_password

INGESTED_AT = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)


def make_reviewer(
    username: str = "drtest",
    password: str | None = None,
    role: ReviewerRole = ReviewerRole.MEDICAL_REFERENT,
    name: str = "Référent test",
) -> Reviewer:
    """Compte de test ; l'empreinte n'est calculée que si un mot de passe est donné."""
    return Reviewer.model_construct(
        id=PydanticObjectId(),
        username=username,
        display_name=name,
        role=role,
        password_hash=hash_password(password) if password is not None else None,
        active=True,
        last_login_at=None,
    )


def make_document(**fields: Any) -> SourceDocument:
    values: dict[str, Any] = {
        "id": PydanticObjectId(),
        "source_url": "https://iris.who.int/handle/10665/1",
        "title": "Guide de test",
        "publication_date": None,
        "language": "fr",
        "document_hash": "hash-1",
        "license": None,
        "status": ValidationStatus.PENDING,
        "validated_at": None,
        "validated_by": None,
        "validated_by_role": None,
        "reviewed_hash": None,
        "last_comment": None,
        "index_sync": IndexSync.OK,
        "chunk_count": 3,
        "ingested_at": INGESTED_AT,
    }
    values.update(fields)
    return SourceDocument.model_construct(**values)


class FakeDirectory:
    """Comptes des validateurs en mémoire."""

    def __init__(self) -> None:
        self.reviewers: dict[str, Reviewer] = {}
        self.logins: list[str] = []

    def add(
        self,
        username: str,
        password: str | None,
        role: ReviewerRole = ReviewerRole.MEDICAL_REFERENT,
    ) -> Reviewer:
        reviewer = make_reviewer(username, password, role)
        self.reviewers[str(reviewer.id)] = reviewer
        return reviewer

    async def by_username(self, username: str) -> Reviewer | None:
        return next((r for r in self.reviewers.values() if r.username == username), None)

    async def by_id(self, reviewer_id: str) -> Reviewer | None:
        return self.reviewers.get(reviewer_id)

    async def record_login(self, reviewer: Reviewer) -> None:
        self.logins.append(str(reviewer.id))


class FakeReviewStore:
    """ReviewStore en mémoire ; l'historique est construit sans Beanie."""

    def __init__(self) -> None:
        self.documents: dict[str, SourceDocument] = {}
        self.reviews: list[DocumentReview] = []
        self.names: dict[str, str] = {}
        self.saves: list[tuple[str, IndexSync]] = []  # (document, index_sync enregistré)

    def add(self, document: SourceDocument) -> SourceDocument:
        self.documents[str(document.id)] = document
        return document

    async def list_documents(self) -> list[SourceDocument]:
        return list(self.documents.values())

    async def get_document(self, document_id: str) -> SourceDocument | None:
        return self.documents.get(document_id)

    async def history(self, document: SourceDocument) -> list[DocumentReview]:
        return sorted(
            (r for r in self.reviews if r.document_id == document.id), key=lambda r: r.created_at
        )

    async def reviewer_names(self, reviewer_ids: set[str]) -> dict[str, str]:
        return {i: self.names[i] for i in reviewer_ids if i in self.names}

    async def save_document(self, document: SourceDocument) -> None:
        self.saves.append((str(document.id), document.index_sync))

    async def add_review(self, review: DocumentReview) -> None:
        if review.id is None:
            review.id = PydanticObjectId()
        self.reviews.append(review)


class FakeReviewQdrant:
    """Sous-ensemble d'AsyncQdrantClient : scroll par document et set_payload."""

    def __init__(self, page_size: int = 2) -> None:
        self.chunks: dict[str, list[tuple[int, str]]] = {}
        self.payloads: list[tuple[str, dict[str, Any]]] = []
        self.fail_set_payload = False
        self.fail_scroll = False
        self.page_size = page_size

    async def set_payload(self, **kwargs: Any) -> None:
        if self.fail_set_payload:
            raise UnexpectedResponse(403, "Forbidden", b"", httpx.Headers())
        condition = kwargs["points"].filter.must[0]
        self.payloads.append((condition.match.value, kwargs["payload"]))

    async def scroll(self, **kwargs: Any) -> tuple[list[Record], int | None]:
        if self.fail_scroll:
            raise UnexpectedResponse(400, "Bad Request", b"", httpx.Headers())
        document_id = kwargs["scroll_filter"].must[0].match.value
        start = kwargs.get("offset") or 0
        # Ordre de stockage volontairement mélangé : le service doit trier
        stored = list(reversed(self.chunks.get(document_id, [])))
        page = stored[start : start + self.page_size]
        records = [
            Record(id=index, payload={"chunk_index": index, "text": text, "token_count": 10})
            for index, text in page
        ]
        following = start + self.page_size
        return records, following if following < len(stored) else None
