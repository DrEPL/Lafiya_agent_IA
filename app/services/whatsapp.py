"""Lecture des payloads du webhook et envoi des réponses (WhatsApp Cloud API).

Conformité CDC (réception) :
- Un payload peut contenir plusieurs messages ; le wamid sert de clé de
  corrélation, et un identifiant interne de secours est généré s'il manque
  (§2.3 W3).
- Texte, bouton et réponse interactive entrent dans le parcours ; les autres
  types (image, audio, document, localisation, sticker...) sont transmis au
  worker, qui répond par un message standard (§2.2, §2.3 K2).
- Les notifications de statut et les réactions ne sont pas des questions :
  elles sont seulement journalisées (§2.2).
- Le nom du profil WhatsApp n'est jamais lu (§10.4).

Envoi (§2.3 K7, §5.5) :
- POST /{version}/{phone_number_id}/messages de l'API Graph, message texte.
- Retries sur erreurs temporaires (429, 5xx, connexion impossible). Un délai
  de lecture dépassé n'est pas rejoué : Meta a pu accepter le message, et le
  renvoyer donnerait deux réponses (§5.5).
- Le numéro du destinataire n'est jamais journalisé (§9.8).
"""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

from app.core.config import Settings
from app.services.retry import (
    ExternalServiceError,
    RetryCallback,
    call_with_retries,
    error_from_response,
    error_from_transport,
)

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


# ------------------------------------------------------------------ Envoi

SEND_SERVICE = "whatsapp"
SEND_TIMEOUT_SECONDS = 15.0
MAX_BODY_CHARS = 4096  # limite WhatsApp d'un message texte


class WhatsAppSender:
    """Envoie des messages texte via l'API Graph de Meta."""

    def __init__(self, settings: Settings, http: httpx.AsyncClient) -> None:
        self._settings = settings
        self._http = http

    @property
    def url(self) -> str:
        base = self._settings.WHATSAPP_API_BASE_URL.rstrip("/")
        version = self._settings.WHATSAPP_API_VERSION
        return f"{base}/{version}/{self._settings.WHATSAPP_PHONE_NUMBER_ID}/messages"

    async def send_text(
        self, to_number: str, body: str, *, on_retry: RetryCallback | None = None
    ) -> str | None:
        """Envoie un message texte.

        Args:
            to_number: Numéro du destinataire, relu depuis Redis (§10.4).
            body: Texte du message.

        Returns:
            Le wamid du message envoyé, si Meta le renvoie.

        Raises:
            ExternalServiceError: identifiants absents, refus de Meta, ou API
                indisponible après les retries.
        """
        if not (self._settings.WHATSAPP_ACCESS_TOKEN and self._settings.WHATSAPP_PHONE_NUMBER_ID):
            raise ExternalServiceError(SEND_SERVICE, "identifiants Meta absents", transient=False)
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to_number,
            "type": "text",
            "text": {"preview_url": False, "body": body[:MAX_BODY_CHARS]},
        }
        return await call_with_retries(lambda: self._send_once(payload), on_retry=on_retry)

    async def _send_once(self, payload: dict[str, Any]) -> str | None:
        headers = {"Authorization": f"Bearer {self._settings.WHATSAPP_ACCESS_TOKEN}"}
        try:
            response = await self._http.post(
                self.url, json=payload, headers=headers, timeout=SEND_TIMEOUT_SECONDS
            )
        except httpx.TransportError as exc:
            raise error_from_transport(SEND_SERVICE, exc, idempotent=False) from exc
        if not response.is_success:
            raise error_from_response(SEND_SERVICE, response, error_code=_meta_error_code(response))
        messages = _as_list(_as_dict(response.json()).get("messages"))
        first = _as_dict(messages[0]) if messages else {}
        sent_id = first.get("id")
        return str(sent_id) if sent_id else None


def _meta_error_code(response: httpx.Response) -> int | None:
    """Code d'erreur Meta (champ error.code), sans le message, qui peut citer le numéro."""
    try:
        code = _as_dict(_as_dict(response.json()).get("error")).get("code")
    except ValueError:
        return None
    return code if isinstance(code, int) else None
