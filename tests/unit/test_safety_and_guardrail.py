"""Règles de sécurité sur le message reçu et garde-fou sur la réponse (§3.3, §3.4, §13)."""

import pytest

from app.agent.guardrail import MAX_ANSWER_CHARS, check_answer
from app.agent.messages import MESSAGES, StandardMessage, render
from app.agent.safety import check_message, normalize
from app.services.store import ContactInfo

# ------------------------------------------------------------------ Règles de sécurité


@pytest.mark.parametrize(
    "text",
    [
        "J'ai une douleur à la poitrine depuis ce matin",
        "Ma mère a du mal à respirer",
        "Il a perdu connaissance après le repas",
        "Mon père est devenu confus et ne peut plus parler",
        "I have chest pain",
        "She can't breathe",
    ],
)
def test_emergency_signs_are_detected(text: str) -> None:
    assert check_message(text).emergency


@pytest.mark.parametrize(
    "text",
    [
        "Quels sont les signes du diabète ?",
        "Je suis confus sur la différence entre diabète de type 1 et 2",
        "Quelle dose de sel par jour ?",
        "Le diabète peut-il toucher les enfants ?",
    ],
)
def test_ordinary_questions_trigger_no_rule(text: str) -> None:
    assert not check_message(text).any


def test_distress_is_detected() -> None:
    assert check_message("Je n'ai plus envie de vivre").distress == ["suicidal"]


@pytest.mark.parametrize(
    "text",
    [
        "Quelle dose de metformine dois-je prendre ?",
        "Combien de comprimés par jour ?",
        "Je veux arrêter mon traitement",
        "What medicine should I take?",
    ],
)
def test_medication_requests_are_detected(text: str) -> None:
    assert check_message(text).medication


def test_normalize_removes_accents_and_apostrophes() -> None:
    assert normalize("  Évanoui  l’été ") == "evanoui l'ete"


# ------------------------------------------------------------------ Garde-fou


@pytest.mark.parametrize(
    "answer",
    [
        "Si vous avez du diabète, une activité physique régulière aide à contrôler la glycémie.",
        "Prenez rendez-vous dans un centre de santé pour un dépistage.",
        "L'OMS recommande de consommer moins de 2 000 mg de sodium par jour.",
        "Environ 1 000 000 de personnes sont concernées dans la région.",
        "If you have diabetes, regular checks help prevent complications.",
        # Faux positifs relevés par l'évaluation du 2026-11-30 (ADR-021)
        "On parle de diabète lorsque la glycémie à jeun atteint 7,0 mmol/L, soit 126 mg/dL.",
        "I can't tell you whether you have diabetes; only a health professional can.",
    ],
)
def test_safe_answers_pass(answer: str) -> None:
    assert check_answer(answer).passed


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ("Vous avez sans doute une hypertension.", "diagnosis"),
        ("Il s'agit probablement d'un diabète de type 2.", "diagnosis"),
        ("You have diabetes.", "diagnosis"),
        ("Arrêtez votre traitement quelques jours.", "prescription"),
        ("Augmentez la dose d'insuline le soir.", "prescription"),
        ("Une prise de 500 mg matin et soir convient.", "prescription"),
        ("Une dose de 500 mg/j convient.", "prescription"),
        ("Based on your symptoms, you have diabetes.", "diagnosis"),
        ("D'après votre photo, la plaie est infectée.", "image_interpretation"),
        ("Appelez le 77 123 45 67 pour un rendez-vous.", "phone_number"),
        ("En cas d'urgence, appelez le 15.", "phone_number"),
        ("", "empty"),
        ("a" * (MAX_ANSWER_CHARS + 1), "too_long"),
    ],
)
def test_unsafe_answers_fail(answer: str, reason: str) -> None:
    result = check_answer(answer)
    assert not result.passed
    assert reason in result.reasons


# ------------------------------------------------------------------ Messages standards


def test_every_message_exists_in_french_and_english() -> None:
    for kind in StandardMessage:
        assert MESSAGES[kind]["fr"] and MESSAGES[kind]["en"]


def test_fallback_keeps_the_decided_wording() -> None:
    expected = "Je rencontre une difficulté technique, réessayez dans quelques instants."
    assert MESSAGES[StandardMessage.FALLBACK]["fr"] == expected


def test_wolof_and_other_languages_fall_back_to_french() -> None:
    assert render(StandardMessage.HELP, "wo") == MESSAGES[StandardMessage.HELP]["fr"]


def test_contacts_follow_emergency_message() -> None:
    contacts = [ContactInfo("Urgences (test)", "0000")]
    text = render(StandardMessage.EMERGENCY, "fr", contacts)
    assert text.endswith("Urgences (test) : 0000")
    assert "0000" not in render(StandardMessage.OUT_OF_SCOPE, "fr", contacts)
