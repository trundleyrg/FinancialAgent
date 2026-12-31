"""报表名称、单位、期间和行字段映射。"""
import re
from typing import Any, Dict, List, Type

from peewee import Model

from src.db.models import (
    ConsolidatedBalanceSheet,
    ConsolidatedCashFlowStatement,
    ConsolidatedIncomeStatement,
    ParentCompanyBalanceSheet,
    ParentCompanyCashFlowStatement,
    ParentCompanyIncomeStatement,
    QuarterlyFinancialMetrics,
    ShareStructure,
)
from src.utils.logger import db_logger

# Pre-compiled regexes used by _normalize_row when parsing Chinese parent-company
# financial statement rows. The first strips punctuation/whitespace; the second
# strips an optional numeric or Chinese ordinal prefix such as "（一）" / "(二十）".
_ROW_PUNCT_RE = re.compile(r"[：:（）()\s\n\-—–－]")
_ROW_PREFIX_RE = re.compile(r"^[（(]?(?:\d+|[一二三四五六七八九十]+)[）)]?[\s、:：]?")


# 匹配用归一化:去掉空白、编号前缀、标点与全角/半角差异。
# 用于 help_text 匹配的兜底 —— help_text 是给人看的科目说明,却要当精确
# 匹配串用,任何格式差异(全角减号 vs 半角、中文引号 vs 直引号)都会失配。
_MATCH_STRIP_CHARS = re.compile(r"[\s　（）()、,.\"'“”‘’\[\]【】\-—–－:：;；!！?？]")
_MATCH_PREFIX_RE = re.compile(
    r"^[（(]?(?:\d+|[一二三四五六七八九十]+)[）)]?[\s、.．]?"
)


def _normalize_match_text(text: str) -> str:
    """把科目文字归一化成"只比汉字与数字"的形态,用于宽松匹配。

    处理:
      - 去掉所有空白(含全角空格)
      - 去掉行首编号前缀(「1.」「一、」「（一）」)
      - 去掉标点(引号/括号/破折号/冒号等,全角半角一律)
    """
    if not text:
        return ""
    s = str(text).replace("　", "")
    s = _MATCH_PREFIX_RE.sub("", s)
    s = _MATCH_STRIP_CHARS.sub("", s)
    return s


# 同义措辞登记表:科目名在不同年份的年报里措辞不同、但语义相同。
# 归一化解决不了这类(「所有者」vs「股东」是实词差异),需显式登记。
# key = model 字段名;value = 该科目在 PDF 里可能出现的其它措辞。
_FIELD_SYNONYMS: Dict[str, List[str]] = {
    "net_profit_attributable_to_parent": [
        # 2016-2019 年报用「归属于母公司所有者的净利润」,2020+ 用「股东的」
        "归属于母公司所有者的净利润",
        "归属于母公司所有者的净利润额",
    ],
}
# ============ 表格名称到模型类的映射 ============
TABLE_NAME_TO_MODEL = {
    # 合并资产负债表
    '合并资产负债表': ConsolidatedBalanceSheet,
    'consolidated_balance_sheet': ConsolidatedBalanceSheet,
    # 母公司资产负债表
    '母公司资产负债表': ParentCompanyBalanceSheet,
    'parent_company_balance_sheet': ParentCompanyBalanceSheet,
    # 合并利润表
    '合并利润表': ConsolidatedIncomeStatement,
    'consolidated_income_statement': ConsolidatedIncomeStatement,
    # 母公司利润表
    '母公司利润表': ParentCompanyIncomeStatement,
    'parent_company_income_statement': ParentCompanyIncomeStatement,
    # 合并现金流量表
    '合并现金流量表': ConsolidatedCashFlowStatement,
    'consolidated_cash_flow_statement': ConsolidatedCashFlowStatement,
    # 母公司现金流量表
    '母公司现金流量表': ParentCompanyCashFlowStatement,
    'parent_company_cash_flow_statement': ParentCompanyCashFlowStatement,
    # 股份变动情况表
    '股份变动情况表': ShareStructure,
    # 别名:有些 PDF 抽取器返回的章节标题不带"表"字(仅 "股份变动情况"),
    # 同样映射到 ShareStructure,以保证通用性。
    '股份变动情况': ShareStructure,
    'share_structure': ShareStructure,
    # 季度主要财务指标
    '季度主要财务指标': QuarterlyFinancialMetrics,
    'quarterly_financial_metrics': QuarterlyFinancialMetrics,
}

# 报表类型到表名的映射
TABLE_TYPE_NAMES = {
    'consolidated_balance_sheet': '合并资产负债表',
    'parent_company_balance_sheet': '母公司资产负债表',
    'consolidated_income_statement': '合并利润表',
    'parent_company_income_statement': '母公司利润表',
    'consolidated_cash_flow_statement': '合并现金流量表',
    'parent_company_cash_flow_statement': '母公司现金流量表',
    'share_structure': '股份变动情况表',
    'quarterly_financial_metrics': '季度主要财务指标',
}


def parse_chinese_unit_to_factor(unit_str: str) -> float:
    """
    将报表中提取的单位字符串转换为到「人民币元」的换算系数。

    支持的单位：
    - 元      → 1
    - 千元    → 1,000
    - 千元/千元 → 1,000
    - 万元    → 10,000
    - 百万元  → 1,000,000
    - 亿元    → 100,000,000

    项目：当前只考虑人民币元计价的国内企业报表，不做汇率换算。
    """
    if not unit_str:
        return 1.0

    u = str(unit_str).strip().replace(' ', '').replace('人民币', '')

    # 按长度从长到短匹配，避免 "千元" 误命中 "千万元"、"万元" 误命中 "百万元"
    if '亿元' in u or u == '亿':
        return 100_000_000.0
    if '千万元' in u or u == '千万':
        return 10_000_000.0
    if '百万元' in u or u == '百万':
        return 1_000_000.0
    if '万元' in u or u == '万':
        return 10_000.0
    if '千元' in u or u == '千':
        return 1_000.0
    # 元（兜底）
    return 1.0


PARENT_INVALID_FIELDS = {
    ParentCompanyBalanceSheet: ("goodwill", "minority_interest"),
    ParentCompanyIncomeStatement: (
        "net_profit_attributable_to_parent",
        "minority_interest_net_profit",
        "comprehensive_income_attributable_to_minority",
        "oci_attributable_to_minority",
    ),
    ParentCompanyCashFlowStatement: (
        "capital_contribution_from_minority",
        "dividend_to_minority",
    ),
}


def _is_per_share_field(model_class: Type[Model], field_name: str) -> bool:
    """判断字段是否为「每股」类指标（元/股），不需要按金额单位换算。"""
    if not field_name:
        return False
    field = model_class._meta.fields.get(field_name)
    if not field:
        return False
    help_text = getattr(field, 'help_text', '') or ''
    return '每股' in help_text


PARENT_ROW_CANONICAL_TO_FIELD = {
    "ParentCompanyBalanceSheet": {
        "货币资金": "monetary_funds",
        "应收票据": "notes_receivable",
        "应收账款": "accounts_receivable",
        "预付款项": "prepayments",
        "其他应收款": "other_receivables",
        "存货": "inventory",
        "长期股权投资": "long_term_equity_investments",
        "投资性房地产": "investment_real_estate",
        "固定资产": "fixed_assets",
        "在建工程": "construction_in_progress",
        "无形资产": "intangible_assets",
        "长期待摊费用": "long_term_prepaid_expenses",
        "递延所得税资产": "deferred_tax_assets",
        "短期借款": "short_term_borrowings",
        "应付票据": "notes_payable",
        "应付账款": "accounts_payable",
        "预收款项": "advance_from_customers",
        "合同负债": "contract_liabilities",
        "应付职工薪酬": "employee_benefits_payable",
        "本期发生额应付职工薪酬": "employee_benefits_payable_current_period",
        "长期应付职工薪酬": "long_term_employee_benefits_payable",
        "应交税费": "taxes_payable",
        "其他应付款": "other_payables",
        "长期借款": "long_term_borrowings",
        "预计负债": "estimated_liabilities",
        "递延收益": "deferred_income",
        "递延所得税负债": "deferred_tax_liabilities",
        "实收资本（或股本）": "paid_in_capital",
        "资本公积": "capital_reserve",
        "其他综合收益": "other_comprehensive_income",
        "盈余公积": "surplus_reserve",
        "未分配利润": "retained_earnings",
        "所有者权益（或股东权益）合计": "total_owners_equity",
        "负债和所有者权益总计": "total_liabilities_and_owners_equity",
        "资产总计": "total_assets",
        "流动资产合计": "total_current_assets",
        "非流动资产合计": "total_non_current_assets",
        "流动负债合计": "total_current_liabilities",
        "非流动负债合计": "total_non_current_liabilities",
        "负债合计": "total_liabilities",
    },
    "ParentCompanyIncomeStatement": {
        "一、营业收入": "operating_revenue",
        "减营业成本": "operating_costs",
        "税金及附加": "taxes_and_surcharges",
        "销售费用": "selling_expenses",
        "管理费用": "administrative_expenses",
        "研发费用": "research_and_development_expenses",
        "财务费用": "financial_expenses",
        "其他收益": "other_income",
        "投资收益": "investment_income",
        "净敞口套期收益": "net_hedge_gain",
        "公允价值变动收益": "fair_value_change_income",
        "信用减值损失": "credit_impairment_loss",
        "资产减值损失": "asset_impairment_loss",
        "资产处置收益": "asset_disposal_income",
        "营业利润": "operating_profit",
        "加营业外收入": "non_operating_income",
        "减营业外支出": "non_operating_expenses",
        "利润总额": "total_profit",
        "减所得税费用": "income_tax_expense",
        "净利润": "net_profit",
        "综合收益总额": "total_comprehensive_income",
        "基本每股收益": "basic_eps",
        "稀释每股收益": "diluted_eps",
    },
    "ParentCompanyCashFlowStatement": {
        "销售商品、提供劳务收到的现金": "cash_from_sales",
        "收到的税费返还": "tax_refund",
        "收到其他与经营活动有关的现金": "other_cash_from_operations",
        "经营活动现金流入小计": "operating_cash_inflows",
        "购买商品、接受劳务支付的现金": "cash_for_goods",
        "支付给职工以及为职工支付的现金": "cash_to_employees",
        "支付的各项税费": "taxes_paid",
        "支付其他与经营活动有关的现金": "other_cash_for_operations",
        "经营活动现金流出小计": "operating_cash_outflows",
        "经营活动产生的现金流量净额": "net_cash_from_operations",
        "收回投资收到的现金": "cash_from_investment_disposal",
        "取得投资收益收到的现金": "investment_income_received",
        "处置固定资产、无形资产和其他长期资产收回的现金净额": "cash_from_fixed_asset_disposal",
        "处置子公司及其他营业单位收到的现金净额": "cash_from_subsidiary_disposal",
        "收到其他与投资活动有关的现金": "other_cash_from_investing",
        "投资活动现金流入小计": "investing_cash_inflows",
        "购建固定资产、无形资产和其他长期资产支付的现金": "cash_for_fixed_assets",
        "投资支付的现金": "cash_for_investments",
        "取得子公司及其他营业单位支付的现金净额": "cash_for_subsidiary_acquisition",
        "支付其他与投资活动有关的现金": "other_cash_for_investing",
        "投资活动现金流出小计": "investing_cash_outflows",
        "投资活动产生的现金流量净额": "net_cash_from_investing",
        "吸收投资收到的现金": "cash_from_capital_contribution",
        "取得借款收到的现金": "cash_from_borrowing",
        "收到其他与筹资活动有关的现金": "other_cash_from_financing",
        "筹资活动现金流入小计": "financing_cash_inflows",
        "偿还债务支付的现金": "cash_for_debt_repayment",
        "分配股利、利润或偿付利息支付的现金": "cash_for_dividend_and_interest",
        "支付其他与筹资活动有关的现金": "other_cash_for_financing",
        "筹资活动现金流出小计": "financing_cash_outflows",
        "筹资活动产生的现金流量净额": "net_cash_from_financing",
        "汇率变动对现金及现金等价物的影响": "exchange_rate_effect",
        "现金及现金等价物净增加额": "net_increase_in_cash",
        "加期初现金及现金等价物余额": "beginning_cash",
        "期末现金及现金等价物余额": "ending_cash",
    },
}


def _parse_table_data_to_model_data(
    table_data: List[List[str]],
    model_class: Type[Model],
    unit_str: str = "",
) -> Dict[str, Any]:
    """
    将表格数据解析为模型数据字典
    表格数据格式：第一行通常是表头，后续行是数据
    支持两种常见的财务报表格式：
    1. 两列格式：项目名 | 金额
    2. 多列格式：项目名 | 本期金额 | 上期金额

    单位处理（关键）：
    - 根据 unit_str（来自 PDF 报表抬头「单位：xxx」）计算换算系数
    - 所有金额字段统一转换为「人民币元」后存储
    - 每股收益等「每股」类字段（help_text 含"每股"）不参与金额换算
    - 项目：仅考虑人民币元计价的国内企业报表
    """
    if not table_data or len(table_data) < 2:
        return {}

    unit_factor = parse_chinese_unit_to_factor(unit_str)

    model_data = {}
    fields = model_class._meta.fields

    def _normalize_row(label: str) -> str:
        if not label:
            return ""
        cleaned = _ROW_PUNCT_RE.sub("", str(label))
        # 去除前缀数字或"（一）...（二十）"形式的顺序编号
        cleaned = _ROW_PREFIX_RE.sub("", cleaned)
        return cleaned

    parent_canonicals = PARENT_ROW_CANONICAL_TO_FIELD.get(model_class.__name__, {})
    invalid_for_parent = PARENT_INVALID_FIELDS.get(model_class, ())

    # 获取模型的字段名和帮助文本映射
    field_help_text_map = {}
    for field_name, field in fields.items():
        if hasattr(field, 'help_text') and field.help_text:
            field_help_text_map[field.help_text] = field_name
        else:
            field_help_text_map[field_name] = field_name

    # 遍历表格数据，尝试匹配字段
    for row in table_data:
        if len(row) < 2:
            continue

        # 第一列通常是项目名称
        item_name = str(row[0]).strip() if row[0] else ""
        # 第二列通常是数值
        value_str = str(row[1]).strip() if len(row) > 1 and row[1] else ""

        if not item_name:
            continue

        # 尝试找到对应的字段名
        field_name = None
        # 移除 item_name 中的换行符以便匹配
        item_name_normalized = item_name.replace('\n', '')

        normalized = _normalize_row(item_name)

        # Stage 1: canonical-row fallback for parent tables (exact, then suffix).
        canonical_field = parent_canonicals.get(normalized)
        if not canonical_field:
            suffix_matches = [
                field for token, field in parent_canonicals.items()
                if token and normalized.endswith(token)
            ]
            if len(suffix_matches) == 1:
                canonical_field = suffix_matches[0]

        # Stage 2: help_text substring match.
        # 长 help_text 优先匹配(更具体的科目,如「流动负债合计」先于「负债合计」)。
        # 严格 long→short(help_text in item_name_normalized) — 防止短字符串
        # 「负债合计」被反向子串误吞到「流动负债合计」。
        # 反向补充(item_name_normalized in help_text)仅在「不是后缀」时启用,
        # 兼容「总资产」↔「资产总计」这种短串换序(但排除「负债合计」in「流动负债合计」
        # 这种后缀误吞)。
        if not canonical_field:
            for help_text, fn in sorted(
                field_help_text_map.items(),
                key=lambda kv: len(kv[0]),
                reverse=True,
            ):
                if fn in invalid_for_parent:
                    continue
                if not help_text:
                    continue
                if help_text in item_name_normalized:
                    field_name = fn
                    break
                # 反向补充:短 item 名是长 help_text 的**非后缀**子串时(如「总资产」在「资产总计」中)
                if (
                    item_name_normalized
                    and item_name_normalized in help_text
                    and not help_text.endswith(item_name_normalized)
                ):
                    field_name = fn
                    break

        # Stage 2b: 归一化 + 同义措辞兜底。
        #
        # help_text 写的是给人看的科目说明,但被当精确匹配串用,任何格式
        # 差异都会导致失配。实测两类:
        #   1) 标点/编号差异 —— help_text "五、净利润（净亏损以"-"号填列）"
        #      vs PDF "五、净利润（净亏损以"－"号填列）"(全角减号+中文引号)
        #      → 归一化后一致
        #   2) 同义措辞 —— help_text "归属于母公司股东的净利润"
        #      vs PDF 2016-2019 版式 "归属于母公司所有者的净利润"
        #      → 归一化解决不了,需 _FIELD_SYNONYMS 显式登记
        if not canonical_field and not field_name:
            norm_item = _normalize_match_text(item_name)
            if norm_item:
                # 2b-1: 同义措辞(显式登记,最精确)
                for fn, syns in _FIELD_SYNONYMS.items():
                    if fn in invalid_for_parent:
                        continue
                    for syn in syns:
                        if _normalize_match_text(syn) in norm_item:
                            field_name = fn
                            break
                    if field_name:
                        break
                # 2b-2: 归一化后按 help_text 包含匹配
                if not field_name:
                    for help_text, fn in sorted(
                        field_help_text_map.items(),
                        key=lambda kv: len(kv[0]),
                        reverse=True,
                    ):
                        if fn in invalid_for_parent or not help_text:
                            continue
                        norm_help = _normalize_match_text(help_text)
                        if norm_help and norm_help in norm_item:
                            field_name = fn
                            break

        # Stage 3: field-name substring match (current behavior).
        if not canonical_field and not field_name:
            normalized_item = item_name.replace(" ", "").replace("_", "").replace("\n", "").lower()
            for fn in fields.keys():
                if fn in invalid_for_parent:
                    continue
                normalized_field = fn.replace("_", "").lower()
                if normalized_field in normalized_item or normalized_item in normalized_field:
                    field_name = fn
                    break

        # Resolve final field name.
        final_field = canonical_field or field_name

        if not final_field:
            db_logger.debug(
                "解析跳过未识别项目行: %s", item_name
            )

        # 解析数值
        if final_field and value_str:
            try:
                # 处理常见的数值格式
                # 移除逗号、空格和单位字符
                value_str_clean = (
                    value_str.replace(',', '')
                    .replace(' ', '')
                    .replace('元', '')
                    .replace('万元', '')
                    .replace('亿元', '')
                    .replace('百万元', '')
                    .replace('千元', '')
                )
                # 处理括号表示的负数 (123) -> -123，避免 (-123) 变成 --123
                if '(' in value_str_clean and ')' in value_str_clean:
                    inner = value_str_clean.replace('(', '').replace(')', '')
                    value_str_clean = inner if inner.startswith('-') else '-' + inner

                # 处理百分比（百分比不参与金额单位换算）
                is_percent = '%' in value_str_clean
                if is_percent:
                    value_str_clean = value_str_clean.replace('%', '')
                    value = float(value_str_clean)
                elif value_str_clean in ('-', '－', ''):
                    value = 0
                else:
                    value = float(value_str_clean)

                # 单位换算：金额字段按 unit_factor 放大到「人民币元」
                # 「每股」类字段（基本/稀释每股收益）与百分比保持原值
                if not is_percent and not _is_per_share_field(model_class, final_field):
                    value = value * unit_factor

                model_data[final_field] = value
            except (ValueError, TypeError):
                # 如果无法解析为数字，跳过
                continue

    return model_data


def _normalize_table_name(table_name: str) -> str:
    """标准化表格名称，映射到模型类"""
    # 直接匹配
    if table_name in TABLE_NAME_TO_MODEL:
        return table_name

    # 尝试小写匹配
    table_name_lower = table_name.lower().replace(' ', '_')
    for key in TABLE_NAME_TO_MODEL.keys():
        if key.lower() == table_name_lower or key.lower().replace('_', '') == table_name_lower.replace('_', ''):
            return key

    return table_name


def filter_table_by_period(
    table_obj: Any,
    report_period: str,
    report_year: int
) -> Any:
    """
    根据报告期间和年份过滤表格数据，仅保留相关列

    财务报表表格通常有以下列结构：
    - 资产负债表：项目 | 期末余额 | 年初余额
    - 利润表/现金流量表：项目 | 本期金额 | 上期金额 或 本年累计 | 上年同期

    根据报告期间保留对应的列：
    - FY (年报): 保留"期末余额"/"本期金额"/"本年累计"等当前期数据
    - Q1/H1/Q3 (季报/半年报/三季报): 保留对应的期间数据列

    :param table_obj: TableWithHeader 对象，包含表格数据
    :param report_period: 报告期间 (Q1, H1, Q3, FY)
    :param report_year: 报告年份
    :return: 过滤后的 TableWithHeader 对象
    """
    from src.db.table_models import TableWithHeader

    if not report_period:
        report_period = "FY"

    if (
        table_obj is None
        or not hasattr(table_obj, "table_data")
        or not table_obj.table_data
        or len(table_obj.table_data) < 1
    ):
        return table_obj

    table_data = table_obj.table_data

    # 获取表头
    header_row = table_data[0]
    if not header_row:
        return table_obj

    # 定义不同报告期间需要保留的列关键词
    # 第一列是项目名称，始终保留
    period_keywords = {
        "FY": ["期末", "本期", "本年", "年度", "本期发生额", "本年金额", "本期数"],
        "Q1": ["期末", "本期", "本年", "第一季度", "Q1", "本期发生额", "本年金额", "本期数"],
        "H1": ["期末", "本期", "本年", "上半年", "半年度", "H1", "本期发生额", "本年金额", "本期数"],
        "Q3": ["期末", "本期", "本年", "前三季度", "1-9月", "本期发生额", "本年金额", "本期数"],
    }

    # 定义需要排除的列关键词（上期/期初数据）
    exclude_keywords = ["期初", "年初", "上期", "上年", "去年同期", "上期金额", "上期数"]

    # 获取当前期间的保留关键词
    keep_keywords = period_keywords.get(report_period, period_keywords["FY"])

    # 确定需要保留的列索引
    # 第一列（项目名称）始终保留
    keep_indices = [0]

    for col_idx, col_header in enumerate(header_row[1:], start=1):
        if not col_header:
            continue

        col_header_str = str(col_header).strip()
        # 检查是否是上年/期初数据列
        is_exclude = any(keyword in col_header_str for keyword in exclude_keywords)
        # 检查是否是本年/本期数据列
        is_keep = any(keyword in col_header_str for keyword in keep_keywords)
        if is_keep and not is_exclude:
            # 如果明确是当前期数据，保留
            keep_indices.append(col_idx)
        elif not is_exclude:
            # 如果既不是本期也不是上期，可能是其他辅助列，根据情况保留
            # 检查是否包含年份信息
            year_str = str(report_year)
            prev_year_str = str(report_year - 1)

            if year_str in col_header_str and prev_year_str not in col_header_str:
                # 包含当前年份但不包含上一年，认为是本期数据
                keep_indices.append(col_idx)
            elif "项目" in col_header_str or "科目" in col_header_str:
                keep_indices.append(col_idx)

    # 如果没有找到额外的列，保留所有非排除列
    if len(keep_indices) == 1 and len(header_row) > 1:
        for col_idx, col_header in enumerate(header_row[1:], start=1):
            col_header_str = str(col_header).strip()
            is_exclude = any(keyword in col_header_str for keyword in exclude_keywords)
            if not is_exclude:
                keep_indices.append(col_idx)

    # 按索引排序
    keep_indices = sorted(set(keep_indices))

    if len(keep_indices) <= 1:
        db_logger.debug("表格未能识别出期间列，保留原表")
        return table_obj

    # 过滤表格数据
    filtered_data = []
    for row in table_data:
        if not row:
            continue
        filtered_row = [row[i] for i in keep_indices if i < len(row)]
        filtered_data.append(filtered_row)

    # 创建新的 TableWithHeader 对象
    filtered_table_obj = TableWithHeader(
        table_data=filtered_data,
        header_text=table_obj.header_text,
        page_start_num=table_obj.page_start_num,
        page_end_num=table_obj.page_end_num,
        bbox=table_obj.bbox,
        is_merged=table_obj.is_merged,
        unit=table_obj.unit,
        currency=getattr(table_obj, "currency", ""),
    )

    db_logger.info(
        f"表格列过滤完成: 原始 {len(header_row)} 列 -> 保留 {len(keep_indices)} 列, "
        f"保留索引: {keep_indices}"
    )
    return filtered_table_obj


def _fill_share_structure_totals_fallback(
    model_data: Dict[str, Any],
    table_data: List[List[str]],
) -> None:
    """ShareStructure 兜底:显式"股份总数"行缺失时,从子项求和推导。

    A 股年报"股份变动情况表"标准布局:
      第一组列:本次变动前(数量 + 比例)
      第二组列:本次变动增减(发行新股/送股/转股/其他/小计)
      第三组列:本次变动后(数量 + 比例)
      行序:一、有限售条件股份 / 二、无限售条件流通股份 / 三、股份总数

    很多年报(尤其早期 / 股本较稳定年份)只列"一、有限售"+ "二、无限售"
    两段,没有显式的"三、股份总数"行。``_parse_table_data_to_model_data``
    的 help_text 匹配规则找不到 total_shares 时,会全部留 NULL。这里复用
    table_data 二次回填:
      - restricted_shares   = "一、有限售条件股份" 行的「本次变动后」数量
      - unrestricted_shares = "二、无限售条件流通股份" 行的「本次变动后」数量
      - total_shares = 上两者之和
    若三者中任一字段已存在(无论是 parser 直接匹配还是上面步骤回填)则跳过,
    避免覆盖更可信的源。
    """
    def _parse_num(s: str) -> float | None:
        if s is None:
            return None
        s2 = str(s).strip().replace(",", "").replace(" ", "").replace(chr(10), "").replace(chr(13), "")
        if not s2 or s2 in ("-", "－", "—", "0.00"):
            return 0.0
        try:
            return float(s2)
        except (ValueError, TypeError):
            return None

    # 「本次变动后」列的 index:
    #   典型 10 列表布局: col 0 项目名, col 1-2 本次变动前(数量/比例),
    #   col 3-7 本次变动增减 5 子列, col 8-9 本次变动后(数量/比例)。
    #   索引随表头略有差异。本函数按最常见 10 列布局取 col 8 取数;
    #   表头数不同的回退到「最后非空数字列」。
    def _last_numeric_value(row: List[str], hint_col: int = 8) -> float | None:
        if not row:
            return None
        if len(row) > hint_col:
            v = _parse_num(row[hint_col])
            if v is not None:
                return v
        # 回退:行尾非空数字
        for cell in reversed(row):
            v = _parse_num(cell)
            if v is not None and v > 0:
                return v
        return None

    def _find_subtotal_row(leading_token: str) -> List[str] | None:
        """找「一、有限售条件股份」/「二、无限售条件流通股份」这类行。

        关键字匹配放宽到"一、有限售"或"一、有限\n售条件股"等带换行的写法。
        """
        for row in table_data:
            if not row:
                continue
            label = str(row[0] or "").replace("\n", "").replace(" ", "")
            if leading_token in label:
                # 避免误命中"其他内资"等下属行,要求以"一、"开头
                if (
                    label.startswith("一、有限售")
                    or label.startswith("二、无限售")
                ):
                    return row
        return None

    restricted_row = _find_subtotal_row("一、有限售")
    unrestricted_row = _find_subtotal_row("二、无限售")

    # ── 「本次变动后」(期末数)口径 ─────────────────────────────────────────
    #
    # 通用 parser 对「股份变动情况表」取的是 row[1] —— 那是**本次变动前**
    # (期初)列!而 ShareStructure 模型要的是**变动后**的股份情况(见模型注释
    # 「用于记录股份变动情况表中变动后的最新股份情况」)。
    #
    # 实测华能蒙电 600863 的 2021 年报「三、股份总数」行:
    #   本次变动前 5,808,538,196 | 变动 +718,349,615 | 本次变动后 6,526,887,811
    # 存了期初数就比期末少 12.4% —— 而下游(目标股息率反推市值、每股分红
    # 反推总额)要的是**期末**总股本。
    #
    # 所以这里按表头定位「本次变动后」列并**覆盖**通用 parser 的值;
    # 找不到该表头(窄表)时退回原来的「仅在缺失时填」逻辑。
    def _after_change_col() -> int | None:
        for row in table_data[:3]:
            for i, cell in enumerate(row):
                label = str(cell or "").replace("\n", "").replace(" ", "")
                if "本次变动后" in label:
                    return i
        return None

    after_col = _after_change_col()

    def _find_row(*prefixes: str) -> List[str] | None:
        for row in table_data:
            if not row:
                continue
            label = str(row[0] or "").replace("\n", "").replace(" ", "")
            if any(label.startswith(p) for p in prefixes):
                return row
        return None

    if after_col is not None:
        total_row = _find_row("三、股份总数", "股份总数")
        if total_row and len(total_row) > after_col:
            v = _parse_num(total_row[after_col])
            if v is not None and v > 0:
                model_data["total_shares"] = v
        for row, field in (
            (restricted_row, "restricted_shares"),
            (unrestricted_row, "unrestricted_shares"),
        ):
            if row and len(row) > after_col:
                v = _parse_num(row[after_col])
                if v is not None and v > 0:
                    model_data[field] = v

    restricted_val: float | None = None
    if restricted_row and model_data.get("restricted_shares") is None:
        v = _last_numeric_value(restricted_row)
        if v is not None and v > 0:
            restricted_val = v
            model_data["restricted_shares"] = v

    unrestricted_val: float | None = None
    if unrestricted_row and model_data.get("unrestricted_shares") is None:
        v = _last_numeric_value(unrestricted_row)
        if v is not None and v > 0:
            unrestricted_val = v
            model_data["unrestricted_shares"] = v

    # 兜底求和:仅当 parser 直接匹配失败且两个子项都有可靠数值时才写
    if (
        model_data.get("total_shares") is None
        and restricted_val is not None
        and unrestricted_val is not None
    ):
        total = restricted_val + unrestricted_val
        model_data["total_shares"] = total
