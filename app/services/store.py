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
- STOP : suppression du profil et des états de messages de l'utilisateur
  (§2.1, §10.4).

L'interface n'échange que des valeurs simples : la tâche peut ainsi être
testée sans MongoDB (les documents Beanie exigent une base initialisée).
"""

from dataclasses import asdict, dataclass, field

from pymongo.errors import DuplicateKeyError

from app.models.schemas import (
    AnswerTrace,
    EmergencyContact,
    InboundMessage,
    MessageState,
    UserProfile,
    utcnow,
)

# Messages qui ne doivent pas être traités une seconde fois
FINAL_STATES = frozenset({MessageState.REPLIED, MessageState.IGNORED})
PROFILE_LANGUAGES = frozenset({"fr", "en", "wo"})
MAX_EMERGENCY_CONTACTS = 5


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

    async def delete_user_data(self, user_hash: str) -> dict[str, int]:
        """Supprime le profil et les états de messages d'un utilisateur (STOP).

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
