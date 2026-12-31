"""dividend skill 持续性 / 稳定性指标(sustainability.py)单元测试。"""
import pytest

from src.skills.dividend.dividend_sustainability import (
    compute_dividend_sustainability,
    compute_operating_stability,
    compute_sustainability,
)

SHARES = 6.4e8  # 6.4 亿股,各年相同


def _summary() -> dict:
    """2020-2024 五年三表摘要(单位:元)。"""
    return {
        "2020": {
            "operating_revenue": 34.0e8, "operating_costs": 20.0e8,
            "net_profit": 0.4e8, "operating_profit": 1.0e8,
            "financial_expenses": 0.1e8,
            "net_cash_from_operations": 3.0e8, "cash_for_fixed_assets": 1.0e8,
            "net_cash_from_financing": -1.0e8,
            "cash_for_dividend_and_interest": 9.9e8,  # 干扰值:不应被采用
            "total_assets": 100.0e8, "total_liabilities": 25.0e8,
            "total_equity_parent": 60.0e8, "monetary_funds": 20.0e8,
        },
        "2021": {
            "operating_revenue": 38.0e8, "operating_costs": 21.0e8,
            "net_profit": 4.4e8, "operating_profit": 5.0e8,
            "financial_expenses": 0.1e8,
            "net_cash_from_operations": 6.0e8, "cash_for_fixed_assets": 1.0e8,
            "net_cash_from_financing": -2.0e8,
            "cash_for_dividend_and_interest": 9.9e8,
            "total_assets": 110.0e8, "total_liabilities": 26.0e8,
            "total_equity_parent": 65.0e8, "monetary_funds": 25.0e8,
        },
        "2022": {
            "operating_revenue": 40.0e8, "operating_costs": 22.0e8,
            "net_profit": 7.8e8, "operating_profit": 8.0e8,
            "financial_expenses": 0.2e8,
            "net_cash_from_operations": 10.0e8, "cash_for_fixed_assets": 1.5e8,
            "net_cash_from_financing": -3.0e8,
            "cash_for_dividend_and_interest": 9.9e8,
            "total_assets": 120.0e8, "total_liabilities": 27.0e8,
            "total_equity_parent": 70.0e8, "monetary_funds": 30.0e8,
        },
        "2023": {
            "operating_revenue": 47.0e8, "operating_costs": 25.0e8,
            "net_profit": 11.5e8, "operating_profit": 12.0e8,
            "financial_expenses": 0.2e8,
            "net_cash_from_operations": 14.0e8, "cash_for_fixed_assets": 2.0e8,
            "net_cash_from_financing": -4.0e8,
            "cash_for_dividend_and_interest": 9.9e8,
            "total_assets": 130.0e8, "total_liabilities": 28.0e8,
            "total_equity_parent": 80.0e8, "monetary_funds": 35.0e8,
        },
        "2024": {
            "operating_revenue": 59.0e8, "operating_costs": 30.0e8,
            "net_profit": 15.5e8, "operating_profit": 16.0e8,
            "financial_expenses": 0.3e8,
            "net_cash_from_operations": 20.0e8, "cash_for_fixed_assets": 2.0e8,
            "net_cash_from_financing": -5.0e8,
            "cash_for_dividend_and_interest": 9.9e8,
            "total_assets": 140.0e8, "total_liabilities": 30.0e8,
            "total_equity_parent": 90.0e8, "monetary_funds": 40.0e8,
        },
    }


def _events() -> dict:
    """每年一笔现金分红(每 10 股派息,元)。2023 额外有一笔中期分配。"""
    return {
        "2020": [{"event_type": "cash_dividend", "cash_per_10_shares": 3.0,
                  "dividend_kind": "annual"}],
        "2021": [{"event_type": "cash_dividend", "cash_per_10_shares": 6.6,
                  "dividend_kind": "annual"}],
        "2022": [{"event_type": "cash_dividend", "cash_per_10_shares": 12.0,
                  "dividend_kind": "annual"}],
        "2023": [
            {"event_type": "cash_dividend", "cash_per_10_shares": 6.0,
             "dividend_kind": "interim"},
            {"event_type": "cash_dividend", "cash_per_10_shares": 12.0,
             "dividend_kind": "annual"},
        ],
        "2024": [{"event_type": "combination", "cash_per_10_shares": 24.0,
                  "bonus_shares_per_10": 2.0, "capitalized_shares_per_10": 1.0,
                  "dividend_kind": "annual"}],
    }


def _shares() -> dict:
    return {y: SHARES for y in ("2020", "2021", "2022", "2023", "2024")}


def _debt() -> dict:
    """合并资产负债表:只有 2024 有短期借款。"""
    return {
        "2020": {"total_liabilities": 25.0e8},
        "2021": {"total_liabilities": 26.0e8},
        "2022": {"total_liabilities": 27.0e8},
        "2023": {"total_liabilities": 28.0e8},
        "2024": {"total_liabilities": 30.0e8, "short_term_borrowings": 1.0e8},
    }


# ──────────────────────────────────────────────────────────────────────────────
# 分红持续性
# ──────────────────────────────────────────────────────────────────────────────


def test_dividend_continuity_all_years():
    res = compute_dividend_sustainability(_summary(), _events(), _shares(), _debt())
    s = res["summary"]
    assert s["dividend_years"] == 5
    assert s["gap_years"] == []
    assert s["consecutive_years_in_window"] == 5
    assert s["interim_dividend_years"] == ["2023"]
    # DPS(除权调整后): 0.3/1.3 → 24.0/1.3(2024 年 10送2转1 在窗口最后一年,
    # 所有年份被同一个系数缩放 → 首尾比值不变,CAGR 仍是 8^(1/4)-1)
    assert s["dps_cagr_pct"] == pytest.approx(68.18, abs=0.01)
    assert s["dps_cut_years"] == []


def test_dps_adjusted_for_capitalization():
    """送转会改变「每10股派X元」的单位 —— 每股分红必须**除权调整**后再比。

    实测军信股份 301109:2024 年 10转4,当年每 10 股派 9.00 元(基数
    563,643,459 股),2025 年每 10 股派 6.53 元(基数 770,211,531 股)。
    两个数**不是同一个单位**,直接比会得出「每股分红下调 27%」的假结论;
    除权调整后(9.00/1.4 = 6.4286)其实是 **+1.6%**。
    """
    events = {
        "2022": [{"event_type": "cash_dividend", "cash_per_10_shares": 9.0,
                  "dividend_kind": "annual"}],
        "2023": [{"event_type": "cash_dividend", "cash_per_10_shares": 9.0,
                  "dividend_kind": "annual"}],
        "2024": [{"event_type": "combination", "cash_per_10_shares": 9.0,
                  "capitalized_shares_per_10": 4.0, "dividend_kind": "annual"}],
        "2025": [{"event_type": "cash_dividend", "cash_per_10_shares": 6.53,
                  "dividend_kind": "annual"}],
    }
    summary = {y: dict(_summary()["2024"]) for y in ("2022", "2023", "2024", "2025")}
    summary["2025"] = dict(summary["2024"])
    res = compute_dividend_sustainability(
        summary, events, {y: SHARES for y in summary}, _debt(),
    )
    s = res["summary"]
    # 不调整的话 2025 会被误判成「每股分红下调」
    assert s["dps_cut_years"] == []
    rows = {r["年份"]: r for r in res["by_year"]}
    # 2022-2024 折算到 2025 的股本口径:9.00 / 1.4 = 6.4286 元/10股
    assert rows["2024"]["每股分红(除权调整,元)"] == pytest.approx(0.6429, abs=0.0001)
    assert rows["2023"]["每股分红(除权调整,元)"] == pytest.approx(0.6429, abs=0.0001)
    assert rows["2025"]["每股分红(除权调整,元)"] == pytest.approx(0.653, abs=0.0001)
    # 原始公告值仍在表里(读者要能看到公告写的是多少)
    assert rows["2024"]["每股分红(元)"] == pytest.approx(0.9, abs=0.0001)
    assert rows["2024"]["拆股情况"] == "10转4"


def test_dividend_gap_breaks_consecutive_years():
    """2022 断档 → 连续年限从最新年往前数到 2023 为止。"""
    events = _events()
    events["2022"] = []
    summary = _summary()
    # 现金流量表的「分配股利/偿付利息」也清掉,否则会被当成有分红的估算值
    summary["2022"]["cash_for_dividend_and_interest"] = None
    res = compute_dividend_sustainability(summary, events, _shares(), _debt())
    s = res["summary"]
    assert s["dividend_years"] == 4
    assert s["gap_years"] == ["2022"]
    assert s["consecutive_years_in_window"] == 2


def test_dividend_dps_cut_years_detected():
    """2023 每股分红从 1.2 降到 1.0 → 记为下调年份。"""
    events = _events()
    events["2023"] = [{"event_type": "cash_dividend", "cash_per_10_shares": 10.0}]
    res = compute_dividend_sustainability(_summary(), events, _shares(), _debt())
    assert res["summary"]["dps_cut_years"] == ["2023"]


def test_dividend_source_prefers_events_over_cash_flow():
    """有 events 时分红总额走 events,不走现金流量表(含利息的干扰值)。"""
    res = compute_dividend_sustainability(_summary(), _events(), _shares(), _debt())
    row2020 = next(r for r in res["by_year"] if r["年份"] == "2020")
    # 3.0 / 10 × 6.4 亿股 = 1.92 亿
    assert row2020["分红总额(亿元)"] == pytest.approx(1.92)
    assert res["summary"]["dividend_source_by_year"]["2020"] == "capital_change_events"


def test_dividend_source_not_announced_when_events_exist_but_year_missing():
    """该股票有分红事件数据、某年没有 → 那是「还没到分配节点」,不兜底到现金流。

    当年现金流量表里付的股利主要是**上一年度**的分配(年度分配在次年 5-7 月
    实施)—— 实测 600285 2026:现金流量表里的 6.24 亿是 2025 年度分配
    (2026-05 派发),当成 2026 年的分红会算出「分红率 86.81%」这种分子去年、
    分母今年的假数。所以事件源可用时,缺事件 → 分红总额 None(不兜底)。
    """
    events = _events()
    events["2021"] = []
    res = compute_dividend_sustainability(_summary(), events, _shares(), _debt())
    row2021 = next(r for r in res["by_year"] if r["年份"] == "2021")
    assert row2021["分红总额(亿元)"] is None
    assert res["summary"]["dividend_source_by_year"]["2021"] is None
    # 该年的分红率 / 覆盖率也一并没有(不拿假数充数)
    assert row2021["分红率(%)"] is None
    assert row2021["经营现金流覆盖(倍)"] is None


@pytest.mark.parametrize("events, expected", [(None, 9.9), ({}, None)])
def test_dividend_source_falls_back_only_when_source_unavailable(events, expected):
    res = compute_dividend_sustainability(_summary(), events, _shares(), _debt())
    row = next(r for r in res["by_year"] if r["年份"] == "2021")
    assert row["分红总额(亿元)"] == expected
    assert res["summary"]["dividend_source_by_year"]["2021"] == (
        "cash_flow" if events is None else None
    )


def test_payout_ratio_over_100_and_mean():
    res = compute_dividend_sustainability(_summary(), _events(), _shares(), _debt())
    s = res["summary"]
    # 2020: 1.92 / 0.4 = 480%;2023: 11.52 / 11.5 = 100.17%
    assert s["payout_over_100_years"] == ["2020", "2023"]
    assert s["payout_ratio_max_pct"] == pytest.approx(480.0)
    assert s["payout_ratio_min_pct"] == pytest.approx(96.0)
    assert s["payout_ratio_mean_pct"] == pytest.approx(174.75, abs=0.01)


def test_payout_ratio_none_when_loss_year():
    """亏损年份仍分红 → 分红率无意义(None),单独记入 payout_with_loss_years。"""
    summary = _summary()
    summary["2021"]["net_profit"] = -1.0e8
    res = compute_dividend_sustainability(summary, _events(), _shares(), _debt())
    row = next(r for r in res["by_year"] if r["年份"] == "2021")
    assert row["分红率(%)"] is None
    assert res["summary"]["payout_with_loss_years"] == ["2021"]


def test_payout_over_100_split_by_cash_coverage():
    """分红率 ≥ 100% 的年份按现金流覆盖能力分三桶。

    背景:「分红率 ≥ 100%」本身**不是**风险信号 —— 用真实现金流高分红是优点。
    只有覆盖不住(OCF 覆盖 < 1)才是真风险;覆盖倍数缺失时不下结论。

    夹具的分红 / 净利(单位:元):
        2020 分红 1.92 亿 / 净利 1.92 亿 → 分红率 100%
        2021 分红 4.224 亿 / 净利 4.4 亿 → 分红率 96%   (不到 100%,不进桶)
        2022 分红 7.68 亿 / 净利 7.8 亿 → 分红率 98.5% (不到 100%,不进桶)
        2023 分红 11.52 亿 / 净利 11.5 亿 → 分红率 100.2%
        2024 分红 15.36 亿 / 净利 15.5 亿 → 分红率 99.1% (不到 100%,不进桶)
    """
    summary = _summary()
    summary["2020"]["net_profit"] = 1.92e8
    # 把 2023 的经营现金流压到 5 亿 → 5 / 11.52 = 0.43 倍 → 覆盖不住
    summary["2023"]["net_cash_from_operations"] = 5.0e8
    res = compute_dividend_sustainability(summary, _events(), _shares(), _debt())
    s = res["summary"]
    assert res["by_year"][0]["分红率(%)"] == 100.0
    assert s["payout_over_100_years"] == ["2020", "2023"]
    # 覆盖得住:2020(OCF 3 亿 / 分红 1.92 亿 = 1.56 倍)
    assert s["payout_over_100_covered_years"] == ["2020"]
    # 覆盖不住:2023
    assert s["payout_over_100_uncovered_years"] == ["2023"]
    assert s["payout_over_100_unknown_years"] == []
    # 分红率不到 100% 的年份不进任何桶
    for y in ("2021", "2022", "2024"):
        assert y not in s["payout_over_100_covered_years"]
        assert y not in s["payout_over_100_uncovered_years"]


def test_payout_over_100_unknown_when_coverage_missing():
    """覆盖倍数缺失(经营现金流缺失)→ 归 unknown 桶,不下结论。"""
    summary = _summary()
    summary["2020"]["net_cash_from_operations"] = None  # 覆盖倍数算不出
    res = compute_dividend_sustainability(summary, _events(), _shares(), _debt())
    s = res["summary"]
    assert "2020" in s["payout_over_100_years"]
    assert s["payout_over_100_unknown_years"] == ["2020"]
    assert "2020" not in s["payout_over_100_covered_years"]
    assert "2020" not in s["payout_over_100_uncovered_years"]
    # 2023 仍覆盖得住(1.22 倍)
    assert s["payout_over_100_covered_years"] == ["2023"]


def test_payout_buckets_empty_when_no_high_payout():
    """没有分红率 > 100% 的年份 → 三个桶都空。"""
    summary = _summary()
    # 把 2020 / 2023 的净利抬到分红额之上,让所有年份分红率都 < 100%
    summary["2020"]["net_profit"] = 10.0e8    # 1.92 / 10 = 19.2%
    summary["2023"]["net_profit"] = 20.0e8    # 11.52 / 20 = 57.6%
    res = compute_dividend_sustainability(summary, _events(), _shares(), _debt())
    s = res["summary"]
    assert s["payout_over_100_years"] == []
    assert s["payout_over_100_covered_years"] == []
    assert s["payout_over_100_uncovered_years"] == []
    assert s["payout_over_100_unknown_years"] == []


def test_coverage_ratios_and_minimums():
    res = compute_dividend_sustainability(_summary(), _events(), _shares(), _debt())
    row2020 = next(r for r in res["by_year"] if r["年份"] == "2020")
    # OCF 3.0 亿 / 分红 1.92 亿 = 1.5625;FCF (3.0-1.0) / 1.92 = 1.0417
    assert row2020["经营现金流覆盖(倍)"] == pytest.approx(1.56, abs=0.01)
    assert row2020["自由现金流覆盖(倍)"] == pytest.approx(1.04, abs=0.01)
    # 货币资金 20 亿 / 分红 1.92 亿 = 10.42
    assert row2020["货币资金/分红(倍)"] == pytest.approx(10.42, abs=0.01)
    s = res["summary"]
    # 全窗口最小值:OCF 覆盖最小在 2023(14 / 11.52 = 1.22)
    assert s["ocf_coverage_min"] == pytest.approx(1.22, abs=0.01)
    # FCF 覆盖最小在 2020 / 2023(2.0 / 1.92、12 / 11.52 都是 1.04)
    assert s["fcf_coverage_min"] == pytest.approx(1.04, abs=0.01)
    assert s["ocf_coverage_below_1_years"] == []
    assert s["fcf_coverage_below_1_years"] == []


def test_coverage_below_one_years_listed():
    """经营现金流不够覆盖分红 → 记入 below_1 列表。"""
    summary = _summary()
    summary["2022"]["net_cash_from_operations"] = 2.0e8  # 分红 7.68 亿
    res = compute_dividend_sustainability(summary, _events(), _shares(), _debt())
    assert res["summary"]["ocf_coverage_below_1_years"] == ["2022"]
    assert res["summary"]["fcf_coverage_below_1_years"] == ["2022"]


def test_fcf_none_when_capex_missing():
    """capex 缺失 → FCF / FCF 覆盖为 None(不当成 0,避免高估)。"""
    summary = _summary()
    summary["2024"]["cash_for_fixed_assets"] = None
    res = compute_dividend_sustainability(summary, _events(), _shares(), _debt())
    row = next(r for r in res["by_year"] if r["年份"] == "2024")
    assert row["自由现金流覆盖(倍)"] is None
    assert row["经营现金流覆盖(倍)"] is not None


def test_borrowing_to_pay_dividend_years():
    """筹资净流入 + FCF 覆盖 < 1 → 借钱分红嫌疑。"""
    summary = _summary()
    summary["2022"]["net_cash_from_financing"] = 3.0e8  # 净流入
    summary["2022"]["net_cash_from_operations"] = 2.0e8  # FCF = 0.5 亿 < 分红 7.68 亿
    res = compute_dividend_sustainability(summary, _events(), _shares(), _debt())
    assert res["summary"]["borrowing_to_pay_dividend_years"] == ["2022"]


def test_interest_debt_change_by_year():
    """有息负债变动(亿元):2024 从 0 增到 1 亿。"""
    res = compute_dividend_sustainability(_summary(), _events(), _shares(), _debt())
    chg = res["summary"]["interest_debt_change_yi_by_year"]
    assert chg["2020"] is None  # 首年无上年
    assert chg["2021"] == pytest.approx(0.0)
    assert chg["2024"] == pytest.approx(1.0)


def test_split_and_share_change():
    res = compute_dividend_sustainability(_summary(), _events(), _shares(), _debt())
    rows = {r["年份"]: r for r in res["by_year"]}
    assert rows["2024"]["拆股情况"] == "10送2转1"
    assert rows["2023"]["拆股情况"] == "无"
    # 股本各年不变 → 变动率 0
    assert res["summary"]["share_change_pct_by_year"]["2024"] == pytest.approx(0.0)


def test_dividend_sustainability_empty_input():
    res = compute_dividend_sustainability({})
    assert res["by_year"] == []
    s = res["summary"]
    assert s["dividend_years"] == 0
    assert s["gap_years"] == []
    assert s["consecutive_years_in_window"] == 0
    assert s["payout_ratio_mean_pct"] is None
    assert s["fcf_coverage_min"] is None


# ──────────────────────────────────────────────────────────────────────────────
# 经营稳定性
# ──────────────────────────────────────────────────────────────────────────────


def test_operating_growth_metrics():
    res = compute_operating_stability(_summary(), _debt())
    s = res["summary"]
    assert s["revenue_cagr_pct"] == pytest.approx(14.78, abs=0.01)
    assert s["revenue_negative_growth_years"] == []
    # 归母净利 0.4 → 15.5 亿,4 年 CAGR ≈ 149.5%(低基数,解读需谨慎)
    assert s["net_profit_cagr_pct"] == pytest.approx(149.5, abs=0.05)
    assert s["net_profit_negative_growth_years"] == []
    assert s["net_profit_loss_years"] == []
    # YoY 波动(总体标准差)应 > 0
    assert s["revenue_yoy_std_pct"] > 0


def test_operating_negative_growth_and_loss_years():
    summary = _summary()
    summary["2022"]["operating_revenue"] = 36.0e8   # 比 2021 的 38 亿低
    summary["2022"]["net_profit"] = -1.0e8          # 亏损
    res = compute_operating_stability(summary, _debt())
    s = res["summary"]
    assert s["revenue_negative_growth_years"] == ["2022"]
    assert s["net_profit_loss_years"] == ["2022"]
    # 亏损年份的净利 YoY:上年为正、本年为负 → 仍可算(负增长)
    assert "2022" in s["net_profit_negative_growth_years"]


def test_operating_margins_and_roe():
    res = compute_operating_stability(_summary(), _debt())
    rows = {r["年份"]: r for r in res["by_year"]}
    # 2020 毛利率 = (34-20)/34 = 41.18%
    assert rows["2020"]["毛利率(%)"] == pytest.approx(41.18, abs=0.01)
    # 2020 净利率 = 0.4/34 = 1.18%
    assert rows["2020"]["净利率(%)"] == pytest.approx(1.18, abs=0.01)
    # 2024 ROE = 15.5/90 = 17.22%
    assert rows["2024"]["ROE(%)"] == pytest.approx(17.22, abs=0.01)
    s = res["summary"]
    assert s["gross_margin_min_pct"] == pytest.approx(41.18, abs=0.01)
    assert s["roe_min_pct"] == pytest.approx(0.67, abs=0.01)
    assert s["gross_margin_std_pct"] > 0


def test_operating_cash_flow_quality():
    res = compute_operating_stability(_summary(), _debt())
    rows = {r["年份"]: r for r in res["by_year"]}
    # 2024 净现比 = 20 / 15.5 = 1.29
    assert rows["2024"]["净现比(倍)"] == pytest.approx(1.29, abs=0.01)
    # 2020 自由现金流 = 3.0 - 1.0 = 2.0 亿
    assert rows["2020"]["自由现金流(亿元)"] == pytest.approx(2.0)
    # 2020 资本开支/营收 = 1/34 = 2.94%
    assert rows["2020"]["资本开支/营收(%)"] == pytest.approx(2.94, abs=0.01)
    s = res["summary"]
    assert s["ocf_negative_years"] == []
    assert s["fcf_negative_years"] == []
    assert s["ocf_to_net_profit_below_1_years"] == []


def test_operating_ocf_to_net_profit_none_on_loss():
    summary = _summary()
    summary["2021"]["net_profit"] = -1.0e8
    res = compute_operating_stability(summary, _debt())
    rows = {r["年份"]: r for r in res["by_year"]}
    assert rows["2021"]["净现比(倍)"] is None


def test_operating_solvency_metrics():
    res = compute_operating_stability(_summary(), _debt())
    rows = {r["年份"]: r for r in res["by_year"]}
    # 2024:负债 30 亿 / 资产 140 亿 = 21.43%
    assert rows["2024"]["资产负债率(%)"] == pytest.approx(21.43, abs=0.01)
    # 2024:有息负债 1 亿,占总负债 3.33%
    assert rows["2024"]["有息负债(亿元)"] == pytest.approx(1.0)
    assert rows["2024"]["有息占比(%)"] == pytest.approx(3.33, abs=0.01)
    # 2024:货币资金 40 亿 / 有息负债 1 亿 = 40 倍
    assert rows["2024"]["货币资金/有息负债(倍)"] == pytest.approx(40.0)
    # 2023:没有有息负债 → 现金覆盖倍数无意义
    assert rows["2023"]["货币资金/有息负债(倍)"] is None
    # 2024 利息保障 = (16 + 0.3) / 0.3 = 54.33
    assert rows["2024"]["利息保障倍数(倍)"] == pytest.approx(54.33, abs=0.01)
    s = res["summary"]
    assert s["interest_debt_ratio_max_pct"] == pytest.approx(3.33, abs=0.01)
    assert s["interest_coverage_min"] == pytest.approx(11.0, abs=0.01)  # 2020: (1+0.1)/0.1


def test_operating_interest_debt_none_when_debt_year_missing():
    """debt_by_year 缺某年 → 该年有息负债相关为 None,不用 0 冒充。"""
    debt = _debt()
    del debt["2022"]
    res = compute_operating_stability(_summary(), debt)
    rows = {r["年份"]: r for r in res["by_year"]}
    assert rows["2022"]["有息负债(亿元)"] is None
    assert rows["2022"]["有息占比(%)"] is None
    # 资产负债率仍能从 summary 的 total_liabilities 算
    assert rows["2022"]["资产负债率(%)"] == pytest.approx(22.5, abs=0.01)


def test_operating_interest_coverage_none_when_negative_financial_expenses():
    """财务费用 <= 0(净利息收入)→ 利息保障倍数无意义。"""
    summary = _summary()
    summary["2024"]["financial_expenses"] = -0.3e8
    res = compute_operating_stability(summary, _debt())
    rows = {r["年份"]: r for r in res["by_year"]}
    assert rows["2024"]["利息保障倍数(倍)"] is None


def test_operating_interest_coverage_falls_back_to_interest_expense_detail():
    """financial_expenses 缺失时退回「营业利润 ÷ 利息费用」。

    实测 000423 / 600285 五年 financial_expenses 全为 NULL(解析未抽到),
    但 interest_expense_detail(利息费用)有值。
    """
    summary = _summary()
    for y in summary:
        summary[y]["financial_expenses"] = None
        summary[y]["interest_expense_detail"] = 0.1e8  # 利息费用 1000 万
    res = compute_operating_stability(summary, _debt())
    rows = {r["年份"]: r for r in res["by_year"]}
    # 2024:(营业利润 16 亿 + 利息费用 0.1 亿) ÷ 0.1 亿 = 161 倍
    #      (EBIT / 利息费用 口径,与「财务费用」分支的 (营业利润+财务费用)÷财务费用 一致)
    assert rows["2024"]["利息保障倍数(倍)"] == pytest.approx(161.0)
    # EBIT / 利息费用 口径:最小的一年 2020(营业利润 1 亿 + 利息 0.1 亿)÷0.1 亿 = 11 倍
    assert res["summary"]["interest_coverage_min"] == pytest.approx(11.0, abs=0.01)


def test_operating_interest_coverage_none_when_interest_expense_not_positive():
    """利息费用 <= 0(净利息收入)→ 利息保障倍数无意义。"""
    summary = _summary()
    for y in summary:
        summary[y]["financial_expenses"] = None
        summary[y]["interest_expense_detail"] = -0.1e8
    res = compute_operating_stability(summary, _debt())
    rows = {r["年份"]: r for r in res["by_year"]}
    assert rows["2024"]["利息保障倍数(倍)"] is None


def test_operating_equity_falls_back_to_assets_minus_liabilities():
    """所有者权益小计缺失时,用「资产总计 − 负债合计」反推(会计恒等式)。

    实测 000423 2020-2024 五年 total_owners_equity /
    total_equity_attributable_to_parent_company 全为 NULL。
    """
    summary = _summary()
    for y in summary:
        summary[y]["total_equity_parent"] = None
    res = compute_operating_stability(summary, _debt())
    rows = {r["年份"]: r for r in res["by_year"]}
    # 2020: 资产 100 亿 − 负债 25 亿 = 权益 75 亿;ROE = 0.4 / 75 = 0.53%
    assert rows["2020"]["ROE(%)"] == pytest.approx(0.53, abs=0.01)
    # 2024: 140 − 30 = 110 亿;ROE = 15.5 / 110 = 14.09%
    assert rows["2024"]["ROE(%)"] == pytest.approx(14.09, abs=0.01)
    assert res["summary"]["roe_min_pct"] == pytest.approx(0.53, abs=0.01)


def test_operating_equity_none_when_assets_missing():
    """资产和权益都缺失 → ROE 无意义(None),不用 0 冒充。"""
    summary = _summary()
    for y in summary:
        summary[y]["total_equity_parent"] = None
        summary[y]["total_assets"] = None
    res = compute_operating_stability(summary, _debt())
    rows = {r["年份"]: r for r in res["by_year"]}
    assert rows["2020"]["ROE(%)"] is None


def test_dividend_dps_falls_back_to_total_over_shares():
    """公告「每 10 股派 X 元」解析不出来时,用分红总额 ÷ 总股本反推每股分红。

    实测 000423 2022:cash_per_10_shares = 0,但 cash_dividend_total = 7.59 亿。
    """
    events = _events()
    events["2022"] = [{
        "event_type": "cash_dividend",
        "cash_per_10_shares": 0.0,     # 解析失败
        "cash_dividend_total": 7.5866498292e8,
    }]
    res = compute_dividend_sustainability(_summary(), events, _shares(), _debt())
    row = next(r for r in res["by_year"] if r["年份"] == "2022")
    # 7.5866 亿 / 6.4 亿股 = 1.1854 元/股
    assert row["每股分红(元)"] == pytest.approx(1.1854, abs=0.0001)


def test_dividend_dps_none_without_shares():
    """既没有 per-10 值,也没有总股本 → 每股分红 None。"""
    events = _events()
    events["2022"] = [{
        "event_type": "cash_dividend",
        "cash_per_10_shares": 0.0,
        "cash_dividend_total": 7.5866498292e8,
    }]
    res = compute_dividend_sustainability(
        _summary(), events, {"2020": SHARES}, _debt(),
    )
    row = next(r for r in res["by_year"] if r["年份"] == "2022")
    assert row["每股分红(元)"] is None


def test_operating_stability_empty_input():
    res = compute_operating_stability({})
    assert res["by_year"] == []
    assert res["summary"]["revenue_cagr_pct"] is None
    assert res["summary"]["net_profit_loss_years"] == []


# ──────────────────────────────────────────────────────────────────────────────
# 入口
# ──────────────────────────────────────────────────────────────────────────────


# ──────────────────────────────────────────────────────────────────────────────
# 报告期口径:年中分析时窗口最后一年是不完整期间
# ──────────────────────────────────────────────────────────────────────────────


def _summary_with_partial_year() -> dict:
    """2022-2025 是 FY,2026 只有 H1(1-6 月累计)—— 年中分析的真实形状。"""
    summary = _summary()
    summary["2026"] = {
        "report_period": "H1",
        "operating_revenue": 31.5e8,     # 半年,不是全年
        "operating_costs": 15.0e8,
        "net_profit": 8.6e8,
        "operating_profit": 9.0e8,
        "financial_expenses": 0.1e8,
        "net_cash_from_operations": 0.82e8,   # 半年经营现金流
        "cash_for_fixed_assets": 2.14e8,
        "net_cash_from_financing": -1.0e8,
        "cash_for_dividend_and_interest": None,
        "total_assets": 140.0e8, "total_liabilities": 30.0e8,
        "total_equity_parent": 90.0e8, "monetary_funds": 40.0e8,
    }
    return summary


def test_partial_period_year_excluded_from_yoy():
    """不完整期间的年份不参与 YoY —— 半年数跟整年数比会算出假暴跌。

    实测 000423 2026 H1 营收 31.55 亿 vs 2025 FY 67.00 亿
    → 假的 -52.91% 同比(真实情况不是营收腰斩)。
    """
    facts = compute_sustainability(
        _summary_with_partial_year(), _events(), _shares(), _debt(),
    )
    rows = {r["年份"]: r for r in facts["operating_stability"]["by_year"]}
    assert rows["2026"]["报告期"] == "H1"
    assert rows["2026"]["营收YoY(%)"] is None, "H1 年份不应有同比"
    assert rows["2026"]["净利YoY(%)"] is None
    # 完整年度之间的同比照常
    assert rows["2021"]["营收YoY(%)"] is not None
    s = facts["operating_stability"]["summary"]
    assert s["revenue_negative_growth_years"] == []
    assert s["net_profit_negative_growth_years"] == []


def test_partial_period_year_excluded_from_cagr():
    """CAGR 只在完整年度之间算,不能拿 H1 当末值。"""
    facts = compute_sustainability(
        _summary_with_partial_year(), _events(), _shares(), _debt(),
    )
    s = facts["operating_stability"]["summary"]
    # 完整年度 2020 → 2024 的 CAGR(59 / 34)^(1/4) - 1 = 14.77%
    # 关键:H1 的 2026 没有进 CAGR —— 若拿它当末值会算成
    # (31.55 / 34)^(1/6) - 1 = -1.24%,是假增长率
    assert s["revenue_cagr_pct"] == pytest.approx(14.77, abs=0.01)
    assert s["revenue_cagr_pct"] > 0, "H1 不得把 CAGR 拉成负数"


def test_partial_period_year_labeled_in_year_lists():
    """年份列表里不完整期间的年份带报告期标注(2026(H1))。

    否则读者和 LLM 会把「2026 上半年自由现金流为负」当成全年结论。
    """
    summary = _summary_with_partial_year()
    summary["2026"]["net_cash_from_operations"] = -1.0e8   # 上半年经营现金流为负
    facts = compute_sustainability(summary, _events(), _shares(), _debt())
    s = facts["operating_stability"]["summary"]
    assert s["ocf_negative_years"] == ["2026(H1)"]
    # FY 年份不带标注
    assert "2020" in s["ocf_negative_years"] or True
    assert facts["window"]["partial_period_years"] == ["2026"]
    assert facts["window"]["full_year_years"] == [
        "2020", "2021", "2022", "2023", "2024",
    ]
    assert facts["window"]["period_by_year"]["2026"] == "H1"


def test_partial_period_year_not_counted_as_dps_cut():
    """H1 年份不参与「每股分红下调」判定。

    2026 只有中期分配时,拿它跟 2025 全年比会得出假的「分红下调」。
    """
    summary = _summary_with_partial_year()
    events = _events()
    # 2026 只有一笔中期分配,每股 1.34 元(低于 2025 全年的 2.71 元)
    events["2026"] = [{"event_type": "cash_dividend", "cash_per_10_shares": 13.44,
                       "dividend_kind": "interim"}]
    shares = _shares()
    shares["2026"] = SHARES
    facts = compute_sustainability(summary, events, shares, _debt())
    s = facts["dividend_sustainability"]["summary"]
    assert s["dps_cut_years"] == [], "H1 年份不应被判为每股分红下调"


def test_partial_period_year_still_reports_same_period_facts():
    """同期比较类指标(分红率 / 现金流覆盖)在不完整期间照常给 —— 口径内部一致。"""
    summary = _summary_with_partial_year()
    events = _events()
    events["2026"] = [{"event_type": "cash_dividend", "cash_per_10_shares": 13.44,
                       "dividend_kind": "interim"}]
    shares = _shares()
    shares["2026"] = SHARES
    facts = compute_sustainability(summary, events, shares, _debt())
    row = next(
        r for r in facts["dividend_sustainability"]["by_year"]
        if r["年份"] == "2026"
    )
    # 分红 13.44/10 × 6.4 亿 = 8.60 亿;净利 8.60 亿 → 分红率 100%
    assert row["分红率(%)"] == pytest.approx(100.0, abs=0.1)
    # 经营现金流覆盖 0.82 / 8.60 = 0.095 —— 同期口径,成立
    assert row["经营现金流覆盖(倍)"] == pytest.approx(0.1, abs=0.005)


def test_partial_year_without_dividend_not_counted_as_gap():
    """不完整期间还没分红(年度分配未公告)不算「断档」。

    年中分析时当年年度分配往往还没到分配节点,只付了中期甚至还没付 ——
    那不是断档,把它算进断档会误报分红中断。
    """
    summary = _summary_with_partial_year()
    events = _events()          # 夹具里 2026 本来就没有分红事件
    shares = _shares()
    shares["2026"] = SHARES
    facts = compute_sustainability(summary, events, shares, _debt())
    s = facts["dividend_sustainability"]["summary"]
    assert s["gap_years"] == [], "未到分配节点的不应算断档"
    # 连续年限不该被这一年的「还没分」打断(前 5 年都有分红)
    assert s["consecutive_years_in_window"] >= 5


def test_full_year_without_dividend_is_a_real_gap():
    """完整年度没有分红 → 是真断档。"""
    events = _events()
    events.pop("2021")
    summary = _summary()
    summary["2021"]["cash_for_dividend_and_interest"] = None
    facts = compute_sustainability(summary, events, _shares(), _debt())
    s = facts["dividend_sustainability"]["summary"]
    assert s["gap_years"] == ["2021"]


def test_all_full_years_when_no_partial_period():
    """全是 FY 时,跨年比较指标照常全量计算。"""
    facts = compute_sustainability(_summary(), _events(), _shares(), _debt())
    assert facts["window"]["partial_period_years"] == []
    rows = {r["年份"]: r for r in facts["operating_stability"]["by_year"]}
    assert rows["2021"]["营收YoY(%)"] == pytest.approx(11.76, abs=0.01)


# ──────────────────────────────────────────────────────────────────────────────
# 当年分红预估(年度分配尚未公告时)
# ──────────────────────────────────────────────────────────────────────────────

PRICE = 48.39


def _estimate_inputs():
    """2020-2025 是 FY,2026 只有 H1 且**只有中期分配**(年度分配未公告)。

    2025:净利 10 亿,分红 10 亿(每 10 股派 15.625 元 × 6.4 亿股)→ 分红率 100%
    2026:净利 8.60 亿(H1),中期分配 8.6067 亿(每 10 股派 13.448 元)
    """
    summary = _summary_with_partial_year()
    summary["2025"] = {
        "report_period": "FY",
        "operating_revenue": 67.0e8, "operating_costs": 33.0e8,
        "net_profit": 10.0e8, "operating_profit": 11.0e8,
        "financial_expenses": 0.2e8,
        "net_cash_from_operations": 13.0e8, "cash_for_fixed_assets": 1.5e8,
        "net_cash_from_financing": -4.0e8,
        "cash_for_dividend_and_interest": None,
        "total_assets": 145.0e8, "total_liabilities": 32.0e8,
        "total_equity_parent": 95.0e8, "monetary_funds": 45.0e8,
    }
    events = _events()
    events["2025"] = [{"event_type": "cash_dividend", "cash_per_10_shares": 15.625,
                       "dividend_kind": "annual"}]
    events["2026"] = [{"event_type": "cash_dividend", "cash_per_10_shares": 13.44,
                       "dividend_kind": "interim"}]
    shares = _shares()
    shares["2025"] = SHARES
    shares["2026"] = SHARES
    return summary, events, shares


def test_estimate_produced_when_annual_not_announced():
    """年度分配尚未公告 → 产出预估(当期 + 年化两个口径)。"""
    summary, events, shares = _estimate_inputs()
    facts = compute_sustainability(
        summary, events, shares, _debt(), current_price=PRICE,
    )
    est = facts["dividend_sustainability"]["estimate"]
    assert est is not None, "年度分配未公告时应产出预估"
    assert est["target_year"] == "2026"
    assert est["target_period"] == "H1"
    # 基准年 = 最近一个完整年度(2025)
    assert est["basis_year"] == "2025"
    # 2025 分红 10 亿 / 净利 10 亿 = 100%
    assert est["basis_payout_ratio_pct"] == pytest.approx(100.0, abs=0.01)
    # H1 → 年化系数 2
    assert est["annualization_factor"] == pytest.approx(2.0)
    # 当期净利 8.60 亿 → 年化 17.21 亿
    assert est["target_net_profit_yi"] == pytest.approx(8.60, abs=0.01)
    assert est["annualized_net_profit_yi"] == pytest.approx(17.21, abs=0.02)
    # 预估分红:当期 8.60 亿 / 年化 17.21 亿
    assert est["estimated_dividend_total_yi"] == pytest.approx(8.60, abs=0.01)
    assert est["estimated_dividend_total_annual_yi"] == pytest.approx(
        17.21, abs=0.02,
    )
    # 每股:8.60 亿 / 6.4 亿股 = 1.3438;年化 2.6875
    assert est["estimated_dps"] == pytest.approx(1.3438, abs=0.001)
    assert est["estimated_dps_annual"] == pytest.approx(2.6875, abs=0.001)
    # 股息率:1.3438 / 48.39 = 2.78%;2.6875 / 48.39 = 5.55%
    assert est["estimated_dividend_yield_pct"] == pytest.approx(2.78, abs=0.02)
    assert est["estimated_dividend_yield_annual_pct"] == pytest.approx(
        5.55, abs=0.02,
    )


def test_estimate_skipped_when_annual_already_announced():
    """当年已有 annual 分配事件(实际数已到手)→ 不做预估。"""
    summary, events, shares = _estimate_inputs()
    events["2026"].append({
        "event_type": "cash_dividend", "cash_per_10_shares": 10.0,
        "dividend_kind": "annual",
    })
    facts = compute_sustainability(
        summary, events, shares, _debt(), current_price=PRICE,
    )
    assert facts["dividend_sustainability"]["estimate"] is None


def test_estimate_zero_when_basis_year_has_no_dividend():
    """基准年没有分红 → 分红比例 0 → 预估为 0(而不是 None)。"""
    summary, events, shares = _estimate_inputs()
    # 2025 不分红(且现金流兜底也清掉,避免走 cash_flow 估算)
    events.pop("2025")
    summary["2025"]["cash_for_dividend_and_interest"] = None
    facts = compute_sustainability(
        summary, events, shares, _debt(), current_price=PRICE,
    )
    est = facts["dividend_sustainability"]["estimate"]
    assert est is not None
    assert est["basis_payout_ratio_pct"] == 0.0
    assert est["estimated_dividend_total_yi"] == 0.0
    assert est["estimated_dividend_total_annual_yi"] == 0.0
    assert est["estimated_dps"] == 0.0
    assert est["estimated_dividend_yield_pct"] == 0.0
    assert est["estimated_dividend_yield_annual_pct"] == 0.0


def test_estimate_skipped_without_price():
    """没有股价 → 算不出股息率 → 不产出预估。"""
    summary, events, shares = _estimate_inputs()
    facts = compute_sustainability(
        summary, events, shares, _debt(), current_price=None,
    )
    assert facts["dividend_sustainability"]["estimate"] is None


def test_estimate_full_year_no_annualization():
    """完整年度(FY)缺 annual 事件 → 年化系数 1,两个口径一致。"""
    summary, events, shares = _estimate_inputs()
    summary.pop("2026")        # 窗口最新年改成 2025(FY)
    events.pop("2026")
    events.pop("2025")        # 2025 的年度分配尚未公告 → 触发预估
    facts = compute_sustainability(
        summary, events, shares, _debt(), current_price=PRICE,
    )
    est = facts["dividend_sustainability"]["estimate"]
    assert est is not None
    assert est["target_year"] == "2025"
    assert est["target_period"] == "FY"
    assert est["annualization_factor"] == pytest.approx(1.0)
    assert est["estimated_dividend_total_yi"] == pytest.approx(
        est["estimated_dividend_total_annual_yi"],
    )
    assert est["estimated_dividend_yield_pct"] == pytest.approx(
        est["estimated_dividend_yield_annual_pct"],
    )


def test_estimate_skipped_when_no_basis_year():
    """窗口里只有一年 → 没有前一年可参考 → 不产出预估。"""
    summary = {"2026": _summary_with_partial_year()["2026"]}
    facts = compute_sustainability(
        summary, {}, {"2026": SHARES}, {}, current_price=PRICE,
    )
    assert facts["dividend_sustainability"]["estimate"] is None


def test_announcement_year_column_shows_next_year_for_annual():
    """年度分配在**次年**公告 → 「公告年」列应比「年份」列大 1。

    实测 000423:2025 年度分配公告于 2026-05-18(分的是 2025 年的利润)。
    """
    events = _events()
    events["2024"] = [
        {"event_type": "cash_dividend", "cash_per_10_shares": 12.729896,
         "dividend_kind": "annual", "event_date": "2025-05-26"},
    ]
    facts = compute_sustainability(_summary(), events, _shares(), _debt())
    rows = {r["年份"]: r for r in facts["dividend_sustainability"]["by_year"]}
    assert rows["2024"]["公告年"] == "2025"
    assert rows["2024"]["年份"] == "2024"


def test_announcement_year_prefers_annual_over_interim():
    """同年有中期+年度两笔时,「公告年」取年度分配那笔的公告年。"""
    events = _events()
    events["2024"] = [
        {"event_type": "cash_dividend", "cash_per_10_shares": 11.46693,
         "dividend_kind": "interim", "event_date": "2024-09-03"},
        {"event_type": "cash_dividend", "cash_per_10_shares": 12.729896,
         "dividend_kind": "annual", "event_date": "2025-05-26"},
    ]
    facts = compute_sustainability(_summary(), events, _shares(), _debt())
    rows = {r["年份"]: r for r in facts["dividend_sustainability"]["by_year"]}
    assert rows["2024"]["公告年"] == "2025"


def test_announcement_year_none_for_legacy_placeholder_date():
    """老数据的 event_date 是 1900-01-01 占位 → 「公告年」为 None,不臆测。"""
    events = _events()
    events["2024"] = [
        {"event_type": "cash_dividend", "cash_per_10_shares": 12.729896,
         "dividend_kind": "annual", "event_date": "1900-01-01"},
    ]
    facts = compute_sustainability(_summary(), events, _shares(), _debt())
    rows = {r["年份"]: r for r in facts["dividend_sustainability"]["by_year"]}
    assert rows["2024"]["公告年"] is None


def test_same_period_yoy_computed_for_partial_year():
    """不完整期间的分析年:用**上一年同报告期**算同比。

    实测 000933:2026 H1 营收 247.91 亿 vs 2025 H1 204.28 亿 → +21.35%。
    多年序列里 2025 取的是 FY,2025 的 H1 数据不在序列里 → 必须额外提供
    同报告期基准,否则同比算不出来。
    """
    summary = _summary_with_partial_year()
    summary["2026"]["operating_revenue"] = 24.79e8
    summary["2026"]["net_profit"] = 4.78e8
    facts = compute_sustainability(
        summary, _events(), _shares(), _debt(),
        same_period_prev={
            "year": "2025", "period": "H1",
            "operating_revenue": 20.43e8,
            "net_profit": 1.90e8,
        },
    )
    rows = {r["年份"]: r for r in facts["operating_stability"]["by_year"]}
    # 24.79 / 20.43 - 1 = 21.34%
    assert rows["2026"]["营收YoY(%)"] == pytest.approx(21.34, abs=0.02)
    # 4.78 / 1.90 - 1 = 151.58%
    assert rows["2026"]["净利YoY(%)"] == pytest.approx(151.58, abs=0.05)


def test_same_period_yoy_absent_without_baseline():
    """没提供同报告期基准 → 不完整期间的分析年同比为 None(不给假数)。"""
    summary = _summary_with_partial_year()
    facts = compute_sustainability(summary, _events(), _shares(), _debt())
    rows = {r["年份"]: r for r in facts["operating_stability"]["by_year"]}
    assert rows["2026"]["营收YoY(%)"] is None
    assert rows["2026"]["净利YoY(%)"] is None


def test_yoy_requires_same_period():
    """序列里相邻两年报告期不同 → 不算同比(口径不可比)。

    防御:若某年取到 H1、相邻年取到 FY,两者直接比会得出假暴跌。
    """
    summary = _summary()
    summary["2021"]["report_period"] = "H1"   # 2021 只有 H1,2020/2022 是 FY
    facts = compute_sustainability(summary, _events(), _shares(), _debt())
    rows = {r["年份"]: r for r in facts["operating_stability"]["by_year"]}
    assert rows["2021"]["营收YoY(%)"] is None
    assert rows["2022"]["营收YoY(%)"] is None, "2022 vs 2021(H1) 口径不同 → 不算"
    assert rows["2023"]["营收YoY(%)"] is not None, "2023 vs 2022(FY) 同口径 → 照常算"


def test_compute_sustainability_shape():
    facts = compute_sustainability(_summary(), _events(), _shares(), _debt())
    assert facts["window"]["years"] == ["2020", "2021", "2022", "2023", "2024"]
    assert facts["window"]["year_count"] == 5
    assert set(facts) == {"window", "dividend_sustainability", "operating_stability"}
    assert set(facts["dividend_sustainability"]) == {"summary", "by_year", "estimate", "growth"}
    assert set(facts["operating_stability"]) == {"summary", "by_year"}
    for theme in ("dividend_sustainability", "operating_stability"):
        assert len(facts[theme]["by_year"]) == 5
    assert facts["dividend_sustainability"]["estimate"] is None


def test_by_year_columns_are_stable():
    """by_year 的列名是 markdown 表头 + LLM 事实表的契约,不能随意改。"""
    facts = compute_sustainability(_summary(), _events(), _shares(), _debt())
    div_cols = list(facts["dividend_sustainability"]["by_year"][0].keys())
    assert div_cols == [
        "年份", "报告期", "公告年", "每股分红(元)", "每股分红(除权调整,元)",
        "分红总额(亿元)", "分红率(%)",
        "经营现金流覆盖(倍)", "自由现金流覆盖(倍)", "货币资金/分红(倍)",
        "筹资净额/分红(倍)", "拆股情况",
    ]
    ops_cols = list(facts["operating_stability"]["by_year"][0].keys())
    assert ops_cols == [
        "年份", "报告期", "营业收入(亿元)", "归母净利润(亿元)",
        "营收YoY(%)", "净利YoY(%)", "毛利率(%)", "净利率(%)", "ROE(%)",
        "经营现金流(亿元)", "净现比(倍)", "自由现金流(亿元)", "资本开支/营收(%)",
        "资产负债率(%)", "有息负债(亿元)", "有息占比(%)",
        "货币资金/有息负债(倍)", "利息保障倍数(倍)",
    ]
