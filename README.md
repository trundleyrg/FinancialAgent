# FinancialAgent

解析上市公司财务报告的 pdf，并保存在数据库中，以供后续分析。

## 技术架构

- **Python 3.12**: 主要开发语言
- **LangGraph / LangChain**: Agent 图形化编排框架
- **LangChain OpenAI**: AI 模型接口（支持 OpenAI、DeepSeek、MiniMax 等）
- **deepagents**: skill 元数据解析（`SKILL.md` frontmatter 校验）
- **Peewee ORM**: 数据库 ORM 框架
- **DuckDB / PostgreSQL**: 支持两种数据库（DuckDB 单写者锁，详见下文）
- **FastAPI + 原生 JS**: Web 服务与前端（`ui/backend/` + `ui/frontend/`）
- **akshare**: 行情、估值、公司业务信息等外部数据抓取
- **matplotlib / pandas**: 趋势图与表格渲染

## 文件结构

```text
FinancialAgent/
├── src/
│   ├── graph/               # LangGraph 编排层
│   │   ├── state.py         # FinancialState (TypedDict)
│   │   ├── graph.py         # 主图构建 + FinancialAgentsGraph
│   │   ├── coordinator_nodes.py  # 协调器节点（含 fetch_capital_changes）
│   │   ├── nodes.py         # 图节点元数据定义
│   │   ├── propagation.py   # 状态初始化（Propagator）
│   │   └── result_persister.py   # 结果落盘为 Markdown 报告
│   ├── skills/              # 分析 skill（每个目录含 SKILL.md + 代码）
│   │   ├── _loader.py       # 扫描 <name>/<name>_skill.py 构建 registry
│   │   ├── _types.py        # Skill Protocol
│   │   ├── cyclical/        # 周期股分析
│   │   ├── dividend/        # 红利股分析
│   │   ├── fundamental/     # 基本面分析
│   │   └── summary/         # 投资建议汇总
│   ├── tools/               # PDF 解析、下载、联网取数、计算与出图
│   │   ├── pdf_page_engine.py    # 共享 PDF 页级解析引擎
│   │   ├── chapter_extractor.py  # 章节定位 + 跨页表格合并
│   │   ├── quarterly_metrics_extractor.py  # 季报 KPI 抽取
│   │   ├── download_cninfo_reports.py      # 巨潮年报/季报下载 + 分红公告
│   │   ├── capital_change_fetcher.py       # 股本变动事件流
│   │   ├── share_structure_fetcher.py      # 股本结构
│   │   ├── stock_daily_price_fetcher.py    # 日线 OHLCV
│   │   ├── stock_market_snapshot_fetcher.py # 估值快照
│   │   ├── valuation_fetcher.py            # PE/PB 及历史分位
│   │   ├── company_profile_fetcher.py      # 公司业务信息（周期股前提）
│   │   ├── market_data_tool.py             # akshare 行情聚合
│   │   ├── db_tools.py                     # LLM 工具薄适配层
│   │   ├── calculation_tools.py            # 财务指标计算
│   │   ├── multi_year_summary.py           # 多年指标摘要（多 skill 共用口径）
│   │   ├── net_guard.py                    # 联网超时保护
│   │   ├── skill_result_writer.py          # skill 结果统一持久化
│   │   └── visualization.py                # 通用多序列趋势图
│   ├── db/
│   │   ├── models.py         # Peewee ORM 模型 + Pydantic 校验模型
│   │   ├── table_models.py   # TableWithHeader 等 PDF 表格中间结构
│   │   ├── db_connector.py   # 数据库 CRUD/DDL/落库（DuckDB + PostgreSQL）
│   │   └── repository/       # 查询层（项目唯一的读入口）
│   │       ├── keys.py       # ReportKey
│   │       ├── base.py       # BaseRepository + _ModelToDict
│   │       ├── reports.py    # ReportRepository
│   │       ├── statements.py # StatementRepository + _STATEMENT_REGISTRY
│   │       ├── metrics.py    # MetricRepository
│   │       ├── share_structure.py    # ShareStructureRepository
│   │       └── capital_change_events.py # CapitalChangeEventRepository
│   ├── utils/
│   │   ├── logger.py         # 日志管理
│   │   └── llm_client.py     # AI 客户端（基于 LangChain OpenAI）
│   └── config.py             # 数据路径、分析窗口、超时与重试默认值
├── ui/
│   ├── backend/              # FastAPI 服务
│   │   ├── main.py           # 应用入口（/docs、/health、/static）
│   │   ├── api/              # pdf / database 路由
│   │   ├── core/config.py    # 上传目录、EXCEL 目录、监听地址
│   │   ├── models/schemas.py # 请求/响应模型
│   │   └── services/         # pdf_service / db_service
│   └── frontend/             # 原生 JS 前端（index.html + js/app.js）
├── data/
│   ├── {stock_code}/         # 该股票的年报/季报 PDF
│   │   └── memory/           # 分析报告、图表、langgraph_trace.jsonl
│   └── db/                   # DuckDB 数据库文件 + a_share_code_name.csv
├── script/                   # 工具脚本目录
│   ├── init_duckdb.py              # DuckDB 数据库初始化
│   ├── init_postgresql_db.py       # PostgreSQL 数据库初始化
│   ├── extract_financial_statements.py  # 离线提取财报到 Excel
│   ├── fetch_quarterly_fixtures.py # 拉取季报测试夹具
│   ├── refresh_capital_changes.py  # 刷新股本变动事件流
│   ├── build_a_share_code_name.py  # 生成 A 股代码↔名称 CSV
│   ├── verify_parent_company.py    # 校验母公司报表解析结果
│   └── start_fastapi.py            # 启动 FastAPI 服务
├── scripts/                  # 一次性/运维脚本
│   ├── refresh_stock_market_snapshot.py
│   ├── backfill_share_structure_000423.py
│   ├── quick_dividend_smoke.py
│   └── quick_dividend_smoke_5y.py
├── tests/                    # 单元测试与集成测试
├── logs/                     # 日志文件目录
├── docs/                     # 文档目录
├── .env                      # 敏感信息 (API Keys, DB Credentials)
├── main.py                   # 程序入口（CLI）
├── requirements.txt          # 依赖声明（uv pip install -r requirements.txt）
├── ruff.toml                 # Ruff 配置
├── mypy.ini                  # Mypy 配置
└── pytest.ini                # pytest 配置
```

## 命令行入口

```text
python main.py download <code> [year ...]   # 下载年报
python main.py parse <pdf_path>             # 解析并入库（年报/季报通用）
python main.py analyze <code> [year]        # 跑红利分析
python main.py cyclical <code> [year]      # 跑周期股分析
python main.py dividend <code> [year ...]   # 刷新分红派息公告
python main.py run <code> [year ...]        # 完整流程 download→parse→分红→analyze
python main.py qdownload <code> [year ...]  # 下载季报（Q1/H1/Q3）
python main.py qrun <code> [year ...]       # 季报流程 download→parse→KPI
python main.py batch <file>                 # 批量（每行 code year）
```

无参数时显示帮助。分析命令省略年份时，根据当前日期和库内已有报告确定分析期。
两类分析共用 `src/config.py` 的趋势窗口，默认七年，可用 `DIVIDEND_TREND_YEARS` 调整。

## Skill 体系

分析能力按 skill 组织在 `src/skills/<name>/`，每个目录含 `SKILL.md`（LLM 指令 +
YAML frontmatter）与同名前缀的 Python 模块：

| skill | 关注点 | 输出 |
| --- | --- | --- |
| `cyclical` | 公司经营什么 → 周期定位 → 分部盈利 → 产能/存货/CAPEX → PB/CAPE 估值 | 独立 markdown 报告 |
| `dividend` | 分红持续性 + 经营稳定性（**不做个股评分/评级**） | markdown 报告 + 趋势图/CSV |
| `fundamental` | 基本面指标 | 结构化 JSON |
| `summary` | 汇总各 skill 结果给出投资建议 | 结构化 JSON 和综合 Markdown 报告 |

`_loader.py` 扫描 `skills/<name>/<name>_skill.py` 构建 registry，校验 `SKILL.md`
frontmatter 的 `name` 与目录名一致；图节点统一通过 `src.skills.run_skill(name, state, llm)`
调用。**skill 包内所有文件名都带 skill 名前缀**（`dividend_skill.py` / `dividend_tools.py` …），
避免不同 skill 出现同名 `skill.py` / `tools.py`。

## 可视化工具

`src/tools/visualization.py` 提供 3 个公开 API:

- `build_trend_table(series)` — 把 `{period: {metric: value}}` 展平成 DataFrame
- `plot_multi_series_trend(series, output_path)` — 渲染 PNG 趋势图
- `render_trend_chart_and_table(series, output_path)` — 一步到位（写图 + 返回表）

按指标数量自动选择布局：1 → single，2 → twinx，3+ → subplot。

最小示例：

```python
from src.tools.visualization import render_trend_chart_and_table

series = {
    "2021": {"营收": 38.5e8, "净利": 4.4e8, "分红率": 44.77},
    "2022": {"营收": 40.4e8, "净利": 7.8e8, "分红率": 53.72},
    # ...
}
chart_path, table = render_trend_chart_and_table(series, output_path="trend.png")
table.to_csv("trend.csv")
```

详细文档与复用指引见 [docs/visualization_usage.md](docs/visualization_usage.md)。

## PDF 页级解析引擎

`src/tools/pdf_page_engine.py`（`PdfPageEngine`）是 PDF 解析的**统一底层引擎**，`chapter_extractor` / `quarterly_metrics_extractor` / `script/extract_financial_statements` 三个上层解析器共用：

- **页级 memoize 缓存**：同一页的文本块/表格/原始文本只解析一次（多报表重叠页区间不再反复打开文档）
- **表格物化**：`find_tables` 结果立即转为二维列表并关闭临时 doc，规避 PyMuPDF 状态污染
- **表头提取**：`get_table_header(page, y)` 提供表格上方文本的三层回退，供跨页合并判定使用
- **职责边界**：引擎只负责「把一页解析成物化数据」，章节定位、**跨页表格合并**、字段映射等业务决策全部留在各上层解析器中

新增 PDF 解析入口时应复用该引擎，不要另写 `fitz.open + find_tables` 底层（历史上有三套重复实现，已统一收敛到此引擎）。

## 数据库查询层

项目在 `src/db/db_connector.py`（CRUD/DDL/PDF-parse/Excel）之上构建了一套**统一的查询层** `src/db/repository/`，作为项目唯一的读入口：

- **唯一读入口**：所有读路径必须走 repository，禁止直连 `db_connector.filter_records`
- **纯 dict 返回**：消除 Peewee Model / dict 双轨
- **`ReportKey` 寻址**：`stock_code` / `company_name` / `year` / `period` 一处贯通
- **缺失数据保持缺失**：跨年/跨期查询中缺失年份不抛错、不填充
- **注册表扩展**：新增报表只需 `register_statement(StatementSpec(...))`，无需改 repo 方法

使用示例：

```python
from src.db import ReportKey, StatementRepository
from src.db.db_connector import get_db

db = get_db()
repo = StatementRepository(db)
rows = repo.get_multi_year_statement(
    ReportKey(stock_code="000423", period="FY"),
    "consolidated_balance_sheet",
    start_year=2020, end_year=2024,
)
# rows 是 {year: dict}；缺失年份键缺失
```

消费方已迁移：`src/tools/db_tools.py` / `ui/backend/services/db_service.py` /
`src/tools/pdf_db_comparator.py` / `script/verify_parent_company.py` 全部改走 repository。

新增报表的扩展步骤详见 [`docs/添加新报表指南.md`](docs/添加新报表指南.md)。

## ⚠️ DuckDB 单写者锁

DuckDB 是单写者的文件数据库，同一文件被第二个进程打开会报
`conflicting lock` 或 `Can't open a connection to same database file with a different configuration`。
**这两种都是「文件被占」，不是文件损坏** —— `db_connector._is_lock_conflict()` 负责识别，
命中后一律不得删库重建（历史上误判成损坏并删库，曾静默清空一整轮 pipeline 写入的财报数据）。

## ⚠️ 报告期间口径：`report_period` 是累计窗口，不是单季

年报、半年报、一季报、三季报的合并三表**存在同一张表**里，用 `report_period`
（`Q1` / `H1` / `Q3` / `FY`）区分。这个字段描述的是该行数据覆盖的**累计区间**：

| `report_period` | 覆盖窗口 | 单季 |
|-----------------|----------|------|
| `Q1`            | 1-3 月   | 是   |
| `H1`            | 1-6 月   | 否   |
| `Q3`            | 1-9 月   | 否   |
| `FY`            | 1-12 月  | 否   |

**用 `report_period="Q3"` 取到的利润表 / 现金流量表是 1-9 月累计数，不是 7-9 月单季数。**
资产负债表不受影响（本来就是时点数）。

要单季数据，两条路：

**1. 差分派生**（需相邻两份报告都在库）

```text
Q2     = H1 - Q1
Q3单季 = Q3 - H1
Q4单季 = FY - Q3
```

**2. 直接读 KPI 表的 `CURRENT` 行**（推荐，无需派生）

`quarterly_financial_metrics` 的 `scope='CURRENT'` 存的就是季报「本报告期」列 ——
Q1 是 1-3 月、H1 是 1-6 月、**Q3 是 7-9 月（单季）**。同一张表里
`scope='YTD'` 才是 1-9 月累计（仅三季报有）。

```python
from src.db import ReportKey, StatementRepository
from src.db.db_connector import get_db

repo = StatementRepository(get_db())
q = repo.get_quarterly_metrics(ReportKey(stock_code="600285", year=2025, period="Q3"))

q["CURRENT"]["operating_revenue"]   # 942,156,123.36  → 7-9 月单季
q["YTD"]["operating_revenue"]       # 3,041,361,639.17 → 1-9 月累计
```

做同比/环比、算单季增速前务必先确认口径，否则会把 9 个月当 3 个月用。

更多细节见 [`docs/财报三表索引.md`](docs/财报三表索引.md) 的「报告期间口径」。

## 文档索引

| 文档 | 内容 |
| --- | --- |
| [docs/财报三表索引.md](docs/财报三表索引.md) | 三表口径、单位换算、期间口径、项目代码 |
| [docs/合并资产负债表标准.md](docs/合并资产负债表标准.md) | 合并资产负债表项目顺序与勾稽 |
| [docs/合并利润表标准.md](docs/合并利润表标准.md) | 合并利润表完整结构 |
| [docs/合并现金流量表标准.md](docs/合并现金流量表标准.md) | 合并现金流量表项目结构 |
| [docs/母公司三表索引.md](docs/母公司三表索引.md) | 母公司报表与合并报表的差异 |
| [docs/母公司资产负债表标准.md](docs/母公司资产负债表标准.md) | 母公司资产负债表标准 |
| [docs/母公司利润表标准.md](docs/母公司利润表标准.md) | 母公司利润表标准 |
| [docs/母公司现金流量表标准.md](docs/母公司现金流量表标准.md) | 母公司现金流量表标准 |
| [docs/添加新报表指南.md](docs/添加新报表指南.md) | 新增报表 / 新增查询资源的步骤 |
| [docs/关键数据指标计算与提取.md](docs/关键数据指标计算与提取.md) | 各项指标的计算公式与数据来源 |
| [docs/分红事件解析.md](docs/分红事件解析.md) | 分红公告解析规则与易错点 |
| [docs/langgraph.md](docs/langgraph.md) | 图结构、节点、条件路由 |
| [docs/visualization_usage.md](docs/visualization_usage.md) | 趋势图工具用法 |
| [docs/财报下载相关的问题与解决.md](docs/财报下载相关的问题与解决.md) | 年报「已取消 / 更新后」文件的处理 |
| [docs/stock.md](docs/stock.md) · [docs/xq.md](docs/xq.md) | 外部行情接口字段参考 |
