"""Réponses directes et envoi WhatsApp (CDC §2.3 K3, K7, §3.3, §3.5, §6.5).

- direct_reply : message standard de la branche (urgence, détresse,
  médicament, hors périmètre, aucune source, repli...). Les messages
  d'urgence et de détresse sont suivis des coordonnées de emergency_contacts.
  STOP : archivage de l'historique, puis suppression du profil et des états
  de messages, avant la confirmation, qui ne doit pas être envoyée si l'une
  de ces opérations échoue (ADR-024).
- send : envoi du message d'accueil au premier contact, puis de la réponse,
  par app/agent/delivery.py. Réponse à une note vocale (ADR-025) : la réponse
  est lue en note vocale, sauf le repli et les messages sur la note vocale
  elle-même ; pour l'urgence et la détresse, le texte avec les numéros
  vérifiés part d'abord, puis le message est lu. L'accueil reste écrit.
"""

from app.agent.delivery import TEXT, VOICE, Outgoing, deliver
from app.agent.messages import StandardMessage, render
from app.agent.nodes.common import log_step_failure
from app.agent.nodes.wolof import wants_voice
from app.agent.state import AgentDeps, AgentState, Route
from app.core.logging import event_logger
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
    Route.VOICE_NOT_UNDERSTOOD: StandardMessage.VOICE_NOT_UNDERSTOOD,
}

# Branches toujours répondues par écrit, même à une note vocale (ADR-025)
TEXT_ONLY_ROUTES = frozenset({Route.FALLBACK, Route.VOICE_NOT_UNDERSTOOD, Route.UNSUPPORTED})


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
    reply: AgentState = {
        "route": route,
        "final_answer": render(kind, language, contacts),
        "reply_kind": kind,
    }
    if state.get("input_mode") == "voice":
        # Texte lu, sans les numéros, qui partent par écrit (ADR-025)
        reply["voice_text"] = render(kind, language or "fr")
    return reply


async def send(state: AgentState, deps: AgentDeps) -> AgentState:
    """Envoie l'accueil (premier contact) puis la réponse, en note vocale si le
    message reçu en était une (ADR-025)."""
    route = state.get("route")
    language = state.get("language")
    voice = _voice_reply(state, deps)
    outgoing: list[Outgoing] = []
    if state.get("is_new_user") and route != Route.STOP:
        # L'accueil reste écrit : environ 600 caractères, trop long à écouter
        outgoing.append(
            Outgoing(StandardMessage.WELCOME.value, render(StandardMessage.WELCOME, language))
        )
    final_answer = state.get("final_answer")
    if final_answer:
        kind = str(state.get("reply_kind") or "generated")
        standard = kind not in ("generated", "social")
        # Réponse déjà dans la langue de réponse (Gemini en wolof) : pas retraduite
        answer_language = state.get("final_language")
        answer_fr = state.get("final_text_fr")
        voice_text = state.get("voice_text")
        spoken_language = None if voice_text else answer_language
        spoken_fr = None if voice_text else answer_fr
        spoken = voice_text or final_answer
        if voice and kind == "generated" and len(final_answer) > deps.voice_max_answer_chars:
            event_logger.emit(
                "voice_skipped",
                message_id=state["wamid"],
                detail={"reason": "too_long", "chars": len(final_answer)},
            )
            voice = False
        written = Outgoing(kind, final_answer, TEXT, standard, answer_language, answer_fr)
        read = Outgoing(kind, spoken, VOICE, standard, spoken_language, spoken_fr)
        if voice and route in (Route.EMERGENCY, Route.DISTRESS):
            # Les numéros vérifiés partent d'abord par écrit, puis le message est lu
            outgoing.extend([written, read])
        else:
            outgoing.append(read if voice else written)
    delivery = await deliver(state, deps, outgoing)
    return delivery.as_state()


def _voice_reply(state: AgentState, deps: AgentDeps) -> bool:
    """Réponse lue : note vocale reçue ou demandée explicitement (ADR-026),
    synthèse disponible, branche qui s'y prête."""
    return (
        wants_voice(state)
        and deps.synthesizer is not None
        and state.get("route") not in TEXT_ONLY_ROUTES
    )
