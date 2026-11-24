"""Broker Taskiq sur Redis, partagé par le processus Web et le Worker.

Conformité CDC :
- File de tâches Taskiq + Redis (§4.1, §5.2, ADR-001).
- Broker à accusé de réception (§5.4) : RedisStreamBroker s'appuie sur les
  streams Redis et un groupe de consommateurs. Une tâche non acquittée,
  par exemple lors d'un arrêt du worker, est reprise après idle_timeout.
- Le worker initialise Beanie, Redis et le buffer de logs à son démarrage
  (§8.1, §9.4).

Lancement du worker :
    taskiq worker app.tasks.broker:broker app.tasks.process_message
"""

from taskiq import TaskiqEvents, TaskiqState
from taskiq_redis import RedisStreamBroker

from app.core.config import get_settings
from app.core.database import init_database
from app.core.logging import event_logger
from app.core.redis import create_redis_client
from app.models.schemas import LogSource

_settings = get_settings()

broker = RedisStreamBroker(url=_settings.REDIS_URL, queue_name=_settings.TASKIQ_QUEUE_NAME)


@broker.on_event(TaskiqEvents.WORKER_STARTUP)
async def _worker_startup(state: TaskiqState) -> None:
    """Ouvre MongoDB et Redis et démarre le buffer de logs du worker."""
    settings = get_settings()
    state.mongo_client = await init_database(settings)
    state.redis = create_redis_client(settings.REDIS_URL)
    event_logger.start(LogSource.WORKER)


@broker.on_event(TaskiqEvents.WORKER_SHUTDOWN)
async def _worker_shutdown(state: TaskiqState) -> None:
    """Écrit les derniers logs puis ferme les connexions du worker."""
    await event_logger.stop()
    await state.redis.aclose()
    await state.mongo_client.close()
