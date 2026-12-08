"""Dépendances de l'API de validation (ADR-027) : Redis, Qdrant, stockage, session, CSRF."""

from dataclasses import dataclass
from typing import Annotated

import redis.asyncio as aioredis
from beanie import PydanticObjectId
from bson.errors import InvalidId
from fastapi import Depends, HTTPException, Request, status
from qdrant_client import AsyncQdrantClient

from app.models.schemas import Reviewer, utcnow
from app.services.review import MongoReviewStore, ReviewStore
from app.services.review_auth import ReviewSession, close_session, read_session, same_token

SESSION_COOKIE = "review_session"
CSRF_COOKIE = "review_csrf"
CSRF_HEADER = "X-CSRF-Token"


def get_redis(request: Request) -> aioredis.Redis:
    """Client Redis partagé, créé dans le lifespan de app.review_main."""
    return request.app.state.redis


def get_qdrant(request: Request) -> AsyncQdrantClient:
    """Client Qdrant partagé, créé dans le lifespan de app.review_main."""
    return request.app.state.qdrant


def get_store() -> ReviewStore:
    return MongoReviewStore()


class ReviewerDirectory:
    """Accès aux comptes des validateurs (collection reviewers)."""

    async def by_username(self, username: str) -> Reviewer | None:
        return await Reviewer.find_one(Reviewer.username == username)

    async def by_id(self, reviewer_id: str) -> Reviewer | None:
        try:
            return await Reviewer.get(PydanticObjectId(reviewer_id))
        except InvalidId:
            return None

    async def record_login(self, reviewer: Reviewer) -> None:
        reviewer.last_login_at = utcnow()
        await reviewer.save()


def get_directory() -> ReviewerDirectory:
    return ReviewerDirectory()


RedisDep = Annotated[aioredis.Redis, Depends(get_redis)]
DirectoryDep = Annotated[ReviewerDirectory, Depends(get_directory)]
QdrantDep = Annotated[AsyncQdrantClient, Depends(get_qdrant)]
StoreDep = Annotated[ReviewStore, Depends(get_store)]


@dataclass(frozen=True)
class ReviewerContext:
    """Validateur authentifié et sa session."""

    reviewer: Reviewer
    session_id: str
    session: ReviewSession

    @property
    def reviewer_id(self) -> str:
        return str(self.reviewer.id)


def client_address(request: Request) -> str:
    """Adresse du client, pour la limite de tentatives.

    L'API n'est joignable que par la réécriture de Next.js (port non exposé).
    Next.js transmet X-Forwarded-For sans y ajouter d'adresse. Le proxy placé
    devant lui ajoute l'adresse qu'il voit en fin de liste : la dernière
    adresse est donc la seule fiable, les précédentes viennent du client et
    peuvent être inventées. Sans proxy devant Next.js, l'en-tête manque et
    l'adresse vue est celle de Next.js : la limite devient commune (ADR-027).
    """
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        last = forwarded.split(",")[-1].strip()
        if last:
            return last
    return request.client.host if request.client else "unknown"


async def current_reviewer(
    request: Request, redis: RedisDep, directory: DirectoryDep
) -> ReviewerContext:
    """Validateur de la session en cours ; 401 sans session valide.

    Le compte est relu à chaque requête : un compte désactivé perd ses
    sessions ouvertes.
    """
    unauthorized = HTTPException(status.HTTP_401_UNAUTHORIZED, "Session absente ou expirée.")
    session_id = request.cookies.get(SESSION_COOKIE)
    if not session_id:
        raise unauthorized
    session = await read_session(redis, session_id)
    if session is None:
        raise unauthorized
    reviewer = await directory.by_id(session.reviewer_id)
    if reviewer is None or not reviewer.active:
        await close_session(redis, session_id)
        raise unauthorized
    return ReviewerContext(reviewer=reviewer, session_id=session_id, session=session)


CurrentReviewer = Annotated[ReviewerContext, Depends(current_reviewer)]


async def require_csrf(request: Request, context: CurrentReviewer) -> ReviewerContext:
    """Validateur authentifié dont la requête porte le jeton anti-CSRF de sa session."""
    if not same_token(context.session.csrf_token, request.headers.get(CSRF_HEADER)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Jeton anti-CSRF absent ou invalide.")
    return context


CsrfReviewer = Annotated[ReviewerContext, Depends(require_csrf)]
