# 项目协作约定

## Git 提交信息

后续提交使用 `type(scope): 中文摘要` 格式。根据改动选择类型和模块范围，例如 `fix(dividend)`。审计编号可写在提交正文中。

```text
fix(dividend): 分红事件归年按公告标题 + 分子用公告「现金分红总额」
```

此约定只适用于新增提交，已有提交保持原样。

## 功能开发与推送

功能开发完成并验证后，直接将本次功能相关改动提交到本地 Git，无需再次确认。不要执行 `git push`，由用户审核确认后手动推送。

## 分析流程与 Skill 维护

- 统一工作流定义在 `src/graph/graph.py` 的 `create_financial_agent_graph()`。调整节点或路由时在这里维护，验证 `compile_graph().invoke()` 和 `FinancialAgentsGraph.propagate()` 两种入口。
- 周期和基本面默认执行。红利自动分派按股票代码查询归属 `report_year - 1` 的现金分红，沿用公告的利润归属年。独立 CLI 的 `analyze` 和 `cyclical` 直接运行对应 Skill。
- 盈利质量、成长质量和资本配置通过 `optional_skills` 启用。核对依赖顺序及结果字段时参考 `src/graph/optional_analysis.py` 和 `src/graph/state.py`。
- 分红成长指标、释义与质量判断由代码计算并通过模板渲染。调整 CAGR 时保留开头主表与逐年表的字段，检查固定期限是否按实际年数计算，以及报告是否区分缺失数据和停发。

## 缓存与验证

- 中间计算复用 `src/db/repository/calculation_cache.py`。将影响结果的数据和配置纳入缓存输入。修改公式或输出结构时递增对应计算项的版本。
- 默认数据库为 DuckDB。涉及数据库改动时，在本地 Conda `agent` 环境运行相关测试，使用临时数据库或本地库的临时副本。修改 SQL 时核对 PostgreSQL 兼容性。
- 更新流程、报表或缓存行为后同步维护 README 和对应架构文档。`docs/code_audit_issues.md`、`docs/analysis_skill_plan.md` 和 `docs/project_structure_review.md` 用于本地跟踪，提交时排除。
