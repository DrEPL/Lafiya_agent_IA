"""Schémas JSON de l'API de validation du corpus (ADR-027).

Le front Next.js (frontend/lib/schemas.ts) reprend ces schémas avec zod.
"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

from app.models.schemas import (
    IndexSync,
    ReviewAction,
    ReviewerRole,
    ValidationStatus,
)

MAX_COMMENT_LENGTH = 4000
MAX_CHUNK_REFS = 100

ChunkRef = Annotated[int, Field(ge=0)]


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=200)


class ReviewerOut(BaseModel):
    """Validateur connecté."""

    id: str
    username: str | None
    display_name: str
    role: ReviewerRole
    can_decide: bool


class DocumentSummaryOut(BaseModel):
    """Ligne de la liste des documents."""

    id: str
    title: str
    source_url: str
    kind: Literal["web", "pdf"]
    language: str
    status: ValidationStatus
    chunk_count: int
    ingested_at: datetime
    validated_at: datetime | None
    validated_by_name: str | None
    validated_by_role: ReviewerRole | None
    needs_referent_review: bool  # validé par le responsable du projet seulement
    content_changed: bool  # contenu modifié depuis la dernière décision
    index_sync: IndexSync


class DocumentListOut(BaseModel):
    counts: dict[str, int]  # par statut, avant le filtre de statut
    items: list[DocumentSummaryOut]


class ReviewEntryOut(BaseModel):
    """Entrée de l'historique d'un document."""

    id: str
    action: ReviewAction
    from_status: ValidationStatus | None
    to_status: ValidationStatus
    document_hash: str
    reviewer_name: str | None
    reviewer_role: ReviewerRole | None
    comment: str | None
    chunk_refs: list[int]
    created_at: datetime


class DocumentDetailOut(DocumentSummaryOut):
    """Fiche d'un document."""

    publication_date: datetime | None
    license: str | None
    document_hash: str
    reviewed_hash: str | None
    last_comment: str | None
    history: list[ReviewEntryOut]


class ChunkOut(BaseModel):
    chunk_index: int
    text: str
    token_count: int | None


class ChunkPageOut(BaseModel):
    total: int
    offset: int
    limit: int
    items: list[ChunkOut]


class DecisionIn(BaseModel):
    action: Literal["validated", "rejected", "changes_requested"]
    document_hash: str = Field(min_length=1, max_length=128)
    comment: str | None = Field(default=None, max_length=MAX_COMMENT_LENGTH)
    chunk_refs: list[ChunkRef] = Field(default_factory=list, max_length=MAX_CHUNK_REFS)


class CommentIn(BaseModel):
    comment: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_COMMENT_LENGTH)
    ]
    chunk_refs: list[ChunkRef] = Field(default_factory=list, max_length=MAX_CHUNK_REFS)
