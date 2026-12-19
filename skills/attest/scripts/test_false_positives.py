#!/usr/bin/env python3
"""两个误报的回归测试（2026-12-20）。

**误报 1：TS 里的轮询等待被当成固定等待。**

真实案例（lumen 的 agent-memory 模块）：

```ts
const deadline = Date.now() + 5000;
while (!events.some((e) => e.startsWith('upsert:'))) {
  if (Date.now() > deadline) throw new Error('等不到 upsert 事件');
  await sleep(5);          // ← 这是**退避间隔**，不是固定等待
}
```

轮询循环里的 `sleep(5)` **不引入时间依赖** —— 它是"等一下再看条件"。
Python 侧一直有这个豁免（`_loop_body_calls`），TS 侧原来只有一条正则
⇒ 标准轮询写法全被报成固定等待。**误报比漏报更伤**：它让人不再相信
整份报告。

**误报 2：导出「在测试里零引用」不区分「没人用」与「被用但没测」。**

`resolvePromptMemoryValues` 在 `chat/prompt-options.ts`、`chat/service.ts`
里被调用，但测试里没引用 ⇒ 原来报"零引用"，读者会以为它没人用。
两种情况的处置完全不同（补测试 vs 删掉），必须分开报。
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import readiness as mod  # noqa: E402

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

    print("误报 1：TS 里的轮询等待不算固定等待")
    # 真实案例的形状
    poll = """
const deadline = Date.now() + 5000;
while (!events.some((event) => event.startsWith('upsert:'))) {
  if (Date.now() > deadline) throw new Error('等不到 upsert 事件');
  await sleep(5);
}
"""
    expect(mod.fixed_waits_in_ts(poll) == [],
           "while 轮询体里的 sleep(5) ⇒ 不报")

    # waitUntil 辅助函数（真实案例里的形状）
    wait_until = """
async function waitUntil(predicate: () => boolean, timeoutMs = 5000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (!predicate()) {
    if (Date.now() > deadline) throw new Error('waitUntil timed out');
    await sleep(5);
  }
}
"""
    expect(mod.fixed_waits_in_ts(wait_until) == [],
           "waitUntil 里的轮询 sleep(5) ⇒ 不报")

    # for 循环体里的等待也是退避间隔
    for_loop = """
for (let i = 0; i < 10; i++) {
  await sleep(5);
}
"""
    expect(mod.fixed_waits_in_ts(for_loop) == [],
           "for 循环体里的 sleep(5) ⇒ 不报")

    print("\n真问题仍然报出来")
    # 循环外的等待 = 真的固定等待
    outside = """
beforeEach(async () => {
  await sleep(500);
});
"""
    got = mod.fixed_waits_in_ts(outside)
    expect(len(got) == 1, f"循环外的 sleep(500) ⇒ 报（实际 {len(got)}）")
    if got:
        expect(got[0][0] == 3, f"行号对（实际 {got[0][0]}）")

    # 循环之前的等待（循环在后面）也要报
    before_loop = """
await sleep(300);
while (x) {
  await sleep(5);
}
"""
    expect(len(mod.fixed_waits_in_ts(before_loop)) == 1,
           "循环前的 sleep(300) ⇒ 报；循环内的 ⇒ 不报")

    # sleep(0) 不算（让出一次事件循环）
    expect(mod.fixed_waits_in_ts("await sleep(0);\n") == [],
           "sleep(0) ⇒ 不报")

    # 字符串与注释里的不算
    expect(mod.fixed_waits_in_ts('const s = "await sleep(500)";\n') == [],
           "字符串里的 sleep(500) ⇒ 不报")
    expect(mod.fixed_waits_in_ts("// await sleep(500)\n") == [],
           "注释里的 sleep(500) ⇒ 不报")

    # 嵌套：循环里套循环，内层也在循环体里 ⇒ 放行
    nested = """
while (a) {
  while (b) {
    await sleep(5);
  }
}
"""
    expect(mod.fixed_waits_in_ts(nested) == [],
           "嵌套循环里的 sleep(5) ⇒ 不报")

    print("\n误报 2：导出「没人用」与「被用但没测」分开报")
    ts = """
export function usedElsewhere(): string { return 'x'; }
export function nobodyCalls(): string { return 'y'; }
"""
    got = mod.fixed_waits_in_ts(ts)
    expect(got == [], "这段源码里没有固定等待")

    # 直接测分类逻辑：构造 Module + RepoIndex
    import tempfile
    from pathlib import Path as P
    tmp = P(tempfile.mkdtemp())
    src = tmp / "src"
    src.mkdir()
    (src / "mod.ts").write_text(ts, encoding="utf-8")
    (src / "caller.ts").write_text(
        "import { usedElsewhere } from './mod.ts';\n"
        "export const x = usedElsewhere();\n", encoding="utf-8")
    (src / "mod.test.ts").write_text(
        "import { test } from 'node:test';\ntest('t', () => {});\n",
        encoding="utf-8")

    m = mod.Module(root=tmp, path="src", base=src, lang="ts",
                   sources=[src / "mod.ts"], tests=[src / "mod.test.ts"],
                   itests=[], support=[])
    idx = mod.index_repo(tmp)
    chk = mod.check_uncovered_exports(m, idx)
    ev = "\n".join(chk.evidence)
    expect("usedElsewhere" in ev and "被别处调用" in ev,
           "usedElsewhere（被 caller.ts 调用）⇒ 归到「被用但没测」")
    expect("nobodyCalls" in ev and "全仓都没有调用点" in ev,
           "nobodyCalls（没人调用）⇒ 归到「没人用」")
    expect(chk.status == "fail", "仍然报红（这两类都要处理）")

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
