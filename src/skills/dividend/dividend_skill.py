"""红利股分析 skill。"""
from __future__ import annotations

import json
import logging
import re
import time
from functools import partial
from pathlib import Path
from typing import Any, Dict, List, Optional

from langchain_core.exceptions import OutputParserException
from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import ChatPromptTemplate

from src.config import DIVIDEND_DPS_CUT_TOLERANCE, FULL_YEAR_PERIODS, PERIOD_MONTHS, YI
from src.config import (
    DEFAULT_DIVIDEND_STATS_YEARS,
    DEFAULT_LLM_RETRY_DELAY,
    DEFAULT_QUARTERLY_REVENUE_YEARS,
    DEFAULT_TREND_YEARS,
    DIVIDEND_REPORT_MAX_ATTEMPTS,
    RUN_DATA_DIR,
)
from src.graph.state import FinancialState
from src.skills._loader import read_skill_description
from src.skills.dividend.dividend_report import build_dividend_report
from src.skills.dividend.dividend_sustainability import compute_sustainability
from src.skills.dividend.dividend_tools import (
    compute_dividend_stability_years,
    compute_debt_breakdown,
    compute_target_returns_table,
    extract_dividend_info,
    fetch_total_shares_by_year,
    filter_financial_data,
    get_dividend_stats_with_fallback,
    query_dividend_events,
    query_dividend_events_by_year,
    query_quarterly_revenue_series,
    render_dividend_trend_chart,
    render_debt_structure_chart,
    render_quarterly_revenue_chart,
    _is_financial_data_empty,
)
from src.tools.calculation_tools import (
    calculate_liquidity,
    calculate_profitability,
    calculate_solvency,
)
from src.tools.db_tools import get_all_financial_data, get_multi_year_financial_data
from src.tools.multi_year_summary import build_multi_year_summary
from src.tools.market_data_tool import get_stock_market_data
from src.tools.skill_result_writer import save_skill_result
from src.tools.valuation_fetcher import load_valuation_percentile
from src.db.db_connector import get_db
from src.db.repository import CalculationCacheRepository, ReportKey, ShareStructureRepository, StatementRepository
from src.skills.dividend.dividend_growth import HORIZONS


def _calculation_cache(stock_code, year, period, window):
    if not stock_code:
        return None
    try:
        repo = CalculationCacheRepository(get_db())
        key = ReportKey(stock_code=stock_code, year=year, period=period)
        return partial(
            repo.get_or_compute, key, window,
            settings=(HORIZONS, DIVIDEND_DPS_CUT_TOLERANCE, FULL_YEAR_PERIODS, PERIOD_MONTHS, YI),
        )
    except Exception as exc:
        logger.warning("分红计算缓存不可用: %s", exc)
        return None


def _growth_inputs(stock_code, raw, start, end):
    """补取主表以外的年报，保持趋势图、主表和 LLM 的分析窗口不变。"""
    history = dict(raw)
    shares = {}
    if stock_code:
        try:
            db = get_db()
            shares = ShareStructureRepository(db).annual_totals(stock_code, start, end)
            repo = StatementRepository(db)
            key = ReportKey(stock_code=stock_code, period="FY")
            before = min((int(y) for y in raw), default=end + 1) - 1
            for table in ("consolidated_income_statement", "consolidated_cash_flow_statement"):
                for year, data in repo.get_multi_year_statement(key, table, start, before).items():
                    history.setdefault(str(year), {})[table] = data
        except Exception as exc:
            logger.warning("分红成长历史数据不完整 (%s): %s", stock_code, exc)
    summary = build_multi_year_summary(history)
    for y, row in summary.items():
        row["basic_eps"] = (history[y].get("consolidated_income_statement") or {}).get("basic_eps")
    return summary, shares


def _fetch_total_shares(
    stock_code: str, year: int, period: str | None,
) -> float | None:
    """从 share_structure 表读 total_shares（股，该表仅存 FY 年度口径）。"""
    if not stock_code:
        return None
    try:
        return ShareStructureRepository(get_db()).annual_totals(stock_code, year, year).get(year)
    except Exception:
        return None


logger = logging.getLogger("Skills.Dividend")

SKILL_DIR = Path(__file__).parent

_INSTRUCTION = SKILL_DIR.joinpath("SKILL.md").read_text(encoding="utf-8")
_USER_PROMPT = (
    "公司名称：{company_name}\n"
    "股票代码：{stock_code}\n"
    "报告期：{report_year}年 {report_period}\n"
    "\n请基于以上信息与下方事实指标，写出优势、劣势与关注点。"
)

# LLM 输出里必须丢掉的评分 / 评级字段 —— 本 skill 不做个股分数评价。
_RATING_KEYS = (
    "investment_rating", "rating", "dividend_rating",
    "financial_health_score", "health_score", "score",
)

# 句末标点 —— 用来判断 LLM 的输出是不是被截断。
# 要含全角右括号:LLM 的依据串常以「…23.36%（2020—2024年）」这种形式结尾
# (数值 + 括号注记),漏了全角「）」会把完整句误判成截断 → 无谓重试。
_SENTENCE_END = "。！？!?;；.」』\")）】》"

# 明显停在半句的连接符
_DANGLING_END = "、，,;；:：（(「『"


def _looks_truncated(text: str) -> bool:
    """判断一段**成句的文本**是否像被截断。

    实测 MiniMax 偶尔会返回被 max_tokens 截断的 JSON:字符串本身完整、
    但内容在半句处结束(实测 600285 2026:「…2022年3.48、2023年3.32、2024年」)。
    这种输出 JSON 能解析、但报告会出现半句话,必须识别出来重试。

    判据**刻意保守** —— 只认明确信号,宁可漏判也不误判:
    误判会白白消耗 LLM 配额(MiniMax 有 Token Plan 上限),漏判只是报告里
    留半句话,代价小得多。离线校验 48 条真实依据串,误判 0 条。

      1. 停在连接符上(「、」「，」「:」)→ 截断
      2. 以「2024年」这种**年份**结尾(年份后没跟数值)→ 截断
         (实测形态:「…3.32、2024年」—— 本该是「…3.32、2024年1.49」)
      3. 以数字 / % / 右括号 / 计量单位结尾 → 完整
         (依据串常是数值列表:「…2024年1.49」「…7.23亿元」「…23.36%」)
    """
    t = (text or "").strip()
    if not t:
        return True
    if t[-1] in _DANGLING_END:
        return True
    if re.search(r"\d{4}\s*[年季月]$", t):
        return True
    if t[-1].isdigit() or t[-1] in "%)）]】":
        return False
    if t.endswith(("元", "股", "倍", "次", "项")):
        return False
    return False


def _looks_truncated_phrase(text: str) -> bool:
    """判断一条**短短语**(关注点)是否被截断。

    短语本来就不带句末标点(「关注分红方案」),所以不能用成句的规则;
    只在为空、或明显停在连接符上(「、」「，」「:」)时判为截断。
    """
    t = (text or "").strip()
    if not t:
        return True
    return t[-1] in "、，,;；:："


def _normalize_llm_result(raw: Any) -> Dict[str, Any]:
    """清洗 LLM 输出:补齐 list 字段、丢掉评分字段。

    - ``strengths`` / ``weaknesses`` / ``watch_items`` 必须是 list(非 list → [])。
    - 任何评分 / 评级字段(``investment_rating`` / ``financial_health_score`` 等)
      一律删除 —— 下游(报告、DB、summary skill)不会看到分数。
    - ``risk_factors`` 归一到 ``watch_items``。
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


def _llm_output_truncated(result: Dict[str, Any]) -> bool:
    """判断 LLM 的输出是否残缺(被截断 / 优势劣势全空)。

    两种情形都算残缺:
    1. 优势 / 劣势 / 关注点**全空** —— 报告会是空的,没有任何结论
    2. 任一条文本在半句处结束 —— 报告里会出现半句话
    """
    points: List[str] = []
    for key in ("strengths", "weaknesses"):
        for item in result.get(key) or []:
            if isinstance(item, dict):
                points.append(str(item.get("point") or ""))
                points.append(str(item.get("evidence") or ""))
            else:
                points.append(str(item))
    for item in result.get("watch_items") or []:
        if _looks_truncated_phrase(str(item)):
            return True

    if not points:
        return True
    return any(_looks_truncated(p) for p in points)

def _invoke_dividend_report(chain, inputs: Dict[str, str]) -> Dict[str, Any]:
    """对 JSON 解析失败和内容残缺共用三次请求预算。"""
    last_partial = None
    for attempt in range(1, DIVIDEND_REPORT_MAX_ATTEMPTS + 1):
        try:
            result = _normalize_llm_result(chain.invoke(inputs))
        except OutputParserException as exc:
            logger.warning("红利报告 JSON 解析失败，第 %s 次尝试: %s", attempt, exc)
            if attempt == DIVIDEND_REPORT_MAX_ATTEMPTS:
                if last_partial is None:
                    raise
                return last_partial
        else:
            if not _llm_output_truncated(result):
                return result
            last_partial = result
            if attempt == DIVIDEND_REPORT_MAX_ATTEMPTS:
                return result
            logger.warning("红利报告内容残缺，第 %s 次尝试", attempt)
        time.sleep(DEFAULT_LLM_RETRY_DELAY)


DESCRIPTION = read_skill_description(SKILL_DIR / "SKILL.md")


def _maybe_compute_target_returns(
    stock_code: Optional[str],
    report_year: int,
    report_period: Optional[str],
    cur_total_shares: Optional[float],
    current_price: Optional[float],
) -> Optional[Dict[str, Any]]:
    """计算「目标股息率反推市值」表。关键字段齐备时返回完整 dict,否则 None。

    返回结构(= ``compute_target_returns_table`` 的输出,缺字段时 None):
        {
            "rows": [ {dividend_yield_pct, implied_price, implied_market_cap_yi}, ... ],
            "current_price": float | None,
            "current_price_source": str | None,   # 取自哪张表
            "current_price_date": str | None,     # 取价日期(ISO)
            ...
        }

    仅在 per_share_dividend + total_shares 都齐时才返回 rows,
    避免半残数据误导读者(``build_dividend_report`` 收到 None 就不渲染该 section)。
    """
    if not stock_code:
        return None
    try:
        res = compute_target_returns_table(
            stock_code=stock_code,
            report_year=report_year,
            period=report_period or "FY",
            target_yields=[3.0, 5.0],
        )
    except Exception as exc:
        logger.warning("compute_target_returns_table 异常 %s: %s", stock_code, exc)
        return None
    # 必要字段任一缺失 → 不渲染(避免错误数据)
    if "total_shares" in res["missing_fields"]:
        return None
    if "per_share_dividend" in res["missing_fields"]:
        return None
    if not res["rows"]:
        return None
    return res


def _target_returns_kwargs(
    res: Optional[Dict[str, Any]],
    fallback_current_price: Optional[float],
) -> Dict[str, Any]:
    """把 ``compute_target_returns_table`` 的输出摊成 ``build_dividend_report`` 的 kwargs。

    ``current_price`` 优先用 skill 自己从 ``market_data_tool`` 拿到的价
    (那条链路优先 stock_market_snapshot 估值快照,与 dividend_yield 同源);
    拿不到时退化到 ``compute_target_returns_table`` 内部查的价。
    来源表名与取价日期始终来自 ``compute_target_returns_table`` 的查询结果。

    res 为 None(关键字段缺失)时返回全 None,markdown 就不渲染该 section。
    """
    if not res or not res.get("rows"):
        return {
            "target_returns_table": None,
            "target_returns_current_price": None,
            "target_returns_current_price_source": None,
            "target_returns_current_price_date": None,
        }
    price = fallback_current_price
    if price is None:
        price = res.get("current_price")
    return {
        "target_returns_table": res["rows"],
        "target_returns_current_price": price,
        "target_returns_current_price_source": res.get("current_price_source"),
        "target_returns_current_price_date": res.get("current_price_date"),
    }


def run(
    state: FinancialState,
    llm,
    trend_years: int | None = None,
) -> Dict[str, Any]:
    """红利股分析 skill；返回 state delta。

    字段语义与原 `create_dividend_analysis(llm)` 节点保持一致：
    - 成功：`{"dividend_analysis": <dict>}`
    - 失败：`{"dividend_analysis": None, "error_msg": "..."}`

    Args:
        state: FinancialState（必传）。
        llm: 已构造好的 LangChain LLM 实例。
        trend_years: 多年财务时间序列窗口长度。None / 缺省 → DEFAULT_TREND_YEARS (默认 7)。
    """
    company_name = state.get("company_name")
    stock_code = state.get("stock_code")
    report_year = state.get("report_year")
    report_period = (state.get("report_period") or "FY").upper()

    if not company_name or not report_year:
        logger.error("缺少公司信息，无法进行红利股分析")
        return {"dividend_analysis": None, "error_msg": "缺少公司信息"}

    years_window = trend_years if trend_years is not None else DEFAULT_TREND_YEARS
    if years_window < 1:
        years_window = 1

    logger.info(
        "开始红利股分析: %s (%s) %s %s trend_years=%d",
        company_name, stock_code, report_year, report_period, years_window,
    )

    try:
        # 1. 获取财务数据
        financial_data = get_all_financial_data(
            company_name=company_name,
            year=report_year,
            period=report_period,
            # stock_code 是稳定主键;只传 company_name 时,公司改名 /
            # 简称不一致 / 上游误传代码都会查不到数据 → 误报「财务数据为空」
            stock_code=stock_code,
        )

        # 1a. fail-fast:3 张表全空(PDF 解析失败 / 数据未入库)时直接
        # return,避免后续算出 0% payout_ratio 等噪音指标写进 DB / markdown。
        if _is_financial_data_empty(financial_data):
            logger.error(
                "财务数据为空 (%s %s %s),无法进行红利股分析",
                company_name, report_year, report_period,
            )
            return {
                "dividend_analysis": None,
                "error_msg": (
                    f"财务数据为空({company_name} {report_year} "
                    f"{report_period or '未知'}),无法进行红利股分析"
                ),
            }

        report_period = (financial_data.get("income_statement") or {}).get("report_period") or report_period
        balance_sheet = financial_data.get("balance_sheet") or {}
        income_statement = financial_data.get("income_statement") or {}

        # 1b. 近 N 年财务时间序列（用于看趋势）；缺失年份键缺失，不抛错。
        # prompt 里只塞关键字段（营收/净利/经营现金流/分红现金支出/总资产），
        # 避免大 prompt 触发 MiniMax M3.1-Flash-Preview 静默回空。
        multi_year_raw: Dict[str, Any] = {}
        multi_year_summary: Dict[str, Dict[str, Any]] = {}
        try:
            multi_year_raw = get_multi_year_financial_data(
                company_name=company_name,
                start_year=report_year - (years_window - 1),
                end_year=report_year,
                period=report_period or "FY",
                # 同上:用稳定主键寻址,不用可变的 company_name
                stock_code=stock_code,
            )
            multi_year_summary = build_multi_year_summary(multi_year_raw)
        except Exception as exc:
            logger.warning("多年财务数据拉取失败 (%s): %s", company_name, exc)

        # 1b. 多年负债结构(有息 vs 无息) — 趋势表 + 二、关键指标用
        debt_by_year: Dict[str, Dict[str, Any]] = {}
        latest_interest_ratio: float | None = None
        latest_interest_debt: float | None = None
        try:
            for y, stmts in multi_year_raw.items():
                bs = stmts.get("consolidated_balance_sheet") or {}
                debt_by_year[y] = bs  # compute_debt_breakdown 直接吃这字段
            # 最新年份的指标(供 skill 写入 dividend_info)
            if multi_year_summary:
                latest_year = max(multi_year_summary.keys(), key=int)
                i, ni, _t, i_pct, _ni_pct = compute_debt_breakdown(
                    debt_by_year.get(latest_year) or {}
                )
                latest_interest_ratio = i_pct
                latest_interest_debt = round(i / YI, 2)  # 亿元
                logger.info(
                    "最新负债结构 (%s): 有息=%.2f 亿, 占比=%.2f%%",
                    latest_year, latest_interest_debt, latest_interest_ratio,
                )
        except Exception as exc:
            logger.warning("多年负债结构计算失败: %s", exc)

        # 1c. 多年分红事件 + 逐年总股本 → 「分红持续性 / 经营稳定性」事实指标。
        # 这两个查询同时被后面的趋势图复用,这里只查一次。
        latest_fy = max((int(y) for y, r in multi_year_summary.items()
                         if r.get("report_period") == "FY"), default=report_year - 1)
        growth_start = min(report_year - years_window + 1, latest_fy - max(HORIZONS))
        growth_summary, growth_shares = _growth_inputs(stock_code, multi_year_raw, growth_start, report_year)
        events_by_year: Dict[str, list[dict[str, Any]]] | None = None
        shares_by_year: Dict[str, float] = {}
        if stock_code and report_year:
            try:
                events_by_year = query_dividend_events_by_year(
                    stock_code, growth_start, report_year,
                    report_period or "FY",
                )
                shares_by_year = fetch_total_shares_by_year(
                    stock_code, report_year - (years_window - 1), report_year,
                    report_period or "FY",
                )
            except Exception as exc:
                logger.warning("多年分红事件/总股本查询失败: %s", exc)

        # 1d. 分析年是**不完整期间**时(年中分析),额外取「上一年同报告期」的数据,
        # 用来算同报告期同比(2026 H1 vs 2025 H1)。
        #
        # 为什么需要:多年序列是「每年各取最佳期间」(2025 取 FY、2026 取 H1),
        # 上一年同报告期的数据不在序列里 → 同比算不出来。但**同报告期是可比的**
        # (H1 vs H1),而 FY vs H1 不可比(那是上轮修掉的假暴跌)。
        same_period_prev: Dict[str, Any] = {}
        analysis_period = (report_period or "FY").upper()
        if stock_code and report_year and analysis_period != "FY":
            try:
                prev_raw = get_multi_year_financial_data(
                    company_name=company_name,
                    start_year=report_year - 1,
                    end_year=report_year - 1,
                    period=analysis_period,
                    stock_code=stock_code,
                    fixed_period=True,
                )
                prev_row = prev_raw.get(str(report_year - 1)) or {}
                prev_inc = prev_row.get("consolidated_income_statement") or {}
                prev_cf = prev_row.get("consolidated_cash_flow_statement") or {}
                if prev_inc:
                    same_period_prev = {
                        "year": str(report_year - 1),
                        "period": analysis_period,
                        "operating_revenue": prev_inc.get("operating_revenue"),
                        "net_profit": (
                            prev_inc["net_profit_attributable_to_parent"]
                            if prev_inc.get("net_profit_attributable_to_parent") is not None
                            else prev_inc.get("net_profit")
                            if prev_inc.get("net_profit") is not None
                            else prev_inc.get("total_profit")
                        ),
                        "net_cash_from_operations": (
                            prev_cf.get("net_cash_from_operations")
                            or prev_cf.get("operating_cash_flow")
                        ),
                        "cash_for_fixed_assets": prev_cf.get("cash_for_fixed_assets"),
                    }
                    logger.info(
                        "同报告期同比基准: %s 年 %s(营收 %s)",
                        same_period_prev["year"], analysis_period,
                        same_period_prev.get("operating_revenue"),
                    )
            except Exception as exc:
                logger.warning("同报告期同比基准数据查询失败: %s", exc)

        # 2. 计算分析指标
        profitability = calculate_profitability(income_statement, balance_sheet)
        liquidity = calculate_liquidity(balance_sheet)
        solvency = calculate_solvency(balance_sheet, income_statement)

        # 3. 提取分红相关数据
        # 优先用 capital_change_events(申报分红总额,无利息污染),
        # events 缺失时退回到 extract_dividend_info 内部的现金流字段。
        cur_dividend_events: list[dict[str, Any]] = []
        cur_total_shares: float | None = None
        if stock_code and report_year:
            cur_dividend_events = query_dividend_events(
                stock_code, report_year, report_period or "FY",
            )
            cur_total_shares = _fetch_total_shares(
                stock_code, report_year, report_period,
            )

        # 4. 获取市场数据（股价、PE、PB、股息率）— 先于 extract_dividend_info
        # 因为股息率 = per_share / current_price × 100,需要股价才能算。
        market_data: Dict[str, Any] = {}
        current_price: float | None = None
        pb_ratio: float | None = None
        if stock_code:
            market_data = get_stock_market_data(stock_code)
            dividend_stats = get_dividend_stats_with_fallback(stock_code, years=DEFAULT_DIVIDEND_STATS_YEARS)

            # 扁平化：从 pe_pb_history 取最近一日的 close/pb，
            # basic_info 不直接含 PE/PB/市值，置为 None 让 LLM 自行处理。
            pe_pb_history = market_data.get("pe_pb_history") or []
            latest = next(
                (r for r in reversed(pe_pb_history) if isinstance(r, dict) and not r.get("error")),
                None,
            )
            current_price = (latest or {}).get("close")
            pb_ratio = (latest or {}).get("pb")

        dividend_info = extract_dividend_info(
            financial_data,
            # 传列表本身(不 or None):空列表 = 「查过、确实没有」→
            # extract_dividend_info 据此区分「还没到分配节点」与「没查」,
            # 前者不用现金流量表兜底(那会把上一年度的分配算成当年的分红)。
            dividend_events=cur_dividend_events,
            total_shares=cur_total_shares,
            current_price=current_price,  # code 算 dividend_yield 用
        )

        if stock_code:
            dividend_info["market_dividend_stats"] = dividend_stats
            dividend_info["current_price"] = current_price
            dividend_info["pb_ratio"] = pb_ratio
            # PE / 总市值:get_stock_market_data 的 akshare 实时链路
            # (stock_zh_a_hist + 百度 PB)不返回 PE,但 DB 快照链路
            # (stock_market_snapshot,数据源 akshare_value_em)有完整
            # PE(TTM) / 总市值,故从 latest 记录里取。
            dividend_info["pe_ratio"] = (latest or {}).get("pe")
            dividend_info["market_cap"] = (latest or {}).get("market_cap")

            # PE / PB 历史分位:回答「现在贵不贵」。数据源同为
            # stock_market_snapshot(stock_value_em 写入的历史序列),
            # 样本不足 3 天时返回 {} —— 估值段会退回只显示 PE / PB。
            try:
                pct = load_valuation_percentile(stock_code)
            except Exception as exc:
                logger.debug("计算估值分位失败 %s: %s", stock_code, exc)
                pct = {}
            if pct:
                pe_d, pb_d = pct.get("pe_ratio") or {}, pct.get("pb_ratio") or {}
                dividend_info["pe_percentile"] = pe_d.get("percentile")
                dividend_info["pb_percentile"] = pb_d.get("percentile")
                dividend_info["pe_range"] = (pe_d.get("min"), pe_d.get("max"))
                dividend_info["pb_range"] = (pb_d.get("min"), pb_d.get("max"))
                dividend_info["valuation_samples"] = max(
                    pe_d.get("count") or 0, pb_d.get("count") or 0,
                )

            # 总股本:已在第 3 步用 _fetch_total_shares 取过,这里复用 cur_total_shares。
            dividend_info["total_shares"] = cur_total_shares

            # 连续分红年限：从 capital_change_events 反推
            stability_years = compute_dividend_stability_years(
                stock_code, report_year, report_period or "FY",
            )
            dividend_info["dividend_stability_years"] = stability_years

        # 把新指标(有息负债占比 / 有息负债额)塞进 dividend_info 供 LLM 提示
        if latest_interest_ratio is not None:
            dividend_info["interest_debt_ratio"] = latest_interest_ratio
        if latest_interest_debt is not None:
            dividend_info["interest_bearing_debt"] = latest_interest_debt

        # 1e. 算「分红持续性 + 经营稳定性」事实指标。
        # 放在取到股价之后 —— 「当年分红预估」要用 current_price 算股息率。
        try:
            cache = _calculation_cache(stock_code, report_year, report_period, years_window)
            facts = compute_sustainability(
                multi_year_summary, events_by_year, shares_by_year, debt_by_year,
                current_price=current_price,
                same_period_prev=same_period_prev or None,
                growth_summary=growth_summary,
                growth_shares=growth_shares,
                calculate=cache,
            )
        except Exception as exc:
            logger.warning("持续性/稳定性指标计算失败: %s", exc)
            facts = {}

        analysis_metrics = {
            "profitability": profitability,
            "liquidity": liquidity,
            "solvency": solvency,
            "dividend_info": dividend_info,
            "market_data": market_data,
            "multi_year_summary": multi_year_summary,
        }

        # 5. 拼装 prompt（SKILL.md 指令 + 事实指标 + 当期财务数据 + 估值参考）
        # - 事实指标 facts 已由 sustainability.compute_sustainability 算好,
        #   LLM 只能引用,不允许自己算。
        # - 财务数据先 filter 到 dividend 真正消费的字段 (~22 个),避免送入全量
        #   230 字段;JSON 一律紧凑序列化(indent=2 会让 prompt 膨胀一倍,
        #   MiniMax M3.1-Flash-Preview 在大 prompt 下会静默回空)。
        filtered_fd = filter_financial_data(financial_data)
        valuation_ref = {
            "dividend_yield": dividend_info.get("dividend_yield"),
            "current_price": dividend_info.get("current_price"),
            "pe_ratio": dividend_info.get("pe_ratio"),
            "pb_ratio": dividend_info.get("pb_ratio"),
            "market_cap": dividend_info.get("market_cap"),
        }
        # 成长质量由固定规则直接渲染，无需模型加工。
        prompt_facts = dict(facts)
        if "dividend_sustainability" in facts:
            prompt_facts["dividend_sustainability"] = {
                k: v for k, v in facts["dividend_sustainability"].items() if k != "growth"
            }
        system_msg = (
            _INSTRUCTION
            + "\n\n## 事实指标(由代码计算,禁止自行重算)\n"
            + json.dumps(prompt_facts, ensure_ascii=False, separators=(",", ":"))
            + "\n\n## 当期财务数据（" + str(report_year) + "）\n"
            + json.dumps(filtered_fd, ensure_ascii=False, separators=(",", ":"))
            + "\n\n## 估值参考(仅供附录,不得用于优势/劣势判断)\n"
            + json.dumps(valuation_ref, ensure_ascii=False, separators=(",", ":"))
        )
        user_msg = _USER_PROMPT.format(
            company_name=company_name,
            stock_code=stock_code or "未知",
            report_year=report_year,
            report_period=report_period or "未知",
        )

        # 6. 调用 LLM（JSON 输出）
        # 把 system_msg / user_msg 套一层 {var} 模板，避免 ChatPromptTemplate
        # 把 JSON 中的 {x: y} 当成占位符解析（f-string 嵌套字段报错）。
        # 兜底：llm is None 时（NO_LLM=1 / LLM 配置失败 / 网络故障）走 code-only 分支，
        # 只产出事实指标，优势 / 劣势留空，避免 ``| None`` 链构造抛 ``Runnable`` 错。
        if llm is None:
            raw_result: Any = {
                "summary": (
                    "code-only 模式(未调用 LLM):只产出事实指标,"
                    "优势 / 劣势需人工复核或恢复 LLM 后重跑。"
                ),
            }
        else:
            chain = (
                ChatPromptTemplate.from_messages([
                    ("system", "{system}"),
                    ("human", "{user}"),
                ])
                | llm | JsonOutputParser()
            )
            raw_result = _invoke_dividend_report(chain, {"system": system_msg, "user": user_msg})

        # 清洗：补齐 strengths / weaknesses / watch_items，丢掉任何评分字段。
        result = _normalize_llm_result(raw_result)
        if llm is not None and _llm_output_truncated(result):
            logger.warning(
                "LLM 输出仍残缺(共尝试 %d 次后):优势 %d 条 / 劣势 %d 条 / 关注点 %d 条",
                DIVIDEND_REPORT_MAX_ATTEMPTS,
                len(result.get("strengths") or []),
                len(result.get("weaknesses") or []),
                len(result.get("watch_items") or []),
            )

        # code 算的事实数字覆盖 LLM 输出 —— LLM 不允许臆测股息率 / 估值 / 连续年限。
        # 估值:PE / PB / 总市值 / 历史分位都来自 DB 快照,不依赖 LLM。
        result["dividend_yield"] = dividend_info.get("dividend_yield")
        result["payout_ratio"] = dividend_info.get("payout_ratio")
        result["dividend_stability_years"] = dividend_info.get("dividend_stability_years")
        result["cash_flow_coverage"] = dividend_info.get("cash_flow_coverage")
        result["valuation"] = {
            "pe_ratio": dividend_info.get("pe_ratio"),
            "pb_ratio": dividend_info.get("pb_ratio"),
            "market_cap": dividend_info.get("market_cap"),
            "current_price": dividend_info.get("current_price"),
            "pe_percentile": dividend_info.get("pe_percentile"),
            "pb_percentile": dividend_info.get("pb_percentile"),
            "pe_range": dividend_info.get("pe_range"),
            "pb_range": dividend_info.get("pb_range"),
            "valuation_samples": dividend_info.get("valuation_samples"),
        }
        # 当期(code 算)指标快照:供下游 / SQL 检索,不进报告正文。
        result["metrics"] = {
            "interest_debt_ratio": dividend_info.get("interest_debt_ratio"),
            "interest_bearing_debt": dividend_info.get("interest_bearing_debt"),
            "profitability": profitability,
            "solvency": solvency,
        }

        logger.info(
            "红利股分析完成: %s, 优势 %d 条 / 劣势 %d 条 / 关注点 %d 条",
            company_name,
            len(result["strengths"]),
            len(result["weaknesses"]),
            len(result["watch_items"]),
        )

        # 持久化趋势图 + 表格(失败仅 log warning,不影响 skill 整体)
        chart_path: str | None = None
        table_path: str | None = None
        table_dict: dict[str, Any] | None = None
        trend_table = None
        if stock_code and report_year:
            try:
                chart_dir = RUN_DATA_DIR / stock_code / "memory" / "charts"
                chart_dir.mkdir(parents=True, exist_ok=True)
                png_path = chart_dir / f"dividend_trend_{report_year}.png"
                csv_path = png_path.with_suffix(".csv")

                # events_by_year / shares_by_year 已在第 1c 步查过,这里直接复用
                # (按年算申报分红总额——分子纯净,不含现金流量表里的偿付利息)。
                _, trend_table = render_dividend_trend_chart(
                    multi_year_summary, png_path,
                    title=f"{company_name} - 分红股关键指标趋势",
                    metric_explanations={
                        "分红率(%)": (
                            "申报分红 / 归母净利润 × 100 "
                            "(申报分红 = Σ (每10股派息 / 10) × 当年总股本, "
                            "取自 capital_change_events 表的 cash_dividend / "
                            "combination 事件;事件源不可用时退回到 "
                            "cash_for_dividend_and_interest 字段,仅作估算)"
                        ),
                    },
                    dividend_events_by_year=events_by_year,
                    total_shares_by_year=shares_by_year or None,
                    debt_by_year=debt_by_year or None,
                )
                trend_table.to_csv(csv_path, index_label="年份")
                chart_path = str(png_path)
                table_path = str(csv_path)
                table_dict = trend_table.to_dict(orient="index")
                logger.info("分红趋势图已生成: %s", chart_path)
            except Exception as exc:
                logger.warning("分红趋势图/表生成失败: %s", exc)

        # 独立的负债结构图(与分红率表格分开展示)
        debt_chart_path: str | None = None
        debt_table_path: str | None = None
        if stock_code and report_year and debt_by_year:
            try:
                memory_dir = RUN_DATA_DIR / stock_code / "memory"
                chart_dir = memory_dir / "charts"
                chart_dir.mkdir(parents=True, exist_ok=True)
                debt_png = chart_dir / f"debt_structure_{report_year}.png"
                debt_csv = chart_dir / f"debt_structure_{report_year}.csv"

                chart = render_debt_structure_chart(
                    debt_by_year, debt_png,
                    title=f"{company_name} - 负债结构(有息 vs 无息)",
                )

                # 构造负债结构表(便于 markdown 嵌入 + 持久化 CSV)
                import pandas as _pd
                rows = []
                for y in sorted(debt_by_year.keys()):
                    i, ni, total, i_pct, _ = compute_debt_breakdown(debt_by_year[y])
                    rows.append({
                        "年份": y,
                        "有息负债(亿元)": round(i / YI, 2),
                        "无息负债(亿元)": round(ni / YI, 2),
                        "总负债(亿元)": round(total / YI, 2) if total > 0 else 0.0,
                        "有息占比(%)": i_pct,
                    })
                debt_df = _pd.DataFrame(rows).set_index("年份")
                debt_df.to_csv(debt_csv, index_label="年份")
                debt_table_path = str(debt_csv)
                if chart is not None:
                    debt_chart_path = str(chart)
                    logger.info("负债结构图已生成: %s", debt_chart_path)
            except Exception as exc:
                logger.warning("负债结构图/表生成失败: %s", exc)

        # 近两年季报收入变化(图 + 表)。
        # 数据源:quarterly_financial_metrics 的 scope='CURRENT'(本报告期列)。
        # 没有季报数据时跳过整块,不影响报告其它部分。
        quarterly_chart_path: str | None = None
        quarterly_table = None
        quarterly_section_title: str | None = None
        if stock_code and report_year:
            try:
                q_series = query_quarterly_revenue_series(
                    stock_code, years=DEFAULT_QUARTERLY_REVENUE_YEARS, end_year=report_year,
                )
                if not q_series:
                    # 报告期当年没有季报(如年报 2024 但库里已有 2025 季报),
                    # 退回到「表里最新年份」再试一次
                    q_series = query_quarterly_revenue_series(
                        stock_code, years=DEFAULT_QUARTERLY_REVENUE_YEARS, end_year=None,
                    )
                if q_series:
                    memory_dir = RUN_DATA_DIR / stock_code / "memory"
                    chart_dir = memory_dir / "charts"
                    chart_dir.mkdir(parents=True, exist_ok=True)
                    q_png = chart_dir / f"quarterly_revenue_{report_year}.png"

                    # 标题按**实际有数据的年份数**动态生成:
                    #   两年 → "近两年(2024-2025)"
                    #   一年 → "2025年"（库里只有一年的季报时,别写"近两年"名不副实）
                    q_years = sorted({
                        y for p in q_series.values() for y in p
                    })
                    if len(q_years) >= 2:
                        span = f"近两年({q_years[0]}-{q_years[-1]})"
                    else:
                        span = f"{q_years[0]}年"
                    quarterly_section_title = f"{span}季报收入变化"

                    chart, quarterly_table = render_quarterly_revenue_chart(
                        q_series, q_png,
                        title=f"{company_name} - {span}季报营业收入",
                    )
                    if chart is not None:
                        quarterly_chart_path = str(chart)
                        logger.info(
                            "季报营收图已生成: %s (%d 个报告期, %s)",
                            quarterly_chart_path, len(q_series), span,
                        )
            except Exception as exc:
                logger.warning("季报营收图/表生成失败: %s", exc)

        # 持久化独立红利分析 markdown 报告(图在上、表在下 + LLM 结论)。
        # 失败仅 log warning,不影响 skill 整体;markdown 路径回填到 input_context。
        markdown_path: str | None = None
        if stock_code and report_year and isinstance(result, dict):
            try:
                memory_dir = RUN_DATA_DIR / stock_code / "memory"
                memory_dir.mkdir(parents=True, exist_ok=True)
                md_filename = (
                    f"分析报告_分红_{company_name}_{stock_code}_{report_year}.md"
                )
                md_path = memory_dir / md_filename
                # 图相对路径相对 markdown 文件目录(memory/charts/...)
                chart_rel: str | None = None
                if chart_path:
                    chart_rel = (
                        Path(chart_path).relative_to(memory_dir)
                        .as_posix()
                    )
                # 负债结构图的相对路径(memory/charts/...)
                debt_chart_rel: str | None = None
                if debt_chart_path:
                    debt_chart_rel = (
                        Path(debt_chart_path).relative_to(memory_dir)
                        .as_posix()
                    )
                # 季报营收图的相对路径(memory/charts/...)
                quarterly_chart_rel: str | None = None
                if quarterly_chart_path:
                    quarterly_chart_rel = (
                        Path(quarterly_chart_path).relative_to(memory_dir)
                        .as_posix()
                    )

                md_content = build_dividend_report(
                    result,
                    # 事实指标(持续性 / 稳定性)—— 报告正文的所有数字都来自这里
                    facts=facts,
                    chart_path=chart_rel,
                    company_name=company_name,
                    stock_code=stock_code,
                    report_year=report_year,
                    report_period=report_period,
                    # 报告期窗口长度,facts.window 缺失时用于「数据范围」备注。
                    trend_years=years_window,
                    # 股息率由 code 算(per_share / current_price),
                    # 避免 LLM 在缺股价时臆测(akshare 网络不稳时 current_price 常为 None)。
                    dividend_yield_override=dividend_info.get("dividend_yield"),
                    # 负债结构图(有息 vs 无息堆叠柱),放在「二、经营稳定性 → 偿债能力」
                    debt_chart_path=debt_chart_rel,
                    # 近两年季报收入变化(子节,放在经营稳定性之下)
                    quarterly_chart_path=quarterly_chart_rel,
                    quarterly_table=quarterly_table,
                    quarterly_section_title=quarterly_section_title,
                    # 附录 A:目标股息率反推市值。用 compute_target_returns_table
                    # 查 DB 实算,缺关键字段时整表跳过(收到 None 就不渲染)。
                    **_target_returns_kwargs(
                        _maybe_compute_target_returns(
                            stock_code, report_year, report_period,
                            cur_total_shares, current_price,
                        ),
                        # markdown 的「当前价格」基线行优先用 skill 自己从
                        # market_data_tool 拿到的价(带 PE/PB 的快照优先);
                        # 拿不到时退化到 compute_target_returns_table 的价。
                        current_price,
                    ),
                )
                md_path.write_text(md_content, encoding="utf-8")
                markdown_path = str(md_path)
                logger.info("红利分析 markdown 已生成: %s", markdown_path)
            except Exception as exc:
                logger.warning("红利分析 markdown 生成失败: %s", exc)

        # 结构化事实独立于 Markdown 文件，供综合报告和离线重放使用。
        result["facts"] = facts
        result["report_year"] = report_year
        result["report_period"] = report_period
        result["stock_code"] = stock_code

        # 持久化到 skill_analysis_results（失败仅日志，不影响返回）
        save_skill_result(
            "dividend", {**state, "report_period": report_period}, result,
            input_context={
                "financial_data": financial_data,
                "analysis_metrics": analysis_metrics,
                "multi_year_raw": multi_year_raw,
                # 事实指标(LLM 的唯一数据来源),便于事后复核每条优劣的依据
                "facts": facts,
                "chart_path": chart_path,
                "table_path": table_path,
                "table_dict": table_dict,
                "debt_chart_path": debt_chart_path,
                "debt_table_path": debt_table_path,
                "quarterly_chart_path": quarterly_chart_path,
                "markdown_path": markdown_path,
            },
        )

        result["report_path"] = markdown_path
        return {"dividend_analysis": result}

    except Exception as e:
        logger.error("红利股分析失败: %s", e)
        return {
            "dividend_analysis": None,
            "error_msg": f"红利股分析失败: {e}",
        }