"""Mise en forme des données transmises aux modèles : historique et extraits.

Le texte de l'utilisateur, l'historique et les extraits sont toujours
transmis entre balises, comme des données à analyser, jamais comme des
consignes (CDC §10.6, ADR-024).
"""

from collections.abc import Sequence

# Longueur maximale d'un message de l'historique transmis au modèle
MAX_HISTORY_TURN_CHARS = 1000
HISTORY_TAGS = {"user": "utilisateur", "assistant": "lafiya"}


def format_history(history: Sequence[tuple[str, str]]) -> str:
    """Historique balisé, du plus ancien au plus récent ; vide sans historique.

    Args:
        history: Paires (rôle "user" ou "assistant", texte).
    """
    if not history:
        return ""
    lines = []
    for role, text in history:
        tag = HISTORY_TAGS.get(role, "utilisateur")
        lines.append(f"<{tag}>\n{text[:MAX_HISTORY_TURN_CHARS]}\n</{tag}>")
    body = "\n".join(lines)
    return f"<historique>\n{body}\n</historique>\n\n"


def format_extracts(extracts: list[tuple[str, str]]) -> str:
    """Extraits balisés, pour la génération et les résultats de l'outil de recherche.

    Args:
        extracts: Paires (titre du document, texte de l'extrait).
    """
    return "\n\n".join(
        f'<extrait document="{title}">\n{text}\n</extrait>' for title, text in extracts
    )
