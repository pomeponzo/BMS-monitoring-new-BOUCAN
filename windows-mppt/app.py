import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import csv, json, time, queue, threading
from datetime import datetime
import minimalmodbus
from serial.tools import list_ports

# EPEVER register map, read on MP3749 via COM3 at 115200 baud.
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

PARAM += [
    (0x9017,"Température batterie maximale (°C)",100),
    (0x9018,"Température batterie minimale (°C)",100),
    (0x9019,"Température contrôleur maximale (°C)",100),
    (0x901A,"Température de reprise contrôleur (°C)",100),
    (0x9063,"Rétroéclairage (s)",1),
    (0x903D,"Mode de sortie",1),
]
SIGNED_PARAMS = {0x9018}

def display_number(address, raw):
    if address in SIGNED_PARAMS and raw >= 32768:
        raw -= 65536
    return raw / NAMES[address][1]


class Controller:
    """One serial session, with readback after every write."""
    def __init__(self, port, baud, address):
        self.device = minimalmodbus.Instrument(port, address)
        self.device.serial.baudrate = baud
        self.device.serial.timeout = .35
        self.device.clear_buffers_before_each_transaction = True

    def close(self):
        self.device.serial.close()

    def registers(self, address, count=1, function=3):
        for attempt in range(2):
            try:
                return self.device.read_registers(address, count, function)
            except minimalmodbus.NoResponseError:
                if attempt:
                    raise
                time.sleep(.08)

    def parameters(self):
        core = self.registers(0x9000, 15)
        result = dict(zip(range(0x9000, 0x900F), core))
        for address, _, _ in PARAM[15:]:
            try:
                result[address] = self.registers(address)[0]
            except (minimalmodbus.ModbusException, OSError):
                pass
        return result

    def telemetry(self):
        result = {}
        for address, count in [(0x3100, 16), (0x3110, 2), (0x311A, 1),
                               (0x3200, 3), (0x3300, 20), (0x331B, 2)]:
            try:
                result.update(zip(range(address, address + count),
                                  self.registers(address, count, 4)))
            except (minimalmodbus.ModbusException, OSError):
                for a, _, _, words, _, function in DATA:
                    if address <= a < address + count:
                        try:
                            result.update(zip(range(a, a + words),
                                              self.registers(a, words, function)))
                        except (minimalmodbus.ModbusException, OSError):
                            pass
        decoded = {}
        for address, _, scale, words, signed, _ in DATA:
            if all(address + i in result for i in range(words)):
                value = sum(result[address + i] << (16 * i) for i in range(words))
                if signed and value >= 1 << (words * 16 - 1):
                    value -= 1 << (words * 16)
                decoded[address] = value / scale
        return decoded

    def verified_write(self, address, values):
        # A write timeout can mean the controller committed but the reply was lost.
        try:
            self.device.write_registers(address, values)
        except (minimalmodbus.ModbusException, OSError) as error:
            actual = self.registers(address, len(values))
            if actual != values:
                raise ValueError("Écriture refusée ou non confirmée. " + str(error)) from error
        time.sleep(.15)
        actual = self.registers(address, len(values))
        if actual != values:
            raise ValueError("Le MPPT a conservé ou ajusté certaines valeurs.")

    def apply(self, baseline, target):
        current = self.parameters()
        changed = {a for a, value in target.items() if baseline.get(a) != value}
        if not changed:
            return current
        # The voltage block is indivisible on the MP3749, including in LFP mode.
        if 0x9067 in changed or any(a < 0x900F for a in changed):
            if any(current.get(a) != baseline.get(a) for a in range(0x9000, 0x900F)):
                raise ValueError("La configuration a changé. Relisez les paramètres.")
        for a in changed:
            if current.get(a) != baseline.get(a):
                raise ValueError("La configuration a changé. Relisez les paramètres.")
        core = [target[a] for a in range(0x9000, 0x900F)]
        if 0x9067 in changed or 0x9000 in changed or any(0x9003 <= a <= 0x900E for a in changed):
            validate_voltages(core, baseline[0x9000], target.get(0x9067, 0))
        # Write the nominal voltage first when explicitly changed. The device
        # may reset its charge profile, so the complete requested block follows.
        if 0x9067 in changed:
            self.verified_write(0x9067, [target[0x9067]])
        if 0x9000 in changed or 0x9067 in changed:
            self.verified_write(0x9000, core)
        else:
            for a in (0x9001, 0x9002):
                if a in changed:
                    self.verified_write(a, [target[a]])
            if any(0x9003 <= a <= 0x900E for a in changed):
                self.verified_write(0x9003, core[3:])
        temperature_group = set(range(0x9017, 0x901B))
        if changed & temperature_group:
            if any(a not in target or current.get(a) != baseline.get(a) for a in temperature_group):
                raise ValueError("Relisez les quatre seuils de température.")
            self.verified_write(0x9017, [target[a] for a in range(0x9017, 0x901B)])
        for a in sorted(changed - temperature_group):
            if a >= 0x900F and a != 0x9067:
                self.verified_write(a, [target[a]])
        actual = self.parameters()
        if any(actual.get(a) != target[a] for a in changed):
            raise ValueError("Les valeurs relues diffèrent des valeurs demandées.")
        return actual


def validate_voltages(core, previous_type, nominal):
    _, _, _, cutoff, limit, reconnect, equalize, boost, floating, restart, low_reconnect, warning_reconnect, warning, low_cutoff, discharge = core
    factor = nominal if nominal in (1, 2, 3, 4) else max(1, round(limit / 1460))
    if not all(900 * factor <= v <= 1700 * factor for v in core[3:]):
        raise ValueError("Les tensions doivent être comprises entre 9 et 17 V par tranche de 12 V.")
    if not cutoff > limit >= equalize >= boost >= floating > restart:
        raise ValueError("Surtension > limite de charge ≥ égalisation ≥ boost ≥ floating > retour boost.")
    if not cutoff > reconnect:
        raise ValueError("Le retour surtension doit être inférieur à la coupure surtension.")
    if not low_reconnect > low_cutoff >= discharge or not warning_reconnect > warning >= discharge:
        raise ValueError("Vérifiez les seuils bas : retour > coupure/alerte ≥ limite de décharge.")
    lithium = core[0] >= 4 or (core[0] == 0 and previous_type >= 4)
    if restart <= (low_reconnect if lithium else low_cutoff):
        raise ValueError("Le retour boost doit être supérieur au seuil bas de reprise.")
    if lithium and (reconnect != limit or equalize != boost):
        raise ValueError("Lithium : retour surtension = limite de charge, égalisation = boost.")


CHALK = "#f4f2ec"
INK = "#172a25"
MUTED = "#66756b"
PINE = "#2d6f55"
CLAY = "#d6885d"
RULE = "#d2d8cf"
PAPER = "#e9ebe2"
WHITE = "#f5f6ee"
MONO = "Consolas"
FONT = "Segoe UI"
CHOICES = {
    0x9000: {0:"Personnalisé",1:"AGM / scellée",2:"Gel",3:"Plomb ouvert",4:"LiFePO₄ 12 V",
             5:"LiFePO₄ 24 V"},
    0x9067: {0:"Auto",1:"12 V",2:"24 V",3:"36 V",4:"48 V"},
    0x906A: {0:"Arrêt",1:"Marche"},
    0x9070: {0:"Tension",1:"SOC"},
    0x903D: {0:"Manuel",1:"Crépuscule",2:"Crépuscule + minuterie",3:"Horaire"},
}
GROUPS = [
    ("Batterie", [0x9000, 0x9067, 0x9001, 0x9002]),
    ("Charge", [0x9007, 0x9008, 0x9009, 0x9006, 0x906C, 0x906B]),
    ("Protection haute", [0x9003, 0x9004, 0x9005]),
    ("Protection basse", [0x900A, 0x900B, 0x900C, 0x900D, 0x900E]),
    ("Températures", [0x9017, 0x9018, 0x9019, 0x901A]),
    ("Sortie et mode de charge", [0x903D, 0x906A, 0x906D, 0x906E, 0x9070]),
    ("Écran", [0x9063]),
]
NAMES = {a: (n, s) for a, n, s in PARAM}
NAMES.update({0x9000:("Type de batterie",1),0x9067:("Tension nominale",1),
              0x9070:("Mode de charge",1),0x9007:("Boost · absorption (V)",100),
              0x9008:("Floating · maintien (V)",100),0x9006:("Égalisation (V)",100)})


class App:
    def __init__(self, root):
        self.root = root
        self.dev = None
        self.busy = False
        self.q = queue.Queue()
        self.samples = []
        self.params = {}
        self.live = {}
        self.fields = {}
        self.options = {}
        self.pages = {}
        self.nav = {}
        self.values = {}
        self.connected = False
        self.confirming = False
        root.title("Boucan · Solar monitor")
        root.geometry("1100x800")
        root.minsize(840, 650)
        root.configure(bg=CHALK)
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(".", background=CHALK, foreground=INK, font=(FONT, 10))
        style.configure("TCombobox", fieldbackground=WHITE, padding=6, bordercolor=RULE)
        style.configure("TEntry", fieldbackground=WHITE, padding=6, bordercolor=RULE)
        style.configure("Treeview", background=CHALK, fieldbackground=CHALK, foreground=INK,
                        rowheight=31, borderwidth=0, font=(FONT, 10))
        style.configure("Treeview.Heading", background=PAPER, foreground=MUTED, relief="flat")
        style.map("Treeview", background=[("selected", PINE)], foreground=[("selected", WHITE)])

        header = tk.Frame(root, bg=CHALK, padx=28, pady=17)
        header.pack(fill="x")
        brand = tk.Frame(header, bg=CHALK)
        brand.pack(side="left")
        self.label(brand, "BOUCAN", 22, bold=True).pack(anchor="w")
        self.label(brand, "Solar monitor  /  MP3749", 10, MUTED).pack(anchor="w")
        self.status = tk.StringVar(value="Hors ligne")
        tk.Label(header, textvariable=self.status, bg=CHALK, fg=PINE, font=(FONT, 11, "bold")).pack(side="right")
        self.rule(root)
        bar = tk.Frame(root, bg=CHALK, padx=28, pady=10)
        bar.pack(fill="x")
        ports = list(list_ports.comports())
        self.port = ttk.Combobox(bar, width=10, values=[p.device for p in ports])
        self.port.set(next((p.device for p in ports if p.vid == 0x0403), ports[0].device if ports else ""))
        self.port.pack(side="left", padx=(0,8))
        self.button(bar, "Actualiser", self.refresh_ports, secondary=True).pack(side="left", padx=(0,16))
        self.baud = ttk.Combobox(bar, width=9, values=[115200,9600,19200,38400,57600])
        self.baud.set("115200")
        self.baud.pack(side="left", padx=(0,8))
        self.addr = ttk.Entry(bar, width=4)
        self.addr.insert(0,"1")
        self.addr.pack(side="left", padx=(0,16))
        self.connection = self.button(bar, "Connecter", self.toggle)
        self.connection.pack(side="left")
        nav = tk.Frame(root, bg=CHALK, padx=28)
        nav.pack(fill="x")
        self.body = tk.Frame(root, bg=CHALK)
        self.body.pack(fill="both", expand=True)
        for name in ("Vue d’ensemble", "Réglages", "Historique", "Diagnostic"):
            self.pages[name] = tk.Frame(self.body, bg=CHALK)
            self.nav[name] = self.button(nav, name, lambda n=name:self.show(n), secondary=True)
            self.nav[name].pack(side="left", padx=(0,8), pady=(0,8))
        self.rule(root)
        self.make_dashboard()
        self.make_settings()
        self.make_history()
        self.make_diagnostic()
        self.show("Vue d’ensemble")
        root.after(100, self.drain)
        root.after(3000, self.tick)

    def label(self, parent, text, size=11, fg=INK, bold=False, bg=CHALK, mono=False):
        return tk.Label(parent, text=text, bg=bg, fg=fg,
                        font=(MONO if mono else FONT, size, "bold" if bold else "normal"), anchor="w")

    def button(self, parent, text, command, secondary=False):
        return tk.Button(parent, text=text, command=command, bg=PAPER if secondary else INK,
                         fg=INK if secondary else WHITE, activebackground=PINE,
                         activeforeground=WHITE, relief="flat", bd=0, padx=15, pady=8,
                         font=(FONT,10,"bold"), cursor="hand2")

    def rule(self, parent):
        tk.Frame(parent, bg=RULE, height=1).pack(fill="x")

    def show(self, name):
        for page in self.pages.values():
            page.pack_forget()
        for n,b in self.nav.items():
            b.configure(bg=INK if n==name else PAPER, fg=WHITE if n==name else INK)
        self.pages[name].pack(fill="both", expand=True)
        if name == "Réglages" and self.connected and not self.params and not self.busy:
            self.read_params()

    def scroll(self, parent):
        canvas = tk.Canvas(parent, bg=CHALK, highlightthickness=0)
        scrollbar = ttk.Scrollbar(parent, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        panel = tk.Frame(canvas, bg=CHALK, padx=28, pady=18)
        window = canvas.create_window(0,0,window=panel,anchor="nw")
        panel.bind("<Configure>", lambda e:canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e:canvas.itemconfigure(window,width=e.width))
        def wheel(event):
            w = event.widget
            while w is not None:
                if w == canvas:
                    canvas.yview_scroll(-int(event.delta/120), "units")
                    return
                w = getattr(w,"master",None)
        parent.bind_all("<MouseWheel>", wheel, add="+")
        return panel

    def make_dashboard(self):
        body = self.scroll(self.pages["Vue d’ensemble"])
        hero = tk.Frame(body,bg=INK,padx=24,pady=18)
        hero.pack(fill="x")
        self.label(hero,"Production solaire",12,"#b0c5b5",True,INK).pack(anchor="w")
        self.hero = self.label(hero,"— W",46,WHITE,bg=INK,mono=True)
        self.hero.pack(anchor="w")
        self.graph = tk.Canvas(hero,height=90,bg=INK,highlightthickness=0)
        self.graph.pack(fill="x")
        self.graph.bind("<Configure>",lambda e:self.draw_graph())
        metrics = tk.Frame(body,bg=CHALK)
        metrics.pack(fill="x",pady=(20,8))
        for i,(a,title,unit) in enumerate([(0x3104,"Batterie","V"),(0x3105,"Charge","A"),
                                             (0x3100,"Panneaux","V"),(0x330C,"Aujourd’hui","kWh")]):
            frame=tk.Frame(metrics,bg=CHALK,padx=8,pady=10)
            frame.grid(row=0,column=i,sticky="ew")
            metrics.columnconfigure(i,weight=1)
            self.label(frame,title,11,MUTED).pack(anchor="w")
            value=self.label(frame,"— "+unit,25,mono=True)
            value.pack(anchor="w")
            self.values[a]=(value,unit)
        self.rule(body)
        self.label(body,"Mesures",16,bold=True).pack(anchor="w",pady=(18,8))
        for i,(a,n,*_) in enumerate(DATA):
            row=tk.Frame(body,bg=CHALK,pady=5)
            row.pack(fill="x")
            self.label(row,n,11,MUTED).pack(side="left")
            v=self.label(row,"—",12,mono=True)
            v.pack(side="right")
            self.values[(a,)]=(v,"")
            self.rule(body)

    def make_settings(self):
        page=self.pages["Réglages"]
        footer=tk.Frame(page,bg=PAPER,padx=28,pady=12)
        footer.pack(side="bottom",fill="x")
        self.feedback=tk.StringVar(value="Connectez le MPPT pour lire ses réglages.")
        tk.Label(footer,textvariable=self.feedback,bg=PAPER,fg=INK,font=(FONT,10),wraplength=430,justify="left").pack(side="left")
        self.button(footer,"Appliquer",self.apply).pack(side="right",padx=(8,0))
        self.button(footer,"Relire",self.read_params,True).pack(side="right",padx=8)
        self.button(footer,"Exporter",self.save_params,True).pack(side="right")
        body=self.scroll(page)
        self.label(body,"Réglages batterie et charge",20,bold=True).pack(anchor="w",pady=(0,8))
        self.label(body,"Choisissez le type de batterie, puis ajustez les tensions ensemble.",11,MUTED).pack(anchor="w")
        self.label(body,"Lithium : boost = égalisation ; limite de charge = retour surtension.",10,MUTED).pack(anchor="w",pady=(4,12))
        for title,addresses in GROUPS:
            self.label(body,title,15,bold=True).pack(anchor="w",pady=(18,6))
            self.rule(body)
            for a in addresses:
                row=tk.Frame(body,bg=CHALK,pady=6)
                row.pack(fill="x")
                self.label(row,NAMES[a][0],11).pack(side="left")
                variable=tk.StringVar()
                self.fields[a]=variable
                if a in CHOICES:
                    widget=ttk.Combobox(row,textvariable=variable,width=23,state="disabled")
                else:
                    widget=ttk.Entry(row,textvariable=variable,width=25,state="disabled",justify="right")
                widget.pack(side="right")
                self.options[a]=widget
                self.rule(body)

    def make_history(self):
        page=self.pages["Historique"]
        bar=tk.Frame(page,bg=CHALK,padx=28,pady=12)
        bar.pack(fill="x")
        self.label(bar,"Historique de la session",17,bold=True).pack(side="left")
        self.button(bar,"Exporter CSV",self.export).pack(side="right")
        self.ht=self.table(page,["Heure","PV W","Batterie V","Charge A"])

    def make_diagnostic(self):
        page=self.pages["Diagnostic"]
        bar=tk.Frame(page,bg=CHALK,padx=28,pady=12)
        bar.pack(fill="x")
        self.rawaddr=ttk.Entry(bar,width=10)
        self.rawaddr.insert(0,"0x3100")
        self.rawaddr.pack(side="left")
        self.fn=ttk.Combobox(bar,width=5,values=[3,4],state="readonly")
        self.fn.set("4")
        self.fn.pack(side="left",padx=8)
        self.count=ttk.Entry(bar,width=5)
        self.count.insert(0,"1")
        self.count.pack(side="left")
        self.button(bar,"Lire les registres",self.raw).pack(side="left",padx=8)
        self.log=tk.Text(page,bg=INK,fg=WHITE,font=(MONO,11),bd=0,padx=16,pady=16)
        self.log.pack(fill="both",expand=True,padx=28,pady=(0,20))

    def table(self,parent,cols):
        frame=tk.Frame(parent,bg=CHALK,padx=28,pady=8)
        frame.pack(fill="both",expand=True)
        table=ttk.Treeview(frame,columns=cols,show="headings")
        scrollbar=ttk.Scrollbar(frame,command=table.yview)
        table.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right",fill="y")
        table.pack(fill="both",expand=True)
        for c in cols:
            table.heading(c,text=c)
            table.column(c,width=140)
        return table

    def refresh_ports(self):
        self.port.configure(values=[p.device for p in list_ports.comports()])

    def run(self,func,done,error=None,quiet=False):
        if self.busy:
            if not quiet:
                self.feedback.set("Lecture en cours. Réessayez dans un instant.")
            return
        self.busy=True
        def work():
            try:
                self.q.put((done,func(),None,error))
            except Exception as exc:
                self.q.put((done,None,str(exc),error))
        threading.Thread(target=work,daemon=True).start()

    def drain(self):
        try:
            while True:
                done,result,err,error=self.q.get_nowait()
                self.busy=False
                if err:
                    self.log.insert("end",err+"\n")
                    if error:
                        error(err)
                    else:
                        self.feedback.set(err)
                else:
                    done(result)
        except queue.Empty:
            pass
        self.root.after(100,self.drain)

    def toggle(self):
        if self.connected:
            if self.busy:
                self.feedback.set("Attendez la fin de la communication.")
                return
            self.dev.close()
            self.dev=None
            self.connected=False
            self.live={}
            self.params={}
            self.fill_params({})
            self.render()
            self.status.set("Hors ligne")
            self.connection.config(text="Connecter")
            return
        if self.busy:
            return
        try:
            port=self.port.get()
            baud=int(self.baud.get())
            addr=int(self.addr.get())
            if not port or not 1<=addr<=247:
                raise ValueError()
        except ValueError:
            self.status.set("Vérifiez le port et l’adresse")
            return
        self.status.set("Connexion…")
        def work():
            d=Controller(port,baud,addr)
            try:
                d.registers(0x3100,1,4)
                return d
            except Exception:
                d.close()
                raise
        def done(d):
            self.dev=d
            self.connected=True
            self.connection.config(text="Déconnecter")
            self.status.set("Connecté · "+port)
            self.read_params()
        self.run(work,done,lambda e:self.status.set("Connexion impossible : "+e))

    def poll(self):
        if not self.connected or self.confirming:
            return
        def done(out):
            self.live=out
            if out:
                self.status.set("Connecté · "+self.port.get())
                row=[datetime.now().isoformat(timespec="seconds"),out.get(0x3102),out.get(0x3104),out.get(0x3105)]
                self.samples.append(row)
                self.ht.insert("","end",values=row)
            else:
                self.status.set("MPPT indisponible")
            self.render()
        self.run(self.dev.telemetry,done,quiet=True)

    def tick(self):
        self.poll()
        self.root.after(3000,self.tick)

    def render(self):
        for key,(label,unit) in self.values.items():
            a=key[0] if isinstance(key,tuple) else key
            v=self.live.get(a)
            label.configure(text=("—" if v is None else f"{v:.2f}".rstrip("0").rstrip(".")) + (" "+unit if unit else ""))
        v=self.live.get(0x3102)
        self.hero.configure(text="— W" if v is None else f"{v:.1f} W")
        self.draw_graph()

    def draw_graph(self):
        self.graph.delete("all")
        vals=[r[1] for r in self.samples[-90:] if r[1] is not None]
        w=max(1,self.graph.winfo_width())
        h=max(1,self.graph.winfo_height())
        m=max([1]+vals)
        if len(vals)>1:
            self.graph.create_line(*[p for i,v in enumerate(vals) for p in (i*w/(len(vals)-1),h-5-v/m*(h-10))],fill=CLAY,width=2)

    def fill_params(self, values):
        self.params=values
        for a,variable in self.fields.items():
            widget=self.options[a]
            if a not in values:
                variable.set("")
                widget.configure(state="disabled")
                continue
            if a in CHOICES:
                choices=dict(CHOICES[a])
                choices.setdefault(values[a],f"Code {values[a]}")
                widget.configure(values=list(choices.values()),state="readonly")
                variable.set(choices[values[a]])
            else:
                widget.configure(state="normal")
                variable.set(f"{display_number(a,values[a]):g}")

    def read_params(self):
        if not self.connected:
            self.feedback.set("Connectez le MPPT.")
            return
        def done(v):
            self.fill_params(v)
            self.feedback.set("Réglages lus. Modifiez les valeurs souhaitées.")
            self.poll()
        self.run(self.dev.parameters,done)

    def apply(self):
        from decimal import Decimal, InvalidOperation
        if not self.connected or not self.params or self.busy:
            self.feedback.set("Connectez le MPPT et attendez la fin de la lecture.")
            return
        target=self.params.copy()
        try:
            for a,old in self.params.items():
                value=self.fields[a].get()
                if a in CHOICES:
                    options=dict(CHOICES[a])
                    options.setdefault(old,f"Code {old}")
                    target[a]=next(k for k,v in options.items() if v==value)
                else:
                    raw=Decimal(value.replace(",","."))*NAMES[a][1]
                    if not raw.is_finite() or raw!=raw.to_integral_value() or not (-32768 if a in SIGNED_PARAMS else 0)<=raw<=65535:
                        raise ValueError(NAMES[a][0]+" : valeur invalide.")
                    target[a]=int(raw) & 0xFFFF
            bounds={0x9001:(1,9999),0x9002:(0,900),0x906B:(0,180),0x906C:(0,180),
                    0x906D:(0,100),0x906E:(0,100),0x9063:(0,999),
                    0x9017:(5000,8000),0x9019:(4000,10000),0x901A:(3000,8000)}
            for a,(low,high) in bounds.items():
                if a in target and target[a]!=self.params[a] and not low<=target[a]<=high:
                    raise ValueError(NAMES[a][0]+" : hors limites.")
            if 0x9018 in target and not -40<=display_number(0x9018,target[0x9018])<=0:
                raise ValueError("Température batterie minimale : entre -40 et 0 °C.")
            if 0x9019 in target and 0x901A in target and target[0x9019]<=target[0x901A]:
                raise ValueError("La température maximale du contrôleur doit dépasser celle de reprise.")
            if any(target[a]!=self.params[a] for a in range(0x9003,0x900F)) or target[0x9000]!=self.params[0x9000] or target.get(0x9067)!=self.params.get(0x9067):
                validate_voltages([target[a] for a in range(0x9000,0x900F)],self.params[0x9000],target.get(0x9067,0))
        except (ValueError,InvalidOperation,StopIteration,KeyError) as exc:
            self.feedback.set(str(exc) or "Vérifiez les valeurs saisies.")
            return
        changes=[a for a in target if target[a]!=self.params[a]]
        if not changes:
            self.feedback.set("Aucune modification.")
            return
        lines=[]
        for a in changes:
            scale=NAMES[a][1]
            old=CHOICES.get(a,{}).get(self.params[a],f"{display_number(a,self.params[a]):g}")
            new=CHOICES.get(a,{}).get(target[a],f"{display_number(a,target[a]):g}")
            lines.append(f"{NAMES[a][0]} : {old} → {new}")
        self.confirming = True
        try:
            approved = messagebox.askyesno("Appliquer les réglages","\n".join(lines)+"\n\nConfirmez les valeurs pour votre batterie.",parent=self.root)
        finally:
            self.confirming = False
        if not approved:
            return
        baseline=self.params.copy()
        self.feedback.set("Enregistrement…")
        def done(actual):
            self.fill_params(actual)
            self.feedback.set("Réglages enregistrés et confirmés par le MPPT.")
        def error(err):
            self.feedback.set(err+" Relisez avant de réessayer.")
            self.params={}
            self.read_params_after_error(err)
        self.run(lambda:self.dev.apply(baseline,target),done,error)

    def read_params_after_error(self,err):
        def done(actual):
            self.fill_params(actual)
            self.feedback.set(err+" Configuration actuelle relue.")
        self.run(self.dev.parameters,done,lambda e:self.feedback.set(err+" Relecture impossible : "+e))

    def raw(self):
        if not self.connected:return
        try:
            a=int(self.rawaddr.get(),0)
            n=int(self.count.get())
            f=int(self.fn.get())
            if not 0<=a<=65535 or not 1<=n<=125 or a+n>65536 or f not in (3,4):
                raise ValueError()
        except ValueError:
            return
        self.run(lambda:self.dev.registers(a,n,f),lambda r:self.log.insert("end",f"FC{f} {a:#06x}: "+" ".join(f"{x:04X}" for x in r)+"\n"))

    def save_params(self):
        if not self.params:return
        path=filedialog.asksaveasfilename(defaultextension=".json")
        if path:
            with open(path,"w",encoding="utf8") as f:
                json.dump({"values":{hex(a):display_number(a,v) for a,v in self.params.items()}},f,indent=2)

    def export(self):
        path=filedialog.asksaveasfilename(defaultextension=".csv")
        if path:
            with open(path,"w",newline="",encoding="utf-8-sig") as f:
                writer=csv.writer(f)
                writer.writerow(["Date","PV W","Batterie V","Charge A"])
                writer.writerows(self.samples)


if __name__=="__main__":
    root=tk.Tk()
    App(root)
    root.mainloop()
