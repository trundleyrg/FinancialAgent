"""在相同报告期间比较现金转化和营运资本。"""
from datetime import date
from calendar import monthrange
from math import isfinite
from typing import Any

from src.config import PERIOD_MONTHS

BALANCE = "consolidated_balance_sheet"
INCOME = "consolidated_income_statement"
CASH = "consolidated_cash_flow_statement"
FIELDS = {
    "net_profit": (INCOME, "net_profit"),
    "operating_revenue": (INCOME, "operating_revenue"),
    "operating_costs": (INCOME, "operating_costs"),
    "operating_cash_flow": (CASH, "net_cash_from_operations"),
    "accounts_receivable": (BALANCE, "accounts_receivable"),
    "inventory": (BALANCE, "inventory"),
    "investment_income": (INCOME, "investment_income"),
    "fair_value_change_income": (INCOME, "fair_value_change_income"),
    "asset_disposal_income": (INCOME, "asset_disposal_income"),
}
PROFIT_ITEMS = ("investment_income", "fair_value_change_income", "asset_disposal_income")


def _amount(row: dict[str, Any], field: str) -> float | None:
    value = row.get(field)
    if isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value):
        return float(value)
    return None


def _yoy(current: float | None, previous: float | None) -> float | None:
    if current is None or previous is None or previous <= 0:
        return None
    return round((current - previous) / previous * 100, 2)


def _turnover_days(balance, opening, flow, days):
    if balance is None or opening is None or flow is None or min(balance, opening) < 0 or flow <= 0:
        return None
    return round((balance + opening) / 2 / flow * days, 2)


def analyze_earnings_quality(
    reports: dict[int, dict[str, dict[str, Any]]],
    opening_balances: dict[int, dict[str, Any]],
    *,
    stock_code: str | None,
    report_period: str,
) -> dict[str, Any]:
    """比较按相同累计口径读取的报表，保留数据来源与缺失项。"""
    evidence = []
    cash_divergence = []
    excess_growth = []
    by_year = {}
    month = PERIOD_MONTHS[report_period]
    for year, tables in sorted(reports.items()):
        values = {key: _amount(tables.get(table, {}), field) for key, (table, field) in FIELDS.items()}
        profit, cash = values["net_profit"], values["operating_cash_flow"]
        prior = by_year.get(year - 1, {})
        previous_profit = prior.get("net_profit")
        previous_cash = prior.get("operating_cash_flow")
        cash_lags_profit = (
            None if any(v is None for v in (profit, cash, previous_profit, previous_cash))
            else profit > previous_profit and cash <= previous_cash
        )
        if cash_lags_profit:
            cash_divergence.append(year)

        change = {key: _yoy(values[key], prior.get(key)) for key in (
            "operating_revenue", "accounts_receivable", "inventory",
        )}
        revenue_change = change["operating_revenue"]
        for key in ("accounts_receivable", "inventory"):
            if change[key] is not None and revenue_change is not None and change[key] > max(0, revenue_change):
                excess_growth.append({"year": year, "field": key})

        opening = opening_balances.get(year - 1, {})
        days = (date(year, month, monthrange(year, month)[1]) - date(year, 1, 1)).days + 1
        evidence.append({
            "stock_code": stock_code,
            "year": year,
            "report_period": report_period,
            "amounts": values,
            "cash_conversion_ratio": round(cash / profit, 4)
            if profit is not None and profit > 0 and cash is not None else None,
            "cash_lags_profit": cash_lags_profit,
            "working_capital_yoy_pct": change,
            "opening_balance_year": year - 1 if opening else None,
            "opening_balances": {
                key: _amount(opening, key) for key in ("accounts_receivable", "inventory")
            },
            "receivables_days": _turnover_days(
                values["accounts_receivable"], _amount(opening, "accounts_receivable"),
                values["operating_revenue"], days,
            ),
            "inventory_days": _turnover_days(
                values["inventory"], _amount(opening, "inventory"), values["operating_costs"], days,
            ),
            "missing_fields": [key for key, value in values.items() if value is None],
        })
        by_year[year] = values

    return {
        "period_evidence": evidence,
        "sources": {
            key: {"table": table, "field": field} for key, (table, field) in FIELDS.items()
        },
        "cash_divergence_years": cash_divergence,
        "consecutive_cash_divergence_years": sorted({
            year for year in cash_divergence
            if year - 1 in cash_divergence or year + 1 in cash_divergence
        }),
        "working_capital_outgrowth": excess_growth,
        "profit_comparability_items": {
            field: [year for year, values in by_year.items() if values[field] not in (None, 0)]
            for field in PROFIT_ITEMS
        },
        "review_notes": [
            "利润可比性项目需结合财报附注判断持续性，当前只列出原始金额和出现年份。",
            "周转天数使用上年 FY 期末余额作为期初。缺少原始输入或上年同期时，相关指标留空。",
        ],
    }
