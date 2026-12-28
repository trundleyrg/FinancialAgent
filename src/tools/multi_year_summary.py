"""多年三表 → 多年指标摘要的构建(dividend / cyclical 共用)。

抽成独立模块的理由:两个 skill 都要「每年各取最佳期间」的多年序列,
而口径必须**完全一致** —— 否则测试里手搓一份字段名不同的 summary,
算出来的全是 None、断言全被跳过,变成假通过(实测踩过)。

字段语义(归母口径优先):
- ``report_period``:该年数据实际用的报告期(FY / H1 / Q3 / Q1)。
  年中分析时最后一年可能是不完整期间,跨年比较必须先看这个字段。
- ``net_profit``:归母净利润优先 —— 分红率口径 = 申报分红总额 ÷ 归母净利润
  (与年报「现金分红占归母净利润比率」同口径)。早先 net_profit 解析不出来时
  会 fallback 到归母净利,口径碰巧正确;net_profit 解析修好后若仍优先取它,
  趋势表会悄悄换成合并口径(东阿阿胶 2021: 96.86% vs 官方 96.52%)。

缺失字段一律 None(不用 0 冒充)。
"""
from __future__ import annotations

from typing import Any, Dict


def _first_present(*values):
    return next((value for value in values if value is not None), None)


def build_multi_year_summary(
    multi_year_raw: Dict[str, Any],
) -> Dict[str, Dict[str, Any]]:
    """把「多年原始三表」压成「多年指标摘要」。

    Args:
        multi_year_raw: ``get_multi_year_financial_data`` 的返回值 ——
            ``{year_str: {"consolidated_income_statement": {...}, ...}}``。

    Returns:
        ``{year_str: {字段名: 值}}``
    """
    summary: Dict[str, Dict[str, Any]] = {}
    for y, stmts in (multi_year_raw or {}).items():
        inc = stmts.get("consolidated_income_statement") or {}
        cf = stmts.get("consolidated_cash_flow_statement") or {}
        bs = stmts.get("consolidated_balance_sheet") or {}
        summary[y] = {
            "report_period": stmts.get("report_period") or "FY",
            "operating_revenue": inc.get("operating_revenue"),
            "net_profit": _first_present(inc.get("net_profit_attributable_to_parent"), inc.get("net_profit"), inc.get("total_profit")),
            "net_profit_total": inc.get("net_profit"),
            "net_cash_from_operations":
                _first_present(cf.get("net_cash_from_operations"), cf.get("operating_cash_flow")),
            "cash_for_dividend_and_interest":
                cf.get("cash_for_dividend_and_interest"),
            "total_assets": bs.get("total_assets"),
            # 盈利能力:营业成本(毛利率)、营业利润 + 财务费用(利息保障倍数)
            "operating_costs": inc.get("operating_costs"),
            "operating_profit": inc.get("operating_profit"),
            "financial_expenses": inc.get("financial_expenses"),
            # 利息费用:financial_expenses 缺失时用它算利息保障倍数
            "interest_expense_detail": inc.get("interest_expense_detail"),
            # 现金流质量:资本开支(自由现金流)、筹资净额(借钱分红信号)
            "cash_for_fixed_assets": cf.get("cash_for_fixed_assets"),
            "net_cash_from_financing": cf.get("net_cash_from_financing"),
            # 偿债:归母权益(ROE 分母)、总负债、货币资金
            "total_equity_parent": (
                _first_present(bs.get("total_equity_attributable_to_parent_company"), bs.get("total_owners_equity"))
            ),
            "total_liabilities": bs.get("total_liabilities"),
            "monetary_funds": bs.get("monetary_funds"),
            # 周期股:存货、固定资产(周转与产能相关指标)
            "inventory": bs.get("inventory"),
            "fixed_assets": bs.get("fixed_assets"),
        }
    return summary
