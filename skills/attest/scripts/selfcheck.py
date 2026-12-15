#!/usr/bin/env python3
"""反向验证（self-check）：证明这套判据抓得住东西。

    python3 scripts/selfcheck.py <模块路径> --repo <项目根> \
        [--fault drop-test|inject-sleep|strip-observability|drop-error-case|all]
        [--json]

做法：把目标仓库**复制**到临时目录（绝不改用户仓库），往副本里注入一个
**已知缺陷**，再跑一遍判据，看它从绿翻红。

    drop-test    清空一个引用了模块导出符号的测试文件
                 ⇒「导出的逻辑都有测试」应当从 pass 翻成 fail
    inject-sleep 在一个测试文件里插入固定等待（flaky 的来源）
                 ⇒「测试卫生」应当从 pass 翻成 warn
    strip-observability  剥掉一个错误处理块里的可观测性调用（日志 / 错误上报 / 指标）
                 ⇒「错误处理缺可观测性」应当从**无发现**翻成 warn（有发现）
    drop-error-case      移除测试用例，**保留测试文件与它的 import**
                 ⇒「错误路径从未被测试触达」应当从**无发现**翻成 warn（有发现）
                 （模块仍被 import 加载 ⇒ 行级覆盖率仍产出；导出仍被 import 引用
                   ⇒「导出的逻辑都有测试」**不**翻 —— 那是 drop-test 的职责）

`strip-observability` 与 `drop-error-case` 的翻红口径与另两种不同：那两条判据的
status 恒为 `warn` / `untested`（静态信号不单独支撑「通过」），永远不会出现 pass
⇒ 按**证据条目**判：无发现（evidence 为空）→ 有发现（evidence 非空）。

黑盒：判据结果全部来自 `readiness.py <模块> --repo <副本> --json` 的
`checks` 数组 —— 本文件**不 import** readiness 的内部函数（它正在被改，
import 会造成耦合与竞态）。

结论语义：
    至少一种故障翻红        ⇒「反向验证通过」（退出码 0）
    故障都没翻红            ⇒「反向验证未通过」（退出码 1）
    找不到可注入的故障目标  ⇒「没有可注入的故障目标」（退出码 1）——
                             这是"没法证明"，不是"证明没问题"。
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import error_blocks  # noqa: E402
import module_names  # noqa: E402
import proc_env  # noqa: E402
from dep_links import link_deps, safe_write_text  # noqa: E402
from module_names import module_tokens  # noqa: E402

# ---------------------------------------------------------------- 常量

#: 判据 id —— readiness.py --json 的 checks[].key（也兼容未来的 checks[].id）
ID_UNCOVERED_EXPORTS = "uncovered-exports"
ID_HYGIENE = "hygiene"
ID_UNOBSERVABLE = "error_handling_unobservable"
ID_UNEXERCISED = "error_paths_unexercised"

FAULT_KINDS = ("drop-test", "inject-sleep", "strip-observability",
               "drop-error-case")

#: 每种故障预期翻红的判据（`all` 逐个跑；翻红口径见 _flipped）
EXPECTED_CHECK = {
    "drop-test": ID_UNCOVERED_EXPORTS,
    "inject-sleep": ID_HYGIENE,
    "strip-observability": ID_UNOBSERVABLE,
    "drop-error-case": ID_UNEXERCISED,
}

#: 预期判据的 status 恒为 warn / untested（静态信号不单独支撑「通过」）⇒
#: 永远不会出现 pass，按「无发现 → 有发现」判翻红（见 _flipped）。
EVIDENCE_BASED_KINDS = frozenset({"strip-observability", "drop-error-case"})

#: 反向验证要软链进副本的依赖目录（多一个 Rust 的 target/）。
SELFCHECK_DEP_DIRS = ("node_modules", ".venv", "venv", "target")

#: 判据里"翻红"算失败的状态（skipped 也算——它不再是绿的）
RED_STATUS = ("fail", "warn", "skipped")

#: 复制副本时跳过的目录 —— node_modules 太大，判据用不到
SKIP_DIRS = (
    "node_modules", ".git", "dist", "build", "coverage", ".next", "out",
    "target", ".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", ".turbo", ".cache", ".idea", ".vscode",
)

#: 仓库根上要带过去的配置文件（判定要读 test 命令、覆盖率闸门、pytest 配置）
#: 注意**不含 .npmrc**：那文件常带 registry token，凭据不该被复制进临时副本。
ROOT_CONFIG_FILES = (
    "package.json", "package-lock.json", "pnpm-lock.yaml",
    "pnpm-workspace.yaml", "yarn.lock", "bun.lockb", "pyproject.toml",
    "setup.cfg", "setup.py", "tox.ini", "pytest.ini", "Makefile",
)
ROOT_CONFIG_GLOBS = ("tsconfig*.json", "vitest.config.*", "jest.config.*")

#: 仓库级测试目录（readiness 也会去这几个地方找测试）
REPO_TEST_DIRS = ("test", "tests", "spec")

# ---- 与 readiness.py 对齐的文件分类（只抄判定逻辑，不 import 它） ----

#: 模块目录里的单测（readiness 的 discover_module 用的同一套正则）
_MOD_TEST_RE = re.compile(r"\.(test|spec)\.(ts|tsx|js|jsx|mjs|cjs)$")
_MOD_PY_TEST_RE = re.compile(r"(^|/)(test_[^/]+|[^/]+_test)\.pyi?$")
#: 仓库级测试目录里的测试文件（readiness 的 _looks_like_test_file）
_REPO_TEST_RE = re.compile(r"\.(test|spec)\.(ts|tsx|js|jsx|mjs|cjs|py)$")
_REPO_PY_TEST_RE = re.compile(r"^(test_[^/]+|[^/]+_test)\.py$")

#: 测试支撑文件 —— 不是被测的核心逻辑（与 readiness 的 _SUPPORT_RE 对齐）
_SUPPORT_RE = re.compile(
    r"(itest-support|test-support|spec-support|fixtures?/|/helpers/|"
    r"\.e2e-support|setup/|/test-utils?/)", re.I)

#: TS/JS 的运行时导出（与 readiness 的 kinds=("function","class") 对齐：
#: 只认 function/class —— 常量本来就没必要被测试直接引用）
_JS_EXPORT_RE = re.compile(
    r"^\s*export\s+(?:default\s+)?(?:async\s+)?(function|class)\s+"
    r"([A-Za-z_$][\w$]*)", re.M)
#: Python 的模块级 def/class（与 readiness 的 _PY_EXPORT_RE 对齐）
_PY_EXPORT_RE = re.compile(
    r"^(?:async\s+)?(def|class)\s+([A-Za-z_][A-Za-z0-9_]*)"
    r"\s*(\([^)]*\))?", re.M)
_PY_GENERATED_RE = re.compile(r"_pb2(_grpc)?\.pyi?$")

#: JS 里插入固定等待的位置：第一个 test/it 用例的回调开头
_JS_CASE_RE = re.compile(
    r"(\b(?:test|it)\s*\(\s*(?:'[^']*'|\"[^\"]*\"|`[^`]*`)\s*,\s*)"
    r"(async\s+)?(\(\s*\)\s*=>\s*\{)")
#: JS 文件里已经有 sleep 绑定吗（有就别再声明一次）
_JS_HAS_SLEEP_RE = re.compile(
    r"(?:const|let|var|function)\s+sleep\b|import\s*\{[^}]*\bsleep\b")
#: Python 里插入固定等待的位置：第一个 test_ 函数（行尾有冒号才安全）
_PY_CASE_RE = re.compile(
    r"(?m)^([ \t]*)((?:async\s+)?def\s+test_\w+\s*\(\s*\)\s*"
    r"(?:->[^:\n]*)?:[ \t]*$)")
_PY_HAS_TIME_RE = re.compile(r"(?m)^(?:import\s+time\b|from\s+time\s+import)")

#: 固定等待的时长（毫秒 / 秒）。要够大才能被 readiness 的正则认出来
#: （`sleep\(\s*\d{3,}` 要三位数字以上）。
JS_WAIT_MS = 1000
PY_WAIT_S = 1.0


# ---------------------------------------------------------------- 小工具


def _read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _iter_files(root: Path):
    if not root.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if d not in SKIP_DIRS and not d.startswith(".")]
        for fn in sorted(filenames):
            yield Path(dirpath) / fn


def _is_repo_test_file(p: Path) -> bool:
    """readiness 的 _looks_like_test_file（仓库级测试目录里的判定）。"""
    name = p.name
    return bool(_REPO_TEST_RE.search(name) or _REPO_PY_TEST_RE.search(name))


def _module_test_files(module_dir: Path) -> list[Path]:
    """模块目录里的测试文件（含 itest —— readiness 也把 itest 算进引用集）。"""
    out: list[Path] = []
    for p in _iter_files(module_dir):
        rel = str(p)
        if ".itest." in rel:
            out.append(p)
        elif _MOD_TEST_RE.search(rel) or _MOD_PY_TEST_RE.search(rel):
            out.append(p)
    return sorted(out)


def _repo_test_files(root: Path) -> list[Path]:
    """仓库级 test/ tests/ spec/ 里的测试文件（readiness 的 repo_tests）。"""
    out: list[Path] = []
    seen: set[Path] = set()
    for d in REPO_TEST_DIRS:
        dp = root / d
        if not dp.is_dir():
            continue
        for p in sorted(dp.rglob("*")):
            if not p.is_file() or p in seen:
                continue
            if not _is_repo_test_file(p):
                continue
            seen.add(p)
            out.append(p)
    return out


def _export_symbols(module_dir: Path) -> list[str]:
    """模块的运行时导出符号名（TS/JS 的 function/class，Python 的 def/class）。"""
    names: list[str] = []
    for p in _iter_files(module_dir):
        if p.suffix == ".pyi":
            continue
        text = _read(p)
        if p.suffix in (".py", ".pyi"):
            if _PY_GENERATED_RE.search(p.name):
                continue
            for mm in _PY_EXPORT_RE.finditer(text):
                kind, name = mm.group(1), mm.group(2)
                if name.startswith("_"):
                    continue
                if kind == "class" and name.endswith(("Error", "Exception")):
                    continue
                if name not in names:
                    names.append(name)
        else:
            for mm in _JS_EXPORT_RE.finditer(text):
                name = mm.group(2)
                if name not in names:
                    names.append(name)
    return names


def _mentions(text: str, name: str) -> bool:
    """readiness 的引用判定：整词匹配。"""
    return bool(re.search(r"\b" + re.escape(name) + r"\b", text))


def _module_lang(mod_dir: Path) -> str:
    """模块语言（与 readiness 的 discover_module 对齐）：py / ts / other。"""
    py = js = 0
    for p in _iter_files(mod_dir):
        if p.suffix == ".pyi":
            continue
        rel = str(p)
        if ".itest." in rel:
            continue
        if _MOD_TEST_RE.search(rel) or _MOD_PY_TEST_RE.search(rel):
            continue
        if _SUPPORT_RE.search(rel):
            continue
        if p.suffix == ".py":
            py += 1
        else:
            js += 1
    return "py" if py > js else ("ts" if js else "other")


def _python_test_dirs(root: Path) -> list[str]:
    """pytest 的测试目录（与 readiness 的 python_test_cmd 对齐）。"""
    for name in ("pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini"):
        f = root / name
        if not f.exists():
            continue
        mm = re.search(r"testpaths\s*=\s*\[([^\]]*)\]", _read(f))
        if mm:
            return [x.strip().strip('"\'')
                    for x in mm.group(1).split(",")
                    if x.strip().strip('"\'')]
        break
    for cand in ("test", "tests"):
        if (root / cand).is_dir():
            return [cand]
    return []


def _reference_files(copy_root: Path, module_rel: str) -> list[Path]:
    """判据 `uncovered-exports` 实际扫描的测试文件集合。

    TS/JS 分支：模块目录里的测试 + 仓库级 test/ tests/ spec/ 下的全部测试。
    Python 分支：只扫 pyproject/pytest 声明的测试目录里的 test_*.py，
                 加上仓库级测试目录里的 .py。
    选错集合 ⇒ 挑出来的"唯一引用者"不是真的唯一 ⇒ 白注入一次。
    """
    mod_dir = copy_root / module_rel
    if _module_lang(mod_dir) == "py":
        out: list[Path] = []
        for d in _python_test_dirs(copy_root):
            dp = copy_root / d
            if not dp.is_dir():
                continue
            for p in sorted(dp.rglob("*.py")):
                if re.search(r"(^|/)(test_[^/]+|[^/]+_test)\.py$", str(p)):
                    out.append(p)
        out += [p for p in _repo_test_files(copy_root) if p.suffix == ".py"]
        return out
    return _module_test_files(mod_dir) + _repo_test_files(copy_root)


def _module_tokens(copy_root: Path, module_rel: str) -> list[str]:
    """模块名候选（实现见 `module_names`）。"""
    return module_tokens(module_rel, module_names.python_package_dir(copy_root / module_rel))


# ---------------------------------------------------------------- 副本


def _copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def _copy_subset(repo: Path, dst: Path, module_rel: str) -> None:
    """只把判定需要的部分复制到 dst。

    复制：模块目录子树 + 仓库级测试目录 + 根上的配置文件 +
    模块祖先链上的 package.json（readiness 靠它找工作区与 test 命令）。
    不复制：node_modules（体积大）、.git、构建产物。
    """
    ignore = shutil.ignore_patterns(*SKIP_DIRS, "*.pyc", "*.pyo")
    dst.mkdir(parents=True, exist_ok=True)

    for name in ROOT_CONFIG_FILES:
        p = repo / name
        if p.is_file():
            _copy_file(p, dst / name)
    for pat in ROOT_CONFIG_GLOBS:
        for p in sorted(repo.glob(pat)):
            if p.is_file():
                _copy_file(p, dst / p.name)

    mod_abs = (repo / module_rel).resolve()
    chain: list[Path] = []
    cur = mod_abs
    while True:
        chain.append(cur)
        if cur == repo or repo not in cur.parents:
            break
        cur = cur.parent
    for d in chain:
        pj = d / "package.json"
        if pj.is_file():
            _copy_file(pj, dst / pj.relative_to(repo))

    if mod_abs.is_dir():
        shutil.copytree(mod_abs, dst / module_rel, ignore=ignore,
                        dirs_exist_ok=True)
    elif mod_abs.is_file():
        _copy_file(mod_abs, dst / module_rel)

    for d in REPO_TEST_DIRS:
        p = repo / d
        if p.is_dir():
            shutil.copytree(p, dst / d, ignore=ignore, dirs_exist_ok=True)


# ---------------------------------------------------------------- 跑判据


def _child_env() -> dict[str, str]:
    """子进程环境：**白名单**透传，不是整个 os.environ。

    白名单本体在 `proc_env`（与 readiness / decision_points / mutation_check 同一
    份）—— 只有 PATH/HOME/LANG 之类与运行有关的变量和工具自己要用的才传下去，
    云厂商密钥、npm token 之类不进副本里的进程。POSTGRES_URL / DATABASE_URL
    额外清空 —— 自检不该去连用户的库。
    """
    return proc_env.child_env(
        {"PYTHONDONTWRITEBYTECODE": "1"},
        clear=("POSTGRES_URL", "DATABASE_URL"))


def _parse_checks(out: str) -> list[dict]:
    """从 readiness 的 stdout 里抠出 JSON。

    readiness 在 --json 之前可能先打印一行"将执行的仓库脚本：…"，
    所以不能假设 stdout 整体就是 JSON。
    """
    dec = json.JSONDecoder()
    for m in re.finditer(r"(?m)^\{", out):
        try:
            obj, _ = dec.raw_decode(out[m.start():])
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("checks"), list):
            return obj["checks"]
    return []


def _run_readiness(readiness_py: Path, copy_root: Path, module_rel: str,
                   timeout: int) -> tuple[list[dict], str]:
    """跑一遍判据（子进程，黑盒）。返回 (checks, 原始输出)。"""
    cmd = [sys.executable, str(readiness_py), module_rel,
           "--repo", str(copy_root), "--json"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", env=_child_env(),
                           timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return [], f"readiness 超时（{timeout}s）"
    out = (r.stdout or "") + (r.stderr or "")
    return _parse_checks(r.stdout or ""), out


def _check(checks: list[dict], cid: str) -> dict | None:
    """按 id 取判据。

    readiness 现在把 id 放在 checks[].key 上（未来可能改名成 .id），
    两个都认，免得集成方改了字段名这里就瞎。`evidence` 是
    `strip-observability` 的翻红口径（无发现 → 有发现），必须原样带出来。
    """
    for c in checks:
        if c.get("id") == cid or c.get("key") == cid:
            return {"id": cid,
                    "title": c.get("title", ""),
                    "status": c.get("status", ""),
                    "detail": c.get("detail", ""),
                    "evidence": list(c.get("evidence") or [])}
    return None


def _statuses(checks: list[dict]) -> dict[str, str]:
    return {(c.get("id") or c.get("key")): c.get("status", "")
            for c in checks}


# ---------------------------------------------------------------- 故障注入


def _pick_drop_target(copy_root: Path, module_rel: str,
                      symbols: list[str]) -> tuple[Path | None, str]:
    """挑一个"清空它就有导出变成零引用"的测试文件。

    判据（readiness 的 uncovered-exports）看的是**所有**被扫测试文件的文本拼接，
    所以只有当某个导出符号**只**出现在这一个文件里，清空它才会翻红。
    """
    files = _reference_files(copy_root, module_rel)
    if not files:
        return None, "副本里没有测试文件"
    if not symbols:
        return None, "模块没有导出符号"
    texts = {p: _read(p) for p in files}
    sole: dict[Path, int] = {}
    for sym in symbols:
        refs = [p for p, t in texts.items() if _mentions(t, sym)]
        if len(refs) == 1:
            sole[refs[0]] = sole.get(refs[0], 0) + 1
    if not sole:
        return None, ("没有任何导出符号只被某一个测试文件引用 —— "
                      "清空单个测试文件不会让「导出的逻辑都有测试」翻红")
    # 命中数最多的优先（同数按路径排序，保证确定性）
    best = min(sole.items(), key=lambda kv: (-kv[1], str(kv[0])))[0]
    return best, (f"{sole[best]} 个导出符号只被这个文件引用，"
                  f"清空它 ⇒ 「{ID_UNCOVERED_EXPORTS}」应当翻红")


def _stub_text(module_rel: str, target: Path) -> str:
    """把测试文件清空成占位注释。

    保留模块路径 —— readiness 靠"测试文件提到模块"来归属测试，
    占位里不提模块的话，测试文件会不再算这个模块的测试。
    """
    lines = [
        ("selfcheck 注入的已知缺陷：这个测试文件被清空 —— "
         "导出的逻辑从此没有任何测试引用"),
        f"module: {module_rel}",
    ]
    if target.suffix in (".py", ".pyi"):
        return "".join(f"# {ln}\n" for ln in lines)
    return "".join(f"// {ln}\n" for ln in lines)


def _has_insert_point(text: str, path: Path) -> bool:
    """这个文件里有没有能干净插固定等待的位置。"""
    if path.suffix in (".py", ".pyi"):
        return bool(_PY_CASE_RE.search(text))
    return bool(_JS_CASE_RE.search(text))


def _inject_sleep(text: str, path: Path) -> tuple[str | None, str]:
    """往一个测试文件里插入固定等待。返回 (新内容, 说明)。"""
    suffix = path.suffix
    if suffix in (".py", ".pyi"):
        m = _PY_CASE_RE.search(text)
        if m:
            indent = m.group(1)
            new = (text[:m.end()] + f"\n{indent}    time.sleep({PY_WAIT_S})"
                   + text[m.end():])
            if not _PY_HAS_TIME_RE.search(new):
                new = "import time\n" + new
            return new, (f"在 {m.group(2).split('(')[0].strip()} 里插入 "
                         f"time.sleep({PY_WAIT_S})")
        # 没有可插入的位置 ⇒ 追加一个专门的用例
        new = text.rstrip("\n") + (
            "\n\n\ndef test_selfcheck_injected_fixed_wait():\n"
            f"    time.sleep({PY_WAIT_S})\n")
        if not _PY_HAS_TIME_RE.search(new):
            new = "import time\n" + new
        return new, "追加一个带固定等待的用例"

    # JS / TS
    helper = ""
    if not _JS_HAS_SLEEP_RE.search(text):
        helper = ("const sleep = (ms) => new Promise((resolve) => "
                  "setTimeout(resolve, ms));\n")
    m = _JS_CASE_RE.search(text)
    if m:
        head, is_async, arrow = m.group(1), m.group(2), m.group(3)
        new_arrow = arrow if is_async else "async " + arrow
        ins = f"\n  await sleep({JS_WAIT_MS});"
        new = (text[:m.start()] + head + new_arrow + ins + text[m.end():])
        return helper + new, "在第一个用例的回调里插入 await sleep(...)"
    name = "it" if re.search(r"\bit\s*\(", text) else "test"
    new = text.rstrip("\n") + (
        f"\n\n// selfcheck 注入的已知缺陷：固定等待\n{helper}"
        f'{name}("selfcheck: fixed wait", async () => {{\n'
        f"  await sleep({JS_WAIT_MS});\n}});\n")
    return new, "追加一个带固定等待的用例"


# ---------------------------------------------------------------- 剥可观测性


#: 一整行就是一次可观测性调用（logger.warn(...) / logger.error(...) / …）。
#: 只认**单行**语句 —— 多行调用只注释首行会留下语法错误。
_OBS_CALL_RE = re.compile(
    r"^[ \t]*(?:[\w.$]+\.)*"
    r"(?:log|logger|warn|warning|error|report|emit|track|metric|span)[\w$]*"
    r"[ \t]*\(.*\)[ \t]*;?[ \t]*$", re.I)

#: 与 readiness 的 module_source_files 同一套扩展名（测试文件不算源码）
_SOURCE_EXTS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".py")


def _module_source_files(mod_dir: Path, copy_root: Path) -> list[str]:
    """模块里的生产源码（相对副本根）—— 与 readiness 的 module_source_files 对齐。"""
    out: list[str] = []
    for p in _iter_files(mod_dir):
        if p.suffix not in _SOURCE_EXTS:
            continue
        if re.search(r"\.(test|spec)\.|\.itest\.", p.name):
            continue
        out.append(str(p.relative_to(copy_root)))
    return sorted(out)


def _observability_line(text: str, start: int, end: int) -> int | None:
    """块里第一行「单行且括号配平」的可观测性调用（1 起的行号）。"""
    lines = text.splitlines()
    for i in range(max(0, start - 1), min(len(lines), end)):
        ln = lines[i]
        if not _OBS_CALL_RE.match(ln):
            continue
        if ln.count("(") != ln.count(")"):
            continue
        return i + 1
    return None


def _strip_observability(text: str, lineno: int, suffix: str) -> str | None:
    """把那一行注释掉；Python 侧解析不过就返回 None（宁可注入失败也不留坏文件）。"""
    # shortcut: JS/TS 侧没有语法校验，只靠「单行 + 括号配平」这一道；
    #           要支持多行调用或更复杂的语句时，得换成真正的解析器校验。
    lines = text.splitlines(keepends=True)
    if not 0 < lineno <= len(lines):
        return None
    line = lines[lineno - 1]
    body = line.strip()
    indent = line[:len(line) - len(line.lstrip())]
    mark = "#" if suffix in (".py", ".pyi") else "//"
    lines[lineno - 1] = (f"{indent}{mark} selfcheck 注入的已知缺陷：剥掉这条可观测性调用"
                         f" —— {body}\n")
    new = "".join(lines)
    if suffix in (".py", ".pyi"):
        try:
            ast.parse(new)
        except SyntaxError:
            return None
    return new


def _pick_strip_target(copy_root: Path, module_rel: str
                       ) -> tuple[Path | None, int, str]:
    """挑一个「剥掉它的可观测性调用，判据就会多一条发现」的错误处理块。"""
    files = _module_source_files(copy_root / module_rel, copy_root)
    if not files:
        return None, 0, "副本里没有可分析的模块源码"
    an = error_blocks.extract_error_blocks(copy_root, files)
    if an.level != "L3":
        return None, 0, (f"错误处理块抽取等级 {an.level}（{an.note}）—— 块范围不可信，"
                         f"不注入（缺能力绝不假装注入过）")
    if not an.blocks:
        return None, 0, "模块源码里没有识别出错误处理块"
    for b in sorted(an.blocks, key=lambda b: (b.file, b.start_line)):
        if not b.observable:
            continue
        path = copy_root / b.file
        lineno = _observability_line(_read(path), b.start_line, b.end_line)
        if lineno is None:
            continue
        return path, lineno, (
            f"{b.file}:{b.start_line}-{b.end_line} {b.kind} 里的可观测性调用"
            f"（第 {lineno} 行）⇒「{ID_UNOBSERVABLE}」应当从无发现翻成有发现")
    return None, 0, ("错误处理块里没有单行、括号配平的可观测性调用 —— "
                     "剥掉它会留下语法错误，不注入")


# ---------------------------------------------------------------- 移除用例


#: 用例调用只在**行首**认（跳过注释与字符串里的 `test(` / `it(`）。
#: shortcut: 行内的 `test(...)`（如 `await t.test(...)`、写在字符串里的示例）不认，
#:           要支持时得换成真正的解析器；认不出就少移一个用例，判据照样会翻红。
_JS_CASE_CALL_RE = re.compile(r"(?m)^[ \t]*(?:test|it)(?:\.\w+)*[ \t]*\(")

#: 移除用例后补一个**不触达被测模块**的占位用例 —— 没有它 pytest 一个用例都收集不到
#: （退出码 5）⇒ 不产出覆盖率报告 ⇒ 判据退化成「判不了」，注入就白做了。
_JS_PLACEHOLDER = ('test("selfcheck: 用例已移除（不触达被测模块）", () => {});\n')
_PY_PLACEHOLDER = "def test_selfcheck_cases_removed():\n    pass\n"


def _skip_js_string(text: str, i: int) -> int:
    """从开引号处跳到闭引号之后（不处理模板字符串里的嵌套反引号）。

    shortcut: 不跳注释 —— `// don't` 这类注释里的撇号会被当成字符串起点，
              扫描器会一路找闭合引号；失败方向安全（护栏会报「没有目标」，
              不会假翻红），要修得换成真正的解析器。
    """
    quote = text[i]
    j = i + 1
    while j < len(text):
        if text[j] == "\\":
            j += 2
            continue
        if text[j] == quote:
            return j + 1
        j += 1
    return j


def _js_case_spans(text: str) -> list[tuple[int, int]]:
    """每个 `test(...)` / `it(...)` 语句的 `[起, 止)` 字符区间。"""
    spans: list[tuple[int, int]] = []
    for m in _JS_CASE_CALL_RE.finditer(text):
        j = m.end() - 1                     # 指向 '('
        depth = 0
        while j < len(text):
            ch = text[j]
            if ch in "\"'`":
                j = _skip_js_string(text, j)
                continue
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
                if depth == 0:
                    j += 1
                    break
            j += 1
        while j < len(text) and text[j] in " \t":
            j += 1
        if j < len(text) and text[j] == ";":
            j += 1
        spans.append((m.start(), j))
    return spans


def _py_case_spans(text: str) -> list[tuple[int, int]] | None:
    """每个 `def test*` 的 `[起行, 止行]`（含装饰器）；解析失败返回 None。"""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    spans: list[tuple[int, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not node.name.startswith("test"):
            continue
        start = min([node.lineno] + [d.lineno for d in node.decorator_list])
        spans.append((start, node.end_lineno or node.lineno))
    return spans


def _drop_error_cases(text: str, path: Path) -> tuple[str | None, int]:
    """移除全部用例、保留 import 与其它顶层代码，再补一个占位用例。

    返回 `(新内容, 移除了几个用例)`；移不动或改坏了返回 `(None, 0)`。
    """
    if path.suffix in (".py", ".pyi"):
        spans = _py_case_spans(text)
        if not spans:
            return None, 0
        lines = text.splitlines(keepends=True)
        drop: set[int] = set()
        for a, b in spans:
            drop.update(range(a, b + 1))
        kept = [ln for i, ln in enumerate(lines, 1) if i not in drop]
        new = "".join(kept).rstrip("\n") + "\n\n\n" + _PY_PLACEHOLDER
        try:
            ast.parse(new)
        except SyntaxError:
            return None, 0
        return new, len(spans)

    spans_js = _js_case_spans(text)
    if not spans_js:
        return None, 0
    out, pos = [], 0
    for a, b in spans_js:
        out.append(text[pos:a])
        pos = b
    out.append(text[pos:])
    return "".join(out).rstrip("\n") + "\n\n" + _JS_PLACEHOLDER, len(spans_js)


def _pick_error_case_target(copy_root: Path, module_rel: str,
                            symbols: list[str]) -> tuple[Path | None, str]:
    """挑一个「移除用例后错误块不再被触达、但导出仍被 import 引用」的测试文件。"""
    files = _module_source_files(copy_root / module_rel, copy_root)
    if not files:
        return None, "副本里没有可分析的模块源码"
    an = error_blocks.extract_error_blocks(copy_root, files)
    if an.level != "L3":
        return None, (f"错误处理块抽取等级 {an.level}（{an.note}）—— 块范围不可信，"
                      f"不注入（缺能力绝不假装注入过）")
    if not an.blocks:
        return None, "模块源码里没有识别出错误处理块 —— 没有可演示的对象"

    mod_dir = copy_root / module_rel
    cands = _module_test_files(mod_dir)
    if not cands:
        tokens = _module_tokens(copy_root, module_rel)
        cands = [p for p in _repo_test_files(copy_root)
                 if module_names.mentions_module(p, tokens)]
    if not cands:
        return None, ("副本里没有这个模块的测试文件"
                      "（模块目录里没有，仓库级测试目录里也没有提到这个模块的）")

    why = "测试文件里没有可移除的用例"
    for p in cands:
        new_text, n = _drop_error_cases(_read(p), p)
        if new_text is None:
            continue
        lost = [s for s in symbols if not _mentions(new_text, s)]
        if lost:
            # 导出只在用例体里被引用 ⇒ 移除用例会让「导出的逻辑都有测试」翻红，
            # 那是 drop-test 的职责；这种文件不能拿来演示本条判据。
            why = (f"{p.name} 的导出符号只在用例体里被引用（{', '.join(lost)}）—— "
                   f"移除用例会连带把「导出的逻辑都有测试」弄红，不注入")
            continue
        return p, (f"{p.name} 里移除 {n} 个用例（保留 import 与文件）⇒ 模块仍被加载、"
                   f"覆盖率仍产出，错误块不再被触达 ⇒「{ID_UNEXERCISED}」"
                   f"应当从无发现翻成有发现；导出仍被 import 引用 ⇒"
                   f"「{ID_UNCOVERED_EXPORTS}」不该翻")
    return None, why


# ---------------------------------------------------------------- 主流程


def _flipped(kind: str, before: dict | None, after: dict | None) -> bool:
    """这次注入算不算翻红。

    `EVIDENCE_BASED_KINDS` 走**证据条目**口径：那两条判据的 status 恒为 warn /
    untested（静态信号不单独支撑「通过」），永远不会出现 pass ⇒ 判
    「基线可判且无发现 → 有发现且状态在红档」。**基线是 `untested` 一律不算**：
    基线判不了就无法演示翻红（否则「基线的覆盖率车道挂了、注入后那次成功」
    会被报成「反向验证通过」）—— 与 `_flip_note` 的口径一致。
    """
    if not before or not after:
        return False
    if kind in EVIDENCE_BASED_KINDS:
        return (before.get("status") in ("pass", "warn")
                and not before.get("evidence")
                and bool(after.get("evidence"))
                and after.get("status") in RED_STATUS)
    return before.get("status") == "pass" and after.get("status") in RED_STATUS


def _flip_note(kind: str, before: dict | None, after: dict | None) -> str:
    """没翻红时把原因说清楚（不猜、不包装成通过）。"""
    cid = EXPECTED_CHECK[kind]
    if before is None:
        return f"；副本里没有判据 {cid}（readiness 的判据集合变了？）"
    if kind in EVIDENCE_BASED_KINDS:
        if before.get("evidence"):
            return f"；注入前 {cid} 就已有发现，无法演示从无发现翻成有发现"
        if before.get("status") not in ("pass", "warn"):
            return (f"；注入前 {cid} 是 {before.get('status')}"
                    f"（不是可判状态），无法演示翻红")
        return f"；注入后 {cid} 仍是无发现（没翻红）"
    if before.get("status") != "pass":
        return (f"；注入前 {cid} 就是 {before.get('status')}"
                f"（不是绿的），无法演示从绿翻红")
    return f"；注入后 {cid} 仍是 {(after or {}).get('status')}（没翻红）"


def _fault_result(kind: str, target: str | None, flipped: bool,
                  before: dict | None, after: dict | None,
                  changed: list[dict], note: str,
                  copy_runnable: bool | None = None) -> dict:
    return {
        "kind": kind,
        "target": target,
        "flipped": flipped,
        "expected_check": EXPECTED_CHECK.get(kind, ""),
        "before": before,
        "after": after,
        "changed": changed,
        "note": note,
        # 副本里能不能真跑起来测试（False ⇒ 判据退化成静态分析）
        "copy_runnable": copy_runnable,
    }


def _run_one_fault(kind: str, readiness_py: Path, repo: Path,
                   module_rel: str, timeout: int,
                   with_deps: bool = False) -> dict:
    """在**独立副本**上注入一种故障，比对前后判据。"""
    copy_runnable: bool | None = None
    run_note = ""

    def res(*args, **kw):
        kw.setdefault("copy_runnable", copy_runnable)
        if run_note:
            if len(args) >= 7 and isinstance(args[6], str):
                args = list(args)
                args[6] = f"{args[6]}；{run_note}" if args[6] else run_note
                args = tuple(args)
            else:
                kw["note"] = run_note
        return _fault_result(*args, **kw)

    with tempfile.TemporaryDirectory(prefix="req-plan-selfcheck.") as tmp:
        copy_root = Path(tmp) / "repo"
        _copy_subset(repo, copy_root, module_rel)
        if with_deps:
            # 软链依赖目录 ⇒ 副本里能真跑测试 ⇒ 反向验证能覆盖**实测类**判据
            # （默认不带：软链让副本里的测试连到真实依赖，代价与风险都更高）
            link_deps(repo, copy_root,
                      names=SELFCHECK_DEP_DIRS)

        base_checks, base_out = _run_readiness(readiness_py, copy_root,
                                               module_rel, timeout)
        if not base_checks:
            return res(kind, None, False, None, None, [],
                       "副本里跑不动判据：readiness 没输出可解析的 JSON"
                       + (f"（{base_out.strip()[:200]}）"
                          if base_out.strip() else ""))

        mod_dir = copy_root / module_rel
        symbols = _export_symbols(mod_dir)
        target: Path | None = None
        note = ""
        # 副本里能不能真跑起来测试（node_modules 没复制 ⇒ 多数仓库跑不动）
        tg = _check(base_checks, "tests-green")
        copy_runnable = bool(tg and tg.get("status") == "pass")
        if not copy_runnable:
            run_note = (f"副本里跑不动测试（tests-green = "
                        f"{(tg or {}).get('status', '?')}："
                        f"{(tg or {}).get('detail', '')}）—— "
                        f"本次翻红的是静态判据，不依赖真跑测试")

        if kind == "drop-test":
            target, note = _pick_drop_target(copy_root, module_rel, symbols)
            if target is None:
                return res(kind, None, False, None, None, [], note)
            rel = str(target.relative_to(copy_root))
            # 清空（而不是删掉）这个测试文件：文件还在，导出的逻辑却再也没有
            # 任何测试引用 ⇒ 「导出的逻辑都有测试」应当**判 fail**。
            # 删掉文件会让判据变成 skipped（"没找到测试文件，判不了"）——
            # 那是"判不了"，不是"判出红"，演示力弱得多。
            stub = _stub_text(module_rel, target)
            try:
                if not safe_write_text(target, stub):
                    return res(kind, rel, False, None, None, [],
                               "副本里是软链 ⇒ 不注入（写它会改到仓库外的原件）")
            except OSError as e:
                return res(kind, rel, False, None, None, [],
                           f"写不进去目标文件：{e}")
        elif kind == "inject-sleep":
            # hygiene 只扫 m.tests + m.itests —— 模块目录里的测试一定在内，
            # 仓库级测试只有"提到这个模块"的才算（与 readiness 归属同规则）。
            cands = _module_test_files(mod_dir)
            if not cands:
                tokens = _module_tokens(copy_root, module_rel)
                cands = [p for p in _repo_test_files(copy_root)
                         if module_names.mentions_module(p, tokens)]
            if not cands:
                return res(kind, None, False, None, None, [],
                           "副本里没有这个模块的测试文件"
                           "（模块目录里没有，仓库级测试目录里也没有"
                           "提到这个模块的）")
            # 优先选"能干净插进去"的：有用例开头 / 有 def test_ 的文件
            target = next((p for p in cands
                           if _has_insert_point(_read(p), p)), cands[0])
            rel = str(target.relative_to(copy_root))
            text = _read(target)
            new_text, note = _inject_sleep(text, target)
            if new_text is None:
                return res(kind, rel, False, None, None, [], note)
            if not safe_write_text(target, new_text):
                return res(kind, rel, False, None, None, [],
                           "副本里是软链 ⇒ 不注入（写它会改到仓库外的原件）")
        elif kind == "strip-observability":
            target, lineno, note = _pick_strip_target(copy_root, module_rel)
            if target is None:
                return res(kind, None, False, None, None, [], note)
            rel = str(target.relative_to(copy_root))
            new_text = _strip_observability(_read(target), lineno, target.suffix)
            if new_text is None:
                return res(kind, rel, False, None, None, [],
                           "剥掉可观测性调用后文件解析不过（Python ast 校验）—— 不注入")
            try:
                if not safe_write_text(target, new_text):
                    return res(kind, rel, False, None, None, [],
                               "副本里是软链 ⇒ 不注入（写它会改到仓库外的原件）")
            except OSError as e:
                return res(kind, rel, False, None, None, [],
                           f"写不进去目标文件：{e}")
        elif kind == "drop-error-case":
            target, note = _pick_error_case_target(copy_root, module_rel, symbols)
            if target is None:
                return res(kind, None, False, None, None, [], note)
            rel = str(target.relative_to(copy_root))
            new_text, _n = _drop_error_cases(_read(target), target)
            if new_text is None:
                return res(kind, rel, False, None, None, [],
                           "移除用例后文件解析不过（Python ast 校验）—— 不注入")
            try:
                if not safe_write_text(target, new_text):
                    return res(kind, rel, False, None, None, [],
                               "副本里是软链 ⇒ 不注入（写它会改到仓库外的原件）")
            except OSError as e:
                return res(kind, rel, False, None, None, [],
                           f"写不进去目标文件：{e}")
        else:
            return res(kind, None, False, None, None, [],
                       f"未知的故障类型：{kind}")

        after_checks, _after_out = _run_readiness(readiness_py, copy_root,
                                                   module_rel, timeout)
        if not after_checks:
            return res(kind, rel, False, None, None, [],
                       "注入后副本里跑不动判据：readiness 没输出"
                       "可解析的 JSON")

        cid = EXPECTED_CHECK.get(kind, "")
        before = _check(base_checks, cid)
        after = _check(after_checks, cid)
        flipped = _flipped(kind, before, after)

        b_map = _statuses(base_checks)
        a_map = _statuses(after_checks)
        changed = [{"id": k, "before": b_map.get(k, ""),
                    "after": a_map.get(k, "")}
                   for k in sorted(set(b_map) | set(a_map))
                   if b_map.get(k, "") != a_map.get(k, "")]

        if not flipped:
            note += _flip_note(kind, before, after)

        return res(kind, rel, flipped, before, after, changed, note)


def _no_target(module: str, repo: str, reason: str) -> dict:
    """连跑都不用跑就知道没法注入（仓库/模块/readiness 都不对）。"""
    return {"module": module, "repo": repo, "faults": [],
            "verdict": "没有可注入的故障目标", "exit_code": 1,
            "reason": reason, "notes": [reason]}


def run_selfcheck(module: str, repo: str | os.PathLike,
                  faults: tuple[str, ...] | list[str] = FAULT_KINDS,
                  skill_root: str | os.PathLike | None = None,
                  timeout: int = 600,
                  with_deps: bool = False) -> dict:
    """反向验证：注入已知缺陷，看判据会不会翻红。

    返回一个 dict（同时也是 --json 的输出结构）：

        {
          "module": "src",
          "repo": "/abs/repo",
          "faults": [
            {"kind": "drop-test", "target": "src/calc.test.ts",
             "flipped": true,
             "expected_check": "uncovered-exports",
             "before": {"id": ..., "title": ..., "status": "pass",
                        "detail": ...},
             "after":  {"id": ..., "title": ..., "status": "fail",
                        "detail": ...},
             "changed": [{"id": ..., "before": ..., "after": ...}],
             "note": "..."}
          ],
          "verdict": "反向验证通过",
          "exit_code": 0,
          "reason": "",
          "notes": [...]
        }

    绝不修改 repo 里的任何文件 —— 所有注入都发生在临时副本里。

    `verdict` 只有三个取值（稳定枚举，集成方可以直接判）：
        "反向验证通过" / "反向验证未通过" / "没有可注入的故障目标"
    """
    repo_path = Path(repo).resolve()
    if not repo_path.is_dir():
        return _no_target(module, str(repo_path), f"仓库不存在：{repo_path}")

    root = Path(skill_root).resolve() if skill_root \
        else Path(__file__).resolve().parent.parent
    readiness_py = root / "scripts" / "readiness.py"
    if not readiness_py.is_file():
        return _no_target(module, str(repo_path),
                          f"找不到 readiness.py：{readiness_py}")

    # 模块路径：相对仓库根（readiness 的用法）
    mod_abs = (repo_path / module).resolve()
    if not mod_abs.exists():
        return _no_target(module, str(repo_path),
                          f"模块路径不存在：{mod_abs}")
    try:
        module_rel = str(mod_abs.relative_to(repo_path))
    except ValueError:
        return _no_target(module, str(repo_path),
                          f"模块不在仓库内：{mod_abs}")
    if module_rel == ".":
        module_rel = "."

    results: list[dict] = []
    for kind in faults:
        results.append(_run_one_fault(kind, readiness_py, repo_path,
                                       module_rel, timeout, with_deps))

    flipped = [r for r in results if r["flipped"]]
    attempted = [r for r in results if r["target"]]
    runnable = [r["copy_runnable"] for r in results
                if r["copy_runnable"] is not None]
    copy_runnable = all(runnable) if runnable else None
    notes: list[str] = []
    reason = ""
    if not copy_runnable:
        notes.append("副本里跑不动测试（node_modules 没复制 / runner 没装）—— "
                     "本次翻红的是静态判据（导出引用 / 测试卫生），"
                     "不依赖真跑测试")
    if flipped:
        verdict = "反向验证通过"
        code = 0
        reason = "、".join(f"{r['kind']} 让 {r['expected_check']} 翻红"
                           for r in flipped)
    elif not attempted:
        verdict = "没有可注入的故障目标"
        code = 1
        reason = "、".join(r["note"] for r in results if r["note"])
        notes.append("所有故障都找不到可注入的目标 —— "
                     "这是「没法证明」，不是「证明没问题」")
    else:
        verdict = "反向验证未通过"
        code = 1
        reason = "、".join(r["note"] for r in results if r["note"])
        notes.append("故障注入了，但判据没有翻红 —— "
                     "这套判据抓不住注入的缺陷")

    return {"module": module_rel,
            "repo": str(repo_path),
            "faults": results,
            "verdict": verdict,
            "exit_code": code,
            "reason": reason,
            "copy_runnable": copy_runnable,
            "notes": notes}


# ---------------------------------------------------------------- CLI


def _print_human(res: dict) -> None:
    print(f"反向验证 —— {res['module']}（仓库 {res['repo']}）")
    print("判据结果来自 readiness.py --json（黑盒，不 import 内部函数）")
    for f in res["faults"]:
        print(f"\n[{f['kind']}] 目标：{f['target'] or '（没有）'}")
        if f["before"] and f["after"]:
            print(f"  {f['expected_check']}："
                  f"{f['before']['status']} → {f['after']['status']}"
                  f"  {'✔ 翻红' if f['flipped'] else '✘ 没翻红'}")
            if f["kind"] in EVIDENCE_BASED_KINDS:
                print(f"    发现条数：{len(f['before'].get('evidence') or [])} → "
                      f"{len(f['after'].get('evidence') or [])}"
                      f"（这条判据的 status 恒为 warn / untested，"
                      f"按「无发现 → 有发现」判翻红）")
            print(f"    前：{f['before']['detail']}")
            print(f"    后：{f['after']['detail']}")
        if f["changed"]:
            print("  其他翻动的判据：")
            for c in f["changed"]:
                print(f"    {c['id']}：{c['before']} → {c['after']}")
        if f["note"]:
            print(f"  说明：{f['note']}")
    if res.get("copy_runnable") is False:
        print("\n注意：副本里跑不动测试（node_modules 没复制 / runner 没装）—— "
              "翻红的是静态判据，不依赖真跑测试")
    for n in res.get("notes", []):
        print(f"\n{n}")
    if res.get("reason"):
        print(f"依据：{res['reason']}")
    print(f"\n结论：{res['verdict']}")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        description="反向验证：注入已知缺陷，看判据会不会翻红")
    ap.add_argument("module", help="模块路径（相对仓库根）")
    ap.add_argument("--repo", default=".", help="仓库根")
    ap.add_argument("--fault", default="all",
                    choices=("drop-test", "inject-sleep",
                             "strip-observability", "drop-error-case", "all"),
                    help="注入哪种故障（默认 all）")
    ap.add_argument("--skill-root", default=None,
                    help="skill 根目录（默认取本文件的上级）")
    ap.add_argument("--timeout", type=int, default=600,
                    help="每次跑判据的超时秒数（默认 600）")
    ap.add_argument("--with-deps", action="store_true",
                    help="把 node_modules / .venv 软链进副本 —— 副本里就能真跑测试，"
                         "反向验证因此能覆盖**实测类**判据（默认不带）")
    ap.add_argument("--json", action="store_true", help="机器可读输出")
    args = ap.parse_args(argv)

    kinds = FAULT_KINDS if args.fault == "all" else (args.fault,)
    res = run_selfcheck(args.module, args.repo, faults=kinds,
                        skill_root=args.skill_root, timeout=args.timeout,
                        with_deps=args.with_deps)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        _print_human(res)
    return res["exit_code"]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
