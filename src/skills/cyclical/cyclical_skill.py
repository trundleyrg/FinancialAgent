"""周期股分析 skill。"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, Optional

from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import ChatPromptTemplate

from src.config import DEFAULT_TREND_YEARS, RUN_DATA_DIR
from src.graph.state import FinancialState
from src.skills.cyclical.cyclical_business import build_business_context
from src.skills.cyclical.cyclical_facts import compute_cyclical_facts, compute_cycle_valuation
from src.skills.cyclical.cyclical_report import build_cyclical_report
from src.skills.cyclical.cyclical_tools import filter_financial_data
from src.tools.calculation_tools import (
    calculate_cyclical_metrics,
    calculate_liquidity,
    calculate_profitability,
    calculate_solvency,
)
from src.tools.db_tools import (
    get_all_financial_data,
    get_multi_year_financial_data,
)
from src.tools.multi_year_summary import build_multi_year_summary
from src.tools.market_data_tool import get_stock_market_data
from src.tools.skill_result_writer import save_skill_result
from src.skills._loader import read_skill_description

logger = logging.getLogger("Skills.Cyclical")

SKILL_DIR = Path(__file__).parent

_INSTRUCTION = SKILL_DIR.joinpath("SKILL.md").read_text(encoding="utf-8")
_USER_PROMPT = (
    "公司名称：{company_name}\n"
    "股票代码：{stock_code}\n"
    "报告期：{report_year}年 {report_period}\n"
    "\n请基于以上信息与下方财务/分析指标，给出详细的周期股分析报告。"
)

DESCRIPTION = read_skill_description(SKILL_DIR / "SKILL.md")


# LLM 输出里必须丢掉的评分 / 评级字段 —— 与 dividend skill 口径一致:
# 本项目不做个股分数评价,评级由 summary skill 统一给。
_RATING_KEYS = (
    "investment_rating", "rating", "cyclical_rating",
    "cash_flow_health", "health_score", "score",
    "financial_health_score",
)


def _extract_valuation(
    market_data: Dict[str, Any],
    stock_code: Optional[str],
) -> Dict[str, Any]:
    """取 PE / PB / 股价 / 市值。

    来源优先级:
    1. ``market_data["pe_pb_history"]`` 最后一条有效记录(实时 akshare 链路)
    2. ``stock_market_snapshot`` 表最近一条(DB 快照,外网挂了仍可读)

    周期股估值(PB / CAPE)是核心输入,拿不到要明确告诉 LLM「不可用」,
    而不是给 0 —— 0 会被当成「估值极低」。
    """
    out: Dict[str, Any] = {
        "pe_ratio": None, "pb_ratio": None,
        "current_price": None, "market_cap": None,
        "source": None,
    }
    history = market_data.get("pe_pb_history") or []
    latest = next(
        (r for r in reversed(history)
         if isinstance(r, dict) and not r.get("error")),
        None,
    )
    if latest:
        out["pe_ratio"] = latest.get("pe")
        out["pb_ratio"] = latest.get("pb")
        out["current_price"] = latest.get("close")
        out["market_cap"] = latest.get("market_cap")
        out["source"] = "market_data"

    missing = [k for k in ("pe_ratio", "pb_ratio", "current_price") if not out.get(k)]
    if missing and stock_code:
        try:
            from src.db.db_connector import get_db

            row = get_db().sql.execute(
                "SELECT close_price, pe_ratio, pb_ratio, total_market_cap "
                "FROM stock_market_snapshot WHERE stock_code = ? "
                "AND close_price IS NOT NULL "
                "ORDER BY snapshot_date DESC LIMIT 1",
                [stock_code],
            ).fetchone()
            if row:
                for key, val in (
                    ("current_price", row[0]), ("pe_ratio", row[1]),
                    ("pb_ratio", row[2]), ("market_cap", row[3]),
                ):
                    if not out.get(key) and val:
                        out[key] = val
                if not out["source"]:
                    out["source"] = "stock_market_snapshot"
        except Exception as exc:
            logger.warning("估值快照读取失败 %s: %s", stock_code, exc)

    if not any(out.get(k) for k in ("pe_ratio", "pb_ratio", "current_price")):
        out["source"] = None
    return out


def _normalize_llm_result(raw: Any) -> Dict[str, Any]:
    """清洗 LLM 输出:补齐 list 字段、丢掉评分 / 评级字段。

    - ``strengths`` / ``weaknesses`` / ``watch_items`` 必须是 list(非 list → [])。
    - 任何评分 / 评级字段一律删除 —— 下游(报告、DB、summary skill)不会看到分数。
    """
    if not isinstance(raw, dict):
        raw = {}
    out: Dict[str, Any] = {
        k: v for k, v in raw.items() if k not in _RATING_KEYS
    }
    for key in ("strengths", "weaknesses"):
        if not isinstance(out.get(key), list):
            out[key] = []
    watch = out.get("watch_items", out.get("risk_factors"))
    out["watch_items"] = watch if isinstance(watch, list) else []
    out.pop("risk_factors", None)
    out["summary"] = str(out.get("summary") or "").strip()
    return out


def run(
    state: FinancialState,
    llm,
    trend_years: int | None = None,
) -> Dict[str, Any]:
    """周期股分析 skill；返回 state delta。

    字段语义与原 `create_cyclical_analysis(llm)` 节点保持一致：
    - 成功：`{"cyclical_analysis": <dict>}`
    - 失败：`{"cyclical_analysis": None, "error_msg": "..."}`

    Args:
        state: FinancialState（必传）。
        llm: 已构造好的 LangChain LLM 实例。
        trend_years: 多年周期指标的窗口长度(默认 7,与 dividend 一致)。
    """
    company_name = state.get("company_name")
    stock_code = state.get("stock_code")
    report_year = state.get("report_year")
    report_period = (state.get("report_period") or "FY").upper()

    years_window = trend_years if trend_years is not None else DEFAULT_TREND_YEARS
    if years_window < 1:
        years_window = 1

    if not company_name or not report_year:
        logger.error("缺少公司信息，无法进行周期股分析")
        return {"cyclical_analysis": None, "error_msg": "缺少公司信息"}

    logger.info(
        "开始周期股分析: %s (%s) %s %s",
        company_name, stock_code, report_year, report_period,
    )

    try:
        # 1. 获取财务数据
        financial_data = get_all_financial_data(
            company_name=company_name,
            year=report_year,
            period=report_period,
            stock_code=stock_code,
        )

        report_period = (financial_data.get("income_statement") or {}).get("report_period") or report_period
        balance_sheet = financial_data.get("balance_sheet") or {}
        income_statement = financial_data.get("income_statement") or {}
        cash_flow = financial_data.get("cash_flow") or {}

        # 2. 计算分析指标
        profitability = calculate_profitability(income_statement, balance_sheet)
        liquidity = calculate_liquidity(balance_sheet)
        solvency = calculate_solvency(balance_sheet, income_statement)
        cyclical_metrics = calculate_cyclical_metrics(
            balance_sheet, income_statement, cash_flow,
        )

        # 3. 获取市场估值数据（PE、PB、股价）
        #
        #    ⚠️ get_stock_market_data 的返回结构里**没有**顶层的 pe_ratio /
        #    pb_ratio —— 估值藏在 pe_pb_history 列表的最后一条里。
        #    早先直接 market_data.get("pe_ratio") 恒为 0,报告里「市盈率 0、
        #    市净率 0」,LLM 只能把估值当不可用(它确实这么说了,但数据本可以拿到)。
        market_data = get_stock_market_data(stock_code) if stock_code else {}
        valuation = _extract_valuation(market_data, stock_code)

        # 4. 取公司业务信息 —— 周期股分析的前提:知道它经营什么、赚的是
        #    哪个商品周期的钱。财务报表里没有,必须联网抓(带本地缓存)。
        business_context: Dict[str, Any] = {"available": False, "notes": []}
        if stock_code:
            try:
                business_context = build_business_context(stock_code, with_history=True)
                if business_context.get("available"):
                    logger.info(
                        "公司业务信息: 行业=%s, 主要产品=%s",
                        (business_context.get("profile") or {}).get("所属行业"),
                        [p.get("产品") for p in business_context.get("top_products", [])],
                    )
                else:
                    logger.warning(
                        "未取到 %s 的公司业务信息(联网失败且无缓存),"
                        "周期定位只能基于财务数据推断", stock_code,
                    )
            except Exception as exc:
                logger.warning("公司业务信息获取失败 %s: %s", stock_code, exc)
                business_context = {
                    "available": False, "notes": [f"获取公司业务信息失败: {exc}"],
                }

        analysis_metrics = {
            "profitability": profitability,
            "liquidity": liquidity,
            "solvency": solvency,
            "cyclical_metrics": cyclical_metrics,
            "market_valuation": valuation,
        }

        # 4b. 多年周期事实指标 —— 周期分析看的是**轨迹**(毛利率位置、库存
        #     周期、CAPEX 扩张),单期指标说明不了周期位置。
        facts: Dict[str, Any] = {}
        valuation.update(compute_cycle_valuation(valuation.get("market_cap"), {}))
        if stock_code and report_year:
            try:
                multi_raw = get_multi_year_financial_data(
                    company_name=company_name,
                    start_year=report_year - (years_window - 1),
                    end_year=report_year,
                    period=report_period or "FY",
                    stock_code=stock_code,
                )
                summary = build_multi_year_summary(multi_raw)
                facts = compute_cyclical_facts(summary)
                valuation.update(compute_cycle_valuation(
                    valuation.get("market_cap"), summary, state.get("replacement_asset_cost"),
                    state.get("cyclical_price_index"), state.get("cyclical_price_index_base_year"),
                ))
            except Exception as exc:
                logger.warning("多年周期指标计算失败: %s", exc)

        # 5. 拼装 prompt（SKILL.md 指令 + 财务数据 + 分析指标 + 业务信息
        #    + 多年周期指标）
        #    财务数据要过滤:三表全量约 200+ 字段/张,含 created_at/updated_at
        #    (datetime,直接 json.dumps 会炸),且体积会触发 MiniMax 静默回空。
        system_msg = (
            _INSTRUCTION
            + "\n\n## 公司业务信息（周期分析的起点）\n"
            + json.dumps(business_context, ensure_ascii=False, separators=(",", ":"))
            + "\n\n## 财务数据\n"
            + json.dumps(
                filter_financial_data(financial_data),
                ensure_ascii=False, separators=(",", ":"),
            )
            + "\n\n## 分析指标\n"
            + json.dumps(analysis_metrics, ensure_ascii=False, separators=(",", ":"))
            + "\n\n## 多年周期指标轨迹\n"
            + json.dumps(facts, ensure_ascii=False, separators=(",", ":"))
        )
        user_msg = _USER_PROMPT.format(
            company_name=company_name,
            stock_code=stock_code or "未知",
            report_year=report_year,
            report_period=report_period or "未知",
        )

        # 6. 调用 LLM（JSON 输出）
        #    ⚠️ system_msg / user_msg 里含 JSON 的花括号,不能直接当模板 ——
        #    ChatPromptTemplate 会把里面的 `{...}` 当成模板变量,报
        #    「Invalid format specifier in f-string template. Nested
        #    replacement fields are not allowed.」
        #    用 `{system}` / `{user}` 占位,内容走 invoke 参数传入。
        chain = (
            ChatPromptTemplate.from_messages(
                [("system", "{system}"), ("user", "{user}")]
            )
            | llm | JsonOutputParser()
        )
        raw_result = chain.invoke({"system": system_msg, "user": user_msg})
        result = _normalize_llm_result(raw_result)
        result["report_period"] = report_period

        logger.info(
            "周期股分析完成: %s, 周期位置=%s, 优势 %d 条 / 劣势 %d 条",
            company_name, result.get("cycle_position", "UNKNOWN"),
            len(result.get("strengths") or []),
            len(result.get("weaknesses") or []),
        )

        # 写独立 markdown 报告(与 dividend 对称,便于后续合并)
        markdown_path: str | None = None
        if stock_code and report_year:
            try:
                memory_dir = RUN_DATA_DIR / stock_code / "memory"
                memory_dir.mkdir(parents=True, exist_ok=True)
                md_path = memory_dir / (
                    f"分析报告_周期_{company_name}_{stock_code}_{report_year}.md"
                )
                md_content = build_cyclical_report(
                    result,
                    facts=facts,
                    business_context=business_context,
                    valuation=valuation,
                    company_name=company_name,
                    stock_code=stock_code,
                    report_year=report_year,
                    report_period=report_period,
                )
                md_path.write_text(md_content, encoding="utf-8")
                markdown_path = str(md_path)
                logger.info("周期股分析报告已生成: %s", markdown_path)
            except Exception as exc:
                logger.warning("周期股报告生成失败: %s", exc)

        # 持久化到 skill_analysis_results（失败仅日志，不影响返回）
        save_skill_result(
            "cyclical", {**state, "report_period": report_period}, result,
            input_context={
                "financial_data": financial_data,
                "analysis_metrics": analysis_metrics,
                "business_context": business_context,
                "cycle_facts": facts,
                "markdown_path": markdown_path,
            },
        )

        return {"cyclical_analysis": result}

    except Exception as e:
        logger.error("周期股分析失败: %s", e)
        return {
            "cyclical_analysis": None,
            "error_msg": f"周期股分析失败: {e}",
        }
