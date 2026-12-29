"""公司业务信息抓取 —— 周期股分析的前提。

**为什么需要它**：财务报表里只有钱,没有「钱是赚什么的」。做周期股分析,
第一步就得知道公司经营什么、收入来自哪些产品、各自毛利率多少 ——
神火股份的电解铝占主营收入 69%、煤炭只占 13%,两者受的价格周期完全不同。

三个联网源(互为备份,任一可用即可):
- 巨潮 ``stock_profile_cninfo``  → 所属行业 / 主营业务 / 经营范围 / 机构简介
- 同花顺 ``stock_zyjs_ths``      → 主营业务 / 产品类型 / 产品名称 / 经营范围
- 东财 ``stock_zygc_em``         → 主营构成明细(按产品/行业/地区,含毛利率)

落库:与 StockMarketSnapshot 同样的考虑 —— akshare 接口频繁断连,
缓存后外网挂掉时 skill 仍能读到上次抓到的业务信息。

用法::

    profile = fetch_company_profile("000933")      # 联网抓,含三源容错
    save_company_profile(profile)                   # 落库
    ctx = load_business_segments("000933")          # 读库
"""
from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Any, Dict, List, Optional

import pandas as pd

from src.db.db_connector import get_db
from src.db.models import CompanyBusinessSegment, CompanyProfile
from src.tools.net_guard import DEFAULT_TIMEOUT, call_with_timeout
from src.utils.logger import manager

logger = manager.get_logger("Tools.CompanyProfileFetcher", "market_data.log")

# 联网抓取的超时(秒)—— akshare 内部不设 timeout,不保护会无限期阻塞。
FETCH_TIMEOUT = DEFAULT_TIMEOUT


def _market_prefix(stock_code: str) -> str:
    """6 位代码 → 带市场前缀(东财接口要求)。

    深市 000/001/002/003/300 → SZ;沪市 600/601/603/605/688/689 → SH;
    创业板 300 → SZ;北交所 8xx/4xx → BJ。
    """
    code = (stock_code or "").strip().zfill(6)
    if code.startswith(("60", "68", "9", "5", "11")):
        return f"SH{code}"
    if code.startswith(("4", "8")):
        return f"BJ{code}"
    return f"SZ{code}"


def _clean(v: Any, limit: Optional[int] = None) -> Optional[str]:
    """去空白 / 截断过长文本(经营范围常有几千字)。"""
    if v is None:
        return None
    s = str(v).strip()
    if not s or s.lower() in ("nan", "none", "null"):
        return None
    if limit and len(s) > limit:
        s = s[:limit].rstrip() + "…"
    return s


def _num(v: Any) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f:  # NaN
        return None
    return f


# 各数据源对应的**公开网页** —— 报告末尾的「参考链接」章节要引用,
# 让读者能自己去核对报告里的业务信息(那部分不是从本地数据库读出来的)。
SOURCE_PAGES: Dict[str, str] = {
    "cninfo": "https://www.cninfo.com.cn/new/disclosure/stock?stockCode={code}",
    "ths": "https://basic.10jqka.com.cn/new/{code}/operate.html",
    "zygc_em": (
        "https://emweb.securities.eastmoney.com/PC_HSF10/BusinessAnalysis/"
        "Index?type=web&code={market}#"
    ),
}

SOURCE_LABELS: Dict[str, str] = {
    "cninfo": "巨潮资讯 · 公司概况(所属行业 / 主营业务 / 经营范围 / 机构简介)",
    "ths": "同花顺 F10 · 主营介绍(主营业务 / 产品类型 / 产品名称)",
    "zygc_em": "东方财富 · 主营构成(按产品 / 行业 / 地区的收入、占比与毛利率)",
}


def source_page_url(source: str, stock_code: str) -> Optional[str]:
    """数据源 → 公开网页 URL(读者可自行核对)。"""
    template = SOURCE_PAGES.get(source)
    if not template:
        return None
    code = (stock_code or "").strip().zfill(6)
    return template.format(code=code, market=_market_prefix(code))


# ──────────────────────────────────────────────────────────────────────────────
# 联网抓取
# ──────────────────────────────────────────────────────────────────────────────


def fetch_company_profile(stock_code: str) -> Dict[str, Any]:
    """联网抓公司概况(巨潮 + 同花顺,互为备份)。

    Returns:
        概况 dict;两个源都失败时返回 {} (调用方应降级,不能崩)。
    """
    if not stock_code:
        return {}
    code = stock_code.strip().zfill(6)

    profile: Dict[str, Any] = {"stock_code": code}
    sources: List[str] = []

    # ── 巨潮公司概况 ──
    try:
        import akshare as ak

        df, timed_out = call_with_timeout(
            lambda: ak.stock_profile_cninfo(symbol=code)
        )
        if timed_out:
            logger.warning("巨潮公司概况抓取超时 %s", code)
        elif df is not None and not df.empty:
            row = df.iloc[0]
            profile["company_name"] = _clean(row.get("公司名称"))
            profile["industry"] = _clean(row.get("所属行业"))
            profile["main_business"] = _clean(row.get("主营业务"), 600)
            profile["business_scope"] = _clean(row.get("经营范围"), 800)
            profile["company_intro"] = _clean(row.get("机构简介"), 800)
            sources.append("cninfo")
    except Exception as exc:
        logger.warning("巨潮公司概况抓取失败 %s: %s", code, exc)

    # ── 同花顺主营介绍(补巨潮没有的产品类型 / 产品名称)──
    try:
        import akshare as ak

        df, timed_out = call_with_timeout(
            lambda: ak.stock_zyjs_ths(symbol=code)
        )
        if timed_out:
            logger.warning("同花顺主营介绍抓取超时 %s", code)
        elif df is not None and not df.empty:
            row = df.iloc[0]
            profile["main_business"] = profile.get("main_business") or _clean(
                row.get("主营业务"), 600,
            )
            profile["business_scope"] = profile.get("business_scope") or _clean(
                row.get("经营范围"), 800,
            )
            profile["product_types"] = _clean(row.get("产品类型"), 500)
            profile["product_names"] = _clean(row.get("产品名称"), 1000)
            sources.append("ths")
    except Exception as exc:
        logger.warning("同花顺主营介绍抓取失败 %s: %s", code, exc)

    if sources:
        profile["source"] = "+".join(sources)
        # 记录每个成功源的公开网页(报告末尾「参考链接」章节要引用)
        profile["source_pages"] = [
            {
                "source": s,
                "label": SOURCE_LABELS.get(s, s),
                "url": source_page_url(s, code),
            }
            for s in sources
        ]
    else:
        logger.warning("公司概况全部数据源失败 %s", code)
        return {}
    return profile


def fetch_business_segments(stock_code: str) -> List[Dict[str, Any]]:
    """联网抓主营构成明细(东财),**多期**。

    东财接口要带市场前缀(SZ000933 / SH600519),用纯 6 位代码会返回
    缺字段的响应(实测报 KeyError: 'zygcfx')。

    Returns:
        [{report_date, segment_type, item_name, revenue, revenue_ratio, ...}, ...]
        抓取失败返回 []。
    """
    if not stock_code:
        return []
    code = stock_code.strip().zfill(6)
    try:
        import akshare as ak

        df, timed_out = call_with_timeout(
            lambda: ak.stock_zygc_em(symbol=_market_prefix(code))
        )
        if timed_out:
            logger.warning("东财主营构成抓取超时 %s", code)
            return []
    except Exception as exc:
        logger.warning("东财主营构成抓取失败 %s: %s", code, exc)
        return []

    if df is None or df.empty:
        logger.warning("东财主营构成为空 %s", code)
        return []

    out: List[Dict[str, Any]] = []
    for _, row in df.iterrows():
        rd = row.get("报告日期")
        if pd.isna(rd):
            continue
        if isinstance(rd, str):
            try:
                rd = datetime.fromisoformat(rd.strip().replace("/", "-")).date()
            except ValueError:
                continue
        elif isinstance(rd, datetime):
            rd = rd.date()
        item = {
            "stock_code": code,
            "report_date": rd if isinstance(rd, date) else None,
            "segment_type": _clean(row.get("分类类型")),
            "item_name": _clean(row.get("主营构成")),
            "revenue": _num(row.get("主营收入")),
            "revenue_ratio": _num(row.get("收入比例")),
            "cost": _num(row.get("主营成本")),
            "cost_ratio": _num(row.get("成本比例")),
            "profit": _num(row.get("主营利润")),
            "profit_ratio": _num(row.get("利润比例")),
            "gross_margin": _num(row.get("毛利率")),
            "source": "akshare_zygc_em",
        }
        if item["report_date"] is None or not item["item_name"]:
            continue
        out.append(item)
    return out


# ──────────────────────────────────────────────────────────────────────────────
# 落库 / 读库
# ──────────────────────────────────────────────────────────────────────────────


def save_company_profile(profile: Dict[str, Any]) -> bool:
    """公司概况落库(同一 stock_code 覆盖)。"""
    if not profile or not profile.get("stock_code"):
        return False
    data = {k: v for k, v in profile.items() if k != "id"}
    data.setdefault("source", "unknown")
    try:
        conn = get_db().sql
        conn.execute("DELETE FROM company_profile WHERE stock_code = ?",
                     [data["stock_code"]])
        conn.execute(
            "INSERT INTO company_profile "
            "(stock_code, company_name, industry, main_business, business_scope, "
            " company_intro, product_types, product_names, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                data["stock_code"], data.get("company_name"), data.get("industry"),
                data.get("main_business"), data.get("business_scope"),
                data.get("company_intro"), data.get("product_types"),
                data.get("product_names"), data.get("source"),
            ],
        )
        return True
    except Exception as exc:
        logger.warning("公司概况落库失败 %s: %s", profile.get("stock_code"), exc)
        return False


def save_business_segments(segments: List[Dict[str, Any]]) -> int:
    """主营构成落库(按 stock+报告期+类型+项目 去重覆盖)。"""
    if not segments:
        return 0
    saved = 0
    try:
        conn = get_db().sql
        for seg in segments:
            conn.execute(
                "DELETE FROM company_business_segment "
                "WHERE stock_code=? AND report_date=? AND segment_type=? "
                "AND item_name=?",
                [
                    seg["stock_code"], seg["report_date"],
                    seg["segment_type"], seg["item_name"],
                ],
            )
            conn.execute(
                "INSERT INTO company_business_segment "
                "(stock_code, report_date, segment_type, item_name, revenue, "
                " revenue_ratio, cost, cost_ratio, profit, profit_ratio, "
                " gross_margin, source) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    seg["stock_code"], seg["report_date"], seg["segment_type"],
                    seg["item_name"], seg.get("revenue"), seg.get("revenue_ratio"),
                    seg.get("cost"), seg.get("cost_ratio"), seg.get("profit"),
                    seg.get("profit_ratio"), seg.get("gross_margin"),
                    seg.get("source", "akshare_zygc_em"),
                ],
            )
            saved += 1
        return saved
    except Exception as exc:
        logger.warning("主营构成落库失败: %s", exc)
        return saved


def load_company_profile(stock_code: str) -> Optional[Dict[str, Any]]:
    """读库里缓存的公司概况;没有返回 None。"""
    if not stock_code:
        return None
    try:
        conn = get_db().sql
        row = conn.execute(
            "SELECT stock_code, company_name, industry, main_business, "
            "business_scope, company_intro, product_types, product_names, source "
            "FROM company_profile WHERE stock_code = ?",
            [stock_code.strip().zfill(6)],
        ).fetchone()
        if not row:
            return None
        keys = (
            "stock_code", "company_name", "industry", "main_business",
            "business_scope", "company_intro", "product_types",
            "product_names", "source",
        )
        return dict(zip(keys, row))
    except Exception as exc:
        logger.warning("公司概况读取失败 %s: %s", stock_code, exc)
        return None


def load_business_segments(
    stock_code: str,
    latest_only: bool = True,
) -> List[Dict[str, Any]]:
    """读库里缓存的主营构成。

    Args:
        latest_only: True → 只返回最新一期(分析用);False → 全部期(看结构变化)。
    """
    if not stock_code:
        return []
    code = stock_code.strip().zfill(6)
    try:
        conn = get_db().sql
        sql = (
            "SELECT stock_code, report_date, segment_type, item_name, revenue, "
            "revenue_ratio, cost, cost_ratio, profit, profit_ratio, "
            "gross_margin, source FROM company_business_segment "
            "WHERE stock_code = ?"
        )
        params: List[Any] = [code]
        if latest_only:
            sql += " AND report_date = (SELECT MAX(report_date) FROM company_business_segment WHERE stock_code = ?)"
            params.append(code)
        sql += " ORDER BY segment_type, revenue_ratio DESC"
        rows = conn.execute(sql, params).fetchall()
    except Exception as exc:
        logger.warning("主营构成读取失败 %s: %s", stock_code, exc)
        return []
    keys = (
        "stock_code", "report_date", "segment_type", "item_name", "revenue",
        "revenue_ratio", "cost", "cost_ratio", "profit", "profit_ratio",
        "gross_margin", "source",
    )
    return [dict(zip(keys, r)) for r in rows]


def refresh_company_business(stock_code: str) -> Dict[str, Any]:
    """联网抓 + 落库(公司概况 + 主营构成)。

    Returns:
        {"profile": {...} | None, "segments": [...], "fetched": bool}
    """
    profile = fetch_company_profile(stock_code)
    if profile:
        save_company_profile(profile)
    segments = fetch_business_segments(stock_code)
    if segments:
        save_business_segments(segments)
    return {
        "profile": profile or None,
        "segments": segments,
        "fetched": bool(profile or segments),
    }
