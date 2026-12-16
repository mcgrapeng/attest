#!/usr/bin/env python3
"""**与上次对比**的回归测试。

**为什么有这条**：判据是静态的，**趋势才是日常要的东西**。你每天真正问的
是「我这次改动，是让这个模块变好了还是变差了？」—— 一次运行的报告答不了
这个：它只说「现在怎么样」，不说「比上次」。

**要钉住四件事**：

1. **分类正确** —— 变好 / 变差 / 新暴露 / 信号丢了，各走各的分支。
2. **两种转移不能混**（这是最容易做错的地方）：
   · **有信号 → 无信号** = **变差**（信号丢了）。最要命的是
     `fail → untested`：上次明明报出阻塞项，这次报「未实测」—— 看着像
     进步了，实际是**你不再看它了**，问题还在只是看不见了。
   · **无信号 → 有信号（且是 warn/fail）** = **新暴露**，不是变差。
     上次没给 `--plan`，这次给了然后查出了问题 ⇒ 代码没变差，是**测量开始
     工作了**。把它算成「变差」会让人去改代码，而该做的是去修那个问题。
3. **判据集合变了也要说** —— 增删判据（版本变了）要单独报，不混进「变好/变差」。
4. **端到端** —— `--compare` 接到 `readiness.py` 的两个输出分支（文本与 JSON）。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
FAILURES: list[str] = []
TMPDIRS: list[Path] = []

sys.path.insert(0, str(HERE))
import compare  # noqa: E402


def expect(cond: bool, label: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        FAILURES.append(label)


def mkdtemp() -> Path:
    p = Path(tempfile.mkdtemp())
    TMPDIRS.append(p)
    return p


def snap(states: dict[str, tuple[str, str]], module: str = "src") -> compare.Snapshot:
    s = compare.Snapshot(module=module)
    for k, (st, ek) in states.items():
        s.states[k] = (st, ek)
        s.titles[k] = f"标题-{k}"
    return s


def main() -> int:
    print("\n分类：四种变化各走各的分支")
    before = snap({
        "same": ("pass", "executed"),     # 不变
        "better": ("warn", "static"),      # → 实测通过
        "lost": ("pass", "static"),        # → 未实测（信号丢了）
        "surfaced": ("untested", "untested"),  # → 阻塞（新暴露）
    })
    after = snap({
        "same": ("pass", "executed"),
        "better": ("pass", "executed"),
        "lost": ("untested", "untested"),
        "surfaced": ("fail", "static"),
    })
    c = compare.compare(before, after)
    expect([x.key for x in c.improved] == ["better"],
           f"变好的是 better（实际 {[x.key for x in c.improved]}）")
    expect([x.key for x in c.regressed] == ["lost"],
           f"变差的是 lost（实际 {[x.key for x in c.regressed]}）")
    expect([x.key for x in c.surfaced] == ["surfaced"],
           f"新暴露的是 surfaced（实际 {[x.key for x in c.surfaced]}）")
    expect(c.unchanged == 1, f"没变的 1 项（实际 {c.unchanged}）")

    print("\n最要命的一种：fail → untested 算「变差」，不是「进步」")
    b2 = snap({"x": ("fail", "static")})
    a2 = snap({"x": ("untested", "untested")})
    c2 = compare.compare(b2, a2)
    expect([x.key for x in c2.regressed] == ["x"],
           "阻塞 → 未实测 归到「变差」")
    expect(not c2.improved, "没有归到「变好」")
    expect("还在" in c2.regressed[0].reason
           and "被看见" in c2.regressed[0].reason,
           f"理由说清了「问题还在，只是不再被看见」（实际 {c2.regressed[0].reason!r}）")

    print("\n反过来：无信号 → 阻塞 是「新暴露」，不是「变差」")
    b3 = snap({"y": ("untested", "untested")})
    a3 = snap({"y": ("fail", "static")})
    c3 = compare.compare(b3, a3)
    expect([x.key for x in c3.surfaced] == ["y"], "归到「新暴露」")
    expect(not c3.regressed, "没有归到「变差」")
    expect("上次没测到" in c3.surfaced[0].reason,
           f"理由说清了「上次没测到」（实际 {c3.surfaced[0].reason!r}）")

    print("\n判据集合变了：增删单独报，不混进变好/变差")
    b4 = snap({"a": ("pass", "executed")})
    a4 = snap({"a": ("pass", "executed"), "new": ("fail", "static")})
    c4 = compare.compare(b4, a4)
    expect([x.key for x in c4.added] == ["new"], f"新增的是 new（实际 {[x.key for x in c4.added]}）")
    expect(not c4.regressed and not c4.improved, "新增没混进变好/变差")
    b5 = snap({"a": ("pass", "executed"), "gone": ("pass", "static")})
    a5 = snap({"a": ("pass", "executed")})
    c5 = compare.compare(b5, a5)
    expect([x.key for x in c5.removed] == ["gone"], f"少了的是 gone（实际 {[x.key for x in c5.removed]}）")

    print("\n模块不同 ⇒ 单独提示（别把两个模块的变化混成一次对比）")
    c6 = compare.compare(snap({"a": ("pass", "executed")}, module="src"),
                         snap({"a": ("pass", "executed")}, module="lib"))
    expect(c6.module_changed, "标出了模块不同")
    expect("lib" in compare.render(c6), "报告里点出了这次的模块")

    print("\n结果与证据分两维看（不是一维 rank）")
    # 「结果变坏」与「证据变弱」是两件事 —— 混成一维会报错：
    # `实测通过 → 阻塞` 里结果坏了，而证据可能反而变硬了（静态 → 实测）。
    c7 = compare.compare(snap({"x": ("pass", "executed")}),
                         snap({"x": ("fail", "static")}))
    expect([x.key for x in c7.regressed] == ["x"],
           "实测通过 → 阻塞 归到「变差」")
    expect("结果变差" in c7.regressed[0].reason,
           f"理由说的是「结果变差」而不是「证据变弱」（实际 {c7.regressed[0].reason!r}）")

    c8 = compare.compare(snap({"x": ("pass", "static")}),
                         snap({"x": ("pass", "executed")}))
    expect([x.key for x in c8.improved] == ["x"],
           "静态通过 → 实测通过 归到「变好」")
    expect("证据更硬" in c8.improved[0].reason,
           f"理由说的是「证据更硬」（实际 {c8.improved[0].reason!r}）")

    c9 = compare.compare(snap({"x": ("fail", "static")}),
                         snap({"x": ("warn", "static")}))
    expect([x.key for x in c9.improved] == ["x"],
           "阻塞 → 待人工确认 归到「变好」")
    expect("结果变好" in c9.improved[0].reason,
           f"理由说的是「结果变好」（实际 {c9.improved[0].reason!r}）")

    print("\n快照：读 JSON，读不了时给人话")
    tmp = mkdtemp()
    good = tmp / "snap.json"
    good.write_text(json.dumps({
        "module": "src",
        "checks": [{"key": "tests-green", "title": "测试全绿",
                     "status": "pass", "evidence_kind": "executed"}],
    }), encoding="utf-8")
    s = compare.load_snapshot(good)
    expect(s.module == "src", "读出模块名")
    expect(s.states.get("tests-green") == ("pass", "executed"),
           f"读出判据状态（实际 {s.states}）")
    expect(s.titles.get("tests-green") == "测试全绿", "读出判据名")

    bad = tmp / "bad.json"
    bad.write_text("not json", encoding="utf-8")
    try:
        compare.load_snapshot(bad)
        expect(False, "非 JSON 应当报错")
    except ValueError as e:
        expect("JSON" in str(e), f"错误信息说清了「不是合法 JSON」（实际 {e}）")
    try:
        compare.load_snapshot(tmp / "missing.json")
        expect(False, "文件不存在应当报错")
    except compare.SnapshotMissing as e:
        expect("不存在" in str(e), f"错误信息说清了「不存在」（实际 {e}）")
    wrong = tmp / "wrong.json"
    wrong.write_text(json.dumps({"foo": 1}), encoding="utf-8")
    try:
        compare.load_snapshot(wrong)
        expect(False, "不是 attest 的输出应当报错")
    except ValueError as e:
        expect("checks" in str(e), f"错误信息说清了「没有 checks」（实际 {e}）")

    print("\nJSON 形态：机器能自己读")
    d = c.to_dict()
    for k in ("regressed", "improved", "newly_surfaced", "added", "removed"):
        expect(k in d, f"有 {k} 键")
        expect(isinstance(d[k], list), f"{k} 是列表")
    expect("unchanged" in d, "有 unchanged")
    expect(json.loads(json.dumps(d, ensure_ascii=False)) == d,
           "能原样 JSON 序列化")

    print("\n快照自动化的路径解析")
    # 默认位置**按模块分开** —— 同一仓库里 src/auth 与 src/orders 的判据状态
    # 完全不同，共用一个文件会互相覆盖（你在 orders 跑一次就把 auth 的冲了）。
    expect(compare.snapshot_relpath("src/auth") == Path(".attest/src/auth.json"),
           f"src/auth ⇒ .attest/src/auth.json（实际 {compare.snapshot_relpath('src/auth')}）")
    expect(compare.snapshot_relpath("src/orders") == Path(".attest/src/orders.json"),
           f"src/orders ⇒ .attest/src/orders.json（实际 {compare.snapshot_relpath('src/orders')}）")
    expect(compare.snapshot_relpath("src/auth") != compare.snapshot_relpath("src/orders"),
           "两个模块的快照路径不同")
    expect(compare.snapshot_relpath(".") == Path(".attest/root.json"),
           f"仓库根 ⇒ .attest/root.json（实际 {compare.snapshot_relpath('.')}）")

    # resolve：None ⇒ 不用这个开关（不改仓库）；占位值 ⇒ 默认位置；其它 ⇒ 当路径
    expect(compare.resolve_snapshot_path(None, Path("/repo"), "src") is None,
           "没给开关 ⇒ None（不改仓库）")
    expect(compare.resolve_snapshot_path(compare.DEFAULT_SNAPSHOT_MARK,
                                         Path("/repo"), "src/auth")
           == Path("/repo/.attest/src/auth.json"),
           "占位值 ⇒ 默认位置（按模块分）")
    expect(compare.resolve_snapshot_path("my.json", Path("/repo"), "src")
           == Path("my.json"),
           "显式路径 ⇒ 当作路径")

    print("\n快照文件不存在：与「内容不对」分开")
    missing = tmp / "missing.json"
    try:
        compare.load_snapshot(missing)
        expect(False, "文件不存在应当报错")
    except compare.SnapshotMissing as e:
        expect("不存在" in str(e), f"说的是「不存在」（实际 {e}）")
    expect(compare.load_snapshot(missing, missing_ok=True) is None,
           "missing_ok=True ⇒ 返回 None（首次使用不算错）")

    print("\n端到端：readiness.py --compare")
    repo = mkdtemp() / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "package.json").write_text(
        '{"name":"r","scripts":{"test":"node --test"}}\n', encoding="utf-8")
    (repo / "src" / "a.ts").write_text("export const a = 1;\n", encoding="utf-8")
    (repo / "src" / "a.test.ts").write_text(
        'import { test } from "node:test";\n'
        'import assert from "node:assert";\n'
        'import { a } from "./a.ts";\n'
        'test("x", () => { assert.equal(a, 1); });\n', encoding="utf-8")

    def run(*extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(HERE / "readiness.py"), "src",
             "--repo", str(repo), *extra],
            capture_output=True, text=True, encoding="utf-8", timeout=300)

    r1 = run("--json")
    expect(r1.returncode == 0, f"第一次跑成功（退出码 {r1.returncode}）")
    snap1 = tmp / "s1.json"
    snap1.write_text(r1.stdout, encoding="utf-8")
    expect(json.loads(r1.stdout).get("checks"), "第一次跑产出了判据")

    # 同一状态再跑一次 ⇒ 没有变化
    r2 = run("--compare", str(snap1))
    expect(r2.returncode == 0, f"带 --compare 跑成功（退出码 {r2.returncode}）")
    expect("与上次对比" in r2.stdout, "文本输出里有对比这一节")
    expect("没有任何判据的状态变了" in r2.stdout,
           "同一状态 ⇒ 报告「没有任何判据的状态变了」")
    expect("没变的 25 项" in r2.stdout, "报告了没变的条数")

    # JSON 输出里也有 comparison
    r3 = run("--compare", str(snap1), "--json")
    expect(r3.returncode == 0, "带 --compare 的 JSON 跑成功")
    data = json.loads(r3.stdout)
    expect("comparison" in data, "JSON 顶层有 comparison")
    expect(data["comparison"]["unchanged"] == 25,
           f"JSON 里 unchanged 是 25（实际 {data['comparison']['unchanged']}）")

    # 快照文件不对 ⇒ 退出码 2 并说清为什么
    r4 = run("--compare", str(tmp / "nope.json"))
    expect(r4.returncode == 2, f"快照读不了 ⇒ 退出码 2（实际 {r4.returncode}）")
    # 显式指定的路径不存在 ⇒ 文案说「不存在」（与「内容不对」分开）
    expect("不存在" in (r4.stdout + r4.stderr),
           "错误信息说清了「快照文件不存在」")

    print("\n端到端：--snapshot 自动存快照（默认位置，按模块分）")
    repo2 = mkdtemp() / "repo2"
    (repo2 / "src" / "auth").mkdir(parents=True)
    (repo2 / "src" / "orders").mkdir(parents=True)
    (repo2 / "package.json").write_text(
        '{"name":"r","scripts":{"test":"node --test"}}\n', encoding="utf-8")
    for mod in ("auth", "orders"):
        (repo2 / "src" / mod / "a.ts").write_text(
            "export const a = 1;\n", encoding="utf-8")
        (repo2 / "src" / mod / "a.test.ts").write_text(
            'import { test } from "node:test";\n'
            'import assert from "node:assert";\n'
            'import { a } from "./a.ts";\n'
            'test("x", () => { assert.equal(a, 1); });\n', encoding="utf-8")

    def run2(module: str, *extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(HERE / "readiness.py"), module,
             "--repo", str(repo2), *extra],
            capture_output=True, text=True, encoding="utf-8", timeout=300)

    # 不带 --snapshot ⇒ 不写盘（「不改你的仓库」这条承诺）
    before_tree = {str(p) for p in repo2.rglob("*")}
    run2("src/auth")
    after_tree = {str(p) for p in repo2.rglob("*")}
    expect(before_tree == after_tree,
           f"不带 --snapshot 跑完，仓库里没多出文件（多出来的："
           f"{sorted(after_tree - before_tree)}）")

    # 带 --snapshot ⇒ 写到默认位置
    r5 = run2("src/auth", "--snapshot")
    expect(r5.returncode == 0, f"带 --snapshot 跑成功（退出码 {r5.returncode}）")
    expect((repo2 / ".attest" / "src" / "auth.json").is_file(),
           "快照写到了默认位置 .attest/src/auth.json")

    # 两个模块各存各的
    run2("src/orders", "--snapshot")
    expect((repo2 / ".attest" / "src" / "orders.json").is_file(),
           "另一个模块的快照在 .attest/src/orders.json")

    print("\n端到端：首次 --snapshot --compare 不报错（自动化不能被第一次跑打断）")
    repo3 = mkdtemp() / "repo3"
    (repo3 / "src").mkdir(parents=True)
    (repo3 / "package.json").write_text(
        '{"name":"r","scripts":{"test":"node --test"}}\n', encoding="utf-8")
    (repo3 / "src" / "a.ts").write_text("export const a = 1;\n", encoding="utf-8")
    (repo3 / "src" / "a.test.ts").write_text(
        'import { test } from "node:test";\n'
        'import assert from "node:assert";\n'
        'import { a } from "./a.ts";\n'
        'test("x", () => { assert.equal(a, 1); });\n', encoding="utf-8")

    def run3(*extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(HERE / "readiness.py"), "src",
             "--repo", str(repo3), *extra],
            capture_output=True, text=True, encoding="utf-8", timeout=300)

    r6 = run3("--snapshot", "--compare")
    expect(r6.returncode == 0,
           f"第一次跑 --snapshot --compare 不报错（退出码 {r6.returncode}）")
    expect("第一次" in r6.stdout,
           f"明说了「这是第一次」（输出尾部：{r6.stdout[-200:]!r}）")
    expect((repo3 / ".attest" / "src.json").is_file(),
           "第一次跑的快照也存下来了")

    # 第二次 ⇒ 有对比了
    r7 = run3("--snapshot", "--compare")
    expect(r7.returncode == 0, f"第二次跑成功（退出码 {r7.returncode}）")
    expect("与上次对比" in r7.stdout, "第二次跑有对比这一节")
    expect("没有任何判据的状态变了" in r7.stdout,
           "同一状态 ⇒ 报告「没有任何判据的状态变了」")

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
