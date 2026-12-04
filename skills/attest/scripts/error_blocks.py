#!/usr/bin/env python3
"""错误处理块抽取 —— 源码里「出错了会走进去」的那一段，连范围与可观测性一起抽出来。

只回答两个问题：**这段错误处理在哪几行**，以及**它有没有把错误记下来**
（块里调了 log / logger / warn / error / report / emit / track / metric / span
之一）。断言什么、算不算合格，永远由人给 —— 本模块只报事实。

种类（两侧共用一张表）：

    Python：except（`except X:` 整个 handler）/ raise（`raise ...` 语句）
    TS/JS ：catch（CatchClause）/ reject（`.catch(...)` 的**回调体**）/
            errcheck（`err !== null` 这类对**错误标识符**的空值检查的**then 分支**；
            `user !== null` 不算）

    TS 的 reject / errcheck 取的是**处理体**，不含条件行或 `.catch(` 那一行 ——
    那些行在 happy path 上必然执行，5.1 问「块里每一行都没被覆盖」时把它们算进去
    就永远判不出「从未进入」。

等级按**文件构成**判定：全是 Python ⇒ L3（标准库 `ast`，不需要任何后端）；
含 TS/JS 且后端可用 ⇒ L3；含 TS/JS 但后端不可用 ⇒ L2。降级只影响 TS/JS 那一侧
—— **已成功解析的那一侧照常返回完整结果**，note 写明哪一侧降级、为什么
（缺能力绝不静默报绿）。

    python3 skills/attest/scripts/error_blocks.py <root> <file> [<file> ...]
"""
from __future__ import annotations

import ast
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from decision_points import (  # noqa: E402
    _parse_ts_json, _probe_script, _run_ts_script, detect_backend)

#: 可观测性关键词 —— 子串匹配、不区分大小写（`logger.warning` 命中 `warn`）。
OBSERVABLE_WORDS: tuple[str, ...] = (
    "log", "logger", "warn", "error", "report", "emit", "track", "metric", "span")

#: 块种类全集（报告里按这个顺序归类）
KINDS: tuple[str, ...] = ("catch", "reject", "except", "raise", "errcheck")


@dataclass
class ErrorBlock:
    """一个错误处理块。行号是 1 起的闭区间 `[start_line, end_line]`。"""

    file: str
    start_line: int
    end_line: int
    kind: str
    observable: bool
    detail: str = ""


@dataclass
class ErrorBlockAnalysis:
    """一次抽取的结果。`level` 决定这份清单有多可信，报告里必须写出来。"""

    level: str = "L1"
    backend: str = "none"
    note: str = ""
    blocks: list[ErrorBlock] = field(default_factory=list)


def _is_observable_name(name: str) -> bool:
    low = name.lower()
    return any(word in low for word in OBSERVABLE_WORDS)


def _py_callee_name(func: ast.AST) -> str:
    """被调方的点号路径；根不是标识符时退回末段。

    与 JS 侧 `calleeInfo().path` 同一条规则 —— 两侧判定必须一致：
    `self.logger.info` ⇒ `self.logger.info`；`get_logger().error` 与
    `handlers[0].log` 的根是 Call / Subscript ⇒ 退回末段 `error` / `log`。
    """
    parts: list[str] = []
    cur = func
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return parts[0] if parts else ""


def _py_observable(node: ast.AST) -> bool:
    """块里有没有一个「把错误记下来」的调用。"""
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            name = _py_callee_name(sub.func)
            if name and _is_observable_name(name):
                return True
    return False


def _py_except_detail(node: ast.ExceptHandler) -> str:
    if node.type is None:
        return "except"
    return f"except {ast.unparse(node.type)}"


def python_error_blocks(file: str, source: str) -> tuple[list[ErrorBlock], str]:
    """Python 源码的错误处理块 ⇒ (块列表, 解析失败的原因)。

    解析失败给空列表 **加原因**，不是静默的空清单 —— 后者会被读成
    「这个文件没有错误处理」。
    """
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [], f"解析失败（第 {exc.lineno} 行）：{exc.msg}"
    blocks: list[ErrorBlock] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            blocks.append(ErrorBlock(
                file=file, start_line=node.lineno,
                end_line=node.end_lineno or node.lineno, kind="except",
                observable=_py_observable(node), detail=_py_except_detail(node)))
        elif isinstance(node, ast.Raise):
            blocks.append(ErrorBlock(
                file=file, start_line=node.lineno,
                end_line=node.end_lineno or node.lineno, kind="raise",
                observable=_py_observable(node),
                detail=ast.unparse(node).split("\n")[0]))
    blocks.sort(key=lambda b: (b.start_line, b.end_line, b.kind))
    return blocks, ""


def _read_source(root: Path, rel: str) -> tuple[str, str]:
    """⇒ (源码, 读不到的原因)；读得到时原因是空串。

    读不到**不能**当成空文件：`ast.parse("")` 会成功，于是「从没读过的文件」
    被算成解析成功 ⇒ 报告为一个文件宣称 L3 却一个块都没有。
    """
    try:
        return (Path(root) / rel).read_text(encoding="utf-8", errors="replace"), ""
    except OSError as exc:
        return "", f"读不到（{exc.strerror or exc}）"


def _ts_error_blocks(root: Path, ts_files: list[str],
                     backend: object) -> tuple[list[ErrorBlock], str]:
    """TS/JS 侧 ⇒ (块列表, 降级原因)；原因为空串表示这一侧没降级。"""
    if backend is None:
        return [], "TS/JS 侧降级：没有可用的 TypeScript AST 后端"
    payload_files = [{"abs": str((root / rel).resolve()), "rel": rel}
                     for rel in ts_files if (root / rel).is_file()]
    if not payload_files:
        return [], "TS/JS 侧降级：没有可解析的 TS/JS 文件（文件不存在或不是普通文件）"
    payload = {"kind": backend.kind, "cwd": str(Path(root).resolve()),
               "files": payload_files,
               "nodePath": str(Path(backend.package_dir).parent)}
    code, out, err = _run_ts_script(_probe_script(), "error_blocks",
                                    backend.package_dir, payload, Path(root))
    data, truncated = _parse_ts_json(out)
    if code != 0 or not data or not data.get("ok"):
        if truncated:
            reason = f"后端输出被截断（只拿到 {len(out)} 字节，JSON 不完整）"
        else:
            reason = str((data or {}).get("error") or err.strip() or out.strip())[:200]
        return [], f"TS/JS 侧降级：后端跑不起来：{reason}"
    blocks = [ErrorBlock(file=str(b.get("file", "")),
                         start_line=int(b.get("start") or 0),
                         end_line=int(b.get("end") or 0),
                         kind=str(b.get("kind", "")),
                         observable=bool(b.get("observable")),
                         detail=str(b.get("detail", "")))
              for b in data.get("blocks", []) if isinstance(b, dict)]
    return blocks, ""


def extract_error_blocks(root: Path, files: list[str],
                         prefer: str = "auto") -> ErrorBlockAnalysis:
    """一组源文件（TS/JS + Python 混合）的错误处理块。

    `prefer` 透传给 `detect_backend`（`l2` = 不探测，强制走降级路径）。
    """
    root = Path(root)
    py_files = [f for f in files if f.endswith(".py")]
    ts_files = [f for f in files if not f.endswith(".py")]
    blocks: list[ErrorBlock] = []
    notes: list[str] = []
    used: list[str] = []
    # 没有任何输入文件 ⇒ 什么都没分析过，绝不能报 L3 加一张静默的空清单
    rank = 1 if not files else 3

    if py_files:
        parsed = 0
        for rel in py_files:
            src, read_err = _read_source(root, rel)
            if read_err:
                notes.append(f"{rel} {read_err}")
                continue
            got, err = python_error_blocks(rel, src)
            blocks.extend(got)
            if err:
                notes.append(f"{rel} {err}")
            else:
                parsed += 1
        if parsed:
            used.append("py-ast")
            notes.append("L3 Python ast 抽取")
        else:
            rank = min(rank, 1)
    if ts_files:
        backend = detect_backend(root, prefer)
        ts_blocks, reason = _ts_error_blocks(root, ts_files, backend)
        if reason:
            notes.append(reason)
            rank = min(rank, 2)
        else:
            blocks.extend(ts_blocks)
            if backend is not None:
                used.append(backend.kind)
                notes.append(f"L3 AST 抽取（{backend.label}，{backend.kind}，"
                             f"{backend.source}）")

    return ErrorBlockAnalysis(
        level=("L3" if rank == 3 else "L2" if rank == 2 else "L1"),
        backend="+".join(used) or "none",
        note="；".join(notes) or "没有可分析的源文件",
        blocks=blocks)


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    an = extract_error_blocks(Path(argv[0]), argv[1:])
    print(f"level={an.level} backend={an.backend}")
    print(f"note={an.note}")
    for b in an.blocks:
        print(f"  {b.file}:{b.start_line}-{b.end_line} {b.kind} "
              f"observable={b.observable} {b.detail}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
