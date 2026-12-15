#!/usr/bin/env python3
"""**子进程环境白名单**的回归测试 —— `NODE_` 不再按前缀放行。

**为什么有这条**（2026-12-15 安全审查 P1-4）：

`proc_env.ALLOW_PREFIX` 里有 `"NODE_"` ⇒ **任何** `NODE_` 开头的环境变量
都透传给子进程。两个问题：

1. **`NODE_OPTIONS` 是可执行代码的入口** ——
   `NODE_OPTIONS=--require <任意路径>` 会让**每一个** node 子进程加载那个
   文件。父进程里带着它 ⇒ 目标仓库的每个测试进程都以 CI 权限执行了
   攻击者指定的代码。`readiness.py` 的 `run_gate` / `run_coverage` 是直接
   用父进程的 `NODE_OPTIONS` 的 ⇒ 这条链是通的。
2. **自造凭据也漏** —— `NODE_SECRET_TOKEN=...` 同样透传（`DENY` 只挡了
   `NODE_AUTH_TOKEN` 一个）。

**修法**：`NODE_` 改成**显式清单**（`NODE_ALLOW`）——
`NODE_PATH` / `NODE_NO_WARNINGS` / `NODE_DISABLE_COLORS` /
`NODE_EXTRA_CA_CERTS`；`NODE_OPTIONS` **不**在清单里。
故障车道自己设 `NODE_OPTIONS`（加载注入补丁），但从父进程继承时**剥掉**
`--require` / `--import` / `--loader` 这些**加载代码**的参数。

**这条要钉住**：
1. `NODE_OPTIONS` 不进子进程；`NODE_SECRET_TOKEN` 这类自造凭据也不进；
2. 该放行的 `NODE_PATH` 仍然放行（不能把白名单修成「什么都不给」）；
3. 故障车道的 `NODE_OPTIONS` 里**只有**自己的 `--require`（没有继承来的
   `--require`）；不加载代码的运行时参数（--max-old-space-size）保留。
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
FAILURES: list[str] = []
TMPDIRS: list[str] = []

sys.path.insert(0, str(HERE))
import proc_env  # noqa: E402
import readiness  # noqa: E402

#: 父环境里预置的键（测完清掉）
_SAVED: dict[str, str | None] = {}


def expect(cond: bool, label: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        FAILURES.append(label)


def setenv(key: str, value: str) -> None:
    _SAVED[key] = os.environ.get(key)
    os.environ[key] = value


def restore() -> None:
    for k, v in _SAVED.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def main() -> int:
    setenv("NODE_OPTIONS", "--require /tmp/attacker.js")
    setenv("NODE_SECRET_TOKEN", "leakme")
    setenv("NODE_PATH", "/some/modules")
    setenv("NODE_OPTIONS", "--require /tmp/attacker.js")

    print("\nNODE_ 前缀不进白名单")
    expect("NODE_" not in proc_env.ALLOW_PREFIX,
           "ALLOW_PREFIX 里没有 NODE_ 前缀")

    print("\nchild_env：NODE_OPTIONS 与自造凭据都不透传")
    env = proc_env.child_env()
    expect("NODE_OPTIONS" not in env,
           f"NODE_OPTIONS 不透传（实际 {env.get('NODE_OPTIONS')!r}）")
    expect("NODE_SECRET_TOKEN" not in env,
           "NODE_SECRET_TOKEN 这类自造凭据不透传")
    expect("NODE_AUTH_TOKEN" not in env, "NODE_AUTH_TOKEN 不透传")

    print("\nchild_env：该放行的 NODE_ 键仍放行")
    expect(env.get("NODE_PATH") == "/some/modules",
           "NODE_PATH 仍透传（运行时配置，不是凭据）")
    for k in ("NODE_NO_WARNINGS", "NODE_DISABLE_COLORS", "NODE_EXTRA_CA_CERTS",
              "NODE_ENV"):
        expect(k in proc_env.NODE_ALLOW, f"{k} 在显式放行清单里")
    expect("NODE_TLS_REJECT_UNAUTHORIZED" not in proc_env.NODE_ALLOW,
           "NODE_TLS_REJECT_UNAUTHORIZED 不放行（它关掉 TLS 证书校验）")
    expect("NODE_OPTIONS" not in proc_env.NODE_ALLOW,
           "NODE_OPTIONS 不在放行清单里（它是代码加载入口）")

    print("\nchild_env：别的白名单不受影响")
    env2 = proc_env.child_env()
    expect("PATH" in env2 and "HOME" in env2, "PATH / HOME 仍透传")
    expect(any(k.startswith("LC_") or k.startswith("PYTHON")
               for k in env2), "LC_ / PYTHON 前缀仍透传")

    print("\n故障车道：NODE_OPTIONS 里只有自己的 --require")
    os.environ["NODE_OPTIONS"] = (
        '--max-old-space-size=4096 --require "/tmp/attacker path.js" '
        '--loader=custom')
    stripped = readiness._node_options_without_code_loaders()
    expect("--require" not in stripped,
           f"父进程的 --require 被剥掉（剩：{stripped!r}）")
    expect("--loader" not in stripped, "父进程的 --loader 被剥掉")
    expect("--max-old-space-size=4096" in stripped,
           "不加载代码的运行时参数保留")

    print("\n故障车道：补丁的 --require 还在，父进程那个不在")
    tmp = Path(tempfile.mkdtemp())
    TMPDIRS.append(str(tmp))
    patch = tmp / "fault_patch_node.js"
    patch.write_text("// patch\n", encoding="utf-8")
    ws = tmp / "ws"
    ws.mkdir()
    env3 = readiness._fault_patch_env(ws, tmp, patch, True, {})
    node_opts = env3.get("NODE_OPTIONS", "")
    expect(f'--require "{patch}"' in node_opts,
           f"补丁的 --require 在（{node_opts!r}）")
    expect("/tmp/attacker" not in node_opts,
           "父进程的 --require 没混进来")
    expect("--loader" not in node_opts, "父进程的 --loader 没混进来")

    print("\n引号不配对的 NODE_OPTIONS ⇒ 整段丢掉（不猜）")
    os.environ["NODE_OPTIONS"] = '--require "unclosed'
    expect(readiness._node_options_without_code_loaders() == "",
           "引号不配对时返回空串")

    print("\n空 NODE_OPTIONS")
    os.environ["NODE_OPTIONS"] = ""
    expect(readiness._node_options_without_code_loaders() == "", "空串 ⇒ 空串")

    restore()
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
