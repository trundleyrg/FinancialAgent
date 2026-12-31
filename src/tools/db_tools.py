"""数据库查询工具（薄适配层）。

LLM 工具签名保持向后兼容；内部全部走 StatementRepository / ReportRepository。
"""
import datetime
import logging
from typing import Any, Dict, List, Optional, Tuple

from src.config import PERIOD_FALLBACK_ORDER

logger = logging.getLogger("Agent.DB")


# 三表记录里的非分析字段(created_at / updated_at 等)。
# 它们是 datetime 对象,直接 json.dumps 会抛
# 「Object of type datetime is not JSON serializable」——
# 实测 cyclical skill 一调用就炸(它把整个 financial_data 塞进 prompt)。
# 对分析没用的字段就该在源头去掉。
_RECORD_META_FIELDS = ("created_at", "updated_at", "id")


def strip_record_metadata(data: Dict[str, Any]) -> Dict[str, Any]:
    """去掉三表记录里的 created_at / updated_at / id 等非分析字段。

    Args:
        data: ``{"balance_sheet": {...}, "income_statement": {...}, ...}``
            —— 每张表是「字段名 → 值」的 dict。

    Returns:
        清洗后的新 dict(不修改入参)。
    """
    if not isinstance(data, dict):
        return {}
    out: Dict[str, Any] = {}
    for table, row in data.items():
        if not isinstance(row, dict):
            out[table] = row
            continue
        out[table] = {
            k: v for k, v in row.items() if k not in _RECORD_META_FIELDS
        }
    return out


def _looks_like_stock_code(value: str) -> bool:
    """判断字符串是否形似 A 股股票代码(6 位纯数字,允许 sh/sz/bj 前缀)。

    用于识别「上游误把股票代码传进 company_name」的情况 —— 此时若照
    常拿去匹配 company_name 列必然落空,让 skill 误报「财务数据为空」。
    """
    v = value.strip().upper()
    for prefix in ("SH.", "SZ.", "BJ.", "SH", "SZ", "BJ"):
        if v.startswith(prefix):
            v = v[len(prefix):]
            break
    return len(v) == 6 and v.isdigit()

# 短别名 → 规范名（未列出的报表按规范名调 repo）
_STATEMENT_ALIASES = {
    "balance_sheet":            "consolidated_balance_sheet",
    "parent_balance_sheet":     "parent_company_balance_sheet",
    "income_statement":         "consolidated_income_statement",
    "parent_income_statement":  "parent_company_income_statement",
    "cash_flow":                "consolidated_cash_flow_statement",
    "parent_cash_flow":         "parent_company_cash_flow_statement",
    "quarterly_metrics":        "quarterly_financial_metrics",
}

_db = None
_stmt_repo = None
_report_repo = None


def _get_repos():
    """延迟初始化：首次调用时建 connector + repo。"""
    global _db, _stmt_repo, _report_repo
    if _db is None:
        from src.db.db_connector import get_db
        from src.db import StatementRepository, ReportRepository

        _db = get_db()
        _stmt_repo = StatementRepository(_db)
        _report_repo = ReportRepository(_db)
    return _stmt_repo, _report_repo


def _resolve_statement(name: str) -> str:
    """接受规范名或短别名；都返回规范名。"""
    from src.db.repository.statements import list_statements
    if name in list_statements():
        return name
    if name in _STATEMENT_ALIASES:
        return _STATEMENT_ALIASES[name]
    raise ValueError(f"未知 statement: {name}")


# 报告期回退顺序:当指定期间查不到时,退到该年实际可用的期间。
#
# 排序依据是**三表口径下该报告期覆盖的时间长度**(从长到短):
#   FY(1-12月,12个月) > Q3(1-9月,9个月) > H1(1-6月,6个月) > Q1(1-3月,3个月)
#
# ⚠️ 关键:三表里 Q3 是**1-9 月累计数**,不是 7-9 月单季(单季数在
# ``quarterly_financial_metrics`` 的 scope='CURRENT' 里)。见 CLAUDE.md
# 「报告期口径」一节。实测 600285 2026:三表 Q3 营收 31.40 亿 = KPI 的 YTD 值,
# 而单季只有 9.92 亿 —— 按「Q3 覆盖 3 个月」排序会让多年序列退到 H1,
# 白丢 3 个月数据。
def _resolve_available_period(
    year: int, available: set,
) -> Optional[str]:
    """从可用的报告期集合里挑一个(按 PERIOD_FALLBACK_ORDER 优先级)。

    Args:
        year: 年份(仅用于日志/调试)。
        available: 该年实际有数据的报告期集合(如 {"H1", "Q3"})。

    Returns:
        选中的报告期;``available`` 为空 → None。
    """
    for period in PERIOD_FALLBACK_ORDER:
        if period in available:
            return period
    return None


def _list_available_periods(
    stock_code: Optional[str],
    company_name: Optional[str],
    year: int,
) -> set:
    """列出某年实际有数据的报告期集合。

    走 ``StatementRepository.get_statement`` 逐期间探测(而不是裸 SQL),
    这样单测可以 mock repo,不依赖真实库。
    """
    stmts, _ = _get_repos()
    name, code = _resolve_lookup_name(company_name, stock_code)
    if not (code or name):
        return set()
    found: set = set()
    for period in ("FY", "H1", "Q3", "Q1"):
        key = _key(company_name=name, stock_code=code, year=year, period=period)
        try:
            row = stmts.get_statement(key, "consolidated_income_statement")
        except Exception:
            row = None
        if row is not None:
            found.add(period)
    return found


def _key(
    stock_code: Optional[str] = None,
    company_name: Optional[str] = None,
    year: Optional[int] = None,
    period: Optional[str] = None,
):
    """轻量本地构造 ReportKey，避免循环导入。"""
    from src.db import ReportKey
    return ReportKey(
        stock_code=stock_code, company_name=company_name,
        year=year, period=period,
    )


def _get_statement(
    company_name: str, year: int, period: str, default_table: str,
) -> Dict[str, Any]:
    """三个 get_*_statement 共用的查询逻辑。"""
    stmts, _ = _get_repos()
    out = stmts.get_statement(
        _key(company_name=company_name, year=year, period=period),
        _resolve_statement(default_table),
    )
    return out if out is not None else {}


def get_balance_sheet(
    company_name: str, year: int, period: str,
    table_name: str = "consolidated_balance_sheet",
) -> Dict[str, Any]:
    """获取资产负债表数据。"""
    try:
        return _get_statement(company_name, year, period, table_name)
    except Exception as e:
        logger.error(f"获取资产负债表失败: {e}")
        return {}


def get_income_statement(
    company_name: str, year: int, period: str,
    table_name: str = "consolidated_income_statement",
) -> Dict[str, Any]:
    """获取利润表数据。"""
    try:
        return _get_statement(company_name, year, period, table_name)
    except Exception as e:
        logger.error(f"获取利润表失败: {e}")
        return {}


def get_cash_flow(
    company_name: str, year: int, period: str,
    table_name: str = "consolidated_cash_flow_statement",
) -> Dict[str, Any]:
    """获取现金流量表数据。"""
    try:
        return _get_statement(company_name, year, period, table_name)
    except Exception as e:
        logger.error(f"获取现金流量表失败: {e}")
        return {}


def _resolve_lookup_name(
    company_name: Optional[str],
    stock_code: Optional[str],
) -> Tuple[Optional[str], Optional[str]]:
    """决定用 stock_code 还是 company_name 寻址。

    ``stock_code`` 是稳定主键；``company_name`` 是可变字段 —— 公司改名、
    简称不一致、或上游误传股票代码,都会让按 company_name 的查询查不到数据,
    最终让 skill 直接 fail-fast(「财务数据为空」)。

    判定规则:
      1. 有 stock_code → 用 stock_code(最稳)
      2. 无 stock_code,但 company_name 看着像 6 位股票代码 → 不把它当公司名
         用(否则 SQL 会拿 "600285" 去匹配 company_name 列,必然落空)
      3. 其余情况 → 用 company_name(向后兼容旧调用方)

    Returns:
        ``(company_name, stock_code)``,已按上述规则归一,直接喂给 ``_key``。
    """
    code = (stock_code or "").strip() or None
    name = (company_name or "").strip() or None

    if code:
        # 传了 stock_code 就以它为准;若 company_name 形似股票代码则丢弃,
        # 避免 ReportKey.to_filter 的"stock_code 优先"逻辑把两者混用。
        if name and _looks_like_stock_code(name):
            name = None
        return name, code

    if name and _looks_like_stock_code(name):
        # company_name 是股票代码但没给 stock_code:无法可靠寻址,
        # 交由调用方保证至少有一个可用键(ReportKey.__post_init__ 会校验)。
        return None, name

    return name, None


def get_all_financial_data(
    company_name: Optional[str], year: int, period: str,
    stock_code: Optional[str] = None, *, allow_fallback: bool = True,
) -> Dict[str, Any]:
    """获取 3 张合并表（向后兼容的旧形状）。

    Args:
        company_name: 公司名（可变字段,仅在无 stock_code 时用于寻址）。
        year / period: 报告期定位。
        stock_code: 6 位股票代码。**建议总是传** —— 它是稳定主键,
            比 company_name 更可靠(公司改名 / 简称不一致时仍能查到)。

    allow_fallback=False 时严格按指定期间读取。

    **期间回退**:指定期间查不到时(如年中做分析、当年年报还没出,
    只有 Q1/H1/Q3 季报),退到该年实际可用的最新期间,避免整份分析
    因"查不到 FY"而落空。
    """
    stmts, _ = _get_repos()
    name, code = _resolve_lookup_name(company_name, stock_code)
    key = _key(company_name=name, stock_code=code, year=year, period=period)
    out = {
        "balance_sheet":    stmts.get_statement(key, "consolidated_balance_sheet"),
        "income_statement": stmts.get_statement(key, "consolidated_income_statement"),
        "cash_flow":        stmts.get_statement(key, "consolidated_cash_flow_statement"),
    }
    if not allow_fallback or out["income_statement"] is not None:
        return out

    # 落空 → 期间回退
    available = _list_available_periods(code, name, year)
    fallback = _resolve_available_period(year, available)
    if fallback and fallback != period:
        fkey = _key(
            company_name=name, stock_code=code, year=year, period=fallback,
        )
        out = {
            "balance_sheet":    stmts.get_statement(fkey, "consolidated_balance_sheet"),
            "income_statement": stmts.get_statement(fkey, "consolidated_income_statement"),
            "cash_flow":        stmts.get_statement(fkey, "consolidated_cash_flow_statement"),
        }
        if out["income_statement"] is not None:
            logger.info(
                "%s %d 的 %s 期间无数据,回退到 %s",
                stock_code or company_name, year, period, fallback,
            )
    return out


def get_multi_year_financial_data(
    company_name: Optional[str], start_year: int, end_year: int, period: str = "FY",
    stock_code: Optional[str] = None,
    fixed_period: bool = False,
) -> Dict[str, Any]:
    """获取多年财务数据（旧形状：{year_str: {3 张合并表}}）。

    缺失年份键缺失 — 不抛错。

    Args:
        company_name: 公司名（可变字段,仅在无 stock_code 时用于寻址）。
        start_year / end_year: 年份窗口。
        period: 报告期间;``fixed_period=True`` 时作为**强制期间**使用。
        stock_code: 6 位股票代码。**建议总是传** —— 见 ``get_all_financial_data``。
        fixed_period: True → 每年都取 ``period`` 指定的期间(取不到就跳过该年),
            用来取「同报告期」序列做同比(2026 H1 vs 2025 H1);
            False(默认)→ 每年各取该年**最佳可用期间**。
    """
    stmts, _ = _get_repos()
    name, code = _resolve_lookup_name(company_name, stock_code)

    # 每年各取该年**最佳可用期间**(FY > Q3 > H1 > Q1)。
    #
    # 为什么不用单一 period 查整段:年中做分析时当年年报还没出
    # (如 2026-12 时 2026 只有 H1),若整段都用 period='H1',
    # 2020-2025 的 FY 数据会全部落空 → 多年趋势表只剩 1 年。
    # 每年独立选期间,才能拼出完整的时间序列。
    out: Dict[str, Any] = {}
    for y in range(start_year, end_year + 1):
        available = _list_available_periods(code, name, y)
        if not available:
            continue
        if fixed_period:
            # 固定期间:只取指定期间,取不到就跳过该年
            chosen = period if period in available else None
        else:
            # 优先 FY(年报口径最完整),其次按**三表口径**覆盖时间从长到短:
            # Q3(1-9月累计,9个月) > H1(1-6月,6个月) > Q1(1-3月,3个月)
            chosen = next(
                (p for p in ("FY", "Q3", "H1", "Q1") if p in available),
                None,
            )
        if chosen is None:
            continue
        ykey = _key(company_name=name, stock_code=code, year=y, period=chosen)
        row = {
            k: stmts.get_statement(ykey, k) for k in (
                "consolidated_balance_sheet",
                "consolidated_income_statement",
                "consolidated_cash_flow_statement",
            )
        }
        if any(v is not None for v in row.values()):
            # 带上该年实际用的报告期 —— 年中分析时最后一年可能是 H1/Q3
            # (不完整期间),调用方要靠它判断「能不能和别的年比」。
            row["report_period"] = chosen
            out[str(y)] = row
    return out


def check_company_data_availability(
    company_name: str, stock_code: Optional[str] = None, years: int = 10,
) -> Dict[str, Any]:
    """检查公司在数据库中是否存在近 N 年的数据。"""
    _, report_repo = _get_repos()
    try:
        if stock_code:
            key = _key(stock_code=stock_code)
        else:
            key = _key(company_name=company_name)
        return report_repo.check_data_availability(key, years=years)
    except Exception as e:
        logger.error(f"检查数据可用性失败: {e}")
        current_year = datetime.datetime.now().year
        return {
            "has_data": False,
            "available_years": [],
            "missing_years": list(range(current_year - years + 1, current_year + 1)),
            "data_coverage": 0.0,
            "has_latest_year": False,
            "error": str(e),
        }


def get_db_tools() -> List[callable]:
    """获取所有数据库工具（LLM 工具列表）。"""
    return [
        get_balance_sheet,
        get_income_statement,
        get_cash_flow,
        get_all_financial_data,
        get_multi_year_financial_data,
        check_company_data_availability,
    ]