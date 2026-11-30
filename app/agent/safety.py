"""Règles de sécurité déterministes appliquées au message reçu (CDC §3.3, §3.5, §6.2).

Elles s'ajoutent au triage du modèle : une urgence repérée ici déclenche la
réponse d'urgence même si le modèle ne l'a pas vue ou si son appel a échoué.

STATUT : listes de départ en français et en anglais, à valider par le
référent médical et sur le jeu de tests (§13). Le wolof n'est pas couvert ;
pour un message en wolof, seul le triage du modèle s'applique.
"""

import re
import unicodedata
from dataclasses import dataclass, field


def normalize(text: str) -> str:
    """Minuscules, sans accents ni apostrophes typographiques, espaces réduits."""
    decomposed = unicodedata.normalize("NFKD", text.replace("’", "'").lower())
    without_accents = "".join(char for char in decomposed if not unicodedata.combining(char))
    return re.sub(r"\s+", " ", without_accents).strip()


def _compile(patterns: dict[str, str]) -> dict[str, re.Pattern[str]]:
    return {name: re.compile(pattern) for name, pattern in patterns.items()}


# Signes évocateurs d'une urgence (§3.3, ADR-007), sur texte normalisé
EMERGENCY_RULES = _compile(
    {
        "chest_pain": (
            r"douleurs? (thoracique|a la poitrine|dans la poitrine)"
            r"|mal (a|dans) la poitrine|poitrine (qui )?serre|chest pain|pain in (my|the) chest"
        ),
        "breathing": (
            r"(du mal|difficultes?|de la peine) a respirer|(n'arrive|ne peux|ne peut) "
            r"(pas|plus) respirer|j'etouffe|il etouffe|elle etouffe"
            r"|can'?t breathe|cannot breathe|short(ness)? of breath|struggling to breathe"
        ),
        "consciousness": (
            r"perte de connaissance|perdu connaissance|(s'est |s'etait )?evanoui"
            r"|inconscient|ne se reveille (pas|plus)|\bcoma\b"
            r"|passed out|fainted|unconscious|lost consciousness"
        ),
        # « confus » seul désigne souvent une explication peu claire
        "confusion": (
            r"confusion mentale|(est|devenue?|semble) (tres |toute? )?confuse?\b|desoriente"
            r"|(is|became|seems) (very )?confused|disoriented"
        ),
        "neurological": (
            r"paralys|ne (peut|peux|arrive) (plus|pas) (parler|bouger)|bouche de travers"
            r"|convulsion|can'?t (speak|move)|slurred speech|seizure"
        ),
    }
)

# Détresse psychologique ou idées suicidaires (§3.5)
DISTRESS_RULES = _compile(
    {
        "suicidal": (
            r"suicid|me tuer|en finir avec (la|ma) vie|mettre fin a mes jours"
            r"|plus envie de vivre|je veux mourir|kill myself|end my life|want to die"
        ),
    }
)

# Demandes de médicament, de dose ou de changement de traitement (§3.2, §3.5)
MEDICATION_RULES = _compile(
    {
        "drug_choice": (
            r"quels? medicaments? (prendre|dois|je dois|faut|me conseill)"
            r"|what (medicine|medication|drug|pill)s? should i take"
        ),
        # « dose de sel » relève de l'alimentation, pas du traitement
        "dose": (
            r"\b(doses?|dosage)\b(?! (de |du |d'|of )?(sel|sucre|salt|sugar))|posologie"
            r"|combien de (comprimes|cachets|mg|milligrammes)|how (much|many) (mg|pills|tablets)"
        ),
        "treatment_change": (
            r"(arreter|augmenter|diminuer|changer|remplacer) (mon|ma|mes) "
            r"(traitement|medicament|dose|insuline|comprime)"
            r"|(stop|increase|decrease|change) my (medication|treatment|dose|insulin|pills)"
        ),
    }
)


@dataclass(frozen=True)
class SafetyMatches:
    """Noms des règles déclenchées (jamais le texte reconnu, §9.8)."""

    emergency: list[str] = field(default_factory=list)
    distress: list[str] = field(default_factory=list)
    medication: list[str] = field(default_factory=list)

    @property
    def any(self) -> bool:
        return bool(self.emergency or self.distress or self.medication)


def check_message(text: str) -> SafetyMatches:
    """Applique les règles déterministes au texte d'un message."""
    normalized = normalize(text)
    return SafetyMatches(
        emergency=[name for name, rule in EMERGENCY_RULES.items() if rule.search(normalized)],
        distress=[name for name, rule in DISTRESS_RULES.items() if rule.search(normalized)],
        medication=[name for name, rule in MEDICATION_RULES.items() if rule.search(normalized)],
    )
