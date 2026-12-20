"""The reply agent as a graph: START -> write_draft -> save_draft -> END."""

from langgraph.graph import END, START, StateGraph

from app.reply.nodes import save_draft, write_draft
from app.state import ThreadState


def build_reply():
    """Connect the reply agent's nodes."""
    graph = StateGraph(ThreadState)
    graph.add_node("write_draft", write_draft)
    graph.add_node("save_draft", save_draft)
    graph.add_edge(START, "write_draft")
    graph.add_edge("write_draft", "save_draft")
    graph.add_edge("save_draft", END)
    return graph.compile()
