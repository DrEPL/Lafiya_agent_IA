"""Lecture des payloads du webhook WhatsApp Cloud API (Meta).

Conformité CDC :
- Un payload peut contenir plusieurs messages ; le wamid sert de clé de
  corrélation, et un identifiant interne de secours est généré s'il manque
  (§2.3 W3).
- Texte, bouton et réponse interactive entrent dans le parcours ; les autres
  types (image, audio, document, localisation, sticker...) sont transmis au
  worker, qui répond par un message standard (§2.2, §2.3 K2).
- Les notifications de statut et les réactions ne sont pas des questions :
  elles sont seulement journalisées (§2.2).
- Le nom du profil WhatsApp n'est jamais lu (§10.4).
"""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

# Types dont un texte peut être tiré pour le parcours de question (§2.2)
TEXT_TYPES = frozenset({"text", "button", "interactive"})


@dataclass(frozen=True, slots=True)
class IncomingMessage:
    """Message reçu d'un utilisateur.

    from_number et text sont des données personnelles : ils ne doivent
    jamais être journalisés ni écrits dans MongoDB (§9.8, §10.4).
    """

    wamid: str
    from_number: str
    message_type: str
    text: str | None
    reply_id: str | None
    timestamp: datetime | None
    wamid_generated: bool = False


@dataclass(frozen=True, slots=True)
class StatusUpdate:
    """Notification de statut d'un message envoyé (sent, delivered, read, failed)."""

    wamid: str | None
    status: str
    error_codes: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class Reaction:
    """Réaction d'un utilisateur à un message."""

    wamid: str | None
    target_wamid: str | None


@dataclass(slots=True)
class ParsedWebhook:
    """Contenu utile d'un payload, réparti par nature d'événement."""

    messages: list[IncomingMessage] = field(default_factory=list)
    statuses: list[StatusUpdate] = field(default_factory=list)
    reactions: list[Reaction] = field(default_factory=list)
    skipped: int = 0  # messages inexploitables (expéditeur absent)


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _parse_timestamp(raw: Any) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(raw), tz=UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _extract_text(message: dict[str, Any], message_type: str) -> tuple[str | None, str | None]:
    """Retourne (texte, identifiant de réponse) selon le type de message."""
    if message_type == "text":
        return _as_dict(message.get("text")).get("body"), None
    if message_type == "button":
        button = _as_dict(message.get("button"))
        return button.get("text"), button.get("payload")
    if message_type == "interactive":
        interactive = _as_dict(message.get("interactive"))
        reply = _as_dict(interactive.get(interactive.get("type") or ""))
        return reply.get("title"), reply.get("id")
    return None, None


def parse_webhook(payload: Any) -> ParsedWebhook:
    """Extrait messages, statuts et réactions d'un payload Meta.

    La fonction ne lève pas d'exception sur un payload mal formé : les
    parties illisibles sont ignorées.

    Args:
        payload: Corps JSON décodé du POST /webhook.

    Returns:
        Un ParsedWebhook avec les événements trouvés.
    """
    parsed = ParsedWebhook()
    for entry in _as_list(_as_dict(payload).get("entry")):
        for change in _as_list(_as_dict(entry).get("changes")):
            value = _as_dict(_as_dict(change).get("value"))

            for raw in _as_list(value.get("messages")):
                message = _as_dict(raw)
                message_type = str(message.get("type") or "unknown")
                wamid = message.get("id")

                if message_type == "reaction":
                    reaction = _as_dict(message.get("reaction"))
                    parsed.reactions.append(
                        Reaction(wamid=wamid, target_wamid=reaction.get("message_id"))
                    )
                    continue

                from_number = message.get("from")
                if not from_number:
                    parsed.skipped += 1
                    continue

                text, reply_id = _extract_text(message, message_type)
                parsed.messages.append(
                    IncomingMessage(
                        wamid=wamid or f"internal-{uuid.uuid4().hex}",
                        from_number=str(from_number),
                        message_type=message_type,
                        text=text if isinstance(text, str) else None,
                        reply_id=reply_id if isinstance(reply_id, str) else None,
                        timestamp=_parse_timestamp(message.get("timestamp")),
                        wamid_generated=not wamid,
                    )
                )

            for raw in _as_list(value.get("statuses")):
                status = _as_dict(raw)
                codes = tuple(
                    code
                    for error in _as_list(status.get("errors"))
                    if isinstance(code := _as_dict(error).get("code"), int)
                )
                parsed.statuses.append(
                    StatusUpdate(
                        wamid=status.get("id"),
                        status=str(status.get("status") or "unknown"),
                        error_codes=codes,
                    )
                )
    return parsed
