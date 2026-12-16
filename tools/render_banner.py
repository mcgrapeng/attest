#!/usr/bin/env python3
"""把首屏横幅渲染成 SVG（无第三方依赖，字体转路径）。

    python3 tools/render_banner.py            # → skills/attest/assets/banner.svg
    python3 tools/render_banner.py --check    # 过期则退出 1

**这张图讲什么**：attest 的核心不是「跑测试」，而是「把交付就绪度拆成四档证据」。
所以横幅右侧是一份**审计报告的表头** —— 四档证据各自的计数，以及一行结论。
左边是品牌与主张。读者第一眼就该看到：它给的是**证据**，不是裁决。

**为什么数字不是手抄的**：图上写着「1 实测通过 / 6 静态信号 / 18 无信号」，
那是某一次真实运行的计数。判据集合变了而图没重画，图就在说谎 —— 所以这里
跑一次 readiness 取原样输出，从结论行解析。解析不出来就不做图。

**为什么文字转路径**：GitHub 会净化仓库里托管的 SVG，且不会加载外部字体 ——
`font-family` 栈会静默回退成读者机器上碰巧有的字体，转路径才能保证到处一致。

**为什么只用英文**：Geist 不含 CJK 字形。中文页复用同一张图，只改 alt 文本
（与 Spotlight 的做法一致）。中文正文另有 hero-overview.svg 承载。

**为什么有 `<desc>`**：图上的文字是路径（为了渲染一致），机器读不到。那行 desc
是**同一份数字**的可读副本，守卫（test_readme_sync.py）拿它跟实跑比对 ——
数字仍然只有一个来源。

配色与 assets/evidence-kinds.svg 同一套（四档证据的颜色在两张图里必须一致，
否则读者会以为它们说的是不同的东西）。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "skills" / "attest" / "assets" / "banner.svg"

#: 字体从 Spotlight 借：它是本机唯一自托管的西文可变字体，且不随发布物分发
#: （attest 的零第三方依赖承诺不允许把字体打进包）。缺字体时给出可执行的提示。
FONT_DIR = Path("/Users/zhangpeng/workspace/liaohe/Spotlight/frontend/public/fonts")
SANS = "geist-variable.woff2"
MONO = "geist-mono-variable.woff2"

# ── 配色（与 evidence-kinds.svg / hero-overview.svg 同一套）──────────────────
INK = "#0d1117"        # 页面底色
CARD = "#0f1419"      # 抬起的面
EDGE = "#30363d"      # 细线
TEXT = "#e6edf3"      # 主文字
DIM = "#8b949e"       # 次文字
FAINT = "#6e7681"     # 最弱的一层
TEAL = "#39c5cf"      # 静态信号 / 品牌
GREEN = "#3fb950"     # 已实测
AMBER = "#d29922"     # 未实测

_font_cache: dict[str, TTFont] = {}


def load_font(name: str, weight: int) -> TTFont:
    """可变字体钉到一个字重。"""
    key = f"{name}:{weight}"
    if key not in _font_cache:
        path = FONT_DIR / name
        if not path.is_file():
            sys.exit(
                f"找不到字体 {path}\n"
                f"这个脚本借用了 Spotlight 的自托管字体（不随 attest 发布物分发）。\n"
                f"换一个 woff2 放到 {FONT_DIR} 或改 FONT_DIR 即可。"
            )
        f = TTFont(str(path))
        _font_cache[key] = instantiateVariableFont(f, {"wght": weight})
    return _font_cache[key]


def text_path(text: str, *, font: str, weight: int, size: float,
              x: float, y: float, tracking: float = 0.0) -> str:
    """`text` 画成一个 <path>，基线在 `y`，起点在 `x`。

    `tracking` 是 em（CSS letter-spacing 语义）：每个字形之后都加，包括最后一个 ——
    浏览器就是这么算的，光学右边缘才与 CSS 渲染的 wordmark 对得上。

    游标保持在**字体单位**里：字形就是画在这个坐标系下的，外层 `scale()` 一次性
    完成 px 换算。tracking 是 em 相对量，所以这里换算成字体单位（`tracking * upm`）
    而不是 px。
    """
    f = load_font(font, weight)
    upm = f["head"].unitsPerEm
    gs = f.getGlyphSet()
    cmap = f.getBestCmap()
    hmtx = f["hmtx"]
    scale = size / upm

    pen = SVGPathPen(gs)
    cursor = 0.0
    for ch in text:
        gname = cmap.get(ord(ch))
        if gname is None:
            continue
        gs[gname].draw(TransformPen(pen, (1, 0, 0, 1, cursor, 0)))
        cursor += hmtx[gname][0] + tracking * upm
    d = pen.getCommands()
    return (f'<path transform="translate({x:.2f} {y:.2f}) '
            f'scale({scale:.5f} {-scale:.5f})" d="{d}" />')


def mark_group(cx: float, cy: float, size: float) -> str:
    """品牌标记：一枚「判定章」。

    三根刻度线：一根实心（实测通过）、一根半透明（静态信号）、一根琥珀
    （未实测）—— 就是证据的几档颜色本身。attest 的标记不是图形符号，
    是**分类**的图例。
    """
    s = size / 24.0
    return (
        f'<g transform="translate({cx - size / 2:.2f} {cy - size / 2:.2f}) '
        f'scale({s:.5f})">'
        f'<rect width="24" height="24" rx="5" fill="{CARD}" stroke="{EDGE}" '
        f'stroke-width="0.8" />'
        f'<rect x="4.4" y="6.4" width="10.2" height="2.7" rx="0.8" fill="{GREEN}" />'
        f'<rect x="4.4" y="10.65" width="15.2" height="2.7" rx="0.8" fill="{TEAL}" '
        f'opacity="0.55" />'
        f'<rect x="4.4" y="14.9" width="7.6" height="2.7" rx="0.8" fill="{AMBER}" '
        f'opacity="0.55" />'
        f"</g>"
    )


def run_readiness_counts() -> dict[str, int]:
    """跑一次 readiness（自己仓库的 fixture），从结论行解析四档计数。

    **数字不是手抄的**：图上写着「1 实测通过 / 6 静态信号 / 18 无信号」，
    那是某一次真实运行的计数。判据集合变了而图没重画，图就在说谎。
    """
    out = subprocess.run(
        [sys.executable, str(ROOT / "skills/attest/scripts/readiness.py"),
         "src", "--repo", str(ROOT / "fixtures/ts-colocated"), "--json"],
        capture_output=True, text=True, cwd=str(ROOT)).stdout
    try:
        concl = json.loads(out)["conclusion"]
    except Exception as e:
        sys.exit(f"readiness 没有输出结论行，不做图（{e}）")
    need = ("measured_pass", "static_signals", "no_signal", "blocking")
    missing = [k for k in need if k not in concl]
    if missing:
        sys.exit(f"结论行缺字段 {missing}，不做图")
    return {k: concl[k] for k in need}


def gen_banner() -> str:
    """首屏横幅：左边品牌与主张，右边一份审计报告的表头。"""
    W, H = 1280, 360
    pad = 72
    PAPER = TEXT

    counts = run_readiness_counts()

    # 顶栏：眉题 + 一根细线 —— 一页印刷品的框。
    eyebrow = "DELIVERY READINESS · EVIDENCE, NOT VERDICTS"
    eyebrow_d = text_path(eyebrow, font=MONO, weight=500, size=12,
                          x=pad, y=64, tracking=0.24)
    rail = (
        f'<g fill="{PAPER}" opacity="0.5">{eyebrow_d}</g>'
        f'<rect x="{pad}" y="82" width="{W - 2 * pad}" height="1" '
        f'fill="{PAPER}" opacity="0.14" />'
    )

    # 左栏：标记、名字、主张。
    mark = 120
    mark_cx, mark_cy = pad + mark / 2, 138
    word = "attest"
    word_d = text_path(word, font=SANS, weight=700, size=88,
                       x=pad, y=266, tracking=-0.035)
    tagline = "Turns a coverage percentage into an auditable evidence list."
    tagline_d = text_path(tagline, font=SANS, weight=400, size=22,
                          x=pad, y=314, tracking=0.002)
    left = [
        mark_group(mark_cx, mark_cy, mark),
        f'<g fill="{PAPER}">{word_d}</g>',
        f'<g fill="{PAPER}" opacity="0.6">{tagline_d}</g>',
    ]

    # 右栏：审计报告的表头 —— 四档证据各自的计数。
    card_w, card_h = 470, 236
    card_x = W - pad - card_w
    card_y = 62

    head_d = text_path("EVIDENCE", font=MONO, weight=500, size=12,
                       x=card_x + 28, y=card_y + 42, tracking=0.22)
    rows = [
        ("MEASURED", str(counts["measured_pass"]), GREEN),
        ("STATIC SIGNAL", str(counts["static_signals"]), TEAL),
        ("NOT MEASURED", str(counts["no_signal"]), AMBER),
    ]
    row_y = card_y + 86
    row_gap = 52
    row_svg = []
    for i, (label, value, colour) in enumerate(rows):
        y = row_y + i * row_gap
        label_d = text_path(label, font=MONO, weight=500, size=12.5,
                            x=card_x + 28, y=y, tracking=0.12)
        value_d = text_path(value, font=MONO, weight=600, size=20,
                            x=card_x + 300, y=y + 1)
        row_svg.append(
            f'<g fill="{PAPER}" opacity="0.5">{label_d}</g>'
            f'<g fill="{colour}">{value_d}</g>'
        )
        if i < len(rows) - 1:
            row_svg.append(
                f'<rect x="{card_x + 28}" y="{y + 18}" width="{card_w - 56}" height="1" '
                f'fill="{PAPER}" opacity="0.12" />'
            )

    # 结论条：不是裁决，是「本次运行没有阻塞项」这一条事实。
    concl_y = row_y + 2 * row_gap + 30
    concl_label = text_path("VERDICT LINE", font=MONO, weight=500, size=11,
                            x=card_x + 28, y=concl_y, tracking=0.14)
    concl_value = text_path(
        f"{counts['blocking']} blocking  ·  {counts['no_signal']} with no signal",
        font=MONO, weight=600, size=15, x=card_x + 150, y=concl_y)
    concl = [
        f'<rect x="{card_x + 28}" y="{concl_y - 26}" width="{card_w - 56}" height="1" '
        f'fill="{PAPER}" opacity="0.12" />',
        f'<g fill="{PAPER}" opacity="0.45">{concl_label}</g>',
        f'<g fill="{GREEN}">{concl_value}</g>',
    ]

    card = [
        f'<rect x="{card_x}" y="{card_y}" width="{card_w}" height="{card_h}" rx="10" '
        f'fill="{CARD}" stroke="{EDGE}" stroke-width="1" />',
        f'<g fill="{PAPER}" opacity="0.45">{head_d}</g>',
        f'<rect x="{card_x + 28}" y="{card_y + 58}" width="{card_w - 56}" height="1" '
        f'fill="{PAPER}" opacity="0.12" />',
        *row_svg,
        *concl,
    ]

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" '
        f'width="{W}" height="{H}" role="img" '
        f'aria-label="attest — turns a coverage percentage into an auditable evidence list.">'
        f"<title>attest — turns a coverage percentage into an auditable evidence list.</title>"
        # 图上的数字是路径（转路径才能保证到处渲染一致）⇒ 机器读不到。
        # 这行 desc 是**同一份数字**的可读副本，守卫拿它跟实跑比对 ——
        # 数字仍然只有一个来源（run_readiness_counts）。
        f"<desc>measured_pass={counts['measured_pass']} "
        f"static_signals={counts['static_signals']} "
        f"no_signal={counts['no_signal']} "
        f"blocking={counts['blocking']}</desc>"
        f'<rect width="{W}" height="{H}" fill="{INK}" />'
        + rail
        + "".join(left)
        + "".join(card)
        + "</svg>\n"
    )


def main() -> int:
    new = gen_banner()
    if "--check" in sys.argv:
        old = OUT.read_text(encoding="utf-8") if OUT.is_file() else ""
        if old != new:
            print(f"{OUT.relative_to(ROOT)} 过期了 —— 跑 python3 tools/render_banner.py",
                  file=sys.stderr)
            return 1
        print("banner 是最新的")
        return 0
    OUT.write_text(new, encoding="utf-8")
    print(f"已写 {OUT.relative_to(ROOT)}（{len(new)} 字节）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
