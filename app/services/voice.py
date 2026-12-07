"""Transcription et synthèse vocale par ElevenLabs (ADR-025).

- Transcription : Scribe (ELEVENLABS_STT_MODEL), langue détectée
  automatiquement. Si l'utilisateur a choisi sa langue, elle est transmise
  comme langue principale, avec les deux autres langues de Lafiya comme
  langues secondaires (wolof et français se mêlent souvent dans une phrase).
- Synthèse : ELEVENLABS_TTS_MODEL (eleven_v4, seul modèle qui prononce le
  wolof), au format OGG/Opus mono (ELEVENLABS_TTS_FORMAT), le seul que
  WhatsApp affiche comme note vocale. Voix : ELEVENLABS_VOICE_ID_WOLOF pour
  le wolof, ELEVENLABS_VOICE_ID_FEMALE pour une femme qui l'a indiqué,
  ELEVENLABS_VOICE_ID sinon. Une voix refusée par l'offre du compte (HTTP
  402, voix de la bibliothèque sur l'offre gratuite) est remplacée par la
  voix par défaut.
- L'audio reste en mémoire : rien n'est écrit sur disque.
- Les erreurs temporaires sont rejouées par le SDK (max_retries=2, soit
  3 tentatives) ; les autres sont converties en ExternalServiceError.
- Ni l'audio, ni la transcription, ni le texte lu ne sont journalisés.
"""

from dataclasses import dataclass
from typing import Any

from elevenlabs.client import AsyncElevenLabs
from elevenlabs.core.api_error import ApiError

from app.core.config import Settings
from app.services.retry import ExternalServiceError

STT_SERVICE = "elevenlabs_stt"
TTS_SERVICE = "elevenlabs_tts"
SDK_MAX_RETRIES = 2
# Langues de Lafiya, codes ISO 639-1 ; Scribe renvoie souvent l'ISO 639-3
LAFIYA_LANGUAGES = ("fr", "en", "wo")
ISO3_TO_LAFIYA = {"fra": "fr", "fre": "fr", "eng": "en", "wol": "wo"}
VOICE_MIME_TYPE = "audio/ogg"
VOICE_FILENAME = "lafiya.ogg"


def lafiya_language(code: str | None) -> str | None:
    """Ramène un code de langue ElevenLabs à "fr", "en" ou "wo" (None sinon)."""
    if not code:
        return None
    normalized = code.strip().lower()
    normalized = ISO3_TO_LAFIYA.get(normalized, normalized)
    return normalized if normalized in LAFIYA_LANGUAGES else None


def _service_error(service: str, exc: Exception) -> ExternalServiceError:
    """Erreur du SDK classée comme les autres appels externes (§5.5)."""
    if isinstance(exc, ApiError):
        status = exc.status_code
        return ExternalServiceError(
            service,
            f"HTTP {status}",
            transient=status is not None and (status == 429 or status >= 500),
            status_code=status,
        )
    return ExternalServiceError(service, type(exc).__name__, transient=True)


@dataclass(frozen=True)
class Transcription:
    """Résultat d'une transcription ; text est une donnée personnelle, jamais journalisée."""

    text: str
    language: str | None  # "fr", "en", "wo", ou None pour une autre langue
    detected_code: str | None  # code renvoyé par Scribe, journalisable
    probability: float | None
    duration_seconds: float | None


def create_elevenlabs_client(settings: Settings) -> AsyncElevenLabs:
    return AsyncElevenLabs(
        api_key=settings.ELEVENLABS_API_KEY, timeout=settings.ELEVENLABS_TIMEOUT_SECONDS
    )


class SpeechTranscriber:
    """Transcription d'une note vocale par Scribe."""

    def __init__(self, client: AsyncElevenLabs, model: str) -> None:
        self._client = client
        self.model = model

    async def transcribe(
        self, audio: bytes, mime_type: str, language_hint: str | None = None
    ) -> Transcription:
        """Transcrit une note vocale.

        Args:
            audio: Contenu du fichier, en mémoire.
            mime_type: Type MIME annoncé par WhatsApp (audio/ogg; codecs=opus).
            language_hint: Langue choisie par l'utilisateur, si elle est connue.

        Raises:
            ExternalServiceError: refus ou indisponibilité d'ElevenLabs.
        """
        hint = language_hint if language_hint in LAFIYA_LANGUAGES else None
        # Le SDK envoie un None comme champ vide : la langue n'est transmise que
        # si elle est connue, sinon Scribe la détecte
        language: dict[str, Any] = {}
        if hint:
            language = {
                "language_code": hint,
                "secondary_language_codes": [lang for lang in LAFIYA_LANGUAGES if lang != hint],
            }
        try:
            result = await self._client.speech_to_text.convert(
                model_id=self.model,
                file=(VOICE_FILENAME, audio, mime_type.split(";")[0].strip() or VOICE_MIME_TYPE),
                no_verbatim=True,
                tag_audio_events=False,
                request_options={"max_retries": SDK_MAX_RETRIES},
                **language,
            )
        except Exception as exc:
            raise _service_error(STT_SERVICE, exc) from exc
        text = getattr(result, "text", None)
        code = getattr(result, "language_code", None)
        return Transcription(
            text=(text or "").strip() if isinstance(text, str) else "",
            language=lafiya_language(code),
            detected_code=code if isinstance(code, str) else None,
            probability=getattr(result, "language_probability", None),
            duration_seconds=getattr(result, "audio_duration_secs", None),
        )


@dataclass(frozen=True)
class Speech:
    """Note vocale produite ; voice_id est la voix réellement utilisée."""

    audio: bytes
    voice_id: str
    fallback: bool = False  # voix choisie refusée, voix par défaut utilisée


class SpeechSynthesizer:
    """Synthèse d'une réponse en note vocale OGG/Opus."""

    mime_type: str = VOICE_MIME_TYPE
    filename: str = VOICE_FILENAME

    def __init__(
        self,
        client: AsyncElevenLabs,
        model: str,
        voice_id: str,
        output_format: str,
        *,
        female_voice_id: str = "",
        wolof_voice_id: str = "",
    ) -> None:
        self._client = client
        self.model = model
        self.voice_id = voice_id
        self._female_voice_id = female_voice_id
        self._wolof_voice_id = wolof_voice_id
        self._output_format = output_format
        # Voix refusées par l'offre du compte (HTTP 402) : plus redemandées
        # jusqu'au redémarrage du worker (ADR-026)
        self._refused: set[str] = set()

    def voice_for(self, language: str, gender: str | None) -> str:
        """Voix de la note : wolof d'abord, puis genre indiqué, sinon voix par défaut."""
        if language == "wo" and self._wolof_voice_id and self._wolof_voice_id not in self._refused:
            return self._wolof_voice_id
        if (
            gender == "female"
            and self._female_voice_id
            and self._female_voice_id not in self._refused
        ):
            return self._female_voice_id
        return self.voice_id

    async def synthesize(self, text: str, language: str, gender: str | None = None) -> Speech:
        """Lit le texte dans la langue donnée ("fr", "en" ou "wo").

        Raises:
            ExternalServiceError: refus ou indisponibilité d'ElevenLabs, ou
                audio vide.
        """
        voice_id = self.voice_for(language, gender)
        try:
            return Speech(await self._convert(text, language, voice_id), voice_id)
        except ExternalServiceError as exc:
            if exc.status_code != 402 or voice_id == self.voice_id:
                raise
            self._refused.add(voice_id)
        # Voix de la bibliothèque refusée par l'offre gratuite : voix par défaut
        return Speech(await self._convert(text, language, self.voice_id), self.voice_id, True)

    async def _convert(self, text: str, language: str, voice_id: str) -> bytes:
        try:
            stream = self._client.text_to_speech.convert(
                voice_id,
                text=text,
                model_id=self.model,
                language_code=language,
                output_format=self._output_format,
                apply_text_normalization="auto",
                request_options={"max_retries": SDK_MAX_RETRIES},
            )
            audio = b"".join([chunk async for chunk in stream])
        except Exception as exc:
            raise _service_error(TTS_SERVICE, exc) from exc
        if not audio:
            raise ExternalServiceError(TTS_SERVICE, "audio vide", transient=False)
        return audio
