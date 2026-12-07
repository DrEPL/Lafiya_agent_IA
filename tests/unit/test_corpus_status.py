"""Recopie des statuts de validation dans Qdrant (ADR-027), sans MongoDB ni Qdrant."""

from typing import Any, cast

import httpx
import pytest
from beanie import PydanticObjectId
from qdrant_client import AsyncQdrantClient
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse
from qdrant_client.http.models import FilterSelector

from app.models.schemas import IndexSync, LogSource, SourceDocument, ValidationStatus
from app.services import retry
from app.services.corpus_status import SyncReport, sync_document_status, sync_statuses
from app.services.qdrant import set_document_status
from app.services.retry import ExternalServiceError
from scripts.ingest import run_ingest

COLLECTION = "lafiya_test"


def http_error(status: int) -> UnexpectedResponse:
    return UnexpectedResponse(status, "error", b"", httpx.Headers())


class FakeQdrant:
    """Sous-ensemble asynchrone d'AsyncQdrantClient : set_payload."""

    def __init__(self, errors: list[Exception] | None = None) -> None:
        self.errors = list(errors or [])
        self.calls: list[dict[str, Any]] = []

    async def set_payload(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)
        if self.errors:
            raise self.errors.pop(0)


def as_client(fake: FakeQdrant) -> AsyncQdrantClient:
    return cast(AsyncQdrantClient, fake)


@pytest.fixture(autouse=True)
def no_retry_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    async def instant(_seconds: float) -> None:
        return None

    monkeypatch.setattr(retry.asyncio, "sleep", instant)


def source_document(url: str, status: ValidationStatus, sync: IndexSync) -> SourceDocument:
    return SourceDocument.model_construct(
        id=PydanticObjectId(),
        source_url=url,
        title="Titre",
        language="fr",
        document_hash="hash",
        status=status,
        index_sync=sync,
    )


def selected_document_id(call: dict[str, Any]) -> str:
    selector = call["points"]
    assert isinstance(selector, FilterSelector)
    condition = selector.filter.must[0]
    assert condition.key == "document_id"
    return condition.match.value


# ------------------------------------------------------------------ set_document_status


async def test_set_document_status_updates_payload_of_document_points() -> None:
    client = FakeQdrant()

    await set_document_status(
        as_client(client),
        COLLECTION,
        "https://iris.example/a.pdf",
        "rejected",
    )

    assert len(client.calls) == 1
    call = client.calls[0]
    assert call["collection_name"] == COLLECTION
    assert call["payload"] == {"status": "rejected"}
    assert call["wait"] is True
    assert selected_document_id(call) == "https://iris.example/a.pdf"


@pytest.mark.parametrize(
    "error",
    [http_error(503), http_error(429), ResponseHandlingException(TimeoutError())],
)
async def test_set_document_status_retries_transient_errors(error: Exception) -> None:
    client = FakeQdrant(errors=[error])

    await set_document_status(as_client(client), COLLECTION, "u", "validated")

    assert len(client.calls) == 2


async def test_set_document_status_does_not_retry_refused_request() -> None:
    client = FakeQdrant(errors=[http_error(400)])

    with pytest.raises(ExternalServiceError) as caught:
        await set_document_status(as_client(client), COLLECTION, "u", "validated")

    assert caught.value.status_code == 400
    assert len(client.calls) == 1


# ------------------------------------------------------------------ Réconciliation


async def test_sync_document_status_marks_success_and_failure() -> None:
    document = source_document("u", ValidationStatus.CHANGES_REQUESTED, IndexSync.PENDING)

    ok = await sync_document_status(as_client(FakeQdrant()), COLLECTION, document)
    assert ok == IndexSync.OK
    assert document.index_sync == IndexSync.OK

    failing = FakeQdrant(errors=[http_error(503)] * 3)
    failed = await sync_document_status(as_client(failing), COLLECTION, document)
    assert failed == IndexSync.FAILED
    assert document.index_sync == IndexSync.FAILED


async def test_sync_statuses_copies_each_status_and_reports_changes() -> None:
    documents = [
        source_document("a", ValidationStatus.VALIDATED, IndexSync.OK),
        source_document("b", ValidationStatus.REJECTED, IndexSync.FAILED),
        source_document("c", ValidationStatus.PENDING, IndexSync.PENDING),
    ]
    client = FakeQdrant()

    report = await sync_statuses(as_client(client), COLLECTION, documents)

    assert [(selected_document_id(c), c["payload"]["status"]) for c in client.calls] == [
        ("a", "validated"),
        ("b", "rejected"),
        ("c", "pending"),
    ]
    assert report.synced == 3
    assert report.failed == []
    assert [d.source_url for d in report.changed] == ["b", "c"]
    assert all(d.index_sync == IndexSync.OK for d in documents)


async def test_sync_statuses_is_idempotent() -> None:
    documents = [source_document("a", ValidationStatus.VALIDATED, IndexSync.FAILED)]

    first = await sync_statuses(as_client(FakeQdrant()), COLLECTION, documents)
    second = await sync_statuses(as_client(FakeQdrant()), COLLECTION, documents)

    assert len(first.changed) == 1
    assert second.changed == []
    assert second.synced == 1


async def test_sync_statuses_stops_at_first_failure() -> None:
    documents = [
        source_document("a", ValidationStatus.VALIDATED, IndexSync.OK),
        source_document("b", ValidationStatus.REJECTED, IndexSync.OK),
        source_document("c", ValidationStatus.PENDING, IndexSync.OK),
    ]
    client = FakeQdrant(errors=[http_error(403)])  # refus permanent dès le premier

    report = await sync_statuses(as_client(client), COLLECTION, documents)

    assert report.synced == 0
    assert report.failed == ["a"]
    assert report.skipped == 2
    assert len(client.calls) == 1
    assert documents[0].index_sync == IndexSync.FAILED
    # Documents non tentés : index_sync inchangé
    assert documents[1].index_sync == IndexSync.OK


# ------------------------------------------------------------------ Fin d'ingestion


def test_ingestion_reconciles_statuses_from_scraper(monkeypatch: pytest.MonkeyPatch) -> None:
    sources: list[LogSource] = []

    async def fake_reconcile(log_source: LogSource) -> SyncReport:
        sources.append(log_source)
        return SyncReport(synced=2)

    monkeypatch.setattr(run_ingest, "reconcile", fake_reconcile)

    run_ingest._reconcile_statuses()

    assert sources == [LogSource.SCRAPER]


def test_ingestion_survives_reconciliation_failure(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def failing_reconcile(_log_source: LogSource) -> SyncReport:
        raise ConnectionError("MongoDB injoignable")

    monkeypatch.setattr(run_ingest, "reconcile", failing_reconcile)

    run_ingest._reconcile_statuses()  # ne lève pas

    assert "Réconciliation des statuts impossible" in caplog.text
