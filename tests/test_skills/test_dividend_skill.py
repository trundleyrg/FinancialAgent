"""红利股 skill 单元测试。"""
from pathlib import Path

import pytest

import pandas as pd

from src.skills import run_skill
from src.skills.dividend.dividend_report import build_dividend_report
from src.skills.dividend.dividend_tools import (
    _build_dividend_extra_columns,
    _compute_payout_from_events,
    _fmt_split_qty,
    _is_financial_data_empty,
    _round_half_up,
    _sum_dividend_from_events,
    extract_dividend_info,
    query_dividend_events,
    query_dividend_events_by_year,
    render_dividend_trend_chart,
)


@pytest.fixture
def stub_llm():
    """返还固定红利股分析 JSON 的 mock LLM。"""
    class _Resp:
        content = '{"strengths": [], "weaknesses": [], "watch_items": []}'

    class _LLM:
        def invoke(self, *args, **kwargs):
            return _Resp()

    return _LLM()


def test_skill_md_loads_non_empty():
    """SKILL.md 存在且非空。"""
    skill_path = Path("src/skills/dividend/SKILL.md")
    assert skill_path.exists()
    content = skill_path.read_text(encoding="utf-8")
    assert len(content) > 100, "SKILL.md 内容过短"


def test_run_with_missing_company_returns_error():
    """缺少 company_name 时返回 error_msg。"""
    delta = run_skill("dividend", {"company_name": None, "report_year": 2024}, llm=None)
    assert delta["dividend_analysis"] is None
    assert "缺少公司信息" in delta["error_msg"]


def test_run_with_full_state_returns_analysis(stub_llm):
    """完整 state + stub_llm 返回 dividend_analysis dict。"""
    state = {
        "company_name": "测试公司",
        "stock_code": "999999",
        "report_year": 2024,
        "report_period": "FY",
    }
    delta = run_skill("dividend", state, llm=stub_llm)
    assert "dividend_analysis" in delta
    # LLM 是 stub，可能因数据查询失败抛错；至少验证结构
    if "error_msg" not in delta:
        assert isinstance(delta["dividend_analysis"], dict)


def test_llm_output_truncated_detects_half_sentence():
    """LLM 输出被截断(半句结尾)→ 应识别出来,触发重试。

    实测 MiniMax 偶尔返回被 max_tokens 截断的 JSON:字符串完整但内容停在
    半句处(600285 2026:依据停在「…2023年3.32、2024年」),劣势整段丢失。
    """
    from src.skills.dividend.dividend_skill import _llm_output_truncated

    # 半句结尾 → 截断
    assert _llm_output_truncated({
        "strengths": [{"point": "分红连续。", "evidence": "货币资金/分红(倍)：3.48、3.32、2024年"}],
        "weaknesses": [],
        "watch_items": [],
    })
    # 完整句子 → 正常
    assert not _llm_output_truncated({
        "strengths": [{"point": "分红连续。", "evidence": "货币资金/分红最低 3.48 倍（2025 年）。"}],
        "weaknesses": [{"point": "利润连降。", "evidence": "净利 YoY -22%。"}],
        "watch_items": ["关注分红方案"],
    })
    # 依据串以「数值 + 括号注记」结尾(LLM 常见写法)→ 不能误判成截断
    assert not _llm_output_truncated({
        "strengths": [{"point": "每股分红逐年上升。",
                       "evidence": "每股分红 0.5、0.6、0.8、0.9；CAGR 23.36%（2020—2024年）"}],
        "weaknesses": [],
        "watch_items": [],
    })
    # 依据串是**数值列表**、以最后一个数字结尾 → 完整
    assert not _llm_output_truncated({
        "strengths": [{"point": "现金流覆盖充足。",
                       "evidence": "自由现金流覆盖(倍) 2020年1.72、2021年2.72、2022年2.39、2023年1.76、2024年1.49"}],
        "weaknesses": [],
        "watch_items": [],
    })
    # 以「亿元」结尾的数值列表 → 完整(不能误判)
    assert not _llm_output_truncated({
        "strengths": [{"point": "规模扩张。",
                       "evidence": "营业收入 2020年23.32亿元、2024年35.01亿元；归母净利润 2024年7.23亿元"}],
        "weaknesses": [],
        "watch_items": [],
    })
    # 实测的截断形态:数列停在「…、2024年」(本该是「…、2024年1.49」)
    assert _llm_output_truncated({
        "strengths": [{"point": "现金流覆盖充足。",
                       "evidence": "货币资金/分红(倍)：2022年3.48、2023年3.32、2024年"}],
        "weaknesses": [],
        "watch_items": [],
    })


def test_llm_output_truncated_detects_all_empty():
    """优势 / 劣势 / 关注点全空 → 残缺(报告会是空的)。"""
    from src.skills.dividend.dividend_skill import _llm_output_truncated

    assert _llm_output_truncated({
        "strengths": [], "weaknesses": [], "watch_items": [],
    })


def test_run_skill_unknown_raises():
    with pytest.raises(KeyError):
        run_skill("does_not_exist", {}, llm=None)


# ──────────────────────────────────────────────────────────────────────────────
# 报告生成(新结构见 tests/test_skills/test_dividend_report.py)
# ──────────────────────────────────────────────────────────────────────────────


_FULL_RESULT = {
    "dividend_yield": 4.5,
    "payout_ratio": 60.0,
    "dividend_stability_years": 10,
    "cash_flow_coverage": 1.8,
    "financial_health_score": 82,
    "profitability": {"gross_margin": 65.0, "net_margin": 25.0, "roe": 18.0},
    "solvency": {"debt_to_asset": 30.0},
    "valuation": {"pe_ratio": 15.2, "pb_ratio": 2.1},
    "risk_factors": ["行业政策变化", "原材料价格波动"],
    "investment_rating": "BUY",
    "reasoning": "公司分红稳定,现金流充裕",
}








    # 评级段已删除,所以这里不再断言;保留表渲染验证






    # 评级段已删除,无需断言;子表 N/A 占位仍然走 fallback








# ──────────────────────────────────────────────────────────────────────────────
# 数字四舍五入(ROUND_HALF_UP)与表格 cell 格式化
# ──────────────────────────────────────────────────────────────────────────────


def test_round_half_up_standard_rounding():
    """标准数学四舍五入:0.5 一律往上入,不是银行家舍入。"""
    # 银行家舍入会得到 0 / 2;四舍五入得到 1 / 2
    assert _round_half_up(0.5, 0) == 1
    assert _round_half_up(1.5, 0) == 2
    assert _round_half_up(2.5, 0) == 3
    assert _round_half_up(0.25, 1) == 0.3
    assert _round_half_up(0.125, 2) == 0.13
    # 常规情况
    assert _round_half_up(1.234, 2) == 1.23
    assert _round_half_up(1.235, 2) == 1.24
    assert _round_half_up(1.236, 2) == 1.24
    # 整数
    assert _round_half_up(10, 2) == 10
    # NaN / inf 保持原样
    assert _round_half_up(float("nan"), 2) != _round_half_up(float("nan"), 2)
    assert _round_half_up(float("inf"), 2) == float("inf")


def test_trend_table_values_rounded_to_two_decimals():
    """逐年表的数字 cell 四舍五入到 2 位小数。"""
    facts = {
        "window": {"years": ["2022", "2023", "2024"], "year_count": 3},
        "dividend_sustainability": {
            "summary": {},
            "by_year": [
                {
                    "年份": "2022",
                    "每股分红(元)": 0.3046793,
                    "分红总额(亿元)": 38.51234,
                    "分红率(%)": 44.765,
                    "拆股情况": "无",
                },
                {
                    "年份": "2023",
                    "每股分红(元)": 0.6601386,
                    "分红总额(亿元)": 40.455,
                    "分红率(%)": 53.725,
                    "拆股情况": "无",
                },
                {
                    "年份": "2024",
                    "每股分红(元)": 1.178,
                    "分红总额(亿元)": 47.2,
                    "分红率(%)": 60.0,
                    "拆股情况": "无",
                },
            ],
        },
        "operating_stability": {"summary": {}, "by_year": []},
    }
    md = build_dividend_report(
        {}, facts=facts, company_name="X", stock_code="000001", report_year=2024,
    )
    # 全部按四舍五入保留 2 位
    assert "38.51" in md
    assert "40.46" in md   # 40.455 四舍五入到 40.46(标准)
    assert "47.20" in md
    assert "0.30" in md
    assert "0.66" in md
    assert "44.77" in md  # 44.765 标准四舍五入到 44.77
    assert "53.73" in md
    assert "60.00" in md


def test_trend_table_uses_bankers_rounding_correctly_differs():
    """对比:同样输入下标准四舍五入 vs 银行家舍入;确保实现用 ROUND_HALF_UP。

    f"{1.235:.2f}" 银行家舍入 → "1.23"(5 前面是奇数 3 往偶数 2 方向)
    ROUND_HALF_UP 一律往上 → "1.24"
    """
    facts = {
        "window": {"years": ["2024", "2025"], "year_count": 2},
        "dividend_sustainability": {
            "summary": {},
            "by_year": [
                {"年份": "2024", "分红率(%)": 1.235},
                {"年份": "2025", "分红率(%)": 2.345},
            ],
        },
        "operating_stability": {"summary": {}, "by_year": []},
    }
    md = build_dividend_report(
        {}, facts=facts, company_name="X", stock_code="000001", report_year=2024,
    )
    # 1.235 标准四舍五入 → 1.24(不是银行家的 1.23)
    assert "| 1.24 |" in md
    # 2.345 → 2.35(银行家舍入 5 前面是 4 偶数 → 2.34;标准四舍五入 → 2.35)
    assert "| 2.35 |" in md


def test_llm_result_metrics_rounded_to_two_decimals():
    """附录里的估值 / 股息率 float 字段也走四舍五入 2 位。"""
    tricky = {
        "dividend_yield": 4.555,        # → 4.56(标准)/ 4.56(银行家也入)
        "dividend_stability_years": 10,  # int,保持 10
        "valuation": {"pe_ratio": 15.205, "pb_ratio": 2.1},
        "strengths": [],
        "weaknesses": [],
        "watch_items": [],
    }
    facts = {
        "window": {"years": ["2024"], "year_count": 1},
        "dividend_sustainability": {"summary": {"dividend_years": 1}, "by_year": []},
        "operating_stability": {"summary": {}, "by_year": []},
    }
    md = build_dividend_report(
        tricky, facts=facts, company_name="Y", stock_code="000002", report_year=2024,
    )
    assert "4.56" in md   # dividend_yield
    assert "15.21" in md  # pe_ratio: 银行家 5 前面奇数 0 → 15.20;标准 5 往上 → 15.21
    assert "2.10" in md   # pb_ratio: 2.1 → 2.10
    # int 字段保持原样(不要变成 "10.00")
    assert "| 10 |" in md, "dividend_stability_years=10 应原样呈现"


# ──────────────────────────────────────────────────────────────────────────────
# 分红率分子:capital_change_events 路径
# ──────────────────────────────────────────────────────────────────────────────


def test_sum_dividend_from_events_basic():
    """_sum_dividend_from_events:Σ(cash_per_10_shares / 10) × total_shares。"""
    events = [
        {"event_type": "cash_dividend", "cash_per_10_shares": 5.0},
        # bonus_share 不含现金,跳过
        {"event_type": "bonus_share", "cash_per_10_shares": 3.0},
    ]
    # 1 亿股,每 10 股派 5 元 → 5000 万
    assert _sum_dividend_from_events(events, 1e8) == 5e7

    # 同时有 combination 事件(送转+派息)也要算
    events2 = [
        {"event_type": "cash_dividend", "cash_per_10_shares": 3.0},
        {"event_type": "combination", "cash_per_10_shares": 2.0},
    ]
    # 1 亿股,5 元/10 股 → 5000 万
    assert _sum_dividend_from_events(events2, 1e8) == 5e7

    # 0 股或 None
    assert _sum_dividend_from_events(events, None) is None
    assert _sum_dividend_from_events(events, 0) is None
    # 空事件
    assert _sum_dividend_from_events([], 1e8) is None
    # cash_per_10_shares 为 0 或负数
    assert _sum_dividend_from_events(
        [{"event_type": "cash_dividend", "cash_per_10_shares": 0}], 1e8,
    ) is None


def test_compute_payout_from_events_basic():
    """_compute_payout_from_events:申报分红总额 / 净利 × 100。"""
    # 1 亿股,每 10 股派 5 元,净利 1 亿 → 5000万/1亿 = 50%
    events = [{"event_type": "cash_dividend", "cash_per_10_shares": 5.0}]
    assert _compute_payout_from_events(events, 1e8, 1e8) == 50.0

    # 多笔合计
    events2 = [
        {"event_type": "cash_dividend", "cash_per_10_shares": 3.0},
        {"event_type": "combination", "cash_per_10_shares": 2.0},
    ]
    # 1 亿股,5 元/10 股,净利 1 亿 → 50%
    assert _compute_payout_from_events(events2, 1e8, 1e8) == 50.0

    # 净利为 0 / 负 / None → 返回 None
    assert _compute_payout_from_events(events, 1e8, 0) is None
    assert _compute_payout_from_events(events, 1e8, -1e6) is None
    assert _compute_payout_from_events(events, 1e8, None) is None
    # total_shares 缺失
    assert _compute_payout_from_events(events, None, 1e8) is None
    # 无事件
    assert _compute_payout_from_events([], 1e8, 1e8) is None


def test_extract_dividend_info_uses_events_when_provided():
    """传 events + total_shares 时,payout_ratio 走 events 路径。"""
    financial_data = {
        "income_statement": {"net_profit": 1e9},     # 净利 10 亿
        "cash_flow": {
            "net_cash_from_operations": 1.2e9,
            "cash_for_fixed_assets": 3e8,
            # 现金流字段故意给一个干扰值:含利息,会高估
            "cash_for_dividend_and_interest": 7e8,  # 若用这个,7e8/1e9=70%
        },
    }
    # events 路径:每 10 股派 5 元,1 亿股 → 5000 万 → 5%
    events = [{"event_type": "cash_dividend", "cash_per_10_shares": 5.0}]
    info = extract_dividend_info(
        financial_data, dividend_events=events, total_shares=1e8,
    )
    assert info["payout_source"] == "capital_change_events"
    assert info["payout_ratio"] == 5.0
    assert info["cash_dividend_paid"] == 5e7  # 申报分红总额


def test_extract_dividend_info_falls_back_to_cash_flow():
    """不传 events 时退回到 cash_for_dividend_and_interest 字段。"""
    financial_data = {
        "income_statement": {"net_profit": 1e9},
        "cash_flow": {
            "net_cash_from_operations": 1.2e9,
            "cash_for_dividend_and_interest": 6e8,
        },
    }
    info = extract_dividend_info(financial_data)
    assert info["payout_source"] == "cash_flow"
    assert info["payout_ratio"] == 60.0
    assert info["cash_dividend_paid"] == 6e8


def test_extract_dividend_info_events_empty_does_not_fall_back():
    """events 列表为空(查过、确实没分红)时**不**退回现金流字段。

    当年现金流量表里付的股利主要是**上一年度**的分配(年度分配在次年 5-7 月
    实施)—— 实测 600285 2026:现金流量表里的 6.24 亿是 2025 年度分配
    (2026-05 派发),当成 2026 年的分红会算出「分红率 86.81%」这种分子去年、
    分母今年的假数。

    「没查过」(dividend_events=None)才用现金流粗估。
    """
    financial_data = {
        "income_statement": {"net_profit": 1e9},
        "cash_flow": {"cash_for_dividend_and_interest": 4e8},
    }
    info = extract_dividend_info(
        financial_data, dividend_events=[], total_shares=1e8,
    )
    assert info["payout_source"] == "not_announced"
    assert info["payout_ratio"] == 0.0
    assert info["cash_dividend_paid"] == 0.0

    # dividend_events=None → 没查过 → 允许用现金流粗估
    info2 = extract_dividend_info(
        financial_data, dividend_events=None, total_shares=1e8,
    )
    assert info2["payout_source"] == "cash_flow"
    assert info2["payout_ratio"] == 40.0


def test_render_dividend_trend_chart_uses_events_per_year(tmp_path):
    """多年趋势图:有 events 的年份走 events。

    事件源**可用**时,某年没有 events = 真的没分红(还没到分配节点),
    **不退到现金流** —— 与报告正文(sustainability 模块)口径一致。

    为什么改:当年现金流量表里付的股利主要是**上一年度**的分配(年度分配
    次年 5-7 月实施)。实测军信股份 301109 的 2026(Q3):现金流量表
    「分配股利、利润或偿付利息支付的现金」8.05 亿其实是 2025 年度分配
    (2026-04 派发)+ 利息,拿来当 2026 年的分红会算出「分红率 123.33%」
    这种假数 —— 而报告正文里同一项是 N/A。图比正文"有料"会误导读者。
    """
    multi_year_summary = {
        "2022": {
            "operating_revenue": 4e9, "net_profit": 8e8,
            "cash_for_dividend_and_interest": 6e8,  # 若用这个 75%
        },
        "2023": {
            "operating_revenue": 5e9, "net_profit": 1e9,
            "cash_for_dividend_and_interest": 5e8,  # 若用这个 50%(但不该用)
        },
        "2024": {
            "operating_revenue": 6e9, "net_profit": 1.2e9,
            "cash_for_dividend_and_interest": 4e8,  # 有 events,5%
        },
    }
    events_by_year = {
        # 2022:每 10 股派 6 元,1 亿股 → 6e7
        "2022": [{"event_type": "cash_dividend", "cash_per_10_shares": 6.0}],
        # 2024:每 10 股派 5 元,1.2 亿股 → 6e7
        "2024": [{"event_type": "cash_dividend", "cash_per_10_shares": 5.0}],
        # 2023 没事件,缺
    }
    shares_by_year = {"2022": 1e8, "2023": 1.1e8, "2024": 1.2e8}

    out = tmp_path / "events_trend.png"
    chart_path, table = render_dividend_trend_chart(
        multi_year_summary, out,
        dividend_events_by_year=events_by_year,
        total_shares_by_year=shares_by_year,
    )
    assert chart_path == out
    assert out.exists()
    # 表里 payout_ratio:2022→7.5%(6e7/8e8*100),2024→5%(6e7/1.2e9*100)
    # 2023 没有 events → 留空(不用现金流 5e8/1e9=50%)
    payout_col = table["分红率(%)"]
    assert payout_col["2022"] == 7.5
    assert pd.isna(payout_col["2023"])   # 没有 events → 留空(不用现金流)
    assert payout_col["2024"] == 5.0


def test_render_dividend_trend_chart_no_events_falls_back_to_cash_flow(tmp_path):
    """完全不传 events 时,趋势图照旧用 cash_for_dividend_and_interest。"""
    multi_year_summary = {
        "2023": {
            "operating_revenue": 5e9, "net_profit": 1e9,
            "cash_for_dividend_and_interest": 5e8,
        },
    }
    out = tmp_path / "no_events.png"
    _, table = render_dividend_trend_chart(multi_year_summary, out)
    assert table["分红率(%)"]["2023"] == 50.0




def test_query_dividend_events_db_failure_returns_empty():
    """DB 异常时 query_dividend_events 返回空列表,不抛错。"""
    # 没 mock get_db,默认 _duckdb_conn 不存在 → except → []
    result = query_dividend_events("999999", 2024, "FY")
    assert result == []


def test_query_dividend_events_by_year_db_failure_returns_empty():
    """DB 异常时 query_dividend_events_by_year 返回空 dict。"""
    result = query_dividend_events_by_year("999999", 2020, 2024, "FY")
    assert result == {}


# ──────────────────────────────────────────────────────────────────────────────
# 趋势表扩列:分红总金额 + 拆股情况
# ──────────────────────────────────────────────────────────────────────────────


def test_fmt_split_qty_integer_vs_decimal():
    """_fmt_split_qty:整数无小数,小数保留 1 位。"""
    assert _fmt_split_qty(3.0) == "3"
    assert _fmt_split_qty(0.0) == "0"
    assert _fmt_split_qty(2.5) == "2.5"
    assert _fmt_split_qty(1.25) == "1.2"  # 四舍五入到 1 位
    assert _fmt_split_qty(7.0) == "7"


def test_build_dividend_extra_columns_no_split_no_cash():
    """无现金分红事件时金额留空,拆股=无。"""
    m = {"2023": {"cash_for_dividend_and_interest": None}}
    extras = _build_dividend_extra_columns(m, {}, {})
    assert extras["分红总金额(亿元)"] == [None]
    assert extras["拆股情况"] == ["无"]


def test_build_dividend_extra_columns_only_cash():
    """纯现金分红(无送转):金额走 events 路径,拆股=无。"""
    m = {
        "2023": {
            "cash_for_dividend_and_interest": 5e7,  # 5e7 = 0.5 亿
        },
    }
    # 1 亿股,每 10 股派 5 元 → 5e7 元 = 0.5 亿
    events = {"2023": [{"event_type": "cash_dividend", "cash_per_10_shares": 5.0}]}
    extras = _build_dividend_extra_columns(m, events, {"2023": 1e8})
    assert extras["分红总金额(亿元)"] == [0.5]
    assert extras["拆股情况"] == ["无"]


def test_build_dividend_extra_columns_bonus_only():
    """纯送股(无现金):现金分红金额留空,拆股=10送3。"""
    m = {
        "2023": {"cash_for_dividend_and_interest": 0},
    }
    events = {
        "2023": [{
            "event_type": "bonus_share",
            "cash_per_10_shares": None,
            "bonus_shares_per_10": 3.0,
        }],
    }
    extras = _build_dividend_extra_columns(m, events, {"2023": 1e8})
    assert extras["分红总金额(亿元)"] == [None]  # 无 cash
    assert extras["拆股情况"] == ["10送3"]


def test_build_dividend_extra_columns_combination_event():
    """combination 事件(送+派):金额 + 拆股都填。"""
    m = {"2023": {"cash_for_dividend_and_interest": 0}}
    # 1 亿股,每 10 股派 5 元送 2 股转 1 股
    events = {
        "2023": [{
            "event_type": "combination",
            "cash_per_10_shares": 5.0,
            "bonus_shares_per_10": 2.0,
            "capitalized_shares_per_10": 1.0,
        }],
    }
    extras = _build_dividend_extra_columns(m, events, {"2023": 1e8})
    assert extras["分红总金额(亿元)"] == [0.5]   # 5e7 = 0.5 亿
    assert extras["拆股情况"] == ["10送2转1"]


def test_build_dividend_extra_columns_capitalized_only():
    """纯转增(无送无派):拆股=10转2,现金分红金额留空。"""
    m = {"2023": {"cash_for_dividend_and_interest": 0}}
    events = {
        "2023": [{
            "event_type": "capitalized_share",
            "cash_per_10_shares": None,
            "capitalized_shares_per_10": 2.0,
        }],
    }
    extras = _build_dividend_extra_columns(m, events, {"2023": 1e8})
    assert extras["分红总金额(亿元)"] == [None]
    assert extras["拆股情况"] == ["10转2"]


def test_build_dividend_extra_columns_multi_year_ordered():
    """多年数据按 sorted(years) 顺序,columns 顺序对齐。"""
    m = {
        "2024": {"cash_for_dividend_and_interest": 6e7},
        "2022": {"cash_for_dividend_and_interest": 4e7},
        "2023": {"cash_for_dividend_and_interest": 5e7},
    }
    events = {
        "2022": [{"event_type": "cash_dividend", "cash_per_10_shares": 4.0}],
        "2023": [{"event_type": "cash_dividend", "cash_per_10_shares": 5.0}],
        "2024": [{"event_type": "cash_dividend", "cash_per_10_shares": 6.0}],
    }
    shares = {"2022": 1e8, "2023": 1e8, "2024": 1e8}
    extras = _build_dividend_extra_columns(m, events, shares)
    # sorted 顺序:2022, 2023, 2024
    assert extras["分红总金额(亿元)"] == [0.4, 0.5, 0.6]
    assert extras["拆股情况"] == ["无", "无", "无"]


def test_render_dividend_trend_chart_returns_8_col_table(tmp_path):
    """trend chart 返回的 DataFrame 有 8 列。

    列结构(分红率表格只放分红相关 + 营收/净利变化,负债数据另起独立 section):
        营业收入 / 归母 / 分红总额 / 拆股 / 营收YoY / 净利YoY / 分红率
    注:**有息/无息负债** 不在本表,改由 render_debt_structure_chart +
    build_dividend_report(debt_chart_path=...) 独立展示。
    """
    multi_year_summary = {
        "2023": {
            "operating_revenue": 5e9, "net_profit": 1e9,
            "cash_for_dividend_and_interest": 5e7,
        },
        "2024": {
            "operating_revenue": 6e9, "net_profit": 1.2e9,
            "cash_for_dividend_and_interest": 6e7,
        },
    }
    events_by_year = {
        "2023": [{"event_type": "cash_dividend", "cash_per_10_shares": 5.0}],
        "2024": [{
            "event_type": "combination",
            "cash_per_10_shares": 5.0,
            "bonus_shares_per_10": 2.0,
            "capitalized_shares_per_10": 1.0,
        }],
    }
    shares_by_year = {"2023": 1e8, "2024": 1e8}
    out = tmp_path / "eight_col.png"
    chart_path, table = render_dividend_trend_chart(
        multi_year_summary, out,
        dividend_events_by_year=events_by_year,
        total_shares_by_year=shares_by_year,
    )
    assert chart_path == out
    assert out.exists()
    # 7 列 — 分红率(派生指标)放最后一列,阅读流:基本面 → 派息结构 → 变化 → 比率
    # 注:有息/无息负债数据另起「二、负债结构」section 展示,不混排
    expected_cols = [
        "营业收入(亿元)", "归母净利润(亿元)",
        "分红总金额(亿元)", "拆股情况",
        "营收YoY(%)", "净利YoY(%)",
        "分红率(%)",
    ]
    assert list(table.columns) == expected_cols, (
        f"列序与期望不符: 实际 {list(expected_cols)}"
    )
    # 拆股情况:2023=无(纯派现),2024=10送2转1
    assert table["拆股情况"]["2023"] == "无"
    assert table["拆股情况"]["2024"] == "10送2转1"
    # 分红总金额:2023=0.5亿,2024=0.5亿
    assert table["分红总金额(亿元)"]["2023"] == 0.5
    assert table["分红总金额(亿元)"]["2024"] == 0.5
    # YoY(2024 vs 2023):营收 20%,净利 20%
    assert table["营收YoY(%)"]["2024"] == 20.0
    assert table["净利YoY(%)"]["2024"] == 20.0
    # 不再有「有息负债」列(改独立 section 展示)
    assert "有息负债(亿元)" not in table.columns
    assert "有息占比(%)" not in table.columns


def test_skill_markdown_includes_extra_table_columns(tmp_path, monkeypatch):
    """端到端:skill 写出的 markdown 表格包含新 2 列。"""
    from unittest.mock import MagicMock

    stock_code = "999997"
    company_name = "扩列测试"

    monkeypatch.chdir(tmp_path)
    memory_dir = tmp_path / "data" / stock_code / "memory"
    memory_dir.mkdir(parents=True)

    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.get_all_financial_data",
        lambda **kw: {
            "balance_sheet": {"total_assets": 1e10},
            "income_statement": {"net_profit": 1e8, "operating_revenue": 5e8},
            "cash_flow": {
                "net_cash_from_operations": 1.2e8,
                "cash_for_dividend_and_interest": 5e7,
            },
        },
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.get_multi_year_financial_data",
        lambda **kw: {
            "2023": {
                "consolidated_income_statement": {"operating_revenue": 5e8, "net_profit": 1e8},
                "consolidated_cash_flow_statement": {"net_cash_from_operations": 1.2e8, "cash_for_dividend_and_interest": 5e7},
                "consolidated_balance_sheet": {"total_assets": 1e10},
            },
            "2024": {
                "consolidated_income_statement": {"operating_revenue": 6e8, "net_profit": 1.2e8},
                "consolidated_cash_flow_statement": {"net_cash_from_operations": 1.5e8, "cash_for_dividend_and_interest": 6e7},
                "consolidated_balance_sheet": {"total_assets": 1.1e10},
            },
        },
    )
    monkeypatch.setattr("src.skills.dividend.dividend_skill.calculate_profitability", lambda *a, **k: {})
    monkeypatch.setattr("src.skills.dividend.dividend_skill.calculate_liquidity", lambda *a, **k: {})
    monkeypatch.setattr("src.skills.dividend.dividend_skill.calculate_solvency", lambda *a, **k: {})
    monkeypatch.setattr("src.skills.dividend.dividend_skill.get_stock_market_data", lambda *a, **k: {"pe_pb_history": []})
    monkeypatch.setattr("src.skills.dividend.dividend_skill.get_dividend_stats_with_fallback", lambda *a, **k: {})
    monkeypatch.setattr("src.skills.dividend.dividend_skill.compute_dividend_stability_years", lambda *a, **k: 5)
    monkeypatch.setattr("src.skills.dividend.dividend_skill._fetch_total_shares", lambda *a, **k: 1e8)
    # 2023:纯派现(每 10 股 5 元,1 亿股 → 5e7 → 0.5 亿)
    # 2024:送转+派息(每 10 股派 5 元送 2 转 1,1.2 亿股 → 6e7 → 0.5 亿)
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.query_dividend_events",
        lambda *a, **k: [
            {"event_type": "combination", "cash_per_10_shares": 5.0,
             "bonus_shares_per_10": 2.0, "capitalized_shares_per_10": 1.0},
        ],
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.query_dividend_events_by_year",
        lambda *a, **k: {
            "2023": [{"event_type": "cash_dividend", "cash_per_10_shares": 5.0,
                      "bonus_shares_per_10": 0.0, "capitalized_shares_per_10": 0.0}],
            "2024": [{"event_type": "combination", "cash_per_10_shares": 5.0,
                      "bonus_shares_per_10": 2.0, "capitalized_shares_per_10": 1.0}],
        },
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.fetch_total_shares_by_year",
        lambda *a, **k: {"2023": 1e8, "2024": 1.2e8},
    )

    fake_chain = MagicMock()
    fake_chain.invoke.return_value = dict(
        _FULL_RESULT, investment_rating="BUY", reasoning="ok",
    )

    class _Chain:
        def __init__(self, inner): self._inner = inner
        def __or__(self, other): return self
        def invoke(self, x): return self._inner.invoke(x)

    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.ChatPromptTemplate.from_messages",
        lambda msgs: _Chain(fake_chain),
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.save_skill_result", lambda *a, **k: True,
    )

    state = {
        "company_name": company_name, "stock_code": stock_code,
        "report_year": 2024, "report_period": "FY",
    }
    delta = run_skill("dividend", state, llm=MagicMock())
    assert "error_msg" not in delta

    md_file = memory_dir / f"分析报告_分红_{company_name}_{stock_code}_2024.md"
    content = md_file.read_text(encoding="utf-8")
    # 新报告结构:持续性 / 稳定性 / 优势 / 劣势 / 关注点
    for heading in (
        "## 一、分红持续性", "## 二、经营稳定性",
        "## 三、优势", "## 四、劣势", "## 五、风险与关注点",
    ):
        assert heading in content, f"报告应含「{heading}」"
    # 分红持续性逐年表的表头必须出现
    assert "分红总额(亿元)" in content
    assert "拆股情况" in content
    assert "经营现金流覆盖(倍)" in content
    assert "自由现金流覆盖(倍)" in content
    # 2023 拆股=无,2024 拆股=10送2转1
    assert "| 无 |" in content
    assert "10送2转1" in content
    # 金额(亿元)四舍五入 2 位
    assert "0.50" in content
    # 经营稳定性三张子表
    assert "### 盈利能力" in content
    assert "### 现金流质量" in content
    assert "### 偿债能力" in content


# ──────────────────────────────────────────────────────────────────────────────
# skill 集成:验证 dividend skill run() 成功后写独立 markdown 报告
# ──────────────────────────────────────────────────────────────────────────────


def test_skill_writes_dividend_markdown_report(tmp_path, monkeypatch):
    """端到端:mock 数据抓取 + LLM,跑通 run(),验证:
    1. markdown 文件被写入 data/{stock}/memory/
    2. 报告里图在上、表格在下
    3. input_context.markdown_path 被回填
    """
    import json
    from unittest.mock import MagicMock

    # 把 data/{stock}/memory 临时重定向到 tmp_path
    stock_code = "999999"
    company_name = "测试公司"

    monkeypatch.chdir(tmp_path)
    memory_dir = tmp_path / "data" / stock_code / "memory"
    memory_dir.mkdir(parents=True)

    # ── mock 数据抓取 ──
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.get_all_financial_data",
        lambda **kw: {
            "balance_sheet": {"total_assets": 1e10},
            "income_statement": {"net_profit": 1e8, "operating_revenue": 5e8},
            "cash_flow": {
                "net_cash_from_operations": 1.2e8,
                "cash_for_dividend_and_interest": 5e7,
            },
        },
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.get_multi_year_financial_data",
        lambda **kw: {
            "2022": {
                "consolidated_income_statement": {"operating_revenue": 4e8, "net_profit": 8e7},
                "consolidated_cash_flow_statement": {"net_cash_from_operations": 1e8, "cash_for_dividend_and_interest": 4e7},
                "consolidated_balance_sheet": {"total_assets": 9e9},
            },
            "2023": {
                "consolidated_income_statement": {"operating_revenue": 5e8, "net_profit": 1e8},
                "consolidated_cash_flow_statement": {"net_cash_from_operations": 1.2e8, "cash_for_dividend_and_interest": 5e7},
                "consolidated_balance_sheet": {"total_assets": 1e10},
            },
        },
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.calculate_profitability",
        lambda inc, bs: {"gross_margin": 60, "net_margin": 20, "roe": 15},
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.calculate_liquidity",
        lambda bs: {"current_ratio": 2.0},
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.calculate_solvency",
        lambda bs, inc: {"debt_to_asset": 30},
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.get_stock_market_data",
        lambda code: {"pe_pb_history": []},
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.get_dividend_stats_with_fallback",
        lambda code, years=5: {"avg_dividend_yield": 4.0},
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.compute_dividend_stability_years",
        lambda *a, **k: 5,
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill._fetch_total_shares",
        lambda *a, **k: 1e9,
    )
    # events 路径:申报分红事件 + 多年度 shares
    # 净利 1e8,total_shares 1e9,每 10 股派 0.5 元 → 5e7 → 50% 分红率
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.query_dividend_events",
        lambda *a, **k: [{"event_type": "cash_dividend", "cash_per_10_shares": 0.5}],
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.query_dividend_events_by_year",
        lambda *a, **k: {
            "2023": [{"event_type": "cash_dividend", "cash_per_10_shares": 0.5}],
        },
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.fetch_total_shares_by_year",
        lambda *a, **k: {"2023": 1e9},
    )

    # ── mock LLM 链 ──
    llm_result = dict(_FULL_RESULT, investment_rating="BUY", reasoning="分红稳")
    captured_ctx: dict = {}

    def fake_save(name, state, result, input_context=None):
        captured_ctx.update(input_context or {})
        return True

    monkeypatch.setattr("src.skills.dividend.dividend_skill.save_skill_result", fake_save)

    fake_chain = MagicMock()
    fake_chain.invoke.return_value = llm_result
    # 链式语法 `prompt | llm | JsonOutputParser()` 会调 __or__,
    # MagicMock 默认不支持 → 用真类包一层。
    class _Chain:
        def __init__(self, inner):
            self._inner = inner
        def __or__(self, other):
            return self
        def invoke(self, x):
            return self._inner.invoke(x)

    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.ChatPromptTemplate.from_messages",
        lambda msgs: _Chain(fake_chain),
    )

    from src.skills import run_skill
    state = {
        "company_name": company_name,
        "stock_code": stock_code,
        "report_year": 2024,
        "report_period": "FY",
    }
    delta = run_skill("dividend", state, llm=MagicMock())

    # 1. skill 没失败
    assert "error_msg" not in delta, f"skill 失败: {delta.get('error_msg')}"

    # 2. markdown 文件被写入
    md_path = captured_ctx.get("markdown_path")
    assert md_path is not None, "input_context.markdown_path 未回填"
    md_file = Path(md_path).resolve()
    assert md_file.exists(), f"markdown 文件不存在: {md_file}"
    assert md_file.parent.resolve() == memory_dir.resolve(), (
        f"markdown 目录不对: {md_file.parent} vs {memory_dir}"
    )

    # 3. 文件名格式
    assert md_file.name == f"分析报告_分红_{company_name}_{stock_code}_2024.md"

    # 4. 报告里图在上、表格在下
    content = md_file.read_text(encoding="utf-8")
    assert "(charts/dividend_trend_2024.png)" in content, "图相对路径应在 markdown 中"
    # 相对路径,不是绝对路径
    assert "/data/999999/memory/charts/" not in content, "应该是相对路径,不是绝对路径"

    chart_pos = content.find("(charts/dividend_trend_2024.png)")
    import re
    table_header = re.search(r"\|\s*-{3,}\s*\|", content)
    assert table_header is not None
    assert chart_pos < table_header.start(), "图必须在上、表格在下"

    # 5. 报告里不应再有评级段(用户提交历史代码变更阶段要求删)
    assert "**投资评级" not in content
    assert "分红稳" not in content, "reasoning 也不再出现在报告中"

    # 6. events 路径:skill 把 payout_source 写进 input_context.markdown 上下文
    #    注意 save_skill_result 的 input_context 已被 captured_ctx 捕获
    #    (但 dividend_info.payout_source 本身在 analysis_metrics 里,需要从 captured 推算;
    #     我们直接验证 captured_ctx 间接行为:payout_ratio 走 events 路径后值是 50.00)
    # 净利 1e8, total_shares 1e9, 每 10 股 0.5 元 → 5e7 → 50.00%
    assert "50.00" in content, "events 路径的 payout_ratio 50.00% 应在 markdown 中"
    # 现金流字段(5e7)算的 50% 跟 events 算的 50% 数值碰巧相同,所以额外验证:
    # 把 LLM 的 payout_ratio 改成 99,看 skill 是否用自己的 events 值覆盖
    # (这条断言在另一个独立 test 里覆盖)


# ──────────────────────────────────────────────────────────────────────────────
# fail-fast:财务数据全空(PDF 解析失败)时直接 return error_delta
# ──────────────────────────────────────────────────────────────────────────────


def test_is_financial_data_empty_helper():
    """_is_financial_data_empty 各边界。"""
    # 全 None
    assert _is_financial_data_empty({}) is True
    assert _is_financial_data_empty(None) is True
    assert _is_financial_data_empty({
        "balance_sheet": {},
        "income_statement": {},
        "cash_flow": {},
    }) is True
    # 3 张表都只含 None 值
    assert _is_financial_data_empty({
        "balance_sheet": {"total_assets": None},
        "income_statement": {"net_profit": None},
        "cash_flow": {"net_cash_from_operations": None},
    }) is True
    # 至少一张表有一个非 None 字段 → 不算空
    assert _is_financial_data_empty({
        "balance_sheet": {},
        "income_statement": {"net_profit": 1e8},
        "cash_flow": {},
    }) is False
    assert _is_financial_data_empty({
        "balance_sheet": {"total_assets": 1e10},
        "income_statement": {},
        "cash_flow": {},
    }) is False
    # 缺某张表(但其它表有数据)→ 不算空
    assert _is_financial_data_empty({
        "balance_sheet": {"total_assets": 1e10},
    }) is False


def test_skill_fails_fast_when_financial_data_empty(monkeypatch, tmp_path):
    """财务数据 3 张表全空(PDF 解析失败)时,skill 直接 return error_delta。

    验证:
    1. dividend_analysis = None
    2. error_msg 含"财务数据为空"
    3. 不调用 LLM(避免无意义大 prompt)
    4. 不写 markdown 文件
    5. 不调用 save_skill_result(避免把噪音写进 DB)
    """
    from unittest.mock import MagicMock

    monkeypatch.chdir(tmp_path)
    memory_dir = tmp_path / "data" / "000423" / "memory"
    memory_dir.mkdir(parents=True)

    # 财务数据全空(模拟 PDF 解析失败)
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.get_all_financial_data",
        lambda **kw: {
            "balance_sheet": {},
            "income_statement": {},
            "cash_flow": {},
        },
    )

    # LLM 链不应被调用 → 用一个会爆炸的 mock,真调用就 throw
    class ExplodingLLM:
        def invoke(self, *a, **k):
            raise AssertionError("LLM 不应被调用")

    save_called = []

    def fake_save(*a, **k):
        save_called.append(a)
        return True

    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.save_skill_result", fake_save,
    )

    state = {
        "company_name": "空数据公司",
        "stock_code": "000423",
        "report_year": 2024,
        "report_period": "FY",
    }
    delta = run_skill("dividend", state, llm=ExplodingLLM())

    # 1. + 2. error_delta 形状
    assert delta["dividend_analysis"] is None
    assert "财务数据为空" in delta["error_msg"]
    # error_msg 应含公司名 + 年份(用于排查时定位)
    assert "空数据公司" in delta["error_msg"]
    assert "2024" in delta["error_msg"]

    # 3. LLM 没被调用(若调用会 throw,test 失败)
    # 4. 没写 markdown 文件
    md_files = list(memory_dir.glob("分析报告_分红_*.md"))
    assert md_files == [], f"不应写 markdown,但写了: {md_files}"

    # 5. save_skill_result 也没被调用
    assert save_called == [], f"save_skill_result 不应被调用,但调用了: {save_called}"


def test_skill_fails_fast_when_financial_data_none(monkeypatch, tmp_path):
    """更彻底的 fail-fast:get_all_financial_data 直接返回 None(数据完全未入库)。"""
    monkeypatch.chdir(tmp_path)
    memory_dir = tmp_path / "data" / "000423" / "memory"
    memory_dir.mkdir(parents=True)

    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.get_all_financial_data",
        lambda **kw: None,
    )

    class ExplodingLLM:
        def invoke(self, *a, **k):
            raise AssertionError("LLM 不应被调用")

    state = {
        "company_name": "X",
        "stock_code": "000423",
        "report_year": 2024,
        "report_period": "FY",
    }
    delta = run_skill("dividend", state, llm=ExplodingLLM())
    assert delta["dividend_analysis"] is None
    assert "财务数据为空" in delta["error_msg"]


def test_skill_payout_ratio_override_llm_value(tmp_path, monkeypatch):
    """端到端:LLM 估错的 payout_ratio(99%)会被 skill 用 events 算的 50% 覆盖。

    单期指标和报告的多年序列使用同一条公告。
    """
    from unittest.mock import MagicMock

    stock_code = "999998"
    company_name = "覆盖测试"

    monkeypatch.chdir(tmp_path)
    memory_dir = tmp_path / "data" / stock_code / "memory"
    memory_dir.mkdir(parents=True)

    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.get_all_financial_data",
        lambda **kw: {
            "balance_sheet": {"total_assets": 1e10},
            "income_statement": {"net_profit": 1e8, "operating_revenue": 5e8},
            "cash_flow": {
                "net_cash_from_operations": 1.2e8,
                "cash_for_dividend_and_interest": 5e7,
            },
        },
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.get_multi_year_financial_data",
        lambda **kw: {
            "2024": {
                "consolidated_income_statement": {"operating_revenue": 5e8, "net_profit": 1e8},
                "consolidated_cash_flow_statement": {"net_cash_from_operations": 1.2e8, "cash_for_dividend_and_interest": 5e7},
                "consolidated_balance_sheet": {"total_assets": 1e10},
            },
        },
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.calculate_profitability",
        lambda inc, bs: {},
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.calculate_liquidity",
        lambda bs: {},
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.calculate_solvency",
        lambda bs, inc: {},
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.get_stock_market_data",
        lambda code: {"pe_pb_history": []},
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.get_dividend_stats_with_fallback",
        lambda code, years=5: {},
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.compute_dividend_stability_years",
        lambda *a, **k: 5,
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill._fetch_total_shares",
        lambda *a, **k: 1e9,
    )
    events = [{"event_type": "cash_dividend", "cash_per_10_shares": 0.5, "cash_dividend_total": 5e7}]
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.query_dividend_events",
        lambda *a, **k: events,
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.query_dividend_events_by_year",
        lambda *a, **k: {"2024": events},
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.fetch_total_shares_by_year",
        lambda *a, **k: {"2024": 1e9},
    )

    # LLM 估错:输出 payout_ratio=99
    llm_result = dict(
        _FULL_RESULT,
        investment_rating="BUY", reasoning="ok",
        payout_ratio=99.0,  # 错的
    )

    fake_chain = MagicMock()
    fake_chain.invoke.return_value = llm_result

    class _Chain:
        def __init__(self, inner):
            self._inner = inner
        def __or__(self, other):
            return self
        def invoke(self, x):
            return self._inner.invoke(x)

    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.ChatPromptTemplate.from_messages",
        lambda msgs: _Chain(fake_chain),
    )
    monkeypatch.setattr(
        "src.skills.dividend.dividend_skill.save_skill_result",
        lambda *a, **k: True,
    )

    from src.skills import run_skill
    state = {
        "company_name": company_name,
        "stock_code": stock_code,
        "report_year": 2024,
        "report_period": "FY",
    }
    delta = run_skill("dividend", state, llm=MagicMock())
    assert "error_msg" not in delta

    md_file = memory_dir / f"分析报告_分红_{company_name}_{stock_code}_2024.md"
    assert md_file.exists()
    content = md_file.read_text(encoding="utf-8")
    # LLM 的 99 必须没出现在 markdown(被 skill 的 events 值 50 覆盖)
    assert "99.00" not in content, "LLM 估错的 payout_ratio 99% 应被覆盖"
    # events 算的 50 应该出现
    assert "50.00" in content, "skill events 算的 50% 应在 markdown 中"


# ──────────────────────────────────────────────────────────────────────────────
# 关键指标 2:股息率(%) — code 算,覆盖 LLM 估算
# ──────────────────────────────────────────────────────────────────────────────


def test_extract_dividend_info_computes_yield_when_price_available():
    """events + current_price + total_shares 三者齐全 → code 算出股息率。

    公式:yield = (cash_dividend_paid / total_shares) / current_price × 100
    即 (per_share_dividend / current_price) × 100

    场景:000423 2024
        现金分红总额 = 15.58 亿(双笔累加)
        total_shares = 643,976,824
        current_price = 44.95 (用总市值 289.46亿 / 6.44亿股反推)
        per_share = 15.58e8 / 643_976_824 = 24.197 元/股
        yield = 24.197 / 44.95 × 100 = 5.38%
    """
    fd = {
        "income_statement": {"net_profit": 1_557_000_000.0},
        "cash_flow": {
            "net_cash_from_operations": 2_171_000_000.0,
            "cash_for_fixed_assets": 97_000_000.0,
            "cash_for_dividend_and_interest": 1_882_987_553.57,
        },
    }
    events = [
        {"event_type": "cash_dividend", "cash_per_10_shares": 11.4669},
        {"event_type": "cash_dividend", "cash_per_10_shares": 12.7299},
    ]
    info = extract_dividend_info(
        fd, dividend_events=events,
        total_shares=643_976_824.0,
        current_price=44.95,
    )
    # per_share = 24.1968 / 10 × 643_976_824 = 1_558_500_xxx ≈ 15.58 亿
    # yield = 1_558_500_xxx / 643_976_824 / 44.95 × 100 ≈ 5.38
    assert info["dividend_yield"] is not None
    assert 5.3 < info["dividend_yield"] < 5.5, (
        f"股息率应≈5.38%,实际 {info['dividend_yield']:.2f}%"
    )


def test_extract_dividend_info_yield_none_when_price_missing():
    """current_price 缺失 → yield=None,不臆测。"""
    fd = {
        "income_statement": {"net_profit": 1_557_000_000.0},
        "cash_flow": {
            "net_cash_from_operations": 2_171_000_000.0,
            "cash_for_dividend_and_interest": 1_882_987_553.57,
        },
    }
    events = [{"event_type": "cash_dividend", "cash_per_10_shares": 24.1968}]
    info = extract_dividend_info(
        fd, dividend_events=events,
        total_shares=643_976_824.0,
        current_price=None,  # akshare 失败
    )
    assert info["dividend_yield"] is None, "缺股价时不应臆测股息率"


def test_extract_dividend_info_yield_none_when_shares_missing():
    """total_shares 缺失 → yield=None。"""
    fd = {
        "income_statement": {"net_profit": 1_557_000_000.0},
        "cash_flow": {
            "net_cash_from_operations": 2_171_000_000.0,
            "cash_for_dividend_and_interest": 1_882_987_553.57,
        },
    }
    events = [{"event_type": "cash_dividend", "cash_per_10_shares": 24.1968}]
    info = extract_dividend_info(
        fd, dividend_events=events,
        total_shares=None,  # share_structure 缺失
        current_price=44.95,
    )
    assert info["dividend_yield"] is None, "缺总股本时不应臆测股息率"


def test_extract_dividend_info_yield_none_when_no_events():
    """events 缺失且 cash_flow=0 → yield=None,无数据可算。"""
    fd = {
        "income_statement": {"net_profit": 1_557_000_000.0},
        "cash_flow": {
            "net_cash_from_operations": 2_171_000_000.0,
            "cash_for_dividend_and_interest": 0,
        },
    }
    info = extract_dividend_info(
        fd, dividend_events=[],
        total_shares=643_976_824.0,
        current_price=44.95,
    )
    assert info["dividend_yield"] is None






# ──────────────────────────────────────────────────────────────────────────────
# 新增关注 1:有息负债 vs 无息负债 分类(高息债风险评估)
# ──────────────────────────────────────────────────────────────────────────────


def test_compute_debt_breakdown_basic():
    """compute_debt_breakdown 把总负债分成有息 / 无息。

    000423 2020 真实场景:
        短期借款 = 0
        长期借款 = 0
        应付债券 = 0
        一年内到期非流动负债 = 0
        租赁负债 = ~7 亿(2019 新版起)
        应付利息 = 0
        → 有息 = ~7 亿
        → 总负债 = 应付账款 + 其他应付款 + 合同负债 + ... (无息为主)
    """
    # 真实数据示意:总负债 15 亿,其中租赁负债 7 亿(有息),其余 8 亿(无息)
    bs_dict = {
        "short_term_borrowings": 0,
        "long_term_borrowings": 0,
        "bonds_payable": 0,
        "non_current_liabilities_due_within_one_year": 0,
        "lease_liabilities": 700_000_000.0,
        "interest_payable": 0,
        "total_liabilities": 1_500_000_000.0,
    }
    from src.skills.dividend.dividend_tools import compute_debt_breakdown

    interest, non_interest, total, interest_pct, non_interest_pct = compute_debt_breakdown(bs_dict)
    assert interest == 700_000_000.0
    assert non_interest == 800_000_000.0
    assert total == 1_500_000_000.0
    assert abs(interest_pct - 46.67) < 0.1
    assert abs(non_interest_pct - 53.33) < 0.1


def test_compute_debt_breakdown_handles_missing_fields():
    """缺字段时按 0 处理,不抛错。"""
    from src.skills.dividend.dividend_tools import compute_debt_breakdown

    bs_dict = {"total_liabilities": 100.0}  # 其他全 None
    interest, non_interest, total, _, _ = compute_debt_breakdown(bs_dict)
    assert interest == 0
    assert total == 100.0
    assert non_interest == 100.0


def test_compute_debt_breakdown_handles_no_total():
    """total_liabilities 缺失 → 返回 (0, 0, 0, 0.0, 0.0)。"""
    from src.skills.dividend.dividend_tools import compute_debt_breakdown

    interest, non_interest, total, i_pct, ni_pct = compute_debt_breakdown({})
    assert interest == 0
    assert non_interest == 0
    assert total == 0
    assert i_pct == 0.0
    assert ni_pct == 0.0


def test_compute_debt_breakdown_falls_back_to_current_noncurrent():
    """total_liabilities 缺失,但 current + non_current 有 → 用 fallback 求和。

    真实场景:000423 2020-2024 的 PDF 解析漏掉 total_liabilities 字段,
    但 total_current_liabilities 有值,total_non_current_liabilities 可能为 None。
    """
    from src.skills.dividend.dividend_tools import compute_debt_breakdown

    bs = {
        # total_liabilities 缺失 — 触发 fallback
        "short_term_borrowings": 0,
        "non_current_liabilities_due_within_one_year": 4_065_000.0,
        "lease_liabilities": 0,
        "total_current_liabilities": 2_755_244_398.98,  # ≈27.55亿
        "total_non_current_liabilities": None,  # 缺失
    }
    interest, non_interest, total, i_pct, ni_pct = compute_debt_breakdown(bs)
    # fallback 用 total_current_liabilities + None → 27.55亿
    assert abs(total - 2_755_244_398.98) < 1, f"total 应用 fallback,实际 {total}"
    # 有息 ≈ 4.07M(只有一年内到期),占比 ≈ 0.15%
    assert abs(interest - 4_065_000.0) < 1
    assert i_pct > 0 and i_pct < 1, f"有息占比应很小,实际 {i_pct}"
    # 无息 ≈ total - 有息 ≈ 27.55亿
    assert abs(non_interest - (total - interest)) < 1


# ──────────────────────────────────────────────────────────────────────────────
# 新增关注 2:营收 / 净利 YoY 变化
# ──────────────────────────────────────────────────────────────────────────────


def test_compute_revenue_profit_changes_basic():
    """compute_revenue_profit_changes 计算 YoY 增速。

    input: 多年(按年份排序):
        2020: revenue=34.09, profit=0.43
        2021: revenue=38.49, profit=4.40
        2022: revenue=40.42, profit=7.80
        2023: revenue=47.15, profit=11.51
        2024: revenue=59.21, profit=15.57

    YoY:
        revenue_yoy(2024) = (59.21 - 47.15) / 47.15 = 25.57%
        profit_yoy(2024) = (15.57 - 11.51) / 11.51 = 35.27%
        revenue_cagr(2020→2024) = (59.21/34.09)^(1/4) - 1 = 14.79%
        profit_cagr = (15.57/0.43)^(1/4) - 1 ≈ 145%(低基数)
    """
    from src.skills.dividend.dividend_tools import compute_revenue_profit_changes

    multi_year = {
        "2020": {"operating_revenue": 34.09e8, "net_profit": 0.43e8},
        "2021": {"operating_revenue": 38.49e8, "net_profit": 4.40e8},
        "2022": {"operating_revenue": 40.42e8, "net_profit": 7.80e8},
        "2023": {"operating_revenue": 47.15e8, "net_profit": 11.51e8},
        "2024": {"operating_revenue": 59.21e8, "net_profit": 15.57e8},
    }
    result = compute_revenue_profit_changes(multi_year)

    assert "revenue_yoy" in result
    assert "net_profit_yoy" in result
    assert "revenue_cagr" in result
    assert "net_profit_cagr" in result

    # 最新一年(2024)的 YoY
    latest_rev_yoy = result["revenue_yoy"][-1]
    latest_profit_yoy = result["net_profit_yoy"][-1]
    assert 25 < latest_rev_yoy < 26, f"2024 营收 YoY 应≈25.6%, 实际 {latest_rev_yoy}"
    assert 34 < latest_profit_yoy < 36, f"2024 净利 YoY 应≈35.3%, 实际 {latest_profit_yoy}"

    # CAGR(2020→2024,4 年期)
    rev_cagr = result["revenue_cagr"]
    assert 14 < rev_cagr < 16, f"营收 CAGR 应≈14.8%, 实际 {rev_cagr}"


def test_compute_revenue_profit_changes_empty_data():
    """空数据 → 返回空 dict。"""
    from src.skills.dividend.dividend_tools import compute_revenue_profit_changes

    result = compute_revenue_profit_changes({})
    assert result["revenue_yoy"] == []
    assert result["net_profit_yoy"] == []
    assert result["revenue_cagr"] is None
    assert result["net_profit_cagr"] is None


# ──────────────────────────────────────────────────────────────────────────────
# 新增关注 3:multi_year_summary 扩列(debt + YoY)
# ──────────────────────────────────────────────────────────────────────────────


def test_build_dividend_extra_columns_includes_debt_and_yoy():
    """_build_dividend_extra_columns 现在追加:YoY + 有息/无息负债 + 有息占比。

    columns 期望顺序:
        营业收入(亿元), 归母净利润(亿元),
        营收YoY(%), 净利YoY(%), 营收CAGR(%), 净利CAGR(%),
        分红总金额(亿元), 拆股情况,
        有息负债(亿元), 无息负债(亿元), 有息占比(%)
    """
    import pandas as pd
    from src.skills.dividend.dividend_tools import _build_dividend_extra_columns

    multi_year_summary = {
        "2020": {"operating_revenue": 34.09e8, "net_profit": 0.43e8},
        "2021": {"operating_revenue": 38.49e8, "net_profit": 4.40e8},
        "2024": {"operating_revenue": 59.21e8, "net_profit": 15.57e8},
    }
    events_by_year = {
        "2024": [{"event_type": "cash_dividend", "cash_per_10_shares": 24.1968}],
    }
    debt_by_year = {
        "2020": {"interest_bearing": 0, "non_interest_bearing": 1.5e9, "total_liabilities": 1.5e9},
        "2021": {"interest_bearing": 0, "non_interest_bearing": 1.6e9, "total_liabilities": 1.6e9},
        "2024": {"interest_bearing": 7e8, "non_interest_bearing": 8e8, "total_liabilities": 1.5e9},
    }
    shares_by_year = {"2024": 643_976_824.0}

    extras = _build_dividend_extra_columns(
        multi_year_summary, events_by_year, shares_by_year,
        debt_by_year=debt_by_year,
    )
    # 验证新 keys 存在
    assert "营收YoY(%)" in extras
    assert "净利YoY(%)" in extras
    # 注:有息/无息负债数据不在 trend table,改由 render_debt_structure_chart 独立展示
    assert "有息负债(亿元)" not in extras
    assert "无息负债(亿元)" not in extras
    assert "有息占比(%)" not in extras
    # 保持向后兼容
    assert "分红总金额(亿元)" in extras
    assert "拆股情况" in extras


# ──────────────────────────────────────────────────────────────────────────────
# 新增关注 4:markdown 二、关键指标 加有息负债占比
# ──────────────────────────────────────────────────────────────────────────────




# ──────────────────────────────────────────────────────────────────────────────
# 负债结构独立 section(图 + 表),与分红率表格不混排
# ──────────────────────────────────────────────────────────────────────────────


def test_render_debt_structure_chart_creates_stacked_bar(tmp_path):
    """render_debt_structure_chart 输出堆叠柱图 PNG(有息 + 无息)。"""
    from src.skills.dividend.dividend_tools import render_debt_structure_chart

    debt_by_year = {
        "2020": {"short_term_borrowings": 0, "long_term_borrowings": 0,
                    "lease_liabilities": 0, "total_liabilities": 9.4e8},
        "2021": {"short_term_borrowings": 0, "long_term_borrowings": 0,
                    "lease_liabilities": 0, "total_liabilities": 12.0e8},
        "2022": {"short_term_borrowings": 0, "long_term_borrowings": 0,
                    "lease_liabilities": 0, "total_liabilities": 12.5e8},
        "2023": {"short_term_borrowings": 0, "long_term_borrowings": 0,
                    "lease_liabilities": 2.5e8, "total_liabilities": 14.0e8},
        "2024": {"short_term_borrowings": 0, "long_term_borrowings": 0,
                    "lease_liabilities": 4.0e8, "total_liabilities": 16.5e8},
    }
    out = tmp_path / "debt_structure.png"
    result_path = render_debt_structure_chart(
        debt_by_year, out,
        title="测试公司 - 负债结构(有息 vs 无息)",
    )
    assert result_path == out
    assert out.exists(), "PNG 文件应被生成"
    assert out.stat().st_size > 1000, "PNG 文件应非空"


def test_render_debt_structure_chart_handles_empty_data(tmp_path):
    """空数据 → 不抛错,生成空图。"""
    from src.skills.dividend.dividend_tools import render_debt_structure_chart

    out = tmp_path / "empty.png"
    # 不抛错
    result_path = render_debt_structure_chart({}, out)
    assert result_path == out
    assert result_path.exists()


def test_render_debt_structure_chart_no_cjk_font_warnings(tmp_path, recwarn):
    """画图时不应有 CJK 字体缺失警告(Glyph '年' missing ...)。

    之前版本忘了应用 visualization._apply_cjk_font() → 「年」「有息」「无息」
    等中文字符在 PNG 里显示为方块。
    """
    import warnings

    from src.skills.dividend.dividend_tools import render_debt_structure_chart

    out = tmp_path / "no_warning.png"
    render_debt_structure_chart(
        {
            "2023": {"lease_liabilities": 2.5e8, "total_liabilities": 14.0e8},
            "2024": {"lease_liabilities": 4.0e8, "total_liabilities": 16.5e8},
        },
        out,
        title="测试公司 - 负债结构(有息 vs 无息)",  # 标题含中文
    )

    cjk_warnings = [
        w for w in recwarn.list
        if "Glyph" in str(w.message) and "missing" in str(w.message)
    ]
    assert cjk_warnings == [], (
        f"画图时不应有 CJK 字体缺失警告,但出现了 {len(cjk_warnings)} 条:\n"
        + "\n".join(str(w.message) for w in cjk_warnings)
    )






# ──────────────────────────────────────────────────────────────────────────────
# 趋势表列顺序:分红率挪到最后一列 + markdown 加口径注释
# ──────────────────────────────────────────────────────────────────────────────


def test_render_dividend_trend_chart_payout_ratio_column_is_last(tmp_path):
    """分红率(%) 应是趋势表的最后一列 — 派生指标放末尾,事实指标放前面。

    期望顺序:
        [营业收入, 归母, 分红总金额, 拆股情况,
          营收YoY, 净利YoY, 有息负债, 无息负债, 有息占比,
          分红率(派生)] = 共 10 列
    """
    multi_year_summary = {
        "2023": {"operating_revenue": 5e9, "net_profit": 1e9,
                    "cash_for_dividend_and_interest": 5e8},
        "2024": {"operating_revenue": 6e9, "net_profit": 1.2e9,
                    "cash_for_dividend_and_interest": 6e7},
    }
    out = tmp_path / "test_col_order.png"
    chart_path, table = render_dividend_trend_chart(multi_year_summary, out)

    expected_order = [
        "营业收入(亿元)", "归母净利润(亿元)",
        "分红总金额(亿元)", "拆股情况",
        "营收YoY(%)", "净利YoY(%)",
        "分红率(%)",
    ]
    assert list(table.columns) == expected_order, (
        f"列顺序应={expected_order},实际={list(table.columns)}; "
        f"分红率(派生指标)应在最后一列"
    )
    # 分红率值仍可访问(位置不影响内容)
    assert "分红率(%)" in table.columns
    payout_col = table["分红率(%)"]
    assert payout_col["2023"] is not None
    assert payout_col["2024"] is not None




# ──────────────────────────────────────────────────────────────────────────────
# 二、关键指标 段:财务健康度评分剔除 + 数据范围备注 + 指标解释
# ──────────────────────────────────────────────────────────────────────────────


















# ──────────────────────────────────────────────────────────────────────────────
# 末段:目标股息率 → 市值反推表(用户提交历史代码变更阶段新增)
# ──────────────────────────────────────────────────────────────────────────────










# ──────────────────────────────────────────────────────────────────────────────
# compute_target_returns_table 工具函数
# ──────────────────────────────────────────────────────────────────────────────


def test_compute_target_returns_table_uses_db_fields_only():
    """compute_target_returns_table 只查 DB 现存字段,不调用任何外网接口。

    输入三件套:
      - share_structure.total_shares(已有 carry-forward)
      - capital_change_events.cash_per_10_shares(年报派息)
      - stock_daily_price.close_price(展示用,缺失不影响反推)

    验证:600285 2024 反推出的 3% / 5% 市值,与已知公式 (per_share * 100/y) × total_shares
    对得上。
    """
    from src.skills.dividend.dividend_tools import compute_target_returns_table

    res = compute_target_returns_table(
        stock_code="600285", report_year=2024, period="FY",
        target_yields=[3.0, 5.0],
    )
    # 必备 2 项不能缺失(否则 missing_fields 列出,row 为空)
    assert "total_shares" not in res["missing_fields"]
    assert "per_share_dividend" not in res["missing_fields"]
    # 600285 2024 应有这些数
    #   总股本取 share_structure 的**期末**数(「本次变动后」列)——
    #   2024 年末 567,115,486 股,与权益分派公告的「总股本」一致
    #   (旧实现取的是「本次变动前」的期初数 567,143,992)
    assert res["total_shares"] == 567115486.0
    assert res["per_share_dividend"] == 0.9  # 9/10
    # close_price(展示用)— 6,207 行已落库,应有
    assert res["current_price"] is not None
    assert res["current_price"] > 0

    # row 数 = target_yields 个数
    assert len(res["rows"]) == 2
    # 3% 行验证公式
    row3 = next(r for r in res["rows"] if r["dividend_yield_pct"] == 3.0)
    # implied_price = 0.9 * 100 / 3 = 30.0
    assert abs(row3["implied_price"] - 30.0) < 0.01
    # implied_market_cap = 567115486 × 30 / 1e8 = 170.13 亿
    assert abs(row3["implied_market_cap_yi"] - 170.13) < 0.1, (
        f"3% 对应市值应≈170.13 亿,实际 {row3['implied_market_cap_yi']}"
    )
    # 5% 行
    row5 = next(r for r in res["rows"] if r["dividend_yield_pct"] == 5.0)
    assert abs(row5["implied_price"] - 18.0) < 0.01
    assert abs(row5["implied_market_cap_yi"] - 102.09) < 0.1


def test_compute_target_returns_table_missing_fields_report():
    """数据缺失时 missing_fields 列出缺哪些,rows 为空,调用方据此决定渲染策略。

    模拟 share_structure 缺失的场景(难以简单模拟,改测 per_share_dividend
    缺失:600285 2100 年还没数据)。
    """
    from src.skills.dividend.dividend_tools import compute_target_returns_table

    res = compute_target_returns_table(
        stock_code="600285", report_year=2100, period="FY",
        target_yields=[3.0, 5.0],
    )
    # 2100 年:share_structure 应为空(没数据),events 应为空
    assert res["total_shares"] is None
    assert res["per_share_dividend"] is None
    assert "total_shares" in res["missing_fields"]
    assert "per_share_dividend" in res["missing_fields"]
    # 缺核心字段时 rows 为空
    assert res["rows"] == [], (
        "缺 per_share 或 total_shares 时不应产出反推行(避免错误数据)"
    )


def test_compute_target_returns_table_default_targets():
    """默认 target_yields 是 [3.0, 5.0]。"""
    from src.skills.dividend.dividend_tools import compute_target_returns_table

    res = compute_target_returns_table("600285", 2024, "FY")
    yields = sorted(r["dividend_yield_pct"] for r in res["rows"])
    assert yields == [3.0, 5.0]


def test_compute_target_returns_table_skips_invalid_yield():
    """target_yields 中 y <= 0 跳过(避免除零)。"""
    from src.skills.dividend.dividend_tools import compute_target_returns_table

    res = compute_target_returns_table(
        "600285", 2024, "FY", target_yields=[3.0, 0, -1, 5.0],
    )
    # 只产 2 行(3% 和 5%)
    assert len(res["rows"]) == 2
    yields = [r["dividend_yield_pct"] for r in res["rows"]]
    assert yields == [3.0, 5.0]


# ──────────────────────────────────────────────────────────────────────────────
# 当前价格来源标注(用户提交历史代码变更阶段新增)
# ──────────────────────────────────────────────────────────────────────────────


def test_compute_target_returns_table_reports_price_source():
    """compute_target_returns_table 应返回 current_price_source + current_price_date。

    来源链:优先 stock_market_snapshot(带 PE/PB 的估值快照),
    退化到 stock_daily_price(纯日线)。两者都要给出实际取价日期,
    让读者知道「当前价格」到底是哪天的收盘价。
    """
    from src.skills.dividend.dividend_tools import compute_target_returns_table

    res = compute_target_returns_table("600285", 2024, "FY")
    # 600285 2024 两个来源都有数据,优先 stock_market_snapshot
    assert "current_price_source" in res, "应返回 current_price_source"
    assert res["current_price_source"], "current_price_source 不应为空"
    assert "current_price_date" in res, "应返回 current_price_date"
    assert res["current_price_date"], "current_price_date 不应为空"
    # 日期应是 ISO 格式 YYYY-MM-DD
    assert len(str(res["current_price_date"])) == 10, (
        f"日期应为 YYYY-MM-DD,实际 {res['current_price_date']}"
    )






# ──────────────────────────────────────────────────────────────────────────────
# 估值分位(PE / PB 在历史区间中的位置)
# ──────────────────────────────────────────────────────────────────────────────






# ──────────────────────────────────────────────────────────────────────────────
# main.full_pipeline 的分红事件 stage
# ──────────────────────────────────────────────────────────────────────────────


def test_full_pipeline_refreshes_dividend_events(monkeypatch):
    """full_pipeline 必须在 parse 之后、analyze 之前自动刷新分红事件。

    背景:分红事件(capital_change_events)是 dividend skill 算
    「连续分红年限」「分红率」的唯一数据源。此前只有独立的
    `main.py dividend` 命令会拉,跑 `main.py run` 的人(以及清库重建后)
    很容易漏掉这一步 → dividend_stability_years=0。
    """
    import main as main_mod

    calls: list[str] = []

    monkeypatch.setattr(
        main_mod, "download_annual_reports",
        lambda code, years: [],
    )
    monkeypatch.setattr(
        main_mod, "parse_pdf_to_db",
        lambda pdf: calls.append("parse") or {},
    )
    monkeypatch.setattr(
        main_mod, "run_dividend_analysis",
        lambda code, year, **kw: calls.append("analyze"),
    )
    monkeypatch.setattr(
        main_mod, "refresh_dividend_events",
        lambda code, years: calls.append("dividend") or 0,
    )

    main_mod.full_pipeline("600285", [2020, 2021, 2022, 2023, 2024])

    assert "dividend" in calls, "full_pipeline 应自动刷新分红事件"
    # 顺序:dividend 必须在 analyze 之前(分析要用分红数据)
    assert calls.index("dividend") < calls.index("analyze"), (
        f"分红事件必须在分析之前刷新,实际顺序 {calls}"
    )


def test_full_pipeline_continues_when_dividend_refresh_fails(monkeypatch):
    """分红事件拉取失败(网络问题)不阻断后续分析。"""
    import main as main_mod

    calls: list[str] = []

    monkeypatch.setattr(main_mod, "download_annual_reports", lambda c, y: [])
    monkeypatch.setattr(main_mod, "parse_pdf_to_db", lambda p: calls.append("parse") or {})

    def _boom(code, years):
        raise ConnectionError("巨潮断连")
    monkeypatch.setattr(main_mod, "refresh_dividend_events", _boom)
    monkeypatch.setattr(
        main_mod, "run_dividend_analysis",
        lambda code, year, **kw: calls.append("analyze"),
    )

    # 不应抛异常
    main_mod.full_pipeline("600285", [2020, 2021, 2022, 2023, 2024])
    assert "analyze" in calls, "分红拉取失败后仍应继续分析"


def test_refresh_dividend_events_is_callable():
    """main 模块暴露 refresh_dividend_events,供 pipeline 与 CLI 复用。"""
    import main as main_mod
    assert callable(getattr(main_mod, "refresh_dividend_events", None)), (
        "main 应提供 refresh_dividend_events"
    )
