#!/usr/bin/env python3
"""反向验证（self-check）的回归测试。

守的是 selfcheck.py 的**契约**，不是它的实现细节：

    - drop-test / inject-sleep / strip-observability / drop-error-case
      四种故障各自能让对应判据翻红
    - 判不出时如实报「没法证明」，不包装成「验证通过」
    - 绝不改用户仓库的任何文件
    - 判据 id 取自 readiness.py --json 的真实字段

    python3 scripts/test_selfcheck.py
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SELFCHECK = HERE / "selfcheck.py"
READINESS = HERE / "readiness.py"
#: skill 在 skills/attest/ 下，仓库根再往上两级（黄金 fixture 在那里）
ROOT = HERE.parents[2]
FAILURES: list[str] = []
TMPDIRS: list[Path] = []

sys.path.insert(0, str(HERE))
import selfcheck  # noqa: E402


def expect(cond: bool, label: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        FAILURES.append(label)


def mkdtemp() -> Path:
    p = Path(tempfile.mkdtemp())
    TMPDIRS.append(p)
    return p


def write(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def snapshot(root: Path) -> dict[str, tuple]:
    """目录里每个文件的 (mtime_ns, size, sha256) —— 用来证明"没被改过"。"""
    out: dict[str, tuple] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != "node_modules"]
        for fn in sorted(filenames):
            p = Path(dirpath) / fn
            try:
                data = p.read_bytes()
            except OSError:
                continue
            out[str(p.relative_to(root))] = (
                p.stat().st_mtime_ns, len(data),
                hashlib.sha256(data).hexdigest())
    return out


# ---------------------------------------------------------------- 合成仓库


def make_ts_repo(root: Path) -> None:
    """TS 仓：测试 colocated，模块有导出且测试引用了它。"""
    write(root / "package.json", json.dumps(
        {"name": "sc-ts", "version": "0.0.0", "private": True,
         "type": "module", "scripts": {"test": "node --test"}}, indent=2))
    write(root / "src" / "calc.ts",
          "export function add(a: number, b: number): number {\n"
          "  return a + b;\n}\n\n"
          "export function subtract(a: number, b: number): number {\n"
          "  return a - b;\n}\n")
    write(root / "src" / "calc.test.ts",
          'import assert from "node:assert";\n'
          'import test from "node:test";\n\n'
          'import { add, subtract } from "./calc.ts";\n\n'
          'test("add returns the sum", () => {\n'
          "  assert.strictEqual(add(2, 3), 5);\n"
          "});\n\n"
          'test("subtract returns the difference", () => {\n'
          "  assert.strictEqual(subtract(5, 3), 2);\n"
          "});\n")


def make_python_repo(root: Path) -> None:
    """Python 仓：pytest 系，测试在 tests/ 下。"""
    write(root / "pyproject.toml",
          '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n')
    write(root / "src" / "pkg" / "__init__.py", "")
    write(root / "src" / "pkg" / "core.py",
          "def add(a, b):\n    return a + b\n\n\n"
          "def multiply(a, b):\n    return a * b\n")
    write(root / "tests" / "test_core.py",
          "from pkg.core import add, multiply\n\n\n"
          "def test_add_returns_the_sum():\n"
          "    assert add(2, 3) == 5\n\n\n"
          "def test_multiply_returns_the_product():\n"
          "    assert multiply(2, 3) == 6\n")


def make_no_test_repo(root: Path) -> None:
    """没有测试文件的仓 —— 没有可注入的故障目标。"""
    write(root / "package.json", json.dumps(
        {"name": "sc-no-test", "version": "0.0.0", "private": True,
         "type": "module", "scripts": {"test": "node --test"}}, indent=2))
    write(root / "src" / "thing.ts",
          "export function thing(): string {\n  return 'thing';\n}\n")


def make_test_dir_repo(root: Path) -> None:
    """仓库级 test/ 布局：模块里没有 colocated 测试，测试在 test/ 下。"""
    write(root / "package.json", json.dumps(
        {"name": "sc-test-dir", "version": "0.0.0", "private": True,
         "type": "module", "scripts": {"test": "node --test"}}, indent=2))
    write(root / "src" / "calc.ts",
          "export function add(a: number, b: number): number {\n"
          "  return a + b;\n}\n")
    write(root / "test" / "calc.test.ts",
          'import assert from "node:assert";\n'
          'import test from "node:test";\n\n'
          'import { add } from "../src/calc.ts";\n\n'
          'test("add returns the sum", () => {\n'
          "  assert.strictEqual(add(2, 3), 5);\n"
          "});\n")


def make_error_block_repo(root: Path) -> None:
    """Python 仓：模块里有一个**带可观测性调用**的错误处理块，测试触达了它。"""
    write(root / "pyproject.toml",
          '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n')
    write(root / "src" / "pkg" / "__init__.py", "")
    write(root / "src" / "pkg" / "core.py",
          "import logging\n\n"
          "logger = logging.getLogger(__name__)\n\n\n"
          "def load(value):\n"
          "    try:\n"
          "        return int(value)\n"
          "    except ValueError as err:\n"
          "        logger.warning('load 降级：%s', err)\n"
          "        return 0\n")
    write(root / "tests" / "test_core.py",
          "from pkg.core import load\n\n\n"
          "def test_load_falls_back_on_bad_input():\n"
          "    assert load('x') == 0\n")


# ---------------------------------------------------------------- 用例


def test_with_deps_links_dependencies() -> None:
    print("\n--with-deps：把依赖目录软链进副本（不复制体积）")
    sys.path.insert(0, str(HERE))
    import selfcheck as sc  # noqa: E402

    repo = mkdtemp()
    (repo / "node_modules" / "left-pad").mkdir(parents=True)
    (repo / "node_modules" / "left-pad" / "index.js").write_text(
        "module.exports = 1;\n", encoding="utf-8")
    dst = mkdtemp()
    linked = sc.link_deps(repo, dst, names=sc.SELFCHECK_DEP_DIRS)
    expect("node_modules" in linked, "node_modules 被软链进副本")
    link = dst / "node_modules"
    expect(link.is_symlink(), "是软链（不复制体积）")
    expect(link.resolve() == (repo / "node_modules").resolve(),
           "指向原仓库的依赖目录")
    expect((link / "left-pad" / "index.js").is_file(),
           "软链过去的依赖内容可读")
    # 不带依赖时不该有软链
    repo2 = mkdtemp()
    (repo2 / "src").mkdir(parents=True)
    dst2 = mkdtemp()
    linked2 = sc.link_deps(repo2, dst2, names=sc.SELFCHECK_DEP_DIRS)
    expect(not linked2, "原仓库没有依赖目录时不软链")


def test_strip_observability_flips_unobservable() -> None:
    print("\n错误处理块：strip-observability 让「错误处理缺可观测性」"
          "从无发现翻成有发现")
    repo = mkdtemp()
    make_error_block_repo(repo)
    before_snapshot = snapshot(repo)
    res = selfcheck.run_selfcheck("src", repo, faults=("strip-observability",))
    f = res["faults"][0]
    expect(f["kind"] == "strip-observability",
           "产出 strip-observability 这一条故障记录")
    expect(f["target"] == "src/pkg/core.py",
           f"目标选中了带可观测性的源码（实际 {f['target']}）")
    expect(f["expected_check"] == "error_handling_unobservable",
           "预期翻红的判据是 error_handling_unobservable")
    expect(f["before"] and not f["before"]["evidence"], "注入前无发现")
    expect(f["after"] and f["after"]["status"] == "warn", "注入后是 warn")
    expect(f["after"] and f["after"]["evidence"], "注入后有发现")
    expect(f["flipped"] is True, "flipped 为真（按发现条数判，不按 pass → 红）")
    expect(res["verdict"] == "反向验证通过", "结论是「反向验证通过」")
    expect(res["exit_code"] == 0, "退出码 0")
    expect(snapshot(repo) == before_snapshot, "用户仓库没被改过")

    print("\n没有错误处理块的仓：如实报没有可注入的目标")
    plain = mkdtemp()
    make_python_repo(plain)
    res2 = selfcheck.run_selfcheck("src", plain, faults=("strip-observability",))
    f2 = res2["faults"][0]
    expect(f2["target"] is None and f2["flipped"] is False,
           "没有目标就不算翻红")
    expect("没有识别出错误处理块" in f2["note"],
           f"note 说清了为什么没法注入（实际：{f2['note']}）")


def _has_pytest_cov() -> bool:
    """pytest-cov 装了吗 —— 与 `run_fixtures.sh` 的 `have_pytest_cov` 同一口径。

    这条判据要的是**行级覆盖率**（`pytest-cov`），只有 pytest 是不够的：
    没装 pytest-cov 时覆盖率车道不产出数据，判据退化成 untested，
    走非跳过路径会在 `after["status"] == "warn"` 上硬失败。
    """
    exe = shutil.which("pytest")
    if not exe:
        return False
    try:
        r = subprocess.run([exe, "--help"], capture_output=True, text=True,
                           encoding="utf-8", timeout=60)
    except (OSError, subprocess.SubprocessError):
        return False
    return "--cov" in (r.stdout or "") + (r.stderr or "")


def test_drop_error_case_flips_unexercised() -> None:
    """R37：两个黄金 fixture 上，移除用例（保留 import）让「错误路径从未被测试触达」
    从无发现翻成 warn，同时「导出的逻辑都有测试」**不**翻（那是 drop-test 的职责）。"""
    print("\ndrop-error-case：移除用例（保留 import）⇒ 错误块不再被触达")
    ran = 0
    for name, ready in (("fault-ts", lambda: bool(shutil.which("node"))),
                        ("fault-py", _has_pytest_cov)):
        repo = ROOT / "fixtures" / name
        if not repo.is_dir():
            print(f"  跳过 {name}（fixture 不在）")
            continue
        if not ready():
            print(f"  跳过 {name}（本机没有 node / pytest-cov，跑不出覆盖率）")
            continue
        before_snapshot = snapshot(repo)
        res = selfcheck.run_selfcheck("src", repo, faults=("drop-error-case",))
        f = res["faults"][0]
        if f["target"] is None:
            # 环境缺口（没有 TS AST 后端）⇒ 如实说，不当成通过
            print(f"  跳过 {name}：{f['note'][:90]}")
            continue
        ran += 1
        expect(f["kind"] == "drop-error-case", f"{name}：产出 drop-error-case 记录")
        expect(f["expected_check"] == "error_paths_unexercised",
               f"{name}：预期判据是 error_paths_unexercised")
        expect(f["before"] and not f["before"]["evidence"],
               f"{name}：注入前无发现（evidence 为空）")
        expect(f["after"] and f["after"]["status"] == "warn",
               f"{name}：注入后 status 是 warn（实际 "
               f"{(f['after'] or {}).get('status')}）")
        expect(f["after"] and bool(f["after"]["evidence"]),
               f"{name}：注入后有发现（evidence 非空）")
        expect(f["flipped"] is True, f"{name}：flipped 为真")
        expect(not any(c["id"] == "uncovered-exports" for c in f["changed"]),
               f"{name}：uncovered-exports 没翻（那是 drop-test 的职责）")
        expect(res["verdict"] == "反向验证通过", f"{name}：结论是「反向验证通过」")
        expect(snapshot(repo) == before_snapshot,
               f"{name}：真实 fixture 仓库一个字节都没被改过")
    print(f"  （实际判定了 {ran} 个 fixture）")
    # 这条是**承重**的：上面三条 continue 路径（fixture 不在 / 环境缺 / 没有可注入目标）
    # 各自跳过所有 expect —— 不钉住它，缺 node、缺 pytest-cov 或缺 TS AST 后端的机器上
    # 本用例会「全部通过」而 drop-error-case 完全没被验证过。
    expect(ran >= 1, f"至少判定了一个 fixture（实际 {ran} 个）")


def test_flipped_rejects_untested_baseline() -> None:
    """R37 补：基线判不了（untested）时不得算翻红。

    否则「基线的覆盖率车道挂了、注入后那次成功」会被报成「反向验证通过」——
    `_flip_note` 已经这么说了，`_flipped` 必须同口径。
    """
    print("\n翻红口径：基线 untested 一律不算翻红")
    before_untested = {"id": selfcheck.ID_UNEXERCISED, "status": "untested",
                       "evidence": []}
    after = {"id": selfcheck.ID_UNEXERCISED, "status": "warn",
             "evidence": ["src/a.py:1-3 except"]}
    for kind in ("drop-error-case", "strip-observability"):
        expect(selfcheck._flipped(kind, before_untested, after) is False,
               f"{kind}：基线 untested ⇒ 不算翻红")
    before_ok = {"id": selfcheck.ID_UNEXERCISED, "status": "warn",
                 "evidence": []}
    expect(selfcheck._flipped("drop-error-case", before_ok, after) is True,
           "基线可判且无发现 ⇒ 翻红")
    expect(selfcheck._flipped("drop-error-case", before_ok,
                              {**after, "status": "untested"}) is False,
           "注入后仍判不了 ⇒ 不算翻红")
    # 老口径不受影响：pass → 红
    expect(selfcheck._flipped(
        "drop-test", {"status": "pass", "evidence": []},
        {"status": "fail", "evidence": []}) is True,
        "drop-test：pass → fail 仍算翻红")


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass

    test_with_deps_links_dependencies()
    test_strip_observability_flips_unobservable()
    test_drop_error_case_flips_unexercised()
    test_flipped_rejects_untested_baseline()

    # ---------------------------------------------------------- 黑盒
    print("黑盒：selfcheck 不 import readiness 的内部函数")
    src = SELFCHECK.read_text(encoding="utf-8")
    expect("import readiness" not in src and "from readiness" not in src,
           "selfcheck.py 没有 import readiness（判据全靠子进程拿）")
    expect(not hasattr(selfcheck, "readiness"),
           "selfcheck 模块里没有 readiness 符号")

    # ---------------------------------------------------------- 判据 id
    print("\n判据 id：取自 readiness.py --json 的真实字段")
    ids_repo = mkdtemp()
    make_ts_repo(ids_repo)
    r = subprocess.run(
        [sys.executable, str(READINESS), "src", "--repo", str(ids_repo),
         "--json"], capture_output=True, text=True, encoding="utf-8",
        check=False)
    data = json.loads(r.stdout)
    real_ids = [(c.get("id") or c.get("key")) for c in data["checks"]]
    expect("uncovered-exports" in real_ids,
           "判据 id「uncovered-exports」真实存在")
    expect("hygiene" in real_ids, "判据 id「hygiene」真实存在")
    expect(all(c.get("key") for c in data["checks"]),
           "每条判据都有 key 字段（selfcheck 兼容 key / id 两种命名）")

    # ---------------------------------------------------------- drop-test
    print("\nTS 仓：drop-test 让「导出的逻辑都有测试」翻红")
    ts_repo = mkdtemp()
    make_ts_repo(ts_repo)
    before_snapshot = snapshot(ts_repo)
    res = selfcheck.run_selfcheck("src", ts_repo, faults=("drop-test",))
    f0 = res["faults"][0]
    expect(f0["kind"] == "drop-test", "产出 drop-test 这一条故障记录")
    expect(f0["target"] is not None, "找到了可清空的测试文件")
    expect(f0["before"] and f0["before"]["status"] == "pass",
           "注入前 uncovered-exports 是 pass")
    expect(f0["after"] and f0["after"]["status"] in selfcheck.RED_STATUS,
           "注入后 uncovered-exports 不再是绿的")
    expect(f0["after"] and f0["after"]["id"] == "uncovered-exports",
           "翻红的是 uncovered-exports 这条判据")
    expect(f0["flipped"] is True, "flipped 为真")
    expect(res["verdict"] == "反向验证通过",
           f"结论是「反向验证通过」（实际：{res['verdict']}）")
    expect(res["exit_code"] == 0, "退出码 0")

    # ---------------------------------------------------------- inject-sleep
    print("\nTS 仓：inject-sleep 让「测试卫生」翻红")
    res2 = selfcheck.run_selfcheck("src", ts_repo, faults=("inject-sleep",))
    f1 = res2["faults"][0]
    expect(f1["before"] and f1["before"]["status"] == "pass",
           "注入前 hygiene 是 pass")
    expect(f1["after"] and f1["after"]["status"] in selfcheck.RED_STATUS,
           "注入后 hygiene 不再是绿的")
    expect(f1["after"] and f1["after"]["id"] == "hygiene",
           "翻红的是 hygiene 这条判据")
    expect(f1["flipped"] is True, "flipped 为真")
    expect(res2["verdict"] == "反向验证通过", "结论是「反向验证通过」")

    # ---------------------------------------------------------- 不改用户仓库
    print("\n绝不改用户仓库")
    after_snapshot = snapshot(ts_repo)
    expect(before_snapshot == after_snapshot,
           "跑完 self-check，用户仓库里每个文件的内容与 mtime 都没变")
    expect(not list(ts_repo.rglob("*.orig")) and
           not list(ts_repo.rglob("*selfcheck*")),
           "用户仓库里没落下任何注入产物")

    # ---------------------------------------------------------- 没有目标
    print("\n没有测试文件的仓：如实报「没法证明」")
    nt_repo = mkdtemp()
    make_no_test_repo(nt_repo)
    res3 = selfcheck.run_selfcheck("src", nt_repo, faults=("drop-test",
                                                            "inject-sleep"))
    expect(res3["verdict"] == "没有可注入的故障目标",
           f"结论是「没有可注入的故障目标」（实际：{res3['verdict']}）")
    expect(res3["exit_code"] != 0, "退出码非 0")
    expect(all(not f["flipped"] for f in res3["faults"]),
           "没有把「没翻红」包装成「验证通过」")
    expect(all(f["note"] for f in res3["faults"]),
           "每条故障都说了为什么没法注入")

    # ---------------------------------------------------------- 注入前就不绿
    print("\n注入前判据就不是绿的 ⇒ 报「反向验证未通过」")
    red_repo = mkdtemp()
    make_ts_repo(red_repo)
    # 加一个没人测的导出 ⇒ uncovered-exports 注入前就是 fail
    write(red_repo / "src" / "extra.ts",
          "export function neverTested(): number {\n  return 1;\n}\n")
    res4 = selfcheck.run_selfcheck("src", red_repo, faults=("drop-test",))
    f3 = res4["faults"][0]
    expect(f3["before"] and f3["before"]["status"] != "pass",
           "注入前 uncovered-exports 就不是 pass")
    expect(f3["flipped"] is False, "这种情况不算翻红")
    expect(res4["verdict"] == "反向验证未通过",
           f"结论是「反向验证未通过」（实际：{res4['verdict']}）")
    expect(res4["exit_code"] != 0, "退出码非 0")

    # ---------------------------------------------------------- 模块不存在
    print("\n模块路径不存在")
    res5 = selfcheck.run_selfcheck("src/nope", ts_repo)
    expect(res5["verdict"] == "没有可注入的故障目标", "报「没有可注入的故障目标」")
    expect(res5["exit_code"] != 0, "退出码非 0")

    # ---------------------------------------------------------- Python 仓
    print("\nPython 仓：两种故障都能翻红")
    py_repo = mkdtemp()
    make_python_repo(py_repo)
    py_before = snapshot(py_repo)
    res6 = selfcheck.run_selfcheck("src", py_repo)
    kinds = {f["kind"]: f for f in res6["faults"]}
    expect(kinds["drop-test"]["flipped"] is True,
           "Python 仓：drop-test 翻红")
    expect(kinds["inject-sleep"]["flipped"] is True,
           "Python 仓：inject-sleep 翻红")
    expect(kinds["inject-sleep"]["after"]["id"] == "hygiene",
           "Python 仓：翻红的是 hygiene")
    expect(snapshot(py_repo) == py_before,
           "Python 仓也没被改过")

    # ---------------------------------------------------------- 仓库级 test/ 布局
    print("\n仓库级 test/ 布局：模块里没有 colocated 测试")
    td_repo = mkdtemp()
    make_test_dir_repo(td_repo)
    td_before = snapshot(td_repo)
    res7 = selfcheck.run_selfcheck("src", td_repo)
    tk = {f["kind"]: f for f in res7["faults"]}
    expect(tk["drop-test"]["flipped"] is True,
           "test/ 布局：drop-test 翻红")
    expect(tk["drop-test"]["target"] == "test/calc.test.ts",
           "test/ 布局：目标选中了仓库级测试文件")
    expect(tk["inject-sleep"]["flipped"] is True,
           "test/ 布局：inject-sleep 翻红")
    expect(snapshot(td_repo) == td_before, "test/ 布局的仓库也没被改过")

    # ---------------------------------------------------------- 副本跑不动
    print("\n副本里跑不动测试 ⇒ 如实说，不因此改判结论")
    nr_repo = mkdtemp()
    make_ts_repo(nr_repo)
    write(nr_repo / "package.json", json.dumps(
        {"name": "sc-no-runner", "version": "0.0.0", "private": True,
         "type": "module",
         "scripts": {"test": "definitely-not-a-real-runner run"}}, indent=2))
    res8 = selfcheck.run_selfcheck("src", nr_repo, faults=("inject-sleep",))
    expect(res8["copy_runnable"] is False,
           "报告标明副本里跑不动测试")
    expect(any("跑不动" in n for n in res8["notes"]),
           "报告里明说副本里跑不动测试")
    expect(res8["faults"][0]["flipped"] is True,
           "静态判据仍然翻红（不依赖真跑测试）")

    # ---------------------------------------------------------- 副本策略
    print("\n副本策略：node_modules 不复制，配置文件复制")
    copy_repo = mkdtemp()
    make_ts_repo(copy_repo)
    write(copy_repo / "node_modules" / "left-pad" / "index.js",
          "module.exports = 1;\n")
    dst = mkdtemp() / "copy"
    selfcheck._copy_subset(copy_repo.resolve(), dst, "src")
    expect(not (dst / "node_modules").exists(), "node_modules 没有被复制")
    expect((dst / "package.json").is_file(), "仓库的 package.json 被复制了")
    expect((dst / "src" / "calc.test.ts").is_file(),
           "模块的测试文件被复制了")
    expect((dst / "src" / "calc.ts").is_file(), "模块的源码被复制了")

    # ---------------------------------------------------------- CLI
    print("\nCLI")
    out = subprocess.run(
        [sys.executable, str(SELFCHECK), "src", "--repo", str(ts_repo),
         "--fault", "all", "--json"],
        capture_output=True, text=True, encoding="utf-8",
        check=False)
    expect(out.returncode == 0, "CLI 退出码 0")
    try:
        j = json.loads(out.stdout)
    except json.JSONDecodeError:
        j = {}
    expect(isinstance(j, dict) and j.get("verdict") == "反向验证通过",
           "CLI --json 输出可解析且结论正确")
    expect(isinstance(j.get("faults"), list) and len(j["faults"]) == 4,
           "CLI --json 输出里有四条故障记录")
    f = (j.get("faults") or [{}])[0]
    for key in ("kind", "target", "flipped", "before", "after"):
        expect(key in f, f"--json 的 fault 条目里有 {key} 字段")
    for key in ("id", "title", "status"):
        expect(key in (f.get("before") or {}),
               f"--json 的 before 里有 {key} 字段")

    human = subprocess.run(
        [sys.executable, str(SELFCHECK), "src", "--repo", str(ts_repo)],
        capture_output=True, text=True, encoding="utf-8",
        check=False)
    expect("反向验证通过" in human.stdout, "CLI 人读输出打印结论")
    expect("pass →" in human.stdout, "CLI 人读输出打印翻红前后的对照")

    bad = subprocess.run(
        [sys.executable, str(SELFCHECK), "src", "--repo", str(nt_repo),
         "--json"], capture_output=True, text=True, encoding="utf-8",
        check=False)
    expect(bad.returncode != 0, "没有目标时 CLI 退出码非 0")
    try:
        jb = json.loads(bad.stdout)
    except json.JSONDecodeError:
        jb = {}
    expect(jb.get("verdict") == "没有可注入的故障目标",
           "没有目标时 CLI --json 的结论如实")

    print()
    for d in TMPDIRS:
        shutil.rmtree(d, ignore_errors=True)
    if FAILURES:
        print(f"{len(FAILURES)} 项失败:")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
