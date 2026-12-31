"""股本变动事件流查询（独立 repo，不入 _STATEMENT_REGISTRY）。"""
from datetime import date, datetime
from typing import Any, Dict, List, Optional

from src.config import DEFAULT_DIVIDEND_STATS_YEARS
from src.db.repository.base import BaseRepository
from src.db.repository.keys import ReportKey


class CapitalChangeEventRepository(BaseRepository):
    """股本变动事件流查询。"""

    def has_cash_dividend(self, code, year):
        row = self.connector.sql.execute(
            """SELECT COUNT(*) FROM capital_change_events
               WHERE stock_code = ? AND report_year = ? AND report_period = ?
               AND event_type IN ('cash_dividend', 'combination')
                 AND (cash_per_10_shares > 0 OR cash_dividend_total > 0)""",
            [code, year, "FY"],
        ).fetchone()
        return bool(row and row[0] > 0)

    def distributions(self, code, start, end):
        """按利润归属年列出现金、送股和转增公告。"""
        rows = self.connector.sql.execute(
            """SELECT report_year, cash_per_10_shares, bonus_shares_per_10,
                      capitalized_shares_per_10, cash_dividend_total, dividend_kind,
                      event_type, event_date, scheme_description
               FROM capital_change_events WHERE stock_code = ? AND report_year BETWEEN ? AND ?
               AND report_period = ?
               AND event_type IN ('cash_dividend','bonus_share','capitalized_share','combination')
               AND (cash_per_10_shares > 0 OR bonus_shares_per_10 > 0
                    OR capitalized_shares_per_10 > 0 OR cash_dividend_total > 0)
               ORDER BY report_year, event_date""",
            [code, start, end, "FY"],
        ).fetchall()
        fields = ("cash_per_10_shares", "bonus_shares_per_10", "capitalized_shares_per_10",
                  "cash_dividend_total", "dividend_kind", "event_type", "event_date", "scheme_description")
        grouped = {}
        for row in rows:
            grouped.setdefault(str(row[0]), []).append(dict(zip(fields, row[1:])))
        return grouped

    def preferred_cash_per_ten(self, code, year):
        """优先年度分配，缺少年度分配时取最大一笔。"""
        row = self.connector.sql.execute(
            """SELECT cash_per_10_shares FROM capital_change_events
               WHERE stock_code = ? AND report_year = ? AND report_period = 'FY'
               AND event_type = 'cash_dividend' AND cash_per_10_shares > 0
               ORDER BY CASE WHEN COALESCE(dividend_kind, 'annual') = 'annual' THEN 0 ELSE 1 END,
                        cash_per_10_shares DESC LIMIT 1""",
            [code, year],
        ).fetchone()
        return float(row[0]) if row else None

    def count_events(self, key: ReportKey) -> int:
        return len(self._query("capital_change_events", key))

    def list_events(
        self, key: ReportKey, event_type: Optional[str] = None,
        start_date: Optional[date] = None, end_date: Optional[date] = None,
    ) -> List[Dict[str, Any]]:
        rows = self._query("capital_change_events", key)
        if event_type is not None:
            rows = [r for r in rows if r.get("event_type") == event_type]
        if start_date is not None:
            rows = [
                r for r in rows
                if (d := _to_date(r.get("event_date"))) is not None and d >= start_date
            ]
        if end_date is not None:
            rows = [
                r for r in rows
                if (d := _to_date(r.get("event_date"))) is not None and d <= end_date
            ]
        rows.sort(key=lambda r: _to_date(r.get("event_date")) or date.min, reverse=True)
        return rows

    def list_by_report_year(
        self, key: ReportKey, report_year: int,
    ) -> List[Dict[str, Any]]:
        rows = self._query("capital_change_events", key)
        out = [r for r in rows if r.get("report_year") == report_year]
        out.sort(key=lambda r: _to_date(r.get("event_date")) or date.min, reverse=True)
        return out

    def upsert_many(self, events: List[Dict[str, Any]]) -> int:
        if not events:
            return 0
        written = 0
        for ev in events:
            filter_kwargs: Dict[str, Any] = {
                "stock_code": ev["stock_code"],
                "event_date": str(_to_date(ev["event_date"])),
                "event_type": ev["event_type"],
                "dividend_kind": ev.get("dividend_kind"),
            }
            existing = self.connector.filter_records(
                "capital_change_events",
                **filter_kwargs,
            )
            updates = {k: v for k, v in ev.items() if k != "id"}
            if existing:
                # 真实 DatabaseConnector 提供 filter-based update_records（kwargs 过滤）。
                # FakeConnector（test conftest）也提供同名方法。两者签名一致。
                if hasattr(self.connector, "update_records"):
                    affected = self.connector.update_records(
                        "capital_change_events",
                        updates,
                        **filter_kwargs,
                    )
                    written += int(bool(affected))
                else:
                    # 兜底：先查记录 id，再走按 id 更新的 update_record
                    updated_any = False
                    for r in existing:
                        rid = r.get("id") if isinstance(r, dict) else getattr(r, "id", None)
                        if rid is None:
                            continue
                        self.connector.update_record(
                            "capital_change_events", rid, **updates,
                        )
                        updated_any = True
                    if updated_any:
                        written += 1
            else:
                self.connector.insert_record("capital_change_events", **ev)
                written += 1
        return written

    def aggregate_dividend_stats(
        self, key: ReportKey, years: int = DEFAULT_DIVIDEND_STATS_YEARS,
    ) -> Dict[str, Any]:
        all_rows = self._query("capital_change_events", key)
        dividend_rows = [
            r for r in all_rows
            if r.get("event_type") in ("cash_dividend", "combination")
            and r.get("cash_per_10_shares") is not None
        ]
        dividend_rows.sort(
            key=lambda r: _to_date(r.get("event_date")) or date.min, reverse=True
        )
        cutoff_year = date.today().year - years + 1
        recent = [
            r for r in dividend_rows
            if (d := _to_date(r.get("event_date"))) is not None and d.year >= cutoff_year
        ]

        cash_values = [float(r["cash_per_10_shares"]) for r in recent]

        # 把 events 序列化成 JSON 安全：date/datetime → ISO 字符串
        safe_events = []
        for r in recent[:10]:
            safe_events.append({
                k: (v.isoformat() if isinstance(v, date) else v)
                for k, v in r.items()
            })

        result: Dict[str, Any] = {
            "stock_code": key.stock_code,
            "years": years,
            "event_count": len(recent),
            "total_cash_per_10_shares": round(sum(cash_values), 4) if cash_values else 0.0,
            "average_cash_per_10_shares": round(sum(cash_values) / len(cash_values), 4) if cash_values else 0.0,
            "last_event_date": _to_date(recent[0]["event_date"]).isoformat() if recent else None,
            "last_cash_per_10_shares": cash_values[0] if cash_values else 0.0,
            "events": safe_events,
            "error": None,
        }
        return result


def _to_date(v: Any) -> Optional[date]:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return date.fromisoformat(str(v)[:10])
