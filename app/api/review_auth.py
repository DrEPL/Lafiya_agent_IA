"""Connexion des validateurs du corpus (ADR-027).

POST /api/review/auth/login   identifiant et mot de passe -> cookies de session et CSRF
POST /api/review/auth/logout  ferme la session (jeton CSRF exigé)
GET  /api/review/auth/me      validateur connecté

Journal : review_login et review_login_failed, sans mot de passe, identifiant ni adresse.
"""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from app.api.review_deps import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    CsrfReviewer,
    CurrentReviewer,
    DirectoryDep,
    RedisDep,
    client_address,
)
from app.api.review_schemas import LoginRequest, ReviewerOut
from app.core.config import Settings, get_settings
from app.core.logging import event_logger
from app.models.schemas import LogLevel, Reviewer
from app.services.review_auth import (
    DECIDING_ROLES,
    SESSION_TTL_SECONDS,
    clear_login_failures,
    close_session,
    login_blocked,
    normalize_username,
    open_session,
    record_login_failure,
    verify_password,
)

router = APIRouter(prefix="/api/review/auth", tags=["validation"])

SettingsDep = Annotated[Settings, Depends(get_settings)]


def reviewer_out(reviewer: Reviewer) -> ReviewerOut:
    return ReviewerOut(
        id=str(reviewer.id),
        username=reviewer.username,
        display_name=reviewer.display_name,
        role=reviewer.role,
        can_decide=reviewer.role in DECIDING_ROLES,
    )


def _set_cookies(response: Response, session_id: str, csrf_token: str, secure: bool) -> None:
    # Chemin « / » : proxy.ts de Next.js lit la présence du cookie de session
    for name, value, httponly in (
        (SESSION_COOKIE, session_id, True),
        # Lisible par axios, qui le renvoie dans l'en-tête X-CSRF-Token
        (CSRF_COOKIE, csrf_token, False),
    ):
        response.set_cookie(
            name,
            value,
            max_age=SESSION_TTL_SECONDS,
            path="/",
            secure=secure,
            httponly=httponly,
            samesite="strict",
        )


@router.post("/login")
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    redis: RedisDep,
    directory: DirectoryDep,
    settings: SettingsDep,
) -> ReviewerOut:
    """Ouvre une session si l'identifiant et le mot de passe correspondent."""
    address = client_address(request)
    if await login_blocked(redis, address):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Trop de tentatives : réessayez dans 15 minutes.",
        )
    reviewer = await directory.by_username(normalize_username(body.username))
    stored = reviewer.password_hash if reviewer is not None else None
    # scrypt coûte environ 0,7 s : hors de la boucle d'événements
    valid = await asyncio.to_thread(verify_password, body.password, stored)
    if reviewer is None or not reviewer.active or not valid:
        await record_login_failure(redis, address)
        event_logger.emit("review_login_failed", level=LogLevel.WARNING)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Identifiant ou mot de passe incorrect.")

    await clear_login_failures(redis, address)
    await directory.record_login(reviewer)
    session_id, session = await open_session(redis, str(reviewer.id))
    _set_cookies(
        response, session_id, session.csrf_token, secure=settings.ENVIRONMENT != "development"
    )
    event_logger.emit("review_login", detail={"reviewer_id": str(reviewer.id)})
    return reviewer_out(reviewer)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(context: CsrfReviewer, redis: RedisDep, response: Response) -> None:
    """Ferme la session en cours et efface les cookies."""
    await close_session(redis, context.session_id)
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")


@router.get("/me")
async def me(context: CurrentReviewer) -> ReviewerOut:
    """Validateur connecté."""
    return reviewer_out(context.reviewer)
