"""Broker Taskiq sur Redis, partagé par le processus Web et le Worker.

Conformité CDC :
- File de tâches Taskiq + Redis (§4.1, §5.2, ADR-001).
- Broker à accusé de réception (§5.4) : RedisStreamBroker s'appuie sur les
  streams Redis et un groupe de consommateurs. Une tâche non acquittée,
  par exemple lors d'un arrêt du worker, est reprise après idle_timeout.
- Le worker initialise Beanie, Redis, le buffer de logs, les clients
  externes et le graphe LangGraph à son démarrage (§4.5, §8.1, §9.4).
- Pas de SmartRetryMiddleware : les retries du §5.5 sont faits appel par
  appel dans la tâche (ADR-020).

Lancement du worker, un seul processus au MVP (§4.5) :
    taskiq worker app.tasks.broker:broker app.tasks.process_message --workers 1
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

# Nom de la tâche de traitement, défini ici pour que le webhook la mette en
# file sans importer app.tasks.process_message, qui charge l'agent
PROCESS_MESSAGE_TASK = "process_message"
DELETE_VOICE_MEDIA_TASK = "delete_voice_media"  # ADR-025


@broker.on_event(TaskiqEvents.WORKER_STARTUP)
async def _worker_startup(state: TaskiqState) -> None:
    """Ouvre MongoDB et Redis, démarre le buffer de logs et compile l'agent."""
    # Import local : app.tasks.worker importe l'agent, inutile au processus Web
    from app.tasks.worker import create_worker_context

    settings = get_settings()
    state.mongo_client = await init_database(settings)
    state.redis = create_redis_client(settings.REDIS_URL)
    event_logger.start(LogSource.WORKER)
    state.worker = create_worker_context(settings, state.redis)


@broker.on_event(TaskiqEvents.WORKER_SHUTDOWN)
async def _worker_shutdown(state: TaskiqState) -> None:
    """Écrit les derniers logs puis ferme les connexions du worker."""
    from app.tasks.worker import close_worker_context

    await close_worker_context(state.worker)
    await event_logger.stop()
    await state.redis.aclose()
    await state.mongo_client.close()
