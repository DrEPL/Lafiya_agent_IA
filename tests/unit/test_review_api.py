"""Routes des documents de l'API de validation (ADR-027), sans MongoDB ni Qdrant."""

import httpx
import pytest

from app.api.review_deps import CSRF_COOKIE, CSRF_HEADER
from app.models.schemas import (
    DocumentReview,
    IndexSync,
    ReviewerRole,
    SourceDocument,
    ValidationStatus,
)
from app.services import retry, review
from tests.review_fakes import FakeDirectory, FakeReviewQdrant, FakeReviewStore, make_document

USERNAME = "drtest"
PASSWORD = "mot-de-passe-de-test"
BASE = "/api/review/documents"


@pytest.fixture(autouse=True)
def construct_reviews(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(review, "DocumentReview", DocumentReview.model_construct)

    async def instant(_seconds: float) -> None:
        return None

    monkeypatch.setattr(retry.asyncio, "sleep", instant)


@pytest.fixture
async def logged_in(
    review_client: httpx.AsyncClient, directory: FakeDirectory, review_store: FakeReviewStore
) -> httpx.AsyncClient:
    reviewer = directory.add(USERNAME, PASSWORD, role=ReviewerRole.MEDICAL_REFERENT)
    review_store.names[str(reviewer.id)] = reviewer.display_name
    response = await review_client.post(
        "/api/review/auth/login", json={"username": USERNAME, "password": PASSWORD}
    )
    assert response.status_code == 200
    return review_client


@pytest.fixture
def document(review_store: FakeReviewStore, review_qdrant: FakeReviewQdrant) -> SourceDocument:
    doc = review_store.add(make_document(title="Guide HEARTS"))
    review_qdrant.chunks[doc.source_url] = [(i, f"extrait {i}") for i in range(3)]
    return doc


def csrf(client: httpx.AsyncClient) -> dict[str, str]:
    return {CSRF_HEADER: client.cookies[CSRF_COOKIE]}


# ------------------------------------------------------------------ Session et CSRF


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", BASE),
        ("GET", f"{BASE}/x"),
        ("GET", f"{BASE}/x/chunks"),
        ("POST", f"{BASE}/x/decision"),
        ("POST", f"{BASE}/x/comments"),
        ("POST", f"{BASE}/x/resync"),
    ],
)
async def test_routes_require_a_session(
    review_client: httpx.AsyncClient, method: str, path: str
) -> None:
    response = await review_client.request(method, path, json={})

    assert response.status_code == 401


@pytest.mark.parametrize("action", ["decision", "comments", "resync"])
async def test_changes_require_csrf_token(
    logged_in: httpx.AsyncClient, document: SourceDocument, action: str
) -> None:
    body = {"action": "validated", "document_hash": "hash-1", "comment": "ok"}

    response = await logged_in.post(f"{BASE}/{document.id}/{action}", json=body)

    assert response.status_code == 403
    assert document.status == ValidationStatus.PENDING


# ------------------------------------------------------------------ Lecture


async def test_list_returns_documents_and_counts(
    logged_in: httpx.AsyncClient, review_store: FakeReviewStore
) -> None:
    review_store.add(make_document(title="A valider", status=ValidationStatus.PENDING))
    review_store.add(
        make_document(
            title="Validé",
            status=ValidationStatus.VALIDATED,
            validated_by_role=ReviewerRole.PROJECT_LEAD,
            reviewed_hash="ancien",
        )
    )

    response = await logged_in.get(BASE)

    assert response.status_code == 200
    data = response.json()
    assert data["counts"] == {
        "pending": 1,
        "validated": 1,
        "rejected": 0,
        "changes_requested": 0,
    }
    first, second = data["items"]
    assert first["title"] == "A valider"
    assert first["kind"] == "pdf"
    assert second["needs_referent_review"] is True
    assert second["content_changed"] is True
    assert second["validated_by_role"] == "project_lead"

    filtered = await logged_in.get(BASE, params={"status": "validated"})
    assert [i["title"] for i in filtered.json()["items"]] == ["Validé"]


async def test_unknown_status_filter_is_rejected(logged_in: httpx.AsyncClient) -> None:
    assert (await logged_in.get(BASE, params={"status": "approved"})).status_code == 422


async def test_detail_returns_metadata_and_history(
    logged_in: httpx.AsyncClient, document: SourceDocument
) -> None:
    response = await logged_in.get(f"{BASE}/{document.id}")

    assert response.status_code == 200
    data = response.json()
    assert data["id"] == str(document.id)
    assert data["document_hash"] == "hash-1"
    assert data["history"] == []


async def test_unknown_document_is_404(logged_in: httpx.AsyncClient) -> None:
    assert (await logged_in.get(f"{BASE}/inconnu")).status_code == 404


async def test_chunks_are_paginated_in_text_order(
    logged_in: httpx.AsyncClient, document: SourceDocument
) -> None:
    response = await logged_in.get(f"{BASE}/{document.id}/chunks", params={"offset": 1, "limit": 2})

    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 3
    assert data["offset"] == 1
    assert [c["chunk_index"] for c in data["items"]] == [1, 2]
    # Texte rendu tel quel, en JSON : le front l'affiche comme du texte
    assert data["items"][0]["text"] == "extrait 1"


async def test_chunk_page_size_is_bounded(
    logged_in: httpx.AsyncClient, document: SourceDocument
) -> None:
    response = await logged_in.get(f"{BASE}/{document.id}/chunks", params={"limit": 51})

    assert response.status_code == 422


async def test_chunks_unavailable_when_qdrant_fails(
    logged_in: httpx.AsyncClient, document: SourceDocument, review_qdrant: FakeReviewQdrant
) -> None:
    review_qdrant.fail_scroll = True

    response = await logged_in.get(f"{BASE}/{document.id}/chunks")

    assert response.status_code == 503


# ------------------------------------------------------------------ Décisions


async def test_decision_updates_document_and_qdrant(
    logged_in: httpx.AsyncClient, document: SourceDocument, review_qdrant: FakeReviewQdrant
) -> None:
    response = await logged_in.post(
        f"{BASE}/{document.id}/decision",
        json={"action": "rejected", "document_hash": "hash-1", "comment": "Hors sujet"},
        headers=csrf(logged_in),
    )

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "rejected"
    assert data["index_sync"] == "ok"
    assert data["validated_by_name"] == "Référent test"
    assert data["last_comment"] == "Hors sujet"
    [entry] = data["history"]
    assert entry["action"] == "rejected"
    assert entry["reviewer_name"] == "Référent test"
    assert review_qdrant.payloads == [(document.source_url, {"status": "rejected"})]


async def test_decision_on_changed_document_is_409(
    logged_in: httpx.AsyncClient, document: SourceDocument
) -> None:
    response = await logged_in.post(
        f"{BASE}/{document.id}/decision",
        json={"action": "validated", "document_hash": "hash-0"},
        headers=csrf(logged_in),
    )

    assert response.status_code == 409
    assert document.status == ValidationStatus.PENDING


async def test_rejection_without_comment_is_422(
    logged_in: httpx.AsyncClient, document: SourceDocument
) -> None:
    response = await logged_in.post(
        f"{BASE}/{document.id}/decision",
        json={"action": "rejected", "document_hash": "hash-1"},
        headers=csrf(logged_in),
    )

    assert response.status_code == 422
    assert "commentaire" in response.json()["detail"]


@pytest.mark.parametrize(
    "body",
    [
        {"action": "commented", "document_hash": "hash-1"},
        {"action": "validated"},
        {"action": "validated", "document_hash": "hash-1", "chunk_refs": [-1]},
    ],
)
async def test_malformed_decision_is_422(
    logged_in: httpx.AsyncClient, document: SourceDocument, body: dict
) -> None:
    response = await logged_in.post(
        f"{BASE}/{document.id}/decision", json=body, headers=csrf(logged_in)
    )

    assert response.status_code == 422


async def test_failed_sync_is_reported_then_resynced(
    logged_in: httpx.AsyncClient, document: SourceDocument, review_qdrant: FakeReviewQdrant
) -> None:
    review_qdrant.fail_set_payload = True
    decided = await logged_in.post(
        f"{BASE}/{document.id}/decision",
        json={"action": "validated", "document_hash": "hash-1"},
        headers=csrf(logged_in),
    )
    assert decided.json()["status"] == "validated"
    assert decided.json()["index_sync"] == IndexSync.FAILED

    review_qdrant.fail_set_payload = False
    resynced = await logged_in.post(f"{BASE}/{document.id}/resync", headers=csrf(logged_in))

    assert resynced.status_code == 200
    assert resynced.json()["index_sync"] == "ok"


# ------------------------------------------------------------------ Commentaires


async def test_comment_is_added_to_history(
    logged_in: httpx.AsyncClient, document: SourceDocument
) -> None:
    response = await logged_in.post(
        f"{BASE}/{document.id}/comments",
        json={"comment": "Extrait 2 à revoir", "chunk_refs": [2]},
        headers=csrf(logged_in),
    )

    assert response.status_code == 201
    data = response.json()
    assert data["status"] == "pending"
    assert data["history"][0]["action"] == "commented"
    assert data["history"][0]["chunk_refs"] == [2]


async def test_blank_comment_is_422(logged_in: httpx.AsyncClient, document: SourceDocument) -> None:
    response = await logged_in.post(
        f"{BASE}/{document.id}/comments", json={"comment": "   "}, headers=csrf(logged_in)
    )

    assert response.status_code == 422
