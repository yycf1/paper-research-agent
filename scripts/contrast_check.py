#!/usr/bin/env python
"""明暗双主题的对比度自检（WCAG 2.1）。

只校验设计 token 层的配对，不遍历 DOM —— token 统一后，页面文字颜色只有这几种来源，
把配对卡住比逐个元素截图目视可靠得多。

用法：
    python scripts/contrast_check.py            # 打印表格
    python scripts/contrast_check.py --strict   # 不达标返回非零（可挂 CI）
"""

from __future__ import annotations

import argparse
import pathlib
import re
import sys

CSS = pathlib.Path(__file__).resolve().parent.parent / "web" / "src" / "index.css"


def _block(text: str, selector: str) -> str:
    """取某个选择器的 {...} 内容（只看第一个匹配）。"""
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", text)
    if not m:
        raise SystemExit(f"找不到选择器 {selector}")
    return m.group(1)


def _vars(block: str) -> dict[str, str]:
    return {
        k.strip(): v.strip()
        for k, v in re.findall(r"--([\w-]+)\s*:\s*([^;]+);", block)
    }


def _rgb(value: str) -> tuple[float, float, float, float]:
    """hex 或 rgb()/rgba() → (r, g, b, a)，分量为 0-255 与 0-1。"""
    v = value.strip()
    if v.startswith("#"):
        h = v[1:]
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 1.0)
    m = re.match(r"rgba?\(([^)]+)\)", v)
    if not m:
        raise ValueError(f"无法解析颜色 {value}")
    parts = [p.strip() for p in m.group(1).replace("/", " ").split(",")]
    r, g, b = (float(parts[i]) for i in range(3))
    a = float(parts[3]) if len(parts) > 3 else 1.0
    return (r, g, b, a)


def _over(fg: str, bg: str) -> tuple[float, float, float]:
    """把可能带 alpha 的前景叠到不透明背景上。"""
    fr, fg_, fb, fa = _rgb(fg)
    br, bg_, bb, _ = _rgb(bg)
    return (
        fr * fa + br * (1 - fa),
        fg_ * fa + bg_ * (1 - fa),
        fb * fa + bb * (1 - fa),
    )


def _luminance(rgb: tuple[float, float, float]) -> float:
    def ch(c: float) -> float:
        c = c / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (ch(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(fg: str, bg: str) -> float:
    """前景若半透明，先与背景合成再算，避免把 rgba 白字算成满分。"""
    solid_bg = bg if _rgb(bg)[3] == 1 else "#ffffff"
    lf = _luminance(_over(fg, solid_bg))
    lb = _luminance(_over(bg, solid_bg))
    hi, lo = max(lf, lb), min(lf, lb)
    return (hi + 0.05) / (lo + 0.05)


# (前景, 背景, 用途, 阈值)
PAIRS = [
    ("text", "bg", "正文 / 页面底色", 4.5),
    ("text", "panel", "正文 / 卡片", 4.5),
    ("muted", "bg", "辅助文字 / 页面底色", 4.5),
    ("muted", "panel", "辅助文字 / 卡片", 4.5),
    ("muted", "panel-2", "辅助文字 / 次级面", 4.5),
    ("accent-2", "panel", "链接与激活态 / 卡片", 4.5),
    ("green", "green-soft", "就绪徽标", 3.0),
    ("red", "red-soft", "失败徽标", 3.0),
    ("yellow", "yellow-soft", "警告徽标", 3.0),
    ("purple", "purple-soft", "已分析徽标", 3.0),
    ("accent", "accent-soft", "强调徽标", 3.0),
]


def check(theme: dict[str, str], label: str) -> list[tuple[str, str, float, float, bool]]:
    rows = []
    for fg_key, bg_key, use, threshold in PAIRS:
        if fg_key not in theme or bg_key not in theme:
            continue
        fg = f"--{fg_key}"
        bg = f"--{bg_key}"
        # soft 底色带 alpha，合成到对应实色上才算真实观感
        base_value = theme.get("panel", "#ffffff") if "soft" in bg_key else "#ffffff"
        value = contrast(theme[fg_key], _blend_target(theme[bg_key], base_value))
        rows.append((label, f"{fg} on {bg}", value, threshold, value >= threshold))
    return rows


def _blend_target(fg_value: str, base_value: str) -> str:
    """把 rgba 的 soft 底色先合成到卡片底色，得到一个不透明色用于计算。"""
    r, g, b, a = _rgb(fg_value)
    br, bg_, bb, _ = _rgb(base_value)
    return "rgb({}, {}, {})".format(
        round(r * a + br * (1 - a)),
        round(g * a + bg_ * (1 - a)),
        round(b * a + bb * (1 - a)),
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--strict", action="store_true", help="有不达标项时返回非零退出码")
    args = ap.parse_args()

    text = CSS.read_text(encoding="utf-8")
    themes = {
        "dark": _vars(_block(text, ":root")),
        "light": _vars(_block(text, '[data-theme="light"]')),
    }

    all_rows = []
    for name, theme in themes.items():
        all_rows.extend(check(theme, name))

    print(f"{'主题':<6}{'配对':<34}{'对比度':>8}{'要求':>8}  结论")
    print("-" * 72)
    failed = 0
    for label, pair, value, threshold, ok in all_rows:
        if not ok:
            failed += 1
        print(f"{label:<6}{pair:<34}{value:>8.2f}{threshold:>8.1f}  {'通过' if ok else '不足'}")

    print("-" * 72)
    print(f"共 {len(all_rows)} 项，不达标 {failed} 项")

    if args.strict and failed:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
