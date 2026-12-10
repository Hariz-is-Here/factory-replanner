from markupsafe import Markup, escape


def text_at(x: float, y: float, words: str, anchor: str = "middle") -> str:
    return f'<text x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}">{escape(words)}</text>'


def column(x: float, width: float, top: float, bottom: float, css: str) -> str:
    height = bottom - top
    if height <= 0:
        return ""
    r = min(4.0, height, width / 2)
    return (
        f'<path class="{css}" d="M{x:.1f} {bottom:.1f} V{top + r:.1f} Q{x:.1f} {top:.1f} {x + r:.1f} {top:.1f}'
        f' H{x + width - r:.1f} Q{x + width:.1f} {top:.1f} {x + width:.1f} {top + r:.1f} V{bottom:.1f} Z"/>'
    )


def stock_line(material: dict, days: list[int]) -> Markup:
    levels = material["levels"]
    width, height, pad = 200, 44, 6
    top = max([*levels, material["stock"], 1])
    low = min([*levels, 0])
    step = (width - 2 * pad) / max(1, len(levels) - 1)

    def y(value: float) -> float:
        return pad + (height - 2 * pad) * (top - value) / (top - low)

    points = [(pad + i * step, y(level)) for i, level in enumerate(levels)]
    parts = [f'<line class="axis" x1="{pad}" x2="{width - pad}" y1="{y(0):.1f}" y2="{y(0):.1f}"/>']
    parts.append(f'<polyline class="line" points="{" ".join(f"{a:.1f},{b:.1f}" for a, b in points)}"/>')
    parts.append(f'<circle class="dot" cx="{points[-1][0]:.1f}" cy="{points[-1][1]:.1f}" r="4"/>')
    for i, (a, _) in enumerate(points):
        tip = f"Day {days[i]}: {levels[i]:,.0f} left at the end of the day"
        parts.append(f'<rect class="hit" x="{a - step / 2:.1f}" y="0" width="{step:.1f}" height="{height}" data-tip="{escape(tip)}"/>')
    label = f"Expected stock of {material['id']} from day {days[0]} to day {days[-1]}: " + ", ".join(f"{level:,.0f}" for level in levels)
    return Markup(f'<svg class="chart" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="{escape(label)}">{"".join(parts)}</svg>')


def load_columns(station: dict, days: list[int]) -> Markup:
    slot, bar, height, base, top = 34, 20, 120, 98, 10
    width = slot * len(days) + 8
    normal = station["normal"] or 1
    highest = max([normal, *station["load"], *station["capacity"]])

    def y(value: float) -> float:
        return base - (base - top) * value / highest

    parts = []
    for i, day in enumerate(days):
        x = 4 + i * slot + (slot - bar) / 2
        capacity, load = station["capacity"][i], station["load"][i]
        parts.append(column(x, bar, y(capacity), base, "track"))
        parts.append(column(x, bar, y(load), base, "load"))
        if capacity < normal:
            parts.append(text_at(x + bar / 2, y(capacity) - 3 if capacity else base - 4, f"{100 * capacity / normal:.0f}%"))
        parts.append(text_at(x + bar / 2, base + 13, str(day)))
        share = f", {100 * load / capacity:.0f}% full" if capacity else ", no capacity"
        tip = f"Day {day}: {load:,} of {capacity:,} minutes planned{share}"
        parts.append(f'<rect class="hit" x="{4 + i * slot}" y="0" width="{slot}" height="{height}" data-tip="{escape(tip)}"/>')
    parts.append(f'<line class="axis" x1="4" x2="{width - 4}" y1="{base}" y2="{base}"/>')
    label = f"Planned minutes against capacity at {station['id']} by day"
    return Markup(f'<svg class="chart" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="{escape(label)}">{"".join(parts)}</svg>')


def nice_step(top: float) -> float:
    step = 1.0
    while top / step > 4:
        for factor in (2, 2.5, 2):
            step *= factor
            if top / step <= 4:
                break
    return step


def cost_columns(costs: list[dict]) -> Markup:
    slot, bar, height, base, top, left = 28, 18, 190, 160, 14, 52
    width = left + slot * max(len(costs), 8) + 6
    highest = max([c["cost"] for c in costs] + [1])
    step = nice_step(highest)
    scale = (base - top) / highest
    parts, tick = [], 0.0
    while tick <= highest:
        y = base - tick * scale
        parts.append(f'<line class="axis" x1="{left}" x2="{width - 4}" y1="{y:.1f}" y2="{y:.1f}"/>')
        parts.append(text_at(left - 6, y + 4, f"{tick:,.0f}", "end"))
        tick += step
    biggest = max(costs, key=lambda c: c["cost"])["day"] if costs else None
    for i, c in enumerate(costs):
        x = left + i * slot + (slot - bar) / 2
        parts.append(column(x, bar, base - max(0, c["cost"]) * scale, base, "load"))
        parts.append(text_at(x + bar / 2, base + 14, str(c["day"])))
        if c["day"] == biggest:
            parts.append(text_at(x + bar / 2, base - c["cost"] * scale - 4, f"{c['cost']:,.0f}"))
        tip = f"Day {c['day']}: RM {c['cost']:,.0f}"
        parts.append(f'<rect class="hit" x="{left + i * slot}" y="0" width="{slot}" height="{height}" data-tip="{escape(tip)}"/>')
    return Markup(f'<svg class="chart" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="Cost per day in RM">{"".join(parts)}</svg>')
