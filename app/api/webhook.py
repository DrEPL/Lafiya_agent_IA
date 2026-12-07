"""Webhook WhatsApp Cloud API : vérification Meta et réception des messages.

Conformité CDC (§2.3 W1 à W5, §5) :
- GET /webhook : vérification de l'abonnement par Meta (hub.mode,
  hub.verify_token, hub.challenge).
- POST /webhook : lecture du corps brut, signature HMAC SHA-256 comparée en
  temps constant (403 si invalide), extraction des messages, contrôle
  anti-rejeu, déduplication Redis (SET NX EX), dépôt du contenu dans Redis,
  mise en file Taskiq, puis 200 OK.
- Si la mise en file échoue : clé supprimée et réponse 500, pour que Meta
  renvoie le webhook (§5.3).
- Chaque étape émet un événement corrélé par le wamid (§9.6), sans texte ni
  numéro en clair (§9.8).
"""

import hmac
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated, Any

import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import PlainTextResponse
from taskiq.kicker import AsyncKicker

from app.core.config import Settings, get_settings
from app.core.logging import event_logger
from app.core.redis import claim_message, release_message, store_payload, take_voice_media
from app.core.security import hash_phone_number, verify_whatsapp_signature
from app.models.schemas import LogLevel, utcnow
from app.services.whatsapp import IncomingMessage, ParsedWebhook, parse_webhook
from app.tasks.broker import DELETE_VOICE_MEDIA_TASK, PROCESS_MESSAGE_TASK, broker

router = APIRouter(tags=["Webhook WhatsApp"])

GET_ENDPOINT = "GET /webhook"
POST_ENDPOINT = "POST /webhook"

# (wamid, user_hash, message_type) -> mise en file
Enqueuer = Callable[[str, str, str], Awaitable[None]]
# media_id -> mise en file de sa suppression chez Meta (ADR-025)
MediaDeleter = Callable[[str], Awaitable[None]]
# Statuts après lesquels le média d'une note vocale envoyée n'est plus utile
MEDIA_RELEASE_STATUSES = frozenset({"delivered", "read", "played", "failed"})


def get_redis(request: Request) -> aioredis.Redis:
    """Client Redis du processus, créé dans le lifespan."""
    return request.app.state.redis


async def _enqueue_process_message(wamid: str, user_hash: str, message_type: str) -> None:
    # Tâche désignée par son nom : le processus Web n'importe pas l'agent
    kicker: AsyncKicker[Any, None] = AsyncKicker(
        task_name=PROCESS_MESSAGE_TASK, broker=broker, labels={}
    )
    await kicker.kiq(wamid=wamid, user_hash=user_hash, message_type=message_type)


def get_enqueuer() -> Enqueuer:
    """Fonction de mise en file Taskiq (remplaçable dans les tests)."""
    return _enqueue_process_message


async def _enqueue_media_deletion(media_id: str) -> None:
    kicker: AsyncKicker[Any, None] = AsyncKicker(
        task_name=DELETE_VOICE_MEDIA_TASK, broker=broker, labels={}
    )
    await kicker.kiq(media_id=media_id)


def get_media_deleter() -> MediaDeleter:
    """Mise en file de la suppression d'un média (remplaçable dans les tests)."""
    return _enqueue_media_deletion


SettingsDep = Annotated[Settings, Depends(get_settings)]


@router.get(
    "/webhook",
    response_class=PlainTextResponse,
    responses={403: {"description": "Jeton de vérification invalide"}},
)
async def verify_webhook(
    settings: SettingsDep,
    mode: Annotated[str | None, Query(alias="hub.mode")] = None,
    verify_token: Annotated[str | None, Query(alias="hub.verify_token")] = None,
    challenge: Annotated[str | None, Query(alias="hub.challenge")] = None,
) -> PlainTextResponse:
    """Répond au défi de vérification envoyé par Meta lors de l'abonnement.

    Returns:
        hub.challenge en texte brut si hub.mode vaut "subscribe" et que le
        jeton correspond à WHATSAPP_VERIFY_TOKEN ; sinon 403.
    """
    expected = settings.WHATSAPP_VERIFY_TOKEN
    token_ok = bool(expected and verify_token) and hmac.compare_digest(
        (verify_token or "").encode("utf-8"), expected.encode("utf-8")
    )
    if mode == "subscribe" and token_ok and challenge is not None:
        event_logger.emit("webhook_verified", endpoint=GET_ENDPOINT, status_code=200)
        return PlainTextResponse(challenge)

    event_logger.emit(
        "webhook_verification_failed",
        level=LogLevel.WARNING,
        endpoint=GET_ENDPOINT,
        status_code=403,
        detail={"mode": mode, "token_configured": bool(expected)},
    )
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Verification failed")


@router.post(
    "/webhook",
    responses={
        400: {"description": "Corps JSON illisible"},
        403: {"description": "Signature X-Hub-Signature-256 absente ou invalide"},
        500: {"description": "Mise en file impossible : Meta renverra le webhook"},
    },
)
async def receive_webhook(
    request: Request,
    settings: SettingsDep,
    redis: Annotated[aioredis.Redis, Depends(get_redis)],
    enqueue: Annotated[Enqueuer, Depends(get_enqueuer)],
    delete_media: Annotated[MediaDeleter, Depends(get_media_deleter)],
) -> dict[str, str]:
    """Reçoit les événements WhatsApp et met les messages en file.

    Returns:
        {"status": "ok"} dès que les messages sont en file, doublons compris.
    """
    body = await request.body()  # W1 : corps brut, nécessaire à la signature
    received_at = utcnow()
    size = {"size_bytes": len(body)}

    # W2 : signature. Sans secret configuré, tout est refusé.
    signature = request.headers.get("X-Hub-Signature-256")
    secret = settings.WHATSAPP_APP_SECRET
    if not secret or not verify_whatsapp_signature(body, signature, secret):
        event_logger.emit(
            "webhook_received", endpoint=POST_ENDPOINT, timestamp=received_at, detail=size
        )
        event_logger.emit(
            "signature_failed",
            level=LogLevel.WARNING,
            endpoint=POST_ENDPOINT,
            status_code=403,
            detail={"reason": "invalid_signature" if secret else "app_secret_missing"},
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid signature")
    verified_at = utcnow()

    # W3 : extraction
    try:
        payload = json.loads(body)
    except ValueError as exc:
        _log_reception(None, received_at, verified_at, size)
        event_logger.emit(
            "webhook_invalid_json", level=LogLevel.WARNING, endpoint=POST_ENDPOINT, status_code=400
        )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON") from exc

    parsed = parse_webhook(payload)
    counts = {
        "messages": len(parsed.messages),
        "statuses": len(parsed.statuses),
        "reactions": len(parsed.reactions),
        "skipped": parsed.skipped,
    }
    # W1 à W3 sont journalisés une fois par message, avec son wamid, pour
    # que chaque timeline soit complète (§9.6) ; sans message, sans wamid.
    for wamid in [m.wamid for m in parsed.messages] or [None]:
        _log_reception(wamid, received_at, verified_at, size)
        event_logger.emit("webhook_parsed", message_id=wamid, endpoint=POST_ENDPOINT, detail=counts)
    if parsed.messages:
        # Corrélation de la requête HTTP avec le premier message (§9.5)
        request.state.message_id = parsed.messages[0].wamid
    _log_statuses_and_reactions(parsed)
    await _release_voice_media(parsed, redis, delete_media)

    # W4 et W5 : déduplication puis mise en file, message par message
    all_queued = True
    for message in parsed.messages:
        if not await _queue_message(message, settings, redis, enqueue):
            all_queued = False

    if not all_queued:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Queue error")
    return {"status": "ok"}


def _log_reception(
    wamid: str | None, received_at: datetime, verified_at: datetime, size: dict[str, int]
) -> None:
    """Émet webhook_received et signature_verified à leur heure réelle."""
    event_logger.emit(
        "webhook_received",
        message_id=wamid,
        endpoint=POST_ENDPOINT,
        timestamp=received_at,
        detail=size,
    )
    event_logger.emit(
        "signature_verified", message_id=wamid, endpoint=POST_ENDPOINT, timestamp=verified_at
    )


async def _release_voice_media(
    parsed: ParsedWebhook, redis: aioredis.Redis, delete_media: MediaDeleter
) -> None:
    """Fait supprimer chez Meta le média d'une note vocale remise (ADR-025).

    Un échec est journalisé sans faire échouer le webhook : Meta supprime de
    lui-même le média au bout de 30 jours.
    """
    for update in parsed.statuses:
        if not update.wamid or update.status not in MEDIA_RELEASE_STATUSES:
            continue
        try:
            media_id = await take_voice_media(redis, update.wamid)
            if media_id is not None:
                await delete_media(media_id)
        except Exception as exc:
            event_logger.emit(
                "voice_media_release_failed",
                level=LogLevel.WARNING,
                message_id=update.wamid,
                endpoint=POST_ENDPOINT,
                detail={"error_type": type(exc).__name__},
            )
            continue
        if media_id is not None:
            event_logger.emit(
                "voice_media_release_queued",
                message_id=update.wamid,
                endpoint=POST_ENDPOINT,
                detail={"status": update.status},
            )


def _log_statuses_and_reactions(parsed: ParsedWebhook) -> None:
    """Journalise statuts et réactions, qui ne sont pas des questions (§2.2)."""
    for update in parsed.statuses:
        failed = update.status == "failed"
        event_logger.emit(
            "whatsapp_status_failed" if failed else "whatsapp_status",
            level=LogLevel.ERROR if failed else LogLevel.INFO,
            message_id=update.wamid,
            endpoint=POST_ENDPOINT,
            detail={"status": update.status, "error_codes": list(update.error_codes)},
        )
    for reaction in parsed.reactions:
        event_logger.emit(
            "reaction_received",
            message_id=reaction.wamid,
            endpoint=POST_ENDPOINT,
            detail={"target_message_id": reaction.target_wamid},
        )


async def _queue_message(
    message: IncomingMessage,
    settings: Settings,
    redis: aioredis.Redis,
    enqueue: Enqueuer,
) -> bool:
    """Déduplique puis met en file un message.

    Returns:
        False si la mise en file a échoué et que Meta doit renvoyer le
        webhook ; True sinon (message en file, doublon ou événement trop ancien).
    """
    wamid = message.wamid

    # Anti-rejeu (§5.7) : seuil aligné sur la fenêtre de renvoi de Meta
    if message.timestamp is not None:
        age = (datetime.now(UTC) - message.timestamp).total_seconds()
        if age > settings.WEBHOOK_MAX_AGE_SECONDS:
            event_logger.emit(
                "stale_event_ignored",
                level=LogLevel.WARNING,
                message_id=wamid,
                endpoint=POST_ENDPOINT,
                detail={"age_seconds": int(age)},
            )
            return True

    user_hash = hash_phone_number(message.from_number, settings.USER_HASH_SECRET)
    try:
        is_new = await claim_message(redis, wamid, settings.DEDUP_TTL_SECONDS)
    except Exception as exc:
        _log_queue_failure(wamid, user_hash, "dedup", exc)
        return False

    if not is_new:
        event_logger.emit(
            "duplicate_detected",
            message_id=wamid,
            endpoint=POST_ENDPOINT,
            detail={"user_hash": user_hash},
        )
        return True

    content: dict[str, Any] = {
        "from_number": message.from_number,
        "message_type": message.message_type,
        "text": message.text,
        "reply_id": message.reply_id,
        "timestamp": message.timestamp.isoformat() if message.timestamp else None,
        # Note vocale (ADR-025) : seulement l'identifiant du média, jamais l'audio
        "media_id": message.media_id,
        "media_mime": message.media_mime,
    }
    try:
        await store_payload(redis, wamid, content, settings.PAYLOAD_TTL_SECONDS)
        await enqueue(wamid, user_hash, message.message_type)
    except Exception as exc:
        try:
            await release_message(redis, wamid)
        except Exception as release_exc:
            _log_queue_failure(wamid, user_hash, "release", release_exc)
        _log_queue_failure(wamid, user_hash, "enqueue", exc)
        return False

    event_logger.emit(
        "message_queued",
        message_id=wamid,
        endpoint=POST_ENDPOINT,
        detail={
            "user_hash": user_hash,
            "message_type": message.message_type,
            "wamid_generated": message.wamid_generated,
        },
    )
    return True


def _log_queue_failure(wamid: str, user_hash: str, step: str, exc: Exception) -> None:
    event_logger.emit(
        "message_queue_failed",
        level=LogLevel.ERROR,
        message_id=wamid,
        endpoint=POST_ENDPOINT,
        detail={
            "user_hash": user_hash,
            "step": step,
            "error_type": type(exc).__name__,
            "error": str(exc)[:300],
        },
    )
