"""联网调用的超时保护。

**为什么需要**：akshare 内部的 ``requests.get`` **不设 timeout** —— 网络挂住
(对方不响应、连接半开)时会**无限期阻塞**。实测:
- pytest 因为一次 akshare 调用卡死 30 分钟;
- skill 在外网异常时会挂住,而不是走已有的降级路径(DB 快照 / 缓存)。

做法:在**守护线程**里跑,超时后主流程放弃(返回 None),让调用方走降级。
守护线程保证即使底层请求永远不返回,进程也能正常退出。
"""
from __future__ import annotations

import threading
from typing import Any, Callable, Dict, ParamSpec, Tuple, TypeVar

from src.config import DEFAULT_NET_TIMEOUT

DEFAULT_TIMEOUT = DEFAULT_NET_TIMEOUT
_Params = ParamSpec("_Params")
_Result = TypeVar("_Result")


def call_with_timeout(
    fn: Callable[[], Any],
    timeout: float = DEFAULT_TIMEOUT,
) -> Tuple[Any, bool]:
    """在守护线程里跑 fn,超时返回 (None, True)。

    Args:
        fn: 无参可调用对象。
        timeout: 秒。

    Returns:
        (返回值, 是否超时)。fn 抛异常时原样向上抛。
    """
    box: Dict[str, Any] = {}

    def _worker() -> None:
        try:
            box["value"] = fn()
        except Exception as exc:  # noqa: BLE001 —— 异常交调用方处理
            box["error"] = exc

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        return None, True
    if "error" in box:
        raise box["error"]
    return box.get("value"), False



def call_network(
    fn: Callable[_Params, _Result], *args: _Params.args, **kwargs: _Params.kwargs,
) -> _Result:
    """执行联网调用，超时交给调用处已有的错误处理和备用数据源。"""
    value, timed_out = call_with_timeout(lambda: fn(*args, **kwargs), DEFAULT_TIMEOUT)
    if timed_out:
        raise TimeoutError(f"联网调用 {fn.__name__} 超过 {DEFAULT_TIMEOUT:g} 秒")
    return value
