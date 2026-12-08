"""Application FastAPI de validation des documents du corpus (ADR-027).

Distincte de l'application du webhook (app.main) : elle écoute sur son propre
port, que le tunnel public du webhook n'expose pas, et le front Next.js
(frontend/) l'atteint par une réécriture de /api/review. Elle n'utilise ni le
broker Taskiq ni le webhook.

Lancement en développement :
    .venv\\Scripts\\python.exe -m uvicorn app.review_main:app --port 8001
"""

import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.review import router as review_router
from app.api.review_auth import router as review_auth_router
from app.core.config import get_settings
from app.core.database import init_database
from app.core.logging import event_logger
from app.core.middleware import RequestLoggingMiddleware
from app.core.redis import create_redis_client
from app.models.schemas import DocumentReview, LogEntry, LogSource, Reviewer, SourceDocument
from app.services.qdrant import create_qdrant_client
from app.services.review_auth import prepare_password_hashing

logger = logging.getLogger("lafiya.review")

REVIEW_MODELS = [SourceDocument, DocumentReview, Reviewer, LogEntry]


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """Connexions MongoDB, Redis et Qdrant, buffer de logs (source « review »)."""
    settings = get_settings()
    logger.info("Démarrage de l'API de validation (env: %s)...", settings.ENVIRONMENT)
    mongo_client = await init_database(settings, REVIEW_MODELS)
    event_logger.start(LogSource.REVIEW)
    app.state.redis = create_redis_client(settings.REDIS_URL)
    app.state.qdrant = create_qdrant_client(settings)
    await asyncio.to_thread(prepare_password_hashing)

    yield

    await app.state.qdrant.close()
    await app.state.redis.aclose()
    await event_logger.stop()
    await mongo_client.close()
    logger.info("Arrêt de l'API de validation : connexions fermées.")


settings = get_settings()

app = FastAPI(
    title="Lafiya, validation du corpus",
    description="API de relecture et de validation des documents du corpus RAG",
    version="0.1.0",
    docs_url="/docs" if settings.DEBUG else None,
    redoc_url="/redoc" if settings.DEBUG else None,
    openapi_url="/openapi.json" if settings.DEBUG else None,
    lifespan=lifespan,
)

app.add_middleware(RequestLoggingMiddleware)
app.include_router(review_auth_router)
app.include_router(review_router)
