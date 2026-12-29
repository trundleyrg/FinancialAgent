"""
pdf_page_engine.py — 共享 PDF 页级解析引擎

chapter_extractor / quarterly_metrics_extractor / script/extract_financial_statements
三个上层解析器共用的底层能力：

- fitz doc 的生命周期管理（单一持有者，上层通过 ``engine.doc`` 访问）
- 页级 memoize 缓存：同一页的文本块/表格/原始文本只解析一次。
  原实现在多报表重叠页区间上每页反复 ``fitz.open``，本引擎将每页
  成本降为「恰好一次」。
- ``find_tables`` 结果物化：表格数据立刻转为二维列表并关闭临时 doc，
  规避 PyMuPDF 在同一 doc 实例上连续调用多页 find_tables 时的状态污染。
- 表格上方表头文本提取（三层回退），供跨页合并判定使用。

设计约束：本引擎不做任何跨页合并 / 章节定位 / 字段映射等业务决策 ——
这些逻辑保留在各上层解析器中。引擎只负责「把一页解析成物化数据」，
因此跨页表格合并的行为与引擎改造前完全一致。
"""
import fitz  # PyMuPDF
from typing import Dict, List, Optional, Tuple

from src.utils.logger import chapter_logger

# 表格物化后的结构（键含义）：
#   table_data : 二维列表，find_tables().extract() 的物化结果（单元格保留原始值，含 None）
#   bbox       : (x0, y0, x1, y1)
#   y_top/y_bottom : bbox[1] / bbox[3]
#   col_count  : 表头列数（无表头为 0）
#   has_header : find_tables 是否识别出表头
#   cell_count : 单元格数量
TableDict = Dict


class PdfPageEngine:
    """按页解析并缓存物化结果。非线程安全（每个上层解析器各持一个实例）。"""

    def __init__(self, pdf_path: str):
        self.pdf_path = pdf_path
        self.doc = fitz.open(pdf_path)
        self.page_heights: List[float] = [page.rect.height for page in self.doc]
        # page_num -> (text_blocks, tables)
        self._page_elements_cache: Dict[int, Tuple[List[Dict], List[TableDict]]] = {}
        # page_num -> 原始页面文本（供 TOC/标题 fallback 扫描复用）
        self._page_text_cache: Dict[int, str] = {}

    # ------------------------------------------------------------------ 基础

    @property
    def total_pages(self) -> int:
        return len(self.doc)

    def page_height(self, page_num: int) -> float:
        return self.page_heights[page_num]

    def get_page_text(self, page_num: int) -> str:
        """原始页面文本（带缓存，供全文扫描类 fallback 复用）。"""
        cached = self._page_text_cache.get(page_num)
        if cached is None:
            cached = self.doc[page_num].get_text()
            self._page_text_cache[page_num] = cached
        return cached

    def close(self):
        self.doc.close()

    # ------------------------------------------------------------ 页元素提取

    def get_page_elements(self, page_num: int) -> Tuple[List[Dict], List[TableDict]]:
        """提取单页的文本块和表格（过滤页眉、页脚和表格区域内的文本）。

        与原 chapter_extractor.extract_page_elements 行为一致：
        - 文本块为 span 级，过滤页眉页脚、表格区域内文本，按 (y组, x) 排序
        - 表格数据物化为二维列表，按 y_top 排序
        - 表格提取使用独立临时 doc 规避 find_tables 状态污染

        注意：这里返回**全部**表格（含无表头的续表）。是否过滤无表头表
        由上层决定（chapter_extractor 过滤，quarterly 需要无表头续表）。
        """
        cached = self._page_elements_cache.get(page_num)
        if cached is not None:
            return cached

        page = self.doc[page_num]
        page_height = page.rect.height
        blocks = page.get_text("dict")["blocks"]

        # 先提取表格（独立 doc 避免 PyMuPDF 状态污染）
        tables = self._extract_page_tables(page_num)

        # 提取文本块（过滤图片、页眉页脚和表格区域内的文本）
        table_bboxes = [t["bbox"] for t in tables]
        text_blocks: List[Dict] = []
        for block in blocks:
            if block["type"] != 0:  # text block
                continue
            for line in block["lines"]:
                for span in line["spans"]:
                    if span["text"].strip() == "":
                        continue
                    text_block = {
                        "text": span["text"].strip(),
                        "bbox": span["bbox"],  # (x0, y0, x1, y1)
                        "y_top": span["bbox"][1],
                        "y_bottom": span["bbox"][3],
                    }
                    # 过滤页眉和页脚
                    if self._is_header_or_footer(text_block, page_height):
                        continue
                    # 过滤表格区域内的文本（避免重复）
                    if self._is_in_table(span["bbox"], table_bboxes):
                        continue
                    text_blocks.append(text_block)

        # 按 y 坐标（从上到下）和 x 坐标（从左到右）排序文本块
        # 使用 y 坐标容差（5像素）来判断是否在同一行
        def sort_key(block):
            y_top = block["y_top"]
            x_left = block["bbox"][0]
            y_group = round(y_top / 5)
            return (y_group, x_left)

        text_blocks.sort(key=sort_key)
        tables.sort(key=lambda t: t["y_top"])

        result = (text_blocks, tables)
        self._page_elements_cache[page_num] = result
        return result

    def get_page_tables(self, page_num: int) -> List[TableDict]:
        """单页物化表格列表（含无表头续表），按 y_top 排序。"""
        return self.get_page_elements(page_num)[1]

    def get_text_blocks(self, page_num: int) -> List[Dict]:
        """单页过滤后的文本块，按 (y组, x) 排序。"""
        return self.get_page_elements(page_num)[0]

    def _extract_page_tables(self, page_num: int) -> List[TableDict]:
        """单页表格提取（临时 doc + 物化）。失败时返回该页已成功提取的部分。"""
        tables: List[TableDict] = []
        try:
            tmp_doc = fitz.open(self.pdf_path)
            try:
                tmp_page = tmp_doc[page_num]
                # strategy="lines_strict": 只检测有线条边框的表格
                tabs = tmp_page.find_tables(strategy="lines_strict")
                for tab in tabs:
                    # 将表格数据立即物化为二维列表，避免后续引用跨 doc 表格对象
                    try:
                        tab_data = tab.extract()
                    except Exception as ex:
                        chapter_logger.warning(f"页面 {page_num} 表格 extract 失败: {ex}")
                        continue
                    tables.append({
                        "table": None,  # 已物化，无需保留原 Table 对象
                        "table_data": tab_data,
                        "bbox": tab.bbox,
                        "y_top": tab.bbox[1],
                        "y_bottom": tab.bbox[3],
                        "col_count": len(tab.header.cells) if tab.header else 0,
                        "has_header": tab.header is not None,
                        "cell_count": len(tab.cells) if tab.cells else 0,
                    })
            finally:
                tmp_doc.close()
        except Exception as e:
            chapter_logger.warning(f"页面 {page_num} 表格提取失败: {e}")
        return tables

    # -------------------------------------------------------------- 表头提取

    def get_table_header(self, page_num: int, table_y_top: float) -> str:
        """获取表格上方五行文本作为表头（与原 chapter_extractor 行为一致）。

        三层回退：
        1. 过滤后的文本块中，表格上方按行分组的最后 5 行
        2. 为空时（且非首页），取上一页底部 5 行（走缓存，无重复解析）
        3. 行数仍不足 2 时，绕过页眉过滤直接用页面原始行（避免章节标题被误过滤）
        """
        text_blocks = self.get_text_blocks(page_num)

        header_lines = self._header_lines_above(text_blocks, table_y_top)

        # 当header_lines为空时，取上一页最下面的五行文本作为header_lines
        if not header_lines and page_num > 0:
            pre_text_blocks = self.get_text_blocks(page_num - 1)
            header_lines = self._header_lines_above(pre_text_blocks, float("inf"))

        # 当header_lines为空或行数过少时，从页面原始文本获取表格上方的内容
        # （绕过extract_page_elements的页眉过滤，避免章节标题被误过滤）
        if len(header_lines) < 2:
            header_lines = self._raw_lines_above(page_num, table_y_top) or header_lines

        return "\n".join(header_lines).strip() if header_lines else ""

    @staticmethod
    def _header_lines_above(text_blocks: List[Dict], table_top: float) -> List[str]:
        """文本块中位于 table_top 之上的文本，按行分组后取最后 5 行。"""
        candidates = [b for b in text_blocks if b["y_bottom"] <= table_top]
        if not candidates:
            return []

        # 按行分组：同一行（y_top 相近，容差5px）的文本块按 x 坐标拼接
        rows: Dict[int, List[Dict]] = {}
        for block in candidates:
            if not block["text"]:
                continue
            y_group = round(block["y_top"] / 5)
            rows.setdefault(y_group, []).append(block)

        sorted_y_groups = sorted(rows.keys())
        last_groups = sorted_y_groups[-5:]

        header_lines = []
        for y_group in last_groups:
            row_blocks = sorted(rows[y_group], key=lambda b: b["bbox"][0])
            header_lines.append("".join(b["text"] for b in row_blocks))
        return header_lines

    def _raw_lines_above(self, page_num: int, table_top: float) -> List[str]:
        """绕过页眉过滤，从页面原始 dict 行提取表格上方最后 5 行。"""
        page = self.doc[page_num]
        page_dict = page.get_text("dict")
        raw_lines = []
        for block in page_dict["blocks"]:
            if block["type"] != 0:
                continue
            for line in block["lines"]:
                line_text = "".join(
                    span["text"].strip() for span in line["spans"] if span["text"].strip()
                )
                if not line_text:
                    continue
                y_top = line["spans"][0]["bbox"][1] if line["spans"] else 0
                if y_top < table_top:
                    raw_lines.append((y_top, line_text))
        raw_lines.sort(key=lambda x: x[0])
        return [text for _, text in raw_lines[-5:] if text]

    # -------------------------------------------------------------- 过滤辅助

    @staticmethod
    def _is_header_or_footer(text_block: Dict, page_height: float,
                             header_ratio: float = 0.10,
                             footer_ratio: float = 0.10) -> bool:
        """判断文本块是否为页眉或页脚（顶部/底部 10% 区域内）。"""
        y_top = text_block["y_top"]
        y_bottom = text_block["y_bottom"]

        header_threshold = page_height * header_ratio
        footer_threshold = page_height * (1 - footer_ratio)

        is_header = y_top < header_threshold
        is_footer = y_bottom > footer_threshold
        return is_header or is_footer

    @staticmethod
    def _is_in_table(bbox: Tuple[float, float, float, float],
                     table_bboxes: List[Tuple[float, float, float, float]],
                     overlap_threshold: float = 0.5) -> bool:
        """判断文本块是否位于表格区域内（重叠面积占比超过阈值）。"""
        if not table_bboxes:
            return False

        text_area = (bbox[2] - bbox[0]) * (bbox[3] - bbox[1])
        if text_area == 0:
            return False

        for table_bbox in table_bboxes:
            x_overlap = max(0, min(bbox[2], table_bbox[2]) - max(bbox[0], table_bbox[0]))
            y_overlap = max(0, min(bbox[3], table_bbox[3]) - max(bbox[1], table_bbox[1]))
            overlap_area = x_overlap * y_overlap
            if overlap_area / text_area >= overlap_threshold:
                return True

        return False
