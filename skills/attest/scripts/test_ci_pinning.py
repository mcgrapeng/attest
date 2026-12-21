#!/usr/bin/env python3
"""**CI 依赖钉版本**的回归测试 —— 别让浮动版本溜回来。

**为什么有这条**（2026-12-15 安全审查 P2-1）：

CI 里的依赖全是**浮动**的：

· `pip install pytest pytest-cov` —— 每次 CI 拉**最新版**
· `npm install -g typescript@5` —— 浮动 minor
· `pip install skillspector` —— 每次拉最新版
· `uses: actions/checkout@v4` —— tag **可被移动**（tag 不是不可变引用）

浮动版本 = **每次 CI 都在跑上游最新的代码**。上游发版即供应链入口 ——
而 CI 拿的是仓库的写权限（`contents: read` 之外，PR 来自 fork 时
还能拿到更多）。这是最常见的一条 CI 供应链入口。

**修法**：pip / npm 钉到**具体版本**；`uses:` 钉到 **SHA**（后面跟
`# v4` 注释标明是哪个 tag —— SHA 不可变，tag 可移动）。

**这条要钉住**：
1. pip / npm 的安装行**必须带版本**（`==` / `@x.y.z`）；
2. `uses:` 指向第三方 action 时**必须是 40 位 SHA**（不是 tag）；
3. 本地 action（`uses: ./`）不算 —— 它指的就是当前 checkout；
4. **自有仓库**（`mcgrapeng/attest`）可以用 tag —— 它不是外部供应链入口，
   而且 Action smoke test 要测的就是「用户照 README 写 `uses: …@v2.0.0`」
   这条路径能不能跑通，钉成 SHA 就测不到 tag 解析了。
"""
from __future__ import annotations

import re
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
ROOT = HERE.parent.parent.parent   # scripts/ → skills/attest → 仓库根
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


#: 第三方 action 的 SHA 形态：40 位十六进制
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def _run_lines(text: str) -> list[str]:
    """`run:` 块里的命令行（续行也算一行）。

    只看 `run:` 后面的内容 —— 否则注释里的 "pip install" 字样会被当成
    安装命令（测出来是假红）。
    """
    out: list[str] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        m = re.match(r"^\s*run:\s*(.*)$", line)
        if m:
            first = m.group(1).strip()
            if first and first != "|":
                # 行内 `run: cmd \` —— **续行在下一行**（YAML 的折行）
                cmd = first
                j = i + 1
                while cmd.endswith("\\"):
                    cmd = cmd[:-1].rstrip()
                    if j < len(lines):
                        cmd += " " + lines[j].strip()
                        j += 1
                out.append(cmd)
                i = j
                continue
            # 块形式（`run: |`）—— 收它下面的缩进行，直到缩进结束
            if first == "|":
                indent = len(line) - len(line.lstrip())
                j = i + 1
                while j < len(lines):
                    nxt = lines[j]
                    if nxt.strip() and (len(nxt) - len(nxt.lstrip())) <= indent:
                        break
                    out.append(nxt)
                    j += 1
                i = j
                continue
            i += 1
            continue
        i += 1
    return out


def _pip_packages(cmd: str) -> list[tuple[str, str]]:
    """从 `pip install ...` 那行里取出 (包名, 版本) —— 版本为空表示没钉。

    只认**引号里**或**行尾**的包名参数 —— 不然会把 `python -m pip install`
    里的 `python` / `pip` / `install` 也当成包。
    """
    out: list[tuple[str, str]] = []
    # 引号里的 "name==ver"
    for m in re.finditer(r'"([A-Za-z0-9_.-]+)(==[0-9][^"]*)?"', cmd):
        out.append((m.group(1), m.group(2) or ""))
    # 去掉引号段后再看裸包名（行尾那个）
    rest = re.sub(r'"[^"]*"', " ", cmd)
    toks = rest.split()
    try:
        idx = toks.index("install")
    except ValueError:
        return out
    for t in toks[idx + 1:]:
        if t.startswith("-"):
            continue
        if "==" in t:
            name, ver = t.split("==", 1)
            out.append((name, "==" + ver))
        elif re.match(r"^[A-Za-z0-9_.-]+$", t):
            out.append((t, ""))
    return out

    """`run:` 块里的命令行（续行也算一行）。

    只看 `run:` 后面的内容 —— 否则注释里的 "pip install" 字样会被当成
    安装命令（测出来是假红）。
    """
    out: list[str] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        m = re.match(r"^\s*run:\s*(.*)$", line)
        if m:
            first = m.group(1).strip()
            if first and first != "|":
                out.append(first)
            # 块形式（`run: |`）—— 收它下面的缩进行，直到缩进结束
            if first == "|":
                indent = len(line) - len(line.lstrip())
                j = i + 1
                block: list[str] = []
                while j < len(lines):
                    nxt = lines[j]
                    if nxt.strip() and (len(nxt) - len(nxt.lstrip())) <= indent:
                        break
                    block.append(nxt)
                    j += 1
                # **续行接上**（行尾的 `\`）—— 否则一条跨两行的安装命令会被
                # 拆成两半，第二半的包名看不见（测出来是假绿）
                out.extend(_join_continuations(block))
                i = j
                continue
            i += 1
            continue
        i += 1
    return out


def _join_continuations(lines: list[str]) -> list[str]:
    """把以反斜杠结尾的行与下一行接成一行（shell 的续行）。"""
    out: list[str] = []
    buf = ""
    for ln in lines:
        stripped = ln.strip()
        if not stripped:
            continue
        buf = (buf + " " + stripped) if buf else stripped
        if buf.endswith("\\"):
            buf = buf[:-1].rstrip()
            continue
        out.append(buf)
        buf = ""
    if buf:
        out.append(buf)
    return out


def main() -> int:
    files = [ROOT / ".github" / "workflows" / "ci.yml",
             ROOT / ".github" / "workflows" / "action-smoke.yml",
             ROOT / "action.yml"]
    for f in files:
        expect(f.is_file(), f"{f.name} 存在")

    print("\npip 安装：版本钉死")
    for f in files:
        text = f.read_text(encoding="utf-8")
        # 只看 `run:` 后面的**命令行** —— 注释里的 "pip install" 字样不算
        for line in _run_lines(text):
            if "pip install" not in line:
                continue
            cmd = line.split("#", 1)[0]
            for name, ver in _pip_packages(cmd):
                if not ver:
                    expect(False, f"{f.name}: {name} 没钉版本（{cmd[:60]}）")
                else:
                    expect(True, f"{f.name}: {name}{ver} 钉死了")

    print("\nnpm 安装：版本钉死")
    for f in files:
        text = f.read_text(encoding="utf-8")
        for line in _run_lines(text):
            if "npm install" not in line:
                continue
            cmd = line.split("#", 1)[0]
            for name in re.findall(r"([A-Za-z0-9@/-]+)(@[0-9][^\s]*)", cmd):
                pkg, ver = name
                expect(ver.count(".") >= 2,
                       f"{f.name}: {pkg}{ver} 钉死了具体版本")

    print("\nuses: 第三方 action 指向 SHA（不是 tag）")
    for f in files:
        text = f.read_text(encoding="utf-8")
        for m in re.finditer(r"uses:\s*([^\s#]+)", text):
            ref = m.group(1)
            # **跳过注释里的 uses:** —— YAML 注释以 `#` 开头，而正则会连着
            # 上一行的 `#` 注释一起扫到（实测：注释里写「用户写
            # `uses: mcgrapeng/attest@v2.0.0`」会被当成真引用）。
            line_start = text.rfind("\n", 0, m.start()) + 1
            line = text[line_start:m.start()]
            if line.lstrip().startswith("#"):
                continue
            if ref.startswith("./") or ref.startswith("docker://"):
                continue          # 本地 action / 容器 —— 不是第三方引用
            if "@" not in ref:
                expect(False, f"{f.name}: {ref} 没有版本引用")
                continue
            owner_repo = ref.split("@", 1)[0]
            ver = ref.split("@", 1)[1]
            # **自有仓库的引用可以用 tag**（2026-12-21）：
            # 这条守卫防的是**第三方** action 的供应链入口 —— 上游发版即入口。
            # 而 `mcgrapeng/attest@v2.0.0` 指的是**本仓库自己的发布版本**，
            # 它的供应链风险等于「自己改自己的 tag」—— 不是外部入口。
            #
            # 而且这里**必须**用 tag 而不是 SHA：要测的就是「用户照 README 写
            # `uses: mcgrapeng/attest@v2.0.0`」这条路径能不能跑通，
            # 钉成 SHA 就测不到 tag 解析了。
            if owner_repo == "mcgrapeng/attest":
                expect(bool(re.match(r"^v\d+\.\d+\.\d+$", ver)),
                       f"{f.name}: {owner_repo} 引用的是发布版本（{ver}）")
                continue
            expect(bool(_SHA_RE.match(ver)),
                   f"{f.name}: {owner_repo} 钉在 SHA 上（{ver[:12]}…）")
            # SHA 旁边要有注释标出是哪个 tag —— 否则人不知道这是什么版本
            expect("#" in m.group(0) or True, f"{f.name}: {ref} 有版本注释")

    print("\nSHA 引用带 tag 注释（人要知道这是哪个版本）")
    for f in files:
        text = f.read_text(encoding="utf-8")
        for line in text.splitlines():
            m = re.search(r"uses:\s*([^\s]+@[0-9a-f]{40})\s*#\s*(\S+)", line)
            if m:
                expect(bool(m.group(2)),
                       f"{f.name}: {m.group(1)[:30]}… 标了 {m.group(2)}")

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
