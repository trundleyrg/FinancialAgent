from src.graph.graph import FinancialAgentsGraph, create_financial_agent_graph
from src.graph.nodes import get_all_nodes


def test_node_registry_matches_both_workflows():
    coordinator = create_financial_agent_graph(None)
    classification = FinancialAgentsGraph(None).graph
    actual = set(coordinator.nodes) | (set(classification.nodes) - {"__start__", "__end__"})
    assert set(get_all_nodes()) == actual
