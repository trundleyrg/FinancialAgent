"""红利股报告生成器(report.build_dividend_report)单元测试。"""
import pytest

from src.skills.dividend.dividend_report import (
    CASHFLOW_COLS,
    DIVIDEND_COLS,
    PROFIT_COLS,
    SOLVENCY_COLS,
    build_dividend_report,
)
from src.skills.dividend.dividend_sustainability import compute_sustainability

SHARES = 6.4e8


def _summary() -> dict:
    return {
        "2020": {
            "operating_revenue": 34.0e8, "operating_costs": 20.0e8,
            "net_profit": 0.4e8, "operating_profit": 1.0e8,
            "financial_expenses": 0.1e8,
            "net_cash_from_operations": 3.0e8, "cash_for_fixed_assets": 1.0e8,
            "net_cash_from_financing": -1.0e8,
            "cash_for_dividend_and_interest": None,
            "total_assets": 100.0e8, "total_liabilities": 25.0e8,
            "total_equity_parent": 60.0e8, "monetary_funds": 20.0e8,
        },
        "2021": {
            "operating_revenue": 38.0e8, "operating_costs": 21.0e8,
            "net_profit": 4.4e8, "operating_profit": 5.0e8,
            "financial_expenses": 0.1e8,
            "net_cash_from_operations": 6.0e8, "cash_for_fixed_assets": 1.0e8,
            "net_cash_from_financing": -2.0e8,
            "cash_for_dividend_and_interest": None,
            "total_assets": 110.0e8, "total_liabilities": 26.0e8,
            "total_equity_parent": 65.0e8, "monetary_funds": 25.0e8,
        },
    }


def _events() -> dict:
    return {
        "2020": [{"event_type": "cash_dividend", "cash_per_10_shares": 3.0,
                  "dividend_kind": "annual"}],
        "2021": [{"event_type": "cash_dividend", "cash_per_10_shares": 6.6,
                  "dividend_kind": "annual"}],
    }


def _facts() -> dict:
    debt = {
        "2020": {"total_liabilities": 25.0e8},
        "2021": {"total_liabilities": 26.0e8, "short_term_borrowings": 1.0e8},
    }
    return compute_sustainability(
        _summary(), _events(), {"2020": SHARES, "2021": SHARES}, debt,
    )


_RESULT = {
    "strengths": [
        {"point": "经营现金流常年覆盖分红", "evidence": "经营现金流覆盖倍数 2020 年 1.56 倍"},
    ],
    "weaknesses": [
        {"point": "2020 年分红率远超利润", "evidence": "分红率 2020 年 480%"},
    ],
    "watch_items": ["关注 2022 年分红率是否回落"],
    "summary": "分红连续但 2020 年透支利润。",
    "dividend_yield": 4.5,
    "dividend_stability_years": 10,
    "valuation": {"pe_ratio": 15.2, "pb_ratio": 2.1},
}


def _build(**kwargs) -> str:
    params = dict(
        facts=_facts(),
        company_name="测试公司",
        stock_code="000001",
        report_year=2021,
        report_period="FY",
    )
    params.update(kwargs)
    return build_dividend_report(_RESULT, **params)


# ──────────────────────────────────────────────────────────────────────────────
# 章节结构
# ──────────────────────────────────────────────────────────────────────────────


def test_report_section_order():
    """章节顺序:一、分红持续性 → 二、经营稳定性 → 三、优势 → 四、劣势 → 五、关注点 → 附录。"""
    md = _build()
    positions = [
        md.index("## 一、分红持续性"),
        md.index("## 二、经营稳定性"),
        md.index("## 三、优势"),
        md.index("## 四、劣势"),
        md.index("## 五、风险与关注点"),
        md.index("## 附录 A、估值与股息率"),
        md.index("## 附录 B、口径说明与数据范围"),
    ]
    assert positions == sorted(positions)


def test_report_title_and_window_meta():
    md = _build()
    assert "# 红利股分析报告 - 测试公司 (000001) 2021年年报" in md
    assert "> 报告期: 2021年 FY" in md
    assert "> 分析窗口: 2020-2021(共 2 年)" in md


def test_report_title_uses_actual_period_not_always_annual():
    """年中分析时标题不能写「年报」—— 报告期是 H1 就写「半年报」。"""
    md = build_dividend_report(
        _RESULT, facts=_facts(), company_name="测试", stock_code="000001",
        report_year=2026, report_period="H1",
    )
    assert "# 红利股分析报告 - 测试 (000001) 2026年半年报" in md
    assert "2026年报" not in md
    assert "> 报告期: 2026年 H1" in md


def test_report_chart_above_first_table():
    """图在上、表格在下(历史需求)。"""
    md = _build(chart_path="charts/dividend_trend_2021.png")
    chart_pos = md.index("(charts/dividend_trend_2021.png)")
    table_pos = md.index("| 指标 | 数值 |")
    assert chart_pos < table_pos


def test_report_never_renders_rating_or_score():
    """报告里不出现评级 / 评分(本 skill 不做个股分数评价)。"""
    result = dict(
        _RESULT,
        investment_rating="BUY",
        financial_health_score=82,
        reasoning="建议买入",
    )
    md = build_dividend_report(
        result, facts=_facts(), company_name="X", stock_code="000001",
        report_year=2021,
    )
    assert "BUY" not in md
    assert "82" not in md
    assert "建议买入" not in md
    assert "投资评级" not in md
    assert "财务健康度" not in md


# ──────────────────────────────────────────────────────────────────────────────
# 表格内容
# ──────────────────────────────────────────────────────────────────────────────


def test_report_dividend_table_columns():
    md = _build()
    for col in DIVIDEND_COLS:
        assert col in md, f"分红持续性逐年表应含列「{col}」"
    # 2020:3.0/10 × 6.4 亿股 = 1.92 亿;每股分红 0.30 元;报告期 FY
    assert "| 2020 | FY |" in md
    assert "| 0.30 | 1.92 | 480.00 |" in md


def test_report_shows_announcement_year_column():
    """逐年表要有「公告年」列 —— 年度分配通常在次年公告,读者要看得见这个时差。"""
    facts = _facts()
    facts["dividend_sustainability"]["by_year"][0]["公告年"] = "2021"
    md = build_dividend_report(
        _RESULT, facts=facts, company_name="X", stock_code="000001",
        report_year=2021,
    )
    assert "公告年" in md
    assert "| 2021 |" in md
    assert "公告实施年份" in md, "口径说明要解释「公告年」与「年份」的差别"


def test_report_operating_tables_columns():
    md = _build()
    for col in PROFIT_COLS + CASHFLOW_COLS + SOLVENCY_COLS:
        assert col in md, f"经营稳定性表应含列「{col}」"
    assert "### 盈利能力" in md
    assert "### 现金流质量" in md
    assert "### 偿债能力" in md


def test_report_summary_rows_show_year_lists():
    """汇总表把年份列表渲染成「2020、2021」,空列表渲染成「无」。"""
    md = _build()
    # 2020 分红率 480% > 100%
    assert "| 分红率 >100% 的年份 | 2020 |" in md
    assert "| 断档年份 | 无 |" in md
    assert "| 每股分红下调年份 | 无 |" in md


def test_report_summary_rows_contain_key_metrics():
    md = _build()
    for label in [
        "连续分红年限(年)", "每股分红 CAGR(%)", "分红率均值(%)",
        "经营现金流覆盖倍数 最小值", "自由现金流覆盖倍数 最小值",
        "货币资金/分红 最小值(倍)", "借钱分红嫌疑年份",
        "营收 CAGR(%)", "归母净利亏损年份", "净现比均值(倍)",
        "资产负债率 最高(%)", "利息保障倍数 最低(倍)",
    ]:
        assert label in md, f"汇总表应含「{label}」行"


def test_report_numbers_rounded_and_none_as_na():
    """float → 2 位小数;None → N/A。"""
    md = _build()
    assert "| 34.00 |" in md      # 营业收入 34 亿
    assert "| 480.00 |" in md     # 分红率
    assert "N/A" in md            # 首年 YoY / 有息负债变动等


def test_report_payout_buckets_shown_in_summary():
    """分红率 >100% 的年份按现金流覆盖能力分桶展示。

    规则:「分红率 ≥ 100%」本身不算劣势 —— 覆盖得住(≥1)是优势,
    覆盖不住(<1)才是劣势。
    """
    facts = _facts()
    facts["dividend_sustainability"]["summary"] = {
        "payout_over_100_years": ["2020", "2023"],
        "payout_over_100_covered_years": ["2020"],
        "payout_over_100_uncovered_years": ["2023"],
        "payout_over_100_unknown_years": [],
    }
    md = build_dividend_report(
        _RESULT, facts=facts, company_name="X", stock_code="000001",
        report_year=2021,
    )
    assert "| 分红率 >100% 的年份 | 2020、2023 |" in md
    assert "| 分红率 >100% 且现金流覆盖得住(可作优势) | 2020 |" in md
    assert "| 分红率 >100% 但现金流覆盖不住(是劣势) | 2023 |" in md
    # 口径说明里要讲清这条规则
    assert "本身不是风险信号" in md


def test_report_estimate_section_shows_basis_and_yields():
    """当年分红预估 section 必须写明采用的基准年、分红比例、两个口径的股息率。"""
    facts = _facts()
    facts["dividend_sustainability"]["estimate"] = {
        "target_year": "2026",
        "target_period": "H1",
        "basis_year": "2025",
        "basis_payout_ratio_pct": 100.0,
        "basis_note": "2025 年分红率 100.0%(该年分红总额 ÷ 归母净利润)",
        "annualization_factor": 2.0,
        "annualization_note": "H1 覆盖 6 个月,年化系数 12/6 = 2.00(假设各期间净利均匀分布)",
        "estimate_note": "以上均为预估,实际分红以公司公告为准。",
        "target_net_profit_yi": 8.60,
        "annualized_net_profit_yi": 17.21,
        "estimated_dividend_total_yi": 8.60,
        "estimated_dividend_total_annual_yi": 17.21,
        "estimated_dps": 1.3438,
        "estimated_dps_annual": 2.6875,
        "estimated_dividend_yield_pct": 2.78,
        "estimated_dividend_yield_annual_pct": 5.55,
        "current_price": 48.39,
    }
    md = build_dividend_report(
        _RESULT, facts=facts, company_name="X", stock_code="000001",
        report_year=2026, report_period="H1",
    )
    assert "### 当年分红预估" in md
    assert "年度分配尚未公告" in md
    # 采用的分红比例 + 基准年
    assert "| 采用基准年 | 2025 |" in md
    assert "| 采用的分红比例(%) | 100.00 |" in md
    # 两个口径的股息率都要有
    assert "| **预估股息率 - 当期口径(%)** | **2.78** |" in md
    assert "| **预估股息率 - 年化口径(%)** | **5.55** |" in md
    # 年化系数与说明
    assert "| 年化系数(倍) | 2.00 |" in md
    assert "年化系数 12/6" in md
    # 明确标注是预估
    assert "以上均为预估" in md


def test_report_estimate_shows_basis_actual_reference():
    """预估表要给出基准年的**实际**每股分红与股息率作参照系。

    年化口径靠「各期间净利均匀分布」假设,周期上行股上会偏高
    (实测 000933:年化出 9.00%,而 2025 实际只有 3.77%)。
    """
    facts = _facts()
    facts["dividend_sustainability"]["estimate"] = {
        "target_year": "2026",
        "target_period": "H1",
        "basis_year": "2025",
        "basis_payout_ratio_pct": 44.93,
        "basis_note": "2025 年分红率 44.93%(该年分红总额 ÷ 归母净利润)",
        "basis_actual_dps": 0.80,
        "basis_actual_yield_pct": 3.77,
        "annualization_factor": 2.0,
        "annualization_note": "H1 覆盖 6 个月,年化系数 12/6 = 2.00(假设各期间净利均匀分布)",
        "estimate_note": "以上均为预估,实际分红以公司公告为准。",
        "target_net_profit_yi": 47.81,
        "annualized_net_profit_yi": 95.63,
        "estimated_dividend_total_yi": 21.48,
        "estimated_dividend_total_annual_yi": 42.96,
        "estimated_dps": 0.96,
        "estimated_dps_annual": 1.91,
        "estimated_dividend_yield_pct": 4.50,
        "estimated_dividend_yield_annual_pct": 9.00,
        "current_price": 21.23,
    }
    md = build_dividend_report(
        _RESULT, facts=facts, company_name="X", stock_code="000001",
        report_year=2026, report_period="H1",
    )
    assert "| 参考:2025 年实际每股分红(元) | 0.80 |" in md
    assert "| 参考:2025 年实际股息率(%) | 3.77 |" in md
    assert "周期上行股上会偏高" in md


def test_report_no_estimate_section_when_estimate_absent():
    """没有预估(年度分配已公告)→ 不渲染该 section。"""
    md = _build()
    assert "### 当年分红预估" not in md


def test_report_missing_facts_shows_placeholders():
    """facts 缺失 → 各 section 显示占位,不抛错。"""
    md = build_dividend_report(
        _RESULT, facts=None, company_name="X", stock_code="000001",
        report_year=2021, trend_years=5,
    )
    assert "*（分红持续性指标数据缺失）*" in md
    assert "*（逐年分红数据缺失）*" in md
    assert "*（经营稳定性指标数据缺失）*" in md
    assert "*（盈利数据缺失）*" in md
    # 仍渲染优势 / 劣势
    assert "经营现金流常年覆盖分红" in md
    assert "近 **5 年**" in md


# ──────────────────────────────────────────────────────────────────────────────
# 优势 / 劣势 / 关注点
# ──────────────────────────────────────────────────────────────────────────────


def test_report_strengths_with_evidence():
    md = _build()
    assert "- **经营现金流常年覆盖分红**" in md
    assert "  - 依据:经营现金流覆盖倍数 2020 年 1.56 倍" in md
    assert "- **2020 年分红率远超利润**" in md


def test_report_accepts_plain_string_points():
    """LLM 返回纯字符串数组也能渲染。"""
    result = dict(_RESULT, strengths=["现金流稳定"], weaknesses=[])
    md = build_dividend_report(
        result, facts=_facts(), company_name="X", stock_code="000001",
        report_year=2021,
    )
    assert "- 现金流稳定" in md
    # 空数组 → 暂无
    assert "## 四、劣势\n\n- 暂无" in md


def test_report_watch_items_and_risk_factors_fallback():
    md = _build()
    assert "- 关注 2022 年分红率是否回落" in md

    legacy = {k: v for k, v in _RESULT.items() if k != "watch_items"}
    legacy["risk_factors"] = ["行业政策|收紧"]
    md2 = build_dividend_report(
        legacy, facts=_facts(), company_name="X", stock_code="000001",
        report_year=2021,
    )
    # `|` 必须被转义,否则破坏 markdown
    assert "- 行业政策\\|收紧" in md2


def test_report_no_points_shows_placeholder():
    result = dict(_RESULT, strengths=None, weaknesses=None, watch_items=None)
    md = build_dividend_report(
        result, facts=_facts(), company_name="X", stock_code="000001",
        report_year=2021,
    )
    assert "## 三、优势\n\n- 暂无" in md
    assert "## 五、风险与关注点\n\n- 暂无" in md


def test_report_escapes_pipe_in_points():
    result = dict(
        _RESULT,
        strengths=[{"point": "现金流|充裕", "evidence": "覆盖倍数 1.5|倍"}],
    )
    md = build_dividend_report(
        result, facts=_facts(), company_name="X", stock_code="000001",
        report_year=2021,
    )
    assert "- **现金流\\|充裕**" in md
    assert "依据:覆盖倍数 1.5\\|倍" in md


# ──────────────────────────────────────────────────────────────────────────────
# 图 / 季报 / 负债结构
# ──────────────────────────────────────────────────────────────────────────────


def test_report_debt_chart_in_solvency_section():
    md = _build(debt_chart_path="charts/debt_structure_2021.png")
    solvency_pos = md.index("### 偿债能力")
    chart_pos = md.index("(charts/debt_structure_2021.png)")
    next_section = md.index("## 三、优势")
    assert solvency_pos < chart_pos < next_section


def test_report_quarterly_subsection_under_operating_stability():
    import pandas as pd

    table = pd.DataFrame(
        {"覆盖窗口": ["1-3月"], "2025": [11.00]},
        index=pd.Index(["Q1"], name="报告期"),
    )
    md = _build(
        quarterly_chart_path="charts/quarterly_revenue_2021.png",
        quarterly_table=table,
        quarterly_section_title="2025年季报收入变化",
    )
    assert "### 2025年季报收入变化" in md
    assert "(charts/quarterly_revenue_2021.png)" in md
    assert "覆盖窗口" in md
    pos_operating = md.index("## 二、经营稳定性")
    pos_quarterly = md.index("### 2025年季报收入变化")
    pos_strengths = md.index("## 三、优势")
    assert pos_operating < pos_quarterly < pos_strengths


def test_report_without_quarterly_data_has_no_subsection():
    md = _build()
    assert "季报收入变化" not in md


# ──────────────────────────────────────────────────────────────────────────────
# 附录 A:估值与股息率
# ──────────────────────────────────────────────────────────────────────────────


def test_report_valuation_appendix():
    result = dict(
        _RESULT,
        valuation={
            "pe_ratio": 14.92, "pb_ratio": 3.60,
            "pe_percentile": 28.0, "pb_percentile": 53.9,
            "pe_range": (13.55, 16.88), "pb_range": (3.01, 4.12),
            "valuation_samples": 243,
        },
    )
    md = build_dividend_report(
        result, facts=_facts(), company_name="X", stock_code="000001",
        report_year=2021, dividend_yield_override=5.38,
    )
    appendix = md[md.index("## 附录 A、估值与股息率"):md.index("## 附录 B、")]
    assert "| 股息率(%) | 5.38 |" in appendix
    assert "| 市盈率(倍) | 14.92 |" in appendix
    assert "28.0" in appendix and "53.9" in appendix
    assert "13.55 ~ 16.88" in appendix
    assert "243" in appendix
    assert "不参与" in appendix, "附录应声明估值不参与优劣判断"


def test_report_valuation_percentile_optional():
    md = _build()
    appendix = md[md.index("## 附录 A、估值与股息率"):md.index("## 附录 B、")]
    assert "| 市盈率(倍) | 15.20 |" in appendix
    assert "历史分位" not in appendix


def test_report_target_returns_table():
    rows = [
        {"dividend_yield_pct": 3.0, "implied_market_cap_yi": 170.14, "implied_price": 30.00},
        {"dividend_yield_pct": 5.0, "implied_market_cap_yi": 102.09, "implied_price": 18.00},
    ]
    md = _build(
        target_returns_table=rows,
        target_returns_current_price=20.84,
        target_returns_current_price_source="stock_daily_price",
        target_returns_current_price_date="2026-10-21",
    )
    assert "### 目标股息率 → 反推市值" in md
    assert "| 股息率 | 对应市值(亿元) | 对应价格(元/股) |" in md
    assert "| 3.00 | 170.14 | 30.00 |" in md
    assert "| **当前价格** | **—** | **20.84** |" in md
    assert "当前价格取自 `stock_daily_price` 表 2026-10-21" in md


def test_report_target_returns_absent_by_default():
    md = _build()
    assert "目标股息率" not in md
    assert "反推" not in md


# ──────────────────────────────────────────────────────────────────────────────
# 附录 B:口径说明
# ──────────────────────────────────────────────────────────────────────────────


def test_report_caliber_notes():
    md = _build()
    appendix = md[md.index("## 附录 B、口径说明与数据范围"):]
    assert "**2020-2021**" in appendix
    for keyword in ["分红总额", "分红率(%)", "经营现金流覆盖(倍)", "有息负债", "利息保障倍数"]:
        assert keyword in appendix, f"口径说明应包含「{keyword}」"


def test_report_is_string_and_uses_lf():
    md = _build()
    assert isinstance(md, str)
    assert "\r\n" not in md
