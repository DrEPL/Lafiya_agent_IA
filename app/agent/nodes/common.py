"""Outils communs aux nœuds : journalisation des appels et mesures de durée."""

import time

from app.core.logging import event_logger
from app.models.schemas import LogLevel
from app.services.llm import LlmUsage
from app.services.retry import ExternalServiceError, RetryCallback


def elapsed_ms(started: float) -> float:
    """Durée écoulée depuis un time.perf_counter(), en millisecondes."""
    return round((time.perf_counter() - started) * 1000, 1)


def add_timing(timings: dict[str, float] | None, step: str, started: float) -> dict[str, float]:
    """Copie des durées par étape, complétée de celle de `step`."""
    return {**(timings or {}), step: elapsed_ms(started)}


def step_key(step: str, index: int) -> str:
    """Nom d'une étape répétée : « retrieve », puis « retrieve_1 », « retrieve_2 »..."""
    return step if index <= 0 else f"{step}_{index}"


def retry_logger(wamid: str) -> RetryCallback:
    """Rappel qui journalise chaque nouvelle tentative d'un appel externe (§5.5)."""

    def _log(exc: ExternalServiceError, attempt: int, delay: float) -> None:
        event_logger.emit(
            "external_call_retry",
            level=LogLevel.WARNING,
            message_id=wamid,
            detail={
                "service": exc.service,
                "failed_attempt": attempt,
                "delay_seconds": delay,
                "status_code": exc.status_code,
            },
        )

    return _log


def log_llm_call(wamid: str, usage: LlmUsage) -> None:
    """Événement llm_called : modèle et tokens consommés (§2.3 K5, §9.6)."""
    event_logger.emit(
        "llm_called",
        message_id=wamid,
        duration_ms=usage.duration_ms,
        detail={
            "operation": usage.operation,
            "model": usage.model,
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
        },
    )


def log_step_failure(wamid: str, step: str, exc: Exception) -> None:
    """Échec d'une étape de l'agent, qui bascule vers le message de repli."""
    detail: dict[str, object] = {"step": step, "error_type": type(exc).__name__}
    if isinstance(exc, ExternalServiceError):
        detail.update(
            service=exc.service,
            status_code=exc.status_code,
            transient=exc.transient,
        )
    detail["error"] = str(exc)[:300]
    event_logger.emit("agent_step_failed", level=LogLevel.ERROR, message_id=wamid, detail=detail)
