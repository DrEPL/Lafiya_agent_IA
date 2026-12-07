"""Envoi des réponses, en texte ou en note vocale (CDC §2.3 K7, ADR-025).

Partagé par le nœud send et par les outils d'envoi du modèle, pour que
l'ordre (accueil d'abord), la journalisation et les replis soient identiques.

Langue (ADR-026) : la réponse part dans la langue choisie explicitement par
l'utilisateur, sinon dans celle de son message, écrit ou vocal. Un texte
français destiné à une personne qui écrit ou parle wolof (message standard,
réponse de Haiku) est traduit par Gemini, puis la traduction repasse le
garde-fou (ses règles chiffrées, numéro et dose, ne dépendent pas de la
langue). Si la traduction échoue ou ne passe pas, le texte part en français.
Une réponse déjà rédigée en wolof par Gemini n'est pas retraduite.

Note vocale :
- Synthèse ElevenLabs, dépôt sur /media, envoi avec voice=true. Le média
  déposé est supprimé chez Meta à la réception du statut « delivered » ou
  « read » (webhook) ; il est supprimé tout de suite si l'envoi échoue.
- Si la voix échoue à une étape, le même contenu part en texte.
- L'audio reste en mémoire ; ni l'audio ni le texte ne sont journalisés.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.agent.guardrail import check_answer
from app.agent.nodes.common import log_step_failure, retry_logger
from app.agent.state import AgentDeps, AgentState, SentMessage
from app.core.logging import event_logger
from app.models.schemas import LogLevel
from app.services.retry import ExternalServiceError

# Nombres d'un texte, chiffres seulement (« 15 15 » compte comme 15 et 15)
NUMBER = re.compile(r"\d+")
TEXT = "text"
VOICE = "voice"
FALLBACK_KIND = "fallback"


@dataclass(frozen=True)
class Outgoing:
    """Message à envoyer.

    Attributes:
        kind: "welcome", "generated", "social" ou nom du message standard.
        text: Texte à envoyer.
        channel: "text" ou "voice".
        standard: Message standard : sa traduction en wolof est gardée en cache.
        language: Langue de text ; None : langue de rédaction de l'état.
        text_fr: Version française de text quand il est en wolof (réponse de Gemini).
    """

    kind: str
    text: str
    channel: str = TEXT
    standard: bool = False
    language: str | None = None
    text_fr: str | None = None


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


def reply_language_of(state: Mapping[str, Any]) -> str:
    """Langue de la réponse : choix explicite de l'utilisateur, sinon celle du message."""
    language = state.get("reply_language")
    if language in ("fr", "en", "wo"):
        return language
    return writing_language(state)


def writing_language(state: Mapping[str, Any]) -> str:
    """Langue de rédaction des textes produits en français ou en anglais."""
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
    target = reply_language_of(state)
    for item in outgoing:
        language = item.language or writing_language(state)
        text, text_fr = item.text, item.text_fr
        if target == "wo" and language != "wo":
            text, language, text_fr = await _wolof_text(state, deps, item)
        if item.channel == VOICE and deps.synthesizer is not None:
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


def translation_problems(item: Outgoing, wolof: str) -> list[str]:
    """Motifs de refus d'une traduction en wolof.

    Message standard : il cite parfois les numéros vérifiés de
    emergency_contacts ; la traduction doit garder exactement les mêmes
    nombres, ni plus ni moins. Autre texte : garde-fou complet, dont seules
    les règles chiffrées (numéro, dose) portent vraiment sur le wolof.
    """
    if item.standard:
        same = sorted(NUMBER.findall(wolof)) == sorted(NUMBER.findall(item.text))
        return [] if same else ["numbers_changed"]
    return check_answer(wolof).reasons


async def _wolof_text(
    state: Mapping[str, Any], deps: AgentDeps, item: Outgoing
) -> tuple[str, str, str | None]:
    """Texte traduit en wolof, sa langue, et le texte français d'origine.

    Repli sur le texte français si Gemini manque, échoue, ou si la traduction
    ne passe pas les règles chiffrées du garde-fou.
    """
    wamid = state["wamid"]
    if deps.translator is None:
        event_logger.emit(
            "translation_skipped", message_id=wamid, detail={"reason": "no_translator"}
        )
        return item.text, item.language or "fr", None
    try:
        wolof, usage = await deps.translator.to_wolof(item.text, cache=item.standard)
    except Exception as exc:
        log_step_failure(wamid, "translate_to_wolof", exc)
        return item.text, item.language or "fr", None
    reasons = translation_problems(item, wolof)
    event_logger.emit(
        "translation_completed",
        level=LogLevel.WARNING if reasons else LogLevel.INFO,
        message_id=wamid,
        detail={
            "operation": "to_wolof",
            "kind": item.kind,
            "model": deps.translator.model,
            "cached": usage is None,
            "input_tokens": usage.input_tokens if usage else 0,
            "output_tokens": usage.output_tokens if usage else 0,
            "chars": len(wolof),
            "guardrail_reasons": reasons,
        },
    )
    if reasons:
        return item.text, item.language or "fr", None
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
