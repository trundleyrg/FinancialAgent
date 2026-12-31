"""按年读取合并报表与股本事件。"""
from pathlib import Path
from typing import Any

from src.config import DEFAULT_TREND_YEARS
from src.db import CapitalChangeEventRepository, ReportKey, StatementRepository
from src.db.db_connector import get_db
from src.skills._loader import read_skill_description
from src.tools.stock_code import normalize_stock_code

from .capital_tools import CASH, INCOME, analyze_capital, render_report

DESCRIPTION = read_skill_description(Path(__file__).with_name("SKILL.md"))


def run(
    state: dict[str, Any], llm: Any = None, *, trend_years: int = DEFAULT_TREND_YEARS,
    statement_cache: dict | None = None,
) -> dict[str, Any]:
    code, company = state.get("stock_code"), state.get("company_name")
    year = state.get("report_year")
    if (state.get("report_period") or "FY").upper() != "FY":
        return {"capital_analysis": None, "error_msg": "资本配置仅支持 FY 年报"}
    if not (code or company) or not isinstance(year, int) or year < 1 or trend_years < 1:
        return {"capital_analysis": None, "error_msg": "请提供公司、年度和正数趋势窗口"}

    db = get_db()
    statements = StatementRepository(db, task_cache=statement_cache)
    key = ReportKey(stock_code=normalize_stock_code(code) if code else None, company_name=company, period="FY")
    code = key.stock_code or statements.resolve_stock_code(key)
    if code:
        key = ReportKey(stock_code=code, period="FY")
    start = year - trend_years + 1
    cash = statements.get_multi_year_statement(key, CASH, start, year)
    income = statements.get_multi_year_statement(key, INCOME, start, year)
    events = CapitalChangeEventRepository(db).list_events(key)
    events = [e for e in events if e.get("report_year") in range(start, year + 1)]
    if not cash and not events:
        return {"capital_analysis": None, "error_msg": "窗口内无年度合并现金流量表或股本事件"}

    rows = analyze_capital(code, range(start, year + 1), cash, income, events,
                           state.get("buyback_disclosures") or [])
    return {"capital_analysis": {"rows": rows, "report": render_report(rows), "unit": "元"}}
