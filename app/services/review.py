"""Relecture et validation des documents du corpus (ADR-027).

MongoDB fait foi : une décision est écrite dans source_documents et dans
l'historique document_reviews, puis recopiée aussitôt dans Qdrant. Si Qdrant
ne répond pas, la décision reste enregistrée avec index_sync = "failed" et se
recopie par resync() ou par la réconciliation (scripts/sync_statuses.py).

Le stockage passe par ReviewStore, que les tests remplacent par une version
en mémoire. Aucun texte de document n'est journalisé.
"""

from dataclasses import dataclass, field
from typing import Protocol

from beanie import PydanticObjectId
from bson.errors import InvalidId
from qdrant_client import AsyncQdrantClient

from app.core.logging import event_logger
from app.models.schemas import (
    DocumentReview,
    IndexSync,
    LogLevel,
    ReviewAction,
    Reviewer,
    ReviewerRole,
    SourceDocument,
    ValidationStatus,
    utcnow,
)
from app.services.corpus_status import sync_document_status
from app.services.qdrant import DocumentChunk, fetch_document_chunks
from app.services.review_auth import DECIDING_ROLES

DECISION_ACTIONS = frozenset(
    {ReviewAction.VALIDATED, ReviewAction.REJECTED, ReviewAction.CHANGES_REQUESTED}
)
# Un rejet ou une demande de correction doit dire pourquoi
COMMENT_REQUIRED = frozenset({ReviewAction.REJECTED, ReviewAction.CHANGES_REQUESTED})

# Ordre de la liste : ce qui attend une décision d'abord
_PRIORITY = {
    ValidationStatus.PENDING: 0,
    ValidationStatus.CHANGES_REQUESTED: 1,
    ValidationStatus.VALIDATED: 3,
    ValidationStatus.REJECTED: 4,
}


class ReviewError(Exception):
    """Refus métier, rendu par l'API avec son code HTTP."""

    status_code = 400

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class DocumentNotFound(ReviewError):
    status_code = 404


class DecisionNotAllowed(ReviewError):
    status_code = 403


class HashMismatch(ReviewError):
    status_code = 409


class CommentRequired(ReviewError):
    status_code = 422


class ReviewStore(Protocol):
    """Stockage des documents, de l'historique et des noms des validateurs."""

    async def list_documents(self) -> list[SourceDocument]: ...

    async def get_document(self, document_id: str) -> SourceDocument | None: ...

    async def history(self, document: SourceDocument) -> list[DocumentReview]: ...

    async def reviewer_names(self, reviewer_ids: set[str]) -> dict[str, str]: ...

    async def save_document(self, document: SourceDocument) -> None: ...

    async def add_review(self, review: DocumentReview) -> None: ...


class MongoReviewStore:
    """ReviewStore sur MongoDB (Beanie)."""

    async def list_documents(self) -> list[SourceDocument]:
        return await SourceDocument.find_all().to_list()

    async def get_document(self, document_id: str) -> SourceDocument | None:
        try:
            return await SourceDocument.get(PydanticObjectId(document_id))
        except InvalidId:
            return None

    async def history(self, document: SourceDocument) -> list[DocumentReview]:
        return (
            await DocumentReview.find(DocumentReview.document_id == document.id)
            .sort("created_at")
            .to_list()
        )

    async def reviewer_names(self, reviewer_ids: set[str]) -> dict[str, str]:
        ids = []
        for reviewer_id in reviewer_ids:
            try:
                ids.append(PydanticObjectId(reviewer_id))
            except InvalidId:
                continue
        if not ids:
            return {}
        reviewers = await Reviewer.find({"_id": {"$in": ids}}).to_list()
        return {str(r.id): r.display_name for r in reviewers}

    async def save_document(self, document: SourceDocument) -> None:
        await document.save()

    async def add_review(self, review: DocumentReview) -> None:
        await review.insert()


# ------------------------------------------------------------------ Lecture


def document_kind(source_url: str) -> str:
    """« pdf » pour un guide IRIS ou un fichier PDF, « web » pour une fiche."""
    url = source_url.lower()
    if "iris.who.int/handle/" in url or url.endswith(".pdf") or url.startswith("data/pdf/"):
        return "pdf"
    return "web"


def needs_referent_review(document: SourceDocument) -> bool:
    """Validé par le responsable du projet, pas encore par le référent médical."""
    return (
        document.status == ValidationStatus.VALIDATED
        and document.validated_by_role != ReviewerRole.MEDICAL_REFERENT
    )


def content_changed(document: SourceDocument) -> bool:
    """Le contenu a changé depuis la dernière décision humaine."""
    return document.reviewed_hash is not None and document.reviewed_hash != document.document_hash


def review_priority(document: SourceDocument) -> tuple[int, str]:
    rank = _PRIORITY.get(document.status, 5)
    if needs_referent_review(document):
        rank = 2
    return rank, document.title.lower()


@dataclass
class DocumentListing:
    documents: list[SourceDocument]
    counts: dict[str, int]  # par statut, avant le filtre de statut
    names: dict[str, str]  # identifiant du validateur -> nom affiché


async def list_documents(
    store: ReviewStore,
    *,
    status: ValidationStatus | None = None,
    language: str | None = None,
    kind: str | None = None,
    query: str | None = None,
) -> DocumentListing:
    """Documents filtrés, triés par priorité de relecture, avec les compteurs."""
    documents = await store.list_documents()
    if language:
        documents = [d for d in documents if d.language == language]
    if kind:
        documents = [d for d in documents if document_kind(d.source_url) == kind]
    if query and query.strip():
        needle = query.strip().lower()
        documents = [d for d in documents if needle in d.title.lower()]
    counts = {s.value: 0 for s in ValidationStatus}
    for document in documents:
        counts[document.status.value] += 1
    if status is not None:
        documents = [d for d in documents if d.status == status]
    documents.sort(key=review_priority)
    names = await store.reviewer_names({d.validated_by for d in documents if d.validated_by})
    return DocumentListing(documents=documents, counts=counts, names=names)


@dataclass
class DocumentDetail:
    document: SourceDocument
    history: list[DocumentReview]
    names: dict[str, str]


async def get_document(store: ReviewStore, document_id: str) -> SourceDocument:
    document = await store.get_document(document_id)
    if document is None:
        raise DocumentNotFound("Document introuvable.")
    return document


async def document_detail(store: ReviewStore, document_id: str) -> DocumentDetail:
    """Document, historique complet et noms des validateurs cités."""
    document = await get_document(store, document_id)
    history = await store.history(document)
    ids = {r.reviewer_id for r in history if r.reviewer_id}
    if document.validated_by:
        ids.add(document.validated_by)
    return DocumentDetail(document=document, history=history, names=await store.reviewer_names(ids))


@dataclass
class ChunkPage:
    total: int
    items: list[DocumentChunk] = field(default_factory=list)


async def read_chunks(
    client: AsyncQdrantClient, collection: str, document: SourceDocument, offset: int, limit: int
) -> ChunkPage:
    """Une page d'extraits du document, dans l'ordre du texte.

    Raises:
        ExternalServiceError: Qdrant indisponible.
    """
    chunks = await fetch_document_chunks(client, collection, document.source_url)
    return ChunkPage(total=len(chunks), items=chunks[offset : offset + limit])


# ------------------------------------------------------------------ Décisions


@dataclass(frozen=True)
class Decision:
    action: ReviewAction
    document_hash: str  # hash du contenu lu par le validateur
    comment: str | None = None
    chunk_refs: list[int] = field(default_factory=list)


def _clean_comment(comment: str | None) -> str | None:
    if comment is None:
        return None
    return comment.strip() or None


def _clean_refs(chunk_refs: list[int]) -> list[int]:
    return sorted(set(chunk_refs))


async def decide(
    store: ReviewStore,
    client: AsyncQdrantClient,
    collection: str,
    document_id: str,
    reviewer: Reviewer,
    decision: Decision,
) -> SourceDocument:
    """Enregistre une décision, l'historise et la recopie dans Qdrant.

    Une même décision peut être reprise (par exemple le référent qui valide un
    document validé par le responsable du projet). Un échec de Qdrant n'annule
    pas la décision : index_sync passe à « failed ».

    Raises:
        DocumentNotFound, DecisionNotAllowed, HashMismatch, CommentRequired.
    """
    if reviewer.role not in DECIDING_ROLES:
        raise DecisionNotAllowed("Ce compte ne peut pas décider.")
    if decision.action not in DECISION_ACTIONS:
        raise DecisionNotAllowed("Action inconnue.")
    comment = _clean_comment(decision.comment)
    if decision.action in COMMENT_REQUIRED and comment is None:
        raise CommentRequired("Un commentaire est obligatoire pour un rejet ou une correction.")
    document = await get_document(store, document_id)
    if decision.document_hash != document.document_hash:
        raise HashMismatch("Le document a changé pendant la lecture : rechargez-le.")

    now = utcnow()
    from_status = document.status
    to_status = ValidationStatus(decision.action.value)
    reviewer_id = str(reviewer.id)
    document.status = to_status
    document.validated_at = now
    document.validated_by = reviewer_id
    document.validated_by_role = reviewer.role
    document.reviewed_hash = document.document_hash
    document.last_comment = comment
    document.index_sync = IndexSync.PENDING
    await store.save_document(document)
    await store.add_review(
        DocumentReview(
            document_id=document.id,
            source_url=document.source_url,
            action=decision.action,
            from_status=from_status,
            to_status=to_status,
            document_hash=document.document_hash,
            reviewer_id=reviewer_id,
            reviewer_role=reviewer.role,
            comment=comment,
            chunk_refs=_clean_refs(decision.chunk_refs),
            created_at=now,
        )
    )

    sync = await sync_document_status(client, collection, document)
    await store.save_document(document)
    event_logger.emit(
        "document_status_changed",
        level=LogLevel.INFO if sync == IndexSync.OK else LogLevel.WARNING,
        detail={
            "document_id": str(document.id),
            "from_status": from_status.value,
            "to_status": to_status.value,
            "reviewer_id": reviewer_id,
            "reviewer_role": reviewer.role.value,
            "index_sync": sync.value,
        },
    )
    return document


async def add_comment(
    store: ReviewStore,
    document_id: str,
    reviewer: Reviewer,
    comment: str,
    chunk_refs: list[int],
) -> DocumentReview:
    """Ajoute un commentaire à l'historique, sans changer le statut.

    Raises:
        DocumentNotFound, CommentRequired.
    """
    text = _clean_comment(comment)
    if text is None:
        raise CommentRequired("Le commentaire est vide.")
    document = await get_document(store, document_id)
    review = DocumentReview(
        document_id=document.id,
        source_url=document.source_url,
        action=ReviewAction.COMMENTED,
        from_status=document.status,
        to_status=document.status,
        document_hash=document.document_hash,
        reviewer_id=str(reviewer.id),
        reviewer_role=reviewer.role,
        comment=text,
        chunk_refs=_clean_refs(chunk_refs),
        created_at=utcnow(),
    )
    await store.add_review(review)
    event_logger.emit(
        "document_commented",
        detail={"document_id": str(document.id), "reviewer_id": str(reviewer.id)},
    )
    return review


async def resync(
    store: ReviewStore, client: AsyncQdrantClient, collection: str, document_id: str
) -> SourceDocument:
    """Recopie à nouveau le statut du document dans Qdrant.

    Raises:
        DocumentNotFound.
    """
    document = await get_document(store, document_id)
    await sync_document_status(client, collection, document)
    await store.save_document(document)
    return document
