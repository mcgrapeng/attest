#!/usr/bin/env python3
"""description 的 A/B：换描述 → 跑子集 → 还原。

    python3 evals/ab_description.py --subset /tmp/trig_subset.json --rounds 2

**为什么要它**：`measure_triggers.py` 一次跑 20 条要 $5-7、15-20 分钟。做描述的
A/B 只需要反复问那几条真正漏触发的正例 + 几条最险的负例 ⇒ 子集跑得快、便宜。

**噪声**：单轮测量有波动（同一份描述两次跑，漏触发集合会变）。所以每条跑
`--rounds` 遍，**任一轮触发就算触发**（这是"模型在几次里有没有可能用上它"，
也是用户实际体验的口径）。同时保留"全部轮次都没触发"与"触发轮次/总轮次"。

**不改仓库**：描述写回 `skills/attest/SKILL.md`（已安装的 skill 是它的软链，
所以立刻生效），跑完**原样还原**。中途异常也还原（`finally`）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MEASURE = ROOT / "evals" / "measure_triggers.py"


def installed_link() -> Path:
    """agent 实际加载的 skill 入口软链。"""
    link = Path.home() / ".agents" / "skills" / "attest"
    if not link.exists() and not link.is_symlink():
        raise SystemExit(f"找不到已安装的 skill 入口：{link}")
    return link


def read_description(text: str) -> str:
    m = re.search(r'^description:\s*"(.+)"$', text, re.M)
    if not m:
        raise SystemExit("SKILL.md 里没找到双引号包裹的 description")
    return m.group(1)


def write_description(text: str, desc: str) -> str:
    new, n = re.subn(r'^description:\s*".+"$',
                     lambda _: f'description: "{desc}"',
                     text, count=1, flags=re.M)
    if n != 1:
        raise SystemExit("替换 description 失败")
    return new


def run_subset(eval_set: Path, rounds: int, timeout: int, max_turns: int
               ) -> dict[int, list[dict]]:
    """{query 序号(1-based): [每轮的测量结果, …]}"""
    out: dict[int, list[dict]] = {}
    for _ in range(rounds):
        proc = subprocess.run(
            [sys.executable, str(MEASURE), "--eval-set", str(eval_set),
             "--timeout", str(timeout), "--max-turns", str(max_turns), "--json"],
            capture_output=True, text=True, cwd=str(ROOT), timeout=None)
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError:
            print("  （这一轮输出解析不出来，跳过）", file=sys.stderr)
            print(proc.stdout[-500:], file=sys.stderr)
            continue
        for r in data["results"]:
            out.setdefault(r["i"], []).append(r)
    return out


def summarize(rounds: dict[int, list[dict]], want: dict[int, bool]
              ) -> dict:
    """任一轮触发就算触发；窗口不足单独计数。"""
    triggered = missed = 0
    short = 0
    detail = []
    for i, rs in sorted(rounds.items()):
        hit = any(r["triggered"] for r in rs)
        considered = any(r["considered"] for r in rs)
        wshort = all(r["window_short"] for r in rs)
        detail.append({"i": i, "hit": hit, "considered": considered,
                       "window_short": wshort, "want": want[i],
                       "rounds": len(rs)})
        if want[i]:
            if hit:
                triggered += 1
            else:
                missed += 1
                if wshort:
                    short += 1
        else:
            if hit:
                missed += 1          # 误触发：也算失败
    judged = [d for d in detail if d["want"] and not d["window_short"]]
    tp = sum(1 for d in judged if d["hit"])
    fp = sum(1 for d in detail if not d["want"] and d["hit"])
    precision = (tp / (tp + fp)) if (tp + fp) else 1.0
    recall = (tp / len(judged)) if judged else 0.0
    return {"detail": detail,
            "recall_judged": round(recall, 3),
            "precision": round(precision, 3),
            "window_short_positive": short,
            "positive_judged": len(judged)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--subset", type=Path, required=True)
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--timeout", type=int, default=300)
    ap.add_argument("--max-turns", type=int, default=6)
    ap.add_argument("--candidates", type=Path, required=True,
                    help="JSON: {描述名: description 文本}")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out", type=Path, default=None,
                    help="结果写到这个文件（每个候选跑完就落盘 —— 跑到一半被杀也不丢）")
    args = ap.parse_args()

    subset = json.loads(args.subset.read_text(encoding="utf-8"))
    want = {i: bool(q["should_trigger"]) for i, q in enumerate(subset, 1)}
    cands = json.loads(args.candidates.read_text(encoding="utf-8"))

    # **评测集快照**：跑到一半改了评测集文件，后面的候选就跑在**不同的样本**上
    # ⇒ 候选之间不可比（踩过一次：候选 C 跑 20 条，改文件后候选 B 跑 26 条）。
    # 所以先把内容冻到临时文件，每一轮都用这份快照。
    snap = Path(tempfile.mkdtemp(prefix="ab-evalset-")) / "eval.json"
    snap.write_text(json.dumps(subset, ensure_ascii=False), encoding="utf-8")
    print(f"评测集快照：{snap}（{len(subset)} 条）")

    skill_md = ROOT / "skills" / "attest" / "SKILL.md"
    link = installed_link()
    # **把入口软链临时指到当前仓库** —— agent 加载的就是当前仓库这份。
    # 不这么做会踩空：入口可能指向另一个发布快照目录（实测指向
    # attest-v0.1.37/skills/attest），改仓库里的那份而入口没变 ⇒ 测的还是旧描述，
    # 整个 A/B 是空跑（这个坑踩过一次）。
    old_target = os.readlink(link) if link.is_symlink() else None
    repo_skill = ROOT / "skills" / "attest"
    if old_target is None:
        raise SystemExit(f"{link} 不是软链（是个真实目录）—— 不动它，退出")
    if link.resolve() == repo_skill.resolve():
        print(f"入口已指向当前仓库：{link} -> {repo_skill}")
    else:
        link.unlink()
        link.symlink_to(repo_skill, target_is_directory=True)
        print(f"入口临时指向当前仓库：{link} -> {repo_skill}"
              f"（原指向 {old_target}）")

    print(f"改的是：{skill_md}")
    original = skill_md.read_text(encoding="utf-8")
    backup = tempfile.NamedTemporaryFile("w", suffix=".md", delete=False,
                                         encoding="utf-8")
    backup.write(original)
    backup.close()
    backup_path = Path(backup.name)

    def restore() -> None:
        shutil.copyfile(backup_path, skill_md)
        backup_path.unlink(missing_ok=True)
        if old_target is not None and link.is_symlink() \
                and link.resolve() != Path(old_target).resolve():
            link.unlink()
            link.symlink_to(old_target, target_is_directory=True)
            print(f"已还原入口软链 -> {old_target}")
        print(f"已还原 {skill_md}")

    # **信号也要还原**：超时/中断把进程杀掉时，`finally` 不会跑 ⇒ SKILL.md 会
    # 留在候选描述上（下次跑评测就带着错的描述测了）。SIGTERM/SIGINT 挂到
    # restore 上，退出码仍按惯例（143/130）。
    def on_signal(signum, _frame):
        restore()
        sys.exit(128 + signum)

    import signal
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, on_signal)

    results = {}
    out_path = args.out or (args.subset.parent / "ab_results.json")

    def flush() -> None:
        out_path.write_text(json.dumps(results, ensure_ascii=False, indent=2),
                            encoding="utf-8")

    try:
        for name, desc in cands.items():
            print(f"\n=== 候选：{name}（{len(desc)} 字符）===")
            print(f"    {desc}")
            cur = read_description(original)
            print(f"    与基线相同：{desc == cur}")
            skill_md.write_text(write_description(original, desc),
                                encoding="utf-8")
            rounds = run_subset(snap, args.rounds, args.timeout,
                                args.max_turns)
            s = summarize(rounds, want)
            results[name] = {"description": desc, "summary": s}
            flush()
            print(f"    判定样本召回 {s['recall_judged']} · 精确率 {s['precision']}"
                  f" · 窗口不足的正例 {s['window_short_positive']}"
                  f" · 判定样本 {s['positive_judged']}")
            for d in s["detail"]:
                mark = "触发" if d["hit"] else "漏  "
                sh = "窗口不足" if d["window_short"] else "窗口够  "
                cons = "候选" if d["considered"] else "—"
                exp = "正" if d["want"] else "负"
                print(f"      [{d['i']:2d}] {exp} {mark} {sh} {cons}"
                      f"  ({d['rounds']} 轮)")
    finally:
        restore()

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
