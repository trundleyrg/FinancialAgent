"""result_persister 测试:主报告整合 dividend_analysis 数据情况 + 判断结果。"""
from __future__ import annotations


import pytest

from src.graph.result_persister import (
    build_markdown_report,
    extract_analysis_results,
    load_dividend_data,
)


# ──────────────────────────────────────────────────────────────────────────────
# Fixtures
# ──────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def sample_trace_entries():
    """模拟主图 jsonl trace 内容(cyclical + fundamental + summary)。"""
    return [
        {"event_type": "session_start",
         "data": {"company": "东阿阿胶", "stock_code": "000423", "report_year": 2024}},
        {"event_type": "intent_classification",
         "data": {"stock_types": ["defensive"]}},
        {"event_type": "analysis_result", "node_name": "run_cyclical_analysis",
         "data": {"cycle_position": "成熟期", "investment_rating": "HOLD",
                    "reasoning": "周期股分析:稳定", "risk_factors": []}},
        {"event_type": "analysis_result", "node_name": "run_fundamental_analysis",
         "data": {"profitability": {"gross_margin": 70, "net_margin": 25, "roe": 15},
                    "investment_rating": "BUY", "reasoning": "基本面稳健",
                    "risk_factors": []}},
        {"event_type": "summary_result",
         "data": {"final_rating": "BUY", "key_highlights": ["毛利率提升"],
                    "risk_factors": [], "investment_suggestion": "中长期持有"}},
    ]


@pytest.fixture
def dividend_md(tmp_path):
    """制造一份标准的 dividend markdown(新结构:持续性 / 稳定性 / 优劣),return 路径。"""
    md = """# 红利股分析报告 - 测试公司 (999999) 2024年报

> 生成时间: 2026-12-07 10:00:00
> 报告期: 2024年 FY
> 分析窗口: 2022-2024(共 3 年)

---

## 一、分红持续性

![测试公司 红利股关键指标趋势](charts/dividend_trend_2024.png)

### 汇总

| 指标 | 数值 |
|------|------|
| 连续分红年限(年) | 8 |
| 窗口内分红年数 | 3 |
| 断档年份 | 无 |
| 每股分红 CAGR(%) | 20.00 |
| 分红率均值(%) | 69.42 |
| 分红率 >100% 的年份 | 无 |
| 自由现金流覆盖倍数 最小值 | 1.80 |

### 逐年数据

| 年份 | 每股分红(元) | 分红总额(亿元) | 分红率(%) | 经营现金流覆盖(倍) | 自由现金流覆盖(倍) | 货币资金/分红(倍) | 筹资净额/分红(倍) | 拆股情况 |
|------|------|------|------|------|------|------|------|------|
| 2022 | 0.45 | 4.50 | 56.25 | 2.00 | 1.80 | 5.00 | -0.50 | 无 |
| 2023 | 0.72 | 7.20 | 72.00 | 1.90 | 1.85 | 4.00 | -0.40 | 无 |
| 2024 | 0.96 | 9.60 | 80.00 | 2.10 | 1.90 | 3.50 | -0.30 | 无 |

> **口径说明**:分红总额优先取公告披露值。

---

## 二、经营稳定性

### 汇总

| 指标 | 数值 |
|------|------|
| 营收 CAGR(%) | 9.54 |
| 归母净利亏损年份 | 无 |
| 净现比均值(倍) | 1.25 |
| 资产负债率 最高(%) | 38.00 |

### 盈利能力

| 年份 | 营业收入(亿元) | 归母净利润(亿元) | 营收YoY(%) | 净利YoY(%) | 毛利率(%) | 净利率(%) | ROE(%) |
|------|------|------|------|------|------|------|------|
| 2024 | 60.00 | 12.00 | 9.09 | 20.00 | 40.00 | 20.00 | 15.00 |

---

## 三、优势

- **经营现金流常年覆盖分红**
  - 依据:自由现金流覆盖倍数 2022-2024 年均 ≥ 1.8 倍
- 每股分红逐年上升

## 四、劣势

- **分红率逐年抬升**
  - 依据:分红率 2022 年 56.25% → 2024 年 80.00%

---

## 五、风险与关注点

- 2024 年分红率达 80%,需关注盈利下降时的可持续性
- 高分红可能影响资本支出节奏

---

## 附录 A、估值与股息率

| 指标 | 数值 |
|------|------|
| 股息率(%) | 4.50 |
| 市盈率(倍) | 15.20 |

---

## 附录 B、口径说明与数据范围

- **分红率(%)** = 分红总额 ÷ 归母净利润 × 100。
"""
    md_file = tmp_path / "分析报告_分红_测试公司_999999_2024.md"
    md_file.write_text(md, encoding="utf-8")
    return tmp_path


# ──────────────────────────────────────────────────────────────────────────────
# load_dividend_data 测试
# ──────────────────────────────────────────────────────────────────────────────

def test_load_dividend_data_returns_none_when_no_md(tmp_path, monkeypatch):
    """memory_dir 下没有 dividend markdown → return None。"""
    monkeypatch.chdir(tmp_path)
    data = load_dividend_data(tmp_path)
    assert data is None


def test_load_dividend_data_picks_latest_md(tmp_path, monkeypatch):
    """多个 dividend md → 取最新的(按文件名排序)。"""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "分析报告_分红_X_999999_2023.md").write_text("OLDER", encoding="utf-8")
    (tmp_path / "分析报告_分红_X_999999_2024.md").write_text("NEWER", encoding="utf-8")
    data = load_dividend_data(tmp_path)
    assert data is not None
    assert data["source_md_name"].endswith("_2024.md")


def test_load_dividend_data_extracts_dividend_summary(tmp_path, monkeypatch, dividend_md):
    """从「一、分红持续性 → 汇总 / 逐年数据」提取汇总 dict + 逐年表。"""
    monkeypatch.chdir(dividend_md)
    data = load_dividend_data(dividend_md)

    assert data is not None
    s = data["dividend_summary"]
    assert s["连续分红年限(年)"] == "8"
    assert s["分红率均值(%)"] == "69.42"
    assert s["断档年份"] == "无"
    # 逐年表
    by_year = data["dividend_by_year_md"]
    assert "每股分红(元)" in by_year
    assert "分红率(%)" in by_year
    assert "2022" in by_year
    assert "2024" in by_year


def test_load_dividend_data_extracts_operating_summary(tmp_path, monkeypatch, dividend_md):
    """从「二、经营稳定性 → 汇总」提取 dict。"""
    monkeypatch.chdir(dividend_md)
    data = load_dividend_data(dividend_md)

    ops = data["operating_summary"]
    assert ops["营收 CAGR(%)"] == "9.54"
    assert ops["归母净利亏损年份"] == "无"
    assert ops["净现比均值(倍)"] == "1.25"


def test_load_dividend_data_extracts_points_without_rating(tmp_path, monkeypatch, dividend_md):
    """从「三、优势 / 四、劣势 / 五、风险与关注点」提取;不再有评级字段。"""
    monkeypatch.chdir(dividend_md)
    data = load_dividend_data(dividend_md)

    # 「依据」行并入上一条结论
    assert data["strengths"] == [
        "经营现金流常年覆盖分红(依据:自由现金流覆盖倍数 2022-2024 年均 ≥ 1.8 倍)",
        "每股分红逐年上升",
    ]
    assert data["weaknesses"] == [
        "分红率逐年抬升(依据:分红率 2022 年 56.25% → 2024 年 80.00%)",
    ]
    assert any("80%" in w for w in data["watch_items"])
    # dividend skill 不做评分 / 评级
    assert "investment_rating" not in data
    assert "risk_factors" not in data


def test_load_dividend_data_drops_placeholder_bullets(tmp_path, monkeypatch):
    """占位项「- 暂无」不应被当成一条优势 / 劣势。"""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "分析报告_分红_X_999999_2024.md").write_text(
        "## 三、优势\n\n- 暂无\n\n## 四、劣势\n\n- 暂无\n", encoding="utf-8",
    )
    data = load_dividend_data(tmp_path)
    assert data["strengths"] == []
    assert data["weaknesses"] == []


# ──────────────────────────────────────────────────────────────────────────────
# build_markdown_report 整合 dividend section
# ──────────────────────────────────────────────────────────────────────────────

def test_build_markdown_report_embeds_dividend_section_when_available(
    tmp_path, monkeypatch, sample_trace_entries, dividend_md,
):
    """memory_dir 有 dividend md 时,主报告应在「基本面分析」和「综合投资建议」之间
    新增「红利股分析」section:持续性 + 稳定性 + 优势 / 劣势 / 关注点(无评级)。
    """
    monkeypatch.chdir(dividend_md)
    results = extract_analysis_results(sample_trace_entries)
    results["session_info"]["stock_code"] = "999999"
    md = build_markdown_report(results, memory_dir=dividend_md)

    # 1. dividend section 存在,子节齐全
    assert "## 四、红利股分析" in md, "主报告应新增「红利股分析」section"
    for sub in (
        "### 4.1 分红持续性", "### 4.2 经营稳定性",
        "### 4.3 优势", "### 4.4 劣势", "### 4.5 风险与关注点",
    ):
        assert sub in md, f"红利股 section 应含「{sub}」"

    # 2. 事实指标嵌入
    assert "69.42" in md          # 分红率均值
    assert "9.54" in md           # 营收 CAGR
    assert "每股分红(元)" in md   # 逐年表

    # 3. 优劣条目嵌入
    assert "经营现金流常年覆盖分红" in md
    assert "分红率逐年抬升" in md

    # 4. 不含分红评级(评级只在「综合投资建议」里由 summary 给出)
    assert "分红评级" not in md

    # 5. 位置正确:dividend section 在基本面分析之后、综合投资建议之前
    fundamental_pos = md.index("基本面分析")
    dividend_pos = md.index("红利股分析")
    summary_pos = md.index("综合投资建议")
    assert fundamental_pos < dividend_pos < summary_pos


def test_build_markdown_report_omits_dividend_when_no_data(
    tmp_path, monkeypatch, sample_trace_entries,
):
    """memory_dir 没有 dividend md → 主报告不含分红分析(向后兼容)。"""
    monkeypatch.chdir(tmp_path)
    results = extract_analysis_results(sample_trace_entries)
    md = build_markdown_report(results, memory_dir=tmp_path)

    assert "红利股分析" not in md
    # 原有 section 都还在
    assert "周期股分析" in md
    assert "基本面分析" in md
    assert "综合投资建议" in md

def test_current_run_does_not_reuse_other_dividend_reports(dividend_md):
    report = next(dividend_md.glob("分析报告_分红_*.md"))
    other = dividend_md / "分析报告_分红_最新_2099.md"
    other.write_text(report.read_text(encoding="utf-8").replace("69.42", "88.88"), encoding="utf-8")
    results = {"dividend_analysis": None}
    assert "## 四、红利股分析" not in build_markdown_report(results, memory_dir=dividend_md)
    results["dividend_analysis"] = {"report_path": str(report)}
    md = build_markdown_report(results, memory_dir=dividend_md)
    assert "69.42" in md and "88.88" not in md


def test_structured_dividend_replay_without_markdown(tmp_path):
    data = {
        "report_path": str(tmp_path / "missing.md"),
        "facts": {"dividend_sustainability": {
            "summary": {"payout_ratio_mean_pct": 42.5},
            "by_year": [{"年份": 2024, "报告期": "FY", "每股分红(元)": 1.23}],
        }},
        "strengths": [{"point": "样本优势", "evidence": "连续五年"}],
    }
    results = extract_analysis_results([{"event_type": "analysis_result", "node_name": "analysis_dividend",
                                         "data": data}])
    text = build_markdown_report(results)
    for item in ("42.50", "1.23", "样本优势", "连续五年", "dividend_analysis.facts"):
        assert item in text


@pytest.mark.parametrize("mismatch", [{"stock_code": "000001"}, {"report_year": 2025}, {"report_period": "Q3"}])
def test_old_trace_filters_dividend_by_session(dividend_md, mismatch):
    session = {"stock_code": "999999", "report_year": 2024, "report_period": "FY", **mismatch}
    assert "## 四、红利股分析" not in build_markdown_report({"session_info": session}, memory_dir=dividend_md)


def test_graph_updates_replay_without_directory_lookup(dividend_md):
    entries = [{"event_type": "node_output", "node_name": "aggregate",
                "data": {"summary": {"combined_rating": "HOLD"}}}]
    report = build_markdown_report(extract_analysis_results(entries), memory_dir=dividend_md)
    assert "HOLD" in report and "69.42" not in report
    entries.insert(0, {"event_type": "node_output", "node_name": "analysis_dividend",
                       "data": {"dividend_analysis": {"facts": {}, "strengths": ["来自本轮"]}}})
    assert "来自本轮" in build_markdown_report(extract_analysis_results(entries))
