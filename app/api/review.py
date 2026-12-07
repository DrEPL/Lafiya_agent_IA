"""Routes de relecture et de validation des documents du corpus (ADR-027).

GET  /api/review/documents                     liste et compteurs par statut
GET  /api/review/documents/{doc_id}            fiche et historique
GET  /api/review/documents/{doc_id}/chunks     page d'extraits lus dans Qdrant
POST /api/review/documents/{doc_id}/decision   valider, rejeter, demander une correction
POST /api/review/documents/{doc_id}/comments   commenter sans changer le statut
POST /api/review/documents/{doc_id}/resync     recopier à nouveau le statut dans Qdrant

Toutes les routes exigent une session ; celles qui modifient quelque chose
exigent aussi le jeton anti-CSRF.
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.review_deps import CsrfReviewer, CurrentReviewer, QdrantDep, StoreDep
from app.api.review_schemas import (
    ChunkOut,
    ChunkPageOut,
    CommentIn,
    DecisionIn,
    DocumentDetailOut,
    DocumentListOut,
    DocumentSummaryOut,
    ReviewEntryOut,
)
from app.core.config import Settings, get_settings
from app.models.schemas import DocumentReview, ReviewAction, SourceDocument, ValidationStatus
from app.services import review
from app.services.retry import ExternalServiceError

router = APIRouter(prefix="/api/review/documents", tags=["validation"])

SettingsDep = Annotated[Settings, Depends(get_settings)]
MAX_CHUNK_PAGE = 50


def summary_out(document: SourceDocument, names: dict[str, str]) -> DocumentSummaryOut:
    return DocumentSummaryOut(
        id=str(document.id),
        title=document.title,
        source_url=document.source_url,
        kind="pdf" if review.document_kind(document.source_url) == "pdf" else "web",
        language=document.language,
        status=document.status,
        chunk_count=document.chunk_count,
        ingested_at=document.ingested_at,
        validated_at=document.validated_at,
        validated_by_name=names.get(document.validated_by) if document.validated_by else None,
        validated_by_role=document.validated_by_role,
        needs_referent_review=review.needs_referent_review(document),
        content_changed=review.content_changed(document),
        index_sync=document.index_sync,
    )


def entry_out(entry: DocumentReview, names: dict[str, str]) -> ReviewEntryOut:
    return ReviewEntryOut(
        id=str(entry.id),
        action=entry.action,
        from_status=entry.from_status,
        to_status=entry.to_status,
        document_hash=entry.document_hash,
        reviewer_name=names.get(entry.reviewer_id) if entry.reviewer_id else None,
        reviewer_role=entry.reviewer_role,
        comment=entry.comment,
        chunk_refs=list(entry.chunk_refs),
        created_at=entry.created_at,
    )


def detail_out(detail: review.DocumentDetail) -> DocumentDetailOut:
    document = detail.document
    return DocumentDetailOut(
        **summary_out(document, detail.names).model_dump(),
        publication_date=document.publication_date,
        license=document.license,
        document_hash=document.document_hash,
        reviewed_hash=document.reviewed_hash,
        last_comment=document.last_comment,
        history=[entry_out(entry, detail.names) for entry in detail.history],
    )


def _http_error(exc: review.ReviewError) -> HTTPException:
    return HTTPException(exc.status_code, exc.message)


@router.get("")
async def list_documents(
    _context: CurrentReviewer,
    store: StoreDep,
    status_filter: Annotated[ValidationStatus | None, Query(alias="status")] = None,
    language: Annotated[str | None, Query(max_length=8)] = None,
    kind: Literal["web", "pdf"] | None = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
) -> DocumentListOut:
    """Documents à relire d'abord, puis les autres ; compteurs par statut."""
    listing = await review.list_documents(
        store, status=status_filter, language=language, kind=kind, query=q
    )
    return DocumentListOut(
        counts=listing.counts,
        items=[summary_out(document, listing.names) for document in listing.documents],
    )


@router.get("/{doc_id}")
async def get_document(
    doc_id: str, _context: CurrentReviewer, store: StoreDep
) -> DocumentDetailOut:
    """Fiche d'un document et historique complet."""
    try:
        return detail_out(await review.document_detail(store, doc_id))
    except review.ReviewError as exc:
        raise _http_error(exc) from exc


@router.get("/{doc_id}/chunks")
async def get_chunks(
    doc_id: str,
    _context: CurrentReviewer,
    store: StoreDep,
    qdrant: QdrantDep,
    settings: SettingsDep,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=MAX_CHUNK_PAGE)] = 20,
) -> ChunkPageOut:
    """Extraits du document dans l'ordre du texte, quel que soit leur statut."""
    try:
        document = await review.get_document(store, doc_id)
        page = await review.read_chunks(qdrant, settings.QDRANT_COLLECTION, document, offset, limit)
    except review.ReviewError as exc:
        raise _http_error(exc) from exc
    except ExternalServiceError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Qdrant ne répond pas : les extraits ne peuvent pas être lus pour le moment.",
        ) from exc
    return ChunkPageOut(
        total=page.total,
        offset=offset,
        limit=limit,
        items=[
            ChunkOut(chunk_index=c.chunk_index, text=c.text, token_count=c.token_count)
            for c in page.items
        ],
    )


@router.post("/{doc_id}/decision")
async def post_decision(
    doc_id: str,
    body: DecisionIn,
    context: CsrfReviewer,
    store: StoreDep,
    qdrant: QdrantDep,
    settings: SettingsDep,
) -> DocumentDetailOut:
    """Valide, rejette ou demande une correction ; index_sync dit si Qdrant a suivi."""
    decision = review.Decision(
        action=ReviewAction(body.action),
        document_hash=body.document_hash,
        comment=body.comment,
        chunk_refs=body.chunk_refs,
    )
    try:
        await review.decide(
            store, qdrant, settings.QDRANT_COLLECTION, doc_id, context.reviewer, decision
        )
        return detail_out(await review.document_detail(store, doc_id))
    except review.ReviewError as exc:
        raise _http_error(exc) from exc


@router.post("/{doc_id}/comments", status_code=status.HTTP_201_CREATED)
async def post_comment(
    doc_id: str, body: CommentIn, context: CsrfReviewer, store: StoreDep
) -> DocumentDetailOut:
    """Ajoute un commentaire à l'historique, sans changer le statut."""
    try:
        await review.add_comment(store, doc_id, context.reviewer, body.comment, body.chunk_refs)
        return detail_out(await review.document_detail(store, doc_id))
    except review.ReviewError as exc:
        raise _http_error(exc) from exc


@router.post("/{doc_id}/resync")
async def post_resync(
    doc_id: str,
    _context: CsrfReviewer,
    store: StoreDep,
    qdrant: QdrantDep,
    settings: SettingsDep,
) -> DocumentDetailOut:
    """Recopie à nouveau le statut du document dans Qdrant."""
    try:
        await review.resync(store, qdrant, settings.QDRANT_COLLECTION, doc_id)
        return detail_out(await review.document_detail(store, doc_id))
    except review.ReviewError as exc:
        raise _http_error(exc) from exc
