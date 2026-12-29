# CLAUDE.md

本文件为 Claude Code (claude.ai/code) 在此代码仓库中工作时提供指导。

## 项目概述

FinancialAgent 是一个基于 LangGraph 的智能代理系统，用于解析上市公司财务报告 PDF 并将结构化数据存储到数据库中进行投资分析。

## 命令

```bash
# 安装依赖（conda agent 环境）
conda activate agent
uv pip install -r requirements.txt

# 查看 CLI 帮助和子命令
python main.py

# 运行 FastAPI 后端（http://127.0.0.1:8000，文档在 /docs）
python ui/backend/main.py
# 或
python script/start_fastapi.py

# 运行测试
pytest tests/ -v

# 调试模式测试（LangGraph 构建 + 东阿阿胶分析，输出到 data/000423/memory/）
PYTHONIOENCODING=utf-8 python tests/test_graph_debug.py

# 代码质量
black src/
ruff check src/
mypy src/
```

### 调试输出目录

- `data/{stock_code}/` - 该股票的年报/季报 PDF（下载器写入）
- `data/{stock_code}/memory/langgraph_trace.jsonl` - LangGraph 对话流程追踪记录
- `data/{stock_code}/memory/分析报告_*.md` - 生成的 Markdown 分析报告
- `data/{stock_code}/memory/charts/` - 趋势图 PNG 与配套 CSV（dividend skill 生成）

## 架构

### 分层结构

1. **Graph** (`src/graph/`) - LangGraph 编排和状态管理
   - `state.py`: `FinancialState` TypedDict - 定义代理状态，包括股票类型分类字段
   - `graph.py`: `create_financial_agent_graph()` 构建主工作流；`FinancialAgentsGraph` 类编排完整工作流
   - `coordinator_nodes.py`: 协调器节点（check_data_availability, fetch_capital_changes, parse_pdf,
     extract_financial_data, save_to_database, intent_classification）
   - `nodes.py`: 图节点元数据定义（`GraphNode` TypedDict）
   - `propagation.py`: `Propagator` 类用于状态初始化
   - `result_persister.py`: 分析结果持久化 - 从 jsonl 提取结果并生成 Markdown 报告
   - 股票类型分类关键词在 `src/tools/stock_type_config.py`（**不在** `src/graph/` 下）

2. **Skills** (`src/skills/<name>/`) - 独立分析 skill，每个目录含 `SKILL.md` + 代码
   - **命名约定**：包内所有文件名都带 skill 名前缀（`dividend_skill.py` / `dividend_tools.py` /
     `dividend_report.py` / `dividend_sustainability.py`），避免不同 skill 出现同名
     `skill.py` / `tools.py`，读代码时一眼看出归属
   - `cyclical/`：周期股分析 - `cyclical_skill.py`（编排）/ `cyclical_business.py`（公司业务上下文 +
     产品→价格驱动变量映射）/ `cyclical_facts.py`（多年周期事实指标）/ `cyclical_tools.py`（字段过滤）/
     `cyclical_report.py`（markdown 报告生成）
   - `dividend/`：红利股分析 - `dividend_skill.py`（编排）/ `dividend_tools.py`（工具）/
     `dividend_sustainability.py`（分红持续性 + 经营稳定性指标，纯函数）/
     `dividend_report.py`（markdown 报告生成）
   - `fundamental/`：基本面分析 - `fundamental_skill.py` / `fundamental_tools.py`
   - `summary/`：投资建议汇总 - `summary_skill.py` / `summary_tools.py`
   - `_loader.py`: 扫描 `skills/<name>/<name>_skill.py` 构建 registry，校验 SKILL.md frontmatter
   - `_types.py`: `Skill` Protocol（形态约定，不做运行时检查）
   - `__init__.py`: `run_skill(name, state, llm)` —— 图节点调用 skill 的唯一入口

3. **Tools** (`src/tools/`) - PDF 处理、数据下载与联网取数
   - **PDF 解析**：`pdf_page_engine.py`（`PdfPageEngine` 共享页级解析引擎：页级缓存、find_tables 物化、
     表头三层回退）、`chapter_extractor.py`（`PDFChapterExtractor` 目录定位 + 跨页表格合并 + 表头关联）、
     `quarterly_metrics_extractor.py`（季报/半年报 KPI 矩阵抽取，输出 `{scope: {字段: 值}}`）、
     `toc_fallback_parser.py`（`get_toc()` 为空时从正文解析目录）
   - **公告与行情下载**：`download_cninfo_reports.py`（CNInfo 年报/季报下载器 + 分红公告检索）、
     `capital_change_fetcher.py`（股本变动事件流）、`share_structure_fetcher.py`（股本结构）、
     `stock_daily_price_fetcher.py`（日线 OHLCV）、`stock_market_snapshot_fetcher.py`（估值快照）、
     `valuation_fetcher.py`（PE/PB/总市值及历史分位）、`market_data_tool.py`（akshare 行情聚合）、
     `company_profile_fetcher.py`（公司业务信息：巨潮/同花顺/东财三源互备）
   - **数据访问与计算**：`db_tools.py`（LLM 工具薄适配层，内部走 repository）、
     `calculation_tools.py`（盈利能力/偿债/流动性/周期指标计算）、`multi_year_summary.py`
     （多年三表 → 多年指标摘要，dividend 与 cyclical 共用同一口径）、
     `a_share_code_lookup.py`（本地 A 股代码↔名称查询）、`net_guard.py`（联网调用超时保护）
   - **持久化与出图**：`skill_result_writer.py`（各 skill 结果写入 `skill_analysis_results`，
     含 `input_context`）、`visualization.py`（通用多序列趋势图）

4. **Database** (`src/db/`) - 数据持久化
   - `db_connector.py`: `DatabaseConnector` 类 - PostgreSQL 和 DuckDB 的统一接口，提供 CRUD 操作
   - `db_connector.py`: `parse_chinese_unit_to_factor(unit_str)` - 将 PDF 报表抬头的"单位：xxx"换算到「人民币元」
   - `db_connector.py`: `_parse_table_data_to_model_data(table_data, model_class, unit_str)` - 解析表格数据并按单位换算；每股收益字段不参与换算
   - `db_connector.py`: `save_quarterly_metrics(metrics_by_scope, ...)` - 季报 KPI 按 `scope`（CURRENT/YTD）落库
   - `db_connector.py`: `_is_lock_conflict(exc)` - 判定 DuckDB「文件被占用」异常（锁冲突 / 配置冲突），**命中即不得删库**
   - `models.py`: Peewee ORM 模型 + Pydantic 数据验证模型；依据财政部财会〔2014〕6号、〔2018〕15号、〔2019〕6号/16号、〔2023〕21号、〔2024〕24号 标准设计
   - `models.py`: `QuarterlyFinancialMetrics` - 季度主要财务指标（`scope` 区分「本报告期」/「年初至报告期末」）
   - `table_models.py`: `TableWithHeader` 等 PDF 表格中间结构（不是建表模型）
   - `repository/`：**项目唯一的读入口**（详见 [docs/添加新报表指南.md](docs/添加新报表指南.md)）
     - `keys.py`: `ReportKey`（stock_code / company_name / year / period 一处贯通）
     - `base.py`: `BaseRepository` + `_ModelToDict`
     - `reports.py`: `ReportRepository` / `statements.py`: `StatementRepository` + `_STATEMENT_REGISTRY`
     - `metrics.py`: `MetricRepository` / `share_structure.py`: `ShareStructureRepository`
     - `capital_change_events.py`: `CapitalChangeEventRepository`（独立 repo，不入注册表）

5. **Utils** (`src/utils/`)
   - `logger.py`: LoggerManager，包含预定义日志器（chapter_logger, db_logger 等）
   - `llm_client.py`: AI 客户端封装

6. **Config** (`src/config.py`) 集中定义数据路径、分析窗口、请求超时及重试配置

### 数据库配置

- `DATABASE=duckdb`（默认）或 `DATABASE=postgresql`
- DuckDB 文件: `data/db/financial_data.duckdb`
- PostgreSQL: 通过 `.env` 中的 `POSTGRES_DB_URL` 配置

### ⚠️ DuckDB 单写者锁：文件「打不开」≠「文件损坏」

DuckDB 是单写者的文件数据库。同一文件被第二个进程打开时，后到的会拿到：

- `conflicting lock` / `could not set lock` —— 并发写锁冲突
- `Can't open a connection to same database file with a different configuration` ——
  同一文件被**不同配置**打开（例如一个进程只读打开、另一个读写打开）

**这两种都是「文件被占」，不是文件损坏。** `db_connector._is_lock_conflict()` 负责识别，
命中后一律**不得删库重建**——历史上因为把并发访问误判成损坏并自动删库，
静默清空过一整轮 pipeline 写入的财报数据，而进程仍然 exit 0。

排查要点：并发访问会假失败/丢库；测试已隔离到 tmp 副本。遇到
`Could not set lock` 时**不要删库**，先确认是否有另一个进程/脚本持有连接。

### 数据库初始化

| 脚本 | 用途 |
| --- | --- |
| `script/init_duckdb.py` | DuckDB 数据库初始化（推荐默认数据库） |
| `script/init_postgresql_db.py` | PostgreSQL 数据库初始化 |

DuckDB 用法：

```bash
# 默认路径初始化（./data/db/financial_data.duckdb）
python script/init_duckdb.py

# 指定路径 / 重置 / 检查 / 列出现有表 / 查看 ORM 模型
python script/init_duckdb.py --path ./data/db/financial_data.duckdb
python script/init_duckdb.py --reset
python script/init_duckdb.py --check
python script/init_duckdb.py --list
python script/init_duckdb.py --models
```

PostgreSQL 用法：

```bash
# 默认（自动读 .env 的 POSTGRES_DB_URL）
python script/init_postgresql_db.py

# 显式指定连接参数
python script/init_postgresql_db.py --host localhost --port 5432 --user postgres --password postgres --dbname financial

# 仅测试连接 / drop 重建
python script/init_postgresql_db.py --check-only
python script/init_postgresql_db.py --reset
```

两个脚本均通过 [src/db/db_connector.py](src/db/db_connector.py) 共用底层建表逻辑。

### 入口点

| 入口点 | 用途 |
| --- | --- |
| `main.py` | 无子命令时显示帮助 |
| `main.py download <code> [year ...]` | 从巨潮下载年报 PDF 到 `data/{code}/` |
| `main.py parse <pdf_path>` | 解析单个 PDF（年报/季报通用，期间从 PDF 推断）并入库 |
| `main.py analyze <code> [year]` | 跑红利股分析（假设数据已入库）。**不给 year → 按当前时间推断分析期**（见下「分析期与窗口口径」） |
| `main.py cyclical <code> [year]` | 跑周期股分析（同上，分析期推断规则一致）。周期分析会联网抓公司业务信息（主营构成 / 行业）并缓存到 `company_profile` / `company_business_segment` |
| `main.py dividend <code> [year ...]` | 刷新分红派息公告 → 解析 → 写入 `capital_change_events` |
| `main.py run <code> [year ...]` | 完整流程 download → parse/persist → 分红事件 → analyze |
| `main.py qdownload <code> [year ...]` | 下载季报 PDF（Q1/H1/Q3） |
| `main.py qrun <code> [year ...]` | 季报完整流程 download→parse→KPI |
| `main.py batch <file>` | 批量处理（file 每行 `code year`） |
| `ui/backend/main.py` | FastAPI Web 服务器（前端在 `ui/frontend/`） |
| `script/start_fastapi.py` | 备选 FastAPI 启动方式 |
| `script/init_duckdb.py` | DuckDB 数据库初始化 |
| `script/init_postgresql_db.py` | PostgreSQL 数据库初始化 |
| `script/extract_financial_statements.py` | 离线提取财报到 Excel |
| `script/fetch_quarterly_fixtures.py` | 拉取季报测试夹具到 `data/{code}/` |
| `script/refresh_capital_changes.py` | 刷新股本变动事件流 |
| `script/build_a_share_code_name.py` | 生成 A 股代码↔名称本地 CSV（`data/db/a_share_code_name.csv`） |
| `script/verify_parent_company.py` | 校验母公司报表解析结果 |
| `scripts/refresh_stock_market_snapshot.py` | 批量刷新行情估值快照 |
| `scripts/backfill_share_structure_000423.py` | 回填指定股票的股本结构 |
| `src/tools/download_cninfo_reports.py` | 从 CNInfo 下载年报/季报（支持代码或名称查询） |
| `src/tools/report_period.py` | 按**当前时间**估计「最新一份定期报告」是年报/半年报/一季报/三季报 |

## 分析期与窗口口径

`main.py analyze <code>`（不给年份）时，**分析哪一年、哪一期**由当前时间决定 ——
逻辑在 [src/tools/report_period.py](src/tools/report_period.py)：

A 股定期报告披露时限：年报（上一年度）4/30 前、一季报 4/30 前、半年报 8/31 前、
三季报 10/31 前。

| 当前月份 | 估算的最新一份报告 | (年, 报告期) |
| --- | --- | --- |
| 1-4 月 | 上一年度**年报** | (y-1, `FY`) |
| 5-8 月 | 上一年度**年报** | (y-1, `FY`) |
| 9-10 月 | 本年**半年报** | (y, `H1`) |
| 11-12 月 | 本年**三季报** | (y, `Q3`) |

估算只是期望值：库里没有那一期时自动回退（同期其他期次 → 上一年），
所以库里数据陈旧时也不会选到「还不该存在」的报告期。

**分析窗口 = 该年往前 7 年**（`DEFAULT_TREND_YEARS = 7`，dividend 与 cyclical 一致；
可用环境变量 `DIVIDEND_TREND_YEARS` 覆盖）。窗口内某年没有数据就少一年 ——
新上市的公司窗口会比 7 年短（如军信股份 2021 年上市 → 2021-2026 共 6 年）。

## 股票类型分类

支持的分析类型为 `cyclical`、`dividend` 和 `fundamental`，可多选。其他分类关键词可归入基本面分析。

分类配置: `src/tools/stock_type_config.py` - 修改 `STOCK_TYPE_KEYWORDS` 可调整规则
（`STOCK_TYPES` 决定可选类型集合，`classify_by_keywords()` 做关键词匹配）

## 财务报表单位规范

所有从 PDF 提取的财务数据必须**统一换算到「人民币元」**后入库。

- 单位识别：依靠 `PDFChapterExtractor` 提取的 `TableWithHeader.unit` 字段（来自报表抬头"单位：xxx"）
- 单位换算由 `src/db/db_connector.py:parse_chinese_unit_to_factor` 实现：
  - 元 → 1；千元 → 1,000；万元 → 10,000；百万元 → 1,000,000；亿元 → 100,000,000
  - "人民币元/万元" 等前缀会自动剥离
- 每股收益字段（help_text 含"每股"）不参与金额换算，保持「元/股」
- 项目范围：**仅考虑人民币元计价的国内企业报表**，不做汇率换算

参考资料：

- 财政部《企业会计准则第 30 号——财务报表列报》（财会〔2014〕6 号）
- 财政部《关于修订印发合并财务报表格式（2019 版）的通知》（财会〔2019〕16 号）
- 详细标准：[docs/合并资产负债表标准.md](docs/合并资产负债表标准.md)、[docs/合并利润表标准.md](docs/合并利润表标准.md)、[docs/合并现金流量表标准.md](docs/合并现金流量表标准.md)、[docs/财报三表索引.md](docs/财报三表索引.md)

## 母公司报表与合并报表的差异

[src/db/models.py](src/db/models.py) 中 6 张主要报表分两组：合并报表（3 张）+ 母公司报表（3 张）。
两组共用相同的「单位换算到人民币元」规范，但在结构与项目上有重要差异：

| 维度 | 合并报表 | 母公司报表 |
| --- | --- | --- |
| 视角 | 集团（含子公司） | 单一法人（母公司自身） |
| 长期股权投资 | 抵消后按权益法 | 按**成本法**全额列示对子公司投资 |
| 内部往来 | 已抵消 | 完整列示 |
| 商誉 | 单列（合并成本 > 可辨认净资产公允价值） | **不存在** |
| 少数股东权益 / 少数股东损益 | 单列 | **不存在** |
| 投资收益 | 含权益法对联营/合营企业投资收益 | 主要为子公司分红（成本法） |
| 利润表编号 | 一/二/三/四/五/六/七/八 | **一/二/三/四/五/六/七**（编号前移） |

`src/db/models.py` 已按此差异严格划分字段：
- `ParentCompanyBalanceSheet` 无 `minority_interest`、`total_equity_attributable_to_parent_company`、`goodwill` 业务通常为 NULL
- `ParentCompanyIncomeStatement` 无 `net_profit_attributable_to_parent`、`minority_interest_net_profit`、`*_attributable_to_minority` 等
- `ParentCompanyCashFlowStatement` 无 `capital_contribution_from_minority`、`dividend_to_minority` 等

详细差异与编号对照表：[docs/母公司三表索引.md](docs/母公司三表索引.md)、[docs/母公司资产负债表标准.md](docs/母公司资产负债表标准.md)、[docs/母公司利润表标准.md](docs/母公司利润表标准.md)、[docs/母公司现金流量表标准.md](docs/母公司现金流量表标准.md)

## 数据表清单

`src/db/models.py` 里的全部物理表：

| 表名 | 模型 | 归属 |
| --- | --- | --- |
| `financial_reports` | `FinancialReport` | 报告元数据 |
| `financial_metrics` | `FinancialMetric` | 报告级散指标 |
| `consolidated_balance_sheet` | `ConsolidatedBalanceSheet` | 三表（注册表） |
| `parent_company_balance_sheet` | `ParentCompanyBalanceSheet` | 三表（注册表） |
| `consolidated_income_statement` | `ConsolidatedIncomeStatement` | 三表（注册表） |
| `parent_company_income_statement` | `ParentCompanyIncomeStatement` | 三表（注册表） |
| `consolidated_cash_flow_statement` | `ConsolidatedCashFlowStatement` | 三表（注册表） |
| `parent_company_cash_flow_statement` | `ParentCompanyCashFlowStatement` | 三表（注册表） |
| `quarterly_financial_metrics` | `QuarterlyFinancialMetrics` | 季报 KPI（`scope=CURRENT/YTD`） |
| `share_structure` | `ShareStructure` | 股本结构（独立 repo） |
| `capital_change_events` | `CapitalChangeEvent` | 股本变动/分红事件流（独立 repo） |
| `skill_analysis_results` | `SkillAnalysisResult` | 各 skill 分析结果 + `input_context` |
| `stock_daily_price` | `StockDailyPrice` | 日线 OHLCV（UNIQUE: code+date） |
| `stock_market_snapshot` | `StockMarketSnapshot` | 估值快照（UNIQUE: code+date） |
| `company_profile` | `CompanyProfile` | 公司业务信息（每股票一行） |
| `company_business_segment` | `CompanyBusinessSegment` | 主营构成明细（按产品/行业/地区） |

前 6 张三表走 `_STATEMENT_REGISTRY`（`register_statement`），其余为独立 repo，
读取一律走 `src/db/repository/`，不要直连 `db_connector.filter_records`。

## 季报解析

- 季报/半年报与年报**共用同一套解析引擎**（`PDFChapterExtractor` 的表格引擎 +
  `save_tables_to_db` 落库路径），只在三处有差异：报告元信息解析、下载器、
  季报 KPI 表抽取。
- 合并三表**存同一张表**，用 `report_period`（Q1/H1/Q3/FY）区分。
- 季报（Q1/Q3）无母公司三表；半年报（H1）结构与年报相同，六表齐全。
- 详见 [docs/财报三表索引.md](docs/财报三表索引.md) 的「报告期间口径」。

### ⚠️ 报告期间口径：`report_period` 是累计窗口，不是单季

`report_period` 描述该行数据覆盖的**累计区间**：

| `report_period` | 覆盖窗口 | 单季 |
| --- | --- | --- |
| `Q1`            | 1-3 月   | 是   |
| `H1`            | 1-6 月   | 否   |
| `Q3`            | 1-9 月   | 否   |
| `FY`            | 1-12 月  | 否   |

**用 `report_period="Q3"` 取到的利润表 / 现金流量表，是 1-9 月累计数，
不是 7-9 月单季数。** 资产负债表不受影响（资产负债表本来就是时点数）。

要单季数据，两条路：

1. **差分派生**（需相邻两份报告都在库）：
   `Q2 = H1 - Q1`、`Q3单季 = Q3 - H1`、`Q4单季 = FY - Q3`
2. **直接读 KPI 表的 `CURRENT` 行**（推荐，无需派生）：
   `quarterly_financial_metrics` 的 `scope='CURRENT'` 存的就是季报
   「本报告期」列 —— Q1 是 1-3 月、H1 是 1-6 月、**Q3 是 7-9 月（单季）**。
   同一张表里 `scope='YTD'` 才是 1-9 月累计（仅三季报有）。

   ```python
   from src.db import ReportKey, StatementRepository
   repo = StatementRepository(get_db())
   q = repo.get_quarterly_metrics(
       ReportKey(stock_code="600285", year=2025, period="Q3")
   )
   q["CURRENT"]["operating_revenue"]   # 942,156,123.36 → 7-9 月单季
   q["YTD"]["operating_revenue"]       # 3,041,361,639.17 → 1-9 月累计
   ```

做同比/环比、算单季增速时务必先确认口径，否则会把 9 个月当 3 个月用。

## 分红事件与公告解析

分红数据来自巨潮「权益分派」公告（`src/tools/download_cninfo_reports.py`），有三个容易
**静默算错**的地方，改动时务必连带检查：

1. 股本事件由股票代码、事件日期、事件类型和分配性质共同标识，利润归属年用于报表查询。
   同一年可以有多笔分配，类型包括 `annual`、`interim`、`q1`、`q2` 和 `q3`。
2. **只认真正的分配公告** —— 巨潮全文搜「权益分派」会带回「调整回购价格上限」「暂停转股
   提示」「法律意见书」等辅助公告，误识别会污染分红记录。判据见 `_is_distribution_announcement()`：标题须含
   「实施公告」/「实施的公告」。
3. **分红总额句式要全** —— 公告里写「现金分红总额为 X 元」「现金分红总额X 元」（中间没有
   「为」，大华股份 002236 全部 6 份公告都是后一种写法）。抽不出总额就会退回
   「每 10 股 × 年末总股本」反推，分子口径与公告不一致。

另外：分红事件按**分配所属的年报年度**归期（`report_period` 恒为 FY），不按公告发布年；
年度分配通常在次年公告实施。详见 [docs/分红事件解析.md](docs/分红事件解析.md)。

## 核心工作流

主图（`src/graph/graph.py` 的 `create_financial_agent_graph`）实现以下流程：

1. **check_data_availability** → 检查数据库中是否存在历史数据
2. **fetch_capital_changes** → 拉取股本变动事件（分红/送股/转增/配股），幂等 + fail-soft
3. **条件路由** → 如无数据：parse_pdf → extract_financial_data → save_to_database
4. **并行分析** → `run_cyclical_analysis` 与 `run_fundamental_analysis`
5. **汇总** → `run_summary` 合并分析结果并生成综合 Markdown 报告 → END

四个分析 skill（cyclical / dividend / fundamental / summary）都通过
`src.skills.run_skill(name, state, llm)` 统一分发，图里不再有各自的 agent 文件。

> **dividend 不在主图里**：红利分析走 `main.py run` / `main.py analyze` 流水线直接调
> `src.skills.dividend.dividend_skill.run()`；另一条路径是 `FinancialAgentsGraph`
> （意图分类图），它会按 `stock_types` 分发到 `analysis_cyclical` /
> `analysis_dividend` / `analysis_fundamental`，再汇聚到 `aggregate`。

`FinancialAgentsGraph` 类（`src/graph/graph.py`）提供高级接口：

```python
from src.graph import FinancialAgentsGraph

agent = FinancialAgentsGraph(llm=your_llm)
result = agent.propagate(
    company_name="某公司",
    company_short_name="某公司",
    business_scope="房地产开发、经营",
    stock_code="000423",
    report_year=2024,
    report_period="FY",   # Q1 / H1 / Q3 / FY
)
```
