#!/usr/bin/env python3
"""Boucan battery monitor - Raspberry Pi desktop edition."""
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import time, queue, sqlite3, csv, json, os, math
from pathlib import Path
from datetime import datetime
from collections import deque

BG="#111816"; PANEL="#192420"; INK="#e9eee6"; MUTED="#98aaa0"
GREEN="#8bc4a5"; COPPER="#db9a72"; GRID="#34443d"; RED="#f0a0a0"
DATA=Path.home()/".local/share/boucan-battery-monitor/data"

class Store:
    def __init__(self):
        DATA.mkdir(parents=True,exist_ok=True)
        self.db=sqlite3.connect(DATA/"monitor-v2.sqlite")
        self.db.execute("CREATE TABLE IF NOT EXISTS samples(t REAL PRIMARY KEY, amps REAL NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS journal(k TEXT PRIMARY KEY, date TEXT, data TEXT)")
        self.db.commit()
    def sample(self,t,a):
        self.db.execute("INSERT OR REPLACE INTO samples VALUES(?,?)",(t,a))
        self.db.execute("DELETE FROM samples WHERE t<?",(t-7*86400,))
        self.db.commit()
    def points(self,start,group=60):
        return self.db.execute("SELECT avg(t),avg(amps) FROM samples WHERE t>=? GROUP BY CAST(t/? AS INTEGER) ORDER BY t",(start,group)).fetchall()
    def event(self,e):
        self.db.execute("INSERT OR IGNORE INTO journal VALUES(?,?,?)",(e["key"],e["date"],json.dumps(e)))
        self.db.commit()
    def events(self):
        return [json.loads(r[0]) for r in self.db.execute("SELECT data FROM journal ORDER BY date DESC")]

class Plot(tk.Canvas):
    def __init__(self,parent,title,seconds):
        super().__init__(parent,bg=PANEL,highlightthickness=0,height=145)
        self.title=title; self.seconds=seconds
    def draw(self,points,now):
        self.delete("all")
        w,h=self.winfo_width(),self.winfo_height()
        if w<120 or h<90:return
        l,r,t,b=47,w-14,36,h-25
        self.create_text(14,15,text=self.title,fill=INK,anchor="w",font=("DejaVu Sans",11,"bold"))
        ceiling=max(5,math.ceil(max((v for _,v in points),default=0)/5)*5)
        for i in range(3):
            val=ceiling*i/2
            y=b-(b-t)*i/2
            self.create_line(l,y,r,y,fill=GRID)
            self.create_text(l-6,y,text=f"{val:g}",fill=MUTED,anchor="e",font=("DejaVu Sans",9))
        self.create_text(l, h-10,text="−24 h" if self.seconds==86400 else "−60 s",fill=MUTED,anchor="w",font=("DejaVu Sans",9))
        self.create_text(r,h-10,text="Now",fill=MUTED,anchor="e",font=("DejaVu Sans",9))
        self.create_text(14,t,text="A",fill=MUTED,anchor="w")
        groups=[]; segment=[]; last=None
        gap=150 if self.seconds==86400 else 4
        for ts,v in points:
            if ts<now-self.seconds or ts>now: continue
            if last is not None and ts-last>gap:
                groups.append(segment);segment=[]
            x=l+(r-l)*(ts-(now-self.seconds))/self.seconds
            y=b-(b-t)*max(0,v)/ceiling
            segment.append((x,y));last=ts
        if segment:groups.append(segment)
        for seg in groups:
            if len(seg)==1:
                x,y=seg[0];self.create_oval(x-2,y-2,x+2,y+2,fill=GREEN,outline="")
                continue
            # Monotone smoothstep interpolation, bounded by the adjacent measurements.
            coords=[]
            for (x0,y0),(x1,y1) in zip(seg,seg[1:]):
                n=max(2,min(16,int(x1-x0)+1))
                for j in range(n):
                    q=j/n;s=q*q*(3-2*q)
                    coords.extend((x0+(x1-x0)*q,y0+(y1-y0)*s))
            coords.extend(seg[-1])
            self.create_line(*coords,fill=GREEN,width=2,capstyle=tk.ROUND,joinstyle=tk.ROUND)
        if not points:
            self.create_text((l+r)/2,(t+b)/2,text="Waiting for measurements",fill=MUTED,font=("DejaVu Sans",11))

class App:
    def __init__(self,root):
        self.root=root
        root.title("Boucan battery monitor")
        root.configure(bg=BG)
        root.attributes("-fullscreen",True)
        root.bind("<F11>",lambda e:root.attributes("-fullscreen",not root.attributes("-fullscreen")))
        root.bind("<Escape>",lambda e:root.attributes("-fullscreen",False))
        root.protocol("WM_DELETE_WINDOW",self.close)
        self.store=Store();self.q=queue.Queue();self.last=None;self.stamp=0;self.link=False;self.pending=False
        self.recent=deque(maxlen=240);self.day=[];self.day_refresh=0
        self.vars={}
        style=ttk.Style(root);style.theme_use("clam")
        style.configure("Treeview",background=PANEL,fieldbackground=PANEL,foreground=INK,rowheight=32,borderwidth=0)
        style.configure("Treeview.Heading",background=GRID,foreground=INK)
        top=tk.Frame(root,bg=BG);top.pack(fill="x",padx=18,pady=(12,8))
        tk.Label(top,text="Boucan",font=("DejaVu Sans",23,"bold"),bg=BG,fg=INK).pack(side="left")
        self.lbl(top,"Battery monitor",MUTED,11).pack(side="left",padx=12)
        self.var(top,"state","Starting",GREEN,11).pack(side="right")
        self.btn(top,"History",self.history).pack(side="right",padx=12)
        main=tk.Frame(root,bg=BG);main.pack(fill="both",expand=True,padx=14,pady=(0,12))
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
        controls=tk.Frame(left,bg=BG);controls.pack(fill="x",pady=(6,2))
        self.mos={}
        for key in ("charge","discharge"):
            b=self.btn(controls,key.title()+" —",lambda k=key:self.confirm(k))
            b.pack(side="left",fill="x",expand=True,padx=2)
            b.configure(state="disabled");self.mos[key]=b
        self.var(left,"alarm","No current data",MUTED,10,wrap=360).pack(anchor="w",fill="x",pady=4)
        self.var(left,"detail","",MUTED,9,wrap=360).pack(anchor="w",fill="x")
        self.plot24=Plot(right,"Discharge · last 24 hours",86400)
        self.plot60=Plot(right,"Discharge · last 60 seconds",60)
        for plot in (self.plot24,self.plot60):plot.pack(fill="both",expand=True,pady=3)
        self.var(right,"journal","History · offline",MUTED,10).pack(anchor="w",pady=3)
        from transport import Worker
        self.worker=Worker(self.q);self.worker.start()
        self.tick()
    def lbl(self,parent,text,color=INK,size=12,bg=BG,wrap=0):
        return tk.Label(parent,text=text,fg=color,bg=bg,font=("DejaVu Sans",size),anchor="w",justify="left",wraplength=wrap)
    def var(self,parent,key,initial,color,size,bg=BG,wrap=0):
        v=tk.StringVar(value=initial);self.vars[key]=v
        l=self.lbl(parent,"",color,size,bg,wrap);l.configure(textvariable=v);return l
    def set(self,key,val):self.vars[key].set(val)
    def btn(self,parent,text,command):
        return tk.Button(parent,text=text,command=command,bg=GRID,fg=INK,activebackground=GREEN,activeforeground=BG,relief="flat",padx=8,pady=5,font=("DejaVu Sans",10),disabledforeground=MUTED)
    def confirm(self,key):
        if self.pending or not self.link or not self.last or time.time()-self.stamp>8:return
        enabled=not self.last[key]
        action=("Enable" if enabled else "Disable")+" "+key
        if messagebox.askyesno(action,action+"? This changes the battery output permission and may interrupt charging or connected loads."):
            if not self.link or time.time()-self.stamp>8:return
            self.pending=True
            self.worker.commands.put((key,enabled,time.monotonic()))
            self.set("detail","Waiting for confirmation…")
    def update(self,ts,s):
        self.last=s;self.stamp=ts
        self.store.sample(ts,max(0,-s["current"]))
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
        for k,b in self.mos.items(): b.configure(text=k.title()+(" on" if s[k] else " off"))
    def tick(self):
        now=time.time()
        try:
            while True:
                kind,val=self.q.get_nowait()
                if kind=="state":
                    self.link=val=="Connected";self.set("state",val)
                    if not self.link:
                        self.pending=False
                        self.set("alarm","Offline · alarm status unknown")
                elif kind=="sample": self.update(*val)
                elif kind=="capacity":self.cap=val
                elif kind=="error":self.set("detail",val)
                elif kind=="result":
                    self.pending=False;messagebox.showinfo("Battery command" if val[0] else "Command not confirmed",val[1])
                elif kind=="journal":self.store.event(val)
                elif kind=="journal_state":self.set("journal","History · "+val)
        except queue.Empty:pass
        fresh=self.link and self.last is not None and now-self.stamp<8
        if not fresh and self.last:
            self.set("alarm","Offline / stale · alarm status unknown")
        for b in self.mos.values():b.configure(state="normal" if fresh and not self.pending else "disabled")
        if self.last:
            self.gauge.delete("all");w=self.gauge.winfo_width()
            self.gauge.create_rectangle(0,0,w,7,fill=GRID,outline="")
            self.gauge.create_rectangle(0,0,w*self.last["soc"]/100,7,fill=GREEN if fresh else MUTED,outline="")
        if now-self.day_refresh>5:
            self.day=self.store.points(now-86400);self.day_refresh=now
        self.plot24.draw(self.day,now)
        self.plot60.draw(list(self.recent),now)
        self.root.after(200,self.tick)
    def history(self):
        events=self.store.events()
        win=tk.Toplevel(self.root,bg=BG);win.title("Battery history");win.attributes("-fullscreen",True)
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
        self.lbl(bar,f"{len(events)} events",MUTED,11).pack(side="right",padx=12)
        filters=tk.Frame(win,bg=BG);filters.pack(fill="x",padx=16)
        body=tk.Frame(win,bg=BG);body.pack(fill="both",expand=True,padx=16,pady=8)
        tree=ttk.Treeview(body,columns=("date","flow","soc","voltage","current"),show="headings")
        for key,label,width in (("date","BMS time",190),("flow","State",110),("soc","Charge",90),("voltage","Voltage",90),("current","Current",90)):
            tree.heading(key,text=label);tree.column(key,width=width,anchor="w")
        scroll=ttk.Scrollbar(body,orient="vertical",command=tree.yview);tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right",fill="y");tree.pack(fill="both",expand=True)
        tree.tag_configure("Charge",foreground=GREEN);tree.tag_configure("Discharge",foreground=COPPER)
        def flow(e):return "Charge" if e["current"]>1 else "Discharge" if e["current"]< -1 else "Idle"
        visible={}
        def refresh(which):
            tree.delete(*tree.get_children());visible.clear()
            for e in events:
                state=flow(e)
                if which!="All" and which!=state:continue
                key=tree.insert("","end",values=(e["date"].replace("T"," "),state,f'{e["soc"]:.1f} %',f'{e["voltage"]:.1f} V',f'{e["current"]:+.1f} A'),tags=(state,))
                visible[key]=e
        for which in ("All","Charge","Discharge","Idle"):self.btn(filters,which,lambda w=which:refresh(w)).pack(side="left",padx=2)
        def details(_):
            selected=tree.selection()
            if selected:
                e=visible[selected[0]]
                messagebox.showinfo(e["date"],"Cells: "+" / ".join(map(str,e["cells"]))+" mV\nTemperatures: "+" / ".join(map(str,e["temps"]))+" °C",parent=win)
        tree.bind("<Double-1>",details);refresh("All")
    def close(self):
        self.worker.stop_flag.set();self.root.destroy()

if __name__=="__main__":
    root=tk.Tk();App(root);root.mainloop()
