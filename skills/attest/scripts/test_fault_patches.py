#!/usr/bin/env python3
"""Node（fault_patch_node.js）与 Python（fault_patch_python.py）注入补丁的回归测试。

这个维度最容易出的 bug 是**静默失效**：补丁没生效、故障没注入、测试照样绿。
所以每个用例都起**真实子进程**（Node 用 `NODE_OPTIONS=--require <补丁>`，Python 用
`PYTHONPATH=<含 sitecustomize.py 的临时目录>`），并且一律用 `fault_inject.parse_log`
读观测日志 —— 补丁写的事件必须能被下游读出来。

盯六件事：

1. **三类故障真注入** —— http / db / file 各有命中用例，log 里有 `injected`。
2. **target 精确匹配** —— 不匹配的目标（`billing.internal` vs `127.0.0.1`）
   不许被拦，否则会把故障打到 npm / vitest 这些宿主自己的请求上。
3. **拦不到就记 `unsupported`** —— 目标仓库没装 `pg` / 没有可用驱动时必须如实记，
   不能静默不注入（那会被下游判成「没故障所以绿」）；但**同一个故障点不许同时进
   `injected` 与 `unsupported`**。
4. **fail-safe** —— 规格是坏 JSON 时宿主照常跑完，log 里有一条 `error`；
   基线跑（没有规格）补丁必须是完全静默的 no-op。
5. **`after` 语义** —— 第 `after + 1` 次匹配起注入。
6. **补丁不写目标仓库** —— 跑完模拟的目标仓库目录必须还是空的。

    python3 skills/attest/scripts/test_fault_patches.py
"""
from __future__ import annotations

# **这不是 pytest 用例文件**（2026-12-29）：本文件是脚本式的 ——
# `python3 test_xxx.py` 从 main() 里带参数调这些函数。pytest 会把导入的
# 生产函数（`test_case_names(root, path)`）与带 `url` / `port` 参数的辅助
# 函数误收成用例，报「fixture 'url' not found」。加上这行让 pytest 跳过本
# 模块，脚本入口不变。
__test__ = False


import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from fault_inject import (  # noqa: E402
    ENV_LOG,
    ENV_SPEC,
    NODE_PATCH_NAME,
    PYTHON_PATCH_NAME,
    FaultSpec,
    dump_spec,
    node_patch_path,
    parse_log,
    python_patch_path,
)

FAILURES: list[str] = []
TMPDIRS: list[Path] = []


def expect(cond: bool, label: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        FAILURES.append(label)


def mkdtemp(prefix: str) -> Path:
    p = Path(tempfile.mkdtemp(prefix=prefix))
    TMPDIRS.append(p)
    return p


# ---------------------------------------------------------------- 夹具

#: 脚本与状态放这里；REPO 是模拟的「目标仓库」，补丁不许往里写任何东西。
ROOT = mkdtemp("attest-fault-patch-")
SCRIPTS = ROOT / "scripts"
STATE = ROOT / "state"
REPO = ROOT / "repo"
for _d in (SCRIPTS, STATE, REPO):
    _d.mkdir()

#: Python 补丁以 `sitecustomize.py` 的形式加载：复制进临时目录，运行时排在
#: `PYTHONPATH` **最前面**（排在后面会被目标仓库自己的 sitecustomize.py 盖掉）。
PY_PATCH_DIR = mkdtemp("attest-py-patch-")
# 补丁文件不在就让后面的用例自己失败（不许在 import 阶段把整套测试撞崩）。
if python_patch_path().is_file():
    shutil.copyfile(python_patch_path(), PY_PATCH_DIR / "sitecustomize.py")


def write_script(name: str, text: str) -> Path:
    p = SCRIPTS / name
    p.write_text(text, encoding="utf-8")
    return p


def spec_of(fid: str, kind: str, mode: str, target: str, after: int = 0) -> str:
    """用 `dump_spec` 造规格 —— 补丁读的就是它钉死的那个形状。"""
    return dump_spec([FaultSpec(id=fid, kind=kind, mode=mode,
                                target=target, after=after)])


def _as_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def run_node(script: Path, *, spec: str | None, log: Path | None,
             args: tuple[str, ...] = (), timeout: float = 20.0,
             cwd: Path | None = None, pre_require: Path | None = None
             ) -> tuple[subprocess.CompletedProcess, float]:
    env = dict(os.environ)
    env.pop("NODE_OPTIONS", None)
    # pre_require 排在补丁前面 —— 用来模拟「Node 没有全局 fetch」这类环境差异。
    requires = [pre_require, node_patch_path()]
    env["NODE_OPTIONS"] = " ".join(f'--require "{p}"' for p in requires if p)
    if spec is None:
        env.pop(ENV_SPEC, None)
    else:
        env[ENV_SPEC] = spec
    if log is None:
        env.pop(ENV_LOG, None)
    else:
        env[ENV_LOG] = str(log)
    # 机器上全局装的驱动不该混进「目标仓库没有 pg」这条用例。
    env["NODE_PATH"] = ""
    started = time.monotonic()
    try:
        proc = subprocess.run(["node", str(script), *args], capture_output=True,
                              text=True, encoding="utf-8", env=env,
                              cwd=str(cwd or REPO), timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        # 宿主挂住（补丁没拦住、请求真的挂着）也要走断言失败，不许把异常抛出去；
        # 已经捕获的输出必须留着 —— 挂住的用例正是最难查的那种失败。
        proc = subprocess.CompletedProcess(
            args=["node"], returncode=-1,
            stdout=_as_text(exc.stdout), stderr=_as_text(exc.stderr) or f"TIMEOUT after {timeout}s")
    return proc, time.monotonic() - started


class _Ok(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 —— BaseHTTPRequestHandler 的约定
        body = b"ok"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802 —— Python 侧的 after 用例要发带体的请求
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        self.do_GET()

    def log_message(self, *args: object) -> None:
        pass


def start_server() -> tuple[HTTPServer, str]:
    srv = HTTPServer(("127.0.0.1", 0), _Ok)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/"


def free_port() -> int:
    """一个当前没人监听的端口（备用）。"""
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])
    finally:
        s.close()


SCRIPT_FETCH = """
const url = process.argv[2];
(async () => {
  try {
    const res = await fetch(url);
    console.log('STATUS:' + res.status);
  } catch (e) {
    console.log('ERR:' + ((e && e.name) || 'Error'));
    process.exitCode = 7;
  }
})();
"""

SCRIPT_FETCH_TIMEOUT = """
const url = process.argv[2];
(async () => {
  try {
    const res = await fetch(url, { signal: AbortSignal.timeout(1500) });
    console.log('STATUS:' + res.status);
  } catch (e) {
    console.log('ERR:' + ((e && e.name) || 'Error'));
    process.exitCode = 3;
  }
})();
"""

SCRIPT_HTTP_REQUEST = """
const http = require('http');
const req = http.request(process.argv[2], (res) => {
  console.log('STATUS:' + res.statusCode);
  res.resume();
  res.on('end', () => console.log('END'));
});
req.on('error', (e) => { console.log('ERR:' + (e.code || e.message)); process.exitCode = 4; });
req.end();
"""

SCRIPT_HTTP_REQUEST_SIGNAL = """
const http = require('http');
const req = http.request(process.argv[2], { signal: AbortSignal.timeout(800) }, (res) => {
  console.log('STATUS:' + res.statusCode);
  res.resume();
});
req.on('error', (e) => {
  console.log('ERR:' + (e.name || '') + ':' + (e.code || ''));
  process.exitCode = 8;
});
req.end();
"""

SCRIPT_HTTP_REQUEST_SETTIMEOUT = """
const http = require('http');
const req = http.request(process.argv[2], (res) => {
  console.log('STATUS:' + res.statusCode);
  res.resume();
});
req.setTimeout(5000, () => { console.log('TIMEOUT-EVENT'); });
req.on('error', (e) => { console.log('ERR:' + (e.code || e.message)); process.exitCode = 4; });
req.end();
"""

SCRIPT_FETCH_REQUEST_SIGNAL = """
const url = process.argv[2];
(async () => {
  try {
    const res = await fetch(new Request(url, { signal: AbortSignal.timeout(800) }));
    console.log('STATUS:' + res.status);
  } catch (e) {
    console.log('ERR:' + ((e && e.name) || 'Error'));
    process.exitCode = 9;
  }
})();
"""

SCRIPT_NET_CONNECT = """
const net = require('net');
const s = net.connect(Number(process.argv[2]), '127.0.0.1');
s.on('error', (e) => { console.log('ERR:' + (e.code || e.message)); process.exitCode = 5; });
s.on('connect', () => { console.log('CONNECTED'); });
"""

SCRIPT_LATE_ABORT_WITH_LISTENER = """
const http = require('http');
const req = http.request(process.argv[2], { signal: AbortSignal.timeout(300) }, (res) => {
  console.log('STATUS:' + res.statusCode);
  res.resume();
  res.on('end', () => console.log('END'));
});
req.on('error', (e) => { console.log('LATE-ERROR:' + (e.name || e.code)); process.exitCode = 10; });
req.end();
setTimeout(() => { console.log('SURVIVED'); }, 700);
"""

SCRIPT_LATE_ABORT_NO_LISTENER = """
const http = require('http');
const req = http.request(process.argv[2], { signal: AbortSignal.timeout(300) }, (res) => {
  console.log('STATUS:' + res.statusCode);
  res.resume();
});
req.end();
setTimeout(() => { console.log('SURVIVED'); }, 700);
"""

SCRIPT_LATE_ABORT_AFTER_DESTROY = """
const http = require('http');
const req = http.request(process.argv[2], { signal: AbortSignal.timeout(300) }, (res) => {
  console.log('STATUS:' + res.statusCode);
  res.resume();
});
req.on('error', (e) => { console.log('LATE-ERROR:' + (e.name || e.code)); process.exitCode = 10; });
req.destroy();
setTimeout(() => { console.log('SURVIVED'); }, 700);
"""

SCRIPT_PG = """
const { Client, Pool } = require('pg');
const port = Number(process.argv[2]);
new Client({ port }).query('SELECT 1', (err) => {
  console.log('CLIENT:' + (err ? 'ERR:' + err.code : 'OK'));
});
new Pool({ port }).query('SELECT 2').then(
  () => console.log('POOL:OK'),
  (err) => console.log('POOL:ERR:' + err.code),
);
"""

#: 假 pg —— 只为把 query_failed 的**注入**路径测到（本机没装真 pg）。
FAKE_PG = """
'use strict';
class Client {
  constructor(opts) { this.connectionParameters = Object.assign({ port: 5432 }, opts); }
  query(text, cb) {
    if (typeof cb === 'function') { process.nextTick(cb, null, { rows: [] }); return; }
    return Promise.resolve({ rows: [] });
  }
}
class Pool {
  constructor(opts) { this.options = Object.assign({ port: 5432 }, opts); }
  query(text, cb) {
    if (typeof cb === 'function') { process.nextTick(cb, null, { rows: [] }); return; }
    return Promise.resolve({ rows: [] });
  }
}
module.exports = { Client, Pool };
"""

SCRIPT_NO_FETCH = "delete globalThis.fetch;\n"

SCRIPT_WRITE = """
const fs = require('fs');
for (const p of process.argv.slice(2)) {
  try {
    fs.writeFileSync(p, 'x');
    console.log('WROTE:' + require('path').basename(p));
  } catch (e) {
    console.log('ERR:' + (e.code || e.message));
    process.exitCode = 6;
  }
}
"""

SCRIPT_OK = "console.log('OK');\n"

SCRIPT_ASSERT = """
globalThis.__attest_assert_fault('F1');
console.log('OK');
"""

SCRIPT_BASELINE = """
const url = process.argv[2];
(async () => {
  console.log('ASSERT_ENTRY:' + typeof globalThis.__attest_assert_fault);
  try {
    const res = await fetch(url);
    console.log('STATUS:' + res.status);
  } catch (e) {
    console.log('ERR:' + ((e && e.name) || 'Error'));
    process.exitCode = 7;
  }
})();
"""


def raw_events(log: Path) -> list[dict]:
    """直接读原始行 —— parse_log 丢掉的多余键（`by`）在这里看。"""
    if not log.exists():
        return []
    out = []
    for line in log.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict):
            out.append(ev)
    return out


# ---------------------------------------------------------------- Python 夹具


def run_python(script: Path, *, spec: str | None, log: Path | None,
               args: tuple[str, ...] = (), timeout: float = 20.0,
               cwd: Path | None = None, extra_path: tuple[Path, ...] = ()
               ) -> tuple[subprocess.CompletedProcess, float]:
    env = dict(os.environ)
    # 不继承父进程的 PYTHONPATH：机器上全局装的驱动不该混进「目标仓库没有驱动」那条用例。
    env.pop("PYTHONPATH", None)
    # 补丁目录必须排在最前面 —— 排在后面的话目标仓库自己的 sitecustomize.py 会盖掉它。
    env["PYTHONPATH"] = os.pathsep.join(
        [str(PY_PATCH_DIR), *(str(p) for p in extra_path)])
    if spec is None:
        env.pop(ENV_SPEC, None)
    else:
        env[ENV_SPEC] = spec
    if log is None:
        env.pop(ENV_LOG, None)
    else:
        env[ENV_LOG] = str(log)
    started = time.monotonic()
    try:
        proc = subprocess.run([sys.executable, str(script), *args], capture_output=True,
                              text=True, encoding="utf-8", env=env,
                              cwd=str(cwd or REPO), timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        # 宿主挂住（timeout 故障把没设超时的宿主挂住）也要走断言失败，不许把异常抛出去。
        proc = subprocess.CompletedProcess(
            args=["python3"], returncode=-1,
            stdout=_as_text(exc.stdout), stderr=_as_text(exc.stderr) or f"TIMEOUT after {timeout}s")
    return proc, time.monotonic() - started


def python_has_module(name: str) -> bool:
    """子进程（与补丁同一个 sys.path 形状）能不能 import 到。"""
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.pop(ENV_SPEC, None)
    env.pop(ENV_LOG, None)
    try:
        proc = subprocess.run([sys.executable, "-c", f"import {name}"], capture_output=True,
                              text=True, env=env, cwd=str(REPO), timeout=20)
    except subprocess.TimeoutExpired:
        return False
    return proc.returncode == 0


PY_SCRIPT_HTTP = """
import http.client
import sys
import time
started = time.monotonic()
conn = http.client.HTTPConnection("127.0.0.1", int(sys.argv[1]), timeout=1.5)
try:
    conn.request("GET", "/")
    res = conn.getresponse()
    print("STATUS:%s" % res.status)
    print("BODY:%s" % res.read().decode())
except Exception as e:
    print("ERR:%s" % type(e).__name__)
    print("ELAPSED:%.2f" % (time.monotonic() - started))
    sys.exit(3)
"""

PY_SCRIPT_HTTP_NO_TIMEOUT = """
import http.client
import sys
conn = http.client.HTTPConnection("127.0.0.1", int(sys.argv[1]))
conn.request("GET", "/")
print("STATUS:%s" % conn.getresponse().status)
"""

PY_SCRIPT_HTTP_LATE = """
import http.client
import sys
import time
conn = http.client.HTTPConnection("127.0.0.1", int(sys.argv[1]), timeout=1.5)
try:
    conn.request("GET", "/")
    res = conn.getresponse()
    print("STATUS:%s" % res.status)
    print("BODY:%s" % res.read().decode())
except Exception as e:
    print("ERR:%s" % type(e).__name__)
conn.close()
time.sleep(0.6)
print("SURVIVED")
"""

PY_SCRIPT_HTTP_CLOSED_FIRST = """
import http.client
import sys
import time
conn = http.client.HTTPConnection("127.0.0.1", int(sys.argv[1]), timeout=1.5)
conn.request("GET", "/")
conn.close()
time.sleep(0.6)
print("SURVIVED")
"""

PY_SCRIPT_HTTP_POST_TWICE = """
import http.client
import sys
conn = http.client.HTTPConnection("127.0.0.1", int(sys.argv[1]), timeout=2)
for i in range(2):
    try:
        conn.request("POST", "/", body=b"hello")
        res = conn.getresponse()
        res.read()
        print("REQ%d:STATUS:%s" % (i, res.status))
    except Exception as e:
        print("REQ%d:ERR:%s" % (i, type(e).__name__))
"""

PY_SCRIPT_DB_CONNECT = """
import socket
import sys
try:
    s = socket.create_connection(("127.0.0.1", int(sys.argv[1])))
    print("CONNECTED")
    s.close()
except Exception as e:
    print("ERR:%s:%s" % (type(e).__name__, e.errno))
    sys.exit(5)
"""

PY_SCRIPT_FILE_ALL = """
import os
import pathlib
import sys
p = sys.argv[1]
try:
    with open(p, "w") as f:
        f.write("x")
    print("WROTE-OPEN")
except OSError as e:
    print("ERR-OPEN:%s:%s" % (type(e).__name__, e.errno))
try:
    pathlib.Path(p + ".path").write_text("x")
    print("WROTE-PATH")
except OSError as e:
    print("ERR-PATH:%s:%s" % (type(e).__name__, e.errno))
try:
    fd = os.open(p + ".fd", os.O_WRONLY | os.O_CREAT, 0o644)
    try:
        os.write(fd, b"x")
    finally:
        os.close(fd)
    print("WROTE-FD")
except OSError as e:
    print("ERR-FD:%s:%s" % (type(e).__name__, e.errno))
try:
    open(p, "r")
except FileNotFoundError:
    print("READ-PASSED")
except OSError as e:
    print("ERR-READ:%s:%s" % (type(e).__name__, e.errno))
"""

PY_SCRIPT_FILE_WRITE = """
import os
import sys
for p in sys.argv[1:]:
    try:
        with open(p, "w") as f:
            f.write("x")
        print("WROTE:%s" % os.path.basename(p))
    except OSError as e:
        print("ERR:%s:%s" % (type(e).__name__, e.errno))
        sys.exit(6)
"""

PY_SCRIPT_REQUESTS = """
import sys
import requests
try:
    res = requests.get(sys.argv[1], timeout=1.5)
    print("STATUS:%s" % res.status_code)
except Exception as e:
    print("ERR:%s" % type(e).__name__)
    sys.exit(9)
"""

PY_SCRIPT_PSYCOPG = """
import sys
import psycopg2
cur = psycopg2.Cursor(int(sys.argv[1]))
try:
    cur.execute("SELECT 1")
    print("EXEC:OK")
except Exception as e:
    print("EXEC:ERR:%s" % type(e).__name__)
    sys.exit(11)
"""

PY_SCRIPT_OK = "print('OK')\n"

#: 证明补丁真的加载了（断言入口在）+ 写一次文件（证明 file 故障装上了）。
PY_SCRIPT_PROBE_ENTRY = """
import builtins
import sys
print("ENTRY:%s" % type(getattr(builtins, "__attest_assert_fault", None)).__name__)
try:
    with open(sys.argv[1], "w") as f:
        f.write("x")
    print("WROTE")
except OSError as e:
    print("ERR:%s:%s" % (type(e).__name__, e.errno))
"""

#: sqlite-only 目标仓库的宿主：真的用 sqlite3 跑一条查询（证明没被无条件拦掉）。
PY_SCRIPT_SQLITE = """
import sqlite3
import sys
con = sqlite3.connect(":memory:")
cur = con.cursor()
cur.execute("SELECT 1")
print("SQLITE:%s" % cur.fetchone()[0])
con.close()
"""

PY_SCRIPT_ASSERT = """
import builtins
builtins.__attest_assert_fault("F1")
print("OK")
"""

PY_SCRIPT_BASELINE = """
import builtins
import http.client
import sys
print("ASSERT_ENTRY:%s" % type(getattr(builtins, "__attest_assert_fault", None)).__name__)
conn = http.client.HTTPConnection("127.0.0.1", int(sys.argv[1]), timeout=3)
try:
    conn.request("GET", "/")
    print("STATUS:%s" % conn.getresponse().status)
except Exception as e:
    print("ERR:%s" % type(e).__name__)
    sys.exit(7)
"""

#: 假 requests —— 只为在本机没装 requests 时也能测「第三方客户端那一层」。
#: 委托链照真实 requests：Session.request → urllib3 → http.client。
FAKE_REQUESTS = """
import http.client


class _Response:
    def __init__(self, status, body):
        self.status_code = status
        self.content = body


class Session:
    def request(self, method, url, timeout=None):
        hostport, _, path = url.split("://", 1)[1].partition("/")
        host, _, port = hostport.partition(":")
        conn = http.client.HTTPConnection(host, int(port or 80), timeout=timeout)
        conn.request(method, "/" + path)
        res = conn.getresponse()
        body = res.read()
        conn.close()
        return _Response(res.status, body)


def get(url, timeout=None):
    return Session().request("GET", url, timeout=timeout)
"""

#: 假 psycopg2 —— 把 query_failed 的**注入**路径测到（本机没装真驱动）。
FAKE_PSYCOPG2 = """
class OperationalError(Exception):
    pass


class _Info:
    def __init__(self, port):
        self.port = port


class _Connection:
    def __init__(self, port):
        self.info = _Info(port)


class Cursor:
    def __init__(self, port=5432):
        self.connection = _Connection(port)

    def execute(self, sql, params=None):
        print("EXEC:" + str(sql))
        return self
"""

#: 假驱动：import 就失败 —— 模拟「目标仓库没有可用驱动」。
FAKE_DRIVER_BROKEN = "raise ImportError('attest: 模拟目标仓库没有可用驱动')\n"

#: 假驱动：`Cursor` 指向**真实扩展类型**（sqlite3.Cursor 有 execute，但拒绝属性赋值）——
#: 模拟真 psycopg2 的形状。赋值必须被接住，否则异常会中止 `_install_file()`。
FAKE_PSYCOPG2_EXTENSION_CURSOR = """
import sqlite3

Cursor = sqlite3.Cursor
OperationalError = RuntimeError
"""

#: 宿主自己的 sitecustomize.py —— 往 sys.path 里加一个标记目录，并写一个环境变量标记。
HOST_SITECUSTOMIZE = """\
import os
import sys
sys.path.append({marker_dir!r})
os.environ["ATTEST_HOST_SC_RAN"] = "1"
"""

#: 宿主 sitecustomize 自己抛异常 —— 补丁不许吞掉它，也不许把它记成补丁的 error 事件。
HOST_SITECUSTOMIZE_RAISES = "raise ValueError('attest: 宿主 sitecustomize 自己抛的')\n"

HOST_MARKER_MODULE = 'VALUE = "host-marker-ok"\n'

#: 宿主脚本：import 标记模块（只有宿主 sitecustomize 跑过才 import 得到）+ 发一次请求。
PY_SCRIPT_HOST_MARKER = """
import http.client
import os
import sys
import host_marker
print("HOST-MARKER:%s" % host_marker.VALUE)
print("HOST-SC-ENV:%s" % os.environ.get("ATTEST_HOST_SC_RAN", ""))
conn = http.client.HTTPConnection("127.0.0.1", int(sys.argv[1]), timeout=2)
try:
    conn.request("GET", "/")
    print("STATUS:%s" % conn.getresponse().status)
except Exception as e:
    print("ERR:%s" % type(e).__name__)
    sys.exit(3)
"""


# ---------------------------------------------------------------- 用例


def test_patch_file_exists() -> None:
    print("\n补丁入口：常量与 node_patch_path()")
    expect(NODE_PATCH_NAME == "fault_patch_node.js",
           f"NODE_PATCH_NAME（实际 {NODE_PATCH_NAME}）")
    p = node_patch_path()
    expect(p.name == NODE_PATCH_NAME and p.is_file(),
           f"node_patch_path() 指向真实文件（实际 {p}）")
    expect(p.parent == HERE, "补丁与 fault_inject.py 同目录")


def test_node_patch_http_timeout(url: str) -> None:
    print("\nhttp timeout：命中 target ⇒ 请求挂住，log 里有一条 injected")
    log = STATE / "http-timeout.jsonl"
    script = write_script("fetch-timeout.js", SCRIPT_FETCH_TIMEOUT)
    proc, elapsed = run_node(script, spec=spec_of("F1", "http", "timeout", "127.0.0.1"),
                             log=log, args=(url,))
    parsed = parse_log(log)
    expect("ERR:" in proc.stdout, f"宿主拿到的是错误而不是响应（{proc.stdout.strip()!r}）")
    expect(proc.returncode == 3, f"以超时错误退出（退出码 {proc.returncode}）")
    expect(elapsed < 3.0, f"3 秒内退出（实际 {elapsed:.2f}s）")
    expect(parsed.injected == {"F1"}, f"injected == {{F1}}（实际 {parsed.injected}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")


def test_node_patch_http_status_500_via_request(url: str) -> None:
    print("\nhttp status_500：走 http.request（非 fetch）也要拦住")
    log = STATE / "http-500.jsonl"
    script = write_script("http-request.js", SCRIPT_HTTP_REQUEST)
    proc, _ = run_node(script, spec=spec_of("F2", "http", "status_500", "127.0.0.1"),
                       log=log, args=(url,))
    parsed = parse_log(log)
    expect("STATUS:500" in proc.stdout, f"拿到 500（{proc.stdout.strip()!r}）")
    expect(proc.returncode == 0, f"宿主没崩（退出码 {proc.returncode}）")
    expect(parsed.injected == {"F2"}, f"injected == {{F2}}（实际 {parsed.injected}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")


def test_node_patch_http_reset(url: str) -> None:
    print("\nhttp reset：fetch 拿到错误，log 里有一条 injected")
    log = STATE / "http-reset.jsonl"
    script = write_script("fetch.js", SCRIPT_FETCH)
    proc, _ = run_node(script, spec=spec_of("F3", "http", "reset", "127.0.0.1"),
                       log=log, args=(url,))
    parsed = parse_log(log)
    expect("ERR:" in proc.stdout, f"fetch 抛错（{proc.stdout.strip()!r}）")
    expect(parsed.injected == {"F3"}, f"injected == {{F3}}（实际 {parsed.injected}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")


def test_node_patch_timeout_respects_request_signal(url: str) -> None:
    print("\nhttp timeout + http.request(url, {signal})：宿主的 abort 必须被尊重")
    log = STATE / "http-request-signal.jsonl"
    script = write_script("http-request-signal.js", SCRIPT_HTTP_REQUEST_SIGNAL)
    proc, elapsed = run_node(script, spec=spec_of("F10", "http", "timeout", "127.0.0.1"),
                             log=log, args=(url,))
    parsed = parse_log(log)
    expect("ERR:AbortError:ABORT_ERR" in proc.stdout,
           f"请求以 AbortError 结束（{proc.stdout.strip()!r}）")
    expect(proc.returncode == 8, f"宿主正常收尾（退出码 {proc.returncode}）")
    expect(elapsed < 3.0, f"没有把宿主挂住（实际 {elapsed:.2f}s）")
    expect(parsed.injected == {"F10"}, f"injected == {{F10}}（实际 {parsed.injected}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")


def test_node_patch_timeout_respects_request_object_signal(url: str) -> None:
    print("\nhttp timeout + fetch(new Request(url, {signal}))：Request 带的 signal 也要读")
    log = STATE / "fetch-request-signal.jsonl"
    script = write_script("fetch-request-signal.js", SCRIPT_FETCH_REQUEST_SIGNAL)
    proc, elapsed = run_node(script, spec=spec_of("F11", "http", "timeout", "127.0.0.1"),
                             log=log, args=(url,))
    parsed = parse_log(log)
    expect("ERR:TimeoutError" in proc.stdout or "ERR:AbortError" in proc.stdout,
           f"fetch 以 abort 原因拒绝（{proc.stdout.strip()!r}）")
    expect(proc.returncode == 9, f"宿主正常收尾（退出码 {proc.returncode}）")
    expect(elapsed < 3.0, f"没有把宿主挂住（实际 {elapsed:.2f}s）")
    expect(parsed.injected == {"F11"}, f"injected == {{F11}}（实际 {parsed.injected}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")


def test_node_patch_set_timeout_cleared_after_response(url: str) -> None:
    print("\nstatus_500 + req.setTimeout(5000)：响应到了就要清掉超时定时器")
    log = STATE / "settimeout.jsonl"
    script = write_script("http-request-settimeout.js", SCRIPT_HTTP_REQUEST_SETTIMEOUT)
    proc, elapsed = run_node(script, spec=spec_of("F12", "http", "status_500", "127.0.0.1"),
                             log=log, args=(url,))
    parsed = parse_log(log)
    expect("STATUS:500" in proc.stdout, f"拿到 500（{proc.stdout.strip()!r}）")
    expect("TIMEOUT-EVENT" not in proc.stdout, "响应之后不再冒 timeout 事件")
    expect(elapsed < 3.0, f"进程没被定时器吊住（实际 {elapsed:.2f}s）")
    expect(parsed.injected == {"F12"}, f"injected == {{F12}}（实际 {parsed.injected}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")


def test_node_patch_without_global_fetch_still_injects_via_request(url: str) -> None:
    print("\n没有全局 fetch（Node < 18）：http.request 那条路能注入 ⇒ 不记 unsupported")
    log = STATE / "no-fetch.jsonl"
    pre = write_script("pre-nofetch.js", SCRIPT_NO_FETCH)
    script = write_script("http-request-nofetch.js", SCRIPT_HTTP_REQUEST)
    proc, _ = run_node(script, spec=spec_of("F13", "http", "status_500", "127.0.0.1"),
                       log=log, args=(url,), pre_require=pre)
    parsed = parse_log(log)
    expect("STATUS:500" in proc.stdout, f"http.request 那条路照旧拦（{proc.stdout.strip()!r}）")
    expect(parsed.injected == {"F13"}, f"injected == {{F13}}（实际 {parsed.injected}）")
    # 有可用注入路径就不许记 unsupported —— 同一个 id 同时进 injected 与 unsupported，
    # 会让将来把 unsupported 当「故障没生效」的判据误判一次真注入。
    expect("F13" not in parsed.unsupported,
           f"unsupported 里没有 F13（实际 {parsed.unsupported}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")


def test_node_patch_no_late_abort_error_after_response(url: str) -> None:
    print("\nstatus_500 + 宿主 signal：响应交付之后 signal 才 abort ⇒ 不许补发 error")
    log = STATE / "late-abort-listener.jsonl"
    script = write_script("late-abort-listener.js", SCRIPT_LATE_ABORT_WITH_LISTENER)
    proc, _ = run_node(script, spec=spec_of("F17", "http", "status_500", "127.0.0.1"),
                       log=log, args=(url,))
    parsed = parse_log(log)
    expect("STATUS:500" in proc.stdout and "END" in proc.stdout,
           f"响应正常交付（{proc.stdout.strip()!r}）")
    expect("SURVIVED" in proc.stdout, "进程活过了 signal 的 300ms")
    expect("LATE-ERROR" not in proc.stdout, "已完成的请求上没有假 error")
    expect(proc.returncode == 0, f"退出码正常（实际 {proc.returncode}）")
    expect(parsed.injected == {"F17"}, f"injected == {{F17}}（实际 {parsed.injected}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")


def test_node_patch_no_uncaught_error_without_listener(url: str) -> None:
    print("\nstatus_500 + 宿主 signal + 宿主没有 error 监听：结论后 abort 不许把宿主搞崩")
    log = STATE / "late-abort-nolistener.jsonl"
    script = write_script("late-abort-nolistener.js", SCRIPT_LATE_ABORT_NO_LISTENER)
    proc, _ = run_node(script, spec=spec_of("F18", "http", "status_500", "127.0.0.1"),
                       log=log, args=(url,))
    parsed = parse_log(log)
    expect("STATUS:500" in proc.stdout, f"响应正常交付（{proc.stdout.strip()!r}）")
    expect("SURVIVED" in proc.stdout, "进程活过了 signal 的 300ms")
    expect(proc.returncode == 0, f"没有未捕获异常（退出码 {proc.returncode}）")
    expect("uncaught" not in proc.stderr.lower() and "AbortError" not in proc.stderr,
           f"stderr 里没有未捕获异常（实际 {proc.stderr.strip()[:160]!r}）")
    expect(parsed.injected == {"F18"}, f"injected == {{F18}}（实际 {parsed.injected}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")


def test_node_patch_no_late_abort_error_after_destroy(url: str) -> None:
    print("\n宿主先 req.destroy()，之后 signal 才 abort：同样不许补发 error")
    log = STATE / "late-abort-destroy.jsonl"
    script = write_script("late-abort-destroy.js", SCRIPT_LATE_ABORT_AFTER_DESTROY)
    proc, _ = run_node(script, spec=spec_of("F19", "http", "status_500", "127.0.0.1"),
                       log=log, args=(url,))
    parsed = parse_log(log)
    expect("STATUS:" not in proc.stdout, "destroy 之后没有响应")
    expect("SURVIVED" in proc.stdout, "进程活过了 signal 的 300ms")
    expect("LATE-ERROR" not in proc.stdout, "已销毁的请求上没有假 error")
    expect(proc.returncode == 0, f"退出码正常（实际 {proc.returncode}）")
    expect(parsed.injected == {"F19"}, f"injected == {{F19}}（实际 {parsed.injected}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")


def test_node_patch_log_write_failure_is_visible(url: str) -> None:
    print("\n观测日志写不进去：故障照旧注入，但必须在 stderr 留痕")
    log = STATE / "no-such-dir" / "fault.jsonl"
    script = write_script("http-request-badlog.js", SCRIPT_HTTP_REQUEST)
    proc, _ = run_node(script, spec=spec_of("F14", "http", "status_500", "127.0.0.1"),
                       log=log, args=(url,))
    expect("STATUS:500" in proc.stdout, f"故障照旧注入（{proc.stdout.strip()!r}）")
    expect("观测日志写不进去" in proc.stderr,
           f"stderr 说明观测中断（实际 {proc.stderr.strip()[:160]!r}）")
    expect(not log.exists(), "日志文件确实没写出来")


def test_node_patch_unknown_kind_mode_records_unsupported() -> None:
    print("\n补丁不认识 kind:mode：必须记 unsupported，不能静默不注入")
    log = STATE / "unknown-mode.jsonl"
    script = write_script("ok-unknown.js", SCRIPT_OK)
    raw = json.dumps({"faults": [{"id": "FX", "kind": "smtp", "mode": "boom",
                                  "target": "mail.internal", "after": 0}]})
    proc, _ = run_node(script, spec=raw, log=log)
    parsed = parse_log(log)
    reason = parsed.unsupported.get("FX", "")
    expect(proc.returncode == 0, f"宿主照常跑完（退出码 {proc.returncode}）")
    expect("smtp:boom" in reason, f"reason 点名不认识的组合（实际 {reason!r}）")
    expect(parsed.injected == set(), f"没有 injected（实际 {parsed.injected}）")


def test_node_patch_query_failed_injects_with_fake_pg() -> None:
    print("\ndb query_failed 注入路径：目标仓库装了 pg ⇒ query 被拦下")
    root = mkdtemp("attest-fake-pg-")
    mod = root / "node_modules" / "pg"
    mod.mkdir(parents=True)
    (mod / "package.json").write_text(json.dumps({"name": "pg", "version": "0.0.0",
                                                  "main": "index.js"}), encoding="utf-8")
    (mod / "index.js").write_text(FAKE_PG, encoding="utf-8")
    script = root / "host.js"
    script.write_text(SCRIPT_PG, encoding="utf-8")

    log = STATE / "pg-inject.jsonl"
    proc, _ = run_node(script, spec=spec_of("F15", "db", "query_failed", "5432"),
                       log=log, args=("5432",), cwd=root)
    parsed = parse_log(log)
    expect("CLIENT:ERR:EATTEST" in proc.stdout,
           f"Client.query 回调拿到错误（{proc.stdout.strip()!r}）")
    expect("POOL:ERR:EATTEST" in proc.stdout, "Pool.query 的 promise 被拒绝")
    expect(parsed.injected == {"F15"}, f"injected == {{F15}}（实际 {parsed.injected}）")
    expect(not parsed.unsupported, f"装了 pg 就不该记 unsupported（实际 {parsed.unsupported}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")

    print("\ndb query_failed：端口不匹配 ⇒ 不注入（精确匹配）")
    log2 = STATE / "pg-nomatch.jsonl"
    proc2, _ = run_node(script, spec=spec_of("F16", "db", "query_failed", "6543"),
                        log=log2, args=("5432",), cwd=root)
    parsed2 = parse_log(log2)
    expect("CLIENT:OK" in proc2.stdout and "POOL:OK" in proc2.stdout,
           f"两条 query 都正常（{proc2.stdout.strip()!r}）")
    expect(parsed2.injected == set(), f"没有 injected（实际 {parsed2.injected}）")
    expect(not parsed2.errors, f"补丁自己没报错（实际 {parsed2.errors}）")


def test_node_patch_does_not_touch_non_matching_target(url: str) -> None:
    print("\n精确匹配：target 是 billing.internal 时，127.0.0.1 的请求不许被拦")
    log = STATE / "no-match.jsonl"
    script = write_script("fetch-nomatch.js", SCRIPT_FETCH)
    proc, _ = run_node(script, spec=spec_of("F4", "http", "timeout", "billing.internal"),
                       log=log, args=(url,))
    parsed = parse_log(log)
    expect("STATUS:200" in proc.stdout, f"请求正常拿到 200（{proc.stdout.strip()!r}）")
    expect(proc.returncode == 0, f"宿主正常退出（退出码 {proc.returncode}）")
    expect(parsed.injected == set(), f"没有 injected（实际 {parsed.injected}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")


def test_node_patch_db_connect_refused(server_port: int) -> None:
    print("\ndb connect_refused：端口命中 ⇒ 不真连，触发 ECONNREFUSED")
    log = STATE / "db-refused.jsonl"
    # 端口上有真监听：不拦的话 connect 一定成功 —— 拿到 ECONNREFUSED 才证明是补丁拦的。
    script = write_script("net-connect.js", SCRIPT_NET_CONNECT)
    proc, _ = run_node(script, spec=spec_of("F5", "db", "connect_refused", str(server_port)),
                       log=log, args=(str(server_port),))
    parsed = parse_log(log)
    expect("ERR:ECONNREFUSED" in proc.stdout, f"连接被拒（{proc.stdout.strip()!r}）")
    expect("CONNECTED" not in proc.stdout, "没有真的连上")
    expect(parsed.injected == {"F5"}, f"injected == {{F5}}（实际 {parsed.injected}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")


def test_node_patch_records_unsupported() -> None:
    print("\nunsupported：规格要 db query_failed 但目标仓库没装 pg ⇒ 必须如实记")
    log = STATE / "unsupported.jsonl"
    script = write_script("ok.js", SCRIPT_OK)
    proc, _ = run_node(script, spec=spec_of("F6", "db", "query_failed", "5432"), log=log)
    parsed = parse_log(log)
    reason = parsed.unsupported.get("F6", "")
    expect(proc.returncode == 0, f"宿主照常跑完（退出码 {proc.returncode}）")
    expect(bool(reason), f"unsupported[F6] 的 reason 非空（实际 {parsed.unsupported}）")
    expect("pg" in reason, f"reason 点名缺哪个驱动（实际 {reason!r}）")
    expect(parsed.injected == set(), f"没有 injected（实际 {parsed.injected}）")


def test_node_patch_file_write_failed() -> None:
    print("\nfile write_failed：路径前缀命中 ⇒ 抛 EIO，且文件没被写出来")
    log = STATE / "file.jsonl"
    target = str(STATE) + "/"
    script = write_script("write.js", SCRIPT_WRITE)
    victim = STATE / "victim.txt"
    proc, _ = run_node(script, spec=spec_of("F7", "file", "write_failed", target),
                       log=log, args=(str(victim),))
    parsed = parse_log(log)
    expect("ERR:EIO" in proc.stdout, f"写失败带 EIO（{proc.stdout.strip()!r}）")
    expect(not victim.exists(), "目标文件没被写出来")
    # 日志就在 target 前缀下：补丁写自己的观测日志不能被自己的故障拦掉。
    expect(parsed.injected == {"F7"}, f"injected == {{F7}}（实际 {parsed.injected}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")


def test_node_patch_file_realpath_match() -> None:
    """M2：Node 的 file 匹配要过一道 realpath（与 Python 补丁对称）。

    macOS 上 `/var` → `/private/var`：宿主给的路径与 target 差一层时，只做一次
    `startsWith` 会**静默不注入**（Python 侧实测踩到过，R21(b)）。这里用显式软链
    把这层差造出来，钉住第二道比对。
    """
    print("\nfile write_failed：宿主路径与 target 差一层软链 ⇒ realpath 比对仍命中")
    log = STATE / "file-real.jsonl"
    real_dir = STATE / "real-dir"
    real_dir.mkdir(exist_ok=True)
    link = STATE / "link-dir"
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(real_dir, target_is_directory=True)
    target = str(real_dir) + "/"
    victim = link / "victim-real.txt"          # 宿主走软链路径，target 是真路径
    script = write_script("write-real.js", SCRIPT_WRITE)
    proc, _ = run_node(script,
                       spec=spec_of("F9", "file", "write_failed", target),
                       log=log, args=(str(victim),))
    parsed = parse_log(log)
    expect("ERR:EIO" in proc.stdout,
           f"软链路径也命中 ⇒ 抛 EIO（{proc.stdout.strip()!r}）")
    expect(not victim.exists(), "目标文件没被写出来")
    expect(parsed.injected == {"F9"}, f"injected == {{F9}}（实际 {parsed.injected}）")
    # 不误伤：前缀之外的真路径照常写得进去
    other = STATE / "outside.txt"
    proc2, _ = run_node(script,
                        spec=spec_of("F9b", "file", "write_failed", target),
                        log=STATE / "file-real-miss.jsonl", args=(str(other),))
    expect(f"WROTE:{other.name}" in proc2.stdout,
           f"target 前缀之外的写照常成功（{proc2.stdout.strip()!r}）")


def test_node_patch_after_semantics() -> None:
    print("\nafter=1：第一次放行，第二次起注入")
    log = STATE / "after.jsonl"
    target = str(STATE) + "/"
    script = write_script("write-after.js", SCRIPT_WRITE)
    first, second = STATE / "after-1.txt", STATE / "after-2.txt"
    proc, _ = run_node(script, spec=spec_of("F8", "file", "write_failed", target, after=1),
                       log=log, args=(str(first), str(second)))
    parsed = parse_log(log)
    expect(f"WROTE:{first.name}" in proc.stdout, f"第一次写成功（{proc.stdout.strip()!r}）")
    expect("ERR:EIO" in proc.stdout, "第二次写失败")
    expect(first.exists(), "第一次的文件在")
    expect(not second.exists(), "第二次的文件不在")
    expect(parsed.injected == {"F8"}, f"injected == {{F8}}（实际 {parsed.injected}）")


def test_node_patch_fail_safe_on_bad_spec(url: str) -> None:
    print("\nfail-safe：规格是坏 JSON ⇒ 宿主照常跑完，log 里有一条 error")
    log = STATE / "bad-spec.jsonl"
    script = write_script("fetch-badspec.js", SCRIPT_FETCH)
    proc, _ = run_node(script, spec="{not json", log=log, args=(url,))
    parsed = parse_log(log)
    expect("STATUS:200" in proc.stdout, f"宿主请求照常成功（{proc.stdout.strip()!r}）")
    expect(proc.returncode == 0, f"宿主没崩（退出码 {proc.returncode}）")
    expect(bool(parsed.errors.get("")), f"有一条 error 事件（实际 {parsed.errors}）")
    expect(parsed.injected == set(), f"没有 injected（实际 {parsed.injected}）")


def test_node_patch_baseline_is_silent(url: str) -> None:
    print("\n基线跑：没有规格 ⇒ 补丁是完全静默的 no-op")
    log = STATE / "baseline.jsonl"
    script = write_script("baseline.js", SCRIPT_BASELINE)
    proc, _ = run_node(script, spec=None, log=log, args=(url,))
    expect("STATUS:200" in proc.stdout, f"请求正常（{proc.stdout.strip()!r}）")
    expect("ASSERT_ENTRY:function" in proc.stdout, "断言入口照样挂着")
    expect(proc.returncode == 0, f"宿主正常退出（退出码 {proc.returncode}）")
    expect(not log.exists(), "没有规格就不该写日志")

    print("\n有规格但没有日志路径：不注入（无从观测），且宿主不崩")
    proc2, _ = run_node(script, spec=spec_of("F9", "http", "timeout", "127.0.0.1"),
                        log=None, args=(url,))
    expect("STATUS:200" in proc2.stdout, f"请求正常（{proc2.stdout.strip()!r}）")
    expect(proc2.returncode == 0, f"宿主正常退出（退出码 {proc2.returncode}）")
    expect("ATTEST_FAULT_LOG" in proc2.stderr, "stderr 说明为什么不注入")


def test_node_patch_asserted_entry() -> None:
    print("\nasserted 入口：写一条 asserted 事件，by 指向调用方文件")
    log = STATE / "asserted.jsonl"
    script = write_script("assert.js", SCRIPT_ASSERT)
    proc, _ = run_node(script, spec=spec_of("F1", "http", "timeout", "billing.internal"),
                       log=log)
    parsed = parse_log(log)
    expect("OK" in proc.stdout, f"宿主照常跑完（{proc.stdout.strip()!r}）")
    expect(parsed.asserted == {"F1"}, f"asserted == {{F1}}（实际 {parsed.asserted}）")
    by = [ev.get("by") for ev in raw_events(log) if ev.get("event") == "asserted"]
    expect(len(by) == 1 and isinstance(by[0], str) and Path(by[0]).name == script.name
           and by[0] != str(node_patch_path()),
           f"by 是第一个非补丁文件（实际 {by!r}）")


def test_patch_does_not_write_target_repo() -> None:
    print("\n补丁不写目标仓库：模拟的目标仓库目录跑完还是空的")
    expect(sorted(p.name for p in REPO.iterdir()) == [],
           f"目标仓库目录没有新增文件（实际 {sorted(p.name for p in REPO.iterdir())}）")


# ---------------------------------------------------------------- Python 用例


def test_python_patch_entry() -> None:
    print("\nPython 补丁入口：常量、python_patch_path() 与 sitecustomize 副本")
    expect(PYTHON_PATCH_NAME == "fault_patch_python.py",
           f"PYTHON_PATCH_NAME（实际 {PYTHON_PATCH_NAME}）")
    p = python_patch_path()
    expect(p.name == PYTHON_PATCH_NAME and p.is_file(),
           f"python_patch_path() 指向真实文件（实际 {p}）")
    expect(p.parent == HERE, "补丁与 fault_inject.py 同目录")
    expect((PY_PATCH_DIR / "sitecustomize.py").is_file(), "sitecustomize.py 副本就位")


def test_python_patch_http_timeout(server_port: int) -> None:
    print("\nhttp timeout：命中 target ⇒ 宿主自己的超时是唯一出口，log 里有一条 injected")
    log = STATE / "py-http-timeout.jsonl"
    script = write_script("py-http-timeout.py", PY_SCRIPT_HTTP)
    proc, elapsed = run_python(script, spec=spec_of("F1", "http", "timeout", "127.0.0.1"),
                               log=log, args=(str(server_port),))
    parsed = parse_log(log)
    expect("ERR:TimeoutError" in proc.stdout,
           f"宿主拿到的是超时异常（{proc.stdout.strip()!r}）")
    expect(proc.returncode == 3, f"以超时错误退出（退出码 {proc.returncode}）")
    expect(elapsed < 3.0, f"3 秒内退出（实际 {elapsed:.2f}s）")
    expect(parsed.injected == {"F1"}, f"injected == {{F1}}（实际 {parsed.injected}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")


def test_python_patch_timeout_hangs_without_host_timeout(server_port: int) -> None:
    print("\nhttp timeout + 宿主没设超时：必须真的挂住（证明不是静默放行），injected 已落盘")
    log = STATE / "py-http-hang.jsonl"
    script = write_script("py-http-hang.py", PY_SCRIPT_HTTP_NO_TIMEOUT)
    proc, elapsed = run_python(script, spec=spec_of("F21", "http", "timeout", "127.0.0.1"),
                               log=log, args=(str(server_port),), timeout=2.5)
    parsed = parse_log(log)
    expect(proc.returncode == -1, f"宿主被挂住（退出码 {proc.returncode}）")
    expect(elapsed >= 2.0, f"确实挂满了 2.5 秒（实际 {elapsed:.2f}s）")
    expect("STATUS:" not in proc.stdout, f"没有拿到任何响应（{proc.stdout.strip()!r}）")
    expect(parsed.injected == {"F21"}, f"injected == {{F21}}（实际 {parsed.injected}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")


def test_python_patch_http_status_500(server_port: int) -> None:
    print("\nhttp status_500：命中 target ⇒ 宿主拿到 500，log 里有一条 injected")
    log = STATE / "py-http-500.jsonl"
    script = write_script("py-http-500.py", PY_SCRIPT_HTTP)
    proc, _ = run_python(script, spec=spec_of("F2", "http", "status_500", "127.0.0.1"),
                         log=log, args=(str(server_port),))
    parsed = parse_log(log)
    expect("STATUS:500" in proc.stdout, f"拿到 500（{proc.stdout.strip()!r}）")
    expect("BODY:attest injected fault" in proc.stdout, "响应体读得到（不是半截响应）")
    expect(proc.returncode == 0, f"宿主没崩（退出码 {proc.returncode}）")
    expect(parsed.injected == {"F2"}, f"injected == {{F2}}（实际 {parsed.injected}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")


def test_python_patch_http_reset(server_port: int) -> None:
    print("\nhttp reset：命中 target ⇒ 请求抛 ConnectionResetError，log 里有一条 injected")
    log = STATE / "py-http-reset.jsonl"
    script = write_script("py-http-reset.py", PY_SCRIPT_HTTP)
    proc, _ = run_python(script, spec=spec_of("F3", "http", "reset", "127.0.0.1"),
                         log=log, args=(str(server_port),))
    parsed = parse_log(log)
    expect("ERR:ConnectionResetError" in proc.stdout,
           f"请求被重置（{proc.stdout.strip()!r}）")
    expect(parsed.injected == {"F3"}, f"injected == {{F3}}（实际 {parsed.injected}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")


def test_python_patch_no_late_error_after_conclusion(server_port: int) -> None:
    print("\n结论给出之后（响应已交付 / 超时已触发 / 宿主已关闭）不许再补发错误")
    script = write_script("py-http-late.py", PY_SCRIPT_HTTP_LATE)

    log = STATE / "py-late-response.jsonl"
    proc, _ = run_python(script, spec=spec_of("F17", "http", "status_500", "127.0.0.1"),
                         log=log, args=(str(server_port),))
    parsed = parse_log(log)
    expect("STATUS:500" in proc.stdout and "BODY:" in proc.stdout,
           f"响应正常交付（{proc.stdout.strip()!r}）")
    expect("SURVIVED" in proc.stdout, "进程活过了结论之后的 0.6 秒")
    expect(proc.returncode == 0, f"退出码正常（实际 {proc.returncode}）")
    expect("Traceback" not in proc.stderr and "Error" not in proc.stderr,
           f"stderr 里没有补发的错误（实际 {proc.stderr.strip()[:160]!r}）")
    expect(parsed.injected == {"F17"}, f"injected == {{F17}}（实际 {parsed.injected}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")

    log2 = STATE / "py-late-timeout.jsonl"
    proc2, _ = run_python(script, spec=spec_of("F18", "http", "timeout", "127.0.0.1"),
                          log=log2, args=(str(server_port),))
    parsed2 = parse_log(log2)
    expect("ERR:TimeoutError" in proc2.stdout, f"超时只触发一次（{proc2.stdout.strip()!r}）")
    expect("SURVIVED" in proc2.stdout, "超时之后进程照常收尾")
    expect(proc2.returncode == 0, f"退出码正常（实际 {proc2.returncode}）")
    expect(not parsed2.errors, f"补丁自己没报错（实际 {parsed2.errors}）")
    expect(parsed2.injected == {"F18"}, f"injected == {{F18}}（实际 {parsed2.injected}）")

    log3 = STATE / "py-late-closed.jsonl"
    script3 = write_script("py-http-closed.py", PY_SCRIPT_HTTP_CLOSED_FIRST)
    proc3, _ = run_python(script3, spec=spec_of("F19", "http", "status_500", "127.0.0.1"),
                          log=log3, args=(str(server_port),))
    parsed3 = parse_log(log3)
    expect("STATUS:" not in proc3.stdout, "宿主先关了连接 ⇒ 没有响应")
    expect("SURVIVED" in proc3.stdout, "进程活过了结论之后的 0.6 秒")
    expect(proc3.returncode == 0, f"退出码正常（实际 {proc3.returncode}）")
    expect("Traceback" not in proc3.stderr,
           f"stderr 里没有补发的错误（实际 {proc3.stderr.strip()[:160]!r}）")
    expect(parsed3.injected == {"F19"}, f"injected == {{F19}}（实际 {parsed3.injected}）")
    expect(not parsed3.errors, f"补丁自己没报错（实际 {parsed3.errors}）")


def test_python_patch_does_not_touch_non_matching_target(server_port: int) -> None:
    print("\n精确匹配：target 是 billing.internal 时，127.0.0.1 的请求不许被拦")
    log = STATE / "py-no-match.jsonl"
    script = write_script("py-http-nomatch.py", PY_SCRIPT_HTTP)
    proc, _ = run_python(script, spec=spec_of("F4", "http", "timeout", "billing.internal"),
                         log=log, args=(str(server_port),))
    parsed = parse_log(log)
    expect("STATUS:200" in proc.stdout, f"请求正常拿到 200（{proc.stdout.strip()!r}）")
    expect(proc.returncode == 0, f"宿主正常退出（退出码 {proc.returncode}）")
    expect(parsed.injected == set(), f"没有 injected（实际 {parsed.injected}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")


def test_python_patch_after_semantics(server_port: int) -> None:
    print("\nafter=1：第一次放行，第二次起注入（一个请求有多次 send，不能按 send 计数）")
    log = STATE / "py-after.jsonl"
    script = write_script("py-http-after.py", PY_SCRIPT_HTTP_POST_TWICE)
    proc, _ = run_python(script, spec=spec_of("F8", "http", "status_500", "127.0.0.1", after=1),
                         log=log, args=(str(server_port),))
    parsed = parse_log(log)
    expect("REQ0:STATUS:200" in proc.stdout, f"第一次请求正常（{proc.stdout.strip()!r}）")
    expect("REQ1:STATUS:500" in proc.stdout, "第二次请求被注入")
    expect(len([e for e in raw_events(log) if e.get("event") == "injected"]) == 1,
           f"只记一条 injected（实际 {parsed.injected}）")
    expect(parsed.injected == {"F8"}, f"injected == {{F8}}（实际 {parsed.injected}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")


def test_python_patch_third_party_client_is_covered(server_port: int) -> None:
    print("\n第三方客户端（requests / urllib3）：走 http.client ⇒ 故障照旧注入，不记 unsupported")
    url = f"http://127.0.0.1:{server_port}/"
    root = mkdtemp("attest-fake-requests-")
    (root / "requests.py").write_text(FAKE_REQUESTS, encoding="utf-8")
    # 本机装了真 requests 就用真的（真委托链），否则用同形状的假模块。
    extra: tuple[Path, ...] = () if python_has_module("requests") else (root,)
    script = write_script("py-requests.py", PY_SCRIPT_REQUESTS)
    kind = "真 requests" if not extra else "假 requests（同形状委托链）"

    log = STATE / "py-requests-500.jsonl"
    proc, _ = run_python(script, spec=spec_of("F20", "http", "status_500", "127.0.0.1"),
                         log=log, args=(url,), extra_path=extra)
    parsed = parse_log(log)
    expect("STATUS:500" in proc.stdout, f"{kind} 拿到 500（{proc.stdout.strip()!r}）")
    expect(parsed.injected == {"F20"}, f"injected == {{F20}}（实际 {parsed.injected}）")
    # 有可用注入路径就不许记 unsupported —— 同一个 id 同时进 injected 与 unsupported，
    # 会让将来把 unsupported 当「故障没生效」的判据误判一次真注入。
    expect("F20" not in parsed.unsupported,
           f"unsupported 里没有 F20（实际 {parsed.unsupported}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")

    print("\n第三方客户端 + timeout：宿主自己的 read timeout 仍然是唯一出口")
    log2 = STATE / "py-requests-timeout.jsonl"
    proc2, elapsed2 = run_python(script, spec=spec_of("F22", "http", "timeout", "127.0.0.1"),
                                 log=log2, args=(url,), extra_path=extra)
    parsed2 = parse_log(log2)
    expect("ERR:" in proc2.stdout, f"{kind} 拿到超时错误（{proc2.stdout.strip()!r}）")
    expect(proc2.returncode == 9, f"宿主正常收尾（退出码 {proc2.returncode}）")
    expect(elapsed2 < 3.0, f"没有把宿主挂住（实际 {elapsed2:.2f}s）")
    expect(parsed2.injected == {"F22"}, f"injected == {{F22}}（实际 {parsed2.injected}）")
    expect(not parsed2.errors, f"补丁自己没报错（实际 {parsed2.errors}）")


def test_python_patch_records_unsupported_when_http_uninterceptable() -> None:
    print("\nunsupported：屏蔽 stdlib http ⇒ http 故障拦不到，必须如实记，不能静默不注入")
    root = mkdtemp("attest-shadow-http-")
    (root / "http").mkdir()
    (root / "http" / "__init__.py").write_text("", encoding="utf-8")
    log = STATE / "py-http-unsupported.jsonl"
    script = write_script("py-ok-shadow.py", PY_SCRIPT_OK)
    proc, _ = run_python(script, spec=spec_of("F23", "http", "timeout", "127.0.0.1"),
                         log=log, extra_path=(root,))
    parsed = parse_log(log)
    reason = parsed.unsupported.get("F23", "")
    expect(proc.returncode == 0, f"宿主照常跑完（退出码 {proc.returncode}）")
    expect("OK" in proc.stdout, f"宿主输出正常（{proc.stdout.strip()!r}）")
    expect(bool(reason), f"unsupported[F23] 的 reason 非空（实际 {parsed.unsupported}）")
    expect("http.client" in reason, f"reason 点名拦不到的原因（实际 {reason!r}）")
    expect(parsed.injected == set(), f"没有 injected（实际 {parsed.injected}）")


def test_python_patch_db_connect_refused(server_port: int) -> None:
    print("\ndb connect_refused：端口命中 ⇒ 不真连，抛 ConnectionRefusedError")
    log = STATE / "py-db-refused.jsonl"
    # 端口上有真监听：不拦的话 connect 一定成功 —— 拿到拒绝才证明是补丁拦的。
    script = write_script("py-db-connect.py", PY_SCRIPT_DB_CONNECT)
    proc, _ = run_python(script, spec=spec_of("F5", "db", "connect_refused", str(server_port)),
                         log=log, args=(str(server_port),))
    parsed = parse_log(log)
    expect("ERR:ConnectionRefusedError" in proc.stdout, f"连接被拒（{proc.stdout.strip()!r}）")
    expect("CONNECTED" not in proc.stdout, "没有真的连上")
    expect(parsed.injected == {"F5"}, f"injected == {{F5}}（实际 {parsed.injected}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")

    print("\ndb connect_refused：target=5432（简报取值）")
    log2 = STATE / "py-db-5432.jsonl"
    proc2, _ = run_python(script, spec=spec_of("F5b", "db", "connect_refused", "5432"),
                          log=log2, args=("5432",))
    parsed2 = parse_log(log2)
    expect("ERR:ConnectionRefusedError" in proc2.stdout,
           f"连接被拒（{proc2.stdout.strip()!r}）")
    expect("CONNECTED" not in proc2.stdout, "没有真的连上")
    expect(parsed2.injected == {"F5b"}, f"injected == {{F5b}}（实际 {parsed2.injected}）")
    expect(not parsed2.errors, f"补丁自己没报错（实际 {parsed2.errors}）")


def test_python_patch_query_failed_injects_with_fake_driver() -> None:
    print("\ndb query_failed 注入路径：目标仓库装了 psycopg2 ⇒ Cursor.execute 被拦下")
    root = mkdtemp("attest-fake-psycopg-")
    (root / "psycopg2.py").write_text(FAKE_PSYCOPG2, encoding="utf-8")
    (root / "psycopg.py").write_text(FAKE_DRIVER_BROKEN, encoding="utf-8")
    script = root / "host.py"
    script.write_text(PY_SCRIPT_PSYCOPG, encoding="utf-8")

    log = STATE / "py-query-inject.jsonl"
    proc, _ = run_python(script, spec=spec_of("F15", "db", "query_failed", "5432"),
                         log=log, args=("5432",), cwd=root, extra_path=(root,))
    parsed = parse_log(log)
    expect("EXEC:ERR:OperationalError" in proc.stdout,
           f"execute 抛驱动自己的错误类型（{proc.stdout.strip()!r}）")
    expect(parsed.injected == {"F15"}, f"injected == {{F15}}（实际 {parsed.injected}）")
    expect(not parsed.unsupported, f"装了驱动就不该记 unsupported（实际 {parsed.unsupported}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")

    print("\ndb query_failed：端口不匹配 ⇒ 不注入（精确匹配）")
    log2 = STATE / "py-query-nomatch.jsonl"
    proc2, _ = run_python(script, spec=spec_of("F16", "db", "query_failed", "6543"),
                          log=log2, args=("5432",), cwd=root, extra_path=(root,))
    parsed2 = parse_log(log2)
    expect("EXEC:OK" in proc2.stdout, f"execute 正常（{proc2.stdout.strip()!r}）")
    expect(parsed2.injected == set(), f"没有 injected（实际 {parsed2.injected}）")
    expect(not parsed2.errors, f"补丁自己没报错（实际 {parsed2.errors}）")


def test_python_patch_records_unsupported() -> None:
    print("\nunsupported：规格要 db query_failed 但目标仓库没有可用驱动 ⇒ 必须如实记")
    root = mkdtemp("attest-broken-psycopg-")
    (root / "psycopg.py").write_text(FAKE_DRIVER_BROKEN, encoding="utf-8")
    (root / "psycopg2.py").write_text(FAKE_DRIVER_BROKEN, encoding="utf-8")
    log = STATE / "py-unsupported.jsonl"
    script = write_script("py-ok.py", PY_SCRIPT_OK)
    proc, _ = run_python(script, spec=spec_of("F6", "db", "query_failed", "5432"),
                         log=log, extra_path=(root,))
    parsed = parse_log(log)
    reason = parsed.unsupported.get("F6", "")
    expect(proc.returncode == 0, f"宿主照常跑完（退出码 {proc.returncode}）")
    expect(bool(reason), f"unsupported[F6] 的 reason 非空（实际 {parsed.unsupported}）")
    expect("psycopg" in reason, f"reason 点名缺哪个驱动（实际 {reason!r}）")
    expect(parsed.injected == set(), f"没有 injected（实际 {parsed.injected}）")


def test_python_patch_driver_patch_failure_does_not_abort_install() -> None:
    print("\n驱动的 Cursor 是 C 扩展类型（赋值会抛）：必须记 unsupported，且不能中止后面的安装")
    root = mkdtemp("attest-ext-cursor-")
    # Cursor 指向真实的扩展类型 —— 有 execute，但 `cursor.execute = …` 抛 TypeError。
    (root / "psycopg2.py").write_text(FAKE_PSYCOPG2_EXTENSION_CURSOR, encoding="utf-8")
    (root / "psycopg.py").write_text(FAKE_DRIVER_BROKEN, encoding="utf-8")
    log = STATE / "py-ext-cursor.jsonl"
    script = write_script("py-probe-ext.py", PY_SCRIPT_PROBE_ENTRY)
    victim = STATE / "py-ext-victim.txt"
    # 两个故障：query_failed（驱动拦不了）+ file write_failed（必须照旧装上）。
    spec = dump_spec([
        FaultSpec(id="F30", kind="db", mode="query_failed", target="5432"),
        FaultSpec(id="F31", kind="file", mode="write_failed", target=str(STATE) + "/"),
    ])
    proc, _ = run_python(script, spec=spec, log=log, args=(str(victim),),
                         extra_path=(root,))
    parsed = parse_log(log)
    reason = parsed.unsupported.get("F30", "")
    expect("ENTRY:function" in proc.stdout, f"补丁加载了（{proc.stdout.strip()!r}）")
    # 关键：file 故障必须仍然装上 —— 赋值抛异常不能中止 `_install_file()`。
    expect("ERR:OSError:5" in proc.stdout,
           f"file 故障照旧装上（{proc.stdout.strip()!r}）")
    expect(not victim.exists(), "目标文件没被写出来")
    expect(parsed.injected == {"F31"}, f"injected == {{F31}}（实际 {parsed.injected}）")
    # 关键：query_failed 记的是 unsupported，不是 error。
    expect("F30" in parsed.unsupported,
           f"query_failed 记 unsupported（实际 {parsed.unsupported}）")
    expect("psycopg2" in reason and "拦不了" in reason,
           f"reason 点名哪个驱动拦不了、为什么（实际 {reason!r}）")
    expect(not parsed.errors, f"没有 error 事件（实际 {parsed.errors}）")
    expect(proc.returncode == 0, f"宿主没崩（退出码 {proc.returncode}）")


def test_python_patch_sqlite_only_repo_reason_names_sqlite() -> None:
    print("\nsqlite-only 目标仓库：reason 必须点名 sqlite 并说明嵌入式驱动没有端口可匹配")
    root = mkdtemp("attest-sqlite-only-")
    (root / "psycopg.py").write_text(FAKE_DRIVER_BROKEN, encoding="utf-8")
    (root / "psycopg2.py").write_text(FAKE_DRIVER_BROKEN, encoding="utf-8")
    log = STATE / "py-sqlite-only.jsonl"
    script = write_script("py-sqlite.py", PY_SCRIPT_SQLITE)
    proc, _ = run_python(script, spec=spec_of("F32", "db", "query_failed", "5432"),
                         log=log, extra_path=(root,))
    parsed = parse_log(log)
    reason = parsed.unsupported.get("F32", "")
    expect("sqlite3" in reason, f"reason 点名 sqlite（实际 {reason!r}）")
    expect("嵌入式" in reason and "端口" in reason,
           f"reason 说明嵌入式驱动没有端口可匹配（实际 {reason!r}）")
    expect(parsed.injected == set(), f"没有 injected（实际 {parsed.injected}）")
    expect(not parsed.errors, f"没有 error 事件（实际 {parsed.errors}）")
    # 没拦 sqlite ⇒ 宿主自己的 sqlite 查询照常跑（精确匹配没被放宽）。
    expect("SQLITE:1" in proc.stdout, f"宿主的 sqlite 查询照常（{proc.stdout.strip()!r}）")
    expect(proc.returncode == 0, f"宿主没崩（退出码 {proc.returncode}）")


def test_python_patch_unknown_kind_mode_records_unsupported() -> None:
    print("\n补丁不认识 kind:mode：必须记 unsupported，不能静默不注入")
    log = STATE / "py-unknown-mode.jsonl"
    script = write_script("py-ok-unknown.py", PY_SCRIPT_OK)
    raw = json.dumps({"faults": [{"id": "FX", "kind": "smtp", "mode": "boom",
                                  "target": "mail.internal", "after": 0}]})
    proc, _ = run_python(script, spec=raw, log=log)
    parsed = parse_log(log)
    reason = parsed.unsupported.get("FX", "")
    expect(proc.returncode == 0, f"宿主照常跑完（退出码 {proc.returncode}）")
    expect("smtp:boom" in reason, f"reason 点名不认识的组合（实际 {reason!r}）")
    expect(parsed.injected == set(), f"没有 injected（实际 {parsed.injected}）")


def test_python_patch_file_write_failed() -> None:
    print("\nfile write_failed：三个写入口都拦下（open / Path / os.write），读模式放行")
    log = STATE / "py-file.jsonl"
    target = str(STATE) + "/"
    script = write_script("py-write-all.py", PY_SCRIPT_FILE_ALL)
    victim = STATE / "py-victim.txt"
    proc, _ = run_python(script, spec=spec_of("F7", "file", "write_failed", target),
                         log=log, args=(str(victim),))
    parsed = parse_log(log)
    expect("ERR-OPEN:OSError:5" in proc.stdout,
           f"builtins.open 写模式被拦（{proc.stdout.strip()!r}）")
    expect("ERR-PATH:OSError:5" in proc.stdout, "pathlib.Path.write_text 被拦（它走 io.open）")
    expect("ERR-FD:OSError:5" in proc.stdout, "os.write（只有 fd）被拦")
    expect("READ-PASSED" in proc.stdout, "读模式放行")
    expect(not victim.exists() and not Path(str(victim) + ".path").exists(),
           "open / pathlib 那两条路没留下文件")
    # os.write 只拦得到写：os.open 已经把空文件建出来了 —— 内容必须一个字都没有。
    fd_file = Path(str(victim) + ".fd")
    expect(not fd_file.exists() or fd_file.stat().st_size == 0,
           "os.write 那条路没写进任何内容")
    # 日志就在 target 前缀下：补丁写自己的观测日志不能被自己的故障拦掉。
    expect(parsed.injected == {"F7"}, f"injected == {{F7}}（实际 {parsed.injected}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")


def test_python_patch_file_after_semantics() -> None:
    print("\nafter=1：第一次写成功，第二次起注入")
    log = STATE / "py-file-after.jsonl"
    target = str(STATE) + "/"
    script = write_script("py-write-after.py", PY_SCRIPT_FILE_WRITE)
    first, second = STATE / "py-after-1.txt", STATE / "py-after-2.txt"
    proc, _ = run_python(script, spec=spec_of("F8f", "file", "write_failed", target, after=1),
                         log=log, args=(str(first), str(second)))
    parsed = parse_log(log)
    expect(f"WROTE:{first.name}" in proc.stdout, f"第一次写成功（{proc.stdout.strip()!r}）")
    expect("ERR:OSError:5" in proc.stdout, "第二次写失败")
    expect(first.exists(), "第一次的文件在")
    expect(not second.exists(), "第二次的文件不在")
    expect(parsed.injected == {"F8f"}, f"injected == {{F8f}}（实际 {parsed.injected}）")


def test_python_patch_fail_safe_on_bad_spec(server_port: int) -> None:
    print("\nfail-safe：规格是坏 JSON ⇒ 宿主照常跑完，log 里有一条 error")
    log = STATE / "py-bad-spec.jsonl"
    script = write_script("py-http-badspec.py", PY_SCRIPT_HTTP)
    proc, _ = run_python(script, spec="{not json", log=log, args=(str(server_port),))
    parsed = parse_log(log)
    expect("STATUS:200" in proc.stdout, f"宿主请求照常成功（{proc.stdout.strip()!r}）")
    expect(proc.returncode == 0, f"宿主没崩（退出码 {proc.returncode}）")
    expect(bool(parsed.errors.get("")), f"有一条 error 事件（实际 {parsed.errors}）")
    expect(parsed.injected == set(), f"没有 injected（实际 {parsed.injected}）")


def test_python_patch_log_write_failure_is_visible(server_port: int) -> None:
    print("\n观测日志写不进去：故障照旧注入，但必须在 stderr 留痕")
    log = STATE / "py-no-such-dir" / "fault.jsonl"
    script = write_script("py-http-badlog.py", PY_SCRIPT_HTTP)
    proc, _ = run_python(script, spec=spec_of("F14", "http", "status_500", "127.0.0.1"),
                         log=log, args=(str(server_port),))
    expect("STATUS:500" in proc.stdout, f"故障照旧注入（{proc.stdout.strip()!r}）")
    expect("观测日志写不进去" in proc.stderr,
           f"stderr 说明观测中断（实际 {proc.stderr.strip()[:160]!r}）")
    expect(not log.exists(), "日志文件确实没写出来")


def test_python_patch_baseline_is_silent(server_port: int) -> None:
    print("\n基线跑：没有规格 ⇒ 补丁是完全静默的 no-op")
    log = STATE / "py-baseline.jsonl"
    script = write_script("py-baseline.py", PY_SCRIPT_BASELINE)
    proc, _ = run_python(script, spec=None, log=log, args=(str(server_port),))
    expect("STATUS:200" in proc.stdout, f"请求正常（{proc.stdout.strip()!r}）")
    expect("ASSERT_ENTRY:function" in proc.stdout, "断言入口照样挂着")
    expect(proc.returncode == 0, f"宿主正常退出（退出码 {proc.returncode}）")
    expect(not log.exists(), "没有规格就不该写日志")

    print("\n有规格但没有日志路径：不注入（无从观测），且宿主不崩")
    proc2, _ = run_python(script, spec=spec_of("F9", "http", "timeout", "127.0.0.1"),
                          log=None, args=(str(server_port),))
    expect("STATUS:200" in proc2.stdout, f"请求正常（{proc2.stdout.strip()!r}）")
    expect(proc2.returncode == 0, f"宿主正常退出（退出码 {proc2.returncode}）")
    expect("ATTEST_FAULT_LOG" in proc2.stderr, "stderr 说明为什么不注入")


def test_python_patch_asserted_entry() -> None:
    print("\nasserted 入口：写一条 asserted 事件，by 指向调用方文件")
    log = STATE / "py-asserted.jsonl"
    script = write_script("py-assert.py", PY_SCRIPT_ASSERT)
    proc, _ = run_python(script, spec=spec_of("F1", "http", "timeout", "billing.internal"),
                         log=log)
    parsed = parse_log(log)
    expect("OK" in proc.stdout, f"宿主照常跑完（{proc.stdout.strip()!r}）")
    expect(parsed.asserted == {"F1"}, f"asserted == {{F1}}（实际 {parsed.asserted}）")
    by = [ev.get("by") for ev in raw_events(log) if ev.get("event") == "asserted"]
    expect(len(by) == 1 and isinstance(by[0], str) and Path(by[0]).name == script.name
           and by[0] != str(python_patch_path()),
           f"by 是第一个非补丁文件（实际 {by!r}）")


def test_python_patch_chains_host_sitecustomize(server_port: int) -> None:
    print("\n链式加载：宿主自己的 sitecustomize 必须被执行（补丁不得改变未被注入路径的行为）")
    host = mkdtemp("attest-host-sitecustomize-")
    marker_dir = mkdtemp("attest-host-marker-")
    (marker_dir / "host_marker.py").write_text(HOST_MARKER_MODULE, encoding="utf-8")
    (host / "sitecustomize.py").write_text(
        HOST_SITECUSTOMIZE.format(marker_dir=str(marker_dir)), encoding="utf-8")
    log = STATE / "py-chain.jsonl"
    script = write_script("py-host-marker.py", PY_SCRIPT_HOST_MARKER)
    # 规格里放一个补丁不认识的 kind:mode ⇒ 补丁**必然**写一条 unsupported 事件；
    # 再配一个 http 故障 ⇒ 证明拦截器装上了、注入照旧生效。
    spec = dump_spec([
        FaultSpec(id="FX", kind="smtp", mode="boom", target="mail.internal"),
        FaultSpec(id="F25", kind="http", mode="status_500", target="127.0.0.1"),
    ])
    proc, _ = run_python(script, spec=spec, log=log, args=(str(server_port),),
                         extra_path=(host,))
    parsed = parse_log(log)
    expect("HOST-MARKER:host-marker-ok" in proc.stdout,
           f"宿主的 sitecustomize 被执行了（它加进 sys.path 的标记模块 import 得到；"
           f"实际 {proc.stdout.strip()[:200]!r}）")
    expect("HOST-SC-ENV:1" in proc.stdout, "宿主 sitecustomize 写的环境变量标记也在")
    expect("STATUS:500" in proc.stdout,
           f"注入照旧生效（{proc.stdout.strip()[:160]!r}）")
    expect(parsed.injected == {"F25"}, f"injected == {{F25}}（实际 {parsed.injected}）")
    expect(parsed.unsupported.get("FX", "").endswith("smtp:boom"),
           f"补丁的事件照旧落盘（实际 {parsed.unsupported}）")
    expect(not parsed.errors, f"补丁自己没报错（实际 {parsed.errors}）")

    print("\n宿主没有 sitecustomize：找不到就什么都不做，不许因此抛错")
    empty = mkdtemp("attest-no-host-sitecustomize-")
    log2 = STATE / "py-chain-none.jsonl"
    script2 = write_script("py-chain-none.py", PY_SCRIPT_HTTP)
    proc2, _ = run_python(script2, spec=spec_of("F26", "http", "status_500", "127.0.0.1"),
                          log=log2, args=(str(server_port),), extra_path=(empty,))
    parsed2 = parse_log(log2)
    expect("STATUS:500" in proc2.stdout,
           f"注入照旧生效（{proc2.stdout.strip()[:160]!r}）")
    expect(parsed2.injected == {"F26"}, f"injected == {{F26}}（实际 {parsed2.injected}）")
    expect(not parsed2.errors,
           f"找不到宿主 sitecustomize 不该报 error（实际 {parsed2.errors}）")
    expect("Error in sitecustomize" not in proc2.stderr,
           f"stderr 里没有 sitecustomize 报错（实际 {proc2.stderr.strip()[:160]!r}）")

    print("\n宿主 sitecustomize 自己抛异常：原样冒给 Python（宿主看到的 stderr 与没有补丁时一致）")
    raiser = mkdtemp("attest-host-sitecustomize-raises-")
    (raiser / "sitecustomize.py").write_text(HOST_SITECUSTOMIZE_RAISES,
                                             encoding="utf-8")
    log3 = STATE / "py-chain-raises.jsonl"
    proc3, _ = run_python(write_script("py-host-raises.py", PY_SCRIPT_OK),
                          spec=spec_of("F27", "http", "status_500", "127.0.0.1"),
                          log=log3, extra_path=(raiser,))
    parsed3 = parse_log(log3)
    expect("Error in sitecustomize" in proc3.stderr and "ValueError" in proc3.stderr,
           f"宿主看到的是 Python 自己的 sitecustomize 报错（实际 {proc3.stderr.strip()[:200]!r}）")
    expect("OK" in proc3.stdout, f"宿主照常跑完（{proc3.stdout.strip()[:120]!r}）")
    expect(proc3.returncode == 0, f"退出码正常（实际 {proc3.returncode}）")
    expect(not parsed3.errors,
           f"宿主的异常不许记成补丁的 error 事件（实际 {parsed3.errors}）")


def test_python_patch_does_not_write_target_repo() -> None:
    print("\nPython 补丁不写目标仓库：模拟的目标仓库目录跑完还是空的")
    expect(sorted(p.name for p in REPO.iterdir()) == [],
           f"目标仓库目录没有新增文件（实际 {sorted(p.name for p in REPO.iterdir())}）")


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass
    srv, url = start_server()
    port = int(srv.server_address[1])
    try:
        test_patch_file_exists()
        test_node_patch_http_timeout(url)
        test_node_patch_http_status_500_via_request(url)
        test_node_patch_http_reset(url)
        test_node_patch_timeout_respects_request_signal(url)
        test_node_patch_timeout_respects_request_object_signal(url)
        test_node_patch_set_timeout_cleared_after_response(url)
        test_node_patch_does_not_touch_non_matching_target(url)
        test_node_patch_db_connect_refused(port)
        test_node_patch_records_unsupported()
        test_node_patch_query_failed_injects_with_fake_pg()
        test_node_patch_unknown_kind_mode_records_unsupported()
        test_node_patch_without_global_fetch_still_injects_via_request(url)
        test_node_patch_no_late_abort_error_after_response(url)
        test_node_patch_no_uncaught_error_without_listener(url)
        test_node_patch_no_late_abort_error_after_destroy(url)
        test_node_patch_file_write_failed()
        test_node_patch_file_realpath_match()
        test_node_patch_after_semantics()
        test_node_patch_fail_safe_on_bad_spec(url)
        test_node_patch_log_write_failure_is_visible(url)
        test_node_patch_baseline_is_silent(url)
        test_node_patch_asserted_entry()
        test_python_patch_entry()
        test_python_patch_http_timeout(port)
        test_python_patch_timeout_hangs_without_host_timeout(port)
        test_python_patch_http_status_500(port)
        test_python_patch_http_reset(port)
        test_python_patch_no_late_error_after_conclusion(port)
        test_python_patch_does_not_touch_non_matching_target(port)
        test_python_patch_after_semantics(port)
        test_python_patch_third_party_client_is_covered(port)
        test_python_patch_records_unsupported_when_http_uninterceptable()
        test_python_patch_db_connect_refused(port)
        test_python_patch_query_failed_injects_with_fake_driver()
        test_python_patch_records_unsupported()
        test_python_patch_driver_patch_failure_does_not_abort_install()
        test_python_patch_sqlite_only_repo_reason_names_sqlite()
        test_python_patch_unknown_kind_mode_records_unsupported()
        test_python_patch_file_write_failed()
        test_python_patch_file_after_semantics()
        test_python_patch_fail_safe_on_bad_spec(port)
        test_python_patch_log_write_failure_is_visible(port)
        test_python_patch_baseline_is_silent(port)
        test_python_patch_asserted_entry()
        test_python_patch_chains_host_sitecustomize(port)
        test_patch_does_not_write_target_repo()
        test_python_patch_does_not_write_target_repo()
    finally:
        srv.shutdown()
        srv.server_close()
        for d in TMPDIRS:
            shutil.rmtree(d, ignore_errors=True)
    print()
    if FAILURES:
        print(f"{len(FAILURES)} 项失败:")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
