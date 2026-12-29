#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
检查 data/000423 目录中的 PDF 文件数据与 DuckDB 中保存的数据是否一致
并生成 Excel 报告
"""
import re
from pathlib import Path

import pandas as pd

if __name__ == "__main__" and not __package__:
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.config import PDF_COMPARISON_TOLERANCE_PCT
from src.tools.chapter_extractor import PDFChapterExtractor

# 各报表提取的关键指标：字段名 -> 首列项目名必须**全部包含**的关键词
_STATEMENT_FIELD_KEYWORDS = {
    '合并资产负债表': {
        'monetary_funds': ('货币资金',),
        'total_assets': ('总资产',),
        'total_liabilities': ('总负债',),
        'total_owners_equity': ('所有者权益', '合计'),
        'accounts_receivable': ('应收账款',),
        'inventory': ('存货',),
        'fixed_assets': ('固定资产',),
    },
    '合并利润表': {
        'operating_revenue': ('营业收入',),
        'operating_cost': ('营业成本',),
        'net_profit': ('净利润',),
    },
    '合并现金流量表': {
        'net_cash_from_operations': ('经营活动', '现金流量净额'),
    },
}

# 对比报告中的字段中文名
_FIELD_DISPLAY_NAMES = {
    'monetary_funds': '货币资金',
    'total_assets': '总资产',
    'total_liabilities': '总负债',
    'total_owners_equity': '所有者权益合计',
    'accounts_receivable': '应收账款',
    'inventory': '存货',
    'fixed_assets': '固定资产',
    'operating_revenue': '营业收入',
    'operating_cost': '营业成本',
    'net_profit': '净利润',
    'net_cash_from_operations': '经营活动现金流量净额',
}


def get_db_data(read_only=True):
    """获取 DuckDB 中的财务数据。

    将数据库记录投影为 pandas DataFrame。
    占位行（stock_code 空 / NULL）由调用方按需过滤；这里返回全部行。
    """
    from src.db.repository.base import _ModelToDict
    from src.db.db_connector import get_db

    db = get_db()

    # 这里走的是"所有公司"的扫描而非单公司 ReportKey，因此直接 filter_records
    balance_rows = db.filter_records("consolidated_balance_sheet")
    income_rows = db.filter_records("consolidated_income_statement")
    cash_flow_rows = db.filter_records("consolidated_cash_flow_statement")

    bs_cols = ["monetary_funds", "total_assets", "total_liabilities",
               "total_owners_equity", "accounts_receivable", "inventory",
               "fixed_assets"]
    is_cols = ["operating_revenue", "operating_costs", "operating_profit",
               "net_profit"]
    cf_cols = ["net_cash_from_operations", "net_cash_from_investing",
               "net_cash_from_financing"]

    def _project(rows, cols):
        fields = ["stock_code", "report_year", "report_period", *cols]
        records = [_ModelToDict.convert(row) for row in rows]
        return pd.DataFrame.from_records(
            (record for record in records if record is not None), columns=fields,
        )

    balance_sheet = _project(balance_rows, bs_cols).sort_values("report_year")
    income_stmt = _project(income_rows, is_cols).sort_values("report_year")
    cash_flow = _project(cash_flow_rows, cf_cols).sort_values("report_year")

    return balance_sheet, income_stmt, cash_flow


def _cell_to_float(cell) -> "float | None":
    """单元格转 float：去千分位逗号，'-'/空/非法值返回 None。"""
    try:
        val = str(cell).replace(',', '').strip()
        if val and val != '-':
            return float(val)
    except (TypeError, ValueError):
        pass
    return None


def parse_pdf_for_year(pdf_path, year=None, *, stock_code=None, report_period=None):
    """解析单个 PDF 文件，提取关键财务指标"""
    extractor = None
    try:
        extractor = PDFChapterExtractor(pdf_path)
        if not (stock_code and year and report_period):
            _, _, detected_code, detected_year, detected_period = extractor.get_company_info()
            stock_code = stock_code or detected_code
            year = year or detected_year
            report_period = report_period or detected_period
        tables = extractor.extract_main_tables()

        result = {
            'year': year,
            'stock_code': stock_code,
            'report_period': report_period,
            'has_data': False,
            'tables_found': list(tables.keys()),
            'monetary_funds': None,
            'total_assets': None,
            'total_liabilities': None,
            'total_owners_equity': None,
            'operating_revenue': None,
            'operating_cost': None,
            'net_profit': None,
            'accounts_receivable': None,
            'inventory': None,
            'fixed_assets': None,
            'net_cash_from_operations': None,
        }

        for table_name, field_keywords in _STATEMENT_FIELD_KEYWORDS.items():
            table = tables.get(table_name)
            if table is None or not table.table_data:
                continue
            result['has_data'] = True

            for row in table.table_data:
                if not row or len(row) < 2:
                    continue
                item_name = str(row[0]).strip() if row[0] else ''
                if not item_name:
                    continue
                for field, keywords in field_keywords.items():
                    if not all(kw in item_name for kw in keywords):
                        continue
                    value = _cell_to_float(row[1])
                    if value is not None:
                        # 同名字段后命中的行覆盖前面的（与原逻辑一致）
                        result[field] = value

        return result

    except Exception as e:
        print(f"Error parsing {pdf_path}: {e}")
        return {
            'year': year,
            'stock_code': stock_code,
            'report_period': report_period,
            'has_data': False,
            'error': str(e)
        }
    finally:
        if extractor:
            extractor.close()


def _compare_statement(pdf_result, db_record, table_name, db_frame, year,
                       filename, inconsistencies):
    """对比单张报表的关键字段，差异追加到 inconsistencies。"""
    for db_field, display_name in _FIELD_DISPLAY_NAMES.items():
        if db_field not in db_record.index:
            continue
        pdf_val = pdf_result.get(db_field)
        db_val = db_record.get(db_field)

        if pdf_val is not None and db_val is not None and not pd.isna(db_val):
            diff_pct = abs(pdf_val - db_val) / abs(db_val) * 100 if db_val else None
            differs = pdf_val != 0 if diff_pct is None else diff_pct > PDF_COMPARISON_TOLERANCE_PCT
            if differs:
                inconsistencies.append({
                    'filename': filename,
                    'year': year,
                    'table': table_name,
                    'field': display_name,
                    'pdf_value': pdf_val,
                    'db_value': db_val,
                    'difference': pdf_val - db_val,
                    'diff_percent': f"{diff_pct:.2f}%" if diff_pct is not None else '不适用（DB 值为 0）',
                    'status': '数值不一致'
                })
        elif pdf_val is None and (db_val is None or pd.isna(db_val)):
            pass  # 都是空，一致
        else:
            inconsistencies.append({
                'filename': filename,
                'year': year,
                'table': table_name,
                'field': display_name,
                'pdf_value': pdf_val,
                'db_value': db_val if db_val is not None else '空',
                'difference': None,
                'diff_percent': None,
                'status': '一方为空'
            })


_REPORT_FILENAME = re.compile(r"(?:^|_)(?P<stock>\d{6})_(?P<year>\d{4})(?P<period>FY|Q1|H1|Q3)?$", re.I)


def _match_report(frame, report):
    return frame.loc[
        frame["stock_code"].eq(report.get("stock_code"))
        & frame["report_year"].eq(report.get("year"))
        & frame["report_period"].eq(report.get("report_period"))
    ]


def compare_and_generate_report(pdf_dir, output_path):
    """对比 PDF 和 DB 数据，生成报告"""
    print("开始检查数据一致性...")

    # 获取 DuckDB 数据
    print("读取 DuckDB 数据...")
    balance_sheet_df, income_df, cash_flow_df = get_db_data()

    print(f"  - 合并资产负债表: {len(balance_sheet_df)} 条记录")
    print(f"  - 合并利润表: {len(income_df)} 条记录")
    print(f"  - 合并现金流量表: {len(cash_flow_df)} 条记录")

    # 获取 PDF 文件列表
    pdf_dir = Path(pdf_dir)
    pdf_files = sorted(pdf_dir.glob("*.pdf"))
    print(f"\n找到 {len(pdf_files)} 个 PDF 文件")

    # 解析每个 PDF
    pdf_results = []
    for pdf_file in pdf_files:
        filename = pdf_file.stem
        match = _REPORT_FILENAME.search(filename)
        print(f"解析: {filename}")
        if match:
            result = parse_pdf_for_year(
                str(pdf_file), int(match["year"]),
                stock_code=match["stock"], report_period=(match["period"] or "FY").upper(),
            )
        else:
            result = parse_pdf_for_year(str(pdf_file))
        result['filename'] = filename
        result['pdf_path'] = str(pdf_file)
        pdf_results.append(result)

    # 对比数据
    print("\n开始对比数据...")
    inconsistencies = []

    statement_frames = {
        '合并资产负债表': balance_sheet_df,
        '合并利润表': income_df,
        '合并现金流量表': cash_flow_df,
    }

    for pdf_result in pdf_results:
        year = pdf_result['year']
        filename = pdf_result['filename']

        for table_name, df in statement_frames.items():
            match = _match_report(df, pdf_result)
            if len(match) == 0:
                continue
            _compare_statement(
                pdf_result, match.iloc[0], table_name, df, year,
                filename, inconsistencies,
            )

    # 生成 Excel 报告
    print(f"\n发现 {len(inconsistencies)} 个不一致项")

    report_columns = [
        'filename', 'year', 'table', 'field', 'pdf_value', 'db_value',
        'difference', 'diff_percent', 'status'
    ]
    if inconsistencies:
        df_inconsistencies = pd.DataFrame(inconsistencies)
        df_inconsistencies = df_inconsistencies[report_columns]
    else:
        df_inconsistencies = pd.DataFrame(columns=report_columns)

    # 保存到 Excel
    with pd.ExcelWriter(output_path, engine='openpyxl') as writer:
        df_inconsistencies.to_excel(writer, sheet_name='不一致项', index=False)

        # 同时保存完整对比数据供参考
        summary_data = []
        for pdf_result in pdf_results:
            year = pdf_result['year']
            bs_match = _match_report(balance_sheet_df, pdf_result)
            inc_match = _match_report(income_df, pdf_result)

            summary_data.append({
                '股票代码': pdf_result.get('stock_code'),
                '年份': year,
                '报告期': pdf_result.get('report_period'),
                'PDF文件': pdf_result['filename'],
                'PDF总资产': pdf_result.get('total_assets'),
                'DB总资产': bs_match.iloc[0].get('total_assets') if len(bs_match) > 0 else None,
                'PDF总负债': pdf_result.get('total_liabilities'),
                'DB总负债': bs_match.iloc[0].get('total_liabilities') if len(bs_match) > 0 else None,
                'PDF营业收入': pdf_result.get('operating_revenue'),
                'DB营业收入': inc_match.iloc[0].get('operating_revenue') if len(inc_match) > 0 else None,
                'PDF净利润': pdf_result.get('net_profit'),
                'DB净利润': inc_match.iloc[0].get('net_profit') if len(inc_match) > 0 else None,
            })

        df_summary = pd.DataFrame(summary_data)
        df_summary.to_excel(writer, sheet_name='数据对比总览', index=False)

    print(f"\n报告已保存到: {output_path}")
    return df_inconsistencies


if __name__ == '__main__':
    import argparse

    _parser = argparse.ArgumentParser(
        description="对比 data/{stock}/ 下的 PDF 与 DuckDB 数据是否一致",
    )
    _parser.add_argument(
        "pdf_dir", nargs="?", default=None,
        help="PDF 目录,默认 data/{stock_code}/(需配合 --stock-code)",
    )
    _parser.add_argument(
        "--stock-code", default=None,
        help="股票代码,用于推导默认 PDF 目录(如 600285 → ./data/600285)",
    )
    _parser.add_argument(
        "-o", "--output", default='./data/pdf_db_comparison_report.xlsx',
        help="Excel 报告输出路径",
    )
    _args = _parser.parse_args()

    _pdf_dir = _args.pdf_dir
    if not _pdf_dir:
        if not _args.stock_code:
            _parser.error("请提供 PDF 目录,或用 --stock-code 让脚本推导 data/{stock_code}/")
        _pdf_dir = f'./data/{_args.stock_code}'

    result = compare_and_generate_report(_pdf_dir, _args.output)
    print(f"\n完成! 共发现 {len(result)} 个不一致项")
