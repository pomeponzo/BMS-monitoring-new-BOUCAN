"""Shared theme and time-series rendering for the desktop dashboard."""

from math import ceil, exp

BG = "#0b1119"
PANEL = "#131d29"
HERO = "#152523"
INK = "#f0f5f9"
MUTED = "#9baec1"
GRID = "#263748"
GREEN = "#7cf2bb"
AMBER = "#ffcc80"
BLUE = "#8ebeff"
RED = "#ff9c9c"
FONT = "DejaVu Sans"
MONO = "DejaVu Sans Mono"


def label(canvas, x, y, value, size=11, color=INK, *, anchor="w", bold=False, mono=False, tags=()):
    return canvas.create_text(
        x, y, text=value, anchor=anchor, fill=color, tags=tags,
        font=(MONO if mono else FONT, -max(9, round(size)), "bold" if bold else "normal"),
    )


def card(canvas, x, y, width, height, *, fill=PANEL, outline=GRID, tags=()):
    return canvas.create_rectangle(x, y, x+width, y+height, fill=fill, outline=outline, tags=tags)


def segments(points, max_gap):
    current = []
    for point in points:
        if current and point[0] <= current[-1][0]:
            if point[0] == current[-1][0]:
                current[-1] = point
            continue
        if current and point[0] - current[-1][0] > max_gap:
            yield current
            current = []
        current.append(point)
    if current:
        yield current


def smooth_values(points, response):
    """Average neighboring samples with symmetric time decay within one segment."""
    if response <= 0 or len(points) < 3:
        return points
    past = [(points[0][1], 1.0)]
    for (previous, _), (timestamp, value) in zip(points, points[1:]):
        decay = exp(-(timestamp - previous) / response)
        total, weight = past[-1]
        past.append((value + decay * total, 1 + decay * weight))

    future_total = future_weight = 0.0
    total, weight = past[-1]
    result = [(points[-1][0], total / weight)]
    for i in range(len(points) - 2, -1, -1):
        timestamp, _ = points[i]
        following, following_value = points[i+1]
        decay = exp(-(following - timestamp) / response)
        future_total = decay * (following_value + future_total)
        future_weight = decay * (1 + future_weight)
        total, weight = past[i]
        result.append((timestamp, (total + future_total) / (weight + future_weight)))
    result.reverse()
    return result


def curve(points, x_scale):
    """Shape-preserving cubic interpolation using the actual sample intervals."""
    if len(points) < 2:
        return points
    steps = [b[0] - a[0] for a, b in zip(points, points[1:])]
    slopes = [(b[1] - a[1]) / step for a, b, step in zip(points, points[1:], steps)]
    tangents = [slopes[0]]
    for i, (left, right) in enumerate(zip(slopes, slopes[1:])):
        if left * right <= 0:
            tangents.append(0)
        else:
            a, b = steps[i], steps[i+1]
            tangents.append(3 * (a + b) / ((a + 2*b)/left + (2*a + b)/right))
    tangents.append(slopes[-1])
    result = []
    for i, ((x, y), (_, next_y), step) in enumerate(zip(points, points[1:], steps)):
        count = max(1, min(32, ceil(step * x_scale / 2)))
        for k in range(count):
            u = k/count
            u2, u3 = u*u, u*u*u
            value = ((2*u3 - 3*u2 + 1)*y + (u3 - 2*u2 + u)*step*tangents[i]
                     + (-2*u3 + 3*u2)*next_y + (u3 - u2)*step*tangents[i+1])
            result.append((x + step*u, min(max(y, next_y), max(min(y, next_y), value))))
    result.append(points[-1])
    return result


def plot(canvas, bounds, series, now, duration, limits, unit, *, window, max_gap, response=0, time_marks=()):
    left, top, right, bottom = bounds
    low, high = limits
    if right <= left or bottom <= top or high <= low:
        return
    span = right - left
    tick_count = 5 if unit == "%" or low < 0 < high else 4
    for i in range(tick_count):
        ratio = i / (tick_count-1)
        y = bottom - ratio * (bottom - top)
        canvas.create_line(left, y, right, y, fill=GRID)
        value = low + (high-low)*ratio
        precision = (2 if high-low < .6 else 1) if unit == "V" else 0
        label(canvas, left-8, y, f"{value:.{precision}f}", 10, MUTED, anchor="e", mono=True)
    for fraction, mark in time_marks or ((1/4, ""), (1/2, ""), (3/4, "")):
        x = left + fraction * span
        canvas.create_line(x, top, x, bottom, fill=GRID, dash=(2, 5))
        if mark:
            label(canvas, x, bottom+17, mark, 10, MUTED, anchor="center")
    label(canvas, left, bottom+17, window, 10, MUTED)
    label(canvas, right, bottom+17, "Now", 10, MUTED, anchor="e")
    has_samples = False
    for points, color in series:
        visible = ((t, v) for t, v in points if now-duration <= t <= now)
        for segment in segments(visible, max_gap):
            has_samples = True
            samples = curve(smooth_values(segment, response), span / duration)
            pixels = [(left + span*(t-now+duration)/duration,
                       bottom-(bottom-top)*(min(high, max(low, v))-low)/(high-low)) for t, v in samples]
            coords = [value for point in pixels for value in point]
            if len(pixels) > 1:
                canvas.create_line(*coords, fill=color, width=2.7, capstyle="round", joinstyle="round")
            x, y = pixels[-1]
            canvas.create_oval(x-2.5,y-2.5,x+2.5,y+2.5,fill=color,outline="")
    if not has_samples:
        label(canvas, (left+right)/2, (top+bottom)/2, "No data", 12, MUTED, anchor="center")
