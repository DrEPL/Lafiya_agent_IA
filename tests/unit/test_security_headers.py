"""En-têtes de sécurité ajoutés à chaque réponse (exigés par le scan OWASP ZAP)."""

from fastapi import FastAPI, Response
from fastapi.testclient import TestClient

from app.core.middleware import SECURITY_HEADERS, SecurityHeadersMiddleware


def make_client() -> TestClient:
    app = FastAPI()
    app.add_middleware(SecurityHeadersMiddleware)

    @app.get("/plain")
    async def plain() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/cached")
    async def cached(response: Response) -> dict[str, str]:
        response.headers["Cache-Control"] = "public, max-age=60"
        return {"status": "ok"}

    return TestClient(app)


def test_security_headers_added_to_every_response() -> None:
    client = make_client()
    for path in ("/plain", "/missing"):
        response = client.get(path)
        for name, value in SECURITY_HEADERS:
            assert response.headers[name.decode()] == value.decode()


def test_header_set_by_handler_is_kept() -> None:
    response = make_client().get("/cached")
    assert response.headers["cache-control"] == "public, max-age=60"
    assert response.headers["x-content-type-options"] == "nosniff"
