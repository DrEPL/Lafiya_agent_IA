"""Module de configuration générale de l'application Lafiya.

Valide et charge les variables d'environnement via pydantic-settings
selon les spécifications du CDC (§11).
"""

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuration validée de l'application."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Environnement général
    ENVIRONMENT: Literal["development", "staging", "production"] = "development"
    DEBUG: bool = False

    # Base de données MongoDB Atlas (§4.1, §8)
    MONGODB_URI: str
    MONGODB_DB: str = "lafiya_db"

    # File de tâches & Déduplication Redis (§4.1, §5.3)
    REDIS_URL: str = "redis://localhost:6379/0"
    DEDUP_TTL_SECONDS: int = 604800  # 7 jours minimum (fenêtre Meta)
    # Texte et numéro du message, déposés dans Redis pour le worker (ADR-019)
    PAYLOAD_TTL_SECONDS: int = 86400  # 24 heures
    TASKIQ_QUEUE_NAME: str = "lafiya:messages"

    # Webhook : âge maximal d'un événement avant rejet anti-rejeu (§5.7, ADR-019)
    WEBHOOK_MAX_AGE_SECONDS: int = 604800  # 7 jours, fenêtre de renvoi de Meta

    # Base vectorielle Qdrant Cloud (§4.1, §6.3, §7.4)
    QDRANT_URL: str
    QDRANT_API_KEY: str
    QDRANT_COLLECTION: str = "lafiya_corpus_who"

    # Qdrant local (Docker Compose) utilisé en dev par l'ingestion, le worker et
    # /ready ; vide = QDRANT_URL
    QDRANT_LOCAL_URL: str = ""

    # Embeddings (ADR-011, ADR-016) : "ollama" en dev local, "voyage" en prod
    EMBEDDING_PROVIDER: Literal["ollama", "voyage"] = "ollama"
    OLLAMA_BASE_URL: str = "http://localhost:11434"
    OLLAMA_EMBED_MODEL: str = "nomic-embed-text"
    VOYAGE_API_KEY: str = Field(default="")
    VOYAGE_EMBED_MODEL: str = "voyage-4"
    EMBEDDING_BATCH_SIZE: int = 32  # à réduire si le quota Voyage est limité
    CORPUS_VERSION: str = "v1"  # inscrite dans chaque point Qdrant (CDC §7.4)

    # LLM (§4.1, §6.4)
    ANTHROPIC_API_KEY: str = Field(default="")
    LLM_MODEL: str = "claude-haiku-5-5"  # Haiku 5.5 (CDC §4.1, §6.4)
    # Longueur et délai maximaux (§6.4). Pas de température : Haiku 5.5 refuse
    # ce paramètre (HTTP 400, « temperature is deprecated », ADR-020).
    # Le budget de sortie inclut le raisonnement du modèle, actif par défaut :
    # la longueur de la réponse est tenue par le prompt et le garde-fou.
    LLM_MAX_TOKENS: int = 2000
    LLM_TIMEOUT_SECONDS: float = 30.0

    # Meta WhatsApp Cloud API (§5.1, §5.2)
    WHATSAPP_VERIFY_TOKEN: str = Field(default="")
    WHATSAPP_APP_SECRET: str = Field(default="")
    WHATSAPP_ACCESS_TOKEN: str = Field(default="")
    WHATSAPP_PHONE_NUMBER_ID: str = Field(default="")
    WHATSAPP_API_BASE_URL: str = "https://graph.facebook.com"
    WHATSAPP_API_VERSION: str = "v27.0"  # dernière version Graph au 2026-11-24

    # Pseudonymisation & Sécurité (§10.4)
    USER_HASH_SECRET: str

    # Observabilité LangFuse (§4.1, §9.9)
    LANGFUSE_PUBLIC_KEY: str = Field(default="")
    LANGFUSE_SECRET_KEY: str = Field(default="")
    LANGFUSE_HOST: str = "https://cloud.langfuse.com"

    # Paramètres RAG & Rate Limiting (§6.3, §10.5)
    RAG_TOP_K: int = 4
    # Seuil provisoire mesuré sur des questions réelles (voyage-4), à recalibrer
    # sur le jeu d'environ 40 questions du §13 (ADR-020)
    RAG_SCORE_THRESHOLD: float = 0.50
    # Langues du corpus interrogées pour toute question (ADR-020), séparées par
    # des virgules : la réponse reste rédigée dans la langue de l'utilisateur
    RAG_SEARCH_LANGUAGES: str = "fr,en"
    # Reformulations de la requête par le modèle quand aucun extrait n'atteint
    # le seuil, avant le message « aucune source » (ADR-022). 0 : désactivée
    RAG_MAX_REFORMULATIONS: int = Field(default=2, ge=0, le=2)
    # Tours d'appels d'outils pendant la génération (ADR-022). 0 : sans outil
    AGENT_MAX_TOOL_ITERATIONS: int = Field(default=2, ge=0, le=3)
    # Mémoire conversationnelle (CDC §2.5, ADR-024) : échanges précédents
    # (message reçu et réponse) relus par l'agent, s'ils datent de moins de
    # CONVERSATION_CONTEXT_HOURS. 0 : sans contexte, l'historique reste conservé
    CONVERSATION_CONTEXT_EXCHANGES: int = Field(default=3, ge=0, le=5)
    CONVERSATION_CONTEXT_HOURS: int = Field(default=24, ge=1, le=168)
    # Âge au-delà duquel scripts/archive_conversations.py propose l'archivage,
    # exécuté seulement sur confirmation d'un administrateur ; rien n'est supprimé
    CONVERSATION_ARCHIVE_DAYS: int = Field(default=30, ge=1)
    RATE_LIMIT_PER_MINUTE: int = 10
    RATE_LIMIT_PER_DAY: int = 100

    # Journalisation (§9.10)
    LOG_LEVEL: str = "INFO"
    LOG_BUFFER_SIZE: int = 50
    LOG_FLUSH_INTERVAL: int = 5
    LOG_RETENTION_DAYS: int = 30

    @property
    def rag_search_languages(self) -> list[str]:
        """Langues du corpus interrogées par la recherche vectorielle."""
        return [lang.strip() for lang in self.RAG_SEARCH_LANGUAGES.split(",") if lang.strip()]


@lru_cache
def get_settings() -> Settings:
    """Retourne l'instance unique des paramètres mise en cache."""
    return Settings()
