"""Request/reply access to a D400, plus a simulator for use without hardware."""
import threading
import time

from . import protocol as p


class DeviceError(Exception):
    pass


class HidTransport:
    def __init__(self):
        try:
            import hid  # pip install hidapi
        except ImportError as exc:
            raise DeviceError("Missing dependency: pip install hidapi") from exc
        self._dev = hid.device()
        try:
            self._dev.open(p.VENDOR_ID, p.PRODUCT_ID)
        except OSError as exc:
            raise DeviceError("Charger not found. Check power and USB cable.") from exc

    def write(self, report: bytes) -> None:
        if self._dev.write(report) < 0:
            raise DeviceError("USB write failed")

    def read(self, timeout_ms: int) -> bytes:
        """Return a reply with a leading 0 so offsets match protocol.py; b'' on timeout."""
        data = self._dev.read(64, timeout_ms)
        return bytes((0, *data)).ljust(65, b"\0") if data else b""

    def close(self) -> None:
        self._dev.close()


class SimulatedTransport:
    """Fake charger. It mirrors our reading of the protocol, so it cannot prove it right."""

    def __init__(self):
        self.started = {}
        self.sent = []
        self._reply = b""

    def write(self, report: bytes) -> None:
        self.sent.append(report)
        cmd, port = report[3], report[5]
        r = bytearray(65)
        r[1], r[2] = cmd, port
        if cmd == p.CMD_START:  # the real charger starts and sends no reply we recognise
            self.started[port] = time.monotonic()
            return
        elif cmd == p.CMD_STOP:
            self.started.pop(port, None)
            return
        elif cmd == p.CMD_WRITE_SYSTEM:
            r[1] = p.REPLY_ACK
        elif cmd == p.CMD_MACHINE_ID:
            r[2:8] = p.D400_CORE_TYPE.encode()
            r[13], r[14] = 1, 10
        elif cmd == p.CMD_READ_SYSTEM:
            r[3:19] = bytes((1, 1, 1, 0, 0, 0x13, 0x88, 0, 120, 80, 10, 110, 4, 4, 200, 1))
        elif cmd == p.CMD_REALTIME:
            t = int(time.monotonic() - self.started[port]) if port in self.started else 0
            r[5] = 1 if port in self.started else 0
            mv = 3800 + min(t, 400)
            for i, v in ((6, t), (8, mv * 2), (10, 1000), (12, t * 1000 // 3600)):
                r[i:i + 2] = v.to_bytes(2, "big")
            r[14] = 25
            r[18:22] = mv.to_bytes(2, "big") * 2
        elif cmd == p.CMD_READ_CHARGE:
            r[4:8] = (3800).to_bytes(2, "big") * 2
        self._reply = bytes(r)

    def read(self, timeout_ms: int) -> bytes:
        reply, self._reply = self._reply, b""
        return reply

    def close(self) -> None:
        pass


READ_COMMANDS = frozenset((p.CMD_REALTIME, p.CMD_MACHINE_ID,
                           p.CMD_READ_SYSTEM, p.CMD_READ_CHARGE))


class Charger:
    def __init__(self, transport, timeout: float = 1.0, read_only: bool = False,
                 confirm_s: float = 5.0):
        self._read_only = read_only
        self._t = transport
        self._timeout = timeout
        self._confirm_s = confirm_s
        self._lock = threading.Lock()
        self.last_replies = []  # reports the charger sent after the last start or stop

    def _request(self, cmd, port, expect, payload=b"") -> bytes:
        if self._read_only and cmd not in READ_COMMANDS:
            raise DeviceError("Read-only mode: command not sent")
        with self._lock:
            while self._t.read(1):  # drop stale reports
                pass
            self._t.write(p.build_packet(cmd, port, payload))
            deadline = time.monotonic() + self._timeout
            while time.monotonic() < deadline:
                r = self._t.read(100)
                if not r:
                    continue
                framed = r[1] == 0x0F and r[3] == expect
                direct = r[1] == expect and (
                    expect in (p.REPLY_ACK, p.CMD_MACHINE_ID) or r[2] == port)
                if framed or direct:
                    return r
            raise DeviceError(f"No reply to command 0x{cmd:02X}")

    def _send(self, cmd, port, payload=b""):
        """Send a command and collect whatever the charger sends back for a moment.

        A real D400 acts on start and stop without an acknowledgement that matches anything
        we expected, and the original software does not wait for one either. So the result
        is checked by reading the channel's state (see _confirm); the replies are kept in
        `last_replies` so they can be logged and studied.
        """
        if self._read_only and cmd not in READ_COMMANDS:
            raise DeviceError("Read-only mode: command not sent")
        replies = []
        with self._lock:
            while self._t.read(1):  # drop stale reports
                pass
            self._t.write(p.build_packet(cmd, port, payload))
            deadline = time.monotonic() + 0.3
            while time.monotonic() < deadline:
                r = self._t.read(50)
                if r:
                    replies.append(r)
                else:
                    time.sleep(0.01)
        self.last_replies = replies

    def _confirm(self, port, running, what):
        """Wait until the channel reports running (or not running), as the command asked."""
        deadline = time.monotonic() + self._confirm_s
        while True:
            live = self.realtime(port)
            if (live.status in p.STATUS_WORKING) == running:
                return
            if time.monotonic() >= deadline:
                raise DeviceError(
                    f"The charger did not report channel {'AB'[port]} as {what} within "
                    f"{self._confirm_s:g} s of the command. It says: {p.status_text(live.status)}.")
            time.sleep(0.25)

    def machine_info(self):
        return p.parse_machine_info(self._request(p.CMD_MACHINE_ID, 0, p.CMD_MACHINE_ID))

    def start(self, port: int, settings) -> None:
        self._send(p.CMD_START, port, settings.payload())
        self._confirm(port, True, "running")

    def stop(self, port: int) -> None:
        self._send(p.CMD_STOP, port)
        self._confirm(port, False, "stopped")

    def realtime_raw(self, port: int) -> bytes:
        return self._request(p.CMD_REALTIME, port, p.CMD_REALTIME)

    def realtime(self, port: int):
        return p.parse_realtime(self.realtime_raw(port))

    def read_system(self, port: int):
        return p.SystemSettings.parse(self._request(p.CMD_READ_SYSTEM, port, p.CMD_READ_SYSTEM))

    def write_system(self, port: int, settings) -> None:
        self._request(p.CMD_WRITE_SYSTEM, port, p.REPLY_ACK, settings.payload())

    def close(self) -> None:
        self._t.close()
