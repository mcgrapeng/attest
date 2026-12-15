# -*- coding: utf-8 -*-
"""Python 故障注入补丁 —— 复制成 `sitecustomize.py` 后由 `PYTHONPATH` 前置加载。

两个环境变量（形状由 `fault_inject.py` 钉死，两边不一致的后果是补丁读不到规格、
全部注入静默失效）：

- `ATTEST_FAULT_SPEC`：`{"faults":[{"id","kind","mode","target","after"}, …]}`
- `ATTEST_FAULT_LOG`：观测日志（JSONL）路径，事件键名 `event` / `fault_id` /
  `reason` / `message`，事件类型 `injected` / `asserted` / `unsupported` / `error`

四条硬约束：

1. **target 一律精确匹配**（http 主机名全等、db 端口字符串全等、file 路径前缀）。
   补丁会被目标仓库的测试进程加载，它也是 python 进程 —— 子串或后缀匹配会把
   故障打到宿主自己的请求上。
2. **fail-safe**：整个补丁体包在 try/except 里，任何异常写一条 `error` 事件后静默
   返回，绝不把异常冒给宿主（`sitecustomize` 抛异常会让解释器打出看不懂的警告）。
   规格解析失败时写 `error` 并立即 return（不拦任何东西）。拦截器内部出错时写
   `error` 后退回原始函数。
   **唯一的例外是链式加载的宿主 `sitecustomize`**：它自己的异常原样冒给 Python 的
   `site.execsitecustomize()`（见 `_chain_host_sitecustomize`）—— 吞掉它才是改变
   宿主行为。
3. **拦不到就如实记 `unsupported`**，绝不静默不注入 —— 静默不注入会被下游判成
   「没故障所以绿」。但**同一个故障点不能同时进 `injected` 与 `unsupported`**：
   有可用注入路径时（http.client 那条路永远在）不记 `unsupported`，否则下游会把
   真注入过的故障误判成「没生效」。
4. **宿主自己的超时是唯一出口**：注入的故障不排任何异步动作（不建线程、不设定时器），
   所以「结论给出之后补发一个错误」这件事在结构上就不存在。`timeout` 模式把连接
   换成一端永不写数据的 socketpair —— 宿主自己设的 socket 超时是唯一出口，对端
   提前关连接也拿不到别的结论。

零第三方依赖：只用 Python 标准库；`http.client` / `pathlib` / `socket` / `json` /
`traceback` / `fcntl` / `importlib` 全部**惰性导入**，基线跑（没有规格）时补丁对解释器启动的
负担只有 `builtins` / `errno` / `os` / `sys` / `threading`。

**补丁不得改变未被注入路径的行为**：Python 只导入**第一个**找到的 `sitecustomize`，
补丁前置在 `PYTHONPATH` 上会盖掉宿主自己的那个（Homebrew python 靠它把
site-packages 加进 `sys.path`）⇒ 装完拦截器之后必须链式加载 `sys.path` 上除自己
以外的下一个 `sitecustomize.py`，否则补丁在**没有任何故障注入**的情况下就废掉了
宿主的导入环境。

`after` 的语义：第 `after + 1` 次匹配**起**注入（after=0 ⇒ 第一次就注入）。
注入是持续性的：故障一旦生效，后续每次匹配都继续注入 —— 只注入一次的话，
调用方重试一次就把故障躲过去了，判据会看到「有故障点却没影响」。
"""
import builtins
import errno
import os
import sys
import threading

ENV_SPEC = "ATTEST_FAULT_SPEC"
ENV_LOG = "ATTEST_FAULT_LOG"

PATCH_PATH = os.path.abspath(__file__)
#: 同一个文件的 realpath —— sys.path 上可能有软链 / macOS 的 /var → /private/var，
#: 只比 abspath 会把「自己」认成「宿主」。
PATCH_REAL = os.path.realpath(__file__)

HTTP_MODES = ("timeout", "status_500", "reset")
FILE_MODES = ("write_failed",)

#: impl 返回它 ⇒ 没命中，交给原始函数。
_PASS = object()


class _Handled:
    """impl 返回它 ⇒ 已经处理完，用 `value` 作为返回值（不回落原始函数）。"""

    __slots__ = ("value",)

    def __init__(self, value):
        self.value = value


#: 补丁自己的日志写必须走原始函数 —— 否则 file 类故障会拦到补丁自己写日志，
#: 写不出事件就等于静默失效。
_ORIG_OPEN = builtins.open
_ORIG_OS_OPEN = os.open
_ORIG_OS_WRITE = os.write

_INSTALLED: set[str] = set()
_LOGGED_UNSUPPORTED: set[str] = set()
#: `after` 计数的锁（多线程宿主会并发命中同一个故障点）。
_COUNT_LOCK = threading.Lock()
#: [{spec: {id, kind, mode, target, after}, count: 0}]
_FAULTS: list[dict] = []
_LOG_PATH = ""


def _warn(text: str) -> None:
    """唯一的对外通道：观测中断必须看得见（stderr 也写不了时到此为止）。"""
    try:
        sys.stderr.write("attest: " + text + "\n")
    except Exception:
        pass


def _log_event(ev: dict) -> None:
    """观测日志：**单次 write 一整行** —— 分两次写会被 `parse_log` 静默跳过。

    `O_APPEND` + 一次 `os.write` 让并发进程各写各的行；写不进去时往 stderr 留痕
    （日志写不进去 ⇒ 故障照常注入却什么都没被观测到，静默吞掉等于把观测中断藏起来）。
    """
    if not _LOG_PATH:
        return
    try:
        import json
        line = (json.dumps(ev, ensure_ascii=False) + "\n").encode("utf-8")
        fd = _ORIG_OS_OPEN(_LOG_PATH, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    except Exception as e:
        _warn("观测日志写不进去（%s）：%r" % (_LOG_PATH, e))
        return
    try:
        while line:
            written = _ORIG_OS_WRITE(fd, line)
            if written <= 0:
                # 返回 0 会让下面的切片死循环 —— 宁可不写完也不能把宿主挂住。
                _warn("观测日志只写进一部分（%s）" % _LOG_PATH)
                break
            line = line[written:]
    except Exception as e:
        _warn("观测日志写不进去（%s）：%r" % (_LOG_PATH, e))
    finally:
        try:
            os.close(fd)
        except Exception:
            pass


def _log_error(message: str, fault_id: str = "") -> None:
    _log_event({"event": "error", "fault_id": fault_id, "message": message})


def _log_injected(f: dict) -> None:
    s = f["spec"]
    _log_event({"event": "injected", "fault_id": s["id"],
                "kind": s["kind"], "mode": s["mode"], "target": s["target"]})


def _log_unsupported(f: dict, reason: str) -> None:
    _LOGGED_UNSUPPORTED.add(f["spec"]["id"])
    _log_event({"event": "unsupported", "fault_id": f["spec"]["id"], "reason": reason})


def _should_inject(f: dict) -> bool:
    """第 after + 1 次匹配起注入。

    计数必须加锁：多线程宿主里 `count += 1` 竞态会把 `after` 边界偏一格（两个线程
    同时读到同一个值 ⇒ 该注入的那次没注入）。`_log_event` 本身是安全的（`O_APPEND`
    + 一次 write），影响面只在 `after` 精度。
    """
    with _COUNT_LOCK:
        f["count"] += 1
        return f["count"] > f["spec"]["after"]


def _pick(kind: str, modes, matches):
    """第一个「匹配且该注入」的故障点；没匹配的不计数。"""
    for f in _FAULTS:
        s = f["spec"]
        if s["kind"] != kind or s["mode"] not in modes:
            continue
        if not matches(s):
            continue
        if _should_inject(f):
            return f
    return None


def _wrap(orig, impl):
    """包一层拦截器：补丁自己出错 ⇒ 记 error 并退回原始函数；注入的故障由 impl
    **返回**（异常实例）再由这里抛出 —— 这样注入的故障不会被当成补丁 bug 吞掉。"""
    def wrapper(*args, **kw):
        try:
            out = impl(args, kw)
        except Exception as e:
            _log_error("拦截器异常：%r" % (e,))
            return orig(*args, **kw)
        if out is _PASS:
            return orig(*args, **kw)
        if isinstance(out, _Handled):
            return out.value
        if isinstance(out, BaseException):
            raise out
        return out
    return wrapper


def _caller_of() -> str:
    """栈里第一个非补丁文件的路径 —— `asserted` 事件的 `by`。"""
    try:
        import traceback
        for fr in reversed(traceback.extract_stack()):
            if os.path.abspath(fr.filename) != PATCH_PATH:
                return fr.filename
    except Exception:
        pass
    return ""


# ------------------------------------------------------------------ 规格


def _load_spec(raw: str):
    import json
    try:
        data = json.loads(raw)
    except Exception as e:
        _log_error("规格不是合法 JSON：%r" % (e,))
        return None
    rows = data.get("faults") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        _log_error("规格缺 faults 数组")
        return None
    out = []
    for i, r in enumerate(rows):
        after = 0 if not isinstance(r, dict) or "after" not in r else r.get("after")
        ok = (isinstance(r, dict)
              and isinstance(r.get("id"), str) and r["id"]
              and isinstance(r.get("kind"), str) and r["kind"]
              and isinstance(r.get("mode"), str) and r["mode"]
              and isinstance(r.get("target"), str) and r["target"]
              and isinstance(after, int) and not isinstance(after, bool) and after >= 0)
        if not ok:
            # fail-safe：一条不合法就整份作废，不拦任何东西（下游看到 error 会阻塞）。
            fid = r.get("id") if isinstance(r, dict) and isinstance(r.get("id"), str) else ""
            _log_error("规格第 %d 条不合法（缺 id/kind/mode/target，或 after 不是非负整数）" % (i + 1), fid)
            return None
        out.append({"spec": {"id": r["id"], "kind": r["kind"], "mode": r["mode"],
                             "target": r["target"], "after": after,
                             "real": _realpath(r["target"])},
                    "count": 0})
    return out


# ------------------------------------------------------------------ http


def _host_of(conn) -> str:
    h = getattr(conn, "host", "") or ""
    if not isinstance(h, str):
        return ""
    h = h.strip().lower()
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    return h


def _close(sock) -> None:
    if sock is not None:
        try:
            sock.close()
        except Exception:
            pass


def _decide_http(conn) -> None:
    """一次请求的注入决策 —— 挂在 `putrequest` 上，一个请求只跑一次。

    `putrequest` 是「一次请求」的可靠边界（头 + 体会有多次 `send`，按 `send` 计数
    会把 `after` 语义弄坏）。urllib3 的 `putrequest` 走 `super()`，所以 requests
    也被这一层覆盖（实测 urllib3 2.8.0）。
    """
    import socket as _socket

    host = _host_of(conn)
    f = _pick("http", HTTP_MODES, lambda s: s["target"] == host) if host else None
    if f is None:
        conn._attest_mode = None
        return
    mode = f["spec"]["mode"]
    old = getattr(conn, "sock", None)
    if mode == "reset":
        conn._attest_mode = None
        _close(old)
        conn.sock = None
        _log_injected(f)
        raise ConnectionResetError(errno.ECONNRESET, "attest 注入：http reset")

    # 换成一端永不写数据的 socketpair：不真连、不碰真实服务器，对端提前关连接也
    # 拿不到别的结论 —— 宿主自己设的 socket 超时是 timeout 故障的唯一出口。
    srv, cli = _socket.socketpair()
    try:
        cli.settimeout(getattr(conn, "timeout", None))
    except Exception:
        pass
    if mode == "status_500":
        body = b"attest injected fault"
        srv.sendall(b"HTTP/1.1 500 Internal Server Error\r\n"
                    b"Content-Type: text/plain\r\n"
                    b"Content-Length: %d\r\n"
                    b"Connection: close\r\n\r\n" % len(body) + body)
    # 构造成功之后才记 injected —— 构造抛错时宿主根本遇不到故障，不能声称注入过。
    conn.sock = cli
    conn._attest_peer = srv  # 留着引用：被 GC 掉的话对端会读到 EOF
    conn._attest_mode = mode
    _close(old)
    _log_injected(f)


def _http_send_impl(args, kw):
    """本请求已注入 ⇒ 请求字节一律吞掉（不真发，也就不会把 socketpair 写满）。"""
    if getattr(args[0], "_attest_mode", None):
        return _Handled(None)
    return _PASS


def _install_http() -> None:
    http_faults = [f for f in _FAULTS if f["spec"]["kind"] == "http"]
    if not http_faults:
        return
    try:
        import http.client as _hc
        cls = getattr(_hc, "HTTPConnection", None)
        orig_put = getattr(cls, "putrequest", None) if cls is not None else None
        orig_send = getattr(cls, "send", None) if cls is not None else None
    except Exception as e:
        for f in http_faults:
            _log_unsupported(f, "http.client 不可用（%r），http 故障拦不到" % (e,))
        return
    if not callable(orig_put) or not callable(orig_send):
        for f in http_faults:
            _log_unsupported(f, "http.client.HTTPConnection 的 putrequest/send 不可用，"
                                "http 故障拦不到")
        return

    def putrequest(*args, **kw):
        conn = args[0]
        # 先让原始 putrequest 跑：它抛错就说明这不是一次真请求，不该注入也不该记数。
        out = orig_put(*args, **kw)
        try:
            _decide_http(conn)
        except ConnectionResetError:
            raise  # 注入的故障，原样抛给宿主
        except Exception as e:
            _log_error("拦截器异常：%r" % (e,))
            conn._attest_mode = None
        return out

    cls.putrequest = putrequest
    cls.send = _wrap(orig_send, _http_send_impl)
    # 键在拦截器真正装上之后才加 —— 否则收尾循环会把「没装上」当成「装上了」。
    for mode in HTTP_MODES:
        _INSTALLED.add("http:" + mode)


# ------------------------------------------------------------------ db


def _port_of_addr(addr) -> str:
    if isinstance(addr, tuple) and len(addr) >= 2:
        return str(addr[1])
    return ""


def _connect_impl(args, kw):
    addr = args[1] if len(args) > 1 else kw.get("address")
    port = _port_of_addr(addr)
    if not port:
        return _PASS
    f = _pick("db", ("connect_refused",), lambda s: s["target"] == port)
    if f is None:
        return _PASS
    _log_injected(f)
    return ConnectionRefusedError(errno.ECONNREFUSED, "attest 注入：connect_refused %s" % port)


def _connect_ex_impl(args, kw):
    addr = args[1] if len(args) > 1 else kw.get("address")
    port = _port_of_addr(addr)
    if not port:
        return _PASS
    f = _pick("db", ("connect_refused",), lambda s: s["target"] == port)
    if f is None:
        return _PASS
    _log_injected(f)
    return _Handled(errno.ECONNREFUSED)  # connect_ex 不抛，返回 errno


def _port_of_cursor(cursor) -> str:
    """从游标/连接上读端口；读不到就返回空串（不匹配 ⇒ 宁可浮现为「没注入」也不误伤）。"""
    for obj in (getattr(cursor, "connection", None), cursor):
        if obj is None:
            continue
        for holder in (getattr(obj, "info", None), obj):
            if holder is None:
                continue
            port = getattr(holder, "port", None)
            if port is not None:
                return str(port)
    return ""


#: 已经拦过的游标类 —— 同一个类被两个模块暴露时只包一层。
_PATCHED_CURSORS: set = set()


def _install_query_failed() -> None:
    """给带端口的驱动装 `Cursor.execute` 拦截；装不上就如实记 `unsupported`。

    三件事不能出错：

    1. **赋值本身会抛**：`psycopg` / `psycopg2` 暴露的 `Cursor` 是 C 扩展类型，
       `cursor.execute = …` 抛 `TypeError: can't set attributes of built-in/extension type`。
       不接住的话异常会一路冒到模块级 handler，`_install_file()` 与收尾的 `unsupported`
       清扫都不会执行 ⇒ 只装了一半的故障集（file 故障静默没装上）。
    2. **每个游标类只包一层**：两个 `db query_failed` 故障不该在同一个 `execute` 上叠
       N 层 wrapper（共享端口时只有最后一个故障的错误会浮现）。
    3. **`sqlite3` 只探测、不拦**：嵌入式驱动没有端口可匹配 target，无条件拦会误伤宿主
       自己的所有 sqlite 查询。但 reason 必须点名它，否则下游分不清「只有 sqlite」与
       「根本没有 DB 驱动」。
    """
    import importlib

    faults = [f for f in _FAULTS
              if f["spec"]["kind"] == "db" and f["spec"]["mode"] == "query_failed"]
    if not faults:
        return

    patched = 0
    missing: list[str] = []
    for name in ("psycopg", "psycopg2"):
        try:
            mod = importlib.import_module(name)
        except Exception as e:
            missing.append("%s（%r）" % (name, e))
            continue
        cursor = getattr(mod, "Cursor", None)
        if cursor is None:
            cursor = getattr(getattr(mod, "extensions", None), "cursor", None)
        orig = getattr(cursor, "execute", None) if cursor is not None else None
        if not callable(orig):
            missing.append("%s（没有可拦的 Cursor.execute）" % name)
            continue
        if cursor in _PATCHED_CURSORS:
            patched += 1  # 同一个游标类已经被前面的模块拦过了
            continue
        err_cls = (getattr(mod, "OperationalError", None) or getattr(mod, "Error", None)
                   or RuntimeError)

        def impl(args, kw, _err=err_cls):
            port = _port_of_cursor(args[0])
            for f in faults:
                if port != f["spec"]["target"] or not _should_inject(f):
                    continue
                _log_injected(f)
                return _err("attest 注入：query_failed")
            return _PASS

        try:
            cursor.execute = _wrap(orig, impl)
        except Exception as e:
            # C 扩展类型拒绝属性赋值 —— 这个驱动拦不了，但绝不能让异常中止剩下的安装。
            missing.append("%s（拦不了：%r）" % (name, e))
            continue
        _PATCHED_CURSORS.add(cursor)
        patched += 1

    if patched:
        _INSTALLED.add("db:query_failed")
        return

    try:
        import sqlite3  # noqa: F401
        embedded = "；sqlite3 可导入，但它是嵌入式驱动，没有端口可匹配 target，拦不了"
    except Exception as e:
        embedded = "；sqlite3 也不可用（%r）" % (e,)
    for f in faults:
        _log_unsupported(f, "目标仓库找不到可拦的带端口驱动（%s）%s，db query_failed 拦不到"
                         % ("、".join(missing), embedded))


def _install_db() -> None:
    import socket as _socket

    refused = [f for f in _FAULTS
               if f["spec"]["kind"] == "db" and f["spec"]["mode"] == "connect_refused"]
    if refused:
        cls = _socket.socket
        orig = getattr(cls, "connect", None)
        if callable(orig):
            cls.connect = _wrap(orig, _connect_impl)
            orig_ex = getattr(cls, "connect_ex", None)
            if callable(orig_ex):
                cls.connect_ex = _wrap(orig_ex, _connect_ex_impl)
            _INSTALLED.add("db:connect_refused")
        else:
            for f in refused:
                _log_unsupported(f, "socket.socket.connect 不可用，db connect_refused 拦不到")
    for f in _FAULTS:
        if f["spec"]["kind"] == "db" and f["spec"]["mode"] == "query_failed":
            _install_query_failed()
            break


# ------------------------------------------------------------------ file


def _realpath(p: str) -> str:
    try:
        return os.path.realpath(p)
    except Exception:
        return p


def _path_of(p) -> str:
    if isinstance(p, int):
        return ""  # fd
    if isinstance(p, str):
        return p
    try:
        p = os.fspath(p)
    except Exception:
        return ""
    if isinstance(p, bytes):
        return p.decode("utf-8", "replace")
    return p if isinstance(p, str) else ""


def _path_hit(path: str, spec: dict) -> bool:
    """路径**边界**匹配（不是裸前缀）。

    第二道比对走 realpath：macOS 上 `/var` → `/private/var`，宿主给的路径与
    `os.write` 从 fd 反解出来的路径可能差一层；不补这一道的话 `os.write` 那条路
    会静默不注入。

    **按路径边界判，不是裸前缀**：裸前缀会把 `/var/lib/application/x` 判成
    在 `/var/lib/app` 之下（`startswith` 为真）⇒ 故障打在了**别的目录**上。
    口径：要么完全相等，要么落在 `root + '/'` 之下。
    """
    if not path:
        return False
    if _under_root(path, spec["target"]):
        return True
    return _under_root(_realpath(path), spec["real"])


def _under_root(s: str, root: str) -> bool:
    """`s` 在 `root` 之下吗（含 root 本身）—— 按**路径边界**判。

    `root` 带不带尾斜杠都认（计划里两种写法都有）。
    """
    if not s or not root:
        return False
    if s == root:
        return True
    r = root if root.endswith("/") else root + "/"
    return s.startswith(r)


def _is_write_mode(mode) -> bool:
    return isinstance(mode, str) and any(c in mode for c in "wax+")


def _file_fault(path: str):
    if not path:
        return None
    return _pick("file", FILE_MODES, lambda s: _path_hit(path, s))


def _open_impl(args, kw):
    mode = kw.get("mode", args[1] if len(args) > 1 else "r")
    if not _is_write_mode(mode):
        return _PASS
    path = _path_of(args[0] if args else kw.get("file"))
    f = _file_fault(path)
    if f is None:
        return _PASS
    _log_injected(f)
    return OSError(errno.EIO, "attest 注入：write_failed", path)


def _path_open_impl(args, kw):
    """`pathlib.Path.open` —— `Path.write_text` / `write_bytes` 走的是 `io.open`，
    拦 `builtins.open` 拦不到它们，所以必须单独拦这一层。"""
    mode = kw.get("mode", args[1] if len(args) > 1 else "r")
    if not _is_write_mode(mode):
        return _PASS
    path = _path_of(args[0])
    f = _file_fault(path)
    if f is None:
        return _PASS
    _log_injected(f)
    return OSError(errno.EIO, "attest 注入：write_failed", path)


def _fd_path(fd) -> str:
    try:
        fd = int(fd)
    except Exception:
        return ""
    try:
        return os.readlink("/proc/self/fd/%d" % fd)  # Linux
    except Exception:
        pass
    try:
        import fcntl
        raw = fcntl.fcntl(fd, fcntl.F_GETPATH, b"\0" * 1024)  # macOS
        return raw.split(b"\0", 1)[0].decode("utf-8", "replace")
    except Exception:
        return ""


def _os_write_impl(args, kw):
    """`os.write(fd, …)` 只拿得到 fd —— 解析不出路径就放行（宁可漏注入也不误伤）。"""
    path = _fd_path(args[0] if args else kw.get("fd"))
    f = _file_fault(path)
    if f is None:
        return _PASS
    _log_injected(f)
    return OSError(errno.EIO, "attest 注入：write_failed", path)


def _install_file() -> None:
    if not any(f["spec"]["kind"] == "file" for f in _FAULTS):
        return
    builtins.open = _wrap(_ORIG_OPEN, _open_impl)
    os.write = _wrap(_ORIG_OS_WRITE, _os_write_impl)
    _INSTALLED.add("file:write_failed")
    try:
        import pathlib
        orig = getattr(pathlib.Path, "open", None)
        if callable(orig):
            pathlib.Path.open = _wrap(orig, _path_open_impl)
    except Exception as e:
        # pathlib 那条路装不上 ⇒ 走 pathlib 的宿主会静默不注入，必须留痕。
        _log_error("pathlib 拦截装不上：%r" % (e,))


# ------------------------------------------------------------------ 入口


def _assert_fault(fault_id) -> None:
    try:
        _log_event({"event": "asserted",
                    "fault_id": "" if fault_id is None else str(fault_id),
                    "by": _caller_of()})
    except Exception:
        pass  # 断言入口也不能把异常冒给宿主


def _main() -> None:
    global _LOG_PATH
    # 断言入口先挂上：规格解析失败时宿主仍要能调用它，不能因为补丁早退就把
    # AttributeError 冒给宿主。它不拦任何东西。
    builtins.__attest_assert_fault = _assert_fault
    _LOG_PATH = os.environ.get(ENV_LOG, "") or ""
    raw = os.environ.get(ENV_SPEC)
    if not raw:
        return  # 基线跑：没有规格 ⇒ 什么都不拦
    if not _LOG_PATH:
        # 没有日志路径就无从记录观测，注入了也只会被判成「没故障」—— 不拦。
        _warn("ATTEST_FAULT_LOG 未设置，故障补丁不注入")
        return
    faults = _load_spec(raw)
    if faults is None:
        return
    _FAULTS.extend(faults)

    _install_http()
    _install_db()
    _install_file()

    for f in _FAULTS:
        key = f["spec"]["kind"] + ":" + f["spec"]["mode"]
        if key in _INSTALLED or f["spec"]["id"] in _LOGGED_UNSUPPORTED:
            continue
        _log_unsupported(f, "补丁不认识 " + key)


def _chain_host_sitecustomize() -> None:
    """链式加载 `sys.path` 上除自己以外的下一个 `sitecustomize.py`。

    Python 只导入**第一个**找到的 `sitecustomize` —— 补丁前置在 `PYTHONPATH` 上会
    盖掉宿主自己的那个（Homebrew python 靠它把 site-packages 加进 `sys.path`），
    那样补丁在**没有任何故障注入**的情况下就改掉了宿主的导入环境（实测：pytest
    起不来、零事件）。这里在装完拦截器之后把下一个补上。

    **宿主 sitecustomize 自己抛的异常原样抛出**（不吞、不改写、不记成补丁的
    `error` 事件）：Python 的 `site.execsitecustomize()` 会接住它，打出与没有补丁时
    逐字相同的 `Error in sitecustomize; set PYTHONVERBOSE for traceback:` 并继续
    启动 —— 吞掉它、或者把它改写成补丁自己的 error 事件，才是改变宿主行为。
    因此这里只有「找文件 / 造 spec」这些**我们自己的**步骤被接住。
    """
    try:
        import importlib.util
    except Exception:
        return
    mine = (PATCH_PATH, PATCH_REAL)
    for entry in list(sys.path):
        try:
            cand = os.path.join(entry or os.curdir, "sitecustomize.py")
            if not os.path.isfile(cand):
                continue
            if os.path.abspath(cand) in mine or os.path.realpath(cand) in mine:
                continue
            spec = importlib.util.spec_from_file_location("sitecustomize", cand)
            if spec is None or spec.loader is None:
                continue
            module = importlib.util.module_from_spec(spec)
        except Exception:
            continue
        spec.loader.exec_module(module)      # 宿主代码的异常原样冒出去
        return


try:
    _main()
except Exception as e:  # noqa: BLE001 —— sitecustomize 绝不能把异常冒给宿主
    try:
        _log_error("补丁加载异常：%r" % (e,))
    except Exception:
        pass

# 链式加载宿主自己的 sitecustomize —— 故意放在补丁的兜底 try **之外**：
# 宿主代码的异常必须原样冒给 Python 的 site.execsitecustomize()（见函数文档）。
_chain_host_sitecustomize()
