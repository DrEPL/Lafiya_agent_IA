"""Détection de la langue d'un document du corpus avant l'ingestion (ADR-023).

Le corpus est en français et en anglais (CDC §7.2). Un document dont le texte
n'est pas dans la langue déclarée au catalogue révèle une erreur de source
(handle IRIS vers un autre document, version dans une autre langue) : il est
écarté de l'ingestion au lieu d'être indexé sous une langue fausse.

Méthode : part de lettres latines, puis fréquence de mots-outils propres à
chaque langue. Sans dépendance ; suffisant pour distinguer des documents
entiers, pas des phrases isolées.
"""

import re

# Mots-outils fréquents et propres à chaque langue (les mots communs à
# plusieurs langues, comme « de », « la » ou « que », sont exclus)
_STOPWORDS: dict[str, frozenset[str]] = {
    "fr": frozenset(
        "les des une est pour dans avec qui sont pas aux du au sur ces cette leur être".split()
    ),
    "en": frozenset("the and of to is are for with that this from by be which or".split()),
    "es": frozenset("los las del el una para por con como más sus y".split()),
    "pt": frozenset("os das uma não com em do da são pelo".split()),
    "de": frozenset("der die und das nicht mit ist zu den von für auf".split()),
}
_WORD = re.compile(r"[a-zà-öø-ÿ]+")
# Échantillon analysé : le début suffit et borne le coût sur les gros rapports
_SAMPLE_CHARS = 50_000
# En dessous, le texte est trop court pour conclure
_MIN_HITS = 30
_MIN_LATIN_SHARE = 0.5


def detect_language(text: str) -> str | None:
    """Langue d'un texte : "fr", "en", une autre langue, ou None si indéterminée.

    Returns:
        "fr" ou "en" pour les langues du corpus ; "es", "pt", "de" ou "other"
        (écriture non latine, par exemple arabe, russe ou chinois) sinon ;
        None si le texte est trop court pour conclure.
    """
    sample = text[:_SAMPLE_CHARS]
    letters = [char for char in sample if char.isalpha()]
    if len(letters) < 200:
        return None
    latin = sum(1 for char in letters if char.isascii() or "À" <= char <= "ɏ")
    if latin / len(letters) < _MIN_LATIN_SHARE:
        return "other"

    hits = dict.fromkeys(_STOPWORDS, 0)
    for word in _WORD.findall(sample.lower()):
        for language, words in _STOPWORDS.items():
            if word in words:
                hits[language] += 1
    best = max(hits, key=lambda language: hits[language])
    if hits[best] < _MIN_HITS:
        return None
    return best
