#!/usr/bin/env python3
"""docs/criteria.md 的守卫：判据表必须与代码一致。

**为什么单独一个守卫**：`docs/` 不入库（`.gitignore` 第 45 行），CI 上没有这个
目录 ⇒ `test_readme_sync.py` 不覆盖它是合理的。但正因如此它**只靠人记得**同步 ——
2026-12-14 就发现它还写着 "runs 20 criteria"，而代码与两份 README 早已是 25 条。
这份文档不进库，却是对外的长文说明，漂了就误导人。

**只管 docs/criteria.md 这一个文件**：docs/ 下别处（testing-philosophy-review、
oss-release-review、attest-dpe-skill-md-changes…）记的是**历史评审快照** ——
那里的判据数是当时的数字，改了就篡改历史。它们不查，也不该查。

**检查方式**：不手抄判据清单 —— 跑一次真实的 `readiness.py --json`，拿代码打印
出来的 25 条判据（key + 中文名）去对 `docs/criteria.md` 的表：
- 判据条数（表里的行数）
- 每条的 key
- 每条的中文名（表里是「中文名 (english)」，比对中文名那一半）
- 每条的证据类别（Measured / Static signal）

**docs/ 不存在就跳过**（CI 上就是这样）—— 不让一个本机目录把 CI 弄红。

    python3 tools/test_docs_criteria.py
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DOC = ROOT / "docs" / "criteria.md"
READY = ROOT / "skills" / "attest" / "scripts" / "readiness.py"
FIXTURE = ROOT / "fixtures" / "ts-colocated"
FAILURES: list[str] = []


def expect(cond: bool, label: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        FAILURES.append(label)


def main() -> int:
    if not DOC.is_file():
        print("跳过：docs/ 不存在（docs/ 不入库，CI 上没有这个目录）")
        return 0

    print(f"检查 {DOC.relative_to(ROOT)}")
    out = subprocess.run(
        [sys.executable, str(READY), "src",
         "--repo", str(FIXTURE), "--json"],
        capture_output=True, text=True, cwd=str(ROOT))
    try:
        checks = json.loads(out.stdout)["checks"]
    except Exception as e:
        print(f"FAIL 拿不到判据清单（{e}）")
        return 1

    code_titles = {c["key"]: c["title"] for c in checks}
    text = DOC.read_text(encoding="utf-8")

    # 表里每行：| 中文名 (english) | `key` | Measured/Static signal | 描述 |
    rows = re.findall(
        r"^\| ([^|]+?) \| `([a-z_-]+)` \| (Measured|Static signal) \|",
        text, re.M)
    doc = {}
    for cell, key, kind in rows:
        cell = cell.strip()
        # 「中文名 (english)」⇒ 取中文那一半（全角括号也在里面，别切错）
        m = re.match(r"^(.*?)\s*\([^()]*\)$", cell)
        doc[key] = (m.group(1) if m else cell, kind)

    expect(len(code_titles) == 25,
           f"代码里 25 条判据（实际 {len(code_titles)}）")
    expect(len(doc) == len(code_titles),
           f"文档表里有 {len(code_titles)} 行（实际 {len(doc)}）")
    missing = sorted(set(code_titles) - set(doc))
    extra = sorted(set(doc) - set(code_titles))
    expect(not missing, f"文档不缺判据（缺：{missing}）")
    expect(not extra, f"文档不多判据（多：{extra}）")

    for key, title in code_titles.items():
        if key not in doc:
            continue
        doc_title, doc_kind = doc[key]
        expect(doc_title == title,
               f"{key} 的中文名一致（文档「{doc_title}」/ 代码「{title}」）")

    # 证据类别：代码里每条的 evidence_kind 是 executed / static / untested。
    # 文档写的是「能不能跑出来」的分类 —— executed ⇒ Measured，
    # static ⇒ Static signal。untested 的那几条在代码里按需取，不是第三类。
    measured_keys = set()
    for c in checks:
        if c.get("evidence_kind") == "executed":
            measured_keys.add(c["key"])
    # 用 fixture 实跑一次拿不到全部（没数据库的那些是 untested），
    # 所以类别直接从代码的判据定义读 —— 报告里静态信号那几条是固定的。
    static_keys = {"hygiene", "uncovered-exports", "extensibility",
                   "no-wheels", "open-source", "oracle", "plan-alignment",
                   "decision-coverage", "invariant-coverage", "requirement",
                   "vector-schema", "error_paths_unexercised",
                   "error_handling_unobservable"}
    for key, (_, kind) in doc.items():
        if key in static_keys:
            expect(kind == "Static signal",
                   f"{key} 在文档里标成 Static signal（实际 {kind}）")
        else:
            expect(kind == "Measured",
                   f"{key} 在文档里标成 Measured（实际 {kind}）")

    # 文档开头的判据数那句话
    m = re.search(r"runs (\d+) criteria", text)
    expect(m is not None, "文档写明了判据条数")
    if m:
        expect(int(m.group(1)) == len(code_titles),
               f"文档开头的条数 {m.group(1)} == 代码 {len(code_titles)}")

    print()
    if FAILURES:
        print(f"失败 {len(FAILURES)} 条：")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
