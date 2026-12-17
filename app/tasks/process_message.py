"""Tâche Taskiq de traitement d'un message WhatsApp (CDC §2.3 K1 à K8, §5.5, §5.6).

Les arguments ne contiennent ni texte ni numéro en clair (§5.2, §10.4) : le
worker relit le contenu déposé par le webhook dans Redis (ADR-019).

Déroulé :
- K1 : worker_started ; état « processing » dans inbound_messages. Un message
  déjà traité (tâche redistribuée par le broker) n'est pas retraité.
- Verrou Redis par utilisateur, pour répondre à ses messages dans l'ordre.
- Profil pseudonyme : créé au premier contact, avec envoi du message d'accueil.
- Historique (§2.5, ADR-024) : les derniers échanges récents sont relus dans
  conversation_turns et transmis au graphe. Un échec de lecture n'empêche
  pas la réponse, qui part alors sans contexte.
- K2 à K7 : graphe LangGraph (app/agent/graph.py), tracé dans LangFuse si
  les clés sont renseignées (ADR-029).
- K8 : trace de réponse (answer_traces, sans texte), message reçu et réponses
  envoyées ajoutés à l'historique (numéros et adresses e-mail masqués, rien
  après STOP, qui archive l'historique), état final, clé de déduplication à
  « done », suppression du contenu déposé dans Redis.
- Erreur imprévue : erreur complète journalisée (type, message, pile) et
  message de repli à l'utilisateur plutôt que le silence (§5.5).
- Note vocale (ADR-025) : seul l'identifiant du média est relu dans Redis ;
  l'historique garde la transcription (et sa traduction française pour le
  wolof), jamais l'audio. Les médias des notes vocales envoyées sont notés
  dans Redis, pour être supprimés chez Meta une fois remis (tâche
  delete_voice_media).
"""

import time
import traceback
from datetime import timedelta
from typing import cast

from taskiq import Context, TaskiqDepends

from app.agent.messages import StandardMessage, render, response_language
from app.agent.prompts import PROMPT_VERSION
from app.agent.state import AgentState, Route
from app.core.logging import event_logger
from app.core.redis import (
    acquire_user_lock,
    delete_payload,
    load_payload,
    mark_message_done,
    release_user_lock,
    remember_voice_media,
)
from app.models.schemas import LogLevel, MessageState, utcnow
from app.services.store import HistoryTurn, TraceRecord, TurnRecord
from app.tasks.broker import DELETE_VOICE_MEDIA_TASK, PROCESS_MESSAGE_TASK, broker
from app.tasks.worker import WorkerContext

MAX_STACKTRACE_CHARS = 4000


@broker.task(task_name=PROCESS_MESSAGE_TASK)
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
    await handle_message(wamid, user_hash, message_type, context.state.worker)


@broker.task(task_name=DELETE_VOICE_MEDIA_TASK)
async def delete_voice_media_task(media_id: str, context: Context = TaskiqDepends()) -> None:
    """Supprime chez Meta le média d'une note vocale remise (ADR-025)."""
    try:
        await context.state.worker.sender.delete_media(media_id)
    except Exception as exc:  # Meta le supprime de lui-même au bout de 30 jours
        event_logger.emit(
            "voice_media_delete_failed",
            level=LogLevel.WARNING,
            detail={"error_type": type(exc).__name__},
        )
        return
    event_logger.emit("voice_media_deleted")


async def handle_message(wamid: str, user_hash: str, message_type: str, ctx: WorkerContext) -> None:
    """Exécute les étapes K1 à K8 pour un message."""
    started = time.perf_counter()
    payload = await load_payload(ctx.redis, wamid)
    event_logger.emit(
        "worker_started",
        message_id=wamid,
        detail={
            "user_hash": user_hash,
            "message_type": message_type,
            "payload_found": payload is not None,
        },
    )

    attempt = await ctx.store.begin_message(wamid, user_hash, message_type)
    if attempt is None:
        event_logger.emit("message_already_processed", message_id=wamid)
        await mark_message_done(ctx.redis, wamid)
        await delete_payload(ctx.redis, wamid)
        return
    if payload is None or not payload.get("from_number"):
        # Contenu expiré ou absent : impossible de répondre sans numéro
        event_logger.emit(
            "payload_missing",
            level=LogLevel.ERROR,
            message_id=wamid,
            detail={"user_hash": user_hash, "attempt": attempt},
        )
        await ctx.store.finish_message(wamid, MessageState.FAILED, "payload_missing")
        await mark_message_done(ctx.redis, wamid)
        return

    lock = await acquire_user_lock(ctx.redis, user_hash)
    if lock is None:
        event_logger.emit(
            "user_lock_timeout",
            level=LogLevel.WARNING,
            message_id=wamid,
            detail={"user_hash": user_hash},
        )

    result: AgentState = {}
    profile_language: str | None = None
    try:
        profile = await ctx.store.get_or_create_profile(user_hash)
        profile_language, is_new_user = profile.language, profile.is_new
        history = [] if is_new_user else await _load_history(wamid, user_hash, ctx)
        initial: AgentState = {
            "wamid": wamid,
            "user_hash": user_hash,
            "message_type": message_type,
            "text": payload.get("text"),
            "to_number": payload["from_number"],
            "is_new_user": is_new_user,
            "profile_language": profile_language,
            "chosen_language": profile.chosen_language,
            "gender": profile.gender,
            "voice_preferred": profile.voice_replies,
            "media_id": payload.get("media_id"),
            "media_mime": payload.get("media_mime"),
            "input_mode": "text",
            "history": history,
            "language": response_language(profile_language),
            "flags": [],
            "llm_usage": [],
            "timings": {},
        }
        config = (
            ctx.tracer.graph_config(wamid, user_hash, [message_type])
            if ctx.tracer is not None
            else {}
        )
        graph_started = time.perf_counter()
        result = cast(AgentState, await ctx.agent.ainvoke(initial, config=config))
        event_logger.emit(
            "langgraph_completed",
            message_id=wamid,
            duration_ms=round((time.perf_counter() - graph_started) * 1000, 1),
            detail={
                "route": str(result.get("route")),
                "reply_kind": result.get("reply_kind"),
                "new_user": is_new_user,
                "attempt": attempt,
                "timings": result.get("timings", {}),
                "reformulations": result.get("reformulations", 0),
                "tool_iterations": result.get("tool_iterations", 0),
            },
        )
        await _complete(wamid, user_hash, result, ctx, started)
        await _save_conversation(wamid, user_hash, message_type, payload.get("text"), result, ctx)
    except Exception as exc:
        await _fail(wamid, payload["from_number"], profile_language, result, exc, ctx)
    finally:
        if lock is not None:
            await release_user_lock(lock)


async def _load_history(wamid: str, user_hash: str, ctx: WorkerContext) -> list[HistoryTurn]:
    """Derniers échanges récents de l'utilisateur ; liste vide si la lecture échoue."""
    settings = ctx.settings
    since = utcnow() - timedelta(hours=settings.CONVERSATION_CONTEXT_HOURS)
    try:
        history = await ctx.store.recent_history(
            user_hash, settings.CONVERSATION_CONTEXT_EXCHANGES, since
        )
    except Exception as exc:
        event_logger.emit(
            "conversation_history_failed",
            level=LogLevel.WARNING,
            message_id=wamid,
            detail={"error_type": type(exc).__name__},
        )
        return []
    event_logger.emit(
        "conversation_history_loaded", message_id=wamid, detail={"turns": len(history)}
    )
    return history


async def _save_conversation(
    wamid: str,
    user_hash: str,
    message_type: str,
    text: str | None,
    result: AgentState,
    ctx: WorkerContext,
) -> None:
    """Ajoute le message reçu et les réponses envoyées à l'historique (ADR-024).

    Rien n'est écrit après STOP, qui vient d'archiver l'historique. Un échec
    d'écriture est journalisé sans remettre en cause la réponse déjà envoyée.
    """
    if result.get("route") == Route.STOP:
        return
    voice = result.get("input_mode") == "voice"
    turns = [
        TurnRecord(
            wamid=wamid,
            role="user",
            # Note vocale : transcription d'origine, et traduction française du wolof
            text=(result.get("transcript") or "") if voice else (text or ""),
            message_type=message_type,
            language=result.get("detected_language"),
            text_fr=result.get("translation_fr"),
            channel="voice" if voice else "text",
        )
    ]
    turns += [
        TurnRecord(
            wamid=wamid,
            role="assistant",
            text=sent.text,
            reply_kind=sent.kind,
            language=sent.language or result.get("language"),
            text_fr=sent.text_fr,
            channel=sent.channel,
        )
        for sent in result.get("sent_texts", [])
    ]
    try:
        await ctx.store.save_turns(user_hash, turns)
    except Exception as exc:
        event_logger.emit(
            "conversation_save_failed",
            level=LogLevel.ERROR,
            message_id=wamid,
            detail={"error_type": type(exc).__name__, "turns": len(turns)},
        )
        return
    event_logger.emit("conversation_saved", message_id=wamid, detail={"turns": len(turns)})


async def _complete(
    wamid: str, user_hash: str, result: AgentState, ctx: WorkerContext, started: float
) -> None:
    """K8 : trace de la réponse, état final et nettoyage de Redis."""
    duration_ms = round((time.perf_counter() - started) * 1000, 1)
    usage = result.get("llm_usage", [])
    chunks = result.get("chunks", [])
    await ctx.store.save_trace(
        TraceRecord(
            wamid=wamid,
            language=result.get("language") or "fr,en",
            detected_language=result.get("detected_language"),
            reply_kind=result.get("reply_kind"),
            input_mode=result.get("input_mode"),
            intent=result.get("intent"),
            safety_flags=result.get("flags", []),
            chunk_ids=[chunk.chunk_id for chunk in chunks],
            scores=[round(chunk.score, 4) for chunk in chunks],
            # Haiku, Gemini ou les deux (ADR-026)
            model_id=", ".join(dict.fromkeys(call.model for call in usage)) or None,
            prompt_version=PROMPT_VERSION if usage else None,
            corpus_version=chunks[0].corpus_version if chunks else None,
            guardrail_passed=result.get("guardrail_passed"),
            input_tokens=sum(call.input_tokens for call in usage) if usage else None,
            output_tokens=sum(call.output_tokens for call in usage) if usage else None,
            duration_ms=duration_ms,
        )
    )

    send_error = result.get("send_error")
    state = MessageState.FAILED if send_error else MessageState.REPLIED
    if result.get("route") != Route.STOP:
        # Après STOP, le profil et les états de messages ont été supprimés
        error = f"whatsapp:{send_error}" if send_error else None
        await ctx.store.finish_message(wamid, state, error)
        await ctx.store.touch_profile(user_hash, result.get("detected_language"))
    for sent_id, media_id in result.get("uploaded_media", []):
        await remember_voice_media(ctx.redis, sent_id, media_id)
    await mark_message_done(ctx.redis, wamid)
    await delete_payload(ctx.redis, wamid)

    event_logger.emit(
        "message_completed",
        level=LogLevel.ERROR if send_error else LogLevel.INFO,
        message_id=wamid,
        duration_ms=duration_ms,
        detail={
            "user_hash": user_hash,
            "state": state.value,
            "route": str(result.get("route")),
            "reply_kind": result.get("reply_kind"),
            "sent": result.get("sent", []),
            "input_tokens": sum(call.input_tokens for call in usage),
            "output_tokens": sum(call.output_tokens for call in usage),
        },
    )


async def _fail(
    wamid: str,
    to_number: str,
    profile_language: str | None,
    result: AgentState,
    exc: Exception,
    ctx: WorkerContext,
) -> None:
    """Erreur imprévue : journalisation complète puis repli, si rien n'a été envoyé."""
    stacktrace = "".join(traceback.format_exception(exc))[-MAX_STACKTRACE_CHARS:]
    event_logger.emit(
        "worker_error",
        level=LogLevel.ERROR,
        message_id=wamid,
        detail={
            "error_type": type(exc).__name__,
            "error": str(exc)[:500],
            "stacktrace": stacktrace,
        },
    )
    if not result.get("sent"):
        language = result.get("language") or response_language(profile_language)
        fallback = StandardMessage.FALLBACK.value
        try:
            sent_id = await ctx.sender.send_text(
                to_number, render(StandardMessage.FALLBACK, language)
            )
        except Exception as send_exc:
            event_logger.emit(
                "whatsapp_failed",
                level=LogLevel.ERROR,
                message_id=wamid,
                detail={"kind": fallback, "error_type": type(send_exc).__name__},
            )
        else:
            event_logger.emit(
                "whatsapp_sent",
                message_id=wamid,
                detail={"kind": fallback, "sent_message_id": sent_id},
            )
            event_logger.emit("fallback_sent", message_id=wamid)

    for cleanup in (
        lambda: ctx.store.finish_message(wamid, MessageState.FAILED, type(exc).__name__),
        lambda: mark_message_done(ctx.redis, wamid),
        lambda: delete_payload(ctx.redis, wamid),
    ):
        try:
            await cleanup()
        except Exception as cleanup_exc:
            event_logger.emit(
                "worker_cleanup_failed",
                level=LogLevel.ERROR,
                message_id=wamid,
                detail={"error_type": type(cleanup_exc).__name__},
            )
