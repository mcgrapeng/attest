#!/usr/bin/env python3
"""错误处理块抽取的回归测试。

错误处理块 = 源码里「出错了会走进去」的那一段：Python 的 `except` / `raise`，
TS 的 `catch` / `.catch()` / `!== null` 检查。每块带范围（起止行）与
**可观测性**（块里有没有把错误记下来的调用）—— 后面两条新判据拿它当输入。

盯三件事：
1. **范围对** —— 块从哪一行到哪一行，不许吞掉相邻语句。
2. **可观测性判得对** —— 有 log/logger/warn/error/... 才是 observable。
3. **降级不丢已解析的那一侧** —— TS 后端缺失时 Python 块的完整结果照样返回，
   note 写明哪一侧降级、为什么（缺能力绝不静默报绿）。

    python3 skills/attest/scripts/test_error_blocks.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from decision_points import TsBackend, detect_backend  # noqa: E402
from error_blocks import (  # noqa: E402
    ErrorBlock,
    ErrorBlockAnalysis,
    extract_error_blocks,
    python_error_blocks,
)

FAILURES: list[str] = []


def expect(cond: bool, label: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        FAILURES.append(label)


def _write(root: Path, rel: str, src: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(src, encoding="utf-8")


def _find_backend(prefer: str = "auto") -> TsBackend | None:
    """本机能不能拿到可用的 TS 后端：当前目录 + `ATTEST_TS_ROOTS` 里的根。"""
    roots = [Path.cwd().resolve()]
    for raw in os.environ.get("ATTEST_TS_ROOTS", "").split(os.pathsep):
        if raw.strip():
            roots.append(Path(raw.strip()).resolve())
    for root in roots:
        backend = detect_backend(root, prefer=prefer)
        if backend is not None:
            return backend
    return None


TS_SRC = (
    "export async function load(id: string) {\n"
    "  try {\n"
    "    await client.query('select 1');\n"
    "  } catch (e) {\n"
    "    logger.error(e);\n"
    "    throw e;\n"
    "  }\n"
    "  return fetchRow(id).catch((err) => { report(err); });\n"
    "}\n"
    "export function check(err: Error | null) {\n"
    "  if (err !== null) {\n"
    "    log(err);\n"
    "  }\n"
    "}\n"
)


# ---------------------------------------------------------------- Python 侧


def test_python_except_block_range() -> None:
    print("\nPython except：范围 = handler 起止行，块里有 log ⇒ observable")
    src = ("def f():\n"
           "    try:\n"
           "        g()\n"
           "    except ValueError:\n"
           "        log('x')\n"
           "        return None\n")
    blocks, err = python_error_blocks("a.py", src)
    expect(not err, f"解析没报错（实际 {err!r}）")
    expect(len(blocks) == 1, f"一个块（实际 {len(blocks)}）")
    if len(blocks) != 1:
        return
    b = blocks[0]
    expect(b.kind == "except", f"kind 是 except（实际 {b.kind}）")
    expect(b.start_line == 4 and b.end_line == 6,
           f"范围是 4-6（实际 {b.start_line}-{b.end_line}）")
    expect(b.observable, f"块里有 log ⇒ observable（实际 {b.observable}）")


def test_python_except_without_logging() -> None:
    print("\nPython except：块里只有 return ⇒ 不可观测")
    src = ("def f():\n"
           "    try:\n"
           "        g()\n"
           "    except ValueError:\n"
           "        return None\n")
    blocks, _err = python_error_blocks("a.py", src)
    expect(len(blocks) == 1 and not blocks[0].observable,
           f"observable=False（实际 {[b.observable for b in blocks]}）")


def test_python_raise_block() -> None:
    print("\nPython raise：算一个块，范围是 raise 语句本身")
    src = "def f():\n    raise ValueError('x')\n"
    blocks, _err = python_error_blocks("a.py", src)
    expect(len(blocks) == 1 and blocks[0].kind == "raise",
           f"一个 raise 块（实际 {[(b.kind, b.start_line) for b in blocks]}）")
    if blocks:
        expect(blocks[0].start_line == 2 and blocks[0].end_line == 2,
               f"范围是 2-2（实际 {blocks[0].start_line}-{blocks[0].end_line}）")


def test_python_observable_keywords() -> None:
    print("\n可观测性：关键词子串匹配、不区分大小写；没有调用不算")
    for call in ("logger.warning(e)", "self.log.error(e)", "metrics.track(e)"):
        src = ("def f():\n"
               "    try:\n"
               "        g()\n"
               "    except OSError as e:\n"
               f"        {call}\n")
        blocks, _err = python_error_blocks("a.py", src)
        expect(blocks and blocks[0].observable, f"{call} ⇒ observable")
    src = ("def f():\n"
           "    try:\n"
           "        g()\n"
           "    except OSError:\n"
           "        cleanup()\n")
    blocks, _err = python_error_blocks("a.py", src)
    expect(blocks and not blocks[0].observable, "cleanup() 不算可观测")


def test_python_parse_failure_is_reported() -> None:
    print("\nPython 解析失败：不崩、也不给一张静默的空清单")
    blocks, err = python_error_blocks("a.py", "def f(:\n")
    expect(not blocks, "解析失败不产块")
    expect("解析失败" in err or bool(err), f"给出失败原因（实际 {err!r}）")


# ---------------------------------------------------------------- 组合与降级


def test_python_only_is_l3() -> None:
    print("\n等级：全是 Python 文件 ⇒ L3")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        _write(root, "pkg/a.py", "def f():\n"
                                 "    try:\n"
                                 "        g()\n"
                                 "    except ValueError:\n"
                                 "        log('x')\n")
        an = extract_error_blocks(root, ["pkg/a.py"])
    expect(an.level == "L3", f"level 是 L3（实际 {an.level}：{an.note}）")
    expect(len(an.blocks) == 1 and an.blocks[0].kind == "except",
           f"拿到 except 块（实际 {[(b.kind, b.start_line) for b in an.blocks]}）")


def test_ts_no_backend_degrades_to_l2() -> None:
    print("\n降级：只有 TS 文件且后端不可用 ⇒ L2 且没有块")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        _write(root, "src/a.ts", TS_SRC)
        an = extract_error_blocks(root, ["src/a.ts"], prefer="l2")
    expect(an.level == "L2", f"level 是 L2（实际 {an.level}）")
    expect(an.blocks == [], f"blocks 为空（实际 {an.blocks}）")
    expect("降级" in an.note and "后端" in an.note,
           f"note 写明降级原因（实际 {an.note!r}）")


def test_ts_no_backend_keeps_python_blocks() -> None:
    print("\n降级：TS 侧降级时 Python 侧的完整结果照样返回")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        _write(root, "pkg/a.py", "def f():\n"
                                 "    try:\n"
                                 "        g()\n"
                                 "    except ValueError:\n"
                                 "        log('x')\n")
        _write(root, "src/a.ts", TS_SRC)
        an = extract_error_blocks(root, ["pkg/a.py", "src/a.ts"], prefer="l2")
    expect(an.level == "L2", f"level 是 L2（实际 {an.level}）")
    expect(len(an.blocks) == 1 and an.blocks[0].file == "pkg/a.py",
           f"Python 块还在（实际 {[(b.file, b.kind) for b in an.blocks]}）")
    expect("降级" in an.note, f"note 写明哪一侧降级（实际 {an.note!r}）")


def test_ts_catch_block_via_backend() -> None:
    print("\nTS 后端：catch / .catch() / !== null 三类块")
    backend = _find_backend()
    if backend is None:
        print("  skip 本机没有可用的 TypeScript 后端")
        return
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        _write(root, "src/a.ts", TS_SRC)
        an = extract_error_blocks(root, ["src/a.ts"])
    expect(an.level == "L3", f"level 是 L3（实际 {an.level}：{an.note}）")
    kinds = {b.kind for b in an.blocks}
    expect("catch" in kinds, f"有 catch 块（实际 {sorted(kinds)}）")
    expect("reject" in kinds, f"有 .catch() 块（实际 {sorted(kinds)}）")
    expect("errcheck" in kinds, f"有 !== null 检查块（实际 {sorted(kinds)}）")
    expect(all(b.end_line >= b.start_line for b in an.blocks),
           f"每块 end_line >= start_line（实际 {[(b.start_line, b.end_line) for b in an.blocks]}）")
    catch_blocks = [b for b in an.blocks if b.kind == "catch"]
    expect(catch_blocks and catch_blocks[0].observable,
           f"catch 块里有 logger.error ⇒ observable（实际 {[b.observable for b in catch_blocks]}）")
    expect(all(b.file == "src/a.ts" for b in an.blocks), "块都归属到 TS 文件")


def test_errcheck_requires_error_identifier() -> None:
    print("\nerrcheck：只有「null vs 错误标识符」才算错误检查，空值守卫不算")
    backend = _find_backend()
    if backend is None:
        print("  skip 本机没有可用的 TypeScript 后端")
        return
    cases = [
        # (源码, 期望块数, 期望 observable；None = 不查)
        ("if (user !== null) { save(user); }", 0, None),
        ("if (err !== null) { log(err); }", 1, True),
        ("if (result.error !== null) { report(result.error); }", 1, None),
        ("if (null !== null) { x(); }", 0, None),
    ]
    for stmt, want, want_observable in cases:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write(root, "src/a.ts", f"function f() {{\n  {stmt}\n}}\n")
            an = extract_error_blocks(root, ["src/a.ts"])
        got = an.blocks
        expect(len(got) == want, f"{stmt} ⇒ {want} 个块（实际 {len(got)}）")
        if want and got and want_observable is not None:
            expect(got[0].kind == "errcheck" and got[0].observable == want_observable,
                   f"{stmt} ⇒ errcheck 且 observable={want_observable}"
                   f"（实际 {got[0].kind} / {got[0].observable}）")
        if want and got:
            expect(got[0].kind == "errcheck", f"{stmt} 的块种类是 errcheck"
                                              f"（实际 {got[0].kind}）")


def test_dataclasses_have_briefed_fields() -> None:
    print("\n数据模型：字段与简报一致")
    b = ErrorBlock(file="a.py", start_line=1, end_line=2, kind="except",
                   observable=True, detail="except ValueError")
    an = ErrorBlockAnalysis(level="L3", backend="py-ast", note="", blocks=[b])
    expect((b.file, b.start_line, b.end_line, b.kind, b.observable, b.detail)
           == ("a.py", 1, 2, "except", True, "except ValueError"),
           "ErrorBlock 六个字段")
    expect((an.level, an.backend, an.note, an.blocks) == ("L3", "py-ast", "", [b]),
           "ErrorBlockAnalysis 四个字段")


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass
    test_python_except_block_range()
    test_python_except_without_logging()
    test_python_raise_block()
    test_python_observable_keywords()
    test_python_parse_failure_is_reported()
    test_python_only_is_l3()
    test_ts_no_backend_degrades_to_l2()
    test_ts_no_backend_keeps_python_blocks()
    test_ts_catch_block_via_backend()
    test_errcheck_requires_error_identifier()
    test_dataclasses_have_briefed_fields()
    print()
    if FAILURES:
        print(f"{len(FAILURES)} 项失败:")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
