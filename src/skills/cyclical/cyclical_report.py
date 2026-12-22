"""周期股分析报告生成 —— 独立的 markdown 文档。

与 dividend 的报告结构对称,但内容是周期股特有的:

    一、公司经营什么      ← 业务信息(周期分析的起点)
    二、周期位置与驱动     ← cycle_position + cycle_drivers
    三、分部盈利分析       ← segment_analysis
    四、周期指标轨迹(多年) ← 毛利率位置 / 库存周期 / CAPEX 强度
    五、优势 / 六、劣势 / 七、风险与关注点
    附录 A 估值 / 附录 B 口径说明

**不含评分与评级** —— 与 skill 的输出契约一致。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

# 事实指标表列序
CYCLE_COLS: List[str] = [
    "年份", "报告期", "营业收入(亿元)", "归母净利润(亿元)", "毛利率(%)",
    "净利率(%)", "存货周转天数", "产能利用率(%)", "固定资产周转率(次)",
    "现金流健康度(倍)", "资本开支/营收(%)", "资本开支强度",
]


def _md_escape(value: Any) -> str:
    if value is None:
        return ""
    s = str(value).replace("|", "\\|").replace("\r\n", "\n").replace("\n", "<br>")
    return s


def _fmt(value: Any) -> str:
    """数字 → 2 位小数;None → N/A;int 保持 int。"""
    if value is None:
        return "N/A"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value != value:
            return "N/A"
        return f"{value:.2f}"
    return _md_escape(value)


def _kv_table(rows: List[Any]) -> List[str]:
    """``[("名称", 值), ...]`` → 两列表。"""
    lines = ["| 指标 | 数值 |", "|------|------|"]
    for name, value in rows:
        lines.append(f"| {name} | {_fmt(value)} |")
    return lines


def _rows_table(rows: List[Dict[str, Any]], cols: List[str]) -> str:
    """list[dict] → markdown 表格(按 cols 顺序,缺列显 N/A)。"""
    lines = [
        "| " + " | ".join(_md_escape(c) for c in cols) + " |",
        "|" + "|".join(["------"] * len(cols)) + "|",
    ]
    for row in rows:
        cells = [_fmt(row.get(c)) for c in cols]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def _bullets(items: Any, *, with_evidence: bool = False) -> List[str]:
    """条目 → markdown bullets。

    ``with_evidence=True`` 时接受 ``{"point","evidence"}`` 形状,证据另起
    一行缩进 bullet(与 dividend 报告一致)。
    """
    if not isinstance(items, list) or not items:
        return ["- 暂无"]
    out: List[str] = []
    for item in items:
        if isinstance(item, dict):
            point = str(item.get("point") or item.get("segment")
                        or item.get("product") or "").strip()
            if not point:
                continue
            out.append(f"- **{_md_escape(point)}**")
            evidence = str(item.get("evidence") or item.get("finding")
                           or item.get("analysis") or "").strip()
            if evidence:
                out.append(f"  - 依据:{_md_escape(evidence)}")
        elif item is not None and str(item).strip():
            out.append(f"- {_md_escape(str(item).strip())}")
    return out or ["- 暂无"]


def build_cyclical_report(
    result: Dict[str, Any],
    *,
    facts: Optional[Dict[str, Any]] = None,
    business_context: Optional[Dict[str, Any]] = None,
    valuation: Optional[Dict[str, Any]] = None,
    company_name: Optional[str] = None,
    stock_code: Optional[str] = None,
    report_year: Optional[int] = None,
    report_period: Optional[str] = None,
) -> str:
    """渲染周期股分析报告(UTF-8,LF 换行)。

    Args:
        result: LLM 输出 dict(summary / cycle_position / cycle_drivers /
            segment_analysis / strengths / weaknesses / watch_items)。
        facts: ``compute_cyclical_facts`` 的输出。
        business_context: ``build_business_context`` 的输出。
        valuation: PE / PB / 股价 / 市值。
    """
    result = result or {}
    facts = facts or {}
    business_context = business_context or {}
    valuation = valuation or {}

    cycle = facts.get("cycle_metrics") or {}
    cycle_summary = cycle.get("summary") or {}
    cycle_rows = cycle.get("by_year") or []
    window = facts.get("window") or {}

    title = f"# 周期股分析报告 - {company_name or '未知公司'}"
    if stock_code:
        title += f" ({stock_code})"
    if report_year is not None:
        title += f" {report_year}年{report_period or ''}".rstrip()

    header = [title, "", f"> 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"]
    if report_year is not None:
        header.append(f"> 报告期: {report_year}年 {report_period or '未知'}")
    years = window.get("years") or []
    if years:
        header.append(f"> 分析窗口: {years[0]}-{years[-1]}(共 {len(years)} 年)")
    partial = window.get("partial_period_years") or []
    if partial:
        header.append(
            "> ⚠️ 不完整期间: " + "、".join(partial) + "(非全年数据,不能与整年直接比较)"
        )
    header += ["", "---", ""]

    # ── 一、公司经营什么 ──────────────────────────────────────────────────
    profile = business_context.get("profile") or {}
    sec_business = ["## 一、公司经营什么", ""]
    if business_context.get("available"):
        biz_rows = []
        if profile.get("所属行业"):
            biz_rows.append(("所属行业", profile.get("所属行业")))
        if profile.get("主营业务"):
            biz_rows.append(("主营业务", profile.get("主营业务")))
        if profile.get("产品类型"):
            biz_rows.append(("产品类型", profile.get("产品类型")))
        if profile.get("产品名称"):
            biz_rows.append(("产品名称", profile.get("产品名称")))
        if biz_rows:
            sec_business += _kv_table(biz_rows) + [""]
        if profile.get("经营范围"):
            sec_business += [
                "> **经营范围**:" + _md_escape(profile["经营范围"]) + "",
            ]

        top = business_context.get("top_products") or []
        if top:
            sec_business += ["### 收入与利润来自哪些产品", ""]
            cols = ["项目", "收入占比(%)", "利润占比(%)", "毛利率(%)",
                    "价格驱动变量"]
            lines = [
                "| " + " | ".join(cols) + " |",
                "|" + "|".join(["------"] * len(cols)) + "|",
            ]
            for p in top:
                lines.append("| " + " | ".join([
                    _fmt(p.get("项目")), _fmt(p.get("收入占比(%)")),
                    _fmt(p.get("利润占比(%)")), _fmt(p.get("毛利率(%)")),
                    _fmt(p.get("价格驱动变量")),
                ]) + " |")
            sec_business += ["\n".join(lines), ""]

        drivers = business_context.get("cycle_drivers") or []
        if drivers:
            sec_business += ["### 周期暴露(价格驱动变量)", ""]
            dcols = ["产品", "收入占比(%)", "价格驱动变量", "产业链位置", "分析要点"]
            lines = [
                "| " + " | ".join(dcols) + " |",
                "|" + "|".join(["------"] * len(dcols)) + "|",
            ]
            for d in drivers:
                lines.append("| " + " | ".join([
                    _fmt(d.get("产品")), _fmt(d.get("收入占比(%)")),
                    _fmt(d.get("价格驱动变量")), _fmt(d.get("产业链位置")),
                    _fmt(d.get("分析要点")),
                ]) + " |")
            sec_business += ["\n".join(lines), ""]
    else:
        sec_business += [
            "*（未取到公司业务信息 —— 周期定位只能基于财务数据推断,"
            "见「风险与关注点」）*",
            "",
        ]
    sec_business += ["---", ""]

    # ── 二、周期位置与驱动 ────────────────────────────────────────────────
    sec_position = ["## 二、周期位置", ""]
    if result.get("cycle_position"):
        sec_position += [f"**{_md_escape(result['cycle_position'])}**", ""]
    if result.get("summary"):
        sec_position += [f"> {_md_escape(result['summary'])}", ""]
    drivers = result.get("cycle_drivers") or []
    if drivers:
        sec_position += ["### 各周期品的驱动与判断", ""]
        sec_position += _bullets(drivers, with_evidence=True) + [""]
    sec_position += ["---", ""]

    # ── 三、分部盈利分析 ──────────────────────────────────────────────────
    sec_segment = ["## 三、分部盈利分析", ""]
    if result.get("segment_analysis"):
        sec_segment += _bullets(result["segment_analysis"], with_evidence=True) + [""]
    else:
        sec_segment += ["- 暂无", ""]
    sec_segment += ["---", ""]

    # ── 四、周期指标轨迹 ──────────────────────────────────────────────────
    sec_metrics = ["## 四、周期指标轨迹", ""]
    if cycle_rows:
        sec_metrics += [_rows_table(cycle_rows, CYCLE_COLS), ""]
        if cycle_summary:
            sec_metrics += [
                "### 关键读数", "",
                *_kv_table([
                    ("最新年份", cycle_summary.get("最新年份")),
                    ("最新报告期", cycle_summary.get("最新报告期")),
                    ("毛利率(%)", cycle_summary.get("毛利率(%)")),
                    ("毛利率历史最高(%)", cycle_summary.get("毛利率历史最高(%)")),
                    ("毛利率历史最低(%)", cycle_summary.get("毛利率历史最低(%)")),
                    ("毛利率历史位置(%)", cycle_summary.get("毛利率历史位置(%)")),
                    ("存货周转天数", cycle_summary.get("存货周转天数")),
                    ("存货周转天数 历史最高/最低",
                     f"{cycle_summary.get('存货周转天数最高')} / "
                     f"{cycle_summary.get('存货周转天数最低')}"),
                    ("资本开支/营收(%)", cycle_summary.get("资本开支/营收(%)")),
                    ("资本开支强度", cycle_summary.get("资本开支强度")),
                    ("产能利用率(%)", cycle_summary.get("产能利用率(%)")),
                    ("现金流健康度(倍)", cycle_summary.get("现金流健康度(倍)")),
                ]),
                "",
            ]
        sec_metrics += [
            "> **口径说明**:存货周转天数与产能利用率按**年化**口径计算"
            "(半年数据按 12/覆盖月数 年化),否则与整年不可比;"
            "「毛利率历史位置(%)」= 当前毛利率在窗口内最高/最低之间的相对位置,"
            "越大越接近历史高位。详见附录 B。",
            "",
        ]
    else:
        sec_metrics += ["*（周期指标数据缺失）*", ""]
    sec_metrics += ["---", ""]

    # ── 五/六/七 ─────────────────────────────────────────────────────────
    sec_strengths = ["## 五、优势", "", *_bullets(result.get("strengths"),
                                              with_evidence=True), "", "---", ""]
    sec_weaknesses = ["## 六、劣势", "", *_bullets(result.get("weaknesses"),
                                               with_evidence=True), "", "---", ""]
    sec_watch = ["## 七、风险与关注点", "", *_bullets(result.get("watch_items")),
                 "", "---", ""]

    # ── 附录 A 估值 ───────────────────────────────────────────────────────
    sec_val = [
        "## 附录 A、估值", "",
        "| 指标 | 数值 |", "|------|------|",
        f"| 股息率(%) | {_fmt(valuation.get('dividend_yield'))} |",
        f"| 市盈率 PE(倍) | {_fmt(valuation.get('pe_ratio'))} |",
        f"| 市净率 PB(倍) | {_fmt(valuation.get('pb_ratio'))} |",
        f"| 当前股价(元) | {_fmt(valuation.get('current_price'))} |",
        f"| 总市值(亿元) | "
        f"{_fmt(round(valuation['market_cap'] / 1e8, 2) if valuation.get('market_cap') else None)} |",
        "",
        "> 周期股估值以 **PB** 与 **CAPE**(周期调整市盈率)为主;"
        "盈利处于周期高位时 PE 反而低,单看 PE 会误判。",
        "",
    ]
    sec_val += ["---", ""]

    # ── 附录 B 口径说明 ──────────────────────────────────────────────────
    sec_cal = ["## 附录 B、口径说明与数据范围", ""]
    if years:
        sec_cal += [
            f"> **数据范围**:本报告基于 **{years[0]}-{years[-1]}** 共 "
            f"**{len(years)} 年** 报告期数据。",
            "",
        ]
    sec_cal += [
        "### 指标口径", "",
        "- **业务信息**来自巨潮公司概况 / 同花顺主营介绍 / 东财主营构成"
        "(三个源互为备份);主营构成按**最新一期**统计,收入与利润占比单位为 %。",
        "- **毛利率(%)** = (营业收入 − 营业成本) ÷ 营业收入 × 100。",
        "- **存货周转天数** = 存货 ÷ 年化营业成本 × 365 —— 年化 = 当期营业成本 × "
        "12 ÷ 覆盖月数,否则半年数据会算成全年口径的两倍。",
        "- **产能利用率(%)**(简化口径)= 年化营业收入 ÷ 资产总计 × 100 —— "
        "**不是真实产能利用率**,只反映资产周转强度,不能与行业产能峰值直接比较。",
        "- **固定资产周转率(次)** = 年化营业收入 ÷ 固定资产净额。",
        "- **现金流健康度(倍)** = 经营活动现金流量净额 ÷ 归母净利润 —— "
        "周期股在价格高位最容易出现「利润涨、现金流不涨」。",
        "- **资本开支强度** = 购建固定资产支付的现金 ÷ 营业收入;"
        "高=扩张期(警惕未来供给过剩),低=收缩期。",
        "- **毛利率历史位置(%)** = (当前毛利率 − 历史最低) ÷ (历史最高 − 历史最低) "
        "× 100,越大越接近历史高位。",
        "",
    ]

    # ── 参考链接(外部来源) ────────────────────────────────────────────────
    # 业务信息不是从本地数据库读的,而是联网抓的 —— 给出公开链接,
    # 读者可以自己去核对报告里的「公司经营什么」。
    source_pages = list(business_context.get("source_pages") or [])
    # 估值:来自 akshare 实时接口时也是外部来源(不是本地库),给出行情页链接
    if valuation.get("source") == "market_data" and stock_code:
        from src.tools.company_profile_fetcher import _market_prefix

        code = stock_code.strip().zfill(6)
        quote_url = (
            f"https://quote.eastmoney.com/{_market_prefix(code).lower()}.html"
        )
        source_pages.append({
            "source": "quote_em",
            "label": "东方财富 · 行情估值(PE / PB / 股价 / 市值)",
            "url": quote_url,
            "used_for": "附录 A · 估值",
        })

    if source_pages:
        sec_ref = [
            "## 参考链接", "",
            "> 本报告的「公司经营什么」章节(主营业务、经营范围、主营构成、"
            "价格驱动变量)以及部分估值来自下列**外部公开来源**,不在本地数据库内 —— "
            "请以链接页面为准。", "",
            "| 来源 | 内容 | 链接 |",
            "|------|------|------|",
        ]
        for page in source_pages:
            url = page.get("url") or ""
            link = f"[{url}]({url})" if url else "N/A"
            sec_ref.append(
                f"| {_md_escape(page.get('label') or page.get('source'))} | "
                f"{_md_escape(page.get('used_for') or '公司经营什么 · 业务信息')} | "
                f"{link} |"
            )
        sec_ref += ["", "---", ""]
    else:
        sec_ref = []

    return "\n".join(
        header
        + sec_business
        + sec_position
        + sec_segment
        + sec_metrics
        + sec_strengths
        + sec_weaknesses
        + sec_watch
        + sec_val
        + sec_cal
        + sec_ref
    )
