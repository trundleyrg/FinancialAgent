from threading import Event

import pandas as pd
import pytest

from src.tools import net_guard, stock_daily_price_fetcher


def test_network_timeout_returns_control_to_caller(monkeypatch):
    release = Event()

    def blocked():
        release.wait()

    monkeypatch.setattr(net_guard, "DEFAULT_TIMEOUT", 0.01)
    try:
        with pytest.raises(TimeoutError, match="blocked"):
            net_guard.call_network(blocked)
    finally:
        release.set()


def test_daily_prices_use_fallback_after_primary_timeout(monkeypatch):
    def fetch_primary(**kwargs):
        raise TimeoutError("primary timed out")

    monkeypatch.setattr(stock_daily_price_fetcher.ak, "stock_zh_a_hist", fetch_primary)
    monkeypatch.setattr(
        stock_daily_price_fetcher.ak, "stock_value_em",
        lambda **kwargs: pd.DataFrame([{"数据日期": "2024-06-03", "当日收盘价": 12.0}]),
    )
    rows = stock_daily_price_fetcher.fetch_daily_prices("000001")
    assert len(rows) == 1
    assert rows[0]["close_price"] == 12.0
