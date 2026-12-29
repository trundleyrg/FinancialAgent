from datetime import date

import akshare
import pandas as pd

from src.tools.company_profile_fetcher import fetch_business_segments


def test_business_segments_convert_text_dates_and_drop_missing_dates(monkeypatch):
    data = pd.DataFrame([
        {"报告日期": "2024/06/30", "主营构成": "有效"},
        {"报告日期": "日期错误", "主营构成": "无效"},
        {"报告日期": pd.NaT, "主营构成": "缺失"},
    ])
    monkeypatch.setattr(akshare, "stock_zygc_em", lambda **kwargs: data)

    segments = fetch_business_segments("000001")
    assert [(item["item_name"], item["report_date"]) for item in segments] == [
        ("有效", date(2024, 6, 30)),
    ]
