"""财报 Excel 导出。"""
from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any, Dict, List, Optional

import pandas as pd

from src.db.table_parser import TABLE_TYPE_NAMES
from src.utils.logger import db_logger

if TYPE_CHECKING:
    from src.db.db_connector import DatabaseConnector

from src.db.models import (
    ConsolidatedBalanceSheet,
    ConsolidatedCashFlowStatement,
    ConsolidatedIncomeStatement,
    ParentCompanyBalanceSheet,
    ParentCompanyCashFlowStatement,
    ParentCompanyIncomeStatement,
    ReportPeriod,
    ShareStructure,
)


def export_table_to_excel(table_data: List[List[Any]], table_name: str,
                          metadata: Optional[Dict[str, Any]] = None,
                          output_dir: str = "./data/output/excel") -> Optional[str]:
    """
    将表格数据导出为 Excel 文件
    :param table_data: 表格数据（二维列表）
    :param table_name: 表格名称（用于文件名）
    :param metadata: 表格元数据字典
    :param output_dir: 输出目录
    :return: 导出的文件路径，如果失败返回 None
    """
    try:
        os.makedirs(output_dir, exist_ok=True)

        if not table_data:
            db_logger.warning(f"表格 {table_name} 数据为空，跳过导出")
            return None

        # 清理文件名
        safe_table_name = table_name.replace("/", "_").replace("\\", "_").replace(":", "_")
        excel_file = os.path.join(output_dir, f"{safe_table_name}.xlsx")

        # 创建 DataFrame
        df = pd.DataFrame(table_data)

        # 导出到 Excel
        with pd.ExcelWriter(excel_file, engine='openpyxl') as writer:
            df.to_excel(writer, sheet_name=table_name[:31], index=False)

            # 添加元数据 sheet
            if metadata:
                meta_df = pd.DataFrame([metadata])
                meta_df.to_excel(writer, sheet_name='元数据', index=False)

        db_logger.info(f"表格 {table_name} 已导出到 {excel_file}")
        return excel_file

    except Exception as e:
        db_logger.error(f"导出表格 {table_name} 到 Excel 失败: {e}")
        return None

def export_tables_to_excel(company_name: str, report_year: int, report_period: str = None,
                          stock_code: str = "", output_dir: str = "./data/output/excel",
                          db_connector: DatabaseConnector = None) -> List[str]:
    """
    将数据库中的财务报表数据导出为 Excel 文件

    :param company_name: 公司名称
    :param report_year: 报告年份
    :param report_period: 报告期间 (Q1, H1, Q3, FY)，为 None 则导出所有期间
    :param stock_code: 股票代码（可选）
    :param output_dir: 输出目录
    :param db_connector: 数据库连接器实例（可选，默认使用全局单例）
    :return: 导出的 Excel 文件路径列表
    """
    from src.db.db_connector import get_db

    db = db_connector or get_db()
    exported_files = []

    # 标准化报告期间
    period_value = report_period
    if isinstance(report_period, ReportPeriod):
        period_value = report_period.value

    # 确保输出目录存在
    os.makedirs(output_dir, exist_ok=True)

    # 定义要导出的报表类型
    report_types = [
        ('consolidated_balance_sheet', ConsolidatedBalanceSheet),
        ('parent_company_balance_sheet', ParentCompanyBalanceSheet),
        ('consolidated_income_statement', ConsolidatedIncomeStatement),
        ('parent_company_income_statement', ParentCompanyIncomeStatement),
        ('consolidated_cash_flow_statement', ConsolidatedCashFlowStatement),
        ('parent_company_cash_flow_statement', ParentCompanyCashFlowStatement),
        ('share_structure', ShareStructure),
    ]

    for table_type, model_class in report_types:
        try:
            # 构建查询条件
            filters = {
                'company_name': company_name,
                'report_year': report_year,
            }
            if period_value:
                filters['report_period'] = period_value
            if stock_code:
                filters['stock_code'] = stock_code

            # 查询记录
            records = db.filter_records(table_type, **filters)

            if not records:
                db_logger.debug(f"未找到 {table_type} 的记录")
                continue

            # 获取记录数据（拷贝 dict，避免原地修改 Peewee 实例内部状态）
            record = records[0]
            if hasattr(record, '__data__') and isinstance(record.__data__, dict):
                record_data = dict(record.__data__)
            elif hasattr(record, '_data') and isinstance(record._data, dict):
                record_data = dict(record._data)
            elif hasattr(record, '__dict__'):
                record_data = dict(record.__dict__)
            else:
                record_data = dict(record) if isinstance(record, dict) else {}

            # 移除内部字段
            for key in ['id', '_database', '_dirty']:
                record_data.pop(key, None)

            # 构建表格数据
            table_data = []
            headers = ['项目', '金额']
            table_data.append(headers)

            # 获取字段和帮助文本的映射
            fields = model_class._meta.fields
            for field_name, field in fields.items():
                if field_name in ['id', 'company_name', 'stock_code', 'report_year', 'report_period']:
                    continue

                help_text = field.help_text if hasattr(field, 'help_text') and field.help_text else field_name
                value = record_data.get(field_name)

                if value is not None:
                    table_data.append([help_text, value])

            # 准备元数据
            metadata = {
                '表名': TABLE_TYPE_NAMES.get(table_type, table_type),
                '公司名称': company_name,
                '股票代码': stock_code,
                '报告年份': report_year,
                '报告期间': period_value or '全部',
            }

            # 导出到 Excel
            excel_file = db.export_table_to_excel(
                table_data=table_data,
                table_name=f"{company_name}_{report_year}_{table_type}",
                metadata=metadata,
                output_dir=output_dir
            )

            if excel_file:
                exported_files.append(excel_file)
                db_logger.info(f"导出 {table_type} 到 {excel_file}")

        except Exception as e:
            db_logger.error(f"导出 {table_type} 失败: {e}")
            continue

    db_logger.info(f"成功导出 {len(exported_files)} 个 Excel 文件")
    return exported_files
