"""一次性脚本:量周期股 skill 真实 prompt(含 get_all_financial_data)与探针版的差异。"""
import json
import sys

from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.skills.cyclical.cyclical_tools import filter_financial_data
from src.tools.db_tools import get_all_financial_data

fd = get_all_financial_data(
    company_name="内蒙古蒙电华能热电股份有限公司",
    year=2026, period="Q3", stock_code="600863",
)
s = json.dumps(filter_financial_data(fd), ensure_ascii=False, separators=(",", ":"))
print("skill 的财务数据 JSON:%d 字符" % len(s))
print("各表字段数:", {k: len(v or {}) for k, v in fd.items()})
# 探针版用的是同一份 DB 数据,但只取 3 张合并表
from src.db.db_connector import get_db  # noqa: E402
db = get_db()
manual = {}
for key, table in (
    ("balance_sheet", "consolidated_balance_sheet"),
    ("income_statement", "consolidated_income_statement"),
    ("cash_flow", "consolidated_cash_flow_statement"),
):
    cols = [d[0] for d in db._duckdb_conn.execute("SELECT * FROM %s LIMIT 0" % table).description]
    r = db._duckdb_conn.execute(
        "SELECT * FROM %s WHERE stock_code=? AND report_year=? AND report_period=?"
        % table, ["600863", 2026, "Q3"]).fetchone()
    manual[key] = dict(zip(cols, r or []))
s2 = json.dumps(filter_financial_data(manual), ensure_ascii=False, separators=(",", ":"))
print("探针版财务数据 JSON:%d 字符" % len(s2))
