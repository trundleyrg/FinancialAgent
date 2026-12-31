"""基本面分析 skill。"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict

from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import ChatPromptTemplate

from src.graph.state import FinancialState
from src.skills._loader import read_skill_description
from src.skills.fundamental.fundamental_tools import (
    build_price_targets,
    calculate_efficiency,
    calculate_expense_rates,
)
from src.tools.calculation_tools import (
    calculate_growth,
    calculate_liquidity,
    calculate_profitability,
    calculate_solvency,
)
from src.tools.db_tools import get_all_financial_data
from src.tools.market_data_tool import get_stock_market_data
from src.tools.skill_result_writer import save_skill_result
from src.tools.stock_daily_price_fetcher import load_daily_prices
from src.tools.valuation_fetcher import load_valuation_history
from src.tools.valuation_scenarios import iso_date, select_quote

logger = logging.getLogger("Skills.Fundamental")

SKILL_DIR = Path(__file__).parent

_INSTRUCTION = SKILL_DIR.joinpath("SKILL.md").read_text(encoding="utf-8")
_USER_PROMPT = (
    "公司名称：{company_name}\n"
    "股票代码：{stock_code}\n"
    "报告期：{report_year}年 {report_period}\n"
    "\n请基于以上信息与下方财务/分析指标，给出详细的基本面分析报告。"
)

DESCRIPTION = read_skill_description(SKILL_DIR / "SKILL.md")


def _valuation_quote(code, scenarios):
    if not code:
        return {}
    if "as_of" in scenarios:
        cutoff = iso_date(scenarios["as_of"])
        if not cutoff:
            return {}
        snapshots = load_valuation_history(code, end_date=cutoff)
        return select_quote([{
            "date": row["snapshot_date"], "close": row.get("close_price"),
            "pe": row.get("pe_ratio"), "pb": row.get("pb_ratio"),
            "market_cap": row.get("total_market_cap"),
            "source": row.get("source") or "stock_market_snapshot",
        } for row in snapshots], cutoff)

    history = (get_stock_market_data(code) or {}).get("pe_pb_history") or []
    # 行情聚合器的日线回退行可能沿用快照日期，改用真实交易日。
    daily = next((row for row in history if isinstance(row, dict)
                  and row.get("source") == "db:stock_daily_price"), None)
    if daily:
        history = [row for row in history if row is not daily]
        for row in reversed(load_daily_prices(code)):
            if row.get("close_price") is not None:
                history.append({**daily, "date": row["trade_date"], "close": row["close_price"]})
                break
    return select_quote(history)


def run(state: FinancialState, llm) -> Dict[str, Any]:
    """基本面分析 skill；返回 state delta。

    字段语义与原 `create_fundamental_analysis(llm)` 节点保持一致：
    - 成功：`{"fundamental_analysis": <dict>}`
    - 失败：`{"fundamental_analysis": None, "error_msg": "..."}`
    """
    company_name = state.get("company_name")
    stock_code = state.get("stock_code")
    report_year = state.get("report_year")
    requested_period = report_period = (state.get("report_period") or "FY").upper()

    if not company_name or not report_year:
        logger.error("缺少公司信息，无法进行基本面分析")
        return {"fundamental_analysis": None, "error_msg": "缺少公司信息"}

    logger.info(
        "开始基本面分析: %s (%s) %s %s",
        company_name, stock_code, report_year, report_period,
    )

    try:
        # 1. 获取财务数据
        financial_data = get_all_financial_data(
            company_name=company_name,
            stock_code=stock_code,
            year=report_year,
            period=report_period,
        )

        balance_sheet = financial_data.get("balance_sheet") or {}
        income_statement = financial_data.get("income_statement") or {}
        report_period = income_statement.get("report_period") or requested_period

        # 2. 计算分析指标
        profitability = calculate_profitability(income_statement, balance_sheet)
        liquidity = calculate_liquidity(balance_sheet)
        solvency = calculate_solvency(balance_sheet, income_statement)

        # 获取上年数据用于同比增长率计算
        previous_data = get_all_financial_data(
            company_name=company_name,
            stock_code=stock_code,
            year=report_year - 1, allow_fallback=False,
            period=report_period,
        )
        growth = calculate_growth(
            financial_data, previous_data if any(previous_data.values()) else None,
        )

        scenarios = state.get("valuation_scenarios") or {}
        try:
            quote = _valuation_quote(stock_code, scenarios)
        except Exception as exc:
            logger.warning("估值行情读取失败 %s: %s", stock_code, exc)
            quote = {}
        price_targets = build_price_targets(quote, scenarios)
        if price_targets["current"] is None:
            quote = {}
        analysis_metrics = {
            "price_targets": price_targets,
            "profitability": {**profitability, **calculate_expense_rates(income_statement)},
            "efficiency": calculate_efficiency(income_statement, balance_sheet),
            "liquidity": liquidity,
            "solvency": solvency,
            "growth": growth,
            "market_valuation": {
                "pe_ratio": quote.get("pe"),
                "pb_ratio": quote.get("pb"),
                "current_price": price_targets["current"],
                "market_cap": quote.get("market_cap"),
            },
        }

        # 4. 拼装 prompt（通过占位符注入，避免 JSON 花括号被当成模板变量）
        system_msg = (
            _INSTRUCTION
            + "\n\n## 财务数据\n"
            + json.dumps(financial_data, ensure_ascii=False, indent=2, default=str)
            + "\n\n## 分析指标\n"
            + json.dumps(analysis_metrics, ensure_ascii=False, indent=2, default=str)
        )
        user_msg = _USER_PROMPT.format(
            company_name=company_name,
            stock_code=stock_code or "未知",
            report_year=report_year,
            report_period=report_period or "未知",
        )

        # 5. 调用 LLM（JSON 输出）
        chain = (
            ChatPromptTemplate.from_messages([("system", "{system}"), ("user", "{user}")])
            | llm | JsonOutputParser()
        )
        result = chain.invoke({"system": system_msg, "user": user_msg})
        result.update(report_year=report_year, report_period=report_period, requested_period=requested_period)
        result["growth"] = growth
        result["price_targets"] = price_targets
        for field in ("risk_reward_ratio", "risk_reward_unavailable_reason"):
            result[field] = price_targets[field]

        logger.info(
            "基本面分析完成: %s, 评级: %s",
            company_name, result.get("investment_rating", "UNKNOWN"),
        )

        # 持久化到 skill_analysis_results（失败仅日志，不影响返回）
        save_skill_result(
            "fundamental", {**state, "report_period": report_period}, result,
            input_context={
                "financial_data": financial_data,
                "analysis_metrics": analysis_metrics,
            },
        )

        return {"fundamental_analysis": result}

    except Exception as e:
        logger.error("基本面分析失败: %s", e)
        return {
            "fundamental_analysis": None,
            "error_msg": f"基本面分析失败: {e}",
        }
