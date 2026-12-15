#!/usr/bin/env python3
"""**GitHub Action 输入**的回归测试 —— 输入不进 shell 语法，只进数据。

**为什么有这条**（2026-12-15 安全审查 P2-2）：

GitHub 的表达式替换（`${{ inputs.x }}`）是**纯文本**替换，随后由 bash 解析。
原先 `action.yml` 里有两处**裸替换进 run 块**：

    REPO="$GITHUB_WORKSPACE/${{ inputs.repo-path }}"
    ... && [ "${{ inputs.strict }}" = "true" ]

`repo-path` 换成 `"; echo PWNED; #` ⇒ 渲染出来的脚本是：

    REPO="$GITHUB_WORKSPACE/"; echo PWNED; #"

⇒ **一条任意命令在 runner 上执行**。实测能跑出 `PWNED_INJECTION`。

`module` 与 `plan` 走的是 `env:` + `"$VAR"`（带引号）⇒ 已经是安全的；
缺的是 `repo-path` 与 `strict`。

**修法**：
1. **所有输入走 `env:` + 变量引用** —— 值只作为**数据**进 bash，不进语法；
2. 加一道**工作区边界检查**：`repo-path` 规范化后必须落在
   `$GITHUB_WORKSPACE` 里（比规范化后的路径，不比字符串前缀 ——
   `/ws/../outside` 的前缀是 `/ws/`，但它其实在工作区外）。

**这条要钉住**：
1. run 块里**没有裸的 `${{ inputs.* }}`**（全部走 env:）；
2. 注入串（`"; echo PWNED; #`）在渲染后**不产生新命令**；
3. 边界检查：工作区内的路径放行、逃出去的和不是目录的拒绝。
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


def expect(cond: bool, label: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        FAILURES.append(label)


def mkdtemp() -> Path:
    p = Path(tempfile.mkdtemp())
    TMPDIRS.append(str(p))
    return p


def run_blocks(text: str) -> list[str]:
    """action.yml / workflow 里 `run:` 块的内容。"""
    out: list[str] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        m = re.match(r"^(\s*)run:\s*\|\s*$", lines[i])
        if m:
            indent = len(m.group(1))
            j = i + 1
            buf: list[str] = []
            while j < len(lines):
                nxt = lines[j]
                if nxt.strip() and (len(nxt) - len(nxt.lstrip())) <= indent:
                    break
                buf.append(nxt)
                j += 1
            out.append("\n".join(buf))
            i = j
            continue
        i += 1
    return out


def main() -> int:
    action = (ROOT / "action.yml").read_text(encoding="utf-8")
    blocks = run_blocks(action)

    print("\nrun 块里没有裸的 `${{ inputs.* }}`")
    # `${{ inputs.x }}` 只允许出现在 env: 段与 if: 条件里 —— run 块里不行
    for bi, b in enumerate(blocks):
        hits = re.findall(r"\$\{\{\s*inputs\.[a-zA-Z-]+\s*\}\}", b)
        expect(not hits,
               f"run 块 #{bi} 里没有裸的 inputs 表达式（实际 {hits}）")

    print("\n所有输入都走 env:")
    for name in ("module", "plan", "repo-path", "strict"):
        expect(f"${{{{ inputs.{name} }}}}" in action,
               f"{name} 在 action.yml 里有声明")
    env_block = re.search(r"env:\n((?:  .*\n|\n)+)", action)
    expect(env_block is not None, "action.yml 里有 env: 段")
    if env_block:
        env_text = env_block.group(1)
        for name in ("module", "plan", "repo-path", "strict"):
            expect(f"ATTEST_{name.upper().replace('-', '_')}" in env_text
                   or f"ATTEST_{name.upper()}" in env_text,
                   f"{name} 走 env: 变量")

    print("\n注入串不产生新命令")
    # 模拟 GitHub 的文本替换：把 `${{ inputs.repo-path }}` 换成注入串
    inj = '"; echo PWNED_INJECTION; #'
    rendered = []
    for b in blocks:
        r = re.sub(r"\$\{\{\s*inputs\.repo-path\s*\}\}", inj, b)
        rendered.append(r)
    joined = "\n".join(rendered)
    # 注入串现在只会作为一个**变量值**出现（env: 里），run 块里不再有它
    expect("${{ inputs.repo-path }}" not in joined,
           "run 块里没有 repo-path 的裸表达式")
    expect('ATTEST_REPO_PATH' in joined, "run 块用 ATTEST_REPO_PATH 变量")

    print("\n工作区边界检查存在")
    expect("realpath" in joined, "run 块里有路径规范化")
    expect("WS_ABS" in joined and "REPO_ABS" in joined,
           "run 块里有规范化后的路径比对")
    expect("escapes the workspace" in joined,
           "越界时给出明确的错误信息")

    print("\n端到端：边界检查的行为")
    import subprocess
    ws = mkdtemp() / "ws"
    (ws / "sub" / "dir").mkdir(parents=True)
    script = mkdtemp() / "check.sh"
    # 从 action.yml 里抽出那段检查（保持与真实脚本同源）
    m = re.search(r'( *REPO_ABS=.*?exit 2\n *fi\n)', joined, re.S)
    check_src = m.group(1) if m else ""
    expect(bool(check_src), "抽得出边界检查那段")
    if check_src:
        # 整段**原样**跑（不加工）—— 加工过的版本与真实脚本不同源，
        # 测的就不是 action.yml 里真正跑的那段了。
        #
        # 末尾只接一行「放行」标记：跑到它 ⇒ 放行；中途 exit 2 ⇒ 拒绝。
        # （**不要**在这里再补一条「不是目录」的错误 —— 那段检查在
        # 抽出来的源码里已经有了，补一条反而会在放行时也执行。）
        script.write_text(
            "set +e\nset -uo pipefail\n"
            f'GITHUB_WORKSPACE="{ws}"\n'
            'ATTEST_REPO_PATH="$1"\n'
            'REPO="$GITHUB_WORKSPACE/$ATTEST_REPO_PATH"\n'
            + check_src
            + 'echo "ACCEPTED"\n',
            encoding="utf-8")

        def run(p: str) -> tuple[int, str]:
            r = subprocess.run(["bash", str(script), p],
                               capture_output=True, text=True)
            return r.returncode, (r.stdout + r.stderr).strip()

        # 退出码 0 = 放行（跑到了末尾的 ACCEPTED），2 = 拒绝
        code, out = run(".")
        expect(code == 0 and "ACCEPTED" in out, "工作区根放行")
        code, out = run("sub")
        expect(code == 0 and "ACCEPTED" in out, "工作区内的目录放行")
        code, out = run("sub/dir")
        expect(code == 0 and "ACCEPTED" in out, "工作区内的子目录放行")
        code, out = run("../outside")
        expect(code == 2 and "escapes the workspace" in out,
               "工作区外被拒")
        code, out = run("..")
        expect(code == 2 and "escapes the workspace" in out, "上一层被拒")
        code, out = run("sub/../../etc")
        expect(code == 2 and "escapes the workspace" in out, "逃出去的被拒")
        code, out = run(inj)
        expect(code == 2, "注入串不是目录 ⇒ 被拒")
        code, out = run("/etc")
        expect(code == 2, "绝对路径不是工作区内的目录 ⇒ 被拒")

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
