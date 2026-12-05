#!/usr/bin/env python3
"""把一次真实运行画成首屏总览图（SVG，无第三方依赖）。

    python3 tools/render_hero_overview.py            # → hero-overview.svg + .en.svg

**为什么需要这张图**：原来的首屏图是 `hero-animated.svg` —— 一张 574×1268 的竖长
终端截图，读者要滚两屏才看完，页面显得又挤又长。这张是 960 宽的横图，一屏放得下，
只讲两件读者最需要先知道的事：25 条判据这次各自落在哪一档，以及这个工具**拒绝判定**
的八项是什么。

**数字不是手抄的**：跑一次 readiness 取原样输出，从结论行解析三档计数、从「本工具
不判定」那节解析八个名字。解析不出来就不做图 —— 图上的数字不可能和工具说的不一样。

**动的是光，不是内容**（与 render_hero_animated.py 同一条哲学）：25 根刻度始终都在，
动的是一条扫过它们的光束；关了动效的人看到的是一张完整静态图。

**中英两版**：中文页用 `hero-overview.svg`，英文页用 `hero-overview.en.svg`（标签
与结论行是英文，工具实际输出仍是中文，所以英文版底部有一行说明）。
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "skills" / "attest" / "assets"

# 与 render_hero.py / render_hero_animated.py 同一套配色
BG, PANEL, EDGE = "#0d1117", "#161b22", "#30363d"
FG, MUTED = "#c9d1d9", "#8b949e"
TEAL, GREEN, YELLOW = "#39c5cf", "#3fb950", "#d29922"

W, PAD, TITLE_H = 960, 28, 36
MONO = "ui-monospace,SFMono-Regular,Menlo,Consolas,monospace"
SANS = '"Avenir Next","Segoe UI","Helvetica Neue",system-ui,-apple-system,sans-serif'

#: 「本工具不判定」八项的中英对照（英文版用；出现表外的名字就报错，不静默错画）
REFUSE_EN = {
    "需求是否被正确理解": "requirements understood",
    "产品行为是否正确": "product behaviour",
    "性能": "performance",
    "安全": "security",
    "可用性": "usability",
    "运维就绪": "operational readiness",
    "并发正确性": "concurrency",
    "容量与规模行为": "capacity & scale",
}

TXT = {
    "zh": {"n_crit": "条判据", "n_refuse": "项本工具不判定",
           "measured": "实测通过", "static": "静态信号", "nosignal": "无信号",
           "cmd": "attest · readiness.py src/auth --repo .", "note": ""},
    "en": {"n_crit": "criteria", "n_refuse": "things it refuses to judge",
           "measured": "measured pass", "static": "static signal", "nosignal": "no signal",
           "cmd": "attest · readiness.py src/auth --repo .",
           "note": "the tool prints in Chinese; references/criteria.md maps every name to English"},
}


def run_readiness() -> str:
    """跑一次 readiness（自己仓库的 fixture），返回原样输出。"""
    out = subprocess.run(
        [sys.executable, str(ROOT / "skills/attest/scripts/readiness.py"),
         "src", "--repo", str(ROOT / "fixtures/ts-colocated")],
        capture_output=True, text=True, cwd=str(ROOT)).stdout
    if "结论：" not in out:
        sys.exit("readiness 没有输出结论行，不做图")
    return out


def parse(out: str) -> tuple[dict[str, int], list[str], str]:
    """从输出里解析三档计数、八个不判定项、结论行原文。"""
    verdict = next(ln.strip() for ln in out.splitlines() if ln.strip().startswith("结论："))
    need = {"阻塞": r"(\d+)\s*项阻塞", "待人工确认": r"(\d+)\s*项待人工确认",
            "无信号": r"(\d+)\s*项无信号", "实测通过": r"(\d+)\s*项实测通过",
            "静态信号": r"另有\s*(\d+)\s*条静态信号"}
    counts: dict[str, int] = {}
    for key, pat in need.items():
        m = re.search(pat, verdict)
        if not m:
            sys.exit(f"结论行里读不出「{key}」：{verdict}")
        counts[key] = int(m.group(1))

    refuses: list[str] = []
    for ln in out.splitlines():
        if "·" in ln and not ln.strip().startswith("──"):
            parts = [p.strip() for p in ln.strip().split("·") if p.strip()]
            if len(parts) == 8 and parts[0] in REFUSE_EN:
                refuses = parts
                break
    if len(refuses) != 8:
        sys.exit("输出里读不出「本工具不判定」的八项，不做图")
    return counts, refuses, verdict


def esc(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
             .replace('"', "&quot;"))


def tw(s: str, size: float) -> float:
    """粗略字宽：CJK 约 1.0em，拉丁约 0.55em。"""
    cjk = sum(1 for ch in s if ord(ch) > 0x2E80)
    return cjk * size + (len(s) - cjk) * size * 0.55


def render(lang: str, counts: dict[str, int], refuses: list[str], verdict: str) -> str:
    T = TXT[lang]
    tiers = [(T["measured"], counts["实测通过"], GREEN),
             (T["static"], counts["静态信号"], TEAL),
             (T["nosignal"], counts["无信号"], MUTED)]
    total = sum(n for _, n, _ in tiers)
    if total != 25:
        sys.exit(f"三档加起来是 {total}，不是 25 —— 判据数变了，这张图要跟着改")
    names = refuses if lang == "zh" else [REFUSE_EN[n] for n in refuses]

    if lang == "zh":
        vtext = verdict
    else:
        vtext = (f"{counts['阻塞']} blocking · {counts['待人工确认']} needs a human · "
                 f"{counts['无信号']} no signal · {counts['实测通过']} measured pass "
                 f"(+{counts['静态信号']} static signals)")

    p: list[str] = []

    # ---------- 左：25 条判据 ----------
    lx = PAD
    num_y = TITLE_H + 74
    p.append(f'<text x="{lx}" y="{num_y}" class="sans" font-size="56" font-weight="700" '
             f'fill="{FG}" letter-spacing="-1">{total}</text>')
    p.append(f'<text x="{lx + 78}" y="{num_y}" class="sans" font-size="17" '
             f'fill="{MUTED}">{esc(T["n_crit"])}</text>')

    band_y = num_y + 22
    tick_w, tick_h, gap = 14, 34, 6
    xs, colors = [], []
    for _, n, col in tiers:
        for _ in range(n):
            xs.append(lx + len(xs) * (tick_w + gap))
            colors.append(col)
    band_w = len(xs) * (tick_w + gap) - gap

    p.append(f'<ellipse cx="{lx + band_w / 2:.0f}" cy="{band_y + tick_h / 2}" '
             f'rx="{band_w / 2 + 60:.0f}" ry="70" fill="url(#glow)"/>')
    for i, (x, col) in enumerate(zip(xs, colors)):
        filled = col != MUTED
        p.append(
            f'<rect x="{x}" y="{band_y}" width="{tick_w}" height="{tick_h}" rx="4" '
            f'fill="{col if filled else "none"}" fill-opacity="{0.9 if filled else 0}" '
            f'stroke="{col if filled else EDGE}" stroke-width="1.2" '
            f'class="tick" style="animation-delay:{i * 5 / total:.2f}s"/>')

    leg_y = band_y + tick_h + 26
    cx = lx
    for label, n, col in tiers:
        text = f"{n} {label}"
        p.append(f'<circle cx="{cx + 6}" cy="{leg_y - 4}" r="4.5" fill="{col}"/>'
                 f'<text x="{cx + 18}" y="{leg_y}" class="sans" font-size="11.5" '
                 f'fill="{FG}">{esc(text)}</text>')
        cx += tw(text, 11.5) + 30 + 14

    # ---------- 右：8 项不判定 ----------
    rx = W - PAD - 330
    p.append(f'<line x1="{rx - 22}" y1="{TITLE_H + 26}" x2="{rx - 22}" '
             f'y2="{leg_y + 8}" stroke="{EDGE}" stroke-width="1"/>')
    p.append(f'<text x="{rx}" y="{num_y}" class="sans" font-size="56" font-weight="700" '
             f'fill="{MUTED}" letter-spacing="-1">{len(names)}</text>')
    p.append(f'<text x="{rx + 50}" y="{num_y}" class="sans" font-size="17" '
             f'fill="{MUTED}">{esc(T["n_refuse"])}</text>')

    for i, name in enumerate(names):
        col_i, row_i = divmod(i, 4)
        x = rx + col_i * 168
        y = band_y + 16 + row_i * 22
        p.append(f'<rect x="{x}" y="{y - 9}" width="7" height="11" rx="2" '
                 f'fill="none" stroke="{EDGE}" stroke-width="1.2" stroke-dasharray="2 2"/>'
                 f'<text x="{x + 15}" y="{y}" class="sans" font-size="11" '
                 f'fill="{MUTED}">{esc(name)}</text>')

    # ---------- 结论行（要在右栏最后一行之下，别压字）----------
    right_bottom = band_y + 16 + 3 * 22 + 8
    v_y = max(leg_y + 44, right_bottom + 46)
    p.append(f'<line x1="{PAD}" y1="{v_y - 26}" x2="{W - PAD}" y2="{v_y - 26}" '
             f'stroke="{EDGE}" opacity=".7"/>')
    p.append(f'<text x="{PAD}" y="{v_y}" class="mono" font-size="12.5" '
             f'fill="{FG}">{esc(vtext)}</text>')
    # 等宽字体：拉丁约 0.6em，中文约 1em
    vw = sum(12.5 if ord(c) > 0x2E80 else 12.5 * 0.6 for c in vtext)
    p.append(f'<rect x="{PAD + vw + 6:.0f}" y="{v_y - 11}" width="7" height="14" '
             f'fill="{TEAL}" class="cursor"/>')
    if T["note"]:
        p.append(f'<text x="{PAD}" y="{v_y + 20}" class="sans" font-size="10.5" '
                 f'fill="{MUTED}">{esc(T["note"])}</text>')

    h = v_y + (40 if T["note"] else 24) + PAD - 8

    css = f"""
    .mono {{ font-family: {MONO}; }}
    .sans {{ font-family: {SANS}; }}
    @keyframes tick-on {{
      0%, 100% {{ opacity: .34; }}
      14%, 46% {{ opacity: 1; }}
    }}
    @keyframes sweep {{
      0%   {{ transform: translateX(-40px); opacity: 0; }}
      8%   {{ opacity: .9; }}
      70%  {{ opacity: .9; }}
      100% {{ transform: translateX({band_w + 40}px); opacity: 0; }}
    }}
    @keyframes blink {{ 0%, 49% {{ opacity: 1; }} 50%, 100% {{ opacity: 0; }} }}
    @media (prefers-reduced-motion: no-preference) {{
      .tick   {{ animation: tick-on 5s ease-in-out infinite; }}
      .sweep  {{ animation: sweep 5s cubic-bezier(.4,0,.2,1) infinite; }}
      .cursor {{ animation: blink 1.1s steps(1) infinite; }}
    }}
    """
    dots = "".join(
        f'<circle cx="{20 + i * 16}" cy="{TITLE_H / 2}" r="4.5" fill="{c}" opacity=".6"/>'
        for i, c in enumerate(("#f85149", "#d29922", "#3fb950")))
    sweep = (f'<rect x="{lx}" y="{band_y - 8}" width="34" height="{tick_h + 16}" rx="6" '
             f'fill="url(#beam)" class="sweep"/>')

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{h}" '
        f'viewBox="0 0 {W} {h}" role="img" '
        f'aria-label="attest readiness overview: {total} criteria in three tiers '
        f'and {len(names)} things it refuses to judge">\n'
        f'<style>{css}</style>\n'
        f'<defs>'
        f'<radialGradient id="glow"><stop offset="0" stop-color="{TEAL}" stop-opacity=".13"/>'
        f'<stop offset="1" stop-color="{TEAL}" stop-opacity="0"/></radialGradient>'
        f'<linearGradient id="beam" x1="0" x2="1">'
        f'<stop offset="0" stop-color="{TEAL}" stop-opacity="0"/>'
        f'<stop offset=".5" stop-color="{TEAL}" stop-opacity=".28"/>'
        f'<stop offset="1" stop-color="{TEAL}" stop-opacity="0"/></linearGradient>'
        f'</defs>\n'
        f'<rect width="{W}" height="{h}" rx="14" fill="{BG}" stroke="{EDGE}"/>\n'
        f'<line x1="0" y1="{TITLE_H}" x2="{W}" y2="{TITLE_H}" stroke="{EDGE}" opacity=".7"/>\n'
        f'{dots}\n'
        f'<text x="{PAD + 56}" y="{TITLE_H / 2 + 4}" class="mono" font-size="11.5" '
        f'fill="{MUTED}">{esc(T["cmd"])}</text>\n'
        + "\n".join(p) + f"\n{sweep}\n</svg>\n"
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--lang", choices=("zh", "en", "both"), default="both")
    args = ap.parse_args()
    counts, refuses, verdict = parse(run_readiness())
    print(f"从真实运行读到：{verdict}")
    for lg in (("zh", "en") if args.lang == "both" else (args.lang,)):
        out = OUT_DIR / ("hero-overview.svg" if lg == "zh" else "hero-overview.en.svg")
        svg = render(lg, counts, refuses, verdict)
        out.write_text(svg, encoding="utf-8")
        print(f"已生成 {out.relative_to(ROOT)}（{len(svg) / 1024:.1f} KB）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
