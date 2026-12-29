"""基本面分析所需的费用率、运营效率与估值情景。"""
from __future__ import annotations

from math import isfinite
from typing import Any, Mapping

from src.config import DAYS_PER_YEAR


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


def build_price_targets(
    quote: Mapping[str, Any], scenarios: Mapping[str, Any],
) -> dict[str, Any]:
    """使用行情收盘价和同一预测期的两组 EPS、PE 假设生成估值情景。"""
    def positive_number(data: Mapping[str, Any], key: str) -> float | None:
        number = _number(data, key)
        return number if number is not None and isfinite(number) and number > 0 else None

    current = positive_number(quote, "close")
    assumptions = {
        key: positive_number(scenarios, key)
        for key in ("base_eps", "base_pe", "downside_eps", "downside_pe")
    }
    unavailable = ["current_price"] if current is None else []
    prices = {}
    for prefix, price_key in (("base", "target"), ("downside", "downside_price")):
        eps_key, pe_key = f"{prefix}_eps", f"{prefix}_pe"
        eps, pe = assumptions[eps_key], assumptions[pe_key]
        if eps is None or pe is None:
            unavailable.extend(key for key in (eps_key, pe_key) if assumptions[key] is None)
            prices[price_key] = None
        else:
            price = eps * pe
            prices[price_key] = price if isfinite(price) else None
            if prices[price_key] is None:
                unavailable.append(price_key)

    return {
        "current": current,
        "current_source": (quote.get("source") or "market_data.pe_pb_history") if current else None,
        **prices,
        "method": "forecast_eps_times_pe",
        "scenario_source": scenarios.get("source") or "valuation_scenarios",
        "assumptions": assumptions,
        "unavailable_inputs": unavailable,
    }
