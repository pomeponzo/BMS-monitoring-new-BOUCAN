"""One BLE worker, one request at a time. No automatic setting writes."""
import asyncio, threading, queue, time
from bleak import BleakScanner, BleakClient
from protocol import *

class Worker(threading.Thread):
    def __init__(self, events):
        super().__init__(daemon=True)
        self.events=events
        self.commands=queue.Queue()
        self.stop_flag=threading.Event()
    def emit(self,kind,value):
        self.events.put((kind,value))
    async def find(self):
        self.emit("state","Searching for battery")
        # Use the integrated adapter, exact address and a fresh advertisement.
        return await BleakScanner.find_device_by_address(ADDRESS,timeout=45,adapter="hci0")
    async def session(self,device):
        parser=Parser()
        frames=asyncio.Queue()
        def notify(sender,data):
            for p in parser.feed(data):
                frames.put_nowait(p)
        self.emit("state","Connecting")
        async with BleakClient(device,timeout=30,adapter="hci0") as client:
            await client.start_notify(RX,notify)
            async def request(cmd,match,timeout=4):
                while not frames.empty():
                    frames.get_nowait()
                await client.write_gatt_char(TX,cmd,response=False)
                deadline=asyncio.get_running_loop().time()+timeout
                while client.is_connected:
                    left=deadline-asyncio.get_running_loop().time()
                    if left<=0: raise asyncio.TimeoutError()
                    p=await asyncio.wait_for(frames.get(),left)
                    if match(p): return p
                raise ConnectionError("Link lost")
            async def sample():
                p=await request(STATUS,lambda p:p[:3]==b'\xd2\x03\x7c')
                s=status(p[3:-2])
                self.emit("sample",(time.time(),s))
                return s
            async def control(channel,enabled):
                try:
                    s=await sample()
                    if s[channel]==enabled:
                        self.emit("result",(True,"Already in requested state")); return
                    cmd=mos_request(channel,enabled)
                    p=await request(cmd,lambda p:p==cmd or p[:2]==b'\xd2\x86')
                    if p!=cmd: raise RuntimeError("BMS rejected command")
                    for _ in range(4):
                        await asyncio.sleep(.4)
                        s=await sample()
                        if s[channel]==enabled:
                            self.emit("result",(True,"State confirmed")); return
                    raise RuntimeError("Requested state not confirmed")
                except Exception as e:
                    self.emit("result",(False,str(e) or "No confirmation"))
                    raise
            await sample()
            self.emit("state","Connected")
            idx,total,addr,miss=1,None,0x81,0
            done=False
            next_journal=time.monotonic()+1
            next_capacity=0
            self.emit("journal_state","Syncing")
            while not self.stop_flag.is_set() and client.is_connected:
                began=time.monotonic()
                try:
                    cmd=self.commands.get_nowait()
                except queue.Empty:
                    cmd=None
                if cmd:
                    channel,enabled,stamp=cmd
                    if time.monotonic()-stamp<10:
                        await control(channel,enabled)
                    else: self.emit("result",(False,"Command expired"))
                await sample()
                now=time.monotonic()
                if now>=next_capacity:
                    p=await request(CAPACITY,lambda p:p[:3]==b'\xd2\x03\x52')
                    cap=int.from_bytes(p[3:5],"big")/10
                    if 0<cap<5000: self.emit("capacity",cap)
                    next_capacity=now+60
                if not done and now>=next_journal:
                    try:
                        p=await request(journal_request(idx,addr),
                            lambda p:p[1:3]==b'\x03\x85' and p[0] in ((0x81,0x51) if addr==0x81 else (0xd2,)),timeout=1.5)
                        e=journal(p[3:-2])
                        if e is None: raise ValueError("Unknown journal format")
                        if total is None: total=e["count"]
                        self.emit("journal",e)
                        self.emit("journal_state",f"Syncing {idx}/{total}")
                        idx+=1
                        miss=0
                        if idx>total:
                            done=True
                            self.emit("journal_state","Synced")
                    except (asyncio.TimeoutError,ValueError):
                        miss+=1
                        if miss>=2:
                            if idx==1 and addr==0x81:
                                addr,miss=0xd2,0
                            else:
                                done=True
                                self.emit("journal_state","Unavailable" if idx==1 else "Sync interrupted")
                    next_journal=time.monotonic()+2
                await asyncio.sleep(max(0.1,1-(time.monotonic()-began)))
    async def loop(self):
        while not self.stop_flag.is_set():
            try:
                d=await self.find()
                if d is None:
                    self.emit("state","Battery not found")
                else:
                    await self.session(d)
            except Exception as e:
                self.emit("error",f"{type(e).__name__}: {e}")
                print(f"BLE: {type(e).__name__}: {e}",flush=True)
            finally:
                self.emit("state","Disconnected")
                self.emit("journal_state","Offline")
                while not self.commands.empty():
                    self.commands.get_nowait()
                    self.emit("result",(False,"Disconnected"))
            if not self.stop_flag.is_set():
                await asyncio.sleep(3)
    def run(self):
        asyncio.run(self.loop())
