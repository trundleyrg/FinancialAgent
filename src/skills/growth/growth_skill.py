"""成长质量 skill 的只读数据入口。"""
from pathlib import Path
from typing import Any

from src.config import DEFAULT_TREND_YEARS, PERIOD_MONTHS
from src.db import ReportKey, StatementRepository
from src.db.db_connector import get_db
from src.db.repository import CompanyBusinessSegmentRepository
from src.skills._loader import read_skill_description
from src.tools.stock_code import normalize_stock_code

from .growth_tools import CASH, INCOME, analyze_growth

DESCRIPTION = read_skill_description(Path(__file__).with_name("SKILL.md"))


def run(
    state: dict[str, Any], llm: Any = None, *, trend_years: int = DEFAULT_TREND_YEARS,
) -> dict[str, Any]:
    """按指定报告期读取增长表现和主营分部。"""
    code, company = state.get("stock_code"), state.get("company_name")
    year = state.get("report_year")
    period = (state.get("report_period") or "FY").upper()
    if not (code or company) or not year or period not in PERIOD_MONTHS or trend_years < 1:
        return {"growth_analysis": None, "error_msg": "请提供公司、有效报告期及正数趋势窗口"}

    db = get_db()
    statements = StatementRepository(db)
    key = ReportKey(
        stock_code=normalize_stock_code(code) if code else None, company_name=company, period=period,
    )
    start = year - trend_years + 1
    reports = {}
    for table in (INCOME, CASH):
        for report_year, row in statements.get_multi_year_statement(key, table, start, year).items():
            reports.setdefault(report_year, {})[table] = row
    quarterly = {}
    if period != "FY":
        for report_year in range(start, year + 1):
            scopes = statements.get_quarterly_metrics(key.with_year(report_year))
            if any(scopes.values()):
                quarterly[report_year] = scopes
    if not reports and not quarterly:
        return {"growth_analysis": None, "error_msg": "没有可用的同报告期合并报表或季度指标"}

    h1_costs = {}
    if period == "Q3" and quarterly:
        half_year = ReportKey(stock_code=key.stock_code, company_name=key.company_name, period="H1")
        for report_year, row in statements.get_multi_year_statement(half_year, INCOME, start, year).items():
            cost = row.get("operating_costs")
            if cost is not None:
                h1_costs[report_year] = cost

    code = key.stock_code or statements.resolve_stock_code(key)
    segments = CompanyBusinessSegmentRepository(db).list_for_stock(code) if code else []
    return {"growth_analysis": analyze_growth(
        reports, quarterly, h1_costs, segments, stock_code=code, year=year, period=period,
        earnings=state.get("earnings_quality_analysis"),
    )}
