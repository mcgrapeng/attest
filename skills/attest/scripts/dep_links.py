"""把依赖目录**软链**进副本（不复制体积）。

不带依赖 ⇒ 副本里跑不动测试 ⇒ 那一条判据就"没法测"（反向验证只能证明静态
判据抓得住东西）。软链（不是复制）既能跑真测试，又不花时间与磁盘。

两处用得上：`mutation_check.py`（还要软链工作区根的依赖）与 `selfcheck.py`
（多一个 Rust 的 `target/`）。抽到这里是为了**只有一份实现** —— 各写一份时
Tier 2 的去重扫描判过是重复（连 docstring 都近乎逐字相同）。

**还住着 `safe_write_text`** —— 副本里写文件的**唯一**入口。
理由（2026-12-15 安全审查 P1-2）：写副本里的软链会**写穿**到软链指向的
原件（可能是仓库外的文件）—— 那直接违反「不改你的仓库」这条承诺。
两道防线：
1. 副本复制时**解引用**软链（`copytree(symlinks=False)`）；
2. 写之前再查一次是不是软链（兵底：万一复制那步被改回去）。
"""
from __future__ import annotations

from pathlib import Path

#: 默认要软链的依赖目录（Node / Python）。
DEFAULT_DEP_DIRS = ("node_modules", ".venv", "venv")


def safe_write_text(path: Path, text: str, *, encoding: str = "utf-8") -> bool:
    """往副本里的文件写内容 —— **拒绝写软链**。

    返回 True 表示写成功；False 表示拒绝（path 是软链）。

    为什么：软链的 `write_text` 会顺着链接写到**原始文件**。
    副本里的软链指向仓库外时，那次写入改的是用户仓库外的文件
    （实测：`mutation_check` 的副本里有个软链 → 仓库外的 .ts 文件，
    写回变异内容时那个文件的内容被改了）。
    """
    if path.is_symlink():
        return False
    path.write_text(text, encoding=encoding)
    return True


def link_deps(repo: Path, dst: Path, *, extra_roots: tuple[str, ...] = (),
              names: tuple[str, ...] = DEFAULT_DEP_DIRS) -> list[str]:
    """把依赖目录软链进副本，返回相对 dst 的路径列表。

    extra_roots：除仓库根之外还要软链的子目录（工作区根），相对 `repo`。
    names：要软链的依赖目录名。
    """
    roots: list[tuple[Path, Path]] = [(repo, dst)]
    for rel in extra_roots:
        roots.append((repo / rel, dst / rel))
    linked: list[str] = []
    for src_root, dst_root in roots:
        for name in names:
            s = src_root / name
            d = dst_root / name
            if not s.is_dir() or d.exists() or d.is_symlink():
                continue
            try:
                d.symlink_to(s, target_is_directory=True)
                linked.append(str(d.relative_to(dst)))
            except OSError:
                pass
    return linked
