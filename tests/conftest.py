"""tests/ 根级 conftest —— 测试 DB 隔离。

## 为什么要隔离

DuckDB 是**单写者锁**的文件数据库:同一时刻只能有一个进程写同一个
``.duckdb`` 文件。测试原本直接用项目真实库
``data/db/financial_data.duckdb``,于是有两个问题:

1. **并发跑 pytest 会锁冲突** —— 一个进程拿不到写锁,另一个的写入直接
   抛 IO Error,表现为一批**与代码无关的假失败**。
   实测:两个 pytest 进程并发 → 14 failed;串行 → 568 passed。
2. **测试污染真实库** —— ``tests/test_db_timestamps.py`` 等会往真实库
   写 2099 年的假记录再删,期间真实库对其它进程不可写。

## 隔离方案

``pytest_configure``(收集前执行,早于任何测试模块 import)把
``DUCKDB_DB_PATH`` 指向 **tmp 目录里的副本**:

- 每个 pytest 进程有自己的库 → 并发互不干扰
- 测试的写入落在副本 → 真实库零污染
- 副本**保留真实库的数据**,所以依赖真实数据的测试(如 dividend skill
  读 ``stock_market_snapshot``)依然能过

真实库不存在时(全新 clone)退化为指向 tmp 里的空路径 ——
``get_db()`` 的 ``create_tables()`` 会把 schema 建出来,
依赖真实数据的测试则会因为数据缺失而失败(这是预期的:
那些测试本来就需要先入库数据)。
"""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).parent.parent
REAL_DB = PROJECT_ROOT / "data" / "db" / "financial_data.duckdb"


def pytest_configure(config: pytest.Config) -> None:
    """把测试用的 DuckDB 指向 tmp 副本(必须在测试收集/执行前生效)。"""
    # 用户显式指定了路径就不覆盖(允许指向专门的测试库)
    if os.environ.get("DUCKDB_DB_PATH"):
        return

    tmp_dir = Path(tempfile.mkdtemp(prefix="financialagent_test_db_"))
    copy_path = tmp_dir / "financial_data.duckdb"

    if REAL_DB.exists():
        try:
            shutil.copy2(REAL_DB, copy_path)
        except OSError as exc:  # 拷贝失败 → 退回空库,让 schema 自建
            print(f"[conftest] 复制真实库失败,改用空库: {exc}")
            copy_path = tmp_dir / "financial_data.duckdb"
    else:
        print(
            f"[conftest] 真实库不存在({REAL_DB}),"
            "测试将使用空库(依赖真实数据的测试会失败)"
        )

    os.environ["DUCKDB_DB_PATH"] = str(copy_path)
    # 记录副本路径,便于失败时定位;cleanup 在 pytest_sessionfinish 里做
    config._fa_test_db_path = str(copy_path)  # type: ignore[attr-defined]
    config._fa_test_db_tmpdir = str(tmp_dir)    # type: ignore[attr-defined]


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """清理 tmp 副本(不删真实库)。"""
    tmpdir = getattr(session.config, "_fa_test_db_tmpdir", None)
    if tmpdir:
        shutil.rmtree(tmpdir, ignore_errors=True)
