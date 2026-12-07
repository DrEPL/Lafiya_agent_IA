"""Descriptions des outils transmises au modèle (ADR-022, ADR-025).

Le modèle lit ces textes pour décider quand appeler un outil : ce sont des
prompts, gardés ici avec les autres. Les outils eux-mêmes sont dans
app/agent/tools.py.
"""

SEARCH_TOOL_DESCRIPTION = (
    "Recherche d'autres extraits validés de documents de l'OMS sur le diabète, "
    "l'hypertension artérielle et leurs facteurs de risque. À utiliser seulement "
    "si les extraits déjà fournis ne permettent pas de répondre."
)
SEARCH_QUERY_DESCRIPTION = (
    "Requête de recherche courte, en français ou en anglais, sans nom ni détail personnel"
)
# Texte renvoyé au modèle quand la recherche n'apporte aucun extrait nouveau
NO_NEW_EXTRACT = "Aucun nouvel extrait pertinent. Réponds avec les extraits déjà fournis."

SEND_VOICE_DESCRIPTION = (
    "Envoie la réponse en note vocale. Réponse courte et orale, contrôlée "
    "avant l'envoi ; un seul envoi par message."
)
SEND_TEXT_DESCRIPTION = (
    "Envoie la réponse par écrit, si la personne le demande. Réponse contrôlée "
    "avant l'envoi ; un seul envoi par message."
)
SEND_TEXT_ARG_DESCRIPTION = "Réponse complète à envoyer à la personne, rédigée selon les règles"

PROFILE_TOOL_DESCRIPTION = (
    "Enregistre la langue de réponse que la personne vient de demander explicitement "
    "(« réponds-moi en wolof »), ou le genre qu'elle vient d'indiquer explicitement. "
    "Parler une langue n'est pas une demande. Ne jamais déduire le genre de la voix, "
    "du prénom ou du style."
)
PROFILE_GENDER_DESCRIPTION = (
    "Seulement si la personne a dit explicitement être une femme ou un homme"
)
PROFILE_LANGUAGE_DESCRIPTION = (
    "Seulement si la personne a demandé explicitement à être répondue dans cette langue"
)
