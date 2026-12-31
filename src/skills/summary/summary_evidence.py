"""提取本期可选分析证据。跨模块共享的原始字段只展示一次。"""
from src.graph.state import OPTIONAL_OUTPUTS
from src.skills.capital.capital_tools import CASH, FIELDS, INCOME
from src.skills.growth.growth_tools import FLOW_FIELDS, KPI, PROFIT, REVENUE
from src.tools.stock_code import normalize_stock_code

LABELS = {
    **FIELDS, REVENUE: "营业收入", PROFIT: "归母净利润", "net_profit": "合并净利润",
    "accounts_receivable": "应收账款", "inventory": "存货", "gross_margin_pct": "毛利率",
}
NAMES = {"earnings": "盈利质量", "growth": "成长质量", "capital": "资本配置"}


def collect_evidence(state: dict) -> dict:
    year = state.get("report_year")
    period = (state.get("report_period") or "FY").upper()
    code = normalize_stock_code(state["stock_code"]) if state.get("stock_code") else None
    errors = dict(state.get("optional_skill_errors") or {})
    records = {}

    def add(skill, field, value, sources, *, scope="累计", unit="元", label=None, unavailable="缺失"):
        key = (scope, field)
        item = {
            "stock_code": code, "year": year, "report_period": period, "scope": scope,
            "field": field, "label": label or LABELS[field], "unit": unit,
            "sources": list(sources), "value": value, "status": unavailable if value is None else "有效",
            "skills": [skill],
        }
        previous = records.get(key)
        if not previous:
            records[key] = item
        elif previous["value"] is None and previous["status"] == "缺失" and value is not None:
            records[key] = item
        elif previous["value"] == value or value is not None:
            previous["skills"].append(skill)
            previous["sources"].extend(src for src in sources if src not in previous["sources"])
            if previous["value"] != value:
                previous.update(value=None, status="来源冲突")

    for skill, output in OPTIONAL_OUTPUTS.items():
        data = state.get(output)
        if not data or ("optional_skills" in state and skill not in (state["optional_skills"] or [])):
            continue
        if skill == "growth":
            rows = [data] if data.get("requested_year") == year else []
        else:
            rows = [r for r in data.get("period_evidence" if skill == "earnings" else "rows", [])
                    if r.get("year") == year]
        if not rows or rows[0].get("report_period") != period or not rows[0].get("stock_code"):
            errors[skill] = "缺少本期可核对的数据"
            continue
        row = rows[0]
        code = code or row["stock_code"]
        if row["stock_code"] != code:
            errors[skill] = "股票代码不匹配"
            continue

        if skill == "earnings":
            amounts = row["amounts"]
            sources = data["sources"]
            for name in ("operating_revenue", "net_profit", "operating_cash_flow", "accounts_receivable", "inventory"):
                add(skill, sources[name]["field"], amounts[name], [sources[name]])
            basis = [sources["operating_cash_flow"], sources["net_profit"]]
            add(skill, "cash_conversion_ratio", row["cash_conversion_ratio"], basis, unit="倍",
                label="经营现金流 / 合并净利润", unavailable="不可比" if amounts["net_profit"] is not None
                and amounts["net_profit"] <= 0 else "缺失")
            add(skill, "cash_lags_profit", row["cash_lags_profit"], basis, label="利润增长且经营现金流未增长",
                unit="", unavailable="不可比")
        elif skill == "growth":
            found = False
            for group, scope in (("cumulative", "累计"), ("single_quarter", "单季")):
                for obs in data[group]["rows"]:
                    if obs["year"] != year or obs["period"] != period:
                        continue
                    found = True
                    for field, table in FLOW_FIELDS.items():
                        sources = obs["sources"].get(field) or [{"table": KPI if group == "single_quarter" else table,
                                                               "field": field}]
                        add(skill, field, obs["values"][field], sources, scope=scope)
                        flag = obs["base_flags"].get(field)
                        add(skill, field + "_yoy", obs["yoy_pct"][field], sources, scope=scope, unit="%",
                            label=LABELS[field] + "同比" + ("（低基数）" if flag == "low_positive_base" else ""),
                            unavailable="不可比" if flag == "nonpositive_base" else "缺失")
                    margin = obs["values"]["gross_margin_pct"]
                    if margin is not None:
                        add(skill, "gross_margin_pct", margin, obs["sources"]["gross_margin_pct"], scope=scope, unit="%")
            if not found:
                errors[skill] = "缺少本期增长数据"
        elif skill == "capital":
            for field, value in row[CASH].items():
                add(skill, field, value, [{"table": CASH, "field": field}])
            revenue = row[INCOME][REVENUE]
            add(skill, "capex_to_revenue_pct", row["capex_to_revenue_pct"],
                [{"table": CASH, "field": "cash_for_fixed_assets"}, {"table": INCOME, "field": REVENUE}],
                unit="%", label="资本开支 / 营业收入",
                unavailable="不可比" if revenue is not None and revenue <= 0 else "缺失")
            if row["buyback"]:
                add(skill, "buyback", row["buyback"]["amount"],
                    [{"table": row["buyback"]["source"], "field": "amount"}], label="回购实付")
    return {"records": list(records.values()), "errors": errors}
