import pytest
from langchain_core.runnables import RunnableLambda

from src import skills
from src.graph import graph


@pytest.mark.parametrize("coordinator", [True, False])
@pytest.mark.parametrize("failed", [1, 2, 3])
def test_parallel_errors_are_preserved(monkeypatch, coordinator, failed):
    branches = ["cyclical", "fundamental"] if coordinator else ["cyclical", "dividend", "fundamental"]
    monkeypatch.setattr(graph, "get_db", lambda: None)
    monkeypatch.setattr(graph.CapitalChangeEventRepository, "has_cash_dividend",
                        lambda *_: not coordinator)
    failures = set(branches[:failed])
    calls = []
    real = skills.run_skill

    def run(name, state, llm):
        if name == "summary":
            calls.append(name)
            return real(name, state, llm)
        if name == "cyclical":
            raise ValueError("cycle failure")
        if name in failures:
            return {"error_msg": name + " failed", "status": "error"}
        return {name + "_analysis": {"ok": True}}

    monkeypatch.setattr(skills, "run_skill", run)
    monkeypatch.setattr("src.skills.summary.summary_skill.save_skill_result", lambda *a, **kw: None)
    llm = RunnableLambda(lambda _: '{"combined_rating":"HOLD"}')
    state = {"company_name": "样本", "stock_code": "000001", "report_year": 2025, "report_period": "FY"}
    if coordinator:
        monkeypatch.setattr(graph, "create_check_data_availability_node",
                            lambda: lambda _: {"data_availability": {"has_data": True}})
        monkeypatch.setattr(graph, "fetch_capital_changes_node", lambda _: {})
        result = graph.compile_graph(llm).invoke(state)
    else:
        monkeypatch.setattr(graph, "_create_intent_classification_node",
                            lambda _: lambda state: {"stock_types": branches})
        result = graph.FinancialAgentsGraph(llm).propagate(**state)
    assert set(result["analysis_errors"]) == failures
    if failures == set(branches):
        assert result["status"] == "error" and result["summary"] is None and not calls
    else:
        assert calls == ["summary"] and result["status"] == "partial"
        assert result["summary"]["analysis_errors"] == result["analysis_errors"]
