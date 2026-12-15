#!/usr/bin/env python3
"""**副本写入安全**的回归测试 —— 别改到用户仓库外的文件。

**为什么有这条**（2026-12-15 安全审查 P1-2）：

`mutation_check._copy_repo` 之前传了 `symlinks=True` ⇒ **软链原样**进了
临时副本；随后写回变异内容时 `target.write_text(...)` 会**顺着软链**写到
**软链指向的原始文件**。实测：副本里的软链 → 仓库外的 .ts 文件，
那文件的内容被改成了变异后的内容。

这直接违反 SKILL.md 与 commands.md 里声明的「它不改你的仓库」——
软链是那条承诺的绕过后门。

**这条要钉住三件事**：
1. 副本复制**解引用**软链（副本里是普通文件，不是软链）；
2. 副本里写文件**拒绝写软链**（`safe_write_text`）；
3. 端到端：跑完变异检查后，**仓库外的文件内容不变**。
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
import dep_links  # noqa: E402
import mutation_check  # noqa: E402
import selfcheck  # noqa: E402


def expect(cond: bool, label: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        FAILURES.append(label)


def mkdtemp() -> Path:
    p = Path(tempfile.mkdtemp())
    TMPDIRS.append(str(p))
    return p


def write(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def main() -> int:
    root = mkdtemp()
    repo = root / "repo"
    outside = root / "outside"

    write(outside / "important.ts", "ORIGINAL_SECRET_CONTENT\n")
    write(repo / "src" / "a.ts", "export const a = 1;\n")
    write(repo / "package.json",
          '{"name":"r","scripts":{"test":"node --test"}}\n')

    link = repo / "src" / "evil.ts"
    try:
        link.symlink_to(outside / "important.ts")
        has_link = True
    except OSError:
        has_link = False

    print("\n副本复制：软链被解引用（不是软链本身）")
    if has_link:
        dst = root / "copy"
        mutation_check._copy_repo(repo, dst)
        copied = dst / "src" / "evil.ts"
        expect(not copied.is_symlink(), "副本里不是软链")
        expect(copied.is_file(), "副本里是普通文件")
        expect(copied.read_text(encoding="utf-8") == "ORIGINAL_SECRET_CONTENT\n",
               "副本里是软链目标的**内容**")
    else:
        print("  skip  本机不支持软链")

    print("\nsafe_write_text：拒绝写软链")
    if has_link:
        expect(dep_links.safe_write_text(link, "MUTATED\n") is False,
               "软链 ⇒ 拒绝写（返回 False）")
        expect(link.read_text(encoding="utf-8") == "ORIGINAL_SECRET_CONTENT\n",
               "软链目标的内容没被动")
    else:
        print("  skip  本机不支持软链")
    plain = root / "plain.txt"
    write(plain, "x")
    expect(dep_links.safe_write_text(plain, "y") is True, "普通文件 ⇒ 写成功")
    expect(plain.read_text(encoding="utf-8") == "y", "普通文件的内容确实改了")

    print("\n端到端：跑完变异检查，仓库外的文件不变")
    if has_link:
        write(repo / "src" / "a.ts",
              "export const a = 1;\n"
              "export function compare(x: number, y: number) { return x > y; }\n")
        write(repo / "src" / "a.test.ts",
              'import { test } from "node:test";\n'
              'import assert from "node:assert";\n'
              'import { a, compare } from "./a.ts";\n'
              'test("x", () => { assert.equal(a, 1); assert.ok(compare(2, 1)); });\n')
        before = (outside / "important.ts").read_text(encoding="utf-8")
        res = mutation_check.run_mutation_check(
            repo, ".", ["src/a.ts"], ["src/a.test.ts"], ["node", "--test"],
            timeout=120)
        after = (outside / "important.ts").read_text(encoding="utf-8")
        expect(before == after,
               f"仓库外的文件内容没变（before={before!r} after={after!r}）")
        expect(res is not None, "变异检查跑完了")
    else:
        print("  skip  本机不支持软链")

    print("\nselfcheck 的副本同样解引用（它的 copytree 默认就是解引用）")
    if has_link:
        dst2 = root / "copy2"
        selfcheck._copy_subset(repo, dst2, "src")
        copied2 = dst2 / "src" / "evil.ts"
        expect(not copied2.is_symlink(), "selfcheck 副本里也不是软链")
    else:
        print("  skip  本机不支持软链")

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
