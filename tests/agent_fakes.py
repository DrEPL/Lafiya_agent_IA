"""Faux services de l'agent et du worker : LLM, embedding, Qdrant, envoi, MongoDB."""

from typing import Any

from app.agent.graph import Agent, build_agent
from app.agent.state import AgentDeps
from app.models.schemas import MessageState
from app.services.llm import LlmUsage, TriageResult
from app.services.qdrant import RetrievedChunk
from app.services.retry import ExternalServiceError, RetryCallback
from app.services.store import ContactInfo, TraceRecord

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


class FakeLlm:
    model = "fake-model"

    def __init__(self) -> None:
        self.triage_value: TriageResult | Exception = triage_result()
        self.answer_value: str | Exception = ANSWER
        self.triage_calls: list[str] = []
        self.answer_calls: list[tuple[str, list[RetrievedChunk], str]] = []

    async def triage(self, text: str) -> tuple[TriageResult, LlmUsage]:
        self.triage_calls.append(text)
        if isinstance(self.triage_value, Exception):
            raise self.triage_value
        return self.triage_value, LlmUsage("triage", self.model, 100, 20, 5.0)

    async def answer(
        self, question: str, chunks: list[RetrievedChunk], language: str
    ) -> tuple[str, LlmUsage]:
        self.answer_calls.append((question, chunks, language))
        if isinstance(self.answer_value, Exception):
            raise self.answer_value
        return self.answer_value, LlmUsage("answer", self.model, 500, 80, 9.0)


class FakeEmbedder:
    model = "fake-embed"

    def __init__(self) -> None:
        self.error: Exception | None = None

    async def embed_query(self, text: str, *, on_retry: RetryCallback | None = None) -> list[float]:
        if self.error is not None:
            raise self.error
        return [0.1, 0.2]


class FakeSearch:
    def __init__(self) -> None:
        self.languages = ["fr", "en"]
        self.results: list[RetrievedChunk] = [chunk("c1", 0.8), chunk("c2", 0.5)]

    async def search(
        self, vector: list[float], limit: int, *, on_retry: RetryCallback | None = None
    ) -> list[RetrievedChunk]:
        return self.results[:limit]


class FakeSender:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.fail_from: int | None = None  # index du premier envoi en échec

    async def send_text(
        self, to_number: str, body: str, *, on_retry: RetryCallback | None = None
    ) -> str | None:
        if self.fail_from is not None and len(self.sent) >= self.fail_from:
            raise ExternalServiceError("whatsapp", "HTTP 401", transient=False, status_code=401)
        self.sent.append((to_number, body))
        return f"wamid.OUT{len(self.sent)}"


class FakeStore:
    """Équivalent en mémoire de MongoStore."""

    def __init__(self) -> None:
        self.messages: dict[str, dict[str, Any]] = {}
        self.profiles: dict[str, dict[str, Any]] = {}
        self.traces: dict[str, TraceRecord] = {}
        self.contacts: list[ContactInfo] = []
        self.deleted: list[str] = []
        self.fail_profile = False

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

    async def get_or_create_profile(self, user_hash: str) -> tuple[str | None, bool]:
        if self.fail_profile:
            raise ConnectionError("MongoDB indisponible")
        if user_hash in self.profiles:
            return self.profiles[user_hash]["language"], False
        self.profiles[user_hash] = {"language": None}
        return None, True

    async def touch_profile(self, user_hash: str, language: str | None) -> None:
        if user_hash in self.profiles and language in ("fr", "en", "wo"):
            self.profiles[user_hash]["language"] = language

    async def save_trace(self, trace: TraceRecord) -> None:
        self.traces[trace.wamid] = trace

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

    def __init__(self, threshold: float = 0.6) -> None:
        self.llm = FakeLlm()
        self.embedder = FakeEmbedder()
        self.search = FakeSearch()
        self.sender = FakeSender()
        self.store = FakeStore()
        self.agent: Agent = build_agent(
            AgentDeps(
                llm=self.llm,
                embedder=self.embedder,
                search=self.search,
                sender=self.sender,
                store=self.store,
                top_k=4,
                score_threshold=threshold,
            )
        )
