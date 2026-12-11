"""季报 KPI 抽取器。"""

from pathlib import Path

import pytest

from src.tools.quarterly_metrics_extractor import (
    QuarterlyMetricsExtractor,
    normalize_metric_label,
    parse_metric_value,
)

Q1_PDF = Path("data/600285/羚锐制药_600285_2025Q1.pdf")
Q3_PDF = Path("data/600285/羚锐制药_600285_2025Q3.pdf")
H1_PDF = Path("data/600285/羚锐制药_600285_2025H1.pdf")


# ── 纯函数 ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("营业收入", "营业收入"),
        ("归属于上市公司股东的\n净利润", "归属于上市公司股东的净利润"),
        (
            "归属于上市公司股东的扣除非 经常性损益的净利润",
            "归属于上市公司股东的扣除非经常性损益的净利润",
        ),
        ("基本每股收益（元/股）", "基本每股收益"),
        ("基本每股收益（元／股）", "基本每股收益"),
        ("加权平均净资产收益率 （%）", "加权平均净资产收益率"),
        ("  归属于上市公司股东的所有者 权益 ", "归属于上市公司股东的所有者权益"),
    ],
)
def test_normalize_metric_label(raw, expected):
    assert normalize_metric_label(raw) == expected


def test_normalize_keeps_deducted_eps_distinct():
    """扣非 EPS 不能被误认成基本 EPS。"""
    a = normalize_metric_label("基本每股收益（元/股）")
    b = normalize_metric_label("扣除非经常性损益后的基本每股收益（元/股）")
    assert a != b


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("1,020,755,870.55", 1020755870.55),
        ("-785,773,789.02", -785773789.02),
        ("0.383", 0.383),
        ("不适用", None),
        ("", None),
        ("增加0.22 个百分点", None),
        ("减少0.17 个 百分点", None),
    ],
)
def test_parse_metric_value(raw, expected):
    assert parse_metric_value(raw) == expected


# ── 真实 PDF ────────────────────────────────────────────────────


@pytest.mark.skipif(not Q1_PDF.exists(), reason="缺 Q1 夹具")
def test_extract_q1():
    data = QuarterlyMetricsExtractor(str(Q1_PDF)).extract()
    cur = data["CURRENT"]
    assert cur["operating_revenue"] == 1020755870.55
    assert cur["net_profit_attributable_to_parent"] == 216817540.12
    assert cur["net_profit_deducted_non_recurring"] == 203920717.25
    assert cur["net_cash_from_operations"] == 117615900.12
    assert cur["basic_eps"] == 0.383
    assert cur["diluted_eps"] == 0.382
    assert cur["weighted_roe"] == 6.81
    assert cur["total_assets"] == 5410895780.92
    assert cur["total_equity_attributable_to_parent"] == 3311522505.91
    # 一季报没有「年初至报告期末」块
    assert "YTD" not in data


@pytest.mark.skipif(not Q3_PDF.exists(), reason="缺 Q3 夹具")
def test_extract_q3_has_current_and_ytd():
    data = QuarterlyMetricsExtractor(str(Q3_PDF)).extract()
    cur, ytd = data["CURRENT"], data["YTD"]
    # 本报告期 = 7-9 月单季
    assert cur["operating_revenue"] == 942156123.36
    assert cur["net_profit_attributable_to_parent"] == 176546803.24
    # 年初至报告期末 = 1-9 月累计
    assert ytd["operating_revenue"] == 3041361639.17
    assert ytd["net_profit_attributable_to_parent"] == 650932609.77
    assert ytd["net_cash_from_operations"] == 490387656.36
    assert ytd["basic_eps"] == 1.148
    assert ytd["weighted_roe"] == 20.40
    # 期末指标进 CURRENT
    assert cur["total_assets"] == 5755687724.88
    assert cur["total_equity_attributable_to_parent"] == 3248239730.07


@pytest.mark.skipif(not H1_PDF.exists(), reason="缺 H1 夹具")
def test_extract_h1():
    data = QuarterlyMetricsExtractor(str(H1_PDF)).extract()
    cur = data["CURRENT"]
    assert cur["operating_revenue"] == 2099205515.81
    assert cur["total_profit"] == 551547542.75
    assert cur["net_profit_attributable_to_parent"] == 474385806.53
    assert cur["net_cash_from_operations"] == 355587506.75
    assert cur["basic_eps"] == 0.836
    assert cur["weighted_roe"] == 14.65
    assert cur["total_assets"] == 5572227469.60
    assert cur["total_equity_attributable_to_parent"] == 3066393164.32


# ── 首格为空的 KPI 表版式(000423 2026H1)───────────────────────────
#
# 背景:不同公司的「主要会计数据」表版式不同。000423 2026 半年报的
# 表头首格是**空字符串**(章节标题「四、主要会计数据和财务指标」在表外),
# 而现有实现要求首格 ∈ ("项目","主要会计数据","主要财务指标"),
# 于是整张表被跳过 → 报「未找到主要会计数据表」,季报 KPI 全丢。
#
# 实测:
#   600285 H1 → first='主要会计数据'  ✅ 匹配
#   600285 Q3 → first='项目'          ✅ 匹配
#   000423 H1 → first=''              ❌ 不匹配

H1_BLANK_HEADER_PDF = Path("data/000423/东阿阿胶_000423_2026H1.pdf")


@pytest.mark.skipif(
    not H1_BLANK_HEADER_PDF.exists(), reason="缺 000423 2026H1 夹具",
)
def test_extract_h1_with_blank_first_cell():
    """首格为空但列角色可识别的 KPI 表,也要能抽出来。"""
    data = QuarterlyMetricsExtractor(str(H1_BLANK_HEADER_PDF)).extract()
    cur = data["CURRENT"]
    assert cur["operating_revenue"] == 3155143496.50
    assert cur["net_profit_attributable_to_parent"] == 860377588.81
    assert cur["net_profit_deducted_non_recurring"] == 819872358.90
    assert cur["net_cash_from_operations"] == 81567258.59
    assert cur["basic_eps"] == 1.3400


@pytest.mark.skipif(
    not H1_BLANK_HEADER_PDF.exists(), reason="缺 000423 2026H1 夹具",
)
def test_blank_first_cell_table_is_recognized_by_column_roles():
    """判据:首格为空时,靠列角色(本报告期 / 年初至报告期末)判定是 KPI 表。"""
    from src.tools.quarterly_metrics_extractor import (
        _detect_column_roles,
        _is_kpi_header_table,
    )

    # 首格空 + 有「本报告期」列 → 是 KPI 表
    assert _is_kpi_header_table(["", "本报告期", "上年同期", None, "本报告期比上年\n同期增减"])
    # 首格空 + 无任何角色列 → 不是
    assert not _is_kpi_header_table(["", "", "", ""])
    # 原有三种首格仍然有效
    assert _is_kpi_header_table(["项目", "本报告期", "上年同期"])
    assert _is_kpi_header_table(["主要会计数据", "本报告期\n（1－6月）", "上年同期"])
    assert _is_kpi_header_table(["主要财务指标", "本报告期", "上年同期"])
    # 列角色本身也要正确
    roles = _detect_column_roles(["", "本报告期", "上年同期", None, "本报告期比上年\n同期增减"])
    assert roles.get("current") == 1, f"本报告期列索引应识别为 1,实际 {roles}"
