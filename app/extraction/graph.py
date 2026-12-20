"""The extraction agent as a graph.

    read_documents -> extract (one per part) -> check -> apply_rules
                                                  |
                                       agent <-> tools, then extract again
"""

from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

from app.extraction import nodes
from app.extraction.state import ExtractionState
from app.extraction.tools import TOOLS
from app.state import ThreadState


def build_extraction():
    """Connect the extraction agent's nodes."""
    graph = StateGraph(ExtractionState, output_schema=ThreadState)
    graph.add_node("read_documents", nodes.read_documents)
    graph.add_node("extract", nodes.extract)
    graph.add_node("check", nodes.check)
    graph.add_node("agent", nodes.agent)
    graph.add_node("tools", ToolNode(TOOLS, handle_tool_errors=False))
    graph.add_node("apply_rules", nodes.rules)

    graph.add_edge(START, "read_documents")
    graph.add_conditional_edges("read_documents", nodes.split_into_parts, ["extract"])
    graph.add_edge("extract", "check")
    graph.add_conditional_edges("check", nodes.after_check, ["agent", "apply_rules"])
    graph.add_conditional_edges("agent", nodes.after_agent, ["tools", "extract", "apply_rules"])
    graph.add_edge("tools", "agent")
    graph.add_edge("apply_rules", END)
    return graph.compile()
