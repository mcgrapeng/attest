"""两次运行之间的对比 —— 把 attest 从「体检报告」变成「趋势仪」。

**为什么要有**：判据是静态的，**趋势才是日常要的东西**。你每天真正问的是
「我这次改动，是让这个模块变好了还是变差了？」—— 而一次运行的报告答不了
这个：它只说「现在怎么样」，不说「比上次」。

**为什么用 `--json` 的输出当快照**：那份 JSON 已经是**机器可读、每次都产出**
的东西（顶层 `checks` 数组，每条带 `key` / `status` / `evidence_kind`），
用它当快照不需要新增任何输出格式，也不会让报告多一个必须维护的分支。

**两维分开看** —— 「结果」与「证据」不是一回事：

| 维度 | 秩序 | 问的是什么 |
| --- | --- | --- |
| **结果** | 通过 > 待人工确认 > 阻塞 > 没测到 | 代码变好还是变坏 |
| **证据** | 实测 > 静态信号 > 没测到 | 这个结论有多可信 |

混成一维会报错：`实测通过 → 阻塞` 里，结果变坏了，而证据可能反而**变硬**了
（静态信号 → 实测）。用一维 rank 判，它会被说成「证据变弱了」—— 那是错的，
而且会让人搞不清该去改代码还是该去改测试。

**两种转移必须单独说，否则报告会骗人**：

1. **有信号 → 无信号** = **变差**（信号丢了）。
   最要命的是 `fail → untested`：上次明明报出阻塞项，这次报「未实测」。
   看着像「进步了」，实际是**你不再看它了** —— 问题还在，只是看不见了。
2. **无信号 → 有信号（且是 warn/fail）** = **新暴露**，不是变差。
   上次没给 `--plan`，这次给了，然后查出了问题 ⇒ 代码没变差，是**测量开始
   工作了**。把它算成「变差」会让人去改代码，而该做的是去修那个问题。

其余按两维判：结果好 = 变好，证据硬 = 也算变好（结论更可信了）。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

#: 无信号（没测到）
NO_SIGNAL = {"skipped", "untested"}

#: **结果**的好坏（越大越好）：通过 > 待人工确认 > 阻塞 > 没测到。
#:
#: 这是「代码变好还是变坏」的那一维。
RESULT_RANK: dict[str, int] = {
    "pass": 2,
    "warn": 1,
    "fail": 0,
}

#: **证据**的强度（越大越硬）：实测 > 静态信号 > 没测到。
#:
#: 这是「这个结论有多可信」的那一维 —— 与结果好坏**不是一回事**。
#:
#: 为什么要分两维：`实测通过 → 阻塞` 这条转移里，证据**变强了**（静态 → 实测），
#: 变坏的是**结果**。用一维的 rank 判，它会被说成「证据变弱了」—— 那是错的。
EVIDENCE_RANK: dict[str, int] = {
    "executed": 2,
    "static": 1,
    "untested": 0,
}

#: 状态的中文标签（报告显示用）
LABELS: dict[str, str] = {
    "pass": "通过",
    "warn": "待人工确认",
    "fail": "阻塞",
    "skipped": "跳过",
    "untested": "未实测",
}


def label(status: str, evidence_kind: str) -> str:
    """状态 ⇒ 给人看的一行（实测通过 / 静态信号 / 待人工确认 / 阻塞 / 未实测）。"""
    if status == "pass":
        return "实测通过" if evidence_kind == "executed" else "静态信号"
    return LABELS.get(status, status)


@dataclass
class Snapshot:
    """一次运行的快照（从 `--json` 的输出读来）。"""

    module: str
    #: key ⇒ (status, evidence_kind)
    states: dict[str, tuple[str, str]] = field(default_factory=dict)
    #: key ⇒ 判据的中文名（显示用）
    titles: dict[str, str] = field(default_factory=dict)

    def rank(self, key: str) -> int:
        """结果的 rank（越大越好）。"""
        st, _ = self.states.get(key, ("untested", "untested"))
        return RESULT_RANK.get(st, -1)

    def evidence(self, key: str) -> int:
        """证据的 rank（越大越硬）。"""
        _, ek = self.states.get(key, ("untested", "untested"))
        return EVIDENCE_RANK.get(ek, 0)

    def is_no_signal(self, key: str) -> bool:
        st, _ = self.states.get(key, ("untested", "untested"))
        return st in NO_SIGNAL


def snapshot_from_dicts(module: str, checks: list[dict]) -> Snapshot:
    """从判据字典列表（`Check.__dict__` 或 JSON 里的同形状）建快照。"""
    snap = Snapshot(module=module)
    for c in checks:
        if not isinstance(c, dict):
            continue
        k = str(c.get("key") or "")
        if not k:
            continue
        snap.states[k] = (str(c.get("status") or "untested"),
                           str(c.get("evidence_kind") or "untested"))
        t = str(c.get("title") or "")
        if t:
            snap.titles[k] = t
    return snap


def load_snapshot(path: str | Path) -> Snapshot:
    """从一份 `--json` 输出读出快照。

    读不了 / 不是 attest 的输出 ⇒ 抛 `ValueError`（带一句人话）。
    """
    p = Path(path)
    try:
        raw = p.read_text(encoding="utf-8")
    except OSError as e:
        raise ValueError(f"读不了快照文件：{p}（{e}）") from e
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(
            f"快照文件不是合法 JSON：{p}（{e}）—— "
            f"要的是 readiness.py --json 的输出") from e
    if not isinstance(data, dict) or not isinstance(data.get("checks"), list):
        raise ValueError(
            f"快照文件里没有 checks 数组：{p} —— "
            f"要的是 readiness.py --json 的输出")
    return snapshot_from_dicts(str(data.get("module") or ""), data["checks"])


@dataclass
class Change:
    """一条判据的变化。"""

    key: str
    title: str
    before: str          # 变化前的标签
    after: str           # 变化后的标签
    reason: str = ""     # 为什么归到这一类


@dataclass
class Comparison:
    """两次运行的对比结果。"""

    module_changed: bool = False
    before_module: str = ""
    after_module: str = ""
    regressed: list[Change] = field(default_factory=list)
    improved: list[Change] = field(default_factory=list)
    surfaced: list[Change] = field(default_factory=list)
    added: list[Change] = field(default_factory=list)
    removed: list[Change] = field(default_factory=list)
    unchanged: int = 0

    def is_empty(self) -> bool:
        return not (self.regressed or self.improved or self.surfaced
                    or self.added or self.removed)

    def to_dict(self) -> dict:
        """JSON 形态（每条变化带上 key，机器能自己读）。"""
        def dump(items: list[Change]) -> list[dict]:
            return [{"key": c.key, "title": c.title, "before": c.before,
                     "after": c.after, "reason": c.reason} for c in items]
        return {
            "module_changed": self.module_changed,
            "before_module": self.before_module,
            "after_module": self.after_module,
            "regressed": dump(self.regressed),
            "improved": dump(self.improved),
            "newly_surfaced": dump(self.surfaced),
            "added": dump(self.added),
            "removed": dump(self.removed),
            "unchanged": self.unchanged,
        }


def _mk(key: str, titles: dict[str, str], before: str, after: str,
        reason: str) -> Change:
    return Change(key=key, title=titles.get(key, key),
                  before=before, after=after, reason=reason)


def compare(before: Snapshot, after: Snapshot) -> Comparison:
    """两份快照 ⇒ 变化清单。

    分类规则（顺序敏感，见模块 docstring）：
    1. 状态没变 ⇒ 不动
    2. **有信号 → 无信号** ⇒ 变差（信号丢了 —— 最要命的是 fail → untested：
       问题还在，只是不再被看见）
    3. **无信号 → 有信号（且是 warn/fail）** ⇒ 新暴露（测量开始工作了，
       不是代码变差）
    4. 两边都有信号 ⇒ **分两维看**：先看结果（代码变好还是变坏），
       结果没变再看证据（结论是不是更可信了）
    """
    out = Comparison()
    out.before_module = before.module
    out.after_module = after.module
    out.module_changed = bool(before.module and after.module
                              and before.module != after.module)

    titles = dict(before.titles)
    titles.update(after.titles)

    for key in sorted(set(before.states) | set(after.states)):
        in_before = key in before.states
        in_after = key in after.states
        if in_before and not in_after:
            out.removed.append(_mk(key, titles,
                                    label(*before.states[key]), "—",
                                    "判据不见了（版本变了？）"))
            continue
        if in_after and not in_before:
            out.added.append(_mk(key, titles, "—",
                                 label(*after.states[key]),
                                 "新增的判据"))
            continue

        b_st, b_ek = before.states[key]
        a_st, a_ek = after.states[key]
        if (b_st, b_ek) == (a_st, a_ek):
            out.unchanged += 1
            continue

        b_lab = label(b_st, b_ek)
        a_lab = label(a_st, a_ek)
        b_no = b_st in NO_SIGNAL
        a_no = a_st in NO_SIGNAL

        if a_no and not b_no:
            # 有信号 → 无信号：信号丢了
            reason = ("信号丢了 —— 问题可能还在，只是不再被看见"
                      if b_st == "fail" else "这次没测到了")
            out.regressed.append(_mk(key, titles, b_lab, a_lab, reason))
            continue
        if b_no and not a_no and a_st in ("warn", "fail"):
            # 无信号 → 有信号且是问题：测量开始工作了
            reason = "上次没测到，这次测到了"
            out.surfaced.append(_mk(key, titles, b_lab, a_lab, reason))
            continue

        # 剩下的情形：**两边都有信号**。此时分两维看 ——
        # **结果**变好变坏，与**证据**变硬变软，是两件不同的事。
        #
        # 为什么必须分开：`实测通过 → 阻塞` 里，结果变坏了（代码真的有
        # 问题），而证据可能反而**变硬**了（静态信号 → 实测）。用一维的
        # rank 判，它会被说成「证据变弱了」—— 那是错的，而且会让人
        # 搞不清该去改代码还是该去改测试。
        b_res, a_res = before.rank(key), after.rank(key)
        b_ev, a_ev = before.evidence(key), after.evidence(key)
        if a_res > b_res:
            out.improved.append(_mk(key, titles, b_lab, a_lab, "结果变好了"))
        elif a_res < b_res:
            out.regressed.append(_mk(key, titles, b_lab, a_lab, "结果变差了"))
        elif a_ev > b_ev:
            out.improved.append(_mk(key, titles, b_lab, a_lab,
                                    "结果没变，但证据更硬了"))
        elif a_ev < b_ev:
            out.regressed.append(_mk(key, titles, b_lab, a_lab,
                                    "结果没变，但证据变弱了"))
        else:
            out.unchanged += 1
    return out


def render(cmp: Comparison) -> str:
    """对比结果 ⇒ 给人看的一节（中文，工具的输出语言）。"""
    lines: list[str] = []
    lines.append("── 与上次对比 " + "─" * 24)
    if cmp.module_changed:
        lines.append(f"  ⚠ 对比的模块不同：上次 {cmp.before_module}"
                     f"，这次 {cmp.after_module}")
    if cmp.is_empty():
        lines.append("  没有任何判据的状态变了")
    else:
        if cmp.regressed:
            lines.append(f"  变差 {len(cmp.regressed)} 项：")
            for c in cmp.regressed:
                lines.append(f"    · {c.title} — {c.before} → {c.after}")
                if c.reason:
                    lines.append(f"        {c.reason}")
        if cmp.surfaced:
            lines.append(f"  新暴露 {len(cmp.surfaced)} 项（上次没测到，这次测到了）：")
            for c in cmp.surfaced:
                lines.append(f"    · {c.title} — {c.before} → {c.after}")
        if cmp.improved:
            lines.append(f"  变好 {len(cmp.improved)} 项：")
            for c in cmp.improved:
                lines.append(f"    · {c.title} — {c.before} → {c.after}")
        if cmp.added:
            lines.append(f"  新增判据 {len(cmp.added)} 项：")
            for c in cmp.added:
                lines.append(f"    · {c.title} — {c.after}")
        if cmp.removed:
            lines.append(f"  少了判据 {len(cmp.removed)} 项：")
            for c in cmp.removed:
                lines.append(f"    · {c.title}（{c.before}）")
    lines.append(f"  没变的 {cmp.unchanged} 项")
    lines.append("")
    return "\n".join(lines)
