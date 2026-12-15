#!/usr/bin/env python3
"""**审计行与实际执行一致**的回归测试。

**为什么有这条**（2026-12-15 安全审查 P3-1 / P3-2）：

**P3-2（审计行骗人）**：审计行印的是 `package.json` 里的**原串**，而真正
执行的是**拆分后的 argv**：

· 闸门 / 真后端车道（`run_gate`）：`A=1 B=2 runner args` ⇒ env 前缀被剥进
  env，剩下的是 argv；
· 对账 / 基线对拍：shlex 拆开后**去掉尾部**的通配与测试文件参数
  （`tsx scripts/reconcile.ts test/*.test.ts` ⇒ 只跑 `tsx scripts/reconcile.ts`）。

⇒ 「执行前可以先看它要干什么」这句话是假的 —— 你看到的不是会跑的那条。

**修法**：新增 `readiness.effective_argv` —— **一份实现**，审计行
（`_effective_cmd_text`）与三处真正的执行（`run_gate` / `run_reconciler` /
基线对拍）共用它。

**P3-1（报告是空的）**：Action 之前只 `| tee "$REPORT"` 收 **stdout**，
而 readiness 的错误信息走 **stderr** ⇒ 模块路径写错时（退出码 2）报告文件
是 **0 字节** ⇒ job summary 与 PR 评论都贴不出任何东西。实测过。

**修法**：`> "$REPORT" 2>&1` 收全部输出；仍为空时补一句说明。

**这条要钉住**：
1. 审计行印的 argv == 实际执行的 argv（两类脚本各测）；
2. env 覆盖单独列出来（它不进 argv 但确实影响子进程）；
3. action.yml 的采集段收 stderr，且报告为空时补说明。
"""
from __future__ import annotations

import re
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
ROOT = HERE.parent.parent.parent
FAILURES: list[str] = []
TMPDIRS: list[str] = []

sys.path.insert(0, str(HERE))
import readiness  # noqa: E402


def expect(cond: bool, label: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        FAILURES.append(label)


def mkdtemp() -> Path:
    p = Path(tempfile.mkdtemp())
    TMPDIRS.append(str(p))
    return p


def main() -> int:
    print("\neffective_argv：闸门类（env 前缀被剥进 env）")
    env, argv = readiness.effective_argv("MEMORY_ITEST=1 c8 node --test test/x.ts")
    expect(env == {"MEMORY_ITEST": "1"}, f"env 覆盖被认出来（{env}）")
    expect(argv == ["c8", "node", "--test", "test/x.ts"],
           f"argv 是剥掉 env 前缀后的（{argv}）")

    print("\neffective_argv：对账类（尾部通配被去掉）")
    env2, argv2 = readiness.effective_argv(
        "tsx scripts/reconcile.ts test/*.test.ts", strip_test_globs=True)
    expect(argv2 == ["tsx", "scripts/reconcile.ts"],
           f"尾部的测试文件参数被去掉（{argv2}）")
    env3, argv3 = readiness.effective_argv(
        "tsx scripts/reconcile.ts src/x.test.ts", strip_test_globs=True)
    expect(argv3 == ["tsx", "scripts/reconcile.ts"],
           f".test. 结尾的参数也被去掉（{argv3}）")

    print("\neffective_argv：没有 env 前缀时原样")
    _, argv4 = readiness.effective_argv("node --test")
    expect(argv4 == ["node", "--test"], f"（{argv4}）")

    print("\n审计行印的是**实际执行的 argv**")
    # 闸门类：env 前缀要单列（它不进 argv，但确实影响子进程）
    txt = readiness._effective_cmd_text(
        "MEMORY_ITEST=1 c8 node --test test/x.ts", strip_test_globs=False)
    expect("c8 node --test test/x.ts" in txt,
           f"闸门类印的是实际 argv（{txt}）")
    expect("MEMORY_ITEST=1" in txt,
           f"env 覆盖单独列出来了（{txt}）")
    # 对账类：尾部通配不应出现在审计行里
    txt2 = readiness._effective_cmd_text(
        "tsx scripts/reconcile.ts test/*.test.ts", strip_test_globs=True)
    expect("test/*.test.ts" not in txt2,
           f"对账类的尾部通配不在审计行里（{txt2}）")
    expect("tsx scripts/reconcile.ts" in txt2, f"（{txt2}）")

    print("\n审计行也要脱敏（命令串来自目标仓库的 package.json）")
    # 仓库可能把凭据写在 env 前缀里：`"test": "API_KEY=sk-live-… node --test"`
    # ⇒ 审计行会把它原样印进报告（发布审计的泄露矩阵抓到的）。
    secret = "sk-" + "live-AUDITLINEKEY0123456789"
    txt3 = readiness._effective_cmd_text(
        f"API_KEY={secret} node --test", strip_test_globs=False)
    expect(secret not in txt3, f"审计行里没有明文凭据（{txt3}）")
    expect("API_KEY=" in txt3, "env 的键名保留（那是诊断信息的一部分）")
    expect("<redacted:" in txt3, "值被脱敏")
    # 测试车道那条也一样
    lane = readiness._test_lane_desc
    expect(lane is not None, "_test_lane_desc 存在")

    print("\n审计行与执行路径共用同一份实现")
    src = (HERE / "readiness.py").read_text(encoding="utf-8")
    # 三处执行路径都要用 effective_argv，不能各写一份
    expect(src.count("effective_argv(") >= 4,
           f"effective_argv 被多处共用（{src.count('effective_argv(')} 处）")
    # 旧的 split_env_cmd 不该再被 run_gate 用（口径会漂）
    gate_body = src.split("def run_gate(")[1].split("def ", 1)[0]
    expect("effective_argv(" in gate_body,
           "run_gate 用的是共享实现")
    expect("split_env_cmd(" not in gate_body,
           "run_gate 不再自带一份拆分逻辑")

    print("\naction.yml：报告收 stderr，且空报告有兜底")
    action = (ROOT / "action.yml").read_text(encoding="utf-8")
    run_blocks = []
    lines = action.splitlines()
    i = 0
    while i < len(lines):
        m = re.match(r"^(\s*)run:\s*\|\s*$", lines[i])
        if m:
            indent = len(m.group(1))
            j = i + 1
            buf = []
            while j < len(lines):
                nxt = lines[j]
                if nxt.strip() and (len(nxt) - len(nxt.lstrip())) <= indent:
                    break
                buf.append(nxt)
                j += 1
            run_blocks.append("\n".join(buf))
            i = j
            continue
        i += 1
    attest_block = next((b for b in run_blocks if "readiness.py" in b), "")
    expect(bool(attest_block), "找得到执行 readiness 的那个 run 块")
    if attest_block:
        expect('> "$REPORT" 2>&1' in attest_block,
               "采集段把 stderr 也收进报告")
        # 只看**代码行** —— 注释里会提到旧的 tee 写法（那是解释，不是行为）
        code_lines = [ln for ln in attest_block.splitlines()
                      if not ln.strip().startswith("#")]
        code = "\n".join(code_lines)
        expect('| tee "$REPORT"' not in code,
               "不再是只收 stdout 的 tee 管道")
        expect('[ ! -s "$REPORT" ]' in code,
               "报告为空时有兜底说明")

    print("\n端到端：模块路径写错时报告不是空的")
    import subprocess
    tmp = mkdtemp()
    repo = tmp / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "package.json").write_text(
        '{"name":"r","scripts":{"test":"node --test"}}\n', encoding="utf-8")
    (repo / "src" / "a.ts").write_text("export const a = 1;\n", encoding="utf-8")
    report = tmp / "report.txt"
    with report.open("wb") as fh:
        proc = subprocess.run(
            [sys.executable, str(HERE / "readiness.py"), "nonexistent",
             "--repo", str(repo)],
            stdout=fh, stderr=subprocess.STDOUT)
    expect(proc.returncode == 2, f"退出码 2（实际 {proc.returncode}）")
    text = report.read_text(encoding="utf-8")
    expect(bool(text.strip()), "报告不是空的")
    expect("模块不存在" in text, f"报告里有错误信息（{text.strip()[:60]!r}）")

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
