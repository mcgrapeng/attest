#!/usr/bin/env python3
"""**围栏代码块**的回归测试 —— 报告内容不能打破围栏。

**为什么有这条**（2026-12-15 安全审查 P1-3）：

报告里带的是**目标仓库自己的内容**（测试失败文本、源码片段、报错详情），
目标仓库完全可以在自己的测试里写一段含 ``` 的文本（实测：断言消息里带
``` 就会进报告）。GitHub Action 用 ``` 包裹报告时，**围栏被提前闭合**：

    ```                       ← 外层围栏
    · a.test.ts: fails | expected 99 got ```FENCE_INJECTED```
    ```                       ← 报告里那个，提前闭合了

两重后果：**渲染破坏**（后半份报告失去代码块格式）与**内容注入**
（目标仓库能往 PR 评论里注入任意 markdown —— 伪造的「✓ 测试全绿」段落、
钓鱼链接、@ 提及）。

**修法**：围栏长度按**报告里最长的一段连续反引号**算（比它多一个，
至少 3 个）—— CommonMark 的规则就是围栏要比内容里任何反引号串都长。

**这条要钉住**：
1. 围栏长度随内容变（内容里有 3 个反引号 ⇒ 围栏 4 个）；
2. 渲染结果里围栏**成对**（首尾相同、长度比内容里最长的反引号串长）；
3. action.yml 的两处（job summary 的 bash 与 PR 评论的 node）**口径一致**
   —— 各写一份必然漂。
"""
from __future__ import annotations

import re
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
FAILURES: list[str] = []
TMPDIRS: list[str] = []

sys.path.insert(0, str(HERE))
import fence  # noqa: E402


def expect(cond: bool, label: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        FAILURES.append(label)


def mkdtemp() -> Path:
    p = Path(tempfile.mkdtemp())
    TMPDIRS.append(str(p))
    return p


def main() -> int:
    print("\n围栏长度随内容变")
    expect(fence.longest_backtick_run("没有反引号") == 0, "没有反引号 ⇒ 0")
    expect(fence.longest_backtick_run("a ``` b") == 3, "三个反引号 ⇒ 3")
    expect(fence.longest_backtick_run("a ````` b") == 5, "五个反引号 ⇒ 5")
    expect(fence.fence_for("没有反引号") == "```", "默认三个反引号")
    expect(fence.fence_for("a ``` b") == "````", "内容里三个 ⇒ 围栏四个")
    expect(fence.fence_for("a ````` b") == "``````", "内容里五个 ⇒ 围栏六个")

    print("\n渲染结果：围栏成对，且比内容里最长的反引号串长")
    attack = ("交付就绪度分析\n"
              "  · a.test.ts: fails | expected 99 got ```FENCE_INJECTED```\n"
              "  · 后面半份报告\n")
    out = fence.render(attack)
    lines = out.splitlines()
    expect(lines[0] == lines[-1], "首尾围栏相同")
    expect(len(lines[0]) > fence.longest_backtick_run(attack),
           "围栏比内容里最长的反引号串长")
    # 关键：内容里的那段 ``` 必须在**两个围栏之间**，不能在围栏之外
    body = "\n".join(lines[1:-1])
    expect("```FENCE_INJECTED```" in body, "攻击内容仍在块内")

    print("\nCommonMark：块内不得有与围栏等长的反引号串")
    # 扫一遍 —— 块内若出现与围栏同长的串，那段会把围栏闭合
    inner = lines[1:-1]
    bad = [ln for ln in inner if fence.longest_backtick_run(ln) >= len(lines[0])]
    expect(not bad, f"块内没有等长反引号串（实际 {bad}）")

    print("\naction.yml：两处口径一致")
    action = (HERE.parent.parent.parent / "action.yml").read_text(encoding="utf-8")
    expect("fence.py" in action, "job summary 那步调 fence.py")
    expect("const longest" in action and "Math.max(3, longest + 1)" in action,
           "PR 评论那步的 node 逻辑与 fence.py 同口径")
    # 固定三个反引号的旧写法不能还在
    expect("echo '```'" not in action, "job summary 不再用固定围栏")
    expect("const body = `${marker}\\n### attest\\n\\n\\`\\`\\`\\n" not in action,
           "PR 评论不再用固定围栏")

    print("\n端到端：真实报告里的围栏不被打破")
    tmp = mkdtemp()
    report = tmp / "report.txt"
    report.write_text(attack, encoding="utf-8")
    import subprocess
    # **只走 stdout**（2026-12-20）：fence.py 原来的 `-o` 写文件口被删了 ——
    # 生产代码的写盘出口应当是零。GitHub Action 那边也是用 stdout 重定向。
    p = subprocess.run([sys.executable, str(HERE / "fence.py"), str(report)],
                       capture_output=True, text=True)
    expect(p.returncode == 0, f"fence.py 跑成功（{p.stderr.strip()}）")
    text = p.stdout
    rl = text.splitlines()
    expect(rl[0] == rl[-1] == "````", "首尾都是四个反引号")
    expect(text.count("````") == 2, "四个反引号只出现两次（首尾）")
    # 内容里那三个反引号仍在块内
    expect("```FENCE_INJECTED```" in "\n".join(rl[1:-1]),
           "攻击内容在块内")
    expect("--out" not in (HERE / "fence.py").read_text(encoding="utf-8"),
           "fence.py 没有写文件的口子")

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
