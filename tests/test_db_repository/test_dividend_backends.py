"""仅在显式指定临时 PostgreSQL 时运行同一组查询。"""
import os

import pytest

from src.db.db_connector import DatabaseConnector, export_tables_to_excel
from src.db.repository import (
    CapitalChangeEventRepository,
    ShareStructureRepository,
    StatementRepository,
    StockDailyPriceRepository,
    StockMarketSnapshotRepository,
)


@pytest.mark.parametrize("backend", ["duckdb", "postgresql"])
def test_distribution_queries(backend, tmp_path):
    url = ":memory:" if backend == "duckdb" else os.getenv("FA_TEST_TEMP_POSTGRES")
    if not url:
        pytest.skip("未指定临时 PostgreSQL")
    with DatabaseConnector(backend, url) as db:
        db.create_tables()
        key = {"company_name": "样本", "stock_code": "000001", "report_year": 2024, "report_period": "FY"}
        db.insert_record("share_structure", **key, total_shares=1000)
        for day, kind, amount in (("2024-10-01", "q3", 6), ("2025-05-01", "annual", 5)):
            db.insert_record("capital_change_events", **key, event_type="cash_dividend",
                             dividend_kind=kind, event_date=day, cash_per_10_shares=amount, source="test")
        db.insert_record("stock_daily_price", stock_code="000001", trade_date="2025-05-01",
                         close_price=10, source="test")
        db.insert_record("stock_market_snapshot", stock_code="000001", snapshot_date="2025-04-01",
                         close_price=9, source="test")
        db.insert_record("quarterly_financial_metrics", **{**key, "report_period": "Q3"},
                         scope="CURRENT", operating_revenue=50)
        repo = CapitalChangeEventRepository(db)
        assert repo.has_cash_dividend("000001", 2024)
        assert len(repo.distributions("000001", 2024, 2024)["2024"]) == 2
        assert repo.preferred_cash_per_ten("000001", 2024) == 5
        assert ShareStructureRepository(db).annual_totals("000001") == {2024: 1000}
        assert StockDailyPriceRepository(db).latest_close("000001")[0] == 10
        assert StockMarketSnapshotRepository(db).latest_close("000001")[0] == 9
        assert StatementRepository(db).quarterly_revenue("000001") == [(2024, "Q3", 50)]
        assert export_tables_to_excel("样本", 2024, "FY", "000001", str(tmp_path), db)
