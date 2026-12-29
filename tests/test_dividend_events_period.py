"""分红事件的报告期口径:事件按**年报归期**,不随分析期间变。

## 问题

``capital_change_events`` 的 ``report_period`` 恒为 ``'FY'`` ——
分红事件是按**分配所属的年报年度**记的(2024 年度分配 + 2024 半年度
分配,两条都记 report_year=2024, report_period='FY')。

但 dividend skill 查事件时传的是 ``report_period``(分析期间)。
年中分析时(2026 只有 H1)→ 传 'H1' → **查不到任何事件** →
``dividend_total`` 全靠现金流量表兜底(含利息)→

  1. 逐年分红总额偏大(兜底值含利息)
  2. 「连续分红年限」算成 0(事件路径拿不到,兜底路径下某些年缺失)

实测 000423 2026:报告汇总表「连续分红年限(年) = 0」,
而 2022-2025 明明每年都派了钱。

## 期望

分红事件查询**不按分析期间过滤**,固定用 'FY'。
"""
from unittest.mock import MagicMock, patch

import pytest

from src.skills.dividend import dividend_tools


def _patch_conn(rows):
    """把 get_db() 换成返回固定行的假连接。"""
    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = rows
    fake_db = MagicMock()
    fake_db.sql = conn
    return patch.object(
        dividend_tools, "get_db", return_value=fake_db,
    ), conn


def test_query_events_ignores_analysis_period():
    """查询分红事件时忽略传入的期间,固定用 FY 归期。"""
    rows = [
        (2024, 12.73, None, None, 817_850_566.48, "annual",
         "cash_dividend", "2025-06-01", "scheme"),
        (2024, 11.467, None, None, 736_709_486.66, "interim",
         "cash_dividend", "2024-08-16", "scheme"),
    ]
    patcher, conn = _patch_conn(rows)
    with patcher:
        out = dividend_tools.query_dividend_events_by_year(
            "000423", 2024, 2024, period="H1",
        )
    # 查到了(没被 period='H1' 过滤掉)
    assert "2024" in out
    assert len(out["2024"]) == 2
    # SQL 里用的是 FY
    sql, params = conn.execute.call_args_list[0][0]
    assert "FY" in params, f"应按 FY 归期查事件,实际 params={params}"


def test_query_events_default_period_is_fy():
    """默认期间仍是 FY。"""
    patcher, conn = _patch_conn([])
    with patcher:
        dividend_tools.query_dividend_events_by_year("000423", 2024, 2024)
    _sql, params = conn.execute.call_args_list[0][0]
    assert params[-1] == "FY"


def test_query_events_by_year_same_fix():
    """query_dividend_events_by_year 也一样忽略分析期间。"""
    rows = [
        (2024, 12.73, None, None, 817_850_566.48, "annual",
         "cash_dividend", "2025-06-01", "scheme"),
    ]
    patcher, conn = _patch_conn(rows)
    with patcher:
        out = dividend_tools.query_dividend_events_by_year(
            "000423", 2024, 2024, period="H1",
        )
    assert "2024" in out
    _sql, params = conn.execute.call_args_list[0][0]
    assert params[-1] == "FY"


def test_fetch_total_shares_ignores_analysis_period():
    """总股本同样按 FY 归期查(share_structure 里也是 FY)。"""
    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = [(2024, 643_976_824.0)]
    fake_db = MagicMock()
    fake_db.sql = conn
    with patch.object(dividend_tools, "get_db", return_value=fake_db):
        out = dividend_tools.fetch_total_shares_by_year(
            "000423", 2024, 2024, period="H1",
        )
    assert out["2024"] == 643_976_824.0
    _sql, params = conn.execute.call_args_list[0][0]
    assert params[-1] == "FY"


def test_compute_stability_years_ignores_analysis_period():
    """连续分红年限按 FY 归期查事件(否则年中分析时算成 0)。"""
    conn = MagicMock()
    # 每年都有一笔派息事件
    conn.execute.return_value.fetchone.return_value = (1,)
    fake_db = MagicMock()
    fake_db.sql = conn
    with patch.object(dividend_tools, "get_db", return_value=fake_db):
        years = dividend_tools.compute_dividend_stability_years(
            "000423", 2026, period="H1",
        )
    assert years == 10, f"应数满回溯上限 10 年,实际 {years}"
    # 所有查询都按 FY
    for call in conn.execute.call_args_list:
        _sql, params = call[0]
        assert "FY" in params, f"应按 FY 归期查,实际 params={params}"


@pytest.mark.parametrize("period", ["H1", "Q3"])
def test_target_returns_and_latest_shares_use_annual_data(monkeypatch, period):
    from src.db.db_connector import DatabaseConnector
    from src.skills.dividend import dividend_skill

    with DatabaseConnector("duckdb", ":memory:") as db:
        db.create_tables()
        for module in (dividend_skill, dividend_tools):
            monkeypatch.setattr(module, "get_db", lambda: db)
        key = dict(company_name="A", stock_code="000001", report_year=2024, report_period="FY")
        db.insert_record("share_structure", **key, total_shares=1000)
        db.insert_record(
            "capital_change_events", **key, event_type="cash_dividend",
            event_date="2025-06-01", cash_per_10_shares=5,
            source="test", dividend_kind="annual",
        )
        assert dividend_skill._fetch_total_shares("000001", 2024, period) == 1000
        targets = dividend_tools.compute_target_returns_table(
            "000001", 2024, period=period, target_yields=[5],
        )
        assert targets["total_shares"] == 1000
        assert targets["per_share_dividend"] == 0.5
