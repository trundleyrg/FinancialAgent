import json

import pytest
from langchain_core.runnables import RunnableLambda

from src.graph.result_persister import build_markdown_report
from src.skills.fundamental import fundamental_skill
from src.skills.summary import summary_skill
from src.tools.valuation_scenarios import build_price_targets, verified_targets

SCENARIOS = {
    "base_eps": 1.4, "base_pe": 10, "downside_eps": 0.8, "downside_pe": 10,
    "forecast_period": "2025FY", "source": "测试假设", "as_of": "2024-12-29",
    "assumptions_date": "2024-12-26",
}
QUOTE = {"date": "2024-12-27", "close": 10, "source": "测试行情"}


@pytest.mark.parametrize("quote,changes,reason", [
    ({}, {}, "current_price"),
    ({"close": 10}, {}, "current_price"),
    ({**QUOTE, "date": "2024-12-30"}, {}, "current_price"),
    (QUOTE, {"base_eps": -1}, "base_eps"),
    (QUOTE, {"base_pe": 0}, "base_pe"),
    (QUOTE, {"downside_pe": float("nan")}, "downside_pe"),
    (QUOTE, {"downside_eps": None}, "downside_eps"),
    (QUOTE, {"base_eps": 1}, "悲观情景价"),
    (QUOTE, {"downside_eps": 1.5}, "悲观情景价"),
    (QUOTE, {"as_of": "无效"}, "as_of"),
    (QUOTE, {"assumptions_date": "2024-12-30"}, "assumptions_date"),
    (QUOTE, {"assumptions_date": None}, "assumptions_date"),
    (QUOTE, {"forecast_period": ""}, "forecast_period"),
    (QUOTE, {"downside_forecast_period": "2026FY"}, "同一预测期"),
])
def test_unavailable_valuation(quote, changes, reason):
    data = build_price_targets(quote, {**SCENARIOS, **changes})
    for prices in (data, verified_targets(data)):
        assert prices["risk_reward_ratio"] is None
        assert reason in prices["risk_reward_unavailable_reason"]
        if reason == "assumptions_date":
            assert all(value is None for value in prices["assumptions"].values())
        json.dumps(prices, allow_nan=False)


def test_historical_valuation_recomputed_in_summary_and_markdown(monkeypatch):
    def snapshots(code, end_date):
        assert code == "test" and end_date == "2024-12-29"
        return [
            {"snapshot_date": "2024-12-30", "close_price": 99, "source": "未来行情"},
            {"snapshot_date": "2024-12-27", "close_price": 10, "source": "测试行情"},
            {"snapshot_date": "2024-12-26", "close_price": 11},
        ]

    monkeypatch.setattr(fundamental_skill, "load_valuation_history", snapshots)
    monkeypatch.setattr(fundamental_skill, "get_stock_market_data", lambda _: pytest.fail("误取即时行情"))
    monkeypatch.setattr(fundamental_skill, "get_all_financial_data", lambda **kwargs: {})
    for skill in (fundamental_skill, summary_skill):
        monkeypatch.setattr(skill, "save_skill_result", lambda *args, **kwargs: None)
    state = {"company_name": "样本", "stock_code": "test", "report_year": 2023,
             "report_period": "FY", "valuation_scenarios": SCENARIOS}
    llm = RunnableLambda(lambda _: '{"price_targets": {"target": 777}, "risk_reward_ratio": 999}')
    state.update(fundamental_skill.run(state, llm))
    prices = state["fundamental_analysis"]["price_targets"]
    assert prices["current_date"] == "2024-12-27"
    assert prices["current"] == 10 and prices["risk_reward_ratio"] == 2
    prices.update(target=888, risk_reward_ratio=777)
    state.update(summary_skill.run(state, llm))
    assert state["summary"]["risk_reward_ratio"] == 2
    assert state["summary"]["price_targets"]["target"] == 14
    report = build_markdown_report(state)
    for item in ("测试行情", "测试假设", "2025FY", "2024-12-27", "基准 | 1.4", "悲观 | 0.8", "= 2.0"):
        assert item in report
    assert "888" not in report


def test_daily_fallback_uses_trade_date(monkeypatch):
    monkeypatch.setattr(fundamental_skill, "get_stock_market_data", lambda _: {
        "pe_pb_history": [{"source": "db:stock_daily_price", "date": "2024-12-29", "close": 10}],
    })
    monkeypatch.setattr(fundamental_skill, "load_daily_prices", lambda _: [
        {"trade_date": "2024-12-27", "close_price": 10},
    ])
    assert fundamental_skill._valuation_quote("test", {})["date"] == "2024-12-27"


def test_summary_rejects_unverifiable_price_pair():
    prices = verified_targets({"current": 10, "target": 14, "downside_price": 8})
    assert prices["target"] is None
    assert prices["risk_reward_ratio"] is None
