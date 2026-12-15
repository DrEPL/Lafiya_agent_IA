"""Traces LangFuse des exécutions du graphe (CDC §4.1, §9.9, ADR-029).

LangFuse Cloud, région UE. Le contenu des échanges (messages, extraits,
réponses, appels au modèle) est envoyé en clair, sur décision du responsable
du projet (Q14, Q15) ; seul le numéro de téléphone (`to_number`,
`from_number`) est masqué, à toute profondeur des données.

Sans clés LANGFUSE_PUBLIC_KEY et LANGFUSE_SECRET_KEY, rien n'est tracé et
le graphe s'exécute sans callback.

Une trace par message : nom `lafiya_message`, utilisateur et session égaux au
pseudonyme `user_hash`, métadonnée `wamid` pour la corrélation avec les logs.
Les appels Gemini (wolof) passent par google-genai et ne sont pas tracés.
"""

from collections.abc import Mapping
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.runnables import RunnableConfig

from app.core.config import Settings
from app.core.logging import event_logger
from app.models.schemas import LogLevel

TRACE_NAME = "lafiya_message"
NUMBER_MASK = "[numéro masqué]"
MASKED_KEYS = frozenset({"to_number", "from_number"})


def mask_phone_numbers(*, data: Any, **_: Any) -> Any:
    """Remplace la valeur des clés `to_number` et `from_number`, à toute profondeur."""
    if isinstance(data, Mapping):
        return {
            key: NUMBER_MASK if key in MASKED_KEYS else mask_phone_numbers(data=value)
            for key, value in data.items()
        }
    if isinstance(data, list | tuple):
        return [mask_phone_numbers(data=item) for item in data]
    return data


class Tracer:
    """Client LangFuse du processus, ou rien si LangFuse n'est pas configuré."""

    def __init__(self, settings: Settings) -> None:
        self._client: Any = None
        if not settings.langfuse_enabled:
            return
        # Import local : le SDK démarre OpenTelemetry, inutile sans clés
        from langfuse import Langfuse

        self._public_key = settings.LANGFUSE_PUBLIC_KEY
        self._client = Langfuse(
            public_key=settings.LANGFUSE_PUBLIC_KEY,
            secret_key=settings.LANGFUSE_SECRET_KEY,
            base_url=settings.LANGFUSE_HOST,
            environment=settings.LANGFUSE_ENVIRONMENT or None,
            mask=mask_phone_numbers,
        )
        event_logger.emit("langfuse_enabled", detail={"host": settings.LANGFUSE_HOST})

    @property
    def enabled(self) -> bool:
        return self._client is not None

    def graph_config(self, wamid: str, user_hash: str, tags: list[str]) -> RunnableConfig:
        """Configuration d'une exécution du graphe ; vide si LangFuse est désactivé."""
        if self._client is None:
            return {}
        from langfuse.langchain import CallbackHandler

        handler: BaseCallbackHandler = CallbackHandler(public_key=self._public_key)
        return {
            "run_name": TRACE_NAME,
            "callbacks": [handler],
            "metadata": {
                "langfuse_user_id": user_hash,
                "langfuse_session_id": user_hash,
                "langfuse_tags": tags,
                "wamid": wamid,
            },
        }

    def shutdown(self) -> None:
        """Envoie les dernières traces et arrête le client, à l'arrêt du worker."""
        if self._client is None:
            return
        try:
            self._client.shutdown()
        except Exception as exc:
            event_logger.emit(
                "langfuse_flush_failed",
                level=LogLevel.WARNING,
                detail={"error_type": type(exc).__name__},
            )
