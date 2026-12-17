"""Branche wolof : Gemini trie et répond, sans Haiku (ADR-026).

- wolof_triage : un appel à Gemini identifie la langue, traduit le message en
  français et le classe comme le triage de Haiku. Les règles déterministes de
  sécurité (urgence, détresse, médicament) s'appliquent à la traduction
  française, en plus de la classification de Gemini ; la décision est celle
  du triage de Haiku (même fonction _decide). Un message qui n'est pas en
  wolof repart vers Haiku ; une autre langue est répondue en français par
  Haiku, à partir de la traduction. Une langue demandée explicitement est
  enregistrée dans le profil.
- wolof_answer : réponse de Gemini en wolof à partir des extraits trouvés avec
  sa requête française, et sa traduction française, que contrôle le
  garde-fou (nœud guardrail).
Ni le message, ni la traduction, ni la réponse ne sont journalisés.
"""

import time

from app.agent.nodes.choices import remember_choices
from app.agent.nodes.common import add_timing, log_step_failure
from app.agent.nodes.triage import _decide
from app.agent.prompts import NO_ANSWER_MARKER
from app.agent.safety import check_message
from app.agent.state import AgentDeps, AgentState, Route
from app.core.logging import event_logger
from app.models.schemas import LogLevel
from app.services.llm import LlmUsage, TriageResult
from app.services.translation import TranslationUsage


def wants_voice(state: AgentState) -> bool:
    """Réponse en note vocale : message vocal, demande explicite (ADR-026), ou
    demande d'un message précédent que la personne n'a pas annulée (ADR-031)."""
    if state.get("input_mode") == "voice" or state.get("voice_requested"):
        return True
    return bool(state.get("voice_preferred")) and not state.get("text_requested")


def gemini_usage(usage: TranslationUsage, started: float) -> LlmUsage:
    """Consommation de Gemini, au format des traces de réponse."""
    return LlmUsage(
        operation=f"gemini_{usage.operation}",
        model=usage.model,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        duration_ms=round((time.perf_counter() - started) * 1000, 1),
    )


def log_gemini_call(wamid: str, usage: LlmUsage) -> None:
    event_logger.emit(
        "llm_called",
        message_id=wamid,
        duration_ms=usage.duration_ms,
        detail={
            "operation": usage.operation,
            "model": usage.model,
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
        },
    )


async def wolof_triage(state: AgentState, deps: AgentDeps) -> AgentState:
    """Trie un message en wolof (ou de langue non reconnue) avec Gemini."""
    wamid = state["wamid"]
    voice = state.get("input_mode") == "voice"
    text = state.get("text") or ""
    translator = deps.translator
    if translator is None:  # garanti par prepare et triage
        return {"wolof_pending": False, "brain": "haiku", "route": None}
    started = time.perf_counter()
    usage = list(state.get("llm_usage", []))
    try:
        result, call = await translator.triage(
            text, state.get("detected_code"), state.get("history") or []
        )
    except Exception as exc:
        log_step_failure(wamid, "wolof_triage", exc)
        timings = add_timing(state.get("timings"), "wolof_triage", started)
        if voice:
            event_logger.emit(
                "voice_not_understood",
                level=LogLevel.WARNING,
                message_id=wamid,
                detail={"reason": "wolof_triage_failed"},
            )
            return {"route": Route.VOICE_NOT_UNDERSTOOD, "timings": timings}
        # Message écrit : Haiku répond, en français
        return {"wolof_pending": False, "brain": "haiku", "route": None, "timings": timings}
    llm = gemini_usage(call, started)
    usage.append(llm)
    log_gemini_call(wamid, llm)
    timings = add_timing(state.get("timings"), "wolof_triage", started)
    language = result.langue_detectee

    if language != "wo":
        # Pas du wolof : Haiku traite le message (traduit s'il n'est ni en français ni en anglais)
        transcript = result.transcription_originale.strip() or text
        if language in ("fr", "en"):
            new_text = transcript if voice else text
            target = language
        else:
            new_text = result.traduction_fr.strip() or text
            target = "fr"
        event_logger.emit(
            "language_detected",
            message_id=wamid,
            detail={"language": language, "by": "gemini", "confidence": result.confiance},
        )
        reply = state.get("chosen_language") or target
        update: AgentState = {
            "wolof_pending": False,
            "brain": "haiku",
            "route": None,  # le tri de Haiku choisira la branche
            "text": new_text,
            "voice_language": target,
            "reply_language": reply,
            "language": "en" if reply == "en" else "fr",
            "llm_usage": usage,
            "timings": timings,
        }
        if voice:
            update["transcript"] = transcript
        if language not in ("fr", "en"):
            update["translation_fr"] = new_text
        return update

    translation = result.traduction_fr.strip()
    matches = check_message(translation)
    as_triage = TriageResult(
        language="wo",
        intent=result.intent,
        risk_level=result.risk_level,
        in_scope=result.in_scope,
        medication_request=result.medication_request,
        distress=result.distress,
        manipulation=result.manipulation,
        voice_requested=result.voice_requested,
        text_requested=result.text_requested,
        language_requested=result.langue_demandee,
    )
    route, flags = _decide(
        as_triage, bool(matches.emergency), bool(matches.distress), bool(matches.medication)
    )
    for category, rules in (
        ("emergency", matches.emergency),
        ("distress", matches.distress),
        ("medication_request", matches.medication),
    ):
        if rules:
            event_logger.emit(
                "safety_rule_triggered",
                level=LogLevel.WARNING,
                message_id=wamid,
                detail={"category": category, "rules": rules, "by_model": False, "on": "fr"},
            )

    choices = await remember_choices(
        state,
        deps,
        language=result.langue_demandee,
        voice_requested=result.voice_requested,
        text_requested=result.text_requested,
        by="gemini",
    )
    chosen = choices.language
    history = state.get("history") or []
    question_fr = (result.question_fr or "").strip() if history else ""
    event_logger.emit(
        "triage_completed",
        message_id=wamid,
        duration_ms=timings["wolof_triage"],
        detail={
            "brain": "gemini",
            "language": "wo",
            "intent": result.intent,
            "risk_level": result.risk_level,
            "in_scope": result.in_scope,
            "route": route.value,
            "flags": flags,
            "confidence": result.confiance,
            "history_turns": len(history),
            "follow_up": bool(question_fr),
        },
    )
    return {
        "brain": "gemini",
        "wolof_pending": False,
        "transcript": result.transcription_originale.strip() or text if voice else text,
        "translation_fr": translation,
        "question_fr": question_fr or translation,
        # Requête de recherche en français (le corpus n'a pas de wolof)
        "question": (result.requete_recherche or "").strip() or question_fr or translation,
        "detected_language": "wo",
        "voice_language": "wo",
        "chosen_language": chosen,
        "reply_language": chosen or "wo",
        "language": "en" if chosen == "en" else "fr",  # rédaction des messages standards
        "intent": result.intent,
        "risk_level": result.risk_level,
        "in_scope": result.in_scope,
        "voice_requested": result.voice_requested and not result.text_requested,
        "text_requested": result.text_requested,
        "voice_preferred": choices.voice_preferred,
        "flags": flags,
        "route": route,
        "llm_usage": usage,
        "timings": timings,
    }


async def wolof_answer(state: AgentState, deps: AgentDeps) -> AgentState:
    """Réponse de Gemini en wolof, fondée sur les extraits, et sa traduction française."""
    wamid = state["wamid"]
    translator = deps.translator
    started = time.perf_counter()
    if translator is None:
        return {"route": Route.FALLBACK}
    usage = list(state.get("llm_usage", []))
    try:
        answer, call = await translator.answer(
            state.get("question_fr") or state.get("translation_fr") or "",
            state.get("chunks", []),
            state.get("history") or [],
            voice=wants_voice(state),
            gender=state.get("gender"),
        )
    except Exception as exc:
        log_step_failure(wamid, "wolof_answer", exc)
        return {
            "route": Route.FALLBACK,
            "timings": add_timing(state.get("timings"), "wolof_answer", started),
        }
    llm = gemini_usage(call, started)
    usage.append(llm)
    log_gemini_call(wamid, llm)
    timings = add_timing(state.get("timings"), "wolof_answer", started)
    texts = (answer.reponse_wo, answer.reponse_fr)
    if (
        answer.aucune_information
        or not all(t.strip() for t in texts)
        or any(NO_ANSWER_MARKER in t for t in texts)
    ):
        event_logger.emit(
            "no_relevant_source",
            message_id=wamid,
            detail={"reason": "model_no_answer", "brain": "gemini"},
        )
        return {"route": Route.NO_SOURCE, "llm_usage": usage, "timings": timings}
    return {
        "draft_answer": answer.reponse_fr.strip(),
        "wolof_answer": answer.reponse_wo.strip(),
        "llm_usage": usage,
        "timings": timings,
    }
