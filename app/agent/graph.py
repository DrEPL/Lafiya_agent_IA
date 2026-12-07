"""Graphe LangGraph de traitement d'un message (CDC §2.3 K2 à K7, §6.1, ADR-022, ADR-026).

    prepare ──(note vocale non comprise)────────────────────────────┐
      │                                                             │
    intake ──(format non pris en charge, commande)──────────────────┤
      │ ──(wolof)──> wolof_triage (Gemini) ──(pas du wolof)──> triage
      v                  │                                          │
    triage (Haiku) ──(wolof manqué)──> wolof_triage                 │
      │ ──(urgence, détresse, médicament, repli...)───────────────> direct_reply
      │ ──(salutation, conversation, hors périmètre)──> social ──┐  │
      v                                                          │  │
    retrieve <──── reformulate (Haiku ou Gemini, bornée)         │  │
      │ ──(aucun extrait, erreur)─────────────────────────────────────>
      v                                                          │  │
    generate (Haiku) <── tools        wolof_answer (Gemini)      │  │
      │   └─(envoi par un outil)──> fin       │                  │  │
      v                                       v                  │  │
    guardrail <───────────────────────────────┘                  │  │
      │ ──(échec : repli)───────────────────────────────────────────>
      v                                                          v  v
    send <────────────────────────────────────────────────────────────┘

Le nœud prepare marque le message comme lu, repère le wolof écrit et
transcrit une note vocale (ADR-025, ADR-026). Le nœud intake porte l'étape K2
(type de message et commandes). Haiku traite le français et l'anglais, Gemini
le wolof, sans Haiku (ADR-026). Les branches de sécurité quittent le graphe
avant retrieve : elles n'appellent ni la reformulation ni aucun outil. Toute
réponse générée passe par le garde-fou avant l'envoi : le nœud guardrail, le
contrôle intégré aux outils d'envoi (ADR-025) ou celui du nœud social.
"""

from langchain_core.messages import AIMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.agent.nodes.intake import intake
from app.agent.nodes.rag import generate, guardrail, reformulate, retrieve, run_tools
from app.agent.nodes.reply import direct_reply, send
from app.agent.nodes.social import SOCIAL_ROUTES, social
from app.agent.nodes.triage import triage
from app.agent.nodes.voice import prepare
from app.agent.nodes.wolof import wolof_answer, wolof_triage
from app.agent.state import AgentDeps, AgentState, Route
from app.agent.tools import build_tools

Agent = CompiledStateGraph


def _after_prepare(state: AgentState) -> str:
    return "direct_reply" if state.get("route") else "intake"


def _after_intake(state: AgentState) -> str:
    if state.get("route"):
        return "direct_reply"
    return "wolof_triage" if state.get("wolof_pending") else "triage"


def _after_classification(state: AgentState) -> str:
    """Suite du tri, par Haiku ou par Gemini."""
    route = state.get("route")
    if route is None:
        return "triage"  # message renvoyé par Gemini : ce n'était pas du wolof
    if route == Route.WOLOF:
        return "wolof_triage"  # wolof manqué par le détecteur local
    if route == Route.RAG:
        return "retrieve"
    if route in SOCIAL_ROUTES:
        return "social"
    return "direct_reply"


def _after_retrieve(state: AgentState) -> str:
    if state.get("route") != Route.RAG:
        return "direct_reply"
    if not state.get("chunks"):
        return "reformulate"  # liste vide sans NO_SOURCE : une reformulation reste permise
    return "wolof_answer" if state.get("brain") == "gemini" else "generate"


def _after_reformulate(state: AgentState) -> str:
    return "retrieve" if state.get("route") == Route.RAG else "direct_reply"


def _after_generate(state: AgentState) -> str:
    if state.get("route") != Route.RAG:
        return "direct_reply"
    messages = state.get("messages") or []
    last = messages[-1] if messages else None
    # generate ne laisse un appel d'outil en suspens que s'il reste un tour permis
    if isinstance(last, AIMessage) and last.tool_calls:
        return "tools"
    return "guardrail"


def _after_wolof_answer(state: AgentState) -> str:
    return "guardrail" if state.get("route") == Route.RAG else "direct_reply"


def _after_tools(state: AgentState) -> str:
    if state.get("delivered"):
        return END  # réponse envoyée par un outil d'envoi (ADR-025)
    if state.get("route") in (Route.FALLBACK, Route.NO_SOURCE):
        return "direct_reply"
    return "generate"


def _after_guardrail(state: AgentState) -> str:
    return "send" if state.get("route") == Route.ANSWER else "direct_reply"


def build_agent(deps: AgentDeps) -> Agent:
    """Compile le graphe avec les clients externes du worker."""
    tools = build_tools(deps)

    async def _prepare(state: AgentState) -> AgentState:
        return await prepare(state, deps)

    async def _triage(state: AgentState) -> AgentState:
        return await triage(state, deps)

    async def _wolof_triage(state: AgentState) -> AgentState:
        return await wolof_triage(state, deps)

    async def _social(state: AgentState) -> AgentState:
        return await social(state, deps)

    async def _retrieve(state: AgentState) -> AgentState:
        return await retrieve(state, deps)

    async def _reformulate(state: AgentState) -> AgentState:
        return await reformulate(state, deps)

    async def _generate(state: AgentState) -> AgentState:
        return await generate(state, deps, tools)

    async def _wolof_answer(state: AgentState) -> AgentState:
        return await wolof_answer(state, deps)

    async def _tools(state: AgentState) -> AgentState:
        return await run_tools(state, deps, tools)

    async def _direct_reply(state: AgentState) -> AgentState:
        return await direct_reply(state, deps)

    async def _send(state: AgentState) -> AgentState:
        return await send(state, deps)

    # ty ne voit pas __optional_keys__ sur les TypedDict (faux positif) ; le
    # schéma est accepté par LangGraph à l'exécution
    graph = StateGraph(AgentState)  # ty: ignore[invalid-argument-type]
    graph.add_node("prepare", _prepare)
    graph.add_node("intake", intake)
    graph.add_node("triage", _triage)
    graph.add_node("wolof_triage", _wolof_triage)
    graph.add_node("social", _social)
    graph.add_node("retrieve", _retrieve)
    graph.add_node("reformulate", _reformulate)
    graph.add_node("generate", _generate)
    graph.add_node("wolof_answer", _wolof_answer)
    graph.add_node("tools", _tools)
    graph.add_node("guardrail", guardrail)
    graph.add_node("direct_reply", _direct_reply)
    graph.add_node("send", _send)

    after_classification = ["triage", "wolof_triage", "retrieve", "social", "direct_reply"]
    graph.add_edge(START, "prepare")
    graph.add_conditional_edges("prepare", _after_prepare, ["intake", "direct_reply"])
    graph.add_conditional_edges("intake", _after_intake, ["triage", "wolof_triage", "direct_reply"])
    graph.add_conditional_edges("triage", _after_classification, after_classification)
    graph.add_conditional_edges("wolof_triage", _after_classification, after_classification)
    graph.add_conditional_edges(
        "retrieve", _after_retrieve, ["generate", "wolof_answer", "reformulate", "direct_reply"]
    )
    graph.add_conditional_edges("reformulate", _after_reformulate, ["retrieve", "direct_reply"])
    graph.add_conditional_edges("generate", _after_generate, ["tools", "guardrail", "direct_reply"])
    graph.add_conditional_edges("wolof_answer", _after_wolof_answer, ["guardrail", "direct_reply"])
    graph.add_conditional_edges("tools", _after_tools, ["generate", "direct_reply", END])
    graph.add_conditional_edges("guardrail", _after_guardrail, ["send", "direct_reply"])
    graph.add_edge("social", "send")
    graph.add_edge("direct_reply", "send")
    graph.add_edge("send", END)
    return graph.compile()
