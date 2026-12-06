"""SkyRC D400 USB HID protocol, reconstructed from Charger Master3.exe (v1.55 installer).

Reconstructed by static analysis. Read commands checked on a D400 (firmware 1.04);
start, stop and write have not been verified on hardware.
Offsets below match the original program's buffer, where byte 0 is the HID report ID.
"""
from dataclasses import dataclass, field
from typing import Optional

VENDOR_ID, PRODUCT_ID = 0x0000, 0x0001
D400_CORE_TYPE = "100123"

CMD_START, CMD_WRITE_SYSTEM, CMD_REALTIME = 0x05, 0x11, 0x55
CMD_MACHINE_ID, CMD_READ_SYSTEM, CMD_READ_CHARGE = 0x57, 0x5A, 0x5F
CMD_STOP = 0xFE
REPLY_ACK = 0xF0

BATTERY_TYPES = ("LiPo", "LiFe", "LiIon", "LiHV", "NiMH", "NiCd", "Pb")
_LITHIUM_MODES = ("CHARGE", "FAST", "STORAGE", "DISCHARGE", "BALANCE")
_NICKEL_MODES = ("CHARGE", "AUTO", "DISCHARGE", "RE-PEAK", "CYCLE")
MODES = (_LITHIUM_MODES,) * 4 + (_NICKEL_MODES,) * 2 + (("CHARGE", "DISCHARGE"),)
MAX_CELLS = (7, 7, 7, 7, 18, 18, 12)
END_MV_PER_CELL = (4200, 3600, 4100, 4350, 1800, 1800, 2400)
CUT_MV_PER_CELL = (3200, 2600, 3100, 3200, 1000, 1000, 1800)
# Lowest discharge cut-off per cell this project accepts. These are conservative limits of
# this project, not SkyRC's: the original software allows anything from 0 to 5 V.
MIN_CUT_MV_PER_CELL = (3000, 2500, 2500, 3000, 900, 900, 1750)
CUT_STEP_MV = 10
MAX_CHARGE_MA, MAX_DISCHARGE_MA, CURRENT_STEP_MA = 20000, 5000, 100

ERRORS = (
    "Input low", "Input high", "Connection break", "Cell connector", "Check main port",
    "Capacity cut", "Time cut", "Internal temperature", "Battery temperature",
    "Over load", "Battery reversed", "No need to charge", "Battery was full", "Other error",
)
STATUS_WORKING, STATUS_FINISHED = (1, 2), 4


def start_problem(settings, live) -> str:
    """Reason not to start, given a fresh Realtime reading; '' if none found."""
    if live.status in STATUS_WORKING:
        return "This channel is already running."
    lithium = settings.battery_type < 4
    if lithium and live.cell_count and live.cell_count != settings.cells:
        return (f"You selected {settings.cells} cells but the balance port reads "
                f"{live.cell_count}. Check the setting, the battery and for a very low cell.")
    return ""


def status_text(status: int, mode: str = "", phase: str = "") -> str:
    """Name of a channel's state. Status 1 was seen on charges and balances, 2 on a discharge.

    The charger does not say balance apart from charge, so "Balancing" needs `mode`, the
    action this program started (see Service); without it status 1 reads "Charging".
    """
    if status >= 128:
        i = status - 128
        return "Error: " + (ERRORS[i] if i < len(ERRORS) else f"code {i}")
    if status == 1:
        name = "Balancing" if mode == "BALANCE" else "Charging"
        return f"{name} ({phase})" if phase else name
    if status == 2:
        return "Discharging"
    if status == STATUS_FINISHED:
        return "Finished"
    return "Idle"


def build_packet(cmd: int, port: int, payload: bytes = b"") -> bytes:
    """Return the 65-byte output report (report ID 0 first)."""
    if port not in (0, 1):
        raise ValueError("port must be 0 (A) or 1 (B)")
    body = bytes((cmd, 0, port)) + payload
    frame = bytes((0, 0x0F, len(body) + 1)) + body + bytes((sum(body) & 0xFF, 0xFF, 0xFF))
    return frame.ljust(65, b"\0")


def _be16(value: int) -> bytes:
    return value.to_bytes(2, "big")


@dataclass
class ChargeSettings:
    battery_type: int = 0
    cells: int = 2
    mode: int = 4  # BALANCE for lithium
    charge_ma: int = 1000
    discharge_ma: int = 1000
    cycles: int = 1
    rest_minutes: int = 10
    cycle_order: int = 0  # 0: discharge>charge, 1: charge>discharge
    peak_sense_mv: int = 4
    trickle_ma: int = 0
    repeak_count: int = 1
    cut_mv_per_cell: int = 0  # discharge cut-off per cell; 0 selects the type's default

    @property
    def cut_mv(self) -> int:
        return self.cut_mv_per_cell or CUT_MV_PER_CELL[self.battery_type]

    def validate(self) -> None:
        t = self.battery_type
        if not 0 <= t < len(BATTERY_TYPES):
            raise ValueError("unknown battery type")
        if not 1 <= self.cells <= MAX_CELLS[t]:
            raise ValueError(f"{BATTERY_TYPES[t]} allows 1-{MAX_CELLS[t]} cells")
        if not 0 <= self.mode < len(MODES[t]):
            raise ValueError("mode not valid for this battery type")
        for name, value, top in (("charge", self.charge_ma, MAX_CHARGE_MA),
                                 ("discharge", self.discharge_ma, MAX_DISCHARGE_MA)):
            if not CURRENT_STEP_MA <= value <= top or value % CURRENT_STEP_MA:
                raise ValueError(f"{name} current must be 0.1-{top / 1000:g} A in 0.1 A steps")
        low, high = MIN_CUT_MV_PER_CELL[t], END_MV_PER_CELL[t] - 100
        if not low <= self.cut_mv <= high or self.cut_mv % CUT_STEP_MV:
            raise ValueError(f"{BATTERY_TYPES[t]} discharge cut-off must be "
                             f"{low / 1000:.2f}-{high / 1000:.2f} V per cell, in 0.01 V steps")
        for value in (self.cycles, self.rest_minutes, self.cycle_order,
                      self.peak_sense_mv, self.repeak_count):
            if not 0 <= value <= 255:
                raise ValueError("setting out of range")

    def payload(self) -> bytes:
        self.validate()
        t = self.battery_type
        return b"".join((
            bytes((t, self.cells, self.mode)),
            _be16(self.charge_ma), _be16(self.discharge_ma),
            bytes((self.cycles, self.rest_minutes, self.cycle_order, self.peak_sense_mv)),
            _be16(self.cut_mv * self.cells),  # pack discharge cut-off
            _be16(END_MV_PER_CELL[t]),               # per-cell end voltage
            _be16(self.trickle_ma),
            bytes((self.repeak_count,)),
        ))


def _u16(buf: bytes, i: int) -> int:
    return buf[i] << 8 | buf[i + 1]


def _cells(buf: bytes, start: int) -> list:
    values = (_u16(buf, start + 2 * i) for i in range(7))
    return [v if v >= 2500 else 0 for v in values]  # original hides lower readings


@dataclass
class Realtime:
    port: int
    status: int
    seconds: int
    millivolts: int
    milliamps: int
    mah: int
    probe_temp_c: int     # byte the original shows; 0 on a D400 with no probe seen
    charger_temp_c: int   # assumed meaning: the original ignores this byte
    cell_mv: list
    state: str = field(default="", compare=False)  # set by a server: the state's name
    remaining_s: Optional[int] = field(default=None, compare=False)  # estimate, from a server
    remaining_to: str = field(default="", compare=False)  # what it counts down to

    @property
    def cell_count(self) -> int:
        return sum(1 for v in self.cell_mv if v)


def parse_realtime(buf: bytes) -> Realtime:
    return Realtime(buf[2], buf[5], _u16(buf, 6), _u16(buf, 8), _u16(buf, 10),
                    _u16(buf, 12), buf[15], buf[14], _cells(buf, 18))


def parse_idle(buf: bytes):
    """Reply to CMD_READ_CHARGE -> (port, status, cell millivolts)."""
    return buf[2], buf[3], _cells(buf, 4)


@dataclass
class MachineInfo:
    core_type: str
    software_version: float
    hardware_version: int


def parse_machine_info(buf: bytes) -> MachineInfo:
    base = 6 if buf[1] == 0x0F else 2  # two reply layouts exist
    return MachineInfo(buf[base:base + 6].decode("ascii", "replace"),
                       buf[base + 11] + buf[base + 12] / 100, buf[base + 13])


@dataclass
class SystemSettings:
    key_beep: int
    buzzer: int
    capacity_cut_on: int
    time_cut_on: int
    temp_unit: int
    capacity_cut_mah: int
    time_cut_min: int
    temp_cut: int
    rest_minutes: int
    dc_input_min_decivolts: int
    nimh_sense_mv: int
    nicd_sense_mv: int
    power_raw: int  # encoding not understood; written back unchanged
    temp_cut_on: int

    @classmethod
    def parse(cls, buf: bytes) -> "SystemSettings":
        return cls(buf[3], buf[4], buf[5], buf[6], buf[7], _u16(buf, 8), _u16(buf, 10),
                   *buf[12:19])

    def payload(self) -> bytes:
        return b"".join((
            bytes((self.key_beep, self.buzzer, self.capacity_cut_on,
                   self.time_cut_on, self.temp_unit)),
            _be16(self.capacity_cut_mah),
            bytes((self.time_cut_min // 10, self.temp_cut, self.rest_minutes,
                   self.dc_input_min_decivolts, self.nimh_sense_mv, self.nicd_sense_mv,
                   self.power_raw, self.temp_cut_on)),
        ))
