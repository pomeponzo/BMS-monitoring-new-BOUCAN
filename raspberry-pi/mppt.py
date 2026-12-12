"""MP3749 register map and verified writes from the Windows edition."""
import time
from decimal import Decimal
import minimalmodbus

# EPEVER register map, read on MP3749 via COM3 at 115200 baud.
# address, label, scale, words, signed, function
DATA=[
(0x3100,"PV voltage (V)",100,1,False,4),(0x3101,"PV current (A)",100,1,False,4),
(0x3102,"PV power (W)",100,2,False,4),(0x3104,"Battery voltage (V)",100,1,False,4),
(0x3105,"Charge current (A)",100,1,False,4),(0x3106,"Charge power (W)",100,2,False,4),
(0x310C,"Load voltage (V)",100,1,False,4),(0x310D,"Load current (A)",100,1,False,4),
(0x310E,"Load power (W)",100,2,False,4),(0x3110,"Battery temperature (°C)",100,1,True,4),
(0x3111,"Controller temperature (°C)",100,1,True,4),(0x311A,"SOC %",1,1,False,4),
(0x3200,"Battery status (raw)",1,1,False,4),(0x3201,"Charge status (raw)",1,1,False,4),
(0x3202,"Load status (raw)",1,1,False,4),
(0x3300,"PV maximum today (V)",100,1,False,4),(0x3301,"PV minimum today (V)",100,1,False,4),
(0x3302,"Battery maximum today (V)",100,1,False,4),(0x3303,"Battery minimum today (V)",100,1,False,4)]
for a,n in [(0x3304,"Consumption today"),(0x3306,"Consumption this month"),(0x3308,"Consumption this year"),(0x330A,"Total consumption"),(0x330C,"Generation today"),(0x330E,"Generation this month"),(0x3310,"Generation this year"),(0x3312,"Total generation")]:
    DATA.append((a,n+" kWh",100,2,False,4))
DATA.append((0x331B,"Net battery current (A)",100,2,True,4))
PARAM=[(0x9000,"Battery type",1),(0x9001,"Capacity (Ah)",1),(0x9002,"Temperature compensation (mV/°C/2V)",100)]
for i,n in enumerate(["Overvoltage cutoff","Charge limit","Overvoltage recovery","Equalization","Boost","Float","Boost recovery","Low-voltage recovery","Low-warning recovery","Low-voltage warning","Low-voltage cutoff","Discharge limit"]):
    PARAM.append((0x9003+i,n+" V",100))
PARAM += [(0x9067,"Nominal voltage",1),(0x906A,"Default manual load",1),(0x906B,"Equalization duration (min)",1),(0x906C,"Boost duration (min)",1),(0x906D,"Discharge limit (%)",1),(0x906E,"Charge limit (%)",1),(0x9070,"Charge mode",1)]

PARAM += [
    (0x9017,"Max battery temperature (°C)",100),
    (0x9018,"Min battery temperature (°C)",100),
    (0x9019,"Max controller temperature (°C)",100),
    (0x901A,"Controller recovery temperature (°C)",100),
    (0x9063,"Backlight (s)",1),
    (0x903D,"Load mode",1),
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
                raise ValueError("Write rejected or unconfirmed. " + str(error)) from error
        time.sleep(.15)
        actual = self.registers(address, len(values))
        if actual != values:
            raise ValueError("The controller kept or adjusted some values.")

    def apply(self, baseline, target):
        validate_parameters(baseline, target)
        current = self.parameters()
        changed = {a for a, value in target.items() if baseline.get(a) != value}
        if not changed:
            return current
        # The voltage block is indivisible on the MP3749, including in LFP mode.
        if 0x9067 in changed or any(a < 0x900F for a in changed):
            if any(current.get(a) != baseline.get(a) for a in range(0x9000, 0x900F)):
                raise ValueError("Settings changed. Refresh before applying.")
        for a in changed:
            if current.get(a) != baseline.get(a):
                raise ValueError("Settings changed. Refresh before applying.")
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
                raise ValueError("Refresh all four temperature limits.")
            self.verified_write(0x9017, [target[a] for a in range(0x9017, 0x901B)])
        for a in sorted(changed - temperature_group):
            if a >= 0x900F and a != 0x9067:
                self.verified_write(a, [target[a]])
        actual = self.parameters()
        if any(actual.get(a) != target[a] for a in changed):
            raise ValueError("Controller readback differs from the requested settings.")
        return actual


def validate_voltages(core, previous_type, nominal):
    _, _, _, cutoff, limit, reconnect, equalize, boost, floating, restart, low_reconnect, warning_reconnect, warning, low_cutoff, discharge = core
    factor = nominal if nominal in (1, 2, 3, 4) else max(1, round(limit / 1460))
    if not all(900 * factor <= v <= 1700 * factor for v in core[3:]):
        raise ValueError("Voltage must be 9–17 V per 12 V of nominal voltage.")
    if not cutoff > limit >= equalize >= boost >= floating > restart:
        raise ValueError("Overvoltage cutoff > charge limit ≥ equalization ≥ boost ≥ float > boost recovery.")
    if not cutoff > reconnect:
        raise ValueError("Overvoltage recovery must be below the overvoltage cutoff.")
    if not low_reconnect > low_cutoff >= discharge or not warning_reconnect > warning >= discharge:
        raise ValueError("Low-voltage recovery must exceed the cutoff or warning, which must meet the discharge limit.")
    lithium = core[0] >= 4 or (core[0] == 0 and previous_type >= 4)
    if restart <= (low_reconnect if lithium else low_cutoff):
        raise ValueError("Boost recovery must exceed the applicable low-voltage threshold.")
    if lithium and (reconnect != limit or equalize != boost):
        raise ValueError("Lithium requires overvoltage recovery to equal the charge limit and equalization to equal boost.")


NAMES = {address: (label, scale) for address, label, scale in PARAM}

CHOICES = {
    0x9000: {0:"Custom",1:"AGM / sealed",2:"Gel",3:"Flooded lead-acid",4:"LiFePO₄ 12 V",
             5:"LiFePO₄ 24 V"},
    0x9067: {0:"Auto",1:"12 V",2:"24 V",3:"36 V",4:"48 V"},
    0x906A: {0:"Off",1:"On"},
    0x9070: {0:"Voltage",1:"SOC"},
    0x903D: {0:"Manual",1:"Dusk",2:"Dusk + timer",3:"Schedule"},
}

def encode_parameter(address, text):
    """Apply the same editable register bounds as the Windows monitor."""
    label, scale = NAMES[address]
    raw = Decimal(text.replace(",", ".")) * scale
    lower = -32768 if address in SIGNED_PARAMS else 0
    upper = 32767 if address in SIGNED_PARAMS else 65535
    if not raw.is_finite() or raw != raw.to_integral_value() or not lower <= raw <= upper:
        raise ValueError(label + " — invalid value")
    return int(raw) & 0xFFFF


def validate_parameters(baseline, target):
    bounds = {0x9001: (1, 9999), 0x9002: (0, 900), 0x906B: (0, 180), 0x906C: (0, 180),
              0x906D: (0, 100), 0x906E: (0, 100), 0x9063: (0, 999),
              0x9017: (5000, 8000), 0x9019: (4000, 10000), 0x901A: (3000, 8000)}
    for address, (low, high) in bounds.items():
        if address in target and target[address] != baseline[address] and not low <= target[address] <= high:
            raise ValueError(NAMES[address][0] + " — out of range")
    if target.get(0x9018) != baseline.get(0x9018) and not -40 <= display_number(0x9018, target[0x9018]) <= 0:
        raise ValueError("Minimum battery temperature must be −40 to 0 °C.")
    if {0x9019, 0x901A} <= target.keys() and target[0x9019] <= target[0x901A]:
        if any(target[a] != baseline[a] for a in (0x9019, 0x901A)):
            raise ValueError("Maximum controller temperature must exceed the recovery temperature.")
