"""Shared theme and time-series rendering for the desktop dashboard."""

from math import ceil, exp, floor

from PIL import Image, ImageDraw, ImageTk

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


def sailboat_mark(master):
    scale = 4
    mark = Image.new("RGBA", (24*scale, 24*scale))
    draw = ImageDraw.Draw(mark)

    def paint(points, color):
        draw.polygon([(round(x*scale), round(y*scale)) for x, y in points], fill=color)

    paint([(11.6,2), (10.9,6), (10.7,9.2), (11,12.3), (11.8,15.2),
           (3.8,15.9), (5.5,13.8), (7.1,11.3), (9.1,7.4)], GREEN)
    paint([(13,4.5), (14.5,6.7), (16.5,9), (18.9,11.5), (21.3,13.8),
           (14.1,14.8), (13.5,12.5), (13.2,9.8)], "#b1f9d2")
    paint([(2,17.9), (6.7,17.8), (11.9,17.5), (17.5,16.7), (22.6,15.4),
           (20.5,18.2), (18.5,19.8), (15.9,20.7), (9.9,21.1), (6.7,20.9), (4.4,20)], GREEN)
    return ImageTk.PhotoImage(mark.resize((24,24), Image.Resampling.LANCZOS), master=master)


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


def plot(canvas, bounds, series, now, duration, limits, unit, *, window, max_gap, response=0, time_marks=()):
    left, top, right, bottom = bounds
    low, high = limits
    if right <= left or bottom <= top or high <= low:
        return
    span = right - left
    origin_x, origin_y = floor(left) - 3, floor(top) - 3
    width, height = ceil(right) - origin_x + 4, ceil(bottom) - origin_y + 4
    background = Image.new("RGB", (width, height), PANEL)
    grid = ImageDraw.Draw(background)
    grid_left, grid_right = round(left) - origin_x, round(right) - origin_x
    grid_top, grid_bottom = round(top) - origin_y, round(bottom) - origin_y
    tick_count = 5 if unit == "%" or low < 0 < high else 4
    for i in range(tick_count):
        ratio = i / (tick_count-1)
        y = bottom - ratio * (bottom - top)
        row = round(y) - origin_y
        grid.line((grid_left, row, grid_right, row), fill=GRID)
        value = low + (high-low)*ratio
        precision = (2 if high-low < .6 else 1) if unit == "V" else 0
        label(canvas, left-8, y, f"{value:.{precision}f}", 10, MUTED, anchor="e", mono=True)
    for fraction, mark in time_marks or ((1/4, ""), (1/2, ""), (3/4, "")):
        x = left + fraction * span
        column = round(x) - origin_x
        for row in range(grid_top, grid_bottom + 1, 7):
            grid.line((column, row, column, min(row + 1, grid_bottom)), fill=GRID)
        if mark:
            label(canvas, x, bottom+17, mark, 10, MUTED, anchor="center")
    label(canvas, left, bottom+17, window, 10, MUTED)
    label(canvas, right, bottom+17, "Now", 10, MUTED, anchor="e")
    scale = 2
    layer = None
    stroke_width = round(2.7 * scale)
    for points, color in series:
        visible = ((t, v) for t, v in points if now-duration <= t <= now)
        for segment in segments(visible, max_gap):
            if layer is None:
                layer = Image.new("RGBA", (width * scale, height * scale))
                drawing = ImageDraw.Draw(layer)
            samples = curve(smooth_values(segment, response), span / duration)
            pixels = [
                (round((left + span*(t-now+duration)/duration - origin_x) * scale),
                 round((bottom - (bottom-top)*(min(high, max(low, v))-low)/(high-low) - origin_y) * scale))
                for t, v in samples
            ]
            if len(pixels) > 1:
                drawing.line(pixels, fill=color, width=stroke_width)
                x, y = pixels[0]
                radius = stroke_width / 2
                drawing.ellipse((x-radius, y-radius, x+radius, y+radius), fill=color)
            x, y = pixels[-1]
            radius = 2.5 * scale
            drawing.ellipse((x-radius, y-radius, x+radius, y+radius), fill=color)
    if layer is not None:
        traces = layer.resize((width, height), Image.Resampling.BOX)
        background.paste(traces, mask=traces.getchannel("A"))
    # Transfer an opaque image so Tk avoids alpha-compositing the whole chart.
    image = ImageTk.PhotoImage(background, master=canvas)
    canvas.create_image(origin_x, origin_y, image=image, anchor="nw")
    if layer is None:
        label(canvas, (left+right)/2, (top+bottom)/2, "No data", 12, MUTED, anchor="center")
    return image
