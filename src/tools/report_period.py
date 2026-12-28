"""按当前时间估计「最新一份定期报告」是年报 / 半年报 / 一季报 / 三季报。

## 为什么要有这个模块

分析一家公司时,要回答两个问题:

1. **该分析哪一年、哪一期?** —— 不能盲目取「库里最大的一期」:
   库里可能存着还没披露的报告(抓取时点不对),也可能只有很旧的数据。
   正确做法是**按当前时间**推断「现在应该已经披露了哪一期」。
2. **窗口往前取几年?** —— 以那一期所在年为结尾往前 N 年(默认 7 年)。

## A 股定期报告的披露时限

| 报告 | 所属期 | 披露时限 |
| --- | --- | --- |
| 年报 | 上一年度 | 本年 **4/30** 之前 |
| 一季报 | 本年 | 本年 **4/30** 之前 |
| 半年报 | 本年 | 本年 **8/31** 之前 |
| 三季报 | 本年 | 本年 **10/31** 之前 |

⇒ 当前时间 → 最新一份报告:

| 当前月份 | 最新一份 | (年, 报告期) |
| --- | --- | --- |
| 1-4 月 | 上一年度**年报**(与本年一季报同期披露) | (y-1, "FY") |
| 5-8 月 | 上一年度**年报**(半年报还没到 8/31) | (y-1, "FY") |
| 9-10 月 | 本年**半年报**(三季报还没到 10/31) | (y, "H1") |
| 11-12 月 | 本年**三季报** | (y, "Q3") |

估算只是**期望值** —— 库里可能还没有那一期(例如 3 月时上一年度年报还没披露齐),
所以实际选取要看库里有什么:``select_analysis_period`` 会按
「估算期 → 同年其他期 → 上一年」的顺序回退。
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

# 报告期覆盖的月份数(FY=12 / Q3=9 / H1=6 / Q1=3)
PERIOD_MONTHS: Dict[str, int] = {"FY": 12, "Q3": 9, "H1": 6, "Q1": 3}

# 同一年度内按「覆盖时间最长」排序的期次
PERIODS_BY_COVERAGE: Tuple[str, ...] = ("FY", "Q3", "H1", "Q1")

# 定期报告的披露月份(用于说明,见模块 docstring)
DISCLOSURE_MONTH: Dict[str, int] = {"FY": 4, "Q1": 4, "H1": 8, "Q3": 10}


def _now(now: Optional[datetime | date]) -> datetime:
    if isinstance(now, datetime):
        return now
    if isinstance(now, date):
        return datetime(now.year, now.month, now.day)
    return datetime.now()


def estimate_latest_report(
    now: Optional[datetime | date] = None,
) -> Tuple[int, str]:
    """当前时间点「应该已经披露」的最新一份定期报告 → (年, 报告期)。

    Args:
        now: 参照时间(默认取本机当前时间 ``datetime.now()``)。

    Returns:
        (year, period):period ∈ {'FY', 'H1', 'Q3', 'Q1'}。

    Examples:
        >>> estimate_latest_report(datetime(2026, 12, 26))
        (2026, 'Q3')
        >>> estimate_latest_report(datetime(2026, 3, 15))
        (2025, 'FY')
        >>> estimate_latest_report(datetime(2026, 9, 20))
        (2026, 'H1')
    """
    now = _now(now)
    year, month = now.year, now.month
    if month >= 11:
        return year, "Q3"        # 三季报(10/31 前披露)
    if month >= 9:
        return year, "H1"        # 半年报(8/31 前披露)
    return year - 1, "FY"        # 年报(次年 4/30 前披露)


def select_analysis_period(
    available_by_year: Dict[int, Iterable[str]],
    now: Optional[datetime | date] = None,
    *,
    max_lookback_years: int = 3,
) -> Tuple[int, str]:
    """在「库里已有的报告期」里选出该分析的那一期。

    规则:

    1. 先用 ``estimate_latest_report`` 估出年份与期次;估算的那一期在库里 → 用它;
    2. 估算年份里有数据但没有那一期 → 同年内取**覆盖时间最长**的一期
       (FY > Q3 > H1 > Q1);
    3. 估算年份整个没有数据 → 上一年(同样规则,优先 FY);
    4. 连续 ``max_lookback_years`` 年都没有 → 返回估算值(调用方走「无数据」路径)。

    Args:
        available_by_year: {年: [该年已有的报告期, ...]}。
        now: 参照时间(默认当前时间)。
        max_lookback_years: 最多往前找几年。

    Returns:
        (year, period)
    """
    est_year, est_period = estimate_latest_report(now)
    for offset in range(max(0, max_lookback_years)):
        year = est_year - offset
        periods: Set[str] = set(available_by_year.get(year) or ())
        if not periods:
            continue
        order: List[str] = []
        if offset == 0 and est_period in periods:
            order.append(est_period)
        order += [p for p in PERIODS_BY_COVERAGE if p not in order]
        for p in order:
            if p in periods:
                return year, p
    return est_year, est_period


def available_periods_by_year(
    rows: Iterable[Sequence[object]],
    *,
    year_index: int = 0,
    period_index: int = 1,
) -> Dict[int, List[str]]:
    """把 (年, 报告期) 行整理成 {年: [报告期, ...]}。

    Args:
        rows: 每行至少含 (年, 报告期) 两列。
        year_index: 年在行里的下标。
        period_index: 报告期在行里的下标。
    """
    out: Dict[int, List[str]] = {}
    for row in rows:
        if row is None or len(row) <= max(year_index, period_index):
            continue
        year, period = row[year_index], row[period_index]
        if year is None or not period:
            continue
        out.setdefault(int(year), []).append(str(period))
    return out
