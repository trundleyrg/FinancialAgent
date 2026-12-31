"""CLI、图节点和 UI 共用的 PDF 报表提取与入库。"""
import logging
from pathlib import Path

from src.db.db_connector import get_db, save_quarterly_metrics, save_tables_to_db
from src.tools.chapter_extractor import PDFChapterExtractor

logger = logging.getLogger("ReportIngestion")


def extract_report(pdf_path, *, chapters=False):
    extractor = PDFChapterExtractor(str(pdf_path))
    try:
        name, short, code, year, period = extractor.get_company_info()
        info = {"company_name": name, "company_short_name": short or name, "stock_code": code,
                "report_year": year, "report_period": period or "FY"}
        if chapters:
            info["raw_markdown"] = str(extractor.extract_all_chapters())
        tables = {name: table for name, table in extractor.extract_main_tables().items()
                  if getattr(table, "table_data", None)}
        if not tables:
            raise ValueError(f"未在 {Path(pdf_path).name} 中找到主要财务报表")
        return info, tables
    finally:
        extractor.close()


def save_periodic_kpi(pdf_path, parsed, db=None):
    """KPI 作为补充数据，失败时保留已入库的主表。"""
    try:
        from src.tools.quarterly_metrics_extractor import QuarterlyMetricsExtractor

        extractor = QuarterlyMetricsExtractor(str(pdf_path))
        try:
            data = extractor.extract()
        finally:
            extractor.close()
        if data:
            return save_quarterly_metrics(
                metrics_by_scope=data, company_name=parsed["company_name"], stock_code=parsed["stock_code"],
                report_year=parsed["report_year"], report_period=parsed["report_period"],
                db_connector=db or get_db(),
            )
    except Exception as exc:
        logger.warning("KPI 抽取或入库失败 %s，%s", pdf_path, exc)
    return {}


def persist_report(pdf_path, info, tables, db):
    if not tables:
        raise ValueError("没有可入库的报表")
    code = info.get("stock_code") or ""
    period = info.get("report_period") or "FY"
    db.create_tables()
    saved = save_tables_to_db(
        main_tables=tables, company_name=info["company_name"], pdf_path=str(pdf_path),
        company_short_name=info.get("company_short_name") or info["company_name"],
        company_code=code, report_year=info["report_year"], report_period=period,
        stock_code=code, db_connector=db,
    )
    if period in ("Q1", "H1", "Q3"):
        save_periodic_kpi(pdf_path, info, db)
    return saved
