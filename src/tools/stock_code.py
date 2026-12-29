"""股票代码输入归一化。"""
import re


def normalize_stock_code(stock_code: str) -> str:
    """去除交易所前缀和空白，将数字代码补齐至六位。"""
    code = re.sub(r"^(?:SH|SZ|BJ)\.?", "", stock_code.strip().upper())
    return code.zfill(6)
