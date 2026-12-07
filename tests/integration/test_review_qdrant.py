"""Une décision de validation change la recherche du RAG (ADR-027), contre le Qdrant local.

Travaille dans une collection temporaire, supprimée à la fin : la collection
du corpus n'est pas touchée. Ignoré si Qdrant n'est pas joignable.
"""

import uuid
from collections.abc import AsyncIterator

import pytest
from qdrant_client import AsyncQdrantClient
from qdrant_client.http.models import Distance, PayloadSchemaType, PointStruct, VectorParams

from app.models.schemas import DocumentReview, ReviewAction, ValidationStatus
from app.services import review
from app.services.qdrant import CorpusSearch
from tests.review_fakes import FakeReviewStore, make_document, make_reviewer

QDRANT_TEST_URL = "http://localhost:6333"
VECTOR = [1.0, 0.0, 0.0, 0.0]


@pytest.fixture
async def collection() -> AsyncIterator[tuple[AsyncQdrantClient, str]]:
    client = AsyncQdrantClient(url=QDRANT_TEST_URL, timeout=10)
    try:
        await client.get_collections()
    except Exception:
        await client.close()
        pytest.skip("Qdrant local injoignable (docker compose up -d qdrant)")
    name = f"lafiya_test_review_{uuid.uuid4().hex}"
    await client.create_collection(
        name, vectors_config=VectorParams(size=4, distance=Distance.COSINE)
    )
    for field_name in ("status", "language", "document_id"):
        await client.create_payload_index(name, field_name, PayloadSchemaType.KEYWORD)
    yield client, name
    await client.delete_collection(name)
    await client.close()


@pytest.fixture(autouse=True)
def construct_reviews(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(review, "DocumentReview", DocumentReview.model_construct)


async def test_decisions_add_and_remove_document_from_search(
    collection: tuple[AsyncQdrantClient, str],
) -> None:
    client, name = collection
    store = FakeReviewStore()
    document = store.add(make_document())
    await client.upsert(
        name,
        points=[
            PointStruct(
                id=str(uuid.uuid4()),
                vector=VECTOR,
                payload={
                    "document_id": document.source_url,
                    "source_url": document.source_url,
                    "status": "pending",
                    "language": "fr",
                    "text": f"extrait {index}",
                    "chunk_index": index,
                },
            )
            for index in range(2)
        ],
        wait=True,
    )
    search = CorpusSearch(client, name, ["fr"])
    reviewer = make_reviewer()

    assert await search.search(VECTOR, limit=5) == []

    await review.decide(
        store,
        client,
        name,
        str(document.id),
        reviewer,
        review.Decision(action=ReviewAction.VALIDATED, document_hash="hash-1"),
    )
    assert len(await search.search(VECTOR, limit=5)) == 2

    await review.decide(
        store,
        client,
        name,
        str(document.id),
        reviewer,
        review.Decision(
            action=ReviewAction.CHANGES_REQUESTED, document_hash="hash-1", comment="À revoir"
        ),
    )
    assert await search.search(VECTOR, limit=5) == []
    assert document.status == ValidationStatus.CHANGES_REQUESTED

    # Les extraits restent lisibles par le validateur, quel que soit le statut
    page = await review.read_chunks(client, name, document, offset=0, limit=20)
    assert [chunk.chunk_index for chunk in page.items] == [0, 1]
