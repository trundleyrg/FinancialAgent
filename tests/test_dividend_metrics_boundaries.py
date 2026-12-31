import pytest

from src.skills.dividend.dividend_tools import compute_revenue_profit_changes, extract_dividend_info


def test_cagr_uses_elapsed_years():
    values = {
        "2020": {"operating_revenue": 100, "net_profit": 100},
        "2024": {"operating_revenue": 146.41, "net_profit": 146.41},
    }
    result = compute_revenue_profit_changes(values)
    assert result["revenue_cagr"] == pytest.approx(10)
    assert result["net_profit_cagr"] == pytest.approx(10)


@pytest.mark.parametrize("capex, fcf, coverage", [(None, None, None), (0, 25, 5)])
def test_fcf_distinguishes_absent_and_zero_capex(capex, fcf, coverage):
    report = {
        "income_statement": {"net_profit": 10},
        "cash_flow": {
            "net_cash_from_operations": 25,
            "cash_for_fixed_assets": capex,
            "cash_for_dividend_and_interest": 5,
        },
    }
    result = extract_dividend_info(report)
    assert result["free_cash_flow"] == fcf
    assert result["fcf_coverage"] == coverage


def test_optional_plot_dependencies_do_not_leave_invalid_png(tmp_path, monkeypatch):
    import sys
    from src.skills.dividend.dividend_tools import (
        render_debt_structure_chart,
        render_quarterly_revenue_chart,
    )

    monkeypatch.setitem(sys.modules, "matplotlib", None)
    debt_path = tmp_path / "debt.png"
    quarterly_path = tmp_path / "quarterly.png"

    assert render_debt_structure_chart({}, debt_path) is None
    chart, table = render_quarterly_revenue_chart({"Q1": {"2024": 8.0}}, quarterly_path)
    assert chart is None
    assert table.loc["Q1", "2024"] == 8.0
    assert not debt_path.exists()
    assert not quarterly_path.exists()


def test_report_retries_incomplete_and_invalid_json_in_same_budget(monkeypatch):
    from unittest.mock import Mock

    from langchain_core.exceptions import OutputParserException
    from src.skills.dividend import dividend_skill

    monkeypatch.setattr(dividend_skill.time, "sleep", lambda _: None)
    complete = {
        "strengths": [{"point": "盈利稳定。", "evidence": "经营现金流覆盖指标完整。"}],
        "weaknesses": [],
        "watch_items": [],
        "summary": "估值需结合历史表现。",
    }
    chain = Mock()
    chain.invoke.side_effect = [{}, OutputParserException("bad JSON"), complete]
    assert dividend_skill._invoke_dividend_report(chain, {}) == complete
    assert chain.invoke.call_count == 3


@pytest.mark.parametrize("year,period,base,value,yoy,cagr", [
    ("2025", "FY", 100, 121, None, 10),
    ("2024", "Q3", 100, 121, None, None),
    ("2024", "FY", -1, 10, None, None),
    ("2024", "FY", 100, 100, 0, 0),
    ("2024", "FY", 100, None, None, None),
    ("2024", "FY", 100, -10, -110, None),
])
def test_growth_comparability(year, period, base, value, yoy, cagr):
    result = compute_revenue_profit_changes({
        "2023": {"net_profit": base}, year: {"report_period": period, "net_profit": value},
    })
    assert result["net_profit_yoy"] == [None, yoy]
    assert result["net_profit_cagr"] == cagr
