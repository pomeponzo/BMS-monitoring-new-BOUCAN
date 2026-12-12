"""One BLE worker, one request at a time. No automatic setting writes."""
import asyncio, threading, queue, time
import os
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from bleak import BleakScanner, BleakClient
from protocol import *

class BleakLink:
    def __init__(self, client):
        self.client = client
        self.tx = client.services.get_characteristic(TX)
        self.read_with_response = "write-without-response" not in self.tx.properties
        self.control_with_response = "write" in self.tx.properties

    @property
    def is_connected(self):
        return self.client.is_connected

    async def subscribe(self, callback, _on_disconnect):
        await self.client.start_notify(RX, lambda _, data: callback(data))

    async def write(self, data, *, control=False):
        response = self.control_with_response if control else self.read_with_response
        await self.client.write_gatt_char(self.tx, data, response=response)

def usb_adapter(usb_id):
    for adapter in sorted(Path("/sys/class/bluetooth").glob("hci*")):
        if not adapter.name[3:].isdigit():
            continue
        try:
            usb = (adapter / "device").resolve(strict=True).parent
            identity = f"{(usb / 'idVendor').read_text().strip()}:{(usb / 'idProduct').read_text().strip()}"
        except OSError:
            continue
        if identity.lower() == usb_id.lower():
            return adapter.name
    raise ConnectionError(f"Bluetooth USB adapter {usb_id} not found")


class Worker(threading.Thread):
    def __init__(self, events):
        super().__init__(daemon=True)
        self.events=events
        self.commands=queue.Queue()
        self.stop_flag=threading.Event()
        self.usb_id = os.environ.get("BOUCAN_BLE_USB_ID")
        self.automatic_history = not (self.usb_id or os.environ.get("BOUCAN_BUMBLE_TRANSPORT"))
        self.history_requested = threading.Event()
    def emit(self,kind,value):
        self.events.put((kind,value))
    async def find(self, adapter):
        self.emit("state","Searching for battery")
        return await BleakScanner.find_device_by_address(ADDRESS, timeout=45, adapter=adapter)
    @asynccontextmanager
    async def bleak_connection(self):
        adapter = usb_adapter(self.usb_id) if self.usb_id else "hci0"
        device = await self.find(adapter)
        if device is None:
            self.emit("state", "Battery not found")
            yield None
            return
        self.emit("state", "Connecting")
        async with BleakClient(device, timeout=30, adapter=adapter) as client:
            yield BleakLink(client)

    async def session(self, connection):
        parser=Parser()
        frames=asyncio.Queue()
        def notify(data):
            for p in parser.feed(data):
                frames.put_nowait(p)
        async with connection as client:
            if client is None:
                return
            await client.subscribe(notify, lambda: frames.put_nowait(None))

            async def request(cmd,match,timeout=4,*,control=False):
                if not client.is_connected:
                    raise ConnectionError("Link lost")
                while not frames.empty():
                    frames.get_nowait()
                await client.write(cmd, control=control)
                deadline=asyncio.get_running_loop().time()+timeout
                while client.is_connected:
                    left=deadline-asyncio.get_running_loop().time()
                    if left<=0: raise asyncio.TimeoutError()
                    p=await asyncio.wait_for(frames.get(),left)
                    if p is None:
                        raise ConnectionError("Link lost")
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
                    p=await request(cmd,lambda p:p==cmd or p[:2]==b'\xd2\x86',control=True)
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
            async def retry_sample():
                for attempt in range(3):
                    try:
                        return await sample()
                    except asyncio.TimeoutError:
                        if attempt == 2 or not client.is_connected:
                            raise
                        await asyncio.sleep(1)

            await retry_sample()
            self.emit("state","Connected")
            idx,total,addr,miss=1,None,0x81,0
            done = not self.automatic_history and not self.history_requested.is_set()
            next_journal=time.monotonic()+1
            next_capacity = 0 if self.automatic_history else time.monotonic() + 45
            self.emit("journal_state", "Ready to sync" if done else "Syncing")
            await asyncio.sleep(2)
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
                await retry_sample()
                now=time.monotonic()
                if now>=next_capacity:
                    try:
                        p=await request(CAPACITY,lambda p:p[:3]==b'\xd2\x03\x52')
                        cap=int.from_bytes(p[3:5],"big")/10
                        if 0<cap<5000: self.emit("capacity",cap)
                    except asyncio.TimeoutError:
                        pass
                    next_capacity=now+60
                if done and self.history_requested.is_set():
                    idx,total,addr,miss=1,None,0x81,0
                    done=False
                    next_journal=now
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
                            self.history_requested.clear()
                            self.emit("journal_state","Synced")
                    except (asyncio.TimeoutError,ValueError):
                        miss+=1
                        if miss>=2:
                            if idx==1 and addr==0x81:
                                addr,miss=0xd2,0
                            else:
                                done=True
                                self.history_requested.clear()
                                self.emit("journal_state","Unavailable" if idx==1 else "Sync interrupted")
                    next_journal=time.monotonic()+2
                await asyncio.sleep(max(0.1,2-(time.monotonic()-began)))
    async def loop(self, open_connection, retry_delay=3):
        while not self.stop_flag.is_set():
            try:
                self.emit("state", "Connecting")
                await self.session(open_connection())
            except (Exception, asyncio.CancelledError) as e:
                if isinstance(e, asyncio.CancelledError) and asyncio.current_task().cancelling():
                    raise
                self.emit("error",f"{type(e).__name__}: {e}")
                print(f"BLE: {type(e).__name__}: {e}",flush=True)
            finally:
                self.emit("state","Disconnected")
                self.emit("journal_state","Offline")
                while not self.commands.empty():
                    self.commands.get_nowait()
                    self.emit("result",(False,"Disconnected"))
            if not self.stop_flag.is_set():
                await asyncio.sleep(retry_delay)

    async def serve(self):
        transport = os.environ.get("BOUCAN_BUMBLE_TRANSPORT")
        if not transport:
            await self.loop(self.bleak_connection)
            return

        from bumble_transport import bumble_adapter, bumble_connection

        while not self.stop_flag.is_set():
            try:
                async with bumble_adapter(transport) as device:
                    await self.loop(partial(bumble_connection, device), retry_delay=0.75)
            except Exception as error:
                detail = f"{type(error).__name__}: {error}"
                self.emit("error", detail)
                self.emit("state", "Bluetooth unavailable")
                print(f"BLE: {detail}", flush=True)
                await asyncio.sleep(3)

    def run(self):
        asyncio.run(self.serve())
