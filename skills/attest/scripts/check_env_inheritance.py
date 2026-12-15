#!/usr/bin/env python3
"""检查：生产代码不得**整份继承** os.environ。

    python3 scripts/check_env_inheritance.py

为什么需要它：SkillSpector 的 E2（Env Variable Harvesting）规则太粗 ——
它把每一处 {**os.environ} 都算成 HIGH，而我们的 allowlist 是**规则级**的
（不依赖位置，改代码不会误红）。那就需要一条**精确**的检查来真正把关：

- 子进程环境必须走白名单（`proc_env.child_env`，`readiness` / `selfcheck` /
  `decision_points` / `mutation_check` 共用同一份）—— 白名单里的键才透传；
- 整份继承（`**os.environ` / `dict(os.environ)` / `os.environ.copy()` /
  `env=os.environ` / `dict(os.environ.items())`）在**生产代码**里一律不允许。

测试文件不在检查范围内：测试脚手架要把环境传给被测的子进程，那是刻意的
（真正的过滤发生在被测工具的 child_env 里）。

**两种识别方式，各管一段**：
- **正则 + tokenize**：抓 `**os.environ` / `dict(os.environ)` /
  `os.environ.copy()` 这类**表达式形态**。用 tokenize 判定「这是代码而不是
  注释/字符串」—— 否则注释里写一句「之前是 {**os.environ}」就会被当成违规。
- **AST**：抓 `env=os.environ` 这类**传参形态**（正则抓不到：它是
  `env = os . environ`，与 `**os.environ` 没有共同形态）与
  `dict(os.environ.items())`。

**AST 那套不会误报筛选式用法** —— 生产代码里有两处合法的
`os.environ.items()`：`proc_env.py`（逐键筛白名单）与 `readiness.py`
（筛 PG* 变量）。它们都是**筛选**，不是整份继承 ⇒ 判据是「整份 environ
有没有被当成一个整体交出去」，不是「有没有提到 os.environ」。

退出码：0 = 干净；1 = 有整份继承。
"""
from __future__ import annotations

import ast
import io
import re
import sys
import tokenize
from pathlib import Path

HERE = Path(__file__).resolve().parent

#: os.environ 的两个名字 —— **用常量拼**（不是字面量 `os.environ`），
#: 否则本文件自己的源码里就会出现一个「整份继承」的表达式形状，
#: 扫自己的时候会把自己报红。
_OS_NAME = "os"
_ENVIRON_ATTR = "environ"

PATTERNS = (
    # tokenize 会把表达式拆成多个 token 再用空格拼回 ⇒ 模式要容忍空白
    (re.compile(r"\*\*\s*os\s*\.\s*environ"), "**os.environ"),
    (re.compile(r"dict\s*\(\s*os\s*\.\s*environ"), "dict(os.environ)"),
    (re.compile(r"os\s*\.\s*environ\s*\.\s*copy\s*\(\s*\)"), "os.environ.copy()"),
)


def code_lines(src: str) -> list[tuple[int, str]]:
    """(行号, 该行的代码) —— 去掉注释与字符串字面量。

    同一个表达式会被拆成多个 token（`**os.environ` ⇒ `**` + `os` + `.` + `environ`），
    所以要**按行拼回**再匹配，否则永远匹配不到。
    """
    per_line: dict[int, list[str]] = {}
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type in (tokenize.COMMENT, tokenize.STRING):
                continue
            per_line.setdefault(tok.start[0], []).append(tok.string)
    except (tokenize.TokenError, IndentationError):
        return [(1, src)]
    return [(ln, " ".join(parts)) for ln, parts in sorted(per_line.items())]


def _is_environ(node: ast.AST) -> bool:
    """这个节点是不是 `os.environ` 本身（不是它的某个属性/方法）。"""
    return (isinstance(node, ast.Attribute)
            and node.attr == _ENVIRON_ATTR
            and isinstance(node.value, ast.Name)
            and node.value.id == _OS_NAME)


def _is_environ_items(node: ast.AST) -> bool:
    """这个节点是不是 `os.environ.items()`。"""
    return (isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "items"
            and _is_environ(node.func.value))


def ast_findings(src: str) -> list[tuple[int, str]]:
    """AST 层面抓「整份 environ 被交出去」⇒ [(行号, 说明)]。

    抓两种**正则抓不到**的形态：
    · `subprocess.run(cmd, env=os.environ)` —— 传参形态（token 是
      `env = os . environ`，与 `**os.environ` 没有共同形态）
    · `dict(os.environ.items())` —— 整个 items() 塞进 dict

    **不误报筛选式用法** —— 生产代码里有两处合法的 `os.environ.items()`：
    `proc_env.py`（逐键筛白名单）与 `readiness.py`（筛 PG* 变量）。
    那些是**筛选**，不是整份继承；判据是「整份 environ 有没有被当成一个
    整体交出去」，不是「有没有提到 os.environ」。
    """
    out: list[tuple[int, str]] = []
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return out
    for node in ast.walk(tree):
        # env=os.environ（关键字参数）
        if isinstance(node, ast.Call):
            for kw in node.keywords:
                if kw.arg == "env" and _is_environ(kw.value):
                    out.append((kw.value.lineno, "env=os.environ"))
        # dict(os.environ.items())
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id == "dict" and len(node.args) == 1 \
                and _is_environ_items(node.args[0]):
            out.append((node.lineno, "dict(os.environ.items())"))
    return out


def scan(path: Path) -> list[str]:
    src = path.read_text(encoding="utf-8", errors="replace")
    bad: list[str] = []
    for line_no, text in code_lines(src):
        for pat, label in PATTERNS:
            if pat.search(text):
                bad.append(f"{path.name}:{line_no} 整份继承 os.environ（{label}）")
                break
    for line_no, label in ast_findings(src):
        bad.append(f"{path.name}:{line_no} 整份继承 os.environ（{label}）")
    return bad


def main() -> int:
    targets = sorted(p for p in HERE.glob("*.py")
                     if not p.name.startswith("test_"))
    bad: list[str] = []
    for p in targets:
        bad += scan(p)
    if bad:
        print("生产代码里出现整份继承 os.environ：")
        for b in bad:
            print(f"  {b}")
        print("\n子进程环境必须走白名单（child_env / _child_env）—— "
              "白名单里的键才透传。")
        return 1
    print(f"OK：{len(targets)} 个生产脚本都没有整份继承 os.environ")
    return 0


if __name__ == "__main__":
    sys.exit(main())
