"""Nœud transcribe : compréhension d'une note vocale (ADR-025).

Placé avant intake. Sans effet pour un message écrit, ou si la voix est
désactivée (une note vocale reçoit alors le message « format non pris en
charge », comme avant).

1. Message marqué comme lu, indicateur « en train d'écrire » (25 s au plus).
2. Média téléchargé en mémoire, taille plafonnée (voice_max_input_bytes).
3. Transcription par Scribe ; la langue choisie par l'utilisateur sert
   d'indice.
4. Wolof, ou langue que Scribe ne range ni en français ni en anglais (il a
   pris du wolof pour de l'arabe lors d'un essai) : Gemini identifie la langue
   parlée et traduit en français ; c'est cette traduction qui passe le triage,
   les règles de sécurité, la recherche et la génération. Une autre langue que
   le wolof est répondue en français.
5. Échec ou transcription vide : message « message vocal non compris ».

L'audio n'entre jamais dans l'état du graphe et n'est jamais écrit sur
disque. Ni la transcription ni la traduction ne sont journalisées : seulement
des tailles, des langues, des scores et des durées.
"""

import time

from app.agent.nodes.common import add_timing, log_step_failure, retry_logger
from app.agent.state import AgentDeps, AgentState, Route
from app.core.logging import event_logger
from app.models.schemas import LogLevel
from app.services.whatsapp import MediaTooLargeError

AUDIO_TYPE = "audio"
DEFAULT_MIME = "audio/ogg"


async def transcribe(state: AgentState, deps: AgentDeps) -> AgentState:
    """Transcrit une note vocale et prépare le texte à traiter."""
    if state.get("message_type") != AUDIO_TYPE or deps.transcriber is None:
        return {"input_mode": "text"}
    media_id = state.get("media_id")
    if not media_id:
        return {"input_mode": "text"}

    wamid = state["wamid"]
    started = time.perf_counter()
    on_retry = retry_logger(wamid)
    timings = state.get("timings")

    try:
        await deps.sender.mark_read_typing(wamid, on_retry=on_retry)
    except Exception as exc:  # confort d'affichage : le traitement continue
        log_step_failure(wamid, "mark_read_typing", exc)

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
    text = transcription.text
    transcript = transcription.text
    translation: str | None = None
    # Wolof, ou langue non reconnue : Scribe a pris du wolof pour de l'arabe, et
    # l'a écrit en caractères arabes, lors de l'essai du 2026-12-03. Gemini
    # identifie la langue parlée et traduit.
    if spoken not in ("fr", "en"):
        if deps.translator is None:
            event_logger.emit(
                "voice_translation_skipped", message_id=wamid, detail={"reason": "no_translator"}
            )
            return _not_understood(wamid, timings, started, "no_translator")
        try:
            understanding, usage = await deps.translator.to_french(
                transcription.text, transcription.detected_code
            )
        except Exception as exc:
            log_step_failure(wamid, "translate_to_french", exc)
            return _not_understood(wamid, timings, started, "translation_failed")
        event_logger.emit(
            "translation_completed",
            message_id=wamid,
            detail={
                "operation": "to_french",
                "model": deps.translator.model,
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "detected": understanding.langue_detectee,
                "confidence": understanding.confiance,
                "chars": len(understanding.traduction_fr),
            },
        )
        transcript = understanding.transcription_originale.strip() or transcription.text
        if understanding.langue_detectee == "en":
            spoken, text = "en", transcript
        elif understanding.langue_detectee == "fr":
            spoken, text = "fr", understanding.traduction_fr.strip() or transcript
        else:
            # Wolof : réponse lue en wolof ; autre langue : réponse en français
            spoken = "wo" if understanding.langue_detectee == "wo" else "fr"
            text = understanding.traduction_fr.strip()
            translation = text
        if not text:
            return _not_understood(wamid, timings, started, "empty_translation")

    reply_language = state.get("chosen_language") or spoken
    return {
        "input_mode": "voice",
        "text": text,
        "transcript": transcript,
        "translation_fr": translation,
        "voice_language": spoken,
        "reply_voice_language": reply_language,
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
