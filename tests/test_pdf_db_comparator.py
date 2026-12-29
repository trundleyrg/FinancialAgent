from pathlib import Path

import pandas as pd

from src.tools import pdf_db_comparator


def test_quarterly_comparison_uses_stock_and_period_and_detects_zero(tmp_path, monkeypatch):
    pdf_dir = tmp_path / "pdf"
    pdf_dir.mkdir()
    (pdf_dir / "样本_000001_2024H1.pdf").touch()
    frame = pd.DataFrame([
        {"stock_code": "000002", "report_year": 2024, "report_period": "H1", "total_assets": 7},
        {"stock_code": "000001", "report_year": 2024, "report_period": "FY", "total_assets": 7},
        {"stock_code": "000001", "report_year": 2024, "report_period": "H1", "total_assets": 0},
    ])
    empty = frame.iloc[:0]
    monkeypatch.setattr(pdf_db_comparator, "get_db_data", lambda: (frame, empty, empty))

    def parse(path, year, *, stock_code, report_period):
        assert Path(path).suffix == ".pdf"
        return {
            "stock_code": stock_code, "year": year, "report_period": report_period,
            "total_assets": 7,
        }

    monkeypatch.setattr(pdf_db_comparator, "parse_pdf_for_year", parse)
    output = tmp_path / "comparison.xlsx"
    results = pdf_db_comparator.compare_and_generate_report(pdf_dir, output)
    summary = pd.read_excel(output, sheet_name="数据对比总览")
    assert results["db_value"].tolist() == [0]
    assert results["difference"].tolist() == [7]
    assert summary["报告期"].tolist() == ["H1"]
    assert summary["DB总资产"].tolist() == [0]


def test_get_db_data_reads_statement_records_and_accepts_empty_tables(monkeypatch):
    from src.db import db_connector

    with db_connector.DatabaseConnector("duckdb", ":memory:") as db:
        db.create_tables()
        db.insert_record(
            "consolidated_balance_sheet", company_name="A", stock_code="000001",
            report_year=2024, report_period="FY", total_assets=7,
        )
        monkeypatch.setattr(db_connector, "get_db", lambda: db)
        balance, income, cash = pdf_db_comparator.get_db_data()
        assert balance.iloc[0]["total_assets"] == 7
        assert income.empty and cash.empty
