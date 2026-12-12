"""Direct HCI backend for the Pi's integrated controller."""

import asyncio
from contextlib import asynccontextmanager

from bumble.core import UUID
from bumble.device import ConnectionParametersPreferences, Device, Peer
from bumble.gatt import Characteristic
from bumble.hci import Address, OwnAddressType, Phy
from bumble.transport import open_transport

from protocol import ADDRESS, RX, TX

BATTERY_SERVICE = UUID("0000fff0-0000-1000-8000-00805f9b34fb")


class BumbleLink:
    def __init__(self, connection):
        self.peer = Peer(connection)
        self.is_connected = True
        self.on_disconnect = None
        connection.on("disconnection", self.disconnected)

    def disconnected(self, _reason):
        self.is_connected = False
        if self.on_disconnect is not None:
            self.on_disconnect()

    async def prepare(self):
        await asyncio.wait_for(self.peer.request_mtu(517), 10)
        service, = await asyncio.wait_for(self.peer.discover_services([BATTERY_SERVICE]), 15)
        await asyncio.wait_for(self.peer.discover_characteristics([RX, TX], service=service), 15)
        self.rx, = self.peer.get_characteristics_by_uuid(UUID(RX), service=service)
        self.tx, = self.peer.get_characteristics_by_uuid(UUID(TX), service=service)

    async def subscribe(self, callback, on_disconnect):
        self.on_disconnect = on_disconnect
        await asyncio.wait_for(self.rx.subscribe(callback), 10)

    async def write(self, data, *, control=False):
        properties = self.tx.properties
        if control:
            response = bool(properties & Characteristic.Properties.WRITE)
        else:
            response = not bool(properties & Characteristic.Properties.WRITE_WITHOUT_RESPONSE)
        await asyncio.wait_for(self.tx.write_value(data, with_response=response), 5)


@asynccontextmanager
async def bumble_adapter(transport):
    async with await open_transport(transport) as hci:
        device = Device.with_hci("Boucan", Address.generate_static_address(), hci.source, hci.sink)
        await asyncio.wait_for(device.power_on(), 15)
        yield device


@asynccontextmanager
async def bumble_connection(device):
    peer_address = Address(ADDRESS, Address.RANDOM_DEVICE_ADDRESS)
    preferences = ConnectionParametersPreferences(
        connection_interval_min=15,
        connection_interval_max=15,
        max_latency=0,
        supervision_timeout=4000,
    )
    connection = await device.connect(
        peer_address,
        connection_parameters_preferences={Phy.LE_1M: preferences},
        own_address_type=OwnAddressType.PUBLIC,
        timeout=22,
    )
    link = BumbleLink(connection)
    try:
        await link.prepare()
        yield link
    finally:
        if link.is_connected:
            await asyncio.wait_for(connection.disconnect(), 5)
