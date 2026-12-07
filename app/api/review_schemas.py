"""Schémas JSON de l'API de validation du corpus (ADR-027).

Le front Next.js (frontend/lib/schemas.ts) reprend ces schémas avec zod.
"""

from pydantic import BaseModel, Field

from app.models.schemas import ReviewerRole


class LoginRequest(BaseModel):
    key: str = Field(min_length=1, max_length=200)


class ReviewerOut(BaseModel):
    """Validateur connecté."""

    id: str
    display_name: str
    role: ReviewerRole
    can_decide: bool
