"""Dependency-free SVG chart primitives. Output is deterministic (fixed number formatting)."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from html import escape

PALETTE = ("var(--c1)", "var(--c2)", "var(--c3)", "var(--c4)", "var(--c5)", "var(--c6)")


def _f(x: float) -> str:
    return f"{x:.1f}"


def nice_max(value: float) -> float:
    if value <= 0:
        return 1.0
    magnitude = 10 ** (len(str(int(value))) - 1) if value >= 1 else 1
    for step in (1, 2, 2.5, 5, 10):
        if value <= step * magnitude:
            return step * magnitude
    return 10 * magnitude  # pragma: no cover


def line_chart(series: Mapping[str, Sequence[tuple[str, float]]], *, width: int = 420, height: int = 170,
               y_max: float | None = None, percent: bool = False, title: str = "") -> str:
    """Draw one or more lines. ``series`` maps a legend name to ``(x_label, value)`` points."""
    all_points = [p for pts in series.values() for p in pts]
    label = escape(title or "chart")
    if not all_points:
        return (f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="{label}: no data">'
                f'<text x="{width // 2}" y="{height // 2}" text-anchor="middle" class="muted">No data yet</text></svg>')
    left, right, top, bottom = 38, 10, 8, 24
    xs = sorted({x for x, _ in all_points})
    top_value = y_max if y_max is not None else nice_max(max(v for _, v in all_points))
    if percent:
        top_value = 1.0
    elif all(float(v).is_integer() for _, v in all_points):
        top_value = max(4.0, top_value)  # counts get whole-number ticks (0,1,2,3,4 ...)
    pw, ph = width - left - right, height - top - bottom

    def sx(x: str) -> float:
        return left + (pw * xs.index(x) / (len(xs) - 1) if len(xs) > 1 else pw / 2)

    def sy(v: float) -> float:
        return top + ph - ph * min(max(v, 0.0), top_value) / top_value

    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="{label}">']
    for i in range(5):
        value = top_value * i / 4
        y = sy(value)
        text = f"{value * 100:.0f}%" if percent else f"{value:g}"
        parts.append(f'<line x1="{left}" x2="{width - right}" y1="{_f(y)}" y2="{_f(y)}" class="grid"/>')
        parts.append(f'<text x="{left - 5}" y="{_f(y + 3.5)}" text-anchor="end" class="tick">{text}</text>')
    picks = sorted({0, len(xs) // 2, len(xs) - 1})
    for idx in picks:
        # Anchor the end labels inward so they are never clipped by the viewBox edge.
        anchor = "start" if idx == 0 and len(xs) > 1 else "end" if idx == len(xs) - 1 and len(xs) > 1 else "middle"
        x = sx(xs[idx]) + (-4 if anchor == "start" else 4 if anchor == "end" else 0)
        parts.append(f'<text x="{_f(x)}" y="{height - 6}" text-anchor="{anchor}" class="tick">'
                     f"{escape(xs[idx][5:])}</text>")
    for n, (name, pts) in enumerate(series.items()):
        if not pts:
            continue
        colour = PALETTE[n % len(PALETTE)]
        coords = [(sx(x), sy(v)) for x, v in pts]
        if len(coords) > 1:
            path = "M" + " L".join(f"{_f(x)} {_f(y)}" for x, y in coords)
            parts.append(f'<path d="{path}" fill="none" stroke="{colour}" stroke-width="1.6">'
                         f"<title>{escape(name)}</title></path>")
        for (x, y), (xl, v) in zip(coords, pts, strict=True):
            tip = f"{name} {xl}: {v * 100:.0f}%" if percent else f"{name} {xl}: {v:g}"
            parts.append(f'<circle cx="{_f(x)}" cy="{_f(y)}" r="2" fill="{colour}">'
                         f"<title>{escape(tip)}</title></circle>")
    parts.append("</svg>")
    return "".join(parts)


def hbar_chart(items: Sequence[tuple[str, float]], *, maximum: float | None = None, percent: bool = False,
               width: int = 420, row: int = 24, label_w: int = 130, title: str = "") -> str:
    """Horizontal bars with the value printed at the end of each bar."""
    label = escape(title or "bars")
    if not items:
        return (f'<svg viewBox="0 0 {width} 40" role="img" aria-label="{label}: no data">'
                f'<text x="{width // 2}" y="24" text-anchor="middle" class="muted">No data yet</text></svg>')
    top = maximum if maximum is not None else max(v for _, v in items) or 1.0
    if percent:
        top = 1.0
    bar_w = width - label_w - 50
    height = row * len(items) + 4
    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="{label}">']
    for i, (name, value) in enumerate(items):
        y = 2 + i * row
        w = bar_w * min(max(value, 0.0), top) / top
        text = f"{value * 100:.0f}%" if percent else f"{value:g}"
        parts.append(f'<text x="0" y="{y + 15}" class="label">{escape(name)}</text>')
        parts.append(f'<rect x="{label_w}" y="{y + 6}" width="{bar_w}" height="8" rx="4" class="track"/>')
        parts.append(f'<rect x="{label_w}" y="{y + 6}" width="{_f(w)}" height="8" rx="4" class="bar"/>')
        parts.append(f'<text x="{label_w + bar_w + 8}" y="{y + 15}" class="label">{text}</text>')
    parts.append("</svg>")
    return "".join(parts)
