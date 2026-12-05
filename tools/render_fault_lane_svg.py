#!/usr/bin/env python3
"""把故障车道画成会动的图解（SVG，无第三方依赖）。

    python3 tools/render_fault_lane_svg.py            # → fault-lane.svg + fault-lane.en.svg

**为什么需要这张图**：判据数从 20 到 25 的那五条（错误路径、错误处理可观测、
故障容忍、故障断言、无半成品）是这个维度唯一没有图解的部分。文字说了「一次只
注入一个故障点」，但读者看不出「基线」与「逐个故障点」是两条独立的跑道，也看不
出观测日志是怎么把注入变成证据的。

**动的是光，不是内容**（与 render_hero_animated.py 同一条哲学）：每一行始终都在，
关了动效的人看到的是一张完整静态图。动的是三样 —— 一条脉冲沿车道从左走到右、
三个故障点槽位随脉冲依次点亮、观测日志的三行随事件出现。

**内容是真的**：槽位里的 F1/F2/F3 与观测日志的四类事件名都取自实现
（fault_inject.FaultLog 的 injected / asserted / unsupported / error）。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "skills" / "attest" / "assets"

# 与 render_hero.py / render_hero_animated.py 同一套配色
BG = "#0d1117"
EDGE = "#30363d"
FG = "#c9d1d9"
MUTED = "#8b949e"
TEAL = "#39c5cf"
GREEN = "#3fb950"
YELLOW = "#d29922"

W = 940
PAD = 22
TITLE_H = 34
MONO = "ui-monospace,SFMono-Regular,Menlo,Consolas,monospace"
SANS = "-apple-system,BlinkMacSystemFont,Segoe UI,Helvetica,Arial,sans-serif"

# 四个阶段：{序号, 标题, 两行细节}
STAGES = {
    "zh": [
        ("1", "计划声明", "故障策略节", "→ 规格 JSON"),
        ("2", "装补丁", "NODE_OPTIONS", "PYTHONPATH"),
        ("3", "基线（无注入）", 'ATTEST_FAULT_SPEC=""', "跑一遍全量测试"),
        ("4", "逐个故障点", "F1 → F2 → F3", "各跑一遍全量测试"),
    ],
    "en": [
        ("1", "Plan declares", "fault-policy section", "→ spec JSON"),
        ("2", "Load patch", "NODE_OPTIONS", "PYTHONPATH"),
        ("3", "Baseline (no injection)", 'ATTEST_FAULT_SPEC=""', "one full test run"),
        ("4", "One fault at a time", "F1 → F2 → F3", "one full run each"),
    ],
}

FAULTS = ("F1", "F2", "F3")

# 观测日志：{事件, fault_id, 记号, 颜色}
LOG = {
    "zh": [
        ("injected", "F1", "注入生效", GREEN),
        ("asserted", "F1", "有断言", GREEN),
        ("unsupported", "F2", "拦不到", YELLOW),
    ],
    "en": [
        ("injected", "F1", "injected", GREEN),
        ("asserted", "F1", "asserted", GREEN),
        ("unsupported", "F2", "not interceptable", YELLOW),
    ],
}

CRITERIA = {
    "zh": ["错误路径从未被测试触达", "错误处理缺可观测性", "依赖故障可容忍",
           "故障行为有断言", "故障后无半成品状态"],
    "en": ["error paths never exercised", "error handling has no observability",
           "dependency failure is tolerated", "fault behaviour is asserted",
           "no half-written state after a fault"],
}

LABELS = {
    "zh": {"title": "attest · --fault-lane · 一次只注入一个故障点",
           "log": "观测日志（JSONL）", "crit": "五条判据",
           "baseline": "基线绿 + 注入后仍绿 ⇒ 容忍", "block": "基线绿 + 注入后变红 ⇒ 阻塞项"},
    "en": {"title": "attest · --fault-lane · one fault at a time",
           "log": "observation log (JSONL)", "crit": "five criteria",
           "baseline": "baseline green + still green ⇒ tolerated",
           "block": "baseline green + red ⇒ blocking item"},
}


def esc(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
             .replace('"', "&quot;"))


def render(lang: str) -> str:
    L = LABELS[lang]
    stages = STAGES[lang]
    log = LOG[lang]
    crit = CRITERIA[lang]

    stage_y = PAD + TITLE_H + 14
    stage_h = 76
    gap = 12
    stage_w = (W - PAD * 2 - gap * 3) / 4
    lane_y = stage_y + stage_h + 22

    # ---- 阶段卡 ----
    parts: list[str] = []
    for i, (num, title, d1, d2) in enumerate(stages):
        x = PAD + i * (stage_w + gap)
        parts.append(
            f'<g class="fl-stage">'
            f'<rect x="{x:.0f}" y="{stage_y}" width="{stage_w:.0f}" height="{stage_h}" '
            f'rx="8" fill="#161b22" stroke="{EDGE}"/>'
            f'<circle cx="{x + 18:.0f}" cy="{stage_y + 20}" r="10" fill="none" '
            f'stroke="{TEAL}" stroke-width="1.2"/>'
            f'<text x="{x + 18:.0f}" y="{stage_y + 24}" text-anchor="middle" '
            f'class="fl-num" font-size="11" fill="{TEAL}">{num}</text>'
            f'<text x="{x + 36:.0f}" y="{stage_y + 24}" class="fl-sans" font-size="13" '
            f'font-weight="600" fill="{FG}">{esc(title)}</text>'
            f'<text x="{x + 14:.0f}" y="{stage_y + 46}" class="fl-mono" font-size="10.5" '
            f'fill="{MUTED}">{esc(d1)}</text>'
            f'<text x="{x + 14:.0f}" y="{stage_y + 62}" class="fl-mono" font-size="10.5" '
            f'fill="{MUTED}">{esc(d2)}</text>'
            f'</g>')

    # ---- 车道 + 脉冲 ----
    lane_x0 = PAD + 18
    lane_x1 = W - PAD - 18
    parts.append(
        f'<line x1="{lane_x0}" y1="{lane_y}" x2="{lane_x1}" y2="{lane_y}" '
        f'stroke="{EDGE}" stroke-width="2"/>'
        f'<rect x="{lane_x0}" y="{lane_y - 2}" width="26" height="4" rx="2" '
        f'fill="{TEAL}" class="fl-pulse"/>')

    # ---- 故障点槽位（挂在车道下方）----
    slot_y = lane_y + 16
    slot_w = 74
    slot_x0 = PAD + (W - PAD * 2 - slot_w * 3 - gap * 2) / 2
    for i, fid in enumerate(FAULTS):
        x = slot_x0 + i * (slot_w + gap)
        parts.append(
            f'<g class="fl-slot fl-slot-{i}">'
            f'<rect x="{x:.0f}" y="{slot_y}" width="{slot_w}" height="26" rx="6" '
            f'fill="#161b22" stroke="{EDGE}"/>'
            f'<text x="{x + slot_w / 2:.0f}" y="{slot_y + 17}" text-anchor="middle" '
            f'class="fl-mono" font-size="11" fill="{FG}">{fid}</text>'
            f'</g>')

    # ---- 观测日志 ----
    log_y = slot_y + 26 + 22
    parts.append(
        f'<text x="{PAD}" y="{log_y}" class="fl-sans" font-size="11" '
        f'fill="{MUTED}">{esc(L["log"])}</text>')
    for i, (ev, fid, note, col) in enumerate(log):
        y = log_y + 20 + i * 19
        parts.append(
            f'<g class="fl-log fl-log-{i}">'
            f'<text x="{PAD}" y="{y}" class="fl-mono" font-size="11" fill="{MUTED}">'
            f'{{"event":"{ev}","fault_id":"{fid}"}}</text>'
            f'<text x="{PAD + 330}" y="{y}" class="fl-sans" font-size="11" fill="{col}">'
            f'{esc(note)}</text>'
            f'</g>')

    # ---- 归因两条 ----
    rule_y = log_y + 20 + len(log) * 19 + 6
    parts.append(
        f'<text x="{PAD}" y="{rule_y}" class="fl-sans" font-size="11" fill="{GREEN}">'
        f'{esc(L["baseline"])}</text>'
        f'<text x="{PAD + 380}" y="{rule_y}" class="fl-sans" font-size="11" fill="{YELLOW}">'
        f'{esc(L["block"])}</text>')

    # ---- 五条判据（放不下就换行，不截断名字）----
    crit_y = rule_y + 26
    parts.append(
        f'<text x="{PAD}" y="{crit_y}" class="fl-sans" font-size="11" '
        f'fill="{MUTED}">{esc(L["crit"])}</text>')
    chip_y = crit_y + 12
    per_char = 7.2 if lang == "en" else 12.2
    cx, row = PAD, 0
    for name in crit:
        w = 22 + len(name) * per_char
        if cx + w > W - PAD and cx > PAD:
            cx, row = PAD, row + 1
        y = chip_y + row * 30
        parts.append(
            f'<g class="fl-chip">'
            f'<rect x="{cx:.0f}" y="{y}" width="{w:.0f}" height="24" rx="12" '
            f'fill="#161b22" stroke="{EDGE}"/>'
            f'<text x="{cx + w / 2:.0f}" y="{y + 16}" text-anchor="middle" '
            f'class="fl-sans" font-size="10.5" fill="{FG}">{esc(name)}</text>'
            f'</g>')
        cx += w + 8

    h = chip_y + (row + 1) * 30 + PAD - 6

    # ---- 动画：脉冲走车道、槽位依次点亮、日志行随事件出现 ----
    # 时机按因果排：脉冲先穿过前三个阶段（约 5s 到达「逐个故障点」），**之后**三个
    # 故障点才依次注入、日志才记录它们。槽位与日志早于脉冲到达第 4 阶段会读成
    # 「事件先于注入发生」。
    css = f"""
    .fl-mono {{ font-family: {MONO}; }}
    .fl-sans {{ font-family: {SANS}; }}
    .fl-num  {{ font-family: {MONO}; font-weight: 600; }}
    @keyframes fl-run {{
      0%   {{ transform: translateX(0); opacity: 0; }}
      6%   {{ opacity: 1; }}
      94%  {{ opacity: 1; }}
      100% {{ transform: translateX({lane_x1 - lane_x0 - 26:.0f}px); opacity: 0; }}
    }}
    @keyframes fl-slot-on {{
      0%, 100% {{ stroke: {EDGE}; }}
      12%, 30% {{ stroke: {TEAL}; }}
    }}
    @keyframes fl-log-on {{
      0%, 100% {{ opacity: .28; }}
      14%, 34% {{ opacity: 1; }}
    }}
    @media (prefers-reduced-motion: no-preference) {{
      .fl-pulse {{ animation: fl-run 11s cubic-bezier(.4,0,.2,1) infinite; }}
      .fl-slot-0 {{ animation: fl-slot-on 11s ease-in-out infinite 5.0s; }}
      .fl-slot-1 {{ animation: fl-slot-on 11s ease-in-out infinite 5.9s; }}
      .fl-slot-2 {{ animation: fl-slot-on 11s ease-in-out infinite 6.8s; }}
      .fl-log-0  {{ animation: fl-log-on 11s ease-in-out infinite 5.5s; }}
      .fl-log-1  {{ animation: fl-log-on 11s ease-in-out infinite 6.4s; }}
      .fl-log-2  {{ animation: fl-log-on 11s ease-in-out infinite 7.6s; }}
    }}
    """

    dots = "".join(
        f'<circle cx="{18 + i * 15}" cy="17" r="4" fill="{c}" opacity=".55"/>'
        for i, c in enumerate(("#f85149", "#d29922", "#3fb950")))
    title = (f'<text x="{PAD + 58}" y="21" class="fl-mono" font-size="11" '
             f'fill="{MUTED}">{esc(L["title"])}</text>')

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{h}" '
        f'viewBox="0 0 {W} {h}" role="img" aria-label="{esc(L["title"])}">\n'
        f'<style>{css}</style>\n'
        f'<rect width="{W}" height="{h}" rx="12" fill="{BG}" stroke="{EDGE}"/>\n'
        f'<line x1="0" y1="{TITLE_H}" x2="{W}" y2="{TITLE_H}" stroke="{EDGE}" opacity=".7"/>\n'
        f'{dots}\n{title}\n'
        + "\n".join(parts)
        + "\n</svg>\n")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--lang", choices=("zh", "en", "both"), default="both")
    args = ap.parse_args()
    langs = ("zh", "en") if args.lang == "both" else (args.lang,)
    for lg in langs:
        out = OUT_DIR / ("fault-lane.svg" if lg == "zh" else "fault-lane.en.svg")
        svg = render(lg)
        out.write_text(svg, encoding="utf-8")
        print(f"已生成 {out.relative_to(ROOT)}（{len(svg) / 1024:.1f} KB）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
