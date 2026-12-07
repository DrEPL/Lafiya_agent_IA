"""Graphe LangGraph de traitement d'un message (CDC §2.3 K2 à K7, §6.1, ADR-022).

    transcribe ──(note vocale non comprise)─────────────────────┐
      │                                                         │
    intake ──(format non pris en charge, commande)──────────────┤
      │                                                         v
    triage + règles ──(urgence, détresse, médicament,      direct_reply
      │                 hors périmètre, salutation, repli)──>    │
      v                                                         │
    retrieve <──── reformulate (au plus max_reformulations)     │
      │   └─(aucun extrait)──┘                                  │
      │ ──(aucun extrait après reformulations, erreur)────>     │
      v                                                         │
    generate <──── tools (au plus max_tool_iterations)          │
      │   └─(appel d'outil)──┘ ──(envoi par un outil)──> fin    │
      │ ──(pas de réponse dans les extraits, erreur)──────>     │
      v                                                         │
    guardrail ──(échec : repli)──────────────────────────>       │
      v                                                         v
    send <───────────────────────────────────────────────────────┘

Le nœud intake (type de message et commandes) précède le triage prévu au
§6.1 ; il porte l'étape K2. Le nœud transcribe le précède : il transforme une
note vocale en texte, sans effet sur un message écrit (ADR-025). Les branches
de sécurité quittent le graphe avant retrieve : elles n'appellent ni la
reformulation ni aucun outil. Une réponse générée passe toujours par le
garde-fou avant l'envoi : le nœud guardrail avant send, ou le contrôle
intégré aux outils d'envoi d'une note vocale (ADR-025).
"""

from langchain_core.messages import AIMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.agent.nodes.intake import intake
from app.agent.nodes.rag import generate, guardrail, reformulate, retrieve, run_tools
from app.agent.nodes.reply import direct_reply, send
from app.agent.nodes.triage import triage
from app.agent.nodes.voice import transcribe
from app.agent.state import AgentDeps, AgentState, Route
from app.agent.tools import build_tools

Agent = CompiledStateGraph


def _after_transcribe(state: AgentState) -> str:
    return "direct_reply" if state.get("route") else "intake"


def _after_tools(state: AgentState) -> str:
    if state.get("delivered"):
        return END  # réponse envoyée par un outil d'envoi (ADR-025)
    if state.get("route") in (Route.FALLBACK, Route.NO_SOURCE):
        return "direct_reply"
    return "generate"


def _after_intake(state: AgentState) -> str:
    return "direct_reply" if state.get("route") else "triage"


def _after_triage(state: AgentState) -> str:
    return "retrieve" if state.get("route") == Route.RAG else "direct_reply"


def _after_retrieve(state: AgentState) -> str:
    if state.get("route") != Route.RAG:
        return "direct_reply"
    # Liste vide sans NO_SOURCE : retrieve laisse une reformulation permise
    return "generate" if state.get("chunks") else "reformulate"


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


def _after_guardrail(state: AgentState) -> str:
    return "send" if state.get("route") == Route.ANSWER else "direct_reply"


def build_agent(deps: AgentDeps) -> Agent:
    """Compile le graphe avec les clients externes du worker."""
    tools = build_tools(deps)

    async def _transcribe(state: AgentState) -> AgentState:
        return await transcribe(state, deps)

    async def _triage(state: AgentState) -> AgentState:
        return await triage(state, deps)

    async def _retrieve(state: AgentState) -> AgentState:
        return await retrieve(state, deps)

    async def _reformulate(state: AgentState) -> AgentState:
        return await reformulate(state, deps)

    async def _generate(state: AgentState) -> AgentState:
        return await generate(state, deps, tools)

    async def _tools(state: AgentState) -> AgentState:
        return await run_tools(state, deps, tools)

    async def _direct_reply(state: AgentState) -> AgentState:
        return await direct_reply(state, deps)

    async def _send(state: AgentState) -> AgentState:
        return await send(state, deps)

    # ty ne voit pas __optional_keys__ sur les TypedDict (faux positif) ; le
    # schéma est accepté par LangGraph à l'exécution
    graph = StateGraph(AgentState)  # ty: ignore[invalid-argument-type]
    graph.add_node("transcribe", _transcribe)
    graph.add_node("intake", intake)
    graph.add_node("triage", _triage)
    graph.add_node("retrieve", _retrieve)
    graph.add_node("reformulate", _reformulate)
    graph.add_node("generate", _generate)
    graph.add_node("tools", _tools)
    graph.add_node("guardrail", guardrail)
    graph.add_node("direct_reply", _direct_reply)
    graph.add_node("send", _send)

    graph.add_edge(START, "transcribe")
    graph.add_conditional_edges("transcribe", _after_transcribe, ["intake", "direct_reply"])
    graph.add_conditional_edges("intake", _after_intake, ["triage", "direct_reply"])
    graph.add_conditional_edges("triage", _after_triage, ["retrieve", "direct_reply"])
    graph.add_conditional_edges(
        "retrieve", _after_retrieve, ["generate", "reformulate", "direct_reply"]
    )
    graph.add_conditional_edges("reformulate", _after_reformulate, ["retrieve", "direct_reply"])
    graph.add_conditional_edges("generate", _after_generate, ["tools", "guardrail", "direct_reply"])
    graph.add_conditional_edges("tools", _after_tools, ["generate", "direct_reply", END])
    graph.add_conditional_edges("guardrail", _after_guardrail, ["send", "direct_reply"])
    graph.add_edge("direct_reply", "send")
    graph.add_edge("send", END)
    return graph.compile()
