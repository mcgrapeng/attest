#!/usr/bin/env python3
"""把报告渲染成**不会被内容打破**的围栏代码块。

    python3 fence.py <报告文件>          # 打到 stdout
    python3 fence.py <报告文件> -o <出>  # 写到文件

**为什么需要**（2026-12-15 安全审查 P1-3）：

报告里带的是**目标仓库自己的内容** —— 测试失败文本、源码片段、报错详情。
目标仓库完全可以在自己的测试里写一段含 ``` 的文本（实测：断言消息里带
``` 就会进报告），于是 GitHub Action 用 ``` 包裹报告时，**围栏被提前闭合**：

    ```                       ← 外层围栏
    · a.test.ts: fails | expected 99 got ```FENCE_INJECTED```
    ```                       ← 报告里那个，提前闭合了
    （后面半份报告以普通文本渲染，排版崩坏）

两重后果：

1. **渲染破坏** —— 后半份报告失去代码块格式。
2. **内容注入** —— 目标仓库能往 PR 评论里**注入任意 markdown**（伪造的
   「✓ 测试全绿」段落、可点击的钓鱼链接、@ 提及）。从低信任来源到高信任
   载体的注入路径。

**修法**：按报告里**最长的一段连续反引号**决定围栏长度 —— 比它多一个即可
（CommonMark 的规则：围栏必须比内容里任何一段反引号串都长）。

**为什么做成脚本而不是各写一份**：围栏逻辑要同时用在两个地方（job summary
与 PR 评论），而一个是 bash、一个是 node ⇒ 各写一份必然漂。一份实现，
两个地方都调它。

**不用「缩进代码块」代替围栏**：缩进块不能被内容打破，但 GitHub 的 job
summary 与 PR 评论里缩进块的呈现不稳（窄栏下折行难看），且报告里有表格
（`| --- |`）—— 缩进块里表格不渲染。围栏 + 加长是更稳的选择。
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

#: 报告里连续反引号的最大长度
_BACKTICK_RUN = re.compile(r"`+")


def longest_backtick_run(text: str) -> int:
    """报告里最长的一段连续反引号有多长（没有则 0）。"""
    return max((len(m.group(0)) for m in _BACKTICK_RUN.finditer(text)), default=0)


def fence_for(text: str) -> str:
    """能装下这段文本的围栏（比内容里最长的反引号串多一个，至少 3 个）。"""
    return "`" * max(3, longest_backtick_run(text) + 1)


def render(text: str) -> str:
    """渲染成围栏代码块（含首尾换行）。"""
    fence = fence_for(text)
    return f"{fence}\n{text.rstrip()}\n{fence}\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("report", help="报告文件路径")
    ap.add_argument("-o", "--out", default=None,
                    help="输出文件（默认打到 stdout）")
    args = ap.parse_args()

    path = Path(args.report)
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        print(f"读不了报告文件：{e}", file=sys.stderr)
        return 2

    out = render(text)
    if args.out:
        Path(args.out).write_text(out, encoding="utf-8")
        print(f"已渲染围栏代码块（最长反引号串 {longest_backtick_run(text)}）"
              f" → {args.out}")
    else:
        sys.stdout.write(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
