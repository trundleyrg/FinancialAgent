"""红利股分析报告 markdown 生成器。

报告围绕两件事组织(用户需求:只看「分红能不能持续」和「经营稳不稳定」):

1. 一、分红持续性 —— 连续性 / 支付能力 / 分红来源
2. 二、经营稳定性 —— 盈利 / 现金流质量 / 偿债 / 季度连续性
3. 三、优势 / 四、劣势 / 五、风险与关注点 —— 由 LLM 基于前两节的事实指标写
4. 附录 A、估值与股息率 —— 不参与优劣判断,仅供读者参考
5. 附录 B、口径说明与数据范围

**不做任何个股评分 / 评级**:报告里不出现分数、评级、买卖建议。
所有事实指标来自 ``sustainability.compute_sustainability`` 的输出(``facts``),
本模块只负责排版,自己不算任何指标。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pandas as pd

from src.config import DIVIDEND_DPS_CUT_TOLERANCE
from src.skills.dividend.dividend_tools import (
    _df_to_markdown_table,
    _md_escape_cell,
    _md_format_number,
    _md_format_value,
)

# ── 表格列(与 sustainability.by_year 的 key 一一对应) ────────────────────────
# 「报告期」列必须在最前面:年中分析时窗口最后一年是不完整期间
# (如 2026 只有 H1),读者要一眼看到它不是全年数据。
DIVIDEND_COLS: List[str] = [
    "年份", "报告期", "公告年", "每股分红(元)", "每股分红(除权调整,元)",
    "分红总额(亿元)", "分红率(%)",
    "经营现金流覆盖(倍)", "自由现金流覆盖(倍)", "货币资金/分红(倍)",
    "筹资净额/分红(倍)", "拆股情况",
]
PROFIT_COLS: List[str] = [
    "年份", "报告期", "营业收入(亿元)", "归母净利润(亿元)", "营收YoY(%)", "净利YoY(%)",
    "毛利率(%)", "净利率(%)", "ROE(%)",
]
CASHFLOW_COLS: List[str] = [
    "年份", "报告期", "经营现金流(亿元)", "净现比(倍)", "自由现金流(亿元)",
    "资本开支/营收(%)",
]
SOLVENCY_COLS: List[str] = [
    "年份", "报告期", "资产负债率(%)", "有息负债(亿元)", "有息占比(%)",
    "货币资金/有息负债(倍)", "利息保障倍数(倍)",
]


# ──────────────────────────────────────────────────────────────────────────────
# 排版小工具
# ──────────────────────────────────────────────────────────────────────────────


def _period_label(period: Optional[str]) -> str:
    """报告期 → 标题里的后缀:FY → 「年年报」,H1 → 「年半年报」,其余原样。"""
    p = (period or "FY").upper()
    if p == "FY":
        return "年年报"
    if p == "H1":
        return "年半年报"
    if p == "Q1":
        return "年一季报"
    if p == "Q3":
        return "年三季报"
    return f"年{p}"


def _fmt_years(v: Any) -> str:
    """年份列表 → 「2020、2021」;空 → 「无」。

    set 输入要排序 —— 集合迭代顺序不固定,会让同一份数据每次渲染出的
    字符串不同(报告 diff 噪声)。
    """
    if not v:
        return "无"
    if isinstance(v, (set, frozenset)):
        items = sorted(str(x) for x in v)
    elif isinstance(v, (list, tuple)):
        items = [str(x) for x in v]
    else:
        return str(v)
    return "、".join(items) if items else "无"


def _fmt_pair(a: Any, b: Any) -> str:
    """两个数值拼成「a / b」;任一缺失显示 N/A。"""
    return f"{_md_format_value(a)} / {_md_format_value(b)}"


def _fmt_range(a: Any, b: Any) -> str:
    """区间「min ~ max」;任一缺失 → N/A。"""
    if a is None or b is None:
        return "N/A"
    return f"{_md_format_value(a)} ~ {_md_format_value(b)}"


def _kv_table(rows: Sequence[Tuple[str, Any]]) -> List[str]:
    """「指标 | 数值」两列表。"""
    lines = ["| 指标 | 数值 |", "|------|------|"]
    for name, value in rows:
        lines.append(f"| {name} | {_md_format_value(value)} |")
    return lines


def _rows_table(rows: Sequence[Dict[str, Any]], cols: Sequence[str]) -> str:
    """list[dict] → markdown 表格(列顺序按 cols,缺列显示 N/A)。

    数字走 ``_md_format_number``(四舍五入 2 位),字符串走转义。
    """
    lines = [
        "| " + " | ".join(_md_escape_cell(c) for c in cols) + " |",
        "|" + "|".join(["------"] * len(cols)) + "|",
    ]
    for row in rows:
        cells = [_md_format_number(row.get(c)) for c in cols]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def _render_points(items: Any) -> List[str]:
    """优势 / 劣势条目 → markdown bullets。

    接受两种形状:
    - ``[{"point": "...", "evidence": "..."}]``(推荐,带依据)
    - ``["..."]``(纯字符串,兼容 LLM 偷懒)
    空 / 非 list → 「- 暂无」。
    """
    if not isinstance(items, list) or not items:
        return ["- 暂无"]
    out: List[str] = []
    for it in items:
        if isinstance(it, dict):
            point = str(it.get("point") or it.get("title") or "").strip()
            evidence = str(it.get("evidence") or it.get("basis") or "").strip()
            if not point:
                continue
            out.append(f"- **{_md_escape_cell(point)}**")
            if evidence:
                out.append(f"  - 依据:{_md_escape_cell(evidence)}")
        elif it is not None and str(it).strip():
            out.append(f"- {_md_escape_cell(str(it).strip())}")
    return out or ["- 暂无"]


# ──────────────────────────────────────────────────────────────────────────────
# 汇总表行
# ──────────────────────────────────────────────────────────────────────────────


def _render_estimate(est: Dict[str, Any]) -> List[str]:
    """「当年分红预估」子节。

    背景:分红公告是**次年**公布的 —— 2025 年年度分配实施公告发布于 2026 年年中,
    分的是 2025 年的利润。所以分析当年时,当年**年度分配尚未公告**,手上只有
    中期分配。这里用前一个分红完整的完整年度的分红率作基准,给出预估。

    报告里必须写清三件事:采用了哪一年的分红比例、怎么算的、算出多少股息率。
    """
    lines: List[str] = ["### 当年分红预估", ""]
    target = est.get("target_year")
    basis = est.get("basis_year")
    lines += [
        f"> {target} 年的**年度分配尚未公告**(分红公告在次年发布,分的是当年的利润),"
        f"下面按 {basis} 年的分红比例预估 {target} 年的分红与股息率。",
        "",
        "| 预估项 | 数值 |",
        "|------|------|",
        f"| 采用基准年 | {basis} |",
        f"| 采用的分红比例(%) | {_md_format_value(est.get('basis_payout_ratio_pct'))} |",
        f"| 当期净利(亿元) | {_md_format_value(est.get('target_net_profit_yi'))} |",
        f"| 年化系数(倍) | {_md_format_value(est.get('annualization_factor'))} |",
        f"| 年化净利(亿元) | {_md_format_value(est.get('annualized_net_profit_yi'))} |",
        f"| 预估分红总额 - 当期口径(亿元) | "
        f"{_md_format_value(est.get('estimated_dividend_total_yi'))} |",
        f"| 预估分红总额 - 年化口径(亿元) | "
        f"{_md_format_value(est.get('estimated_dividend_total_annual_yi'))} |",
        f"| 预估每股分红 - 当期口径(元) | "
        f"{_md_format_value(est.get('estimated_dps'))} |",
        f"| 预估每股分红 - 年化口径(元) | "
        f"{_md_format_value(est.get('estimated_dps_annual'))} |",
        f"| 当前股价(元) | {_md_format_value(est.get('current_price'))} |",
        f"| **预估股息率 - 当期口径(%)** | "
        f"**{_md_format_value(est.get('estimated_dividend_yield_pct'))}** |",
        f"| **预估股息率 - 年化口径(%)** | "
        f"**{_md_format_value(est.get('estimated_dividend_yield_annual_pct'))}** |",
        f"| 参考:{basis} 年实际每股分红(元) | "
        f"{_md_format_value(est.get('basis_actual_dps'))} |",
        f"| 参考:{basis} 年实际股息率(%) | "
        f"{_md_format_value(est.get('basis_actual_yield_pct'))} |",
        "",
    ]
    lines += [
        f"> **预估口径**:分红比例取 {est.get('basis_note', '')};"
        f"{est.get('annualization_note', '')}。"
        "股息率本身是年度口径,年化口径才是与历史股息率可比的那个;"
        "当期口径回答「这段时间能分多少」。"
        "年化靠「各期间净利均匀分布」假设,周期上行股上会偏高 —— "
        "表末给出基准年的**实际**每股分红与股息率作参照。"
        f"{est.get('estimate_note', '')}",
        "",
    ]
    return lines


def _dividend_summary_rows(
    result: Dict[str, Any], s: Dict[str, Any],
) -> List[Tuple[str, Any]]:
    """「一、分红持续性 → 汇总」表的行。"""
    stability = result.get("dividend_stability_years")
    if stability is None:
        stability = s.get("consecutive_years_in_window")
    return [
        # 连续性
        ("连续分红年限(年)", stability),
        ("窗口内分红年数", s.get("dividend_years")),
        ("断档年份", _fmt_years(s.get("gap_years"))),
        ("每股分红 CAGR(%)", s.get("dps_cagr_pct")),
        ("每股分红下调年份", _fmt_years(s.get("dps_cut_years"))),
        ("分红总额 CAGR(%)", s.get("dividend_total_cagr_pct")),
        ("中期分配年份", _fmt_years(s.get("interim_dividend_years"))),
        # 支付能力
        ("分红率均值(%)", s.get("payout_ratio_mean_pct")),
        ("分红率波动(标准差,%)", s.get("payout_ratio_std_pct")),
        ("分红率区间(%)", _fmt_range(
            s.get("payout_ratio_min_pct"), s.get("payout_ratio_max_pct"),
        )),
        ("分红率 ≥100% 的年份", _fmt_years(s.get("payout_over_100_years"))),
        # 分红率 ≥100% 的年份按现金流覆盖能力分桶:
        # 「覆盖得住」是优点(用真实现金流高分红),「覆盖不住」才是风险。
        ("分红率 ≥100% 且现金流覆盖得住(可作优势)", _fmt_years(
            s.get("payout_over_100_covered_years"),
        )),
        ("分红率 ≥100% 但现金流覆盖不住(是劣势)", _fmt_years(
            s.get("payout_over_100_uncovered_years"),
        )),
        ("分红率 ≥100% 且覆盖倍数缺失(不下结论)", _fmt_years(
            s.get("payout_over_100_unknown_years"),
        )),
        ("亏损年份仍分红", _fmt_years(s.get("payout_with_loss_years"))),
        ("经营现金流覆盖倍数 最小值", s.get("ocf_coverage_min")),
        ("经营现金流覆盖 <1 的年份", _fmt_years(s.get("ocf_coverage_below_1_years"))),
        ("自由现金流覆盖倍数 最小值", s.get("fcf_coverage_min")),
        ("自由现金流覆盖 <1 的年份", _fmt_years(s.get("fcf_coverage_below_1_years"))),
        ("货币资金/分红 最小值(倍)", s.get("cash_to_dividend_min")),
        # 分红来源
        ("筹资净额/分红 最大值(倍)", s.get("financing_to_dividend_max")),
        ("借钱分红嫌疑年份", _fmt_years(s.get("borrowing_to_pay_dividend_years"))),
    ]


def _operating_summary_rows(s: Dict[str, Any]) -> List[Tuple[str, Any]]:
    """「二、经营稳定性 → 汇总」表的行。"""
    return [
        # 盈利
        ("营收 CAGR(%)", s.get("revenue_cagr_pct")),
        ("营收负增长年份", _fmt_years(s.get("revenue_negative_growth_years"))),
        ("营收 YoY 波动(标准差,%)", s.get("revenue_yoy_std_pct")),
        ("归母净利 CAGR(%)", s.get("net_profit_cagr_pct")),
        ("归母净利负增长年份", _fmt_years(s.get("net_profit_negative_growth_years"))),
        ("归母净利 YoY 波动(标准差,%)", s.get("net_profit_yoy_std_pct")),
        ("归母净利亏损年份", _fmt_years(s.get("net_profit_loss_years"))),
        ("毛利率 最低 / 波动(%)", _fmt_pair(
            s.get("gross_margin_min_pct"), s.get("gross_margin_std_pct"),
        )),
        ("净利率 最低 / 波动(%)", _fmt_pair(
            s.get("net_margin_min_pct"), s.get("net_margin_std_pct"),
        )),
        ("ROE 最低 / 波动(%)", _fmt_pair(
            s.get("roe_min_pct"), s.get("roe_std_pct"),
        )),
        # 现金流质量
        ("经营现金流为负年份", _fmt_years(s.get("ocf_negative_years"))),
        ("净现比均值(倍)", s.get("ocf_to_net_profit_mean")),
        ("净现比 <1 的年份", _fmt_years(s.get("ocf_to_net_profit_below_1_years"))),
        ("自由现金流为负年份", _fmt_years(s.get("fcf_negative_years"))),
        ("资本开支/营收 均值(%)", s.get("capex_to_revenue_mean_pct")),
        # 偿债
        ("资产负债率 最高(%)", s.get("debt_to_asset_max_pct")),
        ("有息负债占比 最高(%)", s.get("interest_debt_ratio_max_pct")),
        ("货币资金/有息负债 最低(倍)", s.get("cash_to_interest_debt_min")),
        ("利息保障倍数 最低(倍)", s.get("interest_coverage_min")),
    ]


# ──────────────────────────────────────────────────────────────────────────────
# 口径说明
# ──────────────────────────────────────────────────────────────────────────────

_CALIBER_NOTES: List[str] = [
    "- **年份 vs 公告年**:分红按**利润归属年**归集(「2025 年年度权益分派实施公告」"
    "发布于 2026 年年中,分的是 2025 年的利润)→ 「年份」列=2025,"
    "「公告年」列=2026。同理,分析 2026 年时 2026 的**年度分配尚未公告**"
    "(只有中期分配),这部分用「当年分红预估」单列。",
    "- **分红总额**:用 `capital_change_events` 公告披露的 `cash_dividend_total`,"
    "其次用 (每 10 股派息 ÷ 10) × 当年总股本。某年没有分红事件时为 N/A ——"
    "那是「还没到分配节点」,**不用**现金流量表兜底:当年现金流量表里付的股利"
    "主要是上一年度的分配(实测 600285 2026:6.24 亿是 2025 年度分配,"
    "2026-05 派发),拿来当 2026 年的分红会算出假数。",
    "- **分红率(%)** = 分红总额 ÷ 归母净利润 × 100。亏损 / 零利润年份不计比率,"
    "单列在「亏损年份仍分红」。送转股未折算进比率。",
    "- **分红率 > 100% 本身不是风险信号**,要看同年「经营现金流覆盖(倍)」:"
    "覆盖 ≥ 1 说明分红有真实现金流支撑(力度大,是优点);覆盖 < 1 才说明"
    "分红收不回(是劣势);覆盖倍数缺失时不下结论。",
    "- **每股分红(元)** = Σ(每 10 股派息) ÷ 10 —— 公告写明的口径。",
    "- **每股分红(除权调整,元)** = 每股分红按送股/转增折算到窗口最后一年的"
    "股本口径(转增 10转4 → 前面的年份除以 1.4)。**跨年比较用这一列**:"
    "送转会改变「每 10 股派 X 元」的单位,不调整就直接比会得出假结论"
    "(实测军信股份 301109:2024 年 10转4,2024 年每 10 股派 9.00 元、"
    "2025 年派 6.53 元,直接比是「下调 27%」,调整后是 **+1.6%**)。"
    "「每股分红 CAGR」与「每股分红下调年份」也都基于调整后的序列。",
    "- **经营现金流覆盖(倍)** = 经营活动现金流量净额 ÷ 分红总额;"
    "**自由现金流覆盖(倍)** = (经营现金流 − 购建固定资产等支付的现金) ÷ 分红总额"
    "(资本开支缺失时不计算,避免高估)。",
    "- **货币资金/分红(倍)** = 年末货币资金 ÷ 当年分红总额。",
    "- **筹资净额/分红(倍)** = 筹资活动现金流量净额 ÷ 分红总额。"
    "该比值 > 0 且自由现金流覆盖 < 1 的年份记为「借钱分红嫌疑」。",
    "- **毛利率(%)** = (营业收入 − 营业成本) ÷ 营业收入;"
    "**净利率(%)** = 归母净利润 ÷ 营业收入;"
    "**ROE(%)** = 归母净利润 ÷ 期末归母权益。",
    "- **净现比(倍)** = 经营现金流 ÷ 归母净利润(归母净利 ≤ 0 时不计)。",
    "- **资产负债率(%)** = 总负债 ÷ 总资产。"
    "**有息负债** = 短期借款 + 向中央银行借款 + 拆入资金 + 交易性金融负债 "
    "+ 一年内到期的非流动负债 + 长期借款 + 应付债券 + 优先股 + 永续债 "
    "+ 租赁负债 + 应付利息;无息负债 = 总负债 − 有息负债。",
    "- **货币资金/有息负债(倍)**:有息负债为 0 时不计(不是 0 倍)。",
    "- **利息保障倍数(倍)** = (营业利润 + 财务费用) ÷ 财务费用"
    "(财务费用 ≤ 0、即净利息收入时不计)。",
    "- **波动** = 总体标准差;**同比**与**上一年相同报告期**比较"
    "(H1 vs H1、Q3 vs Q3、FY vs FY)—— 三表里 H1 是 1-6 月累计、FY 是 1-12 月"
    "累计,两者直接比会得出假暴跌;上一年缺该报告期数据则不计算。"
    "**CAGR** 只在完整年度(FY)之间算,汇总表取首末正值，固定期限对比不移动端点。",
    "- **报告期口径**:逐年表的「报告期」列标明该年数据是全年(FY)还是"
    "累计窗口(H1 / Q3 / Q1)。年中分析时窗口最后一年通常是不完整期间 —— "
    "它不参与 YoY / CAGR / 负增长 / 每股分红下调等**跨年比较**指标"
    "(拿半年数与整年数比会得出假暴跌);同期比较类指标(分红率、现金流覆盖倍数)"
    "仍按该年实际口径计算,年份后标注报告期(如「2026(H1)」)。",
]


# ──────────────────────────────────────────────────────────────────────────────
# 主函数
# ──────────────────────────────────────────────────────────────────────────────


_GROWTH_GUIDE = [
    "| 指标 | 反映的能力 |",
    "|---|---|",
    "| 每股分红 CAGR | 每股现金回报的增长速度，不含股价变动和再投资 |",
    "| 基本每股收益 CAGR | 每股盈利能否支撑分红增长 |",
    "| 每股自由现金流 CAGR | 经营现金流扣除资本开支后，每股可用现金的增长能力 |",
    "| 分红总额 CAGR | 公司整体现金分配能力，与每股增速对照可观察股本变化的影响 |",
    "| 分红率 | 企业将多少归母利润用于现金分配，持续提高可能压缩留存空间 |",
    "| 经营现金流与自由现金流覆盖倍数 | 经营回款和扣除资本开支后的现金能否支付分红 |",
    "| 增长年份占比、下调次数与最大降幅 | 提高分红的持续性，以及持股现金收入的下行风险 |",
    "| 停发年数 | 现金回报的连续性，公告缺失时无法确认停发 |",
]


def _growth_report(facts):
    dividend = facts.get("dividend_sustainability") or {}
    growth = dividend.get("growth") or {}
    if not growth:
        return "\n".join([*_GROWTH_GUIDE, "", "缺少完整年报，暂无法判断分红成长质量。"])

    def span(start, end):
        return f"{start}–{end}（{int(end) - int(start)}年）"

    def pct(value):
        return "N/A" if value is None else f"{value:.2f}%"

    ds = dividend.get("summary") or {}
    ops = (facts.get("operating_stability") or {}).get("summary") or {}
    periods = []
    for name, summary, key in (("每股分红", ds, "dps"), ("分红总额", ds, "dividend_total"),
                               ("营收", ops, "revenue"), ("归母净利", ops, "net_profit")):
        years = summary.get(key + "_cagr_window")
        periods.append(f"{name} {span(*years) if years else 'N/A'}")
    lines = [
        "**汇总表 CAGR 实际区间**（首末正值）　" + "，".join(periods) + "。",
        "",
        "| 期限 | 年报区间 | 每股分红 DPS | 每股收益 EPS | 每股自由现金流 | 分红总额 |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for row in growth["windows"]:
        cells = [row["label"], span(row["start"], row["end"])]
        cells.extend(pct(row[key]) for key in ("dps", "eps", "fcfps", "total"))
        lines.append("| " + " | ".join(cells) + " |")
    stats = growth["stats"]
    unknown = "、".join(stats["unknown_years"])
    pending = f"其中 {unknown} 年的全年分红待核实。" if unknown else ""
    last = growth["last"]
    values = "，".join(
        f"{label} {last[key]:.4f} 元" if last[key] is not None else f"{label} N/A"
        for key, label in (("dps", "每股分红"), ("eps", "基本每股收益"), ("fcfps", "每股自由现金流"))
    )
    changes = (
        f"增长年份占比 {pct(stats['rise_pct'])}（{stats['rises']}/{stats['pairs']} 个可比年度），"
        f"下调 {stats['cuts']} 次，最大降幅 {pct(stats['max_cut_pct'])}。"
        if stats["pairs"] else "缺少可比的相邻年度，无法统计升降。"
    )
    interruptions = str(len(stats["zero_years"])) if not stats["unknown_years"] else "待核实"
    lines += [
        "",
        "> 各列均为复合年增长率（CAGR），计算公式为 `(末值 ÷ 初值)^(1 ÷ 间隔年数) − 1`。"
        "区间截至主表最近完整年报，固定端点缺失或非正时显示 N/A。仅有期中分红时全年金额待核实。",
        "",
        *_GROWTH_GUIDE,
        "",
        f"**主窗口稳定性**　{changes}停发年数 {interruptions}。{pending}",
        "",
        f"**{growth['windows'][0]['end']} 年支付能力**　{values}。",
        "",
        "**分红成长质量判断**　" + growth["quality"],
        "",
        "> 每股指标按年度送转系数调整，每股自由现金流使用当年年末股本。"
        f"只比较相邻完整年度，上年分红须为正，变动超过 {DIVIDEND_DPS_CUT_TOLERANCE:g} 元才计升降。"
        "低基数或一次性特别分红可能放大增速，未单独剔除特别分红。",
    ]
    return "\n".join(lines)


def dividend_report_sections(result: dict) -> dict:
    """从本轮事实构建汇总报告需要的表格和条目。"""
    facts = result.get("facts") or {}
    dividend = facts.get("dividend_sustainability") or {}
    operating = facts.get("operating_stability") or {}
    annual = dividend.get("by_year") or []

    def points(key):
        items = []
        for line in _render_points(result.get(key)):
            if line.startswith("  - ") and items:
                items[-1] += "\n" + line
            elif line != "- 暂无":
                items.append(line.removeprefix("- "))
        return items

    return {
        "source_md_name": "dividend_analysis.facts",
        "growth_md": _growth_report(facts) if "growth" in dividend else "",
        "dividend_summary": {k: _md_format_value(v) for k, v in
                             _dividend_summary_rows(result, dividend["summary"])} if dividend.get("summary") else {},
        "operating_summary": {k: _md_format_value(v) for k, v in
                              _operating_summary_rows(operating["summary"])} if operating.get("summary") else {},
        "dividend_by_year_md": _rows_table(annual, DIVIDEND_COLS) if annual else "",
        "strengths": points("strengths"),
        "weaknesses": points("weaknesses"),
        "watch_items": points("watch_items"),
    }


def build_dividend_report(
    result: Dict[str, Any],
    *,
    facts: Optional[Dict[str, Any]] = None,
    chart_path: Optional[str] = None,
    debt_chart_path: Optional[str] = None,
    quarterly_chart_path: Optional[str] = None,
    quarterly_table: Optional[pd.DataFrame] = None,
    quarterly_section_title: Optional[str] = None,
    company_name: Optional[str] = None,
    stock_code: Optional[str] = None,
    report_year: Optional[int] = None,
    report_period: Optional[str] = None,
    trend_years: Optional[int] = None,
    dividend_yield_override: Optional[float] = None,
    target_returns_table: Optional[List[Dict[str, Any]]] = None,
    target_returns_current_price: Optional[float] = None,
    target_returns_current_price_source: Optional[str] = None,
    target_returns_current_price_date: Optional[str] = None,
) -> str:
    """渲染自包含的 markdown 报告(UTF-8,LF)。

    Args:
        result: LLM 输出 dict。读取 ``strengths`` / ``weaknesses`` /
            ``watch_items``(兼容 ``risk_factors``)/ ``valuation`` /
            ``dividend_yield`` / ``dividend_stability_years``。
            **不读取也不渲染任何评分 / 评级字段。**
        facts: ``sustainability.compute_sustainability`` 的输出
            (``{window, dividend_sustainability, operating_stability}``)。
            None / 缺字段时对应 section 显示「数据缺失」占位。
        chart_path: 分红趋势图相对路径(相对 markdown 文件所在目录)。
        debt_chart_path: 负债结构(有息 vs 无息)堆叠柱图相对路径。
        quarterly_chart_path / quarterly_table / quarterly_section_title:
            近两年季报营收图 / 宽表 / 子节标题;都没有时不渲染该子节。
        company_name / stock_code / report_year / report_period: 标题与元数据。
        trend_years: 窗口年数(facts.window 缺失时用于「数据范围」备注)。
        dividend_yield_override: code 算的股息率(优先于 result 里的值)。
        target_returns_table / target_returns_current_price /
        target_returns_current_price_source / target_returns_current_price_date:
            「目标股息率 → 反推市值」表(附录 A)及其当前价格基线。

    Returns:
        完整 markdown 字符串。
    """
    result = result or {}
    facts = facts or {}
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # ── 标题 + 元数据 ──────────────────────────────────────────────────────
    title = f"# 红利股分析报告 - {company_name or '未知公司'}"
    if stock_code:
        title += f" ({stock_code})"
    if report_year is not None:
        # 按实际报告期命名:年中分析时报告期是 H1/Q3,写「年报」是错的
        title += f" {report_year}{_period_label(report_period)}"

    header: List[str] = [title, "", f"> 生成时间: {timestamp}"]
    if report_year is not None:
        header.append(f"> 报告期: {report_year}年 {report_period or '未知'}")
    window = facts.get("window") or {}
    years = window.get("years") or []
    if years:
        header.append(f"> 分析窗口: {years[0]}-{years[-1]}(共 {len(years)} 年)")
    elif trend_years:
        header.append(f"> 分析窗口: 近 {trend_years} 年")
    # 不完整期间的年份 —— 提醒读者这些不是全年数据
    partial = window.get("partial_period_years") or []
    if partial:
        periods = window.get("period_by_year") or {}
        detail = "、".join(
            f"{y}({periods.get(y, '?')})" for y in partial
        )
        header.append(
            f"> ⚠️ 不完整期间: {detail}(非全年数据,不能与整年直接比较)"
        )
    header += ["", "---", ""]

    # ── 一、分红持续性 ──────────────────────────────────────────────────────
    ds = facts.get("dividend_sustainability") or {}
    ds_sum = ds.get("summary") or {}
    ds_rows = ds.get("by_year") or []

    sec_dividend: List[str] = ["## 一、分红持续性", ""]
    if chart_path:
        alt = f"{company_name or '公司'} 红利股关键指标趋势"
        sec_dividend += [f"![{alt}]({chart_path})", ""]
    sec_dividend += ["### 汇总", ""]
    if ds_sum:
        sec_dividend += _kv_table(_dividend_summary_rows(result, ds_sum)) + [""]
    else:
        sec_dividend += ["*（分红持续性指标数据缺失）*", ""]
    sec_dividend += ["### 逐年数据", ""]
    if ds_rows:
        sec_dividend += [_rows_table(ds_rows, DIVIDEND_COLS), ""]
        sec_dividend += [
            "> **口径说明**:分红总额取公告披露值;某年没有分红事件时显示 N/A ——"
            "那是「还没到分配节点」(年度分配次年才公告),不用现金流量表兜底"
            "(当年现金流里付的股利主要是上一年度的分配)。"
            "分红率分母为归母净利润,送转股未折算;"
            "覆盖倍数 < 1 表示当年现金流不够覆盖分红。"
            "「公告年」是该年度分红的**公告实施年份** —— 年度分配通常在次年公告"
            "(如 2025 年度分配公告于 2026 年),它与「年份」列不是同一个年份。详见附录 B。",
            "",
        ]
    else:
        sec_dividend += ["*（逐年分红数据缺失）*", ""]

    sec_dividend += ["### 分红成长质量", "", _growth_report(facts), ""]

    # 当年分红预估(年度分配尚未公告时)
    estimate = (facts.get("dividend_sustainability") or {}).get("estimate")
    if estimate:
        sec_dividend += _render_estimate(estimate)
    sec_dividend += ["---", ""]

    # ── 二、经营稳定性 ──────────────────────────────────────────────────────
    os_ = facts.get("operating_stability") or {}
    os_sum = os_.get("summary") or {}
    os_rows = os_.get("by_year") or []

    sec_operating: List[str] = ["## 二、经营稳定性", "", "### 汇总", ""]
    if os_sum:
        sec_operating += _kv_table(_operating_summary_rows(os_sum)) + [""]
    else:
        sec_operating += ["*（经营稳定性指标数据缺失）*", ""]

    sec_operating += ["### 盈利能力", ""]
    if os_rows:
        sec_operating += [_rows_table(os_rows, PROFIT_COLS), ""]
    else:
        sec_operating += ["*（盈利数据缺失）*", ""]

    sec_operating += ["### 现金流质量", ""]
    if os_rows:
        sec_operating += [_rows_table(os_rows, CASHFLOW_COLS), ""]
    else:
        sec_operating += ["*（现金流数据缺失）*", ""]

    sec_operating += ["### 偿债能力", ""]
    if debt_chart_path:
        alt = f"{company_name or '公司'} 负债结构"
        sec_operating += [f"![{alt}]({debt_chart_path})", ""]
    if os_rows:
        sec_operating += [_rows_table(os_rows, SOLVENCY_COLS), ""]
    else:
        sec_operating += ["*（偿债数据缺失）*", ""]

    # 季报营收(有数据才渲染)
    if quarterly_chart_path or (
        quarterly_table is not None and not quarterly_table.empty
    ):
        q_title = quarterly_section_title or "近两年季报收入变化"
        sec_operating += [f"### {q_title}", ""]
        if quarterly_chart_path:
            alt = f"{company_name or '公司'} {q_title}"
            sec_operating += [f"![{alt}]({quarterly_chart_path})", ""]
        if quarterly_table is not None and not quarterly_table.empty:
            sec_operating += [_df_to_markdown_table(quarterly_table), ""]
            sec_operating += [
                "> **口径说明**:取季报「主要会计数据」表的**本报告期**列 —— "
                "Q1 为 1-3 月(单季),H1 为 1-6 月(半年累计),"
                "Q3 为 7-9 月(单季)。三者窗口不同,横向比较请先看「覆盖窗口」列。",
                "",
            ]
    sec_operating += ["---", ""]

    # ── 三、优势 / 四、劣势 / 五、风险与关注点 ──────────────────────────────
    sec_strengths: List[str] = ["## 三、优势", ""]
    sec_strengths += _render_points(result.get("strengths"))
    sec_strengths += ["", "---", ""]

    sec_weaknesses: List[str] = ["## 四、劣势", ""]
    sec_weaknesses += _render_points(result.get("weaknesses"))
    sec_weaknesses += ["", "---", ""]

    watch_items = result.get("watch_items")
    if watch_items is None:
        watch_items = result.get("risk_factors")
    sec_watch: List[str] = ["## 五、风险与关注点", ""]
    if isinstance(watch_items, list) and watch_items:
        for item in watch_items:
            sec_watch.append(f"- {_md_escape_cell(item)}")
    else:
        sec_watch.append("- 暂无")
    sec_watch += ["", "---", ""]

    # ── 附录 A、估值与股息率(不参与优劣判断) ────────────────────────────────
    val = result.get("valuation") or {}
    yield_value = (
        dividend_yield_override
        if dividend_yield_override is not None
        else result.get("dividend_yield")
    )
    appendix_val: List[str] = [
        "## 附录 A、估值与股息率",
        "",
        "> 本附录只提供估值与股息率的参考数据,**不参与**上文优势 / 劣势的判断。",
        "",
    ]
    val_rows: List[Tuple[str, Any]] = [
        ("股息率(%)", yield_value),
        ("市盈率(倍)", val.get("pe_ratio")),
        ("市净率(倍)", val.get("pb_ratio")),
    ]
    pe_pct, pb_pct = val.get("pe_percentile"), val.get("pb_percentile")
    pe_rng, pb_rng = val.get("pe_range") or (), val.get("pb_range") or ()
    if pe_pct is not None:
        val_rows.append(("PE 历史分位(%)", round(float(pe_pct), 1)))
    if len(pe_rng) >= 2:
        val_rows.append(("PE 历史区间(倍)", f"{pe_rng[0]:.2f} ~ {pe_rng[1]:.2f}"))
    if pb_pct is not None:
        val_rows.append(("PB 历史分位(%)", round(float(pb_pct), 1)))
    if len(pb_rng) >= 2:
        val_rows.append(("PB 历史区间(倍)", f"{pb_rng[0]:.2f} ~ {pb_rng[1]:.2f}"))
    samples = val.get("valuation_samples")
    if samples and (pe_pct is not None or pb_pct is not None):
        val_rows.append(("估值样本(交易日)", int(samples)))
    appendix_val += _kv_table(val_rows) + [""]
    appendix_val += [
        "- **股息率(%)** = 每股分红 ÷ 当前股价 × 100。股价取 `stock_market_snapshot` "
        "/ `stock_daily_price` 最近一日收盘价(前复权)。",
    ]
    if pe_pct is not None or pb_pct is not None:
        appendix_val.append(
            "- **历史分位(%)** = 当前值在近 "
            f"{samples or 'N'} 个交易日中不超过它的比例;分位越低表示相对历史越便宜。"
        )
    appendix_val.append("")

    if target_returns_table:
        appendix_val += [
            "### 目标股息率 → 反推市值",
            "",
            "若要达到以下股息率,公司市值 / 股价需达(根据当期年报派息 + 当期总股本反推):",
            "",
            "| 股息率 | 对应市值(亿元) | 对应价格(元/股) |",
            "|------|------|------|",
        ]
        for row in target_returns_table:
            try:
                y = float(row.get("dividend_yield_pct"))
                cap = float(row.get("implied_market_cap_yi"))
                price = float(row.get("implied_price"))
            except (TypeError, ValueError):
                continue
            appendix_val.append(f"| {y:.2f} | {cap:.2f} | {price:.2f} |")
        if (
            target_returns_current_price is not None
            and target_returns_current_price > 0
        ):
            appendix_val.append(
                f"| **当前价格** | **—** | **{target_returns_current_price:.2f}** |"
            )
        appendix_val.append("")
        price_src = target_returns_current_price_source or "stock_market_snapshot"
        price_date = target_returns_current_price_date or "最近交易日"
        appendix_val += [
            "> **计算口径**:implied_price = (年报派息 / 10) × 100 ÷ 目标股息率;"
            "implied_market_cap = 总股本 × implied_price。"
            "总股本取 `share_structure` 最新值;"
            "派息取 `capital_change_events` 中 cash_dividend 事件的 `cash_per_10_shares`。"
            f"当前价格取自 `{price_src}` 表 {price_date} 的收盘价(前复权)。",
            "",
        ]
    appendix_val += ["---", ""]

    # ── 附录 B、口径说明与数据范围 ──────────────────────────────────────────
    appendix_caliber: List[str] = ["## 附录 B、口径说明与数据范围", ""]
    if years:
        appendix_caliber.append(
            f"> **数据范围**:本报告基于 **{years[0]}-{years[-1]}** 共 "
            f"**{len(years)} 年** 报告期数据。「连续分红年限」按 DB 回溯上限统计,"
            "真实年限可能长于此;窗口外的历史未纳入判断。"
        )
    elif trend_years:
        appendix_caliber.append(
            f"> **数据范围**:本报告基于近 **{trend_years} 年** 报告期数据。"
            "「连续分红年限」等长期口径在该窗口内统计,真实年限可能长于此。"
        )
    appendix_caliber += ["", "### 指标口径", ""]
    appendix_caliber += _CALIBER_NOTES
    appendix_caliber.append("")

    return "\n".join(
        header
        + sec_dividend
        + sec_operating
        + sec_strengths
        + sec_weaknesses
        + sec_watch
        + appendix_val
        + appendix_caliber,
    )
