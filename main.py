"""
FinancialAgent 统一入口

支持完整流程:
  1. download  — 从巨潮资讯网下载指定股票的年度报告 PDF
  2. parse     — 用 PDFChapterExtractor 提取主要财务表格
  3. persist   — 写入 DuckDB(consolidated_balance_sheet / income_statement / cash_flow_statement / share_structure)
  4. 分红事件   — 巨潮搜「权益分派」公告 + 解析 PDF 派息额 + 入库 capital_change_events
  5. dividend  — 跑红利股分析,产出 markdown 报告 + CSV 趋势 + 负债结构图

`run` 的完整流水线:download → parse/persist → 分红事件刷新 → analyze
(分红事件是 dividend skill 算「连续分红年限」「分红率」的唯一数据源,
 漏掉会静默降级而不报错,所以由 pipeline 自动触发;仍可用独立命令单独重跑。)

命令:
  python main.py download <code> [year ...]       只下载年报
  python main.py parse <pdf_path>                  只解析(年报/季报都支持,期间从 PDF 推断)
  python main.py analyze <code> [year]            跑红利分析(假设已入库)
  python main.py cyclical <code> [year]           跑周期股分析(假设数据已入库)
  python main.py run <code> [year ...]            完整流程 download→parse→分红→analyze
  python main.py dividend <code> [year ...]        只刷新分红派息公告(可独立重跑)
  python main.py qdownload <code> [year ...]      只下载季报(Q1/H1/Q3)
  python main.py qrun <code> [year ...]            季报完整流程 download→parse
  python main.py batch <file>                     批量处理(file 每行: code year)

默认参数:
  code = 600285    羚锐制药
  year = 2024
"""
from __future__ import annotations

import os
import re
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

from src.db.db_connector import get_db, save_tables_to_db
from src.skills.dividend.dividend_skill import run as run_dividend_skill
from src.tools.chapter_extractor import PDFChapterExtractor
from src.tools.report_period import select_analysis_period
from src.tools.download_cninfo_reports import CNInfoReportDownloader
from src.utils.llm_client import AIClient
from src.utils.logger import main_logger

# 默认 demo 数据(以 600285 羚锐制药 2024 年报为参考流程)
DEFAULT_CODE = "600285"
DEFAULT_YEAR = 2024

# 非年报的报告类型(季报/半年报)。年报文件名为 `{简称}_{代码}_{年}.pdf`,
# 季报/半年报带周期后缀 `{简称}_{代码}_{年}{Q1|H1|Q3}.pdf`。
PERIODIC_PERIODS = ("Q1", "H1", "Q3")


def period_suffix(period: str) -> str:
    """文件名的周期后缀。年报无后缀,季报/半年报用 Q1/H1/Q3。"""
    return "" if period == "FY" else period


def list_local_report_pdfs(stock_code: str, periods) -> list[Path]:
    """列出本地已有的指定类型报告 PDF。

    用严格正则区分年报与季报 —— 宽泛的 glob 会把 `..._2025Q1.pdf`
    当成 2025 年年报,导致重复下载。
    """
    pdf_dir = Path("data") / stock_code
    if not pdf_dir.is_dir():
        return []
    out = []
    for p in sorted(pdf_dir.glob(f"*_{stock_code}_*.pdf")):
        for period in periods:
            suffix = period_suffix(period)
            pattern = rf"{re.escape(stock_code)}_(\d{{4}}){re.escape(suffix)}\.pdf$"
            if re.search(pattern, p.name):
                out.append(p)
                break
    return out


def download_annual_reports(stock_code: str, years: list[int]) -> list[Path]:
    """Step 1:从巨潮下载年报 PDF,保存到 data/{stock_code}/。

    返回已成功下载的 PDF 路径列表(本地已有的也一并返回)。
    """
    main_logger.info("=" * 70)
    main_logger.info("Step 1 / Download annual reports")
    main_logger.info("=" * 70)
    main_logger.info("stock=%s, years=%s", stock_code, years)

    local_pdfs = list_local_report_pdfs(stock_code, ("FY",))
    expected_years = set(years)
    local_years = set()
    for p in local_pdfs:
        m = re.search(rf"{re.escape(stock_code)}_(\d{{4}})\.pdf$", p.name)
        if m:
            local_years.add(int(m.group(1)))
    need_download = sorted(expected_years - local_years)
    main_logger.info("本地已有: %s, 还需下载: %s", sorted(local_years), need_download)

    if need_download:
        downloader = CNInfoReportDownloader()
        try:
            downloader.download_reports(stock_code, need_download, periods=["FY"])
        except Exception as exc:
            main_logger.warning("下载流程异常(可能网络问题):%s", exc)

    # 列出最终 PDF(本地 + 刚下载的)
    pdfs = list_local_report_pdfs(stock_code, ("FY",))
    main_logger.info("下载/本地共 %d 份 PDF: %s", len(pdfs), [p.name for p in pdfs])
    return pdfs


def download_periodic_reports(
    stock_code: str, years: list[int], periods=PERIODIC_PERIODS,
) -> list[Path]:
    """下载季报/半年报 PDF(Q1/H1/Q3),保存到 data/{stock_code}/。

    季报在**报告当年**发布(Q1→4月、H1→8月、Q3→10月),与年报的
    "次年发布"不同,故走独立的下载入口。
    """
    main_logger.info("=" * 70)
    main_logger.info("Step 1 / Download periodic reports: %s", "/".join(periods))
    main_logger.info("=" * 70)
    main_logger.info("stock=%s, years=%s", stock_code, years)

    local_pdfs = list_local_report_pdfs(stock_code, periods)
    have = set()
    for p in local_pdfs:
        for period in periods:
            suffix = period_suffix(period)
            pattern = rf"{re.escape(stock_code)}_(\d{{4}}){re.escape(suffix)}\.pdf$"
            m = re.search(pattern, p.name)
            if m:
                have.add((int(m.group(1)), period))
    need = [(y, p) for y in years for p in periods if (y, p) not in have]
    main_logger.info("本地已有 %d 份, 还需下载 %d 份", len(have), len(need))

    if need:
        downloader = CNInfoReportDownloader()
        by_year: dict[int, list[str]] = {}
        for y, p in need:
            by_year.setdefault(y, []).append(p)
        for y, ps in by_year.items():
            try:
                downloader.download_reports(stock_code, [y], periods=ps)
            except Exception as exc:
                main_logger.warning("下载 %s %s 异常(可能网络问题):%s", y, ps, exc)

    pdfs = list_local_report_pdfs(stock_code, periods)
    main_logger.info("下载/本地共 %d 份 PDF: %s", len(pdfs), [p.name for p in pdfs])
    return pdfs


def parse_pdf_to_db(pdf_path: Path) -> dict[str, int]:
    """Step 2 + 3:解析 PDF,主要表格写入 DuckDB。

    Returns:
        {table_name: id} — 已保存到 DB 的记录 id 映射(合并资产负债表/利润表等)。
    """
    main_logger.info("=" * 70)
    main_logger.info("Step 2+3 / Parse PDF → DuckDB: %s", pdf_path.name)
    main_logger.info("=" * 70)

    db = get_db()
    db.create_tables()

    extractor = PDFChapterExtractor(str(pdf_path))
    try:
        company_name, company_short_name, company_code, report_year, report_period = (
            extractor.get_company_info()
        )
        main_logger.info(
            "公司: %s(%s), 报告期: %s %s",
            company_name, company_code, report_year, report_period,
        )

        main_tables = extractor.extract_main_tables()

        # 保存到 Excel(便于人工检查，带上 report_period 避免多期次互相覆盖)
        excel_base = f"./data/excel/{company_short_name}_{report_year}_{report_period}"
        os.makedirs(excel_base, exist_ok=True)
        for table_name, table_obj in main_tables.items():
            # 防御性:fallback 偶发返非 TableWithHeader 类型(如 600285 2020 PDF 的"股份变动情况")
            if not hasattr(table_obj, "table_data") or not table_obj.table_data:
                continue
            safe = table_name.replace("/", "_").replace("\\", "_").replace(":", "_")
            df = pd.DataFrame(table_obj.table_data)
            df.to_excel(os.path.join(excel_base, f"{safe}.xlsx"), index=False, header=False)

        # 写入 DB
        saved_ids = save_tables_to_db(
            main_tables=main_tables,
            company_name=company_name,
            pdf_path=str(pdf_path),
            company_short_name=company_short_name,
            company_code=company_code,
            report_year=report_year,
            report_period=report_period,
            stock_code=company_code,
            db_connector=db,
        )
        main_logger.info("入库完成,保存记录: %s", saved_ids)
        return {
            **saved_ids,
            "company_name": company_name,
            "stock_code": company_code,
            "report_year": report_year,
            "report_period": report_period,
        }
    finally:
        extractor.close()


def resolve_analysis_period(
    stock_code: str, year: int | None = None,
) -> tuple[int, str, str]:
    """决定「分析哪一年、哪一期」→ (year, report_period, company_name)。

    ``year`` 传 None → 按**当前时间**推断该分析哪一年、哪一期
    (见 ``src/tools/report_period.py``:11-12 月 → 本年三季报,
    9-10 月 → 本年半年度,1-8 月 → 上一年度年报),并在库里没有那一期时
    自动回退到最近有数据的年份。

    指定了年份 → 该年内按「覆盖时间最长优先」选一期
    (FY 12 月 > Q3 9 月 > H1 6 月 > Q1 3 月)。
    ⚠️ 顺序必须是 Q3 在 H1 **之前**:H1 是 1-6 月累计、Q3 是 1-9 月累计,
    覆盖更长的是 Q3。实测 600285 / 000933 的 2026 年报都用的 Q3。
    """
    from src.config import PERIOD_FALLBACK_ORDER
    from src.db import ReportKey, StatementRepository

    db = get_db()
    stmt_repo = StatementRepository(db)

    # 通过 repository 查询该股在 consolidated_balance_sheet 中实际可用的报告期（兼容 DuckDB / PG）
    all_rows = stmt_repo._query(
        "consolidated_balance_sheet", ReportKey(stock_code=stock_code)
    )
    available_by_year: dict[int, list[str]] = {}
    company_name_by_yp: dict[tuple[int, str], tuple[str, str]] = {}
    for r in all_rows:
        y = r.get("report_year")
        p = r.get("report_period")
        if y is None or not p:
            continue
        yi, ps = int(y), str(p)
        available_by_year.setdefault(yi, []).append(ps)
        ts = str(r.get("created_at") or "")
        cname = r.get("company_name") or ""
        if cname:
            prev = company_name_by_yp.get((yi, ps))
            if prev is None or ts >= prev[0]:
                company_name_by_yp[(yi, ps)] = (ts, cname)

    if year is None:
        # 按当前时间推断「最新一份报告」,再在库里找它
        year, report_period = select_analysis_period(available_by_year)
        main_logger.info(
            "按当前时间(%s)选定分析期:%d 年 %s",
            datetime.now().strftime("%Y-%m-%d"), year, report_period,
        )
    else:
        available = set(available_by_year.get(year) or ())
        report_period = next(
            (p for p in PERIOD_FALLBACK_ORDER if p in available), "FY"
        )

    hit = company_name_by_yp.get((int(year), report_period))
    company_name = hit[1] if hit else stock_code
    if report_period != "FY":
        main_logger.info(
            "%d 年无 FY 年报(年报通常次年 3-4 月发布),使用 %s 期数据",
            year, report_period,
        )
    return year, report_period, company_name


def run_dividend_analysis(
    stock_code: str,
    year: int | None = None,
    *,
    trend_years: int = 7,
    use_llm: bool = True,
) -> dict:
    """Step 4:跑红利股分析。

    ``year`` 传 None → 按**当前时间**推断该分析哪一年、哪一期
    (见 ``resolve_analysis_period``)。

    use_llm=False 时跳过 LLM 调用,只用 code 算关键指标(快速冒烟)。
    """
    main_logger.info("=" * 70)
    main_logger.info("Step 4 / Dividend analysis: %s %s", stock_code, year)
    main_logger.info("=" * 70)

    year, report_period, company_name = resolve_analysis_period(stock_code, year)

    state = {
        "company_name": company_name,
        "company_short_name": company_name.split("股份有限公司")[0]
            if "股份有限公司" in company_name else company_name,
        "stock_code": stock_code,
        "business_scope": "",
        "report_year": year,
        "report_period": report_period,
        "stock_types": ["dividend"],
    }

    # 支持环境变量强制跳过 LLM(便于冒烟测试/网络故障时验证 skill 数据通路)
    if os.environ.get("NO_LLM", "0") == "1":
        use_llm = False

    llm = None
    if use_llm:
        try:
            ai = AIClient({"TEMPERATURE": 0.7, "MAX_TOKENS": 16384})
            valid, err = ai.validate_config()
            if valid:
                llm = ai.llm
            else:
                main_logger.warning("LLM 配置无效(%s),将用 code-only 模式", err)
        except Exception as exc:
            main_logger.warning("LLM 初始化失败:%s", exc)

    try:
        delta = run_dividend_skill(state, llm=llm, trend_years=trend_years)
    except Exception as exc:
        main_logger.error("红利分析异常: %s", exc)
        return {"error_msg": str(exc)}

    if delta.get("error_msg"):
        main_logger.warning("skill 报错: %s", delta["error_msg"])
        return delta

    main_logger.info(
        "skill 完成: rating=%s, dividend_yield=%s, payout_ratio=%s",
        delta.get("dividend_analysis", {}).get("investment_rating"),
        delta.get("dividend_analysis", {}).get("dividend_yield"),
        delta.get("dividend_analysis", {}).get("payout_ratio"),
    )

    # 列出生成的报告文件
    memory_dir = Path("data") / stock_code / "memory"
    md_files = sorted(memory_dir.glob("分析报告_分红_*.md"))
    main_logger.info("分红报告文件: %s", [f.name for f in md_files])
    return delta


def run_cyclical_analysis(
    stock_code: str,
    year: int | None = None,
    *,
    trend_years: int = 7,
    use_llm: bool = True,
) -> dict:
    """跑周期股分析(cyclical skill)。

    与 ``run_dividend_analysis`` 对称:``year`` 传 None → 按**当前时间**
    推断该分析哪一年、哪一期(见 ``resolve_analysis_period``)。

    周期分析额外依赖**公司业务信息**(行业 / 主要产品 / 业务构成),
    由 cyclical skill 自己联网抓取并缓存到 company_profile /
    company_business_segment 两张表。
    """
    from src.skills import run_skill

    main_logger.info("=" * 70)
    main_logger.info("Step 4 / Cyclical analysis: %s %s", stock_code, year)
    main_logger.info("=" * 70)

    year, report_period, company_name = resolve_analysis_period(stock_code, year)

    state = {
        "company_name": company_name,
        "company_short_name": company_name.split("股份有限公司")[0]
        if "股份有限公司" in company_name else company_name,
        "stock_code": stock_code,
        "business_scope": "",
        "report_year": year,
        "report_period": report_period,
        "stock_types": ["cyclical"],
    }

    if os.environ.get("NO_LLM", "0") == "1":
        use_llm = False

    llm = None
    if use_llm:
        try:
            ai = AIClient({"TEMPERATURE": 0.7, "MAX_TOKENS": 16384})
            valid, err = ai.validate_config()
            if valid:
                llm = ai.llm
            else:
                main_logger.warning("LLM 配置无效(%s),将用 code-only 模式", err)
        except Exception as exc:
            main_logger.warning("LLM 初始化失败:%s", exc)

    try:
        delta = run_skill("cyclical", state, llm, trend_years=trend_years)
    except Exception as exc:
        main_logger.error("周期分析异常: %s", exc)
        return {"error_msg": str(exc)}

    if delta.get("error_msg"):
        main_logger.warning("skill 报错: %s", delta["error_msg"])
        return delta

    main_logger.info(
        "周期分析完成: %s",
        (delta.get("cyclical_analysis") or {}).get("cycle_position"),
    )

    memory_dir = Path("data") / stock_code / "memory"
    md_files = sorted(memory_dir.glob("分析报告_周期_*.md"))
    main_logger.info("周期报告文件: %s", [f.name for f in md_files])
    return delta


def refresh_dividend_events(stock_code: str, years: list[int]) -> int:
    """Step 4:拉取巨潮「权益分派」公告 → 解析派息额 → 入库 capital_change_events。

    为什么是独立 stage 而不是并进 PDF 解析:
      - 数据源不同 —— 年报里是**预案**(董事会拟订,股东大会未通过),
        权益分派实施公告才是**实际执行**方案,且只有后者有
        股权登记日 / 除权除息日 / 实际派发金额。
      - capital_change_events 的 event_date / ex_date / record_date /
        payment_date 四个日期字段只有实施公告给得出准确值。
      - 职责分离 —— 分红是「资本事件」域,与三大报表解析解耦,
        可独立重跑刷新(如补历史年份、补方案变更)。

    但它必须被 pipeline 自动触发:capital_change_events 是 dividend skill
    算「连续分红年限」「分红率」的唯一数据源,漏掉这步就会静默降级
    (连续分红年限=0、分红率 N/A),而 pipeline 本身仍 exit 0 —— 很难察觉。

    Returns:
        入库的事件条数;失败返回 0(不抛异常,由调用方决定是否阻断)。
    """
    main_logger.info("=" * 70)
    main_logger.info("Step 4 / Refresh dividend events: %s %s", stock_code, years)
    main_logger.info("=" * 70)
    try:
        from src.tools.download_cninfo_reports import (
            query_dividend_announcements_and_persist,
        )
        events = query_dividend_announcements_and_persist(stock_code, years)
        main_logger.info("分红事件入库完成: %d 条", len(events or []))
        return len(events or [])
    except Exception as exc:
        main_logger.warning("分红事件刷新失败(不阻断后续分析): %s", exc)
        return 0


def full_pipeline(
    stock_code: str,
    years: list[int],
    *,
    trend_years: int = 7,
) -> None:
    """完整流程:download → parse → 分红事件刷新 → analyze。

    任何一步失败都不阻塞后续步骤(降级策略)。
    """
    pdfs = download_annual_reports(stock_code, years)

    for pdf_path in pdfs:
        try:
            parse_pdf_to_db(pdf_path)
        except Exception as exc:
            main_logger.error("解析/入库失败(%s): %s", pdf_path.name, exc)

    # 分红事件刷新(独立 stage,失败不阻断)—— 必须在分析之前,
    # 否则 dividend skill 会因缺 capital_change_events 而静默降级。
    # 这里再兜一层异常:即便 refresh_dividend_events 自身不吞异常
    #(或被替换成会抛错的实现),也不应让整条 pipeline 挂掉。
    if years:
        try:
            refresh_dividend_events(stock_code, years)
        except Exception as exc:
            main_logger.warning("分红事件刷新异常(不阻断后续分析): %s", exc)

    # 红利分析(对最新 year)
    if years:
        latest = max(years)
        run_dividend_analysis(stock_code, latest, trend_years=trend_years)


def quarterly_pipeline(
    stock_code: str,
    years: list[int],
    *,
    periods: tuple = PERIODIC_PERIODS,
) -> None:
    """季报全流程:download → parse(三表) → 抽 KPI。

    单个 PDF 解析失败不中断整批(降级策略)。
    """
    pdfs = download_periodic_reports(stock_code, years, periods)
    for pdf_path in pdfs:
        try:
            info = parse_pdf_to_db(pdf_path)
            save_periodic_kpi(pdf_path, info)
        except Exception as exc:
            main_logger.error("解析/入库失败(%s): %s", pdf_path.name, exc)


def save_periodic_kpi(pdf_path: Path, parsed: dict) -> None:
    """从季报 PDF 抽「主要会计数据和财务指标」并入库。

    KPI 抽取失败不阻断三表入库 —— 三表才是主数据。
    """
    try:
        from src.db.db_connector import save_quarterly_metrics
        from src.tools.quarterly_metrics_extractor import QuarterlyMetricsExtractor

        ex = QuarterlyMetricsExtractor(str(pdf_path))
        try:
            data = ex.extract()
        finally:
            ex.close()
        if not data:
            return
        db = get_db()
        saved = save_quarterly_metrics(
            metrics_by_scope=data,
            company_name=parsed.get("company_name", ""),
            stock_code=parsed.get("stock_code", ""),
            report_year=parsed.get("report_year", 0),
            report_period=parsed.get("report_period", "FY"),
            db_connector=db,
        )
        main_logger.info("KPI 入库完成(%s): %s", pdf_path.name, saved)
    except Exception as exc:
        main_logger.warning("KPI 抽取/入库失败(不阻断):%s", exc)


# ──────────────────────────────────────────────────────────────────────────────
# 命令分派
# ──────────────────────────────────────────────────────────────────────────────

def main():
    if len(sys.argv) < 2:
        # 默认:600285 跑全流程
        main_logger.info("默认参数:stock=%s, year=%s", DEFAULT_CODE, DEFAULT_YEAR)
        full_pipeline(DEFAULT_CODE, [DEFAULT_YEAR])
        return

    cmd = sys.argv[1]

    if cmd == "download":
        # python main.py download 600285 2024 [2023]
        code = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_CODE
        years = [int(y) for y in sys.argv[3:]] if len(sys.argv) > 3 else [DEFAULT_YEAR]
        download_annual_reports(code, years)

    elif cmd == "parse":
        # python main.py parse data/600285/xxx.pdf
        if len(sys.argv) < 3:
            print("用法: python main.py parse <pdf_path>")
            sys.exit(1)
        path = Path(sys.argv[2])
        parse_pdf_to_db(path)

    elif cmd == "cyclical":
        # python main.py cyclical 600863 [2026]
        # 周期股分析:不给年份 → 按当前时间推断分析期(同 analyze)
        code = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_CODE
        year = int(sys.argv[3]) if len(sys.argv) > 3 else None
        run_cyclical_analysis(code, year)

    elif cmd == "analyze":
        # python main.py analyze 600285 2024
        # 不给年份 → 按当前时间推断分析哪一年、哪一期
        # (见 src/tools/report_period.py),窗口默认往前 7 年
        code = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_CODE
        year = int(sys.argv[3]) if len(sys.argv) > 3 else None
        run_dividend_analysis(code, year)

    elif cmd == "qdownload":
        # python main.py qdownload 600285 2025 2024
        # 下载季报(Q1/H1/Q3)—— 季报在报告当年发布
        code = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_CODE
        years = [int(y) for y in sys.argv[3:]] if len(sys.argv) > 3 else [DEFAULT_YEAR]
        download_periodic_reports(code, years)

    elif cmd == "qrun":
        # python main.py qrun 600285 2025 2024
        # 季报完整流程 download → parse
        code = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_CODE
        years = [int(y) for y in sys.argv[3:]] if len(sys.argv) > 3 else [DEFAULT_YEAR]
        quarterly_pipeline(code, years)

    elif cmd == "dividend":
        # python main.py dividend 600285 2020 2021 2022 2023 2024
        # 拉取巨潮「权益分派」公告 + 解析 PDF 派息额 + 入库 capital_change_events
        code = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_CODE
        years = [int(y) for y in sys.argv[3:]] if len(sys.argv) > 3 else [DEFAULT_YEAR]
        refresh_dividend_events(code, years)

    elif cmd == "run":
        # python main.py run 600285 2024 2023
        code = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_CODE
        years = [int(y) for y in sys.argv[3:]] if len(sys.argv) > 3 else [DEFAULT_YEAR]
        full_pipeline(code, years)

    elif cmd == "batch":
        # python main.py batch stocks.txt  (file 每行: code year)
        if len(sys.argv) < 3:
            print("用法: python main.py batch <stocks_file>")
            sys.exit(1)
        file = Path(sys.argv[2])
        for line in file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            code = parts[0]
            try:
                years = [int(p) for p in parts[1:]] if len(parts) > 1 else [DEFAULT_YEAR]
                full_pipeline(code, years)
            except Exception as exc:
                main_logger.error("批量 %s 失败:%s", code, exc)

    else:
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    main()
