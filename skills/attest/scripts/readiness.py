#!/usr/bin/env python3
"""需求交付就绪度分析：一条命令，实测。

    req-plan readiness <模块路径> --repo <根> [--plan <计划文件>] [--json]

回答的是"这个模块能不能直接交付给客户"。

每条判据要么有**实测证据**（跑测试出的覆盖率、查 PG 出的表结构），
要么明确标「未实测（缺什么条件）」—— 不猜、不用静态推断冒充实测。
"""
from __future__ import annotations

import argparse
import json
import os
import ast
import re
import shutil
import shlex
import subprocess
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent))
from req_plan import (  # noqa: E402
    NOT_JUDGED_ITEMS,
    PLAN_FORMAT_V2,
    FaultRow,
    Plan,
    _RESIDUAL_COLUMN_RE,
    _fault_section_lines,
    _module_inside,
    _vague_waiver,
    _waiver_for,
    case_matches,
    derive_plan_analysis,
    detect_plan_format,
    fault_section_errors,
    module_source_files,
    parse_detail_rows,
    parse_fault_rows,
    parse_pins,
    parse_plan,
    pin_violation,
    test_case_names,
)
from decision_points import HIGH_RISK_KINDS, dp_key, normalize_dp_id  # noqa: E402
from code_strip import strip_js_code, strip_py_code  # noqa: E402
import discriminate  # noqa: E402
from error_blocks import extract_error_blocks  # noqa: E402
import fault_inject  # noqa: E402
import module_names  # noqa: E402
from module_names import module_tokens  # noqa: E402
import compare  # noqa: E402
import mutation_check  # noqa: E402
import proc_env  # noqa: E402
import redact  # noqa: E402

CODE_EXT = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs",
            ".py", ".pyi"}
SKIP_DIRS = {"node_modules", ".git", "dist", "build", "coverage", ".next",
             "out", "target", ".venv", "venv",
             # 变异测试的产物副本目录（mutmut / cargo-mutants / go-mutesting）：
             # 里面是**源码的完整拷贝**，扫进去会让「重复造轮子」判据说
             # 每个符号在别处都有同名实现（Thinkback 实测：37 个假报告）。
             # 这些目录通常未纳入版本控制，也不是产品的源码。
             "mutants", "variants", "mutant", ".mutants"}

# 仓库级测试目录（独立于模块目录的常见布局）
REPO_TEST_DIRS = ("test", "tests", "spec")

# 子进程环境白名单 —— 目标仓库的脚本只拿到这些变量，其余不透传。
# 之前是 `{**os.environ}`：父进程里的一切（含各家的密钥）都进了子进程。
# 白名单本体在 `proc_env`（一处定义，四个模块共用）—— 各写一份时口径漂过：
# `mutation_check` / `decision_points` 还在放行 NPM_/PIP_/UV_ 前缀。

# 脚本白名单 —— 只认这些名字（前缀式：脚本名用冒号分段，前若干段命中即算）。
# 之前是子串匹配（"coverage" in name）⇒ `reconcile:reset` 这种也会被选中执行。
SCRIPT_NAMES = {
    "gate": {
        "exact": {"coverage", "test:coverage", "cov", "check:coverage",
                  "coverage:check", "test:cov"},
        "prefix": (("test", "coverage"), ("test", "cov"), ("check", "coverage")),
    },
    "itest": {
        "exact": {"itest", "test:itest", "integration", "test:integration"},
        "prefix": (("test", "integration"), ("test", "itest")),
    },
    "reconcile": {
        "exact": {"reconcile", "data:reconcile", "test:reconcile"},
        "prefix": (("data", "reconcile"), ("test", "reconcile")),
    },
    "baseline": {
        "exact": {"baseline:check", "eval:baseline:check", "test:baseline"},
        "prefix": (("eval", "baseline", "check"), ("test", "baseline")),
    },
}

# 测试支撑文件 —— 不是被测的核心逻辑
_SUPPORT_RE = re.compile(
    r"(itest-support|test-support|spec-support|fixtures?/|/helpers/|"
    r"\.e2e-support|setup/|/test-utils?/)", re.I)

# 否定语境里的「回归/drift」—— 那是在说「**没**回归」，不是回归。
# 基线脚本的「缺产物」提示常写成「（缺产物不是数据回归）」：不看否定语境就会把
# 「环境没准备好」判成「数据回归」，凭空造出一个阻塞项。
_NEGATED_REGRESSION = re.compile(
    r"(不是|并非|没有|无)\s*.{0,8}?(回归|regress|drift)"
    r"|\b(not|no)\b\s*.{0,12}?(regress|drift)", re.I)

# 通用名 —— 同名不等于重复实现（errorMessage / helper / config 这类到处都有）
_GENERIC_NAMES = {
    "error", "errmsg", "errormessage", "helper", "helpers", "util", "utils",
    "config", "options", "result", "results", "data", "value", "values",
    "item", "items", "name", "names", "type", "types", "id", "ids", "key",
    "keys", "index", "main", "default", "init", "create", "update", "delete",
    "get", "set", "list", "run", "start", "stop", "test", "check", "parse",
    "format", "build", "load", "save", "handle", "process", "execute", "map",
    "filter", "reduce", "clone", "copy", "move", "sort", "find", "search",
}

# 只在编译期存在的导出 —— 不需要测试引用
_TYPE_ONLY = {"interface", "type"}


# ---------------------------------------------------------------- 数据结构


@dataclass
class Check:
    key: str
    title: str
    status: str          # pass / fail / warn / skipped / untested
    detail: str = ""
    evidence: list[str] = field(default_factory=list)
    fix: str = ""
    # 证据类别：executed（实测）/ static（静态信号）/ untested（没测到）。
    # G004 用它分层输出 —— 静态信号永远不能单独支撑"通过"。
    evidence_kind: str = "static"

    @property
    def mark(self) -> str:
        return {"pass": "✓", "fail": "✗", "warn": "·", "skipped": "—",
                "untested": "○"}[self.status]


# 本工具不判定的事 —— 固定清单，每份报告都列。
# 为什么要有：工具只判机械判据（测试绿、覆盖率、跨存储对账、表结构…）。
# 需求本身对不对、产品行为、性能、安全、可用性、运维就绪都不在射程里。
# 列出来是让读报告的人知道边界在哪，而不是以为"全绿了就能交付"。
NOT_JUDGED = NOT_JUDGED_ITEMS

#: `--json` 输出的契约版本。
#:
#: 只增不改语义：**破坏性变更**（删字段 / 改一个字段的含义）才 +1，
#: 新增字段不动它。CI 按它判断读到的这份 JSON 是不是自己写的那套字段。
PAYLOAD_SCHEMA_VERSION = 1

#: **这 17 条有成熟开源工具，attest 的版本只是弱化版**（2026-12-29 审计的结论）。
#:
#: 25 条判据里只有 3 条机制是别人没有的（`pin-discriminating`、判定点双向反推
#: 对账、`requirement` 的「钉必须指向真实用例」）。剩下的判据每一条都能被一个
#: 高 star、有人在维护的开源工具做得更好 —— 我们写的那个版本只是正则 + 词频级
#: 的弱信号。把它们当成独立能力宣传，是对使用者的误导（他会以为 attest 在
#: 这些维度上给了保证，其实只给了个提醒）。
#:
#: 所以这张表把「请用这些现成工具」写进报告：条目照旧有状态（契约不变、不删 ID），
#: 但报告里明说**它有替代品**，并点名那一个。这是「只给证据、不给裁决」的延伸 ——
#: 连「这条判据值得你自己做吗」也要说清。
RECOMMENDED_TOOLS = {
    "tests-green": "你的 CI（任何测试运行器）",
    "reproducible": "pytest-rerunfailures · trunk flaky tests · BuildPulse",
    "failure-diagnostics": "pytest -q / node --test 自己的失败输出",
    "coverage": "coverage.py · c8 · Codecov · Sonar",
    "test-strength": "Stryker（JS/.NET）· PIT（Java）· mutmut（Python）· Infection（PHP）",
    "schema": "squawk（PostgreSQL 迁移 lint）",
    "vector-schema": "Milvus 自己的 describe_collection + 你的迁移脚本校验",
    "data-flow": "great_expectations · soda-core（跨存储对账）",
    "data-accuracy": "great_expectations · soda-core（基线对拍）",
    "plan-alignment": "strictdoc · doorstop · openfasttrace · rtmx（需求追踪）",
    "decision-coverage": "（无直接替代，但也是词频级弱信号）",
    "invariant-coverage": "（无直接替代，但也是词频级弱信号）",
    "hygiene": "smell-check（Agent Skill）· test-smells",
    "uncovered-exports": "knip（JS/TS）· vulture（Python）",
    "extensibility": "（无直接替代，词频级弱信号）",
    "no-wheels": "（无直接替代，词频级弱信号）",
    "open-source": "你的包管理器 · deps.dev",
    "oracle": "（无直接替代，正则级弱信号）",
    "error_paths_unexercised": "coverage.py --branch · c8 --branches",
    "error_handling_unobservable": "你的日志/追踪方案（OpenTelemetry 等）",
    "fault_tolerated": "chaostoolkit · 你 CI 里的故障注入",
    "fault_asserted": "chaostoolkit · 你 CI 里的故障注入",
    "no_half_state": "chaostoolkit · 你 CI 里的故障注入",
}

#: 规范（references/criteria-spec.md）里写「**阻塞：否**」的判据。
#:
#: 这些判据 fail 时**不进阻塞项**、不独自决定退出码 —— 它们仍然是报告里
#: 要处理的信号，落在「待人工确认」那一档。
#:
#: 为什么这张表要有：规范 §1 每条都写了「阻塞」，而代码原来把**所有**
#: fail 一律算阻塞 ⇒ 静态信号不但能支撑否决，还能独自让退出码非 0。
#: 2026-12-29 实测：attest 自己身上 3 项阻塞（hygiene / uncovered-exports /
#: data-flow）全来自静态信号，与规范「阻塞：否」直接冲突。
#:
#: `coverage` **不在**表里：它的 fail 只在仓库自己的闸门 / 显式阈值下出现
#: （没有闸门时判 skipped 不判 fail），那种 fail 就是真阻塞。
NON_BLOCKING_KEYS = frozenset({
    "failure-diagnostics", "vector-schema", "invariant-coverage", "hygiene",
    "uncovered-exports", "extensibility", "no-wheels", "open-source", "oracle",
    "error_paths_unexercised", "error_handling_unobservable", "fault_asserted",
})


@dataclass
class Module:
    root: Path
    path: str
    base: Path
    sources: list[Path] = field(default_factory=list)
    tests: list[Path] = field(default_factory=list)
    itests: list[Path] = field(default_factory=list)
    support: list[Path] = field(default_factory=list)
    repo_tests: list[Path] = field(default_factory=list)
    tables: list[str] = field(default_factory=list)
    deps: list[str] = field(default_factory=list)
    workspace: Path | None = None
    lang: str = "other"      # ts / py / other


#: 给子进程的环境：只透传白名单里的，其余不透传。
#: 实现与口径都在 `proc_env`（`decision_points` /
#: `mutation_check` 用同一份）—— 各写一份时白名单漂过。
child_env = proc_env.child_env


# ---------------------------------------------------------------- 发现


def _walk(root: Path, exts: set[str]):
    import os
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in dirnames
            if d not in SKIP_DIRS and not d.startswith(".")
            and d != "worktrees"
        ]
        for fn in filenames:
            if Path(fn).suffix in exts:
                yield Path(dirpath) / fn


def _looks_like_test_file(p: Path, rel_to_dir: Path | None = None) -> bool:
    """这个文件名像测试文件吗。

    在**测试目录**里（`test/` `tests/` `spec/`），js/ts 文件名**不必**带
    `.test.`/`.spec.` 后缀 —— 目录名已经说明了。之前只认带后缀的，于是
    chalk / express 这类把测试放在 `test/basic.js` 的仓库被当成"没有测试"，
    于是「导出的逻辑都有测试」把每个导出都报成零引用 ⇒ **误报阻塞项**。

    但测试目录里的**辅助子目录**（`support/` `fixtures/` …）与
    setup/env/conftest 这类文件不是测试 —— 跑它们只会得到噪音。
    Python 侧维持旧口径（`test_*.py` / `*_test.py`），那两个约定够用。
    """
    name = p.name
    if re.search(r"\.(test|spec|itest)\.(ts|tsx|js|jsx|mjs|cjs|py)$", name):
        return True
    if re.search(r"^(test_[^/]+|[^/]+_test)\.py$", name):
        return True
    if rel_to_dir is None:
        return False
    parts = rel_to_dir.parts
    if parts and parts[0].lower() in _TEST_HELPER_DIRS:
        return False
    if name in _TEST_NON_TEST_NAMES:
        return False
    return bool(re.search(r"\.(ts|tsx|js|jsx|mjs|cjs)$", name))


#: Python 的真后端测试**目录** —— 这些要起服务/连真库，属于 itest 车道。
#: 只认目录名（`tests/integration/`），不认文件名 ——
#: `test_contract.py`、`test_functional_x.py` 这类单测文件名不该被当成真后端。
_PY_ITEST_DIR_RE = re.compile(
    r"(^|/)(integration|integrations|e2e|acceptance|itest|itests)(/|$)",
    re.I,
)

# 测试目录里的辅助子目录 —— 里面是 fixture/helper，不是测试
_TEST_HELPER_DIRS = {
    "support", "supports", "helper", "helpers", "fixture", "fixtures",
    "__fixtures__", "mock", "mocks", "__mocks__", "util", "utils",
    "shared", "common", "resource", "resources", "data", "sample", "samples",
    "example", "examples", "asset", "assets", "snapshot", "snapshots",
    "screenshot", "screenshots", "e2e", "integration",
}
# 测试目录里名字太通用、跑了只会得到噪音的文件
_TEST_NON_TEST_NAMES = {
    "conftest.py", "setup.py", "setup.js", "setup.ts", "setup.mjs",
    "setup.jsx", "setup.tsx", "env.js", "env.ts", "helpers.js", "helpers.ts",
    "setupTests.js", "setupTests.ts", "setuptest.js", "setuptest.ts",
    "jest.setup.js", "vitest.setup.ts", "vitest.config.ts",
}


def _module_tokens(m: Module) -> list[str]:
    """这个模块在测试文件里可能出现的名字（实现见 `module_names`）。

    **包名用模块自己的那一层**（`app.infrastructure.auth` ⇒ `auth`），
    不是顶层包（`app`）—— 顶层包名太泛，提到它的测试文件会被全归到这个
    模块（Culprit 实测：把 20 多个别的模块的测试都算成了 auth 的）。
    """
    try:
        rel = str(m.base.relative_to(m.root))
    except ValueError:
        rel = ""
    return module_tokens(rel, module_names.own_package_dir(m.base))


def repo_level_tests(root: Path, m: Module,
                     extra_dirs: list[str] | None = None
                     ) -> tuple[list[Path], list[Path]]:
    """仓库级测试目录（`test/` `tests/` `spec/`）里的测试文件。

    返回 (全部仓库级测试文件, 归属于这个模块的测试文件)。

    模块目录之外的测试也是这个模块的测试 —— 之前只 walk 模块目录，
    于是 `test/` 布局的仓库里健康代码被误判成"导出零引用"。
    归属判定：文件提到这个模块（路径/目录名/Python 包名）才算它的测试；
    `--test-dir` 显式指定的目录无条件算。
    """
    dirs: list[Path] = []
    explicit: set[Path] = set()
    for d in (extra_dirs or []):
        p = Path(d)
        p = p if p.is_absolute() else (root / p)
        # `--test-dir` 是命令行输入 —— 绝对路径与软链都能指到仓库外。
        # 仓库外的东西不当作「这个模块的测试」。
        if not _file_inside(root, p):
            continue
        dirs.append(p)
        explicit.add(p)
    dirs += [root / d for d in REPO_TEST_DIRS]
    tokens = _module_tokens(m)
    all_files: list[Path] = []
    attributed: list[Path] = []
    seen: set[Path] = set()
    for d in dirs:
        if not d.is_dir():
            continue
        for p in sorted(d.rglob("*")):
            if not p.is_file() or p in seen:
                continue
            if not _file_inside(root, p):
                continue          # 软链指向仓库外 ⇒ 不算本仓库的测试
            if not _looks_like_test_file(p, p.relative_to(d)):
                continue
            seen.add(p)
            all_files.append(p)
            if p in explicit or module_names.mentions_module(p, tokens):
                attributed.append(p)
    return all_files, attributed


_JS_IMPORT_RES = (
    re.compile(r"from\s+['\"]([^'\"]+)['\"]"),              # import/export … from 'x'
    re.compile(r"require\(\s*['\"]([^'\"]+)['\"]\s*\)"),    # require('x')
    re.compile(r"^\s*import\s+['\"]([^'\"]+)['\"]", re.M),  # import 'x'
)
_PY_IMPORT_RE = re.compile(r"^\s*import\s+([A-Za-z_][\w.]*)", re.M)
_PY_FROM_RE = re.compile(r"^\s*from\s+([A-Za-z_][\w.]*)\s+import\b", re.M)
# Python 标准库（3.10+ 有这个清单）—— 标准库不是第三方依赖
_PY_STDLIB = set(getattr(sys, "stdlib_module_names", ()))


#: Node 内置模块（`node --test` 的 `fs`/`path`/`http` 这些）——
#: **不是第三方依赖**。原来只排除 `node:` 前缀，裸名 `fs`/`path` 全进了
#: 依赖清单 ⇒ attest 自己报「24 个第三方依赖」，每个名字都是
#: `fs`、`path`、`http` 这种内置模块（2026-12-29 修的误报）。
_NODE_BUILTINS = frozenset({
    "assert", "async_hooks", "buffer", "child_process", "cluster", "console",
    "constants", "crypto", "dgram", "diagnostics_channel", "dns", "domain",
    "events", "fs", "http", "http2", "https", "inspector", "module", "net",
    "os", "path", "perf_hooks", "process", "punycode", "querystring",
    "readline", "repl", "stream", "string_decoder", "sys", "timers", "tls",
    "trace_events", "tty", "url", "util", "v8", "vm", "wasi", "worker_threads",
    "zlib",
})


def _import_specs(text: str, suffix: str,
                  local_py: set[str] | None = None) -> set[str]:
    """文件里引用的第三方依赖。

    JS/TS：`from 'x'`、`require('x')`、`import 'x'` 三种写法都算。
    Python：`import x` 与 `from x import y`（取顶层包名，排除标准库）。

    `local_py` 是**同目录/同包下的本地模块名**（`readiness` / `compare` /
    `req_plan` …）—— 它们不是第三方依赖。原来只排除标准库，于是 Python
    仓库里自家模块全被算成依赖 ⇒ `open-source` 判据假绿（attest 自己报
    「24 个第三方依赖」，命中的每个名字都是本地 .py）。调用方在
    `discover_module` 里用 `p.stem` 收集后传进来；不传时退回只看
    标准库（保持 `_import_specs` 作为纯函数的既有调用方式）。
    """
    out: set[str] = set()
    if suffix in (".py", ".pyi"):
        # 先抹掉字符串与注释再匹配 —— Python 文件里嵌着**其他语言**的源码是
        # 常态（attest 自己的 decision_points.py 就是：`_TS_SCRIPT = r"""…"""`）。
        # 那些字符串里的 `import fs from "node:fs"` 会被
        # `_PY_IMPORT_RE` 当成本文件在 import `fs`（实测：依赖清单里出现
        # `fs` / `path` 两个 Node 内置名）。Python 的模块名不是字符串字面量，
        # 所以先 strip 不会丢 import。
        text = strip_py_code(text)
        specs = set()
        for mm in _PY_IMPORT_RE.finditer(text):
            specs.add(mm.group(1))
        for mm in _PY_FROM_RE.finditer(text):
            specs.add(mm.group(1))
        for spec in specs:
            if spec.startswith("."):
                continue                      # 相对导入（包内）
            root = spec.split(".")[0]
            if not root or root in _PY_STDLIB:
                continue
            if local_py and root in local_py:
                continue                      # 自家模块，不是第三方依赖
            out.add(root)
        return out
    for rx in _JS_IMPORT_RES:
        for mm in rx.finditer(text):
            spec = mm.group(1)
            # 内部路径别名（@/…）与相对路径不是第三方库
            if spec.startswith(".") or spec.startswith("node:"):
                continue
            if spec in _NODE_BUILTINS:
                continue                      # Node 内置模块，不是第三方依赖
            # 路径别名（@config/env.ts、@lib/x.ts）不是包名
            if re.search(r"\.(ts|tsx|js|jsx|mjs|cjs|json)$", spec):
                continue
            if spec.startswith("@/") or spec.startswith("~"):
                continue
            if "/" in spec and not spec.startswith("@"):
                continue          # 子路径导入，不是包名
            out.add(spec)
    return out


def _file_inside(root: Path, path: Path) -> bool:
    """这个文件（解完软链）是不是落在仓库根内。

    模块目录在仓库内**不够** —— 目录里可能有指向仓库外的软链。
    实测（2026-12-15）：仓库内的 `src/leak.ts` 软链到仓库外的 .ts 文件，
    报告里出现了那个文件的导出符号 —— 仓库外的内容漏进了报告。
    """
    try:
        path.resolve().relative_to(root.resolve())
    except (ValueError, OSError):
        return False
    return True


def discover_module(root: Path, modpath: str,
                    test_dirs: list[str] | None = None) -> Module:
    m = Module(root=root, path=modpath, base=root / modpath)
    # **模块路径必须在仓库根内** —— `..`、绝对路径、软链逃逸都要挡住。
    #
    # 为什么这条边界重要：模块路径是**命令行输入**（`readiness.py <module>`），
    # 也是 GitHub Action 的 `module` 输入。不挡的话：
    #   · `readiness.py ../outside --repo repo` 会**读并分析**仓库外的文件，
    #     报告里出现仓库外的内容；
    #   · 软链指向仓库外的源码同样能被读进来（实测：仓库内软链 → 仓库外
    #     的 .ts 文件，报告里出现了它的导出符号）。
    #
    # 口径与 `req_plan._module_inside` 同一把尺子（那边管的是计划里的模块
    # 列表）—— 两边各写一套就会出现「一边说行、一边说不行」的分歧。
    if not _module_inside(root, modpath):
        # 不抛异常：把 base 指到一个不存在的路径 ⇒ 下面的 `m.base.exists()`
        # 分支自然接住，报「模块不存在」并退出码 2。
        m.base = root / "__attest_out_of_bounds_module__"
        return m
    if not m.base.exists():
        return m
    files = [m.base] if m.base.is_file() else list(_walk(m.base, CODE_EXT))
    for p in files:
        # **单个文件也要在仓库根内** —— 模块目录本身在仓库内不够：目录里
        # 可能有指向仓库外的**软链**（实测：仓库内软链 → 仓库外的 .ts 文件，
        # 报告里出现了它的导出符号）。软链目标在仓库外 ⇒ 不当作源码。
        if not _file_inside(root, p):
            continue
        rel = str(p.relative_to(root))
        if p.suffix == ".pyi":
            continue          # 类型存根（protobuf 生成的）不是逻辑
        if ".itest." in rel:
            m.itests.append(p)
        elif re.search(r"\.(test|spec)\.(ts|tsx|js|jsx|mjs|cjs)$", rel):
            m.tests.append(p)
        elif re.search(r"(^|/)(test_[^/]+|[^/]+_test)\.pyi?$", rel):
            # Python 的 integration/e2e 目录是**真后端车道**（要起服务/连真库），
            # 不是单元测试 —— 混进 m.tests 会让「跑模块的测试」卡死
            # （Culprit 实测：tests/integration/*.py 每个都跑不完 70s）。
            # 跟 TS 的 `.itest.` 同一口径：它们要 --include-itest 才跑。
            if _PY_ITEST_DIR_RE.search(rel):
                m.itests.append(p)
            else:
                m.tests.append(p)
        elif _SUPPORT_RE.search(rel):
            m.support.append(p)      # 测试支撑，不是核心逻辑
        else:
            m.sources.append(p)
    # 仓库级测试目录（test/ tests/ spec/ 或 --test-dir 指定的）
    all_repo_tests, attributed = repo_level_tests(root, m, test_dirs)
    m.repo_tests.extend(all_repo_tests)
    for p in attributed:
        rel = str(p.relative_to(root)) if p.is_relative_to(root) else str(p)
        if ".itest." in rel or _PY_ITEST_DIR_RE.search(rel):
            m.itests.append(p)
        else:
            m.tests.append(p)
    for up in [m.base] + list(m.base.parents):
        if (up / "package.json").exists():
            m.workspace = up
            break
    # 模块语言（决定哪些判据适用）
    py = sum(1 for p in m.sources if p.suffix in (".py", ".pyi"))
    js = len(m.sources) - py
    m.lang = "py" if py > js else ("ts" if js else "other")
    tables: set[str] = set()
    deps: set[str] = set()
    # 本地 Python 模块名（同目录 / 同包的 `x.py`）—— 不算第三方依赖
    local_py = {q.stem for q in m.sources + m.tests + m.itests + m.support
                if q.suffix in (".py", ".pyi")}
    for p in m.sources:
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for mm in re.finditer(r"pgTable\(\s*['\"](\w+)['\"]", text):
            tables.add(mm.group(1))
        for mm in re.finditer(r"__tablename__\s*=\s*['\"](\w+)['\"]", text):
            tables.add(mm.group(1))
        for mm in re.finditer(r"\bTable\(\s*['\"](\w+)['\"]", text):
            tables.add(mm.group(1))
        for spec in _import_specs(text, p.suffix, local_py):
            deps.add(spec)
    m.tables = sorted(tables)
    m.deps = sorted(deps)
    return m


# ---------------------------------------------------------------- 全仓索引（一次扫描）


@dataclass
class RepoIndex:
    texts: list[tuple[str, str]] = field(default_factory=list)
    tokens: Counter = field(default_factory=Counter)
    exports: dict[str, str] = field(default_factory=dict)   # 符号 → 出处


def index_repo(root: Path) -> RepoIndex:
    """扫全仓一次：文本、标识符词频、导出符号。

    逐个符号走全仓是 O(符号数 × 文件数) —— 一个上百个导出符号的模块，
    那是几十万次文件读。
    """
    idx = RepoIndex()
    tok_re = re.compile(r"[A-Za-z_$][\w$]*")
    exp_re = re.compile(
        r"^\s*export\s+(?:default\s+)?(?:async\s+)?"
        r"(function|const|let|var|class|interface|type|enum)\s+"
        r"([A-Za-z_$][\w$]*)", re.M)
    # 非 TS 的导出 —— 之前只索引 TS 的 export ⇒ Python/Rust/Go 仓库的
    # 「重复造轮子」判据整条是死的（找不到同名实现）。
    # Python：模块级（不在缩进里）的公开 def/class
    py_re = re.compile(r"^(?:async\s+)?(?:def|class)\s+([A-Za-z_][A-Za-z0-9_]*)", re.M)
    # Rust：pub fn/struct/enum/trait/type/const
    rs_re = re.compile(
        r"^\s*pub\s+(?:fn|struct|enum|trait|type|const)\s+([A-Za-z_][A-Za-z0-9_]*)", re.M)
    # Go：顶层 func / type（首字母大写 = 导出）
    go_re = re.compile(r"^(?:func|type)\s+([A-Z][A-Za-z0-9_]*)", re.M)
    for p in _walk(root, CODE_EXT):
        rel = str(p.relative_to(root))
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        idx.texts.append((rel, text))
        idx.tokens.update(tok_re.findall(text))
        if ("/node_modules/" in f"/{rel}"
                or re.search(r"\.(test|spec)\.", rel)
                or rel.endswith("_test.go")):
            continue
        for mm in exp_re.finditer(text):
            idx.exports.setdefault(mm.group(2), rel)
        for rex, is_py in ((py_re, True), (rs_re, False), (go_re, False)):
            for mm in rex.finditer(text):
                name = mm.group(1)
                if is_py and name.startswith("_"):
                    continue        # Python 的私有名不是导出
                idx.exports.setdefault(name, rel)
    return idx


# ---------------------------------------------------------------- 实测：覆盖率


def project_test_cmd(m: Module) -> tuple[list[str], str]:
    """项目声明的测试命令（runner + flags），文件部分我们自己换。

    必须用项目自己的 runner —— 有些项目用 tsx（解析 tsconfig 路径别名），
    裸 node --test 会让一堆测试假挂。

    项目的 test 脚本常常是**复合**的（`xo && c8 node --test test/ && tsc --noEmit`）。
    逐文件跑时必须落到**真正跑测试的那一段**上 —— 之前把文件追加到整条命令的
    末尾，于是文件变成了 `tsc` 的参数，runner 根本没跑（chalk 实测）。

    认不出 runner（`npm run test:unit` 这种）⇒ 返回空 ⇒ 逐文件车道诚实地说
    "没认出 runner"，而不是瞎猜一条命令去跑。
    """
    import shlex
    if not m.workspace:
        return ["node", "--test"], "(默认)"
    try:
        scripts = (json.loads((m.workspace / "package.json").read_text(
            encoding="utf-8")).get("scripts") or {})
    except (OSError, json.JSONDecodeError):
        return ["node", "--test"], "(默认)"
    for key in ("test:unit", "test"):
        cmd = scripts.get(key)
        if not cmd or not isinstance(cmd, str):
            continue
        components = _split_script(cmd)
        if not components:
            continue
        if len(components) == 1:
            # 单条命令：保持旧行为（文件追加到末尾）——
            # 有些仓库的 test 脚本是自写的 runner（node scripts/runner.js），
            # 认不出它是不是测试 runner，那就照原样跑，别猜。
            runner = list(components[0])
        else:
            runner = None
            for comp in components:
                r = _runner_component(comp)
                if r:
                    runner = list(r)
                    break
            if runner is None:
                # 复合命令里认不出哪一段在跑测试 ⇒ 逐文件跑不了（空 = 跑不了）
                return [], key
        # 去掉文件 glob（末尾那个带 * 的、或以 / 结尾的目录）
        while runner and ("*" in runner[-1] or runner[-1].endswith("/")
                          or ".test." in runner[-1]
                          or ".spec." in runner[-1]):
            runner.pop()
        if runner:
            return runner, key
    return ["node", "--test"], "(默认)"


# 覆盖率包装（c8 node --test …）—— 找 runner 时跳过它们
_COVERAGE_WRAPPERS = {"c8", "nyc", "istanbul", "pirates"}
# 认得出的测试 runner（node/tsx 还要带 --test 才是测试 runner）
_JS_RUNNER_PROGS = {"node", "tsx", "vitest", "jest", "mocha", "ava", "tap",
                    "bun", "deno"}


def _split_script(cmd: str) -> list[list[str]]:
    """把 `a && b && c` 拆成 `[['a'], ['b'], ['c']]` —— 引号里的 && 不算分隔符。"""
    import shlex
    parts: list[list[str]] = []
    cur: list[str] = []
    quote = ""
    i, n = 0, len(cmd)
    while i < n:
        ch = cmd[i]
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in "'\"":
            quote = ch
            cur.append(ch)
            i += 1
            continue
        if cmd.startswith("&&", i) or ch == ";":
            if cur:
                parts.append(shlex.split("".join(cur)))
                cur = []
            i += 2 if cmd.startswith("&&", i) else 1
            continue
        cur.append(ch)
        i += 1
    if cur:
        parts.append(shlex.split("".join(cur)))
    return [p for p in parts if p]


def _runner_component(parts: list[str]) -> list[str] | None:
    """这段命令是在跑测试吗？是的话返回它，不是返回 None。

    认得：node --test / tsx --test / vitest / jest / mocha / ava / tap /
    bun test，以及包着它们的覆盖率包装（c8 node --test …）。
    """
    if not parts:
        return None
    toks = list(parts)
    while toks and Path(toks[0]).name in _COVERAGE_WRAPPERS:
        toks = toks[1:]
    if not toks:
        return None
    prog = Path(toks[0]).name
    if prog in ("npx", "bunx", "pnpx"):
        toks = toks[1:]
        prog = Path(toks[0]).name if toks else ""
    if prog not in _JS_RUNNER_PROGS:
        return None
    if prog in ("node", "tsx", "deno") and "--test" not in toks:
        return None          # node build.js 之类，不是测试 runner
    if prog == "bun" and "test" not in toks:
        return None
    return parts


# 失败用例的识别 —— TAP 之外，jest / vitest / mocha 都不吐 TAP。
# 之前只认 `not ok N -` ⇒ jest 风格的失败用例一个都认不出来 ⇒
# 「测试全绿」在 jest/vitest/mocha 仓库上是**假绿**（实测复现）。
_FAIL_PATTERNS = (
    re.compile(r"^not ok \d+ - (.+)$", re.M),        # TAP（node:test）
    re.compile(r"^\s*[×✕✖]\s+(.+)$", re.M),        # vitest / jest / node≥24 spec 的失败用例
    re.compile(r"^\s+●\s+(.+)$", re.M),              # jest 的失败详情
    re.compile(r"^\s+\d+\)\s+(.+)$", re.M),           # mocha 的编号失败
    re.compile(r"^(?:FAILED|ERROR)\s+(\S+)", re.M),      # pytest 的短摘要行
)


def _pytest_summary(out: str) -> dict[str, int]:
    """pytest 的汇总行：`=== 2 failed, 3 passed, 1 skipped in 0.45s ===`

    之前只认 TAP / vitest / jest / mocha ⇒ Python 仓的真后端车道（tox / make
    integration）跑完了也只能判「未实测」—— 它其实跑了，输出我们没读懂。
    """
    res = {"tests": 0, "pass": 0, "fail": 0, "skipped": 0}
    tail = "\n".join(out.splitlines()[-8:])
    f = re.search(r"(\d+)\s+failed", tail)
    p_ = re.search(r"(\d+)\s+passed", tail)
    s_ = re.search(r"(\d+)\s+skipped", tail)
    e_ = re.search(r"(\d+)\s+errors?", tail)
    if not (f or p_ or s_ or e_):
        return res
    res["fail"] = int(f.group(1)) if f else 0
    res["pass"] = int(p_.group(1)) if p_ else 0
    res["skipped"] = int(s_.group(1)) if s_ else 0
    res["tests"] = (res["pass"] + res["fail"] + res["skipped"]
                     + (int(e_.group(1)) if e_ else 0))
    return res


def _spec_case_name(raw: str) -> str:
    """node≥24 的 spec 失败行 ⇒ 用例名。

    `✖ bad case (0.37ms)` ⇒ `bad case`（剥耗时后缀，否则对不上钉里写的名字）；
    `✖ failing tests:` 是段标题，不是用例 ⇒ 丢掉。
    """
    name = re.sub(r"\s*\(\s*\d[\d.]*\s*(?:ms|s)\s*\)\s*$", "", raw.strip())
    if not name or name.lower() == "failing tests:":
        return ""
    return name


def _failed_tests(out: str) -> list[str]:
    """从测试运行器的输出里挑出失败的用例名。"""
    names: list[str] = []
    for pat in _FAIL_PATTERNS:
        for mm in pat.finditer(out):
            name = _spec_case_name(mm.group(1))
            if name and name not in names:
                names.append(name)
    return names


# 认不出具体用例名、但确实是"跑挂了"的标记。
_FAILED_RUN_MARKERS = (
    re.compile(r"^\s*FAIL\s+\S", re.M),              # jest: " FAIL  src/a.test.ts"
    re.compile(r"^\s*\d+\s+failed\b", re.M | re.I),   # vitest: "Tests  1 failed | ..."
    re.compile(r"^\s*Tests:\s+.*\bfailed\b", re.M),   # jest: "Tests: 1 failed, ..."
    re.compile(r"^\s*\d+\s+failing\b", re.M | re.I),  # mocha: "1 failing"
)


def _looks_like_failed_run(out: str) -> bool:
    """输出里有"这次跑挂了"的标记（但认不出具体用例名）。"""
    return any(p.search(out) for p in _FAILED_RUN_MARKERS)


def _node_summary(out: str) -> dict[str, int]:
    """测试运行器的汇总。

    TAP（node:test ≤ 22）：`# tests 3` / `# pass 3` / `# fail 0` / `# skipped 0`
    node ≥ 24 默认的 spec 汇总：`ℹ tests 3` / `ℹ pass 3` / `ℹ fail 0`
    vitest：`Tests  1 failed | 1 passed (2)`
    jest：`Tests:  1 failed, 1 passed, 2 total`
    mocha：`1 passing` / `1 failing`

    node 24 起 `--test` 默认不再吐 TAP ⇒ 只认 `# tests N` 的话，在新 Node 上
    整个测试车道读不出来（判「未实测」，还因为关键判据没测到而退 1）。
    """
    out_d: dict[str, int] = {}
    for key in ("tests", "pass", "fail", "skipped"):
        mm = re.search(rf"^#\s+{key}\s+(\d+)", out, re.M)
        if not mm:
            mm = re.search(rf"^ℹ\s+{key}\s+(\d+)", out, re.M)
        out_d[key] = int(mm.group(1)) if mm else 0
    if out_d["tests"]:
        return out_d
    # vitest
    mm = re.search(r"^Tests\s+(?:(\d+)\s+failed\s*\|)?\s*"
                   r"(?:(\d+)\s+failed,\s*)?(\d+)\s+passed", out, re.M)
    if mm:
        failed_n = int(mm.group(1) or mm.group(2) or 0)
        passed_n = int(mm.group(3) or 0)
        out_d = {"tests": failed_n + passed_n, "pass": passed_n,
                 "fail": failed_n, "skipped": 0}
        return out_d
    # jest: "Tests:       1 failed, 1 passed, 2 total"
    mm = re.search(r"^Tests:\s+(?:(\d+)\s+failed,\s*)?(?:(\d+)\s+passed,\s*)?"
                   r"(\d+)\s+total", out, re.M)
    if mm:
        failed_n = int(mm.group(1) or 0)
        passed_n = int(mm.group(2) or 0)
        out_d = {"tests": int(mm.group(3) or 0), "pass": passed_n,
                 "fail": failed_n, "skipped": 0}
        return out_d
    # mocha: "1 passing" / "1 failing"
    mp = re.search(r"^\s*(\d+)\s+passing", out, re.M)
    mf = re.search(r"^\s*(\d+)\s+failing", out, re.M)
    if mp or mf:
        passed_n = int(mp.group(1)) if mp else 0
        failed_n = int(mf.group(1)) if mf else 0
        out_d = {"tests": passed_n + failed_n, "pass": passed_n,
                 "fail": failed_n, "skipped": 0}
    return out_d


def _classify_run(code: int, out: str, name: str) -> tuple[list[str], list[str]]:
    """一次测试运行 ⇒ (失败用例, 未实测原因)。

    三件事必须分开（与「跑不起来 ≠ 不达标」同一条规矩）：
    - **用例真失败** ⇒ 阻塞
    - **环境没就绪**（连不上中间件、runner 起不来）⇒ 未实测
    - **输出格式认不出** ⇒ 未实测 —— 绝不判绿

    最后一条是这轮修的关键：以前只认 TAP 的 `not ok N -`，jest/vitest/mocha 的
    失败用例一个都认不出来，于是「没有失败用例」⇒ 报 ✓ 测试全绿。实测复现过：
    一个 jest 风格的失败套件被判「✓ 测试全绿」、退出码 0。
    """
    fails = _failed_tests_detail(out) or _failed_tests(out)
    if fails:
        # 失败里如果**全是**环境类报错（连不上中间件/鉴权失败）⇒ 那是环境没就绪，
        # 不是产品缺陷 ⇒ 未实测，不阻塞。判据看 error 详情（用例名里没有报错文本）。
        env_like = [f for f in fails if _ENV_ERROR_RE.search(f)]
        if env_like and len(env_like) == len(fails):
            return [], [f"{name}: 环境没就绪（{len(fails)} 个用例连不上"
                        f"中间件/依赖，不算产品缺陷）"]
        return fails, []
    if code == 0:
        summ = _node_summary(out)
        if summ["tests"] == 0:
            summ = _pytest_summary(out)      # pytest / tox
        if summ["tests"] == 0:
            return [], [f"{name}: 没解析出任何用例结果（退出码 0，但没有用例汇总）"]
        return [], []
    # 退出码非 0 —— 这次跑没通过
    if _ENV_ERROR_RE.search(out):
        return [], [f"{name}: 环境没就绪（{_ENV_ERROR_RE.search(out).group(0)}）"]
    if _looks_like_failed_run(out):
        return [], [f"{name}: runner 退出码 {code}，输出里有失败标记但认不出用例名"]
    return [], [f"{name}: runner 退出码 {code}，输出格式认不出"
                f"（不是 TAP / jest / vitest / mocha 的汇总？）"]


# node 的覆盖率表 —— node ≤ 22 的行前缀是 `#`，node ≥ 24 是 `ℹ`。
_COV_ROW = re.compile(
    r"^[#ℹ]\s+(\S+\.(?:ts|tsx|js|mjs|cjs))\s*\|\s*([\d.]+)\s*\|\s*"
    r"([\d.]+)\s*\|\s*([\d.]+)\s*\|(.*)$")


def _parse_cov_rows(out: str) -> dict[str, dict]:
    """解析 node 的覆盖率表，顺带把「未覆盖行区间」解出来。

    未覆盖区间是并集法的关键：覆盖 = 各次未覆盖区间的补集的并集
    ⇔ 未覆盖 = 各次未覆盖区间的交集。
    """
    cov: dict[str, dict] = {}
    for line in out.splitlines():
        mm = _COV_ROW.match(line)
        if not mm:
            continue
        fname = mm.group(1)
        # 只算生产代码 —— 测试文件自己、以及测试支撑文件，都不算"核心逻辑"
        if re.search(r"\.(test|spec)\.|\.itest\.", fname):
            continue
        if _SUPPORT_RE.search(fname):
            continue
        ranges: set[int] = set()
        for part in mm.group(5).split():
            rm = re.match(r"^(\d+)(?:-(\d+))?$", part)
            if rm:
                a = int(rm.group(1))
                b = int(rm.group(2) or a)
                ranges.update(range(a, b + 1))
        cov[fname] = {
            "line": float(mm.group(2)),
            "branch": float(mm.group(3)),
            "func": float(mm.group(4)),
            "_uncovered": ranges,
        }
    # node 的汇总行（"all files"）—— 闸门自己的判定就是拿它比阈值
    am = re.search(r"^[#ℹ]\s+all files\s*\|\s*([\d.]+)\s*\|\s*([\d.]+)"
                    r"\s*\|\s*([\d.]+)", out, re.M)
    if am:
        cov["__all__"] = {"line": float(am.group(1)),
                          "branch": float(am.group(2)),
                          "func": float(am.group(3)),
                          "_uncovered": set()}
    return cov


def _merge_coverage(per_run: list[dict[str, dict]]) -> dict[str, dict]:
    """把多次（逐文件）跑出来的覆盖率并起来。

    - 行覆盖率：未覆盖行取交集 ⇒ 稳定且语义正确（"有没有被任何测试执行过"）
    - 分支/函数：没有区间数据可并 ⇒ 取最大值（偏保守）
    - 未覆盖行本身也输出（键 `uncovered`）—— 给"错误路径没触达"那条判据用
    """
    names = set().union(*(set(r) for r in per_run)) if per_run else set()
    out: dict[str, dict] = {}
    for name in names:
        recs = [r[name] for r in per_run if name in r]
        # 可执行行总数：node 给的 line% = 已覆盖/总数，未覆盖区间给出未覆盖数
        #   total = 未覆盖数 / (1 - line%)；各次推出来应当一致
        totals = []
        for rec in recs:
            pct = rec["line"]
            if 0 < pct < 100 and rec["_uncovered"]:
                totals.append(round(len(rec["_uncovered"]) / (1 - pct / 100)))
        never = set.intersection(*[rec["_uncovered"] for rec in recs]) if recs else set()
        if totals:
            total = max(totals)
            line = (total - len(never)) / total * 100
        else:
            line = max(rec["line"] for rec in recs)
        out[name] = {
            "line": round(line, 2),
            "branch": max(rec["branch"] for rec in recs),
            "func": max(rec["func"] for rec in recs),
            # 未覆盖行也留着 —— "错误路径没被任何测试跑到"这条判据要读它。
            "uncovered": set(never),
        }
    return out


def run_gates(m: Module, gates: list[tuple[Path, str, str]],
               timeout: int = 900
               ) -> tuple[dict[str, dict], list[str], list[str], list[str]]:
    """跑仓库自己的覆盖率闸门 ⇒ (逐文件覆盖率, 失败用例, 未实测原因, 逐闸说明)。"""
    per_run: list[dict[str, dict]] = []
    failed: list[str] = []
    setup_errors: list[str] = []
    notes: list[str] = []
    total = len(gates)
    for i, (ws, name, cmd) in enumerate(gates, 1):
        # **进度走 stderr**（2026-12-29）：大仓库上每条闸门要跑几分钟，
        # 原来整个过程一个字都不印 —— 240 秒超时、零输出，不知道卡在哪
        # （lumen 的 agent-memory 实测）。stdout 留给报告正文/JSON，
        # 进度走 stderr 才不弄坏 `--json` 的消费方。
        if total > 1:
            print(f"  [{i}/{total}] {name} …", file=sys.stderr, flush=True)
        code, out, _ = run_gate(ws, name, cmd, timeout=timeout)
        rows = _parse_cov_rows(out)
        if rows:
            per_run.append(rows)
        # 闸门脚本往往就是"跑测试 + 报覆盖率"，所以它的退出码可能来自
        # **用例失败**而不是阈值没过 —— 用 _classify_run 分开，别一律说"未达阈值"。
        f_list, s_list = _classify_run(code, out, name)
        failed += [f"{name}: {x}" for x in f_list]
        setup_errors += s_list
        agg = rows.get("__all__")
        detail = ""
        if agg:
            detail = (f"行 {agg['line']:.0f}% / 分支 {agg['branch']:.0f}% / "
                      f"函数 {agg['func']:.0f}%")
        if f_list:
            mark = f"✗ 有失败用例（{len(f_list)} 个）"
        elif code == 0:
            mark = "✓ 通过"
        elif code == 127:
            mark = "— 跑不起来（环境没就绪，不是阈值没过）"
        else:
            # 闸门的退出码就是它的契约：非 0 = 闸门没过。
            # **不能**因为"输出认不出"就放过 —— 那会让覆盖判据假绿。
            mark = "✗ 未达阈值"
        notes.append(f"{name}: {mark}"
                     + (f"（{detail}）" if detail else "")
                     + ("" if code == 0 else f"（退出码 {code}）"))
    cov = _merge_coverage(per_run) if per_run else {}
    return cov, failed, setup_errors, notes


# 环境没就绪的报错特征（连不上 Milvus/PG、鉴权失败、连接超时）
_ENV_ERROR_RE = re.compile(
    r"ECONNREFUSED|ECONNRESET|ETIMEDOUT|InvalidPassword|"
    r"password authentication failed|connection refused|Connection refused|"
    r"ConnectTimeout|Milvus.*(not.*running|unavailable)|"
    r"could not connect|ConnectionError|connection error|"
    r"MilvusException|ServiceUnavailable", re.I)


# node:test 的嵌套 TAP —— describe 里的用例是**缩进**输出的：
#     # Subtest: outer group
#         # Subtest: failing case
#         not ok 2 - failing case
#           ---
#           error: 'connect ECONNREFUSED 127.0.0.1:19999'
#           type: 'test'
#           ---
#     not ok 1 - outer group
#       ---
#       error: '1 subtest failed'
#       type: 'suite'
#       ---
_TAP_SUBTEST_RE = re.compile(r"^(\s*)# Subtest: (.+)$")
_TAP_NOT_OK_RE = re.compile(r"^(\s*)not ok \d+ - (.+)$")
# node ≥ 24 的 spec 失败行：`✖ 用例名 (0.37ms)`；报错详情在下一行的
# `Error: ...` / `AssertionError [ERR_...]: ...`。
_SPEC_FAIL_RE = re.compile(r"^\s*[✖×✕]\s+(.+?)\s*(?:\(\s*\d[\d.]*\s*m?s\s*\))?$")
_SPEC_ERR_RE = re.compile(r"^\s+(?:Error|AssertionError)\b[^\n]*?:\s*(.+)$")
_TAP_TYPE_RE = re.compile(r"^\s*type:\s*'?(\w+)'?\s*$")
_TAP_ERR_RE = re.compile(r"^(\s*)error:\s*(.*)$")
_TAP_BLOCK_MARKERS = ("|", "|-", "|+", ">", ">-", ">+")


def _tap_error_block(lines: list[str], i: int) -> tuple[str, bool]:
    """`not ok` 行之后的 YAML 块 ⇒ (报错详情, 是不是套件聚合行)。

    报错有两种写法：单行 `error: 'xxx'` 与块标量 `error: |-`（多行）。
    """
    detail = ""
    is_suite = False
    for j in range(i + 1, min(i + 60, len(lines))):
        ln = lines[j]
        if _TAP_NOT_OK_RE.match(ln) or _TAP_SUBTEST_RE.match(ln):
            break
        tm = _TAP_TYPE_RE.match(ln)
        if tm:
            is_suite = is_suite or tm.group(1) == "suite"
            continue
        em = _TAP_ERR_RE.match(ln)
        if em and not detail:
            val = em.group(2).strip()
            if val in _TAP_BLOCK_MARKERS:
                base = len(em.group(1))
                block: list[str] = []
                k = j + 1
                while k < len(lines):
                    nxt = lines[k]
                    if nxt.strip() in ("---", "..."):
                        break
                    if nxt.strip() and len(nxt) - len(nxt.lstrip()) <= base:
                        break
                    block.append(nxt.strip())
                    k += 1
                while block and not block[-1]:
                    block.pop()
                detail = " ".join(x for x in block if x)
            else:
                detail = val.strip("'\"")
    return detail, is_suite


def _failed_tests_detail(out: str) -> list[str]:
    """失败用例：全路径 **+ 紧随其后的 YAML 块里的 error 详情**。

    只看标题判不出"环境没就绪"—— 标题是用例名，报错细节在 `error:` 行
    （例：`14 UNAVAILABLE: ... connect ECONNREFUSED 127.0.0.1:19999`）。

    node --test 把 describe 里的用例**缩进**输出。旧实现只认行首的
    `not ok` ⇒ 嵌套用例一个都认不出来 ⇒ 只剩套件聚合行，报错文本被换成
    '1 subtest failed' ⇒ 环境错误被当成产品缺陷（假红）。现在按缩进栈
    重建全路径，并跳过 `type: 'suite'` 的聚合行。
    """
    res: list[str] = []
    lines = out.splitlines()
    stack: list[tuple[int, str]] = []       # (缩进, 名字)
    spec: dict[str, str] = {}               # node≥24：用例名 ⇒ 报错详情
    spec_order: list[str] = []
    for i, ln in enumerate(lines):
        sm = _TAP_SUBTEST_RE.match(ln)
        if sm:
            indent = len(sm.group(1))
            while stack and stack[-1][0] >= indent:
                stack.pop()
            stack.append((indent, sm.group(2).strip()))
            continue
        m = _TAP_NOT_OK_RE.match(ln)
        if not m:
            # node ≥ 24 的 spec 失败行：`✖ 用例名 (0.37ms)`，
            # 报错详情在紧随其后的 `Error: ...` 行。
            sm2 = _SPEC_FAIL_RE.match(ln)
            if sm2:
                title = _spec_case_name(sm2.group(1))
                if not title:
                    continue
                detail = ""
                for j in range(i + 1, min(i + 12, len(lines))):
                    em2 = _SPEC_ERR_RE.match(lines[j])
                    if em2:
                        detail = em2.group(1).strip()
                        break
                    if _SPEC_FAIL_RE.match(lines[j]):
                        break
                # 同一个用例名会出现两次：摘要行（没详情）+ 明细块（有详情）
                # ⇒ 合并，详情优先。少了这一步，环境错会被判成产品缺陷。
                if title not in spec:
                    spec_order.append(title)
                    spec[title] = detail
                elif detail and not spec[title]:
                    spec[title] = detail
            continue
        detail, is_suite = _tap_error_block(lines, i)
        if is_suite:
            continue                        # 套件聚合行：子用例已经报过了
        indent = len(m.group(1))
        title = m.group(2).strip()
        path = " > ".join([n for (ind, n) in stack if ind < indent] + [title])
        res.append(f"{path} | {detail}" if detail else path)
    for title in spec_order:
        d = spec[title]
        res.append(f"{title} | {d}" if d else title)
    return res


def coverage_globs(m: Module, inc: str) -> list[str]:
    """覆盖率 include 的 glob —— 按模块里**实际存在**的扩展名推导。

    之前写死 `**/*.ts` ⇒ JavaScript 项目（.js/.mjs）永远拿不到覆盖率。
    """
    exts = sorted({p.suffix for p in m.sources if p.suffix in CODE_EXT})
    if not exts:
        exts = [".ts"]
    return [f"{inc}/**/*{e}" for e in exts]


def coverage_flags(m: Module, inc: str, runner: str) -> list[str]:
    """按 runner 给覆盖率参数（include glob 按实际扩展名逐个给）。"""
    globs = coverage_globs(m, inc)
    if runner in ("node", "tsx", "nodejs"):
        return ["--experimental-test-coverage"] + \
            [f"--test-coverage-include={g}" for g in globs]
    if runner == "vitest":
        return ["--coverage"] + [f"--coverage.include={g}" for g in globs]
    if runner == "jest":
        return ["--coverage", "--collectCoverageFrom"] + globs
    return []


def run_itest_lane(m: Module, scripts: list[tuple[Path, str, str]],
                   timeout: int = 900
                   ) -> tuple[dict[str, dict], list[str], list[str], list[str]]:
    """跑仓库自己的真后端车道，并顺带取它的覆盖率。

    区分三件事（与「跑不起来 ≠ 不达标」同一条规矩）：
    - 用例全绿 ⇒ 通过
    - 用例真失败（断言没过）⇒ 阻塞
    - **环境没就绪**（连不上 Milvus/PG，车道根本没跑起来）⇒ skipped，
      不算产品缺陷
    """
    per_run: list[dict[str, dict]] = []
    failed: list[str] = []
    env_errors: list[str] = []
    notes: list[str] = []
    base = str(m.base.relative_to(m.workspace)) if m.workspace else m.path
    inc = coverage_flags(m, base, "node")
    total = len(scripts)
    for i, (ws, name, cmd) in enumerate(scripts, 1):
        if total > 1:
            print(f"  真后端车道 [{i}/{total}] {name} …", file=sys.stderr,
                  flush=True)
        code, out, _ = run_gate(ws, name, cmd, extra=inc, timeout=timeout)
        rows = _parse_cov_rows(out)
        if rows:
            per_run.append(rows)
        summ = _node_summary(out)
        if summ["tests"] == 0:
            summ = _pytest_summary(out)      # pytest / tox
        # TAP 的失败块（含 error 详情）优先；非 TAP 的 runner
        # （jest/vitest/mocha/pytest）退回按标记识别。
        fails = _failed_tests_detail(out) or _failed_tests(out)
        if summ["tests"] == 0:
            # 一个用例都没跑 ⇒ 车道被跳过或没起来
            env_errors.append(f"{name}: 车道没跑起来（0 个用例）")
            notes.append(f"{name}: — 车道没跑起来（0 个用例，环境没就绪）")
            continue
        if fails:
            env_like = [f for f in fails if _ENV_ERROR_RE.search(f)]
            if len(env_like) == len(fails):
                env_errors += [f"{name}: {f}" for f in env_like]
                notes.append(f"{name}: — 环境没就绪（{len(fails)} 个用例连不上"
                             f"Milvus/PG，不算产品缺陷）")
                continue
        failed += [f"{name}: {x}" for x in fails]
        notes.append(f"{name}: {'✓ 用例全绿' if code == 0 and not fails else '✗ 有失败'}"
                     f"（{summ['pass']}/{summ['tests']} 通过，退出码 {code}）")
    cov = _merge_coverage(per_run) if per_run else {}
    return cov, failed, notes, env_errors


def run_coverage(m: Module, timeout: int = 120,
                 include_itest: bool = False
                 ) -> tuple[dict[str, dict], list[str], list[str], str]:
    """真跑模块的测试，拿真实覆盖率。

    默认只跑**单元测试车道**（*.test.ts）。*.itest.ts 是"真后端"车道，
    要连 PG + 向量库，另算 —— 混进来会挂住。
    """
    tests = m.tests + (m.itests if include_itest else [])
    if not tests or not m.workspace:
        return {}, [], [], "没有找到该模块的测试文件"
    # include 的 glob 要相对**工作区根**（测试从 workspace 跑）——
    # 用仓库相对路径会永远匹配不到，per-file 覆盖率全丢
    inc = str(m.base.relative_to(m.workspace)) if m.workspace else m.path
    prefix, script_name = project_test_cmd(m)
    if not prefix:
        # 项目的 test 脚本是复合的，但认不出哪一段在跑测试 ⇒ 逐文件跑不了。
        # 诚实地说，别拿猜出来的命令去跑用户的仓库。
        return {}, [], [], ("项目的 test 命令里没认出测试 runner"
                            "（逐文件跑不了 —— 它的 test 脚本是复合的）")
    runner = prefix[0] if prefix else "node"
    cmd = list(prefix)
    cmd += coverage_flags(m, inc, runner)
    cmd_base = list(cmd)
    env = child_env()
    if include_itest:
        # itest 车道默认跳过（要 MEMORY_ITEST=1 + 本地 Milvus/PG）
        env["MEMORY_ITEST"] = "1"
    bin_dir = m.workspace / "node_modules" / ".bin"
    if bin_dir.is_dir():
        env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
    # 逐个测试文件跑：各自独立进程 ⇒ node 的覆盖率合并不竞争 ⇒ 数字确定。
    # 整包并发跑在用了 mock.module() 的项目里，合并会竞态（同样的命令能跑出
    # 7% 和 59% 两个覆盖率）—— 一个会随机变的数字不能用来判交付。
    from concurrent.futures import ThreadPoolExecutor, as_completed as _as_completed

    def one(t: Path) -> tuple[Path, str, str, int]:
        c = cmd_base + [str(t.relative_to(m.workspace))]
        try:
            r = subprocess.run(c, cwd=m.workspace, capture_output=True,
                               text=True, encoding="utf-8", timeout=timeout,
                               env=env)
        except subprocess.TimeoutExpired:
            return t, "", f"{t.name}: 测试跑超时（{timeout}s）", 124
        except FileNotFoundError as e:
            return t, "", f"{t.name}: 项目的测试命令跑不起来（{e.filename}）", 127
        except PermissionError as e:
            # macOS 沙箱里执行一个不存在的可执行文件抛的是 PermissionError，
            # 不是 FileNotFoundError —— 不接住就会以 traceback 结束。
            return t, "", f"{t.name}: 项目的测试命令跑不起来（{e.filename}）", 127
        except OSError as e:
            return t, "", f"{t.name}: 项目的测试命令跑不起来（{e}）", 127
        if os.environ.get("ATTEST_DEBUG_LANE"):
            import sys as _sys
            # 调试输出**也要脱敏** —— 它是测试进程的原始 stdout/stderr，
            # 而 stderr 会进报告文件（Action 的采集段收全部输出）。
            # `cmd=` 也要脱敏 —— 它是 `package.json` 里的命令，非 env 位置
            # 也可能带凭据（`node --test --token sk-live-…`）。
            print(f"[lane] cmd={redact.redact(' '.join(c))} "
                  f"cwd={m.workspace} rc={r.returncode}",
                  file=_sys.stderr)
            print(f"[lane] stdout={redact.redact(r.stdout[:1200])!r}",
                  file=_sys.stderr)
            print(f"[lane] stderr={redact.redact(r.stderr[:1200])!r}",
                  file=_sys.stderr)
        return t, r.stdout + r.stderr, "", r.returncode

    jobs = max(1, min(8, (os.cpu_count() or 2)))
    # **进度走 stderr**（2026-12-29）：大仓库上这一层是几十上百个测试文件，
    # 原来整个过程一个字都不印（lumen 实测 240 秒超时、零输出）。
    # 印的是「跑完几个 / 总共几个」而不是每个文件名 —— 并发的顺序不定，
    # 逐文件印会把日志搅成一团。
    results: list[tuple[Path, str, str, int]] = []
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futs = {pool.submit(one, t): i for i, t in enumerate(tests)}
        done: dict[int, tuple[Path, str, str, int]] = {}
        total = len(futs)
        for n, fut in enumerate(_as_completed(futs), 1):
            done[futs[fut]] = fut.result()
            if total > 1:
                print(f"  测试车道 {n}/{total}", file=sys.stderr, flush=True)
        results = [done[i] for i in range(total)]
    per_run: list[dict[str, dict]] = []
    failed: list[str] = []
    setup_errors: list[str] = []
    notes: list[str] = []
    for t, out, err, code in results:
        if err:
            notes.append(err)
            setup_errors.append(err)
            continue
        # 退出码 + 输出一起判：只靠 TAP 正则会漏掉 jest/vitest/mocha 的失败用例
        # ⇒ 假绿（这轮修的关键）。
        f_list, s_list = _classify_run(code, out, t.name)
        failed += [f"{t.name}: {x}" for x in f_list]
        setup_errors += s_list
        rows = _parse_cov_rows(out)
        if rows:
            per_run.append(rows)
    if not per_run:
        ran_any = any(not err for _, _, err, _ in results)
        if ran_any:
            return {}, failed, setup_errors, ("测试跑了，但没解析出覆盖率表"
                                             "（runner 可能不支持覆盖率参数）")
        return {}, failed, setup_errors, ("；".join(notes) or
                                          "没解析出覆盖率表（测试可能没跑起来）")
    cov = _merge_coverage(per_run)
    note = (f"逐个测试文件跑（{len(tests)} 个）后取覆盖并集 —— 整包并发跑时 "
            f"node 的覆盖率合并会竞态")
    if notes:
        note += "；" + "；".join(notes[:3])
    return cov, failed, setup_errors, note


# ---------------------------------------------------------------- 实测：故障注入车道
#
# 故障车道回答的是「故障下测试是否仍绿」，所以用仓库**自己的聚合测试命令**整条跑
# （一次跑全部测试），不做逐文件拆分 —— 逐文件拆分是为了覆盖率可复现（每文件独立
# 进程、node 的覆盖率合并不竞态），故障注入不需要覆盖率数字，成本从
# 「故障点数 × 测试文件数」降到「故障点数 + 1」。
#
# 归因严格按「基线绿 + 注入后红」判，**不看失败文本** —— 文本里的 ECONNREFUSED
# 之类只作辅助信息写进 detail（与 `_classify_run` 把「环境没就绪」与「用例真失败」
# 分开是同一条原则）。
#
# 补丁与规格全在临时目录里，跑完即删 —— attest 绝不往目标仓库里写补丁。


@dataclass
class FaultRun:
    """一个故障点注入跑完的结果。

    `rows_before` / `rows_after` 是**这个故障点自己那一遍**的前后行数（不是整条车道
    的）—— 5.5 要问的是「这次故障有没有比正常那一遍多留下东西」，按基线自己的增量
    归一（见 `run_fault_lane`）。
    """

    fault_id: str
    injected: bool
    green: bool
    asserted: bool
    unsupported_reason: str
    error_message: str
    detail: str
    rows_before: dict[str, int] | None = None
    rows_after: dict[str, int] | None = None


@dataclass
class FaultLaneResult:
    """整条故障车道的结果。"""

    baseline_green: bool
    baseline_detail: str
    runs: list[FaultRun] = field(default_factory=list)
    setup_error: str = ""
    #: 基线那一遍自己造成的净增量（基线后 − 基线前），按（表, 判定）复合键给。
    #: 5.5 拿它归一：测试套件自己会往表里写行，故障跑只要不比基线那一遍多留就通过。
    baseline_delta: dict[str, int] | None = None
    #: 基线不是「红」而是**超时**（退出码 124）—— 超时不是红基线，报告里必须分开说。
    baseline_timeout: bool = False


#: 注入没被观测到时必须说清的可能原因 —— 补丁在 worker 里没生效这件事补丁自己
#: 不知道，只有车道能表述（否则「没故障所以绿」会被当成真绿）。
_NO_INJECTION_REASONS = (
    "① 宿主可能用了补丁未拦截的客户端（例如 Node < 18 上的全局 fetch）；"
    "② 测试没触达这个 target（target 精确匹配，不匹配就不注入）；"
    "③ 补丁没被加载（NODE_OPTIONS / PYTHONPATH 没生效，或测试在补丁加载前就退出了）"
)


def _js_test_script(m: Module) -> str | None:
    """工作区 `package.json` 里声明的 `scripts.test`（没有就 None）。"""
    if not m.workspace:
        return None
    try:
        pkg = json.loads((m.workspace / "package.json").read_text(
            encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(pkg, dict):
        return None
    cmd = (pkg.get("scripts") or {}).get("test")
    return cmd.strip() if isinstance(cmd, str) and cmd.strip() else None


def aggregate_test_command(m: Module, root: Path) -> tuple[str, list[str]] | None:
    """仓库自己的**聚合**测试命令与附加参数；拿不到返回 `None`。

    整条命令一次跑全部测试 —— 与逐文件那条路（`project_test_cmd` + `run_coverage`）
    是两件事：那条拆文件是为了覆盖率可复现，故障注入要的是「故障下是否仍绿」。
    """
    cmd = _js_test_script(m)
    if cmd:
        return cmd, []
    # Python 仓：四种 pytest 配置都认（pyproject / pytest.ini / setup.cfg / tox.ini）。
    # 之前只认 pyproject.toml ⇒ 用 pytest.ini 或 setup.cfg 声明测试的仓库
    # 拿不到聚合测试命令 ⇒ 「找不到仓库自己的测试车道」（Culprit 实测）。
    # `python_test_cmd` 本来就认这四种（口径在那一处）—— 这里跟着它走。
    for name in ("pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini"):
        cfg = root / name
        if not cfg.is_file():
            continue
        txt = cfg.read_text(encoding="utf-8", errors="replace")
        # tox.ini 的 `[tox]` 段不一定是 pytest；tox 里出现 pytest 关键字才算。
        if name == "tox.ini" and "pytest" not in txt:
            continue
        exe, tests = python_test_cmd(m, root)
        if exe:
            return exe, list(tests)
    mk = root / "Makefile"
    if mk.is_file() and re.search(r"^test\s*:(?!=)",
                                  mk.read_text(encoding="utf-8",
                                               errors="replace"), re.M):
        return "make test", []
    return None


def _fault_lane_env(ws: Path, extra: dict[str, str] | None = None
                    ) -> dict[str, str]:
    """车道子进程环境：白名单 + 工作区自己的 `node_modules/.bin`（同 `run_gate`）。"""
    env = child_env(extra)
    bin_dir = ws / "node_modules" / ".bin"
    if bin_dir.is_dir():
        env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
    return env


def _node_options_without_code_loaders() -> str:
    """本进程的 `NODE_OPTIONS`，但**剥掉加载代码的参数**。

    2026-12-15 安全审查 P1-4：`NODE_OPTIONS` 里的 `--require <path>` /
    `--import <path>` / `--loader <module>` 是**可执行代码的入口** ——
    node 会把它们当模块加载。若它们从父进程一路传到目标仓库的测试进程，
    那个文件就在 CI 权限下被执行了。

    所以：**只保留不加载代码的运行时参数**（--max-old-space-size、
    --conditions 之类），加载代码的一律剥掉 —— 故障车道自己加的那个
    `--require <补丁>` 是唯一要加的。

    剥的时候按引号分段（`--require "路径 带 空格"` 里的空格不算分隔）。
    """
    raw = os.environ.get("NODE_OPTIONS", "").strip()
    if not raw:
        return ""
    try:
        import shlex
        parts = shlex.split(raw)
    except ValueError:
        return ""            # 引号不配对 ⇒ 整段丢掉，不猜
    kept: list[str] = []
    skip_next = False
    for p in parts:
        if skip_next:
            skip_next = False
            continue
        if p in ("--require", "--import", "--experimental-loader", "--loader"):
            skip_next = True     # 这些参数的值是要加载的文件/模块
            continue
        if p.startswith("--require=") or p.startswith("--import=") \
                or p.startswith("--loader=") \
                or p.startswith("--experimental-loader="):
            continue
        kept.append(p)
    return " ".join(kept)


def _fault_patch_env(ws: Path, tmp: Path, patch: Path, node_repo: bool,
                     extra: dict[str, str]) -> dict[str, str]:
    """装了补丁的车道环境（基线与每个注入跑**同一套加载方式**，只差规格与日志）。

    基线也走这里（`ATTEST_FAULT_SPEC=""`）—— 补丁没有规格时 early-return，是文档化的
    静默 no-op；不加载的话「补丁一加载就把宿主搞崩」只会让注入跑变红、基线保持绿，
    5.3 会把用户指向他们自己的应用。
    """
    env = _fault_lane_env(ws, extra)
    if node_repo:
        # **追加**而不是覆盖：宿主自己的 NODE_OPTIONS（例 --max-old-space-size）
        # 被丢掉就是改变宿主行为。
        #
        # 但**代码加载类参数不能继承**（2026-12-15 安全审查 P1-4）：
        # `NODE_OPTIONS=--require <任意路径>` 是**可执行代码的入口** ——
        # 继承它等于让目标仓库的每个 node 测试进程都加载那个文件
        # （以 CI 权限执行）。`proc_env` 已经不把 `NODE_OPTIONS` 透传给
        # 子进程了；这里从**本进程**取，只保留**不加载代码**的运行时参数
        # （--max-old-space-size 之类），`--require` / `--import` /
        # `--loader` 一律剥掉 —— 补丁自己的 `--require` 是唯一要加的。
        require = f'--require "{patch}"'
        old_opts = _node_options_without_code_loaders()
        env["NODE_OPTIONS"] = f"{old_opts} {require}" if old_opts else require
    else:
        old = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = (f"{tmp}{os.pathsep}{old}" if old else str(tmp))
    return env


def _kill_proc_group(proc, posix: bool) -> None:
    """杀掉被测命令的**整个进程组**（`/bin/sh` + node / vitest / pytest）。

    车道用 `start_new_session=True` 把命令移出了 readiness 自己的进程组 —— 所以
    **超时和中止**（终端 Ctrl-C 的 SIGINT 只发给前台进程组）都必须自己收掉整组，
    否则注入过的测试套件会留在后台跑，占着端口与日志文件。
    """
    if posix:
        import signal
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            return
        except OSError:
            pass
    try:
        proc.kill()
    except OSError:
        pass


def _run_aggregate(ws: Path, cmd: str, extra: list[str],
                   env: dict[str, str], timeout: int) -> tuple[int, str]:
    """整条聚合命令跑一遍 ⇒ (退出码, 输出)。

    复合脚本（`xo && node --test`）整条交给 shell —— 故障车道要的就是"整条跑"，
    拆开挑一段跑等于换了一条命令。

    **超时与中止都必须杀整个进程组**：只杀 `/bin/sh` 会把 node / vitest / pytest 留成
    孤儿 —— 这条车道本来就会造出「客户端没有超时」这种典型挂起，每个超时的故障点都可能
    留下一整套注入过的测试套件在后台跑，占着日志文件与 fixture 的端口，后续故障点会被
    干扰。`start_new_session=True` 之后连 Ctrl-C 都杀不到它们（SIGINT 只发给前台进程组），
    所以 `finally` 里无条件收一次。
    """
    import shlex
    posix = os.name == "posix"
    full = cmd + "".join(" " + shlex.quote(a) for a in extra)
    proc = None
    try:
        try:
            proc = subprocess.Popen(["/bin/sh", "-c", full], cwd=ws,
                                    stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT,
                                    text=True, encoding="utf-8", env=env,
                                    start_new_session=posix)
        except FileNotFoundError as e:
            return 127, f"聚合测试命令跑不起来（{e.filename}）"
        except (PermissionError, OSError) as e:
            # macOS 沙箱执行不存在的可执行文件抛 PermissionError。
            return 127, f"聚合测试命令跑不起来（{e.filename or e}）"
        try:
            out, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_proc_group(proc, posix)
            try:
                out, _ = proc.communicate(timeout=10)   # 收尸，顺带捞回已产出的输出
            except Exception:
                out = ""
            # 捞回来的输出要**带出去**：超时时用户最想看的就是已经跑出来的那些行。
            return 124, (out or "") + f"\n聚合测试命令超时（{timeout}s）"
        return proc.returncode, out or ""
    finally:
        # 中止路径（Ctrl-C 的 KeyboardInterrupt）走这里 —— 连「Popen 刚返回、还没进
        # communicate」那个窗口也算：进程还在跑就整组杀掉，异常照旧往上抛（finally 不吞）。
        if proc is not None:
            if proc.poll() is None:
                _kill_proc_group(proc, posix)
            try:
                proc.wait(timeout=5)      # 收尸：不收的话它会一直是本进程的僵尸
            except Exception:
                pass
            try:
                if proc.stdout is not None:
                    proc.stdout.close()
            except Exception:
                pass


def _fault_error_key(msg: str) -> tuple[str, str] | None:
    """报红 ⇒ (规则, 故障点 id)，用来给两边重叠的报红去重。

    `fault_section_errors` 与 `compile_spec` 有三条规则重叠（id 重复 / target 不合法 /
    期望行为为空），只是前缀与措辞不同 —— 不去重的话一行坏数据会出 2–3 条红。
    认不出规则的报红返回 `None`（不参与去重，原样保留）。
    """
    mm = re.search(r"故障点 (\S+?)：", msg)
    fid = mm.group(1) if mm else ""
    if "重复" in msg:
        return ("dup-id", fid)
    if "target" in msg:
        return ("target", fid)
    if "expect" in msg or "期望" in msg:
        return ("expect", fid)
    return None


def _fault_detail(baseline_green: bool, spec: fault_inject.FaultSpec,
                  flog: fault_inject.FaultLog, green: bool, out: str,
                  baseline_timeout: bool = False,
                  run_timeout: bool = False) -> str:
    """一个故障点的 detail：注入是否生效 + 归因结论 + 辅助信息。"""
    parts: list[str] = []
    if baseline_timeout:
        parts.append("基线超时（无注入时命令就没在预算内结束）⇒ 本次结果不可归因到这个故障点")
    elif not baseline_green:
        parts.append("基线已红（无注入时测试就没过）⇒ 本次结果不可归因到这个故障点")
    if flog.injected:
        parts.append(f"注入生效（{spec.kind} {spec.mode} → {spec.target}）")
    elif not flog.unsupported and not flog.errors:
        parts.append("未观测到注入事件（不能当作「没故障所以绿」）：观测日志里既没有 "
                     "injected，也没有 unsupported / error。可能原因："
                     + _NO_INJECTION_REASONS)
    if flog.unsupported:
        parts.append("补丁如实记了 unsupported（拦不到）："
                     + "；".join(sorted(flog.unsupported.values())))
    if flog.errors:
        parts.append("补丁报 error：" + "；".join(sorted(flog.errors.values())))
    if baseline_green:
        if run_timeout:
            parts.append("故障下测试超时（没在单次预算内结束 —— 挂住也是一种没扛住）")
        else:
            parts.append("故障下测试仍绿" if green else "故障下测试变红")
    fails = _failed_tests_detail(out) or _failed_tests(out)
    if fails:
        parts.append("失败用例（辅助信息，不作判定依据）：" + "；".join(fails[:3]))
    return "；".join(parts)


def _residual_where(residual: str) -> str | None:
    """残留判定 ⇒ SQL 的 WHERE 子句（`count` ⇒ 空串）；写法认不出返回 `None`。"""
    raw = (residual or "").strip()
    if raw.lower() == "count":
        return ""
    mm = _RESIDUAL_COLUMN_RE.match(raw)
    if not mm:
        return None
    col = '"' + mm.group(1).replace('"', '""') + '"'
    vals = ", ".join("'" + v.strip().replace("'", "''") + "'"
                     for v in mm.group(2).split(",") if v.strip())
    return f" WHERE {col} IN ({vals})" if vals else None


def _residual_key(table: str, residual: str) -> str:
    """（表, 残留判定）复合键。

    两个故障点可以声明**同一张表但不同的残留判定**（`F1 | orders | count` 与
    `F2 | orders | column:status=pending`）。按表名做键会让后一行把前一行挤掉 ——
    5.5 随后拿同一个数去描述两条声明，证据文本陈述了工具没测过的东西。
    """
    return f"{table}|{residual or 'count'}"


def _residual_rows(url: str, tables) -> dict[str, int] | None:
    """按残留判定逐表查行数 ⇒ {（表, 判定）复合键: 行数}；查不了返回 `None`（不猜）。

    `tables` 收 `{表名: 残留判定}` 或 `[(表名, 残留判定), …]` —— 后者能表达
    「同一张表、两种判定」，那正是两个故障点各自要被测到的情况。

    **按（表, 判定）给，不求和** —— 求和是有损的：表 A 多 2 行、表 B 少 2 行时和
    不变，`count` 残留判定会误判为通过（静默假绿）。任何一项查不了就整体 `None`：
    给一半的数会让人以为没漂。
    """
    if not url or not tables or not shutil.which("psql") or not pg_env(url):
        return None
    pairs = (sorted(dict(tables).items()) if isinstance(tables, dict)
             else sorted(set(tables)))
    out: dict[str, int] = {}
    for table, residual in pairs:
        # 查询与解析整体包住：psql 的输出解码失败（UnicodeDecodeError）之类的异常
        # 不许逃出车道 —— 查不了就是 `None`，不是把调用方炸掉。
        try:
            where = _residual_where(residual or "count")
            if where is None:
                return None
            name = '"' + table.replace('"', '""') + '"'
            rows = _psql(url, f"SELECT count(*) FROM {name}{where};")
            if not rows:
                return None
            out[_residual_key(table, residual)] = int(rows[0].strip())
        except Exception:
            return None
    return out


def run_fault_lane(m: Module, root: Path, specs: list[fault_inject.FaultSpec],
                   timeout: int = 600,
                   plan: Plan | None = None,
                   tables=None,
                   db_env_var: str = "DATABASE_URL") -> FaultLaneResult:
    """跑一遍无注入基线，再逐个故障点各注入一次（一次只注入一个）。

    `specs` 是要注入的故障点；给了 `plan` 就额外按计划核对故障策略节
    （`fault_section_errors` + `compile_spec`，重叠的报红去重），报红非空时直接返回
    `setup_error` —— 只走 `parse_fault_rows` 会把「表格中断、后面的行没解析」重新
    变成不可见。`specs` 为空时用计划编译出来的规格。**这道闸门在基线之前**：一份有
    报红的计划不该白跑一整遍测试。

    `tables`（`{表名: 残留判定}` 或 `[(表名, 残留判定), …]`）给了就在基线之前、基线
    之后与每个故障点跑完之后各查一次行数，**按（表, 判定）给**（复合键，不求和 ——
    求和会把「A 多 2 行、B 少 2 行」藏掉；同一个表名配两种判定时也各自测一次）；连接
    串取**测试车道自己的**环境变量 `db_env_var`（`--database-url` 是给 psql 查 schema
    用的，可能是另一个库）。

    **每个 `FaultRun` 拿的是「自己那一遍之前 / 之后」的行数**，外加整条车道的
    `baseline_delta`（基线后 − 基线前）。5.5 判的是
    `(本故障点后 − 本故障点前) <= baseline_delta`：**测试套件自己会往表里写行**，那些
    行不是故障留下的；只比「注入前 vs 注入后」会让所有套件会写的表恒判阻塞。
    """
    import tempfile
    got = aggregate_test_command(m, root)
    if got is None:
        return FaultLaneResult(False, "", [], "拿不到仓库自己的聚合测试命令"
                               "（package.json 没有 scripts.test；Python 仓既没有 "
                               "pytest 配置也没有 Makefile 的 test 目标）")
    base_cmd, extra = got
    ws = m.workspace or root

    if plan is not None:
        section_errs = fault_section_errors(plan)
        plan_specs, compile_errs = fault_inject.compile_spec(
            [asdict(r) for r in parse_fault_rows(plan)])
        keys = {k for k in (_fault_error_key(e) for e in section_errs) if k}
        merged = section_errs + [e for e in compile_errs
                                 if _fault_error_key(e) not in keys]
        if merged:
            # 基线都没跑：报红的计划不该烧掉一整遍测试。
            return FaultLaneResult(False, "", [], "；".join(merged))
        specs = specs or plan_specs

    node_repo = _js_test_script(m) is not None
    with tempfile.TemporaryDirectory(prefix="attest-fault-") as td:
        tmp = Path(td)
        patch = tmp / (fault_inject.NODE_PATCH_NAME if node_repo
                       else "sitecustomize.py")
        src = (fault_inject.node_patch_path() if node_repo
               else fault_inject.python_patch_path())
        if not src.is_file():
            return FaultLaneResult(False, "", [],
                                   f"找不到注入补丁：{src}")
        # 补丁拷进临时目录 —— attest 绝不往目标仓库里写补丁。
        shutil.copyfile(src, patch)

        env0 = _fault_lane_env(ws)
        url = env0.get(db_env_var, "")
        rows0 = _residual_rows(url, tables) if tables else None

        # 基线：**也加载补丁**，但 `ATTEST_FAULT_SPEC=""` 且不给日志路径 —— 补丁在
        # 没有规格时 early-return，是文档化的静默 no-op。不加载的话「补丁一加载就把
        # 宿主搞崩」这类 bug 只会让每个注入跑变红、基线保持绿，5.3 会把用户指向自己
        # 的应用（那正是规格点名的反目标）。
        code, out = _run_aggregate(
            ws, base_cmd, extra,
            _fault_patch_env(ws, tmp, patch, node_repo,
                             {fault_inject.ENV_SPEC: ""}),
            timeout)
        baseline_green = code == 0
        baseline_timeout = code == 124
        fails = _failed_tests_detail(out) or _failed_tests(out)
        if baseline_timeout:
            baseline_detail = (f"基线超时：`{base_cmd}` 超过 {timeout}s 没结束"
                               f"（超时不是红基线；捞回的输出："
                               f"{' '.join(out.split())[-200:]}）")
        else:
            baseline_detail = f"基线（无注入）：`{base_cmd}` 退出码 {code}"
            if fails:
                baseline_detail += "；失败用例：" + "；".join(fails[:3])
            elif not baseline_green and out.strip():
                baseline_detail += "；" + " ".join(out.split())[-200:]

        rows1 = _residual_rows(url, tables) if tables else None
        baseline_delta = ({k: rows1[k] - rows0[k] for k in rows1}
                          if rows0 is not None and rows1 is not None
                          and set(rows0) == set(rows1) else None)

        if not specs:
            return FaultLaneResult(baseline_green, baseline_detail, [],
                                   "没有可注入的故障点",
                                   baseline_delta=baseline_delta,
                                   baseline_timeout=baseline_timeout)

        runs: list[FaultRun] = []
        prev = rows1
        for i, spec in enumerate(specs):
            log = tmp / f"fault-{i}.log"
            env = _fault_patch_env(ws, tmp, patch, node_repo, {
                fault_inject.ENV_SPEC: fault_inject.dump_spec([spec]),
                fault_inject.ENV_LOG: str(log),
            })
            code, out = _run_aggregate(ws, base_cmd, extra, env, timeout)
            flog = fault_inject.parse_log(log)
            green = code == 0
            after = _residual_rows(url, tables) if tables else None
            runs.append(FaultRun(
                fault_id=spec.id,
                injected=spec.id in flog.injected,
                green=green,
                asserted=spec.id in flog.asserted,
                unsupported_reason=flog.unsupported.get(spec.id, ""),
                error_message=(flog.errors.get(spec.id)
                               or flog.errors.get("", "")),
                detail=_fault_detail(baseline_green, spec, flog, green, out,
                                     baseline_timeout, code == 124),
                # 每个 run 一份拷贝 —— 共享同一个 dict 的话，改一个 run 的映射会改到全部。
                # 「之前」是**自己那一遍之前**（第一个故障点是基线后的状态）。
                rows_before=(dict(prev) if prev is not None else None),
                rows_after=after,
            ))
            prev = after
    return FaultLaneResult(baseline_green, baseline_detail, runs,
                           baseline_delta=baseline_delta,
                           baseline_timeout=baseline_timeout)


# ---------------------------------------------------------------- 健壮性判据（规格 §5）

#: 这两条静态判据的证据**不截断** —— 它们可能列几十个块，截到 6 条等于把缺口藏起来。
UNTRUNCATED_EVIDENCE_KEYS = frozenset({
    "error_paths_unexercised", "error_handling_unobservable"})

#: 报告必须标注的注入方式（规格 §8.3）：进程内拦截注入的是**假故障**，与真实断网不等价。
INJECTION_METHOD_NOTE = "进程内拦截（假故障，与真实断网/停容器不等价）"

#: 块里出现这些词 ⇒ 按「处理写入 / 状态变更 / 鉴权判定」的高危档排前面（规格 §5.1）。
#: 关键词识别，不是语义判定 —— 报告里只作排序与计数线索。词尾要词边界（`statement`
#: 不算 `state`），词首不要求（`_rollback` 这种私有命名也要认）。
_HIGH_RISK_BLOCK_RE = re.compile(
    r"(insert|update|delete|upsert|write|save|commit|rollback|"
    r"status|state|transition|token|auth|permission|credential|"
    r"grant|revoke|login|session)\b", re.I)


def _cov_path_match(key: str, rel: str) -> bool:
    """覆盖率表的键与源码相对路径是不是同一个文件（整段后缀对齐）。

    node 的覆盖率表给的是**文件名**（`calc.ts`），pytest-cov 给的是相对路径
    （`src/pkg/mod.py`）—— 两边都要能对上。
    """
    if key == rel:
        return True
    return rel.endswith("/" + key) or key.endswith("/" + rel)


def _uncovered_of(cov: dict, rel: str, files: list[str]) -> set[int] | None:
    """该文件的未覆盖行；**拿不到就是 None**（不得当成「没有未覆盖行」）。

    覆盖率键必须**唯一**对上 `files` 里的一个源文件：`src/a/app.py` 与
    `lib/app.py` 共用一个 `app.py` 键时，只命中一条也会让 `len(hits) == 1`
    成立 —— 拿其中一个的未覆盖行去判另一个的块，等于把缺口告警静默丢掉。

    **两种「拿不到」要分得清**（2026-12-20）：
    · **文件根本不在覆盖率表里** ⇒ 那个文件压根没被覆盖率闸测到
      （node 只报告被测试真正加载过的文件）⇒ 这是**覆盖缺口**，要说出来；
    · 文件在表里但没有 `uncovered` 键 ⇒ 覆盖率数据形状不对（老版 node
      不输出未覆盖行）⇒ 这是**工具能力不足**。

    两种都返回 None（调用方不得当成「没有未覆盖行」），但**理由不同** ⇒
    由调用方按需要区分。
    """
    keys = [k for k in cov if k != "__all__" and _cov_path_match(k, rel)]
    if len(keys) != 1:
        return None
    key = keys[0]
    if sum(1 for f in files if _cov_path_match(key, f)) != 1:
        return None                    # 键在源文件之间有歧义 ⇒ 判不了
    rec = cov[key]
    if "uncovered" not in rec:
        return None
    return set(rec["uncovered"])


def _file_in_coverage_table(cov: dict, rel: str) -> bool:
    """这个文件在覆盖率表里吗（有没有被覆盖率闸测到）。"""
    return any(k != "__all__" and _cov_path_match(k, rel) for k in cov)


def _block_text(root: Path, b) -> str:
    try:
        lines = (root / b.file).read_text(encoding="utf-8",
                                          errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(lines[max(0, b.start_line - 1):b.end_line])


def check_error_blocks(m: Module, root: Path,
                       cov: dict | None = None,
                       itest_cov: dict | None = None,
                       *, prefer: str = "auto") -> tuple[Check, Check]:
    """5.1 + 5.2 两条静态判据 —— 一次抽取，两条结论。

    两条的 `status` 只可能是 `warn` 或 `untested`，**永不 fail**：现有返回 fail 的
    静态判据都是「两边对不上」的契约违反；「错误路径没被测到」是覆盖缺口，判 fail
    会让几乎所有仓库立刻红灯（规格 §5.1）。
    """
    k1, t1 = "error_paths_unexercised", "错误路径从未被测试触达"
    k2, t2 = "error_handling_unobservable", "错误处理缺可观测性"
    files = module_source_files(m.root, [m.path])
    an = extract_error_blocks(root, files, prefer=prefer)
    if an.level != "L3":
        why = (f"推导等级 {an.level}（{an.note}）—— 块范围不可信，"
               f"判未实测、不报位置（缺能力绝不静默报绿）")
        return (Check(k1, t1, "untested", why, evidence_kind="untested"),
                Check(k2, t2, "untested", why, evidence_kind="untested"))
    if not an.blocks:
        why = f"源码里没有识别出错误处理块（{an.note}）⇒ 没有可判的对象"
        return (Check(k1, t1, "untested", why, evidence_kind="untested"),
                Check(k2, t2, "untested", why, evidence_kind="untested"))

    merged = _merge_lane_coverage(cov or {}, itest_cov)
    unexercised: list = []
    no_data: list = []
    not_measured: list = []          # 文件压根没被覆盖率闸测到（覆盖缺口）
    for b in an.blocks:
        unc = _uncovered_of(merged, b.file, files)
        if unc is None:
            if _file_in_coverage_table(merged, b.file):
                no_data.append(b)      # 在表里但没有 uncovered 键 ⇒ 工具能力不足
            else:
                not_measured.append(b)  # 不在表里 ⇒ 这个文件没被覆盖率闸测到
            continue
        if set(range(b.start_line, b.end_line + 1)) <= unc:
            unexercised.append(b)
    high_risk = [b for b in unexercised
                 if _HIGH_RISK_BLOCK_RE.search(_block_text(root, b))]
    unexercised.sort(key=lambda b: (b not in high_risk, b.file, b.start_line))
    ev1 = [f"{b.file}:{b.start_line}-{b.end_line} {b.kind} {b.detail}"
           for b in unexercised]

    if no_data or not_measured:
        parts = []
        if not_measured:
            files_nm = sorted({b.file for b in not_measured})
            parts.append(
                f"{len(not_measured)}/{len(an.blocks)} 个错误处理块所在文件"
                f"**没被覆盖率闸测到**（{len(files_nm)} 个文件不在覆盖率表里 —— "
                f"node 只报告被测试真正加载过的文件）"
                + ("：" + "、".join(files_nm[:3]) if files_nm else ""))
        if no_data:
            parts.append(
                f"另 {len(no_data)} 个块所在文件在覆盖率表里但没有未覆盖行数据"
                "（老版 node 不输出未覆盖行）")
        c1 = Check(k1, t1, "untested",
                   "；".join(parts)
                   + f" ⇒ 判不了，不得当成「都触达了」；"
                   f"另 {len(unexercised)} 个块确定从未被触达",
                   ev1,
                   "给这些文件补行级覆盖率（node --experimental-test-coverage / "
                   "pytest-cov）后重跑",
                   evidence_kind="untested")
    elif unexercised:
        c1 = Check(k1, t1, "warn",
                   f"{len(unexercised)}/{len(an.blocks)} 个错误处理块从未被任何测试触达"
                   f"（行级覆盖率实测；其中 {len(high_risk)} 个涉及写入/状态变更/鉴权，"
                   f"已排在前面）",
                   ev1,
                   "写一个能触发该路径的用例，或在计划里声明豁免",
                   evidence_kind="static")
    else:
        c1 = Check(k1, t1, "warn",
                   f"{len(an.blocks)} 个错误处理块都被测试触达"
                   f"（静态信号，不单独支撑「通过」）",
                   evidence_kind="static")

    unobservable = [b for b in an.blocks if not b.observable]
    unobs_unex = [b for b in unobservable if b in unexercised]
    if unobservable:
        c2 = Check(k2, t2, "warn",
                   f"{len(unobservable)}/{len(an.blocks)} 个错误处理块没有可观测性"
                   f"（块里没有 log/warn/error/report/emit/track/metric/span 调用）；"
                   f"其中 {len(unobs_unex)} 个从未被测试触达"
                   f"（只统计拿得到行级覆盖率的块）",
                   [f"{b.file}:{b.start_line}-{b.end_line} {b.kind} {b.detail}"
                    for b in unobservable],
                   "补日志或错误上报，或在计划里声明豁免",
                   evidence_kind="static")
    else:
        c2 = Check(k2, t2, "warn",
                   f"{len(an.blocks)} 个错误处理块都有可观测性"
                   f"（静态信号，不单独支撑「通过」）",
                   evidence_kind="static")
    return c1, c2


def _fault_run_verdict(run: FaultRun) -> str:
    """一个故障点的归因（规格 §5.3 的判定表）—— 返回 `tolerated`/`blocking`/`unsupported`。

    **归因只按「基线绿 + 注入后红」判，不看失败文本**：`FaultRun.detail` 里的
    `ECONNREFUSED` 之类只作辅助信息。
    """
    if run.error_message:
        return "blocking"           # 补丁自身出错（规格 §6.2）
    if run.injected:
        return "tolerated" if run.green else "blocking"
    if run.unsupported_reason:
        return "unsupported"        # 该依赖不被拦截 —— 工具能力边界
    # 规格有、却既无 injected 也无 unsupported 也无 error ⇒ 阻塞项：
    # 工具坏了或测试没走到那个依赖（规格 §8.2 的关键区分）。
    return "blocking"


def _fault_not_measured(key: str, title: str, why: str) -> Check:
    return Check(key, title, "untested", why, evidence_kind="untested")


#: 没有故障策略节时三条实测判据共用的原因。`--fault-lane` 不带 `--plan` 也是这条路
#: —— 那时车道根本不跑，真实原因是「没给计划」，不是「计划里没这一节」。
_NO_FAULT_SECTION_WHY = (
    "计划里没有「故障策略」节 ⇒ 没有声明要注入的故障点"
    "（若加了 --fault-lane 却没传 --plan，故障车道不会跑：--fault-lane 必须配合 --plan）")


def _lane_baseline_why(lane: FaultLaneResult) -> str:
    """基线不可用时，三条实测判据共用的原因 —— 超时与红必须分开说。"""
    if lane.baseline_timeout:
        return (f"基线超时（{lane.baseline_detail}）⇒ 注入后的结果无法归因到故障点；"
                f"超时不是红基线，是聚合测试命令没在单次预算内结束")
    return (f"基线（无注入）已红 ⇒ 注入后的结果无法归因到故障点"
            f"（{lane.baseline_detail}）；「测试全绿」那条已另行阻塞")


def check_fault_tolerated(lane: FaultLaneResult | None, *,
                          section: bool) -> Check:
    """5.3 依赖故障可容忍 —— 实测，按基线归因。"""
    key, title = "fault_tolerated", "依赖故障可容忍"
    if not section:
        return _fault_not_measured(key, title, _NO_FAULT_SECTION_WHY)
    if lane is None:
        return _fault_not_measured(
            key, title,
            "没跑聚合故障车道（--fault-lane 才跑：基线一遍 + 每个故障点各一遍全量测试）")
    if lane.setup_error:
        # R29：计划诊断闸门在基线**之前** —— 有报红的计划不跑基线，于是
        # `baseline_green` 恒为 False、`baseline_detail` 为空串。必须先看
        # `setup_error`，否则会把「没跑」误读成「基线红」而报出一条站不住的阻塞项。
        return _fault_not_measured(
            key, title,
            f"故障车道没跑起来（{lane.setup_error}）⇒ 没有可归因的结果")
    if not lane.baseline_green:
        return _fault_not_measured(key, title, _lane_baseline_why(lane))
    if not lane.runs:
        return _fault_not_measured(key, title, "故障车道没有产出任何故障点结果")

    verdicts = {r.fault_id: _fault_run_verdict(r) for r in lane.runs}
    blocking = [r for r in lane.runs if verdicts[r.fault_id] == "blocking"]
    tolerated = [r for r in lane.runs if verdicts[r.fault_id] == "tolerated"]
    unsupported = [r for r in lane.runs if verdicts[r.fault_id] == "unsupported"]
    # 阻塞的排前面，其余照样列出 —— 报红时别把被容忍的故障点藏起来。
    ev = [f"{r.fault_id}：{r.detail}" for r in blocking] + \
         [f"{r.fault_id}：{r.detail}" for r in lane.runs if r not in blocking]
    if blocking:
        return Check(key, title, "fail",
                     f"{len(blocking)}/{len(lane.runs)} 个故障点不可容忍或没注入成功"
                     f"（归因按「基线绿 + 注入后红」判，不看失败文本）",
                     ev,
                     "注入后变红的：修代码让降级行为符合计划声明；"
                     "没注入成功的：修规格的 target 或注入器配置",
                     evidence_kind="executed")
    if unsupported:
        ids = "、".join(r.fault_id for r in unsupported)
        if tolerated:
            # R33：unsupported 意味着那几个故障点**根本没被测**，而这条判据叫
            # 「依赖故障可容忍」—— 部分没测就报 pass 是过度报绿，与「未实测不等于
            # 通过」冲突。降成 warn：与 5.4「容忍但无断言」同档，不阻塞但明说。
            return Check(key, title, "warn",
                         f"{len(tolerated)}/{len(lane.runs)} 个故障点注入后测试仍绿，"
                         f"但有 {len(unsupported)} 个故障点没被注入（{ids}）"
                         f"⇒ 有一部分根本没测到，不能报通过",
                         ev,
                         "给没被注入的故障点换用补丁拦得住的 target，"
                         "或确认该依赖本就不在第一期拦截范围内",
                         evidence_kind="executed")
        return Check(key, title, "untested",
                     f"{len(unsupported)} 个故障点该依赖不被拦截（{ids}；"
                     f"补丁如实记了 unsupported —— 工具能力边界，不是产品缺陷）",
                     ev, evidence_kind="untested")
    return Check(key, title, "pass",
                 f"{len(tolerated)}/{len(lane.runs)} 个故障点注入后测试仍绿"
                 f"（全部声明的故障点都被注入且容忍）",
                 ev, evidence_kind="executed")


def check_fault_asserted(lane: FaultLaneResult | None,
                         rows: list[FaultRow], *, section: bool) -> Check:
    """5.4 故障行为有断言 —— 实测，只对计划里声明「需要断言」的故障点生效。"""
    key, title = "fault_asserted", "故障行为有断言"
    if not section:
        return _fault_not_measured(key, title, _NO_FAULT_SECTION_WHY)
    if lane is None:
        return _fault_not_measured(
            key, title,
            "没跑聚合故障车道（--fault-lane 才跑：基线一遍 + 每个故障点各一遍全量测试）")
    if lane.setup_error:
        return _fault_not_measured(
            key, title, f"故障车道没跑起来（{lane.setup_error}）⇒ 没有可判的结果")
    if not lane.baseline_green:
        return _fault_not_measured(key, title, _lane_baseline_why(lane) + " ⇒ 断言无从判")
    need = {r.id for r in rows if r.need_assert}
    runs = [r for r in lane.runs if r.fault_id in need]
    if not runs:
        return _fault_not_measured(
            key, title, "计划里没有故障点声明「需要断言」⇒ 本判据对它们不生效")
    injected = [r for r in runs if r.injected]
    if not injected:
        return _fault_not_measured(
            key, title,
            f"声明了需要断言的 {len(runs)} 个故障点都没注入成功"
            f"（见「依赖故障可容忍」）")
    missing = [r for r in injected if r.green and not r.asserted]
    if missing:
        return Check(key, title, "warn",
                     f"{len(missing)}/{len(injected)} 个被容忍的故障点没有断言标记"
                     f"（没崩但也没被验证）",
                     [f"{r.fault_id}：{r.detail}" for r in missing],
                     "在用例里加断言入口调用：Node 用 "
                     "globalThis.__attest_assert_fault('F1')，"
                     "Python 用 builtins.__attest_assert_fault('F1')",
                     evidence_kind="executed")
    asserted = [r for r in injected if r.asserted]
    if asserted:
        return Check(key, title, "pass",
                     f"{len(asserted)}/{len(injected)} 个注入成功的故障点有断言标记",
                     evidence_kind="executed")
    return _fault_not_measured(
        key, title,
        f"{len(injected)} 个注入成功的故障点注入后测试变红（断言无从判；"
        f"「依赖故障可容忍」已另行阻塞）")


def check_no_half_state(lane: FaultLaneResult | None, rows: list[FaultRow], *,
                        section: bool,
                        db_env_var: str = "DATABASE_URL") -> Check:
    """5.5 故障后无半成品状态 —— 实测，只查计划声明的那张表。

    库连接取**测试车道自己的**环境变量 `db_env_var`（`--database-url` 是给 psql 查
    schema 用的，可能是另一个库；查错库等于查了个空表）。
    """
    key, title = "no_half_state", "故障后无半成品状态"
    if not section:
        return _fault_not_measured(key, title, _NO_FAULT_SECTION_WHY)
    declared = [r for r in rows if r.table and r.residual]
    if not declared:
        return _fault_not_measured(
            key, title,
            "计划里没有故障点声明「检查状态表 + 残留判定」⇒ 本判据不适用"
            "（非数据库类故障不适用）")
    if lane is None:
        return _fault_not_measured(
            key, title,
            "没跑聚合故障车道（--fault-lane 才跑：基线一遍 + 每个故障点各一遍全量测试）")
    if lane.setup_error:
        return _fault_not_measured(
            key, title, f"故障车道没跑起来（{lane.setup_error}）⇒ 没有可判的结果")
    if not lane.baseline_green:
        return _fault_not_measured(key, title, _lane_baseline_why(lane) + " ⇒ 无从判残留")

    db_note = f"查的是测试车道环境变量 {db_env_var} 指向的库"
    bad: list[str] = []
    ok: list[str] = []
    unknown: list[str] = []
    delta = lane.baseline_delta
    for row in declared:
        run = next((r for r in lane.runs if r.fault_id == row.id), None)
        if run is None or not run.injected:
            unknown.append(f"{row.id}：故障没注入成功 ⇒ 没有「故障后」状态可查")
            continue
        before, after = run.rows_before, run.rows_after
        # 按（表, 判定）读 —— 同一张表被两个故障点用不同判定声明时，两次测量都要留住。
        # 变量名不能叫 `key`：上面 `key, title = "no_half_state", …` 会被它盖掉。
        rkey = _residual_key(row.table, row.residual)
        if (before is None or after is None or delta is None
                or rkey not in before or rkey not in after or rkey not in delta):
            unknown.append(f"{row.id}：表 {row.table} 的行数查不到（{db_note}；"
                           f"没连上库、没装 psql 或表不存在）")
            continue
        b, a, d = before[rkey], after[rkey], delta[rkey]
        # 按**基线自己的增量**归一：测试套件的正常路径会往表里写行（一个正常的登录
        # 测试就写一条 refresh token），只比「注入前 vs 注入后」会让所有套件会写的表
        # 恒判阻塞、而用户无法修复。故障跑只要不比基线那一遍多留就通过；多留一行就是
        # 真的半成品。两种残留判定同口径（R32）。
        good = (a - b) <= d
        net = f"（本故障点净增 {a - b}，基线一遍净增 {d}）"
        if row.residual.strip().lower() == "count":
            why = f"{row.table} 行数 {b} → {a}" + net + (
                "" if good else "（超出基线增量 ⇒ 留下了半成品行）")
        else:
            why = (f"{row.table} 命中残留判定 {row.residual!r} 的行数 {b} → {a}"
                   + net + ("" if good else "（超出基线增量 ⇒ 故障后出现了新的中间态）"))
        (ok if good else bad).append(f"{row.id}：{why}")
    if bad:
        return Check(key, title, "fail",
                     f"{len(bad)}/{len(declared)} 个故障点留下了半成品状态（{db_note}）",
                     # 判错的排前面，判对与判不了的照样列出 —— 每个故障点的证据都要
                     # 说清它自己量的是什么，报红时别把别的点藏起来。
                     bad + ok + unknown, "修事务边界或加幂等",
                     evidence_kind="executed")
    if ok and not unknown:
        return Check(key, title, "pass",
                     f"{len(ok)} 个故障点按声明的残留判定都没留下半成品状态"
                     f"（{db_note}）", ok, evidence_kind="executed")
    return Check(key, title, "untested",
                 f"{len(unknown)}/{len(declared)} 个故障点判不了（{db_note}）",
                 unknown + ok, evidence_kind="untested")


def _fault_report_section(lane: FaultLaneResult | None) -> None:
    """「故障注入」子块 —— 逐个故障点一行（规格 §8.1 / §8.3）。

    每行都标注入方式：进程内拦截注入的是假故障，读者要能自己判断证据强度。
    子块标题写明「一次只注入一个」—— 多点同时注入的因果无法区分。
    """
    if lane is None or not lane.runs:
        return
    print("── 故障注入（一次只注入一个故障点） " + "─" * 14)
    # `baseline_detail` 自己就以「基线（无注入）：」开头（run_fault_lane 构造的）——
    # 这里不能再前置一次，否则真实输出是「基线（无注入）：基线（无注入）：…」。
    #
    # **这里也要脱敏** —— `baseline_detail` 内嵌了原始失败文本（`run_fault_lane`
    # 把失败用例拼进去），而故障车道是一等公民模式（SKILL.md / commands.md 都
    # 写了）⇒ 它的报告就是用户会贴进 PR 的那份。审计员抓到的就是这个口子：
    # 同一份凭据在 `Check.evidence` 里是 `<redacted:api-key>`，在这个子块里
    # 却是明文。
    print(f"  {redact.redact(lane.baseline_detail)}")
    for r in lane.runs:
        print(f"  · {r.fault_id} — 注入：{'生效' if r.injected else '未生效'}"
              f"｜测试：{'仍绿' if r.green else '变红'}"
              f"｜断言标记：{'有' if r.asserted else '无'}"
              f"｜注入方式：{INJECTION_METHOD_NOTE}")
        if r.unsupported_reason:
            print(f"      unsupported：{redact.redact(r.unsupported_reason)}")
        if r.error_message:
            print(f"      补丁 error：{redact.redact(r.error_message)}")
    print()


# ---------------------------------------------------------------- 实测：PG 表结构

# psql 认的环境变量 —— 连接串解析成这些，口令不落 argv。
_PG_ENV_KEYS = ("PGHOST", "PGPORT", "PGUSER", "PGPASSWORD", "PGDATABASE",
                "PGSSLMODE")


def pg_env(url: str) -> dict[str, str]:
    """连接串 → `PG*` 环境变量（口令不落 argv、不进日志）。

    之前是把整条连接串当 argv 传给 psql ⇒ 含口令的连接串出现在进程表，
    本机其他用户可见。解析不出来就返回空 ⇒ 查不到表结构，而不是把口令
    塞进命令行。
    """
    if url:
        from urllib.parse import parse_qsl, unquote, urlparse
        try:
            u = urlparse(url)
        except ValueError:
            return {}
        if not u.scheme or not u.hostname:
            return {}
        env = {"PGHOST": u.hostname}
        if u.port:
            env["PGPORT"] = str(u.port)
        if u.username:
            env["PGUSER"] = unquote(u.username)
        if u.password:
            env["PGPASSWORD"] = unquote(u.password)
        db = (u.path or "").lstrip("/")
        if db:
            env["PGDATABASE"] = db
        qs = dict(parse_qsl(u.query or "")) if u.query else {}
        if qs.get("sslmode"):
            env["PGSSLMODE"] = qs["sslmode"]
        return env
    # 没给连接串 ⇒ 用环境里已有的 PG* 变量（同样不进 argv）
    return {k: v for k, v in os.environ.items() if k in _PG_ENV_KEYS}


def _psql(url: str, sql: str) -> list[str]:
    env = pg_env(url)
    if not env:
        return []
    try:
        r = subprocess.run(
            ["psql", "-t", "-A", "-F", "\x1f", "-c", sql],
            capture_output=True, text=True, encoding="utf-8", timeout=30,
            env=child_env(env))
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return []
    if r.returncode != 0:
        return []
    return [ln for ln in r.stdout.splitlines() if ln.strip()]


def query_schema(m: Module, url: str) -> dict[str, dict]:
    """从 PG catalog 查真实的表结构事实。"""
    if not m.tables or not shutil.which("psql") or not pg_env(url):
        return {}
    facts: dict[str, dict] = {}
    for tbl in m.tables:
        t = tbl.replace("'", "''")
        facts[tbl] = {
            "columns": _psql(url,
                "SELECT column_name, is_nullable, data_type, "
                "coalesce(column_default,'') FROM information_schema.columns "
                "WHERE table_schema='public' AND table_name='%s' "
                "ORDER BY ordinal_position;" % t),
            "indexes": _psql(url,
                "SELECT indexdef FROM pg_indexes WHERE schemaname='public' "
                "AND tablename='%s';" % t),
            "policies": _psql(url,
                "SELECT polname FROM pg_policies WHERE schemaname='public' "
                "AND tablename='%s';" % t),
            "rls": _psql(url,
                "SELECT c.relrowsecurity, c.relforcerowsecurity FROM pg_class c "
                "JOIN pg_namespace n ON n.oid=c.relnamespace "
                "WHERE n.nspname='public' AND c.relname='%s';" % t),
        }
    return facts


# ---------------------------------------------------------------- 检查


def split_env_cmd(cmd: str) -> tuple[dict[str, str], list[str]]:
    """拆 `A=1 B=2 runner args...` ⇒ (env 覆盖, argv)。

    仓库脚本常把环境变量写在命令前面（`MEMORY_ITEST=1 tsx --test ...`），
    用 shlex + 列表执行时必须自己拆出来。
    """
    import shlex
    env: dict[str, str] = {}
    argv = shlex.split(cmd)
    while argv:
        tok = argv[0]
        if "=" in tok and not tok.startswith("-") \
                and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
            k, v = tok.split("=", 1)
            env[k] = v
            argv.pop(0)
            continue
        break
    return env, argv


#: 命令里出现这些 ⇒ 它是一条 **shell 复合命令**，不能当 argv 直接跑。
#:
#: `pnpm run a && pnpm run b` 用 shlex 拆出来是
#: `['pnpm','run','a','&&','pnpm','run','b']` ⇒ 不带 shell 传给 subprocess
#: ⇒ `pnpm` 把 `&&` 当成自己的参数，**只跑第一条**（实测踩到：链式 8 个闸
#: 只跑到第 1 个，后面 7 个的覆盖率数据全丢 ⇒ 依赖它的判据误判成「没测到」）。
#:
#: **重定向也算**：`cmd > out.txt` 拆成 argv 后 `>` 与文件名会变成
#: **普通参数** ⇒ runner 会把 `>` 当成要跑的文件名（或者干脆报错）。
#: 那不是「跑法不同」，那是**命令跑错了**。
_SHELL_OP_RE = re.compile(
    r"(?:^|\s)(?:&&|\|\||;|\||&)(?:\s|$)"      # 操作符
    r"|\$\(|`"                                  # 命令替换
    r"|(?:^|\s)>{1,2}(?!=)"                    # 输出重定向（`>>` / `>`，排除 `>=`）
    r"|(?:^|\s)<{1,2}(?!=)"                    # 输入重定向
    r"|(?:^|\s)>{1,2}[0-9]*>"                  # `2>&1` 这类 fd 复制
)


def needs_shell(cmd: str) -> bool:
    """这条命令是不是 shell 复合命令（带 `&&` / `|` / `;` / 重定向 / 命令替换）。"""
    return bool(_SHELL_OP_RE.search(cmd))


def effective_argv(cmd: str, *, strip_test_globs: bool = False
                   ) -> tuple[dict[str, str], list[str]]:
    """这条仓库脚本**实际**会用什么 argv ⇒ (env 覆盖, argv)。

    **一份实现，两处用**：审计行（`--dry-run` 与正常模式的「将执行的仓库
    脚本」）与真正执行（`run_gate` / `run_reconciler` / 基线对拍）共用它 ——
    否则审计行印的与实际跑的不是同一条命令，「执行前先看它要干什么」这句话
    就是假的（2026-12-15 安全审查 P3-2）。

    两类脚本的 argv 算法不同（**这是既有行为，不是 bug**）：
    · 闸门 / 真后端车道（`run_gate`）：`A=1 B=2 runner args` ⇒ env 前缀被
      剥进 env，剩下的是 argv；
    · 对账 / 基线对拍：shlex 拆开后**去掉尾部**的通配与测试文件参数
      （`tsx scripts/reconcile.ts test/*.test.ts` ⇒ 只跑 `tsx scripts/reconcile.ts`）。

    `strip_test_globs=True` 走后者那套。

    **含 shell 运算符的命令必须走 shell**（2026-12-20 修的 bug）：
    `pnpm run a && pnpm run b` 这种链式命令，shlex 拆出来是
    `['pnpm','run','a','&&','pnpm','run','b']` —— 直接当 argv 传给
    `subprocess.run`（无 shell）⇒ `pnpm` 把 `&&` 和后面的当成**自己的参数**，
    只跑第一条（实测：链式跑 8 个闸，**只跑到了第 1 个**）。
    ⇒ 后面 7 个闸的覆盖率数据全丢 ⇒ 依赖它们的判据误判成「没测到」。
    现在这类命令交给 shell 执行（`/bin/sh -c`），语义与人在终端里敲一样。
    """
    import shlex
    env: dict[str, str] = {}
    try:
        argv = shlex.split(cmd)
    except ValueError:
        return {}, []
    if strip_test_globs:
        prefix = list(argv)
        while prefix and ("*" in prefix[-1] or ".test." in prefix[-1]):
            prefix.pop()
        return {}, prefix
    while argv:
        tok = argv[0]
        if "=" in tok and not tok.startswith("-") \
                and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
            k, v = tok.split("=", 1)
            env[k] = v
            argv.pop(0)
            continue
        break
    return env, argv


def _script_files(cmd: str) -> list[str]:
    """命令里引用的测试文件（用来判断这个脚本管不管这个模块）。"""
    import shlex
    _, argv = split_env_cmd(cmd)
    return [a for a in argv
            if a.endswith((".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs",
                           ".py")) or "*" in a]


def script_allowed(kind: str, name: str, cmd: str) -> bool:
    """这个脚本该被自动执行吗？

    显式白名单：脚本名命中白名单（精确名，或冒号分段的前缀模式）。
    之前是子串匹配（`"coverage" in name`）⇒ `reconcile:reset` 这种
    名字里带关键词的脚本也会被选中执行。

    覆盖率闸门额外要求命令里带 `cov`（闸门名字可能很泛，命令能确认
    它真的是覆盖率任务）。
    """
    spec = SCRIPT_NAMES.get(kind)
    if not spec:
        return False
    low = name.lower()
    if low not in spec["exact"]:
        segs = low.split(":")
        if not any(tuple(segs[:len(p)]) == p for p in spec["prefix"]):
            return False
    if kind == "gate":
        return "cov" in cmd.lower()
    return True


def _name_has_keyword(name: str, keywords: tuple[str, ...]) -> bool:
    """目标名里有没有**词**匹配上关键词。

    之前是子串匹配 ⇒ `make recover`（含 "cov"）会被当成覆盖率闸门**跑起来**，
    而它的配方体跟覆盖率毫无关系 —— 这是自动执行别人仓库脚本时最该防的一类误伤。

    现在按非字母数字切词，命中规则：
      - 某个词**正好等于**关键词（cov / coverage / reconcile / integration…）
      - 或某个词以关键词开头且至少长 3 个字符（coverage ≥ cov+3 ✓，cover ✗）
    于是 coverage / test-coverage / py-cov ✓，recover / cover ✗。
    """
    parts = [p for p in re.split(r"[^a-z0-9]+", name.lower()) if p]
    for part in parts:
        for k in keywords:
            if part == k or (part.startswith(k) and len(part) >= len(k) + 3):
                return True
    return False


def _python_script_targets(root: Path, *keywords: str
                           ) -> list[tuple[Path, str, str, str]]:
    """Python 仓库自己声明的脚本目标（Makefile 目标 / tox 环境）。

    按关键词挑：覆盖率闸门传 "cov"，对账脚本传 "reconcile"，
    真后端车道传 "integration" / "itest"。

    之前只读 `package.json` ⇒ Python 仓库永远读不到自己的闸门；
    车道与对账那两条路当时也没接上，于是 Python 仓库的跨存储对账判据基本用不上。
    """
    out: list[tuple[Path, str, str, str]] = []
    for mk in sorted(root.rglob("Makefile")):
        if any(part in SKIP_DIRS for part in mk.parts):
            continue
        try:
            text = mk.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for mm in re.finditer(r"^([A-Za-z0-9_.-]+)\s*:(?!=)", text, re.M):
            target = mm.group(1)
            if not _name_has_keyword(target, keywords):
                continue
            # 目标配方体：判"这个目标是不是这个模块的"要看它跑的是什么
            body = ""
            for nxt in text[mm.end():].splitlines():
                if nxt.strip() and not nxt.startswith(("\t", " ")):
                    break
                body += nxt + "\n"
            out.append((mk.parent, f"make {target}", f"make {target}", body))
    for tox in sorted(root.rglob("tox.ini")):
        if any(part in SKIP_DIRS for part in tox.parts):
            continue
        try:
            text = tox.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for mm in re.finditer(r"^\[testenv:([A-Za-z0-9_.-]+)\]", text, re.M):
            env_name = mm.group(1)
            if not _name_has_keyword(env_name, keywords):
                continue
            out.append((tox.parent, f"tox -e {env_name}",
                        f"tox -e {env_name}", text))
    return out


def _python_gate_scripts(root: Path) -> list[tuple[Path, str, str]]:
    """Python 仓库自己声明的覆盖率闸门（Makefile 目标 / tox 环境）。"""
    return [(ws, name, cmd) for ws, name, cmd, _body
            in _python_script_targets(root, "cov")]


def repo_coverage_threshold(root: Path) -> tuple[float | None, float | None]:
    """仓库自己在 `pyproject.toml` 里声明的覆盖率阈值（行、分支）。

    阈值归仓库所有 —— 通用阈值（80/70）在没有仓库口径时是错的。
    """
    try:
        import tomllib
    except ModuleNotFoundError:
        return (None, None)
    # **只看仓库根那一份**（2026-12-29 在 attest 自己身上踩到）：
    # 原来 `root.rglob("pyproject.toml")` 把**测试夹具**也算进来了 ——
    # `fixtures/python-repo/pyproject.toml` 有 `fail_under = 80`，于是
    # attest 把自己 fixture 的门槛当成了自己的门槛 ⇒ 覆盖率判据拿 80%
    # 判它自己（48%）⇒ 硬阻塞、退出码 1。仓库的阈值只能来自仓库**自己的**
    # 配置：根目录那份，以及根目录下 `*.toml` 里的 `[tool.coverage]`。
    cands = [root / "pyproject.toml"] + [
        root / "setup.cfg", root / "tox.ini"]
    for pj in cands:
        if not pj.is_file():
            continue
        if any(part in SKIP_DIRS for part in pj.parts):
            continue
        if pj.name != "pyproject.toml":
            continue          # 只有 pyproject 是 TOML；ini 里的阈值不走这条路
        try:
            data = tomllib.loads(pj.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        rep = ((data.get("tool") or {}).get("coverage") or {}).get("report") or {}
        line = rep.get("fail_under")
        branch = rep.get("fail_under_branch")
        try:
            line = float(line) if line is not None else None
        except (TypeError, ValueError):
            line = None
        try:
            branch = float(branch) if branch is not None else None
        except (TypeError, ValueError):
            branch = None
        if line is not None or branch is not None:
            return (line, branch)
    return (None, None)


def find_gate_scripts(m: Module, root: Path) -> list[tuple[Path, str, str]]:
    """找仓库自己的覆盖率闸门入口。

    入口 = 候选里**没被别的候选引用**的那个（链式脚本引用各子闸）。
    """
    cands: list[tuple[Path, str, str]] = []
    for ws, pkg in _workspace_manifests(root):
        scripts = pkg.get("scripts") or {}
        for name, cmd in scripts.items():
            if not isinstance(cmd, str) or not isinstance(name, str):
                continue
            if not script_allowed("gate", name, cmd):
                continue
            if not _mentions_module(m, cmd):
                continue
            cands.append((ws, name, cmd))
    if not cands:
        # Python 仓库：Makefile / tox.ini 里声明的闸门
        py = []
        for ws, name, cmd, body in _python_script_targets(root, "cov"):
            # 提到本模块的目标排前面：同名匹配时，先跑那个更像"这个模块的闸门"
            hit = _mentions_module(m, cmd) or _mentions_module(m, body)
            py.append((0 if hit else 1, ws, name, cmd, body))
        py.sort(key=lambda c: c[0])
        for _rank, ws, name, cmd, body in py:
            if not (_mentions_module(m, cmd) or _mentions_module(m, body)
                    or _covers_module(m, ws)):
                continue
            cands.append((ws, name, cmd))
    if not cands and m.lang == "py":
        # Python 仓**没有覆盖率闸**时（只有 pytest.ini / setup.cfg 声明测试），
        # 退回用 pytest 本身当车道 ——
        # 否则「测试全绿」判据永远说「测试命令跑不起来」（Culprit 实测）。
        # 覆盖率闸有 ⇒ 上面那条已找到，这里不重复。
        exe, tests = python_test_cmd(m, root)
        if exe:
            parts = [exe]
            if tests:
                parts.extend(tests)
            cands.append((m.workspace or root, "pytest", " ".join(parts)))
    if not cands:
        return []
    return _entries(cands)


def _covers_module(m: Module, ws: Path) -> bool:
    """这个工作区目录是不是模块的祖先（Makefile / tox.ini 在模块上层）。"""
    try:
        m.base.relative_to(ws)
    except ValueError:
        return False
    return True


def _entries(cands: list[tuple[Path, str, str]]) -> list[tuple[Path, str, str]]:
    """入口 = 没被**别的候选按整个名字引用**的那些。

    不能用子串判断：`test:coverage:svc` 是
    `test:coverage:svc:core` 的前缀 ⇒ 子串会把入口误删。
    """
    referenced = " ".join(c[2] for c in cands)
    entries = []
    for c in cands:
        pat = r"(?<![\w:.-])" + re.escape(c[1]) + r"(?![\w:.-])"
        if not re.search(pat, referenced):
            entries.append(c)
    return entries or cands


def _mentions_module(m: Module, cmd: str) -> bool:
    """命令/名字提到这个模块吗？"""
    tag = Path(m.path).name
    if tag and tag in cmd:
        return True
    files = _script_files(cmd)
    if not files:
        return False
    base = str(m.base.relative_to(m.workspace)) if m.workspace else m.path
    return any(base in f or f.startswith(base) for f in files)


def _has_glob(cmd: str) -> bool:
    return any("*" in a for a in _script_files(cmd))


def find_itest_scripts(m: Module, root: Path) -> list[tuple[Path, str, str]]:
    """找仓库自己的真后端（itest / integration）脚本。

    **显式清单优先于 glob**：仓库钉死文件清单是有意的（glob 会把在途文件
    一起吸进来，红灯与产品无关）⇒ 有清单就用清单，别用 glob。
    """
    cands: list[tuple[Path, str, str]] = []
    for ws, pkg in _workspace_manifests(root):
        scripts = pkg.get("scripts") or {}
        for name, cmd in scripts.items():
            if not isinstance(cmd, str) or not isinstance(name, str):
                continue
            if not script_allowed("itest", name, cmd):
                continue
            if not _mentions_module(m, cmd):
                continue
            cands.append((ws, name, cmd))
    if not cands:
        # Python 仓库：Makefile 目标 / tox 环境里声明的真后端车道
        cands = [(ws, name, cmd) for ws, name, cmd, body
                 in _python_script_targets(root, "integration", "itest")
                 if _mentions_module(m, cmd) or _mentions_module(m, body)]
    entries = _entries(cands)
    explicit = [c for c in entries if not _has_glob(c[2])]
    return explicit or entries


def _insert_coverage_flags(argv: list[str], flags: list[str]) -> list[str]:
    """把覆盖率参数插到**文件参数之前**（node 的选项必须在文件前）。"""
    for i, a in enumerate(argv):
        if a.endswith((".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".py")) \
                or ("*" in a and "/" in a):
            return argv[:i] + flags + argv[i:]
    return argv + flags


def _insert_coverage_flags_shell(cmd: str, flags: list[str]) -> str:
    """shell 版：把覆盖率参数插到**文件参数之前**。

    shell 复合命令（`a && b`）里每一段都要插 —— 只插第一段的话，后面的段
    拿不到覆盖率参数，那一段的覆盖率数据就丢了。

    按 `&&` / `||` / `;` 拆段（不处理引号内的这些字符 —— 仓库脚本里
    极少出现，而拆错了会让命令跑不起来 ⇒ 宁可少插）。

    **插入的 flag 必须逐个 shell-quote**（`shlex.quote`）——
    flag 里有**模块路径**（`--test-coverage-include=<模块路径>/**/*.ts`），
    而模块路径可能来自用户给的 `--module` 参数、也可能来自目标仓库的
    目录名 ⇒ **可以含 shell 元字符**。

    不加引号的话，目录名 `src/x; touch /tmp/pwned` 会让 shell 在
    `--test-coverage-include=src/x` 之后执行 `touch /tmp/pwned/**/*.ts`
    ⇒ **命令注入**（2026-12-22 实测：这是引入 shell 化闸门时带进来的洞）。

    quote 之后 flag 是**数据**：shell 不会解释它里面的 `;` / `` ` `` / `$()`。
    """
    parts = re.split(r"(\s*&&\s*|\s*\|\|\s*|\s*;\s*)", cmd)
    quoted = [shlex.quote(f) for f in flags]
    out: list[str] = []
    for i, part in enumerate(parts):
        # 偶数下标是命令段，奇数下标是分隔符
        if i % 2 == 0 and part.strip():
            seg = part.strip()
            tokens = seg.split(" ")
            new = _insert_coverage_flags(tokens, quoted)
            out.append(" ".join(new))
        else:
            out.append(part)
    return "".join(out)


def run_gate(ws: Path, name: str, cmd: str, extra: list[str] | None = None,
             timeout: int = 900) -> tuple[int, str, dict[str, str]]:
    """跑仓库自己的脚本 ⇒ (退出码, 输出, 注入的环境)。"""
    # argv 用**共享实现**（`effective_argv`）—— 审计行印的与这里跑的是同一条
    env_over, argv = effective_argv(cmd)
    if extra:
        argv = _insert_coverage_flags(argv, extra)
    env = child_env(env_over)
    bin_dir = ws / "node_modules" / ".bin"
    if bin_dir.is_dir():
        env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
    try:
        if needs_shell(cmd):
            # **shell 复合命令**（`a && b` / `a | b` / `a; b`）⇒ 交给 shell。
            # 不走这条路的话，`&&` 会被当成 runner 的普通参数 ⇒ 只跑第一条
            # （2026-12-20 实测踩到：链式 8 个闸只跑到第 1 个）。
            #
            # **安全边界**：命令本身来自目标仓库的 package.json（不是外部
            # 输入），且经过 `script_allowed` 白名单；shell 只让它按仓库作者
            # 写的样子执行 —— 与人在该仓库里敲这条命令等价。
            shell_cmd = cmd
            if extra:
                # 覆盖率参数也要进 shell 命令 —— 只改 argv 的话它们就丢了
                # （`extra` 的用法是把 node 的选项插到文件参数之前）。
                shell_cmd = _insert_coverage_flags_shell(cmd, extra)
            r = subprocess.run(shell_cmd, shell=True, cwd=ws, capture_output=True,
                               text=True, encoding="utf-8", timeout=timeout,
                               env=env)
        else:
            r = subprocess.run(argv, cwd=ws, capture_output=True, text=True,
                               encoding="utf-8", timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return 124, f"{name}: 超时（{timeout}s）", env_over
    except FileNotFoundError as e:
        return 127, f"{name}: 跑不起来（{e.filename}）", env_over
    except (PermissionError, OSError) as e:
        return 127, f"{name}: 跑不起来（{e.filename or e}）", env_over
    return r.returncode, r.stdout + r.stderr, env_over


def _workspace_manifests(root: Path) -> list[tuple[Path, dict]]:
    out: list[tuple[Path, dict]] = []
    for pj in _walk(root, {".json"}):
        if pj.name != "package.json":
            continue
        try:
            pkg = json.loads(pj.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(pkg, dict):
            out.append((pj.parent, pkg))
    return out


def find_reconcilers(m: Module, root: Path) -> list[tuple[Path, str, str]]:
    """找模块自己的对账机制：{workspace, 脚本名, 命令}。

    判据：脚本名/命令含 reconcile，且脚本文件里提到这个模块的表或路径。
    """
    out: list[tuple[Path, str, str]] = []
    for ws, pkg in _workspace_manifests(root):
        scripts = pkg.get("scripts") or {}
        for name, cmd in scripts.items():
            if not isinstance(cmd, str) or not isinstance(name, str):
                continue
            if not script_allowed("reconcile", name, cmd):
                continue
            # 脚本文件里要提到这个模块的表名或模块路径
            body = ""
            for tok in cmd.split():
                if tok.endswith((".ts", ".js", ".mjs", ".tsx")):
                    try:
                        body = (ws / tok).read_text(encoding="utf-8",
                                                   errors="replace")
                    except OSError:
                        body = ""
                    break
            mentions = (m.tables and any(t in body for t in m.tables)) \
                or m.path in body
            if mentions:
                out.append((ws, name, cmd))
    if not out:
        # Python 仓库：Makefile 目标 / tox 环境里声明的对账脚本
        for ws, name, cmd, body in _python_script_targets(root, "reconcile"):
            if _mentions_module(m, cmd) or _mentions_module(m, body):
                out.append((ws, name, cmd))
    return out


def _is_sep_row(row: str) -> bool:
    """|---|---| 这种分隔行。"""
    return bool(re.fullmatch(r"\|[\s:|-]+\|", row.strip()))


def _table_data_rows(lines: list[str],
                     header_re: "re.Pattern | None" = None) -> list[str]:
    """表格里的**数据行**：去掉分隔行与表头行。

    表头行 = 下一行是分隔行（|---|---|）。这比"行里含 租户/tenant/一致性 就当表头"
    准得多 —— 后者会把**数据行**（例：| default | 10 | 正文不一致 |）整行丢掉，
    于是真漂移被静默吞掉（假绿）。
    """
    out: list[str] = []
    for i, ln in enumerate(lines):
        s = ln.strip()
        if not s.startswith("|"):
            continue
        if _is_sep_row(s):
            continue
        nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
        if _is_sep_row(nxt):
            continue          # 下一行是分隔行 ⇒ 这是表头
        prev = lines[i - 1].strip() if i > 0 else ""
        if header_re is not None and (not prev.startswith("|")) \
                and header_re.search(s):
            continue          # 没分隔行的表：表头是本块的第一行
        out.append(s)
    return out


def run_reconciler(m: Module, ws: Path, name: str, cmd: str,
                   timeout: int = 180,
                   drift_re: "re.Pattern | None" = None,
                   header_re: "re.Pattern | None" = None,
                   tenant_col: str | None = None
                   ) -> tuple[list[str], str, list[str], Path, int | None]:
    """实跑对账脚本，返回 (漂移租户行, 原始输出, 表格行, 输出目录, 租户列位置)。

    对账脚本通常会把报告写到磁盘（人工看的那份）—— 自动化跑不能覆盖它，
    所以把输出目录指到临时目录（通用变量 `REQ_PLAN_RECONCILE_OUT_DIR`，
    同时兼容旧的 `MEMORY_RECONCILE_OUT_DIR`）。

    漂移行与表头的识别是可配置的（`--drift-pattern` / `--table-header-pattern`）
    —— 之前写死中文「漂移」+「❌」，英文输出的对账脚本一律假绿。
    租户列的位置从表头认（认不到就退回第一列）。
    """
    import tempfile
    drift_re = drift_re or DRIFT_RE
    header_re = header_re or HEADER_RE
    out_dir = tempfile.mkdtemp(prefix="reconcile-")
    env = child_env({"REQ_PLAN_RECONCILE_OUT_DIR": out_dir,
                     "MEMORY_RECONCILE_OUT_DIR": out_dir})
    bin_dir = ws / "node_modules" / ".bin"
    if bin_dir.is_dir():
        env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
    # 用项目自己的 runner（路径别名要 tsx 才解析）—— 不改被调脚本的语义
    # argv 用**共享实现**（`effective_argv`）—— 审计行印的与这里跑的是同一条
    _, prefix = effective_argv(cmd, strip_test_globs=True)
    try:
        r = subprocess.run(prefix, cwd=ws, capture_output=True, text=True,
                           encoding="utf-8", timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return [], [], [], Path(out_dir), None
    except FileNotFoundError as e:
        return [], [], [], Path(out_dir), None
    except (PermissionError, OSError) as e:
        return [], [], [], Path(out_dir), f"pytest 跑不起来（{e.filename or e}）"
    text = r.stdout + r.stderr
    lines = text.splitlines()
    raw_rows = [ln.strip() for ln in lines if ln.strip().startswith("|")]
    table_rows = _table_data_rows(lines, header_re)
    if table_rows:
        # 报告是**表格形态** ⇒ 漂移只从**数据行**认：表头行与分隔行不是数据。
        # 散文里的「漂移」是说明文字（例："### 多余向量（2 条：… ⇒ 真漂移）"），
        # 当成漂移行会有两个后果：把一致的租户误报成漂移；一次真漂移被数成两个。
        drift = [r for r in table_rows if drift_re.search(r)]
    else:
        # 纯文本报告：按行匹配，只排除**伪表头**（带 | 且像表头的那行）。
        # 不再因为行里出现 tenant/租户/一致性 就整行丢掉 —— 那是把数据行当表头，
        # 漂移会被静默吞掉（假绿）。纯文本没有表结构可认，只能这么粗，但不该更粗。
        drift = [ln.strip() for ln in lines
                 if drift_re.search(ln)
                 and not ("|" in ln and header_re.search(ln))]
    # 租户列的位置：从表头认（认不到就退回第一列）。
    # 表头不在 table_rows 里（它是表头不是数据），所以这里读原始表行。
    tenant_idx: int | None = None
    for rrow in raw_rows:
        cells = [c.strip() for c in rrow.strip().strip("|").split("|")]
        for i, c in enumerate(cells):
            if (tenant_col and c.lower() == tenant_col.lower()) \
                    or _TENANT_COL_RE.match(c):
                tenant_idx = i
                break
        if tenant_idx is not None:
            break
    # 一致的租户也留着 —— 只列漂移的会让人以为生产租户也漂了
    all_rows = [rrow for rrow in table_rows if not header_re.search(rrow)]
    if not drift and r.returncode != 0:
        # 顺带修一个隐患：出错时这里原来只返回 2 个值，调用方解包会炸
        return [], f"对账脚本退出码 {r.returncode}：\n" + text[-1500:], [], \
            Path(out_dir), tenant_idx
    return drift, text, all_rows, Path(out_dir), tenant_idx


def _read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    import csv
    try:
        with path.open(encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            return list(reader.fieldnames or []), list(reader)
    except (OSError, UnicodeDecodeError, csv.Error):
        return [], []


def _key_col(cols: list[str]) -> str | None:
    for c in cols:
        if c == "id" or c.endswith("_id"):
            return c
    return None


# 时间戳类字段 —— 两边天然不同，不算数据不一致
_TS_COL_RE = re.compile(
    r"(?:^|_)(?:at|timestamp|time|date)$|"
    r"^(?:created|updated|deleted|modified|inserted|generated|exported)", re.I)
# 正文类字段 —— 不一致要人判断（不能自动判 fail）
_BODY_COL_RE = re.compile(
    r"(?:^|_)(?:text|content|body|raw|payload|chunk|embedding|vector|"
    r"doc|document|value)$|^(?:text|content|body|message)$", re.I)


def _field_kind(col: str) -> str:
    """字段分类：ts（时间戳）/ body（正文）/ plain（普通字段）。"""
    if _TS_COL_RE.search(col):
        return "ts"
    if _BODY_COL_RE.search(col):
        return "body"
    return "plain"


def _csv_pairs(files: list[Path],
               declared: list[tuple[str, str]] | None = None
               ) -> list[tuple[Path, Path]]:
    """CSV 怎么配对。

    优先用**声明的对照关系**（`--csv-pair pg.csv=vec.csv`）；
    没声明时按"共同列最多的互为最佳"配对 —— 不是两两配对（3 个 CSV
    会产生 3 组比较，含无关文件对）。
    """
    by_name = {p.name: p for p in files}
    out: list[tuple[Path, Path]] = []
    used: set[Path] = set()
    for a, b in (declared or []):
        pa, pb = by_name.get(a), by_name.get(b)
        if pa and pb and pa != pb and pa not in used and pb not in used:
            out.append((pa, pb))
            used.add(pa)
            used.add(pb)
    rest = [p for p in files if p not in used]
    if len(rest) < 2:
        return out
    cols = {p: _read_csv(p)[0] for p in rest}
    score: dict[tuple[Path, Path], int] = {}
    for i, a in enumerate(rest):
        for b in rest[i + 1:]:
            common = [c for c in cols[a] if c in cols[b]]
            if not _key_col(common) or len(common) < 2:
                continue
            score[(a, b)] = len(common)
    best: dict[Path, tuple[Path, int]] = {}
    for (a, b), s in score.items():
        for x, y in ((a, b), (b, a)):
            cur = best.get(x)
            if cur is None or s > cur[1]:
                best[x] = (y, s)
    for a, b in score:
        if best.get(a, (None, 0))[0] == b and best.get(b, (None, 0))[0] == a:
            out.append((a, b) if str(a) < str(b) else (b, a))
    return out


def compare_csv_fields(out_dir: Path,
                       declared: list[tuple[str, str]] | None = None,
                       tenant_col: str | None = None
                       ) -> tuple[list[dict], list[dict], int, int]:
    """成对 CSV 之间做字段级比对。

    返回 (普通字段不一致, 正文类不一致, 比过几对, 排除的时间戳字段数)。
    时间戳类字段排除（两边天然不同）；正文类字段仍报出来，但**不自动判
    fail** —— 正文不一致要人判断。
    """
    try:
        files = sorted(p for p in out_dir.iterdir() if p.suffix.lower() == ".csv")
    except OSError:
        return [], [], 0, 0
    if len(files) < 2:
        return [], [], 0, 0
    diffs: list[dict] = []
    body_diffs: list[dict] = []
    pairs = 0
    ts_skipped = 0
    for fa, fb in _csv_pairs(files, declared):
        cols_a, rows_a = _read_csv(fa)
        cols_b, rows_b = _read_csv(fb)
        if not cols_a or not cols_b:
            continue
        common = [c for c in cols_a if c in cols_b]
        key = _key_col(common)
        if not key or len(common) < 2:
            continue
        pairs += 1
        map_a = {r.get(key, ""): r for r in rows_a}
        map_b = {r.get(key, ""): r for r in rows_b}
        fields = [c for c in common if c != key]
        tcol = tenant_col or next(
            (c for c in fields if _TENANT_COL_RE.match(c)), None)
        for kid in sorted(set(map_a) & set(map_b)):
            ra, rb = map_a[kid], map_b[kid]
            for f in fields:
                va = (ra.get(f) or "").strip()
                vb = (rb.get(f) or "").strip()
                if va == vb:
                    continue
                # 一侧空 vs 另一侧空：空串与缺失都算"同为空"
                if not va and not vb:
                    continue
                kind = _field_kind(f)
                if kind == "ts":
                    ts_skipped += 1
                    continue
                rec = {
                    "id": kid,
                    "field": f,
                    "kind": kind,
                    "a": va[:60],
                    "b": vb[:60],
                    "tenant": (ra.get(tcol) or "").strip() if tcol else "",
                    "text": (f"{fa.name} ↔ {fb.name}：id={kid} 的 "
                             f"{f} 不一致（前者 {va[:40]!r} / 后者 {vb[:40]!r}）"),
                }
                if kind == "body":
                    body_diffs.append(rec)
                else:
                    diffs.append(rec)
    return diffs, body_diffs, pairs, ts_skipped


# 派生存储（权威在 PG、派生数据在别处 ⇒ 必须能校对）与旁路存储（缓存/队列）
#
# 「blob」这个词被去掉了：它太泛 —— chalk 的源码注释里有一个 GitHub 链接
# `github.com/chalk/chalk/blob/main/readme.md`，而 Python 标准库 textwrap.py 里
# 也有一句 "blob" ⇒ 两个仓库都被误判成"有派生存储却没有对账机制"（**误报阻塞项**）。
# 对象存储由 S3Client / putObject / minio / objectStore 认，够用。
_DERIVED_STORE_RE = re.compile(
    r"\bmilvus\b|\bMilvusClient\b|\bDataType\.|\bcreateCollection\b|\bupsert\(|"
    r"\bqdrant\b|\bQdrantClient\b|\bweaviate\b|\bpinecone\b|\bchromadb\b|"
    r"\bminio\b|\bS3Client\b|\bputObject\b|\bobjectStore\b", re.I)
_SIDE_STORE_RE = re.compile(
    r"\bredis\b|ioredis|memcached|Redis\(|"
    r"kafka|rabbitmq|amqp|sqs|bullmq", re.I)
# 匹配存储线索前先把 URL 剔掉 —— 链接路径里的 blob/store 之类不是代码证据
_URL_RE = re.compile(r"https?://\S+")


def detect_stores(m: Module) -> tuple[list[str], list[str]]:
    """返回 (派生存储的线索, 旁路存储的线索)。

    **只看代码，不看注释与字符串** —— 注释里提一句 milvus 不是存储证据
    （2026-12-29 修的误报）：一个只有 `def add` 加一句
    `# 我们用 milvus 和 createCollection 做向量存储` 注释的模块，原来被判
    「模块有派生存储却没有对账机制」⇒ 阻塞项。attest 自己命中是因为
    readiness.py 的注释里有 `Milvus`、req_plan.py 的向量正则里有
    `createCollection`。
    URL 也先剔掉（链接路径里的 blob/store 之类不是代码证据）。
    """
    derived: list[str] = []
    side: list[str] = []
    for p in m.sources:
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        text = _URL_RE.sub(" ", text)
        code = (strip_py_code(text) if p.suffix in (".py", ".pyi")
                else strip_js_code(text))
        head = "\n".join(code.splitlines()[:60])
        if _DERIVED_STORE_RE.search(code) or _DERIVED_STORE_RE.search(p.name):
            derived.append(p.name)
        elif _SIDE_STORE_RE.search(code) or _SIDE_STORE_RE.search(head):
            side.append(p.name)
    return sorted(set(derived)), sorted(set(side))


# 测试租户的名字约定（默认；可用 --test-tenant-prefix 覆盖）
_TEST_TENANT_RE = re.compile(
    r"^(itest|memtest|mock|test|eval|e2e|ci|scratch|probe|tmp|temp)[-_]",
    re.I)
# 租户列的名字（CSV 里用来定位这条记录属于哪个租户）
_TENANT_COL_RE = re.compile(r"^(tenant_id|tenantId|tenant)$")

# 对账输出的漂移行识别 —— 可配置（--drift-pattern）。
# 之前写死「漂移」+「❌」两个中文/符号特征 ⇒ 英文输出的对账脚本一律假绿。
DRIFT_RE = re.compile(r"❌|漂移|\bdrift(?:ed)?\b|mismatch", re.I)
# 表格里的表头 / 分隔行 —— 可配置（--table-header-pattern）
HEADER_RE = re.compile(r"一致性|租户|tenant|---", re.I)


def is_test_tenant(name: str, declared: list[str],
                   prefixes: list[str] | None = None) -> bool:
    """这个租户是测试专用的吗？

    判据：名字像测试租户，或仓库显式声明过（精确名或前缀）。
    `prefixes` 给了就**替换**内置的测试租户前缀表（默认表是常见的
    itest-/memtest-/mock-/eval-，别的仓库要用自己的）。
    """
    if not name:
        return False
    for d in declared:
        if not d:
            continue
        if name == d or name.startswith(d):
            return True
    if prefixes:
        return any(p and name.startswith(p) for p in prefixes)
    return bool(_TEST_TENANT_RE.match(name))


def _tenant_of_row(row: str, idx: int | None = None) -> str:
    """从对账报告的表格行里取租户名：`| tenant | ... |`

    `idx` 是**单元格**序号（0 起，从表头认）；认不到就退回第一列。
    """
    parts = row.split("|")
    if len(parts) < 2:
        return ""
    # parts[0] 是首个 "|" 之前的空串 ⇒ 单元格 i 对应 parts[i+1]
    i = (idx + 1) if idx is not None else 1
    if not (0 <= i < len(parts)):
        i = 1
    return parts[i].strip()


def check_data_flow(m: Module, root: Path,
                    declared_test_tenants: list[str] | None = None,
                    drift_re: "re.Pattern | None" = None,
                    header_re: "re.Pattern | None" = None,
                    tenant_prefixes: list[str] | None = None,
                    csv_pairs: list[tuple[str, str]] | None = None,
                    tenant_col: str | None = None) -> Check:
    """D1 数据流一致 —— 实跑模块自己的对账机制。

    判交付只看**生产租户**：测试租户的状态是信息，不是阻塞项
    （测试用例常刻意注入失败态/直接插库占位）。

    漂移/表头/租户列/测试租户前缀/CSV 对照关系都可配置 —— 之前写死
    一种中文方言，别的仓库要么假绿要么假红。
    """
    declared_test_tenants = declared_test_tenants or []
    stores = []
    if m.tables:
        stores.append("PG " + ", ".join(m.tables))
    if m.support or m.sources:
        pass
    derived, side = detect_stores(m)
    if derived:
        stores.append("派生存储 " + ", ".join(derived[:5]))
    if side:
        stores.append("旁路存储 " + ", ".join(side[:5]))
    reconcilers = find_reconcilers(m, root)
    if not reconcilers:
        if derived:
            return Check("data-flow", "数据流一致（跨存储对账）", "fail",
                         "模块有派生存储却没有对账机制 —— "
                         "PG 与派生层的数据漂了没人知道",
                         [f"存储：{s}" for s in stores],
                         "写对账脚本：逐条比 id 集合、字段值、正文；"
                         "能自动修的修，需要人判断的只报告")
        if side:
            return Check("data-flow", "数据流一致（跨存储对账）", "warn",
                         "模块用了旁路存储（缓存/队列），确认它不是权威数据",
                         [f"存储：{s}" for s in stores],
                         "旁路存储丢了可以重建就没事；里面若有权威数据，"
                         "它需要一条对账路径")
        return Check("data-flow", "数据流一致（跨存储对账）", "skipped",
                     "模块只碰了 PG 一个存储 —— 没有派生层要跨存储校对", stores,
                     "若其实还有第二个存储（向量库/对象存储），"
                     "先让工具认出来再判",
                     evidence_kind="untested")
    drift_all: list[str] = []
    notes: list[str] = []
    clean: list[str] = []
    field_diffs: list[dict] = []
    body_diffs: list[dict] = []
    pairs_checked = 0
    ts_skipped = 0
    tenant_idx: int | None = None
    for ws, name, cmd in reconcilers:
        drift, text, rows, out_dir, tidx = run_reconciler(
            m, ws, name, cmd, drift_re=drift_re, header_re=header_re,
            tenant_col=tenant_col)
        if tenant_idx is None:
            tenant_idx = tidx
        drift_all += drift
        clean += [r for r in rows if r not in drift]
        notes.append(f"{name}：{len(drift)} 个租户漂移")
        # 字段级：同一个 id 在两个存储里的同一个字段对不上
        diffs, bodies, pairs, ts_n = compare_csv_fields(
            out_dir, csv_pairs, tenant_col)
        pairs_checked += pairs
        ts_skipped += ts_n
        field_diffs += diffs
        body_diffs += bodies
    # 按租户口径拆：生产租户的漂移才阻塞交付
    prod_drift = [r for r in drift_all
                  if not is_test_tenant(_tenant_of_row(r, tenant_idx),
                                        declared_test_tenants,
                                        tenant_prefixes)]
    test_drift = [r for r in drift_all
                  if is_test_tenant(_tenant_of_row(r, tenant_idx),
                                    declared_test_tenants,
                                    tenant_prefixes)]
    # 「几个租户漂移」数的是**去重后的租户**，不是行数 —— 同一个租户有多行
    # 命中（表里一行 + 散文一行）时，行数会把一次漂移报成两个。
    prod_tenants = {_tenant_of_row(r, tenant_idx) for r in prod_drift}
    test_tenants = {_tenant_of_row(r, tenant_idx) for r in test_drift}
    prod_fields = [d for d in field_diffs
                   if not is_test_tenant(d.get("tenant", ""),
                                         declared_test_tenants,
                                         tenant_prefixes)]
    test_fields = [d for d in field_diffs
                   if is_test_tenant(d.get("tenant", ""), declared_test_tenants,
                                     tenant_prefixes)]
    prod_body = [d for d in body_diffs
                 if not is_test_tenant(d.get("tenant", ""),
                                       declared_test_tenants,
                                       tenant_prefixes)]
    test_body = [d for d in body_diffs
                 if is_test_tenant(d.get("tenant", ""), declared_test_tenants,
                                   tenant_prefixes)]
    pair_note = (f"比了 {pairs_checked} 对存储导出"
                 + (f"（排除了 {ts_skipped} 个时间戳类字段）" if ts_skipped else "")
                 if pairs_checked
                 else "字段级**无法比对**（没找到成对的 CSV 导出）")

    if prod_fields:
        return Check("data-flow", "数据流一致（跨存储对账）", "fail",
                     f"生产租户有 {len(prod_fields)} 处跨存储字段不一致"
                     f"（{pair_note}）",
                     [d["text"] for d in prod_fields[:10]],
                     "同一 id 在两个存储里的同一字段值不同 ⇒ 读到的和写下的不是"
                     "同一份数据（常见原因：截断、归一化不一致、写路径漏更新）",
                     evidence_kind="executed")
    if prod_drift:
        return Check("data-flow", "数据流一致（跨存储对账）", "fail",
                     f"{len(prod_tenants)} 个**生产租户**的数据流漂移"
                     + (f"（另有 {len(test_tenants)} 个测试租户漂移，不阻塞交付）"
                        if test_tenants else "")
                     + f"；{pair_note}"
                     + (f"，{len(prod_body)} 处正文类字段不一致（需人工判断）"
                        if prod_body else ""),
                     prod_drift[:10] + clean[:6],
                     "缺向量⇒召不回；多余向量⇒占 top-K 名额后被 join 丢掉；"
                     "正文不一致⇒索引的是旧正文",
                     evidence_kind="executed")
    if prod_body:
        # 正文类字段不一致 —— 报给人判断，**不自动判 fail**
        return Check("data-flow", "数据流一致（跨存储对账）", "warn",
                     f"生产租户有 {len(prod_body)} 处跨存储字段不一致"
                     f"（正文类字段，需人工判断；{pair_note}）",
                     [d["text"] for d in prod_body[:10]],
                     "正文类字段（正文/向量/负载）不一致不自动判 fail —— "
                     "仓库自己的对账脚本知道那些取舍，需要人判断是索引旧正文"
                     "还是写路径漏更新",
                     evidence_kind="executed")
    if test_drift or test_fields or test_body:
        return Check("data-flow", "数据流一致（跨存储对账）", "warn",
                     f"生产租户一致；{len(test_drift)} 个测试租户有漂移"
                     + (f"、{len(test_fields)} 处字段不一致" if test_fields else "")
                     + "（测试夹具状态，不阻塞交付）",
                     test_drift[:6] + [d["text"] for d in test_fields[:4]]
                     + [d["text"] for d in test_body[:4]],
                     "确认两件事：①这些租户不会流进生产；"
                     "②状态是刻意的失败注入/直接插库占位（不是漏镜像）。"
                     "认错了用 --test-tenant 声明",
                     evidence_kind="executed")
    return Check("data-flow", "数据流一致（跨存储对账）", "pass",
                 f"实跑了 {len(reconcilers)} 个对账脚本，生产租户无漂移"
                 + (f"（{pair_note}）" if pairs_checked else f"；{pair_note}"),
                 notes,
                 evidence_kind="executed")


def check_data_accuracy(m: Module, root: Path) -> Check:
    """D2 数据准确性 —— 实跑项目的基线对拍。"""
    cands = find_baseline_scripts(m, root)
    if not cands:
        return Check("data-accuracy", "数据准确（基线对拍）", "skipped",
                     "本模块没有基线对拍脚本（仓库里别的包的基线脚本不算数）",
                     fix="加一个：当前指标对拍已提交基线，低于阈值就红",
                     evidence_kind="untested")
    fails: list[str] = []
    notes: list[str] = []
    skipped: list[str] = []
    for ws, name, cmd in cands:
        # argv 用**共享实现**（`effective_argv`）—— 审计行印的与这里跑的是同一条
        _, prefix = effective_argv(cmd, strip_test_globs=True)
        env = child_env()
        bin_dir = ws / "node_modules" / ".bin"
        if bin_dir.is_dir():
            env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
        try:
            r = subprocess.run(prefix, cwd=ws, capture_output=True,
                               text=True, encoding="utf-8", timeout=240,
                               env=env)
        except (subprocess.TimeoutExpired, FileNotFoundError) as e:
            notes.append(f"{name}: 跑不起来（{e}）")
            continue
        text = r.stdout + r.stderr
        # "没产物"和"指标不达标"是两回事 —— 前者是环境没准备好
        no_artifact = re.search(
            r"(没有找到|先跑|缺少.*产物|no artifacts|not found.*artifacts)", text)
        # 脚本自己会说「缺产物**不是数据回归**」⇒ 这句里的"回归"是**否定语境**，
        # 不能当成回归（否则「没产物」被判成「数据回归」，把阻塞项造出来）。
        bad = [ln.strip() for ln in text.splitlines()
               if re.search(r"(低于|不达标|超出容差|回归|drift|regress)", ln)
               and not _NEGATED_REGRESSION.search(ln)]
        if bad:
            fails += bad[:10]
        elif no_artifact:
            skipped.append(f"{name}: {no_artifact.group(0)}（缺产物，不是数据回归）")
        elif r.returncode != 0:
            skipped.append(f"{name}: 退出码 {r.returncode}，但没有解析出指标差异")
        else:
            notes.append(f"{name}: 通过")
    if fails:
        return Check("data-accuracy", "数据准确（基线对拍）", "fail",
                     f"{len(fails)} 项指标不达标/回归", fails[:10],
                     "修数据或更新基线（先确认是缺陷还是基线过期）",
                     evidence_kind="executed")
    if skipped and not notes:
        return Check("data-accuracy", "数据准确（基线对拍）", "skipped",
                     "基线对拍没跑成（不是数据回归，是没产物）", skipped[:6],
                     "先跑对应的 eval 套件产出 artifacts，再对拍基线",
                     evidence_kind="executed")
    return Check("data-accuracy", "数据准确（基线对拍）", "pass",
                 f"实跑了 {len(cands)} 个基线对拍脚本，通过 {len(notes)} 个"
                 + (f"，{len(skipped)} 个没跑成" if skipped else ""),
                 notes + skipped[:4],
                 evidence_kind="executed")


# 测试往**库**里写数据的痕迹。
# 注意：光有 `.insert(` 会把内存适配器（adapter.insert / store.insert）也
# 算进来 —— 那是进程内结构，不是残留源 ⇒ 排除掉。
#
# **`sys.path.insert(` / `list.insert(` 也不是写库**（2026-12-29 修的误报）。
# 原来的排除只看接收者名字是不是 adapter/store/… —— 于是 Python 测试里
# 最常见的 `sys.path.insert(0, …)` 全部命中：attest 自己的 51 个测试文件
# 有 45 个在用 ⇒ 报「46 处不清理的写库测试」⇒ 阻塞项、退出码 1。
# 排除口径：**接收者是 `path` / `sys` 与常见进程内容器**。`path` 单列，
# 因为 `sys.path.insert(` 的接收者解析出来就是 `path`。
_DB_WRITE_NON_DB_RECEIVERS = (
    "adapter", "store", "map", "cache", "array", "list", "dict", "set",
    "queue", "vec",
    "path", "paths", "sys", "os", "str", "buf", "buffer", "stack",
    "tokens", "toks", "lines", "rows", "items", "result",
)
#: **代码形态**的写库调用（方法调用 / 驱动 API 名）—— 只在**去掉字符串
#: 与注释的代码**里匹配：`"await tx.insert(widgets)"` 这种 fixture 字符串
#: 不是写库（attest 自己的 test_readiness.py 拿它造假 tx 样本，被算成
#: 3 处残留）。
_DB_WRITE_CALL_RE = re.compile(
    r"tx\.insert\("
    r"|\b(?!" + "|".join(_DB_WRITE_NON_DB_RECEIVERS) + r")[A-Za-z_]\w*"
    r"\.insert\("
    r"|appendMemories\(|createMemory\(|updateMemory\("
    r"|purgeMemory\(|session\.add\(|\bdb\.add\(|\.save\(\)"
    r"|bulk_save|insert_many|executemany", re.I)
#: **SQL 关键字**形态的写库 —— SQL 必须写在字符串里，所以这一条在**字符串
#: 字面量**上匹配，且**整条字符串就是一个 SQL 语句**才算。
#:
#: 为什么不能直接在原始文本上搜关键字（2026-12-29 第一版踩到）：
#:   · `TRUNCATE` 命中标识符 —— `test_parse_log_tolerates_truncated_line`、
#:     `os.truncate` 全是假阳性；
#:   · 测试里**把 SQL 当 fixture 数据**写出来是常态（attest 自己的回归
#:     测试就是这么造假 tx 样本的）⇒ 「字符串里有 INSERT INTO」不等于
#:     「这个测试在写库」。
#: 判据换成：**整条字符串字面量以 SQL 写语句开头**（`INSERT INTO` /
#: `DELETE FROM` / `TRUNCATE TABLE`），且不含转义换行（fixture 里嵌的多行
#: 源码必然带 `\n` 转义）。
_DB_WRITE_SQL_START_RE = re.compile(
    r"^\s*(?:INSERT\s+INTO|DELETE\s+FROM|TRUNCATE\s+TABLE)\b", re.I)
#: JS/TS 侧的字符串字面量（单引号 / 双引号 / 反引号，单行、无嵌套）
_JS_STRING_RE = re.compile(r"'([^'\\\n]*)'|\"([^\"\\\n]*)\"|`([^`\\]*)`")


def _sql_write_in_strings(raw: str, suffix: str) -> bool:
    """字符串字面量里有没有一条**本身就是 SQL 写语句**的。"""
    if suffix == ".py":
        import io
        import tokenize
        try:
            toks = list(tokenize.generate_tokens(io.StringIO(raw).readline))
        except (tokenize.TokenError, IndentationError, ValueError):
            return False
        for tok in toks:
            if tok.type != tokenize.STRING:
                continue
            inner = tok.string.strip()
            for q in ('"""', "'''", '"', "'"):
                if inner.startswith(q) and inner.endswith(q) and len(inner) > 2 * len(q):
                    inner = inner[len(q):-len(q)]
                    break
            if "\\n" in inner or "\n" in inner:
                continue          # 嵌着别处源码 / 多行 ⇒ 是 fixture，不是 SQL
            if _DB_WRITE_SQL_START_RE.match(inner):
                return True
        return False
    for mm in _JS_STRING_RE.finditer(raw):
        inner = next(g for g in mm.groups() if g is not None)
        if "\n" in inner:
            continue
        if _DB_WRITE_SQL_START_RE.match(inner):
            return True
    return False


def _has_db_write(raw: str, suffix: str) -> bool:
    """这个测试文件里有没有写库动作。

    **两种形态分开匹配**（2026-12-29）：方法调用名只在代码里有意义 ⇒ 在
    去掉字符串/注释的文本上找；SQL 关键字必须写在字符串里 ⇒ 在**整条字符串
    字面量**上找（见 `_sql_write_in_strings` 的注释：直接在原文搜关键字会
    命中 `truncated` 这种标识符与 fixture 数据）。
    """
    code = (strip_py_code(raw) if suffix == ".py" else strip_js_code(raw))
    return bool(_DB_WRITE_CALL_RE.search(code)
                or _sql_write_in_strings(raw, suffix))
# 清理的痕迹（钩子 / 清库 / 删集合）
_CLEANUP_RE = re.compile(
    r"\bafterEach\b|\bafterAll\b|\bafter\(|\bteardown|finalizer|"
    r"TRUNCATE|DELETE\s+FROM|resetDb|dropCollection|\.delete\(|"
    r"yield\s*$|\.close\(\)", re.M)
# 真正"清场"的动作（钩子里得有它才算清理）
_DESTRUCTIVE_RE = re.compile(
    r"delete|truncate|drop|resetDb|remove|clear|purge", re.I)
# 收场钩子的位置
_AFTER_HOOK_RE = re.compile(
    r"\b(?:afterEach|afterAll|after)\s*\(|\bteardown|finalizer|"
    r"yield\s*$", re.M)
# 只在 before 清理（能防跨轮累积，但跑完仍留最后一轮）
_BEFORE_ONLY_RE = re.compile(
    r"\bbeforeEach\b|\bbeforeAll\b|\bbefore\(|setup_function|"
    r"@pytest\.fixture")
# 测试文件可以**显式声明**它不写真库：<!-- attest:no-db-writes reason="…" -->
# 为什么是显式标记而不是启发式：写库动作是**文本**上看出来的（insert/update/delete），
# 而"这个文件其实不写库"只有作者知道 —— 猜（看有没有 mock 掉 db 层）既可能猜错，
# 又把猜的结果藏起来。声明式的豁免带理由、理由进报告 ⇒ 可评审。
# 跟判定点的豁免（attest:waive）一个路子：理由必填，缺理由就是错。
# 标记写在**测试文件**里 ⇒ 两种注释形式都认：代码里的 /* … */ 与 markdown 里的 <!-- … -->。
_NO_DB_WRITES_RE = re.compile(
    r"(?:<!--|/\*)\s*attest:no-db-writes\s+reason=\"(?P<reason>[^\"]*)\""
    r"\s*(?:-->|\*/)")
# 字面量的固定等待（flaky 的来源）
#
# 只算**正时长**的等待：sleep(0) / sleep(0.0) 是「让出事件循环一次」，
# 不引入时间依赖，不是 flaky 源（实测：把 sleep(0) 判成固定等待会把
# 几十处「让出一次」的正常写法全挑出来，噪声压过真问题）。
_FIXED_WAIT_RE = re.compile(
    r"sleep\(\s*(?!0(?:\.0+)?\s*[,)])[\d.]|"
    r"setTimeout\(\s*['\"]?(?!0(?:\.0+)?\s*[,)])[\d.]|"
    r"waitForTimeout\(\s*(?!0(?:\.0+)?\s*[,)])[\d.]")

# 显式豁免：这个文件里的固定等待是有意为之（理由必填，进报告）
_NO_FIXED_WAIT_RE = re.compile(
    r"(?:<!--|/\*)\s*attest:fixed-wait\s+reason=\"(?P<reason>[^\"]*)\""
    r"\s*(?:-->|\*/)")

# 会被当成「固定等待」的调用名（sleep 家族）
_SLEEP_CALL_NAMES = frozenset(
    {"sleep", "setTimeout", "waitForTimeout", "wait_for_seconds"})


def _numeric_seconds(node: ast.AST) -> float | None:
    """调用参数是不是一个正的数字字面量（固定时长）；是则返回该值。"""
    if not isinstance(node, ast.Call) or not node.args:
        return None
    func = node.func
    name = None
    if isinstance(func, ast.Attribute):
        name = func.attr
    elif isinstance(func, ast.Name):
        name = func.id
    if name not in _SLEEP_CALL_NAMES:
        return None
    arg = node.args[0]
    if isinstance(arg, ast.Constant) and isinstance(arg.value, (int, float)):
        return float(arg.value)
    return None


def _loop_body_calls(tree: ast.AST) -> set[int]:
    """轮询循环体里的调用行号集合。

    while/for 体内的 sleep 是**退避间隔**（外层循环按条件退出）⇒ 不算固定等待：
    它不引入时间依赖，不会让测试变 flaky。
    """
    inside: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.While, ast.For, ast.AsyncFor)):
            continue
        for stmt in node.body:
            for child in ast.walk(stmt):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef,
                                     ast.ClassDef)):
                    continue  # 嵌套函数体不算循环内
                if isinstance(child, ast.Call):
                    inside.add(child.lineno)
    return inside


def fixed_waits_in_python(text: str) -> list[tuple[int, str]]:
    """Python 文件里的固定等待：[(行号, 源码片段)]。

    - 只认正时长（sleep(0) 是让出一次事件循环，没有时间依赖）；
    - 轮询循环体内的 sleep（退避间隔）放行；
    - 文档字符串/注释里的 "sleep(0.5" 不算（AST 只看真实调用）。
    """
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    loop_calls = _loop_body_calls(tree)
    out: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        seconds = _numeric_seconds(node)
        if seconds is None or seconds <= 0:
            continue
        if node.lineno in loop_calls:
            continue
        snippet = ast.get_source_segment(text, node) or "sleep(...)"
        out.append((node.lineno, snippet.strip()))
    return out


# TS/JS 侧：轮询循环体内的 sleep 是**退避间隔**，不算固定等待。
#
# **为什么 TS 侧要单独做**（2026-12-20）：Python 侧靠 AST 判循环体，
# TS 侧原来只有一条正则 ⇒ `while (!cond) { await sleep(5); }` 这种
# **标准轮询写法**被报成固定等待。实测踩到：两个真实文件里的
# `waitUntil` / `while (!events.some(...))` 轮询都被误报 ⇒
# 报告里出现"2 处固定等待"，而那两处恰恰是**正确写法**。
# 误报比漏报更伤 —— 它让人不再相信整份报告。
#
# 判据：调用点在 `while` / `for` / `do-while` 的**循环体**里 ⇒ 放行。
# 用花括号配对找循环体范围（跳过字符串与注释，偏移量保持不变）。
_TS_LOOP_RE = re.compile(
    r"\b(?:while|for)\s*\(", re.M)


def _ts_loop_body_spans(text: str) -> list[tuple[int, int]]:
    """TS/JS 里所有循环体的字符区间 [(起, 止)]（半开区间）。

    实现：找到 `while (` / `for (`，配平括号找到循环头，
    再从循环头后找第一个 `{`，配平花括号得到循环体范围。
    跳过字符串与注释（用 `code_strip.strip_js_code`，它保持偏移量不变）。
    """
    blanked = strip_js_code(text)
    spans: list[tuple[int, int]] = []
    for m in _TS_LOOP_RE.finditer(blanked):
        # 循环头：从 `(` 开始配平
        depth = 0
        i = m.end() - 1
        while i < len(blanked):
            if blanked[i] == "(":
                depth += 1
            elif blanked[i] == ")":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        else:
            continue
        head_end = i + 1
        # 循环体：第一个 `{` 到配平的 `}`
        j = text.find("{", head_end)
        if j < 0:
            continue
        depth = 0
        k = j
        while k < len(blanked):
            c = blanked[k]
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    break
            k += 1
        else:
            continue
        spans.append((j, k + 1))
    return spans


def fixed_waits_in_ts(text: str) -> list[tuple[int, str]]:
    """TS/JS 文件里的固定等待：[(行号, 源码片段)]。

    - 只算**正时长**的字面量等待；
    - **轮询循环体内的等待放行**（退避间隔，不是时间依赖）；
    - 字符串与注释里的 "sleep(0.5" 不算（先 strip 再匹配）。
    """
    blanked = strip_js_code(text)
    spans = _ts_loop_body_spans(text)
    out: list[tuple[int, str]] = []
    for mm in _FIXED_WAIT_RE.finditer(blanked):
        if any(a <= mm.start() < b for a, b in spans):
            continue
        line = blanked[:mm.start()].count("\n") + 1
        snippet = text[mm.start():mm.end()].strip()
        out.append((line, snippet))
    return out


def check_test_hygiene(m: Module) -> Check:
    """测试卫生：固定等待（flaky 源）与不清理（残留源）。

    写库动作是文本上看出来的，所以"这个文件其实不写真库"只能由作者声明
    （`<!-- attest:no-db-writes reason="…" -->`）。声明带理由，理由进报告。
    """
    findings: list[str] = []
    sleeps: list[str] = []
    dirty: list[str] = []
    exempted: list[tuple[str, str]] = []
    wait_exempted: list[tuple[str, str]] = []
    for t in m.tests + m.itests:
        try:
            text = t.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rel = str(t.relative_to(m.root))
        wait_waiver = _NO_FIXED_WAIT_RE.search(text)
        if wait_waiver:
            reason = wait_waiver.group("reason").strip()
            if not reason:
                findings.append(
                    f"{rel}：attest:fixed-wait 没给理由 —— "
                    "写清楚这个等待为什么不是 flaky 源"
                )
            else:
                wait_exempted.append((rel, reason))
            continue
        if t.suffix == ".py":
            for line, snippet in fixed_waits_in_python(text):
                sleeps.append(f"{rel}:{line} 固定等待 {snippet!r}")
        else:
            for line, snippet in fixed_waits_in_ts(text):
                sleeps.append(f"{rel}:{line} 固定等待 {snippet!r}")
        waiver = _NO_DB_WRITES_RE.search(text)
        if waiver:
            reason = waiver.group("reason").strip()
            if not reason:
                findings.append(
                    f"{rel}：attest:no-db-writes 没给理由 —— "
                    "写清楚这个文件为什么不留残留")
                continue
            exempted.append((rel, reason))
            continue
        # 方法调用在 strip 后的代码里找、SQL 关键字在**整条字符串字面量**里找
        # ⇒ 见 `_has_db_write` / `_sql_write_in_strings` 的注释。
        if _has_db_write(text, t.suffix):
            code = (strip_py_code(text) if t.suffix == ".py"
                    else strip_js_code(text))
            hook = _AFTER_HOOK_RE.search(code)
            if not _CLEANUP_RE.search(text):
                dirty.append(f"{rel}：有写库动作，没看到任何清理钩子 ⇒ 会留残留")
            elif hook is None:
                dirty.append(f"{rel}：清理只在 before 钩子 ⇒ 跑完仍留最后一轮残留")
            elif not _DESTRUCTIVE_RE.search(code[hook.end():]):
                # 有收场钩子，但钩子里没有清场动作 ⇒ 一样留残留
                dirty.append(f"{rel}：收场钩子里没有清场动作 ⇒ 跑完仍留残留")
    findings += sleeps[:8]
    findings += dirty[:8]
    if not findings:
        msg = "没有固定等待，也没发现不清理的写库测试"
        ev: list[str] = []
        if exempted:
            ev = [f"{rel}：attest:no-db-writes — {reason}" for rel, reason in exempted]
            shown = "；".join(f"{rel}（{reason}）" for rel, reason in exempted[:3])
            more = f"等 {len(exempted)} 处" if len(exempted) > 3 else ""
            msg += f"（{len(exempted)} 个文件声明了 attest:no-db-writes：{shown}{more}）"
        return Check("hygiene", "测试卫生（不留残留、不靠 sleep）", "pass", msg, ev)
    status = "fail" if dirty else "warn"
    ev = (findings[:8]
          + [f"{rel}：attest:no-db-writes — {reason}" for rel, reason in exempted]
          + [f"{rel}：attest:fixed-wait — {reason}" for rel, reason in wait_exempted])
    return Check("hygiene", "测试卫生（不留残留、不靠 sleep）", status,
                 f"{len(sleeps)} 处固定等待、{len(dirty)} 处不清理的写库测试",
                 ev[:10],
                 "固定等待 ⇒ 换成等结果（等条件成立）；"
                 "不清理 ⇒ 测试要自己收场（after 钩子清干净），"
                 "否则共享库里留的残留会让下一个测试看到别人的数据；"
                 "确实不写库的文件 ⇒ 声明 attest:no-db-writes 并写清理由")


def check_reproducibility(runs: list[dict], *, tests_found: bool = True,
                          tests_ran: bool = True) -> Check:
    """测试结果可复现 —— 同一套测试跑两次，结论必须一致。

    资深测试开发专家交付前必查 flaky：跑一次绿不代表每次都绿。
    attest 原来只跑一次 ⇒ 一次绿一次红的套件被判「测试全绿」，那是假绿。

    判法（只看**两次结论**，不看次数）：
    - 两次结论一致（都绿，或都红在同一个用例上）⇒ 通过。
    - 两次结论不一致（一次绿一次红，或红的用例不同）⇒ **不稳定** ⇒ 阻塞项，
      并点名是哪几个用例在两次之间翻了。
    - 没跑过（没有测试文件 / 车道没跑起来）⇒ **未实测**（不是通过）。
    - 只跑了一次 ⇒ **未实测** —— 判不了就说判不了。

    **没跑过 ≠ 跑了没红**：前者说「压根没测」，后者说「测了，全绿」——
    措辞混了，读者会把「没测」读成「测过了没问题」。

    比较的是**用例集合**，不是失败个数：两次都失败 1 个用例但不是同一个，
    那是两个不同的不稳定信号，不能当成一致。
    """
    if not tests_found:
        return Check("reproducible", "测试结果可复现", "untested",
                     "没有找到任何测试文件 —— 判不了结果是否可复现",
                     ["模块目录与仓库级 test/ tests/ spec/ 下都没有测试文件"],
                     "先写测试（或用 --test-dir 指到测试目录），再判这条",
                     evidence_kind="untested")
    if not tests_ran:
        return Check("reproducible", "测试结果可复现", "untested",
                     "这次测试没跑起来 —— 判不了结果是否可复现",
                     ["测试命令跑不起来 / 只有真后端车道（要 --include-itest）"],
                     "把项目的 test 命令跑通（能用的 runner + 依赖），再判这条",
                     evidence_kind="untested")
    if not runs or len(runs) < 2:
        return Check("reproducible", "测试结果可复现", "untested",
                     "只跑了一次测试 —— 判不了结果是否可复现",
                     ["需要同一套测试车道跑至少两次，比较两次的结论"],
                     "用 --repeat 2（或更多）跑两遍；这是资深测试开发专家查 flaky 的必做项",
                     evidence_kind="untested")

    # 车道跑不起来 ⇒ 两次都没结论 ⇒ 判不了，不是「可复现」
    if any(not r.get("notes") and not r.get("failed")
           and r.get("setup_errors") for r in runs):
        ev = [e for r in runs for e in r.get("setup_errors", [])][:10]
        return Check("reproducible", "测试结果可复现", "untested",
                     "测试车道没跑起来 —— 判不了结果是否可复现",
                     ev or ["测试车道这次没跑起来"],
                     "先把环境/输出准备好（能用的 runner、能认出的输出格式），再判可复现性",
                     evidence_kind="untested")

    sets = [frozenset(r.get("failed", [])) for r in runs]
    if len(set(sets)) == 1:
        return Check("reproducible", "测试结果可复现", "pass",
                     f"{len(runs)} 次运行结论一致",
                     [f"第 {i + 1} 次：{'失败用例 ' + str(len(s)) if s else '无失败用例'}"
                      for i, s in enumerate(sets)],
                     evidence_kind="executed")

    # 结论不一致 ⇒ 点名翻了的用例
    only_first = sorted(set(sets[0]) - set(sets[1]))
    only_second = sorted(set(sets[1]) - set(sets[0]))
    ev = [f"第 1 次失败、第 2 次不失败：{x}" for x in only_first]
    ev += [f"第 1 次不失败、第 2 次失败：{x}" for x in only_second]
    return Check("reproducible", "测试结果可复现", "fail",
                 f"{len(runs)} 次运行结论不一致 —— 有不稳定用例",
                 ev[:10],
                 "先定位不稳定用例（隔离跑它、去掉共享状态与固定等待），"
                 "再判交付 —— flaky 的套件不能交付",
                 evidence_kind="executed")


def check_failure_diagnostics(failed: list[str], *, tests_found: bool = True,
                              tests_ran: bool = True) -> Check:
    """失败信息可定位 —— 失败要带**期望值与实际值**，不能只报「用例失败」。

    资深测试开发专家读失败报告的第一反应是「期望什么、实际什么」——
    缺了这个，看报告的人得自己去翻源码才知道坏在哪。

    判法（对**这次真的失败**的用例）：
    - 每条失败都带上了实际值与期望值 ⇒ 通过；
    - 有失败但看不出差异 ⇒ 提醒（不是阻塞）：报告里那条信息要人自己去查；
    - 没跑过（没有测试文件 / 车道没跑起来）⇒ 判不了（未实测）；
    - 跑了但没红 ⇒ 判不了（未实测）—— 没红就没有失败信息可查。

    **没跑过 ≠ 跑了没红**：「没有失败用例」这四个字留给**真的跑了且全绿**那种
    情况（`check_tests_green` 的通过文案也是它）。压根没跑的时候说这句，
    会被读成「跑过了，没失败」—— 那正是这个工具要防的假绿。

    认「带了差异」的特征：比较式（`3 == 99`、`Expected: 3`、`expected 3 but got 99`）
    或错误类型名（`AssertionError`、`TypeError`…）。
    """
    if not tests_found:
        return Check("failure-diagnostics", "失败信息可定位", "untested",
                     "没有找到任何测试文件 —— 没有失败信息可查",
                     ["模块目录与仓库级 test/ tests/ spec/ 下都没有测试文件"],
                     "先写测试（或用 --test-dir 指到测试目录），再判这条",
                     evidence_kind="untested")
    if not tests_ran:
        return Check("failure-diagnostics", "失败信息可定位", "untested",
                     "这次测试没跑起来 —— 没有失败信息可查",
                     ["测试命令跑不起来 / 只有真后端车道（要 --include-itest）"],
                     "把项目的 test 命令跑通（能用的 runner + 依赖），再判这条",
                     evidence_kind="untested")
    if not failed:
        return Check("failure-diagnostics", "失败信息可定位", "untested",
                     "这次没有失败用例 —— 没有失败信息可查",
                     ["测试全绿 ⇒ 没有失败输出可核对"],
                     "等测试红了再看这条；这条只在**真的失败**时才有话说",
                     evidence_kind="untested")

    # 带差异的特征：比较式 / 期望实际对照 / 错误类型
    detail_re = re.compile(
        r"==|!=|>=|<=|=>|Expected|expected|actual|Actual|got\b|"
        r"AssertionError|TypeError|ValueError|ReferenceError|RangeError|"
        r"KeyError|TimeoutError|Error:")
    vague: list[str] = []
    for f in failed:
        # 去掉用例名与文件名前缀，只看剩下的报错详情
        tail = f.split("|", 1)[1] if "|" in f else f
        if not detail_re.search(tail):
            vague.append(f)

    if not vague:
        return Check("failure-diagnostics", "失败信息可定位", "pass",
                     f"{len(failed)} 个失败用例都带上了期望值与实际值",
                     [f.split("|", 1)[-1].strip() for f in failed[:10]],
                     evidence_kind="executed")
    return Check("failure-diagnostics", "失败信息可定位", "warn",
                 f"{len(vague)}/{len(failed)} 个失败用例看不出期望值与实际值",
                 vague[:10],
                 "失败信息里带上期望值与实际值（断言自带，或自己抛错时写清"
                 "「期望 X，实际 Y」）—— 否则读报告的人得自己去翻源码",
                 evidence_kind="executed")


def _python_has_own_coverage_gate(m: Module, root: Path) -> bool:
    """Python 仓自己有没有覆盖率闸（Makefile / tox 里的 cov 目标）。

    有 ⇒ 走 `run_gates`（那是仓库自己的口径，认它的结论）；
    没有 ⇒ 走 `run_python_coverage`（我们用 pytest-cov 采覆盖率）。
    """
    for _ws, _name, _cmd, _body in _python_script_targets(root, "cov"):
        return True
    return False


def check_tests_green(failed: list[str],
                     setup_errors: list[str] | None = None,
                     tests_found: bool = True,
                     tests_ran: bool = True) -> Check:
    """R0 测试全绿 —— 测试红着就没有"达到交付条件"可言。

    只认**断言失败**（FAILED）。setup 报错（fixture/环境没就绪，例：连不上
    PG）不是断言失败 —— 那是"环境没准备好"，判 skipped 并说清缺什么。

    **一个测试文件都没找到**时判 skipped（不是 pass）—— 之前这里直接
    返回"没有失败用例"⇒ pass，于是零测试的模块被判"达到交付条件"。
    找到测试文件但这次没跑起来（runner 缺失 / 只有真后端车道）同样判不了。
    """
    setup_errors = setup_errors or []
    if not tests_found:
        return Check("tests-green", "测试全绿", "skipped",
                     "没有找到任何测试文件 —— 无法判定测试是否绿",
                     ["模块目录与仓库级 test/ tests/ spec/ 下都没有测试文件"],
                     "先写测试（或用 --test-dir 指到测试目录），再判交付",
                     evidence_kind="untested")
    if not tests_ran:
        return Check("tests-green", "测试全绿", "skipped",
                     "找到测试文件但这次一个都没跑起来 —— 无法判定测试是否绿",
                     ["测试命令跑不起来 / 只有真后端车道（要 --include-itest）"],
                     "把项目的 test 命令跑通（能用的 runner + 依赖），再判交付",
                     evidence_kind="untested")
    if not failed:
        if setup_errors:
            # 措辞要准：setup_errors 里不全是"环境没就绪"，也可能是
            # "runner 退出码非 0 但输出格式认不出" —— 说成"setup 报错"会误导。
            env_like = [e for e in setup_errors
                        if ("环境没就绪" in e or "跑不起来" in e
                            or "超时" in e or "车道没跑起来" in e)]
            other = [e for e in setup_errors if e not in env_like]
            if other and not env_like:
                detail = (f"{len(other)} 个测试文件这次没测出来 —— "
                          f"无法判定测试是否绿")
            else:
                detail = (f"{len(setup_errors)} 个用例 setup 报错（环境/依赖没就绪）"
                          f" —— 不是断言失败，判不了")
            return Check("tests-green", "测试全绿", "skipped",
                         detail,
                         setup_errors[:10],
                         "先把环境/输出准备好（能用的 runner、能认出的输出格式），"
                         "再判测试绿不绿",
                         evidence_kind="executed")
        return Check("tests-green", "测试全绿", "pass", "没有失败用例",
                     evidence_kind="executed")
    return Check("tests-green", "测试全绿", "fail",
                 f"{len(failed)} 个用例失败"
                 + (f"（另有 {len(setup_errors)} 个用例 setup 报错，"
                    f"环境没就绪）" if setup_errors else ""),
                 failed[:10],
                 "先修到全绿 —— 红的测试不能交付",
                 evidence_kind="executed")


# Python 模块级 def/class（公开的）—— Python 的"导出"
_PY_EXPORT_RE = re.compile(
    r"^(?:async\s+)?(def|class)\s+([A-Za-z_][A-Za-z0-9_]*)"
    r"\s*(\([^)]*\))?", re.M)
# 生成代码（protobuf / grpc）—— 不是人写的逻辑
_PY_GENERATED_RE = re.compile(r"_pb2(_grpc)?\.pyi?$")
# 抽象基类/协议 ⇒ 接口，不是逻辑（对应 TS 侧排除 interface/type）
_PY_IFACE_BASES = ("Protocol", "ABC", "ABCMeta", "Generic", "TypedDict")


def python_package_dir(m: Module) -> Path | None:
    """src 布局里的包目录（src/<pkg>/__init__.py）—— 实现在 module_names。"""
    return module_names.python_package_dir(m.base)

def python_test_cmd(m: Module, root: Path) -> tuple[str | None, list[str]]:
    """找 pytest 可执行文件与测试目录。"""
    exe: str | None = None
    for rel in (".venv/bin/pytest", "venv/bin/pytest"):
        cand = root / rel
        if cand.exists():
            exe = str(cand)
            break
    if exe is None and shutil.which("pytest"):
        exe = shutil.which("pytest")
    tests: list[str] = []
    # pyproject 的 testpaths
    for name in ("pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini"):
        f = root / name
        if not f.exists():
            continue
        txt = f.read_text(encoding="utf-8", errors="replace")
        mm = re.search(r"testpaths\s*=\s*\[([^\]]*)\]", txt)
        if mm:
            tests = [x.strip().strip('"\'') for x in mm.group(1).split(",")
                     if x.strip().strip('"\'')]
        break
    if not tests:
        for cand in ("test", "tests"):
            if (root / cand).is_dir():
                tests = [cand]
                break
    return exe, tests


# pytest 没跑起来的迹象（收集错误 / 缺依赖 / 内部错误）
_PYTEST_DIDNT_RUN_RE = re.compile(
    r"ERROR collecting|ModuleNotFoundError|ImportError while importing|"
    r"INTERNALERROR|no tests ran|unrecognized arguments", re.M)


def _first_pytest_error(out: str) -> str:
    """pytest 输出里第一条能指路的错误（缺哪个模块、哪个文件挂了）。"""
    lines = []
    for ln in out.splitlines():
        s = ln.strip()
        if s.startswith("E "):
            s = s[1:].strip()
        if "ModuleNotFoundError" in s or "ImportError" in s or "No module named" in s:
            lines.append(s[:200])
    # "No module named X" 最能指路 —— 排前面
    for s in lines:
        if "No module named" in s:
            return s
    return lines[0] if lines else ""


def run_python_coverage(m: Module, root: Path, timeout: int = 600
                        ) -> tuple[dict[str, dict], list[str], str]:
    """跑 pytest-cov ⇒ (逐文件覆盖率, 失败用例, 说明)。"""
    exe, tests = python_test_cmd(m, root)
    if not exe:
        return {}, [], [], "没找到 pytest（.venv/bin/pytest 或 PATH 上的 pytest）"
    pkg = python_package_dir(m)
    # **flat 布局也要能测**（2026-12-29 在 attest 自己身上踩到）：
    # `src/<pkg>/__init__.py` 那套只覆盖 src 布局。attest 的生产脚本直接躺在
    # `skills/attest/scripts/` 里（没有 `__init__.py`）⇒ 之前这里直接返回
    # 「没认出 Python 包目录」⇒ 覆盖率车道整条退出 ⇒ **测试一个都没跑**，
    # 而 `_tests_ran` 又因为存在 gate 脚本返回 True ⇒ 「✓ 测试全绿」是假绿。
    # flat 布局下 `--cov=<目录>` 照样能给逐文件覆盖率。
    cov_target = pkg.name if pkg else None
    if pkg is None:
        try:
            rel = m.base.resolve().relative_to(root.resolve())
        except ValueError:
            rel = None
        if rel is not None and any(
                q.suffix in (".py", ".pyi") for q in
                [m.base] + list(m.base.glob("*.py"))):  # 目录本身有 .py
            # **路径形式，不是点号形式**：flat 布局的目录不是 Python 包
            # （没有 `__init__.py`）⇒ `--cov=skills.attest.scripts` 报
            # "Module was never imported"、什么都不采；`--cov=skills/attest/scripts`
            # 按路径才采得到（实测 69 个文件）。
            cov_target = rel.as_posix() or m.base.name
    if not cov_target:
        return {}, [], [], "没认出 Python 包目录（src/<pkg>/__init__.py）"
    import tempfile
    out_dir = tempfile.mkdtemp(prefix="pycov-")
    cmd = [exe, f"--cov={cov_target}", f"--cov-report=json:{out_dir}/cov.json",
           "-q"]
    # **只跑与本模块相关的测试文件**（Culprit 实测：跑全量 113 个文件要
    # ~50 分钟，本机根本跑不完 ⇒ 报告拿不到任何东西）。
    # 模块自己的测试（m.tests）才是「这个模块测到了什么」的答案；
    # 拿不到时退到配置里的 testpaths。
    mod_tests = [p for p in m.tests if p.suffix == ".py"]
    partial = bool(mod_tests)
    if partial:
        cmd += [str(p.relative_to(root)) for p in mod_tests]
    else:
        cmd += tests or ["."]
    if partial:
        # 只跑模块的测试 ⇒ **全仓覆盖率必然低于仓库的门槛**
        # （Culprit 的 .coveragerc 有 fail_under=88，跑 13 个文件必然不达标
        # ⇒ pytest 退出码非 0 ⇒ 报告误判成「测试没跑起来」）。
        # 我们要的是**模块的**覆盖率，不是全仓门槛 ⇒ 这次不适用它。
        cmd.append("--cov-fail-under=0")
    env = child_env()
    # **进度走 stderr**：pytest 整包一次跑完，大仓库上要几分钟、一个字都不印
    # （lumen 实测 240 秒超时）。无缓存（capture_output）⇒ 只能报"开始跑"。
    n_files = len(mod_tests) or len(tests) or 1
    if n_files > 1:      # 1 个文件时那行字是噪声，不印
        print(f"  覆盖率闸门 pytest（{n_files} 个测试文件）…",
              file=sys.stderr, flush=True)
    try:
        r = subprocess.run(cmd, cwd=root, capture_output=True, text=True,
                           encoding="utf-8", timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return {}, [], [], f"pytest 超时（{timeout}s）"
    except FileNotFoundError as e:
        return {}, [], [], f"pytest 跑不起来（{e.filename}）"
    except (PermissionError, OSError) as e:
        return {}, [], [], f"pytest 跑不起来（{e.filename or e}）"
    out = r.stdout + r.stderr
    failed = [ln.strip() for ln in out.splitlines()
              if ln.strip().startswith("FAILED")]
    errors = [ln.strip() for ln in out.splitlines()
              if ln.strip().startswith("ERROR")]
    # pytest 自己没跑起来（收集错误 / 缺依赖 / 参数用错）⇒ 根本没有覆盖率报告。
    # 之前只报「覆盖率报告没解析出来（No such file or directory）」—— 把"仓库缺一个
    # 测试依赖"说成了"覆盖率解析不了"，读者完全不知道该做什么。
    # 实测复现：pallets/itsdangerous 的测试要 freezegun（未声明）⇒ pytest 收集失败
    # ⇒ pytest-cov 没写 cov.json。
    if r.returncode not in (0, 1) or _PYTEST_DIDNT_RUN_RE.search(out):
        reason = _first_pytest_error(out) or f"pytest 退出码 {r.returncode}"
        return {}, failed, errors, f"pytest 没跑起来（{reason}）⇒ 没有覆盖率报告"
    import json as _json
    try:
        data = _json.loads((Path(out_dir) / "cov.json").read_text(
            encoding="utf-8"))
    except FileNotFoundError:
        return {}, failed, errors, ("pytest-cov 没产出覆盖率报告"
                                    "（cov.json 不存在 —— 仓库可能没装 pytest-cov）")
    except (OSError, ValueError) as e:
        return {}, failed, errors, f"覆盖率报告没解析出来（{e}）"
    cov: dict[str, dict] = {}
    for fname, rec in (data.get("files") or {}).items():
        summ = rec.get("summary") or {}
        nb = summ.get("num_branches") or 0
        cb = summ.get("covered_branches") or 0
        missing = set(rec.get("missing_lines") or [])
        cov[fname] = {
            "line": float(summ.get("percent_covered") or 0),
            "branch": (cb / nb * 100) if nb else float(summ.get("percent_covered") or 0),
            "func": float(summ.get("percent_covered") or 0),
            "_uncovered": missing,
            # R12：这条 Python 车道自己构造记录、**不经过** `_merge_coverage` ⇒
            # 「错误路径从未被测试触达」那条判据要的 `uncovered` 必须在这里给。
            # 缺这个键会被判未实测（缺键 ≠ 没有未覆盖行），所以不能省。
            "uncovered": set(missing),
        }
    if partial:
        note = (f"pytest-cov 实跑（{cov_target}，只跑本模块的 {len(mod_tests)} 个"
                f"测试文件 ⇒ 这是**模块级**覆盖率，不是全仓；仓库自己的"
                f"全仓门槛这次不适用）")
    else:
        note = (f"pytest-cov 实跑（{pkg.name}，{len(tests) or 0} 个测试目录）；"
                f"coverage.py 的合并是确定的 ⇒ 一次就够")
    if errors:
        note += f"；另有 {len(errors)} 个用例 setup 报错（环境没就绪，不是断言失败）"
    return cov, failed, errors, note


def _py_class_is_data_shape(text: str, start: int) -> bool:
    """这个类体里**没有任何 def** ⇒ 它只是数据形状（DTO / 响应模型）。

    对应 TS 侧排除 interface/type：纯数据形状的"零引用"是噪声。
    """
    rest = text[start:]
    mm = re.search(r"\n(?=\S)", rest)          # 下一个顶层定义
    body = rest[:mm.start()] if mm else rest
    return not re.search(r"^\s+(async\s+)?def\s", body, re.M)


def python_exports(m: Module) -> dict[str, str]:
    """Python 的导出 = 模块级公开 def/class（排除纯数据类与异常类）。"""
    out: dict[str, str] = {}
    for p in m.sources:
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if _PY_GENERATED_RE.search(p.name):
            continue                      # protobuf/grpc 生成码
        for mm in _PY_EXPORT_RE.finditer(text):
            kind, name = mm.group(1), mm.group(2)
            bases = mm.group(3) or ""
            if name.startswith("_"):
                continue
            if kind == "class":
                if name.endswith(("Error", "Exception")):
                    continue                      # 异常类通常不直接测
                if any(b in bases for b in _PY_IFACE_BASES):
                    continue                      # Protocol/ABC ⇒ 接口
                if _py_class_is_data_shape(text, mm.end()):
                    continue                      # 纯数据形状，不是逻辑
            out.setdefault(name, str(p.relative_to(m.root)))
    return out


def _merge_lane_coverage(cov: dict[str, dict],
                         itest_cov: dict[str, dict] | None = None
                         ) -> dict[str, dict]:
    """单元车道与真后端 itest 车道的覆盖率逐文件并起来（`__all__` 不进）。

    逐文件取大（并集语义）。**未覆盖行取交集**（并集语义的补集）——
    「错误路径从未被测试触达」那条判据要读它；任一侧没有 `uncovered` 键时结果
    也**不带**这个键（缺键 ≠ 没有未覆盖行，那会让整类仓库静默假绿）。
    """
    itest_cov = itest_cov or {}
    merged: dict[str, dict] = {}
    for k, v in cov.items():
        if k == "__all__":
            continue
        merged[k] = dict(v)
    for k, v in itest_cov.items():
        if k == "__all__":
            continue
        cur = merged.get(k)
        if cur is None:
            merged[k] = dict(v)
            continue
        rec = {"line": max(cur["line"], v["line"]),
               "branch": max(cur["branch"], v["branch"]),
               "func": max(cur["func"], v["func"])}
        if "uncovered" in cur and "uncovered" in v:
            rec["uncovered"] = set(cur["uncovered"]) & set(v["uncovered"])
        merged[k] = rec
    return merged


def check_coverage(m: Module, cov: dict, raw_note: str,
                   runner_note: str = "",
                   lane_notes: list[str] | None = None,
                   itest_cov: dict[str, dict] | None = None,
                   itest_notes: list[str] | None = None,
                   min_line: float | None = None,
                   min_branch: float | None = None,
                   repo_threshold: tuple[float | None, float | None] | None = None
                   ) -> Check:
    """R1 核心逻辑测试到位 —— 实测覆盖率。

    覆盖率判定当前只实现 JS/TS 的（node --experimental-test-coverage /
    vitest / jest）。别的语言 ⇒ skipped 并说清，不给假数字。

    门槛归仓库所有：仓库有自己的覆盖率闸门 ⇒ **用仓库的阈值**（它把文件按
    "只测自己那批"分闸，每闸自带阈值）⇒ 通用阈值在这里是错的
    （例：service.ts 行 56%，仓库 service 闸的阈值是 49 ⇒ 仓库认为合格）。
    仓库在 `pyproject.toml` 里声明的 `fail_under` 同样是仓库的口径。

    **没有仓库闸门、又没显式给阈值时判 skipped**（"缺少判据"）——
    通用阈值 80/70 与文档矛盾，且会把仓库明确允许的文件判红。
    要用通用阈值就显式 `--min-line-coverage`。

    真后端（itest）车道的覆盖**并进来**（逐文件取大 = 并集语义），两条车道
    分开报 —— 混成一个数会让人以为是一个口径。
    """
    repo_line, repo_branch = repo_threshold or (None, None)
    thr_line = repo_line if repo_line is not None else min_line
    thr_branch = repo_branch if repo_branch is not None else min_branch
    thr_note = ""
    if thr_line is not None or thr_branch is not None:
        thr_note = (f"行<{thr_line:g}%" if thr_line is not None else "") + \
                   (f" 分支<{thr_branch:g}%" if thr_branch is not None else "")
        thr_note = thr_note.strip()
    lane_notes = lane_notes or []
    itest_cov = itest_cov or {}
    itest_notes = itest_notes or []
    if m.lang == "py":
        if not cov and not lane_notes:
            return Check("coverage", "核心逻辑测试到位", "skipped",
                         raw_note or "没拿到 Python 覆盖率",
                         fix="装 pytest-cov，确认 .venv/bin/pytest 可用",
                         evidence_kind="executed")
        vals = [v for k, v in cov.items() if k != "__all__"]
        avg = sum(v["line"] for v in vals) / len(vals) if vals else 0
        ev = [f"{k}: 行{v['line']:.0f}% 分支{v['branch']:.0f}%"
              for k, v in sorted(cov.items(), key=lambda kv: kv[1]["line"])[:10]
              if k != "__all__"]
        if lane_notes:
            # 仓库自己的闸门 ⇒ 判定看闸门（它的阈值是权威），不套通用阈值
            # 闸门说明的前缀是脚本名（"make coverage: ✗ 未达阈值"）⇒ 用 in 不用
            # startswith —— startswith 永远不匹配 ⇒ 闸门红了也报「全过」
            bad = [x for x in lane_notes if "✗" in x]
            if bad:
                return Check("coverage", "核心逻辑测试到位", "fail",
                             f"仓库自己的覆盖率闸门有 {len(bad)} 个没过",
                             lane_notes + ev[:6],
                             "按闸的阈值补测试（阈值在闸门脚本或 pyproject 里）",
                             evidence_kind="executed")
            return Check("coverage", "核心逻辑测试到位", "pass",
                         "仓库自己的覆盖率闸门全过", lane_notes + ev[:6],
                         evidence_kind="executed")
        if thr_line is None and thr_branch is None:
            return Check("coverage", "核心逻辑测试到位", "skipped",
                         f"仓库没有覆盖率闸门，缺少判据（pytest-cov 实测平均行覆盖 "
                         f"{avg:.0f}%）；通用阈值默认不阻塞",
                         ev,
                         "补测试把低覆盖的文件拉过门槛，或让仓库声明自己的闸门"
                         "（要按通用阈值判就加 --min-line-coverage）",
                         evidence_kind="executed")
        low = [(k, v) for k, v in cov.items()
               if k != "__all__" and _below_threshold(v, thr_line, thr_branch)]
        if low:
            return Check("coverage", "核心逻辑测试到位", "fail",
                         f"平均行覆盖 {avg:.0f}%；{len(low)}/{len(vals)} 个文件"
                         f"低于门槛（{thr_note}）",
                         ev, "补测试把低覆盖的文件拉过门槛",
                         evidence_kind="executed")
        return Check("coverage", "核心逻辑测试到位", "pass",
                     f"平均行覆盖 {avg:.0f}%（pytest-cov 实跑，门槛 {thr_note}）", ev,
                     evidence_kind="executed")
    merged: dict[str, dict] = _merge_lane_coverage(cov, itest_cov)
    itest_lane_note = ""
    if itest_notes:
        itest_lane_note = ("（真后端车道已并入：" + "；".join(itest_notes) + "）")
    elif m.itests:
        itest_lane_note = (f"（另有 {len(m.itests)} 个 itest 真后端用例未计入 "
                           f"本覆盖率 —— 它们的覆盖要跑 --include-itest 才看得到）")
    avg_line = (sum(v["line"] for v in merged.values()) / len(merged)
                if merged else 0)
    avg_branch = (sum(v["branch"] for v in merged.values()) / len(merged)
                  if merged else 0)
    ev = [f"{k}: 行{v['line']:.0f}% 分支{v['branch']:.0f}% 函数{v['func']:.0f}%"
          for k, v in sorted(merged.items(), key=lambda kv: kv[1]["line"])[:10]]
    if lane_notes:
        # 仓库自己的闸门 ⇒ 判定看闸门（它的阈值是权威），不套通用阈值。
        # 闸门的退出码就是结论 —— 哪怕它的覆盖率表没被解析出来。
        # 闸门说明的前缀是脚本名（"make coverage: ✗ 未达阈值"）⇒ 用 in 不用
        # startswith —— startswith 永远不匹配 ⇒ 闸门红了也报「全过」
        bad = [x for x in lane_notes if "✗" in x]
        if bad:
            return Check("coverage", "核心逻辑测试到位", "fail",
                         f"仓库自己的覆盖率闸门有 {len(bad)} 个没过"
                         + (f"（平均行覆盖 {avg_line:.0f}% / 分支 {avg_branch:.0f}%）"
                            if merged else "")
                         + " " + itest_lane_note,
                         lane_notes + ev[:6],
                         "按闸的阈值补测试（阈值在脚本命令里）",
                         evidence_kind="executed")
        return Check("coverage", "核心逻辑测试到位", "pass",
                     "仓库自己的覆盖率闸门全过"
                     + (f"（平均行覆盖 {avg_line:.0f}% / 分支 {avg_branch:.0f}%）"
                        if merged else "")
                     + " " + itest_lane_note,
                     lane_notes + ev[:6],
                     evidence_kind="executed")
    if not merged:
        # 覆盖率没拿到时，**真后端车道的状态仍要说出来**（别把它连同
        # 说明一起吞掉 —— 那是本次判定里唯一的真后端证据）
        extra = ("；真后端车道：" + "；".join(itest_notes)) if itest_notes else ""
        return Check("coverage", "核心逻辑测试到位", "skipped",
                     (raw_note or "没能拿到覆盖率") + " " + runner_note + extra,
                     itest_notes,
                     fix="先让模块的测试能独立跑起来",
                     evidence_kind="executed")
    if thr_line is None and thr_branch is None:
        # 没有仓库闸门、也没显式阈值 ⇒ 缺少判据，不拿通用阈值判 fail
        return Check("coverage", "核心逻辑测试到位", "skipped",
                     f"仓库没有覆盖率闸门，缺少判据（实测平均行覆盖 "
                     f"{avg_line:.0f}% / 分支 {avg_branch:.0f}%）；"
                     f"通用阈值默认不阻塞" + " " + runner_note
                     + " " + itest_lane_note,
                     ev,
                     "补测试把低覆盖的文件拉过门槛，或让仓库声明自己的闸门"
                     "（要按通用阈值判就加 --min-line-coverage）",
                     evidence_kind="executed")
    low = [(k, v) for k, v in merged.items()
           if _below_threshold(v, thr_line, thr_branch)]
    if low:
        return Check("coverage", "核心逻辑测试到位", "fail",
                     f"平均行覆盖 {avg_line:.0f}% / 分支 {avg_branch:.0f}%；"
                     f"{len(low)}/{len(merged)} 个文件低于门槛（{thr_note}）"
                     + " " + runner_note + " " + itest_lane_note,
                     ev, "补测试把低覆盖的文件拉过门槛",
                     evidence_kind="executed")
    return Check("coverage", "核心逻辑测试到位", "pass",
                 f"平均行覆盖 {avg_line:.0f}% / 分支 {avg_branch:.0f}%"
                 f"（门槛 {thr_note}）"
                 + " " + runner_note + " " + itest_lane_note, ev,
                 evidence_kind="executed")


def _below_threshold(v: dict, thr_line: float | None,
                     thr_branch: float | None) -> bool:
    """这个文件的覆盖率低于门槛吗。"""
    if thr_line is not None and v["line"] < thr_line:
        return True
    if thr_branch is not None and v["branch"] < thr_branch:
        return True
    return False


_EXPORT_FN_RE = re.compile(
    r"^\s*export\s+(?:default\s+)?(?:async\s+)?"
    r"(function|const|let|var|class|interface|type|enum)\s+"
    r"([A-Za-z_$][\w$]*)", re.M)


def module_exports(m: Module,
                   kinds: tuple[str, ...] | None = None) -> dict[str, str]:
    """模块的导出（默认排除只存在于编译期的 type/interface）。

    kinds 可限定只取某几类（"function" ⇒ 只取函数/类）。
    """
    out: dict[str, str] = {}
    for p in m.sources:
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for mm in _EXPORT_FN_RE.finditer(text):
            kind, name = mm.group(1), mm.group(2)
            if kind in _TYPE_ONLY:
                continue
            if kinds and kind not in kinds:
                continue
            out.setdefault(name, str(p.relative_to(m.root)))
    return out


def _classify_uncovered_exports(exports: dict[str, str], test_text: str,
                                prod_text: str) -> tuple[list[str], list[str]]:
    """把「测试里没引用」的导出分成两类。

    返回 (被别处调用但没测, 全仓没人用)。

    `prod_text` 必须是**排除模块自身源码**后的全仓非测试源码 ——
    导出的定义处当然含它自己的名字，不排除的话每个导出都会匹配上。
    """
    dead: list[str] = []
    unused: list[str] = []
    for nm, where in sorted(exports.items()):
        if re.search(r"\b" + re.escape(nm) + r"\b", test_text):
            continue
        if prod_text and re.search(r"\b" + re.escape(nm) + r"\b", prod_text):
            dead.append(f"{nm}（{where}）— 被别处调用，但没有测试引用")
        else:
            unused.append(f"{nm}（{where}）— 全仓都没有调用点")
    return dead, unused


def _check_py_exports(m: Module, root: Path) -> Check:
    """Python 导出（模块级 def/class）在测试里零引用 ⇒ 点名。

    **两种"没引用"分开报**（2026-12-20）：被别处调用但没测 ⇒ 补测试；
    全仓没人用 ⇒ 删掉。
    """
    exports = python_exports(m)
    if not exports:
        return Check("uncovered-exports", "导出的逻辑都有测试", "skipped",
                     "这个模块没有公开的 def/class",
                     evidence_kind="untested")
    _, test_dirs = python_test_cmd(m, root)
    test_text = ""
    for d in test_dirs:
        for p in sorted((root / d).rglob("*.py")) if (root / d).is_dir() else []:
            if re.search(r"(^|/)(test_[^/]+|[^/]+_test)\.py$", str(p)):
                try:
                    test_text += p.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    pass
    # 仓库级测试目录（test/ tests/ spec/）里的用例也算
    for p in m.repo_tests:
        if p.suffix != ".py":
            continue
        try:
            test_text += p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass
    # 模块目录内 colocated 的测试（src/pkg/test_mod.py）也要算 ——
    # Python 的惯例就是把测试放在包旁边，之前只扫 test/ tests/ ⇒
    # 这类仓库的所有公开 def/class 都被误判成"零引用"（与 TS 分支不一致）。
    for p in m.tests + m.itests:
        if p.suffix != ".py":
            continue
        try:
            test_text += p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass
    if not test_text:
        return Check("uncovered-exports", "导出的逻辑都有测试", "skipped",
                     "没找到 Python 测试文件（test/ 或 tests/ 下没有 test_*.py）",
                     evidence_kind="untested")
    # 全仓非测试源码（排除模块自身）⇒ 分辨「没人用」与「被用但没测」
    own = {str(p.relative_to(root)) for p in m.sources}
    prod_text = ""
    for p in _walk(root, {".py"}):
        rel = str(p.relative_to(root))
        if rel in own:
            continue
        if re.search(r"(^|/)(test_[^/]+|[^/]+_test)\.py$", rel):
            continue
        try:
            prod_text += p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass
    dead, unused = _classify_uncovered_exports(exports, test_text, prod_text)
    if dead or unused:
        parts = []
        if dead:
            parts.append(f"{len(dead)} 个导出被别处调用但没有测试")
        if unused:
            parts.append(f"{len(unused)} 个导出全仓没有调用点")
        return Check("uncovered-exports", "导出的逻辑都有测试", "fail",
                     "；".join(parts), (dead[:8] + unused[:8]),
                     "被别处调用的补测试；全仓没有调用点的确认是不是公开 API，"
                     "不是就删掉")
    return Check("uncovered-exports", "导出的逻辑都有测试", "pass",
                 f"{len(exports)} 个公开 def/class 都有测试引用")


def check_uncovered_exports(m: Module, idx: RepoIndex) -> Check:
    """R2 导出的运行时逻辑有没有被测到。

    **两种"没引用"要分开**（2026-12-20 修的误报）：

    | 情况 | 含义 | 该做什么 |
    |---|---|---|
    | 测试里零引用，**别处引用了** | 有人用，但没测 | 补测试 |
    | 测试里零引用，**全仓都没引用** | 没人用 | 删掉（或确认是公开 API） |

    原来两种混在一起报"零引用" ⇒ 读者只能猜"是没测还是没人用"。
    实测踩到：`resolvePromptMemoryValues` 在 `chat/prompt-options.ts` 与
    `chat/service.ts` 里被调，但**测试里没引用** ⇒ 报出来让人以为它没人用。
    现在分开报：**"没人用"才是删的候选，"被用但没测"是补测试的候选**。
    """
    if m.lang == "py":
        return _check_py_exports(m, m.root)
    # 只查函数/类 —— 常量（阈值、前缀、维度）本来就没人直接测
    exports = module_exports(m, kinds=("function", "class"))
    support_names = set()
    for sp in m.support:
        try:
            support_names |= set(re.findall(
                r"^\s*export\s+(?:async\s+)?(?:function|const|class)\s+"
                r"([A-Za-z_$][\w$]*)",
                sp.read_text(encoding="utf-8", errors="replace"), re.M))
        except OSError:
            pass
    exports = {k: v for k, v in exports.items() if k not in support_names}
    if not exports:
        return Check("uncovered-exports", "导出的逻辑都有测试", "skipped",
                     "这个模块没有导出的函数/类",
                     evidence_kind="untested")
    test_text = ""
    # 仓库级测试目录（test/ tests/ spec/）里的用例也算 —— 之前只看模块
    # 目录内的测试 ⇒ 标准 test/ 布局的仓库被误判成"导出零引用"
    for t in m.tests + m.itests + m.repo_tests:
        try:
            test_text += t.read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass
    # 全仓非测试源码：用来分辨「没人用」与「被用但没测」。
    # **要排除模块自己的源码** —— 导出的定义处当然含它自己的名字，
    # 不排除的话每个导出都会匹配上 ⇒ 全被判成「被用但没测」。
    own = {str(p.relative_to(m.root)) for p in m.sources}
    prod_text = ""
    for rel, text in getattr(idx, "texts", ()):  # (相对路径, 源码文本)
        if rel in own:
            continue
        if re.search(r"\.(test|spec)\.", rel) or rel.endswith("_test.go"):
            continue
        prod_text += text
    dead, unused = _classify_uncovered_exports(exports, test_text, prod_text)
    if dead or unused:
        parts = []
        if dead:
            parts.append(f"{len(dead)} 个导出被别处调用但没有测试")
        if unused:
            parts.append(f"{len(unused)} 个导出全仓没有调用点")
        ev = dead[:8] + unused[:8]
        fix = ("被别处调用的补测试；全仓没有调用点的确认是不是公开 API，"
               "不是就删掉")
        return Check("uncovered-exports", "导出的逻辑都有测试", "fail",
                     "；".join(parts), ev, fix)
    return Check("uncovered-exports", "导出的逻辑都有测试", "pass",
                 f"{len(exports)} 个运行时导出都有测试引用")


def check_test_strength(m: Module, args) -> Check:
    """测试强度：把源码改坏，看测试会不会红（变异测试的轻量版）。

    覆盖率只说明代码被执行过，不说明断言会失败 —— 一个"杀不死缺陷"的
    测试套件，覆盖率再高也不说明问题。这一条回答的是
    **这套测试能不能发现缺陷**。

    默认**不跑**（要复制工作区并多次跑测试，很贵）⇒ 默认状态是"未实测"。
    判据不设分数线（杀不杀得死多少算够，门槛归项目）：
        0 个杀死 ⇒ ✗ 这套测试发现不了这类缺陷
        部分存活 ⇒ · 有杀不死的点（列出位置）
        全部杀死 ⇒ ✓（但样本有限 ⇒ 不等于"这套测试够强"）
    """
    if not getattr(args, "mutation_check", False):
        return Check("test-strength", "测试能发现缺陷", "skipped",
                     "未实测：加 --mutation-check 才会把源码改坏再跑测试"
                     "（要复制工作区并多次跑测试，很贵）",
                     evidence_kind="untested")
    root = m.root
    # runner 与测试文件（相对工作区）
    if m.lang == "py":
        exe, ptests = python_test_cmd(m, root)
        if not exe:
            return Check("test-strength", "测试能发现缺陷", "skipped",
                         "没找到 pytest ⇒ 没法跑测试 ⇒ 这项没法测",
                         evidence_kind="untested")
        runner: list[str] = [exe]
        test_rels = list(ptests or ["."])
        ws_rel = "."
        src_base = root
    else:
        if not m.workspace:
            return Check("test-strength", "测试能发现缺陷", "skipped",
                         "没有 package.json ⇒ 认不出项目自己的测试命令",
                         evidence_kind="untested")
        prefix, _script = project_test_cmd(m)
        runner = list(prefix)
        ws_rel = str(m.workspace.relative_to(root)) or "."
        test_rels = [str(t.relative_to(m.workspace)) for t in m.tests]
        src_base = m.workspace
    if not test_rels:
        return Check("test-strength", "测试能发现缺陷", "skipped",
                     "这个模块没有测试文件 ⇒ 无从判断测试能不能发现缺陷",
                     evidence_kind="untested")

    # 优先改**测试碰过的**源码 —— 改动落在没人碰的代码上，变异多半会活下来，
    # 那是覆盖问题不是测试强度问题。
    test_text = ""
    for t in m.tests:
        try:
            test_text += t.read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass

    def _rank(p: Path) -> tuple[int, str]:
        stem = p.stem
        touched = 0 if (stem and stem in test_text) else 1
        return (touched, str(p))

    srcs = sorted(m.sources, key=_rank)
    source_rels = []
    for p in srcs[:40]:
        try:
            source_rels.append(str(p.relative_to(src_base)))
        except ValueError:
            continue

    res = mutation_check.run_mutation_check(
        repo=root, ws_rel=ws_rel, source_rels=source_rels,
        test_rels=test_rels, runner=runner, max_mutants=6,
        timeout=getattr(args, "mutation_timeout", 120),
        classify=_classify_run)
    attempted = res["attempted"]
    killed = res["killed"]
    unknown = res["unknown"]
    survivors = res["survivors"]
    notes = res["notes"]
    ev = [f"{s['where']}  {s['kind']}（{s['change']}）—— 改了它测试还是绿的"
          for s in survivors]
    if res["timeouts"]:
        ev.append(f"其中 {res['timeouts']} 个是超时（也算发现了，但值得看一眼）")
    if unknown:
        ev.append(f"{unknown} 个判不了（环境没就绪 / 输出格式认不出）"
                  f"—— 既不算杀死，也不算存活")
    ev += notes
    if attempted == 0:
        return Check("test-strength", "测试能发现缺陷", "skipped",
                     "没跑起来：" + ("；".join(notes) or "没有可注入的变异点"),
                     ev, evidence_kind="untested")
    # 判不了的算"未实测"，不是"杀死"也不是"存活" —— 拿退出码非 0 就说
    # "杀死了"是假绿（环境错误、runner 输出认不出，都会被算成杀死）。
    if killed == 0 and not survivors:
        return Check("test-strength", "测试能发现缺陷", "skipped",
                     f"{attempted} 个变异点都没跑出可判定的结果"
                     f"（{unknown} 个判不了）",
                     ev, "让测试能跑出可解析的结果，再判这条",
                     evidence_kind="untested")
    if killed == 0:
        return Check("test-strength", "测试能发现缺陷", "fail",
                     f"{attempted} 个变异点全部杀不死 ⇒ 这套测试发现不了这类缺陷",
                     ev, "给这些点补断言：改动后用例应该红", evidence_kind="executed")
    if survivors or unknown:
        return Check("test-strength", "测试能发现缺陷", "warn",
                     f"{killed}/{attempted} 个变异被杀死，{len(survivors)} 个杀不死"
                     + (f"，{unknown} 个判不了" if unknown else "")
                     + "（杀不杀得死多少算够，门槛归项目）",
                     ev, "给杀不死的点补断言，或确认那些行为没测到也无所谓",
                     evidence_kind="executed")
    return Check("test-strength", "测试能发现缺陷", "pass",
                 f"{killed}/{attempted} 个变异全部被测试杀死"
                 f"（样本有限 ⇒ 不等于“这套测试够强”）",
                 ev, evidence_kind="executed")


# 模块里出现租户字段 ⇒ 这个模块是租户隔离的（否则不要求租户列）
_TENANT_HINT_RE = re.compile(r"\b(tenant_id|tenantId|tenant|org_id|orgId|"
                             r"organization_id|workspace_id)\b")
# 全局配置表 —— 不是业务数据，不要求租户列/唯一约束
_CONFIG_TABLE_RE = re.compile(
    r"(^|_)(config|configs|setting|settings|meta|metadata|migrations|"
    r"schema_version|kv|feature_flag|feature_flags)(_|$)", re.I)
# 日志/追加型表 —— 本来就会重复，不要求唯一约束
_APPEND_TABLE_RE = re.compile(
    r"(^|_)(log|logs|audit|audits|history|trace|event_log|append|append_only|"
    r"journal)(_|$)", re.I)


def check_schema(m: Module, facts: dict) -> Check:
    """R3/R6 表结构 —— 查 PG catalog 的真实结构。

    判的是**自家五条规则**（主键/唯一约束/租户列/RLS/时间戳时区），
    不是"主流" ⇒ 判据名是"表结构基本合规"，证据里说清查了哪几条。

    租户列与唯一约束有豁免：单租户模块（模块里没有租户字段）、
    全局配置表、日志/追加型表 —— 之前无条件要求 ⇒ 单租户仓库必假红。
    """
    if not facts:
        return Check("schema", "表结构基本合规", "skipped",
                     "没连上数据库（或模块不碰 PG）",
                     fix="设好 POSTGRES_URL 再跑",
                     evidence_kind="untested")
    tenant_scoped = False
    for p in m.sources:
        try:
            if _TENANT_HINT_RE.search(
                    p.read_text(encoding="utf-8", errors="replace")):
                tenant_scoped = True
                break
        except OSError:
            continue
    problems: list[str] = []
    ev: list[str] = []
    missing: list[str] = []
    exemptions: list[str] = []
    for tbl, f in facts.items():
        cols = {}
        for c in f["columns"]:
            parts = c.split("\x1f")
            if parts:
                cols[parts[0]] = parts
        if not cols:
            # 表在连的库里没找到 —— 多半是**连错库**了，不是表设计缺陷。
            # 报红会让人去改表设计，而真正的问题在连接串。
            missing.append(tbl)
            continue
        is_config = bool(_CONFIG_TABLE_RE.search(tbl))
        is_append = bool(_APPEND_TABLE_RE.search(tbl))
        # 豁免：单租户模块（没有租户列体系）、全局配置表、日志/追加型表
        # —— 这三类无条件要求租户列/唯一约束 ⇒ 必假红
        exempt = (not tenant_scoped) or is_config or is_append
        why = ("单租户模块，模块里没有租户字段" if not tenant_scoped else
               "全局配置表" if is_config else "追加型表")
        # 主键：pg_indexes.indexdef 里没有 "PRIMARY KEY" 字样（那是 \d 的
        # 输出），主键索引名以 _pkey 结尾
        if not any("_pkey" in ix for ix in f["indexes"]):
            problems.append(f"{tbl}: 没有主键")
        # 租户列（多租户表）
        has_tenant = any(k in cols for k in ("tenant_id", "tenantId", "org_id"))
        if not has_tenant:
            if exempt:
                exemptions.append(f"{tbl}: 租户列（{why}）")
            else:
                problems.append(f"{tbl}: 没有租户列")
        # 唯一约束
        if not any("UNIQUE" in ix for ix in f["indexes"]):
            if exempt:
                exemptions.append(f"{tbl}: 唯一约束（{why}）")
            else:
                problems.append(f"{tbl}: 没有唯一约束（并发写入会落重复行）")
        # 时间戳用 timestamptz（避免时区歧义）
        for name, parts in cols.items():
            dtype = parts[2] if len(parts) > 2 else ""
            if dtype == "timestamp without time zone":
                problems.append(f"{tbl}.{name}: timestamp 没带时区")
        # RLS
        if f["rls"]:
            parts = f["rls"][0].split("\x1f")
            if len(parts) > 1 and parts[0] != "t":
                problems.append(f"{tbl}: 没开 RLS")
            if len(parts) > 2 and parts[1] != "t":
                problems.append(f"{tbl}: RLS 没 FORCE（表 owner 绕过策略）")
        elif f["policies"]:
            problems.append(f"{tbl}: 有策略但 RLS 没开")
        ev.append(f"{tbl}: {len(cols)} 列 / {len(f['indexes'])} 索引 / "
                  f"{len(f['policies'])} 策略 / RLS={f['rls'] or '未开'}")
    checked = ("查了：主键 / 租户列 / 唯一约束 / 时间戳时区 / RLS"
               + ("（本模块是租户隔离的）" if tenant_scoped else "（单租户模块）"))
    if exemptions:
        ev.append("豁免：" + "；".join(exemptions[:6]))
    if missing:
        # 表没在连的库里找到 ⇒ 这批表的判定**没实测**，不算缺陷
        problems = [p for p in problems if not any(p.startswith(t + ":") for t in missing)]
        if not problems:
            return Check("schema", "表结构基本合规", "skipped",
                         f"{len(missing)} 张表在连的库里没找到（可能连错库）",
                         [f"{t}: 表在库里不存在" for t in missing],
                         "确认 POSTGRES_URL 指向的库里有这些表，再跑一次",
                         evidence_kind="untested")
    if problems:
        return Check("schema", "表结构基本合规", "fail",
                     f"{len(problems)} 处问题", ev + problems[:8],
                     "补主键/唯一约束/租户列/RLS，或把表移出多租户范围",
                     evidence_kind="executed")
    return Check("schema", "表结构基本合规", "pass",
                 f"{len(facts)} 张表都合规", ev + [checked],
                 evidence_kind="executed")


# ---------------------------------------------------------------- 向量集合

# 集合调用点 —— 只认这些操作名，别的一律不管
_VECTOR_CALL_RE = re.compile(
    r"\b(createCollection|create_collection|insert|upsert|search|query|delete|"
    r"hasCollection|has_collection|describeCollection|describe_collection|"
    r"getCollection|get_collection)\s*\(", re.I)
# 集合名：字面量（双引号/单引号）或标识符（可能是常量引用）
_VECTOR_COLL_RE = re.compile(
    r"""(?:collection_?name|collectionName|collection)\s*[:=]\s*"""
    r"""(?:"([^"]+)"|'([^']+)'|([A-Za-z_$][\w$]*))""")
_VECTOR_DIM_RE = re.compile(
    r"\b(?:dimension|dim|vector_dim|vectorDim)\s*[:=]\s*"
    r"(?:([\"'])([\w.-]+)\1|([\w.-]+))")
_VECTOR_METRIC_RE = re.compile(
    r"\b(?:metric_?type|metricType|metric)\s*[:=]\s*"
    r"(?:([\"'])([\w.-]+)\1|([\w.-]+))")
_VECTOR_PART_RE = re.compile(
    r"\b(?:partition_?key(?:_?field)?|partitionKey(?:Field)?)\s*[:=]\s*"
    r"(?:([\"'])([\w.-]+)\1|([\w.-]+))")
#: 模块里声明为向量类型的字段名
_VECTOR_FIELD_RE = re.compile(
    r"""(\w+)\s*[:=]\s*['"](\w+)['"][^;{}\n]{0,140}?"""
    r"(?:FLOAT_VECTOR|BINARY_VECTOR)")
_VECTOR_PG_FIELD_RE = re.compile(
    r"\b(\w+)\s*[:=]\s*(?:sql\.)?Vector\s*\(\s*(\d+)")
#: 模块里的字符串常量（用来把 collection_name: MEM_COLLECTION 解析成真值）
_CONST_STR_RE = re.compile(
    r"""\b(\w+)\s*(?::\s*string\s*)?=\s*['"]([^'"]{1,120})['"]""")
_VECTOR_WRITE_OPS = {"createcollection", "create_collection", "insert", "upsert"}
_VECTOR_READ_OPS = {"search", "query"}


def _call_args(text: str, open_idx: int) -> tuple[str, bool]:
    """取调用点的参数文本 ⇒ (参数文本, 是不是真调用)。

    TypeScript 的**接口声明**不是调用点：
        hasCollection(options: { collection_name: string }): Promise<unknown>;
    上一版把这种声明也当调用点 ⇒ 把类型里的 ``string`` 当成了集合名。
    判据：括号里第一个是 ``名字:``（带类型标注）⇒ 声明；
    或右括号后面紧跟 ``:`` / ``{`` / ``=>`` ⇒ 声明。
    """
    depth = 0
    close = -1
    for i in range(open_idx, min(len(text), open_idx + 2000)):
        c = text[i]
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth == 0:
                close = i
                break
    if close < 0:
        return text[open_idx:open_idx + 600], True
    inside = text[open_idx + 1:close]
    after = text[close + 1:close + 40].lstrip()
    is_decl = bool(re.match(r"\s*[A-Za-z_$][\w$]*\s*:", inside))
    if after[:1] in (":", "{") or after.startswith("=>"):
        is_decl = True
    return text[open_idx:close + 1], not is_decl


def _pick_token(m: re.Match) -> str:
    """从「引号字面量 | 标识符 | 数字」里取出**原始 token**（带引号）。

    带引号很重要：分不清它是字面量还是常量引用。
    """
    if m.group(2) is not None:
        return m.group(1) + m.group(2) + m.group(1)
    return m.group(3)


def _resolve_value(tok: str, consts: dict[str, str]) -> str:
    """把维度/度量/分区键的值解析成可比较的字面量。

    解析不了（是变量）⇒ 返回空 ⇒ **不参与比较** ——
    拿变量名去跟字面量比会报假的不一致。
    """
    t = (tok or "").strip()
    if not t:
        return ""
    if t.isdigit():
        return t
    if len(t) >= 2 and t[0] == t[-1] and t[0] in ("'", '"'):
        return t[1:-1]
    return consts.get(t, "")


def check_vector_schema(m: Module) -> Check:
    """向量集合属性自洽 —— PG 侧有五条自有规则，集合侧也得有。

    判的是**调用点之间是否自相矛盾**，不猜项目的命名规范：

      1. 同一集合在不同调用点的维度/度量/分区键不一致 ⇒ 报
         （写入用 1536、检索用 768 这种，工具看不出来就等于没测）
      2. 分区键指向一个向量字段 ⇒ 报（Milvus 不允许按向量字段分区）
      3. 写入的集合与检索的集合不是同一个 ⇒ 提醒
         （若本意是同一份数据，这就是"写入 A、检索 B"的缺陷）

    两件事不做：
      - **不猜集合名**：集合名是字面量或常量就按值分组；是变量（如按租户动态
        生成的 ``collectionName``）就按**表达式**分组 —— 同一个变量在各调用点的
        维度/度量仍要一致。动态名会在证据里标出来。
      - **不判线上一致性**：见「本工具不判定」。

    只认**真调用点**：TypeScript 的接口声明（``hasCollection(options: {...})``）
    不是调用点 —— 上一版把类型里的 ``string`` 当成了集合名。
    """
    calls: list[tuple[str, str, str, str, str, str, str]] = []
    vector_fields: set[str] = set()
    pg_dims: dict[str, set[str]] = {}
    consts: dict[str, str] = {}
    for p in m.sources:
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not re.search(r"milvus|Milvus|qdrant|Qdrant|weaviate|chroma|"
                         r"pgvector|Vector\(", text, re.I):
            continue
        for mm in _VECTOR_FIELD_RE.finditer(text):
            vector_fields.add(mm.group(2))
        for mm in _VECTOR_PG_FIELD_RE.finditer(text):
            vector_fields.add(mm.group(1))
            pg_dims.setdefault(mm.group(1), set()).add(mm.group(2))
        for mm in _CONST_STR_RE.finditer(text):
            consts.setdefault(mm.group(1), mm.group(2))
        for mm in _VECTOR_CALL_RE.finditer(text):
            args, is_call = _call_args(text, mm.end() - 1)
            if not is_call:
                continue
            cm = _VECTOR_COLL_RE.search(args)
            if not cm:
                continue
            literal = cm.group(1) or cm.group(2)
            expr = literal or cm.group(3)
            if not expr:
                continue
            # 分组键：字面量/常量 ⇒ 用它的值；变量 ⇒ 用表达式本身
            resolved = consts.get(expr, "") if literal is None else literal
            key = resolved or expr
            dynamic = not resolved
            dim_m = _VECTOR_DIM_RE.search(args)
            met_m = _VECTOR_METRIC_RE.search(args)
            part_m = _VECTOR_PART_RE.search(args)
            dim = _resolve_value(_pick_token(dim_m), consts) if dim_m else ""
            metric = _resolve_value(_pick_token(met_m), consts) if met_m else ""
            part = _resolve_value(_pick_token(part_m), consts) if part_m else ""
            calls.append((p.name, mm.group(1).lower(), key, dim, metric, part,
                          "动态" if dynamic else ""))
    if not calls and not pg_dims:
        return Check("vector-schema", "向量集合属性自洽", "skipped",
                     "这个模块没有向量集合调用点（判不了）",
                     evidence_kind="untested")

    problems: list[str] = []
    ev: list[str] = []
    if not calls:
        ev.append("这个模块没有向量集合调用点 ⇒ 只判了 pgvector 列的维度")
    by_coll: dict[str, list[tuple]] = {}
    for c in calls:
        by_coll.setdefault(c[2], []).append(c)
    for coll, cs in sorted(by_coll.items()):
        for label, idx in (("维度", 3), ("度量", 4), ("分区键", 5)):
            vals = {c[idx] for c in cs if c[idx]}
            if len(vals) > 1:
                problems.append(
                    f"集合 {coll}：{label}在各调用点不一致（{', '.join(sorted(vals))}）")
        shown = coll + ("（动态名）" if cs[0][6] else "")
        ev.append(f"集合 {shown}：{len(cs)} 个调用点"
                  + (f" / 维度 {sorted({c[3] for c in cs if c[3]})}"
                     if any(c[3] for c in cs) else "")
                  + (f" / 分区键 {sorted({c[5] for c in cs if c[5]})}"
                     if any(c[5] for c in cs) else ""))
    # 分区键不能是向量字段
    for _f, _op, coll, _d, _m, part, _dyn in calls:
        if part and part in vector_fields:
            problems.append(f"集合 {coll}：分区键 {part} 是向量字段"
                            f"（向量库不允许按向量字段分区）")
    # 写入的集合与检索的集合是不是同一个
    writes = {c[2] for c in calls if c[1] in _VECTOR_WRITE_OPS}
    reads = {c[2] for c in calls if c[1] in _VECTOR_READ_OPS}
    warnings: list[str] = []
    if writes and reads and not (writes & reads):
        warnings.append(
            f"写入集合 {', '.join(sorted(writes))} 与检索集合 "
            f"{', '.join(sorted(reads))} 不是同一个"
            "（若本意是同一份数据，这就是“写入 A、检索 B”的缺陷）")
    # pgvector 列的维度：同一个列名在不同地方不一样
    for col, dims in sorted(pg_dims.items()):
        if len(dims) > 1:
            warnings.append(
                f"向量列 {col} 的维度在不同地方不一致（{', '.join(sorted(dims))}）"
                "（同一张表里不一致就是缺陷；不同表可以不同，确认一下）")
    ev += warnings          # 提醒也要进证据（JSON 消费方只看 evidence 就看不到）
    if problems:
        return Check("vector-schema", "向量集合属性自洽", "fail",
                     f"{len(problems)} 处自相矛盾", ev + problems[:8],
                     "把同一集合的属性统一（维度/度量/分区键），"
                     "分区键换成标量字段",
                     evidence_kind="static")
    if warnings:
        return Check("vector-schema", "向量集合属性自洽", "warn",
                     "集合属性一致，但" + "；".join(warnings),
                     ev, "确认这些是不是有意为之",
                     evidence_kind="static")
    return Check("vector-schema", "向量集合属性自洽", "pass",
                 f"{len(by_coll)} 个集合、{len(calls)} 个调用点，属性一致",
                 ev, evidence_kind="static")


def _test_lane_desc(m: Module) -> str:
    """仓库自己的 test 命令 —— 工具会**逐个测试文件**跑它。

    这是工具跑得最多的一层，之前不在审计行里 ⇒ 「跑之前先看它要干什么」
    漏掉了最大的一块。

    **要脱敏** —— 命令串来自目标仓库的 `package.json`，而仓库可能把凭据
    写在 env 前缀里（`"test": "API_KEY=sk-live-… node --test"`）⇒ 审计行
    会把它原样印进报告。
    """
    try:
        if m.lang == "py":
            exe, tests = python_test_cmd(m, m.root)
            if not exe:
                return ""
            return redact.redact(f"{exe} {' '.join(tests or ['.'])}")
        prefix, _name = project_test_cmd(m)
        return redact.redact(" ".join(prefix))
    except Exception:
        return ""


def _effective_cmd_text(cmd: str, *, strip_test_globs: bool) -> str:
    """把「实际执行的 argv」渲染成给人看的一行。

    **审计行印的必须是这条**（2026-12-15 安全审查 P3-2）—— 之前印的是
    `package.json` 里的**原串**，而真正执行的是拆分后的 argv（env 前缀被剥掉、
    尾部通配被去掉、覆盖率参数被插入）⇒ 「执行前先看它要干什么」这句话是假的。

    env 覆盖（`A=1` 那种）单独列出来 —— 它不进 argv，但确实会影响子进程。

    **要脱敏** —— 命令串来自目标仓库的 `package.json`，仓库可能把凭据写在
    env 前缀里（`"test": "API_KEY=sk-live-… node --test"`）⇒ 审计行会把它
    原样印进报告。
    """
    env, argv = effective_argv(cmd, strip_test_globs=strip_test_globs)
    parts = list(argv)
    if env:
        env_txt = " ".join(f"{k}={v}" for k, v in sorted(env.items()))
        parts = [env_txt, *parts]
    return redact.redact(" ".join(parts))


def _print_script_plan(gate_scripts, itest_scripts, reconcilers, baselines,
                        test_lane: str = "") -> None:
    """列出工具将要执行哪些仓库脚本（--dry-run 用）。

    印的是**实际执行的 argv**（`_effective_cmd_text`），不是 `package.json`
    里的原串 —— 审计行与真正跑的命令必须一致。
    """
    groups = (("覆盖率闸门", gate_scripts, False),
              ("真后端车道", itest_scripts, False),
              ("跨存储对账", reconcilers, True),
              ("基线对拍", baselines, True))
    any_script = False
    for label, scripts, strip_globs in groups:
        for ws, name, cmd in scripts:
            any_script = True
            print(f"  [{label}] {name}（工作目录 {ws}）")
            print(f"      $ {_effective_cmd_text(cmd, strip_test_globs=strip_globs)}")
    if test_lane:
        any_script = True
        print("  [测试车道] 仓库自己的 test 命令（逐个测试文件跑）")
        print(f"      $ {test_lane} <每个测试文件>")
    if not any_script:
        print("  （没有命中白名单的仓库脚本）")


def _echo_script_plan(m: Module, gate_scripts, itest_scripts, reconcilers,
                      baselines, to_stderr: bool = False) -> None:
    """正常模式下一行列出将执行的仓库脚本（审计入口）。

    含**仓库自己的 test 命令** —— 工具跑得最多的一层，不能不在审计行里。

    印的是**实际执行的 argv**（`_effective_cmd_text`）—— 审计行与真正跑的
    命令必须一致（2026-12-15 安全审查 P3-2）。

    `--json` 时走 **stderr**：stdout 必须是干净的 JSON，否则消费方解析不了。
    """
    parts = []
    for label, scripts, strip_globs in (
            ("覆盖率闸门", gate_scripts, False),
            ("真后端车道", itest_scripts, False),
            ("跨存储对账", reconcilers, True),
            ("基线对拍", baselines, True)):
        for ws, name, cmd in scripts:
            txt = _effective_cmd_text(cmd, strip_test_globs=strip_globs)
            parts.append(f"{label} {name}（$ {txt}）")
    test_lane = _test_lane_desc(m)
    if test_lane:
        parts.append(f"测试车道（逐个测试文件跑 $ {test_lane} <测试文件>）")
    if parts:
        print("将执行的仓库脚本：" + "；".join(parts),
              file=sys.stderr if to_stderr else sys.stdout)


def check_oracle_independence(m: Module) -> Check:
    """R3 断言的期望值是否独立于被测对象。

    oracle 问题是测试的中心难题：判据来自被测对象自身就是同义反复，测试再多也不
    产生信息（Howden 1968）。SKILL.md 早就写了这条要求，但工具层从来没查过。

    这是**静态启发式**（正则 + 简单别名追踪）：会漏也会误报 ⇒ 只报提醒，不阻塞。
    措辞保持"可能来自被测对象自身"，不要写成"期望值不独立"——后者会把幂等/不变性
    断言（按定义就是拿被测对象输出当期望值）误报成缺陷。
    """
    try:
        from oracle_check import check_oracle_independence as _check
    except ImportError:
        return Check("oracle", "断言的期望值独立", "skipped",
                     "oracle_check 模块不可用（没跟 scripts/ 放在一起）",
                     evidence_kind="untested")
    files = [p for p in (m.tests + m.itests + m.repo_tests) if p.is_file()]
    if not files:
        return Check("oracle", "断言的期望值独立", "skipped",
                     "这个模块没有测试文件，没有断言可查",
                     evidence_kind="untested")
    res = _check(m.root, files)
    findings = res.get("findings") or []
    scanned = res.get("scanned", 0)
    if not findings:
        return Check("oracle", "断言的期望值独立", "pass",
                     f"扫了 {scanned} 个测试文件，没发现期望值取自被测对象自身的断言",
                     evidence_kind="static")
    taut = [f for f in findings if f.get("kind") in ("自比较", "快照自比对")]
    detail = f"{len(findings)} 处断言的期望值可能来自被测对象自身"
    if taut:
        detail += f"（其中 {len(taut)} 处是恒真的同义反复 —— 那一定要改）"
    return Check("oracle", "断言的期望值独立", "warn", detail,
                 [f"{f.get('file')}:{f.get('line')} {f.get('kind')} —— "
                  f"{f.get('snippet')}" for f in findings[:6]],
                 "期望值改从接口/库里独立取；恒真的同义反复一定要改",
                 evidence_kind="static")


def check_requirement(m: Module, plan_path: str | None) -> Check:
    """R7 需求覆盖 —— 计划里的每条不变式都要有真实用例。"""
    if not plan_path:
        return Check("requirement", "需求覆盖到位", "skipped",
                     "没给计划文件（--plan）",
                     evidence_kind="untested")
    pp = Path(plan_path)
    if not pp.is_absolute() and not pp.exists():
        pp = m.root / pp
    if not pp.exists():
        return Check("requirement", "需求覆盖到位", "fail",
                     f"计划文件不存在: {plan_path}")
    plan = parse_plan(pp)
    if not plan.invariants:
        return Check("requirement", "需求覆盖到位", "fail",
                     "计划里没有不变式", fix="先填不变式清单")
    missing: list[str] = []
    outside: list[str] = []
    for ident, desc, pin in plan.invariants:
        pins = parse_pins(pin)
        if not pins:
            missing.append(f"{ident}: 没有钉")
            continue
        ok = False
        for fpath, case in pins:
            why = pin_violation(m.root, fpath)
            if why:
                # 越界的钉不读那个文件，也不当成"覆盖到了"
                outside.append(f"{ident}: 钉「{fpath}」{why}")
                continue
            if not (m.root / fpath).exists():
                continue
            if case is None:
                ok = True
                break
            if case_matches(case, test_case_names(m.root, fpath)):
                ok = True
                break
        if not ok and not any(o.startswith(ident + ":") for o in outside):
            missing.append(f"{ident}: {desc[:30]}")
    if outside:
        return Check("requirement", "需求覆盖到位", "fail",
                     f"{len(outside)} 条不变式的钉指向仓库外",
                     outside[:8],
                     "钉只能是仓库内的相对路径 —— 越界的钉不读也不写",
                     evidence_kind="executed")
    if missing:
        return Check("requirement", "需求覆盖到位", "fail",
                     f"{len(missing)}/{len(plan.invariants)} 条不变式没落到真实用例",
                     missing[:8], "写用例，或把不变式改到真实落点上")
    ev = [f"{i}: {d[:40]}" for i, d, _ in plan.invariants[:6]]
    if not plan.reviewed:
        # 钉都实了 ≠ 理解对了。理解对不对本工具判不了（那是人的判断），
        # 但"没人签过字"是一条必须出现在报告里的事实 —— 不能让一句
        # 「✓ 需求覆盖到位」把它盖过去。降成 warn：不阻塞，但别当没看见。
        ev.append(plan.review_note or "计划未经人工确认")
        return Check("requirement", "需求覆盖到位", "warn",
                     f"{len(plan.invariants)} 条不变式都钉在真实用例上，"
                     f"但**计划未经人工确认** ⇒ 需求是否被正确理解未获保证"
                     f"（本工具不判这一项，只能由人签）",
                     ev,
                     "让读需求的人确认一遍不变式清单与覆盖矩阵，填上计划的"
                     "「人工确认」节",
                     evidence_kind="executed")
    return Check("requirement", "需求覆盖到位", "pass",
                 f"{len(plan.invariants)} 条不变式都有真实用例"
                 + "；计划已有人工确认",
                 ev, evidence_kind="executed")


# ---------------------------------------------------------------- DPE 判定点引擎
#
# 三条新判据（规格 §7.1）：
#   plan-alignment     计划与机器推导双向对齐（静态）
#   decision-coverage  应有判定点覆盖到位（静态，**不产生 pass**）
#   pin-discriminating 每条不变式的钉有区分力（实测）
#
# 三条判据**各管一段缺口空间** —— 同一个根因只报一条红：
#   机器推导出、计划里没有        ⇒ plan-alignment（规格 §1.1 G2）
#   计划里写了、既没归属也没豁免  ⇒ decision-coverage（规格 §4.2）

#: 旧格式计划下三条判据一律降为 warn 时要写的话（规格 §4.4，测试认「升级」二字）
_DPE_V1_NOTE = ("本计划还是旧的模块级维度表；升级到判定点粒度后，"
                "这三条判据才会硬判")
#: 推导只到 L2（词法回退）时的话（规格 §7.4：缺能力绝不报绿）
_DPE_L2_NOTE = ("判定点推导只到 L2（词法回退）⇒ 这三条判据不硬判"
                "（缺能力绝不报绿）")


def _dpe_plan(m: Module, plan_path: str | None):
    """读计划 ⇒ (plan, 说明)。没有计划 / 读不了 ⇒ (None, 说明)。"""
    if not plan_path:
        return None, "没给计划文件（--plan）"
    pp = Path(plan_path)
    if not pp.is_absolute() and not pp.exists():
        pp = m.root / pp
    if not pp.exists():
        return None, f"计划文件不存在: {plan_path}"
    try:
        return parse_plan(pp), ""
    except SystemExit:
        return None, f"计划文件读不了: {plan_path}"


def _dpe_modules(m: Module, plan) -> list[str]:
    """判定点的推导范围：计划的目标模块；计划没写就本次检查的模块。"""
    mods = [x.strip() for x in (getattr(plan, "modules", None) or []) if x.strip()]
    return mods or [m.path]


def _dpe_kind(dp_id: str) -> str:
    """DP ID 里的 kind 段（`x#f#drop#2` ⇒ `drop`）。"""
    parts = normalize_dp_id(dp_id).split("#")
    return parts[2] if len(parts) >= 3 else ""


def _dpe_key(dp_id: str) -> tuple:
    """判定点的可比键（规格 §2.3.2）。

    ordinal 段可写可不写、缺省当 1 ⇒ 计划里的 `x#f#drop` 与机器推导出
    的 `x#f#drop#1` 是同一个判定点。按字符串比会把这一条同时判成
    「机器有、计划没有」和「计划有、机器没有」两条假账。
    形态不合规的 ID 退回归一化字符串，永远配不上别的 ID（照旧进缺口清单）。
    """
    key = dp_key(dp_id)
    return key if key is not None else ("!", normalize_dp_id(dp_id))


def _dpe_gate(fmt: str, level: str, lenient: bool) -> tuple[str, str]:
    """新判据的门槛 ⇒ (模式, 要补进说明的话)。

    blocking = 照实报红；downgrade = 只提醒（--lenient）；force-warn = 一律 warn。
    """
    if fmt == "v1":
        return "force-warn", _DPE_V1_NOTE
    if level != "L3":
        return "force-warn", _DPE_L2_NOTE
    if lenient:
        return "downgrade", "--lenient：只提醒不阻塞"
    return "blocking", ""


def _dpe_gate_apply(chk: Check, mode: str, note: str) -> Check:
    if mode == "force-warn":
        chk.status = "warn"
        chk.detail = f"{chk.detail}｜{note}"
    elif mode == "downgrade" and chk.status == "fail":
        chk.status = "warn"
        chk.detail = f"{chk.detail}｜{note}"
    return chk


def _dpe_py_candidates(files: list[str], modules: list[str]) -> set[str]:
    """Python 源文件 ⇒ 可以被 import 的点号模块名集合。

    `src/pkg/core.py`（模块 `src`）⇒ {"src.pkg.core", "pkg.core"} ——
    计划里的 `from pkg.core import divide` 要能对上（pythonpath 可能是 src）。
    """
    out: set[str] = set()
    for rel in files:
        parts = list(PurePosixPath(rel).with_suffix("").parts)
        if parts and parts[-1] == "__init__":
            parts = parts[:-1]
        if not parts:
            continue
        out.add(".".join(parts))
        for mod in modules:
            mp = list(PurePosixPath(mod).parts)
            if len(parts) > len(mp) and parts[:len(mp)] == mp:
                out.add(".".join(parts[len(mp):]))
    return out


def _dpe_refs_module(root: Path, test_rel: str, module_files: list[str],
                     py_candidates: set[str]) -> bool:
    """这个测试文件是不是**运行时**引用了目标模块（规格 §5.2）。

    纯类型 import 运行时被擦除 ⇒ 不算引用。
    """
    try:
        text = (root / test_rel).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    if test_rel.endswith(".py"):
        mods, names = discriminate.python_imports(text)
        for mod in mods:
            if mod in py_candidates:
                return True
            if any(f"{mod}.{n}" in py_candidates for n in names):
                return True
        return False
    for ref in discriminate.parse_imports(text, test_rel, root):
        if ref.type_only:
            continue
        if ref.target and ref.target in module_files:
            return True
    return False


def _dpe_zero_coverage(m: Module, plan, rows, module_files: list[str],
                       py_candidates: set[str]) -> list[str]:
    """钉不直接引用目标模块 ⇒ 对目标模块零覆盖（规格 §5.2）。

    锚在**判定点行**上：行自己的落点，没有就退回那条不变式的钉；
    豁免看行自己的「豁免理由」或正文里的 attest:waive 注释（规格 §5.3）。
    """
    inv_pins = {ident: pin for ident, _desc, pin in plan.invariants}
    out: list[str] = []
    for row in rows:
        did = (row.dp_id or "").strip()
        if not did:
            continue
        waiver = (row.waiver or "").strip() or _waiver_for(plan, did)
        pin = (row.pin or "").strip()
        if not pin:
            pin = inv_pins.get((row.invariant or "").strip(), "")
        pins = parse_pins(pin)
        if not pins:
            continue
        test_rel = pins[0][0]
        if not (m.root / test_rel).is_file():
            continue        # 落点文件不存在 ⇒ 另一条判据报（规格 §4.2）
        if _dpe_refs_module(m.root, test_rel, module_files, py_candidates):
            continue
        if waiver:
            continue        # 豁免了就不报（理由逐条列在报告里）
        out.append(f"{did} —— 这条不变式的钉（{test_rel}）不直接引用目标模块的"
                   "任何代码；若是通过间接调用覆盖，请豁免并写理由")
    return out


def _dpe_alignment(dp, plan) -> dict:
    """计划 ↔ 机器推导的双向差集（规格 §7.4 的 alignment 段）。

    machine_only = 机器推导出、计划里没有（规格 §1.1 G2 ⇒ 报红）
    human_only  = 计划里有、机器没推导出（保留待人签，不报红）
    """
    machine: dict[tuple, str] = {}
    if dp is not None:
        for p in dp.points:
            if p.dp_id:
                machine[_dpe_key(p.dp_id)] = p.dp_id
    planned: dict[tuple, str] = {}
    if plan is not None:
        for row in parse_detail_rows(plan):
            did = (row.dp_id or "").strip()
            if did:
                planned[_dpe_key(did)] = did
    return {
        "machine_only": [machine[k] for k in sorted(machine) if k not in planned],
        "human_only": [planned[k] for k in sorted(planned) if k not in machine],
    }


# 没跑区分力自证时要说清是哪一种没跑：`auto` 只对判定点粒度（v2）的计划跑，
# 旧格式（v1）的计划在 auto 下会被静默跳过 ⇒ 只说「off 或没有可跑的钉」会让人
# 误以为是环境问题。
_DPSP_NOT_RUN = ("没跑区分力自证：--discriminating off / "
                 "auto 模式只对判定点粒度（v2）计划跑，本计划是旧格式 ⇒ "
                 "显式用 --discriminating quick 或 full / 没有可跑的钉")


def _dpe_discriminating(dpsp, plan) -> dict:
    """区分力自证的结果（规格 §7.4 的 discriminating 段）。"""
    if not dpsp:
        total = len(plan.invariants) if plan is not None else 0
        return {"checked": 0, "total": total, "sample_rate": 0.0,
                "killed": 0, "not_applicable": 0, "untested": 0,
                "survivors": [],
                "budget_note": _DPSP_NOT_RUN}
    checked = dpsp.get("checked", 0)
    total = dpsp.get("total", 0)
    survivors = []
    for v in dpsp.get("verdicts") or []:
        muts = []
        for s in v.get("survivors") or []:
            where = str(s.get("where", ""))
            f, _, ln = where.rpartition(":")
            muts.append({"file": f, "line": int(ln) if ln.isdigit() else None,
                         "op": s.get("op")})
        if muts:
            survivors.append({"pin": v.get("pin", ""), "test": v.get("test", ""),
                              "mutants": muts})
    return {
        "checked": checked,
        "total": total,
        "sample_rate": (checked / total) if total else 0.0,
        "killed": dpsp.get("killed", 0),
        "not_applicable": dpsp.get("not_applicable", 0),
        "untested": dpsp.get("untested", 0),
        "survivors": survivors,
        "budget_note": dpsp.get("budget_note", ""),
    }


def check_plan_alignment(m: Module, plan_path: str | None, dp, *,
                         lenient: bool = False) -> Check:
    """计划 ↔ 机器推导双向对齐（规格 §7.1，静态）。

    机器有/人工无 ⇒ 报红（规格 §1.1 G2）：计划的判定点列整列失效时，
    每个移过行的判定点都落在这里。人工有/机器无 ⇒ 保留待人签（只列清单），
    但 DP ID 指向的文件在仓库里不存在 ⇒ 报红（规格 §4.2）。
    钉不直接引用目标模块 ⇒ 报红（规格 §5.2）。
    """
    plan, err = _dpe_plan(m, plan_path)
    if plan is None:
        return Check("plan-alignment", "计划与机器推导对齐", "skipped", err,
                     evidence_kind="untested")
    fmt = detect_plan_format(plan)
    rows = parse_detail_rows(plan)
    machine = {normalize_dp_id(p.dp_id): p for p in dp.points if p.dp_id}
    align = _dpe_alignment(dp, plan)
    machine_only = align["machine_only"]
    human_only = align["human_only"]

    ev: list[str] = []
    for did in machine_only:
        ev.append(f"{did} —— 机器推导出、计划里没有"
                  "（计划的判定点列整列失效就会这样）")
    missing_file: list[str] = []
    for did in human_only:
        f = normalize_dp_id(did).split("#")[0]
        if f and not (m.root / f).exists():
            missing_file.append(did)
            ev.append(f"{did} —— DP ID 指向的文件 {f} 在仓库里不存在")
        else:
            ev.append(f"{did} —— 计划里有、机器没推导出（保留待人签）")

    modules = _dpe_modules(m, plan)
    module_files = module_source_files(m.root, modules)
    zero = _dpe_zero_coverage(m, plan, rows, module_files,
                               _dpe_py_candidates(module_files, modules))

    if not machine:
        chk = Check("plan-alignment", "计划与机器推导对齐", "skipped",
                    "没有可推导的判定点（源文件为空或解析失败）⇒ 不给结论",
                    ev, evidence_kind="untested")
        return _dpe_gate_apply(chk, *_dpe_gate(fmt, dp.level, lenient))
    if machine_only or missing_file or zero:
        chk = Check("plan-alignment", "计划与机器推导对齐", "fail",
                    f"{len(machine_only)} 条判定点机器推导出但计划里没有；"
                    f"{len(missing_file)} 条计划里的 DP 指向不存在的文件；"
                    f"{len(zero)} 条钉不直接引用目标模块",
                    ev + zero,
                    "把机器推导出的判定点补进计划的判定点列，或删掉机器已不认的旧行",
                    evidence_kind="static")
    else:
        chk = Check("plan-alignment", "计划与机器推导对齐", "pass",
                    f"{len(machine)} 条判定点与计划一致", ev,
                    evidence_kind="static")
    return _dpe_gate_apply(chk, *_dpe_gate(fmt, dp.level, lenient))


def check_invariant_coverage(m: Module, plan_path: str | None) -> Check:
    """不变式有判定点（静态；**不产生 pass**）。

    反向对账：`应有判定点覆盖到位` 查的是「每个判定点有没有不变式认领」，
    这一条查的是另一头 —— 「每条不变式有没有判定点认领它」。一条不变式
    如果一个判定点都没认领，说明它的代码路径没有被判定点粒度覆盖：
    它只靠一条用例钉着，路径里的分支/错误路径很可能没被测到。
    """
    plan, err = _dpe_plan(m, plan_path)
    if plan is None:
        return Check("invariant-coverage", "不变式有判定点", "skipped", err,
                     evidence_kind="untested")
    if detect_plan_format(plan) != PLAN_FORMAT_V2:
        return Check("invariant-coverage", "不变式有判定点", "skipped",
                     "旧的模块级维度表没有判定点列 ⇒ 这条判据判不了"
                     "（把「核心逻辑细节」表改成判定点粒度：加 DP ID / 判定点 / "
                     "归属的不变式 / 落点 / 豁免理由 五列 —— "
                     "readiness.py 会把机器推导出的判定点列在报告里）",
                     evidence_kind="untested")
    counts: dict[str, int] = {}
    for row in parse_detail_rows(plan):
        inv = (row.invariant or "").strip()
        if inv:
            counts[inv] = counts.get(inv, 0) + 1
    exempt = plan.invariant_exemptions or {}
    orphan = []
    exempted: list[str] = []
    for ident, desc, _pin in plan.invariants:
        if counts.get(ident, 0) == 0:
            reason = (exempt.get(ident) or "").strip()
            if reason and not _vague_waiver(reason):
                exempted.append(f"{ident}（{(desc or '')[:40]}）—— 写明理由豁免：{reason[:60]}")
                continue
            orphan.append(f"{ident}（{(desc or '')[:40]}）—— 没有判定点认领它")
    if orphan:
        detail = (f"{len(orphan)}/{len(plan.invariants)} 条不变式"
                  "在代码里没有对应判定点")
        evidence = orphan[:8]
        if exempted:
            detail += f"（另有 {len(exempted)} 条按写明理由豁免）"
            evidence = evidence + exempted[:4]
        return Check("invariant-coverage", "不变式有判定点", "warn",
                    detail,
                    evidence,
                    "要么给这些不变式认领判定点，要么写明为什么它不需要 —— "
                    "一个判定点都没有，通常意味着它只靠一条用例钉着，路径没被测全"
                    "（豁免写法：<!-- attest:invariant-exempt I3 reason=\"…\" -->）")
    if exempted:
        return Check("invariant-coverage", "不变式有判定点", "pass",
                     f"{len(plan.invariants) - len(exempted)} 条不变式都有判定点认领"
                     f"（另有 {len(exempted)} 条按写明理由豁免）",
                     exempted[:8],
                     evidence_kind="static")
    return Check("invariant-coverage", "不变式有判定点", "pass",
                 f"{len(plan.invariants)} 条不变式都有判定点认领")


def check_decision_coverage(m: Module, plan_path: str | None, dp, *,
                            lenient: bool = False) -> Check:
    """应有判定点覆盖到位（规格 §7.1，静态；**不产生 pass**）。

    计划里写了、既没归属不变式也没豁免理由的判定点：
    高危四类（error-path/resource/drop/state）⇒ 报红；常规 ⇒ 只计数。
    另外：归属的不变式不在清单里、落点用例不存在 ⇒ 报红（规格 §4.2）。
    """
    plan, err = _dpe_plan(m, plan_path)
    if plan is None:
        return Check("decision-coverage", "应有判定点覆盖到位", "skipped", err,
                     evidence_kind="untested")
    fmt = detect_plan_format(plan)
    rows = parse_detail_rows(plan)
    inv_ids = {ident for ident, _d, _p in plan.invariants}
    hard: list[str] = []
    notes: list[str] = []
    regular = 0
    covered = 0
    for row in rows:
        did = (row.dp_id or "").strip()
        if not did:
            continue
        kind = _dpe_kind(did)
        attributed = (row.invariant or "").strip()
        waiver = (row.waiver or "").strip() or _waiver_for(plan, did)
        if attributed and attributed not in inv_ids:
            hard.append(f"{did} —— 归属的不变式 {attributed} 不在不变式清单里")
            continue
        if waiver and _vague_waiver(waiver):
            notes.append(f"{did} —— 豁免理由「{waiver}」太笼统，"
                         "写清楚豁免了什么")
        if not attributed and not waiver:
            if kind in HIGH_RISK_KINDS:
                hard.append(f"{did} —— 高危判定点（{kind}）既没有归属不变式，"
                            "也没有豁免理由")
            else:
                regular += 1
            continue
        covered += 1
        for fpath, case in parse_pins((row.pin or "").strip()):
            if not (m.root / fpath).exists():
                hard.append(f"{did} —— 落点文件 {fpath} 不存在")
            elif case is None:
                notes.append(f"{did} —— 落点只写了文件没写用例名")
            elif not case_matches(case, test_case_names(m.root, fpath)):
                hard.append(f"{did} —— 落点用例 {fpath}::{case} 不存在")
    if hard:
        chk = Check("decision-coverage", "应有判定点覆盖到位", "fail",
                    f"{len(hard)} 条判定点没覆盖到位"
                    + (f"（另有 {regular} 条常规判定点无归属，只计数）"
                       if regular else ""),
                    hard + notes,
                    "给高危判定点归属一条不变式，或写清楚豁免理由",
                    evidence_kind="static")
    else:
        chk = Check("decision-coverage", "应有判定点覆盖到位", "skipped",
                    f"{covered} 条判定点全部有归属或豁免"
                    + (f"；{regular} 条常规判定点无归属（只计数）"
                       if regular else "")
                    + "（静态判定，不产生「通过」）",
                    notes, evidence_kind="static")
    return _dpe_gate_apply(chk, *_dpe_gate(fmt, dp.level, lenient))


def check_pin_discriminating(m: Module, plan_path: str | None, dpsp, *,
                             lenient: bool = False) -> Check:
    """钉有区分力（规格 §7.1，实测）：把代码改坏 ⇒ 钉住的用例会不会红。

    四档映射：fail（杀不死）＞ untested（判不了）＞ pass（杀得死）
    ＞ skipped（没有可判的变异点）。
    """
    plan, err = _dpe_plan(m, plan_path)
    if plan is None:
        return Check("pin-discriminating", "钉有区分力", "skipped", err,
                     evidence_kind="untested")
    if not dpsp:
        chk = Check("pin-discriminating", "钉有区分力", "untested",
                    _DPSP_NOT_RUN,
                    evidence_kind="untested")
        return _dpe_gate_apply(
            chk, *_dpe_gate(detect_plan_format(plan), "L3", lenient))
    verdicts = dpsp.get("verdicts") or []
    fails = [v for v in verdicts if v.get("status") == "fail"]
    untested = [v for v in verdicts if v.get("status") == "untested"]
    passes = [v for v in verdicts if v.get("status") == "pass"]
    ev = [f"{v.get('invariant_id')}：{v.get('detail')}"
          for v in fails + untested]
    if fails:
        status, detail = "fail", f"{len(fails)} 条不变式的钉发现不了这类缺陷"
    elif untested:
        status, detail = "untested", f"{len(untested)} 条判不了（环境没就绪 / 输出认不出）"
    elif passes:
        status, detail = "pass", f"{len(passes)} 条不变式的钉有区分力"
    else:
        status, detail = "skipped", "没有可判的变异点"
    chk = Check("pin-discriminating", "钉有区分力", status, detail, ev,
                evidence_kind="executed" if status in ("pass", "fail")
                else "untested")
    return _dpe_gate_apply(
        chk, *_dpe_gate(detect_plan_format(plan),
                        dpsp.get("level") or "L3", lenient))


def _dpe_accounting(dp, plan) -> dict:
    """判定点的账：总数 / 已归属 / 豁免 / 缺口（规格 §7.4）。"""
    if dp is None:
        return {"total": 0, "attributed": 0, "waived": 0, "gaps": 0,
                "gaps_high_risk": [], "analysis_level": "L1",
                "analysis_backend": "none", "analysis_backend_source": "none",
                "analysis_note": "没给计划 ⇒ 没推导判定点"}
    machine: dict[tuple, object] = {}
    if dp is not None:
        for p in dp.points:
            if p.dp_id:
                machine[_dpe_key(p.dp_id)] = p
    planned: dict[tuple, object] = {}
    if plan is not None:
        for row in parse_detail_rows(plan):
            did = (row.dp_id or "").strip()
            if did:
                planned[_dpe_key(did)] = row
    attributed = 0
    waived = 0
    gaps: list = []
    for key, p in machine.items():
        row = planned.get(key)
        if row is None:
            gaps.append((key, p, "计划里没有这条判定点"))
            continue
        if (row.invariant or "").strip():
            attributed += 1
        elif (row.waiver or "").strip() or _waiver_for(plan, p.dp_id):
            waived += 1
        else:
            gaps.append((key, p, "既没有归属不变式，也没有豁免理由"))
    high = [{"id": p.dp_id, "kind": p.kind, "file": p.file, "line": p.line,
             "why": why}
            for _key, p, why in gaps if p.kind in HIGH_RISK_KINDS]
    return {
        "total": len(machine),
        "attributed": attributed,
        "waived": waived,
        "gaps": len(gaps),
        "gaps_high_risk": high,
        "analysis_level": dp.level,
        "analysis_backend": dp.backend,
        "analysis_backend_source": dp.backend_source,
        "analysis_note": dp.note,
    }


def _dpe_run_dpsp(m: Module, root: Path, plan, dp, mode: str):
    """跑一轮区分力自证（把代码改坏 ⇒ 看钉住的用例会不会红）。"""
    invariants = [(ident, pin, desc) for ident, desc, pin in plan.invariants]
    if not invariants:
        return None
    if m.lang == "py":
        exe, ptests = python_test_cmd(m, root)
        if not exe:
            return None
        runner = [exe, "-rA"]   # -rA：pytest 默认捕获 stderr ⇒ 变异标记被吞掉
        test_rels = list(ptests or [])
        ws_rel = "."
        src_base = root
    else:
        if not m.workspace:
            return None
        runner, _script = project_test_cmd(m)
        if not runner:
            return None
        ws_rel = str(m.workspace.relative_to(root)) or "."
        test_rels = [str(t.relative_to(m.workspace)) for t in m.tests]
        src_base = m.workspace
    if not test_rels:
        return None
    modules = _dpe_modules(m, plan)
    source_rels = []
    for rel in module_source_files(root, modules):
        try:
            source_rels.append(str((root / rel).relative_to(src_base)))
        except ValueError:
            continue
    budget = {"quick": 8, "auto": 20, "full": 40}.get(mode, 20)
    max_mutants = {"quick": 2, "auto": 6, "full": 12}.get(mode, 6)
    res = discriminate.run_dpsp(root, ws_rel, invariants, runner, test_rels,
                                source_rels=source_rels,
                                max_mutants=max_mutants, level=dp.level,
                                budget=budget)
    res["level"] = dp.level
    return res


def _dpe_print_section(acc: dict, alignment: dict, disc: dict) -> None:
    """「判定点覆盖」输出节（规格 §7.2）。"""
    print("── 判定点覆盖 " + "─" * 32)
    print(f"  判定点总数 {acc['total']} ｜ 已归属 {acc['attributed']} ｜ "
          f"豁免 {acc['waived']} ｜ 缺口 {acc['gaps']}")
    counts = Counter(g["kind"] for g in acc["gaps_high_risk"])
    print("  高危四类缺口：" + " ｜ ".join(
        f"{k} {counts.get(k, 0)}" for k in sorted(HIGH_RISK_KINDS)))
    if acc["gaps_high_risk"]:
        print("  缺口清单（只列高危档）：")
        for g in acc["gaps_high_risk"]:
            print(f"    {g['id']}  {g['why']}")
    if alignment["machine_only"]:
        print(f"  机器推导出、计划里没有：{len(alignment['machine_only'])} 条")
    print(f"  推导等级 {acc['analysis_level']}（后端 {acc['analysis_backend']}"
          f"，来源 {acc['analysis_backend_source']}）")
    if disc.get("total"):
        print(f"  区分力自证：{disc['checked']}/{disc['total']} 条"
              f"（{disc['sample_rate'] * 100:.0f}%），杀得死 {disc['killed']} 条")
    print()


def _module_exports_any(m: Module) -> dict[str, str]:
    """模块的导出符号（Python 用公开 def/class，TS 用 export）。"""
    if m.lang == "py":
        return python_exports(m)
    return module_exports(m)


def check_extensibility(m: Module, idx: RepoIndex) -> Check:
    """R8 不过度抽象 —— 导出符号几乎没人用（规则之三）。

    之前叫"具备扩展性"，但它测的是"有没有过度抽象" ⇒ 名字反了。
    Python 下导出集为空时不能判 pass（那是零分析的正面结论）。
    """
    exports = _module_exports_any(m)
    if not exports:
        return Check("extensibility", "不过度抽象", "skipped",
                     "这个模块没有可分析的导出符号（零分析 ⇒ 不给结论）",
                     evidence_kind="untested")
    thin = [f"{nm}（全仓 {idx.tokens[nm]} 处引用）"
            for nm in sorted(exports)
            if idx.tokens[nm] <= 2]
    if thin:
        return Check("extensibility", "不过度抽象", "warn",
                     f"{len(thin)}/{len(exports)} 个导出符号几乎没有调用点",
                     thin[:8],
                     "规则之三：抽象要等第三个用例；只有一个调用点先内联")
    return Check("extensibility", "不过度抽象", "pass",
                 f"{len(exports)} 个导出符号都有多个调用点")


def check_no_wheels(m: Module, idx: RepoIndex) -> Check:
    """R9 没有重复造轮子 —— 全仓同名导出（排除通用名与测试文件）。"""
    own = _module_exports_any(m)
    if not own:
        return Check("no-wheels", "没有重复造轮子", "skipped",
                     "这个模块没有可分析的导出符号（零分析 ⇒ 不给结论）",
                     evidence_kind="untested")
    dup: list[str] = []
    for nm, where in sorted(own.items()):
        if nm.lower() in _GENERIC_NAMES or len(nm) < 5:
            continue
        # 测试支撑文件里的同名不算重复实现
        if re.search(r"(itest|test-support|fixtures|helpers)", where):
            continue
        other = idx.exports.get(nm)
        if other and not other.startswith(m.path + "/"):
            if re.search(r"(itest|test-support|fixtures|helpers)", other):
                continue
            dup.append(f"{nm}（本模块 {where}，另有 {other}）")
    if dup:
        return Check("no-wheels", "没有重复造轮子", "warn",
                     f"{len(dup)} 个符号在别处有同名实现 —— 确认是不是同一件事",
                     dup[:8],
                     "是同一件事就复用；不同领域同名可以放过")
    return Check("no-wheels", "没有重复造轮子", "pass",
                 f"模块的导出符号在全仓都是独一份")


def check_open_source(m: Module) -> Check:
    """R10 用的是主流开源库。"""
    if not m.deps:
        return Check("open-source", "使用主流开源库", "warn",
                     "模块没有第三方依赖 —— 确认这是有意的（简单优先）",
                     fix="如果需求领域有成熟库，别自己写",
                     evidence_kind="static")
    ev = [d for d in m.deps[:10]]
    return Check("open-source", "使用主流开源库", "pass",
                 f"{len(m.deps)} 个第三方依赖", ev)


# ---------------------------------------------------------------- 主流程


def _baseline_matches_module(m: Module, ws: Path, cmd: str) -> bool:
    """这个基线脚本是不是**这个模块**的？

    跟对账车道同一个口径：脚本要么在模块自己的 workspace 里，要么脚本正文/命令
    提到这个模块（表名或模块路径）。少了这一步，多包仓库里会给记忆域模块跑上
    RAG 域的基线脚本 —— 指标口径根本不是一回事，报出来的差异是别的域的。
    """
    if m.workspace and ws == m.workspace:
        return True
    body = ""
    for tok in cmd.split():
        if tok.endswith((".ts", ".js", ".mjs", ".tsx")):
            try:
                body = (ws / tok).read_text(encoding="utf-8", errors="replace")
            except OSError:
                body = ""
            break
    if not body:
        return False
    return (bool(m.tables) and any(t in body for t in m.tables)) or m.path in body


def find_baseline_scripts(m: Module, root: Path) -> list[tuple[Path, str, str]]:
    """找仓库自己的基线对拍脚本（白名单精确名 + 收口到本模块）。"""
    cands: list[tuple[Path, str, str]] = []
    for ws, pkg in _workspace_manifests(root):
        for name, cmd in (pkg.get("scripts") or {}).items():
            if not isinstance(cmd, str) or not isinstance(name, str):
                continue
            if not script_allowed("baseline", name, cmd):
                continue
            if not _baseline_matches_module(m, ws, cmd):
                continue
            cands.append((ws, name, cmd))
    return cands


def _tests_ran(m: Module, gate_scripts, raw: str, cov: dict,
               failed: list[str], itest_notes: list[str]) -> bool:
    """这次判定里，测试到底跑没跑？

    跑不动（找不到 runner / 超时 / 没 pytest）与"跑了全绿"是两回事 ——
    之前两者都报"没有失败用例"⇒ pass。
    """
    if gate_scripts or failed or cov or itest_notes:
        return True
    if not (m.tests or m.itests):
        return False
    blockers = ("没有找到该模块的测试文件", "没找到 pytest",
                "没认出 Python 包目录", "跑不起来", "测试跑超时")
    return not any(b in raw for b in blockers)


def _redact_checks(checks: list[Check]) -> int:
    """把全部判据的 detail 与 evidence 里的凭据换掉 ⇒ 返回脱敏了几处。

    为什么在**报告层**做（而不是在采集层）：采集层（`_failed_tests_detail`）
    的产物还要供 `check_failure_diagnostics` 判定「失败信息有没有带上
    期望值与实际值」—— 那条判定靠 `expected` / `actual` / `got` 这些词，
    在采集层脱敏会把判据本身改坏。

    脱敏只针对**凭据形态**（key / token / 连接串 / 私钥），普通诊断文本
    （`expected 99 got 1`）原样保留 —— 宁可漏脱，不可错脱。
    """
    n = 0
    for c in checks:
        d = redact.redact(c.detail)
        n += redact.count_redactions(c.detail, d)
        c.detail = d
        ev: list[str] = []
        for e in c.evidence:
            r = redact.redact(e)
            n += redact.count_redactions(e, r)
            ev.append(r)
        c.evidence = ev
    return n


def _print_section(title: str, items: list[Check]) -> None:
    """报告里的一个分节 —— 每条判据一行结论 + 证据 + 修法。"""
    if not items:
        return
    print(f"── {title} " + "─" * max(4, 46 - len(title)))
    for c in items:
        alt = RECOMMENDED_TOOLS.get(c.key)
        alt_txt = f"  （现成工具：{alt}）" if alt and "无直接替代" not in alt else ""
        print(f"  {c.mark} {c.title} — {c.detail}{alt_txt}")
        # 两条静态判据的证据不截断 —— 它们列的是错误处理块的位置，
        # 截到 6 条等于把缺口藏起来。
        ev = (c.evidence if c.key in UNTRUNCATED_EVIDENCE_KEYS
              else c.evidence[:6])
        for e in ev:
            print(f"      · {e}")
        if c.status in ("fail", "warn") and c.fix:
            print(f"      → {c.fix}")
    print()


def _print_recommended_tools(checks: list[Check]) -> None:
    """「这些判据有更好的现成工具」—— 2026-12-29 审计的结论写进报告。

    25 条判据里有 17 条是成熟开源工具的弱化版（正则 + 词频级）。条目照旧有
    状态（契约不变），但报告得明说：**这条判据别只信 attest**，并点名能做对
    的那一个。不点名等于让人拿一个弱信号当保证。
    """
    # 按**判据在报告里的出现顺序**列，不按名字排 —— 名字是中文，拼音排序
    # 会把「表结构」「测试全绿」这些不相干的挤在一起（第一版就是这么乱）。
    rows = [(c.title, RECOMMENDED_TOOLS[c.key]) for c in checks
            if c.key in RECOMMENDED_TOOLS
            and "无直接替代" not in RECOMMENDED_TOOLS[c.key]]
    if not rows:
        return
    print("── 这些判据有更好的现成工具 " + "─" * 18)
    for title, tool in rows:
        print(f"  · {title} → {tool}")
    print("  （attest 的版本是正则/词频级的弱信号；要做到「判得准」，用上面那些）")
    print()


def run_readiness(args) -> int:
    root = Path(args.repo).resolve()
    m = discover_module(root, args.module, getattr(args, "test_dir", None))
    if not m.base.exists():
        if m.base.name == "__attest_out_of_bounds_module__":
            # 越界要与「路径写错」分开说 —— 前者是**安全边界**，得让人知道
            print(f"模块路径越界: {args.module!r} 落在仓库根之外"
                  f"（{root}）—— 只接受仓库内的相对路径。", file=sys.stderr)
            return 2
        print(f"模块不存在: {m.base}", file=sys.stderr)
        return 2

    if not m.sources and not m.tests:
        # 没识别出源码 ⇒ 不能给判定（否则会输出一堆关于"空"的 ✓）
        print(f"没在 {m.base} 下识别出源码文件。"
              f"当前按 TS/JS/Python 的文件约定识别"
              f"（.ts/.tsx/.js/.jsx/.py 等）——"
              f"换路径，或扩展 CODE_EXT。", file=sys.stderr)
        return 2

    idx = index_repo(root)
    # 优先用**仓库自己的闸门**（它的阈值与批次划分是仓库的权威口径）
    setup_errors: list[str] = []
    gate_scripts = find_gate_scripts(m, root)
    itest_scripts = find_itest_scripts(m, root)
    reconcilers = find_reconcilers(m, root)
    baselines = find_baseline_scripts(m, root)
    if getattr(args, "dry_run", False):
        # 只列出会执行什么，不执行
        print(f"将要执行的仓库脚本 — {m.path}（--dry-run，不执行）")
        print(f"仓库：{root}")
        _print_script_plan(gate_scripts, itest_scripts, reconcilers, baselines,
                           test_lane=_test_lane_desc(m))
        return 0
    # 正常模式也把"将执行哪些仓库脚本"说清楚 —— 工具会跑目标仓库自己的脚本，
    # 这行字是审计入口：白名单命中的脚本 + 确切命令，一眼可核对。
    _echo_script_plan(m, gate_scripts, itest_scripts if args.include_itest else [],
                      reconcilers, baselines,
                      to_stderr=bool(args.json))
    lane_notes: list[str] = []

    def _run_lane() -> tuple[dict, list[str], list[str], str, list[str]]:
        """跑一次测试车道 ⇒ (覆盖率, 失败用例, setup 报错, 原始输出, 逐闸说明)。"""
        # Python 仓走自己的路（整包 pytest + pytest-cov）——
        # `run_gates` 会把 `pytest tests` 当成一条闸门整条跑：
        # ① 跑的是**全部**测试文件，不是模块的（大仓上跑到天荒地老）；
        # ② pytest 没带 --cov ⇒ 拿不到覆盖率表。
        # `run_python_coverage` 认 pytest-cov 的输出，也走整包（一次进程）。
        if m.lang == "py" and not _python_has_own_coverage_gate(m, root):
            cov_, failed_, setup_, raw_ = run_python_coverage(m, root)
            # **车道没跑起来 ≠ 测试全绿**（2026-12-29 在 pallets/click 上实测
            # 踩到）：`run_python_coverage` 把"pytest 没跑起来（ModuleNotFound
            # Error…）⇒ 没有覆盖率报告"放在**第 4 位**（note），前三位是
            # `({}, [], [])`。调用方按 (cov, failed, setup, raw) 解包 ⇒
            # setup 是空列表 ⇒ `check_tests_green` 看不到任何 setup 报错 ⇒
            # 判 **pass**。实测 click：pytest 收集阶段崩了（31000 个用例一个
            # 都没选中），报告却说「✓ 测试全绿 — 没有失败用例」。
            if not cov_ and not setup_ and raw_:
                setup_ = [raw_]
            return cov_, failed_, setup_, raw_, []
        if gate_scripts:
            cov_, failed_, setup_, notes_ = run_gates(m, gate_scripts)
            return cov_, failed_, setup_, "", notes_
        if m.lang == "py":
            cov_, failed_, setup_, raw_ = run_python_coverage(m, root)
            if not cov_ and not setup_ and raw_:
                setup_ = [raw_]
            return cov_, failed_, setup_, raw_, []
        cov_, failed_, setup_, raw_ = run_coverage(
            m, include_itest=args.include_itest)
        return cov_, failed_, setup_, raw_, []

    cov, failed, setup_errors, raw, lane_notes = _run_lane()
    # 「测试结果可复现」需要同一车道跑多遍。**只有第一遍的覆盖率算数** ——
    # 把多遍的覆盖率并起来会把「这行代码有时被覆盖」算成覆盖，那不是覆盖率
    # 要回答的问题；多遍只贡献「结论是否一致」。
    # **每一遍都要进比较** —— 漏掉第一遍会让「绿、红、红」被比成「红 vs 红」
    # 而判成一致，那正是这条判据要抓的假绿。
    repeat = max(1, int(getattr(args, "repeat", 1) or 1))
    run_outcomes: list[dict] = []
    if repeat > 1:
        run_outcomes.append({"failed": failed, "setup_errors": setup_errors,
                             "notes": lane_notes})
        for _ in range(repeat - 1):
            c_, f_, s_, raw_, n_ = _run_lane()
            run_outcomes.append({"failed": f_, "setup_errors": s_, "notes": n_})
    # 真后端车道：驱动仓库自己的 itest 脚本（自带环境与防挂参数）
    # 默认**不跑** —— 要连 PG + 向量库，且慢；--include-itest 才跑。
    itest_cov: dict[str, dict] = {}
    itest_failed: list[str] = []
    itest_notes: list[str] = []
    itest_env: list[str] = []
    if itest_scripts and args.include_itest:
        itest_cov, itest_failed, itest_notes, itest_env = run_itest_lane(
            m, itest_scripts)
        failed += itest_failed
        # 环境没就绪的报错不算产品缺陷 ⇒ 不进"测试全绿"的阻塞项
        setup_errors += itest_env
    _prefix, script_name = project_test_cmd(m)
    runner_note = f"（用项目自己的 {script_name} 命令）"
    if args.verbose and raw:
        # **原始输出也要脱敏** —— 它是测试进程的 stdout/stderr，里面可能有
        # 目标仓库写死的凭据；而报告会被贴成 PR 评论（P3-1 之后 stderr 也进
        # 报告文件了）⇒ 不脱敏就是一条新的泄露路径。
        print(redact.redact(raw[-3000:]), file=sys.stderr)

    tests_found = bool(m.tests or m.itests)
    tests_ran = _tests_ran(m, gate_scripts, raw, cov, failed, itest_notes)
    # 计划只解析一次：判定点引擎与故障策略节共用同一份（`check_requirement` 走的是
    # 路径，不受影响）。
    dpe_plan, _dpe_err = _dpe_plan(m, args.plan)
    checks = [
        check_tests_green(failed, setup_errors, tests_found=tests_found,
                          tests_ran=tests_ran),
        check_reproducibility(run_outcomes, tests_found=tests_found,
                              tests_ran=tests_ran),
        check_failure_diagnostics(failed, tests_found=tests_found,
                                  tests_ran=tests_ran),
        check_test_hygiene(m),
        check_coverage(m, cov, "" if cov else raw, runner_note,
                       lane_notes=lane_notes, itest_cov=itest_cov,
                       itest_notes=itest_notes,
                       min_line=getattr(args, "min_line_coverage", None),
                       min_branch=getattr(args, "min_branch_coverage", None),
                       repo_threshold=repo_coverage_threshold(root)),
        check_uncovered_exports(m, idx),
        check_test_strength(m, args),
        check_schema(m, query_schema(m, args.database_url or
                                     os.environ.get("POSTGRES_URL", ""))),
        check_vector_schema(m),
        check_data_flow(m, root, getattr(args, "test_tenant", []),
                        drift_re=getattr(args, "drift_re", None),
                        header_re=getattr(args, "header_re", None),
                        tenant_prefixes=getattr(args, "test_tenant_prefix", None),
                        csv_pairs=getattr(args, "csv_pairs", None),
                        tenant_col=getattr(args, "tenant_col", None)),
        check_data_accuracy(m, root),
        check_requirement(m, args.plan),
        check_extensibility(m, idx),
        check_no_wheels(m, idx),
        check_open_source(m),
        check_oracle_independence(m),
    ]

    # ---- 判定点引擎（规格 §7）：机器推导 ↔ 人工计划 双向对齐 ----
    # 没计划就不推导：三条判据全是「计划相对」的，没计划时判据一律 skipped，
    # 推导只会白扫一遍模块（还会拖慢每次调用）。
    dpe_analysis = None
    if dpe_plan is not None:
        dpe_analysis = derive_plan_analysis(
            root, _dpe_modules(m, dpe_plan),
            prefer=getattr(args, "analysis_backend", "auto"))
    dpe_mode = getattr(args, "discriminating", "auto")
    dpe_fmt = detect_plan_format(dpe_plan) if dpe_plan else "v1"
    dpsp = None
    if dpe_plan is not None and dpe_mode != "off":
        # auto：只对判定点粒度的计划跑（v1 计划里没有 DP 列，跑了也对不上）
        if dpe_mode in ("quick", "full") or dpe_fmt == "v2":
            dpsp = _dpe_run_dpsp(m, root, dpe_plan, dpe_analysis, dpe_mode)
    dpe_lenient = bool(getattr(args, "lenient", False))
    checks.extend([
        check_plan_alignment(m, args.plan, dpe_analysis, lenient=dpe_lenient),
        check_decision_coverage(m, args.plan, dpe_analysis, lenient=dpe_lenient),
        check_pin_discriminating(m, args.plan, dpsp, lenient=dpe_lenient),
        check_invariant_coverage(m, args.plan),
    ])
    dpe_acc = _dpe_accounting(dpe_analysis, dpe_plan)
    dpe_align = _dpe_alignment(dpe_analysis, dpe_plan)
    dpe_disc = _dpe_discriminating(dpsp, dpe_plan)

    # ---- 健壮性（规格 §5）：两条静态判据 + 三条实测判据 ----
    # 故障车道很贵（基线一遍 + 每个故障点各一遍全量测试）⇒ 显式 opt-in，
    # 与 `--mutation-check` / `--repeat` / `--include-itest` 同一条口径。
    fault_section = (dpe_plan is not None
                     and _fault_section_lines(dpe_plan) is not None)
    fault_rows = parse_fault_rows(dpe_plan) if dpe_plan is not None else []
    fault_lane: FaultLaneResult | None = None
    if getattr(args, "fault_lane", False) and fault_section:
        fault_lane = run_fault_lane(
            m, root, [], plan=dpe_plan,
            # 列表而不是 dict：两个故障点可以声明同一张表但不同的残留判定，
            # dict 会让后一行把前一行挤掉（5.5 随后拿同一个数描述两条声明）。
            tables=[(r.table, r.residual) for r in fault_rows
                    if r.table and r.residual] or None)
    checks.extend([
        *check_error_blocks(m, root, cov, itest_cov,
                            prefer=getattr(args, "analysis_backend", "auto")),
        check_fault_tolerated(fault_lane, section=fault_section),
        check_fault_asserted(fault_lane, fault_rows, section=fault_section),
        check_no_half_state(fault_lane, fault_rows, section=fault_section),
    ])
    fault_runs = fault_lane.runs if fault_lane is not None else []
    n_fault_points = sum(1 for r in fault_runs if r.injected)
    n_fault_unasserted = sum(1 for r in fault_runs
                             if r.injected and r.green and not r.asserted)

    # ---- 报告层脱敏：凭据不进报告（报告会被贴成 PR 评论）----
    # 失败用例的完整报错文本在 evidence 里，而 GitHub Action 会把整份报告
    # 贴成 PR 评论 —— 那是一个会被持久化、被索引、可能公开的载体。
    # 目标仓库测试里写死的 key / 连接串就这么明文落进了公开评论。
    # 脱敏发生在**报告层**（这里），不在 `_failed_tests_detail` 内部 ——
    # 后者的返回值还要供 `check_failure_diagnostics` 判定「有没有带上
    # 期望值与实际值」，那里靠 expected/actual/got 这些词，不能碰。
    n_redacted = _redact_checks(checks)

    # ---- 与上次对比（可选）----
    # 判据是静态的，**趋势才是日常要的东西**。快照就是上一份
    # `readiness.py --json` 的输出 —— 不新增任何输出格式。
    cmp_result = None
    cmp_note = ""
    compare_spec = getattr(args, "compare", None)
    compare_path = compare.resolve_snapshot_path(compare_spec, root, m.path)
    if compare_path is not None:
        # **首次使用不算错**：默认位置上还没有快照（第一次跑必然如此）⇒
        # 说一句「没有可比的上次」然后继续 —— 自动化流程（每次 --snapshot
        # --compare 一起跑）不能被第一次跑打断。
        # 但**显式指定**的路径不存在 ⇒ 那是打错了 ⇒ 报错退出。
        is_default = (compare_spec == compare.DEFAULT_SNAPSHOT_MARK)
        try:
            before_snap = compare.load_snapshot(
                compare_path, missing_ok=is_default)
        except compare.SnapshotMissing as e:
            print(f"::error::{e}", file=sys.stderr)
            return 2
        except ValueError as e:
            print(f"::error::{e}", file=sys.stderr)
            return 2
        if before_snap is None:
            cmp_note = ("（没有可比的上次快照 —— 这是第一次，"
                        "这次的已经存下来了，下次就有得比了）")
        else:
            after_snap = compare.snapshot_from_dicts(
                m.path, [c.__dict__ for c in checks])
            cmp_result = compare.compare(before_snap, after_snap)

    # ---- 结论：证据分层 + 三档，不用"达到交付条件"这种裁决措辞 ----
    # 为什么不是裁决：工具掌握的是"11 条机械判据的实测状态"，不是"这个模块能不能
    # 交付客户"。那两者之间隔着一整层未言明的推理（需求是否被正确理解、性能、安全、
    # 运维就绪都不在判据内）。所以输出的是**证据清单**，决策留给有职责的人。
    fails = [c for c in checks if c.status == "fail"]
    # **规范里写「阻塞：否」的判据，fail 也不计进阻塞项**（2026-12-29 对齐
    # criteria-spec.md）。原来 `fails` 把所有 fail 一律算阻塞 ⇒ 静态信号
    # 不但能支撑否决，还能独自让退出码非 0，与规范「阻塞：否」直接冲突：
    # 实测 attest 自己身上 3 项阻塞（hygiene / uncovered-exports /
    # data-flow）全来自静态信号。规范侧的分类才是权威（§1 每条的「阻塞」行）。
    #
    # `coverage` 不在这里：它的 fail 只在**仓库自己的闸门/显式阈值**下出现
    # （没有闸门时判 skipped 不判 fail）⇒ 那种 fail 就是真阻塞。
    advisory_fails = [c for c in fails if c.key in NON_BLOCKING_KEYS]
    blocking_fails = [c for c in fails if c.key not in NON_BLOCKING_KEYS]
    warns = [c for c in checks if c.status == "warn"]
    no_signal = [c for c in checks if c.status in ("skipped", "untested")]
    # 「实测通过」只数 executed —— 静态信号永远不能算进实测通过里。
    passed = [c for c in checks if c.status == "pass"
              and c.evidence_kind == "executed"]
    static_signals = [c for c in checks if c.evidence_kind == "static"]
    # 关键判据（测试是否绿）没测到 ⇒ 不能说"测过了"。退出码据此非 0，
    # 否则一个零测试的仓库会在 CI 里拿到绿灯。
    key_untested = [c for c in checks if c.key == "tests-green"
                    and c.status in ("skipped", "untested")]
    # 静态信号永远不能单独支撑"通过"：没有一条实测判据通过时，不给肯定结论。
    only_static = not passed and not fails

    # ---- 机器可读载荷：--json / 快照 / 对比共用同一份 ----
    # 为什么要一份：快照就是这份 JSON —— 做成两份就多一个必须同步的分支
    # （判据字段一改，快照格式就悄悄漂了）。
    payload = {
        # **机器可读契约的版本号**（roadmap Phase 1 那条「a stable
        # machine-readable contract, versioned, so a CI job can gate on it」
        # 之前一直没做）。没有它，CI 无法判断"读到的这份 JSON 是不是我
        # 写的那套字段"。`schema_version` 只在**破坏性变更**（删字段 /
        # 改语义）时 +1；新增字段不动它。
        "schema_version": PAYLOAD_SCHEMA_VERSION,
        "module": m.path,
        "tables": m.tables,
        # **哪些判据有更好的现成工具**（2026-12-29 审计）：CI 或消费方据此
        # 决定"这条要不要自己跑一个真工具"，而不是把 attest 的弱信号当保证。
        "recommended_tools": {
            c.key: RECOMMENDED_TOOLS[c.key] for c in checks
            if c.key in RECOMMENDED_TOOLS
            and "无直接替代" not in RECOMMENDED_TOOLS[c.key]
        },
        "checks": [c.__dict__ for c in checks],
        # 脱敏了几处凭据 —— 报告会被贴成 PR 评论，得让人知道发生过这事
        "redacted_secrets": n_redacted,
        # 三段都是**顶层并列键**，不进 conclusion（规格 §7.4）
        "decision_points": dpe_acc,
        "alignment": dpe_align,
        "discriminating": dpe_disc,
        # 与上次的对比（可选）—— 机器可读的变化清单
        "comparison": (cmp_result.to_dict() if cmp_result else None),
        "conclusion": {
            "blocking": len(blocking_fails),
            # 规范写「阻塞：否」的 fail 落在「待人工确认」里 —— 它仍然是
            # 一条要处理的信号，只是**不独自决定退出码**（规范的口径）。
            "needs_human": len(warns) + len(advisory_fails),
            "advisory_fails": len(advisory_fails),
            "no_signal": len(no_signal),
            "measured_pass": len(passed),
            "static_signals": len(static_signals),
            "fault_points": n_fault_points,
            "fault_unasserted": n_fault_unasserted,
            "not_judged": list(NOT_JUDGED),
            "exit_rule": "有阻塞项，或关键判据（测试是否绿）没测到 ⇒ 退出码 1",
            # 英文孪生：英文 README 要能**逐字**引用这条规则（人写的中文改写会漂）。
            "exit_rule_en": ("A blocking item, or a key criterion that could not be "
                             "measured at all ⇒ exit code 1"),
        },
    }

    # ---- 存快照（可选）----
    # **只有用户显式要时才写盘** —— 默认路径上 attest 仍然不改用户的仓库。
    # 写的是**机器可读载荷**，不是终端报告：快照要给下一次对比用。
    snapshot_written = None
    snapshot_path = compare.resolve_snapshot_path(
        getattr(args, "snapshot", None), root, m.path)
    if snapshot_path is not None:
        try:
            snapshot_written = str(compare.save_snapshot(
                snapshot_path, payload))
        except OSError as e:
            print(f"::error::快照写不进去：{e}", file=sys.stderr)
            return 2

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        if snapshot_written:
            print(f"（快照已存：{snapshot_written}）", file=sys.stderr)
        return 1 if (blocking_fails or key_untested) else 0

    print(f"\n交付就绪度分析 — {m.path}")
    print(f"仓库：{root}")
    print(f"源码 {len(m.sources)} 文件（+{len(m.support)} 个测试支撑）"
          f" / 单测 {len(m.tests)} 个"
          f" / itest {len(m.itests)} 个"
          + (f" / 表 {', '.join(m.tables)}" if m.tables else ""))
    if n_redacted:
        # 说清「这里原来是凭据」而不是静默改写 —— 读报告的人得知道
        print(f"（已脱敏 {n_redacted} 处凭据：报告会被贴成 PR 评论，"
              f"不脱敏就会明文落进公开评论）")
    print()

    if dpe_plan is not None:
        _dpe_print_section(dpe_acc, dpe_align, dpe_disc)

    _print_section("已实测", [c for c in checks if c.evidence_kind == "executed"])
    _fault_report_section(fault_lane)
    _print_section("静态信号（不能单独支撑「通过」）",
                   [c for c in checks if c.evidence_kind == "static"])
    _print_section("未实测", [c for c in checks if c.evidence_kind == "untested"])
    _print_recommended_tools(checks)

    # 与上次的对比 —— 放在结论行**之前**：先看变化，再看现在怎么样。
    if cmp_result is not None:
        print(compare.render(cmp_result))
    elif cmp_note:
        print("── 与上次对比 " + "─" * 24)
        print(f"  {cmp_note}")
        print()

    print("── 本工具不判定 " + "─" * 32)
    print("  " + " · ".join(NOT_JUDGED))
    print("  上面只是测试就绪度的实测结果；「能不能交付」仍要人判断。")
    print()

    # ── 交付前置条件 ──────────────────────────────────────────────────
    # 三条：证据齐（没阻塞、关键判据测到了）、计划已确认（人或 agent 都行）、
    # 本工具不判定的八项各有归属。**这不是新的一条判据** —— 判据条数不变，
    # 它只是把「证据 → 能不能进交付流程」这段缺口显式化。
    print("── 交付前置条件 " + "─" * 30)
    pre_ok = True
    if not blocking_fails and not key_untested:
        print("  ✓ 证据没有阻塞项，关键判据也测到了")
        if advisory_fails:
            print(f"  · 另有 {len(advisory_fails)} 条静态信号判据不达标"
                  f"（规范写「阻塞：否」，需人工确认）")
    else:
        pre_ok = False
        extra = f"、{len(key_untested)} 条关键判据没测到" if key_untested else ""
        print(f"  ✗ 证据还差：{len(blocking_fails)} 项阻塞{extra}")
    if dpe_plan is None:
        pre_ok = False
        print("  ✗ 没给计划文件 ⇒ 需求覆盖与确认无从谈起（--plan）")
    else:
        if dpe_plan.reviewed:
            who = getattr(dpe_plan, "review_by", "") or ""
            print("  ✓ 计划已确认" + (f"（确认者：{who}）" if who else ""))
        else:
            pre_ok = False
            print(f"  ✗ 计划未经确认：{dpe_plan.review_note}")
        missing = list(getattr(dpe_plan, "not_judged_missing", []) or [])
        if not missing:
            print(f"  ✓ 本工具不判定的 {len(NOT_JUDGED)} 项都有人认领并给了依据")
        else:
            pre_ok = False
            print(f"  ✗ 本工具不判定的 {len(missing)} 项没人认领："
                  + "、".join(missing))
    print("  ⇒ " + ("前置条件齐了，可以进交付流程（最后的决定仍然是人的）"
                     if pre_ok else "前置条件不齐，还不能进交付流程"))
    print()

    print(f"结论：{len(blocking_fails)} 项阻塞 · "
          f"{len(warns) + len(advisory_fails)} 项待人工确认 · "
          f"{len(no_signal)} 项无信号"
          + (f" · {len(passed)} 项实测通过" if passed else "")
          + (f"（另有 {len(static_signals)} 条静态信号）"
             if static_signals else "")
          + f" · 故障点 {n_fault_points} · 故障未断言 {n_fault_unasserted}")
    for c in blocking_fails:
        print(f"  ✗ {c.title}：{c.detail}")
    for c in advisory_fails:
        print(f"  · {c.title}：{c.detail}（静态信号，规范：不阻塞）")
    for c in key_untested:
        print(f"  ○ {c.title}：{c.detail}")
    if only_static:
        print("  （没有一条实测判据通过 —— 静态信号不足以支撑任何肯定结论）")
    print("退出码 1 = 有阻塞项，或关键判据（测试是否绿）没测到")
    return 1 if (blocking_fails or key_untested) else 0


def _parse_csv_pairs(items: list[str]) -> list[tuple[str, str]]:
    """`a.csv=b.csv` / `a.csv:b.csv` ⇒ [(a, b)]。"""
    out: list[tuple[str, str]] = []
    for it in items or []:
        for sep in ("=", ":"):
            if sep in it:
                a, b = it.split(sep, 1)
                a, b = a.strip(), b.strip()
                if a and b:
                    out.append((a, b))
                break
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("module", help="模块路径（相对仓库根）")
    ap.add_argument("--repo", default=".", help="仓库根")
    ap.add_argument("--plan", default=None, help="需求测试计划文件")
    ap.add_argument("--database-url", default=None,
                    help="PG 连接串（默认取 POSTGRES_URL）")
    ap.add_argument("--json", action="store_true", help="机器可读输出")
    ap.add_argument("--compare", nargs="?", const=compare.DEFAULT_SNAPSHOT_MARK,
                    metavar="上次.json",
                    help="与上一次的 readiness.py --json 输出对比 —— "
                         "报出哪些判据变好、变差、新暴露、信号丢了。"
                         "不带文件名 ⇒ 用默认位置"
                         "（<仓库根>/.attest/<模块名>.json，按模块分开）")
    ap.add_argument("--snapshot", nargs="?", const=compare.DEFAULT_SNAPSHOT_MARK,
                    metavar="文件",
                    help="把这次的机器可读结果存成快照（下次 --compare 用）—— "
                         "**显式要求时才写盘**，默认不改你的仓库。"
                         "不带文件名 ⇒ 存到默认位置"
                         "（<仓库根>/.attest/<模块名>.json，按模块分开）")
    ap.add_argument("--verbose", action="store_true", help="打印测试原始输出")
    ap.add_argument("--test-tenant", action="append", default=[],
                    help="声明测试租户（可重复；精确名或前缀）—— "
                         "测试租户的漂移是夹具状态，不阻塞交付")
    ap.add_argument("--include-itest", action="store_true",
                    help="把真后端 itest 车道也算进覆盖率（要连 PG + 向量库，慢）")
    ap.add_argument("--repeat", type=int, default=1,
                    help="把测试车道跑几遍以判「测试结果可复现」"
                         "（默认 1 = 不重复，判「未实测」；"
                         "--repeat 2 起才比两次结论，flaky 会判红）")
    ap.add_argument("--test-dir", action="append", default=[],
                    help="额外的测试目录（相对仓库根；可重复）—— "
                         "仓库级 test/ tests/ spec/ 之外还有别处放测试时用它")
    ap.add_argument("--min-line-coverage", type=float, default=None,
                    help="行覆盖率门槛（默认**不**用通用阈值：没有仓库闸门时"
                         "判 skipped，不判 fail）")
    ap.add_argument("--min-branch-coverage", type=float, default=None,
                    help="分支覆盖率门槛（同上）")
    ap.add_argument("--drift-pattern", default=None,
                    help="对账输出里『漂移行』的正则（默认认 漂移/❌/drift）")
    ap.add_argument("--table-header-pattern", default=None,
                    help="对账输出里表头/分隔行的正则（默认认 一致性/租户/---）")
    ap.add_argument("--test-tenant-prefix", action="append", default=[],
                    help="测试租户前缀（可重复；给了就**替换**内置默认表）")
    ap.add_argument("--csv-pair", action="append", default=[],
                    help="CSV 对照关系 a.csv=b.csv（可重复）—— 按声明配对，"
                         "不做两两配对")
    ap.add_argument("--tenant-col", default=None,
                    help="租户列名（CSV 里定位租户的那一列）")
    ap.add_argument("--dry-run", action="store_true",
                    help="只列出候选脚本与将执行的命令，然后退出（不执行）")
    ap.add_argument("--mutation-check", action="store_true",
                    help="测试强度：把源码改坏，看测试会不会红（变异测试的轻量版）"
                         "—— 要复制工作区并多次跑测试，很贵，默认不跑")
    ap.add_argument("--fault-lane", action="store_true",
                    help="跑聚合故障车道：先跑一遍无注入基线，再按计划「故障策略」节"
                         "逐个故障点各注入一次（很贵：故障点数 + 1 遍全量测试；"
                         "不跑时三条故障判据判未实测）")
    ap.add_argument("--lenient", action="store_true",
                    help="只提醒不阻塞：三条判定点判据的报红一律降成警告")
    ap.add_argument("--discriminating", choices=("auto", "off", "quick", "full"),
                    default="auto",
                    help="钉的区分力自证：auto=只对判定点粒度的计划跑；"
                         "off=不跑；quick=少跑几条；full=多跑几条（很贵）")
    ap.add_argument("--analysis-backend", choices=("auto", "b1", "b2", "l2"),
                    default="auto",
                    help="判定点推导的后端：auto=有 TS AST 就用；"
                         "l2=只用词法回退（推导等级会标成 L2，三条判据不硬判）")
    args = ap.parse_args(argv)
    for name, pat in (("--drift-pattern", args.drift_pattern),
                      ("--table-header-pattern", args.table_header_pattern)):
        if pat:
            try:
                re.compile(pat)
            except re.error as e:
                print(f"{name} 不是合法正则：{pat!r}（{e}）", file=sys.stderr)
                return 2
    args.drift_re = re.compile(args.drift_pattern) if args.drift_pattern else None
    args.header_re = (re.compile(args.table_header_pattern)
                      if args.table_header_pattern else None)
    args.csv_pairs = _parse_csv_pairs(args.csv_pair)
    args.test_tenant_prefix = args.test_tenant_prefix or None
    return run_readiness(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
