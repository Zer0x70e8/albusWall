#
"""从**真图**里读配色：主色统计 / 面板渐变 / 每行文字与底色的对比度。

上一步（measure_settings_page.py）是按主题声明的色值估算，容易被"半透明叠在模糊
背景上"骗到。这一支只读 PNG：先看整页到底画了什么色，再在每一行里找"底色"与
"最亮的字"，直接算对比度。

跑法::

    .venv/bin/python prototypes/diagnostics/analyze_shots.py ./.shots/settings-page.png
"""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

from PySide6.QtGui import QColor, QImage


def luminance(color: QColor) -> float:
    def channel(value: int) -> float:
        srgb = value / 255
        return srgb / 12.92 if srgb <= 0.03928 else ((srgb + 0.055) / 1.055) ** 2.4
    return 0.2126 * channel(color.red()) + 0.7152 * channel(color.green()) + 0.0722 * channel(color.blue())


def contrast(a: QColor, b: QColor) -> float:
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def main() -> int:
    path = Path(sys.argv[1] if len(sys.argv) > 1 else ".shots/settings-page.png")
    image = QImage(str(path))
    if image.isNull():
        print("cannot read", path)
        return 1
    width, height = image.width(), image.height()
    print(f"{path}  {width}x{height}")

    # ---- 主色统计 ----------------------------------------------------
    counts = Counter()
    opaque = 0
    for y in range(0, height, 2):
        for x in range(0, width, 2):
            color = image.pixelColor(x, y)
            if color.alpha() < 8:
                continue
            opaque += 1
            counts[(color.red() // 8 * 8, color.green() // 8 * 8,
                    color.blue() // 8 * 8, color.alpha() // 32 * 32)] += 1
    total = sum(counts.values())
    print(f"非透明取样 {opaque} / {((height + 1) // 2) * ((width + 1) // 2)}"
          f"  ({total} 计入色桶)")
    print("主色 top12 (rgb, alpha, 占比):")
    for (r, g, b, a), n in counts.most_common(12):
        print(f"  rgba({r:3d},{g:3d},{b:3d},{a:3d})  {n / total:6.2%}")

    # ---- 面板背景随 y 的变化（在 x=8 这一列，避开内容）---------------
    print("\n面板底色采样（x=6 这一列，自上而下）:")
    for y in range(4, height, max(1, height // 24)):
        color = image.pixelColor(6, y)
        print(f"  y={y:4d}  rgba={color.getRgb()}")

    # ---- 从几张图里的"行"读文字对比度 -------------------------------
    # 行高 40、表格从 y≈88 开始、页面内 margin 18
    print("\n逐行：底色(众数) / 最亮文字 / 对比度:")
    grid_top, grid_left, grid_right = 88, 18, 18 + 1144
    row_height = 40
    for index in range(0, 15):
        top = grid_top + index * row_height
        if top + row_height > height:
            break
        row_counts: Counter = Counter()
        brightest = QColor(0, 0, 0)
        for y in range(top + 2, top + row_height - 2):
            for x in range(grid_left + 6, grid_right - 10):
                color = image.pixelColor(x, y)
                if color.alpha() < 120:
                    continue
                row_counts[(color.red(), color.green(), color.blue())] += 1
                if luminance(color) > luminance(brightest):
                    brightest = color
        if not row_counts:
            print(f"  row {index:2d}: 空")
            continue
        (r, g, b), n = row_counts.most_common(1)[0]
        bg = QColor(r, g, b)
        ratio = contrast(brightest, bg)
        flag = "AAA" if ratio >= 7 else ("AA" if ratio >= 4.5 else ("AA-large" if ratio >= 3 else "低"))
        print(f"  row {index:2d} y={top:4d}  bg=({r:3d},{g:3d},{b:3d}) {n / (row_height * 1120):5.1%} "
              f" ink=#{brightest.red():02x}{brightest.green():02x}{brightest.blue():02x} "
              f" ratio={ratio:4.2f}:1 {flag}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
