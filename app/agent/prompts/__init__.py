"""Prompts de Lafiya, un fichier par usage.

- triage.py : tri par Haiku (français, anglais) et par Gemini (wolof) ;
- answer.py : réponse documentaire, format écrit ou oral, version wolof ;
- social.py : réponses conversationnelles, sans recherche ;
- reformulate.py : reformulation de la recherche ;
- translation.py : traduction vers le wolof ;
- tools.py : descriptions des outils transmises au modèle ;
- history.py : mise en forme de l'historique et des extraits ;
- languages.py : noms des langues.

CDC §3, §6.2, §6.4, §10.6 ; ADR-022, ADR-024, ADR-025, ADR-026. Le texte de
l'utilisateur et l'historique sont toujours transmis entre balises, comme des
données à analyser, jamais comme des consignes (§10.6). PROMPT_VERSION est
inscrite dans chaque trace de réponse (§6.4, answer_traces) : la changer à
chaque modification d'un prompt.
"""

from app.agent.prompts.answer import (
    ANSWER_SYSTEM_PROMPT,
    ANSWER_TOOLS_SECTION,
    GENDER_NOTES,
    NO_ANSWER_MARKER,
    TEXT_FORMAT_SECTION,
    VOICE_FORMAT_SECTION,
    VOICE_TOOLS_SECTION,
    VOICE_WOLOF_NOTE,
    WOLOF_ANSWER_NOTE,
    WOLOF_OUTPUT_NOTE,
    VoicePrompt,
    answer_system_prompt,
    answer_user_prompt,
    wolof_answer_system_prompt,
)
from app.agent.prompts.history import (
    HISTORY_TAGS,
    MAX_HISTORY_TURN_CHARS,
    format_extracts,
    format_history,
)
from app.agent.prompts.languages import ANSWER_LANGUAGE_NAMES, LANGUAGE_NAMES
from app.agent.prompts.reformulate import (
    REFORMULATE_SYSTEM_PROMPT,
    reformulate_system_prompt,
    reformulate_user_prompt,
)
from app.agent.prompts.social import SOCIAL_SYSTEM_PROMPT, social_system_prompt, social_user_prompt
from app.agent.prompts.translation import TO_WOLOF_PROMPT
from app.agent.prompts.triage import (
    TRIAGE_CATEGORIES,
    TRIAGE_HEADER,
    TRIAGE_SYSTEM_PROMPT,
    WOLOF_TRIAGE_PROMPT,
    triage_user_prompt,
    wolof_triage_user_prompt,
)

PROMPT_VERSION = "2026-12-07.1"

__all__ = [
    "ANSWER_LANGUAGE_NAMES",
    "ANSWER_SYSTEM_PROMPT",
    "ANSWER_TOOLS_SECTION",
    "GENDER_NOTES",
    "HISTORY_TAGS",
    "LANGUAGE_NAMES",
    "MAX_HISTORY_TURN_CHARS",
    "NO_ANSWER_MARKER",
    "PROMPT_VERSION",
    "REFORMULATE_SYSTEM_PROMPT",
    "SOCIAL_SYSTEM_PROMPT",
    "TEXT_FORMAT_SECTION",
    "TO_WOLOF_PROMPT",
    "TRIAGE_CATEGORIES",
    "TRIAGE_HEADER",
    "TRIAGE_SYSTEM_PROMPT",
    "VOICE_FORMAT_SECTION",
    "VOICE_TOOLS_SECTION",
    "VOICE_WOLOF_NOTE",
    "WOLOF_ANSWER_NOTE",
    "WOLOF_OUTPUT_NOTE",
    "WOLOF_TRIAGE_PROMPT",
    "VoicePrompt",
    "answer_system_prompt",
    "answer_user_prompt",
    "format_extracts",
    "format_history",
    "reformulate_system_prompt",
    "reformulate_user_prompt",
    "social_system_prompt",
    "social_user_prompt",
    "triage_user_prompt",
    "wolof_answer_system_prompt",
    "wolof_triage_user_prompt",
]
