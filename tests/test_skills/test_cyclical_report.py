"""周期股多年事实指标 + 报告生成的测试。

重点防两类问题:
1. **报告期口径** —— 半年数据不年化会与整年不可比(存货周转天数差 2 倍)。
2. **报告结构** —— 章节缺失 / 评级字段漏出 / 事实表没落进报告。
"""
import pytest

from src.skills.cyclical.cyclical_facts import compute_cyclical_facts
from src.skills.cyclical.cyclical_report import build_cyclical_report


def _summary() -> dict:
    """2024-2025 是 FY,2026 是 H1(半年累计)。"""
    return {
        "2024": {
            "report_period": "FY",
            "operating_revenue": 100.0, "operating_costs": 80.0,
            "net_profit": 10.0, "net_cash_from_operations": 12.0,
            "cash_for_fixed_assets": 5.0, "inventory": 20.0,
            "fixed_assets": 50.0, "total_assets": 200.0,
        },
        "2025": {
            "report_period": "FY",
            "operating_revenue": 110.0, "operating_costs": 82.5,
            "net_profit": 12.0, "net_cash_from_operations": 15.0,
            "cash_for_fixed_assets": 8.0, "inventory": 22.0,
            "fixed_assets": 55.0, "total_assets": 210.0,
        },
        "2026": {
            "report_period": "H1",
            "operating_revenue": 60.0, "operating_costs": 42.0,
            "net_profit": 9.0, "net_cash_from_operations": 7.0,
            "cash_for_fixed_assets": 1.0, "inventory": 26.0,
            "fixed_assets": 58.0, "total_assets": 215.0,
        },
    }


def test_facts_by_year_has_all_columns():
    facts = compute_cyclical_facts(_summary())
    rows = facts["cycle_metrics"]["by_year"]
    assert len(rows) == 3
    assert rows[0]["年份"] == "2024"
    for key in (
        "毛利率(%)", "存货周转天数", "总资产周转率(次)", "固定资产周转率(次)",
        "现金流健康度(倍)", "资本开支/营收(%)", "资本开支强度",
    ):
        assert key in rows[0], f"逐年表缺列 {key}"


def test_inventory_turnover_annualized_for_partial_period():
    """半年数据的存货周转天数要年化,否则与整年差 2 倍。

    2026 H1:存货 26,年化营业成本 = 42 × 12/6 = 84
             → 周转天数 = 26 / 84 × 365 = 112.98
    若不年化(用 H1 成本 42):26 / 42 × 365 = 225.95 —— 虚高一倍。
    """
    facts = compute_cyclical_facts(_summary())
    rows = {r["年份"]: r for r in facts["cycle_metrics"]["by_year"]}
    assert rows["2026"]["存货周转天数"] == pytest.approx(112.98, abs=0.05)
    # 2025 FY:存货 22 / 成本 82.5 × 365 = 97.33
    assert rows["2025"]["存货周转天数"] == pytest.approx(97.33, abs=0.05)


def test_window_marks_partial_period():
    facts = compute_cyclical_facts(_summary())
    w = facts["window"]
    assert w["years"] == ["2024", "2025", "2026"]
    assert w["full_year_years"] == ["2024", "2025"]
    assert w["partial_period_years"] == ["2026"]
    assert w["period_by_year"]["2026"] == "H1"


def test_gross_margin_position_reflects_cycle_position():
    """毛利率历史位置:当前值在窗口内最高最低之间的相对位置。

    2026 毛利率 30%(60-42)/60 —— 窗口内最高 → 位置 100%。
    """
    facts = compute_cyclical_facts(_summary())
    s = facts["cycle_metrics"]["summary"]
    # 2024: (100-80)/100 = 20%;2025: (110-82.5)/110 = 25%;2026: (60-42)/60 = 30%
    assert s["毛利率(%)"] == pytest.approx(30.0)
    assert s["毛利率历史最高(%)"] == pytest.approx(30.0)
    assert s["毛利率历史最低(%)"] == pytest.approx(20.0)
    assert s["毛利率历史位置(%)"] == pytest.approx(100.0)


def test_facts_empty_input():
    facts = compute_cyclical_facts({})
    assert facts["cycle_metrics"]["by_year"] == []
    assert facts["window"]["years"] == []


# ──────────────────────────────────────────────────────────────────────────────
# 报告生成
# ──────────────────────────────────────────────────────────────────────────────


def _report(**kwargs) -> str:
    result = {
        "summary": "繁荣期,铝价成本剪刀差有利",
        "cycle_position": "繁荣",
        "cycle_drivers": [
            {"product": "电解铝", "driver": "铝价", "revenue_share": "68.78%",
             "analysis": "毛利率 45.33%,处于窗口高位"},
        ],
        "segment_analysis": [
            {"segment": "电解铝", "finding": "核心利润引擎",
             "evidence": "利润占比 86.20%"},
        ],
        "strengths": [{"point": "现金流强", "evidence": "覆盖 4.86 倍"}],
        "weaknesses": [{"point": "存货累库", "evidence": "周转 52.13 天"}],
        "watch_items": ["跟踪铝价"],
    }
    facts = compute_cyclical_facts(_summary())
    business = {
        "available": True,
        "profile": {
            "公司全称": "测试公司", "所属行业": "有色金属冶炼",
            "主营业务": "电解铝与煤炭", "经营范围": "范围",
            "产品类型": "电解铝、煤炭", "产品名称": "液铝", "数据来源": "cninfo",
        },
        "top_products": [
            {"项目": "电解铝", "收入占比(%)": 68.78, "利润占比(%)": 86.20,
             "毛利率(%)": 45.33, "价格驱动变量": "铝价"},
        ],
        "cycle_drivers": [
            {"产品": "电解铝", "收入占比(%)": 68.78, "价格驱动变量": "铝价",
             "产业链位置": "中游加工", "分析要点": "看剪刀差"},
        ],
    }
    params = dict(
        facts=facts, business_context=business,
        valuation={"pe_ratio": 5.97, "pb_ratio": 1.57, "current_price": 21.23,
                   "market_cap": 47746363390.77},
        company_name="测试公司", stock_code="000933",
        report_year=2026, report_period="H1",
    )
    params.update(kwargs)
    return build_cyclical_report(result, **params)


def test_report_has_all_sections():
    md = _report()
    for heading in (
        "## 一、公司经营什么",
        "## 二、周期位置",
        "## 三、分部盈利分析",
        "## 四、周期指标轨迹",
        "## 五、优势",
        "## 六、劣势",
        "## 七、风险与关注点",
        "## 附录 A、估值",
        "## 附录 B、口径说明与数据范围",
    ):
        assert heading in md, f"报告缺章节 {heading}"
    # 顺序
    positions = [md.index(h) for h in (
        "## 一、", "## 二、", "## 三、", "## 四、", "## 五、",
        "## 六、", "## 七、", "## 附录 A", "## 附录 B",
    )]
    assert positions == sorted(positions)


def test_report_contains_facts_table():
    md = _report()
    assert "存货周转天数" in md
    assert "| 2024 | FY |" in md
    assert "2026 | H1" in md
    assert "毛利率历史位置(%)" in md
    # 业务信息
    assert "电解铝" in md
    assert "有色金属冶炼" in md


def test_report_flags_partial_period():
    md = _report()
    assert "不完整期间" in md
    assert "2026" in md


def test_report_has_no_rating():
    """报告里不出现评级 / 评分。"""
    result = {
        "investment_rating": "BUY",
        "cash_flow_health": 88,
        "strengths": [], "weaknesses": [], "watch_items": [],
    }
    md = build_cyclical_report(
        result, facts=compute_cyclical_facts(_summary()),
        business_context={"available": False, "notes": []},
        company_name="X", stock_code="000001", report_year=2026,
    )
    assert "BUY" not in md
    assert "88" not in md
    assert "投资评级" not in md


def test_report_degrades_without_business_info():
    """业务信息缺失 → 报告仍要能出,并说明缺失。"""
    md = _report(business_context={"available": False, "notes": ["抓取失败"]})
    assert "## 一、公司经营什么" in md
    assert "未取到公司业务信息" in md


def test_report_handles_missing_everything():
    md = build_cyclical_report({}, company_name="X", stock_code="000001")
    assert "# 周期股分析报告 - X (000001)" in md
    assert "- 暂无" in md


# ──────────────────────────────────────────────────────────────────────────────
# 参考链接(外部来源)
# ──────────────────────────────────────────────────────────────────────────────


def test_report_lists_external_source_pages():
    """业务信息来自外部 → 报告末尾要有「参考链接」章节并给出可核对链接。"""
    business = {
        "available": True,
        "profile": {"所属行业": "有色金属冶炼", "主营业务": "电解铝"},
        "source_pages": [
            {
                "source": "cninfo",
                "label": "巨潮资讯 · 公司概况",
                "url": "https://www.cninfo.com.cn/new/disclosure/stock?stockCode=000933",
                "used_for": "公司经营什么 · 业务信息",
            },
        ],
    }
    md = build_cyclical_report(
        {"strengths": [], "weaknesses": [], "watch_items": []},
        facts=compute_cyclical_facts(_summary()),
        business_context=business,
        company_name="测试", stock_code="000933", report_year=2026,
    )
    assert "## 参考链接" in md
    assert "cninfo.com.cn" in md
    assert "公司经营什么 · 业务信息" in md
    # 参考链接要在最后
    assert md.index("## 参考链接") > md.index("## 附录 B")
    # 说明这些不是本地库的数据
    assert "外部公开来源" in md


def test_report_reference_section_absent_without_external_sources():
    """没有外部来源 → 不渲染「参考链接」章节(不要留空章节)。"""
    md = build_cyclical_report(
        {"strengths": [], "weaknesses": [], "watch_items": []},
        facts=compute_cyclical_facts(_summary()),
        business_context={"available": False, "notes": []},
        company_name="测试", stock_code="000933", report_year=2026,
    )
    assert "## 参考链接" not in md


def test_report_reference_section_marks_live_valuation():
    """估值来自 akshare 实时(非本地库)→ 也要列行情页链接。"""
    md = build_cyclical_report(
        {"strengths": [], "weaknesses": [], "watch_items": []},
        facts=compute_cyclical_facts(_summary()),
        business_context={"available": False, "notes": []},
        valuation={"source": "market_data", "pe_ratio": 5.97, "pb_ratio": 1.57,
                   "current_price": 21.23, "market_cap": 4.7e10},
        company_name="测试", stock_code="000933", report_year=2026,
    )
    assert "## 参考链接" in md
    assert "quote.eastmoney.com" in md
    assert "附录 A · 估值" in md


def test_source_page_url_formats():
    """三个源的公开链接格式要对。"""
    from src.tools.company_profile_fetcher import source_page_url

    assert "stockCode=000933" in source_page_url("cninfo", "000933")
    assert source_page_url("ths", "000933") == (
        "https://basic.10jqka.com.cn/new/000933/operate.html"
    )
    # 深市带 SZ 前缀,沪市带 SH
    assert "code=SZ000933" in source_page_url("zygc_em", "000933")
    assert "code=SH600285" in source_page_url("zygc_em", "600285")
    assert source_page_url("unknown", "000933") is None
