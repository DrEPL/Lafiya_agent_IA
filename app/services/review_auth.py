"""Authentification des validateurs du corpus (ADR-027).

- Identifiant et mot de passe : le mot de passe est haché par scrypt (bibliothèque
  standard), avec un sel par compte et les réglages minimaux de l'OWASP
  (N = 2^17, r = 8, p = 1). Les réglages sont stockés avec l'empreinte : les
  changer plus tard ne casse pas les mots de passe existants.
- Session dans Redis : review:session:{SHA-256 de l'identifiant}, 8 h. Le
  cookie porte l'identifiant ; Redis n'en garde que l'empreinte.
- Jeton anti-CSRF par session, renvoyé dans un cookie lisible par le front et
  attendu dans l'en-tête X-CSRF-Token des requêtes qui modifient quelque chose.
- Limite de tentatives : 5 échecs par adresse en 15 minutes.
"""

import base64
import functools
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


MIN_PASSWORD_LENGTH = 10
MAX_PASSWORD_LENGTH = 200
SCRYPT_N = 2**17
SCRYPT_R = 8
SCRYPT_P = 1
_SCRYPT_DKLEN = 32
_SCRYPT_MAXMEM = 256 * 1024 * 1024
_HASH_SCHEME = "scrypt"


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        dklen=_SCRYPT_DKLEN,
        maxmem=_SCRYPT_MAXMEM,
    )


def hash_password(password: str) -> str:
    """Empreinte stockée : « scrypt$N$r$p$sel$empreinte » (base64 URL)."""
    salt = secrets.token_bytes(16)
    digest = _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    encode = base64.urlsafe_b64encode
    return "$".join(
        [
            _HASH_SCHEME,
            str(SCRYPT_N),
            str(SCRYPT_R),
            str(SCRYPT_P),
            encode(salt).decode(),
            encode(digest).decode(),
        ]
    )


def verify_password(password: str, stored: str | None) -> bool:
    """Vrai si le mot de passe correspond à l'empreinte, en temps constant.

    Sans empreinte (compte inconnu ou sans mot de passe), le calcul a quand même
    lieu sur une empreinte factice : la durée ne révèle pas si le compte existe.
    """
    try:
        scheme, n, r, p, salt, digest = (stored or _dummy_hash()).split("$")
        if scheme != _HASH_SCHEME:
            return False
        expected = base64.urlsafe_b64decode(digest)
        computed = _scrypt(password, base64.urlsafe_b64decode(salt), int(n), int(r), int(p))
    except (ValueError, TypeError):
        return False
    return stored is not None and hmac.compare_digest(computed, expected)


def password_problem(password: str) -> str | None:
    """Raison du refus d'un nouveau mot de passe, ou None s'il convient."""
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"Le mot de passe doit compter au moins {MIN_PASSWORD_LENGTH} caractères."
    if len(password) > MAX_PASSWORD_LENGTH:
        return f"Le mot de passe doit compter au plus {MAX_PASSWORD_LENGTH} caractères."
    return None


def normalize_username(username: str) -> str:
    """Identifiant comparé sans espaces autour ni majuscules."""
    return username.strip().lower()


@functools.cache
def _dummy_hash() -> str:
    """Empreinte factice, calculée au premier besoin : même coût qu'une vraie."""
    return hash_password(secrets.token_urlsafe(16))


def prepare_password_hashing() -> None:
    """Calcule l'empreinte factice d'avance (démarrage de l'API) : sans cela, la
    première tentative sur un compte inconnu durerait deux fois plus longtemps."""
    _dummy_hash()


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
