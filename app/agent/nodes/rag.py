"""Nœuds de recherche, reformulation, génération, outils et garde-fou.

CDC §2.3 K4 à K6, §6.3 à §6.5 ; reformulation et outils : ADR-022.

- retrieve : vectorisation de la requête (le texte de l'utilisateur, ou la
  question autonome que le triage a tirée d'une relance, puis sa
  reformulation) et recherche Qdrant (extraits validés, langues du corpus).
- reformulate : si aucun extrait n'atteint le seuil, le modèle réécrit la
  requête, au plus max_reformulations fois. Ensuite : message standard
  « aucune source », sans génération de réponse (§6.5).
- generate : réponse fondée sur les extraits ; les derniers échanges servent
  seulement à comprendre la question (ADR-024). Le modèle peut appeler un outil
  (tours bornés par max_tool_iterations, un appel par tour) ; au dernier tour,
  il doit répondre. S'il indique que les extraits ne répondent pas : même
  message standard.
- tools : exécute l'appel d'outil et ajoute les extraits trouvés à la trace.
  Note vocale (ADR-025) : le modèle dispose aussi des outils d'envoi et de
  profil ; un envoi réussi termine le graphe.
- Branche wolof (ADR-026) : la reformulation est faite par Gemini ; le
  garde-fou contrôle la traduction française de la réponse de Gemini, et ses
  règles chiffrées le texte wolof.
- guardrail : contrôle de la réponse ; échec : message de repli (§3.4).
Toute erreur d'un service externe, après ses retries, mène au repli (§5.5),
sauf l'échec d'une reformulation (aucune source) ou d'un outil (le modèle
répond avec les extraits déjà fournis).

Ni le texte de l'utilisateur, ni l'historique, ni les requêtes reformulées,
ni les arguments des outils ne sont journalisés : seulement des longueurs,
des nombres d'extraits, des scores et des identifiants.
"""

import time
from collections.abc import Sequence

from langchain_core.messages import AIMessage, ToolMessage
from pydantic import ValidationError

from app.agent.delivery import reply_language_of
from app.agent.guardrail import check_answer
from app.agent.nodes.common import (
    add_timing,
    elapsed_ms,
    log_llm_call,
    log_step_failure,
    retry_logger,
    step_key,
)
from app.agent.nodes.wolof import gemini_usage, wants_voice
from app.agent.prompts import LANGUAGE_NAMES, NO_ANSWER_MARKER, VoicePrompt
from app.agent.state import AgentDeps, AgentState, Route
from app.agent.tools import (
    PROFILE_TOOL_NAME,
    SEARCH_TOOL_NAME,
    SEND_TEXT_TOOL_NAME,
    SEND_VOICE_TOOL_NAME,
    VOICE_TOOL_NAMES,
    AgentTool,
    ToolContext,
    ToolOutcome,
    tool_spec,
)
from app.core.logging import event_logger
from app.models.schemas import LogLevel
from app.services.llm import answer_messages

# Le modèle est appelé avec les appels parallèles désactivés : au-delà, refus
MAX_TOOL_CALLS_PER_ITERATION = 1


def reformulation_language(
    response_language: str | None, attempt: int, corpus_languages: Sequence[str]
) -> str:
    """Langue de la requête reformulée.

    1re reformulation : langue de réponse (le wolof et les autres langues
    sont répondus en français). 2e : l'autre langue du corpus, pour profiter
    des documents rédigés dans cette langue.
    """
    first = response_language if response_language in LANGUAGE_NAMES else "fr"
    if attempt <= 1:
        return first
    others = [lang for lang in corpus_languages if lang in LANGUAGE_NAMES and lang != first]
    return others[0] if others else first


def available_tools(state: AgentState, tools: Sequence[AgentTool]) -> list[AgentTool]:
    """Outils proposés : ceux des notes vocales seulement pour une note vocale (ADR-025)."""
    voice = state.get("input_mode") == "voice"
    return [tool for tool in tools if voice or tool.name not in VOICE_TOOL_NAMES]


def search_text(state: AgentState, reformulated: str | None = None) -> str:
    """Texte à rechercher : la reformulation, sinon la question autonome tirée
    d'une relance, sinon le message de l'utilisateur."""
    return reformulated or state.get("question") or state.get("text") or ""


async def retrieve(state: AgentState, deps: AgentDeps) -> AgentState:
    """Recherche les extraits validés les plus proches de la requête."""
    wamid = state["wamid"]
    attempt = state.get("reformulations", 0)
    step = step_key("retrieve", attempt)
    query = search_text(state, state.get("search_query"))
    started = time.perf_counter()
    on_retry = retry_logger(wamid)
    try:
        vector = await deps.embedder.embed_query(query, on_retry=on_retry)
        candidates = await deps.search.search(vector, deps.top_k, on_retry=on_retry)
    except Exception as exc:
        log_step_failure(wamid, step, exc)
        return {
            "route": Route.FALLBACK,
            "timings": add_timing(state.get("timings"), step, started),
        }

    relevant = [chunk for chunk in candidates if chunk.score >= deps.score_threshold]
    top_score = round(candidates[0].score, 4) if candidates else None
    timings = add_timing(state.get("timings"), step, started)
    event_logger.emit(
        "qdrant_search_completed",
        message_id=wamid,
        duration_ms=timings[step],
        detail={
            "attempt": attempt,
            "results": len(candidates),
            "relevant": len(relevant),
            "top_score": top_score,
            "threshold": deps.score_threshold,
            "languages": deps.search.languages,
            "embedding_model": deps.embedder.model,
            "chunk_ids": [chunk.chunk_id for chunk in relevant],
        },
    )
    if relevant:
        return {"chunks": relevant, "timings": timings}
    if attempt < deps.max_reformulations:
        return {"chunks": [], "timings": timings}  # vers reformulate
    event_logger.emit(
        "no_relevant_source",
        message_id=wamid,
        detail={"reason": "below_threshold", "top_score": top_score, "reformulations": attempt},
    )
    return {"route": Route.NO_SOURCE, "chunks": [], "timings": timings}


async def reformulate(state: AgentState, deps: AgentDeps) -> AgentState:
    """Réécrit la requête de recherche après une recherche sans extrait pertinent."""
    wamid = state["wamid"]
    attempt = state.get("reformulations", 0) + 1
    step = step_key("reformulate", attempt)
    text = search_text(state)
    previous = list(state.get("search_queries", []))
    language = reformulation_language(state.get("language"), attempt, deps.search.languages)
    usage = list(state.get("llm_usage", []))
    started = time.perf_counter()
    try:
        if state.get("brain") == "gemini" and deps.translator is not None:
            query, gemini_call = await deps.translator.reformulate(text, language, previous)
            call = gemini_usage(gemini_call, started)
        else:
            query, call = await deps.llm.reformulate(text, language, previous)
    except Exception as exc:
        log_step_failure(wamid, step, exc)
        return _no_source(state, step, started, "reformulation_failed", attempt - 1, usage)

    usage.append(call)
    log_llm_call(wamid, call)
    tried = {item.casefold() for item in [text, *previous]}
    if not query or query.casefold() in tried:
        return _no_source(state, step, started, "reformulation_unusable", attempt - 1, usage)

    timings = add_timing(state.get("timings"), step, started)
    event_logger.emit(
        "query_reformulated",
        message_id=wamid,
        duration_ms=timings[step],
        detail={"attempt": attempt, "language": language, "chars": len(query)},
    )
    return {
        "search_query": query,
        "search_queries": [*previous, query],
        "reformulations": attempt,
        "llm_usage": usage,
        "timings": timings,
    }


def _no_source(
    state: AgentState, step: str, started: float, reason: str, reformulations: int, usage: list
) -> AgentState:
    """Abandon de la recherche : message standard « aucune source »."""
    event_logger.emit(
        "no_relevant_source",
        message_id=state["wamid"],
        detail={"reason": reason, "reformulations": reformulations},
    )
    return {
        "route": Route.NO_SOURCE,
        "llm_usage": usage,
        "timings": add_timing(state.get("timings"), step, started),
    }


async def generate(state: AgentState, deps: AgentDeps, tools: Sequence[AgentTool]) -> AgentState:
    """Un tour de génération : réponse à partir des extraits, ou appel d'outil."""
    wamid = state["wamid"]
    iteration = state.get("tool_iterations", 0)
    step = step_key("generate", iteration)
    started = time.perf_counter()
    usage = list(state.get("llm_usage", []))
    language = state.get("language") or "fr"
    offered = available_tools(state, tools)
    specs = [tool_spec(tool) for tool in offered]
    names = {tool.name for tool in offered}
    search_tool = SEARCH_TOOL_NAME if SEARCH_TOOL_NAME in names else None
    voice: VoicePrompt | None = None
    if wants_voice(state):
        voice = VoicePrompt(
            spoken_language=reply_language_of(state),
            voice_tool=SEND_VOICE_TOOL_NAME if SEND_VOICE_TOOL_NAME in names else None,
            text_tool=SEND_TEXT_TOOL_NAME if SEND_TEXT_TOOL_NAME in names else None,
            profile_tool=PROFILE_TOOL_NAME if PROFILE_TOOL_NAME in names else None,
        )
    messages = list(state.get("messages") or [])
    if not messages:
        messages = answer_messages(
            state.get("text") or "",
            state.get("chunks", []),
            language,
            search_tool,
            state.get("history") or [],
            voice,
            state.get("gender"),
        )
    tools_allowed = bool(specs) and iteration < deps.max_tool_iterations
    try:
        message, call = await deps.llm.answer(messages, specs, tools_allowed=tools_allowed)
    except Exception as exc:
        log_step_failure(wamid, step, exc)
        return {
            "route": Route.FALLBACK,
            "timings": add_timing(state.get("timings"), step, started),
        }

    usage.append(call)
    log_llm_call(wamid, call)
    timings = add_timing(state.get("timings"), step, started)
    messages = [*messages, message]
    if message.tool_calls:
        if tools_allowed:
            return {"messages": messages, "llm_usage": usage, "timings": timings}
        # tool_choice « none » l'interdit : par prudence, aucune réponse n'est envoyée
        event_logger.emit(
            "tool_limit_reached",
            level=LogLevel.WARNING,
            message_id=wamid,
            detail={"iteration": iteration, "calls": len(message.tool_calls)},
        )
        return {"route": Route.FALLBACK, "llm_usage": usage, "timings": timings}

    answer = message.text.strip()
    if NO_ANSWER_MARKER in answer:
        event_logger.emit(
            "no_relevant_source",
            message_id=wamid,
            detail={"reason": "model_no_answer", "tool_iterations": iteration},
        )
        return {"route": Route.NO_SOURCE, "llm_usage": usage, "timings": timings}
    return {"draft_answer": answer, "messages": messages, "llm_usage": usage, "timings": timings}


async def run_tools(state: AgentState, deps: AgentDeps, tools: Sequence[AgentTool]) -> AgentState:
    """Exécute l'appel d'outil du dernier tour et renvoie son résultat au modèle."""
    wamid = state["wamid"]
    iteration = state.get("tool_iterations", 0) + 1
    step = step_key("tools", iteration)
    started = time.perf_counter()
    messages = list(state.get("messages") or [])
    last = messages[-1] if messages else None
    calls = last.tool_calls if isinstance(last, AIMessage) else []
    registry = {tool.name: tool for tool in available_tools(state, tools)}
    chunks = list(state.get("chunks", []))
    results: list[ToolMessage] = []
    updates: dict = {}

    for index, call in enumerate(calls):
        call_started = time.perf_counter()
        tool = registry.get(call["name"])
        outcome: ToolOutcome | None = None
        if index >= MAX_TOOL_CALLS_PER_ITERATION:
            status, content = "skipped", "Un seul appel d'outil est permis par tour."
        elif tool is None:
            status, content = "unknown_tool", "Cet outil n'existe pas."
        else:
            context = ToolContext(
                wamid=wamid,
                known_chunk_ids=frozenset(chunk.chunk_id for chunk in chunks),
                on_retry=retry_logger(wamid),
                state=state,
            )
            status, content, outcome = await _execute(tool, call.get("args") or {}, context)
        if outcome is not None:
            chunks.extend(outcome.chunks)
            updates.update(outcome.updates)
        results.append(
            ToolMessage(
                content,
                tool_call_id=call.get("id") or "",
                name=call["name"],
                status="success" if status == "ok" else "error",
            )
        )
        event_logger.emit(
            "tool_called",
            level=LogLevel.INFO if status == "ok" else LogLevel.WARNING,
            message_id=wamid,
            duration_ms=elapsed_ms(call_started),
            detail={
                "tool": tool.name if tool is not None else "unknown",
                "iteration": iteration,
                "status": status,
                **(outcome.detail if outcome is not None else {}),
            },
        )

    return {
        "messages": [*messages, *results],
        "chunks": chunks,
        "tool_iterations": iteration,
        "timings": add_timing(state.get("timings"), step, started),
        **updates,
    }


async def _execute(
    tool: AgentTool, raw_args: dict, context: ToolContext
) -> tuple[str, str, ToolOutcome | None]:
    """Valide les arguments puis exécute l'outil.

    Returns:
        Statut journalisable, texte renvoyé au modèle, résultat si succès.
    """
    try:
        args = tool.args_model.model_validate(raw_args)
    except ValidationError:
        # Le détail de l'erreur reprend les arguments : il n'est pas journalisé
        return "invalid_args", "Arguments invalides.", None
    try:
        outcome = await tool.run(args, context)
    except Exception as exc:
        log_step_failure(context.wamid, f"tool:{tool.name}", exc)
        return "failed", "L'outil a échoué. Réponds avec les extraits déjà fournis.", None
    return outcome.status, outcome.content, outcome


async def guardrail(state: AgentState) -> AgentState:
    """Contrôle la réponse générée avant l'envoi.

    Réponse de Gemini en wolof : contrôle complet de sa traduction française,
    et règles chiffrées (numéro, dose) sur le texte wolof.
    """
    wamid = state["wamid"]
    draft = state.get("draft_answer") or ""
    wolof = state.get("wolof_answer")
    reasons = check_answer(draft).reasons
    if wolof is not None:
        reasons += [f"wo:{reason}" for reason in check_answer(wolof).reasons]
    if not reasons:
        event_logger.emit("guardrail_passed", message_id=wamid)
        update: AgentState = {
            "route": Route.ANSWER,
            "guardrail_passed": True,
            "final_answer": draft,
            "reply_kind": "generated",
        }
        if wolof is not None and reply_language_of(state) == "wo":
            update.update(final_answer=wolof, final_language="wo", final_text_fr=draft)
        elif wolof is not None:
            update["final_language"] = "fr"
        return update
    event_logger.emit(
        "guardrail_failed",
        level=LogLevel.WARNING,
        message_id=wamid,
        detail={"reasons": reasons},
    )
    return {"route": Route.FALLBACK, "guardrail_passed": False}
