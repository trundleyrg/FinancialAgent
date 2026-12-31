"""
构建 StateGraph、节点和边的逻辑

定义 FinancialAgent 的完整处理流程图：
1. 检查数据可用性 → 判断是否需要解析 PDF
2. 拉取股本变动事件（分红/送股/转增/配股），幂等 + fail-soft
3. 如果数据充足 → 直接进行数据分析
4. 如果数据不足 → 解析 PDF → 提取文本和表格
5. 提取财务数据 → 结构化数据
6. 保存到数据库
7. 并行执行：周期股分析 + 基本面分析
8. 综合总结 → 最终建议

同时提供 FinancialAgentsGraph 类，用于协调整个投研 Agent 工作流。
"""

from typing import Any, Literal, Optional, List, Dict
import logging

from langgraph.graph import StateGraph, END

from src.graph.state import FinancialState, OPTIONAL_OUTPUTS, ValuationScenarios
from src.graph.coordinator_nodes import (
    create_check_data_availability_node,
    create_parse_pdf_node,
    create_extract_financial_data_node,
    create_save_to_database_node,
    fetch_capital_changes_node,
)
from src.graph.propagation import Propagator
from src.graph.optional_analysis import run_optional_analysis

logger = logging.getLogger("Graph")


def analysis_node(name, llm):
    """并行分支只写自己的结果和可合并的错误。"""
    def run(state):
        from src.skills import run_skill

        key = name + "_analysis"
        try:
            delta = run_skill(name, state, llm)
            if delta.get(key):
                return {key: delta[key]}
            message = delta.get("error_msg") or "未生成分析结果"
        except Exception:
            logger.exception("分析分支失败 %s", name)
            message = "分析异常，请检查日志"
        return {key: None, "analysis_errors": {name: message}}

    return run


def summary_node(llm):
    def run(state):
        from src.skills import run_skill

        errors = {**state.get("analysis_errors", {}), **state.get("optional_skill_errors", {})}
        fields = ("cyclical_analysis", "dividend_analysis", "fundamental_analysis", *OPTIONAL_OUTPUTS.values())
        if not any(state.get(field) for field in fields):
            return {"status": "error", "summary": None, "error_msg": "所有分析均未生成结果"}
        delta = run_skill("summary", state, llm)
        if not delta.get("summary"):
            return {**delta, "status": "error"}
        return {**delta, "status": "partial" if errors else "completed"}

    return run


def should_parse_pdf(state: FinancialState) -> Literal["parse_pdf", "run_analysis"]:
    """
    条件路由函数：判断是否需要解析 PDF

    Args:
        state: 当前状态

    Returns:
        "parse_pdf" 如果数据不足需要解析
        "run_analysis" 如果数据充足直接分析
    """
    data_availability = state.get("data_availability", {})
    has_data = data_availability.get("has_data", False)

    if has_data:
        return "run_analysis"
    else:
        return "parse_pdf"


def create_financial_agent_graph(llm: Any) -> StateGraph:
    """
    创建 FinancialAgent 主图

    流程说明：
    1. check_data_availability: 检查数据库中是否有近十年数据
    2. 根据检查结果条件路由：
       - 有数据 → 直接执行分析（跳过 PDF 解析）
       - 无数据 → 解析 PDF → 提取数据 → 保存到数据库
    3. run_cyclical_analysis + run_fundamental_analysis: 并行执行两个分析
    4. run_summary: 汇总两个分析结果

    Args:
        llm: LLM 实例，将传递给分析 Agent

    Returns:
        未编译的 StateGraph（调用方需 .compile() 或使用 compile_graph()）
    """
    # 创建 StateGraph
    graph = StateGraph(FinancialState)

    # 添加协调器节点
    graph.add_node("check_data_availability", create_check_data_availability_node())
    graph.add_node("fetch_capital_changes", fetch_capital_changes_node)
    graph.add_node("parse_pdf", create_parse_pdf_node())
    graph.add_node("extract_financial_data", create_extract_financial_data_node())
    graph.add_node("save_to_database", create_save_to_database_node())
    graph.add_node("dispatch_analysis", lambda _s: {})

    # 添加分析 Agent 节点（cyclical / dividend / fundamental / summary 均已迁入 skill，统一通过 run_skill 分发）
    graph.add_node("run_cyclical_analysis", analysis_node("cyclical", llm))
    graph.add_node("run_fundamental_analysis", analysis_node("fundamental", llm))
    graph.add_node("run_summary", summary_node(llm))

    # 设置入口点
    graph.set_entry_point("check_data_availability")

    # 数据可用性检查完成后，先拉取股本变动事件，再做条件路由
    graph.add_edge("check_data_availability", "fetch_capital_changes")

    # 条件路由：股本变动事件拉取后决定是否需要解析 PDF
    graph.add_conditional_edges(
        "fetch_capital_changes",
        should_parse_pdf,
        {
            "parse_pdf": "parse_pdf",           # 数据不足，需要解析 PDF
            "run_analysis": "dispatch_analysis" # 数据充足，直接并行分析
        }
    )

    # PDF 解析流程
    graph.add_edge("parse_pdf", "extract_financial_data")
    graph.add_edge("extract_financial_data", "save_to_database")
    graph.add_edge("save_to_database", "dispatch_analysis")

    # 并行执行两个分析
    graph.add_edge("dispatch_analysis", "run_cyclical_analysis")
    graph.add_edge("dispatch_analysis", "run_fundamental_analysis")

    # 两个分析都完成后进行总结
    graph.add_node("optional_analysis", run_optional_analysis)
    graph.add_edge(["run_cyclical_analysis", "run_fundamental_analysis"], "optional_analysis")
    graph.add_edge("optional_analysis", "run_summary")

    # 总结后结束
    graph.add_edge("run_summary", END)

    return graph


def compile_graph(llm: Any) -> Any:
    """
    编译图并返回可执行的图

    Args:
        llm: LLM 实例

    Returns:
        编译后的可执行图
    """
    graph = create_financial_agent_graph(llm)
    return graph.compile()


# ========== FinancialAgentsGraph 类 ==========

def _create_intent_classification_node(llm) -> Any:
    """创建意图分类节点"""
    from src.graph.coordinator_nodes import create_intent_classification_node
    return create_intent_classification_node(llm)


class FinancialAgentsGraph:
    """
    FinancialAgent 主类，协调整个投研 Agent 工作流。

    类似于 TradingAgentsGraph 的结构，提供：
    - LLM 管理
    - 图构建和执行
    - 状态传播
    """

    def __init__(
        self,
        llm,
        debug: bool = False,
        max_recur_limit: int = 100,
        callbacks: Optional[List] = None,
    ):
        """初始化 FinancialAgent 图和组件。

        Args:
            llm: LLM 实例，用于生成分析报告
            debug: 是否以调试模式运行
            max_recur_limit: 最大递归深度
            callbacks: 可选的回调处理器列表
        """
        self.debug = debug
        self.max_recur_limit = max_recur_limit
        self.callbacks = callbacks or []

        # 初始化 LLM
        self.llm = llm

        # 初始化组件
        self.propagator = Propagator(max_recur_limit=max_recur_limit)

        # 创建分析节点
        self.intent_node = _create_intent_classification_node(llm)
        self.cyclical_node = analysis_node("cyclical", llm)
        self.dividend_node = analysis_node("dividend", llm)
        self.fundamental_node = analysis_node("fundamental", llm)
        self.summary_node = summary_node(llm)

        # 状态跟踪
        self.curr_state: Optional[FinancialState] = None
        self.company_name: Optional[str] = None

        # 构建图
        self.graph = self._build_graph()

    def _build_graph(self) -> Any:
        """构建状态图"""
        workflow = StateGraph(FinancialState)

        # 添加节点
        workflow.add_node("intent_classification", self.intent_node)
        workflow.add_node("analysis_cyclical", self.cyclical_node)
        workflow.add_node("analysis_dividend", self.dividend_node)
        workflow.add_node("analysis_fundamental", self.fundamental_node)
        workflow.add_node("aggregate", self.summary_node)

        # 设置入口点
        workflow.set_entry_point("intent_classification")

        # 定义条件路由函数（返回单个目标节点或目标节点列表实现多路并行）
        def route_based_on_stock_types(state: FinancialState) -> List[str]:
            """根据 stock_types 决定走哪条或多条路径"""
            stock_types = state.get("stock_types", [])
            routes: List[str] = []
            if "cyclical" in stock_types:
                routes.append("cyclical")
            if "dividend" in stock_types:
                routes.append("dividend")
            if "fundamental" in stock_types or (not any(t in stock_types for t in ["cyclical", "dividend"])):
                routes.append("fundamental")
            return routes or ["fundamental"]

        # 使用条件边实现多选判断
        workflow.add_conditional_edges(
            "intent_classification",
            route_based_on_stock_types,
            {
                "cyclical": "analysis_cyclical",
                "dividend": "analysis_dividend",
                "fundamental": "analysis_fundamental"
            }
        )

        # 同一步的分类分支完成后只执行一次可选分析。
        workflow.add_node("optional_analysis", run_optional_analysis)
        workflow.add_edge("analysis_cyclical", "optional_analysis")
        workflow.add_edge("analysis_dividend", "optional_analysis")
        workflow.add_edge("analysis_fundamental", "optional_analysis")

        workflow.add_edge("optional_analysis", "aggregate")

        # aggregate 是终点
        workflow.add_edge("aggregate", END)

        return workflow.compile()

    def propagate(
        self,
        company_name: str,
        business_scope: str = "",
        company_short_name: Optional[str] = None,
        stock_code: Optional[str] = None,
        report_year: Optional[int] = None,
        report_period: Optional[str] = None,
        valuation_scenarios: Optional[ValuationScenarios] = None,
        optional_skills: Optional[List[str]] = None,
        buyback_disclosures: Optional[List[Dict[str, Any]]] = None,
    ) -> FinancialState:
        """运行 FinancialAgent 图进行分析。

        Args:
            company_name: 公司名称
            business_scope: 公司经营范围描述
            company_short_name: 公司简称
            stock_code: 股票代码
            report_year: 报告年份
            report_period: 报告周期 (Q1/H1/Q3/FY)
            optional_skills: 按需启用 earnings、growth、capital，不参与股票类型分类
            buyback_disclosures: 资本配置使用的独立回购披露
            valuation_scenarios: 基准和悲观情景的预测每股收益及估值倍数

        Returns:
            最终状态，包含分析结果
        """
        self.company_name = company_name

        # 初始化状态
        init_state = self.propagator.create_initial_state(
            company_name=company_name,
            company_short_name=company_short_name,
            stock_code=stock_code,
            business_scope=business_scope,
            report_year=report_year,
            report_period=report_period,
        )

        if optional_skills is not None:
            init_state["optional_skills"] = optional_skills
        if buyback_disclosures is not None:
            init_state["buyback_disclosures"] = buyback_disclosures
        if valuation_scenarios is not None:
            init_state["valuation_scenarios"] = valuation_scenarios

        args = self.propagator.get_graph_args(
            callbacks=self.callbacks,
            recursion_limit=self.max_recur_limit,
        )

        if self.debug:
            # 调试模式，带追踪
            trace = []
            for chunk in self.graph.stream(init_state, **args):
                if chunk:
                    trace.append(chunk)
            final_state = trace[-1] if trace else init_state
        else:
            # 标准模式
            final_state = self.graph.invoke(init_state, **args)

        # 存储当前状态
        self.curr_state = final_state

        logger.info(f"分析完成: {company_name}")

        return final_state

    def get_result(self) -> Optional[Dict[str, Any]]:
        """获取分析结果。

        Returns:
            包含分析结果的字典，如果不存在则返回 None
        """
        if self.curr_state is None:
            return None

        return {
            "company_name": self.curr_state.get("company_name"),
            "stock_code": self.curr_state.get("stock_code"),
            "stock_types": self.curr_state.get("stock_types", []),
            "cyclical_analysis": self.curr_state.get("cyclical_analysis"),
            "dividend_analysis": self.curr_state.get("dividend_analysis"),
            "fundamental_analysis": self.curr_state.get("fundamental_analysis"),
            **{field: self.curr_state[field] for field in (*OPTIONAL_OUTPUTS.values(), "optional_skill_errors")
               if field in self.curr_state},
            "summary": self.curr_state.get("summary"),
            "analysis_errors": self.curr_state.get("analysis_errors", {}),
            "error_msg": self.curr_state.get("error_msg"),
            "status": self.curr_state.get("status"),
        }
