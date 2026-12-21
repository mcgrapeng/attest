#!/usr/bin/env python3
"""模块在测试文件里可能出现的名字 + Python 包目录识别。

`readiness` 曾写了一份 `_module_tokens` 和「这个测试文件提到这个
模块吗」（前者还把 src 布局的包目录识别重写了一遍，两边要人工保持对齐）⇒ 抽到
这里，两个模块共用同一实现。
"""
from __future__ import annotations

import re
from pathlib import Path


def python_package_dir(base: Path) -> Path | None:
    """src 布局里的包目录（src/<pkg>/__init__.py），或本身就是包的目录。

    `base` 是模块所在目录（`src` / `lib` / 包目录本身）。

    **子包要往上找顶层包**（Culprit 实测）：`app/infrastructure/auth` 自己
    没有 `__init__.py`（它是个子包），但顶层 `app/` 有 ⇒ `--cov=app`
    才是对的包名。之前只认 `base` 本身 ⇒ 报「没认出 Python 包目录」。
    """
    if base.name in ("src", "lib"):
        try:
            children = sorted(base.iterdir()) if base.is_dir() else []
        except OSError:  # 目录正被删/读不动 ⇒ 当作「没认出包」
            return None
        for child in children:
            if child.is_dir() and (child / "__init__.py").exists():
                return child
        return None
    # 往上找**最高层**的祖先包 —— `--cov=` 要的是能覆盖整个项目的那层。
    # 找最近的（`app/infrastructure`）会漏掉 `app/` 下的其它包 ⇒ 覆盖率偏低。
    # **`base` 自己有 `__init__.py` 时也要往上找** —— `base` 可能是子包
    # （`app/infrastructure/auth`），`--cov=auth` 只覆盖一个子包。
    try:
        cur = base.resolve()
        top: Path | None = None
        while True:
            if (cur / "__init__.py").exists():
                top = cur
            parent = cur.parent
            if parent == cur:
                break
            cur = parent
        if top is not None:
            return top
    except OSError:
        pass
    return None


def own_package_dir(base: Path) -> Path | None:
    """模块**自己**所在的那层包（往上找最近的、有 `__init__.py` 的祖先）。

    与 `python_package_dir`（找**顶层**包，给 `--cov=` 用）的区别：
    顶层包名太泛（`app`），拿它做「测试归属」会把提到该包的测试文件
    全算到这个模块头上（Culprit 实测）。这里要的是**自己的**那层
    （`app.infrastructure.auth` ⇒ `auth`）。

    **src 布局要往下找**：`base` 是 `src/` 时，包在**下面**（`src/pkg/`）——
    只往上找会返回 None，token 就只剩 `src`，测试文件里提的是 `pkg`
    ⇒ 归属不上（python-repo fixture 实测）。
    """
    try:
        cur = base.resolve()
        while True:
            if (cur / "__init__.py").exists():
                return cur
            parent = cur.parent
            if parent == cur:
                break
            cur = parent
    except OSError:
        return None
    # src/lib 布局：包在模块目录**下面**。
    if base.name in ("src", "lib"):
        try:
            children = sorted(base.iterdir()) if base.is_dir() else []
        except OSError:
            return None
        for child in children:
            if child.is_dir() and (child / "__init__.py").exists():
                return child
    return None


def module_tokens(module_rel: str, pkg_dir: Path | None) -> list[str]:
    """模块在测试文件里可能出现的名字（相对路径 / 目录名 / Python 包名，去重）。

    **只用模块自己的目录名**（`auth`），不用父目录名（`infrastructure`）——
    父目录名太泛：同层其它模块的测试也会命中它（Culprit 实测：
    `infrastructure` 让 `test_client_ip.py` 等别的模块的测试被算进来）。
    """
    toks: list[str] = []
    if module_rel and module_rel != ".":
        toks.append(module_rel)
        toks.append(Path(module_rel).name)
    if pkg_dir is not None:
        toks.append(pkg_dir.name)
    out: list[str] = []
    for t in toks:
        if t and t not in out:
            out.append(t)
    return out


def mentions_module(p: Path, tokens: list[str]) -> bool:
    """这个测试文件提到这个模块吗（路径片段或文件名）。

    `readiness` 的测试归属判定用的是同一把尺子 ⇒ 只有
    一份实现：改一边不改另一边，就会出现「自检查不出自己注入的缺陷」。
    """
    for tag in tokens:
        if tag and tag in p.name:
            return True
    if not tokens:
        return False
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    for tag in tokens:
        pat = r"(?<![A-Za-z0-9_.-])" + re.escape(tag) + r"(?![A-Za-z0-9_-])"
        if re.search(pat, text):
            return True
    return False
