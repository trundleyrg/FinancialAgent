"""
定义 LangGraph 的 State 结构 (TypedDict)
"""

from typing import NotRequired, Annotated, List, TypedDict, Optional, Dict, Any
from operator import add, or_


# 股票类型枚举（与 src/tools/stock_type_config.py 保持一致）
from src.tools.stock_type_config import STOCK_TYPES as STOCK_TYPES


# 成长质量可引用同一轮盈利质量的现金背离证据。
OPTIONAL_OUTPUTS = {
    "earnings": "earnings_quality_analysis",
    "growth": "growth_analysis",
    "capital": "capital_analysis",
}


class ValuationScenarios(TypedDict):
    base_eps: float
    base_pe: float
    downside_eps: float
    downside_pe: float
    source: NotRequired[str]
    forecast_period: NotRequired[str]
    as_of: NotRequired[str]
    assumptions_date: NotRequired[str]


class FinancialState(TypedDict):
    """
    定义 FinancialAgent 的状态结构
    """
    analysis_only: NotRequired[bool]
    optional_skills: NotRequired[List[str]]
    optional_skill_errors: NotRequired[Dict[str, str]]
    earnings_quality_analysis: NotRequired[Optional[Dict[str, Any]]]
    capital_analysis: NotRequired[Optional[Dict[str, Any]]]
    buyback_disclosures: NotRequired[List[Dict[str, Any]]]
    valuation_scenarios: NotRequired[ValuationScenarios]
    cyclical_price_index: NotRequired[Dict[str, float]]
    cyclical_price_index_base_year: NotRequired[str]
    replacement_asset_cost: NotRequired[float]

    # ========== PDF 处理相关 ==========
    # 当前正在处理的 PDF 路径
    pdf_path: str

    # 提取出的原始 Markdown 内容（中间产物）
    raw_markdown: Optional[str]

    # 结构化后的财务数据（例如提取出的资产负债表 JSON）
    parsed_tables: NotRequired[Dict[str, dict]]
    structured_data: Annotated[List[dict], add]

    # ========== 公司信息（从 PDF 提取） ==========
    company_name: Optional[str]           # 公司全名
    company_short_name: Optional[str]     # 公司简称
    stock_code: Optional[str]             # 股票代码
    report_year: Optional[int]            # 报告年份
    report_period: Optional[str]          # 报告周期 (Q1/H1/Q3/FY)

    # ========== 公司业务信息 ==========
    business_scope: Optional[str]         # 公司经营范围描述

    # ========== 数据可用性检查结果 ==========
    data_availability: Optional[Dict[str, Any]]  # 数据库中近十年数据可用性

    # ========== 股票类型判断 ==========
    # 股票类型分类结果（多选）
    # - dividend: 红利股（高分红、稳定收益）
    # - cyclical: 周期股（受经济周期影响大）
    # - fundamental: 基本面分析
    stock_types: Annotated[List[str], add]

    # ========== 分析结果（由各 Agent 填充） ==========
    # 红利股分析结果
    dividend_analysis: Optional[Dict[str, Any]]

    # 周期股分析结果
    cyclical_analysis: Optional[Dict[str, Any]]

    # 可选的成长质量分析结果
    growth_analysis: Optional[Dict[str, Any]]

    # 价值股分析结果
    value_analysis: Optional[Dict[str, Any]]

    # 防御股分析结果
    defensive_analysis: Optional[Dict[str, Any]]

    # 基本面分析结果
    fundamental_analysis: Optional[Dict[str, Any]]

    # 总结结果
    summary: Optional[Dict[str, Any]]

    # ========== 任务状态 ==========
    # 任务执行状态：pending, processing, completed, error
    status: str

    # 错误日志，用于错误处理分支
    error_msg: Optional[str]
    analysis_errors: Annotated[Dict[str, str], or_]

    # 最终保存到数据库的记录 ID
    record_id: Optional[int]

    # ========== 股本变动事件数据 ==========
    # 是否已从数据库获取股本变动事件
    capital_changes_fetched: Optional[bool]
    # 股本变动事件记录数
    capital_changes_count: Optional[int]
