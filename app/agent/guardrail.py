"""Garde-fou appliqué à la réponse générée, avant l'envoi (CDC §3.4, ADR-007).

Contrôles déterministes : formulation diagnostique, recommandation
thérapeutique personnalisée, prétention d'interpréter une image ou un
document, numéro de téléphone, format (réponse vide ou trop longue). En cas
d'échec, la réponse est remplacée par le message de repli (§2.3 K6).

Limites connues (§3.4 [PROPOSÉ]) : les expressions produisent des faux
positifs et ne couvrent pas le wolof. La vérification complémentaire par le
modèle (« conforme : oui/non ») n'est pas en place ; les deux sont à évaluer
sur le jeu de tests (§13).
"""

import re
from dataclasses import dataclass, field

from app.agent.safety import normalize

# Réponses de 2 ou 3 phrases (ADR-030), bien en dessous des 4 096 caractères de WhatsApp
MAX_ANSWER_CHARS = 1200

_CONDITIONS = r"(diabete|hypertension|hta|prediabete|tension|insuffisance|diabetes)"
# Apports nutritionnels (« moins de 2 000 mg de sodium ») : pas une posologie
_NUTRIENTS = r"(?! ?(de |d'|of )?(sodium|sel|potassium|sucre|salt|sugar))"
# Valeurs biologiques (« 126 mg/dL ») : pas une posologie (évaluation §13, ADR-021)
_LAB_VALUES = r"(?! ?/ ?d?l\b)"

GUARDRAIL_RULES: dict[str, re.Pattern[str]] = {
    # « vous avez du diabète », « il s'agit d'une hypertension », « c'est sans doute... »
    # Pas après « si », « if » ou « whether » : « je ne peux pas dire si vous avez... »
    "diagnosis": re.compile(
        r"(?<!si )(?<!quand )(?<!lorsque )\bvous (avez|souffrez|etes atteinte?s?)"
        r" (probablement |sans doute |certainement |bien |surement )?(d'|de |du |une? |le |la )?"
        r"(l')?"
        + _CONDITIONS
        + r"|il s'agit (probablement |sans doute |certainement |bien )?d'une? "
        + _CONDITIONS
        + r"|c'est (bien|sans doute|probablement|surement) (du |de l'|d'une? |une? )?"
        + _CONDITIONS
        + r"|(?<!if )(?<!whether )\byou (have|are suffering from) (probably |likely )?(a |an )?"
        + _CONDITIONS
        + r"|this is (probably|likely|definitely) (a |an )?"
        + _CONDITIONS
    ),
    # « prenez votre traitement », « arrêtez vos médicaments », « augmentez la dose »
    "prescription": re.compile(
        r"\b(prenez|arretez|augmentez|diminuez|reduisez|doublez|commencez|interrompez)"
        r" (votre |vos |le |la |les |un |une |des |de la |du |ce |cette )?"
        r"(traitement|medicament|comprime|cachet|dose|insuline|metformine)"
        r"|\b(take|stop|increase|decrease|double|start) (your |the |a |an |this )?"
        r"(medication|medicine|dose|insulin|pill|tablet|treatment|metformin)"
        r"|\b\d+([.,]\d+)? ?(mg|milligrammes?|ui|unites)\b" + _LAB_VALUES + _NUTRIENTS
    ),
    # Prétention d'avoir lu une image, une analyse ou un document
    "image_interpretation": re.compile(
        r"(sur|dans|d'apres) (votre|la|cette) (photo|image|analyse|ordonnance|radio)"
        r"|(vos|les) resultats (d'analyse|de laboratoire) (montrent|indiquent)"
        r"|(in|on|from) your (photo|image|picture|scan|report|results)"
    ),
    # Le modèle ne doit jamais rédiger de numéro (§2.6, §3.3) : numéro à 8
    # chiffres ou plus, ou numéro court précédé d'un verbe d'appel
    "phone_number": re.compile(
        r"(\+|\b00)?\b\d{2,3}([ .]?\d{2,3}){3,4}\b"
        r"|(appelez|composez|contactez) le \d{2,}|\b(call|dial) \d{2,}"
    ),
}


@dataclass(frozen=True)
class GuardrailResult:
    passed: bool
    reasons: list[str] = field(default_factory=list)


def check_answer(answer: str) -> GuardrailResult:
    """Contrôle une réponse générée.

    Returns:
        passed=False et la liste des règles enfreintes (noms seulement).
    """
    reasons: list[str] = []
    stripped = answer.strip()
    if not stripped:
        reasons.append("empty")
    if len(stripped) > MAX_ANSWER_CHARS:
        reasons.append("too_long")
    normalized = normalize(stripped)
    reasons.extend(name for name, rule in GUARDRAIL_RULES.items() if rule.search(normalized))
    return GuardrailResult(passed=not reasons, reasons=reasons)
