# 维护与冒烟脚本

- 使用 `python scripts/quick_dividend_smoke.py <股票代码> [年份] --no-llm` 运行本地数据冒烟测试。省略 `--no-llm` 会调用配置的模型。分析结果按正常流程保存，历史记录保留。
- `quick_dividend_smoke_5y.py` 接收相同参数，默认使用五年趋势窗口。
- `backfill_share_structure_000423.py` 只适用于东阿阿胶 2020–2024 年的已核对股本。默认打印拟回填的值，指定 `--apply` 才写入当前配置的数据库。
- `python script/verify_parent_company.py <股票代码>` 对比该股票各期 PDF 与数据库中的母公司报表。可用 `--pdf-dir` 和 `--output` 指定输入和输出。
- 使用 `python script/fetch_quarterly_fixtures.py <股票代码> <年份> [年份 ...]` 下载季报测试夹具。
