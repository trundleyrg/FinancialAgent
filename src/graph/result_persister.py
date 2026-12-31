"""
分析结果持久化模块

从 jsonl 文件中提取各 Agent 的分析结果，拼接成完整报告并保存为 Markdown 文档
"""
import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, List, Optional

from src.tools.valuation_scenarios import render_valuation


def load_trace_from_jsonl(jsonl_path: str) -> List[Dict[str, Any]]:
    """从 jsonl 文件加载对话追踪记录"""
    entries = []
    with open(jsonl_path, 'r', encoding='utf-8') as f:
        for line in f:
            entries.append(json.loads(line))
    return entries


def extract_analysis_results(entries: List[Dict[str, Any]]) -> Dict[str, Any]:
    """从追踪记录中提取各 Agent 的分析结果"""
    results = {
        "session_info": {},
        "classification": {},
        "cyclical_analysis": None,
        "fundamental_analysis": None,
        "summary": None
    }

    for entry in entries:
        event_type = entry.get("event_type")
        data = entry.get("data", {})
        node_name = entry.get("node_name")

        if event_type == "session_start":
            results["session_info"] = dict(data)
        elif event_type == "state_initialized":
            for field in ("stock_code", "report_year", "report_period"):
                if data.get(field):
                    results["session_info"][field] = data[field]
        elif event_type == "node_output":
            if node_name == "intent_classification":
                results["classification"] = data
            for field in ("cyclical_analysis", "dividend_analysis", "fundamental_analysis", "summary"):
                if field in data:
                    results[field] = data[field]
            # 新格式追踪里未执行红利节点时，也不能回读历史报告。
            results.setdefault("dividend_analysis", None)
        elif event_type in ("classification_result", "intent_classification"):
            results["classification"] = data
        elif event_type == "analysis_result":
            if node_name in ("run_cyclical_analysis", "analysis_cyclical"):
                results["cyclical_analysis"] = data
            elif node_name in ("run_dividend_analysis", "analysis_dividend"):
                results["dividend_analysis"] = data
            elif node_name in ("run_fundamental_analysis", "analysis_fundamental"):
                results["fundamental_analysis"] = data
        elif event_type == "summary_result":
            results["summary"] = data

    return results


def _extract_section(text: str, heading: str) -> str:
    """取 `## <heading>` 到下一个 `## ` 之间的正文;没有该段返回 ""。"""
    m = re.search(
        rf"^## {re.escape(heading)}\s*\n(.*?)(?=^## |\Z)",
        text, re.DOTALL | re.MULTILINE,
    )
    return m.group(1) if m else ""


def _extract_subsection(section: str, heading: str) -> str:
    """取 `### <heading>` 到下一个 `### ` / `## ` 之间的正文;没有返回 ""。"""
    m = re.search(
        rf"^### {re.escape(heading)}\s*\n(.*?)(?=^### |^## |\Z)",
        section, re.DOTALL | re.MULTILINE,
    )
    return m.group(1) if m else ""


def _extract_first_table(section: str) -> str:
    """取 section 里第一块连续 `|` 开头的行(markdown 表格),没有返回 ""。"""
    table_lines: list[str] = []
    for line in section.splitlines():
        if line.startswith("|"):
            table_lines.append(line)
        elif table_lines:
            break
    return "\n".join(table_lines)


def _parse_kv_table(table_md: str) -> Dict[str, str]:
    """「| 指标 | 数值 |」两列表 → dict;跳过表头与分隔行。"""
    out: Dict[str, str] = {}
    for name, value in re.findall(r"\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|", table_md):
        n, v = name.strip(), value.strip()
        if not n or not v or "---" in n or "---" in v:
            continue
        if n in ("指标", "数值"):
            continue
        out[n] = v
    return out


def _parse_bullets(section: str) -> List[str]:
    """`- xxx` / `- **xxx**` + 缩进的 `  - 依据:yyy` → 文本列表。

    「依据」行并入上一条(渲染成 `结论(依据:...)`),与 dividend 报告的
    优势 / 劣势格式对应。占位项「暂无」会被丢掉。
    """
    items: List[str] = []
    for raw in section.splitlines():
        line = raw.strip()
        if not line.startswith("- "):
            continue
        body = line[2:].strip().strip("*").strip()
        if body == "暂无":
            continue
        if raw.startswith("  - ") and items and body.startswith("依据:"):
            items[-1] = f"{items[-1]}({body})"
        else:
            items.append(body)
    return items


def _kv_rows(d: Dict[str, str]) -> str:
    """指标 dict → markdown 表格数据行(表头由调用方补);空 dict 给 N/A 占位。"""
    if not d:
        return "| 数值 | N/A |"
    return "\n".join(f"| {k} | {v} |" for k, v in d.items())


def _bullet_list(items: List[str]) -> str:
    """字符串列表 → markdown bullets;空列表给「- 暂无」。"""
    return "\n".join(f"- {i}" for i in items) if items else "- 暂无"


def load_dividend_data(memory_dir: str | Path, *, session=None) -> Optional[Dict[str, Any]]:
    """从 memory_dir 里读最新的 `分析报告_分红_*.md`,提取事实指标 + 优劣判断。

    返回 dict:
        {
            "source_md_name": str,
            "dividend_summary": dict,      # 一、分红持续性 → 汇总(指标 → 数值)
            "dividend_by_year_md": str,     # 一、分红持续性 → 逐年数据(完整表格)
            "operating_summary": dict,      # 二、经营稳定性 → 汇总
            "strengths": list[str],         # 三、优势(依据已并入)
            "weaknesses": list[str],        # 四、劣势
            "watch_items": list[str],       # 五、风险与关注点
        }
        或 None(没找到 dividend md 时)

    这是主报告整合 dividend 分析的桥梁。dividend skill 的报告**不含评分 / 评级**
    (评级由 summary skill 在「综合投资建议」里给),所以这里也不再提取评级。
    """
    memory_dir = Path(memory_dir)
    if not memory_dir.is_dir():
        return None

    md_files = sorted(memory_dir.glob("分析报告_分红_*.md"))
    session = session or {}
    for candidate in reversed(md_files):
        key = candidate.stem.rsplit("_", 2)
        if len(key) != 3:
            continue
        if session.get("stock_code") and key[-2] != str(session["stock_code"]):
            continue
        if session.get("report_year") and key[-1] != str(session["report_year"]):
            continue
        if session.get("report_period"):
            text = candidate.read_text(encoding="utf-8")
            if f"{key[-1]}年 {session['report_period']}" not in text.split("---", 1)[0]:
                continue
        return _read_dividend_report(candidate)
    return None


def _read_dividend_report(latest: Path) -> dict:
    text = latest.read_text(encoding="utf-8")

    sec_dividend = _extract_section(text, "一、分红持续性")
    sec_operating = _extract_section(text, "二、经营稳定性")

    return {
        "source_md_name": latest.name,
        "growth_md": _extract_subsection(sec_dividend, "分红成长质量").strip().removesuffix("---").rstrip(),
        "dividend_summary": _parse_kv_table(
            _extract_first_table(_extract_subsection(sec_dividend, "汇总"))
        ),
        "dividend_by_year_md": _extract_first_table(
            _extract_subsection(sec_dividend, "逐年数据")
        ),
        "operating_summary": _parse_kv_table(
            _extract_first_table(_extract_subsection(sec_operating, "汇总"))
        ),
        "strengths": _parse_bullets(_extract_section(text, "三、优势")),
        "weaknesses": _parse_bullets(_extract_section(text, "四、劣势")),
        "watch_items": _parse_bullets(_extract_section(text, "五、风险与关注点")),
    }


def _render_evidence(evidence: dict) -> str:
    if not evidence:
        return ""
    from src.config import YI
    from src.skills.summary.summary_evidence import NAMES

    lines = ["### 补充财报分析", ""]
    rows = evidence["records"]
    if rows:
        first = rows[0]
        lines.extend([
            f"{first['stock_code']} · {first['year']} {first['report_period']}，金额单位为亿元。",
            "", "| 分析 | 口径 | 指标 | 数值 | 来源字段 |", "| --- | --- | --- | ---: | --- |",
        ])
    for row in rows:
        value = row["value"]
        if value is None:
            text = row["status"]
        elif isinstance(value, bool):
            text = "是" if value else "否"
        elif row["unit"] == "元":
            text = f"{value / YI:.6g}"
        else:
            text = f"{value}{row['unit']}"
        sources = "、".join(
            f"{src['table']}.{src['field']}" + (f" ({src['period']})" if "period" in src else "")
            + (f" ({src['scope']})" if "scope" in src else "") for src in row["sources"]
        )
        names = "、".join(NAMES[name] for name in row["skills"])
        lines.append(f"| {names} | {row['scope']} | {row['label']} | {text} | {sources} |")
    lines.append("")
    lines.extend(f"- {NAMES.get(name, name)}因以下原因留空，{reason}" for name, reason in evidence["errors"].items())
    return "\n".join(lines)


def build_markdown_report(
    results: Dict[str, Any],
    memory_dir: str | Path | None = None,
) -> str:
    """将分析结果拼接成 Markdown 报告

    Args:
        results: extract_analysis_results 返回的 dict
        memory_dir: 用于查找 `分析报告_分红_*.md` 等子产物,
            找到则嵌入「红利股分析」section;None 或没找到则跳过该 section。
    """
    session = results.get("session_info", {})
    classification = results.get("classification", {})
    cyclical = results.get("cyclical_analysis") or {}
    fundamental = results.get("fundamental_analysis") or {}
    summary = results.get("summary") or {}
    growth = fundamental.get("growth") or {}

    def growth_display(key):
        value = growth.get(key)
        return f"{value}%" if value is not None else growth.get(key + "_reason") or "N/A"

    gaps = "\n".join(f"> {name} 分析未完成，{error}" for name, error in
                     (summary.get("analysis_errors") or {}).items())
    rating = summary.get("combined_rating") or summary.get("final_rating", "N/A")
    highlights = _bullet_list(summary.get("key_strengths") or summary.get("key_highlights", []))
    risks = _bullet_list(summary.get("key_risks") or summary.get("risk_factors", []))
    suggestion = summary.get("recommendation") or summary.get("investment_suggestion", "暂无投资建议")

    current = results.get("dividend_analysis") or {}
    if "facts" in current:
        from src.skills.dividend.dividend_report import dividend_report_sections

        dividend = dividend_report_sections(current)
    elif "dividend_analysis" in results:
        path = current.get("report_path")
        dividend = _read_dividend_report(Path(path)) if path and Path(path).is_file() else None
    else:
        dividend = load_dividend_data(memory_dir, session=session) if memory_dir else None

    # 时间戳
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    md = f"""# {session.get('company', '未知公司')} ({session.get('stock_code', '未知代码')}) 投资分析报告

> 生成时间: {timestamp}
{gaps}
> 报告期: {fundamental.get('report_year') or session.get('report_year', '未知年份')} {fundamental.get('report_period') or session.get('report_period') or ''}

---

## 一、公司概况与股票分类

### 1.1 公司信息

- **公司名称**: {session.get('company', '未知')}
- **股票代码**: {session.get('stock_code', '未知')}
- **报告年份**: {session.get('report_year', '未知')}

### 1.2 股票类型分类

基于公司经营范围关键词匹配，分类结果为：

{chr(10).join([f'- **{st}**' for st in classification.get('stock_types', [])]) or '- 未分类'}

---

## 二、周期股分析

### 2.1 周期定位与关键指标

| 指标 | 数值 | 说明 |
|------|------|------|
| 周期位置 | {cyclical.get('cycle_position', 'N/A')} | 当前所处经济周期阶段 |
| 产能利用率 | {cyclical.get('capacity_utilization', 'N/A')} | 产能利用情况 |
| 存货周转天数 | {cyclical.get('inventory_turnover_days', 'N/A')} | 库存管理效率 |
| CAPEX 强度 | {cyclical.get('capex_intensity', 'N/A')} | 资本支出强度 |
| 现金流健康度 | {cyclical.get('cash_flow_health', 'N/A')}/100 | 综合评分 |
| PB 市净率 | {cyclical.get('pb_ratio', 'N/A')} | 估值指标 |
| CAPE | {cyclical.get('cape_ratio', 'N/A')} | 周期调整市盈率 |

### 2.2 风险因素

{chr(10).join([f'- {risk}' for risk in cyclical.get('risk_factors', [])]) or '- 暂无'}

### 2.3 分析结论

**投资评级: {cyclical.get('investment_rating', 'N/A')}**

{cyclical.get('reasoning', '暂无分析理由')}

---

## 三、基本面分析

### 3.1 盈利能力

| 指标 | 数值 | 评价 |
|------|------|------|
| 毛利率 | {fundamental.get('profitability', {}).get('gross_margin', 'N/A')}% | {fundamental.get('profitability', {}).get('analysis', '')} |
| 净利率 | {fundamental.get('profitability', {}).get('net_margin', 'N/A')}% | - |
| ROE | {fundamental.get('profitability', {}).get('roe', 'N/A')}% | - |
| ROA | {fundamental.get('profitability', {}).get('roa', 'N/A')}% | - |

### 3.2 流动性指标

| 指标 | 数值 | 评价 |
|------|------|------|
| 流动比率 | {fundamental.get('liquidity', {}).get('current_ratio', 'N/A')} | {fundamental.get('liquidity', {}).get('analysis', '')} |
| 速动比率 | {fundamental.get('liquidity', {}).get('quick_ratio', 'N/A')} | - |
| 现金比率 | {fundamental.get('liquidity', {}).get('cash_ratio', 'N/A')} | - |

### 3.3 偿债能力

| 指标 | 数值 | 评价 |
|------|------|------|
| 资产负债率 | {fundamental.get('solvency', {}).get('debt_to_asset', 'N/A')}% | {fundamental.get('solvency', {}).get('analysis', '')} |
| 产权比率 | {fundamental.get('solvency', {}).get('debt_to_equity', 'N/A')} | - |
| 利息保障倍数 | {fundamental.get('solvency', {}).get('interest_coverage', 'N/A')}x | - |

### 3.4 成长性

| 指标 | 数值 | 评价 |
|------|------|------|
| 营收增长率 | {growth_display('revenue_growth')} | {fundamental.get('growth', {}).get('analysis', '')} |
| 净利润增长率 | {growth_display('profit_growth')} | - |

### 3.5 运营效率

| 指标 | 数值 | 评价 |
|------|------|------|
| 资产周转率 | {fundamental.get('efficiency', {}).get('asset_turnover', 'N/A')} | {fundamental.get('efficiency', {}).get('analysis', '')} |
| 存货周转天数 | {fundamental.get('efficiency', {}).get('inventory_turnover_days', 'N/A')} | - |

{render_valuation(fundamental["price_targets"]) if fundamental.get("price_targets") else ""}

{_render_evidence(summary.get("analysis_evidence"))}

### 3.7 分析结论

**投资评级: {fundamental.get('investment_rating', 'N/A')}**

{fundamental.get('reasoning', '暂无分析理由')}

---
"""
    # ── 四、红利股分析(可选,依赖 memory_dir 下有没有 dividend 报告) ──
    dividend_section = ""
    tail = ""
    if dividend and (
        dividend.get("dividend_summary")
        or dividend.get("dividend_by_year_md")
        or dividend.get("operating_summary")
        or dividend.get("watch_items")
        or dividend.get("strengths")
        or dividend.get("weaknesses")
    ):
        div_source = dividend.get("source_md_name", "")
        div_summary = dividend.get("dividend_summary") or {}
        div_by_year = dividend.get("dividend_by_year_md") or ""
        ops_summary = dividend.get("operating_summary") or {}
        strengths = dividend.get("strengths") or []
        weaknesses = dividend.get("weaknesses") or []
        watch_items = dividend.get("watch_items") or []

        by_year_block = (
            f"#### 逐年数据\n\n{div_by_year}\n\n" if div_by_year else ""
        )

        growth_md = dividend.get("growth_md")
        if growth_md:
            by_year_block += f"#### 分红成长质量\n\n{growth_md}\n\n"

        dividend_section = f"""## 四、红利股分析

> 数据来源: `{div_source}`(由 dividend skill 独立生成,本报告汇总展示)
> 本节只汇总事实指标与优劣判断,**不含评分 / 评级**;评级见「综合投资建议」。

### 4.1 分红持续性

| 指标 | 数值 |
|------|------|
{_kv_rows(div_summary)}

{by_year_block}### 4.2 经营稳定性

| 指标 | 数值 |
|------|------|
{_kv_rows(ops_summary)}

### 4.3 优势

{_bullet_list(strengths)}

### 4.4 劣势

{_bullet_list(weaknesses)}

### 4.5 风险与关注点

{_bullet_list(watch_items)}

---
"""

    # 综合投资建议 + 分析方法说明(编号随 dividend 是否存在而平移)
    if dividend_section:
        tail = f"""## 五、综合投资建议

### 5.1 最终评级

**{rating}**

### 5.2 核心亮点

{highlights}

### 5.3 风险提示

{risks}

### 5.4 投资建议

{suggestion}

---

## 六、分析方法说明

本报告由 **FinancialAgent** 智能投研系统生成，采用以下分析方法：

1. **股票类型分类**: 基于公司经营范围关键词匹配，识别股票类型（周期股、红利股、基本面）
2. **周期股分析**: 评估行业周期位置、产能利用率、现金流健康度、PB/CAPE 估值
3. **基本面分析**: 多维度财务指标分析（盈利、流动性、偿债、成长、效率）
4. **红利股分析**: 分红历史、连续年限、股息率与分红率、自由现金流覆盖率
5. **综合汇总**: 基于多维度分析给出最终投资建议

---
"""
    else:
        tail = f"""## 四、综合投资建议

### 4.1 最终评级

**{rating}**

### 4.2 核心亮点

{highlights}

### 4.3 风险提示

{risks}

### 4.4 投资建议

{suggestion}

---

## 五、分析方法说明

本报告由 **FinancialAgent** 智能投研系统生成，采用以下分析方法：

1. **股票类型分类**: 基于公司经营范围关键词匹配，识别股票类型（周期股、红利股、基本面）
2. **周期股分析**: 评估行业周期位置、产能利用率、现金流健康度、PB/CAPE 估值
3. **基本面分析**: 多维度财务指标分析（盈利、流动性、偿债、成长、效率）
4. **综合汇总**: 基于多维度分析给出最终投资建议

---
"""

    md += dividend_section + tail + "\n> 本报告仅供参考，不构成投资建议。投资有风险，决策需谨慎。\n"
    return md


def save_analysis_report(
    jsonl_path: str,
    output_dir: Optional[str] = None,
    company_name: Optional[str] = None,
    stock_code: Optional[str] = None
) -> str:
    """保存分析报告到文件

    Args:
        jsonl_path: jsonl 文件路径
        output_dir: 输出目录，默认与 jsonl 同目录
        company_name: 公司名称（用于输出文件名）
        stock_code: 股票代码（用于输出文件名）

    Returns:
        保存的 Markdown 文件路径
    """
    # 加载追踪记录
    entries = load_trace_from_jsonl(jsonl_path)

    # 提取分析结果
    results = extract_analysis_results(entries)

    # 获取公司信息
    session = results.get("session_info", {})
    company = company_name or session.get("company", "未知公司")
    code = stock_code or session.get("stock_code", "000000")

    # 确定输出目录
    if output_dir is None:
        output_dir = os.path.dirname(jsonl_path)

    # 生成文件名
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"分析报告_{company}_{code}_{timestamp}.md"
    output_path = os.path.join(output_dir, filename)

    # 构建并保存报告(memory_dir = jsonl 同目录,用于查找 `分析报告_分红_*.md`)
    md_content = build_markdown_report(results, memory_dir=output_dir)

    with open(output_path, 'w', encoding='utf-8') as f:
        f.write(md_content)

    return output_path


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print("用法: python -m src.graph.result_persister <langgraph_trace.jsonl>")
        sys.exit(1)
    jsonl_path = sys.argv[1]
    output_path = save_analysis_report(jsonl_path)
    print(f"分析报告已保存到: {output_path}")