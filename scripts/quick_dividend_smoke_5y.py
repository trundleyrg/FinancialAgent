"""使用五年窗口运行参数化红利分析冒烟测试。"""
if __package__:
    from .quick_dividend_smoke import main
else:
    from quick_dividend_smoke import main


if __name__ == "__main__":
    raise SystemExit(main(default_years=5))
