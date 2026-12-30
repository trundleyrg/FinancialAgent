"""一次性脚本:量一下周期股 skill 的 prompt 体积(排查 LLM「Connection error」)。"""
import json
import sys

from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.skills.cyclical.cyclical_business import build_business_context
from src.skills.cyclical.cyclical_facts import compute_cyclical_facts
from src.skills.cyclical.cyclical_tools import filter_financial_data
from src.tools.multi_year_summary import build_multi_year_summary
from src.tools.db_tools import get_multi_year_financial_data
from src.tools.calculation_tools import (
    calculate_cyclical_metrics,
    calculate_liquidity,
    calculate_profitability,
    calculate_solvency,
)
from src.tools.market_data_tool import get_stock_market_data

CODE = "600863"
YEAR, PERIOD = 2026, "Q3"
NAME = "内蒙古蒙电华能热电股份有限公司"

financial_data = {
    "balance_sheet": {}, "income_statement": {}, "cash_flow": {},
}
from src.db.db_connector import get_db  # noqa: E402
db = get_db()
for key, table in (
    ("balance_sheet", "consolidated_balance_sheet"),
    ("income_statement", "consolidated_income_statement"),
    ("cash_flow", "consolidated_cash_flow_statement"),
):
    r = db._duckdb_conn.execute(
        "SELECT * FROM %s WHERE stock_code=? AND report_year=? AND report_period=?"
        % table, [CODE, YEAR, PERIOD]).fetchone()
    cols = [d[0] for d in db._duckdb_conn.execute("SELECT * FROM %s LIMIT 0" % table).description]
    financial_data[key] = dict(zip(cols, r or []))

business = build_business_context(CODE)
multi_raw = get_multi_year_financial_data(
    company_name=NAME, start_year=YEAR - 6, end_year=YEAR,
    period=PERIOD, stock_code=CODE,
)
summary = build_multi_year_summary(multi_raw)
facts = compute_cyclical_facts(summary)
metrics = {
    "profitability": calculate_profitability(financial_data["income_statement"], financial_data["balance_sheet"]),
    "liquidity": calculate_liquidity(financial_data["balance_sheet"]),
    "solvency": calculate_solvency(financial_data["balance_sheet"], financial_data["income_statement"]),
    "cyclical_metrics": calculate_cyclical_metrics(
        financial_data["balance_sheet"], financial_data["income_statement"], financial_data["cash_flow"]),
    "market_valuation": {},
}

parts = {
    "业务信息": json.dumps(business, ensure_ascii=False, separators=(",", ":")),
    "财务数据": json.dumps(filter_financial_data(financial_data), ensure_ascii=False, separators=(",", ":")),
    "分析指标": json.dumps(metrics, ensure_ascii=False, separators=(",", ":")),
    "多年周期指标": json.dumps(facts, ensure_ascii=False, separators=(",", ":")),
}
total = 0
for k, v in parts.items():
    print("%-12s %8d 字符" % (k, len(v)))
    total += len(v)
print("合计(不含 SKILL.md 指令):%d 字符" % total)
try:
    from src.skills.cyclical.cyclical_skill import _INSTRUCTION
    print("SKILL.md 指令:%d 字符" % len(_INSTRUCTION))
    print("整条 system_msg ≈ %d 字符" % (total + len(_INSTRUCTION)))
except Exception as exc:
    print("取指令长度失败:", exc)
