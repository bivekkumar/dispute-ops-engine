"""Extraction as a graph. The steps are fixed; no model decides the order.

    extract -> apply_rules
"""

from langgraph.graph import END, START, StateGraph

from app.extraction import nodes
from app.extraction.state import ExtractionResult, ExtractionState


def build_extraction():
    """Connect the extraction steps."""
    graph = StateGraph(ExtractionState, output_schema=ExtractionResult)
    graph.add_node("extract", nodes.extract)
    graph.add_node("apply_rules", nodes.rules)

    graph.add_edge(START, "extract")
    graph.add_edge("extract", "apply_rules")
    graph.add_edge("apply_rules", END)
    return graph.compile()
