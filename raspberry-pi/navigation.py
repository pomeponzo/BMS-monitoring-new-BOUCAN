"""Host the OpenCPN desktop window and translate touchscreen pinch to chart zoom."""
from collections import deque
import math
import mmap
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import tkinter as tk

from visuals import AMBER, BG, BLUE, FONT, GREEN, GRID, HERO, INK, MUTED, PANEL, RED, label


class Pinch:
    def __init__(self):
        self.reset()

    def reset(self):
        self.pair = None
        self.distance = 0
        self.last_step = float("-inf")

    def step(self, contacts, now):
        if len(contacts) != 2:
            self.reset()
            return 0
        pair = tuple(contacts)
        (x1, y1), (x2, y2) = contacts.values()
        distance = math.hypot(x2-x1, y2-y1)
        if pair != self.pair or min(self.distance, distance) < 12:
            self.pair, self.distance = pair, distance
            return 0
        factor = distance / self.distance
        if now-self.last_step < 0.12 or 1/1.18 < factor < 1.18:
            return 0
        self.distance = distance
        self.last_step = now
        return 1 if factor >= 1.18 else -1


class GPSHistory:
    def __init__(self):
        self.samples = deque()

    def update(self, now, speed, course):
        self.samples.append((now, speed, course))
        while self.samples[0][0] < now - 3600:
            self.samples.popleft()

    def readings(self, now):
        if not self.samples or now - self.samples[-1][0] > 3:
            return None, None, None
        speeds, recent, headings = [], [], []
        for stamp, speed, course in self.samples:
            if stamp < now - 3600:
                continue
            if math.isfinite(speed):
                speeds.append(speed)
                if stamp >= now - 15:
                    recent.append(speed)
            if stamp >= now - 10 and math.isfinite(course):
                headings.append(math.radians(course))
        average = sum(speeds) / len(speeds) if speeds and recent else None
        current = sum(recent) / len(recent) if recent else None
        x = sum(math.cos(angle) for angle in headings)
        y = sum(math.sin(angle) for angle in headings)
        course = math.degrees(math.atan2(y, x)) % 360 if math.hypot(x, y) > 1e-6 else None
        if not math.isfinite(self.samples[-1][1]):
            current = average = None
        if not math.isfinite(self.samples[-1][2]):
            course = None
        return current, average, course


class Navigation(tk.Frame):
    def __init__(self, parent):
        super().__init__(parent, bg=BG)
        # The tab fills its parent in either layout. Its children must not resize it
        # when replacing the Anchor grid with the single, full-width chart host.
        self.grid_propagate(False)
        self.rowconfigure(1, weight=1)
        self.columnconfigure((0, 1), weight=1, uniform="navigation")
        self.readouts = {key: tk.StringVar(self, "-") for key in ("solar", "soc", "current")}
        self.host = tk.Frame(self, bg=PANEL, highlightthickness=0)
        self.host.bind("<Configure>", self.resize)
        self.window = None
        self.anchor_socket = None
        self.anchor_mode = False
        self.anchor_state = "offline"
        self.anchor_gps = False
        self.anchor_last = 0
        self.anchor_next_poll = 0
        self.anchor_radius = 0
        self.anchor_error = ""
        self.anchor_error_until = 0
        self.anchor_pending = False
        self.layout_mode = None
        self.layout_due = 0
        self.chart_split = 0
        self.gps = GPSHistory()
        self.gps_live = False
        self.gps_position = None
        self.gps_draw_due = 0
        self.route_active = False
        self.power_card_bounds = None
        self.build_instruments()
        self.build_anchor_panel()
        self.set_anchor_layout(False)
        self.message = tk.Frame(self.host, bg=PANEL)
        self.status = tk.StringVar(self, "Starting OpenCPN…")
        tk.Label(self.message, textvariable=self.status, bg=PANEL, fg=INK,
                 font=(FONT, -14), wraplength=400, justify="center").pack(pady=(0, 10))
        self.retry = tk.Button(self.message, text="Retry", command=self.open,
                               bg=GRID, fg=INK, relief="flat", padx=12, pady=5)
        self.process = None
        self.background = False
        self.display = None
        self.timer = None
        self.started = 0
        self.touch = None
        self.next_touch_probe = 0
        self.evdev = None
        self.contacts = {}
        self.slot = 0
        self.pinch = Pinch()
        self.multitouch = False
        self.context_file = None
        self.context_state = None

    def build_instruments(self):
        pane = self.instruments = tk.Canvas(self, width=404, height=140, bg=PANEL, bd=0, highlightthickness=0)
        pane.create_rectangle(0, 0, 403, 139, outline=GRID)
        pane.create_line(238, 13, 238, 96, fill=GRID)
        pane.create_line(16, 106, 388, 106, fill=GRID)
        label(pane, 16, 23, "SOG", 15, MUTED, bold=True)
        label(pane, 254, 23, "GPS course", 15, MUTED, bold=True)
        self.speed = label(pane, 16, 66, "– kn", 52, GREEN, bold=True)
        self.course = label(pane, 254, 66, "–°", 52, BLUE, bold=True)
        label(pane, 16, 122, "15 sec avrg", 14, MUTED)
        self.hour_speed = label(pane, 388, 122, "1 hr avg  –", 17, INK, anchor="e", bold=True)
        self.route_button = tk.Button(self, text="Create Route", command=lambda: self.send_anchor("route"),
                                      bg=PANEL, fg=BLUE, activebackground=BLUE, activeforeground=BG,
                                      font=(FONT, -16, "bold"), relief="flat", bd=0, padx=12, pady=8,
                                      highlightthickness=1, highlightbackground=BLUE,
                                      disabledforeground=MUTED, cursor="hand2", state="disabled")

    def update_instruments(self, now):
        speed, average, course = self.gps.readings(now) if self.gps_live else (None, None, None)
        for item, reading in (
            (self.speed, f"{speed:.1f} kn" if speed is not None else "– kn"),
            (self.hour_speed, f"1 hr avg  {average:.1f} kn" if average is not None else "1 hr avg  –"),
            (self.course, f"{round(course)%360:03d}°" if course is not None else "–°"),
        ):
            if self.instruments.itemcget(item, "text") != reading:
                self.instruments.itemconfigure(item, text=reading)

    def place_instruments(self):
        if self.anchor_mode:
            self.instruments.place_forget()
            self.route_button.place_forget()
            return
        # The chart's native X11 window can raise itself above any child of the host.
        estimated_split = self.host.winfo_width() * 2 // 3
        split = self.chart_split if abs(self.chart_split - estimated_split) < 32 else estimated_split
        route_x = split + 12
        self.instruments.place(in_=self.host, x=50, y=self.overlay_top(50, self.instruments.winfo_reqwidth()))
        self.route_button.place(in_=self.host, x=route_x,
                                y=self.overlay_top(route_x, self.route_button.winfo_reqwidth()))
        tk.Misc.tkraise(self.instruments, self.host)
        self.route_button.lift(self.host)

    def overlay_top(self, x, width):
        if self.power_card_bounds is not None:
            left, right, bottom = self.power_card_bounds
            root = self.winfo_toplevel()
            x += self.host.winfo_rootx() - root.winfo_rootx()
            if left < x + width and right > x:
                host_top = self.host.winfo_rooty() - root.winfo_rooty()
                return max(42, bottom - host_top + 8)
        return 42

    def set_power_card_bounds(self, left, right, bottom):
        self.power_card_bounds = (left, right, bottom)
        self.place_instruments()

    def build_anchor_panel(self):
        self.energy_panel = tk.Frame(self, bg=BG)

        self.anchor_tools = tk.Frame(self, bg=PANEL, padx=12, pady=9, highlightthickness=1,
                                     highlightbackground=GRID, highlightcolor=GRID)
        heading = tk.Frame(self.anchor_tools, bg=PANEL)
        heading.pack(fill="x", pady=(0, 7))
        icon = tk.Canvas(heading, width=28, height=28, bg=HERO, highlightthickness=0)
        icon.pack(side="left", padx=(0, 8))
        icon.create_oval(11, 4, 17, 10, outline=GREEN, width=2)
        icon.create_line(14, 10, 14, 23, fill=GREEN, width=2)
        icon.create_line(10, 13, 18, 13, fill=GREEN, width=2, capstyle="round")
        icon.create_line(6, 15, 7, 20, 14, 24, 21, 20, 22, 15,
                         fill=GREEN, width=2, smooth=True, capstyle="round")
        tk.Label(heading, text="Anchor Watch", bg=PANEL, fg=INK,
                 font=(FONT, -16, "bold")).pack(side="left")
        self.anchor_caption = tk.Label(heading, text="Waiting for OpenCPN", bg=PANEL, fg=MUTED,
                                       font=(FONT, -12), justify="right", anchor="e")
        self.anchor_caption.pack(side="right", fill="x", expand=True, padx=(10, 0))
        heading.bind("<Configure>", lambda event: self.anchor_caption.configure(
            wraplength=max(65, event.width-163)))

        settings = tk.Frame(self.anchor_tools, bg=PANEL)
        settings.pack(fill="x")
        tk.Label(settings, text="Radius (m)", bg=PANEL, fg=MUTED,
                 font=(FONT, -12, "bold")).pack(side="left")
        self.radius_input = tk.StringVar(self, "50")
        tk.Entry(settings, textvariable=self.radius_input, width=5, justify="center", bg=BG, fg=INK,
                 insertbackground=GREEN, font=(FONT, -15, "bold"), relief="flat", bd=0,
                 highlightthickness=1, highlightbackground=GRID,
                 highlightcolor=GREEN).pack(side="left", padx=(8, 10), ipady=7)
        self.radius_buttons = {}
        for radius in (25, 50, 100):
            preset = tk.Button(settings, text=str(radius), command=lambda value=radius: self.radius_input.set(str(value)),
                               activebackground=HERO, activeforeground=GREEN, relief="flat", bd=0,
                               font=(FONT, -14, "bold"), highlightthickness=1,
                               highlightcolor=GREEN, cursor="hand2", padx=5, pady=7)
            preset.pack(side="left", expand=True, fill="x", padx=(0, 4))
            self.radius_buttons[str(radius)] = preset
        self.radius_input.trace_add("write", self.style_radius_presets)
        self.style_radius_presets()
        self.anchor_button = tk.Button(self.anchor_tools, text="Arm Anchor Watch", command=self.change_anchor,
                                       bg=GRID, fg=BG, disabledforeground=MUTED, relief="flat", bd=0,
                                       highlightthickness=1, highlightbackground=GRID, highlightcolor=INK,
                                       font=(FONT, -16, "bold"), cursor="hand2", pady=9, state="disabled")
        self.anchor_button.pack(fill="x", pady=(8, 0))

    def style_radius_presets(self, *_):
        selected = self.radius_input.get().strip()
        for radius, button in self.radius_buttons.items():
            button.configure(bg=HERO if radius == selected else BG,
                             fg=GREEN if radius == selected else INK,
                             highlightbackground=GREEN if radius == selected else GRID)

    def set_anchor_layout(self, enabled):
        self.anchor_mode = enabled
        self.layout_due = 0
        self.place_instruments()
        if enabled:
            self.energy_panel.grid(row=0, column=0, rowspan=2, sticky="nsew", padx=(12, 4))
            self.anchor_tools.grid(row=0, column=1, sticky="ew", padx=(4, 12), pady=(0, 5))
            self.host.grid(row=1, column=1, columnspan=1, sticky="nsew", padx=(4, 12))
        else:
            self.energy_panel.grid_remove()
            self.anchor_tools.grid_remove()
            self.host.grid(row=1, column=0, columnspan=2, sticky="nsew", padx=12)

    def clear_stale_start_check(self):
        # OpenCPN 5.10.2 writes this marker on startup and removes it on a normal exit.
        marker = Path.home() / ".opencpn" / "startcheck.dat"
        try:
            if marker.is_symlink() or marker.read_bytes() != b"Internal opencpn use\n":
                return
            running = subprocess.run(["pgrep", "-x", "-u", str(os.getuid()), "opencpn"],
                                     capture_output=True, timeout=2)
            if running.returncode == 1:
                marker.unlink(missing_ok=True)
        except (OSError, subprocess.SubprocessError):
            pass

    def launch_opencpn(self, command):
        env = dict(os.environ, GDK_BACKEND="x11")
        pass_fds = []
        library = Path(__file__).resolve().with_name("opencpn_touch_filter.so")
        if library.is_file():
            if self.context_file is None:
                self.context_file = tempfile.TemporaryFile()
                self.context_file.truncate(8)
                self.context_state = mmap.mmap(self.context_file.fileno(), 8)
            fd = self.context_file.fileno()
            env["LD_PRELOAD"] = " ".join(filter(None, (str(library), env.get("LD_PRELOAD"))))
            env["BOUCAN_PINCH_FD"] = str(fd)
            pass_fds.append(fd)
        anchor = library.with_name("opencpn_anchor_5_10_2.so")
        peer = None
        self.close_anchor_socket()
        if os.path.realpath(command) == "/usr/bin/opencpn":
            version = subprocess.run(
                ["dpkg-query", "-W", "-f=${Version}", "opencpn"], check=False,
                capture_output=True, text=True, timeout=2
            ).stdout.strip().split(":")[-1]
            supported = version.startswith("5.10.2+dfsg-")
            if supported and self.process is None:
                self.clear_stale_start_check()
            if supported and anchor.is_file():
                self.anchor_socket, peer = socket.socketpair(type=socket.SOCK_SEQPACKET)
                self.anchor_socket.setblocking(False)
                env["BOUCAN_ORIGINAL_PRELOAD"] = os.environ.get("LD_PRELOAD", "")
                env["LD_PRELOAD"] = " ".join(filter(None, (str(anchor), env.get("LD_PRELOAD"))))
                env["BOUCAN_ANCHOR_FD"] = str(peer.fileno())
                pass_fds.append(peer.fileno())
        try:
            return subprocess.Popen([command], env=env, stdin=subprocess.DEVNULL, pass_fds=pass_fds)
        except OSError:
            self.close_anchor_socket()
            raise
        finally:
            if peer is not None:
                peer.close()

    def update_readouts(self, solar, battery):
        values = {
            "solar": f"{solar:.0f} W" if solar is not None else "–",
            "soc": f"{battery['soc']:.1f}%" if battery else "–",
            "current": f"{battery['current']:+.1f} A" if battery else "–",
        }
        for key, value in values.items():
            if self.readouts[key].get() != value:
                self.readouts[key].set(value)

    def close_anchor_socket(self):
        if self.anchor_socket is not None:
            self.anchor_socket.close()
            self.anchor_socket = None
        if self.anchor_state not in ("armed", "alarm"):
            self.anchor_state = "offline"
        self.anchor_pending = False
        self.anchor_gps = False
        self.gps_live = False
        self.gps_position = None
        self.gps_draw_due = 0
        self.layout_mode = None
        self.chart_split = 0
        self.route_active = False

    def send_anchor(self, command):
        if self.anchor_socket is None:
            return False
        try:
            return self.anchor_socket.send(command.encode("ascii")) == len(command)
        except BlockingIOError:
            return False
        except OSError:
            self.close_anchor_socket()
            return False

    def change_anchor(self):
        if self.anchor_state in ("armed", "alarm"):
            command = "stop"
        elif self.anchor_state == "idle" and self.anchor_gps:
            try:
                radius = int(self.radius_input.get())
                if not 5 <= radius <= 1852:
                    raise ValueError
            except ValueError:
                self.anchor_error = "Enter a radius from 5 to 1852 m."
                self.anchor_error_until = time.monotonic()+5
                return
            command = f"arm {radius}"
        else:
            return
        self.anchor_pending = self.send_anchor(command)
        self.anchor_button.configure(state="disabled")

    def poll_anchor(self):
        previous = self.anchor_state
        now = time.monotonic()
        if self.anchor_socket is not None:
            try:
                while True:
                    message = self.anchor_socket.recv(160).decode("utf-8", errors="replace")
                    if not message:
                        self.close_anchor_socket()
                        break
                    if message.startswith("ERROR "):
                        self.anchor_pending = False
                        self.anchor_error = message[6:]
                        self.anchor_error_until = now+5
                    elif message.startswith("STATE "):
                        _, gps, self.anchor_state, radius, *navigation = message.split()
                        self.anchor_pending = False
                        self.anchor_gps, self.anchor_radius = gps == "1", int(radius)
                        self.anchor_last = now
                        if navigation:
                            sog, cog, route_active, *position = navigation
                            if not self.gps.samples or now - self.gps.samples[-1][0] >= .5 or gps == "0":
                                self.gps.update(now, float(sog), float(cog))
                            self.gps_live = self.anchor_gps
                            self.gps_draw_due = 0
                            self.route_active = route_active == "1"
                            self.gps_position = tuple(map(float, position)) if self.anchor_gps and len(position) == 2 else None
                    elif message.startswith("LAYOUT "):
                        _, mode, split = message.split()
                        self.layout_mode = int(mode)
                        if self.chart_split != int(split):
                            self.chart_split = int(split)
                            self.place_instruments()
            except BlockingIOError:
                pass
            except (OSError, ValueError):
                self.close_anchor_socket()
            if now >= self.anchor_next_poll:
                self.send_anchor("status")
                self.anchor_next_poll = now+1
            if self.window is not None and self.winfo_ismapped() and now >= self.layout_due:
                self.send_anchor("layout 0" if self.anchor_mode else "layout 1")
                self.layout_due = now+1
        live = self.anchor_socket is not None and now-self.anchor_last < 3
        if not self.anchor_mode and self.winfo_ismapped():
            if now >= self.gps_draw_due:
                self.update_instruments(now)
                self.gps_draw_due = now + 1
            route_text = "Finish Route" if self.route_active else "Create Route"
            route_state = "normal" if live and self.layout_mode == 1 else "disabled"
            if self.route_button.cget("text") != route_text or self.route_button.cget("state") != route_state:
                self.route_button.configure(text=route_text, state=route_state)
        state = self.anchor_state
        armed = state in ("armed", "alarm")
        attention = state == "alarm" or (armed and not live)
        if armed:
            status = f"Armed · {self.anchor_radius} m" if self.anchor_radius else "Armed"
            if not live:
                status = "Anchor Watch status unavailable"
            elif state == "alarm":
                status = "ANCHOR ALARM" if self.anchor_gps else "ANCHOR ALARM · GPS lost"
            elif not self.anchor_gps:
                status = "Armed · Waiting for GPS"
        elif state == "external":
            status = "An Anchor Watch is already active in OpenCPN."
        elif live:
            status = "" if self.anchor_gps else "Waiting for a valid GPS fix."
        else:
            status = "Waiting for OpenCPN" if self.process is None else "Anchor Watch unavailable"
        if now < self.anchor_error_until and state != "alarm":
            status = self.anchor_error
        button_state = "normal" if live and not self.anchor_pending and (armed or (state == "idle" and self.anchor_gps)) else "disabled"
        button_color = GRID if button_state == "disabled" else RED if attention else AMBER if armed else GREEN
        for widget, values in (
            (self.anchor_caption, {"text": status, "fg": RED if attention else GREEN if armed else MUTED}),
            (self.anchor_button, {"text": "Stop Anchor Watch" if armed else "Arm Anchor Watch",
                                  "state": button_state, "bg": button_color, "activebackground": button_color,
                                  "activeforeground": BG, "highlightbackground": button_color}),
        ):
            for key, value in values.items():
                if widget.cget(key) != value:
                    widget.configure(**{key: value})
        return state == "alarm" and previous != "alarm"

    def open(self, *, background=False):
        self.background = background
        if self.window is not None:
            self.watch_window()
            return
        self.message.place(relx=.5, rely=.5, anchor="center")
        self.retry.pack_forget()
        self.status.set("Starting OpenCPN…")
        try:
            from Xlib import X, display

            if self.display is None:
                self.display = display.Display()
            self.X = X
            self.root_window = self.display.screen().root
            if self.process is None or self.process.poll() is not None:
                command = shutil.which("opencpn")
                if command is None:
                    raise FileNotFoundError("OpenCPN is unavailable. Install it on this Pi first.")
                self.process = self.launch_opencpn(command)
            self.started = time.monotonic()
        except (ImportError, OSError) as error:
            self.show_error(str(error))
            return
        except Exception as error:
            self.show_error(f"Cannot open the OpenCPN display: {error}")
            return
        self.watch_window()

    def show_error(self, message):
        self.status.set(message)
        self.message.place(relx=.5, rely=.5, anchor="center")
        self.retry.pack()

    def find_window(self):
        from Xlib import Xatom, error

        clients = self.root_window.get_full_property(self.display.intern_atom("_NET_CLIENT_LIST"), Xatom.WINDOW)
        windows = {window.id: window for window in self.root_window.query_tree().children}
        if clients:
            for wid in clients.value:
                if wid not in windows:
                    windows[wid] = self.display.create_resource_object("window", wid)
        pid_atom = self.display.intern_atom("_NET_WM_PID")
        candidates = []
        for window in windows.values():
            try:
                pid = window.get_full_property(pid_atom, Xatom.CARDINAL)
                if pid is None or list(pid.value) != [self.process.pid] or window.get_wm_transient_for():
                    continue
                classes = window.get_wm_class() or ()
                if not any("opencpn" in name.lower() for name in classes):
                    continue
                if window.get_attributes().map_state != self.X.IsViewable:
                    continue
                title = str(window.get_wm_name() or "")
                geometry = window.get_geometry()
                if "opencpn" in title.lower() and geometry.width >= 400 and geometry.height >= 260:
                    candidates.append((geometry.width * geometry.height, window))
            except error.BadWindow:
                continue
        return max(candidates, key=lambda candidate: candidate[0])[1] if candidates else None

    def watch_window(self):
        from Xlib import error

        if self.timer is not None:
            self.after_cancel(self.timer)
            self.timer = None
        if not self.background and not self.winfo_manager():
            return
        if self.process.poll() is not None:
            self.window = None
            self.stop_touch()
            self.show_error("OpenCPN closed. If it is already open separately, close that window and retry.")
            return
        if self.window is not None:
            try:
                if (self.window.get_attributes().map_state == self.X.IsUnmapped
                        or self.window.query_tree().parent.id != self.host.winfo_id()):
                    self.window = None
            except error.BadWindow:
                self.window = None
            if self.window is None:
                self.stop_touch()
                self.message.place(relx=.5, rely=.5, anchor="center")
        if self.window is None:
            try:
                window = self.find_window()
                if window is not None:
                    parent = self.display.create_resource_object("window", self.host.winfo_id())
                    window.unmap()
                    window.change_attributes(override_redirect=1)
                    window.reparent(parent, 0, 0)
                    self.window = window
                    self.resize()
                    window.map()
                    self.display.sync()
                    self.message.place_forget()
                    self.place_instruments()
                elif time.monotonic()-self.started > 10:
                    self.status.set("Waiting for OpenCPN. Complete any startup dialog to open the chart.")
            except OSError as error:
                self.show_error(f"OpenCPN display connection lost: {error}")
                return
        now = time.monotonic()
        if self.multitouch:
            self.block_context_for(3)
        if (not self.background and self.window is not None and self.touch is None and now >= self.next_touch_probe
                and os.environ.get("BOUCAN_PINCH_SCROLL", "1") == "1"):
            self.next_touch_probe = now + 5
            try:
                title = (self.window.get_wm_name() or "").lower()
                if "initial configuration" not in title:
                    self.start_touch()
            except error.BadWindow:
                pass
        self.timer = self.after(1000 if self.window is not None else 350, self.watch_window)

    def resize(self, _event=None):
        self.place_instruments()
        if self.window is not None and not self.background:
            self.window.configure(width=max(1, self.host.winfo_width()),
                                  height=max(1, self.host.winfo_height()), border_width=0)
            self.display.flush()
            self.layout_due = 0

    def start_touch(self):
        try:
            import evdev
            from Xlib.ext import xtest
        except ImportError:
            return
        if not self.display.has_extension("XTEST"):
            return
        self.evdev, self.xtest = evdev, xtest
        codes = evdev.ecodes
        override = os.environ.get("BOUCAN_TOUCH_DEVICE")
        for path in [override] if override else evdev.list_devices():
            try:
                device = evdev.InputDevice(path)
            except OSError:
                continue
            try:
                axes = dict(device.capabilities().get(codes.EV_ABS, ()))
                if ((override or codes.INPUT_PROP_DIRECT in device.input_props())
                    and {codes.ABS_MT_SLOT, codes.ABS_MT_TRACKING_ID,
                         codes.ABS_MT_POSITION_X, codes.ABS_MT_POSITION_Y} <= axes.keys()):
                    self.touch = device
                    self.touch_axes = (axes[codes.ABS_MT_POSITION_X], axes[codes.ABS_MT_POSITION_Y])
                    self.tk.createfilehandler(device.fd, tk.READABLE, self.touch_event)
                    return
            except OSError:
                pass
            device.close()

    def stop_touch(self):
        if self.touch is not None:
            self.tk.deletefilehandler(self.touch.fd)
            self.touch.close()
            self.touch = None
        self.contacts.clear()
        self.slot = 0
        self.pinch.reset()
        self.multitouch = False
        self.block_context_for(0)

    def update_touch_context(self):
        if len(self.contacts) >= 2:
            self.multitouch = True
            self.block_context_for(3)
        elif not self.contacts and self.multitouch:
            self.multitouch = False
            self.block_context_for(.25)

    def block_context_for(self, seconds):
        if self.context_state is not None:
            deadline = time.monotonic_ns() + int(seconds*1_000_000_000) if seconds else 0
            struct.pack_into("=Q", self.context_state, 0, deadline)

    def touch_event(self, _fd, _mask):
        codes = self.evdev.ecodes
        try:
            for event in self.touch.read():
                if event.type == codes.EV_ABS:
                    if event.code == codes.ABS_MT_SLOT:
                        self.slot = event.value
                    elif event.code == codes.ABS_MT_TRACKING_ID:
                        if event.value < 0:
                            self.contacts.pop(self.slot, None)
                        else:
                            self.contacts[self.slot] = [event.value, None, None]
                        self.update_touch_context()
                    elif self.slot in self.contacts:
                        if event.code == codes.ABS_MT_POSITION_X:
                            self.contacts[self.slot][1] = event.value
                        elif event.code == codes.ABS_MT_POSITION_Y:
                            self.contacts[self.slot][2] = event.value
                elif event.type == codes.EV_SYN and event.code == codes.SYN_DROPPED:
                    self.contacts.clear()
                    self.pinch.reset()
                    self.update_touch_context()
                elif event.type == codes.EV_SYN and event.code == codes.SYN_REPORT:
                    self.zoom()
        except BlockingIOError:
            pass
        except OSError:
            self.stop_touch()

    def zoom(self):
        if len(self.contacts) != 2 or any(None in point for point in self.contacts.values()):
            self.pinch.reset()
            return
        left, top = self.host.winfo_rootx(), self.host.winfo_rooty()
        right, bottom = left+self.host.winfo_width(), top+self.host.winfo_height()
        if not self.host.winfo_viewable():
            self.pinch.reset()
            return
        screen = self.display.screen()
        sizes = (screen.width_in_pixels, screen.height_in_pixels)
        points = {
            contact: tuple((value-axis.min)*size/max(1, axis.max-axis.min)
                        for value, axis, size in zip(point, self.touch_axes, sizes))
            for contact, *point in sorted(self.contacts.values())
        }
        if not all(left <= x < right and top <= y < bottom for x, y in points.values()):
            self.pinch.reset()
            return
        split = left + self.chart_split if not self.anchor_mode and self.chart_split else right
        if len({x < split for x, _ in points.values()}) != 1:
            self.pinch.reset()
            return
        step = self.pinch.step(points, time.monotonic())
        if not step:
            return
        pointer = self.root_window.query_pointer()
        if not (left <= pointer.root_x < right and top <= pointer.root_y < bottom
                and (pointer.root_x < split) == (next(iter(points.values()))[0] < split)):
            return
        target = self.display.create_resource_object("window", self.host.winfo_id())
        parent = target.query_tree().parent
        while parent and parent.id != self.root_window.id:
            target = parent
            parent = target.query_tree().parent
        if not pointer.child or pointer.child.id != target.id:
            return
        button = 4 if step > 0 else 5
        self.xtest.fake_input(self.display, self.X.ButtonPress, detail=button)
        self.xtest.fake_input(self.display, self.X.ButtonRelease, detail=button)
        self.display.flush()

    def hide(self):
        self.background = False
        self.stop_touch()
        self.next_touch_probe = 0
        if self.timer is not None:
            self.after_cancel(self.timer)
            self.timer = None
        self.pack_forget()

    def close(self):
        self.hide()
        self.close_anchor_socket()
        if self.context_state is not None:
            self.context_state.close()
            self.context_file.close()
            self.context_state = self.context_file = None
        if self.display is None:
            return
        if self.window is not None:
            from Xlib import error
            from Xlib.protocol import event
            try:
                self.window.get_attributes()
                self.window.unmap()
                self.window.change_attributes(override_redirect=0)
                self.window.reparent(self.root_window, 50, 70)
                self.window.map()
                self.window.send_event(event.ClientMessage(
                    window=self.window, client_type=self.display.intern_atom("WM_PROTOCOLS"),
                    data=(32, [self.display.intern_atom("WM_DELETE_WINDOW"), 0, 0, 0, 0])
                ))
                self.display.sync()
            except error.BadWindow:
                pass
        self.display.close()
