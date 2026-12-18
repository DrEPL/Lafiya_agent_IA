"""Wolof écrit traité par Gemini, aiguillage par langue, accusés de lecture (ADR-026)."""

import json
from typing import Any

import pytest

from app.agent.delivery import Outgoing, translation_problems
from app.agent.messages import MESSAGES, StandardMessage, render
from app.agent.prompts import VOICE_TOOLS_SECTION
from app.agent.state import Route
from app.core.logging import event_logger
from app.services.retry import ExternalServiceError
from app.services.store import ContactInfo
from tests.agent_fakes import (
    ANSWER,
    WOLOF_ANSWER,
    WOLOF_ANSWER_FR,
    WOLOF_FR,
    WOLOF_QUESTION,
    Fakes,
    triage_result,
    wolof_triage,
)
from tests.conftest import PHONE

USER = "hash-wolof"


@pytest.fixture
def fakes() -> Fakes:
    return Fakes(voice=True)  # services vocaux et Gemini configurés


def text_state(text: str, **overrides: Any) -> dict[str, Any]:
    state: dict[str, Any] = {
        "wamid": "wamid.W1",
        "user_hash": USER,
        "message_type": "text",
        "text": text,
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


def bodies(fakes: Fakes) -> list[str]:
    return [body for _, body in fakes.sender.sent]


def logged() -> str:
    return json.dumps(event_logger.pending, ensure_ascii=False, default=str)


# ------------------------------------------------------------------ Branche Gemini


def haiku_says_wolof(fakes: Fakes, **overrides: Any) -> None:
    """Le triage de Haiku reconnaît du wolof (ADR-026)."""
    fakes.llm.triage_value = triage_result(language="wo", **overrides)


async def test_wolof_health_question_is_answered_by_gemini(fakes: Fakes) -> None:
    haiku_says_wolof(fakes)

    result = await fakes.agent.ainvoke(text_state(WOLOF_QUESTION))

    assert fakes.llm.triage_calls == [WOLOF_QUESTION]  # Haiku a seulement trié
    assert fakes.llm.answer_calls == []
    assert fakes.translator.triage_calls == [WOLOF_QUESTION]
    assert fakes.translator.detected_codes == [None]
    assert fakes.embedder.queries[0] == "diabète contagion transmission"
    assert fakes.translator.answer_calls == [(WOLOF_FR, ["c1"], False)]
    assert bodies(fakes) == [WOLOF_ANSWER]
    sent = result["sent_texts"][0]
    assert (sent.channel, sent.language, sent.text_fr) == ("text", "wo", WOLOF_ANSWER_FR)
    assert result["reply_kind"] == "generated" and result["guardrail_passed"] is True
    assert WOLOF_QUESTION not in logged() and WOLOF_ANSWER not in logged()


async def test_wolof_greeting_skips_the_gemini_triage(fakes: Fakes) -> None:
    haiku_says_wolof(fakes, intent="greeting", in_scope=False)

    result = await fakes.agent.ainvoke(text_state("Salaam aleekum"))

    assert fakes.translator.triage_calls == []  # classement de Haiku gardé
    assert fakes.translator.social_calls == [("Salaam aleekum", "greeting")]
    assert fakes.llm.social_calls == []
    assert bodies(fakes) == ["Jërëjëf, ba beneen yoon."]
    assert result["brain"] == "gemini" and result["reply_language"] == "wo"


async def test_not_wolof_after_all_goes_back_to_haiku(fakes: Fakes) -> None:
    haiku_says_wolof(fakes)
    fakes.translator.triage_value = wolof_triage(langue_detectee="fr")
    text = "Naka nga def pour la tension ?"

    result = await fakes.agent.ainvoke(text_state(text))

    assert result["brain"] == "haiku"
    assert fakes.llm.triage_calls == [text, text]
    assert fakes.translator.answer_calls == []
    assert bodies(fakes) == [ANSWER]


async def test_wolof_emergency_from_haiku_is_answered_in_wolof(fakes: Fakes) -> None:
    fakes.store.contacts = [ContactInfo(label="SAMU", phone="1515")]
    haiku_says_wolof(fakes, risk_level="emergency")

    result = await fakes.agent.ainvoke(text_state(WOLOF_QUESTION))

    assert result["route"] == Route.EMERGENCY
    assert fakes.translator.triage_calls == [] and fakes.search.calls == 0
    # Message standard traduit, numéros vérifiés gardés à l'identique
    expected = render(StandardMessage.EMERGENCY, "fr", fakes.store.contacts)
    assert bodies(fakes) == [f"[wo] {expected}"]


async def test_wolof_emergency_from_gemini_classification(fakes: Fakes) -> None:
    haiku_says_wolof(fakes)
    fakes.translator.triage_value = wolof_triage(risk_level="emergency")

    result = await fakes.agent.ainvoke(text_state(WOLOF_QUESTION))

    assert result["route"] == Route.EMERGENCY
    assert fakes.search.calls == 0 and fakes.translator.answer_calls == []


async def test_safety_rules_also_run_on_the_french_translation(fakes: Fakes) -> None:
    haiku_says_wolof(fakes)
    fakes.translator.triage_value = wolof_triage(
        traduction_fr="J'ai une forte douleur dans la poitrine depuis ce matin"
    )

    result = await fakes.agent.ainvoke(text_state(WOLOF_QUESTION))

    assert result["route"] == Route.EMERGENCY
    rule = next(e for e in event_logger.pending if e["event"] == "safety_rule_triggered")
    assert rule["detail"]["on"] == "fr"


async def test_translated_standard_message_keeps_its_numbers() -> None:
    item = Outgoing("emergency", "Appelez le SAMU au 15 15.", standard=True)
    assert translation_problems(item, "Wootal SAMU ci 15 15.") == []
    assert translation_problems(item, "Wootal SAMU ci 15 16.") == ["numbers_changed"]


async def test_explicit_language_request_is_saved_and_followed(fakes: Fakes) -> None:
    haiku_says_wolof(fakes)
    fakes.translator.triage_value = wolof_triage(langue_demandee="fr")

    result = await fakes.agent.ainvoke(text_state(WOLOF_QUESTION))

    assert fakes.store.profiles[USER]["chosen_language"] == "fr"
    assert result["reply_language"] == "fr"
    assert bodies(fakes) == [WOLOF_ANSWER_FR]


async def test_speaking_wolof_does_not_save_a_language(fakes: Fakes) -> None:
    haiku_says_wolof(fakes)
    await fakes.agent.ainvoke(text_state(WOLOF_QUESTION))
    assert "chosen_language" not in fakes.store.profiles.get(USER, {})


async def test_wolof_thanks_get_a_wolof_social_reply(fakes: Fakes) -> None:
    haiku_says_wolof(fakes, intent="thanks", in_scope=False)

    result = await fakes.agent.ainvoke(text_state("Jërëjëf"))

    assert fakes.translator.social_calls == [("Jërëjëf", "thanks")]
    assert fakes.translator.triage_calls == []
    assert bodies(fakes) == ["Jërëjëf, ba beneen yoon."]
    assert result["route"] == Route.SOCIAL and fakes.llm.social_calls == []


async def test_wolof_reformulation_is_done_by_gemini(fakes: Fakes) -> None:
    haiku_says_wolof(fakes)
    fakes.search.script = [[], [fakes.search.results[0]]]

    await fakes.agent.ainvoke(text_state(WOLOF_QUESTION))

    assert fakes.translator.reformulate_calls == ["diabète contagion transmission"]
    assert fakes.llm.reformulate_calls == []
    assert fakes.embedder.queries[1] == "requête gemini 1"


async def test_gemini_triage_failure_lets_haiku_answer_in_french(fakes: Fakes) -> None:
    haiku_says_wolof(fakes)
    fakes.translator.triage_value = ExternalServiceError("gemini", "HTTP 503", transient=True)

    result = await fakes.agent.ainvoke(text_state(WOLOF_QUESTION))

    assert result["brain"] == "haiku"
    assert fakes.llm.triage_calls == [WOLOF_QUESTION, WOLOF_QUESTION]
    assert bodies(fakes) == [ANSWER]


async def test_wolof_without_gemini_stays_with_haiku() -> None:
    fakes = Fakes(voice=False)
    haiku_says_wolof(fakes)

    result = await fakes.agent.ainvoke(text_state(WOLOF_QUESTION))

    assert fakes.translator.triage_calls == [] and result.get("brain") is None
    assert bodies(fakes) == [ANSWER]


async def test_chosen_wolof_translates_haiku_answers(fakes: Fakes) -> None:
    text = "Quels sont les signes du diabète ?"

    result = await fakes.agent.ainvoke(text_state(text, chosen_language="wo"))

    assert result.get("brain") != "gemini" and fakes.llm.triage_calls == [text]
    assert bodies(fakes) == [f"[wo] {ANSWER}"]
    assert result["sent_texts"][0].text_fr == ANSWER


# ------------------------------------------------------------------ Lecture et profil


async def test_text_messages_are_marked_read_with_typing() -> None:
    fakes = Fakes(voice=False)
    await fakes.agent.ainvoke(text_state("Quels sont les signes du diabète ?"))
    assert fakes.sender.typing == ["wamid.W1"]


async def test_unsupported_formats_are_not_marked_read() -> None:
    fakes = Fakes(voice=False)
    await fakes.agent.ainvoke(text_state(None, message_type="image"))
    assert fakes.sender.typing == []
    assert bodies(fakes) == [MESSAGES[StandardMessage.UNSUPPORTED_TYPE]["fr"]]


def test_profile_tool_requires_an_explicit_request() -> None:
    assert "Parler une langue n'est pas une demande" in VOICE_TOOLS_SECTION


# ------------------------------------------------------------------ Note vocale demandée par écrit


async def test_written_request_for_a_voice_note_is_honoured(fakes: Fakes) -> None:
    fakes.llm.triage_value = triage_result(voice_requested=True)
    fakes.llm.answer_value = "Le diabète donne souvent soif. Parlez-en à un soignant."

    result = await fakes.agent.ainvoke(text_state("Réponds-moi en vocal : signes du diabète ?"))

    assert result["voice_requested"] is True
    assert "lue à voix haute" in str(fakes.llm.answer_calls[0].messages[0].content)
    assert fakes.llm.answer_calls[0].tool_names == [
        "search_corpus"
    ]  # pas d'outil d'envoi à l'écrit
    assert fakes.synthesizer.calls == [
        ("Le diabète donne souvent soif. Parlez-en à un soignant.", "fr")
    ]
    assert len(fakes.sender.voice_sent) == 1 and bodies(fakes) == []


async def test_voice_request_also_applies_to_social_replies(fakes: Fakes) -> None:
    fakes.llm.triage_value = triage_result(intent="thanks", in_scope=False, voice_requested=True)

    await fakes.agent.ainvoke(text_state("Merci, réponds en vocal"))

    assert fakes.synthesizer.calls == [("Avec plaisir, je reste disponible si besoin.", "fr")]
    assert bodies(fakes) == []


async def test_wolof_written_voice_request_is_read_in_wolof(fakes: Fakes) -> None:
    haiku_says_wolof(fakes)
    fakes.translator.triage_value = wolof_triage(voice_requested=True)

    await fakes.agent.ainvoke(text_state(WOLOF_QUESTION))

    assert fakes.translator.answer_calls == [(WOLOF_FR, ["c1"], True)]
    assert fakes.synthesizer.calls == [(WOLOF_ANSWER, "wo")]
    assert bodies(fakes) == []


async def test_written_messages_stay_written_without_request(fakes: Fakes) -> None:
    await fakes.agent.ainvoke(text_state("Quels sont les signes du diabète ?"))
    assert fakes.synthesizer.calls == [] and bodies(fakes) == [ANSWER]


def test_prompts_never_claim_voice_notes_are_impossible() -> None:
    from app.agent.prompts import (
        VoicePrompt,
        answer_system_prompt,
        social_system_prompt,
        wolof_answer_system_prompt,
    )

    rule = "Ne dis jamais que tu ne \npeux pas envoyer de note vocale".replace(" \n", " ")
    for prompt in (
        answer_system_prompt("fr", None, VoicePrompt(spoken_language="fr")),
        wolof_answer_system_prompt(True),
    ):
        assert rule in " ".join(prompt.split())
    assert "ne dis jamais que tu ne peux pas envoyer de note vocale" in " ".join(
        social_system_prompt("fr").split()
    )


def test_every_answer_prompt_uses_the_public_style() -> None:
    """Écrit, vocal ou wolof : même style grand public, court (ADR-030)."""
    from app.agent.prompts import VoicePrompt, answer_system_prompt, wolof_answer_system_prompt

    for prompt in (
        answer_system_prompt("fr"),
        answer_system_prompt("en", "search_corpus"),
        answer_system_prompt("fr", None, VoicePrompt(spoken_language="wo")),
        wolof_answer_system_prompt(False),
        wolof_answer_system_prompt(True),
    ):
        flat = " ".join(prompt.split())
        assert "pas à un professionnel de santé" in flat
        assert "Ne cite ni l'OMS" in flat
        assert "60 mots au plus" in flat


# ------------------------------------------------------------------ Choix retenus (ADR-031)


def next_state(fakes: Fakes, text: str) -> dict[str, Any]:
    """Message suivant, avec les choix relus dans le profil comme le fait le worker."""
    profile = fakes.store.profiles[USER]
    return text_state(
        text,
        wamid="wamid.W2",
        chosen_language=profile.get("chosen_language"),
        voice_preferred=bool(profile.get("voice_replies")),
    )


async def test_written_language_request_is_kept_for_next_messages(fakes: Fakes) -> None:
    fakes.store.profiles[USER] = {"language": "fr"}
    fakes.llm.triage_value = triage_result(language_requested="wo")

    first = await fakes.agent.ainvoke(
        text_state("Réponds-moi en wolof stp. Le diabète touche les enfants ?")
    )

    assert fakes.store.profiles[USER]["chosen_language"] == "wo"
    assert first["reply_language"] == "wo"
    assert len(fakes.translator.to_wolof_calls) == 1

    fakes.llm.triage_value = triage_result()
    second = await fakes.agent.ainvoke(next_state(fakes, "Et la tension ?"))

    assert second["reply_language"] == "wo"
    assert len(fakes.translator.to_wolof_calls) == 2


async def test_english_request_switches_and_sticks(fakes: Fakes) -> None:
    fakes.store.profiles[USER] = {"language": "fr", "chosen_language": "wo"}
    fakes.llm.triage_value = triage_result(language_requested="en")

    result = await fakes.agent.ainvoke(text_state("Answer in English please"))

    assert fakes.store.profiles[USER]["chosen_language"] == "en"
    assert result["reply_language"] == "en" and result["language"] == "en"


async def test_voice_request_is_kept_until_written_replies_are_asked(fakes: Fakes) -> None:
    fakes.store.profiles[USER] = {"language": "fr"}
    fakes.llm.triage_value = triage_result(voice_requested=True)
    await fakes.agent.ainvoke(text_state("Réponds-moi en vocal : signes du diabète ?"))
    assert fakes.store.profiles[USER]["voice_replies"] is True

    fakes.llm.triage_value = triage_result()
    await fakes.agent.ainvoke(next_state(fakes, "Et pour la tension ?"))
    assert len(fakes.synthesizer.calls) == 2 and bodies(fakes) == []

    fakes.llm.triage_value = triage_result(text_requested=True)
    await fakes.agent.ainvoke(next_state(fakes, "Réponds par écrit maintenant"))
    assert fakes.store.profiles[USER]["voice_replies"] is False
    assert len(fakes.synthesizer.calls) == 2 and bodies(fakes) == [ANSWER]

    fakes.llm.triage_value = triage_result()
    await fakes.agent.ainvoke(next_state(fakes, "Merci, et le sel ?"))
    assert len(fakes.synthesizer.calls) == 2 and bodies(fakes) == [ANSWER, ANSWER]


async def test_wolof_triage_also_remembers_a_voice_request(fakes: Fakes) -> None:
    fakes.store.profiles[USER] = {"language": "wo"}
    haiku_says_wolof(fakes)
    fakes.translator.triage_value = wolof_triage(voice_requested=True)

    await fakes.agent.ainvoke(text_state(WOLOF_QUESTION))

    assert fakes.store.profiles[USER]["voice_replies"] is True


def test_prompts_never_refuse_a_language() -> None:
    from app.agent.prompts import answer_system_prompt, social_system_prompt

    for prompt in (answer_system_prompt("fr"), social_system_prompt("fr")):
        assert "répondre dans une langue" in " ".join(prompt.split())


async def test_a_bare_language_request_is_acknowledged_not_refused(fakes: Fakes) -> None:
    fakes.llm.triage_value = triage_result(intent="other", in_scope=False, language_requested="en")

    result = await fakes.agent.ainvoke(text_state("Answer in English please"))

    assert result["route"] == Route.SOCIAL


def test_written_answers_and_long_messages_are_split_in_paragraphs() -> None:
    """Réponses et messages standards aérés (ADR-032)."""
    from app.agent.prompts import TO_WOLOF_PROMPT, answer_system_prompt

    flat = " ".join(answer_system_prompt("fr").split())
    assert "courts paragraphes" in flat and "ligne vide" in flat
    assert "mêmes paragraphes" in " ".join(TO_WOLOF_PROMPT.split())
    for kind in (StandardMessage.WELCOME, StandardMessage.HELP, StandardMessage.DISTRESS):
        for language in ("fr", "en"):
            assert "\n\n" in MESSAGES[kind][language]
    assert MESSAGES[StandardMessage.WELCOME]["fr"].startswith("Bonjour et bienvenue sur Lafiya !")
