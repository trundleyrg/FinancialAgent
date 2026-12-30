"""基本面分析所需的费用率、运营效率与估值情景。"""
from __future__ import annotations

from typing import Any, Mapping

from src.config import DAYS_PER_YEAR
from src.tools.valuation_scenarios import build_price_targets as build_price_targets


def _number(data: Mapping[str, Any], key: str) -> float | None:
    value = data.get(key)
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _ratio(numerator: float | None, denominator: float | None, scale: float = 1.0) -> float | None:
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return round(numerator / denominator * scale, 2)


def calculate_expense_rates(income: dict[str, Any]) -> dict[str, float | None]:
    """按营业收入计算各项费用率，缺失字段保持为空。"""
    revenue = _number(income, "operating_revenue")
    return {
        name: _ratio(_number(income, field), revenue, 100)
        for name, field in (
            ("selling_expense_rate", "selling_expenses"),
            ("administrative_expense_rate", "administrative_expenses"),
            ("research_expense_rate", "research_and_development_expenses"),
            ("financial_expense_rate", "financial_expenses"),
        )
    }


def calculate_efficiency(income: dict[str, Any], balance: dict[str, Any]) -> dict[str, float | None]:
    """使用期末资产余额计算周转指标，结果仅作近似分析。"""
    revenue = _number(income, "operating_revenue")
    cost = _number(income, "operating_costs")
    assets = _number(balance, "total_assets")
    inventory = _number(balance, "inventory")
    receivable = _number(balance, "accounts_receivable")
    return {
        "asset_turnover": _ratio(revenue, assets),
        "inventory_turnover_days": _ratio(inventory, cost, DAYS_PER_YEAR),
        "receivables_turnover_days": _ratio(receivable, revenue, DAYS_PER_YEAR),
    }
