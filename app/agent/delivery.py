"""Envoi des réponses, en texte ou en note vocale (CDC §2.3 K7, ADR-025).

Partagé par le nœud send et par les outils d'envoi du modèle, pour que
l'ordre (accueil d'abord), la journalisation et les replis soient identiques.

Note vocale :
- Réponse lue en wolof : le texte français, déjà contrôlé par le garde-fou,
  est traduit par Gemini, puis la traduction repasse le garde-fou (ses règles
  chiffrées, numéro et dose, ne dépendent pas de la langue). Si la
  traduction échoue ou ne passe pas, la note est lue en français.
- Synthèse ElevenLabs, dépôt sur /media, envoi avec voice=true. Le média
  déposé est supprimé chez Meta à la réception du statut « delivered » ou
  « read » (webhook) ; il est supprimé tout de suite si l'envoi échoue.
- Si la voix échoue à une étape, le même contenu part en texte.
- L'audio reste en mémoire ; ni l'audio ni le texte ne sont journalisés.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.agent.guardrail import check_answer
from app.agent.nodes.common import log_step_failure, retry_logger
from app.agent.state import AgentDeps, AgentState, SentMessage
from app.core.logging import event_logger
from app.models.schemas import LogLevel
from app.services.retry import ExternalServiceError

TEXT = "text"
VOICE = "voice"
FALLBACK_KIND = "fallback"


@dataclass(frozen=True)
class Outgoing:
    """Message à envoyer.

    Attributes:
        kind: "welcome", "generated" ou nom du message standard.
        text: Texte dans la langue de rédaction (français pour une note en wolof).
        channel: "text" ou "voice".
        standard: Message standard : sa traduction en wolof est gardée en cache.
    """

    kind: str
    text: str
    channel: str = TEXT
    standard: bool = False


@dataclass
class Delivery:
    """Bilan des envois d'un message reçu."""

    sent: list[str] = field(default_factory=list)
    sent_texts: list[SentMessage] = field(default_factory=list)
    uploaded_media: list[tuple[str, str]] = field(default_factory=list)
    send_error: str | None = None

    def as_state(self) -> AgentState:
        return {
            "sent": self.sent,
            "sent_texts": self.sent_texts,
            "uploaded_media": self.uploaded_media,
            "send_error": self.send_error,
        }


def voice_reply_language(state: Mapping[str, Any]) -> str:
    """Langue de la note de réponse : choix de l'utilisateur ou langue parlée."""
    language = state.get("reply_voice_language")
    if language in ("fr", "en", "wo"):
        return language
    return "en" if state.get("language") == "en" else "fr"


async def deliver(
    state: Mapping[str, Any], deps: AgentDeps, outgoing: Sequence[Outgoing]
) -> Delivery:
    """Envoie les messages dans l'ordre ; s'arrête au premier échec d'envoi.

    Args:
        state: État du graphe (wamid, numéro, langues).
        outgoing: Messages à envoyer, l'accueil en premier.
    """
    wamid = state["wamid"]
    result = Delivery()
    for item in outgoing:
        text, language, text_fr = item.text, state.get("language"), None
        if item.channel == VOICE and deps.synthesizer is not None:
            text, language, text_fr = await _spoken_text(state, deps, item)
            if await _send_voice(state, deps, item, text, language, text_fr, result):
                continue
        try:
            sent_id = await deps.sender.send_text(
                state["to_number"], text, on_retry=retry_logger(wamid)
            )
        except Exception as exc:
            _log_send_failure(wamid, item.kind, TEXT, exc)
            result.send_error = type(exc).__name__
            return result
        event_logger.emit(
            "whatsapp_sent",
            message_id=wamid,
            detail={
                "kind": item.kind,
                "channel": TEXT,
                "sent_message_id": sent_id,
                "chars": len(text),
            },
        )
        if item.kind == FALLBACK_KIND:
            event_logger.emit("fallback_sent", message_id=wamid)
        result.sent.append(item.kind)
        result.sent_texts.append(SentMessage(item.kind, text, TEXT, language, text_fr))
    return result


async def _spoken_text(
    state: Mapping[str, Any], deps: AgentDeps, item: Outgoing
) -> tuple[str, str, str | None]:
    """Texte à lire, sa langue, et le texte français d'origine s'il a été traduit."""
    wamid = state["wamid"]
    language = voice_reply_language(state)
    if language != "wo":
        return item.text, language, None
    if deps.translator is None:
        event_logger.emit(
            "voice_translation_skipped", message_id=wamid, detail={"reason": "no_translator"}
        )
        return item.text, "fr", None
    try:
        wolof, usage = await deps.translator.to_wolof(item.text, cache=item.standard)
    except Exception as exc:
        log_step_failure(wamid, "translate_to_wolof", exc)
        return item.text, "fr", None
    check = check_answer(wolof)
    event_logger.emit(
        "translation_completed",
        level=LogLevel.INFO if check.passed else LogLevel.WARNING,
        message_id=wamid,
        detail={
            "operation": "to_wolof",
            "kind": item.kind,
            "model": deps.translator.model,
            "cached": usage is None,
            "input_tokens": usage.input_tokens if usage else 0,
            "output_tokens": usage.output_tokens if usage else 0,
            "chars": len(wolof),
            "guardrail_reasons": check.reasons,
        },
    )
    if not check.passed:
        return item.text, "fr", None
    return wolof, "wo", item.text


async def _send_voice(
    state: Mapping[str, Any],
    deps: AgentDeps,
    item: Outgoing,
    text: str,
    language: str,
    text_fr: str | None,
    result: Delivery,
) -> bool:
    """Synthèse, dépôt et envoi d'une note vocale ; False si une étape échoue."""
    synthesizer = deps.synthesizer
    if synthesizer is None:
        return False
    wamid = state["wamid"]
    on_retry = retry_logger(wamid)
    step = "synthesize"
    media_id: str | None = None
    audio_bytes = 0
    try:
        speech = await synthesizer.synthesize(text, language, state.get("gender"))
        audio = speech.audio
        audio_bytes = len(audio)
        event_logger.emit(
            "tts_completed",
            message_id=wamid,
            detail={
                "kind": item.kind,
                "model": synthesizer.model,
                "voice_id": speech.voice_id,
                "voice_fallback": speech.fallback,
                "language": language,
                "chars": len(text),
                "bytes": audio_bytes,
            },
        )
        step = "upload_media"
        media_id = await deps.sender.upload_media(
            audio, synthesizer.mime_type, synthesizer.filename, on_retry=on_retry
        )
        del audio
        step = "send_audio"
        sent_id = await deps.sender.send_audio(
            state["to_number"], media_id, voice=True, on_retry=on_retry
        )
    except Exception as exc:
        _log_send_failure(wamid, item.kind, VOICE, exc, step=step)
        if media_id is not None:
            await _delete_media(wamid, deps, media_id)
        return False

    event_logger.emit(
        "whatsapp_sent",
        message_id=wamid,
        detail={
            "kind": item.kind,
            "channel": VOICE,
            "sent_message_id": sent_id,
            "chars": len(text),
            "bytes": audio_bytes,
            "language": language,
        },
    )
    if sent_id:
        result.uploaded_media.append((sent_id, media_id))
    else:
        await _delete_media(wamid, deps, media_id)
    result.sent.append(item.kind)
    result.sent_texts.append(SentMessage(item.kind, text, VOICE, language, text_fr))
    return True


async def _delete_media(wamid: str, deps: AgentDeps, media_id: str) -> None:
    try:
        await deps.sender.delete_media(media_id)
    except Exception as exc:
        log_step_failure(wamid, "delete_media", exc)


def _log_send_failure(
    wamid: str, kind: str, channel: str, exc: Exception, *, step: str | None = None
) -> None:
    detail: dict[str, object] = {"kind": kind, "error_type": type(exc).__name__}
    if step is not None:
        detail["step"] = step
    if isinstance(exc, ExternalServiceError):
        detail.update(
            status_code=exc.status_code, error_code=exc.error_code, transient=exc.transient
        )
    event_logger.emit(
        "voice_failed" if channel == VOICE else "whatsapp_failed",
        level=LogLevel.ERROR,
        message_id=wamid,
        detail=detail,
    )
