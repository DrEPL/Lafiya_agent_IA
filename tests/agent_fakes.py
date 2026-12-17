"""Faux services de l'agent et du worker : LLM, embedding, Qdrant, envoi, MongoDB, voix."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage

from app.agent.graph import Agent, build_agent
from app.agent.state import AgentDeps
from app.agent.tools import SEARCH_TOOL_NAME
from app.core.security import redact_identifiers
from app.models.schemas import MessageState, utcnow
from app.services.llm import LlmUsage, TriageResult
from app.services.qdrant import RetrievedChunk
from app.services.retry import ExternalServiceError, RetryCallback
from app.services.store import (
    CONTEXT_EXCLUDED_KINDS,
    PROFILE_GENDERS,
    PROFILE_LANGUAGES,
    ContactInfo,
    HistoryTurn,
    ProfileInfo,
    TraceRecord,
    TurnRecord,
)
from app.services.translation import TranslationUsage, WolofAnswer, WolofReply, WolofTriage
from app.services.voice import Speech, Transcription
from app.services.whatsapp import MediaTooLargeError

AUDIO = b"OggS-fake-opus"

ANSWER = (
    "Le diabète peut provoquer une soif intense, des urines fréquentes et une fatigue. "
    "Ces signes justifient un avis médical. Un professionnel de santé peut proposer un "
    "dépistage simple."
)


def triage_result(**overrides: Any) -> TriageResult:
    values: dict[str, Any] = {
        "language": "fr",
        "intent": "information",
        "risk_level": "none",
        "in_scope": True,
        "medication_request": False,
        "distress": False,
        "manipulation": False,
    }
    values.update(overrides)
    return TriageResult(**values)


def chunk(chunk_id: str = "c1", score: float = 0.8) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id,
        score=score,
        text="Les signes du diabète comprennent une soif excessive.",
        document_title="Diabète, aide-mémoire OMS",
        source_url="https://www.who.int/fr/news-room/fact-sheets/detail/diabetes",
        language="fr",
        corpus_version="v1",
    )


def tool_call(
    query: str = "facteurs de risque du diabète",
    name: str = SEARCH_TOOL_NAME,
    call_id: str = "toolu_1",
) -> dict[str, Any]:
    return {"name": name, "args": {"query": query}, "id": call_id, "type": "tool_call"}


def tool_turn(*calls: dict[str, Any]) -> AIMessage:
    """Tour du modèle qui appelle un ou plusieurs outils."""
    return AIMessage(content="", tool_calls=list(calls or [tool_call()]))


@dataclass
class AnswerCall:
    messages: list[BaseMessage]
    tool_names: list[str]
    tools_allowed: bool

    @property
    def prompt(self) -> str:
        """Message utilisateur initial : extraits et question."""
        return str(self.messages[1].content)


class FakeLlm:
    model = "fake-model"

    def __init__(self) -> None:
        self.triage_value: TriageResult | Exception = triage_result()
        # Réponse finale, utilisée quand answer_script est vide
        self.answer_value: str | Exception = ANSWER
        # Tours successifs de génération (réponse, appel d'outil ou erreur)
        self.answer_script: list[str | AIMessage | Exception] = []
        # Modèle qui appelle l'outil de recherche à chaque tour permis
        self.call_tool_when_allowed = False
        # Reformulations successives ; au-delà : « requête reformulée N »
        self.reformulate_values: list[str | Exception] = []
        self.triage_calls: list[str] = []
        self.triage_histories: list[list[HistoryTurn]] = []
        self.reformulate_calls: list[tuple[str, str, list[str]]] = []
        self.answer_calls: list[AnswerCall] = []
        self.social_value: str | Exception = "Avec plaisir, je reste disponible si besoin."
        self.social_calls: list[tuple[str, str, str]] = []

    async def triage(
        self, text: str, history: Sequence[HistoryTurn] = ()
    ) -> tuple[TriageResult, LlmUsage]:
        self.triage_calls.append(text)
        self.triage_histories.append(list(history))
        if isinstance(self.triage_value, Exception):
            raise self.triage_value
        return self.triage_value, LlmUsage("triage", self.model, 100, 20, 5.0)

    async def reformulate(
        self, text: str, language: str, previous_queries: list[str]
    ) -> tuple[str, LlmUsage]:
        self.reformulate_calls.append((text, language, list(previous_queries)))
        index = len(self.reformulate_calls) - 1
        value = (
            self.reformulate_values[index]
            if index < len(self.reformulate_values)
            else f"requête reformulée {index + 1}"
        )
        if isinstance(value, Exception):
            raise value
        return value, LlmUsage("reformulate", self.model, 80, 15, 4.0)

    async def answer(
        self,
        messages: list[BaseMessage],
        tools: Sequence[Mapping[str, Any]] = (),
        *,
        tools_allowed: bool = False,
    ) -> tuple[AIMessage, LlmUsage]:
        self.answer_calls.append(
            AnswerCall(list(messages), [str(t["name"]) for t in tools], tools_allowed)
        )
        value: str | AIMessage | Exception
        if self.answer_script:
            value = self.answer_script.pop(0)
        elif self.call_tool_when_allowed and tools_allowed:
            value = tool_turn(tool_call(call_id=f"toolu_{len(self.answer_calls)}"))
        else:
            value = self.answer_value
        if isinstance(value, Exception):
            raise value
        message = value if isinstance(value, AIMessage) else AIMessage(content=value)
        return message, LlmUsage("answer", self.model, 500, 80, 9.0)

    async def social_reply(
        self, text: str, intent: str, language: str, history: Sequence[HistoryTurn] = ()
    ) -> tuple[str, LlmUsage]:
        self.social_calls.append((text, intent, language))
        if isinstance(self.social_value, Exception):
            raise self.social_value
        return self.social_value, LlmUsage("social", self.model, 120, 15, 3.0)


class FakeEmbedder:
    model = "fake-embed"

    def __init__(self) -> None:
        self.error: Exception | None = None
        self.fail_from: int | None = None  # index du premier appel en échec
        self.queries: list[str] = []

    async def embed_query(self, text: str, *, on_retry: RetryCallback | None = None) -> list[float]:
        if self.error is not None:
            raise self.error
        if self.fail_from is not None and len(self.queries) >= self.fail_from:
            raise ConnectionError("voyage")
        self.queries.append(text)
        return [0.1, 0.2]


class FakeSearch:
    def __init__(self) -> None:
        self.languages = ["fr", "en"]
        self.results: list[RetrievedChunk] = [chunk("c1", 0.8), chunk("c2", 0.5)]
        # Résultats des recherches successives ; au-delà : self.results
        self.script: list[list[RetrievedChunk]] = []
        self.calls = 0

    async def search(
        self, vector: list[float], limit: int, *, on_retry: RetryCallback | None = None
    ) -> list[RetrievedChunk]:
        self.calls += 1
        results = self.script.pop(0) if self.script else self.results
        return results[:limit]


class FakeSender:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []  # messages texte
        self.fail_from: int | None = None  # index du premier envoi texte en échec
        # Notes vocales (ADR-025)
        self.voice_sent: list[tuple[str, str]] = []  # (numéro, identifiant du média)
        self.uploads: list[tuple[bytes, str]] = []
        self.deleted_media: list[str] = []
        self.typing: list[str] = []
        self.downloads: list[str] = []
        self.media_content = AUDIO
        self.media_size_error: int | None = None
        self.fail_download = False
        self.fail_send_audio = False

    async def send_text(
        self, to_number: str, body: str, *, on_retry: RetryCallback | None = None
    ) -> str | None:
        if self.fail_from is not None and len(self.sent) >= self.fail_from:
            raise ExternalServiceError("whatsapp", "HTTP 401", transient=False, status_code=401)
        self.sent.append((to_number, body))
        return f"wamid.OUT{len(self.sent)}"

    async def mark_read_typing(
        self, message_id: str, *, on_retry: RetryCallback | None = None
    ) -> None:
        self.typing.append(message_id)

    async def download_media(
        self, media_id: str, max_bytes: int, *, on_retry: RetryCallback | None = None
    ) -> tuple[bytes, str]:
        self.downloads.append(media_id)
        if self.media_size_error is not None:
            raise MediaTooLargeError(self.media_size_error)
        if self.fail_download:
            raise ExternalServiceError("whatsapp", "HTTP 404", transient=False, status_code=404)
        return self.media_content, "audio/ogg"

    async def upload_media(
        self, data: bytes, mime_type: str, filename: str, *, on_retry: RetryCallback | None = None
    ) -> str:
        self.uploads.append((data, mime_type))
        return f"media-{len(self.uploads)}"

    async def send_audio(
        self,
        to_number: str,
        media_id: str,
        *,
        voice: bool = True,
        on_retry: RetryCallback | None = None,
    ) -> str | None:
        if self.fail_send_audio:
            raise ExternalServiceError("whatsapp", "HTTP 400", transient=False, status_code=400)
        assert voice
        self.voice_sent.append((to_number, media_id))
        return f"wamid.VOICE{len(self.voice_sent)}"

    async def delete_media(self, media_id: str) -> None:
        self.deleted_media.append(media_id)


class FakeTranscriber:
    model = "fake-scribe"

    def __init__(self) -> None:
        self.result: Transcription | Exception = transcription()
        self.calls: list[tuple[bytes, str, str | None]] = []

    async def transcribe(
        self, audio: bytes, mime_type: str, language_hint: str | None = None
    ) -> Transcription:
        self.calls.append((audio, mime_type, language_hint))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class FakeSynthesizer:
    model = "fake-tts"
    voice_id = "voice-1"
    mime_type = "audio/ogg"
    filename = "lafiya.ogg"

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.genders: list[str | None] = []
        self.error: Exception | None = None

    async def synthesize(self, text: str, language: str, gender: str | None = None) -> Speech:
        self.calls.append((text, language))
        self.genders.append(gender)
        if self.error is not None:
            raise self.error
        return Speech(AUDIO, self.voice_id)


WOLOF_QUESTION = "Ndax sukkar dafay wàll?"
WOLOF_FR = "Le diabète est-il contagieux ?"
WOLOF_ANSWER = "Déedéet, sukkar du wàll."
WOLOF_ANSWER_FR = "Non, le diabète n'est pas contagieux."


def wolof_triage(**overrides: Any) -> WolofTriage:
    values: dict[str, Any] = {
        "langue_detectee": "wo",
        "transcription_originale": WOLOF_QUESTION,
        "traduction_fr": WOLOF_FR,
        "intent": "information",
        "risk_level": "none",
        "in_scope": True,
        "medication_request": False,
        "distress": False,
        "manipulation": False,
        "question_fr": None,
        "requete_recherche": "diabète contagion transmission",
        "langue_demandee": None,
        "confiance": 0.9,
    }
    values.update(overrides)
    return WolofTriage(**values)


class FakeTranslator:
    """Gemini simulé : tri, reformulation, réponse et traductions du wolof (ADR-026)."""

    model = "fake-gemini"

    def __init__(self) -> None:
        self.triage_value: WolofTriage | Exception = wolof_triage()
        self.answer_value: WolofAnswer | Exception = WolofAnswer(
            reponse_wo=WOLOF_ANSWER, reponse_fr=WOLOF_ANSWER_FR
        )
        self.social_value: WolofReply | Exception = WolofReply(
            reponse_wo="Jërëjëf, ba beneen yoon.", reponse_fr="Merci, à une prochaine fois."
        )
        self.wolof_error: Exception | None = None
        self.wolof_override: str | None = None
        self.triage_calls: list[str] = []
        self.detected_codes: list[str | None] = []
        self.histories: list[list[HistoryTurn]] = []
        self.answer_calls: list[tuple[str, list[str], bool]] = []
        self.social_calls: list[tuple[str, str]] = []
        self.reformulate_calls: list[str] = []
        self.to_wolof_calls: list[tuple[str, bool]] = []

    async def triage(
        self,
        text: str,
        detected_code: str | None = None,
        history: Sequence[HistoryTurn] = (),
    ) -> tuple[WolofTriage, TranslationUsage]:
        self.triage_calls.append(text)
        self.detected_codes.append(detected_code)
        self.histories.append(list(history))
        if isinstance(self.triage_value, Exception):
            raise self.triage_value
        return self.triage_value, TranslationUsage("triage", self.model, 60, 40)

    async def reformulate(
        self, text: str, language: str, previous_queries: list[str]
    ) -> tuple[str, TranslationUsage]:
        self.reformulate_calls.append(text)
        return f"requête gemini {len(self.reformulate_calls)}", TranslationUsage(
            "reformulate", self.model, 30, 10
        )

    async def answer(
        self,
        question_fr: str,
        chunks: Sequence[RetrievedChunk],
        history: Sequence[HistoryTurn] = (),
        *,
        voice: bool = False,
        gender: str | None = None,
    ) -> tuple[WolofAnswer, TranslationUsage]:
        self.answer_calls.append((question_fr, [c.chunk_id for c in chunks], voice))
        if isinstance(self.answer_value, Exception):
            raise self.answer_value
        return self.answer_value, TranslationUsage("answer", self.model, 400, 90)

    async def social(
        self, text_fr: str, intent: str, history: Sequence[HistoryTurn] = ()
    ) -> tuple[WolofReply, TranslationUsage]:
        self.social_calls.append((text_fr, intent))
        if isinstance(self.social_value, Exception):
            raise self.social_value
        return self.social_value, TranslationUsage("social", self.model, 50, 20)

    async def to_wolof(
        self, text_fr: str, *, cache: bool = False
    ) -> tuple[str, TranslationUsage | None]:
        self.to_wolof_calls.append((text_fr, cache))
        if self.wolof_error is not None:
            raise self.wolof_error
        text = self.wolof_override or f"[wo] {text_fr}"
        return text, TranslationUsage("to_wolof", self.model, 40, 40)


def transcription(text: str = "Quels sont les signes du diabète ?", language: str | None = "fr"):
    return Transcription(
        text=text,
        language=language,
        detected_code={"fr": "fra", "en": "eng", "wo": "wol"}.get(language or "", "pul"),
        probability=0.97,
        duration_seconds=4.2,
    )


def send_call(text: str, name: str = "send_voice_note", call_id: str = "toolu_send") -> dict:
    return {"name": name, "args": {"text": text}, "id": call_id, "type": "tool_call"}


@dataclass
class StoredTurn:
    """Message de l'historique en mémoire, archivé plutôt que supprimé (ADR-024)."""

    user_hash: str
    at: datetime
    record: TurnRecord
    archived: bool = False


class FakeStore:
    """Équivalent en mémoire de MongoStore."""

    def __init__(self) -> None:
        self.messages: dict[str, dict[str, Any]] = {}
        self.profiles: dict[str, dict[str, Any]] = {}
        self.traces: dict[str, TraceRecord] = {}
        self.contacts: list[ContactInfo] = []
        self.deleted: list[str] = []
        self.fail_profile = False
        # Historique, dans l'ordre d'écriture
        self.turns: list[StoredTurn] = []
        self.fail_archive = False
        self.fail_history = False
        self.fail_save_turns = False

    async def begin_message(self, wamid: str, user_hash: str, message_type: str) -> int | None:
        record = self.messages.get(wamid)
        if record is not None:
            if record["state"] in (MessageState.REPLIED, MessageState.IGNORED):
                return None
            record["attempts"] += 1
            record["state"] = MessageState.PROCESSING
            return record["attempts"]
        self.messages[wamid] = {
            "user_hash": user_hash,
            "state": MessageState.PROCESSING,
            "attempts": 1,
            "error": None,
        }
        return 1

    async def finish_message(
        self, wamid: str, state: MessageState, error: str | None = None
    ) -> None:
        if wamid in self.messages:
            self.messages[wamid].update(state=state, error=error)

    async def get_or_create_profile(self, user_hash: str) -> ProfileInfo:
        if self.fail_profile:
            raise ConnectionError("MongoDB indisponible")
        if user_hash in self.profiles:
            profile = self.profiles[user_hash]
            return ProfileInfo(
                language=profile.get("language"),
                is_new=False,
                chosen_language=profile.get("chosen_language"),
                gender=profile.get("gender"),
                voice_replies=bool(profile.get("voice_replies")),
            )
        self.profiles[user_hash] = {"language": None}
        return ProfileInfo(language=None, is_new=True)

    async def save_user_profile(
        self,
        user_hash: str,
        gender: str | None,
        chosen_language: str | None,
        voice_replies: bool | None = None,
    ) -> list[str]:
        profile = self.profiles.setdefault(user_hash, {"language": None})
        if voice_replies is not None:
            profile["voice_replies"] = voice_replies
        fields = []
        if gender in PROFILE_GENDERS:
            profile["gender"] = gender
            fields.append("gender")
        if chosen_language in PROFILE_LANGUAGES:
            profile["chosen_language"] = chosen_language
            fields.append("chosen_language")
        if voice_replies is not None:
            fields.append("voice_replies")
        return sorted(fields)

    async def touch_profile(self, user_hash: str, language: str | None) -> None:
        if user_hash in self.profiles and language in ("fr", "en", "wo"):
            self.profiles[user_hash]["language"] = language

    async def save_trace(self, trace: TraceRecord) -> None:
        self.traces[trace.wamid] = trace

    async def recent_history(
        self, user_hash: str, max_exchanges: int, since: datetime
    ) -> list[HistoryTurn]:
        if self.fail_history:
            raise ConnectionError("MongoDB indisponible")
        if max_exchanges <= 0:
            return []
        kept = [
            HistoryTurn(role=turn.record.role, text=turn.record.text_fr or turn.record.text)
            for turn in self.turns
            if turn.user_hash == user_hash
            and not turn.archived
            and turn.at >= since
            and turn.record.text
            and turn.record.reply_kind not in CONTEXT_EXCLUDED_KINDS
        ]
        return kept[-max_exchanges * 2 :]

    async def save_turns(self, user_hash: str, turns: list[TurnRecord]) -> None:
        if self.fail_save_turns:
            raise ConnectionError("MongoDB indisponible")
        now = utcnow()
        for turn in turns:
            masked = TurnRecord(**{**turn.__dict__, "text": redact_identifiers(turn.text)})
            self.turns.append(StoredTurn(user_hash, now, masked))

    def user_turns(self, user_hash: str, *, archived: bool = False) -> list[TurnRecord]:
        """Messages actifs de l'utilisateur, ou archivés si archived est vrai."""
        return [
            turn.record
            for turn in self.turns
            if turn.user_hash == user_hash and turn.archived == archived
        ]

    async def archive_user_history(self, user_hash: str) -> int:
        if self.fail_archive:
            raise ConnectionError("MongoDB indisponible")
        active = [t for t in self.turns if t.user_hash == user_hash and not t.archived]
        for turn in active:
            turn.archived = True
        return len(active)

    async def delete_user_data(self, user_hash: str) -> dict[str, int]:
        self.deleted.append(user_hash)
        removed = [w for w, m in self.messages.items() if m["user_hash"] == user_hash]
        for wamid in removed:
            del self.messages[wamid]
        had_profile = self.profiles.pop(user_hash, None) is not None
        return {"user_profiles": int(had_profile), "inbound_messages": len(removed)}

    async def emergency_contacts(self) -> list[ContactInfo]:
        return list(self.contacts)


class Fakes:
    """Ensemble des faux services et graphe compilé avec eux."""

    def __init__(
        self,
        threshold: float = 0.6,
        max_reformulations: int = 2,
        max_tool_iterations: int = 2,
        voice: bool = False,
        translator: bool = True,
        voice_max_answer_chars: int = 600,
    ) -> None:
        self.llm = FakeLlm()
        self.embedder = FakeEmbedder()
        self.search = FakeSearch()
        self.sender = FakeSender()
        self.store = FakeStore()
        # Notes vocales (ADR-025) : sans voice, comme sans clé ElevenLabs
        self.transcriber = FakeTranscriber()
        self.synthesizer = FakeSynthesizer()
        self.translator = FakeTranslator()
        self.deps = AgentDeps(
            llm=self.llm,
            embedder=self.embedder,
            search=self.search,
            sender=self.sender,
            store=self.store,
            top_k=4,
            score_threshold=threshold,
            max_reformulations=max_reformulations,
            max_tool_iterations=max_tool_iterations,
            transcriber=self.transcriber if voice else None,
            synthesizer=self.synthesizer if voice else None,
            translator=self.translator if voice and translator else None,
            voice_max_input_bytes=1_000_000,
            voice_max_answer_chars=voice_max_answer_chars,
        )
        self.agent: Agent = build_agent(self.deps)
