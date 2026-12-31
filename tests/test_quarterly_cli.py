"""main.py 的季报子命令与本地文件扫描。"""

from pathlib import Path

import main


def test_list_local_annual_pdfs_excludes_quarterly(tmp_path, monkeypatch):
    """季报文件不能被当成年报本地已有文件。"""
    monkeypatch.chdir(tmp_path)
    d = tmp_path / "data" / "600285"
    d.mkdir(parents=True)
    (d / "羚锐制药_600285_2024.pdf").write_bytes(b"%PDF-1.4")
    (d / "羚锐制药_600285_2025Q1.pdf").write_bytes(b"%PDF-1.4")
    (d / "羚锐制药_600285_2025H1.pdf").write_bytes(b"%PDF-1.4")

    annual = main.list_local_report_pdfs("600285", ("FY",))
    assert [p.name for p in annual] == ["羚锐制药_600285_2024.pdf"]

    periodic = main.list_local_report_pdfs("600285", ("Q1", "H1", "Q3"))
    assert sorted(p.name for p in periodic) == [
        "羚锐制药_600285_2025H1.pdf",
        "羚锐制药_600285_2025Q1.pdf",
    ]


def test_period_suffix_for_non_fy():
    assert main.period_suffix("FY") == ""
    assert main.period_suffix("Q1") == "Q1"
    assert main.period_suffix("H1") == "H1"
    assert main.period_suffix("Q3") == "Q3"


def test_quarterly_pipeline_parses_downloaded_pdfs(tmp_path, monkeypatch):
    """qrun 对每个下载到的 PDF 都调用一次解析。"""
    monkeypatch.chdir(tmp_path)
    d = tmp_path / "data" / "600285"
    d.mkdir(parents=True)
    (d / "羚锐制药_600285_2025Q1.pdf").write_bytes(b"%PDF-1.4")

    called = []
    monkeypatch.setattr(
        main,
        "download_periodic_reports",
        lambda code, years, periods: [d / "羚锐制药_600285_2025Q1.pdf"],
    )
    monkeypatch.setattr(
        main,
        "parse_pdf_to_db",
        lambda p: called.append(p) or {"consolidated_balance_sheet": 1},
    )

    main.quarterly_pipeline("600285", [2025], periods=("Q1",))
    assert len(called) == 1
    assert called[0].name == "羚锐制药_600285_2025Q1.pdf"


def test_quarterly_pipeline_survives_single_parse_failure(tmp_path, monkeypatch):
    """单个 PDF 解析失败不能中断整批。"""
    monkeypatch.chdir(tmp_path)
    d = tmp_path / "data" / "600285"
    d.mkdir(parents=True)
    (d / "a_600285_2025Q1.pdf").write_bytes(b"%PDF-1.4")
    (d / "b_600285_2025Q1.pdf").write_bytes(b"%PDF-1.4")

    ok = []

    def fake_parse(p):
        if p.name.startswith("a_"):
            raise ValueError("boom")
        ok.append(p)
        return {}

    monkeypatch.setattr(
        main,
        "download_periodic_reports",
        lambda code, years, periods: sorted(d.glob("*.pdf")),
    )
    monkeypatch.setattr(main, "parse_pdf_to_db", fake_parse)

    main.quarterly_pipeline("600285", [2025], periods=("Q1",))
    assert len(ok) == 1


def test_quarterly_pipeline_also_saves_kpi(tmp_path, monkeypatch):
    """qrun 三表入库后还要抽 KPI 入库。"""
    monkeypatch.chdir(tmp_path)
    d = tmp_path / "data" / "600285"
    d.mkdir(parents=True)
    pdf = d / "羚锐制药_600285_2025Q1.pdf"
    pdf.write_bytes(b"%PDF-1.4")

    kpi_calls = []
    monkeypatch.setattr(
        main, "download_periodic_reports", lambda code, years, periods: [pdf]
    )
    from unittest.mock import MagicMock
    from src.tools import report_ingestion

    info = {"company_name": "羚锐制药", "company_short_name": "羚锐制药", "stock_code": "600285",
            "report_year": 2025, "report_period": "Q1"}
    table = MagicMock(table_data=[["营业收入", "100"]])
    monkeypatch.setattr(main, "extract_report", lambda p: (info, {"利润表": table}))
    monkeypatch.setattr(main, "get_db", MagicMock())
    monkeypatch.setattr(report_ingestion, "save_tables_to_db", lambda **kw: {})
    monkeypatch.setattr(report_ingestion, "save_periodic_kpi",
                        lambda p, info, db: kpi_calls.append((p.name, info["report_period"])))

    main.quarterly_pipeline("600285", [2025], periods=("Q1",))
    assert kpi_calls == [("羚锐制药_600285_2025Q1.pdf", "Q1")]


def test_save_periodic_kpi_swallows_errors(monkeypatch):
    """KPI 抽取失败不能抛出去 —— 三表才是主数据。"""
    import src.tools.quarterly_metrics_extractor as qme

    def boom(path):
        raise RuntimeError("kpi exploded")

    monkeypatch.setattr(qme, "QuarterlyMetricsExtractor", boom)
    main.save_periodic_kpi(
        Path("x.pdf"),
        {
            "company_name": "a",
            "stock_code": "b",
            "report_year": 2025,
            "report_period": "Q1",
        },
    )
