"""分红报告的「近两年季报收入变化」section 测试。

## 需求

分红 md 报告的「一、关键指标趋势」下面(第一个表之下)增加一块:
近两年的季报营业收入变化 —— 表格 + 图。

## 数据来源与口径

``quarterly_financial_metrics`` 表的 ``scope='CURRENT'``(报表的「本报告期」列):

    Q1 → 1-3 月(单季)
    H1 → 1-6 月(半年累计)
    Q3 → 7-9 月(单季)  ← 三季报的「本报告期」是单三季度,不是 1-9 月

三个报告期口径不同(单季 / 半年累计 / 单季),所以表里必须标注
「覆盖窗口」,否则读者会把 H1 的半年数与 Q1/Q3 的单季数直接比大小。

报告期顺序按自然序 Q1 → H1 → Q3(字典序会把 H1 排到最前,必须显式指定)。
"""
from pathlib import Path

import pandas as pd
import pytest

from src.skills.dividend.dividend_tools import (
    _QUARTER_PERIOD_ORDER,
    _QUARTER_PERIOD_WINDOWS,
    query_quarterly_revenue_series,
    render_quarterly_revenue_chart,
)


# ──────────────────────────────────────────────────────────────────────────────
# query_quarterly_revenue_series
# ──────────────────────────────────────────────────────────────────────────────


def _patch_conn(monkeypatch, rows):
    """把 get_db() 换成返回固定查询结果的假连接。"""
    from unittest.mock import MagicMock

    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = rows
    fake_db = MagicMock()
    fake_db._duckdb_conn = conn
    monkeypatch.setattr(
        "src.skills.dividend.dividend_tools.get_db", lambda: fake_db,
    )
    return conn


def test_query_series_groups_by_period_and_year(monkeypatch):
    """返回值按「报告期 → 年份 → 营收(亿元)」组织。"""
    rows = [
        (2024, "Q1", 1_020_755_870.55),
        (2024, "H1", 2_099_205_515.81),
        (2024, "Q3", 3_041_361_639.17),
        (2025, "Q1", 1_100_000_000.00),
        (2025, "H1", 2_300_000_000.00),
        (2025, "Q3", 3_300_000_000.00),
    ]
    _patch_conn(monkeypatch, rows)

    series = query_quarterly_revenue_series("600285", years=2, end_year=2025)

    assert set(series.keys()) == {"Q1", "H1", "Q3"}
    assert series["Q1"]["2025"] == pytest.approx(11.0)
    assert series["Q3"]["2024"] == pytest.approx(30.4136163917)
    assert series["H1"]["2025"] == pytest.approx(23.0)


def test_query_series_filters_by_year_window(monkeypatch):
    """只取窗口内的年份(近 N 年)。"""
    rows = [
        (2020, "Q1", 1_000.0),
        (2023, "Q1", 2_000.0),
        (2024, "Q1", 3_000.0),
        (2025, "Q1", 4_000.0),
    ]
    _patch_conn(monkeypatch, rows)

    series = query_quarterly_revenue_series("600285", years=2, end_year=2025)
    # 窗口 = end_year 往前 2 年 → 2024-2025(不含 2023)
    assert set(series["Q1"].keys()) == {"2024", "2025"}


def test_query_series_excludes_fy_period(monkeypatch):
    """FY(年报)不参与季报序列 —— 年报走三表,不在季报 KPI 表里。"""
    rows = [
        (2024, "FY", 9_000.0),
        (2024, "Q1", 1_000.0),
        (2025, "Q1", 2_000.0),
    ]
    _patch_conn(monkeypatch, rows)
    series = query_quarterly_revenue_series("600285", years=2, end_year=2025)
    assert "FY" not in series


def test_query_series_returns_empty_when_no_rows(monkeypatch):
    """没有季报数据 → 返回空 dict(调用方据此跳过该 section)。"""
    _patch_conn(monkeypatch, [])
    assert query_quarterly_revenue_series("600285", years=2, end_year=2025) == {}


def test_query_series_returns_empty_on_db_error(monkeypatch):
    """DB 异常 → 返回空 dict,不抛错(报告仍能生成)。"""
    from unittest.mock import MagicMock

    fake_db = MagicMock()
    type(fake_db)._duckdb_conn = property(
        lambda self: (_ for _ in ()).throw(RuntimeError("db down"))
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_tools.get_db", lambda: fake_db,
    )
    assert query_quarterly_revenue_series("600285", years=2, end_year=2025) == {}


# ──────────────────────────────────────────────────────────────────────────────
# render_quarterly_revenue_chart
# ──────────────────────────────────────────────────────────────────────────────


def test_render_chart_writes_png_and_table(tmp_path):
    """生成 PNG + 返回宽表(index=报告期,columns=年份)。"""
    series = {
        "Q1": {"2024": 10.21, "2025": 11.00},
        "H1": {"2024": 20.99, "2025": 23.00},
        "Q3": {"2024": 9.42, "2025": 11.23},
    }
    out = tmp_path / "quarterly_revenue.png"
    chart_path, table = render_quarterly_revenue_chart(series, out)

    assert Path(chart_path).exists(), "PNG 应生成"
    assert Path(chart_path).stat().st_size > 1000, "PNG 应非空"
    assert list(table.index) == ["Q1", "H1", "Q3"], (
        f"报告期应按 Q1→H1→Q3 自然序,实际 {list(table.index)}"
    )
    # 列 = 「覆盖窗口」+ 各年份(覆盖窗口列是口径标注,必须有)
    assert list(table.columns) == ["覆盖窗口", "2024", "2025"], (
        f"列应为 覆盖窗口 + 年份,实际 {list(table.columns)}"
    )
    assert table.loc["Q1", "2024"] == pytest.approx(10.21)


def test_render_chart_table_has_window_column(tmp_path):
    """表里要有「覆盖窗口」列 —— 三个报告期口径不同,必须标出来。"""
    series = {
        "Q1": {"2024": 10.21, "2025": 11.00},
        "H1": {"2024": 20.99, "2025": 23.00},
        "Q3": {"2024": 9.42, "2025": 11.23},
    }
    out = tmp_path / "q.png"
    _, table = render_quarterly_revenue_chart(series, out)
    assert "覆盖窗口" in table.columns
    assert table.loc["Q1", "覆盖窗口"] == "1-3月"
    assert table.loc["H1", "覆盖窗口"] == "1-6月"
    assert table.loc["Q3", "覆盖窗口"] == "7-9月"


def test_render_chart_handles_missing_year(tmp_path):
    """某年缺一个报告期 → 该格为 None(不补 0,不崩)。"""
    series = {
        "Q1": {"2024": 10.21, "2025": 11.00},
        "H1": {"2024": 20.99},
        "Q3": {"2024": 9.42, "2025": 11.23},
    }
    out = tmp_path / "q2.png"
    chart_path, table = render_quarterly_revenue_chart(series, out)
    assert Path(chart_path).exists()
    assert table.loc["H1", "2025"] is None or pd.isna(table.loc["H1", "2025"])


def test_render_chart_empty_series(tmp_path):
    """空 series → 不崩(返回空表)。"""
    out = tmp_path / "empty.png"
    chart_path, table = render_quarterly_revenue_chart({}, out)
    assert Path(chart_path).exists()
    assert table.empty


def test_quarter_period_constants():
    """报告期顺序与覆盖窗口的定义。"""
    assert _QUARTER_PERIOD_ORDER == ("Q1", "H1", "Q3")
    assert _QUARTER_PERIOD_WINDOWS == {
        "Q1": "1-3月", "H1": "1-6月", "Q3": "7-9月",
    }


# ──────────────────────────────────────────────────────────────────────────────
# markdown 集成:section 位置 + 有无数据都不崩
# ──────────────────────────────────────────────────────────────────────────────


def _build_md(**kwargs):
    """构造一份含季报子节的报告(新结构:持续性 / 稳定性 / 优劣)。"""
    from src.skills.dividend.dividend_report import build_dividend_report

    result = {
        "dividend_yield": 4.3,
        "payout_ratio": 70.6,
        "dividend_stability_years": 5,
        "cash_flow_coverage": 1.4,
        "strengths": [],
        "weaknesses": [],
        "watch_items": [],
        "valuation": {"pe_ratio": 14.9, "pb_ratio": 3.6},
    }
    return build_dividend_report(result, company_name="测试", stock_code="000001",
                                 report_year=2025, **kwargs)


def test_markdown_includes_quarterly_section_after_trend_table(tmp_path):
    """有季报数据 → 报告里出现「近两年季报收入变化」section,且在趋势表之下。"""
    series = {
        "Q1": {"2024": 10.21, "2025": 11.00},
        "H1": {"2024": 20.99, "2025": 23.00},
        "Q3": {"2024": 9.42, "2025": 11.23},
    }
    out = tmp_path / "q.png"
    chart_path, table = render_quarterly_revenue_chart(series, out)

    md = _build_md(
        quarterly_chart_path="charts/quarterly_revenue_2025.png",
        quarterly_table=table,
    )
    assert "近两年季报收入变化" in md
    assert "charts/quarterly_revenue_2025.png" in md
    assert "覆盖窗口" in md
    # 位置:在「二、经营稳定性」之内、「三、优势」之前
    pos_operating = md.index("## 二、经营稳定性")
    pos_quarterly = md.index("近两年季报收入变化")
    pos_strengths = md.index("## 三、优势")
    assert pos_operating < pos_quarterly < pos_strengths, (
        "季报 section 应在「二、经营稳定性」之内、「三、优势」之前"
    )


def test_markdown_without_quarterly_data_has_no_section():
    """没有季报数据 → 不出现该 section(向后兼容)。"""
    md = _build_md()
    assert "近两年季报收入变化" not in md


def test_markdown_quarterly_section_title_is_configurable(tmp_path):
    """子节标题可由调用方指定(按实际年份数动态生成,避免只有一年数据时
    还写「近两年」名不副实)。"""
    series = {
        "Q1": {"2025": 11.00},
        "H1": {"2025": 23.00},
        "Q3": {"2025": 11.23},
    }
    out = tmp_path / "q.png"
    chart_path, table = render_quarterly_revenue_chart(series, out)

    md = _build_md(
        quarterly_chart_path="charts/quarterly_revenue_2025.png",
        quarterly_table=table,
        quarterly_section_title="2025年季报收入变化",
    )
    assert "### 2025年季报收入变化" in md
    assert "近两年" not in md, (
        "只有一年数据时不应出现「近两年」字样"
    )
