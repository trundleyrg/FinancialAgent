"""计算同口径增长指标和可对齐的主营分部增量。"""
from calendar import monthrange
from datetime import date
from math import isfinite
from statistics import median
from typing import Any

from src.config import PERIOD_MONTHS

INCOME = "consolidated_income_statement"
CASH = "consolidated_cash_flow_statement"
KPI = "quarterly_financial_metrics"
SEGMENTS = "company_business_segment"
REVENUE = "operating_revenue"
PROFIT = "net_profit_attributable_to_parent"
OPERATING_CASH = "net_cash_from_operations"
FLOW_FIELDS = {REVENUE: INCOME, PROFIT: INCOME, OPERATING_CASH: CASH}
LOW_BASE_FRACTION = 0.25


def _number(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value):
        return float(value)
    return None


def _observation(
    tables: dict[str, dict[str, Any]], kpi: dict[str, Any], kpi_scope: str,
) -> tuple[dict[str, float | None], dict[str, list[dict[str, str]]]]:
    values = {}
    sources = {}
    for field, table in FLOW_FIELDS.items():
        value = _number(tables.get(table, {}).get(field))
        if value is not None:
            sources[field] = [{"table": table, "field": field}]
        else:
            value = _number(kpi.get(field))
            if value is not None:
                sources[field] = [{"table": KPI, "field": field, "scope": kpi_scope}]
        values[field] = value
    return values, sources


def _add_growth_metrics(series: list[dict[str, Any]]) -> dict[str, Any]:
    by_year = {row["year"]: row["values"] for row in series}
    for row in series:
        year = row["year"]
        values = row["values"]
        previous = by_year.get(year - 1, {})
        row["yoy_pct"] = {}
        row["base_flags"] = {}
        for field in FLOW_FIELDS:
            current, base = values[field], previous.get(field)
            change = None
            if current is not None and base is not None:
                if base > 0:
                    change = round((current - base) / base * 100, 2)
                    earlier = [
                        observations[field] for previous_year, observations in by_year.items()
                        if previous_year < year - 1 and observations[field] is not None and observations[field] > 0
                    ]
                    if earlier and base < median(earlier) * LOW_BASE_FRACTION:
                        row["base_flags"][field] = "low_positive_base"
                else:
                    row["base_flags"][field] = "nonpositive_base"
            row["yoy_pct"][field] = change

        margin, prior_margin = values["gross_margin_pct"], previous.get("gross_margin_pct")
        row["gross_margin_change_pp"] = (
            round(margin - prior_margin, 2) if margin is not None and prior_margin is not None else None
        )
        cash, prior_cash = values[OPERATING_CASH], previous.get(OPERATING_CASH)
        row["cash_flow_change"] = cash - prior_cash if cash is not None and prior_cash is not None else None
        revenue, prior_revenue = values[REVENUE], previous.get(REVENUE)
        row["revenue_growth_with_cash_improvement"] = (
            revenue > prior_revenue and cash > prior_cash
            if None not in (revenue, prior_revenue, cash, prior_cash) else None
        )

    cagr = {}
    for field in FLOW_FIELDS:
        known = [(row["year"], row["values"][field]) for row in series if row["values"][field] is not None]
        if len(known) >= 2:
            first_year, first = known[0]
            last_year, last = known[-1]
            elapsed = last_year - first_year
            cagr[field] = {
                "first_year": first_year,
                "last_year": last_year,
                "elapsed_years": elapsed,
                "pct": round(((last / first) ** (1 / elapsed) - 1) * 100, 2) if first > 0 and last >= 0 else None,
            }
        else:
            cagr[field] = None
    return cagr


def compare_segment_revenue(
    rows: list[dict[str, Any]], year: int, period: str,
) -> dict[str, Any]:
    """按报告结束日期和相同分部分类比较，不跨分类汇总。"""
    month = PERIOD_MONTHS[period]
    current = date(year, month, monthrange(year, month)[1]).isoformat()
    prior = date(year - 1, month, monthrange(year - 1, month)[1]).isoformat()
    groups: dict[str, dict[str, dict[str, Any]]] = {current: {}, prior: {}}
    duplicates: set[tuple[str, str]] = set()
    for row in rows:
        day = str(row.get("report_date"))[:10]
        category, name = row.get("segment_type"), row.get("item_name")
        if day not in groups or not category or not name:
            continue
        items = groups[day].setdefault(category, {})
        if name in items:
            duplicates.add((day, category))
        items[name] = row

    comparisons = []
    for category in sorted(groups[current].keys() | groups[prior].keys()):
        now, before = groups[current].get(category, {}), groups[prior].get(category, {})
        result = {
            "segment_type": category,
            "current_only": sorted(now.keys() - before.keys()),
            "previous_only": sorted(before.keys() - now.keys()),
            "revenue_changes": [],
        }
        result["status"] = "comparable"
        if not now or not before:
            result["status"] = "missing_comparative_period"
        elif now.keys() != before.keys() or {(current, category), (prior, category)} & duplicates:
            result["status"] = "classification_or_items_changed"
        elif any(_number(item.get("revenue")) is None for item in (*now.values(), *before.values())):
            result["status"] = "missing_revenue"
        else:
            for name in sorted(now):
                latest, previous = _number(now[name]["revenue"]), _number(before[name]["revenue"])
                result["revenue_changes"].append({
                    "item_name": name, "revenue": latest, "prior_revenue": previous,
                    "revenue_change": latest - previous,
                    "source": now[name].get("source"), "prior_source": before[name].get("source"),
                })
        comparisons.append(result)
    return {
        "table": SEGMENTS, "field": "revenue", "report_date": current, "prior_report_date": prior,
        "status": "available" if comparisons else "no_segment_disclosure",
        "comparisons": comparisons,
    }


def analyze_growth(
    reports: dict[int, dict[str, dict[str, Any]]],
    quarterly: dict[int, dict[str, dict[str, Any]]],
    h1_cost: dict[int, float],
    segments: list[dict[str, Any]],
    *,
    stock_code: str | None,
    year: int,
    period: str,
    earnings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cumulative = []
    quarter = []
    for report_year in sorted(reports.keys() | quarterly.keys()):
        tables = reports.get(report_year, {})
        scopes = quarterly.get(report_year, {})
        cumulative_scope = "YTD" if period == "Q3" else "CURRENT"
        scope_row = scopes.get(cumulative_scope) or {}
        values, sources = _observation(tables, scope_row, cumulative_scope)
        cost = _number(tables.get(INCOME, {}).get("operating_costs"))
        revenue = values[REVENUE]
        values["gross_margin_pct"] = None
        # 毛利率的营收和成本使用同一张利润表。
        if cost is not None and revenue is not None and revenue > 0 and REVENUE in sources and sources[REVENUE][0]["table"] == INCOME:
            values["gross_margin_pct"] = round((revenue - cost) / revenue * 100, 2)
            sources["gross_margin_pct"] = [
                {"table": INCOME, "field": field} for field in (REVENUE, "operating_costs")
            ]
        if tables or scope_row:
            cumulative.append({
                "year": report_year, "period": period, "scope": "cumulative", "values": values,
                "sources": sources,
                "acquisition_cash_paid": _number(tables.get(CASH, {}).get("cash_for_subsidiary_acquisition")),
            })

        current = scopes.get("CURRENT")
        if period == "Q3" and current:
            values, sources = _observation({}, current, "CURRENT")
            single_revenue = values[REVENUE]
            values["gross_margin_pct"] = None
            if cost is not None and report_year in h1_cost and single_revenue is not None and single_revenue > 0:
                single_cost = cost - h1_cost[report_year]
                values["gross_margin_pct"] = round((single_revenue - single_cost) / single_revenue * 100, 2)
                sources["gross_margin_pct"] = [
                    {"table": KPI, "field": REVENUE, "scope": "CURRENT"},
                    {"table": INCOME, "field": "operating_costs", "period": "Q3"},
                    {"table": INCOME, "field": "operating_costs", "period": "H1"},
                ]
            quarter.append({
                "year": report_year, "period": period, "scope": "single_quarter_7_to_9",
                "values": values, "sources": sources,
            })

    acquisition_years = [
        row["year"] for row in cumulative
        if row["acquisition_cash_paid"] is not None and row["acquisition_cash_paid"] > 0
    ]
    earnings_rows = (earnings or {}).get("period_evidence") or []
    comparable_earnings = {
        row["year"]: row["cash_lags_profit"]
        for row in earnings_rows
        if stock_code and row.get("stock_code") == stock_code and row.get("report_period") == period
        and row.get("year") is not None and row.get("cash_lags_profit") is not None
    }
    for row in cumulative:
        row["earnings_quality_cash_lags_profit"] = comparable_earnings.get(row["year"])
    return {
        "stock_code": stock_code,
        "report_period": period,
        "requested_year": year,
        "cumulative": {"cagr": _add_growth_metrics(cumulative), "rows": cumulative},
        "single_quarter": {"cagr": _add_growth_metrics(quarter), "rows": quarter},
        "segments": compare_segment_revenue(segments, year, period),
        "attribution": {
            "acquisition_cash_paid_years": acquisition_years,
            "acquisition_cash_source": {"table": CASH, "field": "cash_for_subsidiary_acquisition"},
            "acquisition_revenue_contribution": None,
            "price_volume_split": None,
            "review_notes": ["当前报表未单独披露量价或并购对营收的贡献，相关归因待经营披露确认。"],
        },
    }
