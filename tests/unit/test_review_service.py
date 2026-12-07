"""Service de relecture et de validation (ADR-027), sans MongoDB ni Qdrant."""

from typing import cast

import pytest
from qdrant_client import AsyncQdrantClient

from app.core.logging import event_logger
from app.models.schemas import (
    DocumentReview,
    IndexSync,
    ReviewAction,
    ReviewerRole,
    ValidationStatus,
)
from app.services import retry, review
from app.services.review import Decision
from tests.review_fakes import FakeReviewQdrant, FakeReviewStore, make_document, make_reviewer

COLLECTION = "lafiya_test"


@pytest.fixture(autouse=True)
def construct_reviews(monkeypatch: pytest.MonkeyPatch) -> None:
    """Construit les entrées d'historique sans initialiser Beanie, sans délai de retry."""
    monkeypatch.setattr(review, "DocumentReview", DocumentReview.model_construct)

    async def instant(_seconds: float) -> None:
        return None

    monkeypatch.setattr(retry.asyncio, "sleep", instant)


def client(fake: FakeReviewQdrant) -> AsyncQdrantClient:
    return cast(AsyncQdrantClient, fake)


async def decide(
    store: FakeReviewStore,
    qdrant: FakeReviewQdrant,
    document_id: str,
    action: ReviewAction,
    *,
    document_hash: str = "hash-1",
    comment: str | None = None,
    chunk_refs: list[int] | None = None,
    role: ReviewerRole = ReviewerRole.MEDICAL_REFERENT,
):
    reviewer = make_reviewer(role=role)
    decision = Decision(
        action=action, document_hash=document_hash, comment=comment, chunk_refs=chunk_refs or []
    )
    return await review.decide(store, client(qdrant), COLLECTION, document_id, reviewer, decision)


# ------------------------------------------------------------------ Liste


def corpus(store: FakeReviewStore) -> None:
    store.add(
        make_document(
            title="Validé référent",
            status=ValidationStatus.VALIDATED,
            validated_by_role=ReviewerRole.MEDICAL_REFERENT,
        )
    )
    store.add(
        make_document(
            title="Rejeté",
            status=ValidationStatus.REJECTED,
            source_url="https://www.who.int/fr/news-room/fact-sheets/x",
        )
    )
    store.add(
        make_document(
            title="Validé responsable",
            status=ValidationStatus.VALIDATED,
            validated_by_role=ReviewerRole.PROJECT_LEAD,
            language="en",
        )
    )
    store.add(make_document(title="Correction", status=ValidationStatus.CHANGES_REQUESTED))
    store.add(make_document(title="En attente", status=ValidationStatus.PENDING))


async def test_list_puts_documents_awaiting_review_first() -> None:
    store = FakeReviewStore()
    corpus(store)

    listing = await review.list_documents(store)

    assert [d.title for d in listing.documents] == [
        "En attente",
        "Correction",
        "Validé responsable",
        "Validé référent",
        "Rejeté",
    ]
    assert listing.counts == {
        "pending": 1,
        "validated": 2,
        "rejected": 1,
        "changes_requested": 1,
    }


async def test_status_filter_keeps_counts_of_all_statuses() -> None:
    store = FakeReviewStore()
    corpus(store)

    listing = await review.list_documents(store, status=ValidationStatus.VALIDATED)

    assert [d.title for d in listing.documents] == ["Validé responsable", "Validé référent"]
    assert listing.counts["pending"] == 1


async def test_language_kind_and_title_filters() -> None:
    store = FakeReviewStore()
    corpus(store)

    english = await review.list_documents(store, language="en")
    web = await review.list_documents(store, kind="web")
    search = await review.list_documents(store, query="  ATTENTE ")

    assert [d.title for d in english.documents] == ["Validé responsable"]
    assert english.counts["pending"] == 0
    assert [d.title for d in web.documents] == ["Rejeté"]
    assert [d.title for d in search.documents] == ["En attente"]


async def test_list_returns_names_of_deciding_reviewers() -> None:
    store = FakeReviewStore()
    store.add(make_document(status=ValidationStatus.VALIDATED, validated_by="r1"))
    store.names = {"r1": "Dr A", "r2": "Dr B"}

    listing = await review.list_documents(store)

    assert listing.names == {"r1": "Dr A"}


@pytest.mark.parametrize(
    ("url", "kind"),
    [
        ("https://iris.who.int/handle/10665/260422", "pdf"),
        ("https://example.org/guide.PDF", "pdf"),
        ("data/pdf/OMS_Guide.pdf", "pdf"),
        ("https://www.who.int/fr/news-room/fact-sheets/detail/diabetes", "web"),
    ],
)
def test_document_kind(url: str, kind: str) -> None:
    assert review.document_kind(url) == kind


def test_content_changed_compares_reviewed_hash() -> None:
    assert not review.content_changed(make_document(reviewed_hash=None))
    assert not review.content_changed(make_document(reviewed_hash="hash-1"))
    assert review.content_changed(make_document(reviewed_hash="hash-0"))


# ------------------------------------------------------------------ Extraits


async def test_read_chunks_returns_ordered_page_and_total() -> None:
    qdrant = FakeReviewQdrant(page_size=2)
    document = make_document()
    qdrant.chunks[document.source_url] = [(i, f"extrait {i}") for i in range(5)]

    page = await review.read_chunks(client(qdrant), COLLECTION, document, offset=1, limit=3)

    assert page.total == 5
    assert [c.chunk_index for c in page.items] == [1, 2, 3]
    assert page.items[0].text == "extrait 1"


# ------------------------------------------------------------------ Décisions


async def test_validation_is_recorded_historized_and_copied_to_qdrant() -> None:
    store, qdrant = FakeReviewStore(), FakeReviewQdrant()
    document = store.add(make_document())

    result = await decide(
        store,
        qdrant,
        str(document.id),
        ReviewAction.VALIDATED,
        comment="  Conforme  ",
        chunk_refs=[3, 1, 3],
    )

    assert result.status == ValidationStatus.VALIDATED
    assert result.validated_by_role == ReviewerRole.MEDICAL_REFERENT
    assert result.validated_by is not None
    assert result.validated_at is not None
    assert result.reviewed_hash == "hash-1"
    assert result.last_comment == "Conforme"
    assert result.index_sync == IndexSync.OK
    # Enregistré avant la recopie (pending), puis avec son résultat
    assert [sync for _, sync in store.saves] == [IndexSync.PENDING, IndexSync.OK]
    assert qdrant.payloads == [(document.source_url, {"status": "validated"})]
    [entry] = store.reviews
    assert entry.action == ReviewAction.VALIDATED
    assert entry.from_status == ValidationStatus.PENDING
    assert entry.to_status == ValidationStatus.VALIDATED
    assert entry.reviewer_id == result.validated_by
    assert entry.chunk_refs == [1, 3]
    assert entry.document_hash == "hash-1"
    events = [e for e in event_logger.pending if e["event"] == "document_status_changed"]
    assert events[-1]["detail"]["to_status"] == "validated"


async def test_changes_requested_withdraws_validated_document() -> None:
    store, qdrant = FakeReviewStore(), FakeReviewQdrant()
    document = store.add(make_document(status=ValidationStatus.VALIDATED))

    result = await decide(
        store,
        qdrant,
        str(document.id),
        ReviewAction.CHANGES_REQUESTED,
        comment="Chiffres à vérifier",
    )

    assert result.status == ValidationStatus.CHANGES_REQUESTED
    assert qdrant.payloads == [(document.source_url, {"status": "changes_requested"})]


async def test_referent_validation_clears_review_flag() -> None:
    store, qdrant = FakeReviewStore(), FakeReviewQdrant()
    document = store.add(
        make_document(
            status=ValidationStatus.VALIDATED, validated_by_role=ReviewerRole.PROJECT_LEAD
        )
    )
    assert review.needs_referent_review(document)

    result = await decide(store, qdrant, str(document.id), ReviewAction.VALIDATED)

    assert not review.needs_referent_review(result)


async def test_project_lead_validation_stays_flagged() -> None:
    store, qdrant = FakeReviewStore(), FakeReviewQdrant()
    document = store.add(make_document())

    result = await decide(
        store, qdrant, str(document.id), ReviewAction.VALIDATED, role=ReviewerRole.PROJECT_LEAD
    )

    assert result.status == ValidationStatus.VALIDATED
    assert review.needs_referent_review(result)


@pytest.mark.parametrize("action", [ReviewAction.REJECTED, ReviewAction.CHANGES_REQUESTED])
@pytest.mark.parametrize("comment", [None, "   "])
async def test_rejection_and_correction_require_comment(
    action: ReviewAction, comment: str | None
) -> None:
    store, qdrant = FakeReviewStore(), FakeReviewQdrant()
    document = store.add(make_document())

    with pytest.raises(review.CommentRequired):
        await decide(store, qdrant, str(document.id), action, comment=comment)

    assert document.status == ValidationStatus.PENDING
    assert store.saves == [] and store.reviews == [] and qdrant.payloads == []


async def test_changed_content_is_refused() -> None:
    store, qdrant = FakeReviewStore(), FakeReviewQdrant()
    document = store.add(make_document(document_hash="hash-2"))

    with pytest.raises(review.HashMismatch):
        await decide(store, qdrant, str(document.id), ReviewAction.VALIDATED)

    assert store.saves == [] and qdrant.payloads == []


async def test_unknown_document_is_refused() -> None:
    with pytest.raises(review.DocumentNotFound):
        await decide(FakeReviewStore(), FakeReviewQdrant(), "inconnu", ReviewAction.VALIDATED)


async def test_comment_action_is_not_a_decision() -> None:
    store, qdrant = FakeReviewStore(), FakeReviewQdrant()
    document = store.add(make_document())

    with pytest.raises(review.DecisionNotAllowed):
        await decide(store, qdrant, str(document.id), ReviewAction.COMMENTED, comment="x")


async def test_qdrant_failure_keeps_decision_then_resync_recovers() -> None:
    store, qdrant = FakeReviewStore(), FakeReviewQdrant()
    document = store.add(make_document(status=ValidationStatus.VALIDATED))
    qdrant.fail_set_payload = True

    result = await decide(
        store, qdrant, str(document.id), ReviewAction.REJECTED, comment="Hors sujet"
    )

    assert result.status == ValidationStatus.REJECTED
    assert result.index_sync == IndexSync.FAILED
    assert len(store.reviews) == 1

    qdrant.fail_set_payload = False
    resynced = await review.resync(store, client(qdrant), COLLECTION, str(document.id))

    assert resynced.index_sync == IndexSync.OK
    assert qdrant.payloads == [(document.source_url, {"status": "rejected"})]


# ------------------------------------------------------------------ Commentaires et fiche


async def test_comment_is_historized_without_changing_status() -> None:
    store, qdrant = FakeReviewStore(), FakeReviewQdrant()
    document = store.add(make_document(status=ValidationStatus.VALIDATED))
    reviewer = make_reviewer()

    entry = await review.add_comment(store, str(document.id), reviewer, " Voir p. 4 ", [2])

    assert entry.action == ReviewAction.COMMENTED
    assert entry.from_status == entry.to_status == ValidationStatus.VALIDATED
    assert entry.comment == "Voir p. 4"
    assert entry.chunk_refs == [2]
    assert document.status == ValidationStatus.VALIDATED
    assert store.saves == [] and qdrant.payloads == []


async def test_empty_comment_is_refused() -> None:
    store = FakeReviewStore()
    document = store.add(make_document())

    with pytest.raises(review.CommentRequired):
        await review.add_comment(store, str(document.id), make_reviewer(), "  ", [])


async def test_detail_returns_history_in_order_with_names() -> None:
    store, qdrant = FakeReviewStore(), FakeReviewQdrant()
    document = store.add(make_document())
    reviewer = make_reviewer()
    store.names = {str(reviewer.id): "Dr A"}
    await review.add_comment(store, str(document.id), reviewer, "Premier", [])
    await review.decide(
        store,
        client(qdrant),
        COLLECTION,
        str(document.id),
        reviewer,
        Decision(action=ReviewAction.VALIDATED, document_hash="hash-1"),
    )

    detail = await review.document_detail(store, str(document.id))

    assert [e.action for e in detail.history] == [ReviewAction.COMMENTED, ReviewAction.VALIDATED]
    assert detail.names == {str(reviewer.id): "Dr A"}
