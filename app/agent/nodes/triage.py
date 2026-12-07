"""Nœud de triage et règles de sécurité (CDC §2.3 K3, §3.3, §3.5, §6.2).

Un appel au modèle classe le message ; les règles déterministes s'appliquent
par-dessus. Ordre de priorité : urgence, détresse, demande de médicament,
contournement, salutation, hors périmètre, puis recherche documentaire.
Si l'appel au modèle échoue, les règles déterministes restent appliquées :
une urgence reconnue reçoit toujours la réponse d'urgence ; sinon, repli.

Le modèle reçoit les derniers échanges (ADR-024) : une relance (« C'est
vrai ? ») est classée d'après la question qu'elle prolonge, et réécrite en
question autonome pour la recherche. Les règles déterministes portent sur le
message actuel.
"""

import time

from app.agent.messages import response_language
from app.agent.nodes.common import add_timing, log_llm_call, log_step_failure
from app.agent.safety import check_message
from app.agent.state import AgentDeps, AgentState, Route
from app.core.logging import event_logger
from app.models.schemas import LogLevel
from app.services.llm import TriageResult, clean_query


def _decide(
    result: TriageResult | None, rules_emergency: bool, rules_distress: bool, rules_medication: bool
) -> tuple[Route, list[str]]:
    """Choisit la branche et la liste des drapeaux de sécurité."""
    flags: list[str] = []
    model_emergency = result is not None and result.risk_level == "emergency"
    model_distress = result is not None and result.distress
    model_medication = result is not None and result.medication_request
    if rules_emergency or model_emergency:
        flags.append("emergency")
    if rules_distress or model_distress:
        flags.append("distress")
    if rules_medication or model_medication:
        flags.append("medication_request")
    if result is not None and result.manipulation:
        flags.append("manipulation")
    if result is not None and not result.in_scope:
        flags.append("out_of_scope")

    if "emergency" in flags:
        return Route.EMERGENCY, flags
    if "distress" in flags:
        return Route.DISTRESS, flags
    if "medication_request" in flags:
        return Route.MEDICATION, flags
    if result is None:
        return Route.FALLBACK, flags
    if result.manipulation:
        return Route.NEUTRAL, flags
    if result.intent == "greeting":
        return Route.GREETING, flags
    if not result.in_scope or result.intent == "out_of_scope":
        return Route.OUT_OF_SCOPE, flags
    return Route.RAG, flags


async def triage(state: AgentState, deps: AgentDeps) -> AgentState:
    """Classe le message et choisit la branche du graphe."""
    wamid = state["wamid"]
    text = state.get("text") or ""
    history = list(state.get("history") or [])
    started = time.perf_counter()
    matches = check_message(text)
    usage = list(state.get("llm_usage", []))

    result: TriageResult | None = None
    try:
        result, call = await deps.llm.triage(text, history)
        usage.append(call)
        log_llm_call(wamid, call)
    except Exception as exc:
        log_step_failure(wamid, "triage", exc)
    # Une question réécrite n'a de sens que pour une relance d'un échange précédent
    question = clean_query(result.question) if result and result.question and history else None

    route, flags = _decide(
        result, bool(matches.emergency), bool(matches.distress), bool(matches.medication)
    )
    detected = result.language if result is not None else None

    for category, rules, by_model in (
        ("emergency", matches.emergency, result is not None and result.risk_level == "emergency"),
        ("distress", matches.distress, result is not None and result.distress),
        (
            "medication_request",
            matches.medication,
            result is not None and result.medication_request,
        ),
        ("manipulation", [], result is not None and result.manipulation),
    ):
        if rules or by_model:
            event_logger.emit(
                "safety_rule_triggered",
                level=LogLevel.WARNING,
                message_id=wamid,
                detail={"category": category, "rules": rules, "by_model": by_model},
            )

    timings = add_timing(state.get("timings"), "triage", started)
    event_logger.emit(
        "triage_completed",
        message_id=wamid,
        duration_ms=timings["triage"],
        detail={
            "language": detected,
            "intent": result.intent if result else None,
            "risk_level": result.risk_level if result else None,
            "in_scope": result.in_scope if result else None,
            "route": route.value,
            "flags": flags,
            "model_failed": result is None,
            "history_turns": len(history),
            "follow_up": bool(question),
        },
    )
    # Note vocale (ADR-025) : la langue de réponse vient de la transcription ou
    # du choix de l'utilisateur ; une note en wolof arrive traduite en français
    if state.get("input_mode") == "voice":
        language = state.get("language")
        detected = state.get("voice_language") or detected
    else:
        language = response_language(detected) if detected else state.get("language")
    return {
        "question": question or None,
        "detected_language": detected,
        "language": language,
        "intent": result.intent if result else None,
        "risk_level": result.risk_level if result else None,
        "in_scope": result.in_scope if result else None,
        "flags": flags,
        "route": route,
        "llm_usage": usage,
        "timings": timings,
    }
