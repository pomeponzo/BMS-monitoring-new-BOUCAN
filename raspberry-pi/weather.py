"""Regional NOAA GFS wind forecasts and the top-bar Wi-Fi indicator."""
from datetime import datetime, timedelta, timezone
import gzip
import json
import math
from pathlib import Path
from queue import Empty, Queue
import subprocess
from threading import Thread
import time
import tkinter as tk
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from visuals import BG, BLUE, FONT, GREEN, GRID, INK, MUTED, PANEL, RED, label


NOMADS = "https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25.pl"
WIND_COLORS = ("#709bc2", "#7dd9ba", "#ffd08a", "#ff9c9c")
WIND_LIMITS = (10, 20, 30)


class WifiIndicator(tk.Canvas):
    def __init__(self, parent):
        super().__init__(parent, width=36, height=35, bg=PANEL, bd=0, highlightthickness=0)
        self.online = None
        self.results = Queue()
        self.pending = False
        self.next_check = 0
        self.bind("<Configure>", lambda event: self.draw())

    def draw(self):
        self.delete("all")
        color = GREEN if self.online else MUTED
        for radius in (13, 9, 5):
            self.create_arc(18-radius, 24-radius, 18+radius, 24+radius,
                            start=45, extent=90, style="arc", outline=color, width=2)
        self.create_oval(16.5, 22.5, 19.5, 25.5, fill=color, outline=color)
        if self.online is False:
            self.create_line(8, 26, 28, 8, fill=PANEL, width=5)
            self.create_line(8, 26, 28, 8, fill=RED, width=2, capstyle="round")

    def check(self):
        try:
            devices = subprocess.run(["nmcli", "-t", "-f", "TYPE,STATE", "device", "status"],
                                     capture_output=True, text=True, timeout=3, check=True).stdout
            online = False
            if "wifi:connected" in devices.splitlines():
                # Read NetworkManager's state without requesting a privileged probe.
                internet = subprocess.run(["nmcli", "-t", "networking", "connectivity"],
                                          capture_output=True, text=True, timeout=3, check=True).stdout.strip()
                online = internet == "full"
        except (OSError, subprocess.SubprocessError):
            online = False
        self.results.put(online)

    def poll(self):
        try:
            online = self.results.get_nowait()
        except Empty:
            pass
        else:
            self.pending = False
            if self.online != online:
                self.online = online
                self.draw()
        now = time.monotonic()
        if not self.pending and now >= self.next_check:
            self.pending = True
            self.next_check = now + 12
            Thread(target=self.check, daemon=True).start()


def longitude_delta(longitude, origin):
    return (longitude - origin + 180) % 360 - 180


def region_bounds(latitude, longitude):
    west = (longitude - 9) % 360
    east = west + 18
    lon_ranges = [(west, min(east, 360))]
    if east > 360:
        lon_ranges.append((0, east - 360))
    return min(90, latitude + 6), max(-90, latitude - 6), lon_ranges


def download(run, lead, latitude, longitude):
    north, south, ranges = region_bounds(latitude, longitude)
    parts = []
    for west, east in ranges:
        params = urlencode({
            "dir": f"/gfs.{run:%Y%m%d}/{run:%H}/atmos",
            "file": f"gfs.t{run:%H}z.pgrb2.0p25.f{lead:03}",
            "var_UGRD": "on", "var_VGRD": "on", "lev_10_m_above_ground": "on",
            "subregion": "", "leftlon": west, "rightlon": east, "toplat": north, "bottomlat": south,
        })
        with urlopen(Request(f"{NOMADS}?{params}", headers={"User-Agent": "BoucanWeather/1.0"}), timeout=12) as response:
            data = response.read(1_000_001)
        if len(data) > 1_000_000 or not data.startswith(b"GRIB") or not data.endswith(b"7777"):
            raise ValueError("Invalid GRIB response")
        parts.append(data)
    return b"".join(parts)


def read_wind(path):
    result = subprocess.run(["grib_get_data", "-F", "%.4f", "-p", "shortName", str(path)],
                            capture_output=True, text=True, timeout=6, check=True)
    components = {"10u": {}, "10v": {}}
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) == 4 and fields[3] in components:
            latitude, longitude, value = map(float, fields[:3])
            if all(map(math.isfinite, (latitude, longitude, value))):
                components[fields[3]][(latitude, longitude % 360)] = value
    east, north = components.values()
    vectors = [(lat, lon, u, north[(lat, lon)]) for (lat, lon), u in east.items() if (lat, lon) in north]
    if len(vectors) < 16:
        raise ValueError("Missing GRIB wind components")
    return vectors


def forecast(cache, key):
    latitude, longitude, offset = key
    cache.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    ready = now - timedelta(hours=4)
    cycle = ready.replace(hour=ready.hour // 6 * 6, minute=0, second=0, microsecond=0)
    prefix = f"{latitude}_{longitude}_{offset}_"
    for age in (0, 6):
        run = cycle - timedelta(hours=age)
        lead = max(0, math.ceil((now - run).total_seconds() / 3600) + offset)
        path = cache / f"{prefix}{run:%Y%m%d%H}_{lead:03}.grib2"
        if path.is_file():
            try:
                return read_wind(path), run, lead, False
            except (subprocess.CalledProcessError, ValueError):
                path.unlink(missing_ok=True)
        try:
            body = download(run, lead, latitude, longitude)
        except HTTPError as error:
            if error.code == 404:
                continue
            break
        except (URLError, OSError, ValueError):
            break
        temporary = path.with_suffix(".part")
        try:
            temporary.write_bytes(body)
            vectors = read_wind(temporary)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
        for old in cache.glob("*.grib2"):
            if old.stat().st_mtime < now.timestamp() - 4*86400:
                old.unlink(missing_ok=True)
        return vectors, run, lead, False
    for cached in sorted(cache.glob(f"{prefix}*.grib2"), reverse=True):
        try:
            run, lead = cached.stem[len(prefix):].split("_")
            return read_wind(cached), datetime.strptime(run, "%Y%m%d%H").replace(tzinfo=timezone.utc), int(lead), True
        except (OSError, subprocess.SubprocessError, ValueError):
            continue
    raise OSError("GRIB download unavailable")


def load_land():
    path = Path(__file__).with_name("natural-earth-land.json.gz")
    with gzip.open(path, "rt", encoding="utf-8") as source:
        rings = json.load(source)
    return [(min(y for x, y in ring), max(y for x, y in ring), ring) for ring in rings]


class Weather(tk.Frame):
    def __init__(self, parent, cache):
        super().__init__(parent, bg=BG)
        self.cache = cache
        self.land = None
        self.offset = 0
        self.position = None
        self.fix_live = False
        self.results = Queue()
        self.pending = False
        self.requested = None
        self.data_key = None
        self.data = None
        self.next_request = 0
        bar = tk.Frame(self, bg=BG, padx=12, pady=6)
        bar.pack(fill="x")
        self.steps = {}
        for offset, caption in ((0, "Now"), (6, "+6 h"), (12, "+12 h"), (24, "+24 h"), (48, "+48 h")):
            button = self.button(bar, caption, lambda value=offset: self.set_offset(value))
            button.pack(side="left", padx=(0, 4))
            self.steps[offset] = button
        self.button(bar, "Refresh", self.refresh).pack(side="right")
        self.status = tk.Label(bar, text="Waiting for GPS", bg=BG, fg=MUTED, font=(FONT, -12, "bold"))
        self.status.pack(side="left", padx=8)
        self.canvas = tk.Canvas(self, bg=PANEL, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True, padx=12, pady=(0, 8))
        self.canvas.bind("<Configure>", lambda event: self.draw())
        self.set_offset(0)

    def button(self, parent, text, command):
        return tk.Button(parent, text=text, command=command, bg=GRID, fg=INK, relief="flat",
                         bd=0, highlightthickness=0, padx=10, pady=6, font=(FONT, -13, "bold"),
                         activebackground=GREEN, activeforeground=BG, cursor="hand2")

    def set_offset(self, offset):
        self.offset = offset
        for value, button in self.steps.items():
            button.configure(bg=GREEN if value == offset else GRID, fg=BG if value == offset else INK)
        self.poll()

    def refresh(self):
        self.next_request = 0
        self.poll()

    def load(self, key):
        try:
            data = forecast(self.cache, key)
            self.results.put((key, data, None))
        except FileNotFoundError:
            self.results.put((key, None, "GRIB decoder unavailable"))
        except (OSError, subprocess.SubprocessError, ValueError):
            self.results.put((key, None, "GRIB forecast unavailable"))

    def update_position(self, position):
        changed = self.fix_live != (position is not None)
        self.fix_live = position is not None
        if position is not None:
            if self.position is None or math.hypot(position[0]-self.position[0],
                                                   longitude_delta(position[1], self.position[1])) > .04:
                self.position = position
                changed = True
        if changed:
            self.draw()
        self.poll()

    def poll(self):
        if self.position is None:
            return
        key = (round(self.position[0]), round(self.position[1]), self.offset)
        try:
            returned, data, error = self.results.get_nowait()
        except Empty:
            pass
        else:
            self.pending = False
            if returned == key:
                if data is not None:
                    self.data, self.data_key = data, key
                    _, run, lead, cached = data
                    valid = run + timedelta(hours=lead)
                    self.status.configure(text=f"NOAA GFS · {valid:%d %b %H:%M} UTC" + (" · Cached" if cached else ""))
                    self.next_request = time.monotonic() + 1200
                else:
                    if self.data_key == key:
                        _, run, lead, _ = self.data
                        valid = run + timedelta(hours=lead)
                        self.status.configure(text=f"Cached GFS · {valid:%d %b %H:%M} UTC")
                    else:
                        self.status.configure(text=error)
                    self.next_request = time.monotonic() + 90
                self.draw()
            else:
                self.next_request = 0
        if not self.pending and (self.requested != key or time.monotonic() >= self.next_request):
            self.requested, self.pending = key, True
            self.status.configure(text="Loading GRIB forecast")
            Thread(target=self.load, args=(key,), daemon=True).start()
            self.draw()

    def draw(self):
        canvas = self.canvas
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width < 100 or height < 100:
            return
        canvas.delete("all")
        if self.position is None:
            label(canvas, width/2, height/2, "Waiting for GPS", 18, MUTED, anchor="center")
            return
        if self.land is None:
            self.land = load_land()
        latitude, longitude = self.position
        cosine = max(.20, math.cos(math.radians(latitude)))
        scale = max(width/(15*cosine), height/10)
        xscale = scale*cosine
        lon_span, lat_span = width/(2*xscale), height/(2*scale)

        def project(lat, lon):
            return width/2+longitude_delta(lon, longitude)*xscale, height/2-(lat-latitude)*scale

        for lat in range(math.ceil(latitude-lat_span), math.floor(latitude+lat_span)+1):
            _, y = project(lat, longitude)
            canvas.create_line(0, y, width, y, fill=GRID)
        for lon in range(math.ceil(longitude-lon_span), math.floor(longitude+lon_span)+1):
            x, _ = project(latitude, lon)
            canvas.create_line(x, 0, x, height, fill=GRID)
        for south, north, ring in self.land:
            if north < latitude-lat_span or south > latitude+lat_span:
                continue
            points = [project(y, x) for x, y in ring]
            xs = [x for x, y in points]
            if min(xs) < width and max(xs) > 0 and max(xs)-min(xs) < 180*xscale:
                canvas.create_polygon(points, fill="#243b3a", outline="#44635e")
        if self.data and self.data_key == self.requested:
            separation = 2 if min(scale, xscale) >= 62 else 4
            for lat, lon, u, v in self.data[0]:
                if round(lat*4) % separation or round(lon*4) % separation:
                    continue
                x, y = project(lat, lon)
                if not (14 < x < width-14 and 14 < y < height-14):
                    continue
                speed = math.hypot(u,v)
                knots = speed * 1.94384
                color = WIND_COLORS[sum(knots >= limit for limit in WIND_LIMITS)]
                if speed < .2:
                    canvas.create_oval(x-2, y-2, x+2, y+2, outline=color)
                else:
                    extent = min(13, 5+knots*.22)
                    dx, dy = u/speed*extent, -v/speed*extent
                    canvas.create_line(x-dx, y-dy, x+dx, y+dy, arrow="last",
                                       arrowshape=(7,8,3), width=2, fill=color)
        cx, cy = width/2, height/2
        canvas.create_oval(cx-10, cy-10, cx+10, cy+10, outline=INK, width=2)
        canvas.create_oval(cx-3, cy-3, cx+3, cy+3, fill=BLUE if self.fix_live else MUTED, outline=BG)
        if not self.fix_live:
            label(canvas, cx, cy+22, "Last GPS fix", 11, INK, anchor="center")
        canvas.create_rectangle(10, height-51, 328, height-10, fill=BG, outline=GRID)
        label(canvas, 20, height-39, "Wind at 10 m · kn", 11, MUTED, bold=True)
        for i, text in enumerate(("<10", "10–19", "20–29", "30+")):
            x = 20+i*76
            canvas.create_line(x, height-22, x+13, height-22, fill=WIND_COLORS[i], width=3)
            label(canvas, x+18, height-22, text, 11)
