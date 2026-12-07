"""Notes vocales (ADR-025) : transcription, wolof, outils d'envoi, replis, worker, webhook."""

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from elevenlabs.core.api_error import ApiError

from app.agent.messages import MESSAGES, StandardMessage
from app.agent.state import Route
from app.agent.tools import SEND_VOICE_TOOL_NAME, ToolContext, build_tools
from app.core.config import Settings
from app.core.logging import event_logger
from app.core.redis import DedupState, dedup_key, payload_key, voice_media_key
from app.services.retry import ExternalServiceError
from app.services.store import ContactInfo
from app.services.translation import WolofAnswer
from app.services.voice import SpeechSynthesizer, Transcription, lafiya_language
from app.services.whatsapp import MediaTooLargeError, WhatsAppSender, parse_webhook
from app.tasks.process_message import handle_message
from app.tasks.worker import WorkerContext
from tests.agent_fakes import (
    AUDIO,
    WOLOF_ANSWER,
    WOLOF_ANSWER_FR,
    WOLOF_FR,
    WOLOF_QUESTION,
    Fakes,
    send_call,
    tool_turn,
    transcription,
    triage_result,
    wolof_triage,
)
from tests.conftest import PHONE, FakeMediaDeleter, FakeRedis, encode, message_payload, sign

USER = "hash-voice"
SHORT = (
    "Le diabète se manifeste souvent par une soif intense et une grande fatigue. "
    "Parlez-en à un soignant."
)


@pytest.fixture
def fakes() -> Fakes:
    return Fakes(voice=True)


def voice_state(**overrides: Any) -> dict[str, Any]:
    state: dict[str, Any] = {
        "wamid": "wamid.V1",
        "user_hash": USER,
        "message_type": "audio",
        "text": None,
        "media_id": "media-in",
        "media_mime": "audio/ogg; codecs=opus",
        "input_mode": "text",
        "to_number": PHONE,
        "is_new_user": False,
        "profile_language": "fr",
        "language": "fr",
        "history": [],
        "flags": [],
        "llm_usage": [],
        "timings": {},
    }
    state.update(overrides)
    return state


def names(event: str) -> list[dict[str, Any]]:
    return [e for e in event_logger.pending if e["event"] == event]


def logged() -> str:
    return json.dumps(event_logger.pending, ensure_ascii=False, default=str)


# ------------------------------------------------------------------ Services


@pytest.mark.parametrize(
    ("code", "expected"),
    [("fra", "fr"), ("eng", "en"), ("wol", "wo"), ("WO", "wo"), ("pul", None), (None, None)],
)
def test_lafiya_language(code: str | None, expected: str | None) -> None:
    assert lafiya_language(code) == expected


def test_audio_message_is_parsed_with_its_media() -> None:
    audio = {
        "from": PHONE,
        "id": "wamid.A1",
        "timestamp": "1764750000",
        "type": "audio",
        "audio": {"id": "1908647269898587", "mime_type": "audio/ogg; codecs=opus", "voice": True},
    }
    message = parse_webhook(message_payload(audio)).messages[0]
    assert (message.message_type, message.media_id, message.is_voice) == (
        "audio",
        "1908647269898587",
        True,
    )
    assert message.media_mime == "audio/ogg; codecs=opus"
    assert message.text is None


class FakeTextToSpeech:
    """Synthèse ElevenLabs simulée : les voix de la bibliothèque sont refusées (offre gratuite)."""

    def __init__(self, refused: set[str]) -> None:
        self.refused = refused
        self.voices: list[str] = []

    async def convert(self, voice_id: str, **kwargs: Any):
        self.voices.append(voice_id)
        if voice_id in self.refused:
            raise ApiError(status_code=402, body={"detail": {"code": "paid_plan_required"}})
        yield AUDIO


def synthesizer(refused: set[str] | None = None) -> tuple[SpeechSynthesizer, FakeTextToSpeech]:
    tts = FakeTextToSpeech(refused or set())
    client = SimpleNamespace(text_to_speech=tts)
    voices = SpeechSynthesizer(
        client,  # type: ignore[arg-type]
        "eleven_v4",
        "default",
        "opus_48000_32",
        female_voice_id="ropako",
        wolof_voice_id="bakumba",
    )
    return voices, tts


@pytest.mark.parametrize(
    ("language", "gender", "voice"),
    [
        ("wo", "female", "bakumba"),
        ("wo", "male", "bakumba"),
        ("wo", None, "bakumba"),
        ("fr", "female", "ropako"),
        ("en", "female", "ropako"),
        ("fr", "male", "default"),
        ("fr", None, "default"),
    ],
)
def test_voice_choice(language: str, gender: str | None, voice: str) -> None:
    assert synthesizer()[0].voice_for(language, gender) == voice


async def test_voice_refused_by_the_plan_falls_back_to_default() -> None:
    voices, tts = synthesizer(refused={"bakumba"})
    speech = await voices.synthesize("Asalaa maalekum", "wo", "female")
    assert (speech.voice_id, speech.fallback, speech.audio) == ("default", True, AUDIO)
    assert tts.voices == ["bakumba", "default"]


async def test_refused_voice_is_not_asked_again() -> None:
    voices, tts = synthesizer(refused={"bakumba"})
    await voices.synthesize("Asalaa maalekum", "wo")
    second = await voices.synthesize("Naka nga def?", "wo")
    assert tts.voices == ["bakumba", "default", "default"]
    assert (second.voice_id, second.fallback) == ("default", False)


async def test_default_voice_refusal_is_not_retried() -> None:
    voices, tts = synthesizer(refused={"default"})
    with pytest.raises(ExternalServiceError) as error:
        await voices.synthesize("Bonjour", "fr", "male")
    assert error.value.status_code == 402 and tts.voices == ["default"]


def media_client(*responses: httpx.Response) -> tuple[httpx.AsyncClient, list[httpx.Request]]:
    requests: list[httpx.Request] = []
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return queue.pop(0)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler)), requests


@pytest.fixture
def wa_settings(settings: Settings) -> Settings:
    settings.WHATSAPP_ACCESS_TOKEN = "token-test"
    settings.WHATSAPP_PHONE_NUMBER_ID = "123456"
    return settings


async def test_download_media_reads_url_then_content(wa_settings: Settings) -> None:
    http, requests = media_client(
        httpx.Response(
            200,
            json={"url": "https://lookaside.example/m", "mime_type": "audio/ogg", "file_size": 14},
        ),
        httpx.Response(200, content=AUDIO),
    )
    audio, mime = await WhatsAppSender(wa_settings, http).download_media("m1", 1000)
    assert (audio, mime) == (AUDIO, "audio/ogg")
    assert str(requests[0].url).endswith("/v27.0/m1")
    assert str(requests[1].url) == "https://lookaside.example/m"
    assert all(r.headers["Authorization"] == "Bearer token-test" for r in requests)


async def test_download_media_refuses_large_files(wa_settings: Settings) -> None:
    http, requests = media_client(
        httpx.Response(200, json={"url": "https://x", "mime_type": "audio/ogg", "file_size": 5000})
    )
    with pytest.raises(MediaTooLargeError):
        await WhatsAppSender(wa_settings, http).download_media("m1", 1000)
    assert len(requests) == 1  # le contenu n'est pas téléchargé


async def test_voice_note_upload_send_and_delete(wa_settings: Settings) -> None:
    http, requests = media_client(
        httpx.Response(200, json={"id": "media-out"}),
        httpx.Response(200, json={"messages": [{"id": "wamid.VOICE"}]}),
        httpx.Response(200, json={"success": True}),
    )
    sender = WhatsAppSender(wa_settings, http)
    media_id = await sender.upload_media(AUDIO, "audio/ogg", "lafiya.ogg")
    sent_id = await sender.send_audio(PHONE, media_id)
    await sender.delete_media(media_id)

    assert (media_id, sent_id) == ("media-out", "wamid.VOICE")
    upload, send, delete = requests
    assert str(upload.url).endswith("/123456/media")
    assert b'name="messaging_product"' in upload.content and AUDIO in upload.content
    assert json.loads(send.content)["audio"] == {"id": "media-out", "voice": True}
    assert delete.method == "DELETE" and "phone_number_id=123456" in str(delete.url)


async def test_mark_read_typing_payload(wa_settings: Settings) -> None:
    http, requests = media_client(httpx.Response(200, json={"success": True}))
    await WhatsAppSender(wa_settings, http).mark_read_typing("wamid.IN")
    assert json.loads(requests[0].content) == {
        "messaging_product": "whatsapp",
        "status": "read",
        "message_id": "wamid.IN",
        "typing_indicator": {"type": "text"},
    }


# ------------------------------------------------------------------ Graphe


async def test_text_messages_keep_only_the_search_tool(fakes: Fakes) -> None:
    state = voice_state(message_type="text", text="Quels sont les signes du diabète ?")
    await fakes.agent.ainvoke(state)
    assert fakes.llm.answer_calls[0].tool_names == ["search_corpus"]
    # Accusé de lecture et indicateur aussi pour l'écrit (ADR-026), sans transcription
    assert fakes.sender.typing == ["wamid.V1"] and fakes.transcriber.calls == []
    assert "note vocale" not in str(fakes.llm.answer_calls[0].messages[0].content)


async def test_french_voice_note_answered_by_the_send_tool(fakes: Fakes) -> None:
    fakes.llm.answer_script = [tool_turn(send_call(SHORT))]

    result = await fakes.agent.ainvoke(voice_state())

    assert fakes.sender.typing == ["wamid.V1"] and fakes.sender.downloads == ["media-in"]
    assert fakes.transcriber.calls[0][1] == "audio/ogg"
    assert fakes.llm.triage_calls == ["Quels sont les signes du diabète ?"]
    call = fakes.llm.answer_calls[0]
    assert set(call.tool_names) == {
        "search_corpus",
        "send_voice_note",
        "send_message",
        "save_user_profile",
    }
    assert "note vocale" in str(call.messages[0].content)
    assert result["delivered"] is True and result["route"] == Route.ANSWER
    assert fakes.synthesizer.calls == [(SHORT, "fr")]
    assert fakes.sender.voice_sent == [(PHONE, "media-1")] and fakes.sender.sent == []
    assert result["uploaded_media"] == [("wamid.VOICE1", "media-1")]
    assert fakes.sender.deleted_media == []  # supprimé à la remise (webhook)
    assert [(m.channel, m.text) for m in result["sent_texts"]] == [("voice", SHORT)]
    # Ni la transcription ni la réponse ne sont journalisées
    assert "signes du diabète" not in logged() and SHORT not in logged()


async def test_wolof_voice_note_is_handled_by_gemini_alone(fakes: Fakes) -> None:
    fakes.transcriber.result = transcription(WOLOF_QUESTION, "wo")

    result = await fakes.agent.ainvoke(voice_state())

    # Haiku n'est jamais appelé pour le wolof (ADR-026)
    assert fakes.llm.triage_calls == [] and fakes.llm.answer_calls == []
    assert fakes.translator.triage_calls == [WOLOF_QUESTION]
    assert fakes.embedder.queries[0] == "diabète contagion transmission"
    assert fakes.translator.answer_calls == [(WOLOF_FR, ["c1"], True)]
    assert result["brain"] == "gemini" and result["translation_fr"] == WOLOF_FR
    assert fakes.translator.to_wolof_calls == []  # réponse déjà en wolof
    assert fakes.synthesizer.calls == [(WOLOF_ANSWER, "wo")]
    sent = result["sent_texts"][0]
    assert (sent.language, sent.text_fr, sent.channel) == ("wo", WOLOF_ANSWER_FR, "voice")


async def test_text_answer_without_send_tool_is_still_read(fakes: Fakes) -> None:
    fakes.llm.answer_value = SHORT  # le modèle répond sans appeler d'outil d'envoi

    result = await fakes.agent.ainvoke(voice_state())

    assert result.get("delivered") is None and result["route"] == Route.ANSWER
    assert fakes.synthesizer.calls == [(SHORT, "fr")]
    assert len(fakes.sender.voice_sent) == 1


async def test_send_tool_runs_the_guardrail(fakes: Fakes) -> None:
    fakes.llm.answer_script = [
        tool_turn(send_call("Vous avez du diabète : prenez votre insuline."))
    ]

    result = await fakes.agent.ainvoke(voice_state())

    assert result["route"] == Route.FALLBACK
    assert fakes.sender.voice_sent == []
    assert fakes.sender.sent[-1][1] == MESSAGES[StandardMessage.FALLBACK]["fr"]
    failed = names("guardrail_failed")[0]
    assert failed["detail"]["via"] == SEND_VOICE_TOOL_NAME


async def test_too_long_voice_answer_is_sent_back_to_the_model() -> None:
    fakes = Fakes(voice=True, voice_max_answer_chars=120)
    fakes.llm.answer_script = [
        tool_turn(send_call(SHORT + " " + SHORT, call_id="t1")),
        tool_turn(send_call(SHORT, call_id="t2")),
    ]

    result = await fakes.agent.ainvoke(voice_state())

    assert result["delivered"] is True
    assert fakes.synthesizer.calls == [(SHORT, "fr")]
    refusal = result["messages"][3]  # système, question, appel, refus
    assert "trop longue" in str(refusal.content)


async def test_a_second_send_is_refused(fakes: Fakes) -> None:
    tool = next(t for t in build_tools(fakes.deps) if t.name == SEND_VOICE_TOOL_NAME)
    outcome = await tool.run(
        tool.args_model(text=SHORT),
        ToolContext(wamid="wamid.V1", state=voice_state(delivered=True)),
    )
    assert outcome.status == "already_sent" and fakes.sender.voice_sent == []


async def test_new_user_gets_written_welcome_then_voice(fakes: Fakes) -> None:
    fakes.llm.answer_script = [tool_turn(send_call(SHORT))]

    result = await fakes.agent.ainvoke(voice_state(is_new_user=True))

    assert fakes.sender.sent[0][1] == MESSAGES[StandardMessage.WELCOME]["fr"]
    assert len(fakes.sender.voice_sent) == 1
    assert result["sent"] == ["welcome", "generated"]


async def test_voice_emergency_sends_numbers_in_writing_first(fakes: Fakes) -> None:
    fakes.store.contacts = [ContactInfo(label="SAMU", phone="1515")]
    fakes.transcriber.result = transcription("J'ai une forte douleur à la poitrine", "fr")
    fakes.llm.triage_value = triage_result(risk_level="emergency")

    result = await fakes.agent.ainvoke(voice_state())

    assert result["route"] == Route.EMERGENCY
    assert "1515" in fakes.sender.sent[0][1]
    assert len(fakes.sender.voice_sent) == 1
    spoken = fakes.synthesizer.calls[0][0]
    assert "1515" not in spoken and spoken == MESSAGES[StandardMessage.EMERGENCY]["fr"]
    assert [m.channel for m in result["sent_texts"]] == ["text", "voice"]


async def test_transcription_failure_replies_in_writing(fakes: Fakes) -> None:
    fakes.transcriber.result = ExternalServiceError("elevenlabs_stt", "HTTP 500", transient=True)

    result = await fakes.agent.ainvoke(voice_state())

    assert result["route"] == Route.VOICE_NOT_UNDERSTOOD
    assert fakes.llm.triage_calls == []
    assert fakes.sender.sent[0][1] == MESSAGES[StandardMessage.VOICE_NOT_UNDERSTOOD]["fr"]
    assert fakes.synthesizer.calls == []


async def test_too_large_voice_note_is_not_transcribed(fakes: Fakes) -> None:
    fakes.sender.media_size_error = 5_000_000

    result = await fakes.agent.ainvoke(voice_state())

    assert result["route"] == Route.VOICE_NOT_UNDERSTOOD
    assert fakes.transcriber.calls == []
    assert names("voice_too_large")[0]["detail"]["bytes"] == 5_000_000


async def test_speech_synthesis_failure_falls_back_to_text(fakes: Fakes) -> None:
    fakes.synthesizer.error = ExternalServiceError("elevenlabs_tts", "HTTP 401", transient=False)
    fakes.llm.answer_script = [tool_turn(send_call(SHORT))]

    result = await fakes.agent.ainvoke(voice_state())

    assert fakes.sender.sent[-1][1] == SHORT and fakes.sender.voice_sent == []
    assert names("voice_failed")[0]["detail"]["step"] == "synthesize"
    assert [m.channel for m in result["sent_texts"]] == ["text"]


async def test_failed_audio_send_deletes_the_uploaded_media(fakes: Fakes) -> None:
    fakes.sender.fail_send_audio = True
    fakes.llm.answer_script = [tool_turn(send_call(SHORT))]

    await fakes.agent.ainvoke(voice_state())

    assert fakes.sender.deleted_media == ["media-1"]
    assert fakes.sender.sent[-1][1] == SHORT


async def test_gemini_answer_failure_sends_the_fallback_in_wolof(fakes: Fakes) -> None:
    fakes.transcriber.result = transcription(WOLOF_QUESTION, "wo")
    fakes.translator.answer_value = ExternalServiceError("gemini", "HTTP 503", transient=True)

    result = await fakes.agent.ainvoke(voice_state())

    assert result["route"] == Route.FALLBACK
    assert fakes.sender.sent[-1][1] == "[wo] " + MESSAGES[StandardMessage.FALLBACK]["fr"]


async def test_wolof_answer_with_a_dose_is_blocked(fakes: Fakes) -> None:
    fakes.transcriber.result = transcription(WOLOF_QUESTION, "wo")
    fakes.translator.answer_value = WolofAnswer(
        reponse_wo="Jëlal 500 mg metformine", reponse_fr="Le diabète se soigne."
    )

    result = await fakes.agent.ainvoke(voice_state())

    assert result["route"] == Route.FALLBACK and fakes.synthesizer.calls == []
    assert names("guardrail_failed")[0]["detail"]["reasons"] == ["wo:prescription"]


def arabic_script_transcription() -> Transcription:
    """Wolof pris pour de l'arabe et écrit en caractères arabes (essai du 2026-12-03)."""
    return Transcription(
        text="السلام عليكم. ما أنت لافية؟",
        language=None,
        detected_code="ara",
        probability=0.98,
        duration_seconds=3.6,
    )


async def test_unrecognized_language_is_identified_by_gemini(fakes: Fakes) -> None:
    fakes.transcriber.result = arabic_script_transcription()

    result = await fakes.agent.ainvoke(voice_state())

    assert fakes.translator.detected_codes == ["ara"]
    assert result["voice_language"] == "wo" and result["brain"] == "gemini"
    assert result["transcript"] == WOLOF_QUESTION  # réécrit en caractères latins
    assert fakes.synthesizer.calls == [(WOLOF_ANSWER, "wo")]


async def test_other_language_is_answered_in_french_by_haiku(fakes: Fakes) -> None:
    fakes.transcriber.result = arabic_script_transcription()
    fakes.translator.triage_value = wolof_triage(
        langue_detectee="autre",
        transcription_originale="السلام عليكم",
        traduction_fr="Bonjour, le diabète est-il contagieux ?",
    )
    fakes.llm.answer_script = [tool_turn(send_call(SHORT))]

    result = await fakes.agent.ainvoke(voice_state())

    assert result["brain"] == "haiku" and result["voice_language"] == "fr"
    assert fakes.llm.triage_calls == ["Bonjour, le diabète est-il contagieux ?"]
    assert result["translation_fr"] == "Bonjour, le diabète est-il contagieux ?"
    assert fakes.synthesizer.calls == [(SHORT, "fr")]


async def test_unrecognized_language_without_translator_is_not_understood() -> None:
    fakes = Fakes(voice=True, translator=False)
    fakes.transcriber.result = arabic_script_transcription()

    result = await fakes.agent.ainvoke(voice_state())

    assert result["route"] == Route.VOICE_NOT_UNDERSTOOD
    assert fakes.llm.triage_calls == []


async def test_wolof_without_translator_is_not_understood() -> None:
    fakes = Fakes(voice=True, translator=False)
    fakes.transcriber.result = transcription("Ndax sukkar dafay wàll?", "wo")

    result = await fakes.agent.ainvoke(voice_state())

    assert result["route"] == Route.VOICE_NOT_UNDERSTOOD
    assert fakes.llm.triage_calls == []


async def test_save_user_profile_records_only_stated_choices(fakes: Fakes) -> None:
    profile_call = {
        "name": "save_user_profile",
        "args": {"preferred_language": "wo", "gender": "female"},
        "id": "t1",
        "type": "tool_call",
    }
    fakes.llm.answer_script = [tool_turn(profile_call), tool_turn(send_call(SHORT, call_id="t2"))]

    result = await fakes.agent.ainvoke(voice_state())

    assert fakes.store.profiles[USER] == {
        "language": None,
        "chosen_language": "wo",
        "gender": "female",
    }
    assert result["reply_language"] == "wo"
    assert fakes.synthesizer.calls == [(f"[wo] {SHORT}", "wo")]
    profile_event = next(
        e for e in names("tool_called") if e["detail"]["tool"] == "save_user_profile"
    )
    assert profile_event["detail"]["fields"] == ["chosen_language", "gender"]
    assert "female" not in json.dumps(profile_event["detail"])


async def test_user_gender_reaches_the_voice_choice(fakes: Fakes) -> None:
    fakes.llm.answer_script = [tool_turn(send_call(SHORT))]
    await fakes.agent.ainvoke(voice_state(gender="female"))
    assert fakes.synthesizer.genders == ["female"]
    assert names("tts_completed")[0]["detail"]["voice_fallback"] is False


async def test_chosen_language_guides_the_transcription(fakes: Fakes) -> None:
    fakes.llm.answer_script = [tool_turn(send_call(SHORT))]
    await fakes.agent.ainvoke(voice_state(chosen_language="wo"))
    assert fakes.transcriber.calls[0][2] == "wo"


async def test_audio_without_voice_services_stays_unsupported() -> None:
    fakes = Fakes(voice=False)
    result = await fakes.agent.ainvoke(voice_state())
    assert result["route"] == Route.UNSUPPORTED
    assert fakes.sender.typing == []


# ------------------------------------------------------------------ Worker


@pytest.fixture
def ctx(settings: Settings, fake_redis: FakeRedis, fakes: Fakes) -> WorkerContext:
    return WorkerContext(
        settings=settings,
        redis=fake_redis,  # type: ignore[arg-type]
        store=fakes.store,
        agent=fakes.agent,
        sender=fakes.sender,
    )


async def deposit_audio(redis: FakeRedis, wamid: str) -> None:
    await redis.set(dedup_key(wamid), DedupState.PROCESSING, nx=True, ex=604800)
    payload = {
        "from_number": PHONE,
        "message_type": "audio",
        "text": None,
        "reply_id": None,
        "media_id": "media-in",
        "media_mime": "audio/ogg; codecs=opus",
    }
    await redis.set(payload_key(wamid), json.dumps(payload), ex=86400)


async def test_worker_keeps_text_history_and_tracks_media(
    ctx: WorkerContext, fake_redis: FakeRedis, fakes: Fakes
) -> None:
    fakes.store.profiles[USER] = {"language": "fr"}
    fakes.transcriber.result = transcription(f"{WOLOF_QUESTION} 77 123 45 67", "wo")
    fakes.translator.triage_value = wolof_triage(
        transcription_originale=f"{WOLOF_QUESTION} 77 123 45 67"
    )
    await deposit_audio(fake_redis, "wamid.V9")

    await handle_message("wamid.V9", USER, "audio", ctx)

    user_turn, reply = fakes.store.user_turns(USER)
    assert (user_turn.channel, user_turn.message_type) == ("voice", "audio")
    assert user_turn.text == f"{WOLOF_QUESTION} [numéro masqué]"
    assert user_turn.text_fr == WOLOF_FR
    assert (reply.channel, reply.language) == ("voice", "wo")
    assert (reply.text, reply.text_fr) == (WOLOF_ANSWER, WOLOF_ANSWER_FR)
    assert await fake_redis.get(voice_media_key("wamid.VOICE1")) == "media-1"
    trace = fakes.store.traces["wamid.V9"]
    assert trace.input_mode == "voice" and trace.model_id == "fake-gemini"
    assert fakes.store.profiles[USER]["language"] == "wo"


# ------------------------------------------------------------------ Webhook


async def test_delivered_voice_note_media_is_released(
    client: httpx.AsyncClient, fake_redis: FakeRedis, media_deleter: FakeMediaDeleter
) -> None:
    await fake_redis.set(voice_media_key("wamid.VOICE1"), "media-1", ex=60)
    statuses = [
        {"id": "wamid.VOICE1", "status": "sent", "recipient_id": PHONE},
        {"id": "wamid.VOICE1", "status": "delivered", "recipient_id": PHONE},
        {"id": "wamid.VOICE1", "status": "read", "recipient_id": PHONE},
    ]
    body = encode(message_payload(statuses=statuses))

    response = await client.post(
        "/webhook", content=body, headers={"X-Hub-Signature-256": sign(body)}
    )

    assert response.status_code == 200
    assert media_deleter.media_ids == ["media-1"]
    assert await fake_redis.get(voice_media_key("wamid.VOICE1")) is None
