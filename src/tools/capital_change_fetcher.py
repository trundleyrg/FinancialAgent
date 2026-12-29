"""股本变动事件 fetcher。

数据源：
- 主：东方财富 stock_history_dividend_detail (indicator='分红'/'配股')
- 补：巨潮 stock_dividend_cninfo + stock_allotment_cninfo

合并规则：
- key = (stock_code, event_date, event_type)
- 巨潮提供「分红类型」「报告时间」等元信息
- 巨潮没匹配到时，event_type 由字段推断：
    cash>0 且 bonus+capitalized==0 → cash_dividend
    cash==0 且 bonus>0           → bonus_share
    cash==0 且 capitalized>0     → capitalized_share
    都有                          → combination

**年份口径(重要)**：``report_year`` 必须是**利润归属年**(这笔分红分的是哪一年的
利润),不是公告年 —— 「2025 年年度权益分派实施公告」发布于 2026 年年中,分的是
2025 年的利润。巨潮的「报告时间」字段给的正是利润归属年,东财没有这个信息
(只有公告日期),所以:
    - 匹配上巨潮 → 用巨潮的报告时间 ✓
    - 匹配不上巨潮 → **不写这条事件**(见 ``_merge_cninfo_meta``)。
      宁可少一条(分析会明显降级:连续分红年限 0),也不要写错年份 ——
      错年份会让分红率算错,而且是静默的。
"""
import re
from math import isfinite
from datetime import date
from typing import Any, Dict, List, Optional

import akshare as ak
import pandas as pd

from src.config import CAPITAL_EVENT_MATCH_MAX_DAYS
from src.tools.net_guard import call_network
from src.utils.logger import manager

logger = manager.get_logger("Agent.CapitalChangeFetcher", "market_data.log")


def _normalize_stock_code(stock_code: str) -> str:
    code = stock_code.strip().upper()
    for prefix in ("SH", "SZ", "BJ", "SH.", "SZ.", "BJ."):
        if code.startswith(prefix):
            code = code[len(prefix):]
    return code.zfill(6)


def _to_date(v: Any) -> Optional[date]:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    if isinstance(v, date):
        return v
    s = str(v).strip()
    if not s or s in ("NaT", "nan"):
        return None
    return date.fromisoformat(s[:10])


def _report_year_from_cninfo(report_time: Any, fallback_date: Optional[date]) -> int:
    if report_time:
        m = str(report_time)
        # 兼容 4 种巨潮「报告时间」格式：年报 / 中报 / 一季报 / 三季报。
        # 每个 token 都含「年」字，统一替换为「年」分隔符后取首个 4 位数字。
        for token in ("年报", "中报", "一季报", "三季报"):
            m = m.replace(token, "年")
        for part in m.split("年"):
            if part.isdigit() and len(part) == 4:
                return int(part)
    return fallback_date.year if fallback_date else 0


def cash_dividend_per_10_shares(row: Any) -> float:
    """兼容分红明细接口的两种税前派息列名，统一为每 10 股金额。"""
    for column in ("派息", "派息(税前)(元)"):
        try:
            amount = float(str(row.get(column)).replace(",", ""))
        except (TypeError, ValueError):
            continue
        if isfinite(amount):
            return amount
    return 0.0


def _infer_event_type(cash: float, bonus: float, capitalized: float) -> str:
    has_cash = (cash or 0) > 0
    has_bonus = (bonus or 0) > 0
    has_capitalized = (capitalized or 0) > 0
    if has_cash and not has_bonus and not has_capitalized:
        return "cash_dividend"
    if not has_cash and has_bonus and not has_capitalized:
        return "bonus_share"
    if not has_cash and not has_bonus and has_capitalized:
        return "capitalized_share"
    if has_cash or has_bonus or has_capitalized:
        return "combination"
    return "cash_dividend"


def _parse_cninfo_payout_per_10(text: Any) -> Optional[float]:
    """从巨潮「派息比例」解析每 10 股派息额(元)。

    实测有三种写法,都要认:
        '11.6'              (裸数字 —— 巨潮「派息比例」列的实际形态)
        '10派11.6元(含税)'    (说明式)
        '10转2派1.5元'        (送转 + 派现)

    解析不出 → None。

    用途:东财的「派息」列本身就是每 10 股派息(float),可以拿它跟巨潮的
    派息比例做**二次匹配** —— 日期对不上时(东财记的是预案/公告日,巨潮记的是
    实施公告日)仍能对上同一笔分配,从而拿到正确的利润归属年。
    """
    if text is None or (isinstance(text, float) and pd.isna(text)):
        return None
    s = str(text).strip()
    if not s:
        return None
    # '10派11.6元(含税)' / '10转2派1.5元'
    m = re.search(r"派\s*([0-9]*\.?[0-9]+)\s*元", s)
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            return None
    # 裸数字:'11.6'
    if re.fullmatch(r"[0-9]*\.?[0-9]+", s):
        try:
            return float(s)
        except ValueError:
            return None
    return None


def _merge_cninfo_meta(
    events: List[Dict[str, Any]],
    cn_rows: List[Dict[str, Any]],
    stock_code: str,
) -> List[Dict[str, Any]]:
    """把巨潮的元信息(报告时间/分红类型/派息日/登记日)合并进东财事件。

    匹配顺序:
    1. **公告日期**精确匹配(最可靠)
    2. **每 10 股派息额**匹配(日期口径不同时的兜底)

    合并后仍匹配不上巨潮的事件会被**丢弃**(只针对含现金的事件):
    它的利润归属年无从确定,留着只能靠公告年猜 —— 猜错会让分红率算错,
    而且是静默的。丢掉的会在日志里记一条。

    Returns:
        合并(并过滤)后的事件列表。
    """
    by_date: Dict[Any, Dict[str, Any]] = {}
    by_amount: Dict[float, List[Dict[str, Any]]] = {}
    for row in cn_rows:
        ev_date = _to_date(row.get("实施方案公告日期"))
        if ev_date:
            by_date[(stock_code, ev_date)] = row
        amount = _parse_cninfo_payout_per_10(row.get("派息比例"))
        if amount is not None:
            by_amount.setdefault(round(amount, 4), []).append(
                {**row, "_event_date": ev_date}
            )

    kept: List[Dict[str, Any]] = []
    dropped = 0
    for ev in events:
        ev_date = date.fromisoformat(ev["event_date"])
        cn_match = by_date.get((stock_code, ev_date))
        if cn_match is None:
            # 二次匹配:按每 10 股派息额
            amount = ev.get("cash_per_10_shares")
            if amount is not None:
                for cand in by_amount.get(round(float(amount), 4), []):
                    cand_date = cand.get("_event_date")
                    # 同额多次派息时取公告日期最接近的那条
                    if cand_date is None:
                        cn_match = cand
                        break
                    if abs((cand_date - ev_date).days) <= CAPITAL_EVENT_MATCH_MAX_DAYS:
                        cn_match = cand
                        break
        if cn_match is None:
            if (ev.get("cash_per_10_shares") or 0) > 0:
                dropped += 1
                continue
        else:
            ev["report_year"] = _report_year_from_cninfo(
                cn_match.get("报告时间"), ev_date,
            )
            if cn_match.get("实施方案分红说明"):
                ev["scheme_description"] = str(cn_match["实施方案分红说明"])
            pay = _to_date(cn_match.get("派息日"))
            if pay:
                ev["payment_date"] = pay.isoformat()
            rec = _to_date(cn_match.get("股权登记日"))
            if rec:
                ev["record_date"] = rec.isoformat()
            ev["source"] = "merged"
        kept.append(ev)

    if dropped:
        logger.warning(
            "东财分红事件有 %d 条未能从巨潮取得利润归属年,已丢弃"
            "(宁可缺一条也不要写错年份 —— 错年份会静默算错分红率)",
            dropped,
        )
    return kept


def fetch_capital_change_events(
    stock_code: str,
    company_name: Optional[str] = None,
) -> List[Dict[str, Any]]:
    code = _normalize_stock_code(stock_code)
    company_name = company_name or ""
    try:
        df_em_div = call_network(ak.stock_history_dividend_detail, symbol=code, indicator="分红")
    except Exception as e:
        logger.warning("东财分红接口失败 %s: %s", code, e)
        df_em_div = pd.DataFrame()
    try:
        df_em_allot = call_network(ak.stock_history_dividend_detail, symbol=code, indicator="配股")
    except Exception as e:
        logger.warning("东财配股接口失败 %s: %s", code, e)
        df_em_allot = pd.DataFrame()
    try:
        df_cn_div = call_network(ak.stock_dividend_cninfo, symbol=code)
    except Exception as e:
        logger.warning("巨潮分红接口失败 %s: %s", code, e)
        df_cn_div = pd.DataFrame()
    events: List[Dict[str, Any]] = []

    for _, row in df_em_div.iterrows():
        ev_date = _to_date(row.get("公告日期"))
        if not ev_date:
            continue
        cash = cash_dividend_per_10_shares(row)
        bonus = float(row.get("送股") or 0)
        capitalized = float(row.get("转增") or 0)
        events.append({
            "company_name": company_name,
            "stock_code": code,
            "report_year": ev_date.year,
            "report_period": "FY",
            "event_type": _infer_event_type(cash, bonus, capitalized),
            "event_date": ev_date.isoformat(),
            "ex_date": _to_date(row.get("除权除息日")).isoformat() if _to_date(row.get("除权除息日")) else None,
            "record_date": _to_date(row.get("股权登记日")).isoformat() if _to_date(row.get("股权登记日")) else None,
            "payment_date": None,
            "listing_date": _to_date(row.get("红股上市日")).isoformat() if _to_date(row.get("红股上市日")) else None,
            "status": str(row.get("进度") or "").strip() or None,
            "cash_per_10_shares": cash if cash > 0 else None,
            "bonus_shares_per_10": bonus if bonus > 0 else None,
            "capitalized_shares_per_10": capitalized if capitalized > 0 else None,
            "allotment_ratio_per_10": None,
            "allotment_price": None,
            "allotment_shares": None,
            "source": "eastmoney",
            "scheme_description": None,
        })

    cn_rows: List[Dict[str, Any]] = []
    for _, row in df_cn_div.iterrows():
        cn_rows.append({
            "派息比例": row.get("派息比例"),
            "送股比例": row.get("送股比例"),
            "转增比例": row.get("转增比例"),
            "分红类型": row.get("分红类型"),
            "报告时间": row.get("报告时间"),
            "派息日": row.get("派息日"),
            "股权登记日": row.get("股权登记日"),
            "实施方案分红说明": row.get("实施方案分红说明"),
            "实施方案公告日期": row.get("实施方案公告日期"),
        })

    events = _merge_cninfo_meta(events, cn_rows, code)

    for _, row in df_em_allot.iterrows():
        ev_date = _to_date(row.get("公告日期"))
        if not ev_date:
            continue
        ratio_str = str(row.get("配股比例") or "")
        ratio_num = 0.0
        # 「10配3」表示每 10 股可配 3 股；split("配") 通常得到 [base, shares]，
        # 取末位数字部分（容错带「:」/前缀的格式如「配股比例: 10配3」）。
        parts = ratio_str.replace(":", "").split("配")
        for part in reversed(parts):
            if part.isdigit():
                ratio_num = float(part)
                break
        events.append({
            "company_name": company_name,
            "stock_code": code,
            "report_year": ev_date.year,
            "report_period": "FY",
            "event_type": "allotment",
            "event_date": ev_date.isoformat(),
            "ex_date": _to_date(row.get("除权除息日")).isoformat() if _to_date(row.get("除权除息日")) else None,
            "record_date": _to_date(row.get("股权登记日")).isoformat() if _to_date(row.get("股权登记日")) else None,
            "payment_date": None,
            "listing_date": None,
            "status": str(row.get("进度") or "").strip() or None,
            "cash_per_10_shares": None,
            "bonus_shares_per_10": None,
            "capitalized_shares_per_10": None,
            "allotment_ratio_per_10": ratio_num if ratio_num > 0 else None,
            "allotment_price": float(row.get("配股价格") or 0) or None,
            "allotment_shares": None,
            "source": "eastmoney",
            "scheme_description": None,
        })

    logger.info("股本变动事件拉取完成 %s: %d 条", code, len(events))
    return events
