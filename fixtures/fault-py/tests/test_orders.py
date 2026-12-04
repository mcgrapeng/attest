"""黄金样例的测试：两种状态（依赖正常 / 依赖故障）下都绿。

故障车道一次只注入一个故障点，所以断言必须按「哪个依赖降级了」分开写 ——
注入后仍绿才算「依赖故障可容忍」，而把降级行为验证过的那一步要调断言入口
（builtins.__attest_assert_fault），观测日志里才会留下 asserted 事件。
"""

import builtins
import http.server
import threading

from orders.service import DEFAULT_QUOTA, place_order, reserve_quota, save_order

#: 订单库端口：故障点 F2 的 target（必须与 plan.md 里写的一致）。
#:
#: 这个端口上**有没有服务在听都无所谓** —— 断言只钉「降级了就必须不落库」，
#: 不钉「没人听」。要一条确定会失败的数据库连接时用 ``db_host="db.invalid"``
#: （RFC 2606 保留域名，永远解析不出来），这样基线与覆盖率都不依赖本机端口状态。
DB_PORT = 15432


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 —— BaseHTTPRequestHandler 的约定名
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):
        pass


def _assert_faults(degraded):
    """断言入口：把「这条故障行为被验证过」记进观测日志（基线跑时不存在）。"""
    hook = getattr(builtins, "__attest_assert_fault", None)
    if not callable(hook):
        return
    for dep in degraded:
        hook("F1" if dep == "billing" else "F2")


def test_place_order_degrades_instead_of_raising():
    srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        res = place_order("A1", srv.server_address[1], DB_PORT)
        assert res["ok"], "任何依赖状态下都不许抛错"
        _assert_faults(res["degraded"])
        if "billing" in res["degraded"]:
            assert res["quota"] == DEFAULT_QUOTA, "记账服务挂掉 ⇒ 走默认额度"
        else:
            assert res["quota"] == 50, "记账服务正常 ⇒ 拿到额度"
        if "db" in res["degraded"]:
            assert res["saved"] is False, "订单库连不上 ⇒ 不落库"
        else:
            assert res["saved"] is True, "订单库正常 ⇒ 落库"
    finally:
        srv.shutdown()
        srv.server_close()


def test_place_order_billing_unreachable():
    res = place_order("A2", 1, DB_PORT)
    assert "billing" in res["degraded"], "记账服务不可达必须被认出来"
    assert res["quota"] == DEFAULT_QUOTA
    _assert_faults(res["degraded"])


def test_each_dependency_degrades_on_its_own():
    """两个降级入口各自被直接验证一遍（不经过 place_order 的聚合）。"""
    assert reserve_quota("A3", 1) == DEFAULT_QUOTA
    # db.invalid 永远解析不出来 ⇒ **确定**会走 save_order 的错误处理块，
    # 不管本机 15432 上有没有服务在听。
    assert save_order("A3", DB_PORT, db_host="db.invalid") is False
