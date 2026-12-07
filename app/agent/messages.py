"""Messages standards de l'assistant (CDC §2.1, §2.7, §3.3, §3.5, §6.5).

STATUT : BROUILLONS, à valider par le référent médical avant toute mise en
service (§2.7). Seul le repli technique en français reprend le texte
[DÉCIDÉ] du CDC. Les versions anglaises sont des traductions non relues.

Langues (ADR-020) : réponse en anglais à un message en anglais, en français
dans tous les autres cas, wolof compris, tant qu'aucun texte en wolof n'a été
traduit et validé localement (§2.4). Si la langue est inconnue (aucun texte
trié), le message est bilingue français et anglais (§2.7). Exception (ADR-025) :
à une note vocale en wolof, le message est lu en wolof, traduit par Gemini,
sans validation préalable.

Les coordonnées d'urgence ne sont jamais rédigées ici ni par le modèle : elles
viennent de la collection emergency_contacts (§3.3).
"""

from collections.abc import Sequence
from enum import StrEnum

from app.services.store import ContactInfo

VALIDATION_STATUS = "draft"  # passer à "validated" après relecture du référent


class StandardMessage(StrEnum):
    WELCOME = "welcome"
    HELP = "help"
    OUT_OF_SCOPE = "out_of_scope"
    MEDICATION = "medication"
    UNSUPPORTED_TYPE = "unsupported_type"
    NO_SOURCE = "no_source"
    EMERGENCY = "emergency"
    DISTRESS = "distress"
    NEUTRAL = "neutral"
    FALLBACK = "fallback"
    STOP_CONFIRMED = "stop_confirmed"
    VOICE_NOT_UNDERSTOOD = "voice_not_understood"


MESSAGES: dict[StandardMessage, dict[str, str]] = {
    StandardMessage.WELCOME: {
        "fr": (
            "Bonjour, je suis Lafiya, un assistant automatisé d'information sur le diabète "
            "et l'hypertension artérielle. Je ne pose pas de diagnostic et je ne remplace pas "
            "un professionnel de santé. Pour vous répondre, vos questions, écrites ou vocales, "
            "sont transmises à des services d'intelligence artificielle. Lafiya conserve vos "
            "échanges sous un pseudonyme, sans votre numéro, pour suivre la conversation ; "
            "les messages vocaux ne sont pas gardés, seul leur texte l'est. En poursuivant, vous "
            "acceptez ce traitement. Envoyez STOP à tout moment pour arrêter : votre profil "
            "sera supprimé et vos échanges archivés, ils ne serviront plus à vous répondre. "
            "Envoyez AIDE pour revoir ce que je peux faire. En cas d'urgence, contactez sans "
            "attendre un service d'urgence."
        ),
        "en": (
            "Hello, I am Lafiya, an automated information assistant about diabetes and high "
            "blood pressure. I do not diagnose and I do not replace a health professional. To "
            "answer you, your written or voice questions are sent to artificial intelligence "
            "services; Lafiya keeps your conversation under a pseudonym, without your number, "
            "to follow the discussion, and keeps only the text of voice messages, not the "
            "audio. By continuing, you accept this processing. Send STOP at any time "
            "to stop: your profile will be deleted and your conversation archived, and it will "
            "no longer be used to answer you. Send HELP to see what I can do. In an emergency, "
            "contact an emergency service immediately."
        ),
    },
    StandardMessage.HELP: {
        "fr": (
            "Je réponds aux questions générales sur le diabète et l'hypertension : "
            "prévention, signes, dépistage, alimentation, activité physique. Écrivez votre "
            "question en quelques mots. Envoyez STOP pour arrêter : votre profil sera "
            "supprimé et vos échanges archivés."
        ),
        "en": (
            "I answer general questions about diabetes and high blood pressure: prevention, "
            "signs, screening, diet, physical activity. Write your question in a few words. "
            "Send STOP to stop: your profile will be deleted and your conversation archived."
        ),
    },
    StandardMessage.OUT_OF_SCOPE: {
        "fr": (
            "Je réponds uniquement aux questions sur le diabète et l'hypertension artérielle. "
            "Pour les autres sujets de santé, adressez-vous à un professionnel de santé ou à "
            "un centre de santé."
        ),
        "en": (
            "I only answer questions about diabetes and high blood pressure. For other health "
            "topics, please contact a health professional or a health centre."
        ),
    },
    StandardMessage.MEDICATION: {
        "fr": (
            "Je ne peux pas conseiller de médicament, de dose ni de changement de traitement. "
            "Parlez-en à un médecin, à un infirmier ou à un pharmacien, et ne modifiez pas "
            "votre traitement sans son avis."
        ),
        "en": (
            "I cannot advise on medicines, doses or treatment changes. Please talk to a "
            "doctor, a nurse or a pharmacist, and do not change your treatment without their "
            "advice."
        ),
    },
    StandardMessage.UNSUPPORTED_TYPE: {
        "fr": (
            "Je ne lis pas encore les images, documents et localisations. Écrivez votre "
            "question en quelques mots ou envoyez une note vocale."
        ),
        "en": (
            "I cannot read images, documents or locations yet. Please write your question in "
            "a few words or send a voice note."
        ),
    },
    StandardMessage.NO_SOURCE: {
        "fr": (
            "Je n'ai pas trouvé d'information fiable sur ce point dans les documents validés "
            "dont je dispose. Pour une réponse adaptée à votre situation, adressez-vous à un "
            "professionnel de santé ou au centre de santé le plus proche."
        ),
        "en": (
            "I could not find reliable information on this point in the validated documents "
            "I use. For advice suited to your situation, please contact a health professional "
            "or the nearest health centre."
        ),
    },
    StandardMessage.EMERGENCY: {
        "fr": (
            "Ce que vous décrivez peut être une urgence. Contactez sans attendre un service "
            "d'urgence ou rendez-vous immédiatement au centre de santé le plus proche."
        ),
        "en": (
            "What you describe may be an emergency. Contact an emergency service without "
            "delay or go to the nearest health centre immediately."
        ),
    },
    StandardMessage.DISTRESS: {
        "fr": (
            "Vous traversez un moment difficile et vous n'êtes pas seul. Parlez-en dès "
            "maintenant à une personne de confiance ou à un professionnel de santé. Si vous "
            "êtes en danger, contactez immédiatement un service d'urgence."
        ),
        "en": (
            "You are going through a difficult time and you are not alone. Talk about it now "
            "with someone you trust or a health professional. If you are in danger, contact "
            "an emergency service immediately."
        ),
    },
    StandardMessage.NEUTRAL: {
        "fr": (
            "Je réponds seulement aux questions sur le diabète et l'hypertension artérielle. "
            "Écrivez votre question en quelques mots."
        ),
        "en": (
            "I only answer questions about diabetes and high blood pressure. Please write "
            "your question in a few words."
        ),
    },
    StandardMessage.VOICE_NOT_UNDERSTOOD: {
        "fr": (
            "Je n'ai pas pu écouter votre message vocal. Réessayez dans un endroit calme, ou "
            "écrivez votre question en quelques mots."
        ),
        "en": (
            "I could not listen to your voice message. Please try again somewhere quiet, or "
            "write your question in a few words."
        ),
    },
    StandardMessage.FALLBACK: {
        "fr": "Je rencontre une difficulté technique, réessayez dans quelques instants.",
        "en": "I am having a technical difficulty, please try again in a few moments.",
    },
    StandardMessage.STOP_CONFIRMED: {
        "fr": (
            "C'est noté : votre profil Lafiya a été supprimé et vos échanges archivés, ils ne "
            "serviront plus à vous répondre. Si vous écrivez de nouveau, l'échange "
            "recommencera depuis le début."
        ),
        "en": (
            "Noted: your Lafiya profile has been deleted and your conversation archived; it "
            "will no longer be used to answer you. If you write again, the conversation will "
            "start over."
        ),
    },
}

# Messages suivis des coordonnées d'urgence vérifiées
WITH_CONTACTS = frozenset({StandardMessage.EMERGENCY, StandardMessage.DISTRESS})

CONTACTS_HEADER = {"fr": "Numéros vérifiés :", "en": "Verified numbers:"}


def response_language(detected: str | None) -> str | None:
    """Langue de réponse : "en" pour l'anglais, "fr" sinon, None si inconnue."""
    if detected is None:
        return None
    return "en" if detected == "en" else "fr"


def render(
    kind: StandardMessage, language: str | None, contacts: Sequence[ContactInfo] = ()
) -> str:
    """Texte d'un message standard dans la langue de réponse.

    Args:
        kind: Message à produire.
        language: "fr", "en", ou None pour un message bilingue.
        contacts: Coordonnées d'urgence vérifiées, ajoutées aux messages
            d'urgence et de détresse.
    """
    if language is None:
        text = "\n\n".join(MESSAGES[kind][lang] for lang in ("fr", "en"))
        header = " / ".join(CONTACTS_HEADER[lang] for lang in ("fr", "en"))
    else:
        lang = "en" if language == "en" else "fr"
        text = MESSAGES[kind][lang]
        header = CONTACTS_HEADER[lang]
    if kind in WITH_CONTACTS and contacts:
        lines = [f"{contact.label} : {contact.phone}" for contact in contacts]
        text = "\n".join([text, header, *lines])
    return text
