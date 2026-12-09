"""Middlewares ASGI : journalisation des requêtes HTTP, en-têtes de sécurité.

Conformité CDC (§9.5) : pour chaque requête, méthode et chemin, code de
statut, durée (duration_ms) et message_id quand le handler l'a extrait du
payload. Écrit en ASGI pur, sans BaseHTTPMiddleware : le corps n'est pas lu
ici, le handler du webhook peut donc lire le corps brut pour la signature.

Les sondes /health et /ready sont journalisées au niveau DEBUG, filtré par
défaut (LOG_LEVEL=INFO) : appelées en boucle par la surveillance, elles
rempliraient sinon le quota du cluster gratuit (§8.3).

SecurityHeadersMiddleware ajoute à chaque réponse les en-têtes de sécurité
que le scan OWASP ZAP du pipeline exige (types MIME non devinés, ressources
réservées au même site, réponses non mises en cache), sans remplacer ceux
qu'un handler aurait déjà fixés.
"""

from time import perf_counter

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import event_logger
from app.models.schemas import LogLevel

PROBE_PATHS = frozenset({"/health", "/ready"})


class RequestLoggingMiddleware:
    """Émet un événement http_request à la fin de chaque requête."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # Dictionnaire partagé avec request.state du handler (message_id)
        state = scope.setdefault("state", {})
        started = perf_counter()
        status_code = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            path = scope["path"]
            if path in PROBE_PATHS:
                level = LogLevel.DEBUG
            elif status_code >= 500:
                level = LogLevel.ERROR
            elif status_code >= 400:
                level = LogLevel.WARNING
            else:
                level = LogLevel.INFO
            event_logger.emit(
                "http_request",
                level=level,
                message_id=state.get("message_id"),
                endpoint=f"{scope['method']} {path}",
                status_code=status_code,
                duration_ms=round((perf_counter() - started) * 1000, 2),
            )


SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"x-content-type-options", b"nosniff"),
    (b"cross-origin-resource-policy", b"same-origin"),
    (b"cache-control", b"no-store"),
)


class SecurityHeadersMiddleware:
    """Ajoute les en-têtes de sécurité absents de la réponse."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {name.lower() for name, _ in headers}
                headers.extend(
                    (name, value) for name, value in SECURITY_HEADERS if name not in present
                )
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_wrapper)
