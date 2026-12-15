#!/usr/bin/env python3
"""**故障注入的 file 类 target 边界**的回归测试。

**为什么有这条**（2026-12-15 安全审查 P2-4）：

原报告建议「file 类故障的 target 必须落在目标仓库根内」。**那条建议是错的**
—— 核实后有三条反证：

1. 文档里的示例就是仓库外的：`F3 | file write_failed | /var/lib/app/state`
   （`references/workflow.md`）—— file target 指的是**被测应用运行时的
   写入路径**（数据目录、缓存目录），本来就不在仓库里。
2. 现有测试明确期望它**通过**校验：
   `expect(validate_target("file", "/var/lib/app/state") is None, ...)`
3. 注入补丁**只拦写、只抛 EIO，从不写任何东西**
   （Node `throw err` / Python `return OSError(errno.EIO)`）——
   拦的是「这次写失败」，不是「往那儿写东西」⇒ 没有安全收益。

所以真正要修的是**另外两个缺陷**，它们会让故障打到**不该打的目录**上：

1. **文件系统根 target** —— 前缀匹配下 `/` 命中**每一个**绝对路径
   （`'/etc/passwd'.startswith('/')` 为真）⇒ 整条故障车道变成「任何写都失败」，
   判据全部失真。`//`、`/.` 规范化后也是根。
2. **前缀不按路径边界** —— 裸 `startsWith` 把 `/var/lib/application/x` 判成
   在 `/var/lib/app` 之下 ⇒ 故障打在了**别的目录**上。

**修法**：
· `fault_inject.validate_target` —— 文件系统根报红；
· 两个补丁的路径匹配改成**按路径边界**（等于 root，或落在 `root + '/'` 之下）。

**这条要钉住**：
1. 根 target（`/` `//` `/.`）报红，合法的绝对路径照旧通过；
2. 补丁命中 root 本身与 root 之下，**不命中**同前缀的兄弟目录；
3. root 带不带尾斜杠都认（计划里两种写法都有）。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from fault_inject import (  # noqa: E402
    ENV_LOG,
    ENV_SPEC,
    FaultSpec,
    dump_spec,
    node_patch_path,
    parse_log,
    python_patch_path,
    validate_target,
)

FAILURES: list[str] = []
TMPDIRS: list[Path] = []


def expect(cond: bool, label: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        FAILURES.append(label)


def mkdtemp() -> Path:
    p = Path(tempfile.mkdtemp())
    TMPDIRS.append(p)
    return p


#: Python 补丁以 `sitecustomize.py` 的形式加载：复制进临时目录，运行时排在
#: `PYTHONPATH` **最前面**（排在后面会被目标仓库自己的 sitecustomize.py 盖掉）。
PY_PATCH_DIR = mkdtemp()
shutil.copyfile(python_patch_path(), PY_PATCH_DIR / "sitecustomize.py")


def spec_of(fid: str, kind: str, mode: str, target: str,
            after: int = 0) -> str:
    return dump_spec([FaultSpec(id=fid, kind=kind, mode=mode,
                                target=target, after=after)])


#: 写一个文件并打印结果的 Node 脚本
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

#: 同上的 Python 版
SCRIPT_WRITE_PY = """
import sys
for p in sys.argv[1:]:
    try:
        with open(p, "w") as f:
            f.write("x")
        print("WROTE:" + p.rsplit("/", 1)[-1])
    except OSError as e:
        print("ERR:" + (getattr(e, "errno", None) and str(e.errno) or e.__class__.__name__))
        sys.exitCode = 6
"""


def run_node(script: Path, *, spec: str, log: Path,
             args: tuple[str, ...]) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.pop("NODE_OPTIONS", None)
    env["NODE_OPTIONS"] = f'--require "{node_patch_path()}"'
    env["ATTEST_FAULT_SPEC"] = spec
    env["ATTEST_FAULT_LOG"] = str(log)
    return subprocess.run(["node", str(script), *args],
                          capture_output=True, text=True, timeout=30, env=env)


def run_python(script: Path, *, spec: str, log: Path,
               args: tuple[str, ...]) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    # 补丁以 `sitecustomize.py` 的形式加载：排在 PYTHONPATH **最前面**
    # （排在后面会被目标仓库自己的 sitecustomize.py 盖掉）。
    env["PYTHONPATH"] = str(PY_PATCH_DIR)
    env["ATTEST_FAULT_SPEC"] = spec
    env["ATTEST_FAULT_LOG"] = str(log)
    return subprocess.run([sys.executable, str(script), *args],
                          capture_output=True, text=True, timeout=30, env=env)


def main() -> int:
    print("\nvalidate_target：文件系统根报红")
    for t in ("/", "//", "/."):
        r = validate_target("file", t)
        expect(r is not None, f"file target {t!r} 报红（实际 {r!r}）")
    for t in ("/var", "/var/lib/app/state", "/tmp/data"):
        expect(validate_target("file", t) is None,
               f"file target {t!r} 合规")
    # 文档里的示例必须仍然通过（它就在仓库外）
    expect(validate_target("file", "/var/lib/app/state") is None,
           "文档示例 /var/lib/app/state 仍然合规（file target 可以在仓库外）")

    print("\nvalidate_target：其它 kind 不受影响")
    expect(validate_target("http", "billing.internal") is None,
           "http 的主机名合规")
    expect(validate_target("db", "5432") is None, "db 的端口合规")
    expect(validate_target("file", "relative/path") is not None,
           "file 仍要绝对路径")

    root = mkdtemp()
    app = root / "app"
    app.mkdir()
    sibling = root / "app-sibling"
    sibling.mkdir()
    log = root / "log.jsonl"

    print("\nNode 补丁：命中 root 之下，不命中同前缀的兄弟目录")
    js = root / "w.js"
    js.write_text(SCRIPT_WRITE, encoding="utf-8")
    # 命中：root/app 之下
    victim = app / "data.txt"
    proc = run_node(js, spec=spec_of("F1", "file", "write_failed", str(app)),
                    log=log, args=(str(victim),))
    expect("ERR:EIO" in proc.stdout,
           f"root 之下的写被拦下（{proc.stdout.strip()!r}）")
    expect(not victim.exists(), "被拦下的写没落盘")

    # 不命中：同前缀的兄弟目录 /app-sibling
    log2 = root / "log2.jsonl"
    other = sibling / "data.txt"
    proc2 = run_node(js, spec=spec_of("F2", "file", "write_failed", str(app)),
                     log=log2, args=(str(other),))
    expect("ERR:EIO" not in proc2.stdout,
           f"同前缀的兄弟目录不被拦（{proc2.stdout.strip()!r}）")
    expect(other.exists(), "兄弟目录的文件写出来了")

    print("\nNode 补丁：root 带尾斜杠也认")
    log3 = root / "log3.jsonl"
    victim3 = app / "d2.txt"
    proc3 = run_node(js, spec=spec_of("F3", "file", "write_failed", str(app) + "/"),
                     log=log3, args=(str(victim3),))
    expect("ERR:EIO" in proc3.stdout,
           f"root 带尾斜杠时仍命中（{proc3.stdout.strip()!r}）")

    print("\nPython 补丁：同样的边界口径")
    py = root / "w.py"
    py.write_text(SCRIPT_WRITE_PY, encoding="utf-8")
    logp = root / "logp.jsonl"
    pvictim = app / "pdata.txt"
    procp = run_python(py, spec=spec_of("P1", "file", "write_failed", str(app)),
                       log=logp, args=(str(pvictim),))
    expect("ERR:" in procp.stdout and "WROTE" not in procp.stdout,
           f"root 之下的写被拦下（{procp.stdout.strip()!r}）")
    expect(not pvictim.exists(), "被拦下的写没落盘")

    logp2 = root / "logp2.jsonl"
    pother = sibling / "pdata.txt"
    procp2 = run_python(py, spec=spec_of("P2", "file", "write_failed", str(app)),
                        log=logp2, args=(str(pother),))
    expect("WROTE" in procp2.stdout,
           f"同前缀的兄弟目录不被拦（{procp2.stdout.strip()!r}）")

    print("\n观测日志：命中时记 injected")
    parsed = parse_log(log)
    expect(parsed.injected == {"F1"}, f"injected == {{F1}}（实际 {parsed.injected}）")

    print()
    for p in TMPDIRS:
        shutil.rmtree(p, ignore_errors=True)
    if FAILURES:
        print(f"失败 {len(FAILURES)} 条：")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
