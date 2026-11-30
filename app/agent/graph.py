"""Graphe LangGraph de traitement d'un message (CDC §2.3 K2 à K7, §6.1).

    intake ──(format non pris en charge, commande)──────────────┐
      │                                                         v
    triage + règles ──(urgence, détresse, médicament,      direct_reply
      │                 hors périmètre, salutation, repli)──>    │
      v                                                         │
    retrieve ──(aucun extrait au-dessus du seuil, erreur)──>     │
      v                                                         │
    generate ──(pas de réponse dans les extraits, erreur)──>     │
      v                                                         │
    guardrail ──(échec : repli)──────────────────────────>       │
      v                                                         v
    send <───────────────────────────────────────────────────────┘

Le nœud intake (type de message et commandes) précède le triage prévu au
§6.1 ; il porte l'étape K2.
"""

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.agent.nodes.intake import intake
from app.agent.nodes.rag import generate, guardrail, retrieve
from app.agent.nodes.reply import direct_reply, send
from app.agent.nodes.triage import triage
from app.agent.state import AgentDeps, AgentState, Route

Agent = CompiledStateGraph


def _after_intake(state: AgentState) -> str:
    return "direct_reply" if state.get("route") else "triage"


def _continue_rag(next_node: str):
    def _route(state: AgentState) -> str:
        return next_node if state.get("route") == Route.RAG else "direct_reply"

    return _route


def _after_guardrail(state: AgentState) -> str:
    return "send" if state.get("route") == Route.ANSWER else "direct_reply"


def build_agent(deps: AgentDeps) -> Agent:
    """Compile le graphe avec les clients externes du worker."""

    async def _triage(state: AgentState) -> AgentState:
        return await triage(state, deps)

    async def _retrieve(state: AgentState) -> AgentState:
        return await retrieve(state, deps)

    async def _generate(state: AgentState) -> AgentState:
        return await generate(state, deps)

    async def _direct_reply(state: AgentState) -> AgentState:
        return await direct_reply(state, deps)

    async def _send(state: AgentState) -> AgentState:
        return await send(state, deps)

    # ty ne voit pas __optional_keys__ sur les TypedDict (faux positif) ; le
    # schéma est accepté par LangGraph à l'exécution
    graph = StateGraph(AgentState)  # ty: ignore[invalid-argument-type]
    graph.add_node("intake", intake)
    graph.add_node("triage", _triage)
    graph.add_node("retrieve", _retrieve)
    graph.add_node("generate", _generate)
    graph.add_node("guardrail", guardrail)
    graph.add_node("direct_reply", _direct_reply)
    graph.add_node("send", _send)

    graph.add_edge(START, "intake")
    graph.add_conditional_edges("intake", _after_intake, ["triage", "direct_reply"])
    graph.add_conditional_edges("triage", _continue_rag("retrieve"), ["retrieve", "direct_reply"])
    graph.add_conditional_edges("retrieve", _continue_rag("generate"), ["generate", "direct_reply"])
    graph.add_conditional_edges(
        "generate", _continue_rag("guardrail"), ["guardrail", "direct_reply"]
    )
    graph.add_conditional_edges("guardrail", _after_guardrail, ["send", "direct_reply"])
    graph.add_edge("direct_reply", "send")
    graph.add_edge("send", END)
    return graph.compile()
