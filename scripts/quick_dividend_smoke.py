"""对指定股票运行红利分析冒烟测试，保留已有分析记录。"""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from main import run_dividend_analysis
from src.config import DEFAULT_TREND_YEARS
from src.tools.stock_code import normalize_stock_code


def main(default_years: int = DEFAULT_TREND_YEARS) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stock_code")
    parser.add_argument("year", nargs="?", type=int)
    parser.add_argument("--trend-years", type=int, default=default_years)
    parser.add_argument("--no-llm", action="store_true")
    args = parser.parse_args()
    result = run_dividend_analysis(
        normalize_stock_code(args.stock_code),
        args.year,
        trend_years=args.trend_years,
        use_llm=not args.no_llm,
    )
    if result.get("error_msg"):
        print(result["error_msg"], file=sys.stderr)
        return 1
    return 0 if result.get("dividend_analysis") else 1


if __name__ == "__main__":
    raise SystemExit(main())
