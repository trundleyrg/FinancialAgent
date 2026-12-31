from pathlib import Path

import pytest
from langchain_core.runnables import RunnableLambda

import src.skills as skills
from src.db.db_connector import DatabaseConnector
from src.graph import FinancialAgentsGraph, graph
from src.graph.optional_analysis import run_optional_analysis
from src.skills.capital import capital_skill
from src.skills.earnings import earnings_skill
from src.skills.growth import growth_skill
from src.skills.summary import summary_skill
from src.skills.summary.summary_evidence import collect_evidence


@pytest.fixture
def sample(monkeypatch, tmp_path):
    with DatabaseConnector("duckdb", ":memory:") as db:
        db.create_tables()
        for skill in (capital_skill, earnings_skill, growth_skill):
            monkeypatch.setattr(skill, "get_db", lambda: db)
        monkeypatch.setattr(summary_skill, "save_skill_result", lambda *a, **kw: None)
        monkeypatch.setattr("src.config.DATA_DIR", tmp_path)
        for year, profit, cash in [(2023, -5, 1), (2024, -2, 0)]:
            for period in ("FY", "Q3"):
                key = {"company_name": "样本", "stock_code": "000001", "report_year": year, "report_period": period}
                db.insert_record("consolidated_income_statement", **key, net_profit=profit,
                                 operating_revenue=100, net_profit_attributable_to_parent=profit)
                db.insert_record("consolidated_cash_flow_statement", **key, net_cash_from_operations=cash)
                if period == "Q3":
                    db.insert_record("quarterly_financial_metrics", **key, scope="CURRENT",
                                     operating_revenue=30, net_cash_from_operations=4)

        yield {"company_name": "样本", "stock_code": "000001", "report_year": 2024, "report_period": "FY"}


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("coordinator", [False, True])
def test_optional_workflows(sample, monkeypatch, enabled, coordinator):
    calls = []
    prompts = []
    real = skills.run_skill

    def run(name, state, llm, **kwargs):
        calls.append(name)
        if name in ("cyclical", "dividend", "fundamental"):
            return {name + "_analysis": {"sample": True}}
        return real(name, state, llm, **kwargs)

    def reply(prompt):
        prompts.append(prompt.to_string())
        return '{"combined_rating":"HOLD","key_strengths":["优势样本"],"analysis_evidence":"错误"}'

    monkeypatch.setattr(skills, "run_skill", run)
    llm = RunnableLambda(reply)
    if enabled:
        sample["optional_skills"] = ["capital", "growth", "earnings", "growth"]
    if coordinator:
        monkeypatch.setattr(graph, "create_check_data_availability_node",
                            lambda: lambda _: {"data_availability": {"has_data": True}})
        monkeypatch.setattr(graph, "fetch_capital_changes_node", lambda _: {})
        result = graph.compile_graph(llm).invoke(sample)
        assert "cyclical" in calls and "fundamental" in calls
    else:
        agent = FinancialAgentsGraph(llm, debug=enabled)
        agent.propagate(**sample, business_scope="煤炭 银行")
        result = agent.get_result()
        assert "cyclical" in calls and "fundamental" in calls
    assert calls.count("summary") == len(prompts) == 1
    summary = result["summary"]
    report = Path(summary["report_path"]).read_text(encoding="utf-8")
    assert "HOLD" in report and "优势样本" in report
    if not enabled:
        assert not set(calls) & {"capital", "growth", "earnings"}
        assert "analysis_evidence" not in summary and "补充财报分析" not in report
        return
    assert calls[-4:] == ["earnings", "growth", "capital", "summary"]
    assert result["growth_analysis"]["cumulative"]["rows"][-1]["earnings_quality_cash_lags_profit"]
    assert "补充财报分析" in report and "可选财报分析证据" in prompts[0]
    rows = summary["analysis_evidence"]["records"]
    assert all(r["stock_code"] == "000001" and r["year"] == 2024 and r["sources"] for r in rows)
    by_field = {r["field"]: r for r in rows}
    assert len(rows) == len(by_field)
    cash = by_field["net_cash_from_operations"]
    assert cash["skills"] == ["earnings", "growth", "capital"] and cash["value"] == 0
    assert by_field["cash_conversion_ratio"]["status"] == "不可比"
    assert by_field["cash_for_fixed_assets"]["status"] == "缺失"


def test_q3_separates_quarter_and_cumulative_and_rejects_other_periods(sample):
    sample.update(report_period="Q3", optional_skills=["earnings", "growth", "capital"])
    sample.update(run_optional_analysis(sample))
    evidence = collect_evidence(sample)
    assert "FY" in evidence["errors"]["capital"]
    assert "error_msg" not in sample
    assert [(r["scope"], r["value"]) for r in evidence["records"]
            if r["field"] == "operating_revenue"] == [("累计", 100), ("单季", 30)]
    for override in ({"report_period": "FY"}, {"stock_code": "000002"}, {"report_year": 2025}):
        assert not collect_evidence({**sample, **override})["records"]


def test_optional_error_isolated(sample, monkeypatch):
    def fail():
        raise RuntimeError("failed")

    monkeypatch.setattr(earnings_skill, "get_db", fail)
    sample.update(optional_skills=["growth", "earnings"])
    result = run_optional_analysis(sample)
    assert result["growth_analysis"] and set(result["optional_skill_errors"]) == {"earnings"}
    with pytest.raises(ValueError):
        run_optional_analysis({"optional_skills": ["unknown"]})


def test_conflicting_sources_are_not_counted_as_independent_evidence(sample):
    sample.update(optional_skills=["earnings", "capital", "growth"])
    sample.update(run_optional_analysis(sample))
    sample["capital_analysis"]["rows"][-1]["consolidated_cash_flow_statement"]["net_cash_from_operations"] = 99
    rows = collect_evidence(sample)["records"]
    cash = [r for r in rows if r["field"] == "net_cash_from_operations"]
    assert len(cash) == 1 and cash[0]["value"] is None and cash[0]["status"] == "来源冲突"


def test_bulk_reads_shared_only_within_this_run(sample, monkeypatch):
    from collections import Counter
    from src.db import ReportKey, StatementRepository

    db = earnings_skill.get_db()
    counts = Counter()
    original = db.filter_records

    def count(table, **kw):
        counts[table] += 1
        return original(table, **kw)

    monkeypatch.setattr(db, "filter_records", count)
    sample.update(optional_skills=["earnings", "growth", "capital"])
    income = "consolidated_income_statement"
    for expected in (1, 2):
        result = run_optional_analysis(sample)
        assert not result["optional_skill_errors"]
        for table in (income, "consolidated_balance_sheet", "consolidated_cash_flow_statement"):
            assert counts[table] == expected

    repo = StatementRepository(db, task_cache={})
    key = ReportKey(stock_code="000001", period="FY")
    rows = repo.get_multi_year_statement(key, income, 2023, 2023)
    assert list(rows) == [2023]
    rows[2023]["net_profit"] = 99
    assert repo.get_multi_year_statement(key, income, 2023, 2024)[2023]["net_profit"] == -5
    for other in (ReportKey(stock_code="000002", period="FY"), ReportKey(stock_code="000001", period="H1")):
        assert not repo.get_multi_year_statement(other, income, 2023, 2024)
