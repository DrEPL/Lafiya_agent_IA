"""Journal des événements dans MongoDB par buffer asynchrone.

Conformité CDC (§9.4, ADR-008) :
- emit() n'attend jamais MongoDB : l'événement est placé dans un buffer en
  mémoire, vidé par insert_many toutes les LOG_BUFFER_SIZE entrées ou toutes
  les LOG_FLUSH_INTERVAL secondes.
- Un buffer par processus (web, worker), qui écrit dans la collection logs.
- Vidage final à l'arrêt propre ; un arrêt brutal peut perdre les derniers logs.
- Aucun texte de message ni numéro en clair dans detail (§9.8) : c'est à
  l'appelant de ne transmettre que des identifiants (wamid, user_hash).
"""

import asyncio
import contextlib
import logging
from datetime import datetime
from typing import Any

from app.core.config import get_settings
from app.models.schemas import LogEntry, LogLevel, LogSource, utcnow

logger = logging.getLogger("lafiya.events")

_LEVEL_RANK = {
    LogLevel.DEBUG: 10,
    LogLevel.INFO: 20,
    LogLevel.WARNING: 30,
    LogLevel.ERROR: 40,
}

# Plafond du buffer si MongoDB reste injoignable : au-delà, les plus anciens
# événements sont abandonnés plutôt que de saturer la mémoire du processus.
MAX_PENDING_EVENTS = 5000


class EventLogger:
    """Buffer d'événements vidé en arrière-plan vers la collection logs."""

    def __init__(self) -> None:
        settings = get_settings()
        self._buffer_size = settings.LOG_BUFFER_SIZE
        self._flush_interval = settings.LOG_FLUSH_INTERVAL
        self._min_rank = _LEVEL_RANK.get(LogLevel(settings.LOG_LEVEL.upper()), 20)
        self._pending: list[dict[str, Any]] = []
        self._source = LogSource.WEBHOOK
        self._task: asyncio.Task[None] | None = None
        self._wakeup: asyncio.Event | None = None
        self._lock: asyncio.Lock | None = None
        self.dropped = 0

    @property
    def pending(self) -> list[dict[str, Any]]:
        """Copie des événements pas encore écrits (utile aux tests)."""
        return list(self._pending)

    def emit(
        self,
        event: str,
        *,
        level: LogLevel = LogLevel.INFO,
        message_id: str | None = None,
        endpoint: str | None = None,
        status_code: int | None = None,
        duration_ms: float | None = None,
        detail: dict[str, Any] | None = None,
        source: LogSource | None = None,
        timestamp: datetime | None = None,
    ) -> None:
        """Ajoute un événement au buffer sans attendre MongoDB.

        Args:
            event: Nom de l'événement (ex. "webhook_received", CDC §9.6).
            level: Niveau ; les niveaux inférieurs à LOG_LEVEL sont ignorés.
            message_id: wamid, clé de corrélation de la timeline d'un message.
            endpoint: Route HTTP concernée (ex. "POST /webhook").
            status_code: Code HTTP renvoyé, le cas échéant.
            duration_ms: Durée de l'opération en millisecondes.
            detail: Données complémentaires, sans texte ni numéro en clair.
            source: Processus émetteur ; par défaut celui fixé par start().
            timestamp: Heure de l'événement, si elle précède l'émission ;
                par défaut l'heure courante.
        """
        if _LEVEL_RANK[level] < self._min_rank:
            return
        if len(self._pending) >= MAX_PENDING_EVENTS:
            self._pending.pop(0)
            self.dropped += 1
        self._pending.append(
            {
                "timestamp": timestamp or utcnow(),
                "level": level,
                "source": source or self._source,
                "event": event,
                "message_id": message_id,
                "endpoint": endpoint,
                "status_code": status_code,
                "duration_ms": duration_ms,
                "detail": detail,
            }
        )
        if level == LogLevel.ERROR:
            # Sortie standard en plus de MongoDB pour les erreurs graves (§9.4)
            logger.error("%s message_id=%s detail=%s", event, message_id, detail)
        if len(self._pending) >= self._buffer_size and self._wakeup is not None:
            self._wakeup.set()

    async def flush(self) -> int:
        """Écrit les événements en attente ; retourne le nombre écrit.

        En cas d'échec, les événements sont remis dans le buffer (dans la
        limite de MAX_PENDING_EVENTS) pour être réessayés au vidage suivant.
        """
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            if not self._pending:
                return 0
            batch, self._pending = self._pending, []
            try:
                await LogEntry.insert_many([LogEntry(**entry) for entry in batch])
            except Exception:
                logger.exception("Échec d'écriture de %d événements dans MongoDB", len(batch))
                self._pending = batch + self._pending
                overflow = len(self._pending) - MAX_PENDING_EVENTS
                if overflow > 0:
                    del self._pending[:overflow]
                    self.dropped += overflow
                return 0
            return len(batch)

    async def _run(self) -> None:
        assert self._wakeup is not None
        while True:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wakeup.wait(), timeout=self._flush_interval)
            self._wakeup.clear()
            await self.flush()

    def start(self, source: LogSource) -> None:
        """Lance le vidage périodique ; à appeler après init_beanie."""
        self._source = source
        if self._task is None:
            self._wakeup = asyncio.Event()
            self._lock = asyncio.Lock()
            self._task = asyncio.create_task(self._run(), name="lafiya-event-logger")

    async def stop(self) -> None:
        """Arrête le vidage périodique puis écrit les derniers événements."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        await self.flush()
        if self.dropped:
            logger.warning("%d événements abandonnés (MongoDB injoignable)", self.dropped)

    def clear(self) -> None:
        """Vide le buffer sans écrire (réservé aux tests)."""
        self._pending.clear()


# Instance unique par processus (CDC §9.4)
event_logger = EventLogger()
