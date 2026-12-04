"""黄金样例：带**可注入故障点**的最小下单模块（Python 版）。

两个依赖都是真实调用 —— 故障车道靠进程内拦截注入故障（不改这里的代码）：

* 记账服务：HTTP（``http.client`` 打 127.0.0.1）⇒ 故障点 F1
* 订单库  ：TCP 连接（``socket`` 打 15432）    ⇒ 故障点 F2

两个错误处理块都带可观测性调用（logger.warning / logger.error）。
"""

import http.client
import logging
import socket

logger = logging.getLogger(__name__)

#: 记账服务不可达时的默认额度。
DEFAULT_QUOTA = 0


def _get_status(port: int, path: str, timeout: float) -> int:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET", path)
        return conn.getresponse().status
    finally:
        conn.close()


def reserve_quota(order_id: str, billing_port: int, timeout: float = 2.0) -> int:
    try:
        status = _get_status(billing_port, f"/quota/{order_id}", timeout)
    except Exception as err:  # noqa: BLE001 —— 依赖挂掉一律降级，不向上抛
        logger.warning("reserve_quota 降级为默认额度：%s", err)
        return DEFAULT_QUOTA
    return 50 if status == 200 else DEFAULT_QUOTA


def _connect_db(port: int, host: str, timeout: float) -> None:
    sock = socket.create_connection((host, port), timeout=timeout)
    sock.close()


def save_order(order_id: str, db_port: int, timeout: float = 2.0,
               db_host: str = "127.0.0.1") -> bool:
    try:
        _connect_db(db_port, db_host, timeout)
    except Exception as err:  # noqa: BLE001 —— 连不上就不落库，不留半成品
        logger.error("save_order 未落库（%s）：%s", order_id, err)
        return False
    return True


def place_order(order_id: str, billing_port: int, db_port: int,
                timeout: float = 2.0, db_host: str = "127.0.0.1") -> dict:
    """下单：两个依赖任一挂掉都降级，绝不抛错、绝不留半成品。"""
    quota = reserve_quota(order_id, billing_port, timeout)
    saved = save_order(order_id, db_port, timeout, db_host)
    degraded = []
    if quota == DEFAULT_QUOTA:
        degraded.append("billing")
    if not saved:
        degraded.append("db")
    return {"ok": True, "quota": quota, "saved": saved, "degraded": degraded}
