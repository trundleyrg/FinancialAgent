# FinancialAgent

解析 A 股上市公司的定期报告 PDF，将三张财务报表、季度指标和股本数据入库，并结合分红公告与行情生成分析报告。支持命令行和 Web 界面。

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

## 快速开始

在项目根目录运行。项目使用 Python 3.12，本地开发和测试可使用 Conda 的 `agent` 环境。

```bash
conda activate agent
python -m pip install -r requirements.txt
python main.py
```

首次配置可参考 [.env.example](.env.example)。DuckDB 是默认数据库。需要模型分析时配置 `MODEL`、`API_KEY` 及模型服务对应的 `AI_API_BASE`。

```bash
python main.py run 600285 2024
python main.py cyclical 600285 2024
python -m ui.backend.main
```

`run` 会尝试下载年报、解析入库、刷新分红公告并生成红利分析。周期股分析使用已入库的财报。Web 服务默认监听 `127.0.0.1:8000`，前端入口为 `/static/index.html`。

## 文件结构

```text
FinancialAgent/
├── src/
│   ├── graph/               # LangGraph 编排层
│   │   ├── state.py         # FinancialState (TypedDict)
│   │   ├── graph.py         # 统一工作流构建 + FinancialAgentsGraph
│   │   ├── coordinator_nodes.py  # 协调器节点（含 fetch_capital_changes）
│   │   ├── optional_analysis.py  # 可选财报分析
│   │   ├── nodes.py         # 图节点元数据定义
│   │   ├── propagation.py   # 状态初始化（Propagator）
│   │   └── result_persister.py   # 结果落盘为 Markdown 报告
│   ├── skills/              # 分析 skill（每个目录含 SKILL.md + 代码）
│   │   ├── _loader.py       # 扫描 <name>/<name>_skill.py 构建 registry
│   │   ├── _types.py        # Skill Protocol
│   │   ├── cyclical/        # 周期股分析
│   │   ├── dividend/        # 红利股分析
│   │   ├── earnings/        # 盈利质量
│   │   ├── growth/          # 成长质量
│   │   ├── capital/         # 年度资本配置
│   │   ├── fundamental/     # 基本面分析
│   │   └── summary/         # 投资建议汇总
│   ├── tools/               # PDF 解析、下载、联网取数、计算与出图
│   │   ├── pdf_page_engine.py    # 共享 PDF 页级解析引擎
│   │   ├── report_ingestion.py            # CLI、LangGraph、UI 共用入库服务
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
│   │   ├── table_parser.py   # 报表字段匹配、期间及单位换算
│   │   ├── excel_export.py   # 数据库报表导出
│   │   ├── db_connector.py   # 数据库 CRUD/DDL/落库（DuckDB + PostgreSQL）
│   │   └── repository/       # 查询层（项目唯一的读入口）
│   │       ├── keys.py       # ReportKey
│   │       ├── base.py       # BaseRepository + _ModelToDict
│   │       ├── reports.py    # ReportRepository
│   │       ├── statements.py # StatementRepository + _STATEMENT_REGISTRY
│   │       ├── metrics.py    # MetricRepository
│   │       ├── calculation_cache.py    # 中间指标缓存
│   │       ├── share_structure.py    # ShareStructureRepository
│   │       ├── capital_change_events.py # CapitalChangeEventRepository
│   │       └── stock_records.py        # 分析结果、行情及公司资料查询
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
`analyze` 和 `cyclical` 分别直跑红利与周期 Skill。`run` 入库后执行红利分析。综合分析通过下文的 LangGraph Python 入口调用。
两类分析共用 `src/config.py` 的趋势窗口，默认七年，可用 `DIVIDEND_TREND_YEARS` 调整。

## Skill 体系

分析能力按 skill 组织在 `src/skills/<name>/`，每个目录含 `SKILL.md`（LLM 指令 +
YAML frontmatter）与同名前缀的 Python 模块：

| skill | 关注点 | 输出 |
| --- | --- | --- |
| `cyclical` | 公司经营什么 → 周期定位 → 分部盈利 → 产能/存货/CAPEX → PB/CAPE 估值 | 独立 markdown 报告 |
| `dividend` | 分红持续性、分红成长质量与经营稳定性 | markdown 报告 + 趋势图/CSV |
| `earnings` | 盈利质量、现金转化和营运资本 | `earnings_quality_analysis` |
| `growth` | 同期增长、单季与累计、分部贡献 | `growth_analysis` |
| `capital` | 年度资金来源与用途、公告分红和回购 | `capital_analysis`（仅 FY） |
| `fundamental` | 基本面指标、EPS × PE 估值情景 | 结构化 JSON |
| `summary` | 汇总各 skill 结果给出投资建议 | 结构化 JSON 和综合 Markdown 报告 |

`_loader.py` 扫描 `skills/<name>/<name>_skill.py` 构建 registry，校验 `SKILL.md`
frontmatter 的 `name` 与目录名一致；图节点统一通过 `src.skills.run_skill(name, state, llm)`
调用。**skill 包内所有文件名都带 skill 名前缀**（`dividend_skill.py` / `dividend_tools.py` …），
避免不同 skill 出现同名 `skill.py` / `tools.py`。

### 综合分析工作流

| Python 入口 | 数据准备 |
| --- | --- |
| `FinancialAgentsGraph(llm).propagate(...)` | 使用现有财务数据，保留股票类型分类供报告使用 |
| `compile_graph(llm).invoke(state)` | 检查历史数据、拉取股本变动事件，按需解析 PDF 并入库 |

两个入口共用一张 LangGraph。周期和基本面分析默认并行执行。系统按股票代码查询
`report_year - 1` 的现金分红，有记录时并行加跑红利分析。例如，分析 2026 年三季报时检查
归属 2025 财年的派息，含现金派息的送转组合也符合条件。

主分析汇合后，`optional_skills` 按需启用盈利质量、成长质量、资本配置，默认关闭。
三项按这个顺序执行，共享本轮财报查询结果，最后由 `summary` 汇总。详见
[LangGraph 架构](docs/langgraph.md)。

```python
from src.graph import FinancialAgentsGraph

state = FinancialAgentsGraph(llm).propagate(
    company_name="东阿阿胶", stock_code="000423", report_year=2025, report_period="FY",
    optional_skills=["earnings", "growth", "capital"],
)
```

使用 `compile_graph(llm).invoke(state)` 时，将同名列表写入输入状态。也可以用
`run_skill("earnings", state, llm=None)` 独立运行，其他两项同理。
同时启用时，成长质量可以引用盈利质量的现金流证据。完整结果保留在各自的状态字段中。
`summary.analysis_evidence` 仅汇总本期指标，保留来源和计量单位，同一指标的单季与累计分别展示。
缺少报表或季报请求资本配置时，原因保存在 `optional_skill_errors`，其他模块继续执行。

### 分红与估值口径

- 分红按利润归属年记录，事件标识由股票代码、事件日期、事件类型和分配性质组成。公告提供现金分红总额时优先使用该金额。查询成功但没有分红记录时，分红指标留空。只有事件源不可用时才使用现金流量表的相关字段作带来源标记的估算。
- 分红报告在原有逐年表后增设「分红成长质量」。固定展示主窗口及近 3、5、10 年的每股分红、基本每股收益、每股自由现金流与分红总额 CAGR，并标注起止年和间隔年数。固定期限缺少可比端点时显示 `N/A`。指标释义、增长稳定性和质量判断由代码与报告模板生成。
- 分红率达到或超过 100% 时，同时检查经营现金流和自由现金流的覆盖倍数。自由现金流缺少资本开支输入时留空。
- 周期股分析会读取主营构成历史。CAPE 需要调用方提供价格指数及基准年，重置成本估值需要独立的重置成本估算。有足够完整年报时可提供名义周期市盈率。
- 汇总分析可通过 `FinancialAgentsGraph.propagate(..., valuation_scenarios=...)` 接收基准和悲观情景。传入同一预测期的 `base_eps`、`base_pe`、`downside_eps`、`downside_pe`，可附 `source`。基准价和悲观价分别由预测 EPS 乘以对应 PE。只有悲观价低于当前收盘价且基准价高于当前收盘价时才计算收益风险比，缺少有效输入时会说明原因。

周期股与红利股报告默认写入运行目录下的 `data/{stock_code}/memory/`，图表保存在其 `charts/` 子目录。

## 可视化工具

`src/tools/visualization.py` 提供 3 个公开 API:

- `build_trend_table(series)` — 把 `{period: {metric: value}}` 展平成 DataFrame
- `plot_multi_series_trend(series, output_path)` — 渲染 PNG 趋势图
- `render_trend_chart_and_table(series, output_path)` — 一步到位（写图 + 返回表）

按指标数量自动选择布局，1 个指标用单图，2 个指标用双纵轴，3 个及以上用子图。指定 `value_formatter` 可格式化纵轴刻度和表格值。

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

`get_db()` 默认连接 `data/db/financial_data.duckdb`，可用 `DUCKDB_DB_PATH` 覆盖。设置
`DATABASE=postgresql` 并配置 `POSTGRES_DB_URL` 可切换默认后端。调用方也可显式指定
`get_db(database_type="duckdb")` 或 `get_db(database_type="postgresql")`。连接按后端和地址缓存，
同一进程可使用两个后端。

财报读取通过 `src/db/repository/` 组织，底层连接器负责建表、迁移和读写。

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

### 中间指标缓存

DuckDB 和 PostgreSQL 初始化时都会创建 `calculation_cache`。目前红利 Skill 使用它缓存分红成长、
分红持续性和经营稳定性的计算结果，最终 Skill 输出由 `skill_analysis_results` 保存。

缓存按股票、报告年度、报告期、分析窗口和计算项定位。复用前仍读取源数据，并校验输入摘要和公式版本。
更新财报、公告或股本等输入会使相关计算重新执行，结果覆盖同一条缓存记录。股价变化只影响含股息率预估的分红持续性。
缓存异常时直接计算。

## ⚠️ DuckDB 单写者锁

DuckDB 是单写者的文件数据库，同一文件被第二个进程打开会报
`conflicting lock` 或 `Can't open a connection to same database file with a different configuration`。
连接器会识别这两类打开冲突并报告错误，保留数据库原文件。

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

## 维护与测试

| 操作 | 命令 |
| --- | --- |
| 对比季报或年报 PDF 与已入库三表 | `python -m src.tools.pdf_db_comparator --stock-code 600285` |
| 对比母公司三表 | `python script/verify_parent_company.py 600285` |
| 下载指定年份的季报夹具 | `python script/fetch_quarterly_fixtures.py 600285 2025` |
| 运行红利分析冒烟测试 | `python scripts/quick_dividend_smoke.py 600285 2024 --no-llm` |

PDF 对比按股票、报告年度和报告期匹配。样本回填和其他运维工具的用法见 [scripts/README.md](scripts/README.md)。

```bash
conda activate agent
python -m pytest tests/test_db_repository tests/test_graph tests/test_pdf_db_comparator.py
```

未显式设置 `DUCKDB_DB_PATH` 时，测试会使用临时 DuckDB 或本地库的临时副本。部分集成用例需要本地财报 PDF 或已入库数据。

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
