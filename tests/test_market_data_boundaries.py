from datetime import date

import pytest

from src.tools import market_data_tool


@pytest.mark.parametrize("code, prefix", [
    ("300001", "SZ"), ("301001", "SZ"), ("689009", "SH"),
    ("430047", "BJ"), ("835185", "BJ"), ("920001", "BJ"),
])
def test_market_prefix_for_growth_and_beijing_codes(code, prefix):
    assert market_data_tool._ensure_market_prefix(code) == prefix + code


def test_dividend_stats_filters_announcement_years(monkeypatch):
    year = date.today().year
    history = [
        {"report_date": f"{year - 2}-01-01", "event_type": "分红", "cash_per_share": 10},
        {"report_date": f"{year - 1}-01-01", "event_type": "分红", "cash_per_share": 2},
        {"report_date": f"{year}-01-01", "event_type": "分红", "cash_per_share": 3},
        {"report_date": "-", "event_type": "分红", "cash_per_share": 10},
    ]
    monkeypatch.setattr(market_data_tool, "get_dividend_history", lambda _: history)
    result = market_data_tool.get_dividend_stats("000001", years=2)
    assert result["event_count"] == 2
    assert result["total_cash_per_share"] == 5
    assert result["last_cash_per_share"] == 3
