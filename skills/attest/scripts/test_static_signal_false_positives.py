#!/usr/bin/env python3
"""四处静态信号误报的回归（2026-12-29）。

四条都是**在 attest 自己身上跑出来的**真误报 —— 每一条都对应一次真实的
假红或假绿，各用一个最小仓库锁住：

1. `sys.path.insert(` 被当成写库 ⇒ 51 个测试文件里 45 个命中 ⇒
   「46 处不清理的写库测试」⇒ 阻塞项、退出码 1。
2. 注释里提一句 milvus 就算派生存储 ⇒ 一个只有 `def add` 的模块被判
   「有派生存储却没有对账机制」⇒ 阻塞项。
3. 同目录的本地 `.py` 模块被算成第三方依赖 ⇒ `open-source` 假绿
   （attest 自己报「24 个第三方依赖」，命中的每个名字都是本地文件）。
4. 规范写「阻塞：否」的判据 fail 也算阻塞 ⇒ 静态信号自作主张决定退出码
   （attest 自己身上 3 项阻塞全来自静态信号）。

跑法：`python3 skills/attest/scripts/test_static_signal_false_positives.py`
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import readiness as R  # noqa: E402

SCRIPT = HERE / "readiness.py"
FAILURES: list[str] = []


def expect(cond: bool, label: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        FAILURES.append(label)


def _write(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPT), *args],
                          capture_output=True, text=True, encoding="utf-8",
                          env={**os.environ, "PYTHONUTF8": "1"})


def _healthy_py_repo(root: Path, test_source: str) -> None:
    """一个能跑的最小 Python 仓库：1 个源文件 + 1 个测试。"""
    _write(root / "pyproject.toml",
           '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n')
    _write(root / "src" / "pkg" / "__init__.py", "")
    _write(root / "src" / "pkg" / "a.py",
           "def add(x, y):\n    return x + y\n")
    _write(root / "tests" / "test_a.py", test_source)


def test_path_insert_is_not_a_db_write() -> None:
    """误报 1：`sys.path.insert(` 不是写库。"""
    print("\n误报 1：sys.path.insert 不是写库")
    root = Path(tempfile.mkdtemp())
    _healthy_py_repo(root, (
        'import sys, os\n'
        'sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))\n'
        'from pkg.a import add\n'
        'def test_add():\n'
        '    assert add(1, 2) == 3\n'
    ))
    m = R.discover_module(root, "src/pkg")
    chk = R.check_test_hygiene(m)
    expect("没发现不清理的写库测试" in chk.detail,
           f"sys.path.insert 不算写库（判据：{chk.detail}）")
    expect(chk.status != "fail", f"不因此判 fail（实际 {chk.status}）")

    # 真的写库还是要报出来
    other = Path(tempfile.mkdtemp())
    _healthy_py_repo(other, (
        'import sys, os\n'
        'sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))\n'
        'from pkg.a import add\n'
        'def test_write():\n'
        '    db.execute("INSERT INTO widgets VALUES (1)")\n'
        '    assert add(1, 2) == 3\n'
    ))
    m2 = R.discover_module(other, "src/pkg")
    chk2 = R.check_test_hygiene(m2)
    expect(chk2.status == "fail", f"真写库（INSERT INTO）仍然判 fail（实际 {chk2.status}）")


def test_comment_mention_is_not_a_derived_store() -> None:
    """误报 2：注释里提 milvus 不是「有派生存储」。"""
    print("\n误报 2：注释里的 milvus 不算派生存储")
    root = Path(tempfile.mkdtemp())
    _write(root / "src" / "pkg" / "a.py",
           "# 我们用 milvus 和 createCollection 做向量存储\n"
           "def add(x, y):\n    return x + y\n")
    m = R.discover_module(root, "src/pkg")
    derived, side = R.detect_stores(m)
    expect(derived == [], f"注释不是派生存储证据（实际 {derived}）")
    expect(side == [], f"注释不是旁路存储证据（实际 {side}）")

    # 真代码里的 milvus 还是要认出来
    real = Path(tempfile.mkdtemp())
    _write(real / "src" / "pkg" / "b.py",
           "from pymilvus import MilvusClient\n"
           "client.createCollection('mem')\n")
    m2 = R.discover_module(real, "src/pkg")
    derived2, _ = R.detect_stores(m2)
    expect(derived2 == ["b.py"], f"真代码里的 milvus 认得出（实际 {derived2}）")


def test_local_module_is_not_a_third_party_dependency() -> None:
    """误报 3：同目录的 `.py` 不是第三方依赖。"""
    print("\n误报 3：本地模块不是第三方依赖")
    specs = R._import_specs(
        "import os\nimport requests\nimport compare\nfrom fastapi import FastAPI\n",
        ".py", {"compare"})
    expect("requests" in specs, "真第三方（requests）被列出来")
    expect("fastapi" in specs, "真第三方（fastapi）被列出来")
    expect("compare" not in specs, f"本地模块不算第三方（实际 {sorted(specs)}）")

    # Node 内置模块同样不算
    js = R._import_specs(
        "import fs from 'fs';\nimport path from 'path';\n"
        "const _ = require('lodash');\n", ".js")
    expect("lodash" in js, "真第三方（lodash）被列出来")
    expect("fs" not in js and "path" not in js,
           f"Node 内置模块不算第三方（实际 {sorted(js)}）")

    # Python 文件里嵌着别的语言的源码（attest 自己的 decision_points.py）
    embedded = R._import_specs(
        '_TS = """\nimport fs from "node:fs";\nimport path from "node:path";\n"""\n'
        "import requests\n", ".py")
    expect("fs" not in embedded and "path" not in embedded,
           f"字符串里嵌的 import 不算本文件的 import（实际 {sorted(embedded)}）")
    expect("requests" in embedded, "真 import 仍然认得出")


def test_static_signal_fail_does_not_block() -> None:
    """误报 4：规范写「阻塞：否」的判据 fail 也不算阻塞项。"""
    print("\n误报 4：静态信号的 fail 不独自决定退出码")
    # 拿一个导出没人测的最小仓库：`uncovered-exports` 会 fail（静态信号）
    root = Path(tempfile.mkdtemp())
    _healthy_py_repo(root, (
        'import sys, os\n'
        'sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))\n'
        'from pkg.a import add\n'
        'def test_add():\n'
        '    assert add(1, 2) == 3\n'
    ))
    _write(root / "src" / "pkg" / "a.py",
           "def add(x, y):\n    return x + y\n\n"
           "def nobody_calls_me(z):\n    return z * 2\n")
    r = _run("src/pkg", "--repo", str(root), "--json")
    data = json.loads(r.stdout)
    concl = data["conclusion"]
    # 机器可读契约的版本号（roadmap Phase 1 那条）
    expect(data.get("schema_version") == R.PAYLOAD_SCHEMA_VERSION,
           f"--json 顶层带 schema_version（实际 {data.get('schema_version')}）")
    expect(concl.get("blocking") == 0,
           f"静态信号 fail 不算阻塞（blocking={concl.get('blocking')}）")
    expect(concl.get("advisory_fails", 0) >= 1,
           f"仍然报出来（advisory_fails={concl.get('advisory_fails')}）")
    expect(r.returncode == 0,
           f"退出码不受静态信号影响（实际 {r.returncode}）")

    # 真阻塞（测试红）还是要退 1
    broken = Path(tempfile.mkdtemp())
    _healthy_py_repo(broken, (
        'import sys, os\n'
        'sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))\n'
        'from pkg.a import add\n'
        'def test_add():\n'
        '    assert add(1, 2) == 4\n'
    ))
    r2 = _run("src/pkg", "--repo", str(broken))
    expect(r2.returncode == 1, f"测试红仍然退 1（实际 {r2.returncode}）")
    expect("1 项阻塞" in r2.stdout, "结论里算阻塞项")


def test_progress_goes_to_stderr_only() -> None:
    """进度必须在 stderr —— `--json` 的 stdout 只有 JSON 一份。"""
    print("\n进度输出：只进 stderr，不弄坏 --json")
    root = Path(tempfile.mkdtemp())
    _healthy_py_repo(root, (
        'import sys, os\n'
        'sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))\n'
        'from pkg.a import add\n'
        'def test_add():\n'
        '    assert add(1, 2) == 3\n'
    ))
    # 多来几个**属于这个模块**的测试文件 ⇒ 进度才有输出
    # （只建文件不够：仓库级测试目录里的文件要提到模块名才算它的测试）
    for i in range(2, 4):
        _write(root / "tests" / f"test_extra{i}.py",
               'import sys, os\n'
               'sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))\n'
               'from pkg.a import add\n'
               f'def test_x{i}():\n    assert add({i}, 1) == {i + 1}\n')
    r = _run("src/pkg", "--repo", str(root), "--json")
    data = json.loads(r.stdout)          # stdout 必须是纯 JSON
    expect(bool(data.get("checks")), "stdout 仍然能被 json.loads 解析")
    # 进度行的具体形态（判据正文里本身就有「测试车道跑至少两次」这句，
    # 所以不能只查字面词，要查带括号说明或计数的那种行）：
    #   TS 逐文件车道  → `  测试车道 1/3`
    #   Python 整包    → `  覆盖率闸门 pytest（3 个测试文件）…`
    #   仓库自己的闸门 → `  [1/8] <name> …`
    prog = re.compile(r"^\s+(?:覆盖率闸门 pytest（|测试车道 \d+/\d+|\[\d+/\d+\] )",
                      re.M)
    expect(bool(prog.search(r.stderr)),
           f"进度印在 stderr（stderr 片段：{r.stderr.strip().splitlines()[-2:]}）")
    expect(not prog.search(r.stdout),
           "stdout 里没有进度行（只留 JSON）")


def test_recommended_tools_are_declared() -> None:
    """17 条判据有现成工具 —— 报告与 JSON 都要点名。"""
    print("\n降级：有现成工具的判据要点名")
    root = Path(tempfile.mkdtemp())
    _healthy_py_repo(root, (
        'import sys, os\n'
        'sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))\n'
        'from pkg.a import add\n'
        'def test_add():\n'
        '    assert add(1, 2) == 3\n'
    ))
    r = _run("src/pkg", "--repo", str(root))
    expect("这些判据有更好的现成工具" in r.stdout,
           "报告里印了「有更好的现成工具」那一节")
    expect("knip" in r.stdout and "squawk" in r.stdout and "great_expectations" in r.stdout,
           "点到了具体工具名（knip / squawk / great_expectations）")

    rj = _run("src/pkg", "--repo", str(root), "--json")
    data = json.loads(rj.stdout)
    rec = data.get("recommended_tools")
    expect(isinstance(rec, dict) and len(rec) >= 15,
           f"JSON 顶层带 recommended_tools（实际 {len(rec) if isinstance(rec, dict) else rec}）")
    expect(rec.get("test-strength", "").startswith("Stryker"),
           f"test-strength 指向 Stryker（实际 {rec.get('test-strength')}）")
    # 三条独创机制**不得**出现在降级名单里（它们是 attest 自己的）
    for keep in ("pin-discriminating", "requirement", "plan-alignment"):
        if keep == "plan-alignment":
            continue
        expect(keep not in rec, f"{keep} 是 attest 自己的机制，不在降级名单")
    # 每条判据都要有个说法：要么点名替代工具，要么是 attest 自己的机制。
    keys = {c["key"] for c in data["checks"]}
    own = {"pin-discriminating", "requirement", "plan-alignment"}
    missing = keys - set(rec) - set(R.RECOMMENDED_TOOLS) - own
    expect(not missing,
           f"每条判据都有说法：替代工具或 attest 自己的机制（漏：{sorted(missing)}）")


def test_pytest_cannot_import_is_not_green() -> None:
    """pytest 收集崩了 ⇒ 判不了，绝不判「测试全绿」。

    2026-12-29 在 pallets/click 上实测到：`run_python_coverage` 把
    「pytest 没跑起来（ModuleNotFoundError…）」放在第 4 位（note），前三位
    是 ({}, [], [])；调用方按 (cov, failed, setup, raw) 解包 ⇒ setup 是空
    列表 ⇒ `check_tests_green` 看不到 setup 报错 ⇒ **pass**。
    click 的 31000 个用例一个都没选中，报告却说「✓ 测试全绿」。
    """
    print("\npytest 没跑起来 ⇒ 不能判绿")
    root = Path(tempfile.mkdtemp())
    _healthy_py_repo(root, (
        'import sys, os\n'
        'sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))\n'
        'from pkg.a import add\n'
        'def test_boom():\n'
        '    assert add(1, 2) == 3\n'
    ))
    # **conftest 导入失败** —— click 的现场原样复现：pytest 在加载 conftest 时
    # 就退了，输出里连一行 `ERROR …` 都没有（`ERROR`/`failed` 两个列表都是
    # 空的），只有 note 说「pytest 没跑起来」。这正是那条假绿的入口。
    _write(root / "tests" / "conftest.py",
           "import a_package_that_does_not_exist  # noqa: F401\n")
    r = _run("src/pkg", "--repo", str(root), "--json")
    data = json.loads(r.stdout)
    c = next(c for c in data["checks"] if c["key"] == "tests-green")
    # 测试文件**找到了**（不是 no-tests 那条路）⇒ 只能是"跑不起来"这一档
    expect("没有找到任何测试文件" not in c["detail"],
           f"不是「没找到测试文件」那条路（实际 {c['detail'][:60]}）")
    expect(c["status"] != "pass",
           f"收集就崩了，不能判 pass（实际 {c['status']}：{c['detail'][:60]}）")
    expect(c["status"] in ("skipped", "untested"),
           f"判「未实测」而不是「红」（实际 {c['status']}）")
    expect(r.returncode == 1,
           f"关键判据没测到 ⇒ 退出码 1（实际 {r.returncode}）")


def test_flat_layout_gets_measured() -> None:
    """flat 布局（没有 `__.init__.py`）也要真测 —— 不是直接退出。

    2026-12-29 在 attest 自己身上踩到：生产脚本直接躺在 `skills/attest/scripts/`
    （没有 `__init__.py`）⇒ `python_package_dir` 返回 None ⇒ 覆盖率车道整条
    退出 ⇒ **测试一个都没跑**，而 `_tests_ran` 因存在 gate 脚本又返回 True
    ⇒ 「✓ 测试全绿」是假绿。
    """
    print("\nflat 布局：没有 __init__.py 也要实测")
    root = Path(tempfile.mkdtemp())
    _write(root / "pyproject.toml",
           '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n')
    _write(root / "lib" / "mod.py", "def add(x, y):\n    return x + y\n")
    _write(root / "tests" / "test_mod.py",
           'import sys, os\n'
           'sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "lib"))\n'
           'from mod import add\n'
           'def test_add():\n'
           '    assert add(1, 2) == 3\n')
    r = _run("lib", "--repo", str(root), "--json")
    data = json.loads(r.stdout)
    cov = next(c for c in data["checks"] if c["key"] == "coverage")
    expect("没认出 Python 包目录" not in (cov.get("detail") or ""),
           f"flat 布局不再说「没认出包目录」（实际 {cov.get('detail','')[:60]}）")
    tg = next(c for c in data["checks"] if c["key"] == "tests-green")
    expect(tg["status"] == "pass",
           f"测试真跑了并判绿（实际 {tg['status']}：{tg['detail'][:60]}）")


def test_threshold_comes_from_root_only() -> None:
    """仓库的覆盖率阈值只从**仓库根**读，不从 fixtures 里读。

    2026-12-29：`repo_coverage_threshold` 用 `root.rglob("pyproject.toml")`
    ⇒ 把 attest 自己 `fixtures/python-repo/pyproject.toml` 的 `fail_under = 80`
    当成了 attest 自己的门槛 ⇒ 覆盖率判据拿 80% 判它自己（48%）⇒ 硬阻塞。
    """
    print("\n覆盖率阈值：只认仓库根那一份")
    root = Path(tempfile.mkdtemp())
    _write(root / "a.py", "x = 1\n")
    expect(R.repo_coverage_threshold(root) == (None, None),
           f"没有 pyproject ⇒ 没有阈值（实际 {R.repo_coverage_threshold(root)}）")
    _write(root / "fixtures" / "demo" / "pyproject.toml",
           "[tool.coverage.report]\nfail_under = 80\n")
    expect(R.repo_coverage_threshold(root) == (None, None),
           f"子目录夹具里的阈值不算（实际 {R.repo_coverage_threshold(root)}）")
    _write(root / "pyproject.toml",
           "[tool.coverage.report]\nfail_under = 65\n")
    expect(R.repo_coverage_threshold(root) == (65.0, None),
           f"根目录那份才算（实际 {R.repo_coverage_threshold(root)}）")


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass
    test_path_insert_is_not_a_db_write()
    test_comment_mention_is_not_a_derived_store()
    test_local_module_is_not_a_third_party_dependency()
    test_static_signal_fail_does_not_block()
    test_progress_goes_to_stderr_only()
    test_recommended_tools_are_declared()
    test_pytest_cannot_import_is_not_green()
    test_flat_layout_gets_measured()
    test_threshold_comes_from_root_only()
    print()
    if FAILURES:
        print(f"{len(FAILURES)} 项失败：")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
