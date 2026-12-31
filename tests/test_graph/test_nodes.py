import pytest

from src import skills
from src.graph import graph
from src.graph.nodes import get_all_nodes


def test_node_registry_matches_unified_graph():
    builder = graph.create_financial_agent_graph(None)
    compiled = graph.FinancialAgentsGraph(None).graph
    assert set(get_all_nodes()) == set(builder.nodes) == set(compiled.nodes) - {"__start__", "__end__"}


@pytest.mark.parametrize("has_data", [True, False])
def test_same_graph_routes_preparation_and_direct_analysis(monkeypatch, has_data):
    def node(name, result):
        def run(_state):
            visited.append(name)
            return result
        return run

    visited = []
    monkeypatch.setattr(graph, "create_check_data_availability_node",
                        lambda: node("check", {"data_availability": {"has_data": has_data}}))
    monkeypatch.setattr(graph, "fetch_capital_changes_node", node("fetch", {}))
    monkeypatch.setattr(graph, "create_parse_pdf_node", lambda: node("parse", {}))
    monkeypatch.setattr(graph, "create_extract_financial_data_node", lambda: node("extract", {}))
    monkeypatch.setattr(graph, "create_save_to_database_node", lambda: node("save", {}))
    monkeypatch.setattr(graph, "_create_intent_classification_node",
                        lambda _: node("classify", {"stock_types": ["dividend"]}))

    def run_skill(name, state, llm):
        visited.append(name)
        return {"summary": {"ok": True}} if name == "summary" else {name + "_analysis": {"ok": True}}

    monkeypatch.setattr(skills, "run_skill", run_skill)
    compiled = graph.compile_graph(None)
    result = compiled.invoke({"company_name": "样本"})
    assert result["status"] == "completed"
    preparation = ["check", "fetch"] if has_data else ["check", "fetch", "parse", "extract", "save"]
    assert visited[:-3] == preparation
    assert set(visited[-3:-1]) == {"cyclical", "fundamental"}
    assert visited[-1] == "summary"

    visited.clear()
    result = compiled.invoke({"company_name": "样本", "analysis_only": True})
    assert result["status"] == "completed"
    assert visited == ["classify", "dividend", "summary"]
