#!/usr/bin/env python3
"""回归测试：install.py / install.sh —— 装与卸。

install.py 是**跨平台**的安装实现（install.sh 只是它的一层薄壳），
所以这两条路径都得守住。

    python3 scripts/test_install.py
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
# skill 在 skills/attest/ 下，仓库根再往上两级
ROOT = HERE.parents[2]
SKILL_DIR = ROOT / "skills" / "attest"
INSTALL = ROOT / "install.py"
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


def run(home: Path, *args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "HOME": str(home)}
    return subprocess.run([sys.executable, str(INSTALL), *args],
                          capture_output=True, text=True, encoding="utf-8",
                          env=env)


def links(home: Path) -> list[Path]:
    return [home / ".agents" / "skills" / "attest",
            home / ".claude" / "skills" / "attest",
            home / ".codex" / "skills" / "attest",
            home / ".config" / "opencode" / "skills" / "attest"]


def command_dirs(home: Path) -> list[Path]:
    """斜杠命令装到哪几个目录（与 install.py 的 COMMAND_DIRS 同一条）。"""
    return [home / ".claude" / "commands",
            home / ".codex" / "prompts",
            home / ".config" / "opencode" / "command",
            home / ".pi" / "agent" / "prompts"]


def command_sources() -> list[Path]:
    return sorted((SKILL_DIR / "commands").glob("attest-*.md"))


def test_install_and_uninstall() -> None:
    print("\n安装：四条软链 + 自检")
    home = mkdtemp()
    r = run(home)
    expect(r.returncode == 0, f"退出码 0（实际 {r.returncode}）")
    expect("自检通过" in r.stdout, "装完做了自检")
    for p in links(home):
        expect(p.is_symlink(), f"{p.relative_to(home)} 是软链")
    primary = home / ".agents" / "skills" / "attest"
    expect(primary.resolve() == SKILL_DIR.resolve(),
           "稳定入口指向仓库里的 skill 目录")
    for p in links(home)[1:]:
        expect(p.resolve() == primary.resolve(),
               f"{p.relative_to(home)} 指向稳定入口")

    print("\n重复安装：幂等")
    r2 = run(home)
    expect(r2.returncode == 0, "第二次装也成功")
    for p in links(home):
        expect(p.is_symlink(), f"{p.relative_to(home)} 仍是软链")

    print("\n真实目录不被删")
    home2 = mkdtemp()
    real = home2 / ".claude" / "skills" / "attest"
    real.mkdir(parents=True)
    (real / "keep.txt").write_text("用户数据\n", encoding="utf-8")
    r3 = run(home2)
    expect(r3.returncode != 0, "有真实目录时退出码非 0（报告了问题）")
    expect("不是软链" in r3.stderr or "不是软链" in r3.stdout,
           "说明了为什么不删")
    expect((real / "keep.txt").is_file(), "用户的真实目录内容还在")

    print("\n斜杠命令：装到各 agent 的命令目录")
    cmds = command_sources()
    expect(bool(cmds), f"skill 里有命令文件（实际 {len(cmds)} 个）")
    home3 = mkdtemp()
    r5 = run(home3)
    expect(r5.returncode == 0, "装命令那步不报错")
    for d in command_dirs(home3):
        for c in cmds:
            p = d / c.name
            expect(p.is_symlink(), f"{p.relative_to(home3)} 是软链")
            expect(p.resolve() == c.resolve(),
                   f"{p.relative_to(home3)} 指向 skill 里的命令源")
    # 命令文件的 frontmatter 要有 name 与 description（缺了就没有命令名/补全）
    for c in cmds:
        text = c.read_text(encoding="utf-8")
        expect(text.startswith("---"), f"{c.name} 有 frontmatter")
        expect(f"name: {c.stem}" in text, f"{c.name} 的 name 与文件名一致")
        expect("description:" in text, f"{c.name} 有 description")

    print("\n斜杠命令：重复安装幂等（不重复报「覆盖已有软链」）")
    r6 = run(home3)
    expect(r6.returncode == 0, "第二次装命令也成功")
    for d in command_dirs(home3):
        for c in cmds:
            expect((d / c.name).is_symlink(),
                   f"{(d / c.name).relative_to(home3)} 仍是软链")

    print("\n斜杠命令：别人的真实文件不被删")
    home4 = mkdtemp()
    real_cmd = home4 / ".claude" / "commands" / "attest-check.md"
    real_cmd.parent.mkdir(parents=True, exist_ok=True)
    real_cmd.write_text("用户自己的内容\n", encoding="utf-8")
    r7 = run(home4)
    expect(r7.returncode != 0, "有真实文件时退出码非 0（报告了问题）")
    expect(real_cmd.read_text(encoding="utf-8") == "用户自己的内容\n",
           "用户的真实文件没被动")

    print("\n卸载：只删指向本 skill 的命令软链")
    r8 = run(home3, "--uninstall")
    expect(r8.returncode == 0, "卸载退出码 0")
    for d in command_dirs(home3):
        for c in cmds:
            p = d / c.name
            expect(not p.exists() and not p.is_symlink(),
                   f"{p.relative_to(home3)} 已删")
    # 别人的文件不动
    expect(real_cmd.is_file(), "用户的真实命令文件还在")

    print("\n卸载：只删软链")
    r4 = run(home, "--uninstall")
    expect(r4.returncode == 0, "卸载退出码 0")
    for p in links(home):
        expect(not p.exists() and not p.is_symlink(),
               f"{p.relative_to(home)} 已删")
    expect(ROOT.is_dir(), "仓库本身没被动过")


def test_shell_wrapper_is_thin() -> None:
    print("\ninstall.sh / uninstall.sh 只是 install.py 的薄壳")
    for name in ("install.sh", "uninstall.sh"):
        p = ROOT / name
        expect(p.is_file(), f"{name} 存在")
        text = p.read_text(encoding="utf-8")
        expect("install.py" in text, f"{name} 指向 install.py")
        expect("ln -s" not in text, f"{name} 里没有自己那套软链逻辑")
    # 薄壳要真的能跑
    home = mkdtemp()
    proc = subprocess.run(["bash", str(ROOT / "install.sh")],
                          capture_output=True, text=True, encoding="utf-8",
                          env={**os.environ, "HOME": str(home)})
    expect(proc.returncode == 0, "bash install.sh 能跑通")
    expect((home / ".agents" / "skills" / "attest").is_symlink(),
           "薄壳装出了软链")


def test_skill_md_links_resolve_inside_the_package() -> None:
    """skill 里的相对链接必须在**打出的包里**能解析。

    SKILL.md 引用 references/cross-store-reconciliation.md，而那个文件原先在仓库
    根、不进包 ⇒ 装成独立 skill 的用户点那个链接是断的。打包时只带
    skills/attest/** ⇒ 包内的相对链接必须自洽。
    """
    print("\nskill 包内的相对链接都能解析")
    import zipfile
    out = mkdtemp()
    proc = subprocess.run([sys.executable, str(ROOT / "package.py"),
                           "--out", str(out)],
                          capture_output=True, text=True, cwd=str(ROOT))
    expect(proc.returncode == 0, "package.py 能打出包")
    zips = list(out.glob("*.skill"))
    expect(bool(zips), "打出了 .skill")
    if not zips:
        return
    names = set(zipfile.ZipFile(zips[0]).namelist())
    broken = []
    for md in sorted(SKILL_DIR.rglob("*.md")):
        text = md.read_text(encoding="utf-8")
        for link in sorted(set(re.findall(r"\]\(([^)#h][^)]*)\)", text))):
            if link.startswith(("http", "#")):
                continue
            target = (md.parent / link).resolve()
            try:
                rel = str(target.relative_to(SKILL_DIR))
            except ValueError:
                broken.append(f"{md.name} → {link}（指向 skill 包外）")
                continue
            if "attest/" + rel not in names:
                broken.append(f"{md.name} → {link}（包内没有）")
    expect(not broken, f"包内没有断链（断的：{broken[:5]}）")


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass
    test_install_and_uninstall()
    test_shell_wrapper_is_thin()
    test_skill_md_links_resolve_inside_the_package()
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
