"""周期股的多年事实指标 —— 周期分析看的是**轨迹**,不是单点。

单期指标(当期毛利率、当期存货周转)说明不了周期位置:毛利率高可能是
周期顶部也可能是底部。要判断位置,得看它在历史序列里的位置,以及
库存、CAPEX、资产周转的方向。

输出结构与 dividend 的 facts 对齐::

    {
      "window": {"years", "period_by_year", "full_year_years", "partial_period_years"},
      "cycle_metrics": {
          "summary": {...},    # 最新值 / 极值 / 波动 / 位置
          "by_year": [...],    # 逐年一行(报告的表)
      },
    }

**报告期口径**是这里最容易出错的地方:三表里 H1 是 1-6 月累计、FY 是
1-12 月累计。存货周转天数若直接用「当期营业成本 × 365」,半年数据会算成
全年口径的两倍 —— 必须按覆盖月数年化(见 ``_annualize``)。
"""
from __future__ import annotations

from src.config import DAYS_PER_YEAR, MIN_CYCLE_EARNINGS_YEARS

from typing import Any, Dict, List, Optional

# 报告期 → 覆盖月数(与 dividend._PERIOD_MONTHS 同口径)
_PERIOD_MONTHS = {"FY": 12, "H1": 6, "Q3": 9, "Q1": 3}

_FULL_YEAR_PERIODS = ("FY", "")


def _num(v: Any) -> Optional[float]:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f != f else f


def _r(v: Optional[float], n: int = 2) -> Optional[float]:
    return None if v is None else round(v, n)


def _period_of(summary_in: Dict[str, Any], year: str) -> str:
    return str((summary_in.get(year) or {}).get("report_period") or "FY").upper()


def _months(period: str) -> int:
    return _PERIOD_MONTHS.get(period, 12)


def _annualize(amount: Optional[float], period: str) -> Optional[float]:
    """把期间累计额年化到 12 个月。

    H1 的营收/成本 × 2 = 全年口径;FY 不变。用于让不同报告期的
    比率型指标(周转天数、总资产周转率)可比。
    """
    if amount is None:
        return None
    m = _months(period)
    if m <= 0 or m == 12:
        return amount
    return amount * 12.0 / m


def compute_cyclical_facts(
    multi_year_summary: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """算周期股的多年事实指标。

    Args:
        multi_year_summary: ``{year_str: {"report_period", "operating_revenue",
            "operating_costs", "net_profit", "net_cash_from_operations",
            "cash_for_fixed_assets", "inventory", "fixed_assets",
            "total_assets", ...}}`` —— skill 从多年三表拼出的扁平摘要。

    Returns:
        ``{"window": {...}, "cycle_metrics": {"summary": {...}, "by_year": [...]}}``
    """
    summary_in = {str(k): (v or {}) for k, v in (multi_year_summary or {}).items()}
    years = sorted(summary_in.keys(), key=lambda y: int(y) if y.isdigit() else 0)
    period_by_year = {y: _period_of(summary_in, y) for y in years}
    full_years = [y for y in years if period_by_year[y] in _FULL_YEAR_PERIODS]

    def g(y: str, key: str) -> Optional[float]:
        return _num(summary_in[y].get(key))

    by_year: List[Dict[str, Any]] = []
    for y in years:
        p = period_by_year[y]
        rev = g(y, "operating_revenue")
        cost = g(y, "operating_costs")
        np_ = g(y, "net_profit")
        ocf = g(y, "net_cash_from_operations")
        capex = g(y, "cash_for_fixed_assets")
        inv = g(y, "inventory")
        fa = g(y, "fixed_assets")
        ta = g(y, "total_assets")

        rev_a = _annualize(rev, p)
        cost_a = _annualize(cost, p)

        gross_margin = (
            (rev - cost) / rev * 100
            if rev is not None and cost is not None and rev > 0 else None
        )
        net_margin = (
            np_ / rev * 100 if np_ is not None and rev and rev > 0 else None
        )
        # 存货周转天数:用**年化**营业成本,否则半年数据会算成全年口径的两倍
        inv_days = (
            inv / cost_a * DAYS_PER_YEAR
            if inv is not None and cost_a and cost_a > 0 else None
        )
        # 总资产周转率(简化:年化营收 / 总资产)
        asset_turnover = (
            rev_a / ta if rev_a is not None and ta and ta > 0 else None
        )
        fa_turnover = (
            rev_a / fa if rev_a is not None and fa and fa > 0 else None
        )
        cash_health = (
            ocf / np_ if ocf is not None and np_ and np_ > 0 else None
        )
        capex_intensity = (
            capex / rev * 100 if capex is not None and rev and rev > 0 else None
        )
        capex_level = None
        if capex_intensity is not None:
            capex_level = (
                "high" if capex_intensity > 10
                else ("medium" if capex_intensity > 5 else "low")
            )

        by_year.append({
            "年份": y,
            "报告期": p,
            "营业收入(亿元)": _r(rev / 1e8) if rev is not None else None,
            "归母净利润(亿元)": _r(np_ / 1e8) if np_ is not None else None,
            "毛利率(%)": _r(gross_margin),
            "净利率(%)": _r(net_margin),
            "存货周转天数": _r(inv_days),
            "总资产周转率(次)": _r(asset_turnover),
            "固定资产周转率(次)": _r(fa_turnover),
            "现金流健康度(倍)": _r(cash_health),
            "资本开支/营收(%)": _r(capex_intensity),
            "资本开支强度": capex_level,
        })

    # ── 汇总:最新值 + 极值 + 波动 + 「在历史上的位置」──
    def col(name: str) -> List[Optional[float]]:
        return [row[name] for row in by_year]

    gm = col("毛利率(%)")
    inv_days_col = col("存货周转天数")
    latest = by_year[-1] if by_year else {}

    gm_vals = [v for v in gm if v is not None]
    latest_gm = gm[-1] if gm else None
    gm_max = max(gm_vals) if gm_vals else None
    gm_min = min(gm_vals) if gm_vals else None
    # 毛利率在历史序列中的位置(0-100,越大=越接近历史高位)
    gm_position = None
    if latest_gm is not None and gm_max is not None and gm_min is not None and gm_max > gm_min:
        gm_position = (latest_gm - gm_min) / (gm_max - gm_min) * 100

    summary: Dict[str, Any] = {
        "最新年份": latest.get("年份"),
        "最新报告期": latest.get("报告期"),
        "毛利率(%)": latest.get("毛利率(%)"),
        "毛利率历史最高(%)": _r(gm_max),
        "毛利率历史最低(%)": _r(gm_min),
        "毛利率历史位置(%)": _r(gm_position),
        "存货周转天数": latest.get("存货周转天数"),
        "存货周转天数最高": _r(
            max([v for v in inv_days_col if v is not None]) if any(
                v is not None for v in inv_days_col) else None
        ),
        "存货周转天数最低": _r(
            min([v for v in inv_days_col if v is not None]) if any(
                v is not None for v in inv_days_col) else None
        ),
        "资本开支/营收(%)": latest.get("资本开支/营收(%)"),
        "资本开支强度": latest.get("资本开支强度"),
        "总资产周转率(次)": latest.get("总资产周转率(次)"),
        "现金流健康度(倍)": latest.get("现金流健康度(倍)"),
    }

    return {
        "window": {
            "years": years,
            "year_count": len(years),
            "period_by_year": period_by_year,
            "full_year_years": full_years,
            "partial_period_years": [y for y in years if y not in full_years],
        },
        "cycle_metrics": {"summary": summary, "by_year": by_year},
    }



def compute_cycle_valuation(
    market_cap: Any, summary: Dict[str, Any], replacement_asset_cost: Any = None,
    price_index: Dict[str, float] | None = None,
    base_year: str | None = None,
) -> Dict[str, Any]:
    """计算名义周期市盈率和基于独立重置成本的市值比。"""
    cap = _num(market_cap)
    annual = {
        year: profit
        for year, row in summary.items()
        if _period_of(summary, year) == "FY"
        and (profit := _num(row.get("net_profit"))) is not None
    }
    earnings = list(annual.values())
    average = sum(earnings) / len(earnings) if earnings else None
    replacement = _num(replacement_asset_cost)
    cape = None
    if cap and cap > 0 and price_index and base_year and len(annual) >= MIN_CYCLE_EARNINGS_YEARS:
        base = _num(price_index.get(base_year))
        indexes = {year: _num(price_index.get(year)) for year in annual}
        if base and base > 0 and all(index and index > 0 for index in indexes.values()):
            adjusted = sum(profit * base / indexes[year] for year, profit in annual.items())
            if adjusted > 0:
                cape = round(cap * len(annual) / adjusted, 2)
    return {
        "cape": cape,
        "nominal_cycle_pe": round(cap / average, 2)
        if cap and cap > 0 and len(earnings) >= MIN_CYCLE_EARNINGS_YEARS and average and average > 0 else None,
        "annual_earnings_count": len(earnings),
        "market_cap_to_replacement_cost": round(cap / replacement, 2)
        if cap and cap > 0 and replacement and replacement > 0 else None,
    }
