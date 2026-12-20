"""The supervisor as a small graph: START -> decide -> END."""

from langgraph.graph import END, START, StateGraph

from app.state import ThreadState
from app.supervisor.nodes import decide


def build_supervisor():
    """Connect the supervisor's single node."""
    graph = StateGraph(ThreadState)
    graph.add_node("decide", decide)
    graph.add_edge(START, "decide")
    graph.add_edge("decide", END)
    return graph.compile()
