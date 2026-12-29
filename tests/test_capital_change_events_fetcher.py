import json
from datetime import date
from pathlib import Path
from unittest.mock import patch, MagicMock
import pandas as pd
import pytest

from src.tools.capital_change_fetcher import (
    _report_year_from_cninfo,
    fetch_capital_change_events,
)

FIXTURE = Path(__file__).parent / "fixtures" / "capital_change_events_000423.json"


def _df(rows):
    return pd.DataFrame(rows) if rows else pd.DataFrame()


def _patch_ak(fixture_data):
    def fake_em_dividend(symbol, indicator):
        if indicator == "分红":
            return _df(fixture_data["eastmoney_dividend"])
        return _df(fixture_data["eastmoney_allotment"])

    def fake_cninfo_dividend(symbol):
        return _df(fixture_data["cninfo_dividend"])

    def fake_cninfo_allotment(symbol):
        return _df(fixture_data["cninfo_allotment"])

    return patch.multiple(
        "akshare",
        stock_history_dividend_detail=MagicMock(side_effect=fake_em_dividend),
        stock_dividend_cninfo=MagicMock(side_effect=fake_cninfo_dividend),
        stock_allotment_cninfo=MagicMock(side_effect=fake_cninfo_allotment),
    )


def test_fetch_returns_cash_dividend_events_with_left_join():
    """巨潮匹配上的事件:source 升级为 merged,report_year 取巨潮的「报告时间」。

    关键口径:report_year 是**利润归属年**,不是公告年。
    夹具里这条是「2024-06-15 公告、派息 11.6 元」,巨潮给的报告时间是
    「2023年报」→ report_year 必须是 2023(分的是 2023 年的利润)。
    """
    fx = json.loads(FIXTURE.read_text(encoding="utf-8"))
    with _patch_ak(fx):
        events = fetch_capital_change_events("000423")
    by_date = {e["event_date"]: e for e in events}
    matched = by_date["2024-06-15"]
    assert matched["event_type"] == "cash_dividend"
    assert matched["cash_per_10_shares"] == 11.6
    assert matched["report_year"] == 2023   # 来自 cninfo.报告时间 "2023年报"
    assert matched["ex_date"] == "2024-06-20"
    assert matched["source"] == "merged"


def test_unmatched_cash_dividend_is_dropped_not_guessed():
    """匹配不上巨潮的**现金**分红事件被丢弃,而不是拿公告年猜。

    公告年 ≠ 利润归属年 ——「2025 年度分配」公告于 2026 年年中,分的是 2025
    年的利润。猜错会让分红率静默算错,宁可少一条(分析会明显降级:
    连续分红年限 0)也不要错值。
    """
    fx = json.loads(FIXTURE.read_text(encoding="utf-8"))
    with _patch_ak(fx):
        events = fetch_capital_change_events("000423")
    # 夹具里 2023-06-15 那条(派息 7.8)匹配不上巨潮 → 被丢弃
    assert "2023-06-15" not in {e["event_date"] for e in events}
    assert len(events) == 1


def test_cash_dividend_matched_by_payout_amount_when_date_differs():
    """日期对不上时,按「每 10 股派息额」二次匹配 → 仍能拿到正确的利润归属年。

    场景:东财记的是预案公告日,巨潮记的是实施公告日,两者可能差几天/几周。
    """
    fx = {
        "eastmoney_dividend": [
            {"公告日期": "2024-06-03", "送股": 0.0, "转增": 0.0, "派息": 11.6,
             "进度": "实施", "除权除息日": "2024-06-20",
             "股权登记日": "2024-06-19", "红股上市日": None},
        ],
        "eastmoney_allotment": [],
        "cninfo_dividend": [
            {"实施方案公告日期": "2024-06-15", "分红类型": "年度分红",
             "送股比例": "0.0", "转增比例": "0.0", "派息比例": "11.6",
             "股权登记日": "2024-06-19", "除权日": "2024-06-20",
             "派息日": "2024-06-20", "股份到账日": None,
             "实施方案分红说明": "10派11.6元(含税)", "报告时间": "2023年报"},
        ],
        "cninfo_allotment": [],
    }
    with _patch_ak(fx):
        events = fetch_capital_change_events("000423")
    assert len(events) == 1, "按派息额应能匹配上,不该被丢弃"
    assert events[0]["report_year"] == 2023
    assert events[0]["source"] == "merged"


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("11.6", 11.6),                    # 裸数字(巨潮「派息比例」列的实际形态)
        ("10派11.6元(含税)", 11.6),
        ("10转2派1.5元", 1.5),
        ("10送3转2派1元", 1.0),
        ("", None),
        (None, None),
    ],
)
def test_parse_cninfo_payout_per_10(raw, expected):
    """巨潮「派息比例」的各种写法都要能解析出每 10 股派息额。"""
    from src.tools.capital_change_fetcher import _parse_cninfo_payout_per_10

    assert _parse_cninfo_payout_per_10(raw) == expected


def test_fetch_returns_empty_when_no_data():
    empty = {
        "eastmoney_dividend": [], "eastmoney_allotment": [],
        "cninfo_dividend": [], "cninfo_allotment": [],
    }
    with _patch_ak(empty):
        events = fetch_capital_change_events("000423")
    assert events == []


def test_fetch_infers_event_type_from_fields():
    fx = {
        "eastmoney_dividend": [
            {"公告日期": "2020-06-15", "送股": 5.0, "转增": 0.0, "派息": 0.0,
             "进度": "实施", "除权除息日": "2020-06-20", "股权登记日": "2020-06-19", "红股上市日": "2020-06-22"},
        ],
        "eastmoney_allotment": [],
        "cninfo_dividend": [],
        "cninfo_allotment": [],
    }
    with _patch_ak(fx):
        events = fetch_capital_change_events("000423")
    assert len(events) == 1
    assert events[0]["event_type"] == "bonus_share"
    assert events[0]["bonus_shares_per_10"] == 5.0
    assert events[0]["source"] == "eastmoney"


def test_fetch_combines_cash_and_bonus():
    """派现 + 送股的事件,能从巨潮拿到利润归属年就完整保留。"""
    fx = {
        "eastmoney_dividend": [
            {"公告日期": "2021-06-15", "送股": 3.0, "转增": 0.0, "派息": 5.0,
             "进度": "实施", "除权除息日": "2021-06-20", "股权登记日": "2021-06-19", "红股上市日": "2021-06-22"},
        ],
        "eastmoney_allotment": [],
        "cninfo_dividend": [
            {"实施方案公告日期": "2021-06-15", "分红类型": "年度分红",
             "送股比例": "10送3股", "转增比例": "0.0", "派息比例": "5.0",
             "股权登记日": "2021-06-19", "除权日": "2021-06-20",
             "派息日": "2021-06-20", "股份到账日": None,
             "实施方案分红说明": "10送3股派5元(含税)", "报告时间": "2020年报"},
        ],
        "cninfo_allotment": [],
    }
    with _patch_ak(fx):
        events = fetch_capital_change_events("000423")
    assert events[0]["event_type"] == "combination"
    assert events[0]["cash_per_10_shares"] == 5.0
    assert events[0]["bonus_shares_per_10"] == 3.0
    assert events[0]["report_year"] == 2020


def test_fetch_propagates_company_name_when_provided():
    """Passing company_name=... should stamp it onto every emitted event."""
    fx = {
        "eastmoney_dividend": [
            {"公告日期": "2022-06-15", "送股": 3.0, "转增": 0.0, "派息": 0.0,
             "进度": "实施", "除权除息日": "2022-06-20", "股权登记日": "2022-06-19", "红股上市日": "2022-06-22"},
            {"公告日期": "2023-06-15", "送股": 0.0, "转增": 0.0, "派息": 7.0,
             "进度": "实施", "除权除息日": "2023-06-20", "股权登记日": "2023-06-19", "红股上市日": "2023-06-22"},
        ],
        "eastmoney_allotment": [],
        "cninfo_dividend": [
            {"实施方案公告日期": "2023-06-15", "分红类型": "年度分红",
             "送股比例": "0.0", "转增比例": "0.0", "派息比例": "7.0",
             "股权登记日": "2023-06-19", "除权日": "2023-06-20",
             "派息日": "2023-06-20", "股份到账日": None,
             "实施方案分红说明": "10派7元(含税)", "报告时间": "2022年报"},
        ],
        "cninfo_allotment": [],
    }
    with _patch_ak(fx):
        events = fetch_capital_change_events(
            "000423", company_name="东阿阿胶",
        )
    # 送股事件(无现金)保留;派现事件匹配上巨潮 → 保留
    assert len(events) == 2
    for ev in events:
        assert ev["company_name"] == "东阿阿胶", (
            f"company_name should be propagated; got {ev['company_name']!r}"
        )


def test_fetch_defaults_company_name_to_empty_string():
    """When company_name is omitted, each event should default to empty string."""
    fx = {
        "eastmoney_dividend": [
            {"公告日期": "2022-06-15", "送股": 3.0, "转增": 0.0, "派息": 0.0,
             "进度": "实施", "除权除息日": "2022-06-20", "股权登记日": "2022-06-19", "红股上市日": "2022-06-22"},
        ],
        "eastmoney_allotment": [],
        "cninfo_dividend": [],
        "cninfo_allotment": [],
    }
    with _patch_ak(fx):
        events = fetch_capital_change_events("000423")
    assert len(events) == 1
    assert events[0]["company_name"] == ""


# ============================================================
# _report_year_from_cninfo — 解析巨潮「报告时间」字段
# ============================================================

class TestReportYearFromCninfo:
    """直接覆盖 4 种报告期格式 + 兜底分支。"""

    def _fb(self):
        # 兜底回退：与 fetcher 调用约定一致
        return date(2024, 6, 15)

    def test_annual_report(self):
        assert _report_year_from_cninfo("2023年报", self._fb()) == 2023

    def test_half_year_report(self):
        assert _report_year_from_cninfo("2023中报", self._fb()) == 2023

    def test_q1_report(self):
        assert _report_year_from_cninfo("2023一季报", self._fb()) == 2023

    def test_q3_report(self):
        assert _report_year_from_cninfo("2023三季报", self._fb()) == 2023

    def test_annual_with_extra_suffix(self):
        assert _report_year_from_cninfo("2023年报分配", self._fb()) == 2023

    def test_none_falls_back_to_fallback_date_year(self):
        assert _report_year_from_cninfo(None, date(2024, 6, 15)) == 2024

    def test_empty_string_falls_back_to_fallback_date_year(self):
        assert _report_year_from_cninfo("", date(2024, 6, 15)) == 2024

    def test_none_fallback_date_returns_zero(self):
        assert _report_year_from_cninfo(None, None) == 0

    def test_unparseable_string_falls_back(self):
        # 不是已知 4 种 token，也无法拆出 4 位数字年份
        assert _report_year_from_cninfo("不规则文本", date(2024, 6, 15)) == 2024


# ============================================================
# _infer_event_type — 通过 fetcher 入口间接覆盖 capitalized_share 分支
# ============================================================

def test_fetch_emits_capitalized_share_event():
    """送股=0, 转增>0, 派息=0 → event_type='capitalized_share'。

    对应 _infer_event_type 第 3 个分支（cash=0, bonus=0, capitalized>0）。
    """
    fx = {
        "eastmoney_dividend": [
            {"公告日期": "2023-06-15", "送股": 0.0, "转增": 5.0, "派息": 0.0,
             "进度": "实施", "除权除息日": "2023-06-20",
             "股权登记日": "2023-06-19", "红股上市日": "2023-06-22"},
        ],
        "eastmoney_allotment": [],
        "cninfo_dividend": [],
        "cninfo_allotment": [],
    }
    with _patch_ak(fx):
        events = fetch_capital_change_events("000423")
    assert len(events) == 1
    ev = events[0]
    assert ev["event_type"] == "capitalized_share"
    assert ev["capitalized_shares_per_10"] == 5.0
    assert ev["cash_per_10_shares"] is None
    assert ev["bonus_shares_per_10"] is None
    assert ev["source"] == "eastmoney"


def test_fetch_emits_allotment_event():
    """Eastmoney 配股接口单行 → event_type='allotment'，解析配股比例/价格。"""
    fx = {
        "eastmoney_dividend": [],
        "eastmoney_allotment": [
            {"公告日期": "2023-04-01", "配股比例": "10配3", "配股价格": 15.5,
             "进度": "实施", "除权除息日": "2023-04-05", "股权登记日": "2023-04-04"},
        ],
        "cninfo_dividend": [],
        "cninfo_allotment": [],
    }
    with _patch_ak(fx):
        events = fetch_capital_change_events("000423")
    assert len(events) == 1
    ev = events[0]
    assert ev["event_type"] == "allotment"
    assert ev["allotment_ratio_per_10"] == 3.0
    assert ev["allotment_price"] == 15.5
    assert ev["cash_per_10_shares"] is None
    assert ev["bonus_shares_per_10"] is None
    assert ev["capitalized_shares_per_10"] is None
    assert ev["source"] == "eastmoney"


def test_fetch_allotment_zero_price_yields_none():
    """配股价格解析失败（0/NaN）时必须落为 None，不写入 0.0。"""
    fx = {
        "eastmoney_dividend": [],
        "eastmoney_allotment": [
            {"公告日期": "2023-04-01", "配股比例": "10配3", "配股价格": 0,
             "进度": "实施", "除权除息日": None, "股权登记日": None},
        ],
        "cninfo_dividend": [],
        "cninfo_allotment": [],
    }
    with _patch_ak(fx):
        events = fetch_capital_change_events("000423")
    assert events[0]["allotment_price"] is None


# ──────────────────────────────────────────────────────────────────────────────
# persist_dividend_to_db:company_name 不能写空串
# ──────────────────────────────────────────────────────────────────────────────
#
# 历史问题:INSERT 的 company_name 位置硬编码 '' —— 同一公司在
# consolidated_balance_sheet 里是「河南羚锐制药股份有限公司」,在
# capital_change_events 里却是 ''。任何按 company_name 查分红事件的
# 逻辑都会漏掉这批数据。


def test_persist_uses_provided_company_name():
    """显式传入 company_name 时,INSERT 应写入该值。"""
    from unittest.mock import MagicMock as _M, patch as _p
    from src.tools import download_cninfo_reports as mod

    fake_conn = _M()
    # share_structure 查询 → 空;去重查询 → None(未存在)
    fake_conn.execute.return_value.fetchall.return_value = []
    fake_conn.execute.return_value.fetchone.return_value = None

    with _p("src.db.db_connector.get_db") as _gd:
        _gd.return_value.sql = fake_conn
        events = [{
            "report_year": 2024,
            "cash_per_10_shares": 9.0,
            "total_shares": 567_143_992,
            "event_date": "2025-06-01",
            "announcement_title": "2024年年度权益分派实施公告",
        }]
        inserted = mod.persist_dividend_to_db(
            "600285", events, source="cninfo",
            company_name="河南羚锐制药股份有限公司",
        )

    assert inserted == 1
    # 找到 INSERT 语句的调用,检查参数里 company_name 不是空串
    insert_calls = [
        c for c in fake_conn.execute.call_args_list
        if isinstance(c[0][0], str) and "INSERT INTO capital_change_events" in c[0][0]
    ]
    assert insert_calls, "应执行过 INSERT"
    params = insert_calls[0][0][1]
    assert "河南羚锐制药股份有限公司" in params, (
        f"company_name 应写入真实公司名,实际 params={params}"
    )


def test_persist_derives_company_name_from_db_when_not_given():
    """未传 company_name 时,从已入库的财报表反查(而不是写空串)。"""
    from unittest.mock import MagicMock as _M, patch as _p
    from src.tools import download_cninfo_reports as mod

    fake_conn = _M()

    def _execute(sql, params=None):
        # share_structure 查询
        if "share_structure" in sql:
            r = _M()
            r.fetchall.return_value = []
            return r
        # company_name 反查(consolidated_balance_sheet)
        if "consolidated_balance_sheet" in sql:
            r = _M()
            r.fetchone.return_value = ("河南羚锐制药股份有限公司",)
            return r
        # 去重查询
        r = _M()
        r.fetchone.return_value = None
        return r

    fake_conn.execute.side_effect = _execute

    with _p("src.db.db_connector.get_db") as _gd:
        _gd.return_value.sql = fake_conn
        events = [{
            "report_year": 2024,
            "cash_per_10_shares": 9.0,
            "event_date": "2025-06-01",
        }]
        inserted = mod.persist_dividend_to_db("600285", events, source="cninfo")

    assert inserted == 1
    insert_calls = [
        c for c in fake_conn.execute.call_args_list
        if isinstance(c[0][0], str) and "INSERT INTO capital_change_events" in c[0][0]
    ]
    assert insert_calls
    params = insert_calls[0][0][1]
    assert "河南羚锐制药股份有限公司" in params, (
        f"未传时应从 DB 反查公司名,实际 params={params}"
    )
    assert "" not in params[:1], "company_name 不应为空串"


def test_persist_dividend_distinguishes_date_and_distribution_kind(monkeypatch):
    from src.db import db_connector
    from src.tools.download_cninfo_reports import persist_dividend_to_db

    with db_connector.DatabaseConnector("duckdb", ":memory:") as connector:
        connector.create_tables()
        monkeypatch.setattr(db_connector, "get_db", lambda: connector)
        event = {
            "report_year": 2024, "event_date": "2025-06-01",
            "cash_per_10_shares": 9, "dividend_kind": "annual",
        }
        separate_date = {**event, "event_date": "2025-06-02"}
        separate_kind = {**event, "dividend_kind": "interim"}
        assert persist_dividend_to_db(
            "000001", [event, separate_date, separate_kind], company_name="A",
        ) == 3
        assert persist_dividend_to_db(
            "000001", [{**event, "cash_per_10_shares": 10}], company_name="A",
        ) == 0
        rows = connector.execute(
            "SELECT dividend_kind, cash_per_10_shares FROM capital_change_events "
            "ORDER BY event_date, dividend_kind",
        ).fetchall()
        assert rows == [("annual", 10), ("interim", 9), ("annual", 9)]


def test_dividend_history_normalizes_payout_units(monkeypatch):
    import pandas as pd
    from src.tools import market_data_tool

    frame = pd.DataFrame([
        {"公告日期": "2025-06-01", "派息": 6.0},
        {"公告日期": "2024-06-01", "派息(税前)(元)": 9.0},
    ])
    monkeypatch.setattr(
        market_data_tool.ak, "stock_history_dividend_detail",
        lambda symbol, indicator: frame if indicator == "分红" else pd.DataFrame(),
    )
    assert [record["cash_per_share"] for record in market_data_tool.get_dividend_history("000001")] == [
        0.6, 0.9,
    ]
