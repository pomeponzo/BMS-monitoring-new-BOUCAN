"""Daly D2 protocol, based on the owner's Android capture and the Android edition."""
from datetime import datetime
import struct

RX = "0000fff1-0000-1000-8000-00805f9b34fb"
TX = "0000fff2-0000-1000-8000-00805f9b34fb"
ADDRESS = "D0:18:08:01:02:C8"

def crc16(data):
    crc = 0xffff
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ (0xa001 if crc & 1 else 0)
    return crc

def frame(prefix):
    return prefix + struct.pack("<H", crc16(prefix))

def read(register, count, address=0xd2):
    return frame(struct.pack(">BBHH", address, 3, register, count))

STATUS = read(0, 62)
CAPACITY = read(0x80, 41)
def mos_request(channel, enabled):
    return frame(struct.pack(">BBHH", 0xd2, 6, {"charge":0xa5,"discharge":0xa6}[channel], int(enabled)))

def journal_request(index, address):
    if not 1 <= index <= 4095 or address not in (0x81,0xd2):
        raise ValueError("Invalid journal request")
    return read(0x3000 + index, 1, address)

class Parser:
    def __init__(self):
        self.buf = bytearray()
    def feed(self, data):
        self.buf.extend(data)
        if len(self.buf)>4096:
            self.buf = self.buf[-512:]
        out = []
        while len(self.buf)>=2:
            a, fn = self.buf[:2]
            if a not in (0xd2,0x81,0x51) or fn not in (3,6,0x83,0x86):
                del self.buf[0]
                continue
            if fn == 3:
                if len(self.buf)<3:
                    break
                n=self.buf[2]+5
                if n>255:
                    del self.buf[0]
                    continue
            else:
                n=8 if fn==6 else 5
            if len(self.buf)<n:
                break
            packet=bytes(self.buf[:n])
            if crc16(packet[:-2])!=int.from_bytes(packet[-2:],"little"):
                del self.buf[0]
                continue
            del self.buf[:n]
            out.append(packet)
        return out

# D2 stores the 0x98 alarm bytes swapped within each 16-bit register.
ALARMS = (
("Cell overvoltage L1","Cell overvoltage L2","Cell undervoltage L1","Cell undervoltage L2","Pack overvoltage L1","Pack overvoltage L2","Pack undervoltage L1","Pack undervoltage L2"),
("Charge overtemperature L1","Charge overtemperature L2","Charge undertemperature L1","Charge undertemperature L2","Discharge overtemperature L1","Discharge overtemperature L2","Discharge undertemperature L1","Discharge undertemperature L2"),
("Charge overcurrent L1","Charge overcurrent L2","Discharge overcurrent L1","Discharge overcurrent L2","High SOC L1","High SOC L2","Low SOC L1","Low SOC L2"),
("Cell voltage imbalance L1","Cell voltage imbalance L2","Temperature imbalance L1","Temperature imbalance L2"),
("Charge MOS overtemperature","Discharge MOS overtemperature","Charge MOS temperature sensor fault","Discharge MOS temperature sensor fault","Charge MOS stuck closed","Discharge MOS stuck closed","Charge MOS open circuit","Discharge MOS open circuit"),
("AFE chip fault","Cell sense wire disconnected","Cell temperature sensor fault","EEPROM fault","RTC fault","Precharge failed","Vehicle communication fault","Internal communication fault"),
("Current sensor fault","Pack voltage sense fault","Short circuit","Charging blocked by low voltage","MOS disabled by GPS / switch","Charging cabinet offline","Thermal runaway warning","Heater fault"),
("Balance module communication fault","Balance start condition","Voltage acquisition fault","Battery full","Discharge overcurrent L4"))
def decode_alarms(raw):
    if len(raw)!=8:
        raise ValueError("Alarm length")
    ordered=bytes(raw[i^1] for i in range(8))
    return [ALARMS[i][bit] if bit<len(ALARMS[i]) else f"Unknown alarm byte {i}, bit {bit}"
            for i,b in enumerate(ordered) for bit in range(8) if b&(1<<bit)]

def status(data):
    if len(data)!=124:
        raise ValueError("Status length")
    def u(o): return int.from_bytes(data[o:o+2],"big")
    n,t=u(98),u(100)
    if not 1<=n<=32 or not 0<=t<=8 or u(84)>1000 or not 0<u(80)<2000:
        raise ValueError("Invalid status values")
    cells=[u(i*2) for i in range(n)]
    if any(not 0<v<=5000 for v in cells):
        raise ValueError("Invalid cell voltages")
    temps=[u(64+i*2)-40 for i in range(t) if u(64+i*2) not in (0,255,65535)]
    v,a=u(80)/10,(u(82)-30000)/10
    return dict(voltage=v,current=a,power=v*a,soc=u(84)/10,remaining=u(96)/10,
                cells=cells,temps=temps,cycles=u(102),balancing=bool(u(104)),
                charge=bool(u(106)),discharge=bool(u(108)),alarms=decode_alarms(data[116:124]),
                alarm_hex=data[116:124].hex())

def journal(data):
    if len(data)!=133: return None
    def u(o): return int.from_bytes(data[o:o+2],"big")
    try:
        stamp=datetime(2000+data[5],*data[6:11]).isoformat()
        count=u(2)
        cells=[u(31+2*i) for i in range(16) if 500<=u(31+2*i)<=5000]
        if not (1<=count<=4095 and 0<=u(0)<=count and data[5]<=99 and
                0<u(13)<=10000 and u(17)<=1000 and cells):
            return None
        return dict(key=data[4:].hex(),raw=data.hex(),count=count,date=stamp,voltage=u(13)/10,
                    current=(u(15)-30000)/10,soc=u(17)/10,cells=cells,
                    temps=[b-40 for b in data[95:99] if b not in (0,255) and -40<=b-40<=125])
    except ValueError:
        return None
