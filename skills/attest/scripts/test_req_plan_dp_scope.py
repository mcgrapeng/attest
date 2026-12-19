#!/usr/bin/env python3
"""判定点强制范围的回归测试（2026-12-20 收窄）。

**背景**：一条模块的机器推导判定点常有上千条（实测：某个真实模块 1,869 条，
缺口 264 条）。逐条认领既慢又永远填不完 ⇒ 计划永远红灯 ⇒ 那条红就没有信息量
了。而 `readiness.py` 的「应有判定点覆盖到位」判据本来就只对**高危四类**
（error-path / resource / drop / state）报红。

**收窄后的口径**（`req_plan.py check` 与 `readiness.py` 对齐）：

| 判定点类型 | 缺口（没归属也没豁免） | 落点写了但对不上 |
|---|---|---|
| 高危四类 | **报红** | **报红** |
| 常规（分支/边界/并发） | 只计数（提醒） | **报红** |

「落点写了但对不上」两种类型都报红 —— 那是**写错了**，不是**没填**。

这份测试把三件事钉住：
1. 常规判定点的缺口**不报红**（只进计数提醒）；
2. 高危判定点的缺口**仍然报红**；
3. 落点写了但用例名不存在，**两种类型都报红**（收窄不能放过真错）。
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
from req_plan import check_plan, parse_plan  # noqa: E402

FAILURES: list[str] = []
TMPDIRS: list[Path] = []


def expect(cond: bool, label: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        FAILURES.append(label)


def mkdtemp() -> Path:
    p = Path(tempfile.mkdtemp())
    TMPDIRS.append(p)
    return p


def write(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


class FakeRepo:
    """`check_plan` 只用到 root（钉的路径存在性判定）。"""

    def __init__(self, root: Path):
        self.root = root
        self.packages = []
        self.scripts = {}


def v2_plan(root: Path, rows: list[tuple[str, str, str, str, str]]) -> Path:
    """一张判定点粒度的「核心逻辑细节」表。

    每行五元组：DP ID / 判定点 / 归属的不变式 / 落点 / 豁免理由。
    """
    body = "\n".join(
        f"| 边界 | {dp} | {desc} | {inv} | {pin} | {waiver} |"
        for dp, desc, inv, pin, waiver in rows
    )
    return write(root / "p.md", f"""# 测试计划

## 不变式清单

| # | 不变式 | 钉在哪 |
| --- | --- | --- |
| I1 | 某条性质 | src/pool.test.ts::maps a named pool to that pool only |

## 覆盖矩阵

| 流程 | 测试落点 | 车道 |
| --- | --- | --- |
| 关键流程 | src/pool.test.ts::maps a named pool to that pool only | test |

## 核心逻辑细节

| 维度 | DP ID | 判定点 | 归属的不变式 | 落点（文件::用例名） | 豁免理由 |
| --- | --- | --- | --- | --- | --- |
{body}
""")


def errors(fs, needle: str) -> list:
    """严重级别是 error 且 detail 含 needle 的 finding。"""
    return [f for f in fs if f.level == "error" and needle in f.detail]


def warnings(fs, needle: str) -> list:
    return [f for f in fs if f.level == "warn" and needle in f.detail]


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass

    tmp = mkdtemp()
    write(tmp / "src" / "pool.test.ts",
          "import { describe, it } from 'node:test';\n"
          "describe('pool', () => {\n"
          "  it('maps a named pool to that pool only', () => {});\n"
          "});\n")

    print("常规判定点（branch/boundary/concurrency）的缺口不报红")
    plan = v2_plan(tmp, [
        ("src/a.ts#f#branch#1", "if (x) {", "", "", ""),
        ("src/a.ts#f#boundary#1", "if (n > 10) {", "", "", ""),
        ("src/a.ts#f#concurrency#1", "await p;", "", "", ""),
    ])
    fs = check_plan(parse_plan(plan), FakeRepo(tmp))
    expect(not errors(fs, "没有测试落点"),
           "常规判定点没有落点 ⇒ 不报红")
    expect(not errors(fs, "既没归属不变式"),
           "常规判定点没归属也没豁免 ⇒ 不报红")
    expect(warnings(fs, "常规判定点"),
           "常规判定点的缺口进了计数提醒")

    print("\n高危判定点（error-path/resource/drop/state）的缺口仍然报红")
    for kind in ("error-path", "resource", "drop", "state"):
        plan = v2_plan(tmp, [
            (f"src/a.ts#f#{kind}#1", "throw new Error('x');", "", "", ""),
        ])
        fs = check_plan(parse_plan(plan), FakeRepo(tmp))
        expect(bool(errors(fs, "高危判定点")) or bool(errors(fs, "没有测试落点")),
               f"{kind} 判定点没归属也没豁免 ⇒ 报红")

    print("\n落点写了但用例名不存在 ⇒ 两种类型都报红（收窄不能放过真错）")
    for kind in ("branch", "error-path"):
        plan = v2_plan(tmp, [
            (f"src/a.ts#f#{kind}#1", "if (x) {", "I1",
             "src/pool.test.ts::这个用例根本不存在", ""),
        ])
        fs = check_plan(parse_plan(plan), FakeRepo(tmp))
        expect(bool(errors(fs, "落点用例")),
               f"{kind} 判定点的落点用例不存在 ⇒ 报红")

    print("\n落点文件不存在 ⇒ 两种类型都报红")
    for kind in ("branch", "error-path"):
        plan = v2_plan(tmp, [
            (f"src/a.ts#f#{kind}#1", "if (x) {", "I1",
             "src/nonexistent.test.ts::某用例", ""),
        ])
        fs = check_plan(parse_plan(plan), FakeRepo(tmp))
        expect(bool(errors(fs, "落点不存在")),
               f"{kind} 判定点的落点文件不存在 ⇒ 报红")

    print("\n归属的不变式不在清单里 ⇒ 报红（与类型无关）")
    for kind in ("branch", "error-path"):
        plan = v2_plan(tmp, [
            (f"src/a.ts#f#{kind}#1", "if (x) {", "I999", "", ""),
        ])
        fs = check_plan(parse_plan(plan), FakeRepo(tmp))
        expect(bool(errors(fs, "不在不变式清单里")),
               f"{kind} 判定点归属了不存在的不变式 ⇒ 报红")

    print("\n豁免了就都不报红（常规与高危都一样）")
    plan = v2_plan(tmp, [
        ("src/a.ts#f#branch#1", "if (x) {", "", "", "纯计算分支，无外部输入"),
        ("src/a.ts#f#error-path#1", "throw new Error('x');", "", "",
         "上游已挡住这条错误路径"),
    ])
    fs = check_plan(parse_plan(plan), FakeRepo(tmp))
    expect(not errors(fs, "没有测试落点"),
           "有豁免理由 ⇒ 不报「没有测试落点」")
    expect(not errors(fs, "高危判定点"),
           "高危判定点有豁免理由 ⇒ 不报红")

    print("\n计数提醒不重复数同一个缺口（没归属又没落点只算一次）")
    plan = v2_plan(tmp, [
        ("src/a.ts#f#branch#1", "if (x) {", "", "", ""),
    ])
    fs = check_plan(parse_plan(plan), FakeRepo(tmp))
    cnt = warnings(fs, "常规判定点")
    expect(len(cnt) == 1, f"只有一条计数提醒（实际 {len(cnt)}）")
    if cnt:
        expect("1 个常规判定点" in cnt[0].detail,
               f"计数是 1 不是 2（实际：{cnt[0].detail}）")

    print()
    for d in TMPDIRS:
        shutil.rmtree(d, ignore_errors=True)
    if FAILURES:
        print(f"{len(FAILURES)} 项失败:")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
