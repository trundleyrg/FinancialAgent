"""
数据库 ORM 模型及 Pydantic 数据验证

依据：财政部企业会计准则及历次财务报表格式修订
- 财会〔2014〕6 号《企业会计准则第 30 号——财务报表列报》
- 财会〔2018〕15 号《关于修订印发 2018 年度一般企业财务报表格式的通知》
- 财会〔2019〕6 号《关于修订印发 2019 年度一般企业财务报表格式的通知》
- 财会〔2019〕16 号《关于修订印发合并财务报表格式（2019 版）的通知》
- 财会〔2023〕21 号《企业会计准则解释第 17 号》
- 财会〔2024〕24 号《企业会计准则解释第 18 号》

字段命名规范：
- 英文字段名一律 snake_case
- 中文 help_text 与财政部报表项目名称严格一致（含括号、符号）
- 行业专用项标注「金融企业专用」「保险企业专用」「证券企业专用」
- 同一中文名出现在报表不同位置时，使用不同英文名 + help_text 备注区分
"""
from datetime import datetime
from enum import Enum
from peewee import *
from pydantic import BaseModel, Field, field_validator

# 数据库连接对象，将在DatabaseConnector中初始化
db = DatabaseProxy()  # 使用DatabaseProxy允许动态设置实际的数据库对象

# --- 0. 定义周期枚举 ---

class ReportPeriod(str, Enum):
    """
    财务报告周期枚举
    定义了常见的财务报告发布周期类型
    """
    Q1 = "Q1"          # 第一季度报告，通常在4月底前发布
    H1 = "H1"          # 半年度报告，通常在8月底前发布（Q2结束）
    Q3 = "Q3"          # 第三季度报告，通常在10月底前发布
    FY = "FY"          # 年度报告，通常在次年4月底前发布（Full Year）

# --- 1. Peewee ORM Models ---
# （用于数据库持久化）

class FinancialReport(Model):
    """
    财务报告 ORM 模型
    用于存储财务报告的基本元数据信息
    """
    
    id = AutoField(primary_key=True)  # 指标唯一标识符，主键
    company_name = CharField(max_length=255, null=False, index=True)  # 公司全名，用于查询索引
    company_short_name = CharField(max_length=255, null=False)   # 公司简称，用于查询索引
    stock_code = CharField(max_length=20, null=False, index=True)  # 股票代码，用于查询索引
    
    # 年份 + 周期 共同定义时间点
    report_year = IntegerField(null=False, index=True)  # 报告所属年份，如2023，用于查询索引
    report_period = CharField(max_length=10, null=False, index=True)  # 报告周期（Q1/H1/Q3/FY），用于查询索引

    source_file = CharField(max_length=500, null=True)  # 源PDF文件路径，用于追溯原始数据
    created_at = DateTimeField(default=datetime.now)  # 记录创建时间
    updated_at = DateTimeField(default=datetime.now)  # 记录更新时间,自动维护

    class Meta:
        database = db
        table_name = 'financial_reports'
        indexes = ((('stock_code', 'report_year', 'report_period'), True),)

class FinancialMetric(Model):
    """
    财务指标 ORM 模型
    用于存储从财务报告中提取的具体财务数据指标
    """
    id = AutoField(primary_key=True)  # 指标唯一标识符，主键
    report = ForeignKeyField(FinancialReport, backref='metrics', on_delete='CASCADE')  # 外键，关联到财务报告
    metric_name = CharField(max_length=100, null=False)  # 指标名称，如"营业收入"、"净利润"等
    value = FloatField(null=False)  # 指标的具体数值
    unit = CharField(max_length=20, null=True)  # 数值单位，如"元"、"万元"、"%"等
    period = CharField(max_length=50, null=True)  # 报告期间，如"年度"、"季度"等
    source_context = TextField(null=True)  # 指标在原报告中的上下文内容，用于溯源验证
    page_number = IntegerField(null=True)  # 指标在原报告中的页码位置

    created_at = DateTimeField(default=datetime.now)  # 记录创建时间
    updated_at = DateTimeField(default=datetime.now)  # 记录更新时间,自动维护

    class Meta:
        database = db
        table_name = 'financial_metrics'


class ConsolidatedBalanceSheet(Model):
    """
    合并资产负债表 ORM 模型
    用于存储合并资产负债表的所有财务指标
    """
    id = AutoField(primary_key=True)
    company_name = CharField(max_length=255, null=False, index=True)
    stock_code = CharField(max_length=20, null=False, index=True)
    report_year = IntegerField(null=False, index=True)
    report_period = CharField(max_length=10, null=False, index=True)

    # ============ 流动资产 ============
    monetary_funds = FloatField(null=True, help_text="货币资金")
    reserve_for_settlement = FloatField(null=True, help_text="结算备付金（金融企业专用）")
    funds_lent_out = FloatField(null=True, help_text="拆出资金（金融企业专用）")
    trading_financial_assets = FloatField(null=True, help_text="交易性金融资产")
    derivative_financial_assets = FloatField(null=True, help_text="衍生金融资产")
    notes_receivable = FloatField(null=True, help_text="应收票据")
    accounts_receivable = FloatField(null=True, help_text="应收账款")
    financing_receivables = FloatField(null=True, help_text="应收款项融资")
    prepayments = FloatField(null=True, help_text="预付款项")
    premiums_receivable = FloatField(null=True, help_text="应收保费（保险企业专用）")
    reinsurance_receivables = FloatField(null=True, help_text="应收分保账款（保险企业专用）")
    reinsurance_contract_reserves_receivable = FloatField(null=True, help_text="应收分保合同准备金（保险企业专用）")
    other_receivables = FloatField(null=True, help_text="其他应收款")
    interest_receivable = FloatField(null=True, help_text="其中：应收利息")
    dividend_receivable = FloatField(null=True, help_text="其中：应收股利")
    buy_back_securities_financial_assets = FloatField(null=True, help_text="买入返售金融资产（金融企业专用）")
    inventory = FloatField(null=True, help_text="存货")
    data_resources_inventory = FloatField(null=True, help_text="其中：数据资源（存货，2024 版起）")
    contract_assets = FloatField(null=True, help_text="合同资产")
    assets_held_for_sale = FloatField(null=True, help_text="持有待售资产")
    non_current_assets_due_within_one_year = FloatField(null=True, help_text="一年内到期的非流动资产")
    other_current_assets = FloatField(null=True, help_text="其他流动资产")
    total_current_assets = FloatField(null=True, help_text="流动资产合计")  # 小计

    # ============ 非流动资产 ============
    loans_and_advances_granted = FloatField(null=True, help_text="发放贷款和垫款（金融企业专用）")
    debt_investments = FloatField(null=True, help_text="债权投资（2019 版新增）")
    other_debt_investments = FloatField(null=True, help_text="其他债权投资（2019 版新增）")
    long_term_receivables = FloatField(null=True, help_text="长期应收款")
    long_term_equity_investments = FloatField(null=True, help_text="长期股权投资")
    other_equity_instrument_investments = FloatField(null=True, help_text="其他权益工具投资（2019 版新增）")
    other_non_current_financial_assets = FloatField(null=True, help_text="其他非流动金融资产（2019 版新增）")
    investment_real_estate = FloatField(null=True, help_text="投资性房地产")
    fixed_assets = FloatField(null=True, help_text="固定资产")
    construction_in_progress = FloatField(null=True, help_text="在建工程")
    productive_biological_assets = FloatField(null=True, help_text="生产性生物资产（农业企业专用）")
    oil_and_gas_assets = FloatField(null=True, help_text="油气资产（矿业企业专用）")
    right_of_use_assets = FloatField(null=True, help_text="使用权资产（2019 版新增）")
    intangible_assets = FloatField(null=True, help_text="无形资产")
    data_resources_intangible = FloatField(null=True, help_text="其中：数据资源（无形资产，2024 版起）")
    development_expenditure = FloatField(null=True, help_text="开发支出")
    data_resources_development = FloatField(null=True, help_text="其中：数据资源（开发支出，2024 版起）")
    goodwill = FloatField(null=True, help_text="商誉")
    long_term_prepaid_expenses = FloatField(null=True, help_text="长期待摊费用")
    deferred_tax_assets = FloatField(null=True, help_text="递延所得税资产")
    other_non_current_assets = FloatField(null=True, help_text="其他非流动资产")
    total_non_current_assets = FloatField(null=True, help_text="非流动资产合计")  # 小计
    total_assets = FloatField(null=True, help_text="资产总计")  # 合计

    # ============ 流动负债 ============
    short_term_borrowings = FloatField(null=True, help_text="短期借款")
    borrowings_from_central_bank = FloatField(null=True, help_text="向中央银行借款（金融企业专用）")
    funds_borrowed = FloatField(null=True, help_text="拆入资金（金融企业专用）")
    trading_financial_liabilities = FloatField(null=True, help_text="交易性金融负债")
    derivative_financial_liabilities = FloatField(null=True, help_text="衍生金融负债")
    notes_payable = FloatField(null=True, help_text="应付票据")
    accounts_payable = FloatField(null=True, help_text="应付账款")
    advance_from_customers = FloatField(null=True, help_text="预收款项")
    contract_liabilities = FloatField(null=True, help_text="合同负债")
    sell_repurchase_securities_funds = FloatField(null=True, help_text="卖出回购金融资产款（金融企业专用）")
    deposits_and_interbank_placement = FloatField(null=True, help_text="吸收存款及同业存放（金融企业专用）")
    proxy_trading_securities_funds = FloatField(null=True, help_text="代理买卖证券款（证券企业专用）")
    proxy_underwriting_securities_funds = FloatField(null=True, help_text="代理承销证券款（证券企业专用）")
    employee_benefits_payable = FloatField(null=True, help_text="应付职工薪酬")
    taxes_payable = FloatField(null=True, help_text="应交税费")
    other_payables = FloatField(null=True, help_text="其他应付款")
    interest_payable = FloatField(null=True, help_text="其中：应付利息")
    dividend_payable = FloatField(null=True, help_text="其中：应付股利")
    commission_and_brokerage_payable = FloatField(null=True, help_text="应付手续费及佣金（金融企业专用）")
    reinsurance_payables = FloatField(null=True, help_text="应付分保账款（保险企业专用）")
    liabilities_held_for_sale = FloatField(null=True, help_text="持有待售负债")
    non_current_liabilities_due_within_one_year = FloatField(null=True, help_text="一年内到期的非流动负债")
    other_current_liabilities = FloatField(null=True, help_text="其他流动负债")
    total_current_liabilities = FloatField(null=True, help_text="流动负债合计")  # 小计

    # ============ 非流动负债 ============
    insurance_contract_reserves = FloatField(null=True, help_text="保险合同准备金（保险企业专用）")
    long_term_borrowings = FloatField(null=True, help_text="长期借款")
    bonds_payable = FloatField(null=True, help_text="应付债券")
    preferred_stock_bonds = FloatField(null=True, help_text="其中：优先股（应付债券下）")
    perpetual_bonds = FloatField(null=True, help_text="永续债（应付债券下）")
    lease_liabilities = FloatField(null=True, help_text="租赁负债（2019 版新增）")
    long_term_payables = FloatField(null=True, help_text="长期应付款")
    long_term_employee_benefits_payable = FloatField(null=True, help_text="长期应付职工薪酬")
    estimated_liabilities = FloatField(null=True, help_text="预计负债")
    deferred_income = FloatField(null=True, help_text="递延收益")
    deferred_tax_liabilities = FloatField(null=True, help_text="递延所得税负债")
    other_non_current_liabilities = FloatField(null=True, help_text="其他非流动负债")
    total_non_current_liabilities = FloatField(null=True, help_text="非流动负债合计")  # 小计
    total_liabilities = FloatField(null=True, help_text="负债合计")  # 合计

    # ============ 所有者权益 ============
    paid_in_capital = FloatField(null=True, help_text="实收资本（或股本）")
    other_equity_instruments = FloatField(null=True, help_text="其他权益工具")
    preferred_stock_equity = FloatField(null=True, help_text="其中：优先股（其他权益工具下）")
    perpetual_bonds_equity = FloatField(null=True, help_text="其中：永续债（其他权益工具下）")
    capital_reserve = FloatField(null=True, help_text="资本公积")
    treasury_stock = FloatField(null=True, help_text="减：库存股")
    other_comprehensive_income = FloatField(null=True, help_text="其他综合收益")
    special_reserve = FloatField(null=True, help_text="专项储备（高危行业专用）")
    surplus_reserve = FloatField(null=True, help_text="盈余公积")
    general_risk_reserve = FloatField(null=True, help_text="一般风险准备（金融企业专用）")
    retained_earnings = FloatField(null=True, help_text="未分配利润")
    total_equity_attributable_to_parent_company = FloatField(null=True, help_text="归属于母公司所有者权益（或股东权益）合计")
    minority_interest = FloatField(null=True, help_text="少数股东权益")
    total_owners_equity = FloatField(null=True, help_text="所有者权益（或股东权益）合计")  # 小计
    total_liabilities_and_owners_equity = FloatField(null=True, help_text="负债和所有者权益（或股东权益）总计")  # 合计

    # 时间戳字段(自动维护)
    created_at = DateTimeField(default=datetime.now)
    updated_at = DateTimeField(default=datetime.now)

    class Meta:
        database = db
        table_name = 'consolidated_balance_sheet'
        indexes = ((('stock_code', 'report_year', 'report_period'), True),)


class ParentCompanyBalanceSheet(Model):
    """
    母公司资产负债表 ORM 模型（单一法人视角）
    用于存储母公司资产负债表的所有财务指标。

    与合并资产负债表的关键差异：
    - 长期股权投资按「成本法」核算，全额列示对子公司投资
    - 不存在「少数股东权益」「归属于母公司所有者权益合计」（单一法人）
    - 不存在「商誉」（成本法下不产生合并商誉）
    - 不抵消内部应收/应付
    """
    id = AutoField(primary_key=True)
    company_name = CharField(max_length=255, null=False, index=True)
    stock_code = CharField(max_length=20, null=False, index=True)
    report_year = IntegerField(null=False, index=True)
    report_period = CharField(max_length=10, null=False, index=True)

    # ============ 流动资产 ============
    monetary_funds = FloatField(null=True, help_text="货币资金")
    trading_financial_assets = FloatField(null=True, help_text="交易性金融资产")
    derivative_financial_assets = FloatField(null=True, help_text="衍生金融资产")
    notes_receivable = FloatField(null=True, help_text="应收票据")
    accounts_receivable = FloatField(null=True, help_text="应收账款")
    financing_receivables = FloatField(null=True, help_text="应收款项融资（2019 版新增）")
    prepayments = FloatField(null=True, help_text="预付款项")
    other_receivables = FloatField(null=True, help_text="其他应收款")
    interest_receivable = FloatField(null=True, help_text="其中：应收利息")
    dividend_receivable = FloatField(null=True, help_text="其中：应收股利（含子公司宣告分派的现金股利）")
    inventory = FloatField(null=True, help_text="存货")
    data_resources_inventory = FloatField(null=True, help_text="其中：数据资源（存货，2024 版起）")
    contract_assets = FloatField(null=True, help_text="合同资产")
    assets_held_for_sale = FloatField(null=True, help_text="持有待售资产")
    non_current_assets_due_within_one_year = FloatField(null=True, help_text="一年内到期的非流动资产")
    other_current_assets = FloatField(null=True, help_text="其他流动资产")
    total_current_assets = FloatField(null=True, help_text="流动资产合计")  # 小计

    # ============ 非流动资产 ============
    debt_investments = FloatField(null=True, help_text="债权投资（2019 版新增）")
    other_debt_investments = FloatField(null=True, help_text="其他债权投资（2019 版新增）")
    long_term_receivables = FloatField(null=True, help_text="长期应收款")
    long_term_equity_investments = FloatField(null=True, help_text="长期股权投资（按成本法核算对子公司投资；含对联营/合营企业投资）")
    other_equity_instrument_investments = FloatField(null=True, help_text="其他权益工具投资（2019 版新增）")
    other_non_current_financial_assets = FloatField(null=True, help_text="其他非流动金融资产（2019 版新增）")
    investment_real_estate = FloatField(null=True, help_text="投资性房地产")
    fixed_assets = FloatField(null=True, help_text="固定资产")
    construction_in_progress = FloatField(null=True, help_text="在建工程")
    productive_biological_assets = FloatField(null=True, help_text="生产性生物资产（农业企业专用）")
    oil_and_gas_assets = FloatField(null=True, help_text="油气资产（矿业企业专用）")
    right_of_use_assets = FloatField(null=True, help_text="使用权资产（2019 版新增）")
    intangible_assets = FloatField(null=True, help_text="无形资产")
    data_resources_intangible = FloatField(null=True, help_text="其中：数据资源（无形资产，2024 版起）")
    development_expenditure = FloatField(null=True, help_text="开发支出")
    data_resources_development = FloatField(null=True, help_text="其中：数据资源（开发支出，2024 版起）")
    # 注：母公司报表无「商誉」（成本法不产生合并商誉），保留字段以兼容通用解析模板
    goodwill = FloatField(null=True, help_text="商誉（母公司报表通常为 0/NULL；仅供通用解析兼容）")
    long_term_prepaid_expenses = FloatField(null=True, help_text="长期待摊费用")
    deferred_tax_assets = FloatField(null=True, help_text="递延所得税资产")
    other_non_current_assets = FloatField(null=True, help_text="其他非流动资产")
    total_non_current_assets = FloatField(null=True, help_text="非流动资产合计")  # 小计
    total_assets = FloatField(null=True, help_text="资产总计")  # 合计

    # ============ 流动负债 ============
    short_term_borrowings = FloatField(null=True, help_text="短期借款")
    trading_financial_liabilities = FloatField(null=True, help_text="交易性金融负债")
    derivative_financial_liabilities = FloatField(null=True, help_text="衍生金融负债")
    notes_payable = FloatField(null=True, help_text="应付票据")
    accounts_payable = FloatField(null=True, help_text="应付账款")
    advance_from_customers = FloatField(null=True, help_text="预收款项")
    contract_liabilities = FloatField(null=True, help_text="合同负债")
    employee_benefits_payable = FloatField(null=True, help_text="应付职工薪酬")
    employee_benefits_payable_current_period = FloatField(
        null=True,
        help_text="应付职工薪酬-本期发生额（年报中以“本期发生额-应付职工薪酬”或类似行名单独列示的当期发生额）",
    )
    taxes_payable = FloatField(null=True, help_text="应交税费")
    other_payables = FloatField(null=True, help_text="其他应付款")
    interest_payable = FloatField(null=True, help_text="其中：应付利息")
    dividend_payable = FloatField(null=True, help_text="其中：应付股利")
    liabilities_held_for_sale = FloatField(null=True, help_text="持有待售负债")
    non_current_liabilities_due_within_one_year = FloatField(null=True, help_text="一年内到期的非流动负债")
    other_current_liabilities = FloatField(null=True, help_text="其他流动负债")
    total_current_liabilities = FloatField(null=True, help_text="流动负债合计")  # 小计

    # ============ 非流动负债 ============
    long_term_borrowings = FloatField(null=True, help_text="长期借款")
    bonds_payable = FloatField(null=True, help_text="应付债券")
    preferred_stock_bonds = FloatField(null=True, help_text="其中：优先股（应付债券下）")
    perpetual_bonds = FloatField(null=True, help_text="永续债（应付债券下）")
    lease_liabilities = FloatField(null=True, help_text="租赁负债（2019 版新增）")
    long_term_payables = FloatField(null=True, help_text="长期应付款")
    long_term_employee_benefits_payable = FloatField(null=True, help_text="长期应付职工薪酬")
    estimated_liabilities = FloatField(null=True, help_text="预计负债")
    deferred_income = FloatField(null=True, help_text="递延收益")
    deferred_tax_liabilities = FloatField(null=True, help_text="递延所得税负债")
    other_non_current_liabilities = FloatField(null=True, help_text="其他非流动负债")
    total_non_current_liabilities = FloatField(null=True, help_text="非流动负债合计")  # 小计
    total_liabilities = FloatField(null=True, help_text="负债合计")  # 合计

    # ============ 所有者权益 ============
    # 母公司报表特点：不存在「少数股东权益」「归属于母公司所有者权益合计」
    paid_in_capital = FloatField(null=True, help_text="实收资本（或股本）")
    other_equity_instruments = FloatField(null=True, help_text="其他权益工具")
    preferred_stock_equity = FloatField(null=True, help_text="其中：优先股（其他权益工具下）")
    perpetual_bonds_equity = FloatField(null=True, help_text="其中：永续债（其他权益工具下）")
    capital_reserve = FloatField(null=True, help_text="资本公积")
    treasury_stock = FloatField(null=True, help_text="减：库存股")
    other_comprehensive_income = FloatField(null=True, help_text="其他综合收益")
    special_reserve = FloatField(null=True, help_text="专项储备（高危行业专用）")
    surplus_reserve = FloatField(null=True, help_text="盈余公积")
    retained_earnings = FloatField(null=True, help_text="未分配利润（母公司自身累计，不等于合并表）")
    total_owners_equity = FloatField(null=True, help_text="所有者权益（或股东权益）合计")  # 小计（无母公司/少数之分）
    total_liabilities_and_owners_equity = FloatField(null=True, help_text="负债和所有者权益（或股东权益）总计")  # 合计

    # 时间戳字段(自动维护)
    created_at = DateTimeField(default=datetime.now)
    updated_at = DateTimeField(default=datetime.now)

    class Meta:
        database = db
        table_name = 'parent_company_balance_sheet'
        indexes = ((('stock_code', 'report_year', 'report_period'), True),)


class ConsolidatedIncomeStatement(Model):
    """
    合并利润表 ORM 模型
    用于存储合并利润表的所有财务指标
    """
    id = AutoField(primary_key=True)
    company_name = CharField(max_length=255, null=False, index=True)
    stock_code = CharField(max_length=20, null=False, index=True)
    report_year = IntegerField(null=False, index=True)
    report_period = CharField(max_length=10, null=False, index=True)

    # ============ 一、营业总收入及成本 ============
    total_operating_revenue = FloatField(null=True, help_text="一、营业总收入")
    operating_revenue = FloatField(null=True, help_text="其中：营业收入")
    interest_income = FloatField(null=True, help_text="利息收入（金融企业专用，营业总收入下）")
    earned_premium = FloatField(null=True, help_text="已赚保费（保险企业专用）")
    commission_and_fee_income = FloatField(null=True, help_text="手续费及佣金收入（金融企业专用）")
    total_operating_costs = FloatField(null=True, help_text="二、营业总成本")
    operating_costs = FloatField(null=True, help_text="其中：营业成本")
    interest_expense = FloatField(null=True, help_text="利息支出（金融企业专用，营业总成本下）")
    commission_and_fee_expense = FloatField(null=True, help_text="手续费及佣金支出（金融企业专用）")
    surrender_value = FloatField(null=True, help_text="退保金（保险企业专用）")
    claims_expenses_net = FloatField(null=True, help_text="赔付支出净额（保险企业专用）")
    net_withdrawal_of_insurance_contract_reserves = FloatField(null=True, help_text="提取保险责任准备金净额（保险企业专用）")
    policyholder_dividend_expense = FloatField(null=True, help_text="保单红利支出（保险企业专用）")
    reinsurance_expense = FloatField(null=True, help_text="分保费用（保险企业专用）")
    taxes_and_surcharges = FloatField(null=True, help_text="税金及附加")
    selling_expenses = FloatField(null=True, help_text="销售费用")
    administrative_expenses = FloatField(null=True, help_text="管理费用")
    research_and_development_expenses = FloatField(null=True, help_text="研发费用（2018 版起独立列示）")
    financial_expenses = FloatField(null=True, help_text="财务费用")
    interest_expense_detail = FloatField(null=True, help_text="其中：利息费用（财务费用明细）")
    interest_income_detail = FloatField(null=True, help_text="减：利息收入（财务费用明细，符号已在报表上体现）")

    # ============ 加项：营业利润计算 ============
    other_income = FloatField(null=True, help_text="加：其他收益（2017 版新增，核算政府补助等）")
    investment_income = FloatField(null=True, help_text="投资收益（损失以\"-\"号填列）")
    investment_income_from_associates = FloatField(null=True, help_text="其中：对联营企业和合营企业的投资收益")
    financial_asset_derecognition_income = FloatField(null=True, help_text="以摊余成本计量的金融资产终止确认收益（2019 版新增）")
    exchange_gains = FloatField(null=True, help_text="汇兑收益（损失以\"-\"号填列，金融企业专用）")
    net_hedge_gain = FloatField(null=True, help_text="净敞口套期收益（2019 版新增）")
    fair_value_change_income = FloatField(null=True, help_text="公允价值变动收益（损失以\"-\"号填列）")
    credit_impairment_loss = FloatField(null=True, help_text="信用减值损失（损失以\"-\"号填列，2019 版新增）")
    asset_impairment_loss = FloatField(null=True, help_text="资产减值损失（损失以\"-\"号填列，2019 版由减项改为加项）")
    asset_disposal_income = FloatField(null=True, help_text="资产处置收益（损失以\"-\"号填列，2017 版新增）")
    operating_profit = FloatField(null=True, help_text="三、营业利润（亏损以\"-\"号填列）")

    # ============ 加减：营业外收支 ============
    non_operating_income = FloatField(null=True, help_text="加：营业外收入")
    non_operating_income_from_asset_disposal = FloatField(null=True, help_text="其中：非流动资产处置利得（2017 版新增）")
    non_operating_expenses = FloatField(null=True, help_text="减：营业外支出")
    non_operating_expenses_from_asset_disposal = FloatField(null=True, help_text="其中：非流动资产处置损失（2017 版新增）")
    total_profit = FloatField(null=True, help_text="四、利润总额（亏损总额以\"-\"号填列）")

    # ============ 所得税与净利润 ============
    income_tax_expense = FloatField(null=True, help_text="减：所得税费用")
    net_profit = FloatField(null=True, help_text="五、净利润（净亏损以\"-\"号填列）")

    # 按经营持续性分类
    continuing_operation_net_profit = FloatField(null=True, help_text="1.持续经营净利润（2014 版新增）")
    discontinued_operation_net_profit = FloatField(null=True, help_text="2.终止经营净利润（2014 版新增）")

    # 按所有权归属分类
    net_profit_attributable_to_parent = FloatField(null=True, help_text="1.归属于母公司股东的净利润")
    minority_interest_net_profit = FloatField(null=True, help_text="2.少数股东损益")

    # ============ 六、其他综合收益与综合收益 ============
    other_comprehensive_income_after_tax = FloatField(null=True, help_text="六、其他综合收益的税后净额（2014 版新增）")
    other_comprehensive_income_attributable_to_parent = FloatField(null=True, help_text="归属母公司所有者的其他综合收益的税后净额")
    oci_not_recognized_in_profit = FloatField(null=True, help_text="（一）不能重分类进损益的其他综合收益")
    defined_benefit_plan_change = FloatField(null=True, help_text="1.重新计量设定受益计划变动额")
    equity_method_oci_not_transfer = FloatField(null=True, help_text="2.权益法下不能转损益的其他综合收益")
    other_equity_instrument_fv_change = FloatField(null=True, help_text="3.其他权益工具投资公允价值变动")
    entity_credit_risk_fv_change = FloatField(null=True, help_text="4.企业自身信用风险公允价值变动")
    oci_unrecognized_other = FloatField(null=True, help_text="5.其他（不能重分类）")
    oci_recognized_in_profit = FloatField(null=True, help_text="（二）将重分类进损益的其他综合收益")
    equity_method_oci_transfer = FloatField(null=True, help_text="1.权益法下可转损益的其他综合收益")
    other_debt_investment_fv_change = FloatField(null=True, help_text="2.其他债权投资公允价值变动")
    financial_asset_reclassification_oci = FloatField(null=True, help_text="3.金融资产重分类计入其他综合收益的金额")
    other_debt_investment_impairment = FloatField(null=True, help_text="4.其他债权投资信用减值准备")
    cash_flow_hedge_reserve = FloatField(null=True, help_text="5.现金流量套期储备")
    foreign_currency_translation = FloatField(null=True, help_text="6.外币财务报表折算差额")
    other_oci = FloatField(null=True, help_text="7.其他（将重分类）")
    oci_attributable_to_minority = FloatField(null=True, help_text="归属于少数股东的其他综合收益的税后净额")
    total_comprehensive_income = FloatField(null=True, help_text="七、综合收益总额")
    comprehensive_income_attributable_to_parent = FloatField(null=True, help_text="归属于母公司所有者的综合收益总额")
    comprehensive_income_attributable_to_minority = FloatField(null=True, help_text="归属于少数股东的综合收益总额")

    # ============ 八、每股收益 ============
    basic_eps = FloatField(null=True, help_text="（一）基本每股收益（元/股）")
    diluted_eps = FloatField(null=True, help_text="（二）稀释每股收益（元/股）")

    # 时间戳字段(自动维护)
    created_at = DateTimeField(default=datetime.now)
    updated_at = DateTimeField(default=datetime.now)

    class Meta:
        database = db
        table_name = 'consolidated_income_statement'
        indexes = ((('stock_code', 'report_year', 'report_period'), True),)


class ParentCompanyIncomeStatement(Model):
    """
    母公司利润表 ORM 模型（单一法人视角）
    用于存储母公司利润表的所有财务指标。

    与合并利润表的关键差异：
    - 项目编号一/二/三/四/五/六/七（合并表为 一-八）
    - 不存在「按所有权归属分类」小节（无少数股东损益）
    - 不存在「归属于母公司/少数股东的综合收益」划分
    - 「投资收益」主要为成本法下子公司宣告分派的现金股利
    """
    id = AutoField(primary_key=True)
    company_name = CharField(max_length=255, null=False, index=True)
    stock_code = CharField(max_length=20, null=False, index=True)
    report_year = IntegerField(null=False, index=True)
    report_period = CharField(max_length=10, null=False, index=True)

    # ============ 一、营业收入与成本 ============
    operating_revenue = FloatField(null=True, help_text="一、营业收入（金融/保险企业报表可能采用「营业总收入」汇总结构）")
    operating_costs = FloatField(null=True, help_text="减：营业成本")
    taxes_and_surcharges = FloatField(null=True, help_text="税金及附加")
    selling_expenses = FloatField(null=True, help_text="销售费用")
    administrative_expenses = FloatField(null=True, help_text="管理费用")
    research_and_development_expenses = FloatField(null=True, help_text="研发费用（2018 版起独立列示）")
    financial_expenses = FloatField(null=True, help_text="财务费用")
    interest_expense_detail = FloatField(null=True, help_text="其中：利息费用（财务费用明细）")
    interest_income_detail = FloatField(null=True, help_text="减：利息收入（财务费用明细，符号已在报表上体现）")

    # ============ 加项：营业利润计算 ============
    other_income = FloatField(null=True, help_text="加：其他收益（2017 版新增，核算政府补助等）")
    investment_income = FloatField(null=True, help_text="投资收益（损失以\"-\"号填列；母公司主要为子公司分红）")
    investment_income_from_associates = FloatField(null=True, help_text="其中：对联营企业和合营企业的投资收益")
    financial_asset_derecognition_income = FloatField(null=True, help_text="以摊余成本计量的金融资产终止确认收益（2019 版新增）")
    exchange_gains = FloatField(null=True, help_text="汇兑收益（损失以\"-\"号填列，金融企业专用）")
    net_hedge_gain = FloatField(null=True, help_text="净敞口套期收益（2019 版新增）")
    fair_value_change_income = FloatField(null=True, help_text="公允价值变动收益（损失以\"-\"号填列）")
    credit_impairment_loss = FloatField(null=True, help_text="信用减值损失（损失以\"-\"号填列，2019 版新增）")
    asset_impairment_loss = FloatField(null=True, help_text="资产减值损失（损失以\"-\"号填列，2019 版由减项改为加项）")
    asset_disposal_income = FloatField(null=True, help_text="资产处置收益（损失以\"-\"号填列，2017 版新增）")
    operating_profit = FloatField(null=True, help_text="二、营业利润（亏损以\"-\"号填列）")

    # ============ 加减：营业外收支 ============
    non_operating_income = FloatField(null=True, help_text="加：营业外收入")
    non_operating_income_from_asset_disposal = FloatField(null=True, help_text="其中：非流动资产处置利得（2017 版新增）")
    non_operating_expenses = FloatField(null=True, help_text="减：营业外支出")
    non_operating_expenses_from_asset_disposal = FloatField(null=True, help_text="其中：非流动资产处置损失（2017 版新增）")
    total_profit = FloatField(null=True, help_text="三、利润总额（亏损总额以\"-\"号填列）")

    # ============ 所得税与净利润 ============
    income_tax_expense = FloatField(null=True, help_text="减：所得税费用")
    net_profit = FloatField(null=True, help_text="四、净利润（净亏损以\"-\"号填列）")
    continuing_operation_net_profit = FloatField(null=True, help_text="（一）持续经营净利润")
    discontinued_operation_net_profit = FloatField(null=True, help_text="（二）终止经营净利润")

    # ============ 五、其他综合收益与综合收益 ============
    # 注：母公司报表不区分「归属母公司/少数股东」，不分小计行
    other_comprehensive_income_after_tax = FloatField(null=True, help_text="五、其他综合收益的税后净额")
    oci_not_recognized_in_profit = FloatField(null=True, help_text="（一）不能重分类进损益的其他综合收益")
    defined_benefit_plan_change = FloatField(null=True, help_text="1.重新计量设定受益计划变动额")
    equity_method_oci_not_transfer = FloatField(null=True, help_text="2.权益法下不能转损益的其他综合收益")
    other_equity_instrument_fv_change = FloatField(null=True, help_text="3.其他权益工具投资公允价值变动")
    entity_credit_risk_fv_change = FloatField(null=True, help_text="4.企业自身信用风险公允价值变动")
    oci_unrecognized_other = FloatField(null=True, help_text="5.其他（不能重分类）")
    oci_recognized_in_profit = FloatField(null=True, help_text="（二）将重分类进损益的其他综合收益")
    equity_method_oci_transfer = FloatField(null=True, help_text="1.权益法下可转损益的其他综合收益")
    other_debt_investment_fv_change = FloatField(null=True, help_text="2.其他债权投资公允价值变动")
    financial_asset_reclassification_oci = FloatField(null=True, help_text="3.金融资产重分类计入其他综合收益的金额")
    other_debt_investment_impairment = FloatField(null=True, help_text="4.其他债权投资信用减值准备")
    cash_flow_hedge_reserve = FloatField(null=True, help_text="5.现金流量套期储备")
    foreign_currency_translation = FloatField(null=True, help_text="6.外币财务报表折算差额")
    other_oci = FloatField(null=True, help_text="7.其他（将重分类）")
    total_comprehensive_income = FloatField(null=True, help_text="六、综合收益总额")

    # ============ 七、每股收益 ============
    basic_eps = FloatField(null=True, help_text="（一）基本每股收益（元/股）")
    diluted_eps = FloatField(null=True, help_text="（二）稀释每股收益（元/股）")

    # 时间戳字段(自动维护)
    created_at = DateTimeField(default=datetime.now)
    updated_at = DateTimeField(default=datetime.now)

    class Meta:
        database = db
        table_name = 'parent_company_income_statement'
        indexes = ((('stock_code', 'report_year', 'report_period'), True),)


class ConsolidatedCashFlowStatement(Model):
    """
    合并现金流量表 ORM 模型
    用于存储合并现金流量表的所有财务指标
    """
    id = AutoField(primary_key=True)
    company_name = CharField(max_length=255, null=False, index=True)
    stock_code = CharField(max_length=20, null=False, index=True)
    report_year = IntegerField(null=False, index=True)
    report_period = CharField(max_length=10, null=False, index=True)

    # ============ 一、经营活动产生的现金流量 ============
    # --- 经营活动现金流入 ---
    cash_from_sales = FloatField(null=True, help_text="销售商品、提供劳务收到的现金")
    deposit_from_customers = FloatField(null=True, help_text="客户存款和同业存放款项净增加额（金融企业专用）")
    borrowing_from_central_bank = FloatField(null=True, help_text="向中央银行借款净增加额（金融企业专用）")
    borrowing_from_financial_institutions = FloatField(null=True, help_text="向其他金融机构拆入资金净增加额（金融企业专用）")
    premium_from_insurance = FloatField(null=True, help_text="收到原保险合同保费取得的现金（保险企业专用）")
    net_cash_from_reinsurance = FloatField(null=True, help_text="收到再保业务现金净额（保险企业专用）")
    policyholder_deposits = FloatField(null=True, help_text="保户储金及投资款净增加额（保险企业专用）")
    interest_and_commission_received = FloatField(null=True, help_text="收取利息、手续费及佣金的现金（金融/保险企业专用）")
    borrowed_funds = FloatField(null=True, help_text="拆入资金净增加额（金融企业专用）")
    repurchase_agreement_funds = FloatField(null=True, help_text="回购业务资金净增加额（金融企业专用）")
    net_cash_from_securities_trading = FloatField(null=True, help_text="代理买卖证券收到的现金净额（证券企业专用）")
    tax_refund = FloatField(null=True, help_text="收到的税费返还")
    other_cash_from_operations = FloatField(null=True, help_text="收到其他与经营活动有关的现金")
    operating_cash_inflows = FloatField(null=True, help_text="经营活动现金流入小计")
    # --- 经营活动现金流出 ---
    cash_for_goods = FloatField(null=True, help_text="购买商品、接受劳务支付的现金")
    loans_to_customers = FloatField(null=True, help_text="客户贷款及垫款净增加额（金融企业专用）")
    deposits_with_central_bank = FloatField(null=True, help_text="存放中央银行和同业款项净增加额（金融企业专用）")
    cash_for_claims = FloatField(null=True, help_text="支付原保险合同赔付款项的现金（保险企业专用）")
    lending_funds = FloatField(null=True, help_text="拆出资金净增加额（金融企业专用）")
    interest_and_commission_paid = FloatField(null=True, help_text="支付利息、手续费及佣金的现金（金融/保险企业专用）")
    policyholder_dividend_paid = FloatField(null=True, help_text="支付保单红利的现金（保险企业专用）")
    cash_to_employees = FloatField(null=True, help_text="支付给职工及为职工支付的现金")
    taxes_paid = FloatField(null=True, help_text="支付的各项税费")
    other_cash_for_operations = FloatField(null=True, help_text="支付其他与经营活动有关的现金")
    operating_cash_outflows = FloatField(null=True, help_text="经营活动现金流出小计")
    net_cash_from_operations = FloatField(null=True, help_text="经营活动产生的现金流量净额")

    # ============ 二、投资活动产生的现金流量 ============
    # --- 投资活动现金流入 ---
    cash_from_investment_disposal = FloatField(null=True, help_text="收回投资收到的现金")
    investment_income_received = FloatField(null=True, help_text="取得投资收益收到的现金")
    cash_from_fixed_asset_disposal = FloatField(null=True, help_text="处置固定资产、无形资产和其他长期资产收回的现金净额")
    cash_from_subsidiary_disposal = FloatField(null=True, help_text="处置子公司及其他营业单位收到的现金净额")
    other_cash_from_investing = FloatField(null=True, help_text="收到其他与投资活动有关的现金")
    investing_cash_inflows = FloatField(null=True, help_text="投资活动现金流入小计")
    # --- 投资活动现金流出 ---
    cash_for_fixed_assets = FloatField(null=True, help_text="购建固定资产、无形资产和其他长期资产支付的现金")
    cash_for_investments = FloatField(null=True, help_text="投资支付的现金")
    pledged_loans = FloatField(null=True, help_text="质押贷款净增加额（金融企业专用）")
    cash_for_subsidiary_acquisition = FloatField(null=True, help_text="取得子公司及其他营业单位支付的现金净额")
    other_cash_for_investing = FloatField(null=True, help_text="支付其他与投资活动有关的现金")
    investing_cash_outflows = FloatField(null=True, help_text="投资活动现金流出小计")
    net_cash_from_investing = FloatField(null=True, help_text="投资活动产生的现金流量净额")

    # ============ 三、筹资活动产生的现金流量 ============
    # --- 筹资活动现金流入 ---
    cash_from_capital_contribution = FloatField(null=True, help_text="吸收投资收到的现金")
    capital_contribution_from_minority = FloatField(null=True, help_text="其中：子公司吸收少数股东投资收到的现金")
    cash_from_borrowing = FloatField(null=True, help_text="取得借款收到的现金")
    other_cash_from_financing = FloatField(null=True, help_text="收到其他与筹资活动有关的现金")
    financing_cash_inflows = FloatField(null=True, help_text="筹资活动现金流入小计")
    # --- 筹资活动现金流出 ---
    cash_for_debt_repayment = FloatField(null=True, help_text="偿还债务支付的现金")
    cash_for_dividend_and_interest = FloatField(null=True, help_text="分配股利、利润或偿付利息支付的现金")
    dividend_to_minority = FloatField(null=True, help_text="其中：子公司支付给少数股东的股利、利润")
    other_cash_for_financing = FloatField(null=True, help_text="支付其他与筹资活动有关的现金")
    financing_cash_outflows = FloatField(null=True, help_text="筹资活动现金流出小计")
    net_cash_from_financing = FloatField(null=True, help_text="筹资活动产生的现金流量净额")

    # ============ 四、汇率变动及现金净增加额 ============
    exchange_rate_effect = FloatField(null=True, help_text="四、汇率变动对现金及现金等价物的影响")
    net_increase_in_cash = FloatField(null=True, help_text="五、现金及现金等价物净增加额")
    beginning_cash = FloatField(null=True, help_text="加：期初现金及现金等价物余额")
    ending_cash = FloatField(null=True, help_text="六、期末现金及现金等价物余额")

    # 时间戳字段(自动维护)
    created_at = DateTimeField(default=datetime.now)
    updated_at = DateTimeField(default=datetime.now)

    class Meta:
        database = db
        table_name = 'consolidated_cash_flow_statement'
        indexes = ((('stock_code', 'report_year', 'report_period'), True),)


class ParentCompanyCashFlowStatement(Model):
    """
    母公司现金流量表 ORM 模型（单一法人视角）
    用于存储母公司现金流量表的所有财务指标。

    与合并现金流量表的关键差异：
    - 不抵消集团内部资金往来
    - 「取得投资收益收到的现金」主要为子公司宣告分派的现金股利
    - 不存在「其中：子公司吸收少数股东投资收到的现金」
    - 不存在「其中：子公司支付给少数股东的股利、利润」
    """
    id = AutoField(primary_key=True)
    company_name = CharField(max_length=255, null=False, index=True)
    stock_code = CharField(max_length=20, null=False, index=True)
    report_year = IntegerField(null=False, index=True)
    report_period = CharField(max_length=10, null=False, index=True)

    # ============ 一、经营活动产生的现金流量 ============
    # --- 经营活动现金流入 ---
    cash_from_sales = FloatField(null=True, help_text="销售商品、提供劳务收到的现金（母公司自身销售）")
    tax_refund = FloatField(null=True, help_text="收到的税费返还")
    other_cash_from_operations = FloatField(null=True, help_text="收到其他与经营活动有关的现金")
    operating_cash_inflows = FloatField(null=True, help_text="经营活动现金流入小计")
    # --- 经营活动现金流出 ---
    cash_for_goods = FloatField(null=True, help_text="购买商品、接受劳务支付的现金")
    cash_to_employees = FloatField(null=True, help_text="支付给职工及为职工支付的现金")
    taxes_paid = FloatField(null=True, help_text="支付的各项税费")
    other_cash_for_operations = FloatField(null=True, help_text="支付其他与经营活动有关的现金")
    operating_cash_outflows = FloatField(null=True, help_text="经营活动现金流出小计")
    net_cash_from_operations = FloatField(null=True, help_text="经营活动产生的现金流量净额")

    # ============ 二、投资活动产生的现金流量 ============
    # --- 投资活动现金流入 ---
    cash_from_investment_disposal = FloatField(null=True, help_text="收回投资收到的现金")
    investment_income_received = FloatField(null=True, help_text="取得投资收益收到的现金（母公司报表核心：主要为子公司宣告分派的现金股利）")
    cash_from_fixed_asset_disposal = FloatField(null=True, help_text="处置固定资产、无形资产和其他长期资产收回的现金净额")
    cash_from_subsidiary_disposal = FloatField(null=True, help_text="处置子公司及其他营业单位收到的现金净额（母公司处置子公司股权）")
    other_cash_from_investing = FloatField(null=True, help_text="收到其他与投资活动有关的现金（含集团内部资金往来收回）")
    investing_cash_inflows = FloatField(null=True, help_text="投资活动现金流入小计")
    # --- 投资活动现金流出 ---
    cash_for_fixed_assets = FloatField(null=True, help_text="购建固定资产、无形资产和其他长期资产支付的现金")
    cash_for_investments = FloatField(null=True, help_text="投资支付的现金（含对子公司增资）")
    cash_for_subsidiary_acquisition = FloatField(null=True, help_text="取得子公司及其他营业单位支付的现金净额（母公司取得子公司股权）")
    other_cash_for_investing = FloatField(null=True, help_text="支付其他与投资活动有关的现金（含借出的集团内部资金）")
    investing_cash_outflows = FloatField(null=True, help_text="投资活动现金流出小计")
    net_cash_from_investing = FloatField(null=True, help_text="投资活动产生的现金流量净额")

    # ============ 三、筹资活动产生的现金流量 ============
    # 注：母公司报表无「其中：子公司吸收少数股东投资收到的现金」「其中：子公司支付给少数股东的股利、利润」
    # --- 筹资活动现金流入 ---
    cash_from_capital_contribution = FloatField(null=True, help_text="吸收投资收到的现金（母公司增发/配股）")
    cash_from_borrowing = FloatField(null=True, help_text="取得借款收到的现金")
    other_cash_from_financing = FloatField(null=True, help_text="收到其他与筹资活动有关的现金")
    financing_cash_inflows = FloatField(null=True, help_text="筹资活动现金流入小计")
    # --- 筹资活动现金流出 ---
    cash_for_debt_repayment = FloatField(null=True, help_text="偿还债务支付的现金")
    cash_for_dividend_and_interest = FloatField(null=True, help_text="分配股利、利润或偿付利息支付的现金（母公司向自身股东分红）")
    other_cash_for_financing = FloatField(null=True, help_text="支付其他与筹资活动有关的现金")
    financing_cash_outflows = FloatField(null=True, help_text="筹资活动现金流出小计")
    net_cash_from_financing = FloatField(null=True, help_text="筹资活动产生的现金流量净额")

    # ============ 四、汇率变动及现金净增加额 ============
    exchange_rate_effect = FloatField(null=True, help_text="四、汇率变动对现金及现金等价物的影响")
    net_increase_in_cash = FloatField(null=True, help_text="五、现金及现金等价物净增加额")
    beginning_cash = FloatField(null=True, help_text="加：期初现金及现金等价物余额")
    ending_cash = FloatField(null=True, help_text="六、期末现金及现金等价物余额")

    # 时间戳字段(自动维护)
    created_at = DateTimeField(default=datetime.now)
    updated_at = DateTimeField(default=datetime.now)

    class Meta:
        database = db
        table_name = 'parent_company_cash_flow_statement'
        indexes = ((('stock_code', 'report_year', 'report_period'), True),)


class QuarterlyFinancialMetrics(Model):
    """
    季度主要财务指标 ORM 模型

    存季报/半年报「主要会计数据和财务指标」矩阵的**当前期**数值。

    scope 语义（与 report_period 共同决定数据窗口）：
      - 'CURRENT' → 报表的「本报告期」列。Q1→1-3月、H1→1-6月、
        Q3→**7-9月**（三季报的「本报告期」是单三季度！）。
      - 'YTD'    → 报表的「年初至报告期末」列。仅三季报有此列，
        Q3→1-9月。

    上年同期列**不入库** —— 它就是上一年的同一行，跨 report_year
    join 即可，避免两处口径打架。

    注意：单位混合。金额类字段为「人民币元」；EPS 为「元/股」；
    weighted_roe 为百分数（如 6.81 表示 6.81%），沿用 PDF 原值。
    """
    id = AutoField(primary_key=True)
    company_name = CharField(max_length=255, null=False, index=True)
    stock_code = CharField(max_length=20, null=False, index=True)
    report_year = IntegerField(null=False, index=True)
    report_period = CharField(max_length=10, null=False, index=True)
    scope = CharField(max_length=10, null=False, index=True)  # 'CURRENT' | 'YTD'

    # ============ 期间流量指标 ============
    operating_revenue = FloatField(null=True, help_text="营业收入")
    total_profit = FloatField(null=True, help_text="利润总额")
    net_profit_attributable_to_parent = FloatField(null=True, help_text="归属于上市公司股东的净利润")
    net_profit_deducted_non_recurring = FloatField(null=True, help_text="归属于上市公司股东的扣除非经常性损益的净利润")
    net_cash_from_operations = FloatField(null=True, help_text="经营活动产生的现金流量净额")
    basic_eps = FloatField(null=True, help_text="基本每股收益（元/股）")
    diluted_eps = FloatField(null=True, help_text="稀释每股收益（元/股）")
    weighted_roe = FloatField(null=True, help_text="加权平均净资产收益率（%）")

    # ============ 期末时点指标 ============
    total_assets = FloatField(null=True, help_text="总资产")
    total_equity_attributable_to_parent = FloatField(null=True, help_text="归属于上市公司股东的所有者权益")

    # 时间戳字段(自动维护)
    created_at = DateTimeField(default=datetime.now)
    updated_at = DateTimeField(default=datetime.now)

    class Meta:
        database = db
        table_name = 'quarterly_financial_metrics'
        indexes = ((('stock_code', 'report_year', 'report_period', 'scope'), True),)


class ShareStructure(Model):
    """
    股份结构 ORM 模型
    用于记录股份变动情况表中变动后的最新股份情况
    """
    id = AutoField(primary_key=True)
    company_name = CharField(max_length=255, null=False, index=True)
    stock_code = CharField(max_length=20, null=False, index=True)
    report_year = IntegerField(null=False, index=True)
    report_period = CharField(max_length=10, null=False, index=True)

    # 有限售条件股份（变动后）
    restricted_shares = FloatField(null=True, help_text="有限售条件股份数量")
    restricted_shares_ratio = FloatField(null=True, help_text="有限售条件股份比例(%)")
    
    # 有限售条件股份 - 细分
    state_shares = FloatField(null=True, help_text="国家持股数量")
    state_shares_ratio = FloatField(null=True, help_text="国家持股比例(%)")
    state_owned_legal_person_shares = FloatField(null=True, help_text="国有法人持股数量")
    state_owned_legal_person_shares_ratio = FloatField(null=True, help_text="国有法人持股比例(%)")
    other_domestic_shares = FloatField(null=True, help_text="其他内资持股数量")
    other_domestic_shares_ratio = FloatField(null=True, help_text="其他内资持股比例(%)")
    domestic_non_state_owned_legal_person_shares = FloatField(null=True, help_text="境内非国有法人持股数量")
    domestic_non_state_owned_legal_person_shares_ratio = FloatField(null=True, help_text="境内非国有法人持股比例(%)")
    domestic_natural_person_shares = FloatField(null=True, help_text="境内自然人持股数量")
    domestic_natural_person_shares_ratio = FloatField(null=True, help_text="境内自然人持股比例(%)")
    foreign_shares = FloatField(null=True, help_text="外资持股数量")
    foreign_shares_ratio = FloatField(null=True, help_text="外资持股比例(%)")
    foreign_legal_person_shares = FloatField(null=True, help_text="境外法人持股数量")
    foreign_legal_person_shares_ratio = FloatField(null=True, help_text="境外法人持股比例(%)")
    foreign_natural_person_shares = FloatField(null=True, help_text="境外自然人持股数量")
    foreign_natural_person_shares_ratio = FloatField(null=True, help_text="境外自然人持股比例(%)")
    
    # 无限售条件流通股份（变动后）
    unrestricted_shares = FloatField(null=True, help_text="无限售条件流通股份数量")
    unrestricted_shares_ratio = FloatField(null=True, help_text="无限售条件流通股份比例(%)")
    
    # 无限售条件流通股份 - 细分
    rmb_common_shares = FloatField(null=True, help_text="人民币普通股数量")
    rmb_common_shares_ratio = FloatField(null=True, help_text="人民币普通股比例(%)")
    domestic_listed_foreign_shares = FloatField(null=True, help_text="境内上市的外资股数量")
    domestic_listed_foreign_shares_ratio = FloatField(null=True, help_text="境内上市的外资股比例(%)")
    foreign_listed_foreign_shares = FloatField(null=True, help_text="境外上市的外资股数量")
    foreign_listed_foreign_shares_ratio = FloatField(null=True, help_text="境外上市的外资股比例(%)")
    other_shares = FloatField(null=True, help_text="其他股份数量")
    other_shares_ratio = FloatField(null=True, help_text="其他股份比例(%)")
    
    # 股份总数（变动后）
    total_shares = FloatField(null=True, help_text="股份总数")
    total_shares_ratio = FloatField(null=True, help_text="股份总数比例(%)")

    # 时间戳字段(自动维护)
    created_at = DateTimeField(default=datetime.now)
    updated_at = DateTimeField(default=datetime.now)

    class Meta:
        database = db
        table_name = 'share_structure'
        indexes = ((('stock_code', 'report_year', 'report_period'), True),)


class CapitalChangeEvent(Model):
    """
    股本变动事件流 ORM 模型
    统一记录分红 / 送股 / 转增 / 配股 / 增发 等导致股本或股东权益变动的事件。
    数据来源：东方财富 stock_history_dividend_detail + 巨潮 stock_dividend_cninfo。
    """
    id = AutoField(primary_key=True)
    company_name = CharField(max_length=255, null=False, index=True)
    stock_code = CharField(max_length=20, null=False, index=True)
    report_year = IntegerField(null=False, index=True)
    report_period = CharField(max_length=10, null=False)

    event_type = CharField(max_length=32, null=False, index=True)
        # cash_dividend | bonus_share | capitalized_share | allotment | combination
    event_date = DateField(null=False, index=True)
    ex_date = DateField(null=True)
    record_date = DateField(null=True)
    payment_date = DateField(null=True)
    listing_date = DateField(null=True)
    status = CharField(max_length=16, null=True)

    cash_per_10_shares = FloatField(null=True, help_text="每10股派息(元,含税)")
    bonus_shares_per_10 = FloatField(null=True, help_text="每10股送股(股)")
    capitalized_shares_per_10 = FloatField(null=True, help_text="每10股转增(股)")
    allotment_ratio_per_10 = FloatField(null=True, help_text="每10股配股(股)")
    allotment_price = FloatField(null=True, help_text="配股价格(元/股)")
    allotment_shares = FloatField(null=True, help_text="实际配股数量(股)")
    # 该权益分派对应的总股本(股),由公告 PDF 里"股权登记日总股本为 X 股"解析。
    # dividend skill 用它把 (每10股派息 / 10) × total_shares 换算成申报分红总额;
    # 缺失时回退到 share_structure 同年 total_shares。
    total_shares = FloatField(null=True, help_text="该事件对应总股本(股)")
    # 公告直接披露的「现金分红总额」(元)—— 分红率的**权威分子**。
    # 不能用「每10股派息 × 年末总股本」反推:公告的每10股派息是按
    # *参与分配股数*(总股本剔除回购专户后)折算的,与 share_structure 的
    # 年末总股本口径不同,反推会系统性偏大(东阿阿胶 2020-2022 偏大 1.56%)。
    cash_dividend_total = FloatField(null=True, help_text="公告披露的现金分红总额(元)")
    # 分配性质:annual(年度分配) / interim(半年度、中期分配)
    #           / q1 / q2 / q3(一、二、三季度分配,含「前三季度」)。
    #
    # 事件标识采用 (stock_code, event_date, event_type, dividend_kind)。
    # 日期可以区分同类的多笔分配，分配类型可以区分同日的年度和中期分配。
    dividend_kind = CharField(max_length=16, null=True, help_text="分配性质:annual/interim/q1/q2/q3")

    source = CharField(max_length=32, null=False)
    scheme_description = CharField(max_length=512, null=True)
    created_at = DateTimeField(default=datetime.now)  # 记录创建时间
    updated_at = DateTimeField(default=datetime.now)  # 记录更新时间,自动维护

    class Meta:
        database = db
        table_name = 'capital_change_events'
        indexes = (
            (('stock_code', 'report_year', 'event_type'), False),
            (('stock_code', 'event_date'), False),
            (('stock_code', 'event_date', 'event_type', 'dividend_kind'), True),
        )


class CalculationCache(Model):
    """每个报告窗口、计算项仅保留最新一份结果。"""
    id = AutoField(primary_key=True)
    stock_code = CharField(max_length=20)
    report_year = IntegerField()
    report_period = CharField(max_length=10)
    window_years = IntegerField()
    calculation = CharField(max_length=64)
    formula_version = IntegerField()
    input_hash = CharField(max_length=64)
    payload_json = TextField()
    created_at = DateTimeField(default=datetime.now)
    updated_at = DateTimeField(default=datetime.now)

    class Meta:
        database = db
        table_name = "calculation_cache"
        indexes = (
            (("stock_code", "report_year", "report_period", "window_years", "calculation"), True),
        )


class SkillAnalysisResult(Model):
    """各 skill 产出分析结果的统一持久化表。

    设计目的：
    - 不同 skill（dividend / cyclical / fundamental / summary）返回的 dict 结构差异较大，
      用一张统一表 + payload_json 完整保留原始输出，比为每个 skill 建表更简洁。
    - 关键 headine 字段（investment_rating / summary）单独列出来便于 SQL 过滤和聚合。
    - 主索引 (stock_code, skill_name, report_year) 用于典型查询路径。
    """
    id = AutoField(primary_key=True)
    skill_name = CharField(max_length=32, null=False, index=True)
    company_name = CharField(max_length=255, null=True)
    stock_code = CharField(max_length=20, null=True, index=True)
    report_year = IntegerField(null=True, index=True)
    report_period = CharField(max_length=10, null=True)
    investment_rating = CharField(max_length=16, null=True)
    summary = TextField(null=True)
    payload_json = TextField(null=False)
    # LLM 输入上下文（财务数据 + 分析指标 + SKILL.md 指令的 JSON），
    # 便于 SQL 溯源「结论是基于哪些数据得出的」。
    input_context = TextField(null=True)
    created_at = DateTimeField(default=datetime.now)  # 记录创建时间
    updated_at = DateTimeField(default=datetime.now)  # 记录更新时间,自动维护

    class Meta:
        database = db
        table_name = 'skill_analysis_results'
        indexes = (
            (('stock_code', 'skill_name', 'report_year'), False),
        )


class StockDailyPrice(Model):
    """个股日线价格表(OHLCV)。

    设计目的：akshare 行情接口频繁断连(雪球/东财/百度),把一次成功
    抓到的全量历史日线数据持久化到本地,供:
      - dividend skill 取年度/季度价区间
      - 估值倍数分布(PE 历史分位、PB 历史分位)
      - 图表层面的收盘价 / 换手率曲线渲染

    字段极简版:开盘/最高/最低/收盘/成交量五列,够 dividend_skill
    与估值分位计算;再加 source / created_at / updated_at。
    精度:trade_date 是 DATE 类型,准确到年月日;akshare 日线频率
    是「每个交易日」一个数据点,所以一行 = 一个交易日。
    写入策略:fetcher 走 akshare 的 stock_zh_a_hist(全 A 上市以来),
    UNIQUE (stock_code, trade_date) 冲突时 UPSERT,实现增量刷新。
    """
    id = AutoField(primary_key=True)
    stock_code = CharField(max_length=20, null=False, index=True)
    trade_date = DateField(null=False, index=True)

    open_price = FloatField(null=True, help_text="开盘价(元)")
    high_price = FloatField(null=True, help_text="最高价(元)")
    low_price = FloatField(null=True, help_text="最低价(元)")
    close_price = FloatField(null=True, help_text="收盘价(元)")
    volume = FloatField(null=True, help_text="成交量(手)")

    source = CharField(max_length=32, null=False)
    created_at = DateTimeField(default=datetime.now)
    updated_at = DateTimeField(default=datetime.now)

    class Meta:
        database = db
        table_name = 'stock_daily_price'
        indexes = (
            (('stock_code', 'trade_date'), True),  # UNIQUE
            (('stock_code', 'created_at'), False),
        )


class StockMarketSnapshot(Model):
    """行情估值快照表。

    设计目的：akshare 行情接口（雪球 stock_individual_basic_info_xq、
    东财 stock_zh_a_hist、百度 stock_zh_valuation_baidu）在 2026-09 频繁断连
    (KeyError: 'data' / RemoteDisconnected)，导致 skill 端 market_data
    全为 None、prompt 残缺。把每次成功抓到的「最新一个交易日」的
    收盘价 / PE / PB / 总市值 落到本地，让 skill 在外网挂掉时仍然能从
    表里读到最近一次缓存的估值。

    字段：
    - snapshot_date: 这一行数据对应的交易日；同一 stock_code + snapshot_date 唯一。
    - close_price / pe_ratio / pb_ratio / total_market_cap: 全部允许 NULL（来源接口
      可能只返回其中一部分）。
    - source: 哪个接口/脚本写入（akshare_em / akshare_xq / baidu / manual）。

    抓取脚本：`scripts/refresh_stock_market_snapshot.py`。
    """
    id = AutoField(primary_key=True)
    stock_code = CharField(max_length=20, null=False, index=True)
    snapshot_date = DateField(null=False, index=True)

    close_price = FloatField(null=True, help_text="收盘价(元)")
    pe_ratio = FloatField(null=True, help_text="市盈率 TTM")
    pb_ratio = FloatField(null=True, help_text="市净率")
    total_market_cap = FloatField(null=True, help_text="总市值(元)")

    source = CharField(max_length=32, null=False)
    created_at = DateTimeField(default=datetime.now)  # 记录创建时间
    updated_at = DateTimeField(default=datetime.now)  # 记录更新时间,自动维护

    class Meta:
        database = db
        table_name = 'stock_market_snapshot'
        indexes = (
            (('stock_code', 'snapshot_date'), True),  # UNIQUE
            (('stock_code', 'created_at'), False),
        )


class CompanyProfile(Model):
    """公司概况(业务内容)—— 财务报表里没有,必须联网抓。

    设计目的：周期股分析的第一步是「知道这家公司经营什么」——
    神火股份是煤炭 + 电解铝(铝占主营收入 69%),煤炭只占 13%,
    两者受的价格周期完全不同。不带业务信息做周期定位,只能靠猜。

    字段来自三个联网源(互为备份):
    - 巨潮 ``stock_profile_cninfo``: 所属行业 / 主营业务 / 经营范围 / 机构简介
    - 同花顺 ``stock_zyjs_ths``: 主营业务 / 产品类型 / 产品名称 / 经营范围
    - 东财 ``stock_zygc_em``: 主营构成明细(见 CompanyBusinessSegment)

    落库是为了外网挂掉时仍能读到 —— 与 StockMarketSnapshot 同样的考虑
    (akshare 接口在 2026-09~12 频繁断连)。
    """
    id = AutoField(primary_key=True)
    stock_code = CharField(max_length=20, null=False, index=True)
    company_name = CharField(max_length=255, null=True, help_text="公司全称")

    industry = CharField(max_length=128, null=True, help_text="所属行业")
    main_business = TextField(null=True, help_text="主营业务")
    business_scope = TextField(null=True, help_text="经营范围")
    company_intro = TextField(null=True, help_text="机构简介/公司简介")
    product_types = CharField(max_length=512, null=True, help_text="产品类型(同花顺)")
    product_names = CharField(max_length=1024, null=True, help_text="产品名称(同花顺)")

    source = CharField(max_length=64, null=False, help_text="数据来源接口名")
    created_at = DateTimeField(default=datetime.now)  # 记录创建时间
    updated_at = DateTimeField(default=datetime.now)  # 记录更新时间,自动维护

    class Meta:
        database = db
        table_name = 'company_profile'
        indexes = (
            (('stock_code',), True),  # UNIQUE —— 一只股票一行(最新)
        )


class CompanyBusinessSegment(Model):
    """主营构成明细 —— 按产品 / 行业 / 地区拆的收入、占比与毛利率。

    多期存储(按报告期),能看到业务结构的变化:神火电解铝占比从 60% 升到 69%,
    说明周期暴露在变。

    数据源:东财 ``stock_zygc_em``(需带市场前缀,深市 SZ / 沪市 SH)。
    """
    id = AutoField(primary_key=True)
    stock_code = CharField(max_length=20, null=False, index=True)
    report_date = DateField(null=False, index=True, help_text="报告期(取最新一期)")
    segment_type = CharField(
        max_length=32, null=False,
        help_text="分类类型:按产品分类 / 按行业分类 / 按地区分类",
    )
    item_name = CharField(max_length=128, null=False, help_text="主营构成项目名")

    revenue = FloatField(null=True, help_text="主营收入(元)")
    revenue_ratio = FloatField(null=True, help_text="收入比例(0-1)")
    cost = FloatField(null=True, help_text="主营成本(元)")
    cost_ratio = FloatField(null=True, help_text="成本比例(0-1)")
    profit = FloatField(null=True, help_text="主营利润(元)")
    profit_ratio = FloatField(null=True, help_text="利润比例(0-1)")
    gross_margin = FloatField(null=True, help_text="毛利率(0-1)")

    source = CharField(max_length=64, null=False)
    created_at = DateTimeField(default=datetime.now)  # 记录创建时间
    updated_at = DateTimeField(default=datetime.now)  # 记录更新时间,自动维护

    class Meta:
        database = db
        table_name = 'company_business_segment'
        indexes = (
            (('stock_code', 'report_date', 'segment_type', 'item_name'), True),
            (('stock_code', 'report_date'), False),
        )


# --- 2. Pydantic V2 Models (用于结构化输出提取) ---

class MetricItem(BaseModel):
    """
    单条指标的提取定义
    用于LLM结构化输出，包含指标的数值、单位、上下文和页码信息
    """
    value: float = Field(..., description="指标的具体数值")  # 指标的浮点数值
    unit: str = Field(default="元", description="数值单位，如：元、万元、亿元、%")  # 数值的计量单位，默认为"元"
    context: str = Field(..., description="数据所在的原文句子或表格行内容，用于溯源")  # 原始数据的上下文，用于验证和溯源
    page: int = Field(..., description="数据来源的页码")  # 数据在PDF中的页码位置

class FinancialExtractionSchema(BaseModel):
    """
    LLM 结构化提取 Schema
    定义了LLM从财务报告中提取结构化数据的标准格式
    """
    company_name: str = Field(..., description="公司名称")  # 财报所属公司的全名
    report_year: int = Field(..., description="财报所属年份")  # 财报报告的年份
    report_period: ReportPeriod = Field(
        ..., 
        description="财报周期：Q1(一季报), H1(半年报), Q3(三季报), FY(年报)"
    )  # 财报的发布周期，与年份共同确定具体的财务报告期
    
    # 核心财务指标
    operating_revenue: MetricItem = Field(..., description="营业收入")  # 公司主营业务产生的收入总额
    net_profit: MetricItem = Field(..., description="归属于上市公司股东的净利润")  # 扣除所有成本费用和税项后的净利润
    gross_margin: MetricItem = Field(..., description="毛利率")  # 毛利润与营业收入的比率，反映公司盈利能力
    profit_margin: MetricItem = Field(..., description="净利润率")  # 净利润与营业收入的比率，反映公司盈利水平
    roe: MetricItem = Field(..., description="加权平均净资产收益率 (ROE)")  # 净利润与净资产的比率，衡量股东权益的回报率

    @field_validator('gross_margin', 'profit_margin', 'roe', mode='before')
    @classmethod
    def handle_percentage_strings(cls, v):
        """处理 LLM 可能返回的带百分号字符串 (如 "25.5%")，返回新 dict 不原地修改入参。"""
        if isinstance(v, dict) and 'value' in v:
            val = v['value']
            if isinstance(val, str) and '%' in val:
                try:
                    copied = dict(v)
                    copied['value'] = float(val.replace('%', '').strip())
                    copied['unit'] = '%'
                    return copied
                except ValueError:
                    return v
        return v
