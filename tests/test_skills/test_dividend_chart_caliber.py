"""趋势图/趋势表的口径:不能和报告正文对不上。

## 背景(实测 bug)

dividend skill 的**报告正文**由 ``dividend_sustainability`` 算事实,那里有两条
硬规则:

1. 某年没有分红事件 → **不用**现金流量表兜底(当年现金流里付的股利主要是
   **上一年度**的分配,年度分配次年 5-7 月实施)。
2. 报告期不同 → 不做跨年同比(H1/Q3 是累计窗口,拿它跟全年比是假暴跌)。

但趋势图走的是另一条代码路径(``render_dividend_trend_chart``),当时**没有**
这两条规则,于是图里的数与正文对不上。实测军信股份 301109 的 2026(Q3):

    正文:  分红总额 N/A、分红率 N/A、营收YoY +12.11%(2026 Q3 vs 2025 Q3)
    图表:  分红总额 8.05 亿、分红率 123.33%、营收YoY -11.74%(Q3 累计 vs 全年)

图比正文更"有料" → 读者会信图里的假数。两条规则要在图里也成立。
"""
import pytest

from src.skills.dividend.dividend_tools import (
    _build_dividend_extra_columns,
    compute_revenue_profit_changes,
)

SUMMARY = {
    "2024": {"operating_revenue": 24.0e8, "net_profit": 5.0e8,
             "report_period": "FY",
             "cash_for_dividend_and_interest": 5.0e8},
    "2025": {"operating_revenue": 27.0e8, "net_profit": 7.0e8,
             "report_period": "FY",
             "cash_for_dividend_and_interest": 5.0e8},
    # 2026 只有 Q3(1-9 月累计),且年度分配还没公告
    "2026": {"operating_revenue": 24.0e8, "net_profit": 6.5e8,
             "report_period": "Q3",
             "cash_for_dividend_and_interest": 8.05e8},
}

EVENTS = {
    "2024": [{"event_type": "cash_dividend", "cash_per_10_shares": 9.0,
              "cash_dividend_total": 5.0e8}],
    "2025": [{"event_type": "cash_dividend", "cash_per_10_shares": 6.53,
              "cash_dividend_total": 5.0e8}],
}


def test_chart_does_not_fall_back_to_cash_flow_when_events_available():
    """事件源可用时,没有事件的年份不能用现金流量表兜底。"""
    extras = _build_dividend_extra_columns(
        SUMMARY, EVENTS, {"2024": 5.6e8, "2025": 7.7e8},
    )
    amounts = extras["分红总金额(亿元)"]
    years = sorted(SUMMARY)
    # 2026 没有分红事件 → 空,而不是现金流量表的 8.05 亿
    assert amounts[years.index("2026")] is None
    assert amounts[years.index("2025")] == pytest.approx(5.0)


def test_chart_yoy_skips_incomparable_periods():
    """报告期不同(Q3 vs FY)→ 不算同比(否则是假暴跌)。"""
    changes = compute_revenue_profit_changes(SUMMARY)
    years = changes["years"]
    assert years == ["2024", "2025", "2026"]
    # 2025 vs 2024:同为 FY → 可比
    assert changes["revenue_yoy"][years.index("2025")] == pytest.approx(12.5)
    # 2026(Q3 累计)vs 2025(FY)→ 不可比 → 空
    assert changes["revenue_yoy"][years.index("2026")] is None
    assert changes["net_profit_yoy"][years.index("2026")] is None


def test_chart_yoy_compares_same_period():
    """同报告期相邻 → 照常算同比。"""
    summary = {
        "2025": {"operating_revenue": 20.0e8, "net_profit": 4.0e8,
                 "report_period": "Q3"},
        "2026": {"operating_revenue": 24.0e8, "net_profit": 6.0e8,
                 "report_period": "Q3"},
    }
    changes = compute_revenue_profit_changes(summary)
    assert changes["revenue_yoy"][1] == pytest.approx(20.0)
    assert changes["net_profit_yoy"][1] == pytest.approx(50.0)
