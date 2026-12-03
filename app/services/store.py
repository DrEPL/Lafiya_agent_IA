"""Persistance MongoDB du worker (CDC §8, §10.4).

- inbound_messages : état et nombre de tentatives de chaque message, clé
  unique wamid. Un message déjà « replied » n'est pas retraité si le broker
  redistribue la tâche (§5.3, §5.5).
- user_profiles : profil pseudonyme ; le consentement est enregistré au
  premier contact, l'accueil valant information et la poursuite de l'échange
  acceptation (ADR-020).
- answer_traces : une trace par message traité, sans texte de l'utilisateur
  (§6.6).
- emergency_contacts : seule source des coordonnées d'urgence (§3.3).
- conversation_turns : historique des échanges (§2.5, ADR-024), pseudonyme,
  numéros et adresses e-mail masqués ; les derniers échanges actifs sont
  relus comme contexte de l'agent. Rien n'est supprimé : un message archivé
  reste en base, mais l'agent ne le relit plus.
- STOP : suppression du profil et des états de messages, archivage de
  l'historique de l'utilisateur (§2.1, §10.4, ADR-024).

L'interface n'échange que des valeurs simples : la tâche peut ainsi être
testée sans MongoDB (les documents Beanie exigent une base initialisée).
"""

from dataclasses import asdict, dataclass, field
from datetime import datetime

from pymongo.errors import DuplicateKeyError

from app.core.security import redact_identifiers
from app.models.schemas import (
    AnswerTrace,
    ArchiveReason,
    ConversationRole,
    ConversationTurn,
    EmergencyContact,
    InboundMessage,
    MessageState,
    TurnState,
    UserProfile,
    utcnow,
)

# Messages qui ne doivent pas être traités une seconde fois
FINAL_STATES = frozenset({MessageState.REPLIED, MessageState.IGNORED})
PROFILE_LANGUAGES = frozenset({"fr", "en", "wo"})
MAX_EMERGENCY_CONTACTS = 5
# Messages envoyés qui n'apportent rien au contexte de l'agent
CONTEXT_EXCLUDED_KINDS = frozenset({"welcome"})


@dataclass(frozen=True)
class ContactInfo:
    """Coordonnée d'urgence vérifiée, prête à être citée dans un message."""

    label: str
    phone: str


@dataclass(frozen=True)
class TraceRecord:
    """Contenu d'une trace de réponse (answer_traces), sans texte de l'utilisateur."""

    wamid: str
    language: str
    detected_language: str | None = None
    reply_kind: str | None = None
    intent: str | None = None
    safety_flags: list[str] = field(default_factory=list)
    chunk_ids: list[str] = field(default_factory=list)
    scores: list[float] = field(default_factory=list)
    model_id: str | None = None
    prompt_version: str | None = None
    corpus_version: str | None = None
    guardrail_passed: bool | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    duration_ms: float | None = None


@dataclass(frozen=True)
class HistoryTurn:
    """Un message de l'échange précédent, relu comme contexte par l'agent."""

    role: str  # "user" ou "assistant"
    text: str


@dataclass(frozen=True)
class TurnRecord:
    """Un message à ajouter à l'historique ; le texte est masqué à l'écriture."""

    wamid: str
    role: str  # "user" ou "assistant"
    text: str
    message_type: str | None = None
    reply_kind: str | None = None
    language: str | None = None


class MongoStore:
    """Opérations MongoDB du worker, via les modèles Beanie."""

    async def begin_message(self, wamid: str, user_hash: str, message_type: str) -> int | None:
        """Passe un message à l'état « processing » et compte la tentative.

        Returns:
            Le numéro de la tentative, ou None si le message a déjà été traité
            (ou est créé au même instant par un autre worker).
        """
        record = await InboundMessage.find_one(InboundMessage.wamid == wamid)
        if record is not None:
            if record.state in FINAL_STATES:
                return None
            record.state = MessageState.PROCESSING
            record.attempts += 1
            await record.save()
            return record.attempts
        record = InboundMessage(
            wamid=wamid,
            user_hash=user_hash,
            message_type=message_type,
            state=MessageState.PROCESSING,
            attempts=1,
        )
        try:
            await record.insert()
        except DuplicateKeyError:
            return None
        return 1

    async def finish_message(
        self, wamid: str, state: MessageState, error: str | None = None
    ) -> None:
        """Enregistre l'état final d'un message."""
        update: dict[str, object] = {"state": state, "error": error}
        if state == MessageState.REPLIED:
            update["replied_at"] = utcnow()
        await InboundMessage.find_one(InboundMessage.wamid == wamid).update({"$set": update})

    async def get_or_create_profile(self, user_hash: str) -> tuple[str | None, bool]:
        """Crée le profil au premier contact.

        Returns:
            La langue enregistrée et True si le profil vient d'être créé.
        """
        profile = await UserProfile.find_one(UserProfile.user_hash == user_hash)
        if profile is not None:
            return profile.preferred_language, False
        try:
            await UserProfile(user_hash=user_hash, consent_at=utcnow()).insert()
        except DuplicateKeyError:
            return None, False
        return None, True

    async def touch_profile(self, user_hash: str, language: str | None) -> None:
        """Met à jour la dernière activité et la langue détectée."""
        update: dict[str, object] = {"last_seen_at": utcnow()}
        if language in PROFILE_LANGUAGES:
            update["preferred_language"] = language
        await UserProfile.find_one(UserProfile.user_hash == user_hash).update({"$set": update})

    async def save_trace(self, trace: TraceRecord) -> None:
        """Écrit la trace d'une réponse ; une trace existante est remplacée."""
        await AnswerTrace.find(AnswerTrace.wamid == trace.wamid).delete()
        await AnswerTrace(**asdict(trace)).insert()

    async def recent_history(
        self, user_hash: str, max_exchanges: int, since: datetime
    ) -> list[HistoryTurn]:
        """Derniers messages actifs de l'utilisateur et de Lafiya, du plus ancien au plus récent.

        Les messages archivés ne sont jamais relus.

        Args:
            max_exchanges: Nombre d'échanges (message reçu et réponse) au plus.
            since: Les messages plus anciens sont ignorés.
        """
        if max_exchanges <= 0:
            return []
        turns = (
            await ConversationTurn.find(
                ConversationTurn.user_hash == user_hash,
                ConversationTurn.created_at >= since,
                # $ne retient aussi les documents écrits avant le champ state
                ConversationTurn.state != TurnState.ARCHIVED,
            )
            # Les messages d'un même échange partagent souvent la même milliseconde :
            # l'_id, croissant dans l'ordre d'écriture, départage question et réponse
            .sort("-created_at", "-_id")
            .limit(max_exchanges * 2 + len(CONTEXT_EXCLUDED_KINDS))
            .to_list()
        )
        kept = [
            HistoryTurn(role=turn.role.value, text=turn.text)
            for turn in reversed(turns)
            if turn.text and turn.reply_kind not in CONTEXT_EXCLUDED_KINDS
        ]
        return kept[-max_exchanges * 2 :]

    async def save_turns(self, user_hash: str, turns: list[TurnRecord]) -> None:
        """Ajoute des messages à l'historique, numéros et adresses e-mail masqués."""
        if not turns:
            return
        await ConversationTurn.insert_many(
            [
                ConversationTurn(
                    user_hash=user_hash,
                    wamid=turn.wamid,
                    role=ConversationRole(turn.role),
                    text=redact_identifiers(turn.text),
                    message_type=turn.message_type,
                    reply_kind=turn.reply_kind,
                    language=turn.language,
                )
                for turn in turns
            ]
        )

    async def archive_user_history(self, user_hash: str) -> int:
        """Archive l'historique actif d'un utilisateur (STOP), sans rien supprimer.

        Returns:
            Nombre de messages archivés.
        """
        result = await ConversationTurn.find(
            ConversationTurn.user_hash == user_hash,
            ConversationTurn.state != TurnState.ARCHIVED,
        ).update(
            {
                "$set": {
                    "state": TurnState.ARCHIVED,
                    "archived_at": utcnow(),
                    "archive_reason": ArchiveReason.STOP,
                }
            }
        )
        return result.modified_count if result else 0

    async def delete_user_data(self, user_hash: str) -> dict[str, int]:
        """Supprime le profil et les états de messages d'un utilisateur (STOP).

        L'historique n'est pas supprimé mais archivé (archive_user_history).
        Les traces de réponse ne portent pas le user_hash et ne peuvent pas
        être reliées à l'utilisateur ; les logs expirent avec leur TTL.

        Returns:
            Nombre de documents supprimés par collection.
        """
        profiles = await UserProfile.find(UserProfile.user_hash == user_hash).delete()
        messages = await InboundMessage.find(InboundMessage.user_hash == user_hash).delete()
        return {
            "user_profiles": profiles.deleted_count if profiles else 0,
            "inbound_messages": messages.deleted_count if messages else 0,
        }

    async def emergency_contacts(self) -> list[ContactInfo]:
        """Coordonnées d'urgence vérifiées (§3.3), jamais générées par le modèle.

        La zone de l'utilisateur n'étant pas encore connue (CDC Q7, Q8), toutes
        les coordonnées vérifiées sont retournées, avec leur libellé.
        """
        contacts = await EmergencyContact.find_all().limit(MAX_EMERGENCY_CONTACTS).to_list()
        return [ContactInfo(label=c.label, phone=c.phone) for c in contacts]
