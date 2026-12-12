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


def card(canvas, x, y, width, height, *, fill=PANEL, outline=GRID, radius=18, tags=()):
    r = min(radius, width / 2, height / 2)
    right, bottom = x + width, y + height
    return canvas.create_polygon(
        x+r, y, right-r, y, right, y, right, y+r, right, bottom-r,
        right, bottom, right-r, bottom, x+r, bottom, x, bottom, x, bottom-r,
        x, y+r, x, y, fill=fill, outline=outline, smooth=True, splinesteps=20, tags=tags,
    )


def blend(a, b, fraction):
    return "#" + "".join(
        f"{round(int(a[i:i+2],16)*(1-fraction)+int(b[i:i+2],16)*fraction):02x}"
        for i in (1, 3, 5)
    )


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
    """Apply a time-based forward/backward low-pass filter within one segment."""
    if response <= 0 or len(points) < 3:
        return points
    values = [points[0][1]]
    for (previous, _), (timestamp, value) in zip(points, points[1:]):
        weight = exp(-(timestamp - previous) / response)
        values.append(weight * values[-1] + (1 - weight) * value)
    for i in range(len(points) - 2, -1, -1):
        weight = exp(-(points[i+1][0] - points[i][0]) / response)
        values[i] = weight * values[i+1] + (1 - weight) * values[i]
    values[0], values[-1] = points[0][1], points[-1][1]
    return [(point[0], value) for point, value in zip(points, values)]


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
        count = max(2, min(32, ceil(step * x_scale / 2)))
        for k in range(count):
            u = k/count
            u2, u3 = u*u, u*u*u
            value = ((2*u3 - 3*u2 + 1)*y + (u3 - 2*u2 + u)*step*tangents[i]
                     + (-2*u3 + 3*u2)*next_y + (u3 - u2)*step*tangents[i+1])
            result.append((x + step*u, min(max(y, next_y), max(min(y, next_y), value))))
    result.append(points[-1])
    return result


def plot(canvas, bounds, series, now, duration, limits, unit, *, window, max_gap, response=0,
         fill_first=True, time_marks=()):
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
    for index, (points, color) in enumerate(series):
        visible = ((t, v) for t, v in points if now-duration <= t <= now)
        for segment in segments(visible, max_gap):
            has_samples = True
            samples = curve(smooth_values(segment, response), span / duration)
            pixels = [(left + span*(t-now+duration)/duration,
                       bottom-(bottom-top)*(min(high, max(low, v))-low)/(high-low)) for t, v in samples]
            coords = [value for point in pixels for value in point]
            if len(pixels) > 1:
                if index == 0 and fill_first and pixels[-1][0]-pixels[0][0] >= span*.10:
                    canvas.create_polygon(pixels[0][0], bottom, *coords, pixels[-1][0], bottom,
                                          fill=blend(PANEL, color, .12), outline="")
                canvas.create_line(*coords, fill=color, width=2.7, capstyle="round", joinstyle="round")
            x, y = pixels[-1]
            canvas.create_oval(x-2.5,y-2.5,x+2.5,y+2.5,fill=color,outline="")
    if not has_samples:
        label(canvas, (left+right)/2, (top+bottom)/2, "No data", 12, MUTED, anchor="center")
