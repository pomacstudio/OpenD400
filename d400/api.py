"""HTTP API for a D400, intended to run on a Raspberry Pi.

    python -m d400.api [--host 0.0.0.0] [--port 8400] [--simulate]
                       [--token-file FILE] [--allow-control] [--log-dir DIR]

Read-only unless --allow-control is given. The token is read from --token-file or the
D400_API_TOKEN environment variable. See docs/RASPBERRY_PI.md.
"""
import argparse
import hmac
import json
import logging
import math
import os
import signal
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import protocol as p
from .device import Charger, DeviceError, HidTransport, SimulatedTransport
from .service import NotConnected, Refused, Service

LOOPBACK = ("127.0.0.1", "localhost", "::1")
MAX_BODY = 4096
REQUIRED = ("battery", "cells", "mode", "charge_a", "discharge_a")
OPTIONAL = ("cut_off_v_per_cell", "cycles", "skip_cell_check")
log = logging.getLogger("d400.api")


def _number(body, key):
    value = body[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{key} must be a number")
    return value


def _integer(body, key):
    value = body[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} must be a whole number")
    return value


def parse_start(body):
    """Validate a start request. Returns (ChargeSettings, skip_cell_check)."""
    if not isinstance(body, dict):
        raise ValueError("body must be a JSON object")
    unknown = sorted(set(body) - set(REQUIRED) - set(OPTIONAL))
    if unknown:
        raise ValueError(f"unknown field(s): {', '.join(unknown)}")
    missing = [k for k in REQUIRED if k not in body]
    if missing:
        raise ValueError(f"missing field(s): {', '.join(missing)}")
    names = [t.lower() for t in p.BATTERY_TYPES]
    if not isinstance(body["battery"], str) or body["battery"].lower() not in names:
        raise ValueError(f"battery must be one of {', '.join(p.BATTERY_TYPES)}")
    battery = names.index(body["battery"].lower())
    modes = p.MODES[battery]
    if not isinstance(body["mode"], str) or body["mode"].upper() not in modes:
        raise ValueError(f"mode for {p.BATTERY_TYPES[battery]} must be one of {', '.join(modes)}")
    kwargs = {}
    if "cut_off_v_per_cell" in body:
        volts = _number(body, "cut_off_v_per_cell")
        if volts <= 0:
            raise ValueError("cut_off_v_per_cell must be above 0")
        kwargs["cut_mv_per_cell"] = round(volts * 1000)
    if "cycles" in body:
        kwargs["cycles"] = _integer(body, "cycles")
    skip = body.get("skip_cell_check", False)
    if not isinstance(skip, bool):
        raise ValueError("skip_cell_check must be true or false")
    settings = p.ChargeSettings(
        battery_type=battery, cells=_integer(body, "cells"), mode=modes.index(body["mode"].upper()),
        charge_ma=round(_number(body, "charge_a") * 1000),
        discharge_ma=round(_number(body, "discharge_a") * 1000), **kwargs)
    settings.validate()
    return settings, skip


def parse_channel(name):
    if name.upper() not in ("A", "B"):
        raise ValueError("channel must be A or B")
    return "AB".index(name.upper())


class Handler(BaseHTTPRequestHandler):
    server_version = "OpenD400"

    def log_message(self, fmt, *args):
        log.info("%s %s", self.client_address[0], fmt % args)

    def _send(self, code, payload):
        data = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _authorised(self):
        token = self.server.token
        if not token:
            return True
        header = self.headers.get("Authorization", "")
        return hmac.compare_digest(header.encode(), f"Bearer {token}".encode())

    def _handle(self, method):
        url = urlparse(self.path)
        parts = [x for x in url.path.split("/") if x]
        query = parse_qs(url.query)
        service = self.server.service
        try:
            if method == "GET" and parts == ["health"]:
                return self._send(200, {"ok": True, "connected": service.status()["connected"]})
            if not self._authorised():
                return self._send(401, {"error": "missing or wrong token"})
            if method == "GET" and parts == ["status"]:
                return self._send(200, dict(service.status(), control=self.server.allow_control))
            if method == "GET" and len(parts) == 3 and parts[0] == "channels" and parts[2] == "history":
                port = parse_channel(parts[1])
                try:
                    minutes = min(float(query.get("minutes", ["30"])[0]), 600)
                    points = query.get("points", [None])[0]
                    points = None if points is None else max(10, min(int(points), 50000))
                except ValueError:
                    raise ValueError("minutes must be a number and points a whole number")
                return self._send(200, {"channel": parts[1].upper(),
                                        "readings": service.recent(port, minutes, points)})
            if method == "POST" and len(parts) == 3 and parts[0] == "channels" \
                    and parts[2] in ("start", "stop"):
                port = parse_channel(parts[1])
                if not self.server.allow_control:
                    return self._send(403, {"error": "control is disabled; "
                                                     "start the server with --allow-control"})
                if parts[2] == "stop":
                    service.stop(port)
                    log.warning("STOP channel %s from %s", parts[1].upper(), self.client_address[0])
                    return self._send(200, {"ok": True})
                settings, skip = parse_start(self._body())
                service.start(port, settings, skip)
                log.warning("START channel %s from %s: %s skip_cell_check=%s",
                            parts[1].upper(), self.client_address[0], settings, skip)
                return self._send(200, {"ok": True, "cut_off_v_per_cell": settings.cut_mv / 1000,
                                        "cut_off_v_pack": settings.cut_mv * settings.cells / 1000})
            return self._send(404, {"error": "not found"})
        except ValueError as exc:
            self._send(400, {"error": str(exc)})
        except Refused as exc:
            self._send(409, {"error": str(exc)})
        except NotConnected as exc:
            self._send(503, {"error": f"charger not connected: {exc}"})
        except DeviceError as exc:
            self._send(502, {"error": str(exc)})
        except Exception:
            log.exception("unexpected error")
            self._send(500, {"error": "internal error"})

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= MAX_BODY:
            raise ValueError("a JSON body of up to 4 KB is required")
        try:
            return json.loads(self.rfile.read(length))
        except json.JSONDecodeError:
            raise ValueError("body is not valid JSON")

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")


class Api(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, service, token="", allow_control=False):
        super().__init__(address, Handler)
        self.service, self.token, self.allow_control = service, token, allow_control


def make_connect(simulate, allow_control):
    def connect():
        charger = Charger(SimulatedTransport() if simulate else HidTransport(),
                          read_only=not allow_control)
        info = charger.machine_info()
        if info.core_type != p.D400_CORE_TYPE:
            charger.close()
            raise DeviceError(f"Model ID {info.core_type!r} is not a D400")
        return charger, info
    return connect


def load_token(path):
    token = Path(path).read_text().strip() if path else os.environ.get("D400_API_TOKEN", "")
    if token and len(token) < 16:
        raise SystemExit("The token must be at least 16 characters (try: openssl rand -hex 24)")
    return token


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8400)
    ap.add_argument("--token-file")
    ap.add_argument("--allow-control", action="store_true", help="enable start and stop")
    ap.add_argument("--simulate", action="store_true", help="use a fake charger")
    ap.add_argument("--log-dir", default="logs")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    token = load_token(args.token_file)
    if args.host not in LOOPBACK and not token:
        raise SystemExit("A token is required when listening beyond this computer.")
    if args.allow_control and not token:
        raise SystemExit("--allow-control requires a token.")
    service = Service(make_connect(args.simulate, args.allow_control), log_dir=args.log_dir)
    service.start_polling()
    server = Api((args.host, args.port), service, token, args.allow_control)
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown).start())
    log.info("Listening on %s:%s, control %s, token %s", args.host, args.port,
             "ENABLED" if args.allow_control else "disabled", "required" if token else "not set")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        service.close()


if __name__ == "__main__":
    main()
