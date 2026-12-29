"""DatabaseConnector.get_all_report_years 集成测试。"""
import os
import tempfile

import pytest

from src.db.db_connector import DatabaseConnector


@pytest.fixture
def tmp_duckdb_connector(monkeypatch):
    """每次创建全新 in-memory DuckDB。"""
    tmp = tempfile.NamedTemporaryFile(suffix=".duckdb", delete=False)
    tmp.close()
    os.unlink(tmp.name)
    monkeypatch.setenv("DUCKDB_DB_PATH", tmp.name)
    conn = DatabaseConnector(database_type="duckdb")
    conn.create_tables()
    yield conn
    conn.close()
    os.unlink(tmp.name)


def test_get_all_report_years_empty(tmp_duckdb_connector):
    assert tmp_duckdb_connector.get_all_report_years() == []


def test_get_all_report_years_distinct_desc(tmp_duckdb_connector):
    conn = tmp_duckdb_connector
    conn.insert_record(
        "financial_reports",
        company_name="A", company_short_name="A",
        stock_code="000001", report_year=2022, report_period="FY",
        source_file="x",
    )
    conn.insert_record(
        "financial_reports",
        company_name="A", company_short_name="A",
        stock_code="000001", report_year=2024, report_period="FY",
        source_file="x",
    )
    conn.insert_record(
        "financial_reports",
        company_name="B", company_short_name="B",
        stock_code="000002", report_year=2023, report_period="FY",
        source_file="x",
    )
    assert conn.get_all_report_years() == [2024, 2023, 2022]


def test_get_db_honors_explicit_backend_and_address(monkeypatch):
    from src.db import db_connector as module

    monkeypatch.delenv("DATABASE", raising=False)
    monkeypatch.setenv("DUCKDB_DB_PATH", ":memory:")
    monkeypatch.setenv("POSTGRES_DB_URL", "postgresql://localhost/unused")
    monkeypatch.setattr(module, "_db_connectors", {})
    monkeypatch.setattr(DatabaseConnector, "_init_postgresql", lambda self, url: None)
    monkeypatch.setattr(DatabaseConnector, "create_tables", lambda self: None)

    duck = module.get_db()
    pg = module.get_db("postgresql")
    other_pg = module.get_db("postgresql", "postgresql://localhost/another")
    assert duck.database_type == "duckdb"
    assert pg.database_type == "postgresql"
    assert other_pg is not pg
    assert module.get_db("DUCKDB") is duck
    assert module.get_db("postgresql") is pg
    duck.close()
    assert module.get_db("postgresql") is pg
    reopened = module.get_db()
    assert reopened is not duck
    reopened.close()
