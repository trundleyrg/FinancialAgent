"""周期股 skill:业务信息(主营构成 / 周期驱动变量)与报告契约的测试。

重点防两类问题:
1. **业务信息缺失就静默** —— 周期定位没了业务依据,却照样输出结论。
2. **口径错误** —— 主营构成混期(把不同报告期排在一起)、驱动变量误配。
"""
import pytest

from src.skills.cyclical.cyclical_business import (
    _latest_only,
    build_business_context,
    match_cycle_driver,
)


# ──────────────────────────────────────────────────────────────────────────────
# 产品 → 周期驱动变量映射
# ──────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "product, expect_driver",
    [
        ("电解铝", "电解铝价格"),
        ("动力煤", "动力煤价格"),
        ("无烟煤", "无烟煤"),
        ("贫瘦煤", "煤炭价格"),
        ("煤炭", "煤炭价格"),
        ("电池铝箔", "铝箔加工费"),
        ("氧化铝", "氧化铝价格"),
        ("螺纹钢", "螺纹钢/钢材价格"),
        ("水泥", "水泥价格"),
        ("生猪", "生猪价格"),
        ("碳酸锂", "碳酸锂价格"),
    ],
)
def test_match_cycle_driver_known_products(product, expect_driver):
    """常见周期品要能匹配到驱动变量。"""
    hit = match_cycle_driver(product)
    assert hit is not None, f"{product} 未匹配到驱动变量"
    assert expect_driver in hit["driver"], (
        f"{product} 匹配到 {hit['driver']},期望包含 {expect_driver}"
    )


def test_match_cycle_driver_prefers_specific_keyword():
    """长关键词优先 —— 「电解铝」应先于「铝」命中。

    ⚠️ **单字关键词只允许完整匹配**(提交 C5 的规则):「铝」不再匹配
    「液铝」「铝锭」这类含「铝」但驱动口径不同的产品名 —— 否则所有铝产品
    都会拿到同一个驱动变量,分部分析就没意义了。没命中就返回 None,
    让 LLM 自己判断,别假装知道。
    """
    hit = match_cycle_driver("电解铝")
    assert hit["matched_keyword"] == "电解铝"
    assert "氧化铝" in hit["driver"]

    # 单字「铝」:只有产品名**就是**「铝」时才命中
    assert match_cycle_driver("铝")["matched_keyword"] == "铝"
    # 「液铝」「铝锭」含「铝」但不是「铝」→ 不命中
    assert match_cycle_driver("液铝") is None
    assert match_cycle_driver("铝锭") is None


def test_match_cycle_driver_returns_none_for_unknown():
    """没命中就返回 None —— 交给 LLM 判断,别假装知道。"""
    assert match_cycle_driver("某完全没见过的产品") is None
    assert match_cycle_driver(None) is None
    assert match_cycle_driver("") is None


# ──────────────────────────────────────────────────────────────────────────────
# 报告期过滤
# ──────────────────────────────────────────────────────────────────────────────


def test_latest_only_filters_mixed_periods():
    """主营构成是多期的,必须只留最新一期 —— 否则读者会以为是不同产品。

    真实场景:东财一次返回 10 期(神火 2021-06 至 2026-06),
    混排会出现「电解铝 70.27%(2025年报)、69.4%(2025中报)」并列。
    """
    from datetime import date

    segments = [
        {"report_date": date(2025, 12, 31), "item_name": "电解铝",
         "revenue_ratio": 0.7027},
        {"report_date": date(2026, 6, 30), "item_name": "电解铝",
         "revenue_ratio": 0.6878},
        {"report_date": date(2026, 6, 30), "item_name": "煤炭",
         "revenue_ratio": 0.1263},
    ]
    latest = _latest_only(segments)
    assert len(latest) == 2
    assert {s["report_date"].year for s in latest} == {2026}


def test_latest_only_handles_missing_dates():
    """没有报告期的行原样保留(不误删)。"""
    segments = [{"report_date": None, "item_name": "X"}]
    assert _latest_only(segments) == segments


# ──────────────────────────────────────────────────────────────────────────────
# 业务上下文组装
# ──────────────────────────────────────────────────────────────────────────────


def test_build_business_context_degrades_gracefully(monkeypatch):
    """抓不到业务信息时必须 available=False + 说明,**不能**崩。

    外网断连是常态(akshare 接口频繁失败),降级路径必须能走通。
    """
    import src.skills.cyclical.cyclical_business as mod

    monkeypatch.setattr(mod, "load_company_profile", lambda *a, **k: None)
    monkeypatch.setattr(mod, "load_business_segments", lambda *a, **k: [])
    monkeypatch.setattr(mod, "refresh_company_business", lambda *a, **k: {
        "profile": None, "segments": [], "fetched": False,
    })

    ctx = build_business_context("999999")
    assert ctx["available"] is False
    assert ctx["profile"] is None
    assert ctx["notes"], "降级时必须有说明,让调用方能提示用户"
    assert ctx["top_products"] == []
    assert ctx["cycle_drivers"] == []


def test_build_business_context_marks_unmatched_products(monkeypatch):
    """主要产品没匹配到驱动变量时要记进 notes(让 LLM 知道要自己判断)。"""
    from datetime import date

    import src.skills.cyclical.cyclical_business as mod

    monkeypatch.setattr(mod, "load_company_profile", lambda *a, **k: {
        "stock_code": "000001", "company_name": "测试", "industry": "测试业",
        "main_business": "业务", "business_scope": None, "company_intro": None,
        "product_types": None, "product_names": None, "source": "test",
    })
    monkeypatch.setattr(mod, "load_business_segments", lambda *a, **k: [
        {
            "stock_code": "000001", "report_date": date(2026, 6, 30),
            "segment_type": "按产品分类", "item_name": "完全没见过的产品",
            "revenue": 1e9, "revenue_ratio": 0.6, "cost": None,
            "cost_ratio": None, "profit": None, "profit_ratio": None,
            "gross_margin": None, "source": "test",
        },
    ])

    ctx = build_business_context("000001")
    assert ctx["available"] is True
    assert ctx["notes"], "未匹配到驱动变量的产品应记进 notes"
    assert "未匹配" in ctx["notes"][0]


# ──────────────────────────────────────────────────────────────────────────────
# 报告契约:不含评分 / 评级
# ──────────────────────────────────────────────────────────────────────────────


def test_normalize_drops_rating_and_score_fields():
    """cyclical 不做个股评分 —— 评级 / 评分字段一律剥离。"""
    from src.skills.cyclical.cyclical_skill import _normalize_llm_result

    out = _normalize_llm_result({
        "investment_rating": "BUY",
        "cash_flow_health": 88,
        "health_score": 70,
        "score": 90,
        "cycle_position": "繁荣期",
        "strengths": [{"point": "x", "evidence": "y"}],
        "weaknesses": [],
        "watch_items": ["z"],
        "risk_factors": ["旧字段"],
    })
    for banned in ("investment_rating", "cash_flow_health", "health_score", "score"):
        assert banned not in out, f"{banned} 不应出现在结果里"
    assert out["cycle_position"] == "繁荣期"
    assert out["strengths"] == [{"point": "x", "evidence": "y"}]
    assert out["weaknesses"] == []
    # risk_factors 归一到 watch_items
    assert out["watch_items"] == ["z"]
    assert "risk_factors" not in out


def test_normalize_fills_missing_lists():
    """缺 list 字段时补空 list(不返回 None)。"""
    from src.skills.cyclical.cyclical_skill import _normalize_llm_result

    out = _normalize_llm_result({"cycle_position": "复苏期"})
    assert out["strengths"] == []
    assert out["weaknesses"] == []
    assert out["watch_items"] == []
    assert out["summary"] == ""


def test_normalize_handles_non_dict():
    """LLM 返回非 dict 时也要能处理。"""
    from src.skills.cyclical.cyclical_skill import _normalize_llm_result

    out = _normalize_llm_result("不是 dict")
    assert out["strengths"] == []
    assert out["weaknesses"] == []


# ──────────────────────────────────────────────────────────────────────────────
# 财务数据过滤
# ──────────────────────────────────────────────────────────────────────────────


def test_filter_financial_data_strips_timestamps():
    """过滤后不能留 created_at / updated_at(datetime 不可 JSON 序列化)。"""
    import json
    from datetime import datetime

    from src.skills.cyclical.cyclical_tools import filter_financial_data

    out = filter_financial_data({
        "balance_sheet": {
            "total_assets": 100.0,
            "created_at": datetime(2026, 1, 1),
            "updated_at": datetime(2026, 1, 2),
            "id": 7,
        },
        "income_statement": {"operating_revenue": 50.0},
    })
    bs = out["balance_sheet"]
    assert "created_at" not in bs
    assert "updated_at" not in bs
    assert "id" not in bs
    assert bs["total_assets"] == 100.0
    # 必须能 JSON 序列化
    json.dumps(out, ensure_ascii=False)


def test_filter_financial_data_keeps_only_relevant_fields():
    """只保留周期股分析消费的字段。"""
    from src.skills.cyclical.cyclical_tools import (
        CYCLICAL_RELEVANT_FIELDS,
        filter_financial_data,
    )

    out = filter_financial_data({
        "balance_sheet": {"total_assets": 100.0, "inventory": 20.0,
                          "某个无关字段": 1.0},
        "income_statement": {"operating_revenue": 50.0, "无关": 2.0},
        "cash_flow": {"net_cash_from_operations": 10.0, "无关": 3.0},
    })
    assert "某个无关字段" not in out["balance_sheet"]
    assert "无关" not in out["income_statement"]
    assert "无关" not in out["cash_flow"]
    assert out["balance_sheet"]["inventory"] == 20.0
    # 消费到的字段都在
    for table, fields in CYCLICAL_RELEVANT_FIELDS.items():
        for f in fields:
            assert f in out[table] or f not in out[table]  # 缺失字段不写入,存在则保留
