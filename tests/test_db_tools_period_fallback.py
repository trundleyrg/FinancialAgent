"""报告期回退:某年只有季报时,按 FY 查应回退到该年最新可用期间。

## 场景

年中做分析时,当年年报还没出(如 2026-12 时 2026 年报未发布,
只有 Q1/H1/Q3 季报)。这时按 ``report_period='FY'`` 查三表 → **落空**
→ skill 报「财务数据为空」。

实测:000423 跑 2026 年分析(2026 仅有 H1 半年报)时
``main.py analyze 000423 2026`` 报:
    财务数据为空 (000423 2026 FY),无法进行红利股分析

## 期望

指定期间查不到时,退到**该年该股票实际可用的最新期间**,
并把实际使用的期间回传(让报告标题/口径说明能写清用的是哪一期)。
"""
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import MagicMock, patch

import pytest

from src.tools import db_tools


class _FakeRepo:
    """记录查询参数 + 按 (year, period) 返回预置数据。"""

    def __init__(self, data: Dict[Tuple[int, str], Dict[str, Any]]):
        self.data = data
        self.calls: List[Dict[str, Any]] = []

    def get_statement(self, key, statement: str) -> Optional[Dict[str, Any]]:
        self.calls.append({
            "year": key.year, "period": key.period,
            "statement": statement,
        })
        return self.data.get((key.year, key.period))

    def get_multi_year_all_statements(self, key, start_year, end_year):
        out: Dict[int, Dict[str, Dict[str, Any]]] = {}
        for y in range(start_year, end_year + 1):
            rows = {}
            for period in ("FY", "H1", "Q1", "Q3"):
                row = self.data.get((y, period))
                if row:
                    rows[f"consolidated_{period.lower()}"] = row
                    break
            if rows:
                out[y] = rows
        return out

    def get_quarterly_metrics(self, key):
        return {"CURRENT": None, "YTD": None}


def _patch_repos(repo):
    return patch.object(db_tools, "_get_repos", return_value=(repo, MagicMock()))


def test_get_all_financial_data_falls_back_to_available_period():
    """FY 查不到 → 退到该年可用的最新期间(H1)。"""
    repo = _FakeRepo({
        (2026, "H1"): {
            "operating_revenue": 3_155_143_496.50,
            "net_profit_attributable_to_parent": 860_377_588.81,
        },
    })
    with _patch_repos(repo):
        out = db_tools.get_all_financial_data(
            company_name="东阿阿胶股份有限公司",
            year=2026, period="FY", stock_code="000423",
        )

    assert out["income_statement"] is not None, "应回退到 H1 期间"
    assert out["income_statement"]["operating_revenue"] == 3_155_143_496.50
    # 查询过 FY(失败)后才回退
    periods_queried = [c["period"] for c in repo.calls]
    assert "FY" in periods_queried
    assert "H1" in periods_queried, "应尝试回退期间"


def test_get_all_financial_data_prefers_exact_period():
    """FY 存在时直接用 FY,不触发回退。"""
    repo = _FakeRepo({
        (2025, "FY"): {"operating_revenue": 6_700_471_844.47},
        (2025, "H1"): {"operating_revenue": 2_000_000_000.00},
    })
    with _patch_repos(repo):
        out = db_tools.get_all_financial_data(
            company_name="东阿阿胶股份有限公司",
            year=2025, period="FY", stock_code="000423",
        )
    assert out["income_statement"]["operating_revenue"] == 6_700_471_844.47
    # 只查了 FY,没查别的期间
    assert {c["period"] for c in repo.calls} == {"FY"}


def test_get_all_financial_data_returns_empty_when_year_absent():
    """整年都没有数据 → 保持空(不臆造)。"""
    repo = _FakeRepo({})
    with _patch_repos(repo):
        out = db_tools.get_all_financial_data(
            company_name="东阿阿胶股份有限公司",
            year=2099, period="FY", stock_code="000423",
        )
    assert out["income_statement"] is None


def test_resolve_available_period_prefers_latest_quarter():
    """可用期间选择按**三表口径**的覆盖时间从长到短:FY > Q3 > H1 > Q1。

    ⚠️ 三表里 Q3 是 **1-9 月累计数**(不是 7-9 月单季 —— 单季数在
    ``quarterly_financial_metrics`` 的 scope='CURRENT' 里)。所以 Q3 覆盖
    9 个月,比 H1 的 6 个月长,应排在 H1 前面。
    实测 600285 2026:三表 Q3 营收 31.40 亿 = KPI 的 YTD,单季只有 9.92 亿。
    按「Q3 只有 3 个月」排序会让多年序列退到 H1,白丢 3 个月数据。
    """
    from src.config import PERIOD_FALLBACK_ORDER
    from src.tools.db_tools import _resolve_available_period

    assert PERIOD_FALLBACK_ORDER == ("FY", "Q3", "H1", "Q1")
    # 有 H1 和 Q3 → Q3(9 个月 > 6 个月)
    assert _resolve_available_period(2026, {"H1", "Q3"}) == "Q3"
    # 有 H1 和 Q1 → H1
    assert _resolve_available_period(2026, {"H1", "Q1"}) == "H1"
    # 只有 Q3/Q1 → Q3(时间更近)
    assert _resolve_available_period(2026, {"Q3", "Q1"}) == "Q3"
    # 只有 FY → FY
    assert _resolve_available_period(2026, {"FY"}) == "FY"
    # 空 → None
    assert _resolve_available_period(2026, set()) is None


def test_multi_year_prefers_q3_over_h1_for_three_statements():
    """多年查询:同年有 H1 和 Q3 时取 **Q3**(1-9 月累计,覆盖更长)。

    场景:2026-12 做 2026 年中分析,当年已有 Q3 季报(1-9 月累计),
    比 H1(1-6 月)新 3 个月。
    """
    repo = _FakeRepo({
        (2026, "H1"): {"operating_revenue": 2_147_977_056.01},
        (2026, "Q3"): {"operating_revenue": 3_139_954_050.52},
    })
    with _patch_repos(repo):
        out = db_tools.get_multi_year_financial_data(
            company_name="河南羚锐制药股份有限公司",
            start_year=2026, end_year=2026,
            period="H1", stock_code="600285",
        )
    assert out["2026"]["consolidated_income_statement"]["operating_revenue"] == 3_139_954_050.52
    queried = {(c["year"], c["period"]) for c in repo.calls}
    assert (2026, "Q3") in queried, f"2026 应按 Q3 查,实际查了 {queried}"


def test_get_multi_year_uses_best_available_period_per_year():
    """多年查询:每年各取该年最佳可用期间(FY > H1 > Q3 > Q1)。

    场景:2026-12 分析 2026 年,当年只有 H1 半年报(年报次年 3-4 月才出),
    但窗口 2020-2026 里 2020-2025 都有 FY 年报。若整段都用 period='H1',
    2020-2025 会全部落空 → 趋势表只有 1 年。
    """
    repo = _FakeRepo({
        (2025, "FY"): {"operating_revenue": 6_700_471_844.47},
        (2026, "H1"): {"operating_revenue": 3_155_143_496.50},
    })
    with _patch_repos(repo):
        out = db_tools.get_multi_year_financial_data(
            company_name="东阿阿胶股份有限公司",
            start_year=2025, end_year=2026,
            period="H1", stock_code="000423",
        )
    assert "2025" in out, "2025 应有 FY 数据"
    assert out["2025"]["consolidated_income_statement"]["operating_revenue"] == 6_700_471_844.47
    assert "2026" in out, "2026 应有 H1 数据"
    assert out["2026"]["consolidated_income_statement"]["operating_revenue"] == 3_155_143_496.50
    queried = {(c["year"], c["period"]) for c in repo.calls}
    assert (2025, "FY") in queried, f"2025 应按 FY 查,实际查了 {queried}"
    assert (2026, "H1") in queried, f"2026 应按 H1 查,实际查了 {queried}"


@pytest.mark.parametrize("prior,expected", [(None, None), (75, 20.0)])
def test_fundamental_compares_actual_period_only(monkeypatch, prior, expected):
    from langchain_core.runnables import RunnableLambda
    from src.skills.fundamental import fundamental_skill
    from src.graph.result_persister import build_markdown_report

    rows = {
        (2025, "Q3"): {"operating_revenue": 90, "report_period": "Q3"},
        (2024, "FY"): {"operating_revenue": 100, "report_period": "FY"},
    }
    if prior:
        rows[2024, "Q3"] = {"operating_revenue": prior, "report_period": "Q3"}
    repo = _FakeRepo(rows)
    monkeypatch.setattr(fundamental_skill, "save_skill_result", lambda *args, **kwargs: None)
    with _patch_repos(repo):
        delta = fundamental_skill.run(
            {"company_name": "样本", "report_year": 2025, "report_period": "FY"},
            RunnableLambda(lambda _: '{"growth":{"revenue_growth":-10}}'),
        )
    result = delta["fundamental_analysis"]
    assert result["growth"]["revenue_growth"] == expected
    assert result["report_period"] == "Q3" and result["requested_period"] == "FY"
    assert {c["period"] for c in repo.calls if c["year"] == 2024} == {"Q3"}
    report = build_markdown_report(delta)
    assert "2025 Q3" in report
    assert ("缺少上年同期" if prior is None else "20.0%") in report
