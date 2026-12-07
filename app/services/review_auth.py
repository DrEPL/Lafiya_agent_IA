"""Authentification des validateurs du corpus (ADR-027).

- Clé d'accès personnelle : 256 bits aléatoires, montrée une seule fois à sa
  création ; seul son SHA-256 est stocké. Une clé de cette entropie n'a pas
  besoin d'un hachage lent.
- Session dans Redis : review:session:{SHA-256 de l'identifiant}, 8 h. Le
  cookie porte l'identifiant ; Redis n'en garde que l'empreinte.
- Jeton anti-CSRF par session, renvoyé dans un cookie lisible par le front et
  attendu dans l'en-tête X-CSRF-Token des requêtes qui modifient quelque chose.
- Limite de tentatives : 5 échecs par adresse en 15 minutes.
"""

import hashlib
import hmac
import json
import secrets
from collections.abc import Awaitable
from dataclasses import asdict, dataclass
from typing import cast

import redis.asyncio as aioredis

from app.models.schemas import ReviewerRole

SESSION_PREFIX = "review:session:"
SESSION_TTL_SECONDS = 8 * 3600
LOGIN_FAILURES_PREFIX = "review:login_failures:"
MAX_LOGIN_FAILURES = 5
LOGIN_WINDOW_SECONDS = 15 * 60

# Les deux rôles décident ; les validations du responsable du projet restent
# marquées « à relire par le référent » (ADR-027)
DECIDING_ROLES = frozenset({ReviewerRole.MEDICAL_REFERENT, ReviewerRole.PROJECT_LEAD})


def generate_key() -> str:
    """Nouvelle clé d'accès, à remettre au validateur et jamais stockée."""
    return secrets.token_urlsafe(32)


def hash_key(key: str) -> str:
    """Empreinte stockée d'une clé d'accès."""
    return hashlib.sha256(key.strip().encode("utf-8")).hexdigest()


def same_token(expected: str, received: str | None) -> bool:
    """Comparaison en temps constant d'un jeton reçu."""
    return received is not None and hmac.compare_digest(expected, received)


@dataclass(frozen=True)
class ReviewSession:
    """Contenu d'une session ; le validateur est relu à chaque requête."""

    reviewer_id: str
    csrf_token: str


def _session_key(session_id: str) -> str:
    return SESSION_PREFIX + hashlib.sha256(session_id.encode("utf-8")).hexdigest()


async def open_session(redis: aioredis.Redis, reviewer_id: str) -> tuple[str, ReviewSession]:
    """Crée une session et retourne son identifiant (pour le cookie) et son contenu."""
    session_id = secrets.token_urlsafe(32)
    session = ReviewSession(reviewer_id=reviewer_id, csrf_token=secrets.token_urlsafe(32))
    await redis.set(_session_key(session_id), json.dumps(asdict(session)), ex=SESSION_TTL_SECONDS)
    return session_id, session


async def read_session(redis: aioredis.Redis, session_id: str) -> ReviewSession | None:
    """Session ouverte, ou None si elle a expiré, a été fermée ou n'existe pas."""
    raw = await redis.get(_session_key(session_id))
    if raw is None:
        return None
    try:
        return ReviewSession(**json.loads(raw))
    except (TypeError, ValueError):
        return None


async def close_session(redis: aioredis.Redis, session_id: str) -> None:
    await redis.delete(_session_key(session_id))


def _failures_key(client_address: str) -> str:
    return LOGIN_FAILURES_PREFIX + hashlib.sha256(client_address.encode("utf-8")).hexdigest()


async def login_blocked(redis: aioredis.Redis, client_address: str) -> bool:
    """Vrai si cette adresse a atteint la limite d'échecs de connexion."""
    raw = await redis.get(_failures_key(client_address))
    return raw is not None and int(raw) >= MAX_LOGIN_FAILURES


async def record_login_failure(redis: aioredis.Redis, client_address: str) -> None:
    """Compte un échec ; le compteur expire LOGIN_WINDOW_SECONDS après le premier."""
    key = _failures_key(client_address)
    # Les annotations de redis-py donnent int à incr ; le client asynchrone renvoie une coroutine
    if await cast(Awaitable[int], redis.incr(key)) == 1:
        await redis.expire(key, LOGIN_WINDOW_SECONDS)


async def clear_login_failures(redis: aioredis.Redis, client_address: str) -> None:
    await redis.delete(_failures_key(client_address))
