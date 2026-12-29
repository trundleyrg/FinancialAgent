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
