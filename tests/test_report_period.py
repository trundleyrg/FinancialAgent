"""按当前时间估计「最新一份定期报告」的单元测试。

依据 A 股定期报告披露时限:
    年报 上一年度 → 本年 4/30 前;一季报 本年 → 本年 4/30 前
    半年报 本年 → 本年 8/31 前;三季报 本年 → 本年 10/31 前
"""
from datetime import datetime

import pytest

from src.tools.report_period import (
    estimate_latest_report,
    select_analysis_period,
)


@pytest.mark.parametrize(
    "now,expected",
    [
        # 11-12 月:本年前三季度(10/31 前披露)
        (datetime(2026, 11, 1), (2026, "Q3")),
        (datetime(2026, 12, 26), (2026, "Q3")),
        # 9-10 月:本年半年度(8/31 前披露)
        (datetime(2026, 9, 1), (2026, "H1")),
        (datetime(2026, 10, 31), (2026, "H1")),
        # 5-8 月:上一年度年报(半年报未出)
        (datetime(2026, 5, 1), (2025, "FY")),
        (datetime(2026, 8, 30), (2025, "FY")),
        # 1-4 月:上一年度年报(与本年一季报同期披露)
        (datetime(2026, 1, 15), (2025, "FY")),
        (datetime(2026, 4, 30), (2025, "FY")),
    ],
)
def test_estimate_latest_report(now, expected):
    assert estimate_latest_report(now) == expected


def test_estimate_latest_report_defaults_to_now():
    """不传时间 → 用当前时间(本机时钟)。"""
    year, period = estimate_latest_report()
    assert isinstance(year, int)
    assert period in ("FY", "H1", "Q3", "Q1")


def test_select_prefers_estimated_period():
    """估算的那一期在库里 → 直接用它。"""
    available = {2026: ["Q1", "H1", "Q3"], 2025: ["FY"]}
    assert select_analysis_period(
        available, datetime(2026, 12, 26)
    ) == (2026, "Q3")


def test_select_falls_back_within_same_year():
    """估算的期次没有 → 同年内取覆盖时间最长的一期。"""
    available = {2026: ["Q1", "H1"], 2025: ["FY"]}
    assert select_analysis_period(
        available, datetime(2026, 12, 26)
    ) == (2026, "H1")


def test_select_falls_back_to_previous_year():
    """估算年份整年没有数据 → 上一年(优先 FY)。"""
    available = {2025: ["FY"], 2024: ["FY"]}
    assert select_analysis_period(
        available, datetime(2026, 12, 26)
    ) == (2025, "FY")


def test_select_returns_estimate_when_db_is_empty():
    """库里什么都没有 → 返回估算值(调用方走「无数据」路径)。"""
    assert select_analysis_period({}, datetime(2026, 12, 26)) == (2026, "Q3")


def test_select_prefers_fy_in_estimated_year_when_present():
    """1-4 月估算上一年度年报;该年报在库里就用它(而不是三季报)。"""
    available = {2025: ["FY", "Q3"], 2026: ["Q1"]}
    assert select_analysis_period(
        available, datetime(2026, 3, 15)
    ) == (2025, "FY")
