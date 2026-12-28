"""
chapter_extractor.py     # 负责识别和提取 PDF 指定章节

使用fitz.open().get_toc()的方式定位章节位置和表格关系。
支持异步并行解析以加快处理速度。
"""
import re
from typing import Any, List, Tuple, Dict, Optional
from concurrent.futures import ProcessPoolExecutor, as_completed
from functools import partial
import os

from src.utils.logger import chapter_logger
from src.db.table_models import TableWithHeader
from src.tools.toc_fallback_parser import parse_toc_fallback
from src.tools.pdf_page_engine import PdfPageEngine

# 报告标题行模式："{年} 年{期间}报告"
# 顺序敏感：'第一季度' / '第三季度' / '半年度' 必须在 '年度' 之前，
# 否则 "半年度报告" 会先命中 "年度" 被判成 FY。
REPORT_TITLE_PATTERN = re.compile(
    r'(?P<year>(?:19|20)\d{2})\s*年\s*'
    r'(?P<label>第一季度|第三季度|半年度|年度)'
)

# 标题里的期间关键词 → report_period 取值
REPORT_PERIOD_BY_LABEL = {
    '第一季度': 'Q1',
    '第三季度': 'Q3',
    '半年度': 'H1',
    '年度': 'FY',
}

# 回退用的关键词表：顺序敏感，半年度必须先于年度
_REPORT_PERIOD_KEYWORDS = (
    ('第三季度报告', 'Q3'),
    ('三季报', 'Q3'),
    ('第一季度报告', 'Q1'),
    ('一季报', 'Q1'),
    ('半年度报告', 'H1'),
    ('半年报', 'H1'),
    ('中报', 'H1'),
    ('半年度财务报告', 'H1'),
    ('年度报告', 'FY'),
    ('年报', 'FY'),
    ('年度财务报告', 'FY'),
)

# 章节标题的编号前缀（"1、" "(一)" "第X节" …）—— 拿章节名比对前要先剥掉它。
#
# 为什么需要:年报正文里到处是「1、对合并资产负债表的影响」「2、对合并利润表的
# 影响」这类**会计政策变更说明的小标题**,它们**含有**章节名。只做子串包含匹配
# 会先命中它们 → 章节起始页被定位到说明页 → 那张报表整张没解析出来
# (实测军信股份 301109 2023 年报:合并资产负债表与合并利润表都定位到第 127 页,
# 合并利润表没解析出来 → 该年度在多年分析里整年缺失)。
_NUM_PREFIX_RE = re.compile(
    r'^(?:'
    r'[（(]?[一二三四五六七八九十]+[）)]?[\s、.]*'   # 一、 (一) 一.
    r'|[0-9]+[\s、.．]*'                            # 1、 1. 1．
    r'|[（(][0-9一二三四五六七八九十]+[）)][\s、.]*'   # (1) （一）
    r'|第[一二三四五六七八九十]+[章节部分]\s*'
    r')'
)


def _strip_section_numbering(title: str) -> str:
    """剥掉章节标题的编号前缀 → 干净的章节名。

    PDF 文本常把编号拆到上一行(「1、合并资产负债表」被拆成「、合并资产负债表」),
    所以还要把残留的顿号/逗号等前导符号去掉。
    """
    s = _NUM_PREFIX_RE.sub('', (title or "").strip()).strip()
    return s.lstrip("、,.·,;:：)）]】 　")


# 报表章节 → 该报表的**标志性行标签**(用来在表头认不出章节名时认出是哪张表)。
#
# 依据是模型里的科目名(与 ORM help_text 一致):资产负债表有「资产总计/负债合计」,
# 利润表有「营业收入/净利润」,现金流量表有「经营活动产生的现金流量净额」。
_STATEMENT_ROW_HINTS: Dict[str, Tuple[str, ...]] = {
    "合并资产负债表": ("资产总计", "负债合计", "流动资产合计", "所有者权益合计"),
    "母公司资产负债表": ("资产总计", "负债合计", "流动资产合计"),
    "合并利润表": ("营业收入", "营业总收入", "营业总成本", "净利润"),
    "母公司利润表": ("营业收入", "营业总收入", "营业总成本", "净利润"),
    "合并现金流量表": (
        "经营活动产生的现金流量净额", "投资活动产生的现金流量净额",
        "筹资活动产生的现金流量净额",
    ),
    "母公司现金流量表": (
        "经营活动产生的现金流量净额", "投资活动产生的现金流量净额",
    ),
    "股份变动情况": ("股份总数", "有限售条件股份", "无限售条件流通股份"),
}


def _header_has_section(header_text: str, variants: List[str]) -> bool:
    """表头里有没有「这个章节」的**标题行**?

    判据要按**行**来,不能对整段表头做子串包含 —— 否则
    「2、限售股份变动情况」会被当成「股份变动情况」(前者含后者)→
    挑中限售股变动表 → 列过滤后剩 0 行 → 股份变动情况整张表静默丢失
    (实测大华股份 002236 的 2021 年报)。
    """
    for raw_line in (header_text or "").split("\n"):
        stripped = _strip_section_numbering(raw_line.strip())
        if not stripped:
            continue
        for v in variants:
            if stripped == v:
                return True
            if stripped.startswith(v) and len(stripped) - len(v) <= 8:
                return True
    return False


def parse_report_period(text: str) -> Tuple[int, Optional[str]]:
    """从报告文本中解析 (report_year, report_period)。

    report_period 取值 'Q1' / 'H1' / 'Q3' / 'FY'；解析不到返回 (0, None)。

    按行扫描并返回**第一个**命中报告标题模式的行。首页的公司名行
    （"河南羚锐制药股份有限公司2025 年第一季度报告"）总是第一行，
    比"全文首个正则命中"更可靠 —— 正文里可能出现其他年份的对比数字。
    """
    for line in text.split('\n'):
        m = REPORT_TITLE_PATTERN.search(line)
        if m:
            return int(m.group('year')), REPORT_PERIOD_BY_LABEL[m.group('label')]

    # 回退：标题行没有年份时用关键词判定，期间关键词的顺序敏感
    for keyword, period in _REPORT_PERIOD_KEYWORDS:
        if keyword not in text:
            continue
        year = 0
        for line in text.split('\n'):
            if keyword in line:
                ym = re.search(r'(?:19|20)\d{2}', line)
                if ym:
                    year = int(ym.group(0))
                break
        return year, period

    return 0, None


class PDFChapterExtractor:
    def __init__(self, pdf_path: str):
        self.pdf_path = pdf_path
        # 共享页级解析引擎：持有 doc、页级缓存、表格物化
        self.engine = PdfPageEngine(pdf_path)
        self.doc = self.engine.doc  # 兼容历史引用（self.doc 在本类内多处使用）
        # TOC 优先用 PDF 内置书签（毫秒级）；为空才走全文扫描 fallback
        toc = self.doc.get_toc()
        if not toc:
            toc = parse_toc_fallback(pdf_path)
        self.toc = toc
        self.page_heights = self.engine.page_heights
        
    def get_company_info(self):
        """
        从PDF文档第一页中提取公司名称、公司代码和年份
        :return: tuple of (company_name, company_code, year)
        """
        page = self.doc[0]  # 第一页
        text = page.get_text()
        lines = text.split('\n')

        company_name = ""
        company_short_name = ""
        company_code = ""

        # 查找公司名称
        for line in lines:
            line = line.strip()

            # 查找公司名称，通常包含"股份有限公司"或"有限公司"
            if "股份有限公司" in line or "有限公司" in line:
                company_name = line.strip()
                match = re.search(r'(.+?(?:股份有限公司|有限公司))', line)
                if match:
                    company_name = match.group(1).strip()
                break
            elif "公司" in line and ("有限" in line or "股份" in line):
                company_name = line.strip()
                break

        # 查找公司简称
        for line in lines:
            line = line.strip()
            # 匹配"公司简称"、"股票代码"、"证券代码"等
            match = re.search(r'(?:公司简称)[:：\s]*([^0-9]+)', line)
            if match:
                company_short_name = match.group(1).strip()
                break

        # 查找公司代码，通常在文档中以"证券代码"、"股票代码"等形式出现
        for line_idx, line in enumerate(lines):
            line_stripped = line.strip()
            # 匹配证券代码、股票代码等
            code_matches = re.search(r'(?:证券代码|股票代码|代码)[:：\s]*([0-9]{6})', line_stripped)
            if code_matches:
                company_code = code_matches.group(1)
                break
            # 也可能在公司名称附近直接出现6位数字代码
            if company_name and company_name in line_stripped:
                nearby_lines = [line_stripped]
                if line_idx > 0:
                    nearby_lines.append(lines[line_idx - 1].strip())
                if line_idx < len(lines) - 1:
                    nearby_lines.append(lines[line_idx + 1].strip())

                for near_line in nearby_lines:
                    code_match = re.search(r'([0-9]{6})', near_line)
                    if code_match and code_match.group(1) != '000000':  # 排除无效代码
                        company_code = code_match.group(1)
                        break
                if company_code:
                    break

        # 首页是**纯封面**时拿不到代码与简称(公司名 + 报告标题而已),
        # 两者都在后面的「公司简介」章节里 —— 实测神火股份(000933)在第 7 页:
        # 「股票简称 神火股份 股票代码 000933」;东阿阿胶/羚锐的年报首页带代码,
        # 所以这条路径以前没被触发过。
        # 首页没抽到 → 往后扫几页(公司简介通常在目录之后)。
        if not company_code or not company_short_name:
            short_name, code = self._scan_company_info_pages()
            company_code = company_code or code
            company_short_name = company_short_name or short_name

        # 从报告标题行解析年份与报告期间（覆盖年报/半年报/一季报/三季报）
        year, report_period = parse_report_period(text)

        if not company_code and (company_name or company_short_name):
            try:
                from src.tools.a_share_code_lookup import AShareCodeLookup

                lookup = getattr(self, "_a_share_lookup", None)
                if lookup is None:
                    lookup = AShareCodeLookup()
                    self._a_share_lookup = lookup
                # CSV 数据源仅含股票简称；无“公司简称”标签时从全称剥离公司后缀作为简称查询
                lookup_short_name = company_short_name or re.sub(
                    r"(?:股份有限公司|有限公司)$", "", company_name
                )
                resolved = lookup.lookup(company_name, lookup_short_name)
                if resolved:
                    company_code = resolved
                    chapter_logger.info(
                        "get_company_info: 通过本地 CSV 回退得到股票代码 %s (company_name=%r)",
                        company_code,
                        company_name,
                    )
            except FileNotFoundError:
                chapter_logger.warning("get_company_info: A-share CSV 缺失，跳过本地回退")

        # 文件名兜底:下载器把文件命名成「{简称}_{代码}_{年}{期间}.pdf」
        # (见 download_cninfo_reports 的 save_pdf),代码就在文件名里。
        #
        # 为什么需要:有些 PDF 是「全文」版(如大华股份 002236 的半年报),
        # 封面只有公司名 + 报告标题,**整份文档里都没有「证券代码」那一行**
        # → 前面的正文扫描与本地 CSV 回退都拿不到代码 → 入库时 stock_code
        # 落成空串,数据存进去了却查不出来(实测 002236 的 2025/2026 半年报)。
        if not company_code:
            m = re.search(r'_(\d{6})_', os.path.basename(getattr(self, "pdf_path", "") or ""))
            if m:
                company_code = m.group(1)
                chapter_logger.info(
                    "get_company_info: 从文件名回退得到股票代码 %s (%s)",
                    company_code, os.path.basename(getattr(self, "pdf_path", "") or ""),
                )

        # 简称同样能从文件名拿(「{简称}_{代码}_{年}{期间}.pdf」)
        if not company_short_name:
            m = re.match(
                r'(.+?)_\d{6}_\d{4}', os.path.basename(getattr(self, "pdf_path", "") or "")
            )
            if m:
                company_short_name = m.group(1)

        return company_name, company_short_name, company_code, year, report_period

    
    def _scan_company_info_pages(self, max_pages: int = 10) -> tuple:
        """往后翻几页找「股票简称 / 股票代码」。

        有些年报首页是**纯封面**(只有公司名 + 报告标题),代码在后面的
        「公司简介」章节里 —— 实测神火股份(000933)在第 7 页:
        「股票简称 神火股份 股票代码 000933」。

        Returns:
            (company_short_name, company_code),都没找到时是 ("", "")。
        """
        short_name = ""
        company_code = ""
        for page_idx in range(1, min(max_pages, len(self.doc))):
            try:
                page_text = self.doc[page_idx].get_text()
            except Exception:
                continue
            lines = [ln.strip() for ln in page_text.split("\n")]
            for idx, line in enumerate(lines):
                if not line:
                    continue
                if not company_code:
                    m = re.search(
                        r'(?:证券代码|股票代码)[:：\s]*([0-9]{6})', line
                    )
                    if m:
                        company_code = m.group(1)
                    elif re.fullmatch(r'(?:证券代码|股票代码)[:：]?', line):
                        # 标签与值被 PyMuPDF 拆成两行(实测神火股份第 7 页:
                        # 「股票代码」/「000933」)→ 取下一行
                        nxt = lines[idx + 1] if idx + 1 < len(lines) else ""
                        m2 = re.search(r'([0-9]{6})', nxt)
                        if m2:
                            company_code = m2.group(1)
                if not short_name:
                    m = re.search(
                        r'(?:股票简称|公司简称)[:：\s]*([^\s0-9]{2,10})', line
                    )
                    if m:
                        short_name = m.group(1).strip()
                    elif re.fullmatch(r'(?:股票简称|公司简称)[:：]?', line):
                        nxt = lines[idx + 1] if idx + 1 < len(lines) else ""
                        if nxt and not re.search(r'[0-9]', nxt):
                            short_name = nxt.strip()
            if company_code and short_name:
                break
        if company_code or short_name:
            chapter_logger.info(
                "get_company_info: 在第 2-%d 页找到公司信息 简称=%r 代码=%r",
                max_pages, short_name, company_code,
            )
        return short_name, company_code

    def find_section_range(self, section_title: str, section_level: int=None) -> Tuple[int, int]:
        """
        定位章节页码范围, 支持不指定section_level的模糊匹配。
        :param section_title: 目标章节标题
        :param section_level: 指定层级做精确匹配；None 时模糊匹配第一个
            包含标题的条目并采用其层级
        :return: (起始页, 结束页) 页码从0开始
        """
        # 查找起始页。章节名要认**变体**(季报写「合并年初到报告期末利润表」)。
        variants = self._section_title_variants(section_title)
        matched_idx = None
        matched_level = None
        for idx, entry in enumerate(self.toc):
            title = entry[1]
            if self._title_is_section(title, variants) and (
                section_level is None or entry[0] == section_level
            ):
                start_page = entry[2] - 1
                matched_idx = idx
                matched_level = entry[0]
                break

        if matched_idx is None or matched_level is None or start_page is None:
            raise ValueError(f"未找到章节: {section_title}")

        # 结束页：默认到文档末尾，之后寻找下一个同层级条目所在页
        end_page = len(self.doc) - 1
        for entry in self.toc[matched_idx + 1:]:
            if entry[0] == matched_level:
                end_page = entry[2] - 1
                break

        chapter_logger.info(f"目标章节：{section_title} 起始页:{start_page} 结束页:{end_page}")
        return start_page, end_page

    def extract_page_elements(self, page_num: int) -> Tuple[List[Dict], List]:
        """
        提取单页的文本块和表格（过滤页眉、页脚和表格区域内的文本）
        :return: (文本块列表, 表格列表)

        底层委托 PdfPageEngine（页级缓存，同一页只解析一次）。引擎返回
        该页**全部**物化表格；此处按原有行为只保留「有表头且有单元格」
        的有效表格。
        """
        text_blocks, tables = self.engine.get_page_elements(page_num)
        valid_tables = [
            t for t in tables if t.get("has_header") and t.get("cell_count")
        ]
        return text_blocks, valid_tables

    def should_merge_tables(self, table1: Dict, table2: Dict, 
                           page1_height: float, page2_height: float,
                           col_tolerance: int = 1) -> bool:
        """
        判断两个表格是否应合并（跨页表格）
        """
        # 条件1: 表1接近页底（底部在页面85%以下）
        if table1["y_bottom"] < page1_height * 0.85:
            return False
        
        # 条件2: 表2接近页顶（顶部在页面15%以上）
        if table2["y_top"] > page2_height * 0.15:
            return False
        
        # 条件3: 列数相同或相近
        if abs(table1["col_count"] - table2["col_count"]) > col_tolerance:
            return False
        
        # 条件4: x方向位置重叠（列对齐）
        x_overlap = max(0, min(table1["bbox"][2], table2["bbox"][2]) - max(table1["bbox"][0], table2["bbox"][0]))
        x_union = max(table1["bbox"][2], table2["bbox"][2]) - min(table1["bbox"][0], table2["bbox"][0])
        if x_union == 0 or x_overlap / x_union < 0.7:  # 重叠度<70%
            return False
        
        return True

    def merge_table_data(self, main_table: List[List[str]],
                        continuation_table: List[List[str]]) -> List[List[str]]:
        """合并跨页表格数据（跳过续表的表头行）。

        续页常重复表头（"项目 | 附注 | 2024 年度 | 2023 年度"）。
        直接拼接会让表内出现两行表头,后续按行序解析时数据整体错位一行。
        这里把续表开头的重复表头去掉。

        识别方式:续表首行首格是 "项目"/"科目" 等表头标签 —— 真正的数据行
        不会以这些词开头。
        """
        if not continuation_table:
            return list(main_table)
        first = continuation_table[0]
        first_label = str(first[0] or "").replace("\n", "").strip() if first else ""
        if first_label in ("项目", "科目"):
            return list(main_table) + list(continuation_table[1:])
        return list(main_table) + list(continuation_table)

    # 主要报表名关键词。按长度降序匹配,保证「合并利润表」不会被「利润表」抢先,
    # 「合并所有者权益变动表」不会被「所有者权益变动表」抢先。
    _STATEMENT_KEYWORDS = (
        "合并所有者权益变动表", "母公司所有者权益变动表",
        "合并股东权益变动表", "母公司股东权益变动表",
        "合并资产负债表", "母公司资产负债表",
        # 季报写法(实测神火股份 2026 三季报):「合并年初到报告期末利润表」
        # 「合并年初到报告期末现金流量表」—— 比年报多一段,不含标准名,
        # 不加这两个关键词会识别不出报表边界,跨页合并会串表。
        "合并年初到报告期末利润表", "合并年初到报告期末现金流量表",
        "合并利润表", "母公司利润表",
        "合并现金流量表", "母公司现金流量表",
        "合并综合收益表", "母公司综合收益表",
    )

    # 各主要报表的「第一个小节标题」—— 它只可能出现在报表开头,
    # 续页不可能从它开始(续页顶多是「二、xxx」或普通数据行)。
    # 用于在 header 无报表名时判定"下一张表是新报表"。
    _STATEMENT_FIRST_SECTION = (
        # 利润表:一、营业总收入(合并) / 一、营业收入(母公司)
        re.compile(r"^一[、.]\s*(营业总收入|营业收入)"),
        # 现金流量表:一、经营活动产生的现金流量：
        re.compile(r"^一[、.]\s*经营活动产生的现金流"),
        # 资产负债表:首个分类「流动资产：」/「资产：」(母公司老版)。
        # 注意排除「非流动资产：」—— 那是资产负债表的**第二个**分类,
        # 出现在表内中段,不是报表起点。
        re.compile(r"^(?:流动资产|资产)[：:]"),
    )

    @classmethod
    def _detect_statement_kind(cls, header: str) -> Optional[str]:
        """从表头文本里识别所属报表名,识别不出返回 None。

        支持 A 股年报常见的两种写法:
          带 TOC 编号:  "3、合并利润表" / "4、母公司利润表"
          裸标题:      "合并利润表" / "母公司利润表"

        两者都靠「包含报表名关键词」判定,编号前缀自然被包含。
        """
        if not header:
            return None
        for kw in cls._STATEMENT_KEYWORDS:
            if kw in header:
                return kw
        return None

    @classmethod
    def _is_statement_start_row(cls, rows: Any) -> bool:
        """判断表的首个数据行是否是某报表的**第一个小节标题**。

        用于表头无报表名时的兜底判定:若下一张表从「一、营业总收入」这种
        顶级小节开始,说明它是**新报表**而非当前报表的续页,不能拼接。

        参数两种形态都支持:
          - 整张表的多行数据 ``[["一、营业总收入", "", ...], ...]``
          - 单行 ``["一、营业总收入", "", ...]``

        会跳过开头的重复表头行(首格为 "项目"/"科目")。
        """
        if not rows:
            return False
        # 单行形态:第一格就是字符串
        if isinstance(rows[0], str):
            candidates = [rows]
        else:
            candidates = list(rows)[:3]
        for row in candidates:
            if not row:
                continue
            label = str(row[0] or "").replace("\n", "").strip()
            if not label:
                continue
            if label in ("项目", "科目"):
                continue  # 重复表头,继续看下一行
            return any(p.match(label) for p in cls._STATEMENT_FIRST_SECTION)
        return False

    @staticmethod
    def _header_indicates_other_statement(
        next_header: str, current_header: str = ""
    ) -> bool:
        """判断 next_header 是否提示这是另一张报表的起点（不同于 current_header 所属报表）。

        用于跨页合并时避免把后续报表的起点表格错误地拼接到当前报表尾部。

        注意:不能只靠 header —— 很多 PDF 的表头只是 "2024 年1—12 月|单位：元"
        这种抬头,不含报表名,此时由调用方用表内容兜底判定
        (见 ``_is_statement_start_row``)。
        """
        if not next_header:
            return False

        next_stmt = PDFChapterExtractor._detect_statement_kind(next_header)
        if next_stmt is None:
            return False  # 没识别出报表标题，可能只是页眉，继续按物理位置合并判断

        current_stmt = PDFChapterExtractor._detect_statement_kind(current_header)


        # 如果 current 未识别出报表标题，退化为：只要 next 标识为新报表起点就拒绝合并
        if current_stmt is None:
            return True

        return next_stmt != current_stmt

    def extract_tables_in_section(self, start_page: int, end_page: int) -> List[TableWithHeader]:
        """
        提取指定章节范围内的所有表格（含表头关联和跨页合并）
        """
        # 步骤1: 提取所有原始表格
        raw_tables = []
        for page_num in range(start_page, end_page + 1):
            tables = self.extract_page_elements(page_num)[1]
            for tab in tables:
                header = self.engine.get_table_header(
                    page_num, tab["y_top"]
                )
                raw_tables.append(TableWithHeader(
                    table_data=tab.get("table_data", []),  # 已物化的二维列表
                    header_text=header,
                    page_start_num=page_num,
                    page_end_num=page_num,
                    bbox=tab["bbox"]
                ))

        # 步骤2: 合并跨页表格
        merged_tables = []
        i = 0
        while i < len(raw_tables):
            current = raw_tables[i]
            # 检查是否与后续表格合并
            j = i + 1
            while j < len(raw_tables):
                next_tab = raw_tables[j]
                # 必须是连续页面
                if next_tab.page_start_num != current.page_start_num + (j - i):
                    break
                # 检查表头：若 next_tab 的表头包含其它报表的标题，说明是另一张报表的起点，
                # 则不合并，避免把后续报表混入当前报表
                if self._header_indicates_other_statement(
                    next_tab.header_text, current.header_text
                ):
                    break
                # 兜底：表头可能只是 "2024 年1—12 月|单位：元" 这种抬头，不含报表名
                # (600285 版式)，此时用**表内容**判定 —— 若下一张表从某个报表的
                # 第一个顶级小节开始（一、营业总收入 / 一、经营活动产生的现金流量：/
                # 流动资产：），它就是**新报表**而非当前报表的续页，不能拼接。
                if self._is_statement_start_row(next_tab.table_data):
                    break
                # 检查合并条件
                page1_h = self.page_heights[current.page_start_num + (j - i - 1)]
                page2_h = self.page_heights[next_tab.page_start_num]
                if self.should_merge_tables(
                    {"bbox": current.bbox, "y_bottom": current.bbox[3],
                     "col_count": len(current.table_data[0]) if current.table_data else 0},
                    {"bbox": next_tab.bbox, "y_top": next_tab.bbox[1],
                     "col_count": len(next_tab.table_data[0]) if next_tab.table_data else 0},
                    page1_h, page2_h
                ):
                    # 列数必须完全一致 —— 容差 ±1 会让两表行宽不同,
                    # 拼接后 DataFrame 补 None 导致列错位。
                    cur_cols = len(current.table_data[0]) if current.table_data else 0
                    next_cols = len(next_tab.table_data[0]) if next_tab.table_data else 0
                    if cur_cols and next_cols and cur_cols != next_cols:
                        chapter_logger.debug(
                            "跨页合并跳过:列数不同 current=%d next=%d", cur_cols, next_cols,
                        )
                        break
                    # 合并数据（跳过续页重复表头）
                    current.table_data = self.merge_table_data(
                        current.table_data, next_tab.table_data,
                    )
                    current.page_end_num = next_tab.page_end_num  # 更新结束页码
                    current.bbox = (
                        min(current.bbox[0], next_tab.bbox[0]),
                        current.bbox[1],
                        max(current.bbox[2], next_tab.bbox[2]),
                        next_tab.bbox[3]
                    )
                    current.is_merged = True
                    j += 1
                else:
                    break

            # 从 header_text 中提取单位（货币单位，如千元、万元、美元等）
            # 匹配 "单位：XXX 币种" 的模式，排除"编制单位"
            unit_match = re.search(r'(?<!编制)单位[：:]\s*([千百万美港元欧元\d元]+)', current.header_text)
            if unit_match and not current.unit:
                current.unit = unit_match.group(1).strip()
            #
            currency_match = re.search(r'币种[：:]\s*([A-Za-z人民币港元美元欧元]+)', current.header_text)
            if currency_match and not current.currency:
                current.currency = currency_match.group(1).strip()

            merged_tables.append(current)
            i = j  # 跳过已合并的表格
        
        if (len(merged_tables) == 1 and start_page == merged_tables[0].page_start_num - 1) or (len(merged_tables) > 1 and start_page == merged_tables[-2].page_start_num - 1):
            # 第一个表的表头在start_page页的底部
            # 使用 page.get_text() 获取文本，提取表格上面的五行作为 header_text
            page = self.doc[start_page]
            table_y_top = merged_tables[0].bbox[1]  # 表格的顶部 y 坐标

            # 获取页面的文本块（包含位置信息）
            page_dict = page.get_text("dict")
            text_lines = []

            for block in page_dict["blocks"]:
                if block["type"] == 0:  # text block
                    for line in block["lines"]:
                        # 合并一行的所有 span 文本
                        line_text = "".join(span["text"].strip() for span in line["spans"] if span["text"].strip())
                        if line_text:
                            # 使用行的 y_top（取第一个 span 的 y_top）
                            y_top = line["spans"][0]["bbox"][1] if line["spans"] else 0
                            text_lines.append({
                                "text": line_text,
                                "y_top": y_top
                            })

            # 提取表格上方的五行文本
            above_lines = [line for line in text_lines if line["y_top"] < table_y_top]
            # 取最后5行（最接近表格的5行）
            top5_lines = above_lines[-5:] if len(above_lines) >= 5 else above_lines

            if top5_lines:
                new_header_text = "\n".join([line["text"] for line in top5_lines])
                # 更新第一个表格的表头
                merged_tables[0].header_text = new_header_text + merged_tables[0].header_text

        return merged_tables
    
    def extract_section_tables(self, section_title: str, section_level: int = 1) -> List[TableWithHeader]:
        """
        提取指定章节的所有表格
        """
        start_page, end_page = self.find_section_range(section_title, section_level=section_level)
        tables = self.extract_tables_in_section(start_page, end_page)
        return tables

    def extract_main_tables(self) -> Dict[str, Optional[TableWithHeader]]:
        """
        获取主要表

        解析顺序:
        1. 主路径:通过 toc 找章节起止页,extract_section_tables
        2. Fallback:若章节没在 toc 里(某些 PDF 的 toc 只到二级章节,
           "合并资产负债表" 嵌在 "二、财务报表" 章节里),
           扫描 PDF 全文,找含 section_title 的页面作为 start,
           到下一个同类章节标题作为 end
        """
        # 主要表情况
        main_tables = {
            "合并资产负债表": [3],
            "母公司资产负债表": [3],
            "合并利润表": [3],
            "母公司利润表": [3],
            "合并现金流量表": [3],
            "母公司现金流量表": [3],
            "股份变动情况": [3]
        }
        # 提取主要报表
        for section_title in main_tables.keys():
            try:
                tables = self.extract_section_tables(section_title, section_level=3)
            except ValueError as exc:
                # TOC 解析失败 → 直接走文本扫描 fallback
                chapter_logger.debug(
                    "extract_section_tables(%s) 失败,走文本扫描 fallback: %s",
                    section_title, exc,
                )
                tables = []
            if len(tables) > 1:
                # 当前页中找到两个以上的表格，判断表头前的文本中是否出现相关文本
                # 同义词(如"普通股股份变动情况")也要算匹配,允许早期年报用语变体。
                variants = self._section_title_variants(section_title)
                picked = self._pick_best_by_header(tables, variants)
                if picked is not None:
                    main_tables[section_title] = picked
                else:
                    chapter_logger.warning(
                        f"primary 多表均不匹配 {section_title},降级 fallback...",
                    )
                    # 降级:走进 fallback 路径继续尝试(extract_main_tables 整体循环
                    # 走完后这一项仍是初始占位值,这里主动重赋值,避免下一轮)
                    fallback_tables = self._extract_main_table_by_text_fallback(section_title)
                    if fallback_tables:
                        picked = self._pick_best_by_header(fallback_tables, variants)
                        if picked is None:
                            # 标题对不上 → 按「像不像财务报表」挑
                            picked = self._pick_best_statement_table(fallback_tables, section_title)
                            if picked is None:
                                picked = fallback_tables[0]
                            chapter_logger.warning(
                                f"fallback 多表也不匹配 {section_title};"
                                f"降级挑最像报表的一张, header={picked.header_text!r}",
                            )
                        main_tables[section_title] = picked
                        chapter_logger.info(
                            f"通过文本扫描 fallback 提取 {section_title}: {picked.page_start_num+1}-"
                            + str(picked.page_end_num+1)
                        )
                    else:
                        main_tables[section_title] = None
                        chapter_logger.error(f"未找到{section_title}")
            elif len(tables) < 1:
                # Fallback:全文扫描找含 section_title 的页
                fallback_tables = self._extract_main_table_by_text_fallback(section_title)
                # 类型保护:_extract_main_table_by_text_fallback 已过滤非 TableWithHeader
                if fallback_tables:
                    # 多表时优先选 header_text 含 section_title 的表。
                    # 这是必要的:典型场景(start_page 是报表跨页边界,即前一报表
                    # 余尾与本报表头部落在同一 PDF 页),PyMuPDF 会把两段都识别为
                    # 独立表格,fallback 列表里第一项往往仍指向前一报表(BS 残余)。
                    # 与上面 len(tables) > 1 分支的多表选择规则保持一致。
                    # 同时接受 section_title 的同义词(如"普通股股份变动情况")。
                    variants = self._section_title_variants(section_title)
                    picked = self._pick_best_by_header(fallback_tables, variants)
                    if picked is None:
                        # 都没匹配上时按「像不像财务报表」挑一张
                        picked = self._pick_best_statement_table(fallback_tables, section_title)
                        if picked is None:
                            picked = fallback_tables[0]
                        chapter_logger.warning(
                            f"fallback 多表也不匹配 {section_title};"
                            f"降级挑最像报表的一张, header={picked.header_text!r}",
                        )
                    main_tables[section_title] = picked
                    chapter_logger.info(
                        f"通过文本扫描 fallback 提取 {section_title}: {picked.page_start_num+1}-"
                    + str(picked.page_end_num+1)
                    )
                else:
                    main_tables[section_title] = None
                    chapter_logger.error(f"未找到{section_title}")
            else:
                main_tables[section_title] = tables[0]
        return main_tables

    # 章节标题同义词:不同年份年报的章节命名不一致,
    # 例如 2020 早年「普通股股份变动情况」、后期 2021+ 用「股份变动情况」;
    # 这里把它们映射到同一个 fallback 章节上,确保不论 PDF 用语如何都
    # 命中同一个解析路径。通用,适用于任何股票。
    _SECTION_TITLE_SYNONYMS: Dict[str, List[str]] = {
        # 同义词的顺序很重要:从最具体到最宽泛。fallback 按 variants 列表顺序
        # 选择首个能匹配的行,放前面的更具体语义(如"股份变动情况表")优先,
        # 避免被宽泛词(如"股本变动")意外命中其他章节标题。
        "股份变动情况": [
            "普通股股份变动情况表", "股份变动情况表",
            "普通股股份变动情况", "股份变动情况",
        ],
        # 季报的利润表/现金流量表标题多一个「年初到报告期末」——
        # 实测神火股份 000933 的 2026 三季报写「2、合并年初到报告期末利润表」
        # /「3、合并年初到报告期末现金流量表」。早先只认「合并利润表」,
        # 结果这两张表**完全没解析出来**(只存到资产负债表)。
        "合并利润表": ["合并年初到报告期末利润表", "合并利润表"],
        "合并现金流量表": [
            "合并年初到报告期末现金流量表", "合并现金流量表",
        ],
    }

    def _section_title_variants(self, section_title: str) -> List[str]:
        """返回 section_title 及其同义词。优先精确,失败时尝试变体。"""
        return self._SECTION_TITLE_SYNONYMS.get(section_title, [section_title])

    @staticmethod
    def _title_is_section(title: str, variants: List[str]) -> bool:
        """TOC 条目的标题**就是这个章节**吗?(而不只是**提到**它)

        判据:剥掉编号前缀("1、" "(一)" "第X节")后与章节名**相等**,
        或以章节名开头且只剩一个短后缀("（续）" "单位：元")。

        为什么不能只做子串包含:年报正文里有大量「1、对合并资产负债表的影响」
        「2、对合并利润表的影响」这类**会计政策变更说明的小标题** ——
        它们含有章节名,子串匹配会先命中,章节起始页就被定位到说明页。
        实测军信股份 301109 2023 年报:合并资产负债表与合并利润表都被定位到
        第 127 页(会计政策变更那页)→ 合并利润表整张表没解析出来 →
        该年度在多年分析里整年缺失。
        """
        stripped = _strip_section_numbering(title)
        if not stripped:
            return False
        for v in variants:
            if stripped == v:
                return True
            if stripped.startswith(v) and len(stripped) - len(v) <= 8:
                return True
        return False

    @staticmethod
    def _pick_best_by_header(
        tables: List[TableWithHeader], variants: List[str],
    ) -> Optional[TableWithHeader]:
        """在候选表里挑「header_text 含章节名」且**数据行最多**的那张。

        为什么不能取第一张:跨页报表常被 PyMuPDF 拆成「表头页(1 行)」
        +「数据页(几十行)」两张表,两者的 header_text **完全相同**
        (都含表头前那段「合并现金流量表 … 单位：元」)。取第一张只会拿到
        表头 → 解析出空数据 → 整张报表丢失。

        实测 600285 2026Q3:现金流量表被拆成 1 行 + 57 行两张,取第一张
        导致 2026 的经营现金流/自由现金流全空。
        """
        matched = [
            t for t in tables
            if _header_has_section(t.header_text or "", variants)
        ]
        if not matched:
            return None
        return max(matched, key=lambda t: len(t.table_data or []))

    @staticmethod
    def _pick_best_statement_table(
        tables: List[TableWithHeader],
        section_title: str = "",
    ) -> Optional[TableWithHeader]:
        """候选里挑「最像这个报表」的那张(标题匹配不上时的降级选择)。

        判据(依次):
        1. **行标签**与该报表的标志性科目重合度最高的那张 —— 最可靠:
           资产负债表有「资产总计/负债合计」,利润表有「营业收入/净利润」,
           现金流量表有「经营活动产生的现金流量净额」;
        2. 没有可识别特征 → 带货币单位的第一张;
        3. 都没有 → 第一张(跳过只有表头的碎片)。

        为什么必须有第 1 条:章节标题常落在**上一页的底部**,表本体在下一页,
        表头上方抓到的文字里**没有**章节名 → 只能靠行标签认表。
        实测:
          - 大华股份 002236 的 2026 一季报:第 4 页底部是「1、合并资产负债表」,
            同页上半部是「二、股东信息」表(单位:股)→ 按「取首张」会挑错;
          - 华能蒙电 600863 的 2025 年报:母公司利润表(45 行)与
            合并现金流量表(58 行)同在一个范围里 → 按「行数最多」会挑错。
        """
        if not tables:
            return None
        hints = _STATEMENT_ROW_HINTS.get(section_title or "")
        if hints:
            scored = []
            for t in tables:
                labels = [
                    str(r[0] or "").replace("\n", "").replace(" ", "")
                    for r in (t.table_data or [])
                ]
                score = sum(
                    1 for h in hints if any(h in lab for lab in labels)
                )
                scored.append((score, len(t.table_data or []), t))
            best = max(scored, key=lambda x: (x[0], x[1]))
            if best[0] > 0:
                return best[2]
        currency = [
            t for t in tables
            if re.search(r"单位[:：]\s*(?:人民币)?(?:元|万元|千元|亿元)", t.header_text or "")
        ]
        pool = currency or tables
        for t in pool:
            if len(t.table_data or []) > 1:
                return t
        return pool[0]

    def _extract_main_table_by_text_fallback(
        self, section_title: str,
    ) -> List[TableWithHeader]:
        """Fallback:某些 PDF 的 toc 没标"合并资产负债表"等子章节,
        但页面正文第一行就是该标题。用全文文本扫描定位起止页。

        启发式:
        - start_page = 第一个含 section_title(或其同义词,如"普通股股份变动情况"
          是 "股份变动情况" 的早年变体)整行精确匹配的页
        - end_page = 下一个含同等"X母公司/合并/审计意见"等标题的页
          或下一个 L1/L2 大章节
        - 然后 extract_tables_in_section(start, end)
        """
        variants = self._section_title_variants(section_title)
        # 判据:变体必须出现在「行的开头」(允许 "1、 " / "(一) " / "5." 等编号前缀),
        # 而不是句中出现。理由:
        #   - 真标题: "合并资产负债表" / "1、 合并资产负债表" / "(一)股份变动情况表"
        #     → 去掉编号前缀后整行以变体开头 ✅
        #   - 审计正文: "执行新收入准则对2020 年12 月31 日合并资产负债表的影响如下"
        #     → 变体在句中,不是开头 ❌ 排除
        # 这样就不需要限制只看前 N 行(报表章节标题可能出现在页面中部,
        # 因为上一页的审计意见文字会把它挤到第 20+ 行),比固定行数更稳。

        def _is_heading_line(line: str) -> bool:
            stripped = _strip_section_numbering(line)
            return any(stripped.startswith(v) for v in variants)

        # 起始页:第一个带章节标题行的页。
        #
        # ⚠️ 要排除**会计政策变更的追溯调整表**:它的表名跟真报表一模一样
        # (「合并利润表」「合并现金流量表」),但列是 项目/影响数/追溯前/追溯后,
        # 而且出现在正文前部 —— 先命中它就永远够不到真正的报表。
        # 实测华能蒙电 600863 的 2022 年报:第 73 页就是准则解释15号的调整表,
        # 真正的合并利润表在 160 页之后。
        #
        # 至于「标题行在上一页底部、表本体在下一页」的情况(实测羚锐制药
        # 600285 的 2021 年报:第 72 页底部是「合并资产负债表」,表在第 73 页),
        # 由**表级**的行标签打分来兜住(见 _pick_best_statement_table)。
        start_page = None
        for page_idx in range(len(self.doc)):
            text = self.engine.get_page_text(page_idx)
            lines = [l.strip() for l in text.split('\n') if l.strip()]
            if not any(_is_heading_line(l) for l in lines):
                continue
            flat = re.sub(r"\s+", "", text)
            if "追溯前" in flat or "影响数" in flat:
                continue   # 会计政策变更的追溯调整表,不是真报表
            start_page = page_idx
            break
        if start_page is None:
            return []

        # 找下一个同类大章节作为结束(母公司/合并/审计意见/财务报表)
        end_page = len(self.doc) - 1
        # 同类报表标记(同主题不同版本)优先
        sibling_markers = ["母公司", "合并", "审计意见", "审计报告",
                            "财务报表的编制基础", "重要会计政策"]
        # 也包含任何"二、财务报表" / "三、重要事项"等大纲章节
        toc_end_markers = ["十、财务报告", "十、财务报表"]
        for page_idx in range(start_page + 1, len(self.doc)):
            text = self.engine.get_page_text(page_idx)
            lines = [l.strip() for l in text.split('\n') if l.strip()][:8]
            for marker in sibling_markers + toc_end_markers:
                if any(marker in line for line in lines) and marker != section_title.replace("合并", "").replace("母公司", ""):
                    end_page = page_idx - 1
                    break
            if end_page != len(self.doc) - 1:
                break
        # 兜底:最多取 5 页
        end_page = min(end_page, start_page + 8)
        result = self.extract_tables_in_section(start_page, end_page)
        # 类型保护:防御性过滤非 TableWithHeader 元素(罕见但 600285 2020 触发过)
        from src.db.table_models import TableWithHeader as _TWH
        return [t for t in result if isinstance(t, _TWH)]

    def _extract_core_title(self, title: str) -> str:
        """
        从章节标题中提取核心标题部分（去掉"第X节"等前缀）
        
        例如：
        - "第九节 债券相关情况" -> "债券相关情况"
        - "第一节 释义" -> "释义"
        - "第三节 管理层讨论与分析" -> "管理层讨论与分析"
        
        :param title: 原始章节标题
        :return: 核心标题部分
        """
        import re
        # 匹配"第X节"或"第X章"等前缀，并提取后面的内容
        patterns = [
            r'^第[一二三四五六七八九十百千\d]+节\s*[、.\s]*\s*(.+)$',  # 第九节 债券相关情况
            r'^第[一二三四五六七八九十百千\d]+章\s*[、.\s]*\s*(.+)$',  # 第一章 xxx
            r'^\d+[、.\s]+(.+)$',  # 1. 释义 或 1、释义
        ]
        
        for pattern in patterns:
            match = re.match(pattern, title.strip())
            if match:
                return match.group(1).strip()
        
        # 如果没有匹配到前缀，返回原标题
        return title.strip()

    def _find_title_y_position(self, page_num: int, title: str) -> Optional[float]:
        """
        在指定页面中查找标题文本的 y 坐标位置
        
        支持以下匹配策略（按优先级排序）：
        1. 完整标题匹配（如 "第九节 债券相关情况"）
        2. 核心标题匹配（如 "债券相关情况"）
        3. 部分匹配（标题包含在页面文本中）
        
        :param page_num: 页码（从0开始）
        :param title: 标题文本
        :return: 标题的 y_top 坐标，如果未找到则返回 None
        """
        if page_num < 0 or page_num >= len(self.doc):
            return None
        
        page = self.doc[page_num]
        blocks = page.get_text("dict")["blocks"]
        
        # 准备标题变体
        clean_title = title.strip()
        core_title = self._extract_core_title(clean_title)
        
        # 收集所有候选匹配
        candidates = []
        
        for block in blocks:
            if block["type"] == 0:  # text block
                for line in block["lines"]:
                    for span in line["spans"]:
                        text = span["text"].strip()
                        if not text:
                            continue
                        
                        y_pos = span["bbox"][1]
                        match_score = 0
                        
                        # 优先级1：完整标题完全匹配或页面文本以完整标题开头
                        if text == clean_title or text.startswith(clean_title):
                            match_score = 100
                        # 优先级2：核心标题完全匹配或页面文本以核心标题开头
                        elif text == core_title or text.startswith(core_title):
                            match_score = 80
                        # 优先级3：完整标题包含在页面文本中
                        elif clean_title in text:
                            match_score = 60
                        # 优先级4：核心标题包含在页面文本中
                        elif core_title in text and core_title != clean_title:
                            match_score = 40
                        # 优先级5：页面文本包含在标题中（较少见）
                        elif text in clean_title and len(text) >= 3:
                            match_score = 20
                        
                        if match_score > 0:
                            candidates.append((match_score, y_pos, text))
        
        if not candidates:
            return None
        
        # 按匹配分数降序排序，返回最高分的y坐标
        candidates.sort(key=lambda x: x[0], reverse=True)
        best_match = candidates[0]
        
        chapter_logger.debug(f"标题匹配: '{clean_title}' -> 找到 '{best_match[2]}' (分数: {best_match[0]}) at y={best_match[1]}")
        
        return best_match[1]

    @staticmethod
    def _extract_single_chapter(args: Tuple) -> Optional[Dict]:
        """
        静态方法：提取单个章节的内容（用于进程池并行处理）
        
        :param args: 包含以下元素的元组：
            - pdf_path: PDF 文件路径
            - toc_idx: TOC 索引
            - entry: TOC 条目 (level, title, page_num)
            - toc_list: 完整 TOC 列表
            - total_pages: 文档总页数
        :return: 章节字典或 None
        """
        pdf_path, toc_idx, entry, toc_list, total_pages = args
        level, title, start_page = entry[0], entry[1], entry[2] - 1
        
        # 在每个进程中独立打开文档（PyMuPDF 不是线程安全的）
        # 通过共享引擎打开：进程内页级缓存生效，跨页不会重复解析
        try:
            engine = PdfPageEngine(pdf_path)
        except Exception as e:
            chapter_logger.error(f"无法打开 PDF 文件 {pdf_path}: {e}")
            return None
        doc = engine.doc

        try:
            # 确定结束页：下一个同级或更高层级的起始页，或文档末尾
            end_page = total_pages - 1
            for next_idx, next_entry in enumerate(toc_list[toc_idx + 1:], start=toc_idx + 1):
                if next_entry[0] <= level:  # 同级或更高级别
                    end_page = next_entry[2] - 2  # 前一页
                    break

            chapter_logger.info(f"[并行] 提取章节: [{level}] {title}, 页码范围: {start_page}-{end_page}")

            # 创建临时 extractor 实例用于调用辅助方法
            extractor = PDFChapterExtractor.__new__(PDFChapterExtractor)
            extractor.engine = engine
            extractor.doc = doc
            extractor.toc = toc_list
            extractor.page_heights = engine.page_heights
            
            # 提取章节内容
            content_parts = []
            content_parts.append(f"# {'#' * level} {title}\n")
            
            # 获取起始页章节标题的 y 坐标
            start_y = extractor._find_title_y_position(start_page, title)
            
            # 获取下一章节信息
            next_chapter_page = None
            next_chapter_y = None
            for next_idx, next_entry in enumerate(toc_list[toc_idx + 1:], start=toc_idx + 1):
                if next_entry[0] <= level:
                    next_chapter_page = next_entry[2] - 1
                    next_chapter_y = extractor._find_title_y_position(next_chapter_page, next_entry[1])
                    break
            
            # 提取每页的文本和表格
            all_elements = []
            for page_num in range(start_page, min(end_page + 1, total_pages)):
                text_blocks, tables = extractor.extract_page_elements(page_num)
                
                # 确定当前页的有效 y 范围
                page_min_y = None
                page_max_y = None
                
                if page_num == start_page and start_y is not None:
                    page_min_y = start_y
                
                if page_num == end_page:
                    if next_chapter_page is not None and next_chapter_page == end_page and next_chapter_y is not None:
                        page_max_y = next_chapter_y
                
                # 添加文本块
                for block in text_blocks:
                    block_y = block["y_top"]
                    if page_min_y is not None and block_y < page_min_y:
                        continue
                    if page_max_y is not None and block_y >= page_max_y:
                        continue
                    all_elements.append((block["y_top"], block["bbox"][0], "text", block["text"], page_num))
                
                # 添加表格
                for tab in tables:
                    tab_y = tab["y_top"]
                    if page_min_y is not None and tab_y < page_min_y:
                        continue
                    if page_max_y is not None and tab_y >= page_max_y:
                        continue
                    table_data = tab.get("table_data", [])
                    table_md = extractor._table_to_markdown(table_data)
                    all_elements.append((tab["y_top"], tab["bbox"][0], "table", table_md, page_num))
            
            # 排序并组装内容
            def element_sort_key(elem):
                y_top = elem[0]
                x_left = elem[1]
                page_num = elem[4]
                y_group = round(y_top / 5)
                return (page_num, y_group, x_left)
            
            all_elements.sort(key=element_sort_key)
            
            current_page = None
            for y_top, x_left, elem_type, content, page_num in all_elements:
                if current_page != page_num:
                    current_page = page_num
                content_parts.append(content)
            
            full_content = "\n\n".join(content_parts)
            
            chapter = {
                "level": level,
                "title": title,
                "content": full_content,
                "page_range": (start_page, end_page)
            }
            
            return chapter
            
        except Exception as e:
            chapter_logger.error(f"提取章节 '{title}' 时出错: {e}")
            return None
        finally:
            engine.close()

    def extract_all_chapters(
        self,
        save_md: bool = False,
        output_dir: str = "data/output",
        min_level: int = 1,
        max_level: int = 1,
        max_workers: Optional[int] = None,
        use_parallel: bool = True
    ) -> List[Dict]:
        """
        按 TOC 的层级结构提取所有章节内容（文本+表格），保存为 chunk 文档。
        按指定层级范围提取章节。
        支持并行处理以加快解析速度。

        :param save_md: 是否将每个章节保存为 .md 文件
        :param output_dir: .md 文件的输出目录（仅在 save_md=True 时有效）
        :param min_level: 提取的最小层级（默认为1，即只提取一级章节）
        :param max_level: 提取的最大层级（默认为1，即只提取一级章节）
        :param max_workers: 并行工作进程数，默认为 CPU 核心数
        :param use_parallel: 是否使用并行处理，默认为 True
        :return: 章节内容列表，每个元素为 {"level": int, "title": str, "content": str, "page_range": Tuple[int, int]}
        """
        from pathlib import Path
        
        chapters = []
        total_pages = len(self.doc)
        pdf_path = self.doc.name
        
        # 筛选所需层级
        filtered_toc = [
            (idx, entry) for idx, entry in enumerate(self.toc)
            if min_level <= entry[0] <= max_level
        ]

        if not filtered_toc:
            chapter_logger.warning("TOC 中未找到指定层级")
            return chapters
        
        # 创建输出目录
        if save_md:
            Path(output_dir).mkdir(parents=True, exist_ok=True)
        
        if use_parallel and len(filtered_toc) > 1:
            # 使用并行处理
            chapter_logger.info(f"使用并行模式处理 {len(filtered_toc)} 个章节，工作进程数: {max_workers or 'CPU核心数'}")
            
            # 准备任务参数
            task_args = [
                (pdf_path, toc_idx, entry, self.toc, total_pages)
                for toc_idx, entry in filtered_toc
            ]
            
            # 使用进程池并行处理
            with ProcessPoolExecutor(max_workers=max_workers) as executor:
                futures = {executor.submit(self._extract_single_chapter, args): args for args in task_args}
                
                for future in as_completed(futures):
                    try:
                        chapter = future.result()
                        if chapter:
                            chapters.append(chapter)
                    except Exception as e:
                        entry = futures[future][2]
                        chapter_logger.error(f"处理章节 '{entry[1]}' 时出错: {e}")
            
            # 按 TOC 顺序排序结果
            chapters.sort(key=lambda x: next(
                (i for i, (idx, entry) in enumerate(filtered_toc) if entry[1] == x["title"]),
                float('inf')
            ))
            
        else:
            # 使用串行处理
            chapter_logger.info(f"使用串行模式处理 {len(filtered_toc)} 个章节")
            
            for toc_idx, entry in filtered_toc:
                args = (pdf_path, toc_idx, entry, self.toc, total_pages)
                chapter = self._extract_single_chapter(args)
                if chapter:
                    chapters.append(chapter)
        
        # 保存为 md 文件
        if save_md:
            for chapter in chapters:
                safe_title = re.sub(r'[\\/*?:"<>|]', '_', chapter["title"])
                md_path = os.path.join(output_dir, f"{safe_title}.md")
                
                with open(md_path, "w", encoding="utf-8") as f:
                    f.write(chapter["content"])
                
                chapter_logger.info(f"已保存章节到: {md_path}")
        
        chapter_logger.info(f"共提取 {len(chapters)} 个章节")
        return chapters
    
    def _table_to_markdown(self, table_data: List[List[str]]) -> str:
        """
        将表格数据转换为 Markdown 格式
        
        :param table_data: 二维列表，表格数据
        :return: Markdown 格式的表格字符串
        """
        if not table_data:
            return ""
        
        # 清理单元格内容中的换行符
        cleaned_data = []
        for row in table_data:
            cleaned_row = [str(cell).replace('\n', ' ').strip() if cell else "" for cell in row]
            cleaned_data.append(cleaned_row)
        
        # 计算每列最大宽度
        if not cleaned_data:
            return ""
        
        col_count = max(len(row) for row in cleaned_data)
        
        # 构建Markdown表格
        lines = []
        
        # 表头
        if cleaned_data:
            header = cleaned_data[0]
            # 补齐列数
            while len(header) < col_count:
                header.append("")
            lines.append("| " + " | ".join(header) + " |")
            lines.append("| " + " | ".join(["---"] * col_count) + " |")
            
            # 数据行
            for row in cleaned_data[1:]:
                while len(row) < col_count:
                    row.append("")
                lines.append("| " + " | ".join(row) + " |")
        
        return "\n".join(lines)

    def close(self):
        self.engine.close()

if __name__ == "__main__":
    import argparse

    cli = argparse.ArgumentParser()
    cli.add_argument("pdf_path")
    parser = PDFChapterExtractor(cli.parse_args().pdf_path)
    try:
        parser.extract_main_tables()
    finally:
        parser.close()
