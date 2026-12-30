"""年度资本配置证据与资金表。"""
from math import isfinite

CASH = "consolidated_cash_flow_statement"
INCOME = "consolidated_income_statement"
FIELDS = {
    "net_cash_from_operations": "经营现金流净额",
    "cash_from_fixed_asset_disposal": "处置长期资产收现净额",
    "cash_from_subsidiary_disposal": "处置子公司等收现净额",
    "cash_from_investment_disposal": "收回投资",
    "cash_from_capital_contribution": "吸收投资",
    "cash_from_borrowing": "取得借款",
    "cash_for_fixed_assets": "购建长期资产",
    "cash_for_subsidiary_acquisition": "取得子公司等支付净额",
    "cash_for_investments": "投资支付",
    "cash_for_debt_repayment": "偿还债务",
    "cash_for_dividend_and_interest": "分配股利、利润或偿付利息支付的现金",
}


def _amount(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value):
        return value
    return None


def _event(record):
    event = {k: record.get(k) for k in (
        "event_type", "dividend_kind", "status", "source", "scheme_description",
        "cash_per_10_shares", "bonus_shares_per_10", "capitalized_shares_per_10", "allotment_shares",
    )}
    for field in ("event_date", "payment_date"):
        event[field] = str(record[field]) if record.get(field) else None
    event["cash_dividend_total"] = _amount(record.get("cash_dividend_total"))
    return event


def analyze_capital(code, years, cash, income, events, disclosures):
    rows = []
    for year in years:
        flows = {field: _amount(cash.get(year, {}).get(field)) for field in FIELDS}
        capex = flows["cash_for_fixed_assets"]
        revenue = _amount(income.get(year, {}).get("operating_revenue"))
        intensity = 100 * capex / revenue if capex is not None and revenue and revenue > 0 else None
        next_cash = None
        if year + 1 in years:
            next_cash = _amount(cash.get(year + 1, {}).get("net_cash_from_operations"))
        annual = [_event(e) for e in events if e["report_year"] == year]
        dividends = [e for e in annual if e["event_type"] == "cash_dividend"
                     or e["cash_dividend_total"] is not None or (e["cash_per_10_shares"] or 0) > 0]
        matches = [d for d in disclosures if code and d.get("stock_code") == code
                   and d.get("report_year") == year]
        buyback = None
        gaps = [field for field, value in flows.items() if value is None]
        if len(matches) == 1:
            amount = _amount(matches[0].get("amount"))
            source = matches[0].get("source")
            if amount is not None and amount >= 0 and isinstance(source, str) and source.strip():
                buyback = {"amount": amount, "source": source}
        if buyback is None:
            gaps.append("buyback_conflict" if len(matches) > 1 else "buyback_disclosure")
        if not annual:
            gaps.append("capital_change_events")
        if not dividends or any(e["cash_dividend_total"] is None for e in dividends):
            gaps.append("cash_dividend_total")
        if intensity is None:
            gaps.append("capex_to_revenue_pct")
        if next_cash is None:
            gaps.append("next_year_operating_cash")
        rows.append({
            "stock_code": code, "year": year, "report_period": "FY",
            CASH: flows, INCOME: {"operating_revenue": revenue},
            "capital_change_events": annual, "buyback": buyback,
            "dividend_announcements": dividends, "capex_to_revenue_pct": intensity,
            "next_year_operating_cash": next_cash, "gaps": gaps,
        })
    return rows


def _fmt(value):
    return "缺" if value is None else f"{value:,.2f}"


def render_report(rows):
    lines = [
        "### 年度资金来源与用途（元）",
        "| 项目 | " + " | ".join(str(row["year"]) for row in rows) + " |",
        "| --- |" + " ---: |" * len(rows),
    ]

    def add(label, cell):
        lines.append(f"| {label} | " + " | ".join(cell(row) for row in rows) + " |")

    for field, label in FIELDS.items():
        add(label, lambda row: _fmt(row[CASH][field]))
    add("公告分红（按利润归属年逐笔列示）", lambda row: "、".join(
        _fmt(e["cash_dividend_total"]) for e in row["dividend_announcements"]) or "缺")
    if any(row["buyback"] for row in rows):
        add("独立披露的回购支付", lambda row: _fmt((row["buyback"] or {}).get("amount")))
    add("资本开支 / 营业收入（%）", lambda row: _fmt(row["capex_to_revenue_pct"]))
    add("次年经营现金流净额（窗口内）", lambda row: _fmt(row["next_year_operating_cash"]))
    lines.extend([
        "", "缺表示无可用数据或无法计算。公告分红与当期股利、利润或利息合并支付分列，不加总。",
        "股本事件、公告状态、支付日期及回购出处见年度明细。回购缺少独立披露或记录冲突时留空。",
        "次年经营现金流仅供对照。项目投产时间及维持性、扩张性开支划分待核查。",
    ])
    return "\n".join(lines)
