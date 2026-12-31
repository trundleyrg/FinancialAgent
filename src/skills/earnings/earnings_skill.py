"""盈利质量 skill 的报表读取入口。"""
from pathlib import Path
from typing import Any

from src.config import DEFAULT_TREND_YEARS, PERIOD_MONTHS
from src.db import ReportKey, StatementRepository
from src.db.db_connector import get_db
from src.graph.state import FinancialState
from src.skills._loader import read_skill_description
from src.tools.stock_code import normalize_stock_code

from .earnings_tools import BALANCE, CASH, INCOME, analyze_earnings_quality

DESCRIPTION = read_skill_description(Path(__file__).with_name("SKILL.md"))


def run(
    state: FinancialState, llm: Any = None, *, trend_years: int = DEFAULT_TREND_YEARS,
    statement_cache: dict | None = None,
) -> dict[str, Any]:
    """只读合并报表，返回可追溯的盈利质量指标。"""
    code = state.get("stock_code")
    company = state.get("company_name")
    year = state.get("report_year")
    period = (state.get("report_period") or "FY").upper()
    if not (code or company) or not year or period not in PERIOD_MONTHS or trend_years < 1:
        return {"earnings_quality_analysis": None, "error_msg": "请提供公司、有效报告期及正数趋势窗口"}

    statements = StatementRepository(get_db(), task_cache=statement_cache)
    key = ReportKey(
        stock_code=normalize_stock_code(code) if code else None, company_name=company, period=period,
    )
    start = year - trend_years + 1
    reports = {}
    for table in (INCOME, CASH):
        for report_year, row in statements.get_multi_year_statement(key, table, start, year).items():
            reports.setdefault(report_year, {})[table] = row
    balances = statements.get_multi_year_statement(key, BALANCE, start - int(period == "FY"), year)
    for report_year, row in balances.items():
        if report_year >= start:
            reports.setdefault(report_year, {})[BALANCE] = row
    if not reports:
        return {"earnings_quality_analysis": None, "error_msg": "没有可用的同报告期合并报表"}

    opening = balances
    if period != "FY":
        annual_key = ReportKey(stock_code=key.stock_code, company_name=key.company_name, period="FY")
        opening = statements.get_multi_year_statement(annual_key, BALANCE, start - 1, year - 1)

    result = analyze_earnings_quality(
        reports, opening,
        stock_code=key.stock_code or statements.resolve_stock_code(key),
        report_period=period,
    )
    result["requested_year_has_data"] = year in reports
    return {"earnings_quality_analysis": result}
