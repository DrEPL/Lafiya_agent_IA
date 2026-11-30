"""Retries des appels externes du worker (CDC §5.5, ADR-020).

- 3 tentatives au plus, délai exponentiel (1 s puis 2 s), plafonné à 10 s ou
  à la valeur Retry-After renvoyée par le service.
- Seules les erreurs temporaires sont rejouées : réseau, HTTP 429 et 5xx.
- Un délai de lecture dépassé n'est rejoué que si l'appel est idempotent :
  un envoi WhatsApp a pu aboutir côté Meta, le rejouer enverrait deux réponses.
- Les appels au LLM s'appuient sur les retries du SDK Anthropic
  (max_retries=2, soit 3 tentatives, mêmes erreurs temporaires).
"""

import asyncio
from collections.abc import Awaitable, Callable

import httpx

MAX_ATTEMPTS = 3
BASE_DELAY_SECONDS = 1.0
MAX_DELAY_SECONDS = 10.0


class ExternalServiceError(Exception):
    """Échec d'un appel externe (embedding, Qdrant, API WhatsApp)."""

    def __init__(
        self,
        service: str,
        message: str,
        *,
        transient: bool,
        status_code: int | None = None,
        error_code: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(f"{service} : {message}")
        self.service = service
        self.transient = transient
        self.status_code = status_code
        self.error_code = error_code
        self.retry_after = retry_after


# (erreur, numéro de la tentative échouée, délai avant la suivante)
RetryCallback = Callable[[ExternalServiceError, int, float], None]


async def call_with_retries[T](
    call: Callable[[], Awaitable[T]],
    *,
    on_retry: RetryCallback | None = None,
    attempts: int = MAX_ATTEMPTS,
    base_delay: float = BASE_DELAY_SECONDS,
) -> T:
    """Exécute un appel externe en rejouant les erreurs temporaires.

    Args:
        call: Fonction sans argument qui effectue l'appel.
        on_retry: Rappel appelé avant chaque nouvelle tentative (journalisation).
        attempts: Nombre total de tentatives.
        base_delay: Délai avant la deuxième tentative, doublé ensuite.

    Returns:
        Le résultat du premier appel réussi.

    Raises:
        ExternalServiceError: erreur permanente, ou temporaire après la
            dernière tentative.
    """
    for attempt in range(1, attempts + 1):
        try:
            return await call()
        except ExternalServiceError as exc:
            if not exc.transient or attempt == attempts:
                raise
            delay = min(exc.retry_after or base_delay * 2 ** (attempt - 1), MAX_DELAY_SECONDS)
            if on_retry is not None:
                on_retry(exc, attempt, delay)
            await asyncio.sleep(delay)
    raise AssertionError("unreachable")  # attempts >= 1


def error_from_response(
    service: str, response: httpx.Response, *, error_code: int | None = None
) -> ExternalServiceError:
    """Classe une réponse HTTP en échec : 429 et 5xx sont temporaires."""
    status = response.status_code
    retry_after_header = response.headers.get("Retry-After", "")
    retry_after = float(retry_after_header) if retry_after_header.isdigit() else None
    return ExternalServiceError(
        service,
        f"HTTP {status}",
        transient=status == 429 or status >= 500,
        status_code=status,
        error_code=error_code,
        retry_after=retry_after,
    )


def error_from_transport(
    service: str, exc: httpx.TransportError, *, idempotent: bool
) -> ExternalServiceError:
    """Classe une erreur réseau.

    Une requête qui n'a pas pu partir (connexion refusée, délai de connexion)
    peut toujours être rejouée ; les autres seulement si l'appel est idempotent.
    """
    not_sent = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))
    return ExternalServiceError(service, type(exc).__name__, transient=not_sent or idempotent)
