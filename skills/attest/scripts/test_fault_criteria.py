#!/usr/bin/env python3
"""回归测试：五条健壮性判据（规格 §5）+ 报告子块 + 结论行计数 + 退出码语义。

盯十一件事：

1. 五条判据都在，名字逐字对，前两条 `static`、后三条 `executed`。
2. 两条静态判据**永不 fail** —— 有缺口时是 `warn`，缺数据/缺能力时是 `untested`。
3. **R12**：没有 `uncovered` 键的覆盖率记录必须判 `untested`，不得当成「都触达了」；
   pytest-cov 车道（行为级：造一份假 cov.json 走真实解析路径）与 itest 合并两处都要
   给出这个键。
4. **R29**：读 `FaultLaneResult` 先看 `setup_error` —— 有报红的计划不跑基线，
   `baseline_green` 恒为 False，不能误读成「基线红」。
5. 5.3 归因严格按「基线绿 + 注入后红」判，不看失败文本。
6. 提供了规格却一个故障都没注入成功（既无 injected 也无 unsupported 也无 error）
   是**阻塞项**，不是未实测。
7. `unsupported` 是未实测（工具能力边界），不是阻塞；**部分** unsupported 时整条
   5.3 降为 `warn`（R33）—— 部分没测到不能报 `pass`。
8. 5.5 读 `rows_before` / `rows_after` 的**（表, 判定）复合键 dict**（R27），
   `detail` 写明查哪个库；`count` 与 `column:` 两种残留判定**同口径**（注入后不得
   超过注入前，R32）。
9. **同一张表被两个故障点用不同判定声明时各自测一次** —— 按表名做键会让后一行把
   前一行挤掉，5.5 随后拿同一个数描述两条声明（假通过或凭空阻塞）。
10. 覆盖率键在两个源文件之间有歧义（`src/a/app.py` 与 `lib/app.py` 共用 `app.py`）
    时判不了，不拿错文件的未覆盖行去判。
11. 判据表 25 条，中英名与代码打印的逐字一致；两条静态判据的证据不截断。

    python3 skills/attest/scripts/test_fault_criteria.py
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
SKILL_DIR = ROOT / "skills" / "attest"
sys.path.insert(0, str(HERE))

import readiness as R  # noqa: E402
from fault_inject import FaultSpec  # noqa: E402
from req_plan import parse_fault_rows, parse_plan  # noqa: E402

FAILURES: list[str] = []
TMPDIRS: list[Path] = []

#: 一份带三种错误处理块的 Python 源码：
#: `except TimeoutError`（无日志、无覆盖、行 7-9）、`except ValueError`（有日志）、
#: `raise`（行 12）。行号是下面 `uncovered` 的依据。
SRC = """\
import logging


def charge(amount):
    try:
        return _gateway(amount)
    except TimeoutError:
        _rollback(amount)
        return 0
    except ValueError as e:
        logging.error(e)
        raise
"""

PLAN = """\
# 测试计划：fx

## 故障策略

| 故障点 id | 注入方式 | target | 期望行为 | 需要断言 | 检查状态表 | 残留判定 |
| --- | --- | --- | --- | --- | --- | --- |
| F1 | http timeout | 127.0.0.1 | 降级为默认额度，不向上抛错 | 是 | refresh_token | count |
| F2 | http timeout | billing.internal | 降级为默认额度，不向上抛错 | 否 |  |  |
"""

PLAN_NO_SECTION = """\
# 测试计划：fx

## 不变式

| 编号 | 描述 | 钉 |
| --- | --- | --- |
| I1 | 额度不为负 | src/app.py |
"""

#: 容错的 Node 用例：上游挂住时吞掉错误 ⇒ 基线绿、注入后仍绿（被容忍）。
NODE_TEST = """\
const { test } = require('node:test');
const assert = require('node:assert');
const http = require('node:http');

test('tolerates a hung upstream', async () => {
  const server = http.createServer((req, res) => { res.writeHead(200); res.end('ok'); });
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  const port = server.address().port;
  try {
    const res = await fetch(`http://127.0.0.1:${port}/`, { signal: AbortSignal.timeout(500) });
    assert.strictEqual(res.status, 200);
  } catch (e) {
    assert.ok(e, '降级：上游挂住时吞掉错误');
  } finally {
    server.close();
  }
});
"""


def expect(cond: bool, label: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        FAILURES.append(label)


def mkdtemp(prefix: str = "attest-fault-criteria-") -> Path:
    p = Path(tempfile.mkdtemp(prefix=prefix))
    TMPDIRS.append(p)
    return p


def py_repo(src: str = SRC) -> Path:
    root = mkdtemp()
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text(src, encoding="utf-8")
    return root


def cov_record(uncovered: set[int] | None) -> dict:
    rec = {"line": 50.0, "branch": 50.0, "func": 50.0, "_uncovered": set()}
    if uncovered is not None:
        rec["uncovered"] = set(uncovered)
    return rec


def plan_of(text: str) -> object:
    p = mkdtemp("attest-fault-plan-") / "plan.md"
    p.write_text(text, encoding="utf-8")
    return parse_plan(p)


def run_of(fid: str = "F1", *, injected: bool = True, green: bool = True,
           asserted: bool = True, unsupported: str = "", error: str = "",
           detail: str = "注入生效（http timeout → 127.0.0.1）；故障下测试仍绿",
           rows_before: dict | None = None,
           rows_after: dict | None = None) -> R.FaultRun:
    return R.FaultRun(fault_id=fid, injected=injected, green=green,
                      asserted=asserted, unsupported_reason=unsupported,
                      error_message=error, detail=detail,
                      rows_before=rows_before, rows_after=rows_after)


def lane_of(*runs: R.FaultRun, baseline_green: bool = True,
            baseline_detail: str = "基线（无注入）：`node --test` 退出码 0",
            setup_error: str = "",
            baseline_delta: dict | None = None,
            baseline_timeout: bool = False) -> R.FaultLaneResult:
    return R.FaultLaneResult(baseline_green=baseline_green,
                             baseline_detail=baseline_detail,
                             runs=list(runs), setup_error=setup_error,
                             baseline_delta=baseline_delta,
                             baseline_timeout=baseline_timeout)


# ---------------------------------------------------------------- 1 名字与证据类别


def test_five_criteria_names_and_kinds() -> None:
    print("\n#1 五条判据都在；前两条 static + warn，后三条 executed")
    root = py_repo()
    m = R.discover_module(root, "src")
    c1, c2 = R.check_error_blocks(m, root, {"app.py": cov_record({7, 8, 9})})
    plan = plan_of(PLAN)
    rows = parse_fault_rows(plan)
    lane = lane_of(
        run_of("F1", asserted=True,
               rows_before={"refresh_token|count": 3},
               rows_after={"refresh_token|count": 3}),
        run_of("F2", asserted=False),
        baseline_delta={"refresh_token|count": 0})
    c3 = R.check_fault_tolerated(lane, section=True)
    c4 = R.check_fault_asserted(lane, rows, section=True)
    c5 = R.check_no_half_state(lane, rows, section=True)
    checks = [c1, c2, c3, c4, c5]
    expect([c.key for c in checks] == ["error_paths_unexercised",
                                       "error_handling_unobservable",
                                       "fault_tolerated", "fault_asserted",
                                       "no_half_state"],
           f"五条判据的 key 依次对（实际 {[c.key for c in checks]}）")
    expect([c.title for c in checks] == ["错误路径从未被测试触达",
                                         "错误处理缺可观测性",
                                         "依赖故障可容忍",
                                         "故障行为有断言",
                                         "故障后无半成品状态"],
           f"五条判据的中文名逐字对（实际 {[c.title for c in checks]}）")
    expect([c.evidence_kind for c in checks[:2]] == ["static", "static"],
           "前两条是静态信号（static）")
    expect([c.evidence_kind for c in checks[2:]] == ["executed"] * 3,
           f"后三条是实测（executed），实际 {[c.evidence_kind for c in checks[2:]]}")
    expect([c.status for c in checks[:2]] == ["warn", "warn"],
           f"前两条有缺口时是 warn、不是 fail（实际 {[c.status for c in checks[:2]]}）")
    expect("1/3" in c1.detail and "7-9" in " ".join(c1.evidence),
           f"5.1 点名了未触达的块（detail：{c1.detail[:70]}）")
    expect("其中 1 个涉及写入/状态变更/鉴权" in c1.detail,
           f"5.1 把高危块（_rollback）单独计数（detail：{c1.detail[:90]}）")
    expect("1 个从未被测试触达" in c2.detail,
           f"5.2 把「无观测且未触达」单独计数（detail：{c2.detail[:80]}）")
    expect(c3.status == "pass" and c4.status == "pass" and c5.status == "pass",
           f"三条实测判据都通过（实际 {c3.status}/{c4.status}/{c5.status}）")
    expect("DATABASE_URL" in c5.detail,
           f"5.5 的 detail 写明查的是哪个库（detail：{c5.detail[:70]}）")


# ---------------------------------------------------------------- 2 静态判据的未实测


def test_static_criteria_untested_without_coverage() -> None:
    print("\n#2 拿不到行级未覆盖数据 ⇒ 5.1 判未实测（缺键 ≠ 没有未覆盖行）")
    root = py_repo()
    m = R.discover_module(root, "src")
    c1, _ = R.check_error_blocks(m, root, {})
    expect(c1.status == "untested",
           f"没有覆盖率数据时 5.1 是 untested（实际 {c1.status}）")
    expect(c1.evidence_kind == "untested",
           "判不了时证据类别是 untested（不占静态信号的名额）")
    c1b, _ = R.check_error_blocks(m, root, {"app.py": cov_record(None)})
    expect(c1b.status == "untested",
           f"记录里没有 `uncovered` 键时 5.1 是 untested（实际 {c1b.status}）")
    expect("不得当成" in c1b.detail,
           f"detail 说清了为什么不能当成「都触达了」（{c1b.detail[:60]}）")
    c1c, c2c = R.check_error_blocks(m, root, {"app.py": cov_record(set())})
    expect(c1c.status == "warn" and c2c.status == "warn",
           "全都触达时两条也只到 warn（静态信号永不单独支撑「通过」）")
    expect(c1c.evidence_kind == "static" and c2c.evidence_kind == "static",
           "判得了的时候证据类别是 static")


def test_coverage_producers_carry_uncovered() -> None:
    print("\n#3 R12：每条覆盖率生产者都要给 `uncovered`")
    # R12(1)：**行为级**，不是源码字符串匹配 —— 造一份假的 cov.json，走一遍
    # `run_python_coverage` 的真实解析路径。`python_test_cmd` / `python_package_dir`
    # / `subprocess.run` 三个一起 stub：本机没有可跑的 pytest-cov 环境，但这条车道
    # 「读 cov.json 造记录」那段是真的在跑。
    root = py_repo()
    m = R.discover_module(root, "src")
    written: dict[str, str] = {}

    def fake_run(cmd, **kwargs):
        path = next(a.split("json:", 1)[1] for a in cmd
                    if a.startswith("--cov-report=json:"))
        written["path"] = path
        Path(path).write_text(json.dumps({"files": {
            "src/app.py": {"summary": {"percent_covered": 50.0,
                                       "num_branches": 0,
                                       "covered_branches": 0},
                           "missing_lines": [7, 8, 9]}}}), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    old = (R.python_test_cmd, R.python_package_dir, R.subprocess.run)
    R.python_test_cmd = lambda mod, rt: ("/usr/bin/pytest", ["tests"])
    R.python_package_dir = lambda mod: root / "src"
    R.subprocess.run = fake_run
    try:
        cov, _failed, _errors, _note = R.run_python_coverage(m, root, timeout=30)
    finally:
        R.python_test_cmd, R.python_package_dir, R.subprocess.run = old
    rec = cov.get("src/app.py") or {}
    expect(rec.get("uncovered") == {7, 8, 9},
           f"pytest-cov 那条 Python 车道自己给 `uncovered`（实际 "
           f"{rec.get('uncovered')!r}）")
    expect(rec.get("_uncovered") == {7, 8, 9},
           "输入键 `_uncovered` 仍在（`_merge_coverage` 吃的是它）")
    merged = R._merge_lane_coverage({"a.ts": cov_record({1, 2})},
                                    {"a.ts": cov_record({2, 3})})
    expect(merged["a.ts"].get("uncovered") == {2},
           f"itest 合并保留 `uncovered`（取交集 = 覆盖并集），实际 "
           f"{merged['a.ts'].get('uncovered')}")
    dropped = R._merge_lane_coverage({"a.ts": cov_record(None)},
                                     {"a.ts": cov_record({1})})
    expect("uncovered" not in dropped["a.ts"],
           "一侧缺 `uncovered` 键时合并结果也**不带**这个键（不当成零未覆盖行）")
    only = R._merge_lane_coverage({}, {"b.ts": cov_record({4})})
    expect(only["b.ts"].get("uncovered") == {4},
           "只有 itest 车道有记录时原样带过来")


def test_ambiguous_coverage_key_is_not_measured() -> None:
    print("\n#4 覆盖率键在两个源文件之间有歧义 ⇒ 判不了（不拿错文件的块去判）")
    root = mkdtemp()
    (root / "src" / "a").mkdir(parents=True)
    (root / "src" / "b").mkdir(parents=True)
    (root / "src" / "a" / "app.py").write_text(SRC, encoding="utf-8")
    (root / "src" / "b" / "app.py").write_text(SRC, encoding="utf-8")
    m = R.discover_module(root, "src")
    # 覆盖率表里只有一个 `app.py` 键（node 的表给的是文件名）—— 两个源文件都命中它。
    c1, _ = R.check_error_blocks(m, root, {"app.py": cov_record({7, 8, 9})})
    expect(c1.status == "untested",
           f"歧义时 5.1 判未实测，不拿错文件的未覆盖行去判（实际 {c1.status}）")
    expect(c1.evidence == [] or "app.py" not in " ".join(c1.evidence),
           "歧义时不报任何位置（报了就是错文件的位置）")
    # 不歧义时照常判：两个文件各有一个精确的键 ⇒ 两边都判得了。
    c2, _ = R.check_error_blocks(m, root, {
        "src/a/app.py": cov_record({7, 8, 9}),
        "src/b/app.py": cov_record(set())})
    expect(c2.status == "warn" and "src/a/app.py:7-9" in " ".join(c2.evidence),
           f"键唯一对上时照常报出位置（实际 {c2.status}："
           f"{' '.join(c2.evidence)[:70]}）")


# ---------------------------------------------------------------- 4 三条实测判据


def test_no_fault_section_makes_measured_criteria_untested() -> None:
    print("\n#5 计划里没有「故障策略」节 ⇒ 三条实测判据都是未实测")
    plan = plan_of(PLAN_NO_SECTION)
    rows = parse_fault_rows(plan)
    expect(rows == [], "没有故障策略节时解析不出故障行")
    for c in (R.check_fault_tolerated(None, section=False),
              R.check_fault_asserted(None, rows, section=False),
              R.check_no_half_state(None, rows, section=False)):
        expect(c.status == "untested" and "故障策略" in c.detail,
               f"{c.key} 是 untested 且 detail 写明缺故障策略节"
               f"（实际 {c.status}：{c.detail[:50]}）")


def test_injected_but_red_is_blocking() -> None:
    print("\n#6 基线绿 + 注入后红 ⇒ 阻塞项（不看失败文本）")
    lane = lane_of(run_of("F1", green=False,
                          detail="注入生效（http timeout → 127.0.0.1）；故障下测试变红；"
                                 "失败用例（辅助信息，不作判定依据）：ECONNREFUSED"))
    c = R.check_fault_tolerated(lane, section=True)
    expect(c.status == "fail", f"注入后变红是阻塞项（实际 {c.status}）")
    expect("F1" in " ".join(c.evidence), "点名了是哪个故障点")
    expect(c.evidence_kind == "executed", "这条阻塞项是实测出来的")
    c2 = R.check_fault_tolerated(lane_of(), section=True)
    expect(c2.status == "untested",
           f"没有故障点结果时是未实测（实际 {c2.status}）")


def test_spec_present_but_nothing_injected_is_blocking() -> None:
    print("\n#7 提供了规格却一个故障都没注入成功 ⇒ 阻塞项，不是未实测")
    lane = lane_of(run_of("F1", injected=False, asserted=False,
                          detail="未观测到注入事件（不能当作「没故障所以绿」）"))
    c = R.check_fault_tolerated(lane, section=True)
    expect(c.status == "fail",
           f"既无 injected 也无 unsupported 也无 error ⇒ 阻塞项（实际 {c.status}）")
    expect("没注入成功" in c.detail, f"detail 说清了是注入没成功（{c.detail[:60]}）")
    lane_err = lane_of(run_of("F1", injected=False, asserted=False,
                              error="补丁内部异常"))
    expect(R.check_fault_tolerated(lane_err, section=True).status == "fail",
           "补丁自身报 error 也是阻塞项（规格 §6.2）")


def test_unsupported_is_untested_not_blocking() -> None:
    print("\n#8 unsupported ⇒ 未实测（工具能力边界），不是阻塞")
    lane = lane_of(run_of("F1", injected=False, asserted=False,
                          unsupported="该依赖未被拦截：目标仓库只有 sqlite"))
    c = R.check_fault_tolerated(lane, section=True)
    expect(c.status == "untested", f"unsupported 是未实测（实际 {c.status}）")
    expect("不被拦截" in c.detail, f"detail 写明该依赖不被拦截（{c.detail[:60]}）")


def test_setup_error_wins_over_baseline_green() -> None:
    print("\n#9 R29：先看 setup_error —— 有报红的计划不跑基线")
    lane = lane_of(baseline_green=False, baseline_detail="",
                   setup_error="故障策略：故障点 F1：target 列不合法 —— target 为空")
    c = R.check_fault_tolerated(lane, section=True)
    expect(c.status == "untested",
           f"setup_error 非空 ⇒ 未实测（实际 {c.status}）")
    expect("基线" not in c.detail,
           f"不能说成「基线红」（detail：{c.detail[:70]}）")
    rows = parse_fault_rows(plan_of(PLAN))
    for c2 in (R.check_fault_asserted(lane, rows, section=True),
               R.check_no_half_state(lane, rows, section=True)):
        expect(c2.status == "untested", f"{c2.key} 同样判未实测（实际 {c2.status}）")
    red = lane_of(run_of("F1", green=False), baseline_green=False,
                  baseline_detail="基线（无注入）：`node --test` 退出码 1")
    c3 = R.check_fault_tolerated(red, section=True)
    expect(c3.status == "untested" and "基线" in c3.detail,
           f"setup_error 为空且基线真红 ⇒ 未实测并注明基线已红（实际 {c3.status}）")


def test_tolerated_without_assertion_is_warn() -> None:
    print("\n#10 被容忍但无断言标记 ⇒ warn 并点名，不阻塞")
    rows = parse_fault_rows(plan_of(PLAN))
    lane = lane_of(run_of("F1", asserted=False))
    c = R.check_fault_asserted(lane, rows, section=True)
    expect(c.status == "warn", f"被容忍但无断言是 warn（实际 {c.status}）")
    expect("F1" in " ".join(c.evidence), "点名了是哪个故障点")
    expect("__attest_assert_fault" in c.fix, "修法里给了断言入口")
    only_f2 = lane_of(run_of("F2", asserted=False))
    c2 = R.check_fault_asserted(only_f2, rows, section=True)
    expect(c2.status == "untested",
           f"没声明「需要断言」的故障点不生效（实际 {c2.status}）")
    red = lane_of(run_of("F1", green=False, asserted=False))
    expect(R.check_fault_asserted(red, rows, section=True).status == "untested",
           "注入后变红的点不重复报（5.3 已阻塞）")


def test_no_half_state_reads_per_table_rows() -> None:
    print("\n#11 5.5 读按（表, 判定）的复合键（R27）；残留按基线自己的增量归一")
    rows = parse_fault_rows(plan_of(PLAN))
    # 套件正常路径自己写 K 行、故障跑也写 K 行 ⇒ 通过（多出来的行不是故障留下的）
    ok = lane_of(run_of("F1", rows_before={"refresh_token|count": 3},
                        rows_after={"refresh_token|count": 5}),
                 baseline_delta={"refresh_token|count": 2})
    c = R.check_no_half_state(ok, rows, section=True)
    expect(c.status == "pass" and "refresh_token" in " ".join(c.evidence),
           f"基线写 2 行、故障跑也写 2 行 ⇒ 通过（实际 {c.status}）")
    # 故障跑多留一行 ⇒ 阻塞项
    grew = lane_of(run_of("F1", rows_before={"refresh_token|count": 3},
                          rows_after={"refresh_token|count": 6}),
                   baseline_delta={"refresh_token|count": 2})
    c2 = R.check_no_half_state(grew, rows, section=True)
    expect(c2.status == "fail" and "3 → 6" in " ".join(c2.evidence),
           f"故障跑比基线多留一行 ⇒ 阻塞项并给出行数（实际 {c2.status}）")
    # 多表：按计划声明的那张表读，不是求和 —— 表 A 多 2 行、表 B 少 2 行时和不变。
    multi = lane_of(run_of(
        "F1", rows_before={"refresh_token|count": 3, "audit|count": 9},
        rows_after={"refresh_token|count": 5, "audit|count": 7}),
        baseline_delta={"refresh_token|count": 1, "audit|count": -2})
    c3 = R.check_no_half_state(multi, rows, section=True)
    expect(c3.status == "fail",
           f"多表时只看声明的那张表，求和会把它藏掉（实际 {c3.status}）")
    none = lane_of(run_of("F1", rows_before=None, rows_after=None))
    c4 = R.check_no_half_state(none, rows, section=True)
    expect(c4.status == "untested" and "DATABASE_URL" in c4.detail,
           f"查不了库 ⇒ 未实测并写明查哪个库（实际 {c4.status}）")
    # 拿不到基线增量（基线那一遍的行数查不到）⇒ 判不了，不猜
    no_delta = lane_of(run_of("F1", rows_before={"refresh_token|count": 3},
                              rows_after={"refresh_token|count": 3}))
    expect(R.check_no_half_state(no_delta, rows, section=True).status == "untested",
           "没有基线增量 ⇒ 未实测（不猜「没增加就是通过」）")
    c7 = R.check_no_half_state(None, [], section=True)
    expect(c7.status == "untested" and "不适用" in c7.detail,
           f"没声明检查状态表 ⇒ 不适用（实际 {c7.status}）")


def test_half_state_is_normalised_by_baseline_delta() -> None:
    """C1：端到端走一遍车道 —— 套件自己会往表里写行，故障跑只要不多留就通过。

    只比「注入前 vs 注入后」会让**所有套件会写的表**恒判阻塞（规格 §7 自己的示例
    `refresh_token` 就是这种表），而用户无法修复 —— 唯一的出路是删掉「检查状态表」
    单元格，那等于把 5.5 整个关掉。
    """
    print("\n#19 C1：残留按基线自己的增量归一（套件自己写的行不算半成品）")
    plan = plan_of(PLAN)
    rows = parse_fault_rows(plan)
    root = py_repo()
    m = R.discover_module(root, "src")
    old = (R._psql, R.shutil.which, R._run_aggregate, R.aggregate_test_command)
    old_url = os.environ.get("DATABASE_URL")

    def lane_with(seq: list[str]) -> R.FaultLaneResult:
        def fake_psql(url: str, sql: str) -> list[str]:
            return [seq.pop(0) if seq else "0"]

        def fake_which(name: str) -> str:
            return "/usr/bin/psql" if name == "psql" else ""

        def fake_run(ws, cmd, extra, env, timeout):
            # 注入跑要留下 injected 事件，否则 5.5 会说「故障没注入成功 ⇒ 没有故障后状态」
            log = env.get("ATTEST_FAULT_LOG")
            if log:
                Path(log).write_text(
                    json.dumps({"event": "injected", "fault_id": "F1"}) + "\n",
                    encoding="utf-8")
            return 0, ""

        R._psql, R.shutil.which = fake_psql, fake_which
        R.aggregate_test_command = lambda mod, rt: ("true", [])
        R._run_aggregate = fake_run
        os.environ["DATABASE_URL"] = "postgres://u:p@127.0.0.1:5432/fx"
        try:
            return R.run_fault_lane(
                m, root, [FaultSpec(id="F1", kind="http", mode="timeout",
                                    target="127.0.0.1")], timeout=60,
                tables=[(r.table, r.residual) for r in rows
                        if r.table and r.residual])
        finally:
            (R._psql, R.shutil.which, R._run_aggregate,
             R.aggregate_test_command) = old
            if old_url is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = old_url

    # 车道前 0 → 基线后 2（套件正常写 2 行）→ 故障后 4（故障跑也写 2 行）⇒ 通过
    same = lane_with(["0", "2", "4"])
    expect(same.baseline_delta == {"refresh_token|count": 2},
           f"基线自己那一遍的净增量是 2（实际 {same.baseline_delta}）")
    c = R.check_no_half_state(same, rows, section=True)
    expect(c.status == "pass",
           f"基线写 2 行、故障跑也写 2 行 ⇒ 通过（实际 {c.status}：{c.detail[:60]}）")
    # 故障跑多留一行（4 → 5）⇒ 阻塞项
    extra = lane_with(["0", "2", "5"])
    c2 = R.check_no_half_state(extra, rows, section=True)
    expect(c2.status == "fail" and "3 → 5" not in " ".join(c2.evidence)
           and "2 → 5" in " ".join(c2.evidence),
           f"故障跑比基线多留一行 ⇒ 阻塞项（实际 {c2.status}：{' '.join(c2.evidence)[:90]}）")
    expect("超出基线增量" in " ".join(c2.evidence),
           "证据说清是「超出基线增量」而不是「行数增加了」")


def test_same_table_two_residuals_are_measured_separately() -> None:
    print("\n#12 同一张表被两个故障点用不同判定声明 ⇒ 各自测一次（不塌缩）")
    plan = plan_of(
        "# 测试计划：fx\n\n## 故障策略\n\n"
        "| 故障点 id | 注入方式 | target | 期望行为 | 需要断言 | 检查状态表 | 残留判定 |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n"
        "| F1 | http timeout | 127.0.0.1 | 降级 | 否 | orders | count |\n"
        "| F2 | http timeout | billing.internal | 降级 | 否 | orders "
        "| column:status=pending |\n")
    rows = parse_fault_rows(plan)
    expect(len(rows) == 2 and rows[0].table == rows[1].table == "orders"
           and rows[0].residual != rows[1].residual,
           "计划允许两个故障点声明同一张表但不同判定")

    # 车道侧：`tables` 收列表 —— 两条声明都要真的发 SQL，且各带自己的 WHERE。
    # `_run_aggregate` 与 `aggregate_test_command` 一起 stub：这条用例要验的是
    # 「行数怎么被查」，不是「测试怎么被跑」。
    root = py_repo()
    calls: list[str] = []
    # 车道前 → 基线后 → 第一个故障点后（两个（表, 判定）键各查一次）
    seq = ["10", "0", "11", "1", "12", "2"]

    def fake_psql(url: str, sql: str) -> list[str]:
        calls.append(sql)
        return [seq.pop(0) if seq else "0"]

    def fake_which(name: str) -> str:
        return "/usr/bin/psql" if name == "psql" else ""

    m = R.discover_module(root, "src")
    old = (R._psql, R.shutil.which, R._run_aggregate, R.aggregate_test_command)
    old_url = os.environ.get("DATABASE_URL")
    R._psql, R.shutil.which = fake_psql, fake_which
    R.aggregate_test_command = lambda mod, rt: ("true", [])
    R._run_aggregate = lambda ws, cmd, extra, env, timeout: (0, "")
    os.environ["DATABASE_URL"] = "postgres://u:p@127.0.0.1:5432/fx"
    try:
        lane = R.run_fault_lane(
            m, root, [FaultSpec(id="F1", kind="http", mode="timeout",
                                target="127.0.0.1")], timeout=60,
            tables=[(r.table, r.residual) for r in rows])
    finally:
        (R._psql, R.shutil.which, R._run_aggregate,
         R.aggregate_test_command) = old
        if old_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = old_url
    expect(lane.setup_error == "", f"车道没有 setup_error（{lane.setup_error[:60]}）")
    if not lane.runs:
        expect(False, "应当有 run")
        return
    before, after = lane.runs[0].rows_before, lane.runs[0].rows_after
    expect(before is not None and after is not None
           and set(before) == {"orders|count", "orders|column:status=pending"},
           f"两个（表, 判定）键都在（实际 {before}）")
    expect(lane.baseline_delta == {"orders|count": 1,
                                   "orders|column:status=pending": 1},
           f"基线增量也按（表, 判定）给（实际 {lane.baseline_delta}）")
    expect('WHERE "status" IN' in " ".join(calls)
           and 'SELECT count(*) FROM "orders";' in " ".join(calls),
           f"两条声明各发了一条自己的 SQL（实际 {calls}）")

    # 判据侧：两条声明各自读自己的键，证据各自说清自己量的是什么。
    lanes = lane_of(
        run_of("F1", rows_before={"orders|count": 10, "orders|column:status=pending": 0},
               rows_after={"orders|count": 12, "orders|column:status=pending": 0}),
        run_of("F2", rows_before={"orders|count": 10, "orders|column:status=pending": 0},
               rows_after={"orders|count": 12, "orders|column:status=pending": 0}),
        baseline_delta={"orders|count": 1, "orders|column:status=pending": 0})
    c = R.check_no_half_state(lanes, rows, section=True)
    ev = " ".join(c.evidence)
    expect(c.status == "fail" and "F1：orders 行数 10 → 12" in ev,
           f"F1 按 count 判定、行数增加 ⇒ 阻塞项（实际 {c.status}：{ev[:90]}）")
    expect("F2：orders 命中残留判定 'column:status=pending' 的行数 0 → 0" in ev,
           f"F2 按自己的判定读、量的是中间态行数（实际 {ev[:120]}）")
    expect(c.status == "fail",
           "同一张表上 F1 变红时，F2 的证据不会被 F1 的总行数污染")


def test_column_residual_compares_before_and_after() -> None:
    print("\n#13 R32：column: 残留与 count 同口径 —— 故障跑不得超过基线那一遍")
    rows = parse_fault_rows(plan_of(PLAN.replace("| count |",
                                                 "| column:status=pending |")))
    key = "refresh_token|column:status=pending"
    same = lane_of(run_of("F1", rows_before={key: 3}, rows_after={key: 3}),
                   baseline_delta={key: 0})
    c1 = R.check_no_half_state(same, rows, section=True)
    expect(c1.status == "pass",
           f"注入前已有 3 行中间态、注入后仍是 3 行 ⇒ 通过（实际 {c1.status}）")
    expect("3 → 3" in " ".join(c1.evidence),
           f"evidence 给出前后行数（{' '.join(c1.evidence)[:70]}）")
    fewer = lane_of(run_of("F1", rows_before={key: 3}, rows_after={key: 1}),
                    baseline_delta={key: 0})
    expect(R.check_no_half_state(fewer, rows, section=True).status == "pass",
           "注入后中间态行数减少 ⇒ 通过")
    grew = lane_of(run_of("F1", rows_before={key: 0}, rows_after={key: 2}),
                   baseline_delta={key: 0})
    c2 = R.check_no_half_state(grew, rows, section=True)
    expect(c2.status == "fail",
           f"注入前 0 行、注入后 2 行 ⇒ 仍是阻塞项（实际 {c2.status}）")
    expect("0 → 2" in " ".join(c2.evidence) and "中间态" in " ".join(c2.evidence),
           f"evidence 点名新增的中间态（{' '.join(c2.evidence)[:80]}）")


def test_partial_injection_downgrades_to_warn() -> None:
    print("\n#14 R33：只要有故障点没被注入，5.3 就降为 warn（不报 pass）")
    mixed = lane_of(run_of("F1"), run_of("F2"),
                    run_of("F3", injected=False, asserted=False,
                           unsupported="该依赖未被拦截：目标仓库只有 sqlite"))
    c = R.check_fault_tolerated(mixed, section=True)
    expect(c.status == "warn",
           f"2 容忍 + 1 unsupported ⇒ warn，不是 pass（实际 {c.status}）")
    expect("F3" in c.detail,
           f"detail 点名没被注入的那条故障点（{c.detail[:90]}）")
    expect("不能报通过" in c.detail, "detail 说清了为什么不是通过")
    expect(c.evidence_kind == "executed", "已注入的那部分是实测出来的")
    all_ok = lane_of(run_of("F1"), run_of("F2"))
    expect(R.check_fault_tolerated(all_ok, section=True).status == "pass",
           "全部声明的故障点都被注入且容忍 ⇒ 仍是 pass")
    red = lane_of(run_of("F1", green=False),
                  run_of("F3", injected=False, asserted=False,
                         unsupported="该依赖未被拦截"))
    expect(R.check_fault_tolerated(red, section=True).status == "fail",
           "有注入且测试从绿变红 ⇒ 仍是阻塞项（unsupported 不掩盖它）")
    all_unsup = lane_of(run_of("F1", injected=False, asserted=False,
                               unsupported="该依赖未被拦截"),
                        run_of("F2", injected=False, asserted=False,
                               unsupported="该依赖未被拦截"))
    c2 = R.check_fault_tolerated(all_unsup, section=True)
    expect(c2.status == "untested",
           f"全部 unsupported ⇒ 仍是未实测（实际 {c2.status}）")
    setup = lane_of(baseline_green=False, baseline_detail="",
                    setup_error="故障策略：故障点 F1：target 列不合法")
    expect(R.check_fault_tolerated(setup, section=True).status == "untested",
           "setup_error 非空 ⇒ 仍是未实测（R29）")


# ---------------------------------------------------------------- 11 报告与判据表


def test_static_evidence_not_truncated() -> None:
    print("\n#15 两条静态判据的证据不截断（其余判据仍截到 6 条）")
    many = [f"src/app.py:{i}-{i} except" for i in range(1, 13)]
    static = R.Check("error_paths_unexercised", "错误路径从未被测试触达",
                     "warn", "12 个块", many, evidence_kind="static")
    other = R.Check("coverage", "核心逻辑测试到位", "pass", "覆盖率", many,
                    evidence_kind="executed")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        R._print_section("静态信号（不能单独支撑「通过」）", [static, other])
    out = buf.getvalue()
    expect(out.count("src/app.py:") == 12 + 6,
           f"静态判据打全 12 条、其余判据截到 6 条（实际 {out.count('src/app.py:')}）")


def test_report_sub_block_and_counts() -> None:
    print("\n#16 报告子块逐点列注入方式与断言标记")
    lane = lane_of(run_of("F1", asserted=True),
                   run_of("F2", injected=False, asserted=False,
                          unsupported="该依赖未被拦截：目标仓库只有 sqlite"))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        R._fault_report_section(lane)
    out = buf.getvalue()
    expect("故障注入（一次只注入一个故障点）" in out,
           "子块标题写明一次只注入一个故障点")
    for fid in ("F1", "F2"):
        expect(f"· {fid} —" in out, f"逐个故障点列出 {fid}")
    expect(out.count(R.INJECTION_METHOD_NOTE) == 2,
           "每一行都标了注入方式（进程内拦截是假故障）")
    expect("断言标记：有" in out and "断言标记：无" in out,
           "每行都写了有无断言标记")
    expect("unsupported：" in out, "unsupported 的原因写进子块")
    # 基线那一行只出现一次 —— `baseline_detail` 自己就以「基线（无注入）：」开头，
    # 子块不能再前置一次（否则是「基线（无注入）：基线（无注入）：…」）。
    expect(out.count("基线（无注入）：") == 1,
           f"基线标签不重复（实际出现 {out.count('基线（无注入）：')} 次）")
    buf2 = io.StringIO()
    with contextlib.redirect_stdout(buf2):
        R._fault_report_section(None)
    expect(buf2.getvalue() == "", "车道没跑时不打子块")


def test_criteria_table_count_is_25() -> None:
    print("\n#17 判据表 20 → 25，中英名与代码打印的逐字一致")
    out = subprocess.run(
        [sys.executable, str(HERE / "readiness.py"), "src",
         "--repo", str(ROOT / "fixtures" / "ts-colocated"), "--json"],
        capture_output=True, text=True, cwd=str(ROOT))
    data = json.loads(out.stdout)
    titles = [c["title"] for c in data["checks"]]
    expect(len(titles) == 25, f"代码里有 25 条判据（实际 {len(titles)}）")
    text = (SKILL_DIR / "references" / "criteria.md").read_text(encoding="utf-8")
    head = re.search(r"^(\d+) 条判据：\s*$", text, re.M)
    expect(head is not None and head.group(1) == "25",
           f"criteria.md 自称 25 条（实际 {head.group(1) if head else '没写'}）")
    body = text[head.end():] if head else ""
    rows: list[tuple[str, str]] = []
    for ln in body.splitlines():
        if not ln.startswith("|"):
            if rows:
                break                    # 表结束了（后面还有别的表）
            continue
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        if len(cells) == 2 and "---" not in ln and cells[0] != "工具打印的中文名":
            rows.append((cells[0], cells[1]))
    expect(len(rows) == 25, f"对照表里 25 行（实际 {len(rows)}）")
    doc = {zh: en for zh, en in rows}
    expect(sorted(doc) == sorted(titles),
           f"中文名逐字等于工具打印的名字（缺：{sorted(set(titles) - set(doc))}）")
    for zh, en in (("错误路径从未被测试触达", "error paths never exercised"),
                   ("错误处理缺可观测性", "error handling has no observability"),
                   ("依赖故障可容忍", "dependency failure is tolerated"),
                   ("故障行为有断言", "fault behaviour is asserted"),
                   ("故障后无半成品状态", "no half-written state after a fault")):
        expect(doc.get(zh) == en, f"对照表：{zh} → {en}（实际 {doc.get(zh)!r}）")


# ---------------------------------------------------------------- 14 端到端


def test_end_to_end_lane_and_exit_code() -> None:
    print("\n#18 端到端：真跑一次故障车道，报告子块与结论行计数都对")
    if not shutil.which("node"):
        print("  跳过（本机没有 node）")
        return
    root = mkdtemp("attest-fault-e2e-")
    (root / "src").mkdir()
    (root / "test").mkdir()
    (root / "src" / "app.js").write_text("exports.add = (a, b) => a + b;\n",
                                         encoding="utf-8")
    (root / "test" / "http.test.js").write_text(NODE_TEST, encoding="utf-8")
    (root / "package.json").write_text(json.dumps(
        {"name": "fx", "private": True, "version": "0.0.0",
         "scripts": {"test": "node --test"}}), encoding="utf-8")
    plan = root / "plan.md"
    plan.write_text(PLAN, encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(HERE / "readiness.py"), "src", "--repo", str(root),
         "--plan", str(plan), "--fault-lane", "--json"],
        capture_output=True, text=True, cwd=str(ROOT))
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        expect(False, f"--json 输出可解析（stderr：{proc.stderr[-300:]}）")
        return
    by_key = {c["key"]: c for c in data["checks"]}
    expect(len(by_key) == 25, f"端到端也是 25 条判据（实际 {len(by_key)}）")
    ft = by_key.get("fault_tolerated", {})
    expect(ft.get("status") == "fail",
           f"F2 没注入成功 ⇒ 5.3 是阻塞项（实际 {ft.get('status')}："
           f"{str(ft.get('detail'))[:80]}）")
    expect("F1" in " ".join(ft.get("evidence") or [])
           and "F2" in " ".join(ft.get("evidence") or []),
           "两个故障点都在证据里")
    fa = by_key.get("fault_asserted", {})
    expect(fa.get("status") == "warn",
           f"F1 被容忍但无断言 ⇒ 5.4 是 warn（实际 {fa.get('status')}）")
    ns = by_key.get("no_half_state", {})
    expect(ns.get("status") == "untested",
           f"没声明检查状态表 ⇒ 5.5 未实测（实际 {ns.get('status')}）")
    concl = data["conclusion"]
    expect(concl.get("fault_points") == 1,
           f"结论里注入成功的故障点数是 1（实际 {concl.get('fault_points')}）")
    expect(concl.get("fault_unasserted") == 1,
           f"结论里未断言的故障点数是 1（实际 {concl.get('fault_unasserted')}）")
    expect(proc.returncode == 1,
           f"有阻塞项 ⇒ 退出码 1（实际 {proc.returncode}）")
    text = subprocess.run(
        [sys.executable, str(HERE / "readiness.py"), "src", "--repo", str(root),
         "--plan", str(plan), "--fault-lane"],
        capture_output=True, text=True, cwd=str(ROOT)).stdout
    expect("── 故障注入（一次只注入一个故障点）" in text, "文本报告里有故障注入子块")
    expect(text.count(R.INJECTION_METHOD_NOTE) >= 2, "每行都标了注入方式")
    expect(re.search(r"结论：.*故障点 1 · 故障未断言 1", text) is not None,
           "结论行带上了两个计数")
    # 车道没跑时（不给 --fault-lane）三条实测判据仍是未实测，且不阻塞
    plain = subprocess.run(
        [sys.executable, str(HERE / "readiness.py"), "src", "--repo", str(root),
         "--plan", str(plan), "--json"],
        capture_output=True, text=True, cwd=str(ROOT))
    pdata = json.loads(plain.stdout)
    pkeys = {c["key"]: c for c in pdata["checks"]}
    expect(pkeys["fault_tolerated"]["status"] == "untested",
           "不给 --fault-lane 时 5.3 是未实测（没打算测）")
    expect(pkeys["fault_tolerated"]["detail"].count("--fault-lane") == 1,
           f"detail 说清了怎么开（{pkeys['fault_tolerated']['detail'][:60]}）")


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass
    for fn in (test_five_criteria_names_and_kinds,
               test_static_criteria_untested_without_coverage,
               test_coverage_producers_carry_uncovered,
               test_ambiguous_coverage_key_is_not_measured,
               test_no_fault_section_makes_measured_criteria_untested,
               test_injected_but_red_is_blocking,
               test_spec_present_but_nothing_injected_is_blocking,
               test_unsupported_is_untested_not_blocking,
               test_setup_error_wins_over_baseline_green,
               test_tolerated_without_assertion_is_warn,
               test_no_half_state_reads_per_table_rows,
               test_half_state_is_normalised_by_baseline_delta,
               test_same_table_two_residuals_are_measured_separately,
               test_column_residual_compares_before_and_after,
               test_partial_injection_downgrades_to_warn,
               test_static_evidence_not_truncated,
               test_report_sub_block_and_counts,
               test_criteria_table_count_is_25,
               test_end_to_end_lane_and_exit_code):
        fn()
    print()
    for d in TMPDIRS:
        shutil.rmtree(d, ignore_errors=True)
    if FAILURES:
        print(f"失败 {len(FAILURES)} 条：")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
