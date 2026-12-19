#!/usr/bin/env python3
"""「错误转手」不该判成「缺可观测性」的回归测试（2026-12-20）。

**误报**：`catch (e) { ... throw e; }` —— 错误原样往上抛 ⇒ 上游接住它并记日志。
把它判成「缺可观测性」是**误报**：日志该记在**接住它的地方**，不是转手的地方。

实测踩到（lumen 的 agent-memory）：

```ts
// service.ts:1456
} catch (err) {
  if (isUniqueViolation(err)) { return { ... }; }
  throw err;                    // ← 原样抛，上游记日志
}
```

```ts
// access-service.ts:164-168
try {
  state = await awaitSpaceCollectionState(client, collection, { requireExists: true });
} catch {
  throw error;                  // ← 注释明说「真因不能被『未就绪』盖掉」
}
```

**真正该报的**是**静默吞掉**错误的那些：

```ts
catch { /* 关的是已淘汰的连接，失败不值得中断主路径 */ }   // 吞掉
listMemories({...}).catch(() => null)                       // 静默回落
```

⇒ 判据：**块里有 `throw <标识符>` ⇒ 错误逃逸出去 ⇒ 不算缺可观测性**。
`throw new Error(...)` 不算（那是新造一个错误，不是转手）。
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


def blocks_of(tmp: Path, code: str) -> list:
    root = tmp
    src = root / "s.ts"
    src.write_text(code, encoding="utf-8")
    an = R.extract_error_blocks(root, ["s.ts"])
    return an.blocks


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass

    tmp = Path(tempfile.mkdtemp())

    print("错误转手（throw err）⇒ 不算缺可观测性")
    bs = blocks_of(tmp, """
export function f() {
  try { risky(); } catch (err) { throw err; }
}
""")
    expect(len(bs) == 1, f"识别出 1 个块（实际 {len(bs)}）")
    if bs:
        expect(bs[0].observable, "catch 里 throw err ⇒ 判为可观测")

    bs = blocks_of(tmp, """
export function g() {
  try { risky(); } catch (error) {
    cleanup();
    throw error;
  }
}
""")
    expect(len(bs) == 1 and bs[0].observable,
           "catch 里先清理再 throw ⇒ 判为可观测")

    print("\n静默吞掉 ⇒ 仍然报「缺可观测性」")
    bs = blocks_of(tmp, """
export function h() {
  try { risky(); } catch {
    // 失败不值得中断主路径
  }
}
""")
    expect(len(bs) == 1 and not bs[0].observable,
           "空 catch ⇒ 不可观测（要报）")

    bs = blocks_of(tmp, """
export function i() {
  return listMemories({}).catch(() => null);
}
""")
    expect(len(bs) == 1 and not bs[0].observable,
           ".catch(() => null) ⇒ 不可观测（要报）")

    print("\n自己造错误（throw new Error）⇒ 不是转手，仍然报")
    bs = blocks_of(tmp, """
export function j() {
  try { risky(); } catch (err) {
    throw new Error('wrapped: ' + err.message);
  }
}
""")
    expect(len(bs) == 1 and not bs[0].observable,
           "throw new Error ⇒ 不可观测（要报）")

    print("\n块里自己记了日志 ⇒ 可观测（原来就对，别改坏）")
    bs = blocks_of(tmp, """
export function k() {
  try { risky(); } catch (err) {
    logger.warn('failed', { err });
    return null;
  }
}
""")
    expect(len(bs) == 1 and bs[0].observable,
           "catch 里 logger.warn ⇒ 可观测")

    print("\n嵌套函数里的 throw 不算这个块的逃逸")
    bs = blocks_of(tmp, """
export function l() {
  try { risky(); } catch (err) {
    const helper = () => { throw err; };
    helper();
  }
}
""")
    expect(len(bs) == 1 and not bs[0].observable,
           "嵌套箭头函数里的 throw ⇒ 不可观测")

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
