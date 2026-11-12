"""Small server-rendered SVG charts with no external assets."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime


def line_chart(
    points: Iterable[tuple[datetime, float]],
    *,
    width: int = 820,
    height: int = 210,
    padding: int = 18,
) -> dict[str, object]:
    rows = [(when, float(value)) for when, value in points]
    if not rows:
        return {"empty": True, "width": width, "height": height, "labels": []}
    values = [value for _, value in rows]
    maximum = max(values) or 1.0
    inner_w = width - padding * 2
    inner_h = height - padding * 2
    step = inner_w / max(1, len(rows) - 1)
    coords = [
        (
            padding + index * step,
            padding + inner_h - (value / maximum) * inner_h,
        )
        for index, value in enumerate(values)
    ]
    line = " ".join(
        f"{'M' if index == 0 else 'L'} {x:.2f},{y:.2f}" for index, (x, y) in enumerate(coords)
    )
    area = (
        f"M {coords[0][0]:.2f},{height - padding:.2f} "
        + " ".join(f"L {x:.2f},{y:.2f}" for x, y in coords)
        + f" L {coords[-1][0]:.2f},{height - padding:.2f} Z"
    )
    label_indexes = sorted({0, len(rows) // 4, len(rows) // 2, 3 * len(rows) // 4, len(rows) - 1})
    labels = [
        {
            "x": coords[index][0],
            "label": rows[index][0].strftime("%H:%M"),
        }
        for index in label_indexes
    ]
    return {
        "empty": False,
        "width": width,
        "height": height,
        "padding": padding,
        "line": line,
        "area": area,
        "labels": labels,
        "maximum": maximum,
        "last": values[-1],
        "last_x": coords[-1][0],
        "last_y": coords[-1][1],
    }


def bar_chart(
    points: Iterable[tuple[datetime, float]],
    *,
    width: int = 820,
    height: int = 200,
    padding: int = 18,
) -> dict[str, object]:
    rows = [(when, float(value)) for when, value in points]
    if not rows:
        return {"empty": True, "width": width, "height": height, "bars": []}
    maximum = max([abs(value) for _, value in rows] or [1.0]) or 1.0
    inner_w = width - padding * 2
    inner_h = height - padding * 2
    slot = inner_w / len(rows)
    bar_w = max(6.0, slot * 0.62)
    zero_y = padding + inner_h / 2
    bars = []
    for index, (when, value) in enumerate(rows):
        magnitude = abs(value) / maximum * (inner_h / 2)
        x = padding + index * slot + (slot - bar_w) / 2
        y = zero_y - magnitude if value >= 0 else zero_y
        bars.append(
            {
                "x": x,
                "y": y,
                "w": bar_w,
                "h": max(1.0, magnitude),
                "tone": "positive" if value >= 0 else "negative",
                "label": when.strftime("%b %d"),
                "value": value,
            },
        )
    return {
        "empty": False,
        "width": width,
        "height": height,
        "padding": padding,
        "zero_y": zero_y,
        "bars": bars,
        "maximum": maximum,
    }
