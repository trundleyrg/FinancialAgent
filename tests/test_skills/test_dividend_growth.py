"""固定分红成长区块，覆盖财报窗口、质量判断和两条报告路径。"""

import pytest

from src.graph.result_persister import build_markdown_report
from src.skills.dividend.dividend_report import build_dividend_report
from src.skills.dividend.dividend_sustainability import compute_sustainability


def _data():
    history, events, shares = {}, {}, {}
    for year in range(2015, 2026):
        y = str(year)
        factor = 1.1 ** (year - 2015)
        history[y] = {"basic_eps": 2 * factor, "net_cash_from_operations": 300 * factor,
                      "cash_for_fixed_assets": 100 * factor}
        shares[y] = 100
        events[y] = [{"event_type": "cash_dividend", "cash_per_10_shares": 10 * factor}]
    return history, events, shares


def _growth(*args):
    return compute_sustainability(*args)["dividend_sustainability"]["growth"]


def test_extra_years_only_affect_fixed_windows():
    history, events, shares = _data()
    main = {y: row for y, row in history.items() if y >= "2020"}
    main["2026"] = {"report_period": "Q3"}
    facts = compute_sustainability(main, events, shares, growth_summary=history)
    assert facts["window"]["years"] == list(main)
    ds = facts["dividend_sustainability"]
    assert len(ds["by_year"]) == 7
    growth = ds["growth"]
    assert [row["years"] for row in growth["windows"]] == [5, 3, 5, 10]
    for row in growth["windows"]:
        assert row["end"] == "2025"
        assert [row[key] for key in ("dps", "eps", "fcfps", "total")] == [10] * 4
    assert "增长较稳" in growth["quality"]
    assert growth["stats"]["rise_pct"] == 100


def test_missing_years_are_neither_zero_nor_adjacent():
    history, events, shares = _data()
    del history["2019"]
    del events["2022"]
    growth = _growth(history, events, shares)
    assert growth["windows"][1]["dps"] is None
    assert growth["stats"]["unknown_years"] == ["2019", "2022"]
    assert growth["stats"]["pairs"] == 6
    assert growth["stats"]["cuts"] == 0
    assert "证据不足" in growth["quality"]


def test_only_interim_or_cash_flow_fallback_is_not_a_full_year():
    history, events, shares = _data()
    events["2025"][0]["dividend_kind"] = "q3"
    history["2025"]["cash_for_dividend_and_interest"] = 900
    for source in (events, None):
        growth = _growth(history, source, shares)
        assert all(w["dps"] is None and w["total"] is None for w in growth["windows"])
        assert "暂无法判断" in growth["quality"]


def test_split_and_mixed_announcement_units():
    history, events, shares = _data()
    events["2022"][0]["capitalized_shares_per_10"] = 10
    events["2025"] = [
        {"event_type": "cash_dividend", "cash_per_10_shares": 5, "dividend_kind": "interim"},
        {"event_type": "cash_dividend", "cash_dividend_total": 50, "dividend_kind": "annual"},
    ]
    row = _growth(history, events, shares)["windows"][1]
    assert row["dps"] == pytest.approx(((2 / 1.1**7)**(1/3) - 1)*100, abs=0.01)
    assert row["eps"] == row["fcfps"] == pytest.approx((1.1 * 2**(1/3) - 1)*100, abs=0.01)
    assert row["total"] < row["dps"]


@pytest.mark.parametrize("field, value, expected", [
    ("basic_eps", 3, "核查是否依赖提高分红率"),
    ("basic_eps", -1, "盈利支撑偏弱"),
    ("net_cash_from_operations", 0, "现金支撑偏弱"),
    ("cash_for_fixed_assets", None, "支撑程度待核实"),
])
def test_quality_requires_earnings_and_cash(field, value, expected):
    history, events, shares = _data()
    history["2025"][field] = value
    assert expected in _growth(history, events, shares)["quality"]


def test_cut_and_report_replay_preserve_main_tables(tmp_path):
    history, events, shares = _data()
    events["2023"][0]["cash_per_10_shares"] = events["2022"][0]["cash_per_10_shares"] * 0.7
    facts = compute_sustainability(history, events, shares)
    growth = facts["dividend_sustainability"]["growth"]
    assert growth["stats"]["max_cut_pct"] == 30
    assert growth["stats"]["cuts"] == 1
    assert "稳定性有限" in growth["quality"]
    md = build_dividend_report({}, facts=facts, company_name="样本", stock_code="000001",
                               report_year=2025, report_period="FY")
    assert md.index("### 汇总") < md.index("### 逐年数据") < md.index("### 分红成长质量")
    path = tmp_path / "report.md"
    path.write_text(md, encoding="utf-8")
    for data in ({"facts": facts}, {"report_path": str(path)}):
        report = build_markdown_report({"dividend_analysis": data})
        for item in ("2015–2025（10年）", "最大降幅 30.00%", "每股自由现金流 CAGR", growth["quality"]):
            assert item in report and item in md


def test_main_table_effective_span_and_strict_endpoints():
    history, events, shares = _data()
    del events["2015"]
    ds = compute_sustainability(history, events, shares)["dividend_sustainability"]
    assert ds["summary"]["dps_cagr_window"] == ["2016", "2025"]
    assert ds["growth"]["windows"][0]["dps"] is None
    assert ds["growth"]["windows"][-1]["dps"] is None


def test_exact_shares_required_and_small_changes_filtered():
    history, events, shares = _data()
    events["2016"][0]["cash_per_10_shares"] = 10.1
    growth = compute_sustainability(history, events, shares, growth_shares={2025: 100})[
        "dividend_sustainability"
    ]["growth"]
    assert growth["windows"][0]["fcfps"] is None
    assert growth["stats"]["rises"] == 9
    assert "支撑程度待核实" in growth["quality"]


def test_supplementary_query_keeps_main_input_unchanged(monkeypatch):
    from src.skills.dividend import dividend_skill

    raw = {"2025": {"consolidated_income_statement": {"basic_eps": 2}}}
    monkeypatch.setattr(dividend_skill, "get_db", lambda: object())
    monkeypatch.setattr(dividend_skill.ShareStructureRepository, "annual_totals",
                        lambda *args: {2015: 100, 2025: 200})

    def query(self, key, table, start, end):
        assert (key.stock_code, key.period, start, end) == ("000001", "FY", 2015, 2024)
        if table == "consolidated_income_statement":
            return {2015: {"basic_eps": 1}}
        return {2015: {"net_cash_from_operations": 300, "cash_for_fixed_assets": 100}}

    monkeypatch.setattr(dividend_skill.StatementRepository, "get_multi_year_statement", query)
    history, shares = dividend_skill._growth_inputs("000001", raw, 2015, 2025)
    assert list(raw) == ["2025"]
    assert history["2015"]["basic_eps"] == 1
    assert history["2025"]["basic_eps"] == 2
    assert history["2015"]["cash_for_fixed_assets"] == 100
    assert shares == {2015: 100, 2025: 200}


def test_no_full_year_still_explains_metrics():
    facts = compute_sustainability({"2026": {"report_period": "H1"}})
    md = build_markdown_report({"dividend_analysis": {"facts": facts}})
    assert "每股自由现金流 CAGR" in md
    assert "缺少完整年报" in md
    assert "近10年" not in md
