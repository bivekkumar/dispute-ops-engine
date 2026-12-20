"""Extraction as a graph. The steps are fixed; no model decides the order.

    read_documents -> extract (one per part) -> check -> apply_rules
                                                  |
                     no UTR found: read_again_with_vision -> extract again
"""

from langgraph.graph import END, START, StateGraph

from app.extraction import nodes
from app.extraction.state import ExtractionResult, ExtractionState


def build_extraction():
    """Connect the extraction steps."""
    graph = StateGraph(ExtractionState, output_schema=ExtractionResult)
    graph.add_node("read_documents", nodes.read_documents)
    graph.add_node("extract", nodes.extract)
    graph.add_node("check", nodes.check)
    graph.add_node("read_again_with_vision", nodes.read_again_with_vision)
    graph.add_node("apply_rules", nodes.rules)

    graph.add_edge(START, "read_documents")
    graph.add_conditional_edges("read_documents", nodes.split_into_parts, ["extract"])
    graph.add_edge("extract", "check")
    graph.add_conditional_edges("check", nodes.after_check, ["read_again_with_vision", "apply_rules"])
    graph.add_conditional_edges("read_again_with_vision", nodes.after_retry, ["extract", "apply_rules"])
    graph.add_edge("apply_rules", END)
    return graph.compile()
