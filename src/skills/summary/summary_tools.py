"""汇总分析使用的确定性权重与风险收益比。"""
from __future__ import annotations

from src.tools.valuation_scenarios import risk_reward_ratio as risk_reward_ratio


def analysis_weights(cycle_position: str | None) -> dict[str, float]:
    """返回周期、分红、基本面的归一化权重。"""
    weights = {"cyclical": 0.3, "dividend": 0.3, "fundamental": 0.4}
    if cycle_position in ("复苏", "复苏期"):
        weights["cyclical"] += 0.2
    elif cycle_position in ("繁荣", "繁荣期", "衰退", "衰退期"):
        weights["fundamental"] += 0.2
    total = sum(weights.values())
    return {name: round(value / total, 4) for name, value in weights.items()}
