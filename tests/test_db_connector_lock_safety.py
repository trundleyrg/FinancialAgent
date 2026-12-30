"""db_connector 的数据库文件保护测试。

## 背景(实际事故)

``DatabaseConnector._init_duckdb`` 里,连接失败就删库重建:

    try:
        test_conn = duckdb.connect(database_url)
        test_conn.execute("SELECT 1")
    except Exception as e:
        db_logger.warning(f"数据库文件损坏，正在重新创建: {e}")
        os.remove(database_url)          # ← 删库!

但 DuckDB 的**并发锁冲突**也会走到这个 except 分支 —— 而此时文件
完全正常,只是另一个进程正持有写锁。

实测事故:两个进程同时访问同一个 .duckdb(一个跑 pipeline 写,一个跑
行情刷新读),后者拿不到锁 → 触发"文件损坏"逻辑 → **删掉整个数据库**,
前者写入的所有财报数据全部丢失,且 pipeline 仍 exit 0(看不出任何异常)。

DuckDB 是单写者锁的文件数据库,并发访问是**正常场景**(比如 CI 里
一个进程跑测试、另一个跑 pipeline),不是"文件损坏"。

本测试锁定:锁冲突必须抛出,**绝不删库**。
"""
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


def _make_lock_conflict_error():
    """构造 DuckDB 的锁冲突异常(与真实报错同类型)。"""
    import duckdb
    exc = duckdb.IOException(
        'IO Error: Could not set lock on file "/tmp/x.duckdb": '
        "Conflicting lock is held in PID 12345 by user xxx."
    )
    return exc


def test_lock_conflict_does_not_delete_database(tmp_path):
    """锁冲突时:抛异常,但**保留**数据库文件。"""
    from src.db import db_connector as mod

    db_file = tmp_path / "test.duckdb"
    db_file.write_bytes(b"not-really-a-duckdb-but-exists")

    with patch.object(mod.duckdb, "connect", side_effect=_make_lock_conflict_error()):
        with pytest.raises(Exception) as exc_info:
            mod.DatabaseConnector("duckdb", str(db_file))

    assert db_file.exists(), (
        "锁冲突时数据库文件被删了!并发访问不是文件损坏,不该删库。"
    )
    assert "Conflicting lock" in str(exc_info.value) or "lock" in str(exc_info.value).lower(), (
        f"应把锁冲突异常抛出(让调用方等待/重试),实际 {exc_info.value}"
    )


def test_open_failure_preserves_database_and_wal(tmp_path):
    from src.db import db_connector as mod

    path = tmp_path / "broken.duckdb"
    wal = tmp_path / "broken.duckdb.wal"
    for file in (path, wal):
        file.write_bytes(b"preserve")
    with patch.object(mod.duckdb, "connect", side_effect=OSError("broken")) as connect:
        with pytest.raises(OSError):
            mod.DatabaseConnector("duckdb", str(path))
    connect.assert_called_once_with(str(path))
    assert path.read_bytes() == wal.read_bytes() == b"preserve"


def test_is_lock_conflict_classification():
    """锁冲突的可识别性:错误信息里应含 lock 相关关键词。"""
    from src.db.db_connector import _is_lock_conflict

    assert _is_lock_conflict(_make_lock_conflict_error())
    assert _is_lock_conflict(OSError("Conflicting lock is held in PID 1"))
    assert not _is_lock_conflict(RuntimeError("The file is not a valid DuckDB database"))
    assert not _is_lock_conflict(ValueError("随便什么错"))


def _make_config_conflict_error():
    """构造「同一文件被不同配置打开」的异常(与真实报错同类型)。"""
    import duckdb
    return duckdb.ConnectionException(
        "Connection Error: Can't open a connection to same database file "
        "with a different configuration than existing connections"
    )


def test_config_conflict_does_not_delete_database(tmp_path):
    """同一文件被不同配置打开时:抛异常,但**保留**数据库文件。

    实测事故:一个只读探查进程(read_only=True)开着库,另一个进程
    以读写打开 → DuckDB 报「different configuration」→ 旧代码把它
    当"文件损坏"→ **删掉整个数据库**(财报/分红/分析结果全清空)。

    这不是文件损坏,文件完好,只是被占着 —— 与锁冲突同等对待。
    """
    from src.db import db_connector as mod

    db_file = tmp_path / "test.duckdb"
    db_file.write_bytes(b"not-really-a-duckdb-but-exists")

    with patch.object(mod.duckdb, "connect", side_effect=_make_config_conflict_error()):
        with pytest.raises(Exception):
            mod.DatabaseConnector("duckdb", str(db_file))

    assert db_file.exists(), (
        "配置冲突时数据库文件被删了!文件完好,只是被别的连接占着,不该删库。"
    )


def test_config_conflict_classified_as_conflict():
    """「different configuration」应被识别为占用冲突(而非文件损坏)。"""
    from src.db.db_connector import _is_lock_conflict

    assert _is_lock_conflict(_make_config_conflict_error())
    assert _is_lock_conflict(
        RuntimeError(
            "Can't open a connection to same database file "
            "with a different configuration than existing connections"
        )
    )


def test_empty_placeholder_can_be_initialized(tmp_path):
    from src.db.db_connector import DatabaseConnector

    path = tmp_path / "empty.duckdb"
    path.touch()
    with DatabaseConnector("duckdb", str(path)) as db:
        assert db.sql.execute("SELECT 1").fetchone()[0] == 1


def test_empty_database_with_wal_is_preserved(tmp_path):
    from src.db import db_connector as mod

    path = tmp_path / "empty.duckdb"
    path.touch()
    wal = tmp_path / "empty.duckdb.wal"
    wal.write_bytes(b"preserve")
    with patch.object(mod.duckdb, "connect", side_effect=OSError("not a valid DuckDB database file")) as connect:
        with pytest.raises(OSError):
            mod.DatabaseConnector("duckdb", str(path))
    connect.assert_called_once()
    assert path.exists() and wal.read_bytes() == b"preserve"
