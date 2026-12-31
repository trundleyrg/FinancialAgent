"""协调流程和按股票类型分派流程的节点说明。"""

from typing import TypedDict


class GraphNode(TypedDict):
    name: str
    description: str
    agent_type: str


_NODE_DETAILS = {
    "check_data_availability": ("coordinator", "检查历史财务数据是否满足分析要求"),
    "fetch_capital_changes": ("coordinator", "抓取并保存股本变动事件"),
    "parse_pdf": ("coordinator", "解析 PDF 并提取报告信息"),
    "extract_financial_data": ("coordinator", "提取财务报表"),
    "save_to_database": ("coordinator", "保存财务数据"),
    "dispatch_analysis": ("coordinator", "分派周期股和基本面分析"),
    "run_cyclical_analysis": ("cyclical", "运行周期股分析"),
    "run_fundamental_analysis": ("fundamental", "运行基本面分析"),
    "optional_analysis": ("coordinator", "按需运行盈利质量、成长质量和资本配置分析"),
    "run_summary": ("summary", "汇总分析并保存综合报告"),
    "intent_classification": ("coordinator", "识别股票类型与分析意图"),
    "analysis_cyclical": ("cyclical", "运行周期股分析"),
    "analysis_dividend": ("dividend", "运行红利股分析"),
    "analysis_fundamental": ("fundamental", "运行基本面分析"),
    "aggregate": ("summary", "汇总所选分析并保存综合报告"),
}

NODES: dict[str, GraphNode] = {
    name: GraphNode(name=name, description=description, agent_type=agent_type)
    for name, (agent_type, description) in _NODE_DETAILS.items()
}


def get_node_info(node_name: str) -> GraphNode | None:
    """获取节点信息。"""
    return NODES.get(node_name)


def get_all_nodes() -> dict[str, GraphNode]:
    """获取所有节点信息。"""
    return NODES


def get_nodes_by_type(agent_type: str) -> list[GraphNode]:
    """获取指定类型的所有节点。"""
    return [node for node in NODES.values() if node["agent_type"] == agent_type]
