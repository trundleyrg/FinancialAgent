"""
TOC Fallback Parser - 当 PyMuPDF 的 get_toc() 返回空时，尝试从 PDF 内容中解析目录
"""
import re
import fitz  # PyMuPDF
from typing import List, Tuple, Optional

from src.utils.logger import chapter_logger


class TOCFallbackParser:
    """
    当 PDF 的内置 TOC (get_toc()) 为空时，从 PDF 页面内容中解析目录结构

    返回格式与 get_toc() 一致: [[level, title, page], ...]
    level: 1 表示一级章节, 2 表示二级章节, 以此类推
    title: 章节标题
    page: 页码（从1开始，与 get_toc() 保持一致）
    """

    # 使用正则表达式匹配各级别章节标题
    # 一级章节: 第一节、第二节、...、第十二节、第十三节...
    LEVEL_1_PATTERN = re.compile(
        r'^第([一二三四五六七八九十百千零]+)节\s*(.+)$'
    )

    # 二级章节: 一、二、三、...、十、十一、...
    LEVEL_2_PATTERN = re.compile(
        r'^([一二三四五六七八九十百千零]+)、\s*(.+)$'
    )

    # 三级章节: 1、2、3、...、10、11、...
    LEVEL_3_PATTERN = re.compile(
        r'^([0-9]+)、\s*(.+)$'
    )

    # 四级章节: （1）、（2）、...、（10）、... 或 (1)、(2)、...
    # 括号中只能是阿拉伯数字
    LEVEL_4_PATTERN = re.compile(
        r'^[\（\(]([0-9]+)[\）\)]\s*(.+)$'
    )

    # 章节标题级别映射
    CHAPTER_PATTERNS = [
        (1, LEVEL_1_PATTERN),
        (2, LEVEL_2_PATTERN),
        (3, LEVEL_3_PATTERN),
        (4, LEVEL_4_PATTERN),
    ]

    def __init__(self, pdf_path: str):
        self.pdf_path = pdf_path
        self.doc = fitz.open(pdf_path)
        self.toc: List[Tuple[int, str, int]] = []

    def parse(self) -> List[Tuple[int, str, int]]:
        """
        执行 TOC 解析主流程
        :return: [[level, title, page], ...]
        """
        toc_entries = self._scan_chapter_titles()
        if toc_entries:
            chapter_logger.info(f"[TOC Fallback] 通过扫描章节标题解析到 {len(toc_entries)} 个条目")
            self.toc = toc_entries
            return self.toc

        chapter_logger.warning(f"[TOC Fallback] 无法从 PDF 中解析出 TOC")
        self.toc = []
        return self.toc

    def _scan_chapter_titles(self) -> List[Tuple[int, str, int]]:
        """
        扫描 PDF 所有页面，使用正则表达式匹配章节标题
        :return: [(level, title, page), ...]
        """
        entries = []

        for page_num in range(len(self.doc)):
            page = self.doc[page_num]
            text = page.get_text()

            # 按行处理文本
            lines = text.split('\n')
            for line in lines:
                line = line.strip()
                if not line:
                    continue

                entry = self._try_parse_chapter_title(line, page_num + 1)
                if entry:
                    # 避免重复条目
                    if entry not in entries:
                        entries.append(entry)

        # 按页码和级别排序
        entries.sort(key=lambda x: (x[2], x[0]))
        return entries

    def _try_parse_chapter_title(self, text: str, page_num: int) -> Optional[Tuple[int, str, int]]:
        """
        使用正则表达式解析章节标题
        :param text: 文本内容
        :param page_num: 页码（从1开始）
        :return: (level, title, page) 或 None
        """
        text = text.strip()
        if not text:
            return None

        # 遍历各级别正则表达式进行匹配
        for level, pattern in self.CHAPTER_PATTERNS:
            match = pattern.match(text)
            if match:
                title = match.group(2).strip()
                page = page_num

                # 过滤无效标题
                if not title or len(title) < 1:
                    continue

                # 过滤掉明显不是章节标题的内容
                skip_patterns = [
                    r'^\d+$',  # 纯数字
                    r'^[a-zA-Z]+$',  # 纯字母
                    r'^\d+\.\d+',  # 小数
                    r'^第\d+页',  # 页码标注
                ]
                for skip_pattern in skip_patterns:
                    if re.match(skip_pattern, title):
                        return None

                return (level, text, page)

        return None

    def close(self):
        self.doc.close()


def parse_toc_fallback(pdf_path: str) -> List[Tuple[int, str, int]]:
    """
    便捷函数：当 get_toc() 返回空时，尝试解析 PDF 的目录
    :param pdf_path: PDF 文件路径
    :return: [[level, title, page], ...] 或空列表
    """
    parser = TOCFallbackParser(pdf_path)
    try:
        return parser.parse()
    finally:
        parser.close()
