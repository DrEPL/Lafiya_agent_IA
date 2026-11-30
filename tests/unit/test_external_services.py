"""Retries, envoi WhatsApp et embedding des questions, avec transport HTTP simulé (§5.5)."""

import json

import httpx
import pytest

from app.core.config import Settings
from app.services import retry
from app.services.embeddings import QueryEmbedder
from app.services.retry import ExternalServiceError, call_with_retries
from app.services.whatsapp import WhatsAppSender

NUMBER = "221770000003"


@pytest.fixture(autouse=True)
def no_wait(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Remplace les attentes entre tentatives et enregistre leur durée."""
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr(retry.asyncio, "sleep", fake_sleep)
    return delays


def client(*responses: httpx.Response | Exception) -> tuple[httpx.AsyncClient, list[dict]]:
    """Client HTTP qui renvoie les réponses données, dans l'ordre."""
    requests: list[dict] = []
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(
            {
                "url": str(request.url),
                "auth": request.headers.get("Authorization"),
                "body": json.loads(request.content),
            }
        )
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    return httpx.AsyncClient(transport=httpx.MockTransport(handler)), requests


def sent_ok(wamid: str = "wamid.OUT") -> httpx.Response:
    return httpx.Response(200, json={"messages": [{"id": wamid}]})


@pytest.fixture
def wa_settings(settings: Settings) -> Settings:
    settings.WHATSAPP_ACCESS_TOKEN = "token-test"
    settings.WHATSAPP_PHONE_NUMBER_ID = "123456"
    return settings


# ------------------------------------------------------------------ Retries


async def test_transient_errors_are_retried_with_exponential_delay(no_wait: list[float]) -> None:
    calls = 0

    async def flaky() -> str:
        nonlocal calls
        calls += 1
        if calls < 3:
            raise ExternalServiceError("svc", "HTTP 503", transient=True)
        return "ok"

    assert await call_with_retries(flaky) == "ok"
    assert calls == 3
    assert no_wait == [1.0, 2.0]


async def test_three_attempts_at_most() -> None:
    calls = 0

    async def down() -> None:
        nonlocal calls
        calls += 1
        raise ExternalServiceError("svc", "HTTP 500", transient=True)

    with pytest.raises(ExternalServiceError):
        await call_with_retries(down)
    assert calls == 3


async def test_permanent_errors_are_not_retried() -> None:
    calls = 0

    async def refused() -> None:
        nonlocal calls
        calls += 1
        raise ExternalServiceError("svc", "HTTP 401", transient=False)

    with pytest.raises(ExternalServiceError):
        await call_with_retries(refused)
    assert calls == 1


# ------------------------------------------------------------------ Envoi WhatsApp


async def test_send_text_posts_to_graph_api(wa_settings: Settings) -> None:
    http, requests = client(sent_ok("wamid.SENT"))
    sent_id = await WhatsAppSender(wa_settings, http).send_text(NUMBER, "Bonjour")

    assert sent_id == "wamid.SENT"
    assert requests[0]["url"] == "https://graph.facebook.com/v27.0/123456/messages"
    assert requests[0]["auth"] == "Bearer token-test"
    assert requests[0]["body"]["to"] == NUMBER
    assert requests[0]["body"]["text"] == {"preview_url": False, "body": "Bonjour"}


async def test_send_retries_server_errors(wa_settings: Settings) -> None:
    http, requests = client(httpx.Response(503), httpx.Response(429), sent_ok())
    assert await WhatsAppSender(wa_settings, http).send_text(NUMBER, "x") == "wamid.OUT"
    assert len(requests) == 3


async def test_send_does_not_retry_meta_refusal(wa_settings: Settings) -> None:
    error = {"error": {"message": f"numéro {NUMBER} invalide", "code": 131026}}
    http, requests = client(httpx.Response(400, json=error))
    with pytest.raises(ExternalServiceError) as caught:
        await WhatsAppSender(wa_settings, http).send_text(NUMBER, "x")
    assert len(requests) == 1
    assert caught.value.status_code == 400 and caught.value.error_code == 131026
    assert NUMBER not in str(caught.value)


async def test_send_does_not_retry_read_timeout(wa_settings: Settings) -> None:
    # Meta a pu accepter le message : le renvoyer donnerait deux réponses
    http, requests = client(httpx.ReadTimeout("lent"))
    with pytest.raises(ExternalServiceError):
        await WhatsAppSender(wa_settings, http).send_text(NUMBER, "x")
    assert len(requests) == 1


async def test_send_retries_connection_errors(wa_settings: Settings) -> None:
    http, requests = client(httpx.ConnectError("refus"), sent_ok())
    assert await WhatsAppSender(wa_settings, http).send_text(NUMBER, "x") == "wamid.OUT"
    assert len(requests) == 2


async def test_send_without_credentials_fails_fast(settings: Settings) -> None:
    http, requests = client()
    with pytest.raises(ExternalServiceError) as caught:
        await WhatsAppSender(settings, http).send_text(NUMBER, "x")
    assert caught.value.transient is False and requests == []


# ------------------------------------------------------------------ Embedding


async def test_voyage_query_embedding(settings: Settings) -> None:
    settings.EMBEDDING_PROVIDER = "voyage"
    settings.VOYAGE_API_KEY = "voyage-test"
    http, requests = client(
        httpx.Response(429, headers={"Retry-After": "3"}),
        httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.5, 0.25]}]}),
    )
    vector = await QueryEmbedder(settings, http).embed_query("Signes du diabète ?")

    assert vector == [0.5, 0.25]
    assert requests[1]["body"]["input_type"] == "query"
    assert requests[1]["body"]["output_dimension"] == 1024


async def test_voyage_without_key_fails_fast(settings: Settings) -> None:
    settings.EMBEDDING_PROVIDER = "voyage"
    settings.VOYAGE_API_KEY = ""
    http, requests = client()
    with pytest.raises(ExternalServiceError):
        await QueryEmbedder(settings, http).embed_query("x")
    assert requests == []
