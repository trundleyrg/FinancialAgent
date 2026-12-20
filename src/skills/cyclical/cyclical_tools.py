"""周期股 skill 专属工具:字段过滤 + 周期事实计算。

字段过滤有两个理由:
1. **去掉 created_at / updated_at** —— 它们是 datetime 对象,直接
   json.dumps 会抛「Object of type datetime is not JSON serializable」
   (实测 cyclical skill 一调用就炸)。
2. **控制 prompt 体积** —— 三表全量约 200+ 字段/张,直接塞进 system prompt
   会膨胀到 MiniMax M3.1-Flash-Preview 静默回空的量级(实测约 10K 字符触发)。
"""
from __future__ import annotations

from typing import Any, Dict

from src.tools.db_tools import strip_record_metadata

# 周期股分析真正消费的字段(与 dividend 的白名单分开维护 —— 关注点不同)。
#
# 周期股多看:存货(库存周期)、固定资产/在建工程(产能)、有息负债(下行期
# 偿债压力)、资本开支(扩张/收缩周期)、毛利率(价格位置)。
CYCLICAL_RELEVANT_FIELDS: Dict[str, list] = {
    "balance_sheet": [
        # 流动性 / 营运
        "monetary_funds", "accounts_receivable", "notes_receivable",
        "inventory", "total_current_assets", "prepayments",
        # 产能
        "fixed_assets", "construction_in_progress", "total_non_current_assets",
        "total_assets",
        # 负债与杠杆
        "short_term_borrowings", "notes_payable", "accounts_payable",
        "contract_liabilities", "total_current_liabilities",
        "long_term_borrowings", "bonds_payable",
        "non_current_liabilities_due_within_one_year",
        "lease_liabilities", "interest_payable",
        "trading_financial_liabilities", "total_non_current_liabilities",
        "total_liabilities",
        # 权益
        "total_equity_attributable_to_parent_company", "total_owners_equity",
    ],
    "income_statement": [
        "total_operating_revenue", "operating_revenue", "operating_costs",
        "total_operating_costs", "operating_profit", "total_profit",
        "net_profit", "net_profit_attributable_to_parent",
        "financial_expenses", "interest_expense_detail", "interest_income_detail",
        "selling_expenses", "administrative_expenses",
        "research_and_development_expenses", "income_tax_expense",
        "basic_eps",
    ],
    "cash_flow": [
        "net_cash_from_operations", "cash_for_fixed_assets",
        "net_cash_from_investing", "net_cash_from_financing",
        "cash_for_dividend_and_interest", "cash_for_borrowing",
        "cash_for_debt_repayment", "cash_from_capital_contribution",
    ],
}


def filter_financial_data(financial_data: Dict[str, Any]) -> Dict[str, Any]:
    """把三表数据过滤到周期股分析消费的字段。

    - 缺失的字段不写入(与 dividend 的 filter 行为一致)。
    - 值保留原样(含 None),便于 LLM 看出「这项没数据」。
    - created_at / updated_at / id 一律去掉(datetime 不可 JSON 序列化)。
    """
    clean = strip_record_metadata(financial_data or {})
    result: Dict[str, Any] = {}
    for table, fields in CYCLICAL_RELEVANT_FIELDS.items():
        raw = clean.get(table) or {}
        result[table] = {k: raw.get(k) for k in fields if k in raw}
    return result
