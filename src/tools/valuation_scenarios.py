"""可复算的 EPS × PE 情景，日期均按交易日处理。"""
from datetime import date
from math import isfinite
from typing import Any, Mapping


def iso_date(value: Any) -> str | None:
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError:
        return None


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if isfinite(number) else None


def select_quote(history, cutoff: str | None = None) -> dict:
    """历史模式排除无日期行情。即时模式兼容旧接口的无日期收盘价。"""
    candidates = []
    for row in history:
        if not isinstance(row, dict) or (_number(row.get("close")) or 0) <= 0:
            continue
        day = iso_date(row.get("date"))
        if not day and (cutoff or row.get("date") is not None):
            continue
        if day and day > (cutoff or date.today().isoformat()):
            continue
        candidates.append({**row, "date": day})
    return max(candidates, key=lambda row: row["date"] or "", default={})


def risk_reward_ratio(current: Any, target: Any, stop: Any) -> float | None:
    price, upside, downside = map(_number, (current, target, stop))
    if None in (price, upside, downside) or not 0 <= downside < price < upside:
        return None
    ratio = (upside - price) / (price - downside)
    return round(ratio, 2) if isfinite(ratio) else None


def build_price_targets(quote: Mapping[str, Any], scenarios: Mapping[str, Any]) -> dict[str, Any]:
    cutoff = iso_date(scenarios.get("as_of"))
    historical = "as_of" in scenarios
    forecast = str(scenarios.get("forecast_period") or "").strip()
    published = iso_date(scenarios.get("assumptions_date"))
    issues = []
    if historical and (not cutoff or cutoff > date.today().isoformat()):
        issues.append("as_of 无效或晚于今天")
        quote = {}
    if historical and not forecast:
        issues.append("缺少预测期 forecast_period")
    if historical or "assumptions_date" in scenarios:
        if not published or published > (cutoff or date.today().isoformat()):
            issues.append("assumptions_date 缺失、无效或晚于估值基准日")
    periods = {k: scenarios[k] for k in ("base_forecast_period", "downside_forecast_period")
               if k in scenarios}
    if any(period != forecast for period in periods.values()):
        issues.append("两套情景须使用同一预测期")
    blocked = bool(issues)
    selected = select_quote([dict(quote)], cutoff)
    current = _number(selected.get("close"))
    unavailable = []
    if current is None:
        unavailable.append("current_price")
        issues.append("缺少有效收盘价 current_price" + ("（基准日及以前）" if historical else ""))

    assumptions = {}
    prices = {}
    for prefix, key in (("base", "target"), ("downside", "downside_price")):
        eps, pe = f"{prefix}_eps", f"{prefix}_pe"
        for field in (eps, pe):
            # 日期或预测期不合规时，模型和报告也不能读取这些假设。
            if blocked:
                assumptions[field] = None
                unavailable.append(field)
                continue
            value = _number(scenarios.get(field))
            assumptions[field] = value
            if value is None or value <= 0:
                unavailable.append(field)
                issues.append(f"{field} 缺失或无效" if value is None else f"{field} 必须为正")
        prices[key] = None
        if eps not in unavailable and pe not in unavailable:
            value = assumptions[eps] * assumptions[pe]
            if isfinite(value) and value > 0:
                prices[key] = value
            else:
                issues.append(f"{key} 超出有效范围")
                unavailable.append(key)
    ratio = risk_reward_ratio(current, prices["target"], prices["downside_price"])
    if ratio is None and not issues:
        issues.append("估值价格应满足悲观情景价 < 当前价 < 基准情景价")
    return {
        "current": current, "current_date": selected.get("date"),
        "current_source": (selected.get("source") or "market_data.pe_pb_history") if current else None,
        "method": "forecast_eps_times_pe", "forecast_period": forecast or None,
        "scenario_source": scenarios.get("source") or "valuation_scenarios",
        **periods,
        "as_of": str(scenarios["as_of"]) if historical else None,
        "assumptions_date": str(scenarios["assumptions_date"]) if "assumptions_date" in scenarios else None,
        "assumptions": assumptions, "unavailable_inputs": unavailable,
        **prices, "risk_reward_ratio": ratio,
        "risk_reward_unavailable_reason": "；".join(issues) or None,
    }


def verified_targets(prices: dict) -> dict:
    """仅从原始行情和假设复算，丢弃外部写入的目标价和比值。"""
    scenarios = dict(prices.get("assumptions") or {})
    for key in ("as_of", "assumptions_date", "forecast_period", "base_forecast_period", "downside_forecast_period"):
        if prices.get(key) is not None or (key in prices and key.endswith("_forecast_period")):
            scenarios[key] = prices[key]
    scenarios["source"] = prices.get("scenario_source")
    return build_price_targets({
        "close": prices.get("current"), "date": prices.get("current_date"),
        "source": prices.get("current_source"),
    }, scenarios)


def render_valuation(prices: dict) -> str:
    data = verified_targets(prices)
    inputs = data["assumptions"]

    def show(value):
        return "未提供" if value is None else str(value)

    lines = [
        "### 3.6 估值情景",
        "",
        f"估值基准日 {data['as_of'] or '最新可用行情'}，收盘价（元） {show(data['current'])}，"
        f"交易日 {show(data['current_date'])}，来源 {show(data['current_source'])}。",
        f"预测期 {show(data['forecast_period'])}，假设来源 {data['scenario_source']}，"
        f"假设日期 {show(data['assumptions_date'])}。",
        "",
        "| 情景 | EPS（元） | PE（倍） | EPS × PE（元） |",
        "| --- | ---: | ---: | ---: |",
    ]
    for label, prefix, key in (("基准", "base", "target"), ("悲观", "downside", "downside_price")):
        lines.append(f"| {label} | {show(inputs[prefix + '_eps'])} | {show(inputs[prefix + '_pe'])} | "
                     f"{show(data[key]) if data[key] is not None else '无法计算'} |")
    ratio = data["risk_reward_ratio"]
    lines.extend(["", "收益风险比 = （基准价 − 收盘价）÷（收盘价 − 悲观价）",
                  f"= {ratio}" if ratio is not None else f"无法计算，{data['risk_reward_unavailable_reason']}"])
    return "\n".join(lines)
