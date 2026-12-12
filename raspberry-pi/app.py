#!/usr/bin/env python3
"""Boucan battery monitor - Raspberry Pi desktop edition."""
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import time, queue, sqlite3, csv, json, math
from pathlib import Path
from collections import deque
from navigation import Navigation
from overview import CHARGE_BUCKET, CHARGE_HISTORY, Overview
from solar_transport import SolarWorker
from weather import Weather, WifiIndicator

from visuals import AMBER, BG, BLUE, FONT, GREEN, GRID, HERO, INK, MUTED, PANEL, RED, label, plot, sailboat_mark

DATA=Path.home()/".local/share/boucan-battery-monitor/data"
SOLAR_SAMPLE_BUCKET = 60

class Store:
    def __init__(self):
        DATA.mkdir(parents=True,exist_ok=True)
        self.db=sqlite3.connect(DATA/"monitor-v2.sqlite")
        self.db.execute("CREATE TABLE IF NOT EXISTS samples(t REAL PRIMARY KEY, amps REAL NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS journal(k TEXT PRIMARY KEY, date TEXT, data TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS charge_samples(t REAL PRIMARY KEY, soc REAL NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS voltage_gaps(t REAL PRIMARY KEY, volts REAL NOT NULL)")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS solar_minutes("
            "t INTEGER PRIMARY KEY, watt_sum REAL NOT NULL, sample_count INTEGER NOT NULL)"
        )
        self.db.commit()
        self.solar_pending = None
    def sample(self,t,a,soc):
        self.db.execute("INSERT OR REPLACE INTO samples VALUES(?,?)",(t,a))
        self.db.execute("DELETE FROM samples WHERE t<?",(t-7*86400,))
        self.db.execute("INSERT OR REPLACE INTO charge_samples VALUES(?,?)",(t,soc))
        self.db.execute("DELETE FROM charge_samples WHERE t<?",(t-CHARGE_HISTORY,))
        self.db.commit()
    def points(self,start,group=60):
        return self.db.execute("SELECT avg(t),avg(amps) FROM samples WHERE t>=? GROUP BY CAST(t/? AS INTEGER) ORDER BY t",(start,group)).fetchall()
    def charge_points(self, start):
        return self.db.execute(
            "SELECT avg(t),avg(soc) FROM charge_samples WHERE t>=? "
            "GROUP BY CAST(t / ? AS INTEGER) ORDER BY avg(t)", (start, CHARGE_BUCKET)
        ).fetchall()
    def record_solar(self, timestamp, watts):
        minute = int(timestamp // SOLAR_SAMPLE_BUCKET) * SOLAR_SAMPLE_BUCKET
        if self.solar_pending is not None and self.solar_pending[0] != minute:
            self.flush_solar()
        _, total, count = self.solar_pending or (minute, 0.0, 0)
        self.solar_pending = (minute, total + watts, count + 1)
    def flush_solar(self):
        if self.solar_pending is None:
            return
        with self.db:
            self.db.execute(
                "INSERT INTO solar_minutes VALUES(?,?,?) "
                "ON CONFLICT(t) DO UPDATE SET watt_sum=watt_sum+excluded.watt_sum, "
                "sample_count=sample_count+excluded.sample_count", self.solar_pending
            )
            self.db.execute("DELETE FROM solar_minutes WHERE t<?", (self.solar_pending[0] - CHARGE_HISTORY,))
        self.solar_pending = None
    def solar_points(self, start):
        return self.db.execute(
            "SELECT avg(t),sum(watt_sum)/sum(sample_count) FROM solar_minutes WHERE t>=? "
            "GROUP BY t / ? ORDER BY avg(t)", (start, CHARGE_BUCKET)
        ).fetchall()
    def voltage_gaps(self, start):
        return self.db.execute("SELECT t,volts FROM voltage_gaps WHERE t>=? ORDER BY t", (start,)).fetchall()
    def record_voltage_gap(self, timestamp, volts):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO voltage_gaps VALUES(?,?)", (timestamp, volts))
            self.db.execute("DELETE FROM voltage_gaps WHERE t<?", (timestamp-3600,))
    def event(self,e):
        self.db.execute("INSERT OR IGNORE INTO journal VALUES(?,?,?)",(e["key"],e["date"],json.dumps(e)))
        self.db.commit()
    def events(self):
        return [json.loads(r[0]) for r in self.db.execute("SELECT data FROM journal ORDER BY date DESC")]

class Plot(tk.Canvas):
    def __init__(self,parent,title,seconds):
        super().__init__(parent,bg=PANEL,highlightthickness=0,height=145)
        self.title=title; self.seconds=seconds
        self.trace_image = None
    def draw(self,points,now):
        self.delete("all")
        w,h=self.winfo_width(),self.winfo_height()
        if w<120 or h<90:
            return
        label(self,16,23,self.title,15,bold=True)
        label(self,w-16,23,"A",11,MUTED,anchor="e")
        upper=max(5,math.ceil(max((v for _,v in points),default=0)/5)*5)
        long_view=self.seconds==86400
        self.trace_image = plot(self,(47,44,w-16,h-28),[(points,GREEN)],now,self.seconds,(0,upper),"A",
                                window="24 hr ago" if long_view else "60 sec ago",
                                max_gap=150 if long_view else 8.5,response=140 if long_view else 2.2)

class CanvasControl(tk.Canvas):
    def __init__(self, parent, name, command, width, height):
        super().__init__(parent, width=width, height=height, bg=PANEL,
                         highlightthickness=0, bd=0, takefocus=True, cursor="hand2")
        self.name = name
        self.command = command
        self.bind("<Configure>", self.draw)
        self.bind("<FocusIn>", self.draw)
        self.bind("<FocusOut>", self.draw)
        self.bind("<Button-1>", lambda event: self.focus_set())
        self.bind("<ButtonRelease-1>", self.release)
        self.bind("<Return>", lambda event: self.command())
        self.bind("<space>", lambda event: self.command())

    def release(self, event):
        if 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height():
            self.command()

class HeaderAction(CanvasControl):
    def __init__(self, parent, name, command, accent, width):
        self.accent = accent
        super().__init__(parent, name, command, width, 35)

    def set_text(self, text):
        self.name = text
        self.draw()

    def draw(self, _event=None):
        w, h = self.winfo_width(), self.winfo_height()
        if w < 20:
            return
        self.delete("all")
        self.create_rectangle(0, 0, w-1, h-1, fill=BG,
                              outline=self.accent if self.focus_get() == self else GRID)
        label(self, w/2, h/2, self.name, 14, RED if self.accent == RED else INK,
              anchor="center", bold=True)

class FolderTab(CanvasControl):
    def __init__(self, parent, name, command):
        self.appearance = (False, False)
        self.normal_width = {"Navigation": 122, "Electricity": 114}.get(name, 98)
        super().__init__(parent, name, command, self.normal_width, 43)

    def set_appearance(self, active, alarm):
        if self.appearance != (active, alarm):
            self.appearance = (active, alarm)
            self.draw()

    def draw(self, _event=None):
        w, h = self.winfo_width(), self.winfo_height()
        if w < 20:
            return
        self.delete("all")
        active, alarm = self.appearance
        accent = RED if alarm else GREEN
        focused = self.focus_get() == self
        border = accent if active or alarm or focused else GRID
        edge = (1, h, 1, 13, 3, 8, 7, 4, 12, 2,
                w-12, 2, w-7, 4, w-3, 8, w-1, 13, w-1, h)
        self.create_polygon(edge, fill=BG if active else "#172433")
        self.create_line(edge, fill=border, width=2 if active else 1, joinstyle="round")
        if not active:
            self.create_line(0, h-1, w, h-1, fill=GRID)
        label(self, w/2, h/2+1, self.name, 16, RED if alarm else INK if active else MUTED,
              anchor="center", bold=True)

class NavigationPowerCard(tk.Canvas):
    def __init__(self, parent, readouts):
        super().__init__(parent, width=486, height=74, bg=HERO, bd=0, highlightthickness=0)
        self.border = self.create_rectangle(0, 0, 0, 0, outline="#315046")
        self.dividers = [self.create_line(0, 0, 0, 0, fill=GRID) for _ in range(2)]
        self.fields = []
        for key, caption, color in (("solar", "Solar", AMBER), ("soc", "Battery", GREEN),
                                    ("current", "Battery current", GREEN)):
            reading = readouts[key]
            title = label(self, 0, 0, caption, 11, MUTED, anchor="center", bold=True)
            value = label(self, 0, 0, reading.get(), 31, color, anchor="center", bold=True)
            reading.trace_add("write", lambda *args, item=value, source=reading:
                              self.itemconfigure(item, text=source.get()))
            self.fields.append((title, value))
        self.bind("<Configure>", self.layout)

    def layout(self, event):
        self.coords(self.border, 0, 0, event.width-1, event.height-1)
        for divider, column in zip(self.dividers, (.30, .60)):
            x = round(event.width * column)
            self.coords(divider, x, 12, x, event.height-12)
        for (title, value), column in zip(self.fields, (.15, .45, .80)):
            x = round(event.width * column)
            self.coords(title, x, 17)
            self.coords(value, x, 47)

class App:
    def __init__(self,root):
        self.root=root
        self.last_draw=0
        self.gauge_state = None
        self.day_plot_size = None
        root.title("Boucan")
        root.configure(bg=BG)
        screen_width, screen_height = root.winfo_screenwidth(), root.winfo_screenheight()
        root.minsize(min(720, screen_width), min(420, screen_height))
        root.geometry(f"{min(1200, screen_width)}x{min(720, screen_height)}")
        self.startup_fullscreen = True
        self.fullscreen_request = None
        root.attributes("-fullscreen", True)
        root.bind("<F11>", lambda event: self.toggle_fullscreen())
        root.bind("<Escape>", lambda event: self.set_fullscreen(False))
        root.protocol("WM_DELETE_WINDOW",self.close)
        self.store=Store();self.q=queue.Queue();self.last=None;self.stamp=0;self.link=False;self.pending=False
        self.recent=deque(maxlen=240);self.day=[];self.day_refresh=0
        self.vars={}
        style=ttk.Style(root)
        style.theme_use("clam")
        style.configure("Treeview",background=PANEL,fieldbackground=PANEL,foreground=INK,rowheight=36,borderwidth=0,font=(FONT,-13))
        style.configure("Treeview.Heading",background=GRID,foreground=INK,font=(FONT,-12,"bold"),padding=7)
        style.configure("TEntry",fieldbackground=PANEL,foreground=INK,insertcolor=INK,padding=5)
        style.configure("TCombobox",fieldbackground=PANEL,foreground=INK,padding=4)
        style.map("TCombobox",fieldbackground=[("readonly",PANEL)],foreground=[("readonly",INK)])
        header=tk.Frame(root,bg=PANEL,height=67)
        header.pack(fill="x")
        tk.Frame(header,bg=GRID,height=1).place(relx=0,rely=1,anchor="sw",relwidth=1)
        top=tk.Frame(header,bg=PANEL)
        self.header_top = top
        top.place(relx=.5,anchor="n",width=1480,relheight=1)
        header.bind("<Configure>",lambda event:top.place_configure(width=min(1480,max(1,event.width-40))))
        tk.Frame(top,bg=GRID,height=1).place(relx=0,rely=1,anchor="sw",relwidth=1)
        brand=tk.Frame(top,bg=PANEL)
        brand.pack(side="left",padx=(0,24))
        self.brand_image = sailboat_mark(brand)
        tk.Label(brand, image=self.brand_image, bg=PANEL, borderwidth=0).pack(side="left", padx=(0, 8))
        self.brand_name = self.lbl(brand,"Boucan",INK,22,PANEL,bold=True)
        self.brand_name.pack(side="left")
        self.compact_header = False
        self.exit_button = HeaderAction(header, "Exit", self.close, RED, width=66)
        self.exit_button.place(in_=top, relx=1, rely=.5, anchor="e")
        self.fullscreen_button = HeaderAction(header, "Full screen", self.toggle_fullscreen, GREEN, width=116)
        self.fullscreen_button.place(in_=top, relx=1, rely=.5, x=-74, anchor="e")
        self.wifi = WifiIndicator(header)
        self.wifi.place(in_=top, relx=1, rely=.5, x=-198, anchor="e")
        tk.Misc.tkraise(self.exit_button, top)
        tk.Misc.tkraise(self.fullscreen_button, top)
        tk.Misc.tkraise(self.wifi, top)
        self.active_tab = None
        self.tabs = {}
        for name in ("Anchor", "Navigation", "Weather", "Electricity"):
            button = FolderTab(top, name, lambda tab=name: self.show_tab(tab))
            button.pack(side="left", anchor="s", padx=(0, 4))
            self.tabs[name] = button
        self.energy = tk.Frame(root, bg=BG)
        self.energy.pack(fill="both", expand=True)
        self.navigation = Navigation(root)
        self.weather = Weather(root, DATA / "grib")
        self.navigation_metrics = NavigationPowerCard(root, self.navigation.readouts)
        top.bind("<Configure>", self.resize_header)
        energy_tools = tk.Frame(self.energy, bg=BG, padx=14, pady=8)
        energy_tools.pack(side="bottom", fill="x")
        self.view_button = self.btn(energy_tools, "Battery details", self.switch_view)
        self.view_button.pack(side="left", padx=(0, 4))
        self.btn(energy_tools,"MPPT Data",lambda:self.overview.open_telemetry()).pack(side="left",padx=4)
        self.settings_button = self.btn(energy_tools,"MPPT Settings",lambda:self.overview.open_settings())
        self.settings_button.pack(side="left",padx=4)
        self.history_button = self.btn(energy_tools,"History",self.history)
        self.history_button.pack(side="left",padx=4)
        self.status_label=self.var(energy_tools,"state","BMS · Starting",MUTED,12)
        self.status_label.pack(side="right",padx=(10,0))
        main=self.battery_view=tk.Frame(self.energy,bg=BG)
        self.solar=SolarWorker()
        self.overview=Overview(self.energy,self,self.solar)
        self.overview.pack(fill="both",expand=True)
        self.solar.start()
        main.columnconfigure(0,weight=5,uniform="main")
        main.columnconfigure(1,weight=6,uniform="main")
        main.rowconfigure(0,weight=1)
        left=tk.Frame(main,bg=BG);left.grid(row=0,column=0,sticky="nsew",padx=(0,8))
        right=tk.Frame(main,bg=BG);right.grid(row=0,column=1,sticky="nsew")
        hero=tk.Frame(left,bg=PANEL,padx=14,pady=9);hero.pack(fill="x")
        self.lbl(hero,"State of charge",MUTED,11,PANEL).pack(anchor="w")
        self.var(hero,"soc","— %",INK,37,PANEL).pack(anchor="w")
        self.gauge=tk.Canvas(hero,bg=PANEL,height=7,highlightthickness=0);self.gauge.pack(fill="x",pady=5)
        self.var(hero,"capacity","— Ah remaining",MUTED,11,PANEL).pack(anchor="w")
        metrics=tk.Frame(left,bg=BG);metrics.pack(fill="x",pady=8)
        for c in range(2): metrics.columnconfigure(c,weight=1,uniform="metric")
        for i,(key,title) in enumerate((("voltage","Voltage"),("current","Current"),("power","Power"),("temps","Temperature"))):
            tile=tk.Frame(metrics,bg=PANEL,padx=10,pady=6);tile.grid(row=i//2,column=i%2,sticky="nsew",padx=2,pady=2)
            self.lbl(tile,title,MUTED,10,PANEL).pack(anchor="w")
            self.var(tile,key,"—",INK,19,PANEL).pack(anchor="w")
        self.var(left,"cells","Cells —",INK,11).pack(anchor="w",pady=(2,0))
        self.var(left,"delta","",MUTED,10).pack(anchor="w")
        self.var(left,"cycles","",MUTED,10).pack(anchor="w")
        controls=self.mos_controls=tk.Frame(left,bg=BG)
        controls.pack(fill="x",pady=(6,2))
        self.mos_readout=self.var(left,"mos_status","Charge –   Discharge –",MUTED,10)
        self.mos={}
        for key in ("charge","discharge"):
            b=self.btn(controls,key.title()+" —",lambda k=key:self.confirm(k))
            b.pack(side="left",fill="x",expand=True,padx=2)
            b.configure(state="disabled");self.mos[key]=b
        self.alarm_label=self.var(left,"alarm","No current data",MUTED,10,wrap=360)
        self.alarm_label.pack(anchor="w",fill="x",pady=4)
        self.var(left,"detail","",MUTED,9,wrap=360).pack(anchor="w",fill="x")
        self.plot24=Plot(right,"Discharge · 24 h",86400)
        self.plot60=Plot(right,"Discharge · 60 s",60)
        for plot in (self.plot24,self.plot60):plot.pack(fill="both",expand=True,pady=3)
        self.var(right,"journal","History · offline",MUTED,10).pack(anchor="w",pady=3)
        from transport import Worker
        self.worker=Worker(self.q);self.worker.start()
        self.show_tab("Anchor")
        self.tick()
        root.after(350, self.confirm_startup_fullscreen, 8)

    def fullscreen_active(self):
        root = self.root
        return (
            root.winfo_viewable() and bool(root.attributes("-fullscreen"))
            and root.winfo_width() >= root.winfo_screenwidth() - 1
            and root.winfo_height() >= root.winfo_screenheight() - 1
        )

    def confirm_startup_fullscreen(self, retries):
        if not self.startup_fullscreen:
            return
        if self.fullscreen_active() or not retries:
            self.startup_fullscreen = False
            return
        if self.root.winfo_viewable():
            self.apply_fullscreen(True)
        self.root.after(1000, self.confirm_startup_fullscreen, retries-1)

    def finish_fullscreen_request(self):
        self.fullscreen_request = None
        self.root.attributes("-fullscreen", True)

    def apply_fullscreen(self, enabled):
        if self.fullscreen_request is not None:
            self.root.after_cancel(self.fullscreen_request)
            self.fullscreen_request = None
        if enabled and self.root.attributes("-fullscreen") and not self.fullscreen_active():
            # XWayland can keep the fullscreen flag even when the initial size request was missed.
            self.root.attributes("-fullscreen", False)
            self.fullscreen_request = self.root.after(120, self.finish_fullscreen_request)
        else:
            self.root.attributes("-fullscreen", enabled)

    def set_fullscreen(self, enabled):
        self.startup_fullscreen = False
        self.apply_fullscreen(enabled)

    def toggle_fullscreen(self):
        self.set_fullscreen(not self.fullscreen_active())

    def show_tab(self, name):
        if name == self.active_tab:
            return
        self.active_tab = name
        self.last_draw = 0
        self.energy.pack_forget()
        self.weather.pack_forget()
        if name in ("Navigation", "Anchor"):
            self.navigation.set_anchor_layout(name == "Anchor")
            self.navigation.pack(fill="both", expand=True, pady=(8, 0))
            self.navigation.open()
        else:
            self.navigation.hide()
        if name == "Weather":
            self.weather.pack(fill="both", expand=True)
            self.navigation.open(background=True)
        elif name == "Anchor":
            self.settings_button.pack_forget()
            self.mos_controls.pack_forget()
            self.mos_readout.pack(anchor="w", pady=(6, 2), before=self.alarm_label)
            self.energy.pack(in_=self.navigation.energy_panel, fill="both", expand=True)
            self.energy.lift(self.navigation)
        elif name == "Electricity":
            self.settings_button.pack(side="left", padx=4, before=self.history_button)
            self.mos_readout.pack_forget()
            self.mos_controls.pack(fill="x", pady=(6, 2), before=self.alarm_label)
            self.energy.pack(fill="both", expand=True)
        self.update_tabs()
        if name == "Navigation":
            self.root.after_idle(self.position_navigation_metrics)
        else:
            self.navigation_metrics.place_forget()

    def resize_header(self, event):
        compact = event.width < 900
        if compact != self.compact_header:
            self.compact_header = compact
            if compact:
                self.brand_name.pack_forget()
            else:
                self.brand_name.pack(side="left")
            for tab in self.tabs.values():
                tab.configure(width=tab.normal_width - 16 if compact else tab.normal_width)
        self.root.after_idle(self.position_navigation_metrics)

    def position_navigation_metrics(self):
        if self.active_tab != "Navigation":
            return
        width = min(self.navigation_metrics.winfo_reqwidth(), self.root.winfo_width() - 24)
        left = self.tabs["Electricity"].winfo_rootx() + self.tabs["Electricity"].winfo_width()
        right = self.wifi.winfo_rootx()
        if right - left >= width + 12:
            x = (left + right - width) // 2
            y = 18
        else:
            x = self.root.winfo_rootx() + (self.root.winfo_width() - width) // 2
            y = self.header_top.winfo_height() + 10
        x -= self.root.winfo_rootx()
        self.navigation_metrics.place(x=x, y=y, width=width)
        tk.Misc.tkraise(self.navigation_metrics)
        bottom = y + self.navigation_metrics.winfo_reqheight()
        self.navigation.set_power_card_bounds(x, x + width, bottom)

    def update_tabs(self):
        for name, tab in self.tabs.items():
            tab.set_appearance(name == self.active_tab,
                               name == "Anchor" and self.navigation.anchor_state == "alarm")

    def switch_view(self):
        self.last_draw = 0
        if self.overview.winfo_manager():
            self.overview.pack_forget()
            self.battery_view.pack(fill="both",expand=True,padx=14,pady=(0,12))
            self.view_button.configure(text="Dashboard")
        else:
            self.battery_view.pack_forget()
            self.overview.pack(fill="both",expand=True)
            self.view_button.configure(text="Battery details")

    def lbl(self,parent,text,color=INK,size=12,bg=BG,wrap=0,bold=False):
        return tk.Label(parent,text=text,fg=color,bg=bg,font=(FONT,-size,"bold" if bold else "normal"),anchor="w",justify="left",wraplength=wrap)
    def var(self,parent,key,initial,color,size,bg=BG,wrap=0):
        v=tk.StringVar(value=initial);self.vars[key]=v
        l=self.lbl(parent,"",color,size,bg,wrap);l.configure(textvariable=v);return l
    def set(self,key,val):self.vars[key].set(val)
    def btn(self,parent,text,command):
        return tk.Button(parent,text=text,command=command,bg=GRID,fg=INK,activebackground=GREEN,activeforeground=BG,relief="flat",padx=8,pady=5,font=(FONT,-12,"bold"),disabledforeground=MUTED,highlightthickness=0,cursor="hand2")
    def confirm(self,key):
        if self.active_tab != "Electricity" or self.pending or not self.link or not self.last or time.time()-self.stamp>8:return
        enabled=not self.last[key]
        action=("Enable" if enabled else "Disable")+" "+key
        impact = "" if enabled else ("\nCharging may stop." if key == "charge" else "\nConnected loads may lose power.")
        if messagebox.askyesno(action,action+"?"+impact):
            if not self.link or time.time()-self.stamp>8:return
            self.pending=True
            self.worker.commands.put((key,enabled,time.monotonic()))
            self.set("detail","Verifying…")
    def update(self,ts,s):
        self.last=s;self.stamp=ts
        self.overview.battery_sample(ts,s)
        self.store.sample(ts,max(0,-s["current"]),s["soc"])
        self.recent.append((ts,max(0,-s["current"])))
        self.set("soc",f'{s["soc"]:.1f} %')
        self.set("capacity",f'{s["remaining"]:.1f} Ah remaining'+(f' / {self.cap:g} Ah' if hasattr(self,"cap") else ""))
        self.set("voltage",f'{s["voltage"]:.1f} V')
        self.set("current",f'{s["current"]:+.1f} A')
        self.set("power",f'{s["power"]:+.0f} W')
        self.set("temps"," / ".join(f"{x}°" for x in s["temps"])+"C" if s["temps"] else "—")
        self.set("cells","Cells  "+"  ·  ".join(f"{v/1000:.3f}" for v in s["cells"])+" V")
        self.set("delta",f'Cell spread  {max(s["cells"])-min(s["cells"])} mV')
        self.set("cycles",f'{s["cycles"]} cycles'+(" · Balancing" if s["balancing"] else ""))
        self.set("alarm"," · ".join(s["alarms"]) if s["alarms"] else "No active alarms")
        self.set("detail","")
        mos_status = [key.title() + (" on" if s[key] else " off") for key in self.mos]
        for button, status in zip(self.mos.values(), mos_status):
            button.configure(text=status)
        self.set("mos_status", "   ".join(mos_status))
    def tick(self):
        now=time.time()
        window_action = "Windowed" if self.fullscreen_active() else "Full screen"
        if self.fullscreen_button.name != window_action:
            self.fullscreen_button.set_text(window_action)
        self.wifi.poll()
        try:
            while True:
                kind,val=self.q.get_nowait()
                if kind=="state":
                    self.link=val=="Connected"
                    self.set("state","BMS · "+({"Connected":"Live","Disconnected":"Offline","Battery not found":"Offline"}.get(val,val)))
                    self.status_label.configure(fg=GREEN if self.link else MUTED)
                    if not self.link:
                        self.pending=False
                        self.set("alarm","Offline")
                elif kind=="sample": self.update(*val)
                elif kind=="capacity":self.cap=val
                elif kind=="result":
                    self.pending=False;messagebox.showinfo("Battery command" if val[0] else "Command not confirmed",val[1])
                elif kind=="journal":self.store.event(val)
                elif kind=="journal_state":self.set("journal","History · "+val)
        except queue.Empty:pass
        fresh=self.link and self.last is not None and now-self.stamp<8
        if not fresh and self.last:
            self.set("alarm","Offline")
        energy_visible = bool(self.energy.winfo_manager())
        overview_visible = energy_visible and bool(self.overview.winfo_manager())
        battery_visible = energy_visible and not overview_visible
        if battery_visible:
            for button in self.mos.values():
                button.configure(state="normal" if fresh and not self.pending else "disabled")
            if self.last:
                width = self.gauge.winfo_width()
                soc = self.last["soc"]
                gauge_state = (width, soc, fresh)
                if gauge_state != self.gauge_state:
                    self.gauge_state = gauge_state
                    self.gauge.delete("all")
                    self.gauge.create_rectangle(0, 0, width, 7, fill=GRID, outline="")
                    self.gauge.create_rectangle(
                        0, 0, width * soc / 100, 7, fill=GREEN if fresh else MUTED, outline=""
                    )
            refresh_day = now - self.day_refresh > 10
            plot_size = (self.plot24.winfo_width(), self.plot24.winfo_height())
            if refresh_day:
                self.day = self.store.points(now - 86400)
                self.day_refresh = now
            if refresh_day or plot_size != self.day_plot_size:
                self.plot24.draw(self.day, now)
                self.day_plot_size = plot_size
        self.overview.poll(overview_visible)
        previous_anchor_state = self.navigation.anchor_state
        if self.navigation.poll_anchor():
            self.show_tab("Anchor")
        if self.navigation.anchor_state != previous_anchor_state:
            self.update_tabs()
        if self.active_tab == "Weather":
            self.weather.update_position(self.navigation.gps_position)
        if now - self.last_draw >= 1.0:
            self.last_draw=now
            if overview_visible:
                self.overview.draw()
            elif battery_visible:
                self.plot60.draw(list(self.recent),now)
            else:
                solar = self.overview.mppt if not self.overview.error and now-self.overview.mppt_at < 10 else {}
                self.navigation.update_readouts(solar.get(0x3102), self.last if fresh else None)
        self.root.after(200,self.tick)
    def history(self):
        events=self.store.events()
        win=tk.Toplevel(self.root,bg=BG);win.title("Battery history")
        win.attributes("-fullscreen", self.root.attributes("-fullscreen"))
        win.bind("<Escape>",lambda e:win.destroy())
        bar=tk.Frame(win,bg=BG);bar.pack(fill="x",padx=16,pady=12)
        self.btn(bar,"Back",win.destroy).pack(side="left")
        self.lbl(bar,"History",INK,23).pack(side="left",padx=12)
        def export():
            path=filedialog.asksaveasfilename(parent=win,defaultextension=".csv",initialfile="Boucan-history.csv")
            if path:
                with open(path,"w",newline="") as out:
                    w=csv.writer(out);w.writerow(["BMS time","SOC %","Voltage V","Current A","Cells mV","Temperatures C","Raw"])
                    for e in events:w.writerow([e["date"],e["soc"],e["voltage"],e["current"],"|".join(map(str,e["cells"])),"|".join(map(str,e["temps"])),e["raw"]])
        self.btn(bar,"Export CSV",export).pack(side="right")
        count_label=self.lbl(bar,f"{len(events)} events",MUTED,11)
        count_label.pack(side="right",padx=12)
        if not self.worker.automatic_history:
            self.btn(bar,"Sync history",self.worker.history_requested.set).pack(side="right")
            history_label=self.lbl(bar,"",MUTED,11)
            history_label.configure(textvariable=self.vars["journal"])
            history_label.pack(side="right",padx=12)
        filters=tk.Frame(win,bg=BG);filters.pack(fill="x",padx=16)
        body=tk.Frame(win,bg=BG);body.pack(fill="both",expand=True,padx=16,pady=8)
        tree=ttk.Treeview(body,columns=("date","flow","soc","voltage","current"),show="headings")
        for key,label,width in (("date","BMS time",190),("flow","State",110),("soc","Charge",90),("voltage","Voltage",90),("current","Current",90)):
            tree.heading(key,text=label);tree.column(key,width=width,anchor="w")
        scroll=ttk.Scrollbar(body,orient="vertical",command=tree.yview);tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right",fill="y");tree.pack(fill="both",expand=True)
        tree.tag_configure("Charge",foreground=GREEN);tree.tag_configure("Discharge",foreground=AMBER)
        def flow(e):return "Charge" if e["current"]>1 else "Discharge" if e["current"]< -1 else "Idle"
        visible={}
        def refresh(which):
            selected_filter.set(which)
            tree.delete(*tree.get_children());visible.clear()
            for e in events:
                state=flow(e)
                if which!="All" and which!=state:continue
                key=tree.insert("","end",values=(e["date"].replace("T"," "),state,f'{e["soc"]:.1f} %',f'{e["voltage"]:.1f} V',f'{e["current"]:+.1f} A'),tags=(state,))
                visible[key]=e
        selected_filter=tk.StringVar(value="All")
        for which in ("All","Charge","Discharge","Idle"):self.btn(filters,which,lambda w=which:refresh(w)).pack(side="left",padx=2)
        def refresh_saved_events():
            if not win.winfo_exists():
                return
            latest = self.store.events()
            if len(latest) != len(events):
                events[:] = latest
                count_label.configure(text=f"{len(events)} events")
                refresh(selected_filter.get())
            self.root.after(2000, refresh_saved_events)
        self.root.after(2000, refresh_saved_events)
        def details(_):
            selected=tree.selection()
            if selected:
                e=visible[selected[0]]
                messagebox.showinfo(e["date"],"Cells: "+" / ".join(map(str,e["cells"]))+" mV\nTemperatures: "+" / ".join(map(str,e["temps"]))+" °C",parent=win)
        tree.bind("<Double-1>",details);refresh("All")
    def close(self):
        if self.navigation.anchor_state in ("armed", "alarm", "external") and not messagebox.askyesno(
            "Anchor Watch active", "Exit Boucan? The Anchor Watch will stop monitoring while OpenCPN is closed.",
            parent=self.root
        ):
            return
        self.worker.stop_flag.set()
        self.solar.stop.set()
        try:
            self.store.flush_solar()
            self.navigation.close()
        finally:
            self.root.destroy()

if __name__=="__main__":
    root = tk.Tk()
    root.tk.call("package", "require", "msgcat")
    root.tk.call("::msgcat::mclocale", "en")
    App(root)
    root.mainloop()
