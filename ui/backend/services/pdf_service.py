"""
PDF处理服务
"""
import os
import uuid
import pandas as pd
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import threading

import sys
sys.path.append(str(Path(__file__).resolve().parent.parent.parent.parent))

from src.tools.report_ingestion import extract_report, persist_report
from src.db.db_connector import get_db
from src.utils.logger import ui_logger


from ui.backend.core.config import EXCEL_DIR


class PDFService:
    """PDF处理服务（支持异步和资源清理）"""

    # 类级别的临时目录集合（用于清理）
    _temp_dirs: List[Path] = []
    _temp_dirs_lock = threading.Lock()

    def __init__(self, db_type: str = "duckdb"):
        self.db_type = db_type
        self.temp_dir: Optional[Path] = None

    def _create_temp_dir(self) -> Path:
        """创建临时目录并记录"""
        temp_base_dir = EXCEL_DIR.parent
        temp_base_dir.mkdir(parents=True, exist_ok=True)
        temp_dir = temp_base_dir / f"pdf_service_{uuid.uuid4().hex[:8]}"
        temp_dir.mkdir(parents=True, exist_ok=True)

        # 记录临时目录用于后续清理
        with PDFService._temp_dirs_lock:
            PDFService._temp_dirs.append(temp_dir)

        return temp_dir

    def _table_to_dataframe(self, table_data: List[List[str]]) -> pd.DataFrame:
        """将表格数据转换为DataFrame"""
        if not table_data or len(table_data) < 1:
            return pd.DataFrame()

        headers = table_data[0] if table_data else []
        data = table_data[1:] if len(table_data) > 1 else []

        max_cols = len(headers)
        normalized_data = []
        for row in data:
            if len(row) < max_cols:
                row = row + [''] * (max_cols - len(row))
            elif len(row) > max_cols:
                row = row[:max_cols]
            normalized_data.append(row)

        return pd.DataFrame(normalized_data, columns=headers)

    def _save_table_to_excel(self, table_name: str, table_data: List[List[str]], temp_dir: Path) -> Path:
        """保存表格为Excel文件"""
        df = self._table_to_dataframe(table_data)
        safe_name = table_name.replace("/", "_").replace("\\", "_").replace(":", "_")
        file_path = temp_dir / f"{temp_dir.name}_{safe_name}.xlsx"

        with pd.ExcelWriter(file_path, engine='openpyxl') as writer:
            df.to_excel(writer, sheet_name=table_name[:31], index=False)

        return file_path

    def process_pdf(self, pdf_path: str, *, export_excel: bool = True) -> Tuple[bool, str, Optional[Dict], List[Dict], Dict, List[str]]:
        """
        处理PDF文件，提取财务报表并保存到数据库

        Returns:
            Tuple: (success, message, company_info, tables, saved_ids, download_urls)
        """

        try:
            filename = os.path.basename(pdf_path)
            ui_logger.info(f"开始处理PDF文件: {filename}")

            company_info, valid_tables = extract_report(pdf_path)
            saved_ids = persist_report(pdf_path, company_info, valid_tables, get_db(database_type=self.db_type))
            if export_excel:
                self.temp_dir = self._create_temp_dir()

            # 准备表格列表和下载链接
            table_list = []
            download_urls = []

            for table_name, table_obj in valid_tables.items():
                if table_obj is None or not table_obj.table_data:
                    continue

                # 添加到表格列表
                table_list.append({
                    "table_name": table_name,
                    "row_count": len(table_obj.table_data),
                    "col_count": len(table_obj.table_data[0]) if table_obj.table_data else 0,
                    "page_range": f"{table_obj.page_start_num + 1}-{table_obj.page_end_num + 1}",
                    "unit": table_obj.unit,
                    "column_units": getattr(table_obj, "column_units", {})
                })

                # 保存Excel文件
                if not export_excel:
                    continue
                excel_path = self._save_table_to_excel(table_name, table_obj.table_data, self.temp_dir)
                download_urls.append(f"/api/files/{excel_path.name}")

            success_msg = f"PDF处理成功！文件: {filename}，成功提取 {len(valid_tables)} 个财务报表并已保存到数据库"

            ui_logger.info(f"PDF处理完成: {filename}, 提取 {len(valid_tables)} 个表格")

            return True, success_msg, company_info, table_list, saved_ids, download_urls

        except Exception as e:
            error_msg = f"处理PDF时发生错误: {str(e)}"
            ui_logger.error(error_msg)
            return False, error_msg, None, [], {}, []


    @classmethod
    def cleanup_temp_dirs(cls, max_age_hours: int = 24):
        """
        清理临时目录（删除超过指定时间的目录）

        Args:
            max_age_hours: 临时目录最大保留时间（小时）
        """
        import time
        current_time = time.time()
        max_age_seconds = max_age_hours * 3600

        with cls._temp_dirs_lock:
            dirs_to_remove = []

            for temp_dir in cls._temp_dirs:
                if temp_dir.exists():
                    # 检查目录年龄
                    dir_age = current_time - temp_dir.stat().st_mtime
                    if dir_age > max_age_seconds:
                        dirs_to_remove.append(temp_dir)

            # 清理过期目录
            for temp_dir in dirs_to_remove:
                try:
                    import shutil
                    shutil.rmtree(temp_dir)
                    cls._temp_dirs.remove(temp_dir)
                    ui_logger.info(f"已清理过期临时目录: {temp_dir}")
                except Exception as e:
                    ui_logger.error(f"清理临时目录失败 {temp_dir}: {e}")
