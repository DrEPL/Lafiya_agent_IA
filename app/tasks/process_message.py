"""Tâche Taskiq de traitement d'un message WhatsApp (processus Worker).

Les arguments ne contiennent ni texte ni numéro en clair (CDC §5.2, §10.4) :
le worker relit le contenu déposé par le webhook dans Redis (ADR-019).

État actuel : seule l'étape K1 (démarrage, événement worker_started) est en
place. Le graphe LangGraph et l'envoi WhatsApp (K2 à K8) seront branchés à
l'étape Worker ; d'ici là, le contenu déposé expire avec son TTL.
"""

from taskiq import Context, TaskiqDepends

from app.core.logging import event_logger
from app.core.redis import payload_key
from app.tasks.broker import broker

TASK_NAME = "process_message"


@broker.task(task_name=TASK_NAME)
async def process_message_task(
    wamid: str,
    user_hash: str,
    message_type: str,
    context: Context = TaskiqDepends(),
) -> None:
    """Traite un message reçu.

    Args:
        wamid: Identifiant WhatsApp du message, clé de corrélation.
        user_hash: Pseudonyme de l'expéditeur (HMAC du numéro).
        message_type: Type WhatsApp du message (text, interactive, image...).
    """
    payload_found = bool(await context.state.redis.exists(payload_key(wamid)))
    event_logger.emit(
        "worker_started",
        message_id=wamid,
        detail={
            "user_hash": user_hash,
            "message_type": message_type,
            "payload_found": payload_found,
        },
    )
