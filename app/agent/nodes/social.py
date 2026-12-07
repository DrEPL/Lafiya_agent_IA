"""Réponses conversationnelles, sans recherche (ADR-026).

Salutation, remerciement, accord, hésitation, ambiguïté, conclusion, prise de
congé et question hors périmètre : réponse courte générée par Haiku (français,
anglais) ou par Gemini (wolof, avec sa traduction française). Le prompt
interdit toute information de santé et les relances systématiques ; une
hésitation ou une ambiguïté appelle une question de clarification.

Toute réponse passe le garde-fou (pour Gemini : sur la traduction française,
et ses règles chiffrées sur le wolof). Échec de génération ou du garde-fou :
le message standard de la branche part (aide, hors périmètre, message neutre).
Au premier contact, l'accueil répond déjà à une salutation.
"""

import time

from app.agent.delivery import reply_language_of, writing_language
from app.agent.guardrail import check_answer
from app.agent.messages import StandardMessage, render
from app.agent.nodes.common import add_timing, log_llm_call, log_step_failure
from app.agent.nodes.wolof import gemini_usage, log_gemini_call
from app.agent.state import AgentDeps, AgentState, Route
from app.core.logging import event_logger
from app.models.schemas import LogLevel

STANDARD_FALLBACK = {
    Route.GREETING: StandardMessage.HELP,
    Route.OUT_OF_SCOPE: StandardMessage.OUT_OF_SCOPE,
    Route.SOCIAL: StandardMessage.NEUTRAL,
}
SOCIAL_ROUTES = frozenset(STANDARD_FALLBACK)


def social_intent(state: AgentState) -> str:
    route = state.get("route")
    if route == Route.OUT_OF_SCOPE:
        return "out_of_scope"
    if route == Route.GREETING:
        return "greeting"
    return str(state.get("intent") or "ambiguous")


async def social(state: AgentState, deps: AgentDeps) -> AgentState:
    """Compose une réponse conversationnelle courte, ou le message standard de repli."""
    wamid = state["wamid"]
    route = state.get("route") or Route.SOCIAL
    if route == Route.GREETING and state.get("is_new_user"):
        return {"final_answer": None, "reply_kind": None}

    intent = social_intent(state)
    history = state.get("history") or []
    usage = list(state.get("llm_usage", []))
    started = time.perf_counter()
    gemini = state.get("brain") == "gemini" and deps.translator is not None
    text_fr: str | None = None
    try:
        if gemini and deps.translator is not None:
            reply, call = await deps.translator.social(
                state.get("translation_fr") or state.get("text") or "", intent, history
            )
            llm = gemini_usage(call, started)
            log_gemini_call(wamid, llm)
            usage.append(llm)
            if reply_language_of(state) == "wo":
                answer, language, text_fr = reply.reponse_wo.strip(), "wo", reply.reponse_fr.strip()
            else:
                answer, language = reply.reponse_fr.strip(), "fr"
            reasons = check_answer(reply.reponse_fr).reasons + check_answer(answer).reasons
        else:
            language = writing_language(state)
            answer, call = await deps.llm.social_reply(
                state.get("text") or "", intent, language, history
            )
            log_llm_call(wamid, call)
            usage.append(call)
            reasons = check_answer(answer).reasons
    except Exception as exc:
        log_step_failure(wamid, "social_reply", exc)
        return _standard(state, route, usage, started)

    timings = add_timing(state.get("timings"), "social", started)
    if reasons or not answer:
        event_logger.emit(
            "guardrail_failed",
            level=LogLevel.WARNING,
            message_id=wamid,
            detail={"reasons": sorted(set(reasons)) or ["empty"], "via": "social"},
        )
        return _standard(state, route, usage, started)
    event_logger.emit(
        "social_reply_generated",
        message_id=wamid,
        detail={
            "intent": intent,
            "brain": "gemini" if gemini else "haiku",
            "language": language,
            "chars": len(answer),
        },
    )
    return {
        "final_answer": answer,
        "final_language": language,
        "final_text_fr": text_fr,
        "reply_kind": "social",
        "llm_usage": usage,
        "timings": timings,
    }


def _standard(state: AgentState, route: Route, usage: list, started: float) -> AgentState:
    """Message standard de la branche, quand la réponse générée n'est pas utilisable."""
    kind = STANDARD_FALLBACK.get(route, StandardMessage.NEUTRAL)
    language = state.get("language")
    reply: AgentState = {
        "final_answer": render(kind, language),
        "reply_kind": kind,
        "llm_usage": usage,
        "timings": add_timing(state.get("timings"), "social", started),
    }
    if state.get("input_mode") == "voice":
        reply["voice_text"] = render(kind, language or "fr")
    return reply
