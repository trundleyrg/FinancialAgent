from pathlib import Path

import pytest

import main
from src.db.db_connector import DatabaseConnector
from src.graph import coordinator_nodes as nodes
from ui.backend.services import pdf_service

PDF = Path("data/600285/羚锐制药_600285_2025Q3.pdf").resolve()


@pytest.mark.skipif(not PDF.exists(), reason="缺少羚锐制药 2025 Q3 PDF")
def test_three_ingestion_paths_match(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    snapshots = []
    for entry in ("cli", "graph", "ui"):
        with DatabaseConnector("duckdb", ":memory:") as db:
            for module in (main, nodes, pdf_service):
                monkeypatch.setattr(module, "get_db", lambda **kw: db)
            if entry == "cli":
                main.parse_pdf_to_db(PDF, export_excel=False)
            elif entry == "graph":
                state = {"pdf_path": str(PDF)}
                for factory in (nodes.create_parse_pdf_node, nodes.create_extract_financial_data_node,
                                nodes.create_save_to_database_node):
                    state.update(factory()(state))
                    assert state["status"] != "error", state
            else:
                result = pdf_service.PDFService().process_pdf(str(PDF), export_excel=False)
                assert result[0] and not result[-1], result[1]
            tables = {}
            for table in ("financial_reports", "consolidated_income_statement", "consolidated_balance_sheet",
                          "consolidated_cash_flow_statement", "quarterly_financial_metrics"):
                rows = db.sql.execute(f"SELECT * FROM {table} ORDER BY id")
                columns = [col[0] for col in rows.description]
                tables[table] = [{k: v for k, v in zip(columns, row) if k not in ("created_at", "updated_at", "id")}
                                 for row in rows.fetchall()]
                assert tables[table]
                assert all(r["report_year"] == 2025 and r["report_period"] == "Q3" for r in tables[table])
            assert {row["scope"] for row in tables["quarterly_financial_metrics"]} == {"CURRENT", "YTD"}
            snapshots.append(tables)
    assert snapshots[0] == snapshots[1] == snapshots[2]
