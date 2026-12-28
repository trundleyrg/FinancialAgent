import pytest
from pathlib import Path

from src.tools.chapter_extractor import PDFChapterExtractor


def _stub_extractor(text):
    extractor = object.__new__(PDFChapterExtractor)
    extractor.doc = [type("Page", (), {"get_text": lambda self: text})()]
    return extractor


def test_lookup_resolves_label_less_first_page():
    # ensure CSV exists in the workspace
    csv = Path("data/db/a_share_code_name.csv")
    if not csv.exists():
        pytest.skip("A-share CSV not built; run script/build_a_share_code_name.py")

    extractor = _stub_extractor("东阿阿胶股份有限公司\n2020年年度报告\n")
    info = extractor.get_company_info()
    assert info[2] == "000423"


def test_returns_5_tuple_when_csv_missing(monkeypatch):
    # force the local CSV fallback to raise FileNotFoundError; chapter_extractor
    # must swallow it and still hand back a 5-tuple without raising.
    from src.tools.a_share_code_lookup import AShareCodeLookup

    def _raise(self, csv_path=None):
        raise FileNotFoundError(csv_path)

    monkeypatch.setattr(AShareCodeLookup, "__init__", _raise)

    extractor = _stub_extractor("某某从未存在公司\n2020年年度报告\n")
    info = extractor.get_company_info()
    assert isinstance(info, tuple)
    assert len(info) == 5
    assert isinstance(info[2], str)


def test_code_falls_back_to_filename():
    """PDF 正文里没有「证券代码」时 → 从文件名拿代码。

    实测大华股份 002236 的**半年报**是「全文」版 PDF:封面只有公司名 +
    报告标题,整份文档里都没有「证券代码」那一行 → 正文扫描与本地 CSV
    回退都拿不到代码 → 入库时 stock_code 落成空串,数据存进去却查不出来。
    下载器的命名规则是「{简称}_{代码}_{年}{期间}.pdf」,代码就在文件名里。
    """
    extractor = object.__new__(PDFChapterExtractor)
    extractor.pdf_path = "data/002236/大华股份_002236_2025H1.pdf"
    extractor.doc = [type("Page", (), {"get_text": lambda self: "浙江大华技术股份有限公司\n2025 年半年度报告\n"})()]
    info = extractor.get_company_info()
    assert info[2] == "002236"
    assert info[1] == "大华股份"