---
name: capital
description: 资本配置分析，按年度列示合并资金来源与用途、分红公告、股本事件和后续经营现金流
---

# 资本配置分析

调用 `run_skill("capital", state, llm=None)`，提供 stock_code 或 company_name、report_year 和 FY。可用 trend_years 设置窗口。结果在 capital_analysis 中，包含年度明细 rows 和 Markdown 表格 report。

- 原始金额单位为元。资金表列示主要项目，保留净额正负号。缺失金额显示为「缺」，零值保留。
- 分红公告按利润归属年逐笔展示，附支付日期。合并现金流中的股利、利润或利息支付保持原口径。两列不可相加。
- 可选传入 state["buyback_disclosures"]，每年一条独立披露的全年实际回购支付，格式为 {"stock_code": "000001", "report_year": 2024, "amount": 10000, "source": "公告编号或链接"} 的列表。多条同年记录需核对，禁止直接加总。
- 投入强度为购建长期资产支付额占正营业收入的比例。仅对照窗口内相邻下一年的经营现金流，项目投产和开支性质需要另查披露。
