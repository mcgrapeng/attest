#!/usr/bin/env python3
"""**仓库边界**的回归测试 —— 模块路径与文件都必须在仓库根内。

**为什么有这条**（2026-12-15 安全审查 P1-1）：

`readiness.py` 的模块路径是**命令行输入**（`readiness.py <module>`），
也是 GitHub Action 的 `module` 输入。原先 `discover_module` 直接
`root / modpath`，**没有边界校验**：

· `readiness.py ../outside --repo repo` 会**读并分析仓库外的文件**，
  报告里出现仓库外的内容（实测：报告里出现了仓库外那个文件的导出符号）；
· 仓库内的**软链**指向仓库外时同样能被读进来（实测：`src/leak.ts` →
  仓库外的 .ts，报告里出现了 `LEAKED_SECRET`）。

对照：`req_plan.py` 那边**有**这道边界（`_module_inside` / `pin_violation`），
只有 readiness 这条主路径漏了 —— 两边口径不一致，本条把它对齐。

**这条要钉住**：
1. `..` 与绝对路径 ⇒ 拒绝，退出码 2，且**不分析**仓库外的文件；
2. 模块目录里的**软链**指向仓库外 ⇒ 那文件不算源码；
3. `--test-dir` 指向仓库外 ⇒ 仓库外的测试文件不算本模块的测试；
4. 仓库内的正常模块（相对路径、`a/../b` 这类规范化后仍在仓库内的写法）
   **不受影响** —— 不能把边界修成「什么都读不到」。
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
FAILURES: list[str] = []
TMPDIRS: list[str] = []

sys.path.insert(0, str(HERE))
import readiness  # noqa: E402


def expect(cond: bool, label: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        FAILURES.append(label)


def mkdtemp() -> Path:
    p = Path(tempfile.mkdtemp())
    TMPDIRS.append(str(p))
    return p


def write(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def main() -> int:
    root = mkdtemp()
    repo = root / "repo"
    outside = root / "outside"

    # 仓库外：一个会泄内容的文件
    write(outside / "leak.ts",
          'export const LEAKED_SECRET = "sk-live-SUPERSECRET";\n')
    # 仓库内：一个正常模块
    write(repo / "src" / "a.ts", "export const a = 1;\n")
    write(repo / "src" / "a.test.ts",
          'import { test } from "node:test";\n'
          'import assert from "node:assert";\n'
          'import { a } from "./a.ts";\n'
          'test("x", () => { assert.equal(a, 1); });\n')
    write(repo / "package.json",
          '{"name":"r","scripts":{"test":"node --test"}}\n')

    print("\n模块路径越界（`..`）⇒ 拒绝")
    m = readiness.discover_module(repo, "../outside")
    expect(not m.sources, "仓库外的模块没有被当成源码")
    expect(not any("outside" in str(p) for p in m.sources),
           "没有任何仓库外的文件进了 sources")

    print("\n模块路径越界（绝对路径）⇒ 拒绝")
    m = readiness.discover_module(repo, str(outside))
    expect(not m.sources, "绝对路径的仓库外模块没有被当成源码")

    print("\n模块目录里的软链指向仓库外 ⇒ 那文件不算源码")
    link = repo / "src" / "leak.ts"
    try:
        link.symlink_to(outside / "leak.ts")
        has_link = True
    except OSError:
        has_link = False
    if has_link:
        m = readiness.discover_module(repo, "src")
        names = [p.name for p in m.sources]
        expect("leak.ts" not in names,
               f"软链指向仓库外的文件不算源码（sources={names}）")
        expect("a.ts" in names, "仓库内的正常源码仍在")
    else:
        print("  skip  本机不支持软链")

    print("\n`--test-dir` 指向仓库外 ⇒ 仓库外的测试不算本模块的测试")
    outside_tests = outside / "test"
    write(outside_tests / "x.test.ts", 'test("x", () => {});\n')
    m = readiness.discover_module(repo, "src", [str(outside_tests)])
    all_repo_tests = [p.name for p in m.repo_tests]
    expect("x.test.ts" not in all_repo_tests,
           f"仓库外的测试文件没进 repo_tests（实际 {all_repo_tests}）")

    print("\n仓库内的正常模块不受影响")
    m = readiness.discover_module(repo, "src")
    expect([p.name for p in m.sources] == ["a.ts"],
           "正常模块的源码被认出来了")
    expect(any(p.name == "a.test.ts" for p in m.tests),
           "正常模块的测试被认出来了")
    # 规范化后仍在仓库内的写法要允许（`a/../b`）—— 与 pin_violation 同一把尺子
    m = readiness.discover_module(repo, "src/../src")
    expect([p.name for p in m.sources] == ["a.ts"],
           "`src/../src` 规范化后仍在仓库内 ⇒ 允许")
    m = readiness.discover_module(repo, ".")
    expect(len(m.sources) >= 1, "`.`（仓库根）仍能认出自己的源码")

    print("\n_file_inside：解完软链后要落在仓库根内")
    expect(readiness._file_inside(repo, repo / "src" / "a.ts"),
           "仓库内的文件 ⇒ 在边界内")
    expect(not readiness._file_inside(repo, outside / "leak.ts"),
           "仓库外的文件 ⇒ 不在边界内")
    if has_link:
        expect(not readiness._file_inside(repo, link),
               "仓库内但软链指向仓库外 ⇒ 不在边界内")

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
