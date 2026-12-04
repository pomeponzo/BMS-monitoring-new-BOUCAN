import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import csv, json, time, queue, threading
from datetime import datetime
import minimalmodbus
from serial.tools import list_ports

# Candidate EPEVER Tracer map; not validated on MP3749 firmware.
# address, label, scale, words, signed, function
DATA=[
(0x3100,"Tension solaire V",100,1,False,4),(0x3101,"Courant solaire A",100,1,False,4),
(0x3102,"Puissance solaire W",100,2,False,4),(0x3104,"Tension batterie V",100,1,False,4),
(0x3105,"Courant charge A",100,1,False,4),(0x3106,"Puissance charge W",100,2,False,4),
(0x310C,"Tension sortie V",100,1,False,4),(0x310D,"Courant sortie A",100,1,False,4),
(0x310E,"Puissance sortie W",100,2,False,4),(0x3110,"Température batterie °C",100,1,True,4),
(0x3111,"Température contrôleur °C",100,1,True,4),(0x311A,"SOC %",1,1,False,4),
(0x3200,"État batterie brut",1,1,False,4),(0x3201,"État charge brut",1,1,False,4),
(0x3202,"État décharge brut",1,1,False,4),
(0x3300,"PV maximum jour V",100,1,False,4),(0x3301,"PV minimum jour V",100,1,False,4),
(0x3302,"Batterie maximum jour V",100,1,False,4),(0x3303,"Batterie minimum jour V",100,1,False,4)]
for a,n in [(0x3304,"Consommation jour"),(0x3306,"Consommation mois"),(0x3308,"Consommation année"),(0x330A,"Consommation totale"),(0x330C,"Production jour"),(0x330E,"Production mois"),(0x3310,"Production année"),(0x3312,"Production totale")]:
    DATA.append((a,n+" kWh",100,2,False,4))
DATA.append((0x331B,"Courant batterie net A",100,2,True,4))
PARAM=[(0x9000,"Type batterie",1),(0x9001,"Capacité Ah",1),(0x9002,"Compensation température mV/°C/2V",100)]
for i,n in enumerate(["Coupure surtension","Limite charge","Retour surtension","Égalisation","Boost","Floating","Retour boost","Retour tension basse","Retour alerte basse","Alerte tension basse","Coupure tension basse","Limite décharge"]):
    PARAM.append((0x9003+i,n+" V",100))
PARAM += [(0x9067,"Tension nominale (code)",1),(0x906A,"Sortie manuelle par défaut",1),(0x906B,"Durée égalisation min",1),(0x906C,"Durée boost min",1),(0x906D,"Décharge batterie %",1),(0x906E,"Charge batterie %",1),(0x9070,"Mode charge (code)",1)]

class App:
    def __init__(self,root):
        self.root=root; self.dev=None; self.busy=False; self.q=queue.Queue(); self.samples=[]; self.params={}; self.live={}; self.connected=False
        root.title("BOUCAN / SOLAR — MP3749"); root.geometry("1120x760"); root.configure(bg="#eeede4")
        style=ttk.Style(); style.theme_use("clam"); style.configure(".",background="#eeede4",foreground="#183d35",font=("Segoe UI",11)); style.configure("Treeview",rowheight=28,fieldbackground="#faf9f1"); style.configure("Treeview.Heading",background="#183d35",foreground="white")
        top=ttk.Frame(root,padding=16); top.pack(fill="x")
        ttk.Label(top,text="BOUCAN / SOLAR",font=("Bahnschrift",24,"bold")).pack(side="left")
        self.status=tk.StringVar(value="Déconnecté • profil EPEVER expérimental")
        ttk.Label(top,textvariable=self.status).pack(side="right")
        bar=ttk.Frame(root,padding=8); bar.pack(fill="x")
        self.port=ttk.Combobox(bar,width=14,values=[p.device for p in list_ports.comports()]); self.port.pack(side="left")
        ttk.Button(bar,text="Ports",command=lambda:self.port.configure(values=[p.device for p in list_ports.comports()])).pack(side="left")
        self.baud=ttk.Combobox(bar,width=9,values=[115200,9600,19200,38400,57600]); self.baud.set("115200"); self.baud.pack(side="left")
        self.addr=ttk.Entry(bar,width=5); self.addr.insert(0,"1"); self.addr.pack(side="left")
        ttk.Button(bar,text="Connecter",command=self.connect).pack(side="left"); ttk.Button(bar,text="Déconnecter",command=self.disconnect).pack(side="left")
        self.tabs=ttk.Notebook(root); self.tabs.pack(fill="both",expand=True,padx=12,pady=8)
        self.dash=ttk.Frame(self.tabs); self.settings=ttk.Frame(self.tabs); self.hist=ttk.Frame(self.tabs); self.diag=ttk.Frame(self.tabs)
        for f,n in [(self.dash,"SYNOPTIQUE"),(self.settings,"PARAMÈTRES"),(self.hist,"HISTORIQUE"),(self.diag,"DIAGNOSTIC")]: self.tabs.add(f,text=n)
        panel=tk.Frame(self.dash,bg="#183d35"); panel.pack(fill="x",pady=8)
        self.hero=tk.Label(panel,text="— W",font=("Bahnschrift",48),bg="#183d35",fg="#fff"); self.hero.pack(pady=12)
        self.graph=tk.Canvas(panel,height=100,bg="#183d35",highlightthickness=0); self.graph.pack(fill="x")
        self.dt=self.table(self.dash,("Adresse","Mesure","Valeur"))
        self.pt=self.table(self.settings,("Adresse","Paramètre","Valeur","Accès"))
        pbar=ttk.Frame(self.settings); pbar.pack(fill="x")
        ttk.Button(pbar,text="Lire les paramètres",command=self.read_params).pack(side="left")
        ttk.Button(pbar,text="Exporter configuration",command=self.save_params).pack(side="left")
        ttk.Button(pbar,text="Modifier le paramètre sélectionné",command=self.edit).pack(side="left")
        self.pt.bind("<Double-1>",lambda e:self.edit()); self.unlock=tk.BooleanVar(); ttk.Checkbutton(pbar,text="Autoriser écritures (profil vérifié)",variable=self.unlock).pack(side="left")
        ttk.Label(self.settings,text="Double-cliquer sur un paramètre lu pour le modifier. Vérifier les limites de la batterie.").pack()
        self.ht=self.table(self.hist,("Heure","PV W","Batterie V","Charge A"))
        ttk.Button(self.hist,text="Exporter CSV",command=self.export).pack()
        controls=ttk.Frame(self.diag); controls.pack(fill="x")
        self.rawaddr=ttk.Entry(controls,width=10); self.rawaddr.insert(0,"0x3100"); self.rawaddr.pack(side="left")
        self.fn=ttk.Combobox(controls,width=5,values=[3,4]); self.fn.set("4"); self.fn.pack(side="left")
        self.count=ttk.Entry(controls,width=5); self.count.insert(0,"1"); self.count.pack(side="left")
        ttk.Button(controls,text="Lire registres bruts",command=self.raw).pack(side="left")
        self.log=tk.Text(self.diag,bg="#183d35",fg="#f5f2df",font=("Consolas",10)); self.log.pack(fill="both",expand=True)
        self.render(); root.after(100,self.drain); root.after(4000,self.tick)
    def table(self,parent,cols):
        frame=ttk.Frame(parent); frame.pack(fill="both",expand=True)
        t=ttk.Treeview(frame,columns=cols,show="headings"); s=ttk.Scrollbar(frame,command=t.yview); t.configure(yscrollcommand=s.set); s.pack(side="right",fill="y"); t.pack(fill="both",expand=True)
        for c in cols:t.heading(c,text=c);t.column(c,width=140)
        return t
    def run(self,func,done):
        if self.busy:return
        self.busy=True
        def work():
            try:self.q.put((done,func(),None))
            except Exception as e:self.q.put((done,None,str(e)))
        threading.Thread(target=work,daemon=True).start()
    def drain(self):
        try:
            while True:
                done,result,err=self.q.get_nowait();self.busy=False
                if err:self.status.set("Erreur : "+err);self.log.insert("end",err+"\n");messagebox.showerror("Communication",err)
                else:done(result)
        except queue.Empty:pass
        self.root.after(100,self.drain)
    def connect(self):
        if self.busy or self.connected:return
        try: port=self.port.get();baud=int(self.baud.get());addr=int(self.addr.get());assert port and 1<=addr<=247
        except Exception:messagebox.showerror("Port","Sélectionner COM, débit et adresse 1–247");return
        def work():
            d=minimalmodbus.Instrument(port,addr);d.serial.baudrate=baud;d.serial.timeout=.35;d.clear_buffers_before_each_transaction=True
            try:d.read_register(0x3100,2,4)
            except Exception:d.serial.close();raise
            return d
        def done(d):
            self.dev=d;self.connected=True;self.status.set("Réponse Modbus • profil non certifié");self.poll()
        self.run(work,done)
    def disconnect(self):
        if self.busy:return
        if self.dev:self.dev.serial.close()
        self.dev=None;self.connected=False;self.live={};self.params={};self.unlock.set(False);self.status.set("Déconnecté");self.render()
    def read(self,a,scale,words,signed,fn):
        r=self.dev.read_registers(a,words,fn);v=sum(x<<(16*i) for i,x in enumerate(r))
        if signed and v>=1<<(words*16-1):v-=1<<(words*16)
        return v/scale
    def poll(self):
        if not self.connected:return
        def work():
            out={}
            for a,n,s,w,sg,f in DATA:
                try:out[a]=self.read(a,s,w,sg,f)
                except Exception:pass
            return out
        def done(out):
            self.live=out
            if not out:self.status.set("Pas de réponse • mesures indisponibles")
            else:
                self.status.set("Réponse Modbus • profil non certifié")
                row=[datetime.now().isoformat(timespec="seconds"),out.get(0x3102),out.get(0x3104),out.get(0x3105)]
                self.samples.append(row);self.ht.insert("","end",values=row)
            self.render()
        self.run(work,done)
    def tick(self):
        self.poll();self.root.after(4000,self.tick)
    def render(self):
        for t in (self.dt,self.pt):t.delete(*t.get_children())
        for a,n,*_ in DATA:self.dt.insert("","end",values=(hex(a),n,self.live.get(a,"—")))
        for a,n,s in PARAM:self.pt.insert("","end",iid=str(a),values=(hex(a),n,self.params.get(a,"—"),"Modifiable" if a in self.params else "Non lu"))
        v=self.live.get(0x3102);self.hero.config(text="— W" if v is None else f"{v:.1f} W")
        self.graph.delete("all"); vals=[r[1] for r in self.samples[-90:] if r[1] is not None];w=max(1,self.graph.winfo_width());m=max([1]+vals)
        if len(vals)>1:self.graph.create_line(*[p for i,v in enumerate(vals) for p in (i*w/(len(vals)-1),95-v/m*85)],fill="#d78f65",width=2)
    def read_params(self):
        if not self.connected:return
        def work():
            out={}
            for a,n,s in PARAM:
                try:out[a]=self.read(a,s,1,False,3)
                except Exception:pass
            return out
        def done(v):self.params=v;self.render()
        self.run(work,done)
    def edit(self):
        from tkinter.simpledialog import askstring
        from decimal import Decimal, InvalidOperation
        if not self.connected or self.busy:
            messagebox.showwarning("Connexion","Connecter le MPPT et attendre la fin de la lecture.");return
        sel=self.pt.selection()
        if not sel:
            messagebox.showwarning("Paramètre","Sélectionner une ligne.");return
        a=int(sel[0])
        if a not in self.params:
            messagebox.showwarning("Lecture","Lire les paramètres avant modification.");return
        if not self.unlock.get():
            messagebox.showwarning("Écriture","Confirmer le profil et cocher Autoriser écritures.");return
        _,name,scale=next(p for p in PARAM if p[0]==a)
        old=round(self.params[a]*scale)
        value=askstring(name,"Nouvelle valeur (voir limites constructeur) :",initialvalue=str(self.params[a]),parent=self.root)
        if value is None:return
        try:
            d=Decimal(value.replace(",", "."))*scale
            if not d.is_finite() or d!=d.to_integral_value() or not 0<=d<=65535:raise ValueError()
            new=int(d)
            bounds={0x9001:(1,9999),0x9002:(0,900),0x906A:(0,1),0x906B:(0,180),0x906C:(0,180),0x906D:(0,100),0x906E:(0,100),0x9070:(0,1)}
            if a in bounds and not bounds[a][0]<=new<=bounds[a][1]:raise ValueError()
            if 0x9003<=a<=0x900E and not 900<=new<=6800:raise ValueError()
        except (ValueError,InvalidOperation,OverflowError):
            messagebox.showerror("Valeur","Valeur hors limites ou précision non supportée.");return
        if new==old:return
        if not messagebox.askyesno("Confirmation",f"{name} ({a:#06x}) : {old/scale:g} → {new/scale:g}\nProfil EPEVER candidat. Confirmer que le registre, la chimie et les limites de tension de la batterie ont été vérifiés. Une valeur incorrecte peut endommager la batterie."):
            return
        def work():
            if 0x9003<=a<=0x900E:
                block=self.dev.read_registers(0x9000,15,3)
                if block[0]!=0:raise ValueError("Sélectionner le type USER selon le manuel avant de modifier les tensions.")
                if block[a-0x9000]!=old:raise ValueError("Valeur modifiée depuis lecture.")
                block[a-0x9000]=new
                v=lambda addr:block[addr-0x9000]
                if not (v(0x9003)>v(0x9004)>=v(0x9006)>=v(0x9007)>=v(0x9008)>v(0x9009) and v(0x9003)>v(0x9005) and v(0x900A)>v(0x900D)>=v(0x900E) and v(0x900B)>v(0x900C)):
                    raise ValueError("Seuils incohérents : vérifier les relations de tension du manuel.")
            elif self.dev.read_register(a,0,3)!=old:raise ValueError("Valeur modifiée depuis lecture.")
            self.dev.write_registers(a,[new])
            actual=self.dev.read_register(a,0,3)
            if actual!=new:raise ValueError("Écriture non confirmée : relire les paramètres.")
            return actual/scale
        def done(v):
            self.params[a]=v;self.render();self.unlock.set(False)
            messagebox.showinfo("Lecture retour",f"{name} : {v:g} confirmé par le MPPT.")
            self.read_params()
        self.unlock.set(False)
        self.run(work,done)
    def raw(self):
        if not self.connected:return
        try:a=int(self.rawaddr.get(),0);n=int(self.count.get());f=int(self.fn.get());assert 0<=a<=65535 and 1<=n<=125 and a+n<=65536 and f in (3,4)
        except Exception:return
        self.run(lambda:self.dev.read_registers(a,n,f),lambda r:self.log.insert("end",f"FC{f} {a:#06x}: "+" ".join(f"{x:04X}" for x in r)+"\n"))
    def save_params(self):
        p=filedialog.asksaveasfilename(defaultextension=".json")
        if p:
            with open(p,"w",encoding="utf8") as f:json.dump({"profile":"EPEVER candidate","values":{hex(a):v for a,v in self.params.items()}},f,indent=2)
    def export(self):
        p=filedialog.asksaveasfilename(defaultextension=".csv")
        if p:
            with open(p,"w",newline="",encoding="utf-8-sig") as f:
                w=csv.writer(f);w.writerow(["Date","PV W","Batterie V","Charge A"]);w.writerows(self.samples)

if __name__=="__main__":
    root=tk.Tk();App(root);root.mainloop()
