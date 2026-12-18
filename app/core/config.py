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
    # 8 000 : le raisonnement d'une réponse documentaire atteignait les 2 000
    # tokens de l'ancienne limite, et la réponse était coupée (ADR-033)
    LLM_MAX_TOKENS: int = 8000
    # Effort de Haiku (output_config.effort, ADR-033). « medium » est la valeur
    # par défaut du modèle ; « low » réfléchit moins mais suivait moins bien les
    # consignes de style et de sources lors de l'essai du 2026-12-18
    LLM_EFFORT: Literal["low", "medium", "high"] = "medium"
    LLM_TIMEOUT_SECONDS: float = 30.0

    # Meta WhatsApp Cloud API (§5.1, §5.2)
    WHATSAPP_VERIFY_TOKEN: str = Field(default="")
    WHATSAPP_APP_SECRET: str = Field(default="")
    WHATSAPP_ACCESS_TOKEN: str = Field(default="")
    WHATSAPP_PHONE_NUMBER_ID: str = Field(default="")
    WHATSAPP_API_BASE_URL: str = "https://graph.facebook.com"
    WHATSAPP_API_VERSION: str = "v27.0"  # dernière version Graph au 2026-11-24

    # Messages vocaux (ADR-025). Sans clé ElevenLabs, ou VOICE_ENABLED=false,
    # une note vocale reçoit le message « format non pris en charge »
    VOICE_ENABLED: bool = True
    ELEVENLABS_API_KEY: str = Field(default="")
    ELEVENLABS_STT_MODEL: str = "scribe_v3"
    # Seul eleven_v4 prononce le wolof (liste des modèles vérifiée le 2026-12-03)
    ELEVENLABS_TTS_MODEL: str = "eleven_v4"
    # Uniquement des voix africaines (décision du responsable du projet du
    # 2026-12-07). Voix par défaut, pour un homme ou un genre inconnu :
    # « Narratrice ouest-africaine » (féminine), voix générée dans le compte,
    # choisie le 2026-12-17
    ELEVENLABS_VOICE_ID: str = "2yWUzYNh9gRgRv1BPDPB"
    # Voix choisies le 2026-12-03 : Ropako (féminine, accent africain) pour une
    # femme, Bakumba pour le wolof, femmes et hommes. Une voix refusée par
    # l'offre du compte est remplacée par la voix par défaut. Vide : voix par
    # défaut
    ELEVENLABS_VOICE_ID_FEMALE: str = "4SFJvuIUvxaPLgk8FoK3"
    ELEVENLABS_VOICE_ID_WOLOF: str = "cEjGxRhK5rId1bacJPJr"
    # OGG/Opus mono, seul format affiché comme note vocale par WhatsApp ;
    # 32 kbit/s : environ 160 Ko pour 40 s, sous la limite de 512 Ko
    ELEVENLABS_TTS_FORMAT: str = "opus_48000_32"
    ELEVENLABS_TIMEOUT_SECONDS: int = 60
    # Gemini : traduction du wolof seulement. Sans clé, une note en wolof
    # reçoit le message « message vocal non compris »
    GEMINI_API_KEY: str = Field(default="")
    # gemini-2.5-flash est fermé aux nouveaux utilisateurs (HTTP 404) ; modèle
    # recommandé par Google le 2026-12-03, seul disponible lors de l'essai
    GEMINI_MODEL: str = "gemini-3.5-flash-lite"
    GEMINI_TIMEOUT_SECONDS: int = 30
    # Budget de raisonnement ; -1 : non transmis. Les modèles Gemini 3 refusent
    # ce paramètre (HTTP 400) ; 0 accélère une traduction sur Gemini 2.5
    GEMINI_THINKING_BUDGET: int = Field(default=-1, ge=-1)
    # Niveau de raisonnement des modèles Gemini 3 ("minimal", "low"...) ; vide :
    # non transmis. Prioritaire sur GEMINI_THINKING_BUDGET (ADR-026)
    GEMINI_THINKING_LEVEL: str = ""
    # Taille maximale d'une note vocale reçue (environ 8 minutes en Opus)
    VOICE_MAX_INPUT_BYTES: int = Field(default=2_000_000, ge=10_000)
    # Longueur maximale d'une réponse lue (environ 30 à 40 secondes)
    VOICE_MAX_ANSWER_CHARS: int = Field(default=600, ge=100, le=1200)

    # Pseudonymisation & Sécurité (§10.4)
    USER_HASH_SECRET: str

    # Observabilité LangFuse (§4.1, §9.9)
    LANGFUSE_PUBLIC_KEY: str = Field(default="")
    LANGFUSE_SECRET_KEY: str = Field(default="")
    # Région UE de LangFuse Cloud (ADR-029) ; région US : https://us.cloud.langfuse.com
    LANGFUSE_HOST: str = "https://cloud.langfuse.com"
    # Environnement affiché dans LangFuse (dev, eval, production) ; vide : non transmis
    LANGFUSE_ENVIRONMENT: str = ""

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
    def langfuse_enabled(self) -> bool:
        """Traces LangFuse actives : les deux clés sont renseignées (ADR-029)."""
        return bool(self.LANGFUSE_PUBLIC_KEY and self.LANGFUSE_SECRET_KEY)

    @property
    def voice_available(self) -> bool:
        """Transcription et synthèse vocale possibles (ADR-025)."""
        return self.VOICE_ENABLED and bool(self.ELEVENLABS_API_KEY)

    @property
    def rag_search_languages(self) -> list[str]:
        """Langues du corpus interrogées par la recherche vectorielle."""
        return [lang.strip() for lang in self.RAG_SEARCH_LANGUAGES.split(",") if lang.strip()]


@lru_cache
def get_settings() -> Settings:
    """Retourne l'instance unique des paramètres mise en cache."""
    return Settings()
