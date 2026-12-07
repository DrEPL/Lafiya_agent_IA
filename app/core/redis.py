"""Client Redis, déduplication des messages et dépôt temporaire de leur contenu.

Conformité CDC :
- Déduplication par clé dedup:{wamid} posée en SET NX EX, avec un état
  "processing" puis "done", TTL d'au moins 7 jours (§5.3, ADR-003).
- Si la mise en file échoue, la clé est supprimée pour que le renvoi de
  Meta soit traité (§5.3).
- Le texte et le numéro ne passent pas dans les arguments de la tâche
  Taskiq (§5.2, §10.4) : le webhook les dépose sous payload:{wamid} avec un
  TTL court, le worker les relit puis les supprime après l'envoi (ADR-019).
  Ce contenu n'est jamais écrit dans MongoDB ni dans les logs.
- Un verrou par utilisateur pseudonyme séquence ses messages dans le worker
  (§5.6).
- Note vocale envoyée (ADR-025) : voice_media:{wamid envoyé} garde
  l'identifiant du média déposé chez Meta, supprimé à la réception du statut
  « delivered », « read » ou « failed ».
"""

import json
from enum import StrEnum
from typing import Any

import redis.asyncio as aioredis
from redis.asyncio.lock import Lock
from redis.exceptions import LockError

DEDUP_PREFIX = "dedup:"
PAYLOAD_PREFIX = "payload:"
USER_LOCK_PREFIX = "lock:user:"
VOICE_MEDIA_PREFIX = "voice_media:"
# Meta supprime de lui-même un média déposé au bout de 30 jours
VOICE_MEDIA_TTL_SECONDS = 30 * 24 * 3600

# Verrou par utilisateur (§5.6) : il expire seul si le worker s'arrête en
# cours de traitement ; au-delà de l'attente, le message est traité sans verrou.
USER_LOCK_TTL_SECONDS = 180
USER_LOCK_WAIT_SECONDS = 60


class DedupState(StrEnum):
    PROCESSING = "processing"
    DONE = "done"


def create_redis_client(url: str) -> aioredis.Redis:
    """Crée un client Redis asynchrone réutilisé par tout le processus."""
    return aioredis.from_url(url, decode_responses=True, socket_timeout=5.0)


def dedup_key(wamid: str) -> str:
    return f"{DEDUP_PREFIX}{wamid}"


def payload_key(wamid: str) -> str:
    return f"{PAYLOAD_PREFIX}{wamid}"


async def claim_message(redis: aioredis.Redis, wamid: str, ttl_seconds: int) -> bool:
    """Réserve un message pour traitement (SET NX EX).

    Returns:
        True si le message est nouveau, False s'il a déjà été reçu.
    """
    created = await redis.set(dedup_key(wamid), DedupState.PROCESSING, nx=True, ex=ttl_seconds)
    return bool(created)


async def mark_message_done(redis: aioredis.Redis, wamid: str) -> None:
    """Passe la clé de déduplication à "done" en conservant son TTL (worker)."""
    await redis.set(dedup_key(wamid), DedupState.DONE, xx=True, keepttl=True)


async def release_message(redis: aioredis.Redis, wamid: str) -> None:
    """Supprime la réservation et le contenu déposé, pour accepter un renvoi."""
    await redis.delete(dedup_key(wamid), payload_key(wamid))


async def store_payload(
    redis: aioredis.Redis, wamid: str, payload: dict[str, Any], ttl_seconds: int
) -> None:
    """Dépose le contenu d'un message (texte, numéro) pour le worker."""
    await redis.set(payload_key(wamid), json.dumps(payload, ensure_ascii=False), ex=ttl_seconds)


async def load_payload(redis: aioredis.Redis, wamid: str) -> dict[str, Any] | None:
    """Relit le contenu déposé ; None s'il a expiré ou n'existe pas."""
    raw = await redis.get(payload_key(wamid))
    if raw is None:
        return None
    return json.loads(raw)


async def delete_payload(redis: aioredis.Redis, wamid: str) -> None:
    """Supprime le contenu déposé, une fois la réponse envoyée."""
    await redis.delete(payload_key(wamid))


def user_lock_key(user_hash: str) -> str:
    return f"{USER_LOCK_PREFIX}{user_hash}"


async def acquire_user_lock(redis: aioredis.Redis, user_hash: str) -> Lock | None:
    """Attend le verrou de l'utilisateur, pour répondre à ses messages dans l'ordre.

    Returns:
        Le verrou acquis, ou None si l'attente a dépassé USER_LOCK_WAIT_SECONDS.
    """
    lock = redis.lock(
        user_lock_key(user_hash),
        timeout=USER_LOCK_TTL_SECONDS,
        blocking_timeout=USER_LOCK_WAIT_SECONDS,
    )
    return lock if await lock.acquire() else None


async def release_user_lock(lock: Lock) -> None:
    """Libère le verrou ; sans effet s'il a déjà expiré."""
    try:
        await lock.release()
    except LockError:
        pass


def voice_media_key(sent_wamid: str) -> str:
    return f"{VOICE_MEDIA_PREFIX}{sent_wamid}"


async def remember_voice_media(redis: aioredis.Redis, sent_wamid: str, media_id: str) -> None:
    """Note le média d'une note vocale envoyée, à supprimer une fois remise."""
    await redis.set(voice_media_key(sent_wamid), media_id, ex=VOICE_MEDIA_TTL_SECONDS)


async def take_voice_media(redis: aioredis.Redis, sent_wamid: str) -> str | None:
    """Retire et renvoie le média d'une note vocale envoyée, s'il est connu."""
    key = voice_media_key(sent_wamid)
    media_id = await redis.get(key)
    if media_id is None:
        return None
    await redis.delete(key)
    return media_id.decode() if isinstance(media_id, bytes) else str(media_id)
