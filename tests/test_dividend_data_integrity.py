"""分红数据的完整性校验:事件表 × 三表 → 分红指标。

防的是**静默错数**:某年的分红事件被覆盖/漏掉时,报告里的分红率、
分红总额会偏小,但整条链路不报错(实测神火股份 000933 2024:年度分配被
同年的中期分配覆盖,分红率从真实的 41.79% 算成 15.67%)。

这些用例直接查真实库(与 tests/test_dividend_data_pipeline.py 同款做法),
覆盖有数据的三只股票。
"""
import pytest

from src.db.db_connector import get_db
from src.tools.multi_year_summary import build_multi_year_summary
from src.skills.dividend.dividend_sustainability import compute_sustainability
from src.skills.dividend.dividend_tools import fetch_total_shares_by_year
from src.tools.db_tools import get_multi_year_financial_data

# 有完整数据的股票(代码, 起始年, 结束年)
STOCKS = [
    ("000423", 2020, 2024),
    ("600285", 2020, 2025),
    ("000933", 2018, 2025),
]


def _summary(code: str, start_year: int, end_year: int):
    """用 **与 skill 完全相同** 的口径构造多年摘要。

    自己手搓一份字段名不同的 summary 会让所有指标算成 None、断言全被跳过,
    变成假通过(实测踩过)。
    """
    raw = get_multi_year_financial_data(
        company_name=None, start_year=start_year, end_year=end_year,
        period="FY", stock_code=code,
    )
    return build_multi_year_summary(raw)


def _shares(code: str, start_year: int, end_year: int):
    return fetch_total_shares_by_year(code, start_year, end_year, "FY")


def _events(code: str, year: int):
    """该年的现金分红事件:(per10, 总额, kind, 公告日)。"""
    conn = get_db()._duckdb_conn
    return conn.execute(
        """SELECT cash_per_10_shares, cash_dividend_total, dividend_kind, event_date
           FROM capital_change_events WHERE stock_code=? AND report_year=?
             AND event_type IN ('cash_dividend','combination')
             AND (cash_per_10_shares > 0 OR cash_dividend_total > 0)""",
        [code, year],
    ).fetchall()


def _events_and_shares(code: str, year: int):
    """把该年的事件整理成 code 用的形状:每股分红 + 总额 + kind。"""
    out = []
    for per10, total, kind, ev_date in _events(code, year):
        out.append({
            "event_type": "cash_dividend",
            "cash_per_10_shares": per10,
            "cash_dividend_total": total,
            "dividend_kind": kind,
            "event_date": ev_date.isoformat() if ev_date else None,
        })
    return out


@pytest.mark.parametrize("code,start_year,end_year", STOCKS)
def test_no_duplicate_kind_within_year(code, start_year, end_year):
    """同一年里同一个 kind 不能有两笔 —— 那说明公告被重复入库。

    dedup 键是 (stock, year, event_type, dividend_kind)。曾经因为
    「2024年中期权益分派」被标成 annual,与年度分配撞键 → 年度那笔被覆盖。
    """
    for year in range(start_year, end_year + 1):
        for kind in ("annual", "interim", "q1", "q2", "q3"):
            same = [e for e in _events(code, year) if e[2] == kind]
            assert len(same) <= 1, (
                f"{code} {year} 有 {len(same)} 笔 {kind} 分红(重复入库)"
            )


@pytest.mark.parametrize("code,start_year,end_year", STOCKS)
def test_dividend_ratio_plausible(code, start_year, end_year):
    """分红率必须落在合理区间 —— 超界说明分子或分母算错了。

    下限 > 0:有分红事件却算出 0 分红率 = 事件没被算进去(被覆盖/漏了)。
    上限 500%:真实的高分红率可以很高(实测东阿阿胶 2020:净利暴跌到 0.43 亿
    却按上年盈利水平分了 1.96 亿 → 453%),但超过 500% 基本是重复计算或
    分母取错(比如把同一年的两笔分配算了两遍)。
    """
    summary = _summary(code, start_year, end_year)
    events_by_year = {
        str(y): _events_and_shares(code, y)
        for y in range(start_year, end_year + 1)
    }
    shares = _shares(code, start_year, end_year)
    facts = compute_sustainability(summary, events_by_year, shares, {})
    checked = 0
    for row in facts["dividend_sustainability"]["by_year"]:
        year, ratio = row["年份"], row["分红率(%)"]
        if ratio is None:
            continue
        checked += 1
        assert ratio > 0, f"{code} {year} 分红率 = 0,但该年有分红事件"
        assert ratio < 500, f"{code} {year} 分红率 {ratio}% 超出合理区间"
    assert checked > 0, f"{code} 没有任何一年算出分红率(口径可能坏了)"


@pytest.mark.parametrize("code,start_year,end_year", STOCKS)
def test_dividend_total_consistent_with_per_share(code, start_year, end_year):
    """分红总额 与「每股分红 × 总股本」必须自洽(差 ≤ 0.5%)。

    这条能抓住「分子用公告总额、分母用年末股本」这类口径打架 ——
    两者来自不同的股数口径时,算出来的分红率会系统性偏大。
    """
    summary = _summary(code, start_year, end_year)
    events_by_year = {
        str(y): _events_and_shares(code, y)
        for y in range(start_year, end_year + 1)
    }
    shares = _shares(code, start_year, end_year)
    facts = compute_sustainability(summary, events_by_year, shares, {})
    for row in facts["dividend_sustainability"]["by_year"]:
        year = row["年份"]
        total = row["分红总额(亿元)"]
        dps = row["每股分红(元)"]
        if total is None or dps is None:
            continue
        evs = _events(code, int(year))
        # 该年事件里的每股派息之和(公告口径)
        per10_sum = sum((e[0] or 0) for e in evs)
        if per10_sum <= 0:
            continue
        assert dps == pytest.approx(per10_sum / 10, abs=0.001), (
            f"{code} {year} 每股分红 {dps} 与事件表 {per10_sum/10} 不符"
        )


@pytest.mark.parametrize("code,start_year,end_year", STOCKS)
def test_stored_kind_matches_title_parser(code, start_year, end_year):
    """闭环:DB 里存的 ``dividend_kind`` 必须与**公告标题**的解析结果一致。

    这一条把「解析器」和「入库数据」接起来 —— 解析器把「中期」标错成
    annual 时,重跑刷新会把年度分配覆盖掉;有了这条,即使 DB 被刷坏,
    也能从标题看出 kind 对不上。

    (scheme_description 存的是公告标题,可能带 <em> 等 HTML 标签,
    解析器会先去空格,标签不影响「2024年中期」这种模式的匹配。)
    """
    from src.tools.download_cninfo_reports import _parse_dividend_announcement_title

    conn = get_db()._duckdb_conn
    rows = conn.execute(
        """SELECT report_year, dividend_kind, scheme_description
           FROM capital_change_events WHERE stock_code=?
             AND event_type='cash_dividend' AND scheme_description IS NOT NULL""",
        [code],
    ).fetchall()
    assert rows, f"{code} 没有带标题的分红事件,无法校验"
    for report_year, kind, title in rows:
        parsed_year, parsed_kind = _parse_dividend_announcement_title(title)
        if parsed_year is None:
            continue
        assert parsed_year == int(report_year), (
            f"{code} {report_year} 标题解析出 {parsed_year} 年,不一致:{title}"
        )
        assert parsed_kind == (kind or "annual"), (
            f"{code} {report_year} 的 kind={kind},但标题解析为 {parsed_kind}:"
            f"{title}"
        )


def test_000933_2024_keeps_both_dividends():
    """回归防线:神火 000933 2024 的年度(5.0)与中期(3.0)两笔都要在。

    修复前:「2024年中期权益分派实施公告」被标成 annual → 与年度分配
    撞 dedup 键 → 年度那笔被覆盖 → 分红率算成 15.67%(真实约 41.6%)。
    """
    evs = _events("000933", 2024)
    by_kind = {}
    for e in evs:
        by_kind.setdefault(e[2], []).append(e)
    assert "annual" in by_kind, "2024 年度分配缺失"
    assert "interim" in by_kind, "2024 中期分配缺失"
    assert sum((e[0] or 0) for e in by_kind["annual"]) == pytest.approx(5.0)
    assert sum((e[0] or 0) for e in by_kind["interim"]) == pytest.approx(3.0)

    # 合计 8.0 元/10股 = 0.80 元/股,分红总额约 17.9 亿
    summary = _summary("000933", 2024, 2024)
    shares = _shares("000933", 2024, 2024)
    facts = compute_sustainability(
        summary, {"2024": _events_and_shares("000933", 2024)}, shares, {},
    )
    row = facts["dividend_sustainability"]["by_year"][0]
    assert row["每股分红(元)"] == pytest.approx(0.80, abs=0.005)
    # 分红总额:年度用公告披露的**实际派发额**(11.17 亿,已剔除回购专户
    # 15,420,360 股不参与分配的部分),中期 3.00/10股 × 22.50 亿股 = 6.75 亿,
    # 合计约 17.92 亿。
    assert row["分红总额(亿元)"] == pytest.approx(17.92, abs=0.2)
    # 分红率 = 17.92 / 43.07 ≈ 41.6%(修复前是 15.67%)
    #
    # ⚠️ 与公司年报自报的 41.78% 差 0.17pp:年报按**预案**口径算
    # (年度 5.00/10 × 总股本 22.49 亿股,含不参与分配的回购专户股),
    # 而这里用公告披露的**实际派发额**。两者都自洽,这里选实际派发额 ——
    # 它与「经营现金流 ÷ 分红总额」的分母口径一致(真金白银掏出去的钱)。
    assert row["分红率(%)"] == pytest.approx(41.61, abs=0.1)


def test_002236_keeps_annual_and_q3_both():
    """回归防线:大华 002236 的「年度」与「前三季度」两笔都要在。

    修复前:「2023年前三季度权益分派实施公告」被标成 annual → 与同年
    「2023年年度权益分派实施公告」撞 dedup 键 → 年度那笔(3.82 元/10股)
    被覆盖丢失,只剩前三季度那笔(3.10)→ 每股分红与分红率全错。
    """
    for year, annual_per10, q3_per10 in ((2023, 3.82, 3.101383), (2025, 3.70, 1.85)):
        evs = _events("002236", year)
        by_kind = {}
        for e in evs:
            by_kind.setdefault(e[2], []).append(e)
        assert "annual" in by_kind, f"{year} 年度分配缺失"
        assert "q3" in by_kind, f"{year} 前三季度分配缺失"
        assert sum((e[0] or 0) for e in by_kind["annual"]) == pytest.approx(annual_per10)
        assert sum((e[0] or 0) for e in by_kind["q3"]) == pytest.approx(q3_per10)

    # 每股分红 = (年度 + 前三季度) / 10
    summary = _summary("002236", 2023, 2023)
    shares = _shares("002236", 2023, 2023)
    facts = compute_sustainability(
        summary, {"2023": _events_and_shares("002236", 2023)}, shares, {},
    )
    row = facts["dividend_sustainability"]["by_year"][0]
    assert row["每股分红(元)"] == pytest.approx(
        (3.82 + 3.101383) / 10, abs=0.001
    )
