"""测试 DB 隔离验证。

## 为什么需要隔离

DuckDB 是**单写者锁**的文件数据库：同一时刻只能有一个进程写同一个
``.duckdb`` 文件。测试原本直接用项目真实库
``data/db/financial_data.duckdb``，于是:

1. **并发跑 pytest 进程会锁冲突** —— 一个进程拿不到写锁，另一个的
   写入直接抛 IO Error,表现为一批**与代码无关的假失败**
   (实测:两个 pytest 并发 → 14 failed;串行 → 568 passed)
2. **测试污染真实库** —— ``tests/test_db_timestamps.py`` 等会往真实库
   写 2099 年的假记录再删,期间真实库对其它进程不可写

修复:根级 ``tests/conftest.py`` 的 ``pytest_configure`` 把
``DUCKDB_DB_PATH`` 指向 **tmp 副本**,于是:
   - 每个 pytest 进程有自己的库 → 并发不冲突
   - 测试的写入落在副本 → 真实库零污染

副本保留真实库的数据,所以那些依赖真实数据的测试(如 dividend skill
读 ``stock_market_snapshot``)依然能过。
"""
import os
from pathlib import Path

import pytest

from src.db.db_connector import get_db

PROJECT_ROOT = Path(__file__).parent.parent
REAL_DB = PROJECT_ROOT / "data" / "db" / "financial_data.duckdb"


def test_tests_run_against_a_copy_not_the_real_db():
    """测试期间 DUCKDB_DB_PATH 必须指向副本,不能是真实库。"""
    db_path_env = os.environ.get("DUCKDB_DB_PATH")
    assert db_path_env, (
        "DUCKDB_DB_PATH 未设置 —— 根级 tests/conftest.py 的 pytest_configure "
        "没生效,测试会直接用真实库(并发会锁冲突 + 污染真实数据)"
    )
    real_resolved = REAL_DB.resolve()
    used_resolved = Path(db_path_env).resolve()
    assert used_resolved != real_resolved, (
        f"测试正在用真实库 {real_resolved},并发跑会锁冲突"
    )
    # 副本应在系统临时目录下(macOS 是 /var/folders/.../T/,Linux 是 /tmp)
    import tempfile
    tmp_root = Path(tempfile.gettempdir()).resolve()
    assert str(used_resolved).startswith(str(tmp_root)), (
        f"副本应落在系统临时目录({tmp_root}),实际 {used_resolved}"
    )


def test_get_db_actually_uses_the_copy():
    """get_db() 实际连接的应是副本,而不是真实库。"""
    db = get_db()
    paths = [
        Path(r[1]).resolve()
        for r in db._duckdb_conn.execute(
            "SELECT database_name, path FROM duckdb_databases()"
        ).fetchall()
        if r[1]
    ]
    assert paths, "拿不到 DuckDB 的库文件路径"
    real_resolved = REAL_DB.resolve()
    for p in paths:
        assert p != real_resolved, (
            f"get_db() 连到了真实库 {p},测试会污染真实数据"
        )


def test_real_db_not_modified_by_test_writes():
    """测试往库里写记录,真实库的行数不应变化(写入落在副本上)。"""
    if not REAL_DB.exists():
        pytest.skip("真实库不存在,跳过")

    import duckdb

    conn = duckdb.connect(str(REAL_DB), read_only=True)
    try:
        before = conn.execute("SELECT COUNT(*) FROM financial_reports").fetchone()[0]
    finally:
        conn.close()

    # 走项目代码路径写一条(会被 finally 删掉)
    from src.db.models import FinancialReport

    db = get_db()
    instance = FinancialReport(
        company_name="隔离测试公司",
        company_short_name="隔离测试",
        stock_code="888877",
        report_year=2098,
        report_period="FY",
    )
    rid = db._duckdb_adapter.create(instance)
    db._duckdb_conn.execute("DELETE FROM financial_reports WHERE id = ?", [rid])

    conn = duckdb.connect(str(REAL_DB), read_only=True)
    try:
        after = conn.execute("SELECT COUNT(*) FROM financial_reports").fetchone()[0]
    finally:
        conn.close()

    assert after == before, (
        f"真实库行数变了 {before} → {after},测试污染了真实数据"
    )
