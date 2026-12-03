"""
extract_financial_statements.py
从年报 PDF 中提取合并资产负债表 / 合并利润表 / 合并现金流量表，写入 Excel。

设计要点：
- 表格提取委托 PDFChapterExtractor.extract_main_tables()（共享页级引擎 +
  跨页合并防吞表判定，经 62 项真实 PDF 回归验证）
- 本脚本只保留 Excel 渲染与批量遍历，不再自写章节定位/合并逻辑
  （旧自写逻辑在 600285 2020-2022 上提取为空、2024 上吞了母公司报表）
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Dict, List, Tuple

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

# 支持直接 `python script/extract_financial_statements.py` 运行
_project_root = str(Path(__file__).resolve().parent.parent)
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

from src.tools.chapter_extractor import PDFChapterExtractor

# 只导出合并报表的 3 张
TARGET_STATEMENTS: List[str] = [
    "合并资产负债表",
    "合并利润表",
    "合并现金流量表",
]


def clean_rows(rows: List[List[str]]) -> List[List[str]]:
    """清洗表格行：去除完全空行、规范化单元格。"""
    cleaned: List[List[str]] = []
    for row in rows:
        if not row:
            continue
        # 转字符串并 strip
        normalized = [
            ("" if cell is None else str(cell).replace("\n", " ").strip())
            for cell in row
        ]
        # 跳过全空行
        if all(c == "" for c in normalized):
            continue
        cleaned.append(normalized)
    return cleaned


def write_excel(
    output_path: str,
    statement_data: Dict[str, List[List[str]]],
) -> None:
    """将三张报表写入 Excel，每个报表一个 sheet。"""
    wb = Workbook()
    # 删除默认 sheet
    default_ws = wb.active
    wb.remove(default_ws)

    header_font = Font(bold=True, size=11)
    header_fill = PatternFill("solid", fgColor="DDEBF7")
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    left = Alignment(horizontal="left", vertical="center", wrap_text=True)

    for title in TARGET_STATEMENTS:
        rows = statement_data.get(title, [])
        ws = wb.create_sheet(title=title)
        for r_idx, row in enumerate(rows, start=1):
            for c_idx, value in enumerate(row, start=1):
                cell = ws.cell(row=r_idx, column=c_idx, value=value)
                if r_idx == 1:
                    cell.font = header_font
                    cell.fill = header_fill
                    cell.alignment = center
                else:
                    # 数字列右对齐，文本列左对齐
                    if re.match(r"^[-+]?[\d,]+\.?\d*$", str(value).strip()):
                        cell.alignment = Alignment(horizontal="right", vertical="center")
                    else:
                        cell.alignment = left

        # 设置列宽
        col_count = max((len(r) for r in rows), default=3)
        ws.column_dimensions["A"].width = 38
        for c in range(2, col_count + 1):
            ws.column_dimensions[get_column_letter(c)].width = 22
        ws.freeze_panes = "B2"

    wb.save(output_path)


def process_pdf(pdf_path: str, output_dir: str) -> str:
    """处理单个 PDF，返回生成的 Excel 路径。"""
    pdf_path = os.path.abspath(pdf_path)
    pdf_name = Path(pdf_path).stem  # 例如 东阿阿胶_000423_2024
    output_path = os.path.join(output_dir, f"{pdf_name}.xlsx")

    print(f"\n=== 处理 {pdf_name} ===")
    extractor = PDFChapterExtractor(pdf_path)
    try:
        main_tables = extractor.extract_main_tables()
    finally:
        extractor.close()

    statement_data: Dict[str, List[List[str]]] = {}
    for title in TARGET_STATEMENTS:
        obj = main_tables.get(title)
        if obj and obj.table_data:
            cleaned = clean_rows(obj.table_data)
            statement_data[title] = cleaned
            print(f"  ✔ {title}: {len(cleaned)} 行 (pages "
                  f"{obj.page_start_num + 1}-{obj.page_end_num + 1})")
        else:
            statement_data[title] = []
            print(f"  ✘ {title} 提取失败: 未找到报表")

    write_excel(output_path, statement_data)
    print(f"已生成: {output_path}")
    return output_path


def main():
    if len(sys.argv) < 2:
        print("用法: python extract_financial_statements.py <pdf_or_dir> [output_dir]")
        sys.exit(1)

    input_path = sys.argv[1]
    output_dir = sys.argv[2] if len(sys.argv) > 2 else "data/000423_label"
    os.makedirs(output_dir, exist_ok=True)

    pdfs: List[str] = []
    if os.path.isdir(input_path):
        pdfs = sorted(
            os.path.join(input_path, f)
            for f in os.listdir(input_path)
            if f.lower().endswith(".pdf")
        )
    else:
        pdfs = [input_path]

    results: List[str] = []
    for pdf in pdfs:
        try:
            results.append(process_pdf(pdf, output_dir))
        except Exception as e:
            print(f"处理 {pdf} 时出错: {e}")

    print(f"\n共处理 {len(results)} 个文件，输出目录: {output_dir}")


if __name__ == "__main__":
    main()
