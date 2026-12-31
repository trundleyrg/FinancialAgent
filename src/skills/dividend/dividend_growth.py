"""同一组年报端点上的分红成长、稳定性与支付能力。"""

from src.config import DIVIDEND_DPS_CUT_TOLERANCE
from src.tools.calculation_tools import comparable_growth


HORIZONS = (3, 5, 10)


def _window(label, start, end, annual):
    left, right = annual.get(start, {}), annual.get(end, {})
    span = int(end) - int(start)
    row = {"label": label, "start": start, "end": end, "years": span}
    for key in ("dps", "eps", "fcfps", "total"):
        rate, reason = comparable_growth(right.get(key), left.get(key), span, compound=True)
        row[key] = round(rate, 2) if not reason else None
    return row


def _quality(row, stats, last):
    if row["dps"] is None:
        return "暂无法判断。主窗口缺少两个可比的正值分红端点。"
    if stats["zero_years"]:
        return "分红曾中断，首尾复合增速不能代表持续增长。"
    if stats["unknown_years"]:
        return "证据不足。窗口内有年份缺少全年分红数据，无法确认增长是否连续。"
    if stats["pairs"] < 3:
        return "证据不足。可比较的相邻年度少于三组。"

    if row["dps"] <= 0:
        return "每股分红未增长。" if row["dps"] == 0 else "每股分红呈收缩趋势。"
    if last.get("fcfps") is not None and last["fcfps"] < last["dps"]:
        return "现金支撑偏弱。末年每股自由现金流低于每股分红。"
    if last.get("eps") is not None and last["eps"] < last["dps"]:
        return "盈利支撑偏弱。末年每股收益低于每股分红。"
    if row["eps"] is None or row["fcfps"] is None:
        return "每股分红增长，但盈利或现金流缺少可比增速，支撑程度待核实。"
    if row["dps"] > row["eps"]:
        return "每股分红增长快于每股收益，需核查是否依赖提高分红率。"
    if row["dps"] > row["fcfps"]:
        return "每股自由现金流增长落后于每股分红，需关注现金覆盖。"
    if stats["cuts"]:
        return "盈利和现金流增速跟得上分红，但期间出现下调，增长稳定性有限。"
    return "分红增长较稳。盈利和现金流增速均跟得上每股分红，期间未见明显下调。"


def compute_growth(annual, full_years):
    """annual 可包含主窗口之前的历史年报，仅固定期限使用这些数据。"""
    if not full_years:
        return {}
    start, end = full_years[0], full_years[-1]
    windows = [_window("主窗口", start, end, annual)]
    for n in HORIZONS:
        windows.append(_window(f"近{n}年", str(int(end) - n), end, annual))

    unknown, zeros, cuts = [], [], []
    pairs = rises = 0
    previous = None
    for year in range(int(start), int(end) + 1):
        current = annual.get(str(year), {}).get("dps")
        if current is None:
            unknown.append(str(year))
        elif current == 0:
            zeros.append(str(year))
        if previous is not None and previous > 0 and current is not None:
            pairs += 1
            change = round(current - previous, 6)
            if change > DIVIDEND_DPS_CUT_TOLERANCE:
                rises += 1
            elif change < -DIVIDEND_DPS_CUT_TOLERANCE or current == 0:
                cuts.append((1 - current / previous) * 100)
        previous = current

    stats = {
        "pairs": pairs, "rises": rises, "rise_pct": round(100 * rises / pairs, 2) if pairs else None,
        "cuts": len(cuts), "max_cut_pct": round(max(cuts), 2) if cuts else (0 if pairs else None),
        "unknown_years": unknown, "zero_years": zeros,
    }
    last = annual.get(end, {})
    return {
        "windows": windows, "stats": stats,
        "last": {key: last.get(key) for key in ("dps", "eps", "fcfps")},
        "quality": _quality(windows[0], stats, last),
    }
