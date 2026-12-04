#!/usr/bin/env python3
"""回归测试：聚合故障车道 —— 无注入基线 + 逐个故障点注入 + 观测日志判注入是否生效。

这条车道第一次把「读计划声明 → 编译规格 → 装补丁 → 跑基线与逐个故障点 → 读观测
日志」端到端串起来，所以每个用例都起**真实子进程**、用**临时 fixture 仓库**
（`package.json` 的 test 脚本跑测试，测试里用 `fetch` 打一个本地 server）。

盯七件事：

1. **基线绿 + 注入后红** 才算归因（`baseline_green` 来自车道自己跑的无注入那一遍，
   不看失败文本）。
2. **注入是否生效必须验证** —— 没观测到注入事件时 detail 必须写明「未观测到注入
   事件」并列出可能原因（含「Node < 18 上的全局 fetch」），**不能**当作「没故障
   所以绿」。
3. **基线已红 ⇒ 全部不可归因**，每个 run 的 detail 都要写明。
4. **拿不到聚合命令 ⇒ setup_error**，一个故障点都不跑。
5. **复合脚本整条跑**（不拆成逐文件），且注入生效。
6. **worker 继承补丁**（vitest）—— 补丁在 worker 里没生效是这条车道最隐蔽的假绿。
7. **计划侧的诊断不能丢**：`fault_section_errors` 与 `compile_spec` 的重叠报红要
   去重（否则一行坏数据出 2–3 条红），表格中断丢行必须报出来。

    python3 skills/attest/scripts/test_fault_lane.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import readiness as R  # noqa: E402
from fault_inject import FaultSpec  # noqa: E402
from req_plan import parse_plan  # noqa: E402

FAILURES: list[str] = []
TMPDIRS: list[Path] = []

#: 宿主自己给了 500ms 的 abort —— 补丁的 timeout 故障尊重它，测试不会挂到车道超时。
NODE_TEST = """\
const { test } = require('node:test');
const assert = require('node:assert');
const http = require('node:http');

test('fetch local server', async () => {
  const server = http.createServer((req, res) => { res.writeHead(200); res.end('ok'); });
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  const port = server.address().port;
  try {
    const res = await fetch(`http://127.0.0.1:${port}/`, { signal: AbortSignal.timeout(500) });
    assert.strictEqual(res.status, 200);
  } finally {
    server.close();
  }
});
"""

#: 基线就红的版本：断言写错，无注入也过不了。
NODE_TEST_RED = NODE_TEST.replace("res.status, 200", "res.status, 500")

#: Python 侧 fixture：`http.client` 打本地 server（补丁拦 `putrequest`）。
PY_TEST = """\
import http.client
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


def test_fetch_local_server():
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1],
                                          timeout=2)
        conn.request("GET", "/")
        assert conn.getresponse().status == 200
    finally:
        srv.shutdown()
        srv.server_close()
"""

VITEST_TEST = """\
import { test, expect } from 'vitest';
import http from 'node:http';

test('fetch local server', async () => {
  const server = http.createServer((req, res) => { res.writeHead(200); res.end('ok'); });
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  const port = server.address().port;
  try {
    const res = await fetch(`http://127.0.0.1:${port}/`, { signal: AbortSignal.timeout(500) });
    expect(res.status).toBe(200);
  } finally {
    server.close();
  }
});
"""

PLAN_HEADER = ("| 故障点 id | 注入方式 | target | 期望行为 "
               "| 需要断言 | 检查状态表 | 残留判定 |")


def expect(cond: bool, label: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        FAILURES.append(label)


def mkdtemp(prefix: str = "attest-fault-lane-") -> Path:
    p = Path(tempfile.mkdtemp(prefix=prefix))
    TMPDIRS.append(p)
    return p


def make_repo(script: str | None = "node --test", *,
              test_body: str = NODE_TEST) -> Path:
    """临时 fixture 仓库：src/ 一个模块 + test/ 一个打本地 server 的用例。"""
    root = mkdtemp()
    (root / "src").mkdir()
    (root / "test").mkdir()
    (root / "src" / "app.js").write_text("exports.add = (a, b) => a + b;\n",
                                         encoding="utf-8")
    (root / "test" / "http.test.js").write_text(test_body, encoding="utf-8")
    pkg: dict = {"name": "fx", "private": True, "version": "0.0.0"}
    if script is not None:
        pkg["scripts"] = {"test": script}
    (root / "package.json").write_text(json.dumps(pkg), encoding="utf-8")
    return root


def module_of(root: Path) -> R.Module:
    return R.discover_module(root, "src")


def spec(fid: str = "F1", kind: str = "http", mode: str = "timeout",
         target: str = "127.0.0.1", after: int = 0) -> FaultSpec:
    return FaultSpec(id=fid, kind=kind, mode=mode, target=target, after=after)


def write_plan(root: Path, body: str) -> Path:
    p = root / "plan.md"
    p.write_text("# 测试计划：fx\n\n## 故障策略\n\n" + body, encoding="utf-8")
    return p


def test_baseline_green_then_fault_red_is_reported() -> None:
    print("\n#1 基线绿 + 注入后红 ⇒ 归因到这个故障点")
    root = make_repo()
    res = R.run_fault_lane(module_of(root), root, [spec()], timeout=60)
    expect(res.setup_error == "", f"没有 setup_error（实际：{res.setup_error[:80]}）")
    expect(res.baseline_green is True,
           f"基线绿（{res.baseline_detail[:80]}）")
    expect(len(res.runs) == 1, f"跑了一个故障点（实际 {len(res.runs)}）")
    if not res.runs:
        return
    run = res.runs[0]
    expect(run.fault_id == "F1", f"run 记的是 F1（实际 {run.fault_id}）")
    expect(run.injected is True, f"注入生效（detail：{run.detail[:80]}）")
    expect(run.green is False, "故障下测试变红")
    expect(run.rows_before is None and run.rows_after is None,
           "没给 tables 时不查行数（不猜库）")


def test_baseline_green_and_fault_green() -> None:
    print("\n#2 target 测试没用到 ⇒ 没注入、仍绿，但必须说清「未观测到注入事件」")
    root = make_repo()
    res = R.run_fault_lane(module_of(root), root,
                           [spec(target="billing.internal")], timeout=60)
    expect(res.baseline_green is True, f"基线绿（{res.baseline_detail[:80]}）")
    if not res.runs:
        expect(False, "应当有一个 run")
        return
    run = res.runs[0]
    expect(run.injected is False, "target 不匹配 ⇒ 没注入")
    expect(run.green is True, "测试仍绿")
    expect("未观测到注入事件" in run.detail,
           f"detail 写明「未观测到注入事件」（实际：{run.detail[:120]}）")
    expect("Node < 18" in run.detail and "fetch" in run.detail,
           "detail 列出了「宿主可能用了补丁未拦截的客户端（例如 Node < 18 上的全局 fetch）」")


def test_baseline_red_makes_all_runs_unattributable() -> None:
    print("\n#3 基线已红 ⇒ 每个 run 的 detail 都写明不可归因")
    root = make_repo(test_body=NODE_TEST_RED)
    res = R.run_fault_lane(module_of(root), root, [spec(), spec(fid="F2")],
                           timeout=60)
    expect(res.baseline_green is False,
           f"基线红（{res.baseline_detail[:80]}）")
    expect(len(res.runs) == 2, f"两个故障点都跑了（实际 {len(res.runs)}）")
    for run in res.runs:
        expect("基线已红" in run.detail,
               f"{run.fault_id} 的 detail 写明基线已红（实际：{run.detail[:100]}）")


def test_missing_aggregate_command_returns_setup_error() -> None:
    print("\n#4 package.json 没有 test 脚本 ⇒ setup_error，一个故障点都不跑")
    root = make_repo(script=None)
    res = R.run_fault_lane(module_of(root), root, [spec()], timeout=60)
    expect(bool(res.setup_error), f"setup_error 非空（实际：{res.setup_error[:60]}）")
    expect(res.runs == [], f"runs 为空（实际 {len(res.runs)}）")


def test_compound_script_is_run_whole() -> None:
    print("\n#5 复合脚本整条跑（前置段真的执行了），且注入生效")
    pre = ("node -e \"require('fs').appendFileSync("
           "process.env.TMPDIR + '/fx-pre','x')\"")
    root = make_repo(script=f"{pre} && node --test")
    marker = mkdtemp("attest-fault-marker-")
    old_tmp = os.environ.get("TMPDIR")
    os.environ["TMPDIR"] = str(marker)
    try:
        res = R.run_fault_lane(module_of(root), root, [spec()], timeout=60)
    finally:
        if old_tmp is None:
            os.environ.pop("TMPDIR", None)
        else:
            os.environ["TMPDIR"] = old_tmp
    expect((marker / "fx-pre").exists(),
           "整条命令都跑了（前置段写出了标记文件 —— 车道没有拆开只跑测试那一段）")
    expect(res.baseline_green is True, f"基线绿（{res.baseline_detail[:80]}）")
    if not res.runs:
        expect(False, "应当有一个 run")
        return
    expect(res.runs[0].injected is True,
           f"注入生效（detail：{res.runs[0].detail[:80]}）")
    expect(res.runs[0].green is False, "故障下测试变红")


def test_vitest_worker_inherits_patch() -> None:
    print("\n#6 vitest 的 worker 继承补丁（没继承时必须说清，不能当假绿）")
    if not shutil.which("vitest"):
        print("  跳过（本机没装 vitest）")
        return
    root = make_repo(script="vitest run", test_body=VITEST_TEST)
    res = R.run_fault_lane(module_of(root), root, [spec()], timeout=180)
    expect(res.baseline_green is True, f"基线绿（{res.baseline_detail[:80]}）")
    if not res.runs:
        expect(False, "应当有一个 run")
        return
    run = res.runs[0]
    expect(run.injected is True,
           f"vitest worker 里注入生效（detail：{run.detail[:100]}）")
    if not run.injected:
        expect("未观测到注入事件" in run.detail,
               "注入没生效时 detail 必须写明「未观测到注入事件」，不能当作没故障所以绿")


def test_plan_section_errors_block_injection() -> None:
    print("\n#7 计划侧诊断：重叠报红去重 + 表格中断丢行必须报出来")
    root = make_repo()
    dup = write_plan(root, f"{PLAN_HEADER}\n| --- | --- | --- | --- | --- | --- | --- |\n"
                           "| F1 | http timeout | 127.0.0.1 | 超时有兜底 | 是 |  |  |\n"
                           "| F1 | http timeout | 127.0.0.1 | 超时有兜底 | 是 |  |  |\n")
    res = R.run_fault_lane(module_of(root), root, [], timeout=60,
                           plan=parse_plan(dup))
    expect(bool(res.setup_error), f"报红非空（实际：{res.setup_error[:80]}）")
    expect(res.setup_error.count("重复") == 1,
           f"重复 id 只报一条（实际 {res.setup_error.count('重复')} 条：{res.setup_error[:120]}）")
    expect(res.runs == [], "报红时一个故障点都不跑")

    trunc = write_plan(
        root, f"{PLAN_HEADER}\n| --- | --- | --- | --- | --- | --- | --- |\n"
              "| F1 | http timeout | 127.0.0.1 | 超时有兜底 | 是 |  |  |\n"
              "\n| F2 | http timeout | 127.0.0.1 | 超时有兜底 | 是 |  |  |\n")
    res2 = R.run_fault_lane(module_of(root), root, [], timeout=60,
                            plan=parse_plan(trunc))
    expect("中断" in res2.setup_error,
           f"表格中断（后面的行会被静默丢掉）必须报出来（实际：{res2.setup_error[:120]}）")
    expect(res2.runs == [], "报红时一个故障点都不跑")

    print("\n#7b 计划合规时用计划编译出来的规格注入")
    ok = write_plan(root, f"{PLAN_HEADER}\n| --- | --- | --- | --- | --- | --- | --- |\n"
                          "| F1 | http timeout | 127.0.0.1 | 超时有兜底 | 是 |  |  |\n")
    res3 = R.run_fault_lane(module_of(root), root, [], timeout=60,
                            plan=parse_plan(ok))
    expect(res3.setup_error == "", f"合规计划不报红（实际：{res3.setup_error[:80]}）")
    expect(len(res3.runs) == 1 and res3.runs[0].fault_id == "F1",
           f"注入的是计划里的 F1（实际 {len(res3.runs)} 个 run）")
    if res3.runs:
        expect(res3.runs[0].injected is True and res3.runs[0].green is False,
               f"计划声明的故障点真被注入且测试变红（detail：{res3.runs[0].detail[:80]}）")


def test_patch_never_written_into_target_repo() -> None:
    print("\n#8 补丁与规格不写进目标仓库")
    root = make_repo()
    before = sorted(str(p.relative_to(root)) for p in root.rglob("*"))
    R.run_fault_lane(module_of(root), root, [spec()], timeout=60)
    after = sorted(str(p.relative_to(root)) for p in root.rglob("*"))
    expect(before == after,
           f"目标仓库文件数不变（多出来的：{sorted(set(after) - set(before))}）")
    expect(not list(root.rglob("*fault_patch*")) and not list(root.rglob("spec.json")),
           "仓库里没有补丁与规格文件")


def test_residual_sql() -> None:
    print("\n#9 残留判定 ⇒ SQL（认不出的写法不猜）")
    expect(R._residual_where("count") == "", "count ⇒ 不带 WHERE")
    expect(R._residual_where("COUNT") == "", "关键字大小写不敏感")
    expect(R._residual_where("column:status=done,failed")
           == ' WHERE "status" IN (\'done\', \'failed\')',
           f"column:<列>=<值1,值2> ⇒ IN（实际 {R._residual_where('column:status=done,failed')}）")
    expect(R._residual_where("随便写") is None, "认不出的写法返回 None")
    expect(R._residual_rows("", {"t": "count"}) is None, "没有连接串 ⇒ None")


def test_python_lane_never_reports_false_green() -> None:
    """Python 侧：补丁以 `sitecustomize.py` 前置进 `PYTHONPATH`。

    本机 Homebrew python 自带一个 `sitecustomize.py`（它负责把
    `/opt/homebrew/lib/python3.x/site-packages` 加进 sys.path）—— 前置的补丁会盖掉它，
    于是 pytest 起不来、一次请求都没发。**这种环境下车道必须如实说「未观测到注入
    事件」，绝不能当作「没故障所以绿」**（实测复现，见 task-7-report）。
    """
    print("\n#10 Python 车道：注入生效，或如实说未观测到注入事件（不许假绿）")
    if not shutil.which("pytest"):
        print("  跳过（本机没装 pytest）")
        return
    root = mkdtemp("attest-fault-lane-py-")
    (root / "src").mkdir()
    (root / "tests").mkdir()
    (root / "src" / "app.py").write_text("def add(a, b):\n    return a + b\n",
                                        encoding="utf-8")
    (root / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n', encoding="utf-8")
    (root / "tests" / "test_http.py").write_text(PY_TEST, encoding="utf-8")
    res = R.run_fault_lane(module_of(root), root,
                           [spec(mode="reset")], timeout=120)
    expect(res.setup_error == "", f"没有 setup_error（实际：{res.setup_error[:80]}）")
    expect(res.baseline_green is True, f"基线绿（{res.baseline_detail[:80]}）")
    if not res.runs:
        expect(False, "应当有一个 run")
        return
    run = res.runs[0]
    print(f"  （本次：injected={run.injected} green={run.green}）")
    if run.injected:
        expect(run.green is False, "注入生效时测试必须变红")
    else:
        expect("未观测到注入事件" in run.detail,
               f"没注入时 detail 必须写明「未观测到注入事件」（实际：{run.detail[:120]}）")
        expect(run.green is False or "未观测到注入事件" in run.detail,
               "不许把「没观测到注入」当成「没故障所以绿」")



def test_rows_are_per_table_not_summed() -> None:
    """R27：注入前后行数按表给，不求和。

    求和是有损的 —— 表 a 多 2 行、表 b 少 2 行时和不变，`count` 残留判定会误判为通过。
    """
    print("\n#11 注入前后行数按表给（不是求和 —— a 多 2 行、b 少 2 行时和不变）")
    if not shutil.which("psql"):
        print("  跳过（本机没装 psql）")
        return
    root = make_repo()
    seq = {"a": ["3", "5"], "b": ["7", "5"]}      # 基线前 / 注入后
    calls: list[str] = []

    def fake_psql(url: str, sql: str) -> list[str]:
        calls.append(sql)
        for tbl, vals in seq.items():
            if f'FROM "{tbl}"' in sql:
                return [vals.pop(0) if vals else "0"]
        return []

    old_psql, old_url = R._psql, os.environ.get("DATABASE_URL")
    R._psql = fake_psql
    os.environ["DATABASE_URL"] = "postgres://u:p@127.0.0.1:5432/fx"
    try:
        res = R.run_fault_lane(module_of(root), root, [spec()], timeout=60,
                               tables={"a": "count", "b": "count"})
    finally:
        R._psql = old_psql
        if old_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = old_url
    if not res.runs:
        expect(False, "应当有一个 run")
        return
    run = res.runs[0]
    expect(run.rows_before == {"a": 3, "b": 7},
           f"注入前按表给（实际 {run.rows_before}）")
    expect(run.rows_after == {"a": 5, "b": 5},
           f"注入后按表给（实际 {run.rows_after}）")
    expect(sum(run.rows_before.values()) == sum(run.rows_after.values()),
           "（两边求和相等 —— 这正是求和会藏掉的情况，按表给才看得见）")
    expect('FROM "a"' in " ".join(calls) and 'FROM "b"' in " ".join(calls),
           f"SQL 按表名查、表名带引号转义（实际 {calls}）")


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass
    if not shutil.which("node"):
        print("跳过：本机没有 node，跑不了 Node fixture")
        return 0
    for fn in (test_baseline_green_then_fault_red_is_reported,
               test_baseline_green_and_fault_green,
               test_baseline_red_makes_all_runs_unattributable,
               test_missing_aggregate_command_returns_setup_error,
               test_compound_script_is_run_whole,
               test_vitest_worker_inherits_patch,
               test_plan_section_errors_block_injection,
               test_patch_never_written_into_target_repo,
               test_residual_sql,
               test_python_lane_never_reports_false_green,
               test_rows_are_per_table_not_summed):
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
