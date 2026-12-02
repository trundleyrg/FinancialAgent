"""红利股 skill 专属工具：从财务数据提取分红信息，DB 优先读分红统计。"""
from __future__ import annotations

import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

import pandas as pd

from src.db.db_connector import get_db
from src.tools.market_data_tool import get_dividend_stats

logger = logging.getLogger("Skills.Dividend")


# dividend skill 真正消费的所有字段（来自 extract_dividend_info +
# calculate_profitability/liquidity/solvency）。送进 LLM prompt 前用
# filter_financial_data 过滤掉无关字段以减小体积 — MiniMax M3.1-Flash-Preview
# 在 sys prompt 含全量 230 字段时会静默回空响应（~10K 字符触发），过滤后通常 < 2K。
DIVIDEND_RELEVANT_FIELDS: Dict[str, list] = {
    "balance_sheet": [
        "total_assets", "total_liabilities",
        "total_owners_equity", "total_equity",
        "current_assets", "current_liabilities",
        "monetary_funds", "inventory",
    ],
    "income_statement": [
        "operating_revenue",
        "gross_profit", "operating_costs", "operating_cost",
        "net_profit", "net_profit_attributable_to_parent", "total_profit",
        "operating_profit", "ebit",
        "interest_expense", "financial_expenses", "equity",
    ],
    "cash_flow": [
        "net_cash_from_operations", "operating_cash_flow",
        "cash_for_dividend_and_interest",
        "cash_for_fixed_assets",
    ],
}


def filter_financial_data(financial_data: Dict[str, Any]) -> Dict[str, Any]:
    """把全量财务数据过滤到 dividend skill 真正消费的字段。

    保留 None 值字段（None 会序列化为 null，便于 LLM 看出字段缺失）；
    完全缺失的字段则不写入 dict。
    """
    result: Dict[str, Any] = {}
    for table, fields in DIVIDEND_RELEVANT_FIELDS.items():
        raw = financial_data.get(table) or {}
        result[table] = {k: raw.get(k) for k in fields if k in raw}
    return result


def _pick_net_profit(income_statement: Dict[str, Any]) -> float:
    """净利润字段在 PDF 中常用别名：net_profit_attributable_to_parent / net_profit / total_profit。

    优先级：**归母口径** → 合并口径 → 总利润。

    为什么归母优先：这个值是**分红率的分母**，而官方口径是
    「现金分红占归属于上市公司普通股股东的净利润的比率」(年报
    「利润分配预案」章节披露)。用合并净利(含少数股东损益)会让分红率
    偏低 —— 实测 600285 2025:
        归母净利 759,503,032.53 → 82.14%  ✓ 官方
        合并净利 762,447,855.85 → 81.82%  ✗
    """
    for key in ("net_profit_attributable_to_parent", "net_profit", "total_profit"):
        v = income_statement.get(key)
        if v is not None:
            try:
                return float(v)
            except (TypeError, ValueError):
                continue
    return 0.0


def _compute_dividend_stability_years(
    stock_code: str, current_year: int, period: str = "FY",
) -> int:
    """从 capital_change_events 推算截至 current_year 的连续分红年数。

    算法：从 current_year 往前逐 year 查找 cash_dividend 事件，只要该年
    有任意一笔 cash_per_10_shares > 0 的事件，年数 +1；遇到首断则停止。
    """
    try:
        conn = get_db()._duckdb_conn
    except Exception:
        return 0
    years = 0
    for back in range(0, 10):
        year = current_year - back
        row = conn.execute(
            """
            SELECT COUNT(*) FROM capital_change_events
            WHERE stock_code = ?
              AND report_year = ?
              AND report_period = ?
              AND event_type = 'cash_dividend'
              AND cash_per_10_shares IS NOT NULL
              AND cash_per_10_shares > 0
            """,
            [stock_code, year, period],
        ).fetchone()
        if row and row[0] > 0:
            years += 1
        else:
            break
    return years


def _compute_payout_from_events(
    events: list[dict[str, Any]],
    total_shares: float | None,
    net_profit: float | None,
) -> float | None:
    """从申报分红事件算分红率(%):分红总额 / net_profit × 100。

    分红总额优先用事件里的 ``cash_dividend_total``(公告直接披露的
    「现金分红总额」),没有才回退到 ``(cash_per_10_shares/10) × total_shares``。
    两者口径不同(公告按参与分配股数折算,total_shares 是含回购股的年末总股本),
    混用会让分子偏大 —— 实测东阿阿胶偏大 1.56%。

    只统计 event_type ∈ ('cash_dividend', 'combination') 且含现金的事件,
    其他事件类型(送股/转增/配股)跳过,因为它们不含现金。
    同一年内年度分配 + 半年度分配一并累加。

    返回 None 时调用方应退回到现金流字段(``cash_for_dividend_and_interest``)。
    """
    if not events:
        return None
    if net_profit is None or net_profit <= 0:
        return None
    total = _sum_dividend_from_events(events, total_shares)
    if total is None or total <= 0:
        return None
    return round(total / net_profit * 100, 2)


def _is_financial_data_empty(
    financial_data: dict[str, Any] | None,
    keys: tuple[str, ...] = (
        "balance_sheet", "income_statement", "cash_flow",
    ),
) -> bool:
    """判断财务数据是否实质为空(所有 3 张表都没有任何非 None 字段)。

    用于 fail-fast:PDF 解析失败或数据未入库时,3 张表全空,
    不让 skill 继续算 0% 噪音指标并写入 DB / markdown。
    """
    if not financial_data:
        return True
    for key in keys:
        table = financial_data.get(key)
        if isinstance(table, dict) and any(v is not None for v in table.values()):
            return False
    return True


def _sum_dividend_from_events(
    events: list[dict[str, Any]],
    total_shares: float | None,
) -> float | None:
    """从申报分红事件算申报分红总额(元)。

    优先用事件里的 ``cash_dividend_total``(公告直接披露的「现金分红总额」),
    没有才回退到 ``(cash_per_10_shares / 10) × total_shares`` 反推。

    为什么要优先用公告总额:公告的「每10股派 X 元」是按**参与分配股数**
    (总股本剔除回购专户后)折算的,而这里的 total_shares 来自 share_structure
    的**年末总股本**(含回购股)。两个口径混用会让分子系统性偏大 ——
    实测东阿阿胶 2020-2022 三年偏大 1.56%,分红率算成 98.0% 而官方是 96.52%。

    同一年内年度分配与半年度分配是**两笔**独立的分红,这里一并累加
    (口径:当年实际现金分红总额)。

    与 ``_compute_payout_from_events`` 同口径但**不**做百分比/舍入,返回原始绝对金额。
    返回 None 时调用方应退回到现金流字段。
    """
    if not events:
        return None
    total: float = 0.0
    has_any = False
    for ev in events:
        ev_type = ev.get("event_type")
        if ev_type not in ("cash_dividend", "combination"):
            continue
        # 优先:公告披露的现金分红总额(权威分子,无口径歧义)
        amt = ev.get("cash_dividend_total")
        if amt is not None and float(amt) > 0:
            total += float(amt)
            has_any = True
            continue
        # 回退:每10股派息 × 总股本(老数据没有 cash_dividend_total)
        cps = ev.get("cash_per_10_shares")
        if cps is None or cps <= 0 or not total_shares or total_shares <= 0:
            continue
        total += float(cps) / 10.0 * float(total_shares)
        has_any = True
    return total if has_any else None


def _fmt_split_qty(qty: float) -> str:
    """10送/转数量显示:整数无小数,小数保留 1 位。例:3.0→"3"、2.5→"2.5"。"""
    if qty == int(qty):
        return str(int(qty))
    return f"{qty:.1f}"


def compute_debt_breakdown(
    bs_dict: dict[str, Any],
) -> tuple[float, float, float, float, float]:
    """把合并资产负债表的负债拆成「有息」+「无息」两类。

    有息负债(Interest-bearing debt)严格定义口径:
        - 短期借款 / 向央行借款 / 拆入资金(金融企业)
        - 应付债券 / 优先股(债券下) / 永续债(债券下)
        - 长期借款
        - 一年内到期的非流动负债(通常是长期借款/债券转入流动的部分)
        - 租赁负债(2019 版新增,有息)
        - 应付利息(已计提未付)

    简化分类 — 字段缺失时按 0 处理,不抛错。
        应付票据 / 长期应付款 视企业而定(可带息可商业承兑),
        本函数暂未计入有息(保守处理);若业务需要可加。

    ⚠️ total_liabilities fallback:
        部分 PDF 解析漏掉 total_liabilities(000423 实测):
        - 优先用 total_liabilities
        - 缺失时用 total_current_liabilities + total_non_current_liabilities
        - 再不行用 total_liabilities_and_owners_equity - total_owners_equity
        - 都没有 → 0(此时 interest = 0,non_interest = 0)

    Args:
        bs_dict: 一行合并资产负债表的字段 dict(列名 → 数值),
                可以是 Peewee instance.__dict__、duckdb row、或 dict。

    Returns:
        (interest_bearing, non_interest_bearing, total_liabilities,
         interest_pct, non_interest_pct) — 金额单位「元」,
         百分比为 0–100 的浮点。
    """
    interest_fields = (
        "short_term_borrowings",
        "borrowings_from_central_bank",
        "funds_borrowed",
        "trading_financial_liabilities",
        "non_current_liabilities_due_within_one_year",
        "long_term_borrowings",
        "bonds_payable",
        "preferred_stock_bonds",
        "perpetual_bonds",
        "lease_liabilities",
        "interest_payable",
    )
    interest = sum(
        float(bs_dict.get(f) or 0) for f in interest_fields
    )

    # total_liabilities 多级 fallback(PDF 解析漏字段时降级)
    total = float(bs_dict.get("total_liabilities") or 0)
    if total <= 0:
        cur = bs_dict.get("total_current_liabilities")
        non_cur = bs_dict.get("total_non_current_liabilities")
        if cur is not None or non_cur is not None:
            total = float(cur or 0) + float(non_cur or 0)
    if total <= 0:
        total_eq = bs_dict.get("total_liabilities_and_owners_equity")
        equity = bs_dict.get("total_owners_equity")
        if total_eq is not None and equity is not None:
            total = float(total_eq) - float(equity)

    non_interest = max(total - interest, 0.0)

    if total > 0:
        interest_pct = round(interest / total * 100, 2)
        non_interest_pct = round(non_interest / total * 100, 2)
    else:
        interest_pct = 0.0
        non_interest_pct = 0.0

    return interest, non_interest, total, interest_pct, non_interest_pct


def compute_revenue_profit_changes(
    multi_year_summary: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """按年份排序算营收 / 归母净利润的 YoY 增速 + CAGR(首年→末年)。

    Args:
        multi_year_summary: {year_str: {"operating_revenue": float,
                              "net_profit": float}}

    Returns:
        {
            "years": [year_str, ...]    # 排序后年份
            "revenue_yoy": [pct, ...]    # 同 years 顺序,首年 = None/0
            "net_profit_yoy": [pct, ...] # 同上
            "revenue_cagr": float        # 首年→末年 CAGR,数据不足返 0
            "net_profit_cagr": float     # 同上(低基数股票需谨慎解读)
        }
    """
    years = sorted(multi_year_summary.keys())
    revenue_yoy: list[float] = []
    profit_yoy: list[float] = []

    for i, y in enumerate(years):
        m = multi_year_summary.get(y) or {}
        rev = m.get("operating_revenue")
        prof = m.get("net_profit")
        if i == 0 or rev is None or rev <= 0:
            revenue_yoy.append(0.0)
        else:
            prev_rev = (multi_year_summary.get(years[i - 1]) or {}).get(
                "operating_revenue"
            )
            if prev_rev and prev_rev > 0:
                revenue_yoy.append(round((rev - prev_rev) / prev_rev * 100, 2))
            else:
                revenue_yoy.append(0.0)

        if i == 0 or prof is None or prof <= 0:
            profit_yoy.append(0.0)
        else:
            prev_prof = (multi_year_summary.get(years[i - 1]) or {}).get(
                "net_profit"
            )
            if prev_prof and prev_prof > 0:
                profit_yoy.append(round((prof - prev_prof) / prev_prof * 100, 2))
            else:
                profit_yoy.append(0.0)

    # CAGR:首年→末年(年数 = len-1)
    def _cagr(first, last, n_years):
        if first is None or last is None or first <= 0 or last <= 0 or n_years <= 0:
            return 0.0
        return round(((last / first) ** (1 / n_years) - 1) * 100, 2)

    n = len(years) - 1
    rev_cagr = 0.0
    profit_cagr = 0.0
    if n > 0:
        first_rev = (multi_year_summary.get(years[0]) or {}).get("operating_revenue")
        last_rev = (multi_year_summary.get(years[-1]) or {}).get("operating_revenue")
        rev_cagr = _cagr(first_rev, last_rev, n)

        first_profit = (multi_year_summary.get(years[0]) or {}).get("net_profit")
        last_profit = (multi_year_summary.get(years[-1]) or {}).get("net_profit")
        profit_cagr = _cagr(first_profit, last_profit, n)

    return {
        "years": years,
        "revenue_yoy": revenue_yoy,
        "net_profit_yoy": profit_yoy,
        "revenue_cagr": rev_cagr,
        "net_profit_cagr": profit_cagr,
    }


def _build_dividend_extra_columns(
    multi_year_summary: dict[str, dict[str, Any]],
    events_by_year: dict[str, list[dict[str, Any]]] | None,
    total_shares_by_year: dict[str, float] | None,
    debt_by_year: dict[str, dict[str, Any]] | None = None,  # noqa: ARG001 保留参数向后兼容
) -> dict[str, list[Any]]:
    """给趋势表追加列(不影响 3 列 chart series):

    4 列:
    - 分红总金额(亿元):events 路径优先,退到 cash_for_dividend_and_interest 字段
    - 拆股情况:"10送X转Y" / "10送X" / "10转Y" / "无"
    - 营收YoY(%):当年营收 ÷ 上年 - 1(首年=0)
    - 净利YoY(%):当年归母净利 ÷ 上年 - 1

    注:**有息/无息负债数据不在此表展示**,改由独立的
    ``render_debt_structure_chart`` + 单独 dataframe 在 markdown
    二、负债结构(有息 vs 无息)section 展示,与分红率表格分离。

    返回的 list 顺序与 ``sorted(multi_year_summary.keys())`` 对齐,直接
    喂给 ``pd.DataFrame[列名] = ...`` 即可扩展表格。
    """
    years = sorted(multi_year_summary.keys())
    amounts: list[float] = []
    splits: list[str] = []
    revenue_yoy: list[float] = []
    profit_yoy: list[float] = []

    # 先算 YoY(只依赖 multi_year_summary)
    changes = compute_revenue_profit_changes(multi_year_summary)
    revenue_yoy = changes["revenue_yoy"]
    profit_yoy = changes["net_profit_yoy"]

    for y in years:
        events = (events_by_year or {}).get(str(y), [])
        shares = (total_shares_by_year or {}).get(str(y))

        # 分红总金额:events 算的绝对金额(元)→ 亿元
        total_yuan = _sum_dividend_from_events(events, shares)
        if total_yuan is None or total_yuan <= 0:
            cash_div = (multi_year_summary.get(y) or {}).get(
                "cash_for_dividend_and_interest"
            )
            total_yuan = float(cash_div) if cash_div else 0.0
        amounts.append(round(total_yuan / 1e8, 2))  # 元 → 亿元

        # 拆股情况:按年累计送股 + 转增
        bonus = sum(float(ev.get("bonus_shares_per_10") or 0) for ev in events)
        cap = sum(
            float(ev.get("capitalized_shares_per_10") or 0) for ev in events
        )
        if bonus > 0 and cap > 0:
            splits.append(
                f"10送{_fmt_split_qty(bonus)}转{_fmt_split_qty(cap)}"
            )
        elif bonus > 0:
            splits.append(f"10送{_fmt_split_qty(bonus)}")
        elif cap > 0:
            splits.append(f"10转{_fmt_split_qty(cap)}")
        else:
            splits.append("无")

    return {
        "分红总金额(亿元)": amounts,
        "拆股情况": splits,
        "营收YoY(%)": revenue_yoy,
        "净利YoY(%)": profit_yoy,
    }


def render_debt_structure_chart(
    debt_by_year: dict[str, dict[str, Any]],
    output_path: str | Path,
    title: str | None = None,
) -> Path:
    """画负债结构堆叠柱图(有息 + 无息)+ 写盘 + 返路径。

    每根柱代表一个年份,分两段堆叠:
        - 底部:有息负债(Interest-bearing debt,红色/警示色)
        - 顶部:无息负债(Non-interest-bearing debt,绿色/中性色)

    当某年 `total_liabilities` 缺失 / 0 时,该年跳过(图留白 + 表里给 NaN)。

    Returns:
        output_path(Path)。失败仅 log warning,不影响 skill 整体。
    """
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        # 复用 visualization._apply_cjk_font() — 否则「年」「有息」等中文显示为方块
        from src.tools.visualization import _apply_cjk_font
        _apply_cjk_font()
    except ImportError as exc:
        logger.warning("matplotlib 未安装,跳过负债结构图: %s", exc)
        Path(output_path).write_text("", encoding="utf-8")
        return Path(output_path)

    years = sorted(debt_by_year.keys())
    if not years:
        # 无数据:生成一张提示图
        fig, ax = plt.subplots(figsize=(8, 4))
        ax.text(0.5, 0.5, "(暂无资产负债表数据)", ha="center", va="center",
                fontsize=14, transform=ax.transAxes)
        ax.set_axis_off()
        fig.tight_layout()
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(output_path, dpi=120, bbox_inches="tight")
        plt.close(fig)
        return Path(output_path)

    interest_vals = []
    non_interest_vals = []
    plot_years = []
    for y in years:
        bs = debt_by_year.get(y) or {}
        i, ni, total, _i_pct, _ = compute_debt_breakdown(bs)
        if total <= 0:
            continue
        plot_years.append(y)
        interest_vals.append(i / 1e8)  # 元 → 亿
        non_interest_vals.append(ni / 1e8)

    fig, ax = plt.subplots(figsize=(max(8, len(plot_years) * 1.2), 5))
    x_pos = list(range(len(plot_years)))

    # 堆叠柱图:有息(底)+ 无息(顶)
    ax.bar(x_pos, interest_vals, color="#d62728", label="有息负债")
    ax.bar(x_pos, non_interest_vals, bottom=interest_vals,
           color="#2ca02c", label="无息负债")

    # 顶部标总负债
    for i, (iv, niv) in enumerate(zip(interest_vals, non_interest_vals)):
        total_y = iv + niv
        if max(interest_vals + non_interest_vals) > 0:
            ax.text(
                i, total_y + max(interest_vals + non_interest_vals) * 0.02,
                f"{total_y:.1f}", ha="center", fontsize=9,
            )

    ax.set_xticks(x_pos)
    ax.set_xticklabels(plot_years, rotation=30 if len(plot_years) > 6 else 0)
    ax.set_xlabel("年份")
    ax.set_ylabel("负债金额(亿元)")
    ax.set_title(title if title else "负债结构(有息 vs 无息)")
    ax.legend(loc="upper left")
    ax.grid(axis="y", linestyle="--", alpha=0.3)

    fig.tight_layout()
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=120, bbox_inches="tight")
    plt.close(fig)
    return Path(output_path)


def query_dividend_events(
    stock_code: str, year: int, period: str = "FY",
) -> list[dict[str, Any]]:
    """查 capital_change_events 表,返回某年的现金分红事件列表。

    返回字段:cash_per_10_shares, bonus_shares_per_10, capitalized_shares_per_10,
    cash_dividend_total(公告披露的现金分红总额,分红率的权威分子),
    dividend_kind(annual/interim), event_type, event_date, scheme_description。
    失败(DB 异常/未连接)返回 []。
    """
    try:
        conn = get_db()._duckdb_conn
    except Exception:
        return []
    rows = conn.execute(
        """
        SELECT cash_per_10_shares, bonus_shares_per_10, capitalized_shares_per_10,
               cash_dividend_total, dividend_kind,
               event_type, event_date, scheme_description
        FROM capital_change_events
        WHERE stock_code = ?
          AND report_year = ?
          AND report_period = ?
          AND event_type IN (
              'cash_dividend', 'bonus_share',
              'capitalized_share', 'combination'
          )
          AND (cash_per_10_shares > 0
               OR bonus_shares_per_10 > 0
               OR capitalized_shares_per_10 > 0
               OR cash_dividend_total > 0)
        ORDER BY event_date
        """,
        [stock_code, year, period],
    ).fetchall()
    return [
        {
            "cash_per_10_shares": r[0],
            "bonus_shares_per_10": r[1],
            "capitalized_shares_per_10": r[2],
            "cash_dividend_total": r[3],
            "dividend_kind": r[4],
            "event_type": r[5],
            "event_date": r[6],
            "scheme_description": r[7],
        }
        for r in rows
    ]


def query_dividend_events_by_year(
    stock_code: str, start_year: int, end_year: int, period: str = "FY",
) -> dict[str, list[dict[str, Any]]]:
    """按年聚合 cash_dividend/combination 事件;返回 ``{year_str: [event_dict, ...]}``。

    用于多年趋势图——每点的分红率优先按当年事件表计算,缺失时退到现金流字段。
    包含送股/转增字段(bonus_shares_per_10, capitalized_shares_per_10)以支持
    拆股情况汇总。
    """
    try:
        conn = get_db()._duckdb_conn
    except Exception:
        return {}
    rows = conn.execute(
        """
        SELECT report_year, cash_per_10_shares, bonus_shares_per_10,
               capitalized_shares_per_10, cash_dividend_total, dividend_kind,
               event_type, event_date, scheme_description
        FROM capital_change_events
        WHERE stock_code = ?
          AND report_year BETWEEN ? AND ?
          AND report_period = ?
          AND event_type IN (
              'cash_dividend', 'bonus_share',
              'capitalized_share', 'combination'
          )
          AND (cash_per_10_shares > 0
               OR bonus_shares_per_10 > 0
               OR capitalized_shares_per_10 > 0
               OR cash_dividend_total > 0)
        ORDER BY report_year, event_date
        """,
        [stock_code, start_year, end_year, period],
    ).fetchall()
    result: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        d = {
            "cash_per_10_shares": r[1],
            "bonus_shares_per_10": r[2],
            "capitalized_shares_per_10": r[3],
            "cash_dividend_total": r[4],
            "dividend_kind": r[5],
            "event_type": r[6],
            "event_date": r[7],
            "scheme_description": r[8],
        }
        result.setdefault(str(r[0]), []).append(d)
    return result


def fetch_total_shares_by_year(
    stock_code: str, start_year: int, end_year: int, period: str = "FY",
) -> dict[str, float]:
    """按年聚合 share_structure.total_shares;返回 ``{year_str: shares}``。

    注意:同一公司在不同年份的 total_shares 可能因送转/增发而变化——分年取值
    才能让 ``(cash_per_10_shares / 10) × total_shares`` 算申报分红总额时用对股本。

    兜底 (fallback):在 ``[start_year, end_year]`` 窗口内某一年 share_structure 缺失
    或 ``total_shares`` 为 NULL 时,**先用同年段内其他年份前/后承接填充**;
    同年段内完全无数据时,再向更早/更晚年份做一次扩展查询,以最近一年的值兜底。
    这是通用兜底:任何股票 share_structure 抽取稀疏(常见问题:PDF 章节里没显式
    「股份总数」行、或解析器把零值/空单元格误判)都可由此函数自动复用最近一年的值,
    而不是返空让上游算出 0 元分红的退化结果。
    """
    try:
        conn = get_db()._duckdb_conn
    except Exception:
        return {}
    rows = conn.execute(
        """
        SELECT report_year, total_shares FROM share_structure
        WHERE stock_code = ?
          AND report_year BETWEEN ? AND ?
          AND report_period = ?
          AND total_shares IS NOT NULL
        """,
        [stock_code, start_year, end_year, period],
    ).fetchall()
    by_year: dict[str, float] = {str(r[0]): float(r[1]) for r in rows if r[1] is not None}

    expected_years = list(range(start_year, end_year + 1))
    missing_years = [y for y in expected_years if str(y) not in by_year]
    if missing_years:
        # 扩展查询:在窗口外找任何非 NULL 的 total_shares,作为年段外的兜底池
        extended = conn.execute(
            """
            SELECT report_year, total_shares FROM share_structure
            WHERE stock_code = ?
              AND report_period = ?
              AND total_shares IS NOT NULL
              AND (report_year < ? OR report_year > ?)
            ORDER BY report_year
            """,
            [stock_code, period, start_year, end_year],
        ).fetchall()
        extended_years = [(int(r[0]), float(r[1])) for r in extended if r[1] is not None]

        # 候选兜底:同年段已有数据 ∪ 扩展查询得到的年份
        # (同年段里有部分数据时,优先用窗口内的最近值)
        candidate_pool = {int(y): float(by_year[str(y)]) for y in by_year.keys()}
        candidate_pool.update({y: v for y, v in extended_years})

        if candidate_pool:
            for y in missing_years:
                nearest = min(candidate_pool.keys(), key=lambda ky: abs(ky - y))
                by_year[str(y)] = candidate_pool[nearest]
    return by_year


def extract_dividend_info(
    financial_data: Dict[str, Any],
    *,
    dividend_events: list[dict[str, Any]] | None = None,
    total_shares: float | None = None,
    current_price: float | None = None,
) -> Dict[str, Any]:
    """从财务数据 + 申报分红事件中提取分红相关信息。

    数据来源优先级：
    1. **分红率分子**优先用 ``capital_change_events``(申报分红总额,无利息污染):
       Σ(cash_per_10_shares / 10) × total_shares
    2. 缺失/不传时回退到现金流量表 cash_for_dividend_and_interest(含利息,仅作估算)
    3. 自由现金流 = 经营活动现金流 - 购建固定资产现金支出
    4. 净利润字段多别名(net_profit / net_profit_attributable_to_parent / total_profit)

    Args:
        financial_data: 财务数据字典(含 balance_sheet / income_statement / cash_flow)
        dividend_events: 现金分红事件列表(可空),每条至少含
            ``event_type``('cash_dividend' / 'combination')和 ``cash_per_10_shares``。
        total_shares: 报告期总股本(股),用于把 cash_per_10_shares 换算到绝对金额。
        current_price: 当前股价(元/股),用于算股息率。缺/无效 → dividend_yield=None。

    Returns:
        分红信息字典,含 ``payout_source`` ('capital_change_events'/'cash_flow') 与
        ``dividend_yield`` (None 或 %).股息率口径:
            yield = per_share_dividend / current_price × 100
            per_share_dividend = cash_dividend_paid / total_shares
    """
    income_statement = financial_data.get("income_statement") or {}
    cash_flow = financial_data.get("cash_flow") or {}

    net_profit = _pick_net_profit(income_statement)
    operating_cash_flow = (
        cash_flow.get("net_cash_from_operations", 0)
        or cash_flow.get("operating_cash_flow", 0)
        or 0
    )

    # 自由现金流 = 经营现金流 - 购建固定资产等资本支出
    capex = cash_flow.get("cash_for_fixed_assets", 0) or 0
    free_cash_flow = operating_cash_flow - capex

    # 分子:优先用申报分红事件(events 纯净,无利息污染)
    events_total = _sum_dividend_from_events(
        dividend_events or [], total_shares,
    )
    if events_total is not None and events_total > 0:
        # events 路径:从原始 cash_per_10_shares 直接算申报分红总额(不经过 payout_ratio 舍入)
        cash_dividend_paid = events_total
        payout_source = "capital_change_events"
        payout_ratio = (
            (cash_dividend_paid / net_profit * 100) if net_profit > 0 else 0.0
        )
    else:
        # 退路:现金流量表(含利息,仅作估算)
        cash_dividend_paid = (
            cash_flow.get("cash_for_dividend_and_interest", 0) or 0
        )
        payout_source = "cash_flow"
        payout_ratio = (
            (cash_dividend_paid / net_profit * 100) if net_profit > 0 else 0.0
        )

    fcf_coverage = (
        (free_cash_flow / cash_dividend_paid)
        if cash_dividend_paid > 0 else 0.0
    )

    # 股息率:每股分红 / 当前股价 × 100
    # 缺 current_price / total_shares / cash_dividend 时返回 None,不强算
    dividend_yield: float | None = None
    if (
        current_price is not None
        and current_price > 0
        and total_shares is not None
        and total_shares > 0
        and cash_dividend_paid > 0
    ):
        per_share_dividend = cash_dividend_paid / total_shares
        dividend_yield = round(per_share_dividend / current_price * 100, 2)

    return {
        "net_profit": net_profit,
        "operating_cash_flow": operating_cash_flow,
        "free_cash_flow": free_cash_flow,
        "cash_dividend_paid": cash_dividend_paid,
        "payout_ratio": round(payout_ratio, 2),       # 分红率(%)
        "fcf_coverage": round(fcf_coverage, 2),       # 自由现金流对分红覆盖倍数
        "cash_flow_coverage": round(fcf_coverage, 2), # 同上别名:build_dividend_markdown 用此 key
        "payout_source": payout_source,               # 'capital_change_events' / 'cash_flow'
        "dividend_yield": dividend_yield,             # 股息率(%) — code 算,缺数据时 None
    }


def compute_dividend_stability_years(
    stock_code: str, current_year: int, period: str = "FY",
) -> int:
    """包装 `_compute_dividend_stability_years`，供 skill 调用并写入 state。"""
    return _compute_dividend_stability_years(stock_code, current_year, period)


def compute_target_returns_table(
    stock_code: str,
    report_year: int,
    period: str = "FY",
    target_yields: Optional[List[float]] = None,
) -> Dict[str, Any]:
    """根据 DB 现存数据,反推「若股息率为 X% 时,理论市值/股价是多少」。

    用法:用户问「若要达到某个股息率,公司市值/股价需要到多少」时倒推,
    而不依赖外网估值接口。所有输入字段均来自本地表,计算确定性高:

    必要字段(任何一项缺失都不会调用本函数 → 通过 ``missing_fields`` 告诉调用方):
      - total_shares        : share_structure(已有 carry-forward 兜底)
      - cash_per_10_shares  : capital_change_events(年报派息)

    可选字段(展示用,缺失时仅影响表格的「当前价格」基线显示):
      - current_price       : stock_daily_price(最新一日收盘价)

    Args:
        stock_code: 股票代码
        report_year: 报告年度(用于定位「当期年报派息」事件)
        period: 报告期间
        target_yields: 目标股息率列表(百分数,例如 [3.0, 5.0]);默认 [3.0, 5.0]。

    Returns:
        {
            "per_share_dividend": float | None,  # 当期每股派息(元),缺时 None
            "total_shares":        float | None,  # 当期总股本(股)
            "current_price":       float | None,  # 最新一日收盘价(元)
            "rows": [
                {"dividend_yield_pct": 3.0,
                 "implied_price":      30.00,  # 元/股
                 "implied_market_cap_yi": 17.01},  # 亿元
                ...
            ],
            "missing_fields": ["total_shares", ...]  # 列出无法计算的字段
        }
        其中:
          implied_price   = per_share × 100 / dividend_yield
          implied_market_cap_yi = total_shares × implied_price / 1e8 (转亿元)
    """
    if target_yields is None:
        target_yields = [3.0, 5.0]

    result: Dict[str, Any] = {
        "per_share_dividend": None,
        "total_shares": None,
        "current_price": None,
        "current_price_source": None,   # 当前价格取自哪张表
        "current_price_date": None,     # 取价日期(ISO YYYY-MM-DD)
        "rows": [],
        "missing_fields": [],
    }

    # 取总股本(share_structure.carry-forward 由 fetch_total_shares_by_year 提供)
    try:
        conn = get_db()._duckdb_conn
        share_row = conn.execute(
            """
            SELECT total_shares FROM share_structure
            WHERE stock_code = ? AND report_year = ? AND report_period = ?
              AND total_shares IS NOT NULL AND total_shares > 0
            """,
            [stock_code, report_year, period],
        ).fetchone()
    except Exception:
        share_row = None
    if share_row:
        result["total_shares"] = float(share_row[0])
    else:
        result["missing_fields"].append("total_shares")

    # 取当期每股派息(capital_change_events 中 cash_dividend 事件的 cash_per_10 / 10)
    try:
        events = conn.execute(
            """
            SELECT cash_per_10_shares FROM capital_change_events
            WHERE stock_code = ? AND report_year = ? AND report_period = ?
              AND event_type = 'cash_dividend'
              AND cash_per_10_shares IS NOT NULL AND cash_per_10_shares > 0
            ORDER BY cash_per_10_shares DESC LIMIT 1
            """,
            [stock_code, report_year, period],
        ).fetchone()
    except Exception:
        events = None
    if events:
        result["per_share_dividend"] = float(events[0]) / 10.0
    else:
        result["missing_fields"].append("per_share_dividend")

    # 取「当前价格」,记录来源表名 + 取价日期,便于读者核对。
    # 来源优先级:
    #   1. stock_market_snapshot — 估值快照(含 PE/PB/总市值),
    #      是 dividend_yield 的权威来源(与 get_stock_market_data 一致)
    #   2. stock_daily_price — 纯日线表,快照缺失时兜底
    try:
        snap_row = conn.execute(
            """
            SELECT close_price, snapshot_date, source FROM stock_market_snapshot
            WHERE stock_code = ? AND close_price IS NOT NULL
            ORDER BY snapshot_date DESC LIMIT 1
            """,
            [stock_code],
        ).fetchone()
    except Exception:
        snap_row = None
    if snap_row and snap_row[0] is not None:
        result["current_price"] = float(snap_row[0])
        result["current_price_source"] = "stock_market_snapshot"
        result["current_price_date"] = str(snap_row[1]) if snap_row[1] else None

    if result["current_price"] is None:
        try:
            price_row = conn.execute(
                """
                SELECT close_price, trade_date FROM stock_daily_price
                WHERE stock_code = ? AND close_price IS NOT NULL
                ORDER BY trade_date DESC LIMIT 1
                """,
                [stock_code],
            ).fetchone()
        except Exception:
            price_row = None
        if price_row and price_row[0] is not None:
            result["current_price"] = float(price_row[0])
            result["current_price_source"] = "stock_daily_price"
            result["current_price_date"] = str(price_row[1]) if price_row[1] else None

    # 计算反推表:必须 per_share + total_shares 都在
    if (
        result["per_share_dividend"] is not None
        and result["total_shares"] is not None
        and result["total_shares"] > 0
    ):
        per_share = result["per_share_dividend"]
        total = result["total_shares"]
        for y in target_yields:
            if y <= 0:
                continue
            implied_price = per_share * 100.0 / y
            implied_cap = total * implied_price / 1e8  # 元 → 亿元
            result["rows"].append({
                "dividend_yield_pct": round(y, 2),
                "implied_price": round(implied_price, 2),
                "implied_market_cap_yi": round(implied_cap, 2),
            })
    return result


# ──────────────────────────────────────────────────────────────────────────────
# 近两年季报收入变化(dividend 报告「一、关键指标趋势」下的子节)
# ──────────────────────────────────────────────────────────────────────────────

# 季报报告期 → 覆盖窗口。scope='CURRENT'(报表「本报告期」列)的口径:
#     Q1 → 1-3 月(单季)
#     H1 → 1-6 月(半年累计)
#     Q3 → 7-9 月(单季)  ← 三季报的「本报告期」是单三季度,不是 1-9 月
# 三个报告期口径不同(单季 / 半年累计 / 单季),表里必须标注覆盖窗口,
# 否则读者会把 H1 的半年数与 Q1/Q3 的单季数直接比大小。
_QUARTER_PERIOD_WINDOWS = {
    "Q1": "1-3月",
    "H1": "1-6月",
    "Q3": "7-9月",
}

# 季报展示顺序(自然序)。**不能用字典序** —— "H1" < "Q1" < "Q3",
# 字典序会把半年报排到一季报前面。
_QUARTER_PERIOD_ORDER = ("Q1", "H1", "Q3")


def query_quarterly_revenue_series(
    stock_code: str,
    years: int = 2,
    end_year: Optional[int] = None,
) -> Dict[str, Dict[str, float]]:
    """取近 N 年季报的营业收入,按「报告期 → 年份 → 营收」组织。

    数据源:``quarterly_financial_metrics`` 表的 ``scope='CURRENT'``
    (报表的「本报告期」列)。

    Args:
        stock_code: 6 位股票代码。
        years: 回溯年数(窗口 = end_year 往前 years 年,含 end_year)。
        end_year: 窗口末年;None 时取表里最大的 report_year
            (这样某股已有 2025 季报时,窗口自动是 2024-2025)。

    Returns:
        ``{"Q1": {"2024": 10.21, "2025": 11.00}, "H1": {...}, "Q3": {...}}``
        金额单位:亿元。没有季报数据 / DB 异常 → ``{}``(调用方跳过该 section)。
    """
    if not stock_code:
        return {}
    try:
        conn = get_db()._duckdb_conn
    except Exception as exc:
        logger.warning("季报营收查询失败 (%s): %s", stock_code, exc)
        return {}

    try:
        rows = conn.execute(
            """
            SELECT report_year, report_period, operating_revenue
            FROM quarterly_financial_metrics
            WHERE stock_code = ?
              AND scope = 'CURRENT'
              AND report_period IN ('Q1', 'H1', 'Q3')
              AND operating_revenue IS NOT NULL
            ORDER BY report_year, report_period
            """,
            [stock_code],
        ).fetchall()
    except Exception as exc:
        logger.warning("季报营收查询异常 (%s): %s", stock_code, exc)
        return {}

    if not rows:
        return {}

    # 年份窗口:end_year 往前 years 年(含 end_year)
    if end_year is None:
        end_year = max(int(r[0]) for r in rows)
    start_year = end_year - years + 1

    series: Dict[str, Dict[str, float]] = {}
    for report_year, report_period, revenue in rows:
        y = int(report_year)
        if not (start_year <= y <= end_year):
            continue
        if revenue is None:
            continue
        series.setdefault(str(report_period), {})[str(y)] = float(revenue) / 1e8

    # 只保留已知报告期(Q1/H1/Q3),未知 period 丢弃
    return {
        p: series[p]
        for p in _QUARTER_PERIOD_ORDER
        if p in series
    }


def render_quarterly_revenue_chart(
    series: Dict[str, Dict[str, float]],
    output_path: str | Path,
    title: Optional[str] = None,
) -> tuple[Path, pd.DataFrame]:
    """画「近两年季报营业收入」分组柱状图,并返回配套宽表。

    图形语义:X 轴 = 报告期(Q1/H1/Q3),每个报告期一组柱,每年一根 ——
    直接回答「今年比去年同期高了多少」。

    Args:
        series: ``{"Q1": {"2024": 10.21, "2025": 11.00}, ...}``(单位:亿元),
            形状与 ``query_quarterly_revenue_series`` 的返回值一致。
        output_path: PNG 写入路径。
        title: 图标题。

    Returns:
        (chart_path, table):
        - chart_path: PNG 路径(Path)
        - table: index=报告期(Q1→H1→Q3),columns=「覆盖窗口」+ 各年份
    """
    output_path = Path(output_path)
    periods = [p for p in _QUARTER_PERIOD_ORDER if p in series]
    years = sorted({y for p in periods for y in series[p]})

    # ── 表 ────────────────────────────────────────────────────────────────
    table = pd.DataFrame(
        {
            "覆盖窗口": [_QUARTER_PERIOD_WINDOWS.get(p, "") for p in periods],
            **{
                y: [series[p].get(y) for p in periods]
                for y in years
            },
        },
        index=pd.Index(periods, name="报告期"),
    )

    # ── 图 ────────────────────────────────────────────────────────────────
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        # 复用 CJK 字体配置,否则「月」「报」等中文显示为方块
        from src.tools.visualization import _apply_cjk_font
        _apply_cjk_font()
    except ImportError as exc:
        logger.warning("matplotlib 未安装,跳过季报营收图: %s", exc)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"")
        return output_path, table

    if not periods or not years:
        # 无数据:生成一张提示图(与负债结构图的降级行为一致)
        fig, ax = plt.subplots(figsize=(8, 4))
        ax.text(0.5, 0.5, "(暂无季报数据)", ha="center", va="center",
                fontsize=14, transform=ax.transAxes)
        ax.set_axis_off()
        fig.tight_layout()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(output_path, dpi=120, bbox_inches="tight")
        plt.close(fig)
        return output_path, table

    n_years = len(years)
    group_w = 0.8 / n_years
    x_pos = list(range(len(periods)))

    fig, ax = plt.subplots(figsize=(max(8, len(periods) * 1.6), 5))
    for i, y in enumerate(years):
        vals = [series[p].get(y) for p in periods]
        # 缺数据的报告期留空(不补 0)。
        # matplotlib 的 bar 不接受 None(numpy 会变 object dtype),
        # 用 NaN 代替 —— matplotlib 会自动跳过 NaN 那根柱。
        plot_vals = [float("nan") if v is None else float(v) for v in vals]
        offsets = [x - 0.4 + group_w * (i + 0.5) for x in x_pos]
        bars = ax.bar(
            offsets, plot_vals, width=group_w, label=f"{y}年",
        )
        # 柱顶标数值
        for rect, v in zip(bars, plot_vals):
            if v != v:  # NaN → 跳过
                continue
            ax.text(
                rect.get_x() + rect.get_width() / 2, rect.get_height(),
                f"{v:.1f}", ha="center", va="bottom", fontsize=9,
            )

    ax.set_xticks(x_pos)
    ax.set_xticklabels(
        [f"{p}\n({_QUARTER_PERIOD_WINDOWS.get(p, '')})" for p in periods],
    )
    ax.set_xlabel("报告期")
    ax.set_ylabel("营业收入(亿元)")
    ax.set_title(title if title else "近两年季报营业收入")
    ax.legend(loc="upper left")
    ax.grid(axis="y", linestyle="--", alpha=0.3)

    fig.tight_layout()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=120, bbox_inches="tight")
    plt.close(fig)
    return output_path, table


def get_dividend_stats_with_fallback(
    stock_code: str, years: int = 5,
) -> Dict[str, Any]:
    """DB 优先读 CapitalChangeEventRepository；空时退到 akshare 实时拉取。"""
    try:
        from src.db import CapitalChangeEventRepository, ReportKey
        from src.db.db_connector import get_db
        repo = CapitalChangeEventRepository(get_db())
        events = repo.list_events(ReportKey(stock_code=stock_code))
        if events:
            stats = repo.aggregate_dividend_stats(
                ReportKey(stock_code=stock_code), years=years,
            )
            stats["source"] = "db"
            stats["total_event_count"] = len(events)
            return stats
    except Exception as exc:
        logger.warning(
            "DB 分红读取失败 (%s): %s — fallback 到实时拉取",
            stock_code, exc,
        )
    stats = get_dividend_stats(stock_code, years=years)
    if isinstance(stats, dict):
        stats["source"] = "live"
    return stats


def render_dividend_trend_chart(
    multi_year_summary: dict[str, dict[str, Any]],
    output_path: str | Path,
    title: str | None = None,
    metric_explanations: dict[str, str] | None = None,
    *,
    dividend_events_by_year: dict[str, list[dict[str, Any]]] | None = None,
    total_shares_by_year: dict[str, float] | None = None,
    debt_by_year: dict[str, dict[str, Any]] | None = None,
) -> tuple[Path, pd.DataFrame]:
    """把 dividend skill 的 multi_year_summary 渲染成 3 子图趋势 + 表格。

    子图 1: 营业收入(亿元)
    子图 2: 归母净利润(亿元)
    子图 3: 分红率(%) — 优先按当年 capital_change_events 算的申报分红
            总额 / 归母净利润;事件缺失时退回到
            cash_for_dividend_and_interest / net_profit × 100(估算,含利息)。
            缺失年份该指标为 None,subplot 自然跳过。

    Args:
        multi_year_summary: 与 skill.py 里的 multi_year_summary 同形
            {year_str: {"operating_revenue": float|None, "net_profit": float|None,
                         "cash_for_dividend_and_interest": float|None, ...}}
        output_path: PNG 写入路径。
        title: 整图标题。None 时使用通用默认"分红股关键指标趋势"。
        metric_explanations: {metric 显示名: 解释文本(计算公式/定义)},
            渲染到图片下方居中。常见用法:把分红率的计算公式传进来。
            例:{"分红率(%)": "申报分红 / 归母净利润 × 100 (来自 capital_change_events)"}
            None 或空 dict 不渲染。
        dividend_events_by_year: {year_str: [event_dict, ...]},可选。
            event_dict 字段:cash_per_10_shares (float), event_type (str)。
        total_shares_by_year: {year_str: float},可选。events 路径需要。

    Returns:
        (chart_path, table) 二元组:
        - chart_path: 写入的 PNG 路径(Path)。
        - table: 趋势 DataFrame,index=年份字符串(字典序),包含 5 列:
                 营业收入(亿元) / 归母净利润(亿元) / 分红率(%) /
                 分红总金额(亿元) / 拆股情况。
                 前 3 列用于绘图(line plot 不吃字符串),后 2 列只展示在表里。
    """
    from src.tools.visualization import render_trend_chart_and_table

    series: dict[str, dict[str, float]] = {}
    for year, m in multi_year_summary.items():
        net_profit = m.get("net_profit")
        cash_div = m.get("cash_for_dividend_and_interest")
        payout_ratio: float | None = None

        # 优先 events 路径(无利息污染)
        events_for_year = (dividend_events_by_year or {}).get(str(year), [])
        shares_for_year = (total_shares_by_year or {}).get(str(year))
        events_payout = _compute_payout_from_events(
            events_for_year, shares_for_year, net_profit,
        )
        if events_payout is not None:
            payout_ratio = events_payout
        elif cash_div is not None and net_profit is not None and net_profit > 0:
            # 退路:现金流字段(含利息,估算)
            payout_ratio = round(cash_div / net_profit * 100, 2)

        series[str(year)] = {
            "营业收入(亿元)": (
                m["operating_revenue"] / 1e8
                if m.get("operating_revenue") is not None else None  # type: ignore[dict-item]
            ),
            "归母净利润(亿元)": (
                net_profit / 1e8 if net_profit else None  # type: ignore[dict-item]
            ),
            "分红率(%)": payout_ratio,
        }
    chart_path, table = render_trend_chart_and_table(
        series,
        output_path=output_path,
        title=title if title is not None else "分红股关键指标趋势",
        x_label="年份",
        metric_explanations=metric_explanations,
    )

    # 追加 7 列到 table(只展示,不进 chart):
    # 分红总金额 / 拆股情况 / 营收YoY / 净利YoY / 有息负债 / 无息负债 / 有息占比
    extras = _build_dividend_extra_columns(
        multi_year_summary, dividend_events_by_year, total_shares_by_year,
        debt_by_year=debt_by_year,
    )
    for col_name, col_data in extras.items():
        table[col_name] = col_data

    # ── 列顺序重排:派生指标(分红率)挪到最后一列 ────────────────────────
    # 默认顺序:[营业收入, 归母净利润, 分红率, 分红总金额, 拆股情况]
    # 期望顺序:[营业收入, 归母净利润, 分红总金额, 拆股情况, 分红率]
    # 理由:阅读流 = 基本面 → 派息结构 → 派生比率
    _payout_col = "分红率(%)"
    if _payout_col in table.columns:
        ordered_cols = [c for c in table.columns if c != _payout_col] + [_payout_col]
        table = table[ordered_cols]

    return chart_path, table


# ──────────────────────────────────────────────────────────────────────────────
# 红利分析 markdown 报告
# ──────────────────────────────────────────────────────────────────────────────

from decimal import ROUND_HALF_UP, Decimal


def _round_half_up(x: float, n: int) -> float:
    """四舍五入(标准数学四舍五入,非银行家舍入)保留 n 位小数。

    Python 内置 ``round()`` 和 ``f"{x:.2f}"`` 都用 ROUND_HALF_EVEN(银行家舍入),
    0.5 时往偶数方向走(round(0.5) == 0, round(1.5) == 2)。这跟中文用户
    习惯的「四舍五入」(ROUND_HALF_UP, 0.5 一律往上入)不一致,改用 Decimal。
    """
    if not isinstance(x, (int, float)):
        return x  # type: ignore[return-value]
    if isinstance(x, float) and x != x:  # NaN
        return x
    if isinstance(x, float) and x in (float("inf"), float("-inf")):
        return x
    quant = Decimal(10) ** -n
    return float(Decimal(str(x)).quantize(quant, rounding=ROUND_HALF_UP))


def _md_escape_cell(value: Any) -> str:
    """转义 markdown 表格 cell 里的 `|` 和换行,避免破坏表格结构。"""
    if value is None:
        return ""
    s = str(value)
    s = s.replace("|", "\\|")
    s = s.replace("\r\n", "\n").replace("\n", "<br>")
    return s


def _md_format_number(value: Any) -> str:
    """表格数字 cell:float → 四舍五入 2 位小数、int → 原样、NaN/None → "N/A"。

    用于趋势表和 LLM 结论表的所有数字 cell,与「四舍五入」习惯保持一致。
    """
    if value is None:
        return "N/A"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value != value:  # NaN
            return "N/A"
        return f"{_round_half_up(value, 2):.2f}"
    return _md_escape_cell(value)


def _md_format_value(value: Any) -> str:
    """把 LLM 输出值格式化成表格显示文本。None → "N/A"、float → 2 位小数。

    数字部分委托 ``_md_format_number``,保证 2 位小数 + 四舍五入口径一致。
    """
    if value is None:
        return "N/A"
    if isinstance(value, float):
        if value != value:  # NaN
            return "N/A"
    return _md_format_number(value)


def _df_to_markdown_table(df: pd.DataFrame) -> str:
    """把 DataFrame 转成 markdown 表格(首列用 index 名 / index 值)。

    数字 cell 走 ``_md_format_number`` 做四舍五入 2 位小数,字符串 cell 走
    ``_md_escape_cell`` 仅做转义。index 如果是 int(如年份)按数字格式。
    """
    cols = list(df.columns)
    header_cells = [_md_escape_cell(df.index.name or "")] + [
        _md_escape_cell(c) for c in cols
    ]
    lines = [
        "| " + " | ".join(header_cells) + " |",
        "|" + "|".join(["------"] * len(header_cells)) + "|",
    ]
    for idx, row in df.iterrows():
        idx_cell = (
            _md_format_number(idx) if isinstance(idx, (int, float)) and not isinstance(idx, bool)
            else _md_escape_cell(idx)
        )
        cells = [idx_cell] + [_md_format_number(row[c]) for c in cols]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def build_dividend_markdown(
    result: Dict[str, Any],
    *,
    chart_path: Optional[str] = None,
    table: Optional[pd.DataFrame] = None,
    company_name: Optional[str] = None,
    stock_code: Optional[str] = None,
    report_year: Optional[int] = None,
    report_period: Optional[str] = None,
    payout_ratio_override: Optional[float] = None,
    dividend_yield_override: Optional[float] = None,
    interest_debt_ratio_override: Optional[float] = None,
    interest_bearing_debt_override: Optional[float] = None,
    debt_chart_path: Optional[str] = None,
    debt_table: Optional[pd.DataFrame] = None,
    trend_years: Optional[int] = None,
    target_returns_table: Optional[List[Dict[str, Any]]] = None,
    target_returns_current_price: Optional[float] = None,
    target_returns_current_price_source: Optional[str] = None,
    target_returns_current_price_date: Optional[str] = None,
    quarterly_chart_path: Optional[str] = None,
    quarterly_table: Optional[pd.DataFrame] = None,
    quarterly_section_title: Optional[str] = None,
) -> str:
    """把 dividend skill 的 LLM 结果 + 趋势图 + 趋势表渲染成自包含 markdown 报告。

    章节顺序固定(图在上、表格在下):
    1. 标题 + 元数据
    2. 一、关键指标趋势:图(若有) + 多年趋势表(若有)
       └ 子节「近两年季报收入变化」(有季报数据时):图 + 表 + 口径说明
    3. 二、关键指标:股息率 / 分红率 / 连续分红年限 / 现金流覆盖(详见表后「指标解释」)
    4. 三-五、盈利能力 / 偿债能力 / 估值(子表)
    5. 六、风险因素(列表)

    注:不再生成「投资评级与理由」段;评级与推理文本由调用方自行处置
    (skill_analysis_results 表已持久化)。

    Args:
        result: LLM 输出的 dict,字段参见 src/skills/dividend/SKILL.md。
            顶层: dividend_yield / payout_ratio / dividend_stability_years /
            cash_flow_coverage / financial_health_score / investment_rating /
            reasoning / risk_factors;
            嵌套: profitability {gross_margin, net_margin, roe},
            solvency {debt_to_asset}, valuation {pe_ratio, pb_ratio}。
        chart_path: 嵌入 markdown 的图路径(通常是相对 markdown 文件目录的相对路径,
            例 "charts/dividend_trend_2024.png");None 时跳过一、图。
        table: 多年趋势 DataFrame(由 build_trend_table 生成);
               None 或空 DataFrame 时跳过一、表。
        company_name / stock_code / report_year / report_period: 用于标题与元数据;
            缺省时回落到 "未知xxx"。
        payout_ratio_override: 用 skill 算的(events 表口径)分红率覆盖 LLM 输出。
            缺省时用 ``result.get("payout_ratio")``;典型用法:skill.py 把自己算的
            payout_ratio 传进来,避免 LLM 估算出偏差。
        quarterly_chart_path: 近两年季报营收图的相对路径(相对 markdown 目录)。
        quarterly_table: 近两年季报营收宽表(DataFrame,index=报告期)。
            与 quarterly_chart_path 至少给一个;都给 None 时不渲染该子节
            (「一、关键指标趋势」下的「近两年季报收入变化」)。

    Returns:
        完整 markdown 字符串(UTF-8,LF 换行)。
    """
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # 1. 标题 + 元数据
    title = f"# 红利股分析报告 - {company_name or '未知公司'}"
    if stock_code:
        title += f" ({stock_code})"
    if report_year is not None:
        title += f" {report_year}年报"

    header_lines: list[str] = [title, ""]
    header_lines.append(f"> 生成时间: {timestamp}")
    if report_year is not None:
        header_lines.append(
            f"> 报告期: {report_year}年 {report_period or '未知'}"
        )
    header_lines += ["", "---", ""]

    # 2. 一、关键指标趋势(图 + 表)
    trend_lines: list[str] = ["## 一、关键指标趋势", ""]
    if chart_path:
        alt = f"{company_name or '公司'} 红利股关键指标趋势"
        trend_lines.append(f"![{alt}]({chart_path})")
        trend_lines.append("")
    if table is not None and not table.empty:
        trend_lines.append(_df_to_markdown_table(table))
        trend_lines.append("")
        # 口径注释:分红率 = 现金分红 / 归母净利润,送转股未折算进比率,
        # 防止投资者误读(纯派现股票 100% 准确,送转股票偏低)。
        trend_lines.append(
            "> **口径说明**:分红率(%) = 现金分红总额 / 归母净利润 × 100。"
            "送转股(10送X / 10转X)未折算进比率,"
            "详见「拆股情况」列。"
        )
        trend_lines.append("")
    if not chart_path and (table is None or table.empty):
        trend_lines.append("*（趋势图/表数据缺失）*")
        trend_lines.append("")

    # 1b. 近两年季报收入变化(子节,放在趋势表之下)
    # 有季报数据时才渲染;没有则整块跳过(向后兼容)。
    if quarterly_chart_path or (quarterly_table is not None and not quarterly_table.empty):
        trend_lines.append(
            f"### {quarterly_section_title or '近两年季报收入变化'}"
        )
        trend_lines.append("")
        if quarterly_chart_path:
            # alt 文本与 section 标题保持一致(标题按实际年份数动态生成,
            # 只有一年数据时不该写"近两年")
            alt = f"{company_name or '公司'} {quarterly_section_title or '近两年季报收入变化'}"
            trend_lines.append(f"![{alt}]({quarterly_chart_path})")
            trend_lines.append("")
        if quarterly_table is not None and not quarterly_table.empty:
            trend_lines.append(_df_to_markdown_table(quarterly_table))
            trend_lines.append("")
            trend_lines.append(
                "> **口径说明**:取季报「主要会计数据」表的**本报告期**列 —— "
                "Q1 为 1-3 月(单季),H1 为 1-6 月(半年累计),"
                "Q3 为 7-9 月(单季)。三者窗口不同,横向比较请先看「覆盖窗口」列。"
            )
            trend_lines.append("")
    trend_lines += ["---", ""]

    # 3. 二、关键指标
    # 分红率优先用 skill 算的(events 口径,无利息污染),回落到 LLM 输出
    payout_value = (
        payout_ratio_override
        if payout_ratio_override is not None
        else result.get("payout_ratio")
    )
    yield_value = (
        dividend_yield_override
        if dividend_yield_override is not None
        else result.get("dividend_yield")
    )
    interest_debt_ratio_value = (
        interest_debt_ratio_override
        if interest_debt_ratio_override is not None
        else result.get("interest_debt_ratio")
    )
    interest_bearing_value = (
        interest_bearing_debt_override
        if interest_bearing_debt_override is not None
        else result.get("interest_bearing_debt")
    )
    key_rows = [
        ("股息率(%)", yield_value),
        ("分红率(%)", payout_value),
        ("连续分红年限(年)", result.get("dividend_stability_years")),
        ("自由现金流对分红覆盖率(倍)", result.get("cash_flow_coverage")),
        ("有息负债(亿元)", interest_bearing_value),
        ("有息负债占比(%)", interest_debt_ratio_value),
    ]
    key_lines = ["## 二、关键指标", ""]
    key_lines.append("| 指标 | 数值 |")
    key_lines.append("|------|------|")
    for name, value in key_rows:
        key_lines.append(f"| {name} | {_md_format_value(value)} |")

    # 数据范围 / 口径说明(写在表前一行,提示读者「连续分红年限」
    # 等长期口径仅基于近 N 年数据,实际可能更久)。
    if trend_years:
        key_lines.append("")
        key_lines.append(
            f"> **数据范围**:本报告基于近 **{trend_years} 年** 报告期数据计算。"
            "「连续分红年限」等长期口径指标在该窗口内统计,"
            "真实年限可能长于此(取决于历史数据回溯深度)。"
        )

    # 关键指标「指标解释」段(给读者每个指标的口径),便于无需查 SKILL.md
    # 也能复核数字。
    key_lines += ["", "### 指标解释", ""]
    key_lines.extend([
        "- **股息率**(%) = 每股分红 ÷ 当前股价 × 100。股价取自 "
        "`stock_daily_price` 最近一日收盘价(前复权)。",
        "- **分红率**(%) = 现金分红总额 ÷ 归母净利润 × 100。"
        "口径见一、趋势表下方说明。",
        "- **连续分红年限**(年) = `trend_years` 窗口内连续有 "
        "`cash_dividend` 事件的年数;实际年限未做早期回溯。",
        "- **自由现金流对分红覆盖率**(倍) = 自由现金流 ÷ 现金分红总额。"
        "覆盖率 ≥ 1 表示分红由经营现金流支撑。",
        "- **有息负债**(亿元) = 短期借款 + 长期借款 + 应付债券 "
        "+ 一年内到期非流动负债 + 租赁负债 + 应付利息。",
        "- **有息负债占比**(%) = 有息负债 ÷ 总负债 × 100。",
    ])

    key_lines += ["", "---", ""]

    # 4. 三-五、子能力指标
    profit = result.get("profitability") or {}
    solv = result.get("solvency") or {}
    val = result.get("valuation") or {}

    sub_sections: list[tuple[str, list[tuple[str, Any]]]] = [
        ("## 三、盈利能力", [
            ("毛利率(%)", profit.get("gross_margin")),
            ("净利率(%)", profit.get("net_margin")),
            ("ROE(%)", profit.get("roe")),
        ]),
        ("## 四、偿债能力", [
            ("资产负债率(%)", solv.get("debt_to_asset")),
        ]),
        ("## 五、估值", [
            ("市盈率(倍)", val.get("pe_ratio")),
            ("市净率(倍)", val.get("pb_ratio")),
        ]),
    ]
    # 估值分位:有 pe_percentile / pb_percentile 时追加「历史分位(近 N 天)」
    # 与「历史区间」两行,回答「现在贵不贵」。分位低 = 相对历史便宜。
    pe_pct = val.get("pe_percentile")
    pb_pct = val.get("pb_percentile")
    pe_rng = val.get("pe_range") or ()
    pb_rng = val.get("pb_range") or ()
    if pe_pct is not None and len(pe_rng) >= 2:
        sub_sections[2][1].append((
            f"PE 历史分位(%)",
            round(pe_pct, 1),
        ))
        sub_sections[2][1].append((
            "PE 历史区间(倍)",
            f"{pe_rng[0]:.2f} ~ {pe_rng[1]:.2f}",
        ))
    if pb_pct is not None and len(pb_rng) >= 2:
        sub_sections[2][1].append((
            f"PB 历史分位(%)",
            round(pb_pct, 1),
        ))
        sub_sections[2][1].append((
            "PB 历史区间(倍)",
            f"{pb_rng[0]:.2f} ~ {pb_rng[1]:.2f}",
        ))
    samples = val.get("valuation_samples")
    if samples and (pe_pct is not None or pb_pct is not None):
        sub_sections[2][1].append(("估值样本(交易日)", int(samples)))

    sub_lines: list[str] = []
    for heading, rows in sub_sections:
        sub_lines += [heading, "", "| 指标 | 数值 |", "|------|------|"]
        for name, value in rows:
            sub_lines.append(f"| {name} | {_md_format_value(value)} |")
        if heading.startswith("## 五、估值") and (pe_pct is not None or pb_pct is not None):
            sub_lines.append("")
            sub_lines.append(
                "> **口径说明**:历史分位(%) = 当前值在近 "
                f"{samples or 'N'} 个交易日中不超过它的比例。"
                "分位越低表示相对历史越便宜(PE < 30% 分位 = 比七成时间便宜)。"
            )
        sub_lines.append("")
    sub_lines += ["---", ""]

    # 5. 六、风险因素
    risk_lines = ["## 六、风险因素", ""]
    risks = result.get("risk_factors")
    if isinstance(risks, list) and risks:
        for r in risks:
            risk_lines.append(f"- {_md_escape_cell(r)}")
    else:
        risk_lines.append("- 暂无")
    risk_lines += ["", "---", ""]

    # 5b. 七、目标股息率 → 反推市值(用户提交历史代码变更阶段新增)。
    # 表格列:股息率 / 对应市值(亿元) / 对应价格(元/股)。
    # 输入行 list[dict]:每 dict 含 dividend_yield_pct / implied_price / implied_market_cap_yi。
    # target_returns_current_price 可选,展示「当前价格」基线行,
    # 让读者一眼看出当前股价位于 3%/5% 反推价之间的位置。
    target_lines: list[str] = []
    if target_returns_table:
        target_lines = [
            "## 七、目标股息率 → 反推市值",
            "",
            "若要达到以下股息率,公司市值 / 股价需达(根据当期年报派息 + 当期总股本反推):",
            "",
            "| 股息率 | 对应市值(亿元) | 对应价格(元/股) |",
            "|------|------|------|",
        ]
        for r in target_returns_table:
            try:
                y = float(r.get("dividend_yield_pct"))
                cap = float(r.get("implied_market_cap_yi"))
                price = float(r.get("implied_price"))
            except (TypeError, ValueError):
                continue
            target_lines.append(
                f"| {y:.2f} | {cap:.2f} | {price:.2f} |"
            )
        if target_returns_current_price is not None and target_returns_current_price > 0:
            # 表格只放数字,来源与取价日期放下方「计算口径」备注里,避免表格过宽
            target_lines.append(
                f"| **当前价格** | **—** | **{target_returns_current_price:.2f}** |"
            )
        target_lines.append("")
        price_src = target_returns_current_price_source or "stock_market_snapshot"
        price_date = target_returns_current_price_date or "最近交易日"
        target_lines.append(
            "> **计算口径**:"
            "implied_price = (年报派息 / 10) × 100 ÷ 目标股息率;"
            "implied_market_cap = 总股本 × implied_price。"
            "总股本取 `share_structure` 最新值;"
            "派息取 `capital_change_events` 中 cash_dividend 事件的 `cash_per_10_shares`。"
            f"当前价格取自 `{price_src}` 表 {price_date} 的收盘价(前复权)。"
        )
        target_lines += ["", "---", ""]

    # 负债结构独立 section(图 + 表),与分红率表格分开展示
    # 若提供 debt_chart_path/debt_table 才会出现,否则不显示该 section
    debt_lines: list[str] = []
    if debt_chart_path or (debt_table is not None and not debt_table.empty):
        debt_lines = ["## 二、负债结构(有息 vs 无息)", ""]
        if debt_chart_path:
            alt = f"{company_name or '公司'} 负债结构"
            debt_lines.append(f"![{alt}]({debt_chart_path})")
            debt_lines.append("")
        if debt_table is not None and not debt_table.empty:
            debt_lines.append(_df_to_markdown_table(debt_table))
            debt_lines.append("")
            debt_lines.append(
                "> **口径说明**:有息负债 = 短期借款 + 长期借款 + 应付债券 + "
                "一年内到期的非流动负债 + 租赁负债 + 应付利息。"
                "无息负债 = total_liabilities − 有息(以经营性应付为主)。"
            )
            debt_lines.append("")
        debt_lines += ["---", ""]
        # 负债结构占用「二」位置,后续 section 二-六 编号 → 三-七
        # 替换下游 section 的中文数字
        key_lines = _renumber_section(key_lines, offset=1)
        sub_lines = _renumber_section(sub_lines, offset=1)
        risk_lines = _renumber_section(risk_lines, offset=1)
        target_lines = _renumber_section(target_lines, offset=1)

    return "\n".join(
        header_lines + trend_lines + debt_lines + key_lines + sub_lines +
        risk_lines + target_lines,
    )


def _renumber_section(lines: list[str], offset: int) -> list[str]:
    """把 list 里的 `## X、` 标题中的中文数字 X 加上 offset。

    例:[ "## 二、关键指标", "## 三、盈利能力" ] + offset=1
        → [ "## 三、关键指标", "## 四、盈利能力" ]
    """
    if offset == 0:
        return lines
    chinese_nums = "一二三四五六七八九十"
    out: list[str] = []
    for line in lines:
        m = re.match(r"^## ([一二三四五六七八九十])、(.*)$", line)
        if m:
            ch, rest = m.group(1), m.group(2)
            idx = chinese_nums.index(ch)
            new_idx = idx + offset
            if 0 <= new_idx < len(chinese_nums):
                line = f"## {chinese_nums[new_idx]}、{rest}"
        out.append(line)
    return out
