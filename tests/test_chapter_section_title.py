"""章节标题匹配:必须是「这个章节」,而不是「提到这个章节」。

## 背景(实测 bug)

``PDFChapterExtractor.find_section_range`` 原来对 TOC 条目做**子串包含**匹配:

    if any(v in title for v in variants): ...

而年报正文里有大量**会计政策变更说明的小标题**,它们含有章节名:

    「1、对合并资产负债表的影响」
    「2、对合并利润表的影响」

子串匹配会先命中它们 → 章节起始页被定位到说明页 → 那张报表整张没解析出来。

实测军信股份 301109 2023 年报(307 页):

    合并资产负债表 → 定位到第 127 页(会计政策变更页)  ✗ 应为第 154 页
    合并利润表    → 定位到第 127 页(同一页)            ✗ 应为第 158 页
    合并现金流量表 → 定位到第 162 页                    ✓

后果:合并利润表整张表缺失 → 该年度在多年分析里**整年消失**
(报告的「分析窗口」从 5 年变成 4 年,且当年营收/净利全是 N/A)。
"""
import pytest

from src.tools.chapter_extractor import PDFChapterExtractor, _strip_section_numbering


@pytest.mark.parametrize(
    "title,variants,expected",
    [
        # 真章节标题(带编号前缀)—— 必须认
        ("1、合并资产负债表", ["合并资产负债表"], True),
        ("3、合并利润表", ["合并利润表"], True),
        ("5、合并现金流量表", ["合并现金流量表"], True),
        ("（一）股份变动情况", ["股份变动情况"], True),
        ("合并利润表", ["合并利润表"], True),
        # 季报写法(同义词)—— 必须认(调用方传的是**同义词列表**)
        ("2、合并年初到报告期末利润表",
         ["合并年初到报告期末利润表", "合并利润表"], True),
        # 标题后跟单位等短后缀 —— 认
        ("4、母公司利润表 单位：元", ["母公司利润表"], True),
        # ⚠️ 只是**提到**章节名的说明性小标题 —— 不能认
        ("1、对合并资产负债表的影响", ["合并资产负债表"], False),
        ("2、对合并利润表的影响", ["合并利润表"], False),
        ("3、对资产负债表的影响", ["合并资产负债表"], False),
    ],
)
def test_title_is_section_distinguishes_heading_from_mention(title, variants, expected):
    """真标题认,顺带提一句的不认。"""
    assert PDFChapterExtractor._title_is_section(title, variants) is expected


def test_strip_section_numbering():
    """编号前缀剥离:真标题留下干净的章节名。"""
    assert _strip_section_numbering("1、合并资产负债表") == "合并资产负债表"
    assert _strip_section_numbering("（一）股份变动情况") == "股份变动情况"
    assert _strip_section_numbering("第十节 财务报告") == "财务报告"
    assert _strip_section_numbering("1、对合并资产负债表的影响") == "对合并资产负债表的影响"
