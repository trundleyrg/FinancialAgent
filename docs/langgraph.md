# LangGraph 架构文档

本文档介绍 FinancialAgent 项目中使用的 LangGraph 组件及其工作流程。

> 代码位置：`src/graph/`（状态、图构建、节点、状态传播、结果持久化）。
> 分析能力统一放在 `src/skills/<name>/`，图里通过 `run_skill()` 调用，**没有独立的 agent 文件**。

## 1. 核心组件

### 1.1 StateGraph

**文件**: `src/graph/state.py`

状态图的核心结构，定义了 Agent 处理过程中的所有状态信息。

```python
from src.graph.state import FinancialState
```

**FinancialState 关键字段**:

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `pdf_path` | str | 待处理的 PDF 文件路径 |
| `raw_markdown` | Optional[str] | 提取的原始 Markdown 内容 |
| `structured_data` | Annotated[List[dict], add] | 结构化财务数据（累积） |
| `company_name` / `company_short_name` | Optional[str] | 公司全名 / 简称 |
| `stock_code` | Optional[str] | 股票代码 |
| `report_year` / `report_period` | Optional[int] / Optional[str] | 报告年份 / 周期（Q1/H1/Q3/FY） |
| `business_scope` | Optional[str] | 公司经营范围描述 |
| `data_availability` | Optional[dict] | 数据库中近 N 年数据可用性 |
| `stock_types` | Annotated[List[str], add] | 股票类型分类（多选） |
| `cyclical_analysis` / `dividend_analysis` / `fundamental_analysis` / `summary` | Optional[dict] | 各分析结果 |
| `status` / `error_msg` | str / Optional[str] | 任务状态与错误信息 |
| `record_id` | Optional[int] | 最终保存到数据库的记录 ID |
| `capital_changes_fetched` / `capital_changes_count` | Optional[bool] / Optional[int] | 股本变动事件拉取状态 |

### 1.2 StateGraph

**文件**: `src/graph/graph.py`

状态图的构建器，用于定义节点和边的流转逻辑。

```python
from langgraph.graph import StateGraph, END
```

**主要方法**:

- `StateGraph(FinancialState)` - 创建状态图
- `graph.add_node(name, func)` - 添加节点
- `graph.add_edge(from_node, to_node)` - 添加普通边
- `graph.add_conditional_edges(source, routing_fn, path_map)` - 添加条件边
- `graph.set_entry_point(node_name)` - 设置入口点
- `graph.compile()` - 编译图为可执行图

### 1.3 END

**文件**: `langgraph.graph`

标记图终点的特殊节点。

```python
from langgraph.graph import END
```

## 2. 节点类型

### 2.1 协调器节点 (Coordinator Nodes)

**文件**: `src/graph/coordinator_nodes.py`

负责调用具体工具完成特定任务，不包含 LLM 调用。

| 节点名称 | 函数 | 作用 |
| --- | --- | --- |
| `check_data_availability` | `create_check_data_availability_node()` | 检查数据库中是否有近 N 年数据 |
| `fetch_capital_changes` | `fetch_capital_changes_node` | 拉取股本变动事件（分红/送股/转增/配股），幂等 + fail-soft |
| `parse_pdf` | `create_parse_pdf_node()` | 使用 PDFChapterExtractor 解析 PDF |
| `extract_financial_data` | `create_extract_financial_data_node()` | 提取三大主表结构化数据 |
| `save_to_database` | `create_save_to_database_node()` | 保存数据到数据库 |
| `intent_classification` | `create_intent_classification_node()` | 关键词匹配判断股票类型（多选） |

### 2.2 分析节点（Skill 调用）

**文件**: `src/skills/<name>/`

四个分析能力都实现为 skill：模块名 `<name>_skill.py`，提供 `DESCRIPTION` / `SKILL_DIR` /
`run(state, llm)`，由 `_loader.py` 扫描 `skills/<name>/<name>_skill.py` 构建 registry。

| skill | 目录 | 输出契约 |
| --- | --- | --- |
| cyclical | `src/skills/cyclical/` | 业务概览 / 周期位置 / 周期驱动 / 分部分析 / 优势劣势 / 关注点（**不评分**） |
| dividend | `src/skills/dividend/` | 优势 / 劣势 / 关注点 / 概述（**不评分、不评级**） |
| fundamental | `src/skills/fundamental/` | 基本面结构化结论 |
| summary | `src/skills/summary/` | 汇总与投资建议 |

调用方式（图中唯一入口）：

```python
from src.skills import run_skill

result = run_skill("cyclical", state, llm)   # 返回 state delta
```

`SKILL.md` 的 YAML frontmatter（`name` / `description`）由 loader 校验，
`name` 必须与目录名一致；`DESCRIPTION` 从 frontmatter 读取，避免双写漂移。

### 2.3 意图分类节点

**文件**: `src/graph/graph.py` / `src/graph/coordinator_nodes.py`

```python
intent_classification_node(state) -> FinancialState
```

根据公司经营范围和名称，使用 `src/tools/stock_type_config.py` 的关键词匹配判断
股票类型（多选）：`cyclical` / `dividend` / `growth` / `value` / `defensive` / `fundamental`。

## 3. 工作流程图

### 3.1 主工作流程 (`src/graph/graph.py`)

```text
┌─────────────────────────────┐
│   check_data_availability    │ ← 入口点
└───────────┬─────────────────┘
            │
            ▼
┌─────────────────────────────┐
│     fetch_capital_changes    │  幂等 + fail-soft
└───────────┬─────────────────┘
            │
            ▼
    ┌───────┴───────┐
    │ 条件路由      │
    │ should_parse_ │
    │ pdf           │
    └───┬───────┬───┘
        │       │
   有数据│       │无数据
        │       ▼
        │  ┌──────────┐
        │  │ parse_pdf│
        │  └────┬─────┘
        │       ▼
        │  ┌───────────────────┐
        │  │extract_financial_ │
        │  │data               │
        │  └────┬──────────────┘
        │       ▼
        │  ┌──────────────┐
        │  │save_to_      │
        │  │database      │
        │  └────┬─────────┘
        │       │
        ▼───────┴──────┐
                       │
            ┌──────────┴──────────┐
            │                      │
            ▼                      ▼
   ┌────────────────┐    ┌────────────────┐
   │run_cyclical_   │    │run_fundamental_│
   │analysis        │    │analysis        │
   └───────┬────────┘    └───────┬────────┘
           │                     │
           └─────────┬───────────┘
                     ▼
            ┌──────────────┐
            │optional_analysis
            ├──────────────┤
            │  run_summary │
            └──────┬───────┘
                   ▼
                 END
```

**流程说明**:

1. `check_data_availability` 检查数据库中是否有近十年数据
2. `fetch_capital_changes` 拉取股本变动事件（分红数据是 dividend skill 的唯一输入源，
   拉不到会静默降级，所以单独成节点且 fail-soft）
3. 根据检查结果条件路由：
   - **有数据** → 直接执行分析（跳过 PDF 解析）
   - **无数据** → `parse_pdf` → `extract_financial_data` → `save_to_database`
4. 数据准备好后，**并行**执行 `run_cyclical_analysis` 和 `run_fundamental_analysis`
5. 两个分析完成后，先运行 `optional_analysis`，再由 `run_summary` 汇总结果
6. `run_summary` 后进入 `END`，流程结束

> **dividend 不在主图里**：红利分析由 `main.py run` / `main.py analyze` 直接调用
> `src.skills.dividend.dividend_skill.run()`；若走意图分类图（`FinancialAgentsGraph`），
> 则会按 `stock_types` 分发到 `analysis_dividend`。

### 3.2 意图分类流程 (`FinancialAgentsGraph._build_graph`)

```text
┌──────────────────────────┐
│ intent_classification     │ ← 入口点
└───────────┬──────────────┘
            │
            ▼
    ┌───────┴────────┐
    │ 条件边          │
    │ selected       │
    │ stock_types    │
    └───┬────┬───┬───┘
        │    │   │
   cyclical│   │dividend
        │    │   │fundamental
        ▼    ▼   ▼
   ┌────┐ ┌───┐ ┌──────────┐
   │    │ │   │ │analysis_ │
   │    │ │   │ │fundamenta│
   │    │ │   │ │l         │
   └──┬─┘ └──┬─┘ └────┬─────┘
      │       │        │
      └───┬───┴────────┘
          ▼
      ┌────────┐
      │optional_analysis
      ├────────┤
      │aggregate│
      └───┬────┘
          ▼
        END
```

## 4. 条件路由

### 4.1 `should_parse_pdf`

**文件**: `src/graph/graph.py`

```python
def should_parse_pdf(state: FinancialState) -> Literal["parse_pdf", "run_analysis"]:
    data_availability = state.get("data_availability", {})
    has_data = data_availability.get("has_data", False)
    return "run_analysis" if has_data else "parse_pdf"
```

### 4.2 两条流程共用分析分支

`src/graph/graph.py` 中的 `attach_analysis` 负责并行分析、可选分析、汇总和结束节点。
主图执行固定分支。分类图选择与 `stock_types` 匹配的全部分支，未匹配时执行基本面分析。

各分支的错误按名称合并到 `analysis_errors`。汇合后按 `optional_skills` 执行盈利质量、成长质量和资本配置，
在本次调用内共享三表查询结果。可选项的异常单独记录在 `optional_skill_errors`。
部分成功时状态为 `partial`，综合报告注明缺口。全部失败时状态为 `error`，跳过建议生成。

红利分析将结构化事实写入 `dividend_analysis.facts`，综合报告和节点追踪回放直接读取这些数据。
旧追踪记录缺少结构化结果时，使用股票代码、年份及已知报告期筛选兼容的 Markdown 文件。

## 5. 图的构建与编译

### 5.1 创建主图

```python
from src.graph.graph import create_financial_agent_graph, compile_graph

# create_financial_agent_graph 返回未编译的 StateGraph
compiled_graph = compile_graph(llm)
```

### 5.2 执行图

```python
# 初始化状态
initial_state = {
    "pdf_path": "/path/to/report.pdf",
    "company_name": "某公司",
    "stock_code": "000001",
    "status": "pending"
}

# 执行图
result = compiled_graph.invoke(initial_state)
```

## 6. 状态累积机制

LangGraph 的 `Annotated[List[T], add]` 语法允许在多个节点间累积数据：

```python
# 在 FinancialState 中定义
structured_data: Annotated[List[dict], add]
stock_types: Annotated[List[str], add]

# 节点返回值会自动累积
return {"structured_data": [new_item]}  # 追加到列表
return {"stock_types": ["cyclical"]}    # 追加到列表
```

## 7. 组件依赖关系

```text
┌─────────────────────────────────────────────────────────────┐
│                      StateGraph (主控)                       │
│  ┌─────────────────────────────────────────────────────┐   │
│  │                   FinancialState                     │   │
│  │  (TypedDict: pdf_path, raw_markdown, stock_types...) │   │
│  └─────────────────────────────────────────────────────┘   │
└─────────────────────────────────────────────────────────────┘
                            │
                            ▼
┌─────────────────────────────────────────────────────────────┐
│                        节点 (Nodes)                          │
│  ┌─────────────────┐  ┌─────────────────┐                  │
│  │ Coordinator      │  │ Skill Nodes     │                  │
│  │ Nodes            │  │ (src/skills/)   │                  │
│  │ (coordinator_    │  │ run_skill()     │                  │
│  │  nodes.py)       │  │                 │                  │
│  └─────────────────┘  └─────────────────┘                  │
└─────────────────────────────────────────────────────────────┘
                            │
                            ▼
┌─────────────────────────────────────────────────────────────┐
│                     边 (Edges)                               │
│  - add_edge(): 普通边                                        │
│  - add_conditional_edges(): 条件边                          │
│  - END: 终点                                                │
└─────────────────────────────────────────────────────────────┘
```

## 8. 文件索引

| 文件 | 职责 |
| --- | --- |
| `src/graph/state.py` | FinancialState 定义 |
| `src/graph/graph.py` | 主图构建 (`create_financial_agent_graph`) + `FinancialAgentsGraph` |
| `src/graph/coordinator_nodes.py` | 协调器节点实现 |
| `src/graph/nodes.py` | 图节点元数据（`GraphNode`） |
| `src/graph/propagation.py` | 状态传播器（Propagator） |
| `src/graph/result_persister.py` | 结果落盘为 Markdown 报告 |
| `src/tools/stock_type_config.py` | 股票类型分类配置 |
| `src/skills/_loader.py` | skill registry 扫描与 frontmatter 校验 |
| `src/skills/__init__.py` | `run_skill()` —— 节点调用 skill 的唯一入口 |
| `src/skills/<name>/<name>_skill.py` | 各分析 skill 实现 |
