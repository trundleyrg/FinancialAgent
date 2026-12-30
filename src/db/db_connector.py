"""
数据库操作逻辑 (支持postgresql和duckdb)
统一使用models.py中的模型定义，提供一致的ORM风格接口
"""
import os
import re
from functools import wraps
from dotenv import load_dotenv

# Pre-compiled regexes used by _normalize_row when parsing Chinese parent-company
# financial statement rows. The first strips punctuation/whitespace; the second
# strips an optional numeric or Chinese ordinal prefix such as "（一）" / "(二十）".
_ROW_PUNCT_RE = re.compile(r"[：:（）()\s\n\-—–－]")
_ROW_PREFIX_RE = re.compile(r"^[（(]?(?:\d+|[一二三四五六七八九十]+)[）)]?[\s、:：]?")

from typing import List, Optional, Dict, Any, Type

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
from peewee import *
import pandas as pd
import duckdb
from datetime import datetime
from contextlib import contextmanager

# 导入所有模型
from src.db.models import (
    FinancialReport, FinancialMetric, ReportPeriod,
    ConsolidatedBalanceSheet, ParentCompanyBalanceSheet,
    ConsolidatedIncomeStatement, ParentCompanyIncomeStatement,
    ConsolidatedCashFlowStatement, ParentCompanyCashFlowStatement,
    ShareStructure, CapitalChangeEvent, SkillAnalysisResult,
    StockMarketSnapshot, StockDailyPrice,
    QuarterlyFinancialMetrics,
    CompanyProfile, CompanyBusinessSegment,
)
from src.config import DEFAULT_DUCKDB_PATH
from src.utils.logger import db_logger
import threading

# 加载环境变量
load_dotenv()

_db_lock = threading.RLock()
_model_binding_lock = threading.RLock()
_DATABASE_MODELS = (
    FinancialReport, FinancialMetric,
    ConsolidatedBalanceSheet, ParentCompanyBalanceSheet,
    ConsolidatedIncomeStatement, ParentCompanyIncomeStatement,
    ConsolidatedCashFlowStatement, ParentCompanyCashFlowStatement,
    ShareStructure, CapitalChangeEvent, QuarterlyFinancialMetrics,
    SkillAnalysisResult, StockDailyPrice, StockMarketSnapshot,
    CompanyProfile, CompanyBusinessSegment,
)


def _using_postgresql_models(method):
    @wraps(method)
    def bound(self, *args, **kwargs):
        if self.database_type != "postgresql":
            return method(self, *args, **kwargs)
        # Peewee 的模型绑定是全局状态，操作期间绑定到当前连接并在退出时恢复。
        with _model_binding_lock, self.engine.bind_ctx(_DATABASE_MODELS):
            return method(self, *args, **kwargs)

    return bound


def _database_settings(database_type, database_url):
    backend = (database_type or os.getenv("DATABASE") or "duckdb").strip().lower()
    if backend == "duckdb":
        return backend, str(database_url or os.getenv("DUCKDB_DB_PATH") or DEFAULT_DUCKDB_PATH)
    if backend == "postgresql":
        url = database_url or os.getenv("POSTGRES_DB_URL")
        if not url:
            raise ValueError("环境变量 POSTGRES_DB_URL 未设置")
        return backend, url
    raise ValueError(f"不支持的数据库类型: {backend}")


# ──────────────────────────────────────────────────────────────────────────────
# 时间戳自动维护工具(模块级纯函数)
# ──────────────────────────────────────────────────────────────────────────────

def _auto_fill_timestamps_on_insert(
    model_class: Type[Model], data: Dict[str, Any],
) -> Dict[str, Any]:
    """INSERT 前自动维护 created_at / updated_at(若 caller 未传)。"""
    fields = model_class._meta.fields
    if "created_at" not in data and "created_at" in fields:
        data["created_at"] = datetime.now()
    if "updated_at" not in data and "updated_at" in fields:
        data["updated_at"] = datetime.now()
    return data


def _auto_fill_timestamps_on_update(
    model_class: Type[Model], updates: Dict[str, Any],
) -> Dict[str, Any]:
    """UPDATE 前自动维护 updated_at(若 caller 未传)。"""
    fields = model_class._meta.fields
    if "updated_at" not in updates and "updated_at" in fields:
        updates["updated_at"] = datetime.now()
    return updates


class DuckDBModelAdapter:
    """
    DuckDB模型适配器
    将Peewee模型操作转换为DuckDB SQL操作
    """

    def __init__(self, conn: duckdb.DuckDBPyConnection):
        self.conn = conn

    def _get_table_name(self, model_class: Type[Model]) -> str:
        """获取模型对应的表名"""
        return model_class._meta.table_name
    
    def _get_fields(self, model_class: Type[Model]) -> Dict[str, Field]:
        """获取模型的所有字段"""
        return model_class._meta.fields
    
    def _model_to_dict(self, model_instance: Model) -> Dict[str, Any]:
        """将模型实例转换为字典"""
        data = {}
        for field_name, field in model_instance._meta.fields.items():
            if field_name == 'id' and getattr(model_instance, field_name) is None:
                continue  # 跳过自增id
            
            # 处理外键字段 - 获取原始值而不是关联对象
            if isinstance(field, ForeignKeyField):
                # 获取外键的原始值（如 report_id）
                fk_value = getattr(model_instance, field.column_name, None)
                if fk_value is not None:
                    data[field.column_name] = fk_value
            else:
                value = getattr(model_instance, field_name)
                if value is not None:
                    data[field_name] = value
        return data
    
    def create(self, model_instance: Model) -> int:
        """创建记录,返回 id。

        自动维护 created_at / updated_at:若 model_instance 上未指定,补为 now()。
        """
        table_name = self._get_table_name(type(model_instance))
        data = self._model_to_dict(model_instance)

        if not data:
            raise ValueError("没有数据要插入")

        # 自动时间戳:caller 可显式传值覆盖,默认填 now()
        _auto_fill_timestamps_on_insert(type(model_instance), data)

        columns = list(data.keys())
        placeholders = ['?' for _ in columns]
        values = list(data.values())

        sql = f"INSERT INTO {table_name} ({', '.join(columns)}) VALUES ({', '.join(placeholders)}) RETURNING id"
        result = self.conn.execute(sql, values)
        return result.fetchone()[0]

    def insert(
        self, model_class: Type[Model], data: Dict[str, Any],
    ) -> int:
        """按 dict 插入一行,返回新行 id。

        自动维护 created_at / updated_at(caller 未传则填 now())。
        这是 *_by_id 类以外的轻量入口,适合 dict 已构造好、不走 ORM 字段名映射的场景。

        Args:
            model_class: Peewee Model 类(决定表名 + 时间戳字段是否存在)
            data: 待插入的列值 dict;**会被修改**(注入 created_at / updated_at)

        Returns:
            新行的 id(int)。出错抛出。
        """
        table_name = model_class._meta.table_name
        valid_columns = set(model_class._meta.fields.keys())
        for col in data.keys():
            if col not in valid_columns:
                raise ValueError(f"未知列名: {col}")
        _auto_fill_timestamps_on_insert(model_class, data)
        columns = list(data.keys())
        placeholders = ['?'] * len(columns)
        sql = (
            f"INSERT INTO {table_name} ({', '.join(columns)}) "
            f"VALUES ({', '.join(placeholders)}) RETURNING id"
        )
        cur = self.conn.execute(sql, list(data.values()))
        row = cur.fetchone()
        if row is None:
            raise RuntimeError(
                f"insert {table_name}: RETURNING 无结果"
            )
        return int(row[0])
    
    def get_by_id(self, model_class: Type[Model], record_id: int) -> Optional[Dict[str, Any]]:
        """根据id获取记录"""
        table_name = self._get_table_name(model_class)
        sql = f"SELECT * FROM {table_name} WHERE id = ?"
        cur = self.conn.execute(sql, [record_id])
        result = cur.fetchone()
        
        if result is None:
            return None
        
        columns = [desc[0] for desc in cur.description]
        return dict(zip(columns, result))
    
    def filter(self, model_class: Type[Model], **kwargs) -> List[Dict[str, Any]]:
        """根据条件筛选记录"""
        table_name = self._get_table_name(model_class)
        
        if not kwargs:
            sql = f"SELECT * FROM {table_name}"
            cur = self.conn.execute(sql)
            result = cur.fetchall()
            if not result:
                return []
            columns = [desc[0] for desc in cur.description]
            return [dict(zip(columns, row)) for row in result]
        
        valid_columns = set(model_class._meta.fields.keys())
        conditions = []
        values = []
        for key, value in kwargs.items():
            if key not in valid_columns:
                raise ValueError(f"未知列名: {key}")
            conditions.append(f"{model_class._meta.fields[key].column_name} IS NOT DISTINCT FROM ?")
            values.append(value)
        
        sql = f"SELECT * FROM {table_name} WHERE {' AND '.join(conditions)}"
        cur = self.conn.execute(sql, values)
        result = cur.fetchall()
        
        if not result:
            return []
        
        columns = [desc[0] for desc in cur.description]
        return [dict(zip(columns, row)) for row in result]
    
    def update(self, model_class: Type[Model], record_id: int, **kwargs) -> bool:
        """更新记录"""
        table_name = self._get_table_name(model_class)

        if not kwargs:
            return False

        valid_columns = set(model_class._meta.fields.keys())
        # 自动维护 updated_at:把 kwargs 当作 updates dict
        kwargs = _auto_fill_timestamps_on_update(model_class, dict(kwargs))

        set_clauses = []
        values = []
        for key, value in kwargs.items():
            if key not in valid_columns:
                raise ValueError(f"未知列名: {key}")
            set_clauses.append(f"{key} = ?")
            values.append(value)
        values.append(record_id)

        sql = f"UPDATE {table_name} SET {', '.join(set_clauses)} WHERE id = ?"
        self.conn.execute(sql, values)
        return True
    
    def delete(self, model_class: Type[Model], record_id: int) -> bool:
        """删除记录"""
        table_name = self._get_table_name(model_class)
        sql = f"DELETE FROM {table_name} WHERE id = ?"
        self.conn.execute(sql, [record_id])
        return True

    def update_records(
        self, model_class: Type[Model], updates: Dict[str, Any], **kwargs: Any,
    ) -> int:
        """按 kwargs 过滤批量更新记录。返回受影响的行数。

        自动维护 updated_at:caller 未传则填 now()。caller 显式传值尊重。

        DuckDB 的 rowcount 在 UPDATE/DELETE 上不可靠(部分版本恒为 -1),
        因此借助 RETURNING 收集受影响行的 id 来精确计数。

        SQL 安全:updates 与 kwargs 的所有 key 都必须命中模型字段白名单,
        避免外部传入恶意 key 拼接成注入。
        """
        if not updates:
            return 0
        if not kwargs:
            raise ValueError(
                "update_records 需要至少一个过滤条件,避免误更新整张表",
            )
        # 自动时间戳:每次 UPDATE 都刷新 updated_at
        _auto_fill_timestamps_on_update(model_class, updates)
        valid_columns = set(model_class._meta.fields.keys())
        for k in updates.keys():
            if k not in valid_columns:
                raise ValueError(f"未知列名: {k}")
        for k in kwargs.keys():
            if k not in valid_columns:
                raise ValueError(f"未知列名: {k}")
        table_name = self._get_table_name(model_class)
        set_clauses = [f"{k} = ?" for k in updates.keys()]
        values: List[Any] = list(updates.values())
        where_clauses: List[str] = []
        for key, value in kwargs.items():
            where_clauses.append(f"{key} IS NOT DISTINCT FROM ?")
            values.append(value)
        sql = (
            f"UPDATE {table_name} SET {', '.join(set_clauses)} "
            f"WHERE {' AND '.join(where_clauses)} RETURNING id"
        )
        rows = self.conn.execute(sql, values).fetchall()
        return len(rows)

    def delete_records(self, model_class: Type[Model], **kwargs: Any) -> int:
        """按 kwargs 过滤批量删除记录。返回受影响的行数。

        SQL 安全：kwargs 的所有 key 都必须命中模型字段白名单。
        """
        table_name = self._get_table_name(model_class)
        if not kwargs:
            raise ValueError("delete_records 需要至少一个过滤条件，避免误删整张表")
        valid_columns = set(model_class._meta.fields.keys())
        for k in kwargs.keys():
            if k not in valid_columns:
                raise ValueError(f"未知列名: {k}")
        where_clauses: List[str] = []
        values: List[Any] = []
        for key, value in kwargs.items():
            where_clauses.append(f"{key} = ?")
            values.append(value)
        sql = (
            f"DELETE FROM {table_name} WHERE {' AND '.join(where_clauses)} "
            f"RETURNING id"
        )
        rows = self.conn.execute(sql, values).fetchall()
        return len(rows)


def _is_lock_conflict(exc: Exception) -> bool:
    """判断异常是否为 DuckDB 的**并发/占用冲突**(而非文件损坏)。

    DuckDB 是单写者锁的文件数据库,并发访问时后到的进程会拿到:

        IO Error: Could not set lock on file "...":
        Conflicting lock is held in ... (PID 12345) by user ...

    这时文件**完全正常**,只是被别的进程占着。此前 _init_duckdb 把所有
    连接异常都当"文件损坏"→ 删库重建,导致任何并发访问都会静默清空
    数据库(实测丢过一整轮 pipeline 写入的财报数据,而 pipeline 仍 exit 0)。

    还有第二种「文件完好但打不开」的情形 —— **同一文件被不同配置打开**:

        Connection Error: Can't open a connection to same database file
        with a different configuration than existing connections

    例如另一个进程正以 read_only 打开它,本进程以读写打开 → 配置冲突。
    这同样**不是损坏**,同样不能删库(实测:只读探查一次就把库里
    整个财报/分红数据全部清空)。一并按占用冲突处理。

    判据:异常信息里出现下列任一表述即视为「文件被占」,一律不删库:
      - 锁相关:conflicting lock / could not set lock / lock is held ...
      - 配置冲突:different configuration
    """
    msg = str(exc).lower()
    if "different configuration" in msg:
        return True   # 同一文件被不同配置(读写 vs 只读)打开 —— 文件完好
    if "lock" not in msg:
        return False
    # 明确提到冲突 / 无法加锁才算锁冲突
    return any(
        kw in msg
        for kw in ("conflicting lock", "could not set lock", "lock is held",
                   "already open", "database is locked")
    )


class DatabaseConnector:
    """数据库连接器，提供增删查改操作，支持 PostgreSQL 和 DuckDB"""

    def __init__(self, database_type: str = None, database_url: str = None):
        """
        初始化数据库连接
        :param database_type: 数据库类型 ('postgresql' 或 'duckdb')，如果为 None，则从环境变量读取
        :param database_url: 数据库连接字符串，如果为 None，则根据数据库类型使用默认值
        """
        database_type, database_url = _database_settings(database_type, database_url)

        self.database_type = database_type
        self._duckdb_conn = None
        self._duckdb_adapter = None

        # 根据数据库类型创建对应的引擎
        if database_type == "postgresql":
            self._init_postgresql(database_url)
        elif database_type == "duckdb":
            self._init_duckdb(database_url)
        else:
            raise ValueError(f"不支持的数据库类型: {database_type}. 支持的类型: 'postgresql', 'duckdb'")

    def _init_postgresql(self, database_url: str = None):
        """初始化PostgreSQL连接"""
        from playhouse.db_url import connect

        self.engine = connect(database_url)
        self._register_timestamp_signals()

    @property
    def sql(self):
        """Execute parameterized application SQL on the configured backend."""
        return self

    def execute(self, statement: str, params=None):
        if self.database_type == "duckdb":
            return self._duckdb_conn.execute(statement, params or [])
        if params:
            statement = statement.replace("%", "%%").replace("?", "%s")
        return self.engine.execute_sql(statement, params)

    def _init_duckdb(self, database_url: str = None):
        """初始化DuckDB连接"""
        # 确保数据库目录存在
        db_dir = os.path.dirname(database_url)
        if db_dir and not os.path.exists(db_dir):
            os.makedirs(db_dir, exist_ok=True)
        
        try:
            self._duckdb_conn = duckdb.connect(database_url)
        except Exception as exc:
            if _is_lock_conflict(exc):
                raise RuntimeError(f"数据库被占用，未修改文件 {database_url}: {exc}") from exc
            # 0 字节的占位文件不是数据库(测试夹具用 tempfile 建的空文件),
            # DuckDB 会报「exists, but it is not a valid DuckDB database file」。
            # 这种文件删掉重建**不会丢数据**,与「文件损坏 / 被占用」不同。
            if (
                "not a valid duckdb database file" in str(exc).lower()
                and os.path.isfile(database_url)
                and not os.path.islink(database_url)
                and not os.path.exists(f"{database_url}.wal")
                and os.path.getsize(database_url) == 0
            ):
                db_logger.warning(
                    "目标文件是 0 字节占位文件,重建空库: %s", database_url
                )
                os.remove(database_url)
                self._duckdb_conn = duckdb.connect(database_url)
            else:
                raise
        self._duckdb_adapter = DuckDBModelAdapter(self._duckdb_conn)

        # 为Peewee模型初始化一个内存数据库(用于模型定义)
        self.engine = SqliteDatabase(":memory:")

        # 注册 Peewee pre_save 信号:ORM save() 时自动维护时间戳
        self._register_timestamp_signals()

    @_using_postgresql_models
    def create_tables(self):
        """创建所有数据表"""
        if self.database_type == "duckdb":
            self._create_duckdb_tables()
        else:
            tables = [
                FinancialReport, FinancialMetric,
                ConsolidatedBalanceSheet, ParentCompanyBalanceSheet,
                ConsolidatedIncomeStatement, ParentCompanyIncomeStatement,
                ConsolidatedCashFlowStatement, ParentCompanyCashFlowStatement,
                ShareStructure, CapitalChangeEvent,
                SkillAnalysisResult, StockMarketSnapshot,
                StockDailyPrice,
                QuarterlyFinancialMetrics,
                CompanyProfile, CompanyBusinessSegment,
            ]
            from playhouse.migrate import PostgresqlMigrator, migrate

            with self.engine.atomic():
                existing_tables = set(self.engine.get_tables())
                migrator = PostgresqlMigrator(self.engine)
                for model in tables:
                    table = model._meta.table_name
                    if table not in existing_tables:
                        continue
                    columns = {column.name for column in self.engine.get_columns(table)}
                    for field in model._meta.sorted_fields:
                        if field.column_name not in columns and not field.primary_key:
                            migrate(migrator.add_column(table, field.column_name, field.clone()))
                if "capital_change_events" in existing_tables:
                    self._ensure_capital_event_identity()
                self.engine.create_tables(tables, safe=True)
                if "capital_change_events" not in existing_tables:
                    self._ensure_capital_event_identity()
                for model in tables:
                    table = model._meta.table_name
                    for field in model._meta.sorted_fields:
                        if field.name in ("created_at", "updated_at"):
                            self.engine.execute_sql(
                                f'ALTER TABLE "{table}" ALTER COLUMN "{field.column_name}" '
                                'SET DEFAULT CURRENT_TIMESTAMP'
                            )
            db_logger.info("PostgreSQL表格创建完成")

    def _register_timestamp_signals(self):
        """注册 Peewee Model.save() 自动维护时间戳(monkey-patch)。

        ⚠️ Peewee 本身没有 pre_save 信号模块(曾试图 `import peewee.signals` 失败),
        所以这里走 monkey-patch 路线:在每个 Model 类上替换 `save` 方法,
        包一层,调用前自动维护 created_at / updated_at。

        适用:
        - Model.create(...) → 内部调 save → 触发自动维护
        - instance.save() / instance.save(force_insert=True)

        不适用:
        - bulk_create / insert_many(无 save 调用)— 走 insert_record / update_records,
          已各自内置自动维护

        行为:
        - 新记录(无主键或 force_insert=True):created_at 与 updated_at 都填 now()
        - 更新(有主键):仅刷新 updated_at,不动 created_at
        - 若 caller 已显式设了字段,尊重其值
        """
        sender_classes = [
            FinancialReport, FinancialMetric,
            ConsolidatedBalanceSheet, ParentCompanyBalanceSheet,
            ConsolidatedIncomeStatement, ParentCompanyIncomeStatement,
            ConsolidatedCashFlowStatement, ParentCompanyCashFlowStatement,
            ShareStructure, CapitalChangeEvent,
            SkillAnalysisResult, StockMarketSnapshot,
            StockDailyPrice, QuarterlyFinancialMetrics,
            CompanyProfile, CompanyBusinessSegment,
        ]

        def _wrap_save(model_class):
            """给 model_class 包装一个自动维护时间戳的 save 方法（幂等防叠包）。"""
            if getattr(model_class.save, "_auto_timestamp_wrapped", False):
                return
            original_save = model_class.save

            def _auto_timestamp_save(self, *args, **kwargs):
                # 判断是 INSERT 还是 UPDATE:
                # - force_insert=True → INSERT
                # - 或主键未设置(self._pk is None)→ INSERT
                # - 否则 UPDATE
                force_insert = kwargs.get("force_insert", False)
                is_insert = (
                    force_insert
                    or self._pk is None
                    or (isinstance(self._pk, bool) and not self._pk)
                )
                fields = model_class._meta.fields
                now = datetime.now()
                if is_insert and "created_at" in fields:
                    if getattr(self, "created_at", None) is None:
                        setattr(self, "created_at", now)
                if "updated_at" in fields:
                    setattr(self, "updated_at", now)
                return original_save(self, *args, **kwargs)

            _auto_timestamp_save._auto_timestamp_wrapped = True
            model_class.save = _auto_timestamp_save

        for cls in sender_classes:
            _wrap_save(cls)

    def _create_duckdb_tables(self):
        """
        使用DuckDB创建所有数据表
        根据models.py中的Peewee模型定义自动生成表结构
        """
        # 定义所有需要创建的模型
        tables = [
            FinancialReport, FinancialMetric,
            ConsolidatedBalanceSheet, ParentCompanyBalanceSheet,
            ConsolidatedIncomeStatement, ParentCompanyIncomeStatement,
            ConsolidatedCashFlowStatement, ParentCompanyCashFlowStatement,
            ShareStructure, CapitalChangeEvent,
            SkillAnalysisResult, StockMarketSnapshot,
            StockDailyPrice,
            QuarterlyFinancialMetrics,
            CompanyProfile, CompanyBusinessSegment,
        ]

        for table in tables:
            self._create_duckdb_table_for_model(table)
        
        db_logger.info("DuckDB表格创建完成")
    
    def _create_duckdb_table_for_model(self, model_class: Type[Model]):
        """
        根据Peewee模型创建对应的DuckDB表

        增量式 schema 演进:即使表已存在,也确保新增的 created_at / updated_at
        列已就位(ALTER TABLE ADD COLUMN),并对 NULL 历史行回填默认值。
        同时补 model 定义里有但老表缺失的其他简单列(如 total_shares)。
        """
        table_name = model_class._meta.table_name
        fields = model_class._meta.fields

        # ── 表是否已存在(DuckDB 用 information_schema) ──
        existing_cols = self._table_columns(table_name)

        if existing_cols:
            db_logger.debug(f"表 {table_name} 已存在,执行列级迁移")
            self._migrate_add_timestamp_columns(table_name, model_class)
            self._migrate_add_missing_columns(table_name, model_class)
            self._create_duckdb_model_indexes(model_class)
            return

        # 新建表流程
        seq_name = f"seq_{table_name}_id"
        self._duckdb_conn.execute(f"CREATE SEQUENCE IF NOT EXISTS {seq_name} START 1")

        # 构建列定义
        columns = []
        foreign_keys = []

        for field_name, field in fields.items():
            column_def = self._peewee_field_to_duckdb_sql(field_name, field)
            if column_def:
                columns.append(column_def)

            # 处理外键 - 使用 column_name(如 report_id)
            if isinstance(field, ForeignKeyField):
                ref_table = field.rel_model._meta.table_name
                foreign_keys.append(
                    f"FOREIGN KEY ({field.column_name}) REFERENCES {ref_table}(id)"
                )

        # 添加外键约束
        columns.extend(foreign_keys)

        # 构建完整的CREATE TABLE语句
        columns_sql = ",\n                ".join(columns)
        create_sql = f"""
            CREATE TABLE IF NOT EXISTS {table_name} (
                {columns_sql}
            )
        """

        self._duckdb_conn.execute(create_sql)
        self._create_duckdb_model_indexes(model_class)
        db_logger.debug(f"表 {table_name} 创建成功")

    def _create_duckdb_model_indexes(self, model_class: Type[Model]) -> None:
        meta = model_class._meta
        if model_class is CapitalChangeEvent:
            self._ensure_capital_event_identity()
        for fields, unique in meta.indexes:
            columns = [meta.fields[name].column_name for name in fields]
            index = f"idx_{meta.table_name}_{'_'.join(columns)}"
            qualifier = "UNIQUE " if unique else ""
            try:
                self._duckdb_conn.execute(
                    f"CREATE {qualifier}INDEX IF NOT EXISTS {index} "
                    f"ON {meta.table_name} ({', '.join(columns)})"
                )
            except duckdb.ConstraintException:
                db_logger.warning("表 %s 存在重复记录，无法创建唯一索引 %s", meta.table_name, index)

    def _ensure_capital_event_identity(self) -> None:
        """归档重复事件，再建立将空分配类型视为相同值的唯一索引。"""
        index = "uq_capital_event_identity"
        if self.database_type == "duckdb":
            exists = self.execute(
                "SELECT 1 FROM duckdb_indexes() WHERE index_name = ? "
                "AND database_name = current_database() AND schema_name = current_schema()",
                [index],
            ).fetchone()
        else:
            exists = self.execute("SELECT to_regclass(?)", [index]).fetchone()[0]
        if exists:
            return

        key = "stock_code, event_date, event_type, (dividend_kind IS NULL), (COALESCE(dividend_kind, ''))"
        duplicates = f"""
            SELECT id FROM (
                SELECT id, ROW_NUMBER() OVER (
                    PARTITION BY {key} ORDER BY updated_at DESC NULLS LAST, id DESC
                ) AS duplicate_rank
                FROM capital_change_events
            ) ranked WHERE duplicate_rank > 1
        """
        if self.database_type == "duckdb":
            # DuckDB 建索引时仍能看到同一事务中已删行的旧版本，先提交归档。
            with self._duckdb_data_transaction():
                archived = self._archive_duplicate_capital_events(duplicates)
        else:
            self.execute("LOCK TABLE capital_change_events IN SHARE ROW EXCLUSIVE MODE")
            archived = self._archive_duplicate_capital_events(duplicates)
        self.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {index} ON capital_change_events ({key})")
        if archived:
            db_logger.warning("已归档 %s 条重复股本事件至 capital_change_events_duplicates", archived)

    @contextmanager
    def _duckdb_data_transaction(self):
        self._duckdb_conn.begin()
        try:
            yield
            self._duckdb_conn.commit()
        except BaseException:
            self._duckdb_conn.rollback()
            raise

    def _archive_duplicate_capital_events(self, duplicates: str) -> int:
        count = self.execute(f"SELECT COUNT(*) FROM ({duplicates}) duplicate_events").fetchone()[0]
        if count:
            self.execute("""
                CREATE TABLE IF NOT EXISTS capital_change_events_duplicates (
                    event_id BIGINT NOT NULL,
                    payload_json TEXT NOT NULL,
                    archived_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            self.execute(f"""
                INSERT INTO capital_change_events_duplicates (event_id, payload_json)
                SELECT event.id, CAST(row_to_json(event) AS TEXT)
                FROM capital_change_events event
                WHERE event.id IN ({duplicates})
            """)
            self.execute(f"DELETE FROM capital_change_events WHERE id IN ({duplicates})")
        return count

    def _table_columns(self, table_name: str) -> set[str]:
        """读出 DuckDB 表已有的列名集合。表不存在 → 空集。"""
        try:
            rows = self._duckdb_conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = ?",
                [table_name],
            ).fetchall()
        except Exception:
            return set()
        return {r[0] for r in rows}

    def _migrate_add_timestamp_columns(
        self, table_name: str, model_class: Type[Model],
    ):
        """对已存在的表,补 created_at / updated_at 列 + 回填历史行。

        安全:可重复执行(列已存在则跳过 ALTER)。
        历史行 created_at / updated_at 默认回填为 now()。
        """
        existing = self._table_columns(table_name)
        fields = model_class._meta.fields
        now = datetime.now()

        if "created_at" in fields and "created_at" not in existing:
            try:
                self._duckdb_conn.execute(
                    f"ALTER TABLE {table_name} "
                    f"ADD COLUMN created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP"
                )
                db_logger.info(f"{table_name}: 已加 created_at 列")
            except Exception as exc:
                db_logger.warning(f"{table_name}: 加 created_at 列失败: {exc}")

        if "updated_at" in fields and "updated_at" not in existing:
            try:
                self._duckdb_conn.execute(
                    f"ALTER TABLE {table_name} "
                    f"ADD COLUMN updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP"
                )
                db_logger.info(f"{table_name}: 已加 updated_at 列")
            except Exception as exc:
                db_logger.warning(f"{table_name}: 加 updated_at 列失败: {exc}")

        # 回填历史行:已存在但时间戳为 NULL 的行(ALTER 加列时会留 NULL)
        try:
            self._duckdb_conn.execute(
                f"UPDATE {table_name} SET created_at = ? WHERE created_at IS NULL",
                [now],
            )
            self._duckdb_conn.execute(
                f"UPDATE {table_name} SET updated_at = ? WHERE updated_at IS NULL",
                [now],
            )
        except Exception as exc:
            db_logger.warning(f"{table_name}: 回填时间戳失败: {exc}")

    def _migrate_add_missing_columns(
        self, table_name: str, model_class: Type[Model],
    ):
        """对已存在的表,补 model 定义里有但 DB 缺失的列(FLOAT/TEXT 类)。

        适用场景:老表 create 时没建某列(如 capital_change_events 旧版缺
        total_shares / total_shares_ratio),后续模型加字段后老表无法直接写。

        安全:可重复执行(已存在则跳过)。
        """
        existing = self._table_columns(table_name)
        fields = model_class._meta.fields
        for field_name, field in fields.items():
            col_name = getattr(field, "column_name", field_name)
            if col_name in existing or field_name in ("id",):
                continue
            if isinstance(field, AutoField):
                continue
            # 取 Peewee → DuckDB 类型映射
            try:
                sql_def = self._peewee_field_to_duckdb_sql(field_name, field)
            except Exception:
                continue
            if not sql_def:
                continue
            # sql_def 形如 "field_name TYPE [NOT] NULL" — 切出 TYPE 段
            tokens = sql_def.split()
            if len(tokens) < 2:
                continue
            type_str = tokens[1]  # e.g. "DOUBLE"
            try:
                self._duckdb_conn.execute(
                    f"ALTER TABLE {table_name} ADD COLUMN {field_name} {type_str}"
                )
                db_logger.info(
                    f"{table_name}: 加列 {field_name} {type_str}"
                )
            except Exception as exc:
                db_logger.warning(
                    f"{table_name}: 加列 {field_name} 失败: {exc}"
                )

    def _peewee_field_to_duckdb_sql(self, field_name: str, field: Field) -> str:
        """
        将Peewee字段转换为DuckDB SQL列定义
        """
        table_name = field.model._meta.table_name if hasattr(field, 'model') else 'unknown'
        
        # 处理主键自增字段
        if isinstance(field, AutoField):
            return f"{field_name} INTEGER PRIMARY KEY DEFAULT nextval('seq_{table_name}_id')"
        
        # 处理外键字段 - 使用 column_name（如 report_id）而不是字段名（如 report）
        if isinstance(field, ForeignKeyField):
            null_clause = "" if getattr(field, "null", False) else " NOT NULL"
            return f"{field.column_name} INTEGER{null_clause}"
        
        # 映射字段类型
        type_mapping = {
            CharField: "VARCHAR",
            IntegerField: "INTEGER",
            FloatField: "DOUBLE",
            DoubleField: "DOUBLE",
            DecimalField: "DECIMAL",
            BooleanField: "BOOLEAN",
            DateTimeField: "TIMESTAMP",
            DateField: "DATE",
            TimeField: "TIME",
            TextField: "TEXT",
            BlobField: "BLOB",
            UUIDField: "UUID",
        }
        
        # 获取字段类型
        field_type = type(field)
        duckdb_type = type_mapping.get(field_type, "VARCHAR")
        
        # 处理CharField的长度
        if isinstance(field, CharField) and hasattr(field, 'max_length') and field.max_length:
            duckdb_type = f"VARCHAR({field.max_length})"
        
        # 构建列定义
        column_def = f"{field_name} {duckdb_type}"
        
        # 处理非空约束
        if hasattr(field, 'null') and not field.null:
            column_def += " NOT NULL"
        
        # 处理默认值
        if hasattr(field, 'default') and field.default is not None:
            if callable(field.default):
                # 对于函数默认值（如datetime.now），使用DuckDB的等效函数
                if field.default == datetime.now:
                    column_def += " DEFAULT CURRENT_TIMESTAMP"
            elif isinstance(field.default, str):
                escaped_default = field.default.replace("'", "''")
                column_def += f" DEFAULT '{escaped_default}'"
            elif isinstance(field.default, (int, float)):
                column_def += f" DEFAULT {field.default}"
        
        return column_def

    # ==================== 通用 CRUD 接口 ====================

    def _get_model_class(self, table_name: str) -> Type[Model]:
        """根据表名获取模型类"""
        model_map = {
            'financial_reports': FinancialReport,
            'financial_metrics': FinancialMetric,
            'consolidated_balance_sheet': ConsolidatedBalanceSheet,
            'parent_company_balance_sheet': ParentCompanyBalanceSheet,
            'consolidated_income_statement': ConsolidatedIncomeStatement,
            'parent_company_income_statement': ParentCompanyIncomeStatement,
            'consolidated_cash_flow_statement': ConsolidatedCashFlowStatement,
            'parent_company_cash_flow_statement': ParentCompanyCashFlowStatement,
            'share_structure': ShareStructure,
            'capital_change_events': CapitalChangeEvent,
            'quarterly_financial_metrics': QuarterlyFinancialMetrics,
            'skill_analysis_results': SkillAnalysisResult,
            'stock_market_snapshot': StockMarketSnapshot,
            'stock_daily_price': StockDailyPrice,
            'company_profile': CompanyProfile,
            'company_business_segment': CompanyBusinessSegment,
        }
        if table_name not in model_map:
            raise ValueError(f"未知的表名: {table_name}")
        return model_map[table_name]

    @_using_postgresql_models
    def insert_record(self, table_name: str, **kwargs) -> int:
        """
        通用创建记录方法
        :param table_name: 表名
        :param kwargs: 字段名和值的键值对
        :return: 新创建记录的 ID
        """
        model_class = self._get_model_class(table_name)

        if self.database_type == "duckdb":
            # 创建模型实例
            instance = model_class(**kwargs)
            return self._duckdb_adapter.create(instance)
        else:
            # PostgreSQL 使用 Peewee
            instance = model_class.create(**kwargs)
            return instance.id

    @_using_postgresql_models
    def insert(
        self, model_class: Type[Model], data: Dict[str, Any],
    ) -> int:
        """按 dict 插入一行,返回新行 id。

        自动维护 created_at / updated_at(caller 未传则填 now())。
        这是 *_by_id 类以外的轻量入口,适合 dict 已构造好、不走 ORM 字段名映射的场景。

        Args:
            model_class: Peewee Model 类(决定表名 + 时间戳字段是否存在)
            data: 待插入的列值 dict;**会被修改**(注入 created_at / updated_at)

        Returns:
            新行的 id(int)。出错抛出。
        """
        valid_columns = set(model_class._meta.fields.keys())
        for col in data.keys():
            if col not in valid_columns:
                raise ValueError(f"未知列名: {col}")
        _auto_fill_timestamps_on_insert(model_class, data)
        if self.database_type == "duckdb":
            return self._duckdb_adapter.insert(model_class, data)
        instance = model_class.create(**data)
        return int(instance.id)

    @_using_postgresql_models
    def get_by_id(self, table_name: str, record_id: int) -> Optional[Model]:
        """
        通用根据 ID 查询记录方法
        :param table_name: 表名
        :param record_id: 记录 ID
        :return: 模型实例或 None
        """
        model_class = self._get_model_class(table_name)
        
        if self.database_type == "duckdb":
            data = self._duckdb_adapter.get_by_id(model_class, record_id)
            if data:
                return model_class(**data)
            return None
        else:
            try:
                return model_class.get(model_class.id == record_id)
            except model_class.DoesNotExist:
                return None

    @_using_postgresql_models
    def filter_records(self, table_name: str, **kwargs) -> List[Model]:
        """
        通用条件查询记录方法
        :param table_name: 表名
        :param kwargs: 查询条件
        :return: 模型实例列表
        """
        model_class = self._get_model_class(table_name)
        
        if self.database_type == "duckdb":
            results = self._duckdb_adapter.filter(model_class, **kwargs)
            return [model_class(**data) for data in results]
        else:
            query = model_class.select()
            for key, value in kwargs.items():
                if hasattr(model_class, key):
                    field = getattr(model_class, key)
                    query = query.where(field == value)
            return list(query)

    @_using_postgresql_models
    def update_record(self, table_name: str, record_id: int, **kwargs) -> bool:
        """
        通用更新记录方法
        :param table_name: 表名
        :param record_id: 记录 ID
        :param kwargs: 要更新的字段名和值
        :return: 是否更新成功
        """
        model_class = self._get_model_class(table_name)
        
        if self.database_type == "duckdb":
            return self._duckdb_adapter.update(model_class, record_id, **kwargs)
        else:
            try:
                instance = model_class.get(model_class.id == record_id)
                for key, value in kwargs.items():
                    if hasattr(instance, key):
                        setattr(instance, key, value)
                instance.save()
                return True
            except model_class.DoesNotExist:
                return False

    @_using_postgresql_models
    def delete_record(self, table_name: str, record_id: int) -> bool:
        """
        通用删除记录方法
        :param table_name: 表名
        :param record_id: 记录 ID
        :return: 是否删除成功
        """
        model_class = self._get_model_class(table_name)

        if self.database_type == "duckdb":
            return self._duckdb_adapter.delete(model_class, record_id)
        else:
            try:
                instance = model_class.get(model_class.id == record_id)
                instance.delete_instance()
                return True
            except model_class.DoesNotExist:
                return False

    @_using_postgresql_models
    def update_records(
        self, table_name: str, updates: Dict[str, Any], **kwargs: Any,
    ) -> int:
        """通用按条件批量更新。返回受影响的行数。

        :param table_name: 表名
        :param updates: 待更新字段字典
        :param kwargs: WHERE 过滤条件

        SQL 安全：kwargs 的所有 key 都必须命中模型字段白名单，
        防止外部传入未校验 key 拼接成注入；该校验同时为 PostgreSQL
        分支的「hasattr → False 静默跳过 → 全表 UPDATE」补一道防线。
        """
        if not updates:
            return 0
        if not kwargs:
            raise ValueError(
                "update_records 需要至少一个过滤条件，避免误更新整张表",
            )
        model_class = self._get_model_class(table_name)
        valid_columns = set(model_class._meta.fields.keys())
        for k in kwargs.keys():
            if k not in valid_columns:
                raise ValueError(f"未知列名: {k}")

        for k in updates.keys():
            if k not in valid_columns:
                raise ValueError(f"未知更新列名: {k}")

        if self.database_type == "duckdb":
            return self._duckdb_adapter.update_records(
                model_class, updates, **kwargs,
            )
        query = model_class.update(updates)
        for key, value in kwargs.items():
            if hasattr(model_class, key):
                field = getattr(model_class, key)
                query = query.where(field == value)
        return query.execute()

    @_using_postgresql_models
    def delete_records(self, table_name: str, **kwargs: Any) -> int:
        """通用按条件批量删除。返回受影响的行数。

        必须至少提供一个过滤条件，避免误删整张表。

        SQL 安全：kwargs 的所有 key 都必须命中模型字段白名单，
        防止外部传入未校验 key 拼接成注入；该校验同时为 PostgreSQL
        分支的「hasattr → False 静默跳过 → 全表 DELETE」补一道防线。
        """
        if not kwargs:
            raise ValueError(
                "delete_records 需要至少一个过滤条件，避免误删整张表",
            )
        model_class = self._get_model_class(table_name)
        valid_columns = set(model_class._meta.fields.keys())
        for k in kwargs.keys():
            if k not in valid_columns:
                raise ValueError(f"未知列名: {k}")

        if self.database_type == "duckdb":
            return self._duckdb_adapter.delete_records(model_class, **kwargs)
        query = model_class.delete()
        for key, value in kwargs.items():
            if hasattr(model_class, key):
                field = getattr(model_class, key)
                query = query.where(field == value)
        return query.execute()

    @_using_postgresql_models
    def drop_tables(self):
        """删除所有数据表"""
        # 定义所有表名（按依赖关系倒序，先删子表）
        table_names = [
            'financial_metrics',  # 先删有外键的表
            'consolidated_balance_sheet',
            'parent_company_balance_sheet',
            'consolidated_income_statement',
            'parent_company_income_statement',
            'consolidated_cash_flow_statement',
            'parent_company_cash_flow_statement',
            'share_structure',
            'capital_change_events',
            'quarterly_financial_metrics',
            'skill_analysis_results',
            'stock_market_snapshot',
            'stock_daily_price',
            'company_business_segment',
            'company_profile',
            'financial_reports',  # 最后删主表
        ]
        
        if self.database_type == "duckdb":
            for table_name in table_names:
                self._duckdb_conn.execute(f"DROP TABLE IF EXISTS {table_name}")
                self._duckdb_conn.execute(f"DROP SEQUENCE IF EXISTS seq_{table_name}_id")
        else:
            tables = [
                FinancialMetric,
                ConsolidatedBalanceSheet, ParentCompanyBalanceSheet,
                ConsolidatedIncomeStatement, ParentCompanyIncomeStatement,
                ConsolidatedCashFlowStatement, ParentCompanyCashFlowStatement,
                ShareStructure, CapitalChangeEvent,
                QuarterlyFinancialMetrics, SkillAnalysisResult,
                StockMarketSnapshot, StockDailyPrice,
                CompanyBusinessSegment, CompanyProfile,
                FinancialReport,
            ]
            self.engine.drop_tables(tables, safe=True)

    # ==================== 综合查询 ====================

    def get_report_with_metrics(self, report_id: int) -> Optional[Dict[str, Any]]:
        """查询财务报告及其关联的所有财务指标"""
        report = self.get_by_id("financial_reports", report_id)
        if not report:
            return None

        metrics = self.filter_records("financial_metrics", report=report_id)
        return {
            'report': report,
            'metrics': metrics
        }

    @_using_postgresql_models
    def get_all_companies(self) -> List[Dict[str, Any]]:
        """获取所有公司的列表（去重）"""
        if self.database_type == "duckdb":
            sql = """
                SELECT DISTINCT company_name, stock_code 
                FROM financial_reports
            """
            results = self._duckdb_conn.execute(sql).fetchall()
            return [{"company_name": row[0], "stock_code": row[1]} for row in results]
        else:
            result = (FinancialReport
                      .select(FinancialReport.company_name, FinancialReport.stock_code)
                      .distinct())
            return [{"company_name": row.company_name, "stock_code": row.stock_code} for row in result]

    @_using_postgresql_models
    def get_company_report_years(self, stock_code: str) -> List[int]:
        """获取指定公司的所有报告年份"""
        if self.database_type == "duckdb":
            sql = """
                SELECT DISTINCT report_year
                FROM financial_reports
                WHERE stock_code = ?
                ORDER BY report_year DESC
            """
            results = self._duckdb_conn.execute(sql, [stock_code]).fetchall()
            return [row[0] for row in results]
        else:
            result = (FinancialReport
                      .select(FinancialReport.report_year)
                      .where(FinancialReport.stock_code == stock_code)
                      .distinct()
                      .order_by(FinancialReport.report_year.desc()))
            return [row.report_year for row in result]

    @_using_postgresql_models
    def get_all_report_years(self) -> List[int]:
        """获取所有公司全部报告年份（去重，按年份倒序）。"""
        if self.database_type == "duckdb":
            sql = (
                "SELECT DISTINCT report_year "
                "FROM financial_reports "
                "ORDER BY report_year DESC"
            )
            results = self._duckdb_conn.execute(sql).fetchall()
            return [row[0] for row in results]
        else:
            result = (FinancialReport
                      .select(FinancialReport.report_year)
                      .distinct()
                      .order_by(FinancialReport.report_year.desc()))
            return [row.report_year for row in result]

    # ==================== Excel导出功能 ====================

    def export_table_to_excel(self, table_data: List[List[Any]], table_name: str, 
                              metadata: Optional[Dict[str, Any]] = None,
                              output_dir: str = "./data/output/excel") -> Optional[str]:
        """
        将表格数据导出为 Excel 文件
        :param table_data: 表格数据（二维列表）
        :param table_name: 表格名称（用于文件名）
        :param metadata: 表格元数据字典
        :param output_dir: 输出目录
        :return: 导出的文件路径，如果失败返回 None
        """
        try:
            os.makedirs(output_dir, exist_ok=True)

            if not table_data:
                db_logger.warning(f"表格 {table_name} 数据为空，跳过导出")
                return None

            # 清理文件名
            safe_table_name = table_name.replace("/", "_").replace("\\", "_").replace(":", "_")
            excel_file = os.path.join(output_dir, f"{safe_table_name}.xlsx")

            # 创建 DataFrame
            df = pd.DataFrame(table_data)

            # 导出到 Excel
            with pd.ExcelWriter(excel_file, engine='openpyxl') as writer:
                df.to_excel(writer, sheet_name=table_name[:31], index=False)

                # 添加元数据 sheet
                if metadata:
                    meta_df = pd.DataFrame([metadata])
                    meta_df.to_excel(writer, sheet_name='元数据', index=False)

            db_logger.info(f"表格 {table_name} 已导出到 {excel_file}")
            return excel_file

        except Exception as e:
            db_logger.error(f"导出表格 {table_name} 到 Excel 失败: {e}")
            return None

    # ==================== 上下文管理器 ====================

    def close(self):
        """关闭数据库连接"""
        with _db_lock:
            if self.database_type == "duckdb" and self._duckdb_conn is not None:
                self._duckdb_conn.close()
                self._duckdb_conn = None
                db_logger.info("DuckDB连接已关闭")
            elif self.engine is not None and not self.engine.is_closed():
                self.engine.close()
            for key, connector in list(_db_connectors.items()):
                if connector is self:
                    del _db_connectors[key]

    def __enter__(self):
        """上下文管理器入口"""
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """上下文管理器出口"""
        self.close()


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


# ============ 按后端和连接地址缓存 ============
_db_connectors: dict[tuple[str, str], DatabaseConnector] = {}


def get_db(database_type: str = None, database_url: str = None) -> DatabaseConnector:
    """显式后端优先，其次使用环境配置，默认 DuckDB。"""
    key = _database_settings(database_type, database_url)
    with _db_lock:
        connector = _db_connectors.get(key)
        if connector is None:
            connector = DatabaseConnector(*key)
            try:
                connector.create_tables()
            except Exception:
                connector.close()
                raise
            _db_connectors[key] = connector
        return connector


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


def save_quarterly_metrics(metrics_by_scope: Dict[str, Any],
                           company_name: str, stock_code: str,
                           report_year: int, report_period: str,
                           db_connector: DatabaseConnector = None) -> Dict[str, int]:
    """把季报「主要会计数据和财务指标」写入 quarterly_financial_metrics。

    metrics_by_scope 形如 {'CURRENT': {...}, 'YTD': {...}}，
    内层 key 是 QuarterlyFinancialMetrics 的字段名。

    每个 scope 一行；同一 (stock_code, report_year, report_period, scope)
    重复入库时更新而非新增。

    :return: {scope: 记录 id}
    """
    db = db_connector or get_db()
    saved: Dict[str, int] = {}

    period_value = report_period if report_period else "FY"
    if isinstance(period_value, ReportPeriod):
        period_value = period_value.value

    for scope, metrics in (metrics_by_scope or {}).items():
        if not metrics:
            continue

        model_data = {k: v for k, v in metrics.items()
                      if k in QuarterlyFinancialMetrics._meta.fields}
        model_data['company_name'] = company_name
        model_data['stock_code'] = stock_code
        model_data['report_year'] = report_year
        model_data['report_period'] = period_value
        model_data['scope'] = scope

        existing = db.filter_records(
            'quarterly_financial_metrics',
            stock_code=stock_code,
            report_year=report_year,
            report_period=period_value,
            scope=scope,
        )
        if existing:
            record_id = existing[0].id if hasattr(existing[0], 'id') else existing[0]['id']
            db.update_record('quarterly_financial_metrics', record_id, **model_data)
        else:
            record_id = db.insert_record('quarterly_financial_metrics', **model_data)
        saved[scope] = record_id

    db_logger.info(
        "save_quarterly_metrics: %s %s %s 保存 %d 个 scope",
        stock_code, report_year, period_value, len(saved),
    )
    return saved


def save_tables_to_db(main_tables: Dict[str, Any], company_name: str, pdf_path:str,
                      company_short_name: str, company_code: str, report_year: int,
                      report_period: str, stock_code: str = "", db_connector: DatabaseConnector = None) -> Dict[str, int]:
    """
    将提取的表格数据保存到数据库

    :param main_tables: 提取的表格数据字典，键为表格名称，值为 TableWithHeader 对象
    :param company_name: 公司名称
    :param report_year: 报告年份
    :param report_period: 报告期间 (Q1, H1, Q3, FY)
    :param stock_code: 股票代码（可选）
    :param db_connector: 数据库连接器实例（可选，默认使用全局单例）
    :return: 保存的记录ID字典，键为表格类型，值为记录ID
    """
    db = db_connector or get_db()
    saved_ids = {}

    # 标准化报告期间
    period_value = report_period if report_period else "FY"
    if isinstance(period_value, ReportPeriod):
        period_value = period_value.value

    # 检查 financial_reports 表中是否已存在相同 stock_code 和 report_year 的记录
    existing_reports = db.filter_records(
        "financial_reports",
        stock_code=company_code,
        report_year=report_year,
        report_period=report_period
    )

    report_data = {
        "company_name": company_name,
        "company_short_name": company_short_name,
        "stock_code": company_code,
        "report_year": report_year,
        "report_period": ReportPeriod(report_period) if report_period else ReportPeriod.FY,
        "source_file": pdf_path
    }

    if existing_reports:
        # 更新现有记录
        existing_report = existing_reports[0]
        report_id = existing_report.id if hasattr(existing_report, 'id') else existing_report['id']
        db.update_record("financial_reports", report_id, **report_data)
        db_logger.info(f"更新 financial_reports 记录，ID: {report_id}")
    else:
        # 创建新记录
        report_id = db.insert_record("financial_reports", **report_data)
        db_logger.info(f"创建 financial_reports 记录，ID: {report_id}")
    if isinstance(period_value, ReportPeriod):
        period_value = period_value.value

    for table_name, table_obj in main_tables.items():
        if table_obj is None:
            continue

        # 防御:chapter_extractor 偶发将未成功抽取的章节以原始常量(如 list)返回,
        # 这种对象没有 ``table_data`` 字段,直接保存会 AttributeError。这里过滤掉。
        if not hasattr(table_obj, "table_data"):
            db_logger.warning(
                f"表格 {table_name} 非 TableWithHeader 实例(类型={type(table_obj).__name__}),跳过保存",
            )
            continue

        # 保留原始表格数据供 ShareStructure 兜底使用，避免 period 列过滤移走目标列
        raw_table_data = table_obj.table_data
        # 根据报告期间和年份过滤表格列
        table_obj = filter_table_by_period(table_obj, report_period, report_year)

        # 标准化表格名称
        normalized_name = _normalize_table_name(table_name)
        model_class = TABLE_NAME_TO_MODEL.get(normalized_name)

        if not model_class:
            db_logger.warning(f"未知的表格类型: {table_name}，跳过保存")
            continue

        try:
            # 解析表格数据为模型数据
            # 传入 table_obj.unit（来自 PDF 报表抬头的"单位：xxx"），
            # 由 _parse_table_data_to_model_data 按单位换算到「人民币元」后存储
            model_data = _parse_table_data_to_model_data(
                table_obj.table_data,
                model_class,
                unit_str=table_obj.unit or "",
            )

            # ShareStructure 兜底:当 PDF 章节里没有显式"三、股份总数"行时,
            # 用"一、有限售条件股份"+"二、无限售条件流通股份"的「本次变动后」
            # 数量求和,这是 A 股年报标准的总股本兜底(适用于任何股票)。
            # 先于 empty check 调用 —— 因为"股份变动情况表"常被 chapter_extractor
            # 截断(只保留前几行表头 + 一行数据),正则 matcher 容易全部失配空字典,
            # 走兜底仍能从子项求和得到 total_shares。
            if model_class is ShareStructure:
                _fill_share_structure_totals_fallback(
                    model_data, raw_table_data,
                )

            if not model_data:
                db_logger.warning(f"表格 {table_name} 未能解析出有效数据")
                continue

            for invalid_field in PARENT_INVALID_FIELDS.get(model_class, ()):
                if invalid_field in model_data:
                    db_logger.warning(
                        "save_tables_to_db: %s 不应在母公司报表中出现，丢弃 %s=%s",
                        normalized_name,
                        invalid_field,
                        model_data[invalid_field],
                    )
                    model_data.pop(invalid_field, None)

            # 添加基础信息
            model_data['company_name'] = company_name
            model_data['stock_code'] = stock_code
            model_data['report_year'] = report_year
            model_data['report_period'] = period_value

            # 获取表名
            table_db_name = model_class._meta.table_name

            # 检查是否已存在相同记录
            existing_records = db.filter_records(
                table_db_name,
                company_name=company_name,
                report_year=report_year,
                report_period=period_value
            )

            if existing_records:
                # 更新现有记录
                record_id = existing_records[0].id if hasattr(existing_records[0], 'id') else existing_records[0]['id']
                db.update_record(table_db_name, record_id, **model_data)
                db_logger.info(f"更新 {table_name} 记录，ID: {record_id}")
                saved_ids[table_db_name] = record_id
            else:
                # 创建新记录
                record_id = db.insert_record(table_db_name, **model_data)
                db_logger.info(f"创建 {table_name} 记录，ID: {record_id}")
                saved_ids[table_db_name] = record_id

        except Exception as e:
            db_logger.error(f"保存表格 {table_name} 失败: {e}")
            continue

    db_logger.info(f"成功保存 {len(saved_ids)} 个表格到数据库")
    return saved_ids


def export_tables_to_excel(company_name: str, report_year: int, report_period: str = None,
                          stock_code: str = "", output_dir: str = "./data/output/excel",
                          db_connector: DatabaseConnector = None) -> List[str]:
    """
    将数据库中的财务报表数据导出为 Excel 文件

    :param company_name: 公司名称
    :param report_year: 报告年份
    :param report_period: 报告期间 (Q1, H1, Q3, FY)，为 None 则导出所有期间
    :param stock_code: 股票代码（可选）
    :param output_dir: 输出目录
    :param db_connector: 数据库连接器实例（可选，默认使用全局单例）
    :return: 导出的 Excel 文件路径列表
    """
    db = db_connector or get_db()
    exported_files = []

    # 标准化报告期间
    period_value = report_period
    if isinstance(report_period, ReportPeriod):
        period_value = report_period.value

    # 确保输出目录存在
    os.makedirs(output_dir, exist_ok=True)

    # 定义要导出的报表类型
    report_types = [
        ('consolidated_balance_sheet', ConsolidatedBalanceSheet),
        ('parent_company_balance_sheet', ParentCompanyBalanceSheet),
        ('consolidated_income_statement', ConsolidatedIncomeStatement),
        ('parent_company_income_statement', ParentCompanyIncomeStatement),
        ('consolidated_cash_flow_statement', ConsolidatedCashFlowStatement),
        ('parent_company_cash_flow_statement', ParentCompanyCashFlowStatement),
        ('share_structure', ShareStructure),
    ]

    for table_type, model_class in report_types:
        try:
            # 构建查询条件
            filters = {
                'company_name': company_name,
                'report_year': report_year,
            }
            if period_value:
                filters['report_period'] = period_value
            if stock_code:
                filters['stock_code'] = stock_code

            # 查询记录
            records = db.filter_records(table_type, **filters)

            if not records:
                db_logger.debug(f"未找到 {table_type} 的记录")
                continue

            # 获取记录数据（拷贝 dict，避免原地修改 Peewee 实例内部状态）
            record = records[0]
            if hasattr(record, '__data__') and isinstance(record.__data__, dict):
                record_data = dict(record.__data__)
            elif hasattr(record, '_data') and isinstance(record._data, dict):
                record_data = dict(record._data)
            elif hasattr(record, '__dict__'):
                record_data = dict(record.__dict__)
            else:
                record_data = dict(record) if isinstance(record, dict) else {}

            # 移除内部字段
            for key in ['id', '_database', '_dirty']:
                record_data.pop(key, None)

            # 构建表格数据
            table_data = []
            headers = ['项目', '金额']
            table_data.append(headers)

            # 获取字段和帮助文本的映射
            fields = model_class._meta.fields
            for field_name, field in fields.items():
                if field_name in ['id', 'company_name', 'stock_code', 'report_year', 'report_period']:
                    continue

                help_text = field.help_text if hasattr(field, 'help_text') and field.help_text else field_name
                value = record_data.get(field_name)

                if value is not None:
                    table_data.append([help_text, value])

            # 准备元数据
            metadata = {
                '表名': TABLE_TYPE_NAMES.get(table_type, table_type),
                '公司名称': company_name,
                '股票代码': stock_code,
                '报告年份': report_year,
                '报告期间': period_value or '全部',
            }

            # 导出到 Excel
            excel_file = db.export_table_to_excel(
                table_data=table_data,
                table_name=f"{company_name}_{report_year}_{table_type}",
                metadata=metadata,
                output_dir=output_dir
            )

            if excel_file:
                exported_files.append(excel_file)
                db_logger.info(f"导出 {table_type} 到 {excel_file}")

        except Exception as e:
            db_logger.error(f"导出 {table_type} 失败: {e}")
            continue

    db_logger.info(f"成功导出 {len(exported_files)} 个 Excel 文件")
    return exported_files
