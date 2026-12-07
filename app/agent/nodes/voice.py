"""Nœud prepare : premier nœud du graphe (ADR-025, ADR-026).

1. Tout message accepté (texte, bouton, réponse interactive, note vocale) est
   marqué comme lu, avec l'indicateur « en train d'écrire » (25 s au plus) :
   l'appel officiel de WhatsApp Cloud API. Un format non pris en charge ne
   l'est pas.
2. Message écrit : sa langue est repérée par le triage de Haiku (ADR-026).
3. Note vocale : média téléchargé en mémoire, taille plafonnée
   (voice_max_input_bytes), puis transcription par Scribe, avec la langue
   choisie par l'utilisateur comme indice. Français et anglais : chaîne de
   Haiku. Wolof, ou langue que Scribe ne range ni en français ni en anglais
   (il a pris du wolof pour de l'arabe lors d'un essai) : Gemini identifie la
   langue et trie le message.
4. Échec ou transcription vide : message « message vocal non compris ».

L'audio n'entre jamais dans l'état du graphe et n'est jamais écrit sur
disque. Ni le texte, ni la transcription ne sont journalisés : seulement des
tailles, des langues, des scores et des durées.
"""

import time

from app.agent.nodes.common import add_timing, log_step_failure, retry_logger
from app.agent.state import AgentDeps, AgentState, Route
from app.core.logging import event_logger
from app.models.schemas import LogLevel
from app.services.whatsapp import TEXT_TYPES, MediaTooLargeError

AUDIO_TYPE = "audio"
DEFAULT_MIME = "audio/ogg"


async def prepare(state: AgentState, deps: AgentDeps) -> AgentState:
    """Accusé de lecture, aiguillage du wolof écrit et transcription d'une note vocale."""
    message_type = state.get("message_type")
    media_id = state.get("media_id")
    voice = message_type == AUDIO_TYPE and deps.transcriber is not None and bool(media_id)
    if message_type not in TEXT_TYPES and not voice:
        return {"input_mode": "text"}  # format non pris en charge : réponse par intake

    wamid = state["wamid"]
    started = time.perf_counter()
    on_retry = retry_logger(wamid)
    timings = state.get("timings")

    try:
        await deps.sender.mark_read_typing(wamid, on_retry=on_retry)
    except Exception as exc:  # confort d'affichage : le traitement continue
        log_step_failure(wamid, "mark_read_typing", exc)

    if not voice:
        return {"input_mode": "text"}  # langue repérée par le triage de Haiku (ADR-026)
    if deps.transcriber is None or not media_id:  # garanti par voice, pour le typage
        return {"input_mode": "text"}

    try:
        audio, mime = await deps.sender.download_media(
            media_id, deps.voice_max_input_bytes, on_retry=on_retry
        )
    except MediaTooLargeError as exc:
        event_logger.emit(
            "voice_too_large",
            level=LogLevel.WARNING,
            message_id=wamid,
            detail={"bytes": exc.size, "max_bytes": deps.voice_max_input_bytes},
        )
        return _not_understood(wamid, timings, started, "too_large")
    except Exception as exc:
        log_step_failure(wamid, "download_media", exc)
        return _not_understood(wamid, timings, started, "download_failed")
    event_logger.emit(
        "media_downloaded", message_id=wamid, detail={"bytes": len(audio), "mime_type": mime}
    )

    hint = state.get("chosen_language")
    try:
        transcription = await deps.transcriber.transcribe(
            audio, mime or state.get("media_mime") or DEFAULT_MIME, hint
        )
    except Exception as exc:
        log_step_failure(wamid, "transcribe", exc)
        return _not_understood(wamid, timings, started, "transcription_failed")
    finally:
        del audio
    event_logger.emit(
        "transcription_completed",
        message_id=wamid,
        detail={
            "model": deps.transcriber.model,
            "detected_code": transcription.detected_code,
            "language": transcription.language,
            "probability": transcription.probability,
            "audio_seconds": transcription.duration_seconds,
            "chars": len(transcription.text),
            "language_hint": hint,
        },
    )
    if not transcription.text:
        return _not_understood(wamid, timings, started, "empty_transcription")

    spoken = transcription.language
    if spoken not in ("fr", "en"):
        # Wolof, ou langue non reconnue : Gemini identifie la langue et trie
        if deps.translator is None:
            event_logger.emit(
                "translation_skipped", message_id=wamid, detail={"reason": "no_translator"}
            )
            return _not_understood(wamid, timings, started, "no_translator")
        return {
            "input_mode": "voice",
            "text": transcription.text,
            "transcript": transcription.text,
            "detected_code": transcription.detected_code,
            "wolof_pending": True,
            "timings": add_timing(timings, "transcribe", started),
        }
    text = transcription.text
    transcript = transcription.text
    translation: str | None = None

    reply_language = state.get("chosen_language") or spoken
    return {
        "input_mode": "voice",
        "text": text,
        "transcript": transcript,
        "translation_fr": translation,
        "voice_language": spoken,
        "reply_language": reply_language,
        # Langue de rédaction : une note lue en wolof est rédigée en français
        "language": "en" if reply_language == "en" else "fr",
        "timings": add_timing(timings, "transcribe", started),
    }


def _not_understood(
    wamid: str, timings: dict[str, float] | None, started: float, reason: str
) -> AgentState:
    event_logger.emit(
        "voice_not_understood", level=LogLevel.WARNING, message_id=wamid, detail={"reason": reason}
    )
    return {
        "input_mode": "voice",
        "route": Route.VOICE_NOT_UNDERSTOOD,
        "timings": add_timing(timings, "transcribe", started),
    }
