"""Connexion MongoDB et initialisation de Beanie, partagées par le web et le worker.

Conformité CDC (§8.1) : Beanie ≥ 2 sur l'API asynchrone de PyMongo,
initialisé au démarrage du processus Web (lifespan) et du Worker.
"""

from collections.abc import Sequence

from beanie import Document, init_beanie
from pymongo import AsyncMongoClient

from app.core.config import Settings
from app.models.schemas import (
    AnswerTrace,
    ConversationTurn,
    DocumentReview,
    EmergencyContact,
    HealthFacility,
    InboundMessage,
    IngestionRun,
    LogEntry,
    SourceDocument,
    UserProfile,
)

DOCUMENT_MODELS = [
    LogEntry,
    InboundMessage,
    UserProfile,
    HealthFacility,
    EmergencyContact,
    AnswerTrace,
    ConversationTurn,
    SourceDocument,
    DocumentReview,
    IngestionRun,
]


async def init_database(
    settings: Settings, document_models: Sequence[type[Document]] = DOCUMENT_MODELS
) -> AsyncMongoClient:
    """Ouvre la connexion MongoDB et initialise Beanie.

    Args:
        settings: Configuration de l'application.
        document_models: Modèles à initialiser ; ceux du web et du worker par
            défaut, ceux de la validation pour app.review_main (ADR-027).

    Returns:
        Le client MongoDB, à fermer à l'arrêt du processus.
    """
    client: AsyncMongoClient = AsyncMongoClient(settings.MONGODB_URI)
    await init_beanie(database=client[settings.MONGODB_DB], document_models=list(document_models))
    return client
