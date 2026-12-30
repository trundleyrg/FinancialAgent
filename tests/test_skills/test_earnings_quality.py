import pytest

from src.db.db_connector import DatabaseConnector
from src.skills import run_skill
from src.skills.earnings import earnings_skill


def test_earnings_quality_reads_comparable_reports(monkeypatch):
    with DatabaseConnector("duckdb", ":memory:") as db:
        db.create_tables()
        monkeypatch.setattr(earnings_skill, "get_db", lambda: db)
        for year, profit, cash, revenue, receivable in (
            (2022, 10, 12, 100, 20),
            (2023, 12, 11, 110, 35),
            (2024, 14, 9, 120, None),
            (2025, 0, -5, 130, 5),
        ):
            record = {"stock_code": "000001", "company_name": "样本", "report_year": year}
            h1 = {**record, "report_period": "H1"}
            db.insert_record("consolidated_income_statement", **h1,
                             net_profit=profit, operating_revenue=revenue,
                             operating_costs=60, investment_income=1, asset_disposal_income=0)
            db.insert_record("consolidated_cash_flow_statement", **h1, net_cash_from_operations=cash)
            db.insert_record("consolidated_balance_sheet", **h1, accounts_receivable=receivable, inventory=22)
            db.insert_record("consolidated_balance_sheet", **record, report_period="FY",
                             accounts_receivable=3, inventory=18)
        result = run_skill("earnings", {
            "stock_code": "SZ.000001", "report_year": 2025, "report_period": "H1",
        }, llm=None, trend_years=4)["earnings_quality_analysis"]

    assert result["consecutive_cash_divergence_years"] == [2023, 2024]
    assert {"year": 2023, "field": "accounts_receivable"} in result["working_capital_outgrowth"]
    by_year = {row["year"]: row for row in result["period_evidence"]}
    assert {row["report_period"] for row in by_year.values()} == {"H1"}
    assert by_year[2023]["cash_conversion_ratio"] == pytest.approx(11 / 12, abs=0.0001)
    assert by_year[2023]["inventory_days"] == pytest.approx(20 / 60 * 181, abs=0.01)
    assert by_year[2024]["receivables_days"] is None
    assert by_year[2025]["amounts"]["net_profit"] == 0
    assert by_year[2025]["amounts"]["operating_cash_flow"] == -5
    assert by_year[2025]["cash_conversion_ratio"] is None
    assert result["profit_comparability_items"]["asset_disposal_income"] == []
    assert result["sources"]["operating_cash_flow"]["field"] == "net_cash_from_operations"
