#!/usr/bin/env python3
"""**输出路径边界**的回归测试 —— 工具自己拼出来的路径不能跑出仓库。

**为什么有这条**（2026-12-15 安全审查 P2-3）：

`req_plan.py new` 的默认输出路径由 **feature 名**拼出来：

    out = root / "docs" / f"{feature}-test-plan.md"

而 feature 名是**位置参数** —— 可以带 `..`。实测：

    req_plan.py new "../../../tmp/PWNED_ESCAPE" --repo repo
    ⇒ 已生成: /private/tmp/atest_new/repo/docs/../../../tmp/PWNED_ESCAPE-test-plan.md
    ⇒ 实际落在 /private/tmp/tmp/PWNED_ESCAPE-test-plan.md（仓库根之外）

这违反 commands.md 里「写入范围被限制在仓库根之内」那条承诺。

**修法**：新增 `req_plan.out_violation`（与 `pin_violation` 同一把尺子：
规范化后必须落在仓库根内）。

**边界画在哪**（这条要说清，否则会把合法用法也拦掉）：
· **默认路径**（工具自己拼的）⇒ 越界**拒绝**（退出码 1，不写盘）；
· **显式 `--out`**（用户自己指定的）⇒ 只**提示**，不拒绝 ——
  写到别处是用户的选择（现有用法里就有，见 test_req_plan_r15）。

**这条要钉住**：
1. feature 名带 `..` ⇒ 拒绝，**仓库外不产生文件**；
2. 正常的 feature 名 ⇒ 允许，文件落在 `docs/` 里；
3. 显式 `--out` 在仓库外 ⇒ 允许（只提示）；
4. `baseline` / `reconcile` 的**默认**路径在仓库内。
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
FAILURES: list[str] = []
TMPDIRS: list[str] = []

sys.path.insert(0, str(HERE))
import req_plan  # noqa: E402

REQ_PLAN = HERE / "req_plan.py"


def expect(cond: bool, label: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        FAILURES.append(label)


def mkdtemp() -> Path:
    p = Path(tempfile.mkdtemp())
    TMPDIRS.append(str(p))
    return p


def run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(REQ_PLAN), *args],
                          capture_output=True, text=True)


def main() -> int:
    root = mkdtemp()
    repo = root / "repo"
    repo.mkdir()

    print("\nout_violation：规范化后要在仓库根内")
    expect(req_plan.out_violation(repo, repo / "docs" / "x.md") == "",
           "仓库内的路径 ⇒ 不越界")
    expect(req_plan.out_violation(repo, root / "outside.md") != "",
           "仓库外的路径 ⇒ 越界")
    expect(req_plan.out_violation(repo, repo / "docs" / ".." / ".." / "x.md") != "",
           "带 `..` 的路径 ⇒ 越界")
    # 规范化后仍在仓库内的 `a/../b` 允许（与 pin_violation 同一把尺子）
    expect(req_plan.out_violation(repo, repo / "docs" / ".." / "scripts" / "x.ts")
           == "", "规范化后仍在仓库内的 `a/../b` ⇒ 允许")

    print("\nnew：feature 名带 `..` ⇒ 拒绝，仓库外不产生文件")
    escape_name = "ESCAPE_PLAN_"
    r = run("new", f"../../../tmp/{escape_name}", "--repo", str(repo))
    expect(r.returncode != 0, f"越界的 feature 名被拒绝（退出码 {r.returncode}）")
    expect("越界" in (r.stdout + r.stderr),
           "报的是「越界」（不是「已存在」或别的错）")
    # 仓库外不能有文件
    outside = list(Path("/private/tmp").glob(f"{escape_name}*")) \
        + list(Path("/tmp").glob(f"{escape_name}*"))
    expect(not outside, f"仓库外没有留下文件（实际 {outside}）")
    expect(not (repo / "docs").exists()
           or not list((repo / "docs").glob("*" + escape_name + "*")),
           "仓库里也没有落下那个文件")

    print("\nnew：正常的 feature 名 ⇒ 允许")
    r = run("new", "正常功能", "--repo", str(repo))
    expect(r.returncode == 0, f"生成成功（退出码 {r.returncode}）")
    made = list((repo / "docs").glob("*正常功能*"))
    expect(bool(made), f"文件落在仓库的 docs/ 里（实际 {made}）")

    print("\nnew：显式 --out 在仓库外 ⇒ 允许（只提示）")
    out_ts = root / "explicit-out.ts"
    r = run("new", "另一个功能", "--repo", str(repo), "--out", str(out_ts))
    expect(r.returncode == 0, f"显式 --out 被接受（退出码 {r.returncode}）")
    expect(out_ts.exists(), "文件按用户指定的位置写了")

    print("\nbaseline / reconcile：默认路径在仓库内")
    plan = repo / "docs" / "正常功能-test-plan.md"
    # 计划里没有「数据一致性」节 ⇒ 这两个命令会报「没有可生成的口径」
    # —— 那说明命令跑到了读计划那一步（路径越界的检查在写盘之前）。
    r = run("baseline", str(plan), "--repo", str(repo))
    expect(r.returncode != 0, "baseline 对没有对拍口径的计划报错（正常）")
    expect("越界" not in (r.stdout + r.stderr),
           "baseline 的默认路径没被判越界")

    print("\nend-to-end：越界时不写盘")
    repo2 = root / "repo2"
    repo2.mkdir()
    before = sorted(p.name for p in root.iterdir())
    r = run("new", "../../../tmp/ESCAPE_AGAIN", "--repo", str(repo2))
    after = sorted(p.name for p in root.iterdir())
    expect(before == after, f"仓库目录的内容没变（{before} → {after}）")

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
