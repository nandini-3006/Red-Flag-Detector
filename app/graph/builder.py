"""IN SIMPLE WORDS:
Wires the Agent 3 nodes into ONE LangGraph that follows the team's architecture diagram: Agent 3's Conversation
Manager first; Agents 1 & 2 run when the message needs fresh findings (Agent 1 is always followed by Agent 2 and
the findings are saved), otherwise saved findings are reused; Agent 3 decides the next action, sending new
suspicious evidence back to Agent 2 once; then Respond, Incident Collector (Panic Mode) or Create / Update
Support Case (handoff), and the state is saved.
FLOW: START -> load_conversation -> conversation_manager
        --(Agents 1&2 needed)--> run_triage -> run_investigation -> save_findings -> decide_action
        --(already ran)--------> reuse_findings ------------------------------> decide_action
      decide_action --(new suspicious evidence, once)--> run_investigation -> save_findings -> decide_action
                    --(normal response)--> respond --(open case)--> support_case -> save_state
                                                   --(no case)----------------------> save_state
                    --(Panic Mode)--> incident_collector -> support_case -> save_state
                    --(human handoff)--> support_case -> save_state -> END
WHAT'S INSIDE (technical, in easy words):
- build_graph(checkpointer=None) -> CompiledStateGraph (StateGraph(GraphState, context_schema=GraphContext)).
- get_graph(stateful) -> compiled graph, built once: stateful turns use the LangGraph checkpointer
  (graph/checkpointer.py; thread_id = hashed conversation key), stateless turns (no user id) use none.
- mermaid() -> str: the graph drawn as a Mermaid diagram (python -m app.graph.builder prints it).
Used by services/agent3_service.py."""

from __future__ import annotations

import threading

from langgraph.graph import END, START, StateGraph

from app.graph import nodes as N
from app.graph.state import GraphContext, GraphState

_lock = threading.Lock()
_graphs: dict[bool, object] = {}


def build_graph(checkpointer=None):
    g = StateGraph(GraphState, context_schema=GraphContext)
    g.add_node("load_conversation", N.load_conversation)        # Incoming Message
    g.add_node("conversation_manager", N.conversation_manager)  # Agent 3: Conversation Manager
    g.add_node("run_triage", N.run_triage)                      # Agent 1: Triage
    g.add_node("run_investigation", N.run_investigation)        # Agent 2: Investigation
    g.add_node("save_findings", N.save_findings)                # Save Findings in Conversation State
    g.add_node("reuse_findings", N.reuse_findings)              # Reuse Saved Findings
    g.add_node("decide_action", N.decide_action)                # Agent 3: Decide Action -> Next Action
    g.add_node("respond", N.respond)                            # Respond
    g.add_node("incident_collector", N.incident_collector)      # Incident Collector (Panic Mode)
    g.add_node("support_case", N.support_case)                  # Create / Update Support Case
    g.add_node("save_state", N.save_state)                      # Save State

    g.add_edge(START, "load_conversation")
    g.add_edge("load_conversation", "conversation_manager")
    g.add_conditional_edges(  # "Agents 1 & 2 already ran?"
        "conversation_manager", N.route_after_manager, {"run_triage": "run_triage", "reuse_findings": "reuse_findings"}
    )
    g.add_conditional_edges(
        "run_triage", N.route_after_triage, {"run_investigation": "run_investigation", "save_findings": "save_findings"}
    )
    g.add_edge("run_investigation", "save_findings")
    g.add_edge("save_findings", "decide_action")
    g.add_edge("reuse_findings", "decide_action")
    g.add_conditional_edges(  # "Next Action"
        "decide_action", N.route_next_action,
        {
            "new_evidence": "run_investigation",
            "normal_response": "respond",
            "panic_mode": "incident_collector",
            "human_handoff": "support_case",
        },
    )
    g.add_conditional_edges("respond", N.route_after_respond, {"support_case": "support_case", "save_state": "save_state"})
    g.add_edge("incident_collector", "support_case")
    g.add_edge("support_case", "save_state")
    g.add_edge("save_state", END)
    return g.compile(checkpointer=checkpointer)


def get_graph(stateful: bool):
    if stateful not in _graphs:
        with _lock:
            if stateful not in _graphs:
                checkpointer = None
                if stateful:
                    from app.graph.checkpointer import get_checkpointer

                    checkpointer = get_checkpointer()
                _graphs[stateful] = build_graph(checkpointer)
    return _graphs[stateful]


def reset_graphs() -> None:
    with _lock:
        _graphs.clear()


def mermaid() -> str:
    return build_graph().get_graph().draw_mermaid()


if __name__ == "__main__":
    print(mermaid())
