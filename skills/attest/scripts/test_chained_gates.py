#!/usr/bin/env python3
"""链式闸命令只跑到第一条的回归测试（2026-12-20）。

**这个 bug 的形状**：目标仓库的 package.json 里常有一条链式的闸门命令：

```json
"test:coverage:agent-memory": "pnpm run :core && pnpm run :llm && pnpm run :access"
```

attest 用 `shlex.split` 把它拆成 argv，**不带 shell** 传给 subprocess：

```
['pnpm','run',':core','&&','pnpm','run',':llm','&&','pnpm','run',':access']
```

`pnpm` 把 `&&` 和后面的当成**自己的参数** ⇒ **只跑第一条**（实测：8 个闸
只跑到第 1 个，后面 7 个的覆盖率数据全丢）。

**后果**：依赖那些数据的判据误判成「没测到」。实测在 lumen 的
agent-memory 模块上：链式跑 8 个闸 ⇒ 覆盖率表里只有 21 个文件；
修好后是 32 个文件 ⇒ 「错误路径从未被测试触达」那条判据从
「49/60 个块拿不到数据（判不了）」变成「12/60 拿不到（真缺口），
另 5 个块确定从未被触达」—— 那 5 个是**真发现**，之前被这个 bug 掩盖了。

**修法**：命令里出现 shell 运算符（`&&` / `||` / `;` / `|`）⇒ 交给 shell
执行（`/bin/sh -c`），语义与人在终端里敲一样。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import readiness as R  # noqa: E402

FAILURES: list[str] = []


def expect(cond: bool, label: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        FAILURES.append(label)


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass

    print("needs_shell 认得出复合命令")
    expect(R.needs_shell("pnpm run a && pnpm run b"), "&&  ⇒ 需要 shell")
    expect(R.needs_shell("a | b"), "|  ⇒ 需要 shell")
    expect(R.needs_shell("a ; b"), ";  ⇒ 需要 shell")
    expect(R.needs_shell("a || b"), "||  ⇒ 需要 shell")
    expect(R.needs_shell("echo $(date)"), "命令替换 ⇒ 需要 shell")
    expect(not R.needs_shell("pnpm run test:unit"), "单条命令 ⇒ 不需要 shell")
    expect(not R.needs_shell("tsx --test src/a.test.ts"), "普通 argv ⇒ 不需要 shell")

    print("\nrun_gate 真的把每一段都跑了（造一条会写文件的链式命令）")
    tmp = Path(tempfile.mkdtemp())
    marker = tmp / "ran.txt"
    cmd = (f"printf 'first\\n' >> {marker} && "
           f"printf 'second\\n' >> {marker}")
    code, out, _ = R.run_gate(tmp, "chain", cmd, timeout=60)
    expect(code == 0, f"退出码 0（实际 {code}）")
    got = marker.read_text(encoding="utf-8").split() if marker.exists() else []
    expect(got == ["first", "second"],
           f"两段都跑了（实际 {got}）—— 这是修复前会失败的那条")

    print("\n单条命令仍然走 argv（不经过 shell）")
    marker2 = tmp / "one.txt"
    code, out, _ = R.run_gate(tmp, "one", f"printf 'only\\n' > {marker2}", timeout=60)
    expect(code == 0, f"退出码 0（实际 {code}）")
    expect(marker2.exists(), "单条命令跑成了")

    print("\n链式里某一段失败 ⇒ 整条失败（shell 的 && 语义）")
    marker3 = tmp / "chain2.txt"
    cmd = f"printf 'a\\n' >> {marker3} && false && printf 'b\\n' >> {marker3}"
    code, out, _ = R.run_gate(tmp, "chain-fail", cmd, timeout=60)
    expect(code != 0, f"退出码非 0（实际 {code}）")
    got3 = marker3.read_text(encoding="utf-8").split() if marker3.exists() else []
    expect(got3 == ["a"], f"失败后不继续（实际 {got3}）")

    print("\nshell 路径也要带上 extra 覆盖率参数")
    got = R._insert_coverage_flags_shell(
        "tsx --test src/a.test.ts && tsx --test src/b.test.ts",
        ["--experimental-test-coverage"])
    expect(got.count("--experimental-test-coverage") == 2,
           f"两段都插了覆盖率参数（实际 {got.count('--experimental-test-coverage')}）")
    expect("src/a.test.ts" in got and "src/b.test.ts" in got, "文件参数还在")
    # 参数必须在文件参数之前（node 的选项要求）
    for seg in got.split("&&"):
        if "src/" in seg:
            expect(seg.index("--experimental-test-coverage") < seg.index("src/"),
                   f"覆盖率参数在文件参数之前（{seg.strip()}）")

    print("\nargv 版的插入逻辑没被破坏")
    argv = R._insert_coverage_flags(["tsx", "--test", "src/a.test.ts"], ["--cov"])
    expect(argv == ["tsx", "--test", "--cov", "src/a.test.ts"], f"argv 版仍对（{argv}）")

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
