"""一次性脚本:用周期股 skill 的真实 prompt 直调 LLM,定位「Connection error」。"""
import json
import sys

from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import ChatPromptTemplate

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
from src.utils.llm_client import AIClient

CODE, YEAR, PERIOD = "600863", 2026, "Q3"
NAME = "内蒙古蒙电华能热电股份有限公司"

from src.db.db_connector import get_db  # noqa: E402
db = get_db()
financial_data = {}
for key, table in (
    ("balance_sheet", "consolidated_balance_sheet"),
    ("income_statement", "consolidated_income_statement"),
    ("cash_flow", "consolidated_cash_flow_statement"),
):
    cols = [d[0] for d in db._duckdb_conn.execute("SELECT * FROM %s LIMIT 0" % table).description]
    r = db._duckdb_conn.execute(
        "SELECT * FROM %s WHERE stock_code=? AND report_year=? AND report_period=?"
        % table, [CODE, YEAR, PERIOD]).fetchone()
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
from src.skills.cyclical.cyclical_skill import _INSTRUCTION, _USER_PROMPT  # noqa: E402

system_msg = (
    _INSTRUCTION
    + "\n\n## 公司业务信息（周期分析的起点）\n"
    + json.dumps(business, ensure_ascii=False, separators=(",", ":"))
    + "\n\n## 财务数据\n"
    + json.dumps(filter_financial_data(financial_data), ensure_ascii=False, separators=(",", ":"))
    + "\n\n## 分析指标\n"
    + json.dumps(metrics, ensure_ascii=False, separators=(",", ":"))
    + "\n\n## 多年周期指标轨迹\n"
    + json.dumps(facts, ensure_ascii=False, separators=(",", ":"))
)
user_msg = _USER_PROMPT.format(
    company_name=NAME, stock_code=CODE, report_year=YEAR, report_period=PERIOD)

ai = AIClient({"TEMPERATURE": 0.7, "MAX_TOKENS": 16384})
chain = (
    ChatPromptTemplate.from_messages([("system", "{system}"), ("user", "{user}")])
    | ai.llm | JsonOutputParser()
)
try:
    out = chain.invoke({"system": system_msg, "user": user_msg})
    print("成功,keys:", list(out)[:6])
except Exception as exc:
    print("失败:", type(exc).__name__, str(exc)[:300])
    cause = exc
    while getattr(cause, "__cause__", None) is not None:
        cause = cause.__cause__
        print("  原因:", type(cause).__name__, str(cause)[:200])
