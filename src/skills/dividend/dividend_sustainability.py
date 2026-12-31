"""分红持续性 + 经营稳定性 指标计算(默认纯计算，调用方可注入缓存)。

dividend skill 重构后的核心模块。设计原则:

- skill 只回答两件事 ——「分红能不能持续」和「经营稳不稳定」。
- 所有事实指标由本模块算好,LLM 只负责据此写优势 / 劣势,
  **不允许自己算指标**,也不产出任何个股评分 / 评级。
- 输入是 skill 已经查好的多年三表摘要 + 分红事件 + 总股本;
  输出是可直接进 LLM prompt 和 markdown 报告的 dict。

输出形状(``compute_sustainability``)::

    {
        "window": {"years": ["2020", ...], "year_count": 5},
        "dividend_sustainability": {
            "summary": {<标量 + 年份列表>},
            "by_year": [{"年份": "2020", "每股分红(元)": ..., ...}, ...],
        },
        "operating_stability": {
            "summary": {...},
            "by_year": [{"年份": "2020", "营业收入(亿元)": ..., ...}, ...],
        },
    }

``summary`` 的 key 是英文 snake_case(机器可读),``by_year`` 的 key 是中文列名
(直接当表格表头用,markdown 与 LLM 共用同一份数据)。

金额单位:三表原始字段是「元」,``by_year`` 里带「亿元」的列已换算;
倍数列是「倍」,百分比列是 0-100 的浮点。缺失一律用 None,不用 0 冒充。
"""
from __future__ import annotations

import math
from src.tools.calculation_tools import comparable_growth
from src.config import YI
from src.config import FULL_YEAR_PERIODS, PERIOD_MONTHS
from src.config import DIVIDEND_DPS_CUT_TOLERANCE

from typing import Any, Dict, Iterable, List, Optional

from src.skills.dividend.dividend_growth import compute_growth
from src.skills.dividend.dividend_tools import (
    _fmt_split_qty,
    _sum_dividend_from_events,
    compute_debt_breakdown,
)


# 现金分红事件类型(与 tools._sum_dividend_from_events 同口径)
_CASH_EVENT_TYPES = ("cash_dividend", "combination")

# 非年度分配(期中分配)的 kind 集合。
#
# kind 由公告标题的期数标签决定(cninfo 的 dividend_kind 列):
#   annual        年度分配
#   interim       半年度 / 中期分配
#   q1/q2/q3      一季度 / 第二季度 / 三季度(含前三季度)分配
#
# 「中期分配年份」要涵盖**所有**非年度分配 —— 前三季度分红同样是期中
# 分配(实测大华股份 002236 2023/2025 年的分红就是「前三季度 + 年度」两笔)。
_INTERIM_KINDS = ("interim", "q1", "q2", "q3")

# 报告期 → 该期覆盖的月份数(用于净利年化)。
# FY=12、H1=6、Q3=9、Q1=3。


# ──────────────────────────────────────────────────────────────────────────────
# 基础工具
# ──────────────────────────────────────────────────────────────────────────────


def _num(v: Any) -> Optional[float]:
    """任意输入 → float;None / bool / 非数字 / NaN / inf → None。"""
    if v is None or isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(x) or math.isinf(x):
        return None
    return x


def _r(v: Optional[float], n: int = 2) -> Optional[float]:
    """保留 n 位小数;None 原样返回。"""
    return None if v is None else round(v, n)


def _yi(v: Optional[float]) -> Optional[float]:
    """元 → 亿元。"""
    return None if v is None else v / YI


def _clean(vals: Iterable[Optional[float]]) -> List[float]:
    return [v for v in vals if v is not None]


def _mean(vals: Iterable[Optional[float]]) -> Optional[float]:
    xs = _clean(vals)
    return sum(xs) / len(xs) if xs else None


def _std(vals: Iterable[Optional[float]]) -> Optional[float]:
    """总体标准差(ddof=0)。有效样本 < 2 → None(单点没有波动可言)。"""
    xs = _clean(vals)
    if len(xs) < 2:
        return None
    m = sum(xs) / len(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs))


def _min(vals: Iterable[Optional[float]]) -> Optional[float]:
    xs = _clean(vals)
    return min(xs) if xs else None


def _max(vals: Iterable[Optional[float]]) -> Optional[float]:
    xs = _clean(vals)
    return max(xs) if xs else None


def _ratio(numer: Optional[float], denom: Optional[float]) -> Optional[float]:
    """numer / denom(倍数)。denom 为 None / 0 → None。"""
    n, d = _num(numer), _num(denom)
    if n is None or d is None or d == 0:
        return None
    return n / d


def _pct(numer: Optional[float], denom: Optional[float]) -> Optional[float]:
    """numer / denom × 100(%)。denom 为 None / 0 → None。"""
    r = _ratio(numer, denom)
    return None if r is None else r * 100.0


def _years(d: Optional[Dict[str, Any]]) -> List[str]:
    """把 dict 的 key 归一成字符串年份并升序排序。"""
    keys = [str(k) for k in (d or {}).keys()]
    try:
        return sorted(keys, key=int)
    except (TypeError, ValueError):
        return sorted(keys)


# 完整年度的报告期。H1 / Q3 / Q1 都是**累计窗口**,不是全年 ——
# 拿半年数跟整年数比会算出假暴跌(实测 000423 2026 H1 营收 31.55 亿
# vs 2025 FY 67.00 亿 → 假的 -52.91% 同比)。


def _period_of(summary_in: Dict[str, Dict[str, Any]], year: str) -> str:
    """该年数据用的报告期;缺省 FY。"""
    return str((summary_in.get(year) or {}).get("report_period") or "FY").upper()


def _full_years(summary_in: Dict[str, Dict[str, Any]], years: List[str]) -> List[str]:
    """窗口内**完整年度**的年份列表(只有 FY 才算)。

    跨年比较类指标(YoY / CAGR / 负增长 / 每股分红下调)只在完整年度之间算 ——
    口径不一致时宁可不给结论,也不能给一个假暴跌。
    """
    return [
        y for y in years
        if _period_of(summary_in, y) in FULL_YEAR_PERIODS
    ]


def _fmt_year_period(summary_in: Dict[str, Dict[str, Any]], year: str) -> str:
    """年份 + 报告期标注:FY 年份写「2024」,不完整期间写「2026(H1)」。

    为什么要在年份上带口径:所有「年份列表」类结论(亏损年份 / 自由现金流
    为负年份 / 覆盖不足年份 …)如果只写「2026」,读者和 LLM 都会当成全年数据。
    实测 000423 2026 只有 H1(1-6 月累计),半年自由现金流为负被写成
    「2026 年自由现金流为负」—— 实际全年还没结束。
    """
    period = _period_of(summary_in, year)
    return year if period in FULL_YEAR_PERIODS else f"{year}({period})"


def _yoy(
    series: Dict[str, Optional[float]],
    years: List[str],
    period_by_year: Optional[Dict[str, str]] = None,
) -> Dict[str, Optional[float]]:
    """逐年同比(%)。

    口径:**与上一年**相同报告期**比较**(FY vs FY、H1 vs H1、Q3 vs Q3)。

    为什么强调「相同报告期」:三表里 H1 = 1-6 月累计、FY = 1-12 月累计,
    两者直接比会得出假暴跌(实测 000423 2026 H1 营收 31.55 亿 vs 2025 FY
    67.00 亿 → 假的 -52.91%)。而**同报告期**是可比的:2026 H1 vs 2025 H1
    (实测 000933:2026 H1 营收 247.91 亿 vs 2025 H1 204.28 亿 → +21.3%)。

    上一年缺该报告期的数据 → 不计算(口径不可比,宁可不给)。
    窗口中间断档 → 也不计算(不拿两年前的数据当「上年」)。

    Args:
        period_by_year: {年: 报告期};给了就按「同报告期」判定可比性。
            None 表示不做报告期限制(仅按相邻年比较)。
    """
    out: Dict[str, Optional[float]] = {}
    for i, y in enumerate(years):
        prior = years[i - 1] if i else y
        try:
            elapsed = int(y) - int(prior)
        except ValueError:
            out[y] = None
            continue
        out[y], _ = comparable_growth(
            _num(series.get(y)), _num(series.get(prior)), elapsed,
            same_period=not period_by_year or period_by_year.get(y) == period_by_year.get(prior),
        )
    return out


def _apply_same_period_yoy(
    yoy: Dict[str, Optional[float]],
    value_series: Dict[str, Optional[float]],
    same_period_prev: Dict[str, Any],
    target_year: str,
    field: str,
) -> None:
    """用「上一年同报告期」的数,重算分析年的同比(原地改 ``yoy``)。

    Args:
        yoy: {年: 同比%},被就地修改。
        value_series: {年: 指标值},用于取分析年的当期值。
        same_period_prev: {"year": "2025", "operating_revenue": ..., "net_profit": ...}
        target_year: 分析年(窗口内最后一年)。
        field: 基期在 ``same_period_prev`` 里的 key("operating_revenue" / "net_profit")。
    """
    base = same_period_prev.get(field)
    cur = value_series.get(target_year)
    if base is None or cur is None or base <= 0:
        return
    yoy[target_year] = (cur - base) / base * 100.0


def _cagr_summary(key, series, years):
    """保留主表首末正值算法，同时记录实际使用的两个年报端点。"""
    points = [y for y in years if (series.get(y) or 0) > 0]
    rate, span = None, None
    if len(points) >= 2:
        start, end = points[0], points[-1]
        rate, _ = comparable_growth(series[end], series[start], int(end) - int(start), compound=True)
        span = [start, end]
    return {f"{key}_cagr_pct": _r(rate), f"{key}_cagr_window": span}


def _below(series: Dict[str, Optional[float]], years: List[str], threshold: float) -> List[str]:
    return [y for y in years if series.get(y) is not None and series[y] < threshold]


def _below_labeled(
    series: Dict[str, Optional[float]],
    years: List[str],
    threshold: float,
    summary_in: Dict[str, Dict[str, Any]],
) -> List[str]:
    """``_below`` + 年份带报告期标注(见 ``_fmt_year_period``)。"""
    return [_fmt_year_period(summary_in, y) for y in _below(series, years, threshold)]


def _split_label(bonus: float, capitalized: float) -> str:
    """送转情况显示:「10送X转Y」/「10送X」/「10转Y」/「无」。"""
    if bonus > 0 and capitalized > 0:
        return f"10送{_fmt_split_qty(bonus)}转{_fmt_split_qty(capitalized)}"
    if bonus > 0:
        return f"10送{_fmt_split_qty(bonus)}"
    if capitalized > 0:
        return f"10转{_fmt_split_qty(capitalized)}"
    return "无"


def _announcement_year(events: List[Dict[str, Any]]) -> Optional[str]:
    """该年度分红的**公告年份**(字符串)。

    年度分配通常在**次年**公告实施 ——「2025 年年度权益分派实施公告」发布于
    2026 年年中,分的是 2025 年的利润。所以「分红属于哪一年」与「分红是哪年
    公告的」是两个不同的年份,报告里要能看出这个时间差。

    优先取年度分配(``dividend_kind='annual'``)的公告年;没有年度分配
    (只有中期分配)时取所有现金事件里最晚的公告年。

    解析不出公告日期(老数据 event_date 是 1900-01-01)时返回 None。
    """
    annual_years: List[str] = []
    all_years: List[str] = []
    for ev in events or []:
        if ev.get("event_type") not in _CASH_EVENT_TYPES:
            continue
        raw = str(ev.get("event_date") or "")
        if len(raw) < 4 or not raw[:4].isdigit():
            continue
        year = raw[:4]
        if raw.startswith("1900"):
            continue  # 老数据的占位日期
        all_years.append(year)
        if ev.get("dividend_kind") == "annual":
            annual_years.append(year)
    if annual_years:
        return max(annual_years)
    if all_years:
        return max(all_years)
    return None


def _estimate_current_dividend(
    years: List[str],
    summary_in: Dict[str, Dict[str, Any]],
    events: Dict[str, List[Dict[str, Any]]],
    payout: Dict[str, Optional[float]],
    net_profit: Dict[str, Optional[float]],
    shares: Dict[str, Optional[float]],
    current_price: Optional[float],
    fy_set: set,
    dps: Optional[Dict[str, Optional[float]]] = None,
) -> Optional[Dict[str, Any]]:
    """预估**当年**的分红与股息率(年度分配尚未公告时)。

    Args:
        dps: 每股分红序列(元/股)。传入的是**除权调整后**的序列 ——
            基准年的每股分红要跟**当前股价**比,必须折算到当前股本口径,
            否则送转过的股票会算出偏高的股息率。

    背景:分红公告是次年公布的 —— 「2025 年年度权益分派实施公告」发布于
    2026 年年中,分的是 2025 年的利润。所以分析 2026 年时,2026 的**年度
    分配还没公告**,手上只有中期分配(分 2026 上半年的利润)。此时:
    - 已公告部分:中期分配(已派)
    - 未公告部分:年度分配(要等次年年中才公告)

    本函数用**前一个分红完整的完整年度**的分红率作基准,给出一个预估:
    - 当期口径:预估分红 = 分红率 × 当期净利(该期间能分多少)
    - 年化口径:预估分红 = 分红率 × 年化净利(当期净利 × 12 / 当期月数)

    两个口径都给出:当期口径回答「这段时间能分多少」,年化口径回答
    「按全年看股息率多少」—— 股息率本身是年度口径,年化才是可比的那个。

    触发条件:窗口内最新年份**没有 annual(年度分配)事件** —— 即年度分配
    尚未公告(或还没入库)。已有 annual 事件时不做预估(实际数已到手)。

    Returns:
        预估 dict;不需要预估时返回 None。
    """
    if not years or current_price is None or current_price <= 0:
        return None
    target = years[-1]
    target_events = events.get(target) or []
    if any(e.get("dividend_kind") == "annual" for e in target_events):
        return None  # 年度分配已公告,实际数已到手

    # 基准年:最近一个**完整年度**且净利为正(能算出分红率)
    basis: Optional[str] = None
    for y in reversed(years[:-1]):
        if y not in fy_set:
            continue
        if net_profit.get(y) is not None and net_profit[y] > 0:
            basis = y
            break
    if basis is None:
        return None  # 没有可参考的前一年,无从估计

    # 基准分红率(%):前一年分红总额 ÷ 前一年归母净利。
    # 前一年没分红(或有亏损,比率算不出)→ 记 0 → 预估为 0
    # (用户口径:「如果没有分红,那就是 0」)。
    basis_ratio_pct = payout.get(basis) or 0.0
    basis_ratio = basis_ratio_pct / 100.0

    target_np = net_profit.get(target)
    if target_np is None or target_np <= 0:
        return None  # 当期无净利,无从估计

    # 总股本:用当年值;缺则用基准年值
    share_count = shares.get(target) or shares.get(basis)
    if not share_count or share_count <= 0:
        return None

    period = _period_of(summary_in, target)
    months = PERIOD_MONTHS.get(period, 12)
    annual_factor = (12.0 / months) if months else 1.0

    dividend_period = target_np * basis_ratio          # 当期口径(元)
    dividend_annual = dividend_period * annual_factor  # 年化口径(元)

    def _dps(amount: float) -> Optional[float]:
        return amount / share_count if share_count else None

    def _yield(amount: float) -> Optional[float]:
        d = _dps(amount)
        if d is None or current_price <= 0:
            return None
        return d / current_price * 100.0

    # 基准年**实际**每股分红与对应股息率 —— 预估的参照系。
    #
    # 为什么要有:年化口径靠「假设各期间净利均匀分布」推全年,周期上行股上
    # 会显著高估(实测 000933 2026:H1 净利 47.81 亿已超 2025 全年 40.05 亿,
    # ×2 年化出 9.00% 股息率,而 2025 实际只有 3.77%)。把基准年的实际数
    # 并列给出,读者能立刻判断预估偏不偏。
    basis_dps = (dps or {}).get(basis)
    basis_actual_yield = (
        basis_dps / current_price * 100.0
        if basis_dps and current_price > 0 else None
    )

    return {
        "target_year": target,
        "target_period": period,
        "basis_year": basis,
        "basis_payout_ratio_pct": _r(basis_ratio_pct, 2),
        "basis_note": (
            f"{basis} 年分红率 {_r(basis_ratio_pct, 2)}%"
            f"(该年分红总额 ÷ 归母净利润)"
        ),
        "basis_actual_dps": _r(basis_dps, 4),
        "basis_actual_yield_pct": _r(basis_actual_yield),
        "annualization_factor": round(annual_factor, 4),
        "annualization_note": (
            f"{period} 覆盖 {months} 个月,年化系数 12/{months} = "
            f"{annual_factor:.2f}(假设各期间净利均匀分布)"
            if annual_factor != 1.0 else "完整年度,无需年化"
        ),
        "estimate_note": (
            "以上均为预估,实际分红以公司公告为准。"
        ),
        "target_net_profit_yi": _r(_yi(target_np)),
        "annualized_net_profit_yi": _r(_yi(target_np * annual_factor)),
        "estimated_dividend_total_yi": _r(_yi(dividend_period)),
        "estimated_dividend_total_annual_yi": _r(_yi(dividend_annual)),
        "estimated_dps": _r(_dps(dividend_period), 4),
        "estimated_dps_annual": _r(_dps(dividend_annual), 4),
        "estimated_dividend_yield_pct": _r(_yield(dividend_period)),
        "estimated_dividend_yield_annual_pct": _r(_yield(dividend_annual)),
        "current_price": current_price,
    }


# ──────────────────────────────────────────────────────────────────────────────
# 主题一:分红持续性
# ──────────────────────────────────────────────────────────────────────────────


def compute_dividend_sustainability(
    multi_year_summary: Dict[str, Dict[str, Any]],
    events_by_year: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    shares_by_year: Optional[Dict[str, float]] = None,
    debt_by_year: Optional[Dict[str, Dict[str, Any]]] = None,
    current_price: Optional[float] = None,
) -> Dict[str, Any]:
    """算「分红能不能持续」的三组指标:连续性 / 支付能力 / 分红来源。

    Args:
        multi_year_summary: ``{year_str: {...}}``,skill 挑好的多年三表字段。
            本函数读取:net_profit(归母)、net_cash_from_operations、
            cash_for_fixed_assets、net_cash_from_financing、
            cash_for_dividend_and_interest(仅当该股票完全没有分红事件数据时
            才用作粗估分子)、monetary_funds。
        events_by_year: ``{year_str: [event_dict, ...]}``,来自
            ``capital_change_events``;event 字段见 tools.query_dividend_events_by_year。
        shares_by_year: ``{year_str: total_shares}``,用于把每 10 股派息反推成总额。
        debt_by_year: ``{year_str: 合并资产负债表 dict}``,用于算有息负债变动。
        current_price: 当前股价(元/股)。给了才会算「当年分红预估」的股息率
            (没有价格就算不出股息率,预估整体不产出)。

    Returns:
        ``{"summary": {...}, "by_year": [...], "estimate": {...} | None}``。
    """
    summary_in = {str(k): (v or {}) for k, v in (multi_year_summary or {}).items()}
    years = _years(summary_in)
    events = {str(k): (v or []) for k, v in (events_by_year or {}).items()}
    shares = {str(k): _num(v) for k, v in (shares_by_year or {}).items()}
    debt = {str(k): (v or {}) for k, v in (debt_by_year or {}).items()}
    # 完整年度(FY)的年份集合 —— CAGR / 每股分红下调等**跨年比较**类指标
    # 只在完整年度之间算(拿半年数当末值会得出假增长率)。
    fy_years = _full_years(summary_in, years)
    fy_set = set(fy_years)
    # 每年实际用的报告期 —— 同比按「相同报告期」比较(2026 H1 vs 2025 H1)

    # ── 逐年:分红总额 / 每股分红 / 拆股 / 中期分配 ──────────────────────────
    dividend_total: Dict[str, Optional[float]] = {}   # 元
    dividend_source: Dict[str, Optional[str]] = {}
    dps: Dict[str, Optional[float]] = {}             # 元/股
    split: Dict[str, str] = {}
    split_factor: Dict[str, float] = {}              # 送转系数(1 + 送转/10)
    interim_years: List[str] = []
    announce_years: Dict[str, Optional[str]] = {}    # 该年度分红的公告年

    # 空字典表示查询成功但没有记录，None 表示事件源不可用。
    events_source_available = events_by_year is not None

    for y in years:
        evs = events.get(y) or []
        total = _sum_dividend_from_events(evs, shares.get(y))
        if total is not None and total > 0:
            dividend_total[y] = float(total)
            dividend_source[y] = "capital_change_events"
        elif not events_source_available:
            # 该股票**完全没有**分红事件数据(公告没抓到)→ 只能用现金流量表
            # 「分配股利、利润或偿付利息支付的现金」粗估(仅作估算,source 会标明)。
            #
            # ⚠️ 但事件源可用时**绝不能**用这个兜底:当年现金流量表里付的股利
            # 主要是**上一年度**的分配(年度分配在次年 5-7 月实施)——
            # 实测 600285 2026:现金流量表里的 6.24 亿是 2025 年度分配
            # (2026-05 派发),当成 2026 年的分红会算出「分红率 86.81%」这种
            # 分子是去年、分母是今年的假数。
            fallback = _num(summary_in[y].get("cash_for_dividend_and_interest"))
            if fallback is not None and fallback > 0:
                dividend_total[y] = fallback
                dividend_source[y] = "cash_flow"
            else:
                dividend_total[y] = None
                dividend_source[y] = None
        else:
            # 事件源可用 → 该年确实没分红(或还没到公告节点)
            dividend_total[y] = None
            dividend_source[y] = None

        per10 = sum(
            _num(e.get("cash_per_10_shares")) or 0.0
            for e in evs
            if e.get("event_type") in _CASH_EVENT_TYPES
            and (_num(e.get("cash_per_10_shares")) or 0.0) > 0
        )
        if per10 > 0:
            dps[y] = per10 / 10.0
        elif (
            dividend_source.get(y) == "capital_change_events"
            and dividend_total.get(y)
            and shares.get(y)
        ):
            # 公告里「每 10 股派 X 元」解析不出来(实测 000423 2022 为 0),
            # 但公告披露的现金分红总额可用 → 用总额 ÷ 总股本反推每股分红。
            # 只在 events 路径反推:现金流兜底值含利息,派生出的 DPS 会被抬高。
            dps[y] = float(dividend_total[y]) / float(shares[y])
        else:
            dps[y] = None

        bonus = sum(_num(e.get("bonus_shares_per_10")) or 0.0 for e in evs)
        capitalized = sum(_num(e.get("capitalized_shares_per_10")) or 0.0 for e in evs)
        split[y] = _split_label(bonus, capitalized)
        # 送转系数:1 份老股变成 (1 + 送股/10 + 转增/10) 份新股
        split_factor[y] = 1.0 + (bonus + capitalized) / 10.0

        if any(e.get("dividend_kind") in _INTERIM_KINDS for e in evs):
            interim_years.append(y)

        # 该年度分红的**公告年份** —— 年度分配通常在次年公告实施
        # (实测 000423:2025 年度分配公告于 2026-05-18)。
        # 列出它,读者一眼能看出「哪年的分红是哪年公告的」。
        announce_year = _announcement_year(evs)
        announce_years[y] = announce_year

    has_dividend = {y: (dividend_total[y] or 0.0) > 0 for y in years}
    # 断档年份:只看**完整年度**。年中分析时当年年度分配可能还没公告
    # (只付了中期或还没到分配节点),那不是「断档」,只是「还没到」。
    gap_years = [
        _fmt_year_period(summary_in, y)
        for y in years if not has_dividend[y] and y in fy_set
    ]

    # 连续分红年限(窗口内,从最新年往前数,遇断即停)。
    # 不完整期间且还没分红的年份**跳过**而不是打断连续计数 —— 同上,
    # 「还没到分配节点」不等于「断档」。
    consecutive = 0
    for y in reversed(years):
        if has_dividend[y]:
            consecutive += 1
        elif y in fy_set:
            break
        # 非完整年度且无分红 → 跳过,继续往前数

    # ── 每股分红的「除权调整」序列 ────────────────────────────────────────────
    #
    # 送股/转增会改变「每 10 股派 X 元」的**单位**:转增后 1 份老股变成
    # (1 + 送转/10) 份新股,老口径的每股分红要除以这个系数才是新口径。
    #
    # 不调整就会得出假结论 —— 实测军信股份 301109:2024 年 10转4,
    # 2024 年每 10 股派 9.00 元(基数 563,643,459 股),2025 年每 10 股派
    # 6.53 元(基数 770,211,531 股)。两个数不是同一个单位,直接比会得出
    # 「每股分红下调 27.4%」;除权调整后(9.00 / 1.4 = 6.4286 元/10股)
    # 实际是 **+1.6%**。
    #
    # 全部年份都折算到**窗口最后一年**的股本口径(倒序累乘系数)。
    dps_adjusted: Dict[str, Optional[float]] = {}
    cum_factor = 1.0
    for y in reversed(years):
        cum_factor *= split_factor.get(y) or 1.0
        v = dps.get(y)
        dps_adjusted[y] = None if v is None else round(v / cum_factor, 6)

    # 每股分红下调年份:DPS 比相邻上年低超过 0.01 元/股(过滤解析噪音)。
    # 只在完整年度之间比 —— 2026 只有中期分配时拿它跟 2025 全年比,
    # 会得出「分红下调」的假结论。
    # 用**除权调整后**的序列比 —— 见上面的说明。
    dps_cut_years: List[str] = []
    for i, y in enumerate(years):
        if i == 0:
            continue
        prev_year = years[i - 1]
        if y not in fy_set or prev_year not in fy_set:
            continue
        cur, prev = dps_adjusted[y], dps_adjusted[prev_year]
        if cur is not None and prev is not None and cur < prev - DIVIDEND_DPS_CUT_TOLERANCE:
            dps_cut_years.append(_fmt_year_period(summary_in, y))

    # ── 逐年:支付能力 ───────────────────────────────────────────────────────
    net_profit = {y: _num(summary_in[y].get("net_profit")) for y in years}
    ocf = {y: _num(summary_in[y].get("net_cash_from_operations")) for y in years}
    capex = {y: _num(summary_in[y].get("cash_for_fixed_assets")) for y in years}
    monetary = {y: _num(summary_in[y].get("monetary_funds")) for y in years}
    financing = {y: _num(summary_in[y].get("net_cash_from_financing")) for y in years}

    payout: Dict[str, Optional[float]] = {}
    payout_with_loss_years: List[str] = []
    for y in years:
        d, np_ = dividend_total[y], net_profit[y]
        if d is None or d <= 0 or np_ is None:
            payout[y] = None
        elif np_ <= 0:
            # 亏损 / 零利润年份仍分红:分红率无意义,单独记为「亏损年份分红」
            payout[y] = None
            payout_with_loss_years.append(y)
        else:
            payout[y] = d / np_ * 100.0

    fcf: Dict[str, Optional[float]] = {}
    for y in years:
        # capex 缺失时不算 FCF —— 当成 0 会把 FCF 系统性高估
        fcf[y] = (ocf[y] - capex[y]) if ocf[y] is not None and capex[y] is not None else None

    ocf_cov = {y: _ratio(ocf[y], dividend_total[y]) for y in years}
    fcf_cov = {y: _ratio(fcf[y], dividend_total[y]) for y in years}
    cash_to_div = {y: _ratio(monetary[y], dividend_total[y]) for y in years}
    fin_to_div = {y: _ratio(financing[y], dividend_total[y]) for y in years}

    # 借钱分红嫌疑:筹资活动净流入 > 0 且 FCF 覆盖 < 1
    borrowing_years = [
        _fmt_year_period(summary_in, y) for y in years
        if has_dividend[y]
        and financing[y] is not None and financing[y] > 0
        and fcf_cov[y] is not None and fcf_cov[y] < 1
    ]

    # ── 高分红率(>100%)按现金流覆盖能力分桶 ─────────────────────────────────
    # 为什么要在 code 里分桶:「分红率 ≥ 100%」本身**不是**风险信号 ——
    # 用真实现金流高分红(比如 000423 2021-2024 分红率 96%~100%,经营现金流
    # 覆盖 1.4~6.6 倍)是优点;真正的问题是「利润不够、分红靠借或靠存量现金」。
    # 光给 LLM 两个独立列表(payout_over_100_years / coverage_below_1_years)
    # 要它自己求交集,容易漏判 —— 这里直接算好三桶:
    #   covered   : 覆盖 ≥ 1 → 现金支撑得住,可作优势
    #   uncovered : 覆盖 < 1  → 覆盖不住,才构成劣势 + 关注点
    #   unknown   : 覆盖倍数缺失 → 数据不足,不下结论(写 watch_items)
    payout_over_100_years: List[str] = []
    payout_over_100_covered: List[str] = []
    payout_over_100_uncovered: List[str] = []
    payout_over_100_unknown: List[str] = []
    for y in years:
        if payout[y] is None or payout[y] < 100.0:
            continue
        ocf_c = ocf_cov[y]
        fcf_c = fcf_cov[y]
        label = _fmt_year_period(summary_in, y)
        payout_over_100_years.append(label)
        if any(value is not None and value < 1 for value in (ocf_c, fcf_c)):
            payout_over_100_uncovered.append(label)
        elif ocf_c is None or fcf_c is None:
            payout_over_100_unknown.append(label)
        else:
            payout_over_100_covered.append(label)

    # ── 逐年:有息负债变动(亿元) ─────────────────────────────────────────────
    interest_debt: Dict[str, Optional[float]] = {}
    for y in years:
        bs = debt.get(y)
        if bs:
            i, _ni, _total, _ip, _nip = compute_debt_breakdown(bs)
            interest_debt[y] = i
        else:
            interest_debt[y] = None
    interest_debt_change: Dict[str, Optional[float]] = {}
    for idx, y in enumerate(years):
        cur = interest_debt[y]
        prev = interest_debt[years[idx - 1]] if idx > 0 else None
        interest_debt_change[y] = (
            (cur - prev) / YI if cur is not None and prev is not None else None
        )

    # 总股本始终为 FY 年度口径，不按年中报期过滤同比
    share_change = _yoy(shares, years, {y: "FY" for y in years})

    by_year = [
        {
            "年份": y,
            "报告期": _period_of(summary_in, y),
            "公告年": announce_years.get(y),
            "每股分红(元)": _r(dps[y], 4),
            "每股分红(除权调整,元)": _r(dps_adjusted[y], 4),
            "分红总额(亿元)": _r(_yi(dividend_total[y])),
            "分红率(%)": _r(payout[y]),
            "经营现金流覆盖(倍)": _r(ocf_cov[y]),
            "自由现金流覆盖(倍)": _r(fcf_cov[y]),
            "货币资金/分红(倍)": _r(cash_to_div[y]),
            "筹资净额/分红(倍)": _r(fin_to_div[y]),
            "拆股情况": split[y],
        }
        for y in years
    ]

    summary = {
        # 连续性
        "dividend_years": len([y for y in years if has_dividend[y]]),
        "gap_years": gap_years,
        "consecutive_years_in_window": consecutive,
        **_cagr_summary("dps", dps_adjusted, fy_years),
        "dps_cut_years": dps_cut_years,
        **_cagr_summary("dividend_total", dividend_total, fy_years),
        "dividend_source_by_year": dividend_source,
        "interim_dividend_years": interim_years,
        # 支付能力
        "payout_ratio_mean_pct": _r(_mean(payout.values())),
        "payout_ratio_std_pct": _r(_std(payout.values())),
        "payout_ratio_min_pct": _r(_min(payout.values())),
        "payout_ratio_max_pct": _r(_max(payout.values())),
        "payout_over_100_years": payout_over_100_years,
        # 分红率 ≥ 100% 的年份按现金流覆盖能力分桶(见上方注释):
        # covered=现金支撑得住 / uncovered=覆盖不住 / unknown=覆盖倍数缺失
        "payout_over_100_covered_years": payout_over_100_covered,
        "payout_over_100_uncovered_years": payout_over_100_uncovered,
        "payout_over_100_unknown_years": payout_over_100_unknown,
        "payout_with_loss_years": payout_with_loss_years,
        "ocf_coverage_min": _r(_min(ocf_cov.values())),
        "ocf_coverage_below_1_years": _below_labeled(ocf_cov, years, 1.0, summary_in),
        "fcf_coverage_min": _r(_min(fcf_cov.values())),
        "fcf_coverage_below_1_years": _below_labeled(fcf_cov, years, 1.0, summary_in),
        "cash_to_dividend_min": _r(_min(cash_to_div.values())),
        # 分红来源
        "financing_to_dividend_max": _r(_max(fin_to_div.values())),
        "borrowing_to_pay_dividend_years": borrowing_years,
        "interest_debt_change_yi_by_year": {
            y: _r(interest_debt_change[y]) for y in years
        },
        "share_change_pct_by_year": {y: _r(share_change[y]) for y in years},
    }

    # ── 当年分红预估(年度分配尚未公告时) ────────────────────────────────────
    estimate = _estimate_current_dividend(
        years, summary_in, events, payout, net_profit, shares,
        current_price, fy_set, dps=dps_adjusted,
    )

    return {"summary": summary, "by_year": by_year, "estimate": estimate}


# ──────────────────────────────────────────────────────────────────────────────
# 主题二:经营稳定性
# ──────────────────────────────────────────────────────────────────────────────


def compute_operating_stability(
    multi_year_summary: Dict[str, Dict[str, Any]],
    debt_by_year: Optional[Dict[str, Dict[str, Any]]] = None,
    same_period_prev: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """算「经营稳不稳定」的四组指标:盈利 / 现金流质量 / 偿债(含季度在 skill 侧)。

    Args:
        multi_year_summary: ``{year_str: {...}}``。本函数读取:
            operating_revenue / operating_costs / net_profit(归母) /
            operating_profit / financial_expenses / interest_expense_detail /
            net_cash_from_operations / cash_for_fixed_assets / total_assets /
            total_liabilities / total_equity_parent / monetary_funds。

            两处 fallback(实测 000423 / 600285 五年都缺):
            - ``total_equity_parent`` 缺失 → 用「资产总计 − 负债合计」反推权益
            - ``financial_expenses`` 缺失 → 用「营业利润 ÷ 利息费用」算利息保障倍数
        debt_by_year: ``{year_str: 合并资产负债表 dict}``,算有息负债用。
            某年缺失时,该年有息负债相关指标为 None(不用 0 冒充「没有有息负债」)。

    Returns:
        ``{"summary": {...}, "by_year": [...]}``。
    """
    summary_in = {str(k): (v or {}) for k, v in (multi_year_summary or {}).items()}
    years = _years(summary_in)
    debt = {str(k): (v or {}) for k, v in (debt_by_year or {}).items()}
    # 完整年度(FY)的年份集合 —— CAGR / 每股分红下调等**跨年比较**类指标
    # 只在完整年度之间算(拿半年数当末值会得出假增长率)。
    fy_years = _full_years(summary_in, years)
    fy_set = set(fy_years)
    # 每年实际用的报告期 —— 同比按「相同报告期」比较(2026 H1 vs 2025 H1)
    period_by_year = {y: _period_of(summary_in, y) for y in years}

    def _pick(key: str) -> Dict[str, Optional[float]]:
        return {y: _num(summary_in[y].get(key)) for y in years}

    revenue = _pick("operating_revenue")
    costs = _pick("operating_costs")
    net_profit = _pick("net_profit")
    operating_profit = _pick("operating_profit")
    financial_expenses = _pick("financial_expenses")
    interest_expense_detail = _pick("interest_expense_detail")
    ocf = _pick("net_cash_from_operations")
    capex = _pick("cash_for_fixed_assets")
    total_assets = _pick("total_assets")
    monetary = _pick("monetary_funds")
    equity_parent = _pick("total_equity_parent")
    total_liabilities_summary = _pick("total_liabilities")

    # 归母权益 fallback:PDF 解析常常漏掉「所有者权益合计」小计,
    # 但「资产总计 − 负债合计」恒等于所有者权益合计(会计恒等式)。
    # 实测 000423 2020-2024 五年 total_owners_equity 全为 NULL,
    # 用这条 fallback 才能算出 ROE。
    for y in years:
        if equity_parent[y] is None:
            ta, tl = total_assets[y], total_liabilities_summary[y]
            if ta is not None and tl is not None and ta > tl:
                equity_parent[y] = ta - tl

    # ── 盈利 ────────────────────────────────────────────────────────────────
    gross_margin: Dict[str, Optional[float]] = {}
    for y in years:
        rev, cost = revenue[y], costs[y]
        gross_margin[y] = (
            (rev - cost) / rev * 100.0
            if rev is not None and cost is not None and rev > 0
            else None
        )
    net_margin = {y: _pct(net_profit[y], revenue[y]) if (revenue[y] or 0) > 0 else None for y in years}
    roe = {
        y: _pct(net_profit[y], equity_parent[y]) if (equity_parent[y] or 0) > 0 else None
        for y in years
    }

    revenue_yoy = _yoy(revenue, years, period_by_year)
    net_profit_yoy = _yoy(net_profit, years, period_by_year)

    # 分析年(不完整期间)的同比:改用**上一年同报告期**的数作基准。
    #
    # 多年序列是「每年各取最佳期间」(2025 取 FY、2026 取 H1),上一年同报告期
    # 的数据不在序列里 → 同比算不出。但同报告期可比(H1 vs H1),
    # FY vs H1 不可比(那是上轮修掉的假暴跌)。
    if same_period_prev and years:
        _apply_same_period_yoy(
            revenue_yoy, revenue, same_period_prev, years[-1], "operating_revenue",
        )
        _apply_same_period_yoy(
            net_profit_yoy, net_profit, same_period_prev, years[-1], "net_profit",
        )

    # ── 现金流质量 ──────────────────────────────────────────────────────────
    fcf: Dict[str, Optional[float]] = {}
    for y in years:
        fcf[y] = (ocf[y] - capex[y]) if ocf[y] is not None and capex[y] is not None else None

    ocf_to_np: Dict[str, Optional[float]] = {}
    for y in years:
        # 净利 <= 0 时比值没有意义(负数会让「< 1」判定失真)
        ocf_to_np[y] = (
            _ratio(ocf[y], net_profit[y])
            if net_profit[y] is not None and net_profit[y] > 0
            else None
        )
    capex_to_revenue = {
        y: _pct(capex[y], revenue[y]) if (revenue[y] or 0) > 0 else None
        for y in years
    }

    # ── 偿债 ────────────────────────────────────────────────────────────────
    total_liab: Dict[str, Optional[float]] = {}
    interest_debt: Dict[str, Optional[float]] = {}
    interest_ratio: Dict[str, Optional[float]] = {}
    for y in years:
        bs = debt.get(y)
        if bs:
            i, _ni, total, i_pct, _ni_pct = compute_debt_breakdown(bs)
            interest_debt[y] = i
            interest_ratio[y] = i_pct
            total_liab[y] = total if total > 0 else _num(summary_in[y].get("total_liabilities"))
        else:
            interest_debt[y] = None
            interest_ratio[y] = None
            total_liab[y] = _num(summary_in[y].get("total_liabilities"))

    debt_to_asset = {
        y: _pct(total_liab[y], total_assets[y]) if (total_assets[y] or 0) > 0 else None
        for y in years
    }
    cash_to_interest_debt = {
        y: _ratio(monetary[y], interest_debt[y])
        if interest_debt[y] is not None and interest_debt[y] > 0
        else None
        for y in years
    }
    interest_coverage: Dict[str, Optional[float]] = {}
    for y in years:
        fe, op = financial_expenses[y], operating_profit[y]
        if fe is not None and fe > 0 and op is not None:
            # 财务费用口径:(营业利润 + 财务费用) ÷ 财务费用
            interest_coverage[y] = (op + fe) / fe
        elif interest_expense_detail[y] is not None and interest_expense_detail[y] > 0 and op is not None:
            # 财务费用字段缺失时退回「利息费用」口径: (营业利润 + 利息费用) ÷ 利息费用（EBIT / 利息费用）。
            ie = float(interest_expense_detail[y])
            interest_coverage[y] = (op + ie) / ie
        else:
            interest_coverage[y] = None

    by_year = [
        {
            "年份": y,
            "报告期": _period_of(summary_in, y),
            "营业收入(亿元)": _r(_yi(revenue[y])),
            "归母净利润(亿元)": _r(_yi(net_profit[y])),
            "营收YoY(%)": _r(revenue_yoy[y]),
            "净利YoY(%)": _r(net_profit_yoy[y]),
            "毛利率(%)": _r(gross_margin[y]),
            "净利率(%)": _r(net_margin[y]),
            "ROE(%)": _r(roe[y]),
            "经营现金流(亿元)": _r(_yi(ocf[y])),
            "净现比(倍)": _r(ocf_to_np[y]),
            "自由现金流(亿元)": _r(_yi(fcf[y])),
            "资本开支/营收(%)": _r(capex_to_revenue[y]),
            "资产负债率(%)": _r(debt_to_asset[y]),
            "有息负债(亿元)": _r(_yi(interest_debt[y])),
            "有息占比(%)": _r(interest_ratio[y]),
            "货币资金/有息负债(倍)": _r(cash_to_interest_debt[y]),
            "利息保障倍数(倍)": _r(interest_coverage[y]),
        }
        for y in years
    ]

    summary = {
        # 盈利
        **_cagr_summary("revenue", revenue, fy_years),
        "revenue_negative_growth_years": _below_labeled(
            revenue_yoy, years, 0.0, summary_in,
        ),
        "revenue_yoy_std_pct": _r(_std(revenue_yoy.values())),
        **_cagr_summary("net_profit", net_profit, fy_years),
        "net_profit_negative_growth_years": _below_labeled(
            net_profit_yoy, years, 0.0, summary_in,
        ),
        "net_profit_yoy_std_pct": _r(_std(net_profit_yoy.values())),
        "net_profit_loss_years": [
            _fmt_year_period(summary_in, y) for y in years
            if net_profit[y] is not None and net_profit[y] <= 0
        ],
        "gross_margin_min_pct": _r(_min(gross_margin.values())),
        "gross_margin_std_pct": _r(_std(gross_margin.values())),
        "net_margin_min_pct": _r(_min(net_margin.values())),
        "net_margin_std_pct": _r(_std(net_margin.values())),
        "roe_min_pct": _r(_min(roe.values())),
        "roe_std_pct": _r(_std(roe.values())),
        # 现金流质量
        "ocf_negative_years": [
            _fmt_year_period(summary_in, y) for y in years
            if ocf[y] is not None and ocf[y] < 0
        ],
        "ocf_to_net_profit_mean": _r(_mean(ocf_to_np.values())),
        "ocf_to_net_profit_below_1_years": _below_labeled(
            ocf_to_np, years, 1.0, summary_in,
        ),
        "fcf_negative_years": [
            _fmt_year_period(summary_in, y) for y in years
            if fcf[y] is not None and fcf[y] < 0
        ],
        "capex_to_revenue_mean_pct": _r(_mean(capex_to_revenue.values())),
        # 偿债
        "debt_to_asset_max_pct": _r(_max(debt_to_asset.values())),
        "interest_debt_ratio_max_pct": _r(_max(interest_ratio.values())),
        "cash_to_interest_debt_min": _r(_min(cash_to_interest_debt.values())),
        "interest_coverage_min": _r(_min(interest_coverage.values())),
    }

    return {"summary": summary, "by_year": by_year}


# ──────────────────────────────────────────────────────────────────────────────
# 入口
# ──────────────────────────────────────────────────────────────────────────────


def _growth_history(summary, events, shares):
    """逐笔合计公告现金，缺少对应年末股本时不跨年借用股本。"""
    annual = {}
    factor = 1.0
    for y in reversed(_full_years(summary, _years(summary))):
        row = summary[y]
        evs = events.get(y) or []
        factor *= 1 + sum(
            (_num(e.get("bonus_shares_per_10")) or 0) +
            (_num(e.get("capitalized_shares_per_10")) or 0) for e in evs
        ) / 10
        count = _num(shares.get(y))
        if not count or count <= 0:
            count = None
        cash = [e for e in evs if e.get("event_type") in _CASH_EVENT_TYPES]
        payments, totals = [], []
        for event in cash:
            per10 = _num(event.get("cash_per_10_shares"))
            amount = _num(event.get("cash_dividend_total"))
            if per10 and per10 > 0:
                payments.append(per10 / 10)
            elif amount and amount > 0 and count:
                payments.append(amount / count)
            total = _sum_dividend_from_events([event], count)
            if total:
                totals.append(total)
        # 仅有期中公告不能确认全年金额。解析出的零值也可能代表未提取到金额。
        complete = any(e.get("dividend_kind") not in _INTERIM_KINDS for e in cash)
        eps = _num(row.get("basic_eps"))
        ocf = _num(row.get("net_cash_from_operations"))
        capex = _num(row.get("cash_for_fixed_assets"))
        annual[y] = {
            "dps": sum(payments) / factor if complete and len(payments) == len(cash) else None,
            "total": sum(totals) if complete and len(totals) == len(cash) else None,
            "eps": eps / factor if eps is not None else None,
            "fcfps": (ocf - capex) / count / factor
            if count and ocf is not None and capex is not None else None,
        }
    return annual


def _compute_growth(growth_data, events, shares, fy_years):
    return compute_growth(_growth_history(growth_data, events, shares), fy_years)


def _direct_calculation(name, version, compute, *args):
    return compute(*args)


def compute_sustainability(
    multi_year_summary: Dict[str, Dict[str, Any]],
    events_by_year: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    shares_by_year: Optional[Dict[str, float]] = None,
    debt_by_year: Optional[Dict[str, Dict[str, Any]]] = None,
    current_price: Optional[float] = None,
    same_period_prev: Optional[Dict[str, Any]] = None,
    *,
    growth_summary: Optional[Dict[str, Dict[str, Any]]] = None,
    growth_shares: Optional[Dict[int, float]] = None,
    calculate=None,
) -> Dict[str, Any]:
    """两个主题一起算,返回 ``{window, dividend_sustainability, operating_stability}``。

    ``window`` 里带 ``period_by_year``(每年实际用的报告期)和
    ``partial_period_years``(不完整期间的年份)—— LLM 据此知道哪些年份
    不能当全年数据解读。

    Args:
        current_price: 当前股价(元/股),用于算「当年分红预估」的股息率。
            不给则不产出预估。
        calculate: 可选的计算缓存入口，公式变更时递增对应的版本号。
        growth_summary: 含基本每股收益和额外历史年报，仅用于分红成长比较。
        growth_shares: 实际披露的年末股本，不使用相邻年份补值。
        same_period_prev: 「上一年**同报告期**」的数据
            ({"year": "2025", "period": "H1", "operating_revenue": ..., "net_profit": ...}),
            用于给分析年(不完整期间)算**同报告期同比**。
    """
    summary_in = {str(k): (v or {}) for k, v in (multi_year_summary or {}).items()}
    years = _years(summary_in)
    period_by_year = {y: _period_of(summary_in, y) for y in years}
    fy_years = [y for y in years if period_by_year[y] in FULL_YEAR_PERIODS]
    calculate = calculate or _direct_calculation
    dividend = calculate(
        "dividend.sustainability", 1, compute_dividend_sustainability,
        multi_year_summary, events_by_year, shares_by_year, debt_by_year, current_price,
    )
    growth_data = dict(summary_in)
    for y, row in (growth_summary or {}).items():
        growth_data[y] = {**growth_data.get(y, {}), **row}
    exact_shares = growth_shares if growth_shares is not None else shares_by_year
    growth = calculate(
        "dividend.growth", 1, _compute_growth, growth_data,
        {str(k): v for k, v in (events_by_year or {}).items()},
        {str(k): v for k, v in (exact_shares or {}).items()}, fy_years,
    )
    return {
        "window": {
            "years": years,
            "year_count": len(years),
            "period_by_year": period_by_year,
            "full_year_years": fy_years,
            # 不完整期间(非 FY)的年份 —— 跨年比较类指标不包含它们
            "partial_period_years": [
                y for y in years if y not in set(fy_years)
            ],
        },
        "dividend_sustainability": {**dividend, "growth": growth},
        "operating_stability": calculate(
            "dividend.operating_stability", 1, compute_operating_stability,
            multi_year_summary, debt_by_year, same_period_prev,
        ),
    }
