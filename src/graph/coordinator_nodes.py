"""
协调器节点函数

定义 PDF 解析、数据提取、数据库保存等协调器节点
这些节点负责同步操作，调用具体工具完成工作
"""

from typing import Callable, Dict
import logging

from src.config import DEFAULT_AVAILABILITY_YEARS
from src.graph.state import FinancialState
from src.tools.stock_type_config import classify_by_keywords
from src.tools.db_tools import check_company_data_availability
from src.tools.chapter_extractor import PDFChapterExtractor
from src.db.db_connector import get_db, save_tables_to_db
from src.db.table_models import TableWithHeader
from src.db import CapitalChangeEventRepository, ReportKey
from src.tools.capital_change_fetcher import fetch_capital_change_events
from src.utils.logger import manager

logger = logging.getLogger("Agent.Coordinator")


def create_check_data_availability_node(years: int = DEFAULT_AVAILABILITY_YEARS) -> Callable:
    """
    创建数据可用性检查节点

    Args:
        years: 检查近 N 年的数据，默认 10 年

    Returns:
        检查数据可用性的节点函数
    """

    def check_data_availability_node(state: FinancialState) -> FinancialState:
        """
        检查数据可用性节点

        检查数据库中是否存在该公司近 N 年的数据
        """
        company_name = state.get("company_name")
        stock_code = state.get("stock_code")

        if not company_name:
            logger.error("缺少公司名称，无法检查数据可用性")
            return {
                "status": "error",
                "error_msg": "缺少公司名称"
            }

        logger.info(f"检查数据可用性: {company_name} ({stock_code}), 近 {years} 年")

        try:
            # 调用数据检查工具
            result = check_company_data_availability(
                company_name=company_name,
                stock_code=stock_code,
                years=years
            )

            has_data = result.get("has_data", False)
            data_coverage = result.get("data_coverage", 0)
            available_years = result.get("available_years", [])

            logger.info(f"数据可用性检查完成: has_data={has_data}, coverage={data_coverage:.0%}, 可用年份={available_years}")

            return {
                "data_availability": result,
                "status": "processing"
            }

        except Exception as e:
            logger.error(f"检查数据可用性失败: {e}")
            raise

    return check_data_availability_node


def create_parse_pdf_node() -> Callable:
    """
    创建 PDF 解析节点

    Returns:
        解析 PDF 的节点函数
    """

    def parse_pdf_node(state: FinancialState) -> FinancialState:
        """
        解析 PDF 节点

        使用 PDFChapterExtractor 解析 PDF，提取：
        - 公司信息（名称、代码、年份、周期）
        - 原始文本内容
        """
        pdf_path = state.get("pdf_path")

        if not pdf_path:
            logger.error("缺少 PDF 路径")
            return {
                "status": "error",
                "error_msg": "缺少 PDF 路径"
            }

        logger.info(f"开始解析 PDF: {pdf_path}")

        try:
            extractor = PDFChapterExtractor(pdf_path)
            try:
                # 提取公司信息
                company_name, company_short_name, stock_code, report_year, report_period = (
                    extractor.get_company_info()
                )
                # 提取所有章节内容
                raw_content = extractor.extract_all_chapters()
            finally:
                extractor.close()

            logger.info(f"PDF 解析完成: {company_name} ({stock_code}) {report_year} {report_period}")

            return {
                "raw_markdown": str(raw_content),
                "company_name": company_name,
                "company_short_name": company_short_name,
                "stock_code": stock_code,
                "report_year": report_year,
                "report_period": report_period,
                "status": "processing"
            }

        except Exception as e:
            logger.error(f"PDF 解析失败: {e}")
            return {
                "status": "error",
                "error_msg": f"PDF 解析失败: {str(e)}"
            }

    return parse_pdf_node


def create_extract_financial_data_node() -> Callable:
    """
    创建财务数据提取节点

    Returns:
        提取财务数据的节点函数
    """

    def extract_financial_data_node(state: FinancialState) -> FinancialState:
        """
        提取财务数据节点

        使用 PDFChapterExtractor 提取三大主表结构化数据
        """
        pdf_path = state.get("pdf_path")

        if not pdf_path:
            logger.error("缺少 PDF 路径")
            return {
                "status": "error",
                "error_msg": "缺少 PDF 路径"
            }

        logger.info("开始提取财务数据")

        try:
            extractor = PDFChapterExtractor(pdf_path)
            try:
                # 提取主要财务报表
                main_tables = extractor.extract_main_tables()
            finally:
                extractor.close()

            # 将 TableWithHeader 转换为字典列表
            structured_data = []
            for table_name, table in main_tables.items():
                structured_data.append({
                    "table_name": table_name,
                    "table_data": table.table_data,
                    "header_text": table.header_text,
                    "page_start_num": table.page_start_num,
                    "page_end_num": table.page_end_num,
                    "unit": table.unit,
                    "currency": table.currency
                })

            logger.info(f"财务数据提取完成，共 {len(structured_data)} 个表格")

            return {
                "structured_data": structured_data,
                "status": "processing"
            }

        except Exception as e:
            logger.error(f"财务数据提取失败: {e}")
            return {
                "status": "error",
                "error_msg": f"财务数据提取失败: {str(e)}"
            }

    return extract_financial_data_node


def create_save_to_database_node() -> Callable:
    """
    创建数据库保存节点

    Returns:
        保存数据到数据库的节点函数
    """

    def save_to_database_node(state: FinancialState) -> FinancialState:
        """
        保存到数据库节点

        将提取的财务数据保存到数据库
        """
        company_name = state.get("company_name")
        company_short_name = state.get("company_short_name")
        stock_code = state.get("stock_code")
        report_year = state.get("report_year")
        report_period = state.get("report_period")
        structured_data = state.get("structured_data", [])
        pdf_path = state.get("pdf_path")

        if not company_name or not report_year:
            logger.error("缺少公司信息，无法保存")
            return {
                "status": "error",
                "error_msg": "缺少公司信息"
            }

        logger.info(f"开始保存数据到数据库: {company_name} {report_year} {report_period}")

        try:
            db = get_db()
            main_tables: Dict[str, TableWithHeader] = {}
            for table_info in structured_data:
                table_name = table_info.get("table_name")
                table_data = table_info.get("table_data", [])
                if table_name and table_data:
                    main_tables[table_name] = TableWithHeader(
                        table_data=table_data,
                        header_text=table_info.get("header_text", ""),
                        page_start_num=table_info.get("page_start_num", 0),
                        page_end_num=table_info.get("page_end_num", 0),
                        bbox=tuple(table_info.get("bbox", (0.0, 0.0, 0.0, 0.0))),
                        unit=table_info.get("unit", ""),
                        currency=table_info.get("currency", ""),
                    )

            saved_ids = save_tables_to_db(
                main_tables=main_tables,
                company_name=company_name,
                pdf_path=pdf_path or "",
                company_short_name=company_short_name or company_name,
                company_code=stock_code or "",
                report_year=report_year,
                report_period=report_period or "FY",
                stock_code=stock_code or "",
                db_connector=db,
            )
            report_id = saved_ids.get("financial_reports")

            logger.info(f"数据保存完成，报告 ID: {report_id}, 表格数: {len(saved_ids)}")

            return {
                "record_id": report_id,
                "status": "processing"
            }

        except Exception as e:
            logger.error(f"数据保存失败: {e}")
            return {
                "status": "error",
                "error_msg": f"数据保存失败: {str(e)}"
            }

    return save_to_database_node


def create_intent_classification_node(llm=None) -> Callable:
    """
    创建意图分类节点

    根据 company_name 和 business_scope 对股票进行类型分类。
    使用关键词规则匹配（classify_by_keywords），不调用 LLM。
    llm 参数保留用于未来扩展。

    Args:
        llm: LLM 实例（当前未使用，保留接口兼容性）

    Returns:
        意图分类节点函数
    """

    def intent_classification_node(state: FinancialState) -> FinancialState:
        company_name = state.get("company_name", "") or ""
        business_scope = state.get("business_scope", "") or ""

        text = f"{company_name} {business_scope}".strip()
        stock_types = classify_by_keywords(text)

        # 回退：若关键词未命中任何类型，默认归为 fundamental
        if not stock_types:
            stock_types = ["fundamental"]
            logger.info(f"关键词未匹配到类型，回退为 fundamental: {company_name}")
        else:
            logger.info(f"意图分类完成: {company_name} → {stock_types}")

        return {
            "stock_types": stock_types,
            "status": "processing",
        }

    return intent_classification_node


def get_coordinator_nodes() -> Dict[str, Callable]:
    """
    获取所有协调器节点

    Returns:
        协调器节点字典
    """
    return {
        "check_data_availability": create_check_data_availability_node(),
        "parse_pdf": create_parse_pdf_node(),
        "extract_financial_data": create_extract_financial_data_node(),
        "save_to_database": create_save_to_database_node()
    }


def fetch_capital_changes_node(state: FinancialState) -> FinancialState:
    """拉取股本变动事件流（分红/送股/转增/配股），幂等 + fail-soft。

    - count == 0 → 拉取并 upsert
    - count > 0  → 跳过
    - 异常      → 不阻塞主分析，capital_changes_fetched=False
    """
    logger = manager.get_logger("Graph.FetchCapitalChanges", "graph.log")

    stock_code = state.get("stock_code")
    company_name = state.get("company_name")
    if not stock_code and not company_name:
        return {"capital_changes_fetched": False, "capital_changes_count": 0}

    key = ReportKey(stock_code=stock_code, company_name=company_name)
    repo = CapitalChangeEventRepository(get_db())
    existing = repo.count_events(key)
    if existing > 0:
        logger.info("股本变动事件已存在 (%s): %d 条，跳过", stock_code, existing)
        return {"capital_changes_fetched": True, "capital_changes_count": existing}

    try:
        events = fetch_capital_change_events(
            stock_code or company_name, company_name=company_name,
        )
        count = repo.upsert_many(events)
        logger.info("股本变动事件拉取并入库 (%s): %d 条", stock_code, count)
        return {"capital_changes_fetched": True, "capital_changes_count": count}
    except Exception as e:
        logger.warning("股本变动事件拉取失败 (%s): %s — 不影响后续分析", stock_code, e)
        return {"capital_changes_fetched": False, "capital_changes_count": 0}
