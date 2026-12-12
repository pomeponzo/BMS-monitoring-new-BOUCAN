"""RS485 polling and commands share a single serial worker."""
import os
import time
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread

from serial.tools import list_ports
from mppt import Controller


def find_port():
    configured = os.environ.get("BOUCAN_MPPT_PORT")
    if configured:
        return configured
    ports = [port for port in list_ports.comports() if port.vid is not None]
    ftdi = [port for port in ports if port.vid == 0x0403]
    candidates = ftdi or [port for port in ports if Path(port.device).name.startswith("ttyUSB")]
    if len(candidates) != 1:
        raise RuntimeError("USB–RS485 adapter missing" if not candidates else
                           "Multiple adapters detected")
    return candidates[0].device


class SolarWorker(Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.events = Queue()
        self.commands = Queue()
        self.stop = Event()

    def run(self):
        controller = None
        while not self.stop.is_set():
            try:
                if controller is None:
                    controller = Controller(find_port(), 115200, 1)
                try:
                    command, data = self.commands.get_nowait()
                except Empty:
                    command = None
                if command:
                    try:
                        values = controller.parameters() if command == "read" else controller.apply(*data)
                        self.events.put(("settings", values))
                    except Exception as error:
                        self.events.put(("settings_error", str(error)))
                values = controller.telemetry()
                if not all(reg in values for reg in (0x3100, 0x3101, 0x3104, 0x3105)):
                    raise RuntimeError("MPPT response incomplete or missing")
                self.events.put(("sample", (time.time(), values)))
            except Exception as error:
                self.events.put(("offline", str(error)))
                if controller is not None:
                    controller.close()
                    controller = None
                while True:
                    try:
                        self.commands.get_nowait()
                    except Empty:
                        break
                    self.events.put(("settings_error", "MPPT offline"))
            self.stop.wait(2)
        if controller is not None:
            controller.close()
