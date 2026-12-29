"""周期股分析的业务上下文 —— 把「公司经营什么」变成可分析的事实。

周期股分析绕不开的第一件事:**这家公司赚的是哪个商品周期的钱**。
财务报表只给钱不给业务,必须联网抓(见
``src/tools/company_profile_fetcher.py``);本模块把抓回来的原始资料整理成
三层事实,喂给 LLM:

1. **公司经营什么** —— 主营业务 / 所属行业 / 经营范围 / 产品清单
2. **收入与利润来自哪些产品** —— 主营构成的收入占比、利润占比、分部毛利率
3. **这些产品各自受什么价格周期驱动** —— code 维护「产品 → 驱动变量」映射表

第 3 层的映射表覆盖主流周期品;没命中的产品交给 LLM 自己判断(输出里会
标明「未识别驱动变量」,避免假装知道)。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

from src.config import YI
from src.tools.company_profile_fetcher import (
    load_business_segments,
    load_company_profile,
    refresh_company_business,
)

logger = logging.getLogger("Skills.Cyclical")


# ──────────────────────────────────────────────────────────────────────────────
# 产品 → 周期驱动变量映射表
# ──────────────────────────────────────────────────────────────────────────────
#
# key 是主营产品名里的关键词(子串匹配,长的优先),value 是:
#   driver  : 价格驱动变量(周期波动的源头)
#   chain   : 产业链位置(上游资源 / 中游加工 / 下游制品)
#   note    : 该类周期股的典型分析要点
#
# 只覆盖**分析周期股时真正常用**的大宗与周期品;没命中的不要硬套。

PRODUCT_CYCLE_DRIVERS: Dict[str, Dict[str, str]] = {
    # ── 能源 / 煤炭 ──
    "动力煤": {
        "driver": "动力煤价格(港口/产地现货)",
        "chain": "上游资源",
        "note": "看长协比例、煤价弹性、产量与单吨成本",
    },
    "焦煤": {
        "driver": "焦煤价格 + 下游钢厂需求",
        "chain": "上游资源",
        "note": "看焦化产能利用率、钢铁限产对焦煤价的压制",
    },
    "无烟煤": {
        "driver": "无烟煤(喷吹煤/化工用)价格",
        "chain": "上游资源",
        "note": "看喷吹煤对铁水的替代弹性",
    },
    "煤炭": {
        "driver": "煤炭价格(动力煤/焦煤)",
        "chain": "上游资源",
        "note": "看产量、长协比例、吨煤成本与煤价弹性",
    },
    "瘦煤": {
        "driver": "煤炭价格(主焦煤/喷吹煤)",
        "chain": "上游资源",
        "note": "看主焦煤价格与配煤结构",
    },
    # 「煤」是兜底 —— 关键词按长度降序匹配,「煤炭」「焦煤」等更长词先命中,
    # 只有「贫瘦煤」这类不含已登记关键词的才会落到这里(实测神火产品名)。
    "煤": {
        "driver": "煤炭价格",
        "chain": "上游资源",
        "note": "看产量、长协比例与吨煤成本",
    },
    "原油": {
        "driver": "国际原油价格(Brent/WTI)",
        "chain": "上游资源",
        "note": "看炼油价差、库存损益、资本开支纪律",
    },
    "天然气": {
        "driver": "天然气价格(门站价/LNG 进口价)",
        "chain": "上游资源",
        "note": "看气源结构、顺价能力",
    },
    # ── 有色 ──
    "电解铝": {
        "driver": "电解铝价格 + 氧化铝价格 + 电力成本",
        "chain": "中游加工",
        "note": "看铝价与氧化铝/电力成本剪刀差、自备电比例、产能天花板",
    },
    "氧化铝": {
        "driver": "氧化铝价格 + 铝土矿价格",
        "chain": "中游加工",
        "note": "看矿价、产能投放、焙烧成本",
    },
    "铝": {
        "driver": "铝价",
        "chain": "中游加工",
        "note": "看铝价与成本剪刀差",
    },
    "电解铜": {
        "driver": "铜价 + 硫酸等副产价格",
        "chain": "中游加工",
        "note": "看铜价、加工费(TC/RC)、矿端扰动",
    },
    "铜": {
        "driver": "铜价",
        "chain": "中游加工",
        "note": "看铜价与加工费",
    },
    "铅锌": {
        "driver": "铅/锌价格",
        "chain": "中游加工",
        "note": "看锌冶炼加工费、伴生矿抵扣",
    },
    "镍": {
        "driver": "镍价(LME/国内镍板)",
        "chain": "中游加工",
        "note": "看镍价、镍铁/湿法成本曲线、印尼产能投放",
    },
    "黄金": {
        "driver": "黄金价格(伦敦金/上海金)",
        "chain": "上游资源",
        "note": "看金价、产量、克金成本",
    },
    "白银": {
        "driver": "白银价格",
        "chain": "上游资源",
        "note": "看金银比、伴生银抵扣",
    },
    "锌": {"driver": "锌价", "chain": "中游加工", "note": "看锌冶炼加工费"},
    "锡": {"driver": "锡价", "chain": "上游资源", "note": "看缅甸/印尼供给"},
    # ── 黑色 ──
    "螺纹钢": {
        "driver": "螺纹钢/钢材价格 + 地产基建需求",
        "chain": "下游制品",
        "note": "看吨钢毛利、产能利用率、地产开工",
    },
    "钢材": {
        "driver": "钢材价格 + 地产基建需求",
        "chain": "下游制品",
        "note": "看吨钢毛利、库存周期、地产与基建需求",
    },
    "铁矿": {
        "driver": "铁矿石价格 + 钢厂产量",
        "chain": "上游资源",
        "note": "看发运、港存、钢厂铁水产量",
    },
    "焦炭": {
        "driver": "焦炭价格 + 钢铁产量",
        "chain": "中游加工",
        "note": "看焦化利润、限产传导",
    },
    # ── 化工 ──
    "聚丙烯": {"driver": "聚丙烯价格 + 原油/石脑油成本", "chain": "中游加工", "note": "看价差与新增产能"},
    "聚乙烯": {"driver": "聚乙烯价格 + 油价", "chain": "中游加工", "note": "看价差与进口冲击"},
    "PVC": {"driver": "PVC 价格 + 电石成本", "chain": "中游加工", "note": "看电石/乙烯成本"},
    "纯碱": {"driver": "纯碱价格 + 玻璃/光伏需求", "chain": "中游加工", "note": "看远期产能投放与光伏玻璃冷修"},
    "尿素": {"driver": "尿素价格 + 煤价", "chain": "中游加工", "note": "看煤头成本差与出口配额"},
    "化肥": {"driver": "化肥价格 + 天然气/煤价成本", "chain": "中游加工", "note": "看出口政策与成本曲线"},
    "农药": {"driver": "农药价格 + 库存周期", "chain": "下游制品", "note": "看去库存节奏与开工"},
    "化纤": {"driver": "化纤价格 + 油价", "chain": "下游制品", "note": "看装置检修与新增产能"},
    "涤纶": {"driver": "涤纶长丝/短纤价格 + 油价", "chain": "下游制品", "note": "看织造开工与库存"},
    # ── 建材 / 造纸 ──
    "水泥": {
        "driver": "水泥价格 + 地产基建需求",
        "chain": "下游制品",
        "note": "看错峰生产、熟料产能、区域需求",
    },
    "玻璃": {
        "driver": "浮法玻璃价格 + 地产竣工",
        "chain": "下游制品",
        "note": "看冷修产线与库存天数",
    },
    "纸浆": {"driver": "纸浆价格", "chain": "上游资源", "note": "看全球新增产能"},
    "造纸": {"driver": "纸价 + 纸浆成本", "chain": "下游制品", "note": "看浆价差与需求"},
    # ── 农业 ──
    "生猪": {
        "driver": "生猪价格 + 能繁母猪存栏",
        "chain": "下游制品",
        "note": "看产能去化节奏与完全成本",
    },
    "白羽鸡": {"driver": "鸡价 + 祖代更新量", "chain": "下游制品", "note": "看引种量与毛鸡价"},
    "水产": {"driver": "鱼价", "chain": "下游制品", "note": "看存塘量与饲料成本"},
    # ── 有色加工 / 新材料 ──
    "铝箔": {
        "driver": "铝箔加工费 + 电解铝价格",
        "chain": "下游制品",
        "note": "看加工费与电池/包装需求",
    },
    "铝箔坯料": {
        "driver": "电解铝价格 + 铝箔加工费",
        "chain": "中游加工",
        "note": "多为自用中间品(把电解铝加工成箔),看加工费传导而非独立售价",
    },
    "电池": {"driver": "电池材料价格 + 新能源车需求", "chain": "下游制品", "note": "看产能利用率与提价节奏"},
    "碳酸锂": {
        "driver": "碳酸锂价格",
        "chain": "上游资源",
        "note": "看盐湖/云母/非洲产能投放节奏",
    },
    "稀土": {"driver": "稀土价格 + 配额政策", "chain": "上游资源", "note": "看配额与指标价格"},
    "钨": {"driver": "钨精矿价格 + 出口管制", "chain": "上游资源", "note": "看配额与海外供给"},
    "硅": {"driver": "工业硅/多晶硅价格", "chain": "上游资源", "note": "看库存与复产节奏"},
}

# 匹配的优先级:关键词越长越具体,先匹配长的
# (「电解铝」应先于「铝」命中,否则所有铝产品都算成同一个驱动变量)
_DRIVER_KEYWORDS: List[Tuple[str, Dict[str, str]]] = sorted(
    PRODUCT_CYCLE_DRIVERS.items(),
    key=lambda kv: len(kv[0]),
    reverse=True,
)


def match_cycle_driver(product_name: Optional[str]) -> Optional[Dict[str, str]]:
    """产品名 → 周期驱动变量(命中映射表才返回)。

    多字关键词优先，单字仅允许完整产品名匹配。
    没命中返回 None —— 让 LLM 自己判断,别假装知道。
    """
    if not product_name:
        return None
    name = str(product_name).strip()
    for keyword, info in _DRIVER_KEYWORDS:
        if keyword == name or (len(keyword) > 1 and keyword in name):
            return {"matched_keyword": keyword, **info}
    return None


# ──────────────────────────────────────────────────────────────────────────────
# 组装给 LLM 的业务上下文
# ──────────────────────────────────────────────────────────────────────────────


def _latest_only(segments: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """只保留最新一期的报告期。

    必须统一过滤:联网抓回来的主营构成是**多期**的(东财一次返回 10 期),
    直接拿去排序会混期 —— 神火会出现「电解铝 70.27%(2025年报)、
    69.4%(2025中报)、68.78%(2026中报)」三行并列,读者会以为是三个产品。
    """
    dates = [
        s.get("report_date") for s in segments if s.get("report_date") is not None
    ]
    if not dates:
        return segments
    latest = max(dates)
    return [s for s in segments if s.get("report_date") == latest]


def _percentage(value: float) -> float:
    return round(value * 100 if abs(value) <= 1 else value, 2)


def _segment_view(seg: Dict[str, Any]) -> Dict[str, Any]:
    """一条主营构成 → 紧凑 dict(比例转百分比,便于阅读)。"""
    out: Dict[str, Any] = {
        "分类": seg.get("segment_type"),
        "项目": seg.get("item_name"),
        "报告期": str(seg.get("report_date") or ""),
    }
    if seg.get("revenue_ratio") is not None:
        out["收入占比(%)"] = _percentage(seg["revenue_ratio"])
    if seg.get("profit_ratio") is not None:
        out["利润占比(%)"] = _percentage(seg["profit_ratio"])
    if seg.get("gross_margin") is not None:
        out["毛利率(%)"] = _percentage(seg["gross_margin"])
    if seg.get("revenue") is not None:
        out["主营收入(亿元)"] = round(seg["revenue"] / YI, 2)
    driver = match_cycle_driver(seg.get("item_name"))
    if driver:
        out["价格驱动变量"] = driver["driver"]
        out["产业链位置"] = driver["chain"]
    return out


def build_business_context(
    stock_code: str,
    *,
    refresh: bool = False,
    with_history: bool = False,
) -> Dict[str, Any]:
    """取公司业务上下文(概况 + 主营构成 + 周期驱动变量)。

    流程:读库 → 没数据(或 refresh=True)→ 联网抓 + 落库 → 再读。
    联网全失败时返回空上下文(``available=False``),调用方要能降级,
    **不能**因为拿不到业务信息就让整个分析失败。

    Args:
        stock_code: 6 位代码。
        refresh: True → 强制重新联网抓(忽略缓存)。
        with_history: True → 额外返回多期主营构成(看业务结构变化)。

    Returns:
        {
          "available": bool,
          "profile": {...} | None,
          "segments": [...],          # 最新一期
          "segment_history": [...],   # 多期(with_history=True 时)
          "cycle_drivers": [...],     # 主要产品的价格驱动变量
          "top_products": [...],      # 按收入占比排序的主要产品
          "notes": [...],             # 抓取过程的说明(降级原因等)
        }
    """
    notes: List[str] = []
    profile: Optional[Dict[str, Any]] = None
    segments: List[Dict[str, Any]] = []

    if refresh:
        result = refresh_company_business(stock_code)
        if result.get("fetched"):
            profile = result.get("profile") or load_company_profile(stock_code)
            segments = result.get("segments") or load_business_segments(
                stock_code, latest_only=True,
            )
        else:
            notes.append("联网抓取公司业务信息失败")
    else:
        profile = load_company_profile(stock_code)
        segments = load_business_segments(stock_code, latest_only=True)
        if not profile and not segments:
            result = refresh_company_business(stock_code)
            if result.get("fetched"):
                profile = result.get("profile") or load_company_profile(stock_code)
                segments = result.get("segments") or load_business_segments(stock_code, latest_only=True)
            else:
                notes.append("联网抓取公司业务信息失败,且本地无缓存")

    # 统一按最新一期过滤(联网抓的是多期,读库可能也是)
    segments = _latest_only(segments)

    if not profile and not segments:
        return {
            "available": False,
            "profile": None,
            "segments": [],
            "segment_history": [],
            "cycle_drivers": [],
            "top_products": [],
            "notes": notes or ["未取到公司业务信息"],
        }

    # ── 主要产品(按收入占比排序,取前 6)──
    product_segments = [
        s for s in segments if s.get("segment_type") == "按产品分类"
    ]
    if not product_segments:
        product_segments = [
            s for s in segments if s.get("segment_type") == "按行业分类"
        ]
    product_segments.sort(
        key=lambda s: (s.get("revenue_ratio") is None,
                       -(s.get("revenue_ratio") or 0)),
    )
    top_products = [_segment_view(s) for s in product_segments[:6]]

    # ── 周期驱动变量(去重,按收入占比排序)──
    drivers: List[Dict[str, Any]] = []
    seen = set()
    for seg in product_segments:
        info = match_cycle_driver(seg.get("item_name"))
        if not info:
            continue
        key = (info["driver"], info["chain"])
        if key in seen:
            continue
        seen.add(key)
        drivers.append({
            "产品": seg.get("item_name"),
            "收入占比(%)": (
                _percentage(seg["revenue_ratio"])
                if seg.get("revenue_ratio") is not None else None
            ),
            "价格驱动变量": info["driver"],
            "产业链位置": info["chain"],
            "分析要点": info["note"],
        })

    unmatched = [
        s.get("item_name") for s in product_segments
        if s.get("revenue_ratio") is not None
        and s.get("revenue_ratio") >= 0.05
        and not match_cycle_driver(s.get("item_name"))
    ]
    if unmatched:
        notes.append(
            "以下主要产品未匹配到周期驱动变量(需自行判断):"
            + "、".join(str(u) for u in unmatched)
        )

    ctx: Dict[str, Any] = {
        "available": True,
        "profile": {
            "公司全称": profile.get("company_name"),
            "所属行业": profile.get("industry"),
            "主营业务": profile.get("main_business"),
            "经营范围": profile.get("business_scope"),
            "产品类型": profile.get("product_types"),
            "产品名称": profile.get("product_names"),
            "数据来源": profile.get("source"),
        } if profile else None,
        "segments": [_segment_view(s) for s in segments],
        "segment_history": (
            [_segment_view(s) for s in load_business_segments(
                stock_code, latest_only=False,
            )]
            if with_history else []
        ),
        "cycle_drivers": drivers,
        "top_products": top_products,
        # 外部来源(非本地数据库)的公开链接 —— 报告末尾「参考链接」章节要引用
        "source_pages": _collect_source_pages(profile, segments, stock_code),
        "notes": notes,
    }
    return ctx


def _collect_source_pages(
    profile: Optional[Dict[str, Any]],
    segments: List[Dict[str, Any]],
    stock_code: str,
) -> List[Dict[str, Any]]:
    """汇总本次用到的**外部来源**及其公开网页链接。

    报告里「公司经营什么」那一节(主营业务 / 主营构成 / 驱动变量)不是从本地
    数据库读出来的,而是联网抓的 —— 读者要能自己去核对,就得给出链接。

    Returns:
        [{"source", "label", "url", "used_for"}],按使用顺序。
    """
    from src.tools.company_profile_fetcher import (
        SOURCE_LABELS,
        source_page_url,
    )

    used: List[str] = []
    # 概况:profile.source 形如 "cninfo+ths"
    if profile:
        for s in str(profile.get("source") or "").split("+"):
            if s and s not in used:
                used.append(s)
    # 主营构成:只有拿到数据才算用了这个源
    if segments and "zygc_em" not in used:
        used.append("zygc_em")

    pages: List[Dict[str, Any]] = []
    for s in used:
        url = source_page_url(s, stock_code)
        if not url:
            continue
        pages.append({
            "source": s,
            "label": SOURCE_LABELS.get(s, s),
            "url": url,
            "used_for": "公司经营什么 · 业务信息",
        })
    return pages
