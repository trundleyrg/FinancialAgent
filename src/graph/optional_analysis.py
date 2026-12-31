"""两条分析流程共用的可选财报分析节点。"""
import logging

from src.graph.state import OPTIONAL_OUTPUTS, FinancialState


def run_optional_analysis(state: FinancialState) -> dict:
    updates = {}
    actual = next((result["report_period"] for key in ("fundamental_analysis", "dividend_analysis", "cyclical_analysis")
                   if (result := state.get(key)) and result.get("report_period")), None)
    if actual and actual != state.get("report_period"):
        updates["report_period"] = actual
    requested = state.get("optional_skills") or []
    if not requested:
        return updates
    if not isinstance(requested, (list, tuple)) or any(name not in OPTIONAL_OUTPUTS for name in requested):
        raise ValueError("optional_skills 请使用 earnings、growth、capital 组成的列表")

    from src.skills import run_skill

    errors = {}
    statement_cache = {}
    for name, field in OPTIONAL_OUTPUTS.items():
        if name not in requested:
            continue
        try:
            delta = run_skill(name, {**state, **updates}, llm=None, statement_cache=statement_cache)
            updates[field] = delta.get(field)
            if updates[field] is None:
                errors[name] = delta.get("error_msg") or "无可用数据"
        except Exception:
            logging.getLogger("Graph").exception("可选分析失败 %s", name)
            updates[field] = None
            errors[name] = "分析失败，请检查日志"
    return {**updates, "optional_skill_errors": errors}
