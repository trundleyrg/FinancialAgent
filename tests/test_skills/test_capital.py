import json

import pytest

from src.db.db_connector import DatabaseConnector
from src.skills import run_skill
from src.skills.capital import capital_skill
from src.skills.capital.capital_tools import CASH, INCOME, analyze_capital


def test_capital_separates_annual_flows_and_announcements(monkeypatch):
    with DatabaseConnector("duckdb", ":memory:") as db:
        db.create_tables()
        monkeypatch.setattr(capital_skill, "get_db", lambda: db)
        common = dict(company_name="样本", stock_code="000001", report_period="FY")
        db.insert_record(CASH, **common, report_year=2023, net_cash_from_operations=-12,
                         cash_for_fixed_assets=20, cash_for_subsidiary_acquisition=7,
                         cash_for_debt_repayment=0, cash_from_borrowing=8,
                         cash_for_dividend_and_interest=9, other_cash_for_financing=2)
        db.insert_record(INCOME, **common, report_year=2023, operating_revenue=100)
        db.insert_record(CASH, **common, report_year=2024, net_cash_from_operations=15)
        db.insert_record(CASH, **dict(common, report_period="Q3"), report_year=2024,
                         cash_for_fixed_assets=900)
        db.insert_record("capital_change_events", **common, report_year=2023, event_type="combination",
                         event_date="2024-03-10", payment_date="2024-05-10", source="公告",
                         cash_dividend_total=6, dividend_kind="annual", bonus_shares_per_10=1)
        result = run_skill("capital", {"stock_code": "000001", "report_year": 2024},
                           None, trend_years=2)["capital_analysis"]

    json.dumps(result, allow_nan=False)
    first, last = result["rows"]
    assert first[CASH]["cash_for_subsidiary_acquisition"] == 7
    assert first[CASH]["cash_for_debt_repayment"] == 0
    assert "cash_for_debt_repayment" not in first["gaps"]
    assert first[CASH]["cash_for_dividend_and_interest"] == 9
    assert first["dividend_announcements"][0]["cash_dividend_total"] == 6
    assert first["dividend_announcements"][0]["payment_date"] == "2024-05-10"
    assert first["capital_change_events"][0]["bonus_shares_per_10"] == 1
    assert first["capex_to_revenue_pct"] == 20
    assert first["next_year_operating_cash"] == 15
    assert first["buyback"] is None
    assert last["dividend_announcements"] == []
    assert "cash_for_fixed_assets" in last["gaps"]
    assert last["capex_to_revenue_pct"] is None
    assert "独立披露的回购支付" not in result["report"]
    assert "购建长期资产 | 20.00 | 缺" in result["report"]


@pytest.mark.parametrize("source,count,expected", [("公告", 1, 3), ("", 1, None), ("公告", 2, None)])
def test_only_independent_buybacks_and_adjacent_years(source, count, expected):
    record = dict(stock_code="000001", report_year=2022, amount=3, source=source)
    rows = analyze_capital(
        "000001", range(2022, 2025),
        {2022: {"cash_for_fixed_assets": 0}, 2024: {"net_cash_from_operations": 12}},
        {2022: {"operating_revenue": 0}},
        [{"report_year": 2022, "event_type": "cash_dividend", "cash_per_10_shares": 1}],
        [record] * count + [dict(record, stock_code="000002")],
    )
    assert (rows[0]["buyback"] or {}).get("amount") == expected
    assert rows[0]["next_year_operating_cash"] is None
    assert rows[0]["capex_to_revenue_pct"] is None
    assert "cash_dividend_total" in rows[0]["gaps"]


def test_capital_rejects_interim_periods():
    result = run_skill("capital", {"stock_code": "000001", "report_year": 2024, "report_period": "Q3"}, None)
    assert result["capital_analysis"] is None
    assert "FY" in result["error_msg"]
