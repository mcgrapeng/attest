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


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass
    test_path_insert_is_not_a_db_write()
    test_comment_mention_is_not_a_derived_store()
    test_local_module_is_not_a_third_party_dependency()
    test_static_signal_fail_does_not_block()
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
