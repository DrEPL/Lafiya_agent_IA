"""Réponses directes et envoi WhatsApp (CDC §2.3 K3, K7, §3.3, §3.5, §6.5).

- direct_reply : message standard de la branche (urgence, détresse,
  médicament, hors périmètre, aucune source, repli...). Les messages
  d'urgence et de détresse sont suivis des coordonnées de emergency_contacts.
  STOP : archivage de l'historique, puis suppression du profil et des états
  de messages, avant la confirmation, qui ne doit pas être envoyée si l'une
  de ces opérations échoue (ADR-024).
- send : envoi du message d'accueil au premier contact, puis de la réponse.
"""

from app.agent.messages import StandardMessage, render
from app.agent.nodes.common import log_step_failure, retry_logger
from app.agent.state import AgentDeps, AgentState, Route
from app.core.logging import event_logger
from app.models.schemas import LogLevel
from app.services.retry import ExternalServiceError
from app.services.store import ContactInfo

ROUTE_MESSAGES = {
    Route.UNSUPPORTED: StandardMessage.UNSUPPORTED_TYPE,
    Route.HELP: StandardMessage.HELP,
    Route.STOP: StandardMessage.STOP_CONFIRMED,
    Route.GREETING: StandardMessage.HELP,
    Route.EMERGENCY: StandardMessage.EMERGENCY,
    Route.DISTRESS: StandardMessage.DISTRESS,
    Route.MEDICATION: StandardMessage.MEDICATION,
    Route.OUT_OF_SCOPE: StandardMessage.OUT_OF_SCOPE,
    Route.NEUTRAL: StandardMessage.NEUTRAL,
    Route.NO_SOURCE: StandardMessage.NO_SOURCE,
    Route.FALLBACK: StandardMessage.FALLBACK,
}


async def direct_reply(state: AgentState, deps: AgentDeps) -> AgentState:
    """Compose le message standard de la branche suivie."""
    wamid = state["wamid"]
    route = state.get("route", Route.FALLBACK)
    language = state.get("language")

    contacts: list[ContactInfo] = []
    if route in (Route.EMERGENCY, Route.DISTRESS):
        try:
            contacts = await deps.store.emergency_contacts()
        except Exception as exc:  # la réponse d'urgence part, même sans numéro
            log_step_failure(wamid, "emergency_contacts", exc)
        event_logger.emit(
            "emergency_contacts_loaded", message_id=wamid, detail={"count": len(contacts)}
        )

    if route == Route.STOP:
        user_hash = state["user_hash"]
        try:
            archived = await deps.store.archive_user_history(user_hash)
            deleted = await deps.store.delete_user_data(user_hash)
        except Exception as exc:
            log_step_failure(wamid, "stop_user_data", exc)
            route = Route.FALLBACK
        else:
            event_logger.emit(
                "user_data_deleted",
                message_id=wamid,
                detail={
                    "user_hash": user_hash,
                    "deleted": deleted,
                    "archived": {"conversation_turns": archived},
                },
            )

    if route == Route.GREETING and state.get("is_new_user"):
        # Le message d'accueil répond déjà à une salutation
        return {"route": route, "final_answer": None, "reply_kind": None}

    kind = ROUTE_MESSAGES.get(route, StandardMessage.FALLBACK)
    return {"route": route, "final_answer": render(kind, language, contacts), "reply_kind": kind}


async def send(state: AgentState, deps: AgentDeps) -> AgentState:
    """Envoie l'accueil (premier contact) puis la réponse, et journalise chaque envoi."""
    wamid = state["wamid"]
    language = state.get("language")
    outgoing: list[tuple[str, str]] = []
    if state.get("is_new_user") and state.get("route") != Route.STOP:
        outgoing.append((StandardMessage.WELCOME.value, render(StandardMessage.WELCOME, language)))
    final_answer = state.get("final_answer")
    if final_answer:
        outgoing.append((str(state.get("reply_kind") or "generated"), final_answer))

    sent: list[str] = []
    sent_texts: list[tuple[str, str]] = []
    for kind, body in outgoing:
        try:
            sent_id = await deps.sender.send_text(
                state["to_number"], body, on_retry=retry_logger(wamid)
            )
        except Exception as exc:
            detail: dict[str, object] = {"kind": kind, "error_type": type(exc).__name__}
            if isinstance(exc, ExternalServiceError):
                detail.update(
                    status_code=exc.status_code,
                    error_code=exc.error_code,
                    transient=exc.transient,
                )
            event_logger.emit(
                "whatsapp_failed", level=LogLevel.ERROR, message_id=wamid, detail=detail
            )
            return {"sent": sent, "sent_texts": sent_texts, "send_error": type(exc).__name__}
        event_logger.emit(
            "whatsapp_sent",
            message_id=wamid,
            detail={"kind": kind, "sent_message_id": sent_id, "chars": len(body)},
        )
        if kind == StandardMessage.FALLBACK.value:
            event_logger.emit("fallback_sent", message_id=wamid)
        sent.append(kind)
        sent_texts.append((kind, body))
    return {"sent": sent, "sent_texts": sent_texts, "send_error": None}
