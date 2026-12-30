"""
市场数据工具

通过 akshare 获取 A 股实时行情、估值指标（PE/PB）和分红历史
"""

import datetime
import traceback
from typing import Any, Dict, List, Optional

import akshare as ak
import pandas as pd

from src.tools.stock_code import normalize_stock_code as _normalize_stock_code
from src.config import DEFAULT_DIVIDEND_STATS_YEARS, DEFAULT_LOOKBACK_DAYS
from src.tools.net_guard import call_network
from src.tools.capital_change_fetcher import cash_dividend_per_10_shares
from src.utils.logger import manager

logger = manager.get_logger("Agent.MarketData", "market_data.log")


def _ensure_market_prefix(stock_code: str) -> str:
    """
    确保股票代码带有市场前缀

    根据代码范围自动判断交易所并补充前缀：
    - SZ (深圳): 000xxx, 001xxx, 002xxx, 003xxx, 200xxx, 300xxx, 301xxx
    - SH (上海): 600xxx, 601xxx, 603xxx, 605xxx, 688xxx, 689xxx
    - BJ (北京): 4xxxxx, 8xxxxx, 920xxx

    Args:
        stock_code: 6 位股票代码，如 "000423" 或 "SZ000423"

    Returns:
        带市场前缀的股票代码，如 "SZ000423"
    """
    code = _normalize_stock_code(stock_code)

    # 已在外部做了标准化，此时 code 一定是 6 位纯数字
    if code.startswith(("000", "001", "002", "003", "200", "300", "301")):
        return "SZ" + code
    elif code.startswith(("600", "601", "603", "605", "688", "689")):
        return "SH" + code
    elif code.startswith(("4", "8", "920")):
        return "BJ" + code
    else:
        # 未知代码，默认深交所
        logger.warning(f"未知股票代码 {code}，默认使用深交所")
        return "SZ" + code


def get_stock_basic_info(stock_code: str) -> Dict[str, Any]:
    """
    获取股票基础信息（名称、行业、地区、上市日期等）

    使用 akshare 获取股票基础信息，只返回 xq.md 中标记为"是否返回"=1 的字段。

    Args:
        stock_code: 6 位股票代码，如 "000423" 或 "SZ000423"

    Returns:
        {
            "org_name_cn": str,              # 公司中文全称
            "org_short_name_cn": str,        # 公司中文简称
            "main_operation_business": str,  # 主营业务
            "operating_scope": str,          # 经营范围
            "org_cn_introduction": str,      # 公司简介
            "org_website": str,              # 官网
            "listed_date": str,              # 上市日期（时间戳）
            "provincial_name": str,          # 所在省份
            "classi_name": str,              # 分类名称
            "affiliate_industry": dict,      # 所属行业 {"ind_code": str, "ind_name": str}
            "error": str | None
        }
    """
    RETURN_FIELDS = {
        "org_name_cn",
        "org_short_name_cn",
        "main_operation_business",
        "operating_scope",
        "org_cn_introduction",
        "org_website",
        "listed_date",
        "provincial_name",
        "classi_name",
        "affiliate_industry",
    }

    code = _ensure_market_prefix(stock_code)
    result: Dict[str, Any] = {field: "" for field in RETURN_FIELDS}

    try:
        # 从雪球获取股票基础信息
        stock_individual_basic_info_xq_df = call_network(ak.stock_individual_basic_info_xq, symbol=code)
    except Exception as exc:
        logger.error(traceback.format_exc())
        result["error"] = str(exc)
        return result

    try:
        if stock_individual_basic_info_xq_df is None or stock_individual_basic_info_xq_df.empty:
            logger.warning("akshare 返回空的股票基础信息: %s", code)
            result["error"] = "empty response"
            return result
        for _, row in stock_individual_basic_info_xq_df.iterrows():
            if row.get("item") in RETURN_FIELDS:
                result[row["item"]] = row.get("value")
        return result
    except Exception as exc:
        logger.error("解析股票基础信息失败 %s: %s", code, exc)
        logger.error(traceback.format_exc())
        result["error"] = str(exc)
        return result


def get_stock_financial_indicator(
    stock_code: str,
    start_year: Optional[str] = None,
) -> Dict[str, Any]:
    """
    获取股票主要财务指标

    使用 akshare 的 stock_financial_analysis_indicator 接口，
    数据来源：新浪财经-财务分析-财务指标

    Args:
        stock_code: 6 位股票代码，如 "000423" 或 "600004"
        start_year: 开始查询的年份，默认近 5 年

    Returns:
        {
            "stock_code": str,
            "start_year": str,
            "data": List[Dict],  # 每行数据，key 为字段名，value 为值
            "fields": List[str],  # 所有字段名列表
            "count": int,         # 数据行数
            "error": str | None
        }
    """
    code = _normalize_stock_code(stock_code)
    if start_year is None:
        start_year = str(datetime.date.today().year - 5)

    result: Dict[str, Any] = {
        "stock_code": code,
        "start_year": start_year,
        "data": [],
        "fields": [],
        "count": 0,
        "error": None,
    }

    try:
        df = call_network(ak.stock_financial_analysis_indicator, symbol=code, start_year=start_year)
        if df is None or df.empty:
            logger.warning(f"财务指标数据为空: {code}")
            return result

        # 字段名列表
        result["fields"] = list(df.columns)

        # 数据行
        for _, row in df.iterrows():
            record = {}
            for col in df.columns:
                val = row[col]
                # 转换 numpy/pandas 类型为 Python 原生类型
                if hasattr(val, "item"):
                    val = val.item()
                elif hasattr(val, "to_pydatetime"):
                    val = str(val.to_pydatetime()) if not pd.isna(val) else None
                record[col] = (
                    None if (val is None or (isinstance(val, float) and val != val)) else val
                )
            result["data"].append(record)

        result["count"] = len(result["data"])
        logger.info(
            f"财务指标获取成功: {code}, {result['count']} 条, {len(result['fields'])} 个字段"
        )

    except Exception as e:
        result["error"] = str(e)
        logger.error(f"获取财务指标失败 {code}: {e}")
        logger.error(traceback.format_exc())

    return result


def get_dividend_history(stock_code: str) -> List[Dict[str, Any]]:
    """
    获取股票历史分红与配股数据

    Args:
        stock_code: 6 位股票代码

    Returns:
        按公告日期降序排列的事件列表，每项包含：
        - report_date:    分红/配股方案公告日
        - dividend_date:  除权除息日
        - cash_per_share: 每股分红（元，税前），仅分红事件有值
        - allotment_price: 配股价格（元），仅配股事件有值
        - allotment_ratio: 配股比例（如 10配3），仅配股事件有值
        - payout_ratio:   方案说明
        - event_type:     事件类型 ("分红" 或 "配股")
    """
    code = _normalize_stock_code(stock_code)
    records = []

    def _s(v):
        return str(v).strip() if v is not None else ""

    def _f(v, default=0.0):
        try:
            fv = float(str(v).replace(",", ""))
            return fv if fv == fv else default
        except (TypeError, ValueError):
            return default

    try:
        # 查询分红记录
        df_dividend = call_network(ak.stock_history_dividend_detail, symbol=code, indicator="分红")
        if df_dividend is not None and not df_dividend.empty:
            for _, row in df_dividend.iterrows():
                records.append({
                    "report_date": _s(row.get("公告日期", "")),
                    "dividend_date": _s(row.get("除权除息日", "")),
                    "cash_per_share": cash_dividend_per_10_shares(row) / 10,
                    "allotment_price": None,
                    "allotment_ratio": None,
                    "payout_ratio": _s(row.get("方案说明", "")),
                    "event_type": "分红",
                })

        # 查询配股记录
        df_allotment = call_network(ak.stock_history_dividend_detail, symbol=code, indicator="配股")
        if df_allotment is not None and not df_allotment.empty:
            for _, row in df_allotment.iterrows():
                records.append({
                    "report_date": _s(row.get("公告日期", "")),
                    "dividend_date": _s(row.get("除权除息日", "")),
                    "cash_per_share": None,
                    "allotment_price": _f(row.get("配股价格", 0)),
                    "allotment_ratio": _s(row.get("配股比例", "")),
                    "payout_ratio": _s(row.get("方案说明", "")),
                    "event_type": "配股",
                })

        if not records:
            logger.warning(f"无分红或配股历史数据: {code}")
            return []

        records.sort(key=lambda x: x["report_date"], reverse=True)
        logger.info(f"分红与配股历史获取成功: {code}, 共 {len(records)} 条")
        return records

    except Exception as e:
        logger.error(f"获取分红与配股历史失败 {code}: {e}")
        return []


def get_stock_pe_pb_history(
    stock_code: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    adjust: str = "",
) -> List[Dict[str, Any]]:
    """
    获取股票指定日期范围内的PB和PE变化

    使用 stock_zh_a_hist 获取历史行情数据（支持复权方式），
    使用 stock_zh_valuation_baidu 获取市净率(PB)历史数据。

    Args:
        stock_code: 6 位股票代码，如 "000423" 或 "600004"
        start_date: 开始日期，格式 "YYYY-MM-DD"，默认近一年
        end_date: 结束日期，格式 "YYYY-MM-DD"，默认今天
        adjust: 复权方式，""=不复权，"qfq"=前复权，"hfq"=后复权，默认不复权

    Returns:
        按日期升序排列的估值列表，每项包含：
        - date: 交易日（YYYY-MM-DD）
        - close: 收盘价
        - pb: 市净率
        - error: str | None
    """
    code = _normalize_stock_code(stock_code)
    if end_date is None:
        end_date = datetime.date.today().isoformat()
    if start_date is None:
        start_date = (datetime.date.today() - datetime.timedelta(days=DEFAULT_LOOKBACK_DAYS)).isoformat()

    # 转换日期格式为 YYYYMMDD
    start_str = start_date.replace("-", "")
    end_str = end_date.replace("-", "")

    result: List[Dict[str, Any]] = []

    try:
        # 获取历史行情数据（支持复权方式）
        df = call_network(
            ak.stock_zh_a_hist,
            symbol=code,
            period="daily",
            start_date=start_str,
            end_date=end_str,
            adjust=adjust,
        )

        if df is None or df.empty:
            logger.warning(f"历史行情数据为空: {code}, adjust={adjust}")
            return result

        def load_valuation(indicator: str) -> dict[str, float]:
            try:
                frame = call_network(ak.stock_zh_valuation_baidu, symbol=code, indicator=indicator, period="全部")
                if frame is None:
                    return {}
                return {
                    str(row["date"])[:10]: float(row["value"])
                    for _, row in frame.iterrows()
                    if pd.notna(row.get("date")) and pd.notna(row.get("value"))
                }
            except Exception as exc:
                logger.warning("获取 %s 历史估值失败 %s: %s", indicator, code, exc)
                return {}

        pb_dict = load_valuation("市净率")
        pe_dict = load_valuation("市盈率(TTM)")

        # 遍历历史数据，匹配 PB
        for _, row in df.iterrows():
            date_val = str(row.get("日期", ""))[:10]
            close = float(row.get("收盘", 0))

            # 匹配 PB 数据
            pb = pb_dict.get(date_val)

            result.append({
                "date": date_val,
                "close": round(close, 2),
                "pb": pb,
                "pe": pe_dict.get(date_val),
            })

        logger.info(f"PE/PB历史获取成功: {code}, adjust={adjust}, 共 {len(result)} 条")

    except Exception as e:
        logger.error(f"获取PE/PB历史失败 {code}: {e}")
        logger.error(traceback.format_exc())
        return [{"error": str(e)}]

    return result


def get_dividend_stats(stock_code: str, years: int = DEFAULT_DIVIDEND_STATS_YEARS) -> Dict[str, Any]:
    """
    按公告日期汇总含当年的最近 `years` 个自然年内的分红。

    该函数历史上由 `dividend_stock_agent` 引用；`market_data_tool`
    模块此前未提供实现，这里基于 `get_dividend_history` 做兜底：

    - 当 akshare 接口异常或返回空数据时，返回所有汇总字段为 0
      （或空字符串）的字典，确保调用方不会因字段缺失而崩溃；
    - 调用方可以检查 `error` 字段判断数据是否完整。
    """
    fallback: Dict[str, Any] = {
        "stock_code": _normalize_stock_code(stock_code),
        "years": years,
        "event_count": 0,
        "total_cash_per_share": 0.0,
        "average_cash_per_share": 0.0,
        "last_cash_per_share": 0.0,
        "events": [],
        "error": None,
    }
    try:
        history = get_dividend_history(stock_code)
    except Exception as exc:  # pragma: no cover - 防御性兜底
        logger.error("获取分红历史失败 %s: %s", stock_code, exc)
        fallback["error"] = str(exc)
        return fallback

    if not history:
        fallback["error"] = "no dividend history"
        return fallback

    today = datetime.date.today()
    first_year = today.year - years + 1
    dividend_events = []
    for event in history:
        if event.get("event_type") != "分红":
            continue
        try:
            announced = datetime.date.fromisoformat(str(event.get("report_date"))[:10])
        except ValueError:
            continue
        if first_year <= announced.year and announced <= today:
            dividend_events.append(event)
    dividend_events.sort(key=lambda event: str(event["report_date"]), reverse=True)
    fallback["events"] = dividend_events
    fallback["event_count"] = len(dividend_events)
    if dividend_events:
        cash_values = [e.get("cash_per_share") or 0.0 for e in dividend_events]
        fallback["total_cash_per_share"] = round(sum(cash_values), 4)
        fallback["average_cash_per_share"] = round(sum(cash_values) / len(cash_values), 4)
        fallback["last_cash_per_share"] = round(cash_values[0], 4)
    return fallback


def get_stock_valuation_history(
    stock_code: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    获取股票估值历史（PE/PB）。

    兼容接口：内部委托给 `get_stock_pe_pb_history`，
    失败时返回空列表。
    """
    try:
        return get_stock_pe_pb_history(stock_code, start_date=start_date, end_date=end_date)
    except Exception as exc:  # pragma: no cover - 防御性兜底
        logger.error("获取估值历史失败 %s: %s", stock_code, exc)
        return [{"error": str(exc)}]


def get_market_data_tools():
    """返回所有市场数据工具函数列表"""
    return [
        get_stock_pe_pb_history,
        get_dividend_history,
        get_stock_financial_indicator,
    ]


def get_stock_market_data(stock_code: str) -> Dict[str, Any]:
    """
    获取股票综合市场数据，供 analysis agents 使用。

    数据来源优先级：
    1. 本地 stock_market_snapshot 表（最近一次写入的快照，含收盘价/PE/PB/总市值）。
       2026-09 起雪球 stock_individual_basic_info_xq 与东财 stock_zh_a_hist 频繁断连，
       DB 快照让 skill 在外网挂掉时仍能拿到一份估值。
    2. akshare 实时（basic_info + pe_pb_history），全失败则 error 字段记录原因。

    返回值结构兼容旧版调用方（dividend skill 会从 pe_pb_history[-1] 取 close/pb，
    从 basic_info 取公司信息）。
    """
    code = _normalize_stock_code(stock_code)
    fallback: Dict[str, Any] = {
        "stock_code": code,
        "basic_info": {},
        "pe_pb_history": [],
        "error": None,
    }

    # 1) DB 快照（最近一次）
    snapshot_row: Optional[Dict[str, Any]] = None
    try:
        from src.tools.stock_market_snapshot_fetcher import load_latest_snapshot
        snap = load_latest_snapshot(code)
        if snap:
            # 把 DB 快照注入到 pe_pb_history 的最后一行，让下游"取最近一日"
            # 的逻辑继续生效。close_price / pb / pe 全部用快照值。
            from datetime import date as _date
            history = fallback["pe_pb_history"]
            history.append({
                "date": snap.get("snapshot_date") or _date.today().isoformat(),
                "close": snap.get("close_price"),
                "pb": snap.get("pb_ratio"),
                "pe": snap.get("pe_ratio"),
                "market_cap": snap.get("total_market_cap"),
                "source": f"db:{snap.get('source')}",
            })
            fallback["pe_pb_history"] = history
            snapshot_row = history[-1]
            # 同时把快照源写入 basic_info（下游 skill 会读 market_cap 等）
            if snap.get("total_market_cap") is not None:
                fallback["basic_info"]["total_mv"] = snap["total_market_cap"]
            fallback["basic_info"]["_snapshot_source"] = snap.get("source")
    except Exception as exc:
        logger.debug("加载 DB 行情快照失败 %s: %s", code, exc)

    # 1.5) DB 日线(stock_daily_price)最新一行:
    # - stock_market_snapshot 不一定有 close_price(接口部分字段可能 NULL)
    #   时,从更稳的 stock_daily_price 取最新 close 作为 current_price 兜底
    # - 适用于 dividend_skill 的 current_price → dividend_yield 必算字段
    try:
        from src.tools.stock_daily_price_fetcher import get_latest_close_price
        db_close = get_latest_close_price(code)
        if db_close is not None:
            # 只在没有 current_price 时补上,优先保证估值来源字段不被覆盖
            if not any(
                isinstance(r, dict) and r.get("close") is not None
                for r in fallback["pe_pb_history"]
            ):
                from datetime import date as _date
                row = {
                    "date": _date.today().isoformat(),
                    "close": db_close,
                    "pb": None,
                    "pe": None,
                    "market_cap": None,
                    "source": "db:stock_daily_price",
                }
                if snapshot_row is not None:
                    # 快照的 close 可能是 NULL(部分数据源只给估值不给收盘价),
                    # 这时用日线补 close —— 但快照里的 PE / PB / 总市值**仍然有效**,
                    # 要继承到这一行。否则这行会把估值字段盖成 None,
                    # 下游"取最近一行"时市盈率 / 市净率就显示 N/A
                    # (实测军信股份 301109:快照有 pe=16.4 / pb=1.64 但无 close)。
                    row["pb"] = snapshot_row.get("pb")
                    row["pe"] = snapshot_row.get("pe")
                    row["market_cap"] = snapshot_row.get("market_cap")
                    row["date"] = snapshot_row.get("date") or row["date"]
                fallback["pe_pb_history"].append(row)
                fallback["basic_info"]["_daily_price_source"] = "stock_daily_price"
    except Exception as exc:
        logger.debug("加载 DB 日线 close_price 失败 %s: %s", code, exc)

    # 2) akshare 实时（失败不抛，仅记 error）
    #
    #    ⚠️ akshare 内部 requests.get **不设 timeout** —— 网络挂住时会无限期
    #    阻塞(实测 pytest 因此卡死 30 分钟)。这里加超时保护,超时就走 DB 快照
    #    兜底(fallback 里已经有 pe_pb_history / basic_info)。
    from src.tools.net_guard import DEFAULT_TIMEOUT, call_with_timeout

    try:
        basic, timed_out = call_with_timeout(
            lambda: get_stock_basic_info(stock_code),
            DEFAULT_TIMEOUT,
        )
        if timed_out:
            logger.warning("获取股票基础信息超时 %s", stock_code)
            if fallback.get("error") is None:
                fallback["error"] = f"获取股票基础信息超时({DEFAULT_TIMEOUT}s)"
        else:
            # basic_info 里已有 _snapshot_source 时不要覆盖公司名/主营等信息；
            # error 字段不进 basic_info，集中在 fallback["error"] 表达。
            for k, v in (basic or {}).items():
                if k.startswith("_") or k == "error":
                    continue
                fallback["basic_info"].setdefault(k, v)
            if isinstance(basic, dict) and basic.get("error"):
                if fallback.get("error") is None:
                    fallback["error"] = basic["error"]
    except Exception as e:  # pragma: no cover - 防御性兜底
        logger.error("获取股票基础信息失败 %s: %s", stock_code, e)
        if fallback.get("error") is None:
            fallback["error"] = str(e)

    try:
        # 仅在 DB 快照缺失时才走 akshare 历史接口
        if not fallback["pe_pb_history"]:
            history, timed_out = call_with_timeout(
                lambda: get_stock_pe_pb_history(stock_code),
                DEFAULT_TIMEOUT,
            )
            if timed_out:
                logger.warning("获取PE/PB历史超时 %s", stock_code)
                if fallback.get("error") is None:
                    fallback["error"] = f"获取PE/PB历史超时({DEFAULT_TIMEOUT}s)"
            else:
                fallback["pe_pb_history"] = history or []
    except Exception as e:  # pragma: no cover - 防御性兜底
        logger.error("获取PE/PB历史失败 %s: %s", stock_code, e)
        if fallback.get("error") is None:
            fallback["error"] = str(e)

    return fallback
