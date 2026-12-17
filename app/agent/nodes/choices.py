"""Choix de langue et de format exprimés dans un message (ADR-031).

Le triage (Haiku, ou Gemini pour le wolof) reconnaît une demande explicite :
« réponds-moi en wolof », « réponds en vocal », « réponds par écrit ». Le choix
est enregistré dans le profil et vaut pour les messages suivants, jusqu'à une
nouvelle demande. Il n'est jamais déduit de la langue parlée.
"""

from dataclasses import dataclass

from app.agent.nodes.common import log_step_failure
from app.agent.state import AgentDeps, AgentState
from app.core.logging import event_logger


@dataclass(frozen=True)
class Choices:
    """Choix retenus pour ce message, enregistrés ou non."""

    language: str | None  # langue choisie, la nouvelle ou celle du profil
    voice_preferred: bool  # réponses vocales tant que la personne n'a pas demandé l'écrit


async def remember_choices(
    state: AgentState,
    deps: AgentDeps,
    *,
    language: str | None,
    voice_requested: bool,
    text_requested: bool,
    by: str,
) -> Choices:
    """Applique et enregistre les demandes explicites du message.

    Args:
        language: Langue demandée explicitement, None sinon.
        voice_requested: Réponse en note vocale demandée.
        text_requested: Réponses écrites demandées ; l'emporte sur le vocal.
        by: Modèle qui a reconnu la demande, pour les logs.

    Returns:
        Les choix à appliquer, même si l'enregistrement a échoué.
    """
    chosen = language or state.get("chosen_language")
    voice_replies: bool | None = None
    if text_requested:
        voice_replies = False
    elif voice_requested:
        voice_replies = True
    voice_preferred = (
        voice_replies if voice_replies is not None else bool(state.get("voice_preferred"))
    )
    if language is None and voice_replies is None:
        return Choices(chosen, voice_preferred)
    try:
        fields = await deps.store.save_user_profile(
            state["user_hash"], None, language, voice_replies
        )
    except Exception as exc:
        log_step_failure(state["wamid"], "save_user_profile", exc)
        return Choices(chosen, voice_preferred)
    event_logger.emit(
        "user_profile_saved", message_id=state["wamid"], detail={"fields": fields, "by": by}
    )
    return Choices(chosen, voice_preferred)
