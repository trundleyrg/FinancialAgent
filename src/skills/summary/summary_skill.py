"""投资建议汇总 skill。"""
from __future__ import annotations

import json
import logging
from uuid import uuid4
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import ChatPromptTemplate

from src.graph.state import FinancialState
from src.skills._loader import read_skill_description
from src.skills.summary.summary_evidence import collect_evidence
from src.skills.summary.summary_tools import analysis_weights
from src.tools.valuation_scenarios import verified_targets
from src.tools.skill_result_writer import save_skill_result

logger = logging.getLogger("Skills.Summary")

SKILL_DIR = Path(__file__).parent

_INSTRUCTION = SKILL_DIR.joinpath("SKILL.md").read_text(encoding="utf-8")
_USER_PROMPT = (
    "公司名称：{company_name}\n"
    "股票代码：{stock_code}\n"
    "报告期：{report_year}年 {report_period}\n"
    "\n请结合周期股分析、股息/红利股分析与基本面分析的结果，给出综合的投资建议。"
)

DESCRIPTION = read_skill_description(SKILL_DIR / "SKILL.md")


def run(state: FinancialState, llm) -> Dict[str, Any]:
    """投资建议汇总 skill；返回 state delta。

    字段语义与原 `create_summary_agent(llm)` 节点保持一致：
    - 成功：`{"summary": <dict>, "status": "completed"}`
    - 失败：`{"summary": None, "error_msg": "..."}`
    """
    company_name = state.get("company_name")
    stock_code = state.get("stock_code")
    report_year = state.get("report_year")
    report_period = state.get("report_period")

    # 读取三方面的分析结果
    cyclical_analysis = state.get("cyclical_analysis")
    dividend_analysis = state.get("dividend_analysis")
    fundamental_analysis = state.get("fundamental_analysis")

    errors = state.get("analysis_errors") or {}
    evidence = collect_evidence(state)
    if not any([cyclical_analysis, dividend_analysis, fundamental_analysis, evidence["records"]]):
        logger.error("缺少前置分析结果，无法进行总结")
        return {
            "summary": None,
            "error_msg": "缺少前置分析结果",
        }

    logger.info("开始总结分析: %s (%s)", company_name, stock_code)

    try:
        weights = analysis_weights((cyclical_analysis or {}).get("cycle_position"))
        prices = verified_targets((fundamental_analysis or {}).get("price_targets") or {})
        valuation = {key: prices[key] for key in ("risk_reward_ratio", "risk_reward_unavailable_reason")}
        if fundamental_analysis:
            fundamental_analysis = {**fundamental_analysis, "price_targets": prices, **valuation}

        # 1. 拼装 prompt（通过占位符注入，避免 JSON 花括号被当成模板变量）
        system_msg = (
            _INSTRUCTION
            + "\n\n## 计算口径\n"
            + json.dumps({"analysis_weights": weights, **valuation}, ensure_ascii=False)
            + "\n\n## 周期股分析结果\n"
            + json.dumps(cyclical_analysis or {}, ensure_ascii=False, indent=2, default=str)
            + "\n\n## 红利股分析结果\n"
            + json.dumps(dividend_analysis or {}, ensure_ascii=False, indent=2, default=str)
            + "\n\n## 基本面分析结果\n"
            + json.dumps(fundamental_analysis or {}, ensure_ascii=False, indent=2, default=str)
        )
        if evidence["records"] or evidence["errors"]:
            system_msg += "\n\n## 可选财报分析证据（同一指标仅计一次，缺失或不可比不作推断）\n"
            system_msg += json.dumps(evidence, ensure_ascii=False)
        if errors:
            system_msg += "\n以下模块未完成，注明缺口并避免引用其结论\n" + json.dumps(errors, ensure_ascii=False)
        user_msg = _USER_PROMPT.format(
            company_name=company_name or "未知",
            stock_code=stock_code or "未知",
            report_year=report_year or "未知",
            report_period=report_period or "未知",
        )

        # 2. 调用 LLM（JSON 输出）
        chain = (
            ChatPromptTemplate.from_messages([("system", "{system}"), ("user", "{user}")])
            | llm | JsonOutputParser()
        )
        result = chain.invoke({"system": system_msg, "user": user_msg})

        # 3. 注入时间戳（与原 summary_agent 行为一致）
        result["analysis_timestamp"] = datetime.now().isoformat()
        result["analysis_weights"] = weights
        result["analysis_errors"] = errors
        result.update(valuation)
        result["price_targets"] = prices
        result.pop("analysis_evidence", None)
        if evidence["records"] or evidence["errors"]:
            result["analysis_evidence"] = evidence

        logger.info(
            "总结分析完成: %s, 综合评级: %s",
            company_name, result.get("combined_rating", "UNKNOWN"),
        )

        # 持久化到 skill_analysis_results（失败仅日志，不影响返回）
        save_skill_result(
            "summary", state, result,
            input_context={
                "cyclical_analysis": cyclical_analysis,
                "dividend_analysis": dividend_analysis,
                "analysis_evidence": evidence,
                "fundamental_analysis": fundamental_analysis,
            },
        )

        try:
            from src.config import DATA_DIR
            from src.graph.result_persister import build_markdown_report

            code = str(stock_code or "")
            if len(code) == 6 and code.isascii() and code.isdigit():
                folder = DATA_DIR / code / "memory"
                folder.mkdir(parents=True, exist_ok=True)
                report = build_markdown_report({
                    "session_info": {"company": company_name, "stock_code": code, "report_year": report_year,
                                     "report_period": report_period},
                    "classification": {"stock_types": state.get("stock_types", [])},
                    "dividend_analysis": dividend_analysis,
                    "cyclical_analysis": cyclical_analysis,
                    "fundamental_analysis": fundamental_analysis,
                    "summary": result,
                }, memory_dir=folder)
                target = folder / f"综合分析报告_{uuid4().hex}.md"
                target.write_text(report, encoding="utf-8")
                result["report_path"] = str(target)
        except (OSError, TypeError, ValueError, AttributeError) as exc:
            logger.warning("写入综合分析报告失败: %s", exc)

        return {
            "summary": result,
            "status": "completed",
        }

    except Exception as e:
        logger.error("总结分析失败: %s", e)
        return {
            "summary": None,
            "error_msg": f"总结分析失败: {e}",
        }
