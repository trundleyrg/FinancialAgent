"""StatementSpec + _STATEMENT_REGISTRY + 注册/反注册 + StatementRepository。

本文件分两部分：spec/registry（注册机制）+ StatementRepository（查询方法）。
新增 task（Task 7）追加 StatementRepository 类。
"""
from dataclasses import dataclass, replace
from typing import Any, Dict, Optional, Tuple, Type

from src.db.models import (
    ConsolidatedBalanceSheet, ParentCompanyBalanceSheet,
    ConsolidatedIncomeStatement, ParentCompanyIncomeStatement,
    ConsolidatedCashFlowStatement, ParentCompanyCashFlowStatement,
    QuarterlyFinancialMetrics,
)
from src.db.repository.base import BaseRepository, _ModelToDict
from src.db.repository.keys import ReportKey
from src.utils.logger import db_logger


@dataclass(frozen=True)
class StatementSpec:
    """报表注册条目。新增一张报表 = 构造一个 spec 并 register_statement()。"""

    table_name: str
    display_name: str
    scope: str         # "consolidated" | "parent_company" | 未来扩展值
    kind: str          # "balance_sheet" | "income_statement" | "cash_flow"
    model_class: Type


_STATEMENT_REGISTRY: Dict[str, StatementSpec] = {
    spec.table_name: spec for spec in (
        StatementSpec(
            "consolidated_balance_sheet", "合并资产负债表",
            scope="consolidated", kind="balance_sheet",
            model_class=ConsolidatedBalanceSheet,
        ),
        StatementSpec(
            "parent_company_balance_sheet", "母公司资产负债表",
            scope="parent_company", kind="balance_sheet",
            model_class=ParentCompanyBalanceSheet,
        ),
        StatementSpec(
            "consolidated_income_statement", "合并利润表",
            scope="consolidated", kind="income_statement",
            model_class=ConsolidatedIncomeStatement,
        ),
        StatementSpec(
            "parent_company_income_statement", "母公司利润表",
            scope="parent_company", kind="income_statement",
            model_class=ParentCompanyIncomeStatement,
        ),
        StatementSpec(
            "consolidated_cash_flow_statement", "合并现金流量表",
            scope="consolidated", kind="cash_flow",
            model_class=ConsolidatedCashFlowStatement,
        ),
        StatementSpec(
            "parent_company_cash_flow_statement", "母公司现金流量表",
            scope="parent_company", kind="cash_flow",
            model_class=ParentCompanyCashFlowStatement,
        ),
        StatementSpec(
            "quarterly_financial_metrics", "季度主要财务指标",
            scope="quarterly", kind="metrics",
            model_class=QuarterlyFinancialMetrics,
        ),
    )
}


def register_statement(spec: StatementSpec) -> None:
    """注册一张新报表。覆盖同名 spec 时打 warning 日志。"""
    if spec.table_name in _STATEMENT_REGISTRY:
        db_logger.warning(
            "register_statement: 覆盖已有 spec (%s)", spec.table_name
        )
    _STATEMENT_REGISTRY[spec.table_name] = spec


def unregister_statement(table_name: str) -> None:
    """注销一张报表（主要用于测试）。"""
    _STATEMENT_REGISTRY.pop(table_name, None)


def list_statements() -> Tuple[str, ...]:
    """当前注册的全部报表 table_name。"""
    return tuple(_STATEMENT_REGISTRY.keys())


class StatementRepository(BaseRepository):
    """全部注册报表的统一查询。运行时集合由 _STATEMENT_REGISTRY 决定。"""

    def __init__(self, connector, *, task_cache=None):
        super().__init__(connector)
        self._task_cache = task_cache

    @property
    def statements(self) -> Tuple[str, ...]:
        return list_statements()

    def by_scope(self, scope: str) -> Tuple[str, ...]:
        return tuple(
            n for n, s in _STATEMENT_REGISTRY.items() if s.scope == scope
        )

    def by_kind(self, kind: str) -> Tuple[str, ...]:
        return tuple(
            n for n, s in _STATEMENT_REGISTRY.items() if s.kind == kind
        )

    def get_spec(self, table_name: str) -> Optional[StatementSpec]:
        return _STATEMENT_REGISTRY.get(table_name)

    def get_statement(
        self, key: ReportKey, statement: str,
    ) -> Optional[Dict[str, Any]]:
        if statement not in _STATEMENT_REGISTRY:
            raise ValueError(
                f"未知 statement: {statement}; 可用: {list(_STATEMENT_REGISTRY)}"
            )
        return self._query_first(statement, key)

    def list_statement_records(self, statement: str) -> list[dict[str, Any]]:
        """为离线校验读取一种报表的全部记录。"""
        if statement not in _STATEMENT_REGISTRY:
            raise ValueError(f"未知 statement: {statement}")
        rows = self.connector.filter_records(statement)
        return [record for row in rows if (record := _ModelToDict.convert(row)) is not None]

    def get_all_statements(
        self, key: ReportKey,
    ) -> Dict[str, Optional[Dict[str, Any]]]:
        return {stmt: self.get_statement(key, stmt) for stmt in self.statements}

    def get_multi_year_statement(
        self, key: ReportKey, statement: str,
        start_year: int, end_year: int,
    ) -> Dict[int, Dict[str, Any]]:
        if statement not in _STATEMENT_REGISTRY:
            raise ValueError(f"未知 statement: {statement}")
        if start_year > end_year:
            return {}
        # 按公司、期间取一批，按年份索引，包含缺年。仅显式传入的任务缓存可复用。
        lookup = replace(key, year=None)
        cache_key = (self.connector, statement, tuple(lookup.to_filter().items()))
        cache = self._task_cache
        rows = cache.get(cache_key) if cache is not None else None
        if rows is None:
            rows = {}
            for row in self._query(statement, lookup):
                rows.setdefault(row["report_year"], row)
            if cache is not None:
                cache[cache_key] = rows
        return {y: dict(rows[y]) for y in range(start_year, end_year + 1) if y in rows}

    def get_multi_year_quarterly_metrics(self, key: ReportKey, start_year: int, end_year: int) -> dict:
        grouped = {}
        for row in self._query("quarterly_financial_metrics", replace(key, year=None)):
            year, scope = row["report_year"], row["scope"]
            if start_year <= year <= end_year and scope in ("CURRENT", "YTD"):
                grouped.setdefault(year, {}).setdefault(scope, row)
        return grouped

    def get_multi_year_all_statements(
        self, key: ReportKey,
        start_year: int, end_year: int,
    ) -> Dict[int, Dict[str, Dict[str, Any]]]:
        out: Dict[int, Dict[str, Dict[str, Any]]] = {}
        for y in range(start_year, end_year + 1):
            year_key = key.with_year(y)
            stmts = self.get_all_statements(year_key)
            if any(stmts.values()):
                out[y] = stmts
        return out

    def quarterly_revenue(self, code):
        return self.connector.sql.execute(
            """SELECT report_year, report_period, operating_revenue FROM quarterly_financial_metrics
               WHERE stock_code = ? AND scope = 'CURRENT' AND report_period IN ('Q1', 'H1', 'Q3')
               AND operating_revenue IS NOT NULL ORDER BY report_year, report_period""",
            [code],
        ).fetchall()

    def get_quarterly_metrics(
        self, key: ReportKey,
    ) -> Dict[str, Optional[Dict[str, Any]]]:
        """季度主要财务指标，按 scope 拆成两行。

        一份季报有两行：scope='CURRENT'（报表的「本报告期」列）与
        scope='YTD'（报表的「年初至报告期末」列，仅三季报有）。

        返回 {'CURRENT': {...} | None, 'YTD': {...} | None}。
        """
        rows = self._query("quarterly_financial_metrics", key)
        out: Dict[str, Optional[Dict[str, Any]]] = {"CURRENT": None, "YTD": None}
        for row in rows:
            scope = row.get("scope")
            if scope in out and out[scope] is None:
                out[scope] = row
        return out

