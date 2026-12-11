"""
东阿阿胶 000423 分红 skill 测试脚本
- 用近 5 年数据(2020-2024)运行 dividend skill
- 输出到 data/000423/memory/
"""
import os
import sys
import json
import logging
from pathlib import Path

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from dotenv import load_dotenv
load_dotenv(project_root / ".env")

# 设置趋势窗口为 5 年
os.environ["DIVIDEND_TREND_YEARS"] = "5"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger("TestDividend")

from src.utils.llm_client import AIClient
from src.skills.dividend.dividend_skill import run as run_dividend_skill


def main():
    # DB 中实际存储的全称是「东阿阿胶股份有限公司」
    company_full = "东阿阿胶股份有限公司"
    company_short = "东阿阿胶"
    stock_code = "000423"
    report_year = 2024
    report_period = "FY"

    print("=" * 60)
    print(f"测试分红 skill: {company_short} ({stock_code})")
    print(f"报告期: {report_year} {report_period}")
    print(f"趋势窗口: 近 5 年 (2020-2024)")
    print("=" * 60)

    # 1. 初始化 LLM
    print("\n[1] 初始化 LLM...")
    ai_client = AIClient({"TEMPERATURE": 0.7, "MAX_TOKENS": 16384})
    valid, err = ai_client.validate_config()
    if not valid:
        print(f"LLM 配置无效: {err}")
        return
    llm = ai_client.llm
    print(f"  模型: {ai_client.get_model_name()}")

    # 2. 构造 state
    print("\n[2] 构造 state...")
    state = {
        "company_name": company_full,          # 用 DB 存储的全名(供 db_tools 查询)
        "company_short_name": company_short,   # 短名(用于报告标题)
        "stock_code": stock_code,
        "business_scope": "阿胶及阿胶系列产品、其他保健品、药用辅料、包装材料",
        "report_year": report_year,
        "report_period": report_period,
        "stock_types": ["dividend"],
    }
    print(f"  state keys: {list(state.keys())}")

    # 3. 运行 dividend skill
    print("\n[3] 运行 dividend skill (trend_years=5)...")
    delta = run_dividend_skill(state, llm=llm, trend_years=5)

    print("\n[4] skill 返回结果:")
    if "error_msg" in delta:
        print(f"  ❌ 错误: {delta['error_msg']}")
        return 1

    dividend_analysis = delta.get("dividend_analysis")
    if not dividend_analysis:
        print("  ❌ dividend_analysis 为空")
        return 1

    print(f"  概述: {dividend_analysis.get('summary')}")
    print(f"  股息率: {dividend_analysis.get('dividend_yield')}")
    print(f"  分红率: {dividend_analysis.get('payout_ratio')}")
    print(f"  现金流覆盖率: {dividend_analysis.get('cash_flow_coverage')}")
    print(f"  连续分红年限: {dividend_analysis.get('dividend_stability_years')}")

    # 优势 / 劣势(每条带依据;本 skill 不产出评分 / 评级)
    for label, key in (("优势", "strengths"), ("劣势", "weaknesses")):
        items = dividend_analysis.get(key) or []
        print(f"\n  {label}({len(items)} 条):")
        for it in items:
            if isinstance(it, dict):
                print(f"    - {it.get('point')}")
                print(f"      依据: {it.get('evidence')}")
            else:
                print(f"    - {it}")

    # 关注点
    watch = dividend_analysis.get("watch_items")
    if watch:
        print(f"\n  风险与关注点:")
        for r in watch:
            print(f"    - {r}")

    # 估值指标(附录,不参与优劣判断)
    val = dividend_analysis.get("valuation", {})
    if val:
        print(f"\n  估值指标: PE={val.get('pe_ratio')}, PB={val.get('pb_ratio')}")

    # 4. 检查产物
    print("\n[5] 检查产物文件...")
    memory_dir = project_root / "data" / stock_code / "memory"
    print(f"  memory 目录: {memory_dir}")

    md_files = sorted(memory_dir.glob("分析报告_分红_*.md"))
    print(f"  分红 markdown 文件: {len(md_files)} 个")
    for f in md_files:
        print(f"    - {f.name} ({f.stat().st_size} bytes)")

    chart_files = sorted(memory_dir.glob("charts/*.png"))
    print(f"  趋势图文件: {len(chart_files)} 个")
    for f in chart_files:
        print(f"    - {f.name}")

    csv_files = sorted(memory_dir.glob("charts/*.csv"))
    print(f"  趋势表文件: {len(csv_files)} 个")
    for f in csv_files:
        print(f"    - {f.name}")

    # 5. 打印最新生成的 markdown 内容
    if md_files:
        latest_md = md_files[-1]
        print(f"\n[6] 最新分红 markdown 报告内容预览: {latest_md.name}")
        print("=" * 60)
        content = latest_md.read_text(encoding="utf-8")
        print(content[:3000])
        if len(content) > 3000:
            print(f"\n... (剩余 {len(content)-3000} 字符省略)")
        print("=" * 60)

    # 6. 打印趋势表
    if csv_files:
        latest_csv = csv_files[-1]
        print(f"\n[7] 趋势表内容: {latest_csv.name}")
        print("=" * 60)
        print(latest_csv.read_text(encoding="utf-8"))
        print("=" * 60)

    print("\n✅ 测试完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())