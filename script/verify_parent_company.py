"""对比指定股票的 PDF 母公司报表与数据库记录。"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.config import RUN_DATA_DIR
from src.db import ReportKey, StatementRepository
from src.tools.chapter_extractor import PDFChapterExtractor
from src.db.db_connector import get_db
from src.tools.stock_code import normalize_stock_code
from src.db.models import (
    ParentCompanyBalanceSheet,
    ParentCompanyIncomeStatement,
    ParentCompanyCashFlowStatement,
)

REPORT_TABLES = {
    "母公司资产负债表": (ParentCompanyBalanceSheet, "parent_company_balance_sheet"),
    "母公司利润表": (ParentCompanyIncomeStatement, "parent_company_income_statement"),
    "母公司现金流量表": (ParentCompanyCashFlowStatement, "parent_company_cash_flow_statement"),
}

TOLERANCE = 0.02


def _pdf_value(cells):
    raw = str(cells[1]).strip() if len(cells) > 1 else ""
    if not raw or raw in {"-", "—", "--"}:
        return None
    cleaned = raw.replace(",", "").replace("，", "").replace("元", "")
    if "(" in cleaned and ")" in cleaned:
        cleaned = "-" + cleaned.replace("(", "").replace(")", "")
    try:
        return float(cleaned)
    except ValueError:
        return None


# Labels that map to the period-split field for ParentCompanyBalanceSheet,
# distinguishing the period-flow value from the year-end value.
PARENT_PERIOD_SPLIT_LABELS = {
    "本期发生额-应付职工薪酬",
    "本期发生额应付职工薪酬",
}


def _resolve_field(model_class, label: str):
    field_map = {f.help_text: name for name, f in model_class._meta.fields.items()
                 if getattr(f, "help_text", None)}
    if label in PARENT_PERIOD_SPLIT_LABELS:
        return "employee_benefits_payable_current_period"
    if label in field_map:
        return field_map[label]
    return None


def _compare_report(pdf_path: Path, expected_code: str, statements: StatementRepository):
    extractor = PDFChapterExtractor(str(pdf_path))
    try:
        _, _, stock_code, year, period = extractor.get_company_info()
        if stock_code != expected_code or not year or not period:
            return None
        key = ReportKey(stock_code=stock_code, year=year, period=period)
        tables = extractor.extract_main_tables()
    finally:
        extractor.close()

    summary = {}
    differences = []
    for table_label, (model_class, db_table) in REPORT_TABLES.items():
        table_obj = tables.get(table_label)
        if table_obj is None or not table_obj.table_data or len(table_obj.table_data) < 2:
            summary[table_label] = {
                "matched": 0,
                "mismatched": 0,
                "missing_in_db": 0,
                "unmatched_rows": 0,
                "skipped": "table not extracted",
            }
            continue

        db_row = statements.get_statement(key, db_table) or {}
        matched = mismatched = missing = unmatched = 0
        for idx in range(1, len(table_obj.table_data)):
            cells = table_obj.table_data[idx]
            if not cells:
                continue
            label = str(cells[0]).strip()
            field = _resolve_field(model_class, label)
            if not field:
                unmatched += 1
                continue
            pdf_val = _pdf_value(cells)
            db_val = db_row.get(field)
            if pdf_val is None and db_val is None:
                matched += 1
                continue
            if db_val is None:
                missing += 1
                continue
            if pdf_val is None:
                continue
            if abs(pdf_val - float(db_val)) <= TOLERANCE:
                matched += 1
            else:
                mismatched += 1
                differences.append(
                    {
                        "year": year,
                        "period": period,
                        "table": table_label,
                        "field": field,
                        "pdf_value": pdf_val,
                        "db_value": float(db_val),
                    }
                )
        summary[table_label] = {
            "matched": matched,
            "mismatched": mismatched,
            "missing_in_db": missing,
            "unmatched_rows": unmatched,
        }
    return f"{year}{period}", summary, differences


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stock_code")
    parser.add_argument("--pdf-dir", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    code = normalize_stock_code(args.stock_code)
    pdf_dir = args.pdf_dir or RUN_DATA_DIR / code
    if not pdf_dir.is_dir():
        parser.error(f"PDF 目录不存在：{pdf_dir}")
    statements = StatementRepository(get_db())
    report = {"summary": {}, "differences": []}
    for pdf in sorted(pdf_dir.glob("*.pdf")):
        comparison = _compare_report(pdf, code, statements)
        if comparison is None:
            print(f"跳过无法确认报告期或股票不一致的文件：{pdf.name}")
            continue
        period, summary, diffs = comparison
        report["summary"][period] = summary
        report["differences"].extend(diffs)
    output = args.output or pdf_dir / "parent_diff_report.json"
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"报告已写入 {output}")

if __name__ == "__main__":
    main()