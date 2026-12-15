#!/usr/bin/env python3
"""**环境继承检查**的回归测试 —— 别让漏匹配的形态溜回来。

**为什么有这条**（2026-12-15 安全审查 P3-3）：

`check_env_inheritance.py` 是 CI 里那条「生产代码不得整份继承 os.environ」
的精确检查（它才是真正的收口，SkillSpector 的 E2 是规则级放行的）。但它
原来只匹配三种**表达式**形态：

    **os.environ / dict(os.environ) / os.environ.copy()

漏掉了**传参**形态：

    subprocess.run(cmd, env=os.environ)     ← 正则抓不到
    dict(os.environ.items())                 ← 整个 items() 塞进 dict

`env=os.environ` 的 token 形态是 `env = os . environ`，与 `**os.environ`
**没有共同形态** ⇒ 正则原理上抓不到。

**修法**：加一套 **AST** 识别（抓传参形态），正则那套继续管表达式形态。

**不能误报**：生产代码里有两处合法的 `os.environ.items()` ——
`proc_env.py`（逐键筛白名单）与 `readiness.py`（筛 PG* 变量）。
它们是**筛选**，不是整份继承。判据是「整份 environ 有没有被当成一个整体
交出去」，不是「有没有提到 os.environ」。

**这条要钉住**：
1. 五种整份继承形态全部被抓到；
2. 四种筛选 / 单键读取用法**不**被抓到；
3. 检查器扫真实生产代码时零误报。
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
import check_env_inheritance as C  # noqa: E402


def expect(cond: bool, label: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        FAILURES.append(label)


def mkdtemp() -> Path:
    p = Path(tempfile.mkdtemp())
    TMPDIRS.append(str(p))
    return p


def caught(src: str) -> list[str]:
    """这段源码被判违规了吗（AST + 正则两套都算）。"""
    import io
    import re
    import tokenize
    out = [label for _, label in C.ast_findings(src)]
    per_line: dict[int, list[str]] = {}
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type in (tokenize.COMMENT, tokenize.STRING):
                continue
            per_line.setdefault(tok.start[0], []).append(tok.string)
    except (tokenize.TokenError, IndentationError):
        per_line = {1: [src]}
    for _, parts in sorted(per_line.items()):
        text = " ".join(parts)
        for pat, label in C.PATTERNS:
            if pat.search(text):
                out.append(label)
                break
    return out


def main() -> int:
    print("\n整份继承的五种形态：全部抓到")
    cases = [
        ("subprocess.run(cmd, env=os.environ)", "env=os.environ"),
        ("env = dict(os.environ.items())", "dict(os.environ.items())"),
        ("x = {**os.environ}", "**os.environ"),
        ("x = dict(os.environ)", "dict(os.environ)"),
        ("x = os.environ.copy()", "os.environ.copy()"),
    ]
    for src, want in cases:
        hits = caught(src)
        expect(want in hits, f"{want} 被抓到（实际 {hits}）")

    print("\nenv=os.environ 是正则抓不到的 ⇒ AST 那套在起作用")
    import io
    import re
    import tokenize
    per_line: dict[int, list[str]] = {}
    src = "subprocess.run(cmd, env=os.environ)"
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type in (tokenize.COMMENT, tokenize.STRING):
            continue
        per_line.setdefault(tok.start[0], []).append(tok.string)
    text = " ".join(" ".join(parts) for parts in per_line.values())
    expect(not any(p.search(text) for p, _ in C.PATTERNS),
           "正则确实抓不到它（⇒ 必须有 AST 那套）")
    expect(bool(C.ast_findings(src)), "AST 抓到了它")

    print("\n筛选 / 单键读取：不误报")
    ok_cases = [
        "for k, v in os.environ.items():\n    pass",
        "return {k: v for k, v in os.environ.items() if k in _PG_ENV_KEYS}",
        "raw = os.environ.get('ATTEST_FAULT_SPEC', '')",
        "home = os.environ['HOME']",
        "prefix = os.environ.get('NPM_CONFIG_PREFIX')",
    ]
    for src in ok_cases:
        hits = caught(src)
        expect(not hits, f"不误报：{src[:52]!r}（实际 {hits}）")

    print("\n注释与字符串里的字样不误报")
    for src in [
        "# 之前是 {**os.environ}\npass",
        'doc = "dict(os.environ)"',
        "pass  # os.environ.copy()",
    ]:
        hits = caught(src)
        expect(not hits, f"不误报：{src[:40]!r}（实际 {hits}）")

    print("\n真实生产代码：零误报")
    rc = C.main()
    expect(rc == 0, f"检查器扫生产代码通过（退出码 {rc}）")

    print("\n检查器能抓到真实文件里的违规")
    tmp = mkdtemp()
    bad_file = tmp / "bad_prod.py"
    bad_file.write_text(
        "import os, subprocess\n"
        "subprocess.run(['x'], env=os.environ)\n",
        encoding="utf-8")
    findings = C.scan(bad_file)
    expect(bool(findings), f"扫出违规（实际 {findings}）")
    expect("env=os.environ" in " ".join(findings),
           f"说的是 env=os.environ（实际 {findings}）")

    good_file = tmp / "good_prod.py"
    good_file.write_text(
        "import os\n"
        "ALLOW = {'PATH'}\n"
        "def child_env():\n"
        "    return {k: v for k, v in os.environ.items() if k in ALLOW}\n",
        encoding="utf-8")
    expect(not C.scan(good_file), "筛选式用法不报")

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
