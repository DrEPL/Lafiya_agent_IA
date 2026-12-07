"""Nœud d'entrée : type de message et commandes (CDC §2.1, §2.2, §2.3 K2).

- Type autre que texte, bouton, réponse interactive ou note vocale transcrite
  (ADR-025) : message standard « format non pris en charge », événement
  unsupported_type.
- Commandes AIDE, MENU, HELP et STOP (ARRÊT) : réponse directe, sans triage.
"""

from app.agent.messages import response_language
from app.agent.safety import normalize
from app.agent.state import AgentState, Route
from app.core.logging import event_logger
from app.services.whatsapp import TEXT_TYPES

COMMANDS = {
    "stop": Route.STOP,
    "arret": Route.STOP,
    "aide": Route.HELP,
    "help": Route.HELP,
    "menu": Route.HELP,
}
COMMAND_LANGUAGES = {"aide": "fr", "arret": "fr", "help": "en"}


async def intake(state: AgentState) -> AgentState:
    """Oriente les formats non pris en charge et les commandes vers une réponse directe."""
    wamid = state["wamid"]
    known_language = response_language(state.get("profile_language"))
    message_type = state["message_type"]
    text = (state.get("text") or "").strip()

    # Une note vocale transcrite (ADR-025) est traitée comme un message écrit
    readable = message_type in TEXT_TYPES or state.get("input_mode") == "voice"
    if not readable or not text:
        event_logger.emit(
            "unsupported_type",
            message_id=wamid,
            detail={"message_type": message_type, "empty_text": message_type in TEXT_TYPES},
        )
        return {"route": Route.UNSUPPORTED, "language": known_language}

    command = normalize(text).strip(" .!?")
    if command in COMMANDS:
        event_logger.emit("command_received", message_id=wamid, detail={"command": command})
        return {
            "route": COMMANDS[command],
            "language": COMMAND_LANGUAGES.get(command, known_language),
        }
    return {}
