"""Modèles de données ODM Beanie pour MongoDB.

Conformité CDC (§8.2) :
- LogEntry : journalisation des événements avec index composé et index TTL.
- InboundMessage : traçabilité des messages reçus avec index unique wamid.
- UserProfile : profil pseudonyme de l'utilisateur (user_hash).
- HealthFacility & EmergencyContact : répertoires vérifiés de santé et urgences.
- AnswerTrace : trace technique des réponses (chunks RAG, tokens, timings).
- ConversationTurn : historique des échanges, pseudonyme, identifiants masqués,
  archivé et jamais supprimé (ADR-024).
- SourceDocument : documents du corpus et statut de validation médicale (§7.6).
- IngestionRun : rapport de chaque exécution du pipeline d'ingestion (§7.5).
"""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated

from beanie import Document, Indexed
from pydantic import Field
from pymongo import ASCENDING, DESCENDING, IndexModel

from app.core.config import get_settings

# Rétention des logs pilotée par LOG_RETENTION_DAYS (ADR-008, CDC §9.7).
# La valeur est lue à la création de l'index : la modifier ensuite demande
# une opération collMod sur l'index existant.
LOG_RETENTION_SECONDS = get_settings().LOG_RETENTION_DAYS * 24 * 3600


def utcnow() -> datetime:
    """Retourne la date et heure actuelles en UTC."""
    return datetime.now(UTC)


class LogLevel(StrEnum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


class LogSource(StrEnum):
    WEBHOOK = "webhook"
    WORKER = "worker"
    SCRAPER = "scraper"
    SCHEDULER = "scheduler"


class LogEntry(Document):
    """Journal des événements de l'application."""

    timestamp: datetime = Field(default_factory=utcnow)
    level: LogLevel = LogLevel.INFO
    source: LogSource = LogSource.WEBHOOK
    event: str
    message_id: str | None = None  # wamid WhatsApp
    endpoint: str | None = None
    status_code: int | None = None
    duration_ms: float | None = None
    detail: dict | None = None  # Aucun texte utilisateur en clair

    class Settings:
        name = "logs"
        indexes = [
            IndexModel([("message_id", ASCENDING), ("timestamp", ASCENDING)]),
            IndexModel(
                [("timestamp", ASCENDING)],
                expireAfterSeconds=LOG_RETENTION_SECONDS,
                name="ttl_timestamp",
            ),
        ]


class MessageState(StrEnum):
    RECEIVED = "received"
    QUEUED = "queued"
    PROCESSING = "processing"
    REPLIED = "replied"
    FAILED = "failed"
    IGNORED = "ignored"


class InboundMessage(Document):
    """Suivi d'état et d'idempotence des messages entrants."""

    wamid: Annotated[str, Indexed(unique=True)]
    user_hash: str
    message_type: str = "text"
    state: MessageState = MessageState.RECEIVED
    attempts: int = 0
    received_at: datetime = Field(default_factory=utcnow)
    replied_at: datetime | None = None
    error: str | None = None

    class Settings:
        name = "inbound_messages"
        indexes = [
            IndexModel([("received_at", ASCENDING)], expireAfterSeconds=30 * 24 * 3600),
        ]


class UserProfile(Document):
    """Profil pseudonyme de l'utilisateur (zéro PII stockée)."""

    user_hash: Annotated[str, Indexed(unique=True)]
    # Dernière langue détectée ("fr", "en", "wo") ; None tant qu'aucun texte
    # n'a été trié (CDC §8.2). Un message en wolof reçoit une réponse en
    # français tant que le wolof n'est pas validé (ADR-020).
    preferred_language: str | None = None
    # Choix exprimés par l'utilisateur, enregistrés par l'outil save_user_profile
    # (ADR-025), jamais déduits : la langue choisie n'est plus écrasée par la
    # détection ; le genre sert seulement à accorder les réponses
    chosen_language: str | None = None
    gender: str | None = None
    consent_at: datetime | None = None
    opted_out: bool = False
    created_at: datetime = Field(default_factory=utcnow)
    last_seen_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "user_profiles"


class HealthFacility(Document):
    """Établissement ou relais de santé vérifié."""

    name: str
    facility_type: str
    region: str
    locality: str | None = None
    phone: str | None = None
    address: str | None = None
    opening_hours: str | None = None
    verified_at: datetime | None = None
    source: str | None = None
    active: bool = True

    class Settings:
        name = "health_facilities"
        indexes = [
            IndexModel([("region", ASCENDING), ("active", ASCENDING)]),
        ]


class EmergencyContact(Document):
    """Coordonnées d'urgence vérifiées (non générées par LLM)."""

    zone: str
    label: str
    phone: str
    verified_at: datetime = Field(default_factory=utcnow)
    verified_by_role: str = "référent médical"

    class Settings:
        name = "emergency_contacts"


class AnswerTrace(Document):
    """Trace d'audit technique d'une réponse générée."""

    wamid: Annotated[str, Indexed(unique=True)]
    language: str  # langue de la réponse envoyée
    detected_language: str | None = None  # langue détectée par le triage (ADR-020)
    reply_kind: str | None = None  # "generated" ou nom du message standard (ADR-020)
    input_mode: str | None = None  # "text" ou "voice" (ADR-025)
    intent: str | None = None
    safety_flags: list[str] = Field(default_factory=list)
    chunk_ids: list[str] = Field(default_factory=list)
    scores: list[float] = Field(default_factory=list)
    model_id: str | None = None
    prompt_version: str | None = None
    corpus_version: str | None = None
    guardrail_passed: bool | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    duration_ms: float | None = None
    created_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "answer_traces"


class ConversationRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


class TurnState(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"  # conservé, jamais relu par l'agent


class ArchiveReason(StrEnum):
    STOP = "stop"  # commande STOP de l'utilisateur
    RETENTION = "retention"  # plus ancien que CONVERSATION_ARCHIVE_DAYS, sur confirmation


class ConversationTurn(Document):
    """Un message de l'échange : reçu de l'utilisateur ou envoyé par Lafiya (CDC §2.5, ADR-024).

    Rattaché au pseudonyme, jamais au numéro ; les numéros de téléphone et
    adresses e-mail écrits dans le texte sont masqués avant l'écriture. Rien
    n'est supprimé : la commande STOP, ou au-delà de CONVERSATION_ARCHIVE_DAYS
    la confirmation d'un administrateur (scripts/archive_conversations.py),
    passe les messages à l'état « archived », que l'agent ne relit pas. Un
    document sans champ state, écrit avant l'archivage, est actif.
    """

    user_hash: str
    wamid: str  # message reçu auquel le tour se rattache
    role: ConversationRole
    text: str
    message_type: str | None = None  # message reçu : type WhatsApp
    reply_kind: str | None = None  # message envoyé : "generated" ou message standard
    language: str | None = None
    # Note vocale en wolof (ADR-025) : traduction française du texte, relue par
    # l'agent comme contexte et par le référent pour contrôle
    text_fr: str | None = None
    channel: str | None = None  # "text" ou "voice" (ADR-025)
    created_at: datetime = Field(default_factory=utcnow)
    state: TurnState = TurnState.ACTIVE
    archived_at: datetime | None = None
    archive_reason: ArchiveReason | None = None

    class Settings:
        name = "conversation_turns"
        indexes = [
            IndexModel([("user_hash", ASCENDING), ("created_at", DESCENDING)]),
            IndexModel([("created_at", ASCENDING)]),
        ]


class ValidationStatus(StrEnum):
    PENDING = "pending"
    VALIDATED = "validated"
    REJECTED = "rejected"


class SourceDocument(Document):
    """Document source du corpus et son statut de validation médicale.

    L'ingestion crée chaque document en "pending" et le repasse en "pending"
    si son contenu change. Seul le référent médical le passe en "validated"
    ou "rejected" (CDC §7.6 : aucun document intégré sans validation).
    """

    source_url: Annotated[str, Indexed(unique=True)]
    title: str
    publication_date: datetime | None = None
    language: str  # "fr", "en", "wo"
    document_hash: str
    license: str | None = None  # à relever document par document
    status: ValidationStatus = ValidationStatus.PENDING
    validated_at: datetime | None = None  # validateur : rôle, pas de nom en dur
    chunk_count: int = 0  # chunks effectivement indexés dans Qdrant
    ingested_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "source_documents"


class IngestionRun(Document):
    """Rapport d'exécution du script d'ingestion (CDC §7.5)."""

    started_at: datetime = Field(default_factory=utcnow)
    finished_at: datetime | None = None
    mode: str = "incremental"  # "incremental" | "full"
    new_documents: int = 0
    chunks_added: int = 0
    failures: list[str] = Field(default_factory=list)
    documents_processed: int = 0
    chunks_total: int = 0
    embedding_provider: str | None = None
    embedding_model: str | None = None
    collection: str | None = None

    class Settings:
        name = "ingestion_runs"
