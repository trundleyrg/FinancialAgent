"""Skill 结果通用写表工具测试。"""
from __future__ import annotations

import json

import pytest
from langchain_core.runnables import RunnableLambda

from src.db.db_connector import get_db
from src.skills.dividend.dividend_skill import run as dividend_run
from src.tools.skill_result_writer import (
    _extract_rating,
    _extract_summary,
    _safe_json_dumps,
    save_skill_result,
    save_skill_result_from_delta,
)


@pytest.fixture(autouse=True)
def _clean_rows():
    """每个用例前清掉 000423 dividend 测试行。"""
    conn = get_db()._duckdb_conn
    conn.execute(
        "DELETE FROM skill_analysis_results WHERE stock_code='000423' AND skill_name IN ('dividend','cyclical','fundamental','summary')",
    )
    yield
    conn.execute(
        "DELETE FROM skill_analysis_results WHERE stock_code='000423' AND skill_name IN ('dividend','cyclical','fundamental','summary')",
    )


# ----- helpers -----

def test_extract_rating_finds_investment_rating():
    assert _extract_rating({"investment_rating": "BUY"}) == "BUY"
    assert _extract_rating({"cyclical_rating": "SELL"}) == "SELL"
    assert _extract_rating({"rating": "hold"}) == "hold"
    assert _extract_rating({}) is None
    assert _extract_rating(None) is None
    assert _extract_rating({"investment_rating": ""}) is None  # 空字符串不算


def test_extract_summary_finds_reasoning():
    assert _extract_summary({"reasoning": "abc"}) == "abc"
    assert _extract_summary({"summary": "xyz"}) == "xyz"
    assert _extract_summary({}) is None


def test_safe_json_dumps_handles_datetime():
    from datetime import datetime
    payload = {"created": datetime(2026, 9, 21, 12, 0, 0), "amount": 1.5}
    out = _safe_json_dumps(payload)
    d = json.loads(out)
    assert d["created"] == "2026-09-21T12:00:00"
    assert d["amount"] == 1.5


# ----- save_skill_result -----

def test_save_skill_result_writes_one_row():
    state = {"company_name": "东阿阿胶", "stock_code": "000423", "report_year": 2024, "report_period": "FY"}
    result = {"investment_rating": "BUY", "reasoning": "rationale text", "extra_field": 42}

    assert save_skill_result("dividend", state, result) is True

    conn = get_db()._duckdb_conn
    rows = conn.execute(
        """SELECT skill_name, stock_code, report_year, report_period,
                  investment_rating, summary, payload_json
           FROM skill_analysis_results
           WHERE stock_code='000423' AND skill_name='dividend'""",
    ).fetchall()
    assert len(rows) == 1
    row = rows[0]
    assert row[0] == "dividend"
    assert row[1] == "000423"
    assert row[2] == 2024
    assert row[3] == "FY"
    assert row[4] == "BUY"
    assert row[5] == "rationale text"
    payload = json.loads(row[6])
    assert payload["extra_field"] == 42


def test_save_skill_result_skips_empty_or_non_dict():
    state = {"stock_code": "000423"}
    assert save_skill_result("dividend", state, None) is False
    assert save_skill_result("dividend", state, {}) is False
    assert save_skill_result("dividend", state, "not a dict") is False


def test_save_skill_result_does_not_raise_on_db_error(monkeypatch):
    """DB 异常时仅日志，不抛。"""
    def boom(*args, **kwargs):
        raise RuntimeError("simulated DB error")
    monkeypatch.setattr("src.tools.skill_result_writer.get_db", boom)
    # 仍应返回 False 而不抛
    assert save_skill_result(
        "dividend", {"stock_code": "000423"}, {"investment_rating": "BUY"},
    ) is False


def test_save_skill_result_handles_null_state_fields():
    """state 中 stock_code/year/period 缺失时仍能写入（列为 NULL）。"""
    state = {"company_name": "X"}  # 缺 stock_code/year
    ok = save_skill_result("cyclical", state, {"rating": "HOLD"})
    assert ok is True


def test_save_skill_result_writes_input_context():
    """input_context dict 应被序列化为 JSON 存到 input_context 列。"""
    state = {"stock_code": "000423", "report_year": 2024, "report_period": "FY"}
    ctx = {
        "financial_data": {"income_statement": {"net_profit": 1_000_000}},
        "analysis_metrics": {"dividend_info": {"payout_ratio": 60.0}},
    }
    ok = save_skill_result("dividend", state, {"investment_rating": "BUY"}, input_context=ctx)
    assert ok is True

    conn = get_db()._duckdb_conn
    row = conn.execute(
        "SELECT input_context FROM skill_analysis_results WHERE stock_code='000423' AND skill_name='dividend' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert row is not None
    parsed = json.loads(row[0])
    assert parsed["financial_data"]["income_statement"]["net_profit"] == 1_000_000
    assert parsed["analysis_metrics"]["dividend_info"]["payout_ratio"] == 60.0


def test_save_skill_result_input_context_optional():
    """不传 input_context 时列为 NULL（向后兼容）。"""
    state = {"stock_code": "000423"}
    save_skill_result("dividend", state, {"investment_rating": "HOLD"})
    conn = get_db()._duckdb_conn
    row = conn.execute(
        "SELECT input_context FROM skill_analysis_results WHERE stock_code='000423' AND skill_name='dividend' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert row[0] is None


def test_save_skill_result_input_context_json_queryable():
    """DuckDB json_extract_string 可直接 SQL 溯源 input_context。"""
    state = {"stock_code": "000423", "report_year": 2024}
    save_skill_result(
        "dividend", state, {"investment_rating": "BUY"},
        input_context={"dividend_info": {"payout_ratio": 75.5, "fcf_coverage": 1.2}},
    )
    conn = get_db()._duckdb_conn
    payout = conn.execute(
        """
        SELECT json_extract_string(input_context, '$.dividend_info.payout_ratio')
        FROM skill_analysis_results
        WHERE stock_code='000423' AND skill_name='dividend'
        ORDER BY id DESC LIMIT 1
        """
    ).fetchone()[0]
    assert float(payout) == 75.5


# ----- save_skill_result_from_delta -----

def test_save_skill_result_from_delta_dividend_pattern():
    delta = {"dividend_analysis": {"investment_rating": "HOLD", "reasoning": "..."}}
    ok = save_skill_result_from_delta("dividend", {"stock_code": "000423", "report_year": 2024}, delta)
    assert ok is True
    assert get_db()._duckdb_conn.execute(
        "SELECT COUNT(*) FROM skill_analysis_results WHERE stock_code='000423' AND skill_name='dividend'",
    ).fetchone()[0] == 1


def test_save_skill_result_from_delta_skips_error_msg():
    delta = {"dividend_analysis": None, "error_msg": "数据缺失"}
    assert save_skill_result_from_delta("dividend", {"stock_code": "000423"}, delta) is False
    assert get_db()._duckdb_conn.execute(
        "SELECT COUNT(*) FROM skill_analysis_results WHERE stock_code='000423'",
    ).fetchone()[0] == 0


# ----- skill 集成 -----

def test_full_dividend_skill_writes_to_db():
    """完整 dividend skill 跑通后，DB 必须有 1 行 dividend skill 结果。

    注意:dividend skill 自 2026-12 重构起**不做个股评分**,
    产出只有「优势 / 劣势 / 关注点 + 事实指标」。即使 LLM stub 返回了
    ``investment_rating`` / ``financial_health_score``,
    也会被 ``_normalize_llm_result`` 剥离,DB 里 investment_rating 为 NULL。
    评级由 summary skill 统一给。
    """
    stub = RunnableLambda(
        lambda *a, **k: json.dumps(
            {
                "dividend_yield": 3.5, "payout_ratio": 60.0,
                "dividend_stability_years": 10, "cash_flow_coverage": 1.5,
                "profitability": {"gross_margin": 60, "net_margin": 18, "roe": 12},
                "solvency": {"debt_to_asset": 35},
                "valuation": {"pe_ratio": 25, "pb_ratio": 2.5},
                "strengths": ["分红连续"], "weaknesses": ["增速放缓"],
                "watch_items": ["关注现金流"],
                "summary": "测试持久化",
                # 下面两个字段模拟「LLM 不听话又给了评分」的情况:
                "investment_rating": "BUY", "financial_health_score": 75,
            },
            ensure_ascii=False,
        ),
    )
    state = {
        "company_name": "东阿阿胶股份有限公司",
        "stock_code": "000423", "report_year": 2024, "report_period": "FY",
    }
    delta = dividend_run(state, stub)
    analysis = delta["dividend_analysis"]
    # 评分字段必须被剥离(dividend skill 不做个股评分)
    assert "investment_rating" not in analysis, (
        "dividend skill 不应产出 investment_rating"
    )
    assert "financial_health_score" not in analysis, (
        "dividend skill 不应产出 financial_health_score"
    )
    # 优势/劣势/关注点在
    assert analysis["strengths"] == ["分红连续"]
    assert analysis["weaknesses"] == ["增速放缓"]
    assert analysis["watch_items"] == ["关注现金流"]

    conn = get_db()._duckdb_conn
    row = conn.execute(
        """SELECT skill_name, stock_code, report_year, investment_rating, summary
           FROM skill_analysis_results
           WHERE stock_code='000423' AND skill_name='dividend'
           ORDER BY id DESC LIMIT 1""",
    ).fetchone()
    assert row is not None
    assert row[0] == "dividend"
    assert row[3] is None, "dividend 的 investment_rating 应为 NULL(评级由 summary 给)"
    assert row[4] == "测试持久化"


# ----- SQL 查询样例（用户问题）-----

def test_sql_query_example():
    """演示用户要的那种 SQL 查询：按 stock_code 拉所有 skill 评级。"""
    save_skill_result(
        "dividend", {"stock_code": "000423", "report_year": 2024, "report_period": "FY"},
        {"investment_rating": "BUY", "reasoning": "rate1"},
    )
    save_skill_result(
        "cyclical", {"stock_code": "000423", "report_year": 2024, "report_period": "FY"},
        {"investment_rating": "HOLD", "reasoning": "rate2"},
    )

    rows = get_db()._duckdb_conn.execute(
        """
        SELECT skill_name, report_year, investment_rating
        FROM skill_analysis_results
        WHERE stock_code = '000423'
        ORDER BY skill_name, report_year DESC
        """,
    ).fetchall()
    by_skill = {r[0]: r for r in rows}
    assert by_skill["dividend"][2] == "BUY"
    assert by_skill["cyclical"][2] == "HOLD"
