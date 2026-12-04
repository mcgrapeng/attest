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
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import decision_points  # noqa: E402
import error_blocks  # noqa: E402
import readiness  # noqa: E402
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


def test_ts_throw_produces_no_block() -> None:
    """设计边界：TS 的 `throw` **不产块**（抛出侧不是处理侧，抛出点已由判定点推导的
    error-path 类覆盖）。这是一条刻意的口径不对称 —— 不钉住的话，将来加一个
    `ThrowStatement` 分支会静默通过，而 Python 侧 `raise` 是产块的。"""
    print("\nTS throw：不产块（刻意的设计边界，钉住它）")
    backend = _find_backend()
    if backend is None:
        print("  skip 本机没有可用的 TypeScript 后端")
        return
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        _write(root, "src/a.ts",
               "function f() {\n  throw new Error('x');\n}\n")
        an = extract_error_blocks(root, ["src/a.ts"])
    expect(an.blocks == [],
           f"throw 不产块（实际 {[(b.kind, b.start_line) for b in an.blocks]}）")
    # 对照：Python 侧 raise 产块 —— 两侧的口径差是刻意的，不是漏实现
    py_blocks, _err = python_error_blocks(
        "a.py", "def f():\n    raise ValueError('x')\n")
    expect(len(py_blocks) == 1 and py_blocks[0].kind == "raise",
           "Python 的 raise 产块（两侧口径差是设计边界）")


def test_observable_agrees_across_languages() -> None:
    print("\n可观测性：Python 与 TS/JS 同一份调用必须判成同一个结果")
    backend = _find_backend()
    if backend is None:
        print("  skip 本机没有可用的 TypeScript 后端")
        return
    pairs = [
        # (Python 调用, TS 调用, 期望 observable)
        ("self.logger.info(e)", "this.logger.info(e)", True),
        ("get_logger().error(e)", "getLogger().error(e)", True),
        ("handlers[0].log(e)", "handlers[0].log(e)", True),
        ("cleanup()", "cleanup()", False),
    ]
    for py_call, ts_call, want in pairs:
        py_src = ("def f():\n"
                  "    try:\n"
                  "        g()\n"
                  "    except ValueError as e:\n"
                  f"        {py_call}\n")
        ts_src = ("function f() {\n"
                  "  try {\n"
                  "    g();\n"
                  "  } catch (e) {\n"
                  f"    {ts_call};\n"
                  "  }\n"
                  "}\n")
        py_blocks, _err = python_error_blocks("a.py", py_src)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write(root, "src/a.ts", ts_src)
            an = extract_error_blocks(root, ["src/a.ts"])
        ts_blocks = [b for b in an.blocks if b.kind == "catch"]
        expect(len(py_blocks) == 1 and len(ts_blocks) == 1,
               f"{py_call} / {ts_call} 各产一个块"
               f"（实际 {len(py_blocks)} / {len(ts_blocks)}）")
        if not py_blocks or not ts_blocks:
            continue
        got_py, got_ts = py_blocks[0].observable, ts_blocks[0].observable
        expect(got_py == got_ts,
               f"{py_call} 与 {ts_call} 判定相同（实际 {got_py} / {got_ts}）")
        expect(got_py == want,
               f"{py_call} / {ts_call} ⇒ observable={want}（实际 {got_py}）")


def test_errcheck_climbs_to_enclosing_guard() -> None:
    print("\nerrcheck：复合条件 / while / 括号都要爬到包住它的语句")
    backend = _find_backend()
    if backend is None:
        print("  skip 本机没有可用的 TypeScript 后端")
        return
    for head in ("if (err !== null && retryable)", "while (err !== null)",
                 "if ((err !== null))"):
        src = ("function f() {\n"
               f"  {head} {{\n"
               "    log(err);\n"
               "  }\n"
               "}\n")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write(root, "src/a.ts", src)
            an = extract_error_blocks(root, ["src/a.ts"])
        got = [b for b in an.blocks if b.kind == "errcheck"]
        expect(len(got) == 1, f"{head} ⇒ 1 个 errcheck（实际 {len(got)}）")
        if not got:
            continue
        expect(got[0].observable,
               f"{head} 块里有 log ⇒ observable（实际 {got[0].observable}）")
        # 范围是**处理体的语句**（`log(err);` 那一行），不含 `if (...) {` 那一行 ——
        # 条件行在 happy path 上必然执行，含进去 5.1 永远判不出「从未进入」。
        expect((got[0].start_line, got[0].end_line) == (3, 3),
               f"{head} 范围是处理体的语句行 3-3（实际 {got[0].start_line}-{got[0].end_line}）")


#: 探针模块：三种块形态，测试只走 happy path（错误处理一次都不进）。
#: `errcheckHit` 反过来 —— 它的错误处理**被**测到，用来钉「不误报」。
PROBE_SRC = (
    "function report(e) { return String(e); }\n"
    "function errcheck(err) {\n"
    "  if (err !== null) {\n"
    "    report(err);\n"
    "    return 1;\n"
    "  }\n"
    "  return 0;\n"
    "}\n"
    "function errcheckHit(err) {\n"
    "  if (err !== null) {\n"
    "    report(err);\n"
    "    return 1;\n"
    "  }\n"
    "  return 0;\n"
    "}\n"
    "function rejectBlock(x) {\n"
    "  return Promise.resolve(x).catch((e) => {\n"
    "    report(e);\n"
    "    return null;\n"
    "  });\n"
    "}\n"
    "function catchBlock(x) {\n"
    "  try {\n"
    "    return JSON.parse(x);\n"
    "  } catch (err) {\n"
    "    report(err);\n"
    "    return null;\n"
    "  }\n"
    "}\n"
    "module.exports = { errcheck, errcheckHit, rejectBlock, catchBlock };\n"
)

PROBE_TEST = (
    "const test = require('node:test');\n"
    "const assert = require('node:assert');\n"
    "const m = require('./probe.js');\n"
    "test('happy path only', () => {\n"
    "  assert.strictEqual(m.errcheck(null), 0);\n"
    "  assert.strictEqual(m.errcheckHit(new Error('x')), 1);\n"
    "  assert.ok(m.rejectBlock(1));\n"
    "  assert.strictEqual(m.catchBlock('{\"a\":1}').a, 1);\n"
    "});\n"
)


def test_never_entered_blocks_flagged_by_real_node_coverage() -> None:
    """I1：用 node 的**真实**覆盖率表（不是合成的 cov_record）钉 5.1 的块范围。

    块范围若含条件行 / `.catch(` 行，5.1 的「块里每一行都没被覆盖」永远不成立：
    node 只把**整行**未覆盖的行算未覆盖，而 `if (err !== null) {` 与 `.catch((e) => {`
    在 happy path 上一定被执行。范围收到处理体的语句上，才问得出「错误处理有没有被测到」。
    """
    print("\n真实 node 覆盖率：从未进入的 errcheck / reject / catch 都必须被 5.1 标记")
    import shutil
    import subprocess
    if not shutil.which("node") or _find_backend() is None:
        print("  skip 本机没有 node 或没有可用的 TypeScript 后端")
        return
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        _write(root, "src/probe.js", PROBE_SRC)
        _write(root, "src/probe.test.js", PROBE_TEST)
        (root / "package.json").write_text(
            '{"name":"probe","private":true,"version":"0.0.0"}\n', encoding="utf-8")
        m = readiness.discover_module(root, "src")
        proc = subprocess.run(["node", "--experimental-test-coverage", "--test"],
                              cwd=str(root), capture_output=True, text=True)
        cov = readiness._merge_coverage(
            [readiness._parse_cov_rows(proc.stdout + proc.stderr)])
        c1, _c2 = readiness.check_error_blocks(m, root, cov)
        an = extract_error_blocks(root, ["src/probe.js"])
    ev = " ".join(c1.evidence)
    expect(c1.status == "warn", f"5.1 有发现（实际 {c1.status}：{c1.detail[:60]}）")
    for kind in ("errcheck", "reject", "catch"):
        expect(f" {kind} " in ev, f"从未进入的 {kind} 块被标记（证据：{ev[:160]}）")
    # 范围的边界：只含处理体的语句行，不含 `if (err !== null) {` / `.catch((e) => {`
    for b in an.blocks:
        if b.kind == "errcheck" and b.start_line == 4:      # errcheck 的 then 分支
            expect((b.start_line, b.end_line) == (4, 5),
                   f"errcheck 范围是处理体语句行 4-5（实际 {b.start_line}-{b.end_line}）")
        if b.kind == "reject":
            expect((b.start_line, b.end_line) == (18, 19),
                   f"reject 范围是回调体语句行 18-19（实际 {b.start_line}-{b.end_line}）")
    # 反向：被测到的那个 errcheck（errcheckHit，语句行 11-12）不许被标记（否则就是误报）
    hit = [b for b in an.blocks if b.kind == "errcheck" and b.start_line == 11]
    expect(len(hit) == 1 and f"probe.js:{hit[0].start_line}-{hit[0].end_line}" not in ev,
           f"被测到的 errcheck 不被标记（证据：{ev[:200]}）")


def test_unreadable_or_missing_inputs_do_not_claim_l3() -> None:
    print("\n读不到 / 没有输入文件：绝不报 L3 加一张静默的空清单")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        an_py = extract_error_blocks(root, ["nope.py"])
        expect(an_py.level != "L3",
               f"Python 文件读不到 ⇒ 不是 L3（实际 {an_py.level}：{an_py.note}）")
        expect(an_py.blocks == [], f"读不到的文件不产块（实际 {an_py.blocks}）")
        expect("读不到" in an_py.note, f"note 写明读不到（实际 {an_py.note!r}）")

        an_none = extract_error_blocks(root, [])
        expect(an_none.level != "L3",
               f"files 为空 ⇒ 不是 L3（实际 {an_none.level}）")
        expect(an_none.blocks == [], "files 为空不产块")

        _write(root, "src/real.ts", "export const x = 1;\n")
        if _find_backend() is None:
            print("  skip 本机没有可用的 TypeScript 后端（TS 文件不存在那条路径）")
        else:
            an_ts = extract_error_blocks(root, ["src/nope.ts"])
            expect(an_ts.level != "L3",
                   f"TS 文件不存在 ⇒ 不是 L3（实际 {an_ts.level}：{an_ts.note}）")
            expect(an_ts.blocks == [], f"不存在的 TS 文件不产块（实际 {an_ts.blocks}）")
            expect("降级" in an_ts.note, f"note 写明降级（实际 {an_ts.note!r}）")


def test_observable_word_tables_match() -> None:
    print("\n可观测词表：Python 侧与内嵌 JS 侧必须逐字相同")
    m = re.search(r"const OBSERVABLE_WORDS = \[(.*?)\];",
                  decision_points._TS_SCRIPT, re.S)
    expect(m is not None, "内嵌 JS 里找得到 OBSERVABLE_WORDS")
    if m is None:
        return
    js_words = tuple(re.findall(r'"([^"]+)"', m.group(1)))
    expect(js_words == error_blocks.OBSERVABLE_WORDS,
           f"两侧词表相同（JS {js_words} / Python {error_blocks.OBSERVABLE_WORDS}）")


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


# ---------------------------------------------------------------- 覆盖率合并


def test_merge_coverage_keeps_uncovered() -> None:
    print("\n覆盖率合并：输出保留未覆盖行（各次未覆盖的交集）")
    per_run = [
        {"a.ts": {"line": 50.0, "branch": 0.0, "func": 0.0, "_uncovered": {3, 4, 5}}},
        {"a.ts": {"line": 60.0, "branch": 0.0, "func": 0.0, "_uncovered": {4, 5, 6}}},
    ]
    rec = readiness._merge_coverage(per_run)["a.ts"]
    expect(rec.get("uncovered") == {4, 5},
           f"uncovered = 各次未覆盖的交集（实际 {rec.get('uncovered')}）")
    # 三个既有键的值与计算方式不许变
    expect((rec["line"], rec["branch"], rec["func"]) == (75.0, 0.0, 0.0),
           f"line/branch/func 没变（实际 {rec['line']}/{rec['branch']}/{rec['func']}）")


def test_merge_coverage_single_run_keeps_all_uncovered() -> None:
    print("\n覆盖率合并：只跑过一次 ⇒ 未覆盖行原样保留")
    per_run = [{"a.ts": {"line": 50.0, "branch": 1.0, "func": 2.0,
                          "_uncovered": {7, 8}}}]
    rec = readiness._merge_coverage(per_run)["a.ts"]
    expect(rec.get("uncovered") == {7, 8},
           f"uncovered = {7, 8}（实际 {rec.get('uncovered')}）")
    expect((rec["line"], rec["branch"], rec["func"]) == (50.0, 1.0, 2.0),
           f"line/branch/func 没变（实际 {rec['line']}/{rec['branch']}/{rec['func']}）")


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
    test_ts_throw_produces_no_block()
    test_errcheck_requires_error_identifier()
    test_observable_agrees_across_languages()
    test_errcheck_climbs_to_enclosing_guard()
    test_never_entered_blocks_flagged_by_real_node_coverage()
    test_unreadable_or_missing_inputs_do_not_claim_l3()
    test_observable_word_tables_match()
    test_dataclasses_have_briefed_fields()
    test_merge_coverage_keeps_uncovered()
    test_merge_coverage_single_run_keeps_all_uncovered()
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
