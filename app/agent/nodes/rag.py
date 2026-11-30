"""Nœuds de recherche, génération et garde-fou (CDC §2.3 K4 à K6, §6.3 à §6.5).

- retrieve : vectorisation de la question puis recherche Qdrant (extraits
  validés, langues du corpus). Aucun extrait au-dessus du seuil : message
  standard, sans appel au modèle (§6.5).
- generate : réponse fondée sur les extraits. Si le modèle indique que les
  extraits ne répondent pas, même message standard.
- guardrail : contrôle de la réponse ; échec : message de repli (§3.4).
Toute erreur d'un service externe, après ses retries, mène au repli (§5.5).
"""

import time

from app.agent.guardrail import check_answer
from app.agent.nodes.common import (
    add_timing,
    log_llm_call,
    log_step_failure,
    retry_logger,
)
from app.agent.prompts import NO_ANSWER_MARKER
from app.agent.state import AgentDeps, AgentState, Route
from app.core.logging import event_logger
from app.models.schemas import LogLevel


async def retrieve(state: AgentState, deps: AgentDeps) -> AgentState:
    """Recherche les extraits validés les plus proches de la question."""
    wamid = state["wamid"]
    started = time.perf_counter()
    on_retry = retry_logger(wamid)
    try:
        vector = await deps.embedder.embed_query(state.get("text") or "", on_retry=on_retry)
        candidates = await deps.search.search(vector, deps.top_k, on_retry=on_retry)
    except Exception as exc:
        log_step_failure(wamid, "retrieve", exc)
        return {
            "route": Route.FALLBACK,
            "timings": add_timing(state.get("timings"), "retrieve", started),
        }

    relevant = [chunk for chunk in candidates if chunk.score >= deps.score_threshold]
    top_score = round(candidates[0].score, 4) if candidates else None
    timings = add_timing(state.get("timings"), "retrieve", started)
    event_logger.emit(
        "qdrant_search_completed",
        message_id=wamid,
        duration_ms=timings["retrieve"],
        detail={
            "results": len(candidates),
            "relevant": len(relevant),
            "top_score": top_score,
            "threshold": deps.score_threshold,
            "languages": deps.search.languages,
            "embedding_model": deps.embedder.model,
            "chunk_ids": [chunk.chunk_id for chunk in relevant],
        },
    )
    if not relevant:
        event_logger.emit(
            "no_relevant_source",
            message_id=wamid,
            detail={"reason": "below_threshold", "top_score": top_score},
        )
        return {"route": Route.NO_SOURCE, "chunks": [], "timings": timings}
    return {"chunks": relevant, "timings": timings}


async def generate(state: AgentState, deps: AgentDeps) -> AgentState:
    """Rédige la réponse à partir des extraits retenus."""
    wamid = state["wamid"]
    started = time.perf_counter()
    usage = list(state.get("llm_usage", []))
    language = state.get("language") or "fr"
    try:
        answer, call = await deps.llm.answer(
            state.get("text") or "", state.get("chunks", []), language
        )
    except Exception as exc:
        log_step_failure(wamid, "generate", exc)
        return {
            "route": Route.FALLBACK,
            "timings": add_timing(state.get("timings"), "generate", started),
        }

    usage.append(call)
    log_llm_call(wamid, call)
    timings = add_timing(state.get("timings"), "generate", started)
    if NO_ANSWER_MARKER in answer:
        event_logger.emit(
            "no_relevant_source", message_id=wamid, detail={"reason": "model_no_answer"}
        )
        return {"route": Route.NO_SOURCE, "llm_usage": usage, "timings": timings}
    return {"draft_answer": answer, "llm_usage": usage, "timings": timings}


async def guardrail(state: AgentState) -> AgentState:
    """Contrôle la réponse générée avant l'envoi."""
    wamid = state["wamid"]
    result = check_answer(state.get("draft_answer") or "")
    if result.passed:
        event_logger.emit("guardrail_passed", message_id=wamid)
        return {
            "route": Route.ANSWER,
            "guardrail_passed": True,
            "final_answer": state.get("draft_answer"),
            "reply_kind": "generated",
        }
    event_logger.emit(
        "guardrail_failed",
        level=LogLevel.WARNING,
        message_id=wamid,
        detail={"reasons": result.reasons},
    )
    return {"route": Route.FALLBACK, "guardrail_passed": False}
