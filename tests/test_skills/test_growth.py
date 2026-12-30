import pytest

from src.db.db_connector import DatabaseConnector
from src.skills import run_skill
from src.skills.growth import growth_skill
from src.skills.growth.growth_tools import compare_segment_revenue


def test_growth_keeps_q3_cumulative_and_single_quarter_separate(monkeypatch):
    with DatabaseConnector("duckdb", ":memory:") as db:
        db.create_tables()
        monkeypatch.setattr(growth_skill, "get_db", lambda: db)
        for year, revenue, current_revenue, profit, operating_cash in (
            (2020, 100, 40, 10, 15),
            (2023, 110, 45, 0, 5),
            (2024, 120, 50, 20, 3),
        ):
            common = dict(company_name="样本", stock_code="000001", report_year=year)
            q3 = {**common, "report_period": "Q3"}
            db.insert_record("consolidated_income_statement", **q3, operating_revenue=revenue,
                             operating_costs=80, net_profit_attributable_to_parent=profit)
            db.insert_record("consolidated_income_statement", **common, report_period="H1",
                             operating_costs=50)
            db.insert_record("consolidated_cash_flow_statement", **q3,
                             net_cash_from_operations=operating_cash, cash_for_subsidiary_acquisition=2)
            db.insert_record("quarterly_financial_metrics", **q3, scope="CURRENT",
                             operating_revenue=current_revenue, net_cash_from_operations=2)
            db.insert_record("quarterly_financial_metrics", **q3, scope="YTD", operating_revenue=revenue)
        result = run_skill("growth", {
            "stock_code": "000001", "report_year": 2024, "report_period": "Q3",
            "earnings_quality_analysis": {"period_evidence": [
                {"stock_code": "000001", "report_period": "Q3", "year": 2024, "cash_lags_profit": True},
            ]},
        }, None)["growth_analysis"]

    cumulative = result["cumulative"]["rows"][-1]
    single = result["single_quarter"]["rows"][-1]
    assert cumulative["values"]["operating_revenue"] == 120
    assert single["values"]["operating_revenue"] == 50
    assert single["sources"]["operating_revenue"][0]["scope"] == "CURRENT"
    assert single["values"]["gross_margin_pct"] == 40
    assert cumulative["yoy_pct"]["net_profit_attributable_to_parent"] is None
    assert cumulative["base_flags"]["net_profit_attributable_to_parent"] == "nonpositive_base"
    assert cumulative["revenue_growth_with_cash_improvement"] is False
    assert cumulative["earnings_quality_cash_lags_profit"] is True
    assert result["attribution"]["acquisition_revenue_contribution"] is None
    assert result["attribution"]["price_volume_split"] is None
    cagr = result["cumulative"]["cagr"]["operating_revenue"]
    assert cagr["elapsed_years"] == 4
    assert cagr["pct"] == pytest.approx(4.66)


def test_segments_report_renames_and_quantify_comparable_group():
    rows = []
    for year, name, revenue in ((2023, "老名称", 40), (2024, "新名称", 60)):
        rows.extend([
            {"report_date": f"{year}-12-31", "segment_type": "按产品分类",
             "item_name": name, "revenue": revenue},
            {"report_date": f"{year}-12-31", "segment_type": "按地区分类",
             "item_name": "国内", "revenue": revenue},
        ])
    result = compare_segment_revenue(rows, 2024, "FY")
    grouped = {row["segment_type"]: row for row in result["comparisons"]}
    renamed = grouped["按产品分类"]
    assert renamed["status"] == "classification_or_items_changed"
    assert renamed["revenue_changes"] == []
    assert grouped["按地区分类"]["revenue_changes"][0]["revenue_change"] == 20
