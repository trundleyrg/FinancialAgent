from src.tools.pdf_page_engine import PdfPageEngine


def test_second_page_keeps_single_header_line_from_first_page(monkeypatch):
    engine = object.__new__(PdfPageEngine)
    monkeypatch.setattr(engine, "get_text_blocks", lambda page: [
        {"text": "现金流量表", "bbox": (0, 610, 90, 622), "y_top": 610, "y_bottom": 622},
    ] if page == 0 else [])
    monkeypatch.setattr(engine, "_raw_lines_above", lambda *_: [])
    assert engine.get_table_header(1, 40) == "现金流量表"
