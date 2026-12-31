"""中间指标缓存与分红计算的端到端契约。"""
import os
from datetime import date
from unittest.mock import Mock

import pytest

from src.db.db_connector import DatabaseConnector
from src.db.repository import CalculationCacheRepository, ReportKey
from src.skills.dividend import dividend_skill, dividend_sustainability as sustainability


@pytest.mark.parametrize("backend", ["duckdb", "postgresql"])
def test_cache_persistence_and_invalidation(backend, tmp_path):
    url = str(tmp_path / "cache.duckdb") if backend == "duckdb" else os.getenv("FA_TEST_TEMP_POSTGRES")
    if not url:
        pytest.skip("未指定临时 PostgreSQL")
    key = ReportKey(stock_code="999991", year=2025, period="FY")
    compute = Mock(return_value={"amount": 1})
    with DatabaseConnector(backend, url) as db:
        db.create_tables()
        repo = CalculationCacheRepository(db)
        repo.get_or_compute(key, 7, "sample", 1, compute, {"a": 1, "b": date(2025, 1, 1)})
        assert len(db.filter_records("calculation_cache", stock_code="999991")) == 1
    with DatabaseConnector(backend, url) as db:
        db.create_tables()
        repo = CalculationCacheRepository(db)
        data = {"b": date(2025, 1, 1), "a": 1}
        compute.return_value = {"amount": 2}
        assert repo.get_or_compute(key, 7, "sample", 1, compute, data) == {"amount": 1}
        assert compute.call_count == 1
        assert repo.get_or_compute(key, 7, "sample", 2, compute, data) == {"amount": 2}
        repo.get_or_compute(key, 7, "sample", 2, compute, data, settings=[3, 5])
        assert compute.call_count == 3
        assert len(db.filter_records("calculation_cache", stock_code="999991")) == 1
        for other, window in [(key, 3), (key.with_year(2024), 7),
                              (ReportKey(stock_code="999991", year=2025, period="Q3"), 7),
                              (ReportKey(stock_code="999992", year=2025, period="FY"), 7)]:
            repo.get_or_compute(other, window, "sample", 2, compute, data, settings=[3, 5])
        assert compute.call_count == 7


def test_dividend_reuses_only_unchanged_components(monkeypatch):
    with DatabaseConnector("duckdb", ":memory:") as db:
        db.create_tables()
        monkeypatch.setattr(dividend_skill, "get_db", lambda: db)
        cache = dividend_skill._calculation_cache("000001", 2025, "FY", 7)
        summary = {str(y): {"basic_eps": 2, "net_profit": 200, "net_cash_from_operations": 300,
                            "cash_for_fixed_assets": 20} for y in range(2020, 2026)}
        events = {y: [{"event_type": "cash_dividend", "cash_per_10_shares": 10}] for y in summary}
        shares = {y: 100 for y in summary}

        def run(price=10):
            return sustainability.compute_sustainability(summary, events, shares, current_price=price,
                                                         calculate=cache)

        expected = sustainability.compute_sustainability(summary, events, shares, current_price=10)
        spies = []
        for fn in ("compute_dividend_sustainability", "_growth_history", "compute_operating_stability"):
            spy = Mock(wraps=getattr(sustainability, fn))
            spies.append(spy)
            monkeypatch.setattr(sustainability, fn, spy)
        assert run() == run() == expected
        assert [spy.call_count for spy in spies] == [1, 1, 1]
        run(11)
        assert [spy.call_count for spy in spies] == [2, 1, 1]
        events["2025"][0]["cash_per_10_shares"] = 12
        assert run(11)["dividend_sustainability"]["growth"]["last"]["dps"] == 1.2
        shares["2025"] = 200
        assert run(11)["dividend_sustainability"]["growth"]["last"]["fcfps"] == 1.4
        assert [spy.call_count for spy in spies] == [4, 3, 1]
        summary["2025"]["net_profit"] = 250
        run(11)
        assert [spy.call_count for spy in spies] == [5, 4, 2]
        assert len(db.filter_records("calculation_cache", stock_code="000001")) == 3


def test_cache_failure_does_not_hide_computation_errors():
    with DatabaseConnector("duckdb", ":memory:") as db:
        repo = CalculationCacheRepository(db)
        key = ReportKey(stock_code="000001", year=2025, period="FY")
        compute = Mock(return_value={"value": 1})
        assert repo.get_or_compute(key, 7, "sample", 1, compute) == {"value": 1}
        db.create_tables()
        repo.get_or_compute(key, 7, "sample", 1, compute)
        db.sql.execute("UPDATE calculation_cache SET payload_json = 'broken'")
        assert repo.get_or_compute(key, 7, "sample", 1, compute) == {"value": 1}
        assert compute.call_count == 3
        compute.side_effect = ValueError("计算失败")
        with pytest.raises(ValueError, match="计算失败"):
            repo.get_or_compute(key, 7, "sample", 2, compute)
        assert repo.get_or_compute(key, 7, "sample", 1, compute) == {"value": 1}
