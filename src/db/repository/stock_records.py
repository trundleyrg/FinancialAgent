"""Repositories for stock-scoped analysis, market data and company records."""
from typing import Any

from src.db.repository.base import BaseRepository, _ModelToDict


class StockRecordsRepository(BaseRepository):
    table_name: str

    def list_for_stock(self, stock_code: str, **filters: Any) -> list[dict[str, Any]]:
        if not stock_code:
            raise ValueError("stock_code is required")
        rows = self.connector.filter_records(
            self.table_name, stock_code=stock_code, **filters,
        )
        return [record for row in rows if (record := _ModelToDict.convert(row)) is not None]


class SkillAnalysisResultRepository(StockRecordsRepository):
    table_name = "skill_analysis_results"


class StockDailyPriceRepository(StockRecordsRepository):
    def latest_close(self, code):
        return self.connector.sql.execute(
            """SELECT close_price, trade_date FROM stock_daily_price
               WHERE stock_code = ? AND close_price IS NOT NULL ORDER BY trade_date DESC LIMIT 1""",
            [code],
        ).fetchone()

    table_name = "stock_daily_price"


class StockMarketSnapshotRepository(StockRecordsRepository):
    def latest_close(self, code):
        return self.connector.sql.execute(
            """SELECT close_price, snapshot_date FROM stock_market_snapshot
               WHERE stock_code = ? AND close_price IS NOT NULL ORDER BY snapshot_date DESC LIMIT 1""",
            [code],
        ).fetchone()

    table_name = "stock_market_snapshot"


class CompanyProfileRepository(StockRecordsRepository):
    table_name = "company_profile"


class CompanyBusinessSegmentRepository(StockRecordsRepository):
    table_name = "company_business_segment"
