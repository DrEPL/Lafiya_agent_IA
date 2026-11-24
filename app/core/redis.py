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
"""

import json
from enum import StrEnum
from typing import Any

import redis.asyncio as aioredis

DEDUP_PREFIX = "dedup:"
PAYLOAD_PREFIX = "payload:"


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
