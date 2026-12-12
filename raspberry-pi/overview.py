"""The full-screen energy overview. All timestamps are from actual reads."""
from collections import deque
from decimal import InvalidOperation
from math import ceil, floor
from queue import Empty
from statistics import fmean
import time
import tkinter as tk
from tkinter import messagebox, ttk

from mppt import CHOICES, DATA, PARAM, display_number, encode_parameter, validate_parameters

from visuals import AMBER, BG, BLUE, FONT, GREEN, GRID, HERO, INK, MUTED, PANEL, RED, card, label, plot

HISTORY = 600
CHARGE_HISTORY = 3 * 86400
CHARGE_BUCKET = 300
CHART_REFRESH_SECONDS = 5
THREE_DAY_MARKS = ((1/3, "2d ago"), (2/3, "1d ago"))
GAP_WARNING = "high voltage gap between MPPT and battery - the mppt remote voltage cable might be disconnected"


def metric(value, unit, precision=1, signed=False):
    if value is None:
        return "—"
    return f"{value:{'+' if signed else ''}.{precision}f} {unit}"


class Overview(tk.Canvas):
    def __init__(self, parent, app, solar):
        super().__init__(parent, bg=BG, highlightthickness=0)
        self.app = app
        self.solar = solar
        self.mppt = {}
        self.mppt_at = 0
        self.error = "MPPT offline"
        self.history = {key: deque(maxlen=900) for key in ("mppt", "bms", "gap")}
        now = time.time()
        self.charge_history = app.store.charge_points(now - CHARGE_HISTORY)
        self.solar_history = app.store.solar_points(now - CHARGE_HISTORY)
        self.next_history_refresh = time.monotonic() + 20
        self.history["gap"].extend(app.store.voltage_gaps(now - HISTORY))
        self.chart_mode = "soc"
        self.settings = None
        self.layout = None
        self.flow_state = None
        self.chart_state = None
        self.chart_images = ()
        self.next_chart_draw = 0
        self.bind("<Configure>", lambda event: self.draw())
        self.bind("<Button-1>", self.activate_chart_switch)

    def battery_sample(self, timestamp, data):
        self.history["bms"].append((timestamp, data["voltage"]))

    def live_gap(self, now):
        if (self.error or not self.app.link or not self.app.last or 0x3104 not in self.mppt
                or now-self.app.stamp >= 8 or now-self.mppt_at >= 10
                or abs(self.app.stamp-self.mppt_at) > 4):
            return None
        return self.mppt[0x3104] - self.app.last["voltage"]

    def record_gap(self, now):
        points = self.history["gap"]
        if points and self.mppt_at <= points[-1][0]:
            return
        gap = self.live_gap(now)
        if gap is not None:
            self.app.store.record_voltage_gap(self.mppt_at, gap)
            points.append((self.mppt_at, gap))

    def poll(self, visible):
        while True:
            try:
                kind, data = self.solar.events.get_nowait()
            except Empty:
                break
            if kind == "sample":
                self.mppt_at, self.mppt = data
                self.error = ""
                if 0x3102 in self.mppt:
                    self.app.store.record_solar(self.mppt_at, self.mppt[0x3102])
                if 0x3104 in self.mppt:
                    self.history["mppt"].append((self.mppt_at, self.mppt[0x3104]))
            elif kind == "offline":
                self.error = data
            elif self.settings and self.settings.winfo_exists():
                if kind == "settings":
                    self.render_settings(data)
                elif kind == "settings_error":
                    self.settings_status.set(data)
                    self.read_settings_button.configure(state="normal")
        now = time.time()
        self.record_gap(now)
        if visible and time.monotonic() >= self.next_history_refresh:
            self.solar_history = self.app.store.solar_points(now - CHARGE_HISTORY)
            if self.chart_mode == "soc":
                self.charge_history = self.app.store.charge_points(now - CHARGE_HISTORY)
            self.next_history_refresh = time.monotonic() + 20

    def average_gap(self, now):
        gaps = [gap for timestamp, gap in self.history["gap"] if now-HISTORY <= timestamp <= now]
        return round(fmean(gaps), 9) if gaps else None

    def draw(self):
        width, height = self.winfo_width(), self.winfo_height()
        if width < 320 or height < 260:
            return
        layout = (width, height)
        resized = layout != self.layout
        self.layout = layout
        now = time.time()
        battery = self.app.last
        fresh = bool(battery and self.app.link and now-self.app.stamp < 8)
        mppt = self.mppt if not self.error and now-self.mppt_at < 10 else {}
        voltage_gap = metric(self.live_gap(now), "V", 2, True)
        mean_gap = self.average_gap(now)
        average = metric(mean_gap, "V", 2, True)
        warn_gap = mean_gap is not None and mean_gap > 0.15
        span = min(width-40, 1480)
        start = (width-span)/2
        content_height = min(height - 36, 820)
        top, gutter = (height - content_height) / 2, 16
        flow_height = min(310, max(136, (content_height - gutter) * .46))
        warning_height = 22 if warn_gap else 0
        bridge = min(146, max(46, span * .12))
        tile = (span-2*bridge)/3
        readings = tuple(mppt.get(reg) for reg in (0x3100, 0x3101, 0x3102, 0x3104, 0x3105, 0x3106, 0x3111, 0x3201, 0x330C))
        battery_readings = None
        if battery:
            battery_readings = (battery["soc"], battery["voltage"], battery["current"],
                                battery["remaining"], len(battery["alarms"]))
        flow_state = (bool(mppt), readings, battery_readings, fresh, voltage_gap, average, warn_gap)
        if resized or flow_state != self.flow_state:
            self.delete("energy-flow")
            first_new_item = len(self.find_all())
            self.draw_flow(start, top, tile, bridge, flow_height, mppt, battery, fresh, voltage_gap, average)
            if warn_gap:
                self.create_text(width/2, top+flow_height+(gutter+warning_height)/2,
                                 text=GAP_WARNING, width=round(span-12), fill=AMBER,
                                 font=(FONT, -10), justify="center")
            for item in self.find_all()[first_new_item:]:
                self.addtag_withtag("energy-flow", item)
            self.flow_state = flow_state

        chart_state = (self.chart_mode, warn_gap)
        clock = time.monotonic()
        if resized or chart_state != self.chart_state or clock >= self.next_chart_draw:
            self.delete("energy-charts")
            first_new_item = len(self.find_all())
            chart_y = top + flow_height + gutter + warning_height
            chart_height = content_height - flow_height - gutter - warning_height
            chart_width = (span - gutter) / 2
            self.chart_images = (
                self.draw_chart(start, chart_y, chart_width, chart_height, now, "pv"),
                self.draw_chart(start+chart_width+gutter, chart_y, chart_width, chart_height, now, self.chart_mode),
            )
            for item in self.find_all()[first_new_item:]:
                self.addtag_withtag("energy-charts", item)
            self.chart_state = chart_state
            self.next_chart_draw = clock + CHART_REFRESH_SECONDS

    def draw_flow(self, start, top, tile, bridge, height, mppt, battery, fresh, voltage_gap, average):
        positions = [start+i*(tile+bridge) for i in range(3)]
        pv = mppt.get(0x3102)
        output = mppt.get(0x3106)
        conversion = output-pv if pv is not None and output is not None else None
        self.draw_device(positions[0], top, tile, height, "Solar", AMBER,
                         metric(pv, "W", 0), "PV input" if mppt else "Offline",
                         (("Voltage", metric(mppt.get(0x3100), "V")),
                          ("Current", metric(mppt.get(0x3101), "A")),
                          ("Today", metric(mppt.get(0x330C), "kWh", 2))))
        mode = ("Idle", "Float", "Boost", "Equalize")
        mppt_status = mode[(int(mppt[0x3201]) >> 2) & 3] if 0x3201 in mppt else ("Output" if mppt else "Offline")
        self.draw_device(positions[1], top, tile, height, "MPPT", BLUE,
                         metric(output, "W", 0), mppt_status,
                         (("Voltage", metric(mppt.get(0x3104), "V", 2)),
                          ("Temp.", metric(mppt.get(0x3111), "°C", 0))),
                         current=("Charge current", metric(mppt.get(0x3105), "A")))

        soc = battery["soc"] if battery is not None else None
        accent = GREEN if soc is None or soc > 35 else AMBER if soc > 15 else RED
        state = "Last reading" if battery else "Offline"
        if fresh:
            current = battery["current"]
            state = "Charging" if current > .3 else "Discharging" if current < -.3 else "Idle"
        entries = (("Voltage", metric(battery["voltage"] if battery else None, "V", 2)),
                   ("Remaining", metric(battery["remaining"] if battery else None, "Ah")))
        self.draw_device(positions[2], top, tile, height, "Battery", accent,
                         f"{soc:.1f}%" if soc is not None else "-", state, entries,
                         current=("Net current", metric(battery["current"] if battery else None, "A", 1, True)),
                         soc=soc, fresh=fresh)
        if fresh and battery["alarms"]:
            label(self,positions[2]+tile-12,top+12,f"Alerts · {len(battery['alarms'])}",10,RED,anchor="e")

        self.draw_bridge(positions[0]+tile, top, bridge, height, "Power Δ",
                         metric(conversion,"W",0,True), AMBER)
        self.draw_bridge(positions[1]+tile, top, bridge, height, "Voltage Δ", voltage_gap, BLUE, average)

    def draw_device(self, x, y, w, h, title, accent, reading, state, entries, *, current=None, soc=None, fresh=True):
        battery = title == "Battery"
        card(self,x,y,w,h,fill=HERO if battery else PANEL,outline="#315046" if battery else GRID)
        center = x+w/2
        self.draw_icon(center,y+h*.12,min(21,h*.085),title,accent)
        label(self,center,y+h*.25,title,min(18,h*.095),INK,anchor="center",bold=True)
        color = accent if fresh else MUTED
        size = min(78 if battery else 47, h*(.28 if battery else .20), (w-20)/4)
        label(self,center,y+h*.43,reading,size,color,anchor="center",bold=True)
        label(self,center,y+h*.58,state,min(13,h*.08),MUTED,anchor="center")
        if battery:
            left, right = x+w*.22, x+w*.78
            progress_y = y+h*.635
            self.create_line(left,progress_y,right,progress_y,fill="#28443d",width=4,capstyle="round")
            if soc is not None and soc > 0:
                self.create_line(left,progress_y,left+(right-left)*min(soc/100,1),progress_y,
                                 fill=color,width=4,capstyle="round")
        if current:
            current_label, current_value = current
            if w < 150:
                current_label = current_label.split()[0]
            card(self,x+10,y+h*.675,w-20,h*.145,fill="#213730" if battery else "#1c2c40")
            label(self,x+14,y+h*.748,current_label,min(12,w/18),INK)
            label(self,x+w-14,y+h*.748,current_value,min(25,h*.113,(w-40)/8),color,anchor="e",bold=True)
        else:
            self.create_line(x+12,y+h*.82,x+w-12,y+h*.82,fill=GRID)
        for i,(name,value) in enumerate(entries):
            px=x+(i+.5)*w/len(entries)
            label(self,px,y+h*.865,name,min(12,w/21),MUTED,anchor="center")
            label(self,px,y+h*.94,value,min(17,w/13,h*.10),INK if fresh else MUTED,anchor="center",bold=True)

    def draw_bridge(self, x, y, w, h, title, value, accent, average=None):
        center = x+w/2
        level = y+h*.49
        self.create_line(x+8,level,x+w-8,level,fill=GRID,width=2,arrow="last",arrowshape=(7,9,3))
        badge_width = w - 12
        card(self, center-badge_width/2, level-35, badge_width, 29)
        label(self,center,level-48,title,min(11,w/8),MUTED,anchor="center")
        label(self,center,level-20,value,min(18,w/5),accent,anchor="center",bold=True)
        if average is not None:
            label(self,center,level+20,"10-min avg",10,MUTED,anchor="center")
            label(self,center,level+36,average,12,INK,anchor="center")

    def draw_icon(self, x, y, r, name, color):
        if name == "Solar":
            self.create_oval(x-r*.19,y-r*.72,x+r*.19,y-r*.34,outline=color,width=2)
            self.create_line(x-r*.78,y+r*.32,x-r*.56,y-r*.13,x+r*.56,y-r*.13,x+r*.78,y+r*.32,
                             x-r*.78,y+r*.32,fill=color,width=2,joinstyle="round")
            self.create_line(x-r*.67,y+r*.09,x+r*.67,y+r*.09,fill=color)
            self.create_line(x-r*.25,y-r*.12,x-r*.32,y+r*.32,fill=color)
            self.create_line(x+r*.25,y-r*.12,x+r*.32,y+r*.32,fill=color)
            self.create_line(x,y+r*.32,x,y+r*.63,fill=color,width=2)
            self.create_line(x-r*.32,y+r*.63,x+r*.32,y+r*.63,fill=color,width=2)
        elif name == "MPPT":
            self.create_rectangle(x-r*.58,y-r*.68,x+r*.58,y+r*.68,outline=color,width=2)
            self.create_line(x-r*.40,y-r*.32,x-r*.18,y-r*.32,x-r*.08,y-r*.52,
                             x+r*.08,y-r*.17,x+r*.22,y-r*.32,x+r*.40,y-r*.32,fill=color,width=2)
            for offset in (-.32,0,.32):
                self.create_line(x+r*offset,y+r*.33,x+r*offset,y+r*.52,fill=color,width=2)
        else:
            self.create_rectangle(x-r*.77,y-r*.43,x+r*.59,y+r*.43,outline=color,width=2)
            self.create_line(x+r*.68,y-r*.18,x+r*.77,y-r*.18,x+r*.77,y+r*.18,x+r*.68,y+r*.18,fill=color,width=2)
            self.create_line(x-r*.53,y,x-r*.21,y,fill=color,width=2)
            self.create_line(x+r*.12,y,x+r*.44,y,fill=color,width=2)
            self.create_line(x+r*.28,y-r*.15,x+r*.28,y+r*.15,fill=color,width=2)

    def draw_chart(self, x, y, w, h, now, mode):
        compact = w < 240 and mode in ("soc", "bms")
        if h < (112 if compact else 90):
            return
        card(self,x,y,w,h)
        title = {"soc":"Charge history", "bms":"Battery voltage", "pv":"Solar power"}[mode]
        label(self,x+16,y+22,title,15,bold=True)
        if mode in ("soc", "bms"):
            switch_y = y + (32 if compact else 11)
            self.chart_switch(x+w-109,switch_y,"SOC","soc")
            self.chart_switch(x+w-65,switch_y,"Voltage","bms")
        plot_top = y + (77 if compact else 54)
        legend_y = y + (66 if compact else 42)
        if mode == "pv":
            points = self.solar_history
            if not self.error and now-self.mppt_at < 10 and 0x3102 in self.mppt:
                if not points or points[-1][0] < self.mppt_at:
                    points = points + [(self.mppt_at, self.mppt[0x3102])]
            samples = [watts for timestamp, watts in points if now-CHARGE_HISTORY <= timestamp <= now]
            high = max(30, ceil(max(samples, default=0)/30)*30)
            label(self,x+16,y+42,"Last 3 days",10,MUTED)
            label(self,x+w-17,y+43,"W",10,MUTED,anchor="e")
            return plot(self,(x+47,y+54,x+w-16,y+h-29),[(points,AMBER)],now,CHARGE_HISTORY,(0,high),"W",
                        window="3d ago",max_gap=CHARGE_BUCKET*1.5,time_marks=THREE_DAY_MARKS)
        if mode == "soc":
            points = self.charge_history
            if self.app.last and (not points or points[-1][0] < self.app.stamp):
                points = points + [(self.app.stamp,self.app.last["soc"])]
            samples = [value for timestamp,value in points if now-CHARGE_HISTORY <= timestamp <= now]
            low = max(0,min(80,floor((min(samples,default=20)-4)/10)*10))
            high = min(100,max(low+20,ceil((max(samples,default=100)+2)/10)*10))
            label(self,x+16,legend_y,"Last 3 days",10,MUTED)
            return plot(self,(x+47,plot_top,x+w-16,y+h-29),[(points,GREEN)],now,CHARGE_HISTORY,(low,high),"%",
                        window="3d ago",max_gap=CHARGE_BUCKET*1.5,time_marks=THREE_DAY_MARKS)
        if mode == "bms":
            series = [(self.history["bms"], GREEN), (self.history["mppt"], BLUE)]
            samples = [v for points,_ in series for t,v in points if now-HISTORY<=t<=now]
            low=floor(min(samples,default=12)*2)/2
            high=max(low+.5,ceil(max(samples,default=13)*2)/2)
            unit, limits, response = "V", (low, high), 2.5
            label(self,x+16,legend_y,"BMS",10,GREEN)
            label(self,x+53,legend_y,"MPPT",10,BLUE)
            bms = self.app.last
            if (w >= 400 and bms and self.app.link and now-self.app.stamp < 8 and not self.error
                    and abs(self.app.stamp-self.mppt_at) <= 4 and {0x3104, 0x3105} <= self.mppt.keys()):
                voltage = metric(self.mppt[0x3104]-bms["voltage"],"V",2,True)
                current = metric(self.mppt[0x3105]-bms["current"],"A",1,True)
                label(self,x+96,y+40,f"Δ {voltage}  ·  {current}",10,MUTED)
        label(self,x+w-17,legend_y,unit,10,MUTED,anchor="e")
        first = min((p[0][0] for p,_ in series if p), default=now)
        elapsed = now-first
        duration = next((window for window in (60, 120, 300) if elapsed <= window), HISTORY)
        return plot(self,(x+47,plot_top,x+w-16,y+h-29),series,now,duration,limits,unit,
                    window=f"{duration//60} min ago",max_gap=8.5,response=response)

    def chart_switch(self, x, y, text, mode):
        tag = f"chart-{mode}"
        active = mode == self.chart_mode
        width = 57 if mode == "bms" else 41
        card(self,x,y,width,25,fill="#223449" if active else PANEL,outline=GRID,tags=(tag,))
        label(self,x+width/2,y+12.5,text,10,INK if active else MUTED,anchor="center",bold=active,tags=(tag,))

    def activate_chart_switch(self, _event):
        tags = self.gettags("current")
        for mode in ("soc", "bms"):
            if f"chart-{mode}" in tags:
                self.chart_mode = mode
                self.next_history_refresh = 0
                self.draw()
                return

    def open_telemetry(self):
        window=tk.Toplevel(self.app.root,bg=BG)
        window.title("MPPT data")
        window.geometry("590x620")
        table=ttk.Treeview(window,columns=("label","value"),show="headings")
        table.heading("label",text="Parameter")
        table.heading("value",text="Value")
        table.column("label",width=365)
        scroll=ttk.Scrollbar(window,command=table.yview)
        table.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right",fill="y")
        table.pack(fill="both",expand=True)
        for address,label,*_ in DATA:
            table.insert("","end",iid=str(address),values=(label,"—"))
        def refresh():
            if not table.winfo_exists():
                return
            fresh=not self.error and time.time()-self.mppt_at<10
            for address,label,*_ in DATA:
                value=self.mppt.get(address) if fresh else None
                table.item(str(address),values=(label,"—" if value is None else f"{value:g}"))
            table.after(750,refresh)
        refresh()

    def open_settings(self):
        if self.settings and self.settings.winfo_exists():
            self.settings.lift()
            return
        window=self.settings=tk.Toplevel(self.app.root,bg=BG)
        window.title("MPPT settings")
        window.geometry("860x690")
        self.settings_status=tk.StringVar(value="")
        toolbar=tk.Frame(window,bg=BG)
        toolbar.pack(fill="x",padx=14,pady=8)
        self.read_settings_button=self.app.btn(toolbar,"Refresh",self.request_settings)
        self.read_settings_button.pack(side="left")
        tk.Label(toolbar,textvariable=self.settings_status,bg=BG,fg=MUTED,wraplength=550).pack(side="left",padx=10)
        self.settings_body=tk.Frame(window,bg=BG)
        self.settings_body.pack(fill="both",expand=True,padx=14,pady=8)
        self.request_settings()

    def request_settings(self):
        if self.error or time.time()-self.mppt_at>10:
            self.settings_status.set("MPPT offline")
            return
        for widget in self.settings_body.winfo_children():
            widget.destroy()
        self.settings_status.set("Reading…")
        self.read_settings_button.configure(state="disabled")
        self.solar.commands.put(("read",None))

    def render_settings(self, baseline):
        for widget in self.settings_body.winfo_children():
            widget.destroy()
        self.read_settings_button.configure(state="normal")
        self.settings_status.set("")
        fields={}
        for i,(address,label,scale) in enumerate(PARAM):
            col=i//14*2
            row=i%14
            tk.Label(self.settings_body,text=label,bg=BG,fg=INK,anchor="w").grid(row=row,column=col,sticky="ew",padx=4,pady=3)
            choices=dict(CHOICES.get(address,{}))
            if choices and address in baseline:
                choices.setdefault(baseline[address],f"Code {baseline[address]}")
                entry=ttk.Combobox(self.settings_body,width=15,values=list(choices.values()),state="readonly")
                entry.set(choices[baseline[address]])
            else:
                choices={}
                entry=ttk.Entry(self.settings_body,width=9)
                if address in baseline:
                    entry.insert(0,f"{display_number(address,baseline[address]):g}")
            entry.grid(row=row,column=col+1,padx=(3,12))
            if address in baseline:
                fields[address]=(entry,label,choices)
            else:
                entry.insert(0,"—")
                entry.configure(state="disabled")
        def apply():
            target=baseline.copy()
            changes=[]
            try:
                for address,(entry,label,choices) in fields.items():
                    text = entry.get()
                    target[address] = (next(code for code,name in choices.items() if name == text)
                                       if choices else encode_parameter(address,text))
                    if target[address] != baseline[address]:
                        before = choices.get(baseline[address], f"{display_number(address,baseline[address]):g}")
                        changes.append(f"{label}  {before} → {text}")
                validate_parameters(baseline,target)
            except (ValueError,InvalidOperation,StopIteration) as error:
                messagebox.showerror("Invalid value",str(error),parent=self.settings)
                return
            if changes and messagebox.askyesno("Apply MPPT settings?","\n".join(changes),parent=self.settings):
                self.settings_status.set("Verifying…")
                self.read_settings_button.configure(state="disabled")
                apply_button.configure(state="disabled")
                self.solar.commands.put(("apply",(baseline,target)))
        apply_button=self.app.btn(self.settings_body,"Apply",apply)
        apply_button.grid(row=15,column=0,columnspan=4,sticky="ew",pady=10)
