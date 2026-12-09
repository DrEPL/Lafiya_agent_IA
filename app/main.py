"""Point d'entrée principal de l'application FastAPI Lafiya (processus Web).

Gère le cycle de vie applicatif (lifespan) :
- Initialisation de la connexion MongoDB et de l'ODM Beanie.
- Client Redis partagé (déduplication, contenu des messages) et démarrage
  du broker Taskiq côté client (mise en file).
- Buffer de logs MongoDB (CDC §9.4) et middleware de requêtes (§9.5).
- Fermeture propre des connexions à l'arrêt, logs restants écrits.
"""

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.health import router as health_router
from app.api.webhook import router as webhook_router
from app.core.config import get_settings
from app.core.database import init_database
from app.core.logging import event_logger
from app.core.middleware import RequestLoggingMiddleware, SecurityHeadersMiddleware
from app.core.redis import create_redis_client
from app.models.schemas import LogSource
from app.tasks.broker import broker

logger = logging.getLogger("lafiya.main")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """Gestionnaire de cycle de vie (démarrage et arrêt)."""
    settings = get_settings()
    logger.info("Démarrage de Lafiya Web API (env: %s)...", settings.ENVIRONMENT)

    # MongoDB + Beanie 2.x (client asynchrone PyMongo, CDC §8.1)
    mongo_client = await init_database(settings)
    event_logger.start(LogSource.WEBHOOK)

    app.state.redis = create_redis_client(settings.REDIS_URL)
    if not broker.is_worker_process:
        await broker.startup()
    logger.info("MongoDB, Redis et broker Taskiq initialisés.")

    yield

    # Arrêt propre
    if not broker.is_worker_process:
        await broker.shutdown()
    await app.state.redis.aclose()
    await event_logger.stop()
    await mongo_client.close()
    logger.info("Arrêt de Lafiya Web API : connexions fermées.")


settings = get_settings()

app = FastAPI(
    title="Lafiya Agent IA",
    description=(
        "Assistant WhatsApp d'information et d'orientation sur le diabète et l'hypertension"
    ),
    version="0.1.0",
    docs_url="/docs" if settings.DEBUG else None,
    redoc_url="/redoc" if settings.DEBUG else None,
    lifespan=lifespan,
)

app.add_middleware(RequestLoggingMiddleware)
app.add_middleware(SecurityHeadersMiddleware)

# Inclusion des routeurs
app.include_router(health_router)
app.include_router(webhook_router)


@app.get("/")
async def root() -> dict[str, str]:
    """Point d'accueil par défaut de l'API."""
    return {
        "app": "Lafiya Agent IA",
        "status": "running",
        "description": "Prévention et information sur le diabète et l'hypertension artérielle",
    }
