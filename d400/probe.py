"""Read-only hardware check: python -m d400.probe  (never starts, stops or writes)."""
from . import protocol as p
from .device import Charger, DeviceError, HidTransport


def main():
    try:
        transport = HidTransport()
    except DeviceError as exc:
        raise SystemExit(str(exc))
    charger = Charger(transport)
    queries = [("machine id", p.CMD_MACHINE_ID, 0)]
    for port in (0, 1):
        queries += [(f"system {'AB'[port]}", p.CMD_READ_SYSTEM, port),
                    (f"cells {'AB'[port]}", p.CMD_READ_CHARGE, port),
                    (f"live {'AB'[port]}", p.CMD_REALTIME, port)]
    for name, cmd, port in queries:
        try:
            reply = charger._request(cmd, port, cmd)
        except DeviceError as exc:
            print(f"{name:11} {exc}")
            continue
        print(f"{name:11} {reply[:34].hex(' ')}")
        if cmd == p.CMD_MACHINE_ID:
            print("           ", p.parse_machine_info(reply))
        elif cmd == p.CMD_READ_SYSTEM:
            print("           ", p.SystemSettings.parse(reply))
        elif cmd == p.CMD_READ_CHARGE:
            print("           ", p.parse_idle(reply))
        else:
            print("           ", p.parse_realtime(reply))
    charger.close()


main()
